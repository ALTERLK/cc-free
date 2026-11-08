#!/usr/bin/env python3
"""seed_history.py - writes a handful of synthetic conversations (in the engine's transcript format) into a SCRATCH engine home so
the history UI (sidebar groups, search, open, export, delete, settings) has something to show. Free and offline.

    python -I -X utf8 E:\\cc-free\\gui\\testkit\\seed_history.py --work <the dev server's "work dir">   [--no-long]

The scratch home is the sibling of the work dir (work-X -> home-X). Refuses to write anywhere outside gui\\testkit\\run, and never
touches the real config dir. Prints the ids it created (and which file times were made old on purpose)."""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(GUI, "backend", "tests"))
from transcripts import Transcript  # noqa: E402

RUN = os.path.join(HERE, "run")
DAY = 86400


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def inside_run(path):
    real, base = os.path.realpath(path), os.path.realpath(RUN)
    return real != base and os.path.commonpath([real, base]) == base


def make(home, cwd, ago_days, ago_extra=3600, **kw):
    """-> a Transcript that started `ago_days` (+ a little) ago."""
    return Transcript(home, cwd=cwd, start=iso(time.time() - ago_days * DAY - ago_extra), model="normal", **kw)


def touch_to_last_line(t, old=False):
    """File time = the time of the last line (what a real file would have); `old` keeps it that way, else it is left as written."""
    last = t.t
    os.utime(t.path, (last, last))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True, help="the dev server's work dir (…\\work-dev-…)")
    ap.add_argument("--no-long", action="store_true", help="skip the 1300-turn conversation (about 1.5 MB)")
    a = ap.parse_args()
    work = os.path.abspath(a.work)
    base = os.path.basename(work)
    if not base.startswith("work-") or not inside_run(work):
        sys.exit("--work must be one of the work-* folders under %s" % RUN)
    home = os.path.join(os.path.dirname(work), "home-" + base[len("work-"):])
    if not inside_run(home):
        sys.exit("refusing to write outside %s" % RUN)
    other = os.path.join(os.path.dirname(work), "work-other")
    made = []

    # 1) today: look at the project (resumable: its folder is the dev server's work dir)
    t = make(home, work, 0, 1800)
    t.bookkeeping().prompt("解释这个项目的结构")
    t.think("先看看目录和 README，再回答。")
    c = t.call("Read", {"file_path": os.path.join(work, "README.md")})
    t.result(c, {"type": "text", "file": {"filePath": os.path.join(work, "README.md"), "content": "# demo\n\nA tiny project for looking at the GUI.\n",
                                           "numLines": 3, "startLine": 1}}, "# demo")
    c = t.call("Bash", {"command": "dir"})
    t.result(c, {"stdout": "README.md\ncalc.py\ntest_calc.py\n", "stderr": "", "interrupted": False}, "README.md")
    t.say("这是一个很小的 Python 项目：\n\n- `calc.py`：加法和乘法两个函数\n- `test_calc.py`：针对它们的单元测试\n- `README.md`：一句话说明\n\n"
          "其中 `add` 现在写成了减法，所以测试会失败。")
    t.prompt("好的，谢谢").say("不客气。")
    t.save()
    touch_to_last_line(t)
    made.append(("today / project structure (resumable)", t.sid))
    t1 = t

    # 2) yesterday: fix the failing test (tool cards, a diff)
    t = make(home, work, 1, 2400)
    t.prompt("运行测试，修复失败的用例")
    c = t.call("Bash", {"command": "python -m unittest"})
    t.result(c, {"stdout": "F.\nFAIL: test_add (test_calc.CalcTests)\nAssertionError: -1 != 5\n\nRan 2 tests in 0.001s\n\nFAILED (failures=1)\n",
                 "stderr": "", "interrupted": False}, "FAILED")
    c = t.call("Edit", {"file_path": os.path.join(work, "calc.py"), "old_string": "return a - b", "new_string": "return a + b"})
    t.result(c, {"filePath": os.path.join(work, "calc.py"), "oldString": "return a - b", "newString": "return a + b",
                 "originalFile": "def add(a, b):\n    return a - b\n", "replaceAll": False,
                 "structuredPatch": [{"oldStart": 1, "oldLines": 2, "newStart": 1, "newLines": 2,
                                      "lines": [" def add(a, b):", "-    return a - b", "+    return a + b"]}]}, "ok")
    c = t.call("Bash", {"command": "python -m unittest"})
    t.result(c, {"stdout": "..\nRan 2 tests in 0.000s\n\nOK\n", "stderr": "", "interrupted": False}, "OK")
    t.say("已修复：`add` 里把 `a - b` 改成了 `a + b`，两个测试现在都通过。")
    t.save()
    touch_to_last_line(t)
    t.sidecars()
    made.append(("yesterday / fix the failing test (+ session-env / file-history)", t.sid))

    # 3) 3 days ago, another folder: a script, an interrupted turn
    t = make(home, other, 3)
    t.prompt("写一个小脚本并运行它")
    c = t.call("Write", {"file_path": os.path.join(other, "hello.py"), "content": "print('你好，世界')\n"})
    t.result(c, {"type": "create", "filePath": os.path.join(other, "hello.py"), "content": "print('你好，世界')\n", "structuredPatch": []}, "created")
    c = t.call("Bash", {"command": "python hello.py"})
    t.result(c, {"stdout": "你好，世界\n", "stderr": "", "interrupted": False}, "你好，世界")
    t.say("写好了 `hello.py` 并运行，输出「你好，世界」。")
    t.prompt("再加一个命令行参数").interrupt()
    t.save()
    touch_to_last_line(t)
    made.append(("3 days ago / other folder, interrupted turn", t.sid))

    # 4) 12 days ago: a long formatted answer (markdown table + code)
    t = make(home, work, 12)
    t.prompt("先给我一个方案，等我确认再动手")
    t.say("## 方案\n\n| 步骤 | 做什么 | 风险 |\n|---|---|---|\n| 1 | 读 `calc.py` | 无 |\n| 2 | 修 `add` | 低 |\n| 3 | 跑测试 | 无 |\n\n"
          "核心改动只有一行：\n\n```python\ndef add(a, b):\n    return a + b\n```\n\n你确认之后我再动手。")
    t.save()
    touch_to_last_line(t)
    made.append(("12 days ago / plan with table + code", t.sid))

    # 5) 40 days ago: past the engine's default retention (30 days) -> the settings dialog warns about it
    t = make(home, other, 40)
    t.title("ai-title", "旧的实验：csv 转 json")
    t.prompt("把 data.csv 转成 json").say("好的，写了一个 30 行的脚本 csv2json.py。")
    t.save()
    touch_to_last_line(t)
    t.sidecars()
    made.append(("40 days ago / expired by the default retention (file time made old on purpose)", t.sid))
    t5 = t

    # 6) a very long one: more than the view's 5000-event cap, so the "earlier part not shown" note appears
    if not a.no_long:
        t = make(home, other, 0, 6 * 3600, step=1)
        t.title("custom-title", "很长的对话（压力测试）")
        for i in range(1300):
            t.prompt("第 %d 个问题：echo %d" % (i + 1, i))
            c = t.call("Bash", {"command": "echo %d" % i})
            t.result(c, {"stdout": "%d\n" % i, "stderr": "", "interrupted": False}, str(i))
            t.say("第 %d 个回答。" % (i + 1))
        t.save()
        touch_to_last_line(t)
        made.append(("today / 1300 turns (view cap)", t.sid))

    # the CLI's up-arrow prompt list: one line per conversation, so deleting one has something to remove
    with open(os.path.join(home, "history.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
        for tr in (t1, t5):
            fh.write(json.dumps({"display": "seeded prompt", "pastedContents": {}, "timestamp": int(time.time() * 1000),
                                 "project": tr.cwd, "sessionId": tr.sid}, ensure_ascii=False) + "\n")

    print("home:", home)
    for label, sid in made:
        print("  %s  %s" % (sid, label))
    print("old on purpose: %s (file time %s)" % (t5.sid, iso(t5.t)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
