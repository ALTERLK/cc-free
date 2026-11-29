"""enhance.py - DESIGN 9v: help a rough request become a good one (plan phase 4).

Two parts:
  * 4a "优化" (the ✨ button in the composer): a cheap model (the memory helper's) rewrites the draft into a clear,
    specific, scoped request, using the recent conversation, the project's file list and the related memory notes. The
    result goes back into the box; the user edits it and sends it themself (Augment / Kiro do it this way). One call of
    about 2-6k tokens, only when the button is pressed.
  * 4b vague messages (no model call): a short message or one that points at "this" / "still broken" gets, through the
    UserPromptSubmit hook, what it most likely refers to - files changed in this conversation, the last steps, files of
    the project whose names it mentions, the most recently changed files - plus the advice to ask 1-3 questions with
    AskUserQuestion when it is still unclear. The user's words are never changed.

Settings and today's counts live in <gui>\\enhance.json. The user's text is never stored.
"""
import json
import os
import re
import threading
import time

from .gateway_sup import GatewayClient
from .memory import blank_secrets, conversation_since, parse_json
from . import recall

DEFAULTS = {"vague_context": True, "profile": None}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build", ".idea", ".vscode", ".mypy_cache",
             ".pytest_cache", ".tox", "target", ".next", ".cache", "site-packages"}
MAX_FILES = 300
SECRET_NAMES = re.compile(r"(^|[\\/])(\.env(\..*)?|endpoint\.env|.*\.key|.*\.pem|id_rsa.*|credentials.*|.*\.token)$", re.I)

ENHANCE_SYSTEM = """You improve a request a user is about to send to a coding assistant (an agent that can read and edit \
files, run commands and use tools in the user's project). Rewrite the draft so the assistant can act on it well:
- keep the user's intent, language and tone; never add requirements, features or opinions the user did not ask for;
- make it specific: name the files, functions, commands or errors it most likely means, but only when the project file \
list, the conversation or the memory make that clear; otherwise leave it general;
- state the goal, the scope (what to change and what to leave alone) and how to tell it is done (e.g. which test or \
command should pass), when these follow from the context;
- when something important is ambiguous, keep the request and add one short line asking the assistant to ask the user \
first, naming the open question;
- short and plain: a few lines or a short list, not an essay; do not explain the rewrite inside it;
- never include keys, passwords or tokens.
Answer with JSON only: {"prompt": "the rewritten request", "changes": "one short sentence in the user's language on what \
you made clearer"}. If the draft is already clear, return it unchanged with changes "".
"""

VAGUE = re.compile(r"这个|那个|上面|刚才|之前那|还是不行|还是报错|还是错|又报错|又不行|没用|不行啊|改一下|再试|继续|接着|同样|一样的|照着|"
                   r"\b(?:this|that|it|these|those|again|still|same|continue|fix it|try again)\b", re.I)
_SLASH = re.compile(r"^\s*/\w")


def is_vague(text):
    """Short, or points at something it does not name. Slash commands and empty messages are not."""
    t = " ".join(str(text or "").split())
    if not t or _SLASH.match(t):
        return False
    cjk = len(re.findall(r"[一-鿿]", t))
    short = (cjk >= len(t) / 3 and len(t) <= 12) or (cjk < len(t) / 3 and len(t) <= 30)
    return short or (len(t) <= 80 and VAGUE.search(t) is not None)


def project_files(cwd, limit=MAX_FILES):
    """-> [(relative path, mtime)] of the project, two folders deep, without build / VCS folders or key files."""
    out = []
    if not cwd or not os.path.isdir(cwd):
        return out
    base = os.path.abspath(cwd)
    for root, dirs, files in os.walk(base):
        depth = os.path.relpath(root, base).count(os.sep) + (0 if root == base else 1)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")) if depth < 2 else []
        for f in sorted(files):
            rel = os.path.relpath(os.path.join(root, f), base)
            if SECRET_NAMES.search(rel):
                continue
            try:
                out.append((rel, os.path.getmtime(os.path.join(root, f))))
            except OSError:
                continue
            if len(out) >= limit:
                return out
    return out


