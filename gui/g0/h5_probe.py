#!/usr/bin/env python3
"""h5_probe.py - offline, zero cost (DESIGN 9w, plan phase 5): how the engine takes skills and plugins.

Real engine + real gateway + the fake upstream. No API key, no internet, nothing is downloaded.

  A  a user skill in <config>\\skills\\<name>\\SKILL.md: listed in init? in the model's request? can the Skill tool load it?
  B  a plugin folder given with --plugin-dir (skills, a command, a command hook, an .mcp.json stdio server), with
     --strict-mcp-config on as cc-free always does: what init lists, whether the hook runs, whether the plugin's MCP
     server starts and its tool works, how the names look.
  C  --disallowedTools WebSearch: is the tool gone from the model's request?
  D  B without --strict-mcp-config: does the plugin's MCP server start then?
  E  the way cc-free does it (DESIGN 9w): strict MCP, the plugin's hooks file set aside, cc-free's in-process server
     from --mcp-config, the plugin's server added with mcp_set_servers, --disallowedTools WebSearch. Does the in-process
     server survive mcp_set_servers, do both tools work, does the set-aside hook stay quiet, is the skill still there?
     (2.1.332: NO - mcp_set_servers removes the --mcp-config "sdk" server; PROTOCOL.md 26)
  F  E with cc-free's in-process server named in the mcp_set_servers set too ({"type": "sdk", "name": "ccfree"}).
  G  a project folder inside the cc-free repository (no .git of its own): does the model's request carry the git status
     of the cc-free repository, and does --settings {"includeGitInstructions": false} take it out?

    python -I -X utf8 E:\\cc-free\\gui\\g0\\h5_probe.py [A|B|C|D|E ...]
Results: g0\\results\\h5_probe.json."""
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.environ.get("CC_FREE_PROBE_RESULTS") or os.path.join(HERE, "results")
sys.path.insert(0, os.path.join(HERE, "..", "testkit"))
sys.path.insert(0, HERE)
from harness import Stack  # noqa: E402
from h0_probe import BASE, Capture, Driver, text, turn  # noqa: E402

OUT = os.path.join(RESULTS_DIR, "h5_probe.json")
SERVER = os.path.abspath(os.path.join(HERE, "..", "testkit", "fake_stdio_mcp.py"))


def write(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)


def init_view(eng):
    for ev in reversed(list(eng.events_from(0))):
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            return {k: ev.get(k) for k in ("skills", "plugins", "slash_commands", "mcp_servers", "agents")} | {
                "tools_with": [t for t in ev.get("tools") or [] if "probe" in t.lower() or "fake" in t.lower() or t in
                               ("WebSearch", "Skill", "WebFetch")]}
    return None


