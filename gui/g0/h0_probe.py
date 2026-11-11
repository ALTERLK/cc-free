#!/usr/bin/env python3
"""h0_probe.py - offline, zero cost (DESIGN 9s, phase 0a): three engine abilities the "smarter harness" work leans on.

Real engine + real gateway (with --dump to a private file, so the engine's own Anthropic-format request is visible)
+ the fake upstream. No API key, no internet.

  A  deferred tools. Which tools reach the model with a full definition, which only by name, what ToolSearch returns,
     and what the gateway forwards after translating to the OpenAI format; with ENABLE_TOOL_SEARCH unset / false / true.
  B  hook callbacks registered in `initialize` (UserPromptSubmit, SessionStart, PreToolUse, PostToolUse, Stop, PreCompact):
     does the engine send `hook_callback`, does `additionalContext` reach the model's request, does Stop's "block" make
     the engine go on, does `appendSystemPrompt` land in the system prompt.
  C  an in-process MCP server (`initialize.sdkMcpServers`): does the engine route `mcp_message` to the host and use
     the host's answer as the tool result; is that server's tool deferred too.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\h0_probe.py [A|B|C ...]
Results: g0\\results\\h0_probe.json (+ h0_<case>.raw.jsonl)."""
import json
import os
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack, user_msg  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "h0_probe.json")
SERVER = os.path.join(HERE, "..", "testkit", "fake_stdio_mcp.py")
TASK_TOOLS = "TaskCreate,TaskUpdate,TaskList,TaskGet"
BASE = ["--system-prompt-snapshot", "off", "--allowedTools", TASK_TOOLS, "--strict-mcp-config"]


class Capture(FakeUpstream):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.bodies = []

    def plan(self, body):
        self.bodies.append(body)
        return super().plan(body)


def text(c):
    if isinstance(c, str):
        return c
    out = []
    for p in c or []:
        if isinstance(p, dict):
            if p.get("type") == "text":
                out.append(p.get("text", ""))
            elif p.get("type") == "tool_result":
                out.append(text(p.get("content")))
    return "\n".join(out)


def read_dump(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


class Driver:
    """Answers the engine's control requests in the background: can_use_tool (allow), hook_callback, mcp_message."""

    def __init__(self, eng, hooks=None, mcp=None):
        self.eng, self.hooks, self.mcp = eng, hooks or {}, mcp
        self.calls, self.mcp_msgs, self.other = [], [], []
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _reply(self, rid, body):
        self.eng.send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}})

    def _run(self):
        i = 0
        while not self.stop:
            j, ev = self.eng.wait_for(lambda e: e.get("type") == "control_request", timeout=0.5, start=i)
            if ev is None:
                if self.eng.closed:
                    return
                continue
            i = j + 1
            rq, rid = ev.get("request") or {}, ev.get("request_id")
            st = rq.get("subtype")
            try:
                if st == "can_use_tool":
                    self._reply(rid, {"behavior": "allow", "updatedInput": rq.get("input") or {}})
                elif st == "hook_callback":
                    cid = rq.get("callback_id")
                    inp = rq.get("input") or {}
                    self.calls.append({"callback_id": cid, "event": inp.get("hook_event_name"),
                                       "input_keys": sorted(inp), "tool_use_id": rq.get("tool_use_id"),
                                       "source": inp.get("source"), "trigger": inp.get("trigger"),
                                       "tool_name": inp.get("tool_name"), "stop_hook_active": inp.get("stop_hook_active"),
                                       "prompt": (inp.get("prompt") or "")[:120], "t": ev.get("_t")})
                    fn = self.hooks.get(cid)
                    self._reply(rid, fn(inp, self) if fn else {})
                elif st == "mcp_message":
                    self.mcp_msgs.append({"server": rq.get("server_name"), "method": (rq.get("message") or {}).get("method")})
                    resp = self.mcp(rq.get("message") or {}) if self.mcp else None
                    self._reply(rid, {"mcp_response": resp} if resp is not None else {})
                else:
                    self.other.append(st)
            except Exception as e:  # keep the probe going; record it
                self.other.append("driver error %s: %s" % (st, e))


