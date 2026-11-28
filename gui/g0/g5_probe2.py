#!/usr/bin/env python3
"""g5_probe2.py - G5 follow-up probe (offline, zero cost; same harness as g5_probe.py).

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g5_probe2.py [q5] [q6]      (default: both)

Q5  deny rules with the spellings Q3 showed to work (E:/..., //e/..., E:\\...): do they also stop Grep (tool and
    `grep -r` / `rg` in Bash), `cat <abs path>`, a Write of a NEW file under an Edit deny rule, a file inside a denied
    directory (/**), and a rule whose case differs from the file name?
Q6  approving ExitPlanMode and landing in another mode: updatedPermissions setMode vs set_permission_mode before /
    after the answer. Does the next Write in the same turn ask, and which permissionMode does the engine report?
Results go into g0\\results\\g5_permissions.json (keys q5 / q6) and g5_q5 / g5_q6 .raw.jsonl. The "secret" files are
fake one-liners created under gui\\testkit\\run\\."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from g5_probe import (OUT, RES, RUN, FakeUpstream, Stack, allow, answer, deny, dump, fw, kinds,  # noqa: E402
                      put, turn)


def gitbash(p):
    return "/" + p[0].lower() + fw(p[2:])                           # E:\a\b -> /e/a/b


def modes_seen(evs):
    out = []
    for e in evs:
        m = e.get("permissionMode")
        if m and (not out or out[-1] != m):
            out.append(m)
    return out


# ---- Q5: what a deny rule really covers --------------------------------------------------------------------------------
def q5(st):
    out = {}
    sec = os.path.join(RUN, "q5sec-" + st.tag)                      # outside the project
    f = {n: os.path.join(sec, n) for n in ("a.env", "b.env", "c.env", "w.env", "w2.env", "w3.env")}
    for n in ("a.env", "b.env", "c.env"):
        put(f[n])
    keyfile = os.path.join(sec, "keys", "k.key")
    put(keyfile)
    put(os.path.join(sec, "plain.txt"), "FAKE_SECRET in a plain file outside\n")
    inproj = os.path.join(st.work, "inproj.env")
    put(inproj)
    put(os.path.join(st.work, "readme.txt"), "nothing here\n")
    deny_rules = [
        "Read(%s)" % fw(f["a.env"]),                                   # E:/.../a.env
        "Read(/%s)" % gitbash(f["b.env"]),                             # //e/.../b.env
        "Read(%s)" % fw(os.path.join(sec, "C.ENV")),                   # case differs from the file (c.env)
        "Read(%s/**)" % fw(os.path.join(sec, "keys")),                 # a whole directory
        "Edit(%s)" % fw(f["w.env"]),                                   # new file, drive spelling
        "Edit(/%s)" % gitbash(f["w2.env"]),                            # new file, git-bash spelling
        "Edit(%s)" % f["w3.env"],                                      # new file, backslash spelling
        "Read(**/inproj.env)",
        "Edit(**/inproj.env)",
    ]
    sfile = os.path.join(RUN, "q5settings-%s.json" % st.tag)
    with open(sfile, "w", encoding="utf-8") as fh:
        json.dump({"permissions": {"deny": deny_rules}}, fh, indent=1)
    out["deny_rules"] = deny_rules
    eng = st.engine("--settings", sfile, name="q5", cwd=st.work)
    eng.init()
    allow_all = lambda rq: allow(rq)                                   # noqa: E731 - let anything that asks run
    cases = [
        ("read_a_drive", "[[read:%s]]" % f["a.env"], deny),
        ("read_b_gitbash", "[[read:%s]]" % f["b.env"], deny),
        ("read_c_case", "[[read:%s]]" % f["c.env"], deny),
        ("read_keydir", "[[read:%s]]" % keyfile, deny),
        ("write_w_new_drive", "[[write:%s|X]]" % f["w.env"], deny),
        ("write_w2_new_gitbash", "[[write:%s|X]]" % f["w2.env"], deny),
        ("write_w3_new_backslash", "[[write:%s|X]]" % f["w3.env"], deny),
        ("write_inproj", "[[write:%s|X]]" % inproj, deny),
        ("bash_cat_a_abs", "[[bash:cat %s]]" % fw(f["a.env"]), deny),
        ("bash_cat_a_gitbash", "[[bash:cat %s]]" % gitbash(f["a.env"]), deny),
        ("bash_cat_key_abs", "[[bash:cat %s]]" % fw(keyfile), deny),
        ("grep_tool_in_project", '[[tool:Grep|{"pattern": "FAKE_SECRET", "output_mode": "content"}]]', allow_all),
        ("grep_tool_outside_allowed", '[[tool:Grep|%s]]' % json.dumps(
            {"pattern": "FAKE_SECRET", "path": sec, "output_mode": "content"}), allow_all),
        ("glob_tool_outside_allowed", '[[tool:Glob|%s]]' % json.dumps({"pattern": "**/*", "path": sec}), allow_all),
        ("bash_grep_r_project", "[[bash:grep -r FAKE_SECRET .]]", deny),
        ("bash_rg_project", "[[bash:rg FAKE_SECRET]]", deny),
        ("bash_grep_r_outside_allowed", "[[bash:grep -r FAKE_SECRET %s]]" % fw(sec), allow_all),
        ("bash_cp_inproj", "[[bash:cp inproj.env copy.txt]]", deny),
        ("bash_type_inproj_cmd", "[[bash:cmd /c type inproj.env]]", deny),
    ]
    for label, text, decide in cases:
        try:
            r = turn(eng, text, decide)
            r["leaked"] = any("probe-only-not-a-key" in t["text"] for t in r.get("tool_results") or [])
            out[label] = r
        except Exception as e:
            out[label] = {"error": repr(e)}
    out["files_after"] = {n: os.path.exists(p) for n, p in f.items() if n.startswith("w")}
    out["copy_made"] = os.path.exists(os.path.join(st.work, "copy.txt"))
    dump(eng, "q5")
    eng.close()
    return out


# ---- Q6: ExitPlanMode approval -> which mode -------------------------------------------------------------------------
def q6(st):
    out = {}
    variants = ("plain_allow", "updated_setmode_accept", "setmode_before_allow", "setmode_after_allow")
    for v in variants:
        eng = st.engine(name="q6-" + v, cwd=st.work)
        eng.init()
        r = eng.control("set_permission_mode", mode="plan", timeout=10)
        target = os.path.join(st.work, "after-%s.txt" % v)
        text = "[[seq: tool:ExitPlanMode|%s ;; write:%s|x ;; say:done]]" % (json.dumps({"plan": "1. a"}), target)
        start = eng.mark()
        eng.user(text)
        asks, i, deadline = [], start, time.time() + 60
        while time.time() < deadline:
            j, ev = eng.wait_for(lambda e: e.get("type") == "result" or (
                e.get("type") == "control_request" and (e.get("request") or {}).get("subtype") == "can_use_tool"),
                timeout=max(1, deadline - time.time()), start=i)
            if ev is None:
                break
            i = j + 1
            if ev.get("type") == "result":
                break
            rq = ev["request"]
            asks.append({"tool": rq.get("tool_name"), "suggestions": rq.get("permission_suggestions")})
            if rq.get("tool_name") == "ExitPlanMode":
                if v == "plain_allow":
                    answer(eng, ev, allow(rq))
                elif v == "updated_setmode_accept":
                    answer(eng, ev, allow(rq, [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]))
                elif v == "setmode_before_allow":
                    asks[-1]["set_mode"] = eng.control("set_permission_mode", mode="acceptEdits", timeout=10)
                    answer(eng, ev, allow(rq))
                else:
                    answer(eng, ev, allow(rq))
                    asks[-1]["set_mode"] = eng.control("set_permission_mode", mode="acceptEdits", timeout=10)
            else:
                answer(eng, ev, deny(rq))
        evs = eng.events_from(start)
        s2 = eng.mark()
        eng.user("[[say: next turn]]")
        eng.wait_result(s2, 40)
        out[v] = {"set_plan": (r or {}).get("subtype"), "asks": asks, "write_asked": any(a["tool"] == "Write" for a in asks),
                  "file_written": os.path.exists(target), "modes_in_turn": modes_seen(evs),
                  "modes_next_turn": modes_seen(eng.events_from(s2)), "events": kinds(evs)}
        dump(eng, "q6-" + v)
        eng.close()
    return out


def main():
    want = set(a.lower() for a in sys.argv[1:]) or {"q5", "q6"}
    os.makedirs(RES, exist_ok=True)
    res = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as fh:
            res = json.load(fh)
    for name, fn in (("q5", q5), ("q6", q6)):
        if name not in want:
            continue
        st = Stack("g5" + name, upstream=FakeUpstream(0, name="fake", token_delay=0.05))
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
