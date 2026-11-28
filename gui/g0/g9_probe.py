#!/usr/bin/env python3
"""g9_probe.py - G9 probe (offline, zero cost): a LOCAL stdio MCP server added while the engine runs.

Q39 does mcp_set_servers take {"type": "stdio", command, args} and start it (cwd, env)?
Q40 removing it with mcp_set_servers({}): is the process ended? and when the engine closes?
Q41 an image in a tool result: what reaches the upstream (routed to the vision profile? resized by the engine?)
Q42 the server's `instructions`: do they reach the system prompt?
Q43 permission asks for its tools (readOnlyHint?)

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g9_probe.py
Results: g0\\results\\g9_probe.json"""
import base64
import ctypes
import io
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g9_probe.json")
SERVER = os.path.join(HERE, "..", "testkit", "fake_stdio_mcp.py")
R = {}


class Capture(FakeUpstream):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.bodies = []

    def plan(self, body):
        self.bodies.append(body)
        return super().plan(body)


def alive(pid):
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return code.value == 259                                            # STILL_ACTIVE


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)


def turn(eng, text, timeout=90):
    m = eng.mark()
    eng.user(text)
    asks = []
    while True:
        i, ev = eng.wait_for(lambda e: e.get("type") == "result" or (e.get("type") == "control_request" and
                             (e.get("request") or {}).get("subtype") == "can_use_tool"), timeout, m)
        if ev.get("type") == "result":
            break
        rq = ev.get("request") or {}
        asks.append({"tool": rq.get("tool_name"), "suggestions": rq.get("permission_suggestions")})
        eng.answer(ev, "allow")
        m = i + 1
    res = []
    for e in eng.events[m:]:
        for b in ((e.get("message") or {}).get("content") or []) if e.get("type") == "user" else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                res.append({"is_error": b.get("is_error"),
                            "types": [x.get("type") for x in c] if isinstance(c, list) else "str",
                            "text": (json.dumps(c)[:300] if not isinstance(c, str) else c[:300])})
    return {"asks": asks, "results": res}


def images_in(body):
    out = []
    for m in body.get("messages") or []:
        if isinstance(m.get("content"), list):
            for p in m["content"]:
                if isinstance(p, dict) and p.get("type") == "image_url":
                    url = p["image_url"]["url"]
                    head, data = url.split(",", 1)
                    from PIL import Image
                    im = Image.open(io.BytesIO(base64.b64decode(data)))
                    out.append({"role": m.get("role"), "mime": head[:30], "size": im.size, "bytes": len(data) * 3 // 4})
    return out


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    up = Capture(0, name="cap")
    profiles = {"default": "normal", "vision": "seer", "profiles": {
        "normal": {"name": "Normal", "upstream": "default", "model": "mock-a"},
        "seer": {"name": "Seer", "upstream": "default", "model": "mock-v", "vision": True}}}
    stack = Stack("g9", upstream=up, profiles=profiles)
    log = os.path.join(stack.cfg_dir, "mcp-log.jsonl")
    srv = {"pc": {"type": "stdio", "command": sys.executable, "args": ["-I", "-X", "utf8", os.path.abspath(SERVER), "--log", log]}}
    try:
        eng = stack.engine("--strict-mcp-config", extra_env={"CC_FREE_PROFILE": "normal"})
        eng.init()
        r = eng.control("mcp_set_servers", servers=srv, timeout=60)
        R["q39_set"] = r
        time.sleep(1)
        st = eng.control("mcp_status")
        R["q39_status"] = [{"name": s.get("name"), "status": s.get("status"), "tools": [t.get("name") for t in s.get("tools") or []],
                            "config": s.get("config")} for s in (st.get("response") or {}).get("mcpServers") or []]
        pid = int(open(log + ".pid").read()) if os.path.exists(log + ".pid") else None
        R["q39_pid"] = pid
        with open(log, encoding="utf-8") as f:
            R["q39_server_log_head"] = [json.loads(x) for x in f.read().splitlines()[:4]]
        save()
        up.bodies.clear()
        R["q43_whoami"] = turn(eng, "[[seq: tool:mcp__pc__whoami|{} ;; say: ok]] who")
        sysx = next((m.get("content") for m in (up.bodies[0].get("messages") or []) if m.get("role") == "system"), "") if up.bodies else ""
        sysx = sysx if isinstance(sysx, str) else json.dumps(sysx)
        allx = json.dumps(up.bodies[0], ensure_ascii=False) if up.bodies else ""
        R["q42_instructions_in_system"] = "PROBE-INSTRUCTIONS-MARKER" in sysx
        R["q42_instructions_anywhere"] = "PROBE-INSTRUCTIONS-MARKER" in allx
        i = allx.find("PROBE-INSTRUCTIONS-MARKER")
        R["q42_context"] = allx[max(0, i - 300):i + 120] if i >= 0 else None
        save()
        up.bodies.clear()
        R["q41_picture"] = turn(eng, "[[seq: tool:mcp__pc__picture|{} ;; say: ok]] pic")
        R["q41_requests"] = [{"model": b.get("model"), "images": images_in(b),
                              "roles": [m.get("role") for m in b.get("messages") or []]} for b in up.bodies]
        save()
        up.bodies.clear()
        R["q41_after"] = turn(eng, "[[say: ok]] next")
        R["q41_after_requests"] = [{"model": b.get("model"), "images": images_in(b)} for b in up.bodies]
        save()
        R["q40_remove"] = eng.control("mcp_set_servers", servers={}, timeout=30)
        time.sleep(2)
        R["q40_alive_after_remove"] = alive(pid) if pid else None
        R["q40_call_after_remove"] = turn(eng, "[[seq: tool:mcp__pc__whoami|{} ;; say: ok]] who")
        R["q40_readd"] = eng.control("mcp_set_servers", servers=srv, timeout=60)
        time.sleep(1)
        pid2 = int(open(log + ".pid").read())
        R["q40_pid2"] = pid2
        eng.close()
        time.sleep(2)
        R["q40_alive_after_engine_close"] = alive(pid2)
        with open(log, encoding="utf-8") as f:
            R["q40_server_events"] = [x for x in (json.loads(l) for l in f.read().splitlines()) if "event" in x]
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
        up.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1)[:9000])


if __name__ == "__main__":
    main()
