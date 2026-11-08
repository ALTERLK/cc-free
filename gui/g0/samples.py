"""Print compact samples of each event kind from the recorded raw dumps (for writing PROTOCOL.md). Read-only."""
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def clip(o, n=420):
    s = json.dumps(o, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "...<%d more>" % (len(s) - n)


delta_types, first, perm_denials = set(), {}, set()
for p in sorted(glob.glob(os.path.join(HERE, "results", "*.raw.jsonl"))):
    for line in open(p, encoding="utf-8"):
        r = json.loads(line)
        if r["dir"] != "out":
            continue
        try:
            o = json.loads(r["line"])
        except ValueError:
            continue
        t = o.get("type")
        if t == "stream_event":
            ev = o.get("event") or {}
            if ev.get("type") == "content_block_delta":
                delta_types.add((ev.get("delta") or {}).get("type"))
            if ev.get("type") == "content_block_start":
                delta_types.add("start:" + (ev.get("content_block") or {}).get("type", "?"))
        if t == "result":
            perm_denials.add(type(o.get("permission_denials")).__name__)
        key = t + ("/" + o["subtype"] if o.get("subtype") else "")
        if t == "stream_event":
            key += "/" + (o.get("event") or {}).get("type", "?")
        if key not in first:
            first[key] = o

print("delta/start types:", sorted(x for x in delta_types if x))
print("result.permission_denials python types:", perm_denials)
for key in ("result/success", "result/error_during_execution", "user", "assistant", "stream_event/message_start",
            "stream_event/content_block_start", "stream_event/content_block_delta", "stream_event/message_delta",
            "stream_event/message_stop", "system/status", "system/task_started", "system/task_notification",
            "system/permission_denied", "control_cancel_request"):
    o = first.get(key)
    if not o:
        continue
    if key == "result/success":
        o = {k: v for k, v in o.items() if k not in ("modelUsage", "model_usage_since_last_result")}
    print("\n== %s\n%s" % (key, clip(o, 900)))
init = first.get("system/init") or {}
print("\n== system/init (trimmed)\n%s" % clip({k: v for k, v in init.items() if k not in ("tools", "slash_commands", "skills", "agents", "plugins", "memory_paths")}, 900))
print("init.tools n=%d  slash_commands n=%d  skills n=%d" % (len(init.get("tools") or []), len(init.get("slash_commands") or []), len(init.get("skills") or [])))
