"""G7 gateway tests (offline): providers declared in profiles.json with their key in a file, hot reload, the vision model
for turns with new images, images moved out of tool results, effort levels, thinking text, the per-model output limit and
the /_cc management interface.

    python -X utf8 -m unittest test_gateway_g7 -v        (run from E:\\cc-free\\gui\\testkit)

Two FakeUpstream servers stand in for 4SAPI (endpoint.env) and AnonRouter (profiles.json + key file). The REAL gateway.py
runs as a subprocess with its own env file in testkit\\run, so its keys folder and admin file are next to that env file.
"""
import json
import os
import time
import unittest
import urllib.error
import urllib.request

from fake_upstream import FakeUpstream
from test_gateway_routing import OPENER, TOKEN, Gw

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
TOOL = [{"name": "Bash", "description": "run", "input_schema": {"type": "object", "properties": {}}}]
CATALOG = [
    {"id": "z-ai/glm-5.3-flash-uncensored", "name": "GLM-5.3 Flash Uncensored", "context_length": 1048576,
     "architecture": {"input_modalities": ["text", "image"]}, "top_provider": {"max_completion_tokens": 131072},
     "pricing": {"prompt": "0.00000014", "completion": "0.00000058"}, "supported_parameters": ["tools", "reasoning_effort"]},
    {"id": "some/text-model", "context_length": 64000},
    {"no": "id"},
]


def img():
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}


def user(*blocks):
    return {"role": "user", "content": list(blocks)}


def text(t):
    return {"type": "text", "text": t}


