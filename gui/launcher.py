#!/usr/bin/env python3
"""cc-free desktop launcher (G4): the GUI in its own window. Standard library only.

    pythonw -I -X utf8 E:\\cc-free\\gui\\launcher.py        (start-gui.bat and the desktop shortcut do exactly this)

1. If another launcher is already looking after a running backend, open one more window on it and end.
2. Otherwise start the backend without a console (gui\\backend\\run.py --stop-file ... --state-file ...). The launch token is
   handed over in the CCGUI_TOKEN environment variable - never on a command line, never in a log - and the backend removes
   it from its environment at once, so engines (and the model's tools) never inherit it.
3. Open Microsoft Edge in app mode with cc-free's OWN profile folder (gui\\edge-profile). Your normal Edge profile, its
   cookies and its history are never used or touched: a different profile folder is a separate browser process. EDGE_FLAGS
   also keep that profile from being signed in to your Microsoft account, from syncing, from running extensions and from
   downloading browser components; housekeeping.tidy_edge_profile tidies it before a window opens and after the last one
   closed (gui\\DESIGN.md, "cc-free 在哪里写文件").
4. Wait until every cc-free window is closed (the browser holds <profile>\\lockfile open while it runs), then create the stop
   file: the backend shuts down cleanly and takes every engine, and the gateway it started, with it. If the backend ends
   first ("退出 cc-free" in Settings), the launcher simply ends too.

The backend listens on the same port every time (gui\\state\\port.json): the browser keeps the page's own data - theme,
drafts, window position - per address, so a new port at every start would lose them (and pile up one more address's data).

There is no console: problems are shown in a message box. Logs: gui\\state\\launcher.log and gui\\state\\backend.log (neither
ever contains the launch token or a key). Test switches: --state-dir, --profile-dir, --browser, --backend-arg, --no-dialogs.

macOS (start-gui.command runs `python3 -I -X utf8 gui/launcher.py`): the same steps with Google Chrome (or Microsoft
Edge, Chromium) in app mode and cc-free's own profile gui/browser-profile; without any of them the default browser opens
the page. Chrome on macOS keeps running after its last window closes and holds no lockfile, so "every window closed"
is seen through the pages themselves: each open cc-free page asks the backend every few seconds and says goodbye when
it closes (server.Pages, written to gui/state/pages.json). When the last one has gone, the backend is stopped and so
is the browser this launcher started (only that one: its own process group, its own profile)."""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

GUI = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(GUI)
RUN_PY = os.path.join(GUI, "backend", "run.py")
sys.path.insert(0, os.path.join(GUI, "backend"))
from ccgui import procs  # noqa: E402  (standard library only, like this file)
WINDOWS = procs.WINDOWS
CREATE_NO_WINDOW = procs.CREATE_NO_WINDOW
CREATE_NEW_PROCESS_GROUP = procs.CREATE_NEW_PROCESS_GROUP
DEFAULT_PROFILE = "edge-profile" if WINDOWS else "browser-profile"
MAC_BROWSERS = ("Google Chrome.app/Contents/MacOS/Google Chrome", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "Chromium.app/Contents/MacOS/Chromium")
LINUX_BROWSERS = ("google-chrome", "google-chrome-stable", "microsoft-edge", "chromium", "chromium-browser")
DEFAULT_BROWSER = "default"   # --browser default: no app window, the system's default browser opens the page
EDGE_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--window-size=1280,860",
    # Measured 2026-11-21 on throw-away profiles with Edge 153 (DESIGN.md): without these, Edge signs a new profile in to
    # the Windows user's Microsoft account (msImplicitSignin), syncs that account's extensions, passwords and history into
    # it, runs those extensions on cc-free's page and downloads 300+ MB of components it never needs.
    "--disable-sync", "--disable-extensions", "--disable-component-update", "--disable-background-networking",
    "--disable-default-apps", "--disable-features=msImplicitSignin")
# macOS: a new Chrome profile would otherwise ask the login keychain for "Chrome Safe Storage" - cc-free's window never
# touches the user's keychain (its profile keeps no passwords anyway)
POSIX_FLAGS = ("--use-mock-keychain",) if sys.platform == "darwin" else ("--password-store=basic",)
PAGE_STALE = 180.0            # macOS: a page silent this long counts as closed (server.Pages does the same)
PORT_RANGE = (20000, 32000)   # first choice of the backend's port: below Windows' dynamic ports (49152-65535)
PORT_MISSES = 3               # a remembered port that was taken this many starts in a row is given up
LOG_MAX = 1024 * 1024
START_TIMEOUT = 60.0          # backend: from start to "listening"
WINDOW_GRACE = 45.0           # browser: from start to "a window is up"
STOP_TIMEOUT = 30.0           # backend: from the stop file to "gone" (then it is killed)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # never through a system proxy


