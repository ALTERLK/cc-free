"""recall.py - DESIGN 9u 3a: deliver the memory that matters to this message, instead of waiting for the model to look.

"Delivery, Not Storage" (arXiv 2607.20972): models almost never open their memory files on their own; memory the harness
puts in front of them is used every time. So on every message (the UserPromptSubmit hook, hooks.py) the backend picks the
few notes that fit it - from the project's memory folder and the user-level one - and adds their full text to the turn.

No model call: words (ASCII, 3+ letters), Chinese character pairs and file names of the message against each note's name,
description and body; a note's own description counts double. Each note is delivered at most once per conversation (the
engine keeps an added context in the conversation for good); after a compaction everything may come again. Budget: about
BUDGET characters per message.
"""
import math
import os
import re

from .memory import Folder, blank_secrets

BUDGET = 4500
MAX_NOTES = 5
MIN_SCORE = 2.0
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_+#.-]{2,}")
_CJK = re.compile(r"[一-鿿]+")
_FILE = re.compile(r"[\w.-]+\.[A-Za-z0-9]{1,6}\b")
STOP = frozenset("""the and for with that this from have what your you are was were not but can will just into about
then than them they their there here when where which while would could should also only some more most very
please thanks make sure need want like use using used does did done get got let help how why who all any each
一下 一个 这个 那个 我们 你们 他们 可以 什么 怎么 为什么 现在 还是 就是 不是 没有 已经 然后 如果 因为 所以 但是 这样 那样
帮我 给我 看看 一点 一些 时候 东西 问题 需要 应该 能不能 是不是 好的 继续""".split())


def terms(text):
    """-> {term: weight}. ASCII words lower-cased, Chinese as overlapping character pairs, file names whole."""
    t = str(text or "")
    out = {}
    for w in _WORD.findall(t):
        w = w.lower().strip(".-")
        if len(w) >= 3 and w not in STOP:
            out[w] = 1.0
    for run in _CJK.findall(t):
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in STOP:
                out[bg] = 1.0
    for f in _FILE.findall(t):
        out["file:" + f.lower()] = 3.0
    return out


def score(q, note):
    """Overlap of the message's terms with a note; the description and name count double; long notes do not win by size."""
    if not q:
        return 0.0
    head = terms("%s %s" % (note.get("name", "").replace("-", " "), note.get("description", "")))
    body = terms(note.get("body", ""))
    s = 0.0
    for k, w in q.items():
        if k in head:
            s += 2 * w
        elif k in body:
            s += w
    return s / math.sqrt(max(1.0, (len(head) + len(body)) / 40.0))


def memory_dir_of(transcript_path):
    """The engine's auto-memory folder for a conversation: <config>\\projects\\<project>\\memory (next to its transcript)."""
    if not transcript_path:
        return None
    return os.path.join(os.path.dirname(os.path.abspath(transcript_path)), "memory")


def pick(prompt, folders, delivered=(), first=False, budget=BUDGET):
    """folders: [(label, path)]. -> [note dict + label + score], best first, within the budget, none already delivered.
    first: the conversation's first message - the user's own preferences (types user / feedback of the user-level folder)
    come along even without a matching word."""
    q = terms(prompt)
    cands = []
    for label, path in folders:
        if not path or not os.path.isdir(path):
            continue
        for n in Folder(path).notes():
            key = "%s:%s" % (label, n["file"])
            if key in delivered:
                continue
            s = score(q, n)
            if first and label == "user" and n.get("type") in ("user", "feedback"):
                s = max(s, MIN_SCORE + 0.5)
            if s >= MIN_SCORE:
                cands.append(dict(n, label=label, key=key, score=round(s, 2)))
    cands.sort(key=lambda n: -n["score"])
    out, used = [], 0
    for n in cands:
        size = len(n["body"]) + len(n.get("description", "")) + 60
        if used + size > budget and out:
            continue
        out.append(n)
        used += size
        if len(out) >= MAX_NOTES:
            break
    return out


def render(notes):
    if not notes:
        return ""
    parts = ["cc-free memory: notes from earlier conversations that look relevant to this message (from the memory folder; "
             "use them if they apply, ignore them if not, and do not mention this delivery to the user):"]
    for n in notes:
        where = "about the user" if n["label"] == "user" else "this project"
        parts.append("- [%s, %s] %s\n%s" % (n["name"], where, n.get("description") or "", n["body"].strip()[:2500]))
    return blank_secrets("\n\n".join(parts))
