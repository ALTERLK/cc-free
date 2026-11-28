#!/usr/bin/env python3
"""g6_probe3.py - G6 probe, part 3 (offline, zero cost): the message uuid cc-free gives the engine.

Real Claude Code 2.1.328 + real gateway + the offline fake model (testkit\\harness.py); everything under gui\\testkit\\run.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g6_probe3.py

Q20 a message sent with "uuid": X while idle: is X the transcript row's uuid, and the echo's (--replay-user-messages)?
Q21 an explicit checkpoint on T1's end, a plain resume, and a message with "uuid": Y written right after the initialize
    request (before its answer, the way the backend sends an edit): row uuid Y? parent = the checkpoint's leaf?
Q22 the same text again as a list of blocks (a retry of a message that was a plain string): which content lands in the
    transcript, and does rewind_files (dry run) know the new message by Y2?
Results: g0\\results\\g6_branches3.json"""
import json
import os
import sys
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, HERE)
from g6_probe import ON, Stack, append_checkpoint, entries, lines, prompt_entry, show, short, transcript_path  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g6_branches3.json")


def send_user(eng, text, u, as_list=True):
    content = [{"type": "text", "text": text}] if as_list else text
    eng.send({"type": "user", "uuid": u, "message": {"role": "user", "content": content}})


def wait_result(eng, start, timeout=120):
    _, ev = eng.wait_for(lambda e: e.get("type") == "result", timeout, start)
    return ev


def echoed(eng, start):
    return [e.get("uuid") for e in eng.events_from(start) if e.get("type") == "user" and e.get("isReplay")]


def row(stack, sid, u):
    for _i, e in entries(stack, sid):
        if e.get("uuid") == u:
            return {"type": e.get("type"), "parent": e.get("parentUuid"), "content": e.get("message", {}).get("content")}
    return None


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stack = Stack("g6b3")
    res = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    t_start = time.time()
    try:
        sid = str(uuid.uuid4())
        eng = stack.engine("--session-id", sid, extra_env=ON, cwd=stack.work)
        eng.init()
        # Q20
        x1 = str(uuid.uuid4())
        m = eng.mark()
        send_user(eng, "first question [[say: answer one]]", x1)
        r1 = wait_result(eng, m)
        x2 = str(uuid.uuid4())
        m = eng.mark()
        send_user(eng, "second question [[say: answer two]]", x2, as_list=False)
        r2 = wait_result(eng, m)
        eng.close()
        base = lines(stack, sid)
        p1, p2 = prompt_entry(base, "first question"), prompt_entry(base, "second question")
        res["Q20"] = {"results": [(r1 or {}).get("subtype"), (r2 or {}).get("subtype")],
                      "row_uuid_is_ours": [bool(p1) and p1["uuid"] == x1, bool(p2) and p2["uuid"] == x2],
                      "echo_uuids_are_ours": [x1 in echoed(eng, 0), x2 in echoed(eng, 0)],
                      "transcript": show(base)}

        # Q21 - checkpoint on T1's end, resume, message right after the initialize request
        a1 = p2["parent"]
        append_checkpoint(transcript_path(stack, sid), sid, a1, "first question")
        e2 = stack.engine("--resume", sid, extra_env=ON, cwd=stack.work)
        y = str(uuid.uuid4())
        m = e2.mark()
        e2.send({"type": "control_request", "request_id": "req_init_q21", "request": {"subtype": "initialize"}})
        send_user(e2, "second question edited [[say: answer two b]]", y)
        r3 = wait_result(e2, m)
        init_ok = any(e.get("type") == "control_response" and (e.get("response") or {}).get("request_id") == "req_init_q21"
                      and (e.get("response") or {}).get("subtype") == "success" for e in e2.events_from(0))
        # Q22 - retry of the plain-string first... here: the edited prompt again, as a list (same text)
        y2 = str(uuid.uuid4())
        m = e2.mark()
        send_user(e2, "third question [[say: answer three]]", y2)
        r4 = wait_result(e2, m)
        dry = e2.control("rewind_files", user_message_id=y2, dry_run=True)
        e2.close()
        after = lines(stack, sid)
        ry = row(stack, sid, y)
        res["Q21"] = {"init_ok": init_ok, "result": (r3 or {}).get("subtype"), "row": ry is not None,
                      "row_parent_is_checkpoint_leaf": bool(ry) and ry["parent"] == a1,
                      "echo_uuid_is_ours": y in echoed(e2, 0), "transcript": show(after)}
        ry2 = row(stack, sid, y2)
        res["Q22"] = {"result": (r4 or {}).get("subtype"), "row": ry2 is not None,
                      "row_parent": short((ry2 or {}).get("parent")), "content_kind": type((ry2 or {}).get("content")).__name__,
                      "rewind_dry_run": dry}
    except Exception:
        res["error"] = traceback.format_exc()
    finally:
        res["seconds"] = round(time.time() - t_start, 1)
        res["model_requests"] = len(stack.fake.main_requests())
        stack.stop()
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k not in ("Q20", "Q21")}, ensure_ascii=False, indent=1)[:3000])
    for k in ("Q20", "Q21"):
        if k in res:
            print(k, json.dumps({a: b for a, b in res[k].items() if a != "transcript"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
