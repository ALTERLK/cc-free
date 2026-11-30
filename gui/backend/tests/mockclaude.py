#!/usr/bin/env python3
"""Scripted stand-in for the Claude Code engine (test support): same stream-json protocol, no network, no cost.

It copies the behaviour G0 / G5 measured on the real engine (PROTOCOL.md): init per turn, replay echo, one assistant
event per block, sequential permission asks, echoing of host control_responses, interrupt semantics, mode / model
switches, --settings allow / deny rules, "总是允许" through updatedPermissions (destination session), queued messages
with uuids (command_lifecycle, cancel_async_message, interrupt send_now / cancel_queued).

Directives in the user's text drive it:
  [[say: TEXT]]             answer TEXT
  [[slow: N]]               stream N tokens (0.1 s each); interruptible
  [[tool: Name|{json}]]     call a tool (Write/Edit/Bash/Read/AskUserQuestion/ExitPlanMode ...), then answer "mock-done"
  [[tools: A|{..} ;; B|{..}]] several tool calls in one turn (0.2 s apart; an interrupt stops between them)
  [[crash]]                 exit abruptly with code 3
  [[garbage]]               print a non-JSON line and a JSON array, then answer "ok"
  [[bigout: KB]]            Bash call whose output is KB kilobytes
  [[bgagent: SECONDS]]      an Agent call that goes on in the background (2.1.328's default, PROTOCOL.md 17): task_started,
                            an immediate "async_launched" result, "mock-done"; SECONDS later task_notification, then a turn
                            of the engine's own (init, no echo) that answers "noted"
  [[chain]]                 answer "chain: A | B | ..." - the heads of your messages the model would see (G6 tests)
  [[strange]]               send a control_request of a kind no host knows, answer "strange: <subtype of the host's
                            answer>" or "strange: no answer" after 5 s (DESIGN 9r)
  [[images]]                answer "images: N" - how many image blocks the message carried (G7)
  [[effort]]                answer "effort: <level>" - the effort level the next request would carry (--effort /
                            apply_flag_settings, G7)
  [[mcp]]                   answer "mcp: <name>=<url> ..." - the MCP servers the engine has now (--mcp-config /
                            mcp_set_servers, G8); calling a tool mcp__<server>__<tool> of a server it does not have fails
  [[via: NAME]]             answer "seen" as if the model NAME had answered (the gateway's vision model, G7)
  [[hookctx]]               answer "hookctx: <additionalContext the host's PostToolUse hooks returned> | ..." or
                            "hookctx: none" (initialize.hooks, DESIGN 9t)
  anything else             "mock: <text>"
Tool inputs: Bash {"_fail": true} returns an error result; WebFetch {"_page": TEXT} returns TEXT as the page.
Hooks registered in initialize (DESIGN 9t/9u), like the engine: UserPromptSubmit before each message, PreToolUse before and
PostToolUse after each tool (matcher = a regex on the tool name), Stop before each successful result (a "block" makes the
mock say "mock-continued" and ask Stop again with stop_hook_active), PreCompact / SessionStart(compact) around /compact.
transcript_path is <MOCK_HOME>\\projects\\<folder>\\<id>.jsonl, or <cwd>\\.mock-transcripts\\<id>.jsonl without MOCK_HOME.
An --mcp-config server of type "sdk" is the host's own: its tools are called with control_request mcp_message.
Environment: MOCK_INIT_DELAY=<seconds> delays the answer to `initialize` (the real engine needs ~3 s).

G6 (PROTOCOL.md 18), only with MOCK_HOME=<config dir>: a transcript like the engine's in <MOCK_HOME>\\projects\\<folder>\\<id>.jsonl
(rows with uuid / parentUuid, the uuid we send is the prompt row's, a last-prompt line after each turn); --resume picks the
branch like the engine (the last explicit checkpoint with no row after it, else the last row written); --resume-session-at
(refused off the loaded chain), --fork-session (the new file is written with the first message); with
CC_FREE_FILE_CHECKPOINTS=1 Write really writes inside the folder, file-history-snapshot lines, rewind_files (live, dry run)
and the standalone --rewind-files, both only for messages on the loaded chain.
"""
import json
import os
import subprocess
import re
import sys
import threading
import time
import urllib.parse
import uuid

sys.stdout.reconfigure(encoding="utf-8", newline="\n")
ARGS = sys.argv[1:]


def flag(name, default=None):
    return ARGS[ARGS.index(name) + 1] if name in ARGS and ARGS.index(name) + 1 < len(ARGS) else default


SESSION = flag("--session-id") or flag("--resume") or str(uuid.uuid4())
MODE = {"manual": "default"}.get(flag("--permission-mode", "manual"), flag("--permission-mode", "manual"))
MODEL = os.environ.get("ANTHROPIC_MODEL") or os.environ.get("CC_FREE_PROFILE") or "mock-model"
ALLOW_BYPASS = "--allow-dangerously-skip-permissions" in ARGS
TOOLS_OFF = "--tools=" in ARGS
CWD = os.environ.get("CC_FREE_CWD") or os.getcwd()     # the launcher starts the real engine in this folder
OUT_LOCK = threading.Lock()
STATE = {"hooks": {}, "hook_ctx": [], "mode": MODE, "model": MODEL, "cancel": threading.Event(), "waiting": None, "turn": 0, "effort": flag("--effort"),
         "thinking": "on"}


def _load_mcp():
    """G8: the servers from --mcp-config (a file)."""
    p = flag("--mcp-config")
    if not p:
        return {}
    with open(p, encoding="utf-8") as f:
        return dict(json.load(f).get("mcpServers") or {})


STATE["mcp"] = _load_mcp()
STDIO = {}                                              # G9: running stdio MCP servers {name: (config, Popen)}


