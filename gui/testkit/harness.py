#!/usr/bin/env python3
"""harness.py - drive the REAL Claude Code engine and the REAL gateway against the OFFLINE fake upstream.

No API key, no internet, no cost: engine -> gateway (127.0.0.1) -> FakeUpstream (127.0.0.1). Used by the G0 protocol
probes and by the backend's end-to-end tests. Everything it writes lives under E:\\cc-free\\gui\\testkit\\run\\ and the
engine runs with its own config dir there, so the real history in %USERPROFILE%\\.cc-free is never touched.

    python -I -X utf8 harness.py        # smoke test: one turn through the whole chain
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fake_upstream import FakeUpstream  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HERE))     # the cc-free root (E:\cc-free on Windows)
BAT = os.path.join(ROOT, "cc-free.bat")
GATEWAY = os.path.join(ROOT, "gateway", "gateway.py")
RUN = os.path.join(HERE, "run")
LOCAL_TOKEN = "mock-local-token"          # fake, local only
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "backend"))
from ccgui.procs import CREATE_NO_WINDOW, WINDOWS, kill_tree, spawn_kw  # noqa: E402,F401  (re-exported for the probes)
LAUNCHER = ["cmd.exe", "/c", BAT] if WINDOWS else [sys.executable, "-I", "-X", "utf8", os.path.join(ROOT, "cc-free.py")]

BASE_ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--include-partial-messages", "--replay-user-messages", "--permission-mode", "manual",
             "--permission-prompts", "host", "--permission-prompt-tool", "stdio"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def user_msg(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


class Engine:
    """One Claude Code process speaking stream-json on stdin/stdout. Events are kept in arrival order."""

    def __init__(self, stack, args=(), cwd=None, home=None, extra_env=None, name="eng"):
        env = dict(os.environ)
        env.update(CC_FREE_ENV=stack.env_file, CC_FREE_HOME=home or stack.home, CC_FREE_CWD=cwd or stack.work)
        # the work folders live under testkit/run inside the cc-free repo: git must never find that repo above them
        # (a scripted `git push` in the preview once pushed it, 2026-11-29)
        env["GIT_CEILING_DIRECTORIES"] = RUN
        env.update(extra_env or {})
        self.name = name
        self.t0 = time.time()
        self.events, self.raw, self.stderr = [], [], []
        self.cv = threading.Condition()
        self.closed = False
        self._rid = 0
        self.p = subprocess.Popen(LAUNCHER + BASE_ARGS + list(args), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=ROOT, **spawn_kw())
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    # ---- io ---------------------------------------------------------------------------------------------
    def _pump_out(self):
        for raw in self.p.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                ev = {"_nonjson": line}
            ev["_t"] = round(time.time() - self.t0, 3)
            with self.cv:
                self.raw.append((ev["_t"], "out", line))
                self.events.append(ev)
                self.cv.notify_all()
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def _pump_err(self):
        for raw in self.p.stderr:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            with self.cv:
                self.stderr.append(line)
                self.raw.append((round(time.time() - self.t0, 3), "err", line))

    def send(self, obj):
        line = json.dumps(obj, ensure_ascii=False)
        with self.cv:
            self.raw.append((round(time.time() - self.t0, 3), "in", line))
        self.p.stdin.write((line + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def mark(self):
        with self.cv:
            return len(self.events)

    def wait_for(self, pred, timeout=30, start=0):
        """Block until an event at index >= start satisfies pred. Returns (index, event) or (None, None)."""
        end = time.time() + timeout
        with self.cv:
            i = start
            while True:
                while i < len(self.events):
                    if pred(self.events[i]):
                        return i, self.events[i]
                    i += 1
                rem = end - time.time()
                if rem <= 0 or (self.closed and i >= len(self.events)):
                    return None, None
                self.cv.wait(min(rem, 0.25))

    def events_from(self, start=0):
        with self.cv:
            return list(self.events[start:])

    # ---- protocol helpers --------------------------------------------------------------------------------
    def control(self, subtype, timeout=20, **fields):
        self._rid += 1
        rid = "req_%d_%s" % (self._rid, uuid.uuid4().hex[:6])
        start = self.mark()
        self.send({"type": "control_request", "request_id": rid, "request": dict(subtype=subtype, **fields)})
        _, ev = self.wait_for(lambda e: e.get("type") == "control_response"
                              and (e.get("response") or {}).get("request_id") == rid, timeout, start)
        return (ev or {}).get("response")                   # {"subtype":"success"|"error", "request_id", "response"|"error"}

    def init(self, timeout=45):
        return self.control("initialize", timeout=timeout)

    def user(self, text):
        start = self.mark()
        self.send(user_msg(text))
        return start

    def wait_result(self, start=0, timeout=60):
        return self.wait_for(lambda e: e.get("type") == "result", timeout, start)

    def wait_ask(self, start=0, timeout=30):
        return self.wait_for(lambda e: e.get("type") == "control_request"
                             and (e.get("request") or {}).get("subtype") == "can_use_tool", timeout, start)

    def answer(self, ask, behavior="allow", message="denied by test", **extra):
        rq = ask["request"]
        body = {"behavior": behavior}
        if behavior == "allow":
            body["updatedInput"] = rq.get("input", {})
        else:
            body["message"] = message
        body.update(extra)
        self.send({"type": "control_response", "response": {"subtype": "success", "request_id": ask["request_id"],
                                                            "response": body}})

    def run_turn(self, text, decide=None, timeout=90):
        """Send a user message and drive it to its result. decide(ask_request)->'allow'|'deny' (default allow).
        Returns (events_of_the_turn, result_event_or_None)."""
        start = self.user(text)
        i = start
        deadline = time.time() + timeout
        while time.time() < deadline:
            j, ev = self.wait_for(lambda e: e.get("type") == "result"
                                  or (e.get("type") == "control_request"
                                      and (e.get("request") or {}).get("subtype") == "can_use_tool"),
                                  timeout=max(1, deadline - time.time()), start=i)
            if ev is None:
                break
            i = j + 1
            if ev.get("type") == "result":
                return self.events_from(start), ev
            verdict = (decide or (lambda rq: "allow"))(ev["request"])
            self.answer(ev, "allow" if verdict == "allow" else "deny")
        return self.events_from(start), None

    def close(self):
        try:
            self.p.stdin.close()
        except Exception:
            pass
        t_end = time.time() + 4
        while self.p.poll() is None and time.time() < t_end:
            time.sleep(0.1)
        if self.p.poll() is None:
            kill_tree(self.p.pid)
        try:
            self.p.wait(timeout=5)
        except Exception:
            pass

    def alive(self):
        return self.p.poll() is None

    def dump(self, path):
        with open(path, "w", encoding="utf-8") as f:
            for t, d, line in self.raw:
                f.write(json.dumps({"t": t, "dir": d, "line": line}, ensure_ascii=False) + "\n")


class Stack:
    """fake upstream + real gateway on free loopback ports + a private engine config/work dir."""

    def __init__(self, tag="t", upstream=None, profiles=None, gw_args=()):
        """profiles: optional dict written as profiles.json next to this stack's own endpoint.env (the gateway and the
        launcher both look for it there)."""
        os.makedirs(RUN, exist_ok=True)
        self.tag = "%s-%d-%s" % (tag, os.getpid(), uuid.uuid4().hex[:4])
        self.fake = upstream or FakeUpstream(0, name="fake")
        self.fake.start()
        self.gw_port = free_port()
        self.cfg_dir = os.path.join(RUN, "cfg-" + self.tag)
        self.env_file = os.path.join(self.cfg_dir, "endpoint.env")
        self.profiles_file = os.path.join(self.cfg_dir, "profiles.json")
        self.home = os.path.join(RUN, "home-" + self.tag)
        self.work = os.path.join(RUN, "work-" + self.tag)
        self.gw_log = os.path.join(RUN, "gateway-" + self.tag + ".log")
        os.makedirs(self.work, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        with open(self.env_file, "w", encoding="utf-8") as f:
            f.write("BASE_URL=http://127.0.0.1:%d\nAUTH_TOKEN=%s\nMODEL=mock-a\nALLOWED_HOSTS=127.0.0.1\n"
                    "OPENAI_BASE_URL=%s\nOPENAI_API_KEY=mock-key-not-real\nOPENAI_MODEL=mock-a\n"
                    % (self.gw_port, LOCAL_TOKEN, self.fake.base_url))
        if profiles is not None:
            with open(self.profiles_file, "w", encoding="utf-8") as f:
                json.dump(profiles, f, indent=1)
        env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        self.gw = subprocess.Popen([sys.executable, "-I", "-X", "utf8", GATEWAY, "--port", str(self.gw_port),
                                    "--env", self.env_file, "--log", self.gw_log,
                                    # G7: the same keys folder / admin file the GUI backend uses for CC_FREE_HOME=self.home
                                    "--keys-dir", os.path.join(self.home, "keys"),
                                    "--admin-file", os.path.join(self.home, "gui", "gateway-admin.json")] + list(gw_args),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, **spawn_kw())
        self.engines = []
        self._wait_gateway()

    def _wait_gateway(self):
        req = urllib.request.Request("http://127.0.0.1:%d/" % self.gw_port,
                                     headers={"authorization": "Bearer " + LOCAL_TOKEN})
        for _ in range(60):
            try:
                with urllib.request.urlopen(req, timeout=1) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("gateway did not come up")

    def engine(self, *args, **kw):
        e = Engine(self, args=args, **kw)
        self.engines.append(e)
        return e

    def transcripts(self, home=None):
        out = []
        base = os.path.join(home or self.home, "projects")
        for d, _, files in os.walk(base):
            for fn in files:
                if fn.endswith(".jsonl"):
                    p = os.path.join(d, fn)
                    out.append((p, os.path.getsize(p)))
        return sorted(out)

    def stop(self):
        for e in self.engines:
            try:
                e.close()
            except Exception:
                pass
        try:
            kill_tree(self.gw.pid)
        except Exception:
            pass
        self.fake.stop()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.stop()


def _smoke():
    with Stack("smoke") as st:
        e = st.engine(name="smoke")
        t = time.time()
        init = e.init()
        print("initialize ->", (init or {}).get("subtype"), "(%.1fs)" % (time.time() - t))
        evs, res = e.run_turn("hello from the harness")
        print("result:", (res or {}).get("subtype"), "|", ((res or {}).get("result") or "")[:90])
        print("upstream saw %d request(s); main-loop: %d" % (len(st.fake.requests), len(st.fake.main_requests())))
        e.dump(os.path.join(RUN, "smoke-raw.jsonl"))
        print("stderr:", " | ".join(e.stderr[-2:]))


if __name__ == "__main__":
    _smoke()
