"""GatewaySupervisor with a tiny stand-in gateway script (the real gateway is covered by testkit/test_gateway_routing.py)."""
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402

RUN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "gui", "testkit", "run")

# TCPServer, like the real gateway, does not look up a host name when it binds (slow on some Macs)
FAKE = '''
import socketserver, sys
from http.server import BaseHTTPRequestHandler
port = int(sys.argv[sys.argv.index("--port") + 1])
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass
class S(socketserver.TCPServer):
    allow_reuse_address = True
S(("127.0.0.1", port), H).serve_forever()
'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Case(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="gw-", dir=RUN)
        self.port = free_port()
        self.sups = []

    def tearDown(self):
        for s in self.sups:
            s.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def script(self, body):
        p = os.path.join(self.root, "gw.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return p

    def sup(self, script=None, **kw):
        kw.setdefault("home", os.path.join(self.root, "home"))
        cfg = Config(root=self.root, gateway_script=script or self.script(FAKE), gateway_port=self.port, **kw)
        s = GatewaySupervisor(cfg)
        self.sups.append(s)
        return s


class Probe(Case):
    def test_refused_is_down_and_any_http_answer_is_up(self):
        self.assertFalse(probe(self.port, timeout=0.5))

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", self.port), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            self.assertTrue(probe(self.port))
        finally:
            srv.shutdown()
            srv.server_close()


class Supervising(Case):
    def test_starts_the_gateway_and_stops_it(self):
        s = self.sup()
        st = s.ensure(wait=20)
        self.assertTrue(st["up"], st)
        self.assertTrue(st["started_by_us"])
        self.assertIsNone(st["error"])
        pid = s.proc.pid
        self.assertTrue(probe(self.port))
        s.stop()
        self.assertFalse(probe(self.port, timeout=0.5))
        self.assertFalse(s.started_by_us)
        self.assertIsNone(s.proc)
        self.assertNotEqual(pid, 0)

    def test_ensure_is_idempotent(self):
        s = self.sup()
        s.ensure(wait=20)
        pid = s.proc.pid
        st = s.ensure()
        self.assertTrue(st["up"])
        self.assertEqual(s.proc.pid, pid, "a gateway that already answers is not started a second time")

    def test_an_existing_gateway_is_left_alone(self):
        srv = HTTPServer(("127.0.0.1", self.port), type("H", (BaseHTTPRequestHandler,), {
            "do_GET": lambda h: (h.send_response(401), h.send_header("Content-Length", "0"), h.end_headers()),
            "log_message": lambda *a: None}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            s = self.sup()
            st = s.ensure()
            self.assertTrue(st["up"])
            self.assertFalse(st["started_by_us"])
            self.assertIsNone(s.proc)
            s.stop()                                                            # must not touch what it did not start
            self.assertTrue(probe(self.port))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_extra_arguments_are_passed(self):
        marker = os.path.join(self.root, "args.txt")
        body = ("import sys\nopen(%r, 'w').write(' '.join(sys.argv[1:]))\n" % marker) + FAKE
        s = self.sup(script=self.script(body), gateway_args=("--profiles", "x.json"))
        self.assertTrue(s.ensure(wait=20)["up"])
        with open(marker, encoding="utf-8") as f:
            got = f.read()
        self.assertTrue(got.startswith("--port %d --profiles x.json --keys-dir " % self.port), got)
        self.assertIn(" --admin-file ", got, "the keys folder and the admin file are always named")

    def test_missing_script(self):
        s = self.sup(script=os.path.join(self.root, "nope.py"))
        st = s.ensure()
        self.assertFalse(st["up"])
        self.assertIn("找不到", st["error"])

    def test_gateway_that_exits_at_once_is_reported_with_its_exit_code(self):
        s = self.sup(script=self.script("import sys\nsys.exit(7)\n"))
        st = s.ensure(wait=20)
        self.assertFalse(st["up"])
        self.assertIn("退出码 7", st["error"])

    def test_gateway_that_never_answers_times_out(self):
        s = self.sup(script=self.script("import time\ntime.sleep(60)\n"))
        st = s.ensure(wait=1.0)
        self.assertFalse(st["up"])
        self.assertIn("没有响应", st["error"])
        s.stop()                                                                # the hung process is killed too
        self.assertIsNone(s.proc)

    def test_stop_is_safe_twice_and_before_any_start(self):
        s = self.sup()
        s.stop()
        s.ensure(wait=20)
        s.stop()
        s.stop()

    def test_status_after_the_process_died_on_its_own(self):
        s = self.sup()
        s.ensure(wait=20)
        s.proc.kill()
        s.proc.wait(10)
        st = s.status()
        self.assertFalse(st["up"])
        self.assertFalse(st["started_by_us"])
        st = s.ensure(wait=20)                                                  # and it can be brought back
        self.assertTrue(st["up"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
