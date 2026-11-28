/* One open conversation on the client: its Thread (DOM), its event stream and the state the header / composer show.
 * Only the conversation on screen keeps an event stream open; the others are followed through the periodic /api/state
 * poll (state, title, number of unanswered permission cards). Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h;

  class LiveSession {
    /* hooks.change(kind, session): called whenever something the page shows has changed (kind = state | mode | profile |
     * title | pending | link | info | error | changes | follow | queue | fatal).
     * hooks.restore(session, text): a message that never reached the model goes back into the input box.
     * hooks.undo(session, tool_id, backup) -> Promise<result | null>: ask, then put a command's files back.
     * hooks.restart(session, button): 重新连接 after the engine stopped.
     * hooks.branch(session, op, data) -> Promise<bool>: G6 编辑 / 重试 / 回到这里 / ‹ › / 从这里分叉 (app.js asks, then calls branch()). */
    constructor(snap, scroller, hooks) {
      this.id = snap.id;
      this.hooks = hooks;
      this.bornAt = Date.now();
      this.root = h("div", { class: "col" });
      this.thread = new CF.Thread(this.root, scroller);
      this.thread.visible = false;
      this.thread.onChanges = () => hooks.change("changes", this);
      this.thread.onFollow = () => hooks.change("follow", this);
      this.thread.onQueue = (action, uuid) => this.queueAction(action, uuid);
      this.thread.onUndo = (toolId, b) => (hooks.undo ? hooks.undo(this, toolId, b) : Promise.resolve(null));
      this.thread.onRestore = (text) => { if (hooks.restore) hooks.restore(this, text); };
      this.thread.onBranch = (op, d) => (hooks.branch ? hooks.branch(this, op, d) : Promise.resolve(false));
      this.baseShown = null;       // G6: the transcript part on screen before the events ({leaf, seq} of snap.base), null: none yet
      this.rebasing = null;        // events that arrived while the new start is being fetched (a rebase)
      this.lastSeq = 0;            // highest persisted event we have shown: where a re-attach continues
      this.stream = null;
      this.link = "off";           // off | connecting | open | lost
      this.ended = false;
      this.gone = false;           // the backend does not know it any more
      this.info = null;            // session_info of the engine (model, version)
      this.pending = new Set();    // rids of permission cards seen on the stream and not yet answered
      this.scrollTop = 0;
      this.title = "";
      this.recorded = false;       // true: read back from the transcript, no engine yet
      this.meta = null;
      this.skipOk = false;         // 跳过权限确认 was confirmed once in this conversation
      this.canRestart = false;     // the engine stopped with an error and can be started again (重新连接)
      this.beforeSkip = "";        // the mode to go back to from 跳过权限确认
      this.activity = new CF.Activity();     // what the 进度 panel shows (activity.js)
      this.apply(snap);
    }

    /* snapshot from the backend (create response or /api/state). While a stream is attached, events are the authority. */
    apply(snap) {
      this.snap = snap;
      this.title = snap.title || this.title;
      this.cwd = snap.cwd;
      this.thread.cwd = snap.cwd;
      this.incognito = !!snap.incognito;
      this.pendingN = (snap.pending || []).length;
      this.queuedN = (snap.queued || []).length;
      this.lastActivity = snap.last_activity || 0;
      this.skipOk = this.skipOk || !!snap.skip_ok;
      this.canBranch = snap.state === "recorded" || !!snap.can_branch;
      this.forkFrom = snap.fork ? snap.fork.from : null;
      this.root.classList.toggle("no-branch", !this.canBranch);
      if (!this.stream) {
        this.state = snap.state;
        this.mode = snap.mode;
        this.profile = snap.profile;
        if (snap.effort) this.effort = snap.effort;
        if (Array.isArray(snap.connectors)) this.connectors = snap.connectors;
        this.error = snap.error;
        this.canRestart = !!snap.can_restart;
        this.ended = snap.state === "closed" || this.gone;     // (reconnected in another tab: it runs again)
      }
    }

    /* A conversation read back from the engine's transcript (G3): shown read-only, no engine behind it. The first message sent
     * resumes it (becomeLive) - the Thread, and so what is on screen, stays the same object. `meta` = /api/history item. */
    static recorded(meta, profile, mode, scroller, hooks) {
      const ls = new LiveSession({ id: meta.id, title: meta.title, cwd: meta.cwd, profile: profile || null, mode: mode || "default",
        state: "recorded", incognito: false, last_activity: meta.updated, pending: [] }, scroller, hooks);
      ls.recorded = true;
      ls.meta = meta;
      return ls;
    }

    /* Replay the events of the transcript (same display events as a live session, see history.py). */
    loadHistory(view) {
      const t = this.thread;
      const vis = t.visible;
      t.visible = false;                                    // no scrolling per event: one jump at the end
      const m = view.meta || this.meta || {};
      const bits = ["这是 " + CF.fullTime(m.created) + " 开始的对话"];
      if (m.turns) bits.push("共 " + m.turns + " 轮");
      const mdl = (m.profile && m.profile.name) || m.model;            // the engine records our profile id (older runs: the model name)
      if (mdl) bits.push(mdl);
      const note = h("div", { class: "rec-note" }, CF.iconEl("clock"),
        h("div", {}, h("div", { class: "t", text: bits.join(" · ") }),
          h("div", { class: "d", text: "这是本地保存的记录，现在不会运行任何东西。发一条消息，就会在原来的目录里接着聊" + (m.cwd ? "：" + m.cwd : "。") })));
      this.root.append(note);
      if (view.omitted) {                                   // a very long conversation: only its latest part is sent (the export has all of it)
        const hidden = Math.max(0, (m.turns || 0) - view.events.filter((e) => e.type === "user").length);
        this.root.append(h("div", { class: "sysnote", text: "更早的 " + (hidden ? hidden + " 轮对话" : view.omitted + " 条记录") + "没有显示（导出为 Markdown 可以看到全部）" }));
      }
      view.events.forEach((ev) => this.handle(ev));
      if (view.below) t.belowNote(view.below);
      t.finishRunning();
      t.setBusy(false);
      t.visible = vis;
      this.baseShown = { leaf: view.leaf === undefined ? null : view.leaf, seq: 0 };
    }

    /* The backend started an engine for it (POST /api/sessions {resume}): from now on it is an ordinary live session.
     * redraw: the transcript changed under it (G6 edit / retry on a recorded conversation) - draw it again from its new start. */
    becomeLive(snap, redraw) {
      this.recorded = false;
      this.meta = null;
      this.apply(snap);
      this.ended = false;
      const b = snap.base;
      if (redraw || !b || !this.baseShown || b.leaf !== this.baseShown.leaf) {
        this.thread.reset();
        this.baseShown = null;
        this.lastSeq = 0;
      } else this.baseShown = { leaf: b.leaf, seq: b.seq };
      this.attach();
    }

    /* G6: what comes before this session's own events - the transcript's branch up to base.leaf (GET .../view). The event
     * stream then continues after view.seq. */
    async loadBase() {
      const view = await CF.api.get("/api/sessions/" + this.id + "/view");
      this.showBase(view);
      return view;
    }
    showBase(view) {
      const t = this.thread;
      const vis = t.visible;
      t.visible = false;
      t.reset();
      this.activity = new CF.Activity();
      if (this.forkFrom || (this.snap.base && this.snap.base.from))
        this.root.append(h("div", { class: "rec-note fork-note" }, CF.iconEl("fork"),
          h("div", {}, h("div", { class: "t", text: "这是一个分叉" }),
            h("div", { class: "d", text: "下面是原对话到分叉点为止的内容；在这里接着聊不会改动原对话。" }))));
      if (view.missing) t.note("读不到这个对话之前的记录（文件可能被移走了）", "warn");
      if (view.omitted) this.root.append(h("div", { class: "sysnote", text: "更早的 " + view.omitted + " 条记录没有显示（导出为 Markdown 可以看到全部）" }));
      (view.events || []).forEach((ev) => this._handle(Object.assign({}, ev, { seq: 0 })));
      if (view.below) t.belowNote(view.below);
      t.finishRunning();
      this.pending.clear();
      this.lastSeq = Math.max(this.lastSeq, view.seq || 0);
      this.baseShown = { leaf: view.leaf === undefined ? null : view.leaf, seq: view.seq || 0 };
      t.visible = vis;
      t.setBusy(this.busy);
      if (vis) t.scrollBottom();
      this.hooks.change("activity", this);
    }

    /* the backend switched the conversation to another start (another version, 回到这里): fetch it, draw it, then go on with
     * the events that came in meanwhile */
    async rebaseTo() {
      if (this.rebasing) return;
      this.rebasing = [];
      let view = null;
      for (let i = 0; i < 4 && !view; i++) {
        try { view = await CF.api.get("/api/sessions/" + this.id + "/view"); }
        catch (e) { if (e.code === "no_such_session") break; await new Promise((r) => setTimeout(r, 400 * (i + 1))); }
      }
      const later = this.rebasing;
      this.rebasing = null;
      if (!view) { this.thread.note("切换后的内容没有加载出来：重新打开这个对话试试", "warn"); later.forEach((ev) => this._handle(ev)); return; }
      this.showBase(view);
      later.forEach((ev) => { if (!ev.seq || ev.seq > view.seq) this._handle(ev); });
      this.hooks.change("title", this);
    }

    get busy() { return !this.ended && (this.state === "busy" || this.state === "starting"); }
    get attention() { return !this.ended && (this.stream ? this.pending.size : this.pendingN) > 0; }

    /* A closed conversation the backend still knows is attached too: its log replays (what happened, the error, 重新连接) and the
     * server ends the stream after it. */
    attach() {
      if (this.stream || this.recorded || this.gone || this.attaching) return;
      const b = this.snap && this.snap.base;
      if (b && !this.baseShown) {                        // first look at a conversation that starts from a transcript (G6)
        this.attaching = true;
        this.link = "connecting";
        this.loadBase().catch(() => { this.baseShown = { leaf: b.leaf, seq: 0 }; })
          .finally(() => { this.attaching = false; this.attach(); });
        return;
      }
      this.link = "connecting";
      this.stream = CF.openStream(this.id, this.lastSeq, {
        open: () => { this.link = "open"; this.hooks.change("link", this); },
        lost: () => {
          if (this.ended) { this.detach(); this.hooks.change("link", this); return; }      // a closed one: the server hung up, all said
          this.link = "lost";
          this.hooks.change("link", this);
        },
        fatal: () => { this.stream = null; this.link = "off"; this.hooks.change("fatal", this); },
        event: (ev) => this.handle(ev),
      });
      this.hooks.change("link", this);
    }

    detach() {
      if (this.stream) { this.stream.close(); this.stream = null; }
      this.link = "off";
    }

    /* the backend no longer knows this session (closed elsewhere / backend restarted) */
    markGone() {
      if (this.gone) return;
      this.gone = true;
      this.canRestart = false;
      this.ended = true;
      this.state = "closed";
      this.pending.clear();
      this.detach();
      this.thread.setBusy(false);
      this.thread.finishRunning();
      this.thread.clearActions();
      this.thread.note("这个会话已经被关闭（后端不再保留它）", "warn");
      this.hooks.change("state", this);
    }

    handle(ev) {
      if (ev.seq && ev.seq > this.lastSeq) this.lastSeq = ev.seq;
      if (this.rebasing) { this.rebasing.push(ev); return; }
      if (ev.type === "rebase") { this.rebaseTo(); return; }
      this._handle(ev);
    }

    _handle(ev) {
      const t = this.thread;
      if (this.activity.on(ev)) this.hooks.change("activity", this);
      if (ev.parent && /^(text|text_start|text_delta|thinking)$/.test(ev.type)) return;      // sub-agent chatter stays inside the agent
      switch (ev.type) {
        case "state":
          /* The stream is not closed here: a replayed log can go on after a "closed" (the engine was reconnected); the server
           * hangs up by itself once the session really is closed, and the 'lost' handler then lets go of it. */
          this.state = ev.state;
          t.setBusy(ev.state === "busy" || ev.state === "starting");
          if (ev.state === "closed") {
            this.ended = true;
            this.pending.clear();
            t.finishRunning();
          } else if (!this.gone) {                     // it runs again: the old 重新连接 buttons are history
            this.ended = false;
            this.canRestart = false;
            t.clearActions();
          }
          this.hooks.change("state", this);
          break;
        case "user":
          if (!this.title && !ev.command) this.title = String(ev.text || "").split(/\s+/).join(" ").slice(0, 60);
          t.user(ev.text, ev.queued, ev.uuid, ev.t, ev);
          this.hooks.change("title", this);
          break;
        case "auto_turn": t.autoTurnStart(); break;
        case "title": if (ev.title) { this.title = ev.title; this.hooks.change("title", this); } break;
        case "fork_saved":
          this.forkFrom = null;
          this.canBranch = true;
          this.root.classList.remove("no-branch");
          this.hooks.change("info", this);
          break;
        case "queue": t.queueState(ev); this.hooks.change("queue", this); break;
        case "text_start": t.textStart(ev.id); break;
        case "text_delta": t.textDelta(ev.id, ev.text || ""); break;
        case "text": t.textFinal(ev.id, ev.text || "", ev.aborted); break;
        case "thinking": t.think(ev); break;
        case "tool": t.tool(ev); break;
        case "tool_result": t.result(ev); break;
        case "auto": t.auto(ev); break;
        case "backup": t.backup(ev); break;
        case "undo": t.undone(ev); break;
        case "ask":
          this.pending.add(ev.rid);
          t.ask(ev, { decide: (body) => this.permission(ev.rid, body) });
          this.hooks.change("pending", this);
          break;
        case "ask_done":
          this.pending.delete(ev.rid);
          t.askDone(ev);
          this.hooks.change("pending", this);
          break;
        case "ask_cancel":
          this.pending.delete(ev.rid);
          t.askCancel(ev.rid, "询问已取消（这一轮被中断了）");
          this.hooks.change("pending", this);
          break;
        case "notice": t.note(ev.text || "", ev.level); break;
        case "command_output": t.commandOutput(ev.text || ""); break;                   // G10
        case "files": t.fileCards(ev.files || [], this.id); break;                          // G10+: documents the turn made
        case "compact": t.compact(ev); if (ev.state === "boundary") this.hooks.change("context", this); break;
        case "mode":
          this.mode = ev.mode;
          if (ev.mode === "skip") this.skipOk = true;
          this.hooks.change("mode", this);
          break;
        case "profile": this.profile = ev.profile; this.hooks.change("profile", this); break;
        case "window": this.window = ev.window; if (!ev.hist) this.hooks.change("context", this); break;
        case "effort": this.effort = ev.effort; CF.rememberEffort(this.id, ev.effort); this.hooks.change("effort", this); break;
        case "via": t.via(ev); break;
        case "connectors": this.connectors = ev.connectors || []; this.hooks.change("connectors", this); break;
        case "session_info": this.info = ev; this.hooks.change("info", this); break;
        case "task": {
          t.task(ev);
          const what = ev.description || ev.summary;
          if (ev.status && ev.status !== "running" && what) {
            const how = { completed: "完成", failed: "失败", killed: "被停止", stopped: "被停止" }[ev.status] || "结束（" + ev.status + "）";
            t.note("后台任务" + how + "：" + what, ev.status === "failed" ? "warn" : "info");
          }
          break;
        }
        case "done":
          this.pending.clear();
          t.done(ev);
          this.hooks.change("pending", this);
          if (!ev.hist && ev.seq) { this.doneAt = ev.t || 0; this.hooks.change("done", this); }   // G10: the context ring, a notification
          break;
        case "error":
          this.error = ev.text;
          this.canRestart = !!ev.can_restart;
          t.note(ev.text || "出错了", "err", ev.can_restart && this.hooks.restart ? { label: "重新连接", on: (b) => this.hooks.restart(this, b) } : null);
          this.hooks.change("error", this);
          break;
        default: break;
      }
    }

    /* ---- actions (JSON posts; the outcome comes back as events). Every one is safe to repeat: a message carries its own
     * client_id, answers / withdrawals / undo / reconnect return the first result when sent again (PROTOCOL 16). ---- */
    url(action) { return "/api/sessions/" + this.id + "/" + action; }
    send(text, images) {
      const body = { text, client_id: CF.uuid() };
      if (images && images.length) body.images = images;          // G7: [{media_type, data, thumb}]
      return CF.api.postRetry(this.url("message"), body);
    }
    permission(rid, body) { return CF.api.postRetry(this.url("permission"), Object.assign({ rid }, body)); }
    interrupt() { return CF.api.postRetry(this.url("interrupt"), {}); }
    setMode(mode, confirm) { return CF.api.postRetry(this.url("mode"), confirm ? { mode, confirm: true } : { mode }); }
    setProfile(profile) { return CF.api.post(this.url("profile"), { profile }); }
    setEffort(effort) { return CF.api.postRetry(this.url("effort"), { effort }); }
    setConnectors(connectors) { return CF.api.postRetry(this.url("connectors"), { connectors }); }
    undo(toolId) { return CF.api.postRetry(this.url("undo"), { tool_id: toolId }); }
    /* G6 (POST /api/branch/<id>/<op>): switch | edit | retry | rewind | rewind_preview | fork */
    branch(op, body) { return CF.api.postRetry("/api/branch/" + this.id + "/" + op, body || {}); }

    /* 撤回 / 立即发送 a queued message. A withdrawn one goes back into the input box (it never reached the model). */
    async queueAction(action, uuid) {
      const r = await CF.api.postRetry(this.url("queue"), { action, uuid });
      if (action === "cancel") {
        if (r.cancelled && typeof r.text === "string") { if (this.hooks.restore) this.hooks.restore(this, r.text); }
        else if (r.cancelled === false) CF.toast("它已经开始处理了，撤回不了");
      }
      return r;
    }

    /* 重新连接: the backend starts the engine again with --resume; this page follows the same event log from where it was. */
    async restart() {
      const r = await CF.api.postRetry(this.url("restart"), {});
      this.ended = false;
      this.canRestart = false;
      this.error = null;
      this.state = r.state && r.state !== "closed" ? r.state : "starting";
      this.thread.clearActions();
      this.attach();
      this.hooks.change("state", this);
      return r;
    }

    async close() {
      this.detach();
      await CF.api.del("/api/sessions/" + this.id);
      this.thread.dispose();
    }
  }

  CF.LiveSession = LiveSession;
})();
