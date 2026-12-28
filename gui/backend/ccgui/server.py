"""HTTP + SSE server on 127.0.0.1 (standard library only).

Security model: loopback only; the Host header must be our own address (DNS rebinding); a launch token
is exchanged ONCE for an HttpOnly SameSite=Strict cookie; the API requires that cookie; every state-changing request must
carry a custom header (cross-site pages cannot send one without a CORS preflight, and we never answer preflights) and, if
an Origin is present, it must be ours; static files are served from one folder with strict path checks.
"""
import hmac
import json
import mimetypes
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from . import capabilities, compat
from .config import CYCLE_MODES, MODES
from .gateway_sup import GatewayClient, GatewayError
from .history import CLEANUP_DEFAULT, UUID_RE, History, HistoryError, read_engine_settings, to_markdown, write_cleanup_days
from .connectors import ConnectorError
from .engines import EngineError, Engines, Job
from .modelcfg import DEEPSEEK_PROFILE, GLM_PROFILE, QWEN_VL_PROFILE, ModelError
from .skills import SkillError
from .websearch import SearchError
from .profiles import EFFORTS
from .session import SessionError

MAX_BODY = 1024 * 1024
MAX_MESSAGE_BODY = 48 * 1024 * 1024   # a message may carry pictures (8 x 5 MB, base64)
HISTORY_LIMIT = 1000
COOKIE = "ccgui"
CSRF_HEADER = "X-CCGUI"
SID = r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
ROUTES = [
    ("GET", r"^/api/state$", "h_state"),
    ("GET", r"^/api/gateway$", "h_gateway"),
    ("GET", r"^/api/privacy$", "h_privacy"),                                                  # the egress guard
    ("POST", r"^/api/gateway/ensure$", "h_gateway_ensure"),
    ("POST", r"^/api/gateway/restart$", "h_gateway_restart"),
    ("GET", r"^/api/models$", "h_models"),
    ("POST", r"^/api/models/(provider|provider_remove|key|profile|profile_remove|options|catalog|test)$", "h_models_set"),
    ("GET", r"^/api/memory$", "h_memory"),                                                    # memory helper (memory.py)
    ("GET", r"^/api/memory/note$", "h_memory_note"),
    ("POST", r"^/api/memory/(settings|consolidate|undo|delete)$", "h_memory_set"),
    ("GET", r"^/api/autojudge$", "h_judge"),                                                   # auto-mode judge
    ("GET", r"^/api/experience$", "h_exp"),                                                    # experience
    ("POST", r"^/api/experience/(settings|rule|add|import)$", "h_exp_set"),
    ("GET", r"^/api/prompt$", "h_prompt"),                                                     # prompt help
    ("POST", r"^/api/prompt/(enhance|settings)$", "h_prompt_set"),
    ("POST", r"^/api/autojudge/settings$", "h_judge_set"),
    ("GET", r"^/api/library$", "h_library"),                                                   # skills, plugins
    ("POST", r"^/api/library/(inspect|install|skill|skill_remove|plugin|plugin_remove)$", "h_library_set"),
    ("GET", r"^/api/websearch$", "h_websearch"),                                               # web search
    ("POST", r"^/api/websearch/(settings|key|test)$", "h_websearch_set"),
    ("GET", r"^/api/connectors$", "h_connectors"),
    ("POST", r"^/api/connectors/(token|options|test)$", "h_connectors_set"),
    ("POST", r"^/api/sessions$", "h_create"),
    ("GET", r"^/api/sessions/" + SID + r"$", "h_get"),
    ("DELETE", r"^/api/sessions/" + SID + r"$", "h_close"),
    ("GET", r"^/api/sessions/" + SID + r"/events$", "h_events"),
    ("POST", r"^/api/sessions/" + SID + r"/(message|permission|interrupt|mode|profile|effort|connectors|queue|undo|restart|window)$", "h_action"),
    ("GET", r"^/api/sessions/" + SID + r"/view$", "h_view"),
    ("GET", r"^/api/sessions/" + SID + r"/(files|context|commands)$", "h_session_info"),
    ("POST", r"^/api/sidebar/" + SID + r"$", "h_sidebar"),                                    # rename / pin
    ("GET", r"^/api/(files|commands)$", "h_lists"),                                           # before a conversation runs
    ("POST", r"^/api/locate$", "h_locate"),
    ("GET", r"^/api/sessions/" + SID + r"/(preview|raw)$", "h_preview"),                      # file previews
    ("POST", r"^/api/sessions/" + SID + r"/open$", "h_open_file"),                                                   # dragged files -> @path
    ("POST", r"^/api/branch/" + SID + r"/(switch|edit|retry|rewind|rewind_preview|fork)$", "h_branch"),
    ("GET", r"^/api/permissions$", "h_permissions"),
    ("POST", r"^/api/permissions/remove$", "h_permissions_remove"),
    ("POST", r"^/api/permissions/default$", "h_permissions_default"),
    ("GET", r"^/api/history$", "h_history"),
    ("POST", r"^/api/history/clear$", "h_history_clear"),
    ("GET", r"^/api/history/" + SID + r"$", "h_history_get"),
    ("DELETE", r"^/api/history/" + SID + r"$", "h_history_delete"),
    ("GET", r"^/api/history/" + SID + r"/export$", "h_history_export"),
    ("GET", r"^/api/settings$", "h_settings"),
    ("POST", r"^/api/settings$", "h_settings_set"),
    ("POST", r"^/api/shutdown$", "h_shutdown"),
    ("POST", r"^/api/bye$", "h_bye"),                                                          # a page is going away
    ("GET", r"^/api/engine$", "h_engine"),                                                    # one-click engine upgrades
    ("GET", r"^/api/engine/(latest|report|brief)$", "h_engine_info"),
    ("POST", r"^/api/engine/(upgrade|check|recheck|switch|rollback|cancel|skip|unskip|prefs|look)$", "h_engine_set"),
]
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
PLACEHOLDER = ("<!doctype html><meta charset=utf-8><title>cc-free</title><body style='font:16px system-ui;margin:3rem'>"
               "<h1>cc-free 后端已运行</h1><p>前端还没有放进 <code>gui\\web</code>。接口见 <code>/api/state</code>。</p>")


