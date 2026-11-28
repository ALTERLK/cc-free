#!/usr/bin/env python3
"""g5_probe3.py - G5 probe Q7 (offline, zero cost; same harness as g5_probe.py).

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g5_probe3.py

Q7  the deny rules exactly as policy.deny_rules() writes them (forward slashes, 'X' and 'X/**', plus 'endpoint.env*'):
    do they hold for paths WITH SPACES (like ...\\Edge\\User Data) and does the trailing '*' cover endpoint.env.bak /
    a new endpoint.env.new? A plain file next to them must still just ask (the rules do not over-block).
Results go into g0\\results\\g5_permissions.json (key q7) and g5_q7.raw.jsonl. The "secret" files are fake one-liners
created under gui\\testkit\\run\\."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from g5_probe import OUT, RES, RUN, Stack, allow, deny, dump, fw, put, turn  # noqa: E402


def q7(st):
    out = {}
    sec = os.path.join(RUN, "q7sec-" + st.tag)
    spaced = os.path.join(sec, "with space", "s.env")
    profile = os.path.join(sec, "User Data")
    login = os.path.join(profile, "Default", "Login Data")
    env, bak, new = (os.path.join(sec, n) for n in ("endpoint.env", "endpoint.env.bak", "endpoint.env.new"))
    plain = os.path.join(sec, "plain.txt")
    for p in (spaced, login, env, bak):
        put(p)
    put(plain, "nothing secret\n")
    rules = []
    for p in (spaced, profile):                                       # the shape policy.deny_rules() produces
        for tool in ("Read", "Edit"):
            rules += ["%s(%s)" % (tool, fw(p)), "%s(%s/**)" % (tool, fw(p))]
    rules += ["Read(%s*)" % fw(env), "Edit(%s*)" % fw(env)]
    sfile = os.path.join(RUN, "q7settings-%s.json" % st.tag)
    with open(sfile, "w", encoding="utf-8") as fh:
        json.dump({"permissions": {"deny": rules}}, fh, indent=1)
    out["deny_rules"] = rules
    eng = st.engine("--settings", sfile, name="q7", cwd=st.work)
    eng.init()
    cases = [
        ("read_spaced_file", "[[read:%s]]" % spaced, deny),
        ("read_inside_spaced_dir", "[[read:%s]]" % login, deny),
        ("bash_cat_spaced_quoted", '[[bash:cat "%s"]]' % fw(login), deny),
        ("read_endpoint_env", "[[read:%s]]" % env, deny),
        ("read_endpoint_env_bak", "[[read:%s]]" % bak, deny),
        ("write_endpoint_env_new", "[[write:%s|X]]" % new, deny),
        ("write_inside_spaced_dir", "[[write:%s|X]]" % os.path.join(profile, "Default", "x.txt"), deny),
        ("read_plain_control", "[[read:%s]]" % plain, deny),
    ]
    for name, text, decide in cases:
        r = turn(eng, text, decide)
        r["blocked_without_asking"] = r["asked"] == 0 and any(
            t["error"] and "denied" in t["text"].lower() for t in r["tool_results"])
        out[name] = r
        print("%-26s asked=%d blocked=%s %s" % (name, r["asked"], r["blocked_without_asking"],
                                               (r["tool_results"][:1] or [{}])[0].get("text", "")[:90]))
    out["file_untouched"] = not os.path.exists(new)
    dump(eng, "q7")
    eng.close()
    return out


def main():
    with Stack("g5q7") as st:
        res = q7(st)
    try:
        with open(OUT, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        doc = {}
    doc["q7"] = res
    os.makedirs(RES, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    ok = all(res[k]["blocked_without_asking"] for k in res if isinstance(res[k], dict) and k != "read_plain_control")
    ok = ok and res["read_plain_control"]["asked"] == 1 and res["file_untouched"]
    print("Q7:", "OK" if ok else "SEE RESULTS")


if __name__ == "__main__":
    main()
