"""SessionManager: creation rules, limits, profile hot-reload, resume, shutdown."""
import json
import os
import sys
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import Collector, Env, PROFILES, is_, until  # noqa: E402
from ccgui.session import SessionError  # noqa: E402


class FakeGateway:
    def __init__(self, up=True, error=None):
        self.up, self.error, self.calls, self.stopped = up, error, 0, 0

    def ensure(self):
        self.calls += 1
        return {"up": self.up, "error": self.error}

    def status(self):
        return {"up": self.up}

    def stop(self):
        self.stopped += 1


class Base(unittest.TestCase):
    env_kw = {}

    def setUp(self):
        self.env = Env(**self.env_kw)
        self.m = self.env.manager

    def tearDown(self):
        self.env.close()

    def code(self, **kw):
        with self.assertRaises(SessionError) as cm:
            self.m.create(**kw)
        return cm.exception.code


class Creating(Base):
    def test_defaults(self):
        s = self.m.create()
        self.assertEqual((s.profile.id, s.mode, s.incognito, s.state), ("normal", "default", False, "starting"))
        self.assertEqual(s.cwd, os.path.abspath(os.path.join(self.env.root, "work")))
        self.assertTrue(os.path.isdir(s.cwd), "the default workspace is created on first use")
        uuid.UUID(s.id)                                                       # a real UUID: it is the engine's session id too

    def test_bad_arguments(self):
        self.assertEqual(self.code(mode="bypassPermissions"), "bad_mode")
        self.assertEqual(self.code(mode="nonsense"), "bad_mode")
        with self.assertRaises(SessionError) as cm:
            self.m.create(profile_id="ghost")
        self.assertEqual((cm.exception.code, cm.exception.status), ("no_such_profile", 404))
        self.assertEqual(self.m.list(), [])

    def test_working_directory_rules(self):
        root = self.env.root
        self.assertEqual(self.code(cwd=os.path.dirname(root)), "bad_cwd")                      # parent of the root
        self.assertEqual(self.code(cwd=os.path.join(root, "work", "..", "..")), "bad_cwd")     # '..' that escapes
        self.assertEqual(self.code(cwd=root + "x"), "bad_cwd")                                  # string prefix only
        self.assertEqual(self.code(cwd="C:\\Windows"), "bad_cwd")
        self.assertEqual(self.code(cwd=os.path.join(root, "missing")), "bad_cwd")               # inside, but does not exist
        own = os.path.join(root, "proj")                     # cc-free's own folders are off limits (only work / trial)
        os.makedirs(own)
        self.assertEqual(self.code(cwd=own), "bad_cwd")
        self.assertEqual(self.code(cwd=root), "bad_cwd")
        sub = os.path.join(root, "work", "proj")
        os.makedirs(sub)
        self.assertEqual(self.m.create(cwd=sub).cwd, sub)
        self.assertEqual(self.m.create(cwd=os.path.join(root, "work", "proj", "..", "proj")).cwd, sub)  # normalised
        keys = os.path.join(root, "work", "has-keys", "keys")
        os.makedirs(keys)
        self.assertEqual(self.m.create(cwd=os.path.dirname(keys)).cwd, os.path.dirname(keys), "a folder named keys is fine")

    def test_inside_root_is_strict(self):
        c = self.env.cfg
        self.assertTrue(c.inside_root(c.root))
        self.assertTrue(c.inside_root(os.path.join(c.root, "a", "b")))
        self.assertTrue(c.inside_root(os.path.join(c.root, "A").upper()))                       # Windows is case-insensitive
        for bad in (c.root + "x", os.path.dirname(c.root), os.path.join(c.root, ".."), "", None, "\x00"):
            self.assertFalse(c.inside_root(bad), repr(bad))

    def test_incognito_and_profile_choice(self):
        s = self.m.create(profile_id="chat", incognito=True, mode="plan")
        self.assertEqual((s.profile.id, s.incognito, s.mode), ("chat", True, "plan"))

    def test_session_ids_are_unique(self):
        ids = {self.m.create().id for _ in range(3)}
        self.assertEqual(len(ids), 3)


class Limits(Base):
    env_kw = {"max_sessions": 2}

    def test_limit_counts_only_live_sessions(self):
        a, b = self.m.create(), self.m.create()
        self.assertEqual(self.code(), "too_many")
        self.m.close(a.id)
        c = self.m.create()
        self.assertEqual(len(self.m.list()), 2)
        self.assertEqual(self.code(), "too_many")
        b.close()                                                                     # closed but still listed: not live any more
        self.assertEqual(self.m.create().state, "starting")


class Lookup(Base):
    def test_get_list_close(self):
        a = self.m.create()
        b = self.m.create()
        self.assertIs(self.m.get(a.id), a)
        with self.assertRaises(SessionError) as cm:
            self.m.get("00000000-0000-0000-0000-000000000000")
        self.assertEqual(cm.exception.status, 404)
        self.assertTrue(until(lambda: a.state == "idle" and b.state == "idle"))        # both finished starting up
        a.send_message("touch")                                                       # a becomes the most recently active
        self.assertTrue(until(lambda: a.has_turns and a.state == "idle"))
        self.assertEqual([x["id"] for x in self.m.list()][0], a.id)
        self.m.close(a.id)
        self.assertEqual([x["id"] for x in self.m.list()], [b.id])
        self.assertEqual(a.state, "closed")
        self.assertFalse(a.engine.alive())

    def test_close_all_stops_every_engine(self):
        ss = [self.m.create() for _ in range(3)]
        self.m.close_all()
        self.assertEqual(self.m.list(), [])
        self.assertTrue(until(lambda: not any(s.engine.alive() for s in ss)))
        self.assertTrue(all(s.state == "closed" for s in ss))


