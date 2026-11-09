#!/usr/bin/env python3
"""G0 protocol probes: what the real Claude Code 2.1.328 does over stream-json, measured OFFLINE (no API, no key, no cost).

Chain: engine (real, via cc-free.bat with CC_FREE_ENV/CC_FREE_HOME overrides) -> gateway (real, unmodified translation)
-> FakeUpstream (scripted). Results go to results/<probe>.json plus raw event dumps results/<probe>.N.raw.jsonl.

    python -I -X utf8 g0_probe.py                 # all probes
    python -I -X utf8 g0_probe.py interrupt modes # a subset
"""
import json
import os
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "testkit"))
from harness import Stack, user_msg  # noqa: E402

OUT = RESULTS_DIR


# ---------------------------------------------------------------------------------------------------- helpers
def key(e):
    t, s = e.get("type", "?"), e.get("subtype")
    k = t + ("/" + s if s else "")
    if t == "stream_event":
        k += "/" + (e.get("event") or {}).get("type", "?")
    elif t == "control_request":
        k += "/" + (e.get("request") or {}).get("subtype", "?")
    elif t == "control_response":
        k += "/" + ((e.get("response") or {}).get("subtype") or "?")
    return k


def seq(events, skip=("stream_event/content_block_delta", "stream_event/content_block_start",
                      "stream_event/content_block_stop", "stream_event/message_start", "stream_event/message_delta",
                      "stream_event/message_stop")):
    out = []
    for e in events:
        k = key(e)
        if k in skip:
            continue
        if out and out[-1][0] == k:
            out[-1][1] += 1
        else:
            out.append([k, 1])
    return ["%s x%d" % (k, n) if n > 1 else k for k, n in out]


def blocks(e):
    c = (e.get("message") or {}).get("content")
    return c if isinstance(c, list) else []


def tool_results(events):
    out = []
    for e in events:
        if e.get("type") == "user":
            for b in blocks(e):
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict))
                    out.append({"id": b.get("tool_use_id"), "is_error": b.get("is_error"), "text": txt[:240]})
    return out


def assistant_texts(events):
    return [b.get("text", "") for e in events if e.get("type") == "assistant" for b in blocks(e) if b.get("type") == "text"]


def tool_uses(events):
    return [{"name": b.get("name"), "input": b.get("input")} for e in events if e.get("type") == "assistant"
            for b in blocks(e) if b.get("type") == "tool_use"]


def asks_in(events):
    return [e for e in events if e.get("type") == "control_request" and (e.get("request") or {}).get("subtype") == "can_use_tool"]


def result_brief(r):
    if not r:
        return None
    return {k: r.get(k) for k in ("subtype", "is_error", "terminal_reason", "stop_reason", "num_turns", "result",
                                  "session_id", "queued_turn_count", "api_error_status", "duration_ms")
            } | {"permission_denials": len(r.get("permission_denials") or [])}


def pmode(events):
    return [e.get("permissionMode") for e in events if e.get("type") == "system" and e.get("subtype") == "init"]


def sid_of(events):
    for e in events:
        if e.get("session_id"):
            return e["session_id"]


def procs(name, cmd_substr):
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='%s'\" | Where-Object { $_.CommandLine -like '*%s*' } "
          "| Select-Object -ExpandProperty ProcessId" % (name, cmd_substr))
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.strip().isdigit()]


def tree(root):
    out = {}
    for d, _, files in os.walk(root):
        for fn in files:
            p = os.path.join(d, fn)
            try:
                out[os.path.relpath(p, root)] = os.path.getsize(p)
            except OSError:
                pass
    return out


def clip(v, n=400):
    s = json.dumps(v, ensure_ascii=False, default=str)
    return v if len(s) <= n else s[:n] + "...<%d bytes>" % len(s)


# ---------------------------------------------------------------------------------------------------- probes
def probe_init(st):
    e = st.engine(name="init")
    t = time.time()
    r = e.init()
    resp = (r or {}).get("response") or {}
    return {"secs": round(time.time() - t, 1), "subtype": (r or {}).get("subtype"), "keys": sorted(resp.keys()),
            "models": resp.get("models"), "current_permission_mode": resp.get("current_permission_mode"),
            "commands_n": len(resp.get("commands") or []),
            "other": {k: clip(v, 300) for k, v in resp.items() if k not in ("commands", "models")},
            "events_before_any_user_message": seq(e.events_from(0))}