def safe_static_path(web_dir, urlpath):
    """URL path -> absolute file inside web_dir, or None. Rejects traversal, backslashes, drive letters / NTFS streams."""
    p = urllib.parse.unquote(urlpath.split("?", 1)[0].split("#", 1)[0])
    if "\x00" in p or "\\" in p or not p.startswith("/"):
        return None
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." or ":" in x or x.endswith((".", " ")) for x in parts):
        return None
    base = os.path.realpath(web_dir)
    full = os.path.realpath(os.path.join(base, *parts)) if parts else os.path.join(base, "index.html")
    try:
        if os.path.commonpath([full, base]) != base:
            return None
    except ValueError:
        return None
    return full if os.path.isfile(full) else None


PAGE_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PAGE_HEADER = "X-CCGUI-Page"


class Pages:
    """Which cc-free pages are open (macOS: how the launcher sees that every window is closed - Chrome there keeps
    running without windows, so its profile lock says nothing). Every page sends its own random id with each request
    (X-CCGUI-Page; it polls /api/state every few seconds) and says goodbye when it goes (POST /api/bye). A page that
    neither asks nor says goodbye for `stale` seconds counts as gone (a browser that crashed; a hidden page is
    throttled to a request a minute at most)."""

    def __init__(self, stale=180.0, clock=time.time):
        self.stale, self.clock = stale, clock
        self.lock = threading.Lock()
        self.seen = {}                  # page id -> last request (epoch s)
        self.ever = False
        self.hits = 0                   # every request (pages, scripts, API): did a browser reach us at all?
        self.denied = 0                 # API requests turned away for want of the session cookie

    def hit(self, denied=False):
        with self.lock:
            self.hits += 1
            self.denied += 1 if denied else 0

    def touch(self, pid):
        if isinstance(pid, str) and PAGE_ID.match(pid):
            with self.lock:
                if len(self.seen) < 200 or pid in self.seen:
                    self.seen[pid] = self.clock()
                    self.ever = True

    def bye(self, pid):
        with self.lock:
            self.seen.pop(pid, None)

    def live(self):
        now = self.clock()
        with self.lock:
            for k in [k for k, t in self.seen.items() if now - t > self.stale]:
                del self.seen[k]
            return len(self.seen)

    def status(self):
        return {"live": self.live(), "ever": self.ever, "t": self.clock(), "hits": self.hits, "denied": self.denied}