def memory_dir_for(config_home, cwd):
    """The engine's memory folder for a project (the git root when there is one, like the engine)."""
    d = os.path.abspath(cwd or ".")
    probe = d
    while True:
        if os.path.exists(os.path.join(probe, ".git")):
            d = probe
            break
        up = os.path.dirname(probe)
        if up == probe:
            break
        probe = up
    return os.path.join(config_home, "projects", re.sub(r"[^A-Za-z0-9]", "-", d), "memory")


def mentioned_files(text, files):
    """Project files whose name (or name without extension) appears in the text."""
    low = str(text or "").lower()
    hits = []
    for rel, _ in files:
        name = os.path.basename(rel).lower()
        stem = os.path.splitext(name)[0]
        if name in low or (len(stem) >= 4 and re.search(r"(?<![a-z0-9_])%s(?![a-z0-9_])" % re.escape(stem), low)):
            hits.append(rel)
    return hits[:8]


class Enhancer:
    def __init__(self, cfg, history, complete=None, default_profile=None):
        self.cfg = cfg
        self.history = history
        self.file = cfg.gui_dir("enhance.json")
        self.client = GatewayClient(cfg)
        self.complete = complete or self._complete
        self.default_profile = default_profile or (lambda: None)
        self.lock = threading.RLock()
        self.state = self._load()

    # -- settings / counts ------------------------------------------------------------------------------
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                doc = json.load(f)
            if not isinstance(doc, dict):
                raise ValueError
        except (OSError, ValueError):
            doc = {}
        st = {"settings": dict(DEFAULTS), "today": {}}
        s = doc.get("settings") if isinstance(doc.get("settings"), dict) else {}
        st["settings"]["vague_context"] = bool(s.get("vague_context", True))
        p = s.get("profile")
        st["settings"]["profile"] = p if isinstance(p, str) and re.fullmatch(r"[\w.-]{1,64}", p) else None
        if isinstance(doc.get("today"), dict):
            st["today"] = doc["today"]
        return st

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.file)
        except OSError:
            pass

    def settings(self):
        with self.lock:
            s = dict(self.state["settings"])
        s["profile_used"] = s["profile"] or self.default_profile()
        return s

    def on(self, key):
        with self.lock:
            return bool(self.state["settings"].get(key))

    def set_settings(self, b):
        with self.lock:
            if "vague_context" in b:
                self.state["settings"]["vague_context"] = bool(b["vague_context"])
            if "profile" in b:
                p = b["profile"]
                self.state["settings"]["profile"] = p if isinstance(p, str) and re.fullmatch(r"[\w.-]{1,64}", p) else None
            self._save()
        return self.settings()

    def today(self):
        day = time.strftime("%Y-%m-%d")
        with self.lock:
            t = self.state["today"]
            if t.get("day") != day:
                t.clear()
                t.update(day=day, calls=0, failed=0, tokens_in=0, tokens_out=0)
            return t

    def status(self):
        return {"settings": self.settings(), "today": dict(self.today())}

    # -- 4a: the rewrite ----------------------------------------------------------------------------------------
    def _complete(self, profile, system, user, purpose):
        return self.client.call("/_cc/complete", {"profile": profile, "system": system, "user": user, "json": True,
                                                   "thinking": False, "max_tokens": 1200, "purpose": purpose}, timeout=90)

    def context(self, text, cwd=None, sid=None, session=None, incognito=False):
        """What the rewrite may look at: the recent conversation, the project's files, the related memory."""
        parts = []
        convo = ""
        if session is not None:
            msgs = [m for m in list(session.texts.values()) if isinstance(m, str) and m.strip()][-6:]
            if not incognito and sid and self.history is not None:
                try:
                    path, tree = self.history.tree(sid)
                    if path and tree is not None:
                        convo, _ = conversation_since(path, [(u, tree.rows[u].off) for u in tree.path()], None)
                except Exception:                                # noqa: BLE001 - no history is fine
                    convo = ""
            if not convo and msgs:
                convo = "\n".join("USER: " + m for m in msgs)
        if convo:
            parts.append("Recent conversation (newest last):\n" + convo[-6000:])
        files = project_files(cwd)
        if files:
            parts.append("Project folder %s, files (two levels):\n%s" % (cwd, "\n".join(r for r, _ in files[:200])))
        if not incognito:
            mem = []
            folders = [("project", memory_dir_for(self.cfg.config_home(), cwd) if cwd else None),
                       ("user", os.path.join(self.cfg.config_home(), "projects", "cc-free-user", "memory"))]
            if session is not None and getattr(session.translator, "memory_dir", None):
                folders[0] = ("project", session.translator.memory_dir)
            for n in recall.pick(text, folders, first=True, budget=2500):
                mem.append("- %s: %s" % (n.get("description") or n["name"], n["body"].strip()[:500]))
            if mem:
                parts.append("Memory notes that may apply:\n" + "\n".join(mem))
        return "\n\n".join(parts)

    def enhance(self, text, cwd=None, sid=None, session=None, incognito=False):
        draft = str(text or "").strip()
        if len(draft) < 2:
            return {"ok": False, "error": "先写点什么再优化"}
        if len(draft) > 8000:
            return {"ok": False, "error": "太长了（超过 8000 字），不用优化"}
        prof = self.settings()["profile_used"]
        if not prof:
            return {"ok": False, "error": "没有可用的模型（设置 → 模型）"}
        ctx = self.context(draft, cwd, sid, session, incognito)
        user = "%s\n\nThe user's draft:\n<draft>\n%s\n</draft>" % (ctx or "(no context)", draft.replace("</draft>", "</ draft>"))
        t = self.today()
        try:
            r = self.complete(prof, ENHANCE_SYSTEM, blank_secrets(user), "enhance")
        except Exception as e:                       # noqa: BLE001 - the gateway may be down
            r = {"ok": False, "error": str(e)[:200]}
        with self.lock:
            t["calls"] += 1
            u = (r or {}).get("usage") or {} if isinstance(r, dict) else {}
            t["tokens_in"] += int(u.get("in") or 0)
            t["tokens_out"] += int(u.get("out") or 0)
        doc = parse_json(r.get("text")) if isinstance(r, dict) and r.get("ok") else None
        out = str((doc or {}).get("prompt") or "").strip() if isinstance(doc, dict) else ""
        if not out:
            with self.lock:
                t["failed"] += 1
                self._save()
            why = (r or {}).get("error") if isinstance(r, dict) and not r.get("ok") else "模型的回答看不懂"
            return {"ok": False, "error": "没有优化成（%s）" % (why or "没有回答")}
        with self.lock:
            self._save()
        return {"ok": True, "prompt": blank_secrets(out)[:12000], "changes": str(doc.get("changes") or "")[:300],
                "profile": prof, "usage": {"in": u.get("in"), "out": u.get("out")}}

    # -- 4b: vague messages ---------------------------------------------------------------------------------------
    def vague_context(self, text, cwd, edited=(), last_steps=(), first=False):
        """-> (context for the model, short summary for the user) or (None, None)."""
        if not self.on("vague_context") or not is_vague(text):
            return None, None
        lines, shown = [], []
        edited = [p for p in edited if p][-6:]
        if edited:
            lines.append("Files changed earlier in this conversation: " + ", ".join(edited))
            shown.append("最近改过 " + "、".join(os.path.basename(p) for p in edited[-3:]))
        if last_steps:
            lines.append("The last steps before this message: " + "; ".join(last_steps[-6:]))
            shown.append("上一步做了什么")
        files = project_files(cwd) if (first or not edited) else []
        named = mentioned_files(text, files)
        if named:
            lines.append("Project files this message seems to name: " + ", ".join(named))
            shown.append("提到的文件 " + "、".join(os.path.basename(p) for p in named[:3]))
        if first and files and not edited:
            recent = [r for r, _ in sorted(files, key=lambda x: -x[1])[:5]]
            lines.append("Most recently changed files in the project: " + ", ".join(recent))
            shown.append("项目里最近改动的文件")
        lines.append("If it is still unclear what the user means, ask 1-3 short questions with AskUserQuestion before "
                     "changing anything; otherwise go ahead.")
        text_out = ("cc-free note: the user's message is short or refers to something it does not name. What it most "
                    "likely refers to:\n" + "\n".join("- " + l for l in lines))
        return blank_secrets(text_out), ("；".join(shown) or "提醒模型不清楚时先问你")
