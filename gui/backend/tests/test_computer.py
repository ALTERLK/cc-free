"""G9: computer control - cc-free's own MCP server (gui\\computer\\computer_mcp.py) on a FAKE desktop (nothing real is
clicked or typed), the computer connector, its permission tiers, screenshot thumbnails, and the stop (STOP_MARK ->
the conversation's connector switched off)."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
COMPUTER = os.path.normpath(os.path.join(HERE, "..", "..", "computer"))
sys.path.insert(0, COMPUTER)
from support import Collector, Env, is_  # noqa: E402
from ccgui import connectors as C  # noqa: E402
from ccgui import policy  # noqa: E402
from ccgui.translate import result_images  # noqa: E402
import computer_mcp as M  # noqa: E402
from desktop import FakeDesktop, app_id, parse_combo  # noqa: E402

try:                                    # screenshots need Pillow (Anaconda has it on the Windows machine; on macOS
    import PIL  # noqa: F401            # computer control is off, so it is not installed there)
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False
NEED_PIL = unittest.skipUnless(HAVE_PIL, "Pillow is not installed (screenshots)")

SPEC = {"screen": [2560, 1440], "windows": [
    {"app": "notepad", "title": "无标题 - 记事本", "rect": [200, 150, 1400, 900]},
    {"app": "cmd", "title": "C:\\Windows\\system32\\cmd.exe", "rect": [1500, 200, 2400, 1000]},
    {"app": "msedge", "title": "cc-free", "rect": [1450, 1050, 2500, 1400]},
    {"app": "notepad", "title": "密码", "rect": [100, 1000, 600, 1400], "password": True}], "foreground": 0}


def comp(spec=None, **kw):
    return M.Computer(FakeDesktop(json.loads(json.dumps(spec or SPEC))), settle=0.0, **kw)


def text(r):
    return " ".join(c.get("text", "") for c in r["content"] if c.get("type") == "text")


@NEED_PIL
class Server(unittest.TestCase):
    def test_screenshot_is_scaled_and_coordinates_go_back_to_the_screen(self):
        c = comp()
        r = c.call("screenshot", {})
        self.assertFalse(r.get("isError"))
        self.assertIn("截图 1280×720（屏幕 2560×1440）", text(r))
        img = [x for x in r["content"] if x["type"] == "image"][0]
        self.assertEqual(img["mimeType"], "image/jpeg")
        c.call("request_access", {"apps": ["notepad"], "reason": "t"})
        c.call("click", {"x": 300, "y": 300})
        self.assertEqual(c.desk.actions[-1]["x"], 600)
        self.assertEqual(c.desk.actions[-1]["y"], 600)
        r = c.call("click", {"x": 1280, "y": 10})
        self.assertTrue(r["isError"])
        self.assertIn("不在截图范围内", text(r))

    def test_only_granted_apps_never_terminals_or_cc_free_itself(self):
        c = comp()
        r = c.call("click", {"x": 300, "y": 300})
        self.assertTrue(r["isError"])
        self.assertIn("还没获得授权", text(r))
        self.assertEqual(c.desk.actions, [], "nothing happened")
        r = c.call("request_access", {"apps": ["Notepad.exe", "cmd", "powershell"], "reason": "写一句话"})
        self.assertIn("用户已授权：notepad", text(r))
        self.assertIn("cmd（命令提示符：不能授权）", text(r))
        self.assertEqual(sorted(c.grants), ["notepad"])
        self.assertFalse(c.call("click", {"x": 300, "y": 300}).get("isError"))
        r = c.call("click", {"x": 1000, "y": 300})                   # cmd's window
        self.assertTrue(r["isError"])
        self.assertIn("命令提示符", text(r))
        c.grants["msedge"] = "msedge"
        r = c.call("click", {"x": 800, "y": 650})                    # cc-free's own window, even with msedge granted
        self.assertTrue(r["isError"])
        self.assertIn("cc-free 自己的窗口", text(r))

    def test_typing_and_keys_go_to_the_window_in_front_only(self):
        c = comp()
        r = c.call("type", {"text": "hi"})
        self.assertTrue(r["isError"])
        c.call("request_access", {"apps": ["notepad"], "reason": "t"})
        self.assertFalse(c.call("type", {"text": "你好\nworld"}).get("isError"))
        self.assertEqual(c.desk.wins[0]["text"], "你好\nworld")
        self.assertFalse(c.call("key", {"keys": "ctrl+s"}).get("isError"))
        self.assertEqual(c.desk.actions[-1]["vks"], [0x11, 0x53])
        r = c.call("key", {"keys": "ctrl+alt+q"})
        self.assertTrue(r["isError"])
        self.assertIn("急停键", text(r))
        r = c.call("key", {"keys": "ctrl+nosuchkey"})
        self.assertTrue(r["isError"])
        c.call("click", {"x": 150, "y": 600})                        # the password box comes to the front
        r = c.call("type", {"text": "secret"})
        self.assertTrue(r["isError"])
        self.assertIn("密码", text(r))

    def test_the_corner_stops_everything_for_good(self):
        spec = dict(SPEC, cursor=[1, 1])
        c = comp(spec)
        r = c.call("screenshot", {})
        self.assertTrue(r["isError"])
        self.assertIn(M.STOP_MARK, text(r))
        self.assertIn("左上角", text(r))
        c.desk.cur = [500, 500]
        self.assertIn(M.STOP_MARK, text(c.call("list_windows", {})), "stays stopped")
        r = comp().call("click", {"x": 0.5, "y": 0.5})
        self.assertIn("急停区", text(r))

    def test_the_stop_key(self):
        c = comp(dict(SPEC, keys_down=[0x11, 0x12, 0x51]))
        M.watch_hotkey(c, interval=0.01)
        self.assertIn("Ctrl+Alt+Q", c.stopped)
        self.assertIn(M.STOP_MARK, text(c.call("screenshot", {})))

    def test_open_list_zoom_scroll_drag_wait(self):
        c = comp()
        self.assertTrue(c.call("open_application", {"app": "mspaint"})["isError"])
        c.call("request_access", {"apps": ["画图", "notepad"], "reason": "t"})
        self.assertIn("mspaint", c.grants)
        r = c.call("open_application", {"app": "mspaint"})
        self.assertFalse(r.get("isError"), r)
        self.assertEqual(c.desk.foreground()["app"], "mspaint")
        rows = json.loads(text(c.call("list_windows", {})))
        self.assertEqual(rows["windows"][0]["app"], "mspaint")
        self.assertEqual(rows["windows"][0]["rect"], [50, 50, 450, 350], "screenshot pixels")
        self.assertTrue(any(w.get("blocked") for w in rows["windows"]))
        z = c.call("zoom", {"x": 100, "y": 100, "width": 200, "height": 100})
        self.assertEqual([x["type"] for x in z["content"]], ["text", "image"])
        self.assertFalse(c.call("scroll", {"x": 200, "y": 200, "direction": "down", "amount": 2}).get("isError"))
        self.assertEqual(c.desk.actions[-1]["dy"], 2)
        self.assertFalse(c.call("drag", {"x1": 150, "y1": 150, "x2": 300, "y2": 300}).get("isError"))
        self.assertFalse(c.call("wait", {"seconds": 0.1}).get("isError"))

    def test_names(self):
        self.assertEqual(app_id(r"C:\Windows\System32\notepad.exe"), "notepad")
        self.assertEqual(app_id("记事本"), "notepad")
        self.assertEqual(parse_combo("Ctrl+Shift+T"), [0x11, 0x10, 0x54])

    def test_secret_windows_are_blacked_out_and_never_driven(self):
        """G9 real run 2026-11-25: Notepad reopened endpoint.env and the model typed into it. Now such a window is black in
        every picture, refused for clicks / typing / keys, and only ctrl+n / ctrl+t (a new document) work in front of it."""
        spec = {"screen": [2560, 1440], "foreground": 0, "windows": [
            {"app": "notepad", "title": "*endpoint.env - Notepad", "rect": [200, 150, 1400, 900], "text": "KEY=abc"},
            {"app": "mspaint", "title": "无标题 - 画图", "rect": [1500, 200, 2400, 1000]}]}
        c = comp(spec)
        c.call("request_access", {"apps": ["notepad", "mspaint"], "reason": "t"})
        for name, args in (("click", {"x": 300, "y": 300}), ("type", {"text": "hello"}), ("key", {"keys": "ctrl+s"}),
                           ("scroll", {"x": 300, "y": 300, "direction": "down"}), ("drag", {"x1": 300, "y1": 300, "x2": 900, "y2": 300})):
            r = c.call(name, args)
            self.assertTrue(r.get("isError"), name)
            self.assertIn("endpoint.env", text(r), name)
            self.assertIn("ctrl+n", text(r), name)
        self.assertEqual(c.desk.actions, [], "nothing reached the secret window")
        r = c.call("key", {"keys": "Ctrl + N", "repeat": 5})
        self.assertFalse(r.get("isError"), text(r))
        self.assertEqual([a["kind"] for a in c.desk.actions], ["key"], "ctrl+n once, never repeated")
        r = c.call("click", {"x": 1000, "y": 300})                       # mspaint is fine
        self.assertFalse(r.get("isError"), text(r))
        # the picture: the secret window is black, the other one is not; the text says so
        import base64
        import io
        from PIL import Image
        r = c.call("screenshot", {})
        self.assertIn("已涂黑 1 个", text(r))
        im = Image.open(io.BytesIO(base64.b64decode([x for x in r["content"] if x["type"] == "image"][0]["data"]))).convert("RGB")
        self.assertTrue(all(v < 20 for v in im.getpixel((400, 260))), "inside endpoint.env: black")
        self.assertTrue(all(v < 20 for v in im.getpixel((110, 80))), "its title bar too")
        self.assertGreater(sum(im.getpixel((975, 300))), 300, "mspaint still visible")
        r = c.call("zoom", {"x": 100, "y": 75, "width": 600, "height": 375})
        im = Image.open(io.BytesIO(base64.b64decode([x for x in r["content"] if x["type"] == "image"][0]["data"]))).convert("RGB")
        self.assertLess(max(max(im.getpixel((x, y))) for x in range(0, im.size[0], 37) for y in range(0, im.size[1], 37)), 30)
        rows = {w["app"]: w for w in json.loads(text(c.call("list_windows", {})))["windows"]}
        self.assertIn("截图里涂黑", rows["notepad"].get("hidden", ""))
        self.assertNotIn("hidden", rows["mspaint"])

    def test_open_application_warns_about_reopened_files(self):
        spec = dict(SPEC, launch_titles={"notepad": "endpoint.env - 记事本"})
        c = comp(spec)
        c.call("request_access", {"apps": ["记事本"], "reason": "t"})
        r = c.call("open_application", {"app": "notepad"})
        self.assertIn("已涂黑、不能操作", text(r))
        self.assertIn("ctrl+n", text(r))
        self.assertTrue(c.call("type", {"text": "x"}).get("isError"))
        r = comp().call("request_access", {"apps": ["notepad"], "reason": "t"})
        c2 = comp()
        c2.call("request_access", {"apps": ["notepad"], "reason": "t"})
        self.assertIn("先看窗口标题", text(c2.call("open_application", {"app": "notepad"})))
        self.assertIn("ctrl+n", M.INSTRUCTIONS)

    def test_a_stop_puts_the_input_methods_back_once(self):
        c = comp()
        c.stop("按下了 Ctrl+Alt+Q")
        c.stop("again")
        self.assertEqual([a["kind"] for a in c.desk.actions], ["restore_ime"], "typing may have switched the IME off")

    def test_secret_titles(self):
        from desktop import secret_reason
        for t in ("*endpoint.env - Notepad", ".env - Visual Studio Code", "prod.env - 记事本", "github.token - 记事本",
                  "id_rsa - Notepad", "C:\\Users\\a\\.ssh\\config - Notepad", "credentials.json", "server.key - Notepad",
                  "API keys - Google Chrome", "密钥备忘 - 记事本"):
            self.assertTrue(secret_reason({"app": "notepad", "title": t}), t)
        for t in ("无标题 - 记事本", "Untitled - Notepad", "environment notes", "My keyboard settings", "envelope.txt",
                  "Keys and Values.docx", "g9-glm.txt - 记事本", "密码"):
            self.assertFalse(secret_reason({"app": "notepad", "title": t}), t)
        self.assertTrue(secret_reason({"app": "keepassxc", "title": "x"}))

    def test_the_protocol_over_stdio(self):
        root = os.path.join(HERE, "..", "..", "testkit", "run")
        os.makedirs(root, exist_ok=True)
        spec = os.path.join(root, "computer-spec-%d.json" % os.getpid())
        with open(spec, "w", encoding="utf-8") as f:
            json.dump(SPEC, f)
        try:
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_windows", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "nope"}]
            p = subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(COMPUTER, "computer_mcp.py"), "--fake-desktop", spec],
                               input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, encoding="utf-8", timeout=30)
            out = {m["id"]: m for m in map(json.loads, p.stdout.splitlines())}
            self.assertIn("request_access", out[1]["result"]["instructions"])
            self.assertEqual(len(out[2]["result"]["tools"]), len(M.TOOLS))
            self.assertIn("notepad", out[3]["result"]["content"][0]["text"])
            self.assertEqual(out[4]["error"]["code"], -32601)
        finally:
            os.remove(spec)


class Registry(unittest.TestCase):
    def test_computer_is_local_never_on_by_default(self):
        reg = C.Connectors(os.devnull + "-none.json", os.devnull + "-keys", computer_args=["--no-overlay"])
        self.assertEqual("computer" in reg.ready(), reg.available("computer"))
        self.assertEqual(reg.available("computer"), sys.platform == "win32" or (sys.platform == "darwin" and (
            C.mac_helper_built() or bool(__import__("shutil").which("swiftc")))))
        self.assertNotIn("computer", reg.defaults())
        cfg = reg.server_config("computer")
        self.assertEqual(cfg["type"], "stdio")
        self.assertTrue(any(a.endswith("computer_mcp.py") for a in cfg["args"]))
        self.assertEqual("--mac-dir" in cfg["args"], sys.platform == "darwin", "macOS: the helper's socket folder")
        self.assertEqual(cfg["args"][-1], "--no-overlay")
        self.assertEqual(reg.tool_info(["computer"])["computer"]["computer"], True)
        v = [x for x in reg.view() if x["id"] == "computer"][0]
        self.assertTrue(v["local"])
        with self.assertRaises(C.ConnectorError):
            reg.set_token("computer", "x" * 30)


class Policy(unittest.TestCase):
    def setUp(self):
        self.ctx = policy.PolicyContext(HERE, HERE, os.path.join(HERE, "h"))
        self.ctx.connectors = {"computer": {"name": "电脑", "readonly": False, "computer": True}}

    def d(self, tool, inp):
        v = policy.assess("mcp__computer__" + tool, inp, self.ctx)
        return v, [policy.decide(m, v) for m in ("default", "auto", "skip")]

    def test_tiers(self):
        v, d = self.d("screenshot", {})
        self.assertEqual(d, ["ask", "allow", "allow"])
        self.assertEqual(v.reason, "电脑 · 截图")
        v, d = self.d("click", {"x": 10, "y": 20, "count": 2})
        self.assertEqual(d, ["ask", "allow", "allow"])
        self.assertIn("电脑 · 点击 双击 (10, 20)", v.reason)
        v, d = self.d("type", {"text": "a\nb"})
        self.assertIn("「a⏎b」", v.reason)
        v, d = self.d("request_access", {"apps": ["notepad"], "reason": "写字"})
        self.assertEqual(d, ["ask", "ask", "ask"], "granting apps is asked in every mode")
        self.assertIn("notepad（写字）", v.reason)


@NEED_PIL
class Thumbs(unittest.TestCase):
    def test_tool_result_pictures_become_small_jpegs(self):
        r = comp().call("screenshot", {})
        img = [x for x in r["content"] if x["type"] == "image"][0]
        out = result_images([{"type": "text", "text": "x"},
                             {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img["data"]}}])
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("data:image/jpeg;base64,"))
        self.assertLess(len(out[0]), 60000)
        self.assertEqual(result_images([{"type": "image", "source": {"type": "base64", "data": "not a picture"}}]), [])


class Sessions(unittest.TestCase):
    """The mock engine runs the real computer_mcp.py (fake desktop) as a stdio server, like the engine does."""

    def setUp(self):
        self.env = None
        self.cols = []

    def start(self, spec=None):
        root = os.path.join(HERE, "..", "..", "testkit", "run")
        os.makedirs(root, exist_ok=True)
        self.spec = os.path.join(root, "computer-spec-s-%d-%d.json" % (os.getpid(), id(self)))
        with open(self.spec, "w", encoding="utf-8") as f:
            json.dump(spec or SPEC, f)
        self.log = self.spec + ".log"
        self.env = Env(computer_args=["--fake-desktop", self.spec, "--fake-log", self.log])

    def tearDown(self):
        for c in self.cols:
            c.close()
        if self.env:
            self.env.close()
        for p in (getattr(self, "spec", None), getattr(self, "log", None)):
            if p and os.path.exists(p):
                os.remove(p)

    def new(self, mode=None, **kw):
        s = self.env.manager.create(**kw)
        c = Collector(s)
        self.cols.append(c)
        c.wait(is_("state", state="idle"))
        if mode:
            s.set_mode(mode, confirm=True)
        return s, c

    def turn(self, s, c, text, answer=None, timeout=30):
        start = c.mark()
        s.send_message(text)
        i = start
        cards = []
        while True:
            j, ev = c.wait(lambda e: e["type"] in ("done", "ask"), timeout, start=i)
            i = j + 1
            if ev["type"] == "done":
                return start, cards
            if answer is None:
                raise AssertionError("unexpected card: %s" % ev)
            cards.append(ev)
            s.answer_permission(ev["rid"], **answer(ev))

    def actions(self):
        try:
            with open(self.log, encoding="utf-8") as f:
                return [json.loads(x) for x in f.read().splitlines()]
        except OSError:
            return []

    @unittest.skipUnless(sys.platform == "win32", "computer control is Windows only")
    def test_auto_mode_grant_card_then_actions_run_and_screenshots_have_thumbnails(self):
        self.start()
        s, c = self.new("auto")
        self.assertEqual(s.connectors, [], "never on by default")
        s.set_connectors(["computer"])
        allow = lambda ev: {"decision": "allow"}         # noqa: E731
        start, cards = self.turn(s, c, '[[tools: mcp__computer__request_access|{"apps": ["notepad"], "reason": "写一句话"} ;; '
                                       'mcp__computer__click|{"x": 300, "y": 300} ;; mcp__computer__type|{"text": "hello"} ;; '
                                       'mcp__computer__screenshot|{}]]', answer=allow)
        self.assertEqual(len(cards), 1, "only the grant is asked in auto mode")
        self.assertEqual(cards[0]["tool"], "mcp__computer__request_access")
        self.assertEqual(cards[0]["options"], [], "no 总是允许 for granting apps")
        self.assertTrue(cards[0]["verdict"]["confirm"])
        res = c.of("tool_result", start)
        self.assertEqual([r["ok"] for r in res], [True, True, True, True])
        self.assertTrue(res[3]["out"]["images"][0].startswith("data:image/jpeg"))
        self.assertEqual([(a["kind"], a.get("app")) for a in self.actions()], [("click", "notepad"), ("type", "notepad")])
        self.assertEqual(self.actions()[0]["x"], 600)

    @unittest.skipUnless(sys.platform == "win32", "computer control is Windows only")
    def test_manual_mode_asks_each_step_and_offers_this_conversation_only(self):
        self.start()
        s, c = self.new(connectors=["computer"])
        self.assertEqual(s.connectors, ["computer"])
        seen = []

        def deny(ev):
            seen.append(ev)
            return {"decision": "deny", "message": "no"}
        self.turn(s, c, '[[tool: mcp__computer__click|{"x": 300, "y": 300}]]', answer=deny)
        self.assertEqual([o["label"] for o in seen[0]["options"]], ["本会话总是允许 电脑 · 点击"])
        self.assertEqual(self.actions(), [])

    @unittest.skipUnless(sys.platform == "win32", "computer control is Windows only")
    def test_a_stop_switches_computer_control_off_in_that_conversation(self):
        self.start(dict(SPEC, cursor=[0, 0]))
        s, c = self.new("auto", connectors=["computer"])
        start, _ = self.turn(s, c, '[[tool: mcp__computer__screenshot|{}]]')
        r = c.of("tool_result", start)[0]
        self.assertFalse(r["ok"])
        self.assertIn(C.STOP_MARK, r["out"]["text"])
        c.wait(lambda e: e["type"] == "notice" and "电脑操控已停止" in e.get("text", ""), start=start)
        c.wait(is_("connectors"), start=start)
        self.assertEqual(s.connectors, [])
        # (the mock engine asks before it notices the server is gone; the real one has no such tool any more)
        start, _ = self.turn(s, c, '[[tool: mcp__computer__screenshot|{}]]', answer=lambda ev: {"decision": "allow"})
        self.assertIn("No such tool", c.of("tool_result", start)[0]["out"]["text"])


if __name__ == "__main__":
    unittest.main()
