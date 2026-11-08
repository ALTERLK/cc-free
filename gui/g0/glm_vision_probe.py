#!/usr/bin/env python3
"""glm_vision_probe.py - PAID (about 15k input tokens, ~0.3 US cent): does z-ai/glm-5.3-flash-uncensored on AnonRouter
accept an image? (The G9 real run got 400 model_not_vision although AnonRouter's catalog lists vision.) One message with a
small JPEG drawn here (a red circle and the number 7; nothing from the screen), the format computer_mcp uses.

    backend (in-process) -> cc-free.bat -> engine -> real gateway.py on 4010 (started here, stopped after) -> AnonRouter

Never reads endpoint.env or a key: the gateway does, from the real keys folder. The engine's config dir and the gateway's
admin file are scratch folders under gui\\testkit\\run, so nothing lands in the real conversation list. Every permission
question is denied (the question needs no tools). Budget: 3 upstream requests, 60k input tokens, 240 s.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\glm_vision_probe.py --i-approve-paid-run
Results: g0\\results\\glm_real.json"""
import json
import os
import re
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
OUT = os.path.join(HERE, "results", "glm_vision.json")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
PROMPT = "不要使用任何工具，用一句中文回答：图里有什么颜色的什么形状？写着哪个数字？"
MAX_REQ, MAX_TOK, MAX_S = 2, 40000, 180
LINE = re.compile(r"POST /v1/messages (\S+) profile=(\S+)(.*?) stream=\S+(?:.*?tokens_in=(\S+) out=(\S+))?(?:.*?:: (.*))?")
KEYISH = re.compile(r"(ar_|sk-|github_pat_|ghp_)[A-Za-z0-9_-]{12,}")


def picture():
    import base64
    import io
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (320, 200), "white")
    d = ImageDraw.Draw(im)
    d.ellipse([30, 40, 150, 160], fill=(220, 30, 30))
    try:
        font = ImageFont.truetype("arial.ttf", 110)
    except OSError:
        font = ImageFont.load_default()
    d.text((200, 40), "7", fill=(0, 0, 0), font=font)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85)
    return base64.b64encode(b.getvalue()).decode("ascii")


def main():
    if "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（GLM，约 1.5 万 token）。确认后加 --i-approve-paid-run 再运行。")
        return 2
    if probe(4010):
        print("127.0.0.1:4010 已有网关在跑（多半是你自己开的 cc-free）：为了不干扰它，这次不跑。")
        return 3
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = os.path.join(RUN, "vprobe-home-" + stamp)
    proj = os.path.join(RUN, "vprobe-work-" + stamp)
    os.makedirs(proj, exist_ok=True)
    gw_log = os.path.join(RUN, "vprobe-gw-%s.log" % stamp)
    cfg = Config(root=ROOT, manage_gateway=True, init_timeout=120, engine_env={"CC_FREE_HOME": home},
                 gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS, "--admin-file", os.path.join(home, "gui", "gateway-admin.json")))
    gateway = GatewaySupervisor(cfg)
    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token="vprobe-" + stamp)
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    R = {"started": stamp, "prompt": PROMPT, "asks": [], "text": "", "thinking_chars": 0}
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
            tok = sum(int(x[3]) for x in ls if (x[3] or "").isdigit())
            if (len(ls) > MAX_REQ or tok > MAX_TOK or time.time() - t0 > MAX_S) and sid and not R.get("budget_stop"):
                R["budget_stop"] = "requests=%d tokens_in=%d secs=%d" % (len(ls), tok, time.time() - t0)
                try:
                    api.json("DELETE", "/api/sessions/" + sid)
                except Exception:                             # noqa: BLE001
                    pass

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        st, js = api.post("/api/sessions", {"profile": "glm", "cwd": proj, "connectors": []})
        assert st == 201, "session: HTTP %s %s" % (st, js)
        sid = js["id"]
        engine_pid = manager.get(sid).engine.p.pid       # killed for sure at the end (closing is asynchronous)
        sse = Sse(api, sid)
        sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
        st, js = api.post("/api/sessions/%s/message" % sid, {"text": PROMPT, "images": [{"media_type": "image/jpeg", "data": picture()}]})
        assert st < 300, "message: HTTP %s %s" % (st, js)
        while True:
            ev = sse.read_until(lambda e: e.get("type") in ("ask", "done", "error", "text", "thinking")
                                or (e.get("type") == "state" and e.get("state") == "closed"), MAX_S + 30)
            t = ev.get("type")
            if t == "text":
                R["text"] += ev.get("text") or ""
            elif t == "thinking":
                R["thinking_chars"] += len(ev.get("text") or "")
            elif t == "ask":
                R["asks"].append(ev.get("tool"))
                api.post("/api/sessions/%s/permission" % sid, {"rid": ev.get("rid"), "decision": "deny",
                                                               "message": "这次不需要工具，请直接回答。"})
            else:
                R["end"] = {k: ev.get(k) for k in ("type", "ok", "reason", "usage", "text", "state")}
                break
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
        R["gateway_requests"] = [{"status": a, "profile": b, "extra": c.strip(), "tokens_in": d, "out": e, "error": (f or "")[:300]} for a, b, c, d, e, f in gw_lines()]
        R["gateway_still_up"] = probe(4010)
        R["keyish_in_output"] = len(KEYISH.findall(json.dumps(R, ensure_ascii=False)))
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
