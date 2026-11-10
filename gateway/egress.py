"""egress.py - the engine's only way out to the internet (cc-free DESIGN 9r). Stdlib only; runs inside gateway.py.

cc-free.ps1 starts the engine with HTTPS_PROXY pointing here (NO_PROXY keeps 127.0.0.1, so the engine's own traffic to
the gateway never comes this way). Every https connection the engine - or a command it runs - opens to the internet is a
CONNECT request to this proxy, which sees the host name only (never the content: it does not decrypt anything):

  * Anthropic's own hosts, and the telemetry / download services the engine has built in -> refused (403) and counted
  * every other host (web pages, the GitHub connector, pip / git / npm in a terminal command) -> passed through as is

Anthropic's own domains are always refused; gateway\\egress.json can add hosts ("block") or make an extra one passable
again ("allow"), never an Anthropic one. With CC_FREE_EGRESS_RECORD=<file> every CONNECT (passed or refused) is also
written there as a JSON line - the engine compatibility check uses it to prove a version opens no outside connection."""
import json
import os
import re
import select
import socket
import threading
import time

ALWAYS = ("anthropic.com", "claude.ai", "claude.com")
DEFAULT_BLOCK = ALWAYS + (
    "datadoghq.com", "datadoghq.eu",            # the engine's built-in telemetry intake
    "sentry.io",                                # error reports
    "statsig.com", "statsigapi.net", "featuregates.org", "growthbook.io",   # feature-flag services
    "storage.googleapis.com",                   # where the engine fetches its updates and the official plugin list
)
HOST_RE = re.compile(r"^[a-z0-9._-]{1,253}$|^\[[0-9a-f:.]+\]$")
HEAD_MAX = 8192
RECENT_MAX = 20


def _norm(host):
    return (host or "").strip().lower().rstrip(".")


def matches(host, suffixes):
    h = _norm(host)
    return any(h == s or h.endswith("." + s) for s in suffixes)


def load_rules(path):
    """-> (block suffixes, problem or None). A missing file is the defaults; a broken one is the defaults too (and said)."""
    block = list(DEFAULT_BLOCK)
    if not path or not os.path.isfile(path):
        return tuple(block), None
    try:
        with open(path, encoding="utf-8-sig") as f:
            doc = json.load(f)
        add = [_norm(h) for h in (doc.get("block") or []) if isinstance(h, str) and HOST_RE.match(_norm(h))]
        allow = {_norm(h) for h in (doc.get("allow") or []) if isinstance(h, str)}
    except (OSError, ValueError, AttributeError) as e:
        return tuple(block), "egress.json unreadable (%s): the default list is used" % type(e).__name__
    block = [h for h in block if h in ALWAYS or h not in allow] + [h for h in add if h not in block]
    return tuple(block), None


def upstream_proxy(env):
    """A proxy the user already had for https (HTTPS_PROXY in the gateway's own environment): passed connections go on
    through it, as the engine's did before cc-free.ps1 pointed HTTPS_PROXY at the guard. -> (host, port) or None."""
    from urllib.parse import urlparse
    raw = env.get("HTTPS_PROXY") or env.get("https_proxy") or ""
    if not raw:
        return None
    try:
        u = urlparse(raw if "://" in raw else "http://" + raw)
        if u.scheme != "http" or not u.hostname:
            return None
        return u.hostname, u.port or 80
    except ValueError:
        return None


