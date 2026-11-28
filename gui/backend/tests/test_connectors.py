"""G8: connectors (connectors.py, token_header.py): tokens that are only ever written, the engine's MCP servers per
conversation (--strict-mcp-config + --mcp-config at launch, mcp_set_servers while it runs), read / write tiers in the
permission policy, and /api/connectors."""
import json
import os
import subprocess
import sys
import tempfile
import shutil
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "testkit"))
from support import Collector, Env, ServerEnv, is_, until  # noqa: E402
from fake_mcp import FakeMcp  # noqa: E402
from ccgui import connectors as C  # noqa: E402
from ccgui import policy  # noqa: E402
from ccgui.session import SessionError  # noqa: E402

TOKEN = "github_pat_TEST0123456789abcdefghijKLMN"      # a made-up token shape for tests
FAKE_URL = "http://127.0.0.1:9/mcp"                     # never connected to: the mock engine only records it


def run_helper(cmd):
    """Run a headersHelper command line the way the engine does (a shell command)."""
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)


class Registry(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="cf-conn-")
        self.keys = os.path.join(self.d, "keys")
        self.reg = C.Connectors(os.path.join(self.d, "gui", "connectors.json"), self.keys)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_the_token_is_written_never_shown(self):
        self.assertEqual([c for c in self.reg.ready() if c != "computer"], [])
        self.reg.set_token("github", "  Bearer " + TOKEN + "\n")
        with open(os.path.join(self.keys, "github.token"), encoding="utf-8") as f:
            self.assertEqual(f.read(), TOKEN, "trimmed, without the Bearer prefix")
        v = self.reg.view()
        self.assertTrue(v[0]["has_token"])
        self.assertNotIn(TOKEN, json.dumps(v))
        self.assertNotIn(TOKEN[-8:], json.dumps(v), "not even a tail of it")
        self.assertEqual([c for c in self.reg.ready() if c != "computer"], ["github"])
        for bad in ("short", "has space " + TOKEN, 123):
            with self.assertRaises(C.ConnectorError):
                self.reg.set_token("github", bad)
        self.reg.set_token("github", "")
        self.assertFalse(os.path.exists(os.path.join(self.keys, "github.token")))
        self.assertEqual([c for c in self.reg.ready() if c != "computer"], [])
        with self.assertRaises(C.ConnectorError) as e:
            self.reg.set_token("nope", TOKEN)
        self.assertEqual(e.exception.status, 404)

    def test_options_default_to_read_only(self):
        o = self.reg.options("github")
        self.assertEqual((o["mode"], o["toolsets"], o["default_on"]), ("readonly", ["context", "repos", "issues", "pull_requests"], True))
        self.reg.set_options("github", mode="readwrite", toolsets=["issues", "context"], default_on=False)
        o = self.reg.options("github")
        self.assertEqual((o["mode"], o["toolsets"], o["default_on"]), ("readwrite", ["context", "issues"], False),
                         "toolsets kept in catalog order")
        for kw in ({"mode": "admin"}, {"toolsets": []}, {"toolsets": ["repos", "evil"]}, {"toolsets": "repos"}):
            with self.assertRaises(C.ConnectorError):
                self.reg.set_options("github", **kw)

    def test_the_engine_config_has_the_url_and_a_helper_never_the_token(self):
        self.reg.set_token("github", TOKEN)
        cfg = self.reg.server_config("github")
        self.assertEqual((cfg["type"], cfg["url"]), ("http", "https://api.githubcopilot.com/mcp/readonly"))
        self.assertNotIn(TOKEN, json.dumps(cfg))
        self.assertIn("token_header.py", cfg["headersHelper"])
        self.reg.set_options("github", mode="readwrite")
        self.assertEqual(self.reg.server_config("github")["url"], "https://api.githubcopilot.com/mcp/")
        self.assertEqual(self.reg.mcp_servers(["github", "nope"]).keys(), {"github"})
        self.reg.set_token("github", None)
        self.assertEqual(self.reg.mcp_servers(["github"]), {}, "no token: not offered to the engine")

    def test_the_helper_prints_the_headers(self):
        self.reg.set_token("github", TOKEN)
        self.reg.set_options("github", toolsets=["issues", "repos"])
        r = run_helper(self.reg.helper_command("github"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"Authorization": "Bearer " + TOKEN, "X-MCP-Toolsets": "repos,issues"})
        self.reg.set_token("github", None)
        r = run_helper(self.reg.helper_command("github"))
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertNotIn(TOKEN, r.stderr)

    def test_connection_test_against_a_fake_server(self):
        mcp = FakeMcp(token=TOKEN)
        try:
            reg = C.Connectors(self.reg.path, self.keys, urls={"github": mcp.url})
            self.assertEqual(reg.test("github")["error"], "还没填令牌")
            reg.set_token("github", TOKEN)
            r = reg.test("github")
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["server"], r["tools"]), ("fake-github", 7), "read-only endpoint (7 read tools), default toolsets")
            self.assertEqual(mcp.requests[0]["path"], "/mcp/readonly")
            self.assertNotIn(TOKEN, json.dumps(r))
            reg.set_token("github", "github_pat_WRONG0123456789abcdefghij")
            r = reg.test("github")
            self.assertEqual((r["ok"], r["status"], r["error"]), (False, 401, "令牌无效或没有权限"))
        finally:
            mcp.stop()

    def test_tool_kinds_and_names(self):
        rw, ro = {"readonly": False}, {"readonly": True}
        for t in ("get_me", "search_issues", "list_pull_requests", "issue_read", "pull_request_read", "actions_list"):
            self.assertEqual(C.tool_kind(rw, t), "read", t)
        for t in ("create_issue", "merge_pull_request", "create_or_update_file", "delete_file", "push_files",
                  "add_issue_comment", "issue_write", "something_new"):
            self.assertEqual(C.tool_kind(rw, t), "write", t)
            self.assertEqual(C.tool_kind(ro, t), "read", "the read-only endpoint has only read tools")
        self.assertEqual(C.tool_label("search_issues"), "搜索 issue")
        self.assertEqual(C.tool_label("get_me"), "查看我的账号")
        self.assertEqual(C.tool_label("merge_pull_request"), "合并 PR")
        self.assertEqual(C.tool_label("create_or_update_file"), "新建或修改文件")


