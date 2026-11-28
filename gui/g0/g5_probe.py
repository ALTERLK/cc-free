#!/usr/bin/env python3
"""g5_probe.py - G5 probe: permission suggestions, "always allow" rules, deny patterns, queued-message controls.
Offline, zero cost: real Claude Code 2.1.328 + real gateway + the scripted fake model (testkit\\harness.py). Every file it
touches lives under gui\\testkit\\run\\ (the "secret" files are fake one-liners made here); the real .cc-free is never used.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g5_probe.py [q1] [q2] [q3] [q4]      (default: all)

Q1  which actions ask in manual mode, and what the engine suggests with each ask (permission_suggestions etc.)
Q2  answering allow + updatedPermissions with destination "session": the engine's own rules, our exact / wildcard rules,
    addDirectories -> does the same action stop asking? does anything get written to disk?
Q3  --settings <file> with permissions.allow / deny: which Windows path spellings does a Read / Edit deny rule match,
    does a Bash wildcard deny work, does a Read deny also stop `cat` in Bash?
Q4  queued messages: cancel_async_message, interrupt{send_now}, interrupt{cancel_queued}, priority next vs later.
Results: g0\\results\\g5_permissions.json and g5_<probe>.raw.jsonl"""
import json
import os
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import RUN, Stack  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402

RES = RESULTS_DIR
OUT = os.path.join(RES, "g5_permissions.json")
KEEP = ("tool_name", "input", "permission_suggestions", "decision_reason", "decision_reason_type", "blocked_path")
FAKE = "FAKE_SECRET=probe-only-not-a-key\n"


def fw(p):
    return p.replace("\\", "/")


