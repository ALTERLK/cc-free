#!/usr/bin/env python3
"""g10_probe5.py - G10 probe 5 (offline, zero cost): every stream event (assistant included) of a local slash command,
to see how a command's output reaches the GUI. Results: g0\\results\\g10_probe5.json"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe5.json")
R = {}


def cut(o, n=600):
    s = json.dumps(o, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def main():
    stack = Stack("g10e", profiles=None)
    try:
        eng = stack.engine()
        eng.init()
        R["stream"] = {}
        for text in ("[[say: hello there]] hi", "/context", "/rename 新名字", "/cost", "/nosuchcommand"):
            evs, res = eng.run_turn(text, timeout=120)
            R["stream"][text] = [cut(e) for e in evs if e.get("type") not in ("stream_event",) and e.get("subtype") != "init"]
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print("error" in R and R["error"] or "ok")


if __name__ == "__main__":
    main()
