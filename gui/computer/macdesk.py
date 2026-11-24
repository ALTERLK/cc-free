"""macdesk.py - the Mac desktop for computer_mcp.py: a client of the helper app (gui/computer/mac/main.swift).

    MacHelper    starts "cc-free Computer.app" through `open` (so macOS asks for 辅助功能 / 屏幕录制 for that app only,
                 never for Terminal or Python), talks to it over a private Unix socket, one JSON object per line
    MacDesktop   the same methods as desktop.WinDesktop / FakeDesktop (size, cursor, windows, foreground, window_at, click,
                 move, drag, scroll, type_text, key, focused_is_password, launch), in screen POINTS (what macOS events
                 use), plus what only a Mac can do: capture only some windows, read the accessibility tree, press / set
                 an element without the mouse, recognise text on the Mac itself
    FakeMacHelper  tests: the helper's answers from a JSON spec, every action recorded; nothing real is touched

Standard library only. Rules (who may be driven, secret windows, password boxes) live in computer_mcp.MacComputer."""
import base64
import json
import os
import re
import socket
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MAC = os.path.join(HERE, "mac")
APP = os.path.join(MAC, "build.noindex", "cc-free Computer.app")       # .noindex: not listed among the apps
BUILD = os.path.join(MAC, "build.sh")
BUNDLE_ID = "com.ccfree.computer"

# bundle id -> app id (what the model and the cards use). Anything else: the bundle id's last part, lower case.
BUNDLE_IDS = {
    "com.apple.TextEdit": "textedit", "com.apple.Safari": "safari", "com.google.Chrome": "chrome",
    "com.microsoft.edgemac": "edge", "org.chromium.Chromium": "chromium", "org.mozilla.firefox": "firefox",
    "com.apple.finder": "finder", "com.apple.Notes": "notes", "com.apple.Preview": "preview",
    "com.apple.calculator": "calculator", "com.apple.iCal": "calendar", "com.apple.mail": "mail",
    "com.apple.Photos": "photos", "com.apple.Music": "music", "com.apple.reminders": "reminders",
    "com.apple.iWork.Pages": "pages", "com.apple.iWork.Numbers": "numbers", "com.apple.iWork.Keynote": "keynote",
    "com.microsoft.Word": "word", "com.microsoft.Excel": "excel", "com.microsoft.Powerpoint": "powerpoint",
    "com.tencent.xinWeChat": "wechat", "com.microsoft.VSCode": "vscode",
    # never granted (see BLOCKED_MAC) / secret (SECRET_MAC)
    "com.apple.Terminal": "terminal", "com.googlecode.iterm2": "iterm2", "dev.warp.Warp-Stable": "warp",
    "com.mitchellh.ghostty": "ghostty", "net.kovidgoyal.kitty": "kitty", "org.alacritty": "alacritty",
    "com.github.wez.wezterm": "wezterm", "com.apple.keychainaccess": "keychainaccess", "com.apple.Passwords": "passwords",
    "com.apple.systempreferences": "systemsettings", "com.apple.ActivityMonitor": "activitymonitor",
    "com.apple.ScriptEditor2": "scripteditor", "com.apple.Automator": "automator", "com.apple.shortcuts": "shortcuts",
    "com.apple.Console": "console", "com.1password.1password": "1password", "com.bitwarden.desktop": "bitwarden",
    "org.keepassxc.keepassxc": "keepassxc", "com.ccfree.computer": "ccfree-computer",
}
MAC_ALIASES = {"文本编辑": "textedit", "备忘录": "notes", "访达": "finder", "预览": "preview", "计算器": "calculator",
               "日历": "calendar", "邮件": "mail", "照片": "photos", "音乐": "music", "提醒事项": "reminders",
               "safari浏览器": "safari", "googlechrome": "chrome", "microsoftedge": "edge", "微信": "wechat",
               "终端": "terminal", "钥匙串访问": "keychainaccess", "密码": "passwords", "系统设置": "systemsettings",
               "活动监视器": "activitymonitor", "脚本编辑器": "scripteditor", "自动操作": "automator", "快捷指令": "shortcuts",
               "控制台": "console", "visualstudiocode": "vscode", "code": "vscode"}
# typing into these runs commands / changes the system / reveals passwords without cc-free's checks: never granted
BLOCKED_MAC = {"terminal": "终端", "iterm2": "iTerm2", "warp": "Warp", "ghostty": "Ghostty", "kitty": "kitty",
               "alacritty": "Alacritty", "wezterm": "WezTerm", "keychainaccess": "钥匙串访问", "passwords": "密码",
               "systemsettings": "系统设置", "activitymonitor": "活动监视器", "scripteditor": "脚本编辑器",
               "automator": "自动操作", "shortcuts": "快捷指令", "console": "控制台", "ccfree-computer": "cc-free 电脑操控"}
