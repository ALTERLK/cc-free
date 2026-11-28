"""G6: versions of a conversation (edit, retry, switch, 回到这里) and forks, done with the engine's own mechanisms
(PROTOCOL.md section 18).

- Every version of a conversation lives in ONE transcript: its rows form a tree (uuid / parentUuid). On --resume the engine
  loads the branch named by the last *explicit* checkpoint - {"type":"last-prompt","leafUuid":X,"explicit":true} - as long
  as no conversation row follows it (leafUuid null = an empty conversation). cc-free switches branches by appending such a
  line while no engine has the session open, then resuming. That is the engine's own format (its iwn()); nothing else in a
  transcript is ever written by cc-free.
- A fork is a new conversation made by the engine (--fork-session). The engine writes it only with its first message, so
  until then it lives in the engine that made it; ForkStore remembers where each fork came from (for its label).
The tree reader itself is history.read_tree."""
import json
import os
import tempfile
import threading
import time

LAST_PROMPT_MAX = 200            # the engine keeps lastPrompt this short (with an ellipsis)


def checkpoint_line(sid, leaf, last_prompt=None):
    """The engine's explicit checkpoint, as one line of JSON (no newline)."""
    entry = {"type": "last-prompt"}
    if leaf and last_prompt:
        text = " ".join(str(last_prompt).split())
        entry["lastPrompt"] = text if len(text) <= LAST_PROMPT_MAX else text[:LAST_PROMPT_MAX - 1] + "…"
    entry.update(leafUuid=leaf or None, explicit=True, sessionId=sid)
    return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))


def append_checkpoint(path, sid, leaf, last_prompt=None):
    """Append one explicit checkpoint to a transcript (starting a new line if the file does not end with one). Only call
    it while no engine has this session open: a row the engine writes after it would make it count for nothing."""
    line = checkpoint_line(sid, leaf, last_prompt)
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        last = b"\n"
        if size:
            fh.seek(size - 1)
            last = fh.read(1)
    with open(path, "ab") as fh:
        fh.write((("" if last == b"\n" else "\n") + line + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())


class ForkStore:
    """%USERPROFILE%\\.cc-free\\gui\\branches.json: {"version": 1, "forks": {new id: {"from", "at", "title", "t"}}}.
    Only where each fork came from; the versions themselves are in the transcripts."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            return {}
        forks = doc.get("forks") if isinstance(doc, dict) else None
        return {k: v for k, v in forks.items() if isinstance(v, dict)} if isinstance(forks, dict) else {}

    def _write(self, forks):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".branches-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "forks": forks}, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def all(self):
        with self.lock:
            return self._read()

    def get(self, sid):
        return self.all().get(sid)

    def add(self, new, origin, at, title):
        with self.lock:
            forks = self._read()
            forks[new] = {"from": origin, "at": at, "title": title or "", "t": int(time.time() * 1000)}
            self._write(forks)

    def remove(self, ids):
        ids = set(ids)
        with self.lock:
            forks = self._read()
            if not ids & set(forks):
                return 0
            for k in ids:
                forks.pop(k, None)
            self._write(forks)
            return 1

    def prune(self, keep):
        """Forget forks that have neither a transcript nor an open session (a fork that never got its first message)."""
        keep = set(keep)
        with self.lock:
            forks = self._read()
            gone = [k for k in forks if k not in keep]
            if gone:
                for k in gone:
                    forks.pop(k, None)
                self._write(forks)
            return len(gone)