class Paths:
    def __init__(self, state_dir, profile_dir):
        self.state = os.path.abspath(state_dir)
        self.profile = os.path.abspath(profile_dir)
        self.state_file = os.path.join(self.state, "backend.json")
        self.stop_file = os.path.join(self.state, "backend.stop")
        self.lock = os.path.join(self.state, "launcher.lock")
        self.log = os.path.join(self.state, "launcher.log")
        self.backend_log = os.path.join(self.state, "backend.log")
        self.port_file = os.path.join(self.state, "port.json")
        self.pages_file = os.path.join(self.state, "pages.json")      # macOS: open pages, kept by the backend
        self.browser_lock = os.path.join(self.profile, "lockfile")


# ---- small helpers -----------------------------------------------------------------------------------------------
def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def rotate(path, limit=LOG_MAX):
    """Keep one previous log: path -> path.1 once it grows past limit."""
    try:
        if os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
    except OSError:
        pass


def log(paths, msg):
    try:
        rotate(paths.log)
        with open(paths.log, "a", encoding="utf-8") as fh:
            fh.write("%s [%d] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
    except OSError:
        pass


def message_box(text, error=True):
    try:
        if WINDOWS:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, "cc-free", 0x10 if error else 0x40)
        elif sys.platform == "darwin":                    # the text goes in as an argument, never into the script
            subprocess.run(["osascript", "-e", "on run argv", "-e",
                            'display alert "cc-free" message (item 1 of argv) as %s' % ("critical" if error else "informational"),
                            "-e", "end run", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        else:
            print("cc-free: " + text, file=sys.stderr, flush=True)
    except Exception:
        pass


def pid_alive(pid):
    """True while the process exists (a pid nobody uses any more reads as gone)."""
    return procs.pid_alive(pid)


def kill_tree(pid):
    procs.kill_tree(pid)


def try_lock(path):
    """Single-instance lock: an open, byte-locked file (Windows) / flock (macOS). None if another launcher holds it."""
    fh = open(path, "a+")
    try:
        if WINDOWS:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def read_state(path):
    """{'pid': int, 'port': int, ...} written by the backend once it listens, or None."""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and isinstance(d.get("pid"), int) and isinstance(d.get("port"), int) and 0 < d["port"] < 65536:
            return d
    except (OSError, ValueError):
        pass
    return None


def backend_answers(port, timeout=2.0):
    """True if OUR backend listens there: it answers /api/state without a cookie with 401 and 'Server: ccgui'."""
    try:
        _OPENER.open("http://127.0.0.1:%d/api/state" % port, timeout=timeout).close()
        return False                                        # 200 without a cookie: not our backend
    except urllib.error.HTTPError as e:
        return e.code == 401 and (e.headers.get("Server") or "").startswith("ccgui")
    except (urllib.error.URLError, OSError, ValueError):
        return False


def browser_pid(profile):
    """macOS / Linux: the pid of the browser running on this profile (Chromium's SingletonLock -> "<host>-<pid>"), or None."""
    try:
        pid = int(os.readlink(os.path.join(profile, "SingletonLock")).rsplit("-", 1)[1])
    except (OSError, IndexError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def profile_locked(profile):
    """True while a browser runs on this profile folder. Chromium-based browsers keep <profile>\\lockfile open for writing
    without sharing it, so opening it for writing fails exactly while that browser runs (a leftover file opens fine).
    macOS / Linux: the SingletonLock link names a live process."""
    if not WINDOWS:
        return browser_pid(profile) is not None
    p = os.path.join(profile, "lockfile")
    if not os.path.exists(p):
        return False
    try:
        fd = os.open(p, os.O_RDWR)
    except PermissionError:
        return True
    except OSError:
        return False
    os.close(fd)
    return False


def find_edge():
    cands = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                    cands.append(winreg.QueryValue(k, None))
            except OSError:
                pass
    except ImportError:
        pass
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def find_browser():
    """Windows: Edge. macOS: Google Chrome, then Microsoft Edge, then Chromium (in /Applications or ~/Applications).
    Linux: the first of LINUX_BROWSERS on PATH. None: use the default browser."""
    if WINDOWS:
        return find_edge()
    if sys.platform == "darwin":
        for base in ("/Applications", os.path.join(os.path.expanduser("~"), "Applications")):
            for rel in MAC_BROWSERS:
                p = os.path.join(base, rel)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    return p
        return None
    import shutil
    return next((shutil.which(n) for n in LINUX_BROWSERS if shutil.which(n)), None)


def browser_argv(browser, profile, url):
    if list(browser) == [DEFAULT_BROWSER]:
        return (["open"] if sys.platform == "darwin" else ["xdg-open"]) + [url]
    return list(browser) + ["--user-data-dir=" + profile, "--app=" + url] + list(EDGE_FLAGS) + \
        ([] if WINDOWS else list(POSIX_FLAGS))


def prepare_profile(profile):
    """First run only: a fresh profile folder whose browser does not keep running in the background after the last window
    closes (otherwise 'all windows closed' would never be seen)."""
    os.makedirs(profile, exist_ok=True)
    local_state = os.path.join(profile, "Local State")
    if not os.path.exists(local_state):
        with open(local_state, "w", encoding="utf-8") as fh:
            json.dump({"background_mode": {"enabled": False}}, fh)


def tidy_profile(paths, when):
    """housekeeping.tidy_edge_profile on cc-free's own Edge profile (it does nothing while a browser uses the folder).
    A problem is logged, never shown: it must not keep cc-free from starting or from ending."""
    try:
        backend = os.path.join(GUI, "backend")
        if backend not in sys.path:
            sys.path.insert(0, backend)
        from ccgui import housekeeping
        t = housekeeping.tidy_edge_profile(paths.profile)
    except Exception as e:                                   # noqa: BLE001
        log(paths, "edge profile (%s): tidy failed: %s: %s" % (when, type(e).__name__, e))
        return None
    if t.action != "tidy" or t.removed or t.errors:
        log(paths, "edge profile (%s): %s - %r" % (when, t.action, t))
    return t


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def wanted_port(paths):
    """The port for the backend: the one remembered in port.json, else a free one picked from PORT_RANGE (0: any)."""
    p = _read_json(paths.port_file).get("port")
    if isinstance(p, int) and not isinstance(p, bool) and PORT_RANGE[0] <= p < PORT_RANGE[1]:
        return p
    for _ in range(30):
        p = PORT_RANGE[0] + secrets.randbelow(PORT_RANGE[1] - PORT_RANGE[0])
        if port_free(p):
            return p
    return 0


def remember_port(paths, wanted, got):
    """Keep `wanted` for next time; it got taken (the backend had to listen elsewhere) PORT_MISSES starts in a row: forget it."""
    if not wanted:
        return
    old = _read_json(paths.port_file)
    misses = old.get("misses") if old.get("port") == wanted and isinstance(old.get("misses"), int) else 0
    misses = 0 if got == wanted else misses + 1
    try:
        if misses >= PORT_MISSES:
            _remove(paths.port_file)
            return
        tmp = paths.port_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"port": wanted, "misses": misses}, fh)
        os.replace(tmp, paths.port_file)
    except OSError:
        pass


def open_window(browser, paths, url):
    return subprocess.Popen(browser_argv(browser, paths.profile, url), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, cwd=ROOT, **procs.spawn_kw())


def log_tail(path, n=8):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()[-n:]
        return "\n".join(x[:200] for x in lines)
    except OSError:
        return ""


# ---- the backend -------------------------------------------------------------------------------------------------
def start_backend(paths, python, backend_args, token, port=0):
    for f in (paths.stop_file, paths.state_file):
        _remove(f)
    rotate(paths.backend_log, 2 * LOG_MAX)
    env = dict(os.environ)
    env["CCGUI_TOKEN"] = token
    argv = ([python, "-I", "-X", "utf8", RUN_PY, "--port", str(port)] + (["--port-fallback"] if port else [])
            + ["--stop-file", paths.stop_file, "--state-file", paths.state_file]
            + ([] if WINDOWS else ["--pages-file", paths.pages_file]) + list(backend_args))
    if not WINDOWS:
        _remove(paths.pages_file)
    with open(paths.backend_log, "ab") as out:
        out.write(("\n==== %s backend start\n" % time.strftime("%Y-%m-%d %H:%M:%S")).encode("utf-8"))
        out.flush()
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=ROOT,
                                **procs.spawn_kw(new_group=True))


