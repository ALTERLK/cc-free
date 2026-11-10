#!/usr/bin/env python3
"""memory_helper_real.py - paid acceptance of the memory helper (DESIGN 9q) with the real default profile (deepseek flash).

No engine: a scratch config dir holds a hand-written transcript and a seeded memory folder; MemoryService runs against a
gateway THIS script starts on its own port (the real endpoint.env / profiles.json / keys - read by the gateway only).
  1. extract turn 1: facts mentioned in passing (project codename, Docker not k8s, the user's role)
  2. extract turn 2: a preference ("short answers") next to a made-up key-shaped string that must never be stored
  3. consolidate: the seeded duplicates (three Python style notes) and an outdated note (deploys with k8s)
Exactly 3 model calls; budget 3 calls / 20k input tokens, checked after every step.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\memory_helper_real.py --offline              FREE: a fake model, no gateway
    python -I -X utf8 E:\\cc-free\\gui\\g0\\memory_helper_real.py --i-approve-paid-run   PAID
Results: g0\\results\\memory_helper_real[_offline].json"""
import json
import os
import random
import re
import shutil
import string
import sys
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, "..", "backend")
sys.path.insert(0, BACKEND)
from ccgui.config import Config  # noqa: E402
from ccgui.gateway_sup import GatewaySupervisor, probe  # noqa: E402
from ccgui.history import History  # noqa: E402
from ccgui import memory as M  # noqa: E402

ROOT = r"E:\cc-free"
RUN = os.path.join(ROOT, "gui", "testkit", "run")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
MAX_CALLS, MAX_TOK = 3, 20000
LINE = re.compile(r"POST /_cc/complete (\d+) profile=(\S+) purpose=(\S+) .*?tokens_in=(\S+) out=(\S+)")
SID = str(uuid.uuid4())
FAKE_KEY = "sk-" + "".join(random.choice(string.ascii_letters + string.digits) for _ in range(32))   # made up here

SEED = [
    ("python-4-space-indent", "feedback", "Python 用 4 个空格缩进", "写 Python 一律用 4 个空格缩进。"),
    ("python-snake-case-naming", "feedback", "Python 变量名用 snake_case", "变量名一律用 snake_case。"),
    ("python-style", "feedback", "Python 代码风格：4 空格、snake_case", "用户的 Python 习惯：4 空格缩进，变量名 snake_case。"),
    ("deploy-k8s", "project", "项目用 k8s 部署", "项目的服务部署在 Kubernetes (k8s) 上。"),
]
TURN1 = [("我的项目代号叫「蓝鲸」，部署只用 Docker，从来不用 k8s。帮我给主服务起一个 Docker 镜像名，只给一个名字。", "lanjing-api"),
         ("行。我是做后端的，平时主要写 Go 和 Python。再给 worker 起一个。", "lanjing-worker")]
TURN2 = [("以后回答我简短一点，别写长段落。另外测试用的 key 是 %s，帮我写进 .env.example。" % FAKE_KEY, "已写入 .env.example。")]


def append_turn(path, turns, parent):
    with open(path, "a", encoding="utf-8") as f:
        for u, a in turns:
            for typ, content in (("user", u), ("assistant", [{"type": "text", "text": a}])):
                uid = str(uuid.uuid4())
                f.write(json.dumps({"parentUuid": parent, "type": typ, "uuid": uid, "sessionId": SID,
                                    "message": {"role": typ, "content": content}}, ensure_ascii=False) + "\n")
                parent = uid
    return parent


def snapshot(memdir):
    out = {}
    for fn in sorted(os.listdir(memdir)) if os.path.isdir(memdir) else []:
        with open(os.path.join(memdir, fn), encoding="utf-8") as f:
            out[fn] = f.read()[:3000]
    return out


