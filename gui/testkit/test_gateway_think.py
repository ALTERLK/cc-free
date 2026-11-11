"""DESIGN 9s phase 1 gateway tests (offline): reasoning sent back to the provider, the model-family defaults (effort
levels and mapping, thinking off), the ToolSearch answer and the engine's placeholder tool.

    python -X utf8 -m unittest test_gateway_think -v        (run from E:\\cc-free\\gui\\testkit)

One FakeUpstream stands in for the provider; the REAL gateway.py runs as a subprocess with its own env file in testkit\\run.
"""
import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request

from fake_upstream import FakeUpstream
from test_gateway_routing import OPENER, TOKEN, Gw

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "gateway"))
TOOL = [{"name": "Bash", "description": "run", "input_schema": {"type": "object", "properties": {}}}]
SIG, SIG_R = "cc-free-gateway", "cc-free-gateway:reasoning"


def user(*blocks):
    return {"role": "user", "content": list(blocks)}


def text(t):
    return {"type": "text", "text": t}


def think(t, sig=SIG):
    return {"type": "thinking", "thinking": t, "signature": sig}


def call(i="toolu_1"):
    return {"type": "tool_use", "id": i, "name": "Bash", "input": {"command": "ls"}}


def result(i="toolu_1"):
    return {"type": "tool_result", "tool_use_id": i, "content": "a.txt"}


