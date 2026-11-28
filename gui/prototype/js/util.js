/* Shared helpers: namespace, DOM builder, icons, path/time formatting, safe storage. Classic script (works from file://). */
(function () {
  "use strict";
  const CF = (window.CF = window.CF || {});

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
    chevd: '<path d="M3.5 6l4.5 4.5L12.5 6"/>',
    check: '<path d="M3 8.5l3.2 3.2L13 4.5"/>',
    x: '<path d="M4 4l8 8M12 4l-8 8"/>',
    plus: '<path d="M8 3v10M3 8h10"/>',
    arrowup: '<path d="M8 13V3.5M3.8 7.5L8 3.3l4.2 4.2"/>',
    stop: '<rect x="4" y="4" width="8" height="8" rx="1.6" fill="currentColor" stroke="none"/>',
    play: '<path d="M5 3.4l7 4.6-7 4.6z" fill="currentColor" stroke="none"/>',
    replay: '<path d="M2.8 8a5.2 5.2 0 109.6-2.8M13 2.4v3.3H9.7"/>',
    terminal: '<path d="M2.5 4.5L6.5 8l-4 3.5M8 12h5.5"/>',
    file: '<path d="M4 2h5l3 3v8.5a.5.5 0 01-.5.5h-7a.5.5 0 01-.5-.5v-11A.5.5 0 014 2zM9 2v3h3"/>',
    fileplus: '<path d="M4 2h5l3 3v8.5a.5.5 0 01-.5.5h-7a.5.5 0 01-.5-.5v-11A.5.5 0 014 2zM9 2v3h3M8 7.6v3.8M6.1 9.5h3.8"/>',
    pencil: '<path d="M11 2.5l2.5 2.5-7.9 7.9-3.1.6.6-3.1z"/>',
    search: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2l3.3 3.3"/>',
    sidebar: '<rect x="2" y="3" width="12" height="10" rx="2"/><path d="M6 3v10"/>',
    panel: '<rect x="2" y="3" width="12" height="10" rx="2"/><path d="M10 3v10"/>',
    sun: '<circle cx="8" cy="8" r="2.6"/><path d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"/>',
    moon: '<path d="M13 9.6A5.4 5.4 0 016.4 3 5.4 5.4 0 108 13.4a5.4 5.4 0 005-3.8z"/>',
    sliders: '<path d="M2.5 5h6M11.5 5h2M2.5 11h2M7.5 11h6"/><circle cx="10" cy="5" r="1.5"/><circle cx="6" cy="11" r="1.5"/>',
    folder: '<path d="M2 4.6a1.1 1.1 0 011.1-1.1h2.7l1.4 1.5h5.7A1.1 1.1 0 0114 6.1v5.8a1.1 1.1 0 01-1.1 1.1H3.1A1.1 1.1 0 012 11.9z"/>',
    shield: '<path d="M8 1.8l5 1.9v4c0 3-2.1 5-5 6.2-2.9-1.2-5-3.2-5-6.2v-4z"/>',
    wrench: '<path d="M10.5 2.5a3.2 3.2 0 00-3 4.3L2.7 11.6a1.4 1.4 0 002 2L9.5 8.8a3.2 3.2 0 004.3-3l-2 2-1.9-.5-.5-1.9z"/>',
    globe: '<circle cx="8" cy="8" r="6"/><path d="M2 8h12M8 2c2 2 2 10 0 12M8 2c-2 2-2 10 0 12"/>',
    menu: '<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/>',
    warn: '<path d="M8 2.5l6 10.5H2z"/><path d="M8 6.8v3M8 11.5v.1"/>',
    info: '<circle cx="8" cy="8" r="6"/><path d="M8 7.2v3.6M8 5.2v.1"/>',
    logo: '<circle cx="8" cy="8" r="5.4" stroke-dasharray="24 10" transform="rotate(-55 8 8)" stroke-width="1.8"/><circle cx="8.3" cy="8" r="1.2" fill="currentColor" stroke="none"/>',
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
  };

  CF.trunc = (s, n) => { s = String(s == null ? "" : s); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
  CF.fmtDur = (ms) => (ms < 950 ? Math.round(ms) + "ms" : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + "s");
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