def stdio_call(name, cfg, tool, args):
    """G9: call a tool of a stdio MCP server (started once, kept running like the real engine does)."""
    cur = STDIO.get(name)
    if cur is None or cur[0] != cfg or cur[1].poll() is not None:
        stdio_stop(name)
        p = subprocess.Popen([cfg["command"]] + list(cfg.get("args") or []), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd=CWD, encoding="utf-8")
        STDIO[name] = (cfg, p)
        _rpc(p, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    p = STDIO[name][1]
    return _rpc(p, "tools/call", {"name": tool, "arguments": args})


def _rpc(p, method, params):
    rid = uuid.uuid4().hex[:8]
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n")
    p.stdin.flush()
    while True:
        line = p.stdout.readline()
        if not line:
            raise RuntimeError("stdio server ended")
        m = json.loads(line)
        if m.get("id") == rid:
            return m.get("result") or {"content": [{"type": "text", "text": str(m.get("error"))}], "isError": True}


def stdio_stop(name):
    cur = STDIO.pop(name, None)
    if cur is not None and cur[1].poll() is None:
        try:
            cur[1].stdin.close()
            cur[1].wait(5)
        except Exception:
            cur[1].kill()
STATE["strict_mcp"] = "--strict-mcp-config" in ARGS
ANSWERS = {}                     # engine request id -> {'event': Event, 'resp': dict}
READ_ONLY_BASH = ("git status", "ls", "pwd", "python --version")
SESSION_RULES = []               # rules added with updatedPermissions (destination session)
EXTRA_DIRS = []


def emit(obj):
    line = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    with OUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def uid():
    return str(uuid.uuid4())


def msg_id():
    return "msg_" + uuid.uuid4().hex[:20]


def ok(rid, response=None):
    emit({"type": "control_response", "response": dict({"subtype": "success", "request_id": rid},
                                                       **({"response": response} if response is not None else {}))})


def err(rid, text, code=None):
    emit({"type": "control_response", "response": dict({"subtype": "error", "request_id": rid, "error": text},
                                                       **({"error_code": code} if code else {}))})


# ---- G6: the transcript (only with MOCK_HOME) -----------------------------------------------------------------
HOME = os.environ.get("MOCK_HOME")
CHECKPOINTS = os.environ.get("CC_FREE_FILE_CHECKPOINTS") == "1"


def project_folder(cwd):
    return "".join("-" if c in ":\\/ " else c for c in cwd)


def find_transcript(sid):
    base = os.path.join(HOME, "projects")
    for dp, _ds, fs in os.walk(base):
        if sid + ".jsonl" in fs:
            return os.path.join(dp, sid + ".jsonl")
    return None


def read_rows(path):
    """-> (rows in file order, raw lines by uuid, leaf) with the engine's leaf rule."""
    rows, raw, cp, after = [], {}, None, 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "last-prompt" and "leafUuid" in d:
                if d.get("explicit") or d.get("leafUuid"):
                    cp, after = d, 0
                continue
            if line.startswith('{"parentUuid"') and d.get("uuid") and not d.get("isSidechain"):
                rows.append(d)
                raw[d["uuid"]] = line.rstrip("\n")
                after += 1
    last = rows[-1]["uuid"] if rows else None
    if cp is not None and cp.get("explicit") and after == 0:
        leaf = cp.get("leafUuid")
        leaf = leaf if leaf is None or leaf in raw else last
    else:
        leaf = last
    return rows, raw, leaf


def chain_of(rows, leaf):
    by = {r["uuid"]: r for r in rows}
    out, u = [], leaf
    while u is not None and u in by and u not in out:
        out.append(u)
        u = by[u].get("parentUuid")
    out.reverse()
    return out, by


class Transcript:
    def __init__(self):
        self.sid = SESSION
        self.path = find_transcript(SESSION) or os.path.join(HOME, "projects", project_folder(CWD), SESSION + ".jsonl")
        self.last = None
        self.copy = []                     # a fork: the origin's rows, written with the first message
        self.prompts = []                  # (uuid, text) of the messages on the loaded chain, then the ones sent now
        self.cur = None                    # the message whose turn is running

    def start(self):
        src = flag("--resume")
        if not src:
            return
        path = find_transcript(src)
        if path is None:
            sys.stderr.write("No conversation found with session ID: %s\n" % src)
            sys.exit(1)
        rows, raw, leaf = read_rows(path)
        at = flag("--resume-session-at")
        if at:
            chain, _ = chain_of(rows, leaf)
            if at not in chain:
                sys.stderr.write("No message found with message.uuid of: %s\n" % at)
                result(False, "error")
                sys.stdout.flush()
                os._exit(1)
            leaf = at
        chain, by = chain_of(rows, leaf)
        self.last = leaf
        self.prompts = [(u, text_of(by[u])) for u in chain if is_prompt(by[u])]
        if "--fork-session" in ARGS:
            self.copy = [raw[u] for u in chain]
        else:
            self.path = path

    def line(self, obj):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            for c in self.copy:
                fh.write(c + "\n")
            self.copy = []
            fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

    def row(self, typ, u, **kw):
        d = {"parentUuid": self.last, "isSidechain": False, "type": typ}
        d.update(kw)
        d.update(uuid=u, timestamp=time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), sessionId=self.sid, cwd=CWD)
        self.line(d)
        self.last = u

    def prompt(self, u, content, text):
        if CHECKPOINTS:
            FILES.snap(u)
            self.line({"type": "file-history-snapshot", "messageId": u,
                       "snapshot": {"messageId": u, "trackedFileBackups": {}, "timestamp": "x"}, "isSnapshotUpdate": False})
        self.row("user", u, message={"role": "user", "content": content})
        self.prompts.append((u, text))
        self.cur = u

    def end(self):
        if self.prompts:
            self.line({"type": "last-prompt", "lastPrompt": self.prompts[-1][1][:200], "leafUuid": self.last, "sessionId": self.sid})


def is_prompt(d):
    if d.get("type") != "user" or d.get("isMeta") or d.get("toolUseResult") is not None:
        return False
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return False
    t = text_of(d)
    return bool(t) and not t.startswith("[Request interrupted")


def text_of(d):
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


class FileHistory:
    """What a file looked like right before a message: saved before the first write to it at or after that message."""

    def __init__(self):
        self.path = os.path.join(HOME, "mock-file-history", SESSION + ".json") if HOME else None
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.snaps = json.load(fh)              # [[message uuid, {path: content or None}], ...]
        except (OSError, ValueError, TypeError):
            self.snaps = []

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(self.snaps, fh)

    def snap(self, u):
        self.snaps.append([u, {}])
        self.save()

    def before_write(self, p):
        if not self.snaps:
            return
        cur = self.snaps[-1][1]
        if p not in cur:
            cur[p] = read_file(p)
            self.save()

    def target(self, u):
        """-> {path: content before message u} or None when there is no snapshot for it."""
        ids = [s[0] for s in self.snaps]
        if u not in ids:
            return None
        out = {}
        for _m, files in self.snaps[ids.index(u):]:
            for p, c in files.items():
                out.setdefault(p, c)
        return out

    def rewind(self, u, dry=False):
        want = self.target(u)
        changed = [p for p, c in want.items() if read_file(p) != c]
        if not dry:
            for p in changed:
                if want[p] is None:
                    os.remove(p)
                else:
                    with open(p, "w", encoding="utf-8", newline="") as fh:
                        fh.write(want[p])
        return changed


def read_file(p):
    try:
        with open(p, encoding="utf-8", newline="") as fh:
            return fh.read()
    except OSError:
        return None


FILES = FileHistory()


