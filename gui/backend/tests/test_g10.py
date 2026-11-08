"""G10: slash commands, the "@" file list, context usage and compaction, your own names and pins (PROTOCOL.md 23)."""
import json
import os
import sys
import tempfile
import shutil
import unittest
import unittest.mock
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import ServerEnv, is_, until  # noqa: E402
from transcripts import Transcript, simple  # noqa: E402
from ccgui.filepick import FilePicker, score, walk  # noqa: E402
from ccgui.history import History  # noqa: E402
from ccgui.profiles import Profile  # noqa: E402
from ccgui.sidebar import SidebarStore, clean_title  # noqa: E402
from ccgui.translate import Translator  # noqa: E402

SID = "11111111-2222-4333-8444-555555555555"


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="g10-")
        self.s = SidebarStore(os.path.join(self.dir, "gui", "sidebar.json"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_names_pins_remove_prune(self):
        self.assertEqual(self.s.all(), ({}, {}), "no file yet: nothing")
        self.assertEqual(self.s.set("a", title="  我的\n 对话 "), {"title": "我的 对话", "pinned": False})
        self.assertEqual(self.s.set("a", pinned=True)["pinned"], True)
        first = self.s.all()[1]["a"]
        self.s.set("a", pinned=True)
        self.assertEqual(self.s.all()[1]["a"], first, "pinning again keeps the first pin time")
        self.s.set("b", title="x" * 300)
        self.assertEqual(len(self.s.title("b")), 100)
        self.assertEqual(self.s.set("a", title="")["title"], None, "'' = back to the automatic name")
        self.assertTrue(self.s.pinned("a"))
        self.s.set("a", pinned=False)
        self.assertFalse(self.s.pinned("a"))
        self.s.set("c", title="c", pinned=True)
        self.assertEqual(self.s.remove(["c"]), 1)
        self.assertEqual(self.s.remove(["c"]), 0)
        self.assertEqual(self.s.prune({"a"}), 1, "b had neither a transcript nor a session")
        self.assertEqual(self.s.all(), ({}, {}))

    def test_a_broken_file_reads_as_empty(self):
        os.makedirs(os.path.dirname(self.s.path))
        for bad in ("{", "[]", '{"titles": [1], "pinned": {"a": true, "b": "x"}}', '{"titles": {"a": 5}}'):
            with open(self.s.path, "w", encoding="utf-8") as f:
                f.write(bad)
            self.assertEqual(self.s.all(), ({}, {}), bad)
        self.assertEqual(clean_title(None), "")


class Picker(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="g10pick-")
        for rel in ("src/app.py", "src/util/helpers.py", "README.md", "docs/guide.md", ".git/config", "node_modules/x/index.js",
                    "endpoint.env", "conf/.env", "keys/id_rsa", "certs/server.pem", "a b/with space.txt", ".hidden/x.txt"):
            p = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_walk_skips_noise_and_key_files(self):
        got = {p for p, _ in walk(self.root)[0]}
        for want in ("src", "src/app.py", "src/util/helpers.py", "README.md", "a b/with space.txt", "keys", "certs"):
            self.assertIn(want, got)
        for never in (".git/config", "node_modules/x/index.js", "endpoint.env", "conf/.env", "keys/id_rsa", "certs/server.pem",
                      ".hidden/x.txt"):
            self.assertNotIn(never, got, never)

    def test_matching(self):
        fp = FilePicker()
        items = fp.find(self.root, "app")["items"]
        self.assertEqual(items[0]["path"], "src/app.py")
        self.assertEqual(fp.find(self.root, "sruh")["items"][0]["path"], "src/util/helpers.py", "a subsequence still matches")
        self.assertEqual([x for x in fp.find(self.root, "util")["items"] if x["dir"]][0]["path"], "src/util/")
        self.assertEqual(fp.find(self.root, "zzzz")["items"], [])
        self.assertLessEqual(len(fp.find(self.root, "", limit=3)["items"]), 3)
        self.assertLess(score("README.md", "readme.md"), score("docs/readme-old.md", "readme.md"))
        self.assertIsNone(score("abc", "abd"))

    def test_locating_a_dropped_file(self):
        fp = FilePicker()
        other = tempfile.mkdtemp(prefix="g10desk-")
        self.addCleanup(shutil.rmtree, other, True)

        def put(root, rel, body, mtime):
            full = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(body)
            os.utime(full, (mtime, mtime))
            return full
        put(self.root, "src/report.txt", "12345", 1700000000)
        put(self.root, "docs/report.txt", "abc", 1700000000)          # same name, other size
        desk = put(other, "sub/notes 1.txt", "hello", 1700000500)
        put(other, "x/endpoint.env", "k", 1700000000)
        loc = lambda name, size, ms, d=False: fp.locate(self.root, [other], name, size, ms, d)  # noqa: E731
        self.assertEqual(loc("report.txt", 5, 1700000000000), {"path": "src/report.txt", "where": "project"})
        self.assertEqual(loc("REPORT.TXT", 3, 1700000001500)["path"], "docs/report.txt", "name case and 1.5 s of clock are fine")
        self.assertEqual(loc("report.txt", 5, 1700000009000), {"reason": "not_found"}, "another time: another file")
        self.assertEqual(loc("notes 1.txt", 5, 1700000500000), {"path": os.path.normpath(desk), "where": os.path.basename(other)})
        self.assertEqual(loc("endpoint.env", 1, 1700000000000), {"reason": "secret"})
        self.assertEqual(loc("server.pem", 1, None), {"reason": "secret"})
        self.assertEqual(loc("../src/report.txt", 5, None), {"reason": "bad_name"})
        self.assertEqual(loc("", 5, None), {"reason": "bad_name"})
        self.assertEqual(loc("util", None, None, True), {"path": "src/util/", "where": "project", "dir": True})
        self.assertEqual(loc("sub", None, None, True), {"reason": "not_found"}, "a folder only in the project")
        put(self.root, "lib/util/x.py", "x", 1700000000)
        fp.forget()
        self.assertEqual(loc("util", None, None, True), {"reason": "ambiguous"})
        put(self.root, "b/report.txt", "12345", 1700000000)
        fp.forget()
        self.assertEqual(loc("report.txt", 5, None), {"reason": "ambiguous"}, "same name and size, no time: cannot tell")
        fp2 = FilePicker()
        self.assertEqual(fp2.locate(self.root, [other], "report.txt", 5, 1700000000000)["path"], "b/report.txt",
                         "the same time too: the shallower / first one")
        self.assertEqual(fp2.locate(None, [other], "util", None, None, True), {"reason": "not_found"})


class Translate(unittest.TestCase):
    def feed(self, tr, evs):
        out = []
        for e in evs:
            out += tr.feed(e)
        return out

    def test_compaction_title_and_command_output(self):
        tr = Translator()
        out = self.feed(tr, [
            {"type": "system", "subtype": "status", "status": "compacting"},
            {"type": "system", "subtype": "status", "status": None, "compact_result": "success"},
            {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto", "pre_tokens": 90000, "post_tokens": 9000}},
            {"type": "user", "message": {"role": "user", "content": "<local-command-stdout>Compacted </local-command-stdout>"}, "isReplay": True},
            {"type": "result", "subtype": "success", "num_turns": 0, "result": ""}])
        self.assertEqual([(e["type"], e.get("state")) for e in out],
                         [("compact", "running"), ("compact", "done"), ("compact", "boundary"), ("done", None)])
        self.assertEqual((out[2]["trigger"], out[2]["pre"], out[2]["post"]), ("auto", 90000, 9000))
        out = self.feed(tr, [{"type": "system", "subtype": "session_title_changed", "title": "新名字"},
                             {"type": "result", "subtype": "success", "num_turns": 0, "result": "Session renamed to: 新名字"}])
        self.assertEqual([e["type"] for e in out], ["title", "command_output", "done"])
        self.assertEqual(out[0]["title"], "新名字")
        # what 2.1.328 really sends for /context (g10_probe5): no echo, a made-up "<synthetic>" answer, the result repeats it
        t2 = Translator()
        out = self.feed(t2, [{"type": "system", "subtype": "init", "session_id": "x"},
                             {"type": "assistant", "message": {"id": "s1", "model": "<synthetic>", "content": [{"type": "text", "text": "## Context Usage"}]}},
                             {"type": "result", "subtype": "success", "num_turns": 0, "result": "## Context Usage"}])
        self.assertEqual([e["type"] for e in out if e["type"] in ("command_output", "text", "auto_turn", "done")], ["command_output", "done"])
        # an ordinary answer: its result repeats the text, which is NOT shown twice
        out = self.feed(tr, [{"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "hi"}]}},
                             {"type": "result", "subtype": "success", "num_turns": 1, "result": "hi"}])
        self.assertEqual([e["type"] for e in out], ["text", "done"])
        out = self.feed(tr, [{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "boom"}])
        self.assertEqual([e["type"] for e in out], ["done"], "a failed turn's result is not a command's output")
        self.assertEqual(self.feed(tr, [{"type": "system", "subtype": "status", "status": None, "compact_result": "failed",
                                         "compact_error": "too short"}])[0]["state"], "failed")


class Hist(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="g10hist-")
        self.h = History(self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_commands_and_their_output_in_a_recorded_conversation(self):
        t = Transcript(self.home).prompt("hello").say("hi")
        t.meta_prompt("<local-command-caveat>The command below was run directly in Claude Code</local-command-caveat>")
        t.prompt("<command-name>/context</command-name>\n            <command-message>context</command-message>\n"
                 "            <command-args></command-args>")
        t._line("system", subtype="local_command", content="<local-command-stdout>## Context Usage\n\n12k / 1m</local-command-stdout>",
                level="info", isMeta=False)
        t.prompt("next").say("done").save()
        evs = self.h.view(t.sid)["events"]
        kinds = [(e["type"], e.get("command")) for e in evs if e["type"] in ("user", "command_output", "done")]
        self.assertEqual(kinds, [("user", None), ("done", None), ("user", True), ("command_output", None), ("done", None),
                                 ("user", None), ("done", None)])
        out = [e for e in evs if e["type"] == "command_output"][0]
        self.assertEqual(out["text"], "## Context Usage\n\n12k / 1m")
        self.assertEqual(self.h.meta(t.sid)["title"], "hello", "a command is not the conversation's title")

    def test_your_own_name_wins_and_is_searchable(self):
        t = simple(self.home, "first question", "answer")
        t2 = Transcript(self.home).prompt("other").say("x").title("custom-title", "engine name").save()
        names = {t.sid: "我的名字"}
        self.h.names = lambda: names
        self.assertEqual((self.h.meta(t.sid)["title"], self.h.meta(t.sid)["named"]), ("我的名字", True))
        self.assertEqual(self.h.meta(t2.sid)["title"], "engine name")
        self.assertEqual([x["id"] for x in self.h.list("我的名字")], [t.sid])
        names[t2.sid] = "mine too"
        self.assertEqual(self.h.meta(t2.sid)["title"], "mine too", "wins over the engine's /rename too")
        self.h.names = lambda: 1 / 0
        self.assertEqual(self.h.meta(t.sid)["title"], "first question", "a broken names file does not hide the history")


class Profiles(unittest.TestCase):
    def test_context_window_becomes_the_engines_window(self):
        self.assertEqual(Profile(id="a", name="a", context_window=128000).launch_args()[-2:], ["--autocompact", "128000"])
        self.assertEqual(Profile(id="a", name="a", context_window=32000).launch_args()[-2:], ["--autocompact", "100000"],
                         "the engine refuses less than 100,000")
        self.assertEqual(Profile(id="a", name="a", context_window=128000, autocompact=150000).launch_args()[-2:],
                         ["--autocompact", "150000"], "an explicit autocompact wins")
        self.assertEqual(Profile(id="a", name="a").launch_args()[-2:], ["--autocompact", "auto"],
                         "always given: the engine's /autocompact writes settings.json, a launch without the flag takes it")
        p = Profile(id="a", name="a", context_window=200000)
        self.assertEqual(p.launch_args(150000)[-2:], ["--autocompact", "150000"], "the conversation's own window")
        self.assertEqual(p.launch_args(900000)[-2:], ["--autocompact", "200000"], "never more than the model takes")
        self.assertEqual(p.launch_args(5)[-2:], ["--autocompact", "100000"])
        self.assertEqual((p.window_cap(), Profile(id="b", name="b").window_cap()), (200000, 1000000))


class Api(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        self.cwd = os.path.join(self.env.root, "work", "proj")
        os.makedirs(os.path.join(self.cwd, "src"), exist_ok=True)
        for rel in ("src/main.py", "notes.txt", "endpoint.env"):
            with open(os.path.join(self.cwd, *rel.split("/")), "w", encoding="utf-8") as f:
                f.write("x")

    def tearDown(self):
        self.env.close()

    def create(self, **body):
        body.setdefault("cwd", self.cwd)
        st, js = self.api.post("/api/sessions", body)
        self.assertEqual(st, 201, js)
        sid = js["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 20))
        return sid

    def say(self, sid, text):
        st, js = self.api.post("/api/sessions/%s/message" % sid, {"text": text})
        return st, js

    def test_slash_commands(self):
        sid = self.create()
        sse = self.env.sse(sid)
        st, js = self.api.get("/api/sessions/%s/commands" % sid)
        self.assertEqual(st, 200)
        names = [c["name"] for c in js["commands"]]
        self.assertIn("compact", names)
        self.assertEqual([c for c in js["commands"] if c["name"] == "compact"][0]["hint"], "<optional custom summarization instructions>")
        self.assertEqual(self.say(sid, "/context")[0], 202)
        sse.read_until(is_("done"))
        user = [e for e in sse.events if e["type"] == "user"][-1]
        self.assertTrue(user.get("command"))
        out = [e for e in sse.events if e["type"] == "command_output"]
        self.assertTrue(out and out[0]["text"].startswith("## Context Usage"), [e["type"] for e in sse.events])
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["title"], "", "a command is not the title")
        n = len(sse.events)
        self.say(sid, "/compact")
        sse.read_until(lambda e: e["type"] == "done" and sse.events.index(e) >= n)
        self.assertEqual([e.get("state") for e in sse.events[n:] if e["type"] == "compact"], ["running", "done", "boundary"])
        st, js = self.say(sid, "/clear")
        self.assertEqual((st, js["error"]["code"]), (400, "use_new_chat"))

    def test_a_typed_rename_is_remembered(self):
        sid = self.create()
        sse = self.env.sse(sid)
        self.say(sid, "/rename 手动名字")
        sse.read_until(is_("title", title="手动名字"))
        self.assertTrue(until(lambda: self.env.manager.sidebar.title(sid) == "手动名字", 5))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["title"], "手动名字")

    def test_context_usage(self):
        sid = self.create()
        st, js = self.api.get("/api/sessions/%s/context" % sid)
        self.assertEqual(st, 200, js)
        self.assertEqual((js["max"], js["limit_known"], js["auto"]), (1000000, False, True))
        self.assertEqual([c["id"] for c in js["categories"]][:2], ["system_prompt", "system_tools"])
        self.assertNotIn("gridRows", json.dumps(js))
        self.assertEqual(self.api.get("/api/sessions/00000000-0000-4000-8000-000000000000/context")[0], 404)

    def test_file_list(self):
        sid = self.create()
        st, js = self.api.get("/api/sessions/%s/files?q=%s" % (sid, urllib.parse.quote("main")))
        self.assertEqual(st, 200, js)
        self.assertEqual(js["items"][0]["path"], "src/main.py")
        st, js = self.api.get("/api/sessions/%s/files" % sid)
        paths = [x["path"] for x in js["items"]]
        self.assertIn("notes.txt", paths)
        self.assertNotIn("endpoint.env", paths)

    def test_rename_and_pin(self):
        a = simple(self.env.home, "alpha question", "x", cwd=self.cwd)
        b = simple(self.env.home, "beta question", "y", cwd=self.cwd, start="2026-11-20T09:00:00.000Z")
        ids = lambda: [x["id"] for x in self.api.get("/api/history")[1]["items"]]       # noqa: E731
        self.assertEqual(ids(), [b.sid, a.sid])
        st, js = self.api.post("/api/sidebar/" + a.sid, {"pinned": True})
        self.assertEqual((st, js["pinned"]), (200, True), js)
        self.assertEqual(ids(), [a.sid, b.sid], "pinned first")
        st, js = self.api.post("/api/sidebar/" + a.sid, {"title": "改过的名字"})
        self.assertEqual((js["title"], js["shown"]), ("改过的名字", "改过的名字"))
        items = {x["id"]: x for x in self.api.get("/api/history")[1]["items"]}
        self.assertEqual((items[a.sid]["title"], items[a.sid]["named"], bool(items[a.sid]["pinned"])), ("改过的名字", True, True))
        self.assertEqual([x["id"] for x in self.api.get("/api/history?q=" + urllib.parse.quote("改过"))[1]["items"]], [a.sid])
        st, hd, body = self.api.req("GET", "/api/history/%s/export" % a.sid)
        self.assertIn("改过的名字", urllib.parse.unquote(hd.get("content-disposition", "")))
        self.assertEqual(self.api.post("/api/sidebar/" + a.sid, {"title": ""})[1]["shown"], "alpha question")
        for bad in ({}, {"title": 5}, {"pinned": "yes"}):
            self.assertEqual(self.api.post("/api/sidebar/" + a.sid, bad)[0], 400, bad)
        self.assertEqual(self.api.post("/api/sidebar/00000000-0000-4000-8000-000000000000", {"pinned": True})[0], 404)
        self.assertEqual(self.api.req("DELETE", "/api/history/" + a.sid)[0], 200)
        self.assertEqual(self.env.manager.sidebar.all(), ({}, {}), "deleting forgets the name and the pin")

    def test_renaming_an_open_conversation_updates_it_live(self):
        sid = self.create()
        sse = self.env.sse(sid)
        self.say(sid, "[[say: hi]] hello there")
        sse.read_until(is_("done"))
        self.api.post("/api/sidebar/" + sid, {"title": "新标题"})
        sse.read_until(is_("title", title="新标题"))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["title"], "新标题")
        self.api.post("/api/sidebar/" + sid, {"title": ""})
        sse.read_until(is_("title", title="[[say: hi]] hello there"))

    def test_lists_before_a_conversation_runs(self):
        st, js = self.api.get("/api/files?q=notes")
        self.assertEqual(st, 200, js)
        self.assertEqual(js["root"], os.path.abspath(self.env.manager.cfg.work_dir))
        a = simple(self.env.home, "alpha question", "x", cwd=self.cwd)
        st, js = self.api.get("/api/files?q=main&sid=" + a.sid)          # a recorded one: its own folder
        self.assertEqual((st, js["items"][0]["path"]), (200, "src/main.py"), js)
        self.assertEqual(self.api.get("/api/files?sid=00000000-0000-4000-8000-000000000000")[0], 404)
        self.assertEqual(self.api.get("/api/files?sid=..%2F..")[0], 400)
        self.assertEqual(self.api.get("/api/commands")[1]["commands"], [])
        sid = self.create()
        self.assertIn("compact", [c["name"] for c in self.api.get("/api/commands")[1]["commands"]])
        self.api.post("/api/sidebar/" + sid, {"pinned": True})
        snap = [s for s in self.api.get("/api/state")[1]["sessions"] if s["id"] == sid][0]
        self.assertTrue(snap["pinned"])

    def test_locating_dropped_files(self):
        home = tempfile.mkdtemp(prefix="g10up-")                     # never the real Desktop / Downloads
        self.addCleanup(shutil.rmtree, home, True)
        os.makedirs(os.path.join(home, "Downloads"))
        dl = os.path.join(home, "Downloads", "paper.md")
        with open(dl, "w", encoding="utf-8") as f:
            f.write("abc")
        st_dl = os.stat(dl)
        st_m = os.stat(os.path.join(self.cwd, "src", "main.py"))
        a = simple(self.env.home, "alpha question", "x", cwd=self.cwd)
        files = [{"name": "main.py", "size": st_m.st_size, "mtime": st_m.st_mtime * 1000},
                 {"name": "paper.md", "size": st_dl.st_size, "mtime": int(st_dl.st_mtime * 1000)},
                 {"name": "endpoint.env", "size": 1, "mtime": None}, {"name": "src", "dir": True}, {"name": "nope.txt", "size": 1}, 5]
        with unittest.mock.patch.dict(os.environ, {"USERPROFILE": home}):
            st, js = self.api.post("/api/locate", {"sid": a.sid, "files": files})
            self.assertEqual(st, 200, js)
            self.assertEqual(js["items"], [{"path": "src/main.py", "where": "project"}, {"path": dl, "where": "Downloads"},
                                           {"reason": "secret"}, {"path": "src/", "where": "project", "dir": True},
                                           {"reason": "not_found"}, {"reason": "bad_name"}])
            st, js = self.api.post("/api/locate", {"files": files[1:2]})        # no conversation yet: the work dir + Downloads
            self.assertEqual((st, js["items"][0]["where"]), (200, "Downloads"), js)
            self.assertEqual(self.api.post("/api/locate", {"sid": "00000000-0000-4000-8000-000000000000", "files": files})[0], 404)
            self.assertEqual(self.api.post("/api/locate", {"sid": "../x", "files": files})[0], 400)
            self.assertEqual(self.api.post("/api/locate", {"files": []})[0], 400)
            self.assertEqual(self.api.post("/api/locate", {"files": "main.py"})[0], 400)
            self.assertEqual(self.api.post("/api/locate", {"files": files[:1] * 21})[0], 400)

    def test_the_auto_compact_window_of_a_conversation(self):
        sid = self.create()
        js = self.api.get("/api/sessions/%s/context" % sid)[1]
        self.assertEqual((js["max"], js["chosen"], js["default"], js["cap"]), (1000000, None, "auto", 1000000), js)
        self.assertIn("lists", js)
        sse = self.env.sse(sid) if hasattr(self.env, "sse") else None
        st, r = self.api.post("/api/sessions/%s/window" % sid, {"window": 200000})
        self.assertEqual((st, r.get("window"), r.get("restart")), (200, 200000, True), r)
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 30))
        self.assertTrue(until(lambda: self.api.get("/api/sessions/%s/context" % sid)[1].get("max") == 200000, 20),
                        "the engine was restarted with --autocompact 200000")
        js = self.api.get("/api/sessions/%s/context" % sid)[1]
        self.assertEqual((js["threshold"], js["chosen"]), (167000, 200000))
        self.assertEqual(self.env.manager.sidebar.window(sid), 200000, "remembered for the next time it is opened")
        self.assertEqual(self.api.post("/api/sessions/%s/window" % sid, {"window": 200000})[1].get("restart"), False)
        for bad in (99999, 1000001, "lots", True, 1.5e5):
            self.assertEqual(self.api.post("/api/sessions/%s/window" % sid, {"window": bad})[0], 400, bad)
        st, r = self.api.post("/api/sessions/%s/window" % sid, {"window": "auto"})
        self.assertEqual((st, r.get("window")), (200, None))
        self.assertIsNone(self.env.manager.sidebar.window(sid))
        self.assertTrue(until(lambda: self.api.get("/api/sessions/%s/context" % sid)[1].get("max") == 1000000, 30))
        a = simple(self.env.home, "alpha question", "x", cwd=self.cwd)               # a recorded one, reopened later
        self.env.manager.sidebar.set_window(a.sid, 300000)
        st, js = self.api.post("/api/sessions", {"resume": a.sid})
        self.assertEqual(st, 201, js)
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + a.sid)[1]["state"] == "idle", 30))
        self.assertEqual(self.api.get("/api/sessions/%s/context" % a.sid)[1]["max"], 300000, "its window again")
        st, js = self.api.post("/api/sessions", {"cwd": self.cwd, "window": 150000, "incognito": True})
        self.assertEqual(st, 201, js)
        inc = js["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + inc)[1]["state"] == "idle", 30))
        self.assertEqual(self.api.get("/api/sessions/%s/context" % inc)[1]["max"], 150000, "chosen before it started")
        self.assertIsNone(self.env.manager.sidebar.window(inc), "incognito: never written down")

    def test_an_incognito_name_is_never_written_down(self):
        sid = self.create(incognito=True)
        sse = self.env.sse(sid)
        st, js = self.api.post("/api/sidebar/" + sid, {"title": "秘密名字"})
        self.assertEqual((st, js["shown"]), (200, "秘密名字"), js)
        sse.read_until(is_("title", title="秘密名字"))
        self.assertEqual(self.api.post("/api/sidebar/" + sid, {"pinned": True})[0], 400)
        self.say(sid, "/rename 另一个")
        sse.read_until(is_("title", title="另一个"))
        self.assertEqual(self.env.manager.sidebar.all(), ({}, {}))
        self.assertFalse(os.path.exists(self.env.manager.sidebar.path) and "秘密" in open(self.env.manager.sidebar.path, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
