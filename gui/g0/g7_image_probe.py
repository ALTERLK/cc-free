"""G7 probe (free, offline): what the real engine sends upstream for a user message that carries a picture.
Real engine + real gateway + fake upstream; prints the request shape the gateway got (Anthropic side, from a dump) and
what the fake model received."""
import json
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(GUI, "backend"))
sys.path.insert(0, os.path.join(GUI, "backend", "tests"))
sys.path.insert(0, os.path.join(GUI, "testkit"))
from harness import ROOT, Stack  # noqa: E402
from support import Api, Sse  # noqa: E402
from ccgui.config import Config  # noqa: E402
from ccgui.manager import SessionManager  # noqa: E402
from ccgui.server import App, make_server  # noqa: E402

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
PROFILES = {"version": 2, "default": "normal", "vision": "seer", "profiles": {
    "normal": {"name": "Normal", "upstream": "default", "model": "mock-a"},
    "seer": {"name": "Seer", "upstream": "default", "model": "mock-v", "vision": True}}}


def main():
    stack = Stack("g7img", profiles=PROFILES)
    # the same gateway again, with --dump (request bodies -> gateway\dump.jsonl, removed below; test prompts only, no keys)
    args = stack.gw.args + ["--dump"]
    stack.gw.terminate()
    stack.gw.wait(10)
    stack.gw = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000,
                                env=dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost"))
    stack._wait_gateway()
    dump = os.path.join(ROOT, "gateway", "dump.jsonl")
    cfg = Config(root=ROOT, work_dir=stack.work, profiles_file=stack.profiles_file, manage_gateway=False, init_timeout=90,
                 home=stack.home, engine_env={"CC_FREE_ENV": stack.env_file, "CC_FREE_HOME": stack.home})
    manager = SessionManager(cfg)
    app = App(cfg, manager, None, token="probe-token")
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    api = Api(app)
    out = {}
    try:
        assert api.login("probe-token")
        st, js = api.post("/api/sessions", {"cwd": stack.work})
        sid = js["id"]
        sse = Sse(api, sid)
        sse.read_until(lambda e: e["type"] == "state" and e["state"] == "idle", 90)
        stack.fake.reset()
        st, r = api.post("/api/sessions/%s/message" % sid, {"text": "what is in the picture?", "client_id": "00000000-0000-4000-8000-00000000f001",
                                                             "images": [{"media_type": "image/png", "data": PNG}]})
        out["post"] = [st, r]
        sse.read_until(lambda e: e["type"] == "done", 90)
        out["requests"] = [{k: r.get(k) for k in ("model", "roles", "images")} for r in stack.fake.main_requests()]
        with open(stack.gw_log, encoding="utf-8") as f:
            out["gw_log"] = [l.rstrip()[:240] for l in f if "POST" in l]
        with open(dump, encoding="utf-8") as f:
            rows = [json.loads(l) for l in f]
        def kinds(c):
            return [b.get("type") for b in c] if isinstance(c, list) else "str"
        out["anthropic_messages"] = [[(m.get("role"), kinds(m.get("content"))) for m in r["anthropic"].get("messages") or []]
                                     for r in rows if r["anthropic"].get("tools")]
        # the engine's own transcript row of that message
        for base, _, files in os.walk(os.path.join(stack.home, "projects")):
            for fn in files:
                if fn.endswith(".jsonl"):
                    with open(os.path.join(base, fn), encoding="utf-8") as f:
                        for line in f:
                            d = json.loads(line)
                            if d.get("type") == "user":
                                c = (d.get("message") or {}).get("content")
                                out.setdefault("transcript_user_rows", []).append(
                                    [b.get("type") for b in c] if isinstance(c, list) else "str")
    finally:
        manager.close_all()
        httpd.shutdown()
        httpd.server_close()
        stack.stop()
        if os.path.exists(dump):
            os.remove(dump)
    print(json.dumps(out, ensure_ascii=False, indent=1)[:6000])


if __name__ == "__main__":
    main()
