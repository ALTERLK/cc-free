/* App shell: sidebar of open conversations + search, header, composer (mode / model-profile pills), popovers, changes panel,
 * theme, routing. Everything real comes from the local backend through CF.api and CF.LiveSession. Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h, esc = CF.esc;
  const $ = (id) => document.getElementById(id);

  const MODE_INFO = CF.MODE_INFO;                 // 自动 / 手动 / 接受编辑 / 计划 / 跳过权限确认 (util.js)
  const CHIPS = [
    { icon: "file", text: "解释这个项目的结构" },
    { icon: "pencil", text: "运行测试，修复失败的用例" },
    { icon: "list", text: "先给我一个方案，等我确认再动手", mode: "plan" },
    { icon: "terminal", text: "写一个小脚本并运行它" },
  ];

  const S = {
    st: null,                       // last /api/state
    sessions: new Map(),            // id -> CF.LiveSession: the open (live) ones, plus the one recorded conversation on screen
    active: null,                   // session id; null = the start page
    mode: "default", profile: "",   // choices for the NEXT new conversation (an open one has its own); mode starts as the
                                    // default from Settings -> 权限 (the backend's permissions.json)
    modeBusy: false,                // a mode change is on its way (Shift+Tab pressed quickly does not pile them up)
    incog: false,                   // the NEXT new conversation is incognito: nothing is kept on this computer
    q: "", theme: "system",
    creating: false, stopping: false, down: false, fatal: false, refreshing: false,
    openFiles: new Set(), seen: new Set(),
    hist: { all: [], res: [], resQ: null, resTotal: 0, allSig: "", resSig: "", err: "", loaded: false, ver: 0, at: 0, sig: "" },   // GET /api/history
    shown: 150,                     // how many history rows the sidebar renders (more on request)
    resuming: "", opening: "",      // id of the recorded conversation being continued / being opened
    pview: "changes",               // what the right panel shows: changes (改动) | activity (进度) | context (上下文, G10)
    att: [],                        // attachments in the box shown now: long pastes and text files {kind, name, text}, pictures (G7)
    ph: -1, phDraft: "", phText: "", // ↑ / ↓ through what you sent before: position, the box before, the text shown
    ctx: new Map(),                 // G10: id -> {data, at, err} - the context usage (GET /api/sessions/<id>/context)
    unread: new Set(),              // G10: conversations that finished while you were looking elsewhere
    pins: new Map(),                // G10: id -> epoch ms it was pinned (置顶), from /api/state and /api/history
  };
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const HIST_STEP = 200;
  const narrow = window.matchMedia("(max-width: 899px)");
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const scroller = $("scroll");
  const act = () => (S.active ? S.sessions.get(S.active) || null : null);
  const setHTML = (el, html) => { if (el._h !== html) { el._h = html; el.innerHTML = html; } };      // do not touch the DOM when nothing changed

  /* ---------- theme ---------- */
  function applyTheme(pref) {
    S.theme = pref;
    CF.store.set("theme", pref);
    const d = pref === "dark" || (pref === "system" && dark.matches);
    document.documentElement.dataset.theme = d ? "dark" : "light";
    $("btnTheme").replaceChildren(CF.iconEl(d ? "sun" : "moon"));
    $("btnTheme").title = d ? "切换到浅色" : "切换到深色";
  }
  dark.addEventListener("change", () => { if (S.theme === "system") applyTheme("system"); });

  /* ---------- popovers ---------- */
  let popEl = null, popAnchor = null;
  function closePop(refocus) {
    const a = popAnchor;
    if (popEl) popEl.remove();
    if (popAnchor) popAnchor.classList.remove("on");
    popEl = popAnchor = null;
    if (refocus && a && a.isConnected) a.focus({ preventScroll: true });
  }
  /* items: {t, d, icon, chk, on, disabled, badge, key, cls} | "sep" | {hd}. The menu takes the keyboard: an item's `key` (a digit)
   * picks it, the arrows move, Esc closes. opt: {place: top | bottom, align: left | right} */
  function openPop(anchor, items, opt) {
    const o = opt || {};
    if (popAnchor === anchor) { closePop(); return; }
    closePop();
    const el = h("div", { class: "pop" + (o.cls ? " " + o.cls : ""), role: "menu" });
    let box = null;
    if (o.search) {                                    // G7: type to filter (the model menu with many models)
      box = h("input", { class: "pop-q", type: "search", placeholder: o.search, "aria-label": o.search, autocomplete: "off" });
      el.append(box);
      box.addEventListener("input", () => {
        const q = box.value.trim().toLowerCase();
        el.querySelectorAll(".opt, .hd.grp").forEach((x) => { x.hidden = !!q && x.classList.contains("hd"); });
        el.querySelectorAll(".opt").forEach((x) => { x.hidden = !!q && !(x.dataset.q || "").includes(q); });
      });
      box.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown") { e.preventDefault(); const f = el.querySelector(".opt:not(:disabled):not([hidden])"); if (f) f.focus(); }
        if (e.key === "Enter") { e.preventDefault(); const f = el.querySelector(".opt:not(:disabled):not([hidden])"); if (f) f.click(); }
      });
    }
    items.forEach((it) => {
      if (!it) return;
      if (it === "sep") { el.append(h("div", { class: "sep" })); return; }
      if (it.hd) { el.append(h("div", { class: "hd" + (it.grp ? " grp" : ""), text: it.hd })); return; }
      if (it.note) { el.append(h("div", { class: "pop-note", text: it.note })); return; }
      if (it.el) { el.append(it.el); return; }                                          // G10: the context details
      const radio = it.chk != null;
      const b = h("button", { class: "opt" + (it.cls ? " " + it.cls : ""), type: "button", disabled: !!it.disabled,
        role: radio ? "menuitemradio" : "menuitem", "aria-checked": radio ? String(!!it.chk) : null },
        it.icon ? CF.iconEl(it.icon) : null,
        h("span", { style: "min-width:0;flex:1" },
          h("div", { class: "o-t" }, it.t, it.badge ? h("span", { class: "ubadge", text: it.badge }) : null,
            (it.tags || []).map((x) => h("span", { class: "otag", text: x }))),
          it.d ? h("div", { class: "o-d", text: it.d }) : null),
        it.chk ? CF.iconEl("check", "chk") : null,
        it.key ? h("kbd", { class: "o-k", text: it.key }) : null);
      b.dataset.key = it.key || "";
      b.dataset.q = it.q || (String(it.t || "") + " " + String(it.d || "")).toLowerCase();
      if (it.on) b.addEventListener("click", () => { closePop(); it.on(); });
      el.append(b);
    });
    document.body.append(el);
    const r = anchor.getBoundingClientRect(), w = el.offsetWidth, hh = el.offsetHeight;
    let left = o.align === "right" ? r.right - w : r.left;
    left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
    let top = o.place === "bottom" ? r.bottom + 8 : r.top - hh - 8;
    top = Math.max(8, Math.min(top, window.innerHeight - hh - 8));
    el.style.left = left + "px";
    el.style.top = top + "px";
    popEl = el;
    popAnchor = anchor;
    anchor.classList.add("on");
    const f = box || el.querySelector(".opt[aria-checked='true']:not(:disabled)") || el.querySelector(".opt:not(:disabled)");
    if (f) f.focus({ preventScroll: true });
  }
  /* keys while a menu is open (called first by the page's keydown handler) -> true when the key was the menu's */
  function popKey(e) {
    if (!popEl) return false;
    if (e.key === "Escape") { e.preventDefault(); closePop(true); return true; }
    const opts = Array.from(popEl.querySelectorAll(".opt:not(:disabled):not([hidden])"));
    if (document.activeElement && document.activeElement.classList.contains("pop-q") && !/^(Arrow|Tab)/.test(e.key)) return false;
    if (/^[1-9]$/.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const b = opts.find((x) => x.dataset.key === e.key);
      if (b) { e.preventDefault(); b.click(); return true; }
      return false;
    }
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && opts.length) {
      e.preventDefault();
      const n = opts.length, i = opts.indexOf(document.activeElement), down = e.key === "ArrowDown";
      opts[i < 0 ? (down ? 0 : n - 1) : (i + (down ? 1 : n - 1)) % n].focus();
      return true;
    }
    if (e.key === "Tab") closePop();
    return false;
  }
  document.addEventListener("mousedown", (e) => {
    if (popEl && !popEl.contains(e.target) && !(popAnchor && popAnchor.contains(e.target))) closePop();
  });

  /* ---------- composer ---------- */
  const input = h("textarea", { rows: 1, placeholder: "给 cc-free 发消息…", "aria-label": "消息输入框" });
  const btnMode = h("button", { class: "pill", type: "button", "aria-label": "权限模式" });
  const btnIncog = h("button", { class: "pill incog", type: "button", "aria-pressed": "false", title: "无痕对话：不在这台电脑上留下记录，关掉就没了" },
    CF.iconEl("ghost"), h("span", { class: "lbl", text: "无痕" }));
  const btnModel = h("button", { class: "pill", type: "button", "aria-label": "模型" });
  const btnEffort = h("button", { class: "pill effort", type: "button", "aria-label": "思考强度" });
  const btnCtx = h("button", { class: "pill ctx", type: "button", "aria-label": "上下文用量", hidden: true });      // G10
  const btnSend = h("button", { class: "send", type: "button", "aria-label": "发送" });
  /* DESIGN 9v: ✨ = a cheap model rewrites the draft with the conversation, the project's files and the memory; the result
   * goes back into the box for the user to check (撤销 puts the draft back). Ctrl+Shift+E does the same. */
  const btnEnh = h("button", { class: "pill enh", type: "button", "aria-label": "优化这条消息", hidden: true,
    title: CF.os("优化这条消息：按对话、项目文件和记忆把它写得更具体（Ctrl+Shift+E，用记忆助手的模型，约几千 token）") }, CF.iconEl("sparkle"));
  const enhBar = h("div", { class: "banner enh-bar", hidden: true, role: "status" }, CF.iconEl("sparkle"), h("span", { class: "bt" }),
    h("button", { class: "b-act", type: "button", text: "撤销" }));
  const banner = h("div", { class: "banner", hidden: true }, CF.iconEl("warn"), h("span"));
  /* red bars: 跳过权限确认 is on (always visible while it is) / the engine stopped and can be reconnected */
  const skipBar = h("div", { class: "banner danger", hidden: true, role: "status" }, CF.iconEl("warn"),
    h("span", { class: "bt", text: "跳过权限确认已打开：每个询问都会被自动允许，只有读写密钥文件和不可逆的破坏仍会被拒绝" }),
    h("button", { class: "b-act", type: "button" }));
  const restartBar = h("div", { class: "banner danger", hidden: true, role: "alert" }, CF.iconEl("warn"), h("span", { class: "bt" }),
    h("button", { class: "b-act", type: "button", text: "重新连接" }));
  const btnJump = h("button", { class: "jump", type: "button", hidden: true, title: "回到最新", "aria-label": "回到最新" }, CF.iconEl("down"));
  const hint = h("div", { class: "hint" });
  const attachRow = h("div", { class: "attach", hidden: true });
  const fileIn = h("input", { type: "file", multiple: true, hidden: true, tabindex: "-1", "aria-hidden": "true" });
  /* G8: the "+" menu - add a file or picture, switch connectors (GitHub ...) on / off for this conversation */
  const btnClip = h("button", { class: "pill clip", type: "button", "aria-label": "添加文件、图片或连接器", "aria-haspopup": "menu" });
  const composer = h("div", { class: "composer" }, restartBar, skipBar, banner, enhBar, attachRow, input,
    h("div", { class: "cbar" }, h("div", { class: "l" }, btnClip, btnMode, btnIncog), h("div", { class: "r" }, btnCtx, btnEnh, btnModel, btnEffort, btnSend)), fileIn);
  const composerWrap = h("div", { class: "composer-wrap" }, btnJump, composer, hint);

  /* ---------- G10: "/" commands and "@" files - a list above the box while typing (the caret stays in the box) ---------- */
  /* What the menu offers, in this order. gui = cc-free does it itself (send() catches it); model = it makes the model work (costs
   * tokens). Other commands of the engine are not listed but still work when typed; the engine's skills are listed after these. */
  const CMD_INFO = {
    compact: { d: "把更早的对话写成摘要，腾出上下文空间", hint: "[压缩时特别要保留什么]", model: true },
    context: { d: "看看上下文用了多少、都花在了哪里" },
    rename: { d: "给这个对话改个名字", hint: "[新名字]", gui: true },
    clear: { d: "开一个新对话（原来的留在历史里）", gui: true },
    model: { d: "换一个模型（后面写名字就直接换）", hint: "[模型名]", gui: true },
    effort: { d: "调思考强度", hint: "[low|medium|high|xhigh|max]", gui: true },
    init: { d: "让模型读一遍项目，写一份 CLAUDE.md 说明", model: true },
    "code-review": { d: "审查当前的改动，找出 bug", model: true },
    "security-review": { d: "检查当前改动里的安全问题", model: true },
    simplify: { d: "找出改动里能简化、能复用的地方并改掉", model: true },
    debug: { d: "帮你排查一个问题", model: true },
    "deep-research": { d: "多来源深入调研一个话题，写成报告", model: true },
    dataviz: { d: "画图表、做数据可视化", model: true },
  };
  const CORE_CMDS = ["compact", "context", "init"];               // offered before any engine has told us its list
  let cmdCache = null, cmdAt = 0, cmdLoading = false, cmdFor = "";
  /* the engine's own list (initialize.commands): the open conversation's, else the newest engine's, else the last one seen */
  function engineCmds() {
    if (!cmdCache) {
      try { const l = JSON.parse(CF.store.get("commands", "[]")); cmdCache = Array.isArray(l) ? l : []; } catch (e) { cmdCache = []; }
    }
    const ls = act();
    const live = !!(ls && !ls.recorded && !ls.ended && ls.state !== "starting");
    const want = live ? ls.id : "";
    if (!cmdLoading && (Date.now() - cmdAt > 60000 || cmdFor !== want)) {
      cmdLoading = true;
      cmdFor = want;
      CF.api.get(live ? "/api/sessions/" + ls.id + "/commands" : "/api/commands").then((r) => {
        const l = ((r && r.commands) || []).filter((c) => c && typeof c.name === "string");
        if (l.length) { cmdCache = l; CF.store.set("commands", JSON.stringify(l)); }
        if (sug && sug.kind === "slash") sugCheck(true);
      }).catch(() => { /* the built-in list is enough */ }).finally(() => { cmdLoading = false; cmdAt = Date.now(); });
    }
    return cmdCache;
  }
  function slashItems(q) {
    const eng = engineCmds(), byName = new Map(eng.map((c) => [c.name, c]));
    const all = [];
    Object.keys(CMD_INFO).forEach((n) => {
      const c = CMD_INFO[n], e = byName.get(n);
      if (c.gui || e || (!eng.length && CORE_CMDS.includes(n))) all.push({ name: n, d: c.d, hint: c.hint || (!c.gui && e && (e.hint || e.argumentHint)) || "", model: !!c.model, gui: !!c.gui });
    });
    eng.forEach((c) => {
      if (!CMD_INFO[c.name] && c.builtin === false) all.push({ name: c.name, d: String(c.description || ""), hint: c.hint || c.argumentHint || "", model: true, skill: true });
    });
    q = String(q || "").toLowerCase();
    if (!q) return all;
    return all.filter((c) => c.name.startsWith(q)).concat(all.filter((c) => !c.name.startsWith(q) && c.name.includes(q)));
  }

  let sug = null, sugEl = null, sugSeq = 0, sugTimer = 0;      // sug = {kind: slash | at, q, items, i, start, end, note, root}
  input.setAttribute("aria-autocomplete", "list");
  function sugClose() {
    clearTimeout(sugTimer);
    sug = null;
    if (sugEl) { sugEl.remove(); sugEl = null; }
    input.removeAttribute("aria-activedescendant");
  }
  /* what is just before the caret decides: "/name" as the very start of the box, or "@path" at a word's start */
  function sugCheck(force) {
    if (input.disabled || document.activeElement !== input || input.selectionStart !== input.selectionEnd) { sugClose(); return; }
    const pos = input.selectionStart, v = input.value, before = v.slice(0, pos);
    const tail = (/^\S*/.exec(v.slice(pos)) || [""])[0];
    let m = /^\/([^\s/]*)$/.exec(before);
    if (m) {
      if (!force && sug && sug.kind === "slash" && sug.q === m[1]) return;
      const items = slashItems(m[1]);
      if (!items.length) { sugClose(); return; }
      sug = { kind: "slash", q: m[1], items, i: 0, start: 0, end: pos + tail.length };
      sugRender();
      return;
    }
    m = /(?:^|\s)@("?)([^\s"]*)$/.exec(before);
    if (m) {
      const q = m[2], start = pos - q.length - m[1].length - 1;
      if (!force && sug && sug.kind === "at" && sug.q === q && sug.start === start) return;
      const keep = sug && sug.kind === "at" ? sug : null;
      sug = { kind: "at", q, items: keep ? keep.items : [], i: 0, start, end: pos + tail.length, loading: true, root: keep ? keep.root : "" };
      sugRender();
      clearTimeout(sugTimer);
      sugTimer = setTimeout(() => sugFiles(q), keep ? 120 : 0);
      return;
    }
    sugClose();
  }
  async function sugFiles(q) {
    const mine = ++sugSeq;
    const ls = act();
    let r;
    try { r = await CF.api.get("/api/files?q=" + encodeURIComponent(q) + (ls ? "&sid=" + ls.id : "")); }
    catch (e) { r = { items: [], problem: e.message || "读不到文件列表" }; }
    if (mine !== sugSeq || !sug || sug.kind !== "at" || sug.q !== q) return;
    sug.items = (r.items || []).filter((it) => it && it.path).map((it) => ({ path: String(it.path), dir: !!it.dir }));
    sug.note = r.problem || (!sug.items.length ? (q ? "没有匹配「" + q + "」的文件" : "这个目录里没有文件") : r.truncated ? "只列出最像的 50 个：多打几个字缩小范围" : "");
    sug.root = r.root || "";
    sug.loading = false;
    sug.i = 0;
    sugRender();
  }
  function sugRender() {
    if (!sug) return;
    if (!sugEl) {
      sugEl = h("div", { class: "pop sug", role: "listbox", id: "sugList", "aria-label": "补全" });
      sugEl.addEventListener("mousedown", (e) => e.preventDefault());              // a click picks; the caret stays in the box
      document.body.append(sugEl);
    }
    const rows = [h("div", { class: "hd", text: sug.kind === "slash" ? "命令 · ↑↓ 选择 · Enter 使用 · Esc 关闭"
      : "文件" + (sug.root ? " · " + CF.trunc(sug.root, 46) : "") + " · Tab 填入" })];
    sug.items.forEach((it, i) => {
      const cur = i === sug.i;
      const row = sug.kind === "slash"
        ? h("div", { class: "opt sg" + (cur ? " cur" : ""), role: "option", id: "sug-" + i, "aria-selected": String(cur) },
          CF.iconEl(it.skill ? "bolt" : it.gui ? "sliders" : "terminal"),
          h("span", { style: "min-width:0;flex:1" },
            h("div", { class: "o-t" }, h("span", { class: "cmd-n", text: "/" + it.name }), it.hint ? h("span", { class: "cmd-h", text: it.hint }) : null,
              it.skill ? h("span", { class: "otag", text: "技能" }) : null, it.model ? h("span", { class: "otag m", text: "会用到模型" }) : null),
            it.d ? h("div", { class: "o-d", text: it.d }) : null))
        : h("div", { class: "opt sg" + (cur ? " cur" : ""), role: "option", id: "sug-" + i, "aria-selected": String(cur), title: it.path },
          CF.iconEl(it.dir ? "folder" : "file"), h("span", { class: "o-t path", text: it.path }));
      row.addEventListener("click", () => { if (!sug) return; sug.i = i; sugAccept(false); });
      rows.push(row);
    });
    if (sug.note || (sug.loading && !sug.items.length)) rows.push(h("div", { class: "pop-note", text: sug.note || "正在列出文件…" }));
    sugEl.replaceChildren(...rows);
    const r = composer.getBoundingClientRect();
    const w = Math.min(r.width, window.innerWidth - 16);
    sugEl.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + "px";
    sugEl.style.width = w + "px";
    sugEl.style.top = "auto";
    sugEl.style.bottom = (window.innerHeight - r.top + 6) + "px";
    sugEl.style.maxHeight = Math.max(140, Math.min(380, r.top - 16)) + "px";
    if (sug.items.length) {
      input.setAttribute("aria-activedescendant", "sug-" + sug.i);
      const c = sugEl.querySelector(".cur");
      if (c) c.scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }
  /* -> true when the key was the list's */
  function sugKey(e) {
    if (!sug || e.isComposing || e.keyCode === 229) return false;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); sugClose(); return true; }
    if (!sug.items.length || e.altKey || e.ctrlKey || e.metaKey) return false;
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && !e.shiftKey) {
      e.preventDefault();
      const n = sug.items.length;
      sug.i = (sug.i + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      sugRender();
      return true;
    }
    if ((e.key === "Enter" || e.key === "Tab") && !e.shiftKey) {
      e.preventDefault();
      e.stopPropagation();
      sugAccept(e.key === "Enter");
      return true;
    }
    return false;
  }
  function sugAccept(enter) {
    const s0 = sug, it = s0 && s0.items[s0.i];
    if (!it) return;
    const v = input.value, after = v.slice(s0.end);
    if (s0.kind === "slash") {
      sugClose();
      if (enter && !it.hint && !after.trim()) { setInput("/" + it.name); send(); return; }   // nothing to add: it runs
      const head = "/" + it.name + " ";
      setInput(head + after.replace(/^\s+/, ""));
      input.setSelectionRange(head.length, head.length);
      return;
    }
    const tok = "@" + (/\s/.test(it.path) ? '"' + it.path + '"' : it.path);
    const gap = it.dir || /^\s/.test(after) ? "" : " ";
    setInput(v.slice(0, s0.start) + tok + gap + after);
    const c = s0.start + tok.length + gap.length;
    input.setSelectionRange(c, c);
    if (it.dir && !/\s/.test(it.path)) { sug = null; sugCheck(true); }                // a folder: go on inside it
    else sugClose();
  }
  window.addEventListener("resize", () => { if (sug) sugRender(); });

  /* /clear /rename /model /effort are cc-free's own: -> true when `typed` was one of them (and it is done) */
  function guiCommand(name, args, typed) {
    const ls = act();
    if (name === "clear") {
      phAdd(typed);
      setInput("");
      if (ls) { goHome(); CF.toast("开了一个新对话：原来的还在左边的历史里"); }
      return true;
    }
    if (name === "model") {
      setInput("");
      closePop();
      const ps = (S.st && S.st.profiles) || [], a = args.toLowerCase();
      const p = a && (ps.find((x) => x.id.toLowerCase() === a || String(x.name).toLowerCase() === a)
        || ps.find((x) => String(x.name).toLowerCase().includes(a) || String(x.model || "").toLowerCase().includes(a)));
      if (p) pickProfile(p);
      else { if (a) CF.toast("没有叫「" + args + "」的模型：从菜单里选一个"); btnModel.click(); }
      return true;
    }
    if (name === "effort") {
      if (!args) { setInput(""); closePop(); btnEffort.click(); return true; }
      const a = args.toLowerCase();
      const e = CF.EFFORTS.find((x) => x === a || CF.effortLabel(x) === args);
      if (!e) { CF.toast("没有「" + args + "」这一档：可以用 " + CF.EFFORTS.join(" / ")); return true; }
      setInput("");
      pickEffort(e);
      return true;
    }
    if (name === "rename") {
      if (!ls) { CF.toast("还没有对话可以改名：先发一条消息"); return true; }
      phAdd(typed);
      setInput("");
      if (args) nameConv(ls.id, { title: args }); else renameDialog(ls.id, ls.title);
      return true;
    }
    return false;
  }

  /* ---------- G10: your names and pins (置顶) - kept by cc-free (~\.cc-free\gui\sidebar.json), the transcripts stay as they are ---------- */
  const pinnedOf = (id) => S.pins.get(id) || 0;
  function notePins(items) { (items || []).forEach((x) => { if (x && x.id) { if (x.pinned) S.pins.set(x.id, x.pinned); else S.pins.delete(x.id); } }); }
  async function nameConv(id, body) {
    try {
      const r = await CF.api.post("/api/sidebar/" + id, body);
      if (r.pinned) S.pins.set(id, r.pinned); else S.pins.delete(id);
      const ls = S.sessions.get(id);
      if (ls && body.title !== undefined && r.shown) ls.title = r.shown;
      if (body.title !== undefined) CF.toast(body.title ? "已改名：" + CF.trunc(r.shown || body.title, 40) : "名字换回了自动起的");
      else CF.toast(body.pinned ? "已置顶" : "已取消置顶");
      renderAll();
      scheduleHistory(0);
      return r;
    } catch (e) { CF.toast(e.message || "没改成"); return null; }
  }
  function renameDialog(id, cur) {
    const box = h("input", { class: "rn-in", type: "text", value: cur || "", maxlength: "100", "aria-label": "新名字", placeholder: "留空 = 换回自动起的名字", autocomplete: "off" });
    const d = CF.dialog({ title: "重命名对话", focus: ".rn-in",
      body: [box, h("p", { class: "modal-text rn-note", text: "名字只记在 cc-free 里，不改对话记录本身；导出和搜索都用这个名字。留空就换回自动起的名字。" })],
      actions: [{ label: "取消", value: null }, { label: "保存", value: "ok", kind: "primary" }] });
    box.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); d.close("ok"); } });
    setTimeout(() => { try { box.select(); } catch (e) { /* gone */ } }, 30);
    d.done.then((v) => { if (v === "ok" && box.value.trim() !== String(cur || "").trim()) nameConv(id, { title: box.value.trim() }); });
  }
  /* the right-click / ⋯ menu of an open conversation in the sidebar */
  function liveMenu(anchor, s) {
    openPop(anchor, [
      { t: "重命名…", icon: "pencil", on: () => renameDialog(s.id, s.title) },
      s.incognito ? { t: "置顶", d: "无痕对话不留记录，不能置顶", icon: "pin", disabled: true }
        : { t: pinnedOf(s.id) ? "取消置顶" : "置顶", icon: "pin", on: () => nameConv(s.id, { pinned: !pinnedOf(s.id) }) },
      { t: "导出为 Markdown", icon: "download", disabled: !s.title, on: () => exportConv(s.id) },
      "sep",
      { t: "关闭", icon: "x", d: "对话记录留在历史里，之后可以接着聊", on: () => closeSession(s) },
    ], { place: "bottom", align: "right" });
  }

  /* ---------- G10: how full the context is - a ring next to the model pill; a click shows the parts and 立即压缩 ---------- */
  const CAT_NAME = { system_prompt: "系统提示", system_tools: "系统工具", system_tools_deferred: "按需加载的工具", mcp_tools: "连接器工具",
    custom_agents: "自定义代理", memory_files: "记忆文件（CLAUDE.md）", skills: "技能", messages: "对话消息",
    autocompact_buffer: "自动压缩预留", free_space: "剩余空间" };
  const kTok = (n) => (n == null ? "?" : n >= 1e6 ? (n / 1e6).toFixed(n % 1e6 ? 1 : 0) + "M" : n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1) + "k" : String(Math.round(n)));
  const ctxTimers = new Map();
  function ctxSoon(ls, ms) {
    if (!ls || ls.recorded || ls.ended) return;
    clearTimeout(ctxTimers.get(ls.id));
    ctxTimers.set(ls.id, setTimeout(() => { ctxTimers.delete(ls.id); ctxLoad(ls); }, ms == null ? 400 : ms));
  }
  async function ctxLoad(ls) {
    if (!ls || ls.recorded || ls.ended || ls.state === "starting" || !S.sessions.has(ls.id)) return;
    try {
      const r = await CF.api.get("/api/sessions/" + ls.id + "/context");
      S.ctx.set(ls.id, { data: r, at: Date.now() });
    } catch (e) {
      const old = S.ctx.get(ls.id);
      S.ctx.set(ls.id, { data: old ? old.data : null, at: Date.now(), err: e.message || "读不到" });
    }
    if (act() === ls) { renderCtx(); if (S.pview === "context") renderPanel(); }
  }
  function renderCtx() {
    const ls = act();
    const c = ls && !ls.recorded ? S.ctx.get(ls.id) : null;
    const d = c && c.data;
    const show = !!(d && d.total != null && d.max);
    btnCtx.hidden = !show;
    if (!show) return;
    const pct = Math.max(0, Math.min(100, (d.total * 100) / d.max));
    const near = d.auto && d.threshold ? d.total / d.threshold : pct / 100;
    btnCtx.className = "pill ctx" + (near >= 0.9 ? " hot" : near >= 0.7 ? " warm" : "") + (d.limit_known ? "" : " unk");
    const L = 2 * Math.PI * 6;
    setHTML(btnCtx, '<svg class="ring" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6" class="bg"/><circle cx="8" cy="8" r="6" class="fg" stroke-dasharray="'
      + Math.max(0.6, (L * pct) / 100).toFixed(2) + " " + L.toFixed(2) + '" transform="rotate(-90 8 8)"/></svg><span class="lbl">'
      + (pct > 0 && pct < 1 ? "&lt;1" : Math.round(pct)) + "%</span>");
    btnCtx.title = "上下文已用 " + kTok(d.total) + " / " + kTok(d.max) + " tokens" + (d.limit_known ? "" : "（上限未设置）") + " · 点开上下文面板";
    btnCtx.classList.toggle("on", $("app").classList.contains("panel-open") && S.pview === "context");
    btnCtx.setAttribute("aria-label", "上下文已用 " + Math.round(pct) + "%");
  }
  btnCtx.addEventListener("click", () => togglePanel("context"));

  /* ---------- G10+: file preview (the right panel's 预览 view) - Word / Excel / PowerPoint as HTML from the backend,
   * PDF / pictures / web pages shown by the browser itself (a web page sandboxed), Markdown / CSV / text drawn here ---------- */
  let pvSig = "";
  const pvUrl = (what, pv) => "/api/sessions/" + pv.sid + "/" + what + "?path=" + encodeURIComponent(pv.path);
  CF.openPreview = async (sid, path, name) => {
    S.preview = { sid, path, name: name || String(path).split(/[\\/]/).pop(), data: null, err: null, at: Date.now() };
    pvSig = "";
    setPanel(true, "preview");
    try { S.preview.data = await CF.api.get(pvUrl("preview", S.preview)); }
    catch (e) { S.preview.err = e.message || "预览失败"; }
    if (S.preview && S.preview.path === path) { pvSig = ""; renderPanel(); }
  };
  function renderPreview() {
    panelSig = ""; actSig = ""; ctxSig = "";
    const pv = S.preview;
    $("panelTitle").textContent = pv ? pv.name : "预览";
    $("panel").setAttribute("aria-label", "预览");
    $("panelCount").textContent = "";
    const sig = pv ? pv.sid + "|" + pv.path + "|" + pv.at + "|" + !!pv.data + "|" + (pv.err || "") + "|" + (pv.sheet || 0) : "";
    if (sig === pvSig) return;
    pvSig = sig;
    const body = $("panelBody");
    if (!pv) { body.replaceChildren(h("div", { class: "panel-empty", text: "点对话里的文件卡片，在这里预览" })); return; }
    if (pv.err) { body.replaceChildren(h("div", { class: "panel-empty", text: pv.err })); return; }
    const d = pv.data;
    if (!d) { body.replaceChildren(h("div", { class: "panel-empty", text: "正在打开…" })); return; }
    const act2 = (label, icon, fn, title) => { const b = h("button", { class: "btn sm", type: "button", title: title || label }, CF.iconEl(icon), h("span", { text: label })); b.addEventListener("click", fn); return b; };
    const opener = (reveal) => async () => {
      try { await CF.api.post("/api/sessions/" + pv.sid + "/open", { path: pv.path, reveal }); }
      catch (e) { CF.toast(e.message || "打不开"); }
    };
    const bar = h("div", { class: "pv-bar" },
      h("span", { class: "pv-meta", text: (d.label || "文件") + " · " + CF.fmtBytes(d.size) + (d.path ? " · " + d.path : "") }),
      h("span", { class: "pv-btns" },
        d.openable ? act2("打开", "external", opener(false), "用默认程序打开（例如 Word）") : null,
        act2("位置", "folder", opener(true), "在文件夹中显示"),
        act2("刷新", "refresh", () => CF.openPreview(pv.sid, pv.path, pv.name), "文件改了：重新读取")));
    let view;
    const k = d.kind;
    if (k === "pdf" || k === "html") {
      view = h("iframe", { class: "pv-frame", src: pvUrl("raw", pv), title: d.name });
      if (k === "html") view.setAttribute("sandbox", "allow-scripts allow-popups allow-modals");
    } else if (k === "image") {
      view = h("div", { class: "pv-imgbox" }, h("img", { class: "pv-image", src: pvUrl("raw", pv) + "&t=" + pv.at, alt: d.name }));
    } else if (k === "docx") {
      view = h("div", { class: "pv-doc prose", html: d.html || "<p>（空文档）</p>" });
    } else if (k === "markdown") {
      view = h("div", { class: "pv-doc prose", html: CF.md.render(d.text || "") });
    } else if (k === "xlsx" || k === "csv") {
      const sheets = k === "xlsx" ? d.sheets || [] : [{ name: d.name, rows: d.rows || [], more_rows: d.more }];
      const i = Math.min(pv.sheet || 0, Math.max(0, sheets.length - 1));
      const sh = sheets[i] || { rows: [] };
      const tabs = sheets.length > 1 ? h("div", { class: "pv-tabs" }, sheets.map((x, j) => {
        const b = h("button", { class: "pv-tab" + (j === i ? " on" : ""), type: "button", text: x.name });
        b.addEventListener("click", () => { pv.sheet = j; renderPanel(); });
        return b;
      })) : null;
      const cols = sh.rows.reduce((m, r) => Math.max(m, r.length), 0);
      const letter = (n) => { let t = ""; n += 1; while (n) { const r = (n - 1) % 26; t = String.fromCharCode(65 + r) + t; n = (n - 1 - r) / 26; } return t; };
      const table = h("table", { class: "pv-sheet" },
        k === "xlsx" ? h("thead", null, h("tr", null, h("th", { text: "" }), Array.from({ length: cols }, (_, c) => h("th", { text: letter(c) })))) : null,
        h("tbody", null, sh.rows.map((r, ri) => h("tr", null, k === "xlsx" ? h("th", { text: String(ri + 1) }) : null,
          Array.from({ length: cols }, (_, c) => h("td", { text: r[c] == null ? "" : String(r[c]) }))))));
      view = h("div", { class: "pv-sheetbox" }, tabs, sh.rows.length ? h("div", { class: "table-wrap pv-scroll" }, table) : h("div", { class: "panel-empty", text: "这张表是空的" }),
        sh.more_rows || sh.more_cols ? h("div", { class: "pv-more", text: "只显示了前 500 行 / 60 列：完整内容用 Excel 打开" }) : null);
    } else if (k === "pptx") {
      const slides = d.slides || [];
      view = h("div", { class: "pv-slides" }, slides.length ? slides.map((x, j) => h("div", { class: "pv-slide" },
        h("div", { class: "pv-sn", text: String(j + 1) }),
        x.title ? h("div", { class: "pv-st", text: x.title }) : null,
        x.lines.length ? h("ul", null, x.lines.map((t) => h("li", { text: t }))) : null,
        x.images.length ? h("div", { class: "pv-simgs" }, x.images.map((u) => h("img", { src: u, alt: "" }))) : null)) : h("div", { class: "panel-empty", text: "没有幻灯片" }));
    } else {
      const pre = h("pre", { class: "pv-text" });
      pre.textContent = d.text || "";
      view = h("div", { class: "pv-textbox" }, pre, d.more ? h("div", { class: "pv-more", text: "文件太长，只显示了前一部分" }) : null);
    }
    const note = k === "docx" || k === "pptx" ? h("div", { class: "pv-note", text: "预览只还原文字、标题、列表、表格和图片，版式以 " + (k === "docx" ? "Word" : "PowerPoint") + " 里为准" }) : null;
    body.replaceChildren(h("div", { class: "pv k-" + k }, bar, note, view));
    body.scrollTop = 0;
  }

  /* the 上下文 panel (the right panel's third view): what fills the context, the auto-compact threshold, 立即压缩 */
  const wan = (n) => (n == null ? "?" : n >= 10000 ? (+(n / 10000).toFixed(n >= 1e6 ? 0 : 1)).toString() + "万" : Math.round(n).toLocaleString("en-US"));
  const pctOf = (n, max) => { const v = (n * 100) / max; return v > 0 && v < 0.1 ? "<0.1%" : v.toFixed(1) + "%"; };
  const WINDOWS = [100000, 150000, 200000, 300000, 400000, 500000, 600000, 800000, 1000000];
  const CTX_OPEN = new Set();                                   // which lists are unfolded (memory, mcp, ...)
  let ctxSig = "";
  function windowLabel(d, w) { return w === "auto" ? "自动（按 100万）" : wan(w); }
  function renderCtxPanel(ls) {
    panelSig = ""; actSig = "";
    $("panelTitle").textContent = "上下文";
    $("panel").setAttribute("aria-label", "上下文");
    $("panelCount").textContent = "";
    if (!$("app").classList.contains("panel-open")) { ctxSig = ""; return; }
    const body = $("panelBody");
    const c = ls && !ls.recorded ? S.ctx.get(ls.id) : null, d = c && c.data;
    const sig = (ls ? ls.id : "") + "|" + (c ? c.at : 0) + "|" + (ls ? ls.busy + ":" + ls.state : "") + "|" + Array.from(CTX_OPEN).join(",");
    if (sig === ctxSig) return;
    ctxSig = sig;
    if (!ls || ls.recorded || ls.ended) {
      body.replaceChildren(h("div", { class: "panel-empty", html: ls ? "这个对话没有在运行<br>接着聊之后，这里显示它的上下文用量" : "还没有打开对话<br>发出第一条消息后，这里显示上下文用量" }));
      return;
    }
    if (!d || d.total == null || !d.max) {
      body.replaceChildren(h("div", { class: "panel-empty", text: c && c.err ? "读不到上下文用量：" + c.err : "正在读取上下文用量…" }));
      if (!c) ctxLoad(ls);
      return;
    }
    const top = body.scrollTop;
    const cats = (d.categories || []).filter((x) => x.tokens > 0);
    const used = cats.filter((x) => x.kind !== "free" && x.kind !== "buffer" && x.kind !== "deferred");
    const pct = Math.round((d.total * 100) / d.max);
    const bar = h("div", { class: "ctx-bar", "aria-hidden": "true" }, used.map((x) => h("span", { class: "seg k-" + (x.kind || "used") + " c-" + x.id,
      style: "width:" + Math.max(0.4, (x.tokens * 100) / d.max).toFixed(2) + "%", title: (CAT_NAME[x.id] || x.name) + " " + wan(x.tokens) })));
    const row = (x, right) => h("div", { class: "cp-row k-" + (x.kind || "used") },
      h("span", { class: "sw seg k-" + (x.kind || "used") + " c-" + x.id }), h("span", { class: "n", text: CAT_NAME[x.id] || x.name }),
      h("span", { class: "v", text: wan(x.tokens) }), h("span", { class: "p", text: right }));
    /* the threshold: the window the engine assumes; it compacts 33,000 before it */
    const cur = d.chosen || d.default;
    const thBtn = h("button", { class: "cp-th-btn", type: "button", "aria-haspopup": "menu", title: "选自动压缩阈值" },
      h("span", { text: windowLabel(d, cur) }), CF.iconEl("chev", "chev"));
    thBtn.addEventListener("click", () => {
      const opts = WINDOWS.filter((w) => w <= (d.cap || 1000000));
      const def = d.default;
      const items = [{ hd: "自动压缩阈值" },
        { t: "跟随模型 · " + windowLabel(d, def), d: def === "auto" ? "这个模型没填上下文窗口，引擎按 100万 算" : "模型「" + ((ls.profile && ls.profile.name) || "") + "」的上下文窗口",
          chk: !d.chosen, on: () => setWindow(ls, null) }, "sep"]
        .concat(opts.map((w) => ({ t: wan(w), d: w === def ? "和模型的窗口一样" : w < 200000 ? "最省：更早压缩" : "", chk: d.chosen === w, on: () => setWindow(ls, w) })));
      openPop(thBtn, items, { place: "bottom", align: "right", cls: "ctxpop" });
    });
    const parts = [
      h("div", { class: "cp-sec" },
        h("div", { class: "cp-head" }, h("span", { class: "big", text: "已使用 " + pct + "%" }), h("span", { class: "of", text: wan(d.total) + " / " + wan(d.max) })),
        bar,
        h("div", { class: "cp-th" }, h("span", { text: "自动压缩阈值" }), thBtn),
        h("div", { class: "cp-hint", text: "设置越低，每次请求带的 token 越少、越省钱；会更早地把较早的消息写成摘要。" + (d.auto && d.threshold ? "现在用到 " + wan(d.threshold) + " 时压缩（还差 " + wan(Math.max(0, d.threshold - d.total)) + "）。" : "") })),
    ];
    if (d.pending_restart) parts.push(h("div", { class: "cp-note", text: "新的阈值等这一轮结束后生效（要重启引擎，对话接着原来的）" }));
    if (!d.limit_known) parts.push(h("div", { class: "cp-note", text: "「" + ((ls.profile && ls.profile.name) || "这个模型") + "」没有填上下文窗口，引擎按 100万 token 算，自动压缩要很晚才发生。可以在上面选一个阈值，或在 设置 → 模型 里给它填「上下文窗口」。" }));
    parts.push(h("div", { class: "cp-list" }, used.map((x) => row(x, pctOf(x.tokens, d.max)))));
    const rest = cats.filter((x) => x.kind === "buffer" || x.kind === "free");
    if (rest.length) parts.push(h("div", { class: "cp-list" }, rest.map((x) => row(x, pctOf(x.tokens, d.max)))));
    const deferred = cats.filter((x) => x.kind === "deferred");
    if (deferred.length) parts.push(h("div", { class: "cp-list" }, deferred.map((x) => row(x, "—"))));
    const L = d.lists || {};
    const fold = (key, title, items, fmt) => {
      if (!items || !items.length) return null;
      const open = CTX_OPEN.has(key);
      const hd = h("button", { class: "cp-fold" + (open ? " open" : ""), type: "button", "aria-expanded": String(open) },
        CF.iconEl("chev", "chev"), h("span", { class: "n", text: title }), h("span", { class: "v", text: String(items.length) }));
      hd.addEventListener("click", () => { if (CTX_OPEN.has(key)) CTX_OPEN.delete(key); else CTX_OPEN.add(key); ctxSig = ""; renderPanel(); });
      return h("div", { class: "cp-foldbox" }, hd, open ? h("div", { class: "cp-items" }, items.map((it) => h("div", { class: "cp-item", title: it.name },
        h("span", { class: "n", text: fmt ? fmt(it) : it.name }), h("span", { class: "v", text: it.tokens ? wan(it.tokens) : "" })))) : null);
    };
    const mcpName = (it) => (it.serverName ? it.serverName + " · " : "") + String(it.name).replace(/^mcp__[^_]+(?:_[^_]+)*?__/, "") + (it.isLoaded === false ? "（按需）" : "");
    const folds = [fold("mcp", "连接器工具", L.mcp, mcpName), fold("memory", "记忆文件", L.memory, (it) => it.name + (it.type ? " · " + it.type : "")),
      fold("skills", "技能", L.skills), fold("agents", "自定义代理", L.agents), fold("deferred", "按需加载的系统工具", L.deferred, (it) => it.name + (it.isLoaded ? "（已加载）" : ""))].filter(Boolean);
    if (folds.length) parts.push(h("div", { class: "cp-folds" }, folds));
    const why = ls.busy ? "它还在工作：等这一轮结束再压缩" : "让模型把更早的对话写成摘要，腾出空间（会用到模型）";
    const btn = h("button", { class: "btn cp-compact", type: "button", title: why, text: "立即压缩" });
    btn.disabled = !!(ls.busy || ls.ended);
    btn.addEventListener("click", () => compactNow(ls));
    parts.push(h("div", { class: "cp-actions" }, btn, h("span", { class: "cp-why", text: why })));
    if (c.err) parts.push(h("div", { class: "cp-note", text: "刚才没读到最新的用量：" + c.err }));
    body.replaceChildren(h("div", { class: "ctxpanel" }, parts));
    body.scrollTop = top;
  }
  async function setWindow(ls, w) {
    try {
      const r = await CF.api.post("/api/sessions/" + ls.id + "/window", { window: w });
      if (r.restart === false) return;
      CF.toast(r.after_turn ? "这一轮结束后改成 " + (w ? wan(w) : "跟随模型") + "（要重启引擎，对话接着原来的）"
        : "自动压缩阈值改成 " + (w ? wan(w) : "跟随模型") + "：正在重启引擎，对话接着原来的");
      ctxSoon(ls, 1500);
    } catch (e) { CF.toast(e.message || "没改成"); }
  }
  async function compactNow(ls) {
    try { await ls.send("/compact", []); } catch (e) { CF.toast(e.message || "压缩没有开始"); }
  }

  /* ---------- G10: system notifications (the window is not in front) and 已完成未读 ---------- */
  const notifyOn = () => CF.store.get("notify", "on") !== "off";
  let askedNotify = false;
  function askNotify() {                                     // from a click / Enter: Edge asks once whether cc-free may notify
    if (askedNotify || !notifyOn() || !("Notification" in window) || Notification.permission !== "default") return;
    askedNotify = true;
    try { const pr = Notification.requestPermission(); if (pr && pr.catch) pr.catch(() => {}); } catch (e) { /* not here */ }
  }
  const away = () => document.hidden || !document.hasFocus();
  function notify(ls, what) {
    if (!notifyOn() || !("Notification" in window) || Notification.permission !== "granted") return;
    try {
      const n = new Notification("cc-free · " + CF.trunc(ls.title || "新对话", 40) + (what === "ask" ? " 在等你确认" : " 已完成"),
        { body: what === "ask" ? "点这里打开它，回答它的询问" : "点这里打开它看结果", tag: "ccfree-" + ls.id + "-" + what });
      n.onclick = () => { try { window.focus(); } catch (e) { /* fine */ } n.close(); if (S.sessions.get(ls.id)) openSession(ls.id); };
    } catch (e) { /* not allowed in this window */ }
  }
  /* a turn of ls ended just now: the "done" event of the one on screen, or the poll for one in the background (it has no stream) */
  function noteFinished(ls) {
    if (Date.now() - (ls.finAt || 0) < 4000) return;
    ls.finAt = Date.now();
    if (ls.id !== S.active || away()) S.unread.add(ls.id);
    if (away()) notify(ls, "done");
  }
  function noteDone(ls) { if (Date.now() - (ls.doneAt || 0) <= 20000) noteFinished(ls); }      // (not one replayed on reconnecting)
  function noteAttention(ls) {
    if (!ls || ls.recorded) return;
    if (ls.attention && !ls.attnNoted) { ls.attnNoted = true; if (away()) notify(ls, "ask"); }
    else if (!ls.attention) ls.attnNoted = false;
  }
  window.addEventListener("focus", () => { if (S.active && S.unread.delete(S.active)) renderAll(); });

  /* ---------- drafts: what is typed but not sent stays with its conversation (switching, reloading) ---------- */
  const draftKey = (id) => "draft." + (id || "new");
  const draftGet = (id) => CF.store.get(draftKey(id), "");
  function draftSet(id, text) { if (text && text.trim()) CF.store.set(draftKey(id), text); else CF.store.del(draftKey(id)); }
  let draftTimer = 0;
  function saveDraftNow() { clearTimeout(draftTimer); draftTimer = 0; draftSet(S.active, input.value); }
  function saveDraftSoon() { clearTimeout(draftTimer); draftTimer = setTimeout(saveDraftNow, 300); }
  /* every programmatic change of the box goes through here (the input event only fires for typing) */
  function setInput(text) {
    input.value = text || "";
    autosize();
    saveDraftNow();
    renderComposer();
  }
  /* A message that never reached the model (withdrawn, stopped while queued, lost in a crash) goes back into its conversation's
   * box, in front of whatever is being typed there now. */
  function restoreText(ls, text) {
    if (!text) return;
    if (act() === ls) {
      const cur = input.value.replace(/\s+$/, "");
      setInput(cur ? text + "\n\n" + cur : text);
      if (!narrow.matches) input.focus({ preventScroll: true });
    } else {
      const d = draftGet(ls.id);
      draftSet(ls.id, d ? text + "\n\n" + d : text);
    }
  }

  /* ---------- attachments: a long paste (2000+ characters or 40+ lines) or a text file becomes a card above the box (it can be
   * opened and removed); sending puts them after the typed text. They stay with their conversation, like the draft. ---------- */
  const LONG_CHARS = 2000, LONG_LINES = 40, FILE_MAX = 1024 * 1024, ATT_KEEP = 1500000;
  /* files that hold keys never go to the model, whatever the mode (the same rule as everywhere else in cc-free) */
  const SECRET_NAME = /^(endpoint\.env|\.env(\..+)?|.+\.(key|pem|p12|pfx)|\.credentials\.json|id_(rsa|ed25519|ecdsa|dsa)|\.git-credentials|\.netrc|_netrc|\.npmrc|\.pypirc)$/i;
  const attKey = (id) => "att." + (id || "new");
  const attMem = new Map();                                            // key -> list, also when the browser storage refuses a big one
  let attOpen = "";                                                    // the card shown opened
  function attGet(id) {
    const k = attKey(id);
    if (attMem.has(k)) return attMem.get(k).slice();
    try {
      const l = JSON.parse(CF.store.get(k, "[]"));
      return Array.isArray(l) ? l.filter((a) => a && typeof a.text === "string" && typeof a.name === "string") : [];
    } catch (e) { return []; }
  }
  function attSet(id, list) {
    const k = attKey(id);
    if (!list.length) { attMem.delete(k); CF.store.del(k); return; }
    attMem.set(k, list.slice());
    const json = JSON.stringify(list.filter((a) => a.kind !== "image"));   // pictures stay in memory only (too big for the browser storage)
    if (json.length <= ATT_KEEP) CF.store.set(k, json); else CF.store.del(k);
  }
  function setAtt(list) { S.att = list; attSet(S.active, list); renderAttach(); renderComposer(); }
  function addAtt(a) {
    a.id = CF.uuid();
    a.lines = typeof a.text === "string" ? a.text.split("\n").length : 0;
    setAtt(S.att.concat([a]));
  }
  function attPreview(t) {
    const l = t.split("\n");
    return l.slice(0, 60).join("\n") + (l.length > 60 ? "\n…（还有 " + (l.length - 60) + " 行）" : "");
  }
  function renderAttach() {
    attachRow.hidden = !S.att.length;
    attachRow.replaceChildren(...S.att.map((a) => {
      if (a.kind === "image") {                       // G7: a thumbnail card
        const x = h("button", { class: "att-x", type: "button", title: "移除", "aria-label": "移除 " + a.name }, CF.iconEl("x"));
        x.addEventListener("click", () => { setAtt(S.att.filter((b) => b !== a)); if (!narrow.matches) input.focus({ preventScroll: true }); });
        return h("div", { class: "att img", title: a.name + " · " + a.w + "×" + a.h + " · " + CF.fmtBytes(a.size) },
          h("img", { src: a.thumb, alt: a.name }), x);
      }
      const open = attOpen === a.id;
      const meta = (a.kind === "file" && a.size != null ? CF.fmtBytes(a.size) + " · " : "") + a.lines + " 行";
      const head = h("button", { class: "att-h", type: "button", title: open ? "收起" : "展开看看", "aria-expanded": String(open) },
        CF.iconEl(a.kind === "file" ? "file" : "clip"), h("span", { class: "att-n", text: a.name }), h("span", { class: "att-m", text: meta }));
      head.addEventListener("click", () => { attOpen = open ? "" : a.id; renderAttach(); });
      const x = h("button", { class: "att-x", type: "button", title: "移除", "aria-label": "移除 " + a.name }, CF.iconEl("x"));
      x.addEventListener("click", () => { setAtt(S.att.filter((b) => b !== a)); if (!narrow.matches) input.focus({ preventScroll: true }); });
      return h("div", { class: "att" + (open ? " open" : "") }, head, x, open ? h("pre", { class: "att-p", text: attPreview(a.text) }) : null);
    }));
  }
  /* what the model gets: the typed text, then each attachment (a file with its name, in a code block) */
  function withAttachments(text, att) {
    const parts = text ? [text] : [];
    att.forEach((a) => {
      if (a.kind === "image") return;                 // pictures go as image blocks, not text
      if (a.kind !== "file") { parts.push(a.text); return; }
      let fence = "```";
      while (a.text.includes(fence)) fence += "`";
      const ext = (a.name.match(/\.([A-Za-z0-9_+-]{1,12})$/) || [])[1] || "";
      parts.push("文件 " + a.name + "：\n" + fence + ext.toLowerCase() + "\n" + a.text.replace(/\n$/, "") + "\n" + fence);
    });
    return parts.join("\n\n");
  }
  async function addFiles(list) {
    const files = Array.from(list || []);
    if (!files.length) return;
    if (input.disabled) { CF.toast(S.creating ? "正在创建会话，稍后再添加" : "这个会话已经结束，不能再添加文件"); return; }
    const skipped = [];
    let pictures = 0;
    for (const f of files) {
      if (/^image\//.test(f.type) && f.type !== "image/svg+xml") {
        const why = seeWhyNot();
        if (why) { pictures++; if (pictures === 1) CF.toast(why); continue; }
        if (S.att.filter((a) => a.kind === "image").length >= 8) { skipped.push(f.name + "（一条消息最多 8 张图）"); continue; }
        if (f.size > 30 * 1024 * 1024) { skipped.push(f.name + "（超过 30 MB）"); continue; }
        try {
          const im = await CF.prepImage(f);
          if (im.size > 5 * 1024 * 1024) { skipped.push(f.name + "（压缩后仍超过 5 MB）"); continue; }
          addAtt(Object.assign({ kind: "image", name: f.name || "图片" }, im));
        } catch (e) { skipped.push(f.name + "（" + (e.message || "打不开") + "）"); }
        continue;
      }
      if (SECRET_NAME.test(f.name)) { skipped.push(f.name + "（密钥文件，不会发给模型）"); continue; }
      if (f.size > FILE_MAX) { skipped.push(f.name + "（超过 1 MB）"); continue; }
      let text;
      try { text = await f.text(); } catch (e) { skipped.push(f.name + "（读不出来）"); continue; }
      if (/\u0000/.test(text.slice(0, 8000))) { skipped.push(f.name + "（不是文本文件）"); continue; }
      addAtt({ kind: "file", name: f.name, size: f.size, text: text.replace(/\r\n/g, "\n") });
    }
    const msgs = [];
    if (skipped.length) msgs.push("没有添加：" + skipped.join("、"));
    if (msgs.length) CF.toast(msgs.join("；"));
  }
  input.addEventListener("paste", (e) => {
    const dt = e.clipboardData;
    if (!dt) return;
    const text = dt.getData("text/plain") || "";
    const files = Array.from(dt.files || []);
    if (files.length && !text) { e.preventDefault(); addFiles(files); return; }          // a picture, or files copied in the explorer
    if (text.length >= LONG_CHARS || text.split("\n").length >= LONG_LINES) {
      e.preventDefault();
      const n = S.att.filter((a) => a.kind === "paste").length + 1;
      addAtt({ kind: "paste", name: "粘贴的文本" + (n > 1 ? " " + n : ""), text: text.replace(/\r\n/g, "\n") });
    }
  });
  btnClip.addEventListener("click", () => {
    const conns = connList(), on = curConns();
    const items = [{ t: "添加文件或图片…", d: "文本文件或截图；也可以直接拖进来、粘贴", icon: "clip", on: () => fileIn.click() }, "sep", { hd: "连接器" }];
    if (!conns.length) items.push({ note: "还没有可用的连接器" });
    conns.forEach((c) => {
      const isOn = c.ready && on.includes(c.id);
      if (c.local) {                                   // G9: computer control
        items.push({ t: c.name, icon: "monitor", chk: isOn, disabled: !c.ready,
          d: !c.ready ? (c.why || "这台电脑上用不了") : isOn ? "已打开 · 只在你授权的应用里点击和打字 · " + (c.stop || CF.os("Ctrl+Alt+Q")) + " 停止" : "已关闭 · 让助手看屏幕、点击和打字",
          on: () => toggleConn(c) });
        return;
      }
      items.push({ t: c.name, icon: "plug", chk: isOn, disabled: !c.ready,
        d: !c.ready ? "还没填令牌：设置 → 连接器" : (isOn ? "已打开 · " : "已关闭 · ") + (c.mode === "readwrite" ? "读写（改动 GitHub 上的内容前先问你）" : "只读"),
        on: () => toggleConn(c) });
    });
    items.push("sep", { t: "管理连接器…", icon: "key", on: () => openSettings("connectors") });
    openPop(btnClip, items, { place: "top", cls: "plus" });
  });
  /* G8: connectors. An open conversation has its own (snapshot / events); a new one starts with the ones marked "新对话默认打开"
   * in Settings unless changed here first; a conversation read back from disk takes its choice along when it resumes. */
  function connList() { return (S.st && S.st.connectors) || []; }
  function defaultConns() { return connList().filter((c) => c.ready && c.default_on).map((c) => c.id); }
  function curConns() {
    const ls = act();
    const ready = new Set(connList().filter((c) => c.ready).map((c) => c.id));
    const l = ls ? (Array.isArray(ls.connectors) ? ls.connectors : defaultConns()) : (S.conns || defaultConns());
    return l.filter((x) => ready.has(x));
  }
  /* G9: switching computer control on asks first, every time */
  function computerOk() {
    return CF.confirm({
      title: "打开电脑操控？",
      text: "打开后，助手能看你的屏幕，并像你一样点击、打字和按键。",
      detail: ["· 点击和打字只在你在卡片上授权过的应用里进行；终端、注册表编辑器、任务管理器和 cc-free 自己的窗口不能授权。",
        "· 截图会发给看图模型（设置 → 模型 里选的那个，经你配置的服务商），屏幕上别留密码、聊天记录等敏感内容。",
        "· 屏幕顶部会出现红条；按 Ctrl+Alt+Q，或把鼠标推到屏幕左上角，立即停止。",
        "· 密码、支付信息、验证码要你自己输入。"].join("\n"),
      ok: "打开电脑操控",
    });
  }
  async function toggleConn(c) {
    const ls = act(), cur = curConns(), on = !cur.includes(c.id);
    if (on && c.local && !(await computerOk())) return;
    const next = on ? cur.concat([c.id]) : cur.filter((x) => x !== c.id);
    if (!ls) { S.conns = next; renderAll(); return; }
    if (ls.recorded || ls.gone) { ls.connectors = next; renderAll(); return; }
    try {
      const r = await ls.setConnectors(next);
      ls.connectors = r.connectors || next;
      CF.toast(on ? "已打开 " + c.name + (ls.ended ? " · 重新连接后可用" : " · 从下一次请求开始可以用") : "已关闭 " + c.name);
    } catch (e) { CF.toast(e.message || "切换失败"); }
    renderAll();
  }
  fileIn.addEventListener("change", () => { const fl = Array.from(fileIn.files || []); fileIn.value = ""; addFiles(fl); });
  /* files dropped anywhere on the page land in the box (and the browser never opens them instead of cc-free) */
  let dragDepth = 0;
  const dragsFiles = (e) => !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
  document.addEventListener("dragenter", (e) => { if (!dragsFiles(e)) return; e.preventDefault(); dragDepth++; composer.classList.add("drop"); });
  document.addEventListener("dragover", (e) => { if (!dragsFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = input.disabled || CF.dialogOpen() ? "none" : "copy"; });
  document.addEventListener("dragleave", (e) => { if (!dragsFiles(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) composer.classList.remove("drop"); });
  document.addEventListener("drop", (e) => {
    if (!dragsFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    composer.classList.remove("drop");
    if (CF.dialogOpen()) return;
    /* what each dropped thing is must be read now: the drop's data is gone after the first await */
    const got = [];
    for (const it of Array.from(e.dataTransfer.items || [])) {
      if (it.kind !== "file") continue;
      const en = it.webkitGetAsEntry ? it.webkitGetAsEntry() : null;
      const f = it.getAsFile();
      if (f) got.push({ f, dir: !!(en && en.isDirectory) });
    }
    if (!got.length) Array.from(e.dataTransfer.files || []).forEach((f) => got.push({ f, dir: false }));
    dropFiles(got);
  });
  /* G10: a dropped file becomes "@path" when the backend finds it on disk (the browser never tells where a file is: it is
   * looked for by name + size + time, in the project, then Desktop / Downloads / Documents). Pictures stay pictures; what is
   * not found is added as an attachment like before. */
  const isPicture = (f) => /^image\//.test(f.type) && f.type !== "image/svg+xml";
  async function dropFiles(got) {
    if (!got.length) return;
    if (input.disabled) { CF.toast(S.creating ? "正在创建会话，稍后再添加" : "这个会话已经结束，不能再添加文件"); return; }
    const pics = got.filter((g) => !g.dir && isPicture(g.f)).map((g) => g.f);
    const rest = got.filter((g) => g.dir || !isPicture(g.f)).slice(0, 20);
    if (pics.length) addFiles(pics);
    if (!rest.length) return;
    const ls = act();
    let r = null;
    try {
      r = await CF.api.post("/api/locate", { sid: ls ? ls.id : "",
        files: rest.map((g) => ({ name: g.f.name, size: g.dir ? null : g.f.size, mtime: g.dir ? null : g.f.lastModified, dir: g.dir })) });
    } catch (e) { r = null; }
    const toks = [], attach = [], notes = [];
    rest.forEach((g, i) => {
      const hit = r && r.items && r.items[i];
      if (hit && hit.path) {
        const p = String(hit.path);
        toks.push("@" + (/\s/.test(p) || hit.where !== "project" ? '"' + p + '"' : p));
      } else if (hit && hit.reason === "secret") notes.push(g.f.name + "（密钥文件，不会发给模型）");
      else if (g.dir) notes.push(g.f.name + (hit && hit.reason === "ambiguous" ? "（项目里有好几个同名文件夹：用 @ 自己选）" : "（文件夹不在这个对话的项目里）"));
      else attach.push(g.f);
    });
    if (toks.length) {
      const v = input.value, at = document.activeElement === input ? input.selectionStart : v.length;
      const before = v.slice(0, at), after = v.slice(at);
      const ins = (before && !/\s$/.test(before) ? " " : "") + toks.join(" ") + (/^\s/.test(after) ? "" : " ");
      setInput(before + ins + after);
      input.focus();
      input.setSelectionRange(before.length + ins.length, before.length + ins.length);
    }
    if (attach.length) await addFiles(attach);
    const msg = [];
    if (attach.length) msg.push((r ? "没在项目和桌面 / 下载 / 文档里找到 " : "找不到文件位置：") + attach.map((f) => f.name).join("、") + "，按附件处理");
    if (notes.length) msg.push("没有添加：" + notes.join("、"));
    if (msg.length) CF.toast(msg.join("；"));
  }

  /* ---------- ↑ / ↓: what you sent before, newest first (like Claude Code) - from an empty box, or while looking ---------- */
  const PH_MAX = 100;
  function phList() {
    try { const l = JSON.parse(CF.store.get("prompts", "[]")); return Array.isArray(l) ? l.filter((x) => typeof x === "string") : []; }
    catch (e) { return []; }
  }
  function phAdd(text) {
    if (!text || text.length > 20000) return;
    const l = phList().filter((x) => x !== text);
    l.push(text);
    CF.store.set("prompts", JSON.stringify(l.slice(-PH_MAX)));
  }
  function phShow(text) {
    S.phText = text;
    input.value = text;
    autosize();
    renderComposer();
    input.setSelectionRange(text.length, text.length);
  }
  function phKey(e) {
    if (e.shiftKey || e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return false;
    const looking = S.ph >= 0 && input.value === S.phText;
    if (e.key === "ArrowUp") {
      if (!looking && input.value !== "") return false;
      if (looking && input.value.slice(0, input.selectionStart).includes("\n")) return false;      // not on the first line: the caret moves
      const l = phList();
      if (!l.length) return false;
      e.preventDefault();
      if (!looking) { S.phDraft = input.value; S.ph = l.length; }
      if (S.ph > 0) { S.ph--; phShow(l[S.ph]); }
      return true;
    }
    if (e.key === "ArrowDown" && looking) {
      if (input.value.slice(input.selectionEnd).includes("\n")) return false;                       // not on the last line
      e.preventDefault();
      const l = phList();
      if (S.ph >= l.length - 1) {                                                                      // past the newest: the box as it was
        S.ph = -1;
        S.phText = "";
        input.value = S.phDraft;
        autosize();
        renderComposer();
      } else { S.ph++; phShow(l[S.ph]); }
      return true;
    }
    return false;
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 220) + "px";
  }
  function curProfile() {
    const ls = act();
    if (ls && ls.profile) return ls.profile;
    const ps = (S.st && S.st.profiles) || [];
    return ps.find((p) => p.id === S.profile) || ps[0] || { id: "", name: "（没有可用的模型档案）" };
  }
  const curMode = () => { const ls = act(); return ls ? ls.mode : S.mode; };
  /* G7: the conversation's own effort level; a new one starts with the level picked on the start page (or Settings' default) */
  function curEffort() {
    const ls = act();
    const e = ls ? (ls.effort || CF.effortOf(ls.id)) : S.effort;
    return CF.EFFORT_INFO[e] ? e : ((S.st && S.st.default_effort) || "medium");
  }
  /* -> why the current model can not take level e, or "" */
  function effortWhyNot(p, e) {
    const lv = (p && p.effort) || [];
    if (!lv.length) return "「" + (p && p.name || "这个模型") + "」不支持调思考强度（服务商不接这个参数，或还没确认）";
    if (e === "off") return p.thinking_off ? "" : "「" + p.name + "」不能关掉思考";
    const mapped = (p.effort_map || {})[e];
    if (!lv.includes(e) && mapped && lv.includes(mapped)) return "「" + p.name + "」没有这一档，按「" + CF.effortLabel(mapped) + "」发";
    if (!lv.includes(e)) return "「" + p.name + "」没有这一档，会按最接近的「" + CF.effortLabel(lv.filter((x) => CF.EFFORTS.indexOf(x) <= CF.EFFORTS.indexOf(e)).pop() || lv[0]) + "」发";
    return "";
  }

  function hintText(ls) {
    if (!ls) return S.creating ? "正在启动引擎，第一次要几秒…" : S.incog ? "无痕：不留记录，关掉就没了 · Enter 发送" : "Enter 发送 · Shift+Enter 换行 · Shift+Tab 切换模式";
    if (ls.recorded) return S.creating ? "正在启动引擎并接上这个对话，第一次要几秒…" : "发一条消息就会在原来的目录里接着聊 · Enter 发送";
    if (ls.ended) return ls.canRestart && !ls.gone ? "引擎停止了：点上面的「重新连接」接着这个对话" : "这个会话已经结束";
    if (ls.attention && !input.value) {
      const ks = ls.thread.askKeys();
      if (ks.length) return "按 " + ks.join(" / ") + " 回答上面的询问 · Esc 停止";
    }
    if (ls.state === "starting") return "引擎启动中…可以先把消息发出去，它会排队";
    if (ls.busy) return "Enter 排队发送 · Esc 停止";
    return "Enter 发送 · Shift+Enter 换行 · Shift+Tab 切换模式";
  }

  function renderComposer() {
    const ls = act();
    const mode = curMode(), p = curProfile();
    const m = MODE_INFO[mode] || { label: mode };
    const ended = !!(ls && ls.ended), busy = !!(ls && ls.busy), rec = !!(ls && ls.recorded);
    btnIncog.hidden = !!ls;                                       // incognito or not is decided with a conversation's first message
    btnIncog.classList.toggle("on", S.incog);
    btnIncog.setAttribute("aria-pressed", S.incog ? "true" : "false");
    btnIncog.disabled = S.creating;
    btnMode.className = "pill mode-" + mode;
    setHTML(btnMode, '<span class="dot"></span><span class="lbl">' + esc(m.label) + "</span>" + CF.icon("chevd", "chev-d"));
    btnModel.className = "pill" + (p.uncensored ? " u" : "") + (p.ready === false ? " nokey" : "");
    setHTML(btnModel, '<span class="lbl">' + esc(p.name || p.id || "—") + "</span>" + (p.uncensored ? '<span class="ubadge">U</span>' : "") + CF.icon("chevd", "chev-d"));
    btnModel.title = p.ready === false ? "还没填「" + (p.provider_name || p.upstream) + "」的 API key：设置 → 模型" : (p.model || "");
    const ef = curEffort(), efOk = !!(p.effort && p.effort.length);
    btnEffort.className = "pill effort" + (efOk ? "" : " muted");
    setHTML(btnEffort, CF.icon("gauge") + '<span class="lbl">' + esc(efOk ? CF.effortLabel(ef) : "强度") + "</span>" + CF.icon("chevd", "chev-d"));
    btnEffort.title = efOk ? "思考强度：" + CF.effortLabel(ef) : effortWhyNot(p, ef);
    btnEffort.disabled = ended || S.creating;
    btnMode.disabled = ended;
    btnMode.title = "权限模式：" + m.label + (m.desc ? " · " + m.desc : "") + "（Shift+Tab 切换）";
    btnModel.disabled = ended || S.creating;
    banner.hidden = !p.uncensored;
    banner.lastChild.textContent = "当前会话使用 Uncensored 模型「" + p.name + "」· 仅本会话" + (p.tools === "off" ? " · 工具已关闭" : "");
    const skip = mode === "skip" && !!ls && !ended && !rec;
    skipBar.hidden = !skip;
    if (skip) {
      const back = ls.beforeSkip && ls.beforeSkip !== "skip" && MODE_INFO[ls.beforeSkip] ? ls.beforeSkip : "default";
      const b = skipBar.querySelector(".b-act");
      b.textContent = "换回「" + CF.modeLabel(back) + "」";
      b.dataset.back = back;
    }
    const canRe = !!(ls && ls.ended && ls.canRestart && !ls.gone);
    restartBar.hidden = !canRe;
    if (canRe) {                                                   // the bar says it short; the whole text is in the thread (and the tooltip)
      const first = String(ls.error || "").split("。")[0].trim();
      const bt = restartBar.querySelector(".bt");
      bt.textContent = "引擎停止了" + (first ? "：" + CF.trunc(first, 80) : "") + "。对话记录还在，可以接着聊。";
      bt.title = ls.error || "";
    }
    input.disabled = ended || S.creating;
    input.placeholder = ended ? (canRe ? "引擎停止了，先点上面的「重新连接」" : "会话已结束，点「新对话」继续") : S.creating ? (rec ? "正在接上这个对话…" : "正在创建会话…")
      : rec ? "接着这个对话说点什么…" : busy ? "继续输入会排队，本轮结束后处理…" : "给 cc-free 发消息…";
    btnClip.disabled = input.disabled;
    const conOn = curConns(), names = conOn.map((id) => (connList().find((c) => c.id === id) || { name: id }).name);
    setHTML(btnClip, CF.icon("plus") + (conOn.length ? '<span class="cn">' + CF.icon("plug") + "</span>" : ""));
    btnClip.classList.toggle("has", conOn.length > 0);
    btnClip.title = "添加文件或图片（也可以直接拖进来、粘贴截图；粘贴很长的文本会变成卡片）· 连接器"
      + (names.length ? "：已打开 " + names.join("、") : "：都关着");
    const empty = !input.value.trim() && !S.att.length;
    const stopMode = busy && empty;                                // working + empty box: the button stops
    const key = stopMode ? "stop" : "send";
    if (btnSend.dataset.k !== key) {
      btnSend.dataset.k = key;
      btnSend.replaceChildren(CF.iconEl(stopMode ? "stop" : "arrowup"));
      btnSend.setAttribute("aria-label", stopMode ? "停止" : "发送");
      btnSend.title = stopMode ? "停止 (Esc)" : "发送 (Enter)";
    }
    btnSend.disabled = ended || S.creating || (!busy && empty);
    btnEnh.hidden = ended || input.value.trim().length < 2 || (input.value.trim().startsWith("/") && !/\s/.test(input.value.trim()));
    btnEnh.disabled = S.creating || !!S.enhancing;
    btnEnh.classList.toggle("busy", !!S.enhancing);
    hint.textContent = hintText(ls);
    btnJump.hidden = !ls || ls.thread.follow;
    renderCtx();
  }
  input.addEventListener("input", () => {
    if (S.ph >= 0 && input.value !== S.phText) { S.ph = -1; S.phText = ""; }      // edited what ↑ brought back: an ordinary draft now
    autosize(); renderComposer(); saveDraftSoon();
    sugCheck();
  });
  input.addEventListener("keyup", (e) => { if (/^(ArrowLeft|ArrowRight|Home|End)$/.test(e.key)) sugCheck(); });
  input.addEventListener("click", () => sugCheck());
  input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) sugClose(); }, 0));
  input.addEventListener("keydown", (e) => {
    if (sugKey(e)) return;                                                    // G10: the "/" / "@" list has the arrows, Enter, Tab, Esc
    if ((e.key === "ArrowUp" || e.key === "ArrowDown") && phKey(e)) return;
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); }
  });
  btnSend.addEventListener("click", () => { const ls = act(); if (ls && ls.busy && !input.value.trim() && !S.att.length) stop(); else send(); });

  /* ---------- DESIGN 9v: 优化 (rewrite the draft) ---------- */
  let enhPrev = null;                                    // {before, after}: what 撤销 puts back while the box still holds `after`
  function enhHide() { enhBar.hidden = true; enhPrev = null; }
  async function enhance() {
    const draft = input.value.trim();
    if (draft.length < 2 || S.enhancing || S.creating) return;
    const ls = act();
    S.enhancing = true;
    renderComposer();
    try {
      const r = await CF.api.post("/api/prompt/enhance", { text: draft, sid: ls ? ls.id : undefined, incognito: ls ? undefined : S.incog || undefined });
      if (!r || !r.ok) { CF.toast((r && r.error) || "没有优化成"); return; }
      if (input.value.trim() !== draft) { CF.toast("优化期间你改了内容，没有替换"); return; }
      if (r.prompt.trim() === draft) { CF.toast("已经写得很清楚了，没有改"); return; }
      setInput(r.prompt);
      enhPrev = { before: draft, after: input.value };
      enhBar.querySelector(".bt").textContent = "已优化" + (r.changes ? "：" + r.changes : "，看一下再发送");
      enhBar.hidden = false;
      input.focus({ preventScroll: true });
    } catch (e) { CF.toast(e.message || "没有优化成"); }
    finally { S.enhancing = false; renderComposer(); }
  }
  btnEnh.addEventListener("click", enhance);
  enhBar.querySelector(".b-act").addEventListener("click", () => {
    if (enhPrev && input.value === enhPrev.after) setInput(enhPrev.before);
    else if (enhPrev) CF.toast("内容改过了，没法整体撤销");
    enhHide();
    input.focus({ preventScroll: true });
  });
  input.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || (CF.MAC && e.metaKey)) && e.shiftKey && !e.altKey && (e.key === "E" || e.key === "e")) { e.preventDefault(); enhance(); }
  });
  btnJump.addEventListener("click", () => { const ls = act(); if (ls) { ls.thread.scrollBottom(); renderComposer(); } });
  skipBar.querySelector(".b-act").addEventListener("click", (e) => pickMode(e.currentTarget.dataset.back || "default"));
  restartBar.querySelector(".b-act").addEventListener("click", (e) => { const ls = act(); if (ls) reconnect(ls, e.currentTarget); });

  btnIncog.addEventListener("click", () => {
    S.incog = !S.incog;
    renderComposer();
    if (S.incog) CF.toast("无痕：这个对话不会在这台电脑上留下记录，关掉它就没了");
    input.focus({ preventScroll: true });
  });
  /* The mode menu: the five modes numbered 1-5 like Claude's (the digit picks one while the menu is open). 跳过权限确认 is only
   * offered inside a running conversation - each conversation confirms it once. */
  btnMode.addEventListener("click", () => {
    const ls = act();
    const live = !!ls && !ls.recorded && !ls.ended;
    const cur = curMode();
    const ids = ((S.st && S.st.modes) || Object.keys(MODE_INFO)).filter((id) => MODE_INFO[id]);
    openPop(btnMode, [{ hd: "权限模式 · Shift+Tab 切换" }].concat(ids.map((id, i) => {
      const m = MODE_INFO[id];
      const off = id === "skip" && !live;
      return { t: m.label, d: off ? "对话开始之后才能打开（每个对话单独确认一次）" : m.desc, chk: cur === id, key: String(i + 1),
        cls: m.danger ? "danger" : "", disabled: off, on: () => pickMode(id) };
    })), { place: "top", align: "left" });
  });
  function modelItem(p, cur) {
    const tags = [];
    if (p.vision) tags.push("看图");
    if (p.effort && p.effort.length) tags.push("强度");
    if (p.vision && S.st && S.st.vision === p.id) tags.push("看图模型");
    const d = [p.model || "", p.tools === "off" ? "工具关闭" : "", p.ready === false ? "还没填 key" : ""].filter(Boolean).join(" · ");
    return { t: p.name, badge: p.uncensored ? "U" : null, tags, chk: cur === p.id, d, cls: p.ready === false ? "nokey" : "",
      q: (p.name + " " + p.id + " " + (p.model || "") + " " + (p.provider_name || "")).toLowerCase(), on: () => pickProfile(p) };
  }
  btnModel.addEventListener("click", () => {
    const ps = (S.st && S.st.profiles) || [];
    const cur = curProfile().id;
    const items = [];
    const recent = recentProfiles().map((id) => ps.find((p) => p.id === id)).filter(Boolean);
    if (ps.length > 3 && recent.length) {
      items.push({ hd: "最近用过", grp: true });
      recent.forEach((p) => items.push(Object.assign(modelItem(p, cur), { chk: false })));
    }
    const groups = new Map();
    ps.forEach((p) => {
      const g = p.provider_name || (p.upstream === "default" ? "endpoint.env" : p.upstream) || "模型";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(p);
    });
    groups.forEach((list, g) => {
      items.push({ hd: groups.size > 1 || recent.length ? g : "模型", grp: true });
      list.forEach((p) => items.push(modelItem(p, cur)));
    });
    items.push("sep", { t: "管理模型和 key…", icon: "key", on: () => openSettings("models") });
    openPop(btnModel, items, { place: "top", align: "right", cls: "models", search: ps.length > 6 ? "搜索模型" : "" });
  });
  /* 思考强度: Claude's five levels; the ones the current model can not take are greyed out with the reason */
  btnEffort.addEventListener("click", () => {
    const p = curProfile(), cur = curEffort();
    const none = !(p.effort && p.effort.length);
    const items = [{ hd: "思考强度" }, { note: none ? effortWhyNot(p, "medium") + "，下面的档位暂时用不了；换一个支持的模型（菜单里标「强度」的）就能调。"
      : "强度越高，模型想得越久、越仔细，也越费用量。每个对话单独记住；新对话的默认值在 设置 → 模型 里改。" }];
    CF.EFFORTS.forEach((e, i) => {
      const info = CF.EFFORT_INFO[e];
      const why = none ? "" : effortWhyNot(p, e);
      items.push({ t: info.label + (e === "medium" ? "（推荐）" : ""), d: why || info.desc, chk: cur === e,
        disabled: none, key: String(i + 1), cls: why && !none ? "approx" : "", on: () => pickEffort(e) });
    });
    if (p.thinking_off || cur === "off") {
      const why = effortWhyNot(p, "off"), info = CF.EFFORT_INFO.off;
      items.push("sep", { t: info.label, d: why || info.desc, chk: cur === "off", disabled: !!why, key: "0",
        on: () => pickEffort("off") });
    }
    openPop(btnEffort, items, { place: "top", align: "right", cls: "efforts" });
  });
  function recentProfiles() {
    try { return JSON.parse(CF.store.get("recentProfiles", "[]")) || []; } catch (e) { return []; }
  }
  function noteRecent(id) {
    const r = recentProfiles().filter((x) => x !== id);
    r.unshift(id);
    CF.store.set("recentProfiles", JSON.stringify(r.slice(0, 3)));
  }
  async function pickEffort(e) {
    if (!CF.EFFORT_INFO[e]) return;
    const ls = act();
    const refocus = () => { if (!narrow.matches && !CF.dialogOpen()) input.focus({ preventScroll: true }); };
    if (!ls) { S.effort = e; CF.store.set("effort", e); renderAll(); refocus(); return; }
    if (ls.recorded || ls.ended) { ls.effort = e; CF.rememberEffort(ls.id, e); renderAll(); refocus(); return; }
    if (ls.effort === e) { refocus(); return; }
    try {
      await ls.setEffort(e);
      ls.effort = e;
      CF.rememberEffort(ls.id, e);
      CF.toast("思考强度：" + CF.effortLabel(e) + " · 从下一次请求开始");
    } catch (err) { CF.toast(err.message || "切换失败"); }
    renderAll();
    refocus();
  }

  /* -> true when the mode is now `id`. For a new conversation (or one read back from disk) it is only remembered until it starts. */
  async function pickMode(id) {
    const ls = act();
    if (!MODE_INFO[id]) return false;
    const refocus = () => { if (!narrow.matches && !CF.dialogOpen()) input.focus({ preventScroll: true }); };
    if (!ls || ls.recorded) {
      if (id === "skip") { CF.toast("「跳过权限确认」要在对话开始之后打开"); return false; }
      if (ls) ls.mode = id; else S.mode = id;
      renderAll();
      refocus();
      return true;
    }
    if (ls.ended || S.modeBusy) return false;
    if (ls.mode === id) { refocus(); return true; }
    const prev = ls.mode;
    let confirm = false;
    if (id === "skip" && !ls.skipOk) {
      if (!(await confirmSkip())) { refocus(); return false; }
      confirm = true;
    }
    S.modeBusy = true;
    try {
      try { await ls.setMode(id, confirm); }
      catch (e) {
        if (e.code !== "confirm_required" || confirm || !(await confirmSkip())) throw e;
        await ls.setMode(id, true);
      }
      if (id === "skip") ls.beforeSkip = prev;
      ls.mode = id;                                                       // the backend's mode event says the same a moment later
      return true;
    } catch (e) {
      CF.toast(e.message || "切换失败");
      return false;
    } finally {
      S.modeBusy = false;
      renderAll();
      refocus();
    }
  }
  function confirmSkip() {
    return CF.confirm({
      title: "打开「跳过权限确认」？",
      text: "这个对话之后的每一个权限询问都会被自动允许：改文件、删除、运行任意命令、联网都不再问你。只有读写密钥文件和不可逆的破坏（擦盘、删除家目录 / 盘符根 / 系统目录）仍会被拒绝。",
      detail: "建议只在你信任这次任务、项目也有备份（比如 git）的时候打开。打开期间输入框上方一直有红色提示，随时可以换回来。每个对话只问这一次。",
      ok: "打开", danger: true,
    });
  }
  /* Shift+Tab: the next of the four everyday modes (跳过权限确认 is never reached this way) */
  async function cycleMode() {
    const ls = act();
    if ((ls && ls.ended) || S.modeBusy) return;
    const list = ((S.st && S.st.cycle_modes) || ["auto", "default", "acceptEdits", "plan"]).filter((m) => MODE_INFO[m] && m !== "skip");
    if (!list.length) return;
    const next = list[(list.indexOf(curMode()) + 1) % list.length];
    if (await pickMode(next)) CF.toast("权限模式：" + CF.modeLabel(next) + " · " + MODE_INFO[next].desc);
  }

  /* 重新连接 (the error card / the red bar): the backend starts the engine again with --resume */
  async function reconnect(ls, btn) {
    if (btn) btn.disabled = true;
    try {
      await ls.restart();
      CF.toast("正在重新连接，接着刚才的对话…");
    } catch (e) { CF.toast(e.message || "重新连接失败"); }
    finally { if (btn && btn.isConnected) btn.disabled = false; renderAll(); }
  }

  /* 撤销这一步 on a command that cc-free backed up first: ask, then put the files back */
  async function undoStep(ls, toolId, b) {
    const ok = await CF.confirm({
      title: "撤销这一步？",
      text: "把这条命令改动过的文件恢复成它运行之前的样子：被删除或覆盖的文件放回去，它新建的文件删掉。",
      detail: (b && b.files ? "备份里有 " + b.files + " 个文件（" + CF.fmtBytes(b.bytes) + "）。" : "") + "如果之后别的操作也改过这些文件，那些改动会被覆盖。",
      ok: "撤销",
    });
    if (!ok) return null;
    try {
      const r = await ls.undo(toolId);
      CF.toast(r.problems && r.problems.length ? "撤销了，但有 " + r.problems.length + " 处没恢复（见对话里的说明）" : "已撤销");
      return r;
    } catch (e) {
      CF.toast(e.code === "busy" ? "它还在工作：等这一轮结束再撤销" : (e.message || "撤销失败"));
      return null;
    }
  }
  async function pickProfile(p) {
    const ls = act();
    noteRecent(p.id);
    if (p.ready === false) {
      CF.toast("「" + p.name + "」还用不了：先在 设置 → 模型 里填「" + (p.provider_name || p.upstream) + "」的 API key");
      openSettings("models");
    }
    const tools = p.tools === "off" ? "，工具关闭" : "";
    if (!ls) {
      S.profile = p.id;
      CF.store.set("profile", p.id);
      renderAll();
      if (p.uncensored && p.ready !== false) CF.toast("下一个新对话会用 Uncensored 模型「" + p.name + "」：只影响那个对话" + tools);
      return;
    }
    if (ls.profile && ls.profile.id === p.id) return;
    if (ls.recorded) {
      ls.profile = p;
      renderAll();
      if (p.uncensored && p.ready !== false) CF.toast("接着聊时会用 Uncensored 模型「" + p.name + "」：只影响这个对话" + tools);
      return;
    }
    try {
      await ls.setProfile(p.id);
      CF.toast("正在换成「" + p.name + "」…");
    } catch (e) { CF.toast(e.message || "切换失败"); }
  }

  /* G7: can a picture be sent now? "" = yes, else why not. The current model sees it itself, or the vision model of
   * Settings (the gateway hands that turn to it) */
  function seeWhyNot() {
    const p = curProfile();
    if (p && p.vision) return p.ready === false ? "「" + p.name + "」还没填 API key：设置 → 模型" : "";
    const ps = (S.st && S.st.profiles) || [];
    const v = S.st && S.st.vision && ps.find((x) => x.id === S.st.vision);
    if (!v) return "「" + ((p && p.name) || "这个模型") + "」看不了图片，也没有设置看图模型：设置 → 模型 → 看图模型";
    if (v.ready === false) return "看图模型「" + v.name + "」还没填 API key：设置 → 模型";
    return "";
  }
  const imagesOf = (att) => att.filter((a) => a.kind === "image").map((a) => ({ media_type: a.media_type, data: a.data, thumb: a.thumb }));

  /* ---------- actions ---------- */
  async function send() {
    const typed = input.value.trim();
    if (S.enhancing) return;                                     // the rewrite would land on top of what was sent
    if (typed) enhHide();
    const att = S.att.slice();
    const ls = act();
    if ((!typed && !att.length) || S.creating || (ls && ls.ended)) return;
    askNotify();
    sugClose();
    const cm = !att.length && /^\/([a-z][\w-]*)(?:\s+([\s\S]*))?$/i.exec(typed);
    if (cm && guiCommand(cm[1].toLowerCase(), (cm[2] || "").trim(), typed)) return;      // G10: /clear /rename /model /effort
    const imgs = imagesOf(att);
    if (imgs.length && seeWhyNot()) { CF.toast(seeWhyNot()); return; }
    const text = withAttachments(typed, att);
    phAdd(typed);
    S.ph = -1;
    S.phText = "";
    if (ls && ls.recorded) { await resume(ls, text, imgs); return; }
    if (ls) {
      setInput("");
      setAtt([]);
      try { await ls.send(text, imgs); }                                       // carries a client_id: a retry never sends it twice
      catch (e) {
        if (act() === ls && !input.value.trim() && !S.att.length) { setInput(typed); setAtt(att); }   // as it was
        else restoreText(ls, text);                                      // in front of what is there now (or into its draft)
        CF.toast(e.message || "发送失败");
      }
      return;
    }
    S.creating = true;
    renderComposer();
    try {
      /* request_id: if the answer is lost and the request goes out again, the backend hands back the same conversation */
      const snap = await CF.api.postRetry("/api/sessions", { profile: S.profile || undefined, mode: S.mode, incognito: S.incog || undefined,
        effort: curEffort(), connectors: S.conns || undefined, engine: S.nextEngine || undefined, request_id: CF.uuid() });
      S.conns = null;                                                    // the next new conversation starts from the defaults again
      if (S.nextEngine) { CF.toast("这个对话用引擎 " + S.nextEngine + "（试用，其它对话不受影响）"); S.nextEngine = ""; renderEngineHint(); }
      const created = newLive(snap);
      CF.rememberEffort(created.id, snap.effort);
      if (created.incognito) {
        created.thread.note("无痕对话：这个对话不会在这台电脑上留下记录，关掉它就没了。想留着，先用右上角的「导出」存成 Markdown。", "info");
        S.incog = false;
      }
      setInput("");
      S.att = [];                                                        // the start page's box is empty again (they go with the message)
      attSet(null, []);
      attOpen = "";
      S.creating = false;
      openSession(created.id);
      input.focus({ preventScroll: true });
      try { await created.send(text, imgs); }
      catch (e) { restoreText(created, text); CF.toast(e.message || "发送失败"); }
    } catch (e) {
      CF.toast(e.message || "创建会话失败");
    } finally {
      S.creating = false;
      renderAll();
    }
  }

  /* The first message of a conversation read back from disk: start the engine with --resume (same id, same file, same folder),
   * then it is an ordinary live conversation. The Thread - what is on screen - stays the same. */
  async function resume(ls, text, imgs) {
    S.creating = true;
    S.resuming = ls.id;
    renderComposer();
    try {
      const snap = await CF.api.postRetry("/api/sessions", { resume: ls.id, profile: (ls.profile && ls.profile.id) || undefined,
        mode: ls.mode === "skip" ? "default" : ls.mode, effort: curEffort(),
        connectors: Array.isArray(ls.connectors) ? ls.connectors : undefined, request_id: CF.uuid() });
      ls.becomeLive(snap);
      setInput("");
      setAtt([]);
      S.creating = false;
      renderAll();
      try { await ls.send(text, imgs); }
      catch (e) { restoreText(ls, text); CF.toast(e.message || "发送失败"); }
    } catch (e) {
      CF.toast(e.code === "already_open" ? "这个对话已经在别处打开了，刷新一下就能看到它" : (e.message || "接上对话失败"));
      if (e.code === "already_open" || e.code === "no_such_history") refresh();
    } finally {
      S.creating = false;
      S.resuming = "";
      renderAll();
      scheduleHistory(400);
    }
  }

  /* 停止 (Esc / the stop button): the turn stops and every queued message is withdrawn - their texts come back into the box, so
   * nothing is lost and nothing runs on its own later (Claude Code does the same). */
  async function stop() {
    const ls = act();
    if (!ls || !ls.busy || S.stopping) return;
    S.stopping = true;
    try {
      const r = await ls.interrupt();
      const back = ((r && r.cancelled) || []).map((c) => c && c.text).filter(Boolean);
      if (back.length) {
        restoreText(ls, back.join("\n\n"));
        CF.toast("已停止 · 排队的 " + back.length + " 条消息放回了输入框");
      }
    } catch (e) { CF.toast(e.message || "停止失败"); }
    setTimeout(() => { S.stopping = false; }, 1200);
  }

  async function closeSession(ls) {
    const working = ls.busy || ls.attention;
    const lose = ls.incognito && !!ls.title;                         // an incognito conversation with content: closing it is the end of it
    if (working || lose) {
      const ok = await CF.confirm({
        title: lose ? "关闭这个无痕对话？" : "关闭这个对话？",
        text: lose ? "无痕对话关闭后就没了，这台电脑上不会留下任何记录。" + (working ? "它现在还在工作中。" : "")
          : "它还在工作中，现在关掉会中断这一轮。对话记录会留在历史里，之后可以接着聊。",
        detail: lose ? "想留着的话，先点右上角的「导出」存成 Markdown。" : "",
        ok: lose ? "关闭并丢弃" : "关闭", danger: lose,
      });
      if (!ok) return;
    }
    try { await ls.close(); }
    catch (e) { if (e.code !== "no_such_session") { CF.toast(e.message || "关闭失败"); return; } }
    S.sessions.delete(ls.id);
    S.unread.delete(ls.id);
    S.ctx.delete(ls.id);
    if (S.active === ls.id) { input.value = ""; goHome(); } else renderAll();
    draftSet(ls.id, "");
    attSet(ls.id, []);
    scheduleHistory(300);
  }

  /* ---------- G6: versions of a conversation (编辑 / 重试 / 回到这里 / ‹ › / 从这里分叉) ---------- */
  const OP_NAME = { edit: "编辑", retry: "重试", rewind: "回到这里", switch: "切换版本", fork: "分叉" };
  const modeFor = (ls) => (ls.mode === "skip" ? "default" : ls.mode) || undefined;     // 跳过权限确认 is confirmed again, never carried over

  async function branchOp(ls, op, d) {
    if (S.branching) return false;
    if (ls.gone) { CF.toast("这个会话已经关闭了：从左边的历史里重新打开它再" + OP_NAME[op]); return false; }
    if (ls.busy || ls.attention) { CF.toast("它还在工作：等这一轮结束再" + OP_NAME[op]); return false; }
    if (ls.ended && !ls.recorded && (op === "rewind" || op === "switch")) {      // (编辑 / 重试 / 分叉 start an engine of their own)
      CF.toast("它的引擎已经停了：先点「重新连接」，再" + OP_NAME[op]);
      return false;
    }
    if (!ls.canBranch) {
      CF.toast(ls.incognito ? "无痕对话没有保存记录，不能" + OP_NAME[op] : "先在这个分叉里发一条消息，它有了自己的记录后才能" + OP_NAME[op]);
      return false;
    }
    S.branching = true;
    try {
      if (op === "switch") return await switchTo(ls, d);
      if (op === "fork") return await forkAt(ls, d);
      return await rewrite(ls, op, d);
    } catch (e) {
      CF.toast(e.message || OP_NAME[op] + "失败");
      if (e.code === "no_such_version" && ls.recorded) reloadRecorded(ls).catch(() => {});
      return false;
    } finally {
      S.branching = false;
      renderAll();
    }
  }

  /* ‹ › / 恢复: continue another version where it ends. The files stay as they are now. */
  async function switchTo(ls, d) {
    const touched = ls.thread.changes.size > 0;
    const r = await ls.branch("switch", { leaf: d.leaf, request_id: CF.uuid() });
    if (r.already) return true;
    if (ls.recorded) await reloadRecorded(ls);
    if (touched) CF.toast((d.kind === "恢复" ? "已恢复" : "已切换到这个" + (d.kind || "版本")) + " · 文件不会跟着变，还是现在的样子");
    return true;
  }

  /* 从这里分叉: a new conversation that goes on after this turn; the original stays as it is */
  async function forkAt(ls, d) {
    const r = await ls.branch("fork", { uuid: d.uuid, profile: (ls.profile && ls.profile.id) || undefined, mode: modeFor(ls),
      effort: ls.effort || CF.effortOf(ls.id) || undefined, request_id: CF.uuid() });
    const nl = S.sessions.get(r.snapshot.id) || newLive(r.snapshot);
    CF.rememberEffort(nl.id, r.snapshot.effort);
    openSession(nl.id);
    input.focus({ preventScroll: true });
    CF.toast("已分叉 · 这是一个新对话，原对话没有变");
    scheduleHistory(400);
    return true;
  }

  /* what to do with the files edited since that message: ask (only when there are some) -> {convo, files} | null */
  async function askRewind(op, p) {
    const dry = p.dry && !p.dry.error ? p.dry : null;
    const files = dry ? dry.files : (p.changed || []);
    const canFiles = !!p.files && !(p.dry && p.dry.error);
    const cmds = p.commands || [];
    if (op !== "rewind" && !files.length) return { convo: true, files: false };          // nothing to put back: just do it
    const body = [];
    if (op === "rewind") body.push(h("p", { class: "modal-text", text: (p.turns ? (p.turns > 1 ? "从这条消息开始的 " + p.turns + " 轮对话" : "这一轮对话") + "会收起来（还在记录里，随时可以点「恢复」拿回来）。" : "") + "这条消息会放回输入框，改一改再发。" }));
    if (files.length) {
      const shown = files.slice(0, 8).map((f) => CF.rel(f, ls0 ? ls0.cwd : ""));
      body.push(h("p", { class: "modal-text", text: (op === "rewind" ? "这之后改过 " : "这条消息之后改过 ") + files.length + " 个文件" + (dry && (dry.insertions || dry.deletions) ? "（+" + dry.insertions + " / −" + dry.deletions + " 行）" : "") + "：" }));
      body.push(h("ul", { class: "modal-files" }, shown.map((f) => h("li", { text: f })), files.length > 8 ? h("li", { class: "dim", text: "……还有 " + (files.length - 8) + " 个" }) : null));
      if (!canFiles) body.push(h("div", { class: "modal-detail", text: "这些文件没有快照，恢复不了" + (p.dry && p.dry.error ? "：" + p.dry.error : "") + "。只能改对话，文件保持现在的样子。" }));
    }
    if (cmds.length && (files.length || op === "rewind")) body.push(h("div", { class: "modal-detail", text: "注意：命令（Bash 等）做的改动不会恢复，例如：" + cmds.slice(0, 3).join("；") }));
    let title, actions;
    if (op === "rewind") {
      title = "回到这条消息之前？";
      actions = files.length && canFiles
        ? [{ label: "算了", value: null }, { label: "只回退文件", value: { convo: false, files: true } }, { label: "只回退对话", value: { convo: true, files: false } },
           { label: "对话和文件都回到这里（推荐）", value: { convo: true, files: true }, kind: "primary" }]
        : [{ label: "算了", value: null }, { label: "回到这里", value: { convo: true, files: false }, kind: "primary" }];
    } else {
      title = op === "edit" ? "改过的文件要一起恢复吗？" : "重试之前，改过的文件要恢复吗？";
      actions = canFiles
        ? [{ label: "算了", value: null }, { label: "只改对话，文件不动", value: { convo: true, files: false } }, { label: "连文件一起恢复（推荐）", value: { convo: true, files: true }, kind: "primary" }]
        : [{ label: "算了", value: null }, { label: op === "edit" ? "发送（文件不动）" : "重试（文件不动）", value: { convo: true, files: false }, kind: "primary" }];
    }
    return CF.dialog({ title, body, actions, wide: files.length > 0 }).done;
  }
  let ls0 = null;                   // (the conversation askRewind is about: file paths are shown relative to its folder)

  /* 编辑 (d.text: the new wording) / 重试 / 回到这里 */
  async function rewrite(ls, op, d) {
    ls0 = ls;
    const p = await ls.branch("rewind_preview", { uuid: d.uuid });
    const c = await askRewind(op, p);
    if (!c) return false;
    if (op === "rewind") {
      const r = await ls.branch("rewind", { uuid: d.uuid, convo: c.convo, files: c.files, request_id: CF.uuid() });
      if (r.convo && ls.recorded) await reloadRecorded(ls);
      if (r.convo && typeof r.text === "string" && r.text) restoreText(ls, r.text);
      CF.toast(!r.convo ? "文件已恢复，对话没有变" : r.files ? "对话和文件都回到了这条消息之前" : "回到了这条消息之前 · 它放回了输入框");
      return true;
    }
    const body = { uuid: d.uuid, files: c.files, client_id: CF.uuid(), request_id: CF.uuid() };
    if (op === "edit") body.text = d.text;
    const idle = ls.recorded || ls.ended;            // no engine has it open: the backend starts one for the new version
    if (idle) { body.profile = (ls.profile && ls.profile.id) || undefined; body.mode = modeFor(ls); body.effort = curEffort(); S.resuming = ls.id; }
    try {
      const r = await ls.branch(op, body);
      if (idle && r.snapshot) { ls.becomeLive(r.snapshot, true); scheduleHistory(400); }
      if (ls.id === S.active) ls.thread.scrollBottom();
      return true;
    } finally { if (idle) S.resuming = ""; }
  }

  /* a conversation shown from its transcript: read it again (another version is the current one now) */
  async function reloadRecorded(ls) {
    const view = await CF.api.get("/api/history/" + ls.id);
    ls.thread.reset();
    ls.activity = new CF.Activity();
    if (view.meta) { ls.meta = view.meta; ls.title = view.meta.title || ls.title; }
    ls.loadHistory(view);
    if (ls.id === S.active) ls.thread.scrollBottom();
    scheduleHistory(300);
  }

  /* ---------- sessions ---------- */
  const HOOKS = {
    change: (kind, ls) => onChange(kind, ls),
    restore: (ls, text) => restoreText(ls, text),
    undo: (ls, toolId, b) => undoStep(ls, toolId, b),
    restart: (ls, btn) => reconnect(ls, btn),
    branch: (ls, op, d) => branchOp(ls, op, d),
  };
  function newLive(snap) {
    const ls = new CF.LiveSession(snap, scroller, HOOKS);
    S.sessions.set(ls.id, ls);
    return ls;
  }

  let renderTimer = 0, actTimer = 0;
  function onChange(kind, ls) {
    if (kind === "fatal") { refresh(); return; }                       // the browser gave up on a stream: find out why
    if (kind === "follow") { if (ls.id === S.active) btnJump.hidden = ls.thread.follow; return; }
    if (kind === "activity") {                                          // many a second while text streams: the panel at most 5 times
      if (ls.id === S.active && !actTimer) actTimer = setTimeout(() => { actTimer = 0; renderPanel(); renderHeader(); }, 200);
      return;
    }
    if (ls) noteAttention(ls);
    if (kind === "done") { noteDone(ls); ctxSoon(ls); }
    if (kind === "context") ctxSoon(ls, 200);
    if (kind === "state" && ls && ls.state === "idle") ctxSoon(ls, 300);         // e.g. back after a restart for a new threshold
    if (!renderTimer) renderTimer = setTimeout(() => { renderTimer = 0; renderAll(); }, 30);
  }

  function showNothingScrolled(ls) { scroller.scrollTop = ls.thread.follow ? scroller.scrollHeight : ls.scrollTop; }

  function leave() {
    const prev = act();
    if (!prev) return;
    prev.scrollTop = scroller.scrollTop;
    prev.thread.visible = false;
    prev.detach();
    if (prev.recorded) dropRecorded(prev);                              // a read-only copy of a file: opening it again reads the file again
  }
  function dropRecorded(ls) {
    ls.thread.dispose();
    S.sessions.delete(ls.id);
  }

  function openSession(id) {
    const ls = S.sessions.get(id);
    if (!ls) return;
    if (act() !== ls) {
      saveDraftNow();                                                   // what was typed stays with the conversation it was typed in
      leave();
      input.value = draftGet(id);
      autosize();
      S.att = attGet(id);                                               // and so do its attachments
      attOpen = "";
      S.ph = -1;
      renderAttach();
    }
    S.active = id;
    CF.store.set("active", id);
    S.seen.clear();
    S.openFiles.clear();
    scroller.replaceChildren(ls.root);
    $("bottom").replaceChildren(composerWrap);
    autosize();                                                         // (measured once the box is on the page again)
    ls.thread.visible = true;
    ls.attach();
    showNothingScrolled(ls);
    S.unread.delete(id);                                                // G10: seen now
    if (!ls.recorded && !S.ctx.has(id)) ctxSoon(ls, 0);
    if (narrow.matches) closeSidebar();
    renderAll();
  }

  /* A conversation from the history list. Open (live) ones just come to the front; the others are read from their transcript and
   * shown as they were, with no engine behind them until a message is sent (see resume). opt: {open: bool, quiet: bool}. */
  async function openHistory(id, opt) {
    const o = opt || {};
    if (S.sessions.get(id) && !(S.sessions.get(id).recorded && o.open)) { openSession(id); return true; }
    S.opening = id;
    if (o.open) {                                                        // the list says it is open: make sure we know the live one
      await refresh();
      if (S.sessions.get(id)) { openSession(id); return true; }
    }
    let view;
    try { view = await CF.api.get("/api/history/" + id); }
    catch (e) {
      if (S.opening === id && !o.quiet) CF.toast(e.code === "no_such_history" ? "这条记录已经不在了" : (e.message || "打开失败"));
      if (e.code === "no_such_history") scheduleHistory(0);
      return false;
    }
    if (S.opening !== id) return false;                                  // another click got there first
    S.opening = "";
    if (S.sessions.get(id)) { openSession(id); return true; }
    const meta = view.meta;
    const ps = (S.st && S.st.profiles) || [];
    const prof = (meta.profile && ps.find((p) => p.id === meta.profile.id)) || ps.find((p) => p.id === S.profile) || ps[0] || null;
    const ls = CF.LiveSession.recorded(meta, prof, S.mode, scroller, HOOKS);
    ls.loadHistory(view);
    S.sessions.set(id, ls);
    openSession(id);
    return true;
  }

  function greeting() {
    const hr = new Date().getHours();
    return (hr < 6 ? "夜深了" : hr < 12 ? "早上好" : hr < 18 ? "下午好" : "晚上好") + "，今天想做点什么？";
  }
  function useChip(c) {
    if (c.mode) S.mode = c.mode;
    input.value = c.text;
    autosize();
    renderAll();
    input.focus();
  }
  function homeEl() {
    const wd = S.st && S.st.work_dir;
    return h("div", { class: "home" },
      h("h1", { html: CF.icon("logo") + "<span>" + esc(greeting()) + "</span>" }),
      h("div", { class: "slot" }, composerWrap),
      h("div", { class: "chips" }, CHIPS.map((c) => h("button", { class: "chip", type: "button", on: { click: () => useChip(c) } }, CF.iconEl(c.icon), c.text))),
      h("div", { class: "note", text: wd ? "新的对话会在 " + wd + " 里工作" : "" }));
  }

  function goHome() {
    if (S.active) {
      saveDraftNow();
      input.value = draftGet(null);
      autosize();
      S.att = attGet(null);
      attOpen = "";
      S.ph = -1;
      renderAttach();
    }
    leave();
    S.active = null;
    CF.store.set("active", "");
    S.seen.clear();
    S.openFiles.clear();
    scroller.replaceChildren(homeEl());
    $("bottom").replaceChildren();
    if (narrow.matches) closeSidebar();
    renderAll();
    if (!narrow.matches) input.focus({ preventScroll: true });
  }

  /* ---------- polling the backend ---------- */
  function fatal(title, text) {
    S.fatal = true;
    $("fatalTitle").textContent = title;
    $("fatalText").textContent = text;
    $("fatal").hidden = false;
  }

  async function refresh() {
    if (S.refreshing || S.fatal) return;
    S.refreshing = true;
    try {
      const st = await CF.api.get("/api/state");
      S.down = false;
      S.st = st;
      const seen = new Set();
      notePins(st.sessions);
      st.sessions.forEach((snap) => {
        seen.add(snap.id);
        const ls = S.sessions.get(snap.id);
        if (ls && ls.recorded) { if (S.resuming !== snap.id) swapRecorded(ls, snap); }      // (our own resume takes it over by itself)
        else if (ls) {
          const was = ls.busy;
          ls.apply(snap);
          if (!ls.stream) {                                                        // G10: in the background only the poll sees it
            if (was && !ls.busy && !ls.ended) noteFinished(ls);
            noteAttention(ls);
          }
          if (ls.id === S.active && !ls.stream && !ls.ended) ls.attach();               // reconnected elsewhere: follow it again
        } else newLive(snap);
      });
      S.sessions.forEach((ls, id) => {
        if (ls.recorded || seen.has(id) || Date.now() - ls.bornAt < 6000) return;      // a session created a moment ago may not be in an older poll
        if (id === S.active) ls.markGone();
        else { ls.detach(); ls.thread.dispose(); S.sessions.delete(id); }
      });
      if (!S.profile || !st.profiles.some((p) => p.id === S.profile)) S.profile = st.default_profile;
      /* the list of past conversations follows what the live ones do: a turn ended, a conversation was opened or closed */
      const hsig = st.sessions.map((s) => s.id + ":" + s.state + ":" + (s.title || "")).join("|");
      if (hsig !== S.hist.sig) { S.hist.sig = hsig; if (S.hist.loaded) scheduleHistory(600); }
      else if (S.hist.loaded && Date.now() - S.hist.at > 20000) scheduleHistory(0);
    } catch (e) {
      if (e.status === 401 || e.status === 403) fatal("请从启动器打开这个页面", e.message || "缺少有效的登录 cookie。关掉这个标签页，用 start-gui.bat 重新打开。");
      else S.down = true;
    } finally {
      S.refreshing = false;
    }
    renderAll();
  }

  /* The conversation we were only reading was continued somewhere else (another tab): it is a live one now. What is on screen stays
   * (it is the conversation up to now); everything that happens from here on arrives through its event stream. */
  function swapRecorded(ls, snap) {
    ls.becomeLive(snap);
    if (S.active === ls.id) CF.toast("这个对话刚在别处被接着聊了，现在是打开着的那一份");
  }

  /* ---------- history: the engine's transcripts on disk (read-only list, search, export, delete) ---------- */
  let histSeq = 0, histTimer = 0;
  const sigOf = (items) => items.length + ":" + items.map((i) => i.id + "," + i.updated + "," + i.turns + "," + i.title + "," + i.open + "," + (i.pinned || 0)).join("|");
  function scheduleHistory(ms) {
    clearTimeout(histTimer);
    histTimer = setTimeout(loadHistory, ms);
  }
  async function loadHistory() {
    const q = S.q.trim();
    const mine = ++histSeq;
    const H = S.hist;
    try {
      const r = await CF.api.get("/api/history" + (q ? "?q=" + encodeURIComponent(q) : ""));
      if (mine !== histSeq) return;                                      // a newer request is on its way
      const sig = sigOf(r.items);
      notePins(r.items);
      if (q) {
        if (H.resQ !== r.q || H.resSig !== sig) H.ver++;
        H.res = r.items; H.resQ = r.q; H.resTotal = r.total; H.resSig = sig;
      } else {
        if (H.allSig !== sig) H.ver++;
        H.all = r.items; H.allSig = sig;
      }
      if (H.err) H.ver++;
      H.err = "";
    } catch (e) {
      if (mine !== histSeq) return;
      if (e.status === 401 || e.status === 403) return;                  // refresh() explains the sign-in problem
      if (H.err !== (e.message || "读取失败")) H.ver++;
      H.err = e.message || "读取失败";
    }
    H.loaded = true;
    H.at = Date.now();
    renderSidebar();
  }

  /* Download the conversation as Markdown (the server builds it from the transcript, or from the live log for incognito ones). */
  async function exportConv(id) {
    try {
      const r = await fetch("/api/history/" + id + "/export", { credentials: "same-origin" });
      if (!r.ok) {
        let msg = "导出失败（" + r.status + "）";
        try { msg = (await r.json()).error.message || msg; } catch (e) { /* not JSON */ }
        throw new Error(msg);
      }
      const cd = r.headers.get("Content-Disposition") || "";
      const m = /filename\*=UTF-8''([^;]+)/i.exec(cd) || /filename="([^"]+)"/i.exec(cd);
      let name = "cc-free-" + id.slice(0, 8) + ".md";
      if (m) { try { name = decodeURIComponent(m[1]); } catch (e) { name = m[1]; } }
      const url = URL.createObjectURL(await r.blob());
      const a = h("a", { href: url, download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 15000);
      CF.toast("已导出：" + name);
    } catch (e) { CF.toast(e.message || "导出失败"); }
  }

  async function deleteHistory(it) {
    const ok = await CF.confirm({
      title: "删除这条对话？",
      text: "「" + CF.trunc(it.title || "新对话", 40) + "」会从这台电脑上删除，删除后无法恢复。",
      detail: [it.turns + " 轮", CF.fmtBytes(it.size), it.cwd].filter(Boolean).join(" · "),
      ok: "删除", danger: true,
    });
    if (!ok) return;
    try {
      const r = await CF.api.del("/api/history/" + it.id);
      CF.toast(r.skipped && r.skipped.length ? "已删除（有 " + r.skipped.length + " 项是链接，没有动它们）" : "已删除");
    } catch (e) {
      CF.toast(e.code === "no_such_history" ? "这条记录已经不在了" : (e.message || "删除失败"));
    }
    const ls = S.sessions.get(it.id);
    if (ls && ls.recorded) { if (S.active === it.id) { input.value = ""; goHome(); } else dropRecorded(ls); }
    draftSet(it.id, "");
    attSet(it.id, []);
    scheduleHistory(0);
  }

  function histMenu(anchor, it) {
    openPop(anchor, [
      { t: "打开", d: "先只读查看，发一条消息就接着聊", icon: "clock", on: () => openHistory(it.id, { open: it.open }) },
      { t: "重命名…", icon: "pencil", on: () => renameDialog(it.id, it.title) },
      { t: pinnedOf(it.id) ? "取消置顶" : "置顶", icon: "pin", on: () => nameConv(it.id, { pinned: !pinnedOf(it.id) }) },
      { t: "导出为 Markdown", icon: "download", on: () => exportConv(it.id) },
      "sep",
      it.open ? { t: "删除…", d: "这个对话正开着，先把它关掉", icon: "trash", disabled: true }
        : { t: "删除…", d: "从这台电脑上删除记录，无法恢复", icon: "trash", on: () => deleteHistory(it) },
    ], { place: "bottom", align: "right" });
  }

  /* ---------- sidebar ---------- */
  function dayDiff(ts) {
    const a = new Date(ts), b = new Date();
    a.setHours(0, 0, 0, 0);
    b.setHours(0, 0, 0, 0);
    return Math.round((b - a) / 86400000);
  }
  const groupOf = (ts) => { const d = dayDiff(ts); return d <= 0 ? "今天" : d === 1 ? "昨天" : d <= 7 ? "7 天内" : d <= 30 ? "30 天内" : "更早"; };

  function itemEl(s) {
    const el = h("div", { class: "item" + (s.id === S.active ? " active" : ""), role: "button", tabindex: "0", title: (s.incognito ? "无痕 · " : "") + (s.title || "新对话") },
      s.incognito ? CF.iconEl("ghost", "gi") : null,
      h("span", { class: "t", text: s.title || "新对话" }),
      s.profile && s.profile.uncensored ? h("span", { class: "ubadge", text: "U" }) : null,
      s.attention ? h("span", { class: "attn", title: "在等你确认" }) : s.ended ? h("span", { class: "gone", text: "已结束" }) : s.busy ? h("span", { class: "live", title: "进行中" })
        : S.unread.has(s.id) ? h("span", { class: "unread", title: "已完成，还没看" }) : null,
      h("button", { class: "x", type: "button", title: "关闭这个会话", "aria-label": "关闭这个会话" }, CF.iconEl("x")));
    el.addEventListener("click", (e) => { if (e.target.closest(".x")) { e.stopPropagation(); closeSession(s); } else openSession(s.id); });
    el.addEventListener("contextmenu", (e) => { e.preventDefault(); liveMenu(el, s); });                 // G10
    el.addEventListener("dblclick", (e) => { if (e.target.closest(".t")) { e.preventDefault(); renameDialog(s.id, s.title); } });
    el.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target === el) { e.preventDefault(); openSession(s.id); } });
    return el;
  }

  /* text with the search words marked (DOM nodes, never innerHTML: the text comes from the conversation) */
  function hl(text, terms) {
    text = String(text);
    if (!terms || !terms.length) return [text];
    const re = new RegExp("(" + terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "ig");
    return text.split(re).map((part, i) => (!part ? null : i % 2 ? h("mark", { text: part }) : part));
  }
  function snipEl(sn, terms) {
    const who = { user: "你", assistant: "助手", tool: "工具" }[sn.role];
    return h("div", { class: "snip" }, who ? h("span", { class: "who", text: who + "：" }) : null, hl(sn.text, terms));
  }

  /* one past conversation; `terms` = the search words when the list is a search result */
  function histEl(it, terms) {
    const lv = S.sessions.get(it.id);
    const live = lv && !lv.recorded ? lv : null;                         // it is open right now
    const meta = [CF.fullTime(it.updated), it.turns + " 轮"].concat(it.tools ? [it.tools + " 次工具调用"] : []).join(" · ");
    const kebab = h("button", { class: "kebab", type: "button", title: "更多", "aria-label": "更多操作" }, CF.iconEl("more"));
    const el = h("div", { class: "item hist" + (it.id === S.active ? " active" : ""), role: "button", tabindex: "0", title: [it.title || "新对话", it.cwd, meta].filter(Boolean).join("\n") },
      h("span", { class: "t" }, hl(it.title || "新对话", terms)),
      it.fork ? h("span", { class: "ftag", text: "分叉", title: "从「" + (it.fork.title || "另一个对话") + "」分叉出来的" }) : null,
      it.profile && it.profile.uncensored ? h("span", { class: "ubadge", text: "U" }) : null,
      live ? (live.attention ? h("span", { class: "attn", title: "在等你确认" }) : live.busy ? h("span", { class: "live", title: "进行中" }) : h("span", { class: "opened", text: "已打开" }))
        : terms ? h("span", { class: "when", text: CF.when(it.updated) }) : null,
      kebab);
    if (terms && it.snippet) el.append(snipEl(it.snippet, terms));
    const go = () => openHistory(it.id, { open: it.open });
    el.addEventListener("click", (e) => { if (!e.target.closest(".kebab")) go(); });
    el.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target === el) { e.preventDefault(); go(); } });
    kebab.addEventListener("click", (e) => { e.stopPropagation(); histMenu(kebab, it); });
    el.addEventListener("contextmenu", (e) => { e.preventDefault(); histMenu(kebab, it); });
    el.addEventListener("dblclick", (e) => { if (e.target.closest(".t")) { e.preventDefault(); renameDialog(it.id, it.title); } });     // G10
    return el;
  }
  function moreBtn(n) {
    const b = h("button", { class: "hist-more", type: "button", text: "显示更多（还有 " + n + " 条）" });
    b.addEventListener("click", () => { S.shown += HIST_STEP; renderSidebar(); });
    return b;
  }

  let sbSig = "";
  function renderSidebar() {
    const q = S.q.trim();
    const terms = q ? q.toLowerCase().split(/\s+/).filter(Boolean).slice(0, 8) : null;
    const H = S.hist;
    const live = Array.from(S.sessions.values()).filter((s) => !s.recorded).sort((a, b) => (b.lastActivity || 0) - (a.lastActivity || 0));
    const ready = !q || H.resQ === q.slice(0, 200);                      // the results on hand are for this very query
    const sig = [S.active, q, H.ver, S.shown, ready, H.loaded, Array.from(S.pins.keys()).join(","), Array.from(S.unread).join(",")].concat(live.map((s) => [s.id, s.title, s.busy, s.attention, s.ended, s.incognito, s.profile && s.profile.uncensored].join(","))).join("|");
    if (sig === sbSig) return;
    sbSig = sig;
    const nodes = [];
    if (H.err) {
      const retry = h("button", { type: "button", text: "重试" });
      retry.addEventListener("click", () => loadHistory());
      nodes.push(h("div", { class: "hist-err" }, "读取历史记录失败：" + H.err, retry));
    }
    if (!q) {
      const openIds = new Set(live.map((s) => s.id));
      /* G10: 置顶 first (newest pin first), open or not; then the open ones; then the rest by day */
      const pins = live.filter((s) => pinnedOf(s.id)).map((s) => ({ s, at: pinnedOf(s.id) }))
        .concat(H.all.filter((it) => !openIds.has(it.id) && pinnedOf(it.id)).map((it) => ({ it, at: pinnedOf(it.id) })))
        .sort((a, b) => b.at - a.at);
      if (pins.length) { nodes.push(h("div", { class: "grp", text: "置顶" })); pins.forEach((x) => nodes.push(x.s ? itemEl(x.s) : histEl(x.it, null))); }
      const unpinned = live.filter((s) => !pinnedOf(s.id));
      if (unpinned.length) { nodes.push(h("div", { class: "grp", text: "已打开" })); unpinned.forEach((s) => nodes.push(itemEl(s))); }
      const rows = H.all.filter((it) => !openIds.has(it.id) && !pinnedOf(it.id));
      let last = "";
      rows.slice(0, S.shown).forEach((it) => {
        const g = groupOf(it.updated);
        if (g !== last) { nodes.push(h("div", { class: "grp", text: g })); last = g; }
        nodes.push(histEl(it, null));
      });
      if (rows.length > S.shown) nodes.push(moreBtn(rows.length - S.shown));
      if (!live.length && !rows.length && H.loaded && !H.err) nodes.push(h("div", { class: "empty-hist", text: "还没有对话" }));
    } else {
      const res = ready ? H.res : [];
      const have = new Set(res.map((it) => it.id));
      const own = live.filter((s) => !have.has(s.id) && terms.every((t) => (s.title || "").toLowerCase().includes(t)));      // e.g. incognito ones
      own.forEach((s) => nodes.push(itemEl(s)));
      res.slice(0, S.shown).forEach((it) => nodes.push(histEl(it, terms)));
      if (res.length > S.shown) nodes.push(moreBtn(res.length - S.shown));
      if (!ready) nodes.push(h("div", { class: "empty-hist", text: "正在搜索…" }));
      else if (!own.length && !res.length) nodes.push(h("div", { class: "empty-hist", text: "没有匹配的对话" }));
      else if (H.resTotal > res.length) nodes.push(h("div", { class: "empty-hist", text: "共 " + H.resTotal + " 条匹配，只列出前 " + res.length + " 条，换个更具体的词试试" }));
    }
    $("history").replaceChildren(...nodes);
  }
  let qTimer = 0;
  $("q").addEventListener("input", (e) => {
    S.q = e.target.value;
    S.shown = 150;
    renderSidebar();                                                     // what is already known shows at once
    clearTimeout(qTimer);
    qTimer = setTimeout(loadHistory, 250);
  });

  /* ---------- header ---------- */
  function renderHeader() {
    const ls = act(), p = curProfile();
    setHTML($("title"), ls ? esc(ls.title || "新对话") + '<span class="sub">' + esc(p.name || "") + "</span>" : "");
    $("titleU").hidden = !(ls && p.uncensored);
    $("recTag").hidden = !(ls && ls.recorded);
    $("incTag").hidden = !(ls && ls.incognito);
    $("btnExport").hidden = !ls || (!ls.recorded && !ls.title);          // nothing to export from an empty conversation
    const pOpen = $("app").classList.contains("panel-open");
    $("btnPanel").classList.toggle("on", pOpen && S.pview === "changes");
    $("btnAct").classList.toggle("on", pOpen && S.pview === "activity");
    $("btnAct").setAttribute("aria-pressed", pOpen && S.pview === "activity" ? "true" : "false");
    $("actLive").hidden = !(ls && !ls.recorded && ls.activity.busy);      // a turn (or background work) runs: a pulsing dot on the button
    const lost = !!(ls && ls.link === "lost");
    $("connTag").hidden = !(S.down || lost);
    $("connTag").textContent = S.down ? "后端没有响应…" : "连接中断，正在重连…";
    const gw = S.st && S.st.gateway;
    $("gwTag").hidden = !(gw && gw.up === false);
    $("gwTag").title = (gw && gw.error) || "";
    const wd = (ls && ls.cwd) || (S.st && S.st.work_dir) || "";
    $("projName").textContent = wd ? (CF.norm(wd).split("/").filter(Boolean).pop() || wd) + (ls ? "" : " · 默认工作区") : "工作目录";
    const n = Array.from(S.sessions.values()).filter((s) => s.attention || (S.unread.has(s.id) && !s.recorded)).length;      // G10: "(1) cc-free"
    document.title = (n ? "(" + n + ") " : "") + (ls && ls.title ? ls.title + " · " : "") + "cc-free";
    $("title").title = ls ? "点一下改名" : "";
  }

  /* ---------- right panel: 改动 (changes) | 进度 (activity) - one at a time, each with its own header button ---------- */
  let panelSig = "", actSig = "";
  function renderPanel() {
    const ls = act();
    const ch = ls ? Array.from(ls.thread.changes.values()) : [];
    const cnt = $("cnt");
    cnt.hidden = !ch.length;
    cnt.textContent = String(ch.length);
    if (S.pview === "activity") { ctxSig = ""; renderActivity(ls); return; }
    if (S.pview === "context") { renderCtxPanel(ls); return; }
    if (S.pview === "preview") { renderPreview(); return; }
    actSig = ""; ctxSig = "";
    $("panelTitle").textContent = "改动";
    $("panel").setAttribute("aria-label", "本会话的改动");
    $("panelCount").textContent = ch.length ? "（" + ch.length + " 个文件）" : "";
    const sig = (ls ? ls.id : "") + "|" + ch.map((c) => c.path + ":" + c.parts.length + ":" + c.add + ":" + c.dele).join(",");
    if (sig === panelSig) return;
    panelSig = sig;
    const body = $("panelBody");
    ch.forEach((c) => { if (!S.seen.has(c.path)) { if (!S.seen.size) S.openFiles.add(c.path); S.seen.add(c.path); } });
    if (!ch.length) {
      body.replaceChildren(h("div", { class: "panel-empty", html: "这个会话还没有改动文件<br>编辑 / 写入文件后会出现在这里" }));
      return;
    }
    body.replaceChildren(...ch.map((c) => {
      const lang = CF.hl.languageOf(c.path);
      const i = c.path.lastIndexOf("/");
      const dir = i >= 0 ? c.path.slice(0, i + 1) : "", fn = i >= 0 ? c.path.slice(i + 1) : c.path;
      const card = h("div", { class: "fchg" + (S.openFiles.has(c.path) ? " open" : "") });
      const head = h("button", { class: "fchg-head", type: "button" }, CF.iconEl("chev", "chev"),
        h("span", { class: "nm", html: esc(fn) + (dir ? ' <span class="dir">' + esc(dir) + "</span>" : "") }),
        h("span", { class: "a", text: "+" + c.add }), h("span", { class: "d", text: "−" + c.dele }));
      head.addEventListener("click", () => {
        card.classList.toggle("open");
        if (card.classList.contains("open")) S.openFiles.add(c.path); else S.openFiles.delete(c.path);
      });
      const bd = h("div", { class: "fchg-body" });
      c.parts.forEach((part, k) => {
        if (c.parts.length > 1) bd.append(h("div", { class: "sepl", text: "第 " + (k + 1) + " 次修改" }));
        bd.append(CF.views.diffEl(part.hunks, lang, 120));
      });
      card.append(head, bd);
      return card;
    }));
  }

  /* 进度: what the conversation on screen is doing (activity.js). Drawn only while it shows; opened items stay open. */
  function renderActivity(ls) {
    panelSig = "";                                                       // the changes view draws again when it comes back
    $("panelTitle").textContent = "进度";
    $("panel").setAttribute("aria-label", "进度");
    $("panelCount").textContent = "";
    if (!$("app").classList.contains("panel-open")) { actSig = ""; return; }
    const a = ls ? ls.activity : null;
    const opened = ls ? ls.avOpen || (ls.avOpen = new Set()) : new Set();
    const sig = (ls ? ls.id : "") + "|" + (a ? a.rev : 0) + "|" + (ls ? ls.avRev || 0 : 0);
    if (sig === actSig) return;
    actSig = sig;
    const body = $("panelBody");
    const top = body.scrollTop;
    const toggle = (key) => {
      if (opened.has(key)) opened.delete(key); else opened.add(key);
      ls.avRev = (ls.avRev || 0) + 1;
      renderPanel();
    };
    body.replaceChildren(a ? CF.activityView(a, { cwd: ls.cwd, open: opened, toggle, jump: jumpTo })
      : h("div", { class: "panel-empty", html: "还没有打开对话<br>发出消息后，这里实时显示它在做什么" }));
    body.scrollTop = top;
  }

  /* a step in the 进度 panel -> its row in the conversation (its group opens, it lights up for a moment) */
  function jumpTo(id) {
    const ls = act();
    if (!ls || !id) return;
    const el = Array.from(ls.root.querySelectorAll(".tool[data-id]")).find((x) => x.dataset.id === id);
    if (!el) { CF.toast("这一步在对话里找不到了"); return; }
    const g = el.closest(".tg");
    if (g && !g.classList.contains("open")) g.classList.add("open");
    if (narrow.matches) setPanel(false);
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.remove("flash");
    void el.offsetWidth;                                                 // (restart the animation)
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 1600);
  }
  setInterval(() => {                                                   // the clocks of a running turn move once a second
    const ls = act();
    if (S.pview === "activity" && $("app").classList.contains("panel-open") && ls && ls.activity.running && !document.hidden) CF.activityTick($("panelBody"));
  }, 1000);

  function renderAll() {
    renderSidebar();
    renderHeader();
    renderComposer();
    renderPanel();
  }

  /* ---------- chrome ---------- */
  /* `save` = the person did it on purpose on a wide window; automatic closing on narrow windows is never remembered. */
  function closeSidebar(save) { $("app").classList.add("sb-closed"); if (save) CF.store.set("sb", "0"); renderHeader(); }
  function openSidebar(save) { $("app").classList.remove("sb-closed"); if (save) CF.store.set("sb", "1"); renderHeader(); }
  const toggleSidebar = () => ($("app").classList.contains("sb-closed") ? openSidebar(!narrow.matches) : closeSidebar(!narrow.matches));
  /* view: "changes" | "activity" (left out: the one it showed last). A wide window opens it again next time. */
  function setPanel(open, view) {
    if (view) S.pview = view;
    $("app").classList.toggle("pv-wide", !!open && S.pview === "preview");
    $("app").classList.toggle("panel-open", open);
    if (!narrow.matches) CF.store.set("panel", open ? S.pview : "");
    renderPanel();
    renderHeader();
  }
  /* each header button: opens its view; pressed again (its view is showing) it folds the panel away */
  function togglePanel(view) {
    if ($("app").classList.contains("panel-open") && S.pview === view) setPanel(false); else setPanel(true, view);
  }

  $("btnNew").addEventListener("click", goHome);
  $("btnSbClose").addEventListener("click", () => closeSidebar(!narrow.matches));
  $("btnSbOpen").addEventListener("click", () => openSidebar(!narrow.matches));
  $("scrim").addEventListener("click", () => { closeSidebar(false); setPanel(false); });
  $("btnPanel").addEventListener("click", () => togglePanel("changes"));
  $("btnAct").addEventListener("click", () => togglePanel("activity"));
  $("btnPanelClose").addEventListener("click", () => setPanel(false));
  $("btnTheme").addEventListener("click", () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  $("gwTag").addEventListener("click", async () => {
    CF.toast("正在启动本地网关…");
    try {
      const st = await CF.api.post("/api/gateway/ensure", {});
      CF.toast(st && st.up ? "网关已启动" : "网关没有起来：" + ((st && st.error) || "未知原因"));
    } catch (e) { CF.toast(e.message || "启动失败"); }
    refresh();
  });

  $("btnProj").addEventListener("click", (e) => {
    const wd = (S.st && S.st.work_dir) || "";
    const ls = act();
    openPop(e.currentTarget, [
      { hd: "工作目录" },
      { t: CF.norm(wd).split("/").filter(Boolean).pop() || wd, d: wd + " · 新对话默认在这里工作", icon: "folder", chk: !ls || CF.norm(ls.cwd) === CF.norm(wd) },
      ls && CF.norm(ls.cwd) !== CF.norm(wd) ? { t: CF.norm(ls.cwd).split("/").filter(Boolean).pop() || ls.cwd, d: ls.cwd + " · 当前对话", icon: "folder", chk: true } : null,
      "sep",
      { t: "选择其他文件夹…", d: "之后的版本加入；每个对话的工作目录在创建时定下，之后不变", disabled: true },
    ].filter(Boolean), { place: "top", align: "left" });
  });

  /* The settings dialog (settings.js) gets what it may touch through this object; the rest it reads from the backend itself. */
  function openSettings(section) {
    closePop();
    return CF.openSettings({
      theme: () => S.theme,
      setTheme: applyTheme,
      modes: MODE_INFO,
      state: () => S.st,
      defaults: () => ({ mode: S.mode, profile: S.profile }),
      setMode(id) { if (MODE_INFO[id] && id !== "skip") S.mode = id; renderAll(); },           // the next new conversation
      setProfile(id) { S.profile = id; CF.store.set("profile", id); renderAll(); },
      setEffort(e) { if (CF.EFFORT_INFO[e] && !act()) { S.effort = e; CF.store.set("effort", e); } renderAll(); },
      notify: () => (notifyOn() ? "on" : "off"),
      setNotify(v) { CF.store.set("notify", v === "off" ? "off" : "on"); askedNotify = false; askNotify(); },
      restartGateway: async () => { const st = await CF.api.post("/api/gateway/restart", {}); await refresh(); return st; },
      refresh,
      ensureGateway: async () => { const st = await CF.api.post("/api/gateway/ensure", {}); await refresh(); return st; },
      onHistory: () => scheduleHistory(0),
      engine: () => { const ls = act(); return ls && ls.info && ls.info.version ? ls.info.version : ""; },
      startOn(v) { S.nextEngine = v || ""; renderEngineHint(); goHome(); requestAnimationFrame(() => { autosize(); input.focus({ preventScroll: true }); }); },   // 9r: one conversation on another version
      nextEngine: () => S.nextEngine || "",
      engineChanged: loadEngineInfo,
      quit: quitApp,
    }, section);
  }

  /* "退出 cc-free" (settings): the backend answers, then stops every engine and the gateway it started. The page says so and
   * tries to close its own window (an app window opened by the launcher normally may; a browser tab may refuse - the text covers it). */
  async function quitApp() {
    try { await CF.api.post("/api/shutdown", {}); }
    catch (e) { CF.toast(e.message || "退出失败"); return; }
    fatal("cc-free 已退出", "所有对话都已停下，对话记录都保存在这台电脑上。现在可以关掉这个窗口；下次双击桌面上的 cc-free 就能接着用。");
    setTimeout(() => { try { window.close(); } catch (e) { /* not ours to close */ } }, 600);
  }

  /* Closing the window ends cc-free (the launcher then stops the backend): ask first while a turn is running or waiting for you. */
  window.addEventListener("beforeunload", (e) => {
    if (S.fatal) return;
    const working = Array.from(S.sessions.values()).some((ls) => !ls.recorded && !ls.ended && (ls.busy || ls.attention));
    if (working) { e.preventDefault(); e.returnValue = ""; }
  });
  $("btnSettings").addEventListener("click", () => openSettings());
  $("btnExport").addEventListener("click", () => { const ls = act(); if (ls) exportConv(ls.id); });
  $("title").addEventListener("click", () => { const ls = act(); if (ls) renameDialog(ls.id, ls.title); });         // G10

  /* macOS: the page's own tooltips and placeholders say ⌘K / ⌘B (the shortcuts take Ctrl or ⌘) */
  if (CF.MAC) document.querySelectorAll("[title], [placeholder]").forEach((el) => {
    if (el.title) el.title = CF.os(el.title);
    if (el.placeholder) el.placeholder = CF.os(el.placeholder);
  });
  document.addEventListener("keydown", (e) => {
    if (CF.dialogOpen()) return;                                         // a dialog owns the keyboard while it is open
    if (popKey(e)) return;                                               // so does an open menu (digits, arrows, Esc)
    const mod = e.ctrlKey || e.metaKey;
    const tg = e.target;
    /* typing somewhere: a text field, or the message box with something in it */
    const typing = !!tg && (tg.isContentEditable || tg.tagName === "SELECT" || tg.tagName === "INPUT"
      || (tg.tagName === "TEXTAREA" && (tg !== input || !!input.value)));
    if (e.key === "Escape") {
      if (e.target === $("q")) {                                         // in the search box Esc means "clear the search", not "stop the turn"
        if (S.q) { $("q").value = ""; S.q = ""; S.shown = 150; renderSidebar(); loadHistory(); } else $("q").blur();
      } else stop();
    }
    else if (e.key === "Tab" && e.shiftKey && !mod && !e.altKey && (tg === input || tg === document.body || !tg)) {
      e.preventDefault();                                                // Shift+Tab in the message box: next permission mode
      cycleMode();
    }
    else if (/^[1-9]$/.test(e.key) && !mod && !e.altKey && !e.shiftKey && !typing) {
      const ls = act();                                                  // 1 / 2 / 3 answer the newest card (like Claude Code)
      if (ls && !ls.recorded && ls.thread.askKey(e.key)) e.preventDefault();
    }
    else if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); openSidebar(); $("q").focus(); }
    else if (mod && e.key.toLowerCase() === "b") { e.preventDefault(); toggleSidebar(); }
  });
  window.addEventListener("resize", closePop);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

  /* ---------- boot ---------- */
  async function boot() {
    applyTheme(CF.store.get("theme", "system"));
    const hp = new URLSearchParams(location.hash.slice(1));              // #theme=dark&sb=0&mode=plan&... (handy for screenshots)
    if (hp.get("theme")) applyTheme(hp.get("theme"));
    if (narrow.matches || CF.store.get("sb", "1") === "0") $("app").classList.add("sb-closed");
    if (hp.get("sb") === "0") $("app").classList.add("sb-closed");
    if (hp.get("sb") === "1") $("app").classList.remove("sb-closed");
    if (hp.get("q")) { S.q = hp.get("q"); $("q").value = S.q; }
    S.profile = CF.store.get("profile", "");
    S.effort = CF.store.get("effort", "");
    CF.store.del("mode");                                                // (G3 kept the default mode here; it lives in Settings -> 权限 now)
    input.value = draftGet(null);
    autosize();
    S.att = attGet(null);
    renderAttach();
    await refresh();
    if (S.fatal) return;
    const dm = S.st && S.st.default_mode;
    if (dm && MODE_INFO[dm] && dm !== "skip") S.mode = dm;
    if (!CF.EFFORT_INFO[S.effort]) S.effort = (S.st && S.st.default_effort) || "medium";
    await loadHistory();
    if (hp.get("mode") && MODE_INFO[hp.get("mode")] && hp.get("mode") !== "skip") S.mode = hp.get("mode");
    if (hp.get("profile") && S.st && S.st.profiles.some((p) => p.id === hp.get("profile"))) S.profile = hp.get("profile");
    const want = hp.get("s") || CF.store.get("active", "");
    let shown = false;
    if (want && S.sessions.has(want)) { openSession(want); shown = true; }
    else if (want && UUID.test(want)) shown = await openHistory(want, { quiet: true });      // e.g. after a restart: the conversation is still on disk
    if (!shown) goHome();
    const pv = hp.get("panel") === "1" ? "changes" : hp.get("panel") === "act" ? "activity" : narrow.matches ? "" : CF.store.get("panel", "");
    if (pv === "changes" || pv === "activity" || pv === "context") setPanel(true, pv);
    if (hp.get("pv") && act()) CF.openPreview(act().id, hp.get("pv"));        // #s=<id>&pv=docs/a.pdf (screenshots)
    if (hp.get("send")) { setInput(hp.get("send")); setTimeout(send, 150); }
    const pops = { model: btnModel, mode: btnMode, effort: btnEffort, proj: $("btnProj") };
    if (hp.get("pop") === "settings") setTimeout(() => openSettings(hp.get("sec") || ""), 150);
    else if (hp.get("pop") && pops[hp.get("pop")]) setTimeout(() => pops[hp.get("pop")].click(), 150);
    const poll = async () => {
      await refresh();
      if (!S.fatal) setTimeout(poll, document.hidden ? 8000 : 3000);
    };
    setTimeout(poll, 3000);
  }

  /* 9r: what the engine in use can not carry right now (features paused for it) and whether npm has a newer version
   * (the backend looks once a day, only at npm). Paused features: every control marked for it is hidden (app.css). */
  async function loadEngineInfo() {
    let eg = null;
    try { eg = await CF.api.get("/api/engine"); } catch (e) { return; }
    S.engineInfo = eg;
    const off = new Set((eg.paused || []).map((x) => x.id));
    for (const c of document.body.classList) if (c.startsWith("cap-off-") && !off.has(c.slice(8))) document.body.classList.remove(c);
    off.forEach((id) => document.body.classList.add("cap-off-" + id));
    const b = $("btnSettings");
    b.classList.toggle("has-dot", !!eg.update);
    b.title = eg.update ? "设置 · 有新的引擎版本 " + eg.update : "设置";
  }
  function renderEngineHint() {
    let el = $("nextEngine");
    if (!S.nextEngine) { if (el) el.remove(); return; }
    if (!el) {
      el = h("div", { id: "nextEngine", class: "next-engine" });
      composer.insertBefore(el, input);
    }
    const x = h("button", { class: "link", type: "button", text: "取消" });
    x.addEventListener("click", () => { S.nextEngine = ""; renderEngineHint(); });
    el.replaceChildren(h("span", { text: "下一个新对话用引擎 " + S.nextEngine + "（试用，不影响其它对话）" }), x);
  }
  setInterval(() => { if (!S.fatal && !document.hidden) loadEngineInfo(); }, 30 * 60 * 1000);

  window.CF.app = { S, openSession, openHistory, goHome, send, stop, act, refresh, input, loadHistory, openSettings, exportConv, pickMode, cycleMode };
  boot().then(loadEngineInfo);
})();
