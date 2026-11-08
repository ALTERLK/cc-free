"""desktop.py - G9: the desktop under the model's hands. Two implementations with the same methods:

  WinDesktop   the real Windows desktop (primary monitor), only ctypes + Pillow (both in Anaconda): physical pixels
               (the process is made DPI aware first), SendInput for the mouse and keyboard
  FakeDesktop  a drawn desktop for tests: windows from a JSON spec, every action recorded (and appended to a log file),
               nothing on the real screen is touched

Coordinates here are always PHYSICAL screen pixels; computer_mcp.py converts the model's screenshot coordinates."""
import ctypes
import json
import os
import re
import sys
import time

try:
    from PIL import Image, ImageDraw
except ImportError:                                    # Anaconda has it; a clear message otherwise
    Image = ImageDraw = None

BLOCKED_APPS = {
    # typing into these runs commands / changes the system without cc-free's command checks: never granted
    "cmd": "命令提示符", "powershell": "PowerShell", "pwsh": "PowerShell", "windowsterminal": "Windows 终端", "wt": "Windows 终端",
    "conhost": "控制台", "openconsole": "控制台", "regedit": "注册表编辑器", "taskmgr": "任务管理器", "mmc": "管理控制台",
    "wsl": "WSL", "bash": "bash", "mintty": "Git Bash",
}
# windows that probably SHOW a secret: blacked out in every screenshot / zoom, and never clicked, typed or keyed into
# (G9 real run 2026-11-25: Notepad reopened the user's endpoint.env tab and the model typed into it)
SECRET_APPS = {"keepass": "KeePass", "keepassxc": "KeePassXC", "1password": "1Password", "bitwarden": "Bitwarden",
               "dashlane": "Dashlane", "lastpass": "LastPass", "credentialuibroker": "Windows 凭据"}
SECRET_TITLE = re.compile(
    r"endpoint\.env|(?:^|[\s\\/*\"'(\[])\.env(?:\.[\w-]+)?\b|\b[\w.-]+\.env\b|"
    r"\.(?:key|pem|pfx|p12|ppk|kdbx|keystore|jks|token|secret|secrets)\b|"
    r"\bid_(?:rsa|dsa|ecdsa|ed25519)\b|\bcredentials?\b|\bsecrets?\.(?:json|ya?ml|toml|txt|ini)\b|"
    r"\bpasswords?\.(?:txt|csv|xlsx?|docx?|json)\b|[\\/]\.(?:ssh|aws|gnupg)[\\/]|[\\/]\.cc-free[\\/]keys\b|"
    r"api[_ -]?keys?|密码本|密钥", re.I)


def secret_reason(info):
    """Why a window must be hidden from the model ('' when it need not be)."""
    app, title = (info or {}).get("app") or "", (info or {}).get("title") or ""
    if app in SECRET_APPS:
        return "%s（密码管理器）" % SECRET_APPS[app]
    m = SECRET_TITLE.search(title)
    return "标题里有「%s」，看起来打开着密钥 / 密码文件" % m.group(0).strip(" \\/*\"'([") if m else ""


ALIASES = {"记事本": "notepad", "画图": "mspaint", "计算器": "calculatorapp", "calc": "calculatorapp",
           "文件资源管理器": "explorer", "资源管理器": "explorer", "写字板": "wordpad", "edge": "msedge",
           "chrome": "chrome", "微信": "weixin", "word": "winword", "excel": "excel", "powerpoint": "powerpnt"}


def app_id(name):
    """'C:\\Windows\\notepad.exe' / 'Notepad.exe' / '记事本' -> 'notepad'."""
    n = (name or "").strip().strip('"')
    n = n.replace("/", "\\").split("\\")[-1].strip().lower()
    if n.endswith(".exe"):
        n = n[:-4]
    return ALIASES.get(n, n)