def probe_interrupt(st):
    out = {}
    W = st.work
    e = st.engine(name="interrupt")
    e.init()

    # (a) interrupt while a tool is running
    # (the engine refuses a bare `sleep N`, so the long-running command is a python one-liner)
    start = e.user('[[bash: python -c "import time; time.sleep(41)"]]')
    _, ask = e.wait_ask(start, 8)
    out["a_asked_permission"] = bool(ask)
    if ask:
        e.answer(ask, "allow")
    # the first Bash call in a fresh config dir spends a few seconds on a shell snapshot: wait until the sleeper exists
    t_allow = time.time()
    running = []
    while time.time() - t_allow < 30 and not running:
        time.sleep(0.5)
        running = procs("python.exe", "sleep(41)")
    out["a_sleeper_started_after_secs"] = round(time.time() - t_allow, 1) if running else None
    time.sleep(1.0)
    mark = e.mark()
    sent = time.time() - e.t0
    r = e.control("interrupt", timeout=15)
    out["a_interrupt_response"] = clip(r)
    _, res = e.wait_result(mark, 30)
    out["a_secs_interrupt_to_result"] = round(res["_t"] - sent, 2) if res else None
    out["a_result"] = result_brief(res)
    out["a_events_after_interrupt"] = seq(e.events_from(mark))
    out["a_tool_results"] = tool_results(e.events_from(start))
    gone_after = None
    for i in range(1, 21):
        time.sleep(0.5)
        if not procs("python.exe", "sleep(41)"):
            gone_after = i * 0.5
            break
    out["a_sleeper_gone_after_secs"] = gone_after            # None = it survived 10 s => orphan process
    left = procs("python.exe", "sleep(41)")
    out["a_sleeper_survived_interrupt"] = bool(left)
    for pid in left:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    evs, res2 = e.run_turn("[[say: hello after interrupt]]", timeout=40)
    out["a_followup_result"] = result_brief(res2)
    out["a_engine_alive"] = e.alive()

    # (b) interrupt while the model is streaming text
    st.fake.reset()
    start = e.user("[[slow: 60]]")
    time.sleep(2.5)
    mark = e.mark()
    sent = time.time() - e.t0
    r = e.control("interrupt", timeout=15)
    out["b_interrupt_response"] = clip(r)
    _, res = e.wait_result(mark, 30)
    out["b_secs_interrupt_to_result"] = round(res["_t"] - sent, 2) if res else None
    out["b_result"] = result_brief(res)
    time.sleep(1.0)
    slow = [q for q in st.fake.main_requests() if "slow" in (q.get("last_user") or "")]
    out["b_upstream_request_aborted"] = slow[-1]["aborted"] if slow else None
    out["b_partial_assistant_text"] = [t[:80] for t in assistant_texts(e.events_from(start))]
    out["b_events"] = seq(e.events_from(start))

    # (c) interrupt while idle
    mark = e.mark()
    r = e.control("interrupt", timeout=10)
    out["c_idle_interrupt_response"] = clip(r)
    time.sleep(0.8)
    out["c_idle_events"] = seq(e.events_from(mark))

    # (d) interrupt while a permission prompt is pending
    p = os.path.join(W, "pending.txt")
    start = e.user("[[write: %s|x]]" % p)
    _, ask = e.wait_ask(start, 30)
    out["d_asked"] = bool(ask)
    mark = e.mark()
    r = e.control("interrupt", timeout=15)
    out["d_interrupt_response"] = clip(r)
    _, res = e.wait_result(mark, 20)
    out["d_result"] = result_brief(res)
    time.sleep(0.5)
    out["d_events_after_interrupt"] = seq(e.events_from(mark))
    out["d_cancel_request_seen"] = any(x.get("type") == "control_cancel_request" for x in e.events_from(mark))
    out["d_file_created"] = os.path.exists(p)
    evs, res2 = e.run_turn("[[say: still alive]]", timeout=40)
    out["d_followup_result"] = result_brief(res2)
    return out


