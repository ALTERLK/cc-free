"""The desktop launcher (gui\\launcher.py): a real backend child process (scratch root, no gateway, scratch config dir) and a
stand-in browser (fake_browser.py). No window, no message box, nothing outside gui\\testkit\\run."""
import http.client
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from support import RUN, until  # noqa: E402

GUI = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, GUI)
import launcher  # noqa: E402

LAUNCHER = os.path.join(GUI, "launcher.py")
RUN_PY = os.path.join(GUI, "backend", "run.py")
FAKE = os.path.join(HERE, "fake_browser.py")
SPAWN = launcher.procs.spawn_kw()           # no console window on Windows, a process group of its own elsewhere
PROFILES = '{"default": "normal", "profiles": {"normal": {"name": "N", "upstream": "default", "model": "m"}}}'


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def hold(path):
    """Open a file the way Chromium holds its profile lockfile: for writing, shared for reading only. macOS / Linux:
    Chromium's SingletonLock link next to it, naming a live process (this one)."""
    if os.name != "nt":
        lock = os.path.join(os.path.dirname(path), "SingletonLock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        if not os.path.exists(path):
            write(path, "")
        os.symlink("testhost-%d" % os.getpid(), lock)
        return lock
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
    h = k32.CreateFileW(path, 0x40000000, 0x1, None, 2, 0x80, None)
    assert h not in (None, ctypes.c_void_p(-1).value)
    return h


def release(h):
    if os.name != "nt":
        os.remove(h)
        os.symlink("testhost-999999999", h)     # left behind by a browser that is gone
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle(h)


class Units(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="lu-", dir=RUN)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_profile_lock_reads_like_a_chromium_browser(self):
        self.assertFalse(launcher.profile_locked(self.dir), "no lockfile at all")
        p = os.path.join(self.dir, "lockfile")
        h = hold(p)
        try:
            self.assertTrue(launcher.profile_locked(self.dir))
        finally:
            release(h)
        self.assertTrue(os.path.exists(p))
        self.assertFalse(launcher.profile_locked(self.dir), "a file left behind is not a running browser")

    def test_state_file_validation(self):
        f = os.path.join(self.dir, "backend.json")
        self.assertIsNone(launcher.read_state(f))
        for bad in ("", "nope", "[]", '{"pid": "1", "port": 5}', '{"pid": 1, "port": 0}', '{"pid": 1}', '{"pid": 1, "port": 70000}'):
            write(f, bad)
            self.assertIsNone(launcher.read_state(f), bad)
        write(f, '{"pid": 12, "port": 3456, "version": "x"}')
        self.assertEqual((launcher.read_state(f)["pid"], launcher.read_state(f)["port"]), (12, 3456))

    def test_pid_alive(self):
        self.assertTrue(launcher.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"], **SPAWN)
        p.wait(20)
        self.assertFalse(launcher.pid_alive(p.pid))
        self.assertFalse(launcher.pid_alive("x"))
        self.assertFalse(launcher.pid_alive(None))

    def test_backend_answers_only_for_a_ccgui_backend(self):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            self.assertFalse(launcher.backend_answers(port), "some other web server (404, no 'Server: ccgui')")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertFalse(launcher.backend_answers(port), "nothing listens there any more")

    def test_browser_arguments_keep_the_profile_apart(self):
        a = launcher.browser_argv(["edge.exe"], r"E:\p", "http://127.0.0.1:5/?token=x")
        self.assertEqual(a[:3], ["edge.exe", r"--user-data-dir=E:\p", "--app=http://127.0.0.1:5/?token=x"])
        for flag in ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
                     "--disable-component-update", "--disable-background-networking", "--disable-features=msImplicitSignin"):
            self.assertIn(flag, a)
        if os.name != "nt":
            self.assertTrue(set(launcher.POSIX_FLAGS) <= set(a))
            if sys.platform == "darwin":
                self.assertIn("--use-mock-keychain", a, "never the user's login keychain")
            self.assertEqual(launcher.browser_argv([launcher.DEFAULT_BROWSER], "/p", "http://127.0.0.1:5/"),
                             ["open" if sys.platform == "darwin" else "xdg-open", "http://127.0.0.1:5/"])

    def test_the_backend_port_is_remembered(self):
        paths = launcher.Paths(self.dir, os.path.join(self.dir, "prof"))
        first = launcher.wanted_port(paths)
        self.assertTrue(launcher.PORT_RANGE[0] <= first < launcher.PORT_RANGE[1], first)
        launcher.remember_port(paths, first, first)
        self.assertEqual(json.loads(read(paths.port_file)), {"port": first, "misses": 0})
        self.assertEqual(launcher.wanted_port(paths), first, "the same address next time: the page keeps its data")
        for n in (1, 2):
            launcher.remember_port(paths, first, 50000 + n)          # taken: the backend had to listen elsewhere
            self.assertEqual(json.loads(read(paths.port_file)), {"port": first, "misses": n})
            self.assertEqual(launcher.wanted_port(paths), first, "a port taken once or twice is tried again")
        launcher.remember_port(paths, first, 50003)
        self.assertFalse(os.path.exists(paths.port_file), "taken three starts in a row: given up")
        for bad in ("", "[]", '{"port": "1"}', '{"port": 80}', '{"port": true}'):
            write(paths.port_file, bad)
            p = launcher.wanted_port(paths)
            self.assertTrue(launcher.PORT_RANGE[0] <= p < launcher.PORT_RANGE[1], (bad, p))
        launcher.remember_port(paths, 0, 51000)
        self.assertEqual(read(paths.port_file), '{"port": true}', "nothing to remember when no port was asked for")

    def test_tidy_profile_logs_and_never_raises(self):
        paths = launcher.Paths(self.dir, os.path.join(self.dir, "prof"))
        t = launcher.tidy_profile(paths, "start")
        self.assertEqual((t.action, t.errors), ("new", 0))
        self.assertIn("edge profile (start): new", read(paths.log))
        write(os.path.join(paths.profile, "Default", "Extensions", "x", "manifest.json"), "{}")
        t = launcher.tidy_profile(paths, "exit")
        self.assertEqual((t.action, t.removed), ("tidy", 3), "the file, its folder and Default\\Extensions")
        h = hold(os.path.join(paths.profile, "lockfile"))
        try:
            self.assertEqual(launcher.tidy_profile(paths, "exit").action, "skipped: a browser is using it")
        finally:
            release(h)
        bad = launcher.Paths(self.dir, os.path.join(self.dir, "prof", "lockfile"))   # not a folder at all
        self.assertTrue(launcher.tidy_profile(bad, "start").action.startswith("skipped: "))

    def test_prepare_profile_turns_background_mode_off_once(self):
        prof = os.path.join(self.dir, "prof")
        launcher.prepare_profile(prof)
        ls = os.path.join(prof, "Local State")
        self.assertEqual(json.loads(read(ls)), {"background_mode": {"enabled": False}})
        write(ls, '{"kept": 1}')
        launcher.prepare_profile(prof)
        self.assertEqual(json.loads(read(ls)), {"kept": 1}, "an existing profile is left alone")

    @unittest.skipUnless(os.name == "nt", "Edge is the Windows window")
    def test_find_edge(self):
        e = launcher.find_edge()
        if e is not None:
            self.assertTrue(e.lower().endswith("msedge.exe") and os.path.isfile(e), e)

    def test_find_browser(self):
        b = launcher.find_browser()
        if b is not None:
            self.assertTrue(os.path.isfile(b), b)
            if sys.platform == "darwin":
                self.assertTrue(any(b.endswith(x) for x in launcher.MAC_BROWSERS), b)

    @unittest.skipIf(os.name == "nt", "the pages file is how macOS sees the windows")
    def test_watch_pages(self):
        paths = launcher.Paths(self.dir, os.path.join(self.dir, "prof"))
        self.assertEqual(launcher.watch_pages(paths, lambda: True, grace=0.3, poll=0.05), "no_window")
        write(paths.pages_file, '{"live": 1, "ever": true}')
        out = []
        t = threading.Thread(target=lambda: out.append(launcher.watch_pages(paths, lambda: True, grace=0.3, poll=0.05)))
        t.start()
        time.sleep(0.5)
        self.assertEqual(out, [], "a page is open")
        write(paths.pages_file, '{"live": 0, "ever": true}')
        t.join(5)
        self.assertEqual(out, ["closed"])
        self.assertEqual(launcher.watch_pages(paths, lambda: False, poll=0.05), "backend_exit")

    def test_single_instance_lock(self):
        f = os.path.join(self.dir, "launcher.lock")
        a = launcher.try_lock(f)
        self.assertIsNotNone(a)
        probe = ("import sys; sys.path.insert(0, %r); import launcher; print(launcher.try_lock(%r) is None)" % (GUI, f))
        try:
            out = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, timeout=30,
                                 **SPAWN).stdout.strip()
            self.assertEqual(out, "True", "a second launcher sees the first one")
        finally:
            a.close()
        b = launcher.try_lock(f)
        self.assertIsNotNone(b, "free again once the first launcher has ended")
        b.close()


