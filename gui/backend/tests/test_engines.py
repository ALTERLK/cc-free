"""One-click engine upgrades (engines.py, enginecheck.py, cc-free.ps1's choice of engine, the /api/engine routes).
Offline: a fake npm (a .cmd that writes the folders npm would) and a fake check (writes report.json); never the network."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from support import RUN, ServerEnv, until  # noqa: E402
from ccgui import enginecheck as ec  # noqa: E402
from ccgui.engines import EngineError, Engines, Job  # noqa: E402

CCGUI = os.path.join(os.path.dirname(HERE), "ccgui")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))

FAKE_NPM = r'''import json, os, sys
a = sys.argv[1:]
if a[0] == "view":
    print(json.dumps({"versions": ["1.0.1", "1.0.2", "1.0.3", "1.0.4", "1.0.5-beta"], "dist-tags.latest": "1.0.4"}))
    sys.exit(0)
prefix = a[a.index("--prefix") + 1]
spec = a[-1]
ver = spec.rsplit("@", 1)[1]
if ver == "9.9.9":
    print("npm ERR! 404"); sys.exit(1)
got = "1.0.0" if ver == "8.8.8" else ver          # a registry that hands back something else

mod = os.path.join(prefix, "node_modules")
os.makedirs(os.path.join(mod, ".bin"), exist_ok=True)
os.makedirs(os.path.join(mod, "@anthropic-ai", "claude-code", "bin"), exist_ok=True)
if os.name == "nt":
    open(os.path.join(mod, ".bin", "claude.cmd"), "w").write("@echo ENGINE=%s %%*\n" % got)
else:
    open(os.path.join(mod, ".bin", "claude"), "w").write('#!/bin/sh\necho "ENGINE=%s $*"\n' % got)
    os.chmod(os.path.join(mod, ".bin", "claude"), 0o755)
json.dump({"name": "@anthropic-ai/claude-code", "version": got}, open(os.path.join(mod, "@anthropic-ai", "claude-code", "package.json"), "w"))
print("added 2 packages")
'''


def base(st):
    return {k: st[k] for k in ("active", "previous", "legacy")}


def fake_engine(folder, v):
    mod = os.path.join(folder, "node_modules")
    os.makedirs(os.path.join(mod, ".bin"), exist_ok=True)
    os.makedirs(os.path.join(mod, "@anthropic-ai", "claude-code", "bin"), exist_ok=True)
    if os.name == "nt":
        with open(os.path.join(mod, ".bin", "claude.cmd"), "w") as f:
            f.write("@echo PROXY=%%HTTPS_PROXY%%\n@echo ENGINE=%s %%*\n" % v)
    else:                                   # macOS / Linux: what cc-free.py execs
        prog = os.path.join(mod, ".bin", "claude")
        with open(prog, "w") as f:
            f.write('#!/bin/sh\necho "PROXY=$HTTPS_PROXY"\necho "ENGINE=%s $*"\n' % v)
        os.chmod(prog, 0o755)
    with open(os.path.join(mod, "@anthropic-ai", "claude-code", "package.json"), "w") as f:
        json.dump({"name": "@anthropic-ai/claude-code", "version": v}, f)


class FakeGateway:
    """Answers the one question cc-free.ps1 asks the gateway before it starts an engine: where is the egress guard."""

    def __init__(self, token, guard_port=4567):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                ok = self.path == "/_egress" and self.headers.get("authorization") == "Bearer " + token
                b = json.dumps({"port": guard_port}).encode() if ok else b"{}"
                self.send_response(200 if ok else 401)
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def make_npm(d):
    py = os.path.join(d, "fake_npm.py")
    with open(py, "w", encoding="utf-8") as f:
        f.write(FAKE_NPM)
    if os.name != "nt":
        cmd = os.path.join(d, "npm")
        with open(cmd, "w") as f:
            f.write('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, py))
        os.chmod(cmd, 0o755)
        return cmd
    cmd = os.path.join(d, "npm.cmd")
    with open(cmd, "w") as f:
        f.write('@"%s" -I "%s" %%*\n' % (sys.executable, py))
    return cmd


def fake_check(verdict="pass", missing=()):
    """A check command that writes what engine_check.py would: report.json and a results folder."""
    def cmd(v, baseline, out):
        rep = {"version": v, "baseline": baseline, "started": time.time(), "finished": time.time(), "total": 1, "current": None,
               "steps": [{"id": "g0_probe", "label": "基础协议", "status": "fail" if verdict == "fail" else "ok"}],
               "missing_flags": list(missing), "diffs": {}, "verdict": verdict, "summary": "fake " + verdict}
        code = ("import json, os; os.makedirs(r'%s', exist_ok=True); json.dump(%r, open(r'%s', 'w'))"
                % (os.path.join(out, "results"), rep, os.path.join(out, "report.json")))
        return [sys.executable, "-I", "-c", code]
    return cmd


class Layout(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="eng-", dir=RUN)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.e = Engines(self.root, npm=make_npm(self.root))

    def test_the_original_install_moves_to_engines(self):
        self.assertEqual(base(self.e.state()), {"active": None, "previous": None, "legacy": True})
        fake_engine(os.path.join(self.root, "app"), "2.1.328")
        self.assertEqual(self.e.state()["active"], "2.1.328")
        self.assertTrue(self.e.view()["installed"][0]["legacy"])
        self.assertEqual(self.e.migrate_legacy(), {"moved": True, "version": "2.1.328"})
        self.assertFalse(os.path.exists(os.path.join(self.root, "app")))
        self.assertTrue(self.e.is_installed("2.1.328"))
        self.assertEqual(base(self.e.state()), {"active": "2.1.328", "previous": None, "legacy": False})
        self.assertEqual(self.e.migrate_legacy()["why"], "already")

    def test_switching_going_back_and_old_versions_go(self):
        for v in ("1.0.1", "1.0.2", "1.0.3"):
            fake_engine(self.e.path(v), v)
        os.makedirs(os.path.join(self.e.checks, "1.0.1"))
        os.makedirs(os.path.join(self.e.dir, ".staging-1.0.9"))
        self.assertEqual(base(self.e.activate("1.0.1")), {"active": "1.0.1", "previous": None, "legacy": False})
        self.assertEqual(self.e.activate("1.0.2")["previous"], "1.0.1")
        st = self.e.activate("1.0.3")
        self.assertEqual((st["active"], st["previous"]), ("1.0.3", "1.0.2"))
        self.assertEqual(self.e.installed(), ["1.0.2", "1.0.3"], "versions older than the one in use and the previous one go")
        self.assertFalse(os.path.exists(os.path.join(self.e.checks, "1.0.1")), "its check goes with it")
        self.assertFalse(glob.glob(os.path.join(self.e.dir, ".staging-*")))
        st = self.e.rollback()
        self.assertEqual((st["active"], st["previous"]), ("1.0.2", "1.0.3"), "going back keeps the newer one for going forward")
        fake_engine(self.e.path("1.0.4"), "1.0.4")               # installed and checked, not switched to yet
        self.e.prune()
        self.assertIn("1.0.4", self.e.installed(), "a newer version waiting for the switch is never deleted")
        with self.assertRaises(EngineError) as cm:
            self.e.activate("1.0.7")
        self.assertEqual(cm.exception.code, "not_installed")
        with self.assertRaises(EngineError):
            self.e.activate("..\\x")

    def test_npm_latest_and_install(self):
        fake_engine(self.e.path("1.0.2"), "1.0.2")
        self.e.activate("1.0.2")
        got = self.e.latest()
        self.assertEqual((got["latest"], got["newer"]), ("1.0.4", ["1.0.3", "1.0.4"]), "no pre-releases, nothing older")
        self.e.install("1.0.4")
        self.assertTrue(self.e.is_installed("1.0.4"))
        for bad, code in (("9.9.9", "install_failed"), ("8.8.8", "install_bad")):
            with self.assertRaises(EngineError) as cm:
                self.e.install(bad)
            self.assertEqual(cm.exception.code, code)
            self.assertFalse(os.path.exists(os.path.join(self.e.dir, bad)))
        self.assertEqual(self.e.active(), "1.0.2", "installing never switches")

    def test_no_npm(self):
        e = Engines(self.root, npm="")
        with self.assertRaises(EngineError) as cm:
            e.latest()
        self.assertEqual((cm.exception.code, cm.exception.status), ("no_npm", 503))


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="eng-", dir=RUN)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.e = Engines(self.root, npm=make_npm(self.root))
        fake_engine(self.e.path("1.0.2"), "1.0.2")
        self.e.activate("1.0.2")

    def run_job(self, job, kind, v):
        job.start(kind, v)
        self.assertTrue(until(lambda: not job.busy(), 60))
        return job.view()

    def test_install_baseline_then_check(self):
        job = Job(self.e, check_cmd=fake_check("diffs"))
        s = self.run_job(job, "upgrade", "1.0.4")
        self.assertEqual((s["ok"], s["verdict"], s["baseline"]), (True, "diffs", "1.0.2"), s)
        self.assertEqual(self.e.report("1.0.2")["verdict"], "diffs", "the version in use was checked first, as the baseline")
        self.assertEqual(self.e.report("1.0.4")["baseline"], "1.0.2")
        self.assertEqual(self.e.active(), "1.0.2", "a check never switches")
        self.assertFalse(os.path.exists(job.lock_path))
        with self.assertRaises(EngineError) as cm:
            job.start("upgrade", "1.0.2")
        self.assertEqual(cm.exception.code, "same")

    def test_a_failed_install_or_check_is_reported(self):
        s = self.run_job(Job(self.e, check_cmd=fake_check()), "upgrade", "9.9.9")
        self.assertEqual((s["ok"], s["code"]), (False, "install_failed"))
        job = Job(self.e, check_cmd=lambda v, b, o: [sys.executable, "-I", "-c", "raise SystemExit(3)"])
        fake_engine(self.e.path("1.0.3"), "1.0.3")
        s = self.run_job(job, "check", "1.0.3")
        self.assertEqual((s["ok"], s["code"]), (False, "check_crashed"))

    def test_one_job_at_a_time_and_stop(self):
        fake_engine(self.e.path("1.0.3"), "1.0.3")
        slow = Job(self.e, check_cmd=lambda v, b, o: [sys.executable, "-I", "-c", "import time; time.sleep(60)"])
        slow.start("check", "1.0.3")
        other = Job(self.e, check_cmd=fake_check())
        with self.assertRaises(EngineError) as cm:
            other.start("check", "1.0.3")
        self.assertEqual(cm.exception.code, "busy", "the lock file keeps upgrade-engine.bat and the window apart")
        with self.assertRaises(EngineError) as cm:
            self.e.activate("1.0.3")
        self.assertEqual(cm.exception.code, "busy")
        self.assertTrue(slow.cancel())
        self.assertTrue(until(lambda: not slow.busy(), 30))
        self.assertEqual(slow.view()["code"], "cancelled")
        self.assertFalse(self.e.job_running())


class Check(unittest.TestCase):
    def test_the_flag_list_follows_the_code(self):
        used = set()
        for n in ("config.py", "session.py", "profiles.py", "manager.py", "branches.py", "connectors.py"):
            with open(os.path.join(CCGUI, n), encoding="utf-8") as f:
                used |= set(re.findall(r"[\"'](--[a-zA-Z][a-zA-Z-]+)[\"'=]", f.read()))
        used -= {"--mac-dir"}                   # computer_mcp.py's own argument (macOS), not the engine's
        self.assertEqual(used, set(ec.USED_FLAGS), "every flag cc-free passes to the engine is checked in a new version")

    def test_scanning_a_binary_for_flags(self):
        d = tempfile.mkdtemp(prefix="eng-", dir=RUN)
        self.addCleanup(shutil.rmtree, d, True)
        exe = os.path.join(d, "claude.exe")
        with open(exe, "wb") as f:
            f.write(b"\x00junk .option('--resume-session-at <id>') --tools-extra \x00--verbose\x00")
        self.assertEqual(ec.scan_flags(exe, ("--resume-session-at", "--verbose", "--tools", "--gone")), ["--gone", "--tools"],
                         "--tools inside --tools-extra does not count")

    def test_only_meaningful_differences_count(self):
        old = {"started": "2026-11-21 12:18:54", "Q20": {"results": ["success", "success"], "ok": True, "took_s": 3.2,
               "session_id": "86fab50a-0000", "text": "hello", "transcript": ["a 86fab50a", "b"], "kinds": ["user", "assistant"],
               "count": 5, "gone": None}}
        new = {"started": "2026-11-28 09:00:00", "Q20": {"results": ["success", "error_during_execution"], "ok": False, "took_s": 9.9,
               "session_id": "1234abcd-ffff", "text": "other words", "transcript": ["x"], "kinds": ["user", "assistant"],
               "count": 7, "extra": True}}
        self.assertEqual(ec.compare(old, new), [
            "Q20.extra: 新版本多出来的", "Q20.gone: 旧版本有、新版本没有", "Q20.ok: True -> False",
            "Q20.results: 多了 error_during_execution"])
        self.assertEqual(ec.compare(old, old), [])
        a = {"events": ["system/status", "system/init", "assistant/"], "env_names": ["A", "B"],
             "stream": [{"type": "user"}, {"type": "system/init", "tools_n": 9}]}
        b = {"events": ["system/init", "system/status", "assistant/"], "env_names": ["A", "C"],
             "stream": [{"type": "system/init", "tools_n": 12}, {"type": "user"}]}
        self.assertEqual(ec.compare(a, b), [], "order within a turn and the environment do not count")
        b["stream"].append({"type": "system/task_progress", "isReplay": True})
        self.assertEqual(ec.compare(a, b), ["stream[*].isReplay: 新版本多出来的", "stream[*].type: 多了 system/task_progress"])

    def test_the_verdict(self):
        ok = [{"id": "a", "label": "A", "status": "ok"}, {"id": "b", "label": "B", "status": "ok"}]
        self.assertEqual(ec.verdict(ok, {}, [])[0], "pass")
        self.assertEqual(ec.verdict(ok, {"x.json": ["d"]}, [])[0], "diffs")
        self.assertEqual(ec.verdict(ok, {}, ["--tools"])[0], "fail")
        bad = [{"id": "a", "label": "A", "status": "fail"}, {"id": "b", "label": "B", "status": "ok"}]
        self.assertEqual(ec.verdict(bad, {}, [])[0], "fail")
        v, s = ec.verdict(bad, {}, [], baseline_steps=[{"id": "a", "status": "fail"}])
        self.assertEqual(v, "pass", "a step that fails on the version in use too is not the new version's fault")
        self.assertIn("不算新问题", s)
        self.assertEqual(ec.help_diff("  --alpha  x\n  --beta y", "  --beta y\n  --gamma z"), {"added": ["--gamma"], "removed": ["--alpha"]})

    def test_no_probe_on_the_list_costs_money(self):
        names = [p[0] for p in ec.PROBES]
        for n in names:
            with open(os.path.join(ROOT, "gui", "g0", n + ".py"), encoding="utf-8") as f:
                src = f.read()
            writes = 'HERE, "results"' in src or "RESULTS_DIR" in src
            self.assertTrue("RESULTS_DIR" in src or "from g5_probe import" in src or not writes, n + " writes where the check says")
            self.assertNotIn("i-approve", src, n)
            self.assertNotRegex(n, r"real|live|glm|typing", n)


class Launcher(unittest.TestCase):
    """cc-free.ps1 (Windows) / cc-free.py (macOS) step 6, with a copy of the real script in a temp root and fake
    engines that only echo."""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="eng-ps-", dir=RUN)
        shutil.copy(os.path.join(ROOT, "cc-free.ps1" if os.name == "nt" else "cc-free.py"), cls.root)
        cls.gw = FakeGateway("local-test")
        cls.write_env(cls.gw.port)
        os.makedirs(os.path.join(cls.root, "home"))

    @classmethod
    def write_env(cls, port):
        with open(os.path.join(cls.root, "endpoint.env"), "w") as f:
            f.write("BASE_URL=http://127.0.0.1:%d\nAUTH_TOKEN=local-test\nMODEL=m\nALLOWED_HOSTS=127.0.0.1\n" % port)

    @classmethod
    def tearDownClass(cls):
        cls.gw.close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def launch(self, engine=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CC_FREE_")}
        env["CC_FREE_HOME"] = os.path.join(self.root, "home")
        if engine is not None:
            env["CC_FREE_ENGINE"] = engine
        if os.name == "nt":
            argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(self.root, "cc-free.ps1")]
        else:
            argv = [sys.executable, "-I", "-X", "utf8", os.path.join(self.root, "cc-free.py")]
        r = subprocess.run(argv + ["--hello"], capture_output=True, text=True, env=env, timeout=60)
        return (r.stdout + r.stderr).strip()

    def test_which_engine_starts(self):
        e = Engines(self.root)
        self.assertIn("the engine is not installed", self.launch())
        fake_engine(os.path.join(self.root, "app"), "2.1.328")
        self.assertIn("ENGINE=2.1.328 --hello", self.launch(), "no engines\\ yet: the original install")
        self.assertEqual(e.migrate_legacy()["moved"], True)
        fake_engine(e.path("2.1.332"), "2.1.332")
        out = self.launch()
        self.assertIn("ENGINE=2.1.328 --hello", out)
        self.assertIn("engine = 2.1.328", out)
        self.assertIn("ENGINE=2.1.332 --hello", self.launch("2.1.332"), "the check picks the version it checks")
        e.activate("2.1.332")
        self.assertIn("ENGINE=2.1.332 --hello", self.launch())
        self.assertIn("the engine version is not valid", self.launch("..\\app"))
        self.assertIn("the engine version is not valid", self.launch("../app"))
        self.assertIn("the engine is not installed", self.launch("3.0.0"))

    def test_egress_guard(self):
        fake_engine(Engines(self.root).path("2.1.400"), "2.1.400")
        out = self.launch("2.1.400")
        self.assertIn("PROXY=http://127.0.0.1:4567", out, "the engine's internet traffic goes through the guard")
        self.assertIn("ENGINE=2.1.400 --hello", out)
        self.write_env(9)                                   # nothing listens there: no guard, no engine
        try:
            out = self.launch("2.1.400")
        finally:
            self.write_env(self.gw.port)
        self.assertIn("egress guard does not answer", out)
        self.assertNotIn("ENGINE=", out)


class Api(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        e = Engines(self.env.root)
        for v in ("1.0.1", "1.0.2"):
            fake_engine(e.path(v), v)
        e.activate("1.0.1")

    def tearDown(self):
        self.env.close()

    def test_engine_routes(self):
        st, js = self.api.get("/api/engine")
        self.assertEqual((st, js["active"], [i["version"] for i in js["installed"]], js["job"]), (200, "1.0.1", ["1.0.1", "1.0.2"], None))
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.2"})
        self.assertEqual((st, js["error"]["code"]), (409, "unchecked"), "never to a version that was not checked")
        self.assertEqual(self.api.get("/api/engine/report?version=1.0.2")[0], 404)
        self.assertEqual(self.api.req("POST", "/api/engine/switch", {"version": "1.0.2", "force": True}, csrf=False)[0], 403)
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.2", "force": True})
        self.assertEqual((st, js["active"], js["previous"]), (200, "1.0.2", "1.0.1"))
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.1"})
        self.assertEqual((st, js["active"]), (200, "1.0.1"), "going back to the previous one needs no check")
        st, js = self.api.post("/api/engine/rollback", {})
        self.assertEqual((st, js["active"]), (200, "1.0.2"))
        st, js = self.api.post("/api/engine/upgrade", {"version": "x"})
        self.assertEqual((st, js["error"]["code"]), (400, "bad_version"))


if __name__ == "__main__":
    unittest.main()
