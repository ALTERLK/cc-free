"""EngineProcess in isolation: framing, control round trips, echo dropping, exit handling, kill, big lines."""
import os
import sys
import threading
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import MOCK, until  # noqa: E402
from ccgui.engine import EngineGone, EngineProcess  # noqa: E402

PY = [sys.executable, "-I", "-X", "utf8"]


def mock_argv(*extra):
    return PY + [MOCK, "--permission-mode", "manual", "--session-id", str(uuid.uuid4())] + list(extra)


def user_msg(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.events, self.exits, self.engines = [], [], []

    def tearDown(self):
        for e in self.engines:
            e.close(grace=0.5)

    def start(self, argv, **kw):
        e = EngineProcess(argv, dict(os.environ), os.getcwd(), on_event=kw.pop("on_event", self.events.append),
                          on_exit=kw.pop("on_exit", self.exits.append), **kw).start()
        self.engines.append(e)
        return e

    def types(self):
        return [e.get("type") for e in list(self.events)]


class Framing(Base):
    def test_initialize_round_trip_and_a_turn(self):
        e = self.start(mock_argv())
        resp = e.control("initialize", timeout=15)
        self.assertEqual(resp["subtype"], "success")
        self.assertEqual(resp["response"]["current_permission_mode"], "default")
        e.send(user_msg("hi"))
        self.assertTrue(until(lambda: "result" in self.types()))
        self.assertIn("assistant", self.types())
        self.assertIn("stream_event", self.types())

    def test_control_responses_are_consumed_and_the_engines_echoes_are_dropped(self):
        e = self.start(mock_argv())
        e.control("initialize", timeout=15)
        e.send({"type": "control_response", "response": {"subtype": "success", "request_id": "some-engine-id", "response": {}}})
        e.send(user_msg("after the stray response"))                       # the mock echoes it back like the real engine does
        self.assertTrue(until(lambda: "result" in self.types()))
        self.assertNotIn("control_response", self.types())

    def test_non_json_and_non_object_lines_are_kept_as_text(self):
        e = self.start(mock_argv())
        e.control("initialize", timeout=15)
        e.send(user_msg("[[garbage]]"))
        self.assertTrue(until(lambda: "result" in self.types()))
        texts = [x["text"] for x in self.events if x.get("type") == "_text"]
        self.assertEqual(texts, ["this is not json", "[1, 2, 3]"])
        self.assertEqual(e.bad_lines, 2)

    def test_unicode_and_a_huge_line_both_directions(self):
        e = self.start(mock_argv())
        e.control("initialize", timeout=15)
        big = "段落😀" * 60000                                              # ~ 420 KB of UTF-8 in one JSON line
        e.send(user_msg(big))
        self.assertTrue(until(lambda: "result" in self.types(), 30))
        echoed = [x for x in self.events if x.get("type") == "user" and x.get("isReplay")][0]
        self.assertEqual(echoed["message"]["content"][0]["text"], big)

    def test_a_huge_output_line(self):
        e = self.start(PY + [MOCK, "--permission-mode", "bypassPermissions"])          # no asks: the tool runs at once
        e.control("initialize", timeout=15)
        e.send(user_msg("[[bigout: 700]]"))
        self.assertTrue(until(lambda: "result" in self.types(), 30))
        res = [x for x in self.events if x.get("type") == "user" and x.get("tool_use_result")][0]
        self.assertEqual(len(res["tool_use_result"]["stdout"]), 700 * 1024)

    def test_stderr_is_captured_and_bounded(self):
        code = "import sys\nfor i in range(200): sys.stderr.write('line %d\\n' % i)\nsys.stderr.flush()\nsys.stdin.readline()\n"
        e = self.start(PY + ["-c", code])
        self.assertTrue(until(lambda: len(e.stderr_tail) == 60 and e.stderr_tail[-1] == "line 199"))
        self.assertEqual(e.stderr_tail[0], "line 140")                       # maxlen 60


class Failures(Base):
    def test_exit_is_reported_once_with_the_code(self):
        e = self.start(PY + ["-c", "import sys; sys.stdin.readline(); sys.exit(5)"])
        e.send({"type": "ping"})
        self.assertTrue(until(lambda: self.exits))
        time.sleep(0.3)
        self.assertEqual(self.exits, [5])
        self.assertFalse(e.alive())
        self.assertEqual(e.returncode, 5)
        with self.assertRaises(EngineGone):
            e.send({"type": "ping"})
        with self.assertRaises(EngineGone):
            e.control("anything", timeout=1)

    def test_a_pending_control_fails_fast_when_the_engine_dies(self):
        e = self.start(PY + ["-c", "import sys; sys.stdin.readline(); sys.exit(1)"])
        t0 = time.time()
        with self.assertRaises(EngineGone):
            e.control("initialize", timeout=20)
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(e._pending, {})

    def test_control_timeout_cleans_up(self):
        e = self.start(PY + ["-c", "import sys, time; sys.stdin.readline(); time.sleep(30)"])
        with self.assertRaises(TimeoutError):
            e.control("initialize", timeout=0.5)
        self.assertEqual(e._pending, {})
        self.assertTrue(e.alive())

    def test_a_late_answer_after_a_timeout_is_ignored(self):
        e = self.start(mock_argv(), on_event=self.events.append)
        w = e.control_start("initialize")
        with self.assertRaises(TimeoutError):
            w.wait(0.0)                                                     # gave up immediately; the answer arrives later
        time.sleep(1.0)
        self.assertNotIn("control_response", self.types())                  # and is not leaked as an event

    def test_close_kills_a_child_that_ignores_stdin_eof(self):
        e = self.start(PY + ["-c", "import time; time.sleep(60)"])
        t0 = time.time()
        e.close(grace=0.5)
        self.assertLess(time.time() - t0, 10)
        self.assertFalse(e.alive())
        self.assertTrue(e.wait_exit(1))

    def test_close_is_idempotent_and_safe_before_start(self):
        e = EngineProcess(PY + ["-c", "pass"], dict(os.environ), os.getcwd(), on_event=lambda ev: None)
        e.close()
        e2 = self.start(mock_argv())
        e2.close(grace=2)
        e2.close(grace=2)
        self.assertFalse(e2.alive())

    def test_a_failing_callback_does_not_kill_the_reader(self):
        seen = []

        def boom(ev):
            seen.append(ev.get("type"))
            if ev.get("type") == "system":
                raise RuntimeError("callback bug")

        e = self.start(mock_argv(), on_event=boom)
        e.control("initialize", timeout=15)
        e.send(user_msg("hello"))
        self.assertTrue(until(lambda: "result" in seen))
        self.assertGreaterEqual(e.callback_errors, 1)

    def test_a_failing_exit_callback_is_contained(self):
        def boom(code):
            raise RuntimeError("exit callback bug")

        e = self.start(PY + ["-c", "pass"], on_exit=boom)
        self.assertTrue(e.wait_exit(10))
        self.assertTrue(until(lambda: e.callback_errors >= 1))

    def test_concurrent_senders_never_interleave_lines(self):
        e = self.start(mock_argv())
        e.control("initialize", timeout=15)
        n = 8

        def go(i):
            e.send(user_msg("m%d %s" % (i, "x" * 5000)))

        ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertTrue(until(lambda: self.types().count("result") == n, 40))
        self.assertEqual(e.bad_lines, 0)
        echoed = sorted(x["message"]["content"][0]["text"].split()[0] for x in self.events if x.get("isReplay"))
        self.assertEqual(echoed, sorted("m%d" % i for i in range(n)))


class Launch(Base):
    def test_a_missing_executable_raises_at_start(self):
        e = EngineProcess(["definitely-not-a-real-program.exe"], dict(os.environ), os.getcwd(), on_event=lambda ev: None)
        with self.assertRaises(OSError):
            e.start()
        self.assertFalse(e.alive())

    def test_environment_and_cwd_are_passed(self):
        code = "import os, sys, json; print(json.dumps({'type': 'probe', 'x': os.environ.get('CCGUI_TEST_X'), 'cwd': os.getcwd()}), flush=True)"
        env = dict(os.environ, CCGUI_TEST_X="42")
        e = EngineProcess(PY + ["-c", code], env, os.path.dirname(MOCK), on_event=self.events.append, on_exit=self.exits.append).start()
        self.engines.append(e)
        self.assertTrue(until(lambda: self.events))
        self.assertEqual(self.events[0]["x"], "42")
        self.assertEqual(os.path.normcase(self.events[0]["cwd"]), os.path.normcase(os.path.dirname(MOCK)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