def probe_modes(st):
    out = {"steps": []}
    W = st.work
    e = st.engine(name="modes")
    e.init()

    def attempt(label, set_mode=None, fname=None, decide=None):
        step = {"label": label}
        if set_mode is not None:
            r = e.control("set_permission_mode", mode=set_mode, timeout=15)
            step["set_" + set_mode] = clip(r, 300)
        if fname:
            p = os.path.join(W, fname)
            asked = []
            evs, res = e.run_turn("[[write: %s|%s]]" % (p, label),
                                  decide=lambda rq: (asked.append(rq.get("tool_name")), (decide or (lambda q: "allow"))(rq))[1],
                                  timeout=60)
            step.update(asked=bool(asked), file_created=os.path.exists(p), result=(res or {}).get("subtype"),
                        init_permissionMode=pmode(evs), tool_results=tool_results(evs), final=assistant_texts(evs)[-1:])
        out["steps"].append(step)

    attempt("baseline manual", fname="m0.txt")
    attempt("acceptEdits", set_mode="acceptEdits", fname="m1.txt")
    attempt("plan", set_mode="plan", fname="m2.txt")
    attempt("bypassPermissions", set_mode="bypassPermissions", fname="m3.txt")
    attempt("dontAsk", set_mode="dontAsk", fname="m4.txt")
    attempt("auto", set_mode="auto")
    attempt("back to 'manual'", set_mode="manual", fname="m5.txt")
    attempt("back to 'default'", set_mode="default", fname="m6.txt")

    # allow + updatedPermissions (the engine's own "allow edits for this session" suggestion)
    a, b = os.path.join(W, "u1.txt"), os.path.join(W, "u2.txt")
    start = e.user("[[seq: write:%s|1 ;; write:%s|2]]" % (a, b))
    _, ask = e.wait_ask(start, 30)
    sugg = ((ask or {}).get("request") or {}).get("permission_suggestions")
    if ask:
        e.answer(ask, "allow", updatedPermissions=sugg)
    j, ask2 = e.wait_ask(start + 1, 12) if ask else (None, None)
    if ask2:
        e.answer(ask2, "allow")
    _, res = e.wait_result(start, 40)
    out["updatedPermissions"] = {"suggestions": sugg, "second_write_asked_again": bool(ask2),
                                 "both_files": os.path.exists(a) and os.path.exists(b), "result": result_brief(res),
                                 "mode_after": pmode(e.events_from(start))}
    e.control("set_permission_mode", mode="manual", timeout=10)

    # deny with interrupt:true
    c, d = os.path.join(W, "d1.txt"), os.path.join(W, "d2.txt")
    st.fake.reset()
    start = e.user("[[seq: write:%s|1 ;; write:%s|2]]" % (c, d))
    _, ask = e.wait_ask(start, 30)
    if ask:
        e.answer(ask, "deny", message="user said stop", interrupt=True)
    _, res = e.wait_result(start, 40)
    time.sleep(0.5)
    out["deny_interrupt"] = {"result": result_brief(res), "tool_results": tool_results(e.events_from(start)),
                             "main_requests_to_model": len(st.fake.main_requests()), "files": [os.path.exists(c), os.path.exists(d)],
                             "seq": seq(e.events_from(start))}
    # Bash asks: which commands ask, and what do the suggestions look like?
    out["bash_asks"] = {}
    fw = W.replace("\\", "/")                              # bash eats backslashes: use forward slashes in shell commands
    for label, cmd in (("mkdir", "mkdir %s/newdir" % fw), ("redirect", "echo x > %s/redir.txt" % fw),
                       ("git_status", "git status"), ("python_version", "python --version"), ("rm", "rm -f %s/redir.txt" % fw),
                       ("curl_example", "curl -s http://127.0.0.1:9/")):
        start = e.user("[[bash: %s]]" % cmd)
        _, ask = e.wait_ask(start, 8)
        out["bash_asks"][label] = clip((ask or {}).get("request"), 700) if ask else "no ask (auto-allowed or denied silently)"
        if ask:
            e.answer(ask, "allow")
        e.wait_result(start, 40)
    # a read-only Bash and a Read: asked?
    evs, res = e.run_turn("[[seq: bash:echo readonly ;; read:%s]]" % os.path.join(W, "m0.txt"), timeout=60)
    out["readonly_asks"] = [(a.get("request") or {}).get("tool_name") for a in asks_in(evs)]
    return out