class Think(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.B = FakeUpstream(0, name="B", expect_key="keyB-0123456789").start()
        cls.gw = Gw(["OPENAI_BASE_URL=%s" % cls.B.base_url, "OPENAI_API_KEY=keyB-0123456789", "OPENAI_MODEL=x"], {
            "version": 2, "default": "ds",
            "profiles": {
                "ds": {"upstream": "default", "model": "deepseek-v4.1-flash"},
                "nopass": {"upstream": "default", "model": "deepseek-v4.1-flash", "reasoning_passback": False},
                "own": {"upstream": "default", "model": "deepseek-v4.1-flash", "effort": ["low", "medium", "high"]},
                "plain": {"upstream": "default", "model": "p-real"},
                "native": {"upstream": "dsn", "model": "deepseek-flash"}},
            "providers": {"dsn": {"name": "DeepSeek 官方", "base_url": cls.B.base_url, "protocol": "anthropic"}}})
        os.makedirs(os.path.join(cls.gw.dir, "keys"), exist_ok=True)
        with open(os.path.join(cls.gw.dir, "keys", "dsn.key"), "w", encoding="utf-8") as f:
            f.write("keyB-0123456789\n")
        cls.B.native = True
        with open(os.path.join(cls.gw.dir, "gateway-admin.json"), encoding="utf-8") as f:
            cls.admin = json.load(f)

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls.B.stop()

    def setUp(self):
        self.B.reset()
        self.B.reject_reasoning = False

    def send(self, model, messages, stream=False, **extra):
        body = dict({"model": model, "max_tokens": 1000, "messages": messages, "stream": stream, "tools": TOOL}, **extra)
        req = urllib.request.Request("http://127.0.0.1:%d/v1/messages" % self.gw.port, data=json.dumps(body).encode(),
                                     headers={"content-type": "application/json", "x-api-key": TOKEN}, method="POST")
        try:
            with OPENER.open(req, timeout=20) as r:
                raw = r.read().decode("utf-8")
                if not stream:
                    return r.status, json.loads(raw)
                return r.status, [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:")]
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def tool_round(self, *thoughts):
        return [user(text("go")), {"role": "assistant", "content": list(thoughts) + [call()]}, user(result())]

    # ---- 1a: reasoning back to the provider
    def test_reasoning_goes_back_on_tool_calls(self):
        self.assertEqual(self.send("ds", self.tool_round(think("plan A"), think("plan B")))[0], 200)
        self.assertEqual(self.B.requests[-1]["reasoning_back"], [["reasoning_content", "plan A\n\nplan B"]])

    def test_openrouter_style_goes_back_in_its_own_field(self):
        self.send("ds", self.tool_round(think("plan R", SIG_R)))
        self.assertEqual(self.B.requests[-1]["reasoning_back"], [["reasoning", "plan R"]])

    def test_foreign_thinking_and_text_only_answers_are_not_sent(self):
        msgs = [user(text("hi")), {"role": "assistant", "content": [think("chat"), text("hello")]}] + \
            self.tool_round(think("not ours", "EuYBCkQYAiJA"))
        self.send("ds", msgs)
        self.assertEqual(self.B.requests[-1]["reasoning_back"], [])

    def test_passback_can_be_turned_off(self):
        self.send("nopass", self.tool_round(think("plan A")))
        self.assertEqual(self.B.requests[-1]["reasoning_back"], [])

    def test_a_provider_that_rejects_it_gets_the_request_again_without(self):
        self.B.reject_reasoning = True
        s, m = self.send("ds", self.tool_round(think("plan A")))
        self.assertEqual(s, 200, m)
        self.assertEqual([r["reply"] for r in self.B.requests], ["400", "text"])
        self.assertEqual(self.B.requests[-1]["reasoning_back"], [])
        with open(os.path.join(self.gw.dir, "gw.log"), encoding="utf-8") as f:
            self.assertIn("retrying without it", f.read())

    def test_the_signature_remembers_the_field(self):
        s, m = self.send("ds", [user(text("[[seq: thinkr:plan it&&&say:ok]]"))])
        self.assertEqual(m["content"][0], {"type": "thinking", "thinking": "plan it", "signature": SIG_R})
        s, m = self.send("ds", [user(text("[[seq: think:plan it&&&say:ok]]"))])
        self.assertEqual(m["content"][0]["signature"], SIG)
        s, evs = self.send("ds", [user(text("[[seq: thinkr:plan it&&&say:ok]]"))], stream=True)
        sigs = [e["delta"]["signature"] for e in evs if e.get("type") == "content_block_delta"
                and e["delta"].get("type") == "signature_delta"]
        self.assertEqual(sigs, [SIG_R])

    # ---- 1b: family defaults
    def test_deepseek_effort_levels_and_mapping(self):
        for want, sent in (("low", "low"), ("medium", "high"), ("high", "high"), ("xhigh", "max"), ("max", "max")):
            self.send("ds", [user(text("hi"))], thinking={"type": "adaptive"}, output_config={"effort": want})
            self.assertEqual(self.B.requests[-1]["reasoning_effort"], sent, want)
            self.assertIsNone(self.B.requests[-1]["thinking"])

    def test_a_profile_of_its_own_wins_over_the_family(self):
        self.send("own", [user(text("hi"))], thinking={"type": "adaptive"}, output_config={"effort": "medium"})
        self.assertEqual(self.B.requests[-1]["reasoning_effort"], "medium")

    def test_no_thinking_asked_switches_it_off(self):
        self.send("ds", [user(text("hi"))], output_config={"effort": "high"})            # no "thinking": set_max_thinking_tokens 0
        r = self.B.requests[-1]
        self.assertEqual(r["thinking"], {"type": "disabled"})
        self.assertIsNone(r["reasoning_effort"])
        self.send("ds", [user(text("hi"))], thinking={"type": "disabled"})
        self.assertEqual(self.B.requests[-1]["thinking"], {"type": "disabled"})
        self.send("plain", [user(text("hi"))])                                          # not a known family: nothing added
        self.assertIsNone(self.B.requests[-1]["thinking"])

    def test_status_shows_the_family_defaults(self):
        req = urllib.request.Request("http://127.0.0.1:%d/_cc/status" % self.gw.port, headers={"x-cc-admin": self.admin["token"]})
        with OPENER.open(req, timeout=10) as r:
            st = json.loads(r.read())
        p = {x["id"]: x for x in st["profiles"]}
        self.assertEqual(p["ds"]["effort"], ["low", "high", "max"])
        self.assertEqual(p["ds"]["effort_map"], {"medium": "high", "xhigh": "max"})
        self.assertTrue(p["ds"]["thinking_off"])
        self.assertFalse(p["plain"]["thinking_off"])
        self.assertEqual(p["plain"]["effort"], [])

    # ---- 1e: the model is told its real name
    def test_engine_environment_names_the_real_model(self):
        env = {"role": "system", "content": "Platform: win32\n\nYou are powered by the model ds.\n\nMore."}
        self.send("ds", [user(text("hi")), env])
        sysmsgs = self.B.requests[-1]["shape"]
        self.assertTrue(any("powered by the model deepseek-v4.1-flash." in t for _r, _c, t in sysmsgs), sysmsgs)
        self.assertFalse(any("model ds." in t for _r, _c, t in sysmsgs))

    # ---- 1d: a provider that speaks Anthropic's format
    def native_msgs(self):
        return [user(text("go")), {"role": "assistant", "content": [think("ours"), think("theirs", "SIG-X"), call()]},
                user(result()), {"role": "system", "content": "Env.\nYou are powered by the model native.\n"}]

    def test_native_provider_gets_the_request_nearly_as_it_is(self):
        s, m = self.send("native", self.native_msgs(), system=[{"type": "text", "text": "x-anthropic-billing-header: cc\n"},
                                                               {"type": "text", "text": "You are an agent."}],
                         thinking={"type": "adaptive"}, output_config={"effort": "medium"},
                         context_management={"edits": []})
        self.assertEqual(s, 200, m)
        self.assertEqual((m["model"], m["content"][-1]["text"]), ("native", "native-ok"))
        r = self.B.requests[-1]
        self.assertTrue(r.get("native"))
        self.assertEqual((r["key"], r["version"], r["model"]), ("keyB-0123456789", "2023-06-01", "deepseek-flash"))
        self.assertNotIn("context_management", r["keys"])
        self.assertNotIn("billing", r["system"])
        self.assertIn("You are an agent.", r["system"])
        self.assertEqual(r["roles"], ["user", "assistant", "user"])                 # the system message joined the user one
        self.assertEqual(r["blocks"][1], ["thinking", "tool_use"])                  # ours dropped, the provider's own kept
        self.assertIn("<system-reminder>", r["texts"][2])
        self.assertIn("powered by the model deepseek-flash.", r["texts"][2])
        self.assertEqual(r["output_config"], {"effort": "high"})
        self.assertEqual(r["thinking"], {"type": "adaptive"})

    def test_native_thinking_off_and_streaming(self):
        s, evs = self.send("native", [user(text("hi"))], stream=True, output_config={"effort": "high"})
        self.assertEqual(s, 200)
        r = self.B.requests[-1]
        self.assertEqual(r["thinking"], {"type": "disabled"})
        self.assertNotIn("effort", r["output_config"] or {})
        start = [e for e in evs if e.get("type") == "message_start"][0]
        self.assertEqual(start["message"]["model"], "native")
        self.assertEqual("".join(e["delta"].get("text", "") for e in evs if e.get("type") == "content_block_delta"), "native-ok")

    # ---- 9t: cc-free's own helper calls (/_cc/complete: the auto-mode judge, the memory helper)
    def complete(self, **a):
        req = urllib.request.Request("http://127.0.0.1:%d/_cc/complete" % self.gw.port, data=json.dumps(a).encode("utf-8"),
                                     headers={"x-cc-admin": self.admin["token"], "content-type": "application/json"},
                                     method="POST")
        with OPENER.open(req, timeout=20) as r:
            return json.loads(r.read())

    def test_helper_calls_can_turn_thinking_off(self):
        r = self.complete(profile="ds", system="s", user="u", json=True, thinking=False, max_tokens=40)
        self.assertTrue(r["ok"], r)
        q = self.B.requests[-1]
        self.assertEqual((q["thinking"], q["max_tokens"]), ({"type": "disabled"}, 40))
        self.assertEqual(q["response_format"], {"type": "json_object"})
        self.complete(profile="ds", system="s", user="u")
        self.assertIsNone(self.B.requests[-1]["thinking"], "the memory helper keeps the model's default")
        self.complete(profile="plain", system="s", user="u", thinking=False)
        self.assertIsNone(self.B.requests[-1]["thinking"], "a model that can not turn thinking off gets nothing added")

    def test_helper_calls_on_a_native_provider(self):
        r = self.complete(profile="native", system="sys", user="u", json=True, thinking=False)
        self.assertEqual((r["ok"], r["text"], r["usage"]), (True, "native-ok", {"in": 11, "out": 3}))
        q = self.B.requests[-1]
        self.assertTrue(q.get("native"))
        self.assertEqual((q["system"], q["thinking"], q["roles"]), ("sys", {"type": "disabled"}, ["user"]))
        self.assertNotIn("response_format", q["keys"])
        self.assertEqual(q["key"], "keyB-0123456789")

    # ---- 1c: ToolSearch's answer, the placeholder tool
    def test_tool_reference_is_readable_and_placeholder_dropped(self):
        tools = TOOL + [{"name": "DeferredToolPlaceholder", "description": "never call", "input_schema": {"type": "object"},
                         "defer_loading": True},
                        {"name": "TaskCreate", "description": "make a task", "input_schema": {"type": "object"}, "defer_loading": True}]
        msgs = [user(text("go")), {"role": "assistant", "content": [call("t1")]},
                user({"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "tool_reference", "tool_name": "TaskCreate"}]})]
        self.send("ds", msgs, tools=tools)
        r = self.B.requests[-1]
        self.assertEqual(r["tools"], ["Bash", "TaskCreate"])
        self.assertIn("Loaded tool: TaskCreate", r["tool_texts"][0])
        self.assertNotIn("tool_reference", r["tool_texts"][0])


class Families(unittest.TestCase):
    def test_backend_and_gateway_tables_agree(self):
        import gateway as gw
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
        from ccgui import profiles
        self.assertEqual([(rx.pattern, d) for rx, d in gw.FAMILIES], [(rx.pattern, d) for rx, d in profiles.FAMILIES])


if __name__ == "__main__":
    unittest.main()
