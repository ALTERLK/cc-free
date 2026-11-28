"""Conversation history = the engine's own transcripts (PROTOCOL.md section 11), read from <config home>\\projects.

Everything is local and plain text. Reading never changes a file. The ONLY code of the GUI that deletes anything is
History.delete / History.clear, and they only touch names built from a validated session id under <config home>:
  projects\\<folder>\\<id>.jsonl (+ the folder projects\\<folder>\\<id>\\ the engine keeps next to it),
  session-env\\<id>, file-history\\<id>, and the lines of history.jsonl (the up-arrow prompt list) that belong to the session.
Nothing outside <config home> is touched, and links / junctions are never followed or removed through.

The transcript is turned into the same display events a live session produces (translate.Translator does the tool-result
work), so one front-end view shows both.

G6: a transcript is a tree (every version of the conversation is in it, PROTOCOL.md section 18). read_tree() finds the
branch the engine would continue (the current leaf), the path to it, and the versions of each of your messages; the view,
the export, the title and the counts follow that path, the search covers every branch. The one line cc-free ever appends
to a transcript is the engine's own explicit checkpoint (branches.append_checkpoint), through History.checkpoint.
"""
import calendar
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time

from .branches import append_checkpoint
from .translate import INTERRUPT_PREFIX, Translator, clip_deep

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LINE_PREFIX = b'{"parentUuid"'            # conversation lines; the rest (queue-operation, api-request-blob, last-prompt...) is bookkeeping
CHECKPOINT_TAG = b'"type":"last-prompt"'
SNAPSHOT_TAG = b'"type":"file-history-snapshot"'
TURN_START = ("prompt", "task", "command")   # rows that begin a turn: your message, the engine's own (a background task
                                             # ended), or a slash command you typed (G10)
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")
MISSING = object()
HIDDEN_PREFIXES = ("<system-reminder>", "<command-name>", "<command-message>", "<local-command-", "Caveat:")
COMMAND_TAG = re.compile(r"<command-(name|args)>(.*?)</command-\1>", re.S)
STDOUT_TAG = re.compile(r"</?local-command-(?:stdout|stderr)>")
MAX_INDEX_CHARS = 300000                  # searchable text kept per conversation
MAX_EVENTS = 5000                         # events shown when a conversation is opened read-only
EVENT_BUDGET = 8000000                    # characters of JSON in one such view
SHOW_CLIP = 20000                         # per string in that view (the export keeps its own limits)
CLEANUP_DEFAULT, CLEANUP_MIN, CLEANUP_MAX = 30, 1, 3650       # cleanupPeriodDays: the engine's default / its minimum / our own cap
REPARSE_POINT = 0x400


