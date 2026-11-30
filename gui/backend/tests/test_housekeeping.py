"""housekeeping.py: cc-free cleans up its own leftovers and nothing else (2026-11-21 plan, step 0)."""
import ctypes
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from ccgui import housekeeping as hk  # noqa: E402

DAY = 24 * 3600
SID_OLD = "11111111-2222-3333-4444-555555555555"
SID_NEW = "66666666-7777-8888-9999-aaaaaaaaaaaa"
MARKER = hk.PROFILE_MARKER


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def age(path, seconds):
    """Make path and everything below it look `seconds` old (children first: touching a child changes its folder)."""
    t = time.time() - seconds
    for d, dirs, files in os.walk(path, topdown=False):
        for f in files:
            os.utime(os.path.join(d, f), (t, t))
        os.utime(d, (t, t))
    if os.path.isfile(path):
        os.utime(path, (t, t))


def junction(link, target):
    if os.name != "nt":                         # macOS / Linux: a symbolic link to a folder plays the junction
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError:
            return False
        return os.path.isdir(link)
    r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
    return r.returncode == 0 and os.path.isdir(link)


def hold(path):
    """Open a file the way Chromium holds its profile lockfile: for writing, shared for reading only. macOS / Linux:
    the SingletonLock link next to it, naming a live process (this one)."""
    if os.name != "nt":
        lock = os.path.join(os.path.dirname(path), "SingletonLock")
        os.symlink("testhost-%d" % os.getpid(), lock)
        return lock
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
    h = k32.CreateFileW(path, 0x40000000, 0x1, None, 2, 0x80, None)
    assert h not in (None, ctypes.c_void_p(-1).value)
    return h


def release(h):
    if os.name != "nt":
        os.remove(h)
        os.symlink("testhost-999999999", h)     # left behind by a browser that is gone
        return
    k32 = ctypes.windll.kernel32
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle(h)


