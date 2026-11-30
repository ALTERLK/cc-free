"""PAID acceptance run: ONE real "read -> edit -> run the tests" turn through the whole production chain.

    backend (in-process: App + SessionManager + GatewaySupervisor) -> cc-free.bat -> Claude Code 2.1.328
    -> real gateway (started by the supervisor, listens on 127.0.0.1:4010) -> your real upstream and model (profile `normal`)

THIS SPENDS REAL API MONEY (roughly 10-20 upstream calls of ~14k input tokens each). It refuses to run without the explicit
flag --i-approve-paid-run, and it stops itself when a request / token / time budget is exceeded.

It never reads endpoint.env (the gateway and the launcher do), never prints a key, and answers the engine's permission
questions with a strict policy: edits only inside the scratch project, only python/pytest test commands (or a few read-only
ones), everything else is denied with an explanation.

    python -I -X utf8 acceptance_real.py --selftest                      free: checks the permission policy only
    python -I -X utf8 acceptance_real.py --dry-run                       free rehearsal: offline fake model, real gateway + engine
    python -I -X utf8 acceptance_real.py --i-approve-paid-run            the real run
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from support import Api, Sse  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))     # the cc-free root (E:\cc-free on Windows)
PROD_LOG = os.path.join(ROOT, "gateway", "gateway.log")
RUN_DIR = os.path.join(ROOT, "gui", "testkit", "run")
OUT_JSON = os.path.join(ROOT, "gui", "g1-acceptance-real.json")
OUT_LOG = os.path.join(ROOT, "gui", "g1-acceptance-real.log")
OUT_JSON_DRY = os.path.join(ROOT, "gui", "g1-acceptance-dry.json")      # the free rehearsal writes here, never over the real run's files
OUT_LOG_DRY = os.path.join(ROOT, "gui", "g1-acceptance-dry.log")

BUGGY = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n\n\ndef clamp(x, lo, hi):\n    return max(lo, min(x, hi))\n"
TESTS = ("import unittest\nfrom calc import add, mul, clamp\n\n\nclass CalcTests(unittest.TestCase):\n"
         "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
         "    def test_mul(self):\n        self.assertEqual(mul(4, 5), 20)\n\n"
         "    def test_clamp(self):\n        self.assertEqual(clamp(15, 0, 10), 10)\n\n\n"
         "if __name__ == '__main__':\n    unittest.main()\n")
PROMPT = ("这个目录里有一个很小的 Python 项目（calc.py 和 test_calc.py）。请先运行 `python -m unittest` 看看哪个测试失败，"
          "读代码找出原因，只做必要的最小修改，再运行一遍确认全部通过。最后用一两句话说明你改了什么。")


# ---- permission policy ------------------------------------------------------------------------------------------
PY = r"(?:python3?|py|python\.exe)(?:\s+-3)?"
ARGS = r"(?:\s+(?:-{1,2}[A-Za-z][\w-]*(?:=[\w./\\:-]+)?|[\w./\\:-]+))*"
SAFE_RUN = re.compile(r"^(?:%s\s+-m\s+(?:unittest|pytest)|%s\s+[\w./\\:-]+\.py|pytest)%s$" % (PY, PY, ARGS), re.I)
SAFE_READ = re.compile(r"^(?:ls|dir|cat|type|pwd|echo|head|tail|wc|git\s+(?:status|diff|log))(?:\s+[-\w./\\:=]+)*$", re.I)
CD_PREFIX = re.compile(r'^cd\s+(?:/d\s+)?"?([^"&;|<>]+?)"?\s*(?:&&|;)\s*(.+)$', re.I | re.S)
NEVER = re.compile(r"\.\.|endpoint|\.env\b|\.ssh|id_rsa|credential|secret|http\.server", re.I)


def inside(path, base):
    """True when `path` (absolute, or relative to `base`) lies inside `base`."""
    try:
        full, root = os.path.normcase(os.path.abspath(os.path.join(base, path))), os.path.normcase(os.path.abspath(base))
        return full == root or full.startswith(root + os.sep)
    except (TypeError, ValueError):
        return False


def rel(path, base):
    try:
        return os.path.relpath(os.path.join(base, path), base)
    except (TypeError, ValueError):
        return str(path)


def gitbash_to_win(t):
    m = re.match(r"^/([A-Za-z])/(.*)$", t)                     # /e/cc-free/x -> E:/cc-free/x
    return (m.group(1).upper() + ":/" + m.group(2)) if m else t


def paths_ok(c, proj):
    """No parent-directory hops, no secrets-looking names, and every absolute path must lie inside the project."""
    if NEVER.search(c):
        return False
    for tok in c.split()[1:]:
        t = gitbash_to_win(tok.strip("\"'"))
        if re.match(r"^[A-Za-z]:", t) or t.startswith(("/", "\\", "~")):
            if not inside(t, proj):
                return False
    return True


TAIL = re.compile(r"\s*(?:2>&1|\|\s*(?:head|tail)(?:\s+-n?\s*\d+)?)\s*$", re.I)


def bash_ok(cmd, proj):
    c = (cmd or "").strip()
    while True:                                              # harmless output trimming at the end: `2>&1`, `| head -50`, `| tail -n 20`
        c2 = TAIL.sub("", c)
        if c2 == c:
            break
        c = c2
    m = CD_PREFIX.match(c)
    if m:                                                    # `cd <project> && ...` is tolerated when it names the project
        target = m.group(1).replace("\\", "/")
        if ".." in target or os.path.basename(proj.rstrip("\\/")).lower() not in target.lower():
            return False
        c = m.group(2).strip()
    return bool((SAFE_RUN.match(c) or SAFE_READ.match(c)) and paths_ok(c, proj))


def decide(ask, proj):
    """-> ({'decision': 'allow'} | {'decision': 'deny', 'message': ...}, note)."""
    tool, inp = ask.get("tool"), ask.get("input") or {}
    if tool in ("Edit", "Write", "MultiEdit"):
        p = inp.get("file_path") or ""
        if p and inside(p, proj) and not NEVER.search(rel(p, proj)):
            return {"decision": "allow"}, "edit inside the project"
        return {"decision": "deny", "message": "Acceptance run: only files inside the project folder may be changed."}, "edit outside: " + str(p)[:100]
    if tool in ("Read", "Glob", "Grep"):
        p = inp.get("file_path") or inp.get("path") or proj
        if inside(p, proj) and not NEVER.search(rel(p, proj)):
            return {"decision": "allow"}, "read inside the project"
        return {"decision": "deny", "message": "Acceptance run: only the project folder may be read."}, "read outside: " + str(p)[:100]
    if tool == "Bash":
        if bash_ok(inp.get("command"), proj):
            return {"decision": "allow"}, "test/read command"
        return ({"decision": "deny", "message": "Acceptance run: only `python -m unittest` / pytest runs and simple read-only commands are allowed here."},
                "command not allowed: " + str(inp.get("command"))[:100])
    return {"decision": "deny", "message": "Acceptance run: this tool is not needed for the task."}, "tool not allowed: %s" % tool


def flow_ok(order):
    """The 'read -> edit -> run the tests' flow: a command before an edit AND a command after it."""
    edits = [i for i, n in enumerate(order) if n in ("Edit", "MultiEdit", "Write")]
    cmds = [i for i, n in enumerate(order) if n == "Bash"]
    return any(any(c < i for c in cmds) and any(c > i for c in cmds) for i in edits)


def selftest():
    proj = r"E:\cc-free\work\g1-accept-x"
    good = ["python -m unittest", "python -m unittest -v", "python -m unittest discover -s . -v 2>&1", "python test_calc.py", "pytest -q",
            "python -m unittest -v test_calc.CalcTests.test_add", "python -m pytest -x -q test_calc.py",
            "cd E:\\cc-free\\work\\g1-accept-x && python -m unittest", "cd /e/cc-free/work/g1-accept-x && python -m unittest", "ls -la", "cat calc.py",
            "git status", "py -3 -m unittest", "cat E:\\cc-free\\work\\g1-accept-x\\calc.py", "type calc.py", "python E:\\cc-free\\work\\g1-accept-x\\calc.py",
            "python -m unittest 2>&1 | head -50", "python -m unittest -v 2>&1 | tail -n 20", "python -m unittest | tail -5",
            "cd E:\\cc-free\\work\\g1-accept-x && python -m unittest 2>&1 | tail -20", "cat calc.py | head -40"]
    bad = ["rm -rf .", "del calc.py", "python -c \"import os; os.remove('calc.py')\"", "python -m unittest; rm calc.py", "python -m unittest | tee x",
           "python -m unittest > out.txt", "curl http://example.com", "pip install requests", "cd C:\\Windows && python -m unittest",
           "python -m pip install x", "python $(whoami)", "python `id`", "git push", "powershell -c Remove-Item x", "", None, "python -m unittest & calc",
           "cat ../../../endpoint.env && echo", "type E:\\cc-free\\endpoint.env", "cat /e/cc-free/endpoint.env", "cat E:\\cc-free\\gateway\\gateway.py",
           "python -m http.server", "python -c pass", "python ../evil.py", "python -m unittest -s ..", "cd /e/cc-free/work/g1-accept-x/.. && python -m unittest",
           "cd /e/cc-free/work && python -m unittest", "echo hi > calc.py", "cat .env", "ls ~", "ls /", "dir C:\\", "python -m unittest discover -s E:\\",
           "python -m unittest | head -5; rm calc.py", "python -m unittest | head -5 | sh", "python -m unittest | head -5 > x.txt",
           "cd E:\\cc-free\\work\\g1-accept-x && python -m unittest && rm calc.py", "cat calc.py | tee copy.py", "python -m unittest | tail -n 5 | bash"]
    for c in good:
        assert bash_ok(c, proj), "should be allowed: %r" % c
    for c in bad:
        assert not bash_ok(c, proj), "should be denied: %r" % (c,)
    assert decide({"tool": "Edit", "input": {"file_path": proj + r"\calc.py"}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Write", "input": {"file_path": proj + r"\..\evil.py"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Write", "input": {"file_path": r"E:\cc-free\endpoint.env"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Write", "input": {"file_path": proj + "x\\a.py"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Write", "input": {"file_path": proj + r"\.env"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Read", "input": {"file_path": proj + r"\calc.py"}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Read", "input": {"file_path": r"E:\cc-free\endpoint.env"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Grep", "input": {"pattern": "x"}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Read", "input": {"file_path": "calc.py"}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Glob", "input": {"pattern": "*.py", "path": "."}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Edit", "input": {"file_path": "calc.py"}}, proj)[0]["decision"] == "allow"
    assert decide({"tool": "Edit", "input": {"file_path": ""}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Edit", "input": {}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "Edit", "input": {"file_path": "..\\evil.py"}}, proj)[0]["decision"] == "deny"
    assert flow_ok(["Bash", "Read", "Edit", "Bash"]) and flow_ok(["Bash", "Bash", "Write", "Bash"])
    assert not flow_ok(["Bash", "Edit"]) and not flow_ok(["Edit", "Bash"]) and not flow_ok(["Bash", "Bash"]) and not flow_ok([])
    assert decide({"tool": "Glob", "input": {"pattern": "*", "path": r"E:\cc-free"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "WebFetch", "input": {"url": "http://x"}}, proj)[0]["decision"] == "deny"
    assert decide({"tool": "AskUserQuestion", "input": {}}, proj)[0]["decision"] == "deny"
    print("selftest: permission policy OK (%d allowed / %d denied samples)" % (len(good), len(bad)))


# ---- gateway log statistics ---------------------------------------------------------------------------------------
class GwStats:
    LINE = re.compile(r"POST /v1/messages (\d+) (?:profile=(\S+) )?stream=(\w+) ([\d.]+)s msgs=(\d+) tools_in=(\d+) "
                      r"tool_calls_out=(\d+) badjson=(\d+) tokens_in=(\S+) out=(\S+)")

    def __init__(self, path, offset=0):
        self.path, self.offset = path, offset
        self.requests, self.problems, self.lines = [], [], []
        self.lock = threading.Lock()

    def read(self):
        with self.lock:
            try:
                with open(self.path, "rb") as f:
                    f.seek(self.offset)
                    data = f.read()
            except OSError:
                return
            self.offset += len(data)
            for line in data.decode("utf-8", "replace").splitlines():
                self.lines.append(line[:400])
                m = self.LINE.search(line)
                if m:
                    num = lambda s: int(s) if s.isdigit() else 0                   # noqa: E731
                    self.requests.append({"status": int(m.group(1)), "profile": m.group(2), "secs": float(m.group(4)), "msgs": int(m.group(5)),
                                          "tool_calls_out": int(m.group(7)), "badjson": int(m.group(8)), "tokens_in": num(m.group(9)),
                                          "tokens_out": num(m.group(10))})
                elif re.search(r"upstream-|error|exception|HTTP-", line):
                    self.problems.append(line[:400])

    def totals(self):
        with self.lock:
            return {"requests": len(self.requests), "ok_200": sum(1 for r in self.requests if r["status"] == 200),
                    "tokens_in": sum(r["tokens_in"] for r in self.requests), "tokens_out": sum(r["tokens_out"] for r in self.requests),
                    "tool_calls_out": sum(r["tool_calls_out"] for r in self.requests), "badjson": sum(r["badjson"] for r in self.requests),
                    "problems": list(self.problems)}


# ---- the run -------------------------------------------------------------------------------------------------------
class Logger:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")
        self.t0 = time.time()

    def __call__(self, msg):
        line = "[%6.1fs] %s" % (time.time() - self.t0, msg)
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def close(self):
        self.f.close()


def clip(x, n=170):
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n] + "..."


def dry_prompt(proj, scenario):
    """Prompts for the FREE rehearsal: the offline fake model obeys the [[seq: ...]] directive."""
    calc = os.path.join(proj, "calc.py")
    if scenario == "slow":                                   # one quick round, then a very slow reply: exercises the budget stop
        return "[[seq: bash:python -m unittest 2>&1 ;; slow:400]] dry run: slow scenario"
    return ("[[seq: bash:python -m unittest 2>&1 ;; read:%s ;; edit:%s|return a - b|return a + b ;; bash:python -m unittest 2>&1]] "
            "dry run: fix add and run the tests" % (calc, calc))


def run(args):
    dry = args.dry_run
    log = Logger(OUT_LOG_DRY if dry else OUT_LOG)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stack = None
    if dry:                       # FREE rehearsal: fake upstream + the real gateway + the real engine; nothing leaves this computer
        sys.path.insert(0, os.path.join(ROOT, "gui", "testkit"))
        from harness import Stack
        stack = Stack("dry", profiles={"default": "normal", "profiles": {"normal": {"name": "Normal", "upstream": "default", "model": "mock-a"}}})
        proj = os.path.join(stack.work, "g1-accept-dry")
    else:
        proj = os.path.join(ROOT, "work", "g1-accept-" + stamp)
    os.makedirs(proj)
    for name, body in (("calc.py", BUGGY), ("test_calc.py", TESTS)):
        with open(os.path.join(proj, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
    os.makedirs(RUN_DIR, exist_ok=True)
    result = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": dry, "project": proj, "checks": {}, "budget": vars(args).copy()}
    result["budget"].pop("i_approve_paid_run", None)

    gateway, external_gw = None, False
    if dry:
        stats = GwStats(stack.gw_log, 0)
        cfg = Config(root=ROOT, work_dir=stack.work, profiles_file=stack.profiles_file, manage_gateway=False, init_timeout=90,
                     engine_env={"CC_FREE_ENV": stack.env_file, "CC_FREE_HOME": stack.home})
        prompt = dry_prompt(proj, args.dry_scenario)
        log("DRY RUN (free): fake upstream + a real gateway on port %d + the real engine; scenario=%s" % (stack.gw_port, args.dry_scenario))
    else:
        external_gw = probe(4010)
        if external_gw:
            stats = GwStats(PROD_LOG, os.path.getsize(PROD_LOG) if os.path.isfile(PROD_LOG) else 0)
            gw_args = ()
            log("a gateway already answers on 127.0.0.1:4010 - using it (not started by us, will not be stopped); counting its log from now on")
        else:
            own_log = os.path.join(RUN_DIR, "gw-real-%s.log" % stamp)
            stats = GwStats(own_log, 0)
            gw_args = ("--log", own_log)
            log("no gateway on 127.0.0.1:4010 - the supervisor will start gateway.py (log: %s)" % own_log)
        cfg = Config(root=ROOT, manage_gateway=True, gateway_args=gw_args, init_timeout=120)
        gateway = GatewaySupervisor(cfg)
        prompt = PROMPT
    result["gateway_started_by_us"] = None if dry else not external_gw

    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token="acceptance-" + stamp)
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    sse, sid, abort = None, None, {"reason": None, "t": None, "killed": False}
    stop_watch = threading.Event()

    def watchdog():
        t0 = time.time()
        while not stop_watch.wait(1.0):
            stats.read()
            tot = stats.totals()
            why = None
            if tot["requests"] > args.max_requests:
                why = "request budget exceeded (%d > %d)" % (tot["requests"], args.max_requests)
            elif tot["tokens_in"] > args.max_tokens_in:
                why = "input-token budget exceeded (%d > %d)" % (tot["tokens_in"], args.max_tokens_in)
            elif time.time() - t0 > args.max_seconds:
                why = "time budget exceeded (%ds)" % args.max_seconds
            if why and not abort["reason"] and sid:
                abort["reason"], abort["t"] = why, time.time()
                log("BUDGET STOP: %s - interrupting the turn" % why)
                try:
                    api.post("/api/sessions/%s/interrupt" % sid, {})
                except Exception as e:                       # noqa: BLE001
                    log("interrupt failed: %s" % e)
            if abort["reason"] and not abort["killed"] and time.time() - abort["t"] > 15:
                abort["killed"] = True                       # the interrupt did not end the turn: kill the engine so nothing more is spent
                log("the turn did not stop within 15 s - closing the session (this kills the engine)")
                try:
                    api.json("DELETE", "/api/sessions/%s" % sid)
                except Exception as e:                       # noqa: BLE001
                    log("close failed: %s" % e)

    threading.Thread(target=watchdog, daemon=True).start()
    asks, notes, tools_seen, tool_order = [], [], {}, []
    try:
        st, js = api.get("/api/state")
        log("state: HTTP %s profiles=%s default=%s" % (st, [p.get("id") for p in (js.get("profiles") or [])] if isinstance(js, dict) else "?",
                                                      js.get("default_profile") if isinstance(js, dict) else "?"))
        st, js = api.post("/api/sessions", {"profile": "normal", "cwd": proj})
        if st != 201 or not isinstance(js, dict):
            result["checks"]["session_created"] = False
            raise AssertionError("could not create the session: HTTP %s %s" % (st, clip(js)))
        sid = js["id"]
        result["session_id"] = sid
        result["checks"]["session_created"] = True
        log("session %s created (profile %s); gateway up=%s started_by_us=%s" % (
            sid, (js.get("profile") or {}).get("id"), probe(4010) if gateway else "n/a (dry run)", gateway.status()["started_by_us"] if gateway else "n/a"))
        sse = Sse(api, sid)
        sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
        info = next((e for e in sse.events if e.get("type") == "session_info"), None)
        log("engine ready (idle)%s" % ("; engine reports model=%s version=%s tools=%s" % (info.get("model"), info.get("version"), info.get("tools_n"))
                                       if info else ""))
        result["checks"]["engine_idle"] = True

        t_turn = time.time()
        st, js = api.post("/api/sessions/%s/message" % sid, {"text": prompt})
        log("sent the task (HTTP %d)" % st)
        if st >= 300:
            raise AssertionError("the task was refused: HTTP %d %s" % (st, clip(js)))
        done = None
        deadline = time.time() + args.max_seconds + 60

        def show(e):
            t = e.get("type")
            try:
                if t == "tool":
                    tools_seen[e.get("name")] = tools_seen.get(e.get("name"), 0) + 1
                    tool_order.append(e.get("name"))
                    log("  tool    %s %s" % (e.get("name"), clip(e.get("input"))))
                elif t == "tool_result":
                    out = e.get("out") or {}
                    log("  result  ok=%s kind=%s %s" % (e.get("ok"), out.get("kind"), clip(out.get("stdout") or out.get("text") or out.get("file") or out, 150)))
                elif t == "text":
                    log("  text    %s" % clip(e.get("text"), 300))
                elif t == "thinking":
                    log("  thinking (%d chars)" % len(e.get("text") or ""))
                elif t in ("notice", "error"):
                    log("  %-7s %s" % (t, clip(e.get("text"))))
                elif t == "ask":
                    log("  ASK     %s %s" % (e.get("tool"), clip(e.get("input"))))
                elif t == "done":
                    log("  DONE    ok=%s reason=%s turns=%s tools=%s ms=%s usage=%s" % (e.get("ok"), e.get("reason"), e.get("turns"), e.get("tools"),
                                                                                         e.get("ms"), e.get("usage")))
            except Exception as ex:                          # noqa: BLE001 - a display problem must never abort a paid run
                log("  (could not display a %s event: %s)" % (t, type(ex).__name__))
            return t in ("ask", "done", "error") or (t == "state" and e.get("state") == "closed")

        while done is None:
            ev = sse.read_until(show, max(5, deadline - time.time()))
            if ev.get("type") == "ask":
                verdict, note = decide(ev, proj)
                st, js = api.post("/api/sessions/%s/permission" % sid, dict(verdict, rid=ev.get("rid")))
                asks.append({"tool": ev.get("tool"), "decision": verdict["decision"], "note": note, "http": st})
                log("  -> %s (%s) HTTP %d" % (verdict["decision"].upper(), note, st))
            elif ev.get("type") == "done":
                done = ev
            else:
                notes.append(clip(ev))
                break
        result["turn_seconds"] = round(time.time() - t_turn, 1)
        result["done"] = done
        result["checks"]["turn_done_ok"] = bool(done and done.get("ok"))
        # back to idle?
        try:
            sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 20)
            result["checks"]["back_to_idle"] = True
        except AssertionError:
            result["checks"]["back_to_idle"] = False
    except Exception as e:                                   # noqa: BLE001 - always reach the cleanup and the verdict below
        result["error"] = "%s: %s" % (type(e).__name__, e)
        log("RUN FAILED: %s" % result["error"])
        if not isinstance(e, AssertionError):
            log(traceback.format_exc())
    finally:
        stop_watch.set()
        time.sleep(0.5)
        stats.read()
        if sid:
            try:
                api.json("DELETE", "/api/sessions/" + sid)
            except Exception:                                # noqa: BLE001
                pass
        manager.close_all()                                  # closes engines; stops the gateway only if the supervisor started it
        httpd.shutdown()
        httpd.server_close()
        if sse:
            sse.close()
        if stack:
            time.sleep(0.5)
            stats.read()                                     # the last gateway log lines
            stack.stop()

    # ---- verdict -------------------------------------------------------------------------------------------------
    import subprocess

    def read_text(name):
        try:
            with open(os.path.join(proj, name), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    final_calc, final_tests = read_text("calc.py"), read_text("test_calc.py")
    clean_env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "ANTHROPIC", "CLAUDE", "OPENAI"))}
    try:                                                     # (no -I here: isolated mode would not find calc.py in the working directory)
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "-q"], cwd=proj, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=60, env=clean_env)
        passed, result["local_unittest"] = r.returncode == 0, ((r.stdout or "") + (r.stderr or ""))[-400:]
    except subprocess.TimeoutExpired:
        passed, result["local_unittest"] = False, "timeout after 60 s"
    result["checks"]["tests_pass_after_run"] = passed
    result["checks"]["tests_files_untouched"] = final_tests == TESTS
    result["checks"]["calc_changed"] = final_calc != BUGGY
    norm = final_calc.replace("\r\n", "\n")
    result["checks"]["add_fixed"] = "a - b" not in norm and bool(re.search(r"\ba\s*\+\s*b\b", norm))
    result["checks"]["minimal_change"] = ("def mul(a, b):\n    return a * b" in norm
                                          and "def clamp(x, lo, hi):\n    return max(lo, min(x, hi))" in norm)
    result["tool_order"] = tool_order
    result["checks"]["flow_run_edit_run"] = flow_ok(tool_order)
    result["checks"]["no_denied_asks_needed"] = all(a["decision"] == "allow" for a in asks)
    home_projects = os.path.join(stack.home if stack else os.path.join(os.path.expanduser("~"), ".cc-free"), "projects")
    tr = []
    for d, _, files in os.walk(home_projects):
        tr += [os.path.join(d, fn) for fn in files if fn == (result.get("session_id") or "?") + ".jsonl"]
    result["checks"]["transcript_written"] = bool(tr)
    result["transcript"] = tr[0] if tr else None
    result["transcript_bytes"] = os.path.getsize(tr[0]) if tr else 0
    tot = stats.totals()
    result["gateway"] = tot
    result["checks"]["all_upstream_calls_200"] = tot["requests"] > 0 and tot["ok_200"] == tot["requests"] and not tot["problems"]
    result["checks"]["no_bad_tool_json"] = tot["badjson"] == 0
    result["checks"]["within_budget"] = abort["reason"] is None
    result["budget_stop"] = abort["reason"]
    result["asks"] = asks
    result["tools_used"] = tools_seen
    result["gateway_port_free_after"] = (not probe(4010)) if (gateway and not external_gw) else None
    result["final_calc"] = final_calc
    result["verdict"] = "PASS" if all(result["checks"].values()) else "FAIL"
    log("")
    log("checks: " + ", ".join("%s=%s" % (k, "ok" if v else "FAIL") for k, v in result["checks"].items()))
    log("gateway: %d request(s), %d tokens in, %d out, %d tool calls out, badjson=%d" % (tot["requests"], tot["tokens_in"], tot["tokens_out"],
                                                                                          tot["tool_calls_out"], tot["badjson"]))
    log("asks: %s" % ", ".join("%s:%s" % (a["tool"], a["decision"]) for a in asks))
    log("tools used: %s | turn took %ss" % (tools_seen, result.get("turn_seconds")))
    log("gateway stopped again: %s" % result["gateway_port_free_after"])
    log("VERDICT: " + result["verdict"])
    with open(OUT_JSON_DRY if dry else OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    log.close()
    return result


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                        # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true", help="FREE rehearsal against the offline fake model")
    ap.add_argument("--dry-scenario", dest="dry_scenario", choices=("fix", "slow"), default="fix")
    ap.add_argument("--i-approve-paid-run", dest="i_approve_paid_run", action="store_true")
    ap.add_argument("--max-requests", type=int, default=30)
    ap.add_argument("--max-tokens-in", type=int, default=600000)
    ap.add_argument("--max-seconds", type=int, default=600)
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return 0
    if args.dry_run:                                         # free: no approval flag needed, nothing reaches the real API
        selftest()
        res = run(args)
        return 0 if res.get("verdict") == "PASS" else 1
    if not args.i_approve_paid_run:
        print(__doc__)
        print("Refusing to run: this calls the real API. Pass --i-approve-paid-run to confirm.")
        return 3
    selftest()
    res = run(args)
    return 0 if res.get("verdict") == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