def wait_listening(paths, proc, timeout=START_TIMEOUT):
    end = time.time() + timeout
    while time.time() < end:
        st = read_state(paths.state_file)
        if st and st["pid"] == proc.pid:
            return st
        if proc.poll() is not None:
            return None
        time.sleep(0.15)
    return None


def stop_backend(paths, pid, proc=None, timeout=STOP_TIMEOUT):
    """Ask through the stop file (the backend closes its engines and its gateway), kill the tree if it does not end in time."""
    with open(paths.stop_file, "w", encoding="utf-8") as fh:
        fh.write("stop\n")
    alive = (lambda: proc.poll() is None) if proc is not None else (lambda: pid_alive(pid))
    end = time.time() + timeout
    while alive() and time.time() < end:
        time.sleep(0.25)
    if alive():
        log(paths, "backend pid %d did not stop within %.0f s: killing it" % (pid, timeout))
        kill_tree(pid)
        return False
    return True


def read_pages(paths):
    """macOS: {live, ever, hits, denied} from the backend's pages file ({} while there is none yet)."""
    d = _read_json(paths.pages_file)
    return d if isinstance(d.get("live"), int) else {}


def watch_pages(paths, backend_alive, grace=WINDOW_GRACE, poll=0.5):
    """macOS / Linux: the pages say which windows are open (see the module notes)."""
    t0 = time.time()
    quiet = 0
    while True:
        if not backend_alive():
            return "backend_exit"
        d = read_pages(paths)
        if d.get("ever"):
            quiet = 0 if d["live"] > 0 else quiet + 1
            if quiet >= 3:
                return "closed"
        elif time.time() - t0 > grace:
            return "no_window"
        time.sleep(poll)


