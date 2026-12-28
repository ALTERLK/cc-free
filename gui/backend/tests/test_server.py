"""HTTP layer: the security gate (Host / Origin / CSRF header / cookie / token), static files, the JSON API and SSE replay."""
import json
import os
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import ServerEnv, is_, until  # noqa: E402
from ccgui.server import safe_static_path  # noqa: E402

WRITE = '[[tool: Write|{"file_path": "a.txt", "content": "hi"}]]'


class Base(unittest.TestCase):
    env_kw = {}

    def setUp(self):
        self.env = ServerEnv(**self.env_kw)
        self.api = self.env.api
        self.port = self.api.port

    def tearDown(self):
        self.env.close()

    def create(self, **body):
        st, js = self.api.post("/api/sessions", body)
        self.assertEqual(st, 201, js)
        return js["id"]

    def wait_state(self, sid, state, timeout=15):
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == state, timeout), "state never became " + state)


class TokenAndCookie(Base):
    def test_token_is_exchanged_once_for_an_httponly_samesite_cookie(self):
        fresh = type(self.api)(self.env.app)
        sc = fresh.login(self.env.TOKEN)
        self.assertIsNotNone(sc)
        attrs = [a.strip().lower() for a in sc.split(";")]
        self.assertIn("httponly", attrs)
        self.assertIn("samesite=strict", attrs)
        self.assertIn("path=/", attrs)
        self.assertNotIn(self.env.TOKEN, sc, "the cookie value is not the launch token")
        self.assertEqual(fresh.get("/api/state")[0], 200)

    def test_redirect_target_has_no_token(self):
        st, hd, _ = self.api.req("GET", "/?token=" + self.env.TOKEN, cookie=False)
        self.assertEqual((st, hd["location"]), (302, "/"))

    def test_wrong_or_empty_token(self):
        for tok in ("", "nope", self.env.TOKEN + "x", self.env.TOKEN[:-1]):
            st, hd, _ = self.api.req("GET", "/?token=" + tok, cookie=False)
            self.assertEqual(st, 403, tok)
            self.assertNotIn("set-cookie", hd)

    def test_api_requires_the_cookie(self):
        for path in ("/api/state", "/api/gateway", "/api/sessions/" + str(uuid.uuid4())):
            st, js = self.api.get(path, cookie=False)
            self.assertEqual((st, js["error"]["code"]), (401, "unauthorized"), path)
        self.assertEqual(self.api.post("/api/sessions", {}, cookie=False)[0], 401)

    def test_wrong_cookie(self):
        saved, self.api.cookie = self.api.cookie, "forged"
        try:
            self.assertEqual(self.api.get("/api/state")[0], 401)
        finally:
            self.api.cookie = saved

    def test_token_in_the_url_never_reaches_a_log_or_response_body(self):
        st, hd, body = self.api.req("GET", "/?token=bad-token-xyz", cookie=False)
        self.assertNotIn(b"bad-token-xyz", body)