def on_chain(u):
    return TRANS is not None and any(x == u for x, _ in TRANS.prompts)


# ---- --settings and permission rules --------------------------------------------------------------------------
def load_settings():
    path = flag("--settings")
    if not path:
        return {"allow": [], "deny": [], "file": None}
    try:
        with open(path, encoding="utf-8") as f:
            perms = (json.load(f) or {}).get("permissions") or {}
    except (OSError, ValueError) as e:
        return {"allow": [], "deny": [], "file": path, "error": type(e).__name__}
    return {"allow": [r for r in perms.get("allow") or [] if isinstance(r, str)],
            "deny": [r for r in perms.get("deny") or [] if isinstance(r, str)], "file": path}


SETTINGS = load_settings()
RULE_RE = re.compile(r"^([\w-]+)(?:\((.*)\))?$", re.S)


def parse_rule(r):
    m = RULE_RE.match(r.strip())
    return (m.group(1), m.group(2)) if m else (None, None)


def norm_path(p):
    p = str(p or "")
    if os.name != "nt":                         # macOS / Linux: '//a/b' is the absolute /a/b, '~/a' is in the home folder
        if p.startswith("//"):
            p = p[1:]
        elif p.startswith("~/"):
            p = os.path.expanduser("~") + p[1:]
        return p.lower().rstrip("/")
    p = p.replace("\\", "/")
    m = re.match(r"^//([a-zA-Z])/(.*)$", p)
    if m:
        p = m.group(1) + ":/" + m.group(2)
    return p.lower().rstrip("/")


def path_matches(pattern, path):
    pat, p = norm_path(pattern), norm_path(path)
    if not p:
        return False
    if pat.endswith("/**"):
        base = pat[:-3]
        return p == base or p.startswith(base + "/")
    if pat.endswith("*"):
        return p.startswith(pat[:-1])
    return p == pat


def abs_path(p):
    return os.path.normpath(os.path.join(CWD, str(p))) if p else CWD


def inside(p, base):
    a, b = os.path.normcase(abs_path(p)), os.path.normcase(os.path.normpath(base))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def rules():
    return SETTINGS["allow"] + SESSION_RULES


def bash_allowed(cmd):
    cmd = cmd.strip()
    for r in rules():
        tool, content = parse_rule(r)
        if tool != "Bash":
            continue
        if content is None:
            return True
        for suf in (" *", ":*"):
            if content.endswith(suf):
                pre = content[:-len(suf)]
                if cmd == pre or cmd.startswith(pre + " "):
                    return True
                break
        else:
            if cmd == content:
                return True
    return False


def tool_allowed(name, inp):
    p = inp.get("file_path") or inp.get("path") or ""
    for r in rules():
        tool, content = parse_rule(r)
        if tool != name and not (tool == "Read" and name in ("Glob", "Grep")):
            continue
        if content is None:
            return True
        if name in ("Read", "Glob", "Grep", "Write", "Edit") and path_matches(content, abs_path(p)):
            return True
        if name == "WebFetch" and content.startswith("domain:") and \
                (urllib.parse.urlsplit(str(inp.get("url", ""))).hostname or "") == content[7:]:
            return True
    return False


def denied(name, inp):
    """--settings deny: Read(...) covers Read / Glob / Grep and `cat` of that file in Bash; Edit(...) covers Edit / Write."""
    for r in SETTINGS["deny"]:
        tool, content = parse_rule(r)
        if not content:
            continue
        p = inp.get("file_path") or inp.get("path")
        if name in ("Read", "Glob", "Grep") and tool == "Read" and p and path_matches(content, abs_path(p)):
            return content
        if name in ("Write", "Edit") and tool == "Edit" and p and path_matches(content, abs_path(p)):
            return content
        if name == "Bash" and tool == "Read":
            words = re.findall(r"[^\s'\"]+", str(inp.get("command", "")))
            if words and words[0] == "cat" and any(path_matches(content, abs_path(w)) for w in words[1:]):
                return content
    return None


def apply_updates(updates):
    for u in updates or []:
        if not isinstance(u, dict):
            continue
        t = u.get("type")
        if t == "addRules" and u.get("behavior", "allow") == "allow":
            for r in u.get("rules") or []:
                SESSION_RULES.append(r["toolName"] + ("(%s)" % r["ruleContent"] if r.get("ruleContent") else ""))
        elif t == "addDirectories":
            EXTRA_DIRS.extend(u.get("directories") or [])
        elif t == "setMode" and u.get("mode"):
            STATE["mode"] = u["mode"]


# ---- turn output ---------------------------------------------------------------------------------------------
def assistant(block, mid, aborted=False):
    ev = {"type": "assistant", "message": {"id": mid, "type": "message", "role": "assistant", "model": STATE["model"],
                                           "content": [block], "stop_reason": None, "usage": {"input_tokens": 0, "output_tokens": 0}},
          "parent_tool_use_id": None, "session_id": SESSION, "uuid": uid()}
    if aborted:
        ev["aborted"] = True
    emit(ev)
    if TRANS is not None:
        TRANS.row("assistant", ev["uuid"], message=ev["message"])


def stream(ev):
    emit({"type": "stream_event", "event": ev, "session_id": SESSION, "parent_tool_use_id": None, "uuid": uid(),
          "api_message_id": ev.pop("_mid", None)})


