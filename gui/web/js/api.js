/* Talks to the local backend (PROTOCOL.md section 14): JSON over fetch, one Server-Sent-Events stream per open session.
 * The page was opened through the launch URL, so the HttpOnly cookie is already set; non-GET requests also need X-CCGUI. */
(function () {
  "use strict";
  const CF = window.CF;

  class ApiError extends Error {
    constructor(code, message, status) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }

  async function call(method, path, body) {
    const opt = { method, credentials: "same-origin", headers: {} };
    if (method !== "GET") {
      opt.headers["X-CCGUI"] = "1";
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body || {});
    }
    let r;
    try {
      r = await fetch(path, opt);
    } catch (e) {
      throw new ApiError("network", "连不上本地后端（它可能已经退出）", 0);
    }
    let js = null;
    try { js = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) {
      const er = (js && js.error) || {};
      throw new ApiError(er.code || "http_" + r.status, er.message || "请求失败（" + r.status + "）", r.status);
    }
    return js;
  }

  /* A POST whose body carries its own idempotency key (client_id / request_id) or is idempotent by nature (answers, undo,
   * withdraw, reconnect): when the backend could not be reached at all, try exactly once more with the SAME body - the backend
   * returns the first result instead of doing it twice. Never more than that: a backend that is really gone is reported. */
  async function postRetry(path, body) {
    try { return await call("POST", path, body); }
    catch (e) {
      if (e.code !== "network") throw e;
      await CF.sleep(900);
      return call("POST", path, body);
    }
  }

  CF.ApiError = ApiError;
  CF.api = { get: (p) => call("GET", p), post: (p, b) => call("POST", p, b), postRetry, del: (p) => call("DELETE", p) };

  /* Event stream of one session. The browser's EventSource reconnects by itself and sends Last-Event-ID, so a dropped
   * connection continues exactly where it stopped. We close it ourselves when the session has ended (the server hangs up
   * after "closed", which EventSource would otherwise treat as a drop and retry forever).
   * handlers: open(), event(ev), lost() = connection dropped, retrying, fatal() = the browser gave up. */
  CF.openStream = function (sid, after, handlers) {
    let closed = false;
    const es = new EventSource("/api/sessions/" + sid + "/events" + (after ? "?after=" + after : ""));
    es.onopen = () => { if (!closed && handlers.open) handlers.open(); };
    es.onmessage = (m) => {
      if (closed) return;
      let ev = null;
      try { ev = JSON.parse(m.data); } catch (e) { return; }
      if (ev && typeof ev === "object") handlers.event(ev);
    };
    es.onerror = () => {
      if (closed) return;
      if (es.readyState === 2) { closed = true; if (handlers.fatal) handlers.fatal(); }       // HTTP error: no retry by the browser
      else if (handlers.lost) handlers.lost();
    };
    return { close() { closed = true; es.close(); } };
  };
})();