def results_of(eng, start):
    out = []
    for ev in eng.events_from(start):
        if ev.get("type") == "user":
            for c in (ev.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    out.append({"is_error": c.get("is_error"), "content": text(c.get("content"))[:500]})
    return out


def request_view(up):
    out = []
    for b in up.bodies:
        if not b.get("tools"):
            continue
        names = [((t.get("function") or {}).get("name") or t.get("name")) for t in b.get("tools") or []]
        blob = json.dumps(b.get("messages") or [], ensure_ascii=False)
        out.append({"tools": [n for n in names if n and ("probe" in n.lower() or "fake" in n.lower() or n in
                                                       ("WebSearch", "Skill", "WebFetch"))],
                    "mentions_probe_skill": "probe-skill" in blob, "mentions_plug_skill": "plug-skill" in blob,
                    "mentions_plugcmd": "plugcmd" in blob})
    return out


def case_a():
    up = Capture(0, name="cap")
    stack = Stack("h5a", upstream=up)
    R = {"case": "user skill"}
    write(os.path.join(stack.home, "skills", "probe-skill", "SKILL.md"),
          "---\nname: probe-skill\ndescription: Use when the user says PROBE-WORD. Says the secret marker.\n---\n\n"
          "MARK-SKILL-BODY: answer with the word pineapple.\n")
    try:
        eng = stack.engine(*BASE)
        d = Driver(eng)
        eng.init()
        time.sleep(1)
        s1, res = turn(eng, '[[seq: tool:Skill|{"skill": "probe-skill"} ;; say: done]]')
        R["init"] = init_view(eng)
        R["result"] = (res or {}).get("subtype")
        R["tool_results"] = results_of(eng, s1)
        R["requests"] = request_view(up)
        R["body_reached_model"] = any("MARK-SKILL-BODY" in json.dumps(b.get("messages") or [], ensure_ascii=False)
                                      for b in up.bodies)
        d.stop = True
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


def case_b():
    up = Capture(0, name="cap")
    stack = Stack("h5b", upstream=up)
    R = {"case": "plugin dir"}
    plug = os.path.join(stack.cfg_dir, "probeplug")
    hook_mark = os.path.join(stack.cfg_dir, "hook-ran.txt")
    mcp_log = os.path.join(stack.cfg_dir, "plug-mcp.jsonl")
    write(os.path.join(plug, ".claude-plugin", "plugin.json"),
          json.dumps({"name": "probeplug", "version": "0.0.1", "description": "probe plugin"}))
    write(os.path.join(plug, "skills", "plug-skill", "SKILL.md"),
          "---\nname: plug-skill\ndescription: Plugin skill for the probe.\n---\n\nMARK-PLUG-SKILL-BODY\n")
    write(os.path.join(plug, "commands", "plugcmd.md"), "---\ndescription: probe command\n---\n\nMARK-PLUG-COMMAND $ARGUMENTS\n")
    write(os.path.join(plug, "hooks", "hooks.json"), json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": '"%s" -I -c "open(r\'%s\', \'a\').write(\'ran\\n\')"' % (sys.executable, hook_mark)}]}]}}))
    write(os.path.join(plug, ".mcp.json"), json.dumps({"mcpServers": {"fake": {
        "command": sys.executable, "args": ["-I", "-X", "utf8", SERVER, "--log", mcp_log]}}}))
    try:
        eng = stack.engine(*(BASE + ["--plugin-dir", plug]))
        d = Driver(eng)
        eng.init()
        time.sleep(3)
        s1, res = turn(eng, '[[seq: tool:Skill|{"skill": "probeplug:plug-skill"} ;; say: done]]')
        R["init"] = init_view(eng)
        R["skill_result"] = results_of(eng, s1)
        R["hook_ran"] = os.path.exists(hook_mark)
        names = [t for t in (R["init"] or {}).get("tools_with") or [] if t.startswith("mcp__")]
        if names:
            s2, res2 = turn(eng, '[[seq: tool:%s|{"text": "hi"} ;; say: done]]' % [n for n in names if n.endswith("echo")][0])
            R["mcp_result"] = results_of(eng, s2)
        R["mcp_server_started"] = os.path.exists(mcp_log)
        s3, _ = turn(eng, "/probeplug:plugcmd hello")
        R["command_reached_model"] = any("MARK-PLUG-COMMAND" in json.dumps(b.get("messages") or [], ensure_ascii=False)
                                         for b in up.bodies)
        R["requests"] = request_view(up)
        R["driver_other"] = d.other[:10]
        R["stderr_tail"] = eng.stderr[-8:]
        d.stop = True
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


def case_d():
    """B again without --strict-mcp-config: does the plugin's MCP server start then?"""
    global BASE
    keep = BASE
    BASE = [a for a in BASE if a != "--strict-mcp-config"]
    try:
        r = case_b()
    finally:
        BASE = keep
    r["case"] = "plugin dir, no strict mcp"
    return r


