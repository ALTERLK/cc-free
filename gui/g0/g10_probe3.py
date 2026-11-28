#!/usr/bin/env python3
"""g10_probe3.py - G10 probe 3 (offline, zero cost): how local slash commands and /compact are written to the
transcript, and how their stream events look (isReplay? isMeta? isCompactSummary?), for history.py and translate.py.
Results: g0\\results\\g10_probe3.json"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe3.json")
R = {}


def cut(o, n=400):
    s = json.dumps(o, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def main():
    stack = Stack("g10c", profiles=None)
    try:
        eng = stack.engine()
        eng.init()
        R["stream"] = {}
        for text in ("[[say: hello there]] hi", "/context", "/rename 新名字", "/compact", "[[say: after]] next", "/compact 只保留要点"):
            evs, res = eng.run_turn(text, timeout=120)
            R["stream"][text] = [{"type": e.get("type"), "subtype": e.get("subtype"),
                                  "flags": {k: e.get(k) for k in ("isReplay", "isMeta", "isCompactSummary", "isSynthetic", "parent_tool_use_id") if k in e},
                                  "head": cut(e, 350)} for e in evs if e.get("type") in ("user", "system", "result")]
        eng.close()
        rows = []
        for p, _ in stack.transcripts():
            if "agent-" in os.path.basename(p):
                continue
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("type") in ("user", "system", "custom-title", "summary", "ai-title"):
                        rows.append({"type": d.get("type"), "subtype": d.get("subtype"),
                                     "flags": {k: d.get(k) for k in ("isMeta", "isCompactSummary", "isVisibleInTranscriptOnly", "logicalParentUuid", "compactMetadata") if k in d},
                                     "content": cut((d.get("message") or {}).get("content") if d.get("message") else d.get("content"), 300)})
        R["transcript"] = rows
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print("error" in R and R["error"] or "ok")


if __name__ == "__main__":
    main()
