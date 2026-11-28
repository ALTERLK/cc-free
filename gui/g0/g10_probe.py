#!/usr/bin/env python3
"""g10_probe.py - G10 probe (offline, zero cost): slash commands, @ files, context usage, compaction, renaming in the
real Claude Code 2.1.328 engine. Real engine (cc-free.bat) + real gateway + fake upstream (testkit). No key, no network.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g10_probe.py

Q44 the command lists: initialize.commands vs system/init.slash_commands (names, descriptions, argument hints).
Q45 a user message that is a slash command (/context, /cost, /help, /compact, /clear, /rename, /model, /init, /review,
    an unknown one): which events come back, what result text, how many upstream requests, what the transcript gets.
Q46 "@file" / "@dir/" in a user message: does the engine read the file and put it in front of the model?
Q47 get_context_usage: its shape (total / max / percentage / categories), before and after /compact.
Q48 /compact: the compact_boundary event, the summary request sent upstream, what the next turn sends, the transcript.
Q49 /rename <name>: does it write customTitle to the transcript; and a custom-title line appended by a host?
Results: g0\\results\\g10_probe.json"""
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe.json")
R = {}


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)


def short(ev, n=600):
    s = json.dumps(ev, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def summarize(events):
    out = []
    for e in events:
        t = e.get("type")
        if t == "stream_event":
            continue
        key = t + ("/" + e["subtype"] if e.get("subtype") else "")
        out.append({"k": key, "ev": short(e)})
    return out


def run(eng, stack, text, timeout=90):
    stack.fake.reset()
    t0 = time.time()
    evs, res = eng.run_turn(text, timeout=timeout)
    return {"text": text, "secs": round(time.time() - t0, 1),
            "result": {k: (res or {}).get(k) for k in ("subtype", "is_error", "result", "num_turns")} if res else None,
            "events": summarize(evs),
            "upstream": [{"tools": len(r.get("tools") or []), "reply": r.get("reply"), "last_user": r.get("last_user"),
                          "n_user": len(r.get("user_texts") or [])} for r in stack.fake.requests]}


def transcript_lines(stack):
    out = []
    for p, _ in stack.transcripts():
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    out.append({"type": d.get("type"), "subtype": d.get("subtype"),
                                "keys": sorted(d.keys())[:30], "head": short(d, 300)})
        except OSError:
            pass
    return out


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stack = Stack("g10", profiles=None)
    try:
        with open(os.path.join(stack.work, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("PROBE-NOTES-LINE-1\nsecond line\n")
        os.makedirs(os.path.join(stack.work, "sub"), exist_ok=True)
        with open(os.path.join(stack.work, "sub", "a.py"), "w", encoding="utf-8") as f:
            f.write("print('PROBE-A')\n")
        eng = stack.engine()
        init = eng.init()
        cmds = ((init or {}).get("response") or {}).get("commands") or []
        R["q44_initialize_commands"] = cmds
        R["q44_count"] = len(cmds)
        first = run(eng, stack, "[[say: hello]] hi")
        sysinit = [e for e in eng.events if e.get("type") == "system" and e.get("subtype") == "init"]
        R["q44_init_slash_commands"] = sysinit[-1].get("slash_commands") if sysinit else None
        R["q44_init_skills"] = sysinit[-1].get("skills") if sysinit else None
        R["first_turn"] = first
        save()

        # ---- Q47 context usage before -------------------------------------------------------------------------------
        cu = eng.control("get_context_usage", timeout=30)
        body = (cu or {}).get("response") or {}
        R["q47_keys"] = sorted(body.keys())
        R["q47_scalar"] = {k: v for k, v in body.items() if not isinstance(v, (list, dict))}
        R["q47_categories"] = [{k: c.get(k) for k in c if not isinstance(c.get(k), (list, dict))} for c in body.get("categories") or []]
        R["q47_other_shapes"] = {k: (type(v).__name__, short(v, 400)) for k, v in body.items() if isinstance(v, (list, dict)) and k != "categories"}
        save()

        # ---- Q46 @ mentions -------------------------------------------------------------------------------------------
        r = run(eng, stack, "[[say: seen]] look at @notes.txt please")
        texts = [r2.get("user_texts") for r2 in stack.fake.requests if r2.get("tools")]
        R["q46_file"] = r
        R["q46_file_in_upstream"] = any("PROBE-NOTES-LINE-1" in "".join(t or []) for t in texts)
        R["q46_file_upstream_last_user_texts"] = [x[:500] for x in (texts[-1] if texts else [])][-3:]
        r = run(eng, stack, "[[say: seen dir]] what is in @sub/ ?")
        texts = [r2.get("user_texts") for r2 in stack.fake.requests if r2.get("tools")]
        R["q46_dir"] = r
        R["q46_dir_upstream_last_user_texts"] = [x[:500] for x in (texts[-1] if texts else [])][-3:]
        r = run(eng, stack, '[[say: seen quoted]] check @"sub/a.py"')
        texts = [r2.get("user_texts") for r2 in stack.fake.requests if r2.get("tools")]
        R["q46_quoted_in_upstream"] = any("PROBE-A" in "".join(t or []) for t in texts)
        save()

        # ---- Q45 slash commands ----------------------------------------------------------------------------------------
        for c in ("/context", "/cost", "/help", "/model", "/review", "/init", "/nonexistent-cmd", "/rename 我的探针对话"):
            try:
                R.setdefault("q45", {})[c] = run(eng, stack, c, timeout=60)
            except Exception as e:                                                    # noqa: BLE001
                R.setdefault("q45", {})[c] = {"error": str(e)}
            save()
        R["q49_transcript_after_rename"] = [x for x in transcript_lines(stack) if x["type"] not in ("user", "assistant")]
        save()

        # ---- Q48 /compact ------------------------------------------------------------------------------------------------
        r = run(eng, stack, "/compact", timeout=120)
        R["q48_compact"] = r
        R["q48_upstream_detail"] = [{"tools": len(x.get("tools") or []), "system_head": x.get("system_head"),
                                     "user_tail": [t[:400] for t in (x.get("user_texts") or [])[-2:]]} for x in stack.fake.requests]
        cu = eng.control("get_context_usage", timeout=30)
        body = (cu or {}).get("response") or {}
        R["q47_after_compact_scalar"] = {k: v for k, v in body.items() if not isinstance(v, (list, dict))}
        r = run(eng, stack, "[[say: after compact]] go on")
        R["q48_next_turn"] = r
        R["q48_next_turn_user_texts"] = [[t[:300] for t in (x.get("user_texts") or [])] for x in stack.fake.requests if x.get("tools")]
        R["q48_transcript_types"] = [x for x in transcript_lines(stack) if x["type"] not in ("user", "assistant")][-10:]
        save()
        # ---- /clear last (it may start a new session) ------------------------------------------------------------------
        try:
            R["q45_clear"] = run(eng, stack, "/clear", timeout=60)
        except Exception as e:                                                        # noqa: BLE001
            R["q45_clear"] = {"error": str(e)}
        R["q45_clear_sessions"] = [e.get("session_id") for e in eng.events if e.get("type") == "system" and e.get("subtype") == "init"][-3:]
        R["engine_alive"] = eng.alive()
        R["transcript_files"] = [os.path.basename(p) for p, _ in stack.transcripts()]
        eng.close()
        # ---- Q49b a host-written custom title line, read back by --resume --------------------------------------------
        save()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
    print(json.dumps({k: R[k] for k in R if k.startswith(("q46_file_in", "q46_quoted", "q44_count", "error", "engine"))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
