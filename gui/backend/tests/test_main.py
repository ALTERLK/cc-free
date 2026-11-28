"""The user-facing entry point: python -I -X utf8 run.py (a real child process, no gateway, scratch root)."""
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import RUN, until  # noqa: E402

RUN_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")


class Case(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="main-", dir=RUN)
        with open(os.path.join(self.root, "profiles.json"), "w", encoding="utf-8") as f:
            f.write('{"default": "normal", "profiles": {"normal": {"name": "N", "upstream": "default", "model": "m"}}}')
        self.proc = None

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        for f in (self.proc.stdout, self.proc.stderr) if self.proc else ():
            try:
                f.close()
            except OSError:
                pass
        shutil.rmtree(self.root, ignore_errors=True)

    def env(self, **extra):
        """The engines' temp root inside the scratch folder: the backend tidies it at start and exit (never the real one)."""
        return dict(os.environ, CC_FREE_TMPDIR=os.path.join(self.root, "tmp"), **extra)

    def launch(self, *extra):
        self.proc = subprocess.Popen([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-gateway", "--port", "0", "--root", self.root, *extra],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.env(),
                                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000)
        box = {}

        def read():
            box["line"] = self.proc.stdout.readline()

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(30)
        line = box.get("line", "")
        m = re.match(r"^cc-free GUI: http://127\.0\.0\.1:(\d+)/\?token=([A-Za-z0-9_-]{20,})\s*$", line)
        self.assertTrue(m, "unexpected first line: %r (stderr: %s)" % (line, self._stderr_now()))
        return int(m.group(1)), m.group(2)

    def _stderr_now(self):
        return ""

    def request(self, port, path, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", path, headers={"Cookie": "ccgui=" + cookie} if cookie else {})
        r = conn.getresponse()
        body = r.read()
        hd = {k.lower(): v for k, v in r.getheaders()}
        conn.close()
        return r.status, hd, body


class InProcess(Case):
    """Console control events are not deliverable from some environments, so shutdown is also tested in-process:
    main() runs in this thread and a helper thread raises SIGINT, exactly what Ctrl+C does to the handler."""

    def test_ctrl_c_shuts_the_server_down_cleanly_and_frees_the_port(self):
        import contextlib
        import io
        import socket
        from ccgui.__main__ import main
        buf, seen = io.StringIO(), {}

        def poke():
            m = None
            for _ in range(200):
                m = re.search(r"127\.0\.0\.1:(\d+)/\?token=", buf.getvalue())
                if m:
                    break
                time.sleep(0.1)
            seen["port"] = int(m.group(1))
            seen["status"] = self.request(seen["port"], "/api/state")[0]          # 401 = serving, API closed without the cookie
            signal.raise_signal(signal.SIGINT)

        t = threading.Thread(target=poke, daemon=True)
        t.start()
        old = signal.getsignal(signal.SIGINT)
        old_tmp = os.environ.get("CC_FREE_TMPDIR")
        os.environ["CC_FREE_TMPDIR"] = os.path.join(self.root, "tmp")
        try:
            with contextlib.redirect_stdout(buf):
                code = main(["--no-gateway", "--port", "0", "--root", self.root])
        finally:
            if old_tmp is None:
                os.environ.pop("CC_FREE_TMPDIR", None)
            else:
                os.environ["CC_FREE_TMPDIR"] = old_tmp
            signal.signal(signal.SIGINT, old)
            if hasattr(signal, "SIGBREAK"):
                signal.signal(signal.SIGBREAK, signal.SIG_DFL)
        t.join(10)
        self.assertEqual((code, seen.get("status")), (0, 401))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", seen["port"]), timeout=2).close()


class Entry(Case):
    def test_prints_the_launch_url_serves_and_stops_on_ctrl_break(self):
        port, token = self.launch()
        st, hd, body = self.request(port, "/api/state")
        self.assertEqual(st, 401, "the API is closed until the token has been exchanged")
        st, hd, _ = self.request(port, "/?token=" + token)
        self.assertEqual(st, 302)
        cookie = hd["set-cookie"].split(";")[0].split("=", 1)[1]
        st, hd, body = self.request(port, "/api/state", cookie)
        self.assertEqual(st, 200)
        self.assertIn(b'"profiles"', body)
        self.assertIn(b'"cycle_modes"', body)
        self.assertNotIn(b'full_access', body)
        st, hd, body = self.request(port, "/")                                   # no front-end folder yet -> the placeholder page
        self.assertEqual(st, 200)
        try:
            self.proc.send_signal(signal.CTRL_BREAK_EVENT)
        except (OSError, ValueError):
            self.skipTest("console control events cannot be delivered in this environment")
        try:
            code = self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.skipTest("console control events are not delivered in this environment")
        self.assertEqual(code, 0, "a graceful shutdown exits with code 0")

    def test_only_the_launch_url_is_printed_never_anything_secret(self):
        port, token = self.launch()
        self.proc.kill()
        self.proc.wait(10)
        rest = self.proc.stdout.read()
        self.assertNotIn("key", rest.lower())

    def test_two_instances_get_different_ports_and_tokens(self):
        port1, tok1 = self.launch()
        first = self.proc
        port2, tok2 = self.launch()
        try:
            self.assertNotEqual((port1, tok1), (port2, tok2))
            self.assertNotEqual(tok1, tok2)
            st, _, _ = self.request(port2, "/?token=" + tok1)
            self.assertEqual(st, 403, "a token only works on the instance that printed it")
        finally:
            first.kill()
            first.wait(10)
            for f in (first.stdout, first.stderr):
                f.close()

    def test_unknown_argument_is_a_usage_error(self):
        p = subprocess.run([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-such-flag"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("usage", p.stderr.lower())


class LauncherSwitches(Case):
    """What the desktop launcher (gui\\launcher.py) relies on: CCGUI_TOKEN, --state-file and --stop-file."""

    def start(self, *extra, token=None):
        env = self.env()
        if token is not None:
            env["CCGUI_TOKEN"] = token
        self.proc = subprocess.Popen([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-gateway", "--port", "0", "--root", self.root, *extra],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env,
                                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000)
        box = {}
        t = threading.Thread(target=lambda: box.update(line=self.proc.stdout.readline()), daemon=True)
        t.start()
        t.join(30)
        m = re.match(r"^cc-free GUI: http://127\.0\.0\.1:(\d+)/(\S*)\s*$", box.get("line", ""))
        self.assertTrue(m, "unexpected first line: %r" % box.get("line"))
        return int(m.group(1)), m.group(2)

    def test_a_token_from_the_launcher_is_used_and_never_printed(self):
        tok = "launcher-given-token_0123456789"
        port, rest = self.start(token=tok)
        self.assertEqual(rest, "", "no token in the printed URL: the launcher's log would keep it")
        self.assertEqual(self.request(port, "/?token=" + tok)[0], 302)
        self.proc.kill()
        self.proc.wait(10)
        self.assertNotIn(tok, self.proc.stdout.read() + self.proc.stderr.read())

    def test_the_token_is_taken_out_of_the_environment(self):
        from ccgui.__main__ import take_token
        os.environ["CCGUI_TOKEN"] = "x" * 24
        try:
            self.assertEqual(take_token(), "x" * 24)
            self.assertNotIn("CCGUI_TOKEN", os.environ, "engines started later must not inherit it")
            self.assertIsNone(take_token())
            os.environ["CCGUI_TOKEN"] = "short"
            with self.assertRaises(ValueError):
                take_token()
        finally:
            os.environ.pop("CCGUI_TOKEN", None)

    def test_a_malformed_token_is_refused(self):
        p = subprocess.run([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-gateway", "--root", self.root], capture_output=True,
                           text=True, timeout=30, env=dict(os.environ, CCGUI_TOKEN="bad token!"), creationflags=0x08000000)
        self.assertEqual(p.returncode, 2)
        self.assertIn("CCGUI_TOKEN", p.stderr)
        self.assertNotIn("bad token!", p.stdout + p.stderr)

    def test_state_file_and_stop_file(self):
        sf, stop = os.path.join(self.root, "backend.json"), os.path.join(self.root, "backend.stop")
        with open(stop, "w", encoding="utf-8") as fh:
            fh.write("left over from an earlier run")
        port, _ = self.start("--state-file", sf, "--stop-file", stop)
        self.assertTrue(until(lambda: os.path.exists(sf), 10))
        with open(sf, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertEqual((d["pid"], d["port"]), (self.proc.pid, port))
        time.sleep(1.2)
        self.assertIsNone(self.proc.poll(), "a stale stop file is cleared, not obeyed")
        with open(stop, "w", encoding="utf-8") as fh:
            fh.write("stop")
        self.assertEqual(self.proc.wait(15), 0, "the stop file shuts it down cleanly")
        self.assertFalse(os.path.exists(sf), "state file removed on exit")
        self.assertFalse(os.path.exists(stop), "stop file removed on exit")

    def test_a_taken_port_is_given_up_only_with_port_fallback(self):
        import socket
        taken = socket.socket()
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        busy = taken.getsockname()[1]
        try:
            port, _ = self.start("--port", str(busy), "--port-fallback")
            self.assertNotEqual(port, busy)
            self.assertEqual(self.request(port, "/api/state")[0], 401, "serving on the other port")
            self.proc.kill()
            self.proc.wait(10)
            self.assertIn("port %d is not free" % busy, self.proc.stderr.read())
            p = subprocess.run([sys.executable, "-I", "-X", "utf8", RUN_PY, "--no-gateway", "--root", self.root, "--port", str(busy)],
                               capture_output=True, text=True, timeout=30, env=self.env(), creationflags=0x08000000)
            self.assertNotEqual(p.returncode, 0, "without --port-fallback a taken port is an error")
        finally:
            taken.close()

    def test_the_engines_temp_root_is_tidied_at_start_and_at_exit(self):
        base = os.path.join(self.root, "tmp", "claude")
        old = os.path.join(base, "fswatch-probe-old")
        new = os.path.join(base, "fswatch-probe-new")
        keep = os.path.join(base, "bundled-skills", "SKILL.md")
        for d in (old, new):
            os.makedirs(d)
        os.makedirs(os.path.dirname(keep))
        with open(keep, "w", encoding="utf-8") as fh:
            fh.write("reused by the engine")
        t = time.time() - 3600
        os.utime(old, (t, t))
        stop = os.path.join(self.root, "backend.stop")
        port, _ = self.start("--stop-file", stop)
        self.assertFalse(os.path.exists(old), "a start-up probe left by an earlier run goes at start")
        self.assertTrue(os.path.exists(new), "a fresh one may still belong to a starting engine")
        with open(stop, "w", encoding="utf-8") as fh:
            fh.write("stop")
        self.assertEqual(self.proc.wait(15), 0)
        self.assertFalse(os.path.exists(new), "at exit our engines are gone: every probe folder goes")
        self.assertTrue(os.path.isfile(keep))
        self.assertIn("housekeeping (start)", self.proc.stderr.read())


if __name__ == "__main__":
    unittest.main(verbosity=2)
