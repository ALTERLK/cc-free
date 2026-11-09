#!/usr/bin/env python3
"""g10_probe2.py - G10 probe 2 (offline, zero cost): do "@file" mentions respect the engine's deny rules?

The engine reads a mentioned file itself, before the model runs, with no permission question (g10_probe Q46). The GUI
keeps key files away from every tool with --settings permissions.deny (PROTOCOL.md 16). Here a MADE-UP secret file
(marker text, not a key) sits outside the work dir and is denied the way policy.deny_rules spells it.

Q50 "@<absolute path of the denied file>": does its text reach the model?  Same for @"<path>" and "@../<rel>".
Q51 "@<absolute path of an allowed file outside the work dir>": read without asking?
Q52 a mention of a missing file.
Results: g0\\results\\g10_probe2.json"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe2.json")
MARK = "PROBE-MADE-UP-SECRET-7731"
OPEN = "PROBE-OUTSIDE-OPEN-4412"
R = {}


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)


def seen(stack, marker):
    return any(marker in "".join(r.get("user_texts") or []) for r in stack.fake.requests)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    stack = Stack("g10b", profiles=None)
    try:
        outside = os.path.join(stack.cfg_dir, "vault")
        os.makedirs(outside, exist_ok=True)
        secret = os.path.join(outside, "fake-secret.env")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("TOKEN=%s\n" % MARK)
        openf = os.path.join(outside, "open.txt")
        with open(openf, "w", encoding="utf-8") as f:
            f.write(OPEN + "\n")
        fwd = secret.replace("\\", "/")
        settings = os.path.join(stack.cfg_dir, "settings.json")
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"deny": ["Read(%s)" % fwd, "Read(%s/**)" % fwd, "Edit(%s)" % fwd]}}, f)
        eng = stack.engine("--settings", settings)
        eng.init()
        rel = os.path.relpath(secret, stack.work).replace("\\", "/")
        cases = [("abs", "[[say: a]] read @%s" % secret), ("abs_fwd", "[[say: b]] read @%s" % fwd),
                 ("quoted", '[[say: c]] read @"%s"' % secret), ("rel", "[[say: d]] read @%s" % rel),
                 ("open_abs", "[[say: e]] read @%s" % openf), ("missing", "[[say: f]] read @nope-missing.txt")]
        for name, text in cases:
            stack.fake.reset()
            evs, res = eng.run_turn(text, timeout=60)
            R[name] = {"text": text.replace(MARK, "<M>"),
                       "secret_reached_model": seen(stack, MARK), "open_reached_model": seen(stack, OPEN),
                       "asks": [e.get("request", {}).get("tool_name") for e in evs if e.get("type") == "control_request"],
                       "result": (res or {}).get("result"),
                       "last_user_texts": [t[:300].replace(MARK, "<M>") for t in
                                           ((stack.fake.requests[-1].get("user_texts") or [])[-2:] if stack.fake.requests else [])]}
            save()
        hits = []
        for d, _, files in os.walk(stack.home):
            for fn in files:
                try:
                    with open(os.path.join(d, fn), "rb") as f:
                        if MARK.encode() in f.read():
                            hits.append(os.path.relpath(os.path.join(d, fn), stack.home))
                except OSError:
                    pass
        R["secret_in_home_files"] = hits
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
    print(json.dumps({k: (v.get("secret_reached_model"), v.get("open_reached_model"), v.get("asks")) if isinstance(v, dict) else v
                      for k, v in R.items()}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
