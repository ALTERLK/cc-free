"""The HTTP side of G3: /api/history (list, search, view, export, delete, clear), resume through /api/sessions, /api/settings."""
import json
import os
import time
import unittest
import urllib.parse
import uuid

from support import ServerEnv, is_, until
from transcripts import Transcript, simple


class Base(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        self.home = self.env.home
        self.cwd = os.path.join(self.env.root, "work", "proj")               # inside the root: resumable
        os.makedirs(self.cwd, exist_ok=True)

    def tearDown(self):
        self.env.close()

    def make(self, text="你好 hello", answer="hi there", **kw):
        kw.setdefault("cwd", self.cwd)
        return simple(self.home, text, answer, **kw)

    def list(self, q=""):
        st, js = self.api.get("/api/history" + ("?q=" + urllib.parse.quote(q) if q else ""))
        self.assertEqual(st, 200, js)
        return js

    def ids(self, q=""):
        return [x["id"] for x in self.list(q)["items"]]

    def err(self, st_js, status, code):
        st, js = st_js
        self.assertEqual((st, js["error"]["code"]), (status, code), js)


class Access(Base):
    def test_same_gate_as_the_rest_of_the_api(self):
        t = self.make()
        for method, path in (("GET", "/api/history"), ("GET", "/api/history/" + t.sid), ("GET", "/api/history/%s/export" % t.sid),
                             ("GET", "/api/settings")):
            self.assertEqual(self.api.req(method, path, cookie=False)[0], 401, path)
            self.assertEqual(self.api.req(method, path, host="evil.example")[0], 403, path)
        for method, path, body in (("DELETE", "/api/history/" + t.sid, None), ("POST", "/api/history/clear", {"scope": "all", "confirm": True}),
                                   ("POST", "/api/settings", {"cleanup_days": 5})):
            self.assertEqual(self.api.req(method, path, body, csrf=False)[0], 403, "%s %s needs the custom header" % (method, path))
            self.assertEqual(self.api.req(method, path, body, headers={"Origin": "http://evil.example"})[0], 403, path)
        self.assertTrue(os.path.isfile(t.path), "nothing was deleted by the refused requests")

    def test_odd_paths_and_methods(self):
        self.assertEqual(self.api.get("/api/history/not-a-uuid")[0], 404)
        self.assertEqual(self.api.get("/api/history/..%2f..%2fstate")[0], 404)
        self.assertEqual(self.api.post("/api/history", {})[0], 405)
        self.assertEqual(self.api.get("/api/history/clear")[0], 405, "clear exists, but only as a POST")
        self.assertEqual(self.api.json("DELETE", "/api/settings")[0], 405)
        self.assertEqual(self.api.get("/api/history/" + str(uuid.uuid4()))[0], 404)
        self.assertEqual(self.api.get("/api/history/%s/export" % uuid.uuid4())[0], 404)


class Reading(Base):
    def test_list_matches_the_files_and_search_works(self):
        a = self.make("计算器 calculator", "好的", start="2026-11-18T09:00:00.000Z")
        b = self.make("website", "flask", start="2026-11-19T09:00:00.000Z")
        js = self.list()
        self.assertEqual([x["id"] for x in js["items"]], [b.sid, a.sid])
        self.assertEqual((js["total"], js["home"]), (2, self.home))
        files = sorted(os.path.join(self.home, x["file"]) for x in js["items"])
        self.assertEqual(files, sorted([a.path, b.path]), "the list is the files, one to one")
        self.assertTrue(all(x["open"] is False for x in js["items"]))
        self.assertEqual(self.ids("计算器"), [a.sid])
        self.assertEqual(self.ids("FLASK"), [b.sid])
        self.assertEqual(self.ids("nothing-like-this"), [])
        self.assertEqual(self.list("x" * 500)["q"], "x" * 200, "the query is cut at 200 characters")

    def test_the_profile_that_wrote_the_last_answer(self):
        a = Transcript(self.home, cwd=self.cwd, model="chat").prompt("x").say("y").save()          # the engine records the profile id...
        b = Transcript(self.home, cwd=self.cwd, model="m1").prompt("x").say("y").save()            # ...older runs the real model name
        c = Transcript(self.home, cwd=self.cwd, model="something-else").prompt("x").say("y").save()
        got = {x["id"]: x["profile"] for x in self.list()["items"]}
        self.assertEqual((got[a.sid]["id"], got[a.sid]["uncensored"]), ("chat", True))
        self.assertEqual(got[b.sid]["id"], "normal")
        self.assertIsNone(got[c.sid], "a model no profile knows is shown as its plain name")
        self.assertEqual(self.api.get("/api/history/" + a.sid)[1]["meta"]["profile"]["id"], "chat")
        self.assertNotIn("upstream", json.dumps(got), "only id / name / uncensored")

    def test_view(self):
        t = Transcript(self.home, cwd=self.cwd).prompt("run it")
        c = t.call("Bash", {"command": "echo hi"})
        t.result(c, {"stdout": "hi\n", "stderr": "", "interrupted": False}, "hi").say("ran").save()
        st, js = self.api.get("/api/history/" + t.sid)
        self.assertEqual(st, 200)
        self.assertEqual([e["type"] for e in js["events"]], ["user", "tool", "tool_result", "text", "done"])
        self.assertEqual((js["omitted"], js["meta"]["id"], js["meta"]["open"], js["meta"]["cwd"]), (0, t.sid, False, self.cwd))

    def test_export(self):
        t = Transcript(self.home, cwd=self.cwd).prompt('a: b/c\\d*e?"f"<g>|h 中文').say("fine").save()
        st, hd, body = self.api.req("GET", "/api/history/%s/export" % t.sid)
        self.assertEqual(st, 200)
        self.assertEqual(hd["content-type"], "text/markdown; charset=utf-8")
        disp = hd["content-disposition"]
        self.assertTrue(disp.startswith('attachment; filename="cc-free-%s.md"; filename*=UTF-8\'\'' % t.sid[:8]), disp)
        name = urllib.parse.unquote(disp.split("filename*=UTF-8''")[1])
        self.assertTrue(name.endswith(".md") and "中文" in name, name)
        for bad in '<>:"/\\|?*':
            self.assertNotIn(bad, name)
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("# a: b/c"))
        self.assertIn("## 你\n\n", text)
        self.assertIn("## 助手\n\nfine", text)

    def test_export_names_the_model_profile(self):
        """The engine records our profile id ("normal") as the model; the document says what it is: name and real model id."""
        t = Transcript(self.home, cwd=self.cwd, model="normal").prompt("hi").say("there").save()
        text = self.api.req("GET", "/api/history/%s/export" % t.sid)[2].decode("utf-8")
        self.assertIn("- 模型：普通模型（m1）\n", text)
        old = Transcript(self.home, cwd=self.cwd, model="m2").prompt("hi").say("there").save()      # older runs recorded the model name
        text = self.api.req("GET", "/api/history/%s/export" % old.sid)[2].decode("utf-8")
        self.assertIn("- 模型：聊天专用（m2）\n", text)
        odd = Transcript(self.home, cwd=self.cwd, model="something-else").prompt("hi").say("there").save()
        text = self.api.req("GET", "/api/history/%s/export" % odd.sid)[2].decode("utf-8")
        self.assertIn("- 模型：something-else\n", text, "an unknown model stays as recorded")

    def test_export_of_a_conversation_that_has_no_transcript_comes_from_memory(self):
        sid = self.create(incognito=True)
        sse = self.env.sse(sid)
        sse.read_until(is_("state", state="idle"))
        self.api.post("/api/sessions/%s/message" % sid, {"text": "remember me"})
        sse.read_until(is_("done"))
        self.assertEqual(self.ids(), [], "no transcript, so no history entry")
        st, hd, body = self.api.req("GET", "/api/history/%s/export" % sid)
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("## 你\n\nremember me", text)
        self.assertIn("mock: remember me", text)
        self.assertIn("- 模型：普通模型（m1）\n", text)

    def create(self, **body):
        st, js = self.api.post("/api/sessions", dict({"cwd": self.cwd}, **body))
        self.assertEqual(st, 201, js)
        return js["id"]