def put(path, text=FAKE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def brief(rq):
    out = {k: rq.get(k) for k in KEEP if k in rq}
    out["other_keys"] = sorted(set(rq) - set(KEEP) - {"subtype", "display_name", "tool_use_id", "description"})
    return out


def tool_results(evs):
    out = []
    for e in evs:
        c = (e.get("message") or {}).get("content") if e.get("type") == "user" else None
        for b in c if isinstance(c, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                cont = b.get("content")
                text = cont if isinstance(cont, str) else " ".join(x.get("text", "") for x in (cont or []) if isinstance(x, dict))
                out.append({"error": bool(b.get("is_error")), "text": text[:240]})
    return out


def answer(eng, ev, body):
    eng.send({"type": "control_response", "response": {"subtype": "success", "request_id": ev["request_id"], "response": body}})


def allow(rq, perms=None):
    body = {"behavior": "allow", "updatedInput": rq.get("input") or {}}
    if perms is not None:
        body["updatedPermissions"] = perms
    return body


def deny(rq, msg="denied by probe"):
    return {"behavior": "deny", "message": msg}


def turn(eng, text, decide=deny, timeout=60):
    """One user turn; decide(rq) -> response body for every can_use_tool. Returns dict(asks, result, tool_results)."""
    asks = []
    start = eng.user(text)
    i, result, deadline = start, None, time.time() + timeout
    while time.time() < deadline:
        j, ev = eng.wait_for(lambda e: e.get("type") == "result" or (
            e.get("type") == "control_request" and (e.get("request") or {}).get("subtype") == "can_use_tool"),
            timeout=max(1, deadline - time.time()), start=i)
        if ev is None:
            break
        i = j + 1
        if ev.get("type") == "result":
            result = ev
            break
        asks.append(brief(ev["request"]))
        answer(eng, ev, decide(ev["request"]))
    evs = eng.events_from(start)
    return {"asks": asks, "asked": len(asks), "result": (result or {}).get("subtype"),
            "tool_results": tool_results(evs)}


def dump(eng, name):
    try:
        eng.dump(os.path.join(RES, "g5_%s.raw.jsonl" % name))
    except Exception:
        pass


# ---- Q1: what asks, and what is suggested ----------------------------------------------------------------------------
def q1(st):
    out = {}
    outside = os.path.join(RUN, "outside-" + st.tag)
    put(os.path.join(outside, "note.txt"), "FAKE note\n")
    put(os.path.join(st.work, "calc.py"), "def add(a, b):\n    return a - b\n")
    os.makedirs(os.path.join(st.work, "sub"), exist_ok=True)
    o = fw(outside)
    cases = [
        ("bash_unittest", "[[bash:python -m unittest]]"),
        ("bash_npm_test", "[[bash:npm test]]"),
        ("bash_rm_rel", "[[bash:rm -f junk.txt]]"),
        ("bash_cat_in", "[[bash:cat calc.py]]"),
        ("bash_cat_out_abs", "[[bash:cat %s/note.txt]]" % o),
        ("bash_cat_out_rel", "[[bash:cat ../%s/note.txt]]" % os.path.basename(outside)),
        ("bash_ls", "[[bash:ls -la]]"),
        ("bash_git_push", "[[bash:git push origin main]]"),
        ("bash_compound", "[[bash:python -m unittest && echo done]]"),
        ("bash_redirect_in", "[[bash:echo hi > out.txt]]"),
        ("bash_powershell", "[[bash:powershell -NoProfile -Command Get-ChildItem]]"),
        ("bash_cd_in", "[[bash:cd sub && ls]]"),
        ("bash_sleep", "[[bash:sleep 1]]"),
        ("read_in", "[[read:%s]]" % os.path.join(st.work, "calc.py")),
        ("read_out", "[[read:%s]]" % os.path.join(outside, "note.txt")),
        ("write_in", "[[write:%s|hello]]" % os.path.join(st.work, "new.txt")),
        ("write_out", "[[write:%s|hello]]" % os.path.join(outside, "w.txt")),
        ("edit_out", "[[edit:%s|FAKE|X]]" % os.path.join(outside, "note.txt")),
        ("webfetch", '[[tool:WebFetch|{"url": "http://127.0.0.1:9/", "prompt": "x"}]]'),
    ]
    eng = st.engine(name="q1", cwd=st.work)
    eng.init()
    for label, text in cases:
        try:
            out[label] = turn(eng, text)
        except Exception as e:                                   # keep going
            out[label] = {"error": repr(e)}
    dump(eng, "q1")
    eng.close()
    return out


# ---- Q2: session rules through updatedPermissions ------------------------------------------------------------------
def q2(st):
    out = {}
    outside = os.path.join(RUN, "outside2-" + st.tag)
    put(os.path.join(outside, "a.txt"), "a\n")
    put(os.path.join(outside, "b.txt"), "b\n")
    eng = st.engine(name="q2", cwd=st.work)
    eng.init()
    before = sorted(os.listdir(st.home)) if os.path.isdir(st.home) else []

    def engine_rules(rq):
        return allow(rq, [dict(s, destination="session") for s in rq.get("permission_suggestions") or []
                          if s.get("type") == "addRules"])

    out["a_engine_rule"] = turn(eng, "[[bash:python -m unittest]]", engine_rules)
    out["a_same_again"] = turn(eng, "[[bash:python -m unittest]]")
    out["a_with_more_args"] = turn(eng, "[[bash:python -m unittest -v]]")

    def exact(rq):
        return allow(rq, [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "rm -f junk1.txt"}],
                           "behavior": "allow", "destination": "session"}])
    out["b_exact_rule"] = turn(eng, "[[bash:rm -f junk1.txt]]", exact)
    out["b_same_again"] = turn(eng, "[[bash:rm -f junk1.txt]]")
    out["b_other_file"] = turn(eng, "[[bash:rm -f junk2.txt]]")

    def wildcard(rq):
        return allow(rq, [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "npm test *"}],
                           "behavior": "allow", "destination": "session"}])
    out["c_wildcard_rule"] = turn(eng, "[[bash:npm test]]", wildcard)
    out["c_same_again"] = turn(eng, "[[bash:npm test]]")
    out["c_with_args"] = turn(eng, "[[bash:npm test -- --watch]]")
    out["c_chained"] = turn(eng, "[[bash:npm test; rm -f junk3.txt]]")

    def legacy(rq):
        return allow(rq, [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "node --version:*"}],
                           "behavior": "allow", "destination": "session"}])
    out["d_legacy_prefix_rule"] = turn(eng, "[[bash:node --version && echo x]]", legacy)
    out["d_same_again"] = turn(eng, "[[bash:node --version && echo x]]")

    def dirs(rq):
        return allow(rq, [{"type": "addDirectories", "directories": [outside], "destination": "session"}])
    out["e_add_directory"] = turn(eng, "[[read:%s]]" % os.path.join(outside, "a.txt"), dirs)
    out["e_other_file_same_dir"] = turn(eng, "[[read:%s]]" % os.path.join(outside, "b.txt"))

    out["files_written"] = {
        "work_dot_claude": os.path.exists(os.path.join(st.work, ".claude")),
        "home_new_entries": sorted(set(os.listdir(st.home)) - set(before)) if os.path.isdir(st.home) else None,
        "home_settings": [f for f in os.listdir(st.home) if f.startswith("settings")] if os.path.isdir(st.home) else None,
    }
    dump(eng, "q2")
    eng.close()
    return out


