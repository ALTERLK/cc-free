#!/usr/bin/env python3
"""g6_probe2.py - G6 probe, part 2 (offline, zero cost): the corners the backend needs before it is written.

Real Claude Code 2.1.328 + real gateway + the offline fake model (testkit\\harness.py); everything under gui\\testkit\\run.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g6_probe2.py

Three turns first (T2 edits a file), then:
Q16 --resume S --resume-session-at <T1's end> --fork-session --session-id N, initialize, NO message: is N's file
    written at start, at close, or not at all? Can N be resumed afterwards, and what does the model see there?
Q17 --resume S --fork-session --session-id N2 (no --resume-session-at) + a message: the whole current chain?
Q19 an explicit checkpoint on T3's parent, a resume that closes without a turn, then a plain resume + a message:
    does the checkpoint survive the empty resume (the "switched a version, then closed the window" case)?
Q13 an explicit checkpoint with leafUuid null (the engine's "cleared to empty") + plain resume + a message (editing
    the FIRST message): does the engine start, what does the model see, where does the new prompt hang? Then a plain
    resume + a message: does it continue the new root?
Q13b the same null checkpoint, an empty resume, then a plain resume + a message: still empty before that message?
Q14 rewind_files (dry run) in a live engine for a prompt that is NOT on the loaded chain, and for one that is;
    then the idle --rewind-files for the off-chain prompt.
Results: g0\\results\\g6_branches2.json"""
import json
import os
import sys
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, HERE)
from g6_probe import (ON, ORIG, Stack, append_checkpoint, chain_leaf, digest, last_events, last_prompt_lines,  # noqa: E402
                      lines, prompt_entry, read, resumed, run_cli, seen, short, show, transcript_path, turn, write)

OUT = os.path.join(RESULTS_DIR, "g6_branches2.json")


