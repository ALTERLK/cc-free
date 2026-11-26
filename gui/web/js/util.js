/* Shared helpers: namespace, DOM builder, icons, path/time formatting, safe storage. Classic script (works from file://). */
(function () {
  "use strict";
  const CF = (window.CF = window.CF || {});

  /* macOS: the same page in a Mac window. Texts written for Windows are worded for the Mac by CF.os - our own UI
     texts only (settings, cards, tooltips), never a message, a file or anything the model wrote. */
  CF.MAC = /Mac/.test(navigator.platform || "") || /Macintosh/.test(navigator.userAgent || "");
  CF.os = (s) => {
    if (!CF.MAC || s == null) return s;
    return String(s)
      .replace(/Ctrl\+Alt\+Q/g, "⌃⌥Q")                         // computer control's stop key: the real Control key
      .replace(/Ctrl\+Shift\+([A-Z])/g, "⌘⇧$1")
      .replace(/Ctrl\+([A-Z])(?![A-Za-z])/g, "⌘$1")
      .replace(/终端、注册表编辑器、任务管理器/g, "终端、钥匙串访问、系统设置、活动监视器")
      .replace(/ ?Windows 通知/g, "系统通知")
      .replace(/「经验包」（Windows 路径、/g, "「经验包」（路径、")
      .replace(/([\w>])\\(?=[\w<])/g, "$1/")                       // gui\experience.json, projects\<项目>\memory
      .replace(/\b(app|engines)\\(?=[，。\s"]|$)/g, "$1/");
  };

  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  CF.esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ESC[c]);

  /* h("div", {class, text, html, on:{click}, hidden, ...attrs}, ...children) -> Element. `html` is only ever used with strings built here. */
  CF.h = function (tag, props, ...kids) {
    const el = document.createElement(tag);
    if (props) {
      for (const k in props) {
        const v = props[k];
        if (v == null || v === false) continue;
        if (k === "class") el.className = v;
        else if (k === "html") el.innerHTML = v;
        else if (k === "text") el.textContent = v;
        else if (k === "on") for (const ev in v) el.addEventListener(ev, v[ev]);
        else if (k === "style") el.style.cssText = v;
        else el.setAttribute(k, v === true ? "" : v);
      }
    }
    const add = (c) => {
      if (c == null || c === false) return;
      if (Array.isArray(c)) c.forEach(add);
      else el.append(c.nodeType ? c : document.createTextNode(String(c)));
    };
    kids.forEach(add);
    return el;
  };

  const P = {
    chev: '<path d="M6 3.5l4.5 4.5L6 12.5"/>',
    chevl: '<path d="M10 3.5L5.5 8l4.5 4.5"/>',
    fork: '<circle cx="4.5" cy="3.5" r="1.5"/><circle cx="11.5" cy="3.5" r="1.5"/><circle cx="8" cy="12.5" r="1.5"/><path d="M4.5 5v1.2a2 2 0 002 2h3a2 2 0 002-2V5M8 8.2V11"/>',
    chevd: '<path d="M3.5 6l4.5 4.5L12.5 6"/>',
    eye: '<path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8 12.1 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>',
    gauge: '<path d="M2.6 11.5a5.6 5.6 0 1110.8 0"/><path d="M8 9.2l2.6-3"/><circle cx="8" cy="9.6" r=".9" fill="currentColor" stroke="none"/>',
    key: '<circle cx="5" cy="10.5" r="2.6"/><path d="M6.9 8.6L13 2.5M10.8 4.7l1.6 1.6M9.2 6.3l1.2 1.2"/>',
    check: '<path d="M3 8.5l3.2 3.2L13 4.5"/>',
    x: '<path d="M4 4l8 8M12 4l-8 8"/>',
    plus: '<path d="M8 3v10M3 8h10"/>',
    plug: '<path d="M5.5 2v3M10.5 2v3M3.8 5h8.4v2.4a4.2 4.2 0 01-8.4 0zM8 11.6V14"/>',
    arrowup: '<path d="M8 13V3.5M3.8 7.5L8 3.3l4.2 4.2"/>',
    stop: '<rect x="4" y="4" width="8" height="8" rx="1.6" fill="currentColor" stroke="none"/>',
    play: '<path d="M5 3.4l7 4.6-7 4.6z" fill="currentColor" stroke="none"/>',
    replay: '<path d="M2.8 8a5.2 5.2 0 109.6-2.8M13 2.4v3.3H9.7"/>',
    terminal: '<path d="M2.5 4.5L6.5 8l-4 3.5M8 12h5.5"/>',
    file: '<path d="M4 2h5l3 3v8.5a.5.5 0 01-.5.5h-7a.5.5 0 01-.5-.5v-11A.5.5 0 014 2zM9 2v3h3"/>',
    fileplus: '<path d="M4 2h5l3 3v8.5a.5.5 0 01-.5.5h-7a.5.5 0 01-.5-.5v-11A.5.5 0 014 2zM9 2v3h3M8 7.6v3.8M6.1 9.5h3.8"/>',
    pencil: '<path d="M11 2.5l2.5 2.5-7.9 7.9-3.1.6.6-3.1z"/>',
    pin: '<path d="M5.5 2.5h5M6.5 2.5v3.6L4.5 9h7L9.5 6.1V2.5M8 9v4.5"/>',
    search: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2l3.3 3.3"/>',
    sidebar: '<rect x="2" y="3" width="12" height="10" rx="2"/><path d="M6 3v10"/>',
    panel: '<rect x="2" y="3" width="12" height="10" rx="2"/><path d="M10 3v10"/>',
    sun: '<circle cx="8" cy="8" r="2.6"/><path d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"/>',
    moon: '<path d="M13 9.6A5.4 5.4 0 016.4 3 5.4 5.4 0 108 13.4a5.4 5.4 0 005-3.8z"/>',
    sliders: '<path d="M2.5 5h6M11.5 5h2M2.5 11h2M7.5 11h6"/><circle cx="10" cy="5" r="1.5"/><circle cx="6" cy="11" r="1.5"/>',
    folder: '<path d="M2 4.6a1.1 1.1 0 011.1-1.1h2.7l1.4 1.5h5.7A1.1 1.1 0 0114 6.1v5.8a1.1 1.1 0 01-1.1 1.1H3.1A1.1 1.1 0 012 11.9z"/>',
    external: '<path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5M11.5 9.5v3a1 1 0 01-1 1h-7a1 1 0 01-1-1v-7a1 1 0 011-1h3"/>',
    refresh: '<path d="M13 8a5 5 0 11-1.5-3.6M13 2.5v3h-3"/>',
    shield: '<path d="M8 1.8l5 1.9v4c0 3-2.1 5-5 6.2-2.9-1.2-5-3.2-5-6.2v-4z"/>',
    wrench: '<path d="M10.5 2.5a3.2 3.2 0 00-3 4.3L2.7 11.6a1.4 1.4 0 002 2L9.5 8.8a3.2 3.2 0 004.3-3l-2 2-1.9-.5-.5-1.9z"/>',
    globe: '<circle cx="8" cy="8" r="6"/><path d="M2 8h12M8 2c2 2 2 10 0 12M8 2c-2 2-2 10 0 12"/>',
    menu: '<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/>',
    warn: '<path d="M8 2.5l6 10.5H2z"/><path d="M8 6.8v3M8 11.5v.1"/>',
    info: '<circle cx="8" cy="8" r="6"/><path d="M8 7.2v3.6M8 5.2v.1"/>',
    logo: '<circle cx="8" cy="8" r="5.4" stroke-dasharray="24 10" transform="rotate(-55 8 8)" stroke-width="1.8"/><circle cx="8.3" cy="8" r="1.2" fill="currentColor" stroke="none"/>',
    list: '<path d="M6 4h7.5M6 8h7.5M6 12h7.5"/><path d="M2.6 4h.01M2.6 8h.01M2.6 12h.01" stroke-width="2"/>',
    help: '<circle cx="8" cy="8" r="6"/><path d="M6.3 6.3a1.8 1.8 0 113.2 1.1c-.7.6-1.5.9-1.5 1.8M8 11.5v.1"/>',
    down: '<path d="M8 3v9.5M3.8 8.6L8 12.8l4.2-4.2"/>',
    more: '<path d="M3.5 8h.01M8 8h.01M12.5 8h.01" stroke-width="2.4"/>',
    trash: '<path d="M3 4.5h10M6.4 4.5V3h3.2v1.5M4.4 4.5l.6 8.2a1 1 0 001 .9h4a1 1 0 001-.9l.6-8.2M6.9 7v4M9.1 7v4"/>',
    download: '<path d="M8 2.5v7.6M4.8 7.2L8 10.4l3.2-3.2M3 13h10"/>',
    box: '<path d="M2.5 4.8L8 2.2l5.5 2.6v6.4L8 13.8l-5.5-2.6zM2.5 4.8L8 7.4l5.5-2.6M8 7.4v6.4"/>',
    ghost: '<path d="M3.2 13.2V7.4a4.8 4.8 0 019.6 0v5.8l-1.6-1.2-1.6 1.2L8 12l-1.6 1.2L4.8 12z"/><path d="M6.2 7.2h.01M9.8 7.2h.01" stroke-width="2.2"/>',
    clock: '<circle cx="8" cy="8" r="6"/><path d="M8 4.6V8l2.4 1.6"/>',
    undo: '<path d="M5.6 3.6L2.8 6.4l2.8 2.8"/><path d="M3 6.4h6.4a3.6 3.6 0 010 7.2H7.2"/>',
    bolt: '<path d="M9 1.8L3.6 9h4l-1 5.2L12.4 7h-4z"/>',
    activity: '<path d="M1.8 8.4h2.6l1.8-4.6 3.2 8.6 1.8-4h3"/>',
    copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V3.6a1.1 1.1 0 00-1.1-1.1H3.6a1.1 1.1 0 00-1.1 1.1v5.8a1.1 1.1 0 001.1 1.1h1.9"/>',
    clip: '<path d="M13 7.4l-5.1 5.1a3.1 3.1 0 01-4.4-4.4l5.6-5.6a2.1 2.1 0 013 3l-5.6 5.5a1 1 0 01-1.5-1.5l5-5"/>',
    monitor: '<rect x="1.8" y="2.6" width="12.4" height="8.4" rx="1.4"/><path d="M5.6 13.6h4.8M8 11v2.6"/>',
    sparkle: '<path d="M7 2.2l1.2 3.4 3.4 1.2-3.4 1.2L7 11.4 5.8 8 2.4 6.8 5.8 5.6z"/><path d="M12.2 9.6l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z"/>',
    image: '<rect x="2" y="3" width="12" height="10" rx="1.8"/><circle cx="5.8" cy="6.6" r="1.2"/><path d="M2.4 11.6l3.4-3 2.6 2.2 2.2-1.8 3 2.6"/>',
  };
  CF.icon = (name, cls) => '<svg class="ic' + (cls ? " " + cls : "") + '" viewBox="0 0 16 16" aria-hidden="true">' + (P[name] || "") + "</svg>";
  CF.iconEl = (name, cls) => {
    const t = document.createElement("template");
    t.innerHTML = CF.icon(name, cls);
    return t.content.firstChild;
  };

  CF.store = {
    get(k, d) { try { const v = localStorage.getItem("ccfree." + k); return v == null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("ccfree." + k, v); } catch (e) { /* storage may be blocked */ } },
    del(k) { try { localStorage.removeItem("ccfree." + k); } catch (e) { /* storage may be blocked */ } },
  };

  /* The five permission modes (PROTOCOL 16; the backend's MODES). 自动 and 跳过权限确认 are answered by cc-free itself. */
  CF.MODE_INFO = {
    auto: { label: "自动", desc: "cc-free 替你判断：常规操作直接做，拿不准的先按你说过的话自动判断，危险的拒绝" },
    default: { label: "手动", desc: "改文件、运行命令之前都先问你" },
    acceptEdits: { label: "接受编辑", desc: "项目里的文件编辑直接执行，命令仍会询问" },
    plan: { label: "计划", desc: "只读分析并给出计划，你批准后才会动手" },
    skip: { label: "跳过权限确认", desc: "所有询问都替你允许；读写密钥文件和不可逆的破坏仍会拒绝", danger: true },
  };
  CF.modeLabel = (m) => (CF.MODE_INFO[m] || { label: m || "" }).label;

  /* G7: thinking effort, the engine's five levels (--effort; the gateway turns them into the provider's own parameter) */
  CF.EFFORT_INFO = {
    low: { label: "低", desc: "最快，想得最少" },
    medium: { label: "中等", desc: "推荐：大多数任务够用" },
    high: { label: "高", desc: "更仔细，慢一些" },
    xhigh: { label: "超高", desc: "用量更多" },
    max: { label: "最高", desc: "用量更多，最慢" },
    off: { label: "不思考", desc: "最快最省：不先想，直接回答（DeepSeek 等能关思考的模型）" },   // DESIGN 9s, not an engine level
  };
  CF.EFFORTS = ["low", "medium", "high", "xhigh", "max"];

  /* G8: a connector's tool 'mcp__github__search_issues' -> {server: "GitHub", label: "搜索 issue"} (same rules as
   * connectors.tool_label on the backend) */
  const CONN_NAMES = { github: "GitHub" };
  const MCP_VERBS = { get: "查看", list: "列出", search: "搜索", read: "查看", download: "下载", create: "新建", update: "修改",
    delete: "删除", merge: "合并", add: "添加", push: "推送", remove: "移除", assign: "指派", request: "请求", submit: "提交",
    fork: "fork", close: "关闭", reopen: "重新打开", run: "运行", rerun: "重新运行", cancel: "取消", dismiss: "忽略", mark: "标记",
    star: "加星", unstar: "取消加星", write: "修改", manage: "管理", trigger: "触发", create_or_update: "新建或修改" };
  const MCP_NOUNS = { me: "我的账号", issue: "issue", issues: "issue", pull_request: "PR", pull_requests: "PR",
    pull_request_review: "PR 评审", repository: "仓库", repositories: "仓库", repo: "仓库", file_contents: "文件", file: "文件",
    files: "文件", commit: "提交", commits: "提交", branch: "分支", branches: "分支", tag: "标签", tags: "标签", comment: "评论",
    issue_comment: "issue 评论", comments: "评论", code: "代码", users: "用户", user: "用户", notifications: "通知", gist: "Gist",
    gists: "Gist", label: "标签", labels: "标签", workflow: "工作流", workflows: "工作流", workflow_run: "工作流运行",
    workflow_runs: "工作流运行", job_logs: "任务日志", releases: "发布", release: "发布", discussions: "讨论", discussion: "讨论",
    sub_issue: "子 issue", teams: "团队", orgs: "组织", actions: "Actions" };
  const ascii = (c) => !!c && c.charCodeAt(0) < 128;
  const mcpJoin = (v, n) => v + (ascii(n[0]) || ascii(v[v.length - 1]) ? " " : "") + n;
  /* G9: computer control (same names as connectors.COMPUTER_LABELS / policy.computer_detail on the backend) */
  const COMPUTER_LABELS = { screenshot: "截图", zoom: "放大查看", list_windows: "列出窗口", request_access: "申请操控应用",
    open_application: "打开应用", click: "点击", move: "移动鼠标", drag: "拖动", scroll: "滚动", type: "输入文字", key: "按键", wait: "等待" };
  const num = (v) => (typeof v === "number" || (typeof v === "string" && v !== "")) && isFinite(+v) ? String(Math.round(+v * 10) / 10) : "?";
  CF.computerDetail = (tool, i) => {
    i = i || {};
    const dir = { up: "上", down: "下", left: "左", right: "右" };
    switch (tool) {
      case "click": return (i.button === "right" ? "右键 " : i.button === "middle" ? "中键 " : "") + (+i.count === 2 ? "双击 " : +i.count === 3 ? "三击 " : "") + "(" + num(i.x) + ", " + num(i.y) + ")";
      case "move": return "(" + num(i.x) + ", " + num(i.y) + ")";
      case "scroll": return "(" + num(i.x) + ", " + num(i.y) + ") 向" + (dir[i.direction] || "?") + (i.amount ? " " + i.amount + " 格" : "");
      case "drag": return "(" + num(i.x1) + ", " + num(i.y1) + ") → (" + num(i.x2) + ", " + num(i.y2) + ")";
      case "type": { const t = typeof i.text === "string" ? i.text : ""; return "「" + t.slice(0, 40).replace(/\n/g, "⏎") + (t.length > 40 ? "…" : "") + "」"; }
      case "key": return String(i.keys || "") + (+i.repeat > 1 ? " ×" + i.repeat : "");
      case "open_application": return String(i.app || "");
      case "request_access": return (Array.isArray(i.apps) ? i.apps : [i.apps]).filter(Boolean).map(String).join("、");
      case "zoom": return "(" + num(i.x) + ", " + num(i.y) + ") " + num(i.width) + "×" + num(i.height);
      case "wait": return num(i.seconds) + " 秒";
      default: return "";
    }
  };
  CF.mcpTool = (name) => {
    const m = /^mcp__(.+?)__(.*)$/.exec(String(name || ""));
    if (!m) return null;
    if (m[1] === "computer") return { id: "computer", server: "电脑", label: COMPUTER_LABELS[m[2]] || m[2], computer: true, tool: m[2] };
    const t = m[2].toLowerCase(), server = CONN_NAMES[m[1]] || m[1];
    let label = t.replace(/_/g, " ") || "工具";
    const suf = ["_read", "_get", "_list", "_search", "_write"].find((x) => t.endsWith(x) && t.length > x.length);
    if (suf) {
      const noun = t.slice(0, -suf.length), verb = suf.slice(1);
      label = mcpJoin(MCP_VERBS[verb] || verb, MCP_NOUNS[noun] || noun.replace(/_/g, " "));
    } else {
      let i = t.indexOf("_"), verb = i > 0 ? t.slice(0, i) : t, noun = i > 0 ? t.slice(i + 1) : "";
      if (verb === "create" && noun.startsWith("or_update_")) { verb = "create_or_update"; noun = noun.slice(10); }
      if (MCP_VERBS[verb] && noun) label = mcpJoin(MCP_VERBS[verb], MCP_NOUNS[noun] || noun.replace(/_/g, " "));
    }
    return { id: m[1], server, label };
  };
  CF.effortLabel = (e) => (CF.EFFORT_INFO[e] || { label: e || "" }).label;
  /* each conversation keeps its own level (also for one read back from history and continued later) */
  CF.effortOf = (sid) => {
    try { return (JSON.parse(CF.store.get("efforts", "{}")) || {})[sid] || null; } catch (e) { return null; }
  };
  CF.rememberEffort = (sid, level) => {
    if (!sid || !CF.EFFORT_INFO[level]) return;
    let m;
    try { m = JSON.parse(CF.store.get("efforts", "{}")) || {}; } catch (e) { m = {}; }
    delete m[sid];
    m[sid] = level;
    const ks = Object.keys(m);
    ks.slice(0, Math.max(0, ks.length - 300)).forEach((k) => delete m[k]);   // the newest 300 conversations
    CF.store.set("efforts", JSON.stringify(m));
  };

  /* A random UUID: the idempotency key of a message / a new conversation (the same key on a retry = no second copy). */
  CF.uuid = () => {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = new Uint8Array(16);
    crypto.getRandomValues(b);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const x = Array.from(b, (n) => n.toString(16).padStart(2, "0")).join("");
    return x.slice(0, 8) + "-" + x.slice(8, 12) + "-" + x.slice(12, 16) + "-" + x.slice(16, 20) + "-" + x.slice(20);
  };

  /* Copy text to the clipboard -> Promise<boolean>. Falls back to a hidden textarea where the async API is not allowed. */
  CF.copyText = (text) => {
    const fallback = () => {
      const ta = document.createElement("textarea");
      ta.value = String(text);
      ta.style.cssText = "position:fixed;opacity:0;left:-9999px";
      document.body.append(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      ta.remove();
      return ok;
    };
    if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(String(text)).then(() => true, fallback);
    return Promise.resolve(fallback());
  };

  CF.trunc = (s, n) => { s = String(s == null ? "" : s); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
  CF.fmtDur = (ms) => (ms < 950 ? Math.round(ms) + "ms" : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + "s");
  CF.fmtNum = (n) => { n = Number(n) || 0; return n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1) + "k" : String(n); };
  /* G7: a picture for the model. Big ones are shrunk to 1568 px on the long side (what the models look at anyway) and
   * re-encoded as JPEG; small PNG / JPEG / GIF / WebP files go as they are. Also makes a ~200 px thumbnail for the bubble.
   * -> {media_type, data (base64, no prefix), thumb (data: URL), size (bytes sent), w, h} */
  CF.prepImage = async function (file) {
    const MAX_SIDE = 1568, KEEP_BYTES = 3.5 * 1024 * 1024;
    const original = await new Promise((ok, bad) => {        // a data: URL - the page's CSP allows those, not blob:
      const r = new FileReader();
      r.onload = () => ok(String(r.result));
      r.onerror = () => bad(new Error("读取图片失败"));
      r.readAsDataURL(file);
    });
    const img = await new Promise((ok, bad) => {
      const i = new Image();
      i.onload = () => ok(i);
      i.onerror = () => bad(new Error("这张图片打不开"));
      i.src = original;
    });
    const w = img.naturalWidth, hh = img.naturalHeight;
    if (!w || !hh) throw new Error("这张图片打不开");
    const draw = (side, type, q) => {
      const k = Math.min(1, side / Math.max(w, hh));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(w * k));
      c.height = Math.max(1, Math.round(hh * k));
      const g = c.getContext("2d");
      if (type === "image/jpeg") { g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); }   // no black behind transparency
      g.drawImage(img, 0, 0, c.width, c.height);
      return c.toDataURL(type, q);
    };
    const thumb = draw(200, "image/jpeg", 0.8);
    const asIs = /^image\/(png|jpeg|gif|webp)$/.test(file.type) && Math.max(w, hh) <= MAX_SIDE && file.size <= KEEP_BYTES;
    const dataUrl = asIs ? original : draw(MAX_SIDE, "image/jpeg", 0.88);
    const m = /^data:(image\/[a-z+.-]+);base64,(.*)$/.exec(dataUrl);
    if (!m) throw new Error("读取图片失败");
    return { media_type: m[1], data: m[2], thumb, size: Math.floor(m[2].length * 3 / 4), w, h: hh };
  };
  CF.fmtBytes = (n) => { n = Number(n) || 0; return n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB" : (n / 1048576).toFixed(n < 10485760 ? 1 : 0) + " MB"; };
  const p2 = (n) => String(n).padStart(2, "0");
  /* 2026-11-19 17:22 (local time) */
  CF.fullTime = (ms) => { if (!ms) return "?"; const d = new Date(ms); return d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate()) + " " + p2(d.getHours()) + ":" + p2(d.getMinutes()); };
  /* "今天 17:22" / "昨天 17:22" / "11-18 17:22" / "2025-11-18" */
  CF.when = (ms) => {
    if (!ms) return "";
    const d = new Date(ms), now = new Date(), t = p2(d.getHours()) + ":" + p2(d.getMinutes());
    const a = new Date(d.getFullYear(), d.getMonth(), d.getDate()), b = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const days = Math.round((b - a) / 86400000);
    if (days === 0) return "今天 " + t;
    if (days === 1) return "昨天 " + t;
    if (d.getFullYear() === now.getFullYear()) return p2(d.getMonth() + 1) + "-" + p2(d.getDate()) + " " + t;
    return d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate());
  };
  CF.norm = (p) => String(p || "").replace(/\\/g, "/");
  CF.rel = (p, cwd) => {
    const a = CF.norm(p), b = CF.norm(cwd).replace(/\/+$/, "");
    return b && a.toLowerCase().startsWith(b.toLowerCase() + "/") ? a.slice(b.length + 1) : a;
  };
  /* Remove the session's working directory from displayed commands/output (any slash style). */
  CF.stripCwd = (s, cwd) => {
    if (!cwd) return String(s);
    const parts = CF.norm(cwd).split("/").filter(Boolean).map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const sep = "[\\\\/]+";
    const re = new RegExp(parts.join(sep) + "(" + sep + ")?", "gi");
    return String(s).replace(re, (m, trail) => (trail ? "" : "."));
  };
  CF.bashDisplay = (cmd, cwd) => {
    let c = String(cmd || "");
    c = c.replace(/^\s*cd\s+("[^"]*"|'[^']*'|\S+)\s*&&\s*/, (m, d) =>
      CF.norm(d.replace(/^["']|["']$/g, "")).toLowerCase() === CF.norm(cwd).toLowerCase() ? "" : m);
    return CF.stripCwd(c, cwd);
  };
  CF.sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  CF.clone = (x) => JSON.parse(JSON.stringify(x));

  let toastTimer = 0;
  CF.toast = (msg) => {
    document.querySelectorAll(".toast").forEach((n) => n.remove());
    const el = CF.h("div", { class: "toast", role: "status", text: msg });
    document.body.append(el);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.remove(), 2600);
  };
})();
