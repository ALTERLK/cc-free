"""Print a compact timeline of a raw probe dump (results/<probe>.<n>.raw.jsonl). Usage: timeline.py <file> [max_rows] [skip_rows]"""
import json
import sys

path = sys.argv[1]
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 60
skip = int(sys.argv[3]) if len(sys.argv) > 3 else 0
n = 0
for line in open(path, encoding="utf-8"):
    r = json.loads(line)
    if r["dir"] == "err":
        print("%7.2f err  %s" % (r["t"], r["line"][:150]))
        continue
    try:
        o = json.loads(r["line"])
    except ValueError:
        continue
    t = o.get("type")
    if t == "stream_event":
        continue
    d = ""
    if t == "control_request":
        rq = o.get("request") or {}
        d = "%s %s %s reason=%s" % (rq.get("subtype"), rq.get("tool_name") or "", json.dumps(rq.get("input"), ensure_ascii=False)[:90],
                                    rq.get("decision_reason"))
    elif t == "control_response":
        d = json.dumps(o.get("response"), ensure_ascii=False)[:150]
    elif t in ("user", "assistant"):
        c = (o.get("message") or {}).get("content")
        d = json.dumps(c, ensure_ascii=False)[:170] if c else ""
    elif t == "result":
        d = "%s %s" % (o.get("subtype"), o.get("terminal_reason"))
    elif t == "control_cancel_request":
        d = o.get("request_id", "")
    else:
        d = "%s %s" % (o.get("subtype", ""), o.get("status", ""))
    n += 1
    if n <= skip:
        continue
    print("%7.2f %-3s %-22s %s" % (r["t"], r["dir"], t, d))
    if n - skip >= limit:
        break