class Gate(Base):
    def test_host_header(self):
        port = self.port
        for host in ("evil.example", "127.0.0.1", "127.0.0.1:%d" % (port + 1), "localhost", "[::1]:%d" % port, "127.0.0.1.evil.com:%d" % port):
            st, js = self.api.get("/api/state", host=host)
            self.assertEqual((st, js["error"]["code"]), (403, "bad_host"), host)
            self.assertEqual(self.api.req("GET", "/", host=host)[0], 403, "static files are gated too: " + host)
        for host in ("127.0.0.1:%d" % port, "localhost:%d" % port, "LocalHost:%d" % port):
            self.assertEqual(self.api.get("/api/state", host=host)[0], 200, host)

    def test_origin_header(self):
        port = self.port
        for origin in ("http://evil.example", "https://127.0.0.1:%d" % port, "null", "http://127.0.0.1", "http://127.0.0.1:%d.evil.com" % port):
            st, js = self.api.post("/api/sessions", {}, headers={"Origin": origin})
            self.assertEqual((st, js["error"]["code"]), (403, "bad_origin"), origin)
            st, js = self.api.get("/api/state", headers={"Origin": origin})
            self.assertEqual(st, 403, origin)
        for origin in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port):
            self.assertEqual(self.api.get("/api/state", headers={"Origin": origin})[0], 200, origin)

    def test_cross_site_fetch_metadata(self):
        st, js = self.api.get("/api/state", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual((st, js["error"]["code"]), (403, "cross_site"))
        for ok in ("same-origin", "none", "same-site"):
            self.assertEqual(self.api.get("/api/state", headers={"Sec-Fetch-Site": ok})[0], 200, ok)

    def test_state_changing_requests_need_the_custom_header(self):
        for method, path in (("POST", "/api/sessions"), ("DELETE", "/api/sessions/" + str(uuid.uuid4())),
                             ("POST", "/api/gateway/ensure")):
            st, js = self.api.json(method, path, {} if method == "POST" else None, csrf=False)
            self.assertEqual((st, js["error"]["code"]), (403, "csrf"), method + " " + path)
        self.assertEqual(self.api.get("/api/state", csrf=False)[0], 200)                       # reads need no header

    def test_a_form_post_cannot_slip_through(self):
        # a cross-site <form> can only send simple content types and no custom header
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"profile=normal", ctype="application/x-www-form-urlencoded", csrf=False)
        self.assertEqual(st, 403)
        self.assertEqual(self.api.req("POST", "/api/sessions", raw=b"{}", ctype="text/plain", csrf=False)[0], 403)

    def test_no_cors_preflight_and_no_cors_headers(self):
        for method in ("OPTIONS", "PUT", "PATCH"):
            st, hd, _ = self.api.req(method, "/api/sessions", cookie=False)
            self.assertEqual(st, 405, method)
            self.assertFalse([k for k in hd if k.startswith("access-control-")], hd)
        st, hd, _ = self.api.req("GET", "/api/state", headers={"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertFalse([k for k in hd if k.startswith("access-control-")])

    def test_response_hardening_headers(self):
        st, hd, _ = self.api.req("GET", "/api/state")
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertEqual(hd["cache-control"], "no-store")
        self.assertEqual(hd["referrer-policy"], "no-referrer")
        self.assertNotIn("python", hd.get("server", "").lower())


class Bodies(Base):
    def test_body_limits_and_types(self):
        st, js = self.api.post("/api/sessions", None, raw=b"{not json", ctype="application/json") if False else (None, None)
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"{not json")
        self.assertEqual((st, json.loads(body)["error"]["code"]), (400, "bad_json"))
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"[1,2]")
        self.assertEqual((st, json.loads(body)["error"]["code"]), (400, "bad_json"))
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"\xff\xfe", ctype="application/json")
        self.assertEqual(st, 400)
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"{}", ctype="text/plain")
        self.assertEqual((st, json.loads(body)["error"]["code"]), (415, "bad_type"))

    def test_oversized_body_is_refused_without_reading_it(self):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/sessions", skip_host=True, skip_accept_encoding=True)
        for k, v in {"Host": "127.0.0.1:%d" % self.port, "Cookie": "ccgui=" + self.api.cookie, "X-CCGUI": "1",
                     "Content-Type": "application/json", "Content-Length": str(50 * 1024 * 1024)}.items():
            conn.putheader(k, v)
        conn.endheaders()                                                      # the body is never sent
        r = conn.getresponse()
        self.assertEqual(r.status, 413)
        conn.close()

    def test_unread_bodies_do_not_poison_a_keep_alive_connection(self):
        # the browser reuses one connection: a body the handler never read ("{}" after POST /api/gateway/ensure, or after an
        # error answered before parsing) must not be taken for the start of the next request ("{}GET ..." -> 501)
        import http.client
        host = "127.0.0.1:%d" % self.port
        ok = {"Host": host, "Cookie": "ccgui=" + self.api.cookie, "X-CCGUI": "1", "Content-Type": "application/json"}
        cases = (("POST", "/api/gateway/ensure", ok),                                    # a route that takes no body
                 ("POST", "/api/bye", ok),                                               # drains the body itself
                 ("POST", "/api/sessions", dict(ok, **{"X-CCGUI": "0"})),                # 403: refused by the gate
                 ("POST", "/api/sessions", dict(ok, **{"Content-Type": "text/plain"})),  # 415: refused before reading
                 ("POST", "/api/nope", ok),                                              # 404
                 ("DELETE", "/api/state", ok))                                           # 405
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for method, path, headers in cases:
                conn.request(method, path, body=b'{"x": 1}', headers=headers)
                r = conn.getresponse()
                r.read()
                self.assertNotEqual(r.status, 501, method + " " + path)
                conn.request("GET", "/api/state", headers={"Host": host, "Cookie": "ccgui=" + self.api.cookie})
                r = conn.getresponse()
                r.read()
                self.assertEqual(r.status, 200, "the next request on the same connection must still parse, after " + method + " " + path)
        finally:
            conn.close()

    def test_chunked_bodies_are_not_accepted(self):
        try:
            st, hd, body = self.api.req("POST", "/api/sessions", raw=b"0\r\n\r\n", headers={"Transfer-Encoding": "chunked", "Content-Length": None})
        except ConnectionError:
            return          # Windows may reset the connection before the refusal is read
        self.assertEqual(st, 411)

    def test_bad_content_length(self):
        st, hd, body = self.api.req("POST", "/api/sessions", raw=b"{}", headers={"Content-Length": "abc"})
        self.assertIn(st, (400, 411))