def tail_since(stack, sid, n_before):
    return show(lines(stack, sid)[n_before:])


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stack = Stack("g6b2")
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
        a1, a2 = P2["parent"], P3["parent"]
        res["setup"] = {"T1": t1.get("result"), "T2": t2.get("result"), "T3": t3.get("result"),
                        "P1_parent": P1["parent"], "file_after_T2": read(target), "transcript": show(base)}

        # Q16 - fork at T1's end without a message
        new = str(uuid.uuid4())
        sha = digest(p)
        stack.fake.reset()
        ef, info = resumed(stack, sid, "--resume-session-at", a1, "--fork-session", "--session-id", new)
        time.sleep(1.5)
        q16 = {"start": info, "file_while_open": transcript_path(stack, new) is not None}
        q16["init_session_id"] = None
        for ev in ef.events_from(0):
            if ev.get("type") == "control_response":
                resp = (ev.get("response") or {}).get("response") or {}
                if isinstance(resp, dict) and resp.get("session_id"):
                    q16["init_session_id"] = short(resp.get("session_id"))
        ef.close()
        np_ = transcript_path(stack, new)
        q16["file_after_close"] = np_ is not None
        q16["file_after_close_lines"] = show(lines(stack, new)) if np_ else None
        q16["original_untouched"] = digest(p) == sha
        q16["model_requests_during_fork"] = len(stack.fake.main_requests())
        # can the fork be resumed now?
        stack.fake.reset()
        er, info = resumed(stack, new)
        q16["resume_fork"] = {"start": info}
        if er.alive():
            q16["resume_fork"]["turn"] = turn(er, "after an empty fork [[say: fork reply]]", timeout=45)
            q16["resume_fork"]["model_saw"] = seen(stack)
        time.sleep(0.5)
        q16["resume_fork"]["stderr"] = er.stderr[-4:]
        q16["resume_fork"]["last_events"] = last_events(er, 2)
        er.close()
        q16["resume_fork"]["exit_code"] = er.p.returncode
        q16["fork_file_now"] = show(lines(stack, new)) if transcript_path(stack, new) else None
        res["Q16_fork_without_message"] = q16

        # Q17 - fork the whole current chain
        new2 = str(uuid.uuid4())
        stack.fake.reset()
        e17, info = resumed(stack, sid, "--fork-session", "--session-id", new2)
        q17 = {"start": info, "turn": turn(e17, "forked whole [[say: whole fork]]"), "model_saw": seen(stack)}
        e17.close()
        q17["fork_file"] = transcript_path(stack, new2) is not None
        q17["original_untouched"] = digest(p) == sha
        res["Q17_fork_whole"] = q17

        # Q19 - a checkpoint survives an empty resume
        n0 = len(lines(stack, sid))
        append_checkpoint(p, sid, a2, "second question")
        e19, info = resumed(stack, sid)
        e19.close()
        q19 = {"empty_resume": info, "written_by_empty_resume": tail_since(stack, sid, n0 + 1)}
        stack.fake.reset()
        e19b, info = resumed(stack, sid)
        q19["turn"] = turn(e19b, "third question, edited [[say: edited three]]")
        q19["model_saw"] = seen(stack)
        e19b.close()
        PE = prompt_entry(lines(stack, sid), "third question, edited")
        q19["prompt_parent_is_T3_parent"] = bool(PE) and PE["parent"] == a2
        res["Q19_checkpoint_survives_empty_resume"] = q19

        # Q13 - editing the first message: an explicit checkpoint with leafUuid null
        n0 = len(lines(stack, sid))
        append_checkpoint(p, sid, None)
        stack.fake.reset()
        e13, info = resumed(stack, sid)
        q13 = {"start": info}
        if e13.alive():
            q13["turn"] = turn(e13, "root edited [[say: new root]]", timeout=45)
            q13["model_saw"] = seen(stack)
        time.sleep(0.5)
        q13["stderr"] = e13.stderr[-4:]
        q13["last_events"] = last_events(e13, 2)
        e13.close()
        q13["exit_code"] = e13.p.returncode
        q13["written"] = tail_since(stack, sid, n0)
        PR = prompt_entry(lines(stack, sid), "root edited")
        q13["new_prompt_parent"] = (PR or {}).get("parent", "no prompt row")
        stack.fake.reset()
        e13b, info = resumed(stack, sid)
        q13["then_plain_resume"] = {"start": info, "turn": turn(e13b, "after root edit [[say: after root]]"),
                                    "model_saw": seen(stack)}
        e13b.close()
        res["Q13_root_edit"] = q13

        # Q13b - null checkpoint, empty resume, then a message
        n0 = len(lines(stack, sid))
        append_checkpoint(p, sid, None)
        e13c, info = resumed(stack, sid)
        e13c.close()
        q13b = {"empty_resume": info, "written_by_empty_resume": tail_since(stack, sid, n0 + 1)}
        stack.fake.reset()
        e13d, info = resumed(stack, sid)
        q13b["turn"] = turn(e13d, "empty again [[say: empty]]")
        q13b["model_saw"] = seen(stack)

        # Q14 - rewind_files for an off-chain prompt (T2, on the old branch) and an on-chain one, in that live engine
        PEA = prompt_entry(lines(stack, sid), "empty again")
        q14 = {"file_before": read(target)}
        q14["off_chain_dry_run"] = e13d.control("rewind_files", timeout=20, user_message_id=P2["uuid"], dry_run=True)
        q14["on_chain_dry_run"] = e13d.control("rewind_files", timeout=20, user_message_id=(PEA or {}).get("uuid"),
                                               dry_run=True)
        e13d.close()
        q14["idle_cli_off_chain"] = run_cli(stack, ["--resume", sid, "--rewind-files", P2["uuid"]])
        q14["file_after_cli"] = read(target)
        res["Q13b_null_checkpoint_then_empty_resume"] = q13b
        res["Q14_rewind_off_chain"] = q14

        final = lines(stack, sid)
        res["final_transcript"] = show(final)
        res["chain_leaf"] = short(chain_leaf(final))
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
