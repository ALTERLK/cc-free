"""Save `claude --help` of the pinned engine (through the real launcher, mock config, offline) to results\\help.txt.
Used to answer "which flags exist" and as a regression check when Claude Code is upgraded."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import BAT, CREATE_NO_WINDOW, ROOT, Stack  # noqa: E402

with Stack("help") as st:
    env = dict(os.environ)
    env.update(CC_FREE_ENV=st.env_file, CC_FREE_HOME=st.home, CC_FREE_CWD=st.work)
    p = subprocess.run(["cmd.exe", "/c", BAT, "--help"], env=env, cwd=ROOT, capture_output=True, timeout=60,
                       creationflags=CREATE_NO_WINDOW)
    text = p.stdout.decode("utf-8", "replace")
    out = os.path.join(RESULTS_DIR, "help.txt")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("exit", p.returncode, "bytes", len(text), "->", out)
