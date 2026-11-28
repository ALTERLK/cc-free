"""Session state machine against the scripted mock engine (fast, deterministic, free)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import Collector, Env, PROFILES, is_, until  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.session import SessionError  # noqa: E402


class Base(unittest.TestCase):
    env_kw = {}

    def setUp(self):
        self.env = Env(**self.env_kw)
        self.cols = []

    def tearDown(self):
        for c in self.cols:
            c.close()
        self.env.close()

    def new(self, **kw):
        s = self.env.manager.create(**kw)
        c = Collector(s)
        self.cols.append(c)
        c.wait(is_("state", state="idle"))
        return s, c

    def turn(self, s, c, text, answer=None, timeout=20):
        """Send a message and wait for its done event; answer(ask_event) -> kwargs for answer_permission, or None."""
        start = c.mark()
        s.send_message(text)
        i = start
        while True:
            j, ev = c.wait(lambda e: e["type"] in ("done", "ask"), timeout, start=i)
            i = j + 1
            if ev["type"] == "done":
                return start, ev
            if answer:
                s.answer_permission(ev["rid"], **answer(ev))


class BasicTurns(Base):
    def test_plain_turn(self):
        s, c = self.new()
        start, done = self.turn(s, c, "hello there")
        self.assertTrue(done["ok"])
        types = c.types(start)
        self.assertEqual(types[0:2], ["state", "user"])                     # busy, then the user bubble
        for t in ("text_start", "text_delta", "text", "done", "state"):
            self.assertIn(t, types)
        self.assertEqual(c.of("text", start)[-1]["text"], "mock: hello there")
        self.assertEqual(s.snapshot()["state"], "idle")
        self.assertEqual(s.title, "hello there")
        persisted = [e for e in s.log if e["type"] in ("text_delta", "text_start")]
        self.assertEqual(persisted, [], "streaming deltas are live-only")
        seqs = [e["seq"] for e in s.log]
        self.assertEqual(seqs, sorted(set(seqs)))

    def test_two_messages_queue_up(self):
        s, c = self.new()
        start = c.mark()
        s.send_message("[[slow: 6]]")
        s.send_message("second")
        self.assertTrue(until(lambda: len(c.of("user", start)) == 2))
        self.assertEqual([u["queued"] for u in c.of("user", start)], [False, True])
        c.wait(lambda e: e["type"] == "text" and e["text"] == "mock: second", 30, start=start)
        self.assertTrue(until(lambda: s.state == "idle"))
        self.assertEqual(s.inflight, 0)

    def test_message_while_the_engine_is_still_starting(self):
        self.env.cfg.engine_env["MOCK_INIT_DELAY"] = "1.0"
        s = self.env.manager.create()
        c = Collector(s)
        self.cols.append(c)
        self.assertEqual(s.state, "starting")
        s.send_message("early bird")                                       # accepted at once, runs after initialize
        c.wait(is_("done"), 30)
        self.assertEqual(c.of("text")[-1]["text"], "mock: early bird")

    def test_empty_and_huge_messages_are_rejected(self):
        s, _ = self.new()
        for bad, code in (("", "empty"), ("   \n", "empty"), (None, "empty"), ("x" * 200001, "too_long")):
            with self.assertRaises(SessionError) as cm:
                s.send_message(bad)
            self.assertEqual(cm.exception.code, code)

    def test_unicode_round_trip(self):
        s, c = self.new()
        start, _ = self.turn(s, c, "你好，世界 ✓ 😀")
        self.assertEqual(c.of("text", start)[-1]["text"], "mock: 你好，世界 ✓ 😀")


class Permissions(Base):
    WRITE = '[[tool: Write|{"file_path": "a.txt", "content": "hi"}]]'          # inside the project (the session's cwd)

    def test_allow_once(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(self.WRITE)
        _, ask = c.wait(is_("ask"), start=start)
        self.assertEqual((ask["tool"], ask["interactive"], ask["allow_edits"]), ("Write", False, True))
        self.assertEqual(ask["input"]["file_path"], "a.txt")
        self.assertEqual(s.state, "busy")
        self.assertIn(ask["rid"], s.snapshot()["pending"][0]["rid"])
        s.answer_permission(ask["rid"], "allow")
        c.wait(is_("done"), start=start)
        res = c.of("tool_result", start)[0]
        self.assertEqual((res["ok"], res["out"]["kind"], res["perm"]["source"]), (True, "write", "user_temporary"))
        self.assertEqual(c.of("ask_done", start)[0]["decision"], "allow")
        self.assertEqual(s.snapshot()["pending"], [])

    def test_deny_with_a_reason_lets_the_turn_continue(self):
        s, c = self.new()
        start, done = self.turn(s, c, self.WRITE, answer=lambda a: dict(decision="deny", message="not that file"))
        res = c.of("tool_result", start)[0]
        self.assertFalse(res["ok"])
        self.assertIn("not that file", res["out"]["text"])
        self.assertTrue(done["ok"])

    def test_deny_and_stop_aborts_the_turn(self):
        s, c = self.new()
        start, done = self.turn(s, c, self.WRITE, answer=lambda a: dict(decision="deny", stop=True))
        self.assertFalse(done["ok"])
        self.assertEqual(done["reason"], "aborted_tools")
        self.assertIn("已停止", [e.get("text") for e in c.of("notice", start)])

    def test_allow_edits_switches_the_mode_before_answering(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(self.WRITE)
        _, ask = c.wait(is_("ask"), start=start)
        s.answer_permission(ask["rid"], "allow", allow_edits=True)
        c.wait(is_("done"), start=start)
        types = c.types(start)
        self.assertLess(types.index("mode"), types.index("ask_done"))
        self.assertEqual(s.mode, "acceptEdits")
        start2, done2 = self.turn(s, c, self.WRITE)                         # second write: no ask any more
        self.assertNotIn("ask", c.types(start2))
        self.assertTrue(done2["ok"])
        self.assertEqual(c.of("tool_result", start2)[0]["perm"]["source"], "config")

    def test_answers_are_idempotent(self):
        s, c = self.new()
        with self.assertRaises(SessionError) as cm:
            s.answer_permission("nope", "allow")
        self.assertEqual(cm.exception.status, 404)
        start = c.mark()
        s.send_message(self.WRITE)
        _, ask = c.wait(is_("ask"), start=start)
        self.assertEqual(s.answer_permission(ask["rid"], "allow"), {"ok": True, "decision": "allow"})
        self.assertEqual(s.answer_permission(ask["rid"], "allow"), {"already": True, "decision": "allow"})   # a retry
        with self.assertRaises(SessionError) as cm:
            s.answer_permission(ask["rid"], "deny")                           # a different answer is refused
        self.assertEqual((cm.exception.code, cm.exception.status), ("already_answered", 409))
        with self.assertRaises(SessionError) as cm:
            s.answer_permission(ask["rid"], "maybe")
        self.assertEqual(cm.exception.code, "bad_decision")
        c.wait(is_("done"), start=start)
        self.assertEqual(len(c.of("tool_result", start)), 1, "the engine got exactly one answer")
        self.assertEqual(len(c.of("ask_done", start)), 1)

    def test_ask_user_question_carries_the_answers_back(self):
        s, c = self.new()
        q = '{"questions": [{"question": "Which?", "header": "H", "multiSelect": false, "options": [{"label": "Red", "description": ""}]}]}'
        start = c.mark()
        s.send_message("[[tool: AskUserQuestion|%s]]" % q)
        _, ask = c.wait(is_("ask"), start=start)
        self.assertTrue(ask["interactive"])
        s.answer_permission(ask["rid"], "allow", answers={"Which?": "Red"})
        c.wait(is_("done"), start=start)
        out = c.of("tool_result", start)[0]["out"]["text"]
        self.assertIn('"Which?": "Red"', out)

    def test_interrupt_while_a_permission_is_pending(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(self.WRITE)
        c.wait(is_("ask"), start=start)
        s.interrupt()
        _, done = c.wait(is_("done"), start=start)
        self.assertFalse(done["ok"])
        self.assertEqual(done["reason"], "aborted_tools")
        self.assertIn("ask_cancel", c.types(start))
        self.assertEqual(s.snapshot()["pending"], [])
        start2, done2 = self.turn(s, c, "still alive?")                     # the session keeps working
        self.assertTrue(done2["ok"])

    def test_read_only_commands_do_not_ask_but_others_do(self):
        s, c = self.new()
        start, _ = self.turn(s, c, '[[tool: Bash|{"command": "git status"}]]')
        self.assertNotIn("ask", c.types(start))
        start, _ = self.turn(s, c, '[[tool: Bash|{"command": "rm -rf build"}]]', answer=lambda a: dict(decision="allow"))
        self.assertIn("ask", c.types(start))


class InterruptAndModes(Base):
    def test_interrupt_while_streaming(self):
        s, c = self.new()
        start = c.mark()
        s.send_message("[[slow: 60]]")
        c.wait(is_("text_delta"), start=start)
        s.interrupt()
        _, done = c.wait(is_("done"), start=start)
        self.assertEqual((done["ok"], done["reason"]), (False, "aborted_streaming"))
        self.assertTrue(c.of("text", start)[-1].get("aborted"))
        self.assertTrue(until(lambda: s.state == "idle"))
        _, done2 = self.turn(s, c, "next")
        self.assertTrue(done2["ok"])

    def test_interrupt_when_idle_is_harmless(self):
        s, c = self.new()
        s.interrupt()
        _, done = self.turn(s, c, "after idle interrupt")
        self.assertTrue(done["ok"])

    def test_mode_switch(self):
        s, c = self.new()
        start = c.mark()
        s.set_mode("plan")
        c.wait(is_("mode", mode="plan"), start=start)
        self.assertEqual(s.snapshot()["mode"], "plan")
        for bad in ("bypassPermissions", "nonsense", None):
            with self.assertRaises(SessionError) as cm:
                s.set_mode(bad)
            self.assertEqual(cm.exception.code, "bad_mode")

    def test_old_engine_modes_are_not_gui_modes(self):
        s, c = self.new()
        for bad in ("dontAsk", "bypassPermissions", "manual"):
            with self.assertRaises(SessionError) as cm:
                s.set_mode(bad)
            self.assertEqual(cm.exception.code, "bad_mode")
        with self.assertRaises(SessionError) as cm:
            self.env.manager.create(mode="dontAsk")
        self.assertEqual(cm.exception.code, "bad_mode")


class LaunchArguments(Base):
    def test_flags_and_environment_of_a_normal_session(self):
        s, _ = self.new()
        a = s.engine.argv
        self.assertNotIn("--allow-dangerously-skip-permissions", a)
        for flag in ("--include-partial-messages", "--replay-user-messages", "--permission-prompt-tool"):
            self.assertIn(flag, a)
        self.assertEqual(a[a.index("--permission-mode") + 1], "manual")
        self.assertEqual(a[a.index("--session-id") + 1], s.id)
        self.assertEqual(a[a.index("--system-prompt-snapshot") + 1], "off")
        self.assertNotIn("--resume", a)
        self.assertEqual(s.engine.env["CC_FREE_PROFILE"], "normal")
        self.assertEqual(s.engine.env["CC_FREE_CWD"], os.path.join(self.env.root, "work"))

    def test_chat_profile_options(self):
        s, _ = self.new(profile_id="chat")
        a = s.engine.argv
        self.assertIn("--tools=", a)
        self.assertEqual(a[a.index("--autocompact") + 1], "120000")
        self.assertTrue(a[a.index("--system-prompt-file") + 1].endswith("chat.txt"))
        self.assertEqual(s.engine.env["CC_FREE_PROFILE"], "chat")

    def test_incognito_flag(self):
        s, _ = self.new(incognito=True)
        self.assertIn("--no-session-persistence", s.engine.argv)

    def test_file_checkpoints_are_switched_on_by_default(self):
        s, _ = self.new()
        self.assertEqual(s.engine.env.get("CC_FREE_FILE_CHECKPOINTS"), "1", "cc-free.ps1 turns this into the engine's own switch")

    def test_task_tools_are_opted_in_for_full_tool_profiles(self):
        s, _ = self.new()
        a = s.engine.argv
        self.assertEqual(a[a.index("--allowedTools") + 1], "TaskCreate,TaskUpdate,TaskList,TaskGet")
        self.assertLess(a.index("--allowedTools"), a.index("--session-id"), "the list must end before the next flag")

    def test_task_tools_follow_the_profile_tool_list(self):
        s, _ = self.new(profile_id="chat")                  # tools off: nothing to opt into
        self.assertNotIn("--allowedTools", s.engine.argv)
        self.env.cfg.task_tools = False
        s, _ = self.new()
        self.assertNotIn("--allowedTools", s.engine.argv)

    def test_engine_temp_files_go_to_a_folder_of_cc_frees_own(self):
        s, _ = self.new()
        tmp = s.engine.env.get("CC_FREE_TMPDIR")
        self.assertEqual(tmp, self.env.cfg.engine_tmpdir(), "cc-free.ps1 turns this into CLAUDE_CODE_TMPDIR")
        self.assertTrue(os.path.isdir(tmp), "made before the launch: the launcher only honours a folder that exists")
        default = Config(root=self.env.root).engine_tmpdir()
        self.assertEqual(default, os.path.join(tempfile.gettempdir(), "cc-free"), "not %TEMP%\\claude, the user's Claude's")

    def test_an_unusable_temp_folder_falls_back_to_the_engines_default(self):
        blocker = os.path.join(self.env.root, "not-a-folder")
        with open(blocker, "w") as f:
            f.write("x")
        self.env.cfg.engine_tmp = os.path.join(blocker, "tmp")
        s, _ = self.new()
        self.assertIsNone(s.engine.env.get("CC_FREE_TMPDIR"))
        self.assertEqual(s.state, "idle", "it still starts")

    def test_file_checkpoints_can_be_switched_off(self):
        self.env.cfg.file_checkpoints = False
        s, _ = self.new()
        self.assertIsNone(s.engine.env.get("CC_FREE_FILE_CHECKPOINTS"))

    def test_legacy_mode_sets_no_profile(self):
        os.remove(os.path.join(self.env.root, "profiles.json"))
        self.env.manager.reload_profiles(force=True)
        os.environ["CC_FREE_PROFILE"] = "leaked"
        try:
            s, _ = self.new()
        finally:
            del os.environ["CC_FREE_PROFILE"]
        self.assertNotIn("CC_FREE_PROFILE", s.engine.env)
        self.assertTrue(s.profile.legacy)


class ProfileSwitch(Base):
    def test_switch_restarts_with_resume_and_the_new_profile_options(self):
        s, c = self.new()
        self.turn(s, c, "first")
        old_pid = s.engine.pid
        start = c.mark()
        s.switch_profile(self.env.manager.profile("chat"))
        self.assertEqual(s.profile.id, "chat")
        c.wait(is_("profile"), start=start)
        c.wait(is_("notice"), start=start)
        c.wait(is_("state", state="idle"), start=start)
        a = s.engine.argv
        self.assertEqual(a[a.index("--resume") + 1], s.id)
        self.assertNotIn("--session-id", a)
        self.assertIn("--tools=", a)
        self.assertEqual(a[a.index("--system-prompt-snapshot") + 1], "off")
        self.assertEqual(s.engine.env["CC_FREE_PROFILE"], "chat")
        self.assertNotEqual(s.engine.pid, old_pid)
        _, done = self.turn(s, c, "second, on the chat profile")
        self.assertTrue(done["ok"])

    def test_switch_before_any_turn_starts_fresh_with_the_same_id(self):
        s, c = self.new()
        s.switch_profile(self.env.manager.profile("chat"))
        c.wait(is_("state", state="idle"), start=0, timeout=20)
        a = s.engine.argv
        self.assertIn("--session-id", a)                                    # no transcript yet: nothing to resume
        self.assertNotIn("--resume", a)

    def test_switch_is_refused_while_busy_or_asking(self):
        s, c = self.new()
        s.send_message("[[slow: 60]]")
        c.wait(is_("text_delta"))
        with self.assertRaises(SessionError) as cm:
            s.switch_profile(self.env.manager.profile("chat"))
        self.assertEqual(cm.exception.code, "busy")
        s.interrupt()
        c.wait(is_("done"))

    def test_switching_to_the_same_profile_is_a_no_op(self):
        s, c = self.new()
        pid = s.engine.pid
        s.switch_profile(s.profile)
        self.assertEqual(s.engine.pid, pid)

    def test_incognito_sessions_cannot_switch_after_a_turn(self):
        s, c = self.new(incognito=True)
        self.turn(s, c, "hi")
        with self.assertRaises(SessionError) as cm:
            s.switch_profile(self.env.manager.profile("chat"))
        self.assertEqual(cm.exception.code, "incognito")


class Failures(Base):
    def test_engine_crash_is_reported_and_the_session_closes(self):
        s, c = self.new()
        start = c.mark()
        s.send_message("[[crash]]")
        _, err = c.wait(is_("error"), start=start)
        self.assertIn("3", err["text"])
        self.assertTrue(until(lambda: s.state == "closed"))
        self.assertIn("退出码 3", s.snapshot()["error"])
        with self.assertRaises(SessionError) as cm:
            s.send_message("anyone there?")
        self.assertEqual(cm.exception.status, 409)

    def test_launcher_refusal_text_reaches_the_user(self):
        self.env.cfg.engine_argv_prefix = (sys.executable, "-c", "import sys; print('cc-free: profile x is not defined'); sys.exit(2)")
        s = self.env.manager.create()
        c = Collector(s)
        self.cols.append(c)
        _, err = c.wait(is_("error"), 20)
        self.assertIn("profile x is not defined", err["text"])
        self.assertEqual(s.state, "closed")

    def test_garbage_on_stdout_does_not_break_the_stream(self):
        s, c = self.new()
        start, done = self.turn(s, c, "[[garbage]]")
        self.assertTrue(done["ok"])
        self.assertGreaterEqual(s.engine.bad_lines, 1)

    def test_huge_tool_output_is_clipped(self):
        s, c = self.new()
        start, _ = self.turn(s, c, "[[bigout: 300]]", answer=lambda a: dict(decision="allow"))
        out = c.of("tool_result", start)[0]["out"]
        self.assertLess(len(out["stdout"]), 101000)
        self.assertIn("已截断", out["stdout"])


class Subscribers(Base):
    def test_backlog_and_live_events_never_overlap(self):
        s, c = self.new()
        self.turn(s, c, "one")
        mid = s.seq
        q, backlog = s.subscribe(after=mid - 2)
        self.assertEqual([e["seq"] for e in backlog], list(range(mid - 1, mid + 1)))
        s.send_message("two")
        got = []
        while True:
            ev = q.get(timeout=10)
            got.append(ev)
            if ev["type"] == "done":
                break
        self.assertTrue(all(e.get("seq", mid + 1) > mid for e in got))
        s.unsubscribe(q)

    def test_slow_clients_are_dropped_not_buffered_forever(self):
        s, _ = self.new()
        q, _ = s.subscribe(0)
        for _ in range(10050):
            s._emit({"type": "notice", "level": "info", "text": "x"})
        self.assertTrue(q.lagged)
        self.assertNotIn(q, s.subs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
