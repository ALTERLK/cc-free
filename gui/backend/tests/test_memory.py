"""The memory helper (ccgui/memory.py): notes in the engine's format, the index, what is sent, secrets, backups / undo,
consolidation, the turn hook on a mock engine and the /api/memory routes. A fake model - no gateway, no cost."""
import json
import os
import shutil
import tempfile
import time
import unittest
import uuid

from support import RUN, Collector, Env, ServerEnv, is_
from ccgui import memory as M


class FakeModel:
    """Stands in for /_cc/complete: answers from a list (the last one repeats); records what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers) or [{"save": []}]
        self.calls = []

    def __call__(self, profile, system, user, purpose):
        self.calls.append({"profile": profile, "system": system, "user": user, "purpose": purpose})
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, dict) and "ok" in a:
            return a
        return {"ok": True, "text": a if isinstance(a, str) else json.dumps(a, ensure_ascii=False), "usage": {"in": 100, "out": 20}}


def note(name, body="b", typ="feedback", title=None, desc="d"):
    return {"name": name, "title": title or name, "description": desc, "type": typ, "body": body}


def write_transcript(path, turns):
    """turns: [(user text, assistant text)] -> a transcript like the engine's (uuid chain). -> list of uuids."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ids, parent = [], None
    with open(path, "a", encoding="utf-8") as f:
        for i, (u, a) in enumerate(turns):
            for typ, content in (("user", u), ("assistant", [{"type": "text", "text": a}])):
                uid = str(uuid.uuid4())
                f.write(json.dumps({"parentUuid": parent, "type": typ, "uuid": uid, "sessionId": "s",
                                    "message": {"role": typ, "content": content}}, ensure_ascii=False) + "\n")
                ids.append(uid)
                parent = uid
    return ids


