"""回滚：命令执行前先备份它要删除或覆盖的项目文件，事后可以撤销。

The engine's own file checkpoints only cover its Edit / Write tools (PROTOCOL.md 15); what a Bash / PowerShell command
deletes or overwrites is gone for good. policy.py lists those paths (Verdict.backup: only paths inside the project; the
disposable build folders are left out), and right before such a command is allowed to run - by the user or
automatically - the session copies them here:

    <config dir>\\gui\\backups\\<session id>\\<stamp>-<tool id>\\manifest.json
                                                          \\files\\<path relative to the project>

restore() puts every file back as it was and deletes the files the command created (an overwrite target that did not
exist before). It is idempotent: a second restore of the same backup changes nothing. A command whose backup would be
too big is not backed up; in the modes 自动 / 跳过权限确认 it is then asked about instead of run automatically."""
import fnmatch
import json
import ntpath
import os
import re
import shutil
import stat
import threading
import time

MAX_FILES = 3000
MAX_BYTES = 64 * 1024 * 1024
KEEP_DAYS = 7
MAX_TOTAL = 1024 * 1024 * 1024
_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")


class TooBig(Exception):
    pass


def _norm(p):
    return ntpath.normcase(ntpath.normpath(p))


def _native(p):
    """policy.py keeps paths Windows-shaped (backslashes) on every system; on macOS / Linux a rooted one is a POSIX path."""
    if os.sep == "/" and isinstance(p, str) and p.startswith("\\") and not p.startswith("\\\\"):
        return p.replace("\\", "/")
    return p


def _inside(p, base):
    a, b = _norm(p), _norm(base).rstrip("\\")
    return a == b or a.startswith(b + "\\")


def _is_link(p):
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)   # symlink / junction