class Policy(unittest.TestCase):
    def ctx(self, readonly):
        c = policy.PolicyContext(r"E:\proj", r"E:\cc-free", r"C:\Users\u\.cc-free", home=r"C:\Users\u", env={})
        c.connectors = {"github": {"name": "GitHub", "readonly": readonly}}
        return c

    def test_reads_are_safe_writes_always_ask(self):
        rw = self.ctx(False)
        v = policy.assess("mcp__github__search_issues", {"query": "x"}, rw)
        self.assertEqual((v.level, v.reason), (policy.SAFE, "GitHub · 搜索 issue（只读）"))
        self.assertEqual(policy.decide("auto", v), "allow")
        v = policy.assess("mcp__github__create_issue", {"title": "t"}, rw)
        self.assertEqual((v.level, v.confirm), (policy.UNSURE, True))
        self.assertIn("GitHub · 新建 issue", v.reason)
        self.assertTrue(v.as_dict()["confirm"])
        for mode in ("auto", "skip", "default", "acceptEdits"):
            self.assertEqual(policy.decide(mode, v), "ask", mode)
        v = policy.assess("mcp__github__create_issue", {}, self.ctx(True))
        self.assertEqual(v.level, policy.SAFE, "in read-only mode the server has no write tools")
        v = policy.assess("mcp__other__thing", {}, rw)
        self.assertEqual((v.level, v.confirm), (policy.UNSURE, False))

    def test_the_helper_script_is_a_key_file(self):
        c = self.ctx(False)
        helper = r"E:\cc-free\gui\backend\token_header.py"
        self.assertEqual(policy.assess("Read", {"file_path": helper}, c).level, policy.SECRET)
        v = policy.assess("Bash", {"command": "python E:/cc-free/gui/backend/token_header.py --keys-dir x --id github"}, c)
        self.assertEqual(v.level, policy.SECRET)
        self.assertIn("Read(E:/cc-free/gui/backend/token_header.py)", policy.deny_rules(c))


