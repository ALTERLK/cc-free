/* Replays normalized events into a Thread with realistic pacing (streamed text, spinners, permission waits).
 * instant=true renders a finished transcript at once. stop() cancels cleanly (the "interrupt" behaviour). Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const CANCEL = { cancel: true };

  class Player {
    constructor(thread, hooks) {
      this.t = thread;
      this.hooks = hooks || {};
      this.token = 0;
      this.active = 0;
      this.running = false;
    }

    stop() {
      if (!this.running) return;
      this.token++;
      this.running = false;
      this.active = 0;
      this.t.finalizeStopped();
      if (this.hooks.onEnd) this.hooks.onEnd(true);
    }

    async run(events, opt) {
      const o = opt || {};
      const my = ++this.token;
      this.active = my;
      this.running = !o.instant;
      let completed = false;
      try {
        await this._seq(events, o, my);
        completed = true;
      } catch (e) {
        if (e !== CANCEL) throw e;
      } finally {
        if (this.active === my) {
          this.running = false;
          this.active = 0;
          this.t.thinking(false);
          if (completed && !o.instant && this.hooks.onEnd) this.hooks.onEnd(false);
        }
      }
      return completed;
    }

    _chk(my) { if (this.token !== my) throw CANCEL; }
    async _sleep(my, ms) { await CF.sleep(ms); this._chk(my); }

    async _seq(events, o, my) {
      const t = this.t;
      let prev = events.length ? events[0].at || 0 : 0;
      for (const ev of events) {
        this._chk(my);
        const at = ev.at || 0, gap = Math.max(0, at - prev);
        prev = at;
        if (!o.instant && ev.k !== "ask") {
          const wait = Math.min(650, Math.max(40, gap * 0.3));
          if (wait > 140) t.thinking(true);
          await this._sleep(my, wait);
          t.thinking(false);
        }
        switch (ev.k) {
          case "user":
            t.user(ev.text);
            break;
          case "text":
            await this._stream(ev.text, o, my);
            break;
          case "tool":
            t.tool(ev);
            break;
          case "result":
            t.result(ev);
            break;
          case "ask":
            await this._ask(ev, o, my);
            break;
          case "done":
            t.done(ev);
            break;
          default:
            break;
        }
      }
      if (o.instant) t.scrollBottom();
    }

    async _stream(text, o, my) {
      const t = this.t;
      t.textBegin();
      if (o.instant) { t.textSet(text, false); t.textEnd(); return; }
      /* time-based reveal: a throttled timer (background tab) makes bigger jumps instead of falling behind */
      const n = text.length;
      const cps = n > 900 ? 700 : n > 400 ? 450 : 260;
      const t0 = performance.now();
      let shown = 0;
      while (shown < n) {
        await this._sleep(my, 16);
        const i = Math.min(n, Math.floor(((performance.now() - t0) / 1000) * cps) + 1);
        if (i !== shown) { shown = i; t.textSet(text.slice(0, i), true); }
      }
      t.textSet(text, false);
      t.textEnd();
    }

    async _ask(ev, o, my) {
      const t = this.t;
      const editLike = ev.name === "Write" || ev.name === "Edit";
      let d;
      if (o.instant) d = { kind: ev.recorded || "allow" };
      else if (editLike && this.hooks.mode && this.hooks.mode() === "acceptEdits") d = { kind: "allow", auto: true };
      else {
        d = await t.ask(ev);
        this._chk(my);
        if (d.kind === "cancel") throw CANCEL;
      }
      if (d.kind === "allow-edits" && this.hooks.setMode) this.hooks.setMode("acceptEdits");
      const deny = d.kind === "deny";
      if (o.instant || d.auto) t.askResolved(ev, d);
      const branch = CF.clone(ev.branches[deny ? "deny" : "allow"]);
      if (deny && d.reason) branch.forEach((b) => { if (b.k === "result") b.out = { kind: "text", text: d.reason }; });
      await this._seq(branch, o, my);
    }
  }

  CF.Player = Player;
})();
