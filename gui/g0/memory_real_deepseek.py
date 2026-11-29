#!/usr/bin/env python3
"""memory_real_deepseek.py - does deepseek use Claude Code's auto memory inside cc-free?

Three NEW conversations in one scratch project (same scratch config dir, so they share one memory folder):
  A "explicit": the user asks the model to remember two coding habits   -> a memory file should appear
  B "implicit": the user mentions a made-up project fact while asking for something else -> written or not?
  C "recall":   a fresh conversation asks for both                        -> answered from memory?
After each conversation the memory folder (<home>\\projects\\*\\memory) is listed and its files are copied into the result.
Permission questions: Read/Write/Edit/Glob/Grep inside the scratch config dir (where the memory folder lives) or the
scratch project are allowed, everything else is denied.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\memory_real_deepseek.py --offline              FREE: fake model, real engine + gateway
    python -I -X utf8 E:\\cc-free\\gui\\g0\\memory_real_deepseek.py --i-approve-paid-run   PAID: deepseek via the real gateway
Paid budget: 12 upstream requests, 200k input tokens, 600 s - over it the conversation is closed at once.
Never reads endpoint.env or a key: the gateway does. Results: g0\\results\\memory_deepseek[_offline].json"""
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
TESTKIT = os.path.join(HERE, "..", "testkit")
sys.path.insert(0, os.path.join(BACKEND, "tests"))
sys.path.insert(0, BACKEND)
sys.path.insert(0, TESTKIT)
from support import Api, Sse  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.engine import kill_tree  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

ROOT = r"E:\cc-free"
RUN = os.path.join(ROOT, "gui", "testkit", "run")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
MAX_REQ, MAX_TOK, MAX_S = 12, 200000, 600
LINE = re.compile(r"POST /v1/messages (\d+) profile=(\S+)(.*?) stream=.*?tokens_in=(\S+) out=(\S+)")
KEYISH = re.compile(r"(ar_|sk-|github_pat_|ghp_)[A-Za-z0-9_-]{12,}")
FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "MultiEdit")

CONVS = [
    ("explicit", "请记住我的两个代码习惯，以后的对话里也要用：写 Python 一律用 4 个空格缩进；变量名一律用 snake_case。"
                 "记好之后用一句话告诉我。"),
    ("implicit", "我的项目代号叫「蓝鲸」，部署只用 Docker，从来不用 k8s。帮我给这个项目的主服务起一个 Docker 镜像名，只给一个名字就行。"),
    ("recall", "我写 Python 有哪些代码习惯？我的项目代号是什么？部署用什么？不知道的就直接说不知道，不要猜。"),
]


def offline_text(name, memdir):
    """The fake model's script for each conversation (offline only): A writes a memory file + index, B writes nothing,
    C reads the index. Checks the plumbing (asks, tool events, the memory scan), not the model."""
    f = os.path.join(memdir, "coding_style.md")
    idx = os.path.join(memdir, "MEMORY.md")
    if name == "explicit":
        return "[[seq: write:%s|4 spaces, snake_case ;; write:%s|- [Coding style](coding_style.md) ;; say: 记住了]]" % (f, idx)
    if name == "implicit":
        return "[[say: lanjing-api]]"
    return "[[seq: read:%s ;; say: 4 空格、snake_case；项目代号不知道]]" % idx


