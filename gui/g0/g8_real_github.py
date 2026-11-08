#!/usr/bin/env python3
"""g8_real_github.py - G8 acceptance against the REAL GitHub MCP server, with NO model cost.

Real engine (cc-free.bat) + real gateway + the OFFLINE fake model (it only follows the scripted directives below) + the
user's own GitHub token, typed into cc-free's Settings (~\\.cc-free\\keys\\github.token). This script never reads, prints
or copies the token: the engine gets it only through cc-free's header helper (token_header.py), exactly as in daily use.
The engine's config dir is a scratch folder under gui\\testkit\\run; only the keys folder is read from the real one.

Read only: it uses GitHub's read-only endpoint (/mcp/readonly), whatever Settings says.

    python -I -X utf8 E:\\cc-free\\gui\\g0\\g8_real_github.py

Steps: 测试连接 (initialize + tools/list + get_me, straight from cc-free's backend code); then the engine: get_me ->
search_repositories user:<login> -> list_issues on the first repo -> get_issue on the first issue (if there is one).
Prints only names, counts and short excerpts; anything shaped like a token is masked. Results: results\\g8_real.json"""
import json
import os
import re
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))
from harness import Stack  # noqa: E402
from ccgui.connectors import Connectors  # noqa: E402

OUT = os.path.join(HERE, "results", "g8_real.json")
REAL_KEYS = os.path.join(os.path.expanduser("~"), ".cc-free", "keys")
TOKEN_SHAPE = re.compile(r"(github_pat_|ghp_|gho_|ghu_|ghs_|ghr_)[A-Za-z0-9_]{10,}")
R = {}


def mask(x):
    return TOKEN_SHAPE.sub("<TOKEN?>", x) if isinstance(x, str) else x


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(mask(json.dumps(R, ensure_ascii=False, indent=1)))


def turn(eng, text, timeout=120):
    m = eng.mark()
    eng.user(text)
    asks = []
    while True:
        i, ev = eng.wait_for(lambda e: e.get("type") == "result" or (e.get("type") == "control_request" and
                             (e.get("request") or {}).get("subtype") == "can_use_tool"), timeout, m)
        if ev.get("type") == "result":
            break
        name = (ev.get("request") or {}).get("tool_name") or ""
        asks.append(name)
        eng.answer(ev, "allow" if name.startswith("mcp__github__") else "deny")
        m = i + 1
    out = []
    for e in eng.events[m:]:
        if e.get("type") != "user":
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                text_ = "".join(x.get("text", "") for x in c if isinstance(x, dict)) if isinstance(c, list) else str(c or "")
                out.append({"is_error": bool(b.get("is_error")), "text": text_})
    return asks, out


