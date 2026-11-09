#!/usr/bin/env python3
"""g6_probe.py - G6 probe: editing, retrying, forking, switching branches and rewinding with the engine's own
mechanisms (offline, zero cost).

Real Claude Code 2.1.328 + real gateway + the offline fake model (testkit\\harness.py); everything under gui\\testkit\\run.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g6_probe.py

Three turns first (T2 edits a file), then:
Q0  --resume S, initialize, close without a turn: does a resume alone write anything?
Q1  --resume S --resume-session-at <T1's end> + a new prompt ("edit T2"): what does the model see, is the old branch
    still in the transcript, where does the new prompt hang?
Q2  plain --resume S afterwards: which branch does it continue?
Q3  --resume-session-at <T3's end> (on the OLD branch): refused? (the engine only searches the chain it loaded)
Q3b append an explicit checkpoint {"type":"last-prompt","leafUuid":<T3's end>,"explicit":true} (the engine's own
    format), then a plain --resume S: does it load the old branch?
Q4  --resume-drops-turn: accepted for exactly the dropped turn, refused when more would be dropped (and how)?
Q5  --resume-session-at <T1's end> --fork-session (+ Q5b with --session-id <new id>): new id, new file, contents,
    original unchanged?
Q6  which stream events carry a uuid, and do the echoed uuids match the transcript? (in every turn record)
Q7  rewind_files for T2's prompt in a live session resumed via a checkpoint, and --rewind-files on an idle one
Q9  --resume-session-at a uuid that is not in the transcript
Q12 an explicit checkpoint on an INNER entry (T1's end) + plain --resume: loaded up to there? where does the next
    prompt hang?
Plus every last-prompt line the engine wrote (keys, leaf, explicit).
Results: g0\\results\\g6_branches.json"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import BAT, CREATE_NO_WINDOW, ROOT, Stack  # noqa: E402

ON = {"CC_FREE_FILE_CHECKPOINTS": "1"}
ORIG = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
OUT = os.path.join(RESULTS_DIR, "g6_branches.json")
HEAD = re.compile(r"([A-Za-z][\w ,\-]*?) \[\[")
CHAIN = ("user", "assistant", "system", "attachment")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:16]


def short(u):
    return (u or "")[:8]


def transcript_path(stack, sid):
    for dp, _, fs in os.walk(os.path.join(stack.home, "projects")):
        if sid + ".jsonl" in fs:
            return os.path.join(dp, sid + ".jsonl")
    return None


def content_text(c):
    if isinstance(c, str):
        return c
    parts = []
    for b in c or []:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind == "text":
            parts.append(b.get("text", ""))
        elif kind in ("tool_use", "tool_result", "thinking", "image"):
            parts.append(kind + (":" + b.get("name", "") if kind == "tool_use" else ""))
    return " | ".join(parts)


def entries(stack, sid):
    p = transcript_path(stack, sid)
    out = []
    if p:
        with open(p, encoding="utf-8") as fh:
            for i, ln in enumerate(fh):
                try:
                    out.append((i, json.loads(ln)))
                except ValueError:
                    out.append((i, {"type": "?bad", "_raw": ln[:60]}))
    return out


def lines(stack, sid):
    """The transcript as small records: index, type, uuid, parentUuid, a short text."""
    out = []
    for i, e in entries(stack, sid):
        kind = e.get("type")
        if kind in ("user", "assistant"):
            text = content_text((e.get("message") or {}).get("content"))
        elif kind == "system":
            text = "%s %s" % (e.get("subtype") or "", str(e.get("content") or "")[:40])
        elif kind == "attachment":
            text = str((e.get("attachment") or {}).get("type") or "")
        elif kind == "last-prompt":
            text = "leaf=%s explicit=%s" % (short(e.get("leafUuid")), e.get("explicit"))
        else:
            text = "keys=" + ",".join(sorted(k for k in e if k != "type"))
        out.append({"i": i, "type": kind, "uuid": e.get("uuid"), "parent": e.get("parentUuid"),
                    "side": bool(e.get("isSidechain")), "text": text.replace("\n", " ")[:70]})
    return out


def show(ls):
    return ["%2d %-12s %-8s <- %-8s %s%s" % (x["i"], x["type"], short(x["uuid"]) or "-", short(x["parent"]) or "-",
                                             x["text"], " [side]" if x["side"] else "") for x in ls]


def prompt_entry(ls, head):
    for x in ls:
        if x["type"] == "user" and x["text"].split(" [[")[0] == head:
            return x
    return None


def chain_leaf(ls):
    for x in reversed(ls):
        if x["uuid"] and x["type"] in CHAIN and not x["side"]:
            return x["uuid"]
    return None


def branch_points(ls):
    kids = {}
    for x in ls:
        if x["uuid"] and x["parent"]:
            kids.setdefault(x["parent"], []).append("%s %s" % (short(x["uuid"]), x["text"][:28]))
    return {short(k): v for k, v in kids.items() if len(v) > 1}


def last_prompt_lines(stack, sid):
    return [{"i": i, "keys": sorted(e), "leaf": short(e.get("leafUuid")), "explicit": e.get("explicit"),
             "lastPrompt": (e.get("lastPrompt") or "")[:30]} for i, e in entries(stack, sid) if e.get("type") == "last-prompt"]


def append_checkpoint(path, sid, leaf, last_prompt=None):
    """An explicit checkpoint in the engine's own shape (see the engine's iwn(): type, lastPrompt, leafUuid, explicit,
    sessionId), appended as one line."""
    entry = {"type": "last-prompt"}
    if last_prompt:
        entry["lastPrompt"] = last_prompt
    entry.update(leafUuid=leaf, explicit=True, sessionId=sid)
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        last = b"\n"
        if size:
            fh.seek(size - 1)
            last = fh.read(1)
    with open(path, "ab") as fh:
        fh.write((("" if last == b"\n" else "\n") + json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
                 .encode("utf-8"))


def turn(eng, text, timeout=120):
    try:
        events, result = eng.run_turn(text, timeout=timeout)
    except OSError as e:
        return {"error": "engine gone: %s" % e, "stderr": eng.stderr[-6:]}
    head = text.split(" [[")[0]
    prompt = None
    for ev in events:
        if ev.get("type") == "user" and ev.get("uuid") and \
                content_text((ev.get("message") or {}).get("content")).split(" [[")[0] == head:
            prompt = ev["uuid"]
            break

    def kinds(pred):
        return sorted({"%s/%s" % (e.get("type"), e.get("subtype") or (e.get("event") or {}).get("type") or "")
                       for e in events if pred(e)})
    return {"prompt_uuid": prompt,
            "assistant_uuids": [short(e.get("uuid")) for e in events if e.get("type") == "assistant"],
            "result": (result or {}).get("subtype"), "result_text": ((result or {}).get("result") or "")[:60],
            "errors": (result or {}).get("errors"), "session_id": (result or {}).get("session_id"),
            "with_uuid": kinds(lambda e: e.get("uuid")), "without_uuid": kinds(lambda e: not e.get("uuid"))}


def seen(stack):
    """What the model was shown in the last main-loop request (system prompt left out; user turns by their heads)."""
    reqs = stack.fake.main_requests()
    if not reqs:
        return None
    r = reqs[-1]
    texts = list(r.get("user_texts") or [])
    out = []
    for role, tc, t in r["shape"]:
        if role == "user":
            full = texts.pop(0) if texts else t
            heads = [h.strip() for h in HEAD.findall(full)]
            out.append("user: " + (" + ".join(heads) if heads else "(%s)" % full[:30].replace("\n", " ")))
        else:
            out.append("%s%s: %s" % (role, "+tools" if tc else "", t[:30]))
    return out


def run_cli(stack, args, timeout=90):
    env = dict(os.environ, CC_FREE_ENV=stack.env_file, CC_FREE_HOME=stack.home, CC_FREE_CWD=stack.work, **ON)
    try:
        cp = subprocess.run(["cmd.exe", "/c", BAT] + list(args), cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
        return {"exit": cp.returncode, "stdout": cp.stdout.decode("utf-8", "replace").splitlines()[-8:],
                "stderr": cp.stderr.decode("utf-8", "replace").splitlines()[-8:]}
    except subprocess.TimeoutExpired:
        return {"exit": "timeout"}


def resumed(stack, sid, *extra):
    t0 = time.time()
    eng = stack.engine("--resume", sid, *extra, extra_env=ON, cwd=stack.work)
    init = eng.init()
    time.sleep(0.5)
    return eng, {"args": [short(a) if len(a) > 30 else a for a in extra], "init": (init or {}).get("subtype"),
                 "init_error": (init or {}).get("error"), "init_s": round(time.time() - t0, 1),
                 "alive": eng.alive(), "stderr": eng.stderr[-6:]}


def last_events(eng, n=3):
    return [json.dumps({k: v for k, v in ev.items() if k != "_t"}, ensure_ascii=False)[:400]
            for ev in eng.events_from(0)[-n:]]


def refused(stack, sid, *extra):
    """A resume that is expected to be refused: how does the refusal look, and does it write anything?"""
    p = transcript_path(stack, sid)
    size = os.path.getsize(p)
    stack.fake.reset()
    eng, info = resumed(stack, sid, *extra)
    out = {"start": info}
    if eng.alive():
        out["turn"] = turn(eng, "should be refused [[say: not refused]]", timeout=45)
        out["model_saw"] = seen(stack)
    time.sleep(0.5)
    out["stderr"] = eng.stderr[-6:]
    out["last_events"] = last_events(eng)
    eng.close()
    out["exit_code"] = eng.p.returncode
    out["transcript_grew"] = os.path.getsize(p) != size
    return out


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stack = Stack("g6br")
    target = os.path.join(stack.work, "calc.py")
    res = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    t_start = time.time()
    try:
        write(target, ORIG)
        sid = str(uuid.uuid4())
        eng = stack.engine("--session-id", sid, extra_env=ON, cwd=stack.work)
        eng.init()
        t1 = turn(eng, "first question [[say: answer one]]")
        t2 = turn(eng, "second question [[seq: read:%s ;; edit:%s|a - b|a + b ;; say: fixed it]]" % (target, target))
        t3 = turn(eng, "third question [[say: answer three]]")
        eng.close()
        p = transcript_path(stack, sid)
        base = lines(stack, sid)
        P1, P2, P3 = (prompt_entry(base, h) for h in ("first question", "second question", "third question"))
        a1, a2, a3 = P2["parent"], P3["parent"], chain_leaf(base)
        res["setup"] = {"T1": t1, "T2": t2, "T3": t3, "file_after_T2": read(target),
                        "echo_uuid_is_transcript_uuid": [t1["prompt_uuid"] == P1["uuid"], t2["prompt_uuid"] == P2["uuid"],
                                                         t3["prompt_uuid"] == P3["uuid"]],
                        "prompt_parents": [short(P1["parent"]), short(a1), short(a2)], "T3_end": short(a3),
                        "transcript": show(base)}

        # Q0 - a resume alone
        before = {"size": os.path.getsize(p), "sha": digest(p)}
        e0, info = resumed(stack, sid)
        e0.close()
        res["Q0_resume_alone"] = {"start": info, "transcript_untouched": digest(p) == before["sha"],
                                  "grew_by": os.path.getsize(p) - before["size"]}
        base = lines(stack, sid)

        # Q1 - edit T2: resume at T1's end, then the edited prompt
        stack.fake.reset()
        e1, info = resumed(stack, sid, "--resume-session-at", a1)
        q1 = {"start": info, "turn": turn(e1, "second question, edited [[say: edited answer]]"), "model_saw": seen(stack)}
        e1.close()
        after1 = lines(stack, sid)
        PE = prompt_entry(after1, "second question, edited")
        q1["file_only_appended"] = after1[:len(base)] == base
        q1["new_lines"] = show(after1[len(base):])
        q1["edited_prompt_parent_is_T1_end"] = bool(PE) and PE["parent"] == a1
        q1["echo_uuid_is_transcript_uuid"] = bool(PE) and q1["turn"]["prompt_uuid"] == PE["uuid"]
        leaf_b = chain_leaf(after1)
        res["Q1_edit"] = q1

        # Q2 - a plain resume: which branch?
        stack.fake.reset()
        e2, info = resumed(stack, sid)
        q2 = {"start": info, "turn": turn(e2, "plain resume [[say: plain]]"), "model_saw": seen(stack)}
        e2.close()
        PP = prompt_entry(lines(stack, sid), "plain resume")
        par = PP and PP["parent"]
        q2["continued_from"] = "the edited (newest) branch" if par == leaf_b else (
            "the old branch's end" if par == a3 else short(par))
        res["Q2_plain_resume"] = q2

        # Q3 - the old branch's end via --resume-session-at alone
        res["Q3_old_branch_by_session_at"] = refused(stack, sid, "--resume-session-at", a3)

        # Q3b - an explicit checkpoint on the old branch's end, then a plain resume; Q7a - live rewind there
        append_checkpoint(p, sid, a3, "third question")
        stack.fake.reset()
        e3, info = resumed(stack, sid)
        q3 = {"start": info, "turn": turn(e3, "after the old third [[say: old branch]]"), "model_saw": seen(stack)}
        write(target, FIXED)
        q7 = {"live": {"file_before": read(target)}}
        q7["live"]["dry_run"] = e3.control("rewind_files", user_message_id=P2["uuid"], dry_run=True)
        q7["live"]["rewind"] = e3.control("rewind_files", user_message_id=P2["uuid"])
        q7["live"]["restored"] = read(target) == ORIG
        e3.close()
        PA = prompt_entry(lines(stack, sid), "after the old third")
        q3["prompt_parent"] = short(PA and PA["parent"])
        q3["prompt_parent_is_T3_end"] = bool(PA) and PA["parent"] == a3
        res["Q3b_old_branch_by_checkpoint"] = q3

        # Q4 - --resume-drops-turn (the newest branch now ends with "after the old third")
        q4 = {}
        stack.fake.reset()
        e4, info = resumed(stack, sid, "--resume-session-at", PA["parent"], "--resume-drops-turn", PA["uuid"])
        q4["just_that_turn"] = {"start": info}
        if e4.alive():
            q4["just_that_turn"]["turn"] = turn(e4, "retry of after-old [[say: retried]]")
            q4["just_that_turn"]["model_saw"] = seen(stack)
        q4["just_that_turn"]["stderr"] = e4.stderr[-6:]
        e4.close()
        after4 = lines(stack, sid)
        PR = prompt_entry(after4, "retry of after-old")
        q4["just_that_turn"]["retry_parent_is_the_same"] = bool(PR) and PR["parent"] == PA["parent"]
        q4["just_that_turn"]["dropped_turn_still_in_file"] = any(x["uuid"] == PA["uuid"] for x in after4)
        q4["more_than_that_turn"] = refused(stack, sid, "--resume-session-at", a1, "--resume-drops-turn",
                                            (PR or PA)["uuid"])
        res["Q4_drops_turn"] = q4

        # Q5 - fork at T1's end; Q5b - the same with --session-id
        for key, extra in (("Q5_fork", ()), ("Q5b_fork_with_session_id", ("--session-id", str(uuid.uuid4())))):
            before_fork = {"size": os.path.getsize(p), "sha": digest(p)}
            names_before = {os.path.basename(a) for a, _ in stack.transcripts()}
            stack.fake.reset()
            e6, info = resumed(stack, sid, "--resume-session-at", a1, "--fork-session", *extra)
            q5 = {"start": info}
            if e6.alive():
                q5["turn"] = turn(e6, "forked question [[say: forked]]")
                q5["model_saw"] = seen(stack)
            q5["stderr"] = e6.stderr[-6:]
            e6.close()
            fork_id = (q5.get("turn") or {}).get("session_id")
            q5["new_session_id"] = bool(fork_id) and fork_id != sid
            q5["asked_for_id"] = extra[1] if extra else None
            q5["got_the_asked_id"] = bool(extra) and fork_id == extra[1]
            q5["original_unchanged"] = os.path.getsize(p) == before_fork["size"] and digest(p) == before_fork["sha"]
            q5["new_files"] = sorted({os.path.basename(a) for a, _ in stack.transcripts()} - names_before)
            if q5["new_session_id"]:
                fl = lines(stack, fork_id)
                known = {b["uuid"] for b in lines(stack, sid)}
                q5["fork_transcript"] = show(fl)
                q5["fork_reuses_uuids"] = sum(1 for x in fl if x["uuid"] in known)
                q5["fork_new_uuids"] = sum(1 for x in fl if x["uuid"] and x["uuid"] not in known)
                q5["fork_last_prompts"] = last_prompt_lines(stack, fork_id)
            res[key] = q5

        # Q7b - idle --rewind-files
        write(target, FIXED)
        q7["idle"] = {"cli": run_cli(stack, ["--resume", sid, "--rewind-files", P2["uuid"]])}
        q7["idle"]["restored"] = read(target) == ORIG
        res["Q7_rewind"] = q7

        # Q9 - an unknown uuid
        res["Q9_unknown_point"] = refused(stack, sid, "--resume-session-at", str(uuid.uuid4()))

        # Q12 - an explicit checkpoint on an inner entry
        append_checkpoint(p, sid, a1, "first question")
        stack.fake.reset()
        e12, info = resumed(stack, sid)
        q12 = {"start": info, "turn": turn(e12, "after an inner checkpoint [[say: inner]]"), "model_saw": seen(stack)}
        e12.close()
        PI = prompt_entry(lines(stack, sid), "after an inner checkpoint")
        par = PI and PI["parent"]
        a1_parent = next(x["parent"] for x in base if x["uuid"] == a1)
        q12["prompt_parent"] = "T1's end (the checkpoint entry)" if par == a1 else (
            "T1's answer (the nearest assistant)" if par == a1_parent else short(par))
        res["Q12_inner_checkpoint"] = q12

        final = lines(stack, sid)
        res["final_transcript"] = show(final)
        res["branch_points"] = branch_points(final)
        res["last_prompt_lines"] = last_prompt_lines(stack, sid)
        res["files"] = [(os.path.basename(a), b) for a, b in stack.transcripts()]
    except Exception:
        res["crash"] = traceback.format_exc()
    finally:
        stack.stop()
        res["seconds"] = round(time.time() - t_start, 1)
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
    print("written", OUT, "crash" if "crash" in res else "ok", res["seconds"], "s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
