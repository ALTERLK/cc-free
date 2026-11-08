/* Conversation rendering: user bubbles, streamed assistant text, grouped tool rows with expandable detail, permission cards.
 * The Thread consumes the same normalized events the real backend will emit (see DESIGN.md section 3). Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h, esc = CF.esc, trunc = CF.trunc;
  const KIND = { Bash: "bash", Read: "read", Edit: "edit", Write: "write" };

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
    hunks.forEach((hk, i) => {
      if (i > 0) rows.push({ sep: true });
      let o = hk.os, n = hk.ns;
      hk.lines.forEach(([op, t]) => {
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

  function fileLabel(rel) {
    const i = rel.lastIndexOf("/");
    const dir = i >= 0 ? rel.slice(0, i + 1) : "", fn = i >= 0 ? rel.slice(i + 1) : rel;
    return '<span class="fn">' + esc(fn) + "</span>" + (dir ? ' <span class="dir">' + esc(dir) + "</span>" : "");
  }

  function describe(name, input, cwd) {
    input = input || {};
    const rel = (p) => CF.rel(p || "", cwd);
    switch (name) {
      case "Bash": {
        const cmd = trunc(CF.bashDisplay(input.command, cwd).replace(/\s+/g, " "), 100);
        return { icon: "terminal", verb: "运行", main: input.description ? esc(input.description) + ' <span class="sub">' + esc(cmd) + "</span>" : "<code>" + esc(cmd) + "</code>" };
      }
      case "Read": return { icon: "file", verb: "读取", main: fileLabel(rel(input.file_path)) };
      case "Edit": return { icon: "pencil", verb: "编辑", main: fileLabel(rel(input.file_path)) };
      case "Write": return { icon: "fileplus", verb: "写入", main: fileLabel(rel(input.file_path)) };
      case "Glob":
      case "Grep": return { icon: "search", verb: "搜索", main: "<code>" + esc(trunc(input.pattern || "", 90)) + "</code>" };
      case "WebFetch": return { icon: "globe", verb: "抓取", main: "<code>" + esc(trunc(input.url || "", 90)) + "</code>" };
      default: return { icon: "wrench", verb: name, main: "<code>" + esc(trunc(JSON.stringify(input), 90)) + "</code>" };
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
    if (ev.name === "Write") return codeEl(i.content || "", CF.hl.languageOf(i.file_path), 1, 14);
    if (ev.name === "Edit") return diffEl(inputHunks("Edit", i), CF.hl.languageOf(i.file_path), 30);
    if (ev.name === "Bash") return termEl('<span class="p">$ </span>' + esc(CF.bashDisplay(i.command, cwd)));
    return termEl(esc(JSON.stringify(i, null, 2)));
  }

  function copyCode(btn) {
    const text = btn.closest(".code").querySelector("pre").textContent;
    const done = () => { btn.textContent = "已复制"; setTimeout(() => (btn.textContent = "复制"), 1300); };
    const fallback = () => {
      const ta = h("textarea", { style: "position:fixed;opacity:0" });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      try { document.execCommand("copy"); done(); } catch (e) { CF.toast("复制失败"); }
      ta.remove();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback);
    else fallback();
  }

  /* ---------- Thread ---------- */
  class Thread {
    constructor(root, scroller) {
      this.root = root;
      this.scroller = scroller;
      this.cwd = "";
      this.rows = new Map();
      this.groups = [];
      this.group = null;
      this.cur = null;
      this.changes = new Map();
      this.onChanges = null;
      this.pending = null;
      this.think = null;
      this.follow = true;
      scroller.addEventListener("scroll", () => {
        this.follow = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 90;
      }, { passive: true });
      root.addEventListener("click", (e) => {
        const b = e.target.closest("[data-copy]");
        if (b) copyCode(b);
      });
    }

    clear() {
      this.cancelAsk();
      this.root.textContent = "";
      this.rows.clear();
      this.groups = [];
      this.group = null;
      this.cur = null;
      this.think = null;
      this.changes.clear();
      this.follow = true;
      this._changed();
    }
    _add(el) { this.thinking(false); this.root.append(el); this._scroll(); return el; }
    _scroll(force) { if (force || this.follow) this.scroller.scrollTop = this.scroller.scrollHeight; }
    scrollBottom() { this.follow = true; this._scroll(true); }
    _changed() { if (this.onChanges) this.onChanges(this.changes); }
    endGroup() { this.group = null; }

    thinking(on) {
      if (on && !this.think) { this.think = h("div", { class: "think" }, h("i"), h("i"), h("i")); this.root.append(this.think); this._scroll(); }
      else if (!on && this.think) { this.think.remove(); this.think = null; }
    }

    user(text) {
      this.textEnd();
      this.group = null;
      this._add(h("div", { class: "msg-user" }, h("div", { class: "bubble", text })));
    }

    textBegin() { this.textEnd(); this.group = null; this.cur = this._add(h("div", { class: "blk prose" })); }
    textSet(text, streaming) {
      if (!this.cur) this.textBegin();
      this.cur.innerHTML = CF.md.render(text);
      this.cur.classList.toggle("streaming", !!streaming);
      this._scroll();
    }
    textEnd() { if (this.cur) { this.cur.classList.remove("streaming"); this.cur = null; } }

    note(text) { this._add(h("div", { class: "sysnote", text })); }

    done(ev) {
      this.textEnd();
      this.group = null;
      const bits = [];
      if (ev.ms != null) bits.push("用时 " + (ev.ms / 1000).toFixed(1) + " 秒");
      if (ev.tools) bits.push(ev.tools + " 次工具调用");
      if (bits.length) this._add(h("div", { class: "meta", text: bits.join(" · ") }));
    }

    /* ----- tools ----- */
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
      const c = { bash: 0, read: 0, edit: 0, write: 0, other: 0 };
      items.forEach((r) => c[KIND[r.ev.name] || "other"]++);
      const p = [];
      if (c.bash) p.push("运行了 " + c.bash + " 条命令");
      if (c.read) p.push("读取了 " + c.read + " 个文件");
      if (c.edit) p.push("编辑了 " + c.edit + " 处");
      if (c.write) p.push("写入了 " + c.write + " 个文件");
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
      else if (s === "wait") html = "等待确认";
      else if (s === "denied") html = "已拒绝";
      else if (s === "stop") html = "已中断";
      else if (s === "err") html = "失败";
      else {
        const o = row.res && row.res.out;
        if (o && (o.kind === "edit" || o.kind === "write")) html += '<span class="a">+' + o.add + '</span><span class="d">−' + o.dele + "</span>";
        if (row.res && row.res.dur != null) html += "<span>" + CF.fmtDur(row.res.dur) + "</span>";
        html += CF.icon("check");
      }
      row.stat.innerHTML = html;
    }

    tool(ev) {
      this.textEnd();
      if (!this.group) this.group = this._newGroup();
      const d = describe(ev.name, ev.input, this.cwd);
      const row = { ev, res: null, status: "run", open: false, group: this.group };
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
      this._scroll();
    }

    _fill(row) {
      const ev = row.ev, res = row.res, cwd = this.cwd, i = ev.input || {};
      const lang = CF.hl.languageOf(i.file_path || "");
      let el;
      if (ev.name === "Bash") {
        let html = '<span class="p">$ </span>' + esc(CF.bashDisplay(i.command, cwd));
        if (res) {
          const o = res.out;
          if (o.kind === "bash") {
            const so = CF.stripCwd(o.stdout, cwd).replace(/\n+$/, ""), se = CF.stripCwd(o.stderr, cwd).replace(/\n+$/, "");
            if (so) html += "\n" + esc(so);
            if (se) html += '\n<span class="e">' + esc(se) + "</span>";
            if (!so && !se) html += '\n<span class="dim">（无输出）</span>';
          } else html += "\n" + esc(CF.stripCwd(o.text || "", cwd));
        }
        el = termEl(html, res && !res.ok ? "err" : "");
      } else if (res && res.out.kind === "read") {
        el = codeEl(res.out.content, lang, res.out.start || 1, 80);
      } else if (res && (res.out.kind === "edit" || res.out.kind === "write")) {
        el = diffEl(res.out.hunks, lang, 120);
      } else if (res) {
        el = termEl(esc(CF.stripCwd(res.out.text || "", cwd)), res.ok ? "" : "err");
      } else if (ev.name === "Edit" || ev.name === "Write") {
        el = diffEl(inputHunks(ev.name, i), lang, 60);
      } else {
        el = termEl('<span class="dim">执行中…</span>');
      }
      row.body.replaceChildren(el);
    }

    result(ev) {
      const row = this.rows.get(ev.id);
      if (!row) return;
      row.res = ev;
      row.status = ev.denied ? "denied" : ev.ok ? "ok" : "err";
      this._stat(row);
      if (row.open) this._fill(row);
      this._refresh(row.group);
      const o = ev.out;
      if (ev.ok && o && (o.kind === "edit" || o.kind === "write")) this._change(o);
    }

    _change(o) {
      const rel = CF.rel(o.path, this.cwd);
      const c = this.changes.get(rel) || { path: rel, parts: [], add: 0, dele: 0 };
      c.parts.push(o);
      c.add += o.add;
      c.dele += o.dele;
      this.changes.set(rel, c);
      this._changed();
    }

    /* ----- permission card ----- */
    _askText(ev) {
      const verb = ev.name === "Write" ? "创建文件" : ev.name === "Edit" ? "编辑文件" : ev.name === "Bash" ? "运行命令" : "使用 " + ev.name;
      const target = ev.name === "Bash" ? "" : CF.rel((ev.input || {}).file_path || "", this.cwd);
      return { verb, target };
    }

    ask(ev) {
      this.textEnd();
      this.group = null;
      const row = this.rows.get(ev.id);
      if (row) { row.status = "wait"; this._stat(row); this._refresh(row.group); }
      const { verb, target } = this._askText(ev);
      const card = h("div", { class: "ask" });
      card.append(h("div", { class: "ask-head" }, CF.iconEl("shield"), h("span", { html: "助手想要" + esc(verb) + (target ? " <b>" + esc(target) + "</b>" : "") })));
      card.append(h("div", { class: "ask-body" }, askPreview(ev, this.cwd)));
      return new Promise((resolve) => {
        const input = h("input", { type: "text", placeholder: "告诉助手为什么拒绝（可选）", "aria-label": "拒绝原因" });
        const denyBox = h("div", { class: "ask-deny", hidden: true }, input);
        const decide = (kind) => {
          if (this.pending && this.pending.card === card) this.pending = null;
          const d = { kind, reason: input.value.trim() };
          this._receipt(card, ev, d);
          resolve(d);
        };
        const actions = h("div", { class: "ask-actions" },
          h("button", { class: "btn primary", type: "button", text: "允许一次", on: { click: () => decide("allow") } }),
          (ev.suggestions || []).includes("acceptEdits") ? h("button", { class: "btn", type: "button", text: "本会话允许编辑", on: { click: () => decide("allow-edits") } }) : null,
          h("button", { class: "btn", type: "button", text: "拒绝", on: { click: () => decide("deny") } }),
          h("button", { class: "btn ghost", type: "button", text: "说明原因…", on: { click: (e) => { denyBox.hidden = false; input.focus(); e.currentTarget.remove(); } } }));
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") decide("deny"); });
        card.append(actions, denyBox);
        this._add(card);
        this.pending = { card, resolve };
        this.scrollBottom();
      });
    }

    _receipt(card, ev, d) {
      const { verb, target } = this._askText(ev);
      const deny = d.kind === "deny";
      card.className = "ask done " + (deny ? "no" : "ok");
      const label = deny ? "已拒绝" : d.kind === "allow-edits" ? "已允许（本会话自动接受编辑）" : d.auto ? "已自动允许（自动接受编辑模式）" : "已允许";
      card.replaceChildren(h("div", { class: "ask-head" }, CF.iconEl(deny ? "x" : "check"),
        h("span", { html: esc(label) + " · " + esc(verb) + (target ? " <b>" + esc(target) + "</b>" : "") + (deny && d.reason ? "　「" + esc(d.reason) + "」" : "") })));
    }

    /* used by instant (non-interactive) rendering */
    askResolved(ev, d) {
      this.textEnd();
      this.group = null;
      const card = h("div", { class: "ask" });
      this._receipt(card, ev, d);
      this._add(card);
    }

    cancelAsk() {
      if (!this.pending) return;
      const p = this.pending;
      this.pending = null;
      p.card.remove();
      p.resolve({ kind: "cancel" });
    }

    finalizeStopped() {
      this.thinking(false);
      this.textEnd();
      this.cancelAsk();
      this.rows.forEach((r) => { if (r.status === "run" || r.status === "wait") { r.status = "stop"; this._stat(r); } });
      this.groups.forEach((g) => this._refresh(g));
      this.note("你中断了这次回复");
    }
  }

  CF.views = { diffEl, codeEl, termEl, describe };
  CF.Thread = Thread;
})();