def say(text, chunks=3, tokens=None):
    """One streamed text block. Returns False when interrupted while streaming."""
    mid = msg_id()
    stream({"type": "message_start", "message": {"id": mid, "role": "assistant", "content": []}, "_mid": mid})
    stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}, "_mid": mid})
    parts = tokens or [text[i:i + max(1, len(text) // chunks)] for i in range(0, len(text), max(1, len(text) // chunks))] or [""]
    shown = ""
    for p in parts:
        if STATE["cancel"].is_set():
            assistant({"type": "text", "text": shown}, mid, aborted=True)
            return False
        shown += p
        stream({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p}, "_mid": mid})
        time.sleep(0.1 if tokens else 0.01)
    stream({"type": "content_block_stop", "index": 0, "_mid": mid})
    stream({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"input_tokens": 10, "output_tokens": 5}, "_mid": mid})
    stream({"type": "message_stop", "_mid": mid})
    assistant({"type": "text", "text": text}, mid)
    return True


def result(ok_=True, reason="completed", text="", tools=0):
    if ok_ and (STATE.get("hooks") or {}).get("Stop"):
        for r in hook("Stop", {"stop_hook_active": False, "last_assistant_message": text}):
            if r.get("decision") == "block":
                STATE["hook_ctx"].append("STOP: %s" % r.get("reason"))
                say("mock-continued")
                hook("Stop", {"stop_hook_active": True, "last_assistant_message": "mock-continued"})
                text = "mock-continued"
                break
    emit({"type": "result", "subtype": "success" if ok_ else "error_during_execution", "is_error": not ok_, "duration_ms": 12,
          "duration_api_ms": 5, "num_turns": 1, "result": text if ok_ else None, "stop_reason": "end_turn" if ok_ else "tool_use",
          "session_id": SESSION, "total_cost_usd": 0.5, "usage": {"input_tokens": 10, "output_tokens": 5},
          "permission_denials": [], "terminal_reason": reason, "uuid": uid(), "queued_turn_count": 0})
    if TRANS is not None:
        TRANS.end()


def user_event(content, tur=None, meta=None, replay=False, u=None):
    ev = {"type": "user", "message": {"role": "user", "content": content}, "session_id": SESSION, "parent_tool_use_id": None,
          "uuid": u or uid(), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}
    if replay:
        ev["isReplay"] = True                                    # the echo of OUR message (--replay-user-messages)
    if tur is not None:
        ev["tool_use_result"] = tur
    if meta is not None:
        ev["tool_result_meta"] = meta
    emit(ev)
    if TRANS is not None:
        if replay:
            sent = STATE.get("content")
            TRANS.prompt(ev["uuid"], sent if sent is not None else content, text_of(ev))
        else:
            TRANS.row("user", ev["uuid"], message=ev["message"], **({"toolUseResult": tur} if tur is not None else {}))


# ---- tools ---------------------------------------------------------------------------------------------------
def needs_ask(name, inp):
    if name in ("AskUserQuestion", "ExitPlanMode"):
        return True
    if STATE["mode"] == "bypassPermissions":
        return False
    if name in ("Read", "Glob", "Grep"):
        p = inp.get("file_path") or inp.get("path")
        if not p or inside(p, CWD) or any(inside(p, d) for d in EXTRA_DIRS):
            return False
        return not tool_allowed(name, inp)
    if name in ("Write", "Edit"):
        if tool_allowed(name, inp):
            return False
        p = inp.get("file_path")
        if p and not inside(p, CWD) and not any(inside(p, d) for d in EXTRA_DIRS):
            return True
        return STATE["mode"] != "acceptEdits"
    if name == "Bash":
        cmd = str(inp.get("command", "")).strip()
        return cmd not in READ_ONLY_BASH and not bash_allowed(cmd)
    if name == "WebFetch":
        return not tool_allowed(name, inp)
    return True


def suggestions(name, inp):
    """Shaped like the real engine's (PROTOCOL.md 16)."""
    if name == "Bash":
        words = str(inp.get("command", "")).split()
        rule = " ".join(words[:2]) + " *" if len(words) > 1 else " ".join(words)
        return [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": rule}], "behavior": "allow",
                 "destination": "localSettings"}]
    if name in ("Write", "Edit"):
        out = [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
        p = inp.get("file_path")
        if p and not inside(p, CWD):
            out.insert(0, {"type": "addDirectories", "directories": [os.path.dirname(abs_path(p))], "destination": "session"})
        return out
    if name in ("Read", "Glob", "Grep"):
        d = os.path.dirname(abs_path(inp.get("file_path") or inp.get("path")))
        content = "/%s/**" % d if os.name != "nt" else "//%s/%s/**" % (d[0].lower(), d[3:].replace("\\", "/"))
        return [{"type": "addRules", "rules": [{"toolName": "Read", "ruleContent": content}], "behavior": "allow",
                 "destination": "session"}]
    if name == "WebFetch":
        host = urllib.parse.urlsplit(str(inp.get("url", ""))).hostname or ""
        return [{"type": "addRules", "rules": [{"toolName": "WebFetch", "ruleContent": "domain:" + host}],
                 "behavior": "allow", "destination": "localSettings"}]
    if name.startswith("mcp__"):                        # PROTOCOL.md 20 (Q32)
        return [{"type": "addRules", "rules": [{"toolName": name}], "behavior": "allow", "destination": "localSettings"}]
    return []


def ask(name, inp, tool_id):
    """Emit can_use_tool and wait. Returns ('allow', input, updates) / ('deny', message, interrupt) / ('cancel',)."""
    rid = uid()
    rq = {"subtype": "can_use_tool", "tool_name": name, "display_name": name, "input": inp, "description": "scripted",
          "permission_suggestions": suggestions(name, inp), "tool_use_id": tool_id}
    if name in ("AskUserQuestion", "ExitPlanMode"):
        rq["requires_user_interaction"] = True
    else:
        rq["decision_reason"] = "This command requires approval"
        rq["decision_reason_type"] = "other"
    box = {"event": threading.Event(), "resp": None}
    ANSWERS[rid] = box
    STATE["waiting"] = rid
    emit({"type": "control_request", "request_id": rid, "request": rq})
    while not box["event"].wait(0.05):
        if STATE["cancel"].is_set():
            emit({"type": "control_cancel_request", "request_id": rid})
            STATE["waiting"] = None
            return ("cancel",)
    STATE["waiting"] = None
    r = box["resp"] or {}
    if r.get("behavior") == "allow":
        return ("allow", r.get("updatedInput", inp), r.get("updatedPermissions"))
    return ("deny", r.get("message", "denied"), bool(r.get("interrupt")))


def refuse(name, tool_id, text, reason_type):
    emit({"type": "system", "subtype": "permission_denied", "tool_name": name, "tool_use_id": tool_id,
          "decision_reason_type": reason_type, "message": text, "uuid": uid(), "session_id": SESSION})
    user_event([{"type": "tool_result", "tool_use_id": tool_id, "content": text, "is_error": True}])


def transcript_path():
    if HOME:
        return os.path.join(HOME, "projects", project_folder(CWD), SESSION + ".jsonl")
    return os.path.join(CWD, ".mock-transcripts", SESSION + ".jsonl")


def hook(event, fields, name=None, tool_id=None):
    """Call the host's callbacks for one event; keeps each additionalContext as "EVENT: text"; -> the answers."""
    out = []
    for entry in (STATE.get("hooks") or {}).get(event) or []:
        m = entry.get("matcher")
        if m and name is not None and not re.fullmatch(m, name):
            continue
        for cid in entry.get("hookCallbackIds") or []:
            rid = uid()
            box = {"event": threading.Event(), "resp": None}
            ANSWERS[rid] = box
            inp = dict({"session_id": SESSION, "cwd": CWD, "transcript_path": transcript_path(), "hook_event_name": event,
                        "permission_mode": STATE["mode"]}, **fields)
            rq = {"subtype": "hook_callback", "callback_id": cid, "input": inp}
            if tool_id:
                rq["tool_use_id"] = tool_id
            emit({"type": "control_request", "request_id": rid, "request": rq})
            if not box["event"].wait(10):
                continue
            r = box["resp"] or {}
            out.append(r)
            hso = r.get("hookSpecificOutput") or {}
            if hso.get("additionalContext"):
                STATE["hook_ctx"].append("%s: %s" % (event, hso["additionalContext"]))
    return out


def sdk_call(server, tool, args, tool_id):
    """The host's own MCP server (type "sdk"): tools/call wrapped in control_request mcp_message."""
    rid = uid()
    box = {"event": threading.Event(), "resp": None}
    ANSWERS[rid] = box
    emit({"type": "control_request", "request_id": rid, "request": {"subtype": "mcp_message", "server_name": server, "message": {
        "jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": tool, "arguments": args}}}})
    if not box["event"].wait(15):
        return {"content": [{"type": "text", "text": "sdk server did not answer"}], "isError": True}
    res = ((box["resp"] or {}).get("mcp_response") or {}).get("result") or {}
    return res