class G7(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.A = FakeUpstream(0, name="A", expect_key="keyA").start()                       # 4SAPI: key in endpoint.env
        cls.B = FakeUpstream(0, name="B", expect_key="keyB-0123456789", catalog=CATALOG).start()   # AnonRouter: key file
        cls.gw = Gw(["OPENAI_BASE_URL=%s" % cls.A.base_url, "OPENAI_API_KEY=keyA", "OPENAI_MODEL=a-model"], cls.doc())
        cls.keys = os.path.join(cls.gw.dir, "keys")
        os.makedirs(cls.keys, exist_ok=True)
        cls.set_key("keyB-0123456789")
        with open(os.path.join(cls.gw.dir, "gateway-admin.json"), encoding="utf-8") as f:
            cls.admin = json.load(f)

    @classmethod
    def doc(cls, **over):
        d = {"version": 2, "default": "normal", "vision": "glm",
             "providers": {"anon": {"name": "AnonRouter", "base_url": cls.B.base_url},
                           "evil": {"base_url": "https://api.anthropic.com/v1"},
                           "plain": {"base_url": "http://example.com/v1"}},
             "profiles": {
                 "normal": {"name": "DeepSeek", "upstream": "default", "model": "a-real"},
                 "glm": {"name": "GLM", "upstream": "anon", "model": "glm-real", "vision": True, "uncensored": True,
                         "effort": ["low", "medium", "high", "xhigh", "max"], "max_output": 131072},
                 "picky": {"upstream": "anon", "model": "p-real", "effort": ["low", "high", "max"]},
                 "evilp": {"upstream": "evil", "model": "x"},
                 "plainp": {"upstream": "plain", "model": "x"}}}
        d.update(over)
        return d

    @classmethod
    def set_key(cls, value):
        p = os.path.join(cls.keys, "anon.key")
        if value is None:
            if os.path.exists(p):
                os.remove(p)
            return
        with open(p, "w", encoding="utf-8") as f:
            f.write(value + "\n")
        t = time.time_ns() + 1                       # a new stamp even within the same clock tick
        os.utime(p, ns=(t, t))

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls.A.stop()
        cls.B.stop()

    def setUp(self):
        self.A.reset()
        self.B.reset()
        self.set_key("keyB-0123456789")
        self.gw.write_profiles(self.doc())

    # ---- plumbing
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

    def admin_call(self, path, body=None, token=None):
        tok = self.admin["token"] if token is None else token
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.gw.port, path),
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"content-type": "application/json", "x-cc-admin": tok},
                                     method="GET" if body is None else "POST")
        try:
            with OPENER.open(req, timeout=20) as r:
                raw = r.read().decode("utf-8")
                return r.status, json.loads(raw), raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            return e.code, json.loads(raw or "{}"), raw

    # ---- providers and keys
    def test_a_provider_from_profiles_json_uses_its_key_file(self):
        s, m = self.send("glm", [user(text("hi"))])
        self.assertEqual(s, 200)
        self.assertEqual(self.B.requests[-1]["auth"], "Bearer keyB-0123456789")
        self.assertEqual(self.B.requests[-1]["model"], "glm-real")
        self.assertEqual(len(self.A.requests), 0)
        s, m = self.send("normal", [user(text("hi"))])
        self.assertEqual((s, self.A.requests[-1]["auth"]), (200, "Bearer keyA"))

    def test_keys_are_read_again_when_the_file_changes(self):
        self.set_key(None)
        s, m = self.send("glm", [user(text("hi"))])
        self.assertEqual(s, 401)
        self.assertIn("AnonRouter", m["error"]["message"])
        self.assertIn("设置", m["error"]["message"])
        self.assertEqual(len(self.B.requests), 0, "without a key nothing is sent")
        self.set_key("keyB-0123456789")
        self.assertEqual(self.send("glm", [user(text("hi"))])[0], 200)
        self.set_key("another-key-1234")
        self.assertEqual(self.send("glm", [user(text("hi"))])[0], 401, "the provider refuses the new (wrong) key")
        self.assertEqual(self.B.requests[-1]["auth"], "Bearer another-key-1234")
        self.set_key("has space inside")
        self.assertEqual(self.send("glm", [user(text("hi"))])[0], 401, "a key file that is not one token counts as no key")

    def test_bad_provider_urls_are_disabled(self):
        for name in ("evilp", "plainp"):
            self.assertEqual(self.send(name, [user(text("hi"))])[0], 404, name)

    def test_an_env_upstream_wins_over_a_provider_of_the_same_name(self):
        d = self.doc()
        d["providers"]["default"] = {"base_url": self.B.base_url}
        self.gw.write_profiles(d)
        self.assertEqual(self.send("normal", [user(text("hi"))])[0], 200)
        self.assertEqual((len(self.A.requests), len(self.B.requests)), (1, 0))

    def test_providers_reload_without_restart(self):
        d = self.doc()
        d["profiles"]["glm2"] = {"upstream": "anon", "model": "glm-two"}
        self.gw.write_profiles(d)
        self.assertEqual(self.send("glm2", [user(text("hi"))])[0], 200)
        self.assertEqual(self.B.requests[-1]["model"], "glm-two")

    # ---- images
    def test_new_images_go_to_the_vision_model(self):
        s, m = self.send("normal", [user(text("what is this"), img())])
        self.assertEqual(s, 200)
        self.assertEqual(len(self.A.requests), 0)
        r = self.B.requests[-1]
        self.assertEqual((r["model"], r["images"]), ("glm-real", [("user", 1)]))
        self.assertEqual(m["model"], "glm", "the answer says which profile looked at the image")
        s, evs = self.send("normal", [user(text("and this"), img())], stream=True)
        self.assertEqual(evs[0]["message"]["model"], "glm")

    def test_a_picture_split_from_its_text_still_counts_as_new(self):
        """The engine may send one turn as several user messages (the pasted picture, then the text and reminders)."""
        msgs = [user(text("hi")), {"role": "assistant", "content": [text("hello")]}, user(img()), user(text("what is this"))]
        s, m = self.send("normal", msgs)
        self.assertEqual(s, 200)
        self.assertEqual(len(self.A.requests), 0)
        self.assertEqual(self.B.requests[-1]["images"], [("user", 1)])
        self.assertEqual(m["model"], "glm")
        # what the real engine 2.1.328 sends (PROTOCOL.md 19, Q29): the person's message, then a role "system" message
        msgs = [user(text("look"), img(), text("reminder")), {"role": "system", "content": [text("# Environment ...")]}]
        s, m = self.send("normal", msgs)
        self.assertEqual((s, m["model"]), (200, "glm"))
        self.assertEqual(self.B.requests[-1]["images"], [("user", 1)])

    def test_later_turns_go_back_and_old_images_become_text(self):
        msgs = [user(text("look"), img()), {"role": "assistant", "content": [text("a cat")]}, user(text("thanks, now code"))]
        s, m = self.send("normal", msgs)
        self.assertEqual(s, 200)
        self.assertEqual(len(self.B.requests), 0)
        r = self.A.requests[-1]
        self.assertEqual(r["images"], [])
        self.assertIn("[image omitted: the vision model already looked at it]", " ".join(r["user_texts"]))
        self.assertEqual(m["model"], "normal")

    def test_the_vision_model_gets_only_the_newest_three_images(self):
        msgs = []
        for i in range(4):
            msgs += [user(text("old %d" % i), img()), {"role": "assistant", "content": [text("ok %d" % i)]}]
        msgs.append(user(text("new"), img()))
        self.assertEqual(self.send("glm", msgs)[0], 200)
        r = self.B.requests[-1]
        self.assertEqual(sum(n for _, n in r["images"]), 3)
        self.assertEqual(" ".join(r["user_texts"]).count("[an older image was left out]"), 2)

    def test_images_in_tool_results_move_into_a_user_message(self):
        msgs = [user(text("take a screenshot")),
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]},
                user({"type": "tool_result", "tool_use_id": "t1", "content": [text("screen:"), img()]})]
        s, m = self.send("normal", msgs)
        self.assertEqual(s, 200)
        r = self.B.requests[-1]
        self.assertTrue(r["roles"].endswith("u,a,t,u"), r["roles"])
        self.assertEqual(r["images"], [("user", 1)])
        self.assertIn("[image: attached in the next message]", r["tool_texts"][-1])
        self.assertIn("screen:", r["tool_texts"][-1])

    def test_without_a_usable_vision_model_the_image_becomes_a_note(self):
        self.set_key(None)
        s, m = self.send("normal", [user(text("what is this"), img())])
        self.assertEqual(s, 200)
        r = self.A.requests[-1]
        self.assertEqual(r["images"], [])
        self.assertIn("no vision model is set up", " ".join(r["user_texts"]))
        self.assertEqual(m["model"], "normal")

    # ---- effort, output limit, thinking
    def test_effort_becomes_reasoning_effort_where_the_model_takes_it(self):
        for want, model, got in (("high", "glm", "high"), ("max", "glm", "max"), ("medium", "picky", "low"),
                                 ("xhigh", "picky", "high"), ("low", "picky", "low")):
            self.B.reset()
            self.send(model, [user(text("hi"))], output_config={"effort": want})
            self.assertEqual(self.B.requests[-1]["reasoning_effort"], got, (want, model))
        self.send("normal", [user(text("hi"))], output_config={"effort": "high"})
        self.assertIsNone(self.A.requests[-1]["reasoning_effort"], "a model without effort levels gets none")
        self.send("glm", [user(text("hi"))])
        self.assertIsNone(self.B.requests[-1]["reasoning_effort"])

    def test_output_limit_follows_the_profile(self):
        self.send("glm", [user(text("hi"))], max_tokens=64000)
        self.assertEqual(self.B.requests[-1]["max_tokens"], 64000)
        self.send("normal", [user(text("hi"))], max_tokens=64000)
        self.assertEqual(self.A.requests[-1]["max_tokens"], 32768)

    def test_reasoning_text_becomes_a_thinking_block(self):
        for field in ("think", "thinkr"):
            s, evs = self.send("glm", [user(text("[[seq: %s:I should check the file first&&&say:done]]" % field))], stream=True)
            self.assertEqual(s, 200)
            starts = [e["content_block"]["type"] for e in evs if e.get("type") == "content_block_start"]
            self.assertEqual(starts[:2], ["thinking", "text"], field)
            thought = "".join(e["delta"].get("thinking", "") for e in evs if e.get("type") == "content_block_delta")
            self.assertEqual(thought, "I should check the file first")
            self.assertIn("signature_delta", [e["delta"]["type"] for e in evs if e.get("type") == "content_block_delta"])
        s, m = self.send("glm", [user(text("[[seq: think:plan it&&&say:ok]]"))])
        self.assertEqual([b["type"] for b in m["content"]], ["thinking", "text"])
        self.assertEqual(m["content"][0]["thinking"], "plan it")

    def test_thinking_sent_back_is_dropped(self):
        msgs = [user(text("hi")), {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "secret plan", "signature": "cc-free-gateway"}, text("hello")]}, user(text("go on"))]
        self.assertEqual(self.send("glm", msgs)[0], 200)
        r = self.B.requests[-1]
        self.assertEqual(r["assistant_keys"], ["content", "role"])
        self.assertNotIn("secret plan", json.dumps(r["shape"]))

    # ---- management interface
    def test_management_needs_its_own_token(self):
        self.assertEqual(self.admin_call("/_cc/status", token="")[0], 401)
        self.assertEqual(self.admin_call("/_cc/status", token=TOKEN)[0], 401, "the engine's local token is not enough")
        self.assertEqual(self.admin["port"], self.gw.port)

    def test_status_says_which_keys_exist_and_never_shows_one(self):
        s, st, raw = self.admin_call("/_cc/status")
        self.assertEqual(s, 200)
        provs = {p["id"]: p for p in st["providers"]}
        self.assertTrue(provs["default"]["key"])
        self.assertTrue(provs["anon"]["key"])
        self.assertEqual(provs["anon"]["name"], "AnonRouter")
        self.assertNotIn("evil", provs)
        self.assertEqual(st["vision"], "glm")
        self.assertTrue(any("evil" in p for p in st["problems"]))
        for k in ("keyA", "keyB-0123456789"):
            self.assertNotIn(k, raw)
        self.set_key(None)
        st = self.admin_call("/_cc/status")[1]
        self.assertFalse({p["id"]: p for p in st["providers"]}["anon"]["key"])
        self.assertFalse({p["id"]: p for p in st["profiles"]}["glm"]["ready"])

    def test_catalog_and_connection_test(self):
        s, r, raw = self.admin_call("/_cc/models", {"provider": "anon"})
        self.assertTrue(r["ok"])
        glm = r["models"][0]
        self.assertEqual((glm["id"], glm["context"], glm["max_output"], glm["vision"], glm["effort"], glm["uncensored"]),
                         ("z-ai/glm-5.3-flash-uncensored", 1048576, 131072, True, True, True))
        self.assertEqual(glm["price"], [0.14, 0.58])
        self.assertEqual(len(r["models"]), 2, "an entry without an id is skipped")
        s, r, raw = self.admin_call("/_cc/test", {"provider": "anon"})
        self.assertEqual((r["ok"], r["has_key"], r["public_catalog"]), (True, True, True))
        self.assertNotIn("keyB", raw)
        self.set_key(None)
        s, r, raw = self.admin_call("/_cc/test", {"provider": "anon"})
        self.assertEqual((r["ok"], r["has_key"]), (False, False))
        self.assertEqual(self.admin_call("/_cc/models", {"provider": "nope"})[0], 404)

    def test_admin_complete_for_the_memory_helper(self):
        hidden = "MEMORY-TEXT-NOT-FOR-THE-LOG"
        s, r, raw = self.admin_call("/_cc/complete", {"profile": "normal", "system": "sys " + hidden, "user": "u " + hidden,
                                                      "json": True, "purpose": "extract"})
        self.assertEqual(s, 200)
        self.assertTrue(r["ok"], r)
        self.assertIn("mock-ok upstream=A model=a-real msgs=2", r["text"])
        self.assertEqual(sorted(r["usage"]), ["in", "out"])
        rec = self.A.requests[-1]
        self.assertEqual((rec["roles"], rec["tools"], rec["stream"]), ("s,u", [], False))
        self.assertEqual(rec["response_format"], {"type": "json_object"})
        s, r, raw = self.admin_call("/_cc/complete", {"profile": "glm", "user": "u"})
        self.assertIn("upstream=B model=glm-real", r["text"], "each profile uses its own provider and key")
        self.assertIsNone(self.B.requests[-1]["response_format"])
        self.assertNotIn("keyB", raw)
        self.assertEqual(self.admin_call("/_cc/complete", {"profile": "nope", "user": "u"})[1]["status"], 404)
        self.assertEqual(self.admin_call("/_cc/complete", {"profile": "normal", "user": ""})[1]["status"], 400)
        self.set_key(None)
        self.assertEqual(self.admin_call("/_cc/complete", {"profile": "glm", "user": "u"})[1]["status"], 401)
        self.assertEqual(self.admin_call("/_cc/complete", {"profile": "normal", "user": "u"}, token="wrong")[0], 401)
        time.sleep(0.2)
        with open(os.path.join(self.gw.dir, "gw.log"), encoding="utf-8") as fh:
            log = fh.read()
        self.assertNotIn(hidden, log)
        self.assertIn("POST /_cc/complete 200 profile=normal purpose=extract", log)
        self.assertNotIn("keyA", log)

    def test_log_has_no_keys(self):
        self.send("glm", [user(text("hi"), img())])
        self.admin_call("/_cc/test", {"provider": "anon"})
        with open(os.path.join(self.gw.dir, "gw.log"), encoding="utf-8") as fh:
            log = fh.read()
        for needle in ("keyA", "keyB-0123456789", PNG[:20]):
            self.assertNotIn(needle, log)
        self.assertIn("images=1/1", log)


if __name__ == "__main__":
    unittest.main(verbosity=2)