class Flow(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="launch-", dir=RUN)
        write(os.path.join(self.root, "profiles.json"), PROFILES)
        self.state = os.path.join(self.root, "state")
        self.profile = os.path.join(self.root, "profile")
        self.home = os.path.join(self.root, "home")
        self.state_file = os.path.join(self.state, "backend.json")
        self.stop_file = os.path.join(self.state, "backend.stop")
        self.procs = []

    def tearDown(self):
        write(os.path.join(self.profile, "close.signal"), "")
        st = launcher.read_state(self.state_file)
        for p in self.procs:
            if p.poll() is None:
                launcher.kill_tree(p.pid)
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                pass
            for f in (p.stdout, p.stderr):
                if f:
                    f.close()
        if st and launcher.pid_alive(st["pid"]):
            launcher.kill_tree(st["pid"])
        time.sleep(0.5)
        shutil.rmtree(self.root, ignore_errors=True)

    def env(self):
        return dict(os.environ, CC_FREE_HOME=self.home, CC_FREE_TMPDIR=os.path.join(self.root, "tmp"))

    def launch(self, browser=None, extra=()):
        browser = browser or [sys.executable, "-I", FAKE]
        argv = ([sys.executable, "-I", "-X", "utf8", LAUNCHER, "--no-dialogs", "--state-dir", self.state, "--profile-dir", self.profile]
                + ["--browser=" + b for b in browser]
                + ["--backend-arg=--no-gateway", "--backend-arg=--root", "--backend-arg=" + self.root] + list(extra))
        p = subprocess.Popen(argv, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                             **SPAWN)
        self.procs.append(p)
        return p

    def result(self, timeout=60):
        f = os.path.join(self.profile, "fake_result.json")
        self.assertTrue(until(lambda: os.path.exists(f), timeout), "the stand-in browser never logged in")
        time.sleep(0.3)
        return json.loads(read(f))

    def port_token(self, r):
        app = [a for a in r["argv"] if a.startswith("--app=")][0]
        m = re.match(r"^--app=http://127\.0\.0\.1:(\d+)/\?token=([A-Za-z0-9_-]{30,})$", app)
        self.assertTrue(m, app)
        return int(m.group(1)), m.group(2)

    def close_window(self):
        write(os.path.join(self.profile, "close.signal"), "")

    def test_open_log_in_second_window_close(self):
        p = self.launch()
        r = self.result()
        self.assertEqual((r.get("login_status"), r.get("state_status"), r.get("can_quit")), (302, 200, True), r)
        port, token = self.port_token(r)
        st = launcher.read_state(self.state_file)
        self.assertEqual(st["port"], port)
        self.assertTrue(launcher.pid_alive(st["pid"]))
        self.assertTrue(launcher.backend_answers(port))
        # double-click again: one more window on the same backend; its address carries no token (the cookie is in the profile)
        p2 = self.launch()
        self.assertEqual(p2.wait(30), 0, p2.stderr.read())
        self.assertTrue(until(lambda: any(f.startswith("handoff-") for f in os.listdir(self.profile)), 10))
        hand = [f for f in os.listdir(self.profile) if f.startswith("handoff-")][0]
        self.assertIn("--app=http://127.0.0.1:%d/" % port, json.loads(read(os.path.join(self.profile, hand))))
        self.assertTrue(launcher.pid_alive(st["pid"]), "the second launch does not disturb the first")
        # close the window: the backend stops, the launcher ends
        t0 = time.time()
        self.close_window()
        self.assertEqual(p.wait(40), 0, p.stderr.read())
        self.assertLess(time.time() - t0, 15)
        self.assertTrue(until(lambda: not launcher.pid_alive(st["pid"]), 10))
        self.assertFalse(os.path.exists(self.state_file), "the backend removes its state file")
        self.assertFalse(os.path.exists(self.stop_file), "and the stop file")
        llog, blog = read(os.path.join(self.state, "launcher.log")), read(os.path.join(self.state, "backend.log"))
        self.assertIn("all windows closed; backend stopped cleanly", llog)
        self.assertIn("cc-free GUI: http://127.0.0.1:%d/" % port, blog)
        for text in (llog, blog):
            self.assertNotIn(token, text)
            self.assertNotIn("token=", text)
        if os.name != "nt":                                        # macOS: the browser outlives its window; we stop it
            self.assertTrue(until(lambda: os.path.exists(os.path.join(self.profile, "browser_stopped")), 10) or
                            "browser pid" in llog, "the browser cc-free started was stopped")
            self.assertIn("browser pid", llog)

    def test_quit_from_settings_ends_the_launcher_too(self):
        p = self.launch()
        port, token = self.port_token(self.result())
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/?token=" + token, headers={"Host": "127.0.0.1:%d" % port})
        r = conn.getresponse()
        r.read()
        cookie = r.getheader("Set-Cookie").split(";")[0]
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/shutdown", body=b"{}", headers={"Host": "127.0.0.1:%d" % port, "Cookie": cookie, "X-CCGUI": "1",
                                                                   "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 202)
        conn.close()
        self.assertEqual(p.wait(30), 0, p.stderr.read())
        self.assertIn("backend ended by itself", read(os.path.join(self.state, "launcher.log")))
        self.assertFalse(os.path.exists(self.state_file))

    def test_a_stale_stop_file_does_not_stop_the_new_backend(self):
        write(self.stop_file, "left over")
        p = self.launch()
        self.assertEqual(self.result()["state_status"], 200)
        time.sleep(1.5)
        st = launcher.read_state(self.state_file)
        self.assertTrue(st and launcher.pid_alive(st["pid"]))
        self.close_window()
        self.assertEqual(p.wait(40), 0, p.stderr.read())

    def test_a_backend_nobody_looks_after_is_replaced(self):
        os.makedirs(self.state, exist_ok=True)
        orphan = subprocess.Popen([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-gateway", "--port", "0", "--root", self.root,
                                   "--state-file", self.state_file, "--stop-file", self.stop_file], env=self.env(),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **SPAWN)
        self.procs.append(orphan)
        self.assertTrue(until(lambda: (launcher.read_state(self.state_file) or {}).get("pid") == orphan.pid, 30))
        p = self.launch()
        self.assertEqual(self.result()["state_status"], 200)
        self.assertEqual(orphan.wait(30), 0, "stopped through the stop file, not killed")
        st = launcher.read_state(self.state_file)
        self.assertNotEqual(st["pid"], orphan.pid)
        self.assertIn("no window and no launcher left", read(os.path.join(self.state, "launcher.log")))
        self.close_window()
        self.assertEqual(p.wait(40), 0, p.stderr.read())

    def test_the_profile_is_reset_once_and_tidied_after_the_window_closed(self):
        old = {"Local State": "{}", os.path.join("Default", "Login Data"): "synced from the account",
               os.path.join("component_crx_cache", "big.crx"): "x" * 5000,
               os.path.join("BrowserMetrics", "BrowserMetrics-6B0067F1-81A8.pma"): "x" * 5000}
        for rel, text in old.items():
            write(os.path.join(self.profile, rel), text)
        p = self.launch()
        self.assertEqual(self.result()["state_status"], 200)
        for rel in old:
            if rel != "Local State":
                self.assertFalse(os.path.exists(os.path.join(self.profile, rel)), rel + ": the old profile was emptied")
        self.assertTrue(os.path.isfile(os.path.join(self.profile, "cc-free-profile.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.profile, "BrowserMetrics")), "placeholder against .pma files")
        self.assertTrue(os.path.isfile(os.path.join(self.profile, "Local State")), "prepare_profile wrote it again")
        write(os.path.join(self.profile, "EdgeOnDeviceSpeechModel", "model.bin"), "downloaded while the window was open")
        self.close_window()
        self.assertEqual(p.wait(40), 0, p.stderr.read())
        self.assertFalse(os.path.exists(os.path.join(self.profile, "EdgeOnDeviceSpeechModel")), "tidied after the window closed")
        self.assertFalse(os.path.exists(os.path.join(self.profile, "fake_result.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.profile, "Local State")))
        llog = read(os.path.join(self.state, "launcher.log"))
        self.assertIn("edge profile (start): reset", llog)
        self.assertIn("edge profile (exit): tidy", llog)

    def test_the_backend_keeps_its_port_from_start_to_start(self):
        ports = []
        for _ in range(2):
            p = self.launch()
            ports.append(self.port_token(self.result())[0])
            self.close_window()
            self.assertEqual(p.wait(40), 0, p.stderr.read())
            for left in ("fake_result.json", "close.signal"):               # the exit tidy removes them already
                self.assertFalse(os.path.exists(os.path.join(self.profile, left)), left)
        self.assertEqual(ports[0], ports[1], "same address, so the page keeps its theme, drafts and window position")
        self.assertTrue(launcher.PORT_RANGE[0] <= ports[0] < launcher.PORT_RANGE[1])
        self.assertEqual(json.loads(read(os.path.join(self.state, "port.json"))), {"port": ports[0], "misses": 0})

    def test_no_window_stops_the_backend_and_says_so(self):
        p = self.launch(browser=[sys.executable, "-I", "-c", "pass"], extra=["--window-grace", "3"])
        self.assertEqual(p.wait(60), 1)
        self.assertIn("窗口没有打开", p.stderr.read())
        self.assertFalse(os.path.exists(self.state_file), "the backend was stopped")
        log = read(os.path.join(self.state, "launcher.log"))
        self.assertIn("no window came up; backend stopped cleanly", log)
        if os.name != "nt":
            self.assertIn("opening the window once more", log, "macOS: one more window before giving up")
            self.assertIn("requests to the backend: 0", log)


if __name__ == "__main__":
    unittest.main()
