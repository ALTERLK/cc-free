/* Conversation rendering for the live backend: user bubbles, streamed assistant text, grouped tool rows with expandable
 * detail, permission / question / plan cards. A Thread consumes the display events of PROTOCOL.md section 14
 * (state, user, text_start/text_delta/text, thinking, tool, tool_result, ask, ask_done, ask_cancel, notice, done, ...).
 * One Thread per session; it owns its own DOM subtree (`root`) and shares the page's scroller. Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h, esc = CF.esc, trunc = CF.trunc;
  const KIND = { Bash: "bash", PowerShell: "bash", Read: "read", Edit: "edit", MultiEdit: "edit", NotebookEdit: "edit", Write: "write",
    Glob: "search", Grep: "search", WebFetch: "web", WebSearch: "web",
    TodoWrite: "task", TaskCreate: "task", TaskUpdate: "task", TaskList: "task", TaskGet: "task" };
  const SUBAGENT = { Task: 1, Agent: 1 };
  const SHELL = { Bash: 1, PowerShell: 1 };
  /* risk levels of policy.py (shown on permission cards) */
  const LEVEL = { safe: "常规操作", uncertain: "拿不准", danger: "危险", secret: "涉及密钥文件" };
  /* the model's own "(Recommended)" marker on an AskUserQuestion option */
  const REC_RE = /\s*[（(]\s*(?:recommended|推荐)\s*[)）]\s*$/i;
  /* why the engine asked (decision_reason of Claude Code 2.1.328, the common ones); anything else is shown as it is */
  const ENGINE_REASON = {
    "This command requires approval": "引擎：这条命令要先确认",
    "Command is not read-only, requires further permission checks": "引擎：不是只读命令，要先确认",
    "This command uses shell operators that require approval for safety": "引擎：命令里用了需要确认的 shell 运算符",
    "The parts of this pipe can't be checked one by one, so the command needs approval": "引擎：管道的几段没法逐一检查，所以要确认",
    "Multiple directory changes in one command require approval for clarity": "引擎：一条命令里多次切换目录，要先确认",
    "Path is outside allowed working directories": "引擎：路径在允许的工作目录之外",
    "Read outside the working directories": "引擎：要读工作目录之外的文件",
    "Shell expansion syntax in paths requires manual approval": "引擎：路径里有 shell 展开写法，要先确认",
    "Process substitution requires manual approval": "引擎：用了进程替换，要先确认",
    "Paths containing quote characters cannot be statically validated and require manual approval": "引擎：路径里有引号，没法静态检查，要先确认",
    "Command contains subexpressions, script blocks, or member invocations that require approval": "引擎：命令里有子表达式、脚本块或成员调用，要先确认",
    "Compound commands with cd and git require permission checks for enhanced security": "引擎：cd 和 git 写在一条复合命令里，要先确认",
    "Compound commands with cd/Set-Location and git require approval to prevent bare repository attacks": "引擎：cd 和 git 写在一条复合命令里，要先确认",
    "Path contains '..' traversal after a directory segment, which may follow a symlink outside the working directory": "引擎：路径里有 ..，可能经过链接跑到工作目录之外",
    "Glob patterns are not allowed in write operations. Please specify an exact file path.": "引擎：写文件不能用通配符，要给出确切路径",
  };

  /* G10: "@path" / "@\"a path\"" in what you typed shows as a small file chip (the engine read that file itself) */
  const AT_RE = /(^|\s)@("[^"\n]+"|[^\s"]+)/g;
  function atChips(text) {
    const t = String(text || "");
    const out = [];
    let last = 0, m;
    AT_RE.lastIndex = 0;
    while ((m = AT_RE.exec(t))) {
      const at = m.index + m[1].length;
      const path = m[2].replace(/^"|"$/g, "");
      if (!/[./\\]/.test(path)) continue;                                // "@someone" in a sentence is not a file
      if (at > last) out.push(t.slice(last, at));
      out.push(h("span", { class: "atfile", title: "引擎把这个" + (path.endsWith("/") ? "目录的文件列表" : "文件的内容") + "一起读给了模型：" + path },
        CF.iconEl(path.endsWith("/") ? "folder" : "file"), path));
      last = at + 1 + m[2].length;
    }
    if (last < t.length) out.push(t.slice(last));
    return out.length ? out : [t];
  }

  /* ---------- small renderers (return Elements) ---------- */
  const moreBtn = (label, fn) => h("button", { class: "more", type: "button", text: label, on: { click: fn } });
  const termEl = (html, cls) => h("div", { class: "term" + (cls ? " " + cls : ""), html });

  function codeEl(content, lang, start, limit) {
    if (content === "" || content == null) return termEl('<span class="dim">（空文件）</span>');
    const lines = String(content).replace(/\n$/, "").split("\n");
    const wrap = h("div");
    const draw = (max) => {
      const box = h("div", { class: "codev" });
      lines.slice(0, max).forEach((ln, i) =>
        box.append(h("div", { class: "r" }, h("span", { class: "no", text: String(start + i) }), h("span", { class: "tx", html: CF.hl.highlight(ln, lang) || " " }))));
      wrap.replaceChildren(box);
      if (lines.length > max) wrap.append(moreBtn("显示全部 " + lines.length + " 行", () => draw(Infinity)));
    };
    draw(limit || 80);
    return wrap;
  }

  function diffEl(hunks, lang, limit) {
    const rows = [];
    (hunks || []).forEach((hk, i) => {
      if (i > 0) rows.push({ sep: true });
      let o = hk.os, n = hk.ns;
      (hk.lines || []).forEach(([op, t]) => {
        rows.push({ op, t, no: op === "-" ? o : n });
        if (op === "-") o++; else if (op === "+") n++; else { o++; n++; }
      });
    });
    const wrap = h("div");
    const draw = (max) => {
      const box = h("div", { class: "diff" });
      rows.slice(0, max).forEach((r) => {
        if (r.sep) { box.append(h("div", { class: "dsep", text: "⋯" })); return; }
        box.append(h("div", { class: "dl " + (r.op === "+" ? "add" : r.op === "-" ? "del" : "ctx") },
          h("span", { class: "dno", text: String(r.no) }),
          h("span", { class: "dsg", text: r.op === "+" ? "+" : r.op === "-" ? "−" : "" }),
          h("span", { class: "dtx", html: CF.hl.highlight(r.t, lang) || " " })));
      });
      wrap.replaceChildren(box);
      if (rows.length > max) wrap.append(moreBtn("显示全部 " + rows.length + " 行", () => draw(Infinity)));
    };
    draw(limit || 120);
    return wrap;
  }

  function todoEl(todos) {
    const list = Array.isArray(todos) ? todos : [];
    if (!list.length) return termEl('<span class="dim">（空清单）</span>');
    return h("div", { class: "todo" }, list.map((t) => {
      const st = (t && t.status) || "pending";
      const text = t ? (st === "in_progress" && t.activeForm ? t.activeForm : t.content) : "";
      return h("div", { class: "todo-i " + st }, h("span", { class: "todo-mk", text: st === "completed" ? "✓" : st === "in_progress" ? "▸" : "○" }), h("span", { text: String(text || "") }));
    }));
  }

  function fileLabel(rel) {
    const i = rel.lastIndexOf("/");
    const dir = i >= 0 ? rel.slice(0, i + 1) : "", fn = i >= 0 ? rel.slice(i + 1) : rel;
    return '<span class="fn">' + esc(fn) + "</span>" + (dir ? ' <span class="dir">' + esc(dir) + "</span>" : "");
  }

  function describe(name, input, cwd) {
    input = input || {};
    const rel = (p) => CF.rel(p || "", cwd);
    switch (name) {
      case "Bash":
      case "PowerShell": {
        const cmd = trunc(CF.bashDisplay(input.command, cwd).replace(/\s+/g, " "), 100);
        return { icon: "terminal", verb: "运行", main: input.description ? esc(trunc(input.description, 80)) + ' <span class="sub">' + esc(cmd) + "</span>" : "<code>" + esc(cmd) + "</code>" };
      }
      case "Read": return { icon: "file", verb: "读取", main: fileLabel(rel(input.file_path)) };
      case "Edit":
      case "MultiEdit": return { icon: "pencil", verb: "编辑", main: fileLabel(rel(input.file_path)) };
      case "NotebookEdit": return { icon: "pencil", verb: "编辑", main: fileLabel(rel(input.notebook_path)) };
      case "Write": return { icon: "fileplus", verb: "写入", main: fileLabel(rel(input.file_path)) };
      case "Glob":
      case "Grep": return { icon: "search", verb: "搜索", main: "<code>" + esc(trunc(input.pattern || "", 90)) + "</code>" };
      case "WebFetch": return { icon: "globe", verb: "抓取", main: "<code>" + esc(trunc(input.url || "", 90)) + "</code>" };
      case "WebSearch": return { icon: "globe", verb: "搜索网页", main: "<code>" + esc(trunc(input.query || "", 90)) + "</code>" };
      case "TodoWrite": {
        const l = Array.isArray(input.todos) ? input.todos : [];
        return { icon: "list", verb: "任务清单", main: esc(l.filter((t) => t && t.status === "completed").length + " / " + l.length + " 项完成") };
      }
      case "TaskCreate": return { icon: "list", verb: "新建任务", main: esc(trunc(input.subject || input.description || "", 90)) };
      case "TaskUpdate": {
        const st = { pending: "待办", in_progress: "进行中", completed: "完成", deleted: "删除" }[input.status] || "";
        return { icon: "list", verb: "更新任务", main: esc("#" + (input.taskId != null ? input.taskId : "?") + (st ? " → " + st : "") + (input.subject ? " · " + trunc(String(input.subject), 60) : "")) };
      }
      case "TaskList": return { icon: "list", verb: "查看任务清单", main: "" };
      case "TaskGet": return { icon: "list", verb: "查看任务", main: esc("#" + (input.taskId != null ? input.taskId : "?")) };
      case "Task":
      case "Agent": return { icon: "wrench", verb: "子任务", main: esc(trunc(input.description || input.subagent_type || "", 90)) };
      case "AskUserQuestion": {
        const q = (Array.isArray(input.questions) && input.questions[0]) || {};
        return { icon: "help", verb: "提问", main: esc(trunc(q.question || "", 90)) };
      }
      case "ExitPlanMode": return { icon: "list", verb: "计划", main: "提交执行计划" };
      default: {
        const mt = CF.mcpTool(name);                     // G8: a connector's tool: "GitHub · 搜索 issue  repo / query"
        if (mt && mt.computer) {                         // G9: "电脑 · 点击 (640, 360)"
          const det = CF.computerDetail(mt.tool, input);
          return { icon: "monitor", verb: "电脑", main: esc(mt.label) + (det ? ' <span class="sub">' + esc(det) + "</span>" : "") };
        }
        if (mt) {
          const keys = ["owner", "repo", "query", "q", "issue_number", "pullNumber", "pull_number", "path", "title"];
          const bits = keys.filter((k) => input[k] != null && input[k] !== "").map((k) => String(input[k]));
          return { icon: "plug", verb: mt.server, main: esc(mt.label) + (bits.length ? ' <span class="sub">' + esc(trunc(bits.join(" · "), 80)) + "</span>" : "") };
        }
        return { icon: "wrench", verb: name, main: "<code>" + esc(trunc(JSON.stringify(input), 90)) + "</code>" };
      }
    }
  }

  function inputHunks(name, input) {
    if (name === "Edit") {
      const o = String(input.old_string || "").split("\n"), n = String(input.new_string || "").split("\n");
      return [{ os: 1, ns: 1, lines: o.map((t) => ["-", t]).concat(n.map((t) => ["+", t])) }];
    }
    const c = String(input.content || "").replace(/\n$/, "").split("\n");
    return [{ os: 0, ns: 1, lines: c.map((t) => ["+", t]) }];
  }

  function askPreview(ev, cwd) {
    const i = ev.input || {};
    if (ev.tool === "Write") return codeEl(i.content || "", CF.hl.languageOf(i.file_path), 1, 14);
    if (ev.tool === "Edit") return diffEl(inputHunks("Edit", i), CF.hl.languageOf(i.file_path), 30);
    if (SHELL[ev.tool]) return termEl('<span class="p">' + (ev.tool === "PowerShell" ? "PS&gt; " : "$ ") + "</span>" + esc(CF.bashDisplay(i.command, cwd)));
    return termEl(esc(JSON.stringify(i, null, 2)));
  }

  function copyCode(btn) {
    const text = btn.closest(".code").querySelector("pre").textContent;
    CF.copyText(text).then((ok) => {
      if (!ok) { CF.toast("复制失败"); return; }
      btn.textContent = "已复制";
      setTimeout(() => (btn.textContent = "复制"), 1300);
    });
  }

  /* a small "copy" icon button: shows a check for a moment once the text is on the clipboard */
  function copyBtn(getText, title) {
    const b = h("button", { class: "act-btn", type: "button", title: title || "复制", "aria-label": title || "复制" }, CF.iconEl("copy"));
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      CF.copyText(getText()).then((ok) => {
        if (!ok) { CF.toast("复制失败"); return; }
        b.classList.add("done");
        b.replaceChildren(CF.iconEl("check"));
        setTimeout(() => { b.classList.remove("done"); b.replaceChildren(CF.iconEl("copy")); }, 1300);
      });
    });
    return b;
  }

  /* a small icon button under a message / an answer (G6: 编辑, 重试, 回到这里, 从这里分叉) */
  function actBtn(icon, title, on) {
    const b = h("button", { class: "act-btn br", type: "button", title, "aria-label": title }, CF.iconEl(icon));
    b.addEventListener("click", (e) => { e.stopPropagation(); on(b); });
    return b;
  }

  /* a button for a card: label, an optional "推荐" tag, an optional key hint */
  function cardBtn(label, key, cls) {
    return h("button", { class: "btn" + (cls ? " " + cls : ""), type: "button" }, h("span", { class: "bl", text: label }), key ? h("kbd", { text: key }) : null);
  }
  function markRecommended(b) {
    b.classList.add("primary");
    b.classList.remove("danger-text");
    b.insertBefore(h("span", { class: "rec", text: "推荐" }), b.querySelector("kbd"));
    return b;
  }

  /* ---------- Thread ---------- */
  class Thread {
    constructor(root, scroller) {
      this.root = root;
      this.scroller = scroller;
      this.cwd = "";
      this.visible = true;            // only the shown thread may touch the shared scroller
      this.rows = new Map();          // tool id -> row (top level and sub-agent rows)
      this.groups = [];
      this.group = null;              // the tool group new tool rows join
      this.blocks = new Map();        // text block id -> {id, text, el, timer}
      this.cur = null;                // the text block that is still streaming
      this.asks = new Map();          // rid -> {ev, card} (unanswered)
      this.queued = [];               // user bubbles waiting for their turn: {el, cap, uuid, text}
      this.changes = new Map();       // relative path -> {path, parts, add, dele}
      this.turnBlocks = [];           // the answer's text blocks since the last message (copied together at the end of the turn)
      this.actionBtns = [];           // "重新连接" buttons on error notes (gone once the engine runs again)
      this.onChanges = null;
      this.onFollow = null;
      this.onQueue = null;            // (action, uuid) -> Promise: 撤回 / 立即发送 a queued message
      this.onUndo = null;             // (tool_id, backup event) -> Promise<result | null>
      this.onRestore = null;          // (text): put a message that never reached the model back into the input box
      this.onBranch = null;           // (op, data) -> Promise<bool>: G6 edit / retry / rewind / switch / fork (app.js asks first)
      this.turnUser = null;           // your message the current turn answers: {uuid, text, ev}
      this.autoTurn = false;          // the current turn is one the engine began by itself (no message of yours to retry)
      this.belowEl = null;            // the "后面还有 N 轮" note after 回到这里
      this.busy = false;
      this.dots = null;
      this.follow = true;
      this.sawStop = false;
      this._onScroll = () => {
        if (!this.visible) return;
        const f = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 90;
        if (f !== this.follow) { this.follow = f; if (this.onFollow) this.onFollow(f); }
      };
      scroller.addEventListener("scroll", this._onScroll, { passive: true });
      root.addEventListener("click", (e) => {
        const b = e.target.closest("[data-copy]");
        if (b) copyCode(b);
      });
    }

    dispose() { this.scroller.removeEventListener("scroll", this._onScroll); }
    /* Everything off the screen: the conversation is drawn again from its new start (G6: another version / 回到这里). */
    reset() {
      Array.from(this.blocks.values()).forEach((b) => { if (b.timer) clearTimeout(b.timer); });
      this.root.replaceChildren();
      this.rows.clear();
      this.groups = [];
      this.group = null;
      this.blocks.clear();
      this.cur = null;
      this.asks.clear();
      this.queued = [];
      this.changes.clear();
      this.turnBlocks = [];
      this.actionBtns = [];
      this.dots = null;
      this.sawStop = false;
      this.turnUser = null;
      this.autoTurn = false;
      this.belowEl = null;
      this.follow = true;
      this._changed();
    }
    isEmpty() { return this.root.childElementCount === 0; }
    _scroll(force) { if (this.visible && (force || this.follow)) this.scroller.scrollTop = this.scroller.scrollHeight; }
    scrollBottom() { this.follow = true; if (this.onFollow) this.onFollow(true); this._scroll(true); }
    _changed() { if (this.onChanges) this.onChanges(this.changes); }
    /* New content goes above the messages that are still waiting for their turn (they stay at the bottom until it starts). */
    _add(el, atEnd) {
      if (this.dots) this.dots.remove();
      const ref = !atEnd && this.queued.length ? this.queued[0].el : null;
      if (ref && ref.parentNode === this.root) this.root.insertBefore(el, ref); else this.root.append(el);
      this._sync();
      this._scroll();
      return el;
    }

    /* The three dots: the model is working and nothing else on screen shows it (no streaming text, no running tool,
     * no card waiting for the person). They always stay the last element. */
    _running() {
      for (const r of this.rows.values()) if (!r.sub && r.status === "run") return true;
      return false;
    }
    _sync() {
      const want = this.busy && !this.cur && !this.asks.size && !this._running();
      if (want && !this.dots) { this.dots = h("div", { class: "think", "aria-label": "正在思考" }, h("i"), h("i"), h("i")); this.root.append(this.dots); this._scroll(); }
      else if (!want && this.dots) { this.dots.remove(); this.dots = null; }
      else if (want && this.dots && this.root.lastChild !== this.dots) this.root.append(this.dots);
    }
    setBusy(on) { this.busy = !!on; this._sync(); }

    /* ----- person's messages, streamed and final text, thinking, notes ----- */
    /* ev: the whole user event - its 'versions' (other wordings: ‹ 2/3 ›) and 'answers' (other answers, shown under the answer) */
    user(text, queued, uuid, t, ev) {
      const info = { uuid: uuid || "", text: String(text || ""), ev: ev || {} };
      if (!queued) { this._close(); this.group = null; this.turnBlocks = []; this.turnUser = info; this.autoTurn = false; }   // a queued message does not interrupt what is on screen
      if (this.belowEl) { this.belowEl.remove(); this.belowEl = null; }        // it goes on from here: the hidden turns are another version now
      const ts = t ? h("span", { class: "ts", text: CF.when(t), title: CF.fullTime(t) }) : null;
      const acts = h("div", { class: "msg-acts" }, copyBtn(() => text, "复制这条消息"), ts);
      const bubble = h("div", { class: "bubble" + (info.ev.command ? " cmd" : "") }, atChips(text));     // G10: a slash command, @files
      if (!String(text || "").trim()) bubble.hidden = true;           // G7: a message that is only pictures
      const pics = Array.isArray(info.ev.images) && info.ev.images.length ? h("div", { class: "uimgs" }, info.ev.images.map((src) =>
        src ? h("img", { class: "uimg", src, alt: "图片" }) : h("div", { class: "uimg none", title: "图片（记录里只存了原图，这里不显示）" }, CF.iconEl("eye")))) : null;
      let more = null;
      const lines = String(text || "").split("\n").length;
      if (String(text || "").length > 1500 || lines > 24) {             // a long paste / a file: folded, opens on request
        bubble.classList.add("long");
        const label = "展开全部（" + lines + " 行）";
        more = h("button", { class: "more-msg", type: "button", text: label, "aria-expanded": "false" });
        more.addEventListener("click", () => {
          const open = bubble.classList.toggle("open");
          more.textContent = open ? "收起" : label;
          more.setAttribute("aria-expanded", String(open));
        });
      }
      const box = h("div", { class: "ubox" }, pics, bubble, more, acts);
      const el = h("div", { class: "msg-user" + (queued ? " queued" : "") }, box);
      if (uuid) el.dataset.uuid = uuid;
      const addActs = () => {                       // (a queued message gets them once it starts)
        if (!uuid || !this.onBranch || info.ev.command) return;       // a command is not edited or rewound to
        const v = info.ev.versions;
        acts.insertBefore(actBtn("pencil", "编辑这条消息，重新问", () => this._edit(el, box, info)), ts);
        acts.insertBefore(actBtn("undo", "回到这里：对话（可选连同文件）回到这条消息之前", () => this.onBranch("rewind", { uuid, text: info.text })), ts);
        if (v && v.n > 1) acts.insertBefore(this._vnav(v, "版本"), ts);
      };
      this._add(el, true);
      if (!queued) addActs();
      if (queued) {
        const q = { el, uuid: uuid || "", text, cap: null, info, addActs };
        q.cap = this._qcap(q);
        box.insertBefore(q.cap, acts);
        this.queued.push(q);
      }
    }

    /* ‹ i/n ›: another version of your message (kind 版本) or another answer to it (kind 回答). Switching continues that
     * version's branch where it ends (leaves[k] = the end of version k+1). */
    _vnav(v, kind) {
      const go = (k) => this.onBranch("switch", { leaf: v.leaves[k - 1], kind });
      const prev = h("button", { class: "vb", type: "button", title: "上一个" + kind, "aria-label": "上一个" + kind, disabled: v.i <= 1 }, CF.iconEl("chevl"));
      const next = h("button", { class: "vb", type: "button", title: "下一个" + kind, "aria-label": "下一个" + kind, disabled: v.i >= v.n }, CF.iconEl("chev"));
      prev.addEventListener("click", (e) => { e.stopPropagation(); if (v.i > 1) go(v.i - 1); });
      next.addEventListener("click", (e) => { e.stopPropagation(); if (v.i < v.n) go(v.i + 1); });
      return h("span", { class: "vnav br", title: "第 " + v.i + " 个" + kind + "，共 " + v.n + " 个" }, prev, h("span", { class: "vn", text: v.i + " / " + v.n }), next);
    }

    /* 编辑: the bubble becomes a text box in place. Enter 发送 (Shift+Enter: new line), Esc 取消. */
    _edit(el, box, info) {
      if (el.classList.contains("editing")) { const ta0 = el.querySelector("textarea"); if (ta0) ta0.focus(); return; }
      const ta = h("textarea", { class: "edit-ta", "aria-label": "编辑这条消息", spellcheck: "false" });
      ta.value = info.text;
      const cancel = h("button", { class: "btn", type: "button", text: "取消" });
      const send = h("button", { class: "btn primary", type: "button", text: "发送" });
      const ed = h("div", { class: "edit-box" }, ta,
        h("div", { class: "edit-foot" }, h("span", { class: "hint", text: "Enter 发送 · Shift+Enter 换行 · Esc 取消" }), cancel, send));
      const fit = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight + 2, 360) + "px"; };
      const close = () => { ed.remove(); box.hidden = false; el.classList.remove("editing"); };
      const sync = () => { send.disabled = !ta.value.trim(); };
      let going = false;
      const go = async () => {
        const v = ta.value.trim();
        if (!v || going) return;
        going = true;
        send.disabled = cancel.disabled = ta.disabled = true;
        let ok = false;
        try { ok = await this.onBranch("edit", { uuid: info.uuid, text: v, old: info.text }); }
        finally { going = false; if (ed.isConnected) { cancel.disabled = ta.disabled = false; sync(); } }
        if (ok && ed.isConnected) close();          // (a live conversation is drawn again from its new start anyway)
        else if (ed.isConnected) ta.focus();
      };
      ta.addEventListener("input", () => { fit(); sync(); });
      ta.addEventListener("keydown", (e) => {
        e.stopPropagation();                                            // the page's own keys (Esc = 停止, ...) stay out of it
        if (e.isComposing || e.keyCode === 229) return;                 // an IME is still composing: Enter picks the word
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); go(); }
        else if (e.key === "Escape") { e.preventDefault(); close(); }
      });
      cancel.addEventListener("click", close);
      send.addEventListener("click", go);
      box.hidden = true;
      el.classList.add("editing");
      el.append(ed);
      fit();
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }

    /* after 回到这里: the later turns are still in the transcript, one click away */
    belowNote(b) {
      if (this.belowEl) this.belowEl.remove();
      const btn = h("button", { class: "lnk", type: "button", text: "恢复" });
      const el = h("div", { class: "sysnote below br" }, h("span", { text: "回到了这里 · 后面的 " + b.turns + " 轮对话收起来了（还在记录里）" }), " ", btn);
      btn.addEventListener("click", () => { if (this.onBranch) this.onBranch("switch", { leaf: b.leaf, kind: "恢复" }); });
      this.belowEl = this._add(el, true);
      return el;
    }

    /* the engine began a turn by itself (a background task it started has ended): no message of yours to retry or fork */
    autoTurnStart() {
      this._close();
      this.group = null;
      this.turnBlocks = [];
      this.turnUser = null;
      this.autoTurn = true;
    }

    /* the line under a queued message: 撤回 (it never reaches the model; the text goes back into the box) / 立即发送 (stop the
     * current turn and handle it now) - both done by the engine itself (PROTOCOL 16) */
    _qcap(q) {
      const cap = h("div", { class: "qcap" }, h("span", { class: "qt", text: "排队中 · 这一轮结束后处理" }));
      if (!q.uuid || !this.onQueue) return cap;
      const act = (action, label, title) => {
        const b = h("button", { class: "qa", type: "button", text: label, title });
        b.addEventListener("click", async () => {
          const all = cap.querySelectorAll("button");
          all.forEach((x) => { x.disabled = true; });
          try {
            const r = await this.onQueue(action, q.uuid);
            if (action === "send_now" && r && r.ok) cap.firstChild.textContent = "正在停下当前这一轮，马上处理它…";
            else all.forEach((x) => { x.disabled = false; });
          } catch (e) {
            all.forEach((x) => { x.disabled = false; });
            CF.toast((e && e.message) || "操作失败");
          }
        });
        return b;
      };
      cap.append(act("cancel", "撤回", "不发了：放回输入框，模型不会看到它"), act("send_now", "立即发送", "停下当前这一轮，马上处理这条"));
      return cap;
    }

    /* the engine's own queue: a waiting message started (it is an ordinary message from now on) or was withdrawn */
    queueState(ev) {
      const i = this.queued.findIndex((q) => q.uuid && q.uuid === ev.uuid);
      if (i < 0) return;
      const q = this.queued[i];
      this.queued.splice(i, 1);
      if (ev.state === "started") {
        q.el.classList.remove("queued");
        q.cap.remove();
        this._close();                       // what follows belongs to this message's turn, below it
        this.group = null;
        this.turnBlocks = [];
        this.turnUser = q.info;
        this.autoTurn = false;
        if (q.addActs) q.addActs();
      } else if (ev.state === "cancelled") {
        if (ev.lost) {                       // the engine went away before it got there: keep it visible, offer it back
          q.el.classList.add("lost");
          q.cap.replaceChildren(h("span", { class: "qt", text: "没有送达：引擎退出了" }),
            this.onRestore ? h("button", { class: "qa", type: "button", text: "放回输入框", on: { click: () => this.onRestore(q.text) } }) : null);
        } else q.el.remove();                // withdrawn: its text went back into the box
      }
      this._sync();
    }

    _close() {                          // something other than the streaming text follows: stop its cursor
      if (!this.cur) return;
      const b = this.cur;
      this.cur = null;
      if (b.timer) { clearTimeout(b.timer); b.timer = 0; this._paint(b); }
      b.el.classList.remove("streaming");
    }
    _paint(b) { b.el.innerHTML = CF.md.render(b.text); this._scroll(); }

    textStart(id) {
      let b = this.blocks.get(id);
      if (b) return b;
      this._close();
      this.group = null;
      b = { id, text: "", el: null, timer: 0 };
      b.el = h("div", { class: "blk prose streaming" });
      this.blocks.set(id, b);
      this.turnBlocks.push(b);
      this.cur = b;
      this._add(b.el);
      return b;
    }
    textDelta(id, text) {
      const b = this.blocks.get(id) || this.textStart(id);
      b.text += text;
      if (!b.timer) b.timer = setTimeout(() => { b.timer = 0; this._paint(b); }, 50);      // at most ~20 repaints a second
    }
    textFinal(id, text, aborted) {
      let b = this.blocks.get(id);
      if (!b && this.cur && this.cur.id.slice(0, this.cur.id.lastIndexOf(":")) === id.slice(0, id.lastIndexOf(":"))) b = this.cur;   // same message, other index
      if (!b) {
        this._close();
        this.group = null;
        b = { id, text: "", el: h("div", { class: "blk prose" }), timer: 0 };
        this.turnBlocks.push(b);
        this._add(b.el);
      }
      this.blocks.set(id, b);
      if (b.timer) { clearTimeout(b.timer); b.timer = 0; }
      b.text = text;
      b.el.classList.remove("streaming");
      b.el.innerHTML = CF.md.render(text);
      if (aborted) b.el.append(h("div", { class: "aborted", text: "（这段回复被中断，内容可能不完整）" }));
      if (this.cur === b) this.cur = null;
      this._sync();
      this._scroll();
    }

    think(ev) {
      this._close();
      this.group = null;
      const body = h("div", { class: "thought-body", text: ev.text, hidden: true });
      const head = h("button", { class: "thought-head", type: "button", "aria-expanded": "false" },
        CF.iconEl("chev", "chev"), h("span", { text: "思考过程" }), h("span", { class: "dim", text: trunc(String(ev.text || "").replace(/\s+/g, " "), 70) }));
      const wrap = h("div", { class: "thought" }, head, body);
      head.addEventListener("click", () => {
        body.hidden = !body.hidden;
        wrap.classList.toggle("open", !body.hidden);
        head.setAttribute("aria-expanded", String(!body.hidden));
      });
      this._add(wrap);
    }

    /* G7: this answer came from the vision model (the turn had new images; the gateway sent it there) */
    via(ev) {
      if (ev.parent) return;
      this._close();
      this._add(h("div", { class: "via-note" }, CF.iconEl("eye"), h("span", { text: "由 " + (ev.name || ev.profile) + " 看图" })));
    }

    /* G10: what a slash command printed (/context's table, /rename's note, a skill's answer) */
    commandOutput(text) {
      this._close();
      this.group = null;
      const body = h("div", { class: "prose" });
      body.innerHTML = CF.md.render(String(text || ""));
      const el = h("div", { class: "cmd-out" }, h("div", { class: "cmd-hd" }, CF.iconEl("terminal"), h("span", { text: "命令输出" })), body);
      this.turnBlocks.push({ text: String(text || ""), el });
      this._add(el);
    }

    /* G10+: the documents a turn made (Word, PDF, Excel, ...) - cards; a click previews it in the right panel */
    fileCards(files, sid) {
      if (!files.length) return;
      this._close();
      this.group = null;
      const row = h("div", { class: "fcards" }, files.map((f) => {
        const ext = (String(f.name || "").match(/\.([A-Za-z0-9]{1,6})$/) || [])[1] || "";
        const card = h("button", { class: "fcard k-" + (f.kind || "file"), type: "button", title: f.path },
          h("span", { class: "fc-ic", text: (ext || "?").toUpperCase().slice(0, 4) }),
          h("span", { class: "fc-tx" }, h("span", { class: "fc-n", text: f.name || f.path }),
            h("span", { class: "fc-d", text: (f.label || "文件") + (f.size != null ? " · " + CF.fmtBytes(f.size) : "") })));
        card.addEventListener("click", () => { if (CF.openPreview) CF.openPreview(sid, f.path, f.name); });
        return card;
      }));
      this._add(row);
    }

    /* G10: compaction - running (a line that goes away), done / failed, the boundary (a divider that stays) */
    compact(ev) {
      this._close();
      this.group = null;
      if (ev.state === "running") {
        if (!this.compactEl) this.compactEl = this._add(h("div", { class: "sysnote compacting" }, h("span", { class: "spin" }), h("span", { text: "正在压缩上下文：让模型把更早的对话写成摘要…" })));
        return;
      }
      if (this.compactEl) { this.compactEl.remove(); this.compactEl = null; }
      if (ev.state === "failed") { this.note("压缩没有成功" + (ev.error ? "：" + ev.error : "") + "，对话照原样继续", "warn"); return; }
      if (ev.state !== "boundary") return;
      const k = (n) => (n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1) + "k" : String(n));
      const nums = ev.pre && ev.post ? "（" + k(ev.pre) + " → " + k(ev.post) + " tokens）" : "";
      const why = ev.trigger === "auto" ? "上下文快满了，已自动压缩" : "上下文已压缩";
      this._add(h("div", { class: "compact-line", role: "separator" }, h("span", { text: why + nums + " · 更早的内容由摘要代替" })));
    }

    /* action = {label, on}: a button after the text (e.g. 重新连接); removed by clearActions() once it no longer applies */
    note(text, level, action) {
      this._close();
      if (/^已停止/.test(text)) this.sawStop = true;
      const cls = level === "warn" ? " warn" : level === "err" || level === "error" ? " err" : "";
      const el = h("div", { class: "sysnote" + cls }, h("span", { text }));
      if (action) {
        const b = h("button", { class: "lnk", type: "button", text: action.label });
        b.addEventListener("click", () => action.on(b));
        el.append(" ", b);
        this.actionBtns.push(b);
      }
      this._add(el);
      return el;
    }
    clearActions() { this.actionBtns.forEach((b) => b.remove()); this.actionBtns = []; }

    done(ev) {
      this._close();
      this.group = null;
      this.finishRunning();
      const q = this.queued.find((x) => !x.uuid);           // (an older backend without message ids: the oldest one starts now)
      if (q) { this.queued.splice(this.queued.indexOf(q), 1); q.el.classList.remove("queued"); q.cap.remove(); }
      const bits = [];
      if (ev.ms != null) bits.push((ev.ms / 1000).toFixed(1) + " 秒");
      if (ev.tools) bits.push(ev.tools + " 次工具调用");
      const u = ev.usage || {};
      if (u.input || u.output) bits.push(CF.fmtNum(u.input) + " 输入 / " + CF.fmtNum(u.output) + " 输出 tokens");
      const texts = this.turnBlocks.map((b) => b.text).filter((s) => s && s.trim());
      const tu = this.autoTurn ? null : this.turnUser;
      const br = [];
      if (tu && tu.uuid && this.onBranch && !tu.ev.command) {   // G6: 重试 / 从这里分叉 / ‹ 2/3 › of the answers to the same message
        br.push(actBtn("replay", "重试：让它重新回答这条消息", () => this.onBranch("retry", { uuid: tu.uuid, text: tu.text })));
        br.push(actBtn("fork", "从这里分叉：新开一个对话，从这一轮之后接着聊（原对话不变）", () => this.onBranch("fork", { uuid: tu.uuid, text: tu.text })));
        const a = tu.ev.answers;
        if (a && a.n > 1) br.push(this._vnav(a, "回答"));
      }
      if (bits.length || texts.length || br.length) {
        const meta = h("div", { class: "meta" }, texts.length ? copyBtn(() => texts.join("\n\n"), "复制这一轮的回答（Markdown 原文）") : null,
          br, bits.length ? h("span", { text: bits.join(" · ") }) : null,
          ev.t ? h("span", { class: "ts", text: CF.when(ev.t), title: CF.fullTime(ev.t) }) : null);
        this._add(meta);
      }
      this.turnBlocks = [];
      this.turnUser = null;
      this.autoTurn = false;
      if (ev.ok === false && !this.sawStop) this.note("这一轮没有正常结束" + (ev.error ? "：" + ev.error : ev.reason ? "（" + ev.reason + "）" : ""), "err");
      this.sawStop = false;
    }

    /* anything still marked running / waiting when the turn is over was cut off */
    finishRunning() {
      this.rows.forEach((r) => { if (r.status === "run" || r.status === "wait") { r.status = "stop"; this._stat(r); } });
      this.groups.forEach((g) => this._refresh(g));
      Array.from(this.asks.keys()).forEach((rid) => this.askCancel(rid, "已取消 · 这一轮已经结束"));
      this._sync();
    }

    /* ----- tool rows ----- */
    _newGroup() {
      const g = { items: [], userToggled: false, collapsedOnce: false };
      g.head = h("button", { class: "tg-head", type: "button" });
      g.body = h("div", { class: "tg-body" });
      g.el = h("div", { class: "tg compact open" }, g.head, g.body);
      g.head.addEventListener("click", () => { g.userToggled = true; g.el.classList.toggle("open"); });
      this.groups.push(g);
      this._add(g.el);
      return g;
    }

    _summary(items) {
      const c = { bash: 0, read: 0, edit: 0, write: 0, search: 0, web: 0, task: 0, other: 0 };
      items.forEach((r) => c[KIND[r.ev.name] || "other"]++);
      const p = [];
      if (c.bash) p.push("运行了 " + c.bash + " 条命令");
      if (c.read) p.push("读取了 " + c.read + " 个文件");
      if (c.edit) p.push("编辑了 " + c.edit + " 处");
      if (c.write) p.push("写入了 " + c.write + " 个文件");
      if (c.search) p.push("搜索了 " + c.search + " 次");
      if (c.web) p.push("访问网络 " + c.web + " 次");
      if (c.task) p.push("更新任务清单 " + c.task + " 次");
      if (c.other) p.push(c.other + " 次其他调用");
      return p.join(" · ");
    }

    _refresh(g) {
      if (!g) return;
      const n = g.items.length;
      g.el.classList.toggle("compact", n < 3);
      if (n < 3) g.el.classList.add("open");
      else if (!g.collapsedOnce) { g.collapsedOnce = true; if (!g.userToggled) g.el.classList.remove("open"); }
      const busy = g.items.some((r) => r.status === "run" || r.status === "wait");
      g.head.innerHTML = (busy ? '<span class="spin"></span>' : CF.icon("check", "tool-ic")) + '<span class="sum">' + (busy ? "进行中 · " : "") + esc(this._summary(g.items)) + "</span>" + CF.icon("chev", "chev");
    }

    _stat(row) {
      const s = row.status;
      row.stat.className = "tool-stat " + s;
      let html = "";
      if (s === "run") html = '<span class="spin"></span>';
      else if (s === "bg") html = '<span title="在后台运行：做完后引擎会通知模型">后台</span><span class="spin"></span>';
      else if (s === "wait") html = "等待确认";
      else if (s === "denied") html = "已拒绝";
      else if (s === "stop") html = "已中断";
      else if (s === "err") html = "失败";
      else {
        const o = row.res && row.res.out;
        if (o && (o.kind === "edit" || o.kind === "write")) html += '<span class="a">+' + (o.add || 0) + '</span><span class="d">−' + (o.dele || 0) + "</span>";
        if (row.dur != null) html += "<span>" + (row.bgEnd ? "后台 " : "") + CF.fmtDur(row.dur) + "</span>";
        html += CF.icon("check");
      }
      row.stat.innerHTML = html;
    }

    tool(ev) {
      if (ev.parent && this.rows.has(ev.parent)) return this._subTool(ev);
      this._close();
      if (!this.group) this.group = this._newGroup();
      const d = describe(ev.name, ev.input, this.cwd);
      const row = { ev, res: null, status: "run", open: false, group: this.group, denied: false, t0: ev.t || 0, dur: null };
      row.stat = h("span", { class: "tool-stat" });
      row.head = h("button", { class: "tool-head", type: "button" },
        CF.iconEl(d.icon, "tool-ic"), h("span", { class: "tool-verb", text: d.verb }), h("span", { class: "tool-main", html: d.main }), row.stat, CF.iconEl("chev", "chev"));
      row.body = h("div", { class: "tool-body", hidden: true });
      row.el = h("div", { class: "tool", "data-id": ev.id }, row.head, row.body);
      row.head.addEventListener("click", () => {
        row.open = !row.open;
        row.el.classList.toggle("open", row.open);
        row.body.hidden = !row.open;
        if (row.open) this._fill(row);
      });
      this._stat(row);
      this.group.items.push(row);
      this.group.body.append(row.el);
      this.rows.set(ev.id, row);
      this._refresh(this.group);
      this._sync();
      this._scroll();
    }

    /* a tool call made by a sub-agent: a compact line inside its parent's (expandable) row */
    _subTool(ev) {
      const parent = this.rows.get(ev.parent);
      if (!parent.subs) { parent.subs = h("div", { class: "subs" }); if (parent.open) this._fill(parent); }
      const d = describe(ev.name, ev.input, this.cwd);
      const row = { ev, res: null, status: "run", sub: true, t0: ev.t || 0, dur: null, stat: h("span", { class: "tool-stat" }) };
      row.el = h("div", { class: "subline" }, CF.iconEl(d.icon, "tool-ic"), h("span", { class: "tool-verb", text: d.verb }), h("span", { class: "tool-main", html: d.main }), row.stat);
      parent.subs.append(row.el);
      this.rows.set(ev.id, row);
      this._stat(row);
    }

    _fill(row) {
      const ev = row.ev, res = row.res, cwd = this.cwd, i = ev.input || {};
      const out = res && res.out || {};
      const lang = CF.hl.languageOf(i.file_path || "");
      const parts = [];
      if (row.auto) parts.push(h("div", { class: "tool-why" + (row.auto.decision === "deny" ? " no" : "") },
        CF.iconEl("bolt"), h("span", { text: (row.auto.decision === "deny" ? "cc-free 自动拒绝" : "cc-free 自动允许") + "（" + CF.modeLabel(row.auto.mode) + "模式）" + (row.auto.reason ? "：" + row.auto.reason : "") })));
      if (row.subs) parts.push(row.subs);
      let el = null;
      if (SHELL[ev.name]) {
        const cmd = CF.bashDisplay(i.command, cwd);
        let html = '<span class="p">' + (ev.name === "PowerShell" ? "PS&gt; " : "$ ") + "</span>" + esc(cmd);
        let txt = (ev.name === "PowerShell" ? "PS> " : "$ ") + cmd;           // what the copy button copies: the command and its output
        if (res) {
          if (out.kind === "bash") {
            const so = CF.stripCwd(out.stdout || "", cwd).replace(/\n+$/, ""), se = CF.stripCwd(out.stderr || "", cwd).replace(/\n+$/, "");
            if (so) { html += "\n" + esc(so); txt += "\n" + so; }
            if (se) { html += '\n<span class="e">' + esc(se) + "</span>"; txt += "\n" + se; }
            if (!so && !se) html += '\n<span class="dim">（无输出）</span>';
            if (out.interrupted) html += '\n<span class="dim">（已中断）</span>';
          } else {
            const o2 = CF.stripCwd(out.text || "", cwd);
            html += "\n" + esc(o2);
            txt += "\n" + o2;
          }
        }
        el = h("div", { class: "term-wrap" }, termEl(html, res && !res.ok ? "err" : ""), copyBtn(() => txt, "复制命令和输出"));
      } else if (ev.name === "TodoWrite") {
        el = todoEl(i.todos);
      } else if (SUBAGENT[ev.name]) {
        el = row.bgSummary ? termEl(esc(CF.stripCwd(row.bgSummary, cwd)))           // a background agent's result, once it is done
          : res ? termEl(esc(CF.stripCwd(out.text || "", cwd)), res.ok ? "" : "err") : (row.subs ? null : termEl('<span class="dim">执行中…</span>'));
      } else if (res && out.kind === "read") {
        el = codeEl(out.content, lang, out.start || 1, 80);
      } else if (res && (out.kind === "edit" || out.kind === "write")) {
        el = diffEl(out.hunks, lang, 120);
      } else if (res) {
        el = termEl(esc(CF.stripCwd(out.text || "", cwd)), res.ok ? "" : "err");
      } else if (ev.name === "Edit" || ev.name === "Write") {
        el = diffEl(inputHunks(ev.name, i), lang, 60);
      } else {
        el = termEl('<span class="dim">执行中…</span>');
      }
      if (el) parts.push(el);
      row.body.replaceChildren(...parts);
    }

    result(ev) {
      const row = this.rows.get(ev.id);
      if (!row) return;
      row.res = ev;
      const o = ev.out || {};
      const denied = row.denied || (ev.perm && ev.perm.decision === "deny");
      row.status = denied ? "denied" : o.kind === "bash" && o.interrupted ? "stop" : !ev.ok ? "err" : (o.background || row.bg) && !row.bgEnd ? "bg" : "ok";
      row.dur = row.status === "bg" ? null : ev.t && row.t0 ? Math.max(0, ev.t - row.t0) : ev.dur_ms;   // t0 moves to the yes: waiting is not run time
      this._stat(row);
      if (row.sub) return;
      if (Array.isArray(o.images) && o.images.length && !row.shots) {      // G9: a screenshot stays visible in the conversation
        row.shots = h("div", { class: "tool-shots" }, o.images.slice(0, 4).map((src) => {
          const im = h("img", { class: "tool-shot", src, alt: "截图", loading: "lazy", title: "点击放大" });
          im.addEventListener("click", (e) => { e.stopPropagation(); CF.showImage ? CF.showImage(src) : window.open(src, "_blank"); });
          return im;
        }));
        row.el.insertBefore(row.shots, row.body);
      }
      if (row.open) this._fill(row);
      this._refresh(row.group);
      if (ev.ok && (o.kind === "edit" || o.kind === "write")) this._change(o);
      this._sync();
    }

    /* a call that goes on in the background (2.1.328 runs sub-agents that way): "started" is its result, its end comes later
     * as a task event (PROTOCOL.md 17) */
    task(ev) {
      const row = ev.tool_id ? this.rows.get(ev.tool_id) : null;
      if (!row || row.sub) return;
      if (ev.status === "running") {
        if (!ev.background || row.bg) return;
        row.bg = true;
        if (row.res && row.res.ok && row.status === "ok") { row.status = "bg"; row.dur = null; this._stat(row); }
        return;
      }
      if (!row.bg && row.status !== "bg") return;
      row.bgEnd = true;
      row.status = ev.status === "completed" ? "ok" : /^(killed|stopped|cancell?ed)$/.test(ev.status || "") ? "stop" : "err";
      row.dur = ev.t && row.t0 ? Math.max(0, ev.t - row.t0) : null;
      if (ev.summary) row.bgSummary = ev.summary;
      this._stat(row);
      if (row.open) this._fill(row);
    }

    /* "运行 npm test" - a tool call in words (for notes about it) */
    _plain(row) {
      const d = describe(row.ev.name, row.ev.input, this.cwd);
      const s = document.createElement("span");
      s.innerHTML = d.main;
      return d.verb + " " + s.textContent.replace(/\s+/g, " ").trim();
    }

    /* cc-free answered a permission question itself (自动 / 跳过权限确认, key files in every mode): a small tag on the row for
     * an allow (the reason on hover and in the details), a red line for a deny - nothing it did on its own is invisible. */
    auto(ev) {
      const row = this.rows.get(ev.tool_id);
      if (ev.decision === "allow") {
        if (!row || row.autoTag) return;
        row.auto = ev;
        row.autoTag = h("span", { class: "auto-tag", text: "自动", title: "cc-free 自动允许（" + CF.modeLabel(ev.mode) + "模式）" + (ev.reason ? "：" + ev.reason : "") });
        row.stat.before(row.autoTag);
        if (row.open) this._fill(row);
        return;
      }
      if (row) { row.denied = true; row.auto = ev; if (row.open) this._fill(row); }
      this.note("cc-free 已自动拒绝" + (row ? "：" + trunc(this._plain(row), 90) : ev.tool ? "：" + ev.tool : "") + (ev.reason ? " · " + ev.reason : ""), "err");
      this.group = null;                    // what the model does next starts below the note
    }

    /* a copy of what the command is about to delete / overwrite was taken first: it can be put back (撤销这一步) */
    backup(ev) {
      const row = this.rows.get(ev.tool_id);
      if (!row || row.undone) return;
      row.backup = ev;
      if (!row.extra) {
        row.extra = h("div", { class: "tool-extra" });
        if (row.sub) row.el.after(row.extra); else row.head.after(row.extra);
      }
      const what = ev.files ? "运行前已备份 " + ev.files + " 个文件（" + CF.fmtBytes(ev.bytes) + "）" : "运行前已记下它会新建的文件";
      const b = h("button", { class: "lnk", type: "button", text: "撤销这一步", title: "把这一步改动的文件恢复成它运行之前的样子" });
      b.addEventListener("click", async () => {
        if (!this.onUndo) return;
        b.disabled = true;
        let r = null;
        try { r = await this.onUndo(ev.tool_id, ev); } catch (e) { r = null; }
        if (r) this.undone(Object.assign({ tool_id: ev.tool_id }, r));
        else b.disabled = false;
      });
      row.extra.replaceChildren(CF.iconEl("undo"), h("span", { text: what }), b);
    }

    undone(ev) {
      const row = this.rows.get(ev.tool_id);
      if (!row || !row.extra || row.undone) return;
      row.undone = true;
      const bits = ["已撤销：恢复了 " + (ev.restored || 0) + " 个文件"];
      if (ev.removed) bits.push("删掉了它新建的 " + ev.removed + " 个");
      const probs = Array.isArray(ev.problems) ? ev.problems : [];
      row.extra.classList.add("done");
      row.extra.classList.toggle("warn", probs.length > 0);
      row.extra.replaceChildren(CF.iconEl(probs.length ? "warn" : "check"),
        h("span", { text: bits.join("，") + (probs.length ? "；有 " + probs.length + " 处没恢复：" + probs.slice(0, 3).join("；") : "") }));
    }

    _change(o) {
      const rel = CF.rel(o.path, this.cwd);
      /* the engine keeps its plan-mode plan as <config dir>\plans\<name>.md: that is not a change to the project */
      if (rel === CF.norm(o.path) && /\/plans\/[^/]+\.md$/i.test(rel)) return;
      const c = this.changes.get(rel) || { path: rel, parts: [], add: 0, dele: 0 };
      c.parts.push(o);
      c.add += o.add || 0;
      c.dele += o.dele || 0;
      this.changes.set(rel, c);
      this._changed();
    }

    /* ----- cards that need the person: permission, question, plan ----- */
    _askText(ev, forReceipt) {
      const name = ev.tool || ev.name;
      const mt = CF.mcpTool(name);                     // G8: "助手想要使用 GitHub · 新建 issue"
      const verb = name === "Write" ? "创建文件" : name === "Edit" ? "编辑文件" : SHELL[name] ? "运行命令" : name === "Read" ? "读取文件"
        : mt && mt.computer && mt.tool === "request_access" ? "操控这些应用"
        : mt ? "使用 " + mt.server + " · " + mt.label : "使用 " + (ev.name || name);
      const inp = ev.input || {};
      let target = "";
      if (mt && mt.computer) target = CF.computerDetail(mt.tool, inp);
      if (mt && !forReceipt && inp.owner && inp.repo) target = inp.owner + "/" + inp.repo;
      if (SHELL[name]) target = forReceipt ? trunc(CF.bashDisplay(inp.command, this.cwd).replace(/\s+/g, " "), 60) : "";
      else if (inp.file_path) target = CF.rel(inp.file_path, this.cwd);
      return { verb, target };
    }

    _why(ev) {
      const bits = [];
      let r = ev.reason;
      if (r && typeof r === "object") r = r.message || r.reason || JSON.stringify(r);
      if (r) bits.push(ENGINE_REASON[String(r).trim()] || String(r));
      if (ev.blocked_path) bits.push("路径：" + ev.blocked_path);
      if (ev.description && !/^(Edit|Write|Read|MultiEdit|NotebookEdit)$/.test(ev.tool || "")) bits.push("说明：" + trunc(ev.description, 200));   // for file tools it only repeats the name
      return bits.join(" · ");
    }

    ask(ev, api) {
      this._close();
      this.group = null;
      const row = this.rows.get(ev.tool_id);
      if (row) { row.status = "wait"; this._stat(row); if (row.group) this._refresh(row.group); }
      const holder = {};
      const decide = (body) => this._decide(holder.card, ev, api, body);
      let card = null;
      if (ev.tool === "AskUserQuestion") card = this._cardQuestion(ev, decide);
      else if (ev.tool === "ExitPlanMode") card = this._cardPlan(ev, decide);
      if (!card) card = this._cardPermission(ev, decide);
      holder.card = card;
      card.dataset.rid = ev.rid;
      this.asks.set(ev.rid, { ev, card });
      this._add(card);
      this.scrollBottom();
      /* nothing else has the keyboard: the recommended answer gets it (Enter picks it). Someone typing in the box keeps it. */
      const ae = document.activeElement;
      if (this.visible && card._focus && (!ae || ae === document.body)) card._focus.focus({ preventScroll: true });
    }

    /* keys 1-4 answer the newest card (app.js sends them when no text field is being typed in) */
    askKeys() {
      const last = Array.from(this.asks.values()).pop();
      return last && last.card._keys && !last.card.classList.contains("busy") ? Object.keys(last.card._keys) : [];
    }
    askKey(key) {
      const last = Array.from(this.asks.values()).pop();
      const fn = last && last.card._keys && last.card._keys[key];
      if (!fn || last.card.classList.contains("busy")) return false;
      fn();
      return true;
    }

    async _decide(card, ev, api, body) {
      if (!card || card.classList.contains("busy")) return;
      const lock = (on) => {
        card.classList.toggle("busy", on);
        card.querySelectorAll("button, input").forEach((x) => { x.disabled = on; });
      };
      this._cardErr(card, "");
      lock(true);
      try {
        await api.decide(body);                    // the card turns into a receipt when the backend's ask_done arrives
      } catch (e) {
        lock(false);
        if (e && e.code === "no_such_request") this.askCancel(ev.rid, "这条询问已经失效（可能已被回答，或被中断取消）");
        else this._cardErr(card, (e && e.message) || "发送失败，请再试一次");
      }
    }

    _cardErr(card, text) {
      let el = card.querySelector(".ask-err");
      if (!text) { if (el) el.remove(); return; }
      if (!el) { el = h("div", { class: "ask-err", role: "alert" }); card.append(el); }
      el.textContent = text;
    }

    /* Like Claude Code's prompt: 1 允许 · 2 总是允许 … (the engine's own suggestion, as cc-free vetted it) · 3 拒绝. The
     * recommended answer (from the risk check) is filled in and tagged 推荐; the reason is on the card. Dangerous / key-file
     * actions get a red card and no "always" option at all. */
    _cardPermission(ev, decide) {
      const { verb, target } = this._askText(ev, false);
      const v = ev.verdict || null, level = v ? v.level : "";
      const risky = level === "danger" || level === "secret";
      const card = h("div", { class: "ask" + (risky ? " risky" : "") });
      card.append(h("div", { class: "ask-head" }, CF.iconEl(risky ? "warn" : "shield"), h("span", { html: "助手想要" + esc(verb) + (target ? " <b>" + esc(target) + "</b>" : "") })));
      card.append(h("div", { class: "ask-body" }, askPreview(ev, this.cwd)));
      const confirm = !!(v && v.confirm);              // G8: a connector's write action: asked in every mode
      const mtc = CF.mcpTool(ev.tool || ev.name), grant = !!(mtc && mtc.computer && mtc.tool === "request_access");
      if (v && v.reason) card.append(h("div", { class: "ask-verdict " + level }, h("span", { class: "lv", text: grant ? "授权" : confirm ? "写操作" : LEVEL[level] || level }), h("span", { class: "vr", text: v.reason })));
      const notes = [];
      if (grant) notes.push(CF.os("允许后，它能在这些应用里点击、打字和按键，直到你关掉电脑操控；终端、注册表编辑器、任务管理器和 cc-free 自己的窗口永远不能授权。随时按 Ctrl+Alt+Q 停止"));
      else if (confirm) notes.push("连接器的写操作每次都先问你，「自动」和「跳过权限确认」模式下也一样");
      else if (ev.unsure) notes.push("自动模式拿不准这一步，所以来问你");
      if (ev.note) notes.push(ev.note);
      if (ev.backup_n) notes.push("允许的话会先备份它要改动的文件，之后可以撤销");
      const why = this._why(ev);
      if (why) notes.push(why);
      if (notes.length) card.append(h("div", { class: "ask-note", text: notes.join(" · ") }));

      const opts = Array.isArray(ev.options) ? ev.options.filter((o) => o && o.id && o.label) : [];
      const rec = ev.recommend || (v && v.recommend) || "";
      const main = opts.find((o) => o.id === rec) || opts[0] || null;           // shown as a button; the others under 更多选项
      const rest = opts.filter((o) => o !== main);
      const keys = {};
      const mk = (label, key, body, cls) => {
        const b = cardBtn(label, key, cls);
        b.addEventListener("click", () => decide(body));
        if (key) keys[key] = () => decide(body);
        return b;
      };
      const allowB = mk(risky ? "仍然允许" : "允许", "1", { decision: "allow" }, risky ? "danger-text" : "");
      const mainB = main ? mk(main.label, "2", { decision: "allow", option: main.id }, "opt") : null;
      const editsB = !opts.length && ev.allow_edits && !v ? mk("本会话允许编辑", null, { decision: "allow", allow_edits: true }) : null;   // (an older backend)
      const denyB = mk("拒绝", main ? "3" : "2", { decision: "deny" });
      const recB = rec === "allow" ? allowB : rec === "deny" ? denyB : mainB && main.id === rec ? mainB : null;
      if (recB) markRecommended(recB); else allowB.classList.add("primary");
      let moreB = null, moreBox = null;
      if (rest.length) {
        moreBox = h("div", { class: "ask-more", hidden: true }, rest.map((o) => mk(o.label, null, { decision: "allow", option: o.id }, "opt")));
        moreB = h("button", { class: "btn ghost", type: "button", "aria-expanded": "false" }, "更多选项", CF.iconEl("chevd"));
        moreB.addEventListener("click", () => {
          moreBox.hidden = !moreBox.hidden;
          moreB.setAttribute("aria-expanded", String(!moreBox.hidden));
          this._scroll();
        });
      }
      const input = h("input", { type: "text", placeholder: "告诉助手为什么拒绝、该怎么做（可选）", "aria-label": "拒绝原因" });
      const msg = () => input.value.trim();
      const denyBox = h("div", { class: "ask-deny", hidden: true }, input,
        h("button", { class: "btn", type: "button", text: "拒绝", on: { click: () => decide({ decision: "deny", message: msg() }) } }),
        h("button", { class: "btn", type: "button", text: "拒绝并停止", on: { click: () => decide({ decision: "deny", message: msg(), stop: true }) } }));
      const reasonB = h("button", { class: "btn ghost", type: "button", text: "说明原因…", on: { click: (e) => { denyBox.hidden = false; input.focus(); e.currentTarget.remove(); this._scroll(); } } });
      input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) decide({ decision: "deny", message: msg() }); });
      card.append(h("div", { class: "ask-actions" }, allowB, mainB, editsB, denyB, moreB, reasonB));
      if (moreBox) card.append(moreBox);
      card.append(denyBox, h("div", { class: "ask-keys", text: "按 " + Object.keys(keys).join(" / ") + " 选择 · Esc 停止这一轮" }));
      card._keys = keys;
      card._focus = recB || allowB;
      return card;
    }

    /* AskUserQuestion: {questions:[{question, header, multiSelect, options:[{label, description}]}]} -> answers {question: label | [labels]} */
    _cardQuestion(ev, decide) {
      const qs = Array.isArray((ev.input || {}).questions) ? ev.input.questions.filter((q) => q && typeof q.question === "string") : [];
      if (!qs.length) return null;
      const card = h("div", { class: "ask question" });
      card.append(h("div", { class: "ask-head" }, CF.iconEl("help"), h("span", { text: qs.length > 1 ? "助手想先问你 " + qs.length + " 个问题" : "助手想先问你一个问题" })));
      const sel = qs.map(() => ({ labels: new Set(), other: "" }));
      const submit = h("button", { class: "btn primary", type: "button", text: "提交回答", disabled: true });
      const sync = () => { submit.disabled = !qs.every((q, i) => sel[i].labels.size || sel[i].other.trim()); };
      const body = h("div", { class: "ask-body" });
      qs.forEach((q, qi) => {
        const multi = !!q.multiSelect;
        const btns = [];
        const other = h("input", { type: "text", placeholder: "其他（自己写）", "aria-label": "其他答案" });
        const paint = () => btns.forEach(({ b, label }) => {
          const on = sel[qi].labels.has(label);
          b.classList.toggle("sel", on);
          b.setAttribute("aria-checked", String(on));
        });
        const opts = h("div", { class: "qopts", role: multi ? "group" : "radiogroup", "aria-label": q.question });
        (Array.isArray(q.options) ? q.options : []).forEach((o) => {
          const label = String((o && o.label) != null ? o.label : o);       // the answer keeps the model's own wording
          const rec = REC_RE.test(label);
          const b = h("button", { class: "qopt" + (multi ? " multi" : "") + (rec ? " rec-opt" : ""), type: "button", role: multi ? "checkbox" : "radio", "aria-checked": "false" },
            h("span", { class: "mk", html: CF.icon("check") }),
            h("span", { class: "qb" }, h("span", { class: "qt" }, label.replace(REC_RE, ""), rec ? h("span", { class: "rec", text: "推荐" }) : null),
              o && o.description ? h("span", { class: "qd", text: String(o.description) }) : null));
          b.addEventListener("click", () => {
            const s = sel[qi];
            if (multi) { if (s.labels.has(label)) s.labels.delete(label); else s.labels.add(label); }
            else { s.labels.clear(); s.labels.add(label); s.other = ""; other.value = ""; }
            paint();
            sync();
          });
          btns.push({ b, label });
          opts.append(b);
        });
        other.addEventListener("input", () => {
          sel[qi].other = other.value;
          if (!multi && other.value.trim()) sel[qi].labels.clear();
          paint();
          sync();
        });
        body.append(h("div", { class: "q" },
          h("div", { class: "q-h" }, q.header ? h("span", { class: "q-tag", text: String(q.header) }) : null, h("span", { text: q.question })),
          opts, h("div", { class: "qother" }, other)));
      });
      submit.addEventListener("click", () => {
        const answers = {};
        qs.forEach((q, i) => {
          const vals = Array.from(sel[i].labels);
          if (sel[i].other.trim()) vals.push(sel[i].other.trim());
          answers[q.question] = q.multiSelect ? vals : vals[0];
        });
        decide({ decision: "allow", answers });
      });
      card.append(body, h("div", { class: "ask-actions" }, submit,
        h("button", { class: "btn ghost", type: "button", text: "跳过", on: { click: () => decide({ decision: "deny", message: "用户没有回答这个问题" }) } })));
      return card;
    }

    /* ExitPlanMode: show the plan (markdown). Approving also picks how the work goes on (like Claude Code: auto-accept edits /
     * auto mode / ask every step); otherwise feedback goes back and the model keeps planning. */
    _cardPlan(ev, decide) {
      const plan = String((ev.input || {}).plan || "");
      const card = h("div", { class: "ask plan" });
      card.append(h("div", { class: "ask-head" }, CF.iconEl("list"), h("span", { text: "助手给出了执行计划，要开始吗？" })));
      card.append(h("div", { class: "ask-body" }, h("div", { class: "prose plan-body", html: CF.md.render(plan || "（计划是空的）") })));
      const input = h("input", { type: "text", placeholder: "想怎么调整？（可选，助手会据此修改计划）", "aria-label": "修改意见" });
      const send = () => decide({ decision: "deny", message: input.value.trim() || "请继续完善这个计划" });
      const fb = h("div", { class: "ask-deny", hidden: true }, input, h("button", { class: "btn", type: "button", text: "发送修改意见", on: { click: send } }));
      input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) send(); });
      const LABEL = { acceptEdits: "开始，自动接受编辑", auto: "开始，用自动模式", default: "开始，每一步都问我" };
      const rec = ev.recommend;
      const modes = Array.isArray(ev.plan_modes) && ev.plan_modes.length ? ev.plan_modes.slice() : null;
      const keys = {}, btns = [];
      if (modes) {
        modes.sort((a, b) => (a === rec ? -1 : b === rec ? 1 : 0));
        modes.forEach((m, i) => {
          const k = String(i + 1), body = { decision: "allow", plan_mode: m };
          const b = cardBtn(LABEL[m] || "开始（" + CF.modeLabel(m) + "）", k);
          b.title = "批准计划，之后用「" + CF.modeLabel(m) + "」模式：" + ((CF.MODE_INFO[m] || {}).desc || "");
          if (m === rec) markRecommended(b);
          b.addEventListener("click", () => decide(body));
          keys[k] = () => decide(body);
          btns.push(b);
        });
      } else {                                   // (an older backend: just approve)
        const b = markRecommended(cardBtn("批准并开始", "1"));
        b.addEventListener("click", () => decide({ decision: "allow" }));
        keys["1"] = () => decide({ decision: "allow" });
        btns.push(b);
      }
      const k = String(btns.length + 1);
      const fbB = cardBtn("继续修改计划…", k);
      const openFb = () => { fb.hidden = false; input.focus(); fbB.remove(); delete keys[k]; this._scroll(); };
      fbB.addEventListener("click", openFb);
      keys[k] = openFb;
      card.append(h("div", { class: "ask-actions" }, btns, fbB), fb, h("div", { class: "ask-keys", text: "按 1–" + k + " 选择" }));
      card._keys = keys;
      card._focus = btns[0];
      return card;
    }

    _receipt(card, ev, d) {
      const deny = d.decision === "deny";
      const { verb, target } = this._askText(ev, true);
      let label, tail = "";
      if (ev.tool === "AskUserQuestion") label = deny ? "已跳过提问" : "已回答";
      else if (ev.tool === "ExitPlanMode") label = deny ? "已要求修改计划" : "已批准计划，开始执行" + (d.plan_mode ? "（「" + CF.modeLabel(d.plan_mode) + "」模式）" : "");
      else {
        label = d.auto ? (deny ? "cc-free 已自动拒绝" : "cc-free 已自动允许")
          : deny ? "已拒绝" : d.label ? "已允许 · " + d.label : d.allow_edits ? "已允许（本会话自动接受编辑）" : "已允许";
        tail = " · " + esc(verb) + (target ? " <b>" + esc(target) + "</b>" : "");
      }
      card.className = "ask done " + (deny ? "no" : "ok");
      card._keys = null;
      card.replaceChildren(h("div", { class: "ask-head" }, CF.iconEl(deny ? "x" : "check"), h("span", { html: esc(label) + tail })));
    }

    askDone(ev) {
      const a = this.asks.get(ev.rid);
      if (a) { this.asks.delete(ev.rid); this._receipt(a.card, a.ev, ev); }
      const row = this.rows.get(ev.tool_id);
      if (row) {
        if (ev.t) row.t0 = ev.t;
        if (ev.decision === "deny") row.denied = true;
        if (row.status === "wait") { row.status = "run"; this._stat(row); this._refresh(row.group); }
      }
      this._sync();
    }

    askCancel(rid, text) {
      const a = this.asks.get(rid);
      if (!a) return;
      this.asks.delete(rid);
      a.card.className = "ask done no";
      a.card._keys = null;
      a.card.replaceChildren(h("div", { class: "ask-head" }, CF.iconEl("x"), h("span", { text: text || "询问已取消" })));
      const row = this.rows.get(a.ev.tool_id);
      if (row && row.status === "wait") { row.status = "run"; this._stat(row); if (row.group) this._refresh(row.group); }
      this._sync();
    }
  }

  CF.views = { diffEl, codeEl, termEl, describe, copyBtn, todoEl };
  CF.Thread = Thread;
})();