class Deleting(Base):
    def test_delete_one(self):
        keep, gone = self.make("keep"), self.make("remove this")
        side = gone.sidecars()
        st, js = self.api.json("DELETE", "/api/history/" + gone.sid)
        self.assertEqual(st, 200, js)
        self.assertTrue(js["ok"] and len(js["removed"]) >= 4 and js["bytes"] > 0)
        self.assertFalse(os.path.exists(gone.path))
        self.assertFalse(any(os.path.exists(p) for p in side))
        self.assertTrue(os.path.isfile(keep.path))
        self.assertEqual(self.ids(), [keep.sid])
        self.err(self.api.json("DELETE", "/api/history/" + gone.sid), 404, "no_such_history")
        self.assertEqual(self.api.get("/api/history/" + gone.sid)[0], 404)

    def test_an_open_conversation_cannot_be_deleted(self):
        t = self.make()
        st, js = self.api.post("/api/sessions", {"resume": t.sid})
        self.assertEqual(st, 201, js)
        self.err(self.api.json("DELETE", "/api/history/" + t.sid), 409, "open")
        self.assertTrue(os.path.isfile(t.path))
        self.assertTrue(self.list()["items"][0]["open"])
        self.assertTrue(self.api.get("/api/history/" + t.sid)[1]["meta"]["open"])
        self.api.json("DELETE", "/api/sessions/" + t.sid)                                 # closed: now it can go
        self.assertFalse(self.list()["items"][0]["open"])
        self.assertEqual(self.api.json("DELETE", "/api/history/" + t.sid)[0], 200)
        self.assertFalse(os.path.exists(t.path))

    def test_a_locked_file_is_a_409_not_a_crash(self):
        if os.name != "nt":
            self.skipTest("Windows locking semantics")
        t = self.make()
        with open(t.path, "rb"):
            self.err(self.api.json("DELETE", "/api/history/" + t.sid), 409, "locked")
        self.assertEqual(self.api.json("DELETE", "/api/history/" + t.sid)[0], 200)

    def test_clear_needs_a_clear_request(self):
        t = self.make()
        self.err(self.api.post("/api/history/clear", {}), 400, "bad_scope")
        self.err(self.api.post("/api/history/clear", {"scope": "everything", "confirm": True}), 400, "bad_scope")
        self.err(self.api.post("/api/history/clear", {"scope": "all"}), 400, "confirm_required")
        self.err(self.api.post("/api/history/clear", {"scope": "all", "confirm": "yes"}), 400, "confirm_required")
        self.err(self.api.post("/api/history/clear", {"scope": "older", "confirm": True}), 400, "bad_days")
        for bad in (0, -3, "7", True, 1.5):
            self.err(self.api.post("/api/history/clear", {"scope": "older", "days": bad, "confirm": True}), 400, "bad_days")
        self.assertTrue(os.path.isfile(t.path))

    def test_dry_run_counts_and_deletes_nothing(self):
        a, b = self.make("a"), self.make("b")
        old = time.time() - 40 * 86400
        os.utime(a.path, (old, old))
        st, js = self.api.post("/api/history/clear", {"scope": "older", "days": 30, "dry_run": True})
        self.assertEqual((st, js["count"], js["dry_run"], js["bytes"]), (200, 1, True, os.path.getsize(a.path)))
        st, js = self.api.post("/api/history/clear", {"scope": "all", "dry_run": True})
        self.assertEqual((js["count"], js["dry_run"]), (2, True))
        self.assertTrue(os.path.isfile(a.path) and os.path.isfile(b.path))

    def test_clear_older_and_clear_all_leave_open_conversations_alone(self):
        a, b, c = self.make("a"), self.make("b"), self.make("c")
        old = time.time() - 40 * 86400
        for t in (a, b):
            os.utime(t.path, (old, old))
        self.assertEqual(self.api.post("/api/sessions", {"resume": b.sid})[0], 201)        # b is open
        st, js = self.api.post("/api/history/clear", {"scope": "older", "days": 30, "confirm": True})
        self.assertEqual((st, js["count"], js["kept_open"], js["failed"]), (200, 1, 1, []))
        self.assertEqual(sorted(self.ids()), sorted([b.sid, c.sid]))
        st, js = self.api.post("/api/history/clear", {"scope": "all", "confirm": True})
        self.assertEqual((js["count"], js["kept_open"]), (1, 1))
        self.assertEqual(self.ids(), [b.sid])
        self.assertTrue(os.path.isfile(b.path))


