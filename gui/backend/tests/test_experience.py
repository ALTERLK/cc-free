"""DESIGN 9u: memory delivered with each message (recall.py), the experience pack and learned rules (experience.py), the
finish check, compaction notes, the history tools (selftools.py), user-level memory - against fake models and the
scripted engine. Free: no gateway, no API."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import RUN, Collector, Env, is_, until  # noqa: E402
from test_memory import FakeModel, note, write_transcript  # noqa: E402
from ccgui import experience as E  # noqa: E402
from ccgui import memory as M  # noqa: E402
from ccgui import policy as P  # noqa: E402
from ccgui import recall as R  # noqa: E402
from ccgui import selftools as ST  # noqa: E402

KEY = "sk-abcdefghijklmnop1234567890"


def project_folder(cwd):                      # the engine's (and the mock's) folder name for a project
    return "".join("-" if c in ":\\/ " else c for c in cwd)


def tool(name, **inp):
    return "[[tool: %s|%s]]" % (name, json.dumps(inp))


def tools(*calls):
    """calls: (name, input dict) -> one mock message running them in order."""
    return "[[tools: %s]]" % " ;; ".join("%s|%s" % (n, json.dumps(i)) for n, i in calls)


SEED_MARK = "python -X utf8" if os.name == "nt" else "python3 -m pip"   # a line only this system's pack has


class Recall(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="rc-", dir=RUN)
        self.proj = M.Folder(os.path.join(self.dir, "proj", "memory"))
        self.user = M.Folder(os.path.join(self.dir, "user", "memory"))
        self.folders = [("project", self.proj.path), ("user", self.user.path)]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_terms(self):
        t = R.terms("帮我看看 deploy.ps1 为什么部署失败 and the docker build")
        self.assertIn("部署", t)
        self.assertIn("file:deploy.ps1", t)
        self.assertIn("docker", t)
        self.assertNotIn("帮我", t, "common words do not count")
        self.assertNotIn("the", t)

    def test_the_fitting_note_comes_once_and_unrelated_ones_never(self):
        self.proj.write([note("deploy-docker", "部署只用 Docker，镜像名 bluewhale/main", typ="project", desc="部署方式：Docker"),
                         note("python-style", "缩进 4 个空格", typ="feedback", desc="Python 代码风格")])
        got = R.pick("部署又失败了，看看 docker 日志", self.folders)
        self.assertEqual([n["name"] for n in got], ["deploy-docker"])
        self.assertEqual(got[0]["label"], "project")
        again = R.pick("部署又失败了，看看 docker 日志", self.folders, delivered={got[0]["key"]})
        self.assertEqual(again, [], "a note is delivered once per conversation")
        self.assertEqual(R.pick("今天天气怎么样", self.folders), [])

    def test_the_first_message_brings_the_users_own_preferences(self):
        self.user.write([note("reply-chinese", "所有回答用中文", typ="user", desc="用中文回答"),
                         note("some-ref", "看板地址", typ="reference", desc="看板")])
        self.assertEqual([n["name"] for n in R.pick("fix the build", self.folders, first=True)], ["reply-chinese"])
        self.assertEqual(R.pick("fix the build", self.folders, first=False), [])

    def test_budget_count_and_secrets(self):
        self.proj.write([note("n%d" % i, ("docker 部署 " * 200) + str(i), typ="project", desc="docker 部署 %d" % i)
                         for i in range(8)])
        got = R.pick("docker 部署", self.folders, budget=3000)
        self.assertTrue(1 <= len(got) <= 2, len(got))
        self.assertLessEqual(len(R.pick("docker 部署", self.folders, budget=10 ** 6)), R.MAX_NOTES)
        text = R.render([dict(note("k", "token " + KEY, desc="d"), label="user", key="user:k.md")])
        self.assertNotIn(KEY, text)
        self.assertIn("about the user", text)
        base = os.path.join(r"E:\c" if os.name == "nt" else "/c", "projects", "E--p")
        self.assertEqual(R.memory_dir_of(os.path.join(base, "abc.jsonl")), os.path.join(base, "memory"))


class Rules(unittest.TestCase):
    def setUp(self):
        self.env = Env(experience=True)
        self.exp = E.Experience(self.env.cfg, self.env.manager.history, complete=FakeModel(), default_profile=lambda: "normal")
        self.exp.settle = 0

    def tearDown(self):
        self.exp.stop()
        self.env.close()

    def test_the_system_text_has_the_seed_the_family_hint_and_general_rules(self):
        t = self.exp.system_text("deepseek-v4.1-flash")
        self.assertIn(SEED_MARK, t)
        self.assertIn("(DeepSeek)", t)
        self.assertNotIn("(GLM)", self.exp.system_text("qwen3-coder"))
        self.assertLess(len(E.SEED), 6000, "the seed stays small (about 1.5k tokens)")
        for plat in ("windows", "macos", "linux"):
            self.assertLess(len(E.seed_for(plat)), 6000, plat)
            self.assertIn("Read a file before editing it", E.seed_for(plat))
        self.assertIn("Git Bash", E.seed_for("windows"))
        mac = E.seed_for("macos")
        self.assertIn("zsh", mac)
        self.assertIn("python3", mac)
        self.assertNotIn("Git Bash", mac)
        self.assertEqual(E.SEED, E.seed_for(E.PLATFORM), "this machine's pack is the one sent")
        self.exp.add_rule({"do": "提交信息用中文写"})
        self.exp.add_rule({"do": "先跑 lint 再提交", "when": {"tools": ["Bash"]}})
        self.exp.add_rule({"do": "候选的规则不送", "status": "candidate"}, status="candidate")
        t = self.exp.system_text("x")
        self.assertIn("提交信息用中文写", t)
        self.assertNotIn("先跑 lint", t, "a rule with triggers comes when it fits, not always")
        self.assertNotIn("候选的规则不送", t)
        self.exp.set_settings({"seed": False})
        t = self.exp.system_text("deepseek")
        self.assertNotIn(SEED_MARK, t)
        self.assertIn("提交信息用中文写", t)

    def test_triggers_hits_and_exclusion(self):
        a = self.exp.add_rule({"do": "改 .ps1 前先看编码", "when": {"paths": ["*.ps1"]}})
        b = self.exp.add_rule({"do": "装包用 -i 镜像", "when": {"keywords": ["pip install"], "tools": []}})
        self.assertEqual([r["id"] for r in self.exp.matching("edit E:\\x\\run.ps1")], [a["id"]])
        self.assertEqual([r["id"] for r in self.exp.matching("请 pip install requests")], [b["id"]])
        self.assertEqual(self.exp.matching("请 pip install requests", exclude={b["id"]}), [])
        self.assertEqual(self.exp.matching("nothing here"), [])
        hits = {r["id"]: r["hits"] for r in self.exp.view()["rules"]}
        self.assertEqual(hits, {a["id"]: 1, b["id"]: 1})

    def test_rules_are_checked(self):
        self.assertIsNone(E.clean_rule({"do": "短"}))
        self.assertIsNone(E.clean_rule({"do": "用这个 key: " + KEY}))
        self.assertIsNone(self.exp.add_rule({"do": "x"}))
        r = E.clean_rule({"do": "  一定   先读文件 ", "when": {"keywords": ["a", "a", "b"], "bogus": 1}})
        self.assertEqual((r["do"], r["when"]["keywords"]), ("一定 先读文件", ["a", "b"]))

    def test_edit_adopt_delete_export_import(self):
        r = self.exp.add_rule({"do": "删除之前先做备份"}, status="candidate")
        self.assertEqual(self.exp.update_rule(r["id"], {"status": "active"}), {"ok": True})
        v = self.exp.view()["rules"][0]
        self.assertEqual((v["status"], v["adopted"], v["always"]), ("active", True, True))
        self.assertFalse(self.exp.update_rule(r["id"], {"do": "x"})["ok"])
        self.exp.update_rule(r["id"], {"do": "删之前先备份", "when": {"tools": ["Bash"]}})
        v = self.exp.view()["rules"][0]
        self.assertEqual((v["do"], v["always"]), ("删之前先备份", False))
        out = self.exp.export()
        self.assertEqual(self.exp.update_rule(r["id"], {"delete": True}), {"ok": True})
        self.assertEqual(self.exp.view()["rules"], [])
        self.assertEqual(self.exp.import_rules(out + [{"do": "k " + KEY}, "junk"]), {"ok": True, "added": 1})
        self.assertEqual(self.exp.view()["rules"][0]["source"], "import")
        again = E.Experience(self.env.cfg, self.env.manager.history, complete=FakeModel())
        self.assertEqual(len(again.view()["rules"]), 1, "kept across restarts")
        again.stop()


class Learning(unittest.TestCase):
    def setUp(self):
        self.env = Env(experience=True)
        self.sid = "11111111-2222-4333-8444-555555555555"
        self.tpath = os.path.join(self.env.home, "projects", "E--work", self.sid + ".jsonl")

    def tearDown(self):
        self.exp.stop()
        self.env.close()

    def make(self, model):
        self.model = model
        self.exp = E.Experience(self.env.cfg, self.env.manager.history, complete=model, default_profile=lambda: "normal")
        self.exp.settle = 0
        return self.exp

    def test_a_correction_becomes_a_candidate_and_a_repeat_makes_it_active(self):
        write_transcript(self.tpath, [("在 bash 里写 E:\\work 路径", "cd E:\\work 失败"), ("不对，路径要用正斜杠", "好的 E:/work")])
        rule = {"when": {"tools": ["Bash"], "keywords": []}, "do": "Bash 里的 Windows 路径用正斜杠", "why": "反斜杠会被吃掉"}
        self.make(FakeModel({"rules": [rule]}, {"rules": [{"same_as": "__ID__"}]}))
        self.assertTrue(self.exp.turn_ended(self.sid, {"correction": "不对，路径要用正斜杠"}))
        self.assertTrue(self.exp.wait_idle())
        c = self.model.calls[0]
        self.assertEqual((c["profile"], c["purpose"]), ("normal", "experience"))
        self.assertIn("The user corrected the assistant: 不对", c["user"])
        self.assertIn("USER: 不对，路径要用正斜杠", c["user"])
        r = self.exp.view()["rules"][0]
        self.assertEqual((r["status"], r["count"], r["source"]), ("candidate", 1, "learned"))
        self.assertEqual(self.exp.matching("Bash", tool="Bash"), [], "a candidate is not delivered")
        # the same lesson again (the next part of the conversation)
        self.model.answers = [{"rules": [{"same_as": r["id"]}]}]
        write_transcript(self.tpath, [("又用了反斜杠", "改")])
        with open(self.tpath, encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh]
        rows[4]["parentUuid"] = rows[3]["uuid"]
        with open(self.tpath, "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows))
        self.exp.turn_ended(self.sid, {"correction": "又用了反斜杠"})
        self.assertTrue(self.exp.wait_idle())
        self.assertIn(r["id"], self.model.calls[1]["user"], "the model sees the existing rules")
        self.assertNotIn("在 bash 里写", self.model.calls[1]["user"], "only the new part is sent")
        r = self.exp.view()["rules"][0]
        self.assertEqual((r["status"], r["count"]), ("active", 2))
        self.assertEqual(len(self.exp.matching("x", tool="Bash")), 1)
        self.assertEqual(self.exp.view()["log"][0]["repeated"], ["Bash 里的 Windows 路径用正斜杠"])

    def test_a_rule_written_out_again_counts_as_a_repeat(self):
        write_transcript(self.tpath, [("不对", "好")])
        rule = {"do": "Bash 里的 Windows 路径用正斜杠。", "when": {"tools": ["Bash"]}}
        self.make(FakeModel({"rules": [rule]}, {"rules": [dict(rule, do="bash 里的 windows 路径用正斜杠")]}))
        for _ in range(2):
            self.exp.turn_ended(self.sid, {"correction": "不对"})
            self.assertTrue(self.exp.wait_idle())
        rules = self.exp.view()["rules"]
        self.assertEqual([(r["status"], r["count"]) for r in rules], [("active", 2)])

    def test_switched_off_no_signal_bad_answers_and_secrets(self):
        self.make(FakeModel({"ok": False, "status": 503, "error": "down"}))
        self.assertFalse(self.exp.turn_ended(self.sid, {}))
        write_transcript(self.tpath, [("key 是 " + KEY + " 不对", "好")])
        self.exp.turn_ended(self.sid, {"correction": "不对"})
        self.assertTrue(self.exp.wait_idle())
        self.assertIn("down", self.exp.view()["log"][0]["error"])
        self.assertNotIn(KEY, self.model.calls[0]["user"])
        self.model.answers = [{"rules": [{"do": "用 " + KEY}, {"do": "ok"}, "junk"]}]
        write_transcript(self.tpath, [("不对", "好")])
        self.exp.turn_ended(self.sid, {"correction": "不对"})
        self.assertTrue(self.exp.wait_idle())
        self.assertEqual(self.exp.view()["rules"], [])
        self.exp.set_settings({"learn": False})
        self.assertFalse(self.exp.turn_ended(self.sid, {"correction": "不对"}))


class FakeHistory:
    def __init__(self, rows):
        self.rows = rows

    def list(self, q):
        return [r for r in self.rows if q.lower() in r["title"].lower()]

    def tree(self, sid):
        return None, None

    def meta(self, sid):
        return None


class SelfTools(unittest.TestCase):
    def rpc(self, method, params=None, mid=1, hist=None, me="me"):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if mid is not None:
            msg["id"] = mid
        return ST.handle(msg, hist or FakeHistory([]), me)

    def test_protocol(self):
        self.assertEqual(self.rpc("initialize")["result"]["serverInfo"]["name"], "ccfree")
        self.assertEqual([t["name"] for t in self.rpc("tools/list")["result"]["tools"]], ["search_history", "read_history"])
        self.assertEqual(self.rpc("notifications/initialized", mid=None), {"jsonrpc": "2.0", "result": {}})
        self.assertEqual(self.rpc("bogus")["error"]["code"], -32601)
        self.assertEqual(json.loads(ST.config_json()), {"mcpServers": {"ccfree": {"type": "sdk", "name": "ccfree"}}})

    def test_search_skips_this_conversation_and_blanks_keys(self):
        h = FakeHistory([{"id": "me", "title": "docker 部署"}, {"id": "a1", "title": "docker 部署脚本", "updated": 0,
                                                              "cwd": "E:\\p", "snippet": {"text": "用 " + KEY}}])
        r = self.rpc("tools/call", {"name": "search_history", "arguments": {"query": "docker"}}, hist=h)["result"]
        text = r["content"][0]["text"]
        self.assertIn("id: a1", text)
        self.assertNotIn("id: me", text)
        self.assertNotIn(KEY, text)
        r = self.rpc("tools/call", {"name": "search_history", "arguments": {"query": " "}}, hist=h)["result"]
        self.assertTrue(r["isError"])
        r = self.rpc("tools/call", {"name": "read_history", "arguments": {"id": "me"}}, hist=h)["result"]
        self.assertTrue(r["isError"])
        r = self.rpc("tools/call", {"name": "read_history", "arguments": {"id": "zz"}}, hist=h)["result"]
        self.assertIn("no conversation", r["content"][0]["text"])

    def test_a_broken_index_is_an_error_result_not_a_crash(self):
        class Broken(FakeHistory):
            def list(self, q):
                raise RuntimeError("x")
        r = self.rpc("tools/call", {"name": "search_history", "arguments": {"query": "a"}}, hist=Broken([]))["result"]
        self.assertTrue(r["isError"])

    def test_policy_allows_them(self):
        ctx = P.PolicyContext(RUN, RUN, RUN)
        for t in ("mcp__ccfree__search_history", "mcp__ccfree__read_history"):
            self.assertEqual(P.assess(t, {}, ctx).level, "safe")
        self.assertNotEqual(P.assess("mcp__ccfree__other", {}, ctx).level, "safe")


class UserMemory(unittest.TestCase):
    def test_scope_is_kept_and_user_notes_go_to_the_user_folder(self):
        items, _ = M.clean_items([dict(note("lang", "中文", typ="user"), scope="user"), note("p", "x", typ="project")])
        self.assertEqual([i["scope"] for i in items], ["user", "project"])
        env = Env()
        try:
            sid = "11111111-2222-4333-8444-555555555555"
            proj = os.path.join(env.home, "projects", "E--work")
            write_transcript(os.path.join(proj, sid + ".jsonl"), [("以后都用中文回答我；这个项目用 Docker", "好")])
            model = FakeModel({"save": [dict(note("reply-chinese", "用中文回答", typ="user"), scope="user"),
                                        dict(note("docker", "用 Docker 部署", typ="project"), scope="project")]})
            svc = M.MemoryService(env.cfg, env.manager.history, complete=model, default_profile=lambda: "normal")
            svc.settle = 0
            svc.notify = lambda *a: None
            try:
                svc.turn_ended(sid, os.path.join(proj, "memory") + "\\")
                self.assertTrue(svc.wait_idle())
            finally:
                svc.stop()
            self.assertIn("Existing memory about the user", model.calls[0]["user"])
            self.assertEqual([n["name"] for n in M.Folder(os.path.join(proj, "memory")).notes()], ["docker"])
            self.assertEqual([n["name"] for n in M.Folder(M.user_dir(env.home)).notes()], ["reply-chinese"])
        finally:
            env.close()


class InSession(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel({"rules": []})
        self.env = Env(experience=True, experience_complete=self.model)
        self.env.cfg.engine_env["MOCK_HOME"] = self.env.home
        self.env.manager.experience.settle = 0
        self.cols = []

    def tearDown(self):
        for c in self.cols:
            c.close()
        self.env.close()

    def new(self, mode="skip"):
        s = self.env.manager.create()
        c = Collector(s)
        self.cols.append(c)
        c.wait(is_("state", state="idle"))
        s.set_mode(mode, confirm=True)
        return s, c

    def turn(self, s, c, text):
        start = c.mark()
        s.send_message(text)
        _, done = c.wait(is_("done"), start=start)
        return start, done

    def hookctx(self, s, c):
        start, done = self.turn(s, c, "[[hookctx]]")
        return " ".join(e.get("text", "") for e in c.of("text", start)) + json.dumps(done, ensure_ascii=False)

    def test_the_engine_gets_the_pack_the_hooks_and_the_history_server(self):
        s, c = self.new()
        f = s._init_fields()
        self.assertIn(SEED_MARK, f["appendSystemPrompt"])
        self.assertEqual(sorted(f["hooks"]), ["PostToolUse", "PreCompact", "PreToolUse", "SessionStart", "Stop",
                                              "UserPromptSubmit"])
        self.assertEqual(f["sdkMcpServers"], ["ccfree"])
        a = s.engine.argv
        self.assertEqual(a[a.index("--allowedTools") + 1], "TaskCreate,TaskUpdate,TaskList,TaskGet,"
                         "mcp__ccfree__search_history,mcp__ccfree__read_history")
        i = s.engine.argv.index("--mcp-config")
        with open(s.engine.argv[i + 1], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["mcpServers"]["ccfree"]["type"], "sdk")

    def test_switched_off_only_the_injection_hook_remains(self):
        env = Env()
        try:
            s = env.manager.create()
            c = Collector(s)
            c.wait(is_("state", state="idle"))
            self.assertEqual(sorted(s._init_fields()), ["hooks"])
            self.assertEqual(sorted(s._init_fields()["hooks"]), ["PostToolUse"])
            self.assertNotIn("--mcp-config", s.engine.argv)
            c.close()
        finally:
            env.close()

    def test_memory_is_delivered_once_with_a_notice(self):
        s, c = self.new()
        mem = M.Folder(os.path.join(self.env.home, "projects", project_folder(s.cwd), "memory"))
        mem.write([note("deploy-docker", "部署只用 Docker，镜像名 bluewhale/main", typ="project", desc="部署方式：Docker")])
        M.Folder(M.user_dir(self.env.home)).write([note("reply-chinese", "回答用中文", typ="user", desc="用中文回答")])
        start, _ = self.turn(s, c, "部署的 docker 镜像叫什么")
        n = [e for e in c.of("notice", start) if e.get("context")]
        self.assertEqual(len(n), 1)
        self.assertIn("部署方式：Docker", n[0]["text"])
        self.assertIn("用中文回答", n[0]["text"], "the first message brings the user's preferences")
        self.turn(s, c, "docker 部署再说一遍")
        ctx = self.hookctx(s, c)
        self.assertEqual(ctx.count("bluewhale/main"), 1, "delivered once")
        self.assertIn("UserPromptSubmit: cc-free memory", ctx)

    def test_the_finish_check_asks_once_to_verify(self):
        s, c = self.new()
        start, done = self.turn(s, c, tool("Write", file_path="app.py", content="print(1)"))
        self.assertTrue(any("还没运行测试" in e.get("text", "") for e in c.of("notice", start)))
        self.assertIn("mock-continued", " ".join(e.get("text", "") for e in c.of("text", start)))
        start, done = self.turn(s, c, tools(("Write", {"file_path": "app.py", "content": "print(2)"}),
                                            ("Bash", {"command": "python -X utf8 app.py"})))
        self.assertFalse(any("还没运行测试" in e.get("text", "") for e in c.of("notice", start)), "it was run")
        start, done = self.turn(s, c, tool("Write", file_path="README.md", content="x"))
        self.assertFalse(any("还没运行测试" in e.get("text", "") for e in c.of("notice", start)), "a document")
        self.assertEqual(self.hookctx(s, c).count("STOP: Before you finish"), 1)
        self.env.manager.experience.set_settings({"finish_check": False})
        start, done = self.turn(s, c, tool("Write", file_path="b.py", content="x"))
        self.assertFalse(any("还没运行测试" in e.get("text", "") for e in c.of("notice", start)), "switched off")

    def test_compaction_keeps_the_notes(self):
        s, c = self.new()
        self.turn(s, c, "把 parser.py 改成支持 YAML " + tools(("Write", {"file_path": "parser.py", "content": "x"}),
                                                             ("Bash", {"command": "python -X utf8 parser.py"})))
        self.turn(s, c, "/compact")
        ctx = self.hookctx(s, c)
        self.assertIn("SessionStart: cc-free session notes", ctx)
        self.assertIn("把 parser.py 改成支持 YAML", ctx)
        self.assertIn("parser.py", ctx.split("Files changed in this conversation:")[1])
        self.assertNotIn("- /compact", ctx, "a slash command is not something the user asked for")

    def test_the_history_tools_answer_through_the_engine(self):
        s, c = self.new()
        old, oc = self.new()
        self.turn(old, oc, "关于 zebrafish 的旧对话")
        until(lambda: any(r["id"] == old.id for r in self.env.manager.history.list("zebrafish")), 10)
        start, _ = self.turn(s, c, tool("mcp__ccfree__search_history", query="zebrafish"))
        res = c.of("tool_result", start)[0]
        self.assertTrue(res["ok"])
        self.assertIn("id: %s" % old.id, res["out"]["text"])

    def test_a_correction_reaches_the_learner(self):
        self.model.answers = [{"rules": [{"when": {"tools": ["Bash"]}, "do": "Bash 里的路径用正斜杠", "why": "x"}]}]
        s, c = self.new()
        self.turn(s, c, "calc 的结果不对，帮我修")
        self.assertTrue(self.env.manager.experience.wait_idle())
        self.assertEqual(self.model.calls, [], "a first message is a bug report, not a correction")
        self.turn(s, c, "不对，路径要用正斜杠")
        self.assertTrue(self.env.manager.experience.wait_idle())
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.env.manager.experience.view()["rules"][0]["status"], "candidate")
        r = self.env.manager.experience.view()["rules"][0]
        self.env.manager.experience.update_rule(r["id"], {"status": "active"})
        start, _ = self.turn(s, c, tool("Bash", command="ls"))
        self.assertIn("PreToolUse: cc-free experience for this step", self.hookctx(s, c))


if __name__ == "__main__":
    unittest.main()
