"""Launcher (cc-free.ps1) profile support, end to end and offline: real launcher + real engine + real gateway + fake upstream.

    python -I -X utf8 test_launcher_profile.py
"""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import Stack  # noqa: E402

PROFILES = {"default": "normal", "profiles": {
    "normal": {"name": "Normal", "upstream": "default", "model": "mock-a"},
    "second": {"name": "Second", "upstream": "default", "model": "mock-b"},
}}


def first_init(evs):
    return next((e for e in evs if e.get("type") == "system" and e.get("subtype") == "init"), {})


def texts(e):
    """Everything the launcher said: stderr lines plus plain-text stdout lines (Write-Host goes to stdout when redirected)."""
    return list(e.stderr) + [x["_nonjson"] for x in e.events if "_nonjson" in x]


def wait_exit(e, secs=20):
    end = time.time() + secs
    while e.p.poll() is None and time.time() < end:
        time.sleep(0.1)
    time.sleep(0.3)                       # let the stderr pump drain
    return e.p.poll()


class LauncherProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st = Stack("lprof", profiles=PROFILES)

    @classmethod
    def tearDownClass(cls):
        cls.st.stop()

    def run_with(self, profile):
        self.st.fake.reset()
        extra = {"CC_FREE_PROFILE": profile} if profile is not None else {}
        e = self.st.engine(extra_env=extra, name="p-%s" % profile)
        try:
            self.assertEqual((e.init() or {}).get("subtype"), "success")
            evs, res = e.run_turn("[[say: ok]]", timeout=40)
            return e, evs, res
        finally:
            e.close()

    def test_profile_id_becomes_the_model_name_and_the_gateway_routes_it(self):
        e, evs, res = self.run_with("second")
        self.assertEqual((res or {}).get("subtype"), "success")
        self.assertEqual(first_init(evs).get("model"), "second")                 # what the engine was told
        self.assertTrue(any("profile = second" in s for s in e.stderr), e.stderr)
        self.assertEqual({r["model"] for r in self.st.fake.requests}, {"mock-b"})  # background calls too, none went elsewhere

    def test_the_default_profile_works_the_same_way(self):
        _, evs, res = self.run_with("normal")
        self.assertEqual(first_init(evs).get("model"), "normal")
        self.assertEqual((res or {}).get("subtype"), "success")
        self.assertEqual({r["model"] for r in self.st.fake.requests}, {"mock-a"})

    def test_old_style_launch_without_a_profile_still_works(self):
        e, evs, res = self.run_with(None)
        self.assertEqual(first_init(evs).get("model"), "mock-a")                  # MODEL from endpoint.env
        self.assertEqual((res or {}).get("subtype"), "success")
        self.assertEqual({r["model"] for r in self.st.fake.requests}, {"mock-a"})  # legacy name -> default profile -> upstream
        self.assertFalse(any("profile =" in s for s in e.stderr))

    def test_unknown_or_malformed_profile_refuses_to_start(self):
        for bad, needle in (("nope", "not defined in profiles.json"), ("Bad Id!", "not a valid profile id"),
                            ("../x", "not a valid profile id"), ("A" * 40, "not a valid profile id")):
            e = self.st.engine(extra_env={"CC_FREE_PROFILE": bad}, name="bad")
            code = wait_exit(e)
            self.assertEqual(code, 2, bad)
            self.assertTrue(any(needle in s for s in texts(e)), (bad, texts(e)))
            self.assertEqual([x for x in e.events if x.get("type")], [], "no engine events when the launcher refuses")
            e.close()

    def test_profile_requested_but_no_profiles_file_refuses(self):
        with Stack("lprof-none") as st:                     # a stack WITHOUT profiles.json
            e = st.engine(extra_env={"CC_FREE_PROFILE": "normal"}, name="nofile")
            self.assertEqual(wait_exit(e), 2)
            self.assertTrue(any("profiles.json is missing" in s for s in texts(e)), texts(e))


if __name__ == "__main__":
    unittest.main(verbosity=2)
