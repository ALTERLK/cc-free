""""总是允许"的规则和新对话的默认模式。存在 cc-free 自己的目录（<config dir>\\gui\\permissions.json），从不写进项目文件夹，
也不写进 ~/.claude，所以用户原来的 Claude Code / VS Code 看不到这些规则。

    {"version": 1, "default_mode": "default",
     "projects": {"<normcase cwd>": {"cwd": "<cwd as given>", "rules": [{"rule": "Bash(npm test *)", "added": ms, "label": ".."}]}},
     "global": [ ...same entries... ]}

The engine gets them at every launch through --settings (permissions.allow, next to the deny rules for key files;
PROTOCOL.md 16). Writes are atomic (temp file + os.replace) and keep the previous version as permissions.json.bak.
Adding a rule that is already there, or removing one that is not, changes nothing (idempotent: a retried click or a
repeated request has the same result)."""
import json
import ntpath
import os
import re
import shutil
import tempfile
import threading
import time

from .config import MODES

VERSION = 1
MAX_RULES = 500
DEFAULT_MODES = tuple(m for m in MODES if m != "skip")   # 跳过权限确认 is never a default: it is switched on per conversation
_RULE = re.compile(r"^(?:Bash|PowerShell|Read|Edit|Write|WebFetch|Glob|Grep|NotebookEdit|mcp__[\w-]+)(?:\((.{1,2000})\))?$", re.S)


class RuleError(ValueError):
    pass


def key(cwd):
    return ntpath.normcase(ntpath.normpath(cwd))


def rule_string(tool, content=None):
    return "%s(%s)" % (tool, content) if content else tool


def valid_rule(rule):
    """A rule we are willing to store: Tool or Tool(content), one line, no unbalanced parentheses in the content (the
    engine reads 'Tool(content)' back from --settings)."""
    if not isinstance(rule, str) or not rule or "\n" in rule or "\r" in rule:
        return False
    m = _RULE.match(rule)
    if not m:
        return False
    content = m.group(1) or ""
    depth = 0
    for ch in content:
        depth += 1 if ch == "(" else -1 if ch == ")" else 0
        if depth < 0:
            return False
    return depth == 0


class RuleStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._doc, self._stamp = None, None
        self.problem = None

    # ---- file -----------------------------------------------------------------------------------------------------------
    @staticmethod
    def _empty():
        return {"version": VERSION, "default_mode": "default", "projects": {}, "global": []}

    @staticmethod
    def _entries(raw):
        out, seen = [], set()
        for e in raw if isinstance(raw, list) else []:
            if isinstance(e, dict) and valid_rule(e.get("rule")) and e["rule"] not in seen:
                seen.add(e["rule"])
                added = e.get("added")
                out.append({"rule": e["rule"], "added": added if isinstance(added, int) else 0,
                            "label": str(e.get("label") or "")[:300]})
        return out[:MAX_RULES]

    def _clean(self, raw):
        doc = self._empty()
        if not isinstance(raw, dict):
            raise ValueError("not an object")
        if raw.get("default_mode") in DEFAULT_MODES:
            doc["default_mode"] = raw["default_mode"]
        for k, v in (raw.get("projects") or {}).items() if isinstance(raw.get("projects"), dict) else []:
            if isinstance(v, dict) and isinstance(v.get("cwd"), str):
                rules = self._entries(v.get("rules"))
                if rules:
                    doc["projects"][key(v["cwd"])] = {"cwd": v["cwd"], "rules": rules}
        doc["global"] = self._entries(raw.get("global"))
        return doc

    def _load(self):
        try:
            st = os.stat(self.path)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if self._doc is not None and stamp == self._stamp:
            return self._doc
        doc, self.problem = self._empty(), None
        if stamp is not None:
            try:
                with open(self.path, encoding="utf-8-sig") as f:
                    doc = self._clean(json.load(f))
            except (OSError, ValueError) as e:
                self.problem = "权限规则文件读不了（%s），先按没有规则处理；上一版在 permissions.json.bak" % type(e).__name__
        self._doc, self._stamp = doc, stamp
        return doc

    def _save(self, doc):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        if os.path.isfile(self.path) and self.problem is None:
            try:
                shutil.copy2(self.path, self.path + ".bak")
            except OSError:
                pass
        fd, tmp = tempfile.mkstemp(prefix=".permissions-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        st = os.stat(self.path)
        self._doc, self._stamp, self.problem = doc, (st.st_mtime_ns, st.st_size), None

    # ---- queries --------------------------------------------------------------------------------------------------------
    def rules_for(self, cwd):
        """Rule strings for a session in `cwd`: global ones first, then the project's, no duplicates."""
        with self.lock:
            doc = self._load()
            out = [e["rule"] for e in doc["global"]]
            proj = doc["projects"].get(key(cwd)) if cwd else None
            for e in (proj or {}).get("rules", []):
                if e["rule"] not in out:
                    out.append(e["rule"])
            return out

    def default_mode(self):
        with self.lock:
            return self._load()["default_mode"]

    def view(self):
        with self.lock:
            doc = self._load()
            projects = [{"cwd": v["cwd"], "rules": [dict(e) for e in v["rules"]]}
                        for v in sorted(doc["projects"].values(), key=lambda v: v["cwd"].lower())]
            return {"default_mode": doc["default_mode"], "projects": projects,
                    "global": [dict(e) for e in doc["global"]], "problem": self.problem, "file": self.path}

    # ---- changes (idempotent) -------------------------------------------------------------------------------------------
    def add(self, cwd, rule, label=""):
        """Add `rule` for the project `cwd` (None = every project). Returns True if it was new."""
        if not valid_rule(rule):
            raise RuleError("规则格式不对：%r" % (rule,))
        with self.lock:
            doc = json.loads(json.dumps(self._load()))
            if cwd is None:
                bucket = doc["global"]
            else:
                proj = doc["projects"].setdefault(key(cwd), {"cwd": os.path.normpath(cwd), "rules": []})
                bucket = proj["rules"]
            if any(e["rule"] == rule for e in bucket):
                return False
            if len(bucket) >= MAX_RULES:
                raise RuleError("规则太多了（上限 %d 条），先删掉一些" % MAX_RULES)
            bucket.append({"rule": rule, "added": int(time.time() * 1000), "label": str(label or "")[:300]})
            self._save(doc)
            return True

    def remove(self, cwd, rule):
        """Remove `rule` from the project `cwd` (None = the global list). Returns True if it was there."""
        with self.lock:
            doc = json.loads(json.dumps(self._load()))
            if cwd is None:
                before = len(doc["global"])
                doc["global"] = [e for e in doc["global"] if e["rule"] != rule]
                changed = len(doc["global"]) != before
            else:
                proj = doc["projects"].get(key(cwd))
                if proj is None:
                    return False
                before = len(proj["rules"])
                proj["rules"] = [e for e in proj["rules"] if e["rule"] != rule]
                changed = len(proj["rules"]) != before
                if not proj["rules"]:
                    del doc["projects"][key(cwd)]
            if changed:
                self._save(doc)
            return changed

    def set_default_mode(self, mode):
        if mode not in DEFAULT_MODES:
            raise RuleError("新对话的默认模式不能是：%s" % mode)
        with self.lock:
            doc = json.loads(json.dumps(self._load()))
            if doc["default_mode"] != mode:
                doc["default_mode"] = mode
                self._save(doc)
