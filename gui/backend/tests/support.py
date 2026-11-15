"""Shared helpers for the backend tests (mock engine, temp roots inside the cc-free tree, event collection)."""
import json
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)
from ccgui.config import Config  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402

MOCK = os.path.join(HERE, "mockclaude.py")
REPO = os.path.dirname(os.path.dirname(BACKEND))
RUN = os.path.join(REPO, "gui", "testkit", "run")   # inside the cc-free root, where the launcher rules allow working directories

PROFILES = {"default": "normal", "profiles": {
    "normal": {"name": "普通模型", "upstream": "default", "model": "m1"},
    "chat": {"name": "聊天专用", "upstream": "alt", "model": "m2", "tools": "off", "uncensored": True,
             "system_prompt_file": "prompts/chat.txt", "autocompact": 120000, "context_window": 131072},
}}


class Env:
    """A temp cc-free root with profiles.json, a prompt file and a web folder; plus a Config that runs the mock engine."""

    def __init__(self, **cfg_kw):
        os.makedirs(RUN, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="bk-", dir=RUN)
        os.makedirs(os.path.join(self.root, "prompts"))
        os.makedirs(os.path.join(self.root, "web"))
        with open(os.path.join(self.root, "prompts", "chat.txt"), "w", encoding="utf-8") as f:
            f.write("You are a plain chat assistant.")
        self.write_profiles(cfg_kw.pop("profiles", PROFILES))
        self.home = os.path.join(self.root, "home")                   # the engine's config dir (transcripts): never the real one
        kw = dict(root=self.root, web_dir=os.path.join(self.root, "web"), home=self.home, engine_tmp=os.path.join(self.root, "tmp"), memory_helper=False, auto_judge=False, experience=False,
                  engine_argv_prefix=(sys.executable, "-I", "-X", "utf8", MOCK), manage_gateway=False, init_timeout=20.0)
        # never the real port 4010: the user's own gateway may be running there (a "gateway down" test would then see it)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            kw["gateway_port"] = s.getsockname()[1]
        kw.update(cfg_kw)
        self.cfg = Config(**kw)
        self.manager = SessionManager(self.cfg)

    def write_profiles(self, doc):
        with open(os.path.join(self.root, "profiles.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def close(self):
        try:
            self.manager.close_all()
        finally:
            shutil.rmtree(self.root, ignore_errors=True)


class Collector:
    """Subscribes to a session and records every event (persisted and live) in arrival order."""

    def __init__(self, session, after=0):
        self.session, self.events, self.stop = session, [], False
        self.q, backlog = session.subscribe(after)
        self.events += backlog
        self.cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop:
            try:
                ev = self.q.get(timeout=0.2)
            except Exception:
                continue
            with self.cv:
                self.events.append(ev)
                self.cv.notify_all()

    def wait(self, pred, timeout=20.0, start=0):
        """First event at index >= start satisfying pred (blocks); raises AssertionError on timeout."""
        end = time.time() + timeout
        with self.cv:
            i = start
            while True:
                while i < len(self.events):
                    if pred(self.events[i]):
                        return i, self.events[i]
                    i += 1
                rem = end - time.time()
                if rem <= 0:
                    raise AssertionError("timed out waiting for an event; saw: %s" % [e.get("type") for e in self.events][-25:])
                self.cv.wait(min(rem, 0.2))

    def types(self, start=0):
        with self.cv:
            return [e["type"] for e in self.events[start:]]

    def of(self, typ, start=0):
        with self.cv:
            return [e for e in self.events[start:] if e["type"] == typ]

    def mark(self):
        with self.cv:
            return len(self.events)

    def close(self):
        self.stop = True
        self.session.unsubscribe(self.q)


class Api:
    """Raw HTTP client for the backend. Every request opens its own connection, so the headers are exactly what we pass."""

    def __init__(self, app):
        self.app = app
        self.port = app.port
        self.cookie = None

    def _headers(self, host, cookie, csrf, extra, body_len=None, ctype=None):
        h = {"Host": host or "127.0.0.1:%d" % self.port}
        if cookie and self.cookie:
            h["Cookie"] = "ccgui=" + self.cookie
        if csrf:
            h["X-CCGUI"] = "1"
        if ctype:
            h["Content-Type"] = ctype
        if body_len is not None:
            h["Content-Length"] = str(body_len)
        h.update(extra or {})
        return {k: v for k, v in h.items() if v is not None}

    def req(self, method, path, body=None, host=None, cookie=True, csrf=None, headers=None, raw=None, ctype="application/json"):
        """-> (status, response headers (lower-case keys), body bytes). `body` is JSON-encoded, `raw` is sent as given."""
        import http.client
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        if csrf is None:
            csrf = method not in ("GET", "HEAD")
        h = self._headers(host, cookie, csrf, headers, len(data) if data is not None else None, ctype if data is not None else None)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                conn.putheader(k, v)
            conn.endheaders(data)
            r = conn.getresponse()
            out = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, out
        finally:
            conn.close()

    def json(self, method, path, body=None, **kw):
        st, hd, data = self.req(method, path, body, **kw)
        try:
            return st, json.loads(data.decode("utf-8"))
        except ValueError:
            return st, data

    def get(self, path, **kw):
        return self.json("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.json("POST", path, {} if body is None else body, **kw)

    def login(self, token):
        """The real flow: exchange the launch token for the cookie. Returns the raw Set-Cookie header (or None)."""
        st, hd, _ = self.req("GET", "/?token=" + token, cookie=False)
        sc = hd.get("set-cookie")
        if st == 302 and sc:
            self.cookie = sc.split(";")[0].split("=", 1)[1]
        return sc


class Sse:
    """Reads one /events stream. `events` are the parsed data payloads, `ids` the SSE ids seen."""

    def __init__(self, api, sid, last_event_id=None, query="", host=None, cookie=True):
        self.events, self.ids, self.comments = [], [], 0
        self.eof, self._closing = False, False
        self.q = queue.Queue()
        h = api._headers(host, cookie, False, {"Last-Event-ID": str(last_event_id) if last_event_id is not None else None})
        request = "GET /api/sessions/%s/events%s HTTP/1.1\r\n%s\r\n" % (sid, query, "".join("%s: %s\r\n" % kv for kv in h.items()))
        self.sock = socket.create_connection(("127.0.0.1", api.port), timeout=10)
        self.sock.sendall(request.encode("latin-1"))
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            raw += chunk
        head, _, self._buf = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        self.status = int(lines[0].split()[1])
        self.headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if self.status == 200:
            self.sock.settimeout(0.5)                   # the reader polls so that close() can stop it without any socket tricks
            threading.Thread(target=self._pump, daemon=True).start()
        else:
            self.q.put(None)

    def _pump(self):
        """Reader thread: parses SSE messages into (id, data) tuples on the queue; None marks the end of the stream."""
        buf, mid, data = self._buf, None, []
        try:
            while not self._closing:
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8").rstrip("\r")
                    if line == "":
                        if data:
                            self.q.put((mid, "\n".join(data)))
                        mid, data = None, []
                    elif line.startswith(":"):
                        self.comments += 1
                    elif line.startswith("id:"):
                        mid = int(line[3:].strip())
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
        except (OSError, ValueError):
            pass
        finally:
            self.q.put(None)

    def _next(self, deadline):
        """-> (id, event) | None at EOF | 'timeout'."""
        while True:
            rem = deadline - time.time()
            if rem <= 0:
                return "timeout"
            try:
                m = self.q.get(timeout=min(rem, 0.5))
            except queue.Empty:
                continue
            if m is None:
                self.eof = True
                self.q.put(None)                       # stay at EOF for later calls
                return None
            return m[0], json.loads(m[1])

    def read_until(self, pred, timeout=20.0):
        """Read messages until one satisfies pred; returns it. AssertionError on timeout or EOF first."""
        deadline = time.time() + timeout
        while True:
            m = self._next(deadline)
            if m is None:
                raise AssertionError("stream ended; saw %s" % [e["type"] for e in self.events][-20:])
            if m == "timeout":
                raise AssertionError("timed out; saw %s" % [e["type"] for e in self.events][-20:])
            self.ids.append(m[0])
            self.events.append(m[1])
            if pred(m[1]):
                return m[1]

    def read_to_eof(self, timeout=10.0):
        deadline = time.time() + timeout
        while True:
            m = self._next(deadline)
            if m is None:
                return True
            if m == "timeout":
                return False
            self.ids.append(m[0])
            self.events.append(m[1])

    def close(self):
        self._closing = True                            # the reader notices within 0.5 s and stops
        try:
            self.sock.close()
        except OSError:
            pass


class ServerEnv(Env):
    """Env + a running HTTP server on a random loopback port, a web folder with a few files, and a logged-in Api."""
    TOKEN = "launch-token-for-tests"

    def __init__(self, gateway=None, **cfg_kw):
        super().__init__(**cfg_kw)
        from ccgui.server import App, make_server
        self.manager.gateway = gateway
        web = self.cfg.web_dir
        os.makedirs(os.path.join(web, "sub"), exist_ok=True)
        for rel, text in (("index.html", "<!doctype html><title>t</title><script src=app.js></script>"), ("app.js", "console.log(1)"),
                          ("sub/style.css", "body{}"), ("data.json", "{}"), ("blob.bin", "x")):
            with open(os.path.join(web, rel), "w", encoding="utf-8") as f:
                f.write(text)
        with open(os.path.join(self.root, "secret.txt"), "w", encoding="utf-8") as f:       # inside the root, outside the web folder
            f.write("TOP-SECRET")
        self.app = App(self.cfg, self.manager, gateway, token=self.TOKEN)
        self.httpd = make_server(self.app, 0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        self.api = Api(self.app)
        self.api.login(self.TOKEN)
        self.streams = []

    def sse(self, sid, **kw):
        s = Sse(self.api, sid, **kw)
        self.streams.append(s)
        return s

    def close(self):
        for s in self.streams:
            s.close()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        finally:
            super().close()


def is_(typ, **kw):
    return lambda e: e["type"] == typ and all(e.get(k) == v for k, v in kw.items())


def until(pred, timeout=15.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False