class Notes(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="mem-", dir=RUN)
        self.f = M.Folder(os.path.join(self.dir, "memory"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_write_uses_the_engines_format_and_index(self):
        files = self.f.write([note("python-indent", "4 个空格", title="Python 缩进", desc="缩进: 4 空格")])
        self.assertEqual(files, ["python-indent.md"])
        n = self.f.notes()[0]
        self.assertEqual((n["name"], n["type"], n["body"]), ("python-indent", "feedback", "4 个空格"))
        self.assertEqual(n["description"], "缩进: 4 空格")                  # a colon in the description survives (quoted)
        self.assertEqual(self.f.index_lines(), ["- [Python 缩进](python-indent.md) — 缩进: 4 空格"])

    def test_reindex_keeps_lines_written_by_the_engines_model(self):
        os.makedirs(self.f.path)
        with open(os.path.join(self.f.path, "theirs.md"), "w", encoding="utf-8") as fh:
            fh.write("---\nname: theirs\ndescription: x\nmetadata:\n  type: user\n---\n\nbody\n")
        with open(os.path.join(self.f.path, "MEMORY.md"), "w", encoding="utf-8") as fh:
            fh.write("# Index\n- [Their own title](theirs.md) — kept as written\n- [Gone](gone.md) — file deleted\n")
        self.f.write([note("mine")])
        self.assertEqual(self.f.index_lines(), ["# Index", "- [Their own title](theirs.md) — kept as written", "- [mine](mine.md) — d"])

    def test_update_by_name_replaces_the_same_file(self):
        self.f.write([note("a", "old")])
        self.f.write([note("a", "new")])
        self.assertEqual([(n["file"], n["body"]) for n in self.f.notes()], [("a.md", "new")])
        self.assertEqual(len(self.f.index_lines()), 1)

    def test_delete_and_delete_file(self):
        self.f.write([note("a"), note("b"), note("c")])
        self.assertEqual(self.f.delete(["a", "nope"]), ["a.md"])
        self.assertTrue(self.f.delete_file("b.md"))
        self.assertFalse(self.f.delete_file("MEMORY.md"))
        self.assertFalse(self.f.delete_file("..\\..\\x.md"))
        self.assertEqual([n["file"] for n in self.f.notes()], ["c.md"])
        self.assertEqual(self.f.index_lines(), ["- [c](c.md) — d"])


class Cleaning(unittest.TestCase):
    def test_items_are_validated(self):
        items, refused = M.clean_items([
            note("Python Indent!", typ="FEEDBACK"),
            note("x", typ="weird"),
            {"name": "k", "type": "user", "body": "my key is sk-" + "a" * 30},
            {"name": "", "body": ""}, "not a dict", note("memory"),
        ])
        self.assertEqual([(i["name"], i["type"]) for i in items], [("python-indent", "feedback"), ("x", "project")])
        self.assertEqual(refused, 1)

    def test_at_most_n(self):
        items, _ = M.clean_items([note("n%d" % i) for i in range(10)])
        self.assertEqual(len(items), M.MAX_ITEMS)

    def test_parse_json(self):
        self.assertEqual(M.parse_json('```json\n{"save": []}\n```'), {"save": []})
        self.assertEqual(M.parse_json('好的：{"save": [1]} 完'), {"save": [1]})
        self.assertIsNone(M.parse_json("no json"))
        self.assertIsNone(M.parse_json("[1, 2]"))

    def test_secrets_are_blanked(self):
        t = M.blank_secrets("key ghp_" + "x" * 36 + " and -----BEGIN RSA PRIVATE KEY-----")
        self.assertNotIn("ghp_", t)
        self.assertNotIn("BEGIN", t)


class Service(unittest.TestCase):
    """MemoryService with a fake history (a transcript file) and a fake model."""

    def setUp(self):
        self.env = Env()
        self.home = self.env.home
        self.sid = "11111111-2222-4333-8444-555555555555"
        self.proj = os.path.join(self.home, "projects", "E--work")
        self.tpath = os.path.join(self.proj, self.sid + ".jsonl")
        self.memdir = os.path.join(self.proj, "memory")
        self.svc = None

    def tearDown(self):
        if self.svc:
            self.svc.stop()
        self.env.close()

    def make(self, model):
        self.svc = M.MemoryService(self.env.cfg, self.env.manager.history, complete=model, default_profile=lambda: "normal")
        self.svc.settle = 0
        self.notes = []
        self.svc.notify = lambda sid, text: self.notes.append((sid, text))
        return self.svc

    def run_turn(self):
        self.assertTrue(self.svc.turn_ended(self.sid, self.memdir + "\\"))
        self.assertTrue(self.svc.wait_idle())

    def test_extract_saves_notes_and_moves_the_cursor(self):
        write_transcript(self.tpath, [("我的项目代号叫蓝鲸，部署只用 Docker。起个镜像名", "bluewhale/main")])
        model = FakeModel({"save": [note("project-codename", "代号蓝鲸，只用 Docker 部署", typ="project", title="项目代号蓝鲸")]},
                          {"save": []})
        self.make(model)
        self.run_turn()
        self.assertEqual(len(model.calls), 1)
        c = model.calls[0]
        self.assertEqual((c["profile"], c["purpose"]), ("normal", "extract"))
        self.assertIn("USER: 我的项目代号叫蓝鲸", c["user"])
        self.assertIn("ASSISTANT: bluewhale/main", c["user"])
        self.assertIn("(empty)", c["user"])
        f = M.Folder(self.memdir)
        self.assertEqual([n["name"] for n in f.notes()], ["project-codename"])
        self.assertEqual(self.notes, [(self.sid, "已记住：项目代号蓝鲸（设置 → 记忆 里可以查看、撤销）")])
        log = self.svc.status()["log"][0]
        self.assertEqual((log["op"], log["files"], log["tokens_in"]), ("extract", ["project-codename.md"], 100))
        # nothing new in the conversation: the model is not asked again
        self.run_turn()
        self.assertEqual(len(model.calls), 1)
        # a new turn: only that part is sent, with the existing memory
        write_transcript(self.tpath, [("再见", "好的")])
        with open(self.tpath, encoding="utf-8") as fh:              # chain the new rows to the old ones
            rows = [json.loads(x) for x in fh]
        rows[2]["parentUuid"] = rows[1]["uuid"]
        with open(self.tpath, "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        self.run_turn()
        self.assertEqual(len(model.calls), 2)
        self.assertNotIn("蓝鲸，部署", model.calls[1]["user"].split("New part of the conversation:")[1])
        self.assertIn("USER: 再见", model.calls[1]["user"])
        self.assertIn("project-codename", model.calls[1]["user"])     # the existing memory goes with it

    def test_secrets_never_reach_the_model_or_the_disk(self):
        write_transcript(self.tpath, [("我的 key 是 sk-" + "z" * 40 + "，记住我喜欢 tab", "好")])
        model = FakeModel({"save": [{"name": "key", "type": "user", "body": "key sk-" + "z" * 40}, note("tabs", "喜欢 tab")]})
        self.make(model)
        self.run_turn()
        self.assertNotIn("sk-" + "z" * 40, model.calls[0]["user"])
        f = M.Folder(self.memdir)
        self.assertEqual([n["name"] for n in f.notes()], ["tabs"])
        self.assertEqual(self.svc.status()["log"][0]["refused"], 1)

    def test_disabled_incognito_and_foreign_folders_do_nothing(self):
        model = FakeModel()
        self.make(model)
        self.assertFalse(self.svc.turn_ended(self.sid, r"C:\Windows\memory"))
        self.assertFalse(self.svc.turn_ended(self.sid, os.path.join(self.home, "projects", "x", "notes")))
        self.assertFalse(self.svc.turn_ended(self.sid, os.path.join(self.home, "projects", "x", "y", "memory")))
        self.svc.set_settings({"enabled": False})
        self.assertFalse(self.svc.turn_ended(self.sid, self.memdir))
        self.assertEqual(model.calls, [])

    def test_bad_answers_and_model_errors_are_logged_not_raised(self):
        write_transcript(self.tpath, [("hi", "hello")])
        self.make(FakeModel("not json at all"))
        self.run_turn()
        self.assertTrue(self.svc.status()["log"][0]["bad_answer"])
        self.svc.state["cursors"].clear()
        self.svc.complete = FakeModel({"ok": False, "status": 401, "error": "no key"})
        self.run_turn()
        self.assertIn("no key", self.svc.status()["log"][0]["error"])
        self.assertEqual(M.Folder(self.memdir).notes(), [])

    def test_undo_puts_the_folder_back(self):
        write_transcript(self.tpath, [("记住 A", "好")])
        self.make(FakeModel({"save": [note("a", "A")]}))
        f = M.Folder(self.memdir)
        f.write([note("old", "existing")])
        self.run_turn()
        self.assertEqual(sorted(n["name"] for n in f.notes()), ["a", "old"])
        bk = self.svc.status()["log"][0]["backup"]
        self.assertTrue(self.svc.undo(bk)["ok"])
        self.assertEqual([n["name"] for n in f.notes()], ["old"])
        self.assertEqual(f.index_lines(), ["- [old](old.md) — d"])
        self.assertFalse(self.svc.undo("../../x")["ok"])
        # the undo made its own backup, and its log line points at that one: undoing it brings "a" back
        u = self.svc.status()["log"][0]
        self.assertEqual((u["op"], u["restored"]), ("undo", bk))
        self.assertNotEqual(u["backup"], bk)
        self.assertTrue(self.svc.undo(u["backup"])["ok"])
        self.assertEqual(sorted(n["name"] for n in f.notes()), ["a", "old"])

    def test_consolidate_merges_and_deletes_with_a_backup(self):
        f = M.Folder(self.memdir)
        f.write([note("indent-4", "4 空格"), note("indent-four", "四个空格"), note("old-task", "上周的任务")])
        model = FakeModel({"update": [note("indent-4", "Python 用 4 空格缩进")], "delete": ["indent-four", "old-task"]})
        self.make(model)
        self.assertTrue(self.svc.consolidate_now(self.memdir)["ok"])
        self.assertTrue(self.svc.wait_idle())
        self.assertEqual(model.calls[0]["purpose"], "consolidate")
        self.assertEqual([(n["name"], n["body"]) for n in f.notes()], [("indent-4", "Python 用 4 空格缩进")])
        log = self.svc.status()["log"][0]
        self.assertEqual(sorted(log["deleted"]), ["indent-four.md", "old-task.md"])
        self.assertTrue(self.svc.undo(log["backup"])["ok"])
        self.assertEqual(len(f.notes()), 3)

    def test_consolidate_refuses_to_wipe_the_memory(self):
        f = M.Folder(self.memdir)
        f.write([note("n%d" % i) for i in range(8)])
        self.make(FakeModel({"update": [], "delete": ["n%d" % i for i in range(8)]}))
        self.svc.consolidate_now(self.memdir)
        self.assertTrue(self.svc.wait_idle())
        self.assertEqual(len(f.notes()), 8)
        self.assertIn("refused", self.svc.status()["log"][0]["error"])

    def test_consolidation_runs_after_n_saves(self):
        write_transcript(self.tpath, [("记住两件事", "好")])
        model = FakeModel({"save": [note("a"), note("b")]}, {"update": [], "delete": []})
        self.make(model)
        self.svc.set_settings({"consolidate_every": 2})
        self.run_turn()
        self.assertEqual([c["purpose"] for c in model.calls], ["extract", "consolidate"])

    def test_settings_persist(self):
        self.make(FakeModel())
        self.svc.set_settings({"profile": "cheap", "consolidate_every": 5, "enabled": False})
        again = M.MemoryService(self.env.cfg, self.env.manager.history, complete=FakeModel(), default_profile=lambda: "normal")
        try:
            s = again.settings()
            self.assertEqual((s["profile"], s["profile_used"], s["consolidate_every"], s["enabled"]), ("cheap", "cheap", 5, False))
            again.set_settings({"profile": "../bad"})
            self.assertEqual(again.settings()["profile_used"], "normal")
        finally:
            again.stop()


class OnTheMockEngine(unittest.TestCase):
    """A real Session on the mock engine: a finished turn queues the helper, the note appears, the conversation gets a line."""

    def test_turn_end_runs_the_helper(self):
        model = FakeModel({"save": [note("likes-tea", "喜欢喝茶", typ="user", title="喜欢喝茶")]})
        env = Env(memory_helper=True, memory_complete=model)
        env.cfg.engine_env["MOCK_HOME"] = env.home
        try:
            env.manager.memory.settle = 0.3
            s = env.manager.create(profile_id="normal", cwd=env.cfg.work_dir)
            col = Collector(s)
            col.wait(is_("state", state="idle"))
            m = col.mark()
            s.send_message("我喜欢喝茶")
            col.wait(is_("done"), start=m)
            self.assertTrue(env.manager.memory.wait_idle())
            i, ev = col.wait(lambda e: e.get("type") == "notice" and "已记住" in (e.get("text") or ""), timeout=10, start=m)
            self.assertIn("喜欢喝茶", ev["text"])
            self.assertIn("我喜欢喝茶", model.calls[0]["user"])
            folders = env.manager.memory.folders()
            self.assertEqual([n["name"] for n in folders[0]["notes"]], ["likes-tea"])
            col.close()
        finally:
            env.close()

    def test_incognito_is_never_read(self):
        model = FakeModel({"save": [note("x")]})
        env = Env(memory_helper=True, memory_complete=model)
        env.cfg.engine_env["MOCK_HOME"] = env.home
        try:
            s = env.manager.create(profile_id="normal", cwd=env.cfg.work_dir, incognito=True)
            col = Collector(s)
            col.wait(is_("state", state="idle"))
            s.send_message("秘密")
            col.wait(is_("done"))
            time.sleep(0.5)
            self.assertTrue(env.manager.memory.wait_idle())
            self.assertEqual(model.calls, [])
            col.close()
        finally:
            env.close()


class Routes(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv(memory_complete=FakeModel({"update": [], "delete": []}))
        self.memdir = os.path.join(self.env.home, "projects", "E--p", "memory")
        M.Folder(self.memdir).write([note("a", "A body", title="Alpha")])

    def tearDown(self):
        self.env.close()

    def test_view_note_settings_delete_undo(self):
        api = self.env.api
        st, js = api.get("/api/memory")
        self.assertEqual(st, 200)
        self.assertEqual(js["folders"][0]["notes"][0]["name"], "a")
        self.assertIn("normal", [p["id"] for p in js["profiles"]])
        self.assertTrue(js["settings"]["enabled"])
        st, js = api.get("/api/memory/note?dir=%s&file=a.md" % self.memdir)
        self.assertEqual((st, js["name"]), (200, "a"))
        self.assertIn("A body", js["text"])
        st, _ = api.get("/api/memory/note?dir=%s&file=a.md" % os.path.join(self.env.root, "memory"))
        self.assertEqual(st, 404)
        st, js = api.post("/api/memory/settings", {"enabled": False, "profile": "chat"})
        self.assertEqual((st, js["settings"]["enabled"], js["settings"]["profile_used"]), (200, False, "chat"))
        st, js = api.post("/api/memory/delete", {"dir": self.memdir, "file": "a.md"})
        self.assertTrue(js["ok"])
        self.assertEqual(M.Folder(self.memdir).notes(), [])
        bk = api.get("/api/memory")[1]["log"][0]["backup"]
        self.assertTrue(api.post("/api/memory/undo", {"backup": bk})[1]["ok"])
        self.assertEqual(len(M.Folder(self.memdir).notes()), 1)
        st, js = api.post("/api/memory/consolidate", {"dir": "C:\\Windows"})
        self.assertFalse(js["ok"])


if __name__ == "__main__":
    unittest.main()