def post_hook(name, inp, response, tool_id):
    """The host's PostToolUse callbacks (initialize.hooks): like the engine, wait for each answer; keep the contexts."""
    for entry in (STATE.get("hooks") or {}).get("PostToolUse") or []:
        m = entry.get("matcher")
        if m and not re.fullmatch(m, name):
            continue
        for cid in entry.get("hookCallbackIds") or []:
            rid = uid()
            box = {"event": threading.Event(), "resp": None}
            ANSWERS[rid] = box
            emit({"type": "control_request", "request_id": rid, "request": {
                "subtype": "hook_callback", "callback_id": cid, "tool_use_id": tool_id,
                "input": {"session_id": SESSION, "cwd": CWD, "hook_event_name": "PostToolUse", "tool_name": name,
                          "tool_input": inp, "tool_response": response, "tool_use_id": tool_id}}})
            if not box["event"].wait(10):
                continue
            hso = (box["resp"] or {}).get("hookSpecificOutput") or {}
            if hso.get("additionalContext"):
                STATE["hook_ctx"].append(hso["additionalContext"])


def run_tool(name, inp, tool_id):
    """Returns True to continue the turn, False if it was aborted."""
    mid = msg_id()
    assistant({"type": "tool_use", "id": tool_id, "name": name, "input": inp}, mid)
    meta = [{"id": tool_id, "permission_decision": {"decision": "accept", "source": "config"}}]
    hit = denied(name, inp)
    if hit:                                                     # deny rules win in every mode, without asking
        refuse(name, tool_id, "Permission to use %s has been denied by a permission rule (%s)." % (name, hit), "rule")
        return True
    if STATE["mode"] == "dontAsk" and needs_ask(name, inp) and name not in ("AskUserQuestion", "ExitPlanMode"):
        refuse(name, tool_id, "Permission to use %s has been denied because Claude Code is running in don't ask mode." % name,
               "mode")
        return True
    updates = None
    if needs_ask(name, inp):
        d = ask(name, inp, tool_id)
        if d[0] == "cancel" or (d[0] == "deny" and d[2]):
            user_event([{"type": "tool_result", "tool_use_id": tool_id, "is_error": True,
                         "content": "The user doesn't want to proceed with this tool use. The tool use was rejected."}])
            user_event([{"type": "text", "text": "[Request interrupted by user for tool use]"}])
            result(False, "aborted_tools")
            return False
        if d[0] == "deny":
            user_event([{"type": "tool_result", "tool_use_id": tool_id, "is_error": True, "content": d[1]}])
            return True
        inp, updates = d[1], d[2]
        meta = [{"id": tool_id, "permission_decision": {"decision": "accept", "source": "user_temporary"}}]
    time.sleep(0.02)
    hook("PreToolUse", {"tool_name": name, "tool_input": inp, "tool_use_id": tool_id}, name=name, tool_id=tool_id)
    if name.startswith("mcp__"):
        server = name[5:].split("__", 1)[0]
        if server not in STATE["mcp"]:
            out = "Error: No such tool available: %s" % name
            user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": out, "is_error": True}], out, meta)
        elif (STATE["mcp"][server] or {}).get("type") == "sdk":
            r = sdk_call(server, name.split("__", 2)[2], inp, tool_id)
            content = [c for c in r.get("content") or [] if isinstance(c, dict)]
            blk = {"tool_use_id": tool_id, "type": "tool_result", "content": content}
            if r.get("isError"):
                blk["is_error"] = True
            user_event([blk], content, meta)
        elif (STATE["mcp"][server] or {}).get("type") == "stdio":
            try:
                r = stdio_call(server, STATE["mcp"][server], name.split("__", 2)[2], inp)
            except Exception as e:
                r = {"content": [{"type": "text", "text": "stdio error: %s" % e}], "isError": True}
            content = [({"type": "image", "source": {"type": "base64", "media_type": c.get("mimeType"), "data": c.get("data")}}
                        if c.get("type") == "image" else c) for c in r.get("content") or []]
            blk = {"tool_use_id": tool_id, "type": "tool_result", "content": content}
            if r.get("isError"):
                blk["is_error"] = True
            user_event([blk], content, meta)
        else:
            out = [{"type": "text", "text": "%s ok %s" % (name, json.dumps(inp, sort_keys=True))}]
            user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": out}], out, meta)
        apply_updates(updates)
        return True
    if name == "WebFetch":
        page = str(inp.get("_page") or "mock page")
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": page}],
                   {"bytes": len(page), "code": 200, "codeText": "OK", "result": page, "durationMs": 5, "url": inp.get("url")}, meta)
        post_hook(name, inp, {"bytes": len(page), "code": 200, "result": page, "url": inp.get("url")}, tool_id)
        apply_updates(updates)
        return True
    if name == "Write" and HOME and CHECKPOINTS and inp.get("file_path") and inside(inp["file_path"], CWD):
        p = abs_path(inp["file_path"])                  # G6 tests: a real write, so files can be put back
        FILES.before_write(p)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(inp.get("content", ""))
    if name == "Write":
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": "File created successfully at: %s" % inp.get("file_path")}],
                   {"type": "create", "filePath": inp.get("file_path"), "content": inp.get("content", ""), "structuredPatch": [],
                    "originalFile": None, "userModified": False}, meta)
    elif name == "Edit":
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": "The file has been updated successfully."}],
                   {"filePath": inp.get("file_path"), "oldString": inp.get("old_string", ""), "newString": inp.get("new_string", ""),
                    "originalFile": inp.get("old_string", ""), "replaceAll": False, "userModified": False,
                    "structuredPatch": [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1,
                                         "lines": ["-" + inp.get("old_string", ""), "+" + inp.get("new_string", "")]}]}, meta)
    elif name == "Bash":
        if inp.get("_fail"):
            out = "Error: mock failure (exit 1)"
            user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": out, "is_error": True}], out, meta)
        else:
            out = "x" * int(inp.get("_kb", 0)) * 1024 if inp.get("_kb") else str(inp.get("_out") or "mock-output")
            user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": out, "is_error": False}],
                       {"stdout": out, "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False}, meta)
            post_hook(name, inp, {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}, tool_id)
    elif name == "Read":
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": "1\tmock"}],
                   {"type": "text", "file": {"filePath": inp.get("file_path"), "content": "mock", "numLines": 1, "startLine": 1, "totalLines": 1}}, meta)
    elif name == "AskUserQuestion":
        answers = inp.get("answers") or {}
        user_event([{"tool_use_id": tool_id, "type": "tool_result",
                     "content": "Your questions have been answered: %s. You can now continue with these answers in mind." % json.dumps(answers)}])
    elif name == "ExitPlanMode":
        STATE["mode"] = "default"                       # a plain allow ends plan mode; a setMode update below wins
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": "User has approved exiting plan mode. You can now proceed."}])
    else:
        user_event([{"tool_use_id": tool_id, "type": "tool_result", "content": "ok"}])
    apply_updates(updates)
    return True