class HistoryError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# ---- small helpers -----------------------------------------------------------------------------------------
def is_link(path):
    """Symlink or Windows junction / reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT)


_TS = re.compile(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?")


def ts_ms(s):
    """'2026-11-19T09:22:26.347Z' -> epoch milliseconds (0 when it is not a timestamp)."""
    m = _TS.match(s) if isinstance(s, str) else None
    if not m:
        return 0
    try:
        return calendar.timegm(tuple(int(x) for x in m.groups()[:6])) * 1000 + int((m.group(7) or "0")[:3].ljust(3, "0"))
    except (ValueError, OverflowError):
        return 0


def one_line(text, n=60):
    return " ".join(str(text or "").split())[:n]


def _content(d):
    msg = d.get("message")
    return msg.get("content") if isinstance(msg, dict) else None


def _blocks(d):
    c = _content(d)
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else None


def _user_text(d):
    c = _content(d)
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(b["text"] for b in c if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


def classify_user(d):
    """A 'user' line of a transcript -> ('prompt', text) | ('results', None) | ('interrupt', None) | ('compact', None) | ('hidden', None)."""
    if d.get("isMeta"):
        return "hidden", None
    if d.get("isCompactSummary"):
        return "compact", None
    blocks = _blocks(d)
    if blocks and any(b.get("type") == "tool_result" for b in blocks):
        return "results", None
    text = _user_text(d)
    if d.get("turnOrigin") == "task_notification" or text.lstrip().startswith("<task-notification>"):
        return "task", text                     # the engine's own message: a background task ended (PROTOCOL 17)
    if text.startswith(INTERRUPT_PREFIX):
        return "interrupt", None
    if text.lstrip().startswith(("<command-name>", "<command-message>")):
        cmd = command_text(text)
        if cmd:
            return "command", cmd                   # G10: a slash command you typed ("/compact", "/rename 名字")
    if text.lstrip().startswith(HIDDEN_PREFIXES):
        return "hidden", None
    if not text.strip() and not _images(d):         # G7: a message that is only pictures is still a question
        return "hidden", None
    return "prompt", text


def command_text(text):
    """'<command-name>/rename</command-name> ... <command-args>X</command-args>' -> '/rename X' ('' when there is no name)."""
    parts = dict((k, v.strip()) for k, v in COMMAND_TAG.findall(text or ""))
    name = parts.get("name") or ""
    if not name:
        return ""
    if not name.startswith("/"):
        name = "/" + name
    return (name + " " + parts.get("args", "")).strip()


def command_output(d):
    """The text of a system 'local_command' row (what a slash command printed), without its tags."""
    c = d.get("content")
    return STDOUT_TAG.sub("", c).strip() if isinstance(c, str) else ""


def _images(d):
    """How many pictures a user line carries (image blocks)."""
    return sum(1 for b in _blocks(d) or [] if b.get("type") == "image")


TASK_TAG = re.compile(r"<(task-id|tool-use-id|status|summary)>(.*?)</\1>", re.S)
AGENT_DONE = re.compile(r'^Agent "(.+)" (?:finished|failed|completed|stopped|was stopped|was killed)')


def task_events(text):
    """An engine-written <task-notification> (a background task ended) -> the 'task' event the live stream has for it,
    then the turn the engine began to answer it (PROTOCOL.md section 17)."""
    f = {m.group(1): m.group(2).strip() for m in TASK_TAG.finditer(text or "")}
    summary = f.get("summary") or ""
    m = AGENT_DONE.match(summary)
    desc = (m.group(1) if m else summary)[:200]
    return [{"type": "task", "task_id": f.get("task-id"), "tool_id": f.get("tool-use-id"), "status": f.get("status") or "completed",
             "summary": summary[:500], "description": desc, "background": False},
            {"type": "auto_turn", "after": [desc] if desc else []}]


def _brief_input(inp):
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "file_path", "path", "notebook_path", "pattern", "url", "query", "description", "prompt"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:300]
    return ""


def _open_lines(path):
    with open(path, "rb") as fh:
        for raw in fh:
            yield raw


# ---- the tree of one transcript (G6) -----------------------------------------------------------------------
class Row:
    """One conversation row: uuid, display parent (parentUuid; across a compaction boundary its logicalParentUuid), kind
    (classify_user's for 'user' rows, else the row type), msg (a user / assistant row), i (file order), off (byte offset of
    its line), text (your message), tools (tool calls in an assistant row)."""
    __slots__ = ("u", "p", "kind", "msg", "i", "off", "text", "tools")


class Tree:
    """Which branch the engine would continue, the path to it, and the versions of each of your messages (PROTOCOL 18).
    Current leaf: the last checkpoint if it is explicit and no conversation row follows it (leafUuid null = an empty
    conversation), else the last row written. Versions: your messages that continue from the same place (the nearest user /
    assistant row above them, or the start) - different words are edits, the same words are retries."""

    def __init__(self):
        self.rows = {}
        self.order = []                 # uuids in file order
        self.last_cp = None             # {'leaf', 'explicit'} of the last checkpoint line
        self.after_cp = 0               # conversation rows written after it
        self.snapshots = set()          # message ids with a file-history snapshot: files can be put back to before them
        self.leaf = None
        self.cleared = False            # an explicit "empty" checkpoint is in force
        self._latest = self._groups = self._turns = None
        self._anchors = {}

    def add(self, d, off):
        u = d.get("uuid")
        if not isinstance(u, str) or not u or u in self.rows:
            return None
        t = d.get("type")
        r = Row()
        r.u, r.off, r.text, r.tools = u, off, None, 0
        p = d.get("parentUuid") or d.get("logicalParentUuid") or None
        r.p = p if isinstance(p, str) else None
        r.msg = t in ("user", "assistant")
        if t == "user":
            r.kind, text = classify_user(d)
            if r.kind == "prompt":
                r.text = text
        elif t == "assistant":
            r.kind = "assistant"
            r.tools = sum(1 for b in _blocks(d) or [] if b.get("type") == "tool_use")
        else:
            r.kind = str(t or "")
        r.i = len(self.order)
        self.rows[u] = r
        self.order.append(u)
        if self.last_cp is not None:
            self.after_cp += 1
        self._latest = self._groups = self._turns = None
        self._anchors = {}
        return r

    def add_virtual(self, u, parent, text):
        """A message that is about to be sent (an edit / retry): to tell which version it will be."""
        return self.add({"uuid": u, "parentUuid": parent, "type": "user", "message": {"role": "user", "content": text}}, -1)

    def checkpoint(self, d):
        if "leafUuid" not in d:
            return
        leaf = d.get("leafUuid")
        if isinstance(leaf, str) and leaf:
            self.last_cp = {"leaf": leaf, "explicit": d.get("explicit") is True or d.get("rewound") is True}
        elif leaf is None and d.get("explicit") is True:
            self.last_cp = {"leaf": None, "explicit": True}
        else:
            return
        self.after_cp = 0

    def finish(self):
        last = self.order[-1] if self.order else None
        cp = self.last_cp
        self.cleared = False
        if cp and cp["explicit"] and self.after_cp == 0:
            if cp["leaf"] is None:
                self.leaf, self.cleared = None, True
            else:
                self.leaf = cp["leaf"] if cp["leaf"] in self.rows else last
        else:
            self.leaf = last
        return self

    # -- paths and versions ---------------------------------------------------------------------------------
    def up(self, u):
        """The row above u: its parent - or, when the engine never wrote that one (a message it only kept in memory, like
        the merged results of parallel tool calls), the row written just before u."""
        r = self.rows[u]
        if r.p is None or r.p in self.rows:
            return r.p
        return self.order[r.i - 1] if r.i > 0 else None

    def chain(self, leaf):
        """uuids from the start down to `leaf`, parent by parent."""
        out, seen, u = [], set(), leaf
        while u is not None and u in self.rows and u not in seen:
            seen.add(u)
            out.append(u)
            u = self.up(u)
        out.reverse()
        return out

    def turn_of(self, u):
        """The message (prompt row) whose turn row u belongs to, or None."""
        if self._turns is None:
            t = {}
            for x in self.order:                                # parents are always written before their children
                r = self.rows[x]
                t[x] = x if r.kind == "prompt" else t.get(self.up(x))
            self._turns = t
        return self._turns.get(u)

    def path(self, leaf=MISSING):
        """The rows shown for the branch ending at `leaf` (default: the current leaf), in the order they were written: the
        chain up from it, plus the other rows of the turns on that chain - the parallel tool calls of one answer hang side
        by side in the tree, every one of them is part of the turn (in the leaf's own turn: up to the leaf)."""
        u = self.leaf if leaf is MISSING else leaf
        if u is None or u not in self.rows:
            return []
        chain = self.chain(u)
        on = set(chain)
        prompts = {x for x in chain if self.rows[x].kind == "prompt"}
        lt, li = self.turn_of(u), self.rows[u].i
        out = []
        for x in self.order:
            if x in on:
                out.append(x)
                continue
            t = self.turn_of(x)
            if t in prompts and (t != lt or self.rows[x].i <= li):
                out.append(x)
        return out

    def latest(self, u):
        """The row written last in u's subtree (u itself when nothing continues from it)."""
        if self._latest is None:
            lt = list(range(len(self.order)))
            for i in range(len(self.order) - 1, -1, -1):
                p = self.up(self.order[i])
                r = self.rows.get(p) if p is not None else None
                if r is not None and lt[i] > lt[r.i]:
                    lt[r.i] = lt[i]
            self._latest = lt
        return self.order[self._latest[self.rows[u].i]]

    def anchor(self, u):
        a = self._anchors.get(u, MISSING)
        if a is MISSING:
            p, seen = self.up(u), set()
            while p is not None:
                r = self.rows.get(p)
                if r is None or r.msg or p in seen:
                    break
                seen.add(p)
                p = self.up(p)
            a = self._anchors[u] = p if p is not None else ""
        return a

    def groups(self):
        if self._groups is None:
            g = {}
            for u in self.order:
                if self.rows[u].kind == "prompt":
                    g.setdefault(self.anchor(u), []).append(u)
            self._groups = g
        return self._groups

    @property
    def branched(self):
        return any(len(v) > 1 for v in self.groups().values())

    def versions(self, u):
        """-> (versions, answers) of your message u: the other wordings of it (edits) and the other answers to the same
        wording (retries), each {'i', 'n', 'leaves'} (leaves[k]: where switching to version k+1 lands), or None."""
        g = self.groups().get(self.anchor(u)) or [u]
        texts, by_text = [], {}
        for x in g:
            t = self.rows[x].text
            if t not in by_text:
                texts.append(t)
                by_text[t] = []
            by_text[t].append(x)
        mine = self.rows[u].text
        ver = ans = None
        if len(texts) > 1:
            ver = {"i": texts.index(mine) + 1, "n": len(texts),
                   "leaves": [max((self.latest(x) for x in by_text[t]), key=lambda v: self.rows[v].i) for t in texts]}
        same = by_text.get(mine) or [u]
        if len(same) > 1:
            ans = {"i": same.index(u) + 1, "n": len(same), "leaves": [self.latest(x) for x in same]}
        return ver, ans

    def turn_end(self, path, u):
        """The last row of u's turn on `path`, on the chain itself (a fork continues from there): what the next turn hangs
        below, or - for the last turn - the end of the path."""
        try:
            k = path.index(u)
        except ValueError:
            return None
        for j in range(k + 1, len(path)):
            if self.rows[path[j]].kind in TURN_START:
                above = self.up(path[j])
                return above if above in self.rows else path[j - 1]
        return path[-1]

    def last_prompt(self, path):
        """Your last message on a path (what the engine's checkpoints call lastPrompt)."""
        for u in reversed(path):
            if self.rows[u].kind == "prompt":
                return self.rows[u].text
        return None

    def below(self, leaf=MISSING):
        """After 回到这里 the later turns are still in the transcript, below the current leaf: {'leaf', 'turns'} of the latest
        of them (to put them back), or None."""
        leaf = self.leaf if leaf is MISSING else leaf
        if leaf is None:
            if not self.order:
                return None
            tip, start = self.order[-1], 0
        else:
            tip = self.latest(leaf)
            if tip == leaf:
                return None
            start = None
        p = self.path(tip)
        if start is None:
            start = p.index(leaf) + 1 if leaf in p else len(p)
        turns = sum(1 for x in p[start:] if self.rows[x].kind == "prompt")
        return {"leaf": tip, "turns": turns} if turns else None

    def needs_checkpoint(self):
        """Could a plain --resume load another branch than the current leaf? (Then write an explicit checkpoint first.)
        Only a transcript with versions can differ; and not when the last checkpoint already names the current leaf with
        nothing after it."""
        if not self.branched:
            return False
        cp, last = self.last_cp, (self.order[-1] if self.order else None)
        if cp and self.after_cp == 0 and cp["leaf"] == self.leaf and (cp["explicit"] or self.leaf == last):
            return False
        return True


def _feed_meta(tree, raw):
    """A bookkeeping line: a checkpoint, or a file-history snapshot (files can be put back to before that message)."""
    head = raw[:120]
    if CHECKPOINT_TAG in head:
        d = json.loads(raw)
        if isinstance(d, dict):
            tree.checkpoint(d)
    elif SNAPSHOT_TAG in head:
        d = json.loads(raw)
        if isinstance(d, dict) and isinstance(d.get("messageId"), str):
            tree.snapshots.add(d["messageId"])


def read_tree(path):
    tree = Tree()
    off = 0
    for raw in _open_lines(path):
        pos, off = off, off + len(raw)
        try:
            if raw.startswith(LINE_PREFIX):
                d = json.loads(raw)
                if isinstance(d, dict) and not d.get("isSidechain"):
                    tree.add(d, pos)
            else:
                _feed_meta(tree, raw)
        except (ValueError, AttributeError, TypeError, KeyError):
            continue
    return tree.finish()


def _row_lines(path, tree, uuids):
    """(uuid, parsed line) for rows of the tree, read again from the file (only the ones asked for)."""
    with open(path, "rb") as fh:
        for u in uuids:
            r = tree.rows.get(u)
            if r is None or r.off < 0:
                continue
            try:
                fh.seek(r.off)
                d = json.loads(fh.readline())
            except (ValueError, OSError):
                continue
            if isinstance(d, dict) and d.get("uuid") == u:
                yield u, d


# ---- reading one transcript --------------------------------------------------------------------------------
def scan_transcript(path):
    """-> {title, cwd, created, updated, turns, tools, model, chunks, branched}; one pass, lines that carry no conversation are
    not parsed (except the small checkpoint lines). Title, turns and tools follow the current branch; the search text
    covers every branch."""
    rec = {"title": "", "cwd": "", "created": 0, "updated": 0, "turns": 0, "tools": 0, "model": "", "chunks": [], "branched": False,
           "named": False}
    budget = [MAX_INDEX_CHARS]
    custom = ai = ""
    tree = Tree()

    def add(role, text):
        if budget[0] <= 0 or not text:
            return
        text = text[:min(len(text), budget[0], 20000)]
        budget[0] -= len(text)
        rec["chunks"].append((role, text, text.lower()))

    off = 0
    for raw in _open_lines(path):
        pos, off = off, off + len(raw)
        try:                                                    # one damaged line never costs the whole conversation
            if not raw.startswith(LINE_PREFIX):
                if b'-title"' in raw[:40]:
                    d = json.loads(raw)
                    custom = d.get("customTitle") if isinstance(d.get("customTitle"), str) else custom
                    ai = d.get("aiTitle") if isinstance(d.get("aiTitle"), str) else ai
                else:
                    _feed_meta(tree, raw)
                continue
            d = json.loads(raw)
            if not isinstance(d, dict) or d.get("isSidechain"):
                continue
            r = tree.add(d, pos)
            ts = ts_ms(d.get("timestamp"))
            if ts:
                rec["created"] = rec["created"] or ts
                rec["updated"] = max(rec["updated"], ts)
            if not rec["cwd"] and isinstance(d.get("cwd"), str):
                rec["cwd"] = d["cwd"]
            t = d.get("type")
            if t == "user":
                if r is not None and r.kind == "prompt":
                    add("user", r.text)
            elif t == "assistant" and not d.get("isApiErrorMessage"):
                msg = d.get("message") if isinstance(d.get("message"), dict) else {}
                model = msg.get("model") or d.get("requestedModel")
                if isinstance(model, str) and model and not model.startswith("<"):
                    rec["model"] = model
                    ms = rec.setdefault("models", [])         # G7: every model that answered, the latest last
                    if model in ms:
                        ms.remove(model)
                    ms.append(model)
                for b in _blocks(d) or []:
                    if b.get("type") == "text":
                        add("assistant", b.get("text") if isinstance(b.get("text"), str) else "")
                    elif b.get("type") == "tool_use":
                        add("tool", ("%s %s" % (b.get("name") or "", _brief_input(b.get("input")))).strip())
        except (ValueError, AttributeError, TypeError, KeyError):
            continue
    tree.finish()
    for u in tree.path():
        r = tree.rows[u]
        if r.kind == "prompt":
            rec["turns"] += 1
            rec["title"] = rec["title"] or one_line(r.text)
        rec["tools"] += r.tools
    if not rec["title"]:                    # back before the first message (回到这里): still named after what it was
        rec["title"] = next((one_line(tree.rows[u].text) for u in tree.order if tree.rows[u].kind == "prompt"), "")
    rec["branched"] = tree.branched
    rec["named"] = bool(one_line(custom or ai))
    rec["title"] = one_line(custom or ai) or rec["title"]
    return rec


def _perm(e):
    """The transcript says accept / reject; the live stream (and the view) says allow / deny."""
    p = e.get("perm")
    if isinstance(p, dict):
        p["decision"] = {"accept": "allow", "reject": "deny"}.get(p.get("decision"), p.get("decision"))
    return e


def _convert_line(tr, d):
    t = d.get("type")
    if t == "user":
        kind, text = classify_user(d)
        if kind == "prompt":
            n = _images(d)
            return [dict({"type": "user", "text": text}, **({"images": [None] * n} if n else {}))]
        if kind == "interrupt":
            return [{"type": "notice", "level": "info", "text": "已停止"}]
        if kind == "compact":
            return [{"type": "compact", "state": "boundary", "hist": True}]
        if kind == "command":
            return [{"type": "user", "text": text, "command": True}]
        if kind == "task":
            return task_events(text)
        if kind == "results":
            meta = [{"id": b.get("tool_use_id"), "permission_decision": d.get("permissionDecision")}
                    for b in _blocks(d) or [] if b.get("type") == "tool_result"]
            tur = d.get("toolUseResult")
            evs = [_perm(e) for e in tr.feed({"type": "user", "message": d.get("message"), "tool_use_result": tur, "tool_result_meta": meta})]
            if isinstance(tur, dict) and tur.get("isAsync") and tur.get("status") == "async_launched":
                # what the live stream says with system/task_started: this call goes on in the background
                tid = next((b.get("tool_use_id") for b in _blocks(d) or [] if b.get("type") == "tool_result"), None)
                evs.append({"type": "task", "task_id": tur.get("agentId"), "tool_id": tid, "status": "running",
                            "summary": "", "description": str(tur.get("description") or "")[:200], "background": True})
            return evs
        return []
    if t == "assistant":
        if d.get("isApiErrorMessage"):
            text = "".join(b.get("text") or "" for b in _blocks(d) or [] if b.get("type") == "text")
            return [{"type": "notice", "level": "err", "text": text or "接口出错了"}]
        return tr.feed({"type": "assistant", "message": d.get("message") or {}})
    if t == "system" and d.get("subtype") == "local_command":
        out = command_output(d)
        return [{"type": "command_output", "text": out[:SHOW_CLIP]}] if out else []
    return []


def convert_path(path, tree, uuids, versions=True):
    """-> the display events of one branch (`uuids`, from the start down), like the persisted events of a live session, with
    't' from the file. Your messages carry their uuid and (versions=True) their versions; every turn ends with a 'done'."""
    now = [0]
    tr = Translator(clock=lambda: now[0] / 1000.0)
    out = []
    bg_open = {}                            # tool id -> its 'running' task event, until a notification ends it
    turn = False
    for u, d in _row_lines(path, tree, uuids):
        r = tree.rows[u]
        try:
            t_before = now[0]
            now[0] = ts_ms(d.get("timestamp")) or now[0]
            evs = _convert_line(tr, d)
        except (ValueError, AttributeError, TypeError, KeyError):
            continue
        if r.kind in TURN_START:
            if turn:
                out.append({"type": "done", "ok": True, "hist": True, "t": t_before})
            turn = True
        if r.kind == "prompt" and evs and evs[0].get("type") == "user":
            e = evs[0]
            e["uuid"] = u
            if versions:
                ver, ans = tree.versions(u)
                if ver:
                    e["versions"] = ver
                if ans:
                    e["answers"] = ans
            if u in tree.snapshots:
                e["files"] = True                # 回到这里 can put the files back as they were before it
        for e in evs:
            e["t"] = now[0]
            if e["type"] == "tool":
                e["input"] = clip_deep(e.get("input"), SHOW_CLIP)
            elif e["type"] == "tool_result":
                imgs = (e.get("out") or {}).get("images") if isinstance(e.get("out"), dict) else None
                e["out"] = clip_deep(e.get("out"), SHOW_CLIP)
                if imgs and isinstance(e["out"], dict):
                    e["out"]["images"] = imgs          # G9 thumbnails: small already, never cut
            elif e["type"] == "task" and e.get("tool_id"):
                if e.get("status") == "running":
                    bg_open[e["tool_id"]] = e
                else:
                    bg_open.pop(e["tool_id"], None)
            out.append(e)
    if turn:
        out.append({"type": "done", "ok": True, "hist": True, "t": now[0]})
    for e in bg_open.values():              # never finished: the engine was closed while it ran
        out.append(dict(e, status="stopped", summary="", t=now[0]))
    return out


def convert_transcript(path, versions=False):
    """-> the display events of the conversation as the engine would continue it (its current branch)."""
    tree = read_tree(path)
    return convert_path(path, tree, tree.path(), versions=versions)


# ---- Markdown export ---------------------------------------------------------------------------------------
def _fence(text, lang=""):
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    f = "`" * max(3, longest + 1)
    return "%s%s\n%s\n%s" % (f, lang, text.rstrip("\n"), f)


def _cut(text, max_lines, max_chars):
    lines = str(text or "").splitlines()
    cut = len(lines) > max_lines
    s = "\n".join(lines[:max_lines])
    if len(s) > max_chars:
        s, cut = s[:max_chars], True
    return s + ("\n…（已截断）" if cut else "")


def _hunks_text(hunks):
    rows = []
    for h in hunks or []:
        rows.append("@@ -%s +%s @@" % (h.get("os"), h.get("ns")))
        rows += [str(ln[0]) + str(ln[1]) for ln in h.get("lines") or [] if isinstance(ln, list) and len(ln) == 2]
    return "\n".join(rows)


def _tool_md(tool, res):
    name = tool.get("name") or "工具"
    inp = tool.get("input") if isinstance(tool.get("input"), dict) else {}
    out = (res or {}).get("out") or {}
    status = ""
    if res is None:
        status = "（没有结果）"
    elif (res.get("perm") or {}).get("decision") == "deny":
        status = "（被拒绝）"
    elif not res.get("ok"):
        status = "（失败）"
    elif name == "Bash" and res.get("dur_ms") is not None and res["dur_ms"] >= 1000:
        status = "（%.1f 秒）" % (res["dur_ms"] / 1000.0)               # only commands: for the others the time is noise
    head, parts = "**%s**%s" % (name, status), []
    if name == "Bash" and isinstance(inp.get("command"), str):
        parts.append(_fence(inp["command"], "bash"))
    elif _brief_input(inp):
        head += " `%s`" % _brief_input(inp).replace("`", "'")
    kind = out.get("kind")
    if kind == "bash":
        text = (out.get("stdout") or "") + (("\n" if out.get("stdout") else "") + out["stderr"] if out.get("stderr") else "")
        if text.strip():
            parts.append(_fence(_cut(text, 60, 6000), "text"))
    elif kind == "read":
        head += " — 读取了 %s 行" % (out.get("lines") if out.get("lines") is not None else "若干")
    elif kind in ("edit", "write"):
        head += " — %s（+%s −%s）" % ("新建" if out.get("create") else "修改", out.get("add"), out.get("dele"))
        diff = _hunks_text(out.get("hunks"))
        if diff:
            parts.append(_fence(_cut(diff, 120, 8000), "diff"))
    elif kind == "text" and (out.get("text") or "").strip():
        parts.append(_fence(_cut(out["text"], 40, 4000), "text"))
    return "\n\n".join([head] + parts)


def _stamp(ms):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000.0)) if ms else "?"


