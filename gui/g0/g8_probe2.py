#!/usr/bin/env python3
"""g8_probe2.py - G8 follow-up probe (offline, zero cost): does switching a connector off really stop its tools?

Seen in the GUI: after mcp_set_servers({}) answered removed: ["gh"], a direct call to mcp__gh__get_me still reached the
server. Q36: what does each way of switching off do to a direct tool call - mcp_set_servers({}), mcp_toggle(enabled=False),
mcp_set_servers with the server pointed at a dead URL? Does mcp_toggle write anything into the work dir / config dir?

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g8_probe2.py
Results: g0\\results\\g8_mcp2.json"""
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402
from fake_mcp import FakeMcp  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g8_mcp2.json")
R = {}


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
        asks.append((ev["request"] or {}).get("tool_name"))
        eng.answer(ev, "allow")
        m = i + 1
    results = []
    for e in eng.events[m:]:
        for b in ((e.get("message") or {}).get("content") or []) if e.get("type") == "user" else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                results.append({"is_error": b.get("is_error"), "text": (json.dumps(c) if not isinstance(c, str) else c)[:300]})
    return {"asks": asks, "results": results}


def call(eng, mcp, label):
    mcp.reset()
    r = turn(eng, '[[seq: tool:mcp__gh__get_me|{} ;; say: ok]] who')
    r["server_calls"] = [c[0] for c in mcp.calls]
    r["server_methods"] = [q["method"] for q in mcp.requests]
    R[label] = r
    save()


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    mcp = FakeMcp()
    stack = Stack("g8b", profiles=None)
    srv = {"gh": {"type": "http", "url": mcp.url}}
    cfg = os.path.join(stack.cfg_dir, "mcp.json")
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": srv}, f)
    before = set()
    for d, _, files in os.walk(stack.home):
        before |= {os.path.join(d, x) for x in files}
    try:
        eng = stack.engine("--mcp-config", cfg, "--strict-mcp-config")
        eng.init()
        call(eng, mcp, "a_on")
        R["b_set_empty"] = eng.control("mcp_set_servers", servers={}, timeout=30)
        R["b_status"] = eng.control("mcp_status")
        call(eng, mcp, "b_after_set_empty")
        R["c_set_back"] = eng.control("mcp_set_servers", servers=srv, timeout=30)
        time.sleep(1)
        call(eng, mcp, "c_after_set_back")
        R["d_toggle_off"] = eng.control("mcp_toggle", serverName="gh", enabled=False)
        R["d_status"] = eng.control("mcp_status")
        call(eng, mcp, "d_after_toggle_off")
        R["e_toggle_on"] = eng.control("mcp_toggle", serverName="gh", enabled=True)
        time.sleep(1.5)
        call(eng, mcp, "e_after_toggle_on")
        dead = {"gh": {"type": "http", "url": "http://127.0.0.1:9/mcp"}}
        R["f_set_dead"] = eng.control("mcp_set_servers", servers=dead, timeout=30)
        time.sleep(1)
        R["f_status"] = eng.control("mcp_status")
        call(eng, mcp, "f_after_set_dead")
        R["g_set_empty_again"] = eng.control("mcp_set_servers", servers={}, timeout=30)
        call(eng, mcp, "g_after_empty_again")
        eng.close()
        after = set()
        for d, _, files in os.walk(stack.home):
            after |= {os.path.join(d, x) for x in files}
        R["new_files_in_home"] = sorted(os.path.relpath(p, stack.home) for p in after - before)[:60]
        hits = []
        for p in after:
            try:
                with open(p, "rb") as f:
                    if b"disabledMcpServers" in f.read() or b'"gh"' in open(p, "rb").read():
                        hits.append(os.path.relpath(p, stack.home))
            except OSError:
                pass
        R["files_mentioning_gh"] = sorted(hits)
        wk = []
        for d, _, files in os.walk(stack.work):
            wk += [os.path.relpath(os.path.join(d, x), stack.work) for x in files]
        R["work_dir_files"] = wk[:40]
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
        mcp.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1)[:12000])


if __name__ == "__main__":
    main()
