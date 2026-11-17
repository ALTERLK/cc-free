"""History: the index / search / read-only view / Markdown export of the engine's transcripts, and the (only) delete code."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from support import RUN
from transcripts import Transcript, simple

from ccgui import history as H
from ccgui.history import History, HistoryError, classify_user, read_engine_settings, to_markdown, ts_ms, write_cleanup_days

HERE = os.path.dirname(os.path.abspath(__file__))
REAL = os.path.join(HERE, "fixtures", "transcript.real.jsonl")


def junction(link, target):
    """A folder link: a junction on Windows, a symbolic link on macOS / Linux."""
    if os.name != "nt":
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False
    r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
    return r.returncode == 0


class Base(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="hist-", dir=RUN)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.outside = os.path.join(self.tmp, "outside")                       # something a delete must never reach
        os.makedirs(self.outside)
        self.canary = os.path.join(self.outside, "canary.txt")
        with open(self.canary, "w", encoding="utf-8") as fh:
            fh.write("keep me")
        self.links = []
        self.h = History(self.home)

    def tearDown(self):
        for ln in self.links:
            try:
                os.rmdir(ln)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def link(self, link, target):
        if not junction(link, target):
            self.skipTest("cannot create a junction here")
        self.links.append(link)

    def canary_ok(self):
        with open(self.canary, encoding="utf-8") as fh:
            return fh.read() == "keep me"

    def ids(self, q=""):
        return [x["id"] for x in self.h.list(q)]


class Helpers(unittest.TestCase):
    def test_timestamps(self):
        self.assertEqual(ts_ms("2026-11-19T09:22:26.347Z"), 1795080146347)
        self.assertEqual(ts_ms("2026-11-19T09:22:26Z"), 1795080146000)
        self.assertEqual(ts_ms("2026-11-19T09:22:26.5Z"), 1795080146500)
        for bad in (None, "", "yesterday", 5, "2026-13-45T99:99:99Z"):
            self.assertEqual(ts_ms(bad), 0, bad)

    def test_which_user_lines_are_prompts(self):
        def u(content, **kw):
            return dict({"type": "user", "message": {"role": "user", "content": content}}, **kw)
        self.assertEqual(classify_user(u("hello")), ("prompt", "hello"))
        self.assertEqual(classify_user(u([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}])), ("prompt", "ab"))
        self.assertEqual(classify_user(u([{"type": "tool_result", "tool_use_id": "x", "content": "ok"}])), ("results", None))
        self.assertEqual(classify_user(u("[Request interrupted by user]"))[0], "interrupt")
        self.assertEqual(classify_user(u([{"type": "text", "text": "[Request interrupted by user for tool use]"}]))[0], "interrupt")
        self.assertEqual(classify_user(u("x", isMeta=True))[0], "hidden")
        self.assertEqual(classify_user(u("This session is being continued...", isCompactSummary=True))[0], "compact")
        # G10: a slash command you typed is shown as what you typed; its tag-only leftovers stay hidden
        self.assertEqual(classify_user(u("<command-name>/compact</command-name>\n<command-message>compact</command-message>\n"
                                         "<command-args></command-args>")), ("command", "/compact"))
        self.assertEqual(classify_user(u("<command-message>init</command-message>\n<command-name>/init</command-name>")),
                         ("command", "/init"))
        self.assertEqual(classify_user(u("<command-name>/rename</command-name><command-args> 新 名字 </command-args>")),
                         ("command", "/rename 新 名字"))
        for hidden in ("   ", "", "<system-reminder>x</system-reminder>", "<command-name></command-name>",
                       "<local-command-stdout>x</local-command-stdout>", "Caveat: The messages below were generated"):
            self.assertEqual(classify_user(u(hidden))[0], "hidden", hidden)
        self.assertEqual(classify_user({"type": "user", "message": {"role": "user", "content": 5}})[0], "hidden")
        note = "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n</task-notification>"
        self.assertEqual(classify_user(u(note, turnOrigin="task_notification"))[0], "task", "written by the engine, not a person")
        self.assertEqual(classify_user(u(note))[0], "task")


class Index(Base):
    def test_lists_exactly_what_is_on_disk_newest_first(self):
        a = simple(self.home, "first", start="2026-11-18T09:00:00.000Z", cwd=r"E:\cc-free\work\a")
        b = simple(self.home, "second", start="2026-11-19T09:00:00.000Z", cwd=r"E:\cc-free\work\b")
        c = simple(self.home, "third", start="2026-11-17T09:00:00.000Z", cwd=r"E:\cc-free\work\a")
        items = self.h.list()
        self.assertEqual([x["id"] for x in items], [b.sid, a.sid, c.sid])
        for it, t in zip(items, (b, a, c)):
            self.assertEqual(it["cwd"], t.cwd)
            self.assertEqual(it["file"], os.path.join("projects", t.folder, t.sid + ".jsonl"))
            self.assertEqual(it["size"], os.path.getsize(t.path))
            self.assertTrue(os.path.isfile(os.path.join(self.home, it["file"])), "every listed file really exists")
            self.assertNotIn("chunks", it)
        on_disk = sorted(os.path.splitext(f)[0] for _r, _d, fs in os.walk(os.path.join(self.home, "projects")) for f in fs)
        self.assertEqual(sorted(x["id"] for x in items), on_disk)

    def test_title_counts_model_and_time(self):
        t = Transcript(self.home, model="deepseek-x", start="2026-11-19T09:00:00.000Z")
        t.prompt("  line one\n\n   line two   with   spaces " + "z" * 100).say("ok")
        c = t.call("Bash", {"command": "ls"})
        t.result(c, {"stdout": "a", "stderr": "", "interrupted": False}, "a")
        t.call("Read", {"file_path": "x.py"})
        t.prompt("second prompt", as_list=True).say("fine")
        t.save()
        it = self.h.list()[0]
        self.assertEqual(it["title"], "line one line two with spaces " + "z" * 30)
        self.assertEqual(len(it["title"]), 60)
        self.assertEqual((it["turns"], it["tools"], it["model"]), (2, 2, "deepseek-x"))
        self.assertEqual(it["created"], ts_ms("2026-11-19T09:00:02.250Z"))
        self.assertEqual(it["updated"], ts_ms("2026-11-19T09:00:14.250Z"), "the last of the seven lines")

    def test_only_what_a_person_typed_counts_as_a_prompt(self):
        t = Transcript(self.home).meta_prompt("hidden meta").prompt("<system-reminder>x</system-reminder>")
        t.sidechain("a sub-agent talking").prompt("the real one").say("a").interrupt().compact_summary().api_error("API Error: 400")
        t.save()
        it = self.h.list()[0]
        self.assertEqual((it["title"], it["turns"]), ("the real one", 1))
        self.assertEqual(it["model"], "m1", "the synthetic model of an error line is not the model")

    def test_titles_written_by_the_engine_win(self):
        a = Transcript(self.home).prompt("typed").title("ai-title", "AI 起的标题").save()
        b = Transcript(self.home).prompt("typed").title("ai-title", "AI").title("custom-title", "我改的名字").save()
        c = Transcript(self.home).prompt("typed").raw('{"type":"custom-title","customTitle":5}').save()
        got = {x["id"]: x["title"] for x in self.h.list()}
        self.assertEqual((got[a.sid], got[b.sid], got[c.sid]), ("AI 起的标题", "我改的名字", "typed"))

    def test_bookkeeping_and_damaged_lines_do_not_matter(self):
        t = Transcript(self.home).bookkeeping().prompt("hello").raw("{not json at all").raw('{"parentUuid": 1, "type": ').say("hi")
        t.raw("").raw("[1,2,3]").raw('{"parentUuid":null,"type":"user","message":5}').save()
        it = self.h.list()[0]
        self.assertEqual((it["title"], it["turns"]), ("hello", 1))

    def test_other_files_and_folders_are_ignored(self):
        t = simple(self.home, "real")
        folder = os.path.dirname(t.path)
        for name in ("agent-12345.jsonl", "notes.txt", t.sid + ".jsonl.bak", "memory.jsonl", "not-a-uuid-at-all-0000-000000000000.jsonl"):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"parentUuid": None, "type": "user", "message": {"content": "no"}}))
        os.makedirs(os.path.join(folder, "11111111-1111-1111-1111-111111111111.jsonl"))          # a folder with a transcript's name
        with open(os.path.join(self.home, "projects", "stray.jsonl"), "w", encoding="utf-8") as fh:  # directly in projects: not a project
            fh.write("x")
        self.assertEqual(self.ids(), [t.sid])

    def test_a_project_folder_that_is_a_junction_is_not_followed(self):
        evil = Transcript(self.outside, cwd=r"E:\cc-free\work\evil").prompt("outside").say("x").save()
        os.makedirs(os.path.join(self.home, "projects"))
        self.link(os.path.join(self.home, "projects", "evil"), os.path.dirname(evil.path))
        simple(self.home, "mine")
        self.assertEqual([x["title"] for x in self.h.list()], ["mine"])
        with self.assertRaises(KeyError):
            self.h.delete(evil.sid)
        self.assertTrue(os.path.isfile(evil.path))

    def test_changes_on_disk_show_up(self):
        t = simple(self.home, "one")
        self.assertEqual(self.h.list()[0]["turns"], 1)
        t.prompt("two").say("again").save()
        it = self.h.list()[0]
        self.assertEqual((it["turns"], it["size"]), (2, os.path.getsize(t.path)))
        os.remove(t.path)
        self.assertEqual(self.h.list(), [])

    def test_empty_and_unreadable_files_are_listed_not_fatal(self):
        e = Transcript(self.home).save()
        e.lines = []
        open(e.path, "w").close()
        g = Transcript(self.home)
        os.makedirs(os.path.dirname(g.path), exist_ok=True)
        with open(g.path, "wb") as fh:
            fh.write(b"\xff\xfe\x00garbage\n" * 20)
        got = {x["id"]: x for x in self.h.list()}
        self.assertEqual({k: (v["title"], v["turns"]) for k, v in got.items()}, {e.sid: ("", 0), g.sid: ("", 0)})

    def test_the_same_session_in_two_folders_is_one_entry(self):
        a = simple(self.home, "old copy", sid="aaaaaaaa-1111-2222-3333-444444444444", cwd=r"E:\cc-free\work\a")
        os.utime(a.path, (1700000000, 1700000000))
        b = simple(self.home, "new copy", sid=a.sid, cwd=r"E:\cc-free\work\b")
        self.assertEqual([x["title"] for x in self.h.list()], ["new copy"])
        out = self.h.delete(a.sid)                                               # a delete removes both files
        self.assertFalse(os.path.exists(a.path) or os.path.exists(b.path))
        self.assertEqual(len([r for r in out["removed"] if r.endswith(".jsonl")]), 2)

    def test_no_projects_folder_at_all(self):
        self.assertEqual(self.h.list(), [])
        self.assertEqual(self.h.stats(), {"count": 0, "bytes": 0})
        self.assertIsNone(self.h.view("11111111-1111-1111-1111-111111111111"))

    def test_stats(self):
        a, b = simple(self.home, "a"), simple(self.home, "b")
        self.assertEqual(self.h.stats(), {"count": 2, "bytes": os.path.getsize(a.path) + os.path.getsize(b.path)})


class Search(Base):
    def setUp(self):
        super().setUp()
        t = Transcript(self.home, cwd=r"E:\cc-free\work\calc").prompt("请帮我写一个计算器 Calculator").say("好的，先看看 Parser 模块")
        c = t.call("Bash", {"command": "pytest -q tests/test_parser.py"})
        t.result(c, {"stdout": "3 passed", "stderr": "", "interrupted": False}, "3 passed").save()
        self.calc = t
        self.web = simple(self.home, "build a website", "Sure, using Flask", cwd=r"E:\cc-free\work\web")

    def test_words_are_and_ed_and_case_insensitive(self):
        self.assertEqual(self.ids("calculator"), [self.calc.sid])
        self.assertEqual(self.ids("CALCULATOR parser"), [self.calc.sid])
        self.assertEqual(self.ids("calculator flask"), [], "both words must be somewhere in the same conversation")
        self.assertEqual(self.ids("flask WEBSITE"), [self.web.sid])
        self.assertEqual(sorted(self.ids("   ")), sorted(self.ids("")), "a blank query is no query")
        self.assertEqual(len(self.ids("")), 2)

    def test_chinese_answers_and_tool_commands_are_searched(self):
        self.assertEqual(self.ids("计算器"), [self.calc.sid])
        self.assertEqual(self.ids("先看看"), [self.calc.sid])
        self.assertEqual(self.ids("pytest"), [self.calc.sid], "tool names and their commands are indexed")
        self.assertEqual(self.ids("test_parser"), [self.calc.sid])
        self.assertEqual(self.ids("3 passed"), [], "tool OUTPUT is not indexed")

    def test_snippet_and_hits(self):
        it = self.h.list("parser")[0]
        self.assertEqual(it["snippet"]["role"], "assistant")
        self.assertIn("Parser", it["snippet"]["text"])
        self.assertGreaterEqual(it["hits"], 2)
        self.assertNotIn("snippet", self.h.list()[0], "no query, no snippet")

    def test_a_title_match_without_a_body_match_has_no_snippet(self):
        t = Transcript(self.home).prompt("x").say("y").title("custom-title", "needle-in-the-title").save()
        got = [x for x in self.h.list("needle") if x["id"] == t.sid]
        self.assertEqual(len(got), 1)
        self.assertIsNone(got[0]["snippet"])

    def test_limits(self):
        self.assertEqual(self.h.list("a" * 5000), [])
        many = " ".join(["calculator"] * 30)                                        # only the first 8 words count
        self.assertEqual(self.ids(many), [self.calc.sid])

    def test_the_index_has_a_size_cap(self):
        big = Transcript(self.home).prompt("start " + "filler " * 5000)
        for i in range(60):
            big.say("pad%d " % i + "word " * 2000)
        big.say("last-sentence-zzz").save()
        rec = self.h._records()[big.sid]
        self.assertLessEqual(sum(len(c[1]) for c in rec["chunks"]), H.MAX_INDEX_CHARS)
        self.assertEqual(self.ids("start"), [big.sid])
        self.assertEqual(self.ids("last-sentence-zzz"), [], "text beyond the cap is simply not searchable")


class View(Base):
    def rich(self):
        t = Transcript(self.home, cwd=r"E:\cc-free\work\demo")
        t.prompt("fix the bug")
        t.think("let me look")
        t.say("I will run the tests", mid="msg_a")
        c1 = t.call("Bash", {"command": "pytest -q"}, tid="toolu_bash", mid="msg_b")
        t.result(c1, {"stdout": "1 failed", "stderr": "warn", "interrupted": False}, "1 failed")
        c2 = t.call("Read", {"file_path": r"E:\cc-free\work\demo\a.py"}, tid="toolu_read", mid="msg_c")
        t.result(c2, {"type": "text", "file": {"filePath": r"E:\cc-free\work\demo\a.py", "content": "x = 1\n", "numLines": 1, "startLine": 1}}, "x = 1")
        c3 = t.call("Edit", {"file_path": "a.py", "old_string": "x = 1", "new_string": "x = 2"}, tid="toolu_edit", mid="msg_d")
        t.result(c3, {"filePath": "a.py", "oldString": "x = 1", "newString": "x = 2", "originalFile": "x = 1\n", "replaceAll": False,
                      "structuredPatch": [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-x = 1", "+x = 2"]}]}, "ok")
        c4 = t.call("Write", {"file_path": "b.py", "content": "y"}, tid="toolu_write", mid="msg_e")
        t.result(c4, "The user doesn't want to proceed", "The user doesn't want to proceed", error=True, decision="reject")
        t.interrupt(for_tool=True)
        t.prompt("try again").say("done")
        return t.save()

    def test_a_transcript_becomes_the_events_of_a_live_session(self):
        t = self.rich()
        v = self.h.view(t.sid)
        evs = v["events"]
        self.assertEqual(v["omitted"], 0)
        self.assertEqual([e["type"] for e in evs], ["user", "thinking", "text", "tool", "tool_result", "tool", "tool_result", "tool",
                                                   "tool_result", "tool", "tool_result", "notice", "done", "user", "text", "done"])
        self.assertTrue(all(e.get("hist") for e in evs if e["type"] == "done"), "every turn ends with a 'done' (its footer)")
        self.assertTrue(all(isinstance(e["t"], int) and e["t"] > 0 for e in evs))
        self.assertEqual([e["t"] for e in evs], sorted(e["t"] for e in evs))
        self.assertEqual(evs[0]["text"], "fix the bug")
        self.assertEqual(evs[1]["text"], "let me look")
        calls = {e["id"]: e for e in evs if e["type"] == "tool"}
        self.assertEqual(calls["toolu_bash"]["name"], "Bash")
        self.assertEqual(calls["toolu_bash"]["input"], {"command": "pytest -q"})
        for tid, kind in (("toolu_bash", "bash"), ("toolu_read", "read"), ("toolu_edit", "edit")):
            res = [e for e in evs if e["type"] == "tool_result" and e["id"] == tid][0]
            self.assertEqual(res["out"]["kind"], kind, tid)
            self.assertTrue(res["ok"])
            self.assertEqual(res["dur_ms"], 2000, "each line is 2 s after the previous one in the builder")
        edit = [e for e in evs if e["type"] == "tool_result" and e["id"] == "toolu_edit"][0]["out"]
        self.assertEqual((edit["add"], edit["dele"]), (1, 1))
        bash = [e for e in evs if e["type"] == "tool_result" and e["id"] == "toolu_bash"][0]["out"]
        self.assertEqual((bash["stdout"], bash["stderr"]), ("1 failed", "warn"))
        denied = [e for e in evs if e["type"] == "tool_result" and e["id"] == "toolu_write"][0]
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["perm"]["decision"], "deny", "the transcript says reject, the live stream and the view say deny")
        self.assertEqual(denied["out"]["kind"], "text", "a string toolUseResult is shown as text")
        allowed = [e for e in evs if e["type"] == "tool_result" and e["id"] == "toolu_bash"][0]
        self.assertEqual(allowed["perm"]["decision"], "allow")
        self.assertEqual([e for e in evs if e["type"] == "notice"][0]["text"], "已停止")
        self.assertEqual(v["meta"]["id"], t.sid)

    def test_errors_compaction_and_sub_agents(self):
        t = Transcript(self.home).prompt("go").sidechain("secret sub-agent text").compact_summary().api_error("API Error: 500 upstream").save()
        evs = self.h.view(t.sid)["events"]
        self.assertEqual([(e["type"], e.get("level")) for e in evs], [("user", None), ("compact", None), ("notice", "err"), ("done", None)])
        self.assertEqual(evs[1]["state"], "boundary")
        self.assertIn("API Error: 500", evs[2]["text"])
        self.assertNotIn("secret sub-agent", json.dumps(evs))

    def test_background_agents_and_the_turn_that_answers_them(self):
        t = Transcript(self.home).prompt("look around")
        c = t.call("Agent", {"description": "check tests", "prompt": "p", "subagent_type": "general-purpose"}, tid="toolu_ag")
        t.result(c, {"isAsync": True, "status": "async_launched", "agentId": "a1", "description": "check tests"},
                 "Async agent launched successfully.")
        t.say("started it")
        t.prompt("<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_ag</tool-use-id>\n<status>completed</status>\n"
                 '<summary>Agent "check tests" finished</summary>\n<result>all good</result>\n</task-notification>',
                 turnOrigin="task_notification")
        t.say("the agent says all good")
        c2 = t.call("Agent", {"description": "never ends", "prompt": "p"}, tid="toolu_ag2")
        t.result(c2, {"isAsync": True, "status": "async_launched", "agentId": "a2", "description": "never ends"},
                 "Async agent launched successfully.")
        t.save()
        evs = self.h.view(t.sid)["events"]
        self.assertEqual([e["type"] for e in evs], ["user", "tool", "tool_result", "task", "text", "done", "task", "auto_turn", "text",
                                                   "tool", "tool_result", "task", "done", "task"])
        self.assertTrue(evs[2]["out"]["background"])
        self.assertEqual([(e["status"], e["tool_id"], e["description"]) for e in evs if e["type"] == "task"],
                         [("running", "toolu_ag", "check tests"), ("completed", "toolu_ag", "check tests"),
                          ("running", "toolu_ag2", "never ends"), ("stopped", "toolu_ag2", "never ends")])
        self.assertEqual([e for e in evs if e["type"] == "auto_turn"][0]["after"], ["check tests"])
        self.assertEqual((self.h.list()[0]["title"], self.h.list()[0]["turns"]), ("look around", 1), "the notification is no prompt")

    def test_big_strings_are_clipped_for_the_view(self):
        t = Transcript(self.home).prompt("x")
        c = t.call("Bash", {"command": "cat big"})
        t.result(c, {"stdout": "L" * 50000, "stderr": "", "interrupted": False}, "L" * 50000).save()
        out = [e for e in self.h.view(t.sid)["events"] if e["type"] == "tool_result"][0]["out"]
        self.assertLess(len(out["stdout"]), H.SHOW_CLIP + 100)
        self.assertIn("已截断", out["stdout"])

    def test_a_long_conversation_shows_its_latest_turns_from_a_turn_boundary(self):
        old = H.MAX_EVENTS
        H.MAX_EVENTS = 12
        try:
            t = Transcript(self.home)
            for i in range(10):
                t.prompt("question %d" % i)
                c = t.call("Bash", {"command": "echo %d" % i})
                t.result(c, {"stdout": str(i), "stderr": "", "interrupted": False}, str(i))
                t.say("answer %d" % i)
            t.save()
            v = self.h.view(t.sid)
        finally:
            H.MAX_EVENTS = old
        self.assertEqual(len(v["events"]) + v["omitted"], 50, "user + call + result + answer + done, ten times")
        self.assertGreater(v["omitted"], 0)
        self.assertLessEqual(len(v["events"]), 12)
        self.assertEqual(v["events"][0]["type"], "user")
        self.assertEqual(v["events"][-2]["text"], "answer 9")
        ids = {e["id"] for e in v["events"] if e["type"] == "tool"}
        self.assertTrue(all(e["id"] in ids for e in v["events"] if e["type"] == "tool_result"), "no result without its call")

    def test_a_real_transcript_of_the_engine(self):
        sid = "2fd2ca2f-d8b0-4fcd-9fca-e1479016600d"
        dst = os.path.join(self.home, "projects", "E--cc-free-trial-runs-x", sid + ".jsonl")
        os.makedirs(os.path.dirname(dst))
        shutil.copyfile(REAL, dst)
        it = self.h.list()[0]
        self.assertEqual((it["id"], it["turns"], it["tools"], it["model"]), (sid, 1, 11, "deepseek-v4.1-flash"))
        self.assertTrue(it["title"].startswith("Add a `--json` flag"))
        self.assertEqual(it["cwd"], r"E:\cc-free\trial\runs\20261119-170700\cc-t3")
        evs = self.h.view(sid)["events"]
        kinds = {e["out"]["kind"] for e in evs if e["type"] == "tool_result"}
        self.assertEqual(kinds, {"bash", "read", "edit", "write", "text"})
        self.assertEqual(sum(1 for e in evs if e["type"] == "tool"), sum(1 for e in evs if e["type"] == "tool_result"))
        self.assertEqual([e["type"] for e in evs[-2:]], ["text", "done"])
        self.assertTrue(evs[-2]["text"].startswith("Done."))
        self.assertEqual(sum(1 for e in evs if e["type"] == "user"), 1)
        self.assertEqual(self.ids("--json inventory"), [sid])


class Export(Base):
    def test_markdown(self):
        t = View.rich(self)
        meta, md = self.h.export(t.sid, now=1795080146)
        self.assertTrue(md.startswith("# fix the bug\n"))
        for needle in ("`E:\\cc-free\\work\\demo`", "- 模型：m1", "`%s`" % t.sid, "## 你\n\nfix the bug", "## 助手", "<details><summary>思考过程</summary>",
                       "let me look", "```bash\npytest -q\n```", "1 failed\nwarn", "**Read** `E:\\cc-free\\work\\demo\\a.py` — 读取了 1 行",
                       "**Edit**", "修改（+1 −1）", "```diff", "-x = 1", "+x = 2", "**Write**（被拒绝）", "> 已停止", "## 你\n\ntry again", "done"):
            self.assertIn(needle, md)
        self.assertEqual(md.count("## 你"), 2)
        self.assertEqual(md.count("## 助手"), 2, "the assistant heading comes once per answer, not once per block")
        self.assertTrue(md.endswith("\n") and not md.endswith("\n\n"))

    def test_model_line_can_be_relabelled(self):
        """The engine records our profile id as the model; the header may show a readable name instead (the meta stays as recorded)."""
        t = simple(self.home, "hi", "there")                          # model "m1"
        meta, md = self.h.export(t.sid, label=lambda m: "显示名（real-model-id）")
        self.assertIn("- 模型：显示名（real-model-id）\n", md)
        self.assertNotIn("- 模型：m1", md)
        self.assertEqual(meta["model"], "m1")
        _, plain = self.h.export(t.sid)
        self.assertIn("- 模型：m1\n", plain)
        _, none = self.h.export(t.sid, label=lambda m: None)           # a label that knows nothing keeps the recorded value
        self.assertIn("- 模型：m1\n", none)

    def test_fences_grow_around_backticks(self):
        t = Transcript(self.home).prompt("show me")
        c = t.call("Bash", {"command": "cat README.md"})
        t.result(c, {"stdout": "```python\nprint(1)\n```\n", "stderr": "", "interrupted": False}, "x").save()
        md = self.h.export(t.sid)[1]
        self.assertIn("````text\n```python\nprint(1)\n```\n````", md)

    def test_long_outputs_are_cut(self):
        t = Transcript(self.home).prompt("x")
        c = t.call("Bash", {"command": "seq 1 500"})
        t.result(c, {"stdout": "\n".join(str(i) for i in range(500)), "stderr": "", "interrupted": False}, "x").save()
        md = self.h.export(t.sid)[1]
        self.assertIn("…（已截断）", md)
        self.assertNotIn("\n300\n", md)

    def test_events_of_a_live_session_export_too(self):
        events = [{"type": "state", "state": "idle"}, {"type": "user", "text": "hi", "queued": False}, {"type": "text", "id": "m:0", "text": "hello"},
                  {"type": "tool", "id": "t1", "name": "Bash", "input": {"command": "ls"}},
                  {"type": "ask", "rid": "r1", "tool_id": "t1", "name": "Bash"}, {"type": "ask_done", "rid": "r1", "decision": "allow"},
                  {"type": "tool", "id": "t2", "name": "Read", "input": {"file_path": "z"}},
                  {"type": "tool_result", "id": "t1", "ok": True, "out": {"kind": "bash", "stdout": "a.txt", "stderr": "", "interrupted": False}},
                  {"type": "error", "text": "boom"}, {"type": "done", "ok": True}]
        md = to_markdown({"id": "x", "title": "live", "cwd": "E:\\w", "created": 0, "updated": 0}, events)
        for needle in ("# live", "## 你\n\nhi", "## 助手\n\nhello", "**Bash**", "a.txt", "**Read**（没有结果） `z`", "> 出错：boom"):
            self.assertIn(needle, md)
        self.assertNotIn("state", md)
        self.assertNotIn("ask", md.lower().replace("task", ""), "permission cards are not part of the document")

    def test_unknown_id(self):
        self.assertIsNone(self.h.export("11111111-1111-1111-1111-111111111111"))


class Delete(Base):
    def setUp(self):
        super().setUp()
        self.keep = simple(self.home, "keep", cwd=r"E:\cc-free\work\a")
        self.gone = simple(self.home, "delete me", cwd=r"E:\cc-free\work\a")
        self.gone_side = self.gone.sidecars()
        self.keep_side = self.keep.sidecars()
        self.memory = os.path.join(self.home, "projects", self.gone.folder, "memory")
        os.makedirs(self.memory)
        with open(os.path.join(self.memory, "m.md"), "w", encoding="utf-8") as fh:
            fh.write("project memory")
        self.prompt_log = os.path.join(self.home, "history.jsonl")
        with open(self.prompt_log, "w", encoding="utf-8") as fh:
            for sid, text in ((self.gone.sid, "delete me"), (self.keep.sid, "keep"), (self.gone.sid, "again"), ("", "no id")):
                fh.write(json.dumps({"display": text, "pastedContents": {}, "timestamp": 1, "project": "p", "sessionId": sid}) + "\n")
            fh.write("garbage line\n")

    def test_removes_the_transcript_its_folders_and_its_prompts_and_nothing_else(self):
        size = os.path.getsize(self.gone.path)
        out = self.h.delete(self.gone.sid)
        self.assertFalse(os.path.exists(self.gone.path))
        for p in self.gone_side:
            self.assertFalse(os.path.exists(p), p)
        self.assertTrue(os.path.isfile(self.keep.path))
        for p in self.keep_side:
            self.assertTrue(os.path.isdir(p), p)
        self.assertTrue(os.path.isfile(os.path.join(self.memory, "m.md")), "the project's memory folder stays")
        self.assertTrue(self.canary_ok())
        self.assertEqual(self.ids(), [self.keep.sid])
        with open(self.prompt_log, encoding="utf-8") as fh:
            left = fh.read().splitlines()
        self.assertEqual(len(left), 3)
        self.assertEqual([json.loads(x)["display"] for x in left[:2]], ["keep", "no id"])
        self.assertEqual(left[2], "garbage line", "lines we cannot parse are kept as they were")
        rel = out["removed"]
        self.assertIn(os.path.join("projects", self.gone.folder, self.gone.sid + ".jsonl"), rel)
        self.assertIn(os.path.join("projects", self.gone.folder, self.gone.sid) + os.sep, rel)
        self.assertIn(os.path.join("session-env", self.gone.sid) + os.sep, rel)
        self.assertIn(os.path.join("file-history", self.gone.sid) + os.sep, rel)
        self.assertTrue(any(x.startswith("history.jsonl") for x in rel))
        self.assertGreaterEqual(out["bytes"], size)

    def test_bad_and_unknown_ids(self):
        for bad in ("", None, "x", "../../etc", self.gone.sid.upper(), self.gone.sid + "/..", "11111111-1111-1111-1111-11111111111%"):
            with self.assertRaises((HistoryError, KeyError), msg=repr(bad)):
                self.h.delete(bad)
        with self.assertRaises(KeyError):
            self.h.delete("11111111-1111-1111-1111-111111111111")
        self.assertTrue(os.path.isfile(self.gone.path) and os.path.isfile(self.keep.path))

    def test_links_inside_are_never_followed(self):
        inner = os.path.join(self.home, "projects", self.gone.folder, self.gone.sid)
        shutil.rmtree(inner)
        shutil.rmtree(os.path.join(self.home, "session-env", self.gone.sid))
        self.link(inner, self.outside)
        self.link(os.path.join(self.home, "session-env", self.gone.sid), self.outside)
        out = self.h.delete(self.gone.sid)
        self.assertFalse(os.path.exists(self.gone.path), "the transcript itself is removed")
        self.assertTrue(self.canary_ok(), "what the links point at is untouched")
        self.assertEqual(len(out["skipped"]), 2)

    def test_a_file_in_use_is_reported_not_half_deleted_silently(self):
        if os.name != "nt":
            self.skipTest("Windows locking semantics")
        with open(self.gone.path, "rb"):
            with self.assertRaises(OSError):
                self.h.delete(self.gone.sid)
        self.assertTrue(os.path.isfile(self.gone.path))
        self.assertTrue(os.path.isdir(self.gone_side[1]), "the folders are only removed after the transcript is gone")
        self.h.delete(self.gone.sid)                                                 # released: now it works
        self.assertFalse(os.path.exists(self.gone.path))


class Clear(Base):
    def setUp(self):
        super().setUp()
        now = time.time()
        self.t = {}
        for name, days in (("fresh", 1), ("week", 8), ("old", 40), ("older", 90)):
            t = simple(self.home, name)
            os.utime(t.path, (now - days * 86400, now - days * 86400))
            self.t[name] = t
        with open(os.path.join(self.home, "history.jsonl"), "w", encoding="utf-8") as fh:
            for name, t in self.t.items():
                fh.write(json.dumps({"display": name, "sessionId": t.sid}) + "\n")

    def titles(self):
        return sorted(x["title"] for x in self.h.list())

    def test_dry_run_changes_nothing(self):
        res = self.h.clear(dry_run=True)
        self.assertEqual((res["count"], res["dry_run"], res["kept_open"]), (4, True, 0))
        self.assertEqual(res["bytes"], sum(os.path.getsize(t.path) for t in self.t.values()))
        self.assertEqual(len(self.titles()), 4)

    def test_only_what_is_older_than_the_cutoff(self):
        res = self.h.clear(older_than_days=30)
        self.assertEqual((res["count"], res["failed"]), (2, []))
        self.assertEqual(self.titles(), ["fresh", "week"])
        with open(os.path.join(self.home, "history.jsonl"), encoding="utf-8") as fh:
            self.assertEqual([json.loads(x)["display"] for x in fh], ["fresh", "week"])
        self.assertEqual(self.h.clear(older_than_days=30)["count"], 0)

    def test_open_conversations_are_kept(self):
        res = self.h.clear(keep={self.t["old"].sid, self.t["fresh"].sid})
        self.assertEqual((res["count"], res["kept_open"]), (2, 2))
        self.assertEqual(self.titles(), ["fresh", "old"])
        res = self.h.clear(older_than_days=30, keep={self.t["old"].sid}, dry_run=True)
        self.assertEqual((res["count"], res["kept_open"]), (0, 1), "'kept' counts only those the clean-up would have removed")

    def test_everything(self):
        res = self.h.clear()
        self.assertEqual(res["count"], 4)
        self.assertEqual(self.h.list(), [])
        self.assertGreaterEqual(res["files"], 4)
        with open(os.path.join(self.home, "history.jsonl"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "")
        self.assertTrue(self.canary_ok())

    def test_a_locked_one_is_reported_and_the_rest_still_go(self):
        if os.name != "nt":
            self.skipTest("Windows locking semantics")
        with open(self.t["old"].path, "rb"):
            res = self.h.clear()
        self.assertEqual((res["count"], len(res["failed"]), res["failed"][0]["id"]), (3, 1, self.t["old"].sid))
        self.assertEqual(self.titles(), ["old"])
        with open(os.path.join(self.home, "history.jsonl"), encoding="utf-8") as fh:
            self.assertEqual([json.loads(x)["display"] for x in fh], ["old"], "the prompt of the one that stayed is kept")


class EngineSettings(Base):
    @property
    def path(self):
        return os.path.join(self.home, "settings.json")

    def load(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_missing_file_is_fine_and_gets_created(self):
        self.assertEqual(read_engine_settings(self.home), ({}, None))
        write_cleanup_days(self.home, 90)
        self.assertEqual(self.load(), {"cleanupPeriodDays": 90})

    def test_other_keys_are_kept_in_order(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write('{\n  "theme": "auto",\n  "permissions": {"defaultMode": "plan"}\n}')
        write_cleanup_days(self.home, 7)
        doc = self.load()
        self.assertEqual(doc, {"theme": "auto", "permissions": {"defaultMode": "plan"}, "cleanupPeriodDays": 7})
        self.assertEqual(list(doc), ["theme", "permissions", "cleanupPeriodDays"])
        write_cleanup_days(self.home, 8)
        self.assertEqual(self.load()["cleanupPeriodDays"], 8)
        self.assertEqual([f for f in os.listdir(self.home) if f != "settings.json"], [], "no temp files left behind")

    def test_values_the_engine_would_reject_are_refused(self):
        for bad in (0, -1, 3651, True, False, "30", 2.5, None, [1]):
            with self.assertRaises(HistoryError) as cm:
                write_cleanup_days(self.home, bad)
            self.assertEqual(cm.exception.code, "bad_days", repr(bad))
        self.assertFalse(os.path.exists(self.path))
        write_cleanup_days(self.home, 1)
        write_cleanup_days(self.home, 3650)

    def test_a_settings_file_we_cannot_read_is_never_overwritten(self):
        for text in ("{ this is not json", "[1, 2]", ""):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertIsNotNone(read_engine_settings(self.home)[1])
            with self.assertRaises(HistoryError) as cm:
                write_cleanup_days(self.home, 10)
            self.assertEqual((cm.exception.code, cm.exception.status), ("settings_unreadable", 409))
            with open(self.path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), text)

    def test_a_byte_order_mark_is_fine(self):
        with open(self.path, "w", encoding="utf-8-sig") as fh:
            fh.write('{"theme": "dark"}')
        self.assertEqual(read_engine_settings(self.home), ({"theme": "dark"}, None))


class Isolation(unittest.TestCase):
    def test_this_module_never_names_the_other_claude(self):
        """The GUI must not even be able to point at ~/.claude: the history code only knows the dir it is given."""
        with open(H.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn(".claude", src)
        self.assertNotIn("expanduser", src)
        self.assertNotIn("USERPROFILE", src)


if __name__ == "__main__":
    unittest.main()