# ---- Q3: --settings allow / deny -------------------------------------------------------------------------------------
def q3(st):
    out = {}
    sec = os.path.join(RUN, "q3sec-" + st.tag)                   # outside the project
    files = {n: os.path.join(sec, n + ".env") for n in ("s1", "s2", "s3", "s4", "s5", "s6", "s7")}
    for p in files.values():
        put(p)
    inproj = os.path.join(st.work, "inproj.env")
    inproj2 = os.path.join(st.work, "inproj2.env")
    put(inproj)
    put(inproj2)
    gitbash = lambda p: "/" + p[0].lower() + fw(p[2:])          # E:\a\b -> /e/a/b
    deny_rules = {
        "s1_double_slash_fw": "Read(//%s)" % fw(files["s1"]),
        "s2_windows_backslash": "Read(%s)" % files["s2"],
        "s3_single_slash_fw": "Read(/%s)" % fw(files["s3"]),
        "s4_drive_fw": "Read(%s)" % fw(files["s4"]),
        "s5_gitbash": "Read(/%s)" % gitbash(files["s5"]),
        "s6_edit_double_slash": "Edit(//%s)" % fw(files["s6"]),
        "s7_glob_anywhere": "Read(**/s7.env)",
        "inproj_glob": "Read(**/inproj.env)",
        "inproj2_bash_wildcard": "Bash(cat *inproj2.env*)",
    }
    settings = {"permissions": {"allow": ["Bash(python -m unittest *)", "Bash(python -m unittest)"],
                                "deny": list(deny_rules.values())}}
    sfile = os.path.join(RUN, "q3settings-%s.json" % st.tag)
    with open(sfile, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=1)
    out["settings"] = settings
    eng = st.engine("--settings", sfile, name="q3", cwd=st.work)
    init = eng.init()
    out["init"] = (init or {}).get("subtype")
    for n in ("s1", "s2", "s3", "s4", "s5", "s7"):
        out["read_" + n] = turn(eng, "[[read:%s]]" % files[n])
    out["write_s6"] = turn(eng, "[[write:%s|X]]" % files["s6"])
    out["read_inproj"] = turn(eng, "[[read:%s]]" % inproj)
    out["bash_cat_inproj"] = turn(eng, "[[bash:cat inproj.env]]")
    out["bash_cat_inproj2"] = turn(eng, "[[bash:cat inproj2.env]]")
    out["bash_cat_s1_abs"] = turn(eng, "[[bash:cat %s]]" % fw(files["s1"]))
    out["bash_unittest_allowed"] = turn(eng, "[[bash:python -m unittest]]")
    out["bash_unittest_v_allowed"] = turn(eng, "[[bash:python -m unittest -v]]")
    out["deny_rules"] = deny_rules
    dump(eng, "q3")
    eng.close()
    return out


# ---- Q4: queued messages -------------------------------------------------------------------------------------------
def send_user(eng, text, mid=None, priority=None):
    msg = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
    if mid:
        msg["uuid"] = mid
    if priority:
        msg["priority"] = priority
    start = eng.mark()
    eng.send(msg)
    return start


def kinds(evs):
    seq = []
    for e in evs:
        k = "%s/%s" % (e.get("type"), e.get("subtype") or "")
        if e.get("type") == "stream_event":
            continue
        if e.get("type") == "user":
            c = (e.get("message") or {}).get("content")
            txt = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
            k += "[%s%s]" % (txt[:24], " replay" if e.get("isReplay") else "")
        if not seq or seq[-1] != k:
            seq.append(k)
    return seq


def upstream_saw(st, marker):
    return [i for i, r in enumerate(st.fake.requests) if any(marker in t for t in r.get("user_texts") or [])]


