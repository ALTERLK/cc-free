#!/usr/bin/env python3
"""g9_live_desktop.py - G9 acceptance on the REAL desktop, with NO model (free). It takes over the mouse and keyboard for
about 15 seconds: do not touch them while it runs.

It starts its own small test window ("cc-free G9 测试窗口", a text box; Ctrl+S saves the text to a file) and cc-free's
computer_mcp.py in real mode (red bar, stop key), then talks to the server like the engine does:
  list_windows -> click on a window that is NOT granted (must be refused) -> request_access for the test window's app ->
  click into the text box -> type -> ctrl+s -> screenshot (the red bar must NOT be in it; the picture is only analysed in
  memory, never saved) -> Ctrl+Alt+Q pressed (the server must stop) -> a second server: mouse into the top-left corner
  (must stop too).
Results: g0\\results\\g9_live.json (no screen content in it: sizes, colours counted, texts of the test window only)."""
import base64
import ctypes
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.normpath(os.path.join(HERE, "..", "computer", "computer_mcp.py"))
OUT = os.path.join(HERE, "results", "g9_live.json")
TITLE = "cc-free G9 测试窗口"
TEXT = "hello 你好 G9 ✓"
R = {}

WINDOW = r'''
import ctypes, sys, tkinter as tk
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass
out = sys.argv[1]
root = tk.Tk()
root.title(%r)
root.geometry("900x500+300+300")
root.attributes("-topmost", True)
t = tk.Text(root, font=("Microsoft YaHei UI", 14))
t.pack(fill="both", expand=True)
def save(e=None):
    with open(out, "w", encoding="utf-8") as f:
        f.write(t.get("1.0", "end-1c"))
    return "break"
root.bind("<Control-s>", save)
root.after(60000, root.destroy)
root.mainloop()
''' % TITLE


class Server:
    def __init__(self, *args):
        self.p = subprocess.Popen([sys.executable, "-I", "-X", "utf8", SERVER] + list(args), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})

    def rpc(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("server ended: " + (self.p.stderr.read() or "")[:500])
            m = json.loads(line)
            if m.get("id") == self.n:
                return m.get("result") or m

    def call(self, name, args=None):
        r = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        txt = " ".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")
        imgs = [c["data"] for c in r.get("content") or [] if c.get("type") == "image"]
        return bool(r.get("isError")), txt, imgs

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except Exception:
            self.p.kill()


def press_stop_key():
    """Ctrl+Alt+Q through SendInput, as if the user pressed it."""
    from ctypes import wintypes as W

    class KI(ctypes.Structure):
        _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD), ("extra", ctypes.c_size_t)]

    class U(ctypes.Union):
        _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]

    class INP(ctypes.Structure):
        _fields_ = [("type", W.DWORD), ("u", U)]
    seq = [(0x11, 0), (0x12, 0), (0x51, 0)]
    items = [INP(1, U(ki=KI(v, 0, 0, 0, 0))) for v, _ in seq]
    for it in items:
        ctypes.windll.user32.SendInput(1, ctypes.byref(it), ctypes.sizeof(INP))
    time.sleep(0.4)
    for v, _ in reversed(seq):
        it = INP(1, U(ki=KI(v, 0, 2, 0, 0)))
        ctypes.windll.user32.SendInput(1, ctypes.byref(it), ctypes.sizeof(INP))


def red_pixels(b64, box):
    from PIL import Image
    im = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB").crop(box)
    return sum(1 for r, g, b in im.getdata() if r > 180 and g < 90 and b < 80)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="cc-free-g9-")
    saved = os.path.join(tmp, "saved.txt")
    win = subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-c", WINDOW, saved])
    srv = srv2 = None
    try:
        time.sleep(2.0)
        srv = Server()
        time.sleep(1.0)                                     # the red bar is up
        err, txt, _ = srv.call("list_windows")
        rows = json.loads(txt)["windows"]
        me = next((w for w in rows if w["title"] == TITLE), None)
        R["test_window"] = me and {k: me[k] for k in ("app", "rect", "foreground")}
        other = next((w for w in rows if w["title"] != TITLE and w.get("rect") and not w.get("blocked")), None)
        if other:                                          # a window that is not granted: refused, nothing clicked
            l, t, r, b = other["rect"]
            err, txt, _ = srv.call("click", {"x": max(5, (l + r) // 2), "y": max(5, t + 10)})
            R["click_not_granted"] = {"refused": err, "said": txt[:120]}
        err, txt, _ = srv.call("request_access", {"apps": [me["app"]], "reason": "test"})
        R["grant"] = txt[:120]
        l, t, r, b = me["rect"]
        err, txt, _ = srv.call("click", {"x": (l + r) // 2, "y": (t + b) // 2})
        R["click"] = {"error": err, "said": txt[:120]}
        err, txt, _ = srv.call("type", {"text": TEXT})
        R["type"] = {"error": err, "said": txt[:120]}
        err, txt, _ = srv.call("key", {"keys": "ctrl+s"})
        R["key"] = {"error": err, "said": txt[:120]}
        time.sleep(0.5)
        try:
            with open(saved, encoding="utf-8") as f:
                R["saved_text"] = f.read()
        except OSError:
            R["saved_text"] = None
        R["typed_ok"] = R["saved_text"] == TEXT
        err, txt, imgs = srv.call("screenshot")
        R["screenshot"] = {"error": err, "said": txt[:80]}
        if imgs:
            from PIL import Image
            w, h = Image.open(io.BytesIO(base64.b64decode(imgs[0]))).size
            R["screenshot"]["size"] = [w, h]
            R["screenshot"]["red_pixels_in_bar_area"] = red_pixels(imgs[0], (w // 2 - 250, 0, w // 2 + 250, 30))
        # the stop key
        press_stop_key()
        time.sleep(0.3)
        err, txt, _ = srv.call("list_windows")
        R["after_stop_key"] = {"error": err, "stopped": "[cc-free:computer-stopped]" in txt, "said": txt[:120]}
        srv.close()
        srv = None
        # the corner
        srv2 = Server("--no-overlay")
        ctypes.windll.user32.SetCursorPos(0, 0)
        time.sleep(0.2)
        err, txt, _ = srv2.call("screenshot")
        R["after_corner"] = {"error": err, "stopped": "[cc-free:computer-stopped]" in txt, "said": txt[:120]}
        ctypes.windll.user32.SetCursorPos(600, 500)
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        for s in (srv, srv2):
            if s:
                s.close()
        win.kill()
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        try:
            os.remove(saved)
            os.rmdir(tmp)
        except OSError:
            pass
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
