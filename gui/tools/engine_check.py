"""The compatibility check of one installed engine version (DESIGN 9p, 9r). Free and offline: the real engine of that
version + the real gateway (with its egress guard) + the scripted fake model. Started by the GUI (设置 → 引擎) or
upgrade-engine.bat; can be run alone:

    python -I -X utf8 E:\\cc-free\\gui\\tools\\engine_check.py --version 2.1.332 --out E:\\cc-free\\engines\\checks\\2.1.332
                                                              [--baseline 2.1.328] [--rerun-failed]

Steps: the flags cc-free uses are in the binary -> `--help` -> every free probe (gui\\g0) -> e2e_offline.py -> the network
(every connection the engine tried: the egress guard's record + a sampler of the engine processes' connections). Each probe
writes its results into <out>\\results; with --baseline they are compared with that version's results. A step that fails is
run once more (a pass then counts as a fluke); so is a step whose results differ in a way cc-free cares about (a difference
that does not come back was a fluke too). <out>\\report.json is rewritten after every step (the page shows the progress);
<out>\\fix-brief.md is written when the verdict is not "pass". No step may spend money: the list is fixed in
ccgui\\enginecheck.py and has none of the probes that need a key."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.path.dirname(HERE)
ROOT = os.path.dirname(GUI)
sys.path.insert(0, os.path.join(GUI, "backend"))
from ccgui import enginecheck as ec  # noqa: E402
from ccgui.engines import CHANGELOG, Engines, valid  # noqa: E402
from ccgui.netwatch import Watch  # noqa: E402

G0 = os.path.join(GUI, "g0")
TESTS = os.path.join(GUI, "backend", "tests")


def write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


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


def snapshot(folder):
    out = {}
    try:
        for n in os.listdir(folder):
            try:
                out[n] = os.path.getmtime(os.path.join(folder, n))
            except OSError:
                pass
    except OSError:
        pass
    return out


def read_lines(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return rows


class Check:
    def __init__(self, a):
        self.a = a
        self.eng = Engines(ROOT)
        self.out = os.path.abspath(a.out)
        self.res_dir, self.logs = os.path.join(self.out, "results"), os.path.join(self.out, "logs")
        self.record = os.path.join(self.out, "egress.jsonl")
        self.base_dir = os.path.join(self.eng.checks, a.baseline, "results") if a.baseline else None
        self.base_rep = (self.eng.report(a.baseline) if a.baseline else None) or {}
        self.rp = os.path.join(self.out, "report.json")
        self.owner = {}                  # result file -> the step that wrote it
        self.texts = ec.code_texts(ROOT)

    def env(self, results):
        env = dict(os.environ)
        env.update(CC_FREE_ENGINE=self.a.version, CC_FREE_PROBE_RESULTS=results, CC_FREE_ENGINE_CHECK="1",
                   CC_FREE_EGRESS_RECORD=self.record, PYTHONIOENCODING="utf-8",
                   npm_config_update_notifier="false")   # npm run by a probe would ask its registry about npm itself
        return env

    def save(self):
        write(self.rp, self.rep)

    # ---- one step
    def run_script(self, s, results, log_name):
        script = os.path.join(TESTS if s["id"] == ec.E2E[0] else G0, s["id"] + ".py")
        return run_step([sys.executable, "-I", "-X", "utf8", script], os.path.dirname(script), self.env(results),
                        os.path.join(self.logs, log_name), s.get("timeout", 600))

    def flags(self, s):
        t0 = time.time()
        exe = os.path.join(self.eng.path(self.a.version), "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")
        try:
            self.rep["missing_flags"] = ec.scan_flags(exe)
            s["status"] = "fail" if self.rep["missing_flags"] else "ok"
            s["detail"] = ("找不到：" + "、".join(self.rep["missing_flags"])) if self.rep["missing_flags"] else "都在"
        except OSError as e:
            s["status"], s["detail"] = "fail", "读不了引擎：%s" % e
        s["secs"] = round(time.time() - t0, 1)

    def probe(self, s):
        before = snapshot(self.res_dir)
        code, secs = self.run_script(s, self.res_dir, s["id"] + ".log")
        after = snapshot(self.res_dir)
        for n, m in after.items():
            if before.get(n) != m:
                self.owner[n] = s["id"]
        s["secs"] = secs
        if code != 0 and code is not None:               # once more: a fluke passes the second time (a timeout is not retried)
            code2, secs2 = self.run_script(s, self.res_dir, s["id"] + ".again.log")
            s["secs"] = round(secs + secs2, 1)
            if code2 == 0:
                s["flaky"] = True
                code = 0
        if code == 0:
            s["status"] = "ok"
            s.pop("detail", None)
        else:
            s["status"] = "fail"
            log = os.path.join(self.logs, s["id"] + ".log")
            s["detail"] = ("超时（%d 秒）" % s.get("timeout", 600)) if code is None else failures(log)
            try:
                with open(log, encoding="utf-8", errors="replace") as f:
                    s["fault"] = ec.fault_of(f.read())
            except OSError:
                s["fault"] = "adapt"
        if s["id"] == "help_dump" and code == 0 and self.base_dir:
            self.help_detail(s)

    def help_detail(self, s):
        try:
            with open(os.path.join(self.base_dir, "help.txt"), encoding="utf-8", errors="replace") as f:
                old = f.read()
            with open(os.path.join(self.res_dir, "help.txt"), encoding="utf-8", errors="replace") as f:
                new = f.read()
        except OSError:
            return
        d = self.rep["help"] = ec.help_diff(old, new)
        said = [("新增 " + "、".join(d["added"])) if d["added"] else "", ("去掉 " + "、".join(d["removed"])) if d["removed"] else ""]
        s["detail"] = "；".join(x for x in said if x) or "参数列表没变"

    def network(self, s):
        seen = self.watch.stop() if self.watch else {}
        st, detail, facts = ec.network_step(read_lines(self.record), seen)
        s["status"], s["detail"] = st, detail
        self.rep["network"] = facts

    # ---- comparing
    def diffs_of(self, results):
        out = {}
        if not (self.base_dir and os.path.isdir(self.base_dir)):
            return out
        for name in sorted(os.listdir(results)):
            if not name.endswith(".json"):
                continue
            old = read_json(os.path.join(self.base_dir, name))
            new = read_json(os.path.join(results, name))
            if old is None or new is None:
                continue
            d = ec.compare(old, new)
            if d:
                out[name] = d
        return out

    def confirm_diffs(self, diffs):
        """A difference cc-free cares about is checked again: the step that wrote that result runs once more into a
        separate folder, and only the differences that come back count."""
        kinds = ec.classify(diffs, self.texts)
        look = {r["file"] for r in kinds["used"] + kinds["changed"]}
        if not look:
            return diffs, kinds
        again = os.path.join(self.out, "results-again")
        shutil.rmtree(again, ignore_errors=True)
        os.makedirs(again)
        steps = {s["id"]: s for s in self.rep["steps"]}
        for sid in sorted({self.owner.get(f) for f in look if self.owner.get(f) in steps}):
            self.run_script(steps[sid], again, sid + ".confirm.log")
        fluke = []
        for f in look:
            new2 = read_json(os.path.join(again, f))
            old = read_json(os.path.join(self.base_dir, f))
            if new2 is None or old is None:
                continue
            keep = set(ec.compare(old, new2))
            first = diffs.get(f) or []
            stay = [d for d in first if d in keep or not _cared(d, kinds)]
            fluke += [d for d in first if d not in stay]
            if stay:
                diffs[f] = stay
            else:
                diffs.pop(f, None)
        self.rep["fluke_diffs"] = fluke
        return diffs, ec.classify(diffs, self.texts)

    # ---- the whole check
    def run(self):
        a = self.a
        os.makedirs(self.res_dir, exist_ok=True)
        os.makedirs(self.logs, exist_ok=True)
        rerun = a.rerun_failed and read_json(self.rp)
        if rerun:
            self.rep = rerun
            self.owner = self.rep.get("owners") or {}
            todo = [s for s in self.rep["steps"] if s.get("status") == "fail" and s["id"] not in ("flags", ec.NETWORK[0])]
            for s in todo:
                s["status"], s["flaky"] = "pending", False
        else:
            if os.path.exists(self.record):
                os.remove(self.record)
            steps = [{"id": "flags", "label": "cc-free 用到的 %d 个启动参数" % len(ec.USED_FLAGS)},
                     {"id": "help_dump", "label": "--help 和现在的版本对比"}]
            steps += [{"id": n, "label": lab, "timeout": t} for n, lab, t in ec.PROBES]
            steps.append({"id": ec.E2E[0], "label": ec.E2E[1], "timeout": ec.E2E[2]})
            steps.append({"id": ec.NETWORK[0], "label": ec.NETWORK[1]})
            if a.only:
                keep = set(a.only.split(",")) | {ec.NETWORK[0]}
                steps = [s for s in steps if s["id"] in keep]
            for s in steps:
                s["status"] = "pending"
                s["level"], s["covers"] = ec.level(s["id"]), ec.covers(s["id"])
            self.rep = {"version": a.version, "baseline": a.baseline if self.base_dir and os.path.isdir(self.base_dir) else None,
                        "started": time.time(), "finished": None, "total": len(steps), "current": None, "steps": steps,
                        "missing_flags": [], "help": None, "diffs": {}, "verdict": None, "summary": None}
            todo = steps
        self.rep["finished"] = None
        self.save()
        self.watch = None
        if any(s["id"] == ec.NETWORK[0] for s in todo):
            self.watch = Watch(self.eng.path(a.version)).start()
        for s in todo:
            self.rep["current"] = self.rep["steps"].index(s)
            s["status"] = "running"
            self.save()
            if s["id"] == "flags":
                self.flags(s)
            elif s["id"] == ec.NETWORK[0]:
                self.network(s)
            else:
                self.probe(s)
            self.save()
        if self.watch and self.watch.thread and self.watch.thread.is_alive():
            self.watch.stop()
        self.rep["current"] = None
        self.rep["owners"] = self.owner

        diffs, kinds = self.confirm_diffs(self.diffs_of(self.res_dir))
        self.rep["diffs"], self.rep["diff_kinds"] = diffs, kinds
        unknown = read_lines(os.path.join(self.res_dir, "unknown_events.jsonl"))
        self.rep["unknown"] = _uniq(unknown)
        self.rep["brings"] = ec.brings(self.rep.get("help"), kinds, self.rep["unknown"])
        self.rep["deprecated"] = ec.scan_logs(self.logs, ec.DEPRECATED)
        self.rep["pauses"] = sorted({ec.pauses(s["id"]) for s in self.rep["steps"]
                                     if s.get("status") == "fail" and ec.pauses(s["id"])})
        self.rep["verdict"], self.rep["summary"] = ec.verdict(self.rep["steps"], diffs, self.rep["missing_flags"],
                                                              self.base_rep.get("steps"), compared=bool(self.rep["baseline"]),
                                                              kinds=kinds)
        self.rep["finished"] = time.time()
        brief = os.path.join(self.out, "fix-brief.md")
        if self.rep["verdict"] != "pass":
            with open(brief, "w", encoding="utf-8") as f:
                f.write(ec.fix_brief(self.rep, self.logs, CHANGELOG))
            self.rep["fix_brief"] = brief
        elif os.path.exists(brief):
            os.remove(brief)
        self.save()
        print(self.rep["verdict"], self.rep["summary"])
        return 0


def _cared(d, kinds):
    return any(r["diff"] == d for r in (kinds.get("used") or []) + (kinds.get("changed") or []))


def _uniq(rows):
    seen, out = set(), []
    for r in rows:
        k = (r.get("kind"), r.get("name"))
        if k not in seen:
            seen.add(k)
            out.append({"kind": r.get("kind"), "name": r.get("name")})
    return out[:30]


def main():
    ap = argparse.ArgumentParser(description="cc-free engine compatibility check (free, offline)")
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--only", default=None, help="comma-separated step ids (for trying the check itself)")
    ap.add_argument("--rerun-failed", action="store_true", help="run only the steps that failed last time, keep the rest")
    a = ap.parse_args()
    if not valid(a.version) or (a.baseline and not valid(a.baseline)):
        sys.exit("bad version")
    if not Engines(ROOT).is_installed(a.version):
        sys.exit("version %s is not installed in %s" % (a.version, Engines(ROOT).dir))
    return Check(a).run()


if __name__ == "__main__":
    sys.exit(main())
