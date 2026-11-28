#!/usr/bin/env python3
"""computer_mcp.py - G9: cc-free's own computer-control MCP server (stdio, newline-delimited JSON-RPC).

The engine starts it (pythonw, no console) when a conversation switches 电脑操控 on, and ends it when it is switched off
or the engine stops (PROTOCOL.md 22). While it runs:
  - a red bar at the top of the screen says so; Windows keeps it out of screenshots (WDA_EXCLUDEFROMCAPTURE)
  - Ctrl+Alt+Q, or the mouse pushed into the top-left corner, stops it: every later call fails with STOP_MARK, the bar
    turns grey, and cc-free's backend switches the connector off for that conversation
  - clicks, typing and keys only go to apps the user granted in this run (request_access, asked on a card every time);
    never to terminals / the registry editor / Task Manager (BLOCKED_APPS) or to cc-free's own window; never typing into
    a standard Windows password box
  - windows that look like key / password files (desktop.secret_reason: endpoint.env, .env, *.key, id_rsa, password
    managers, ...) are blacked out in every screenshot and zoom and never clicked or typed into; only ctrl+n / ctrl+t
    (a new document) may be pressed while one is in front
Screenshots are scaled to at most --max-width pixels wide; every coordinate the model gives is in screenshot pixels.

    pythonw -I -X utf8 computer_mcp.py [--max-width 1280] [--no-overlay] [--fake-desktop spec.json --fake-log actions.jsonl]
"""
import argparse
import base64
import io
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from desktop import BLOCKED_APPS, VK, FakeDesktop, app_id, parse_combo, secret_reason  # noqa: E402

STOP_MARK = "[cc-free:computer-stopped]"
VERSION = "1"
CORNER = 3                       # physical pixels: the failsafe corner
SELF_TITLES = ("cc-free",)       # cc-free's own window (and its dialogs) are never driven
NEW_DOC_KEYS = ("ctrl+n", "ctrl+t")  # the only keys allowed while a secret window is in front: open a new document / tab

INSTRUCTIONS = """cc-free computer control: you can see the user's screen and use the mouse and keyboard.
- First call list_windows to see which apps are open, then request_access with the app ids you need (e.g. ["notepad"]).
  The user approves that on a card; clicks, typing and keys only reach approved apps (the foreground window, or the window
  under the point you click). Terminals, the registry editor and Task Manager are never approved: use your own tools for
  commands.
- Call screenshot to look. Coordinates are pixels of the LAST screenshot (top-left is 0,0). After an action, take a new
  screenshot to check what happened before the next step. Use zoom to read small text.
- open_application starts an approved app. Many apps (Notepad, editors) reopen the user's previous files and tabs: read
  the window title before typing, and never type into a file the user already had open unless they asked you to. For a
  new document press ctrl+n (new window) or ctrl+t (new tab) first and check the title again.
- Windows that look like key, token or password files (titles such as endpoint.env, .env, *.key, id_rsa, credentials) and
  password managers are blacked out in screenshots and can not be clicked or typed into; only ctrl+n / ctrl+t work while
  one is in front. Do not try to read or work around them; tell the user if the task needs one.
- Never type passwords, payment card or bank data, or verification codes, and never solve CAPTCHAs: ask the user to do
  those themselves. Do not click links in emails or messages from unknown senders.
- If a tool answers that computer control was stopped, stop at once and tell the user; do not try to continue."""