SECRET_MAC = {"1password": "1Password", "bitwarden": "Bitwarden", "keepassxc": "KeePassXC", "passwords": "密码（macOS）",
              "keychainaccess": "钥匙串访问", "enpass": "Enpass", "dashlane": "Dashlane"}

# macOS virtual key codes (Carbon kVK_*)
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "equal": 24, "9": 25,
    "7": 26, "-": 27, "minus": 27, "8": 28, "0": 29, "]": 30, "bracketright": 30, "o": 31, "u": 32, "[": 33,
    "bracketleft": 33, "i": 34, "p": 35, "enter": 36, "return": 36, "l": 37, "j": 38, "'": 39, "quote": 39, "k": 40,
    ";": 41, "semicolon": 41, "\\": 42, "backslash": 42, ",": 43, "comma": 43, "/": 44, "slash": 44, "n": 45, "m": 46,
    ".": 47, "period": 47, "tab": 48, "space": 49, "`": 50, "backquote": 50, "backspace": 51, "delete": 51,
    "esc": 53, "escape": 53, "forwarddelete": 117, "del": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "pgup": 116, "pgdn": 121, "left": 123, "right": 124, "down": 125, "up": 126, "capslock": 57,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111, "volumeup": 72, "volumedown": 73, "volumemute": 74,
}
MOD_NAMES = {"cmd": "cmd", "command": "cmd", "super": "cmd", "meta": "cmd", "win": "cmd", "ctrl": "ctrl",
             "control": "ctrl", "alt": "alt", "option": "alt", "opt": "alt", "shift": "shift", "fn": "fn"}


def mac_app_id(bundle="", name=""):
    if bundle in BUNDLE_IDS:
        return BUNDLE_IDS[bundle]
    if bundle:
        last = bundle.rsplit(".", 1)[-1].lower()
        return re.sub(r"[^a-z0-9_-]", "", last) or bundle.lower()
    return mac_alias(name)


def mac_alias(name):
    n = re.sub(r"\s+", "", (name or "").strip().strip('"')).lower()
    if n.endswith(".app"):
        n = n[:-4]
    return MAC_ALIASES.get(n, n)


def parse_mac_combo(combo):
    """'cmd+shift+s' -> ('s', ['cmd', 'shift']), keycode 1. Raises ValueError on an unknown key / no key."""
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+")]
    if not parts or any(not p for p in parts):
        raise ValueError("组合键写法不对：%r（例：cmd+s、cmd+shift+t、enter）" % combo)
    mods, keys = [], []
    for p in parts:
        if p in MOD_NAMES:
            if MOD_NAMES[p] not in mods:
                mods.append(MOD_NAMES[p])
        elif p in KEYCODES:
            keys.append(p)
        else:
            raise ValueError("不认识的键：%r" % p)
    if len(keys) != 1:
        raise ValueError("一次按一个键（可加 cmd / ctrl / alt(option) / shift）：%r" % combo)
    return keys[0], KEYCODES[keys[0]], mods


class HelperError(OSError):
    pass


class Stopped(HelperError):
    """The user stopped computer control (menu bar item or ⌃⌥Q)."""


class PasswordField(HelperError):
    pass


# ---- the helper app --------------------------------------------------------------------------------------------------
def build_helper(timeout=300):
    """Build (or keep) the helper app; -> (ok, message). Never raises."""
    try:
        r = subprocess.run(["/bin/sh", BUILD], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return False, "编译电脑操控助手失败：%s" % e
    if r.returncode != 0:
        return False, "编译电脑操控助手失败：%s" % ((r.stderr or r.stdout).strip()[-400:] or r.returncode)
    return True, (r.stdout or "").strip()


def helper_built():
    return os.path.isfile(os.path.join(APP, "Contents", "MacOS", "ccfree-computer"))


class MacHelper:
    def __init__(self, sock_dir, parent=None, app=APP, timeout=20.0):
        self.dir = sock_dir
        self.sock = os.path.join(sock_dir, "helper.sock")
        self.parent = parent or os.getpid()
        self.app = app
        self.timeout = timeout

    def _call(self, req, timeout=None):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout or self.timeout)
        try:
            s.connect(self.sock)
            s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(1 << 20)
                if not chunk:
                    break
                data += chunk
        finally:
            s.close()
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError:
            raise HelperError("电脑操控助手的回答看不懂")

    def alive(self):
        try:
            return bool(self._call({"cmd": "ping"}, timeout=2).get("ok"))
        except OSError:
            return False

    def start(self, wait=15.0):
        if self.alive():
            return
        if not helper_built():
            ok, msg = build_helper()
            if not ok:
                raise HelperError(msg)
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        os.chmod(self.dir, 0o700)
        try:
            os.remove(self.sock)
        except OSError:
            pass
        # through LaunchServices: the helper is its own app, so macOS asks for the permissions on ITS behalf
        subprocess.run(["open", "-n", "-g", "-a", self.app, "--args", "--socket", self.sock, "--parent", str(self.parent)],
                       capture_output=True, timeout=30)
        end = time.time() + wait
        while time.time() < end:
            if self.alive():
                return
            time.sleep(0.2)
        raise HelperError("电脑操控助手没有启动起来")

    def restart(self, wait=5.0):
        """Quit and start again: macOS tells a running app about a new 屏幕录制 grant only once it starts anew."""
        try:
            self._call({"cmd": "quit"}, timeout=3)
        except (OSError, HelperError):
            pass
        end = time.time() + wait
        while time.time() < end and self.alive():
            time.sleep(0.2)
        self.start()

    def call(self, cmd, **kw):
        kw["cmd"] = cmd
        r = self._call(kw)
        if not r.get("ok", False):
            err = str(r.get("error") or "失败")
            if err.startswith("STOPPED:"):
                raise Stopped(err[8:])
            if err.startswith("PASSWORD:"):
                raise PasswordField(err[9:])
            raise HelperError(err)
        return r


