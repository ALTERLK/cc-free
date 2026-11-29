"""DESIGN 9w: skills, plugins, DSH import (skills.py) and the web search tool (websearch.py) - local folders, an in-memory
zip for "GitHub", fake search services, the scripted engine and the HTTP routes. Free: nothing is downloaded or searched."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import PROFILES, RUN, Collector, Env, ServerEnv, is_  # noqa: E402
from ccgui import selftools  # noqa: E402
from ccgui import skills as SK  # noqa: E402
from ccgui import websearch as WS  # noqa: E402
from ccgui.config import Config  # noqa: E402

PY = sys.executable.replace("\\", "/")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text if isinstance(text, str) else json.dumps(text))


def make_skill(base, name, desc="does a thing", tools="Read, Bash(python:*)", script=True):
    write(os.path.join(base, name, "SKILL.md"), "---\nname: %s\ndescription: %s\nallowed-tools: %s\n---\n\nBody of %s.\n" % (
        name, desc, tools, name))
    if script:
        write(os.path.join(base, name, "scripts", "run.py"), "print('hi')")
    write(os.path.join(base, name, ".env"), "SECRET=1")
    return os.path.join(base, name)


def make_plugin(base, name="demo", inline_hooks=False):
    root = os.path.join(base, name)
    man = {"name": name, "version": "1.2.0", "description": "a demo plugin"}
    hooks = {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [{"type": "command", "command": "python ${CLAUDE_PLUGIN_ROOT}/fmt.py"}]}]}}
    if inline_hooks:
        man["hooks"] = hooks["hooks"]
    else:
        write(os.path.join(root, "hooks", "hooks.json"), hooks)
    write(os.path.join(root, ".claude-plugin", "plugin.json"), man)
    make_skill(os.path.join(root, "skills"), "lint-it", script=False)
    write(os.path.join(root, "commands", "fix.md"), "---\ndescription: fix\n---\nFix $ARGUMENTS")
    write(os.path.join(root, "agents", "reviewer.md"), "---\nname: reviewer\n---\nReview.")
    write(os.path.join(root, ".mcp.json"), {"mcpServers": {"tool.box": {"command": "python", "args": ["${CLAUDE_PLUGIN_ROOT}/srv.py"],
                                                                        "env": {"TOKEN": "x"}}}})
    write(os.path.join(root, "fmt.py"), "x")
    return root


def zipped(files, top="owner-repo-abc123"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for rel, text in files.items():
            z.writestr((top + "/" if top else "") + rel, text)
    return buf.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="sk-", dir=RUN)
        self.cfg = Config(root=self.dir, home=os.path.join(self.dir, "home"))
        self.fetched = []
        self.zip = None
        self.lib = SK.Library(self.cfg, fetch=self.fetch)

    def fetch(self, url, timeout=60):
        self.fetched.append(url)
        return self.zip

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def src(self, *p):
        return os.path.join(self.dir, "src", *p)


class Parts(unittest.TestCase):
    def test_frontmatter_and_github_links(self):
        fm = SK.frontmatter("---\nname: a-b\ndescription: \"Use it when X\"\nallowed-tools: [Read, Grep]\nlist:\n  - one\n  - 'two'\n---\nbody")
        self.assertEqual((fm["name"], fm["description"], fm["allowed-tools"], fm["list"]), ("a-b", "Use it when X", ["Read", "Grep"], ["one", "two"]))
        self.assertEqual(SK.frontmatter("no head"), {})
        self.assertEqual(SK._tools("Read, Bash(git log:*), Grep"), ["Read", "Bash(git log:*)", "Grep"])
        P = SK.parse_github
        self.assertEqual(P("https://github.com/anthropics/skills"), ("anthropics", "skills", None, ""))
        self.assertEqual(P("github.com/o/r.git"), ("o", "r", None, ""))
        self.assertEqual(P("https://github.com/o/r/tree/main/skills/pdf"), ("o", "r", "main", "skills/pdf"))
        self.assertEqual(P("o/r"), ("o", "r", None, ""))
        for bad in ("https://gitlab.com/o/r", "http://evil/github.com/o/r", "", "o", "C:\\x\\y", "https://github.com/o"):
            self.assertIsNone(P(bad), bad)
        self.assertEqual(SK.slug("@deepseek-ai/Some Plugin!"), "some-plugin")
        self.assertTrue(SK.secret_name("endpoint.env") and SK.secret_name("a.KEY") and not SK.secret_name("keys.md"))


class Skills(Case):
    def test_a_local_skill_is_shown_then_installed_switched_and_removed(self):
        make_skill(self.src(), "pdf-tools")
        rep = self.lib.inspect({"path": self.src("pdf-tools")})
        self.assertEqual(rep["kind"], "skill")
        s = rep["skills"][0]
        self.assertEqual((s["name"], s["tools"], s["scripts"]), ("pdf-tools", ["Read", "Bash(python:*)"], ["scripts/run.py"]))
        self.assertEqual(self.lib.install(rep["stage"])["installed"], [{"kind": "skill", "name": "pdf-tools"}])
        dest = os.path.join(self.cfg.config_home(), "skills", "pdf-tools")
        self.assertTrue(os.path.isfile(os.path.join(dest, "SKILL.md")), "where the engine looks (h5_probe A)")
        self.assertFalse(os.path.exists(os.path.join(dest, ".env")), "key-shaped files are not copied")
        self.assertFalse(os.path.exists(self.lib.stage_dir(rep["stage"])), "the staging copy is gone")
        v = self.lib.view()["skills"][0]
        self.assertEqual((v["name"], v["enabled"], v["source"]), ("pdf-tools", True, self.src("pdf-tools")))
        self.lib.set_skill("pdf-tools", False)
        self.assertFalse(os.path.exists(dest))
        self.assertFalse(self.lib.view()["skills"][0]["enabled"])
        self.lib.set_skill("pdf-tools", True)
        self.assertTrue(os.path.isdir(dest))
        rep = self.lib.inspect({"path": self.src("pdf-tools")})
        with self.assertRaises(SK.SkillError) as e:
            self.lib.install(rep["stage"])
        self.assertEqual(e.exception.code, "exists")
        self.assertTrue(os.path.isdir(self.lib.stage_dir(rep["stage"])), "kept for the replace that follows")
        self.lib.install(rep["stage"], replace=True)
        self.lib.remove_skill("pdf-tools")
        self.assertEqual(self.lib.view()["skills"], [])
        self.assertTrue(any(n.startswith("skill-pdf-tools-") for n in os.listdir(self.cfg.gui_dir("trash"))), "removed = moved to trash")
        for bad in (lambda: self.lib.set_skill("../x", True), lambda: self.lib.remove_skill("nope"), lambda: self.lib.install("zz")):
            self.assertRaises(SK.SkillError, bad)

    def test_a_folder_of_skills_installs_the_picked_ones(self):
        for n in ("alpha", "beta", "gamma"):
            make_skill(self.src("repo", "skills"), n, script=False)
        rep = self.lib.inspect({"path": self.src("repo")})
        self.assertEqual((rep["kind"], [s["name"] for s in rep["skills"]]), ("skills", ["alpha", "beta", "gamma"]))
        self.lib.install(rep["stage"], pick=["alpha", "gamma"])
        self.assertEqual([s["name"] for s in self.lib.view()["skills"]], ["alpha", "gamma"])

    def test_nothing_usable_and_missing_folders(self):
        write(self.src("empty", "README.md"), "x")
        with self.assertRaises(SK.SkillError) as e:
            self.lib.inspect({"path": self.src("empty")})
        self.assertEqual(e.exception.code, "nothing")
        self.assertEqual(os.listdir(self.lib.stage_dir()), [], "a failed look leaves nothing behind")
        self.assertRaises(SK.SkillError, self.lib.inspect, {"path": self.src("nope")})
        self.assertRaises(SK.SkillError, self.lib.inspect, {})


class Plugins(Case):
    def test_a_plugin_shows_its_hooks_and_servers_and_they_stay_off_until_allowed(self):
        make_plugin(self.src())
        rep = self.lib.inspect({"path": self.src("demo")})
        self.assertEqual((rep["kind"], rep["name"], rep["version"]), ("plugin", "demo", "1.2.0"))
        self.assertEqual(rep["commands"], ["fix"])
        self.assertEqual(rep["agents"], ["reviewer"])
        self.assertEqual(rep["hooks"], [{"event": "PostToolUse", "matcher": "Edit|Write", "type": "command",
                                         "command": "python ${CLAUDE_PLUGIN_ROOT}/fmt.py"}])
        self.assertEqual(rep["mcp"][0]["name"], "tool.box")
        self.assertIn("srv.py", rep["mcp"][0]["command"])
        self.assertEqual(rep["mcp"][0]["env"], ["TOKEN"])
        self.lib.install(rep["stage"])                          # hooks / mcp not allowed
        root = os.path.join(self.lib.plugins_dir(), "demo")
        self.assertEqual(self.lib.plugin_dirs(), [root])
        self.assertFalse(os.path.exists(os.path.join(root, "hooks", "hooks.json")), "the engine finds no hooks")
        self.assertTrue(os.path.exists(os.path.join(root, "hooks", SK.HOOKS_OFF)))
        self.assertEqual(self.lib.mcp_servers(), {})
        p = self.lib.view()["plugins"][0]
        self.assertEqual((p["enabled"], p["allow_hooks"], p["allow_mcp"], len(p["hooks"])), (True, False, False, 1), "still listed")
        self.lib.set_plugin("demo", hooks=True, mcp=True)
        self.assertTrue(os.path.exists(os.path.join(root, "hooks", "hooks.json")))
        srv = self.lib.mcp_servers()
        self.assertEqual(list(srv), ["plugin-demo-tool-box"])
        self.assertEqual(srv["plugin-demo-tool-box"]["args"], [root + "/srv.py"])
        self.assertEqual(srv["plugin-demo-tool-box"]["type"], "stdio")
        self.assertEqual(srv["plugin-demo-tool-box"]["env"], {"TOKEN": "x", "CLAUDE_PLUGIN_ROOT": root})
        self.lib.set_plugin("demo", enabled=False)
        self.assertEqual((self.lib.plugin_dirs(), self.lib.mcp_servers()), ([], {}))
        self.lib.remove_plugin("demo")
        self.assertEqual(self.lib.view()["plugins"], [])
        self.assertRaises(SK.SkillError, self.lib.set_plugin, "demo", enabled=True)

    def test_hooks_written_into_the_manifest_are_set_aside_too(self):
        make_plugin(self.src(), inline_hooks=True)
        rep = self.lib.inspect({"path": self.src("demo")})
        self.assertEqual(len(rep["hooks"]), 1)
        self.lib.install(rep["stage"], hooks=False)
        man = os.path.join(self.lib.plugins_dir(), "demo", ".claude-plugin")
        with open(os.path.join(man, "plugin.json"), encoding="utf-8") as f:
            self.assertNotIn("hooks", json.load(f))
        self.assertEqual(len(self.lib.view()["plugins"][0]["hooks"]), 1, "still shown, so you can allow them")
        self.lib.set_plugin("demo", hooks=True)
        with open(os.path.join(man, "plugin.json"), encoding="utf-8") as f:
            self.assertIn("PostToolUse", json.load(f)["hooks"])
        self.assertFalse(os.path.exists(os.path.join(man, SK.MANIFEST_OFF)))

    def test_a_marketplace_lists_its_plugins_and_installs_the_one_picked(self):
        base = self.src("market")
        make_plugin(os.path.join(base, "plugins"), "demo")
        write(os.path.join(base, ".claude-plugin", "marketplace.json"), {"name": "my-market", "owner": {"name": "x"}, "plugins": [
            {"name": "demo", "source": "./plugins/demo", "description": "local one"},
            {"name": "far", "source": {"source": "github", "repo": "someone/far-plugin"}},
            {"name": "esc", "source": "../../outside"},
            {"name": "odd", "source": {"source": "npm", "package": "x"}}]})
        rep = self.lib.inspect({"path": base})
        self.assertEqual(rep["kind"], "marketplace")
        items = {i["name"]: i for i in rep["plugins"]}
        self.assertEqual(items["demo"]["plugin"]["commands"], ["fix"])
        self.assertEqual(items["far"]["url"], "https://github.com/someone/far-plugin")
        self.assertIn("problem", items["esc"])
        self.assertIn("problem", items["odd"])
        with self.assertRaises(SK.SkillError) as e:
            self.lib.install(rep["stage"], pick="far")
        self.assertEqual(e.exception.code, "remote_plugin")
        self.assertRaises(SK.SkillError, self.lib.install, rep["stage"], pick="nope")
        self.lib.install(rep["stage"], pick="demo")
        self.assertEqual(self.lib.view()["plugins"][0]["source"], base + " → demo")
        self.assertTrue(os.path.isdir(self.lib.stage_dir(rep["stage"])), "a marketplace stays for its next plugin")


class Dsh(Case):
    def test_a_dsh_plugin_becomes_a_plugin_folder_and_its_runtime_part_is_listed(self):
        base = self.src("dsh-demo")
        write(os.path.join(base, "package.json"), {"name": "@someone/dsh-git-helper", "version": "0.3.1", "description": "git help",
                                                    "main": "dist/index.js", "dsh": {"skills": "./assets/skills"},
                                                    "dependencies": {"@deepseek-ai/cordis": "^0.1.0"}})
        make_skill(os.path.join(base, "assets", "skills"), "commit-msg", script=False)
        write(os.path.join(base, "mcp.json"), {"mcpServers": {"git": {"command": "node", "args": ["server.js"]}}})
        write(os.path.join(base, "hooks.json"), {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "node check.js"}]}]}})
        write(os.path.join(base, "dist", "index.js"), "export default {}")
        write(os.path.join(base, "node_modules", "big", "x.js"), "x")
        rep = self.lib.inspect({"path": base})
        self.assertEqual((rep["kind"], rep["name"]), ("dsh", "dsh-git-helper"))
        self.assertEqual([s["name"] for s in rep["skills"]], ["commit-msg"])
        self.assertEqual(rep["mcp"][0]["command"], "node server.js")
        self.assertEqual(rep["hooks"][0]["command"], "node check.js")
        self.assertIn("dist/index.js", rep["unsupported"][0]["what"])
        self.assertIn("cordis", rep["unsupported"][0]["why"])
        self.lib.install(rep["stage"], hooks=True, mcp=True)
        root = os.path.join(self.lib.plugins_dir(), "dsh-git-helper")
        with open(os.path.join(root, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["name"], "dsh-git-helper")
        self.assertTrue(os.path.isfile(os.path.join(root, "skills", "commit-msg", "SKILL.md")), "where the engine looks")
        self.assertTrue(os.path.isfile(os.path.join(root, "hooks", "hooks.json")))
        self.assertFalse(os.path.exists(os.path.join(root, "node_modules")))
        self.assertEqual(list(self.lib.mcp_servers()), ["plugin-dsh-git-helper-git"])
        p = self.lib.view()["plugins"][0]
        self.assertEqual((p["kind"], len(p["unsupported"]), [s["name"] for s in p["skills"]]), ("dsh", 1, ["commit-msg"]))


class GitHub(Case):
    def test_a_github_link_is_downloaded_once_and_unpacked_safely(self):
        self.zip = zipped({"skills/pdf/SKILL.md": "---\nname: pdf\ndescription: pdf things\n---\nx", "skills/pdf/a.py": "x",
                           "README.md": "x", ".git/config": "x", "skills/pdf/endpoint.env": "K=1"})
        rep = self.lib.inspect({"url": "https://github.com/someone/repo/tree/main/skills/pdf"})
        self.assertEqual(self.fetched, ["https://api.github.com/repos/someone/repo/zipball/main"])
        self.assertEqual((rep["kind"], rep["skills"][0]["scripts"]), ("skill", ["a.py"]))
        self.assertEqual(rep["source"], "https://github.com/someone/repo/tree/main/skills/pdf")
        src = os.path.join(self.lib.stage_dir(rep["stage"]), "src")
        self.assertFalse(os.path.exists(os.path.join(src, ".git")))
        self.assertFalse(os.path.exists(os.path.join(src, "skills", "pdf", "endpoint.env")))
        self.lib.install(rep["stage"])
        self.assertEqual(self.lib.view()["skills"][0]["source"], "https://github.com/someone/repo/tree/main/skills/pdf")
        self.zip = zipped({"x/SKILL.md": "---\nname: x\n---\n"})
        self.lib.inspect({"url": "someone/other"})
        self.assertEqual(self.fetched[-1], "https://api.github.com/repos/someone/other/zipball")

    def test_unsafe_or_wrong_downloads_are_refused(self):
        for files, code in (({"../evil/SKILL.md": "x", "ok.txt": "x"}, "bad_zip"), ({"a/../../evil.txt": "x"}, "bad_zip"),
                            ({"C:/evil.txt": "x", "ok.txt": "x"}, "bad_zip")):
            self.zip = zipped(files, top="")
            with self.assertRaises(SK.SkillError) as e:
                self.lib.inspect({"url": "o/r"})
            self.assertEqual(e.exception.code, code)
        self.zip = b"not a zip"
        self.assertEqual(self._code({"url": "o/r"}), "bad_zip")
        self.assertEqual(self._code({"url": "https://gitlab.com/o/r"}), "bad_url")
        self.zip = zipped({"a.txt": "x"})
        self.assertEqual(self._code({"url": "https://github.com/o/r/tree/main/missing"}), "no_folder")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil")))
        self.assertEqual(os.listdir(self.lib.stage_dir()), [])

    def _code(self, src):
        try:
            self.lib.inspect(src)
        except SK.SkillError as e:
            return e.code
        return None


# ---- web search ------------------------------------------------------------------------------------------------------
ANSWERS = {
    "bocha": {"data": {"webPages": {"value": [{"name": "Python 3.14", "url": "https://python.org/a", "summary": "released",
                                              "datePublished": "2026-10-01T00:00:00Z"}]}}},
    "tavily": {"results": [{"title": "T", "url": "https://t.example/a", "content": "c " + "sk-abcdefghijklmnop1234567890"}]},
    "brave": {"web": {"results": [{"title": "B", "url": "https://b.example", "description": "<strong>bold</strong> text", "age": "2 days"}]}},
    "searxng": {"results": [{"title": "S", "url": "https://s.example", "content": "s"}]},
}


class FakeSearch:
    def __init__(self):
        self.calls = []
        self.fail = None

    def post(self, url, body, headers, timeout):
        self.calls.append(("POST", url, body, headers))
        return self._answer(url)

    def get(self, url, headers, timeout):
        self.calls.append(("GET", url, None, headers))
        return self._answer(url)

    def _answer(self, url):
        if self.fail:
            raise self.fail
        for k in ANSWERS:
            if k in url or (k == "searxng" and "/search?" in url):
                return ANSWERS[k]
        return {}


class Search(Case):
    def test_each_service_and_the_write_only_key(self):
        fake = FakeSearch()
        ws = WS.WebSearch(self.cfg, post=fake.post, get=fake.get)
        self.assertFalse(ws.ready())
        self.assertRaises(WS.SearchError, ws.search, "x")
        for p in ("bocha", "tavily", "brave"):
            ws.set_settings({"provider": p})
            self.assertFalse(ws.ready(), "no key yet")
            st = ws.set_key(p, "key-%s-12345678" % p)
            self.assertTrue(st["ready"])
            self.assertNotIn("key-%s" % p, json.dumps(st), "the key never comes back")
            rows = ws.search("python release", 3)
            self.assertEqual(len(rows), 1)
            method, url, body, headers = fake.calls[-1]
            self.assertIn("key-%s-12345678" % p, json.dumps(headers))
        self.assertEqual(fake.calls[0][2], {"query": "python release", "count": 3, "summary": True, "freshness": "noLimit"})
        self.assertIn("q=python+release&count=3", fake.calls[-1][1])
        self.assertEqual(WS.parse("brave", ANSWERS["brave"])[0]["snippet"], "bold text")
        ws.set_settings({"provider": "searxng", "searxng_url": "http://127.0.0.1:8888/"})
        self.assertTrue(ws.ready())
        ws.search("q")
        self.assertEqual(fake.calls[-1][1], "http://127.0.0.1:8888/search?q=q&format=json")
        self.assertRaises(WS.SearchError, ws.set_settings, {"searxng_url": "ftp://x"})
        self.assertRaises(WS.SearchError, ws.set_settings, {"provider": "google"})
        self.assertRaises(WS.SearchError, ws.set_key, "bocha", "short")
        self.assertRaises(WS.SearchError, ws.set_key, "searxng", "whatever-123")
        ws.set_key("bocha", "")
        self.assertFalse(os.path.exists(ws.key_path("bocha")))
        self.assertTrue(ws.key_path("tavily").startswith(self.cfg.keys_dir()), "the folder the engine is denied")

    def test_the_tool_answer_blanks_keys_and_reports_failures(self):
        fake = FakeSearch()
        ws = WS.WebSearch(self.cfg, post=fake.post, get=fake.get)
        ws.set_settings({"provider": "tavily"})
        ws.set_key("tavily", "tvly-1234567890")
        text, err = ws.tool_call({"query": "  a   b "})
        self.assertFalse(err)
        self.assertIn("Web results for: a b", text)
        self.assertIn("https://t.example/a", text)
        self.assertNotIn("sk-abcdefghijklmnop", text)
        import urllib.error
        fake.fail = urllib.error.HTTPError("u", 401, "no", {}, None)
        text, err = ws.tool_call({"query": "x"})
        self.assertTrue(err)
        self.assertIn("401", text)
        self.assertNotIn("tvly-1234567890", text)
        fake.fail = TimeoutError()
        self.assertEqual(ws.test()["ok"], False)
        self.assertEqual(ws.status()["today"]["failed"], 2)
        self.assertEqual(ws.tool_call({"query": ""}), ("query is empty", True))

    def test_selftools_list_and_call(self):
        fake = FakeSearch()
        ws = WS.WebSearch(self.cfg, post=fake.post, get=fake.get)
        ws.set_settings({"provider": "brave"})
        ws.set_key("brave", "brave-1234567890")
        r = selftools.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, None, "me", names=["web_search"], search=ws)
        self.assertEqual([t["name"] for t in r["result"]["tools"]], ["web_search"])
        r = selftools.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "web_search", "arguments": {"query": "q"}}},
                             None, "me", names=["web_search"], search=ws)
        self.assertIn("https://b.example", r["result"]["content"][0]["text"])
        r = selftools.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_history", "arguments": {"query": "q"}}},
                             None, "me", names=["web_search"], search=ws)
        self.assertTrue(r["result"]["isError"], "a tool this conversation does not have")
        r = selftools.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, None, "me")
        self.assertEqual([t["name"] for t in r["result"]["tools"]], selftools.HISTORY_TOOLS, "the default stays the history tools")


# ---- in a conversation -----------------------------------------------------------------------------------------------
NATIVE = {"default": "normal", "providers": {"ds": {"name": "DeepSeek", "base_url": "https://api.deepseek.com/anthropic",
                                                     "protocol": "anthropic"}},
          "profiles": dict(PROFILES["profiles"], ds={"name": "DS", "upstream": "ds", "model": "deepseek-v4-flash"})}


class InSession(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSearch()
        self.env = Env(profiles=NATIVE, search_post=self.fake.post, search_get=self.fake.get)
        self.cols = []

    def tearDown(self):
        for c in self.cols:
            c.close()
        self.env.close()

    def new(self, profile=None):
        s = self.env.manager.create(profile_id=profile)
        c = Collector(s)
        self.cols.append(c)
        c.wait(is_("state", state="idle"))
        s.set_mode("skip", confirm=True)
        return s, c

    def turn(self, s, c, text):
        start = c.mark()
        s.send_message(text)
        _, done = c.wait(is_("done"), start=start)
        return start, done

    def test_plugins_and_the_search_tool_reach_the_engine(self):
        lib = self.env.manager.library
        src = os.path.join(self.env.root, "src")
        make_plugin(src)
        rep = lib.inspect({"path": os.path.join(src, "demo")})
        lib.install(rep["stage"], mcp=True)
        ws = self.env.manager.websearch
        ws.set_settings({"provider": "bocha"})
        ws.set_key("bocha", "bocha-1234567890")
        s, c = self.new()
        a = s.engine.argv
        self.assertEqual(a[a.index("--plugin-dir") + 1], os.path.join(lib.plugins_dir(), "demo"))
        self.assertEqual(a[a.index("--disallowedTools") + 1], "WebSearch")
        self.assertEqual(a[a.index("--allowedTools") + 1].split(",")[-1], "mcp__ccfree__web_search")
        self.assertEqual(s._init_fields()["sdkMcpServers"], ["ccfree"])
        _, done = self.turn(s, c, "[[mcp]]")
        self.assertIn("plugin-demo-tool-box=", json.dumps(done, ensure_ascii=False) + " ".join(e.get("text", "") for e in c.of("text")))
        start, _ = self.turn(s, c, '[[tool: mcp__ccfree__web_search|{"query": "python 3.14"}]]')
        res = c.of("tool_result", start)[0]
        self.assertTrue(res["ok"])
        self.assertIn("https://python.org/a", res["out"]["text"])
        self.assertEqual(self.fake.calls[-1][2]["query"], "python 3.14")
        s2, _ = self.new("ds")                            # Anthropic's format: the engine's own WebSearch, no tool of ours
        self.assertTrue(s2.native)
        self.assertNotIn("--disallowedTools", s2.engine.argv)
        self.assertEqual(s2.self_names, [])
        self.assertNotIn("--mcp-config", s2.engine.argv)

    def test_without_anything_set_up_the_launch_is_as_before_except_websearch(self):
        s, c = self.new()
        a = s.engine.argv
        self.assertNotIn("--plugin-dir", a)
        self.assertNotIn("--mcp-config", a)
        self.assertIn("--disallowedTools", a)
        self.turn(s, c, "hi")


class Routes(unittest.TestCase):
    def test_library_and_websearch_routes(self):
        fake = FakeSearch()
        env = ServerEnv(search_post=fake.post, search_get=fake.get)
        try:
            api = env.api
            make_skill(os.path.join(env.root, "src"), "route-skill")
            st, js = api.get("/api/library")
            self.assertEqual((st, js), (200, {"skills": [], "plugins": []}))
            st, rep = api.post("/api/library/inspect", {"path": os.path.join(env.root, "src", "route-skill")})
            self.assertEqual((st, rep["kind"]), (200, "skill"))
            st, js = api.post("/api/library/install", {"stage": rep["stage"]})
            self.assertEqual((st, js["library"]["skills"][0]["name"]), (200, "route-skill"))
            st, js = api.post("/api/library/skill", {"name": "route-skill", "enabled": False})
            self.assertFalse(js["skills"][0]["enabled"])
            st, js = api.post("/api/library/inspect", {"url": "https://gitlab.com/o/r"})
            self.assertEqual((st, js.get("error", {}).get("code") if isinstance(js.get("error"), dict) else js.get("code")), (400, "bad_url"))
            st, js = api.post("/api/library/skill_remove", {"name": "route-skill"})
            self.assertEqual(js["skills"], [])
            st, js = api.post("/api/library/plugin", {"name": "nope", "enabled": True})
            self.assertEqual(st, 404)
            st, js = api.get("/api/websearch")
            self.assertEqual((st, js["ready"], [p["id"] for p in js["providers"]]), (200, False, ["bocha", "tavily", "brave", "searxng"]))
            api.post("/api/websearch/settings", {"provider": "tavily", "count": 3})
            st, js = api.post("/api/websearch/key", {"provider": "tavily", "key": "tvly-route-123456"})
            self.assertTrue(js["ready"])
            self.assertNotIn("tvly-route", json.dumps(js))
            st, js = api.post("/api/websearch/test", {})
            self.assertEqual((st, js["ok"], js["results"]), (200, True, 1))
            st, js = api.post("/api/websearch/settings", {"count": 99})
            self.assertEqual(st, 400)
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
