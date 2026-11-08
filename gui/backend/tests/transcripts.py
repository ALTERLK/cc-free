"""Builds transcript files the way the engine writes them (PROTOCOL.md section 11), for the history tests.

Every conversation line starts with "parentUuid" (the history reader relies on that, like it does for the real files); the
bookkeeping lines (queue-operation, last-prompt, api-request-blob, ...) start with "type"."""
import calendar
import json
import os
import time
import uuid


def project_folder(cwd):
    return "".join("-" if c in ":\\/ " else c for c in cwd)


class Transcript:
    def __init__(self, home, sid=None, cwd=r"E:\cc-free\work\demo", folder=None, model="m1", start="2026-11-19T09:00:00.000Z", step=2):
        self.home, self.cwd, self.model = home, cwd, model
        self.sid = sid or str(uuid.uuid4())
        self.folder = folder or project_folder(cwd)
        self.lines, self.last, self.n = [], None, 0
        y, mo, d, h, mi, s = int(start[:4]), int(start[5:7]), int(start[8:10]), int(start[11:13]), int(start[14:16]), int(start[17:19])
        self.t = calendar.timegm((y, mo, d, h, mi, s))
        self.step = step

    # -- plumbing --------------------------------------------------------------------------------------------
    def _stamp(self):
        self.t += self.step
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self.t)) + ".%03dZ" % 250

    def _line(self, typ, **kw):
        self.n += 1
        d = {"parentUuid": self.last, "isSidechain": False}
        d.update(kw.pop("first", {}))
        d.update(type=typ, **kw)
        d.update(uuid=str(uuid.uuid4()), timestamp=self._stamp(), userType="external", entrypoint="sdk-cli", cwd=self.cwd,
                 sessionId=self.sid, version="2.1.328", gitBranch="HEAD")
        self.last = d["uuid"]
        self.lines.append(json.dumps(d, ensure_ascii=False, separators=(",", ":")))       # compact, like the engine writes it
        return d

    def raw(self, text):
        self.lines.append(text)
        return self

    # -- bookkeeping lines the reader must skip ---------------------------------------------------------------
    def bookkeeping(self):
        self.raw('{"type":"queue-operation","operation":"enqueue","timestamp":"2026-11-19T09:00:00.000Z","sessionId":"%s"}' % self.sid)
        self.raw('{"type":"atis-latch","atis":"","sessionId":"%s"}' % self.sid)
        self.raw('{"type":"api-request-blob","sessionId":"%s","blob":"%s' % (self.sid, "x" * 3000))          # truncated JSON on purpose
        self.raw('{"type":"last-prompt","lastPrompt":"whatever","leafUuid":"x","sessionId":"%s"}' % self.sid)
        return self

    def title(self, kind, text):
        key = {"custom-title": "customTitle", "ai-title": "aiTitle"}[kind]
        return self.raw(json.dumps({"type": kind, key: text, "sessionId": self.sid}, ensure_ascii=False, separators=(",", ":")))

    # -- conversation lines ----------------------------------------------------------------------------------
    def prompt(self, text, as_list=False, **extra):
        content = [{"type": "text", "text": text}] if as_list else text
        self._line("user", message={"role": "user", "content": content}, permissionMode="default", promptSource="sdk", **extra)
        return self

    def attachment(self, kind="prompt_snapshot"):
        self._line("attachment", attachment={"type": kind})
        return self

    def meta_prompt(self, text):
        self._line("user", message={"role": "user", "content": text}, isMeta=True)
        return self

    def compact_summary(self, text="This session is being continued from a previous conversation..."):
        self._line("user", message={"role": "user", "content": text}, isCompactSummary=True)
        return self

    def interrupt(self, for_tool=False):
        text = "[Request interrupted by user for tool use]" if for_tool else "[Request interrupted by user]"
        self._line("user", message={"role": "user", "content": [{"type": "text", "text": text}]})
        return self

    def say(self, text, mid=None):
        self._assistant([{"type": "text", "text": text}], mid)
        return self

    def think(self, text, mid=None):
        self._assistant([{"type": "thinking", "thinking": text, "signature": "sig"}], mid)
        return self

    def call(self, name, inp, tid=None, mid=None):
        tid = tid or "toolu_" + uuid.uuid4().hex[:12]
        self._assistant([{"type": "tool_use", "id": tid, "name": name, "input": inp}], mid)
        return tid

    def _assistant(self, content, mid=None):
        self._line("assistant", message={"id": mid or "msg_" + uuid.uuid4().hex[:12], "type": "message", "role": "assistant",
                                         "model": self.model, "content": content, "stop_reason": "end_turn"},
                   requestedModel=self.model)

    def result(self, tid, tur, text="", error=False, decision="accept"):
        block = {"tool_use_id": tid, "type": "tool_result", "content": text}
        if error:
            block["is_error"] = True
        pd = {"decision": decision, "source": "user_reject" if decision == "reject" else "config"}
        self._line("user", message={"role": "user", "content": [block]}, toolUseResult=tur, permissionDecision=pd,
                   sourceToolAssistantUUID=self.last)
        return self

    def api_error(self, text):
        self._line("assistant", message={"id": "msg_err", "type": "message", "role": "assistant", "model": "<synthetic>",
                                         "content": [{"type": "text", "text": text}], "stop_reason": "stop_sequence"},
                   isApiErrorMessage=True)
        return self

    def sidechain(self, text):
        """A sub-agent's line: it hangs off the conversation, but the conversation does not continue from it."""
        keep = self.last
        self._line("user", first={"isSidechain": True}, message={"role": "user", "content": text})
        self.last = keep
        return self

    # -- branches (G6): the engine's tree of rows and its checkpoints -------------------------------------------
    def at(self, uuid_):
        """The next line hangs below this row (None: a new root) - how an edit / retry / 回到这里 continues."""
        self.last = uuid_
        return self

    def mark(self):
        """uuid of the last conversation line written."""
        return self.last

    def checkpoint(self, leaf, explicit=True, last_prompt="x"):
        d = {"type": "last-prompt"}
        if leaf and last_prompt:
            d["lastPrompt"] = last_prompt
        d.update(leafUuid=leaf, sessionId=self.sid)
        if explicit:
            d["explicit"] = True
        return self.raw(json.dumps(d, ensure_ascii=False, separators=(",", ":")))

    def snapshot(self, message_id):
        """A file-history snapshot for a message (the files can be put back to before it)."""
        return self.raw(json.dumps({"type": "file-history-snapshot", "messageId": message_id, "snapshot": {
            "messageId": message_id, "trackedFileBackups": {}, "timestamp": "2026-11-19T09:00:00.000Z"}, "isSnapshotUpdate": False},
            separators=(",", ":")))

    # -- output ----------------------------------------------------------------------------------------------
    @property
    def path(self):
        return os.path.join(self.home, "projects", self.folder, self.sid + ".jsonl")

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(self.lines) + "\n")
        return self

    def sidecars(self):
        """Create the extra per-session folders the engine keeps (and the up-arrow prompt list); -> their paths."""
        out = []
        for rel in (("projects", self.folder, self.sid, "tool-results"), ("session-env", self.sid), ("file-history", self.sid)):
            d = os.path.join(self.home, *rel)
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "x.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            out.append(os.path.join(self.home, *rel[:3] if rel[0] == "projects" else rel[:2]))
        return out


def simple(home, text="你好 hello", answer="hi there", sid=None, cwd=r"E:\cc-free\work\demo", **kw):
    """One finished turn."""
    return Transcript(home, sid=sid, cwd=cwd, **kw).prompt(text).say(answer).save()
