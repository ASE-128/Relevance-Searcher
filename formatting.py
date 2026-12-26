"""检索结果的渲染：LLM 上下文文本与 JSON。"""

from __future__ import annotations

import json


def format_as_context(results: list[dict], heading: str = "搜索结果") -> str:
    """格式化为 LLM 上下文（附域名/日期/相关度，便于判断可信度）"""
    if not results:
        return ""
    lines = [f"\n## {heading}\n"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. **{r['title']}**")
        lines.append(f"   URL: {r['url']}")
        meta: list[str] = []
        if r.get("domain"):
            meta.append(str(r["domain"]))
        if r.get("date"):
            meta.append(str(r["date"]))
        if isinstance(r.get("score"), (int, float)):
            meta.append(f"相关度 {r['score']:.2f}")
        if meta:
            lines.append(f"   质量: {' | '.join(meta)}")
        lines.append(f"   摘要: {r.get('snippet') or '（来源未提供摘要）'}\n")
    return "\n".join(lines)


def format_as_json(results: list[dict]) -> str:
    """格式化为 JSON 字符串"""
    return json.dumps(results, ensure_ascii=False, indent=2)


def format_fetch_results(items: list[dict]) -> str:
    """批量抓取结果：逐 URL 分节；失败项保留错误，不吞掉其他结果。"""
    parts: list[str] = []
    for i, item in enumerate(items, 1):
        url = item.get("url", "")
        text = item.get("text") or item.get("error") or "（无内容）"
        parts.append(f"## 抓取结果 {i}：{url}\n\n{text}")
    return "\n\n".join(parts)


def format_warning(errors: list[str]) -> str:
    """把部分搜索源故障以简短提示附在正文末尾。"""
    if not errors:
        return ""
    detail = "；".join(str(e) for e in errors[:3])
    return f"\n> 部分搜索源不可用：{detail}\n"
