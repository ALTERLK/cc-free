"""python -I -X utf8 E:\\cc-free\\gui\\backend\\run.py [--port N [--port-fallback]] [--no-gateway]
                                                   [--stop-file PATH] [--state-file PATH]

Starts the local backend and prints the launch URL. Ctrl+C / Ctrl+Break, the stop file appearing, or POST /api/shutdown
(the "退出 cc-free" button) close every engine (and the gateway if we started it).

The desktop launcher (gui\\launcher.py) hands over the launch token in the CCGUI_TOKEN environment variable instead of
reading it from our output, so its log never contains it. The variable is removed from our environment at once, so the
engines - and the model's tools - never inherit it; the printed URL then has no token in it."""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

from . import __version__, housekeeping
from .config import Config
from .engines import Engines
from .gateway_sup import GatewaySupervisor
from .manager import SessionManager
from .server import App, make_server

TOKEN_ENV = "CCGUI_TOKEN"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")


def take_token():
    """The launcher's token (removed from the environment), or None to make one up. Raises ValueError if malformed."""
    tok = os.environ.pop(TOKEN_ENV, None)
    if tok is None:
        return None
    if not TOKEN_RE.match(tok):
        raise ValueError("%s must be 20-128 characters of A-Z a-z 0-9 _ -" % TOKEN_ENV)
    return tok


def write_state(path, data):
    """Write the state file atomically (the launcher may read it at any moment)."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def remove_state(path):
    """Remove the state file - only if it is still ours (a newer backend may have replaced it)."""
    try:
        with open(path, encoding="utf-8") as fh:
            mine = json.load(fh).get("pid") == os.getpid()
        if mine:
            os.remove(path)
    except (OSError, ValueError, AttributeError):
        pass


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def engine_tmp_root(cfg):
    """The temp root our engines really get: session.py lets CC_FREE_TMPDIR from the environment win (tests use that)."""
    return cfg.engine_env.get("CC_FREE_TMPDIR") or os.environ.get("CC_FREE_TMPDIR") or cfg.engine_tmpdir()


def tidy(when, cfg, **kw):
    """Clean the engines' temp root (housekeeping.tidy_engine_tmp); never lets a problem stop the backend."""
    try:
        t = housekeeping.tidy_engine_tmp(engine_tmp_root(cfg), **kw)
        if t.removed or t.errors:                # stderr: stdout's first line stays the launch URL
            print("housekeeping (%s): engine temp %r" % (when, t), file=sys.stderr, flush=True)
    except Exception as e:                      # noqa: BLE001 - housekeeping must never break start-up or shutdown
        print("housekeeping (%s) failed: %s: %s" % (when, type(e).__name__, e), file=sys.stderr, flush=True)


def engine_layout(cfg):
    """The original install in app\\ moves to engines\\<version> (one-click upgrades, DESIGN 9p), and half-done installs
    or deletions of earlier runs go. No engine of ours runs yet; one started elsewhere (cc-free.bat in a terminal) keeps
    the folder locked, and then the move simply happens at a later start. Never lets a problem stop the backend."""
    try:
        e = Engines(cfg.root)
        r = e.migrate_legacy()
        if r.get("moved") or r.get("why") not in ("already", "no_legacy"):
            print("engines: %r" % r, file=sys.stderr, flush=True)
        if not e.job_running():
            gone = e.prune()
            if gone:
                print("engines: deleted old versions %s" % gone, file=sys.stderr, flush=True)
        # 9r: once a day, ask npm (only npm) whether a newer version exists - the page shows a small hint
        threading.Thread(target=e.daily_check, daemon=True, name="engine-look").start()
    except Exception as x:                      # noqa: BLE001
        print("engines: %s: %s" % (type(x).__name__, x), file=sys.stderr, flush=True)


