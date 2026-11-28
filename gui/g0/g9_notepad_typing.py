#!/usr/bin/env python3
"""g9_notepad_typing.py - free (no model) diagnosis on the REAL desktop: why is typing into Windows 11 Notepad slow and why
did Chinese turn into "。"? Uses the keyboard for up to ~90 s: do not touch it while it runs.

Safety: refuses to start while Notepad is already running (its window may hold the user's own tabs). It opens a NEW empty
file in a temp folder with Notepad, checks before EVERY key that the window in front is that file, and closes the tab at
the end (the file is saved, so nothing is asked). Nothing from the screen is captured.

For each line it clears the file (Ctrl+A, Delete), types it with computer_mcp's own typing (desktop.WinDesktop), presses
Ctrl+S and times how long until the file on disk holds exactly that line (timeout 20 s): ASCII, Chinese, mixed.
First run (before the fix): Ctrl combos arrived as plain letters and the open Pinyin IME turned ASCII into "cccc".
It also records the keyboard layout and IME state of Notepad's input thread before and after (the typing closes the IME
for its duration and opens it again).
Results: g0\\results\\g9_typing.json"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as W

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "computer"))
from desktop import WinDesktop, parse_combo  # noqa: E402

OUT = os.path.join(HERE, "results", "g9_typing.json")
ASCII = "hello cc-free 12345 abc"
CJK = "你好，记事本打字测试。"
MIXED = "cc-free G9 验收：GLM 在记事本里写下了这一行。"
u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
imm = ctypes.windll.imm32
R = {"methods": {}}


class Abort(Exception):
    pass


def notepad_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq notepad.exe", "/FO", "CSV", "/NH"], capture_output=True,
                         encoding="mbcs", errors="replace").stdout or ""
    return "notepad.exe" in out.lower()


def front_title():
    h = u32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    u32.GetWindowTextW(h, buf, 512)
    return h, buf.value


def ensure_front(name):
    h, t = front_title()
    if name not in t:
        raise Abort("前台不是测试文件（%r），停止" % t)
    return h


def read(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def wait_saved(path, want, t0, timeout=20.0):
    last = None
    while time.time() - t0 < timeout:
        last = read(path)
        if last == want:
            return round(time.time() - t0, 2), last
        time.sleep(0.1)
    return None, last


def focus_hwnd(h):
    class GTI(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("flags", W.DWORD), ("hwndActive", W.HWND), ("hwndFocus", W.HWND),
                    ("hwndCapture", W.HWND), ("hwndMenuOwner", W.HWND), ("hwndMoveSize", W.HWND), ("hwndCaret", W.HWND),
                    ("rcCaret", W.RECT)]
    tid = u32.GetWindowThreadProcessId(h, None)
    g = GTI(cbSize=ctypes.sizeof(GTI))
    u32.GetGUIThreadInfo(tid, ctypes.byref(g))
    return g.hwndFocus or h, tid


def class_name(h):
    buf = ctypes.create_unicode_buffer(256)
    u32.GetClassNameW(h, buf, 256)
    return buf.value


def ime_state(h):
    u32.SendMessageW.restype = ctypes.c_ssize_t
    imm.ImmGetDefaultIMEWnd.restype = W.HWND
    ime = imm.ImmGetDefaultIMEWnd(h)
    st = {"layout": None, "ime_window": bool(ime)}
    tid = u32.GetWindowThreadProcessId(h, None)
    u32.GetKeyboardLayout.restype = ctypes.c_void_p
    st["layout"] = hex((u32.GetKeyboardLayout(tid) or 0) & 0xFFFFFFFF)
    if ime:
        st["ime_open"] = u32.SendMessageW(ime, 0x283, 5, 0)          # WM_IME_CONTROL, IMC_GETOPENSTATUS
        st["conversion_mode"] = u32.SendMessageW(ime, 0x283, 1, 0)  # IMC_GETCONVERSIONMODE (bit 0 = native / Chinese)
    return st


# ---- clipboard (text only) ------------------------------------------------------------------------------------------
CF_UNICODETEXT = 13


def clip_formats():
    fmts, f = [], 0
    if not u32.OpenClipboard(None):
        return None
    try:
        while True:
            f = u32.EnumClipboardFormats(f)
            if not f:
                break
            fmts.append(f)
    finally:
        u32.CloseClipboard()
    return fmts


def clip_get():
    u32.GetClipboardData.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    if not u32.OpenClipboard(None):
        return None
    try:
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = k32.GlobalLock(ctypes.c_void_p(h))
        try:
            return ctypes.wstring_at(p)
        finally:
            k32.GlobalUnlock(ctypes.c_void_p(h))
    finally:
        u32.CloseClipboard()


def clip_set(text):
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    u32.SetClipboardData.argtypes = [W.UINT, ctypes.c_void_p]
    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    for _ in range(20):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise Abort("打不开剪贴板")
    try:
        u32.EmptyClipboard()
        if text is None:
            return
        h = k32.GlobalAlloc(0x0002, len(data))
        p = k32.GlobalLock(ctypes.c_void_p(h))
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(ctypes.c_void_p(h))
        u32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        u32.CloseClipboard()


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if notepad_running():
        print("记事本还开着（里面可能有你自己的标签）。为了安全，请先关掉它再运行。")
        return 3
    d = WinDesktop()
    tmp = tempfile.mkdtemp(prefix="cc-free-typing-")
    name = "cc-free-typing-test.txt"
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write("")
    opened = False
    try:
        subprocess.Popen(["notepad.exe", path])
        for _ in range(50):
            time.sleep(0.2)
            if name in front_title()[1]:
                opened = True
                break
        if not opened:
            raise Abort("记事本没有在前台打开测试文件：%r" % front_title()[1])
        time.sleep(1.0)
        h = ensure_front(name)
        fh, tid = focus_hwnd(h)
        R["focus_class"] = class_name(fh)
        R["ime"] = ime_state(fh)

        def clear():
            ensure_front(name)
            d.key(parse_combo("ctrl+a"))
            time.sleep(0.1)
            ensure_front(name)
            d.key(parse_combo("delete"))
            time.sleep(0.2)

        def run(label, text, send):
            clear()
            ensure_front(name)
            t0 = time.time()
            send(text)
            sent = round(time.time() - t0, 2)
            ensure_front(name)
            d.key(parse_combo("ctrl+s"))
            secs, got = wait_saved(path, text, t0)
            R["methods"][label] = {"sent_in_s": sent, "saved_correct_after_s": secs, "file_text": got, "expected": text}
            if secs is None:                                   # let a slow queue drain before the next method
                time.sleep(3)

        run("fixed-ascii", ASCII, d.type_text)              # computer_mcp's typing after the 2026-11-25 fix
        run("fixed-cjk", CJK, d.type_text)
        run("fixed-mixed", MIXED, d.type_text)
        R["ime_during"] = ime_state(focus_hwnd(ensure_front(name))[0])
    except Abort as e:
        R["abort"] = str(e)
    finally:
        if opened and name in front_title()[1]:
            if read(path) is not None:
                d.key(parse_combo("ctrl+s"))
                time.sleep(0.5)
            if name in front_title()[1]:
                d.key(parse_combo("ctrl+w"))
                time.sleep(1.0)
        try:
            d.restore_ime()                                    # as computer_mcp does when control ends
            R["ime_after"] = ime_state(focus_hwnd(u32.GetForegroundWindow())[0])
        except Exception as e:                                 # noqa: BLE001
            R["ime_after"] = str(e)
        R["front_after"] = front_title()[1][:80]
        R["notepad_still_running"] = notepad_running()
        try:
            os.remove(path)
            os.rmdir(tmp)
        except OSError as e:
            R["cleanup"] = str(e)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