def turn(eng, prompt, timeout=90):
    start = eng.user(prompt)
    _, res = eng.wait_result(start, timeout)
    return start, res


def tool_view(a_tools):
    out = []
    for t in a_tools or []:
        out.append({"name": t.get("name"), "type": t.get("type"), "defer": t.get("defer_loading"),
                    "schema_chars": len(json.dumps(t.get("input_schema") or {})),
                    "desc_chars": len(t.get("description") or "")})
    return out


# ------------------------------------------------------------------------------------------------- A
def case_a(label, env):
    dump = os.path.join(RESULTS_DIR, "h0_%s.dump.jsonl" % label)
    if os.path.exists(dump):
        os.remove(dump)
    up = Capture(0, name="cap")
    stack = Stack("h0a", upstream=up, gw_args=["--dump", dump])
    log = os.path.join(stack.cfg_dir, "mcp-log.jsonl")
    srv = {"fake": {"type": "stdio", "command": sys.executable,
                    "args": ["-I", "-X", "utf8", os.path.abspath(SERVER), "--log", log]}}
    R = {"case": label, "env": env}
    try:
        eng = stack.engine(*BASE, extra_env=env)
        d = Driver(eng)
        ini = eng.init()
        R["init_ok"] = (ini or {}).get("subtype")
        R["mcp_set"] = (eng.control("mcp_set_servers", servers=srv, timeout=60) or {}).get("subtype")
        time.sleep(1.5)
        s1, res = turn(eng, '[[seq: tool:ToolSearch|{"query": "select:TaskCreate,mcp__fake__echo", "max_results": 5} ;; '
                            'tool:TaskCreate|{"subject": "probe", "description": "probe task"} ;; '
                            'tool:mcp__fake__echo|{"text": "hi"}]]')
        R["result"] = (res or {}).get("subtype")
        R["tool_results"] = []
        for ev in eng.events_from(s1):
            if ev.get("type") == "user":
                for c in (ev.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        R["tool_results"].append({"is_error": c.get("is_error"),
                                                  "content": json.dumps(c.get("content"), ensure_ascii=False)[:400]})
        d.stop = True
        eng.dump(os.path.join(RESULTS_DIR, "h0_%s.raw.jsonl" % label))
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    rows = read_dump(dump)
    R["requests"] = []
    for r in rows:
        a, o = r.get("anthropic") or {}, r.get("openai") or {}
        if not a.get("tools"):
            continue
        # how the ToolSearch result looks in the engine's own request
        refs = []
        for m in a.get("messages") or []:
            for c in m.get("content") or [] if isinstance(m.get("content"), list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and isinstance(c.get("content"), list):
                    for x in c["content"]:
                        if isinstance(x, dict) and x.get("type") != "text":
                            refs.append(x)
        tv = tool_view(a.get("tools"))
        R["requests"].append({
            "n_tools": len(tv), "deferred": [t["name"] for t in tv if t["defer"]],
            "full": [t["name"] for t in tv if not t["defer"]],
            "tools_chars_all": len(json.dumps(a.get("tools"))),
            "tools_chars_sent_full": sum(t["schema_chars"] + t["desc_chars"] for t in tv if not t["defer"]),
            "non_text_tool_result_blocks": refs[:6],
            "openai_tools": [t["function"]["name"] for t in o.get("tools") or []],
            "openai_tools_chars": len(json.dumps(o.get("tools") or [])),
            "betas_or_extra_keys": sorted(k for k in a if k not in ("model", "messages", "system", "tools", "max_tokens",
                                                                    "stream", "metadata", "temperature", "tool_choice")),
            "system_mentions_deferred": "deferred" in json.dumps(a.get("system") or "").lower()
                                        or any("deferred" in text(m.get("content")).lower() for m in a.get("messages") or []),
        })
    R["tool_detail_first"] = tool_view((rows[0].get("anthropic") or {}).get("tools")) if rows else []
    return R


# ------------------------------------------------------------------------------------------------- B
def case_b():
    up = Capture(0, name="cap")
    stack = Stack("h0b", upstream=up)
    R = {"case": "hooks"}
    state = {"stops": 0}

    def ctx(event, mark):
        return lambda inp, d: {"hookSpecificOutput": {"hookEventName": event, "additionalContext": mark}}

    def stop(inp, d):
        state["stops"] += 1
        if state["stops"] == 1:
            return {"decision": "block", "reason": "MARK-STOP-REASON: run the tests before you finish."}
        return {}

    def pre(inp, d):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "MARK-PRE-CTX"}}

    hooks = {"h_ups": ctx("UserPromptSubmit", "MARK-UPS-CTX"), "h_ss": ctx("SessionStart", "MARK-SS-CTX"),
             "h_post": ctx("PostToolUse", "MARK-POST-CTX"), "h_stop": stop, "h_pre": pre,
             "h_pc": lambda inp, d: {}}
    reg = {"UserPromptSubmit": [{"hookCallbackIds": ["h_ups"]}],
           "SessionStart": [{"hookCallbackIds": ["h_ss"]}],
           "PreToolUse": [{"matcher": "Bash", "hookCallbackIds": ["h_pre"]}],
           "PostToolUse": [{"matcher": "Bash", "hookCallbackIds": ["h_post"]}],
           "Stop": [{"hookCallbackIds": ["h_stop"]}],
           "PreCompact": [{"hookCallbackIds": ["h_pc"]}]}
    try:
        eng = stack.engine(*BASE)
        d = Driver(eng, hooks=hooks)
        ini = eng.control("initialize", timeout=45, hooks=reg, appendSystemPrompt="MARK-APPEND-SYSTEM: experience rules here.")
        R["init"] = (ini or {}).get("subtype"), ((ini or {}).get("error") or "")[:300]
        up.bodies.clear()
        s1, res = turn(eng, "[[seq: bash:echo probe-h0]]")
        R["turn1_result"] = (res or {}).get("subtype")
        b1 = [b for b in up.bodies if b.get("tools")]
        R["turn1_requests"] = len(b1)

        def where(bodies, mark):
            hits = []
            for k, b in enumerate(bodies):
                for i, m in enumerate(b.get("messages") or []):
                    if mark in text(m.get("content")):
                        hits.append({"req": k, "msg": i, "role": m.get("role")})
            return hits
        R["turn1_marks"] = {m: where(b1, m) for m in ("MARK-UPS-CTX", "MARK-SS-CTX", "MARK-PRE-CTX", "MARK-POST-CTX",
                                                     "MARK-STOP-REASON", "MARK-APPEND-SYSTEM")}
        if b1:
            last = b1[-1]
            R["turn1_last_roles"] = [m.get("role") for m in last.get("messages") or []]
            for m in last.get("messages") or []:
                t = text(m.get("content"))
                for mark in ("MARK-UPS-CTX", "MARK-POST-CTX", "MARK-STOP-REASON", "MARK-PRE-CTX"):
                    if mark in t:
                        i = t.index(mark)
                        R.setdefault("turn1_mark_context", {})[mark] = t[max(0, i - 300): i + 120]
        R["stops"] = state["stops"]
        # compaction: PreCompact, then SessionStart source=compact
        up.bodies.clear()
        s2, res2 = turn(eng, "/compact", timeout=120)
        R["compact_result"] = (res2 or {}).get("subtype")
        R["compact_events"] = [(e.get("type"), e.get("subtype")) for e in eng.events_from(s2)][:30]
        up.bodies.clear()
        s3, res3 = turn(eng, "[[say: after-compact]]")
        b3 = [b for b in up.bodies if b.get("tools")]
        R["turn3_marks"] = {m: where(b3, m) for m in ("MARK-UPS-CTX", "MARK-SS-CTX", "MARK-APPEND-SYSTEM")}
        R["hook_calls"] = d.calls
        R["driver_other"] = d.other
        d.stop = True
        eng.dump(os.path.join(RESULTS_DIR, "h0_hooks.raw.jsonl"))
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