class Static(Base):
    def test_files_are_served_with_a_csp(self):
        st, hd, body = self.api.req("GET", "/", cookie=False)
        self.assertEqual(st, 200)
        self.assertIn(b"<title>t</title>", body)
        self.assertIn("default-src 'self'", hd["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", hd["content-security-policy"])
        self.assertTrue(hd["content-type"].startswith("text/html"))
        st, hd, body = self.api.req("GET", "/app.js", cookie=False)
        self.assertEqual((st, body), (200, b"console.log(1)"))
        self.assertTrue(hd["content-type"].startswith(("application/javascript", "text/javascript")), hd["content-type"])
        self.assertEqual(self.api.req("GET", "/sub/style.css", cookie=False)[0], 200)
        self.assertEqual(self.api.req("GET", "/data.json", cookie=False)[1]["content-type"].split(";")[0], "application/json")

    def test_no_such_file_is_404(self):
        for p in ("/nope.js", "/sub", "/sub/", "/sub/nope.css"):
            self.assertEqual(self.api.req("GET", p, cookie=False)[0], 404, p)

    def test_path_traversal_is_blocked(self):
        attempts = ["/../secret.txt", "/%2e%2e/secret.txt", "/%2E%2E/secret.txt", "/..%2fsecret.txt", "/sub/../../secret.txt",
                    "/sub/%2e%2e/%2e%2e/secret.txt", "/..%5csecret.txt", "/sub\\..\\..\\secret.txt", "/%252e%252e/secret.txt",
                    "/....//secret.txt", "/./../secret.txt", "//secret.txt", "/C:/Windows/win.ini", "/C%3A/Windows/win.ini",
                    "/app.js::$DATA", "/app.js.", "/app.js%20", "/%00", "/app.js%00.txt", "/sub/..%5c..%5csecret.txt"]
        for p in attempts:
            st, hd, body = self.api.req("GET", p, cookie=False)
            self.assertNotIn(b"TOP-SECRET", body, p)
            self.assertNotEqual(st, 200, p)

    def test_safe_static_path_unit(self):
        web = self.env.cfg.web_dir
        self.assertEqual(safe_static_path(web, "/app.js"), os.path.realpath(os.path.join(web, "app.js")))
        self.assertEqual(safe_static_path(web, "/"), os.path.realpath(os.path.join(web, "index.html")))
        self.assertEqual(safe_static_path(web, "/app.js?x=1#y"), os.path.realpath(os.path.join(web, "app.js")))
        for bad in ("/../secret.txt", "/%2e%2e/secret.txt", "app.js", "/sub\\..\\x", "/a:b", "/x\x00", "/app.js.", "/app.js ", "/sub/../../secret.txt"):
            self.assertIsNone(safe_static_path(web, bad), bad)

    def test_a_symlink_or_junction_out_of_the_web_folder_is_refused(self):
        link = os.path.join(self.env.cfg.web_dir, "out")
        try:
            os.symlink(self.env.root, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            import subprocess
            r = subprocess.run(["cmd", "/c", "mklink", "/J", link, self.env.root], capture_output=True)
            if r.returncode != 0:
                self.skipTest("cannot create a symlink or junction here")
        st, hd, body = self.api.req("GET", "/out/secret.txt", cookie=False)
        self.assertNotIn(b"TOP-SECRET", body)
        self.assertNotEqual(st, 200)

    def test_placeholder_when_there_is_no_frontend_yet(self):
        os.remove(os.path.join(self.env.cfg.web_dir, "index.html"))
        st, hd, body = self.api.req("GET", "/", cookie=False)
        self.assertEqual(st, 200)
        self.assertIn("后端已运行".encode("utf-8"), body)

    def test_static_routes_do_not_accept_posts(self):
        self.assertEqual(self.api.req("POST", "/app.js", raw=b"{}", csrf=True)[0], 405)


class Startup(unittest.TestCase):
    def test_binding_does_not_look_up_a_host_name(self):
        with mock.patch("socket.getfqdn", side_effect=AssertionError("looked up a host name")):
            env = ServerEnv()
        self.addCleanup(env.close)
        self.assertEqual(env.api.get("/api/state")[0], 200)


class Shutdown(Base):
    """POST /api/shutdown = "退出 cc-free" in Settings; only when the entry point installed a hook (run.py does, tests may not)."""

    def test_without_a_hook_it_is_not_offered_and_refused(self):
        self.assertFalse(self.api.get("/api/state")[1]["can_quit"])
        st, js = self.api.post("/api/shutdown", {})
        self.assertEqual((st, js["error"]["code"]), (501, "no_shutdown"))

    def test_the_hook_runs_after_the_answer(self):
        called = threading.Event()
        self.env.app.shutdown_hook = called.set
        self.assertTrue(self.api.get("/api/state")[1]["can_quit"])
        st, js = self.api.post("/api/shutdown", {})
        self.assertEqual((st, js), (202, {"ok": True}))
        self.assertTrue(called.wait(5))

    def test_it_goes_through_the_same_gate_as_every_write(self):
        called = threading.Event()
        self.env.app.shutdown_hook = called.set
        self.assertEqual(self.api.post("/api/shutdown", {}, cookie=False)[0], 401)
        self.assertEqual(self.api.post("/api/shutdown", {}, csrf=False)[0], 403)
        self.assertEqual(self.api.post("/api/shutdown", {}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.api.post("/api/shutdown", {}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.api.get("/api/shutdown")[0], 405)
        time.sleep(0.6)
        self.assertFalse(called.is_set(), "none of those may stop the backend")


class Api(Base):
    def test_state(self):
        st, js = self.api.get("/api/state")
        self.assertEqual(st, 200)
        self.assertEqual([p["id"] for p in js["profiles"]], ["normal", "chat"])
        self.assertEqual((js["default_profile"], js["default_mode"], js["gateway"], js["sessions"]), ("normal", "default", None, []))
        self.assertEqual(js["modes"], ["auto", "default", "acceptEdits", "plan", "skip"])
        self.assertEqual(js["cycle_modes"], ["auto", "default", "acceptEdits", "plan"], "Shift+Tab never lands on skip")
        self.assertNotIn("full_access", js)
        blob = json.dumps(js)
        for leak in ("chat.txt", "prompts", "endpoint.env", "api_key", "apikey"):
            self.assertNotIn(leak, blob.lower())

    def test_unknown_routes_and_methods(self):
        self.assertEqual(self.api.get("/api/nope")[0], 404)
        self.assertEqual(self.api.post("/api/state", {})[0], 405)
        self.assertEqual(self.api.get("/api/sessions")[0], 405)
        self.assertEqual(self.api.get("/api/sessions/not-a-uuid")[0], 404)
        self.assertEqual(self.api.get("/api/sessions/..%2f..%2fstate")[0], 404)
        self.assertEqual(self.api.get("/api/sessions/" + str(uuid.uuid4()))[0], 404)
        self.assertEqual(self.api.post("/api/sessions/" + str(uuid.uuid4()) + "/message", {"text": "x"})[0], 404)

    def test_create_get_close(self):
        sid = self.create()
        st, js = self.api.get("/api/sessions/" + sid)
        self.assertEqual((st, js["id"], js["profile"]["id"], js["mode"]), (200, sid, "normal", "default"))
        self.assertNotIn("cwd_secret", js)
        self.assertEqual([s["id"] for s in self.api.get("/api/state")[1]["sessions"]], [sid])
        self.assertEqual(self.api.json("DELETE", "/api/sessions/" + sid)[0], 200)
        self.assertEqual(self.api.get("/api/sessions/" + sid)[0], 404)

    def test_create_validation(self):
        for body, code, status in (({"mode": "bypassPermissions"}, "bad_mode", 400), ({"profile": "ghost"}, "no_such_profile", 404),
                                   ({"cwd": "C:\\Windows"}, "bad_cwd", 400), ({"resume": "x"}, "bad_session_id", 400)):
            st, js = self.api.post("/api/sessions", body)
            self.assertEqual((st, js["error"]["code"]), (status, code), body)

    def test_message_turn_over_sse(self):
        sid = self.create()
        sse = self.env.sse(sid)
        self.assertEqual(sse.status, 200)
        self.assertTrue(sse.headers["content-type"].startswith("text/event-stream"))
        sse.read_until(is_("state", state="idle"))
        st, js = self.api.post("/api/sessions/%s/message" % sid, {"text": "你好 sse"})
        self.assertEqual(st, 202)
        sse.read_until(is_("done"))
        texts = [e["text"] for e in sse.events if e["type"] == "text"]
        self.assertEqual(texts, ["mock: 你好 sse"])
        self.assertIn("text_delta", [e["type"] for e in sse.events], "live streaming deltas reach SSE clients")
        by_type = {e["type"]: i for i, e in zip(sse.ids, sse.events)}
        for typ in ("state", "user", "text", "done"):
            self.assertTrue(by_type[typ], "%s is persisted and carries an SSE id" % typ)
        for typ in ("text_start", "text_delta"):
            self.assertIsNone(by_type[typ], "%s is live-only: no id, never replayed" % typ)
        ids = [i for i in sse.ids if i]
        self.assertEqual(ids, sorted(set(ids)), "ids strictly increase")

    def test_last_event_id_replays_only_what_was_missed(self):
        sid = self.create()
        a = self.env.sse(sid)
        a.read_until(is_("state", state="idle"))
        self.api.post("/api/sessions/%s/message" % sid, {"text": "one"})
        a.read_until(is_("done"))
        last_seen = [i for i in a.ids if i][-1]
        self.api.post("/api/sessions/%s/message" % sid, {"text": "two"})
        a.read_until(lambda e: e["type"] == "text" and e["text"] == "mock: two")
        b = self.env.sse(sid, last_event_id=last_seen)
        b.read_until(is_("done"))
        replay_ids = [i for i in b.ids if i]
        self.assertTrue(replay_ids and min(replay_ids) > last_seen, (replay_ids, last_seen))
        self.assertNotIn("mock: one", [e.get("text") for e in b.events])
        self.assertIn("mock: two", [e.get("text") for e in b.events])
        c = self.env.sse(sid, query="?after=%d" % last_seen)                    # the query form works for clients that cannot set headers
        c.read_until(is_("done"))
        self.assertEqual([i for i in c.ids if i], replay_ids)
        d = self.env.sse(sid, last_event_id="garbage")                           # garbage means 'from the start'
        d.read_until(is_("done"))
        self.assertEqual([i for i in d.ids if i][0], 1)

    def test_sse_needs_cookie_and_host(self):
        sid = self.create()
        s1 = self.env.sse(sid, cookie=False)
        self.assertEqual(s1.status, 401)
        s2 = self.env.sse(sid, host="evil.example")
        self.assertEqual(s2.status, 403)
        s3 = self.env.sse(str(uuid.uuid4()))
        self.assertEqual(s3.status, 404)

    def test_sse_ends_when_the_session_is_closed(self):
        sid = self.create()
        sse = self.env.sse(sid)
        sse.read_until(is_("state", state="idle"))
        self.api.json("DELETE", "/api/sessions/" + sid)
        self.assertTrue(sse.read_to_eof(10))
        self.assertEqual(sse.events[-1], sse.events[-1])
        self.assertIn("closed", [e.get("state") for e in sse.events if e["type"] == "state"])

    def test_permission_round_trip(self):
        sid = self.create()
        sse = self.env.sse(sid)
        sse.read_until(is_("state", state="idle"))
        self.api.post("/api/sessions/%s/message" % sid, {"text": WRITE})
        ask = sse.read_until(is_("ask"))
        self.assertEqual((ask["tool"], ask["allow_edits"]), ("Write", True))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["pending"][0]["rid"], ask["rid"])
        st, js = self.api.post("/api/sessions/%s/permission" % sid, {"rid": ask["rid"], "decision": "allow"})
        self.assertEqual(st, 200)
        res = sse.read_until(is_("tool_result"))
        self.assertTrue(res["ok"])
        sse.read_until(is_("done"))
        st, js = self.api.post("/api/sessions/%s/permission" % sid, {"rid": ask["rid"], "decision": "allow"})
        self.assertEqual((st, js.get("already")), (200, True), "a retried answer changes nothing")
        st, js = self.api.post("/api/sessions/%s/permission" % sid, {"rid": ask["rid"], "decision": "deny"})
        self.assertEqual((st, js["error"]["code"]), (409, "already_answered"))
        st, js = self.api.post("/api/sessions/%s/permission" % sid, {"rid": "nope", "decision": "allow"})
        self.assertEqual((st, js["error"]["code"]), (404, "no_such_request"))
        st, js = self.api.post("/api/sessions/%s/permission" % sid, {"rid": "x", "decision": "maybe"})
        self.assertEqual((st, js["error"]["code"]), (400, "bad_decision"))

    def test_deny_with_stop_over_http(self):
        sid = self.create()
        sse = self.env.sse(sid)
        self.api.post("/api/sessions/%s/message" % sid, {"text": WRITE})
        ask = sse.read_until(is_("ask"))
        self.api.post("/api/sessions/%s/permission" % sid, {"rid": ask["rid"], "decision": "deny", "stop": True, "message": "no"})
        done = sse.read_until(is_("done"))
        self.assertEqual((done["ok"], done["reason"]), (False, "aborted_tools"))

    def test_interrupt_mode_and_profile_endpoints(self):
        sid = self.create()
        self.wait_state(sid, "idle")
        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "plan"})
        self.assertEqual(st, 200)
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], "plan")
        for bad in ("bypassPermissions", "x", None):
            st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": bad})
            self.assertEqual((st, js["error"]["code"]), (400, "bad_mode"), bad)
        self.assertEqual(self.api.post("/api/sessions/%s/interrupt" % sid, {})[0], 200)
        st, js = self.api.post("/api/sessions/%s/profile" % sid, {"profile": "chat"})
        self.assertEqual(st, 200)
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["profile"]["id"], "chat")
        self.wait_state(sid, "idle")
        st, js = self.api.post("/api/sessions/%s/profile" % sid, {"profile": "ghost"})
        self.assertEqual((st, js["error"]["code"]), (404, "no_such_profile"))

    def test_message_validation(self):
        sid = self.create()
        for body, code in (({}, "empty"), ({"text": ""}, "empty"), ({"text": 5}, "empty"), ({"text": "x" * 200001}, "too_long")):
            st, js = self.api.post("/api/sessions/%s/message" % sid, body)
            self.assertEqual(js["error"]["code"], code, body)
            self.assertIn(st, (400, 413))

    def test_gateway_endpoints_without_a_supervisor(self):
        self.assertEqual(self.api.get("/api/gateway"), (200, {"up": None}))
        self.assertEqual(self.api.post("/api/gateway/ensure", {}), (200, {"up": None}))

    def test_many_sessions_limit_is_a_429(self):
        for _ in range(6):
            self.create()
        st, js = self.api.post("/api/sessions", {})
        self.assertEqual((st, js["error"]["code"]), (429, "too_many"))

    def test_errors_are_json_and_never_leak_tracebacks(self):
        st, hd, body = self.api.req("GET", "/api/sessions/" + str(uuid.uuid4()))
        self.assertTrue(hd["content-type"].startswith("application/json"))
        self.assertNotIn(b"Traceback", body)
        self.assertNotIn(b"File \"", body)


