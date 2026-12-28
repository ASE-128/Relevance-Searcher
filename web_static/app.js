/* Relevance-Searcher Web UI — 原生 JS；外部内容只走 textContent / 受控 DOM 节点，严禁 innerHTML 拼接 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = "rs_web_token";
  const HISTORY_KEY = "rs_search_history";
  const LLM_KEY = "rs_deepseek_cfg";

  const state = {
    authRequired: false,
    serverLlm: { configured: false, model: "" },
    allResults: [],
    llmMarkdown: "",
    searching: false,
    searchController: null,
    searchTimer: null,
    srcRows: {},
    segEls: {},
    segOrder: [],
    researchController: null,
    researchTimer: null,
    researchT0: 0,
    rpSegEls: [],
    drawer: { url: "", startIndex: 0, text: "", loading: false },
  };

  // ── 基础工具 ──

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function getToken() {
    try { return sessionStorage.getItem(TOKEN_KEY) || ""; } catch (_) { return ""; }
  }

  function setToken(tok) {
    try {
      if (tok) sessionStorage.setItem(TOKEN_KEY, tok);
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch (_) { /* 隐私模式忽略 */ }
  }

  let toastTimer = null;
  function toast(msg) {
    const box = $("toast");
    box.textContent = msg;
    box.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.add("hidden"), 2200);
  }

  async function copyText(text, label) {
    try {
      await navigator.clipboard.writeText(text || "");
      toast(label || "已复制");
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text || "";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); toast(label || "已复制"); } catch (e) { toast("复制失败"); }
      document.body.removeChild(ta);
    }
  }

  function downloadText(filename, content) {
    const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function safeHttpUrl(url) {
    const s = String(url || "").trim();
    return /^https?:\/\//i.test(s) ? s : null;
  }

  function makeExternalLink(text, url, className) {
    const href = safeHttpUrl(url);
    if (!href) return el("span", className, text);
    const a = el("a", className, text);
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  function showBanner(node, text, kind) {
    if (!text) {
      node.classList.add("hidden");
      node.textContent = "";
      return;
    }
    node.textContent = text;
    node.className = "banner" + (kind === "error" ? " banner-error" : kind === "info" ? " banner-info" : "");
  }

  function openTokenModal(showError) {
    $("modal-token").classList.remove("hidden");
    $("token-error").classList.toggle("hidden", !showError);
    $("token-input").value = getToken();
    setTimeout(() => $("token-input").focus(), 30);
  }

  function closeTokenModal() {
    $("modal-token").classList.add("hidden");
  }

  async function apiFetch(path, options) {
    const opts = Object.assign({ method: "POST" }, options || {});
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    const tok = getToken();
    if (tok) headers["Authorization"] = "Bearer " + tok;
    opts.headers = headers;

    let resp;
    try {
      resp = await fetch(path, opts);
    } catch (err) {
      if (err && err.name === "AbortError") throw err;
      throw new Error("网络连接失败，请确认 Web 服务正在运行。");
    }
    if (resp.status === 401) {
      state.authRequired = true;
      $("btn-token").classList.remove("hidden");
      openTokenModal(Boolean(tok));
      throw new Error("需要有效的访问令牌。");
    }
    let data = null;
    try { data = await resp.json(); } catch (_) { /* 非 JSON */ }
    if (!resp.ok) throw new Error((data && data.message) || defaultErrMsg(data && data.error, resp.status));
    return data;
  }

  function defaultErrMsg(code, status) {
    if (code === "rate_limited") return "请求过于频繁，请稍后再试。";
    if (code === "busy") return "当前研究/爬取并发已满，请稍后再试。";
    return "请求失败（" + (code || status) + "）";
  }

  // POST + fetch 流读取 SSE（支持 Authorization 头与 AbortController）
  async function postSSE(path, body, handlers, signal, extraHeaders) {
    const headers = Object.assign({ "Content-Type": "application/json" }, extraHeaders || {});
    const tok = getToken();
    if (tok) headers["Authorization"] = "Bearer " + tok;

    let resp;
    try {
      resp = await fetch(path, { method: "POST", headers, body: JSON.stringify(body), signal });
    } catch (err) {
      if (err && err.name === "AbortError") throw err;
      throw new Error("网络连接中断，请稍后重试。");
    }

    if (!resp.ok) {
      let data = null;
      try { data = await resp.json(); } catch (_) {}
      if (resp.status === 401) {
        openTokenModal(Boolean(tok));
        throw new Error("需要有效的访问令牌。");
      }
      throw new Error((data && data.message) || defaultErrMsg(data && data.error, resp.status));
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";
    let serverError = null;

    const dispatch = (block) => {
      const lines = block.split("\n");
      let event = "message";
      const dataLines = [];
      lines.forEach((line) => {
        if (!line || line.startsWith(":")) return;
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) {
          const v = line.slice(5);
          dataLines.push(v.startsWith(" ") ? v.slice(1) : v);
        }
      });
      if (!dataLines.length) return;
      let data = null;
      try { data = JSON.parse(dataLines.join("\n")); } catch (_) { return; }
      if (event === "error") serverError = (data && data.message) || "服务端处理出错";
      const fn = handlers[event];
      if (typeof fn === "function") fn(data || {});
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let idx;
      while ((idx = buf.indexOf("\n\n")) !== -1) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        dispatch(block);
      }
    }
    buf += decoder.decode().replace(/\r\n/g, "\n");
    if (buf.trim()) dispatch(buf);
    if (serverError) throw new Error(serverError);
  }

  // ── DeepSeek LLM 本地配置（仅存浏览器 localStorage，不入服务端文件） ──

  function getLlmCfg() {
    try {
      const c = JSON.parse(localStorage.getItem(LLM_KEY) || "{}");
      // 旧模型名 deepseek-chat / deepseek-reasoner 已于 2026-07 退役，自动迁移到新模型
      let model = c.model;
      if (model !== "deepseek-v4-pro" && model !== "deepseek-flash") {
        if (model === "deepseek-reasoner" && c.thinking === undefined) c.thinking = true;
        model = "deepseek-flash";
      }
      return {
        key: typeof c.key === "string" ? c.key : "",
        model,
        thinking: Boolean(c.thinking),
      };
    } catch (_) {
      return { key: "", model: "deepseek-flash", thinking: false };
    }
  }

  function saveLlmCfgLocal(key, model, thinking) {
    try {
      localStorage.setItem(LLM_KEY, JSON.stringify({ key: key || "", model: model || "deepseek-flash", thinking: Boolean(thinking) }));
    } catch (_) {}
  }

  function llmRequestHeaders() {
    const cfg = getLlmCfg();
    const h = { "X-LLM-Model": cfg.model, "X-LLM-Thinking": cfg.thinking ? "1" : "0" };
    if (cfg.key) h["X-LLM-Key"] = cfg.key;
    return h;
  }

  function refreshLlmStatus() {
    const localCfg = getLlmCfg();
    const active = Boolean(localCfg.key || state.serverLlm.configured);
    const label = localCfg.key ? "LLM 已配 Key" : (state.serverLlm.configured ? "LLM 可用" : "LLM 未配置");
    setLampItem($("pill-llm"), active ? "lamp-ok" : "lamp-idle", label);
  }

  function openLlmModal() {
    const cfg = getLlmCfg();
    $("llm-model-select").value = cfg.model;
    $("llm-thinking-select").value = cfg.thinking ? "1" : "0";
    $("llm-key-input").value = cfg.key;
    $("llm-test-result").classList.add("hidden");
    const baseHint = $("modal-llm").querySelector(".llm-hint");
    if (baseHint && !baseHint.dataset.orig) baseHint.dataset.orig = baseHint.textContent;
    if (baseHint) {
      const serverNote = state.serverLlm.configured ? "服务端已通过 .env / 环境变量配置 DeepSeek（" + state.serverLlm.model + "），本机浏览器可不填 Key。" : "服务端 .env 尚未配置 Key。";
      baseHint.textContent = serverNote + " " + (baseHint.dataset.orig || "");
    }
    $("modal-llm").classList.remove("hidden");
  }

  function closeLlmModal() {
    $("modal-llm").classList.add("hidden");
  }

  $("btn-llm").addEventListener("click", openLlmModal);
  $("pill-llm").style.cursor = "pointer";
  $("pill-llm").title = "点击配置 DeepSeek LLM";
  $("pill-llm").addEventListener("click", openLlmModal);
  $("btn-llm-cancel").addEventListener("click", closeLlmModal);

  $("btn-llm-save").addEventListener("click", () => {
    const key = $("llm-key-input").value.trim();
    const model = $("llm-model-select").value;
    const thinking = $("llm-thinking-select").value === "1";
    saveLlmCfgLocal(key, model, thinking);
    closeLlmModal();
    refreshLlmStatus();
    toast(key ? "DeepSeek 配置已保存到本机浏览器" : "已清除浏览器 Key，将使用服务端默认配置");
  });

  $("btn-llm-clear").addEventListener("click", () => {
    saveLlmCfgLocal("", $("llm-model-select").value, false);
    $("llm-key-input").value = "";
    refreshLlmStatus();
    toast("已清除本机浏览器保存的 Key");
  });

  $("btn-llm-test").addEventListener("click", async () => {
    const btn = $("btn-llm-test");
    const out = $("llm-test-result");
    const key = $("llm-key-input").value.trim();
    const model = $("llm-model-select").value;
    const thinking = $("llm-thinking-select").value === "1";
    btn.disabled = true;
    btn.textContent = "测试中…";
    out.className = "banner llm-test-err";
    out.classList.remove("hidden");
    out.textContent = "正在测试 DeepSeek 连接…";
    try {
      const headers = { "X-LLM-Model": model, "X-LLM-Thinking": thinking ? "1" : "0" };
      if (key) headers["X-LLM-Key"] = key;
      const data = await apiFetch("/api/llm/test", { body: JSON.stringify({}), headers });
      out.className = data.ok ? "banner llm-test-ok" : "banner llm-test-err";
      out.textContent = data.message;
    } catch (err) {
      out.className = "banner llm-test-err";
      out.textContent = err.message || String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连接";
    }
  });

  // ── 顶部状态 ──

  function setLampItem(node, lampClass, text) {
    clear(node);
    node.appendChild(el("i", "lamp " + lampClass));
    node.appendChild(document.createTextNode(text));
  }

  async function initStatus() {
    try {
      const headers = getToken() ? { Authorization: "Bearer " + getToken() } : {};
      const resp = await fetch("/api/status", { headers });
      if (resp.status === 401) {
        state.authRequired = true;
        $("btn-token").classList.remove("hidden");
        openTokenModal(false);
        return;
      }
      const s = await resp.json();
      state.authRequired = Boolean(s.auth_required);
      $("btn-token").classList.toggle("hidden", !(s.auth_required || getToken()));

      if (s.search_mode === "direct") {
        setLampItem($("pill-searxng"), "lamp-ok", "直连模式");
      } else {
        setLampItem($("pill-searxng"), s.searxng_ready ? "lamp-ok" : "lamp-warn", s.searxng_ready ? "SearXNG 正常" : "SearXNG 未连接");
      }
      state.serverLlm = { configured: Boolean(s.llm_configured), model: s.llm_model || "" };
      refreshLlmStatus();

      if (s.default_max_results) {
        const sel = $("search-max-results");
        const val = String(s.default_max_results);
        if (!Array.from(sel.options).some((o) => o.value === val)) sel.appendChild(new Option(val, val));
        sel.value = val;
      }
      if (s.max_results_limit) {
        Array.from($("search-max-results").options).forEach((opt) => {
          if (Number(opt.value) > s.max_results_limit) opt.remove();
        });
      }
    } catch (_) {
      setLampItem($("pill-searxng"), "lamp-warn", "状态未知");
    }
  }

  // ── Tab 切换与快捷键 ──

  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((b) => {
      const active = b.dataset.tab === name;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    ["search", "research", "multi", "fetch"].forEach((t) => {
      $("panel-" + t).classList.toggle("hidden", t !== name);
    });
  }

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (e.key === "/" && !typing && $("panel-search") && !$("panel-search").classList.contains("hidden")) {
      e.preventDefault();
      switchTab("search");
      $("search-query").focus();
      $("search-query").select();
    }
    if (e.key === "Escape") {
      closeDrawer();
      closeTokenModal();
      closeLlmModal();
    }
  });

  // ── 安全关键词高亮 ──

  function escapeReg(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function extractTerms(query) {
    const set = [];
    const push = (w) => {
      w = String(w || "").trim();
      if (w.length >= 2 && !set.includes(w)) set.push(w);
    };
    String(query || "").split(/\s+/).forEach((part) => {
      const clean = part.replace(/^[^\u4e00-\u9fffa-zA-Z0-9]+|[^\u4e00-\u9fffa-zA-Z0-9]+$/g, "");
      push(clean);
      (clean.match(/[A-Za-z0-9]{2,}/g) || []).forEach(push);
    });
    set.sort((a, b) => b.length - a.length);
    return set.slice(0, 8);
  }

  function appendHighlighted(parent, text, terms) {
    const str = String(text || "");
    if (!terms.length || str.length > 2500) {
      parent.textContent = str;
      return;
    }
    const pattern = terms.map((t) => {
      const isAscii = /^[A-Za-z0-9]+$/.test(t);
      const esc = escapeReg(t);
      return isAscii ? "(?<![A-Za-z0-9])(" + esc + ")(?![A-Za-z0-9])" : "(" + esc + ")";
    }).join("|");
    const re = new RegExp(pattern, "gi");
    let last = 0;
    let m;
    while ((m = re.exec(str)) !== null) {
      if (m.index > last) parent.appendChild(document.createTextNode(str.slice(last, m.index)));
      parent.appendChild(el("mark", null, m[0]));
      last = m.index + m[0].length;
      if (m[0].length === 0) re.lastIndex++;
    }
    if (last < str.length) parent.appendChild(document.createTextNode(str.slice(last)));
  }

  // ── 结果行渲染 ──

  function buildResultRow(r, idx, terms, prevOrder) {
    const row = el("div", "result-row");
    if (prevOrder) {
      const prevIdx = prevOrder[r.url];
      if (prevIdx === undefined || Math.abs(prevIdx - idx) >= 2) row.classList.add("row-flash");
    }
    row.appendChild(el("div", "result-rank", String(idx + 1).padStart(2, "0")));

    const main = el("div", "result-main");
    const urlLine = el("div", "result-url-line");
    urlLine.appendChild(el("span", "result-domain", r.domain || (() => { try { return new URL(r.url).hostname; } catch (_) { return r.url; } })()));
    if (r.date) urlLine.appendChild(el("span", null, r.date));
    else if (r.published_at) urlLine.appendChild(el("span", null, String(r.published_at).slice(0, 10)));
    main.appendChild(urlLine);

    main.appendChild(makeExternalLink(r.title || r.url || "(无标题)", r.url, "result-title"));

    const meta = el("div", "result-meta");
    if (typeof r.score === "number") meta.appendChild(el("span", "mtag mtag-score", "相关度 " + r.score.toFixed(2)));
    if (r.engine) meta.appendChild(el("span", "mtag", r.engine));
    if (r.subquery) meta.appendChild(el("span", "mtag-plain", "子查询：" + r.subquery));
    main.appendChild(meta);

    if (r.snippet) {
      const p = el("p", "result-snippet");
      appendHighlighted(p, r.snippet, terms || []);
      main.appendChild(p);
    }
    row.appendChild(main);

    const side = el("div", "result-side");
    const btnFetch = el("button", "btn btn-outline btn-xs", "正文");
    btnFetch.type = "button";
    btnFetch.addEventListener("click", () => openDrawer(r.url));
    side.appendChild(btnFetch);
    row.appendChild(side);
    return row;
  }

  function renderSkeletons() {
    const box = $("search-results");
    clear(box);
    box.classList.remove("is-stale");
    for (let i = 0; i < 5; i++) {
      const row = el("div", "skel-row");
      row.appendChild(el("div", "skel-gutter"));
      const lines = el("div", "skel-lines");
      lines.appendChild(el("div", "skel-bar w50"));
      lines.appendChild(el("div", "skel-bar w95"));
      lines.appendChild(el("div", "skel-bar w80"));
      row.appendChild(lines);
      box.appendChild(row);
    }
  }

  // ── 搜索历史与 URL ──

  function getHistory() {
    try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]"); } catch (_) { return []; }
  }

  function renderHistory() {
    const list = getHistory();
    $("search-history-wrap").classList.toggle("hidden", list.length === 0);
    const box = $("search-history");
    clear(box);
    list.forEach((q) => {
      const chip = el("button", "history-chip", q);
      chip.type = "button";
      chip.title = q;
      chip.addEventListener("click", () => {
        $("search-query").value = q;
        switchTab("search");
        runSearch();
      });
      box.appendChild(chip);
    });
  }

  function pushHistory(q) {
    let list = getHistory().filter((x) => x !== q);
    list.unshift(q);
    list = list.slice(0, 10);
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(list)); } catch (_) {}
    renderHistory();
  }

  $("btn-clear-history").addEventListener("click", () => {
    try { localStorage.removeItem(HISTORY_KEY); } catch (_) {}
    renderHistory();
  });

  // ── 搜索流式进度面板 ──

  function groupLabel(raw) {
    const map = {
      bing: "Bing 必应",
      "360search": "360 搜索",
      baidu: "百度",
      sogou: "搜狗",
      duckduckgo: "DuckDuckGo",
      brave: "Brave",
      crossref: "Crossref",
      pubmed: "PubMed",
      semantic_scholar: "Semantic Scholar",
      arxiv: "arXiv",
      "baidu,sogou,360search": "国内引擎组",
      "bing,duckduckgo,brave": "国际引擎组",
    };
    return map[raw] || "指定引擎";
  }

  function buildSegBar(container, count) {
    clear(container);
    const segs = [];
    for (let i = 0; i < count; i++) {
      const s = el("div", "seg active");
      container.appendChild(s);
      segs.push(s);
    }
    return segs;
  }

  function startSearchTimer() {
    const t0 = Date.now();
    clearInterval(state.searchTimer);
    $("sp-elapsed").textContent = "0.0s";
    state.searchTimer = setInterval(() => {
      $("sp-elapsed").textContent = ((Date.now() - t0) / 1000).toFixed(1) + "s";
    }, 100);
  }

  function stopSearchTimer() {
    clearInterval(state.searchTimer);
    state.searchTimer = null;
  }

  function renderSearchList(prevOrder) {
    const terms = extractTerms($("search-query").value);
    const kw = $("filter-text").value.trim().toLowerCase();
    const minScore = Number($("filter-min-score").value) || 0;
    const filtered = state.allResults.filter((r) => {
      if ((r.score || 0) < minScore) return false;
      if (!kw) return true;
      const hay = ((r.title || "") + " " + (r.domain || "") + " " + (r.snippet || "")).toLowerCase();
      return hay.includes(kw);
    });

    const box = $("search-results");
    clear(box);
    box.classList.remove("is-stale");
    filtered.forEach((r, i) => box.appendChild(buildResultRow(r, i, terms, prevOrder)));
    if (!filtered.length && state.allResults.length) {
      box.appendChild(el("div", "empty-state", "当前筛选条件下无结果"));
    }
    $("filter-count").textContent = kw || minScore ? ("显示 " + filtered.length + "/" + state.allResults.length) : "";
  }

  $("filter-text").addEventListener("input", () => renderSearchList());
  $("filter-min-score").addEventListener("change", () => renderSearchList());
  $("btn-copy-md").addEventListener("click", () => copyText(state.llmMarkdown, "已复制 LLM Markdown"));
  $("btn-copy-json").addEventListener("click", () => {
    copyText(JSON.stringify(state.allResults, null, 2), "已复制 JSON");
  });

  $("form-search").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.searching && $("btn-search").dataset.mode === "cancel") {
      if (state.searchController) state.searchController.abort();
      return;
    }
    runSearch();
  });

  async function runSearch() {
    const query = $("search-query").value.trim();
    if (!query) return;

    if (state.searchController) state.searchController.abort();
    const controller = new AbortController();
    state.searchController = controller;
    state.searching = true;

    const btn = $("btn-search");
    btn.dataset.mode = "cancel";
    btn.textContent = "中止";

    // 进度面板复位
    const panel = $("search-progress");
    panel.classList.remove("hidden");
    panel.open = true;
    const cursor = $("sp-cursor");
    cursor.className = "cursor-block running";
    $("sp-stage").textContent = "检索中";
    clear($("sp-sources"));
    clear($("sp-segments"));
    state.srcRows = {};
    state.segEls = {};
    startSearchTimer();

    // 保留上次结果，直到新来源流式返回预览再替换
    const hasOld = state.allResults.length > 0;
    showBanner($("search-banner"), "");
    if (hasOld) {
      $("search-results").classList.add("is-stale");
    } else {
      $("search-toolbar").classList.add("hidden");
      renderSkeletons();
    }

    const body = {
      query,
      category: $("search-category").value,
      region: $("search-region").value,
      time_range: $("search-time-range").value || null,
      max_results: Number($("search-max-results").value),
      sort_by: $("search-sort-by").value,
      max_per_domain: Number($("search-max-per-domain").value),
      engines: $("search-engines").value.trim() || null,
      include_domains: $("search-include-domains").value.trim() || null,
      exclude_domains: $("search-exclude-domains").value.trim() || null,
      dedup: $("search-dedup").checked,
      rewrite: $("search-rewrite").checked,
    };

    try {
      await postSSE("/api/search/stream", body, {
        stage: (d) => {
          if (d.stage === "fetch") {
            const labels = (d.groups || []).concat((d.commercial_backends || []).map((b) => "backend:" + b));
            const srcBox = $("sp-sources");
            clear(srcBox);
            labels.forEach((label, i) => {
              const row = el("div", "src-row");
              row.dataset.state = "running";
              row.appendChild(el("span", "src-tag", "进行中"));
              const nameEl = el("span", "src-name", label);
              if (!label.startsWith("backend:")) nameEl.textContent = groupLabel(label);
              row.appendChild(nameEl);
              row.appendChild(el("span", "src-stat", "请求中"));
              srcBox.appendChild(row);
              state.srcRows[label] = row;
            });
            state.segEls = buildSegBar($("sp-segments"), labels.length);
            $("sp-stage").textContent = "检索中（0/" + labels.length + " 个来源）";
          } else if (d.stage === "ranking") {
            $("sp-stage").textContent = "正在融合排序…";
          }
        },
        backend_done: (d) => {
          const row = state.srcRows[d.source];
          if (row) {
            row.dataset.state = d.ok ? "done" : "error";
            row.querySelector(".src-tag").textContent = d.ok ? "已返回" : "异常";
            row.querySelector(".src-stat").textContent = d.ok ? (d.count + " 条") : "超时/失败";
          }
          if (d.sources_done <= state.segEls.length) {
            const seg = state.segEls[d.sources_done - 1];
            if (seg) { seg.classList.remove("active"); seg.classList.add("done"); }
          }
          $("sp-stage").textContent = "已返回 " + d.sources_done + "/" + d.sources_total + " 个来源";
        },
        partial: (d) => {
          if (d.results && d.results.length) {
            state.allResults = d.results;
            renderSearchList();
            $("search-toolbar").classList.remove("hidden");
            $("st-summary").textContent = "实时预览 " + d.results.length + " 条";
            $("sp-stage").textContent = "实时预览 " + d.results.length + " 条（已返回 " + d.sources_done + "/" + d.sources_total + " 个来源）";
            cursor.className = "cursor-block running";
          }
        },
        result: (data) => {
          stopSearchTimer();
          const prevOrder = {};
          state.allResults.forEach((r, i) => { prevOrder[r.url] = i; });
          state.allResults = data.results || [];
          state.llmMarkdown = data.llm_markdown || "";

          renderSearchList(prevOrder);
          $("search-toolbar").classList.remove("hidden");
          const bits = ["共 " + data.count + " 条", ((data.elapsed_ms || 0) / 1000).toFixed(2) + "s"];
          if (data.cache_hit) bits.push("缓存");
          $("st-summary").textContent = bits.join(" · ");

          // 完成后收起进度面板，页面只保留一行数据摘要与结果列表
          panel.classList.add("hidden");
          panel.open = false;

          if (data.errors && data.errors.length) {
            const b = $("search-banner");
            showBanner(b, "部分来源未返回，已合并其余结果。", "info");
            b.title = data.errors.join("\n");
          } else if (!data.count) {
            showBanner($("search-banner"), "未找到相关结果，可换关键词或放宽时间范围。", "info");
          } else {
            showBanner($("search-banner"), "");
          }

          pushHistory(query);
          try {
            const u = new URL(window.location.href);
            u.searchParams.set("q", query);
            window.history.replaceState({}, "", u);
          } catch (_) {}
        },
      });
    } catch (err) {
      stopSearchTimer();
      panel.classList.add("hidden");
      panel.open = false;
      if (err.name === "AbortError") {
        if (state.allResults.length && $("search-results").children.length && !$("search-results").querySelector(".skel-row")) {
          renderSearchList();
          showBanner($("search-banner"), "已中止，保留当前显示的 " + state.allResults.length + " 条结果。", "info");
        } else {
          clear($("search-results"));
          showBanner($("search-banner"), "");
        }
      } else {
        if (!state.allResults.length) clear($("search-results"));
        else renderSearchList();
        showBanner($("search-banner"), err.message || String(err), "error");
      }
    } finally {
      state.searching = false;
      btn.dataset.mode = "search";
      btn.textContent = "搜索";
      if (state.searchController === controller) state.searchController = null;
    }
  }

  // ── 正文阅读抽屉 ──

  function openDrawer(url) {
    state.drawer.url = url || "";
    state.drawer.startIndex = 0;
    $("drawer-url").textContent = url || "";
    $("drawer-url").href = safeHttpUrl(url) || "#";
    $("drawer-backdrop").classList.remove("hidden");
    $("drawer").classList.remove("hidden");
    loadDrawerContent();
  }

  function closeDrawer() {
    $("drawer-backdrop").classList.add("hidden");
    $("drawer").classList.add("hidden");
  }

  async function loadDrawerContent() {
    if (!state.drawer.url || state.drawer.loading) return;
    state.drawer.loading = true;
    const box = $("drawer-content");
    box.textContent = "正在抓取网页正文…";
    $("btn-drawer-next").disabled = true;
    $("btn-drawer-prev").disabled = state.drawer.startIndex <= 0;

    const maxChars = Number($("drawer-max-chars").value);
    try {
      const data = await apiFetch("/api/fetch", {
        body: JSON.stringify({
          url: state.drawer.url,
          max_chars: maxChars,
          start_index: state.drawer.startIndex,
          format: $("drawer-format").value,
        }),
      });
      const item = (data.items && data.items[0]) || { text: "(无内容)" };
      state.drawer.text = item.text || "";
      box.textContent = state.drawer.text;
      $("btn-drawer-next").disabled = state.drawer.text.length < maxChars * 0.85;
    } catch (err) {
      box.textContent = "抓取失败：" + (err.message || err);
    } finally {
      state.drawer.loading = false;
      $("btn-drawer-prev").disabled = state.drawer.startIndex <= 0;
    }
  }

  $("btn-drawer-close").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);
  $("drawer-format").addEventListener("change", () => { state.drawer.startIndex = 0; loadDrawerContent(); });
  $("drawer-max-chars").addEventListener("change", () => { state.drawer.startIndex = 0; loadDrawerContent(); });
  $("btn-drawer-prev").addEventListener("click", () => {
    state.drawer.startIndex = Math.max(0, state.drawer.startIndex - Number($("drawer-max-chars").value));
    loadDrawerContent();
  });
  $("btn-drawer-next").addEventListener("click", () => {
    state.drawer.startIndex += Number($("drawer-max-chars").value);
    loadDrawerContent();
  });
  $("btn-drawer-copy").addEventListener("click", () => copyText(state.drawer.text, "已复制正文"));

  // ── 研究（流式阶段 + 证据先行展示） ──

  function rpElapsed() {
    return "[" + ((Date.now() - state.researchT0) / 1000).toFixed(1) + "s]";
  }

  function rpLog(text, cls) {
    const box = $("rp-log");
    const line = el("div", "tp-line");
    line.appendChild(el("span", "tp-ts", rpElapsed()));
    line.appendChild(el("span", cls || "", text));
    box.appendChild(line);
    box.scrollTop = box.scrollHeight;
  }

  function startResearchTimer() {
    state.researchT0 = Date.now();
    clearInterval(state.researchTimer);
    $("rp-elapsed").textContent = "0.0s";
    state.researchTimer = setInterval(() => {
      $("rp-elapsed").textContent = ((Date.now() - state.researchT0) / 1000).toFixed(1) + "s";
    }, 100);
  }

  function stopResearchProgress(finalState) {
    clearInterval(state.researchTimer);
    state.researchTimer = null;
    $("rp-cursor").className = "cursor-block cursor-on-dark" + (finalState === "done" ? " done" : "");
    $("btn-research").disabled = false;
    $("btn-research-cancel").classList.add("hidden");
    state.researchController = null;
  }

  function renderSubqueries(subqueries) {
    const box = $("research-subqueries");
    clear(box);
    if (!subqueries || !subqueries.length) {
      box.classList.add("hidden");
      return;
    }
    box.appendChild(el("span", "subquery-label", "子查询"));
    subqueries.forEach((sq) => box.appendChild(el("span", "subquery-chip", sq)));
    box.classList.remove("hidden");
  }

  function renderRichTextSafe(container, text, onCiteClick) {
    clear(container);
    String(text || "").split("\n").forEach((line) => {
      let content = line;
      let cls = "answer-line";
      const hm = line.match(/^(#{1,4})\s+(.*)$/);
      if (hm) { content = hm[2]; cls = "answer-h3"; }
      else if (/^[-*]\s+/.test(line)) { content = line.replace(/^[-*]\s+/, ""); }

      const row = el("div", cls);
      content.split(/(\*\*[^*]+\*\*)/g).forEach((part) => {
        if (!part) return;
        const isBold = part.startsWith("**") && part.endsWith("**");
        const inner = isBold ? part.slice(2, -2) : part;
        const host = isBold ? el("strong") : null;
        inner.split(/(\[\d{1,3}\])/g).forEach((cp) => {
          if (!cp) return;
          const m = cp.match(/^\[(\d{1,3})\]$/);
          if (m) {
            const id = Number(m[1]);
            const btn = el("button", "cite-ref", cp);
            btn.type = "button";
            btn.addEventListener("click", () => onCiteClick(id));
            if (host) host.appendChild(btn); else row.appendChild(btn);
          } else if (host) {
            host.appendChild(document.createTextNode(cp));
          } else {
            row.appendChild(document.createTextNode(cp));
          }
        });
        if (host) row.appendChild(host);
      });
      container.appendChild(row);
    });
  }

  function renderCitationRows(citations) {
    const jumpToCitation = (id) => {
      const target = document.getElementById("cite-" + id);
      if (target) {
        target.scrollIntoView({ block: "start" });
        target.classList.remove("highlight-flash");
        void target.offsetWidth;
        target.classList.add("highlight-flash");
      }
    };
    const wrap = el("div");
    citations.forEach((c) => {
      const card = el("div", "result-row citation-row");
      card.id = "cite-" + c.id;
      card.appendChild(el("div", "result-rank", "[" + c.id + "]"));
      const main = el("div", "result-main");
      main.appendChild(makeExternalLink(c.title || c.url, c.url, "result-title"));

      const meta = el("div", "result-meta");
      meta.appendChild(el("span", "mtag-plain", c.url));
      if (c.subquery) meta.appendChild(el("span", "mtag", "子查询：" + c.subquery));
      main.appendChild(meta);

      if (c.injection_warnings && c.injection_warnings.length) {
        const w = el("div", "banner banner-error");
        showBanner(w, "安全提示：该来源含疑似提示注入话术，已按不可信数据处理（" + c.injection_warnings.slice(0, 2).join("；") + "）", "warn");
        main.appendChild(w);
      }
      main.appendChild(el("p", "result-snippet citation-snippet", c.snippet || ""));
      card.appendChild(main);

      const side = el("div", "result-side");
      const btnFetch = el("button", "btn btn-outline btn-xs", "全文");
      btnFetch.type = "button";
      btnFetch.addEventListener("click", () => openDrawer(c.url));
      side.appendChild(btnFetch);
      card.appendChild(side);
      wrap.appendChild(card);
    });
    return { node: wrap, jumpToCitation };
  }

  $("form-research").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.researchController) state.researchController.abort();
    const query = $("research-query").value.trim();
    if (!query) return;

    const controller = new AbortController();
    state.researchController = controller;
    $("btn-research").disabled = true;
    $("btn-research-cancel").classList.remove("hidden");
    $("research-progress").classList.remove("hidden");
    $("rp-cursor").className = "cursor-block cursor-on-dark";
    $("rp-stage").textContent = "正在拆解研究问题…";
    clear($("rp-log"));
    const segs = buildSegBar($("rp-segments"), 4);
    state.rpSegEls = segs;
    state.rpSegEls.forEach((s) => s.classList.remove("active"));
    segs[0].classList.add("active");
    startResearchTimer();

    showBanner($("research-status-banner"), "", "");
    const resultBox = $("research-result");
    const hadOld = resultBox.children.length > 0;
    if (hadOld) resultBox.style.opacity = "0.55";

    const body = {
      query,
      max_sources: Number($("research-max-sources").value),
      max_subqueries: Number($("research-max-subqueries").value),
      max_chars: Number($("research-max-chars").value),
      category: $("research-category").value,
      time_range: $("research-time-range").value || null,
      region: $("research-region").value,
    };

    try {
      await postSSE("/api/research/stream", body, {
        subqueries: (d) => {
          segs[0].classList.remove("active"); segs[0].classList.add("done");
          segs[1].classList.add("active");
          renderSubqueries(d.subqueries);
          $("rp-stage").textContent = "子查询已拆解（" + (d.subqueries || []).length + " 个），正在并行检索…";
          rpLog("拆解子查询：" + (d.subqueries || []).join(" | "));
        },
        searched: (d) => {
          rpLog("候选检索完成：共 " + d.candidate_count + " 条候选页面");
        },
        fetch_start: (d) => {
          segs[1].classList.remove("active"); segs[1].classList.add("done");
          segs[2].classList.add("active");
          $("rp-stage").textContent = "正在抓取网页正文（0/" + d.total + "）…";
          rpLog("开始抓取 " + d.total + " 个候选来源的正文");
          if (d.total > 0) {
            state.rpSegEls = buildSegBar($("rp-segments"), d.total);
          }
        },
        source_fetched: (d) => {
          $("rp-stage").textContent = "正在抓取网页正文（" + d.done + "/" + d.total + "）…";
          if (d.done <= state.rpSegEls.length) {
            const s = state.rpSegEls[d.done - 1];
            s.classList.remove("active");
            s.classList.add(d.ok ? "done" : "fail");
          }
          rpLog("[" + (d.ok ? "OK" : "FAIL") + "] " + d.done + "/" + d.total + "  " + (d.title || d.url), d.ok ? "tp-ok" : "tp-fail");
        },
        citations_ready: (d) => {
          if (state.rpSegEls.length) {
            state.rpSegEls.forEach((s) => { s.classList.remove("active"); s.classList.add("done"); });
          }
          $("research-result").style.opacity = "1";
          clear(resultBox);
          const notice = el("div", "banner banner-info",
            "已找到 " + (d.citations || []).length + " 篇来源，正在生成答案…");
          resultBox.appendChild(notice);
          resultBox.appendChild(renderCitationRows(d.citations || []).node);
          resultBox.dataset.citationsRendered = "1";
          showBanner($("research-status-banner"), "", "");
          rpLog("引用证据整理完成，共 " + d.count + " 篇");
        },
        llm_start: (d) => {
          const modelName = d.model || "DeepSeek";
          $("rp-stage").textContent = d.llm_enabled ? "正在调用 " + modelName + " 生成答案…" : "正在汇总证据包…";
          if (d.llm_enabled) rpLog("正在调用 " + modelName + " 生成带引用的模型答案…");
        },
        result: (data) => {
          $("research-result").style.opacity = "1";
          clear(resultBox);
          renderSubqueries(data.subqueries);

          const llmWarnings = (!data.used_llm && data.warnings) ? data.warnings.filter((w) => String(w).includes("LLM")) : [];
          if (llmWarnings.length) {
            showBanner($("research-status-banner"), llmWarnings.join("；") + "。可点击右上角「LLM 设置」检查 Key 或测试连接。", "error");
          } else if (data.errors && data.errors.length) {
            showBanner($("research-status-banner"), "部分来源抓取失败（已跳过）：" + data.errors.slice(0, 2).join("；"), "warn");
          } else {
            showBanner($("research-status-banner"), "");
          }

          if (data.answer) {
            const ans = el("div", "answer-block");
            ans.appendChild(el("div", "answer-kicker", data.llm_model ? ("研究答案 · " + data.llm_model) : "研究答案"));
            const bodyEl = el("div", "answer-body");
            const jump = (id) => {
              const t = document.getElementById("cite-" + id);
              if (t) {
                t.scrollIntoView({ block: "start" });
                t.classList.remove("highlight-flash");
                void t.offsetWidth;
                t.classList.add("highlight-flash");
              }
            };
            renderRichTextSafe(bodyEl, data.answer, jump);
            ans.appendChild(bodyEl);
            resultBox.appendChild(ans);
          } else {
            const info = el("div", "banner");
            showBanner(info, data.llm_configured
              ? "未返回模型答案，以下为证据包。"
              : "证据包（未启用 LLM 答案生成）", "info");
            resultBox.appendChild(info);
          }

          const citations = data.citations || [];
          const head = el("div", "section-head");
          head.appendChild(el("span", null, "引用来源（" + citations.length + " 篇）· 耗时 " + (data.elapsed_ms || 0) + " ms" + (data.reranked ? " · 已重排" : "")));
          const btns = el("span", "meta-actions");
          const bCopy = el("button", "btn btn-outline btn-xs", "复制 Markdown");
          bCopy.type = "button";
          bCopy.addEventListener("click", () => copyText(data.markdown || "", "已复制 Markdown"));
          const bDl = el("button", "btn btn-outline btn-xs", "导出 .md");
          bDl.type = "button";
          bDl.addEventListener("click", () => downloadText("research-" + Date.now() + ".md", data.markdown || ""));
          btns.appendChild(bCopy);
          btns.appendChild(bDl);
          head.appendChild(btns);
          resultBox.appendChild(head);

          if (citations.length) resultBox.appendChild(renderCitationRows(citations).node);
          else if (!data.answer) resultBox.appendChild(el("div", "empty-state", "未获得可核验来源，请尝试放宽时间范围或更换关键词。"));

          $("rp-stage").textContent = "研究完成";
          $("rp-elapsed").textContent = ((data.elapsed_ms || 0) / 1000).toFixed(1) + "s";
          state.rpSegEls.forEach((s) => { s.classList.remove("active"); s.classList.add("done"); });
          rpLog("研究流程结束");
          stopResearchProgress("done");
        },
      }, controller.signal, llmRequestHeaders());
    } catch (err) {
      $("research-result").style.opacity = "1";
      if (err.name === "AbortError") {
        showBanner($("research-status-banner"), "已中止，保留当前已显示内容。", "info");
        $("rp-stage").textContent = "已中止";
      } else {
        if (!resultBox.dataset.citationsRendered) clear(resultBox);
        showBanner($("research-status-banner"), err.message || String(err), "error");
        $("rp-stage").textContent = "任务中断";
      }
    } finally {
      resultBox.style.opacity = "1";
      stopResearchProgress("stopped");
    }
  });

  $("btn-research-cancel").addEventListener("click", () => {
    if (state.researchController) state.researchController.abort();
  });

  // ── 批量搜索 ──

  $("form-multi").addEventListener("submit", async (e) => {
    e.preventDefault();
    const queries = $("multi-queries").value.split("\n").map((q) => q.trim()).filter(Boolean);
    if (!queries.length) return;

    const btn = $("btn-multi");
    btn.disabled = true;
    btn.textContent = "并行检索中…";
    showBanner($("multi-banner"), "正在并行执行 " + queries.length + " 组查询…", "info");
    const container = $("multi-results");
    clear(container);

    try {
      const data = await apiFetch("/api/search/multi", {
        body: JSON.stringify({
          queries,
          max_results: Number($("multi-max-results").value),
          region: $("multi-region").value,
          time_range: $("multi-time-range").value || null,
        }),
      });
      clear(container);
      showBanner($("multi-banner"), "");
      data.groups.forEach((g, gi) => {
        const det = el("details", "group-block");
        det.open = true;
        const sum = el("summary");
        sum.appendChild(el("span", null, String(gi + 1).padStart(2, "0") + "  " + g.query));
        sum.appendChild(el("span", "group-count", g.count + " 条"));
        det.appendChild(sum);
        const body = el("div", "group-body");
        if (g.errors && g.errors.length) {
          const b = el("div", "banner");
          showBanner(b, g.errors.slice(0, 2).join("；"), "warn");
          body.appendChild(b);
        }
        if (g.results.length) {
          g.results.forEach((r, i) => body.appendChild(buildResultRow(r, i, extractTerms(g.query))));
        } else {
          body.appendChild(el("div", "empty-state", "该查询无结果"));
        }
        det.appendChild(body);
        container.appendChild(det);
      });
    } catch (err) {
      showBanner($("multi-banner"), err.message || String(err), "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "并行搜索";
    }
  });

  // ── 抓取 / 爬取 ──

  document.querySelectorAll("input[name='fetch-mode']").forEach((radio) => {
    radio.addEventListener("change", () => {
      const mode = document.querySelector("input[name='fetch-mode']:checked").value;
      $("fetch-urls-wrap").classList.toggle("hidden", mode !== "fetch");
      $("crawl-url-wrap").classList.toggle("hidden", mode !== "crawl");
      $("crawl-params").classList.toggle("hidden", mode !== "crawl");
      $("fetch-start-wrap").classList.toggle("hidden", mode !== "fetch");
      $("fetch-urls").required = mode === "fetch";
      $("crawl-url").required = mode === "crawl";
      $("btn-fetch").textContent = mode === "fetch" ? "开始抓取" : "开始爬取";
    });
  });

  $("form-fetch").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mode = document.querySelector("input[name='fetch-mode']:checked").value;
    const btn = $("btn-fetch");
    btn.disabled = true;
    btn.textContent = "正在处理…";
    const container = $("fetch-results");
    showBanner($("fetch-banner"), mode === "fetch" ? "正在抓取网页正文…" : "正在同域爬取页面，最长可能数十秒…", "info");
    clear(container);

    try {
      if (mode === "fetch") {
        const urls = $("fetch-urls").value.split("\n").map((u) => u.trim()).filter(Boolean);
        const data = await apiFetch("/api/fetch", {
          body: JSON.stringify({
            url: urls,
            max_chars: Number($("fetch-max-chars").value),
            start_index: Number($("fetch-start-index").value) || 0,
            format: $("fetch-format").value,
          }),
        });
        showBanner($("fetch-banner"), "");
        (data.items || []).forEach((it) => {
          const card = el("div", "fetch-item");
          const head = el("div", "fetch-item-head");
          head.appendChild(makeExternalLink(it.url, it.url, "fetch-item-url"));
          const bCopy = el("button", "btn btn-outline btn-xs", "复制本节");
          bCopy.type = "button";
          bCopy.addEventListener("click", () => copyText(it.text || "", "已复制本页内容"));
          head.appendChild(bCopy);
          card.appendChild(head);
          card.appendChild(el("div", "reader-text", it.text || "(无内容)"));
          container.appendChild(card);
        });
      } else {
        const data = await apiFetch("/api/crawl", {
          body: JSON.stringify({
            url: $("crawl-url").value.trim(),
            max_pages: Number($("crawl-max-pages").value),
            max_depth: Number($("crawl-max-depth").value),
            max_chars: Number($("fetch-max-chars").value),
            format: $("fetch-format").value,
          }),
        });
        showBanner($("fetch-banner"), "");
        (data.items || []).forEach((it) => {
          const card = el("div", "fetch-item");
          const head = el("div", "fetch-item-head");
          head.appendChild(makeExternalLink(it.url, it.url, "fetch-item-url"));
          const bCopy = el("button", "btn btn-outline btn-xs", "复制本节");
          bCopy.type = "button";
          bCopy.addEventListener("click", () => copyText(it.text || "", "已复制本页内容"));
          head.appendChild(bCopy);
          card.appendChild(head);
          card.appendChild(el("div", "reader-text", it.text || "(无内容)"));
          container.appendChild(card);
        });
      }
      if (!container.children.length) container.appendChild(el("div", "empty-state", "未抓取到任何页面。"));
    } catch (err) {
      showBanner($("fetch-banner"), err.message || String(err), "error");
    } finally {
      btn.disabled = false;
      btn.textContent = mode === "fetch" ? "开始抓取" : "开始爬取";
    }
  });

  // ── 令牌弹窗 ──

  $("btn-token").addEventListener("click", () => openTokenModal(false));
  $("btn-token-cancel").addEventListener("click", closeTokenModal);
  $("btn-token-save").addEventListener("click", () => {
    const tok = $("token-input").value.trim();
    setToken(tok);
    closeTokenModal();
    toast(tok ? "令牌已保存" : "令牌已清除");
    initStatus();
  });
  $("btn-token-clear").addEventListener("click", () => {
    setToken("");
    closeTokenModal();
    toast("已清除令牌");
    initStatus();
  });

  // 初始加载：支持 ?q= 直达链接与最近检索记录
  renderHistory();
  initStatus();
  try {
    const initialQ = new URLSearchParams(window.location.search).get("q");
    if (initialQ) {
      $("search-query").value = initialQ;
      runSearch();
    }
  } catch (_) {}
})();
