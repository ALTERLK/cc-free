#!/usr/bin/env python3
"""probe.py - zero-dependency capability probe for an LLM endpoint (stdlib only, Python 3.8+).

Answers one question before you commit to an agent stack: does this endpoint + model
survive a real tool-calling loop?  Tests, per API format:

  basic         one non-streaming completion (connectivity + auth)
  stream        a streamed completion
  tool          tool call -> tool result -> final answer (non-streaming)
  stream_tool   the same, streamed (what Claude Code does; most gateways break here)
  parallel      two tool calls requested in one turn (streamed)
  reasoning     informational: does the endpoint return thinking / reasoning content?

Formats: "anthropic" (POST {BASE_URL}/v1/messages, Bearer token like Claude Code with ANTHROPIC_AUTH_TOKEN)
         "openai"    (POST {OPENAI_BASE_URL}/chat/completions)

Config comes from endpoint.env next to this file (same file the launcher uses).  The key is read from there,
never printed, and redacted from any error text.  A run costs a few small requests (cents).

  python probe.py                      # both formats, whatever is configured
  python probe.py --format anthropic
  python probe.py --env other.env --timeout 120
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

UA = "cc-free-probe/0.1"
SECRETS = []
SECRET_CODE = "alpha-7731"


def red(s):
    s = str(s)
    for x in SECRETS:
        if x and len(x) >= 4:
            s = s.replace(x, "***")
    return s


class ProbeError(Exception):
    pass


def load_env(path):
    cfg = {}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            t = line.strip()
            if not t or t.startswith("#") or "=" not in t:
                continue
            k, v = t.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


class Http:
    def __init__(self, url, headers, timeout):
        self.url, self.headers, self.timeout = url, headers, timeout

    def post(self, body, stream=False):
        req = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"),
                                     headers=self.headers, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            raise ProbeError("HTTP %d: %s" % (e.code, red(e.read().decode("utf-8", "replace")[:400])))
        except Exception as e:  # DNS, TLS, timeout, proxy ...
            raise ProbeError("%s: %s" % (type(e).__name__, red(e)))
        if stream:
            return resp
        raw = resp.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except ValueError:
            raise ProbeError("200 but body is not JSON (wrong URL?): %s" % red(raw[:200].replace("\n", " ")))


def sse_events(resp):
    ev, data = None, []
    for raw in resp:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line == "":
            if data:
                yield ev, "\n".join(data)
            ev, data = None, []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield ev, "\n".join(data)


class Result:
    def __init__(self):
        self.text = ""
        self.calls = []      # {"id","name","args"(dict|None),"raw"(str)}
        self.thinking = False
        self.stop = None
        self.events = 0
        self.ttft = None
        self.finished = False
        self.quirks = []
        self.usage = None

    def add_call(self, cid, name, args):
        if isinstance(args, dict):
            raw, parsed = json.dumps(args), args
        else:
            raw = args if args else "{}"
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    parsed = None
            except ValueError:
                parsed = None
        self.calls.append({"id": cid or ("call_%d" % len(self.calls)), "name": name, "args": parsed, "raw": raw})


READ_FILE_DESC = "Read a text file and return its content."
READ_FILE_SCHEMA = {"type": "object", "properties": {"path": {"type": "string", "description": "file path"}},
                    "required": ["path"]}


class AnthropicBackend:
    kind = "anthropic"

    def __init__(self, base, token, model, timeout, x_api_key=False):
        h = {"content-type": "application/json", "anthropic-version": "2023-06-01", "user-agent": UA}
        h["x-api-key" if x_api_key else "authorization"] = token if x_api_key else "Bearer " + token
        self.http = Http(base.rstrip("/") + "/v1/messages", h, timeout)
        self.model = model
        self.tools = [{"name": "read_file", "description": READ_FILE_DESC, "input_schema": READ_FILE_SCHEMA}]

    def chat(self, messages, tools=False, stream=False, max_tokens=500):
        body = {"model": self.model, "max_tokens": max_tokens, "messages": messages}
        if tools:
            body["tools"] = self.tools
        r, t0 = Result(), time.time()
        if not stream:
            j = self.http.post(body)
            if j.get("type") == "error" or ("content" not in j and "error" in j):
                raise ProbeError(red(json.dumps(j.get("error", j))[:300]))
            for b in j.get("content") or []:
                t = b.get("type")
                if t == "text":
                    r.text += b.get("text", "")
                elif t == "tool_use":
                    r.add_call(b.get("id"), b.get("name"), b.get("input"))
                elif t in ("thinking", "redacted_thinking"):
                    r.thinking = True
            r.stop, r.usage, r.finished = j.get("stop_reason"), j.get("usage"), True
            return r
        body["stream"] = True
        blocks = {}
        for ev, data in sse_events(self.http.post(body, stream=True)):
            r.events += 1
            if r.ttft is None:
                r.ttft = round(time.time() - t0, 2)
            try:
                d = json.loads(data)
            except ValueError:
                r.quirks.append("non-JSON SSE data")
                continue
            t = d.get("type") or ev
            if t == "error":
                raise ProbeError(red(json.dumps(d.get("error", d))[:300]))
            if t == "content_block_start":
                cb = d.get("content_block") or {}
                blocks[d.get("index")] = {"type": cb.get("type"), "id": cb.get("id"), "name": cb.get("name"), "buf": ""}
                if cb.get("type") in ("thinking", "redacted_thinking"):
                    r.thinking = True
            elif t == "content_block_delta":
                dl, dt = d.get("delta") or {}, (d.get("delta") or {}).get("type")
                if dt == "text_delta":
                    r.text += dl.get("text", "")
                elif dt == "input_json_delta":
                    b = blocks.get(d.get("index"))
                    if b is None:
                        r.quirks.append("input_json_delta without content_block_start")
                    else:
                        b["buf"] += dl.get("partial_json", "")
                elif dt in ("thinking_delta", "signature_delta"):
                    r.thinking = True
            elif t == "message_delta":
                r.stop = (d.get("delta") or {}).get("stop_reason") or r.stop
                r.usage = d.get("usage") or r.usage
            elif t == "message_stop":
                r.finished = True
        for idx in sorted(k for k in blocks if k is not None):
            b = blocks[idx]
            if b["type"] == "tool_use":
                r.add_call(b["id"], b["name"], b["buf"])
        if not r.finished:
            r.quirks.append("stream ended without message_stop")
        return r

    def assistant_msg(self, r):
        content = [{"type": "text", "text": r.text}] if r.text.strip() else []
        content += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"] or {}} for c in r.calls]
        return {"role": "assistant", "content": content}

    def tool_msgs(self, r, outputs):
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c["id"], "content": o} for c, o in zip(r.calls, outputs)]}]


class OpenAIBackend:
    kind = "openai"

    def __init__(self, base, token, model, timeout):
        h = {"content-type": "application/json", "authorization": "Bearer " + token, "user-agent": UA}
        self.http = Http(base.rstrip("/") + "/chat/completions", h, timeout)
        self.model = model
        self.tools = [{"type": "function", "function": {"name": "read_file", "description": READ_FILE_DESC,
                                                         "parameters": READ_FILE_SCHEMA}}]

    def chat(self, messages, tools=False, stream=False, max_tokens=500):
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens}
        if tools:
            body["tools"] = self.tools
        r, t0 = Result(), time.time()
        if not stream:
            j = self.http.post(body)
            if "error" in j and "choices" not in j:
                raise ProbeError(red(json.dumps(j["error"])[:300]))
            ch = (j.get("choices") or [{}])[0]
            m = ch.get("message") or {}
            r.text = m.get("content") or ""
            if m.get("reasoning_content") or m.get("reasoning") or "<think>" in r.text:
                r.thinking = True
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                r.add_call(tc.get("id"), fn.get("name"), fn.get("arguments") or "{}")
            r.stop, r.usage, r.finished = ch.get("finish_reason"), j.get("usage"), True
            return r
        body["stream"] = True
        acc, last = {}, None
        for ev, data in sse_events(self.http.post(body, stream=True)):
            if data.strip() == "[DONE]":
                r.finished = True
                break
            r.events += 1
            if r.ttft is None:
                r.ttft = round(time.time() - t0, 2)
            try:
                d = json.loads(data)
            except ValueError:
                r.quirks.append("non-JSON SSE data")
                continue
            if "error" in d and "choices" not in d:
                raise ProbeError(red(json.dumps(d["error"])[:300]))
            r.usage = d.get("usage") or r.usage
            chs = d.get("choices") or []
            if not chs:
                continue
            ch = chs[0]
            dl = ch.get("delta") or {}
            r.text += dl.get("content") or ""
            if dl.get("reasoning_content") or dl.get("reasoning"):
                r.thinking = True
            for tc in dl.get("tool_calls") or []:
                idx = tc.get("index")
                if idx is None:
                    if "tool_call chunk without index" not in r.quirks:
                        r.quirks.append("tool_call chunk without index")
                    idx = len(acc) if (tc.get("id") or last is None) else last
                last = idx
                a = acc.setdefault(idx, {"id": None, "name": "", "buf": ""})
                a["id"] = a["id"] or tc.get("id")
                fn = tc.get("function") or {}
                if fn.get("name") and not a["name"]:
                    a["name"] = fn["name"]
                a["buf"] += fn.get("arguments") or ""
            if ch.get("finish_reason"):
                r.stop = ch["finish_reason"]
        for idx in sorted(acc):
            r.add_call(acc[idx]["id"], acc[idx]["name"], acc[idx]["buf"])
        if not r.finished:
            r.quirks.append("stream ended without [DONE]")
        if "<think>" in r.text:
            r.thinking = True
        return r

    def assistant_msg(self, r):
        return {"role": "assistant", "content": r.text or None,
                "tool_calls": [{"id": c["id"], "type": "function",
                                "function": {"name": c["name"], "arguments": c["raw"]}} for c in r.calls]}

    def tool_msgs(self, r, outputs):
        return [{"role": "tool", "tool_call_id": c["id"], "content": o} for c, o in zip(r.calls, outputs)]


def user(text):
    return {"role": "user", "content": text}


def check_calls(r, want):
    """Return (ok, problem) for the tool calls in r."""
    if len(r.calls) < want:
        return False, "expected %d tool call(s), got %d (model answered in text: %r)" % (want, len(r.calls), r.text[:80])
    for c in r.calls:
        if c["name"] != "read_file":
            return False, "unknown tool name %r" % c["name"]
        if c["args"] is None:
            return False, "tool arguments are not valid JSON: %r" % red(c["raw"][:80])
        if not isinstance(c["args"].get("path"), str):
            return False, "tool arguments miss required string 'path': %r" % red(c["raw"][:80])
    return True, ""


def run_one(name, fn):
    t0 = time.time()
    try:
        status, detail = fn()
    except ProbeError as e:
        status, detail = "FAIL", str(e)
    except Exception as e:
        status, detail = "FAIL", "%s: %s" % (type(e).__name__, red(e))
    return {"name": name, "status": status, "detail": detail, "secs": round(time.time() - t0, 1)}


def suite(b):
    seen = {"thinking": False, "tokens": 0}

    def note(r):
        seen["thinking"] = seen["thinking"] or r.thinking
        u = r.usage or {}
        for k in ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens"):
            if isinstance(u.get(k), int):
                seen["tokens"] += u[k]

    def basic():
        r = b.chat([user("Reply with exactly one word: pong")])
        note(r)
        if r.text.strip():
            return "PASS", "reply=%r stop=%s" % (r.text.strip()[:30], r.stop)
        return "WARN", "empty text (thinking=%s stop=%s) - reasoning may be eating max_tokens" % (r.thinking, r.stop)

    def stream():
        r = b.chat([user("Count from 1 to 5, separated by spaces.")], stream=True)
        note(r)
        if not r.text.strip():
            return "FAIL", "stream produced no text (events=%d)" % r.events
        q = "; ".join(r.quirks)
        return ("WARN" if q else "PASS"), "events=%d ttft=%ss%s" % (r.events, r.ttft, (" quirks: " + q) if q else "")

    def tool_loop(stream_mode):
        msgs = [user("Use the read_file tool to read notes.txt, then tell me the secret code inside it.")]
        r1 = b.chat(msgs, tools=True, stream=stream_mode)
        note(r1)
        ok, why = check_calls(r1, 1)
        if not ok:
            return "FAIL", why
        msgs += [b.assistant_msg(r1)] + b.tool_msgs(r1, ["The secret code is %s." % SECRET_CODE] * len(r1.calls))
        r2 = b.chat(msgs, tools=True, stream=stream_mode)
        note(r2)
        q = "; ".join(r1.quirks + r2.quirks)
        if SECRET_CODE not in r2.text:
            return "FAIL", "tool result was not used in the final answer: %r" % r2.text[:80]
        return ("WARN" if q else "PASS"), "round trip ok%s" % ((" quirks: " + q) if q else "")

    def parallel():
        r = b.chat([user("Read a.txt and b.txt. Request BOTH reads in the same turn, as two separate read_file tool calls.")],
                   tools=True, stream=True)
        note(r)
        ok, why = check_calls(r, 1)
        if not ok:
            return "FAIL", why
        q = "; ".join(r.quirks)
        if len(r.calls) >= 2:
            ids = set(c["id"] for c in r.calls)
            if len(ids) < len(r.calls):
                return "FAIL", "parallel calls share the same id (chunk merging bug)"
            return ("WARN" if q else "PASS"), "%d calls in one turn%s" % (len(r.calls), (" quirks: " + q) if q else "")
        return "WARN", "only 1 call (serial tool use: works, slower)"

    tests = [run_one("basic", basic), run_one("stream", stream),
             run_one("tool", lambda: tool_loop(False)), run_one("stream_tool", lambda: tool_loop(True)),
             run_one("parallel", parallel)]
    tests.append({"name": "reasoning", "status": "INFO",
                  "detail": "thinking/reasoning content %s" % ("seen" if seen["thinking"] else "not seen"), "secs": 0})
    return tests, seen["tokens"]


def verdict(kind, tests):
    st = dict((t["name"], t["status"]) for t in tests)
    core = ["basic", "stream", "tool", "stream_tool"]
    bad = [n for n in core if st.get(n) == "FAIL"]
    if not bad:
        if all(st.get(n) == "PASS" for n in core):
            return "READY: tool loop and streaming work on this endpoint."
        return "USABLE WITH CAVEATS: see WARN lines."
    hints = []
    if st.get("basic") == "FAIL":
        hints.append("cannot even complete a basic request - check URL / key / model name")
    if st.get("tool") == "FAIL" and st.get("stream_tool") == "FAIL" and st.get("basic") != "FAIL":
        hints.append("native tool calling does not work with this model/endpoint")
    if st.get("stream_tool") == "FAIL" and st.get("tool") != "FAIL":
        hints.append("tool calls work only without streaming - Claude Code always streams, so it likely breaks here"
                     + (" (keelson: set KEELSON_OPENAI_STREAM=0)" if kind == "openai" else ""))
    return "NOT READY: failing " + ", ".join(bad) + ((" -> " + "; ".join(hints)) if hints else "")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Probe an LLM endpoint for agent-grade tool calling.")
    ap.add_argument("--env", default=os.path.join(here, "endpoint.env"))
    ap.add_argument("--format", choices=["anthropic", "openai", "both"], default="both")
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--x-api-key", action="store_true", help="send the Anthropic key as x-api-key instead of Bearer")
    ap.add_argument("--no-save", action="store_true")
    a = ap.parse_args()
    try:
        cfg = load_env(a.env)
    except OSError as e:
        print("cannot read %s: %s" % (a.env, e))
        return 2
    SECRETS.extend([cfg.get("AUTH_TOKEN", ""), cfg.get("OPENAI_API_KEY", "")])
    plans = []
    if a.format in ("anthropic", "both"):
        if cfg.get("BASE_URL") and cfg.get("AUTH_TOKEN") and cfg.get("MODEL"):
            plans.append(AnthropicBackend(cfg["BASE_URL"], cfg["AUTH_TOKEN"], cfg["MODEL"], a.timeout, a.x_api_key))
        else:
            print("[anthropic] SKIP - BASE_URL / AUTH_TOKEN / MODEL not all set")
    if a.format in ("openai", "both"):
        key = cfg.get("OPENAI_API_KEY") or cfg.get("AUTH_TOKEN", "")
        if cfg.get("OPENAI_BASE_URL") and key and cfg.get("OPENAI_MODEL"):
            SECRETS.append(key)
            plans.append(OpenAIBackend(cfg["OPENAI_BASE_URL"], key, cfg["OPENAI_MODEL"], a.timeout))
        else:
            print("[openai]    SKIP - OPENAI_BASE_URL / key / OPENAI_MODEL not all set")
    if not plans:
        print("nothing to probe - fill endpoint.env first")
        return 2
    out = {"when": datetime.datetime.now().isoformat(timespec="seconds"), "results": {}}
    for b in plans:
        host = b.http.url.split("/")[2]
        print("\n== %s format  host=%s  model=%s ==" % (b.kind, host, b.model))
        tests, tokens = suite(b)
        for t in tests:
            print("  %-12s %-5s %5.1fs  %s" % (t["name"], t["status"], t["secs"], t["detail"]))
        v = verdict(b.kind, tests)
        print("  -> " + v + ("   (~%d tokens used)" % tokens if tokens else ""))
        out["results"][b.kind] = {"host": host, "model": b.model, "tests": tests, "verdict": v, "tokens": tokens}
    if not a.no_save:
        d = os.path.join(here, "probe-results")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "probe-%s.json" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, ensure_ascii=False)
        print("\nsaved: " + p + "  (contains no key)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