class Resuming(Base):
    def test_resume_continues_the_recorded_conversation(self):
        t = self.make("原来的问题", cwd=self.cwd)
        st, js = self.api.post("/api/sessions", {"resume": t.sid, "profile": "normal"})
        self.assertEqual(st, 201, js)
        self.assertEqual((js["id"], js["title"], js["cwd"], js["incognito"]), (t.sid, "原来的问题", self.cwd, False))
        argv = self.env.manager.get(t.sid).engine.argv
        self.assertEqual(argv[argv.index("--resume") + 1], t.sid)
        self.assertNotIn("--session-id", argv)
        sse = self.env.sse(t.sid)
        sse.read_until(is_("state", state="idle"))
        self.api.post("/api/sessions/%s/message" % t.sid, {"text": "继续"})
        sse.read_until(is_("done"))
        self.assertIn("mock: 继续", [e.get("text") for e in sse.events])
        self.assertEqual(self.api.get("/api/sessions/" + t.sid)[1]["title"], "原来的问题", "the title stays the recorded one")

    def test_resume_refusals(self):
        t = self.make()
        self.err(self.api.post("/api/sessions", {"resume": str(uuid.uuid4())}), 404, "no_such_history")
        self.err(self.api.post("/api/sessions", {"resume": "not-a-uuid"}), 400, "bad_session_id")
        self.assertEqual(self.api.post("/api/sessions", {"resume": t.sid})[0], 201)
        self.err(self.api.post("/api/sessions", {"resume": t.sid}), 409, "already_open")
        outside = self.make("elsewhere", cwd=r"C:\Windows\Temp")
        self.err(self.api.post("/api/sessions", {"resume": outside.sid}), 400, "bad_cwd")
        gone = self.make("dir was deleted", cwd=os.path.join(self.env.root, "work", "deleted-dir"))
        self.err(self.api.post("/api/sessions", {"resume": gone.sid}), 400, "bad_cwd")

    def test_an_explicit_cwd_wins_but_must_still_be_valid(self):
        t = self.make(cwd=r"C:\Windows\Temp")
        self.err(self.api.post("/api/sessions", {"resume": t.sid, "cwd": r"C:\Windows"}), 400, "bad_cwd")
        st, js = self.api.post("/api/sessions", {"resume": t.sid, "cwd": self.cwd})
        self.assertEqual((st, js["cwd"]), (201, self.cwd))


