#!/usr/bin/env python3
"""Build data/replay-data.js for the P0 prototype from REAL recorded Claude Code transcripts.

Read-only on %USERPROFILE%\\.cc-free\\projects (the second Claude Code's own history). Writes only ../data/replay-data.js.
Usage: python -I -X utf8 make_replay.py
The default prefixes are examples. For local recordings, set CC_FREE_REPLAY_T1,
CC_FREE_REPLAY_T2, CC_FREE_REPLAY_T3 and CC_FREE_REPLAY_PERM to the first eight
hexadecimal characters of the corresponding session IDs.
Sessions: t1/t2/t3 = the three comparison tasks; perm = the permission-prompt probe (deny once, allow once).
The 'perm' session adds the branch the viewer did NOT click as a synthetic continuation (marked syn=true).
"""
import difflib
import glob
import json
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECTS = os.path.join(os.path.expanduser("~"), ".cc-free", "projects")
OUT = os.path.join(HERE, "..", "data", "replay-data.js")

SPECS = [
    dict(id="t1", key="00000001", title="解释项目结构", note="录制 · 只读任务"),
    dict(id="t2", key="00000002", title="修复失败的单元测试", note="录制 · 编辑 + 跑测试"),
    dict(id="t3", key="00000003", title="给命令行加 --json 选项", note="录制 · 多文件改动"),
    dict(id="perm", key="00000004", title="权限询问演示", note="录制 + 合成分支", perm=True),
]
PLACEHOLDERS = [
    dict(id="p1", title="示例 · 重构存储层", ago=1),
    dict(id="p2", title="示例 · 写一个备份脚本", ago=3, uncensored=True),
    dict(id="p3", title="示例 · 调研可用的 API 服务商", ago=9),
    dict(id="p4", title="示例 · 整理本周待办", ago=34),
]

SECRET_RES = [re.compile(r"sk-[A-Za-z0-9_-]{16,}"), re.compile(r"Bearer\s+[A-Za-z0-9._-]{12,}"), re.compile(r"AUTH_TOKEN\s*=")]
secret_hits = []
HOME_PATH = re.compile(
    r"(?<![\w:/])([a-z]:[\\/]+Users[\\/]+|/(?:Users|home)/)"
    r"""(?:[^\\/"\r\n<>|:]+(?=[\\/])|[^\\/"'\r\n<>|:]+)""", re.I)
LOCAL_USER = os.path.basename(os.path.expanduser("~"))


def check_secrets(s):
    for r in SECRET_RES:
        if r.search(s):
            secret_hits.append(r.pattern)


def scrub(s):
    if not isinstance(s, str):
        return s
    # Scan first so that redacting a home directory cannot conceal a secret hit.
    check_secrets(s)
    s = HOME_PATH.sub(r"\1user", s)
    if LOCAL_USER and LOCAL_USER != "~":
        s = re.sub(r"(?<!\w)" + re.escape(LOCAL_USER) + r"(?!\w)", "user", s)
    return s[:24000]