TOOLS = [
    {"name": "list_windows", "description": "List the visible windows: app id, title, whether it is in front, whether it is "
     "approved, and its rectangle in screenshot pixels.", "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "screenshot", "description": "Take a screenshot of the primary screen (scaled; coordinates for the other tools "
     "are pixels of this image).", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
    {"name": "zoom", "description": "Look at a part of the last screenshot at full resolution (to read small text).",
     "inputSchema": {"type": "object", "required": ["x", "y", "width", "height"], "properties": {
         "x": {"type": "number"}, "y": {"type": "number"}, "width": {"type": "number"}, "height": {"type": "number"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "request_access", "description": "Ask the user to approve apps you need to click / type in, by app id from "
     "list_windows (e.g. notepad, mspaint, msedge). The user sees the list and your reason.",
     "inputSchema": {"type": "object", "required": ["apps", "reason"], "properties": {
         "apps": {"type": "array", "items": {"type": "string"}}, "reason": {"type": "string"}}}},
    {"name": "open_application", "description": "Start an approved app (by app id, e.g. notepad).",
     "inputSchema": {"type": "object", "required": ["app"], "properties": {"app": {"type": "string"}}}},
    {"name": "click", "description": "Click at a point (screenshot pixels).", "inputSchema": {
        "type": "object", "required": ["x", "y"], "properties": {
            "x": {"type": "number"}, "y": {"type": "number"},
            "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
            "count": {"type": "integer", "enum": [1, 2, 3], "default": 1, "description": "2 = double click"},
            "modifiers": {"type": "array", "items": {"type": "string", "enum": ["ctrl", "shift", "alt"]}}}}},
    {"name": "move", "description": "Move the mouse to a point (screenshot pixels), e.g. to show a tooltip.",
     "inputSchema": {"type": "object", "required": ["x", "y"], "properties": {"x": {"type": "number"}, "y": {"type": "number"}}}},
    {"name": "drag", "description": "Drag with the left button from one point to another (screenshot pixels).",
     "inputSchema": {"type": "object", "required": ["x1", "y1", "x2", "y2"], "properties": {
         "x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}}}},
    {"name": "scroll", "description": "Scroll at a point: direction up / down / left / right, amount in wheel notches (1-20).",
     "inputSchema": {"type": "object", "required": ["x", "y", "direction"], "properties": {
         "x": {"type": "number"}, "y": {"type": "number"}, "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "amount": {"type": "integer", "default": 3}}}},
    {"name": "type", "description": "Type text into the window in front (\\n = Enter).",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}},
    {"name": "key", "description": "Press a key or a combination, e.g. enter, ctrl+s, alt+f4, ctrl+shift+t; repeat 1-50.",
     "inputSchema": {"type": "object", "required": ["keys"], "properties": {
         "keys": {"type": "string"}, "repeat": {"type": "integer", "default": 1}}}},
    {"name": "wait", "description": "Wait 0.1-10 seconds (for a window or page to load).",
     "inputSchema": {"type": "object", "required": ["seconds"], "properties": {"seconds": {"type": "number"}}},
     "annotations": {"readOnlyHint": True}},
]
ACTIONS = ("click", "move", "drag", "scroll", "type", "key", "open_application")


class Refused(Exception):
    pass


class Computer:
    def __init__(self, desk, max_width=1280, settle=0.35):
        self.desk, self.max_width, self.settle = desk, max(320, int(max_width)), settle
        self.grants = {}                          # app id -> how the model named it
        self.stopped = None                       # why, once stopped
        self.lock = threading.Lock()

    # ---- geometry --------------------------------------------------------------------------------------------------------
    def scale(self):
        w, h = self.desk.size()
        sw = min(w, self.max_width)
        s = w / float(sw)
        return s, sw, max(1, int(round(h / s)))

    def phys(self, x, y):
        s, sw, sh = self.scale()
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            raise Refused("坐标要是数字")
        if not (0 <= x < sw and 0 <= y < sh):
            raise Refused("坐标 (%g, %g) 不在截图范围内（%d×%d）" % (x, y, sw, sh))
        px, py = int(x * s + 0.5), int(y * s + 0.5)
        if px <= CORNER and py <= CORNER:
            raise Refused("左上角是急停区，不能点那里")
        return px, py

    def shot_rect(self, r):
        s = self.scale()[0]
        return [int(v / s) for v in r] if r else None

    # ---- stop --------------------------------------------------------------------------------------------------------------
    def stop(self, why):
        with self.lock:
            first = not self.stopped
            if first:
                self.stopped = why
        if first:
            self.restore()                        # the user takes over: their input method as it was

    def restore(self):
        try:
            if hasattr(self.desk, "restore_ime"):
                self.desk.restore_ime()
        except Exception:                         # never let this break the stop
            pass

    def check(self):
        if not self.stopped:
            x, y = self.desk.cursor()
            if x <= CORNER and y <= CORNER:
                self.stop("鼠标被推到了屏幕左上角")
        if self.stopped:
            raise Refused("%s 电脑操控已停止（%s）。不要再继续操作：告诉用户已经停下，需要的话请用户在 cc-free 里重新打开电脑操控。"
                          % (STOP_MARK, self.stopped))

    # ---- who may be driven -------------------------------------------------------------------------------------------------
    def allowed(self, info, what, secret_ok=False):
        app, title = info.get("app") or "", info.get("title") or ""
        if any(t.lower() in title.lower() for t in SELF_TITLES) and app in ("msedge", "msedgewebview2", "chrome"):
            raise Refused("那是 cc-free 自己的窗口，不能%s" % what)
        why = secret_reason(info)
        if why and not secret_ok:
            raise Refused("这个窗口不能%s：%s。它在截图里已被涂黑。要新文档就先按 ctrl+n（新窗口）或 ctrl+t（新标签页）；"
                          "如果任务确实要用这个文件，请告诉用户自己处理。" % (what, why))
        if app in BLOCKED_APPS:
            raise Refused("%s（%s）不能用电脑操控%s：命令请用你自己的工具执行" % (BLOCKED_APPS[app], app, what))
        if app not in self.grants:
            raise Refused("%s「%s」还没获得授权，不能%s。先用 request_access 申请（app id：%s）" % (app or "这个窗口", title, what, app))

    def where(self):
        fg = self.desk.foreground()
        return "前台：%s「%s」" % (fg.get("app"), fg.get("title"))

    # ---- tools -------------------------------------------------------------------------------------------------------------
    def call(self, name, a):
        try:
            if name not in ("wait",):
                self.check()
            fn = getattr(self, "t_" + name, None)
            if fn is None:
                raise Refused("没有这个工具：%s" % name)
            content = fn(a or {})
            if name in ACTIONS:
                time.sleep(self.settle)
                self.check()                      # a stop during the action is reported right away
            return {"content": content}
        except Refused as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except (OSError, ValueError) as e:
            return {"content": [{"type": "text", "text": "没做成：%s" % e}], "isError": True}

    def _text(self, t):
        return [{"type": "text", "text": t}]

    def _image(self, im, quality=75):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=quality)
        return {"type": "image", "data": base64.b64encode(b.getvalue()).decode("ascii"), "mimeType": "image/jpeg"}

    def t_list_windows(self, a):
        rows = []
        for w in self.desk.windows():
            app = w.get("app")
            row = {"app": app, "title": w.get("title"), "foreground": bool(w.get("foreground")),
                   "approved": app in self.grants, "blocked": app in BLOCKED_APPS or None, "rect": self.shot_rect(w.get("rect"))}
            why = secret_reason(w)
            if why:
                row["hidden"] = why + "：截图里涂黑，不能操作"
            rows.append(row)
        return self._text(json.dumps({"windows": rows, "approved": sorted(self.grants)}, ensure_ascii=False))

    def masked_screen(self):
        """The full-resolution screen with every secret-looking window blacked out (its whole rectangle: when in doubt,
        hide more). Returns (image, notes)."""
        im = self.desk.screenshot()
        notes = []
        try:
            wins = self.desk.windows()
        except Exception:                                    # can not tell which windows are secret: show nothing
            from PIL import Image
            return Image.new("RGB", im.size, (0, 0, 0)), ["窗口列表读取失败，整张截图已涂黑"]
        from PIL import ImageDraw
        d = None
        for w in wins:
            why = secret_reason(w)
            r = w.get("rect")
            if not why or not r:
                continue
            l, t, rr, b = max(0, r[0]), max(0, r[1]), min(im.size[0], r[2]), min(im.size[1], r[3])
            if rr <= l or b <= t:
                continue
            d = d or ImageDraw.Draw(im)
            d.rectangle([l, t, rr - 1, b - 1], fill=(0, 0, 0))
            notes.append("%s「%s」" % (w.get("app"), w.get("title")))
        return im, notes

    def _mask_note(self, notes):
        return (" 已涂黑 %d 个可能含密钥 / 密码的窗口：%s（不要试图读取或操作它们）。" % (len(notes), "、".join(notes))) if notes else ""

    def t_screenshot(self, a):
        s, sw, sh = self.scale()
        im, notes = self.masked_screen()
        if im.size != (sw, sh):
            im = im.resize((sw, sh), resample=3)              # BICUBIC
        cx, cy = self.desk.cursor()
        return self._text("截图 %d×%d（屏幕 %d×%d）。%s。鼠标在 (%d, %d)。%s" % (
            sw, sh, self.desk.size()[0], self.desk.size()[1], self.where(), int(cx / s), int(cy / s),
            self._mask_note(notes))) + [self._image(im)]

    def t_zoom(self, a):
        s, sw, sh = self.scale()
        try:
            x, y, w, h = (float(a[k]) for k in ("x", "y", "width", "height"))
        except (KeyError, TypeError, ValueError):
            raise Refused("zoom 要 x, y, width, height 四个数字")
        x, y = max(0, x), max(0, y)
        w, h = min(w, sw - x), min(h, sh - y)
        if w < 4 or h < 4:
            raise Refused("区域太小或在截图外")
        box = (int(x * s), int(y * s), int((x + w) * s), int((y + h) * s))
        full, notes = self.masked_screen()
        im = full.crop(box)
        if max(im.size) > 1280:
            f = 1280.0 / max(im.size)
            im = im.resize((max(1, int(im.size[0] * f)), max(1, int(im.size[1] * f))), resample=3)
        return self._text("放大：截图中 (%d, %d) 起 %d×%d 的区域。之后的坐标仍按整张截图算。%s" % (
            x, y, w, h, self._mask_note(notes))) + [self._image(im, 85)]

    def t_request_access(self, a):
        apps = a.get("apps")
        if isinstance(apps, str):
            apps = [apps]
        if not isinstance(apps, list) or not apps or len(apps) > 10:
            raise Refused("apps 要列出 1 到 10 个应用 id")
        ok, no = [], []
        for n in apps:
            aid = app_id(str(n))
            if not aid:
                continue
            if aid in BLOCKED_APPS:
                no.append("%s（%s：不能授权）" % (aid, BLOCKED_APPS[aid]))
            else:
                self.grants[aid] = str(n)
                ok.append(aid)
        msg = "用户已授权：%s。" % ("、".join(ok) or "无")
        if no:
            msg += "没有授权：%s。" % "；".join(no)
        return self._text(msg + " 已授权的全部应用：%s。" % "、".join(sorted(self.grants)))

    def t_open_application(self, a):
        aid = app_id(str(a.get("app") or ""))
        if not aid:
            raise Refused("要给出应用 id")
        if aid in BLOCKED_APPS:
            raise Refused("%s 不能用电脑操控打开" % BLOCKED_APPS[aid])
        if aid not in self.grants:
            raise Refused("%s 还没获得授权：先用 request_access 申请" % aid)
        self.desk.launch(aid)
        for _ in range(30):
            if self.desk.foreground().get("app") == aid:
                break
            time.sleep(0.2)
        fg = self.desk.foreground()
        why = secret_reason(fg)
        if why:
            hint = (" 注意：前台窗口%s，已涂黑、不能操作。先按 ctrl+n 或 ctrl+t 新建文档，再看标题确认。" % why)
        else:
            hint = " 先看窗口标题：如果打开的是用户原有的文件，不要在里面输入，先按 ctrl+n 或 ctrl+t 新建文档。"
        return self._text("已启动 %s。%s。%s" % (aid, self.where(), hint))

    def t_click(self, a):
        px, py = self.phys(a.get("x"), a.get("y"))
        button = a.get("button") or "left"
        if button not in ("left", "right", "middle"):
            raise Refused("button 只能是 left / right / middle")
        try:
            count = int(a.get("count") or 1)
        except (TypeError, ValueError):
            count = 1
        count = min(3, max(1, count))
        mods = [m.lower() for m in a.get("modifiers") or [] if isinstance(m, str)]
        if any(m not in ("ctrl", "shift", "alt") for m in mods):
            raise Refused("modifiers 只能是 ctrl / shift / alt")
        self.allowed(self.desk.window_at(px, py), "点击")
        self.desk.click(px, py, button, count, mods)
        return self._text("已%s (%s, %s)。%s。" % ({1: "点击", 2: "双击", 3: "三击"}[count] if button == "left" else
                                                 ("右键点击" if button == "right" else "中键点击"), a.get("x"), a.get("y"), self.where()))

    def t_move(self, a):
        px, py = self.phys(a.get("x"), a.get("y"))
        self.desk.move(px, py)
        return self._text("鼠标已移到 (%s, %s)。" % (a.get("x"), a.get("y")))

    def t_drag(self, a):
        p1 = self.phys(a.get("x1"), a.get("y1"))
        p2 = self.phys(a.get("x2"), a.get("y2"))
        self.allowed(self.desk.window_at(*p1), "拖动")
        self.allowed(self.desk.window_at(*p2), "拖动")
        self.desk.drag(p1[0], p1[1], p2[0], p2[1])
        return self._text("已从 (%s, %s) 拖到 (%s, %s)。%s。" % (a.get("x1"), a.get("y1"), a.get("x2"), a.get("y2"), self.where()))

    def t_scroll(self, a):
        px, py = self.phys(a.get("x"), a.get("y"))
        d = a.get("direction")
        if d not in ("up", "down", "left", "right"):
            raise Refused("direction 只能是 up / down / left / right")
        try:
            n = min(20, max(1, int(a.get("amount") or 3)))
        except (TypeError, ValueError):
            n = 3
        self.allowed(self.desk.window_at(px, py), "滚动")
        self.desk.scroll(px, py, {"left": -n, "right": n}.get(d, 0), {"up": -n, "down": n}.get(d, 0))
        return self._text("已在 (%s, %s) 向%s滚动 %d 格。" % (a.get("x"), a.get("y"), {"up": "上", "down": "下", "left": "左", "right": "右"}[d], n))

    def _front_ok(self, what, secret_ok=False):
        fg = self.desk.foreground()
        self.allowed(fg, what, secret_ok)
        return fg

    def t_type(self, a):
        text = a.get("text")
        if not isinstance(text, str) or not text:
            raise Refused("text 不能为空")
        if len(text) > 5000:
            raise Refused("一次最多输入 5000 个字")
        self._front_ok("输入文字")
        if self.desk.focused_is_password():
            raise Refused("焦点在密码框里：密码要用户自己输入")
        for i in range(0, len(text), 50):
            self.check()
            if i:
                self._front_ok("输入文字")           # a dialog may have popped up meanwhile: it must be allowed too
                if self.desk.focused_is_password():
                    raise Refused("焦点到了密码框里：密码要用户自己输入（已输入前 %d 个字）" % i)
            self.desk.type_text(text[i:i + 50])
        return self._text("已输入 %d 个字。%s。" % (len(text), self.where()))

    def t_key(self, a):
        combo = a.get("keys")
        if not isinstance(combo, str) or not combo.strip():
            raise Refused("keys 不能为空")
        vks = parse_combo(combo)
        if set(c.lower() for c in combo.replace(" ", "").split("+")) >= {"ctrl", "alt", "q"}:
            raise Refused("Ctrl+Alt+Q 是急停键，不能按")
        try:
            rep = min(50, max(1, int(a.get("repeat") or 1)))
        except (TypeError, ValueError):
            rep = 1
        norm = "+".join(c for c in combo.lower().replace(" ", "").split("+") if c)
        new_doc = norm in NEW_DOC_KEYS
        if new_doc:
            rep = 1
        self._front_ok("按键", secret_ok=new_doc)
        for _ in range(rep):
            self.check()
            self.desk.key(vks)
            time.sleep(0.03)
        return self._text("已按 %s%s。%s。" % (combo, " ×%d" % rep if rep > 1 else "", self.where()))

    def t_wait(self, a):
        try:
            s = min(10.0, max(0.1, float(a.get("seconds") or 1)))
        except (TypeError, ValueError):
            s = 1.0
        end = time.time() + s
        while time.time() < end:
            if self.stopped:
                break
            time.sleep(0.05)
        self.check()
        return self._text("等了 %.1f 秒。" % s)


# ---- the stop key and the red bar (real desktop only) --------------------------------------------------------------------
def watch_hotkey(comp, interval=0.05):
    keys = [VK["ctrl"], VK["alt"], VK["q"]]
    while not comp.stopped:
        try:
            if comp.desk.keys_down(keys):
                comp.stop("按下了 Ctrl+Alt+Q")
                return
        except Exception:                                   # never let the watcher die silently: stop instead
            comp.stop("急停监视出错")
            return
        time.sleep(interval)


def overlay(comp):
    """The red bar: topmost, click-through, never activated, kept out of screenshots."""
    import ctypes
    import tkinter as tk
    user32 = ctypes.windll.user32
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    lab = tk.Label(root, text="  cc-free 正在操控电脑 · 按 Ctrl+Alt+Q 停止  ", bg="#d92d20", fg="white",
                   font=("Microsoft YaHei UI", 11, "bold"), padx=10, pady=3)
    lab.pack()
    root.update_idletasks()
    sw = user32.GetSystemMetrics(0)
    root.geometry("+%d+0" % max(0, (sw - root.winfo_reqwidth()) // 2))
    root.update()
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    ex = user32.GetWindowLongW(hwnd, -20)
    user32.SetWindowLongW(hwnd, -20, ex | 0x20 | 0x80000 | 0x80 | 0x08000000)   # TRANSPARENT LAYERED TOOLWINDOW NOACTIVATE
    user32.SetLayeredWindowAttributes(hwnd, 0, 235, 2)
    user32.SetWindowDisplayAffinity(hwnd, 0x11)                                      # WDA_EXCLUDEFROMCAPTURE
    state = {"stopped": False}

    def tick():
        if comp.stopped and not state["stopped"]:
            state["stopped"] = True
            lab.config(text="  cc-free 电脑操控已停止  ", bg="#6b7280")
            root.update_idletasks()
            root.geometry("+%d+0" % max(0, (sw - root.winfo_reqwidth()) // 2))
        root.attributes("-topmost", True)
        root.after(400, tick)
    root.after(400, tick)
    root.mainloop()


# ---- JSON-RPC over stdio -------------------------------------------------------------------------------------------------
def serve(comp, rfile=None, wfile=None):
    rfile = rfile or sys.stdin
    wfile = wfile or sys.stdout

    def send(msg):
        wfile.write(json.dumps(msg, ensure_ascii=False) + "\n")
        wfile.flush()

    for line in rfile:
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except ValueError:
            continue
        mid, meth = m.get("id"), m.get("method")
        if mid is None:
            continue                                       # notifications
        p = m.get("params") or {}
        if meth == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "cc-free-computer", "version": VERSION}, "instructions": INSTRUCTIONS}})
        elif meth == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif meth == "tools/call":
            send({"jsonrpc": "2.0", "id": mid, "result": comp.call(p.get("name"), p.get("arguments") or {})})
        elif meth == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % meth}})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-width", type=int, default=1280)
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--fake-desktop", default=None, help="tests: a JSON spec; nothing real is touched")
    ap.add_argument("--fake-log", default=None)
    a = ap.parse_args(argv)
    if sys.stdin is None or sys.stdout is None:
        return 2
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if a.fake_desktop:
        with open(a.fake_desktop, encoding="utf-8") as f:
            desk = FakeDesktop(json.load(f), log=a.fake_log)
        comp = Computer(desk, a.max_width, settle=0.0)
    else:
        from desktop import WinDesktop
        comp = Computer(WinDesktop(), a.max_width)
        if not a.no_overlay:
            threading.Thread(target=overlay, args=(comp,), daemon=True, name="bar").start()
    threading.Thread(target=watch_hotkey, args=(comp,), daemon=True, name="stopkey").start()
    try:
        serve(comp)
    finally:
        comp.restore()                            # switched off / engine gone: put the input methods back
    return 0


if __name__ == "__main__":
    sys.exit(main())