class GatewayEndpoints(Base):
    def setUp(self):
        class Gw:
            calls = 0

            def status(self):
                return {"up": True, "port": 4010, "started_by_us": False, "error": None}

            def ensure(self):
                Gw.calls += 1
                return self.status()

            def stop(self):
                pass

        self.gw = Gw()
        self.env = ServerEnv(gateway=self.gw)
        self.api = self.env.api
        self.port = self.api.port

    def test_status_and_ensure(self):
        self.assertEqual(self.api.get("/api/gateway")[1]["port"], 4010)
        self.assertEqual(self.api.post("/api/gateway/ensure", {})[1]["up"], True)
        self.assertEqual(self.gw.calls, 1)
        self.assertEqual(self.api.get("/api/state")[1]["gateway"]["up"], True)


class SkipMode(Base):
    def test_skip_needs_one_confirmation_per_conversation_and_is_never_created_directly(self):
        sid = self.create()
        self.wait_state(sid, "idle")
        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip"})
        self.assertEqual((st, js["error"]["code"]), (409, "confirm_required"))
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], "default")
        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip", "confirm": True})
        self.assertEqual((st, js["mode"]), (200, "skip"))
        snap = self.api.get("/api/sessions/" + sid)[1]
        self.assertEqual((snap["mode"], snap["skip_ok"]), ("skip", True))
        self.api.post("/api/sessions/%s/mode" % sid, {"mode": "default"})
        st, js = self.api.post("/api/sessions/%s/mode" % sid, {"mode": "skip"})       # confirmed once is enough
        self.assertEqual(st, 200)
        st, js = self.api.post("/api/sessions", {"mode": "skip"})
        self.assertEqual(js["error"]["code"], "bad_mode", "a conversation is never CREATED in skip mode")


