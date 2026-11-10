"""Gateway supervision: start the local gateway when its port does not answer, stop it on exit if WE started it.
G7: GatewayClient talks to the gateway's management interface (/_cc/*: status, model catalog, connection test).

Any HTTP answer (even 401 for a missing token) counts as 'up'; only a refused connection means 'down'. The gateway
reads its own keys (endpoint.env, the keys folder) - this module never does; the management token it reads is a random
local token the gateway writes at start, not a key."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from .engine import CREATE_NO_WINDOW, kill_tree

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # never through a system proxy


def probe(port, timeout=1.5):
    """True if something answers HTTP on 127.0.0.1:port."""
    try:
        _OPENER.open("http://127.0.0.1:%d/" % port, timeout=timeout).close()
        return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


class GatewaySupervisor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.started_by_us = False
        self._lock = threading.Lock()
        self.last_error = None

    @property
    def port(self):
        return self.cfg.gateway_port

    def status(self):
        up = probe(self.port)
        return {"up": up, "port": self.port, "started_by_us": self.started_by_us and self._ours_alive(), "error": self.last_error}

    def _ours_alive(self):
        return bool(self.proc) and self.proc.poll() is None

    def _egress_problem(self):
        """None when the running gateway has its egress guard (DESIGN 9r), else a sentence: an older gateway has none,
        and cc-free.ps1 then refuses to start an engine."""
        st = GatewayClient(self.cfg).status()
        if st is not None and not (st.get("egress") or {}).get("on"):
            return "运行中的网关是旧版本，没有出网守门，引擎不会启动：请重启网关（设置 → 本地网关 → 重启网关）"
        return None

    def ensure(self, wait=15.0):
        """Make sure the gateway answers. Returns the status dict; never raises."""
        with self._lock:
            if probe(self.port):
                self.last_error = self._egress_problem()
                return self.status()
            if not os.path.isfile(self.cfg.gateway_script):
                self.last_error = "找不到网关脚本"
                return self.status()
            args = list(self.cfg.gateway_args)
            if "--keys-dir" not in args:
                args += ["--keys-dir", self.cfg.keys_dir()]
            if "--admin-file" not in args:
                args += ["--admin-file", self.cfg.gateway_admin_file()]
            try:
                self.proc = subprocess.Popen([self.cfg.python, "-I", "-X", "utf8", self.cfg.gateway_script, "--port", str(self.port)]
                                             + args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
                self.started_by_us = True
            except OSError as e:
                self.last_error = "网关启动失败：%s" % type(e).__name__
                return self.status()
            end = time.time() + wait
            while time.time() < end:
                if probe(self.port):
                    self.last_error = None
                    return self.status()
                if self.proc.poll() is not None:
                    self.last_error = "网关启动后立刻退出了（常见原因：endpoint.env 配置有误），退出码 %s" % self.proc.returncode
                    return self.status()
                time.sleep(0.2)
            self.last_error = "网关 %.0f 秒内没有响应" % wait
            return self.status()

    def restart(self):
        """Start the gateway again (a new gateway.py takes effect) - only one this supervisor started. -> status."""
        with self._lock:
            mine = self.started_by_us and self._ours_alive()
        if not mine:
            return dict(self.status(), error="这个网关不是 cc-free 启动的，请你自己重启它")
        self.stop()
        end = time.time() + 5
        while probe(self.port, timeout=0.5) and time.time() < end:
            time.sleep(0.2)
        return self.ensure()

    def stop(self):
        """Stop the gateway only if this supervisor started it."""
        with self._lock:
            if self.started_by_us and self.proc and self.proc.poll() is None:
                kill_tree(self.proc.pid)
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            self.started_by_us = False
            self.proc = None


class GatewayError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class GatewayClient:
    """The backend's side of the gateway's management interface. The gateway writes {port, token} to the admin file when
    it starts; an old gateway (before G7) has no such interface."""

    def __init__(self, cfg):
        self.cfg = cfg

    def _admin(self):
        try:
            with open(self.cfg.gateway_admin_file(), encoding="utf-8") as f:
                doc = json.load(f)
            port, token = int(doc["port"]), str(doc["token"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return port, token

    def call(self, path, body=None, timeout=25):
        """-> the JSON answer. Raises GatewayError with a sentence for the page."""
        adm = self._admin()
        if adm is None:
            if probe(self.cfg.gateway_port):
                raise GatewayError("gateway_old", "运行中的网关是旧版本：重启网关后才能用（设置 → 本地网关 → 重启网关）")
            raise GatewayError("gateway_down", "网关没在运行")
        port, token = adm
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method="GET" if body is None else "POST",
                                     headers={"x-cc-admin": token, "content-type": "application/json"})
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise GatewayError("gateway_old", "运行中的网关不认这个管理令牌（可能是旧版本或别的网关）：重启网关后再试")
            raise GatewayError("gateway_error", "网关回答 %d" % e.code)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise GatewayError("gateway_down", "网关没在运行（%s）" % type(e).__name__)

    def status(self):
        try:
            return self.call("/_cc/status", timeout=5)
        except GatewayError:
            return None
