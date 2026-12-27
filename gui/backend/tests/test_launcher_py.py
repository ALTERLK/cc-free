"""cc-free.py (the macOS / Linux twin of cc-free.ps1): every refusal, the environment it hands the engine, and procs.py.

Offline and free: no engine runs (prepare() stops before the exec), the egress guard is faked. The launcher logic is
plain Python, so these tests run on Windows too."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from ccgui import procs  # noqa: E402
from ccgui.config import Config  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
RUN = os.path.join(REPO, "gui", "testkit", "run")
_spec = importlib.util.spec_from_file_location("ccfree_launcher", os.path.join(REPO, "cc-free.py"))
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)

GOOD = "BASE_URL=http://127.0.0.1:4010\nAUTH_TOKEN=fake-local-token\nMODEL=normal\nALLOWED_HOSTS=127.0.0.1\n"


def fake_guard(url, token):
    return 4011


class Root:
    """A throw-away cc-free root with endpoint.env, profiles.json and a fake installed engine."""

    def __init__(self, env_text=GOOD, version="2.1.332"):
        os.makedirs(RUN, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="lp-", dir=RUN)
        self.write("endpoint.env", env_text)
        self.write("profiles.json", json.dumps({"profiles": {"normal": {}, "glm": {}}}))
        if version:
            self.engine(version)
            self.write(os.path.join("engines", "active.json"), json.dumps({"active": version}))

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p

    def engine(self, v):
        return self.write(os.path.join("engines", v, "node_modules", ".bin", "claude"), "#!/bin/sh\n")

    def prepare(self, env=None, argv=(), guard=fake_guard):
        base = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")}
        base.update(env or {})
        return L.prepare(list(argv), environ=base, root=self.root, probe_egress=guard)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Refusals(unittest.TestCase):
    def setUp(self):
        self.r = Root()

    def tearDown(self):
        self.r.close()

    def refused(self, needle, **kw):
        with self.assertRaises(L.Refuse) as cm:
            self.r.prepare(**kw)
        self.assertIn(needle, str(cm.exception))

    def test_missing_env_file(self):
        os.remove(os.path.join(self.r.root, "endpoint.env"))
        self.refused("missing endpoint.env")

    def test_each_required_key(self):
        for k in L.REQUIRED:
            lines = [x for x in GOOD.splitlines() if not x.startswith(k + "=")] + [k + "="]
            self.r.write("endpoint.env", "\n".join(lines) + "\n")
            self.refused(k + " is empty")

    def test_plain_http_only_on_loopback(self):
        self.r.write("endpoint.env", GOOD.replace("http://127.0.0.1:4010", "http://example.com").replace(
            "ALLOWED_HOSTS=127.0.0.1", "ALLOWED_HOSTS=example.com"))
        self.refused("must be https")

    def test_anthropic_hosts_always_refused(self):
        for h in ("api.anthropic.com", "anthropic.com", "claude.ai", "x.claude.com", "API.ANTHROPIC.COM"):
            self.r.write("endpoint.env", "BASE_URL=https://%s\nAUTH_TOKEN=t\nMODEL=m\nALLOWED_HOSTS=%s\n" % (h, h))
            self.refused("Anthropic host")

    def test_host_must_be_listed(self):
        self.r.write("endpoint.env", "BASE_URL=https://api.example.com\nAUTH_TOKEN=t\nMODEL=m\nALLOWED_HOSTS=other.com\n")
        self.refused("not in ALLOWED_HOSTS")

    def test_bad_urls(self):
        for u in ("not a url", "ftp://127.0.0.1", "https://", "https://h:99999"):
            self.r.write("endpoint.env", "BASE_URL=%s\nAUTH_TOKEN=t\nMODEL=m\nALLOWED_HOSTS=h,127.0.0.1\n" % u)
            self.refused("BASE_URL")

    def test_profile_rules(self):
        self.refused("not a valid profile id", env={"CC_FREE_PROFILE": "Bad Id"})
        self.refused("not defined", env={"CC_FREE_PROFILE": "nope"})
        os.remove(os.path.join(self.r.root, "profiles.json"))
        self.refused("profiles.json is missing", env={"CC_FREE_PROFILE": "glm"})

    def test_env_and_home_only_inside_root(self):
        outside = tempfile.mkdtemp()
        try:
            self.refused("CC_FREE_ENV must point inside", env={"CC_FREE_ENV": os.path.join(outside, "x.env")})
            self.refused("CC_FREE_HOME must point inside", env={"CC_FREE_HOME": outside})
            self.refused("CC_FREE_HOME must point inside", env={"CC_FREE_HOME": self.r.root})      # the root itself
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_home_not_through_a_link_out_of_the_root(self):
        outside = tempfile.mkdtemp()
        try:
            link = os.path.join(self.r.root, "escape")
            try:
                os.symlink(outside, link)
            except OSError:
                self.skipTest("Windows needs Developer Mode or administrator rights to create symlinks")
            self.refused("CC_FREE_HOME must point inside", env={"CC_FREE_HOME": os.path.join(link, "h")})
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_no_guard_no_engine(self):
        def down(url, token):
            raise L.Refuse("the gateway's egress guard does not answer")
        self.refused("egress guard", guard=down)

    def test_guard_unreachable_for_real(self):
        self.r.write("endpoint.env", GOOD.replace("4010", "1"))            # nothing listens on port 1
        self.refused("egress guard", guard=L.egress_port)

    def test_engine_rules(self):
        self.refused("not valid", env={"CC_FREE_ENGINE": "../x"})
        self.refused("not installed", env={"CC_FREE_ENGINE": "9.9.9"})
        self.r.write(os.path.join("engines", "active.json"), "{nope")
        self.refused("not valid JSON")
        self.r.write(os.path.join("engines", "active.json"), json.dumps({"active": ""}))
        self.refused("names no engine")


class Environment(unittest.TestCase):
    def setUp(self):
        self.r = Root()

    def tearDown(self):
        self.r.close()

    def test_inherited_variables_go(self):
        env = {"ANTHROPIC_API_KEY": "x", "anthropic_base_url": "y", "CLAUDE_CONFIG_DIR": "/elsewhere",
               "ClaudeX": "z", "DISABLE_X": "1", "MAX_THINKING_TOKENS": "9", "MCP_TIMEOUT": "1", "API_TIMEOUT_MS": "1",
               "CLAUDE_CODE_GIT_BASH_PATH": "/bin/bash", "KEEP_ME": "yes"}
        prog, argv, out, cwd, note = self.r.prepare(env=env, argv=["-p", "hi"])
        for k in ("ANTHROPIC_API_KEY", "anthropic_base_url", "ClaudeX", "DISABLE_X", "MAX_THINKING_TOKENS", "MCP_TIMEOUT",
                  "API_TIMEOUT_MS", "CLAUDE_CODE_GIT_BASH_PATH"):
            self.assertNotIn(k, out)
        self.assertEqual(out["KEEP_ME"], "yes")
        self.assertEqual(out["CLAUDE_CONFIG_DIR"], os.path.join(os.path.expanduser("~"), ".cc-free"))
        self.assertEqual(out["ANTHROPIC_BASE_URL"], "http://127.0.0.1:4010")
        self.assertEqual(out["ANTHROPIC_MODEL"], "normal")
        self.assertEqual(out["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "normal")
        self.assertEqual(out["HTTPS_PROXY"], "http://127.0.0.1:4011")
        self.assertEqual(out["https_proxy"], "http://127.0.0.1:4011")
        self.assertEqual(out["DISABLE_TELEMETRY"], "1")
        self.assertEqual(out["DISABLE_AUTOUPDATER"], "1")
        self.assertEqual(out["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertIn("127.0.0.1", out["NO_PROXY"])
        self.assertNotIn("CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING", out)
        self.assertEqual(argv, [prog, "-p", "hi"])
        self.assertTrue(prog.endswith(os.path.join("engines", "2.1.332", "node_modules", ".bin", "claude")))
        self.assertEqual(cwd, os.path.join(self.r.root, "work"))
        self.assertNotIn("fake-local-token", note)                     # the token is never printed
        self.assertIn("engine = 2.1.332", note)

    def test_no_proxy_is_appended(self):
        _, _, out, _, _ = self.r.prepare(env={"NO_PROXY": "corp.local"})
        self.assertEqual(out["NO_PROXY"], "corp.local,127.0.0.1,localhost")

    def test_profile_and_switches(self):
        tmp = os.path.join(self.r.root, "tmp")
        os.makedirs(tmp)
        home = os.path.join(self.r.root, "home")
        cwd = os.path.join(self.r.root, "work", "p")
        os.makedirs(cwd)
        _, _, out, got_cwd, note = self.r.prepare(env={
            "CC_FREE_PROFILE": "glm", "CC_FREE_FILE_CHECKPOINTS": "1", "CC_FREE_TMPDIR": tmp, "CC_FREE_HOME": home,
            "CC_FREE_CWD": cwd, "CC_FREE_ENV": os.path.join(self.r.root, "endpoint.env")})
        self.assertEqual(out["ANTHROPIC_MODEL"], "glm")
        self.assertEqual(out["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "glm")
        self.assertEqual(out["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"], "true")
        self.assertEqual(out["CLAUDE_CODE_TMPDIR"], tmp)
        self.assertEqual(out["CLAUDE_CONFIG_DIR"], os.path.abspath(home))
        self.assertTrue(os.path.isdir(home))
        self.assertEqual(os.path.realpath(got_cwd), os.path.realpath(cwd))
        self.assertIn("profile = glm", note)

    def test_cwd_outside_root_is_ignored(self):
        _, _, _, cwd, _ = self.r.prepare(env={"CC_FREE_CWD": tempfile.gettempdir()})
        self.assertEqual(cwd, os.path.join(self.r.root, "work"))

    def test_relative_tmpdir_is_ignored(self):
        _, _, out, _, _ = self.r.prepare(env={"CC_FREE_TMPDIR": "tmp"})
        self.assertNotIn("CLAUDE_CODE_TMPDIR", out)

    def test_other_installed_engine(self):
        self.r.engine("2.1.400")
        prog, _, _, _, note = self.r.prepare(env={"CC_FREE_ENGINE": "2.1.400"})
        self.assertIn(os.path.join("engines", "2.1.400"), prog)
        self.assertIn("engine = 2.1.400", note)

    def test_legacy_app_folder(self):
        os.remove(os.path.join(self.r.root, "engines", "active.json"))
        self.r.write(os.path.join("app", "node_modules", ".bin", "claude"), "#!/bin/sh\n")
        prog, _, _, _, _ = self.r.prepare()
        self.assertIn(os.path.join(self.r.root, "app"), prog)

    def test_ipv6_loopback(self):
        self.r.write("endpoint.env", GOOD.replace("127.0.0.1:4010", "[::1]:4010").replace("ALLOWED_HOSTS=127.0.0.1",
                                                                                         "ALLOWED_HOSTS=[::1]"))
        self.r.prepare()

    def test_quotes_and_comments(self):
        self.r.write("endpoint.env", "# c\n\nBASE_URL='http://127.0.0.1:4010'\nAUTH_TOKEN=\"t\"\nMODEL=m\n"
                                     "ALLOWED_HOSTS= 127.0.0.1 , x\njunk line\n")
        _, _, out, _, _ = self.r.prepare()
        self.assertEqual(out["ANTHROPIC_AUTH_TOKEN"], "t")


class Pages(unittest.TestCase):
    """server.Pages: the open cc-free pages, which the macOS launcher uses to see that every window has closed."""

    def test_touch_bye_and_stale(self):
        from ccgui.server import Pages as P
        now = [1000.0]
        pg = P(stale=60, clock=lambda: now[0])
        self.assertEqual(pg.status()["live"], 0)
        self.assertFalse(pg.status()["ever"])
        for bad in (None, "", "short", "x" * 65, "bad id!", 12):
            pg.touch(bad)
        self.assertEqual(pg.live(), 0, "only well-formed ids count")
        pg.touch("pageaaaaaaaa")
        pg.touch("pagebbbbbbbb")
        self.assertEqual(pg.live(), 2)
        pg.bye("pageaaaaaaaa")
        self.assertEqual(pg.live(), 1)
        now[0] += 61                                    # silent for longer than `stale`: gone
        self.assertEqual(pg.status(), {"live": 0, "ever": True, "t": now[0], "hits": 0, "denied": 0})
        pg.hit()
        pg.hit(denied=True)
        self.assertEqual((pg.status()["hits"], pg.status()["denied"]), (2, 1), "what reached the backend, for the log")

    def test_many_ids_are_capped(self):
        from ccgui.server import Pages as P
        pg = P()
        for i in range(500):
            pg.touch("page%08d" % i)
        self.assertEqual(pg.live(), 200)


@unittest.skipIf(os.name == "nt", "cc-free.ps1 is the launcher on Windows")
class Process(unittest.TestCase):
    def test_refusal_exit_code_and_no_secret(self):
        r = Root(env_text=GOOD.replace("MODEL=normal", "MODEL="))
        try:
            env = {"PATH": "/usr/bin:/bin", "CC_FREE_ENV": os.path.join(r.root, "endpoint.env")}
            p = subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(REPO, "cc-free.py")], env=env,
                               capture_output=True, text=True, timeout=30)
            # CC_FREE_ENV outside the real root is refused before the file is even read
            self.assertEqual(p.returncode, 2)
            self.assertIn("cc-free:", p.stderr)
            self.assertNotIn("fake-local-token", p.stderr + p.stdout)
        finally:
            r.close()

    def test_engine_prefix(self):
        c = Config(root=REPO)
        self.assertEqual(c.engine_prefix()[-1], os.path.join(REPO, "cc-free.py"))
        self.assertIn("-I", c.engine_prefix())


@unittest.skipIf(os.name == "nt", "POSIX process groups")
class Procs(unittest.TestCase):
    def test_kill_tree_ends_the_whole_group(self):
        # a parent that starts a grandchild, both in the group spawn_kw() gives it
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); " \
               "print('up', flush=True); time.sleep(60)"
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, **procs.spawn_kw())
        self.assertEqual(p.stdout.readline().strip(), "up")
        self.assertEqual(os.getpgid(p.pid), p.pid)
        self.assertNotEqual(os.getpgid(p.pid), os.getpgrp())
        t0 = time.time()
        procs.kill_tree(p.pid)
        p.wait(10)
        end = time.time() + 5
        while time.time() < end and procs._group_alive(p.pid):
            time.sleep(0.05)
        self.assertFalse(procs._group_alive(p.pid), "the grandchild went too")
        self.assertLess(time.time() - t0, 8)
        p.stdout.close()

    def test_kill_tree_never_signals_our_own_group(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])     # same group as us
        try:
            procs.kill_tree(p.pid, grace=0.5)
            self.assertIsNotNone(p.wait(10))          # it went, and we are still here to see it
        finally:
            if p.poll() is None:
                p.kill()

    def test_sigterm_is_tried_first(self):
        code = "import signal,sys,time; signal.signal(signal.SIGTERM, lambda *a: sys.exit(7)); print('up', flush=True); time.sleep(60)"
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, **procs.spawn_kw())
        p.stdout.readline()
        procs.kill_tree(p.pid)
        self.assertEqual(p.wait(10), 7)
        p.stdout.close()

    def test_pid_alive(self):
        self.assertTrue(procs.pid_alive(os.getpid()))
        self.assertFalse(procs.pid_alive(0))
        self.assertFalse(procs.pid_alive("x"))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(procs.pid_alive(p.pid))

    def test_kill_gone_pid_is_quiet(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"], **procs.spawn_kw())
        p.wait()
        procs.kill_tree(p.pid)
        procs.kill_tree(None)


if __name__ == "__main__":
    unittest.main()
