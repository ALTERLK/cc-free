#!/usr/bin/env python3
"""g10_probe4.py - G10 probe 4 (offline, zero cost): what does --autocompact <n> change in get_context_usage
(maxTokens? autoCompactThreshold?). Results: g0\\results\\g10_probe4.json"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe4.json")


def main():
    R = {}
    stack = Stack("g10d", profiles=None)
    try:
        for arg in (None, "128000", "200000", "auto"):
            eng = stack.engine(*(["--autocompact", arg] if arg else []))
            eng.init()
            eng.run_turn("[[say: hi]] hi", timeout=60)
            body = (eng.control("get_context_usage", timeout=30) or {}).get("response") or {}
            R[str(arg)] = {k: v for k, v in body.items() if not isinstance(v, (list, dict))}
            R[str(arg)]["buffer"] = next((c.get("tokens") for c in body.get("categories") or [] if c.get("id") == "autocompact_buffer"), None)
            eng.close()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
