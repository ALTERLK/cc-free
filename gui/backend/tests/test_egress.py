"""The egress guard (gateway\\egress.py, DESIGN 9r): the engine's only way out. Offline: every "remote" host here is a
socket on 127.0.0.1, and the refused hosts are never connected to (the guard answers 403 before it would)."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from support import RUN  # noqa: E402

GATEWAY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "gateway")
sys.path.insert(0, GATEWAY_DIR)
import egress  # noqa: E402


class Echo:
    """A stand-in for a site on the internet: echoes what it gets."""

    def __init__(self):
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(8)
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    @staticmethod
    def _echo(c):
        with c:
            while True:
                d = c.recv(4096)
                if not d:
                    return
                c.sendall(d)

    def close(self):
        self.s.close()


def connect(port, target):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target, target)).encode())
    head = b""
    while b"\r\n\r\n" not in head:
        d = s.recv(4096)
        if not d:
            break
        head += d
    return s, head.split(b"\r\n", 1)[0].decode()


class Guard(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="egress-", dir=RUN)
        self.rules = os.path.join(self.d, "egress.json")
        self.record = os.path.join(self.d, "record.jsonl")
        self.lines = []
        self.g = egress.Guard(0, rules_path=self.rules, log=self.lines.append, record_path=self.record)
        self.g.upstream = None                  # whatever proxy this machine has, the test talks to its own sockets
        self.port = self.g.start()
        self.echo = Echo()

    def tearDown(self):
        self.g.stop()
        self.echo.close()

    def test_passes_other_hosts_untouched(self):
        s, status = connect(self.port, "127.0.0.1:%d" % self.echo.port)
        with s:
            self.assertIn(" 200 ", status)
            s.sendall(b"hello through the guard")
            self.assertEqual(s.recv(100), b"hello through the guard")
        self.assertEqual(self.g.status()["passed"], 1)

    def test_refuses_anthropic_and_telemetry(self):
        for host in ("api.anthropic.com", "claude.ai", "x.claude.com", "http-intake.logs.us5.datadoghq.com",
                     "o1.ingest.sentry.io", "storage.googleapis.com", "API.Anthropic.com."):
            s, status = connect(self.port, host + ":443")
            s.close()
            self.assertIn(" 403 ", status, host)
        for host in ("github.com", "api.githubcopilot.com", "anthropic.com.example.org", "notclaude.ai"):
            self.assertFalse(self.g.refuses(host), host)
        st = self.g.status()
        self.assertEqual(st["blocked"], 7)
        self.assertIn("api.anthropic.com", [r["host"] for r in st["recent"]])
        rec = [json.loads(l) for l in open(self.record, encoding="utf-8")]
        self.assertEqual({r["verdict"] for r in rec}, {"refused"})
        self.assertEqual(len(rec), 7)
        self.assertTrue(any("egress refused host=api.anthropic.com" in l for l in self.lines))

    def test_only_connect(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        with s:
            s.sendall(b"GET http://api.anthropic.com/ HTTP/1.1\r\nHost: api.anthropic.com\r\n\r\n")
            self.assertIn(b" 405 ", s.recv(200))
        s, status = connect(self.port, "bad!host:443")
        s.close()
        self.assertIn(" 400 ", status)

    def test_rules_file(self):
        with open(self.rules, "w", encoding="utf-8") as f:
            json.dump({"block": ["example.org"], "allow": ["storage.googleapis.com", "anthropic.com", "claude.ai"]}, f)
        time.sleep(0.05)
        s, status = connect(self.port, "www.example.org:443")
        s.close()
        self.assertIn(" 403 ", status, "a host added in egress.json")
        self.assertFalse(self.g.refuses("storage.googleapis.com"), "an extra default can be made passable again")
        self.assertTrue(self.g.refuses("api.anthropic.com"), "Anthropic's own hosts can never be allowed")
        self.assertTrue(self.g.refuses("claude.ai"))
        with open(self.rules, "w", encoding="utf-8") as f:
            f.write("{broken")
        time.sleep(0.05)
        self.g._reload()
        self.assertTrue(self.g.refuses("storage.googleapis.com"), "a broken file falls back to the full default list")
        self.assertIn("unreadable", self.g.problem)

    def test_upstream_proxy_from_environment(self):
        self.assertEqual(egress.upstream_proxy({"HTTPS_PROXY": "http://10.0.0.2:7890"}), ("10.0.0.2", 7890))
        self.assertEqual(egress.upstream_proxy({"https_proxy": "127.0.0.1:1080"}), ("127.0.0.1", 1080))
        self.assertIsNone(egress.upstream_proxy({}))
        self.assertIsNone(egress.upstream_proxy({"HTTPS_PROXY": "socks5://h:1"}))

    def test_chains_through_the_users_proxy(self):
        outer = egress.Guard(0, log=lambda l: None)      # plays the user's own proxy (it passes anything not refused)
        outer.upstream = None
        outer.start()
        try:
            self.g.upstream = ("10.255.255.1", 1)            # not loopback targets only: loopback always goes direct
            s, status = connect(self.port, "127.0.0.1:%d" % self.echo.port)
            s.close()
            self.assertIn(" 200 ", status)
            self.assertEqual(outer.status()["passed"], 0, "a loopback target never goes through the upstream proxy")
            self.g.upstream = ("127.0.0.1", outer.port)
            sock = egress._open_via(self.g.upstream, "127.0.0.1", self.echo.port)
            with sock:
                sock.sendall(b"via")
                self.assertEqual(sock.recv(10), b"via")
            self.assertEqual(outer.status()["passed"], 1)
        finally:
            outer.stop()


if __name__ == "__main__":
    unittest.main()
