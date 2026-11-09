#!/usr/bin/env python3
"""g8_probe.py - G8 probe (offline, zero cost): MCP connectors in the real Claude Code 2.1.328 engine.

Real engine (cc-free.bat) + real gateway + fake upstream (testkit) + a fake GitHub MCP server (testkit/fake_mcp.py).
No network, no key, no real token.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g8_probe.py

Q30 --mcp-config <file> --strict-mcp-config with an http server and a headersHelper: does the helper run (in a work dir
    nobody "trusted")? With what argv / env / cwd? Which headers reach the server, on which requests?
Q31 system:init - mcp_servers and the tool names; are the MCP tools in the model's tool list or deferred (ToolSearch)?
Q32 the model calls an MCP tool in the default permission mode: the can_use_tool request (tool_name, input, anything
    about read-only), the tool_result, the stream events.
Q33 control requests: mcp_status; mcp_toggle off / on (does the next request's tool list change? does the engine
    restart?); mcp_set_servers (add / remove / change the url); mcp_reconnect.
Q34 a helper that fails (exit 1) or prints garbage: server status, error text, does the engine still start?
Q35 does the helper's output (the token) show up anywhere: stream-json, transcript, debug files under the config dir?
Results: g0\\results\\g8_mcp.json"""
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

OUT = os.path.join(RESULTS_DIR, "g8_mcp.json")
TOKEN = "PROBE-FAKE-GH-TOKEN-0001"            # made up; only the fake server and the helper know it
HELPER = r'''import json, os, sys
rec = os.environ.get("G8_HELPER_LOG")
mode = sys.argv[1] if len(sys.argv) > 1 else "ok"
if rec:
    with open(rec, "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                            "env_mcp": {k: v for k, v in os.environ.items() if "MCP" in k.upper() or k.upper().startswith("CLAUDE_CODE")},
                            "env_names": sorted(os.environ)[:400]}) + "\n")
if mode == "fail":
    sys.stderr.write("helper says no\n")
    sys.exit(1)
if mode == "garbage":
    print("this is not json")
    sys.exit(0)
print(json.dumps({"Authorization": "Bearer %s", "X-MCP-Toolsets": "issues,repos,context"}))
''' % TOKEN

R = {}


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)


def mcp_cfg(stack, mcp, name="gh", mode="ok", path="/mcp", helper=True):
    py = sys.executable
    h = os.path.join(stack.cfg_dir, "helper.py")
    with open(h, "w", encoding="utf-8") as f:
        f.write(HELPER)
    srv = {"type": "http", "url": "http://127.0.0.1:%d%s" % (mcp.port, path)}
    if helper:
        srv["headersHelper"] = '"%s" -I "%s" %s' % (py, h, mode)
    return {"mcpServers": {name: srv}}


def write_cfg(stack, doc, fn="mcp.json"):
    p = os.path.join(stack.cfg_dir, fn)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    return p


def turn(eng, text, decide="allow", timeout=90):
    m = eng.mark()
    eng.user(text)
    asks = []
    while True:
        i, ev = eng.wait_for(lambda e: e.get("type") == "result" or (e.get("type") == "control_request" and
                             (e.get("request") or {}).get("subtype") == "can_use_tool"), timeout, m)
        if ev.get("type") == "result":
            return m, ev, asks
        asks.append(ev["request"])
        eng.answer(ev, decide)
        m = i + 1


