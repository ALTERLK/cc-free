#!/usr/bin/env python3
"""Stands in for Edge in the launcher tests - no window, nothing outside the test folder.

    python fake_browser.py --user-data-dir=<profile> --app=<url> [other flags are ignored]

* Holds <profile>\\lockfile the way Chromium does (open for writing, shared for reading only) while it 'runs'.
* Logs in like a browser: GET <url> (launch token -> cookie), then GET /api/state with that cookie; writes what happened to
  <profile>\\fake_result.json.
* 'Closes its window' when <profile>\\close.signal appears: releases the lock (and leaves the file behind, as a crashed
  browser would, so the launcher must not rely on the file disappearing).
* A second instance on a profile that is already locked behaves like Chromium's hand-off to the running browser: it writes
  its arguments to <profile>\\handoff-<pid>.json and ends at once.

macOS / Linux, like Chrome there: the lock is the link <profile>/SingletonLock -> "<host>-<pid>"; the page asks the
backend every half second with its own page id (X-CCGUI-Page) and says goodbye (POST /api/bye) when its window closes -
and then the browser KEEPS RUNNING without a window (the launcher has to stop it: SIGTERM)."""
import http.client
import json
import os
import signal as _signal
import socket
import sys
import time
import urllib.parse

WINDOWS = os.name == "nt"
GENERIC_WRITE, FILE_SHARE_READ, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL = 0x40000000, 0x1, 2, 0x80


def arg(name):
    for a in sys.argv[1:]:
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


def login(url):
    u = urllib.parse.urlsplit(url)
    out = {}
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    conn.request("GET", u.path + ("?" + u.query if u.query else ""), headers={"Host": u.netloc})
    r = conn.getresponse()
    r.read()
    out["login_status"] = r.status
    cookie = (r.getheader("Set-Cookie") or "").split(";")[0]
    conn.close()
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    conn.request("GET", "/api/state", headers={"Host": u.netloc, "Cookie": cookie})
    r = conn.getresponse()
    body = r.read()
    out["state_status"] = r.status
    if r.status == 200:
        st = json.loads(body.decode("utf-8"))
        out["can_quit"] = st.get("can_quit")
    conn.close()
    out["cookie"] = cookie
    return out


def page_request(url, cookie, method, path, page):
    u = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    h = {"Host": u.netloc, "Cookie": cookie, "X-CCGUI-Page": page}
    if method == "POST":
        h.update({"X-CCGUI": "1", "Content-Type": "application/json"})
    conn.request(method, path, body=b"{}" if method == "POST" else None, headers=h)
    r = conn.getresponse()
    r.read()
    conn.close()
    return r.status


def main_posix(profile, url):
    lock = os.path.join(profile, "SingletonLock")
    try:
        os.symlink("%s-%d" % (socket.gethostname(), os.getpid()), lock)
    except FileExistsError:
        try:
            other = int(os.readlink(lock).rsplit("-", 1)[1])
            os.kill(other, 0)
            alive = True
        except (OSError, IndexError, ValueError):
            alive = False
        if alive:                                             # hand-off to the running "browser"
            with open(os.path.join(profile, "handoff-%d.json" % os.getpid()), "w", encoding="utf-8") as fh:
                json.dump(sys.argv[1:], fh)
            return 0
        os.remove(lock)                                       # left behind by a browser that is gone
        os.symlink("%s-%d" % (socket.gethostname(), os.getpid()), lock)
    stop = []
    _signal.signal(_signal.SIGTERM, lambda *a: stop.append(1))
    result = {"argv": sys.argv[1:]}
    try:
        result.update(login(url))
    except Exception as e:                                    # reported, not raised: the test reads the file
        result["error"] = repr(e)
    cookie = result.pop("cookie", "")
    with open(os.path.join(profile, "fake_result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh)
    page = "fakepage%d" % os.getpid()
    signal_file = os.path.join(profile, "close.signal")
    while not os.path.exists(signal_file) and not stop:
        try:
            page_request(url, cookie, "GET", "/api/state", page)
        except OSError:
            pass
        time.sleep(0.5)
    try:
        page_request(url, cookie, "POST", "/api/bye", page)
    except OSError:
        pass
    with open(os.path.join(profile, "window_closed"), "w") as fh:
        fh.write("1")
    while not stop:                                           # Chrome on macOS: no window, still running
        time.sleep(0.2)
    try:
        os.remove(lock)
    except OSError:
        pass
    with open(os.path.join(profile, "browser_stopped"), "w") as fh:
        fh.write("1")
    return 0


def main():
    profile, url = arg("--user-data-dir"), arg("--app")
    os.makedirs(profile, exist_ok=True)
    if not WINDOWS:
        return main_posix(profile, url)
    import ctypes
    from ctypes import wintypes
    INVALID = ctypes.c_void_p(-1).value
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.CreateFileW(os.path.join(profile, "lockfile"), GENERIC_WRITE, FILE_SHARE_READ, None, CREATE_ALWAYS,
                        FILE_ATTRIBUTE_NORMAL, None)
    if h in (None, INVALID):
        with open(os.path.join(profile, "handoff-%d.json" % os.getpid()), "w", encoding="utf-8") as fh:
            json.dump(sys.argv[1:], fh)
        return 0
    result = {"argv": sys.argv[1:]}
    try:
        result.update(login(url))
    except Exception as e:                                    # reported, not raised: the test reads the file
        result["error"] = repr(e)
    result.pop("cookie", None)
    with open(os.path.join(profile, "fake_result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh)
    signal = os.path.join(profile, "close.signal")
    while not os.path.exists(signal):
        time.sleep(0.2)
    k32.CloseHandle(h)
    return 0


if __name__ == "__main__":
    sys.exit(main())
