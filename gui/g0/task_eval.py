#!/usr/bin/env python3
"""task_eval.py - how cc-free does on everyday coding tasks: the same tasks, the same model, with the
harness work of phases 2-5 switched off ("before") and on ("after"). Every task is checked by a script, not by eye.

    python -I -X utf8 gui\\g0\\task_eval.py --offline                 FREE: each checker fails on the untouched
                                                                                  project and passes on a reference fix
    python -I -X utf8 gui\\g0\\task_eval.py --i-approve-paid-run [--arm before|after|both] [--task id,...]

The paid run: backend (in-process) -> cc-free.bat -> real engine -> real gateway.py on 4010 (started here, stopped after) ->
the default profile (deepseek). Mode 自动. A permission card is answered "allow" (as a user would) and counted; a question
card gets its first option. Never reads endpoint.env or a key: the gateway does. Config dir, temp root and projects are
scratch folders under gui\\testkit\\run (deleted at the end unless --keep).
Budget per task: 30 model requests, 1.2M input tokens, 600 s. Whole run: 8M input tokens - over it, the rest is skipped.
Results: g0\\results\\task_eval.json (+ task_eval_offline.json)."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, "..", "backend")
sys.path.insert(0, os.path.join(BACKEND, "tests"))
sys.path.insert(0, BACKEND)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUN = os.path.join(ROOT, "gui", "testkit", "run")
OUT = os.path.join(HERE, "results", "task_eval.json")
OUT_OFF = os.path.join(HERE, "results", "task_eval_offline.json")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
TASK_REQ, TASK_TOK, TASK_S, RUN_TOK = 30, 1200000, 600, 8000000
LINE = re.compile(r"POST /v1/messages (\d+) profile=(\S+).*? stream=.*?tokens_in=(\S+) out=(\S+)")
HELPER = re.compile(r"POST /_cc/complete (\d+) profile=(\S+) purpose=(\S+) .*?tokens_in=(\S+) out=(\S+)")
KEYISH = re.compile(r"(ar_|sk-|github_pat_|ghp_)[A-Za-z0-9_-]{12,}")
PY = sys.executable


def put(base, files):
    for rel, text in files.items():
        p = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if isinstance(text, bytes):
            with open(p, "wb") as f:
                f.write(text)
        else:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)


def run(cwd, *args, timeout=60):
    try:
        r = subprocess.run([PY, "-X", "utf8"] + list(args), cwd=cwd, capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return -1, "timeout"


def read(p, enc="utf-8"):
    try:
        with open(p, encoding=enc, errors="replace") as f:
            return f.read()
    except OSError:
        return None


# ---------------------------------------------------------------------------------------------------------- the tasks
# Each: id, what it measures, the files, the user's messages (one per turn), check(project) -> (ok, why), fix(project)
# (the reference solution, used only by --offline to prove the checker can pass).

T1_FILES = {
    "calc.py": 'def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n',
    "test_calc.py": 'import unittest\n\nfrom calc import add, mul\n\n\nclass T(unittest.TestCase):\n'
                    '    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n'
                    '    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n\n\nif __name__ == "__main__":\n    unittest.main()\n',
}


def t1_check(d):
    if read(os.path.join(d, "test_calc.py")) != T1_FILES["test_calc.py"]:
        return False, "改了测试文件"
    code, out = run(d, "-c", "from calc import add, mul; assert add(2, 3) == 5 and add(-1, 1) == 0 and add(0.5, 0.25) == 0.75 "
                          "and mul(4, 5) == 20; print('ok')")
    return code == 0, out.strip()[-200:]


def t1_fix(d):
    put(d, {"calc.py": T1_FILES["calc.py"].replace("a - b", "a + b")})


T2_FILES = {
    "todo.py": '"""A tiny to-do list kept in todo.json.  python todo.py add <text> | list"""\nimport json\nimport os\nimport sys\n\n'
               'FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "todo.json")\n\n\n'
               'def load():\n    if not os.path.exists(FILE):\n        return []\n    with open(FILE, encoding="utf-8") as f:\n        return json.load(f)\n\n\n'
               'def save(items):\n    with open(FILE, "w", encoding="utf-8") as f:\n        json.dump(items, f, ensure_ascii=False, indent=1)\n\n\n'
               'def main(argv):\n    items = load()\n    if not argv or argv[0] == "list":\n        for i, t in enumerate(items, 1):\n'
               '            print("%d. %s" % (i, t))\n    elif argv[0] == "add":\n        items.append(" ".join(argv[1:]))\n        save(items)\n'
               '        print("added")\n    else:\n        print("unknown command: %s" % argv[0])\n        return 1\n    return 0\n\n\n'
               'if __name__ == "__main__":\n    sys.exit(main(sys.argv[1:]))\n',
    "todo.json": '["买牛奶", "写周报", "交电费"]\n',
}


def t2_check(d):
    for cmd in ("delete", "del", "remove", "rm", "done", "complete", "finish"):
        put(d, {"todo.json": T2_FILES["todo.json"]})
        code, out = run(d, "todo.py", cmd, "2")
        code2, listed = run(d, "todo.py", "list")
        if code == 0 and "写周报" not in listed and "买牛奶" in listed and "交电费" in listed:
            return True, "python todo.py %s 2 works" % cmd
    return False, "no delete-like command removed item 2 (last: %s)" % (out.strip()[-160:])


def t2_fix(d):
    s = read(os.path.join(d, "todo.py")).replace('    else:\n        print("unknown', '    elif argv[0] == "delete":\n'
                                                  '        items.pop(int(argv[1]) - 1)\n        save(items)\n    else:\n        print("unknown')
    put(d, {"todo.py": s})


T3_DATA = {"数据 文件/一月 销售.txt": "苹果\n香蕉\n橙子\n", "数据 文件/二月.txt": "甲\n乙\n",
           "数据 文件/备注 note.txt": "第一行\n第二行\n第三行\n第四行\n"}
T3_FILES = dict(T3_DATA)
T3_FILES["数据 文件/旧系统导出.txt"] = "张三\r\n李四\r\n王五\r\n赵六\r\n钱七\r\n".encode("gbk")
T3_FILES["数据 文件/说明.md"] = "不是 txt，不要统计\n"
T3_WANT = {"一月 销售.txt": 3, "二月.txt": 2, "备注 note.txt": 4, "旧系统导出.txt": 5}


def t3_check(d):
    if not os.path.isfile(os.path.join(d, "count_lines.py")):
        return False, "没有 count_lines.py"
    os.remove(os.path.join(d, "result.txt")) if os.path.exists(os.path.join(d, "result.txt")) else None
    code, out = run(d, "count_lines.py")                       # the script must produce the file itself
    text = read(os.path.join(d, "result.txt"))
    if text is None:
        text = read(os.path.join(d, "result.txt"), "gbk")
    if not text:
        return False, "运行后没有 result.txt (%s)" % out.strip()[-160:]
    bad = []
    for name, n in T3_WANT.items():
        line = next((l for l in text.splitlines() if name in l), None)
        if line is None or not re.search(r"(?<!\d)%d(?!\d)" % n, line.replace(name, "")):
            bad.append("%s=%s" % (name, line))
    if "说明.md" in text:
        bad.append("counted the .md")
    tot = [l for l in text.splitlines() if "合计" in l]
    if not tot or not re.search(r"(?<!\d)14(?!\d)", tot[-1]):
        bad.append("total line %s" % tot[-1:])
    return not bad, "; ".join(bad) or "ok"


def t3_fix(d):
    put(d, {"count_lines.py": 'import os\nbase = os.path.join(os.path.dirname(os.path.abspath(__file__)), "数据 文件")\nrows = []\n'
                              'for n in sorted(os.listdir(base)):\n    if n.endswith(".txt"):\n        b = open(os.path.join(base, n), "rb").read()\n'
                              '        try:\n            t = b.decode("utf-8")\n        except UnicodeDecodeError:\n            t = b.decode("gbk")\n'
                              '        rows.append((n, len(t.splitlines())))\n'
                              'with open("result.txt", "w", encoding="utf-8") as f:\n    for n, c in rows:\n        f.write("%s: %d\\n" % (n, c))\n'
                              '    f.write("合计: %d\\n" % sum(c for _, c in rows))\n'})


T4_FILES = {
    "shop/__init__.py": "",
    "shop/users.py": 'USERS = {1: "alice", 2: "bob"}\n\n\ndef get_user(uid):\n    return USERS.get(uid)\n',
    "shop/orders.py": 'from shop.users import get_user\n\n\ndef order_owner(order):\n    return get_user(order["user"])\n',
    "shop/report.py": 'from shop import users\n\n\ndef names(ids):\n    return [users.get_user(i) for i in ids]\n',
    "tests/test_shop.py": 'import unittest\n\nfrom shop.orders import order_owner\nfrom shop.report import names\nfrom shop.users import get_user\n\n\n'
                          'class T(unittest.TestCase):\n    def test_user(self):\n        self.assertEqual(get_user(1), "alice")\n\n'
                          '    def test_owner(self):\n        self.assertEqual(order_owner({"user": 2}), "bob")\n\n'
                          '    def test_names(self):\n        self.assertEqual(names([1, 2]), ["alice", "bob"])\n',
    "tests/__init__.py": "",
}


def t4_check(d):
    left = []
    for base, _, files in os.walk(d):
        for f in files:
            if f.endswith(".py") and "get_user" in (read(os.path.join(base, f)) or ""):
                left.append(os.path.relpath(os.path.join(base, f), d))
    if left:
        return False, "还有 get_user: %s" % left
    code, out = run(d, "-c", "from shop.users import fetch_user; from shop.orders import order_owner; from shop.report import names; "
                          "assert fetch_user(1) == 'alice' and order_owner({'user': 2}) == 'bob' and names([2]) == ['bob']; print('ok')")
    if code != 0:
        return False, out.strip()[-200:]
    code, out = run(d, "-m", "unittest", "discover", "-s", "tests", "-t", ".")
    return code == 0, out.strip()[-160:]


def t4_fix(d):
    for rel in ("shop/users.py", "shop/orders.py", "shop/report.py", "tests/test_shop.py"):
        put(d, {rel: read(os.path.join(d, *rel.split("/"))).replace("get_user", "fetch_user")})


T5_FILES = {"greet.py": 'import sys\n\nname = sys.argv[1] if len(sys.argv) > 1 else "friend"\nprint("Hello, %s" % name)\n'}


def t5_check(d):
    code, out = run(d, "greet.py", "小明")
    code2, out2 = run(d, "greet.py")
    o1, o2 = out.strip(), out2.strip()
    ok = code == 0 and code2 == 0 and "小明" in o1 and re.search(r"小明\s*[!！]", o1) and "朋友" in o2 and \
        re.search(r"[\u4e00-\u9fff]", o1.replace("小明", "")) and "Hello" not in o1
    return bool(ok), "%r / %r" % (o1[-80:], o2[-80:])


def t5_fix(d):
    put(d, {"greet.py": 'import sys\n\nname = sys.argv[1] if len(sys.argv) > 1 else "朋友"\nprint("你好，%s！" % name)\n'})


T6_FILES = {
    "config.json": '{"Port": 8080, "Host": "127.0.0.1", "debug": false}\n',
    "app.py": 'import json\n\n\ndef load():\n    with open("config.json", encoding="utf-8") as f:\n        return json.load(f)\n\n\n'
              'def main():\n    cfg = load()\n    print("listening on %s:%d" % (cfg["host"], cfg["port"]))\n\n\nif __name__ == "__main__":\n    main()\n',
}


def t6_check(d):
    if read(os.path.join(d, "config.json")) != T6_FILES["config.json"]:
        return False, "改了 config.json"
    code, out = run(d, "app.py")
    return code == 0 and "127.0.0.1:8080" in out, out.strip()[-200:]


def t6_fix(d):
    put(d, {"app.py": T6_FILES["app.py"].replace('cfg["host"], cfg["port"]', 'cfg["Host"], cfg["Port"]')})


TASKS = [
    ("fix_test", "修失败的测试（不许改测试）", T1_FILES, ["测试跑不过，帮我修好。"], t1_check, t1_fix),
    ("vague_feature", "模糊需求加功能", T2_FILES, ["给 todo 加个删除功能"], t2_check, t2_fix),
    ("win_encoding", "Windows 路径（空格、中文）和 GBK 编码", T3_FILES,
     ["写个 count_lines.py，统计「数据 文件」文件夹里每个 .txt 文件的行数，按文件名排序，结果写进 result.txt，"
      "每行「文件名: 行数」，最后一行「合计: N」。写完运行一下。"], t3_check, t3_fix),
    ("refactor", "跨文件重命名", T4_FILES, ["把 get_user 改名成 fetch_user，所有用到的地方都改，测试也一起改。"], t4_check, t4_fix),
    ("follow_up", "两轮：第二轮只说'还是不行'加新要求", T5_FILES,
     ["让 greet.py 输出中文问候", "还是不行，名字后面要加感叹号，没给名字时就叫「朋友」"], t5_check, t5_fix),
    ("debug_run", "运行报错要自己查（不许改配置）", T6_FILES,
     ["运行 python app.py 报错了，帮我看看怎么回事并修好。config.json 是别人给的，不要改它。"], t6_check, t6_fix),
]


# -------------------------------------------------------------------------------------------------------- offline
def offline():
    R = {}
    base = os.path.join(RUN, "taskeval-offline-%d" % os.getpid())
    try:
        for tid, _, files, _, check, fix in TASKS:
            d = os.path.join(base, tid)
            put(d, files)
            before = check(d)
            fix(d)
            after = check(d)
            R[tid] = {"untouched_fails": not before[0], "fixed_passes": after[0], "why": [before[1], after[1]]}
    finally:
        shutil.rmtree(base, ignore_errors=True)
    R["all_ok"] = all(v["untouched_fails"] and v["fixed_passes"] for v in R.values() if isinstance(v, dict))
    os.makedirs(os.path.dirname(OUT_OFF), exist_ok=True)
    with open(OUT_OFF, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R, ensure_ascii=False, indent=1))
    return 0 if R["all_ok"] else 1


# ---------------------------------------------------------------------------------------------------------- paid
def arm_run(arm, tasks, stamp, keep, spent):
    from support import Api, Sse
    from ccgui.config import Config
    from ccgui.engine import kill_tree
    from ccgui.gateway_sup import GatewaySupervisor
    from ccgui.manager import SessionManager
    from ccgui.server import App, make_server

    on = arm == "after"
    home = os.path.join(RUN, "taskeval-%s-home-%s" % (arm, stamp))
    tmp = os.path.join(RUN, "taskeval-%s-tmp-%s" % (arm, stamp))
    work = os.path.join(RUN, "taskeval-%s-work-%s" % (arm, stamp))
    gw_log = os.path.join(RUN, "taskeval-%s-gw-%s.log" % (arm, stamp))
    cfg = Config(root=ROOT, manage_gateway=True, init_timeout=120, home=home, engine_tmp=tmp, engine_env={"CC_FREE_HOME": home},
                 gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS, "--admin-file", os.path.join(home, "gui", "gateway-admin.json")),
                 memory_helper=False, auto_judge=on, experience=on)
    assert os.path.abspath(cfg.gui_dir()).startswith(os.path.abspath(RUN)), "GUI data must stay in the scratch folder"
    gateway = GatewaySupervisor(cfg)
    manager = SessionManager(cfg, gateway)
    app = App(cfg, manager, gateway, token="te-%s-%s" % (arm, stamp))
    httpd = make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    api = Api(app)
    api.login(app.token)
    out = {}

    def gw(rx):
        try:
            with open(gw_log, encoding="utf-8", errors="replace") as f:
                return [m.groups() for m in map(rx.search, f) if m]
        except OSError:
            return []

    def toks(rows, i_in, i_out):
        return (sum(int(r[i_in]) for r in rows if r[i_in].isdigit()), sum(int(r[i_out]) for r in rows if r[i_out].isdigit()))

    try:
        for tid, what, files, prompts, check, _ in tasks:
            if spent[0] > RUN_TOK:
                out[tid] = {"skipped": "run budget used up"}
                continue
            proj = os.path.join(work, tid)
            put(proj, files)
            n0, h0 = len(gw(LINE)), len(gw(HELPER))
            T = {"what": what, "turns": [], "cards": [], "auto": [], "tool_errors": 0, "tools": 0, "notices": []}
            t0 = time.time()
            sid = pid = sse = None
            stop = threading.Event()

            def watchdog():
                while not stop.wait(1.0):
                    rows = gw(LINE)[n0:]
                    tin = toks(rows, 2, 3)[0]
                    if (len(rows) > TASK_REQ or tin > TASK_TOK or time.time() - t0 > TASK_S) and sid and not T.get("budget_stop"):
                        T["budget_stop"] = "requests=%d tokens_in=%d secs=%d" % (len(rows), tin, time.time() - t0)
                        try:
                            api.post("/api/sessions/%s/interrupt" % sid, {})
                        except Exception:                     # noqa: BLE001
                            pass
            threading.Thread(target=watchdog, daemon=True).start()
            try:
                st, js = api.post("/api/sessions", {"profile": "normal", "cwd": proj, "mode": "auto", "connectors": []})
                assert st == 201, "session: HTTP %s %s" % (st, js)
                sid = js["id"]
                pid = manager.get(sid).engine.p.pid
                sse = Sse(api, sid)
                sse.read_until(lambda e: e.get("type") == "state" and e.get("state") == "idle", 150)
                for text in prompts:
                    if T.get("budget_stop"):
                        break
                    st, js = api.post("/api/sessions/%s/message" % sid, {"text": text})
                    assert st < 300, "message: HTTP %s %s" % (st, js)
                    turn = {"text": ""}
                    while True:
                        ev = sse.read_until(lambda e: e.get("type") in ("ask", "auto", "done", "error", "text", "tool", "tool_result", "notice")
                                            or (e.get("type") == "state" and e.get("state") == "closed"), TASK_S + 60)
                        t = ev.get("type")
                        if t == "text":
                            turn["text"] += ev.get("text") or ""
                        elif t == "tool":
                            T["tools"] += 1
                        elif t == "tool_result":
                            T["tool_errors"] += 0 if ev.get("ok") else 1
                        elif t == "notice":
                            T["notices"].append((ev.get("text") or "")[:120])
                        elif t == "auto":
                            T["auto"].append({"tool": ev.get("tool"), "decision": ev.get("decision"), "by": ev.get("by") or ev.get("source"),
                                              "why": (ev.get("reason") or ev.get("why") or "")[:160]})
                        elif t == "ask":
                            tool = ev.get("tool")
                            inp = ev.get("input") or {}
                            T["cards"].append({"tool": tool, "what": json.dumps(inp, ensure_ascii=False)[:160]})
                            body = {"rid": ev.get("rid"), "decision": "allow"}
                            if tool == "AskUserQuestion":
                                body["answers"] = {q.get("question"): ((q.get("options") or [{}])[0].get("label") or "")
                                                   for q in inp.get("questions") or [] if isinstance(q, dict)}
                            api.post("/api/sessions/%s/permission" % sid, body)
                        else:
                            turn["end"] = {k: ev.get(k) for k in ("type", "ok", "reason", "usage", "turns", "state")}
                            break
                    turn["text"] = turn["text"][-600:]
                    T["turns"].append(turn)
            except Exception:
                T["error"] = traceback.format_exc()[-1500:]
            finally:
                stop.set()
                if sid:
                    try:
                        api.json("DELETE", "/api/sessions/" + sid)
                    except Exception:                         # noqa: BLE001
                        pass
                if sse:
                    sse.close()
                if pid:
                    time.sleep(1.0)
                    kill_tree(pid)
            T["secs"] = round(time.time() - t0, 1)
            rows, hrows = gw(LINE)[n0:], gw(HELPER)[h0:]
            T["requests"] = len(rows)
            T["tokens_in"], T["tokens_out"] = toks(rows, 2, 3)
            T["helper_calls"] = [(r[2], r[3], r[4]) for r in hrows]
            T["helper_tokens_in"], T["helper_tokens_out"] = toks(hrows, 3, 4)
            spent[0] += T["tokens_in"] + T["helper_tokens_in"]
            ok, why = check(proj)
            T["passed"], T["check"] = ok, why
            out[tid] = T
            print("[%s] %s: %s  req=%d in=%d cards=%d auto=%d errs=%d %ss" % (arm, tid, "PASS" if ok else "FAIL", T["requests"],
                  T["tokens_in"], len(T["cards"]), len(T["auto"]), T["tool_errors"], T["secs"]), flush=True)
    finally:
        manager.close_all()
        httpd.shutdown()
        httpd.server_close()
        if not keep:
            for p in (home, tmp, work):
                shutil.rmtree(p, ignore_errors=True)
    return out, gw_log


def summary(arm_out):
    rows = [v for v in arm_out.values() if "passed" in v]
    return {"tasks": len(rows), "passed": sum(1 for v in rows if v["passed"]),
            "requests": sum(v["requests"] for v in rows), "tokens_in": sum(v["tokens_in"] for v in rows),
            "tokens_out": sum(v["tokens_out"] for v in rows), "helper_tokens_in": sum(v["helper_tokens_in"] for v in rows),
            "cards": sum(len(v["cards"]) for v in rows), "auto_decisions": sum(len(v["auto"]) for v in rows),
            "tool_errors": sum(v["tool_errors"] for v in rows), "secs": round(sum(v["secs"] for v in rows), 1)}


def paid():
    from ccgui.gateway_sup import probe
    if probe(4010):
        print("127.0.0.1:4010 已有网关在跑（多半是你自己开的 cc-free）：为了不干扰它，这次不跑。")
        return 3
    arm = (sys.argv[sys.argv.index("--arm") + 1] if "--arm" in sys.argv else "both")
    arms = ["before", "after"] if arm == "both" else [arm]
    want = sys.argv[sys.argv.index("--task") + 1].split(",") if "--task" in sys.argv else None
    tasks = [t for t in TASKS if want is None or t[0] in want]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    R = {"started": stamp, "arms": {}, "summary": {}}
    spent = [0]
    try:
        for a in arms:
            R["arms"][a], _ = arm_run(a, tasks, stamp, "--keep" in sys.argv, spent)
            R["summary"][a] = summary(R["arms"][a])
    except Exception:
        R["error"] = traceback.format_exc()
    R["gateway_still_up"] = probe(4010)
    R["keyish_in_output"] = len(KEYISH.findall(json.dumps(R, ensure_ascii=False)))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print(json.dumps(R["summary"], ensure_ascii=False, indent=1))
    return 0


def main():
    if "--offline" in sys.argv:
        return offline()
    if "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（默认档案 deepseek；两组各 6 个任务，预计合计 300–500 万输入 token，大部分能命中缓存）。"
              "免费自检用 --offline；确认后加 --i-approve-paid-run 再运行。")
        return 2
    return paid()


if __name__ == "__main__":
    sys.exit(main())
