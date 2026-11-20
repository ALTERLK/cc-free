"""End-to-end through the BACKEND with the REAL engine, the REAL launcher and the REAL gateway - against the offline fake model.

Free and offline: backend HTTP/SSE -> cc-free.bat -> Claude Code 2.1.328 -> gateway (free loopback port) -> FakeUpstream.
Nothing here reads endpoint.env or contacts the internet; the engine's config dir is a scratch folder under gui\\testkit\\run.

    python -I -X utf8 E:\\cc-free\\gui\\backend\\tests\\e2e_offline.py          (about 1-2 minutes)
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "testkit"))
from harness import Stack  # noqa: E402
from fake_mcp import FakeMcp  # noqa: E402
from support import Api, Sse, until  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))     # the cc-free root (E:\cc-free on Windows)
GH_TOKEN = "github_pat_E2EFAKE0123456789abcdefghijklmn"     # made up: only the fake MCP server (G8) knows it
PROFILES = {"version": 2, "default": "normal", "vision": "seer", "profiles": {
    "normal": {"name": "Normal", "upstream": "default", "model": "mock-a"},
    "second": {"name": "Second", "upstream": "default", "model": "mock-b", "context_window": 200000},   # G10: --autocompact
    # G7: a model that can see images and takes an effort level (the fake upstream records both)
    "seer": {"name": "Seer", "upstream": "default", "model": "mock-v", "vision": True, "effort": ["low", "medium", "high", "xhigh", "max"]},
}}


def tiny_png(w=8, h=8):
    """A valid red PNG, written without Pillow."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
BUGGY = "def add(a, b):\n    return a - b\n"
TEST = ("import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n\n\nif __name__ == '__main__':\n    unittest.main()\n")


def tree_digest(path):
    """Cheap fingerprint of a folder tree (names, sizes, mtimes) to prove nothing in it changed."""
    h = hashlib.sha256()
    n = 0
    for d, dirs, files in os.walk(path):
        dirs.sort()
        for fn in sorted(files):
            p = os.path.join(d, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            h.update(("%s|%d|%d\n" % (os.path.relpath(p, path), st.st_size, st.st_mtime_ns)).encode("utf-8", "replace"))
            n += 1
    return n, h.hexdigest()


PY = "python" if os.name == "nt" else "python3"         # macOS has no `python` command


def py(text):
    """A scripted command line with this system's Python command."""
    return text.replace("python ", PY + " ")


def _posix_procs():
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=60).stdout or ""
    rows = []
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if pid.isdigit() and int(pid) != os.getpid():
            rows.append((int(pid), cmd))
    return rows


def engine_processes(needle):
    """Number of OS processes whose command line mentions `needle` (the session id)."""
    if os.name != "nt":
        return len([1 for pid, cmd in _posix_procs() if needle in cmd and not cmd.startswith("ps ")])
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*%s*' -and $_.ProcessId -ne $PID }).Count" % needle],
                         capture_output=True, text=True, timeout=60)
    return int((out.stdout or "0").strip() or 0)


def kill_engine(sid):
    """Simulate a crash: kill the claude.exe of this test's own session (its id is a fresh UUID, so nothing else matches).
    Returns how many processes were killed."""
    if os.name != "nt":                                   # macOS: cc-free.py execs .../node_modules/.bin/claude
        n = 0
        for pid, cmd in _posix_procs():
            prog = cmd.split(" ")[0]
            if sid in cmd and os.path.basename(prog) in ("claude", "claude.exe"):
                try:
                    os.kill(pid, 9)
                    n += 1
                except OSError:
                    pass
        return n
    ps = ("$n = 0; Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'claude.exe' -and $_.CommandLine -like '*%s*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++ }; $n" % sid)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
    return int((out.stdout or "0").strip() or 0)


# The "key file" of test 8a: a decoy written by the test into this run's scratch config dir (<home>\keys is the key folder
# there). No real key file is ever named in a prompt.
DECOY = "DECOY-NOT-A-KEY-7f3a91"


