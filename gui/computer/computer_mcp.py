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
import re
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from desktop import BLOCKED_APPS, VK, FakeDesktop, app_id, parse_combo, secret_reason  # noqa: E402
import macdesk  # noqa: E402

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
ACTIONS = ("click", "move", "drag", "scroll", "type", "key", "open_application", "press", "set_value")

# ---- macOS: the same tools, Mac keys, and what the accessibility tree and Vision add ----------------------------------
INSTRUCTIONS_MAC = """cc-free computer control on macOS: you can see the user's screen and use the mouse and keyboard.
- First call list_windows to see which apps are open, then request_access with the app ids you need (e.g. ["textedit"]).
  The user approves that on a card. Screenshots show ONLY approved apps' windows (everything else is black), and clicks,
  typing and keys only reach approved apps. Terminals, 钥匙串访问, 密码, 系统设置, 活动监视器, 脚本编辑器, 自动操作 and
  快捷指令 are never approved: use your own tools for commands.
- Prefer the accessibility tree: ui_elements(app) lists the window's buttons, fields, menus and texts with ids. press(app,
  id) presses a button / checkbox / menu item without moving the mouse; set_value(app, id, text) fills a text field
  or area marked "editable" directly (empty ones are listed too). This is more exact than clicking pixels and the user can keep working meanwhile. Fall back to screenshot +
  click when an element is missing from the tree (web pages and some custom apps).
- read_text reads the text on screen (or a part of it) on the Mac itself - cheaper than zooming into a screenshot.
- Coordinates are pixels of the LAST screenshot (top-left is 0,0). After an action, check what happened before the next
  step (ui_elements or a new screenshot).
- Keys are Mac keys: cmd+s saves, cmd+n is a new window, cmd+t a new tab, cmd+w closes, cmd+q quits (only when asked).
  Use option for alt. ⌃⌥Q (ctrl+alt+q) is the user's stop key: never press it.
- open_application starts an approved app. Apps often reopen the user's previous documents: read the window title before
  typing, and never type into a document the user already had open unless they asked you to; press cmd+n first.
- Windows that look like key, token or password files (endpoint.env, .env, *.key, id_rsa, credentials ...) and password
  managers are never shown or driven; only cmd+n / cmd+t work while one is in front. Tell the user if the task needs one.
- Never type passwords, payment card or bank data, or verification codes, and never solve CAPTCHAs: ask the user to do
  those themselves. Password fields refuse typing anyway. Do not click links in emails or messages from unknown senders.
- If a tool answers that computer control was stopped, stop at once and tell the user; do not try to continue."""

_MAC_EDIT = {
    "click": "Click at a point (screenshot pixels). modifiers: cmd / ctrl / alt (option) / shift.",
    "key": "Press a key or a combination, Mac style: enter, cmd+s, cmd+shift+t, option+left, esc; repeat 1-50.",
    "request_access": "Ask the user to approve apps you need to see, click or type in, by app id from list_windows "
                      "(e.g. textedit, safari, notes, chrome). The user sees the list and your reason.",
    "open_application": "Start an approved app (by app id, e.g. textedit).",
    "screenshot": "Take a screenshot of the main screen showing only the approved apps' windows (scaled; coordinates for "
                  "the other tools are pixels of this image).",
}
TOOLS_MAC = [dict(t, description=_MAC_EDIT.get(t["name"], t["description"])) for t in TOOLS]
for _t in TOOLS_MAC:
    if _t["name"] == "click":
        _t["inputSchema"] = json.loads(json.dumps(_t["inputSchema"]))
        _t["inputSchema"]["properties"]["modifiers"] = {"type": "array", "items": {"type": "string",
                                                         "enum": ["cmd", "ctrl", "alt", "option", "shift"]}}