# ------------------------------------------------------------------------------------------------- C
def case_c():
    up = Capture(0, name="cap")
    stack = Stack("h0c", upstream=up)
    R = {"case": "sdk_mcp"}
    tools = [{"name": "history_search", "description": "Search earlier conversations.",
              "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
              "annotations": {"readOnlyHint": True}}]

    def mcp(msg):
        mid, meth = msg.get("id"), msg.get("method")
        if meth == "initialize":
            res = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "cchelp", "version": "0.1"}}
        elif meth == "tools/list":
            res = {"tools": tools}
        elif meth == "tools/call":
            q = ((msg.get("params") or {}).get("arguments") or {}).get("query")
            res = {"content": [{"type": "text", "text": "MARK-SDK-RESULT for %s" % q}]}
        else:
            res = {}
        return {"jsonrpc": "2.0", "id": mid, "result": res} if mid is not None else {"jsonrpc": "2.0", "result": {}}

    cfg = os.path.join(stack.cfg_dir, "sdk-mcp.json")
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": {"cchelp": {"type": "sdk", "name": "cchelp"}}}, f)
    try:
        eng = stack.engine(*(BASE + ["--mcp-config", cfg]))
        d = Driver(eng, mcp=mcp)
        ini = eng.control("initialize", timeout=45, sdkMcpServers=["cchelp"])
        R["init"] = (ini or {}).get("subtype"), ((ini or {}).get("error") or "")[:300]
        time.sleep(2)
        st = eng.control("mcp_status") or {}
        R["mcp_status"] = [{"name": s.get("name"), "status": s.get("status"), "tools": [t.get("name") for t in s.get("tools") or []]}
                           for s in ((st.get("response") or {}).get("mcpServers") or [])]
        up.bodies.clear()
        s1, res = turn(eng, '[[seq: tool:mcp__cchelp__history_search|{"query": "probe"}]]')
        R["result"] = (res or {}).get("subtype"), ((res or {}).get("result") or "")[:200]
        b1 = [b for b in up.bodies if b.get("tools")]
        R["openai_tools"] = [t["function"]["name"] for t in (b1[0].get("tools") if b1 else [])]
        R["tool_msgs"] = [text(m.get("content"))[:200] for b in b1[-1:] for m in b.get("messages") or [] if m.get("role") == "tool"]
        R["mcp_msgs"] = d.mcp_msgs
        R["asks"] = sum(1 for e in eng.events_from(0) if e.get("type") == "control_request"
                        and (e.get("request") or {}).get("subtype") == "can_use_tool")
        R["driver_other"] = d.other
        d.stop = True
        eng.dump(os.path.join(RESULTS_DIR, "h0_sdk.raw.jsonl"))
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


