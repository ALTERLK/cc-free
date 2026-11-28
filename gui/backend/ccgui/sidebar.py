"""G10: the names you give conversations and the ones you pin, kept in cc-free's own file
%USERPROFILE%\\.cc-free\\gui\\sidebar.json: {"version": 1, "titles": {id: name}, "pinned": {id: epoch ms},
"windows": {id: auto-compact window in tokens}} (chosen in the context panel; none = the model's own).

The engine's transcripts are never written for this (its own /rename line is still read by history.py; a name set here
wins over it). Deleting a conversation forgets both."""
import json
import os
import tempfile
import threading
import time

MAX_TITLE = 100
MIN_WINDOW, MAX_WINDOW = 100000, 10000000


def clean_title(name):
    """One line, at most MAX_TITLE characters; '' means "no name of my own"."""
    if not isinstance(name, str):
        return ""
    return " ".join(name.split())[:MAX_TITLE]


class SidebarStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        """-> [titles, pinned, windows]"""
        try:
            with open(self.path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            doc = {}
        if not isinstance(doc, dict):
            doc = {}

        def part(k):
            return doc.get(k) if isinstance(doc.get(k), dict) else {}
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        return [{k: v for k, v in part("titles").items() if isinstance(k, str) and isinstance(v, str) and v},
                {k: v for k, v in part("pinned").items() if isinstance(k, str) and num(v)},
                {k: int(v) for k, v in part("windows").items() if isinstance(k, str) and num(v) and MIN_WINDOW <= v <= MAX_WINDOW}]

    def _write(self, maps):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sidebar-", suffix=".tmp", dir=d)
        doc = {"version": 1, "titles": maps[0], "pinned": maps[1]}
        if maps[2]:
            doc["windows"] = maps[2]
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def all(self):
        """(titles, pinned)."""
        with self.lock:
            return tuple(self._read()[:2])

    def title(self, sid):
        return self.all()[0].get(sid)

    def pinned(self, sid):
        return sid in self.all()[1]

    def window(self, sid):
        """The auto-compact window chosen for conversation sid, or None (the model's own)."""
        with self.lock:
            return self._read()[2].get(sid)

    def set_window(self, sid, n):
        """n: tokens (MIN_WINDOW..MAX_WINDOW) or None to forget it."""
        with self.lock:
            maps = self._read()
            if n is None:
                if sid not in maps[2]:
                    return
                maps[2].pop(sid)
            else:
                maps[2][sid] = int(n)
            self._write(maps)

    def set(self, sid, title=None, pinned=None):
        """title: a name ('' or None-with-key forgets it); pinned: True / False. Returns {"title", "pinned"} after."""
        with self.lock:
            maps = self._read()
            titles, pins = maps[0], maps[1]
            if title is not None:
                t = clean_title(title)
                if t:
                    titles[sid] = t
                else:
                    titles.pop(sid, None)
            if pinned is not None:
                if pinned:
                    pins.setdefault(sid, int(time.time() * 1000))
                else:
                    pins.pop(sid, None)
            self._write(maps)
            return {"title": titles.get(sid), "pinned": sid in pins}

    def remove(self, ids):
        ids = set(ids)
        with self.lock:
            maps = self._read()
            if not any(ids & set(m) for m in maps):
                return 0
            for k in ids:
                for m in maps:
                    m.pop(k, None)
            self._write(maps)
            return 1

    def prune(self, keep):
        """Forget conversations that have neither a transcript nor an open session."""
        keep = set(keep)
        with self.lock:
            maps = self._read()
            gone = [k for k in set().union(*maps) if k not in keep]
            if gone:
                for k in gone:
                    for m in maps:
                        m.pop(k, None)
                self._write(maps)
            return len(gone)
