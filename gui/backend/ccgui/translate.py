"""Engine events (PROTOCOL.md section 5) -> display events for the browser UI.

A Translator is per engine process (it remembers tool calls and text blocks between events). feed() returns a list of
plain dicts; an event with "persist": False is live-only (streaming deltas) and is not kept in the replay log.

Display event types:
  session_info  mode  text_start  text_delta  text  tool  tool_result  ask  ask_cancel  notice  task  queue  done
  auto_turn
(user messages are emitted by the session at send time; the engine's replay echo is dropped here.)

Every engine turn starts with system/init. A turn of ours is echoed next (--replay-user-messages); a turn the engine starts
by itself - it answers a background task (an async sub-agent, a background command) that ended - goes straight to the
model's output. That one gets an 'auto_turn' event first (PROTOCOL.md section 17).
"""
import base64
import sys
import os
import io
import difflib
import time

MAX_STR = 100000            # per string shown in the UI (the answer to a permission request uses the original input)
MAX_HUNK_LINES = 400
INTERRUPT_PREFIX = "[Request interrupted by user"
EDIT_TOOLS = ("Write", "Edit", "NotebookEdit", "MultiEdit")


def clip(s, n=MAX_STR):
    if isinstance(s, str) and len(s) > n:
        return s[:n] + "\n… (已截断，共 %d 字符)" % len(s)
    return s


def clip_deep(o, n=MAX_STR, depth=0):
    if depth > 6:
        return None
    if isinstance(o, str):
        return clip(o, n)
    if isinstance(o, list):
        return [clip_deep(x, n, depth + 1) for x in o[:200]]
    if isinstance(o, dict):
        return {k: clip_deep(v, n, depth + 1) for k, v in list(o.items())[:80]}
    return o


# ---- diff helpers ------------------------------------------------------------------------------------------
def _count(hunks):
    add = sum(1 for h in hunks for x in h["lines"] if x[0] == "+")
    dele = sum(1 for h in hunks for x in h["lines"] if x[0] == "-")
    return add, dele


def hunks_from_patch(patch):
    """structuredPatch (engine) -> [{'os','ns','lines':[[ch,text]]}], or None when it is not usable."""
    if not isinstance(patch, list) or not patch:
        return None
    out = []
    for h in patch:
        if not isinstance(h, dict) or not isinstance(h.get("lines"), list):
            return None
        lines = [[l[0], clip(l[1:], 4000)] for l in h["lines"] if isinstance(l, str) and l[:1] in (" ", "+", "-")]
        out.append({"os": int(h.get("oldStart") or 1), "ns": int(h.get("newStart") or 1), "lines": lines[:MAX_HUNK_LINES]})
    return out


def hunks_from_content(content):
    lines = (content or "").replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [{"os": 0, "ns": 1, "lines": [["+", clip(x, 4000)] for x in lines[:MAX_HUNK_LINES]]}]


def hunks_diff(old, new, ctx=3):
    a, b = (old or "").replace("\r\n", "\n").split("\n"), (new or "").replace("\r\n", "\n").split("\n")
    hunks, cur = [], None
    for n, line in enumerate(difflib.unified_diff(a, b, n=ctx, lineterm="")):
        if n < 2:
            continue
        if line.startswith("@@"):
            try:
                head = line.split("@@")[1].split()                       # ['-12,3', '+12,4']
                os_ = int(head[0][1:].split(",")[0])
                ns_ = int(head[1][1:].split(",")[0])
            except (IndexError, ValueError):
                os_, ns_ = 1, 1
            cur = {"os": os_, "ns": ns_, "lines": []}
            hunks.append(cur)
        elif cur is not None and line[:1] in (" ", "-", "+"):
            cur["lines"].append([line[0], clip(line[1:], 4000)])
    for h in hunks:
        h["lines"] = h["lines"][:MAX_HUNK_LINES]
    return hunks


def block_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(x.get("text", "") for x in content if isinstance(x, dict))
    return ""


