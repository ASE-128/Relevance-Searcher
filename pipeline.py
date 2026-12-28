"""检索管线编排：抓取 → 去重 → 黑名单/质量过滤 → 相关性排序 → 富化 → 输出。"""

from __future__ import annotations

import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import config
import formatting
from cache import TTLCache
from direct_providers import DirectCooldownError, DirectSearchClient, DirectSearchError
from filters import (_ACADEMIC_DOMAIN_BOOST, _ACADEMIC_PREF_DOMAINS,
                     _TUTORIAL_DOMAIN_PENALTY, _TUTORIAL_DOMAINS, DomainBlacklist,
                     QualityPreFilter)
from fusion import rrf_fuse
from observability import log_event, query_hash
from scoring import RelevanceScorer
from searxng_client import SearXNGClient
from textutil import (_clean_snippet, _dedup_results, _enrich_results, _extract_domain,
                      _to_searxng_lang, normalize_query)

DDGS_AVAILABLE = False
try:
    from ddgs import DDGS
    DDGS_AVAILABLE = True
except ImportError:
    try:
        from duckduckgo_search import DDGS
        DDGS_AVAILABLE = True
    except ImportError:
        DDGS_AVAILABLE = False

# 只列 SearXNG 真实存在且默认无需 API Key 的引擎。
SCIENCE_ENGINES = "crossref,pubmed,semantic_scholar,arxiv"

@dataclass
class SearchOutcome:
    """一次检索的结果与诊断信息。"""

    results: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    cache_hit: bool = False
    elapsed_ms: int = 0
    backends: list[str] = field(default_factory=list)


