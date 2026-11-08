#!/usr/bin/env python3
"""fake_stdio_mcp.py - a tiny stdio MCP server for probes (G9): newline-delimited JSON-RPC on stdin / stdout.

Tools: whoami (its pid), picture (an image result: a WxH PNG), echo. Its initialize answer carries `instructions` with a
marker. Every message it gets is appended to --log (JSON lines), and it writes its pid to --log + ".pid"."""
import argparse
import base64
import io
import json
import os
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--log", required=True)
ap.add_argument("--w", type=int, default=1600)
ap.add_argument("--h", type=int, default=900)
A = ap.parse_args()


def log(obj):
    with open(A.log, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def png(w, h):
    from PIL import Image
    im = Image.new("RGB", (w, h), (30, 120, 200))
    b = io.BytesIO()
    im.save(b, "PNG")
    return base64.b64encode(b.getvalue()).decode()


TOOLS = [
    {"name": "whoami", "description": "Returns the server pid.", "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "picture", "description": "Returns a picture.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "echo", "description": "Echo text.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
]


def answer(mid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": mid}
    if error:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    with open(A.log + ".pid", "w") as f:
        f.write(str(os.getpid()))
    log({"t": time.time(), "event": "start", "pid": os.getpid(), "argv": sys.argv[1:], "cwd": os.getcwd()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except ValueError:
            log({"bad": line[:200]})
            continue
        log({"t": time.time(), "in": m})
        meth, mid = m.get("method"), m.get("id")
        if mid is None:
            continue
        if meth == "initialize":
            answer(mid, {"protocolVersion": (m.get("params") or {}).get("protocolVersion") or "2025-06-18",
                         "capabilities": {"tools": {}}, "serverInfo": {"name": "probe", "version": "1"},
                         "instructions": "PROBE-INSTRUCTIONS-MARKER: always take a screenshot first."})
        elif meth == "tools/list":
            answer(mid, {"tools": TOOLS})
        elif meth == "tools/call":
            name = (m.get("params") or {}).get("name")
            args = (m.get("params") or {}).get("arguments") or {}
            if name == "whoami":
                answer(mid, {"content": [{"type": "text", "text": "pid=%d" % os.getpid()}]})
            elif name == "picture":
                answer(mid, {"content": [{"type": "text", "text": "a %dx%d picture" % (A.w, A.h)},
                                         {"type": "image", "data": png(A.w, A.h), "mimeType": "image/png"}]})
            elif name == "echo":
                answer(mid, {"content": [{"type": "text", "text": "echo: " + str(args.get("text"))}]})
            else:
                answer(mid, {"content": [{"type": "text", "text": "no such tool"}], "isError": True})
        elif meth == "ping":
            answer(mid, {})
        else:
            answer(mid, error={"code": -32601, "message": "method not found"})
    log({"t": time.time(), "event": "stdin closed"})


if __name__ == "__main__":
    main()
