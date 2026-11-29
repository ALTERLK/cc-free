#!/usr/bin/env python3
"""dev_server.py - the REAL GUI backend + the REAL Claude Code engine + the REAL gateway in front of the OFFLINE fake model,
so the front-end in gui\\web can be looked at (and screenshotted) in a browser. Free: no key, no internet, nothing leaves
127.0.0.1. Everything it writes (engine history included) lives under gui\\testkit\\run\\.

    python -I -X utf8 E:\\cc-free\\gui\\testkit\\dev_server.py [--port 4021] [--token dev-token] [--gateway-down]

Open http://127.0.0.1:<port>/?token=<token> and steer the fake model with directives inside your messages (fake_upstream.py):
    [[say:hello]]   [[bash:dir]]   [[seq: tool:mcp__github__search_issues|{"query": "bug"} ;; say: found]]   [[seq: read:calc.py ;; edit:calc.py|a - b|a + b ;; bash:python -m unittest]]   [[slow:30]]
Stop it with Ctrl+C / Ctrl+Break, or by creating the file  gui\\testkit\\run\\dev.stop  (it then closes the engines and the gateway)."""
import argparse
import io
import zipfile
import json
import os
import re
import signal
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(GUI, "backend"))
from harness import ROOT, RUN, Stack  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402
from fake_mcp import FakeMcp  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.memory import user_dir  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

PROFILES = {"version": 2, "default": "normal", "vision": "seer", "default_effort": "medium",
            "providers": {"default": {"name": "离线假模型"}}, "profiles": {
    "normal": {"name": "离线演示模型", "upstream": "default", "model": "mock-a"},
    "seer": {"name": "看图演示模型", "upstream": "default", "model": "mock-v", "vision": True,
             "effort": ["low", "medium", "high", "xhigh", "max"], "context_window": 1048576, "max_output": 131072,
             "price": [0.14, 0.58]},
    "uncensored": {"name": "Uncensored（演示）", "upstream": "default", "model": "mock-b", "uncensored": True, "tools": "off"},
    "ds": {"name": "DeepSeek 演示（能关思考）", "upstream": "default", "model": "deepseek-v4.1-flash-mock"},
}}
SEED = {
    "calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
    "test_calc.py": ("import unittest\nfrom calc import add, mul\n\n\nclass CalcTests(unittest.TestCase):\n"
                     "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
                     "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n\n\n"
                     "if __name__ == '__main__':\n    unittest.main()\n"),
    "README.md": "# demo\n\nA tiny project for looking at the GUI.\n",
}


class DevGateway:
    """Stands in for the gateway supervisor so the 'gateway is down' chip can be seen: --gateway-down starts it 'down'."""

    def __init__(self, port, down):
        self.port, self.up = port, not down

    def status(self):
        return {"up": self.up, "port": self.port, "started_by_us": False,
                "error": None if self.up else "演示：网关没有运行（点一下标签就会'启动'）"}

    def ensure(self):
        self.up = True
        return self.status()

    def restart(self):                            # G7: Settings -> "重启网关" (the stack's gateway itself keeps running)
        return self.ensure()


def dev_judge(profile, system, user, purpose):
    """DESIGN 9t preview: a stand-in for the auto-mode judge - blocks a push the user did not ask for, allows the rest."""
    action = user.split("<action", 1)[-1]
    asked = user.split("</user_messages>", 1)[0]
    block = "push" in action and "推" not in asked
    if purpose == "judge-fast":
        return {"ok": True, "text": json.dumps({"block": block}), "usage": {"in": 1200, "out": 5}}
    return {"ok": True, "usage": {"in": 1250, "out": 30}, "text": json.dumps(
        {"decision": "block" if block else "allow", "reason": "你没要求推送到远程仓库" if block else "符合你的要求"}, ensure_ascii=False)}


def dev_learn(profile, system, user, purpose):
    """DESIGN 9u preview: a stand-in for the experience learner - a correction about paths gives a rule, others none."""
    sig = user.split("Signals:", 1)[-1].split("New part of the conversation:", 1)[0]
    rules = []
    if "corrected" in sig:
        rules.append({"when": {"keywords": ["路径"], "tools": ["Bash"]}, "do": "在 Bash 里写 Windows 路径用正斜杠，或者加引号",
                      "why": "演示：用户纠正过反斜杠被吃掉"})
    return {"ok": True, "usage": {"in": 2100, "out": 60}, "text": json.dumps({"rules": rules}, ensure_ascii=False)}