def first_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if not os.path.isfile(os.path.join(REAL_KEYS, "github.token")):
        print("还没有 GitHub 令牌：先在 cc-free 的 设置 → 连接器 里粘贴保存，再运行这个脚本。")
        return 2
    stack = Stack("g8real", profiles=None)
    reg = Connectors(os.path.join(stack.home, "gui", "connectors.json"), REAL_KEYS)
    reg.set_options("github", mode="readonly", toolsets=["context", "repos", "issues"])
    try:
        t = reg.test("github")
        R["test"] = {k: t.get(k) for k in ("ok", "status", "tools", "server", "login", "error")}
        save()
        print("测试连接：", json.dumps(R["test"], ensure_ascii=False))
        if not t.get("ok"):
            return 1
        login = t.get("login")
        eng = stack.engine("--strict-mcp-config")
        eng.init()
        r = eng.control("mcp_set_servers", servers=reg.mcp_servers(["github"]), timeout=60)
        R["set_servers"] = (r.get("response") or {}) if r.get("subtype") == "success" else r
        st = eng.control("mcp_status")
        R["status"] = [{"name": s.get("name"), "status": s.get("status"), "tools": len(s.get("tools") or []),
                        "url": (s.get("config") or {}).get("url")} for s in (st.get("response") or {}).get("mcpServers") or []]
        save()
        # 1) who am I
        asks, res = turn(eng, "[[seq: tool:mcp__github__get_me|{} ;; say: ok]] who am i")
        me = first_json(res[0]["text"]) if res and not res[0]["is_error"] else None
        login = (me or {}).get("login") or login
        R["get_me"] = {"asks": asks, "error": res[0]["is_error"] if res else None, "login": login}
        save()
        # 2) my repositories
        q = json.dumps({"query": "user:%s" % login, "perPage": 5})
        asks, res = turn(eng, "[[seq: tool:mcp__github__search_repositories|%s ;; say: ok]] my repos" % q)
        data = first_json(res[0]["text"]) if res and not res[0]["is_error"] else None
        items = (data or {}).get("items") or []
        repos = [i.get("full_name") for i in items]
        R["repos"] = {"asks": asks, "error": res[0]["is_error"] if res else None, "total": (data or {}).get("total_count"),
                      "first": repos[:5], "raw_if_error": res[0]["text"][:300] if res and res[0]["is_error"] else None}
        save()
        print("仓库：", R["repos"]["total"], repos[:5])
        # 3) issues of the first repo (any state), then one issue
        tries = [(full, st_) for st_ in ("OPEN", "CLOSED") for full in repos[:3]]
        tries.append(("github/github-mcp-server", "CLOSED"))   # the user's repos may have none: a public one, read only
        for full, state in tries:
            owner, repo = full.split("/", 1)
            q = json.dumps({"owner": owner, "repo": repo, "state": state, "perPage": 3})
            asks, res = turn(eng, "[[seq: tool:mcp__github__list_issues|%s ;; say: ok]] issues" % q)
            txt = res[0]["text"] if res else ""
            d = first_json(txt)
            issues = d if isinstance(d, list) else (d or {}).get("issues") or []
            R.setdefault("issues", []).append({"repo": full, "state": state, "error": res[0]["is_error"] if res else None,
                                               "count": len(issues), "shape": sorted(d)[:8] if isinstance(d, dict) else type(d).__name__,
                                               "raw_if_error": txt[:300] if res and res[0]["is_error"] else None})
            save()
            if issues:
                n = issues[0].get("number")
                q = json.dumps({"owner": owner, "repo": repo, "issue_number": n})
                asks, res = turn(eng, "[[seq: tool:mcp__github__get_issue|%s ;; say: ok]] read it" % q)
                txt = res[0]["text"] if res else ""
                if res and res[0]["is_error"]:          # newer servers name it issue_read
                    q = json.dumps({"method": "get", "owner": owner, "repo": repo, "issue_number": n})
                    asks, res = turn(eng, "[[seq: tool:mcp__github__issue_read|%s ;; say: ok]] read it" % q)
                    txt = res[0]["text"] if res else ""
                d = first_json(txt) or {}
                R["issue"] = {"repo": full, "number": n, "error": res[0]["is_error"] if res else None,
                              "title": (d.get("title") or "")[:80], "raw_if_error": txt[:300] if res and res[0]["is_error"] else None}
                save()
                print("issue：", full, "#%s" % n, R["issue"]["title"])
                break
        R["tool_names"] = sorted({t for t in (eng.events[0].get("tools") or []) if t.startswith("mcp__")})[:40] \
            if eng.events and eng.events[0].get("type") == "system" else None
        eng.close()
        # 4) nothing token-shaped anywhere in this run's files, the engine's output or the gateway log
        hits = []
        for root in (stack.home, stack.cfg_dir, stack.work):
            for d, _, files in os.walk(root):
                for fn in files:
                    p = os.path.join(d, fn)
                    try:
                        with open(p, "rb") as f:
                            if TOKEN_SHAPE.search(f.read().decode("utf-8", "replace")):
                                hits.append(os.path.relpath(p, root))
                    except OSError:
                        pass
        try:
            with open(stack.gw_log, "rb") as f:
                if TOKEN_SHAPE.search(f.read().decode("utf-8", "replace")):
                    hits.append("gateway log")
        except OSError:
            pass
        R["token_shaped_strings_found_in"] = hits
        R["token_shaped_in_engine_output"] = len(TOKEN_SHAPE.findall(json.dumps(eng.events, ensure_ascii=False)))
        R["token_shaped_in_engine_stderr"] = sum(1 for x in eng.stderr if TOKEN_SHAPE.search(x))
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        save()
        stack.stop()
    print(mask(json.dumps({k: R.get(k) for k in ("get_me", "repos", "issues", "issue", "token_shaped_strings_found_in",
                                                   "token_shaped_in_engine_output", "token_shaped_in_engine_stderr", "error")}, ensure_ascii=False, indent=1)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
