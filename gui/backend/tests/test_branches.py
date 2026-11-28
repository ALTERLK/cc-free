"""G6: edit, retry, switch version, 回到这里 (with the files), fork - on an open session and on a recorded conversation
(PROTOCOL.md 18). The mock engine writes transcripts like the real one when MOCK_HOME is set."""
import json
import os
import unittest

from support import Collector, Env, ServerEnv, is_, until
from transcripts import Transcript

from ccgui import history as H
from ccgui.branches import ForkStore, append_checkpoint, checkpoint_line
from ccgui.session import SessionError


def chain_env(cls=Env, **kw):
    env = cls(**kw)
    env.cfg.engine_env["MOCK_HOME"] = env.home           # the mock engine writes its transcripts there
    return env


class Live:
    """One open session and its events."""

    def __init__(self, env, s):
        self.env, self.s = env, s
        self.col = Collector(s)
        self.col.wait(is_("state", state="idle"))

    def turn(self, text):
        m = self.col.mark()
        self.s.send_message(text)
        return self.finish(m)

    def finish(self, m):
        i, _ = self.col.wait(is_("done"), start=m)
        self.col.wait(is_("state", state="idle"), start=i)
        return self.reply(m)

    def reply(self, m):
        texts = self.col.of("text", m)
        return texts[-1]["text"] if texts else None

    def users(self, m=0):
        return self.col.of("user", m)

    def tree(self):
        return self.env.manager.history.tree(self.s.id)[1]

    def close(self):
        self.col.close()


class Reading(unittest.TestCase):
    """The tree reader and the checkpoint writer, without an engine."""

    def setUp(self):
        self.env = Env()
        self.home = self.env.home
        self.h = H.History(self.home)

    def tearDown(self):
        self.env.close()

    def test_checkpoint_line_is_the_engines_own_shape(self):
        d = json.loads(checkpoint_line("S", "L", "  hello\n world "))
        self.assertEqual(list(d), ["type", "lastPrompt", "leafUuid", "explicit", "sessionId"])
        self.assertEqual((d["lastPrompt"], d["leafUuid"], d["explicit"]), ("hello world", "L", True))
        self.assertEqual(json.loads(checkpoint_line("S", None, "x")), {"type": "last-prompt", "leafUuid": None, "explicit": True,
                                                                       "sessionId": "S"})
        self.assertTrue(json.loads(checkpoint_line("S", "L", "y" * 500))["lastPrompt"].endswith("…"))

    def test_versions_and_the_leaf(self):
        t = Transcript(self.home).prompt("A").say("a")
        a = t.mark()
        t.prompt("B").say("b1")
        b1 = t.mark()
        t.at(a).prompt("B").say("b2")              # a retry of B
        b2 = t.mark()
        t.at(a).prompt("B edited").say("b3")       # an edit of B
        t.save()
        _, tree = self.h.tree(t.sid)
        self.assertTrue(tree.branched)
        self.assertEqual([tree.rows[u].text for u in tree.path() if tree.rows[u].kind == "prompt"], ["A", "B edited"])
        evs = self.h.view(t.sid)["events"]
        last = [e for e in evs if e["type"] == "user"][-1]
        self.assertEqual((last["versions"]["i"], last["versions"]["n"]), (2, 2))
        self.assertNotIn("answers", last)
        self.assertEqual(last["versions"]["leaves"][0], b2, "version 1 = the latest answer to that wording")
        # switch to the first answer of B with a checkpoint
        append_checkpoint(t.path, t.sid, b1, "B")
        _, tree = self.h.tree(t.sid)
        self.assertEqual(tree.leaf, b1)
        self.assertFalse(tree.needs_checkpoint())
        evs = self.h.view(t.sid)["events"]
        u = [e for e in evs if e["type"] == "user"][-1]
        self.assertEqual((u["text"], u["answers"]["i"], u["answers"]["n"], u["versions"]["i"]), ("B", 1, 2, 1))
        self.assertEqual(self.h.list()[0]["turns"], 2)

    def test_align_writes_a_checkpoint_only_when_the_engine_could_pick_another_branch(self):
        t = Transcript(self.home).prompt("A").say("a").save()
        self.assertFalse(self.h.align(t.sid), "no versions: nothing to write")
        a = t.mark()
        t.prompt("B").say("b")
        b = t.mark()
        t.at(a).prompt("B2").say("b2")
        t.checkpoint(b, explicit=False)            # the engine's own (not explicit) checkpoint names the other branch
        t.save()
        _, tree = self.h.tree(t.sid)
        self.assertTrue(tree.needs_checkpoint())
        self.assertTrue(self.h.align(t.sid))
        _, tree = self.h.tree(t.sid)
        self.assertFalse(tree.needs_checkpoint())
        self.assertFalse(self.h.align(t.sid), "only once")
        with open(t.path, encoding="utf-8") as fh:
            last = json.loads(fh.read().splitlines()[-1])
        self.assertEqual((last["leafUuid"], last["explicit"]), (tree.leaf, True))

    def test_a_message_on_another_branch_is_refused(self):
        t = Transcript(self.home).prompt("A").say("a")
        a = t.mark()
        t.prompt("B").say("b")
        old = [u for u in t.lines if '"B"' in u]
        t.at(a).prompt("C").say("c").save()
        b = json.loads(old[0])["uuid"]
        with self.assertRaises(H.HistoryError) as cm:
            self.h.prompt(t.sid, b)
        self.assertEqual(cm.exception.code, "not_current")
        info = self.h.prompt(t.sid, json.loads([u for u in t.lines if '"C"' in u][0])["uuid"])
        self.assertEqual((info["parent"], info["before"], info["text"]), (a, "A", "C"))

    def test_parallel_tool_calls_and_rows_the_engine_kept_in_memory(self):
        """Like a real transcript: two tool calls of one answer, each result below its own call, and the next row below a
        merged message that was never written."""
        t = Transcript(self.home).prompt("go")
        c1 = t.call("Bash", {"command": "a"})
        first = t.mark()
        c2 = t.call("Bash", {"command": "b"})
        t.result(c2, {"stdout": "b", "stderr": "", "interrupted": False}, "b")
        t.at(first).result(c1, {"stdout": "a", "stderr": "", "interrupted": False}, "a")
        t.at("never-written-uuid").say("both done")
        t.save()
        evs = self.h.view(t.sid)["events"]
        self.assertEqual([e["type"] for e in evs], ["user", "tool", "tool", "tool_result", "tool_result", "text", "done"])
        self.assertEqual(self.h.list()[0]["tools"], 2)

    def test_back_before_the_first_message(self):
        t = Transcript(self.home).prompt("first").say("x").checkpoint(None).save()
        v = self.h.view(t.sid)
        self.assertEqual(v["events"], [])
        self.assertEqual(v["below"]["turns"], 1)
        self.assertEqual(self.h.list()[0]["title"], "first", "still named after what it was")

    def test_fork_store(self):
        fs = ForkStore(os.path.join(self.env.root, "gui", "branches.json"))
        fs.add("n1", "o1", "x", "Origin")
        fs.add("n2", "o1", "y", "Origin")
        self.assertEqual(fs.get("n1")["from"], "o1")
        self.assertEqual(fs.remove(["n1", "zz"]), 1)
        self.assertEqual(fs.prune({"o1"}), 1)
        self.assertEqual(fs.all(), {})


