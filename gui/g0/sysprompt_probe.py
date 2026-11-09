#!/usr/bin/env python3
"""sysprompt_probe.py - offline, zero cost: what system text does the engine send upstream, with and without
--system-prompt-file? (Why GLM refused in cc-free: PROTOCOL.md 21.)

Real engine + real gateway + the fake upstream. For each case one turn; records every role "system" message of the
main request (the first = the system prompt, the last = the engine's trailing environment / reminder message, Q29),
the tool list and a few marker phrases.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\sysprompt_probe.py [prompt_file]
Results: g0\\results\\sysprompt.json"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402
from fake_upstream import FakeUpstream  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "sysprompt.json")
MARKERS = ["You are Claude Code", "Anthropic", "Refuse requests", "malicious", "authorization context",
           "PROBE-PROMPT-MARKER", "Primary working directory", "<env>", "gitStatus", "Is directory a git repo",
           "Today's date", "skills", "CLAUDE.md", "system-reminder"]


class Capture(FakeUpstream):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.bodies = []

    def plan(self, body):
        self.bodies.append(body)
        return super().plan(body)


def text(c):
    if isinstance(c, str):
        return c
    return "".join(p.get("text", "") for p in c or [] if isinstance(p, dict))


def run(stack, up, label, args, env=None):
    up.bodies.clear()
    eng = stack.engine(*args, extra_env=env)
    eng.init()
    eng.run_turn("[[say: ok]] hi")
    eng.close()
    main = [b for b in up.bodies if b.get("tools")]
    b = main[-1] if main else (up.bodies[-1] if up.bodies else {})
    systems = [text(m.get("content")) for m in b.get("messages") or [] if m.get("role") == "system"]
    allsys = "\n".join(systems)
    return {"case": label, "requests": len(up.bodies), "main_requests": len(main),
            "system_messages": [{"len": len(s), "head": s[:400], "tail": s[-600:]} for s in systems],
            "markers": {k: allsys.count(k) for k in MARKERS},
            "tools": len(b.get("tools") or []),
            "tool_defs_chars": len(json.dumps(b.get("tools") or [])),
            "first_system_full": systems[0] if systems else "",
            "roles": [m.get("role") for m in b.get("messages") or []],
            "user_texts": [text(m.get("content"))[:3000] for m in b.get("messages") or [] if m.get("role") == "user"]}


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    up = Capture(0, name="cap")
    stack = Stack("sysp", upstream=up, profiles=None)
    R = []
    try:
        pf = sys.argv[1] if len(sys.argv) > 1 else None
        if not pf:
            pf = os.path.join(stack.cfg_dir, "probe-prompt.md")
            with open(pf, "w", encoding="utf-8") as f:
                f.write("PROBE-PROMPT-MARKER: you are a test assistant.\n")
        R.append(run(stack, up, "default", ["--system-prompt-snapshot", "off"]))
        R.append(run(stack, up, "system-prompt-file", ["--system-prompt-snapshot", "off", "--system-prompt-file", pf]))
        # the GUI's way for an "uncensored" profile: the gateway rewrites the engine's own prompt (gateway.tidy_system)
        up2 = Capture(0, name="cap2")
        st2 = Stack("sysu", upstream=up2, profiles={"default": "glm", "profiles": {"glm": {
            "name": "GLM-5.3 Flash Uncensored", "upstream": "default", "model": "glm-real", "uncensored": True}}})
        try:
            R.append(run(st2, up2, "uncensored-profile", ["--system-prompt-snapshot", "off"], env={"CC_FREE_PROFILE": "glm"}))
        finally:
            st2.stop()
            up2.stop()
    except Exception:
        R.append({"error": traceback.format_exc()})
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
        up.stop()
    for r in R:
        print(json.dumps({k: v for k, v in r.items() if k not in ("first_system_full", "user_texts")}, ensure_ascii=False, indent=1)[:5000])


if __name__ == "__main__":
    main()