def probe_model(st):
    out = {}
    e = st.engine(name="model")
    r = e.init()
    resp = (r or {}).get("response") or {}
    out["initialize_models"] = resp.get("models")
    st.fake.reset()
    evs, res = e.run_turn("first turn", timeout=40)
    out["turn1_assistant_models"] = sorted({(x.get("message") or {}).get("model") for x in evs if x.get("type") == "assistant"})
    out["turn1_init_model"] = [x.get("model") for x in evs if x.get("type") == "system" and x.get("subtype") == "init"]
    out["turn1_upstream_model_seen"] = sorted({q["model"] for q in st.fake.requests})
    for target in ("mock-b", "uncensored", None):
        r = e.control("set_model", model=target, timeout=15)
        evs, res = e.run_turn("turn after set_model=%s" % target, timeout=40)
        out["set_model_%s" % target] = {
            "response": clip(r, 300), "assistant_models": sorted({(x.get("message") or {}).get("model") for x in evs if x.get("type") == "assistant"}),
            "init_model": [x.get("model") for x in evs if x.get("type") == "system" and x.get("subtype") == "init"],
            "usage_models": sorted(((res or {}).get("modelUsage") or {}).keys()), "result": (res or {}).get("subtype")}
    out["gateway_note"] = "single-upstream gateway always forwards OPENAI_MODEL; compare assistant_models (what the engine asked for)"
    return out


def probe_resume(st):
    out = {}
    W = st.work
    home = os.path.join(os.path.dirname(st.home), "home-resume-" + uuid.uuid4().hex[:6])
    # E1: a normal session, two turns
    e1 = st.engine(home=home, name="e1")
    e1.init()
    _, r1 = e1.run_turn("remember the word pineapple", timeout=40)
    _, r2 = e1.run_turn("and also mango", timeout=40)
    sid1 = (r2 or {}).get("session_id")
    out["e1_session_id"] = sid1
    out["e1_upstream_msgs_per_main_request"] = [q["messages"] for q in st.fake.main_requests()]
    e1.close()
    out["e1_transcripts"] = [(os.path.relpath(p, home), n) for p, n in st.transcripts(home)]
    out["e1_events_before_first_user"] = seq(e1.events_from(0))[:6]

    def resumed(label, *args, text="what did I say before?"):
        st.fake.reset()
        e = st.engine(*args, home=home, name=label)
        init_resp = e.init()
        pre = e.mark()
        evs, res = e.run_turn(text, timeout=60)
        step = {"args": list(args), "session_id": (res or {}).get("session_id"), "result": result_brief(res),
                "upstream_msgs": [q["messages"] for q in st.fake.main_requests()],
                "events_before_user_reply": seq(e.events_from(0))[:8],
                "init_ok": (init_resp or {}).get("subtype"), "alive_after_turn": e.alive()}
        e.close()
        step["transcripts_after"] = [(os.path.relpath(p, home), n) for p, n in st.transcripts(home)]
        return step

    out["e2_resume"] = resumed("e2", "--resume", sid1)
    out["e3_resume_fork"] = resumed("e3", "--resume", sid1, "--fork-session")
    out["e4_continue"] = resumed("e4", "--continue")
    new_id = str(uuid.uuid4())
    out["e5_session_id_flag"] = dict(resumed("e5", "--session-id", new_id, text="fresh session with a chosen id"), wanted=new_id)
    out["home_dir"] = home
    return out


def probe_jsonl(st):
    out = {}
    W = st.work
    home = os.path.join(os.path.dirname(st.home), "home-jsonl-" + uuid.uuid4().hex[:6])
    e = st.engine(home=home, name="jsonl")
    e.init()
    f = os.path.join(W, "j1.txt")
    evs, res = e.run_turn("[[seq: write:%s|alpha<NL>beta ;; edit:%s|beta|gamma ;; bash:echo hi && echo err 1>&2 ;; read:%s]]" % (f, f, f), timeout=90)
    sid = (res or {}).get("session_id")
    e.close()
    files = st.transcripts(home)
    out["files"] = [(os.path.relpath(p, home), n) for p, n in files]
    types, keys_by_type, sample = {}, {}, {}
    content_types, tur_shapes = {}, {}
    n_lines = 0
    for p, _ in files:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                n_lines += 1
                try:
                    o = json.loads(line)
                except ValueError:
                    types["<bad json>"] = types.get("<bad json>", 0) + 1
                    continue
                t = o.get("type", "?")
                types[t] = types.get(t, 0) + 1
                keys_by_type.setdefault(t, set()).update(o.keys())
                if t not in sample:
                    sample[t] = clip(o, 700)
                msg = o.get("message")
                if isinstance(msg, dict) and isinstance(msg.get("content"), list):
                    for b in msg["content"]:
                        ct = b.get("type", "?")
                        content_types[t + ":" + ct] = content_types.get(t + ":" + ct, 0) + 1
                tur = o.get("toolUseResult")
                if isinstance(tur, dict):
                    nm = "|".join(sorted(tur.keys()))
                    tur_shapes[nm] = tur_shapes.get(nm, 0) + 1
    out.update(lines=n_lines, line_types=types, keys_by_type={k: sorted(v) for k, v in keys_by_type.items()},
               content_block_types=content_types, toolUseResult_shapes=tur_shapes, samples=sample, session_id=sid)
    out["stream_event_uuids_in_transcript"] = None
    if files:
        with open(files[0][0], encoding="utf-8") as fh:
            ids = {json.loads(l).get("uuid") for l in fh if l.strip()}
        live = [x.get("uuid") for x in evs if x.get("type") in ("assistant", "user") and x.get("uuid")]
        out["stream_event_uuids_in_transcript"] = [u in ids for u in live][:20]
    return out