def to_markdown(meta, events, now=None):
    """Display events (from a transcript or from a live session's log) -> a readable Markdown document."""
    out = ["# %s" % (meta.get("title") or "（没有标题）"), ""]
    info = [("目录", meta.get("cwd")), ("模型", meta.get("model")),
            ("时间", "%s → %s" % (_stamp(meta.get("created")), _stamp(meta.get("updated"))) if meta.get("created") else None),
            ("会话", meta.get("id"))]
    out += ["- %s：`%s`" % (k, v) if k in ("目录", "会话") else "- %s：%s" % (k, v) for k, v in info if v]
    out += ["- 导出：%s（cc-free）" % _stamp((now or time.time()) * 1000), "", "---", ""]
    tools, role = {}, None

    def flush():
        for tool in list(tools.values()):
            out.extend([_tool_md(tool, None), ""])
        tools.clear()

    for e in events:
        t = e.get("type")
        if t == "user":
            flush()
            role = "user"
            out += ["## 你", "", str(e.get("text") or ""), ""]
            continue
        if t in ("text", "thinking", "tool", "tool_result") and role != "assistant":
            role = "assistant"
            out += ["## 助手", ""]
        if t == "text":
            flush()
            out += [str(e.get("text") or ""), ""]
        elif t == "thinking":
            out += ["<details><summary>思考过程</summary>", "", str(e.get("text") or ""), "", "</details>", ""]
        elif t == "tool":
            tools[e.get("id")] = e
        elif t == "tool_result":
            tool = tools.pop(e.get("id"), None) or {"name": "工具", "input": {}}
            out += [_tool_md(tool, e), ""]
        elif t == "notice":
            out += ["> %s" % str(e.get("text") or "").replace("\n", " "), ""]
        elif t == "error":
            out += ["> 出错：%s" % str(e.get("text") or "").replace("\n", " "), ""]
        elif t == "command_output":                     # G10: what a slash command printed
            flush()
            out += ["```text", str(e.get("text") or "").replace("```", "ˋˋˋ"), "```", ""]
        elif t == "compact" and e.get("state") == "boundary":
            out += ["> 上下文已压缩：更早的内容由摘要代替", ""]
    flush()
    return "\n".join(out).rstrip() + "\n"