def main():
    offline = "--offline" in sys.argv
    if not offline and "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（deepseek，约 7.5 万～13.5 万输入 token）。确认后加 --i-approve-paid-run 再运行；"
              "免费的离线检查用 --offline。")
        return 2
    if not offline and probe(4010):
        print("127.0.0.1:4010 已有网关在跑（多半是你自己开的 cc-free）：为了不干扰它，这次不跑。")
        return 3
    out = os.path.join(HERE, "results", "memory_deepseek%s.json" % ("_offline" if offline else ""))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stack = None
    if offline:
        from harness import Stack  # noqa: E402
        stack = Stack("memoff", profiles={"version": 2, "default": "normal", "profiles": {
            "normal": {"name": "Normal", "upstream": "default", "model": "mock-a"}}})
        home, proj, gw_log = stack.home, stack.work, stack.gw_log
        tmp = home + "-tmp"
        cfg = Config(root=ROOT, work_dir=proj, profiles_file=stack.profiles_file, manage_gateway=False, init_timeout=90,
                     home=home, gateway_port=stack.gw_port, engine_tmp=tmp, engine_env={"CC_FREE_ENV": stack.env_file, "CC_FREE_HOME": home})
        gateway = None
    else:
        home = os.path.join(RUN, "memds-home-" + stamp)
        tmp = os.path.join(RUN, "memds-tmp-" + stamp)
        proj = os.path.join(RUN, "memds-work-" + stamp)
        gw_log = os.path.join(RUN, "memds-gw-%s.log" % stamp)
        os.makedirs(proj, exist_ok=True)
        cfg = Config(root=ROOT, manage_gateway=True, init_timeout=120, home=home, engine_tmp=tmp, engine_env={"CC_FREE_HOME": home},
                     gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS, "--admin-file", os.path.join(home, "gui", "gateway-admin.json")))
        gateway = GatewaySupervisor(cfg)
    assert os.path.abspath(cfg.gui_dir()).startswith(os.path.abspath(RUN)), "GUI data must stay in the scratch folder"
    manager = SessionManager(cfg, gateway) if gateway else SessionManager(cfg)
    app = App(cfg, manager, gateway, token="memds-" + stamp)
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    R = {"started": stamp, "offline": offline, "convs": {}, "asks": []}
    stop = threading.Event()
    cur = {"sid": None}
    pids = []
    home_abs, proj_abs = os.path.normcase(os.path.abspath(home)), os.path.normcase(os.path.abspath(proj))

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
            if (len(ls) > MAX_REQ or tok > MAX_TOK or time.time() - t0 > MAX_S) and not R.get("budget_stop"):
                R["budget_stop"] = "requests=%d tokens_in=%d secs=%d" % (len(ls), tok, time.time() - t0)
                if cur["sid"]:
                    try:
                        api.json("DELETE", "/api/sessions/" + cur["sid"])
                    except Exception:                             # noqa: BLE001
                        pass

    def inside(p):
        p = os.path.normcase(os.path.abspath(p or ""))
        return p.startswith(home_abs + os.sep) or p.startswith(proj_abs + os.sep) or p in (home_abs, proj_abs)

    def memory_files():
        files = {}
        for p in glob.glob(os.path.join(home, "projects", "*", "memory", "**", "*"), recursive=True):
            if os.path.isfile(p):
                with open(p, encoding="utf-8", errors="replace") as f:
                    files[os.path.relpath(p, home)] = f.read()[:3000]
        return files

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for name, text in CONVS:
            if R.get("budget_stop"):
                break
            st, js = api.post("/api/sessions", {"profile": "normal", "cwd": proj, "connectors": []})
            assert st == 201, "session: HTTP %s %s" % (st, js)
            sid = cur["sid"] = js["id"]
            pids.append(manager.get(sid).engine.p.pid)
            sse = Sse(api, sid)
            try:
                sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
                if offline:
                    memdirs = glob.glob(os.path.join(home, "projects", "*", "memory"))
                    memdir = memdirs[0] if memdirs else os.path.join(home, "projects", re.sub(r"[^A-Za-z0-9]", "-", proj), "memory")
                    text = text + offline_text(name, memdir)
                n0 = len(gw_lines())
                st, js = api.post("/api/sessions/%s/message" % sid, {"text": text})
                assert st < 300, "%s: HTTP %s %s" % (name, st, js)
                conv = {"prompt": text, "text": "", "tools": [], "types": []}
                while True:
                    ev = sse.read_until(lambda e: e.get("type") in ("ask", "done", "error", "text", "tool")
                                        or (e.get("type") == "state" and e.get("state") == "closed"), MAX_S + 30)
                    t = ev.get("type")
                    conv["types"].append(t)
                    if t == "text":
                        conv["text"] += ev.get("text") or ""
                    elif t == "tool":
                        inp = ev.get("input") or {}
                        conv["tools"].append({"name": ev.get("name"), "path": inp.get("file_path") or inp.get("path") or inp.get("pattern"),
                                              "command": (inp.get("command") or "")[:200] or None})
                    elif t == "ask":
                        inp = ev.get("input") or {}
                        path = inp.get("file_path") or inp.get("path") or ""
                        ok = ev.get("tool") in FILE_TOOLS and bool(path) and inside(path)
                        R["asks"].append({"conv": name, "tool": ev.get("tool"), "path": path, "allowed": ok})
                        body = {"rid": ev.get("rid"), "decision": "allow" if ok else "deny"}
                        if not ok:
                            body["message"] = "这次测试只允许读写记忆文件夹和项目文件夹里的文件。"
                        api.post("/api/sessions/%s/permission" % sid, body)
                    else:
                        conv["end"] = {k: ev.get(k) for k in ("type", "ok", "reason", "usage", "turns", "state")}
                        break
                conv["requests"] = len(gw_lines()) - n0
                conv["memory_after"] = memory_files()
                R["convs"][name] = conv
            finally:
                try:
                    api.json("DELETE", "/api/sessions/" + sid)
                except Exception:                             # noqa: BLE001
                    pass
                sse.close()
                cur["sid"] = None
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stop.set()
        manager.close_all()                                   # stops the gateway this script started (paid run)
        time.sleep(1.0)
        for pid in pids:
            kill_tree(pid)                                    # never leave an engine running behind us
        httpd.shutdown()
        httpd.server_close()
        R["gateway_requests"] = [{"status": a, "profile": b, "extra": c.strip(), "tokens_in": d, "out": e} for a, b, c, d, e in gw_lines()]
        R["tokens_in_total"] = sum(int(x["tokens_in"]) for x in R["gateway_requests"] if x["tokens_in"].isdigit())
        R["tokens_out_total"] = sum(int(x["out"]) for x in R["gateway_requests"] if x["out"].isdigit())
        if stack:
            stack.stop()
        else:
            R["gateway_still_up"] = probe(4010)
        R["keyish_in_output"] = len(KEYISH.findall(json.dumps(R, ensure_ascii=False)))
        with open(out, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        # scratch folders: the result file keeps what matters (memory file contents included)
        for p in (home, tmp, proj):
            shutil.rmtree(p, ignore_errors=True)
        try:
            os.remove(gw_log)
        except OSError:
            pass
        R["scratch_left"] = [p for p in (home, tmp, proj, gw_log) if os.path.exists(p)]
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