def probe_nopersist(st):
    out = {}
    base = os.path.dirname(st.home)
    # normal session: which files does a persisted session write?
    home_n = os.path.join(base, "home-persist-" + uuid.uuid4().hex[:6])
    e = st.engine(home=home_n, name="persist")
    e.init()
    before = tree(home_n)
    _, res = e.run_turn("hello persisted", timeout=40)
    e.close()
    after = tree(home_n)
    out["persist_session_id"] = (res or {}).get("session_id")
    out["persist_files_written"] = {k: v for k, v in sorted(after.items()) if k not in before}
    # no-persistence session
    home_x = os.path.join(base, "home-nopersist-" + uuid.uuid4().hex[:6])
    e = st.engine("--no-session-persistence", home=home_x, name="nopersist")
    e.init()
    before = tree(home_x)
    _, res = e.run_turn("hello ephemeral", timeout=40)
    sid = (res or {}).get("session_id")
    e.close()
    after = tree(home_x)
    out["nopersist_session_id"] = sid
    out["nopersist_files_written"] = {k: v for k, v in sorted(after.items()) if k not in before}
    out["nopersist_transcripts"] = [(os.path.relpath(p, home_x), n) for p, n in st.transcripts(home_x)]
    # can it be resumed?
    e = st.engine("--resume", sid, home=home_x, name="resume-nopersist")
    time.sleep(0.5)
    evs, res = e.run_turn("are you there?", timeout=25)
    out["resume_of_ephemeral"] = {"result": result_brief(res), "exited": not e.alive(), "exit_code": e.p.poll(),
                                  "stderr_tail": e.stderr[-3:], "out_tail": [clip(x, 200) for x in evs[-2:]]}
    e.close()
    return out


def probe_queue(st):
    out = {}
    e = st.engine(name="queue")
    e.init()
    start = e.user("[[slow: 12]]")
    time.sleep(1.0)
    e.send(user_msg("second message while busy"))
    results, i = [], start
    deadline = time.time() + 45
    while len(results) < 2 and time.time() < deadline:
        j, ev = e.wait_for(lambda x: x.get("type") == "result", 20, i)
        if not ev:
            break
        results.append(ev)
        i = j + 1
    out["results_seen"] = len(results)
    out["results"] = [result_brief(r) for r in results]
    out["seq"] = seq(e.events_from(start))
    out["user_events"] = [{"isReplay": x.get("isReplay"), "text": clip(blocks(x)[:1], 120), "_t": x["_t"]}
                          for x in e.events_from(start) if x.get("type") == "user"]
    return out


def probe_controls(st):
    out = {}
    e = st.engine(name="controls")
    e.init()
    for sub in ("zz_unknown", "mcp_status", "get_context_usage", "rewind_files", "set_max_thinking_tokens",
                "get_settings", "apply_flag_settings", "reload_plugins", "get_usage", "cancel_async_message",
                "stop_task", "mcp_reconnect", "mcp_toggle", "mcp_set_servers", "seed_read_state", "get_session_state"):
        r = e.control(sub, timeout=8)
        out[sub] = clip(r, 260) if r else "no response (timeout)"
    out["alive"] = e.alive()
    return out


