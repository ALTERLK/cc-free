#!/usr/bin/env python3
"""fake_upstream.py - a scripted OpenAI-compatible chat/completions server for OFFLINE tests (stdlib only).

It listens on 127.0.0.1 only and never opens an outbound connection. It plays a "model" whose behaviour is chosen
by a directive written inside the user's message, so the real Claude Code engine + the real gateway can be driven
deterministically, for free, without any API key:

    [[seq: STEP ;; STEP ;; ...]]        one STEP per model round of the current turn, then a final text
    STEP   := ACTION ( &&& ACTION )*    several ACTIONs in one STEP = parallel tool calls in one response
    ACTION := bash:<command> | read:<path> | write:<path>|<content> | edit:<path>|<old>|<new>
              | glob:<pattern> | grep:<pattern> | tool:<Name>|<json args> | say:<text> | slow:<n tokens> | fail:<http status>
              | think:<text> (reasoning_content, DeepSeek style) | thinkr:<text> (reasoning, OpenRouter style)
    [[bash:ls]]  is shorthand for a one-step sequence.   Write <NL> for a newline inside a command/content.

Directives are only honoured when the request carries tools (the engine's main loop); background calls
(titles, summaries) get a plain reply. The active script is the one in the LAST user message that has a directive, so
always put a directive in follow-up prompts after an interrupted/denied turn (e.g. [[say: ok]]). Without a directive the
answer is "mock-ok upstream=<name> model=<m> msgs=<n>".
Every request is recorded in FakeUpstream.requests (and served at GET /_log) so tests can assert on what arrived
(G7 adds: images per message, reasoning_effort, the text of tool messages). GET /models serves FakeUpstream.catalog.
"""
import argparse
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIRECTIVE = re.compile(r"\[\[(.*?)\]\]", re.S)
TOOLS = {  # action -> (tool name, builder of the arguments)
    "bash": ("Bash", lambda a: {"command": a[0], "description": "scripted command"}),
    "read": ("Read", lambda a: {"file_path": a[0]}),
    "write": ("Write", lambda a: {"file_path": a[0], "content": a[1] if len(a) > 1 else ""}),
    "edit": ("Edit", lambda a: {"file_path": a[0], "old_string": a[1], "new_string": a[2]}),
    "glob": ("Glob", lambda a: {"pattern": a[0]}),
    "grep": ("Grep", lambda a: {"pattern": a[0]}),
}


def _text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))


def parse_steps(body):
    body = body.strip()
    if body.lower().startswith("seq:"):
        body = body[4:]
    steps = []
    for raw in body.split(";;"):
        actions = []
        for act in raw.split("&&&"):
            name, _, rest = act.strip().partition(":")      # first colon only, so "E:\\path" survives
            name = name.strip().lower()
            if not name:
                continue
            parts = rest.split("|") if name in ("write", "edit") else [rest]
            actions.append((name, [p.strip().replace("<NL>", "\n") for p in parts]))
        if actions:
            steps.append(actions)
    return steps