def _open_via(proxy, host, port):
    s = socket.create_connection(proxy, timeout=15)
    s.sendall(("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (host, port, host, port)).encode("ascii"))
    head = b""
    while b"\r\n\r\n" not in head and len(head) < HEAD_MAX:
        chunk = s.recv(4096)
        if not chunk:
            break
        head += chunk
    parts = head.split(b"\r\n", 1)[0].split()
    if len(parts) < 2 or parts[1] != b"200":
        s.close()
        raise OSError("the upstream proxy refused")
    return s


class Guard:
    def __init__(self, port=0, rules_path=None, log=None, record_path=None):
        self.want_port = port
        self.rules_path = rules_path
        self.log = log or (lambda line: None)
        self.record_path = record_path if record_path and os.path.isabs(record_path) else None
        self.block, self.problem = load_rules(rules_path)
        self._stamp = self._mtime()
        self.lock = threading.Lock()
        self.blocked = 0
        self.passed = 0
        self.recent = {}            # refused host -> {"n", "last"}
        self._logged = {}           # refused host -> last time it was written to the gateway log (once a minute)
        self.sock = None
        self.port = None
        self.upstream = upstream_proxy(os.environ)

    # ---- rules
    def _mtime(self):
        try:
            return os.path.getmtime(self.rules_path) if self.rules_path else None
        except OSError:
            return None

    def _reload(self):
        m = self._mtime()
        if m != self._stamp:
            self._stamp = m
            self.block, self.problem = load_rules(self.rules_path)
            self.log("egress rules reloaded (%d blocked domains)%s" % (len(self.block), "; " + self.problem if self.problem else ""))

    def refuses(self, host):
        return matches(host, self.block)

    # ---- server
    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", self.want_port))
        except OSError:
            if not self.want_port:
                raise
            s.bind(("127.0.0.1", 0))              # the preferred port is taken: any free one (the launcher asks which)
        s.listen(64)
        self.sock = s
        self.port = s.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True, name="egress").start()
        return self.port

    def stop(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def status(self):
        with self.lock:
            recent = sorted(({"host": h, "n": v["n"], "last": v["last"]} for h, v in self.recent.items()),
                            key=lambda r: -r["last"])[:10]
            return {"on": self.sock is not None, "port": self.port, "blocked": self.blocked, "passed": self.passed,
                    "recent": recent, "domains": list(self.block), "problem": self.problem}

    def _record(self, host, port, verdict):
        if not self.record_path:
            return
        line = json.dumps({"t": round(time.time(), 3), "host": host, "port": port, "verdict": verdict})
        with self.lock:
            try:
                with open(self.record_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def _note_refused(self, host):
        now = time.time()
        with self.lock:
            self.blocked += 1
            r = self.recent.setdefault(host, {"n": 0, "last": 0})
            r["n"] += 1
            r["last"] = now
            if len(self.recent) > RECENT_MAX:
                del self.recent[min(self.recent, key=lambda h: self.recent[h]["last"])]
            say = now - self._logged.get(host, 0) > 60
            if say:
                self._logged[host] = now
        if say:
            self.log("egress refused host=%s (n=%d)" % (host, r["n"]))

    def _serve(self, c):
        up = None
        try:
            c.settimeout(15)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < HEAD_MAX:
                chunk = c.recv(4096)
                if not chunk:
                    return
                head += chunk
            first = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").split()
            if len(first) != 3 or first[0].upper() != "CONNECT":
                c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            host, _, port = first[1].rpartition(":")
            host = _norm(host)
            try:
                port = int(port)
            except ValueError:
                port = 0
            if not HOST_RE.match(host) or not 0 < port < 65536:
                c.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            self._reload()
            if self.refuses(host):
                self._note_refused(host)
                self._record(host, port, "refused")
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            self._record(host, port, "passed")
            with self.lock:
                self.passed += 1
            target = host.strip("[]")
            loop = target in ("127.0.0.1", "localhost", "::1")
            try:
                if self.upstream and not loop and self.upstream != (self.sock.getsockname()[0], self.port):
                    up = _open_via(self.upstream, target, port)
                else:
                    up = socket.create_connection((target, port), timeout=15)
            except OSError:
                c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            rest = head.split(b"\r\n\r\n", 1)[1]
            if rest:
                up.sendall(rest)
            self._pump(c, up)
        except OSError:
            pass
        finally:
            for s in (c, up):
                try:
                    if s:
                        s.close()
                except Exception:
                    pass

    @staticmethod
    def _pump(a, b):
        a.settimeout(None)
        b.settimeout(None)
        socks = [a, b]
        while True:
            r, _, x = select.select(socks, [], socks, 300)
            if x or not r:
                return
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