class Settings(Base):
    def test_defaults(self):
        t = self.make()
        st, js = self.api.get("/api/settings")
        self.assertEqual(st, 200)
        self.assertEqual((js["cleanup_days"], js["cleanup_explicit"], js["problem"]), (30, False, None))
        self.assertEqual(js["history"], {"count": 1, "bytes": os.path.getsize(t.path)})
        self.assertEqual((js["home"], js["projects"]), (self.home, os.path.join(self.home, "projects")))
        self.assertEqual(js["expiring"], {"count": 0, "bytes": 0})

    def test_set_retention_and_see_what_it_would_remove(self):
        a, b = self.make("old one"), self.make("new one")
        old = time.time() - 20 * 86400
        os.utime(a.path, (old, old))
        st, js = self.api.post("/api/settings", {"cleanup_days": 10})
        self.assertEqual(st, 200, js)
        self.assertEqual((js["cleanup_days"], js["cleanup_explicit"]), (10, True))
        self.assertEqual(js["expiring"], {"count": 1, "bytes": os.path.getsize(a.path)}, "what the engine will clean at its next start")
        with open(os.path.join(self.home, "settings.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"cleanupPeriodDays": 10})
        self.assertEqual(self.api.get("/api/settings")[1]["cleanup_days"], 10)
        self.assertEqual(sorted(self.ids()), sorted([a.sid, b.sid]), "setting the period itself deletes nothing")

    def test_bad_requests(self):
        for body in ({}, {"theme": "dark"}):
            self.err(self.api.post("/api/settings", body), 400, "nothing")
        for bad in (0, -1, 4000, "30", None, True):
            self.err(self.api.post("/api/settings", {"cleanup_days": bad}), 400, "bad_days")
        self.assertFalse(os.path.exists(os.path.join(self.home, "settings.json")))

    def test_an_unreadable_settings_file_is_reported_and_kept(self):
        os.makedirs(self.home, exist_ok=True)
        path = os.path.join(self.home, "settings.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{ nope")
        js = self.api.get("/api/settings")[1]
        self.assertTrue(js["problem"])
        self.assertEqual((js["cleanup_days"], js["cleanup_explicit"]), (30, False))
        self.err(self.api.post("/api/settings", {"cleanup_days": 5}), 409, "settings_unreadable")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{ nope")

    def test_nothing_secret_is_in_the_answers(self):
        self.make()
        blob = json.dumps([self.api.get("/api/settings")[1], self.list()]).lower()
        for leak in ("endpoint.env", "api_key", "apikey", "auth_token", "authorization"):
            self.assertNotIn(leak, blob)


if __name__ == "__main__":
    unittest.main()
