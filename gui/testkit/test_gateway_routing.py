"""Gateway routing tests (offline): profile id -> upstream + model, key isolation, fail-closed on anything unknown.

    python -I -X utf8 -m unittest test_gateway_routing -v        (run from gui\\testkit)

Two FakeUpstream servers stand in for two providers (each insists on its own key). The REAL gateway.py runs as a subprocess.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fake_upstream import FakeUpstream  # noqa: E402
from harness import GATEWAY, RUN, free_port, kill_tree, spawn_kw  # noqa: E402

TOKEN = "tok-local-test"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Gw:
    def __init__(self, env_lines, profiles):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="gwtest-", dir=RUN)
        self.port = free_port()
        self.env = os.path.join(self.dir, "endpoint.env")
        self.profiles_path = os.path.join(self.dir, "profiles.json")
        with open(self.env, "w", encoding="utf-8") as f:
            f.write("AUTH_TOKEN=%s\n%s\n" % (TOKEN, "\n".join(env_lines)))
        if profiles is not None:
            self.write_profiles(profiles)
        self.proc = subprocess.Popen([sys.executable, "-I", "-X", "utf8", GATEWAY, "--port", str(self.port), "--env", self.env,
                                      "--log", os.path.join(self.dir, "gw.log")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     env=dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1"), **spawn_kw())
        for _ in range(60):
            try:
                self.get("/")
                return
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("gateway did not start")

    def write_profiles(self, doc):
        with open(self.profiles_path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1)

    def get(self, path, token=TOKEN):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), headers={"x-api-key": token} if token else {})
        with OPENER.open(req, timeout=10) as r:
            return json.loads(r.read())

    def post(self, model, stream=False, token=TOKEN, text="hi"):
        body = {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": text}], "stream": stream}
        req = urllib.request.Request("http://127.0.0.1:%d/v1/messages" % self.port, data=json.dumps(body).encode(),
                                     headers={"content-type": "application/json", "x-api-key": token or ""}, method="POST")
        try:
            with OPENER.open(req, timeout=20) as r:
                raw = r.read().decode("utf-8")
                if not stream:
                    return r.status, json.loads(raw)
                text_out = ""
                for line in raw.splitlines():
                    if line.startswith("data:"):
                        d = json.loads(line[5:])
                        if d.get("type") == "content_block_delta" and d["delta"].get("type") == "text_delta":
                            text_out += d["delta"]["text"]
                return r.status, {"content": [{"type": "text", "text": text_out}]}
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def stop(self):
        kill_tree(self.proc.pid)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        if self.proc.stdout:
            self.proc.stdout.close()
        shutil.rmtree(self.dir, ignore_errors=True)


def text_of(msg):
    return "".join(b.get("text", "") for b in msg.get("content", []))


class RoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.A = FakeUpstream(0, name="A", expect_key="keyA").start()
        cls.B = FakeUpstream(0, name="B", expect_key="keyB").start()
        cls.gw = Gw([
            "OPENAI_BASE_URL=%s" % cls.A.base_url, "OPENAI_API_KEY=keyA", "OPENAI_MODEL=a-model",
            "MODEL=legacy-main", "SMALL_MODEL=legacy-small",             # what the launcher feeds an engine started the old way
            "UPSTREAM_ALT_BASE_URL=%s" % cls.B.base_url, "UPSTREAM_ALT_API_KEY=keyB", "UPSTREAM_ALT_MODEL=b-model",
            "UPSTREAM_EVIL_BASE_URL=https://api.anthropic.com/v1", "UPSTREAM_EVIL_API_KEY=keyE",
            "UPSTREAM_PLAIN_BASE_URL=http://example.com/v1", "UPSTREAM_PLAIN_API_KEY=keyP",
        ], {"default": "normal", "profiles": {
            "normal": {"label": "Normal", "upstream": "default", "model": "a-real"},
            "uncensored": {"label": "Uncensored", "upstream": "alt", "model": "b-real", "uncensored": True},
            "evil": {"upstream": "evil", "model": "x"},
            "plain": {"upstream": "plain", "model": "x"},
            "ghost": {"upstream": "nope", "model": "x"},
        }})

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls.A.stop()
        cls.B.stop()

    def setUp(self):
        self.A.reset()
        self.B.reset()

    def test_routes_by_profile_and_model(self):
        s, m = self.gw.post("normal")
        self.assertEqual(s, 200)
        self.assertIn("upstream=A model=a-real", text_of(m))
        s, m = self.gw.post("uncensored")
        self.assertEqual(s, 200)
        self.assertIn("upstream=B model=b-real", text_of(m))

    def test_each_key_only_goes_to_its_own_upstream(self):
        self.gw.post("normal")
        self.gw.post("uncensored")
        self.gw.post("normal")
        self.assertEqual({r["auth"] for r in self.A.requests}, {"Bearer keyA"})
        self.assertEqual({r["auth"] for r in self.B.requests}, {"Bearer keyB"})
        self.assertEqual((len(self.A.requests), len(self.B.requests)), (2, 1))

    def test_streaming_routes_too(self):
        s, m = self.gw.post("uncensored", stream=True)
        self.assertEqual(s, 200)
        self.assertIn("upstream=B", text_of(m))

    def test_unknown_names_are_refused_not_guessed(self):
        for name in ("claude-3-5-haiku-20241022", "sonnet", "", "NORMAL", "normal "):
            s, m = self.gw.post(name)
            self.assertEqual(s, 404, name)
            self.assertEqual(m["error"]["type"], "not_found_error")
        self.assertEqual((len(self.A.requests), len(self.B.requests)), (0, 0))

    def test_engine_started_the_old_way_maps_to_the_default_profile(self):
        for name in ("a-model", "legacy-main", "legacy-small"):    # OPENAI_MODEL, MODEL, SMALL_MODEL of endpoint.env
            s, m = self.gw.post(name)
            self.assertEqual(s, 200, name)
            self.assertIn("upstream=A model=a-real", text_of(m))
        self.assertEqual(self.gw.post("legacy-other")[0], 404)      # only those three names, nothing "similar"

    def test_anthropic_host_plain_http_and_missing_upstream_are_disabled(self):
        for name in ("evil", "plain", "ghost"):
            s, _ = self.gw.post(name)
            self.assertEqual(s, 404, name)
        self.assertEqual((len(self.A.requests), len(self.B.requests)), (0, 0))

    def test_models_endpoint_lists_only_valid_profiles(self):
        ids = [x["id"] for x in self.gw.get("/v1/models")["data"]]
        self.assertEqual(ids, ["normal", "uncensored"])

    def test_local_token_is_required(self):
        self.assertEqual(self.gw.post("normal", token="")[0], 401)
        self.assertEqual(self.gw.post("normal", token="wrong")[0], 401)
        self.assertEqual((len(self.A.requests), len(self.B.requests)), (0, 0))

    def test_profiles_reload_without_restart(self):
        self.assertEqual(self.gw.post("extra")[0], 404)
        with open(self.gw.profiles_path, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["profiles"]["extra"] = {"upstream": "alt", "model": "b-extra"}
        self.gw.write_profiles(doc)
        s, m = self.gw.post("extra")
        self.assertEqual(s, 200)
        self.assertIn("upstream=B model=b-extra", text_of(m))
        del doc["profiles"]["extra"]
        self.gw.write_profiles(doc)
        self.assertEqual(self.gw.post("extra")[0], 404)

    def test_log_has_no_keys_or_bodies(self):
        self.gw.post("uncensored", text="secret-sounding-prompt-text")
        with open(os.path.join(self.gw.dir, "gw.log"), encoding="utf-8") as fh:
            log = fh.read()
        for needle in ("keyA", "keyB", "keyE", "secret-sounding-prompt-text"):
            self.assertNotIn(needle, log)
        self.assertIn("profile=uncensored", log)


class LegacyAndAltOnlyTests(unittest.TestCase):
    def test_no_profiles_file_keeps_the_old_single_upstream_behaviour(self):
        A = FakeUpstream(0, name="A", expect_key="keyA").start()
        gw = Gw(["OPENAI_BASE_URL=%s" % A.base_url, "OPENAI_API_KEY=keyA", "OPENAI_MODEL=a-model"], None)
        try:
            for name in ("anything", "claude-sonnet-4", "a-model"):
                s, m = gw.post(name)
                self.assertEqual(s, 200, name)
                self.assertIn("upstream=A model=a-model", text_of(m))
        finally:
            gw.stop()
            A.stop()

    def test_default_upstream_is_optional_when_profiles_use_another_one(self):
        B = FakeUpstream(0, name="B", expect_key="keyB").start()
        gw = Gw(["UPSTREAM_ALT_BASE_URL=%s" % B.base_url, "UPSTREAM_ALT_API_KEY=keyB"],
                {"default": "u", "profiles": {"u": {"upstream": "alt", "model": "b-real"}}})
        try:
            s, m = gw.post("u")
            self.assertEqual(s, 200)
            self.assertIn("upstream=B model=b-real", text_of(m))
        finally:
            gw.stop()
            B.stop()

    def test_refuses_to_start_without_any_usable_upstream(self):
        d = tempfile.mkdtemp(prefix="gwtest-", dir=RUN)
        try:
            env = os.path.join(d, "endpoint.env")
            with open(env, "w", encoding="utf-8") as fh:
                fh.write("AUTH_TOKEN=t\nOPENAI_BASE_URL=https://api.anthropic.com/v1\nOPENAI_API_KEY=k\nOPENAI_MODEL=m\n")
            r = subprocess.run([sys.executable, "-I", "-X", "utf8", GATEWAY, "--port", str(free_port()), "--env", env,
                                "--log", os.path.join(d, "l.log")], capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 2)
            self.assertIn("no usable upstream", r.stdout)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Startup(unittest.TestCase):
    def test_binding_does_not_look_up_a_host_name(self):
        sys.path.insert(0, os.path.dirname(GATEWAY))
        import gateway
        with mock.patch("socket.getfqdn", side_effect=AssertionError("looked up a host name")):
            gateway.Server(("127.0.0.1", 0), gateway.Handler).server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