class WebSearcher:
    """多搜索引擎封装，集成完整过滤管线"""

    def __init__(self):
        self._searxng = SearXNGClient(config.SEARXNG_URL, config.SEARXNG_TIMEOUT)
        self._direct = DirectSearchClient()
        self._quality_filter = QualityPreFilter()
        self._domain_blacklist = DomainBlacklist()
        self._relevance_scorer = RelevanceScorer()
        self._ddgs = DDGS() if DDGS_AVAILABLE else None
        self._ddgs_lock = threading.Lock()
        self._cache = TTLCache(config.SEARCH_CACHE_SIZE, config.SEARCH_CACHE_TTL)

    def _rank_academic(self, results: list[dict], query: str,
                       max_results: int) -> list[dict]:
        """science 类别专用排序：学术域加分 + 双门槛过滤"""
        if not results:
            return []

        scored = []
        for r in results:
            # 论文标题通常不按查询关键字字面出现，故学术源放低门槛；
            # 非学术源（教程/词典/博客）则必须强相关才能入选
            base = self._relevance_scorer.score(r, query)
            dom = _extract_domain(r.get("url", ""))
            is_academic = any(
                dom == d or dom.endswith("." + d) for d in _ACADEMIC_PREF_DOMAINS
            )
            is_tutorial = (not is_academic) and any(
                dom == d or dom.endswith("." + d) for d in _TUTORIAL_DOMAINS
            )
            final = base + (_ACADEMIC_DOMAIN_BOOST if is_academic else
                            -_TUTORIAL_DOMAIN_PENALTY if is_tutorial else 0.0)
            floor = 0.06 if is_academic else 0.16
            if final >= floor:
                scored.append((final, r))

        scored.sort(key=lambda x: (-x[0], -float(x[1].get("rrf_score") or 0.0)))
        kept = [r for _, r in scored]
        if len(kept) > max_results:
            kept = kept[:max_results]
        return kept

    @staticmethod
    def _blend_relevance(results: list[dict]) -> list[dict]:
        """把 RRF 与词法相关度归一化后混合，写回 score。"""
        if not results:
            return []
        max_rrf = max(float(r.get("rrf_score") or 0.0) for r in results) or 1.0
        weight = min(max(float(config.SEARCH_RRF_WEIGHT), 0.0), 1.0)
        blended: list[dict] = []
        for r in results:
            rel = float(r.get("score") or 0.0)
            rel = min(max(rel, 0.0), 1.0)
            rrf_norm = float(r.get("rrf_score") or 0.0) / max_rrf
            row = dict(r)
            row["relevance_score"] = round(rel, 4)
            row["score"] = round(weight * rrf_norm + (1.0 - weight) * rel, 4)
            blended.append(row)
        blended.sort(key=lambda r: -float(r.get("score") or 0.0))
        return blended

    @staticmethod
    def _diversify(results: list[dict], max_per_domain: int | None = None) -> list[dict]:
        """限制每个域名的结果数，避免单一站点刷屏。"""
        cap = config.SEARCH_MAX_PER_DOMAIN if max_per_domain is None else int(max_per_domain)
        cap = max(1, min(cap, 5))
        counts: dict[str, int] = {}
        kept: list[dict] = []
        for r in results:
            dom = r.get("domain") or _extract_domain(r.get("url", ""))
            if counts.get(dom, 0) >= cap:
                continue
            counts[dom] = counts.get(dom, 0) + 1
            kept.append(r)
        return kept

    @staticmethod
    def _cache_key(query, max_results, region, categories, engines, time_range,
                   dedup, rewrite, sort_by, include_domains, exclude_domains,
                   max_per_domain=None):
        return (
            (query or "").strip().lower(),
            max_results,
            region,
            categories,
            engines or "",
            time_range or "",
            bool(dedup),
            bool(rewrite),
            sort_by,
            tuple(include_domains or ()),
            tuple(exclude_domains or ()),
            None if max_per_domain is None else int(max_per_domain),
        )

    def _engine_groups(self, language: str, categories: str, engines: str | None) -> list[str]:
        if engines:
            return [engines]
        if config.SEARCH_MODE == "direct":
            from direct_providers import default_groups_for

            return default_groups_for(language, categories)
        if categories == "science":
            # 学术数据库 + bing 兜底；baidu/sogou 无 science 类别。
            return [SCIENCE_ENGINES, "bing"]
        if language in ("zh-CN", "zh-cn", "zh"):
            # quark 的阿里 X5SEC 反爬在重复请求下必然触发验证，排除；
            # 国内/国际各一组控制 HTTP 调用数，RRF 阶段按真实 engine 分桶融合。
            return ["baidu,sogou,360search", "bing,duckduckgo,brave"]
        return ["bing,duckduckgo,brave"]

    def rank_candidates(
        self,
        raw_groups: list[list[dict]],
        query: str,
        max_results: int = 20,
        categories: str = "general",
        dedup: bool = True,
        time_range: str | None = None,
        sort_by: str = "relevance",
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        fusion: str | None = None,
        max_per_domain: int | None = None,
    ) -> list[dict]:
        """对多组原始候选做融合与过滤排序；fusion 可显式指定以便同集对比评测。"""
        mode = (fusion or config.SEARCH_FUSION).lower()
        if mode == "lexical":
            seen: set[str] = set()
            raw_batch = []
            for raw in raw_groups:
                for r in raw:
                    url = r.get("url", "")
                    if url and url not in seen:
                        seen.add(url)
                        raw_batch.append(r)
        else:
            # 按结果携带的真实 engine 分桶（缺失时退回所在组号），恢复各引擎独立排名
            buckets: dict[str, list[dict]] = {}
            for gi, raw in enumerate(raw_groups):
                for r in raw:
                    eng = str(r.get("engine") or f"__group{gi}")
                    buckets.setdefault(eng, []).append(r)
            raw_batch = rrf_fuse(list(buckets.values()))

        results: list[dict] = []
        if raw_batch:
            if dedup:
                raw_batch = _dedup_results(raw_batch)
            filtered = self._domain_blacklist.filter(
                raw_batch, allow_domains=include_domains, deny_domains=exclude_domains
            )
            filtered = self._quality_filter.filter(filtered)
            if categories == "science":
                results = self._rank_academic(filtered, query, max_results * 3)
            else:
                ranked = self._relevance_scorer.filter_and_sort(
                    filtered, query, min_score=config.SEARCH_MIN_SCORE
                )
                if not ranked and filtered:
                    # 严格阈值筛空时放宽重试一次，优先保留有主题词的候选
                    ranked = self._relevance_scorer.filter_and_sort(
                        filtered, query, min_score=config.SEARCH_RELAXED_MIN_SCORE
                    )
                results = (
                    ranked if mode == "lexical" else self._blend_relevance(ranked)
                )

        if results:
            results = _enrich_results(results, time_range=time_range, sort_by=sort_by)
            results = self._diversify(results, max_per_domain=max_per_domain)
            if len(results) > max_results:
                results = results[:max_results]
        return results

    def search_outcome(
        self,
        query: str,
        max_results: int = 8,
        region: str = "cn-zh",
        categories: str = "general",
        engines: str | None = None,
        time_range: str | None = None,
        dedup: bool = True,
        rewrite: bool = False,
        sort_by: str = "relevance",
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        max_per_domain: int | None = None,
        progress_cb=None,
    ) -> SearchOutcome:
        """执行检索并返回结果与诊断信息；progress_cb 可选回调 (event, data) 推送阶段与增量预览。"""
        started = time.monotonic()
        if not query.strip():
            return SearchOutcome()

        def _notify(event: str, data: dict) -> None:
            if progress_cb is None:
                return
            try:
                progress_cb(event, data)
            except Exception:
                pass

        if rewrite:
            query = normalize_query(query)

        key = self._cache_key(
            query, max_results, region, categories, engines, time_range,
            dedup, rewrite, sort_by, include_domains, exclude_domains,
            max_per_domain,
        )
        cached = self._cache.get(key)
        if cached is not None:
            elapsed = int((time.monotonic() - started) * 1000)
            log_event("cache_hit", query=query_hash(query), elapsed_ms=elapsed)
            return SearchOutcome(
                results=copy.deepcopy(cached),
                cache_hit=True,
                elapsed_ms=elapsed,
                backends=["cache"],
            )

        language = _to_searxng_lang(region)
        fetch_count = max(20, max_results * 4)
        groups = self._engine_groups(language, categories, engines)
        # 流式模式拆成单引擎并发 + 服务端 timeout_limit 截断：快引擎结果先到先预览，不被同组超时源拖住。
        # 非流式（MCP / 默认调用）保持原有分组、超时与合并顺序完全不变。
        stream_per_engine = progress_cb is not None and not engines
        if stream_per_engine:
            expanded: list[str] = []
            for g in groups:
                for part in str(g).split(","):
                    part = part.strip()
                    if part and part not in expanded:
                        expanded.append(part)
            if expanded:
                groups = expanded
        stream_timeout_limit = max(1.5, float(getattr(config, "WEB_STREAM_SOURCE_TIMEOUT", 4.5))) if stream_per_engine else None

        errors: list[str] = []
        backends: list[str] = []
        raw_groups: list[list[dict]] = []

        client = self._direct if config.SEARCH_MODE == "direct" else self._searxng
        backend_label = "Direct" if config.SEARCH_MODE == "direct" else "SearXNG"

        def _fetch_group(eg: str):
            try:
                extra = {"timeout_limit": stream_timeout_limit} if stream_timeout_limit is not None else {}
                raw = client.search(
                    query,
                    max_results=fetch_count,
                    language=language,
                    categories=categories,
                    engines=eg,
                    **extra,
                )
                return eg, raw, None
            except (DirectCooldownError, DirectSearchError) as exc:
                # 直连默认分组遇到反爬冷却/整组失败时静默降级到其他组与兜底链（与 SearXNG
                # 内部封禁单个引擎不刷用户告警一致）；用户显式传 engines 点名时仍展示原因。
                if config.SEARCH_MODE == "direct" and not engines:
                    event = "direct_group_cooldown" if isinstance(exc, DirectCooldownError) else "direct_group_error"
                    log_event(event, query=query_hash(query), backend=eg, detail=str(exc)[:160])
                    return eg, [], None
                return eg, [], exc
            except Exception as exc:
                return eg, [], exc

        # 引擎组并发请求，避免两组串行超时叠加；按输入顺序收集保持确定性
        try:
            from backends import enabled_commercial_backends

            commercial = enabled_commercial_backends()
        except Exception as exc:
            commercial = []
            errors.append(f"商业后端配置异常：{type(exc).__name__}")

        def _fetch_commercial(backend):
            try:
                rows = backend.search(
                    query, max_results=fetch_count, region=region, time_range=time_range,
                )
                return f"backend:{backend.name}", rows, None
            except Exception as exc:
                return f"backend:{backend.name}", [], exc

        _notify("stage", {
            "stage": "fetch", "groups": list(groups),
            "commercial_backends": [b.name for b in commercial],
        })

        with ThreadPoolExecutor(max_workers=max(1, len(groups) + len(commercial))) as executor:
            future_groups = [executor.submit(_fetch_group, eg) for eg in groups]
            future_commercial = [executor.submit(_fetch_commercial, b) for b in commercial]
            # 槽位按原始索引回填，保证下方汇总顺序与原实现完全一致；as_completed 只用于实时推送进度
            c_slots: list = [None] * len(commercial)
            g_slots: list = [None] * len(groups)
            fut_map = {}
            for i, f in enumerate(future_groups):
                fut_map[f] = ("g", i, groups[i])
            for i, f in enumerate(future_commercial):
                fut_map[f] = ("c", i, f"backend:{commercial[i].name}")

            sources_done = 0
            sources_total = len(groups) + len(commercial)
            for fut in as_completed(fut_map):
                kind, idx, label = fut_map[fut]
                try:
                    slot = fut.result()
                except Exception as exc:
                    slot = (label, [], exc)
                if kind == "g":
                    g_slots[idx] = slot
                else:
                    c_slots[idx] = slot
                sources_done += 1

                _, rows, exc = slot
                _notify("backend_done", {
                    "source": label, "count": len(rows), "ok": exc is None,
                    "sources_done": sources_done, "sources_total": sources_total,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                })

                # 慢源尚未返回时，先基于已返回来源做一轮轻量融合预览供流式界面展示
                if (
                    progress_cb is not None
                    and sources_done < sources_total
                    and any(s is not None and s[1] for s in (c_slots + g_slots))
                ):
                    try:
                        partial_raw = [s[1] for s in (c_slots + g_slots) if s is not None and s[1]]
                        partial = self.rank_candidates(
                            partial_raw, query, max_results=max_results,
                            categories=categories, dedup=dedup, time_range=time_range,
                            sort_by=sort_by, include_domains=include_domains,
                            exclude_domains=exclude_domains, max_per_domain=max_per_domain,
                        ) if partial_raw else []
                    except Exception:
                        partial = []
                    if partial:
                        _notify("partial", {
                            "results": partial,
                            "sources_done": sources_done, "sources_total": sources_total,
                            "elapsed_ms": int((time.monotonic() - started) * 1000),
                        })
            fetched_groups = [s for s in g_slots if s is not None]

            # 保持原有汇总顺序：先商业后端，后引擎组
            for slot in (s for s in c_slots if s is not None):
                bname, rows, exc = slot
                if exc is None:
                    raw_groups.append(rows)
                    backends.append(bname)
                    log_event("backend_ok", query=query_hash(query), backend=bname, count=len(rows))
                else:
                    raw_groups.append([])
                    message = f"{bname} {type(exc).__name__}: {str(exc)[:120]}"
                    errors.append(message)
                    log_event("backend_error", query=query_hash(query), backend=bname,
                              error=type(exc).__name__, detail=str(exc)[:200])

        _notify("stage", {"stage": "ranking"})
        for eg, raw, exc in fetched_groups:
            if exc is None:
                raw_groups.append(raw)
                backends.append(eg)
                log_event("backend_ok", query=query_hash(query), backend=eg, count=len(raw))
            else:
                raw_groups.append([])
                message = f"{backend_label}[{eg}] {exc}"
                errors.append(message)
                log_event("backend_error", query=query_hash(query), backend=eg,
                          error=type(exc).__name__, detail=str(exc)[:200])

        results = self.rank_candidates(
            raw_groups, query, max_results=max_results, categories=categories,
            dedup=dedup, time_range=time_range, sort_by=sort_by,
            include_domains=include_domains, exclude_domains=exclude_domains,
            max_per_domain=max_per_domain,
        )

        if results:
            ttl = config.SEARCH_CACHE_TTL * (0.5 if time_range else 1.0)
            self._cache.set(key, copy.deepcopy(results), ttl=ttl)
            elapsed = int((time.monotonic() - started) * 1000)
            log_event("search_done", query=query_hash(query), backend=",".join(backends),
                      count=len(results), elapsed_ms=elapsed)
            return SearchOutcome(
                results=results, errors=errors, elapsed_ms=elapsed, backends=backends
            )

        # DuckDuckGo fallback
        if self._ddgs is None:
            return SearchOutcome(errors=errors, backends=backends,
                                 elapsed_ms=int((time.monotonic() - started) * 1000))

        backends.append("ddgs")
        try:
            # 本机可用的 ddgs 后端里仅 yandex 可达且英文质量高
            with self._ddgs_lock:
                raw = self._ddgs.text(
                    query, region=region, max_results=max_results, backend="yandex"
                )
            results = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("href", ""),
                    "snippet": _clean_snippet(r.get("body", "")),
                }
                for r in raw
                if r.get("href") and r.get("body")
            ]
            # 对 DDG 结果也做黑名单 + 质量过滤 + 去重
            results = self._domain_blacklist.filter(
                results, allow_domains=include_domains, deny_domains=exclude_domains
            )
            results = self._quality_filter.filter(results)
            if dedup:
                results = _dedup_results(results)
            # 兜底结果同样过相关性评分（阈值放宽：ddgs 返回的片段更粗糙）
            results = self._relevance_scorer.filter_and_sort(
                results, query, min_score=0.05
            )
            results = _enrich_results(results, time_range=time_range, sort_by=sort_by)
            results = self._diversify(results, max_per_domain=max_per_domain)
            if len(results) > max_results:
                results = results[:max_results]
            if results:
                ttl = config.SEARCH_CACHE_TTL * (0.5 if time_range else 1.0)
                self._cache.set(key, copy.deepcopy(results), ttl=ttl)
        except Exception as exc:
            errors.append(f"DDGS {type(exc).__name__}: {exc}")

        elapsed = int((time.monotonic() - started) * 1000)
        log_event("search_done", query=query_hash(query), backend=",".join(backends),
                  count=len(results), elapsed_ms=elapsed, errors=len(errors))
        return SearchOutcome(
            results=results, errors=errors, elapsed_ms=elapsed, backends=backends
        )

    def search_sync(
        self,
        query: str,
        max_results: int = 8,
        region: str = "cn-zh",
        categories: str = "general",
        engines: str | None = None,
        time_range: str | None = None,
        dedup: bool = True,
        rewrite: bool = False,
        sort_by: str = "relevance",
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        max_per_domain: int | None = None,
    ) -> list[dict]:
        """兼容旧调用方：只返回结果列表。"""
        return self.search_outcome(
            query,
            max_results=max_results,
            region=region,
            categories=categories,
            engines=engines,
            time_range=time_range,
            dedup=dedup,
            rewrite=rewrite,
            sort_by=sort_by,
            include_domains=include_domains,
            exclude_domains=exclude_domains,
            max_per_domain=max_per_domain,
        ).results

    def search_multi_outcomes(
        self,
        queries: list[str],
        max_results: int = 5,
        region: str = "cn-zh",
        engines: str | None = None,
        time_range: str | None = None,
        rewrite: bool = False,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        categories: str = "general",
        max_per_domain: int | None = None,
    ) -> list[SearchOutcome]:
        """并行执行多组搜索，按输入顺序返回 outcome。"""
        if not queries:
            return []

        workers = max(1, min(config.SEARCH_CONCURRENCY, len(queries)))
        deadline = time.monotonic() + config.SEARCH_DEADLINE
        outcomes: list[SearchOutcome] = [
            SearchOutcome(errors=["搜索超时或未完成"]) for _ in queries
        ]
        executor = ThreadPoolExecutor(max_workers=workers)
        futures = [
            executor.submit(
                self.search_outcome,
                q,
                max_results=max_results,
                region=region,
                engines=engines,
                time_range=time_range,
                rewrite=rewrite,
                include_domains=include_domains,
                exclude_domains=exclude_domains,
                categories=categories,
                max_per_domain=max_per_domain,
            )
            for q in queries
        ]
        try:
            for i, future in enumerate(futures):
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    outcomes[i] = future.result(timeout=remaining)
                except Exception as exc:
                    outcomes[i] = SearchOutcome(
                        errors=[f"搜索超时或失败：{type(exc).__name__}: {exc}"]
                    )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        return outcomes

    def search_multi_sync(
        self,
        queries: list[str],
        max_results: int = 5,
        region: str = "cn-zh",
        engines: str | None = None,
        time_range: str | None = None,
        rewrite: bool = False,
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        categories: str = "general",
        max_per_domain: int | None = None,
    ) -> list[list[dict]]:
        """兼容旧调用方：只返回每组的结果列表。"""
        return [
            outcome.results
            for outcome in self.search_multi_outcomes(
                queries,
                max_results=max_results,
                region=region,
                engines=engines,
                time_range=time_range,
                rewrite=rewrite,
                include_domains=include_domains,
                exclude_domains=exclude_domains,
                categories=categories,
                max_per_domain=max_per_domain,
            )
        ]

    def format_as_context(self, results: list[dict], heading: str = "搜索结果") -> str:
        """向后兼容的委托；实现见 formatting.py"""
        return formatting.format_as_context(results, heading=heading)

    def format_as_json(self, results: list[dict]) -> str:
        """向后兼容的委托；实现见 formatting.py"""
        return formatting.format_as_json(results)


# 进程内单例：工具层与历史调用方共用同一实例（缓存与过滤器状态复用）
searcher = WebSearcher()