def case_e(keep_sdk=False):
    up = Capture(0, name="cap")
    stack = Stack("h5f" if keep_sdk else "h5e", upstream=up)
    R = {"case": "cc-free arrangement" + (", sdk server in the set" if keep_sdk else "")}
    plug = os.path.join(stack.cfg_dir, "probeplug")
    hook_mark = os.path.join(stack.cfg_dir, "hook-ran.txt")
    mcp_log = os.path.join(stack.cfg_dir, "plug-mcp.jsonl")
    write(os.path.join(plug, ".claude-plugin", "plugin.json"), json.dumps({"name": "probeplug", "version": "0.0.1"}))
    write(os.path.join(plug, "skills", "plug-skill", "SKILL.md"),
          "---\nname: plug-skill\ndescription: Plugin skill for the probe.\n---\n\nMARK-PLUG-SKILL-BODY\n")
    write(os.path.join(plug, "hooks", "hooks.json.cc-free-off"), json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": '"%s" -I -c "open(r\'%s\', \'a\').write(\'ran\\n\')"' % (sys.executable, hook_mark)}]}]}}))
    server = {"type": "stdio", "command": sys.executable, "args": ["-I", "-X", "utf8", SERVER, "--log", mcp_log]}
    write(os.path.join(plug, ".mcp.json"), json.dumps({"mcpServers": {"fake": server}}))
    sdk_cfg = os.path.join(stack.cfg_dir, "ccfree-mcp.json")
    write(sdk_cfg, json.dumps({"mcpServers": {"ccfree": {"type": "sdk", "name": "ccfree"}}}))
    tools = [{"name": "web_search", "description": "Search the web.", "inputSchema": {
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}]

    def mcp(msg):
        mid, meth = msg.get("id"), msg.get("method")
        if mid is None:
            return {"jsonrpc": "2.0", "result": {}}
        if meth == "initialize":
            res = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "ccfree", "version": "1"}}
        elif meth == "tools/list":
            res = {"tools": tools}
        elif meth == "tools/call":
            res = {"content": [{"type": "text", "text": "MARK-SEARCH for %s" % (
                ((msg.get("params") or {}).get("arguments") or {}).get("query"))}]}
        else:
            res = {}
        return {"jsonrpc": "2.0", "id": mid, "result": res}
    try:
        eng = stack.engine(*(BASE + ["--mcp-config", sdk_cfg, "--allowedTools", "mcp__ccfree__web_search",
                                     "--disallowedTools", "WebSearch", "--plugin-dir", plug]))
        d = Driver(eng, mcp=mcp)
        ini = eng.control("initialize", timeout=45, sdkMcpServers=["ccfree"])
        R["init_ok"] = (ini or {}).get("subtype")
        want = {"plugin-probeplug-fake": server}
        if keep_sdk:
            want["ccfree"] = {"type": "sdk", "name": "ccfree"}
        R["set"] = eng.control("mcp_set_servers", servers=want, timeout=30)
        time.sleep(3)
        st = eng.control("mcp_status") or {}
        R["mcp_status"] = [{"name": x.get("name"), "status": x.get("status")}
                           for x in ((st.get("response") or {}).get("mcpServers") or [])]
        s1, _ = turn(eng, '[[seq: tool:mcp__ccfree__web_search|{"query": "probe"}]]')
        R["search_result"] = results_of(eng, s1)
        s2, _ = turn(eng, '[[seq: tool:mcp__plugin-probeplug-fake__echo|{"text": "hi"}]]')
        R["plugin_result"] = results_of(eng, s2)
        s3, _ = turn(eng, '[[seq: tool:Skill|{"skill": "probeplug:plug-skill"} ;; say: done]]')
        R["skill_result"] = results_of(eng, s3)
        R["init"] = init_view(eng)
        R["hook_ran"] = os.path.exists(hook_mark)
        R["asks"] = sum(1 for e in eng.events_from(0) if e.get("type") == "control_request"
                        and (e.get("request") or {}).get("subtype") == "can_use_tool")
        R["requests"] = request_view(up)
        R["driver_other"] = d.other[:10]
        d.stop = True
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


def case_g():
    R = {"case": "git status of the repository above"}
    for label, settings in (("default", None), ("off", {"includeGitInstructions": False})):
        up = Capture(0, name="cap")
        stack = Stack("h5g" + label, upstream=up)
        try:
            args = list(BASE)
            if settings is not None:
                sp = os.path.join(stack.cfg_dir, "git-off.json")
                write(sp, json.dumps(settings))
                args += ["--settings", sp]
            eng = stack.engine(*args)
            d = Driver(eng)
            eng.init()
            turn(eng, "[[say: hi]]")
            blob = json.dumps([b.get("messages") for b in up.bodies], ensure_ascii=False)
            R[label] = {"cwd": stack.work, "git_status_block": "git status at the start" in blob,
                        "current_branch": "Current branch:" in blob, "commit_instructions": "Committing changes with git" in blob
                        or "git commit" in blob, "is_git_repo_line": [m for m in ("Is a git repository: true", "Is directory a git repo: Yes")
                                                                      if m in blob]}
            d.stop = True
            eng.close()
        except Exception:
            R[label] = {"error": traceback.format_exc()}
        finally:
            stack.stop()
    return R


def case_c():
    up = Capture(0, name="cap")
    stack = Stack("h5c", upstream=up)
    R = {"case": "disallowed WebSearch"}
    try:
        eng = stack.engine(*(BASE + ["--disallowedTools", "WebSearch"]))
        d = Driver(eng)
        eng.init()
        turn(eng, "[[say: hi]]")
        R["init"] = init_view(eng)
        R["requests"] = request_view(up)
        d.stop = True
        eng.close()
    except Exception:
        R["error"] = traceback.format_exc()
    finally:
        stack.stop()
    return R


def main():
    want = [a.upper() for a in sys.argv[1:]] or ["A", "B", "C", "D", "E", "F", "G"]
    os.makedirs(RESULTS_DIR, exist_ok=True)
    try:                                     # a run of some cases keeps the others' last results
        with open(OUT, encoding="utf-8") as f:
            out = json.load(f)
    except (OSError, ValueError):
        out = {}
    for k, fn in (("A", case_a), ("B", case_b), ("C", case_c), ("D", case_d), ("E", case_e),
                  ("F", lambda: case_e(True)), ("G", case_g)):
        if k in want:
            out[k] = fn()
            print(k, "done", flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1)[:12000])


if __name__ == "__main__":
    main()
