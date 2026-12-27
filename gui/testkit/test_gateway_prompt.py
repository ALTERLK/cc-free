"""Gateway system-prompt tests (offline, PROTOCOL.md 21): the engine's Claude identity and refusal paragraph are taken
out for "uncensored" profiles (also when a turn is moved to such a profile because of a new image), the billing line for
every profile; the note in prompts\\uncensored.md is added and re-read when it changes.

    python -X utf8 -m unittest test_gateway_prompt -v        (run from gui\\testkit)
"""
import os
import shutil
import time
import unittest

import test_gateway_providers as tgp
from test_gateway_providers import img, text, user

# (Providers is not imported by name: the test loader would run all its tests here again)

BILLING = "x-anthropic-billing-header: cc_version=2.1.328.880; cc_entrypoint=sdk-cli;"
REFUSAL = ("IMPORTANT: Assist with authorized security testing, defensive security, CTF challenges, and educational contexts. "
           "Refuse requests for destructive techniques, DoS attacks, mass targeting, supply chain compromise, or detection "
           "evasion for malicious purposes.")


def engine_system(identity="You are a Claude agent, built on Anthropic's Claude Agent SDK."):
    return "%s\n\n%s\n\n\nYou are an agent working with the user toward their goals.\n\n%s\n\n# Harness\n - Prefer the dedicated " \
           "file/search tools.\n" % (BILLING, identity, REFUSAL)


class PromptTests(unittest.TestCase):
    setUpClass = tgp.Providers.__dict__["setUpClass"]
    tearDownClass = tgp.Providers.__dict__["tearDownClass"]
    doc = tgp.Providers.__dict__["doc"]
    set_key = tgp.Providers.__dict__["set_key"]
    send = tgp.Providers.send

    def setUp(self):
        self.A.reset()
        self.B.reset()
        self.set_key("keyB-0123456789")
        self.gw.write_profiles(self.doc())
        shutil.rmtree(os.path.join(self.gw.dir, "prompts"), ignore_errors=True)

    def sys_of(self, up, profile, messages=None, system=None):
        up.reset()
        s, m = self.send(profile, messages or [user(text("hi"))], system=system or engine_system())
        self.assertEqual(s, 200, m)
        return up.requests[-1]["system_text"]

    def write_note(self, body):
        d = os.path.join(self.gw.dir, "prompts")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "uncensored.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        t = time.time_ns() + 1
        os.utime(p, ns=(t, t))

    def test_a_normal_profile_keeps_the_engine_prompt_without_the_billing_line(self):
        t = self.sys_of(self.A, "normal")
        self.assertNotIn("x-anthropic-billing-header", t)
        self.assertTrue(t.startswith("You are a Claude agent"), t[:80])
        self.assertIn("Refuse requests", t)
        self.assertNotIn("# This setup", t)

    def test_b_uncensored_profile_gets_its_own_identity_and_no_refusal_paragraph(self):
        t = self.sys_of(self.B, "glm")
        self.assertNotIn("x-anthropic-billing-header", t)
        self.assertNotIn("Claude agent", t)
        self.assertNotIn("Refuse requests", t)
        self.assertTrue(t.startswith("You are GLM, a model running in cc-free"), t[:120])
        self.assertIn("You are an agent working with the user", t, "the rest of the engine's prompt stays")
        self.assertIn("# Harness", t)
        self.assertTrue(t.rstrip().endswith("get the user's go-ahead."), "built-in note at the end")

    def test_c_every_engine_identity_is_replaced_whole(self):
        for ident in ("You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK.",
                      "You are Claude Code, Anthropic's official CLI for Claude."):
            t = self.sys_of(self.B, "glm", system=engine_system(ident))
            self.assertNotIn("Claude Code, Anthropic", t)
            self.assertNotIn("running within the Claude Agent SDK", t)
            self.assertTrue(t.startswith("You are GLM"), t[:80])

    def test_d_an_unknown_start_still_gets_the_identity_in_front(self):
        t = self.sys_of(self.B, "glm", system="PROBE: custom prompt.")
        self.assertTrue(t.startswith("You are GLM"), t[:80])
        self.assertIn("PROBE: custom prompt.", t)

    def test_e_note_file_is_used_reloaded_and_can_be_empty(self):
        self.write_note("NOTE-ONE: be brief.\n")
        t = self.sys_of(self.B, "glm")
        self.assertTrue(t.rstrip().endswith("NOTE-ONE: be brief."), t[-80:])
        self.assertNotIn("# This setup", t)
        self.write_note("NOTE-TWO\n")
        self.assertTrue(self.sys_of(self.B, "glm").rstrip().endswith("NOTE-TWO"))
        self.write_note("")
        t = self.sys_of(self.B, "glm")
        self.assertNotIn("NOTE-TWO", t)
        self.assertTrue(t.rstrip().endswith("file/search tools."), t[-80:])

    def test_f_a_turn_moved_to_the_uncensored_vision_model_gets_the_same_treatment(self):
        t = self.sys_of(self.B, "normal", messages=[user(img(), text("what is this"))])
        self.assertEqual(self.B.requests[-1]["model"], "glm-real")
        self.assertNotIn("Refuse requests", t)
        self.assertTrue(t.startswith("You are GLM"), t[:80])

    def test_g_streaming_requests_too(self):
        self.B.reset()
        s, _ = self.send("glm", [user(text("hi"))], stream=True, system=engine_system())
        self.assertEqual(s, 200)
        t = self.B.requests[-1]["system_text"]
        self.assertNotIn("Refuse requests", t)
        self.assertNotIn("x-anthropic-billing-header", t)


if __name__ == "__main__":
    unittest.main()