def probe_utf8(st):
    out = {}
    W = st.work
    e = st.engine(name="utf8")
    e.init()
    st.fake.reset()
    prompt = "请用中文回答 ✓ 😀 “引号” — 路径 E:\\测试\\文件.txt"
    evs, res = e.run_turn(prompt, timeout=40)
    replay = [blocks(x)[0].get("text") for x in evs if x.get("type") == "user" and blocks(x) and blocks(x)[0].get("type") == "text"]
    out["prompt_echoed_exact"] = prompt in replay
    out["prompt_reached_upstream_exact"] = any(prompt in t for q in st.fake.requests for t in q.get("user_texts", []))
    say = "你好，世界 ✓ 😀 — 完成"
    evs, res = e.run_turn("[[seq: say:%s]]" % say, timeout=40)
    texts = assistant_texts(evs)
    out["assistant_text_exact"] = say in texts
    out["assistant_texts"] = texts[-2:]
    p = os.path.join(W, "中文文件.txt")
    evs, res = e.run_turn("[[write: %s|内容：你好<NL>第二行 😀]]" % p, timeout=60)
    ok = os.path.exists(p)
    out["cjk_filename_created"] = ok
    if ok:
        with open(p, "rb") as fh:
            raw = fh.read()
        out["file_bytes_utf8_exact"] = raw.decode("utf-8", "replace").replace("\r\n", "\n").strip() == "内容：你好\n第二行 😀"
    out["stderr_tail"] = e.stderr[-2:]
    return out


def probe_parallel(st):
    out = {}
    W = st.work
    e = st.engine(name="parallel")
    e.init()
    p1, p2 = os.path.join(W, "pa.txt"), os.path.join(W, "pb.txt")
    start = e.user("[[seq: write:%s|a &&& write:%s|b]]" % (p1, p2))
    i1, a1 = e.wait_ask(start, 30)
    out["first_ask"] = bool(a1)
    i2, a2 = e.wait_ask(i1 + 1, 8) if a1 else (None, None)
    out["second_ask_before_first_answered"] = bool(a2)
    if a1:
        e.answer(a1, "allow")
    if not a2 and a1:
        i2, a2 = e.wait_ask(i1 + 1, 15)
    out["second_ask_after_first_answered"] = bool(a2)
    if a2:
        e.answer(a2, "allow")
    _, res = e.wait_result(start, 40)
    out["result"] = result_brief(res)
    out["files"] = [os.path.exists(p1), os.path.exists(p2)]
    out["tool_use_ids"] = [(a.get("request") or {}).get("tool_use_id") for a in asks_in(e.events_from(start))]
    out["assistant_events_with_tool_use"] = sum(1 for x in e.events_from(start) if x.get("type") == "assistant" and any(b.get("type") == "tool_use" for b in blocks(x)))
    out["seq"] = seq(e.events_from(start))
    return out