class LiveBranches(unittest.TestCase):
    def setUp(self):
        self.env = chain_env()
        self.m = self.env.manager
        self.live = Live(self.env, self.m.create(mode="acceptEdits"))
        self.s = self.live.s

    def tearDown(self):
        self.live.close()
        self.env.close()

    def two_turns(self):
        self.assertEqual(self.live.turn("A [[say: a]]"), "a")
        self.assertEqual(self.live.turn("B [[say: b]]"), "b")
        return [u["uuid"] for u in self.live.users()]

    def test_edit_makes_a_new_version_and_the_engine_sees_only_that_branch(self):
        _a, b = self.two_turns()
        m = self.live.col.mark()
        res = self.s.edit(b, "B2 [[chain]]")
        self.assertFalse(res["duplicate"])
        self.assertEqual(self.live.finish(m), "chain: A | B2")
        types = self.live.col.types(m)
        self.assertEqual(types[0], "rebase")
        new = self.live.users(m)[0]
        self.assertEqual((new["text"], new["versions"]["i"], new["versions"]["n"]), ("B2 [[chain]]", 2, 2))
        # what a page that opens now gets: the transcript up to the rebase, then the events after it
        v = self.s.base_view()
        self.assertEqual([e["type"] for e in v["events"]], ["user", "text", "done"])
        self.assertEqual(v["seq"], self.s.base["seq"])
        self.assertNotIn("below", v, "a message went out after the rebase")
        self.assertTrue(all(e["seq"] >= v["seq"] for e in self.s.log), "the events before the rebase are gone")
        tree = self.live.tree()
        self.assertEqual([tree.rows[u].text for u in tree.path() if tree.rows[u].kind == "prompt"], ["A [[say: a]]", "B2 [[chain]]"])
        # same client id again: nothing happens
        self.assertTrue(self.s.edit(b, "whatever", client_id=new["uuid"])["duplicate"])
        # ‹ 1/2 ›: back to the first wording
        m = self.live.col.mark()
        self.s.switch(new["versions"]["leaves"][0])
        self.live.col.wait(is_("state", state="idle"), start=m)
        self.assertEqual(self.live.turn("C [[chain]]"), "chain: A | B | C")

    def test_retry_is_another_answer_to_the_same_words(self):
        _a, b = self.two_turns()
        m = self.live.col.mark()
        self.s.retry(b)
        self.assertEqual(self.live.finish(m), "b")
        new = self.live.users(m)[0]
        self.assertEqual((new["answers"]["i"], new["answers"]["n"]), (2, 2))
        self.assertNotIn("versions", new)
        v = self.s.base_view()
        self.assertEqual([e["type"] for e in v["events"]], ["user", "text", "done"])

    def test_editing_the_first_message_starts_the_conversation_again(self):
        a, _b = self.two_turns()
        m = self.live.col.mark()
        self.s.edit(a, "Z [[chain]]")
        self.assertEqual(self.live.finish(m), "chain: Z")
        self.assertEqual(self.s.base["leaf"], None)
        self.assertEqual(self.s.base_view()["events"], [])
        self.assertEqual(self.s.title, "Z [[chain]]")
        self.assertIn("title", self.live.col.types(m))

    def test_back_here_then_restore_the_later_turns(self):
        _a, b = self.two_turns()
        m = self.live.col.mark()
        res = self.s.rewind(b)
        self.assertEqual(res["text"], "B [[say: b]]", "the text goes back into the input box")
        self.live.col.wait(is_("state", state="idle"), start=m)
        v = self.s.base_view()
        self.assertEqual([e["type"] for e in v["events"]], ["user", "text", "done"])
        self.assertEqual(v["below"]["turns"], 1)
        m = self.live.col.mark()
        self.s.switch(v["below"]["leaf"])
        self.live.col.wait(is_("state", state="idle"), start=m)
        self.assertEqual(self.live.turn("C [[chain]]"), "chain: A | B | C")

    def test_back_here_with_the_files(self):
        f = os.path.join(self.s.cwd, "notes.txt")
        self.live.turn('one [[tool: Write|{"file_path": "notes.txt", "content": "v1"}]]')
        self.live.turn('two [[tool: Write|{"file_path": "notes.txt", "content": "v2"}]]')
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "v2")
        two = self.live.users()[1]["uuid"]
        pre = self.s.rewind_preview(two)
        self.assertTrue(pre["files"])
        self.assertEqual(pre["changed"], ["notes.txt"])
        self.assertEqual([os.path.basename(x) for x in pre["dry"]["files"]], ["notes.txt"])
        res = self.s.rewind(two, convo=False, files=True)
        self.assertEqual((res["files"], res["text"]), (True, None))
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "v1", "files only: back to before message two")
        self.assertEqual(len(self.live.users()), 2, "the conversation did not change")
        one = self.live.users()[0]["uuid"]
        m = self.live.col.mark()
        self.s.rewind(one, files=True)
        self.live.col.wait(is_("state", state="idle"), start=m)
        self.assertFalse(os.path.exists(f), "before message one the file did not exist")
        self.assertEqual(self.s.base_view()["events"], [])

    def test_only_when_idle(self):
        _a, b = self.two_turns()
        m = self.live.col.mark()
        self.s.send_message("slow [[slow: 30]]")
        self.live.col.wait(is_("state", state="busy"), start=m)
        with self.assertRaises(SessionError) as cm:
            self.s.edit(b, "nope")
        self.assertEqual(cm.exception.code, "busy")
        with self.assertRaises(SessionError):
            self.s.switch(b)
        self.s.interrupt()
        self.live.col.wait(is_("state", state="idle"), start=m)

    def test_a_fork_goes_on_from_there_and_leaves_the_origin_alone(self):
        a, _b = self.two_turns()
        path = self.m.history.find(self.s.id)
        size = os.path.getsize(path)
        new = self.m.fork(self.s.id, a)
        self.assertEqual(new.title, "A [[say: a]]（分叉）")
        self.assertEqual(new.snapshot()["fork"], {"from": self.s.id})
        self.assertFalse(new.snapshot()["can_branch"])
        v = new.base_view()
        self.assertEqual([e["type"] for e in v["events"]], ["user", "text", "done"], "the origin's first turn")
        fl = Live(self.env, new)
        try:
            self.assertEqual(fl.turn("F [[chain]]"), "chain: A | F")
            fl.col.wait(is_("fork_saved"))
            self.assertTrue(until(lambda: new.fork is None))
            self.assertEqual(os.path.getsize(path), size, "the origin's transcript did not change")
            self.assertEqual(self.m.forks.get(new.id)["from"], self.s.id)
            self.assertEqual(fl.turn("G [[chain]]"), "chain: A | F | G")
        finally:
            fl.close()