def dev_enhance(profile, system, user, purpose):
    """DESIGN 9v preview: a stand-in for the ✨ rewrite - names the files of the project the draft seems to mean."""
    draft = user.rsplit("<draft>", 1)[-1].split("</draft>", 1)[0].strip()
    files = [f for f in ("calc.py", "test_calc.py") if f in user]
    text = "%s\n\n- 相关文件：%s\n- 完成标准：运行 python -m unittest test_calc 全部通过\n- 只改和这件事有关的代码" % (
        draft, "、".join(files) or "（没找到）")
    return {"ok": True, "usage": {"in": 1800, "out": 70},
            "text": json.dumps({"prompt": text, "changes": "点明了文件和完成标准"}, ensure_ascii=False)}


def dev_search_post(url, body, headers, timeout):
    """DESIGN 9w preview: a stand-in search service (博查 / Tavily shape) - nothing leaves the computer."""
    q = body.get("query") or ""
    hits = [{"name": "Python 3.14 发布说明", "url": "https://docs.python.org/3.14/whatsnew/3.14.html", "summary": "关于 %s 的结果（离线替身）" % q,
             "datePublished": "2026-10-07T00:00:00Z"},
            {"name": "unittest 文档", "url": "https://docs.python.org/3/library/unittest.html", "summary": "unittest 的用法"}]
    if "tavily" in url:
        return {"results": [{"title": h["name"], "url": h["url"], "content": h["summary"]} for h in hits]}
    return {"data": {"webPages": {"value": hits}}}


def dev_search_get(url, headers, timeout):
    return {"web": {"results": [{"title": "离线替身结果", "url": "https://example.com/", "description": "Brave / SearXNG 的替身"}]},
            "results": [{"title": "离线替身结果", "url": "https://example.com/", "content": "SearXNG 的替身"}]}


