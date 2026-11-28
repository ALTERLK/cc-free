"""The compatibility check of one installed engine version (DESIGN 9p). Free and offline: the real engine of that version
+ the real gateway + the scripted fake model. Started by the GUI (设置 → 引擎) or upgrade-engine.bat; can be run alone:

    python -I -X utf8 E:\\cc-free\\gui\\tools\\engine_check.py --version 2.1.332 --out E:\\cc-free\\engines\\checks\\2.1.332
                                                              [--baseline 2.1.328]

Steps: the flags cc-free uses are in the binary -> `--help` -> every free probe (gui\\g0) -> e2e_offline.py. Each probe
writes its results into <out>\\results; with --baseline they are compared with that version's results
(engines\\checks\\<baseline>\\results). <out>\\report.json is rewritten after every step (the page shows the progress).
No step may spend money: the list is fixed in ccgui\\enginecheck.py and has none of the probes that need a key."""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.path.dirname(HERE)
ROOT = os.path.dirname(GUI)
sys.path.insert(0, os.path.join(GUI, "backend"))
from ccgui import enginecheck as ec  # noqa: E402
from ccgui.engines import Engines, valid  # noqa: E402

G0 = os.path.join(GUI, "g0")
TESTS = os.path.join(GUI, "backend", "tests")


def write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def run_step(cmd, cwd, env, log, timeout):
    """-> (exit code or None on timeout, seconds)"""
    t0 = time.time()
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            code = None
    return code, round(time.time() - t0, 1)


def failures(log):
    """The unittest lines that name what failed, plus the last line that looks like an error."""
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return ""
    bad = [l for l in lines if re.match(r"^(FAIL|ERROR): ", l)]
    if bad:
        return "；".join(sorted(set(bad))[:6])
    errs = [l.strip() for l in lines if re.search(r"(Error|Exception|Traceback|FAILED|AssertionError)", l)]
    return (errs[-1] if errs else (lines[-1].strip() if lines else ""))[:300]


def main():
    ap = argparse.ArgumentParser(description="cc-free engine compatibility check (free, offline)")
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--only", default=None, help="comma-separated step ids (for trying the check itself)")
    a = ap.parse_args()
    if not valid(a.version) or (a.baseline and not valid(a.baseline)):
        sys.exit("bad version")
    eng = Engines(ROOT)
    if not eng.is_installed(a.version):
        sys.exit("version %s is not installed in %s" % (a.version, eng.dir))
    out = os.path.abspath(a.out)
    res_dir, logs = os.path.join(out, "results"), os.path.join(out, "logs")
    os.makedirs(res_dir, exist_ok=True)
    os.makedirs(logs, exist_ok=True)
    base_dir = os.path.join(eng.checks, a.baseline, "results") if a.baseline else None
    base_rep = eng.report(a.baseline) if a.baseline else None

    py = sys.executable
    env = dict(os.environ)
    env.update(CC_FREE_ENGINE=a.version, CC_FREE_PROBE_RESULTS=res_dir, CC_FREE_ENGINE_CHECK="1", PYTHONIOENCODING="utf-8")

    steps = [{"id": "flags", "label": "cc-free 用到的 %d 个启动参数" % len(ec.USED_FLAGS)},
             {"id": "help_dump", "label": "--help 和现在的版本对比"}]
    steps += [{"id": n, "label": lab, "timeout": t} for n, lab, t in ec.PROBES]
    steps.append({"id": ec.E2E[0], "label": ec.E2E[1], "timeout": ec.E2E[2]})
    if a.only:
        keep = set(a.only.split(","))
        steps = [s for s in steps if s["id"] in keep]
    for s in steps:
        s["status"] = "pending"
    rep = {"version": a.version, "baseline": a.baseline if base_dir and os.path.isdir(base_dir) else None,
           "started": time.time(), "finished": None, "total": len(steps), "current": None, "steps": steps,
           "missing_flags": [], "help": None, "diffs": {}, "verdict": None, "summary": None}
    rp = os.path.join(out, "report.json")
    write(rp, rep)

    for i, s in enumerate(steps):
        rep["current"] = i
        s["status"] = "running"
        write(rp, rep)
        t0 = time.time()
        if s["id"] == "flags":
            exe = os.path.join(eng.path(a.version), "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")
            try:
                rep["missing_flags"] = ec.scan_flags(exe)
                s["status"] = "fail" if rep["missing_flags"] else "ok"
                s["detail"] = ("找不到：" + "、".join(rep["missing_flags"])) if rep["missing_flags"] else "都在"
            except OSError as e:
                s["status"], s["detail"] = "fail", "读不了引擎：%s" % e
            s["secs"] = round(time.time() - t0, 1)
            continue
        script = os.path.join(TESTS if s["id"] == ec.E2E[0] else G0, s["id"] + ".py")
        code, secs = run_step([py, "-I", "-X", "utf8", script], os.path.dirname(script), env,
                              os.path.join(logs, s["id"] + ".log"), s.get("timeout", 600))
        s["secs"] = secs
        if code == 0:
            s["status"] = "ok"
        else:
            s["status"] = "fail"
            s["detail"] = ("超时（%d 秒）" % s.get("timeout", 600)) if code is None else failures(os.path.join(logs, s["id"] + ".log"))
        if s["id"] == "help_dump" and code == 0 and base_dir:
            try:
                with open(os.path.join(base_dir, "help.txt"), encoding="utf-8", errors="replace") as f:
                    old = f.read()
                with open(os.path.join(res_dir, "help.txt"), encoding="utf-8", errors="replace") as f:
                    new = f.read()
                rep["help"] = ec.help_diff(old, new)
                d = rep["help"]
                said = [("新增 " + "、".join(d["added"])) if d["added"] else "", ("去掉 " + "、".join(d["removed"])) if d["removed"] else ""]
                s["detail"] = "；".join(x for x in said if x) or "参数列表没变"
            except OSError:
                pass
    rep["current"] = None

    if base_dir and os.path.isdir(base_dir):
        for name in sorted(os.listdir(res_dir)):
            if not name.endswith(".json"):
                continue
            old_p = os.path.join(base_dir, name)
            if not os.path.isfile(old_p):
                continue
            try:
                with open(old_p, encoding="utf-8") as f:
                    old = json.load(f)
                with open(os.path.join(res_dir, name), encoding="utf-8") as f:
                    new = json.load(f)
            except (OSError, ValueError):
                continue
            d = ec.compare(old, new)
            if d:
                rep["diffs"][name] = d
    rep["verdict"], rep["summary"] = ec.verdict(steps, rep["diffs"], rep["missing_flags"],
                                                 (base_rep or {}).get("steps"), compared=bool(rep["baseline"]))
    rep["finished"] = time.time()
    write(rp, rep)
    print(rep["verdict"], rep["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