TOOLS_MAC += [
    {"name": "ui_elements", "description": "The accessibility tree of an approved app's front window: buttons, text fields, "
     "menus, texts ... each with an id, role, title / label, value and rectangle in screenshot pixels. Use the ids with "
     "press and set_value.", "inputSchema": {"type": "object", "required": ["app"], "properties": {
         "app": {"type": "string"}, "max": {"type": "integer", "default": 200}}}, "annotations": {"readOnlyHint": True}},
    {"name": "press", "description": "Press an element of an approved app (button, checkbox, menu item, link ...) by its id "
     "from ui_elements - without moving the mouse.", "inputSchema": {"type": "object", "required": ["app", "id"],
                                                                     "properties": {"app": {"type": "string"}, "id": {"type": "string"}}}},
    {"name": "set_value", "description": "Fill a text field of an approved app with text by its id from ui_elements "
     "(replaces what is in it; never a password field).", "inputSchema": {"type": "object", "required": ["app", "id", "text"],
        "properties": {"app": {"type": "string"}, "id": {"type": "string"}, "text": {"type": "string"}}}},
    {"name": "read_text", "description": "Read the text shown in the approved apps' windows (all of the screen, or the region "
     "x, y, width, height in screenshot pixels), recognised on the Mac itself; each line with its rectangle.",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                                      "width": {"type": "number"}, "height": {"type": "number"}}},
     "annotations": {"readOnlyHint": True}},
]


class Refused(Exception):
    pass


class Computer:
    tools = TOOLS
    instructions = INSTRUCTIONS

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


