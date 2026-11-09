#!/usr/bin/env python3
"""g10_probe8.py - G10 probe 8 (offline, zero cost): changing the auto-compact window WITHOUT writing settings.json.
(probe 7: "/autocompact N" works live but writes modelSettings.<model>.autoCompactWindow into the engine's settings.json,
which every later engine without --autocompact would pick up.)
1. apply_flag_settings {modelSettings: {<model>: {autoCompactWindow: N}}} on a running engine: does the window change, is
   anything written?  2. with a value in settings.json: does a new engine's "--autocompact auto" / "--autocompact N" win?
Results: g0\\results\\g10_probe8.json"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe8.json")
KEYS = ("totalTokens", "maxTokens", "autocompactSource", "autoCompactThreshold", "isAutoCompactEnabled", "model")


def usage(eng):
    body = (eng.control("get_context_usage", timeout=30) or {}).get("response") or {}
    return {k: body.get(k) for k in KEYS}


def settings(home):
    got = {}
    for dp, _, fs in os.walk(home):
        for f in fs:
            if f == "settings.json":
                with open(os.path.join(dp, f), encoding="utf-8") as fh:
                    got[os.path.relpath(os.path.join(dp, f), home)] = fh.read()[:800]
    return got


def main():
    R = {}
    stack = Stack("g10h", profiles=None)
    try:
        eng = stack.engine("--autocompact", "400000")
        eng.init()
        eng.run_turn("[[say: hi]] hi", timeout=60)
        R["a_before"] = usage(eng)
        for n, val in (("a_flag_200k", 200000), ("a_flag_150k", 150000), ("a_flag_null", None), ("a_flag_auto", "auto")):
            resp = eng.control("apply_flag_settings", timeout=20, settings={"modelSettings": {"mock-a": {"autoCompactWindow": val}}})
            R[n] = {"resp": {k: resp.get(k) for k in ("subtype", "error")}, "usage": usage(eng), "settings": settings(stack.home)}
        resp = eng.control("apply_flag_settings", timeout=20, settings={"modelSettings": {"mock-a": {"autoCompactWindow": 250000}}})
        eng.run_turn("[[say: ok]] go on", timeout=60)
        R["a_after_turn_250k"] = usage(eng)
        eng.run_turn("/autocompact 300000", timeout=60)                    # now settings.json holds 300000
        R["a_after_cmd"] = {"usage": usage(eng), "settings": settings(stack.home)}
        eng.close()
        for n, args in (("b_auto", ("--autocompact", "auto")), ("c_none", ()), ("d_400k", ("--autocompact", "400000"))):
            e = stack.engine(*args)
            e.init()
            e.run_turn("[[say: hi]] hi", timeout=60)
            R[n] = usage(e)
            if n == "c_none":
                e.control("apply_flag_settings", timeout=20, settings={"modelSettings": {"mock-a": {"autoCompactWindow": 200000}}})
                R["c_none_flag_200k"] = usage(e)
            e.close()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
