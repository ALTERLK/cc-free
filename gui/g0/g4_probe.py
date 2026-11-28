#!/usr/bin/env python3
"""g4_probe.py - G4 probe: what does the engine's file checkpointing do in headless mode? (offline, zero cost)

Real Claude Code 2.1.328 + real gateway + the offline fake model (testkit\\harness.py). Everything lives under
gui\\testkit\\run\\; the real %USERPROFILE%\\.cc-free is never touched.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g4_probe.py

P1  with CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=true: the fake model edits a file; then the control request
    rewind_files {user_message_id, dry_run} and the real rewind -> is the file back? where are the backups?
P2  an idle session: --resume <id> --rewind-files <uuid> -> restores the file and exits?
Results: g0\\results\\g4_checkpoint.json"""
import json
import os
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import BAT, CREATE_NO_WINDOW, ROOT, Stack  # noqa: E402

# The launcher clears every CLAUDE* variable (isolation), so the GUI asks for checkpoints with its own switch, which
# cc-free.ps1 turns into CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=true after the clean-up.
ON = {"CC_FREE_FILE_CHECKPOINTS": "1"}
ORIG = "def add(a, b):\n    return a - b\n"
OUT = os.path.join(RESULTS_DIR, "g4_checkpoint.json")


def names(path):
    """Entry names directly under path (no contents read)."""
    try:
        return sorted(os.listdir(path))
    except OSError:
        return None


def tree(path):
    out = []
    for dp, _, fs in os.walk(path):
        for f in fs:
            full = os.path.join(dp, f)
            out.append([os.path.relpath(full, path), os.path.getsize(full)])
    return sorted(out)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def user_uuid(events, marker):
    """uuid of the engine's replay echo of OUR user message (the one whose text contains marker)."""
    for ev in events:
        if ev.get("type") != "user":
            continue
        content = (ev.get("message") or {}).get("content")
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in (content or []) if isinstance(b, dict) and b.get("type") == "text")
        if marker in text and ev.get("uuid"):
            return ev["uuid"]
    return None


def transcript_types(stack, sid):
    for dp, _, fs in os.walk(os.path.join(stack.home, "projects")):
        for f in fs:
            if f == sid + ".jsonl":
                kinds = {}
                for line in open(os.path.join(dp, f), encoding="utf-8"):
                    try:
                        t = json.loads(line).get("type")
                    except ValueError:
                        t = "?"
                    kinds[t] = kinds.get(t, 0) + 1
                return kinds
    return None


def edit_turn(eng, target, tag):
    marker = "probe-%s" % tag
    text = "%s [[seq: read:%s ;; edit:%s|a - b|a + b]]" % (marker, target, target)
    events, result = eng.run_turn(text, timeout=120)
    kinds = sorted({"%s/%s" % (e.get("type"), e.get("subtype") or "") for e in events})
    return user_uuid(events, marker), result, kinds


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    real_claude_fh = os.path.join(os.path.expanduser("~"), ".claude", "file-history")
    before_real = names(real_claude_fh)
    stack = Stack("g4cp")
    target = os.path.join(stack.work, "calc.py")
    res = {"engine_env": ON, "work": stack.work, "home": stack.home}
    try:
        # ---- P1: live session -------------------------------------------------------------------------------
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(ORIG)
        sid = str(uuid.uuid4())
        eng = stack.engine("--session-id", sid, extra_env=ON, cwd=stack.work)
        init = eng.init()
        u1, result, kinds = edit_turn(eng, target, "p1")
        p1 = {"session": sid, "init_ok": (init or {}).get("subtype") == "success", "user_uuid": u1,
              "turn_result": (result or {}).get("subtype"), "event_kinds": kinds,
              "file_after_edit": read(target)}
        t0 = time.time()
        p1["dry_run"] = eng.control("rewind_files", user_message_id=u1, dry_run=True)
        p1["file_after_dry_run"] = read(target)
        p1["rewind"] = eng.control("rewind_files", user_message_id=u1)
        p1["rewind_seconds"] = round(time.time() - t0, 2)
        p1["file_after_rewind"] = read(target)
        p1["restored"] = p1["file_after_rewind"] == ORIG
        p1["file_history"] = tree(os.path.join(stack.home, "file-history"))
        eng.close()
        p1["transcript_line_types"] = transcript_types(stack, sid)
        res["P1_live_rewind"] = p1

        # ---- P2: idle session, --rewind-files ----------------------------------------------------------------
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(ORIG)
        sid2 = str(uuid.uuid4())
        eng2 = stack.engine("--session-id", sid2, extra_env=ON, cwd=stack.work)
        eng2.init()
        u2, result2, _ = edit_turn(eng2, target, "p2")
        eng2.close()
        p2 = {"session": sid2, "user_uuid": u2, "turn_result": (result2 or {}).get("subtype"),
              "file_after_edit": read(target)}
        t0 = time.time()
        env = dict(os.environ, CC_FREE_ENV=stack.env_file, CC_FREE_HOME=stack.home, CC_FREE_CWD=stack.work, **ON)
        # a standalone operation: no -p / stream-json flags ("cannot be used with a prompt")
        try:
            cp = subprocess.run(["cmd.exe", "/c", BAT, "--resume", sid2, "--rewind-files", u2], cwd=ROOT, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=90, creationflags=CREATE_NO_WINDOW)
            p2["exit_code"] = cp.returncode
            p2["stdout_tail"] = cp.stdout.decode("utf-8", "replace").splitlines()[-15:]
            p2["stderr_tail"] = cp.stderr.decode("utf-8", "replace").splitlines()[-15:]
        except subprocess.TimeoutExpired:
            p2["exit_code"] = "timeout"
        p2["seconds"] = round(time.time() - t0, 2)
        p2["file_after"] = read(target)
        p2["restored"] = p2["file_after"] == ORIG
        res["P2_offline_rewind_files"] = p2
    finally:
        stack.stop()
        res["real_claude_file_history_unchanged"] = names(real_claude_fh) == before_real
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1)[:6000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