class RecordedBranches(unittest.TestCase):
    """No engine has the conversation open: the transcript itself changes; edit / retry open it again."""

    def setUp(self):
        self.env = chain_env()
        self.m = self.env.manager
        live = Live(self.env, self.m.create(mode="acceptEdits"))
        live.turn('A [[tool: Write|{"file_path": "r.txt", "content": "r1"}]]')
        live.turn('B [[tool: Write|{"file_path": "r.txt", "content": "r2"}]]')
        self.users = [u["uuid"] for u in live.users()]
        self.sid, self.cwd = live.s.id, live.s.cwd
        live.close()
        self.m.close(self.sid)

    def tearDown(self):
        self.env.close()

    def test_back_here_with_the_files_and_then_switch_back(self):
        res = self.m.branch(self.sid, "rewind", {"uuid": self.users[1], "files": True})
        self.assertEqual((res["live"], res["text"]), (False, 'B [[tool: Write|{"file_path": "r.txt", "content": "r2"}]]'))
        with open(os.path.join(self.cwd, "r.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "r1", "the engine's own --rewind-files")
        v = self.m.history.view(self.sid)
        self.assertEqual(sum(1 for e in v["events"] if e["type"] == "user"), 1)
        self.assertEqual(v["below"]["turns"], 1)
        self.m.branch(self.sid, "switch", {"leaf": v["below"]["leaf"]})
        self.assertEqual(sum(1 for e in self.m.history.view(self.sid)["events"] if e["type"] == "user"), 2)

    def test_edit_opens_it_again_on_the_new_version(self):
        res = self.m.branch(self.sid, "edit", {"uuid": self.users[1], "text": "B2 [[chain]]"})
        self.assertTrue(res["live"])
        s = self.m.get(self.sid)
        live = Live.__new__(Live)
        live.env, live.s, live.col = self.env, s, Collector(s)
        try:
            live.finish(0)
            self.assertEqual(live.reply(0), "chain: A | B2")
            self.assertEqual(res["snapshot"]["base"]["leaf"], s.base["leaf"])
            u = live.users()[0]
            self.assertEqual((u["versions"]["i"], u["versions"]["n"]), (2, 2))
        finally:
            live.close()

    def test_a_message_that_is_not_shown_is_refused(self):
        with self.assertRaises(H.HistoryError):
            self.m.branch(self.sid, "retry", {"uuid": "0" * 8 + "-0000-4000-8000-" + "0" * 12})


class Api(unittest.TestCase):
    def setUp(self):
        self.env = chain_env(ServerEnv)
        self.api = self.env.api

    def tearDown(self):
        self.env.close()

    def test_preview_edit_and_view_over_http(self):
        st, snap = self.api.post("/api/sessions", {})
        self.assertEqual(st, 201)
        sid = snap["id"]
        s = self.env.manager.get(sid)
        live = Live(self.env, s)
        try:
            live.turn("A [[say: a]]")
            b = live.users()[0]["uuid"]
            st, pre = self.api.post("/api/branch/%s/rewind_preview" % sid, {"uuid": b})
            self.assertEqual((st, pre["live"], pre["turns"]), (200, True, 1))
            m = live.col.mark()
            st, res = self.api.post("/api/branch/%s/edit" % sid, {"uuid": b, "text": "A2 [[chain]]",
                                                                  "client_id": "11111111-2222-4333-8444-555555555555"})
            self.assertEqual((st, res["ok"], res["uuid"]), (200, True, "11111111-2222-4333-8444-555555555555"))
            self.assertEqual(live.finish(m), "chain: A2")
            st, v = self.api.get("/api/sessions/%s/view" % sid)
            self.assertEqual((st, v["events"], v["seq"]), (200, [], s.base["seq"]))
            st, h = self.api.get("/api/history")
            self.assertEqual(h["items"][0]["fork"], None)
            st, bad = self.api.post("/api/branch/%s/nonsense" % sid, {})
            self.assertEqual(st, 404)
        finally:
            live.close()


if __name__ == "__main__":
    unittest.main()
