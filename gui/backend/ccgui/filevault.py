"""G6: keeps every version of the engine's file backups, so 恢复文件 stays right after a conversation got versions.

The engine (2.1.328) keeps a session's file backups in <config dir>\\file-history\\<session>\\<hash>@v<N> and numbers them
from what the branch it loaded knows. After 编辑 / 重试 / 切换版本 / 回到这里 it loads another branch and may start again
at a number an other branch already used - and overwrites that backup with different content (PROTOCOL.md 18, found by
e2e_offline test 8f). 恢复文件 on the other branch would then quietly put back the wrong content.

So cc-free copies each backup version it sees into <config dir>\\gui\\file-vault\\<session>\\, notes which of your
messages' turn wrote it, and - whenever an engine is about to load a branch (a resume, --rewind-files) - puts back the
versions that branch's own turns wrote. The engine itself is not changed; it only ever finds the backups its branch made.
A backup is put back with its original modification time: the engine treats a file that is older than its backup and of
the same size as unchanged, and would skip it (its rewind, 2.1.328).
Everything here is best effort: an error never stops a conversation (the engine then behaves as it would without cc-free)."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time

SID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
NAME_RE = re.compile(r"^[0-9A-Za-z._-]{1,120}@v\d{1,9}$")        # the engine's backup names: <hash>@v<N>
INDEX = "index.json"


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _stat(path):
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def prompts_on(tree, leaf=None):
    """uuids of your messages on the branch ending at `leaf` (None: the current one), oldest first."""
    if tree is None:
        return []
    p = tree.path(leaf) if leaf is not None else tree.path()
    return [u for u in p if tree.rows[u].kind == "prompt"]


class FileVault:
    def __init__(self, config_home, root):
        self.backups = os.path.join(config_home, "file-history")
        self.root = root
        self.lock = threading.Lock()

    # -- storage --------------------------------------------------------------------------------------------
    def _src(self, sid):
        return os.path.join(self.backups, sid)

    def _dir(self, sid):
        return os.path.join(self.root, sid)

    def _load(self, sid):
        try:
            with open(os.path.join(self._dir(sid), INDEX), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) and isinstance(d.get("names"), dict) else {"names": {}}
        except (OSError, ValueError):
            return {"names": {}}

    def _save(self, sid, idx):
        d = self._dir(sid)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=d)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.replace(tmp, os.path.join(d, INDEX))

    def _copy(self, sid, name, sha):
        return os.path.join(self._dir(sid), "%s~%s" % (name, sha[:20]))

    # -- the two operations ---------------------------------------------------------------------------------
    def capture(self, sid, turn):
        """Copy the backups that appeared or changed since the last look; `turn` = the uuid of your message whose turn
        wrote them (the last one on the branch the engine has loaded). -> how many versions were noted."""
        if not turn or not SID_RE.match(str(sid or "")):
            return 0
        src = self._src(sid)
        try:
            names = [n for n in os.listdir(src) if NAME_RE.match(n)]
        except OSError:
            return 0
        n = 0
        with self.lock:
            idx = self._load(sid)
            for name in names:
                p = os.path.join(src, name)
                try:
                    if not os.path.isfile(p) or os.path.islink(p):
                        continue
                    sig = _stat(p)
                    ent = idx["names"].setdefault(name, {"sig": None, "vers": []})
                    if ent["sig"] == sig:
                        continue                                    # untouched since the last look
                    sha = _sha(p)
                    dst = self._copy(sid, name, sha)
                    if not os.path.exists(dst):
                        os.makedirs(self._dir(sid), exist_ok=True)
                        shutil.copyfile(p, dst)
                    if not ent["vers"] or ent["vers"][-1]["sha"] != sha or ent["vers"][-1]["turn"] != turn:
                        ent["vers"].append({"sha": sha, "turn": turn, "t": int(time.time() * 1000), "m": sig[1]})
                        n += 1
                    ent["sig"] = sig
                except OSError:
                    continue
            if n or names:
                try:
                    self._save(sid, idx)
                except OSError:
                    return 0
        return n

    def restore(self, sid, turns):
        """Before an engine loads a branch (no engine has the session open): each backup that one of the branch's turns
        (`turns`: uuids of your messages on it, oldest first) wrote gets back the content that turn wrote. Backups only
        other branches wrote stay as they are (this branch never names them). -> how many were put back."""
        if not SID_RE.match(str(sid or "")) or not turns:
            return 0
        order = {u: i for i, u in enumerate(turns)}
        n = 0
        with self.lock:
            idx = self._load(sid)
            if not idx["names"]:
                return 0
            for name, ent in idx["names"].items():
                if not NAME_RE.match(name):
                    continue
                mine = [v for v in ent.get("vers") or [] if v.get("turn") in order]
                if not mine:
                    continue
                best = max(mine, key=lambda v: (order[v["turn"]], v.get("t") or 0))
                dst = os.path.join(self._src(sid), name)
                try:
                    if os.path.isfile(dst) and _sha(dst) == best["sha"]:
                        if best.get("m") and _stat(dst)[1] != best["m"]:
                            os.utime(dst, ns=(best["m"], best["m"]))
                            ent["sig"] = _stat(dst)
                        continue
                    copy = self._copy(sid, name, best["sha"])
                    if not os.path.isfile(copy):
                        continue
                    os.makedirs(self._src(sid), exist_ok=True)
                    fd, tmp = tempfile.mkstemp(prefix=".restore-", dir=self._src(sid))
                    os.close(fd)
                    shutil.copyfile(copy, tmp)
                    if best.get("m"):
                        os.utime(tmp, ns=(best["m"], best["m"]))     # as old as the engine made it (see the top)
                    os.replace(tmp, dst)
                    ent["sig"] = _stat(dst)                         # put back by us: not a new version
                    n += 1
                except OSError:
                    continue
            if n:
                try:
                    self._save(sid, idx)
                except OSError:
                    pass
        return n

    # -- housekeeping ---------------------------------------------------------------------------------------
    def remove(self, sids):
        """The conversations were deleted: their copies go too."""
        for sid in sids:
            if SID_RE.match(str(sid or "")):
                shutil.rmtree(self._dir(sid), ignore_errors=True)

    def prune(self, keep):
        """Drop the copies of conversations that no longer exist (`keep`: the ids that do)."""
        keep = {str(k).lower() for k in keep}
        try:
            names = os.listdir(self.root)
        except OSError:
            return
        self.remove([n for n in names if SID_RE.match(n) and n.lower() not in keep])
