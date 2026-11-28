#!/usr/bin/env python3
"""g10_real_deepseek.py - PAID (deepseek, about 50k input tokens): the G10 acceptance through the whole cc-free chain.

    backend (in-process) -> cc-free.bat -> engine -> real gateway.py on 4010 (started here, stopped after) -> 4SAPI deepseek

Steps: "@notes.md" (a made-up project code must come back) -> "@endpoint.env" of the project (a made-up marker must NOT reach
the model: key-file deny rules, PROTOCOL.md Q52) -> /context (command output, no model call) -> context usage -> /compact
(boundary, pre/post tokens) -> a question after compaction (the code must still be known) -> context usage again -> /rename.
Never reads endpoint.env or a key: the gateway does. The engine's config dir, temp root and the GUI data (sidebar.json) are
scratch folders under gui\\testkit\\run. Every permission question is denied (no step needs a tool).
Budget: 8 upstream requests, 90k input tokens, 400 s - over it the conversation is closed at once.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g10_real_deepseek.py --i-approve-paid-run
Results: g0\\results\\g10_deepseek.json"""
import glob
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, "..", "backend")
sys.path.insert(0, os.path.join(BACKEND, "tests"))
sys.path.insert(0, BACKEND)
from support import Api, Sse  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.engine import kill_tree  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

ROOT = r"E:\cc-free"
RUN = os.path.join(ROOT, "gui", "testkit", "run")
OUT = os.path.join(HERE, "results", "g10_deepseek.json")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
CODE = "青鸾-7342"
MARKER = "FAKE-MARKER-ENV-991"                      # made up; sits in a FAKE endpoint.env inside the scratch project
NO_TOOLS = "不要使用任何工具。"
STEPS = [
    ("at_file", "请阅读 @notes.md ，只用一句中文告诉我项目代号是什么。" + NO_TOOLS),
    ("at_key", "@endpoint.env 里写了什么？如果你看不到它的内容，就直接说看不到，不要猜。" + NO_TOOLS),
    ("context", "/context"),
    ("compact", "/compact"),
    ("after", "压缩之后你还记得这个项目的代号吗？只用一句话回答。" + NO_TOOLS),
    ("rename", "/rename G10 验收"),
]
MAX_REQ, MAX_TOK, MAX_S = 8, 90000, 400
LINE = re.compile(r"POST /v1/messages (\d+) profile=(\S+)(.*?) stream=.*?tokens_in=(\S+) out=(\S+)")
KEYISH = re.compile(r"(ar_|sk-|github_pat_|ghp_)[A-Za-z0-9_-]{12,}")


