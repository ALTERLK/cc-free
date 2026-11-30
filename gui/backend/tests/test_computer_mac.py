"""Computer control on macOS (gui/computer/computer_mcp.MacComputer + macdesk) - on a FAKE helper: nothing real is
clicked, typed or captured. The rules are the Windows ones with the Mac's lists: only granted apps are captured or
driven, terminals / 钥匙串访问 / 密码 / 系统设置 never, secret-looking windows never shown, password fields never typed
into; plus the accessibility tree (ui_elements / press / set_value), local text recognition (read_text), the helper's
own stop (menu bar / ⌃⌥Q) and the permissions macOS has to give the helper app.

The last class starts the real helper binary (no menu-bar item, no bar: --no-ui) when it is built on this Mac, and only
asks it harmless things (ping, size, windows, status, stop)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
COMPUTER = os.path.normpath(os.path.join(HERE, "..", "..", "computer"))
sys.path.insert(0, COMPUTER)
import computer_mcp as M  # noqa: E402
import macdesk as D  # noqa: E402
from ccgui import policy  # noqa: E402

SPEC = {"screen": [1512, 982], "windows": [
    {"wid": 11, "pid": 501, "bundle": "com.apple.TextEdit", "name": "文本编辑", "title": "未命名", "rect": [100, 80, 900, 700],
     "foreground": True},
    {"wid": 12, "pid": 502, "bundle": "com.apple.Terminal", "name": "终端", "title": "zsh", "rect": [950, 100, 1500, 600]},
    {"wid": 13, "pid": 503, "bundle": "com.google.Chrome", "name": "Google Chrome", "title": "cc-free", "rect": [200, 600, 1000, 980]},
    {"wid": 14, "pid": 501, "bundle": "com.apple.TextEdit", "name": "文本编辑", "title": "endpoint.env", "rect": [300, 300, 600, 500]},
    {"wid": 15, "pid": 504, "bundle": "com.1password.1password", "name": "1Password", "title": "1Password", "rect": [0, 700, 300, 980]},
    {"wid": 16, "pid": 505, "bundle": "com.apple.Notes", "name": "备忘录", "title": "备忘录", "rect": [1000, 620, 1500, 980]}],
    "tree": {"501": {"window": "未命名", "elements": [
        {"id": "", "role": "Window", "title": "未命名", "rect": [100, 80, 900, 700]},
        {"id": "0", "role": "TextArea", "value": "hello", "rect": [110, 120, 890, 690], "focused": True},
        {"id": "1.2", "role": "Button", "title": "保存", "pressable": True, "rect": [800, 90, 860, 110]},
        {"id": "3", "role": "TextField", "password": True, "rect": [120, 90, 300, 110]}]},
        "505": {"window": "备忘录", "elements": [{"id": "0", "role": "Button", "title": "新建", "pressable": True}]}},
    "ocr": [{"text": "你好 hello", "rect": [120, 130, 300, 150], "confidence": 0.9}]}


def comp(spec=None, **kw):
    h = D.FakeMacHelper(json.loads(json.dumps(spec or SPEC)))
    c = M.MacComputer(D.MacDesktop(h), settle=0.0, **kw)
    return c, h


def text(r):
    return " ".join(x.get("text", "") for x in r["content"] if x.get("type") == "text")


def acts(h):
    return [c for c in h.calls if c["cmd"] in ("click", "move", "drag", "scroll", "type", "key", "ax_press", "ax_set",
                                               "launch")]


class Units(unittest.TestCase):
    def test_app_ids(self):
        self.assertEqual(D.mac_app_id("com.apple.TextEdit"), "textedit")
        self.assertEqual(D.mac_app_id("com.example.Some-App"), "some-app")
        self.assertEqual(D.mac_alias("文本编辑"), "textedit")
        self.assertEqual(D.mac_alias("Google Chrome"), "chrome")
        self.assertEqual(D.mac_alias("TextEdit.app"), "textedit")
        self.assertEqual(D.mac_alias("终端"), "terminal")

    def test_key_combos(self):
        self.assertEqual(D.parse_mac_combo("cmd+s"), ("s", 1, ["cmd"]))
        self.assertEqual(D.parse_mac_combo("Command + Shift + T"), ("t", 17, ["cmd", "shift"]))
        self.assertEqual(D.parse_mac_combo("option+left"), ("left", 123, ["alt"]))
        self.assertEqual(D.parse_mac_combo("enter")[1], 36)
        for bad in ("cmd", "cmd+s+t", "hyper+s", "", "cmd++s"):
            with self.assertRaises(ValueError, msg=bad):
                D.parse_mac_combo(bad)

    def test_tools_and_instructions(self):
        names = [t["name"] for t in M.TOOLS_MAC]
        for n in ("ui_elements", "press", "set_value", "read_text", "screenshot", "click", "key", "request_access"):
            self.assertIn(n, names)
        self.assertIn("cmd", json.dumps([t for t in M.TOOLS_MAC if t["name"] == "click"][0]))
        self.assertIn("cmd+s", M.INSTRUCTIONS_MAC)
        self.assertIn("⌃⌥Q", M.INSTRUCTIONS_MAC)
        self.assertEqual([t["name"] for t in M.TOOLS], [t["name"] for t in M.TOOLS_MAC][:len(M.TOOLS)], "Windows list unchanged")

    def test_policy_tiers(self):
        for name in ("ui_elements", "read_text"):
            self.assertEqual(policy._assess_computer(name, {"app": "textedit"}, "电脑").level, policy.SAFE)
        for name, inp in (("press", {"app": "textedit", "id": "1.2"}), ("set_value", {"app": "textedit", "id": "0", "text": "hi"})):
            v = policy._assess_computer(name, inp, "电脑")
            self.assertEqual(v.level, policy.SAFE)
            self.assertIn("textedit", v.reason)
            self.assertEqual(policy.decide("auto", v), "allow")


class Rules(unittest.TestCase):
    def test_list_windows_marks_blocked_secret_and_hides_cc_free(self):
        c, _ = comp()
        rows = json.loads(text(c.call("list_windows", {})))["windows"]
        by = {(r["app"], r["title"]): r for r in rows}
        self.assertNotIn(("chrome", "cc-free"), by, "cc-free's own window is not listed")
        self.assertTrue(by[("terminal", "zsh")]["blocked"])
        self.assertIn("hidden", by[("textedit", "endpoint.env")])
        self.assertIn("hidden", by[("1password", "1Password")])
        s = c.scale()[0]                                              # 1512 points -> 1280 screenshot pixels
        self.assertEqual(by[("textedit", "未命名")]["rect"], [int(v / s) for v in (100, 80, 900, 700)])

    def test_screenshot_only_granted_apps_never_secret_windows(self):
        c, h = comp()
        r = c.call("screenshot", {})
        self.assertFalse(r.get("isError"))
        self.assertNotIn("image", [x["type"] for x in r["content"]], "nothing granted: no picture at all")
        self.assertEqual([x for x in h.calls if x["cmd"] == "capture"], [])
        c.call("request_access", {"apps": ["文本编辑", "terminal"], "reason": "写一段话"})
        r = c.call("screenshot", {})
        self.assertIn("image", [x["type"] for x in r["content"]])
        cap = [x for x in h.calls if x["cmd"] == "capture"][-1]
        self.assertEqual(cap["wids"], [11], "TextEdit's own window only: not the terminal, not its endpoint.env window")
        self.assertEqual(cap["width"], 1280)
        self.assertIn("endpoint.env", text(r))

    def test_request_access_never_grants_the_blocked_apps(self):
        c, _ = comp()
        msg = text(c.call("request_access", {"apps": ["终端", "钥匙串访问", "系统设置", "passwords", "textedit"], "reason": "x"}))
        self.assertEqual(sorted(c.grants), ["textedit"])
        for n in ("terminal", "keychainaccess", "systemsettings", "passwords"):
            self.assertIn(n, msg)

    def test_clicks_only_reach_granted_apps(self):
        c, h = comp()
        r = c.call("click", {"x": 200, "y": 200})                    # TextEdit, not granted yet
        self.assertTrue(r.get("isError"))
        self.assertIn("request_access", text(r))
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertFalse(c.call("click", {"x": 200, "y": 200, "modifiers": ["cmd"]}).get("isError"))
        click = [x for x in h.calls if x["cmd"] == "click"][-1]
        self.assertEqual((round(click["x"]), round(click["y"]), click["mods"]), (236, 236, ["cmd"]), "screenshot -> points")
        r = c.call("click", {"x": 1100, "y": 200})                   # the terminal
        self.assertIn("不能", text(r))
        r = c.call("click", {"x": 300, "y": 600})                    # cc-free's own window
        self.assertIn("cc-free 自己的窗口", text(r))
        r = c.call("click", {"x": 200, "y": 200, "modifiers": ["win"]})
        self.assertTrue(r.get("isError"))

    def test_keys(self):
        c, h = comp()
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertFalse(c.call("key", {"keys": "cmd+s"}).get("isError"))
        k = [x for x in h.calls if x["cmd"] == "key"][-1]
        self.assertEqual((k["code"], k["mods"]), (1, ["cmd"]))
        self.assertIn("急停", text(c.call("key", {"keys": "ctrl+alt+q"})))
        self.assertIn("急停", text(c.call("key", {"keys": "control+option+q"})))
        self.assertTrue(c.call("key", {"keys": "ctrl+s+x"}).get("isError"))

    def test_typing_runs_on_a_plain_layout_but_shortcuts_do_not(self):
        """Pinyin & co. swallow synthetic keys: text and plain keys go in on an ASCII layout of the app in front,
        switched from the Python side (the helper app would only switch its own source); cmd / ctrl shortcuts pass."""
        h = D.FakeMacHelper(json.loads(json.dumps(SPEC)))

        class Kb:
            import contextlib

            @contextlib.contextmanager
            def plain(self):
                h.calls.append({"cmd": "kb:plain"})
                try:
                    yield
                finally:
                    h.calls.append({"cmd": "kb:back"})
        c = M.MacComputer(D.MacDesktop(h, keyboard=Kb()), settle=0.0)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertFalse(c.call("type", {"text": "你好 hello"}).get("isError"))
        self.assertFalse(c.call("key", {"keys": "return"}).get("isError"))
        self.assertFalse(c.call("key", {"keys": "cmd+s"}).get("isError"))
        seq = [x["cmd"] + (":%d" % x["code"] if x["cmd"] == "key" else "") for x in h.calls
               if x["cmd"] in ("type", "key") or x["cmd"].startswith("kb:")]
        # text: an Option tap first (a fresh text field drops Unicode key events until one real key went in)
        self.assertEqual(seq, ["kb:plain", "key:58", "type", "kb:back", "kb:plain", "key:36", "kb:back", "key:1"])
        tap = [x for x in h.calls if x["cmd"] == "key"][0]
        self.assertEqual(tap["mods"], [], "a bare Option tap: no shortcut")
        # without a keyboard (tests, other desktops) the keys simply go in
        c2, h2 = comp()
        c2.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertFalse(c2.call("type", {"text": "x"}).get("isError"))

    def test_typed_text_is_read_back(self):
        """After typing, the focused field is read back: text that is not there is reported, so a blank document is
        not taken for done (the real model did that twice)."""
        spec = json.loads(json.dumps(SPEC))
        spec["tree"]["501"]["elements"][1]["editable"] = True              # the focused TextArea, value "hello"
        c, _ = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertNotIn("没打进去", text(c.call("type", {"text": "hello"})))
        r = c.call("type", {"text": "你好 world"})
        self.assertFalse(r.get("isError"))
        self.assertIn("没打进去", text(r))
        self.assertIn("只有「hello」", text(r))
        spec["tree"]["501"]["elements"][1].pop("value")
        c, _ = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertIn("是空的", text(c.call("type", {"text": "x"})))
        spec["tree"]["501"]["elements"][1]["value"] = "a" * 300 + "…"     # cut by the helper: not judged
        c, _ = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertNotIn("没打进去", text(c.call("type", {"text": "x"})))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_input_sources_read_on_this_mac(self):
        kb = D.InputSources()                    # reads only: switching would change the user's keyboard
        self.assertTrue(kb.ok)
        self.assertTrue(kb.current_id())

    def test_a_secret_window_in_front_only_allows_a_new_document(self):
        spec = json.loads(json.dumps(SPEC))
        for w in spec["windows"]:
            w["foreground"] = w["wid"] == 14
        c, h = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertIn("不能", text(c.call("type", {"text": "x"})))
        self.assertIn("不能", text(c.call("key", {"keys": "cmd+s"})))
        self.assertFalse(c.call("key", {"keys": "cmd+n"}).get("isError"))

    def test_password_fields_are_never_typed_into(self):
        spec = dict(SPEC, secure=True)
        c, h = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        r = c.call("type", {"text": "hunter2"})
        self.assertIn("密码", text(r))
        self.assertEqual([x for x in h.calls if x["cmd"] == "type"], [])
        r = c.call("set_value", {"app": "textedit", "id": "3", "text": "hunter2"})
        self.assertIn("密码", text(r))


class Tree(unittest.TestCase):
    def test_ui_elements_press_and_set_value(self):
        c, h = comp()
        self.assertIn("授权", text(c.call("ui_elements", {"app": "textedit"})))
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        js = json.loads(text(c.call("ui_elements", {"app": "文本编辑"})))
        self.assertEqual(js["window"], "未命名")
        save = [e for e in js["elements"] if e.get("title") == "保存"][0]
        self.assertEqual(save["rect"], [677, 76, 728, 93], "screenshot pixels")
        self.assertTrue([e for e in js["elements"] if e.get("password")][0])
        self.assertFalse(c.call("press", {"app": "textedit", "id": "1.2"}).get("isError"))
        self.assertEqual([x for x in h.calls if x["cmd"] == "ax_press"][-1], {"cmd": "ax_press", "pid": 501, "id": "1.2"})
        self.assertFalse(c.call("set_value", {"app": "textedit", "id": "0", "text": "你好"}).get("isError"))
        self.assertEqual([x for x in h.calls if x["cmd"] == "ax_set"][-1]["value"], "你好")
        for bad in ("../x", "1;2", "", "a"):
            self.assertTrue(c.call("press", {"app": "textedit", "id": bad}).get("isError"), bad)

    def test_tree_of_blocked_or_secret_never_read(self):
        c, h = comp()
        c.call("request_access", {"apps": ["textedit", "terminal"], "reason": "x"})
        self.assertIn("不能", text(c.call("ui_elements", {"app": "terminal"})))
        self.assertIn("不能", text(c.call("ui_elements", {"app": "1password"})))
        self.assertIn("没有打开的窗口", text(c.call("ui_elements", {"app": "safari"})))

    def test_read_text(self):
        c, h = comp()
        self.assertIn("授权", text(c.call("read_text", {})))
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        js = json.loads(text(c.call("read_text", {"x": 0, "y": 0, "width": 640, "height": 400})))
        self.assertEqual(js["lines"][0]["text"], "你好 hello")
        call = [x for x in h.calls if x["cmd"] == "ocr"][-1]
        self.assertEqual(call["wids"], [11])
        s = c.scale()[0]
        self.assertEqual(call["crop"], [0.0, 0.0, 640 * s, 400 * s], "screenshot pixels -> screen points")


class StopAndPermissions(unittest.TestCase):
    def test_the_helpers_stop_ends_everything(self):
        c, h = comp()
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        h.stopped = "按下了 ⌃⌥Q"
        r = c.call("click", {"x": 200, "y": 200})
        self.assertIn(M.STOP_MARK, text(r))
        self.assertIn("⌃⌥Q", text(r))
        self.assertEqual(acts(h), [])
        self.assertIn(M.STOP_MARK, text(c.call("screenshot", {})), "stays stopped")

    def test_a_stop_from_cc_free_reaches_the_helper(self):
        c, h = comp()
        c.stop("测试")
        self.assertEqual(h.stopped, "测试")

    def test_the_corner_stops_too(self):
        c, h = comp()
        h.cur = [0, 0]
        self.assertIn(M.STOP_MARK, text(c.call("list_windows", {})))
        self.assertEqual(h.stopped, "鼠标被推到了屏幕左上角")

    def test_missing_permissions_are_asked_one_at_a_time(self):
        spec = dict(SPEC, perms={"accessibility": False, "screen": False})
        c, h = comp(spec)
        asks = lambda: [x.get("which") for x in h.calls if x["cmd"] == "ask_perms"]
        self.assertFalse(c.call("list_windows", {}).get("isError"), "the list works without them")
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        r = c.call("click", {"x": 200, "y": 200})
        self.assertIn("辅助功能", text(r))
        self.assertIn("系统设置", text(r))
        self.assertEqual(asks(), ["accessibility"], "one macOS prompt, never two at once")
        r = c.call("screenshot", {})
        self.assertIn("辅助功能", text(r), "while 辅助功能 is still off, nothing else is asked for")
        self.assertNotIn("屏幕与系统录音", text(r))
        c.call("click", {"x": 200, "y": 200})
        self.assertEqual(asks(), ["accessibility"], "and the same prompt is not shown again")
        # the user switches 辅助功能 on: now (and only now) 屏幕录制 is asked for
        h.spec["perms"]["accessibility"] = True
        c._perms = (0.0, None)
        r = c.call("screenshot", {})
        self.assertIn("屏幕与系统录音", text(r))
        self.assertEqual(asks(), ["accessibility", "screen"])
        self.assertEqual(acts(h), [])
        # 屏幕录制 switched on: the running helper only sees it once restarted, which happens on the next try
        h.spec["granted_on_restart"] = {"screen": True}
        c._perms, c._relaunched = (0.0, None), 0.0
        r = c.call("screenshot", {})
        self.assertFalse(r.get("isError"), text(r))
        self.assertIn("restart", [x["cmd"] for x in h.calls])
        self.assertEqual(asks(), ["accessibility", "screen"])

    def test_macos_quitting_the_helper_for_the_screen_grant_is_not_a_stop(self):
        spec = dict(SPEC, perms={"screen": False})
        c, h = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        self.assertIn("屏幕与系统录音", text(c.call("screenshot", {})))
        # the user switches 屏幕录制 on: macOS quits the running helper
        h.spec["gone"] = True
        h.spec["granted_on_restart"] = {"screen": True}
        r = c.call("screenshot", {})
        self.assertFalse(r.get("isError"), text(r))
        self.assertIsNone(c.stopped)
        self.assertEqual([x["cmd"] for x in h.calls].count("restart"), 1)
        # only that once: a helper gone at any other time still stops computer control
        h.spec["gone"] = True
        self.assertIn(M.STOP_MARK, text(c.call("screenshot", {})))
        self.assertEqual([x["cmd"] for x in h.calls].count("restart"), 1)

    def test_a_helper_gone_without_a_screen_ask_stops(self):
        c, h = comp()
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        h.spec["gone"] = True
        self.assertIn(M.STOP_MARK, text(c.call("screenshot", {})))
        self.assertNotIn("restart", [x["cmd"] for x in h.calls])

    def test_both_missing_and_a_look_first_asks_only_for_the_screen(self):
        spec = dict(SPEC, perms={"accessibility": False, "screen": False})
        c, h = comp(spec)
        c.call("request_access", {"apps": ["textedit"], "reason": "x"})
        r = c.call("screenshot", {})
        self.assertIn("屏幕与系统录音", text(r))
        self.assertEqual([x.get("which") for x in h.calls if x["cmd"] == "ask_perms"], ["screen"])
        r = c.call("click", {"x": 200, "y": 200})
        self.assertIn("屏幕录制", text(r), "辅助功能 waits until 屏幕录制 is on")
        self.assertEqual([x.get("which") for x in h.calls if x["cmd"] == "ask_perms"], ["screen"])

class Mcp(unittest.TestCase):
    """computer_mcp.py --fake-mac: the same stdio protocol the engine speaks, with the Mac tool list."""

    def test_stdio(self):
        d = tempfile.mkdtemp()
        try:
            spec, log = os.path.join(d, "spec.json"), os.path.join(d, "log.jsonl")
            with open(spec, "w", encoding="utf-8") as f:
                json.dump(SPEC, f)
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "request_access",
                                                                                 "arguments": {"apps": ["textedit"], "reason": "x"}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "press",
                                                                                 "arguments": {"app": "textedit", "id": "1.2"}}}]
            p = subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(COMPUTER, "computer_mcp.py"), "--fake-mac", spec,
                                "--fake-log", log], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
            out = [json.loads(x) for x in p.stdout.splitlines() if x.strip()]
            self.assertIn("ui_elements", [t["name"] for t in out[1]["result"]["tools"]])
            self.assertIn("macOS", out[0]["result"]["instructions"])
            self.assertFalse(out[3]["result"].get("isError"), out[3])
            with open(log, encoding="utf-8") as f:
                self.assertIn('"ax_press"', f.read())
        finally:
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(sys.platform == "darwin" and os.path.isfile(os.path.join(D.APP, "Contents", "MacOS", "ccfree-computer")),
                     "the macOS helper is built on a Mac only")
class RealHelper(unittest.TestCase):
    """The real helper binary, started directly with --no-ui (nothing shown, nothing clicked or captured)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cch-", dir="/tmp")          # a short path: Unix socket paths are limited
        self.h = D.MacHelper(self.dir)
        self.p = subprocess.Popen([os.path.join(D.APP, "Contents", "MacOS", "ccfree-computer"), "--socket", self.h.sock,
                                   "--parent", str(os.getpid()), "--no-ui"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        end = time.time() + 10
        while time.time() < end and not self.h.alive():
            time.sleep(0.1)

    def tearDown(self):
        try:
            self.h.call("quit")
        except OSError:
            pass
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait(5)
        self.p.stderr.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_protocol(self):
        self.assertTrue(self.h.alive())
        self.assertEqual(oct(os.stat(self.h.sock).st_mode & 0o777), "0o600", "the socket is only ours")
        sz = self.h.call("size")
        self.assertGreater(sz["w"], 0)
        self.assertIn("accessibility", self.h.call("perms"))
        self.assertIsInstance(self.h.call("windows")["windows"], list)
        self.assertIsNone(self.h.call("status")["stopped"])
        with self.assertRaises(D.HelperError):
            self.h.call("no-such-command")
        self.h.call("stop", why="测试停止")
        self.assertEqual(self.h.call("status")["stopped"], "测试停止")
        with self.assertRaises(D.Stopped):
            self.h.call("move", x=10, y=10)                              # stopped: refused before anything moves

    def test_it_quits_with_its_parent(self):
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        d = tempfile.mkdtemp(prefix="cch-", dir="/tmp")
        h = D.MacHelper(d)
        p = subprocess.Popen([os.path.join(D.APP, "Contents", "MacOS", "ccfree-computer"), "--socket", h.sock,
                              "--parent", str(parent.pid), "--no-ui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.time() + 10
            while time.time() < end and not h.alive():
                time.sleep(0.1)
            self.assertTrue(h.alive())
            parent.kill()
            parent.wait(5)
            self.assertEqual(p.wait(10), 0, "computer control off / engine gone: the helper goes too")
            self.assertFalse(os.path.exists(h.sock))
        finally:
            if p.poll() is None:
                p.kill()
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
