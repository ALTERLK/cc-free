"""DESIGN 9v: prompt help (enhance.py) - the ✨ rewrite with a fake model, the context for vague messages through the
scripted engine, and the /api/prompt routes. Free: no gateway, no API."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import RUN, Collector, Env, ServerEnv, is_  # noqa: E402
from test_memory import FakeModel, note, write_transcript  # noqa: E402
from ccgui import enhance as EN  # noqa: E402
from ccgui import memory as M  # noqa: E402

KEY = "sk-abcdefghijklmnop1234567890"


def tools(*calls):
    return "[[tools: %s]]" % " ;; ".join("%s|%s" % (n, json.dumps(i)) for n, i in calls)


def make_project(base):
    for rel, text in (("calc.py", "def add(a, b): return a - b"), ("test_calc.py", "x"), ("README.md", "x"),
                      ("src/app/main.py", "x"), ("src/app/deep/too_deep.py", "x"), ("node_modules/lib/x.js", "x"),
                      (".git/HEAD", "x"), (".env", "SECRET=1"), ("endpoint.env", "x"), ("keys/a.key", "x")):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)


class Parts(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="en-", dir=RUN)
        make_project(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_vague(self):
        for t in ("还是不行", "改一下", "fix it", "continue", "这个函数为什么报错", "看看 calc", "it still fails after your change"):
            self.assertTrue(EN.is_vague(t), t)
        for t in ("", "/compact", "/rename 新名字", "把 calc.py 里 add() 的减号改成加号，然后运行 python -m unittest test_calc 确认通过",
                  "Please add a --verbose flag to the CLI in main.py that prints each processed file name"):
            self.assertFalse(EN.is_vague(t), t)

    def test_project_files_skip_build_folders_key_files_and_deep_ones(self):
        files = [r.replace("\\", "/") for r, _ in EN.project_files(self.dir)]
        self.assertIn("calc.py", files)
        self.assertIn("src/app/main.py", files)
        for bad in ("src/app/deep/too_deep.py", "node_modules/lib/x.js", ".git/HEAD", ".env", "endpoint.env", "keys/a.key"):
            self.assertNotIn(bad, files)
        self.assertEqual(EN.project_files(os.path.join(self.dir, "nope")), [])

    def test_memory_dir_follows_the_git_root_and_files_are_found_by_name(self):
        cfg = r"C:\cfg" if os.name == "nt" else "/cfg"
        d = EN.memory_dir_for(cfg, os.path.join(self.dir, "src", "app"))
        self.assertTrue(d.startswith(os.path.join(cfg, "projects")))
        self.assertTrue(d.endswith(EN.re.sub(r"[^A-Za-z0-9]", "-", self.dir) + os.sep + "memory"), d)
        files = EN.project_files(self.dir)
        self.assertEqual(EN.mentioned_files("calc 还是不对", files), ["calc.py"])
        self.assertEqual(EN.mentioned_files("看看 main.py", files), [os.path.join("src", "app", "main.py")])
        self.assertEqual(EN.mentioned_files("hello", files), [])


class Rewrite(unittest.TestCase):
    def setUp(self):
        self.env = Env(experience=True)
        os.makedirs(os.path.join(self.env.root, "proj"))
        self.cwd = os.path.join(self.env.root, "proj")
        make_project(self.cwd)
        M.Folder(EN.memory_dir_for(self.env.home, self.cwd)).write(
            [note("calc-bug", "add 曾经写成了减法", typ="project", desc="calc 的 add 有过 bug")])

    def tearDown(self):
        self.env.close()

    def enh(self, model, prof="normal"):
        return EN.Enhancer(self.env.cfg, self.env.manager.history, complete=model, default_profile=lambda: prof)

    def test_the_draft_goes_with_files_and_memory_and_comes_back_rewritten(self):
        model = FakeModel({"prompt": "修复 calc.py 中 add() 的减法错误，并运行 python -m unittest test_calc 确认通过。",
                           "changes": "点明了文件和验证方法"})
        e = self.enh(model)
        r = e.enhance("calc 的加法不对 key " + KEY, cwd=self.cwd)
        self.assertTrue(r["ok"])
        self.assertIn("test_calc", r["prompt"])
        self.assertEqual(r["changes"], "点明了文件和验证方法")
        c = model.calls[0]
        self.assertEqual((c["profile"], c["purpose"]), ("normal", "enhance"))
        self.assertIn("<draft>\ncalc 的加法不对", c["user"])
        self.assertIn("calc.py", c["user"].split("files (two levels):")[1])
        self.assertIn("add 曾经写成了减法", c["user"], "related memory goes along")
        self.assertNotIn(KEY, c["user"])
        self.assertNotIn("endpoint.env", c["user"])
        self.assertIn("never add requirements", c["system"])
        self.assertEqual(e.status()["today"]["calls"], 1)
        r = self.enh(model).enhance("calc 的加法不对", cwd=self.cwd, incognito=True)
        self.assertNotIn("add 曾经写成了减法", model.calls[1]["user"], "incognito reads no memory")

    def test_failures(self):
        self.assertFalse(self.enh(FakeModel()).enhance(" ")["ok"])
        self.assertIn("8000", self.enh(FakeModel()).enhance("x" * 9000)["error"])
        self.assertIn("没有可用的模型", self.enh(FakeModel(), prof=None).enhance("修一下")["error"])
        e = self.enh(FakeModel("sure, here you go"))
        r = e.enhance("修一下", cwd=self.cwd)
        self.assertEqual((r["ok"], r["error"]), (False, "没有优化成（模型的回答看不懂）"))
        r = self.enh(FakeModel({"ok": False, "status": 503, "error": "down"})).enhance("修一下", cwd=self.cwd)
        self.assertIn("down", r["error"])

        def boom(*a):
            raise RuntimeError("gateway gone")
        self.assertIn("gateway gone", self.enh(boom).enhance("修一下", cwd=self.cwd)["error"])
        self.assertEqual(e.status()["today"]["failed"], 1)

    def test_the_conversation_is_used(self):
        sid = "11111111-2222-4333-8444-555555555555"
        write_transcript(os.path.join(self.env.home, "projects", "E--work", sid + ".jsonl"), [("把 parser 改成支持 YAML", "改好了 parser.py")])

        class S:
            texts = {"u": "把 parser 改成支持 YAML"}

            class translator:
                memory_dir = None
        model = FakeModel({"prompt": "x y z", "changes": ""})
        self.enh(model).enhance("再加个 TOML", cwd=self.cwd, sid=sid, session=S())
        self.assertIn("ASSISTANT: 改好了 parser.py", model.calls[0]["user"])

    def test_vague_context_and_settings(self):
        e = self.enh(FakeModel())
        ctx, shown = e.vague_context("还是不行", self.cwd, edited=[os.path.join(self.cwd, "calc.py")], last_steps=["Bash pytest"])
        self.assertIn("Files changed earlier in this conversation", ctx)
        self.assertIn("Bash pytest", ctx)
        self.assertIn("AskUserQuestion", ctx)
        self.assertIn("calc.py", shown)
        ctx, shown = e.vague_context("看看 calc", self.cwd, first=True)
        self.assertIn("seems to name: calc.py", ctx)
        self.assertIn("Most recently changed files", ctx)
        self.assertEqual(e.vague_context("把 calc.py 里 add() 的减号改成加号，然后运行 python -m unittest test_calc 确认通过", self.cwd),
                         (None, None))
        self.assertFalse(e.set_settings({"vague_context": False, "profile": "../x"})["vague_context"])
        self.assertEqual(e.vague_context("还是不行", self.cwd), (None, None))
        again = self.enh(FakeModel())
        self.assertEqual((again.settings()["vague_context"], again.settings()["profile"]), (False, None))
        self.assertEqual(again.set_settings({"profile": "chat"})["profile_used"], "chat")


class InSession(unittest.TestCase):
    def test_a_vague_message_gets_context_and_a_notice(self):
        env = Env(experience=True)
        try:
            s = env.manager.create()
            c = Collector(s)
            c.wait(is_("state", state="idle"))
            s.set_mode("skip", confirm=True)
            start = c.mark()
            s.send_message("把 calc.py 的加法修好，再运行一下 " + tools(("Write", {"file_path": "calc.py", "content": "x"}),
                                                              ("Bash", {"command": "python -X utf8 calc.py"})))
            c.wait(is_("done"), start=start)
            self.assertFalse(any("已补充上下文" in n.get("text", "") for n in c.of("notice", start)))
            start = c.mark()
            s.send_message("还是不行")
            c.wait(is_("done"), start=start)
            n = [e for e in c.of("notice", start) if "已补充上下文" in e.get("text", "")]
            self.assertEqual(len(n), 1)
            self.assertTrue(n[0]["context"])
            start = c.mark()
            s.send_message("[[hookctx]]")
            _, done = c.wait(is_("done"), start=start)
            ctx = " ".join(e.get("text", "") for e in c.of("text", start)) + json.dumps(done, ensure_ascii=False)
            self.assertIn("Files changed earlier in this conversation", ctx)
            self.assertIn("calc.py", ctx)
            self.assertIn("The last steps before this message: Write", ctx)
            c.close()
        finally:
            env.close()


class Routes(unittest.TestCase):
    def test_status_settings_and_enhance(self):
        model = FakeModel({"prompt": "具体的请求", "changes": "更具体"})
        env = ServerEnv(experience=True, enhance_complete=model)
        try:
            api = env.api
            st, js = api.get("/api/prompt")
            self.assertEqual(st, 200)
            self.assertTrue(js["settings"]["vague_context"])
            self.assertIn("normal", [p["id"] for p in js["profiles"]])
            st, js = api.post("/api/prompt/settings", {"vague_context": False})
            self.assertFalse(js["settings"]["vague_context"])
            st, js = api.post("/api/prompt/enhance", {"text": "修一下", "cwd": "C:\\nope"})
            self.assertEqual((st, js["ok"], js["prompt"]), (200, True, "具体的请求"))
            self.assertNotIn("nope", model.calls[0]["user"], "a folder that does not exist falls back to the work dir")
            st, js = api.post("/api/prompt/enhance", {"text": "修一下", "sid": "not-a-session"})
            self.assertTrue(js["ok"])
            self.assertEqual(api.get("/api/prompt")[1]["today"]["calls"], 2)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