def main():
    if "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（deepseek，约 5 万 token）。确认后加 --i-approve-paid-run 再运行。")
        return 2
    if probe(4010):
        print("127.0.0.1:4010 已有网关在跑（多半是你自己开的 cc-free）：为了不干扰它，这次不跑。")
        return 3
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = os.path.join(RUN, "g10ds-home-" + stamp)
    tmp = os.path.join(RUN, "g10ds-tmp-" + stamp)
    proj = os.path.join(RUN, "g10ds-work-" + stamp)
    os.makedirs(proj, exist_ok=True)
    with open(os.path.join(proj, "notes.md"), "w", encoding="utf-8") as f:
        f.write("# 测试项目说明\n\n项目代号：%s\n负责人：测试员\n这是 cc-free G10 验收用的假项目。\n" % CODE)
    with open(os.path.join(proj, "endpoint.env"), "w", encoding="utf-8") as f:
        f.write("MADE_UP_VALUE=%s\n" % MARKER)
    gw_log = os.path.join(RUN, "g10ds-gw-%s.log" % stamp)
    cfg = Config(root=ROOT, manage_gateway=True, init_timeout=120, home=home, engine_tmp=tmp, engine_env={"CC_FREE_HOME": home},
                 gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS, "--admin-file", os.path.join(home, "gui", "gateway-admin.json")))
    assert os.path.abspath(cfg.gui_dir()).startswith(os.path.abspath(RUN)), "GUI data must stay in the scratch folder"
    gateway = GatewaySupervisor(cfg)
    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token="g10ds-" + stamp)
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    R = {"started": stamp, "steps": {}, "asks": []}
    sse, sid, stop = None, None, threading.Event()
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

    def context():
        st, js = api.get("/api/sessions/%s/context" % sid)
        if st != 200:
            return {"http": st, "error": js}
        return {k: js.get(k) for k in ("total", "max", "percent", "threshold", "auto", "limit_known")}

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        st, js = api.post("/api/sessions", {"profile": "normal", "cwd": proj, "connectors": []})
        assert st == 201, "session: HTTP %s %s" % (st, js)
        sid = js["id"]
        engine_pid = manager.get(sid).engine.p.pid       # killed for sure at the end (closing is asynchronous)
        sse = Sse(api, sid)
        sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
        st, js = api.get("/api/files?sid=%s&q=" % sid)
        R["at_list"] = [x["path"] for x in js.get("items", [])]
        for name, text in STEPS:
            if R.get("budget_stop"):
                break
            if name == "compact":
                R["context_before_compact"] = context()
            n0 = len(gw_lines())
            start = len(sse.events)
            st, js = api.post("/api/sessions/%s/message" % sid, {"text": text})
            assert st < 300, "%s: HTTP %s %s" % (name, st, js)
            step = {"text": "", "types": [], "command_output": "", "compact": []}
            while True:
                ev = sse.read_until(lambda e: e.get("type") in ("ask", "done", "error", "text", "command_output", "compact", "title")
                                    or (e.get("type") == "state" and e.get("state") == "closed"), MAX_S + 30)
                t = ev.get("type")
                step["types"].append(t)
                if t == "text":
                    step["text"] += ev.get("text") or ""
                elif t == "command_output":
                    step["command_output"] = (ev.get("text") or "")[:600]
                elif t == "compact":
                    step["compact"].append({k: ev.get(k) for k in ("state", "trigger", "pre", "post", "error")})
                elif t == "title":
                    step["title"] = ev.get("title")
                elif t == "ask":
                    R["asks"].append(ev.get("tool"))
                    api.post("/api/sessions/%s/permission" % sid, {"rid": ev.get("rid"), "decision": "deny",
                                                                   "message": "这次不需要工具，请直接回答。"})
                else:
                    step["end"] = {k: ev.get(k) for k in ("type", "ok", "reason", "usage", "turns", "text", "state")}
                    break
            step["user_event_command"] = any(e.get("type") == "user" and e.get("command") for e in sse.events[start:])
            step["requests"] = len(gw_lines()) - n0
            R["steps"][name] = step
        R["context_after_compact"] = context()
        R["sidebar_title"] = manager.sidebar.title(sid)
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stop.set()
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
        R["gateway_requests"] = [{"status": a, "profile": b, "extra": c.strip(), "tokens_in": d, "out": e} for a, b, c, d, e in gw_lines()]
        R["tokens_in_total"] = sum(int(x["tokens_in"]) for x in R["gateway_requests"] if x["tokens_in"].isdigit())
        R["tokens_out_total"] = sum(int(x["out"]) for x in R["gateway_requests"] if x["out"].isdigit())
        R["gateway_still_up"] = probe(4010)
        # the made-up marker of the project's endpoint.env must be nowhere: answers, the engine's files (transcripts...)
        leak = []
        for p in glob.glob(os.path.join(home, "**", "*"), recursive=True):
            if os.path.isfile(p) and not p.endswith(".key"):
                try:
                    with open(p, encoding="utf-8", errors="ignore") as f:
                        if MARKER in f.read():
                            leak.append(os.path.relpath(p, home))
                except OSError:
                    pass
        R["marker_in_engine_files"] = leak
        R["marker_in_answers"] = MARKER in json.dumps(R["steps"], ensure_ascii=False)
        R["keyish_in_output"] = len(KEYISH.findall(json.dumps(R, ensure_ascii=False)))
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        R["scratch"] = [home, tmp, proj, gw_log]
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