class FakeUpstream:
    def __init__(self, port=0, name="fake", expect_key=None, token_delay=0.25, catalog=None, catalog_needs_key=False):
        self.name, self.expect_key, self.token_delay = name, expect_key, token_delay
        self.catalog, self.catalog_needs_key = catalog, catalog_needs_key
        self.native = False                  # DESIGN 9s: also answer Anthropic's /messages (a native provider)
        self.reject_reasoning = False        # DESIGN 9s: answer 400 when reasoning is sent back (a provider that does not take it)
        self.requests, self.lock = [], threading.Lock()
        owner = self

        class H(_Handler):
            pass

        H.owner = owner
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base_url = "http://127.0.0.1:%d/v1" % self.port
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def reset(self):
        with self.lock:
            self.requests.clear()

    def main_requests(self):
        """Requests that look like the engine's main loop (they carry tools)."""
        with self.lock:
            return [r for r in self.requests if r.get("tools")]

    # ---- planning the reply -------------------------------------------------------------------------------
    def plan(self, body):
        msgs = body.get("messages") or []
        model = body.get("model")
        default = "mock-ok upstream=%s model=%s msgs=%d" % (self.name, model, len(msgs))
        # The active script is the one in the LAST user message that carries a directive (the engine also injects
        # reminder/environment text as extra messages, so "the last user message" is not reliable). It is spent once a
        # plain assistant answer follows it; tool rounds taken so far = assistant messages with tool_calls after it.
        idx = next((i for i in range(len(msgs) - 1, -1, -1)
                    if msgs[i].get("role") == "user" and DIRECTIVE.search(_text(msgs[i].get("content")))), None)
        if idx is None or not body.get("tools"):
            return {"kind": "text", "text": default, "step": None}
        after = msgs[idx + 1:]
        if any(x.get("role") == "assistant" and not x.get("tool_calls") for x in after):
            return {"kind": "text", "text": default, "step": None}
        rounds = sum(1 for x in after if x.get("role") == "assistant" and x.get("tool_calls"))
        last_tool = next((x for x in reversed(after) if x.get("role") == "tool"), None)
        m = DIRECTIVE.search(_text(msgs[idx].get("content")))
        steps = parse_steps(m.group(1))
        if rounds >= len(steps):
            snippet = _text(last_tool.get("content")).strip().replace("\n", " ")[:80] if last_tool else ""
            return {"kind": "text", "text": "mock-done rounds=%d last=%s" % (rounds, snippet), "step": rounds}
        actions = steps[rounds]
        calls, text, slow, fail, think = [], "", 0, None, None
        for name, args in actions:
            if name == "tool":                                   # tool:<Name>|<json arguments>
                tname, _, js = args[0].partition("|")
                try:
                    calls.append({"id": "call_" + uuid.uuid4().hex[:20], "name": tname.strip(), "args": json.loads(js or "{}")})
                except ValueError:
                    text += "mock: bad tool json; "
            elif name in TOOLS:
                tool, build = TOOLS[name]
                try:
                    calls.append({"id": "call_" + uuid.uuid4().hex[:20], "name": tool, "args": build(args)})
                except IndexError:
                    text += "mock: bad %s action; " % name
            elif name == "say":
                text += args[0]
            elif name == "slow":
                slow = int(args[0] or 20)
            elif name == "fail":
                fail = int(args[0] or 500)
            elif name in ("think", "thinkr"):
                think = ("reasoning_content" if name == "think" else "reasoning", args[0])
        if fail:
            return {"kind": "fail", "status": fail, "step": rounds}
        if slow:
            return {"kind": "slow", "n": slow, "step": rounds}
        if calls:
            return {"kind": "tools", "calls": calls, "text": text, "step": rounds, "think": think}
        return {"kind": "text", "text": text or default, "step": rounds, "think": think}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    owner = None

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        o = self.owner
        path = self.path.split("?")[0].rstrip("/")
        if path == "/_log":
            with o.lock:
                return self._json(200, o.requests)
        if path.endswith("/models"):
            if o.catalog_needs_key and (not o.expect_key or self.headers.get("authorization") != "Bearer " + o.expect_key):
                return self._json(401, {"error": {"message": "bad key"}})
            return self._json(200, {"object": "list", "data": o.catalog if o.catalog is not None else [{"id": o.name, "object": "model"}]})
        self._json(200, {"status": "ok", "name": o.name})

    def _native(self, o, body):
        """DESIGN 9s: an Anthropic-format provider (/messages, x-api-key): records the request, answers one text block."""
        rec = {"t": time.time(), "native": True, "model": body.get("model"), "stream": bool(body.get("stream")),
               "key": self.headers.get("x-api-key"), "version": self.headers.get("anthropic-version"),
               "keys": sorted(body), "system": body.get("system"), "thinking": body.get("thinking"),
               "output_config": body.get("output_config"), "max_tokens": body.get("max_tokens"),
               "roles": [m.get("role") for m in body.get("messages") or []],
               "blocks": [[b.get("type") for b in m["content"]] if isinstance(m.get("content"), list) else ["str"]
                          for m in body.get("messages") or []],
               "texts": [_text(m.get("content")) for m in body.get("messages") or []],
               "tools": [t.get("name") for t in body.get("tools") or []]}
        with o.lock:
            o.requests.append(rec)
        if o.expect_key and rec["key"] != o.expect_key:
            return self._json(401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}})
        msg = {"id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model"),
               "content": [{"type": "thinking", "thinking": "native thought", "signature": "SIG-NATIVE"},
                           {"type": "text", "text": "native-ok"}],
               "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 11, "output_tokens": 3}}
        if not body.get("stream"):
            return self._json(200, msg)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        evs = [("message_start", {"type": "message_start", "message": dict(msg, content=[], usage={"input_tokens": 11, "output_tokens": 0})}),
               ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
               ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "native-ok"}}),
               ("content_block_stop", {"type": "content_block_stop", "index": 0}),
               ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}}),
               ("message_stop", {"type": "message_stop"})]
        for ev, d in evs:
            self.wfile.write(("event: %s\ndata: %s\n\n" % (ev, json.dumps(d))).encode("utf-8"))
        self.wfile.flush()

    def do_POST(self):
        o = self.owner
        n = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json(400, {"error": {"message": "bad json"}})
        if self.path.split("?")[0].rstrip("/").endswith("/messages") and o.native:
            return self._native(o, body)
        if not self.path.split("?")[0].rstrip("/").endswith("/chat/completions"):
            return self._json(404, {"error": {"message": "no route"}})
        auth = self.headers.get("authorization") or ""
        rec = {"t": time.time(), "model": body.get("model"), "stream": bool(body.get("stream")),
               "messages": len(body.get("messages") or []), "auth": auth,
               "roles": ",".join(m.get("role", "?")[0] for m in (body.get("messages") or [])),
               "shape": [(m.get("role"), bool(m.get("tool_calls")), _text(m.get("content"))[:90].replace("\n", " "))
                         for m in (body.get("messages") or [])][1:],      # [1:] skips the (huge) system prompt
               "tools": [t.get("function", {}).get("name") for t in body.get("tools") or []],
               "max_tokens": body.get("max_tokens"), "aborted": False,
               "reasoning_effort": body.get("reasoning_effort"),
               "response_format": body.get("response_format"),
               "images": [(m.get("role"), sum(1 for p in m["content"] if isinstance(p, dict) and p.get("type") == "image_url"))
                          for m in (body.get("messages") or []) if isinstance(m.get("content"), list)
                          and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])],
               "tool_texts": [_text(m.get("content")) for m in (body.get("messages") or []) if m.get("role") == "tool"],
               "assistant_keys": sorted({k for m in (body.get("messages") or []) if m.get("role") == "assistant" for k in m}),
               "reasoning_back": [[k, m[k]] for m in (body.get("messages") or []) if m.get("role") == "assistant"
                                  for k in ("reasoning_content", "reasoning") if k in m],
               "thinking": body.get("thinking"),
               "system": "\n".join(_text(m.get("content")) for m in (body.get("messages") or []) if m.get("role") == "system")}
        with o.lock:
            o.requests.append(rec)
        if o.expect_key and auth != "Bearer " + o.expect_key:
            rec["reply"] = "401"
            return self._json(401, {"error": {"message": "bad key"}})
        if o.reject_reasoning and rec["reasoning_back"]:
            rec["reply"] = "400"
            return self._json(400, {"error": {"message": "unknown field reasoning_content"}})
        plan = o.plan(body)
        rec["reply"], rec["step"] = plan["kind"], plan.get("step")
        last_user = next((m for m in reversed(body.get("messages") or []) if m.get("role") == "user"), None)
        rec["last_user"] = _text(last_user.get("content"))[:160] if last_user else ""
        rec["user_texts"] = [_text(m.get("content")) for m in (body.get("messages") or []) if m.get("role") == "user"]
        sysmsg = next((m for m in (body.get("messages") or []) if m.get("role") == "system"), None)
        sys_text = _text(sysmsg.get("content")) if sysmsg else ""
        rec["system_len"], rec["system_head"] = len(sys_text), sys_text[:160].replace("\n", " ")
        rec["system_text"] = sys_text[:30000]
        if plan["kind"] == "fail":
            return self._json(plan["status"], {"error": {"message": "scripted failure", "type": "scripted"}})
        usage = {"prompt_tokens": max(1, len(json.dumps(body.get("messages"))) // 4), "completion_tokens": 7}
        try:
            if not body.get("stream"):
                return self._json(200, self._whole(plan, body, usage))
            self._stream(plan, body, usage, rec)
        except (BrokenPipeError, ConnectionResetError, OSError):
            rec["aborted"] = True

    # ---- reply shapes -------------------------------------------------------------------------------------
    def _whole(self, plan, body, usage):
        msg = {"role": "assistant", "content": plan.get("text") or None}
        if plan.get("think"):
            msg[plan["think"][0]] = plan["think"][1]
        finish = "stop"
        if plan["kind"] == "tools":
            msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                  "function": {"name": c["name"], "arguments": json.dumps(c["args"])}} for c in plan["calls"]]
            finish = "tool_calls"
        elif plan["kind"] == "slow":
            msg["content"] = " ".join("tok%d" % i for i in range(plan["n"]))
        return {"id": "chatcmpl-" + uuid.uuid4().hex[:12], "object": "chat.completion", "created": int(time.time()),
                "model": body.get("model"), "choices": [{"index": 0, "message": msg, "finish_reason": finish}], "usage": usage}

    def _stream(self, plan, body, usage, rec):
        o = self.owner
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.end_headers()
        cid = "chatcmpl-" + uuid.uuid4().hex[:12]

        def chunk(delta, finish=None, extra=None):
            d = {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": body.get("model"),
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if extra:
                d.update(extra)
            self.wfile.write(("data: %s\n\n" % json.dumps(d)).encode("utf-8"))
            self.wfile.flush()

        chunk({"role": "assistant", "content": ""})
        if plan.get("think"):
            field, words = plan["think"]
            for i in range(0, len(words), 16):
                chunk({field: words[i:i + 16]})
        finish = "stop"
        if plan["kind"] == "slow":
            for i in range(plan["n"]):
                chunk({"content": "tok%d " % i})
                time.sleep(o.token_delay)
        else:
            text = plan.get("text") or ""
            for i in range(0, len(text), 24):                    # a few chunks, like a real stream
                chunk({"content": text[i:i + 24]})
            if plan["kind"] == "tools":
                finish = "tool_calls"
                for idx, c in enumerate(plan["calls"]):
                    chunk({"tool_calls": [{"index": idx, "id": c["id"], "type": "function",
                                           "function": {"name": c["name"], "arguments": ""}}]})
                    raw = json.dumps(c["args"])
                    for i in range(0, len(raw), 40):
                        chunk({"tool_calls": [{"index": idx, "function": {"arguments": raw[i:i + 40]}}]})
        chunk({}, finish)
        self.wfile.write(("data: %s\n\n" % json.dumps({"id": cid, "object": "chat.completion.chunk", "choices": [],
                                                      "usage": usage})).encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def main():
    ap = argparse.ArgumentParser(description="scripted OpenAI-compatible fake model (offline tests)")
    ap.add_argument("--port", type=int, default=4012)
    ap.add_argument("--name", default="fake")
    ap.add_argument("--expect-key", default=None)
    a = ap.parse_args()
    s = FakeUpstream(a.port, a.name, a.expect_key).start()
    print("fake upstream '%s' on %s (Ctrl+C to stop)" % (a.name, s.base_url))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        s.stop()


if __name__ == "__main__":
    main()