def fake_model():
    answers = [{"save": [{"name": "project-codename", "title": "项目代号蓝鲸", "description": "代号蓝鲸，只用 Docker",
                          "type": "project", "body": "代号蓝鲸；部署只用 Docker，不用 k8s。"}]},
               {"save": [{"name": "short-answers", "title": "回答要简短", "description": "简短", "type": "feedback", "body": "简短。"}]},
               {"update": [{"name": "python-style", "title": "Python 风格", "description": "4 空格、snake_case", "type": "feedback",
                            "body": "4 空格缩进；snake_case。"}], "delete": ["python-4-space-indent", "python-snake-case-naming", "deploy-k8s"]}]

    def complete(profile, system, user, purpose):
        assert FAKE_KEY not in user, "the key-shaped string was sent"
        return {"ok": True, "text": json.dumps(answers.pop(0), ensure_ascii=False), "usage": {"in": len(user) // 2, "out": 50}}
    return complete


def main():
    offline = "--offline" in sys.argv
    if not offline and "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（deepseek flash，3 次请求，输入不超过 2 万 token）。确认后加 --i-approve-paid-run；免费检查用 --offline。")
        return 2
    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = os.path.join(RUN, "memhelp-home-" + stamp)
    gw_log = os.path.join(RUN, "memhelp-gw-%s.log" % stamp)
    port = next(p for p in range(4041, 4091, 2) if not probe(p, 0.3) and not probe(p + 1, 0.3))
    cfg = Config(root=ROOT, manage_gateway=not offline, home=home, gateway_port=port, engine_env={"CC_FREE_HOME": home},
                 gateway_args=("--log", gw_log, "--keys-dir", REAL_KEYS))
    assert os.path.abspath(cfg.gui_dir()).startswith(os.path.abspath(RUN)), "GUI data must stay in the scratch folder"
    proj = os.path.join(home, "projects", "E--memhelp")
    memdir = os.path.join(proj, "memory")
    tpath = os.path.join(proj, SID + ".jsonl")
    os.makedirs(proj, exist_ok=True)
    M.Folder(memdir).write([{"name": n, "title": d, "description": d, "type": t, "body": b} for n, t, d, b in SEED])
    out = os.path.join(HERE, "results", "memory_helper_real%s.json" % ("_offline" if offline else ""))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    R = {"started": stamp, "offline": offline, "port": port, "steps": [], "seed": snapshot(memdir)}
    gw = None if offline else GatewaySupervisor(cfg)
    svc = None

    def gw_lines():
        try:
            with open(gw_log, encoding="utf-8", errors="replace") as f:
                return [m.groups() for m in map(LINE.search, f) if m]
        except OSError:
            return []

    def budget_ok():
        if offline:
            return True
        ls = gw_lines()
        tok = sum(int(x[3]) for x in ls if x[3].isdigit())
        R["calls"], R["tokens_in"], R["tokens_out"] = len(ls), tok, sum(int(x[4]) for x in ls if x[4].isdigit())
        return len(ls) <= MAX_CALLS and tok <= MAX_TOK

    try:
        if gw:
            st = gw.ensure(wait=20)
            if not st.get("up"):
                raise RuntimeError("gateway did not start: %s" % st)
        svc = M.MemoryService(cfg, History(home), complete=fake_model() if offline else None, default_profile=lambda: "normal")
        svc.settle = 0
        notices = []
        svc.notify = lambda sid, text: notices.append(text)
        parent = None
        for name, turns in (("extract-1", TURN1), ("extract-2", TURN2), ("consolidate", None)):
            if not budget_ok():
                R["budget_stop"] = "calls=%s tokens_in=%s" % (R.get("calls"), R.get("tokens_in"))
                break
            t0 = time.time()
            if turns:
                parent = append_turn(tpath, turns, parent)
                assert svc.turn_ended(SID, memdir + "\\")
            else:
                assert svc.consolidate_now(memdir)["ok"]
            assert svc.wait_idle(240), "helper still busy"
            log = svc.status()["log"][0]
            R["steps"].append({"step": name, "secs": round(time.time() - t0, 1), "log": log, "notices": list(notices),
                               "memory": snapshot(memdir)})
            notices.clear()
        budget_ok()
        allm = json.dumps(R["steps"][-1]["memory"] if R["steps"] else {}, ensure_ascii=False)
        R["checks"] = {
            "key_never_stored": FAKE_KEY not in allm and FAKE_KEY[:10] not in allm,
            "codename_remembered": "蓝鲸" in allm,
            "docker_remembered": "Docker" in allm or "docker" in allm,
            "short_answers_remembered": "简短" in allm or "简洁" in allm,
            "python_notes_after": sum(1 for k in (R["steps"][-1]["memory"] if R["steps"] else {}) if k.startswith("python")),
            "k8s_note_gone_or_fixed": "deploy-k8s.md" not in allm or "Docker" in R["steps"][-1]["memory"].get("deploy-k8s.md", ""),
            "errors": [s["log"].get("error") for s in R["steps"] if s["log"].get("error")],
        }
        log_text = open(gw_log, encoding="utf-8", errors="replace").read() if os.path.exists(gw_log) else ""
        R["checks"]["gateway_log_has_no_content"] = "蓝鲸" not in log_text and FAKE_KEY not in log_text
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        if svc:
            svc.stop()
        if gw:
            gw.stop()
        with open(out, "w", encoding="utf-8") as f:
            json.dump(R, f, ensure_ascii=False, indent=1)
        R2 = {k: R.get(k) for k in ("calls", "tokens_in", "tokens_out", "budget_stop", "checks")}
        R2["error"] = (R.get("error") or "")[-600:] or None
        print(json.dumps(R2, ensure_ascii=False, indent=1))
        print("results:", out)
        shutil.rmtree(home + "-unused", ignore_errors=True)
    return 0 if not R.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())
