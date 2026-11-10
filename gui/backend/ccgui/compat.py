"""Where cc-free adapts to differences between engine versions (DESIGN 9r). One place, by capability, never by version
number: "if the engine has X do this, else that", so the version in use and the one before it both keep working (a
rollback never breaks a feature built for a newer engine).

Rules for every adaptation added here:
  1. decide on what the engine says it can do (its initialize answer, its flags - see capabilities.py), not on its version;
  2. both versions in engines\\ must pass the compatibility check afterwards (设置 → 引擎 → 重新检查);
  3. add a probe for it to gui\\g0 and to PROBES / FEATURES in enginecheck.py, so every later version is checked for it.

It also notes what an engine sent that cc-free does not know (event types, request kinds): the upgrade check lists those
under "新版本带来的" as leads for new features, and the settings page shows them for the engine in use."""
import json
import os
import threading
import time

_LOCK = threading.Lock()
SEEN = {}                        # (kind, name) -> {"n", "first", "last"} since the backend started


def note_unknown(kind, name):
    """Something the engine sent that cc-free does not handle: kind "事件" / "控制请求", name its type or subtype."""
    key = (str(kind), str(name)[:80])
    now = time.time()
    with _LOCK:
        r = SEEN.setdefault(key, {"n": 0, "first": now})
        r["n"] += 1
        r["last"] = now
        first = r["n"] == 1
    out = os.environ.get("CC_FREE_PROBE_RESULTS")        # set only by the engine compatibility check
    if first and out and os.path.isabs(out):
        try:
            os.makedirs(out, exist_ok=True)
            with _LOCK, open(os.path.join(out, "unknown_events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": key[0], "name": key[1], "t": round(now, 3)}, ensure_ascii=False) + "\n")
        except OSError:
            pass


def seen():
    with _LOCK:
        return [{"kind": k, "name": n, "n": v["n"], "last": v["last"]} for (k, n), v in sorted(SEEN.items())]
