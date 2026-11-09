#!/usr/bin/env python3
"""g10_probe7.py - G10 probe 7 (offline, zero cost): the engine's own "/autocompact [auto|<tokens>]" command.
Does it change the window of a RUNNING engine (get_context_usage before / after)? What does it print? Does it write a
settings file (which would leak into every other conversation)? Also records the shape of get_context_usage's lists
(categories with isDeferred, memoryFiles, mcpTools, skills...) for the context panel.
Results: g0\\results\\g10_probe7.json"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe7.json")


def usage(eng):
    body = (eng.control("get_context_usage", timeout=30) or {}).get("response") or {}
    return {k: v for k, v in body.items() if not isinstance(v, (list, dict))}, body


def settings_files(home):
    got = {}
    for dp, _, fs in os.walk(home):
        for f in fs:
            if f.endswith(".json") and "settings" in f.lower():
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8", errors="replace") as fh:
                    got[os.path.relpath(p, home)] = fh.read()[:2000]
    return got


def main():
    R = {"steps": []}
    stack = Stack("g10g", profiles=None)
    try:
        eng = stack.engine("--autocompact", "400000")
        eng.init()
        eng.run_turn("[[say: hi]] hi", timeout=60)
        u, body = usage(eng)
        R["before"] = u
        R["shape"] = {k: (type(v).__name__, (v[:3] if isinstance(v, list) else list(v.keys())[:20] if isinstance(v, dict) else None))
                      for k, v in body.items() if isinstance(v, (list, dict))}
        R["categories"] = body.get("categories")
        R["settings_before"] = settings_files(stack.home)
        for cmd in ("/autocompact 200000", "/autocompact", "/autocompact 50000", "/autocompact auto", "/autocompact 300000"):
            evs, res = eng.run_turn(cmd, timeout=60)
            out = [e for e in evs if e.get("type") in ("assistant", "system", "result")]
            R["steps"].append({"cmd": cmd, "events": [{"type": e.get("type"), "subtype": e.get("subtype"),
                                                       "model": (e.get("message") or {}).get("model"),
                                                       "text": json.dumps(e.get("message", {}).get("content") if e.get("type") == "assistant"
                                                                          else e.get("result") if e.get("type") == "result"
                                                                          else {k: v for k, v in e.items() if k not in ("session_id", "uuid")},
                                                                          ensure_ascii=False)[:600]} for e in out],
                               "usage_after": usage(eng)[0], "upstream_requests": len(stack.fake.requests) if hasattr(stack.fake, "requests") else None})
        R["settings_after"] = settings_files(stack.home)
        eng.run_turn("[[say: still here]] next", timeout=60)
        R["after_normal_turn"] = usage(eng)[0]
        eng.close()
        eng2 = stack.engine("--autocompact", "400000")          # a NEW engine: does the change carry over?
        eng2.init()
        eng2.run_turn("[[say: hi]] hi", timeout=60)
        R["new_engine"] = usage(eng2)[0]
        eng2.close()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1)[:9000])


if __name__ == "__main__":
    main()
