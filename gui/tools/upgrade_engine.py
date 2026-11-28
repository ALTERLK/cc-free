"""upgrade-engine.bat: the engine upgrade from a terminal; the same steps as 设置 → 引擎 in the window (DESIGN 9p).

    upgrade-engine.bat                 which version is in use, which are installed, what npm has
    upgrade-engine.bat --to latest     install the newest version next to the one in use, check it (free, offline,
                                       15-40 minutes), then ask whether to switch
    upgrade-engine.bat --to 2.1.332    the same for one exact version
    upgrade-engine.bat --check 2.1.332 only the check of an installed version
    upgrade-engine.bat --switch 2.1.332 switch without a new check (only to a version whose check did not fail)
    upgrade-engine.bat --rollback      back to the previous version
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "gui", "backend"))
from ccgui.engines import EngineError, Engines, Job, valid  # noqa: E402

STEP = {"start": "准备", "install": "下载安装", "baseline": "检查现在的版本（作为对比基准）", "check": "兼容检查"}


def show(e):
    v = e.view()
    print("现在用的引擎：%s%s" % (v["active"] or "（没有）", "（在 app\\ 里，cc-free 下次启动时会搬到 engines\\）" if v["legacy"] and v["active"] else ""))
    for i in v["installed"]:
        c = i["check"]
        tag = "当前" if i["active"] else ("上一个" if i["previous"] else "")
        print("  %-10s %-6s %s" % (i["version"], tag, ("检查：%s · %s" % (c["verdict"], c["summary"])) if c else "还没检查过"))


def wait(job):
    last = None
    while True:
        s = job.view()
        p = s.get("progress") or {}
        cur = p.get("current")
        steps = p.get("steps") or []
        line = STEP.get(s.get("step"), s.get("step"))
        if cur is not None and cur < len(steps):
            line += "：%d/%d %s" % (cur + 1, len(steps), steps[cur]["label"])
        if line != last:
            print("  " + line, flush=True)
            last = line
        if s.get("finished"):
            return s
        time.sleep(2)


def ask(q):
    try:
        return input(q + " [y/N] ").strip().lower() in ("y", "yes", "是")
    except EOFError:
        return False


def main():
    ap = argparse.ArgumentParser(description="cc-free: upgrade the Claude Code engine (free, offline check first)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--to")
    g.add_argument("--check")
    g.add_argument("--switch")
    g.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    e = Engines(ROOT)
    try:
        if a.rollback:
            st = e.rollback()
            print("已回到 %s。新开的对话用它；开着的对话下次重启引擎时换过去。" % st["active"])
            return 0
        if a.switch:
            r = e.report(a.switch) if valid(a.switch) else None
            if r and r.get("verdict") == "fail" and not ask("%s 的检查没通过（%s）。仍然切换？" % (a.switch, r.get("summary"))):
                return 1
            st = e.activate(a.switch)
            print("已切换到 %s（上一个：%s）。" % (st["active"], st["previous"] or "无"))
            return 0
        if a.to or a.check:
            v = a.to or a.check
            if a.to == "latest":
                info = e.latest()
                v = info["latest"]
                if not v or v == e.active():
                    print("已经是最新版本 %s。" % e.active())
                    return 0
                print("npm 上最新的是 %s（比现在的新 %d 个版本），更新日志：%s" % (v, len(info["newer"]), info["changelog"]))
            job = Job(e)
            job.start("upgrade" if a.to else "check", v)
            print("开始（兼容检查免费、离线，大约 15–40 分钟；Ctrl+C 停止）：")
            try:
                s = wait(job)
            except KeyboardInterrupt:
                job.stop()
                print("已停止。")
                return 1
            if s.get("error"):
                print("没有完成：" + s["error"])
                return 1
            print("检查结果：%s · %s" % (s.get("verdict"), s.get("summary")))
            print("详细报告：" + os.path.join(e.checks, v, "report.json"))
            if a.to and s.get("verdict") in ("pass", "diffs"):
                if ask("切换到 %s？（随时可以用 --rollback 回到 %s）" % (v, e.active())):
                    st = e.activate(v)
                    print("已切换到 %s。新开的对话用它；开着的对话下次重启引擎时换过去。" % st["active"])
            return 0 if s.get("verdict") in ("pass", "diffs") else 1
        show(e)
        try:
            info = e.latest()
            print("npm 上最新：%s%s" % (info["latest"], ("（比现在的新 %d 个版本）" % len(info["newer"])) if info["newer"] else "（就是现在的版本）"))
        except EngineError as x:
            print("查不了 npm：" + x.message)
        return 0
    except EngineError as x:
        print("cc-free: " + x.message)
        return 1


if __name__ == "__main__":
    sys.exit(main())