TINY_JPEG = "/9j/4AAQSkZJRgABAQAASABIAAD/4QBMRXhpZgAATU0AKgAAAAgAAYdpAAQAAAABAAAAGgAAAAAAA6ABAAMAAAABAAEAAKACAAQAAAABAAAACKADAAQAAAABAAAABgAAAAD/7QA4UGhvdG9zaG9wIDMuMAA4QklNBAQAAAAAAAA4QklNBCUAAAAAABDUHYzZjwCyBOmACZjs+EJ+/8AAEQgABgAIAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/bAEMAAgICAgICAwICAwUDAwMFBgUFBQUGCAYGBgYGCAoICAgICAgKCgoKCgoKCgwMDAwMDA4ODg4ODw8PDw8PDw8PD//bAEMBAgICBAQEBwQEBxALCQsQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEP/dAAQAAf/aAAwDAQACEQMRAD8A8Pooor+dz/SA/9k="     # 8x6, red: a real picture for the tests


class FakeMacHelper:
    """Tests: answers like the helper from a spec {"screen": [w, h], "windows": [...], "perms": {...}, "tree": {...},
    "ocr": [...], "secure": false}; records every call in .calls (and appends them to `log`)."""

    def __init__(self, spec, log=None):
        self.spec, self.log, self.calls = spec, log, []
        self.stopped = spec.get("stopped")                     # tests: the user already pressed 停止 in the menu bar
        self.cur = list(spec.get("cursor") or [10, 10])

    def start(self):
        pass

    def restart(self):
        """Tests: spec "granted_on_restart" {"screen": true} is what the user switched on meanwhile."""
        self.calls.append({"cmd": "restart"})
        self.spec.pop("gone", None)
        self.spec["perms"] = dict(self.spec.get("perms", {}), **self.spec.get("granted_on_restart", {}))

    def call(self, cmd, **kw):
        self.calls.append(dict(kw, cmd=cmd))
        if self.log:
            with open(self.log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(kw, cmd=cmd), ensure_ascii=False) + "\n")
        acting = ("click", "move", "drag", "scroll", "type", "key", "launch", "activate", "ax_press", "ax_set")
        if cmd in acting and self.stopped:
            raise Stopped(self.stopped)
        sp = self.spec
        if cmd == "perms":
            return dict({"accessibility": True, "screen": True}, **sp.get("perms", {}))
        if cmd == "size":
            return {"w": sp["screen"][0], "h": sp["screen"][1], "scale": 2.0}
        if cmd == "cursor":
            return {"x": self.cur[0], "y": self.cur[1]}
        if cmd == "windows":
            return {"windows": [dict(w) for w in sp.get("windows", [])]}
        if cmd == "capture":
            return {"jpeg": TINY_JPEG, "w": kw.get("width", 100), "h": 50}
        if cmd == "ocr":
            return {"lines": sp.get("ocr", [])}
        if cmd == "secure":
            s = bool(sp.get("secure"))
            return {"secure": s, "system": False, "focused": s}
        if cmd == "type" and sp.get("secure"):
            raise PasswordField("焦点在密码框里")
        if cmd == "ax_tree":
            t = sp.get("tree", {}).get(str(kw.get("pid")))
            if t is None:
                raise HelperError("这个应用现在没有窗口")
            return t
        if cmd == "ax_set" and any(e.get("id") == kw.get("id") and e.get("password")
                                   for e in sp.get("tree", {}).get(str(kw.get("pid")), {}).get("elements", [])):
            raise PasswordField("这是密码框")
        if cmd in ("move", "click"):
            self.cur = [kw.get("x", 0), kw.get("y", 0)]
        if cmd == "status":
            if sp.get("gone"):                                  # tests: the helper app was quit
                raise ConnectionRefusedError("helper gone")
            return {"stopped": self.stopped}
        if cmd == "stop":
            self.stopped = self.stopped or kw.get("why")
        return {"ok": True}


