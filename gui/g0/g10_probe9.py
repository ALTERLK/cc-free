#!/usr/bin/env python3
"""g10_probe9.py - G10 probe 9 (offline, zero cost): does a window changed while the engine runs really move the AUTO
compaction? The fake model reports prompt_tokens = len(messages json) / 4, so a ~520 KB message is ~130k tokens: under a
400k window's threshold (367k), over a 150k window's (117k).
  X: --autocompact 400000, big turn, apply_flag_settings window 150000 (in memory), small turn -> compacts?
  Y: same, but "/autocompact 150000" (writes settings.json) -> compacts?  Z: idle third engine, does Y's command move it?
Results: g0\\results\\g10_probe9.json"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe9.json")
KEYS = ("totalTokens", "maxTokens", "autocompactSource", "autoCompactThreshold")
BIG = "[[say: noted]] remember this: " + ("lorem ipsum dolor sit amet " * 19500)


def usage(eng):
    body = (eng.control("get_context_usage", timeout=30) or {}).get("response") or {}
    return {k: body.get(k) for k in KEYS}


def compacts(evs):
    return [{"sub": e.get("subtype"), "status": e.get("status"), "meta": e.get("compact_metadata")} for e in evs
            if e.get("type") == "system" and (e.get("subtype") == "compact_boundary" or e.get("status") == "compacting")]


def main():
    R = {}
    stack = Stack("g10i", profiles=None)
    try:
        z = stack.engine("--autocompact", "400000", name="z")
        z.init()
        z.run_turn("[[say: hi]] hi", timeout=60)
        R["z_start"] = usage(z)
        for name, how in (("x", "flag"), ("y", "command")):
            e = stack.engine("--autocompact", "400000", name=name)
            e.init()
            evs, _ = e.run_turn(BIG, timeout=180)
            R[name + "_big"] = {"usage": usage(e), "compacts": compacts(evs)}
            if how == "flag":
                r = e.control("apply_flag_settings", timeout=20, settings={"modelSettings": {"mock-a": {"autoCompactWindow": 150000}}})
                R[name + "_set"] = r.get("subtype")
            else:
                evs, _ = e.run_turn("/autocompact 150000", timeout=60)
                R[name + "_set"] = [((ev.get("message") or {}).get("content") or [{}])[0].get("text") for ev in evs if ev.get("type") == "assistant"]
                R["z_after_y_command"] = usage(z)
            R[name + "_usage_after_set"] = usage(e)
            evs, _ = e.run_turn("[[say: ok]] small", timeout=240)
            R[name + "_small"] = {"usage": usage(e), "compacts": compacts(evs)}
            e.close()
        z.run_turn("[[say: hi]] again", timeout=60)
        R["z_end"] = usage(z)
        z.close()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