# =====================================================================================================================
# the real desktop
# =====================================================================================================================
if sys.platform == "win32":
    from ctypes import wintypes as W

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:
        dwmapi = None
    shell32 = ctypes.WinDLL("shell32")
    try:
        imm32 = ctypes.WinDLL("imm32")
        imm32.ImmGetDefaultIMEWnd.restype = W.HWND
        imm32.ImmGetDefaultIMEWnd.argtypes = [W.HWND]
    except OSError:
        imm32 = None

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", W.DWORD), ("wParamL", W.WORD), ("wParamH", W.WORD)]

    class _INPUTU(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", W.DWORD), ("u", _INPUTU)]

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("flags", W.DWORD), ("hwndActive", W.HWND), ("hwndFocus", W.HWND),
                    ("hwndCapture", W.HWND), ("hwndMenuOwner", W.HWND), ("hwndMoveSize", W.HWND), ("hwndCaret", W.HWND),
                    ("rcCaret", W.RECT)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    user32.GetForegroundWindow.restype = W.HWND
    user32.WindowFromPoint.restype = W.HWND
    user32.WindowFromPoint.argtypes = [W.POINT]
    user32.GetAncestor.restype = W.HWND
    user32.GetAncestor.argtypes = [W.HWND, ctypes.c_uint]
    user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    user32.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    user32.GetWindowLongW.argtypes = [W.HWND, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [W.HWND]
    user32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    user32.EnumChildWindows.argtypes = [W.HWND, WNDENUMPROC, W.LPARAM]
    user32.GetGUIThreadInfo.argtypes = [W.DWORD, ctypes.POINTER(GUITHREADINFO)]
    user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.IsWindow.argtypes = [W.HWND]
    user32.WaitForInputIdle.argtypes = [W.HANDLE, W.DWORD]
    user32.WaitForInputIdle.restype = W.DWORD
    user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
    user32.MapVirtualKeyW.restype = ctypes.c_uint
    user32.SendMessageTimeoutW.argtypes = [W.HWND, ctypes.c_uint, W.WPARAM, W.LPARAM, ctypes.c_uint, ctypes.c_uint,
                                           ctypes.POINTER(ctypes.c_size_t)]
    kernel32.OpenProcess.restype = W.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]

VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "cmd": 0x5B, "super": 0x5B, "meta": 0x5B,
      "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
      "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "pgup": 0x21, "pgdn": 0x22,
      "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "space": 0x20, "capslock": 0x14, "printscreen": 0x2C,
      "menu": 0x5D, "apps": 0x5D, "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
      "minus": 0xBD, "plus": 0xBB, "equal": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF, "backslash": 0xDC,
      "semicolon": 0xBA, "quote": 0xDE, "bracketleft": 0xDB, "bracketright": 0xDD, "backquote": 0xC0}