def _thumb_sips(b64, width=480):
    """macOS without Pillow: the system's own `sips` makes the thumbnail (nothing to install)."""
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("sips"):
        return None
    d = tempfile.mkdtemp(prefix="ccthumb-")
    try:
        src, dst = os.path.join(d, "in"), os.path.join(d, "out.jpg")
        with open(src, "wb") as fh:
            fh.write(base64.b64decode(b64))
        for q in (60, 45, 30):
            r = subprocess.run(["sips", "-Z", str(width), "-s", "format", "jpeg", "-s", "formatOptions", str(q), src,
                                "--out", dst], capture_output=True, timeout=20)
            if r.returncode != 0 or not os.path.isfile(dst):
                return None
            with open(dst, "rb") as fh:
                url = "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode("ascii")
            if len(url) < 60000:
                return url
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _thumb(b64, width=480):
    """A small JPEG (data URL) of one picture a tool returned (G9: computer-control screenshots), for the page."""
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return _thumb_sips(b64, width) if sys.platform == "darwin" else None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(base64.b64decode(b64)))
        im.load()
        im = im.convert("RGB")
        im.thumbnail((width, width))
        for q in (60, 45, 30):
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q)
            url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            if len(url) < 60000:
                return url
    except Exception:                                  # no Pillow, a broken picture: no thumbnail, nothing else changes
        return None
    return None


def result_images(content, limit=4):
    """Thumbnails of the image blocks in a tool_result's content."""
    out = []
    for x in content if isinstance(content, list) else []:
        if isinstance(x, dict) and x.get("type") == "image":
            src = x.get("source") or {}
            if src.get("type") == "base64" and isinstance(src.get("data"), str):
                t = _thumb(src["data"])
                if t:
                    out.append(t)
            if len(out) >= limit:
                break
    return out


def normalize_result(tur, text):
    """tool_use_result (+ the plain text of the tool_result block) -> {'kind': bash/read/edit/write/text, ...}."""
    if isinstance(tur, dict):
        if tur.get("isAsync") and tur.get("status") == "async_launched":
            # 2.1.328 runs sub-agents in the background by default; the text is the engine's note to the model
            return {"kind": "text", "text": "已在后台开始。做完后引擎会通知模型，这期间可以接着聊。", "background": True}
        if "stdout" in tur:
            return {"kind": "bash", "stdout": clip(tur.get("stdout") or ""), "stderr": clip(tur.get("stderr") or ""),
                    "interrupted": bool(tur.get("interrupted"))}
        f = tur.get("file")
        if tur.get("type") == "text" and isinstance(f, dict):
            return {"kind": "read", "path": f.get("filePath", ""), "content": clip(f.get("content") or ""),
                    "start": f.get("startLine") or 1, "lines": f.get("numLines")}
        if "oldString" in tur and "newString" in tur:
            hunks = hunks_from_patch(tur.get("structuredPatch"))
            if hunks is None:
                old = (tur.get("originalFile") or "")
                new = old.replace(tur["oldString"], tur["newString"]) if tur.get("replaceAll") else \
                    old.replace(tur["oldString"], tur["newString"], 1)
                hunks = hunks_diff(old, new)
            add, dele = _count(hunks)
            return {"kind": "edit", "path": tur.get("filePath", ""), "hunks": hunks, "add": add, "dele": dele}
        if tur.get("type") in ("create", "update") and "filePath" in tur:
            create = tur.get("type") == "create" or not tur.get("originalFile")
            hunks = hunks_from_patch(tur.get("structuredPatch"))
            if hunks is None:
                hunks = hunks_from_content(tur.get("content")) if create else \
                    hunks_diff(tur.get("originalFile"), tur.get("content"))
            add, dele = _count(hunks)
            return {"kind": "write", "path": tur["filePath"], "create": create, "hunks": hunks, "add": add, "dele": dele}
    return {"kind": "text", "text": clip(text or "")}


