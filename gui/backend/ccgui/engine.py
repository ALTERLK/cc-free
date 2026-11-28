"""One engine process speaking stream-json: one JSON object per line on stdin and stdout (PROTOCOL.md sections 2-4)."""
import collections
import json
import subprocess
import threading
import uuid

CREATE_NO_WINDOW = 0x08000000


def kill_tree(pid):
    """Kill a process and everything it started (the engine runs behind cmd.exe -> powershell -> claude.cmd -> claude.exe)."""
    try:
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


class EngineGone(Exception):
    """The process is not running (or died while we waited for it)."""


def _close_pipe(f):
    try:
        if f:
            f.close()
    except (OSError, ValueError):
        pass


class _Waiter:
    """Handle for one control request that has already been written to the engine's stdin."""

    def __init__(self, eng, rid, subtype):
        self.eng, self.rid, self.subtype = eng, rid, subtype
        self.event = threading.Event()
        self.response = None

    def wait(self, timeout=20.0):
        """The inner response object ({'subtype': 'success'|'error', ...}). Raises TimeoutError / EngineGone."""
        try:
            if not self.event.wait(timeout):
                raise TimeoutError("no answer to %s" % self.subtype)
            if self.response is None:
                raise EngineGone("engine exited before answering %s" % self.subtype)
            return self.response
        finally:
            with self.eng._plock:
                self.eng._pending.pop(self.rid, None)


class EngineProcess:
    """Spawns the engine and splits its output into: answers to OUR control requests (consumed here), and everything
    else (handed to on_event). The engine also echoes every control_response we send it (e.g. our permission answers);
    those carry the engine's own request ids and are dropped here."""

    def __init__(self, argv, env, cwd, on_event, on_exit=None, name="engine"):
        self.argv, self.env, self.cwd, self.name = list(argv), env, cwd, name
        self.on_event, self.on_exit = on_event, on_exit
        self.p = None
        self.stderr_tail = collections.deque(maxlen=60)
        self.bad_lines = 0
        self.callback_errors = 0
        self._wlock = threading.Lock()
        self._pending = {}
        self._plock = threading.Lock()
        self._n = 0
        self._exited = threading.Event()
        self._closing = False

    # ---- lifecycle ---------------------------------------------------------------------------------------
    def start(self):
        self.p = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=self.env, cwd=self.cwd, creationflags=CREATE_NO_WINDOW)
        threading.Thread(target=self._read_out, name=self.name + "-out", daemon=True).start()
        threading.Thread(target=self._read_err, name=self.name + "-err", daemon=True).start()
        return self

    @property
    def pid(self):
        return self.p.pid if self.p else None

    def alive(self):
        return bool(self.p) and self.p.poll() is None and not self._exited.is_set()

    @property
    def returncode(self):
        return self.p.poll() if self.p else None

    def wait_exit(self, timeout=None):
        return self._exited.wait(timeout)

    def close(self, grace=3.0):
        """Ask politely (close stdin), then kill the whole tree. Safe to call twice."""
        self._closing = True
        try:
            if self.p and self.p.stdin:
                self.p.stdin.close()
        except (OSError, ValueError):
            pass
        if not self._exited.wait(grace):
            if self.p:
                kill_tree(self.p.pid)
            self._exited.wait(5)
        self._fail_pending()

    # ---- io ----------------------------------------------------------------------------------------------
    def send(self, obj):
        if not self.alive():
            raise EngineGone("engine is not running")
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._wlock:
                self.p.stdin.write(data)
                self.p.stdin.flush()
        except (OSError, ValueError) as e:
            raise EngineGone("write failed: %s" % type(e).__name__)

    def control_start(self, subtype, **fields):
        """Write a control_request NOW (so it is ordered before anything sent later) and return a handle to wait on."""
        with self._plock:
            self._n += 1
            rid = "gui_%d_%s" % (self._n, uuid.uuid4().hex[:6])
            w = _Waiter(self, rid, subtype)
            self._pending[rid] = w
        try:
            self.send({"type": "control_request", "request_id": rid, "request": dict(fields, subtype=subtype)})
        except Exception:
            with self._plock:
                self._pending.pop(rid, None)
            raise
        return w

    def control(self, subtype, timeout=20.0, **fields):
        """Send a control_request and wait for its control_response. Returns the inner response object
        ({'subtype': 'success'|'error', ...}). Raises EngineGone if the engine dies, TimeoutError on no answer."""
        return self.control_start(subtype, **fields).wait(timeout)

    def _fail_pending(self):
        with self._plock:
            waiters = list(self._pending.values())
        for w in waiters:
            w.event.set()                       # response stays None -> EngineGone in control()

    def _read_out(self):
        try:
            for raw in self.p.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                    if not isinstance(ev, dict):
                        raise ValueError("not an object")
                except ValueError:
                    self.bad_lines += 1
                    ev = {"type": "_text", "text": line[:2000]}        # launcher messages (Write-Host) arrive as plain text
                if ev.get("type") == "control_response":
                    resp = ev.get("response") or {}
                    with self._plock:
                        w = self._pending.get(resp.get("request_id"))
                    if w is not None:
                        w.response = resp
                        w.event.set()
                    continue                                          # ours consumed; the engine's echoes dropped
                try:
                    self.on_event(ev)
                except Exception:                                      # one bad event must not kill the reader
                    self.callback_errors += 1
        finally:
            code = None
            try:
                code = self.p.wait(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                pass
            self._exited.set()
            self._fail_pending()
            _close_pipe(self.p.stdout)
            with self._wlock:
                _close_pipe(self.p.stdin)
            if self.on_exit:
                try:
                    self.on_exit(code)
                except Exception:
                    self.callback_errors += 1

    def _read_err(self):
        try:
            for raw in self.p.stderr:
                self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip("\r\n")[:500])
        except (OSError, ValueError):
            pass
        finally:
            _close_pipe(self.p.stderr)