# ---- one user turn -------------------------------------------------------------------------------------------
DIRECTIVE = re.compile(r"\[\[(\w+)\s*:?\s*(.*?)\]\]", re.S)


def interrupted_between_tools():
    if STATE["cancel"].is_set():
        user_event([{"type": "text", "text": "[Request interrupted by user]"}])
        result(False, "aborted_tools")
        return True
    return False


AUTO_TURN = "\x00auto-turn"         # inbox item: the engine answers a background task that ended


def bg_agent(secs):
    tool_id, task = "toolu_" + uuid.uuid4().hex[:16], "a" + uuid.uuid4().hex[:16]
    inp = {"description": "mock agent", "prompt": "look around", "subagent_type": "general-purpose"}
    assistant({"type": "tool_use", "id": tool_id, "name": "Agent", "input": inp}, msg_id())
    emit({"type": "system", "subtype": "task_started", "task_id": task, "tool_use_id": tool_id, "description": "mock agent",
          "task_type": "local_agent", "is_backgrounded": True, "session_id": SESSION, "uuid": uid()})
    user_event([{"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": "Async agent launched successfully."}]}],
               tur={"isAsync": True, "status": "async_launched", "agentId": task, "description": "mock agent"})

    def finish():
        time.sleep(secs)
        emit({"type": "system", "subtype": "task_notification", "task_id": task, "tool_use_id": tool_id, "status": "completed",
              "summary": "mock agent result", "session_id": SESSION, "uuid": uid()})
        INBOX.put(None, AUTO_TURN)
    threading.Thread(target=finish, daemon=True).start()


MOCK_COMMANDS = [{"name": n, "description": d, "argumentHint": a, "builtin": True} for n, d, a in (
    ("compact", "Clear conversation history but keep a summary in context", "<optional custom summarization instructions>"),
    ("context", "Show current context usage", ""), ("rename", "Rename the current conversation", "[name]"),
    ("clear", "Start a new conversation", "[name]"), ("init", "Initialize a new CLAUDE.md file", ""),
    ("cost", "Show the total cost", ""), ("code-review", "Review the current diff", "[low|medium|high]"))]


def local_command(text):
    """What 2.1.328 does with /context, /rename X, /compact (PROTOCOL.md 23): no echo, no model; False = not one of them."""
    name, _, args = text[1:].partition(" ")

    def synthetic(out):                            # the engine's made-up answer that holds the output (g10_probe5)
        emit({"type": "assistant", "message": {"id": uid(), "type": "message", "role": "assistant", "model": "<synthetic>",
                                               "content": [{"type": "text", "text": out}], "stop_reason": "end_turn"},
              "parent_tool_use_id": None, "session_id": SESSION, "uuid": uid()})
        result(True, text=out)
    if name == "context":
        synthetic("## Context Usage\n\n**Tokens:** 12k / 1m (1%)")
    elif name == "rename" and args.strip():
        emit({"type": "system", "subtype": "session_title_changed", "title": args.strip(), "session_id": SESSION, "uuid": uid()})
        synthetic("Session renamed to: " + args.strip())
    elif name == "compact":
        hook("PreCompact", {"trigger": "manual", "custom_instructions": args.strip() or None})
        emit({"type": "system", "subtype": "status", "status": "compacting", "session_id": SESSION, "uuid": uid()})
        emit({"type": "system", "subtype": "status", "status": None, "compact_result": "success", "session_id": SESSION, "uuid": uid()})
        emit({"type": "system", "subtype": "compact_boundary", "session_id": SESSION, "uuid": uid(),
              "compact_metadata": {"trigger": "manual", "pre_tokens": 6163, "post_tokens": 3427}})
        hook("SessionStart", {"source": "compact", "model": STATE["model"]})
        user_event("<local-command-stdout>Compacted </local-command-stdout>", replay=True)
        result(True, text="")
    else:
        return False
    return True