def mac_helper(cfg):
    """macOS: build the computer-control helper app in the background if it is missing or its source changed (swiftc,
    about half a minute; nothing is downloaded), so the first 电脑操控 does not wait for it. Never stops the backend."""
    if sys.platform != "darwin":
        return
    script = os.path.join(cfg.root, "gui", "computer", "mac", "build.sh")
    if not os.path.isfile(script):
        return

    def run():
        try:
            r = subprocess.run(["/bin/sh", script], capture_output=True, text=True, timeout=600)
            msg = (r.stdout or r.stderr or "").strip().splitlines()[-1:] or [""]
            print("computer helper: %s" % msg[0][:200], file=sys.stderr, flush=True)
        except Exception as x:                  # noqa: BLE001
            print("computer helper: %s: %s" % (type(x).__name__, x), file=sys.stderr, flush=True)
    threading.Thread(target=run, daemon=True, name="mac-helper").start()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ccgui")
    ap.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    ap.add_argument("--port-fallback", action="store_true", help="if --port is taken, listen on a free port instead of failing")
    ap.add_argument("--no-gateway", action="store_true", help="do not start the gateway (it is already running)")
    ap.add_argument("--root", default=None, help="cc-free root (default E:\\cc-free)")
    ap.add_argument("--stop-file", default=None, help="shut down cleanly as soon as this file exists (the launcher: all windows closed)")
    ap.add_argument("--state-file", default=None, help="write {pid, port} here once listening; removed again on exit")
    ap.add_argument("--pages-file", default=None, help="keep {live, ever, t} (open cc-free pages) here (the macOS launcher)")
    a = ap.parse_args(argv)
    try:
        token = take_token()
    except ValueError as e:
        ap.error(str(e))
    cfg = Config(**({"root": a.root} if a.root else {}), manage_gateway=not a.no_gateway)
    tidy("start", cfg)                          # leftovers of earlier runs; no engine of ours runs yet
    engine_layout(cfg)
    mac_helper(cfg)
    gateway = GatewaySupervisor(cfg)
    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token=token)
    if a.stop_file:
        _remove(a.stop_file)                    # a stale one from an earlier run must not stop us at once
    try:
        httpd = make_server(app, a.port)
    except OSError as e:
        if not (a.port and a.port_fallback):
            raise
        print("port %d is not free (%s): listening on another one" % (a.port, e.strerror or e), file=sys.stderr, flush=True)
        httpd = make_server(app, 0)
    stop = threading.Event()

    def shutdown(*_):
        if stop.is_set():
            return
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    app.shutdown_hook = shutdown
    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)
    if os.name != "nt":
        signal.signal(signal.SIGTERM, shutdown)          # macOS: how the launcher (procs.kill_tree) asks first

    if a.stop_file:
        def watch():
            while not stop.is_set():
                if os.path.exists(a.stop_file):
                    shutdown()
                    return
                stop.wait(0.4)
        threading.Thread(target=watch, name="stop-file", daemon=True).start()

    url = "http://127.0.0.1:%d/" % app.port
    print("cc-free GUI: " + (url if token else "%s?token=%s" % (url, app.token)), flush=True)
    for p in manager.problems:
        print("profiles: " + p, file=sys.stderr, flush=True)
    if a.state_file:
        write_state(a.state_file, {"pid": os.getpid(), "port": app.port, "version": __version__, "started": time.time()})
    if a.pages_file:
        def pages():
            while not stop.is_set():
                write_state(a.pages_file, dict(app.pages.status(), pid=os.getpid()))
                stop.wait(1.0)
        threading.Thread(target=pages, name="pages-file", daemon=True).start()
    try:
        httpd.serve_forever(poll_interval=0.3)
    finally:
        app.engine_job.stop()                   # an engine upgrade check still running: stop it and its processes
        manager.close_all()
        httpd.server_close()
        tidy("exit", cfg, probe_age=0)          # our engines are gone: their start-up probe folders can go at any age
        if a.state_file:
            remove_state(a.state_file)
        if a.pages_file:
            remove_state(a.pages_file)
        if a.stop_file:
            _remove(a.stop_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