def scrub_input(value):
    # Redact text as text. A numeric username must not change JSON numbers or keys.
    if isinstance(value, dict):
        for key in value:
            check_secrets(key)
        return {k: scrub_input(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_input(v) for v in value]
    return scrub(value)


def clean(s):
    return scrub((s or "").replace("\r\n", "\n").replace("\r", "\n"))


def ms(m):
    return datetime.fromisoformat(m["timestamp"].replace("Z", "+00:00")).timestamp() * 1000


def make_hunks(old_text, new_text, ctx=3):
    a, b = old_text.split("\n"), new_text.split("\n")
    hunks, cur = [], None
    for n, line in enumerate(difflib.unified_diff(a, b, n=ctx, lineterm="")):
        if n < 2:  # '---' / '+++' headers
            continue
        if line.startswith("@@"):
            g = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            cur = dict(os=int(g.group(1)), ns=int(g.group(3)), lines=[])
            hunks.append(cur)
        elif cur is not None and line[:1] in (" ", "-", "+"):
            cur["lines"].append([line[0], scrub(line[1:])])
    add = sum(1 for h in hunks for x in h["lines"] if x[0] == "+")
    dele = sum(1 for h in hunks for x in h["lines"] if x[0] == "-")
    return hunks, add, dele


def create_hunks(content):
    lines = clean(content).split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = lines[:400]
    return [dict(os=0, ns=1, lines=[["+", x] for x in lines])], len(lines), 0


def result_event(b, m, at):
    tur = m.get("toolUseResult")
    content = b.get("content")
    text = content if isinstance(content, str) else "".join(x.get("text", "") for x in (content or []) if isinstance(x, dict))
    out = None
    if isinstance(tur, dict):
        if "stdout" in tur:
            out = dict(kind="bash", stdout=clean(tur.get("stdout")), stderr=clean(tur.get("stderr")), interrupted=bool(tur.get("interrupted")))
        elif tur.get("type") == "text" and isinstance(tur.get("file"), dict):
            f = tur["file"]
            out = dict(kind="read", path=scrub(f.get("filePath", "")), content=clean(f.get("content", "")), start=f.get("startLine", 1) or 1, lines=f.get("numLines"))
        elif "oldString" in tur and "newString" in tur and "originalFile" in tur:
            old = (tur["originalFile"] or "").replace("\r\n", "\n")
            o, n_ = tur["oldString"].replace("\r\n", "\n"), tur["newString"].replace("\r\n", "\n")
            new = old.replace(o, n_) if tur.get("replaceAll") else old.replace(o, n_, 1)
            hunks, add, dele = make_hunks(old, new)
            out = dict(kind="edit", path=scrub(tur.get("filePath", "")), hunks=hunks, add=add, dele=dele)
        elif tur.get("type") in ("create", "update") and "filePath" in tur:
            if tur.get("type") == "create" or not tur.get("originalFile"):
                hunks, add, dele = create_hunks(tur.get("content", ""))
            else:
                hunks, add, dele = make_hunks(tur["originalFile"].replace("\r\n", "\n"), (tur.get("content") or "").replace("\r\n", "\n"))
            out = dict(kind="write", path=scrub(tur["filePath"]), create=tur.get("type") == "create", hunks=hunks, add=add, dele=dele)
    if out is None:
        out = dict(kind="text", text=clean(text))
    return dict(k="result", at=at, id=b.get("tool_use_id"), ok=not b.get("is_error"), out=out)


def extract(lines):
    ev, t0 = [], None
    for m in lines:
        if m.get("type") not in ("user", "assistant") or m.get("isSidechain") or m.get("isMeta") or "timestamp" not in m:
            continue
        t = ms(m)
        t0 = t if t0 is None else t0
        at = int(t - t0)
        c = (m.get("message") or {}).get("content")
        if m["type"] == "user":
            if isinstance(c, str):
                c = [dict(type="text", text=c)]
            for b in c or []:
                if b.get("type") == "text" and not b["text"].lstrip().startswith("<"):
                    ev.append(dict(k="user", at=at, text=clean(b["text"])))
                elif b.get("type") == "tool_result":
                    ev.append(result_event(b, m, at))
        else:
            for b in c or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    ev.append(dict(k="text", at=at, text=clean(b["text"])))
                elif b.get("type") == "tool_use":
                    inp = scrub_input(b.get("input", {}))
                    ev.append(dict(k="tool", at=at, id=b["id"], name=b["name"], input=inp))
    starts = {e["id"]: e["at"] for e in ev if e["k"] == "tool"}
    for e in ev:
        if e["k"] == "result" and e["id"] in starts:
            e["dur"] = max(0, e["at"] - starts[e["id"]])
    return ev


def done(ev, a, b):
    seg = [e for e in ev if a <= e["at"] <= b]
    return dict(k="done", at=b, ms=b - a, tools=sum(1 for e in seg if e["k"] == "tool"))


def build_perm(ev):
    ui = [i for i, e in enumerate(ev) if e["k"] == "user"]
    assert len(ui) == 2, "expected two turns in the permission transcript"
    turns = [ev[ui[0]:ui[1]], ev[ui[1]:]]
    out = []
    for n, seg in enumerate(turns):
        u = seg[0]
        tool = next(e for e in seg if e["k"] == "tool")
        res = next(e for e in seg if e["k"] == "result")
        txt = next(e for e in seg if e["k"] == "text")
        end = seg[-1]["at"]
        content = tool["input"].get("content", "")
        syn_ok = dict(k="result", at=res["at"], id=tool["id"], ok=True, syn=True, dur=res.get("dur", 200),
                      out=dict(kind="write", path=tool["input"]["file_path"], create=True, hunks=create_hunks(content)[0], add=len(content.split("\n")), dele=0))
        syn_ok_text = dict(k="text", at=txt["at"], text="ok", syn=True)
        name = os.path.basename(tool["input"]["file_path"])
        deny_text = "The Write call was denied, so `%s` was not created. Let me know if you'd like me to try again or take a different approach." % name
        denied = lambda src: dict(k="result", at=src["at"], id=tool["id"], ok=False, denied=True, dur=src.get("dur", 200),
                                  out=dict(kind="text", text="用户拒绝了此操作"))
        if res["ok"]:  # recorded branch = allow
            allow = [res, txt, done(ev, seg[0]["at"], end)]
            deny = [denied(res), dict(k="text", at=txt["at"], text=deny_text, syn=True), done(ev, seg[0]["at"], end)]
        else:          # recorded branch = deny
            deny = [denied(res), txt, done(ev, seg[0]["at"], end)]
            allow = [syn_ok, syn_ok_text, done(ev, seg[0]["at"], end)]
        for x in (allow + deny):
            x["at"] = 0
        pending = dict(tool)
        out += [u, pending, dict(k="ask", id=tool["id"], name=tool["name"], input=tool["input"],
                                 suggestions=["acceptEdits"], branches=dict(allow=allow, deny=deny), recorded="deny" if not res["ok"] else "allow")]
    return out


def main():
    sessions, stats = [], []
    for spec in SPECS:
        var = "CC_FREE_REPLAY_" + spec["id"].upper()
        key = os.environ.get(var, spec["key"])
        if not re.fullmatch(r"[0-9a-fA-F]{8}", key):
            sys.exit("%s must be an eight-digit hexadecimal session prefix" % var)
        fs = glob.glob(os.path.join(PROJECTS, "*", key.lower() + "*.jsonl"))
        if len(fs) != 1:
            sys.exit("expected one transcript for %s (%d matches); check %s" % (spec["id"], len(fs), var))
        lines = [json.loads(x) for x in open(fs[0], encoding="utf-8") if x.strip()]
        cwd = next((m.get("cwd") for m in lines if m.get("cwd")), "")
        first = next(m for m in lines if m.get("type") == "user" and "timestamp" in m)
        ev = extract(lines)
        if spec.get("perm"):
            ev = build_perm(ev)
        else:
            ev.append(done(ev, 0, ev[-1]["at"]))
        sessions.append(dict(id=spec["id"], title=spec["title"], note=spec["note"], cwd=scrub(cwd), model="deepseek-v4.1-flash", profile="normal",
                             t0=first["timestamp"], events=ev))
        kinds = {}
        for e in ev:
            kinds[e["k"]] = kinds.get(e["k"], 0) + 1
        stats.append((spec["id"], kinds))
    data = dict(generated=datetime.now().strftime("%Y-%m-%d"), sessions=sessions, placeholders=PLACEHOLDERS)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("// Generated by tools/make_replay.py from real recorded transcripts. Do not edit.\n")
        f.write("window.CF_DATA = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n")
    print("wrote", os.path.normpath(OUT), os.path.getsize(OUT), "bytes")
    for sid, k in stats:
        print(" ", sid, k)
    print("secret-pattern hits:", len(secret_hits), sorted(set(secret_hits)))


if __name__ == "__main__":
    main()
