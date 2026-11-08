/* The 进度 panel (G5): what a conversation is doing - the task (your message), what it is busy with at this moment, a
 * progress bar (the model's own task list when it keeps one, TodoWrite; otherwise steps and time), the thinking it shows,
 * every tool call with its status and time, sub-agents with their own calls, and the turns before.
 * An Activity is fed the same events as the Thread (LiveSession.handle); CF.activityView() draws it. Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h, trunc = CF.trunc;
  const MAX_TURNS = 15;           // turns kept per conversation (older ones only leave the panel; the conversation keeps them)
  const MAX_STEPS = 300;          // steps kept per turn (the counts stay right)
  const MAX_SUBS = 80;            // calls kept per sub-agent
  const AGENT = { Task: 1, Agent: 1 };
  const ST = { run: "进行中", done: "完成", stopped: "已停止", error: "出错了" };
  const oneLine = (s) => String(s || "").replace(/\s+/g, " ").trim();

  class Activity {
    constructor() {
      this.turns = [];
      this.byId = new Map();      // tool id / "text:<block id>" -> its step (sub-agent calls included)
      this.rids = new Map();      // permission question id -> the step it asks about
      this.waiting = new Map();   // uuid of a queued message -> its text: its turn starts when the engine takes it
      this.todos = null;          // the newest task list of the conversation (TodoWrite, older engines)
      this.todosTurn = 0;         // ... and the turn that wrote it
      this.tasks = new Map();     // the engine's task list (2.1.328: TaskCreate / TaskUpdate): id -> {id, subject, activeForm, status}
      this.tasksTurn = 0;         // ... the turn that last changed it
      this.taskOps = new Map();   // tool id -> the create / update it asked for (applied once its result says it worked)
      this.k = 0;                 // step keys (stable while the panel redraws)
      this.rev = 0;               // bumps with every change
      this.bg = new Map();        // tool id -> its step, while it runs in the background (2.1.328: sub-agents by default)
    }

    get cur() { return this.turns.length ? this.turns[this.turns.length - 1] : null; }
    get running() { const c = this.cur; return !!c && c.status === "run"; }
    get busy() { return this.running || this.bg.size > 0; }

    /* why: "" (a message of yours), "bg" (the engine answers background tasks that ended: after = their names) */
    _start(task, t, why, after) {
      const c = this.cur;
      if (c && c.status === "run") this._end(c, "stopped", t, "");     // (no end signal came for it)
      const turn = { n: (c ? c.n : 0) + 1, task: String(task || ""), why: why || "", after: after || [], t0: t, t1: 0, status: "run",
        steps: [], dropped: 0, tools: 0, ms: null, usage: null, error: "", stopped: false };
      this.turns.push(turn);
      while (this.turns.length > MAX_TURNS) this._forget(this.turns.shift());
      return turn;
    }
    _forget(turn) {
      turn.steps.forEach((s) => {
        if (s.key) { this.byId.delete(s.key); this.bg.delete(s.key); }
        (s.subs || []).forEach((x) => this.byId.delete(x.key));
      });
    }
    _end(turn, status, t, error) {
      turn.status = status;
      turn.t1 = t;
      if (error) turn.error = String(error);
      const cut = (s) => { if (s.status === "run") s.status = "stop"; s.waiting = false; };
      turn.steps.forEach((s) => {
        // a call working in the background outlives its turn: its own end comes as a task event (or the engine goes away)
        if (s.kind === "tool" && s.bg !== "run") { cut(s); (s.subs || []).forEach(cut); }
        if (s.kind === "text") s.done = true;
      });
    }
    /* the engine went away: what it ran in the background went with it */
    _lose(t) {
      if (!this.bg.size) return false;
      this.bg.forEach((s) => {
        s.bg = "lost";
        s.status = "stop";
        s.dur = s.t0 ? Math.max(0, t - s.t0) : null;
        (s.subs || []).forEach((x) => { if (x.status === "run") x.status = "stop"; x.waiting = false; });
      });
      this.bg.clear();
      return true;
    }
    /* the turn an event belongs to: the running one; events with no message of their own (a log that starts half-way)
     * get a turn of their own */
    _turn(t) { const c = this.cur; return c && c.status === "run" ? c : this._start("", t); }
    _push(turn, step) {
      step.k = ++this.k;
      turn.steps.push(step);
      if (turn.steps.length > MAX_STEPS) {
        const old = turn.steps.shift();
        turn.dropped++;
        if (old.key) this.byId.delete(old.key);
      }
      return step;
    }

    _text(ev, t) {
      const turn = this._turn(t);
      const key = "text:" + ev.id;
      let s = this.byId.get(key);
      if (!s) {
        const last = turn.steps[turn.steps.length - 1];
        if (ev.type === "text" && last && last.kind === "text" && !last.done) s = last;      // the final text of a streamed block
        else s = this._push(turn, { kind: "text", key, head: "", tail: "", len: 0, t, done: false });
        this.byId.set(key, s);
      }
      if (ev.type === "text_delta") {
        const d = String(ev.text || "");
        s.len += d.length;
        if (s.head.length < 240) s.head += d.slice(0, 240 - s.head.length);
        s.tail = (s.tail + d).slice(-240);
      } else if (ev.type === "text") {
        const all = String(ev.text || "");
        s.len = all.length;
        s.head = all.slice(0, 240);
        s.tail = all.slice(-240);
        s.done = true;
        s.aborted = !!ev.aborted;
      }
    }

    _tool(ev, t) {
      const parent = ev.parent ? this.byId.get(ev.parent) : null;
      if (parent && parent.kind === "tool") {                         // a sub-agent's own call
        const s = { kind: "tool", key: ev.id, id: ev.id, name: ev.name, input: ev.input || {}, t0: t, status: "run", dur: null, sub: true };
        parent.subs = parent.subs || [];
        parent.subs.push(s);
        parent.subN = (parent.subN || 0) + 1;
        if (parent.subs.length > MAX_SUBS) this.byId.delete(parent.subs.shift().key);
        this.byId.set(ev.id, s);
        return;
      }
      const turn = this._turn(t);
      turn.tools++;
      const s = this._push(turn, { kind: "tool", key: ev.id, id: ev.id, name: ev.name, input: ev.input || {}, t0: t, status: "run", dur: null,
        agent: !!AGENT[ev.name] });
      this.byId.set(ev.id, s);
      const inp = ev.input || {};
      if (ev.name === "TodoWrite" && Array.isArray(inp.todos)) this.taskOps.set(ev.id, { op: "todo", todos: inp.todos });
      else if (ev.name === "TaskCreate") this.taskOps.set(ev.id, { op: "create", subject: String(inp.subject || ""), activeForm: String(inp.activeForm || "") });
      else if (ev.name === "TaskUpdate" && inp.taskId != null) this.taskOps.set(ev.id, { op: "update", id: String(inp.taskId), status: inp.status,
        subject: inp.subject, activeForm: inp.activeForm });
    }

    /* the engine's own task list: "Task #3 created successfully: ..." gives the id; an update applies when it worked */
    _taskResult(ev) {
      const op = this.taskOps.get(ev.id);
      if (!op) return;
      this.taskOps.delete(ev.id);
      if (!ev.ok) return;
      const c = this.cur;
      if (op.op === "todo") { this.todos = op.todos; this.todosTurn = c ? c.n : 0; return; }
      if (op.op === "create") {
        const m = /Task #(\S+?) created/.exec(String((ev.out && ev.out.text) || ""));
        if (!m) return;
        this.tasks.set(m[1], { id: m[1], subject: op.subject, activeForm: op.activeForm, status: "pending" });
      } else {
        const t = this.tasks.get(op.id);
        if (!t) return;
        if (op.status === "deleted") this.tasks.delete(op.id);
        else {
          if (op.status) t.status = String(op.status);
          if (op.subject) t.subject = String(op.subject);
          if (op.activeForm) t.activeForm = String(op.activeForm);
        }
      }
      this.tasksTurn = c ? c.n : 0;
    }

    /* one display event (PROTOCOL.md 14); false when it changes nothing here */
    on(ev) {
      const t = ev.t || Date.now();
      switch (ev.type) {
        case "user":
          if (!ev.queued) this._start(ev.text, t);
          else if (ev.uuid) this.waiting.set(ev.uuid, String(ev.text || ""));
          else return false;
          break;
        case "queue":
          /* only a message we saw waiting starts a turn here: one sent while the engine was starting is "queued" for the engine
           * too, but its turn already runs (its user event was not marked queued) */
          if (!this.waiting.has(ev.uuid)) return false;
          if (ev.state === "started") this._start(this.waiting.get(ev.uuid), t);
          this.waiting.delete(ev.uuid);
          break;
        case "thinking":
          if (ev.parent) return false;
          this._push(this._turn(t), { kind: "think", text: String(ev.text || ""), t });
          break;
        case "text_start":
        case "text_delta":
        case "text":
          if (ev.parent) return false;
          this._text(ev, t);
          break;
        case "tool": this._tool(ev, t); break;
        case "tool_result": {
          const s = this.byId.get(ev.id);
          if (!s || s.kind !== "tool") return false;
          s.waiting = false;
          this._taskResult(ev);
          if (s.bg === "run" && ev.ok) break;        // "started in the background": it is not done yet
          if (s.bg === "run") { s.bg = ""; this.bg.delete(s.key); }
          const o = ev.out || {};
          s.status = s.denied || (ev.perm && ev.perm.decision === "deny") ? "denied" : o.kind === "bash" && o.interrupted ? "stop" : ev.ok ? "ok" : "err";
          s.dur = ev.t && s.t0 ? Math.max(0, ev.t - s.t0) : ev.dur_ms != null ? ev.dur_ms : null;
          if (o.background && ev.ok && s.bg !== "done") { s.bg = "run"; s.status = "run"; s.dur = null; this.bg.set(s.key, s); }
          break;
        }
        case "task": {
          // a call that goes on in the background (task_started comes before its "started" result) and its end
          const s = ev.tool_id ? this.byId.get(ev.tool_id) : null;
          if (!s || s.kind !== "tool" || s.sub) return false;
          if (ev.status === "running") {
            if (!ev.background || s.bg) return false;
            s.bg = "run";
            s.status = "run";
            s.dur = null;
            this.bg.set(s.key, s);
            break;
          }
          if (s.bg !== "run") return false;
          this.bg.delete(s.key);
          s.bg = "done";
          s.status = ev.status === "completed" ? "ok" : /^(killed|stopped|cancell?ed)$/.test(ev.status || "") ? "stop" : "err";
          s.dur = s.t0 ? Math.max(0, t - s.t0) : null;
          (s.subs || []).forEach((x) => { if (x.status === "run") x.status = "stop"; });
          break;
        }
        case "auto_turn":
          this._start("", t, "bg", Array.isArray(ev.after) ? ev.after.map(String) : []);
          break;
        case "auto": {
          const s = this.byId.get(ev.tool_id);
          if (!s) return false;
          s.auto = { decision: ev.decision, reason: ev.reason || "", mode: ev.mode || "" };
          if (ev.decision === "deny") { s.denied = true; s.status = "denied"; }
          break;
        }
        case "ask": {
          const s = this.byId.get(ev.tool_id);
          if (!s) return false;
          s.waiting = true;
          s.asked = { level: (ev.verdict && ev.verdict.level) || "", interactive: !!ev.interactive };
          this.rids.set(ev.rid, s);
          break;
        }
        case "ask_done": {
          const s = this.rids.get(ev.rid) || this.byId.get(ev.tool_id);
          this.rids.delete(ev.rid);
          if (!s) return false;
          s.waiting = false;
          s.answer = ev.decision;
          if (ev.decision === "deny") { s.denied = true; s.status = "denied"; } else s.t0 = t;    // its run time starts at the yes
          break;
        }
        case "ask_cancel": {
          const s = this.rids.get(ev.rid);
          this.rids.delete(ev.rid);
          if (!s) return false;
          s.waiting = false;
          break;
        }
        case "backup": { const s = this.byId.get(ev.tool_id); if (!s) return false; s.backup = ev.files || 0; break; }
        case "undo": { const s = this.byId.get(ev.tool_id); if (!s) return false; s.undone = true; break; }
        case "notice": {
          const c = this.cur;
          if (ev.crash) {
            const lost = this._lose(t);
            if (c && c.status === "run") this._end(c, "error", t, ev.text || "引擎意外退出");
            else if (!lost) return false;
            break;
          }
          if (!c || c.status !== "run") return false;
          if (/^已停止/.test(ev.text || "")) { c.stopped = true; break; }
          if (ev.level !== "warn" && ev.level !== "err" && ev.level !== "error") return false;
          this._push(c, { kind: "note", level: ev.level === "warn" ? "warn" : "err", text: String(ev.text || ""), t });
          break;
        }
        case "done": {
          const c = this.cur;
          if (!c || c.status !== "run") return false;
          c.ms = ev.ms != null ? ev.ms : null;
          c.usage = ev.usage || null;
          this._end(c, c.stopped ? "stopped" : ev.ok === false ? "error" : "done", t, ev.ok === false ? ev.error || ev.reason || "" : "");
          break;
        }
        case "error": {
          const c = this.cur;
          const lost = this._lose(t);                // the engine stopped
          if (c && c.status === "run") this._end(c, "error", t, ev.text || "出错了");
          else if (!lost) return false;
          break;
        }
        case "state": {
          // closed, or a new engine starting (a restart): the old one's background work is gone
          if (ev.state !== "closed" && ev.state !== "starting") return false;
          const lost = this._lose(t);
          const c = this.cur;
          if (ev.state === "closed" && c && c.status === "run") this._end(c, "error", t, c.error || "引擎停止了");
          else if (!lost) return false;
          break;
        }
        default: return false;
      }
      this.rev++;
      return true;
    }

    /* what the running turn does this moment: {kind: wait | agent | tool | write | think, step} or null */
    phase() {
      const c = this.cur;
      if (!c || c.status !== "run") return null;
      const st = c.steps;
      for (let i = st.length - 1; i >= 0; i--) if (st[i].kind === "tool" && st[i].waiting) return { kind: "wait", step: st[i] };
      for (let i = st.length - 1; i >= 0; i--) {
        const s = st[i];
        if (s.kind === "tool" && s.status === "run" && s.bg !== "run") return { kind: s.agent ? "agent" : "tool", step: s };
      }
      const last = st[st.length - 1];
      if (last && last.kind === "text" && !last.done) return { kind: "write", step: last };
      return { kind: "think", step: null };
    }

    /* the task list as progress - unless it is a finished list of an earlier turn (that says nothing about this one) */
    todoProgress() {
      const fromTasks = this.tasks.size > 0;
      const l = fromTasks ? Array.from(this.tasks.values()).map((x) => ({ content: x.subject, activeForm: x.activeForm, status: x.status }))
        : Array.isArray(this.todos) ? this.todos.filter((x) => x && typeof x === "object") : [];
      if (!l.length) return null;
      const c = this.cur;
      const done = l.filter((x) => x.status === "completed").length;
      if (done === l.length && !(c && (fromTasks ? this.tasksTurn : this.todosTurn) === c.n)) return null;
      const now = l.find((x) => x.status === "in_progress");
      return { list: l, done, total: l.length, now: now ? oneLine(now.activeForm || now.content) : "" };
    }
  }

  /* ---------- drawing ---------- */
  function clock(ms) {
    const s = Math.max(0, Math.round((ms || 0) / 1000));
    const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
    return (hh ? hh + ":" + String(mm).padStart(2, "0") : String(mm)) + ":" + String(ss).padStart(2, "0");
  }
  const secs = (ms) => (ms < 60000 ? (ms / 1000).toFixed(1) + " 秒" : clock(ms));

  function plain(s, cwd) {
    const d = CF.views.describe(s.name, s.input, cwd);
    const tmp = document.createElement("span");
    tmp.innerHTML = d.main;
    return (d.verb + " " + oneLine(tmp.textContent)).trim();
  }
  const dotKind = (s) => (s.waiting ? "wait" : { run: "run", ok: "ok", err: "err", denied: "err", stop: "stop" }[s.status] || "run");
  const dot = (kind) => h("i", { class: "act-dot " + kind });

  function statusEl(s) {
    if (s.waiting) return h("span", { class: "act-r wait", text: s.asked && s.asked.interactive ? "等你回答" : "等你确认" });
    if (s.bg === "run") return h("span", { class: "act-r bg", title: "在后台运行：做完后引擎会通知模型" }, h("span", { text: "后台" }), h("span", { class: "spin" }));
    if (s.bg === "lost") return h("span", { class: "act-r", text: "没做完（引擎停了）" });
    if (s.bg === "done" && s.status === "ok") return h("span", { class: "act-r", text: "后台 · " + (s.dur != null ? CF.fmtDur(s.dur) : "完成") });
    if (s.status === "run") return h("span", { class: "act-r" }, h("span", { class: "spin" }));
    if (s.status === "denied") return h("span", { class: "act-r err", text: "已拒绝" });
    if (s.status === "stop") return h("span", { class: "act-r", text: "已中断" });
    if (s.status === "err") return h("span", { class: "act-r err", text: "失败" + (s.dur != null ? " · " + CF.fmtDur(s.dur) : "") });
    return h("span", { class: "act-r", text: s.dur != null ? CF.fmtDur(s.dur) : "完成" });
  }

  /* what a finished turn cost: tool calls, time, tokens (without the state word) */
  function facts(t) {
    const bits = [];
    if (t.tools) bits.push(t.tools + " 次工具调用");
    const ms = t.ms != null ? t.ms : t.t1 ? t.t1 - t.t0 : null;
    if (ms != null) bits.push(secs(ms));
    const u = t.usage || {};
    if (u.input || u.output) bits.push(CF.fmtNum(u.input) + " 输入 / " + CF.fmtNum(u.output) + " 输出 tokens");
    return bits;
  }
  const summary = (t) => [ST[t.status]].concat(facts(t)).join(" · ");

  function section(title, extra, body) {
    return h("div", { class: "act-sec" }, h("div", { class: "act-sec-h" }, h("span", { text: title }), extra ? h("span", { class: "act-sec-x", text: extra }) : null), body);
  }

  function phaseEl(ph, cwd) {
    let text;
    if (ph.kind === "wait") text = (ph.step.asked && ph.step.asked.interactive ? "等你回答：" : "等你确认：") + plain(ph.step, cwd);
    else if (ph.kind === "agent") {
      const i = ph.step.input || {};
      const subs = ph.step.subs || [];
      const last = subs[subs.length - 1];
      text = "子代理在工作：" + trunc(oneLine(i.description || i.subagent_type || "子任务"), 50) + (last ? " · " + (last.status === "run" ? "正在" : "刚才") + plain(last, cwd) : "");
    } else if (ph.kind === "tool") text = "正在" + plain(ph.step, cwd);
    else if (ph.kind === "write") text = "正在写回答…";
    else text = "正在思考…";
    return h("div", { class: "act-now" + (ph.kind === "wait" ? " wait" : "") }, ph.kind === "wait" ? CF.iconEl("help") : h("span", { class: "spin" }),
      h("span", { text: trunc(text, 160), title: text }));
  }

  /* a turn that no message of yours started */
  function turnWhy(t) {
    if (t.why === "bg") {
      const a = (t.after || []).filter(Boolean);
      return "后台任务做完了，模型接着回应" + (a.length ? "：" + a.map((x) => "「" + trunc(oneLine(x), 40) + "」").join("") : "");
    }
    return "（这一轮不是由新消息开始的）";
  }
  const bgName = (s, cwd) => (s.agent ? "子代理「" + trunc(oneLine((s.input || {}).description || (s.input || {}).subagent_type || "子任务"), 40) + "」"
    : trunc(plain(s, cwd), 60));

  /* the card on top: state, time, the task, what it does now, the progress bar */
  function headCard(act, c, cwd) {
    const run = c.status === "run";
    const el = h("div", { class: "act-card " + c.status });
    const end = run ? Date.now() : c.t1 || c.t0;
    el.append(h("div", { class: "act-top" },
      h("span", { class: "act-st" }, dot(run ? "run" : c.status === "done" ? "ok" : c.status === "stopped" ? "stop" : "err"), h("span", { text: ST[c.status] })),
      h("span", { class: "act-el", "data-t0": run ? String(c.t0) : null, text: clock(end - c.t0), title: run ? "已经用了多久" : "这一轮用了多久" }),
      h("span", { class: "grow" }),
      h("span", { class: "act-n", text: "第 " + c.n + " 轮" })));
    el.append(h("div", { class: "act-task" + (c.task ? "" : " none"), text: c.task ? c.task : turnWhy(c), title: c.task || "" }));
    const ph = act.phase();
    if (ph) el.append(phaseEl(ph, cwd));
    const bgs = Array.from(act.bg.values());
    if (bgs.length) {
      const names = bgs.map((s) => bgName(s, cwd)).join("、");
      el.append(h("div", { class: "act-now bg", title: "做完后引擎会通知模型，模型会接着回应（这期间可以继续发消息）" }, h("span", { class: "spin" }),
        h("span", { text: trunc("后台还在跑 " + bgs.length + " 个：" + names, 160) })));
    }
    const tp = act.todoProgress();
    const fill = h("i");
    const bar = h("div", { class: "act-bar " + c.status, role: "progressbar", "aria-label": "进度" }, fill);
    let label;
    if (tp) {
      // the bar follows the model's own list, also after the turn: a turn can end with items still open
      const pct = Math.round((tp.done / tp.total) * 100);
      fill.style.width = pct + "%";
      bar.setAttribute("aria-valuenow", String(pct));
      const bits = [tp.done + " / " + tp.total + " 项完成"];
      if (run) { if (tp.now) bits.push(/^正在/.test(tp.now) ? tp.now : "正在：" + tp.now); }
      else bits.push(...(tp.done < tp.total ? ["还有 " + (tp.total - tp.done) + " 项没做"] : []), ...facts(c));
      label = bits.join(" · ");
    } else if (run) {
      bar.classList.add("ind");
      label = c.tools ? "已经做了 " + c.tools + " 步（没有任务清单，估计不了还剩多少）" : "刚开始";
    } else {
      fill.style.width = "100%";
      label = facts(c).join(" · ") || ST[c.status];
    }
    el.append(bar, h("div", { class: "act-bar-l", text: label }));
    if (c.error && !run) el.append(h("div", { class: "act-err", text: trunc(c.error, 300), title: c.error }));
    return el;
  }

  function stepEl(s, o) {
    if (s.kind === "think") {
      const open = o.open.has("k" + s.k);
      const line = h("button", { class: "act-step think" + (open ? " open" : ""), type: "button", "aria-expanded": String(open) },
        dot("think"), h("span", { class: "act-l", text: "思考" }), h("span", { class: "act-d", text: trunc(oneLine(s.text), 90) }), CF.iconEl("chev", "chev"));
      line.addEventListener("click", () => o.toggle("k" + s.k));
      return open ? h("div", {}, line, h("div", { class: "act-think", text: s.text })) : line;
    }
    if (s.kind === "text") {
      const d = s.done ? oneLine(s.head) : "…" + oneLine(s.tail).slice(-70);
      return h("div", { class: "act-step text" }, dot(s.done ? "ok" : "run"), h("span", { class: "act-l", text: "回答" }),
        h("span", { class: "act-d", text: trunc(d, 90) }), h("span", { class: "act-r", text: s.aborted ? "被中断" : s.done ? CF.fmtNum(s.len) + " 字" : "" }));
    }
    if (s.kind === "note") return h("div", { class: "act-step note " + s.level }, dot(s.level === "warn" ? "warn" : "err"), h("span", { class: "act-d", text: trunc(s.text, 200), title: s.text }));
    const d = CF.views.describe(s.name, s.input, o.cwd);
    const line = h("button", { class: "act-step tool" + (s.waiting ? " waiting" : ""), type: "button", title: "在对话里找到这一步" },
      dot(dotKind(s)), CF.iconEl(d.icon, "act-ic"), h("span", { class: "act-l", text: d.verb }), h("span", { class: "act-d", html: d.main }),
      s.auto ? h("span", { class: "auto-tag", text: s.auto.decision === "deny" ? "自动拒绝" : "自动", title: s.auto.reason || "" }) : null,
      s.agent ? h("span", { class: "act-x", text: (s.subN || 0) + " 次调用" }) : null,
      statusEl(s));
    line.addEventListener("click", () => o.jump(s.id));
    return line;
  }

  function timeline(turn, o) {
    const box = h("div", { class: "act-tl" });
    if (turn.dropped) box.append(h("div", { class: "act-none", text: "更早的 " + turn.dropped + " 步没有留在这里（对话里都有）" }));
    if (!turn.steps.length) box.append(h("div", { class: "act-none", text: turn.status === "run" ? "等模型开始…" : "这一轮没有记录到步骤" }));
    turn.steps.forEach((s) => box.append(stepEl(s, o)));
    return box;
  }

  function agentEl(s, o) {
    const i = s.input || {};
    const key = "a" + s.id;
    const open = o.open.has(key);
    const head = h("button", { class: "act-agent-h", type: "button", "aria-expanded": String(open) }, CF.iconEl("chev", "chev"), dot(dotKind(s)),
      h("span", { class: "act-l", text: trunc(oneLine(i.description || i.subagent_type || "子任务"), 60) }),
      i.subagent_type ? h("span", { class: "act-kind", text: i.subagent_type }) : null,
      h("span", { class: "act-x", text: (s.subN || 0) + " 次调用" }), statusEl(s));
    head.addEventListener("click", () => o.toggle(key));
    const el = h("div", { class: "act-agent" + (open ? " open" : "") }, head);
    const subs = s.subs || [];
    if (open) {
      const body = h("div", { class: "act-subs" });
      if ((s.subN || 0) > subs.length) body.append(h("div", { class: "act-none", text: "更早的 " + (s.subN - subs.length) + " 次调用没有留在这里" }));
      subs.forEach((x) => {
        const d = CF.views.describe(x.name, x.input, o.cwd);
        body.append(h("div", { class: "act-step sub" }, dot(dotKind(x)), CF.iconEl(d.icon, "act-ic"), h("span", { class: "act-l", text: d.verb }), h("span", { class: "act-d", html: d.main }), statusEl(x)));
      });
      if (!subs.length) body.append(h("div", { class: "act-none", text: s.status === "run" ? "还没有调用工具" : "没有调用工具" }));
      el.append(body);
    } else if (s.status === "run" && subs.length) {
      const last = subs[subs.length - 1];
      el.append(h("div", { class: "act-agent-now", text: (last.status === "run" ? "正在" : "刚才") + plain(last, o.cwd) }));
    }
    return el;
  }

  function olderEl(t, o) {
    const key = "t" + t.n;
    const open = o.open.has(key);
    const ms = t.ms != null ? t.ms : t.t1 ? t.t1 - t.t0 : null;
    const head = h("button", { class: "act-old-h", type: "button", "aria-expanded": String(open) }, CF.iconEl("chev", "chev"),
      dot(t.status === "done" ? "ok" : t.status === "stopped" ? "stop" : t.status === "error" ? "err" : "run"),
      h("span", { class: "act-l", text: "第 " + t.n + " 轮" }), h("span", { class: "act-d", text: trunc(oneLine(t.task) || turnWhy(t), 80) }),
      h("span", { class: "act-r", text: ms != null ? secs(ms) : "" }));
    head.addEventListener("click", () => o.toggle(key));
    const el = h("div", { class: "act-old" + (open ? " open" : "") }, head);
    if (open) el.append(h("div", { class: "act-old-b" }, h("div", { class: "act-sum", text: summary(t) }), timeline(t, o)));
    return el;
  }

  /* o = {cwd, open: Set of opened keys, toggle(key), jump(tool id)} */
  function activityView(act, o) {
    const root = h("div", { class: "act" });
    const c = act && act.cur;
    if (!c) {
      root.append(h("div", { class: "panel-empty", html: "还没有开始<br>发出消息后，这里实时显示它在做什么：<br>当前这一步、进度条、思考过程、每一次工具调用和子代理" }));
      return root;
    }
    root.append(headCard(act, c, o.cwd));
    const tp = act.todoProgress();
    if (tp) root.append(section("任务清单", tp.done + " / " + tp.total, CF.views.todoEl(tp.list)));
    const agents = c.steps.filter((s) => s.agent);
    act.bg.forEach((s) => { if (s.agent && !agents.includes(s)) agents.unshift(s); });     // still working for an earlier turn
    const nbg = agents.filter((s) => s.bg === "run").length;
    if (agents.length) root.append(section("子代理", agents.length + " 个" + (nbg ? "（" + nbg + " 个在后台跑）" : ""), h("div", { class: "act-agents" }, agents.map((s) => agentEl(s, o)))));
    root.append(section("过程", c.tools ? c.tools + " 次工具调用" : "", timeline(c, o)));
    const older = act.turns.slice(0, -1).reverse();
    if (older.length) root.append(section("之前的轮次", older.length + " 轮", h("div", { class: "act-older" }, older.map((t) => olderEl(t, o)))));
    return root;
  }

  /* once a second while a turn runs: the clocks move without redrawing everything */
  function activityTick(root) {
    root.querySelectorAll(".act-el[data-t0]").forEach((el) => { el.textContent = clock(Date.now() - Number(el.dataset.t0)); });
  }

  CF.Activity = Activity;
  CF.activityView = activityView;
  CF.activityTick = activityTick;
})();
