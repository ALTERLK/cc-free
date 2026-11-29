"""memory.py - the memory helper: Claude-like memory for any model cc-free runs.

The engine (Claude Code) has file-based auto memory: <config dir>\\projects\\<project>\\memory\\ with one Markdown file per
memory and an index MEMORY.md that every new conversation gets in its context. Whether something lands there depends on the
model: deepseek saves when told "remember", but not a fact said in passing (g0\\memory_real_deepseek.py, 2026-11-29). The
engine's own background passes (extract after a turn, "auto-dream" consolidation) are switched by Anthropic's servers, so
they never run in cc-free. This module does both, with a cheap model chosen in Settings (default: the default profile):

  * after each finished turn (not incognito): the new part of the conversation + the current memory -> /_cc/complete
    (gateway.py, no engine prompt, no tools) -> JSON -> memory files in the engine's own format + the index line;
  * consolidation (every N saves, or "立即整理"): all memory files -> merged / corrected / deleted;
  * every write is preceded by a backup of the folder (<gui>\\memory-backups) and can be undone in Settings → 记忆.

Never stored: key-shaped strings (refused, and blanked out of what is sent), the contents of key files. Only folders under
<config dir>\\projects\\*\\memory are touched; file names are slugs made here.
"""
import json
import os
import queue
import re
import shutil
import threading
import time

from .gateway_sup import GatewayClient, GatewayError

TYPES = ("user", "feedback", "project", "reference")
SECRET_RE = re.compile(r"(?i)(?:sk-|ar_|ghp_|gho_|github_pat_|xox[abpr]-|AKIA|AIza)[A-Za-z0-9_\-]{12,}"
                       r"|-----BEGIN [A-Z ]*PRIVATE KEY-----")
SLUG_RE = re.compile(r"[^a-z0-9]+")
INDEX = "MEMORY.md"
INDEX_LINE = re.compile(r"^\s*-\s*\[([^\]]*)\]\(([^)\s]+)\)\s*(?:[—–-]+\s*(.*))?$")
MAX_INPUT = 14000            # characters of conversation sent per extraction pass
MAX_MEMORY_CHARS = 12000     # characters of existing memory sent with it
MAX_ITEMS = 4                # new / changed memories per pass
KEEP_BACKUPS = 30
DEFAULTS = {"enabled": True, "profile": None, "consolidate_every": 15}
USER_PROJECT = "cc-free-user"   # DESIGN 9u 3b: <config>\\projects\\cc-free-user\\memory = what holds in every project


def user_dir(config_home):
    return os.path.join(config_home, "projects", USER_PROJECT, "memory")

EXTRACT_SYSTEM = """You maintain the long-term memory of a coding assistant. It is a folder of small Markdown notes that \
every future conversation starts with. Read the new part of a conversation and decide what is worth keeping for FUTURE \
conversations.

Save:
- user: who the user is, their role, skills, language, preferences
- feedback: how the user wants the assistant to work (corrections, confirmed approaches, habits such as code style)
- project: lasting facts about their projects that are not obvious from the code (code names, how they deploy, goals, \
constraints, decisions, deadlines as absolute dates)
- reference: where things are (URLs, dashboards, tickets, documents)
Save a fact even when the user mentions it in passing and did not ask you to remember it.

Do NOT save: what the current task is doing step by step, things only useful in this conversation, code or file contents, \
what git history or the project files already say, guesses, anything the assistant said that the user did not confirm, \
passwords, API keys, tokens or other secrets.

If a fact is already in the existing memory, do nothing; if it changed, update that note (same name). Write each note in \
the language the user writes in. One note = one fact; keep it short.

Answer with JSON only:
{"save": [{"name": "kebab-case-id", "title": "short title", "description": "one line used to decide relevance", \
"type": "user|feedback|project|reference", "scope": "user|project", "body": "the fact; for feedback/project add a \
line **Why:** and a line **How to apply:**"}]}
scope "user": true about the user in every project (who they are, language, general preferences and habits); scope \
"project": everything about this project.
Use {"save": []} when nothing is worth keeping (the usual case). At most %d notes.""" % MAX_ITEMS