# ------------------------------------------------------------------------------------------------- D
def case_d():
    """Does the engine send the model's thinking (made by the gateway from reasoning_content) back in later requests?"""
    dump = os.path.join(RESULTS_DIR, "h0_think.dump.jsonl")
    if os.path.exists(dump):
        os.remove(dump)
    up = Capture(0, name="cap")
    stack = Stack("h0d", upstream=up, gw_args=["--dump", dump])
    R = {"case": "thinking_back"}
    try:
        eng = stack.engine(*BASE)
        d = Driver(eng)
        eng.init()
        _, r1 = turn(eng, "[[seq: think:MARK-THINK-1 &&& bash:echo d1 ;; think:MARK-THINK-2 &&& bash:echo d2]]")
        _, r2 = turn(eng, "[[seq: think:MARK-THINK-3 &&& bash:echo d3]]")
        R["results"] = [(r1 or {}).get("subtype"), (r2 or {}).get("subtype")]
        # thinking off and on again while the engine runs (the effort menu's "不思考")
        R["set_off"] = (eng.control("set_max_thinking_tokens", max_thinking_tokens=0) or {}).get("subtype")
        _, r3 = turn(eng, "[[say: MARK-OFF]]")
        R["set_on"] = (eng.control("set_max_thinking_tokens", max_thinking_tokens=None) or {}).get("subtype")
        _, r4 = turn(eng, "[[say: MARK-ON]]")
        R["results"] += [(r3 or {}).get("subtype"), (r4 or {}).get("subtype")]
        d.stop = True
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    rows = [r.get("anthropic") or {} for r in read_dump(dump)]
    rows = [a for a in rows if a.get("tools")]
    R["requests"] = []
    for a in rows:
        seen = []
        for i, m in enumerate(a.get("messages") or []):
            if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
                continue
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"):
                    seen.append({"msg": i, "text": (b.get("thinking") or "")[:20], "sig": b.get("signature")})
        last = next((text(m.get("content")) for m in reversed(a.get("messages") or [])
                     if m.get("role") == "user" and "[[" in text(m.get("content"))), "")
        R["requests"].append({"n_msgs": len(a.get("messages") or []), "thinking_blocks": seen,
                              "thinking_field": a.get("thinking"), "effort": (a.get("output_config") or {}).get("effort"),
                              "mark": "off" if "MARK-OFF" in last else ("on" if "MARK-ON" in last else None)})
    return R