def dev_samples(base):
    """DESIGN 9w preview: folders to install from in Settings -> 技能和插件, and a fake "GitHub" (a marketplace zip)."""
    def put(rel, text):
        path = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, indent=1))
    put("pdf-skill/SKILL.md", "---\nname: pdf-tools\ndescription: 处理 PDF：拆分、合并、提取文字。用户提到 PDF 时使用。\n"
                              "allowed-tools: Read, Bash(python:*)\n---\n\n# PDF tools\n\n用 scripts/split.py 拆分。\n")
    put("pdf-skill/scripts/split.py", "print('split')\n")
    put("demo-plugin/.claude-plugin/plugin.json", {"name": "code-helper", "version": "1.0.0", "description": "格式化、代码审查命令和一个审查子代理"})
    put("demo-plugin/commands/review.md", "---\ndescription: 审查改动\n---\n审查 $ARGUMENTS 的改动。\n")
    put("demo-plugin/agents/reviewer.md", "---\nname: reviewer\ndescription: 代码审查\n---\n你是审查员。\n")
    put("demo-plugin/skills/style-guide/SKILL.md", "---\nname: style-guide\ndescription: 项目代码风格\n---\n用 4 个空格缩进。\n")
    put("demo-plugin/hooks/hooks.json", {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [
        {"type": "command", "command": "python ${CLAUDE_PLUGIN_ROOT}/scripts/fmt.py"}]}]}})
    put("demo-plugin/scripts/fmt.py", "print('fmt')\n")
    put("demo-plugin/.mcp.json", {"mcpServers": {"notes": {"command": "python", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/notes_mcp.py"]}}})
    put("dsh-plugin/package.json", {"name": "@demo/dsh-git-helper", "version": "0.2.0", "description": "Git 提交说明助手",
                                    "main": "dist/index.js", "dsh": {}, "dependencies": {"@deepseek-ai/cordis": "^0.1.5"}})
    put("dsh-plugin/skills/commit-msg/SKILL.md", "---\nname: commit-msg\ndescription: 写提交说明\n---\n按约定式提交写。\n")
    put("dsh-plugin/mcp.json", {"mcpServers": {"git": {"command": "node", "args": ["server.js"]}}})
    put("dsh-plugin/dist/index.js", "export default {}\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("demo-market-abc/.claude-plugin/marketplace.json", json.dumps({"name": "demo-market", "plugins": [
            {"name": "hello", "source": "./plugins/hello", "description": "打招呼的命令"},
            {"name": "far-away", "source": {"source": "github", "repo": "someone/far-plugin"}, "description": "在另一个仓库"}]}))
        z.writestr("demo-market-abc/plugins/hello/.claude-plugin/plugin.json", json.dumps({"name": "hello", "version": "0.1.0"}))
        z.writestr("demo-market-abc/plugins/hello/commands/hi.md", "---\ndescription: say hi\n---\nSay hi to $ARGUMENTS.\n")
    data = buf.getvalue()
    return lambda url, timeout=60: data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4021)
    ap.add_argument("--token", default="dev-token")
    ap.add_argument("--token-delay", type=float, default=0.25, help="seconds between tokens of [[slow:N]]")
    ap.add_argument("--gateway-down", action="store_true")
    a = ap.parse_args()
    stop_file = os.path.join(RUN, "dev.stop")
    os.makedirs(RUN, exist_ok=True)
    if os.path.exists(stop_file):
        os.remove(stop_file)
    stack = Stack("dev", upstream=FakeUpstream(0, name="dev", token_delay=a.token_delay), profiles=PROFILES)
    for name, text in SEED.items():
        with open(os.path.join(stack.work, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    mcp = FakeMcp()                              # G8: a stand-in for GitHub's MCP server (any token is accepted)
    # G9: computer control on a FAKE desktop - the preview never clicks or types on the real screen
    desk = os.path.join(stack.cfg_dir, "desktop.json")
    with open(desk, "w", encoding="utf-8") as fh:
        json.dump({"screen": [2560, 1440], "foreground": 0, "windows": [
            {"app": "notepad", "title": "无标题 - 记事本", "rect": [200, 150, 1400, 900]},
            {"app": "cmd", "title": "cmd", "rect": [1500, 200, 2400, 1000]}]}, fh)
    cfg = Config(root=ROOT, work_dir=stack.work, profiles_file=stack.profiles_file, manage_gateway=False, gateway_port=stack.gw_port, init_timeout=90,
                 engine_env={"CC_FREE_ENV": stack.env_file, "CC_FREE_HOME": stack.home, "GIT_CEILING_DIRECTORIES": RUN}, connector_urls={"github": mcp.url},
                 computer_args=["--fake-desktop", desk, "--fake-log", os.path.join(stack.cfg_dir, "desktop-actions.jsonl")],
                 judge_complete=dev_judge, experience_complete=dev_learn,
                 enhance_complete=dev_enhance, search_post=dev_search_post, search_get=dev_search_get,
                 library_fetch=dev_samples(os.path.join(stack.cfg_dir, "samples")))
    mem = os.path.join(cfg.config_home(), "projects", "E--demo", "memory")      # memory helper: something to look at
    os.makedirs(mem, exist_ok=True)
    for fn, name, typ, desc, body in (
            ("reply-in-chinese.md", "reply-in-chinese", "feedback", "回复都用中文", "回复都用中文。\n\n**Why:** 用户要求。"),
            ("demo-project.md", "demo-project", "project", "演示项目用 Python 3.12，测试放在 tests/", "演示项目用 Python 3.12。")):
        with open(os.path.join(mem, fn), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("---\nname: %s\ndescription: %s\nmetadata:\n  type: %s\n---\n\n%s\n" % (name, desc, typ, body))
    with open(os.path.join(mem, "MEMORY.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("- [Reply in Chinese](reply-in-chinese.md) — 回复用中文\n- [Demo project](demo-project.md) — Python 3.12\n")
    # DESIGN 9u: memory the real engine's project folder and the user-level folder hold, delivered with matching messages
    for folder, notes in ((os.path.join(cfg.config_home(), "projects", re.sub(r"[^A-Za-z0-9]", "-", stack.work), "memory"),
                           [("calc-sub-bug.md", "calc-sub-bug", "project", "calc.py 的 add 以前写成了减法",
                             "calc.py 里 add() 曾经误写成 a - b，test_calc.py 的 test_add 会抓到。")]),
                          (user_dir(cfg.config_home()),
                           [("answer-in-chinese.md", "answer-in-chinese", "user", "用中文回答，结尾给个简短总结", "所有回答用中文。")])):
        os.makedirs(folder, exist_ok=True)
        for fn, name, typ, desc, body in notes:
            with open(os.path.join(folder, fn), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("---\nname: %s\ndescription: %s\nmetadata:\n  type: %s\n---\n\n%s\n" % (name, desc, typ, body))
    manager = SessionManager(cfg)
    if not manager.experience.view()["rules"]:                   # experience: something to look at in Settings
        manager.experience.add_rule({"do": "改 calc.py 之后先跑 python -m unittest test_calc", "when": {"keywords": ["calc"]}})
        manager.experience.add_rule({"do": "删除文件前先列出要删的文件给用户看", "why": "演示：候选"}, source="learned",
                                    status="candidate")
    app = App(cfg, manager, DevGateway(stack.gw_port, a.gateway_down), token=a.token)
    httpd = make_server(app, a.port)
    stop = threading.Event()

    def shutdown(*_):
        stop.set()

    app.shutdown_hook = shutdown                 # Settings -> "退出 cc-free" works here too
    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    print("dev server: http://127.0.0.1:%d/?token=%s" % (app.port, a.token), flush=True)
    print("work dir  : %s" % stack.work, flush=True)
    print("samples   : %s" % os.path.join(stack.cfg_dir, "samples"), flush=True)
    try:
        while not stop.is_set() and not os.path.exists(stop_file):
            time.sleep(0.4)
    finally:
        print("stopping...", flush=True)
        manager.close_all()
        httpd.shutdown()
        httpd.server_close()
        stack.stop()
        mcp.stop()
        if os.path.exists(stop_file):
            os.remove(stop_file)
        print("stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
