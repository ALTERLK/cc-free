"""experience.py - DESIGN 9u: "experience" injected into every conversation, and learned from the user's corrections.

Three parts:
  * the seed pack (SEED): short working rules from mistakes agents made on this machine (Windows paths in Git Bash, UTF-8,
    shells eating backslashes, CRLF, read before edit, verify before done ...). The first rules are per system
    (SEED_PLATFORM: Windows / macOS / Linux), the rest are the same everywhere. Sent with initialize.appendSystemPrompt, so
    it is in every request's system prompt (also after compaction) and stays in the provider's prompt cache.
  * per-family hints (FAMILY_HINTS): what DeepSeek / GLM / Qwen models tend to get wrong in an agent loop.
  * learned rules (Cortex, arXiv 2610.14216: short rules distilled from corrections help small models most). After a turn
    with a signal - the user corrected the assistant, a tool failed and a later call of it worked, the turn was stopped -
    a cheap model (the memory helper's) proposes at most 2 rules "when X -> do Y" or says one repeats an existing rule.
    A rule becomes active when it came up twice, or when the user adopts it in Settings → 经验. Active rules with
    triggers (keywords, tools, paths) are delivered when they match (hooks.py: the message, a failed tool); rules without
    triggers join the system prompt the next time an engine starts. Hits are counted; rules that never fire are flagged.

Settings, rules and the learner's cursors live in <gui>\\experience.json. No user text is stored except the rules
themselves (key-shaped strings are refused).
"""
import json
import os
import queue
import re
import threading
import time
import uuid

from .gateway_sup import GatewayClient, GatewayError
from .memory import blank_secrets, conversation_since, has_secret, parse_json

DEFAULTS = {"seed": True, "deliver_memory": True, "finish_check": True, "learn": True}
SYSTEM_BUDGET = 1600          # characters of learned trigger-less rules in the system prompt
MAX_RULES = 200
STALE_DAYS = 30

SEED_HEAD = """# cc-free experience pack
Working rules learned from mistakes agents made on this kind of setup. Follow them unless the user says otherwise."""

SEED_PLATFORM = {
    "windows": """- This is Windows. The Bash tool is Git Bash: write paths with forward slashes or quote Windows paths; an unquoted \
backslash is eaten by bash. Use /dev/null, not NUL. PowerShell syntax does not work inside Bash.
- Python: run it with `python -X utf8` (or PYTHONUTF8=1) so Chinese text does not crash on the console code page; open \
files with encoding="utf-8".
- Shells may change backslashes and "\\n" inside heredocs and inline scripts. To write code that has escapes or Windows \
paths, use the Write tool instead of echo / heredoc.
- Keep a file's line endings (CRLF or LF) when you edit it; never convert a whole file by accident.""",
    "macos": """- This is macOS. The shell is zsh: unmatched globs are an error ("no matches found"), so quote patterns like \
'*.py' or "x[1]"; word splitting of unquoted variables differs from bash.
- The command-line tools are BSD ones: `sed -i ''` needs the empty suffix argument, `grep -P` does not exist (use \
`grep -E` or rg), there is no `timeout` (use `perl -e 'alarm N; exec @ARGV'` or Python), `date`, `stat`, `find` \
and `xargs` take other options than GNU's.
- Python is `python3` (`python` may not exist); pip is `python3 -m pip`. Homebrew lives in /opt/homebrew (Apple \
silicon) or /usr/local; installing with brew changes the user's machine - ask first.
- Paths are case-insensitive but case-preserving (APFS): keep a file's exact name. /tmp and /var are links to /private/...
- Never use sudo; do not change system settings (defaults write, launchctl, csrutil, diskutil ...) unless asked.""",
    "linux": """- This is Linux with GNU tools; Python is `python3`. Do not use sudo or change system settings unless asked.""",
}

PLATFORM = "windows" if os.name == "nt" else "macos" if os.uname().sysname == "Darwin" else "linux"

SEED_COMMON = """- Read a file before editing it, edit with exact unique text, and after a failed edit read the file again instead of \
guessing.
- After changing code, run the relevant test, build or the program before you say it is done; if you cannot, say so.
- For work of 3 or more steps keep the task list current so the user can follow.
- When a command fails, read the error and change something before retrying; never repeat the same failing call twice.
- Look at a file or folder before deleting or overwriting it; prefer a backup or a move over deleting.
- Never print, copy or send keys, tokens or the files that hold them (.env, endpoint.env, *.key, credentials).
- Stay inside the request: no unrelated refactors, new dependencies, commits or pushes unless the user asks.
- Answer in the user's language. End with a short summary: what changed, how it was checked, what is left."""