# ---- the engine's settings.json (only the retention key is ours to write) -----------------------------------
def read_engine_settings(home):
    """-> (dict, problem). A missing file is fine; one that is not a JSON object is a problem we must not overwrite."""
    path = os.path.join(home, "settings.json")
    try:
        with open(path, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError):
        return {}, "settings.json 读不了或不是合法的 JSON"
    if not isinstance(doc, dict):
        return {}, "settings.json 不是一个 JSON 对象"
    return doc, None


def write_cleanup_days(home, days):
    if isinstance(days, bool) or not isinstance(days, int) or not CLEANUP_MIN <= days <= CLEANUP_MAX:
        raise HistoryError("bad_days", "保留天数要是 %d 到 %d 之间的整数（0 会被引擎拒绝）" % (CLEANUP_MIN, CLEANUP_MAX))
    doc, problem = read_engine_settings(home)
    if problem:
        raise HistoryError("settings_unreadable", problem + "；为了不弄坏它，这里不改。请手动修改 %s" % os.path.join(home, "settings.json"), 409)
    doc["cleanupPeriodDays"] = days
    os.makedirs(home, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, os.path.join(home, "settings.json"))
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise HistoryError("settings_unwritable", "写不进 settings.json", 500)


# ---- the history of one config dir -------------------------------------------------------------------------
class History:
    def __init__(self, home):
        self.home = os.path.abspath(home)
        self.projects = os.path.join(self.home, "projects")
        self._cache = {}                 # transcript path -> ((mtime_ns, size), record)
        self._lock = threading.RLock()
        self.names = None                # G10: () -> {id: the name you gave it in cc-free} (sidebar.py); wins over the engine's

    # -- listing ---------------------------------------------------------------------------------------------
    def _walk(self):
        """(path, project folder name, session id, stat) of every transcript; links are not followed."""
        try:
            folders = list(os.scandir(self.projects))
        except OSError:
            return
        for f in folders:
            try:
                if not f.is_dir(follow_symlinks=False) or is_link(f.path):
                    continue
                entries = list(os.scandir(f.path))
            except OSError:
                continue
            for e in entries:
                name = e.name
                if not name.endswith(".jsonl") or not UUID_RE.match(name[:-6]):
                    continue
                try:
                    if e.is_file(follow_symlinks=False) and not is_link(e.path):
                        yield e.path, f.name, name[:-6], e.stat(follow_symlinks=False)
                except OSError:
                    continue

    def _records(self):
        """{session id: record}; a transcript is parsed again only when its size or modification time changed."""
        with self._lock:
            seen, out = {}, {}
            for path, folder, sid, st in self._walk():
                key = (st.st_mtime_ns, st.st_size)
                hit = self._cache.get(path)
                if hit and hit[0] == key:
                    rec = hit[1]
                else:
                    try:
                        rec = scan_transcript(path)
                    except OSError:
                        continue
                    rec.update(id=sid, folder=folder, size=st.st_size, mtime=int(st.st_mtime * 1000),
                               file=os.path.join("projects", folder, sid + ".jsonl"))
                    rec["updated"] = rec["updated"] or rec["mtime"]
                    rec["created"] = rec["created"] or rec["mtime"]
                seen[path] = (key, rec)
                prev = out.get(sid)
                if prev is None or rec["mtime"] > prev["mtime"]:
                    out[sid] = rec
            self._cache = seen
            return out

    def _names(self):
        try:
            return (self.names() if self.names else None) or {}
        except Exception:                                    # noqa: BLE001 - a broken names file must not hide the history
            return {}

    def public(self, rec, names=None):
        out = {k: rec[k] for k in ("id", "title", "cwd", "created", "updated", "turns", "tools", "model", "size", "file",
                                   "branched", "named")}
        out["models"] = list(rec.get("models") or ([rec["model"]] if rec.get("model") else []))
        name = (self._names() if names is None else names).get(rec["id"])
        if name:
            out["title"], out["named"] = name, True
        return out

    def meta(self, sid):
        rec = self._records().get(sid)
        return self.public(rec) if rec else None

    def list(self, q=""):
        """Newest first. With a query: only the conversations containing every word (title, your messages, the answers, tool names
        and their commands / paths), each with a 'snippet' and the number of 'hits'."""
        terms = [t for t in str(q or "").lower().split() if t][:8]
        out = []
        names = self._names()
        for rec in sorted(self._records().values(), key=lambda r: -r["updated"]):
            item = self.public(rec, names)
            if terms:
                hit = self._match(rec, terms, item["title"])
                if hit is None:
                    continue
                item.update(hit)
            out.append(item)
        return out

    @staticmethod
    def _match(rec, terms, title=None):
        title = (rec["title"] if title is None else title).lower()
        first, hits = None, 0
        for term in terms:
            found = term in title
            for role, text, low in rec["chunks"]:
                i = low.find(term)
                if i >= 0:
                    found = True
                    hits += min(low.count(term), 50)
                    if first is None:
                        first = (role, text, i, len(term))
            if not found:
                return None
        snippet = None
        if first:
            role, text, i, n = first
            a, b = max(0, i - 30), min(len(text), i + n + 70)
            snippet = {"role": role, "text": ("…" if a else "") + " ".join(text[a:b].split()) + ("…" if b < len(text) else "")}
        return {"hits": hits, "snippet": snippet}

    def stats(self):
        recs = self._records().values()
        return {"count": len(recs), "bytes": sum(r["size"] for r in recs)}

    # -- one conversation ------------------------------------------------------------------------------------
    def _path(self, sid):
        rec = self._records().get(sid)
        return os.path.join(self.projects, rec["folder"], sid + ".jsonl") if rec else None

    def find(self, sid):
        """The transcript file of a session, or None."""
        return self._path(sid)

    def tree(self, sid):
        """-> (path, Tree) of a session's transcript, or (None, None)."""
        path = self._path(sid)
        if path is None:
            return None, None
        try:
            return path, read_tree(path)
        except OSError:
            return None, None

    def checkpoint(self, sid, leaf, last_prompt=None):
        """Make `leaf` (None: the start) the branch a plain --resume continues: the engine's own explicit checkpoint, appended
        to the transcript. ONLY while no engine has this session open (the caller makes sure). -> the transcript path."""
        path = self._path(sid)
        if path is None:
            raise KeyError(sid)
        if not self._inside(path) or is_link(path):
            raise HistoryError("unsafe_path", "拒绝写入：路径不在历史目录里或是链接：%s" % path, 500)
        append_checkpoint(path, sid, leaf, last_prompt)
        return path

    def align(self, sid):
        """Before a resume: if the engine might pick another branch than the one shown, write a checkpoint for the shown one.
        -> True when one was written."""
        path, tree = self.tree(sid)
        if tree is None or not tree.needs_checkpoint():
            return False
        self.checkpoint(sid, tree.leaf, tree.last_prompt(tree.path()))
        return True

    def view(self, sid, leaf=MISSING, versions=True):
        """-> {'meta', 'events', 'omitted', 'leaf', 'below'?} or None. The current branch (or the one ending at `leaf`; None:
        nothing yet). Long conversations show their latest part (the export has everything)."""
        path = self._path(sid)
        if path is None:
            return None
        try:
            tree = read_tree(path)
            if leaf is not MISSING and leaf is not None and leaf not in tree.rows:
                return None
            at = tree.leaf if leaf is MISSING else leaf
            evs = convert_path(path, tree, tree.path(at), versions=versions)
        except OSError:
            return None
        keep, size = [], 0
        for e in reversed(evs):
            size += len(json.dumps(e, ensure_ascii=False))
            if len(keep) >= MAX_EVENTS or size > EVENT_BUDGET:
                break
            keep.append(e)
        keep.reverse()
        if len(keep) < len(evs):                                     # start at a turn boundary: a result without its call is useless
            for i, e in enumerate(keep):
                if e["type"] == "user":
                    keep = keep[i:]
                    break
        out = {"meta": self.meta(sid), "events": keep, "omitted": len(evs) - len(keep), "leaf": at}
        b = tree.below(at) if versions and at == tree.leaf else None           # (once it went on from here: nothing below)
        if b:
            out["below"] = b
        return out

    def prompt(self, sid, uuid_):
        """One of your messages on the current branch, for edit / retry / 回到这里 / fork: -> {uuid, parent (where a new version
        hangs: the checkpoint target), text, content (as recorded), end (the last row of its turn), end_is_leaf, files (a
        file snapshot exists), before (the message before it, None for the first), tree, path} or raises HistoryError."""
        path, tree = self.tree(sid)
        if tree is None:
            raise HistoryError("no_such_history", "没有这条历史记录", 404)
        r = tree.rows.get(str(uuid_ or ""))
        if r is None or r.kind != "prompt":
            raise HistoryError("no_such_message", "找不到这条消息（记录可能已经变了，刷新一下）", 404)
        p = tree.path()
        if r.u not in p:
            raise HistoryError("not_current", "这条消息不在当前显示的版本里（刷新一下）", 409)
        content = None
        for _u, d in _row_lines(path, tree, [r.u]):
            content = _content(d)
        k = p.index(r.u)
        end = tree.turn_end(p, r.u)
        return {"uuid": r.u, "parent": tree.up(r.u), "text": r.text, "content": content, "end": end, "end_is_leaf": end == tree.leaf,
                "files": r.u in tree.snapshots, "before": tree.last_prompt(p[:k]), "tree": tree, "path": path}

    def rewind_info(self, sid, uuid_):
        """What 回到这里 at one of your messages would undo: {uuid, text, files (can they be put back), changed: [paths edited
        by file tools from there on], commands: [shell commands from there on - those can not be undone], turns}."""
        info = self.prompt(sid, uuid_)
        tree = info["tree"]
        p = tree.path()
        after = p[p.index(info["uuid"]):]
        changed, commands = [], []
        for _u, d in _row_lines(info["path"], tree, [u for u in after if tree.rows[u].tools]):
            for b in _blocks(d) or []:
                if b.get("type") != "tool_use" or not isinstance(b.get("input"), dict):
                    continue
                inp, name = b["input"], b.get("name")
                if name in FILE_TOOLS:
                    f = inp.get("file_path") or inp.get("notebook_path")
                    if isinstance(f, str) and f and f not in changed and len(changed) < 50:
                        changed.append(f)
                elif name in SHELL_TOOLS and isinstance(inp.get("command"), str) and len(commands) < 20:
                    commands.append(" ".join(inp["command"].split())[:200])
        return {"uuid": info["uuid"], "text": info["text"], "files": info["files"], "changed": changed, "commands": commands,
                "turns": sum(1 for u in after if tree.rows[u].kind == "prompt")}

    def export(self, sid, now=None, label=None):
        """-> (meta, markdown) of the WHOLE conversation, or None. `label(model)` may turn the recorded model (the engine writes our
        profile id) into something readable for the document header."""
        path = self._path(sid)
        if path is None:
            return None
        try:
            evs = convert_transcript(path)
        except OSError:
            return None
        meta = self.meta(sid)
        shown = dict(meta, model=label(meta["model"]) or meta["model"]) if label and meta["model"] else meta
        return meta, to_markdown(shown, evs, now)

    # -- deleting (the only code that removes anything) --------------------------------------------------------
    def _inside(self, path):
        try:
            real, base = os.path.realpath(path), os.path.realpath(self.home)
            return real != base and os.path.commonpath([real, base]) == base
        except ValueError:
            return False

    def _remove(self, path, removed):
        if not self._inside(path) or is_link(path):
            raise HistoryError("unsafe_path", "拒绝删除：路径不在历史目录里或是链接：%s" % path, 500)
        size = os.path.getsize(path)
        os.remove(path)
        removed.append(os.path.relpath(path, self.home))
        return size

    def _remove_tree(self, path, removed):
        if not self._inside(path) or is_link(path):
            raise HistoryError("unsafe_path", "拒绝删除：路径不在历史目录里或是链接：%s" % path, 500)
        size = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not is_link(os.path.join(root, d))]
            for name in files:
                try:
                    size += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    pass
        shutil.rmtree(path)
        removed.append(os.path.relpath(path, self.home) + os.sep)
        return size

    def _scrub_prompt_log(self, ids):
        """Drop the lines of history.jsonl (prompt recall of the CLI) that belong to the deleted sessions. -> lines dropped."""
        path = os.path.join(self.home, "history.jsonl")
        try:
            with open(path, "rb") as fh:
                lines = fh.read().splitlines(keepends=True)
        except OSError:
            return 0
        keep = []
        for ln in lines:
            try:
                d = json.loads(ln)
                drop = isinstance(d, dict) and d.get("sessionId") in ids
            except ValueError:
                drop = False
            if not drop:
                keep.append(ln)
        n = len(lines) - len(keep)
        if n:
            fd, tmp = tempfile.mkstemp(prefix=".history-", suffix=".tmp", dir=self.home)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.writelines(keep)
                os.replace(tmp, path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return 0
        return n

    def delete(self, sid, scrub=True):
        """Remove one conversation. -> {'removed': [paths relative to the config dir], 'bytes': n}. KeyError: no such conversation."""
        if not UUID_RE.match(str(sid or "")):
            raise HistoryError("bad_session_id", "会话 id 不合法")
        with self._lock:
            files = [p for p, _folder, s, _st in self._walk() if s == sid]
            if not files:
                raise KeyError(sid)
            dirs, skipped = [], []
            for p in files:                                           # the folder the engine keeps next to the transcript
                side = os.path.join(os.path.dirname(p), sid)
                if os.path.lexists(side):
                    (skipped if is_link(side) or not os.path.isdir(side) else dirs).append(side)
            for sub in ("session-env", "file-history"):               # extras: a link there is skipped, never followed
                d = os.path.join(self.home, sub, sid)
                if os.path.lexists(d):
                    (skipped if is_link(d) or not os.path.isdir(d) else dirs).append(d)
            for p in files + dirs:                                    # check everything BEFORE removing anything
                if not self._inside(p) or is_link(p):
                    raise HistoryError("unsafe_path", "拒绝删除：路径不在历史目录里或是链接：%s" % p, 500)
            removed, nbytes = [], 0
            for p in files:
                nbytes += self._remove(p, removed)
            for d in dirs:
                nbytes += self._remove_tree(d, removed)
            n = self._scrub_prompt_log({sid}) if scrub else 0
            if n:
                removed.append("history.jsonl（%d 行）" % n)
            return {"removed": removed, "bytes": nbytes, "skipped": [os.path.relpath(s, self.home) for s in skipped]}

    def clear(self, older_than_days=None, keep=(), dry_run=False):
        """Delete every conversation, or only those not touched for N days (by file time, like the engine's own clean-up);
        never one in `keep` (the open ones). -> {'count', 'bytes', 'kept_open', 'failed': [...], 'files', 'dry_run'}."""
        with self._lock:
            keep = set(keep)
            cutoff = None if older_than_days is None else (time.time() - older_than_days * 86400) * 1000
            every = [r for r in self._records().values() if cutoff is None or r["mtime"] < cutoff]
            todo = [r for r in every if r["id"] not in keep]
            res = {"count": len(todo), "bytes": sum(r["size"] for r in todo), "kept_open": len(every) - len(todo), "failed": [],
                   "files": 0, "dry_run": bool(dry_run)}
            if dry_run:
                return res
            done, files, ids = 0, 0, set()
            for r in todo:
                try:
                    out = self.delete(r["id"], scrub=False)
                    done += 1
                    files += len(out["removed"])
                    ids.add(r["id"])
                except (OSError, HistoryError, KeyError) as e:
                    res["failed"].append({"id": r["id"], "error": getattr(e, "message", None) or str(e)})
            if ids:
                self._scrub_prompt_log(ids)
            res.update(count=done, files=files)
            return res