class Resuming(Base):
    def test_resume_uses_the_same_id_and_flag(self):
        sid = str(uuid.uuid4())
        s = self.m.create(resume=sid.upper())                                          # normalised to lower case
        self.assertEqual(s.id, sid)
        a = s.engine.argv
        self.assertEqual(a[a.index("--resume") + 1], sid)
        self.assertNotIn("--session-id", a)
        self.assertTrue(s.has_turns)

    def test_bad_and_duplicate_ids(self):
        self.assertEqual(self.code(resume="not-a-uuid"), "bad_session_id")
        self.assertEqual(self.code(resume="../../etc"), "bad_session_id")
        sid = str(uuid.uuid4())
        s = self.m.create(resume=sid)
        self.assertEqual(self.code(resume=sid), "already_open")
        self.m.close(sid)
        self.assertEqual(self.m.create(resume=sid).id, sid)                            # closed ones can be reopened


class Profiles(Base):
    def test_hot_reload(self):
        self.assertEqual(sorted(self.m.profiles), ["chat", "normal"])
        doc = json.loads(json.dumps(PROFILES))
        doc["profiles"]["third"] = {"name": "第三个", "upstream": "default", "model": "m3"}
        self.env.write_profiles(doc)
        self.assertEqual(self.m.profile("third").name, "第三个")                         # no restart needed
        self.assertEqual(self.m.create(profile_id="third").profile.id, "third")

    def test_reload_keeps_working_after_the_file_disappears(self):
        os.remove(os.path.join(self.env.root, "profiles.json"))
        p = self.m.profile(None)
        self.assertTrue(p.legacy)
        self.assertEqual(self.m.create().profile.id, "default")

    def test_problems_are_exposed(self):
        doc = json.loads(json.dumps(PROFILES))
        doc["profiles"]["Bad Id"] = {}
        self.env.write_profiles(doc)
        self.m.reload_profiles()
        self.assertTrue(self.m.problems)
        self.assertEqual(sorted(self.m.profiles), ["chat", "normal"])

    def test_running_sessions_keep_their_profile_object(self):
        s = self.m.create()
        doc = json.loads(json.dumps(PROFILES))
        doc["profiles"]["normal"]["name"] = "renamed"
        self.env.write_profiles(doc)
        self.assertEqual(self.m.profile("normal").name, "renamed")
        self.assertEqual(s.profile.name, "普通模型")


class GatewayHandling(Base):
    env_kw = {"manage_gateway": True}

    def test_gateway_is_ensured_before_a_session_starts(self):
        gw = FakeGateway(up=True)
        self.m.gateway = gw
        self.m.create()
        self.assertEqual(gw.calls, 1)

    def test_gateway_down_refuses_with_503_and_starts_nothing(self):
        self.m.gateway = FakeGateway(up=False, error="boom")
        with self.assertRaises(SessionError) as cm:
            self.m.create()
        self.assertEqual((cm.exception.code, cm.exception.status), ("gateway_down", 503))
        self.assertIn("boom", cm.exception.message)
        self.assertEqual(self.m.list(), [])

    def test_close_all_stops_the_gateway_supervisor(self):
        gw = FakeGateway()
        self.m.gateway = gw
        self.m.close_all()
        self.assertEqual(gw.stopped, 1)

    def test_a_failing_turn_checks_the_gateway_at_most_once_a_minute(self):
        gw = FakeGateway(up=True)
        self.m.gateway = gw
        self.assertIsNone(self.m._gateway_hook(), "the gateway is up: the trouble is further upstream")
        self.assertEqual(gw.calls, 0, "nothing is restarted")
        gw.up = False
        self.assertIsNone(self.m._gateway_hook(), "checked a moment ago: no blind retry")
        self.m._gw_checked = 0.0

        class Revives(FakeGateway):
            def ensure(self):
                self.calls += 1
                self.up = True
                return {"up": True}
        rv = Revives(up=False)
        self.m.gateway = rv
        self.assertIn("已经重新启动", self.m._gateway_hook())
        self.assertEqual(rv.calls, 1)
        self.m._gw_checked = 0.0
        self.m.gateway = FakeGateway(up=False, error="port busy")
        self.assertIn("port busy", self.m._gateway_hook())

    def test_a_session_turn_that_fails_to_connect_reports_the_gateway_check(self):
        s = self.m.create()
        Collector(s).wait(is_("state", state="idle"))
        self.m.gateway = FakeGateway(up=False, error="still down")
        c = Collector(s)
        s._on_event({"type": "result", "subtype": "error_during_execution", "is_error": True,
                     "errors": ["API Error: Connection error. fetch failed ECONNREFUSED"]}, s.gen)
        c.wait(lambda e: e["type"] == "notice" and "still down" in e.get("text", ""))


class GatewayNotManaged(Base):
    def test_manage_gateway_false_never_calls_it(self):
        gw = FakeGateway(up=False)
        self.m.gateway = gw
        self.m.create()                                                                  # would fail with 503 if it were asked
        self.assertEqual(gw.calls, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