def seed_for(platform=PLATFORM):
    return "\n".join((SEED_HEAD, SEED_PLATFORM[platform], SEED_COMMON))


SEED = seed_for()

FAMILY_HINTS = (
    (re.compile(r"deepseek", re.I), """# Notes for this model (DeepSeek)
- Tool arguments must be valid JSON that matches the tool's schema exactly; do not invent parameters.
- Carry a plan out with tool calls; do not stop after describing what you would do.
- Never say a file was changed, a test passed or a command ran unless a tool call in this conversation shows it."""),
    (re.compile(r"glm|zhipu|chatglm", re.I), """# Notes for this model (GLM)
- Tool arguments must be valid JSON that matches the tool's schema exactly.
- Keep going until the task is done; do not end a turn with only a plan.
- Report only what tool results show; do not claim success you did not see."""),
    (re.compile(r"qwen|qwq", re.I), """# Notes for this model (Qwen)
- Tool arguments must be valid JSON that matches the tool's schema exactly; one call per step unless they are independent.
- Read files before editing them; use exact text from the file in edits.
- Report only what tool results show."""),
)

CORRECTION = re.compile(r"不对|错了|不是这样|不是这个|不要再|别再|又[错忘]|还是不行|还是错|我说的是|我要的是|应该是|你忘了|没让你|"
                        r"\bwrong\b|\bnot what\b|\bthat's not\b|\bdon't\b|\bstop doing\b|\binstead\b|\bagain\b|\bI said\b", re.I)

LEARN_SYSTEM = """You turn what went wrong in a coding assistant's conversation into short working rules ("experience") \
that help it in FUTURE conversations. You get the new part of the conversation (the user's messages and the assistant's \
answers), the signals the harness noticed (the user corrected the assistant, a tool call failed and a later call worked, \
the user stopped the turn) and the existing rules with their ids.

Write a rule only when it is specific, actionable ("when X, do Y"), not obvious, and would help again in another \
conversation. Not the content of this task, not a fact about the project or the user (a separate memory keeps those), \
never secrets. When the lesson is already an existing rule, return {"same_as": "<its id>"} instead of a new rule.

Answer with JSON only:
{"rules": [{"same_as": null, "when": {"keywords": ["..."], "tools": ["Bash"], "paths": ["*.py"]}, "do": "one or two \
imperative sentences in the user's language", "why": "short reason"}]}
Triggers are optional (empty lists = always relevant). Usually the answer is {"rules": []}. At most 2 rules."""


def family_hint(model):
    for rx, text in FAMILY_HINTS:
        if rx.search(str(model or "")):
            return text
    return ""


def _clean_list(v, n=8, size=60):
    out = []
    for x in (v if isinstance(v, list) else []):
        s = " ".join(str(x).split())[:size]
        if s and s not in out:
            out.append(s)
        if len(out) >= n:
            break
    return out


def clean_rule(raw):
    """A rule from the model or the user -> {when, do, why} or None."""
    if not isinstance(raw, dict):
        return None
    do = " ".join(str(raw.get("do") or "").split())[:400]
    why = " ".join(str(raw.get("why") or "").split())[:200]
    if len(do) < 6 or has_secret(do + " " + why):
        return None
    w = raw.get("when") if isinstance(raw.get("when"), dict) else {}
    return {"when": {"keywords": _clean_list(w.get("keywords")), "tools": _clean_list(w.get("tools"), 6, 80),
                     "paths": _clean_list(w.get("paths"), 6, 120)}, "do": do, "why": why}


def _norm(text):
    return re.sub(r"[\s，。,.;；:：!！?？、\"'“”‘’()（）]+", "", str(text or "")).lower()


def triggerless(rule):
    w = rule.get("when") or {}
    return not (w.get("keywords") or w.get("tools") or w.get("paths"))


def _glob_hit(pattern, text):
    p = pattern.lower().replace("\\", "/")
    t = str(text or "").lower().replace("\\", "/")
    if "*" in p or "?" in p:
        rx = re.escape(p).replace(r"\*", r"[^\s\"']*").replace(r"\?", ".")
        return re.search(rx, t) is not None
    return p in t


def matches(rule, text="", tool=None):
    """A triggered rule fits when any keyword / path is in the text, or the tool is one of its tools."""
    w = rule.get("when") or {}
    low = str(text or "").lower()
    if tool and tool in (w.get("tools") or []):
        return True
    if any(k.lower() in low for k in w.get("keywords") or []):
        return True
    return any(_glob_hit(p, text) for p in w.get("paths") or [])


def render(rules, lead):
    if not rules:
        return ""
    return lead + "\n" + "\n".join("- %s" % r["do"] for r in rules)