class App:
    """Everything the handlers share."""

    def __init__(self, cfg, manager, gateway, token=None):
        self.cfg, self.manager, self.gateway = cfg, manager, gateway
        # the engine's transcripts (read-only, except delete / clear and branch checkpoints); the same object as the manager's
        self.history = getattr(manager, "history", None) or History(cfg.config_home())
        self.token = token or secrets.token_urlsafe(24)            # in the launch URL, exchanged once for the cookie
        self.cookie = secrets.token_urlsafe(32)                    # what the browser then sends; never in a URL
        self.port = None
        self.shutdown_hook = None                                  # set by __main__: POST /api/shutdown ("退出 cc-free")
        self.pages = Pages()                                       # open pages (the macOS launcher's window count)
        self.gwclient = GatewayClient(cfg)                         # the gateway's management interface
        self.engines = Engines(cfg.root)                           # engine versions side by side
        self.engine_job = Job(self.engines)
        if hasattr(manager, "engines"):
            manager.engines = self.engines                         # the trial, and conversations on another version

    def hosts(self):
        return {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}

    def origins(self):
        return {"http://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr, app):
        self.app = app
        super().__init__(addr, Handler)
        app.port = self.server_address[1]

    def server_bind(self):
        """HTTPServer also looks up the host name of 127.0.0.1 here. Nothing uses it, and on some Macs that takes
        half a minute."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        """A browser that closes a connection (tab closed, keep-alive socket reset) is normal: no traceback for that."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        traceback.print_exc(file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ccgui"
    sys_version = ""

    def log_message(self, fmt, *args):          # the request line may contain the launch token: never log it
        pass

    # ---- plumbing ----------------------------------------------------------------------------------------
    @property
    def app(self):
        return self.server.app

    def _send(self, status, body=b"", ctype="application/json; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj, headers=None):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), headers=headers)

    def _error(self, status, code, message):
        self._json(status, {"error": {"code": code, "message": message}})

    def _cookie_ok(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE and hmac.compare_digest(v.encode(), self.app.cookie.encode()):
                return True
        return False

    def _gate(self, method):
        """Host / Origin / CSRF checks common to every request. Returns True when the request may continue."""
        if (self.headers.get("Host") or "").lower() not in self.app.hosts():
            self._error(403, "bad_host", "Host 不对")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.app.origins():
            self._error(403, "bad_origin", "来源不对")
            return False
        if (self.headers.get("Sec-Fetch-Site") or "same-origin") == "cross-site":
            self._error(403, "cross_site", "不接受跨站请求")
            return False
        if method not in ("GET", "HEAD") and self.headers.get(CSRF_HEADER) != "1":
            self._error(403, "csrf", "缺少 %s 头" % CSRF_HEADER)
            return False
        return True

    def _body(self, limit=MAX_BODY):
        n = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding"):
            raise SessionError("no_chunked", "不支持分块请求体", 411)
        if n is None:
            return {}
        try:
            n = int(n)
        except ValueError:
            raise SessionError("bad_length", "Content-Length 不合法")
        if n < 0 or n > limit:
            self.close_connection = True
            raise SessionError("too_large", "请求体太大", 413)
        if n == 0:
            return {}
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise SessionError("bad_type", "请求体必须是 application/json", 415)
        raw = self.rfile.read(n)
        self._body_taken = True
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SessionError("bad_json", "请求体不是合法的 JSON")
        if not isinstance(data, dict):
            raise SessionError("bad_json", "请求体必须是 JSON 对象")
        return data

    def _drain_body(self):
        """Connections are keep-alive: a request body this request never read (a route that takes none, or an error answered
        before parsing) would otherwise be parsed as the start of the NEXT request on the same connection ("{}GET ..." -> 501)."""
        if getattr(self, "_body_taken", False):
            return
        self._body_taken = True                 # a second call would take the first bytes of the next request
        n = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return
        try:
            n = int(n) if n is not None else 0
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
        elif n:
            try:
                self.rfile.read(n)
            except OSError:
                self.close_connection = True

    # ---- dispatch ----------------------------------------------------------------------------------------
    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_OPTIONS(self):                       # no CORS: preflights are never answered
        self._body_taken = False
        self._error(405, "no_cors", "不支持")
        self._drain_body()

    do_PUT = do_PATCH = do_OPTIONS

    def _handle(self, method):
        self._body_taken = False
        try:
            if not self._gate(method):
                return
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                self.app.pages.hit()
                return self._static(method)
            if not self._cookie_ok():
                self.app.pages.hit(denied=True)
                return self._error(401, "unauthorized", "请从启动器打开本页（缺少有效的会话 cookie）")
            self.app.pages.hit()
            self.app.pages.touch(self.headers.get(PAGE_HEADER))
            for m, pat, name in ROUTES:
                mt = re.match(pat, path)
                if m == method.replace("HEAD", "GET") and mt:
                    return getattr(self, name)(*mt.groups())
            if any(re.match(pat, path) for _, pat, _ in ROUTES):
                return self._error(405, "method_not_allowed", "方法不对")
            self._error(404, "not_found", "没有这个接口")
        except (SessionError, HistoryError, ModelError, ConnectorError, EngineError, SkillError, SearchError) as e:
            self._error(e.status, e.code, e.message)
        except GatewayError as e:
            self._error(503, e.code, e.message)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            traceback.print_exc(file=sys.stderr)
            try:
                self._error(500, "internal", "内部错误（详情在后端控制台）")
            except OSError:
                pass
        finally:
            self._drain_body()

    # ---- static files + token exchange ---------------------------------------------------------------------
    def _static(self, method):
        if method not in ("GET", "HEAD"):
            return self._error(405, "method_not_allowed", "方法不对")
        parsed = urllib.parse.urlsplit(self.path)
        tok = urllib.parse.parse_qs(parsed.query, keep_blank_values=True).get("token", [None])[0]
        if tok is not None:
            if hmac.compare_digest(tok.encode(), self.app.token.encode()):
                return self._send(302, b"", headers={"Location": "/", "Set-Cookie": "%s=%s; HttpOnly; SameSite=Strict; Path=/" % (
                    COOKIE, self.app.cookie)})
            return self._error(403, "bad_token", "启动令牌不对")
        full = safe_static_path(self.app.cfg.web_dir, parsed.path) if os.path.isdir(self.app.cfg.web_dir) else None
        if full is None:
            if parsed.path in ("/", "/index.html") and not os.path.isfile(os.path.join(self.app.cfg.web_dir, "index.html")):
                return self._send(200, PLACEHOLDER.encode("utf-8"), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
            return self._error(404, "not_found", "没有这个文件")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype, {"Content-Security-Policy": CSP})

    # ---- API ---------------------------------------------------------------------------------------------
    def _profiles_public(self):
        """Profiles as the page sees them, plus 'ready' (its provider has a key; endpoint.env's always count) and the
        provider's display name."""
        m = self.app.manager
        m.reload_profiles()
        try:
            provs = m.models.load().get("providers") or {}
        except ModelError:
            provs = {}
        out = []
        for p in m.profiles.values():
            d = p.public()
            pv = provs.get(p.upstream) if isinstance(provs.get(p.upstream), dict) else {}
            d["provider_name"] = pv.get("name") or p.upstream
            d["ready"] = m.models.has_key(p.upstream) if pv.get("base_url") and not p.legacy else True
            out.append(d)
        return out

    def _model_opts(self):
        try:
            v = self.app.manager.models.view()
            return {"vision": v.get("vision"), "default_effort": v.get("default_effort"), "efforts": list(EFFORTS)}
        except ModelError:
            return {"vision": None, "default_effort": "medium", "efforts": list(EFFORTS)}

    def h_state(self):
        m = self.app.manager
        m.reload_profiles()
        out = {"version": __version__, "profiles": self._profiles_public(),
               "default_profile": m.default_profile, "profile_problems": m.problems,
               "gateway": self.app.gateway.status() if self.app.gateway else None, "sessions": m.list(),
               "modes": list(MODES), "cycle_modes": list(CYCLE_MODES), "default_mode": m.rules.default_mode(),
               "work_dir": self.app.cfg.work_dir, "can_quit": self.app.shutdown_hook is not None,
               "connectors": self._connectors_brief()}
        out.update(self._model_opts())
        self._json(200, out)

    def h_gateway(self):
        self._json(200, self.app.gateway.status() if self.app.gateway else {"up": None})

    def h_privacy(self):
        """The gateway's egress guard: on, port, how many engine connections it refused and to whom."""
        try:
            st = self.app.gwclient.call("/_cc/status", timeout=5)
        except GatewayError as e:
            return self._json(200, {"egress": None, "gateway": e.code})
        self._json(200, {"egress": (st or {}).get("egress"), "gateway": "ok"})

    def h_gateway_ensure(self):
        self._json(200, self.app.gateway.ensure() if self.app.gateway else {"up": None})

    def h_gateway_restart(self):
        g = self.app.gateway
        if g is None or not hasattr(g, "restart"):
            return self._json(200, {"up": None, "error": "这里不管理网关"})
        self._json(200, g.restart())

    # ---- models, providers, keys (write-only) ------------------------------------------------------------------
    def _models_view(self):
        m = self.app.manager
        gw, gw_state = None, "ok"
        try:
            gw = self.app.gwclient.call("/_cc/status", timeout=5)
        except GatewayError as e:
            gw_state = e.code
        v = m.models.view(gw)
        v["profiles"] = self._profiles_public()
        v["problems"] = list(m.problems) + [p for p in ((gw or {}).get("problems") or []) if p not in m.problems]
        v["gateway"] = gw_state
        v["default"] = m.default_profile
        return v

    def h_models(self):
        self._json(200, self._models_view())

    def h_models_set(self, what):
        m = self.app.manager
        b = self._body()
        mc = m.models
        extra = {}
        if what == "provider":
            pid = str(b.get("id") or b.get("preset") or "").lower()
            extra = mc.set_provider(pid, name=b.get("name"), base_url=b.get("base_url"), preset=b.get("preset"),
                                    protocol=b.get("protocol"))
            if b.get("preset") == "deepseek" and b.get("with_model") and "deepseek" not in (mc.load().get("profiles") or {}):
                mc.set_profile("deepseek", dict(DEEPSEEK_PROFILE, upstream=pid), create=True)
            if b.get("preset") == "anonrouter" and b.get("with_glm") and "glm" not in (mc.load().get("profiles") or {}):
                mc.set_profile("glm", dict(GLM_PROFILE, upstream=pid), create=True)
            if b.get("preset") == "anonrouter" and b.get("with_glm") and "qwen-vl" not in (mc.load().get("profiles") or {}):
                mc.set_profile("qwen-vl", dict(QWEN_VL_PROFILE, upstream=pid), create=True)
                if not mc.load().get("vision"):
                    mc.set_options(vision="qwen-vl")
        elif what == "provider_remove":
            mc.remove_provider(str(b.get("id") or "").lower())
        elif what == "key":
            pid = str(b.get("provider") or "").lower()
            mc.set_key(pid, b.get("key"))
            extra = {"has_key": mc.has_key(pid)}             # never the key itself
        elif what == "profile":
            fields = b.get("fields") if isinstance(b.get("fields"), dict) else {}
            mc.set_profile(str(b.get("id") or "").lower(), fields, create=bool(b.get("create")))
        elif what == "profile_remove":
            mc.remove_profile(str(b.get("id") or "").lower())
        elif what == "options":
            mc.set_options(default=b.get("default"), vision=b.get("vision") or None,
                           default_effort=b.get("default_effort"), clear_vision=b.get("vision") == "")
        elif what == "catalog":
            return self._json(200, self.app.gwclient.call("/_cc/models", {"provider": str(b.get("provider") or "").lower()}, timeout=40))
        else:
            return self._json(200, self.app.gwclient.call("/_cc/test", {"provider": str(b.get("provider") or "").lower()}, timeout=40))
        m.reload_profiles(force=True)
        out = self._models_view()
        out.update(extra, ok=True)
        self._json(200, out)

    # ---- connectors (tokens write-only: answers only ever say whether one is there) ------------------------------
    def _connectors_brief(self):
        try:
            return [{"id": c["id"], "name": c["name"], "ready": c.get("ready") if c.get("local") else c["has_token"],
                     "mode": c["mode"], "default_on": c["default_on"], "local": bool(c.get("local")),
                     **{k: c[k] for k in ("why", "stop") if c.get(k)}}
                    for c in self.app.manager.connectors.view()]
        except Exception:
            return []

    # ---- memory helper (memory.py) --------------------------------------------------------------------------
    def h_memory(self):
        mem = self.app.manager.memory
        self.app.manager.reload_profiles()
        profiles = [{"id": p.id, "name": p.name} for p in self.app.manager.profiles.values()]
        self._json(200, dict(mem.status(), folders=mem.folders(), profiles=profiles))

    def h_memory_note(self):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        n = self.app.manager.memory.note(q.get("dir", [""])[0], q.get("file", [""])[0])
        if n is None:
            return self._error(404, "not_found", "没有这条记忆")
        self._json(200, n)

    def h_memory_set(self, what):
        mem = self.app.manager.memory
        b = self._body()
        if what == "settings":
            return self._json(200, {"settings": mem.set_settings(b)})
        if what == "consolidate":
            return self._json(200, mem.consolidate_now(b.get("dir")))
        if what == "undo":
            return self._json(200, mem.undo(b.get("backup")))
        return self._json(200, mem.delete_note(b.get("dir"), str(b.get("file") or "")))

    # ---- auto-mode judge (autojudge.py) ----------------------------------------------------------------
    def h_judge(self):
        self.app.manager.reload_profiles()
        profiles = [{"id": p.id, "name": p.name} for p in self.app.manager.profiles.values()]
        self._json(200, dict(self.app.manager.judge.status(), profiles=profiles, active=bool(self.app.cfg.auto_judge)))

    def h_judge_set(self):
        self._json(200, {"settings": self.app.manager.judge.set_settings(self._body())})

    # ---- experience (experience.py) --------------------------------------------------------------------
    def h_exp(self):
        self._json(200, dict(self.app.manager.experience.view(), active=bool(self.app.cfg.experience)))

    def h_exp_set(self, what):
        exp = self.app.manager.experience
        b = self._body()
        if what == "settings":
            return self._json(200, {"settings": exp.set_settings(b)})
        if what == "rule":
            return self._json(200, exp.update_rule(str(b.get("id") or ""), b))
        if what == "add":
            r = exp.add_rule(b, source="user")
            return self._json(200, {"ok": bool(r), "error": None if r else "内容太短、像密钥，或已经太多条"})
        return self._json(200, exp.import_rules(b.get("rules")))

    # ---- prompt help (enhance.py) -----------------------------------------------------------------------
    def h_prompt(self):
        self.app.manager.reload_profiles()
        profiles = [{"id": p.id, "name": p.name} for p in self.app.manager.profiles.values()]
        self._json(200, dict(self.app.manager.enhancer.status(), profiles=profiles))

    def h_prompt_set(self, what):
        enh = self.app.manager.enhancer
        b = self._body()
        if what == "settings":
            return self._json(200, {"settings": enh.set_settings(b)})
        sid = str(b.get("sid") or "")
        s = None
        if sid:
            try:
                s = self.app.manager.get(sid)
            except Exception:                                    # noqa: BLE001 - a closed conversation: no context from it
                s = None
        cwd = s.cwd if s is not None else str(b.get("cwd") or "")
        if not cwd or not os.path.isdir(cwd):
            cwd = self.app.cfg.work_dir
        incog = bool(s.incognito) if s is not None else bool(b.get("incognito"))
        self._json(200, enh.enhance(b.get("text"), cwd=cwd, sid=sid or None, session=s, incognito=incog))

    # ---- skills and plugins, web search ----------------------------------------------------------------
    def h_library(self):
        self._json(200, self.app.manager.library.view())

    def h_library_set(self, what):
        lib = self.app.manager.library
        b = self._body()
        if what == "inspect":
            src = {"url": b["url"]} if b.get("url") else {"path": b.get("path")} if b.get("path") else {}
            return self._json(200, lib.inspect(src))
        if what == "install":
            out = lib.install(b.get("stage"), pick=b.get("pick"), hooks=bool(b.get("hooks")), mcp=bool(b.get("mcp")),
                              replace=bool(b.get("replace")))
            return self._json(200, dict(out, library=lib.view()))
        name = str(b.get("name") or "")
        if what == "skill":
            lib.set_skill(name, bool(b.get("enabled")))
        elif what == "skill_remove":
            lib.remove_skill(name)
        elif what == "plugin":
            lib.set_plugin(name, enabled=b.get("enabled") if isinstance(b.get("enabled"), bool) else None,
                           hooks=b.get("hooks") if isinstance(b.get("hooks"), bool) else None,
                           mcp=b.get("mcp") if isinstance(b.get("mcp"), bool) else None)
        else:
            lib.remove_plugin(name)
        self._json(200, lib.view())

    def h_websearch(self):
        self._json(200, self.app.manager.websearch.status())

    def h_websearch_set(self, what):
        ws = self.app.manager.websearch
        b = self._body()
        if what == "settings":
            return self._json(200, ws.set_settings(b))
        if what == "key":
            return self._json(200, ws.set_key(str(b.get("provider") or ""), b.get("key")))
        self._json(200, ws.test())

    def h_connectors(self):
        self._json(200, {"connectors": self.app.manager.connectors.view()})

    def h_connectors_set(self, what):
        m = self.app.manager
        b = self._body()
        cid = str(b.get("id") or "")
        reg = m.connectors
        if what == "test":
            reg.token_path(cid)                                   # 404 for an unknown connector
            return self._json(200, reg.test(cid))
        if what == "token":
            reg.set_token(cid, b.get("token"))
        else:
            reg.set_options(cid, mode=b.get("mode"), toolsets=b.get("toolsets"), default_on=b.get("default_on"))
        sessions = m.connectors_changed()
        self._json(200, {"ok": True, "connectors": reg.view(), "sessions": sessions})

    def h_create(self):
        b = self._body()
        resume, cwd, meta = b.get("resume"), b.get("cwd"), None
        if resume is not None and UUID_RE.match(str(resume).lower()):      # continue a recorded conversation: same id, same folder
            resume = str(resume).lower()
            meta = self.app.history.meta(resume)
            if meta is None:
                raise SessionError("no_such_history", "找不到这个对话的记录（可能已被删除）", 404)
            cwd = cwd or meta["cwd"] or None
        s = self.app.manager.create(profile_id=b.get("profile"), cwd=cwd, mode=b.get("mode"),
                                    incognito=bool(b.get("incognito")), resume=resume, request_id=b.get("request_id"),
                                    effort=b.get("effort"),
                                    connectors=b.get("connectors") if isinstance(b.get("connectors"), list) else None,
                                    window=b.get("window") if isinstance(b.get("window"), int) else None,
                                    engine=b.get("engine") if isinstance(b.get("engine"), str) else None)
        if meta:
            s.title = meta["title"]
        self._json(201, s.snapshot())

    def h_get(self, sid):
        self._json(200, self.app.manager.get(sid).snapshot())

    def h_close(self, sid):
        self.app.manager.close(sid)
        self._json(200, {"ok": True})

    def h_action(self, sid, action):
        """Every action is safe to retry: a repeated message (same client_id), answer, withdrawal, undo or reconnect
        returns the first result and changes nothing more."""
        s = self.app.manager.get(sid)
        b = self._body(MAX_MESSAGE_BODY if action == "message" else MAX_BODY)
        res = None
        if action == "message":
            res = s.send_message(b.get("text"), client_id=b.get("client_id"), images=b.get("images"))
        elif action == "permission":
            res = s.answer_permission(b.get("rid"), b.get("decision"), message=b.get("message"),
                                      allow_edits=bool(b.get("allow_edits")), answers=b.get("answers"),
                                      stop=bool(b.get("stop")), option=b.get("option"), plan_mode=b.get("plan_mode"))
        elif action == "interrupt":
            res = s.interrupt()
        elif action == "mode":
            s.set_mode(b.get("mode"), confirm=bool(b.get("confirm")))
        elif action == "profile":
            s.switch_profile(self.app.manager.profile(b.get("profile")))
        elif action == "effort":
            s.set_effort(b.get("effort"))
        elif action == "window":                                     # the context panel's auto-compact threshold
            res = s.set_window(b.get("window"))
        elif action == "connectors":
            res = s.set_connectors(b.get("connectors"))
        elif action == "queue":
            res = s.queue_action(b.get("action"), b.get("uuid"))
        elif action == "undo":
            res = s.undo(b.get("tool_id"))
        elif action == "restart":
            res = s.restart()
        out = dict(res or {})
        out.update(ok=True, seq=s.seq, state=s.state, mode=s.mode, effort=s.effort)
        out.setdefault("connectors", list(s.connectors))
        self._json(202 if action == "message" else 200, out)

    def h_view(self, sid):
        """The transcript part a live session shows before its own events (after a rebase, a resume, for a fork)."""
        self._json(200, self.app.manager.get(sid).base_view())

    def h_session_info(self, sid, what):
        """The "@" file list (?q=), the context usage, the engine's slash commands."""
        m = self.app.manager
        if what == "files":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            self._json(200, m.files(sid, (qs.get("q") or [""])[0][:200]))
        elif what == "context":
            self._json(200, m.get(sid).context_usage())
        else:
            self._json(200, {"commands": list(m.get(sid).commands or [])})

    def h_lists(self, what):
        """GET /api/files?q=&sid= (the "@" list of a new / recorded conversation), GET /api/commands."""
        m = self.app.manager
        if what == "commands":
            return self._json(200, {"commands": m.commands_known()})
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        sid = (qs.get("sid") or [""])[0]
        if sid and not re.match(r"^[0-9a-fA-F-]{36}$", sid):
            raise SessionError("bad_id", "sid 不对")
        self._json(200, m.files(sid, (qs.get("q") or [""])[0][:200]))

    def h_preview(self, sid, what):
        """GET .../preview?path= -> what the page shows; .../raw?path= -> the PDF / picture / web page itself. A web page (and
        an SVG) is served sandboxed: its scripts run with no origin, so they can not reach cc-free's API or cookie."""
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        path = (qs.get("path") or [""])[0]
        m = self.app.manager
        if what == "preview":
            return self._json(200, m.preview(sid, path))
        data, ctype = m.preview_raw(sid, path)
        hdr = {"Content-Disposition": "inline"}
        if ctype.startswith("text/html") or ctype == "image/svg+xml":
            hdr["Content-Security-Policy"] = "sandbox allow-scripts allow-popups allow-modals; frame-ancestors 'self'"
        else:
            hdr["Content-Security-Policy"] = "frame-ancestors 'self'"
        self._send(200, data, ctype, hdr)

    def h_open_file(self, sid):
        b = self._body()
        self._json(200, self.app.manager.open_file(sid, b.get("path"), reveal=bool(b.get("reveal"))))

    def h_locate(self):
        b = self._body()
        sid = b.get("sid") or ""
        if sid and not (isinstance(sid, str) and re.match(r"^[0-9a-fA-F-]{36}$", sid)):
            raise SessionError("bad_id", "sid 不对")
        self._json(200, self.app.manager.locate(sid, b.get("files")))

    def h_sidebar(self, sid):
        b = self._body()
        self._json(200, dict(self.app.manager.name_conversation(sid, title=b.get("title"), pinned=b.get("pinned")), ok=True))

    def h_branch(self, sid, op):
        """Edit / retry / switch version / 回到这里 (+ its preview) / fork, on an open or a recorded conversation."""
        b = self._body()
        out = self.app.manager.branch(sid, op, b)
        out["ok"] = True
        self._json(201 if op == "fork" else 200, out)

    # ---- permission rules (设置 → 权限) --------------------------------------------------------------------------
    def h_permissions(self):
        self._json(200, self.app.manager.rules_view())

    def h_permissions_remove(self):
        b = self._body()
        self._json(200, self.app.manager.remove_rule(b.get("cwd"), b.get("rule")))

    def h_permissions_default(self):
        b = self._body()
        self._json(200, self.app.manager.set_default_mode(b.get("mode")))

    # ---- history (the engine's transcripts) and settings --------------------------------------------------------
    def _decorate(self, items):
        """Add what only the live side knows: is it open, and which of our model profiles wrote the last answer (the engine records
        the profile id - or, in older runs, the real model name - as the model)."""
        m = self.app.manager
        m.reload_profiles()
        open_ids = m.open_ids()
        by_model = {}
        for p in m.profiles.values():
            by_model.setdefault(p.model, p)
        forks = m.forks.all() if getattr(m, "forks", None) is not None else {}
        try:
            pins = m.sidebar.all()[1] if getattr(m, "sidebar", None) is not None else {}
        except OSError:
            pins = {}
        vision = self._model_opts().get("vision")
        for it in items:
            # an answer the vision model gave for an image does not make the conversation a vision-model one
            others = [x for x in (it.get("models") or []) if x != vision]
            if vision and it.get("model") == vision and others:
                it["model"] = others[-1]
            it["open"] = it["id"] in open_ids
            it["pinned"] = pins.get(it["id"])                         # epoch ms when pinned, else None
            f = forks.get(it["id"])
            it["fork"] = {"from": f.get("from"), "title": f.get("title") or ""} if f else None   # 分叉自「…」
            p = m.profiles.get(it["model"]) or by_model.get(it["model"]) if it.get("model") else None
            it["profile"] = {"id": p.id, "name": p.name, "uncensored": p.uncensored} if p else None
        return items

    def h_history(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        q = (qs.get("q") or [""])[0][:200]
        items = self._decorate(self.app.history.list(q))
        if not q:                                       # pinned ones are never cut off by the limit (newest pin first)
            items = sorted((x for x in items if x.get("pinned")), key=lambda x: -x["pinned"]) + [x for x in items if not x.get("pinned")]
        self._json(200, {"items": items[:HISTORY_LIMIT], "total": len(items), "q": q, "home": self.app.history.home})

    def h_history_get(self, sid):
        v = self.app.history.view(sid)
        if v is None:
            raise SessionError("no_such_history", "没有这条历史记录", 404)
        self._decorate([v["meta"]])
        self._json(200, v)

    def _model_label(self, key):
        """'<profile name>（<model id>）' for the profile the engine recorded as the model (our profile id; older runs: the model name)."""
        m = self.app.manager
        p = m.profiles.get(key) or next((x for x in m.profiles.values() if x.model == key), None)
        if p is None:
            return key
        return "%s（%s）" % (p.name, p.model) if p.model and p.model != p.name else p.name

    def h_history_export(self, sid):
        hist, m = self.app.history, self.app.manager
        m.reload_profiles()
        got = hist.export(sid, label=self._model_label)
        if got is None:                                   # an open conversation without a transcript (incognito): export what we hold
            with m.lock:
                s = m.sessions.get(sid)
            if s is None:
                raise SessionError("no_such_history", "没有这条历史记录", 404)
            snap = s.snapshot()
            with s.lock:
                events = list(s.log)
            meta = {"id": sid, "title": snap["title"], "cwd": snap["cwd"], "model": self._model_label(s.profile.id),
                    "created": snap["created"], "updated": snap["last_activity"]}
            got = meta, to_markdown(meta, events)
        meta, md = got
        base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", meta.get("title") or "对话").strip(" ._")[:40] or "对话"
        name = "%s-%s.md" % (base, time.strftime("%Y%m%d-%H%M", time.localtime((meta.get("updated") or time.time() * 1000) / 1000.0)))
        disp = "attachment; filename=\"cc-free-%s.md\"; filename*=UTF-8''%s" % (sid[:8], urllib.parse.quote(name))
        self._send(200, md.encode("utf-8"), "text/markdown; charset=utf-8", {"Content-Disposition": disp})

    def h_history_delete(self, sid):
        if sid in self.app.manager.open_ids():
            raise SessionError("open", "这个对话正开着，先把它关掉再删除", 409)
        try:
            out = self.app.history.delete(sid)
        except KeyError:
            raise SessionError("no_such_history", "没有这条历史记录", 404)
        except OSError as e:
            raise SessionError("locked", "删不掉：文件被占用或没有权限（%s）" % type(e).__name__, 409)
        try:
            self.app.manager.forks.remove([sid])
            self.app.manager.vault.remove([sid])
            self.app.manager.sidebar.remove([sid])
        except (AttributeError, OSError):
            pass
        self._json(200, dict(out, ok=True))

    def h_history_clear(self):
        b = self._body()
        scope, days = b.get("scope"), None
        if scope == "older":
            days = b.get("days")
            if isinstance(days, bool) or not isinstance(days, int) or days < 1:
                raise SessionError("bad_days", "天数要是不小于 1 的整数")
        elif scope != "all":
            raise SessionError("bad_scope", "scope 必须是 all 或 older")
        dry = bool(b.get("dry_run"))
        if not dry and b.get("confirm") is not True:
            raise SessionError("confirm_required", "清除前需要确认（confirm: true）")
        try:
            res = self.app.history.clear(older_than_days=days, keep=self.app.manager.open_ids(), dry_run=dry)
        except OSError as e:
            raise SessionError("locked", "清除中途出错：%s" % type(e).__name__, 409)
        if not dry:
            try:
                m = self.app.manager
                keep = {r["id"] for r in self.app.history.list()} | m.open_ids()
                m.forks.prune(keep)
                m.vault.prune(keep)
                m.sidebar.prune(keep)
            except (AttributeError, OSError):
                pass
        self._json(200, res)

    def _settings_view(self):
        hist = self.app.history
        doc, problem = read_engine_settings(hist.home)
        days = doc.get("cleanupPeriodDays")
        explicit = isinstance(days, int) and not isinstance(days, bool) and days >= 1
        days = days if explicit else CLEANUP_DEFAULT
        due = hist.clear(older_than_days=days, dry_run=True)
        return {"home": hist.home, "projects": hist.projects, "cleanup_days": days, "cleanup_explicit": explicit,
                "problem": problem, "history": hist.stats(), "expiring": {"count": due["count"], "bytes": due["bytes"]},
                "version": __version__, "root": self.app.cfg.root, "profiles_file": self.app.cfg.profiles_file}

    def h_settings(self):
        self._json(200, self._settings_view())

    def h_settings_set(self):
        b = self._body()
        if "cleanup_days" not in b:
            raise SessionError("nothing", "没有可修改的项")
        write_cleanup_days(self.app.history.home, b.get("cleanup_days"))
        self._json(200, self._settings_view())

    # ---- engine versions: check for a new one, install it next to the one in use, check it for free, switch, go back ----
    def _engine_view(self):
        v = self.app.engines.view()
        v["job"] = self.app.engine_job.view()
        v["paused"] = capabilities.paused(self.app.engines)
        v["unknown"] = compat.seen()
        return v

    def h_engine(self):
        self._json(200, self._engine_view())

    def h_engine_info(self, what):
        e = self.app.engines
        if what == "latest":
            return self._json(200, e.latest())
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        v = (q.get("version") or [""])[0]
        r = e.report(v)
        if not r:
            raise EngineError("no_report", "这个版本还没有检查报告", 404)
        if what == "brief":                     # the fix brief, for whoever adapts cc-free to this version
            path = os.path.join(e.checks, v, "fix-brief.md")
            try:
                with open(path, encoding="utf-8") as f:
                    return self._json(200, {"path": path, "text": f.read()})
            except OSError:
                raise EngineError("no_brief", "这个版本的检查通过了，没有修复说明", 404)
        self._json(200, r)

    def h_engine_set(self, what):
        e, job = self.app.engines, self.app.engine_job
        b = self._body()
        v = b.get("version")
        if what == "cancel":
            job.cancel()
        elif what in ("upgrade", "check", "recheck"):
            job.start(what, v, auto=what == "upgrade" and bool(b.get("auto")))
        elif what in ("skip", "unskip"):
            e.skip(v, on=what == "skip")
        elif what == "prefs":
            if "auto_check" in b:
                e.set_auto_check(bool(b.get("auto_check")))
        elif what == "look":                    # 检查更新 now (the daily look, ahead of time)
            info = e.latest()
            e._set_prefs(last_check=time.time(), latest=info.get("latest"))
        else:
            if job.busy():
                raise EngineError("busy", "升级任务还在进行，等它结束（或先停止）再切换", 409)
            if what == "rollback":
                e.rollback()
            else:
                self._switch(e, v, b)
        self._json(200, self._engine_view())

    @staticmethod
    def _switch(e, v, b):
        return e.switch(v, degrade=bool(b.get("degrade")), force=bool(b.get("force")))

    def h_bye(self):
        """A page is going away (pagehide): it no longer counts as an open window."""
        self._drain_body()
        self.app.pages.bye(self.headers.get(PAGE_HEADER))
        self._json(200, {"ok": True})

    def h_shutdown(self):
        """"退出 cc-free": answer first, then stop the server; __main__ then closes every engine (and our gateway)."""
        hook = self.app.shutdown_hook
        if hook is None:
            raise SessionError("no_shutdown", "这个后端不能从页面里退出（请在启动它的地方关掉）", 501)
        self._json(202, {"ok": True})
        timer = threading.Timer(0.3, hook)
        timer.daemon = True
        timer.start()

    def h_events(self, sid):
        s = self.app.manager.get(sid)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        raw = self.headers.get("Last-Event-ID") or (qs.get("after") or ["0"])[0]
        try:
            after = max(0, int(raw))
        except ValueError:
            after = 0
        q, backlog = s.subscribe(after)
        self.close_connection = True
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("X-Accel-Buffering", "no"), ("Connection", "close"), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            for ev in backlog:
                self._sse(ev)
            self.wfile.flush()
            last_beat = time.time()
            while True:
                try:
                    ev = q.get(timeout=1.0)
                except Exception:                                 # queue.Empty
                    if q.lagged or (s.state == "closed" and q.empty()):
                        break
                    if time.time() - last_beat > 15:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_beat = time.time()
                    continue
                self._sse(ev)
                self.wfile.flush()
                last_beat = time.time()
                if ev.get("type") == "state" and ev.get("state") == "closed" and q.empty():
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            s.unsubscribe(q)

    def _sse(self, ev):
        head = ("id: %d\n" % ev["seq"]) if ev.get("seq") else ""
        self.wfile.write((head + "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode("utf-8"))


def make_server(app, port=0):
    return Server(("127.0.0.1", port), app)