# ---- the desktop ------------------------------------------------------------------------------------------------------
class MacDesktop:
    """Screen points, the main display only. Every window row: {app, name, bundle, title, rect [l,t,r,b], foreground,
    pid, wid}."""

    def __init__(self, helper):
        self.h = helper
        self._size = None
        self._bar = None

    # -- looking
    def size(self):
        if self._size is None:
            r = self.h.call("size")
            self._size = (int(r["w"]), int(r["h"]))
        return self._size

    def cursor(self):
        r = self.h.call("cursor")
        return int(r["x"]), int(r["y"])

    def windows(self):
        out = []
        for w in self.h.call("windows").get("windows", []):
            w = dict(w)
            w["app"] = mac_app_id(w.get("bundle") or "", w.get("name") or "")
            out.append(w)
        return out

    def foreground(self):
        ws = self.windows()
        fg = next((w for w in ws if w.get("foreground")), None)
        return fg or {"app": "finder", "title": "桌面", "name": "访达"}

    def window_at(self, x, y):
        for w in self.windows():                                    # front to back
            l, t, r, b = w.get("rect") or (0, 0, 0, 0)
            if l <= x < r and t <= y < b:
                return w
        return {"app": "finder", "title": "桌面", "name": "访达"}

    def perms(self):
        return self.h.call("perms")

    def capture(self, wids, crop=None, width=1280, quality=0.75):
        kw = {"wids": list(wids), "width": int(width), "quality": quality}
        if crop:
            kw["crop"] = [float(v) for v in crop]
        r = self.h.call("capture", **kw)
        return r["jpeg"], int(r.get("w") or 0), int(r.get("h") or 0)

    def ocr(self, wids, crop=None):
        kw = {"wids": list(wids)}
        if crop:
            kw["crop"] = [float(v) for v in crop]
        return self.h.call("ocr", **kw).get("lines", [])

    def tree(self, pid, max_nodes=250):
        return self.h.call("ax_tree", pid=int(pid), max=int(max_nodes))

    def focused_is_password(self):
        return bool(self.h.call("secure").get("secure"))

    def status(self):
        return self.h.call("status").get("stopped")

    # -- acting
    def click(self, x, y, button="left", count=1, mods=()):
        self.h.call("click", x=x, y=y, button=button, count=count, mods=list(mods))

    def move(self, x, y):
        self.h.call("move", x=x, y=y)

    def drag(self, x1, y1, x2, y2):
        self.h.call("drag", x1=x1, y1=y1, x2=x2, y2=y2)

    def scroll(self, x, y, dx, dy):
        self.h.call("scroll", x=x, y=y, dx=dx, dy=dy)

    def type_text(self, text):
        self.h.call("type", text=text)

    def key_code(self, code, mods):
        self.h.call("key", code=int(code), mods=list(mods))

    def press(self, pid, eid):
        return self.h.call("ax_press", pid=int(pid), id=str(eid))

    def set_value(self, pid, eid, text):
        return self.h.call("ax_set", pid=int(pid), id=str(eid), value=text)

    def launch(self, aid, bundle=None):
        if not bundle:
            bundle = next((b for b, a in BUNDLE_IDS.items() if a == aid), None)
        if bundle:
            self.h.call("launch", bundle=bundle)
            return
        r = subprocess.run(["open", "-a", aid], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise HelperError("打不开应用 %s" % aid)

    def activate(self, pid):
        self.h.call("activate", pid=int(pid))

    def ask_perm(self, which):
        """macOS's own prompt for ONE permission ("accessibility" / "screen") of the helper app."""
        self.h.call("ask_perms", which=which)

    def relaunch(self):
        """Start the helper anew (a new 屏幕录制 grant shows only then) and put its red bar back."""
        restart = getattr(self.h, "restart", None)
        if restart:
            restart()
            if self._bar:
                self.overlay(*self._bar)

    def overlay(self, on=True, text=None):
        self._bar = (True, text) if on else None
        kw = {"on": bool(on)}
        if text:
            kw["text"] = text
        try:
            self.h.call("overlay", **kw)
        except OSError:
            pass

    def stop(self, why):
        try:
            self.h.call("stop", why=why)
        except OSError:
            pass