class Experience:
    def __init__(self, cfg, history, complete=None, default_profile=None):
        self.cfg = cfg
        self.history = history
        self.file = cfg.gui_dir("experience.json")
        self.client = GatewayClient(cfg)
        self.complete = complete or self._complete
        self.default_profile = default_profile or (lambda: None)
        self.lock = threading.RLock()
        self.state = self._load()
        self.q = queue.Queue()
        self.busy = None
        self.worker = threading.Thread(target=self._run, daemon=True, name="experience")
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
        st = {"settings": dict(DEFAULTS), "rules": [], "cursors": {}, "log": []}
        if isinstance(doc.get("settings"), dict):
            for k in DEFAULTS:
                if k in doc["settings"]:
                    st["settings"][k] = bool(doc["settings"][k])
        for r in doc.get("rules") or []:
            if isinstance(r, dict) and r.get("id") and r.get("do"):
                st["rules"].append(r)
        if isinstance(doc.get("cursors"), dict):
            st["cursors"] = doc["cursors"]
        if isinstance(doc.get("log"), list):
            st["log"] = doc["log"][-50:]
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
            return dict(self.state["settings"])

    def on(self, key):
        with self.lock:
            return bool(self.state["settings"].get(key))

    def set_settings(self, b):
        with self.lock:
            for k in DEFAULTS:
                if k in b:
                    self.state["settings"][k] = bool(b[k])
            self._save()
        return self.settings()

    def view(self):
        now = time.time()
        with self.lock:
            rules = []
            for r in self.state["rules"]:
                d = dict(r)
                d["stale"] = r.get("status") == "active" and now - (r.get("last_hit") or r.get("created") or now) > STALE_DAYS * 86400
                d["always"] = triggerless(r)
                rules.append(d)
            return {"settings": self.settings(), "rules": rules, "seed": SEED, "busy": self.busy, "queued": self.q.qsize(),
                    "log": list(reversed(self.state["log"][-20:]))}

    def _log(self, **e):
        e["t"] = int(time.time() * 1000)
        with self.lock:
            self.state["log"].append(e)
            self.state["log"] = self.state["log"][-50:]
            self._save()

    # -- what the model gets ------------------------------------------------------------------------------
    def system_text(self, model=None):
        """For initialize.appendSystemPrompt: the seed pack, the family hint, the active rules without triggers."""
        parts = []
        if self.on("seed"):
            parts.append(SEED)
            hint = family_hint(model)
            if hint:
                parts.append(hint)
        with self.lock:
            general = [r for r in self.state["rules"] if r.get("status") == "active" and triggerless(r)]
        used, keep = 0, []
        for r in sorted(general, key=lambda r: -(r.get("hits") or 0)):
            if used + len(r["do"]) > SYSTEM_BUDGET:
                break
            keep.append(r)
            used += len(r["do"])
        if keep:
            parts.append(render(keep, "# Rules learned from this user's corrections (cc-free experience)"))
        return blank_secrets("\n\n".join(parts))

    def matching(self, text="", tool=None, exclude=()):
        """Active triggered rules that fit the text / tool, not already delivered (ids in exclude); counts the hits."""
        out = []
        with self.lock:
            for r in self.state["rules"]:
                if r.get("status") == "active" and not triggerless(r) and r["id"] not in exclude and matches(r, text, tool):
                    r["hits"] = int(r.get("hits") or 0) + 1
                    r["last_hit"] = time.time()
                    out.append(r)
            if out:
                self._save()
        return [dict(r) for r in out[:5]]

    # -- editing in Settings ----------------------------------------------------------------------------------
    def _find(self, rid):
        return next((r for r in self.state["rules"] if r.get("id") == rid), None)

    def update_rule(self, rid, b):
        with self.lock:
            r = self._find(rid)
            if r is None:
                return {"ok": False, "error": "没有这条经验"}
            if b.get("delete"):
                self.state["rules"].remove(r)
            else:
                if b.get("status") in ("active", "off", "candidate"):
                    r["status"] = b["status"]
                    if b["status"] == "active":
                        r["adopted"] = True
                if "do" in b or "when" in b:
                    c = clean_rule({"do": b.get("do", r["do"]), "why": r.get("why", ""), "when": b.get("when", r.get("when"))})
                    if c is None:
                        return {"ok": False, "error": "内容太短或像密钥"}
                    r.update(c)
                r["updated"] = time.time()
            self._save()
        return {"ok": True}

    def add_rule(self, raw, source="user", status="active"):
        c = clean_rule(raw)
        if c is None:
            return None
        now = time.time()
        r = dict(c, id=uuid.uuid4().hex[:10], status=status, count=1, hits=0, source=source, created=now, updated=now,
                 adopted=status == "active")
        with self.lock:
            if len(self.state["rules"]) >= MAX_RULES:
                return None
            self.state["rules"].append(r)
            self._save()
        return r

    def export(self):
        with self.lock:
            return [{k: r.get(k) for k in ("when", "do", "why", "status")} for r in self.state["rules"]]

    def import_rules(self, items):
        n = 0
        for it in (items if isinstance(items, list) else [])[:MAX_RULES]:
            st = it.get("status") if isinstance(it, dict) and it.get("status") in ("active", "off", "candidate") else "candidate"
            if self.add_rule(it, source="import", status=st):
                n += 1
        return {"ok": True, "added": n}

    # -- learning -------------------------------------------------------------------------------------------
    def turn_ended(self, sid, signals):
        """A session's turn ended with signals ({correction, fixed: [..], stopped}); cheap: only queues."""
        if not self.on("learn") or not signals:
            return False
        self.q.put((sid, signals))
        return True

    def _complete(self, profile, system, user, purpose):
        return self.client.call("/_cc/complete", {"profile": profile, "system": system, "user": user, "json": True,
                                                   "thinking": False, "max_tokens": 900, "purpose": purpose}, timeout=120)

    def learn(self, sid, signals):
        prof = self.default_profile()
        if not prof:
            raise GatewayError("no_profile", "没有可用的模型档案")
        path, tree = self.history.tree(sid)
        if not path or tree is None:
            return
        rows = [(u, tree.rows[u].off) for u in tree.path()]
        with self.lock:
            after = self.state["cursors"].get(sid)
            existing = [{"id": r["id"], "do": r["do"]} for r in self.state["rules"] if r.get("status") != "off"][-60:]
        text, last = conversation_since(path, rows, after)
        sig = []
        if signals.get("correction"):
            sig.append("The user corrected the assistant: %s" % signals["correction"][:400])
        for f in signals.get("fixed") or []:
            sig.append("Tool %s failed (%s), then a later call worked: %s" % (f.get("tool"), f.get("error", "")[:300],
                                                                              f.get("input", "")[:300]))
        if signals.get("stopped"):
            sig.append("The user stopped the turn before it finished.")
        user = "Existing rules:\n%s\n\nSignals:\n%s\n\nNew part of the conversation:\n%s" % (
            json.dumps(existing, ensure_ascii=False), "\n".join("- " + s for s in sig), text or "(none)")
        r = self.complete(prof, LEARN_SYSTEM, blank_secrets(user), "experience")
        if not isinstance(r, dict) or not r.get("ok"):
            raise GatewayError("model", "经验模型没回答（%s）" % ((r or {}).get("error") if isinstance(r, dict) else r))
        doc = parse_json(r.get("text")) or {}
        added, repeated = [], []
        now = time.time()
        with self.lock:
            self.state["cursors"][sid] = last
            for raw in (doc.get("rules") if isinstance(doc.get("rules"), list) else [])[:2]:
                same = raw.get("same_as") if isinstance(raw, dict) else None
                old = self._find(same) if same else None
                c = clean_rule(raw)
                if old is None and c is not None:          # the model wrote an existing rule out again
                    old = next((r for r in self.state["rules"] if _norm(r["do"]) == _norm(c["do"])), None)
                if old is not None:
                    old["count"] = int(old.get("count") or 1) + 1
                    old["updated"] = now
                    if old.get("status") == "candidate" and old["count"] >= 2:
                        old["status"] = "active"
                    repeated.append(old["do"])
                    continue
                if c and len(self.state["rules"]) < MAX_RULES:
                    rule = dict(c, id=uuid.uuid4().hex[:10], status="candidate", count=1, hits=0, source="learned",
                                created=now, updated=now, sid=sid[:40])
                    self.state["rules"].append(rule)
                    added.append(rule["do"])
            self._save()
        u = r.get("usage") or {}
        self._log(op="learn", sid=sid[:40], added=added, repeated=repeated, tokens_in=u.get("in"), out=u.get("out"),
                  signals=[k for k in ("correction", "fixed", "stopped") if signals.get(k)])

    def _run(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            sid, signals = job
            with self.lock:
                self.busy = sid
            try:
                time.sleep(getattr(self, "settle", 1.0))
                self.learn(sid, signals)
            except Exception as e:                        # noqa: BLE001 - never take the backend down
                self._log(op="learn", sid=str(sid)[:40], error="%s: %s" % (type(e).__name__, str(e)[:200]))
            finally:
                with self.lock:
                    self.busy = None
                self.q.task_done()

    def wait_idle(self, timeout=30):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.q.unfinished_tasks == 0:
                return True
            time.sleep(0.05)
        return False

    def stop(self):
        self.q.put(None)
