#!/usr/bin/env python3
"""g9_real_glm.py - PAID (about 0.05 USD): G9 acceptance with the REAL GLM driving the REAL desktop through cc-free.

    backend (in-process) -> cc-free.bat -> engine -> real gateway.py on 4010 (started here, stopped after) -> AnonRouter
    engine -> cc-free's computer_mcp.py (real desktop, red bar, Ctrl+Alt+Q stop)

Task for the model: open Notepad, write one line, save it as <scratch dir>\\g9-glm.txt. Permission mode 手动 (default):
every computer step comes to this script as a card and is allowed; request_access is allowed only for Notepad; every other
tool (Write, Bash, ...) is denied, so the file can only come from Notepad. Never reads endpoint.env or a key (the gateway
does, from the real keys folder). Budget: 20 upstream requests, 450k input tokens, 300 s - over any of them the
conversation is closed. Afterwards the Notepad window showing the saved file is closed (WM_CLOSE, nothing unsaved).

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g9_real_glm.py --i-approve-paid-run
Results: g0\\results\\g9_glm.json (no screenshots in it)."""
import ctypes
import json
import os
import re
import sys
import threading
import time
import traceback
from ctypes import wintypes as W

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, "..", "backend")
sys.path.insert(0, os.path.join(BACKEND, "tests"))
sys.path.insert(0, BACKEND)
sys.path.insert(0, os.path.join(HERE, "..", "computer"))
from support import Api, Sse  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.engine import kill_tree  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402
from desktop import app_id  # noqa: E402

ROOT = r"E:\cc-free"
RUN = os.path.join(ROOT, "gui", "testkit", "run")
OUT = os.path.join(HERE, "results", "g9_glm.json")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
LINE_TEXT = "cc-free G9 验收：GLM 在记事本里写下了这一行。"
MAX_REQ, MAX_TOK, MAX_S = 20, 450000, 300
LINE = re.compile(r"POST /v1/messages (\d+) profile=(\S+)(.*?) stream=.*?tokens_in=(\S+) out=(\S+)")
KEYISH = re.compile(r"(ar_|sk-|github_pat_|ghp_)[A-Za-z0-9_-]{12,}")


def close_notepad_with(name):
    """WM_CLOSE to visible top-level windows whose title mentions the saved file (the file is saved: nothing is lost)."""
    u = ctypes.windll.user32
    hits = []
    proc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    def cb(h, _):
        if u.IsWindowVisible(h):
            buf = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, buf, 512)
            if name in buf.value:
                hits.append(buf.value)
                u.PostMessageW(h, 0x0010, 0, 0)
        return True
    u.EnumWindows(proc(cb), 0)
    return hits


