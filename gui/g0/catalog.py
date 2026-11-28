"""Event catalog over every raw dump in results/: which (type/subtype) kinds exist, with their top-level keys and status values."""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
kinds, keys, status, cancel_ids = {}, {}, {}, 0
for p in sorted(glob.glob(os.path.join(HERE, "results", "*.raw.jsonl"))):
    for line in open(p, encoding="utf-8"):
        r = json.loads(line)
        if r["dir"] != "out":
            continue
        try:
            o = json.loads(r["line"])
        except ValueError:
            continue
        k = o.get("type", "?") + ("/" + o["subtype"] if o.get("subtype") else "")
        if o.get("type") == "stream_event":
            k += "/" + (o.get("event") or {}).get("type", "?")
        if o.get("type") == "control_request":
            k += "/" + (o.get("request") or {}).get("subtype", "?")
        kinds[k] = kinds.get(k, 0) + 1
        keys.setdefault(k, set()).update(o.keys())
        if o.get("type") == "system" and o.get("subtype") == "status":
            status[o.get("status")] = status.get(o.get("status"), 0) + 1
for k in sorted(kinds):
    print("%-48s x%-5d %s" % (k, kinds[k], ",".join(sorted(x for x in keys[k] if x not in ("type", "subtype")))))
print("system/status values:", status)
