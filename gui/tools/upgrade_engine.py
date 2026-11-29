"""upgrade-engine.bat: the engine upgrade from a terminal; the same steps and rules as 设置 → 引擎 in the window
(DESIGN 9p, 9r).

    upgrade-engine.bat                   which version is in use, which are installed, what npm has
    upgrade-engine.bat --to latest       install the newest version next to the one in use and check it (free, offline,
                                         15-40 minutes); a clean check ("通过") switches by itself, anything else asks
    upgrade-engine.bat --to 2.1.332      the same for one exact version
    upgrade-engine.bat --check 2.1.332   only the check of an installed version
    upgrade-engine.bat --recheck 2.1.332 run again only the steps that failed last time
    upgrade-engine.bat --switch 2.1.332  switch by the same rules as the window (a "局部没通过" version asks first)
    upgrade-engine.bat --skip 2.1.332    do not offer this version again (a later one is offered)
    upgrade-engine.bat --rollback        back to the previous version
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "gui", "backend"))
from ccgui.capabilities import FEATURES  # noqa: E402
from ccgui.engines import EngineError, Engines, Job, valid  # noqa: E402

STEP = {"start": "准备", "install": "下载安装", "baseline": "检查现在的版本（作为对比基准）", "check": "兼容检查",
        "switch": "切换"}
WORD = {"pass": "通过", "diffs": "需要看", "partial": "局部没通过", "fail": "没通过"}


def show(e):
    v = e.view()
    print("现在用的引擎：%s%s" % (v["active"] or "（没有）", "（在 app\\ 里，cc-free 下次启动时会搬到 engines\\）" if v["legacy"] and v["active"] else ""))
    if v.get("trial"):
        print("  试用中：已正常启动 %d 次（满 %d 次结束试用）" % (v["trial"].get("starts") or 0, 3))
    if v.get("paused"):
        print("  已暂停的功能：" + "、".join(FEATURES.get(i, i) for i in v["paused"]))
    for i in v["installed"]:
        c = i["check"]
        tag = "当前" if i["active"] else ("上一个" if i["previous"] else "")
        extra = ("（不建议：%s）" % i["bad"]) if i.get("bad") else ("（已跳过）" if i.get("skipped") else "")
        print("  %-10s %-6s %s%s" % (i["version"], tag, ("检查：%s · %s" % (WORD.get(c["verdict"], c["verdict"]), c["summary"]))
                                     if c else "还没检查过", extra))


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


def offer_switch(e, v, verdict, summary):
    """After a check that did not switch by itself: what can be done now."""
    if verdict == "diffs" and ask("有需要看的不同（详见报告）。仍然切换到 %s？（随时可以 --rollback）" % v):
        e.switch(v)
        print("已切换到 %s（试用中：连续 2 次启动失败会自动退回）。" % v)
    elif verdict == "partial":
        r = e.report(v) or {}
        names = "、".join(FEATURES.get(i, i) for i in r.get("pauses") or []) or "（没有可暂停的，相关功能可能出问题）"
        if ask("局部没通过。切换到 %s 并暂停这些功能：%s？" % (v, names)):
            e.switch(v, degrade=True)
            print("已切换，暂停了：%s。修好后重新检查通过即可恢复。" % names)
    elif verdict == "fail":
        print("核心检查没通过，不能切换。可以：等下一个版本（--skip %s），或把修复说明交给 Claude 适配：%s"
              % (v, os.path.join(e.checks, v, "fix-brief.md")))


def main():
    ap = argparse.ArgumentParser(description="cc-free: upgrade the Claude Code engine (free, offline check first)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--to")
    g.add_argument("--check")
    g.add_argument("--recheck")
    g.add_argument("--switch")
    g.add_argument("--skip")
    g.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    e = Engines(ROOT)
    try:
        if a.rollback:
            st = e.rollback()
            print("已回到 %s。新开的对话用它；开着的对话下次重启引擎时换过去。" % st["active"])
            return 0
        if a.skip:
            e.skip(a.skip)
            print("以后不再提示 %s，有更新的版本时再提示。" % a.skip)
            return 0
        if a.switch:
            try:
                e.switch(a.switch)
            except EngineError as x:
                if x.code != "partial":
                    raise
                r = e.report(a.switch) or {}
                if not ask("%s 有局部功能没通过。切换并暂停：%s？" % (a.switch, "、".join(FEATURES.get(i, i) for i in r.get("pauses") or []) or "（无）")):
                    return 1
                e.switch(a.switch, degrade=True)
            st = e.state()
            print("已切换到 %s（上一个：%s）。" % (st["active"], st["previous"] or "无"))
            return 0
        if a.to or a.check or a.recheck:
            v = a.to or a.check or a.recheck
            if a.to == "latest":
                info = e.latest()
                v = info["latest"]
                if not v or v == e.active():
                    print("已经是最新版本 %s。" % e.active())
                    return 0
                print("npm 上最新的是 %s（比现在的新 %d 个版本），更新日志：%s" % (v, len(info["newer"]), info["changelog"]))
            if not valid(v):
                print("版本号的格式不对（应该像 2.1.332）")
                return 1
            job = Job(e)
            kind = "upgrade" if a.to else ("recheck" if a.recheck else "check")
            job.start(kind, v, auto=bool(a.to))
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
            print("检查结果：%s · %s" % (WORD.get(s.get("verdict"), s.get("verdict")), s.get("summary")))
            print("详细报告：" + os.path.join(e.checks, v, "report.json"))
            if s.get("switched"):
                print("检查通过，已切换到 %s（试用中：连续 2 次启动失败会自动退回上一个版本）。" % v)
            elif a.to:
                offer_switch(e, v, s.get("verdict"), s.get("summary"))
            return 0 if s.get("verdict") in ("pass", "diffs", "partial") else 1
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
