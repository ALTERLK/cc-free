/* In-page dialogs (no native alert/confirm: they cannot be styled, tested or shown beside the rest of the window).
 *   const d = CF.dialog({ title, body, actions, wide });  d.done -> Promise (the clicked action's value; null = closed another way)
 *   d.setBody(...nodes)  d.close(value)
 *   CF.confirm({ title, text, ok, danger, detail }) -> Promise<boolean>
 * actions: [{ label, value, kind: "primary" | "danger" | "" }]. Esc, the X and a click outside close with null. Classic script. */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h;
  const open = [];                                  // dialogs on screen, topmost last

  CF.dialog = function (o) {
    const prev = document.activeElement;
    let closed = false, resolve;
    const done = new Promise((r) => { resolve = r; });
    const closeBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "关闭", title: "关闭 (Esc)" }, CF.iconEl("x"));
    const body = h("div", { class: "modal-body" });
    const foot = h("div", { class: "modal-foot", hidden: !(o.actions && o.actions.length) });
    const box = h("div", { class: "modal" + (o.wide ? " wide" : ""), role: "dialog", "aria-modal": "true", "aria-label": o.title || "对话框" },
      h("div", { class: "modal-head" }, h("h2", { text: o.title || "" }), closeBtn), body, foot);
    const scrim = h("div", { class: "modal-scrim" }, box);
    const api = {
      el: box, done,
      setBody(...nodes) { body.replaceChildren(...nodes.flat().filter((n) => n != null).map((n) => (n.nodeType ? n : document.createTextNode(String(n))))); },
      close(v) {
        if (closed) return;
        closed = true;
        const i = open.indexOf(api);
        if (i >= 0) open.splice(i, 1);
        scrim.remove();
        document.removeEventListener("keydown", onKey, true);
        if (prev && prev.isConnected && prev.focus) prev.focus({ preventScroll: true });
        resolve(v === undefined ? null : v);
      },
    };
    function onKey(e) {
      if (open[open.length - 1] !== api) return;                       // only the topmost dialog listens
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); api.close(null); return; }
      if (e.key !== "Tab") return;
      const f = Array.from(box.querySelectorAll("button, input, select, textarea, a[href], [tabindex]:not([tabindex='-1'])")).filter((x) => !x.disabled && x.offsetParent !== null);
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !box.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (document.activeElement === last || !box.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
    }
    api.setBody(o.body);
    (o.actions || []).forEach((a) => {
      const b = h("button", { class: "btn" + (a.kind ? " " + a.kind : ""), type: "button", text: a.label });
      b.addEventListener("click", () => api.close(a.value === undefined ? a.label : a.value));
      foot.append(b);
    });
    closeBtn.addEventListener("click", () => api.close(null));
    scrim.addEventListener("mousedown", (e) => { if (e.target === scrim) api.close(null); });
    document.body.append(scrim);
    open.push(api);
    document.addEventListener("keydown", onKey, true);
    const first = (o.focus && box.querySelector(o.focus)) || foot.querySelector(".btn:not(.danger):not(.primary)") || foot.querySelector(".btn") || closeBtn;
    setTimeout(() => { if (!closed) first.focus({ preventScroll: true }); }, 0);          // after the scrim has been laid out
    return api;
  };

  /* A question with two buttons. The safe answer (cancel) has the focus, so a stray Enter never deletes anything. */
  CF.confirm = async function (o) {
    const body = [h("p", { class: "modal-text", text: CF.os(o.text || "") })];
    if (o.detail) body.push(h("div", { class: "modal-detail", text: CF.os(o.detail) }));
    const v = await CF.dialog({
      title: o.title || "确认", body,
      actions: [{ label: o.cancel || "取消", value: false }, { label: o.ok || "确定", value: true, kind: o.danger ? "danger" : "primary" }],
    }).done;
    return v === true;
  };

  CF.dialogOpen = () => open.length > 0;
  /* G9: a screenshot from computer control, bigger (the thumbnail the backend kept) */
  CF.showImage = (src) => CF.dialog({ title: "截图", wide: true, body: [h("img", { class: "shot-big", src, alt: "截图" })] });
})();
