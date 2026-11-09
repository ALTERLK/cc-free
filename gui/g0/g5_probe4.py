#!/usr/bin/env python3
"""g5_probe4.py - G5 probe Q8 (offline, zero cost; real engine + real gateway + fake model, like g5_probe.py).

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g5_probe4.py

Q8a  2.1.328 keeps TaskCreate / TaskUpdate / TaskList / TaskGet off for models it does not know (read from the binary:
     $Ae() = kB() && jne()). Does naming them in --allowedTools (the SDK's opt-in) switch them on? Are they deferred
     (only their names reach the model until ToolSearch loads them)? Baseline: the same call without the flag.
Q8b  An Agent call: does it run in the background by default? What does the stream show - task_started, an immediate
     tool_result, the sub-agent's own calls, task_notification - and how does the engine start the turn that answers the
     notification (which events come before its first model output)?
Q8c  A message sent while a background agent still runs, whose turn is still running when the agent finishes: is it a
     normal turn (no queue)? Is the notification folded into that turn or answered in a turn of its own afterwards?
Results: g0\\results\\g5_tasks.json (+ g5_q8*.raw.jsonl)."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import Stack  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402

RES = RESULTS_DIR
OUT = os.path.join(RES, "g5_tasks.json")
TASKS = "TaskCreate,TaskUpdate,TaskList,TaskGet"
# the sub-agent's own script sits inside the Agent call's JSON; written as JSON escapes so the outer [[...]] / ';;' parse
# of the fake model does not see it, and json.loads (fake model) turns it back into [[seq: ... ;; ...]]
LB, SC, RB = "\\u005b\\u005b", "\\u003b\\u003b", "\\u005d\\u005d"
TASK_TURN = ('[[seq: tool:TaskCreate|{"subject":"probe","description":"probe task","activeForm":"probing"} ;; '
             'tool:TaskUpdate|{"taskId":"1","status":"completed"} ;; say:ok]]')


def agent_call(desc, sub_script, then="say:main done"):
    return ('[[seq: tool:Agent|{"description":"%s","prompt":"P %sseq: %s%s","subagent_type":"general-purpose"} ;; %s]]'
            % (desc, LB, sub_script.replace(";;", SC), RB, then))


def brief(ev, t0):
    t = ev.get("type")
    if t == "stream_event":
        return None
    st = ev.get("subtype")
    d = {"type": t + ("/" + st if st else "")}
    for k in ("task_id", "tool_use_id", "status", "is_backgrounded", "task_type", "summary", "description", "isReplay",
              "isSynthetic", "parent_tool_use_id", "command_uuid", "state"):
        v = ev.get(k)
        if v not in (None, ""):
            d[k] = v[:140] if isinstance(v, str) else v
    if t in ("user", "assistant"):
        c = (ev.get("message") or {}).get("content")
        if isinstance(c, str):
            d["content"] = c[:200]
        elif isinstance(c, list):
            d["blocks"] = [[b.get("type"), (b.get("name") or (b.get("text") or "")[:60]
                                            or json.dumps(b.get("content"), ensure_ascii=False)[:120])] for b in c]
        tur = ev.get("tool_use_result")
        if isinstance(tur, dict) and ("isAsync" in tur or "status" in tur):
            d["tool_use_result"] = {k: tur.get(k) for k in ("isAsync", "status", "agentId") if k in tur}
    if t == "result":
        d.update(is_error=ev.get("is_error"), num_turns=ev.get("num_turns"), result=str(ev.get("result"))[:80])
    if t == "system" and st == "init":
        d["tools_n"] = len(ev.get("tools") or [])
    return d


def briefs(evs, t0):
    return [b for b in (brief(e, t0) for e in evs) if b]


def results(evs):
    out = []
    for e in evs:
        if e.get("type") == "user":
            for b in (e.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    out.append({"error": bool(b.get("is_error")), "text": txt[:160]})
    return out


def wait_results(eng, start, n, timeout):
    """index after the n-th result event at/after start (or None)."""
    i = start
    for _ in range(n):
        j, ev = eng.wait_result(i, timeout)
        if ev is None:
            return None
        i = j + 1
    return i


def q8a(st):
    out = {}
    for name, args in (("with_flag", ("--allowedTools", TASKS)), ("baseline", ())):
        eng = st.engine(*args, name="q8a-" + name, cwd=st.work)
        eng.init()
        n0 = len(st.fake.requests)
        evs, res = eng.run_turn(TASK_TURN)
        init = next((e for e in evs if e.get("type") == "system" and e.get("subtype") == "init"), {})
        tools = init.get("tools") or []
        sent = [r["tools"] for r in st.fake.requests[n0:] if r.get("tools")]
        out[name] = {"init_has_TaskCreate": "TaskCreate" in tools,
                     "init_task_tools": [x for x in tools if x.startswith("Task") or x in ("TodoWrite", "ToolSearch")],
                     "model_got_TaskCreate_schema": bool(sent) and "TaskCreate" in sent[0],
                     "model_tools_n": len(sent[0]) if sent else 0,
                     "results": results(evs), "turn_ok": bool(res) and not res.get("is_error")}
        eng.close()
        print("Q8a %-9s init_has_TaskCreate=%s schema_sent=%s results=%s" % (
            name, out[name]["init_has_TaskCreate"], out[name]["model_got_TaskCreate_schema"],
            [r["text"][:50] for r in out[name]["results"]]))
    return out


def q8b(st):
    eng = st.engine("--allowedTools", TASKS, name="q8b", cwd=st.work)
    eng.init()
    start = eng.user(agent_call("probe agent", "read:calc.py ;; slow:30"))
    t_sent = time.time()
    first = wait_results(eng, start, 1, 60)
    t_first = time.time()
    second = wait_results(eng, first or start, 1, 60) if first else None
    t_second = time.time()
    evs = eng.events_from(start)
    out = {"main_result_after_s": round(t_first - t_sent, 2),
           "notification_turn_result": second is not None,
           "notification_turn_after_s": round(t_second - t_sent, 2) if second else None,
           "agent_tool_results": results(evs)[:1],
           "stream": briefs(evs, t_sent)}
    if first:
        tail = eng.events_from(first)
        k = next((i for i, e in enumerate(tail) if e.get("type") in ("assistant", "stream_event")), len(tail))
        out["before_notification_turn_output"] = briefs(tail[:k], t_sent)
    eng.dump(os.path.join(RES, "g5_q8b.raw.jsonl"))
    eng.close()
    print("Q8b main result after %.1fs; notification turn: %s; events before its output: %s" % (
        out["main_result_after_s"], out["notification_turn_result"],
        [b["type"] for b in out.get("before_notification_turn_output", [])]))
    return out


def q8c(st):
    eng = st.engine("--allowedTools", TASKS, name="q8c", cwd=st.work)
    eng.init()
    start = eng.user(agent_call("probe agent c", "read:calc.py ;; slow:30"))
    first = wait_results(eng, start, 1, 60)
    m = eng.user("[[seq: slow:80]]")              # a long turn of ours: the agent finishes while it runs
    r1 = wait_results(eng, m, 1, 90)
    r2 = wait_results(eng, r1, 1, 30) if r1 else None
    evs = eng.events_from(first or start)
    out = {"main_turn_done": first is not None, "user_turn_done": r1 is not None, "turn_after_user_turn": r2 is not None,
           "stream": briefs(evs, 0)}
    eng.dump(os.path.join(RES, "g5_q8c.raw.jsonl"))
    eng.close()
    order = [b["type"] for b in out["stream"] if b["type"] in ("result/success", "result/error_during_execution",
                                                                 "system/task_notification", "command_lifecycle", "user")]
    print("Q8c order:", order)
    return out


def main():
    os.makedirs(RES, exist_ok=True)
    doc = {"engine": "2.1.328", "when": time.strftime("%Y-%m-%d %H:%M:%S")}
    with Stack("g5q8", upstream=FakeUpstream(0, name="q8", token_delay=0.1)) as st:
        with open(os.path.join(st.work, "calc.py"), "w", encoding="utf-8") as f:
            f.write("def add(a, b):\n    return a + b\n")
        for name, fn in (("q8a", q8a), ("q8b", q8b), ("q8c", q8c)):
            try:
                doc[name] = fn(st)
            except Exception as e:                      # keep what the other questions found
                doc[name] = {"error": "%s: %s" % (type(e).__name__, e)}
                print(name, "failed:", doc[name]["error"])
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print("->", OUT)


if __name__ == "__main__":
    main()
