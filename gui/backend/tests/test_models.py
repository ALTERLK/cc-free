"""G7: model management (modelcfg.py + /api/models*), keys that are only ever written, the effort level of a conversation
(--effort, apply_flag_settings) and the 'via' note for an answer the vision model gave."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import ServerEnv, is_, until  # noqa: E402
from ccgui.modelcfg import GLM_PROFILE, ModelConfig, ModelError  # noqa: E402
from ccgui.translate import Translator  # noqa: E402

KEY = "ar_test_0123456789abcdef"            # a made-up key shape for tests


class FakeAdmin:
    """Stands in for the gateway's management interface: answers /_cc/* when the admin token is right; records calls."""

    def __init__(self, admin_file, status=None):
        self.calls, self.token = [], "adm-" + os.urandom(6).hex()
        owner = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _ok(self):
                return self.headers.get("x-cc-admin") == owner.token

            def do_GET(self):
                owner.calls.append(("GET", self.path, None))
                if not self._ok():
                    return self._send(401, {})
                self._send(200, owner.status)

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                owner.calls.append(("POST", self.path, body))
                if not self._ok():
                    return self._send(401, {})
                if self.path == "/_cc/models":
                    return self._send(200, {"ok": True, "models": [{"id": "z-ai/glm-5.3-flash-uncensored", "vision": True}]})
                self._send(200, {"ok": True, "status": 200, "has_key": True, "public_catalog": True})

        self.status = status or {"version": 2, "providers": [{"id": "default", "name": "default", "host": "api.example", "key": True,
                                                              "source": "env"}], "profiles": [], "vision": None, "problems": []}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        os.makedirs(os.path.dirname(admin_file), exist_ok=True)
        with open(admin_file, "w", encoding="utf-8") as f:
            json.dump({"port": self.httpd.server_address[1], "token": self.token}, f)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Config(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.mc = self.env.manager.models
        self.keys = self.env.cfg.keys_dir()

    def tearDown(self):
        self.env.close()

    def doc(self):
        with open(self.env.cfg.profiles_file, encoding="utf-8") as f:
            return json.load(f)

    def test_the_paths_are_cc_frees_own(self):
        home = self.env.cfg.config_home()
        self.assertEqual(self.keys, os.path.join(home, "keys"))
        self.assertEqual(self.env.cfg.gateway_admin_file(), os.path.join(home, "gui", "gateway-admin.json"))

    def test_preset_provider_and_key_written_never_read_back(self):
        r = self.mc.set_provider("anonrouter", preset="anonrouter")
        self.assertEqual(r, {"key_removed": False})
        p = self.doc()["providers"]["anonrouter"]
        self.assertEqual((p["name"], p["base_url"], p["preset"]), ("AnonRouter", "https://api.anonrouter.ai/v1", "anonrouter"))
        self.assertFalse(self.mc.has_key("anonrouter"))
        self.mc.set_key("anonrouter", "  Bearer %s \n" % KEY)
        with open(os.path.join(self.keys, "anonrouter.key"), encoding="utf-8") as f:
            self.assertEqual(f.read(), KEY, "stored bare: no 'Bearer', no spaces")
        self.assertTrue(self.mc.has_key("anonrouter"))
        view = json.dumps(self.mc.view(), ensure_ascii=False)
        self.assertNotIn(KEY, view)
        prov = [x for x in self.mc.view()["providers"] if x["id"] == "anonrouter"][0]
        self.assertTrue(prov["has_key"])
        self.assertIn("兼容模式", prov["note"])
        self.mc.set_key("anonrouter", None)
        self.assertFalse(os.path.exists(os.path.join(self.keys, "anonrouter.key")))

    def test_bad_keys_and_providers_are_refused(self):
        self.mc.set_provider("anonrouter", preset="anonrouter")
        for bad in ("short", "has a space inside", "x" * 600, ""):
            with self.assertRaises(ModelError):
                self.mc.set_key("anonrouter", bad)
        with self.assertRaises(ModelError):
            self.mc.set_key("default", KEY)                          # endpoint.env's provider: its key lives there
        with self.assertRaises(ModelError):
            self.mc.set_key("nope", KEY)
        for url in ("http://example.com/v1", "https://api.anthropic.com/v1", "ftp://x", "not a url"):
            with self.assertRaises(ModelError, msg=url):
                self.mc.set_provider("other", name="O", base_url=url)
        with self.assertRaises(ModelError):
            self.mc.set_provider("Bad Id", base_url="https://x.example/v1")

    def test_a_new_host_drops_the_key(self):
        self.mc.set_provider("anonrouter", preset="anonrouter")
        self.mc.set_key("anonrouter", KEY)
        self.assertEqual(self.mc.set_provider("anonrouter", name="Anon 2")["key_removed"], False)
        self.assertEqual(self.mc.set_provider("anonrouter", base_url="https://api.anonrouter.ai/v2")["key_removed"], False)
        self.assertTrue(self.mc.has_key("anonrouter"), "same host: the key stays")
        self.assertEqual(self.mc.set_provider("anonrouter", base_url="https://other.example/v1")["key_removed"], True)
        self.assertFalse(self.mc.has_key("anonrouter"))

    def test_models_add_change_remove(self):
        self.mc.set_provider("anonrouter", preset="anonrouter")
        self.mc.set_profile("glm", dict(GLM_PROFILE), create=True)
        g = self.doc()["profiles"]["glm"]
        self.assertEqual((g["upstream"], g["model"], g["vision"], g["max_output"], g["effort"][-1]),
                         ("anonrouter", "z-ai/glm-5.3-flash-uncensored", False, 131072, "max"))
        with self.assertRaises(ModelError):
            self.mc.set_profile("glm", {"name": "x"}, create=True)
        self.mc.set_profile("glm", {"name": "GLM 看图", "effort": ["high", "low"]})
        g = self.doc()["profiles"]["glm"]
        self.assertEqual((g["name"], g["effort"], g["model"]), ("GLM 看图", ["low", "high"], "z-ai/glm-5.3-flash-uncensored"))
        for bad in ({"effort": ["turbo"]}, {"max_output": 5}, {"tools": "maybe"}, {"model": "has space"}, {"upstream": "ghost"},
                    {"price": [1]}):
            with self.assertRaises(ModelError, msg=bad):
                self.mc.set_profile("glm", bad)
        with self.assertRaises(ModelError):
            self.mc.set_options(vision="glm")                        # the preset says it can not see (AnonRouter's 400)
        self.mc.set_profile("glm", {"vision": True})                 # a model marked as seeing can be chosen
        self.mc.set_options(vision="glm", default_effort="high")
        with self.assertRaises(ModelError):
            self.mc.set_options(vision="normal")                     # it can not see
        with self.assertRaises(ModelError):
            self.mc.remove_provider("anonrouter")                    # glm still uses it
        self.mc.remove_profile("glm")
        d = self.doc()
        self.assertNotIn("vision", d, "removing the vision model clears the setting")
        self.assertEqual(d["default_effort"], "high")
        self.mc.remove_provider("anonrouter")
        self.assertNotIn("anonrouter", self.doc()["providers"])

    def test_unreadable_file_is_never_overwritten(self):
        with open(self.env.cfg.profiles_file, "w", encoding="utf-8") as f:
            f.write("{ not json")
        with self.assertRaises(ModelError):
            self.mc.set_provider("anonrouter", preset="anonrouter")
        with open(self.env.cfg.profiles_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{ not json")

    def test_old_format_still_loads_and_gains_the_new_fields(self):
        self.mc.set_provider("anonrouter", preset="anonrouter")
        d = self.doc()
        self.assertEqual(d["version"], 2)
        self.assertEqual(d["profiles"]["chat"]["system_prompt_file"], "prompts/chat.txt", "unknown fields are kept")
        self.env.manager.reload_profiles(force=True)
        self.assertEqual(set(self.env.manager.profiles), {"normal", "chat"})


class Routes(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        self.admin = None

    def tearDown(self):
        if self.admin:
            self.admin.stop()
        self.env.close()

    def test_deepseek_preset_is_a_native_provider_with_its_model(self):
        """DESIGN 9s 1d: the DeepSeek preset speaks Anthropic's format; its model takes the family defaults."""
        st, v = self.api.post("/api/models/provider", {"preset": "deepseek", "with_model": True})
        self.assertEqual(st, 200, v)
        pv = [p for p in v["providers"] if p["id"] == "deepseek"][0]
        self.assertEqual((pv["protocol"], pv["host"]), ("anthropic", "api.deepseek.com"))
        self.assertIn("deepseek", [p["id"] for p in v["profiles"]])
        p = [x for x in self.api.get("/api/state")[1]["profiles"] if x["id"] == "deepseek"][0]
        self.assertEqual((p["model"], p["effort"], p["thinking_off"], p["context_window"]),
                         ("deepseek-flash", ["low", "high", "max"], True, 1048576))
        st, v = self.api.post("/api/models/provider", {"id": "other", "base_url": "https://example.com/v1", "protocol": "grpc"})
        self.assertEqual((st, v["error"]["code"]), (400, "bad_protocol"))
        st, v = self.api.post("/api/models/provider", {"id": "other", "base_url": "https://example.com/v1", "protocol": "anthropic"})
        self.assertEqual([x for x in v["providers"] if x["id"] == "other"][0]["protocol"], "anthropic")
        st, v = self.api.post("/api/models/provider", {"id": "other", "protocol": "openai"})
        self.assertEqual([x for x in v["providers"] if x["id"] == "other"][0]["protocol"], "openai")
        s = self.env.manager.get(self.api.post("/api/sessions", {"profile": "deepseek"})[1]["id"])
        self.assertIn("250000", " ".join(s._argv(False)), "the family's compaction window")

    def test_models_page_flow_without_a_gateway(self):
        st, v = self.api.get("/api/models")
        self.assertEqual(st, 200)
        self.assertEqual(v["gateway"], "gateway_down")
        st, v = self.api.post("/api/models/provider", {"preset": "anonrouter", "with_glm": True})
        self.assertEqual(st, 200, v)
        glm = [p for p in v["profiles"] if p["id"] == "glm"][0]
        self.assertEqual((glm["vision"], glm["uncensored"], glm["ready"], glm["provider_name"]), (False, True, False, "AnonRouter"))
        qvl = [p for p in v["profiles"] if p["id"] == "qwen-vl"][0]
        self.assertEqual((qvl["vision"], qvl["uncensored"]), (True, False), "the preset brings a model that really sees")
        self.assertEqual(v["vision"], "qwen-vl", "and makes it the vision model when none was chosen")
        st, v = self.api.post("/api/models/key", {"provider": "anonrouter", "key": KEY})
        self.assertEqual((st, v["has_key"]), (200, True))
        raw = json.dumps(v) + json.dumps(self.api.get("/api/models")[1]) + json.dumps(self.api.get("/api/state")[1])
        self.assertNotIn(KEY, raw, "a key never comes back")
        self.assertTrue([p for p in self.api.get("/api/state")[1]["profiles"] if p["id"] == "glm"][0]["ready"])
        st, v = self.api.post("/api/models/options", {"vision": "glm", "default_effort": "high"})
        self.assertEqual((st, v["error"]["code"]), (400, "not_vision"), "GLM can not be the vision model")
        st, v = self.api.post("/api/models/options", {"vision": "qwen-vl", "default_effort": "high"})
        self.assertEqual((v["vision"], v["default_effort"]), ("qwen-vl", "high"))
        s = self.api.get("/api/state")[1]
        self.assertEqual((s["vision"], s["default_effort"], s["efforts"][0]), ("qwen-vl", "high", "low"))
        st, v = self.api.post("/api/models/key", {"provider": "anonrouter", "key": "no spaces allowed"})
        self.assertEqual((st, v["error"]["code"]), (400, "bad_key"))
        st, v = self.api.post("/api/models/catalog", {"provider": "anonrouter"})
        self.assertEqual((st, v["error"]["code"]), (503, "gateway_down"))

    def test_catalog_and_test_go_through_the_gateways_management_interface(self):
        self.admin = FakeAdmin(self.env.cfg.gateway_admin_file())
        st, v = self.api.get("/api/models")
        self.assertEqual((st, v["gateway"]), (200, "ok"))
        self.assertEqual(v["providers"][0]["host"], "api.example")
        st, v = self.api.post("/api/models/catalog", {"provider": "anonrouter"})
        self.assertEqual((st, v["models"][0]["id"]), (200, "z-ai/glm-5.3-flash-uncensored"))
        st, v = self.api.post("/api/models/test", {"provider": "anonrouter"})
        self.assertTrue(v["ok"])
        self.assertIn(("POST", "/_cc/test", {"provider": "anonrouter"}), self.admin.calls)
        self.admin.token = "changed"                                   # an old / other gateway: the token does not fit
        st, v = self.api.post("/api/models/catalog", {"provider": "anonrouter"})
        self.assertEqual((st, v["error"]["code"]), (503, "gateway_old"))

    def test_new_conversations_start_with_the_default_effort_and_can_change_it(self):
        self.api.post("/api/models/options", {"default_effort": "low"})
        st, snap = self.api.post("/api/sessions", {})
        self.assertEqual((st, snap["effort"]), (201, "low"))
        sid = snap["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        s = self.env.manager.get(sid)
        self.assertIn("--effort", s._argv(False))
        sse = self.env.sse(sid)
        st, r = self.api.post("/api/sessions/%s/effort" % sid, {"effort": "max"})
        self.assertEqual((st, r["effort"]), (200, "max"))
        sse.read_until(is_("effort", effort="max"))
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[effort]]", "client_id": "00000000-0000-4000-8000-000000000001"})
        sse.read_until(lambda e: e["type"] == "text" and e.get("text") == "effort: max", 15)
        st, r = self.api.post("/api/sessions/%s/effort" % sid, {"effort": "turbo"})
        self.assertEqual((st, r["error"]["code"]), (400, "bad_effort"))
        st, snap = self.api.post("/api/sessions", {"effort": "xhigh"})
        self.assertEqual(snap["effort"], "xhigh")

    def test_thinking_off_for_a_model_that_can_and_refused_otherwise(self):
        """DESIGN 9s: "不思考" = set_max_thinking_tokens 0 (PROTOCOL.md 25), before any message at launch; back on with a level."""
        self.env.write_profiles({"default": "ds", "profiles": {
            "ds": {"name": "DeepSeek", "upstream": "default", "model": "deepseek-v4.1-flash"},
            "normal": {"name": "普通模型", "upstream": "default", "model": "m1"}}})
        self.env.manager.reload_profiles(force=True)
        st, snap = self.api.post("/api/sessions", {"profile": "ds", "effort": "off"})
        self.assertEqual((st, snap["effort"]), (201, "off"), snap)
        sid = snap["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 15))
        self.assertNotIn("--effort", self.env.manager.get(sid)._argv(False))
        sse = self.env.sse(sid)
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[effort]]", "client_id": "00000000-0000-4000-8000-000000000011"})
        sse.read_until(lambda e: e["type"] == "text" and "thinking: off" in (e.get("text") or ""), 15)
        sse.read_until(is_("done"), 15)
        st, r = self.api.post("/api/sessions/%s/effort" % sid, {"effort": "high"})
        self.assertEqual((st, r["effort"]), (200, "high"))
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[effort]]", "client_id": "00000000-0000-4000-8000-000000000012"})
        sse.read_until(lambda e: e["type"] == "text" and e.get("text") == "effort: high", 15)
        sse.read_until(is_("done"), 15)
        st, r = self.api.post("/api/sessions/%s/effort" % sid, {"effort": "off"})
        self.assertEqual((st, r["effort"]), (200, "off"))
        st, snap2 = self.api.post("/api/sessions", {"profile": "normal"})
        sid2 = snap2["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid2)[1]["state"] == "idle", 15))
        st, r = self.api.post("/api/sessions/%s/effort" % sid2, {"effort": "off"})
        self.assertEqual((st, r["error"]["code"]), (400, "bad_effort"))
        p = {x["id"]: x for x in self.api.get("/api/state")[1]["profiles"]}
        self.assertEqual((p["ds"]["effort"], p["ds"]["thinking_off"], p["ds"]["effort_map"]),
                         (["low", "high", "max"], True, {"medium": "high", "xhigh": "max"}))
        self.assertEqual((p["normal"]["effort"], p["normal"]["thinking_off"]), ([], False))

    def test_an_answer_from_the_vision_model_gets_a_note(self):
        st, snap = self.api.post("/api/sessions", {})
        sid = snap["id"]
        sse = self.env.sse(sid)
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[via: chat]]", "client_id": "00000000-0000-4000-8000-000000000002"})
        ev = sse.read_until(is_("via", profile="chat"), 15)
        self.assertEqual(ev["name"], "聊天专用")
        sse.read_until(is_("done"), 15)
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[via: someone-else]]", "client_id": "00000000-0000-4000-8000-000000000003"})
        sse.read_until(is_("done"), 15)
        self.assertEqual(len([e for e in sse.events if e["type"] == "via"]), 1, "an unknown name gets no note")


PNG1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
THUMB = "data:image/png;base64," + PNG1


class Images(unittest.TestCase):
    """G7: pictures pasted into the box go to the engine as image blocks before the text; the bubble gets the thumbnails."""

    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api

    def tearDown(self):
        self.env.close()

    def test_pictures_reach_the_engine_and_the_bubble(self):
        st, snap = self.api.post("/api/sessions", {})
        sid = snap["id"]
        sse = self.env.sse(sid)
        imgs = [{"media_type": "image/png", "data": PNG1, "thumb": THUMB}, {"media_type": "image/jpeg", "data": PNG1}]
        st, r = self.api.post("/api/sessions/%s/message" % sid,
                              {"text": "[[images]] what is this", "client_id": "00000000-0000-4000-8000-0000000000a1", "images": imgs})
        self.assertEqual(st, 202, r)
        ev = sse.read_until(is_("user"), 15)
        self.assertEqual(ev["images"], [THUMB, None], "the thumbnails the page made; none for the second")
        sse.read_until(lambda e: e["type"] == "text" and e.get("text") == "images: 2", 15)
        sse.read_until(is_("done"), 15)
        # only pictures, no text: still a message
        st, r = self.api.post("/api/sessions/%s/message" % sid,
                              {"text": "", "client_id": "00000000-0000-4000-8000-0000000000a2", "images": imgs[:1]})
        self.assertEqual(st, 202, r)
        ev = sse.read_until(lambda e: e["type"] == "user" and e.get("uuid") == "00000000-0000-4000-8000-0000000000a2", 15)
        self.assertEqual((ev["text"], len(ev["images"])), ("", 1))

    def test_bad_pictures_are_refused(self):
        st, snap = self.api.post("/api/sessions", {})
        sid = snap["id"]
        url = "/api/sessions/%s/message" % sid
        cases = [
            ([{"media_type": "image/bmp", "data": PNG1}], "bad_image"),
            ([{"media_type": "image/png", "data": "not base64!"}], "bad_image"),
            ([{"media_type": "image/png", "data": "A" * (5 * 1024 * 1024 * 4 // 3 + 8)}], "bad_image"),
            ([{"media_type": "image/png", "data": PNG1}] * 9, "bad_images"),
        ]
        for i, (imgs, code) in enumerate(cases):
            st, r = self.api.post(url, {"text": "x", "client_id": "00000000-0000-4000-8000-0000000000b%d" % i, "images": imgs})
            self.assertEqual(r["error"]["code"], code, (i, st, r))
        st, r = self.api.post(url, {"text": "", "client_id": "00000000-0000-4000-8000-0000000000c1"})
        self.assertEqual(r["error"]["code"], "empty", "no text and no picture is still empty")
        st, r = self.api.post(url, {"text": "x" * (2 * 1024 * 1024)})
        self.assertEqual(r["error"]["code"], "too_long", "a big body is fine for a message; the text limit still holds")

    def test_history_keeps_picture_only_messages(self):
        from ccgui.history import _convert_line, classify_user
        d = {"type": "user", "message": {"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG1}}]}}
        self.assertEqual(classify_user(d), ("prompt", ""))
        self.assertEqual(_convert_line(None, d), [{"type": "user", "text": "", "images": [None]}])
        d["message"]["content"].append({"type": "text", "text": "look"})
        self.assertEqual(_convert_line(None, d), [{"type": "user", "text": "look", "images": [None]}])
        self.assertEqual(classify_user({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "  "}]}})[0], "hidden")


class TranslatorVia(unittest.TestCase):
    def test_one_note_per_message_and_only_for_other_known_profiles(self):
        t = Translator()
        t.expect_model, t.namer = "normal", {"glm": "GLM-5.3 Flash"}.get
        msg = lambda model, mid="m1": {"type": "assistant", "message": {"id": mid, "model": model, "content": [{"type": "text", "text": "x"}]}}
        self.assertEqual([e["type"] for e in t.feed(msg("glm"))][:1], ["via"])
        self.assertNotIn("via", [e["type"] for e in t.feed(msg("glm"))], "the same message again: no second note")
        self.assertNotIn("via", [e["type"] for e in t.feed(msg("normal", "m2"))])
        self.assertNotIn("via", [e["type"] for e in t.feed(msg("whoever", "m3"))])


if __name__ == "__main__":
    unittest.main()
