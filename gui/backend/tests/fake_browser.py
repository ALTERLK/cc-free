#!/usr/bin/env python3
"""Stands in for Edge in the launcher tests - no window, nothing outside the test folder.

    python fake_browser.py --user-data-dir=<profile> --app=<url> [other flags are ignored]

* Holds <profile>\\lockfile the way Chromium does (open for writing, shared for reading only) while it 'runs'.
* Logs in like a browser: GET <url> (launch token -> cookie), then GET /api/state with that cookie; writes what happened to
  <profile>\\fake_result.json.
* 'Closes its window' when <profile>\\close.signal appears: releases the lock (and leaves the file behind, as a crashed
  browser would, so the launcher must not rely on the file disappearing).
* A second instance on a profile that is already locked behaves like Chromium's hand-off to the running browser: it writes
  its arguments to <profile>\\handoff-<pid>.json and ends at once."""
import ctypes
import http.client
import json
import os
import sys
import time
import urllib.parse
from ctypes import wintypes

GENERIC_WRITE, FILE_SHARE_READ, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL = 0x40000000, 0x1, 2, 0x80
INVALID = ctypes.c_void_p(-1).value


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
    return out


def main():
    profile, url = arg("--user-data-dir"), arg("--app")
    os.makedirs(profile, exist_ok=True)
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
    with open(os.path.join(profile, "fake_result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh)
    signal = os.path.join(profile, "close.signal")
    while not os.path.exists(signal):
        time.sleep(0.2)
    k32.CloseHandle(h)
    return 0


if __name__ == "__main__":
    sys.exit(main())