CONSOLIDATE_SYSTEM = """You tidy the long-term memory of a coding assistant: a folder of small Markdown notes. Merge notes \
that say the same thing, correct notes that contradict newer ones (the later "modified" wins), delete notes that are \
obsolete, trivial or only about one finished task, and keep every still-useful fact. Never invent facts. Keep each note's \
language. Never keep secrets (passwords, API keys, tokens).

Answer with JSON only:
{"update": [{"name": "existing-or-new-kebab-id", "title": "...", "description": "...", "type": "user|feedback|project|reference", \
"body": "..."}], "delete": ["name", ...]}
"update" lists only notes that change or are new (a merge = update one, delete the others). Use {"update": [], "delete": []} \
when the memory is already tidy."""


def slug(s):
    s = SLUG_RE.sub("-", str(s or "").lower()).strip("-")
    return s[:60].strip("-")


def has_secret(text):
    return bool(SECRET_RE.search(text or ""))


def blank_secrets(text):
    return SECRET_RE.sub("[secret removed]", text or "")


def parse_json(text):
    """The first JSON object in a model's answer (tolerates ```json fences and words around it)."""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else None
    except ValueError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a >= 0 and b > a:
        try:
            v = json.loads(t[a:b + 1])
            return v if isinstance(v, dict) else None
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------- one memory folder
def read_note(path):
    """-> {name, description, type, body, extra} of one memory file (the engine's format: front matter + body)."""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    meta, body = {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            mm = re.match(r"^\s*([A-Za-z_]+)\s*:\s*(.*)$", line)
            if mm and mm.group(1) not in meta:
                meta[mm.group(1)] = mm.group(2).strip().strip('"')
    return {"name": meta.get("name") or os.path.splitext(os.path.basename(path))[0], "description": meta.get("description", ""),
            "type": meta.get("type", ""), "modified": meta.get("modified", ""), "body": body.strip(), "text": text}


def note_text(item, origin="cc-free memory helper"):
    desc = " ".join(str(item.get("description") or "").split())[:200]
    return ("---\nname: %s\ndescription: %s\nmetadata:\n  type: %s\n  origin: %s\n  modified: %s\n---\n\n%s\n" % (
        item["name"], json.dumps(desc, ensure_ascii=False) if (":" in desc or desc.startswith(("'", '"', "[", "{"))) else desc,
        item["type"], origin, time.strftime("%Y-%m-%dT%H:%M:%S"), str(item.get("body") or "").strip()))


class Folder:
    """One engine memory folder. All writes go through here (names are slugs, paths stay inside the folder)."""

    def __init__(self, path):
        self.path = os.path.abspath(path)

    def notes(self):
        out = []
        try:
            names = sorted(os.listdir(self.path))
        except OSError:
            return out
        for fn in names:
            p = os.path.join(self.path, fn)
            if fn.lower().endswith(".md") and fn != INDEX and os.path.isfile(p):
                try:
                    n = read_note(p)
                except OSError:
                    continue
                st = os.stat(p)
                n.update(file=fn, size=st.st_size, mtime=int(st.st_mtime * 1000))
                out.append(n)
        return out

    def index_lines(self):
        try:
            with open(os.path.join(self.path, INDEX), encoding="utf-8", errors="replace") as f:
                return f.read().splitlines()
        except OSError:
            return []

    def prompt_view(self, limit=MAX_MEMORY_CHARS):
        """The existing memory as the helper model sees it: every note's name, type, description, and bodies while they fit."""
        notes = self.notes()
        if not notes:
            return "(empty)"
        parts, used = [], 0
        for n in notes:
            head = "## %s  [type: %s] [modified: %s]\n%s\n" % (n["name"], n["type"] or "?", n["modified"] or "?", n["description"])
            body = n["body"] + "\n" if used + len(head) + len(n["body"]) < limit else "(body omitted)\n"
            parts.append(head + body)
            used += len(head) + len(body)
        return blank_secrets("\n".join(parts))

    def write(self, items, origin="cc-free memory helper"):
        """Create / replace notes; returns the file names written. Items were validated by clean_items()."""
        os.makedirs(self.path, exist_ok=True)
        by_name = {n["name"]: n["file"] for n in self.notes()}
        written = []
        for it in items:
            fn = by_name.get(it["name"]) or (it["name"] + ".md")
            p = os.path.join(self.path, fn)
            if os.path.dirname(os.path.abspath(p)) != self.path:
                continue
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(note_text(it, origin))
            os.replace(tmp, p)
            written.append((fn, it))
        self.reindex({fn: it for fn, it in written})
        return [fn for fn, _ in written]

    def delete(self, names):
        by_name = {n["name"]: n["file"] for n in self.notes()}
        gone = []
        for nm in names:
            fn = by_name.get(nm)
            if fn:
                try:
                    os.remove(os.path.join(self.path, fn))
                    gone.append(fn)
                except OSError:
                    pass
        if gone:
            self.reindex({})
        return gone

    def delete_file(self, fn):
        p = os.path.join(self.path, os.path.basename(fn))
        if os.path.basename(fn) == INDEX or not p.lower().endswith(".md") or not os.path.isfile(p):
            return False
        os.remove(p)
        self.reindex({})
        return True

    def reindex(self, fresh):
        """Rewrite MEMORY.md: keep the existing lines of notes that still exist (the engine's model may have written them),
        refresh the line of notes written now, add lines for notes that have none, drop lines of notes that are gone."""
        files = {n["file"]: n for n in self.notes()}
        out, seen = [], set()
        for line in self.index_lines():
            m = INDEX_LINE.match(line)
            if not m:
                if line.strip() and not line.lstrip().startswith("- ["):
                    out.append(line)                              # a heading or note of the model's own: keep it
                continue
            fn = os.path.basename(m.group(2))
            if fn not in files or fn in seen:
                continue
            seen.add(fn)
            if fn in fresh:
                it = fresh[fn]
                line = "- [%s](%s) — %s" % (it.get("title") or it["name"], fn, " ".join(str(it.get("description") or "").split()))
            out.append(line)
        for fn, n in files.items():
            if fn in seen:
                continue
            it = fresh.get(fn) or {}
            out.append("- [%s](%s) — %s" % (it.get("title") or n["name"], fn,
                                             " ".join(str(it.get("description") or n["description"] or "").split())))
        tmp = os.path.join(self.path, INDEX + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + ("\n" if out else ""))
        os.replace(tmp, os.path.join(self.path, INDEX))


def clean_items(raw, limit=MAX_ITEMS):
    """Validate the model's notes: known type, slug name, short texts, no secrets. -> (items, refused count)."""
    items, refused = [], 0
    for it in (raw if isinstance(raw, list) else [])[:limit * 2]:
        if not isinstance(it, dict):
            continue
        name = slug(it.get("name") or it.get("title"))
        body = str(it.get("body") or "").strip()
        typ = str(it.get("type") or "").strip().lower()
        if not name or not body or name == "memory":
            continue
        if typ not in TYPES:
            typ = "project"
        texts = " ".join(str(it.get(k) or "") for k in ("title", "description", "body"))
        if has_secret(texts):
            refused += 1
            continue
        items.append({"name": name, "title": " ".join(str(it.get("title") or name).split())[:80],
                      "description": " ".join(str(it.get("description") or "").split())[:200], "type": typ, "body": body[:4000],
                      "scope": "user" if str(it.get("scope") or "").lower() == "user" else "project"})
        if len(items) >= limit:
            break
    return items, refused


# ---------------------------------------------------------------- the conversation part sent to the model
def conversation_since(path, rows, after):
    """Text of the user prompts and the assistant's visible answers on the current branch after row `after` (None = all).
    rows: [(uuid, offset)] of the branch in order (history.Tree.path()). -> (text, last uuid)."""
    start = 0
    if after:
        ids = [u for u, _ in rows]
        if after in ids:
            start = ids.index(after) + 1
    pick = rows[start:]
    if not pick:
        return "", after
    parts = []
    with open(path, "rb") as f:
        for u, off in pick:
            if off is None or off < 0:
                continue
            f.seek(off)
            try:
                d = json.loads(f.readline().decode("utf-8", "replace"))
            except ValueError:
                continue
            t = d.get("type")
            msg = d.get("message") or {}
            content = msg.get("content")
            if t == "user":
                if isinstance(content, str):
                    txt = content
                elif isinstance(content, list):
                    txt = "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
                else:
                    txt = ""
                if txt.strip() and not d.get("isMeta") and not txt.lstrip().startswith("<"):
                    parts.append("USER: " + txt.strip()[:3000])
            elif t == "assistant" and isinstance(content, list):
                txt = "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text").strip()
                tools = [b.get("name") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
                if txt:
                    parts.append("ASSISTANT: " + txt[:2000])
                elif tools:
                    parts.append("ASSISTANT used tools: " + ", ".join(str(x) for x in tools[:6]))
    text = "\n\n".join(parts)
    if len(text) > MAX_INPUT:
        text = "(earlier part left out)\n" + text[-MAX_INPUT:]
    return blank_secrets(text), pick[-1][0]


# ---------------------------------------------------------------- the service
class MemoryService:
    """Settings + state in <gui>\\memory.json, backups in <gui>\\memory-backups, one worker thread for the model calls."""

    def __init__(self, cfg, history, complete=None, default_profile=None):
        self.cfg = cfg
        self.history = history
        self.file = cfg.gui_dir("memory.json")
        self.backup_dir = cfg.gui_dir("memory-backups")
        self.projects = os.path.join(cfg.config_home(), "projects")
        self.client = GatewayClient(cfg)
        self.complete = complete or self._complete       # tests inject a fake model
        self.default_profile = default_profile or (lambda: None)
        self.lock = threading.RLock()
        self.q = queue.Queue()
        self.queued = set()
        self.busy = None
        self.settle = 1.0
        self.notify = None                                # (sid, text) -> a notice in that conversation, set by the manager
        self.state = self._load()
        self.worker = threading.Thread(target=self._run, daemon=True, name="memory-helper")
        self.worker.start()

    # -- state ------------------------------------------------------------------------------------------
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                doc = json.load(f)
            if not isinstance(doc, dict):
                raise ValueError
        except (OSError, ValueError):
            doc = {}
        st = {"settings": dict(DEFAULTS), "cursors": {}, "since": {}, "log": []}
        if isinstance(doc.get("settings"), dict):
            for k in DEFAULTS:
                if k in doc["settings"]:
                    st["settings"][k] = doc["settings"][k]
        for k in ("cursors", "since"):
            if isinstance(doc.get(k), dict):
                st[k] = doc[k]
        if isinstance(doc.get("log"), list):
            st["log"] = doc["log"][-100:]
        return st

    def _save(self):
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        tmp = self.file + ".tmp"
        with self.lock:
            cur = self.state["cursors"]
            if len(cur) > 500:                             # oldest conversations first out
                for k in list(cur)[:len(cur) - 500]:
                    cur.pop(k, None)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.file)

    def settings(self):
        with self.lock:
            s = dict(self.state["settings"])
        s["profile_used"] = s.get("profile") or self.default_profile()
        return s

    def set_settings(self, b):
        with self.lock:
            s = self.state["settings"]
            if "enabled" in b:
                s["enabled"] = bool(b["enabled"])
            if "profile" in b:
                p = b["profile"]
                s["profile"] = p if isinstance(p, str) and re.match(r"^[A-Za-z0-9._-]{1,64}$", p) else None
            if "consolidate_every" in b:
                n = b["consolidate_every"]
                s["consolidate_every"] = n if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 1000 else s["consolidate_every"]
            self._save()
        return self.settings()

    def _log(self, **kw):
        kw["t"] = int(time.time() * 1000)
        with self.lock:
            self.state["log"].append(kw)
            self.state["log"] = self.state["log"][-100:]
            self._save()

    # -- folders ----------------------------------------------------------------------------------------
    def folder_ok(self, path):
        """Only <config dir>\\projects\\<one folder>\\memory is ever touched."""
        if not isinstance(path, str) or not path:
            return None
        p = os.path.normcase(os.path.abspath(path.rstrip("\\/")))
        root = os.path.normcase(os.path.abspath(self.projects))
        if os.path.basename(p) != "memory" or os.path.normcase(os.path.dirname(os.path.dirname(p))) != root:
            return None
        return os.path.abspath(path.rstrip("\\/"))

    def folders(self):
        out = []
        try:
            names = sorted(os.listdir(self.projects))
        except OSError:
            return out
        for nm in names:
            p = os.path.join(self.projects, nm, "memory")
            if os.path.isdir(p):
                notes = Folder(p).notes()
                if notes:
                    out.append({"dir": p, "project": nm, "notes": [
                        {k: n[k] for k in ("file", "name", "description", "type", "modified", "size", "mtime")} for n in notes]})
        return out

    def note(self, d, fn):
        p = self.folder_ok(d)
        if not p:
            return None
        path = os.path.join(p, os.path.basename(fn or ""))
        if not path.lower().endswith(".md") or not os.path.isfile(path):
            return None
        n = read_note(path)
        return {"file": os.path.basename(path), "name": n["name"], "text": n["text"][:20000]}

    # -- backups / undo -------------------------------------------------------------------------------------
    def _backup(self, folder, why):
        stamp = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
        dst = os.path.join(self.backup_dir, stamp)
        while os.path.exists(dst):                       # two folders backed up in the same millisecond (9u: user + project)
            dst += "b"
        os.makedirs(dst, exist_ok=True)
        if os.path.isdir(folder.path):
            for fn in os.listdir(folder.path):
                src = os.path.join(folder.path, fn)
                if fn.lower().endswith(".md") and os.path.isfile(src):
                    shutil.copy2(src, os.path.join(dst, fn))
        with open(os.path.join(dst, "backup.json"), "w", encoding="utf-8") as f:
            json.dump({"dir": folder.path, "why": why, "t": int(time.time() * 1000)}, f, ensure_ascii=False)
        try:
            olds = sorted(x for x in os.listdir(self.backup_dir) if os.path.isdir(os.path.join(self.backup_dir, x)))
            for x in olds[:-KEEP_BACKUPS]:
                shutil.rmtree(os.path.join(self.backup_dir, x), ignore_errors=True)
        except OSError:
            pass
        return stamp

    def undo(self, backup):
        """Put a memory folder back to how it was before the write that made `backup`."""
        if not isinstance(backup, str) or not re.match(r"^[0-9-]{19,24}$", backup):
            return {"ok": False, "error": "没有这个备份"}
        src = os.path.join(self.backup_dir, backup)
        try:
            with open(os.path.join(src, "backup.json"), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return {"ok": False, "error": "没有这个备份"}
        d = self.folder_ok(meta.get("dir"))
        if not d:
            return {"ok": False, "error": "备份指向的文件夹不对"}
        with self.lock:
            folder = Folder(d)
            own = self._backup(folder, "undo")               # the undo itself can be undone
            os.makedirs(d, exist_ok=True)
            for fn in os.listdir(d):
                if fn.lower().endswith(".md"):
                    os.remove(os.path.join(d, fn))
            for fn in os.listdir(src):
                if fn.lower().endswith(".md"):
                    shutil.copy2(os.path.join(src, fn), os.path.join(d, fn))
        self._log(op="undo", dir=d, backup=own, restored=backup)
        return {"ok": True}

    def delete_note(self, d, fn):
        p = self.folder_ok(d)
        if not p:
            return {"ok": False, "error": "文件夹不对"}
        with self.lock:
            folder = Folder(p)
            bk = self._backup(folder, "delete")
            ok = folder.delete_file(fn)
        if ok:
            self._log(op="delete", dir=p, files=[os.path.basename(fn)], backup=bk)
        return {"ok": ok}

    # -- the model --------------------------------------------------------------------------------------
    def _complete(self, profile, system, user, purpose):
        return self.client.call("/_cc/complete", {"profile": profile, "system": system, "user": user, "json": True,
                                                   "max_tokens": 2500, "purpose": purpose}, timeout=200)

    def _ask(self, system, user, purpose):
        prof = self.settings()["profile_used"]
        if not prof:
            raise GatewayError("no_profile", "没有可用的模型档案")
        r = self.complete(prof, system, user, purpose)
        if not r.get("ok"):
            raise GatewayError("model", "记忆模型没回答（%s %s）" % (r.get("status"), r.get("error") or ""))
        return parse_json(r.get("text")), r.get("usage") or {}

    # -- jobs -------------------------------------------------------------------------------------------
    def turn_ended(self, sid, memory_dir):
        """Called by a session when a turn finished (never for incognito ones). Cheap: only queues."""
        with self.lock:
            if not self.state["settings"].get("enabled") or sid in self.queued:
                return False
            d = self.folder_ok(memory_dir)
            if not d:
                return False
            self.queued.add(sid)
        self.q.put(("extract", sid, d))
        return True

    def consolidate_now(self, d):
        p = self.folder_ok(d)
        if not p:
            return {"ok": False, "error": "文件夹不对"}
        self.q.put(("consolidate", None, p))
        return {"ok": True, "queued": True}

    def status(self):
        with self.lock:
            return {"settings": self.settings(), "busy": self.busy, "queued": self.q.qsize(),
                    "log": list(reversed(self.state["log"][-30:]))}

    def _run(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            kind, sid, d = job
            with self.lock:
                self.queued.discard(sid)
                self.busy = {"kind": kind, "sid": sid}
            try:
                if kind == "extract":
                    self.extract(sid, d)
                else:
                    self.consolidate(d)
            except Exception as e:                           # noqa: BLE001 - a helper must never take the backend down
                self._log(op=kind, sid=sid, dir=d, error="%s: %s" % (type(e).__name__, str(e)[:200]))
            finally:
                with self.lock:
                    self.busy = None
                self.q.task_done()

    def stop(self):
        self.q.put(None)

    def wait_idle(self, timeout=30):
        """Tests: until the queue is empty and nothing runs."""
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                if self.q.unfinished_tasks == 0 and self.busy is None:
                    return True
            time.sleep(0.05)
        return False

    def extract(self, sid, d):
        time.sleep(self.settle)                          # the engine writes the transcript's last lines around 'result'
        path, tree = self.history.tree(sid)
        if not path or tree is None:
            return
        rows = [(u, tree.rows[u].off) for u in tree.path()]
        with self.lock:
            after = self.state["cursors"].get(sid)
        text, last = conversation_since(path, rows, after)
        if not text.strip() or "USER:" not in text:
            with self.lock:
                self.state["cursors"][sid] = last
                self._save()
            return
        folder = Folder(d)
        ufolder = Folder(user_dir(self.cfg.config_home()))
        same = os.path.normcase(folder.path) == os.path.normcase(ufolder.path)
        user = "Existing memory of this project:\n%s\n\nExisting memory about the user (all projects):\n%s\n\n" \
               "New part of the conversation:\n%s" % (folder.prompt_view(), "(same folder)" if same else
                                                     ufolder.prompt_view(limit=6000), text)
        doc, usage = self._ask(EXTRACT_SYSTEM, user, "extract")
        items, refused = clean_items((doc or {}).get("save"))
        with self.lock:
            self.state["cursors"][sid] = last
            files, bk = [], None
            proj = [i for i in items if same or i["scope"] != "user"]
            mine = [i for i in items if not same and i["scope"] == "user"]
            if proj:
                bk = self._backup(folder, "extract")
                files = folder.write(proj)
                self.state["since"][d] = int(self.state["since"].get(d, 0)) + len(files)
            if mine:                                      # (each folder has its own backup, so each can be undone)
                ubk = self._backup(ufolder, "extract")
                ufiles = ufolder.write(mine)
                self._log(op="extract", sid=sid, dir=ufolder.path, files=ufiles, titles=[i["title"] for i in mine],
                          refused=0, backup=ubk, tokens_in=None, out=None, bad_answer=False)
            self._save()
        self._log(op="extract", sid=sid, dir=d, files=files, titles=[i["title"] for i in items], refused=refused,
                  backup=bk, tokens_in=usage.get("in"), out=usage.get("out"), bad_answer=doc is None)
        if files and self.notify:
            try:
                self.notify(sid, "已记住：%s（设置 → 记忆 里可以查看、撤销）" % "；".join(i["title"] for i in items))
            except Exception:                                # noqa: BLE001
                pass
        every = int(self.settings().get("consolidate_every") or 0)
        if every and self.state["since"].get(d, 0) >= every:
            self.consolidate(d)

    def consolidate(self, d):
        folder = Folder(d)
        notes = folder.notes()
        with self.lock:
            self.state["since"][d] = 0
            self._save()
        if len(notes) < 2:
            return
        view = folder.prompt_view(limit=60000)
        doc, usage = self._ask(CONSOLIDATE_SYSTEM, "The memory notes:\n\n" + view, "consolidate")
        if doc is None:
            self._log(op="consolidate", dir=d, error="answer was not JSON", tokens_in=usage.get("in"), out=usage.get("out"))
            return
        items, refused = clean_items(doc.get("update"), limit=40)
        names = {n["name"] for n in notes}
        dels = [slug(x) for x in (doc.get("delete") or []) if isinstance(x, str)]
        dels = [x for x in dels if x in names and x not in {i["name"] for i in items}]
        if len(dels) > max(3, len(notes) // 2) and not items:
            self._log(op="consolidate", dir=d, error="refused: it wanted to delete %d of %d notes" % (len(dels), len(notes)))
            return
        if not items and not dels:
            self._log(op="consolidate", dir=d, files=[], tokens_in=usage.get("in"), out=usage.get("out"))
            return
        with self.lock:
            bk = self._backup(folder, "consolidate")
            files = folder.write(items, origin="cc-free memory helper (tidy)") if items else []
            gone = folder.delete(dels) if dels else []
        self._log(op="consolidate", dir=d, files=files, deleted=gone, refused=refused, backup=bk,
                  tokens_in=usage.get("in"), out=usage.get("out"))

