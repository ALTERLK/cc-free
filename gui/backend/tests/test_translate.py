"""Translator tests against REAL recorded engine output (tests/fixtures/*.raw.jsonl, recorded with the scripts in gui/g0)."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from ccgui.translate import Translator, hunks_diff, hunks_from_content, normalize_result  # noqa: E402


def load(name):
    """Engine -> host events of a recording, minus control_responses (the real EngineProcess consumes those)."""
    evs = []
    with open(os.path.join(HERE, "fixtures", name + ".raw.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if r["dir"] != "out":
                continue
            try:
                ev = json.loads(r["line"])
            except ValueError:
                continue
            if ev.get("type") != "control_response":
                evs.append(ev)
    return evs


def translate(name):
    tr = Translator()
    out = []
    for ev in load(name):
        out += tr.feed(ev)
    return tr, out


def of(out, typ):
    return [e for e in out if e["type"] == typ]


class TranslateTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr, cls.out = translate("jsonl")           # write -> edit -> bash -> read, every ask allowed

    def test_tool_calls_and_results_pair_up(self):
        tools, results = of(self.out, "tool"), of(self.out, "tool_result")
        self.assertEqual([t["name"] for t in tools], ["Write", "Edit", "Bash", "Read"])
        self.assertEqual([r["id"] for r in results], [t["id"] for t in tools])
        self.assertTrue(all(r["ok"] for r in results))
        self.assertTrue(all("dur_ms" in r for r in results))

    def test_result_shapes_are_normalised(self):
        w, e, b, r = [x["out"] for x in of(self.out, "tool_result")]
        self.assertEqual((w["kind"], w["create"], w["add"], w["dele"]), ("write", True, 2, 0))
        self.assertEqual(w["hunks"][0]["lines"], [["+", "alpha"], ["+", "beta"]])
        self.assertEqual((e["kind"], e["add"], e["dele"]), ("edit", 1, 1))
        self.assertIn(["-", "beta"], e["hunks"][0]["lines"])
        self.assertIn(["+", "gamma"], e["hunks"][0]["lines"])
        self.assertFalse(any(l[1].startswith("\\") for l in e["hunks"][0]["lines"]))   # "\ No newline" markers dropped
        self.assertEqual((b["kind"], b["stdout"]), ("bash", "hi\nerr"))
        self.assertEqual((r["kind"], r["content"], r["lines"]), ("read", "alpha\ngamma", 2))

    def test_permission_decision_is_kept(self):
        sources = [r.get("perm", {}).get("source") for r in of(self.out, "tool_result")]
        self.assertEqual(sources, ["user_temporary", "user_temporary", "config", "config"])

    def test_asks_carry_what_the_card_needs_and_hide_the_rest(self):
        asks = of(self.out, "ask")
        self.assertTrue(asks)
        a = asks[0]
        self.assertEqual((a["tool"], a["interactive"]), ("Write", False))
        self.assertTrue(a["allow_edits"])
        self.assertTrue(a["rid"] and a["tool_id"])
        self.assertNotIn("permission_suggestions", a)                      # addRules would write .claude\settings.local.json

    def test_session_info_and_mode_once(self):
        self.assertEqual(len(of(self.out, "session_info")), 1)
        self.assertEqual([m["mode"] for m in of(self.out, "mode")], ["default"])

    def test_turn_ends_with_one_done(self):
        d = of(self.out, "done")
        self.assertEqual(len(d), 1)
        self.assertTrue(d[0]["ok"])
        self.assertEqual((d[0]["reason"], d[0]["tools"]), ("completed", 4))
        self.assertEqual(self.out[-1]["type"], "done")

    def test_the_engine_echo_of_our_messages_is_dropped(self):
        self.assertEqual(of(self.out, "user"), [])
        self.assertEqual(self.tr.unknown, 0)


class TranslateInterrupts(unittest.TestCase):
    def test_interrupt_flows(self):
        tr, out = translate("interrupt")
        types = [e["type"] for e in out]
        self.assertIn("ask_cancel", types)                                # the pending ask was cancelled by the interrupt
        stops = [e for e in out if e["type"] == "notice" and e["text"] == "已停止"]
        self.assertGreaterEqual(len(stops), 3)                            # tool wait, streaming, pending ask
        dones = of(out, "done")
        self.assertEqual([d["ok"] for d in dones[:2]], [False, True])
        self.assertEqual([d["reason"] for d in dones if not d["ok"]], ["aborted_tools", "aborted_streaming", "aborted_tools"])
        errs = [r for r in of(out, "tool_result") if not r["ok"]]
        self.assertTrue(errs and errs[0]["out"]["kind"] == "text" and errs[0]["out"]["text"])


class TranslateStreaming(unittest.TestCase):
    def test_deltas_are_live_only_and_share_the_id_of_the_final_text(self):
        _, out = translate("queue")
        starts, deltas, texts = of(out, "text_start"), of(out, "text_delta"), of(out, "text")
        self.assertTrue(deltas)
        self.assertTrue(all(e.get("persist") is False for e in starts + deltas))
        self.assertTrue(all("persist" not in e for e in texts))
        ids = {e["id"] for e in starts}
        self.assertTrue(ids & {e["id"] for e in texts}, "final text must reuse the streamed block id")
        first = starts[0]["id"]
        self.assertEqual("".join(d["text"] for d in deltas if d["id"] == first),
                         next(t["text"] for t in texts if t["id"] == first))


class TranslateInteractive(unittest.TestCase):
    def test_ask_user_question_and_exit_plan_mode_are_interactive(self):
        _, out = translate("interactive")
        asks = {a["tool"]: a for a in of(out, "ask")}
        self.assertTrue(asks["AskUserQuestion"]["interactive"])
        self.assertEqual(asks["AskUserQuestion"]["input"]["questions"][0]["options"][1]["label"], "Blue")
        self.assertTrue(asks["ExitPlanMode"]["interactive"])


class TranslateModes(unittest.TestCase):
    def test_modes_and_silent_denials(self):
        _, out = translate("modes")
        # (the rejected switch to bypassPermissions changes nothing, so plan is followed directly by dontAsk)
        self.assertEqual([m["mode"] for m in of(out, "mode")][:5], ["default", "acceptEdits", "plan", "dontAsk", "auto"])
        notes = [e for e in out if e["type"] == "notice" and e["level"] == "warn"]
        self.assertTrue(notes and "Write" in notes[0]["text"])             # dontAsk: denied without asking
        self.assertFalse(any(a["allow_edits"] for a in of(out, "ask") if a["tool"] == "Bash"))

    def test_parallel_tool_calls(self):
        _, out = translate("parallel")
        self.assertEqual(len(of(out, "tool")), 2)
        self.assertEqual(len(of(out, "tool_result")), 2)
        self.assertEqual(len(of(out, "ask")), 2)



class TranslateBackground(unittest.TestCase):
    """Every turn starts with system/init; ours is echoed next. A turn the engine begins by itself (it answers a background
    task that ended) goes straight to output and gets 'auto_turn' first (PROTOCOL.md 17)."""
    INIT = {"type": "system", "subtype": "init", "session_id": "s", "model": "m", "cwd": "c", "tools": []}
    ECHO = {"type": "user", "isReplay": True, "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]}}

    @staticmethod
    def said(text, mid="m1", parent=None):
        return {"type": "assistant", "parent_tool_use_id": parent, "message": {"id": mid, "content": [{"type": "text", "text": text}]}}

    def test_our_turn_has_an_echo_and_no_auto_turn(self):
        tr = Translator()
        out = tr.feed(dict(self.INIT)) + tr.feed(self.ECHO) + tr.feed(self.said("yo"))
        out += tr.feed({"type": "result", "subtype": "success", "is_error": False, "result": "yo"})
        self.assertFalse(of(out, "auto_turn"))

    def test_a_turn_without_echo_is_the_engines_own(self):
        tr = Translator()
        tr.feed({"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": "toolu_1", "description": "look around",
                 "is_backgrounded": True})
        done = tr.feed({"type": "system", "subtype": "task_notification", "task_id": "t1", "tool_use_id": "toolu_1",
                        "status": "completed", "summary": "the whole result"})
        self.assertEqual((done[0]["status"], done[0]["description"]), ("completed", "look around"))
        tr.feed(dict(self.INIT))
        out = tr.feed({"type": "stream_event", "event": {"type": "message_start"}})
        self.assertEqual(out, [{"type": "auto_turn", "after": ["look around"]}])
        self.assertFalse(of(tr.feed(self.said("noted")), "auto_turn"), "once per turn")
        tr.feed({"type": "result", "subtype": "success", "is_error": False, "result": "noted"})
        tr.feed(dict(self.INIT))
        tr.feed(self.ECHO)
        self.assertFalse(of(tr.feed(self.said("x", "m3")), "auto_turn"), "the next one is ours again")

    def test_sub_agent_output_between_init_and_echo_does_not_decide(self):
        tr = Translator()
        tr.feed(dict(self.INIT))
        self.assertFalse(of(tr.feed(self.said("sub", parent="toolu_1")), "auto_turn"))
        tr.feed(self.ECHO)
        self.assertFalse(of(tr.feed(self.said("main", "m2")), "auto_turn"))

    def test_a_background_agents_calls_are_counted_in_no_turn(self):
        tr = Translator()
        tr.feed(dict(self.INIT))
        tr.feed(self.ECHO)
        tr.feed({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "toolu_ag", "name": "Agent", "input": {}}]}})
        tr.feed({"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": "toolu_ag", "description": "d",
                 "is_backgrounded": True})
        tr.feed({"type": "assistant", "parent_tool_use_id": "toolu_ag",
                 "message": {"id": "s1", "content": [{"type": "tool_use", "id": "toolu_r", "name": "Read", "input": {}}]}})
        done = tr.feed({"type": "result", "subtype": "success", "is_error": False, "result": "x"})
        self.assertEqual(done[-1]["tools"], 1, "only the Agent call itself")

    def test_async_launch_result_reads_as_started_in_the_background(self):
        r = normalize_result({"isAsync": True, "status": "async_launched", "agentId": "a1"}, "Async agent launched successfully.")
        self.assertTrue(r["background"])
        self.assertIn("后台", r["text"])


class HelperTests(unittest.TestCase):
    def test_diff_helpers(self):
        h = hunks_diff("a\nb\nc\n", "a\nB\nc\n")
        self.assertEqual([x[0] for x in h[0]["lines"] if x[0] != " "], ["-", "+"])
        self.assertEqual(len(hunks_from_content("x\ny\n")[0]["lines"]), 2)

    def test_long_output_is_clipped_for_the_ui(self):
        out = normalize_result({"stdout": "x" * 300000, "stderr": ""}, "")
        self.assertLess(len(out["stdout"]), 101000)
        self.assertIn("已截断", out["stdout"])

    def test_unknown_event_types_are_counted_not_fatal(self):
        tr = Translator()
        self.assertEqual(tr.feed({"type": "something_new"}), [])
        self.assertEqual(tr.unknown, 1)

    def test_sub_agent_events_are_tagged_with_their_parent(self):
        tr = Translator()
        evs = tr.feed({"type": "assistant", "parent_tool_use_id": "toolu_1",
                       "message": {"id": "m1", "content": [{"type": "text", "text": "hi"}]}})
        self.assertEqual(evs[0]["parent"], "toolu_1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