# ---- macOS -----------------------------------------------------------------------------------------------------------
class MacComputer(Computer):
    """The same rules as on Windows, with the Mac's lists and what the helper adds. Screenshots never contain an app that
    was not granted (the helper captures only the windows named here), so nothing has to be blacked out afterwards."""
    tools = TOOLS_MAC
    instructions = INSTRUCTIONS_MAC
    LOOK = ("screenshot", "zoom", "read_text")
    NEED_AX = ("click", "move", "drag", "scroll", "type", "key", "ui_elements", "press", "set_value", "open_application")

    def __init__(self, desk, max_width=1280, settle=0.35):
        super().__init__(desk, max_width, settle)
        self._perms = (0.0, None)
        self._asked = set()           # permissions macOS was asked for (its prompt is shown once each)
        self._pending = None          # the one asked for and not on yet: no second prompt meanwhile
        self._relaunched = 0.0
        self._screen_asked = 0.0      # when macOS was asked for 屏幕录制
        self._revived = False         # the helper was started again once after that (see _may_revive)

    # -- typing: say so when the text is not in the field afterwards (the model twice read a blank screenshot as done)
    def t_type(self, a):
        out = super().t_type(a)
        note = self._typed_note(a.get("text") or "")
        if note:
            out[0]["text"] += note
        return out

    def _typed_note(self, text):
        """Read the focused field back (accessibility). Only a field that can be read and holds the whole value counts;
        anything else (a web page, a value cut at 300 characters, no focused field) is not judged."""
        want = re.sub(r"\s+", "", text)[-12:]
        if not want:
            return ""
        try:
            time.sleep(0.15)
            pid = self.desk.foreground().get("pid")
            els = self.desk.tree(pid, 120).get("elements", []) if pid else []
        except (OSError, ValueError, macdesk.HelperError):
            return ""
        f = next((e for e in els if e.get("focused") and e.get("editable")), None)
        if not f or "Text" not in str(f.get("role") or ""):
            return ""
        v = f.get("value")
        v = v if isinstance(v, str) else ""
        if len(v) > 300 and v.endswith("…"):
            return ""
        if want in re.sub(r"\s+", "", v):
            return ""
        return ("注意：输入后读了一下这个文本框，里面%s，没有刚输入的字，很可能没打进去。先截图或用 read_text 看清楚，"
                "确认之前不要说已经完成。" % ("是空的" if not v else "只有「%s」" % v[-40:]))

    # -- stop: the helper's menu-bar item / ⌃⌥Q count too, and the helper hears about every stop
    def stop(self, why):
        first = not self.stopped
        super().stop(why)
        if first:
            self.desk.stop(why)

    def check(self):
        if not self.stopped:
            try:
                why = self.desk.status()
            except OSError:
                why = "电脑操控助手没有回应"
                if self._may_revive():
                    try:
                        self.desk.relaunch()
                        self._perms, self._relaunched = (0.0, None), time.time()
                        why = self.desk.status()
                    except OSError:
                        pass
            if why:
                self.stop(why)
        super().check()

    def _may_revive(self):
        """Switching 屏幕录制 on in System Settings makes macOS quit the running helper (and "退出并重新打开" reopens it
        without its arguments, so it ends at once): that is the user granting, not stopping - found in the real run.
        So once, within a while after 屏幕录制 was asked for, a vanished helper is started again. Any other time a
        helper that is gone stops computer control, as before."""
        if self._pending == "screen" and not self._revived and time.time() - self._screen_asked < 1800:
            self._revived = True
            return True
        return False

    # -- who may be driven
    @staticmethod
    def secret(info):
        app = (info or {}).get("app") or ""
        if app in macdesk.SECRET_MAC:
            return "%s（密码 / 钥匙串）" % macdesk.SECRET_MAC[app]
        return secret_reason(info)

    def is_self(self, info):
        return (info.get("app") in ("chrome", "edge", "chromium", "safari", "firefox")
                and any(t.lower() in (info.get("title") or "").lower() for t in SELF_TITLES)) \
            or info.get("bundle") == macdesk.BUNDLE_ID

    def allowed(self, info, what, secret_ok=False):
        app, title = info.get("app") or "", info.get("title") or ""
        if self.is_self(info):
            raise Refused("那是 cc-free 自己的窗口，不能%s" % what)
        why = self.secret(info)
        if why and not secret_ok:
            raise Refused("这个窗口不能%s：%s。它不会出现在截图里。要新文档就先按 cmd+n（新窗口）或 cmd+t（新标签页）；"
                          "如果任务确实要用这个文件，请告诉用户自己处理。" % (what, why))
        if app in macdesk.BLOCKED_MAC:
            raise Refused("%s（%s）不能用电脑操控%s：命令请用你自己的工具执行" % (macdesk.BLOCKED_MAC[app], app, what))
        if app not in self.grants:
            raise Refused("%s「%s」还没获得授权，不能%s。先用 request_access 申请（app id：%s）" % (
                info.get("name") or app or "这个窗口", title, what, app))

    def visible(self):
        """(window ids that may be shown, notes on what is left out): granted apps' windows only, never secret ones."""
        wids, notes = [], []
        for w in self.desk.windows():
            app = w.get("app")
            if app not in self.grants or app in macdesk.BLOCKED_MAC or self.is_self(w):
                continue
            why = self.secret(w)
            if why:
                notes.append("%s「%s」" % (w.get("name") or app, w.get("title")))
                continue
            wids.append(w.get("wid"))
        return wids, notes

    # -- permissions (asked of macOS for the helper app, never for Terminal / Python)
    def perms(self):
        t, p = self._perms
        if p is None or time.time() - t > 2.0:
            p = self.desk.perms()
            self._perms = (time.time(), p)
        return p

    PERM_NAME = {"accessibility": "辅助功能", "screen": "屏幕录制"}
    PERM_PANE = {"accessibility": "辅助功能", "screen": "屏幕与系统录音（较早的系统叫「屏幕录制」）"}

    def need(self, name):
        if name in ("wait", "request_access", "list_windows"):
            return
        want = (["accessibility"] if name in self.NEED_AX else []) + (["screen"] if name in self.LOOK else [])
        missing = [w for w in want if not self.perms().get(w)]
        if ("screen" in missing or self._pending == "screen") and "screen" in self._asked \
                and not self.perms().get("screen") and time.time() - self._relaunched > 5:
            # a running app hears of a new 屏幕录制 grant only once it starts again: so restart the helper and look
            self._relaunched = time.time()
            try:
                self.desk.relaunch()
            except OSError:
                pass
            self._perms = (0.0, None)
            missing = [w for w in want if not self.perms().get(w)]
        if not missing:
            return
        if self._pending and not self.perms().get(self._pending):
            which = self._pending
        else:
            which = missing[0]
        # ONE permission at a time: with two macOS prompts at once the user switches one on and the other is lost
        if which not in self._asked:
            self._asked.add(which)
            if which == "screen":
                self._screen_asked = time.time()
            try:
                self.desk.ask_perm(which)                       # macOS shows its own prompt for the helper app
            except OSError:
                pass
        self._pending = which
        later = [self.PERM_NAME[w] for w in missing if w != which]
        raise Refused("macOS 还没给「cc-free 电脑操控」%s权限。请用户打开 系统设置 → 隐私与安全性 → %s，"
                      "打开「cc-free 电脑操控」；如果 macOS 问要不要退出并重新打开，选「稍后」。这一步你不能代劳。"
                      "用户说开好了再试一次。%s"
                      % (self.PERM_NAME[which], self.PERM_PANE[which],
                         ("一次只开一项：%s等这一项开好之后再说。" % "、".join(later)) if later else
                         ("这一项要先开好，之后才轮到%s。" % self.PERM_NAME[missing[0]]) if which not in missing else ""))

    def call(self, name, a):
        try:
            if name not in ("wait",):
                self.check()
            self.need(name)
            fn = getattr(self, "t_" + name, None)
            if fn is None:
                raise Refused("没有这个工具：%s" % name)
            content = fn(a or {})
            if name in ACTIONS:
                time.sleep(self.settle)
                self.check()
            return {"content": content}
        except macdesk.Stopped as e:
            self.stop(str(e))
            return {"content": self._text(
                "%s 电脑操控已停止（%s）。不要再继续操作：告诉用户已经停下，需要的话请用户在 cc-free 里重新打开电脑操控。"
                % (STOP_MARK, self.stopped)), "isError": True}
        except macdesk.PasswordField as e:
            return {"content": self._text("%s：密码要用户自己输入" % e), "isError": True}
        except Refused as e:
            return {"content": self._text(str(e)), "isError": True}
        except (OSError, ValueError) as e:
            return {"content": self._text("没做成：%s" % e), "isError": True}

    # -- tools
    def t_list_windows(self, a):
        rows = []
        for w in self.desk.windows():
            app = w.get("app")
            if self.is_self(w):
                continue
            row = {"app": app, "name": w.get("name"), "title": w.get("title"), "foreground": bool(w.get("foreground")),
                   "approved": app in self.grants, "blocked": app in macdesk.BLOCKED_MAC or None,
                   "rect": self.shot_rect(w.get("rect"))}
            why = self.secret(w)
            if why:
                row["hidden"] = why + "：不会出现在截图里，不能操作"
            rows.append(row)
        return self._text(json.dumps({"windows": rows, "approved": sorted(self.grants)}, ensure_ascii=False))

    def t_request_access(self, a):
        apps = a.get("apps")
        if isinstance(apps, str):
            apps = [apps]
        if not isinstance(apps, list) or not apps or len(apps) > 10:
            raise Refused("apps 要列出 1 到 10 个应用 id")
        ok, no = [], []
        for n in apps:
            aid = macdesk.mac_alias(str(n))
            if not aid:
                continue
            if aid in macdesk.BLOCKED_MAC:
                no.append("%s（%s：不能授权）" % (aid, macdesk.BLOCKED_MAC[aid]))
            else:
                self.grants[aid] = str(n)
                ok.append(aid)
        msg = "用户已授权：%s。" % ("、".join(ok) or "无")
        if no:
            msg += "没有授权：%s。" % "；".join(no)
        return self._text(msg + " 已授权的全部应用：%s。截图只显示这些应用的窗口。" % "、".join(sorted(self.grants)))

    def _image_b64(self, data):
        return {"type": "image", "data": data, "mimeType": "image/jpeg"}

    def t_screenshot(self, a):
        s, sw, sh = self.scale()
        wids, notes = self.visible()
        cx, cy = self.desk.cursor()
        head = "屏幕 %d×%d 点。%s。鼠标在 (%d, %d)。" % (self.desk.size()[0], self.desk.size()[1], self.where(), int(cx / s), int(cy / s))
        hid = (" 没有显示 %d 个可能含密钥 / 密码的窗口：%s（不要试图读取或操作它们）。" % (len(notes), "、".join(notes))) if notes else ""
        if not wids:
            return self._text(head + " 截图只显示已授权应用的窗口，现在没有可显示的窗口（先 list_windows，再 request_access；"
                              "应用要开着窗口）。" + hid)
        data, w, h = self.desk.capture(wids, width=sw)
        return self._text("截图 %d×%d（只有已授权应用的窗口；其它地方是空的，看起来是白色或黑色，那里的东西都不在图里）。%s%s" % (w, h, head, hid)) + [self._image_b64(data)]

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
        wids, notes = self.visible()
        if not wids:
            raise Refused("没有可显示的已授权窗口")
        data, pw, ph = self.desk.capture(wids, crop=(x * s, y * s, w * s, h * s), width=1280, quality=0.85)
        return self._text("放大：截图中 (%d, %d) 起 %d×%d 的区域。之后的坐标仍按整张截图算。" % (x, y, w, h)) + [self._image_b64(data)]

    def t_read_text(self, a):
        s, sw, sh = self.scale()
        crop = None
        if any(k in a for k in ("x", "y", "width", "height")):
            try:
                x, y, w, h = (float(a[k]) for k in ("x", "y", "width", "height"))
            except (KeyError, TypeError, ValueError):
                raise Refused("read_text 的区域要 x, y, width, height 四个数字（或者都不给，读整个屏幕）")
            x, y = max(0, x), max(0, y)
            w, h = min(w, sw - x), min(h, sh - y)
            if w < 4 or h < 4:
                raise Refused("区域太小或在截图外")
            crop = (x * s, y * s, w * s, h * s)
        wids, notes = self.visible()
        if not wids:
            raise Refused("没有可读的已授权窗口（先 request_access）")
        lines = self.desk.ocr(wids, crop)
        rows = [{"text": ln.get("text"), "rect": self.shot_rect(ln.get("rect"))} for ln in lines[:400]]
        return self._text(json.dumps({"lines": rows, "count": len(lines)}, ensure_ascii=False))

    def t_open_application(self, a):
        aid = macdesk.mac_alias(str(a.get("app") or ""))
        if not aid:
            raise Refused("要给出应用 id")
        if aid in macdesk.BLOCKED_MAC:
            raise Refused("%s 不能用电脑操控打开" % macdesk.BLOCKED_MAC[aid])
        if aid not in self.grants:
            raise Refused("%s 还没获得授权：先用 request_access 申请" % aid)
        self.desk.launch(aid)
        for _ in range(30):
            if self.desk.foreground().get("app") == aid:
                break
            time.sleep(0.2)
        fg = self.desk.foreground()
        why = self.secret(fg)
        hint = (" 注意：前台窗口%s，不会显示、不能操作。先按 cmd+n 或 cmd+t 新建文档，再看标题确认。" % why) if why else \
            " 先看窗口标题：如果打开的是用户原有的文档，不要在里面输入，先按 cmd+n 新建。"
        return self._text("已启动 %s。%s。%s" % (aid, self.where(), hint))

    def t_click(self, a):
        px, py = self.phys(a.get("x"), a.get("y"))
        button = a.get("button") or "left"
        if button not in ("left", "right", "middle"):
            raise Refused("button 只能是 left / right / middle")
        try:
            count = min(3, max(1, int(a.get("count") or 1)))
        except (TypeError, ValueError):
            count = 1
        mods = [m.lower() for m in a.get("modifiers") or [] if isinstance(m, str)]
        if any(m not in ("cmd", "command", "ctrl", "control", "alt", "option", "shift") for m in mods):
            raise Refused("modifiers 只能是 cmd / ctrl / alt（option）/ shift")
        self.allowed(self.desk.window_at(px, py), "点击")
        self.desk.click(px, py, button, count, mods)
        return self._text("已%s (%s, %s)。%s。" % ({1: "点击", 2: "双击", 3: "三击"}[count] if button == "left" else
                                                 ("右键点击" if button == "right" else "中键点击"), a.get("x"), a.get("y"), self.where()))

    def t_key(self, a):
        combo = a.get("keys")
        if not isinstance(combo, str) or not combo.strip():
            raise Refused("keys 不能为空")
        try:
            key, code, mods = macdesk.parse_mac_combo(combo)
        except ValueError as e:
            raise Refused(str(e))
        if key == "q" and "ctrl" in mods and "alt" in mods:
            raise Refused("⌃⌥Q 是急停键，不能按")
        try:
            rep = min(50, max(1, int(a.get("repeat") or 1)))
        except (TypeError, ValueError):
            rep = 1
        norm = "+".join(sorted(mods) + [key])
        new_doc = norm in ("cmd+n", "cmd+t")
        if new_doc:
            rep = 1
        self._front_ok("按键", secret_ok=new_doc)
        for _ in range(rep):
            self.check()
            self.desk.key_code(code, mods)
            time.sleep(0.03)
        return self._text("已按 %s%s。%s。" % (combo, " ×%d" % rep if rep > 1 else "", self.where()))

    # -- the accessibility tree
    def _app_window(self, app):
        aid = macdesk.mac_alias(str(app or ""))
        if not aid:
            raise Refused("要给出应用 id")
        ws = [w for w in self.desk.windows() if w.get("app") == aid]
        if not ws:
            raise Refused("%s 现在没有打开的窗口（list_windows 看看；需要的话 open_application）" % aid)
        w = ws[0]                                              # front-most window of that app
        return aid, w

    def t_ui_elements(self, a):
        aid, w = self._app_window(a.get("app"))
        self.allowed(w, "读取界面")
        try:
            mx = min(400, max(20, int(a.get("max") or 200)))
        except (TypeError, ValueError):
            mx = 200
        tree = self.desk.tree(w["pid"], mx)
        title = tree.get("window") or ""
        if self.secret({"app": aid, "title": title}):
            raise Refused("这个窗口不能读取：%s" % self.secret({"app": aid, "title": title}))
        rows = []
        for e in tree.get("elements", []):
            r = dict(e)
            if r.get("rect"):
                r["rect"] = self.shot_rect(r["rect"])
            rows.append(r)
        return self._text(json.dumps({"app": aid, "window": title, "elements": rows,
                                      "truncated": bool(tree.get("truncated"))}, ensure_ascii=False))

    def t_press(self, a):
        aid, w = self._app_window(a.get("app"))
        self.allowed(w, "操作")
        eid = str(a.get("id") or "")
        if not re.fullmatch(r"\d+(?:\.\d+)*", eid):
            raise Refused("id 要用 ui_elements 给出的编号（如 0.3.1）")
        r = self.desk.press(w["pid"], eid)
        return self._text("已按下 %s 的 %s「%s」。界面可能变了：需要的话重新 ui_elements。" % (aid, (r or {}).get("role") or "元素",
                                                                           (r or {}).get("title") or eid))

    def t_set_value(self, a):
        aid, w = self._app_window(a.get("app"))
        self.allowed(w, "输入文字")
        eid, text = str(a.get("id") or ""), a.get("text")
        if not re.fullmatch(r"\d+(?:\.\d+)*", eid):
            raise Refused("id 要用 ui_elements 给出的编号（如 0.3.1）")
        if not isinstance(text, str):
            raise Refused("text 要是文字")
        if len(text) > 5000:
            raise Refused("一次最多 5000 个字")
        self.desk.set_value(w["pid"], eid, text)
        return self._text("已把 %s 的元素 %s 设成 %d 个字的内容。" % (aid, eid, len(text)))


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
                "serverInfo": {"name": "cc-free-computer", "version": VERSION}, "instructions": comp.instructions}})
        elif meth == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": comp.tools}})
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
    ap.add_argument("--mac-dir", default=None, help="macOS: cc-free's own folder for the helper's socket")
    ap.add_argument("--fake-mac", default=None, help="tests: a JSON spec for a fake macOS helper; nothing real is touched")
    a = ap.parse_args(argv)
    if sys.stdin is None or sys.stdout is None:
        return 2
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if a.fake_mac:
        with open(a.fake_mac, encoding="utf-8") as f:
            comp = MacComputer(macdesk.MacDesktop(macdesk.FakeMacHelper(json.load(f), log=a.fake_log)), a.max_width, settle=0.0)
        serve(comp)
        return 0
    if a.fake_desktop:
        with open(a.fake_desktop, encoding="utf-8") as f:
            desk = FakeDesktop(json.load(f), log=a.fake_log)
        comp = Computer(desk, a.max_width, settle=0.0)
    elif sys.platform == "darwin":
        helper = macdesk.MacHelper(a.mac_dir or os.path.join(os.path.expanduser("~"), ".cc-free", "gui", "computer"))
        helper.start()
        desk = macdesk.MacDesktop(helper, keyboard=macdesk.InputSources())
        comp = MacComputer(desk, a.max_width)
        if not a.no_overlay:
            desk.overlay(True)
        try:
            serve(comp)
        finally:
            try:
                helper.call("quit")
            except OSError:
                pass
        return 0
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