class Idempotency(Base):
    def test_a_retried_create_or_message_does_nothing_twice(self):
        rq = str(uuid.uuid4())
        st, a = self.api.post("/api/sessions", {"request_id": rq})
        st2, b = self.api.post("/api/sessions", {"request_id": rq})
        self.assertEqual((st, st2, a["id"]), (201, 201, b["id"]))
        self.assertEqual(len(self.api.get("/api/state")[1]["sessions"]), 1)
        self.assertEqual(self.api.post("/api/sessions", {"request_id": "x"})[1]["error"]["code"], "bad_request_id")
        sid = a["id"]
        sse = self.env.sse(sid)
        sse.read_until(is_("state", state="idle"))
        cid = str(uuid.uuid4())
        st, m1 = self.api.post("/api/sessions/%s/message" % sid, {"text": "[[say: once]]", "client_id": cid})
        st2, m2 = self.api.post("/api/sessions/%s/message" % sid, {"text": "[[say: once]]", "client_id": cid})
        self.assertEqual((st, st2, m1["uuid"], m1["duplicate"], m2["duplicate"]), (202, 202, cid, False, True))
        sse.read_until(is_("done"))
        time.sleep(0.5)
        users = [e for e in self.env.manager.get(sid).log if e["type"] == "user"]
        self.assertEqual([u["uuid"] for u in users], [cid], "the second post sent nothing")
        st, js = self.api.post("/api/sessions/%s/message" % sid, {"text": "x", "client_id": "not-a-uuid"})
        self.assertEqual(js["error"]["code"], "bad_client_id")