def main():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    want = set(a.upper() for a in sys.argv[1:]) or {"A", "B", "C", "D"}
    R = {}
    if os.path.exists(OUT):
        try:
            R = json.load(open(OUT, encoding="utf-8"))
        except ValueError:
            R = {}
    t = time.time()
    if "A" in want:
        R["A_default"] = case_a("default", {})
        R["A_false"] = case_a("false", {"ENABLE_TOOL_SEARCH": "false"})
        R["A_true"] = case_a("true", {"ENABLE_TOOL_SEARCH": "true"})
    if "B" in want:
        R["B"] = case_b()
    if "C" in want:
        R["C"] = case_c()
    if "D" in want:
        R["D"] = case_d()
    R["_seconds"] = round(time.time() - t, 1)
    R["checks"] = checks(R, want)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print("wrote", OUT, R["_seconds"], "s")
    bad = [k for k, v in R["checks"].items() if v is False]
    for k in bad:
        print("FAIL: h0_probe.%s" % k)
    return 1 if bad else 0


def checks(R, want):
    """What cc-free relies on (DESIGN 9s). False = broken; the engine upgrade check reads the FAIL lines."""
    c = {}
    if "A" in want:
        d, f = R.get("A_default") or {}, R.get("A_false") or {}
        dq, fq = d.get("requests") or [{}], f.get("requests") or [{}]
        c["deferred_by_default"] = "TaskCreate" not in (dq[0].get("full") or [])
        c["toolsearch_returns_tool_reference"] = any("tool_reference" in (t.get("content") or "") for t in d.get("tool_results") or [])
        c["fetched_tool_sent_with_schema"] = any("TaskCreate" in (q.get("deferred") or []) for q in dq[1:])
        c["tool_search_false_sends_all"] = "TaskCreate" in (fq[0].get("full") or []) and not fq[0].get("deferred")
    if "B" in want:
        b = R.get("B") or {}
        m1, m3 = b.get("turn1_marks") or {}, b.get("turn3_marks") or {}
        ev = {x.get("event") for x in b.get("hook_calls") or []}
        c["hooks_called"] = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "PreCompact", "SessionStart"} <= ev
        c["prompt_context_reaches_model"] = bool(m1.get("MARK-UPS-CTX"))
        c["tool_context_reaches_model"] = bool(m1.get("MARK-POST-CTX"))
        c["stop_block_continues"] = bool(m1.get("MARK-STOP-REASON")) and b.get("stops") == 2
        c["compact_session_start_context"] = bool(m3.get("MARK-SS-CTX"))
        c["append_system_prompt"] = bool(m1.get("MARK-APPEND-SYSTEM")) and bool(m3.get("MARK-APPEND-SYSTEM"))
    if "D" in want:
        reqs = (R.get("D") or {}).get("requests") or []
        texts = [{t["text"] for t in q["thinking_blocks"]} for q in reqs]
        c["thinking_sent_back_in_turn"] = any("MARK-THINK-1" in t for t in texts)
        off = [q for q in reqs if q.get("mark") == "off"]
        on = [q for q in reqs if q.get("mark") == "on"]
        c["thinking_switch_off"] = bool(off) and all((q.get("thinking_field") or {}).get("type") in (None, "disabled") for q in off)
        c["thinking_switch_back_on"] = bool(on) and all((q.get("thinking_field") or {}).get("type") not in (None, "disabled") for q in on)
    if "C" in want:
        s = R.get("C") or {}
        c["sdk_mcp_tool_answered_by_host"] = any("MARK-SDK-RESULT" in t for t in s.get("tool_msgs") or [])
    return c


if __name__ == "__main__":
    sys.exit(main())
