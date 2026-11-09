#!/usr/bin/env python3
"""g7_probe.py - G7 probe (offline, zero cost): effort levels, thinking blocks and the answering model's name.

Real Claude Code 2.1.328 started through cc-free.bat, but its BASE_URL points at a small local server that speaks the
Anthropic Messages API itself and records every request body - no gateway, no upstream, no key, no network.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g7_probe.py

Q24 --effort high with CC_FREE_MODEL_CAPS=effort,xhigh_effort,max_effort: what goes into the request (output_config.effort,
    thinking)? And with CC_FREE_MODEL_CAPS=none?
Q25 apply_flag_settings {effortLevel: max | low | null} on a running engine: answer, and the next request's effort.
    A level the model does not declare (max without max_effort)?
Q26 an answer that starts with a thinking block (made-up signature): stream-json events, the transcript, and what the
    NEXT request carries back.
Q27 an answer whose "model" differs from the engine's model name: message.model in stream-json and in the transcript.
Q28 what initialize / system:init say about effort or the model.
Results: g0\\results\\g7_effort.json"""
import json
import os
import shutil
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")   # the engine upgrade check: one folder per version
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
from harness import RUN, Engine  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "g7_effort.json")
TOKEN = "probe-local-token"


class Capture:
    """A fake Anthropic endpoint. A request whose last user text contains THINK gets a thinking block first; MODEL=<x>
    makes the answer say it came from model x."""

    def __init__(self):
        self.reqs, self.lock = [], threading.Lock()
        owner = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self._send(200, {"data": [], "has_more": False})

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path.split("?")[0]
                if path.endswith("count_tokens"):
                    return self._send(200, {"input_tokens": 10})
                with owner.lock:
                    owner.reqs.append({"path": path, "body": body, "headers": {k.lower(): v for k, v in self.headers.items()
                                                                               if k.lower() in ("anthropic-beta", "anthropic-version")}})
                last = ""
                for m in reversed(body.get("messages") or []):
                    if m.get("role") == "user":
                        c = m.get("content")
                        last = c if isinstance(c, str) else " ".join(b.get("text", "") for b in c if isinstance(b, dict))
                        break
                think = "THINK" in last and bool(body.get("tools"))
                model = body.get("model")
                if "MODEL=" in last and body.get("tools"):
                    model = last.split("MODEL=", 1)[1].split()[0]
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()

                def ev(t, d):
                    self.wfile.write(("event: %s\ndata: %s\n\n" % (t, json.dumps(d))).encode())
                    self.wfile.flush()

                ev("message_start", {"type": "message_start", "message": {"id": "msg_" + uuid.uuid4().hex[:20], "type": "message",
                    "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 5, "output_tokens": 0}}})
                i = 0
                if think:
                    ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                    ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Let me think about "}})
                    ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "this carefully."}})
                    ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "cc-free-made-up"}})
                    ev("content_block_stop", {"type": "content_block_stop", "index": 0})
                    i = 1
                ev("content_block_start", {"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
                ev("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": "probe-ok"}})
                ev("content_block_stop", {"type": "content_block_stop", "index": i})
                ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                     "usage": {"output_tokens": 3}})
                ev("message_stop", {"type": "message_stop"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def main_reqs(self, start=0):
        with self.lock:
            return [r for r in self.reqs[start:] if r["body"].get("tools")]

    def count(self):
        with self.lock:
            return len(self.reqs)


class MiniStack:
    def __init__(self, cap, tag):
        self.tag = "%s-%d-%s" % (tag, os.getpid(), uuid.uuid4().hex[:4])
        self.cfg_dir = os.path.join(RUN, "cfg-" + self.tag)
        self.home = os.path.join(RUN, "home-" + self.tag)
        self.work = os.path.join(RUN, "work-" + self.tag)
        for d in (self.cfg_dir, self.home, self.work):
            os.makedirs(d, exist_ok=True)
        self.env_file = os.path.join(self.cfg_dir, "endpoint.env")
        with open(self.env_file, "w", encoding="utf-8") as f:
            f.write("BASE_URL=http://127.0.0.1:%d\nAUTH_TOKEN=%s\nMODEL=mock-a\nALLOWED_HOSTS=127.0.0.1\n" % (cap.port, TOKEN))
        with open(os.path.join(self.cfg_dir, "profiles.json"), "w", encoding="utf-8") as f:
            json.dump({"default": "glm", "profiles": {"glm": {"name": "GLM", "model": "x"}, "normal": {"name": "N", "model": "y"}}}, f)
        self.engines = []

    def engine(self, *args, **kw):
        e = Engine(self, args=args, **kw)
        self.engines.append(e)
        return e

    def stop(self):
        for e in self.engines:
            try:
                e.close()
            except Exception:
                pass


def efforts(reqs):
    return [{"output_config": r["body"].get("output_config"), "thinking": r["body"].get("thinking"),
             "max_tokens": r["body"].get("max_tokens"), "beta": r["headers"].get("anthropic-beta")} for r in reqs]


def turn(eng, text, timeout=90):
    m = eng.mark()
    eng.user(text)
    _, res = eng.wait_for(lambda e: e.get("type") == "result", timeout, m)
    return m, res


def transcript_rows(stack, sid):
    for d, _, files in os.walk(os.path.join(stack.home, "projects")):
        for fn in files:
            if fn == sid + ".jsonl":
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    return [json.loads(x) for x in f if x.strip()]
    return []


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    cap = Capture()
    res = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    stacks = []
    try:
        # ---- Q24/Q25/Q28: caps declared
        st = MiniStack(cap, "g7a")
        stacks.append(st)
        sid = str(uuid.uuid4())
        eng = st.engine("--session-id", sid, "--effort", "high",
                        extra_env={"CC_FREE_PROFILE": "glm", "CC_FREE_MODEL_CAPS": "effort,xhigh_effort,max_effort"})
        init = eng.init()
        resp = (init or {}).get("response") or {}
        res["q28_initialize_keys"] = sorted(resp)
        res["q28_initialize_models"] = resp.get("models")
        res["q28_initialize_effortish"] = {k: v for k, v in resp.items() if "effort" in k.lower() or "model" in k.lower() or "ultra" in k.lower()}
        sysinit = next((e for e in eng.events if e.get("type") == "system" and e.get("subtype") == "init"), None)
        n0 = cap.count()
        turn(eng, "hello one")
        sysinit = sysinit or next((e for e in eng.events if e.get("type") == "system" and e.get("subtype") == "init"), None)
        res["q28_system_init"] = {k: v for k, v in (sysinit or {}).items() if k not in ("tools", "slash_commands", "skills", "plugins", "agents", "mcp_servers")}
        res["q24_caps_high"] = efforts(cap.main_reqs(n0))
        res["q24_all_requests_effort"] = [(r["body"].get("model"), (r["body"].get("output_config") or {}).get("effort"), bool(r["body"].get("tools")))
                                          for r in cap.reqs[n0:]]
        for lvl in ("max", "low", "xhigh", None, "bogus"):
            try:
                ans = eng.control("apply_flag_settings", settings={"effortLevel": lvl})
            except Exception as e:
                ans = "error: %s" % e
            n1 = cap.count()
            turn(eng, "after %s" % lvl)
            res["q25_apply_%s" % lvl] = {"answer": ans, "next": efforts(cap.main_reqs(n1))}
        # ---- Q26 thinking block, Q27 other model name
        n2 = cap.count()
        m, r = turn(eng, "please THINK")
        evs = eng.events_from(m)
        res["q26_events"] = [{"type": e.get("type"), "sub": e.get("subtype") or (e.get("event") or {}).get("type"),
                              "block": ((e.get("event") or {}).get("content_block") or {}).get("type"),
                              "delta": ((e.get("event") or {}).get("delta") or {}).get("type"),
                              "content": [b.get("type") for b in (e.get("message") or {}).get("content") or []] if e.get("type") == "assistant" else None}
                             for e in evs if e.get("type") in ("assistant", "stream_event")]
        res["q26_assistant"] = [e.get("message") for e in evs if e.get("type") == "assistant"]
        n3 = cap.count()
        turn(eng, "next after thinking")
        nxt = cap.main_reqs(n3)
        res["q26_next_request_assistant_blocks"] = [[(b.get("type"), b.get("signature"), (b.get("thinking") or "")[:40]) if isinstance(b, dict) else b
                                                     for b in (m_.get("content") if isinstance(m_.get("content"), list) else [m_.get("content")])]
                                                    for m_ in (nxt[0]["body"]["messages"] if nxt else []) if m_.get("role") == "assistant"]
        m, r = turn(eng, "who answers MODEL=glm-vision")
        res["q27_assistant_model"] = [(e.get("message") or {}).get("model") for e in eng.events_from(m) if e.get("type") == "assistant"]
        res["q27_result"] = {k: r.get(k) for k in ("modelUsage", "usage", "model")} if r else None
        rows = transcript_rows(st, sid)
        res["q26_q27_transcript"] = [(x.get("type"), (x.get("message") or {}).get("model"),
                                      [b.get("type") for b in ((x.get("message") or {}).get("content") or []) if isinstance(b, dict)]
                                      if isinstance((x.get("message") or {}).get("content"), list) else "str")
                                     for x in rows if x.get("type") == "assistant"]
        eng.close()

        # ---- Q24b caps = none
        st2 = MiniStack(cap, "g7b")
        stacks.append(st2)
        eng2 = st2.engine("--session-id", str(uuid.uuid4()), "--effort", "high",
                          extra_env={"CC_FREE_PROFILE": "normal", "CC_FREE_MODEL_CAPS": "none"})
        eng2.init()
        n4 = cap.count()
        turn(eng2, "hello none")
        res["q24_caps_none_high"] = efforts(cap.main_reqs(n4))
        try:
            ans = eng2.control("apply_flag_settings", settings={"effortLevel": "max"})
        except Exception as e:
            ans = "error: %s" % e
        n5 = cap.count()
        turn(eng2, "after max on none")
        res["q25_none_apply_max"] = {"answer": ans, "next": efforts(cap.main_reqs(n5))}
        eng2.close()

        # ---- Q24c caps without max_effort, --effort max
        st3 = MiniStack(cap, "g7c")
        stacks.append(st3)
        eng3 = st3.engine("--session-id", str(uuid.uuid4()), "--effort", "max",
                          extra_env={"CC_FREE_PROFILE": "glm", "CC_FREE_MODEL_CAPS": "effort"})
        eng3.init()
        n6 = cap.count()
        turn(eng3, "hello effort-only max")
        res["q24_caps_effort_only_max"] = efforts(cap.main_reqs(n6))
        res["q24_caps_effort_only_stderr"] = eng3.stderr[-5:]
        eng3.close()
    except Exception:
        res["error"] = traceback.format_exc()
    finally:
        for s in stacks:
            s.stop()
        cap.httpd.shutdown()
        res["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1, default=str)
        for s in stacks:
            for d in (s.cfg_dir, s.home, s.work):
                shutil.rmtree(d, ignore_errors=True)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str)[:12000])


if __name__ == "__main__":
    main()