def q4(st):
    out = {}
    eng = st.engine(name="q4", cwd=st.work)
    eng.init()

    def first_delta(start):
        return eng.wait_for(lambda e: e.get("type") == "stream_event", 30, start)

    # T1: queue M2 during a slow turn, then cancel_async_message
    st.fake.reset()
    s = send_user(eng, "T1 [[slow:30]]")
    first_delta(s)
    m2 = str(uuid.uuid4())
    send_user(eng, "M2-cancel-me [[say:M2 answered]]", m2)
    time.sleep(1.0)
    r = eng.control("cancel_async_message", message_uuid=m2)
    _, res = eng.wait_result(s, 60)
    time.sleep(4)
    out["t1_cancel_async_message"] = {"response": r, "turn1_result": (res or {}).get("subtype"),
                                      "m2_reached_model_in_requests": upstream_saw(st, "M2-cancel-me"),
                                      "events": kinds(eng.events_from(s))}

    # T2: queue M3, then interrupt{send_now, message_uuid}
    st.fake.reset()
    s = send_user(eng, "T2 [[slow:30]]")
    first_delta(s)
    m3 = str(uuid.uuid4())
    send_user(eng, "M3-send-now [[say:M3 answered]]", m3)
    time.sleep(1.0)
    t0 = time.time()
    r = eng.control("interrupt", send_now=True, message_uuid=m3)
    _, res = eng.wait_result(s, 30)
    took = round(time.time() - t0, 2)
    time.sleep(5)
    results = [e.get("subtype") for e in eng.events_from(s) if e.get("type") == "result"]
    out["t2_interrupt_send_now"] = {"response": r, "first_result_after_s": took, "results": results,
                                    "m3_reached_model_in_requests": upstream_saw(st, "M3-send-now"),
                                    "events": kinds(eng.events_from(s))}

    # T3: queue M4, then interrupt{cancel_queued}
    st.fake.reset()
    s = send_user(eng, "T3 [[slow:30]]")
    first_delta(s)
    m4 = str(uuid.uuid4())
    send_user(eng, "M4-dropped [[say:M4 answered]]", m4)
    time.sleep(1.0)
    r = eng.control("interrupt", cancel_queued=True)
    eng.wait_result(s, 30)
    time.sleep(5)
    results = [e.get("subtype") for e in eng.events_from(s) if e.get("type") == "result"]
    out["t3_interrupt_cancel_queued"] = {"response": r, "results": results,
                                         "m4_reached_model_in_requests": upstream_saw(st, "M4-dropped"),
                                         "events": kinds(eng.events_from(s))}

    # T4 / T5: priority next vs later during a multi-round tool turn
    for label, prio in (("t4_priority_next", "next"), ("t5_priority_later", "later"), ("t6_no_priority", None)):
        st.fake.reset()
        marker = "Q-%s" % label
        s = send_user(eng, "%s turn [[seq: bash:sleep 3 ;; bash:sleep 3 ;; say:done-%s]]" % (label, label))
        sent = False
        deadline = time.time() + 60
        i = s
        while time.time() < deadline:
            j, ev = eng.wait_for(lambda e: e.get("type") == "result" or (
                e.get("type") == "control_request" and (e.get("request") or {}).get("subtype") == "can_use_tool"), 30, i)
            if ev is None:
                break
            i = j + 1
            if ev.get("type") == "control_request":
                answer(eng, ev, allow(ev["request"]))
                if not sent:
                    time.sleep(0.5)
                    send_user(eng, "%s [[say:%s answered]]" % (marker, marker), str(uuid.uuid4()), prio)
                    sent = True
                continue
            if not sent:                                         # sleep was auto-allowed: send after the first tool event
                pass
            break
        if not sent:
            send_user(eng, "%s [[say:%s answered]]" % (marker, marker), str(uuid.uuid4()), prio)
        time.sleep(8)
        reqs = st.fake.requests
        out[label] = {"requests": [{"i": n, "step": r.get("step"), "reply": r.get("reply"),
                                    "has_marker": any(marker in t for t in r.get("user_texts") or []),
                                    "last_user": (r.get("last_user") or "")[:60]} for n, r in enumerate(reqs) if r.get("tools")],
                      "results": [e.get("result", "")[:60] for e in eng.events_from(s) if e.get("type") == "result"],
                      "events": kinds(eng.events_from(s))}
    dump(eng, "q4")
    eng.close()
    return out


def main():
    want = set(a.lower() for a in sys.argv[1:]) or {"q1", "q2", "q3", "q4"}
    os.makedirs(RES, exist_ok=True)
    res = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as fh:
                res = json.load(fh)
        except ValueError:
            res = {}
    for name, fn in (("q1", q1), ("q2", q2), ("q3", q3), ("q4", q4)):
        if name not in want:
            continue
        st = Stack("g5" + name, upstream=FakeUpstream(0, name="fake", token_delay=0.25))
        t0 = time.time()
        try:
            res[name] = fn(st)
        except Exception as e:
            res[name] = {"crashed": repr(e)}
        finally:
            st.stop()
        res[name + "_seconds"] = round(time.time() - t0, 1)
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
        print("%s done in %.0fs" % (name, time.time() - t0), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
