/* App shell: sidebar history + search, header, composer (mode / model-profile pills), popovers, changes panel, theme, routing.
 * Everything here is a front-end prototype over recorded data; there is no backend. Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h, esc = CF.esc;
  const DATA = window.CF_DATA || { sessions: [], placeholders: [] };
  const $ = (id) => document.getElementById(id);

  const MODES = [
    { id: "default", label: "询问权限", desc: "写文件、有副作用的命令先问你" },
    { id: "acceptEdits", label: "自动接受编辑", desc: "文件编辑直接执行，命令仍会询问" },
    { id: "plan", label: "计划模式", desc: "只读分析并给出计划，不修改任何东西" },
  ];
  const PROFILES = [
    { id: "normal", label: "deepseek-v4.1-flash", tag: "日常", desc: "普通模型，已验证的档案", u: false },
    { id: "uncensored", label: "Uncensored（示例档案）", tag: "必要时", desc: "主动选择才会用；会话带醒目标记，工具默认关闭", u: true },
  ];
  const SAMPLE_FILES = ["README.md", "inventory/cli.py", "inventory/pricing.py", "inventory/report.py", "tests/test_pricing.py"];
  const CHIPS = [
    { id: "t1", icon: "file", text: "解释项目结构" },
    { id: "t2", icon: "pencil", text: "修复失败的单元测试" },
    { id: "t3", icon: "terminal", text: "给命令行加 --json 选项" },
    { id: "perm", icon: "shield", text: "演示权限询问" },
  ];
  const CANNED = [
    "这是**原型占位回复**：真实版本会把你的消息交给 Claude Code 引擎，并把引擎的事件实时显示在这里。",
    "",
    "## 排版示例",
    "",
    "正文使用衬线字体，中英文混排时是这样：Claude Code、`inline code` 与 *强调* 的显示效果。",
    "",
    "- 列表项一：支持 **加粗** 和 [链接样式](#)",
    "- 列表项二",
    "  - 嵌套的子项",
    "  - 另一个子项",
    "",
    "```python",
    "def total_value(items):",
    "    # 求库存总值",
    "    return round(sum(i.qty * i.unit_price for i in items), 2)",
    "```",
    "",
    "| 功能 | 状态 |",
    "|---|---|",
    "| 流式输出 | 已模拟 |",
    "| 权限卡片 | 可点击 |",
    "",
    "> 引用块：用来展示被引用的内容。",
  ].join("\n");

  const S = { sessions: [], active: null, mode: "default", profile: "normal", running: false, q: "", theme: "system", openFiles: new Set(), seen: new Set() };
  const byId = (id) => S.sessions.find((s) => s.id === id);
  const narrow = window.matchMedia("(max-width: 899px)");
  const dark = window.matchMedia("(prefers-color-scheme: dark)");

  /* ---------- sessions ---------- */
  (function initSessions() {
    const now = Date.now();
    const rec = DATA.sessions.slice().sort((a, b) => (a.t0 < b.t0 ? 1 : -1));
    rec.forEach((s, i) => S.sessions.push(Object.assign({}, s, { recorded: true, date: now - (4 + i * 23) * 60000 })));
    DATA.placeholders.forEach((p) => S.sessions.push({ id: p.id, title: p.title, placeholder: true, profile: p.uncensored ? "uncensored" : "normal", date: now - p.ago * 86400000 }));
  })();

  /* ---------- theme ---------- */
  function applyTheme(pref) {
    S.theme = pref;
    CF.store.set("theme", pref);
    document.documentElement.dataset.theme = pref === "dark" || (pref === "system" && dark.matches) ? "dark" : "light";
    $("btnTheme").replaceChildren(CF.iconEl(document.documentElement.dataset.theme === "dark" ? "sun" : "moon"));
    $("btnTheme").title = document.documentElement.dataset.theme === "dark" ? "切换到浅色" : "切换到深色";
  }
  dark.addEventListener("change", () => { if (S.theme === "system") applyTheme("system"); });

  /* ---------- popovers ---------- */
  let popEl = null, popAnchor = null;
  function closePop() {
    if (popEl) popEl.remove();
    if (popAnchor) popAnchor.classList.remove("on");
    popEl = popAnchor = null;
  }
  function openPop(anchor, items, opt) {
    const o = opt || {};
    if (popAnchor === anchor) { closePop(); return; }
    closePop();
    const el = h("div", { class: "pop", role: "menu" });
    if (o.title) el.append(h("div", { class: "hd", text: o.title }));
    items.forEach((it) => {
      if (it === "sep") { el.append(h("div", { class: "sep" })); return; }
      if (it.hd) { el.append(h("div", { class: "hd", text: it.hd })); return; }
      const b = h("button", { class: "opt", type: "button", disabled: !!it.disabled, role: "menuitem" },
        it.icon ? CF.iconEl(it.icon) : null,
        h("span", { style: "min-width:0;flex:1" },
          h("div", { class: "o-t" }, it.t, it.badge ? h("span", { class: "ubadge", text: it.badge }) : null),
          it.d ? h("div", { class: "o-d", text: it.d }) : null),
        it.chk ? CF.iconEl("check", "chk") : null);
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
  }
  document.addEventListener("mousedown", (e) => {
    if (popEl && !popEl.contains(e.target) && !(popAnchor && popAnchor.contains(e.target))) closePop();
  });

  /* ---------- composer ---------- */
  const input = h("textarea", { rows: 1, placeholder: "给 cc-free 发消息…", "aria-label": "消息输入框" });
  const btnPlus = h("button", { class: "icon-btn", type: "button", title: "添加", "aria-label": "添加" }, CF.iconEl("plus"));
  const btnMode = h("button", { class: "pill", type: "button", "aria-label": "权限模式" });
  const btnModel = h("button", { class: "pill", type: "button", "aria-label": "模型档案" });
  const btnSend = h("button", { class: "send", type: "button", "aria-label": "发送" });
  const banner = h("div", { class: "banner", hidden: true }, CF.iconEl("warn"), h("span", { text: "当前会话使用 Uncensored 档案 · 仅本会话 · 工具默认关闭" }));
  const composer = h("div", { class: "composer" }, banner, input,
    h("div", { class: "cbar" }, h("div", { class: "l" }, btnPlus, btnMode), h("div", { class: "r" }, btnModel, btnSend)));
  const composerWrap = h("div", { class: "composer-wrap" }, composer, h("div", { class: "hint", text: "原型 · 回放录制的真实事件，未连接任何模型" }));

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 220) + "px";
  }
  function renderComposer() {
    const m = MODES.find((x) => x.id === S.mode) || MODES[0];
    const p = PROFILES.find((x) => x.id === S.profile) || PROFILES[0];
    btnMode.className = "pill mode-" + m.id;
    btnMode.innerHTML = '<span class="dot"></span><span>' + esc(m.label) + "</span>" + CF.icon("chevd", "chev-d");
    btnModel.className = "pill" + (p.u ? " u" : "");
    btnModel.innerHTML = "<span>" + esc(p.label) + "</span>" + (p.u ? '<span class="ubadge">U</span>' : "") + CF.icon("chevd", "chev-d");
    banner.hidden = !p.u;
    btnSend.replaceChildren(CF.iconEl(S.running ? "stop" : "arrowup"));
    btnSend.setAttribute("aria-label", S.running ? "停止" : "发送");
    btnSend.disabled = !S.running && !input.value.trim();
  }
  input.addEventListener("input", () => { autosize(); renderComposer(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  btnSend.addEventListener("click", () => (S.running ? player.stop() : send()));
  btnMode.addEventListener("click", () => openPop(btnMode,
    MODES.map((m) => ({ t: m.label, d: m.desc, chk: S.mode === m.id, on: () => { S.mode = m.id; renderComposer(); } })).concat(["sep",
      { t: "完全访问", d: "默认隐藏：需先在本地配置文件里开启，开启后常驻红色提示", disabled: true }]),
    { place: "top", align: "left" }));
  btnModel.addEventListener("click", () => openPop(btnModel,
    [{ hd: "模型档案（密钥只在你的本地配置里，界面看不到）" }].concat(PROFILES.map((p) => ({ t: p.label, badge: p.u ? "U" : null, d: p.tag + " · " + p.desc, chk: S.profile === p.id, on: () => setProfile(p.id) }))),
    { place: "top", align: "right" }));
  btnPlus.addEventListener("click", () => openPop(btnPlus,
    [{ hd: "插入文件引用" }].concat(SAMPLE_FILES.map((f) => ({ t: f, icon: "file", on: () => { input.value += (input.value && !/\s$/.test(input.value) ? " " : "") + "@" + f + " "; autosize(); renderComposer(); input.focus(); } })),
      ["sep", { t: "上传图片 / 附件", d: "文本模型不支持，已砍掉", icon: "plus", disabled: true }]),
    { place: "top", align: "left" }));

  function setProfile(id) {
    S.profile = id;
    const s = byId(S.active);
    if (s && !s.placeholder) s.profile = id;
    renderAll();
    if (id === "uncensored") CF.toast("已切到 Uncensored 档案：仅本会话，工具默认关闭");
  }

  /* ---------- thread / player ---------- */
  const col = h("div", { class: "col" });
  const scroller = $("scroll");
  const thread = new CF.Thread(col, scroller);
  thread.onChanges = () => renderPanel();
  const player = new CF.Player(thread, {
    mode: () => S.mode,
    setMode: (m) => { S.mode = m; renderComposer(); CF.toast("本会话已切换为：" + MODES.find((x) => x.id === m).label); },
    onEnd: () => { S.running = false; renderAll(); },
  });

  /* ---------- sidebar ---------- */
  function dayDiff(ts) {
    const a = new Date(ts), b = new Date();
    a.setHours(0, 0, 0, 0);
    b.setHours(0, 0, 0, 0);
    return Math.round((b - a) / 86400000);
  }
  const groupOf = (ts) => { const d = dayDiff(ts); return d <= 0 ? "今天" : d === 1 ? "昨天" : d <= 7 ? "7 天内" : d <= 30 ? "30 天内" : "更早"; };

  function renderSidebar() {
    const q = S.q.trim().toLowerCase();
    const list = S.sessions
      .filter((s) => !q || s.title.toLowerCase().includes(q) || (s.events || []).some((e) => e.text && String(e.text).toLowerCase().includes(q)))
      .sort((a, b) => b.date - a.date);
    const nodes = [];
    if (!list.length) nodes.push(h("div", { class: "empty-hist", text: q ? "没有匹配的对话" : "还没有对话" }));
    let last = "";
    list.forEach((s) => {
      const g = groupOf(s.date);
      if (g !== last) { nodes.push(h("div", { class: "grp", text: g })); last = g; }
      nodes.push(h("button", { class: "item" + (s.id === S.active ? " active" : ""), type: "button", title: s.title, on: { click: () => openSession(s.id) } },
        h("span", { class: "t", text: s.title }),
        s.profile === "uncensored" ? h("span", { class: "ubadge", text: "U" }) : null,
        S.running && s.id === S.active ? h("span", { class: "live", title: "进行中" }) : null));
    });
    $("history").replaceChildren(...nodes);
  }
  $("q").addEventListener("input", (e) => { S.q = e.target.value; renderSidebar(); });

  /* ---------- header ---------- */
  function renderHeader() {
    const s = byId(S.active);
    const p = PROFILES.find((x) => x.id === S.profile) || PROFILES[0];
    $("title").innerHTML = esc(s ? s.title : "新对话") + (s && !s.placeholder ? '<span class="sub">' + esc(p.label) + "</span>" : "");
    $("titleU").hidden = !p.u;
    $("btnReplay").hidden = !(s && s.recorded && !S.running);
    $("btnPanel").classList.toggle("on", $("app").classList.contains("panel-open"));
  }

  /* ---------- changes panel ---------- */
  function renderPanel() {
    const body = $("panelBody");
    const ch = Array.from(thread.changes.values());
    const cnt = $("cnt");
    cnt.hidden = !ch.length;
    cnt.textContent = String(ch.length);
    $("panelCount").textContent = ch.length ? "（" + ch.length + " 个文件）" : "";
    ch.forEach((c) => { if (!S.seen.has(c.path)) { if (!S.seen.size) S.openFiles.add(c.path); S.seen.add(c.path); } });
    if (!ch.length) {
      body.replaceChildren(h("div", { class: "panel-empty", html: "这个会话还没有改动文件<br>编辑 / 写入文件后会出现在这里" }));
      return;
    }
    body.replaceChildren(...ch.map((c) => {
      const lang = CF.hl.languageOf(c.path);
      const i = c.path.lastIndexOf("/");
      const dir = i >= 0 ? c.path.slice(0, i + 1) : "", fn = i >= 0 ? c.path.slice(i + 1) : c.path;
      const open = S.openFiles.has(c.path);
      const card = h("div", { class: "fchg" + (open ? " open" : "") });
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

  /* ---------- views ---------- */
  function greeting() {
    const hr = new Date().getHours();
    return (hr < 6 ? "夜深了" : hr < 12 ? "早上好" : hr < 18 ? "下午好" : "晚上好") + "，今天想做点什么？";
  }
  function homeEl() {
    const slot = h("div", { class: "slot" }, composerWrap);
    return h("div", { class: "home" },
      h("h1", { html: CF.icon("logo") + "<span>" + esc(greeting()) + "</span>" }),
      slot,
      h("div", { class: "chips" }, CHIPS.map((c) => h("button", { class: "chip", type: "button", on: { click: () => openSession(c.id, { play: true }) } }, CF.iconEl(c.icon), c.text))),
      h("div", { class: "note", text: "点上面的示例，会用录制的真实事件完整回放一次任务（含流式输出、工具调用和权限询问）。" }));
  }
  const placeholderNote = () => h("div", { class: "placeholder-note", html: "<b>示例会话</b>这是原型里的占位条目，没有内容。<br>真实版本会列出 .cc-free 里的全部历史，支持搜索、续聊和导出。" });

  function goHome() {
    if (player.running) player.stop();
    S.active = null;
    S.seen.clear();
    S.openFiles.clear();
    thread.clear();
    scroller.replaceChildren(homeEl());
    $("bottom").replaceChildren();
    if (narrow.matches) closeSidebar();
    renderAll();
    if (!narrow.matches) input.focus({ preventScroll: true });
  }

  function openSession(id, o) {
    const opt = o || {};
    const s = byId(id);
    if (!s) return;
    if (player.running) player.stop();
    S.active = id;
    S.profile = s.profile || "normal";
    S.seen.clear();
    S.openFiles.clear();
    thread.clear();
    thread.cwd = s.cwd || "";
    scroller.replaceChildren(col);
    $("bottom").replaceChildren(composerWrap);
    if (s.placeholder) col.append(placeholderNote());
    else if (opt.play) play(s);
    else player.run(CF.clone(s.events || []), { instant: true });
    if (narrow.matches) closeSidebar();
    renderAll();
  }

  function play(s) {
    thread.clear();
    S.running = true;
    renderAll();
    player.run(CF.clone(s.events || []), {});
  }

  function send() {
    const text = input.value.trim();
    if (!text || S.running) return;
    let s = byId(S.active);
    if (!s || s.placeholder) {
      s = { id: "u" + Date.now(), title: CF.trunc(text, 22), events: [], live: true, date: Date.now(), profile: S.profile, cwd: "" };
      S.sessions.unshift(s);
      openSession(s.id);
    }
    input.value = "";
    autosize();
    const evs = [{ k: "user", text, at: 0 }, { k: "text", text: CANNED, at: 900 }, { k: "done", ms: 1400, tools: 0, at: 1400 }];
    s.events = (s.events || []).concat(evs);
    S.running = true;
    renderAll();
    player.run(evs, {});
  }

  /* ---------- chrome ---------- */
  /* `save` = the person did it on purpose on a wide window; automatic closing on narrow windows is never remembered. */
  function closeSidebar(save) { $("app").classList.add("sb-closed"); if (save) CF.store.set("sb", "0"); renderHeader(); }
  function openSidebar(save) { $("app").classList.remove("sb-closed"); if (save) CF.store.set("sb", "1"); renderHeader(); }
  const toggleSidebar = () => ($("app").classList.contains("sb-closed") ? openSidebar(!narrow.matches) : closeSidebar(!narrow.matches));
  function setPanel(open) { $("app").classList.toggle("panel-open", open); renderHeader(); }

  function renderAll() {
    renderSidebar();
    renderHeader();
    renderComposer();
    renderPanel();
    document.querySelectorAll(".chip").forEach((c) => {
      c.disabled = S.profile === "uncensored";
      c.title = c.disabled ? "Uncensored 档案默认关闭工具，而示例回放需要工具" : "";
    });
  }

  $("btnNew").addEventListener("click", goHome);
  $("btnSbClose").addEventListener("click", () => closeSidebar(!narrow.matches));
  $("btnSbOpen").addEventListener("click", () => openSidebar(!narrow.matches));
  $("scrim").addEventListener("click", () => { closeSidebar(false); setPanel(false); });
  $("btnPanel").addEventListener("click", () => setPanel(!$("app").classList.contains("panel-open")));
  $("btnPanelClose").addEventListener("click", () => setPanel(false));
  $("btnTheme").addEventListener("click", () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  $("btnReplay").addEventListener("click", () => { const s = byId(S.active); if (s) play(s); });
  $("btnProj").addEventListener("click", (e) => openPop(e.currentTarget, [
    { hd: "工作目录" },
    { t: "work", d: "E:\\cc-free\\work · 默认工作区", icon: "folder", chk: true },
    { t: "practice", d: "E:\\cc-free\\work\\practice", icon: "folder", on: () => CF.toast("原型：目录切换未实现") },
    "sep",
    { t: "选择其他文件夹…", d: "真实版本由你在这里手动选择；模型无法更改工作目录", disabled: true },
  ], { place: "top", align: "left" }));
  $("btnSettings").addEventListener("click", (e) => openPop(e.currentTarget, [
    { hd: "主题" },
    { t: "跟随系统", chk: S.theme === "system", on: () => applyTheme("system") },
    { t: "浅色", chk: S.theme === "light", on: () => applyTheme("light") },
    { t: "深色", chk: S.theme === "dark", on: () => applyTheme("dark") },
    "sep",
    { hd: "只读信息（示例）" },
    { t: "引擎", d: "Claude Code 2.1.328（锁定版本）", disabled: true },
    { t: "网关", d: "127.0.0.1:4010 → 你的上游模型", disabled: true },
    { t: "历史目录", d: "%USERPROFILE%\\.cc-free（本地明文）", disabled: true },
    { t: "历史保留天数", d: "默认；真实版本可在此设置并一键清除", disabled: true },
  ], { place: "top", align: "left" }));

  document.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (e.key === "Escape") { if (popEl) closePop(); else if (S.running) player.stop(); }
    else if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); openSidebar(); $("q").focus(); }
    else if (mod && e.key.toLowerCase() === "b") { e.preventDefault(); toggleSidebar(); }
  });
  window.addEventListener("resize", closePop);

  /* ---------- boot ---------- */
  applyTheme(CF.store.get("theme", "system"));
  if (narrow.matches || CF.store.get("sb", "1") === "0") $("app").classList.add("sb-closed");
  const hp = new URLSearchParams(location.hash.slice(1));
  if (hp.get("theme")) applyTheme(hp.get("theme"));
  if (hp.get("sb") === "0") $("app").classList.add("sb-closed");
  if (hp.get("sb") === "1") $("app").classList.remove("sb-closed");
  if (hp.get("mode") && MODES.some((m) => m.id === hp.get("mode"))) S.mode = hp.get("mode");
  if (hp.get("q")) { S.q = hp.get("q"); $("q").value = S.q; }
  if (hp.get("profile") === "uncensored") S.profile = "uncensored";
  if (hp.get("s") && byId(hp.get("s"))) openSession(hp.get("s"), { play: hp.get("play") === "1" });
  else goHome();
  if (hp.get("panel") === "1") setPanel(true);
  const popTargets = { model: btnModel, mode: btnMode, plus: btnPlus, settings: $("btnSettings"), proj: $("btnProj") };
  if (hp.get("pop") && popTargets[hp.get("pop")]) setTimeout(() => popTargets[hp.get("pop")].click(), 80);
  if (hp.get("send")) { input.value = hp.get("send"); autosize(); renderComposer(); setTimeout(send, 120); }
  renderAll();
  window.CF.app = { S, openSession, goHome, send, player, thread };
})();