# ---- the translator ----------------------------------------------------------------------------------------
class Translator:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.tools = {}                 # tool_use_id -> {'name','input','t0'}
        self.blocks = {}                # api message id -> number of blocks seen so far
        self.turn_tools = 0
        self.info = {}                  # last session_info fields
        self.memory_dir = None          # the engine's auto-memory folder (system/init memory_paths.auto)
        self.mode = None
        self.unknown = 0
        self.turn_open = None           # 'init' from system/init until we see whose turn it is: 'user' (echo) / 'auto'
        self.bg = {}                    # task id -> description, for tasks running in the background
        self.bg_tools = set()           # the tool calls that started background tasks (their sub-agents' calls are not counted)
        self.bg_done = []               # ... the ones that ended since the last turn began (what an auto turn answers)
        self.expect_model = None        # G7: the profile id the engine runs as; an answer from another one gets a 'via' note
        self.namer = None               # G7: profile id -> display name (None when unknown)
        self.via_seen = set()
        self.turn_said = False          # G10: the main agent wrote text this turn (else a command's output is shown)

    def feed(self, ev):
        t = ev.get("type")
        parent = ev.get("parent_tool_use_id")
        pre = []
        if t == "assistant" and not parent and self.turn_open == "init" and (ev.get("message") or {}).get("model") == "<synthetic>":
            # G10: a slash command that ran in the engine itself (/context, /rename, /cost ...): no echo, one made-up answer
            # holding its output (g10_probe5). It is the command's output, not the model's answer, and not an automatic turn.
            self.turn_open = "user"
            self.turn_said = True
            body = "\n".join(b.get("text") or "" for b in ((ev.get("message") or {}).get("content") or [])
                             if isinstance(b, dict) and b.get("type") == "text").strip()
            return [{"type": "command_output", "text": clip(body)}] if body else []
        if self.turn_open == "init" and not parent:
            if t == "user" and ev.get("isReplay"):
                self.turn_open, self.bg_done = "user", []
            elif t in ("assistant", "stream_event", "control_request", "result"):
                pre = [{"type": "auto_turn", "after": self.bg_done[-5:]}]
                self.turn_open, self.bg_done = "auto", []
        out = []
        if t == "system":
            out = self._system(ev)
        elif t == "stream_event":
            out = self._stream(ev)
        elif t == "assistant":
            out = self._assistant(ev)
        elif t == "user":
            out = self._user(ev)
        elif t == "control_request":
            out = self._request(ev)
        elif t == "control_cancel_request":
            out = [{"type": "ask_cancel", "rid": ev.get("request_id")}]
        elif t == "command_lifecycle":            # a queued message: queued / started / completed / cancelled (PROTOCOL 16)
            if ev.get("command_uuid") and ev.get("state"):
                out = [{"type": "queue", "uuid": ev.get("command_uuid"), "state": ev.get("state")}]
        elif t == "result":
            out = self._result(ev, parent)
        elif t == "conversation_reset":           # only /clear does this; the GUI never sends it (PROTOCOL.md 23)
            out = [{"type": "notice", "level": "warn", "text": "引擎开始了一个新对话（/clear）。这里的记录到此为止。"}]
        else:
            self.unknown += 1
        if t == "assistant" and not parent and any(e.get("type") == "text" for e in out):
            self.turn_said = True
        if parent:
            for e in out:
                e["parent"] = parent
        if t == "result" and not parent:
            self.turn_open = None
        return pre + out

    # -- system ---------------------------------------------------------------------------------------------
    def _system(self, ev):
        st = ev.get("subtype")
        out = []
        if st == "init":
            self.turn_open = "init"
            mp = ev.get("memory_paths")
            # the engine's auto-memory folder: the memory helper (memory.py) writes there; None when auto memory is off
            self.memory_dir = mp.get("auto") if isinstance(mp, dict) and isinstance(mp.get("auto"), str) else None
            info = {"session_id": ev.get("session_id"), "model": ev.get("model"), "cwd": ev.get("cwd"),
                    "version": ev.get("claude_code_version"), "tools_n": len(ev.get("tools") or [])}
            if info != self.info:
                self.info = info
                out.append(dict(info, type="session_info"))
            out += self._mode(ev.get("permissionMode"))
        elif st == "status":
            out += self._mode(ev.get("permissionMode"))
            if ev.get("status") == "compacting":                      # G10 (PROTOCOL.md 23)
                out.append({"type": "compact", "state": "running"})
            elif ev.get("compact_result"):
                ok = ev.get("compact_result") == "success"
                e = {"type": "compact", "state": "done" if ok else "failed"}
                if not ok:
                    e["error"] = clip(str(ev.get("compact_error") or ev.get("compact_result") or ""), 300)
                out.append(e)
        elif st == "compact_boundary":
            m = ev.get("compact_metadata") or {}
            out.append({"type": "compact", "state": "boundary", "trigger": m.get("trigger"),
                        "pre": m.get("pre_tokens"), "post": m.get("post_tokens")})
        elif st == "session_title_changed" and ev.get("title"):
            out.append({"type": "title", "title": clip(str(ev["title"]), 100), "engine": True})
        elif st == "permission_denied":
            out.append({"type": "notice", "level": "warn", "tool_id": ev.get("tool_use_id"), "tool": ev.get("tool_name"),
                        "text": "已拒绝：%s（%s）" % (ev.get("tool_name") or "工具", ev.get("decision_reason_type") or "权限")})
        elif st in ("task_started", "task_notification"):
            tid = ev.get("task_id")
            if st == "task_started":
                desc = ev.get("description") or ev.get("summary") or ""
                if tid and ev.get("is_backgrounded"):
                    self.bg[tid] = desc
                    if ev.get("tool_use_id"):
                        self.bg_tools.add(ev["tool_use_id"])
            else:
                desc = self.bg.pop(tid, None)
                if desc is not None:
                    self.bg_done.append(clip(desc, 200))
            out.append({"type": "task", "task_id": tid, "tool_id": ev.get("tool_use_id"),
                        "status": "running" if st == "task_started" else ev.get("status"),
                        "summary": clip(ev.get("summary") or ev.get("description") or "", 500),
                        "description": clip(desc or "", 200), "background": bool(ev.get("is_backgrounded"))})
        return out

    def _mode(self, mode):
        if mode and mode != self.mode:
            self.mode = mode
            return [{"type": "mode", "mode": mode}]
        return []

    # -- streaming text -------------------------------------------------------------------------------------
    def _stream(self, ev):
        e = ev.get("event") or {}
        mid, idx = ev.get("api_message_id"), e.get("index")
        if e.get("type") == "content_block_start" and (e.get("content_block") or {}).get("type") == "text":
            return [{"type": "text_start", "id": "%s:%s" % (mid, idx), "persist": False}]
        if e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
            return [{"type": "text_delta", "id": "%s:%s" % (mid, idx), "text": e["delta"].get("text", ""), "persist": False}]
        return []                      # input_json_delta, thinking deltas, message_start/stop: nothing to show

    # -- assistant messages ---------------------------------------------------------------------------------
    def _assistant(self, ev):
        msg = ev.get("message") or {}
        mid = msg.get("id")
        out = []
        who = msg.get("model")
        # G7: the gateway sends a turn with new images to the vision model and says so in the answer's model name
        if who and self.expect_model and who != self.expect_model and mid not in self.via_seen and self.namer:
            name = self.namer(who)
            if name:
                self.via_seen.add(mid)
                out.append({"type": "via", "id": mid, "profile": who, "name": name, "parent": ev.get("parent_tool_use_id")})
        for b in msg.get("content") or []:
            k = self.blocks.get(mid, 0)
            self.blocks[mid] = k + 1
            bt = b.get("type")
            if bt == "text":
                if (b.get("text") or "").strip():
                    e = {"type": "text", "id": "%s:%d" % (mid, k), "text": clip(b["text"])}
                    if ev.get("aborted"):
                        e["aborted"] = True
                    out.append(e)
            elif bt == "tool_use":
                if ev.get("parent_tool_use_id") not in self.bg_tools:    # a background agent's calls belong to no turn
                    self.turn_tools += 1
                self.tools[b.get("id")] = {"name": b.get("name"), "input": b.get("input"), "t0": self.clock()}
                out.append({"type": "tool", "id": b.get("id"), "name": b.get("name"), "input": clip_deep(b.get("input"))})
            elif bt == "thinking" and (b.get("thinking") or "").strip():
                out.append({"type": "thinking", "id": "%s:%d" % (mid, k), "text": clip(b["thinking"])})
        return out

    # -- user events: tool results, interrupt notices (the echo of our own messages is dropped) -------------
    def _user(self, ev):
        if ev.get("isReplay"):
            return []
        content = (ev.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        out = []
        for b in content:
            bt = b.get("type")
            if bt == "tool_result":
                tid = b.get("tool_use_id")
                known = self.tools.get(tid)
                text = block_text(b.get("content"))
                r = {"type": "tool_result", "id": tid, "ok": not b.get("is_error"),
                     "out": normalize_result(ev.get("tool_use_result"), text)}
                imgs = result_images(b.get("content"))
                if imgs:
                    r["out"]["images"] = imgs
                if known:
                    r["dur_ms"] = max(0, int((self.clock() - known["t0"]) * 1000))
                for m in ev.get("tool_result_meta") or []:
                    if isinstance(m, dict) and m.get("id") == tid and isinstance(m.get("permission_decision"), dict):
                        pd = m["permission_decision"]
                        r["perm"] = {"decision": pd.get("decision"), "source": pd.get("source")}
                if not r["ok"] and r["out"]["kind"] == "text" and not r["out"]["text"]:
                    r["out"]["text"] = "(工具返回了错误)"
                out.append(r)
            elif bt == "text" and (b.get("text") or "").startswith(INTERRUPT_PREFIX):
                out.append({"type": "notice", "level": "info", "text": "已停止"})
        return out

    # -- permission requests --------------------------------------------------------------------------------
    def _request(self, ev):
        rq = ev.get("request") or {}
        if rq.get("subtype") != "can_use_tool":
            return []
        sugg = rq.get("permission_suggestions") or []
        edits = any(isinstance(s, dict) and s.get("type") == "setMode" and s.get("mode") == "acceptEdits" for s in sugg)
        return [{"type": "ask", "rid": ev.get("request_id"), "tool_id": rq.get("tool_use_id"), "tool": rq.get("tool_name"),
                 "name": rq.get("display_name") or rq.get("tool_name"), "input": clip_deep(rq.get("input")),
                 "description": clip(rq.get("description") or "", 2000), "reason": rq.get("decision_reason"),
                 "interactive": bool(rq.get("requires_user_interaction")), "allow_edits": edits and rq.get("tool_name") in EDIT_TOOLS,
                 "blocked_path": rq.get("blocked_path")}]

    # -- end of turn ----------------------------------------------------------------------------------------
    def _result(self, ev, parent=None):
        ok = ev.get("subtype") == "success" and not ev.get("is_error")
        pre = []
        said, self.turn_said = self.turn_said, False
        res = ev.get("result")
        if not parent and ok and not said and isinstance(res, str) and res.strip():
            # G10: a slash command that ran in the engine itself (/context, /rename, a skill...): its output is the result
            pre.append({"type": "command_output", "text": clip(res)})
        usage = ev.get("usage") or {}
        d = {"type": "done", "ok": ok, "reason": ev.get("terminal_reason"), "ms": ev.get("duration_ms"),
             "turns": ev.get("num_turns"), "tools": self.turn_tools,
             "denials": len(ev.get("permission_denials") or []),
             "usage": {"input": usage.get("input_tokens"), "output": usage.get("output_tokens")}}
        if not ok:
            errs = ev.get("errors")
            d["error"] = clip("; ".join(str(x) for x in errs) if isinstance(errs, list) else (errs or ""), 600) or None
        self.turn_tools = 0
        return pre + [d]
