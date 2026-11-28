"""G6: the file vault - every version of the engine's file backups, put back per branch (filevault.py, PROTOCOL.md 18).
The engine numbers a session's backups per loaded branch, so two branches can write the same <hash>@v<N> with different
content; the vault keeps both and gives each branch its own back."""
import os
import shutil
import tempfile
import unittest

from ccgui.filevault import FileVault, prompts_on

SID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
NAME = "030e028da0b73be5@v1"
NAME2 = "030e028da0b73be5@v2"


class FakeTree:
    """Just what prompts_on needs: path() and rows[u].kind."""

    class Row:
        def __init__(self, kind):
            self.kind = kind

    def __init__(self, path, prompts):
        self._path = path
        self.rows = {u: self.Row("prompt" if u in prompts else "answer") for u in path}

    def path(self, leaf=None):
        return self._path if leaf is None else self._path[:self._path.index(leaf) + 1]


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="vault-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.fh = os.path.join(self.home, "file-history", SID)
        os.makedirs(self.fh)
        self.v = FileVault(self.home, os.path.join(self.home, "gui", "file-vault"))

    def write(self, name, text, mtime=None):
        p = os.path.join(self.fh, name)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        if mtime is not None:
            os.utime(p, ns=(mtime, mtime))
        return p

    def read(self, name):
        with open(os.path.join(self.fh, name), encoding="utf-8") as f:
            return f.read()

    def test_each_branch_gets_its_own_backup_back(self):
        t0 = 1_700_000_000_000_000_000
        self.write(NAME, "v0", t0)                       # branch A, turn a1: the backup of g6.txt before its first edit
        self.assertEqual(self.v.capture(SID, "a1"), 1)
        self.write(NAME2, "v1", t0 + 10**9)              # turn a2
        self.assertEqual(self.v.capture(SID, "a2"), 1)
        self.assertEqual(self.v.capture(SID, "a2"), 0, "nothing new: nothing noted")
        self.write(NAME, "v1", t0 + 5 * 10**9)           # branch B (a retry of a1) reuses the name with other content
        self.assertEqual(self.v.capture(SID, "b1"), 1)

        self.assertEqual(self.v.restore(SID, ["a1", "a2"]), 1, "loading branch A again: its @v1 comes back")
        self.assertEqual(self.read(NAME), "v0")
        self.assertEqual(os.stat(os.path.join(self.fh, NAME)).st_mtime_ns, t0, "with the time the engine made it")
        self.assertEqual(self.read(NAME2), "v1")
        self.assertEqual(self.v.capture(SID, "a2"), 0, "what restore put back is not a new version")

        self.assertEqual(self.v.restore(SID, ["b1"]), 1)
        self.assertEqual(self.read(NAME), "v1")
        self.assertEqual(self.read(NAME2), "v1", "a name only other branches wrote stays as it is")
        self.assertEqual(self.v.restore(SID, ["b1"]), 0, "already right: nothing to do")

    def test_the_latest_turn_on_the_branch_wins(self):
        self.write(NAME, "first")
        self.v.capture(SID, "u1")
        self.write(NAME, "second-longer")
        self.v.capture(SID, "u2")
        self.write(NAME, "other")
        self.v.capture(SID, "x9")
        self.v.restore(SID, ["u1", "u2"])
        self.assertEqual(self.read(NAME), "second-longer")
        self.v.restore(SID, ["u1"])
        self.assertEqual(self.read(NAME), "first")

    def test_same_content_again_is_noted_for_the_new_turn(self):
        self.write(NAME, "same", 1_600_000_000_000_000_000)
        self.v.capture(SID, "u1")
        self.write(NAME, "other")
        self.v.capture(SID, "x1")
        self.write(NAME, "same", 1_650_000_000_000_000_000)    # another branch made the same backup again
        self.v.capture(SID, "y1")
        self.write(NAME, "other")
        self.v.capture(SID, "x1")
        self.v.restore(SID, ["y1"])
        self.assertEqual(self.read(NAME), "same")
        self.assertEqual(os.stat(os.path.join(self.fh, NAME)).st_mtime_ns, 1_650_000_000_000_000_000)

    def test_only_the_engines_backups_and_only_valid_ids(self):
        self.write("notes.txt", "not a backup")
        self.write(NAME, "v0")
        self.assertEqual(self.v.capture(SID, "u1"), 1)
        self.assertFalse(any("notes" in n for n in os.listdir(os.path.join(self.home, "gui", "file-vault", SID))))
        self.assertEqual(self.v.capture("..\\evil", "u1"), 0)
        self.assertEqual(self.v.capture(SID, ""), 0, "no turn: nothing noted")
        self.assertEqual(self.v.restore("..\\evil", ["u1"]), 0)
        self.assertEqual(self.v.restore(SID, []), 0)
        self.assertEqual(self.v.capture("1234abcd-0000-0000-0000-000000000000", "u1"), 0, "no backups for that session")

    def test_remove_and_prune(self):
        self.write(NAME, "v0")
        self.v.capture(SID, "u1")
        other = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        os.makedirs(os.path.join(self.home, "gui", "file-vault", other))
        self.v.prune({SID})
        root = os.path.join(self.home, "gui", "file-vault")
        self.assertEqual(os.listdir(root), [SID])
        self.v.remove([SID])
        self.assertEqual(os.listdir(root), [])
        self.assertTrue(os.path.isfile(os.path.join(self.fh, NAME)), "the engine's own backups are never touched by remove")

    def test_prompts_on(self):
        t = FakeTree(["u1", "a1", "u2", "a2"], {"u1", "u2"})
        self.assertEqual(prompts_on(t), ["u1", "u2"])
        self.assertEqual(prompts_on(t, "a1"), ["u1"])
        self.assertEqual(prompts_on(None), [])


if __name__ == "__main__":
    unittest.main()
