#!/usr/bin/env python3
"""g9_typing_detail.py - free (no model), REAL desktop, ~1 minute of keyboard: where exactly does typing into Windows 11
Notepad stop, and which way of sending characters works?

Earlier checks (g9_notepad_typing.py): with Microsoft Pinyin open, injected ASCII became "cccc" and Ctrl combos plain
letters; with the IME off and scan codes on Ctrl, the text still stopped after "hello cc-free " (14 chars) and nothing
after it (Ctrl+S included) arrived, although Notepad kept answering messages.

Here every character is sent on its own, 40 ms apart, and the edit control's text is read back after each one with
WM_GETTEXT (no screenshots, nothing saved). Each method gets its own new temp file opened in Notepad:
Now: computer_mcp's typing after the 2026-11-25 fixes (one character per SendInput 30 ms apart, WaitForInputIdle
before it returns), three lines (mixed, Chinese, symbols), each read back right when the typing returns and saved.
Run 4: 12 ms per character lost "你好，"; real virtual keys + 40 ms got everything (so the pace is 30 ms now).
Run 3 of the earlier script showed (user's screenshot): the characters did arrive, late, "abc" became "ccc", and Ctrl+S
opened Save As on a stale test tab, so the keys after it went into the file-name box.
Then Ctrl+S, and the file on disk is compared. The input method of the window is switched off while typing and put back
at the end. Safety as before: only runs if every Notepad window shows one of OUR test files, and checks the window in
front before every key. At the end each test tab is emptied, saved and closed (Ctrl+W).
Results: g0\\results\\g9_typing_detail.json"""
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

OUT = os.path.join(HERE, "results", "g9_typing_detail.json")
TEXT = "hello cc-free 12345 abc 你好，测试。"
TEST = "cc-free-typing-"
u = ctypes.windll.user32
u.SendMessageW.restype = ctypes.c_ssize_t
u.SendMessageW.argtypes = [W.HWND, ctypes.c_uint, W.WPARAM, W.LPARAM]
u.PostMessageW.argtypes = [W.HWND, ctypes.c_uint, W.WPARAM, W.LPARAM]
u.VkKeyScanW.restype = ctypes.c_short
PROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
R = {"methods": {}}


class Abort(Exception):
    pass


def title(h):
    b = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(h, b, 512)
    return b.value


def cls(h):
    b = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, b, 256)
    return b.value


def notepad_windows():
    out = []

    def cb(h, _):
        if u.IsWindowVisible(h) and title(h).endswith(" - Notepad") or (u.IsWindowVisible(h) and title(h).endswith(" - 记事本")):
            out.append((h, title(h)))
        return True
    u.EnumWindows(PROC(cb), 0)
    return out


def edit_of(top):
    found = []
    u.EnumChildWindows(top, PROC(lambda h, _: (found.append(h) if cls(h).startswith("RichEdit") else None) or True), 0)
    return found[0] if found else None


def text_of(edit):
    n = u.SendMessageW(edit, 0x000E, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.SendMessageW(edit, 0x000D, n + 1, ctypes.addressof(buf))
    return buf.value


def front(name):
    h = u.GetForegroundWindow()
    if name not in title(h):
        raise Abort("前台不是测试文件（%r），停止" % title(h))
    return h


def read(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


TRIALS = [
    ("mixed", "hello cc-free 12345 abc 你好，测试。"),
    ("chinese", "中文段落：今天天气很好，我们去公园散步，然后回家写代码。"),
    ("symbols", "Symbols: a+b=c, (x*y)/2; path C:\\temp\\x.txt @#%&! \"quoted\" 'single'"),
]


def close_test_tabs(d):
    """Close every Notepad tab we opened, while its file still exists: Ctrl+S first if it shows unsaved changes, then
    Ctrl+W (a saved tab closes without asking). Only acts when the window in front shows one of our test files."""
    log = []
    for _ in range(12):
        wins = [(h, t) for h, t in notepad_windows() if TEST in t]
        if not wins:
            break
        h, t = wins[0]
        u.SwitchToThisWindow(h, True)
        time.sleep(0.5)
        ft = title(u.GetForegroundWindow())
        if TEST not in ft:
            log.append("not in front: %r" % ft)
            break
        if ft.startswith("*"):
            d.key(parse_combo("ctrl+s"))
            time.sleep(0.5)
        d.key(parse_combo("ctrl+w"))
        time.sleep(0.8)
        log.append("closed %r" % ft)
    return log


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    def harmless(h, t):                                          # an empty, unmodified untitled tab in front
        e = edit_of(h)
        return t.split(" - ")[0] in ("无标题", "Untitled") and e is not None and text_of(e) == ""
    if any(not harmless(h, t) for h, t in notepad_windows()):
        print("记事本还开着（里面可能有别的标签）。为了安全，请先把它完全关掉再运行。")
        return 3
    d = WinDesktop()
    tmp = tempfile.mkdtemp(prefix="cc-free-typing2-")
    made = []
    try:
        stamp = time.strftime("%H%M%S")
        for label, text in TRIALS:
            name = "%s%s-%s.txt" % (TEST, label, stamp)          # unique: never confused with an older test tab
            path = os.path.join(tmp, name)
            open(path, "w", encoding="utf-8").close()
            made.append((name, path))
            subprocess.Popen(["notepad.exe", path])
            for _ in range(50):
                time.sleep(0.2)
                if name in title(u.GetForegroundWindow()):
                    break
            time.sleep(0.8)
            edit = edit_of(front(name))
            if not edit:
                raise Abort("找不到编辑框")
            t0 = time.time()
            front(name)
            d.type_text(text)                                    # computer_mcp's typing as it is now, in one call
            returned = round(time.time() - t0, 2)
            got = text_of(edit)                                  # right away: the typing waited for Notepad itself
            front(name)
            d.key(parse_combo("ctrl+s"))
            saved = None
            for _ in range(30):
                time.sleep(0.1)
                saved = read(path)
                if saved == text:
                    break
            ft = title(u.GetForegroundWindow())
            if name not in ft:                                   # e.g. a Save As dialog: cancel it and stop
                R["dialog_after_ctrl_s"] = ft
                if ft in ("另存为", "Save As"):
                    d.key(parse_combo("esc"))
                raise Abort("Ctrl+S 之后前台变成了 %r" % ft)
            R["methods"][label] = {"typed_ok": got == text, "text_when_returned": got, "returned_after_s": returned,
                                   "saved_ok": saved == text, "file": saved, "expected": text, "title_after_save": ft,
                                   "text_after_save": text_of(edit)}
    except Abort as e:
        R["abort"] = str(e)
    finally:
        try:
            R["cleanup"] = close_test_tabs(d)
        except Exception as e:                                   # noqa: BLE001
            R["cleanup"] = ["error: %s" % e]
        d.restore_ime()
        R["notepad_windows_after"] = [t for _, t in notepad_windows()]
        for _, path in made:
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass
        R["all_ok"] = bool(R["methods"]) and all(m["typed_ok"] and m["saved_ok"] for m in R["methods"].values())
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