def turn(text, u=None):
    STATE["cancel"].clear()
    STATE["turn"] += 1
    emit({"type": "system", "subtype": "status", "status": "requesting", "permissionMode": STATE["mode"], "session_id": SESSION, "uuid": uid()})
    emit({"type": "system", "subtype": "init", "cwd": CWD, "session_id": SESSION, "model": STATE["model"], "permissionMode": STATE["mode"],
          "tools": [] if TOOLS_OFF else ["Bash", "Edit", "Read", "Write", "Glob", "Grep"], "claude_code_version": "mock",
          "mcp_servers": [], "mock_args": ARGS, "mock_env_profile": os.environ.get("CC_FREE_PROFILE"),
          "mock_settings": SETTINGS, "mock_session_rules": list(SESSION_RULES), "uuid": uid(),
          # like the real engine: its auto-memory folder (only when the mock keeps transcripts)
          **({"memory_paths": {"auto": os.path.join(HOME, "projects", project_folder(CWD), "memory") + "\\"}} if HOME else {})})
    if text.startswith("/") and local_command(text):         # G10: a slash command that runs in the engine itself
        return
    if text == AUTO_TURN:                          # no echo: nothing of ours started it
        say("noted")
        result(True, text="noted")
        return
    hook("UserPromptSubmit", {"prompt": text})
    user_event([{"type": "text", "text": text}], replay=True, u=u)
    d = DIRECTIVE.search(text)
    kind, arg = (d.group(1), d.group(2).strip()) if d else ("plain", text)
    if kind == "crash":
        os._exit(3)
    if kind == "bgagent":
        bg_agent(float(arg or 0.5))
        say("mock-done")
        result(True, text="mock-done", tools=1)
        return
    if kind == "garbage":
        emit("this is not json")
        emit("[1, 2, 3]")
        kind, arg = "say", "ok"
    if kind == "slow":
        if not say("tok " * int(arg or 10), tokens=["tok "] * int(arg or 10)):
            user_event([{"type": "text", "text": "[Request interrupted by user]"}])
            result(False, "aborted_streaming")
            return
        result(True, text="slow done")
        return
    if kind in ("tool", "tools", "bigout"):
        if kind == "bigout":
            calls = [("Bash", {"command": "big", "_kb": int(arg or 1)})]
        else:
            calls = []
            for part in (arg.split(";;") if kind == "tools" else [arg]):
                name, _, js = part.strip().partition("|")
                calls.append((name.strip(), json.loads(js) if js.strip() else {}))
        if TOOLS_OFF:
            say("no tools in this profile")
            result(True, text="no tools")
            return
        for i, (name, inp) in enumerate(calls):
            if i:
                time.sleep(0.2)
                if interrupted_between_tools():
                    return
            if not run_tool(name, inp, "toolu_" + uuid.uuid4().hex[:16]):
                return
        if not say("mock-done"):
            result(False, "aborted_streaming")
            return
        result(True, text="mock-done", tools=len(calls))
        return
    if kind == "strange":                          # 9r: a request kind the host does not know - does it answer at all?
        rid = uid()
        box = {"event": threading.Event(), "resp": None, "full": None}
        ANSWERS[rid] = box
        emit({"type": "control_request", "request_id": rid, "request": {"subtype": "mock_new_kind", "detail": "x"}})
        got = box["event"].wait(5)
        reply = "strange: %s" % (((box["full"] or {}).get("subtype") or "?") if got else "no answer")
        say(reply)
        result(True, text=reply)
        return
    if kind == "images":                           # G7: how many pictures (image blocks) the message carried
        c = STATE.get("content")
        n = sum(1 for x in c if isinstance(x, dict) and x.get("type") == "image") if isinstance(c, list) else 0
        say("images: %d" % n)
        result(True, text="images: %d" % n)
        return
    if kind == "mcp":
        reply = "mcp: %s%s" % (" ".join("%s=%s" % (k, (v or {}).get("url")) for k, v in sorted(STATE["mcp"].items())) or "-",
                               " strict" if STATE["strict_mcp"] else "")
        say(reply)
        result(True, text=reply)
        return
    if kind == "hookctx":
        reply = "hookctx: " + (" | ".join(STATE["hook_ctx"]) or "none")
        say(reply)
        result(True, text=reply)
        return
    if kind == "effort":
        reply = "effort: %s" % STATE["effort"] + ("" if STATE["thinking"] == "on" else " thinking: off")
        say(reply)
        result(True, text=reply)
        return
    if kind == "via":
        keep = STATE["model"]
        STATE["model"] = arg.strip() or keep
        try:
            say("seen")
        finally:
            STATE["model"] = keep
        result(True, text="seen")
        return
    if kind == "chain":
        heads = [t.split(" [[")[0] for _u, t in (TRANS.prompts if TRANS is not None else [])]
        reply = "chain: " + " | ".join(heads)
        say(reply)
        result(True, text=reply)
        return
    reply = arg if kind == "say" else "mock: " + text
    if not say(reply):
        user_event([{"type": "text", "text": "[Request interrupted by user]"}])
        result(False, "aborted_streaming")
        return
    result(True, text=reply)


# ---- the message queue (PROTOCOL.md 16: only messages that had to wait get command_lifecycle events) -------------
def lifecycle(u, state):
    emit({"type": "command_lifecycle", "command_uuid": u, "state": state, "session_id": SESSION, "uuid": uid()})


class Inbox:
    def __init__(self):
        self.cv = threading.Condition()
        self.items = []                  # [(uuid or None, text)]
        self.busy = False
        self.closed = False
        self.waited = set()

    def put(self, u, text):
        with self.cv:
            if (self.busy or self.items) and u:
                self.waited.add(u)
                lifecycle(u, "queued")
            self.items.append((u, text))
            self.cv.notify_all()

    def get(self):
        with self.cv:
            while not self.items and not self.closed:
                self.cv.wait()
            if not self.items:
                return None
            self.busy = True
            return self.items.pop(0)

    def done(self):
        with self.cv:
            self.busy = False

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def ids(self):
        with self.cv:
            return [u for u, _ in self.items if u]

    def cancel(self, u):
        with self.cv:
            for i, (x, _) in enumerate(self.items):
                if x == u:
                    del self.items[i]
                    lifecycle(u, "cancelled")
                    return True
            return False

    def cancel_all(self):
        with self.cv:
            gone = [u for u, _ in self.items if u]
            self.items = [it for it in self.items if not it[0]]
            for u in gone:
                lifecycle(u, "cancelled")            # before the control_response: the order the backend must cope with
            return gone

    def to_front(self, u):
        with self.cv:
            for i, it in enumerate(self.items):
                if it[0] == u:
                    self.items.insert(0, self.items.pop(i))
                    return True
            return False


INBOX = Inbox()
INIT = {"seen": False, "done": threading.Event()}
CONTENT = {}                     # message uuid -> its content as sent
TRANS = Transcript() if HOME else None


def worker():
    while True:
        item = INBOX.get()
        if item is None:
            return
        u, text = item
        STATE["content"] = CONTENT.pop(u, None) if u else None   # the message as sent (the transcript keeps it so)
        while INIT["seen"] and not INIT["done"].is_set():          # the real engine reads stdin in order: initialize first
            time.sleep(0.02)
        waited = u in INBOX.waited
        try:
            if waited:
                lifecycle(u, "started")
            turn(text, u)
            if waited:
                lifecycle(u, "completed")
        except BrokenPipeError:
            return
        finally:
            INBOX.done()


