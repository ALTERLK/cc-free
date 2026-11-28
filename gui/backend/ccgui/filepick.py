"""G10: the "@" file picker - files and folders under a conversation's working folder, matched by what you typed.

The engine reads an "@path" itself before the model runs and honours the key-file deny rules (PROTOCOL.md 23, Q50);
this list still never offers key-like files, and it skips folders nobody wants to mention (.git, node_modules ...).
Links / junctions are not followed. A walk is cached for a few seconds per folder."""
import os
import re
import stat
import threading
import time

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache",
             ".pytest_cache", ".idea", ".vs", ".vscode", ".next", ".nuxt", "dist", "build", "target", "out", ".gradle",
             ".cache", "bower_components", ".terraform", "site-packages", "$RECYCLE.BIN", "System Volume Information"}
SECRET_NAME = re.compile(r"(^|[\\/])(endpoint\.env|\.env(\..*)?|.*\.(env|key|pem|pfx|p12|ppk|kdbx|keystore|jks|token|secrets?)"
                         r"|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|credentials(\.json)?|\.credentials\.json|\.netrc|\.npmrc|\.pypirc)$", re.I)
MAX_ENTRIES = 20000
MAX_DEPTH = 12
CACHE_S = 8.0
REPARSE_POINT = 0x400


def _is_link(entry):
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT) or stat.S_ISLNK(st.st_mode)
    except OSError:
        return True


def walk(root, max_depth=MAX_DEPTH, max_entries=MAX_ENTRIES):
    """[(relative path with '/', is_dir)] under root, breadth first, at most max_entries; (list, truncated)."""
    out, queue, truncated = [], [("", 0)], False
    while queue:
        rel, depth = queue.pop(0)
        try:
            with os.scandir(os.path.join(root, rel) if rel else root) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if _is_link(e):
                continue
            path = (rel + "/" + e.name) if rel else e.name
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if e.name in SKIP_DIRS or e.name.startswith("."):
                    continue
                out.append((path, True))
                if depth + 1 < max_depth:
                    queue.append((path, depth + 1))
            elif not SECRET_NAME.search(e.name):
                out.append((path, False))
            if len(out) >= max_entries:
                return out, True
    return out, truncated


def score(path, q):
    """Lower is better; None when q is not a subsequence of path. Whole-name and name-prefix hits come first."""
    p = path.lower()
    name = p.rsplit("/", 1)[-1]
    if not q:
        return path.count("/") * 10 + len(path) / 1000.0
    if name == q:
        return -3
    if name.startswith(q):
        return -2 + len(name) / 1000.0
    i = p.find(q)
    if i >= 0:
        return (0 if name.find(q) >= 0 else 1) + i / 1000.0 + len(p) / 100000.0
    k, gaps, last = 0, 0, -1
    for j, ch in enumerate(p):
        if k < len(q) and ch == q[k]:
            if last >= 0 and j != last + 1:
                gaps += 1
            last, k = j, k + 1
    if k < len(q):
        return None
    return 2 + gaps / 10.0 + len(p) / 100000.0


class FilePicker:
    def __init__(self):
        self.lock = threading.Lock()
        self.cache = {}                  # root -> (time, entries, truncated)

    def entries(self, root, max_depth=MAX_DEPTH):
        now = time.time()
        key = (root, max_depth)
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < CACHE_S:
                return hit[1], hit[2]
        got, trunc = walk(root, max_depth)
        with self.lock:
            self.cache[key] = (now, got, trunc)
            if len(self.cache) > 16:
                for k in sorted(self.cache, key=lambda k: self.cache[k][0])[:-16]:
                    self.cache.pop(k, None)
        return got, trunc

    def find(self, root, q="", limit=50):
        q = " ".join(str(q or "").split()).lower().replace("\\", "/")[:200]
        entries, trunc = self.entries(root)
        scored = []
        for path, is_dir in entries:
            sc = score(path, q)
            if sc is not None:
                scored.append((sc + (0.5 if is_dir and q else 0), path, is_dir))
        scored.sort(key=lambda x: (x[0], x[1]))
        return {"items": [{"path": p + ("/" if d else ""), "dir": d} for _, p, d in scored[:max(1, min(int(limit), 200))]],
                "truncated": trunc, "root": root}

    def forget(self):
        with self.lock:
            self.cache.clear()

    def locate(self, project, others, name, size=None, mtime=None, is_dir=False):
        """Where on this computer is a file that was dragged into the page? The browser only tells its name, size and
        modification time (ms), so look for exactly that: in the project first, then in `others` (Desktop, Downloads ...,
        searched less deep). A folder is looked for by name, in the project only, and must be the only one of that name.
        -> {"path": "rel/path" (in the project) or "C:\\abs\\path", "where": "project" | the other folder} or {"reason": ...}"""
        name = str(name or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            return {"reason": "bad_name"}
        if SECRET_NAME.search(name):
            return {"reason": "secret"}
        low = name.lower()
        if is_dir:
            if not project:
                return {"reason": "not_found"}
            hits = [p for p, d in self.entries(project)[0] if d and p.rsplit("/", 1)[-1].lower() == low]
            if len(hits) == 1:
                return {"path": hits[0] + "/", "where": "project", "dir": True}
            return {"reason": "ambiguous" if hits else "not_found"}

        def same(full):
            try:
                st = os.stat(full)
            except OSError:
                return False
            if not stat.S_ISREG(st.st_mode) or (size is not None and st.st_size != size):
                return False
            return not mtime or abs(st.st_mtime * 1000.0 - float(mtime)) < 2000.0
        for i, root in enumerate([project] + list(others)):
            if not root or not os.path.isdir(root):
                continue
            ents = self.entries(root, MAX_DEPTH if i == 0 else 4)[0]
            hits = [p for p, d in ents if not d and p.rsplit("/", 1)[-1].lower() == low and same(os.path.join(root, *p.split("/")))]
            if not hits:
                continue
            if len(hits) > 1 and not mtime:          # same name and size, no time to tell them apart
                return {"reason": "ambiguous"}
            hits.sort(key=lambda p: (p.count("/"), p))
            if i == 0:
                return {"path": hits[0], "where": "project"}
            return {"path": os.path.normpath(os.path.join(root, *hits[0].split("/"))), "where": os.path.basename(root)}
        return {"reason": "not_found"}