class BackupStore:
    def __init__(self, base):
        self.base = base
        self.lock = threading.Lock()

    # ---- what to copy ----------------------------------------------------------------------------------------------------
    def _expand(self, project, items):
        """(kind, path, pattern, recursive) -> {absolute path: kind}, only inside the project, links not followed."""
        out = {}
        for kind, path, pattern, rec in items:
            path = _native(path)
            if not path or not _inside(path, project):
                continue
            if pattern:
                first = re.split(r"[\\/]", pattern, 1)[0]
                try:
                    names = os.listdir(path)
                except OSError:
                    continue
                for n in names:
                    full = os.path.join(path, n)
                    if not fnmatch.fnmatchcase(n.lower(), first.lower()):
                        continue
                    if os.path.isdir(full) and not rec and kind == "delete":
                        continue                                  # rm / del without -r / /s leaves folders alone
                    out.setdefault(full, kind)
            else:
                out.setdefault(path, kind)
        return out

    def _walk(self, p):
        """Files (and empty folders) below p, without following links."""
        if _is_link(p) or not os.path.isdir(p):
            yield p, False
            return
        for root, dirs, files in os.walk(p, followlinks=False):
            dirs[:] = [d for d in dirs if not _is_link(os.path.join(root, d))]
            if not dirs and not files:
                yield root, True
            for f in files:
                yield os.path.join(root, f), False

    # ---- take ------------------------------------------------------------------------------------------------------------
    def take(self, sid, tool_id, project, items):
        """Copy what `items` (Verdict.backup) points at. Returns the manifest. Raises TooBig or OSError."""
        targets = self._expand(project, items)
        plan, n, size = [], 0, 0
        for p, kind in sorted(targets.items()):
            if not os.path.lexists(p):
                if kind == "write":
                    plan.append({"rel": os.path.relpath(p, project), "kind": kind, "existed": False, "dir": False})
                continue
            for f, empty_dir in self._walk(p):
                rel = os.path.relpath(f, project)
                if empty_dir:
                    plan.append({"rel": rel, "kind": kind, "existed": True, "dir": True})
                    continue
                try:
                    size += os.lstat(f).st_size
                except OSError:
                    continue
                n += 1
                if n > MAX_FILES or size > MAX_BYTES:
                    raise TooBig("要先备份的文件太多或太大（超过 %d 个或 %d MB）" % (MAX_FILES, MAX_BYTES // 1048576))
                plan.append({"rel": rel, "kind": kind, "existed": True, "dir": False})
        stamp = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
        dest = os.path.join(self.base, _SAFE_ID.sub("_", sid), "%s-%s" % (stamp, _SAFE_ID.sub("_", tool_id or "x")[:60]))
        files = os.path.join(dest, "files")
        os.makedirs(files, exist_ok=True)
        for it in plan:
            if not it["existed"]:
                continue
            src, dst = os.path.join(project, it["rel"]), os.path.join(files, it["rel"])
            if it["dir"]:
                os.makedirs(dst, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
        man = {"version": 1, "sid": sid, "tool_id": tool_id, "project": project, "created": int(time.time() * 1000),
               "files": n, "bytes": size, "items": plan, "restored": None}
        self._write(dest, man)
        return dict(man, dir=dest)

    @staticmethod
    def _write(dest, man):
        tmp = os.path.join(dest, "manifest.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(dest, "manifest.json"))

    # ---- find / restore --------------------------------------------------------------------------------------------------
    def find(self, sid, tool_id):
        d = os.path.join(self.base, _SAFE_ID.sub("_", sid))
        suffix = "-" + _SAFE_ID.sub("_", tool_id or "x")[:60]
        try:
            names = sorted((n for n in os.listdir(d) if n.endswith(suffix)), reverse=True)
        except OSError:
            return None
        for n in names:
            try:
                with open(os.path.join(d, n, "manifest.json"), encoding="utf-8") as f:
                    return dict(json.load(f), dir=os.path.join(d, n))
            except (OSError, ValueError):
                continue
        return None

    def restore(self, sid, tool_id, project):
        """Put the files back. -> {'restored': n, 'removed': n, 'problems': [...], 'already': bool}"""
        with self.lock:
            man = self.find(sid, tool_id)
            if man is None:
                raise KeyError(tool_id)
            if man.get("restored"):
                return dict(man["restored"], already=True)
            if not _inside(man.get("project") or "", project) or not _inside(project, man.get("project") or ""):
                raise KeyError(tool_id)
            files = os.path.join(man["dir"], "files")
            restored, removed, problems = 0, 0, []
            for it in man["items"]:
                target = os.path.normpath(os.path.join(project, it["rel"]))
                if not _inside(target, project):
                    continue
                try:
                    if not it["existed"]:
                        if os.path.isfile(target) and not _is_link(target):
                            os.remove(target)
                            removed += 1
                    elif it["dir"]:
                        os.makedirs(target, exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        if os.path.isdir(target) and not _is_link(target):
                            problems.append("%s：现在那里是一个文件夹" % it["rel"])
                            continue
                        shutil.copy2(os.path.join(files, it["rel"]), target)
                        restored += 1
                except OSError as e:
                    problems.append("%s：%s" % (it["rel"], type(e).__name__))
            res = {"restored": restored, "removed": removed, "problems": problems[:20], "at": int(time.time() * 1000)}
            man["restored"] = res
            dest = man.pop("dir")
            self._write(dest, man)
            return dict(res, already=False)

    # ---- housekeeping ----------------------------------------------------------------------------------------------------
    def prune(self, keep_days=KEEP_DAYS, max_total=MAX_TOTAL, now=None):
        """Delete backups older than keep_days, then the oldest ones while the total is over max_total."""
        now = now or time.time()
        found = []
        try:
            sessions = os.listdir(self.base)
        except OSError:
            return 0
        for s in sessions:
            sd = os.path.join(self.base, s)
            if not os.path.isdir(sd) or _is_link(sd):
                continue
            for n in os.listdir(sd):
                d = os.path.join(sd, n)
                if os.path.isdir(d) and not _is_link(d):
                    size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) for f in fs)
                    found.append((os.path.getmtime(d), size, d))
        found.sort()
        total, gone = sum(x[1] for x in found), 0
        for mtime, size, d in found:
            if now - mtime > keep_days * 86400 or total > max_total:
                shutil.rmtree(d, ignore_errors=True)
                total -= size
                gone += 1
        for s in sessions:
            try:
                os.rmdir(os.path.join(self.base, s))               # only succeeds when empty
            except OSError:
                pass
        return gone