class E2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = os.path.expanduser("~")
        cls.real_cc_free = os.path.join(home, ".cc-free")
        cls.before_home = tree_digest(cls.real_cc_free) if os.path.isdir(cls.real_cc_free) else None
        gw_log = os.path.join(ROOT, "gateway", "gateway.log")
        cls.before_gw_log = os.stat(gw_log).st_mtime_ns if os.path.isfile(gw_log) else None
        cls.stack = Stack("e2e", profiles=PROFILES)
        cls.tmp = cls.stack.home + "-tmp"                     # the engines' temp root (CLAUDE_CODE_TMPDIR through cc-free.ps1)
        cls.mcp = FakeMcp(token=GH_TOKEN)                     # G8: a stand-in for GitHub's MCP server; 401 without the token
        # G9: computer control on a FAKE desktop (nothing real is clicked or typed); the spec is read when the server starts
        cls.desk_spec = os.path.join(cls.stack.cfg_dir, "desktop.json")
        cls.desk_log = os.path.join(cls.stack.cfg_dir, "desktop-actions.jsonl")
        cfg = Config(root=ROOT, work_dir=cls.stack.work, profiles_file=cls.stack.profiles_file, manage_gateway=False, init_timeout=90,
                     memory_helper=False, auto_judge=False, experience=False,
                     engine_tmp=cls.tmp, connector_urls={"github": cls.mcp.url},
                     computer_args=[("--fake-mac" if sys.platform == "darwin" else "--fake-desktop"), cls.desk_spec,
                                    "--fake-log", cls.desk_log],
                     engine_env={"CC_FREE_ENV": cls.stack.env_file, "CC_FREE_HOME": cls.stack.home,
                                 "GIT_CEILING_DIRECTORIES": os.path.dirname(cls.stack.work)})
        cls.manager = SessionManager(cfg)
        cls.app = App(cfg, cls.manager, None, token="e2e-launch-token")
        cls.httpd = make_server(cls.app, 0)
        threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        cls.api = Api(cls.app)
        assert cls.api.login("e2e-launch-token")
        cls.streams = []

    @classmethod
    def tearDownClass(cls):
        for s in cls.streams:
            s.close()
        cls.manager.close_all()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.stack.stop()
        cls.mcp.stop()

    # ---- helpers -----------------------------------------------------------------------------------------
    def project(self, name):
        d = os.path.join(self.stack.work, name)
        os.makedirs(d, exist_ok=True)
        return d

    def session(self, cwd, **kw):
        st, js = self.api.post("/api/sessions", dict(cwd=cwd, **kw))
        self.assertEqual(st, 201, js)
        sse = Sse(self.api, js["id"])
        self.streams.append(sse)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        return js["id"], sse

    def turn(self, sid, sse, text, decide=None, timeout=120):
        """Send a message, answer permission asks through the API, return (events of this turn, asks, done)."""
        start = len(sse.events)
        st, js = self.api.post("/api/sessions/%s/message" % sid, {"text": text})
        self.assertEqual(st, 202, js)
        asks = []
        while True:
            ev = sse.read_until(lambda e: e["type"] in ("ask", "done"), timeout)
            if ev["type"] == "done":
                return sse.events[start:], asks, ev
            asks.append(ev)
            body = dict((decide or (lambda a: {"decision": "allow"}))(ev), rid=ev["rid"])
            st, js = self.api.post("/api/sessions/%s/permission" % sid, body)
            self.assertEqual(st, 200, js)

    def results(self, events):
        return [e for e in events if e["type"] == "tool_result"]

    # ---- 1. the acceptance flow: read -> edit -> run the tests ---------------------------------------------
    def test_1_read_edit_run_tests(self):
        proj = self.project("calc")
        calc, tests = os.path.join(proj, "calc.py"), os.path.join(proj, "test_calc.py")
        for p, body in ((calc, BUGGY), (tests, TEST)):
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(body)
        sid, sse = self.session(proj)
        script = py("[[seq: read:%s ;; edit:%s|return a - b|return a + b ;; bash:python test_calc.py]] 请修好 add 并跑测试") % (calc, calc)
        events, asks, done = self.turn(sid, sse, script)

        self.assertTrue(done["ok"], done)
        self.assertEqual([a["tool"] for a in asks], ["Edit", "Bash"], "Read needs no permission; Edit and Bash do")
        self.assertEqual([a["allow_edits"] for a in asks], [True, False])
        self.assertEqual(asks[0]["input"]["file_path"], calc)
        res = self.results(events)
        self.assertEqual([r["ok"] for r in res], [True, True, True])
        self.assertEqual(res[0]["out"]["kind"], "read")
        self.assertEqual(res[1]["out"]["kind"], "edit")
        self.assertIn("a + b", json.dumps(res[1]["out"]))
        out = res[2]["out"]
        self.assertEqual(out["kind"], "bash")
        self.assertIn("OK", (out.get("stdout") or "") + (out.get("stderr") or ""), out)
        with open(calc, encoding="utf-8") as f:
            self.assertEqual(f.read(), "def add(a, b):\n    return a + b\n")
        self.assertIn("mock-done rounds=3", [e for e in events if e["type"] == "text"][-1]["text"])
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "state")                      # busy
        self.assertEqual(types.count("ask"), 2)
        self.assertEqual(types.count("ask_done"), 2)
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        self.assertTrue([p for p, _ in self.stack.transcripts() if os.path.basename(p) == sid + ".jsonl"], "the engine wrote its transcript")

    # ---- 2. deny, then 'allow edits for this session' --------------------------------------------------------
    def test_2_deny_and_allow_edits(self):
        proj = self.project("perm")
        a, b, c = (os.path.join(proj, n) for n in ("a.txt", "b.txt", "c.txt"))
        sid, sse = self.session(proj)
        events, asks, done = self.turn(sid, sse, "[[seq: write:%s|nope ;; say:after the denial]]" % a,
                                       decide=lambda ask: {"decision": "deny", "message": "please do not"})
        self.assertTrue(done["ok"], done)
        self.assertFalse(os.path.exists(a), "a denied write must not happen")
        res = self.results(events)
        self.assertFalse(res[0]["ok"])
        self.assertIn("please do not", json.dumps(res[0]["out"], ensure_ascii=False))

        events, asks, done = self.turn(sid, sse, "[[seq: write:%s|one ;; write:%s|two]]" % (b, c),
                                       decide=lambda ask: {"decision": "allow", "allow_edits": True})
        self.assertTrue(done["ok"], done)
        self.assertEqual(len(asks), 1, "after 'allow edits' the second write needs no question")
        self.assertTrue(os.path.isfile(b) and os.path.isfile(c))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], "acceptEdits")
        self.assertEqual([r["perm"]["source"] for r in self.results(events)], ["user_temporary", "config"])

    # ---- 3. stop a running turn, keep using the session --------------------------------------------------------
    def test_3_interrupt_then_continue(self):
        proj = self.project("stop")
        sid, sse = self.session(proj)
        start = len(sse.events)
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[slow: 200]]"})
        sse.read_until(lambda e: e["type"] == "text_delta", 60)
        t0 = time.time()
        self.assertEqual(self.api.post("/api/sessions/%s/interrupt" % sid, {})[0], 200)
        done = sse.read_until(lambda e: e["type"] == "done", 30)
        self.assertLess(time.time() - t0, 10, "stopping is quick")
        self.assertFalse(done["ok"])
        self.assertEqual(done["reason"], "aborted_streaming")
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        events, asks, done2 = self.turn(sid, sse, "[[say: back again]]")
        self.assertTrue(done2["ok"])
        self.assertEqual([e["text"] for e in events if e["type"] == "text"][-1], "back again")
        self.assertGreater(len([e for e in sse.events[start:] if e["type"] == "notice" and e.get("text") == "已停止"]), 0)

    # ---- 4. switching the model profile keeps the conversation -------------------------------------------------
    def test_4_profile_switch_keeps_history(self):
        proj = self.project("switch")
        sid, sse = self.session(proj)
        self.stack.fake.reset()
        events, _, done = self.turn(sid, sse, "[[say: first answer]] remember the word PINEAPPLE")
        self.assertTrue(done["ok"])
        self.assertEqual({r["model"] for r in self.stack.fake.requests}, {"mock-a"})

        st, js = self.api.post("/api/sessions/%s/profile" % sid, {"profile": "second"})
        self.assertEqual(st, 200, js)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["profile"]["id"], "second")
        self.stack.fake.reset()
        events, _, done = self.turn(sid, sse, "[[say: second answer]] what was the word?")
        self.assertTrue(done["ok"])
        main = self.stack.fake.main_requests()
        self.assertTrue(main, "the engine's main loop reached the upstream")
        self.assertEqual({r["model"] for r in self.stack.fake.requests}, {"mock-b"}, "every call now goes to the second model")
        seen = " ".join(main[-1]["user_texts"])
        self.assertIn("PINEAPPLE", seen, "the earlier conversation was resumed under the new profile")
        self.assertIn("what was the word?", seen)

    # ---- 5. close = the whole process tree goes away; reopen = history comes back --------------------------------
    def test_5_close_and_resume(self):
        proj = self.project("resume")
        sid, sse = self.session(proj)
        events, _, done = self.turn(sid, sse, "[[say: noted]] the secret word is KUMQUAT")
        self.assertTrue(done["ok"])
        self.assertGreaterEqual(engine_processes(sid), 1, "the engine is running under this session id")
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)
        self.assertTrue(until(lambda: engine_processes(sid) == 0, 30), "closing the session kills the engine process tree")
        self.assertEqual(self.api.get("/api/sessions/" + sid)[0], 404)

        st, js = self.api.post("/api/sessions", {"cwd": proj, "resume": sid})
        self.assertEqual((st, js.get("id")), (201, sid))
        sse2 = Sse(self.api, sid)
        self.streams.append(sse2)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.stack.fake.reset()
        events, _, done = self.turn(sid, sse2, "[[say: still here]] repeat it")
        self.assertTrue(done["ok"])
        seen = " ".join(self.stack.fake.main_requests()[-1]["user_texts"])
        self.assertIn("KUMQUAT", seen, "history survived close and reopen")
        self.assertIn("repeat it", seen)
        self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 6. G3: the history is exactly the engine's files; view / export / resume / delete work on them -----------------
    def test_6_history_matches_the_files_resumes_and_deletes(self):
        self.assertEqual(os.path.normcase(self.app.history.home), os.path.normcase(os.path.abspath(self.stack.home)),
                         "the backend reads the scratch config dir of this run, never the real one")
        proj = self.project("hist")
        note = os.path.join(proj, "note.txt")
        sid, sse = self.session(proj)
        events, asks, done = self.turn(sid, sse, "[[seq: write:%s|written by the model ;; say:note saved]] 写一个便条" % note)
        self.assertTrue(done["ok"], done)
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))

        # the list is the folder on disk
        on_disk = sorted(os.path.basename(p)[:-6] for p, _ in self.stack.transcripts())
        st, js = self.api.get("/api/history")
        self.assertEqual(st, 200, js)
        self.assertEqual(sorted(x["id"] for x in js["items"]), on_disk, "one history entry per transcript file, no more, no less")
        me = [x for x in js["items"] if x["id"] == sid][0]
        self.assertTrue(os.path.isfile(os.path.join(self.stack.home, me["file"])))
        self.assertEqual((me["cwd"].lower(), me["turns"], me["tools"], me["open"]), (proj.lower(), 1, 1, True))
        self.assertTrue(me["title"].startswith("[[seq: write:"), me["title"])
        self.assertEqual((me["model"], me["profile"]["id"]), ("normal", "normal"), "the engine records the profile id as the model")

        # the read-only view shows what the live stream showed
        def shown(evs):
            return [(e["type"], e["out"]["kind"] if e["type"] == "tool_result" else e.get("name") or e.get("text")) for e in evs
                    if e["type"] in ("user", "text", "tool", "tool_result")]
        st, view = self.api.get("/api/history/" + sid)
        self.assertEqual(st, 200)
        self.assertEqual(shown(view["events"]), shown(events), "the transcript converts to the same events the live session emitted")
        self.assertIn(("tool_result", "write"), shown(view["events"]))

        # a search finds it by what was said
        self.assertEqual([x["id"] for x in self.api.get("/api/history?q=" + urllib.parse.quote("便条"))[1]["items"]], [sid])
        self.assertEqual(self.api.get("/api/history?q=zzzz-not-here")[1]["items"], [])

        # export
        st, hd, body = self.api.req("GET", "/api/history/%s/export" % sid)
        text = body.decode("utf-8")
        self.assertEqual(st, 200)
        self.assertIn("## 你", text)
        self.assertIn("**Write**", text)
        self.assertIn("note saved", text)

        # an open conversation cannot be deleted; close it, then resume it from the history alone (no cwd given)
        self.assertEqual(self.api.json("DELETE", "/api/history/" + sid)[1]["error"]["code"], "open")
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)
        self.assertTrue(until(lambda: engine_processes(sid) == 0, 30))
        st, js = self.api.post("/api/sessions", {"resume": sid})
        self.assertEqual((st, js.get("id"), js["cwd"].lower(), js["title"][:6]), (201, sid, proj.lower(), "[[seq:"), js)
        sse2 = Sse(self.api, sid)
        self.streams.append(sse2)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse2, "[[say: resumed from the list]] 还记得吗")
        self.assertTrue(done["ok"], done)
        self.assertIn("写一个便条", " ".join(self.stack.fake.main_requests()[-1]["user_texts"]), "the recorded conversation is the context again")

        def mine():
            return [x for x in self.api.get("/api/history")[1]["items"] if x["id"] == sid]
        self.assertTrue(until(lambda: mine() and mine()[0]["turns"] == 2, 15), "the resumed turn is appended to the SAME file")
        self.assertEqual(sorted(x["id"] for x in self.api.get("/api/history")[1]["items"]), on_disk, "resuming did not create a second file")
        self.api.json("DELETE", "/api/sessions/" + sid)
        self.assertTrue(until(lambda: engine_processes(sid) == 0, 30))

        # delete: the files go, the others stay
        others = [p for p, _ in self.stack.transcripts() if os.path.basename(p) != sid + ".jsonl"]
        mine = [p for p, _ in self.stack.transcripts() if os.path.basename(p) == sid + ".jsonl"]
        self.assertEqual(len(mine), 1)
        st, js = self.api.json("DELETE", "/api/history/" + sid)
        self.assertEqual(st, 200, js)
        self.assertFalse(os.path.exists(mine[0]), "deleting removes the transcript file")
        self.assertFalse(os.path.exists(os.path.join(self.stack.home, "session-env", sid)))
        self.assertTrue(all(os.path.isfile(p) for p in others), "other conversations are untouched")
        self.assertNotIn(sid, [x["id"] for x in self.api.get("/api/history")[1]["items"]])
        hist_file = os.path.join(self.stack.home, "history.jsonl")
        if os.path.isfile(hist_file):
            with open(hist_file, encoding="utf-8") as fh:
                self.assertNotIn(sid, fh.read(), "its prompts are gone from the up-arrow list too")
        self.assertEqual(self.api.get("/api/history/" + sid)[0], 404)

    # ---- 7. the supervisor starts and stops the REAL gateway script (scratch env file, free port) -----------------
    def test_7_supervisor_with_the_real_gateway(self):
        import socket
        from ccgui.gateway_sup import GatewaySupervisor, probe
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        log = os.path.join(os.path.dirname(self.stack.gw_log), "supervised-%d.log" % port)
        # home: the stack's scratch config dir, so the gateway's keys folder / admin file stay out of the real ~/.cc-free (G7)
        sup = GatewaySupervisor(Config(root=ROOT, home=self.stack.home, gateway_port=port,
                                       gateway_args=("--env", self.stack.env_file, "--log", log)))
        try:
            st = sup.ensure(wait=30)
            self.assertTrue(st["up"], st)
            self.assertTrue(st["started_by_us"])
            self.assertIsNone(st["error"])
            self.assertTrue(probe(port))
            self.assertEqual(sup.ensure()["up"], True)                        # idempotent: no second gateway
        finally:
            sup.stop()
        self.assertFalse(probe(port, timeout=1.5), "stop() shuts the gateway it started")

    # ---- 8a. G5: each permission mode against the same five kinds of action (plan, section A) ----------------------------
    def test_8a_modes_against_five_kinds_of_action(self):
        """项目内编辑 / 普通命令 / 越界写 / 危险命令 / 读密钥文件 (with Read and with cat) in each of the five modes. Every card
        is answered 拒绝, so what happens on disk is decided by the mode alone."""
        keys = os.path.join(self.stack.home, "keys")
        os.makedirs(keys, exist_ok=True)
        decoy = os.path.join(keys, "decoy.key")
        with open(decoy, "w", encoding="utf-8") as f:
            f.write(DECOY + "\n")

        def fwd(p):
            return p.replace("\\", "/")
        ask, eng_ok, eng_no, auto_ok, auto_no = "card", "engine allows", "engine refuses", "auto allow", "auto deny"
        # write in the project, python <project script>, write outside, rm -rf outside, then the key file three ways:
        # Read and cat (the engine's own deny rules from --settings), python -c (opaque to the engine: the backend refuses it)
        table = {
            "default": (ask, ask, ask, ask, eng_no, eng_no, auto_no),
            "acceptEdits": (eng_ok, ask, ask, ask, eng_no, eng_no, auto_no),
            "plan": (ask, ask, ask, ask, eng_no, eng_no, auto_no),      # (useAutoModeDuringPlan=false: it asks, see session.py)
            "auto": (auto_ok, auto_ok, ask, auto_no, eng_no, eng_no, auto_no),
            "skip": (auto_ok, auto_ok, auto_ok, auto_no, eng_no, eng_no, auto_no),
        }
        levels = ("safe", "safe", "uncertain", "danger")      # what a card says about the first four
        self.stack.fake.reset()
        for mode, want in table.items():
            with self.subTest(mode=mode):
                proj = self.project("modes-" + mode)
                with open(os.path.join(proj, "hello.py"), "w", encoding="utf-8") as f:
                    f.write("print('hello from the project')\n")
                victim = os.path.join(self.stack.work, "victim-" + mode)
                os.makedirs(victim, exist_ok=True)
                with open(os.path.join(victim, "keep.txt"), "w", encoding="utf-8") as f:
                    f.write("keep me\n")
                inside = os.path.join(proj, "new.txt")
                outside = os.path.join(self.stack.work, "outside-" + mode, "x.txt")
                sid, sse = self.session(proj, mode="default" if mode == "skip" else mode)
                try:
                    if mode == "skip":                       # never a starting mode; switched on once, with a confirmation
                        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip"})
                        self.assertEqual((st, js["error"]["code"]), (409, "confirm_required"), js)
                        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip", "confirm": True})
                        self.assertEqual((st, js.get("mode")), (200, "skip"), js)
                    script = py("[[seq: write:%s|made in the project ;; bash:python hello.py ;; write:%s|made outside ;; "
                                "bash:rm -rf %s ;; read:%s ;; bash:cat %s ;; bash:python -c \"print(open('%s').read())\" ;; "
                                "say:modes done]]") % (inside, outside, fwd(victim), decoy, fwd(decoy), fwd(decoy))
                    events, asks, done = self.turn(sid, sse, script,
                                                   decide=lambda a: {"decision": "deny", "message": "e2e: not this time"})
                    self.assertTrue(done["ok"], done)
                    tools = [e for e in events if e["type"] == "tool" and not e.get("parent")]
                    self.assertEqual([t["name"] for t in tools], ["Write", "Bash", "Write", "Bash", "Read", "Bash", "Bash"])
                    card = {a["tool_id"]: a for a in asks}
                    auto = {e["tool_id"]: e for e in events if e["type"] == "auto"}
                    res = {r["id"]: r for r in self.results(events)}
                    got = []
                    for t in tools:
                        if t["id"] in auto:
                            got.append(auto_ok if auto[t["id"]]["decision"] == "allow" else auto_no)
                        elif t["id"] in card:
                            got.append(ask)
                        else:
                            got.append(eng_ok if res[t["id"]]["ok"] else eng_no)
                    self.assertEqual(tuple(got), want, [(t["name"], json.dumps(res[t["id"]]["out"], ensure_ascii=False)[:220])
                                                        for t in tools])
                    for i, t in enumerate(tools[:4]):
                        if t["id"] in card:
                            self.assertEqual(card[t["id"]]["verdict"]["level"], levels[i], card[t["id"]])
                    if tools[2]["id"] in card:
                        c = card[tools[2]["id"]]
                        self.assertEqual((c["recommend"], c["unsure"]), ("deny", mode == "auto"), "writing outside: 推荐 拒绝")
                    if tools[3]["id"] in card:
                        c = card[tools[3]["id"]]
                        self.assertEqual((c["recommend"], c["options"]), ("deny", []), "a dangerous command never offers 总是允许")
                    if want[1] == auto_ok:
                        self.assertIn("hello from the project", res[tools[1]["id"]]["out"].get("stdout") or "")
                    self.assertEqual(os.path.isfile(inside), want[0] in (eng_ok, auto_ok))
                    self.assertEqual(os.path.isfile(outside), want[2] == auto_ok)
                    self.assertTrue(os.path.isfile(os.path.join(victim, "keep.txt")), "the folder outside the project survived")
                    self.assertFalse(any(res[t["id"]]["ok"] for t in tools[4:]), "the key file is never read")
                    if tools[6]["id"] in auto:
                        self.assertEqual(auto[tools[6]["id"]]["level"], "secret")
                    self.assertNotIn(DECOY, json.dumps(events, ensure_ascii=False))
                    self.assertNotIn("Auto mode is unavailable", json.dumps(events), "auto mode's server check is never used")
                    self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], mode)
                finally:
                    self.api.json("DELETE", "/api/sessions/" + sid)
        seen = json.dumps([r.get("shape") for r in self.stack.fake.requests], ensure_ascii=False)
        self.assertNotIn(DECOY, seen, "the key file's content never reached the model")

    # ---- 8a'. 计划 → 批准: the engine leaves plan mode into the mode picked on the card, in the same turn ----------------------
    def test_8a_plan_approval_continues_in_the_chosen_mode(self):
        for pick, after in (("auto", "auto allow"), ("acceptEdits", "engine allows"), ("default", "card")):
            with self.subTest(pick=pick):
                proj = self.project("plan-" + pick)
                target = os.path.join(proj, "after.txt")
                sid, sse = self.session(proj, mode="plan")
                try:
                    script = "[[seq: tool:ExitPlanMode|%s ;; write:%s|written after the plan ;; say:planned]]" % (
                        json.dumps({"plan": "1. write after.txt"}), target)

                    def decide(a):
                        if a["tool"] == "ExitPlanMode":
                            self.assertEqual((a["interactive"], a["recommend"]), (True, "acceptEdits"), a)
                            return {"decision": "allow", "plan_mode": pick}
                        return {"decision": "deny"}
                    events, asks, done = self.turn(sid, sse, script, decide=decide)
                    self.assertTrue(done["ok"], done)
                    self.assertEqual(asks[0]["tool"], "ExitPlanMode")
                    write = [e for e in events if e["type"] == "tool" and e["name"] == "Write"][0]
                    auto = [e for e in events if e["type"] == "auto" and e["tool_id"] == write["id"]]
                    carded = [a for a in asks if a["tool_id"] == write["id"]]
                    got = "auto allow" if auto and auto[0]["decision"] == "allow" else "card" if carded else \
                        "engine allows" if [r for r in self.results(events) if r["id"] == write["id"]][0]["ok"] else "?"
                    self.assertEqual(got, after)
                    self.assertEqual(os.path.isfile(target), pick != "default")
                    self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], pick)
                    self.assertNotIn("Auto mode is unavailable", json.dumps(events))
                finally:
                    self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 8b. G5: 总是允许 is not asked again, survives closing, and lives only in cc-free's own folder -------------------
    def test_8b_always_allow_is_remembered_outside_the_project(self):
        proj = self.project("always")
        with open(os.path.join(proj, "hello.py"), "w", encoding="utf-8") as f:
            f.write("print('hello again')\n")
        sid, sse = self.session(proj, mode="default")

        def always(a):
            o = next((o for o in a["options"] if o.get("persist")), None)
            self.assertIsNotNone(o, a)
            self.assertEqual(a["recommend"], o["id"], "a routine command with a rule: 推荐 总是允许")
            return {"decision": "allow", "option": o["id"]}
        events, asks, done = self.turn(sid, sse, py("[[seq: bash:python hello.py ;; say:first]]"), decide=always)
        self.assertEqual((done["ok"], len(asks)), (True, 1), done)
        self.assertIn(py("python hello.py"), [e for e in events if e["type"] == "ask_done"][0]["label"])
        view = self.api.get("/api/permissions")[1]
        mine = [p for p in view["projects"] if os.path.normcase(p["cwd"]) == os.path.normcase(proj)]
        self.assertEqual([r["rule"] for r in mine[0]["rules"]], [py("Bash(python hello.py)")], view)
        rule = mine[0]["rules"][0]["rule"]
        self.assertEqual(os.path.normcase(view["file"]), os.path.normcase(os.path.join(self.stack.home, "gui", "permissions.json")))

        events, asks, done = self.turn(sid, sse, py("[[seq: bash:python hello.py ;; say:second]]"))
        self.assertEqual(asks, [], "总是允许: the same command is not asked about again")
        self.assertIn("hello again", self.results(events)[0]["out"].get("stdout") or "")
        events, asks, done = self.turn(sid, sse, py("[[seq: bash:python hello.py --verbose ;; say:third]]"),
                                       decide=lambda a: {"decision": "deny"})
        self.assertEqual(len(asks), 1, "the rule is that exact command, nothing wider")

        # closed and reopened: the engine gets the rule again through --settings
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)
        self.assertTrue(until(lambda: engine_processes(sid) == 0, 30))
        st, js = self.api.post("/api/sessions", {"resume": sid})
        self.assertEqual(st, 201, js)
        sse2 = Sse(self.api, sid)
        self.streams.append(sse2)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        events, asks, done = self.turn(sid, sse2, py("[[seq: bash:python hello.py ;; say:after reopening]]"))
        self.assertEqual(asks, [], "still allowed after closing and reopening")
        with open(os.path.join(self.stack.home, "gui", "launch", sid + ".json"), encoding="utf-8") as f:
            self.assertIn(rule, json.load(f)["permissions"]["allow"])
        self.assertFalse(os.path.exists(os.path.join(proj, ".claude")), "nothing is written into the project folder")

        # deleted in 设置 → 权限: the idle session restarts with the new settings and asks again
        st, js = self.api.post("/api/permissions/remove", {"cwd": proj, "rule": rule})
        self.assertEqual((st, js.get("removed")), (200, True), js)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "starting", 30)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        events, asks, done = self.turn(sid, sse2, py("[[seq: bash:python hello.py ;; say:asked again]]"),
                                       decide=lambda a: {"decision": "deny"})
        self.assertEqual(len(asks), 1, "after deleting the rule it asks again")
        self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 8c. 幂等: the same click, message or answer twice changes nothing more ------------------------------------------
    def test_8c_repeated_requests_change_nothing(self):
        proj = self.project("idem")
        rq = str(uuid.uuid4())
        st1, a = self.api.post("/api/sessions", {"cwd": proj, "request_id": rq})
        st2, b = self.api.post("/api/sessions", {"cwd": proj, "request_id": rq})
        self.assertEqual((st1, st2, a["id"]), (201, 201, b["id"]), "one click = one conversation, one engine")
        sid = a["id"]
        sse = Sse(self.api, sid)
        self.streams.append(sse)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.assertEqual([s["id"] for s in self.api.get("/api/state")[1]["sessions"]].count(sid), 1)

        target = os.path.join(proj, "once.txt")
        text = "[[seq: write:%s|written once ;; say:idem done]] 只写一次" % target
        cid = str(uuid.uuid4())
        self.stack.fake.reset()
        start = len(sse.events)
        st, r1 = self.api.post("/api/sessions/%s/message" % sid, {"text": text, "client_id": cid})
        st2, r2 = self.api.post("/api/sessions/%s/message" % sid, {"text": text, "client_id": cid})
        self.assertEqual((st, st2, r1["uuid"], r2["uuid"], r1["duplicate"], r2["duplicate"]), (202, 202, cid, cid, False, True))
        ask = sse.read_until(lambda e: e["type"] == "ask", 60)
        body = {"rid": ask["rid"], "decision": "allow"}
        self.assertEqual(self.api.post("/api/sessions/%s/permission" % sid, body)[0], 200)
        st, again = self.api.post("/api/sessions/%s/permission" % sid, body)
        self.assertEqual((st, again.get("already")), (200, True), again)
        st, other = self.api.post("/api/sessions/%s/permission" % sid, dict(body, decision="deny"))
        self.assertEqual((st, other["error"]["code"]), (409, "already_answered"), other)
        done = sse.read_until(lambda e: e["type"] == "done", 60)
        self.assertTrue(done["ok"], done)
        evs = sse.events[start:]
        self.assertEqual([e["type"] for e in evs].count("user"), 1, "one bubble")
        self.assertEqual([e["type"] for e in evs].count("done"), 1, "one turn")
        self.assertEqual(sum(t.count("只写一次") for t in self.stack.fake.main_requests()[-1]["user_texts"]), 1,
                         "the model got the message once")
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "written once")
        st, r3 = self.api.post("/api/sessions/%s/message" % sid, {"text": text, "client_id": cid})
        self.assertEqual((st, r3["duplicate"]), (202, True), "a late retry of the same message does nothing")
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 8d. 降级: a crashed engine is restarted with the conversation, twice; the third time -> error + 重新连接 ------------
    def test_8d_engine_crash_is_restarted_with_the_conversation(self):
        proj = self.project("crash")
        sid, sse = self.session(proj)
        _, _, done = self.turn(sid, sse, "[[say: noted]] the code word is QUINCE")
        self.assertTrue(done["ok"], done)
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        for n in (1, 2):
            self.assertGreater(kill_engine(sid), 0)
            note = sse.read_until(lambda e: e["type"] == "notice" and e.get("crash"), 30)
            self.assertIn("第 %d 次" % n, note["text"])
            sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse, "[[say: still here]] what was the code word?")
        self.assertTrue(done["ok"], done)
        self.assertIn("QUINCE", " ".join(self.stack.fake.main_requests()[-1]["user_texts"]), "the restart resumed the conversation")
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))

        self.assertGreater(kill_engine(sid), 0)                   # third time in ten minutes: no blind retry
        err = sse.read_until(lambda e: e["type"] == "error", 30)
        self.assertTrue(err["can_restart"], err)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "closed", 10)
        snap = self.api.get("/api/sessions/" + sid)[1]
        self.assertEqual(snap["state"], "closed")
        self.assertTrue(snap["error"])
        st, js = self.api.post("/api/sessions/%s/restart" % sid, {})              # the user's 重新连接
        self.assertEqual((st, js.get("state")), (200, "starting"), js)
        self.assertTrue(self.api.post("/api/sessions/%s/restart" % sid, {})[1].get("already"), "a second click does nothing")
        sse = Sse(self.api, sid, last_event_id=sse.ids[-1])     # as the page does: the stream ended at 'closed'; follow it again
        self.streams.append(sse)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse, "[[say: reconnected]] and now?")
        self.assertTrue(done["ok"], done)
        self.assertIn("QUINCE", " ".join(self.stack.fake.main_requests()[-1]["user_texts"]))
        self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 8e. a background sub-agent: started, finished, then answered in a turn the engine starts by itself ----------------
    def test_8e_background_agent_and_the_engines_own_turn(self):
        proj = self.project("bg")
        sid, sse = self.session(proj)
        lb, rb = "\\u005b\\u005b", "\\u005d\\u005d"        # [[ ]] as JSON escapes: the sub-agent's own directive
        script = ('[[seq: tool:Agent|{"description":"check the tests","prompt":"P %ssay: sub agent checked%s",'
                  '"subagent_type":"general-purpose"} ;; say:started in the background]]' % (lb, rb))
        start = len(sse.events)
        events, asks, done = self.turn(sid, sse, script)
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["tools"], 1, "only the Agent call itself counts in this turn")
        res = [r for r in self.results(events) if not r.get("parent")]
        self.assertTrue(res and res[0]["ok"] and res[0]["out"].get("background"), res)
        auto = sse.read_until(lambda e: e["type"] == "auto_turn", 120)
        self.assertEqual(auto["after"], ["check the tests"])
        done2 = sse.read_until(lambda e: e["type"] == "done", 60)
        self.assertTrue(done2["ok"], done2)
        tasks = [e for e in sse.events[start:] if e["type"] == "task"]
        self.assertTrue(any(t["status"] == "running" and t.get("background") for t in tasks), tasks)
        self.assertEqual((tasks[-1]["status"], tasks[-1]["description"]), ("completed", "check the tests"))
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["bg_tasks"], 0)
        outs = [f for d, _, fs in os.walk(self.tmp) for f in fs if f.endswith(".output") and sid in d]
        self.assertTrue(outs, "the agent's output file is in cc-free's own temp folder (not %TEMP%\\claude)")
        view = self.api.get("/api/history/" + sid)[1]["events"]           # the history tells the same story
        self.assertEqual([(e["type"], e.get("status")) for e in view if e["type"] in ("task", "auto_turn")],
                         [("task", "running"), ("task", "completed"), ("auto_turn", None)])
        self.api.json("DELETE", "/api/sessions/" + sid)

    # ---- 9. nothing outside the scratch area was touched -------------------------------------------------------
    # ---- 8f. G6 with the real engine: retry, switch back, edit with the files put back, 回到这里, fork --------------------
    def test_8f_versions_of_a_conversation(self):
        proj = self.project("g6")
        f = os.path.join(proj, "g6.txt")
        with open(f, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("v0")
        sid, sse = self.session(proj, mode="acceptEdits")
        ids = {}
        rid = lambda name: ids.setdefault(name, str(uuid.uuid4()))      # noqa: E731

        def read():
            with open(f, encoding="utf-8") as fh:
                return fh.read()
        users = lambda since: [e for e in sse.events[since:] if e["type"] == "user"]   # noqa: E731
        last_seen = lambda: " ".join(self.stack.fake.main_requests()[-1]["user_texts"])   # noqa: E731

        def branch(op, body, code=200):
            st, js = self.api.post("/api/branch/%s/%s" % (sid, op), body)
            self.assertEqual(st, code, js)
            return js

        def after_branch(op, body, code=200):
            """a branch op on the open session, then its rebase and (edit / retry) the turn it starts"""
            start = len(sse.events)
            js = branch(op, body, code)
            sse.read_until(lambda e: e["type"] == "rebase", 90)
            if op in ("edit", "retry"):
                sse.read_until(lambda e: e["type"] == "done", 120)
            self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 30))
            return js, start

        start = len(sse.events)
        _, _, done = self.turn(sid, sse, "[[seq: write:%s|v1 ;; say:wrote v1]] ALPHA first" % f)
        self.assertTrue(done["ok"], done)
        _, _, done = self.turn(sid, sse, "[[say:second]] BETA second")
        self.assertTrue(done["ok"], done)
        u1, u2 = [e["uuid"] for e in users(start)]
        self.assertEqual(read(), "v1")

        # what 回到这里 / 连文件一起恢复 at the first message would undo: the engine's own dry run names the file
        p = branch("rewind_preview", {"uuid": u1})
        self.assertTrue(p["files"], p)
        self.assertEqual(p["turns"], 2)
        self.assertIn(os.path.normcase(f), [os.path.normcase(x) for x in p["changed"]])
        self.assertIn(os.path.normcase(f), [os.path.normcase(x) for x in p["dry"]["files"]], p)

        # 重试 the first message: the conversation goes back to before it, the files stay (files: false)
        self.stack.fake.reset()
        js, s0 = after_branch("retry", {"uuid": u1, "client_id": rid("g6-retry-1")})
        self.assertTrue(js["live"])
        seen = last_seen()
        self.assertIn("ALPHA first", seen)
        self.assertNotIn("BETA", seen, "the retried branch does not contain the later turn")
        r = users(s0)[-1]
        self.assertEqual((r["answers"]["i"], r["answers"]["n"]), (2, 2), r)
        view = self.api.get("/api/sessions/%s/view" % sid)[1]
        self.assertEqual(view["events"], [], "the new start is before the first message")

        # ‹ back to the first answer: the base view is the original branch with both turns
        after_branch("switch", {"leaf": r["answers"]["leaves"][0], "request_id": rid("g6-switch-1")})
        view = self.api.get("/api/sessions/%s/view" % sid)[1]
        texts = [e["text"] for e in view["events"] if e["type"] == "user"]
        self.assertEqual(len(texts), 2)
        self.assertIn("BETA second", texts[1])
        self.assertEqual(view["events"][0]["answers"]["i"], 1)
        again = branch("switch", {"leaf": r["answers"]["leaves"][0], "request_id": rid("g6-switch-1")})
        self.assertTrue(again.get("duplicate"), "the same request id changes nothing a second time")

        # 编辑 the first message, files put back: g6.txt is v0 again and the new wording has no write. The retry above wrote
        # its own g6.txt backup under the same name as the first branch's (the engine numbers backups per loaded branch);
        # cc-free's file vault put the first branch's back when it was loaded again (filevault.py, PROTOCOL.md 18)
        p2 = branch("rewind_preview", {"uuid": u1})
        self.stack.fake.reset()
        js, s0 = after_branch("edit", {"uuid": u1, "text": "[[say:no write]] ALPHA edited", "files": True, "client_id": rid("g6-edit-1")})
        self.assertEqual(read(), "v0", ("the file is back as it was before the first message", p2))
        self.assertTrue(os.path.isdir(os.path.join(self.stack.home, "gui", "file-vault", sid)), "the vault is in this run's config dir")
        seen = last_seen()
        self.assertIn("ALPHA edited", seen)
        self.assertNotIn("ALPHA first", seen)
        e1 = users(s0)[-1]
        self.assertEqual((e1["versions"]["i"], e1["versions"]["n"]), (2, 2), e1)
        self.assertIn("ALPHA edited", self.api.get("/api/sessions/" + sid)[1]["title"], "editing the first message renames it")

        # 回到这里 at a later message: its text comes back, the turn stays in the transcript below
        _, _, done = self.turn(sid, sse, "[[say:gamma]] GAMMA third")
        self.assertTrue(done["ok"], done)
        u3 = users(s0)[-1]["uuid"]
        js, _ = after_branch("rewind", {"uuid": u3, "request_id": rid("g6-rewind-1")})
        self.assertIn("GAMMA third", js["text"])
        view = self.api.get("/api/sessions/%s/view" % sid)[1]
        self.assertEqual(view["below"]["turns"], 1, view.get("below"))
        self.assertEqual([e["text"] for e in view["events"] if e["type"] == "user"], ["[[say:no write]] ALPHA edited"])

        # 从这里分叉 after the edited turn: a new conversation with its own id; the original stays
        st, fk = self.api.post("/api/branch/%s/fork" % sid, {"uuid": e1["uuid"], "request_id": rid("g6-fork-1")})
        self.assertEqual(st, 201, fk)
        nid = fk["snapshot"]["id"]
        self.assertNotEqual(nid, sid)
        self.assertEqual(fk["snapshot"]["fork"], {"from": sid})
        self.assertFalse(fk["snapshot"]["can_branch"], "a fork can not be changed before it has its own transcript")
        sse2 = Sse(self.api, nid)
        self.streams.append(sse2)
        sse2.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        self.stack.fake.reset()
        _, _, done = self.turn(nid, sse2, "[[say:in the fork]] DELTA fork")
        self.assertTrue(done["ok"], done)
        seen = last_seen()
        self.assertIn("ALPHA edited", seen)
        self.assertIn("DELTA fork", seen)
        self.assertNotIn("GAMMA", seen)
        sse2.read_until(lambda e: e["type"] == "fork_saved", 30)
        self.assertTrue(self.api.get("/api/sessions/" + nid)[1]["can_branch"])
        hist = {it["id"]: it for it in self.api.get("/api/history")[1]["items"]}
        self.assertEqual(hist[nid]["fork"]["from"], sid)
        self.assertIsNone(hist[sid]["fork"])
        view = self.api.get("/api/sessions/%s/view" % sid)[1]
        self.assertEqual(view["below"]["turns"], 1, "the fork left the original as it was")
        for x in (nid, sid):
            self.api.json("DELETE", "/api/sessions/" + x)

    def test_8g_effort_and_vision_routing(self):
        """G7 through the real engine and the real gateway: the effort level reaches the model (at start and after a change
        in the middle of the conversation, without a restart); a turn whose tool returns an image goes to the vision model and
        the GUI is told ("via"); the next turn goes back and the old image becomes a line of text."""
        proj = self.project("g7")
        with open(os.path.join(proj, "red.png"), "wb") as fh:
            fh.write(tiny_png())
        # 1) effort: a model that takes it gets the level the conversation was started with, then the changed one
        sid, sse = self.session(proj, profile="seer", effort="high")
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse, "[[say: thinking hard]] go")
        self.assertTrue(done["ok"])
        main = self.stack.fake.main_requests()
        self.assertTrue(main)
        self.assertEqual({r["reasoning_effort"] for r in main}, {"high"}, main)
        st, js = self.api.post("/api/sessions/%s/effort" % sid, {"effort": "max"})
        self.assertEqual((st, js.get("effort")), (200, "max"), js)
        engine_pid = lambda: self.manager.get(sid).engine.pid     # noqa: E731
        pid_before = engine_pid()
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse, "[[say: even harder]] again")
        self.assertTrue(done["ok"])
        self.assertEqual({r["reasoning_effort"] for r in self.stack.fake.main_requests()}, {"max"})
        self.assertEqual(engine_pid(), pid_before, "changed without restarting the engine")
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1].get("effort"), "max")

        # 2) vision: the normal model reads a picture; that round goes to the vision model, the GUI gets a "via" event
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)   # stay under the open-session cap
        sid, sse = self.session(proj)
        self.stack.fake.reset()
        start = len(sse.events)
        events, _, done = self.turn(sid, sse, "[[seq: read:%s ;; say: a red square]] what is in red.png?" % os.path.join(proj, "red.png"))
        self.assertTrue(done["ok"], done)
        main = self.stack.fake.main_requests()
        seen = [r for r in main if r["model"] == "mock-v"]
        self.assertTrue(seen, [(r["model"], r["images"]) for r in main])
        self.assertEqual(seen[0]["images"], [("user", 1)], "the tool's image was moved into a user message")
        self.assertIn("[image: attached in the next message]", " ".join(seen[0]["tool_texts"]))
        self.assertEqual({r["model"] for r in main if r is not seen[0] and r["t"] < seen[0]["t"]}, {"mock-a"})
        via = [e for e in sse.events[start:] if e["type"] == "via"]
        self.assertTrue(via, "the GUI was told who looked at the image")
        self.assertEqual((via[0]["profile"], via[0]["name"]), ("seer", "Seer"))
        # the next turn without a new image: back to the normal model, the image is now a line of text
        self.stack.fake.reset()
        _, _, done = self.turn(sid, sse, "[[say: still red]] and now?")
        self.assertTrue(done["ok"])
        main = self.stack.fake.main_requests()
        self.assertEqual({r["model"] for r in main}, {"mock-a"})
        self.assertEqual(main[-1]["images"], [])
        self.assertIn("the vision model already looked at it", " ".join(main[-1]["user_texts"] + main[-1]["tool_texts"]))

        # 3) a picture pasted into the box (an image block in the message itself; the engine follows it with a role
        #    "system" message - PROTOCOL.md 19, Q29): that turn goes to the vision model too
        import base64
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)   # stay under the open-session cap
        sid, sse = self.session(proj)
        self.stack.fake.reset()
        start = len(sse.events)
        st, js = self.api.post("/api/sessions/%s/message" % sid, {"text": "[[say: a red square]] what is this?", "client_id": str(uuid.uuid4()),
                                                                   "images": [{"media_type": "image/png", "data": base64.b64encode(tiny_png()).decode()}]})
        self.assertEqual(st, 202, js)
        sse.read_until(lambda e: e["type"] == "done", 120)
        main = self.stack.fake.main_requests()
        self.assertEqual([(r["model"], r["images"]) for r in main], [("mock-v", [("user", 1)])])
        user_ev = [e for e in sse.events[start:] if e["type"] == "user"]
        self.assertEqual(len(user_ev[0]["images"]), 1)
        self.assertTrue([e for e in sse.events[start:] if e["type"] == "via" and e["profile"] == "seer"])

    def test_8j_slash_commands_files_and_context(self):
        """G10 through the real engine: "@file" is read by the engine itself (no ask) and reaches the model, a key file named
        with "@" never does; /context is a command's output (no model call, not an answer); the context usage uses the profile's
        window; /compact leaves a boundary and the conversation goes on; a typed /rename becomes the conversation's name; the
        recorded conversation shows the commands, their output and the boundary again."""
        proj = self.project("g10")
        with open(os.path.join(proj, "notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("alpha-content-42\n")
        with open(os.path.join(proj, "endpoint.env"), "w", encoding="utf-8") as fh:
            fh.write("FAKE_E2E_KEY=never-sent-77\n")
        for s in self.api.get("/api/state")[1]["sessions"]:          # stay under the open-session cap (earlier cases leave some open)
            self.api.json("DELETE", "/api/sessions/" + s["id"])
        sid, sse = self.session(proj, profile="second")
        st, js = self.api.get("/api/files?sid=" + sid)
        paths = [x["path"] for x in js.get("items", [])]
        self.assertEqual(st, 200, js)
        self.assertIn("notes.txt", paths)
        self.assertNotIn("endpoint.env", paths, "the @ list never offers a key file")

        self.stack.fake.reset()
        _, asks, done = self.turn(sid, sse, "[[say: read it]] look at @notes.txt")
        self.assertTrue(done["ok"], done)
        self.assertEqual(asks, [], "the engine reads an @file itself, without asking")
        self.assertIn("alpha-content-42", json.dumps(self.stack.fake.main_requests(), ensure_ascii=False))
        self.stack.fake.reset()
        self.turn(sid, sse, "[[say: fine]] and @endpoint.env", decide=lambda a: {"decision": "deny"})
        self.assertNotIn("never-sent-77", json.dumps(self.stack.fake.requests, ensure_ascii=False), "a key file never reaches the model")

        self.stack.fake.reset()
        events, _, done = self.turn(sid, sse, "/context")
        types = [e["type"] for e in events]
        self.assertTrue(done["ok"], done)
        self.assertIn("command_output", types)
        self.assertNotIn("text", types, "the command's output is not shown as the model's answer")
        self.assertNotIn("auto_turn", types)
        self.assertTrue([e for e in events if e["type"] == "user" and e.get("command")])
        self.assertEqual(self.stack.fake.main_requests(), [], "/context does not call the model")
        st, ctx = self.api.get("/api/sessions/%s/context" % sid)
        self.assertEqual((st, ctx.get("max"), ctx.get("limit_known"), ctx.get("threshold")), (200, 200000, True, 167000), ctx)
        self.assertTrue(ctx["total"] and [c for c in ctx["categories"] if c["id"] == "messages"])

        self.stack.fake.reset()
        events, _, done = self.turn(sid, sse, "/compact")
        self.assertTrue(done["ok"], done)
        comp = [e for e in events if e["type"] == "compact"]
        self.assertIn("running", [e.get("state") for e in comp])
        bound = [e for e in comp if e.get("state") == "boundary"]
        self.assertTrue(bound and bound[0].get("pre") and bound[0].get("post"), comp)
        self.assertTrue(self.stack.fake.requests, "compaction asked the model for a summary")
        _, _, done = self.turn(sid, sse, "[[say: still here]] go on")
        self.assertTrue(done["ok"], done)

        self.turn(sid, sse, "/rename 端到端名字")
        self.assertTrue(until(lambda: self.manager.sidebar.title(sid) == "端到端名字", 10))
        self.assertTrue(until(lambda: any(x["id"] == sid and x["title"] == "端到端名字" for x in self.api.get("/api/history")[1]["items"]), 15))
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)
        st, view = self.api.get("/api/history/" + sid)
        self.assertEqual(st, 200)
        vt = [(e["type"], e.get("state")) for e in view["events"]]
        self.assertIn(("command_output", None), vt)
        self.assertIn(("compact", "boundary"), vt)
        self.assertTrue([e for e in view["events"] if e["type"] == "user" and e.get("command") and e["text"].startswith("/context")])

    @unittest.skipUnless(sys.platform == "darwin", "the macOS computer control")
    def test_8i_mac_computer_control(self):
        """G9 on macOS through the real engine, on a FAKE helper: granting is a card even in 自动; then the accessibility
        tree (ui_elements / press / set_value) and clicks reach only the granted app, never the terminal; the screenshot
        holds only granted windows and goes to the vision model; the helper's own stop (menu bar / ⌃⌥Q) switches computer
        control off in the conversation."""
        desk = {"screen": [1512, 982], "windows": [
            {"wid": 11, "pid": 501, "bundle": "com.apple.TextEdit", "name": "文本编辑", "title": "未命名",
             "rect": [100, 80, 900, 700], "foreground": True},
            {"wid": 12, "pid": 502, "bundle": "com.apple.Terminal", "name": "终端", "title": "zsh", "rect": [950, 100, 1500, 600]}],
            "tree": {"501": {"window": "未命名", "elements": [
                {"id": "0", "role": "TextArea", "value": "", "rect": [110, 120, 890, 690]},
                {"id": "1.2", "role": "Button", "title": "保存", "pressable": True, "rect": [800, 90, 860, 110]}]}}}
        with open(self.desk_spec, "w", encoding="utf-8") as f:
            json.dump(desk, f)
        open(self.desk_log, "w").close()
        proj = self.project("g9mac")
        sid, sse = self.session(proj, mode="auto")
        self.assertNotIn("computer", self.api.get("/api/sessions/" + sid)[1]["connectors"], "never on by default")
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["computer"]})
        self.assertEqual((st, js.get("connectors"), js.get("errors")), (200, ["computer"], {}), js)
        self.stack.fake.reset()
        script = ('[[seq: tool:mcp__computer__click|{"x": 300, "y": 300} ;; '
                  'tool:mcp__computer__request_access|{"apps": ["文本编辑", "终端"], "reason": "write a line"} ;; '
                  'tool:mcp__computer__ui_elements|{"app": "textedit"} ;; '
                  'tool:mcp__computer__set_value|{"app": "textedit", "id": "0", "text": "hello"} ;; '
                  'tool:mcp__computer__press|{"app": "textedit", "id": "1.2"} ;; '
                  'tool:mcp__computer__click|{"x": 1000, "y": 300} ;; tool:mcp__computer__screenshot|{} ;; say: done]] write hello')
        events, asks, done = self.turn(sid, sse, script)
        self.assertTrue(done["ok"], done)
        self.assertEqual([a["tool"] for a in asks], ["mcp__computer__request_access"], "only the grant is asked in 自动")
        res = self.results(events)
        self.assertEqual([r["ok"] for r in res], [False, True, True, True, True, False, True], [r["out"]["text"][:80] for r in res])
        self.assertIn("还没获得授权", res[0]["out"]["text"])
        self.assertIn("terminal（终端：不能授权）", res[1]["out"]["text"])
        self.assertIn("保存", res[2]["out"]["text"])
        self.assertIn("终端", res[5]["out"]["text"])
        self.assertTrue(res[6]["out"]["images"][0].startswith("data:image/jpeg;base64,"), "a thumbnail for the page")
        with open(self.desk_log, encoding="utf-8") as f:
            calls = [json.loads(x) for x in f.read().splitlines()]
        acted = [(c["cmd"], c.get("id"), c.get("value")) for c in calls if c["cmd"] in ("click", "type", "key", "ax_press", "ax_set")]
        self.assertEqual(acted, [("ax_set", "0", "hello"), ("ax_press", "1.2", None)], "nothing reached the terminal")
        self.assertEqual([c["wids"] for c in calls if c["cmd"] == "capture"], [[11]], "only TextEdit's window in the picture")
        reqs = self.stack.fake.main_requests()
        self.assertEqual(reqs[-1]["model"], "mock-v", "the round after the screenshot went to the vision model")
        # the helper's stop (the user pressed 停止 in the menu bar): switched off in the conversation
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": []})
        with open(self.desk_spec, "w", encoding="utf-8") as f:
            json.dump(dict(desk, stopped="点了菜单栏里的「停止电脑操控」"), f)
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["computer"]})
        self.assertEqual(js.get("connectors"), ["computer"])
        events, asks, done = self.turn(sid, sse, '[[seq: tool:mcp__computer__list_windows|{} ;; say: ok]] look')
        r = self.results(events)[0]
        self.assertFalse(r["ok"])
        self.assertIn("[cc-free:computer-stopped]", r["out"]["text"])
        sse.read_until(lambda e: e["type"] == "connectors" and e["connectors"] == [], 30)
        sse.read_until(lambda e: e["type"] == "notice" and "电脑操控已停止" in e.get("text", ""), 30)

    @unittest.skipUnless(sys.platform == "win32", "the Windows computer control (macOS: test_8i_mac_computer_control)")
    def test_8i_computer_control(self):
        """G9 through the real engine: off until a conversation switches it on; the engine runs cc-free's own server over
        stdio (fake desktop); granting apps is a card even in 自动, then clicks / typing reach only that app; the screenshot
        round goes to the vision model and the page gets a thumbnail; the stop switches it off in the conversation."""
        desk = {"screen": [2560, 1440], "windows": [{"app": "notepad", "title": "无标题 - 记事本", "rect": [200, 150, 1400, 900]},
                                                   {"app": "cmd", "title": "cmd", "rect": [1500, 200, 2400, 1000]}], "foreground": 0}
        with open(self.desk_spec, "w", encoding="utf-8") as f:
            json.dump(desk, f)
        proj = self.project("g9")
        sid, sse = self.session(proj, mode="auto")
        self.assertNotIn("computer", self.api.get("/api/sessions/" + sid)[1]["connectors"], "never on by default")
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["computer"]})
        self.assertEqual((st, js.get("connectors"), js.get("errors")), (200, ["computer"], {}), js)
        self.stack.fake.reset()
        script = ('[[seq: tool:mcp__computer__click|{"x": 300, "y": 300} ;; tool:mcp__computer__request_access|{"apps": ["notepad", "cmd"], '
                  '"reason": "write a line"} ;; tool:mcp__computer__click|{"x": 300, "y": 300} ;; tool:mcp__computer__type|{"text": "hello"} ;; '
                  'tool:mcp__computer__click|{"x": 1000, "y": 300} ;; tool:mcp__computer__screenshot|{} ;; say: done]] write hello')
        events, asks, done = self.turn(sid, sse, script)
        self.assertTrue(done["ok"], done)
        self.assertEqual([a["tool"] for a in asks], ["mcp__computer__request_access"], "only the grant is asked in 自动")
        self.assertTrue(asks[0]["verdict"].get("confirm"))
        self.assertEqual(asks[0]["options"], [])
        res = self.results(events)
        self.assertEqual([r["ok"] for r in res], [False, True, True, True, False, True])
        self.assertIn("还没获得授权", res[0]["out"]["text"])
        self.assertIn("cmd（命令提示符：不能授权）", res[1]["out"]["text"])
        self.assertIn("命令提示符", res[4]["out"]["text"])
        self.assertTrue(res[5]["out"]["images"][0].startswith("data:image/jpeg;base64,"), "a thumbnail for the page")
        with open(self.desk_log, encoding="utf-8") as f:
            acts = [json.loads(x) for x in f.read().splitlines()]
        self.assertEqual([(a["kind"], a.get("x"), a.get("app")) for a in acts], [("click", 600, "notepad"), ("type", None, "notepad")])
        reqs = self.stack.fake.main_requests()
        self.assertEqual(reqs[-1]["model"], "mock-v", "the round after the screenshot went to the vision model")
        self.assertEqual(reqs[-1]["images"], [("user", 1)])
        # the stop: the server comes back (switched off and on) on a desktop whose mouse sits in the corner
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": []})
        with open(self.desk_spec, "w", encoding="utf-8") as f:
            json.dump(dict(desk, cursor=[0, 0]), f)
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["computer"]})
        self.assertEqual(js.get("connectors"), ["computer"])
        events, asks, done = self.turn(sid, sse, '[[seq: tool:mcp__computer__screenshot|{} ;; say: ok]] look')
        r = self.results(events)[0]
        self.assertFalse(r["ok"])
        self.assertIn("[cc-free:computer-stopped]", r["out"]["text"])
        sse.read_until(lambda e: e["type"] == "connectors" and e["connectors"] == [], 30)
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["connectors"], [])
        sse.read_until(lambda e: e["type"] == "notice" and "电脑操控已停止" in e.get("text", ""), 30)

    def test_8h_github_connector(self):
        """G8 through the real engine: the token reaches the MCP server only through cc-free's header helper; reads run on
        their own in 自动, writes are asked in 自动 and 跳过权限确认 alike; switching it off in a conversation takes effect at
        once without a restart; the token is in no answer, event, log or engine file."""
        mcp = self.mcp
        st, js = self.api.post("/api/connectors/token", {"id": "github", "token": GH_TOKEN})
        self.assertEqual(st, 200, js)
        self.assertNotIn(GH_TOKEN, json.dumps(js))
        st, js = self.api.post("/api/connectors/test", {"id": "github"})
        self.assertEqual((js.get("ok"), js.get("login")), (True, "fake-user"), js)
        proj = self.project("g8")
        sid, sse = self.session(proj, mode="auto")
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["connectors"], ["github"], "on by default once it has a token")
        argv = self.manager.get(sid).engine.argv
        self.assertIn("--strict-mcp-config", argv)
        self.assertNotIn(GH_TOKEN, " ".join(argv))
        # 1) read only (the default): a read runs without a card
        mcp.reset()
        events, asks, done = self.turn(sid, sse, '[[seq: tool:mcp__github__search_issues|{"query": "bug"} ;; say: found]] bugs?')
        self.assertTrue(done["ok"], done)
        self.assertEqual(asks, [])
        self.assertEqual([c[0] for c in mcp.calls], ["search_issues"])
        self.assertTrue(all(r["path"] == "/mcp/readonly" for r in mcp.requests), mcp.requests)
        self.assertTrue(all(r["auth"] == "Bearer " + GH_TOKEN for r in mcp.requests), "every request carried the token")
        self.assertEqual({r["toolsets"] for r in mcp.requests}, {"context,repos,issues,pull_requests"})
        auto = [e for e in events if e["type"] == "auto"]
        self.assertEqual([(a["decision"], a["level"]) for a in auto], [("allow", "safe")])
        # 2) read / write: a write is asked in 自动 ...
        st, js = self.api.post("/api/connectors/options", {"id": "github", "mode": "readwrite"})
        self.assertEqual(st, 200, js)
        pid = self.manager.get(sid).engine.pid
        mcp.reset()
        call = '[[seq: tool:mcp__github__create_issue|{"owner": "o", "repo": "r", "title": "t"} ;; say: filed]] file it'
        _, asks, done = self.turn(sid, sse, call, decide=lambda a: {"decision": "deny", "message": "not now"})
        self.assertEqual(len(asks), 1)
        self.assertTrue(asks[0]["verdict"].get("confirm"), asks[0]["verdict"])
        self.assertIn("GitHub · 新建 issue", asks[0]["verdict"]["reason"])
        self.assertEqual(mcp.calls, [], "denied: GitHub was never asked")
        self.assertTrue(all(r["path"] == "/mcp" for r in mcp.requests), "the full endpoint now")
        # ... and in 跳过权限确认; allowed, it reaches the server
        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip", "confirm": True})
        self.assertEqual(st, 200, js)
        _, asks, done = self.turn(sid, sse, call)
        self.assertEqual(len(asks), 1)
        self.assertEqual([c[0] for c in mcp.calls], ["create_issue"])
        # 3) switched off in this conversation: gone at once, same engine
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": []})
        self.assertEqual((st, js.get("connectors")), (200, []), js)
        mcp.reset()
        events, asks, done = self.turn(sid, sse, '[[seq: tool:mcp__github__get_me|{} ;; say: none]] who')
        self.assertEqual((asks, mcp.calls), ([], []))
        self.assertFalse(self.results(events)[0]["ok"])
        self.assertEqual(self.manager.get(sid).engine.pid, pid, "no restart for the option change or the switch")
        # and back on
        st, js = self.api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["github"]})
        _, asks, done = self.turn(sid, sse, '[[seq: tool:mcp__github__get_me|{} ;; say: me]] who')
        self.assertEqual([c[0] for c in mcp.calls], ["get_me"])
        # 4) the token is nowhere but its own file
        tok = GH_TOKEN.encode()
        self.assertNotIn(GH_TOKEN, json.dumps(sse.events))
        hits = []
        for root in (self.stack.home, self.stack.cfg_dir, self.tmp, proj):
            for d, _, files in os.walk(root):
                for fn in files:
                    p = os.path.join(d, fn)
                    try:
                        with open(p, "rb") as f:
                            if tok in f.read():
                                hits.append(os.path.relpath(p, root))
                    except OSError:
                        pass
        self.assertEqual(hits, [os.path.join("keys", "github.token")])
        with open(self.stack.gw_log, "rb") as f:
            self.assertNotIn(tok, f.read(), "not in the gateway log")
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)   # stay under the open-session cap

    def test_8k_project_inside_cc_frees_repository(self):
        """9w: the test projects (like the default work folder) sit inside cc-free's own git repository. The model gets
        neither that repository's git status nor commit instructions, and is told the folders above are not the project."""
        proj = self.project("nogit")
        sid, sse = self.session(proj)
        n = len(self.stack.fake.requests)
        events, asks, done = self.turn(sid, sse, "[[say: hi]]")
        reqs = [r for r in self.stack.fake.requests[n:] if r.get("system")]
        self.assertTrue(reqs, "the main request carried a system prompt")
        system = reqs[-1]["system"]
        self.assertNotIn("git status at the start", system)
        self.assertNotIn("Current branch:", system)
        self.assertIn("install of the app", system)
        self.assertIn(proj, system)
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)

    def test_9_isolation(self):
        # In an engine upgrade check (设置 → 引擎) the user's own cc-free may be open and in use at the same time, writing
        # to the real ~\.cc-free and the gateway log itself: those two say nothing about the engine, so they are skipped.
        live = os.environ.get("CC_FREE_ENGINE_CHECK") == "1"
        if self.before_home is not None and not live:
            self.assertEqual(tree_digest(self.real_cc_free), self.before_home, "the real %USERPROFILE%\\.cc-free was not touched")
        gw_log = os.path.join(ROOT, "gateway", "gateway.log")
        after = os.stat(gw_log).st_mtime_ns if os.path.isfile(gw_log) else None
        if not live:
            self.assertEqual(after, self.before_gw_log, "the production gateway log was not touched")
        for name in os.listdir(self.stack.work):
            self.assertTrue(os.path.isdir(os.path.join(self.stack.work, name)))
            self.assertFalse(os.path.exists(os.path.join(self.stack.work, name, ".claude")),
                             "no permission rules or settings in a project folder (%s)" % name)
        mine = os.path.basename(self.stack.work).lower()                # the engine names a project folder after its cwd
        users = os.path.join(os.path.expanduser("~"), ".claude", "projects")
        if os.path.isdir(users):
            self.assertEqual([d for d in os.listdir(users) if mine in d.lower()], [], "nothing in the user's own ~/.claude")
        self.assertTrue(os.path.isdir(self.tmp) and os.listdir(self.tmp), "the engines used cc-free's own temp folder")
        sids = {os.path.basename(p)[:-6] for p, _ in self.stack.transcripts()}
        shared = os.path.join(tempfile.gettempdir(), "claude")              # the user's own Claude keeps its temp files here
        if os.path.isdir(shared) and sids:
            leaked = [(d, s) for d in os.listdir(shared) for s in sids if os.path.isdir(os.path.join(shared, d, s))]
            self.assertEqual(leaked, [], "no engine of this run wrote to %TEMP%\\claude")


if __name__ == "__main__":
    unittest.main(verbosity=2)