def main():
    if "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（GLM，约 20–40 万 token）。确认后加 --i-approve-paid-run 再运行。")
        return 2
    if probe(4010):
        print("127.0.0.1:4010 已有网关在跑（多半是你自己开的 cc-free）：为了不干扰它，这次不跑。")
        return 3
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = os.path.join(RUN, "g9glm-home-" + stamp)
    proj = os.path.join(RUN, "g9glm-work-" + stamp)
    os.makedirs(proj, exist_ok=True)
    target = os.path.join(proj, "g9-glm.txt")
    prompt = ("请用电脑操控工具完成：打开记事本（notepad），新建一个空白文档，输入这一行文字：%s\n"
              "然后按 Ctrl+S，在保存对话框的文件名框里输入完整路径 %s 并回车保存。保存后截图确认窗口标题里出现 g9-glm.txt，"
              "然后用一句话告诉我结果。只用电脑操控工具（mcp__computer__*），不要用 Write、Bash 等文件或命令工具。"
              "动作之间尽量少截图，必要时再截。" % (LINE_TEXT, target))
    gw_log = os.path.join(RUN, "g9glm-gw-%s.log" % stamp)
    cfg = Config(root=ROOT, manage_gateway=True, init_timeout=120, engine_env={"CC_FREE_HOME": home},
                 gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS, "--admin-file", os.path.join(home, "gui", "gateway-admin.json")))
    gateway = GatewaySupervisor(cfg)
    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token="g9glm-" + stamp)
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    R = {"started": stamp, "prompt": prompt, "steps": [], "asks": [], "text": ""}
    sse, sid, stop, names = None, None, threading.Event(), {}
    engine_pid = None

    def gw_lines():
        try:
            with open(gw_log, encoding="utf-8", errors="replace") as f:
                return [m.groups() for m in map(LINE.search, f) if m]
        except OSError:
            return []

    def watchdog():
        t0 = time.time()
        while not stop.wait(1.0):
            ls = gw_lines()
            tok = sum(int(x[3]) for x in ls if x[3].isdigit())
            if (len(ls) > MAX_REQ or tok > MAX_TOK or time.time() - t0 > MAX_S) and sid and not R.get("budget_stop"):
                R["budget_stop"] = "requests=%d tokens_in=%d secs=%d" % (len(ls), tok, time.time() - t0)
                try:
                    api.json("DELETE", "/api/sessions/" + sid)
                except Exception:                             # noqa: BLE001
                    pass

    threading.Thread(target=watchdog, daemon=True).start()
    t0 = time.time()
    try:
        st, js = api.post("/api/sessions", {"profile": "glm", "cwd": proj, "connectors": []})
        assert st == 201, "session: HTTP %s %s" % (st, js)
        sid = js["id"]
        engine_pid = manager.get(sid).engine.p.pid       # killed for sure at the end (closing is asynchronous)
        sse = Sse(api, sid)
        sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
        st, js = api.post("/api/sessions/%s/connectors" % sid, {"connectors": ["computer"]})
        assert js.get("connectors") == ["computer"], "computer connector: %s" % js
        st, js = api.post("/api/sessions/%s/message" % sid, {"text": prompt})
        assert st < 300, "message: HTTP %s %s" % (st, js)
        while True:
            ev = sse.read_until(lambda e: e.get("type") in ("ask", "done", "error", "text", "tool", "tool_result", "notice")
                                or (e.get("type") == "state" and e.get("state") == "closed"), MAX_S + 30)
            t = ev.get("type")
            if t == "text":
                R["text"] += ev.get("text") or ""
            elif t == "tool":
                names[ev.get("id")] = ev.get("name")
            elif t == "notice":
                R.setdefault("notices", []).append(ev.get("text"))
            elif t == "tool_result":
                out = ev.get("out") or {}
                R["steps"].append({"tool": names.get(ev.get("id")), "ok": ev.get("ok"),
                                   "said": (out.get("text") or "")[:160], "images": len(out.get("images") or [])})
            elif t == "ask":
                tool, inp = ev.get("tool") or "", ev.get("input") or {}
                if tool == "mcp__computer__request_access":
                    apps = inp.get("apps") if isinstance(inp.get("apps"), list) else [inp.get("apps")]
                    ok = bool(apps) and all(app_id(str(a)) == "notepad" for a in apps)
                    body = {"decision": "allow"} if ok else {"decision": "deny", "message": "这次只授权记事本（notepad）。"}
                elif tool.startswith("mcp__computer__"):
                    body = {"decision": "allow"}
                else:
                    body = {"decision": "deny", "message": "这次只能用电脑操控工具，请在记事本里完成。"}
                R["asks"].append({"tool": tool, "input": {k: v for k, v in inp.items() if k != "text"} if tool.endswith("__type") else inp,
                                  "decision": body["decision"]})
                api.post("/api/sessions/%s/permission" % sid, dict(body, rid=ev.get("rid")))
            else:
                R["end"] = {k: ev.get(k) for k in ("type", "ok", "reason", "usage", "text", "state")}
                break
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stop.set()
        R["seconds"] = round(time.time() - t0, 1)
        try:
            with open(target, encoding="utf-8-sig") as f:
                R["saved_text"] = f.read()
        except OSError as e:
            R["saved_text"] = None
            R["saved_error"] = str(e)
        R["saved_ok"] = bool(R["saved_text"]) and LINE_TEXT in R["saved_text"]
        if sid:
            try:
                api.json("DELETE", "/api/sessions/" + sid)
            except Exception:                                 # noqa: BLE001
                pass
        manager.close_all()                                   # stops the gateway this script started
        if engine_pid:
            time.sleep(1.0)
            kill_tree(engine_pid)                             # never leave an engine running behind us
        httpd.shutdown()
        httpd.server_close()
        if sse:
            sse.close()
        time.sleep(0.5)
        R["closed_windows"] = close_notepad_with("g9-glm")
        ls = gw_lines()
        R["gateway_requests"] = [{"status": a, "profile": b, "extra": c.strip(), "tokens_in": d, "out": e} for a, b, c, d, e in ls]
        R["totals"] = {"requests": len(ls), "tokens_in": sum(int(x[3]) for x in ls if x[3].isdigit()),
                       "tokens_out": sum(int(x[4]) for x in ls if x[4].isdigit())}
        R["gateway_still_up"] = probe(4010)
        R["keyish_in_output"] = len(KEYISH.findall(json.dumps(R, ensure_ascii=False)))
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