VK.update({"f%d" % i: 0x6F + i for i in range(1, 25)})
VK.update({c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"})
VK.update({"-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD, "`": 0xC0})
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D}
MODIFIERS = {"ctrl", "control", "alt", "shift", "win", "cmd", "super", "meta"}


def parse_combo(combo):
    """'ctrl+shift+s' -> [0x11, 0x10, 0x53]; raises ValueError on an unknown key."""
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+")]
    if not parts or any(not p for p in parts):
        raise ValueError("组合键写法不对：%r（例：ctrl+s、alt+f4、enter）" % combo)
    out = []
    for p in parts:
        if p not in VK:
            raise ValueError("不认识的键：%r" % p)
        out.append(VK[p])
    return out


class WinDesktop:
    fake = False

    def __init__(self):
        self._dpi()
        self._ime_closed = set()                 # IME windows type_text switched off (restore_ime puts them back)

    @staticmethod
    def _dpi():
        try:
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):        # per monitor v2
                return
        except (AttributeError, OSError):
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            user32.SetProcessDPIAware()

    # ---- seeing ---------------------------------------------------------------------------------------------------------
    def size(self):
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    def screenshot(self):
        from PIL import ImageGrab
        w, h = self.size()
        return ImageGrab.grab(bbox=(0, 0, w, h)).convert("RGB")

    def cursor(self):
        p = W.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def _exe(self, pid):
        h = kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = W.DWORD(1024)
            return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
        finally:
            kernel32.CloseHandle(h)

    def _pid(self, hwnd):
        pid = W.DWORD()
        tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value, tid

    def _title(self, hwnd):
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def _class(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _app_of(self, hwnd):
        """The app id of a top-level window. A store app's frame belongs to ApplicationFrameHost: use its content's."""
        pid, _ = self._pid(hwnd)
        exe = self._exe(pid)
        app = app_id(exe)
        if app == "applicationframehost":
            found = []

            def cb(child, _):
                cp, _t = self._pid(child)
                if cp != pid:
                    found.append(cp)
                    return False
                return True
            user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
            if found:
                exe = self._exe(found[0]) or exe
                app = app_id(exe)
        return app, exe, pid

    def _info(self, hwnd):
        if not hwnd:
            return {"app": "", "title": "", "pid": 0}
        root = user32.GetAncestor(hwnd, 2) or hwnd                                  # GA_ROOT
        app, exe, pid = self._app_of(root)
        r = W.RECT()
        user32.GetWindowRect(root, ctypes.byref(r))
        return {"app": app, "exe": os.path.basename(exe), "title": self._title(root), "pid": pid,
                "rect": [r.left, r.top, r.right, r.bottom], "class": self._class(root), "hwnd": int(root)}

    def foreground(self):
        return self._info(user32.GetForegroundWindow())

    def window_at(self, x, y):
        return self._info(user32.WindowFromPoint(W.POINT(int(x), int(y))))

    def windows(self):
        out = []

        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or not self._title(hwnd):
                return True
            if user32.GetWindowLongW(hwnd, -20) & 0x80:                              # WS_EX_TOOLWINDOW
                return True
            if dwmapi is not None:
                cloaked = ctypes.c_int(0)
                dwmapi.DwmGetWindowAttribute(W.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
                if cloaked.value:
                    return True
            out.append(self._info(hwnd))
            return True
        user32.EnumWindows(WNDENUMPROC(cb), 0)
        fg = user32.GetForegroundWindow()
        fg_root = int(user32.GetAncestor(fg, 2) or 0) if fg else 0
        for w in out:
            w["foreground"] = w.get("hwnd") == fg_root
        return out

    def focused_is_password(self):
        """True when the keyboard focus is a standard Windows password box (an Edit with ES_PASSWORD)."""
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        _, tid = self._pid(fg)
        gi = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if not user32.GetGUIThreadInfo(tid, ctypes.byref(gi)) or not gi.hwndFocus:
            return False
        cls = self._class(gi.hwndFocus).lower()
        return ("edit" in cls) and bool(user32.GetWindowLongW(gi.hwndFocus, -16) & 0x20)

    # ---- acting ---------------------------------------------------------------------------------------------------------
    def _send(self, items):
        arr = (INPUT * len(items))(*items)
        n = user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
        if n != len(items):
            raise OSError("Windows 没接受这次输入（可能前台是管理员权限的窗口，或者锁屏了）")

    def _mouse(self, flags, data=0):
        return INPUT(type=0, u=_INPUTU(mi=MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))

    def _key(self, vk, up=False, scan=0, unicode=False):
        if not unicode and not scan:
            scan = user32.MapVirtualKeyW(vk, 0) & 0xFF                     # MAPVK_VK_TO_VSC
        flags = (2 if up else 0) | (4 if unicode else 0) | (1 if (vk in EXTENDED and not unicode) else 0)
        return INPUT(type=1, u=_INPUTU(ki=KEYBDINPUT(0 if unicode else vk, scan, flags, 0, 0)))

    def move(self, x, y):
        user32.SetCursorPos(int(x), int(y))

    def click(self, x, y, button="left", count=1, modifiers=()):
        down, up = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}[button]
        self.move(x, y)
        time.sleep(0.03)
        mods = [VK[m] for m in modifiers]
        if mods:
            self._send([self._key(v) for v in mods])
        for i in range(count):
            self._send([self._mouse(down), self._mouse(up)])
            if i + 1 < count:
                time.sleep(0.06)
        if mods:
            self._send([self._key(v, up=True) for v in reversed(mods)])

    def drag(self, x1, y1, x2, y2):
        self.move(x1, y1)
        time.sleep(0.05)
        self._send([self._mouse(0x2)])
        steps = 12
        for i in range(1, steps + 1):
            self.move(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)
            time.sleep(0.02)
        self._send([self._mouse(0x4)])

    def scroll(self, x, y, dx, dy):
        self.move(x, y)
        time.sleep(0.03)
        if dy:
            self._send([self._mouse(0x0800, -120 * dy)])                    # down = positive dy = negative wheel
        if dx:
            self._send([self._mouse(0x1000, 120 * dx)])

    def _ime_window(self):
        """The default IME window of the focused control in front (None when there is none)."""
        if imm32 is None:
            return None
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        _, tid = self._pid(fg)
        gi = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        target = gi.hwndFocus if user32.GetGUIThreadInfo(tid, ctypes.byref(gi)) and gi.hwndFocus else fg
        return imm32.ImmGetDefaultIMEWnd(target) or None

    def _ime(self, ime, cmd, value=0):
        """WM_IME_CONTROL to another process's IME window (IMC_GETOPENSTATUS 5 / IMC_SETOPENSTATUS 6); None on timeout."""
        res = ctypes.c_size_t(0)
        if not user32.SendMessageTimeoutW(ime, 0x0283, cmd, value, 0x0002, 500, ctypes.byref(res)):   # SMTO_ABORTIFHUNG
            return None
        return res.value

    def type_text(self, text):
        """Types through SendInput (KEYEVENTF_UNICODE). An open input method (e.g. Microsoft Pinyin in Chinese mode) turns
        injected letters into composition junk ("cccc", "。") and swallows the keys after them, so it is switched off
        and stays off while computer control runs: the app may still be reading its input queue when this returns, and
        switching the IME back on then would eat the rest (G9 real-desktop check 2026-11-25). restore_ime() puts every
        one back when computer control ends or is stopped."""
        ime = self._ime_window()
        if ime and self._ime(ime, 5) == 1:
            if self._ime(ime, 6, 0) is not None:
                self._ime_closed.add(ime)
            for _ in range(10):                                            # the switch can take a moment to apply
                time.sleep(0.05)
                if self._ime(ime, 5) != 1:
                    break
            time.sleep(0.1)
        self._type_raw(text)                                               # returns once the app has taken it in

    def restore_ime(self):
        """Switch the input methods closed by type_text back on (windows that are gone are skipped)."""
        for ime in list(self._ime_closed):
            self._ime_closed.discard(ime)
            if user32.IsWindow(ime):
                self._ime(ime, 6, 1)

    def wait_idle(self, timeout_ms=3000):
        """Wait until the app in front has taken in everything sent to it (WaitForInputIdle). Win11 Notepad reads its
        input slowly: without this a tool reported "done" while keys were still queued, and they later landed in a
        dialog that popped up in between (G9 real-desktop check 2026-11-25). Returns True when the app is idle."""
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        pid, _ = self._pid(fg)
        h = None
        for access in (0x0400 | 0x00100000, 0x1000 | 0x00100000):   # QUERY_INFORMATION / QUERY_LIMITED + SYNCHRONIZE
            h = kernel32.OpenProcess(access, False, pid)
            if h:
                break
        if not h:
            time.sleep(min(1.0, timeout_ms / 1000.0))
            return False
        try:
            return user32.WaitForInputIdle(h, int(timeout_ms)) == 0
        finally:
            kernel32.CloseHandle(h)

    def _type_raw(self, text):
        """One character per SendInput call, 30 ms apart: a batch of KEYEVENTF_UNICODE events made Win11 Notepad drop
        or repeat characters ("abc" -> "ccc")."""
        n = 0
        for ch in text:
            if ch == "\r":
                continue
            if ch == "\n":
                items = [self._key(0x0D), self._key(0x0D, up=True)]
            elif ch == "\t":
                items = [self._key(0x09), self._key(0x09, up=True)]
            else:
                items = []
                b = ch.encode("utf-16-le")
                for i in range(0, len(b), 2):                                # surrogate pairs: two units
                    u = int.from_bytes(b[i:i + 2], "little")
                    items += [self._key(0, scan=u, unicode=True), self._key(0, scan=u, unicode=True, up=True)]
            self._send(items)
            n += 1
            time.sleep(0.03)                      # 12 ms lost Chinese characters in Win11 Notepad, 40 ms did not
            if n % 10 == 0:
                self.wait_idle(1500)
        self.wait_idle(5000)
        self.settle()

    def _focus_text_len(self):
        """WM_GETTEXTLENGTH of the focused control in front (None when it does not answer within 200 ms)."""
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        _, tid = self._pid(fg)
        gi = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        target = gi.hwndFocus if user32.GetGUIThreadInfo(tid, ctypes.byref(gi)) and gi.hwndFocus else fg
        res = ctypes.c_size_t(0)
        if not user32.SendMessageTimeoutW(target, 0x000E, 0, 0, 0x0002, 200, ctypes.byref(res)):
            return None
        return (target, res.value)

    def settle(self, timeout=6.0, quiet=0.4):
        """Wait until the focused control's text stops changing for `quiet` seconds. WaitForInputIdle only waits for a
        process's first idle after it starts, so for a running Win11 Notepad it returned at once while characters were
        still queued; the last "。" and the Ctrl+S after it were then lost (G9 typing check 2026-11-25, run 5).
        Controls without text (length stays 0) just wait `quiet`. Returns True when it settled in time."""
        end = time.time() + timeout
        last, since = self._focus_text_len(), time.time()
        while time.time() < end:
            time.sleep(0.05)
            now = self._focus_text_len()
            if now != last:
                last, since = now, time.time()
            elif time.time() - since >= quiet:
                return True
        return False

    def key(self, vks):
        self.settle(3.0, 0.25)                                             # typing still arriving would mix with the combo
        self._send([self._key(v) for v in vks] + [self._key(v, up=True) for v in reversed(vks)])
        self.wait_idle(3000)
        self.settle(3.0, 0.25)

    def launch(self, app):
        r = shell32.ShellExecuteW(None, "open", app if "." in app else app + ".exe", None, None, 1)
        if r <= 32:
            raise OSError("打不开 %s（Windows 返回 %d）" % (app, r))

    def keys_down(self, vks):
        return all(user32.GetAsyncKeyState(v) & 0x8000 for v in vks)


# =====================================================================================================================
# the fake desktop (tests)
# =====================================================================================================================
class FakeDesktop:
    """spec: {"screen": [w, h], "windows": [{"app", "title", "rect": [l, t, r, b], "password": bool}], "foreground": i,
    "cursor": [x, y], "launch_titles": {app: title}}. Windows are listed top first. Actions go to self.actions and, with `log`, to a JSON-lines file."""
    fake = True

    def __init__(self, spec, log=None):
        self.w, self.h = spec.get("screen") or [2560, 1440]
        self.wins = [dict(w, text=w.get("text", "")) for w in spec.get("windows") or []]
        self.fg = spec.get("foreground", 0 if self.wins else None)
        self.cur = list(spec.get("cursor") or [self.w // 2, self.h // 2])
        self.log, self.actions, self.down = log, [], set(spec.get("keys_down") or [])
        self.launch_titles = spec.get("launch_titles") or {}

    def _rec(self, **a):
        self.actions.append(a)
        if self.log:
            with open(self.log, "a", encoding="utf-8") as f:
                f.write(json.dumps(a, ensure_ascii=False) + "\n")

    def size(self):
        return self.w, self.h

    def screenshot(self):
        im = Image.new("RGB", (self.w, self.h), (40, 44, 52))
        d = ImageDraw.Draw(im)
        for i, w in reversed(list(enumerate(self.wins))):
            l, t, r, b = w["rect"]
            d.rectangle([l, t, r, b], fill=(235, 235, 235) if i == self.fg else (200, 200, 200), outline=(0, 0, 0))
            d.rectangle([l, t, r, t + 30], fill=(60, 110, 200))
            d.text((l + 8, t + 8), "%s [%s]" % (w["title"].encode("ascii", "replace").decode(), w["app"]), fill=(255, 255, 255))
            d.text((l + 8, t + 40), (w.get("text") or "").encode("ascii", "replace").decode()[-200:], fill=(0, 0, 0))
        return im

    def cursor(self):
        return tuple(self.cur)

    def _info(self, i):
        if i is None or i >= len(self.wins):
            return {"app": "explorer", "exe": "explorer.exe", "title": "桌面", "pid": 1, "rect": [0, 0, self.w, self.h]}
        w = self.wins[i]
        return {"app": app_id(w["app"]), "exe": app_id(w["app"]) + ".exe", "title": w["title"], "pid": 1000 + i,
                "rect": list(w["rect"])}

    def _at(self, x, y):
        for i, w in enumerate(self.wins):
            l, t, r, b = w["rect"]
            if l <= x < r and t <= y < b:
                return i
        return None

    def foreground(self):
        return self._info(self.fg)

    def window_at(self, x, y):
        return self._info(self._at(x, y))

    def windows(self):
        return [dict(self._info(i), foreground=(i == self.fg)) for i in range(len(self.wins))]

    def focused_is_password(self):
        return bool(self.fg is not None and self.fg < len(self.wins) and self.wins[self.fg].get("password"))

    def move(self, x, y):
        self.cur = [int(x), int(y)]
        self._rec(kind="move", x=int(x), y=int(y))

    def click(self, x, y, button="left", count=1, modifiers=()):
        self.cur = [int(x), int(y)]
        i = self._at(x, y)
        if i is not None:
            self.wins.insert(0, self.wins.pop(i))                           # comes to the front
            self.fg = 0
        self._rec(kind="click", x=int(x), y=int(y), button=button, count=count, modifiers=list(modifiers),
                  app=self.foreground()["app"])

    def drag(self, x1, y1, x2, y2):
        self.cur = [int(x2), int(y2)]
        self._rec(kind="drag", x1=int(x1), y1=int(y1), x2=int(x2), y2=int(y2))

    def scroll(self, x, y, dx, dy):
        self.cur = [int(x), int(y)]
        self._rec(kind="scroll", x=int(x), y=int(y), dx=dx, dy=dy)

    def type_text(self, text):
        if self.fg is not None and self.fg < len(self.wins):
            self.wins[self.fg]["text"] += text
        self._rec(kind="type", text=text, app=self.foreground()["app"])

    def key(self, vks):
        self._rec(kind="key", vks=list(vks), app=self.foreground()["app"])

    def launch(self, app):
        aid = app_id(app)
        self.wins.insert(0, {"app": aid, "title": self.launch_titles.get(aid) or "%s (started)" % aid, "rect": [100, 100, 900, 700], "text": ""})
        self.fg = 0
        self._rec(kind="launch", app=app_id(app))

    def keys_down(self, vks):
        return all(v in self.down for v in vks)

    def restore_ime(self):
        self._rec(kind="restore_ime")
