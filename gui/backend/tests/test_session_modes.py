"""The session layer against the scripted engine: the five modes (auto / skip answered by the policy layer), key
files refused in every mode, "总是允许" (engine session rules + remembered across reopen), plan approval targets, queued
messages (withdraw / send now / stop), crash reconnects with a budget, the loop guard, backups + undo, rule reloads."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import RUN, Collector, Env, is_, until  # noqa: E402
import ccgui.session as S  # noqa: E402
from ccgui.session import SessionError  # noqa: E402


def bash(cmd, **extra):
    return "[[tool: Bash|%s]]" % json.dumps(dict({"command": cmd}, **extra))


class Base(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.cols = []
        self.work = os.path.join(self.env.root, "work")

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
        """Send a message, wait for its done; answer(card) -> kwargs for answer_permission (None: fail on a card)."""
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

    def settings(self, s):
        a = s.engine.argv
        with open(a[a.index("--settings") + 1], encoding="utf-8") as f:
            return json.load(f)["permissions"]


class SettingsFile(Base):
    def test_every_launch_gets_deny_rules_for_key_files_and_the_file_goes_away_on_close(self):
        s, c = self.new()
        a = s.engine.argv
        path = a[a.index("--settings") + 1]
        self.assertTrue(path.startswith(self.env.cfg.gui_dir("launch")), "inside cc-free's own config dir")
        perms = self.settings(s)
        env_file = os.path.join(self.env.root, "endpoint.env").replace("\\", "/")
        if os.name != "nt":
            env_file = "/" + env_file                     # the engine's spelling of an absolute path: //Users/...
        self.assertIn("Read(%s)" % env_file, perms["deny"])
        self.assertIn("Edit(%s)" % env_file, perms["deny"])
        self.assertIn("Read(%s*)" % env_file, perms["deny"], "endpoint.env.bak and friends too")
        self.assertEqual(perms["allow"], [])
        with open(path, encoding="utf-8") as f:
            self.assertIs(json.load(f)["useAutoModeDuringPlan"], False, "plan mode asks a person, not auto mode's server check")
        self.env.manager.close(s.id)
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(os.path.join(self.work, ".claude")), "nothing is written into the project")

    def doc(self, s):
        a = s.engine.argv
        with open(a[a.index("--settings") + 1], encoding="utf-8") as f:
            return json.load(f)

    def test_a_project_inside_cc_frees_own_repository_does_not_get_its_git_status(self):
        """The default work folder sits inside cc-free's git repository: the engine's git snapshot would show that repository
        as the project's, and models went off exploring it (task_eval, 2026-11-29)."""
        os.makedirs(os.path.join(self.env.root, ".git"), exist_ok=True)
        os.makedirs(self.work, exist_ok=True)
        s, c = self.new(cwd=self.work)
        self.assertIs(self.doc(s).get("includeGitInstructions"), False)
        note = s._init_fields().get("appendSystemPrompt", "")
        self.assertIn("install of the app", note)
        self.assertIn(self.work, note)

    def test_a_project_with_its_own_repository_keeps_git(self):
        os.makedirs(os.path.join(self.env.root, ".git"), exist_ok=True)
        own = os.path.join(self.work, "own")
        os.makedirs(os.path.join(own, ".git"), exist_ok=True)
        s, c = self.new(cwd=own)
        self.assertNotIn("includeGitInstructions", self.doc(s))
        self.assertNotIn("install of the app", s._init_fields().get("appendSystemPrompt", ""))

    def test_without_a_repository_above_nothing_changes(self):
        os.makedirs(self.work, exist_ok=True)
        s, c = self.new(cwd=self.work)
        self.assertNotIn("includeGitInstructions", self.doc(s))

    def test_the_engine_refuses_reading_a_key_file_without_asking(self):
        s, c = self.new()
        target = os.path.join(self.env.root, "endpoint.env").replace("\\", "/")
        start, done = self.turn(s, c, '[[tool: Read|{"file_path": "%s"}]]' % target)
        self.assertNotIn("ask", c.types(start))
        self.assertTrue(any(n.get("tool") == "Read" for n in c.of("notice", start)))
        self.assertFalse(c.of("tool_result", start)[0]["ok"])