class Sessions(unittest.TestCase):
    def setUp(self):
        self.env = Env(connector_urls={"github": FAKE_URL})
        self.reg = self.env.manager.connectors
        self.cols = []

    def tearDown(self):
        for c in self.cols:
            c.close()
        self.env.close()

    def new(self, mode=None, **kw):
        s = self.env.manager.create(**kw)
        c = Collector(s)
        self.cols.append(c)
        c.wait(is_("state", state="idle"))
        if mode:
            s.set_mode(mode, confirm=True)
        return s, c

    def turn(self, s, c, text, answer=None, timeout=20):
        start = c.mark()
        s.send_message(text)
        i = start
        while True:
            j, ev = c.wait(lambda e: e["type"] in ("done", "ask"), timeout, start=i)
            i = j + 1
            if ev["type"] == "done":
                return start, ev
            if answer is None:
                raise AssertionError("unexpected card: %s" % ev)
            s.answer_permission(ev["rid"], **answer(ev))

    def said(self, c, start):
        return [e["text"] for e in c.of("text", start)][-1]

    def test_without_a_token_the_engine_gets_no_servers_and_reads_no_other_config(self):
        s, c = self.new()
        self.assertIn("--strict-mcp-config", s.engine.argv)
        self.assertNotIn("--mcp-config", s.engine.argv, "nothing at launch: those servers could not be removed again")
        self.assertEqual(s.snapshot()["connectors"], [])
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: - strict")
        with self.assertRaises(SessionError) as e:
            s.set_connectors(["github"])
        self.assertEqual(e.exception.code, "connector_not_ready")

    def test_on_by_default_switched_live_and_the_token_never_in_the_engine_config(self):
        self.reg.set_token("github", TOKEN)
        s, c = self.new()
        self.assertEqual(s.snapshot()["connectors"], ["github"])
        a = s.engine.argv
        self.assertNotIn("--mcp-config", a)
        self.assertNotIn(TOKEN, " ".join(a))
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: github=%s/readonly strict" % FAKE_URL)
        gen = s.gen
        start = c.mark()
        self.assertEqual(s.set_connectors([])["connectors"], [])
        self.assertEqual(c.wait(is_("connectors"), start=start)[1]["connectors"], [])
        self.assertEqual(s.gen, gen, "no restart")
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: - strict")
        s.set_connectors(["github"])
        # Settings: read / write -> the open conversation gets the full endpoint at once
        self.reg.set_options("github", mode="readwrite")
        self.env.manager.connectors_changed()
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: github=%s strict" % FAKE_URL)
        # the token removed: switched off there
        self.reg.set_token("github", None)
        self.env.manager.connectors_changed()
        self.assertEqual(s.connectors, [])
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: - strict")

    def test_an_engine_that_crashed_comes_back_with_the_same_connectors(self):
        self.reg.set_token("github", TOKEN)
        s, c = self.new()
        self.turn(s, c, "[[say: hi]]")
        start = c.mark()
        s.send_message("[[crash]]")
        c.wait(lambda e: e["type"] == "notice" and "自动重连" in e.get("text", ""), start=start)
        self.assertTrue(until(lambda: s.state == "idle", 15))
        self.assertIn("--resume", s.engine.argv)
        start, _ = self.turn(s, c, "[[mcp]]")
        self.assertEqual(self.said(c, start), "mcp: github=%s/readonly strict" % FAKE_URL)

    def test_off_by_default_and_asked_for_explicitly(self):
        self.reg.set_token("github", TOKEN)
        self.reg.set_options("github", default_on=False)
        s, _ = self.new()
        self.assertEqual(s.connectors, [])
        s2, _ = self.new(connectors=["github"])
        self.assertEqual(s2.connectors, ["github"])

    def test_reads_run_in_auto_mode_writes_are_always_asked(self):
        self.reg.set_token("github", TOKEN)
        self.reg.set_options("github", mode="readwrite")
        s, c = self.new("auto")
        start, done = self.turn(s, c, '[[tool: mcp__github__search_issues|{"query": "bug"}]]')
        a = c.of("auto", start)
        self.assertEqual([(x["decision"], x["level"]) for x in a], [("allow", "safe")])
        self.assertIn("GitHub · 搜索 issue", a[0]["reason"])
        self.assertTrue(c.of("tool_result", start)[0]["ok"])
        for mode in ("auto", "skip"):
            s.set_mode(mode, confirm=True)
            cards = []

            def deny(card):
                cards.append(card)
                return {"decision": "deny", "message": "no"}
            start, done = self.turn(s, c, '[[tool: mcp__github__create_issue|{"title": "t"}]]', answer=deny)
            self.assertEqual(len(cards), 1, mode)
            card = cards[0]
            self.assertTrue(card["verdict"].get("confirm"))
            self.assertIn("GitHub · 新建 issue", card["verdict"]["reason"])
            self.assertEqual([o["label"] for o in card["options"]], ["总是允许 GitHub · 新建 issue（这个项目）"])
            self.assertNotIn("auto", c.types(start))


class Api(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv(connector_urls={"github": FAKE_URL})
        self.api = self.env.api

    def tearDown(self):
        self.env.close()

    def test_settings_and_the_conversation_switch(self):
        st, v = self.api.get("/api/connectors")
        self.assertEqual((st, v["connectors"][0]["id"], v["connectors"][0]["has_token"]), (200, "github", False))
        st, r = self.api.post("/api/connectors/token", {"id": "github", "token": TOKEN})
        self.assertEqual(st, 200, r)
        self.assertTrue(r["connectors"][0]["has_token"])
        self.assertNotIn(TOKEN, json.dumps(r))
        st, r = self.api.post("/api/connectors/token", {"id": "github", "token": "x y"})
        self.assertEqual((st, r["error"]["code"] if isinstance(r.get("error"), dict) else r.get("code")), (400, "bad_token"))
        st, r = self.api.post("/api/connectors/token", {"id": "gitlab", "token": TOKEN})
        self.assertEqual(st, 404)
        st, r = self.api.post("/api/connectors/options", {"id": "github", "mode": "readwrite", "toolsets": ["repos"]})
        self.assertEqual((st, r["connectors"][0]["mode"], r["connectors"][0]["toolsets"]), (200, "readwrite", ["repos"]))
        st, state = self.api.get("/api/state")
        self.assertEqual(state["connectors"][0], {"id": "github", "name": "GitHub", "ready": True, "mode": "readwrite",
                                                "default_on": True, "local": False})
        self.assertEqual([c["id"] for c in state["connectors"][1:]], ["computer"])   # G9: local, never on by default
        st, snap = self.api.post("/api/sessions", {"connectors": []})
        self.assertEqual(snap["connectors"], [])
        sid = snap["id"]
        st, r = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["github"]})
        self.assertEqual((st, r["connectors"]), (200, ["github"]))
        st, r = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": "github"})
        self.assertEqual(st, 400)
        self.assertEqual(self.api.get("/api/sessions/%s" % sid)[1]["connectors"], ["github"])


if __name__ == "__main__":
    unittest.main()
