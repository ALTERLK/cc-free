#!/usr/bin/env python3
"""Protocol spike: drive the cc-free Claude Code over stream-json and record every message shape (stdlib only).

Scenario: turn 1 asks for a Bash command (needs permission -> we DENY once, then ALLOW on retry if asked again),
turn 2 sends a follow-up message on the same stdin stream (multi-turn). Writes events.jsonl + shapes.json.
No credentials are involved: the gateway token lives only inside the launcher's process environment.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BAT = r"E:\cc-free\cc-free.bat"
CMD = ["cmd.exe", "/c", BAT, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
       "--include-partial-messages", "--replay-user-messages", "--permission-mode", "manual", "--permission-prompts", "host", "--permission-prompt-tool", "stdio",
       "--max-turns", "8"]
ENV = dict(os.environ, CC_FREE_CWD=r"E:\cc-free\work\practice")
TURNS = [
    "Use the Write tool to create the file spike_note.txt in the current directory with the content: hello. Then say ok.",
    "Now use the Write tool again to create spike_note2.txt with the content: bye. Then say ok.",
]


def user_msg(text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}) + "\n"


def main():
    p = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=r"E:\cc-free")
    q = queue.Queue()

    def pump(stream, tag):
        for raw in stream:
            q.put((tag, raw.decode("utf-8", "replace").rstrip("\r\n")))
        q.put((tag, None))

    threading.Thread(target=pump, args=(p.stdout, "out"), daemon=True).start()
    threading.Thread(target=pump, args=(p.stderr, "err"), daemon=True).start()
    log = open(os.path.join(HERE, "events.jsonl"), "w", encoding="utf-8")
    shapes, counts, errs = {}, {}, []
    results, sent, perm_seen = 0, 0, 0
    t0 = time.time()

    def send(s):
        p.stdin.write(s.encode("utf-8"))
        p.stdin.flush()

    send(json.dumps({"type": "control_request", "request_id": "init_1", "request": {"subtype": "initialize"}}) + "\n")
    send(user_msg(TURNS[0]))
    sent = 1
    deadline = t0 + 150
    while time.time() < deadline and results < len(TURNS):
        try:
            tag, line = q.get(timeout=1)
        except queue.Empty:
            continue
        if line is None:
            if tag == "out":
                break
            continue
        if tag == "err":
            errs.append(line[:200])
            continue
        if not line.strip():
            continue
        log.write(line + "\n")
        try:
            m = json.loads(line)
        except ValueError:
            counts["non-json"] = counts.get("non-json", 0) + 1
            continue
        key = m.get("type", "?") + ("/" + m["subtype"] if m.get("subtype") else "")
        if m.get("type") == "stream_event":
            key += "/" + (m.get("event") or {}).get("type", "?")
        if m.get("type") == "control_request":
            key += "/" + (m.get("request") or {}).get("subtype", "?")
        counts[key] = counts.get(key, 0) + 1
        if key not in shapes:
            shapes[key] = json.loads(json.dumps(m)[:6000]) if len(line) < 6000 else {"_truncated_keys": list(m.keys())}
        if m.get("type") == "control_request" and (m.get("request") or {}).get("subtype") == "can_use_tool":
            perm_seen += 1
            rq = m["request"]
            allow = perm_seen > 1                      # deny the first ask, allow later ones
            body = ({"behavior": "allow", "updatedInput": rq.get("input", {})} if allow
                    else {"behavior": "deny", "message": "spike: user denied once"})
            send(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": m.get("request_id"),
                                                                      "response": body}}) + "\n")
        if m.get("type") == "result":
            results += 1
            if sent < len(TURNS):
                send(user_msg(TURNS[sent]))
                sent += 1
    try:
        p.stdin.close()
    except Exception:
        pass
    time.sleep(1)
    if p.poll() is None:
        p.terminate()
    log.close()
    with open(os.path.join(HERE, "shapes.json"), "w", encoding="utf-8") as f:
        json.dump({"counts": counts, "shapes": shapes, "stderr_tail": errs[-5:], "permission_asks": perm_seen,
                   "results": results, "seconds": round(time.time() - t0, 1)}, f, indent=1, ensure_ascii=False)
    print("seconds=%.1f results=%d permission_asks=%d exit=%s" % (time.time() - t0, results, perm_seen, p.poll()))
    for k in sorted(counts):
        print("  %-48s x%d" % (k, counts[k]))
    if errs:
        print("stderr:", " | ".join(errs[-3:]))


if __name__ == "__main__":
    sys.exit(main())