class AutoMode(Base):
    def test_routine_work_runs_without_a_card(self):
        s, c = self.new("auto")
        self.assertEqual(s.engine.argv[s.engine.argv.index("--permission-mode") + 1], "manual", "the engine keeps asking us")
        start, done = self.turn(s, c, bash("npm test"))
        self.assertTrue(done["ok"])
        auto = c.of("auto", start)
        self.assertEqual([(a["decision"], a["level"], a["mode"]) for a in auto], [("allow", "safe", "auto")])
        self.assertTrue(c.of("tool_result", start)[0]["ok"])
        start, done = self.turn(s, c, '[[tool: Write|{"file_path": "a.txt", "content": "hi"}]]')
        self.assertEqual(c.of("auto", start)[0]["decision"], "allow")
        self.assertEqual(s.mode, "auto", "the engine's own 'default' is shown as 自动")
        self.assertNotIn("mode", c.types(start))

    def test_dangerous_commands_are_refused_and_the_model_is_told_why(self):
        s, c = self.new("auto")
        start, done = self.turn(s, c, bash("rm -rf C:/"))
        a = c.of("auto", start)[0]
        self.assertEqual((a["decision"], a["level"]), ("deny", "danger"))
        res = c.of("tool_result", start)[0]
        self.assertFalse(res["ok"])
        self.assertIn("cc-free 自动拒绝了这个操作", res["out"]["text"])
        self.assertTrue(done["ok"], "the turn goes on: the model can choose another way")

    def test_unsure_actions_get_a_card_with_a_recommendation(self):
        s, c = self.new("auto")
        start = c.mark()
        s.send_message(bash("git push origin main"))
        _, card = c.wait(is_("ask"), start=start)
        self.assertTrue(card["unsure"])
        self.assertEqual((card["verdict"]["level"], card["recommend"]), ("uncertain", "deny"))
        self.assertEqual([o["label"] for o in card["options"]], ["总是允许 git push origin main（这个项目）"],
                         "the engine suggested 'git push *', which would also cover --force: only the exact command")
        self.assertNotIn("auto", c.types(start))
        s.answer_permission(card["rid"], "deny", message="not now")
        c.wait(is_("done"), start=start)

    def test_key_files_are_refused_in_every_mode(self):
        target = os.path.join(self.env.root, "endpoint.env").replace("\\", "/")
        for mode in ("default", "acceptEdits", "auto", "skip"):
            s, c = self.new(mode)
            start, done = self.turn(s, c, bash("head -1 %s" % target))
            a = c.of("auto", start)
            self.assertEqual([(x["decision"], x["level"]) for x in a], [("deny", "secret")], mode)
            self.env.manager.close(s.id)

    def test_switching_to_auto_answers_a_waiting_card(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(bash("npm test"))
        _, card = c.wait(is_("ask"), start=start)
        self.assertFalse(card["unsure"])
        s.set_mode("auto")
        c.wait(is_("done"), start=start)
        self.assertEqual(c.of("auto", start)[0]["decision"], "allow")
        self.assertEqual(c.of("ask_done", start)[0].get("auto"), True, "the card goes away")


class SkipMode(Base):
    def test_needs_confirmation_then_allows_all_but_the_irreversible(self):
        s, c = self.new()
        with self.assertRaises(SessionError) as cm:
            s.set_mode("skip")
        self.assertEqual(cm.exception.code, "confirm_required")
        s.set_mode("skip", confirm=True)
        start, done = self.turn(s, c, bash("git push origin main"))
        self.assertEqual(c.of("auto", start)[0]["decision"], "allow")
        start, done = self.turn(s, c, bash("rm -rf C:/"))
        self.assertEqual(c.of("auto", start)[0]["decision"], "deny")


class AlwaysAllow(Base):
    def test_a_rule_works_at_once_is_remembered_and_survives_reopening(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(bash("npm test"))
        _, card = c.wait(is_("ask"), start=start)
        opt = card["options"][0]
        self.assertEqual((opt["label"], opt["persist"]), ("总是允许以 npm test 开头的命令（这个项目）", True))
        self.assertEqual(card["recommend"], opt["id"], "safe + a rule: 总是允许 is the recommended button")
        r = s.answer_permission(card["rid"], "allow", option=opt["id"])
        self.assertEqual(r, {"ok": True, "decision": "allow"})
        c.wait(is_("done"), start=start)
        self.assertEqual(c.of("ask_done", start)[0]["label"], opt["label"])
        start, done = self.turn(s, c, bash("npm test -- --watch=false"))      # the engine's own session rule
        self.assertNotIn("ask", c.types(start))
        self.assertEqual(self.env.manager.rules.rules_for(self.work), ["Bash(npm test *)"])
        self.assertTrue(self.env.cfg.gui_dir("permissions.json").startswith(self.env.home))
        self.env.manager.close(s.id)
        s2, c2 = self.new()                                                    # reopened: given back through --settings
        self.assertEqual(self.settings(s2)["allow"], ["Bash(npm test *)"])
        start, done = self.turn(s2, c2, bash("npm test"))
        self.assertNotIn("ask", c2.types(start))
        self.assertFalse(os.path.exists(os.path.join(self.work, ".claude")))

    def test_no_always_option_for_dangerous_actions(self):
        s, c = self.new()
        start = c.mark()
        s.send_message(bash("rm -rf C:/"))
        _, card = c.wait(is_("ask"), start=start)
        self.assertEqual((card["options"], card["recommend"], card["verdict"]["level"]), ([], "deny", "danger"))
        s.answer_permission(card["rid"], "deny")
        c.wait(is_("done"), start=start)

    def test_reading_another_folder_is_granted_for_this_session_only(self):
        ext = tempfile.mkdtemp(prefix="ext-", dir=RUN)
        self.addCleanup(shutil.rmtree, ext, True)
        f1, f2 = (os.path.join(ext, n).replace("\\", "/") for n in ("a.txt", "b.txt"))
        s, c = self.new()
        start = c.mark()
        s.send_message('[[tool: Read|{"file_path": "%s"}]]' % f1)
        _, card = c.wait(is_("ask"), start=start)
        opt = card["options"][0]
        self.assertFalse(opt["persist"])
        self.assertTrue(opt["label"].startswith("总是允许读 ") and opt["label"].endswith("（本会话）"), opt["label"])
        s.answer_permission(card["rid"], "allow", option=opt["id"])
        c.wait(is_("done"), start=start)
        start, _ = self.turn(s, c, '[[tool: Read|{"file_path": "%s"}]]' % f2)
        self.assertNotIn("ask", c.types(start))
        self.assertEqual(self.env.manager.rules.rules_for(self.work), [], "not remembered")

    def test_a_folder_with_key_files_is_never_offered(self):
        s, c = self.new()
        start = c.mark()
        s.send_message('[[tool: Read|{"file_path": "%s"}]]' % os.path.join(self.env.root, "x.txt").replace("\\", "/"))
        _, card = c.wait(is_("ask"), start=start)
        self.assertEqual(card["options"], [], "cc-free's own folder holds endpoint.env")
        s.answer_permission(card["rid"], "deny")
        c.wait(is_("done"), start=start)


class PlanApproval(Base):
    PLAN = '[[tool: ExitPlanMode|{"plan": "1. write a.txt"}]]'

    def approve(self, target):
        s, c = self.new("plan")
        start = c.mark()
        s.send_message(self.PLAN)
        _, card = c.wait(is_("ask"), start=start)
        self.assertEqual((card["plan_modes"], card["recommend"]), (["auto", "acceptEdits", "default"], "acceptEdits"))
        s.answer_permission(card["rid"], "allow", plan_mode=target)
        c.wait(is_("done"), start=start)
        return s, c

    def test_approve_into_accept_edits(self):
        s, c = self.approve("acceptEdits")
        self.assertEqual(s.mode, "acceptEdits")
        start, done = self.turn(s, c, '[[tool: Write|{"file_path": "a.txt", "content": "hi"}]]')
        self.assertNotIn("ask", c.types(start))
        self.assertNotIn("auto", c.types(start), "the engine itself no longer asks")

    def test_approve_into_auto(self):
        s, c = self.approve("auto")
        self.assertEqual(s.mode, "auto")
        start, done = self.turn(s, c, bash("npm test"))
        self.assertEqual(c.of("auto", start)[0]["decision"], "allow")

    def test_keep_planning(self):
        s, c = self.new("plan")
        start, done = self.turn(s, c, self.PLAN, answer=lambda a: dict(decision="deny", message="再想想第二步"))
        self.assertEqual(s.mode, "plan")
        self.assertIn("再想想第二步", c.of("tool_result", start)[0]["out"]["text"])
        with self.assertRaises(SessionError):
            s2, c2 = self.new("plan")
            st = c2.mark()
            s2.send_message(self.PLAN)
            _, card = c2.wait(is_("ask"), start=st)
            s2.answer_permission(card["rid"], "allow", plan_mode="skip")


class Queue(Base):
    def acked(self, s, u):
        """The engine confirmed it queued the message (command_lifecycle 'queued'; not shown in the browser)."""
        self.assertTrue(until(lambda: (s.queued.get(u) or {}).get("acked")), "never queued by the engine")

    def busy(self, s, c):
        start = c.mark()
        s.send_message("[[slow: 40]]")
        c.wait(is_("text_delta"), start=start)
        return start

    def test_withdraw_a_queued_message(self):
        s, c = self.new()
        start = self.busy(s, c)
        u = str(uuid.uuid4())
        r = s.send_message("second", client_id=u)
        self.assertEqual((r["uuid"], r["queued"], r["duplicate"]), (u, True, False))
        self.assertEqual(s.send_message("second", client_id=u)["duplicate"], True)
        self.assertEqual(s.snapshot()["queued"], [{"uuid": u, "text": "second"}])
        self.acked(s, u)
        self.assertEqual(s.queue_action("cancel", u), {"cancelled": True, "uuid": u, "text": "second"})
        self.assertEqual(s.queue_action("cancel", u), {"already": True, "uuid": u})
        s.interrupt()
        self.assertTrue(until(lambda: s.state == "idle"))
        time.sleep(0.5)
        self.assertNotIn("mock: second", [e["text"] for e in c.of("text", start)], "the model never saw it")
        self.assertEqual((s.inflight, s.snapshot()["queued"]), (0, []))

    def test_send_now(self):
        s, c = self.new()
        start = self.busy(s, c)
        u = s.send_message("third")["uuid"]
        self.acked(s, u)
        s.queue_action("send_now", u)
        _, first = c.wait(is_("done"), start=start)
        self.assertFalse(first["ok"], "the running turn stops")
        self.assertTrue(until(lambda: "mock: third" in [e["text"] for e in c.of("text", start)]))
        self.assertTrue(until(lambda: s.state == "idle"))
        self.assertEqual(s.inflight, 0)

    def test_stop_cancels_the_queue_and_hands_the_texts_back(self):
        s, c = self.new()
        start = self.busy(s, c)
        a = s.send_message("a")["uuid"]
        b = s.send_message("b")["uuid"]
        self.acked(s, b)
        r = s.interrupt()
        self.assertEqual(sorted((x["uuid"], x["text"]) for x in r["cancelled"]), sorted([(a, "a"), (b, "b")]))
        self.assertTrue(until(lambda: s.state == "idle"))
        time.sleep(0.4)
        texts = [e["text"] for e in c.of("text", start)]
        self.assertFalse(any(t in ("mock: a", "mock: b") for t in texts))
        self.assertEqual(s.inflight, 0)
        start2, done = self.turn(s, c, "after")
        self.assertTrue(done["ok"])


class CrashRecovery(Base):
    def setUp(self):
        super().setUp()
        self._delays = S.RESTART_DELAYS
        S.RESTART_DELAYS = (0.05, 0.05)

    def tearDown(self):
        S.RESTART_DELAYS = self._delays
        super().tearDown()

    def test_a_crash_reconnects_with_resume_then_gives_up_with_a_reconnect_button(self):
        s, c = self.new()
        self.turn(s, c, "first")
        for n in (1, 2):
            start = c.mark()
            s.send_message("[[crash]]")
            c.wait(lambda e: e["type"] == "notice" and "自动重连" in e.get("text", ""), start=start)
            self.assertTrue(until(lambda: s.state == "idle", 15), "reconnected (%d)" % n)
            self.assertIn("--resume", s.engine.argv)
        start, done = self.turn(s, c, "still here")
        self.assertTrue(done["ok"])
        start = c.mark()
        s.send_message("[[crash]]")
        _, e = c.wait(is_("error"), start=start)
        self.assertTrue(e["can_restart"])
        self.assertTrue(s.snapshot()["can_restart"])
        self.assertEqual(s.restart(), {"ok": True, "state": "starting"})
        self.assertTrue(until(lambda: s.state == "idle", 15))
        self.assertEqual(s.restart()["already"], True)
        start, done = self.turn(s, c, "back again")
        self.assertTrue(done["ok"])
        self.env.manager.close(s.id)
        with self.assertRaises(SessionError):
            s.restart()

    def test_a_crash_before_any_turn_is_an_error_at_once(self):
        s, c = self.new()
        start = c.mark()
        s.send_message("[[crash]]")
        _, e = c.wait(is_("error"), start=start)
        self.assertFalse(e["can_restart"])


class LoopGuard(Base):
    def test_the_same_failing_command_three_times_stops_the_turn(self):
        s, c = self.new("auto")
        call = 'Bash|{"command": "npm test", "_fail": true}'
        start, done = self.turn(s, c, "[[tools: %s]]" % " ;; ".join([call] * 6))
        self.assertTrue(any(n.get("guard") for n in c.of("notice", start)))
        self.assertFalse(done["ok"])
        self.assertLess(len(c.of("tool_result", start)), 6)

    def test_asking_again_and_again_for_what_was_refused_stops_the_turn(self):
        s, c = self.new("auto")
        call = 'Bash|{"command": "rm -rf C:/"}'
        start, done = self.turn(s, c, "[[tools: %s]]" % " ;; ".join([call] * 6))
        self.assertTrue(any(n.get("guard") for n in c.of("notice", start)))
        self.assertLess(len(c.of("auto", start)), 6)


class BackupAndUndo(Base):
    def test_a_delete_is_backed_up_first_and_can_be_undone_once(self):
        os.makedirs(self.work, exist_ok=True)
        f = os.path.join(self.work, "a.txt")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("precious")
        s, c = self.new("auto")
        start, done = self.turn(s, c, bash("rm a.txt"))
        b = c.of("backup", start)[0]
        self.assertEqual(b["files"], 1)
        tid = c.of("tool", start)[0]["id"]
        self.assertEqual(b["tool_id"], tid)
        os.remove(f)                                       # what the real command would have done
        r = s.undo(tid)
        self.assertEqual((r["restored"], r["already"]), (1, False))
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "precious")
        self.assertEqual(c.wait(is_("undo"), start=start)[1]["tool_id"], tid)
        self.assertTrue(s.undo(tid)["already"])
        with self.assertRaises(SessionError) as cm:
            s.undo("toolu_never")
        self.assertEqual(cm.exception.code, "no_backup")
        self.assertTrue(os.path.isdir(self.env.cfg.gui_dir("backups", s.id)), "backups live in cc-free's own folder")

    def test_a_manual_allow_backs_up_too(self):
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, "b.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        s, c = self.new()
        start, done = self.turn(s, c, bash("rm b.txt"), answer=lambda a: dict(decision="allow"))
        self.assertEqual(c.of("backup", start)[0]["files"], 1)


class RuleReload(Base):
    def test_removing_a_rule_restarts_an_idle_session_with_the_new_rules(self):
        self.env.manager.rules.add(self.work, "Bash(npm test *)", "x")
        s, c = self.new()
        self.assertEqual(self.settings(s)["allow"], ["Bash(npm test *)"])
        start = c.mark()
        self.assertEqual(self.env.manager.remove_rule(self.work, "Bash(npm test *)"), {"removed": True})
        c.wait(lambda e: e["type"] == "notice" and "权限规则改了" in e.get("text", ""), start=start)
        self.assertTrue(until(lambda: s.state == "idle"))
        self.assertEqual(self.settings(s)["allow"], [])
        self.assertIn("--resume", s.engine.argv) if s.has_turns else self.assertIn("--session-id", s.engine.argv)
        start, _ = self.turn(s, c, bash("npm test"), answer=lambda a: dict(decision="allow"))
        self.assertIn("ask", c.types(start), "the rule is really gone")
        self.assertEqual(self.env.manager.remove_rule(self.work, "Bash(npm test *)"), {"removed": False})



class Background(Base):
    """2.1.328 runs sub-agents in the background: the engine answers each one that ends in a turn of its own (no message of
    ours). It is counted like ours (busy, then idle), and nothing restarts the engine while such work runs (PROTOCOL 17)."""

    def test_the_engines_own_turn_is_counted_and_shown_busy(self):
        s, c = self.new()
        start, done = self.turn(s, c, "[[bgagent: 0.6]]")
        self.assertTrue(done["ok"])
        self.assertEqual(len(s.bg_tasks), 1, "still running after its turn ended")
        self.assertEqual(s.snapshot()["bg_tasks"], 1)
        j, auto = c.wait(is_("auto_turn"), start=start)
        self.assertEqual(auto["after"], ["mock agent"])
        k, _ = c.wait(is_("state", state="busy"), start=j)
        c.wait(lambda e: e["type"] == "text" and e.get("text") == "noted", start=k)
        c.wait(is_("state", state="idle"), start=k)
        self.assertEqual((s.inflight, s.bg_tasks), (0, set()))
        task = [e for e in c.events[start:] if e["type"] == "task"]
        self.assertEqual([(e["status"], e["description"]) for e in task], [("running", "mock agent"), ("completed", "mock agent")])

    def test_a_rules_restart_waits_for_background_work(self):
        self.env.manager.rules.add(self.work, "Bash(npm test *)", "x")
        s, c = self.new()
        start, _ = self.turn(s, c, "[[bgagent: 1.0]]")
        gen = s.gen
        self.env.manager.remove_rule(self.work, "Bash(npm test *)")
        time.sleep(0.3)
        self.assertEqual(s.gen, gen, "a restart now would end the agent")
        self.assertTrue(s.restart_after_turn)
        j, _ = c.wait(lambda e: e["type"] == "notice" and "权限规则改了" in e.get("text", ""), timeout=15, start=start)
        self.assertIn("auto_turn", c.types(start)[:j - start], "the agent's own turn came first")
        self.assertTrue(until(lambda: s.state == "idle"))
        self.assertEqual(self.settings(s)["allow"], [])

    def test_a_profile_switch_is_refused_while_background_work_runs(self):
        s, c = self.new()
        self.turn(s, c, "[[bgagent: 1.5]]")
        with self.assertRaises(SessionError) as cm:
            s.switch_profile(self.env.manager.profile("chat"))
        self.assertIn("后台", cm.exception.message)
        c.wait(is_("auto_turn"))
        self.assertTrue(until(lambda: s.state == "idle"))
        s.switch_profile(self.env.manager.profile("chat"))           # fine once it is done


if __name__ == "__main__":
    unittest.main(verbosity=2)