def probe_interactive_tools(st):
    out = {}
    e = st.engine(name="interactive")
    e.init()
    q = {"questions": [{"question": "Which color?", "header": "Color", "multiSelect": False,
                        "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "cool"}]}]}
    start = e.user("[[tool:AskUserQuestion|%s]]" % json.dumps(q))
    _, ask = e.wait_ask(start, 30)
    out["ask_user_question_request"] = clip((ask or {}).get("request"), 900)
    if ask:
        upd = dict((ask["request"].get("input") or q), answers={"Which color?": "Blue"})
        e.send({"type": "control_response", "response": {"subtype": "success", "request_id": ask["request_id"],
                                                         "response": {"behavior": "allow", "updatedInput": upd}}})
    _, res = e.wait_result(start, 40)
    out["ask_user_question_result"] = {"result": result_brief(res), "tool_results": tool_results(e.events_from(start))}
    r = e.control("set_permission_mode", mode="plan", timeout=10)
    out["set_plan"] = clip(r, 200)
    start = e.user("[[tool:ExitPlanMode|%s]]" % json.dumps({"plan": "1. step one\n2. step two"}))
    _, ask = e.wait_ask(start, 30)
    out["exit_plan_mode_request"] = clip((ask or {}).get("request"), 900)
    if ask:
        e.answer(ask, "allow")
    _, res = e.wait_result(start, 40)
    out["exit_plan_mode_result"] = {"result": result_brief(res), "tool_results": tool_results(e.events_from(start)),
                                    "init_modes": pmode(e.events_from(start))}
    # does the engine leave plan mode by itself once ExitPlanMode was approved? (the next turn's init says)
    start2 = e.user("[[say: after plan]]")
    _, res2 = e.wait_result(start2, 40)
    out["after_plan_approval"] = {"result": result_brief(res2), "init_modes": pmode(e.events_from(start2))}
    return out


def probe_tools_off(st):
    """--tools "" (chat-only profile) and --tools <list>: what does the engine announce and what does the upstream get?"""
    out = {}
    # NOTE: an empty argument ("--tools" "") does not survive cmd.exe -> powershell -> claude.cmd ("option argument missing"),
    # so the empty form is tried as "--tools=" instead.
    for label, args in (("default", []), ("tools_empty_flag_eq", ["--tools="]), ("tools_read_only", ["--tools", "Read,Grep,Glob"])):
        st.fake.reset()
        e = st.engine(*args, name="tools-" + label)
        e.init()
        try:
            evs, res = e.run_turn("[[say: ok]]", timeout=40)
        except OSError as ex:                      # engine died at startup (bad flag): record why, keep going
            time.sleep(1.0)
            out[label] = {"died_at_startup": True, "error": str(ex), "stderr_tail": e.stderr[-4:]}
            e.close()
            continue
        init_ev = next((x for x in evs if x.get("type") == "system" and x.get("subtype") == "init"), {})
        with st.fake.lock:
            reqs = list(st.fake.requests)
        out[label] = {"result": (res or {}).get("subtype"), "alive": e.alive(),
                      "init_tools": init_ev.get("tools"),
                      "upstream_requests": len(reqs),
                      "upstream_tool_names": [r.get("tools") for r in reqs],
                      "stderr_tail": [s for s in e.stderr[-3:] if "unrecognized_model" not in s and "endpoint host" not in s]}
        e.close()
    return out


def probe_flags(st):
    """Flags that matter for per-profile launches: does a resumed session keep the OLD system prompt (snapshot), is
    --autocompact accepted, can bypassPermissions be enabled at runtime, what does --restricted remove."""
    out = {}
    fa, fb = os.path.join(st.work, "sys-a.txt"), os.path.join(st.work, "sys-b.txt")
    with open(fa, "w", encoding="utf-8") as fh:
        fh.write("PROMPT-A-MARKER: be brief.")
    with open(fb, "w", encoding="utf-8") as fh:
        fh.write("PROMPT-B-MARKER: be brief.")
    sid = str(uuid.uuid4())

    def saw(text):
        st.fake.reset()
        return text

    def seen_markers():
        mains = st.fake.main_requests()
        sysx = mains[-1]["system_text"] if mains else ""
        return {"A": "PROMPT-A-MARKER" in sysx, "B": "PROMPT-B-MARKER" in sysx, "system_len": len(sysx), "n_requests": len(mains)}

    steps = (("1_first_launch_A", ["--session-id", sid, "--system-prompt-file", fa]),
             ("2_resume_with_B_snapshot_default", ["--resume", sid, "--system-prompt-file", fb]),
             ("3_resume_with_B_snapshot_off", ["--resume", sid, "--system-prompt-file", fb, "--system-prompt-snapshot", "off"]),
             ("4_resume_with_B_snapshot_on_explicit", ["--resume", sid, "--system-prompt-file", fb, "--system-prompt-snapshot", "on"]))
    for label, args in steps:
        st.fake.reset()
        e = st.engine(*args, name=label)
        e.init()
        try:
            _, res = e.run_turn("[[say: ok]]", timeout=40)
            out[label] = dict(seen_markers(), result=(res or {}).get("subtype"), session=(res or {}).get("session_id") == sid)
        except OSError as ex:
            time.sleep(1.0)
            out[label] = {"died_at_startup": True, "error": str(ex), "stderr_tail": e.stderr[-3:]}
        e.close()

    for label, args in (("autocompact_100000", ["--autocompact", "100000"]), ("autocompact_auto", ["--autocompact", "auto"]),
                        ("autocompact_50000", ["--autocompact", "50000"])):
        st.fake.reset()
        e = st.engine(*args, name=label)
        e.init()
        try:
            _, res = e.run_turn("[[say: ok]]", timeout=40)
            out[label] = {"result": (res or {}).get("subtype"), "alive": e.alive()}
        except OSError as ex:
            time.sleep(1.0)
            out[label] = {"died_at_startup": True, "error": str(ex), "stderr_tail": [s for s in e.stderr[-3:] if "endpoint host" not in s]}
        e.close()

    # bypass: only reachable when the process was started with --allow-dangerously-skip-permissions
    st.fake.reset()
    e = st.engine("--allow-dangerously-skip-permissions", name="allow_bypass")
    e.init()
    r = e.control("set_permission_mode", mode="bypassPermissions", timeout=10)
    target = os.path.join(st.work, "bypass.txt")
    start = e.user("[[write: %s|x]]" % target)
    ask_i, ask = e.wait_ask(start, 8)
    _, res = e.wait_result(start, 30)
    out["allow_dangerously_skip_permissions"] = {"set_bypass": clip(r, 300), "asked": ask is not None, "file_created": os.path.exists(target),
                                                 "result": (res or {}).get("subtype")}
    r2 = e.control("set_permission_mode", mode="default", timeout=10)
    out["allow_dangerously_skip_permissions"]["back_to_default"] = clip(r2, 200)
    e.close()

    st.fake.reset()
    e = st.engine("--restricted", name="restricted")
    e.init()
    evs, res = e.run_turn("[[say: ok]]", timeout=40)
    init_ev = next((x for x in evs if x.get("type") == "system" and x.get("subtype") == "init"), {})
    out["restricted"] = {"result": (res or {}).get("subtype"), "init_tools": init_ev.get("tools"), "permissionMode": init_ev.get("permissionMode")}
    e.close()
    return out


def probe_sysprompt(st):
    """Which launch flags change the system prompt the engine sends? (For a per-profile prompt: the engine's default text
    is written for Claude and is part of every request.)"""
    out = {}
    fpath = os.path.join(st.work, "sys-prompt.txt")
    with open(fpath, "w", encoding="utf-8") as fh:
        fh.write("FILE-SYSTEM-PROMPT-MARKER: you are a coding assistant. Be concise.")
    needle = "Refuse requests for destructive techniques"
    for label, args, marker in (("default", [], None), ("replace_inline", ["--system-prompt", "INLINE-SYSTEM-PROMPT-MARKER"], "INLINE-SYSTEM-PROMPT-MARKER"),
                                ("append", ["--append-system-prompt", "APPENDED-MARKER"], "APPENDED-MARKER"),
                                ("replace_file", ["--system-prompt-file", fpath], "FILE-SYSTEM-PROMPT-MARKER"),
                                ("append_file", ["--append-system-prompt-file", fpath], "FILE-SYSTEM-PROMPT-MARKER")):
        st.fake.reset()
        e = st.engine(*args, name=label)
        e.init()
        evs, res = e.run_turn("[[say: ok]]", timeout=40)
        main = st.fake.main_requests()
        first = main[0] if main else None
        step = {"result": (res or {}).get("subtype"), "stderr_tail": [s for s in e.stderr[-2:] if "unrecognized_model" not in s],
                "alive": e.alive()}
        if first:
            step.update(system_len=first["system_len"], system_head=first["system_head"],
                        has_marker=(marker in first["system_text"]) if marker else None,
                        mentions_refusal_paragraph=needle in first["system_text"])
        out[label] = step
        e.close()
    return out


PROBES = {"init": probe_init, "interrupt": probe_interrupt, "modes": probe_modes, "model": probe_model,
          "sysprompt": probe_sysprompt, "tools_off": probe_tools_off, "flags": probe_flags,
          "resume": probe_resume, "jsonl": probe_jsonl, "nopersist": probe_nopersist, "queue": probe_queue,
          "controls": probe_controls, "utf8": probe_utf8, "parallel": probe_parallel,
          "interactive": probe_interactive_tools}


def main():
    names = sys.argv[1:] or list(PROBES)
    os.makedirs(OUT, exist_ok=True)
    with Stack("g0") as st:
        for name in names:
            fn = PROBES[name]
            st.fake.reset()
            first = len(st.engines)
            t = time.time()
            try:
                res = fn(st)
                res["_probe_secs"] = round(time.time() - t, 1)
            except Exception as ex:  # keep going; the failure itself is a finding
                import traceback
                res = {"_error": "%s: %s" % (type(ex).__name__, ex), "_trace": traceback.format_exc()[-1200:]}
            for k, e in enumerate(st.engines[first:]):
                try:
                    e.close()
                except Exception:
                    pass
                e.dump(os.path.join(OUT, "%s.%d.raw.jsonl" % (name, k)))
            with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1, default=str)
            print("== %-12s %5.1fs  %s" % (name, time.time() - t, "ERROR " + res["_error"] if "_error" in res else "ok"), flush=True)


if __name__ == "__main__":
    main()