def stop_browser(paths, bproc=None):
    """macOS / Linux: end the browser cc-free started on its own profile (Chrome there outlives its last window). Only
    ever that one: the process we started, or the one holding OUR profile's SingletonLock."""
    if WINDOWS:
        return
    pid = bproc.pid if bproc is not None and bproc.poll() is None else browser_pid(paths.profile)
    if pid:
        kill_tree(pid)
        log(paths, "browser pid %d on cc-free's profile stopped" % pid)


def watch(paths, backend_alive, bproc=None, grace=WINDOW_GRACE, poll=0.5):
    """Block until 'closed' (every cc-free window gone), 'backend_exit' (the backend ended first) or 'no_window'."""
    if not WINDOWS:
        return watch_pages(paths, backend_alive, grace, poll)
    t0 = time.time()
    seen, quiet = False, 0
    while True:
        if not backend_alive():
            return "backend_exit"
        locked = profile_locked(paths.profile)
        proc_up = bproc is not None and bproc.poll() is None
        if locked or (proc_up and time.time() - t0 > 2.0):
            seen = True
        if locked or proc_up:
            quiet = 0
        else:
            quiet += 1
            if seen and quiet >= 3:
                return "closed"
            if not seen and time.time() - t0 > grace:
                return "no_window"
        time.sleep(poll)


# ---- the two roles -----------------------------------------------------------------------------------------------
def secondary(paths, browser, notify):
    """Another launcher looks after the backend: open one more window (the browser profile already holds the cookie)."""
    end = time.time() + START_TIMEOUT
    while time.time() < end:
        st = read_state(paths.state_file)
        if st and pid_alive(st["pid"]) and backend_answers(st["port"]):
            open_window(browser, paths, "http://127.0.0.1:%d/" % st["port"])
            log(paths, "another window on the running backend (port %d)" % st["port"])
            return 0
        time.sleep(0.3)
    notify("cc-free 正在启动或刚刚退出，请过几秒再打开一次。")
    return 1