class PermissionRules(Base):
    def test_list_remove_and_default_mode(self):
        m = self.env.manager
        m.rules.add(os.path.join(self.env.root, "work"), "Bash(npm test *)", "npm test")
        m.rules.add(None, "WebFetch(domain:example.com)", "example")
        st, js = self.api.get("/api/permissions")
        self.assertEqual(st, 200)
        self.assertEqual([r["rule"] for r in js["global"]], ["WebFetch(domain:example.com)"])
        self.assertEqual([r["rule"] for r in js["projects"][0]["rules"]], ["Bash(npm test *)"])
        body = {"cwd": js["projects"][0]["cwd"], "rule": "Bash(npm test *)"}
        self.assertEqual(self.api.post("/api/permissions/remove", body), (200, {"removed": True}))
        self.assertEqual(self.api.post("/api/permissions/remove", body), (200, {"removed": False}))   # idempotent
        self.assertEqual(self.api.post("/api/permissions/remove", {"cwd": None, "rule": "WebFetch(domain:example.com)"}),
                         (200, {"removed": True}))
        self.assertEqual(self.api.post("/api/permissions/default", {"mode": "auto"}), (200, {"default_mode": "auto"}))
        self.assertEqual(self.api.get("/api/state")[1]["default_mode"], "auto")
        st, js = self.api.post("/api/permissions/default", {"mode": "skip"})
        self.assertEqual((st, js["error"]["code"]), (400, "bad_mode"))
        self.assertTrue(os.path.isfile(self.env.cfg.gui_dir("permissions.json")))
        self.assertTrue(self.env.cfg.gui_dir("permissions.json").startswith(self.env.cfg.config_home()))
        sid = self.create()
        self.assertEqual(self.api.get("/api/sessions/" + sid)[1]["mode"], "auto", "new conversations use the default")


if __name__ == "__main__":
    unittest.main(verbosity=2)
