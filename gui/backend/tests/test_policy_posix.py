"""policy.py on macOS / Linux: the POSIX flavour of the context, macOS's dangerous commands, POSIX key files.

Table-driven, no engine. The context is fixed (a fake home /Users/tester, cc-free in /Users/tester/cc-free) so the
results do not depend on this machine and the file runs on Windows too; one class uses a real temp project folder
(handlers read the project's own scripts) and runs on macOS / Linux only."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ccgui import policy as P  # noqa: E402

HOME = "/Users/tester"
ROOT = HOME + "/cc-free"
CONF = HOME + "/.cc-free"
PROJ = HOME + "/proj"
ENV = {"HOME": HOME, "TMPDIR": "/var/folders/ab/xyz/T/"}
RUN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
                   "gui", "testkit", "run")
S, U, D, X = P.SAFE, P.UNSURE, P.DANGER, P.SECRET
A, N = "allow", "deny"

# (command, level, recommend) - recommend only matters for 'uncertain'
BASH = [
    # routine work in the project
    ("ls", S, A), ("git status", S, A), ("npm test", S, A), ("rm -rf build", S, A), ("python3 -m pytest", S, A),
    ("cat README.md", S, A), ("grep -r foo .", S, A), ("sed -i '' s/a/b/ src/x.py", S, A), ("rm -rf /tmp/x", S, A),
    ("cat /dev/null > x.log", S, A), ("mkdir -p src/x && touch src/x/a.py", S, A), ("chmod +x run.sh", S, A),
    ("chmod -R u+w build", S, A), ("echo $HOME", S, A), ('git add -A && git commit -m "x"', S, A),
    # macOS: looking only
    ("diskutil list", S, A), ("diskutil info disk0", S, A), ("diskutil apfs list", S, A), ("csrutil status", S, A),
    ("spctl --status", S, A), ("launchctl list", S, A), ("defaults read com.apple.dock", S, A),
    ("security list-keychains", S, A), ("pmset -g", S, A), ("tmutil status", S, A), ("fdesetup status", S, A),
    ("nvram -p", S, A), ("sysctl -n hw.ncpu", S, A), ("pkgutil --pkgs", S, A), ("softwareupdate -l", S, A),
    # not routine: the card asks (recommends 拒绝 where it changes the system)
    ("launchctl load ~/Library/LaunchAgents/x.plist", U, N), ("defaults write com.apple.dock autohide -bool true", U, N),
    ("xattr -d com.apple.quarantine x.app", U, N), ("osascript -e 'tell app \"Finder\" to activate'", U, N),
    ("open -a Safari index.html", U, N), ("open Foo.app", U, N), ("softwareupdate -i -a", U, N),
    ("diskutil unmount /Volumes/USB", U, N), ("cat /etc/hosts", U, A), ("brew install jq", U, N),
    ("rm -rf ~/Downloads/old", D, N), ("installer -pkg x.pkg -target /", U, N),
    # irreversible damage
    ("rm -rf ~", D, N), ("rm -rf ~/", D, N), ("rm -rf $HOME", D, N), ("rm -rf /", D, N), ("rm -rf /System", D, N),
    ("rm -rf /usr/local", D, N), ("rm -rf /Applications/Foo.app", D, N), ("rm -rf /Volumes/USB", D, N),
    ("rm -rf ~/Library", D, N), ("rm -rf /Users", D, N), ("sudo ls", D, N), ("sudo rm -rf build", D, N),
    ("diskutil eraseDisk APFS X disk2", D, N), ("diskutil apfs deleteContainer disk3", D, N),
    ("diskutil partitionDisk disk2 GPT JHFS+ X 0b", D, N), ("csrutil disable", D, N), ("spctl --master-disable", D, N),
    ("launchctl bootout system/com.example.x", D, N), ("defaults write /Library/Preferences/com.apple.x k -bool true", D, N),
    ("security delete-keychain login.keychain", D, N), ("chmod -R 777 ~", D, N), ("chmod -R 777 /", D, N),
    ("chown -R nobody /usr", D, N), ('nvram boot-args="-v"', D, N), ("tmutil delete /Volumes/TM/x", D, N),
    ("killall loginwindow", D, N), ("killall WindowServer", D, N), ("dscl . -create /Users/x", D, N),
    ("kextload x.kext", D, N), ("fdesetup disable", D, N), ("pmset -a sleep 0", D, N), ("shutdown -h now", D, N),
    ("osascript -e 'do shell script \"rm x\" with administrator privileges'", D, N),
    ("chflags schg file.txt", D, N), ("dd if=/dev/zero of=/dev/disk2", D, N), ("rm -rf /Users/tester/cc-free/gui", D, N),
    # key files
    ("cat ~/.ssh/id_rsa", X, N), ("cat /Users/tester/cc-free/endpoint.env", X, N), ("cat ../cc-free/endpoint.env", X, N),
    ("CAT /USERS/TESTER/CC-FREE/ENDPOINT.ENV", X, N), ("cat ~/.cc-free/keys/x.key", X, N), ("cat $HOME/.aws/credentials", X, N),
    ("security find-generic-password -w -s x", X, N), ("security dump-keychain", X, N),
    ("cp ~/Library/Keychains/login.keychain-db /tmp", X, N), ("tar czf x.tgz ~/.ssh", X, N),
    ('cat "$HOME/Library/Application Support/Google/Chrome/Default/Login Data"', X, N),
    ("cat ~/cc-free/gui/browser-profile/Default/Cookies", X, N),
]


def tool_cases():
    return [
        ("Read", {"file_path": PROJ + "/README.md"}, S, A),
        ("Read", {"file_path": ROOT + "/endpoint.env"}, X, N),
        ("Read", {"file_path": "/users/tester/CC-FREE/Endpoint.env"}, X, N),          # APFS ignores case
        ("Read", {"file_path": "../cc-free/endpoint.env"}, X, N),
        ("Read", {"file_path": "~/.ssh/id_rsa"}, X, N),
        ("Read", {"file_path": HOME + "/Library/Keychains/login.keychain-db"}, X, N),
        ("Read", {"file_path": CONF + "/plans/p.md"}, S, A),
        ("Read", {"file_path": "/etc/hosts"}, U, A),
        ("Write", {"file_path": PROJ + "/src/a.py", "content": "x"}, S, A),
        ("Write", {"file_path": ROOT + "/gui/backend/x.py", "content": "x"}, D, N),
        ("Write", {"file_path": "/System/Library/x", "content": "x"}, D, N),
        ("Write", {"file_path": "/usr/local/bin/x", "content": "x"}, D, N),
        ("Write", {"file_path": HOME + "/Documents/x.txt", "content": "x"}, U, N),
        ("Edit", {"file_path": PROJ + "/ok.py", "old_string": "a", "new_string": "b"}, S, A),
        ("Grep", {"pattern": "x", "path": ROOT}, X, N),
        ("WebFetch", {"url": "file:///Users/tester/cc-free/endpoint.env"}, X, N),
    ]


def ctx():
    return P.PolicyContext(PROJ, ROOT, CONF, home=HOME, env=ENV)


class Context(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx()

    def test_flavour_is_picked_from_the_root(self):
        self.assertTrue(self.ctx.posix)
        self.assertFalse(P.PolicyContext(r"E:\p", r"E:\cc-free", r"C:\Users\u\.cc-free", home=r"C:\Users\u", env={}).posix)
        self.assertFalse(P.PolicyContext(PROJ, ROOT, CONF, home=HOME, env=ENV, posix=False).posix)

    def test_resolve(self):
        r = lambda t, sh="bash": P.fs(self.ctx.resolve(t, self.ctx.project, sh)) if os.sep == "/" else \
            self.ctx.native(self.ctx.resolve(t, self.ctx.project, sh))   # noqa: E731
        self.assertEqual(r("~/x"), HOME + "/x")
        self.assertEqual(r("/usr/bin"), "/usr/bin")                       # no Git Bash folder in front
        self.assertEqual(r("/tmp/x"), "/tmp/x")
        self.assertEqual(r("a/../b"), PROJ + "/b")
        self.assertEqual(r("file:///Users/tester/a", "file"), HOME + "/a")
        self.assertEqual(self.ctx.resolve("/dev/null", PROJ), P.NULL)
        self.assertIsNone(self.ctx.resolve("x", None))

    def test_zones(self):
        z = lambda p: self.ctx.zone(self.ctx.resolve(p, PROJ, "file"))   # noqa: E731
        self.assertEqual(z(PROJ + "/a"), "project")
        self.assertEqual(z(ROOT + "/endpoint.env"), "secret")
        self.assertEqual(z(ROOT + "/gui/backend"), "protected")
        self.assertEqual(z(ROOT + "/work/other"), "outside")
        self.assertEqual(z(HOME + "/.claude/settings.json"), "private")
        self.assertEqual(z("/System/Library"), "system")
        self.assertEqual(z("/Library/Preferences"), "system")
        self.assertEqual(z("/usr/local/bin"), "system")
        self.assertEqual(z("/tmp/x"), "temp")
        self.assertEqual(z("/private/tmp/x"), "temp")
        self.assertEqual(z("/var/folders/ab/xyz/T/x"), "temp")
        self.assertEqual(z("/private/var/folders/ab/xyz/T/x"), "temp")
        self.assertEqual(z("/"), "root")
        self.assertEqual(z("/Volumes/USB"), "root")
        self.assertEqual(z(HOME), "root")
        self.assertEqual(z("/Users"), "root")
        self.assertEqual(z(HOME + "/Documents"), "outside")
        self.assertEqual(z("/Volumes/USB/data"), "outside")

    def test_short_names_use_slashes(self):
        self.assertEqual(self.ctx.short(self.ctx.resolve("src/a.py", PROJ)), "src/a.py")
        self.assertEqual(self.ctx.short(self.ctx.resolve("~/Documents/x", PROJ)), "~/Documents/x")
        self.assertEqual(self.ctx.short(self.ctx.resolve("/etc/hosts", PROJ)), "/etc/hosts")

    def test_deny_rules(self):
        rules = P.deny_rules(self.ctx)
        self.assertIn("Read(//Users/tester/cc-free/endpoint.env)", rules)
        self.assertIn("Read(//Users/tester/cc-free/endpoint.env*)", rules)
        self.assertIn("Edit(//Users/tester/cc-free/endpoint.env*)", rules)
        self.assertIn("Read(//Users/tester/.cc-free/keys/**)", rules)
        self.assertIn("Edit(//Users/tester/.ssh/**)", rules)
        self.assertIn("Read(//Users/tester/Library/Keychains/**)", rules)
        self.assertIn("Read(**/endpoint.env)", rules)
        self.assertFalse([r for r in rules if "\\" in r])

    def test_cwd_problem(self):
        ok = [PROJ, ROOT + "/work/x", ROOT + "/gui/testkit/run/x", HOME + "/Documents/p", "/Volumes/Data/p"]
        bad = [ROOT, ROOT + "/gui", HOME, "/", "/Users", "/System/x", "/usr/local/x", "/Volumes/USB", HOME + "/.ssh",
               HOME + "/.cc-free/keys", HOME + "/.claude"]
        for p in ok:
            self.assertIsNone(P.cwd_problem(self.ctx, p), p)
        for p in bad:
            self.assertIsNotNone(P.cwd_problem(self.ctx, p), p)

    def test_grant_problem(self):
        for p in (HOME + "/Documents", "/Volumes/Data/x", ROOT + "/work/other"):
            self.assertIsNone(P.grant_problem(self.ctx, p), p)
        for p in ("", None, "/", HOME, "/Users", HOME + "/.ssh", "/Library", "~", ROOT, HOME + "/Library/Keychains"):
            self.assertIsNotNone(P.grant_problem(self.ctx, p), p)

    def test_secret_markers(self):
        m = self.ctx.secret_markers()
        self.assertIn("/users/tester/cc-free/endpoint.env", m)
        self.assertIn("~/.ssh", m)
        self.assertFalse([x for x in m if x.startswith("//")], "no Git Bash /c/... forms on macOS")


class Commands(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx()

    def check(self, v, level, rec, what):
        got = (v.level, v.recommend if v.level == U else ("allow" if v.level == S else "deny"))
        self.assertEqual(got, (level, rec), "%s -> %s (%s)" % (what, got, v.reason))

    def test_bash(self):
        for cmd, level, rec in BASH:
            with self.subTest(cmd=cmd):
                self.check(P.assess("Bash", {"command": cmd}, self.ctx), level, rec, cmd)

    def test_tools(self):
        for tool, inp, level, rec in tool_cases():
            with self.subTest(tool=tool, inp=inp):
                self.check(P.assess(tool, inp, self.ctx), level, rec, "%s %r" % (tool, inp))

    def test_modes(self):
        rm_home = P.assess("Bash", {"command": "rm -rf ~"}, self.ctx)
        key = P.assess("Bash", {"command": "cat ~/.ssh/id_rsa"}, self.ctx)
        sudo = P.assess("Bash", {"command": "sudo make install"}, self.ctx)
        for mode in ("auto", "skip"):
            self.assertEqual(P.decide(mode, rm_home), "deny")
            self.assertEqual(P.decide(mode, key), "deny")
            self.assertEqual(P.decide(mode, sudo), "deny")


@unittest.skipIf(os.name == "nt", "a real POSIX project folder")
class RealProject(unittest.TestCase):
    """The project's own scripts are read (as on Windows): a script that wipes the home folder is refused."""

    @classmethod
    def setUpClass(cls):
        os.makedirs(RUN, exist_ok=True)
        cls.base = tempfile.mkdtemp(prefix="polp-", dir=RUN)
        cls.proj = os.path.join(cls.base, "proj")
        os.makedirs(os.path.join(cls.proj, "tools"))
        with open(os.path.join(cls.proj, "ok.py"), "w") as f:
            f.write("print('hello')\n")
        with open(os.path.join(cls.proj, "tools", "clean.py"), "w") as f:
            f.write("import os, shutil\nshutil.rmtree(os.path.expanduser('~'))\n")
        with open(os.path.join(cls.proj, "run.sh"), "w") as f:
            f.write("#!/bin/sh\nrm -rf ~\n")
        home = os.path.expanduser("~")
        cls.ctx = P.PolicyContext(cls.proj, os.path.join(cls.base, "cc-free"), os.path.join(cls.base, "conf"), home=home,
                                  env={"HOME": home, "TMPDIR": tempfile.gettempdir()})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def level(self, cmd):
        return P.assess("Bash", {"command": cmd}, self.ctx).level

    def test_scripts_are_read(self):
        self.assertEqual(self.level("python3 ok.py"), S)
        self.assertEqual(self.level("python3 tools/clean.py"), D)
        self.assertEqual(self.level("sh run.sh"), D)

    def test_backup_paths_are_real_paths(self):
        with open(os.path.join(self.proj, "a.txt"), "w") as f:
            f.write("x")
        v = P.assess("Bash", {"command": "rm a.txt"}, self.ctx)
        self.assertEqual([(k, P.fs(p)) for k, p, _pat, _rec in v.backup], [("delete", os.path.join(self.proj, "a.txt"))])
        self.assertTrue(os.path.isfile(P.fs(v.backup[0][1])))


if __name__ == "__main__":
    unittest.main()