def primary(paths, browser, backend_args, notify, grace=WINDOW_GRACE):
    st = read_state(paths.state_file)
    if st and pid_alive(st["pid"]) and backend_answers(st["port"]):
        if profile_locked(paths.profile):
            # its windows are still open but their launcher is gone: look after them from here
            log(paths, "adopting backend pid %d (port %d)" % (st["pid"], st["port"]))
            open_window(browser, paths, "http://127.0.0.1:%d/" % st["port"])
            outcome = watch(paths, lambda: pid_alive(st["pid"]))
            if outcome == "closed":
                stop_backend(paths, st["pid"])
                stop_browser(paths)
                tidy_profile(paths, "exit")
            log(paths, "done (%s)" % outcome)
            return 0
        log(paths, "stopping backend pid %d: no window and no launcher left" % st["pid"])
        stop_backend(paths, st["pid"])

    token = secrets.token_urlsafe(32)
    port = wanted_port(paths)
    proc = start_backend(paths, sys.executable, backend_args, token, port)
    tidy_profile(paths, "start")                             # while the backend starts; no cc-free window is open yet
    st = wait_listening(paths, proc)
    if not st:
        code = proc.poll()
        if code is None:
            kill_tree(proc.pid)
        log(paths, "backend did not come up (exit code %s)" % code)
        notify("cc-free 后端没有启动起来。\n\n" + (log_tail(paths.backend_log) or "（没有输出）")
               + "\n\n完整日志：" + paths.backend_log)
        return 1
    remember_port(paths, port, st["port"])
    log(paths, "backend pid %d listening on port %d%s" % (proc.pid, st["port"], "" if st["port"] == port or not port
                                                           else " (port %d was taken)" % port))
    try:
        prepare_profile(paths.profile)
        bproc = open_window(browser, paths, "http://127.0.0.1:%d/?token=%s" % (st["port"], token))
    except OSError as e:
        stop_backend(paths, proc.pid, proc)
        notify("打不开 cc-free 窗口：%s" % e)
        return 1
    outcome = watch(paths, lambda: proc.poll() is None, bproc, grace)
    if outcome == "no_window" and not WINDOWS:
        # macOS: the first real start (a new Chrome profile) once ended here although Chrome was up - and it could not
        # be made to happen again. So say what the backend saw, open the window once more and give it another while.
        d = read_pages(paths)
        log(paths, "no page in %.0f s (requests to the backend: %s, refused for the cookie: %s, browser %s); "
                   "opening the window once more" % (grace, d.get("hits", "?"), d.get("denied", "?"),
                                                     "running" if bproc.poll() is None or browser_pid(paths.profile)
                                                     else "gone"))
        try:
            bproc = open_window(browser, paths, "http://127.0.0.1:%d/?token=%s" % (st["port"], token))
            outcome = watch(paths, lambda: proc.poll() is None, bproc, grace)
        except OSError as e:
            log(paths, "could not open the window again: %s" % e)
    if outcome == "backend_exit":
        log(paths, "backend ended by itself (exit code %s)" % proc.poll())
        if not WINDOWS:
            time.sleep(1.5)                                   # "cc-free 已退出" is on the page; then the window goes
            stop_browser(paths, bproc)
        tidy_profile(paths, "exit")                           # skipped by itself while the window is still open
        return 0
    stopped = stop_backend(paths, proc.pid, proc)
    stop_browser(paths, bproc)
    log(paths, "%s; backend stopped %s" % ("all windows closed" if outcome == "closed" else "no window came up",
                                          "cleanly" if stopped else "by force"))
    tidy_profile(paths, "exit")
    if outcome == "no_window":
        notify("cc-free 窗口没有打开（%.0f 秒内没有看到浏览器窗口），后端已经关掉了。" % grace)
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launcher")
    ap.add_argument("--state-dir", default=os.path.join(GUI, "state"))
    ap.add_argument("--profile-dir", default=os.path.join(GUI, DEFAULT_PROFILE))
    ap.add_argument("--browser", action="append", help="browser command (repeat for its leading arguments); default: Edge "
                    "(Windows) / Chrome, Edge, Chromium (macOS); 'default' = the default browser")
    ap.add_argument("--backend-arg", action="append", default=[], help="extra argument for the backend (repeatable)")
    ap.add_argument("--no-dialogs", action="store_true", help="tests: report problems on stderr instead of a message box")
    ap.add_argument("--window-grace", type=float, default=WINDOW_GRACE, help=argparse.SUPPRESS)      # tests
    a = ap.parse_args(argv)
    notify = (lambda t: print("launcher: " + t, file=sys.stderr, flush=True)) if a.no_dialogs else message_box
    paths = Paths(a.state_dir, a.profile_dir)
    try:
        os.makedirs(paths.state, exist_ok=True)
    except OSError as e:
        notify("建不了状态目录 %s：%s" % (paths.state, e))
        return 1
    browser = a.browser
    if not browser:
        found = find_browser()
        if not found and WINDOWS:
            notify("找不到 Microsoft Edge。cc-free 用 Edge 的应用窗口来显示界面（用它自己的配置目录，不碰你的 Edge 数据）。")
            return 1
        if not found:
            log(paths, "no Chrome / Edge / Chromium: the default browser opens the page (no app window)")
        browser = [found] if found else [DEFAULT_BROWSER]
    lock = try_lock(paths.lock)
    if lock is None:
        return secondary(paths, browser, notify)
    try:
        log(paths, "launcher start")
        return primary(paths, browser, a.backend_arg, notify, a.window_grace)
    except Exception as e:                                   # no console: never die silently
        log(paths, "launcher failed: %s: %s" % (type(e).__name__, e))
        notify("cc-free 启动器出错：%s: %s\n\n日志：%s" % (type(e).__name__, e, paths.log))
        return 1
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