class RemoveTree(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ccgui-hk-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_removes_files_folders_and_read_only_files(self):
        d = os.path.join(self.root, "junk")
        write(os.path.join(d, "a.txt"), "12345")
        ro = write(os.path.join(d, "sub", "ro.bin"), "1234567890")
        os.chmod(ro, stat.S_IREAD)
        t = hk.remove_tree(d)
        self.assertFalse(os.path.exists(d))
        self.assertEqual(t.errors, 0)
        self.assertEqual(t.bytes, 15)
        self.assertEqual(t.removed, 4)                       # two files, two folders

    def test_a_junction_is_removed_but_never_followed(self):
        outside = os.path.join(self.root, "outside")
        keep = write(os.path.join(outside, "precious.txt"))
        d = os.path.join(self.root, "junk")
        os.makedirs(d)
        if not junction(os.path.join(d, "link"), outside):
            self.skipTest("cannot make a junction here")
        t = hk.remove_tree(d)
        self.assertFalse(os.path.exists(d))
        self.assertTrue(os.path.isfile(keep), "the junction's target must survive")
        self.assertEqual(t.errors, 0)

    @unittest.skipIf(os.name != "nt", "macOS / Linux let an open file be deleted: nothing is \"in use\"")
    def test_a_file_in_use_is_skipped_and_its_folder_kept(self):
        d = os.path.join(self.root, "busy")
        held = write(os.path.join(d, "held.log"))
        write(os.path.join(d, "free.txt"))
        fh = open(held, "a")                                  # Python opens without delete sharing: Windows refuses
        try:
            t = hk.remove_tree(d)
        finally:
            fh.close()
        self.assertTrue(os.path.isfile(held))
        self.assertFalse(os.path.exists(os.path.join(d, "free.txt")))
        self.assertGreaterEqual(t.errors, 1)

    def test_a_missing_path_is_nothing_to_do(self):
        t = hk.remove_tree(os.path.join(self.root, "nope"))
        self.assertEqual((t.removed, t.errors), (0, 0))

    def test_newest_change_sees_deep_changes(self):
        d = os.path.join(self.root, "tree")
        write(os.path.join(d, "a", "b", "c.txt"))
        age(d, 5 * DAY)
        self.assertLess(hk.newest_change(d), time.time() - 4 * DAY)
        write(os.path.join(d, "a", "b", "new.txt"))
        os.utime(os.path.join(d, "a", "b"), (time.time() - 5 * DAY,) * 2)
        os.utime(os.path.join(d, "a"), (time.time() - 5 * DAY,) * 2)
        os.utime(d, (time.time() - 5 * DAY,) * 2)
        self.assertGreater(hk.newest_change(d), time.time() - 60)


class EngineTemp(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ccgui-hk-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.base = os.path.join(self.root, "claude")
        os.makedirs(self.base)

    def path(self, *parts):
        return os.path.join(self.base, *parts)

    def build(self):
        write(self.path("fswatch-probe-old", "x"))
        age(self.path("fswatch-probe-old"), 3600)
        write(self.path("fswatch-probe-new", "x"))
        write(self.path("C--x-sandbox-status-abc", "s"))
        age(self.path("C--x-sandbox-status-abc"), 3600)
        write(self.path("cache-break-state-%s.json" % SID_OLD), "{}")
        age(self.path("cache-break-state-%s.json" % SID_OLD), 31 * DAY)
        write(self.path("cache-break-state-%s.json" % SID_NEW), "{}")
        age(self.path("cache-break-state-%s.json" % SID_NEW), 10 * DAY)
        write(self.path("0123456789abcdef", SID_OLD, "tasks", "a1.output"), "done")
        write(self.path("0123456789abcdef", SID_OLD, "scratchpad", "notes.md"))
        age(self.path("0123456789abcdef", SID_OLD), 31 * DAY)
        write(self.path("fedcba9876543210", SID_OLD, "images", "1.png"))
        age(self.path("fedcba9876543210"), 31 * DAY)
        write(self.path("fedcba9876543210", SID_NEW, "tasks", "a2.output"), "running")
        write(self.path("fedcba9876543210", SID_NEW, "tasks", "a0.output"), "finished two days ago")
        age(self.path("fedcba9876543210", SID_NEW, "tasks", "a0.output"), 2 * DAY)
        write(self.path("fedcba9876543210", SID_NEW, "scratchpad", "plan.md"), "still wanted if you resume")
        age(self.path("fedcba9876543210", SID_NEW, "scratchpad"), 10 * DAY)
        write(self.path("bundled-skills", "skill", "SKILL.md"))
        age(self.path("bundled-skills"), 60 * DAY)
        write(self.path("bash-edit-diff", "d.txt"))
        age(self.path("bash-edit-diff"), 60 * DAY)

    def test_removes_only_the_engines_known_leftovers_by_age(self):
        self.build()
        t = hk.tidy_engine_tmp(self.root)
        gone = ["fswatch-probe-old", "C--x-sandbox-status-abc", "cache-break-state-%s.json" % SID_OLD,
                os.path.join("0123456789abcdef"), os.path.join("fedcba9876543210", SID_OLD),
                os.path.join("fedcba9876543210", SID_NEW, "tasks", "a0.output")]
        kept = ["fswatch-probe-new", "cache-break-state-%s.json" % SID_NEW, os.path.join("fedcba9876543210", SID_NEW),
                os.path.join("fedcba9876543210", SID_NEW, "tasks", "a2.output"),
                os.path.join("fedcba9876543210", SID_NEW, "scratchpad", "plan.md"), "bundled-skills", "bash-edit-diff"]
        for g in gone:
            self.assertFalse(os.path.exists(self.path(g)), g + " should be gone")
        for k in kept:
            self.assertTrue(os.path.exists(self.path(k)), k + " should stay")
        self.assertEqual(t.errors, 0)

    def test_at_exit_probe_folders_go_whatever_their_age(self):
        self.build()
        hk.tidy_engine_tmp(self.root, probe_age=0)
        self.assertFalse(os.path.exists(self.path("fswatch-probe-new")))
        self.assertTrue(os.path.exists(self.path("fedcba9876543210", SID_NEW)), "a recent session stays")

    @unittest.skipIf(os.name != "nt", "macOS / Linux let an open file be deleted: nothing is \"in use\"")
    def test_a_running_engines_files_are_skipped(self):
        held = write(self.path("0123456789abcdef", SID_OLD, "tasks", "busy.output"))
        age(self.path("0123456789abcdef"), 31 * DAY)
        fh = open(held, "a")
        try:
            t = hk.tidy_engine_tmp(self.root)
        finally:
            fh.close()
        self.assertTrue(os.path.isfile(held))
        self.assertGreaterEqual(t.errors, 1)

    def test_never_follows_a_junction_out_of_the_temp_root(self):
        outside = os.path.join(self.root, "outside")
        precious = write(os.path.join(outside, SID_OLD, "keep.txt"))
        age(outside, 10 * DAY)
        if not junction(self.path("aaaaaaaaaaaaaaaa"), outside):
            self.skipTest("cannot make a junction here")
        hk.tidy_engine_tmp(self.root)
        self.assertTrue(os.path.isfile(precious))

    def test_refuses_folders_that_are_not_cc_frees_own(self):
        calls = []
        orig = hk.remove_tree
        hk.remove_tree = lambda *a, **k: calls.append(a) or orig(*a, **k)
        try:
            for bad in (tempfile.gettempdir(), os.path.expanduser("~"), os.path.splitdrive(self.root)[0] + "\\" if os.name == "nt" else "/", "", None):
                t = hk.tidy_engine_tmp(bad, probe_age=0, session_age=0, task_output_age=0)
                self.assertEqual((t.removed, t.errors), (0, 0), repr(bad))
        finally:
            hk.remove_tree = orig
        self.assertEqual(calls, [], "nothing may even be looked at for a refused root")

    def test_a_missing_or_empty_root_is_fine(self):
        self.assertEqual(hk.tidy_engine_tmp(os.path.join(self.root, "nothing-here")).removed, 0)
        shutil.rmtree(self.base)
        self.assertEqual(hk.tidy_engine_tmp(self.root).removed, 0)


class EdgeProfile(unittest.TestCase):
    """The cc-free window's own Edge profile (gui\\edge-profile)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ccgui-hk-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.prof = os.path.join(self.root, "edge-profile")

    def p(self, *parts):
        return os.path.join(self.prof, *parts)

    def old_profile(self):
        """What Edge had made of gui\\edge-profile before 2026-11-21 (account sync, components, extensions, statistics)."""
        write(self.p("Local State"), '{"background_mode": {"enabled": false}}')
        write(self.p("Default", "Preferences"), "{}")
        write(self.p("Default", "Login Data"), "synced from the account")
        write(self.p("Default", "Local Storage", "leveldb", "000003.log"), "an old origin")
        write(self.p("Default", "Extensions", "abc", "1.0", "manifest.json"), "{}")
        write(self.p("component_crx_cache", "big.crx"), "x" * 1000)
        write(self.p("EdgeOnDeviceSpeechModel", "model.bin"), "x" * 1000)
        write(self.p("BrowserMetrics", "BrowserMetrics-6B0067F1-81A8.pma"), "x" * 1000)
        write(self.p("BrowserMetrics-spare.pma"), "x" * 1000)

    def assert_placeholders(self):
        self.assertTrue(os.path.isfile(self.p("BrowserMetrics")), "a FILE where Edge wants its statistics folder")
        self.assertTrue(os.path.isdir(self.p("BrowserMetrics-spare.pma")), "a FOLDER where Edge wants its spare file")

    def test_a_new_profile_gets_the_marker_and_the_placeholders(self):
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.errors), ("new", 0))
        self.assertTrue(os.path.isfile(self.p(MARKER)))
        self.assert_placeholders()
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.removed, t.errors), ("tidy", 0, 0), "tidying again changes nothing")

    def test_an_unmarked_profile_is_emptied_once(self):
        self.old_profile()
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.errors), ("reset", 0))
        self.assertEqual(sorted(os.listdir(self.prof)), sorted([MARKER, "BrowserMetrics", "BrowserMetrics-spare.pma"]))
        self.assertGreater(t.bytes, 4000)
        write(self.p("Local State"), "{}")                               # Edge starts and writes its things again
        write(self.p("Default", "Local Storage", "leveldb", "000005.log"), "the page's own data")
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.removed), ("tidy", 0))
        self.assertTrue(os.path.isfile(self.p("Default", "Local Storage", "leveldb", "000005.log")))

    def test_a_marked_profile_keeps_what_edge_writes_anyway_and_loses_the_rest(self):
        hk.tidy_edge_profile(self.prof)
        keep = [self.p("Local State"), self.p("Last Version"), self.p("first_party_sets.db-journal"),
                self.p("en-US-10-1.bdic"), self.p("Crashpad", "settings.dat"), self.p("component_crx_cache", "metadata.json"),
                self.p("Default", "Preferences"), self.p("Default", "History-journal"), self.p("Default", "DIPS-wal"),
                self.p("Default", "Local Storage", "leveldb", "CURRENT"), self.p("Default", "Cache", "Cache_Data", "data_0")]
        gone = [self.p("EdgeOnDeviceSpeechModel", "model.bin"), self.p("WidevineCdm", "x.dll"), self.p("Functional SAN Data"),
                self.p("Crashpad", "reports", "a.dmp"), self.p("component_crx_cache", "big.crx"),
                self.p("Default", "Extensions", "abc", "manifest.json"), self.p("Default", "Sync Extension Settings", "x"),
                self.p("Default", "Web Applications", "x"), self.p(MARKER + ".tmp")]
        for f in keep + gone:
            write(f)
        os.remove(self.p("BrowserMetrics"))                               # what Edge does without the placeholders
        write(self.p("BrowserMetrics", "BrowserMetrics-6B0067F1-81A8.pma"), "x" * 100)
        os.rmdir(self.p("BrowserMetrics-spare.pma"))
        write(self.p("BrowserMetrics-spare.pma"), "x" * 100)
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.errors), ("tidy", 0))
        for f in keep:
            self.assertTrue(os.path.isfile(f), f + " should stay")
        for f in gone:
            self.assertFalse(os.path.exists(f), f + " should be gone")
        for d in ("EdgeOnDeviceSpeechModel", "WidevineCdm", os.path.join("Crashpad", "reports")):
            self.assertFalse(os.path.exists(self.p(d)), d)
        self.assert_placeholders()
        pma = [os.path.join(r, f) for r, _, fs in os.walk(self.prof) for f in fs if f.lower().endswith(".pma")]
        self.assertEqual(pma, [])

    def test_nothing_is_touched_while_a_browser_uses_the_profile(self):
        self.old_profile()
        h = hold(self.p("lockfile"))
        try:
            t = hk.tidy_edge_profile(self.prof)
            self.assertTrue(hk.browser_using(self.prof))
        finally:
            release(h)
        self.assertEqual((t.action, t.removed), ("skipped: a browser is using it", 0))
        self.assertTrue(os.path.isfile(self.p("Default", "Login Data")))
        self.assertFalse(hk.browser_using(self.prof), "a lockfile left behind is no running browser")

    @unittest.skipIf(os.name != "nt", "macOS / Linux let an open file be deleted: nothing is \"in use\"")
    def test_an_interrupted_reset_is_repeated(self):
        self.old_profile()
        fh = open(self.p("Default", "Login Data"), "a")                  # held open: cannot be removed now
        try:
            t = hk.tidy_edge_profile(self.prof)
        finally:
            fh.close()
        self.assertEqual(t.action, "reset")
        self.assertGreaterEqual(t.errors, 1)
        self.assertFalse(os.path.exists(self.p(MARKER)), "no marker until everything could go")
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.errors), ("reset", 0))
        self.assertFalse(os.path.exists(self.p("Default")))
        self.assertTrue(os.path.isfile(self.p(MARKER)))

    def test_an_older_marker_means_one_more_reset(self):
        hk.tidy_edge_profile(self.prof)
        write(self.p(MARKER), '{"format": 0}')
        write(self.p("Default", "Login Data"), "x")
        self.assertEqual(hk.tidy_edge_profile(self.prof).action, "reset")
        self.assertFalse(os.path.exists(self.p("Default")))

    def test_a_folder_that_is_no_browser_profile_is_left_alone(self):
        write(self.p("my notes.txt"), "precious")
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual(t.action, "skipped: not a browser profile")
        self.assertEqual(os.listdir(self.prof), ["my notes.txt"])

    def test_junctions_are_removed_never_followed(self):
        outside = os.path.join(self.root, "outside")
        precious = write(os.path.join(outside, "precious.txt"))
        self.old_profile()
        if not junction(self.p("Default", "Linked"), outside):
            self.skipTest("cannot make a junction here")
        self.assertEqual(hk.tidy_edge_profile(self.prof).action, "reset")
        self.assertTrue(os.path.isfile(precious))
        self.assertTrue(junction(self.p("Linked"), outside))
        t = hk.tidy_edge_profile(self.prof)
        self.assertEqual((t.action, t.errors), ("tidy", 0))
        self.assertTrue(os.path.isfile(precious))
        self.assertFalse(os.path.lexists(self.p("Linked")))
        real = os.path.join(self.root, "real-profile")
        hk.tidy_edge_profile(real)
        hk.remove_tree(self.prof)
        self.assertTrue(junction(self.prof, real))
        self.assertEqual(hk.tidy_edge_profile(self.prof).action, "skipped: a link")
        self.assertTrue(os.path.isfile(os.path.join(real, MARKER)))

    def test_refuses_the_users_own_browser_and_claude_folders(self):
        calls = []
        saved = {n: getattr(hk, n) for n in ("remove_tree", "_placeholders", "_write_marker")}
        for n in saved:
            setattr(hk, n, lambda *a, _n=n, **k: calls.append((_n, a)))
        local = os.path.join(self.root, "Local")
        own_edge = os.path.join(local, "Microsoft", "Edge", "User Data")
        write(os.path.join(own_edge, "Local State"), "{}")
        old_local = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = local
        try:
            home = os.path.expanduser("~")
            for bad in (own_edge, os.path.join(local, "Microsoft", "Edge Beta", "User Data"),
                        os.path.join(local, "Google", "Chrome", "User Data", "Default"), os.path.join(home, ".claude"),
                        os.path.join(home, ".cc-free", "gui"), tempfile.gettempdir(), home,
                        os.path.splitdrive(self.root)[0] + "\\" if os.name == "nt" else "/", "", None):
                t = hk.tidy_edge_profile(bad)
                self.assertTrue(t.action.startswith("skipped: "), (bad, t.action))
        finally:
            for n, f in saved.items():
                setattr(hk, n, f)
            if old_local is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old_local
        self.assertEqual(calls, [], "nothing may be touched in a refused folder")
        self.assertTrue(os.path.isfile(os.path.join(own_edge, "Local State")))


if __name__ == "__main__":
    unittest.main()