# ---- stdin loop ------------------------------------------------------------------------------------------------
def handle_control(ev):
    rid, rq = ev.get("request_id"), ev.get("request") or {}
    st = rq.get("subtype")
    if st == "initialize":
        STATE["hooks"] = rq.get("hooks") if isinstance(rq.get("hooks"), dict) else {}
        time.sleep(float(os.environ.get("MOCK_INIT_DELAY", "0")))
        ok(rid, {"commands": MOCK_COMMANDS, "models": [{"value": "default", "resolvedModel": MODEL}], "current_permission_mode": STATE["mode"],
                 "claude_code_version": "mock", "pid": os.getpid(), "session_state": "idle"})
        INIT["done"].set()
    elif st == "interrupt":
        if rq.get("cancel_queued"):
            gone = INBOX.cancel_all()
            STATE["cancel"].set()
            ok(rid, {"still_queued": INBOX.ids(), "cancelled": gone})
        elif rq.get("send_now") and rq.get("message_uuid"):
            moved = INBOX.to_front(rq["message_uuid"])
            STATE["cancel"].set()
            ok(rid, {"still_queued": INBOX.ids(), "send_now": "stopped" if moved else "not_queued"})
        else:
            STATE["cancel"].set()
            ok(rid, {"still_queued": INBOX.ids()})
    elif st == "cancel_async_message":
        u = rq.get("message_uuid")
        ok(rid, {"cancelled": INBOX.cancel(u), "message_uuid": u})
    elif st == "set_permission_mode":
        m = {"manual": "default"}.get(rq.get("mode"), rq.get("mode"))
        if m == "bypassPermissions" and not ALLOW_BYPASS:
            err(rid, "Cannot set permission mode to bypassPermissions because the session was not launched with "
                     "--dangerously-skip-permissions", "bypass_not_launched")
        elif m in ("default", "acceptEdits", "plan", "dontAsk", "auto", "bypassPermissions"):
            STATE["mode"] = m
            ok(rid, {"mode": m})
        else:
            err(rid, "bad mode")
    elif st == "set_max_thinking_tokens":        # DESIGN 9s: 0 = thinking off, null = back to the default
        STATE["thinking"] = "off" if rq.get("max_thinking_tokens") == 0 else "on"
        ok(rid, {})
    elif st == "apply_flag_settings":
        sets = rq.get("settings")
        if not isinstance(sets, dict):
            err(rid, "apply_flag_settings: settings must be an object", "invalid_shape")
        else:
            if "effortLevel" in sets:
                STATE["effort"] = sets["effortLevel"] or flag("--effort")
            ok(rid, {})
    elif st == "mcp_set_servers":
        new = rq.get("servers")
        if not isinstance(new, dict):
            err(rid, "mcp_set_servers: servers must be an object", "invalid_shape")
        else:
            old = STATE["mcp"]
            added = [k for k in new if k not in old or old[k] != new[k]]
            removed = [k for k in old if k not in new]      # like 2.1.332: --mcp-config ones too (h5_probe E)
            for k in removed + [k for k in added if k in old]:
                stdio_stop(k)                           # like the engine: a removed / changed server is ended
            STATE["mcp"] = dict(new)
            ok(rid, {"added": added, "removed": removed, "errors": {}})
    elif st == "mcp_status":
        ok(rid, {"mcpServers": [{"name": k, "status": "connected", "config": v, "source": "dynamic"}
                                for k, v in STATE["mcp"].items()]})
    elif st == "set_model":
        STATE["model"] = rq.get("model") or MODEL
        ok(rid, {"model": STATE["model"]})
    elif st == "rewind_files":
        u = rq.get("user_message_id")
        if not CHECKPOINTS:
            err(rid, "File rewinding is not enabled.")
        elif not on_chain(u) or FILES.target(u) is None:
            ok(rid, {"canRewind": False, "error": "No file checkpoint found for this message."})
        elif rq.get("dry_run"):
            changed = FILES.rewind(u, dry=True)
            ok(rid, {"canRewind": True, "filesChanged": changed, "insertions": len(changed), "deletions": len(changed)})
        else:
            FILES.rewind(u)
            ok(rid, {"canRewind": True, "skippedLinks": 0})
    elif st == "get_context_usage":
        win = int(flag("--autocompact")) if (flag("--autocompact") or "").isdigit() else 1000000
        used = 12000 + 500 * STATE["turn"]
        ok(rid, {"categories": [{"id": "system_prompt", "name": "System prompt", "tokens": 2000, "kind": "used"},
                                {"id": "system_tools", "name": "System tools", "tokens": 8000, "kind": "used"},
                                {"id": "messages", "name": "Messages", "tokens": used - 10000, "kind": "used"},
                                {"id": "autocompact_buffer", "name": "Autocompact buffer", "tokens": 33000, "kind": "buffer"},
                                {"id": "free_space", "name": "Free space", "tokens": win - used - 33000, "kind": "free"}],
                 "totalTokens": used, "maxTokens": win, "rawMaxTokens": win, "percentage": round(used * 100 / win),
                 "autoCompactThreshold": win - 33000, "isAutoCompactEnabled": True, "model": STATE["model"],
                 "autocompactSource": "settings" if flag("--autocompact", "").isdigit() else "unknown-model",
                 "messageBreakdown": {"userMessageTokens": 300, "assistantMessageTokens": 200, "toolCallTokens": 0,
                                      "toolResultTokens": 0, "attachmentTokens": used - 10500}, "gridRows": [[1, 2]],
                 "memoryFiles": [{"path": "C:\\proj\\CLAUDE.md", "type": "Project", "tokens": 375}],
                 "mcpTools": [{"name": "mcp__github__list_issues", "serverName": "github", "tokens": 610, "isLoaded": False}],
                 "agents": [], "skills": {"totalSkills": 1, "includedSkills": 1, "tokens": 90,
                                          "skillFrontmatter": [{"name": "dataviz", "source": "bundled", "tokens": 90}]}})
    else:
        err(rid, "Unsupported control request subtype: %s" % st, "unsupported_request")


def main():
    if TRANS is not None:
        TRANS.start()
        target = flag("--rewind-files")
        if target:                                    # a standalone operation: no conversation, no stdin
            if not on_chain(target):
                sys.stderr.write("Error: --rewind-files requires a user message UUID, but %s is not a user message in "
                                 "this session\n" % target)
                sys.exit(1)
            FILES.rewind(target)
            print("Files rewound to state at message %s" % target)
            sys.exit(0)
    threading.Thread(target=worker, daemon=True).start()
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "control_request":
            if (ev.get("request") or {}).get("subtype") == "initialize":
                INIT["seen"] = True
            threading.Thread(target=handle_control, args=(ev,), daemon=True).start()
        elif t == "control_response":
            resp = ev.get("response") or {}
            box = ANSWERS.get(resp.get("request_id"))
            if box is not None:
                box["resp"] = resp.get("response") or {}
                box["full"] = resp
                box["event"].set()
            emit(ev)                                              # the real engine echoes host control_responses
        elif t == "user":
            content = (ev.get("message") or {}).get("content") or []
            text = content if isinstance(content, str) else "".join(
                b.get("text", "") for b in content if isinstance(b, dict) and b.get("type", "text") == "text")
            if ev.get("uuid"):
                CONTENT[ev["uuid"]] = content
            INBOX.put(ev.get("uuid"), text)
    INBOX.close()


if __name__ == "__main__":
    main()
