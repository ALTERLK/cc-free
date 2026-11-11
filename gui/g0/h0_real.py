#!/usr/bin/env python3
"""h0_real.py - PAID, tiny (DESIGN 9s phase 0b): what the real provider of the "normal" profile does with reasoning.

About 9 small requests straight to the provider, through a private gateway started here with --probe (the gateway reads
endpoint.env and the keys itself; this script never sees a key). Under 10k tokens in all.

  plain           does the answer carry reasoning_content (thinking on by default)? usage?
  effort_high / effort_low   does reasoning_effort change the reasoning length?
  thinking_off    does {"thinking": {"type": "disabled"}} switch reasoning off?
  tool_call       a tool round: does the model call the tool, with reasoning?
  tool_no_pass    the follow-up WITHOUT the reasoning sent back (what the gateway does today): 200 or 400?
  tool_pass       the follow-up WITH reasoning_content sent back
  native_bearer / native_xkey   does the provider take Anthropic's /messages (two ways to send the key)?

    python -I -X utf8 E:\\cc-free\\gui\\g0\\h0_real.py --offline              # free: the fake upstream
    python -I -X utf8 E:\\cc-free\\gui\\g0\\h0_real.py --i-approve-paid-run   # real provider (asks nothing more)
Results: g0\\results\\h0_real.json (or h0_real_offline.json)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import Stack, free_port, kill_tree, GATEWAY, CREATE_NO_WINDOW  # noqa: E402

ROOT = r"E:\cc-free"
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
PROFILE = "normal"
TOOLS = [{"type": "function", "function": {"name": "get_time", "description": "Returns the current time.",
                                           "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                                          "required": ["city"]}}}]
Q = [{"role": "user", "content": "用一个数字回答：17+25=?"}]


def post(port, token, path, body, timeout=200):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=json.dumps(body).encode("utf-8"),
                                 headers={"content-type": "application/json", "x-cc-admin": token}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_admin(path, secs=30):
    end = time.time() + secs
    while time.time() < end:
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("token"):
                return d
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise RuntimeError("the gateway wrote no admin file")


def steps(call):
    R = {}

    def chat(name, body, **kw):
        t = time.time()
        r = call(dict(profile=PROFILE, kind="chat", body=body, **kw))
        r["secs"] = round(time.time() - t, 1)
        R[name] = r
        print("%-14s %s %s" % (name, r.get("status"), json.dumps(r.get("facts") or r.get("error"), ensure_ascii=False)[:220]))
        return r

    chat("plain", {"messages": Q, "max_tokens": 600})
    chat("effort_high", {"messages": Q, "max_tokens": 1200, "reasoning_effort": "high"})
    chat("effort_low", {"messages": Q, "max_tokens": 600, "reasoning_effort": "low"})
    chat("thinking_off", {"messages": Q, "max_tokens": 600, "thinking": {"type": "disabled"}})
    tq = [{"role": "user", "content": "北京现在几点？请调用 get_time 工具，拿到结果后用一句话回答。"}]
    first = chat("tool_call", {"messages": tq, "tools": TOOLS, "max_tokens": 800}, keep_reasoning=True)
    calls = (first.get("facts") or {}).get("tool_calls") or []
    if calls:
        c = calls[0]
        am = {"role": "assistant", "content": "", "tool_calls": [{"id": c["id"], "type": "function",
                                                                  "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}]}
        tool = {"role": "tool", "tool_call_id": c["id"], "content": "2026-11-29 15:04 (Asia/Shanghai)"}
        chat("tool_no_pass", {"messages": tq + [am, tool], "tools": TOOLS, "max_tokens": 600})
        rc = (first.get("facts") or {}).get("reasoning_content")
        if rc:
            chat("tool_pass", {"messages": tq + [dict(am, reasoning_content=rc), tool], "tools": TOOLS, "max_tokens": 600})
        else:
            R["tool_pass"] = {"skipped": "the tool call had no reasoning_content"}
        first.get("facts", {}).pop("reasoning_content", None)       # not kept in the results
    else:
        R["tool_no_pass"] = R["tool_pass"] = {"skipped": "no tool call"}
    nb = {"max_tokens": 300, "messages": [{"role": "user", "content": "只回答一个词：你好"}]}
    for name, auth in (("native_bearer", "bearer"), ("native_xkey", "x-api-key")):
        t = time.time()
        r = call({"profile": PROFILE, "kind": "messages", "auth": auth, "body": nb})
        r["secs"] = round(time.time() - t, 1)
        R[name] = r
        print("%-14s %s %s" % (name, r.get("status"), json.dumps(r.get("facts") or r.get("error"), ensure_ascii=False)[:220]))
    return R


def main():
    offline = "--offline" in sys.argv
    if not offline and "--i-approve-paid-run" not in sys.argv:
        print("这会花真实 API 费用（约 9 次很小的请求，合计不到 1 万 token）。确认后加 --i-approve-paid-run 再运行；--offline 免费试跑。")
        return 2
    out = os.path.join(HERE, "results", "h0_real_offline.json" if offline else "h0_real.json")
    t0 = time.time()
    if offline:
        st = Stack("h0r", profiles={"default": PROFILE, "profiles": {PROFILE: {"upstream": "default", "model": "mock-a"}}},
                   gw_args=["--probe"])
        try:
            tok = wait_admin(os.path.join(st.home, "gui", "gateway-admin.json"))["token"]
            R = steps(lambda b: post(st.gw_port, tok, "/_cc/probe", b))
        finally:
            st.stop()
    else:
        scratch = tempfile.mkdtemp(prefix="cc-free-h0real-")
        port = free_port()
        admin = os.path.join(scratch, "gateway-admin.json")
        env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        gw = subprocess.Popen([sys.executable, "-I", "-X", "utf8", GATEWAY, "--port", str(port),
                               "--env", os.path.join(ROOT, "endpoint.env"), "--keys-dir", REAL_KEYS,
                               "--admin-file", admin, "--log", os.path.join(scratch, "gateway.log"),
                               "--egress-port", str(free_port()), "--probe"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, creationflags=CREATE_NO_WINDOW)
        try:
            tok = wait_admin(admin)["token"]
            R = steps(lambda b: post(port, tok, "/_cc/probe", b))
        finally:
            kill_tree(gw.pid)
        R["_gateway_log"] = os.path.join(scratch, "gateway.log")
    tin = sum(((r.get("facts") or {}).get("usage") or {}).get("prompt_tokens") or
              ((r.get("facts") or {}).get("usage") or {}).get("input_tokens") or 0 for r in R.values() if isinstance(r, dict))
    tout = sum(((r.get("facts") or {}).get("usage") or {}).get("completion_tokens") or
               ((r.get("facts") or {}).get("usage") or {}).get("output_tokens") or 0 for r in R.values() if isinstance(r, dict))
    R["_tokens"] = {"in": tin, "out": tout}
    R["_seconds"] = round(time.time() - t0, 1)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(R, f, ensure_ascii=False, indent=1)
    print("wrote", out, R["_tokens"], R["_seconds"], "s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
