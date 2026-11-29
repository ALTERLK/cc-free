"""Engine upgrades, second round (DESIGN 9r): the trial with automatic return, skipping versions, the once-a-day look at
npm, switching with paused features, the automatic switch after a clean check, re-running only the failed steps, sorting
the differences, the network step, the fix brief, unknown requests from the engine, a conversation on another version.
Offline: a fake npm, fake checks, the mock engine."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from support import RUN, Collector, Env, ServerEnv, is_, until  # noqa: E402
from test_engines import fake_engine, make_npm  # noqa: E402
from ccgui import compat  # noqa: E402
from ccgui import enginecheck as ec  # noqa: E402
from ccgui.engines import EngineError, Engines, Job  # noqa: E402
from ccgui.netwatch import Watch, outside_rows  # noqa: E402

# the 15 real differences between 2.1.328 and 2.1.332 (engines\checks\2.1.332\report.json, 2026-11-28)
REAL_332 = {
    "g5_permissions.json": ["q1.read_out.asks[*].other_keys: 少了 server_policy_ask_only",
                            "q2.e_add_directory.asks[*].other_keys: 少了 server_policy_ask_only"],
    "g7_effort.json": ["q28_initialize_keys: 多了 sandbox_enabled", "q28_system_init.sandbox_enabled: 新版本多出来的",
                       "q28_system_init.served_by_anthropic: 新版本多出来的"],
    "init.json": ["keys: 多了 sandbox_enabled", "other.sandbox_enabled: 新版本多出来的"],
    "jsonl.json": ["keys_by_type.api-request: 多了 echoWireToolInputs、thread", "keys_by_type.user: 多了 rowSource、sentAtMs"],
}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))


def fake_check(verdict="pass", pauses=(), calls=None, step="g0_probe"):
    def cmd(v, baseline, out, rerun=False):
        if calls is not None:
            calls.append((v, baseline, rerun))
        rep = {"version": v, "baseline": baseline, "started": time.time(), "finished": time.time(), "total": 1,
               "current": None, "steps": [{"id": step, "label": "x", "status": "fail" if verdict in ("fail", "partial") else "ok"}],
               "missing_flags": [], "diffs": {}, "verdict": verdict, "summary": "fake " + verdict, "pauses": list(pauses)}
        code = ("import json, os; os.makedirs(r'%s', exist_ok=True); json.dump(%r, open(r'%s', 'w'))"
                % (os.path.join(out, "results"), rep, os.path.join(out, "report.json")))
        return [sys.executable, "-I", "-c", code]
    return cmd


def write_report(e, v, verdict, pauses=()):
    d = os.path.join(e.checks, v)
    os.makedirs(os.path.join(d, "results"), exist_ok=True)
    with open(os.path.join(d, "report.json"), "w", encoding="utf-8") as f:
        json.dump({"version": v, "finished": time.time(), "verdict": verdict, "summary": "s " + verdict,
                   "steps": [], "pauses": list(pauses)}, f)


class Trial(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="up2-", dir=RUN)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.e = Engines(self.root, npm=make_npm(self.root))
        for v in ("1.0.1", "1.0.2"):
            fake_engine(self.e.path(v), v)
        self.e.activate("1.0.1")

    def test_three_good_starts_end_the_trial(self):
        st = self.e.activate("1.0.2")
        self.assertEqual((st["trial"]["version"], st["trial"]["starts"]), ("1.0.2", 0), "a version switched to is on trial")
        self.assertIsNone(self.e.record_start("1.0.1", False), "only the version on trial counts")
        for _ in range(2):
            self.assertIsNone(self.e.record_start("1.0.2", True))
        self.assertEqual(self.e.state()["trial"]["starts"], 2)
        self.e.record_start("1.0.2", True)
        self.assertIsNone(self.e.state()["trial"], "three good starts: the trial is over")
        self.assertEqual(self.e.active(), "1.0.2")

    def test_two_failed_starts_go_back(self):
        self.e.activate("1.0.2")
        self.assertIsNone(self.e.record_start("1.0.2", False))
        self.e.record_start("1.0.2", True)                      # a good start in between: the count starts again
        self.assertIsNone(self.e.record_start("1.0.2", False))
        text = self.e.record_start("1.0.2", False)
        self.assertIn("已自动退回 1.0.1", text)
        st = self.e.state()
        self.assertEqual((st["active"], st["previous"], st["trial"]), ("1.0.1", "1.0.2", None))
        self.assertIn("1.0.2", self.e.prefs()["bad"], "marked not recommended")
        self.assertIsNone(self.e.record_start("1.0.2", False), "nothing more happens")
        self.assertIn("1.0.2", self.e.installed(), "a not-recommended version is kept (for a look, or a later go)")

    def test_going_back_is_no_trial(self):
        self.e.activate("1.0.2")
        self.assertIsNone(self.e.rollback()["trial"])
        self.assertIsNone(self.e.activate("1.0.2")["trial"], "the previous version: going back, no trial")

    def test_paused_features(self):
        st = self.e.activate("1.0.2", paused=["branches", "effort"])
        self.assertEqual(st["paused"], ["branches", "effort"])
        self.assertEqual(self.e.activate("1.0.1")["paused"], [], "another version: nothing paused")


class Hints(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="up2-", dir=RUN)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.calls = []
        npm = make_npm(self.root)
        self.e = Engines(self.root, npm=npm)
        fake_engine(self.e.path("1.0.2"), "1.0.2")
        self.e.activate("1.0.2")

    def test_daily_look_skip_and_off(self):
        self.assertEqual(self.e.daily_check(now=1000.0), "1.0.4", "npm's latest (fake npm) is newer")
        stamp = self.e.prefs()["last_check"]
        self.assertEqual(self.e.daily_check(now=1000.0 + 3600), "1.0.4")
        self.assertEqual(self.e.prefs()["last_check"], stamp, "at most once a day")
        self.e.skip("1.0.4")
        self.assertIsNone(self.e.update_hint(), "a skipped version is not offered")
        self.e.skip("1.0.4", on=False)
        self.assertEqual(self.e.update_hint(), "1.0.4")
        self.e.mark_bad("1.0.4", "x")
        self.assertIsNone(self.e.update_hint(), "nor one marked not recommended")
        self.e.set_auto_check(False)
        self.e.daily_check(now=1000.0 + 3 * 86400)
        self.assertEqual(self.e.prefs()["last_check"], stamp, "turned off: npm is not asked")


class AutoSwitch(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="up2-", dir=RUN)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.e = Engines(self.root, npm=make_npm(self.root))
        fake_engine(self.e.path("1.0.2"), "1.0.2")
        self.e.activate("1.0.2")

    def run_job(self, job, kind, v, auto=False):
        job.start(kind, v, auto=auto)
        self.assertTrue(until(lambda: not job.busy(), 60))
        return job.view()

    def test_a_clean_check_switches_by_itself(self):
        s = self.run_job(Job(self.e, check_cmd=fake_check("pass")), "upgrade", "1.0.4", auto=True)
        self.assertEqual((s["verdict"], s["switched"]), ("pass", True), s)
        st = self.e.state()
        self.assertEqual((st["active"], st["previous"], st["trial"]["version"]), ("1.0.4", "1.0.2", "1.0.4"))

    def test_anything_else_waits_for_you(self):
        for verdict, v in (("diffs", "1.0.3"), ("partial", "1.0.4")):
            s = self.run_job(Job(self.e, check_cmd=fake_check(verdict)), "upgrade", v, auto=True)
            self.assertEqual((s["verdict"], s["switched"]), (verdict, False))
            self.assertEqual(self.e.active(), "1.0.2")

    def test_recheck_runs_only_the_failed_steps(self):
        fake_engine(self.e.path("1.0.3"), "1.0.3")
        calls = []
        job = Job(self.e, check_cmd=fake_check("partial", calls=calls))
        with self.assertRaises(EngineError) as cm:
            job.start("recheck", "1.0.3")
        self.assertEqual(cm.exception.code, "no_report", "a recheck needs a check first")
        self.run_job(job, "check", "1.0.3")
        marker = os.path.join(self.e.checks, "1.0.3", "logs-kept")
        os.makedirs(marker)
        self.run_job(job, "recheck", "1.0.3")
        self.assertEqual(calls[-1], ("1.0.3", "1.0.2", True))
        self.assertTrue(os.path.isdir(marker), "a recheck keeps the earlier results")


class SwitchRules(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        self.e = self.env.app.engines
        for v in ("1.0.1", "1.0.2", "1.0.3", "1.0.4"):
            fake_engine(self.e.path(v), v)
        self.e.activate("1.0.1")

    def tearDown(self):
        self.env.close()

    def test_rules(self):
        write_report(self.e, "1.0.2", "fail")
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.2", "force": True})
        self.assertEqual((st, js["error"]["code"]), (409, "check_failed"), "a core failure is never switched to")
        write_report(self.e, "1.0.3", "partial", pauses=["branches"])
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.3"})
        self.assertEqual((st, js["error"]["code"]), (409, "partial"))
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.3", "degrade": True})
        self.assertEqual((st, js["active"], js["paused"]), (200, "1.0.3", [{"id": "branches", "label": "编辑重问、重试、版本箭头、分叉、回到这里"}]))
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.1"})
        self.assertEqual((st, js["active"], js["paused"]), (200, "1.0.1", []), "back: nothing paused")
        write_report(self.e, "1.0.4", "diffs")
        st, js = self.api.post("/api/engine/switch", {"version": "1.0.4"})
        self.assertEqual((st, js["active"], js["trial"]["version"]), (200, "1.0.4", "1.0.4"))

    def test_skip_prefs_and_brief(self):
        st, js = self.api.post("/api/engine/skip", {"version": "1.0.9"})
        self.assertEqual((st, js["prefs"]["skip"]), (200, ["1.0.9"]))
        st, js = self.api.post("/api/engine/unskip", {"version": "1.0.9"})
        self.assertEqual(js["prefs"]["skip"], [])
        st, js = self.api.post("/api/engine/prefs", {"auto_check": False})
        self.assertFalse(js["prefs"]["auto_check"])
        write_report(self.e, "1.0.2", "partial")
        self.assertEqual(self.api.get("/api/engine/brief?version=1.0.2")[0], 404)
        with open(os.path.join(self.e.checks, "1.0.2", "fix-brief.md"), "w", encoding="utf-8") as f:
            f.write("# brief")
        st, js = self.api.get("/api/engine/brief?version=1.0.2")
        self.assertEqual((st, js["text"]), (200, "# brief"))


class Sorting(unittest.TestCase):
    def test_the_real_332_differences_do_not_matter(self):
        kinds = ec.classify(REAL_332, ec.code_texts(ROOT))
        self.assertEqual((len(kinds["added"]), len(kinds["unused"]), kinds["used"], kinds["changed"]), (7, 2, [], []))
        steps = [{"id": "g0_probe", "label": "x", "status": "ok"}]
        v, s = ec.verdict(steps, REAL_332, [], kinds=kinds)
        self.assertEqual(v, "pass", s)
        self.assertIn("9 处不同都不影响 cc-free", s)
        news = [b["what"] for b in ec.brings({"added": ["--new-flag"]}, kinds)]
        self.assertIn("新参数 --new-flag", news)
        self.assertTrue(any("sandbox_enabled" in n for n in news))

    def test_used_and_changed_need_a_look(self):
        texts = {"gui/backend/ccgui/x.py": "if ev.get('permission_suggestions'):"}
        kinds = ec.classify({"a.json": ["q.asks[*].keys: 少了 permission_suggestions", "q.status: success -> error",
                                        "q.gone_field: 旧版本有、新版本没有"]}, texts)
        self.assertEqual([r["where"] for r in kinds["used"]], [["gui/backend/ccgui/x.py"]])
        self.assertEqual(len(kinds["changed"]), 1)
        self.assertEqual(len(kinds["unused"]), 1, "a field cc-free never names")
        self.assertEqual(ec.verdict([], {}, [], kinds=kinds)[0], "diffs")

    def test_levels(self):
        part = [{"id": "g6_probe", "label": "分支", "status": "fail"}, {"id": "g0_probe", "label": "x", "status": "ok"}]
        v, s = ec.verdict(part, {}, [])
        self.assertEqual(v, "partial")
        self.assertIn("编辑重问", s)
        core = part + [{"id": "g5_probe", "label": "权限", "status": "fail"}]
        self.assertEqual(ec.verdict(core, {}, [])[0], "fail")
        self.assertEqual(ec.verdict([{"id": "network", "label": "n", "status": "fail"}], {}, [])[0], "fail")
        self.assertEqual(ec.pauses("g6_probe"), "branches")
        for sid, (lev, _cov, cap) in ec.FEATURES.items():
            self.assertIn(lev, ("core", "partial"), sid)
            if cap:
                from ccgui.capabilities import FEATURES
                self.assertIn(cap, FEATURES, sid)
        listed = {p[0] for p in ec.PROBES} | {"flags", "help_dump", ec.E2E[0], ec.NETWORK[0]}
        self.assertEqual(set(ec.FEATURES), listed, "every step says what it covers")

    def test_flaky_and_fault(self):
        steps = [{"id": "g4_probe", "label": "x", "status": "ok", "flaky": True}]
        self.assertIn("偶发", ec.verdict(steps, {}, [])[1])
        self.assertEqual(ec.fault_of("panic: runtime error\nbun has crashed"), "engine")
        self.assertEqual(ec.fault_of("AssertionError: 'x' != 'y'"), "adapt")

    def test_network_step(self):
        self.assertEqual(ec.network_step([{"host": "127.0.0.1", "verdict": "passed"}], {})[0], "ok")
        st, detail, facts = ec.network_step([{"host": "api.anthropic.com", "verdict": "refused"},
                                             {"host": "github.com", "verdict": "passed"}], {"1.2.3.4:443": {}})
        self.assertEqual(st, "fail")
        for word in ("api.anthropic.com", "github.com", "1.2.3.4:443"):
            self.assertIn(word, detail)
        st, detail, _ = ec.network_step([{"host": "registry.npmmirror.com", "verdict": "passed"}], {})
        self.assertEqual(st, "ok")                       # a command the probe ran (npm), not the engine itself
        self.assertIn("registry.npmmirror.com", detail)

    def test_fix_brief(self):
        d = tempfile.mkdtemp(prefix="brief-", dir=RUN)
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "g6_probe.log"), "w", encoding="utf-8") as f:
            f.write("line\nAssertionError: fork point moved\n")
        rep = {"version": "2.1.400", "baseline": "2.1.332", "verdict": "partial", "summary": "s",
               "steps": [{"id": "g6_probe", "label": "分支", "status": "fail", "detail": "FAIL: test_x", "fault": "adapt"}],
               "diff_kinds": {"used": [{"file": "a.json", "diff": "x: 少了 y", "where": ["ccgui/session.py"]}], "changed": []},
               "help": {"added": ["--new"], "removed": []}}
        text = ec.fix_brief(rep, d, "https://example.invalid/changelog")
        for want in ("2.1.400", "fork point moved", "编辑重问", "ccgui/session.py", "--new", "compat.py", "两个版本都要检查通过"):
            self.assertIn(want, text)


class Netwatch(unittest.TestCase):
    TEXT = ("  TCP    127.0.0.1:50000    127.0.0.1:4010     ESTABLISHED     100\n"
            "  TCP    192.168.1.5:50001  34.36.57.103:443   ESTABLISHED     100\n"
            "  TCP    192.168.1.5:50002  20.1.2.3:443       ESTABLISHED     200\n"
            "  TCP    0.0.0.0:4010       0.0.0.0:0          LISTENING       100\n"
            "  TCP    [::1]:50003        [::1]:4010         ESTABLISHED     100\n")

    def test_rows(self):
        self.assertEqual(outside_rows(self.TEXT), [("34.36.57.103:443", "ESTABLISHED", 100), ("20.1.2.3:443", "ESTABLISHED", 200)])

    def test_only_the_engines_processes(self):
        folder = os.path.join(RUN, "eng-x", "1.0.0")
        progs = {100: os.path.join(folder, "node_modules", "claude.exe"), 200: r"C:\other\claude.exe"}
        w = Watch(folder, sample=lambda: self.TEXT, image=progs.get)
        w.once()
        self.assertEqual(list(w.seen), ["34.36.57.103:443"], "a claude.exe elsewhere (the user's own) is not this engine")


class UnknownRequests(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def tearDown(self):
        self.env.close()

    def test_answered_with_an_error_at_once(self):
        s = self.env.manager.create()
        c = Collector(s)
        try:
            c.wait(is_("state", state="idle"))
            start = c.mark()
            s.send_message("[[strange]]")
            c.wait(is_("done"), 20, start=start)
            self.assertEqual([e["text"] for e in c.of("text", start)][-1], "strange: error",
                             "the engine gets an answer instead of waiting for ever")
            self.assertIn(("控制请求", "mock_new_kind"), [(x["kind"], x["name"]) for x in compat.seen()])
        finally:
            c.close()


class PinnedEngine(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.e = Engines(self.env.root)
        for v in ("1.0.1", "1.0.2"):
            fake_engine(self.e.path(v), v)
        self.e.activate("1.0.1")
        self.e.activate("1.0.2")                  # 1.0.2 on trial
        self.env.manager.engines = self.e

    def tearDown(self):
        self.env.close()

    def test_a_conversation_on_another_version(self):
        s = self.env.manager.create(engine="1.0.1")
        c = Collector(s)
        try:
            c.wait(is_("state", state="idle"))
            self.assertEqual(s.engine.env.get("CC_FREE_ENGINE"), "1.0.1")
            self.assertEqual(self.e.state()["trial"]["starts"], 0, "a pinned conversation does not count for the trial")
        finally:
            c.close()
        s2 = self.env.manager.create()
        c2 = Collector(s2)
        try:
            c2.wait(is_("state", state="idle"))
            self.assertNotIn("CC_FREE_ENGINE", s2.engine.env)
            self.assertTrue(until(lambda: (self.e.state()["trial"] or {}).get("starts") == 1, 10),
                            "a start on the version in use counts")
        finally:
            c2.close()
        from ccgui.session import SessionError
        with self.assertRaises(SessionError) as cm:
            self.env.manager.create(engine="9.9.9")
        self.assertEqual(cm.exception.code, "bad_engine")


if __name__ == "__main__":
    unittest.main()
