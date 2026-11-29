// recorder.mjs - records cc-free's user manual: drives ONE cc-free window through Chrome's DevTools protocol (clicks,
// typing, screenshots, screencast frames) and shows a demo pointer in the page while it does. Nothing is installed:
// Node 22+ (built-in WebSocket / fetch) and ffmpeg for the videos (docs/manual/tools/make_video.sh).
//
//   node docs/manual/tools/recorder.mjs <devtools port> <control port> <out dir>
//
// It then waits for steps on http://127.0.0.1:<control port>/ : POST a piece of async JavaScript, which runs with the
// helpers below in scope (click, type, key, shot, rec, stop, waitText, ...) and answers with its result as JSON.
// Only for recording: the window it drives is a separate cc-free window on a throw-away browser profile.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";

const [devPort, ctlPort, outDir] = [process.argv[2] || "9333", process.argv[3] || "9444", process.argv[4] || "out"];
fs.mkdirSync(path.join(outDir, "img"), { recursive: true });
fs.mkdirSync(path.join(outDir, "frames"), { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, nextId = 1;
const waiting = new Map();
const listeners = [];

async function connect() {
  for (let i = 0; i < 60; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${devPort}/json/list`)).json();
      const page = list.find((t) => t.type === "page" && /127\.0\.0\.1/.test(t.url));
      if (page) {
        ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
        ws.onmessage = (m) => {
          const d = JSON.parse(m.data);
          if (d.id && waiting.has(d.id)) { const w = waiting.get(d.id); waiting.delete(d.id); d.error ? w.rej(new Error(d.error.message)) : w.res(d.result); }
          else if (d.method) listeners.forEach((f) => f(d));
        };
        return;
      }
    } catch { /* not up yet */ }
    await sleep(500);
  }
  throw new Error("no cc-free page on the DevTools port");
}

function cdp(method, params = {}) {
  const id = nextId++;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((res, rej) => waiting.set(id, { res, rej }));
}

async function js(expr) {
  const r = await cdp("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
}

// ---- the demo pointer (drawn in the page, so it is in every frame; hidden for still screenshots) --------------------
const POINTER = `(() => {
  if (document.getElementById("demoPtr")) return;
  const d = document.createElement("div");
  d.id = "demoPtr";
  d.innerHTML = '<svg width="26" height="26" viewBox="0 0 24 24"><path d="M4 2l15 9.5-6.6 1.3 3.9 7.4-2.6 1.4-3.9-7.4L5 18.5z" fill="#111" stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>';
  Object.assign(d.style, { position: "fixed", left: "-40px", top: "-40px", zIndex: 2147483647, pointerEvents: "none",
    transition: "left .45s cubic-bezier(.3,.7,.3,1), top .45s cubic-bezier(.3,.7,.3,1)", filter: "drop-shadow(0 1px 2px rgba(0,0,0,.35))" });
  const r = document.createElement("div");
  r.id = "demoRipple";
  Object.assign(r.style, { position: "fixed", width: "34px", height: "34px", marginLeft: "-17px", marginTop: "-17px",
    borderRadius: "50%", background: "rgba(193,95,60,.35)", zIndex: 2147483646, pointerEvents: "none", opacity: 0,
    transform: "scale(.3)", transition: "opacity .35s, transform .35s" });
  document.documentElement.append(r, d);
})()`;

async function pointerTo(x, y) {
  await js(POINTER);
  await js(`(() => { const d = document.getElementById("demoPtr"); d.style.display = ""; d.style.left = "${x - 4}px"; d.style.top = "${y - 2}px"; })()`);
  await sleep(520);
}

async function ripple(x, y) {
  await js(`(() => { const r = document.getElementById("demoRipple"); r.style.left = "${x}px"; r.style.top = "${y}px";
    r.style.transition = "none"; r.style.opacity = 1; r.style.transform = "scale(.3)"; void r.offsetWidth;
    r.style.transition = "opacity .45s, transform .45s"; r.style.opacity = 0; r.style.transform = "scale(1.4)"; })()`);
}

// where an element is: a CSS selector, or {text: "...", within: "selector"} for the smallest visible element whose
// text / aria-label / title / placeholder contains the text
async function locate(target) {
  const t = typeof target === "string" ? { sel: target } : target;
  const r = await js(`(() => {
    const T = ${JSON.stringify(t)};
    const vis = (e) => { const b = e.getBoundingClientRect(); const s = getComputedStyle(e);
      return b.width > 0 && b.height > 0 && s.visibility !== "hidden" && s.display !== "none" && b.bottom > 0 && b.top < innerHeight; };
    let els;
    if (T.sel) els = [...document.querySelectorAll(T.sel)].filter(vis);
    else {
      const root = T.within ? document.querySelector(T.within) : document;
      if (!root) return null;
      const want = T.text;
      els = [...root.querySelectorAll("button, a, [role=button], [role=menuitem], [role=tab], [role=option], label, li, summary, input, textarea, select, span, div, h1, h2, h3, p")]
        .filter((e) => vis(e) && ((T.exact ? (e.textContent || "").trim() === want : (e.textContent || "").includes(want))
          || (e.getAttribute("aria-label") || "").includes(want) || (e.title || "").includes(want) || (e.placeholder || "").includes(want)));
      els.sort((a, b) => (a.textContent || "").length - (b.textContent || "").length);
      const clickable = els.find((e) => e.closest("button, a, [role=button], [role=menuitem], [role=tab], [role=option], label, summary, input, textarea, select"));
      if (clickable) els = [clickable.closest("button, a, [role=button], [role=menuitem], [role=tab], [role=option], label, summary, input, textarea, select") || clickable];
    }
    const e = els[T.nth || 0];
    if (!e) return null;
    e.scrollIntoView({ block: "nearest" });
    const b = e.getBoundingClientRect();
    return { x: Math.round(b.left + b.width / 2), y: Math.round(b.top + b.height / 2), w: b.width, h: b.height,
             tag: e.tagName, text: (e.textContent || e.getAttribute("aria-label") || "").trim().slice(0, 60) };
  })()`);
  if (!r) throw new Error("not found: " + JSON.stringify(target));
  return r;
}

async function click(target, opt = {}) {
  const p = typeof target === "object" && "x" in target && !("text" in target) ? target : await locate(target);
  await pointerTo(p.x, p.y);
  await ripple(p.x, p.y);
  for (const type of ["mousePressed", "mouseReleased"])
    await cdp("Input.dispatchMouseEvent", { type, x: p.x, y: p.y, button: opt.button || "left", clickCount: 1 });
  await sleep(opt.after ?? 500);
  return p;
}

async function hover(target) {
  const p = await locate(target);
  await pointerTo(p.x, p.y);
  await cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: p.x, y: p.y });
  await sleep(300);
  return p;
}

async function type(text, opt = {}) {
  if (opt.into) await click(opt.into, { after: 250 });
  for (const ch of text) {
    if (ch === "\n") await key("Enter", { shift: true });
    else await cdp("Input.insertText", { text: ch });
    await sleep(opt.delay ?? 45);
  }
  await sleep(300);
}

const KEYS = { Enter: 13, Escape: 27, Tab: 9, Backspace: 8, ArrowDown: 40, ArrowUp: 38, Space: 32 };
async function key(name, opt = {}) {
  const mods = (opt.shift ? 8 : 0) | (opt.ctrl ? 2 : 0) | (opt.alt ? 1 : 0) | (opt.meta ? 4 : 0);
  const base = { key: name, code: name, windowsVirtualKeyCode: KEYS[name] || 0, nativeVirtualKeyCode: KEYS[name] || 0, modifiers: mods };
  await cdp("Input.dispatchKeyEvent", { type: "keyDown", ...base, ...(name === "Enter" && !mods ? { text: "\r" } : {}) });
  await cdp("Input.dispatchKeyEvent", { type: "keyUp", ...base });
  await sleep(opt.after ?? 300);
}

async function waitText(text, ms = 60000, within = "body") {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await js(`(document.querySelector(${JSON.stringify(within)})?.innerText || "").includes(${JSON.stringify(text)})`)) return true;
    await sleep(400);
  }
  throw new Error("timed out waiting for: " + text);
}

async function waitGone(text, ms = 120000, within = "body") {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (!(await js(`(document.querySelector(${JSON.stringify(within)})?.innerText || "").includes(${JSON.stringify(text)})`))) return true;
    await sleep(500);
  }
  throw new Error("still there: " + text);
}

async function shot(name, opt = {}) {
  await js(`(() => { const d = document.getElementById("demoPtr"); if (d) d.style.display = ${opt.pointer ? '""' : '"none"'}; })()`);
  await sleep(150);
  const params = { format: "png", captureBeyondViewport: false };
  if (opt.clip) params.clip = { ...(await clipOf(opt.clip)), scale: 1 };
  const r = await cdp("Page.captureScreenshot", params);
  const file = path.join(outDir, "img", name + ".png");
  fs.writeFileSync(file, Buffer.from(r.data, "base64"));
  await js(`(() => { const d = document.getElementById("demoPtr"); if (d) d.style.display = ""; })()`);
  return file;
}

async function clipOf(target) {
  const r = await js(`(() => { const e = document.querySelector(${JSON.stringify(target)}); if (!e) return null;
    const b = e.getBoundingClientRect(); return { x: Math.max(0, b.left - 8), y: Math.max(0, b.top - 8), width: b.width + 16, height: b.height + 16 }; })()`);
  if (!r) throw new Error("no clip target " + target);
  return r;
}

// ---- screencast: every frame Chrome paints, with its time, for make_video.sh --------------------------------------
let recName = null, recFrames = [];
listeners.push(async (d) => {
  if (d.method !== "Page.screencastFrame") return;
  cdp("Page.screencastFrameAck", { sessionId: d.params.sessionId }).catch(() => {});
  if (!recName) return;
  const n = recFrames.length;
  const file = path.join(outDir, "frames", recName, String(n).padStart(5, "0") + ".jpg");
  fs.writeFileSync(file, Buffer.from(d.params.data, "base64"));
  recFrames.push({ file, t: d.params.metadata.timestamp });
});

async function rec(name) {
  recName = name; recFrames = [];
  const dir = path.join(outDir, "frames", name);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  await js(POINTER);
  await cdp("Page.startScreencast", { format: "jpeg", quality: 88, maxWidth: 2560, maxHeight: 1720, everyNthFrame: 1 });
  await sleep(600);
  return dir;
}

async function stop(hold = 1200) {
  await sleep(hold);
  await cdp("Page.stopScreencast");
  const name = recName;
  recName = null;
  // ffmpeg concat list: each frame shown until the next one (the last one for `hold`)
  const lines = [];
  recFrames.forEach((f, i) => {
    const next = recFrames[i + 1];
    const dur = next ? Math.max(0.02, next.t - f.t) : hold / 1000;
    lines.push(`file '${path.resolve(f.file)}'`, `duration ${dur.toFixed(3)}`);
  });
  if (recFrames.length) lines.push(`file '${path.resolve(recFrames[recFrames.length - 1].file)}'`);
  const list = path.join(outDir, "frames", name + ".txt");
  fs.writeFileSync(list, lines.join("\n") + "\n");
  return { name, frames: recFrames.length, list };
}

const text = (sel = "body") => js(`document.querySelector(${JSON.stringify(sel)})?.innerText || ""`);
const scope = { cdp, js, sleep, click, hover, type, key, waitText, waitGone, shot, rec, stop, locate, text, pointerTo };

await connect();
await cdp("Page.enable");
await cdp("Runtime.enable");
await cdp("Page.setBypassCSP", { enabled: true });           // the demo pointer is a small inline element
await cdp("Page.addScriptToEvaluateOnNewDocument", { source: POINTER.replace("(() => {", "addEventListener('DOMContentLoaded', () => {").replace(/\}\)\(\)$/, "})") });

http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", async () => {
    try {
      const fn = new Function(...Object.keys(scope), `return (async () => { ${body} })()`);
      const out = await fn(...Object.values(scope));
      res.end(JSON.stringify({ ok: true, out }));
    } catch (e) {
      res.end(JSON.stringify({ ok: false, error: String(e && e.message || e) }));
    }
  });
}).listen(Number(ctlPort), "127.0.0.1", () => console.log("recorder ready on", ctlPort));
