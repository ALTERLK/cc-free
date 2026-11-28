"""Reliability building blocks without an engine: the "总是允许" rule store (idempotent, atomic, survives a broken file),
backups before risky commands (take / restore / prune, idempotent undo) and the loop guard (exit conditions)."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import RUN  # noqa: E402
from ccgui import backup as B  # noqa: E402
from ccgui.backup import BackupStore, TooBig  # noqa: E402
from ccgui.guard import LoopGuard  # noqa: E402
from ccgui.rules import RuleError, RuleStore, rule_string, valid_rule  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        os.makedirs(RUN, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="rel-", dir=RUN)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rel, text="x"):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def read(self, p):
        with open(p, encoding="utf-8") as f:
            return f.read()


class Rules(TempDir):
    def store(self):
        return RuleStore(os.path.join(self.dir, "gui", "permissions.json"))

    def test_rule_syntax(self):
        for good in ("Bash(npm test *)", "Bash(git status)", "Read(//e/data/**)", "WebFetch(domain:example.com)", "Write",
                     "mcp__srv__tool", "Bash(python -c \"print(1)\")"):
            self.assertTrue(valid_rule(good), good)
        for bad in ("", None, "Bash(a\nb)", "Bash(a))", "Bash((a)", "Nope(x)", "bash(x)", "Bash(" + "x" * 2001 + ")", 5):
            self.assertFalse(valid_rule(bad), repr(bad))
        self.assertEqual(rule_string("Bash", "npm test *"), "Bash(npm test *)")
        self.assertEqual(rule_string("Write"), "Write")

    def test_add_and_remove_are_idempotent_and_kept_per_project(self):
        s = self.store()
        a, b = os.path.join(self.dir, "A"), os.path.join(self.dir, "B")
        self.assertEqual(s.rules_for(a), [])
        self.assertTrue(s.add(a, "Bash(npm test *)", "label"))
        self.assertFalse(s.add(a, "Bash(npm test *)"), "adding it again changes nothing")
        self.assertFalse(s.add(a.upper() + "\\", "Bash(npm test *)"), "the same folder in another spelling")
        self.assertTrue(s.add(None, "WebFetch(domain:example.com)"))
        self.assertTrue(s.add(b, "Bash(cargo test *)"))
        self.assertEqual(s.rules_for(a), ["WebFetch(domain:example.com)", "Bash(npm test *)"], "global first")
        self.assertEqual(s.rules_for(b), ["WebFetch(domain:example.com)", "Bash(cargo test *)"])
        with self.assertRaises(RuleError):
            s.add(a, "Bash(a\nb)")
        self.assertTrue(s.remove(a, "Bash(npm test *)"))
        self.assertFalse(s.remove(a, "Bash(npm test *)"), "removing it again changes nothing")
        self.assertFalse(s.remove(os.path.join(self.dir, "C"), "Bash(x)"))
        self.assertTrue(s.remove(None, "WebFetch(domain:example.com)"))
        self.assertEqual(s.rules_for(a), [])
        v = s.view()
        self.assertEqual([p["cwd"] for p in v["projects"]], [os.path.normpath(b)], "an emptied project disappears")
        self.assertIsNone(v["problem"])

    def test_the_file_is_written_atomically_with_a_backup_and_reread_when_changed(self):
        s = self.store()
        a = os.path.join(self.dir, "A")
        s.add(a, "Bash(npm test *)")
        s.add(a, "Bash(npm run build *)")
        self.assertTrue(os.path.isfile(s.path + ".bak"), "the previous version is kept")
        with open(s.path + ".bak", encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["projects"]), 1)
        self.assertEqual([n for n in os.listdir(os.path.dirname(s.path)) if n.endswith(".tmp")], [], "no temp files left")
        other = self.store()                                         # another reader of the same file
        self.assertEqual(other.rules_for(a), ["Bash(npm test *)", "Bash(npm run build *)"])
        s.remove(a, "Bash(npm test *)")
        time.sleep(0.05)
        self.assertEqual(other.rules_for(a), ["Bash(npm run build *)"], "a change on disk is picked up")

    def test_a_broken_file_counts_as_empty_and_does_not_overwrite_the_good_backup(self):
        s = self.store()
        a = os.path.join(self.dir, "A")
        s.add(a, "Bash(npm test *)")
        s.add(a, "Bash(tox *)")
        with open(s.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        fresh = self.store()
        self.assertEqual(fresh.rules_for(a), [])
        self.assertIn("permissions.json.bak", fresh.view()["problem"])
        fresh.add(a, "Bash(pytest *)")                               # writing again repairs the file ...
        self.assertEqual(fresh.rules_for(a), ["Bash(pytest *)"])
        self.assertIsNone(fresh.view()["problem"])
        with open(s.path + ".bak", encoding="utf-8") as f:           # ... and the last good version is still the backup
            self.assertIn("Bash(npm test *)", f.read())

    def test_entries_that_do_not_look_like_rules_are_dropped_on_load(self):
        os.makedirs(os.path.dirname(self.store().path), exist_ok=True)
        a = os.path.join(self.dir, "A")
        with open(self.store().path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "default_mode": "skip", "projects": {"k": {"cwd": a, "rules": [
                {"rule": "Bash(ok *)"}, {"rule": "Bash(x\ny)"}, {"rule": 5}, "junk", {"rule": "Bash(ok *)"}]}},
                "global": "nope"}, f)
        s = self.store()
        self.assertEqual(s.rules_for(a), ["Bash(ok *)"])
        self.assertEqual(s.default_mode(), "default", "skip is never a default")

    def test_default_mode(self):
        s = self.store()
        self.assertEqual(s.default_mode(), "default")
        s.set_default_mode("auto")
        self.assertEqual(self.store().default_mode(), "auto")
        for bad in ("skip", "bypassPermissions", None):
            with self.assertRaises(RuleError):
                s.set_default_mode(bad)


class Backups(TempDir):
    def setUp(self):
        super().setUp()
        self.proj = os.path.join(self.dir, "proj")
        os.makedirs(self.proj)
        self.store = BackupStore(os.path.join(self.dir, "backups"))

    def p(self, rel):
        return os.path.join(self.proj, rel)

    def test_a_deleted_file_comes_back_and_undo_is_idempotent(self):
        self.write("proj/a.txt", "hello")
        m = self.store.take("sid", "toolu_1", self.proj, [("delete", self.p("a.txt"), None, False)])
        self.assertEqual((m["files"], m["bytes"]), (1, 5))
        os.remove(self.p("a.txt"))
        r = self.store.restore("sid", "toolu_1", self.proj)
        self.assertEqual((r["restored"], r["removed"], r["problems"], r["already"]), (1, 0, [], False))
        self.assertEqual(self.read(self.p("a.txt")), "hello")
        with open(self.p("a.txt"), "w", encoding="utf-8") as f:
            f.write("changed later")
        r2 = self.store.restore("sid", "toolu_1", self.proj)
        self.assertTrue(r2["already"])
        self.assertEqual(self.read(self.p("a.txt")), "changed later", "a second undo changes nothing")

    def test_an_overwrite_is_put_back_and_a_created_file_removed(self):
        self.write("proj/old.txt", "v1")
        self.store.take("sid", "t2", self.proj, [("write", self.p("old.txt"), None, False),
                                                 ("write", self.p("new.txt"), None, False)])
        self.write("proj/old.txt", "v2")
        self.write("proj/new.txt", "created by the command")
        r = self.store.restore("sid", "t2", self.proj)
        self.assertEqual((r["restored"], r["removed"]), (1, 1))
        self.assertEqual(self.read(self.p("old.txt")), "v1")
        self.assertFalse(os.path.exists(self.p("new.txt")))

    def test_a_folder_tree_and_its_empty_folders(self):
        self.write("proj/src/a.py", "a")
        self.write("proj/src/deep/b.py", "b")
        os.makedirs(self.p("src/empty"))
        self.store.take("sid", "t3", self.proj, [("delete", self.p("src"), None, True)])
        shutil.rmtree(self.p("src"))
        r = self.store.restore("sid", "t3", self.proj)
        self.assertEqual(r["restored"], 2)
        self.assertEqual(self.read(self.p("src/deep/b.py")), "b")
        self.assertTrue(os.path.isdir(self.p("src/empty")))

    def test_patterns_match_direct_children_and_plain_deletes_skip_folders(self):
        self.write("proj/a.log", "1")
        self.write("proj/b.LOG", "2")
        self.write("proj/c.txt", "3")
        os.makedirs(self.p("x.log"))
        self.write("proj/sub/d.log", "4")
        m = self.store.take("sid", "t4", self.proj, [("delete", self.proj, "*.log", False)])
        self.assertEqual(sorted(it["rel"] for it in m["items"]), ["a.log", "b.LOG"])
        m = self.store.take("sid", "t5", self.proj, [("delete", self.proj, "*.log", True)])
        self.assertEqual(sorted(it["rel"] for it in m["items"] if not it["dir"]), ["a.log", "b.LOG"])
        self.assertIn("x.log", [it["rel"] for it in m["items"] if it["dir"]])

    def test_nothing_outside_the_project_is_copied_or_restored(self):
        outside = self.write("elsewhere.txt", "keep out")
        m = self.store.take("sid", "t6", self.proj, [("delete", outside, None, False),
                                                     ("delete", self.p("..\\elsewhere.txt"), None, False)])
        self.assertEqual(m["items"], [])
        with self.assertRaises(KeyError):
            self.store.restore("sid", "t6", os.path.join(self.dir, "another-project"))
        with self.assertRaises(KeyError):
            self.store.restore("sid", "never-taken", self.proj)

    def test_too_big_is_refused_before_copying(self):
        for i in range(5):
            self.write("proj/f%d.txt" % i, "x")
        old = B.MAX_FILES
        B.MAX_FILES = 3
        try:
            with self.assertRaises(TooBig):
                self.store.take("sid", "t7", self.proj, [("delete", self.proj, "*.txt", False)])
        finally:
            B.MAX_FILES = old
        self.assertIsNone(self.store.find("sid", "t7"))

    def test_links_are_not_followed(self):
        target = os.path.join(self.dir, "outside-tree")
        os.makedirs(target)
        self.write("outside-tree/secret.txt", "not ours")
        try:
            import _winapi
            _winapi.CreateJunction(target, self.p("link"))
        except (ImportError, OSError, AttributeError):
            self.skipTest("cannot create a junction here")
        m = self.store.take("sid", "t8", self.proj, [("delete", self.proj, None, True)])
        self.assertNotIn("secret.txt", json.dumps(m["items"]))

    def test_prune_drops_old_backups(self):
        self.write("proj/a.txt", "1")
        old = self.store.take("sid", "old", self.proj, [("delete", self.p("a.txt"), None, False)])
        new = self.store.take("sid", "new", self.proj, [("delete", self.p("a.txt"), None, False)])
        t = time.time() - 30 * 86400
        os.utime(old["dir"], (t, t))
        self.assertEqual(self.store.prune(), 1)
        self.assertIsNone(self.store.find("sid", "old"))
        self.assertIsNotNone(self.store.find("sid", "new"))
        self.assertEqual(self.store.prune(max_total=0), 1, "over the size limit the oldest go first")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "backups", "sid")), "an emptied session folder goes too")
        self.assertTrue(new["dir"])


class Guard(unittest.TestCase):
    def test_three_identical_failures_in_a_row_stop_the_turn(self):
        g = LoopGuard()
        inp = {"command": "npm test"}
        for i in range(2):
            g.on_tool("t%d" % i, "Bash", inp)
            self.assertIsNone(g.on_result("t%d" % i, False))
        g.on_tool("t2", "Bash", inp)
        why = g.on_result("t2", False)
        self.assertIn("连续失败了 3 次", why)

    def test_successes_other_calls_and_look_ups_change_the_count(self):
        g = LoopGuard()
        bad = {"command": "make"}
        seq = [("Bash", bad, False), ("Bash", bad, False), ("Bash", {"command": "make -k"}, False), ("Bash", bad, False),
               ("Bash", bad, False), ("Read", {"file_path": "x"}, False), ("Bash", bad, True), ("Bash", bad, False),
               ("Bash", bad, False)]
        for i, (name, inp, ok) in enumerate(seq):
            g.on_tool(str(i), name, inp)
            self.assertIsNone(g.on_result(str(i), ok), "step %d" % i)
        g.on_tool("x", "Bash", bad)
        self.assertIsNotNone(g.on_result("x", False), "look-ups in between do not reset the streak")
        self.assertIsNone(g.on_result("unknown-id", False))

    def test_repeated_denials_and_the_auto_allow_cap(self):
        g = LoopGuard()
        self.assertIsNone(g.on_deny("Bash", {"command": "rm -rf /"}))
        self.assertIsNone(g.on_deny("Bash", {"command": "rm -rf /x"}))
        self.assertIsNone(g.on_deny("Bash", {"command": "rm -rf /"}))
        self.assertIn("反复请求", g.on_deny("Bash", {"command": "rm -rf /"}))
        n = sum(1 for _ in range(LoopGuard.AUTO_CAP + 5) if g.allow_auto())
        self.assertEqual(n, LoopGuard.AUTO_CAP)
        g.reset()
        self.assertTrue(g.allow_auto(), "a new turn starts counting again")


if __name__ == "__main__":
    unittest.main(verbosity=2)