def tool_names(stack, start=0):
    return [[t for t in r.get("tools") or [] if t.startswith("mcp__") or t in ("ToolSearch",)] for r in stack.fake.main_requests()[start:]]


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    mcp = FakeMcp(token=TOKEN)
    stack = Stack("g8", profiles=None)
    log = os.path.join(stack.cfg_dir, "helper-log.jsonl")
    env = {"G8_HELPER_LOG": log}
    try:
        # ---- Q30 / Q31: start with one http server + headersHelper -----------------------------------------------------------
        cfg = write_cfg(stack, mcp_cfg(stack, mcp))
        eng = stack.engine("--mcp-config", cfg, "--strict-mcp-config", extra_env=env)
        init = eng.init()
        R["q31_initialize_keys"] = sorted((init or {}).keys()) if isinstance(init, dict) else str(init)[:300]
        m = eng.mark()
        _, res = turn(eng, "[[say: hello]] hi")[0:2]
        sysinit = [e for e in eng.events if e.get("type") == "system" and e.get("subtype") == "init"]
        R["q31_init_mcp_servers"] = sysinit[-1].get("mcp_servers") if sysinit else None
        R["q31_init_tools_mcp"] = [t for t in (sysinit[-1].get("tools") or []) if "mcp" in t.lower()] if sysinit else None
        R["q31_request_tools"] = tool_names(stack)
        R["q30_fake_requests"] = [{k: (("Bearer <TOKEN>" if v == "Bearer " + TOKEN else v) if k == "auth" else v)
                                   for k, v in r.items()} for r in mcp.requests]
        try:
            with open(log, encoding="utf-8") as f:
                R["q30_helper_runs"] = [json.loads(x) for x in f if x.strip()]
        except OSError:
            R["q30_helper_runs"] = None
        save()

        # ---- Q32: the model calls an MCP tool ----------------------------------------------------------------------------------
        stack.fake.reset()
        mcp.reset()
        m, res, asks = turn(eng, '[[seq: tool:mcp__gh__search_issues|{"query": "bug"} ;; say: found]] look for bugs')
        R["q32_asks"] = asks
        R["q32_result"] = {k: res.get(k) for k in ("subtype", "is_error", "result", "num_turns")}
        R["q32_tool_events"] = [e for e in eng.events[m:] if e.get("type") in ("assistant", "user")
                                and any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result")
                                        for b in ((e.get("message") or {}).get("content") or []))][:4]
        R["q32_mcp_calls"] = mcp.calls[:]
        R["q32_request_tools"] = tool_names(stack)
        save()
        # a write tool, denied
        m, res, asks = turn(eng, '[[seq: tool:mcp__gh__create_issue|{"owner": "o", "repo": "r", "title": "t"} ;; say: done]] file it',
                            decide="deny")
        R["q32_write_asks"] = asks
        R["q32_write_calls_after_deny"] = mcp.calls[:]
        save()

        # ---- Q33: control requests ---------------------------------------------------------------------------------------------
        R["q33_status"] = eng.control("mcp_status")
        R["q33_toggle_off"] = eng.control("mcp_toggle", serverName="gh", enabled=False)
        R["q33_status_after_off"] = eng.control("mcp_status")
        stack.fake.reset()
        turn(eng, "[[say: still here]] next")
        R["q33_tools_after_off"] = tool_names(stack)
        R["q33_toggle_on"] = eng.control("mcp_toggle", serverName="gh", enabled=True)
        time.sleep(1.5)
        stack.fake.reset()
        turn(eng, "[[say: back]] next")
        R["q33_tools_after_on"] = tool_names(stack)
        save()
        ro = mcp_cfg(stack, mcp, name="gh", path="/mcp/readonly")["mcpServers"]
        R["q33_set_readonly"] = eng.control("mcp_set_servers", servers=ro, timeout=30)
        time.sleep(1.5)
        stack.fake.reset()
        turn(eng, "[[say: ro]] next")
        R["q33_tools_after_readonly"] = tool_names(stack)
        R["q33_set_empty"] = eng.control("mcp_set_servers", servers={}, timeout=30)
        stack.fake.reset()
        turn(eng, "[[say: none]] next")
        R["q33_tools_after_empty"] = tool_names(stack)
        R["q33_status_end"] = eng.control("mcp_status")
        R["q33_engine_alive"] = eng.alive() if hasattr(eng, "alive") else None
        save()

        # ---- Q35: the token anywhere it should not be -----------------------------------------------------------------------
        hits = []
        for d, _, files in os.walk(stack.home):
            for fn in files:
                p = os.path.join(d, fn)
                try:
                    with open(p, "rb") as f:
                        if TOKEN.encode() in f.read():
                            hits.append(os.path.relpath(p, stack.home))
                except OSError:
                    pass
        R["q35_token_in_home_files"] = hits
        R["q35_token_in_stream"] = sum(1 for e in eng.raw if TOKEN in e) if hasattr(eng, "raw") else None
        R["q35_token_in_stderr"] = sum(1 for e in eng.stderr if TOKEN in e)
        eng.close()
        save()

        # ---- Q34: a failing helper / garbage ------------------------------------------------------------------------------
        for mode in ("fail", "garbage"):
            cfg = write_cfg(stack, mcp_cfg(stack, mcp, mode=mode), "mcp-%s.json" % mode)
            e2 = stack.engine("--mcp-config", cfg, "--strict-mcp-config", extra_env=env)
            try:
                e2.init()
                R["q34_%s_status" % mode] = e2.control("mcp_status")
                R["q34_%s_stderr" % mode] = [x[:300] for x in e2.stderr if "mcp" in x.lower() or "helper" in x.lower()][:8]
            finally:
                e2.close()
            save()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
        mcp.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1)[:15000])


if __name__ == "__main__":
    main()
