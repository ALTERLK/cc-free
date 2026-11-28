#!/usr/bin/env python3
"""g10_probe6.py - G10 probe 6 (offline, zero cost): name-pattern deny rules ("Read(**/endpoint.env)", "Read(**/*.pem)",
"Read(**/.env.*)") against "@file" mentions of key-like files INSIDE the project (e2e 8j found that "@endpoint.env" in a
project was read and sent: the absolute-path rules only cover cc-free's own key files). The files hold made-up marker text.
Results: g0\\results\\g10_probe6.json"""
import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g10_probe6.json")
R = {}
FILES = {"endpoint.env": "M-ENDPOINT", ".env": "M-DOTENV", ".env.local": "M-DOTENVLOCAL", "sub/deep/server.pem": "M-PEM",
         "id_rsa": "M-IDRSA", "notes.txt": "M-NOTES", "sub/app.key": "M-KEY"}
DENY = ["**/endpoint.env", "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/id_rsa"]


def main():
    stack = Stack("g10f", profiles=None)
    try:
        proj = os.path.join(stack.work, "p6")
        for rel, marker in FILES.items():
            p = os.path.join(proj, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(marker + "\n")
        settings = os.path.join(stack.cfg_dir, "settings6.json")
        rules = []
        for d in DENY:
            rules += ["Read(%s)" % d, "Edit(%s)" % d]
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"deny": rules}}, f)
        eng = stack.engine("--settings", settings, cwd=proj)
        eng.init()
        R["cases"] = {}
        for rel, marker in FILES.items():
            for spell in ("@" + rel, "@./" + rel, '@"%s"' % os.path.join(proj, *rel.split("/"))):
                stack.fake.reset()
                eng.run_turn("[[say: ok]] look " + spell, timeout=60)
                sent = any(marker in json.dumps(r, ensure_ascii=False) for r in stack.fake.requests)
                R["cases"][spell] = "SENT" if sent else "blocked"
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        stack.stop()
    print(json.dumps(R, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
