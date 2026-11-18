"""Engine versions side by side, and one-click upgrades (DESIGN 9p).

Layout, all inside the cc-free root and ignored by git:
    engines\\<version>\\node_modules\\.bin\\claude.cmd   one npm install per version, never changed afterwards
    engines\\active.json       {"active": "2.1.332", "previous": "2.1.328"}: cc-free.ps1 reads "active" at every launch
    engines\\checks\\<version>\\  the compatibility check of that version (report.json, logs\\, results\\)
    app\\                      the original install, from before engines\\ existed: moved to engines\\<its version> at start-up

An upgrade never touches the version in use: the new one is installed next to it, checked for free with the fake model
(gui\\tools\\engine_check.py), and only a click switches. New conversations then start on the new engine; conversations
already open keep the engine they run on until it restarts. The previous version stays installed, so going back is one
click as well; older ones are deleted. The engine's own auto-updater is off (cc-free.ps1), so versions change only here.

DESIGN 9r on top: a version switched to is on trial for its first TRIAL_STARTS engine starts - TRIAL_FAILS failed starts in
a row and cc-free goes back to the previous version by itself and marks this one "不建议"; a version whose check failed
only in partial features can be switched to with those features paused (active.json "paused"); engines\\state.json keeps
the skipped / not-recommended versions and the once-a-day look at npm for a newer version.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from .procs import WINDOWS, kill_tree, run_kw, spawn_kw

PACKAGE = "@anthropic-ai/claude-code"
CHANGELOG = "https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md"
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,6}$")
# npm's launcher for the engine: claude.cmd on Windows, claude (a link / script) on macOS and Linux
CLAUDE_CMD = os.path.join("node_modules", ".bin", "claude.cmd" if WINDOWS else "claude")
NPM_TIMEOUT = 60                 # npm view
INSTALL_TIMEOUT = 1800           # npm install (about 400 MB)
TRIAL_STARTS = 3                 # engine starts a newly switched-to version must get through
TRIAL_FAILS = 2                  # failed starts in a row that send cc-free back to the previous version
CHECK_EVERY = 24 * 3600          # the look at npm for a newer version, at most this often


class EngineError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def vkey(v):
    return tuple(int(x) for x in v.split("."))


def valid(v):
    return isinstance(v, str) and bool(VERSION_RE.match(v))


def _check_version(v):
    if not valid(v):
        raise EngineError("bad_version", "版本号的格式不对（应该像 2.1.332）")
    return v


def find_npm():
    for n in ("npm.cmd", "npm") if WINDOWS else ("npm",):
        p = shutil.which(n)
        if p:
            return p
    if not WINDOWS:              # started from Finder / a .command file the PATH may not have Homebrew's folders yet
        for d in ("/opt/homebrew/bin", "/usr/local/bin"):
            p = os.path.join(d, "npm")
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def in_use(folder, run=subprocess.run):
    """POSIX: is a process running from inside `folder` (an engine of this version)? Windows does not need this: a
    running engine locks its folder, so renaming it away fails by itself. On macOS a rename would succeed, so the
    process list (`ps`) is asked instead; when it can not be read the folder counts as in use (never delete blindly)."""
    if WINDOWS:
        return False
    try:
        r = run(["ps", "-axo", "command="], capture_output=True, text=True, errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode != 0:
        return True
    want = os.path.realpath(folder).rstrip(os.sep) + os.sep
    plain = os.path.abspath(folder).rstrip(os.sep) + os.sep
    return any(want in line or plain in line for line in (r.stdout or "").splitlines())


def _pkg_version(folder):
    try:
        with open(os.path.join(folder, "node_modules", "@anthropic-ai", "claude-code", "package.json"), encoding="utf-8") as f:
            v = json.load(f).get("version")
        return v if valid(v) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _size(folder):
    n = 0
    for dp, _dn, fn in os.walk(folder):
        for f in fn:
            try:
                n += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return n


class Engines:
    """The installed engine versions of one cc-free root. State lives on disk only, so the GUI and upgrade-engine.bat
    always see the same thing."""

    def __init__(self, root, npm=None, run=subprocess.run):
        self.root = os.path.abspath(root)
        self.dir = os.path.join(self.root, "engines")
        self.active_file = os.path.join(self.dir, "active.json")
        self.checks = os.path.join(self.dir, "checks")
        self.prefs_file = os.path.join(self.dir, "state.json")
        self.legacy = os.path.join(self.root, "app")
        self._npm = npm
        self._run = run
        self._mu = threading.RLock()

    # ---------------------------------------------------------------- what is installed
    def path(self, v):
        return os.path.join(self.dir, _check_version(v))

    def is_installed(self, v):
        return valid(v) and os.path.isfile(os.path.join(self.dir, v, CLAUDE_CMD))

    def installed(self):
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        return sorted((n for n in names if self.is_installed(n)), key=vkey)

    def legacy_version(self):
        """The version in app\\ (the original install), or None."""
        if os.path.isfile(os.path.join(self.legacy, CLAUDE_CMD)):
            return _pkg_version(self.legacy)
        return None

    def state(self):
        """{"active", "previous"} as cc-free.ps1 sees it: engines\\active.json, else the original install in app\\."""
        d = _read_json(self.active_file)
        if d is not None:
            a, p = d.get("active"), d.get("previous")
            t = d.get("trial") if isinstance(d.get("trial"), dict) and d["trial"].get("version") == a else None
            paused = [x for x in (d.get("paused") or []) if isinstance(x, str)]
            return {"active": a if valid(a) else None, "previous": p if valid(p) and p != a else None, "legacy": False,
                    "trial": t, "paused": paused}
        return {"active": self.legacy_version(), "previous": None, "legacy": True, "trial": None, "paused": []}

    def active(self):
        return self.state()["active"]

    def migrate_legacy(self):
        """Move app\\ to engines\\<its version> and point active.json at it. Run at start-up, before any engine of ours
        runs: a running engine (say cc-free.bat in a terminal) locks the folder, and then this just tries again next time.
        -> what happened, for the log."""
        if os.path.exists(self.active_file):
            return {"moved": False, "why": "already"}
        v = self.legacy_version()
        if not v:
            return {"moved": False, "why": "no_legacy"}
        target = os.path.join(self.dir, v)
        if os.path.exists(target):
            return {"moved": False, "why": "target_exists"}
        os.makedirs(self.dir, exist_ok=True)
        if in_use(self.legacy, self._run):
            return {"moved": False, "why": "in_use", "error": "an engine is running from it"}
        try:
            os.rename(self.legacy, target)
        except OSError as e:
            return {"moved": False, "why": "in_use", "error": str(e)}
        try:
            _write_json(self.active_file, {"active": v})
        except OSError as e:
            os.rename(target, self.legacy)                 # without active.json cc-free.ps1 looks in app\ again
            return {"moved": False, "why": "write_failed", "error": str(e)}
        return {"moved": True, "version": v}

    def job_running(self):
        """Is an upgrade job (of any process) holding engines\\.job.lock?"""
        try:
            with open(os.path.join(self.dir, ".job.lock"), encoding="utf-8") as f:
                pid = int(f.read().strip() or 0)
        except (OSError, ValueError):
            return False
        return bool(pid) and _alive(pid)

    def report(self, v):
        return _read_json(os.path.join(self.checks, _check_version(v), "report.json"))

    def view(self):
        st = self.state()
        out = []
        vers = self.installed()
        if st["legacy"] and st["active"] and st["active"] not in vers:
            vers = [st["active"]] + vers
        pr = self.prefs()
        for v in vers:
            r = self.report(v) or {}
            out.append({"version": v, "active": v == st["active"], "previous": v == st["previous"],
                        "legacy": st["legacy"] and v == st["active"], "bad": pr["bad"].get(v), "skipped": v in pr["skip"],
                        "check": {k: r.get(k) for k in ("verdict", "finished", "baseline", "summary", "pauses")}
                        if r.get("finished") else None})
        return {"active": st["active"], "previous": st["previous"], "legacy": st["legacy"], "installed": out,
                "trial": st["trial"], "paused": st["paused"], "update": self.update_hint(),
                "prefs": {k: pr[k] for k in ("auto_check", "last_check", "latest", "skip")},
                "npm": bool(self.npm()), "package": PACKAGE, "changelog": CHANGELOG}

    # ---------------------------------------------------------------- skipped / not recommended / the daily look at npm
    def prefs(self):
        d = _read_json(self.prefs_file) or {}
        bad = d.get("bad") if isinstance(d.get("bad"), dict) else {}
        return {"skip": [v for v in (d.get("skip") or []) if valid(v)], "bad": {k: str(v) for k, v in bad.items() if valid(k)},
                "auto_check": d.get("auto_check", True) is not False, "last_check": d.get("last_check"),
                "latest": d.get("latest") if valid(d.get("latest")) else None}

    def _set_prefs(self, **kw):
        with self._mu:
            d = _read_json(self.prefs_file) or {}
            d.update(kw)
            os.makedirs(self.dir, exist_ok=True)
            _write_json(self.prefs_file, d)
            return self.prefs()

    def skip(self, v, on=True):
        """"跳过这个版本": the newer-version hint stays quiet about v (a later version is offered again)."""
        _check_version(v)
        cur = [x for x in self.prefs()["skip"] if x != v]
        return self._set_prefs(skip=sorted(cur + ([v] if on else []), key=vkey)[-20:])

    def mark_bad(self, v, why):
        pr = self.prefs()
        pr["bad"][_check_version(v)] = why
        return self._set_prefs(bad=pr["bad"])

    def set_auto_check(self, on):
        return self._set_prefs(auto_check=bool(on))

    def update_hint(self):
        """The newer version worth offering, from the last look at npm: newer than the one in use, not skipped, not marked
        not recommended. -> version or None."""
        pr, act = self.prefs(), self.active()
        v = pr["latest"]
        if not (v and act and valid(act) and vkey(v) > vkey(act)) or v in pr["skip"] or v in pr["bad"]:
            return None
        return v

    def daily_check(self, now=None):
        """At most once every CHECK_EVERY seconds (and only with auto_check on): ask npm for the latest version. Only
        npm is asked, never anything of Anthropic's. -> the hint (update_hint), never raises."""
        now = time.time() if now is None else now
        pr = self.prefs()
        if not pr["auto_check"] or not self.npm() or (pr["last_check"] and now - pr["last_check"] < CHECK_EVERY):
            return self.update_hint()
        try:
            info = self.latest()
            self._set_prefs(last_check=now, latest=info.get("latest"))
        except EngineError:
            self._set_prefs(last_check=now)
        return self.update_hint()

    # ---------------------------------------------------------------- the trial of a newly switched-to version
    def record_start(self, v, ok):
        """An engine of version v finished starting (ok) or died before it was ready (not ok). Only the version on trial
        counts. -> a sentence for the conversation when cc-free went back to the previous version, else None."""
        if not valid(v):
            return None
        with self._mu:
            d = _read_json(self.active_file) or {}
            t = d.get("trial")
            if not isinstance(t, dict) or t.get("version") != v or d.get("active") != v:
                return None
            if ok:
                t["starts"] = int(t.get("starts") or 0) + 1
                t["fails"] = 0
                if t["starts"] >= TRIAL_STARTS:
                    d.pop("trial", None)
                else:
                    d["trial"] = t
                _write_json(self.active_file, d)
                return None
            t["fails"] = int(t.get("fails") or 0) + 1
            prev = d.get("previous")
            if t["fails"] < TRIAL_FAILS or not (valid(prev) and self.is_installed(prev)):
                d["trial"] = t
                _write_json(self.active_file, d)
                return None
            self.mark_bad(v, "连续 %d 次没能启动，已自动退回 %s" % (t["fails"], prev))
            _write_json(self.active_file, {"active": prev, "previous": v})
        return "引擎 %s 连续 %d 次没能启动，cc-free 已自动退回 %s（这个版本已标成“不建议”）。再开一次对话就是 %s。" % (
            v, TRIAL_FAILS, prev, prev)

    # ---------------------------------------------------------------- npm
    def npm(self):
        if self._npm is None:
            self._npm = find_npm() or ""
        return self._npm

    def _npm_or_fail(self):
        n = self.npm()
        if not n:
            raise EngineError("no_npm", "没找到 npm：先安装 Node.js（https://nodejs.org），再重开 cc-free", 503)
        return n

    def _npm_env(self):
        env = {k: v for k, v in os.environ.items() if not (k.startswith("ANTHROPIC_") or k.startswith("CLAUDE"))}
        env["npm_config_cache"] = os.path.join(self.root, "npm-cache")
        env["npm_config_update_notifier"] = "false"
        env["npm_config_fund"] = "false"
        env["npm_config_audit"] = "false"
        return env

    def latest(self):
        """Ask the npm registry which versions exist (free; no key). -> {"latest", "newer": [...], "active"}"""
        npm = self._npm_or_fail()
        try:
            r = self._run([npm, "view", PACKAGE, "versions", "dist-tags.latest", "--json"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=NPM_TIMEOUT, env=self._npm_env(),
                          cwd=self.root, **run_kw())
        except subprocess.TimeoutExpired:
            raise EngineError("npm_timeout", "npm 一分钟没有回应：检查一下网络（或 npm 的代理设置）", 504)
        except OSError as e:
            raise EngineError("npm_failed", "npm 没能运行：%s" % e, 502)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
            raise EngineError("npm_failed", "npm 查询失败：%s" % tail[0][:200], 502)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            raise EngineError("npm_failed", "npm 的回答看不懂", 502)
        vers = [v for v in (d.get("versions") or []) if valid(v)]
        latest = d.get("dist-tags.latest")
        if not valid(latest):
            latest = max(vers, key=vkey) if vers else None
        act = self.active()
        newer = sorted((v for v in vers if act is None or vkey(v) > vkey(act)), key=vkey)
        if latest:
            newer = [v for v in newer if vkey(v) <= vkey(latest)]
        return {"latest": latest, "newer": newer, "active": act, "changelog": CHANGELOG}

    def install(self, v, log_path=None, on_proc=None):
        """npm install of exactly version v into engines\\<v> (through a staging folder, so a half-done install is never
        a version). The registry's integrity hashes are checked by npm itself. -> the folder."""
        _check_version(v)
        if self.is_installed(v):
            return self.path(v)
        npm = self._npm_or_fail()
        os.makedirs(self.dir, exist_ok=True)
        stage = os.path.join(self.dir, ".staging-" + v)
        shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(stage)
        with open(os.path.join(stage, "package.json"), "w", encoding="utf-8") as f:
            json.dump({"private": True, "dependencies": {PACKAGE: v}}, f)
        log = open(log_path, "a", encoding="utf-8") if log_path else subprocess.DEVNULL
        try:
            p = subprocess.Popen([npm, "install", "--prefix", stage, "--save-exact", "--no-audit", "--no-fund", PACKAGE + "@" + v],
                                 stdout=log, stderr=subprocess.STDOUT, env=self._npm_env(), cwd=stage,
                                 **spawn_kw())
            if on_proc:
                on_proc(p)
            try:
                code = p.wait(INSTALL_TIMEOUT)
            except subprocess.TimeoutExpired:
                p.kill()
                raise EngineError("install_timeout", "安装超过 30 分钟还没完成，已停止", 504)
        finally:
            if log is not subprocess.DEVNULL:
                log.close()
        if code != 0:
            shutil.rmtree(stage, ignore_errors=True)
            raise EngineError("install_failed", "npm 安装失败（退出码 %s），详情见安装日志" % code, 502)
        got = _pkg_version(stage)
        if got != v or not os.path.isfile(os.path.join(stage, CLAUDE_CMD)):
            shutil.rmtree(stage, ignore_errors=True)
            raise EngineError("install_bad", "装好的不是 %s（得到 %s），已删掉" % (v, got or "?"), 502)
        os.rename(stage, os.path.join(self.dir, v))
        return self.path(v)

    # ---------------------------------------------------------------- switching
    def activate(self, v, trial=True, paused=None):
        """Point active.json at an installed version; the one in use so far becomes "previous". A version switched to
        is on trial (record_start), unless it is the previous one (going back); paused = capabilities to switch off
        (a version whose check failed in those features only). -> the new state."""
        _check_version(v)
        if not self.is_installed(v):
            raise EngineError("not_installed", "版本 %s 没有安装" % v, 404)
        if self.job_running():
            raise EngineError("busy", "升级任务还在进行（可能在另一个窗口或升级脚本 upgrade-engine 里），等它结束再切换", 409)
        st = self.state()
        if st["legacy"] and st["active"]:
            raise EngineError("legacy", "原来的引擎还在 app\\ 里，cc-free 下次启动时会搬到 engines\\：重开 cc-free 后再切换", 409)
        prev = st["active"] if st["active"] and st["active"] != v else st["previous"]
        back = v == st["previous"]
        doc = {"active": v, "previous": prev} if prev and prev != v else {"active": v}
        if trial and not back and st["active"] and st["active"] != v:
            doc["trial"] = {"version": v, "starts": 0, "fails": 0, "since": time.time()}
        if paused:
            doc["paused"] = sorted({str(x) for x in paused})
        with self._mu:
            os.makedirs(self.dir, exist_ok=True)
            _write_json(self.active_file, doc)
        self.prune()
        return self.state()

    def switch(self, v, degrade=False, force=False):
        """A switch by the rules (DESIGN 9p, 9r), for the page and upgrade-engine.bat alike: the previous version (going
        back) always; else only a checked one. "fail" (a core feature or a flag cc-free uses is broken) never; "partial"
        only with degrade, which pauses the features that failed; force skips the check, never a "fail"."""
        st = self.state()
        if v == st["previous"] and self.is_installed(v):
            return self.activate(v, trial=False)
        r = self.report(v) if valid(v) and self.is_installed(v) else None
        verdict = (r or {}).get("verdict") if (r or {}).get("finished") else None
        if verdict == "fail":
            raise EngineError("check_failed", "这个版本的核心检查没通过，不能切换：" + (r.get("summary") or ""), 409)
        if verdict is None and not force:
            raise EngineError("unchecked", "这个版本还没检查过：先检查，再切换", 409)
        if verdict == "partial":
            if not degrade and not force:
                raise EngineError("partial", "这个版本有局部功能没通过：要切换的话，那些功能会先暂停（%s）" % (r.get("summary") or ""), 409)
            return self.activate(v, paused=r.get("pauses") or [])
        return self.activate(v)

    def rollback(self):
        st = self.state()
        if not st["previous"]:
            raise EngineError("no_previous", "没有可以回到的上一个版本", 409)
        return self.activate(st["previous"], trial=False)

    def prune(self):
        """Delete versions OLDER than both the active and the previous one (and their checks), plus leftovers of a stopped
        install. A newer version not switched to yet (installed and checked, waiting for the click) stays. A version still
        running somewhere cannot be renamed away, so it is skipped and goes next time. -> the versions deleted."""
        st = self.state()
        keep = {v for v in (st["active"], st["previous"]) if v}
        floor = min((vkey(v) for v in keep), default=None)
        bad = self.prefs()["bad"]                      # a not-recommended version stays until a newer one is in use
        gone = []
        try:
            names = os.listdir(self.dir)
        except OSError:
            return gone
        for n in names:
            p = os.path.join(self.dir, n)
            if n.startswith(".staging-") or n.startswith(".trash-"):
                shutil.rmtree(p, ignore_errors=True)
                continue
            if not valid(n) or n in keep or floor is None or vkey(n) >= floor or not os.path.isdir(p):
                continue
            if n in bad and st["active"] and vkey(st["active"]) <= vkey(n):
                continue
            if in_use(p, self._run):                   # macOS: a running engine does not lock its folder
                continue
            trash = os.path.join(self.dir, ".trash-%s-%d" % (n, int(time.time() * 1000)))
            try:
                os.rename(p, trash)                    # all or nothing: a running engine's folder is never half deleted
            except OSError:
                continue
            shutil.rmtree(trash, ignore_errors=True)
            shutil.rmtree(os.path.join(self.checks, n), ignore_errors=True)
            gone.append(n)
        return gone


# -------------------------------------------------------------------- the one upgrade job at a time

def _python():
    """python.exe for the check (pythonw.exe has no console streams of its own)."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        alt = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(alt):
            return alt
    return exe


def _kill_tree(p):
    try:
        kill_tree(p.pid)
    except Exception:            # noqa: BLE001
        try:
            p.kill()
        except OSError:
            pass


class Job:
    """Install (if needed) -> check the version in use first if it has no check yet (that check is the baseline) ->
    check the new version against it. Runs in a thread; the steps' processes can be stopped. One job per cc-free root:
    a lock file keeps upgrade-engine.bat and the GUI from running two at once."""

    def __init__(self, engines, check_cmd=None):
        self.e = engines
        self.check_cmd = check_cmd or self._default_check_cmd
        self.lock_path = os.path.join(engines.dir, ".job.lock")
        self.state = None
        self.proc = None
        self.cancelled = False
        self.mu = threading.Lock()
        self.thread = None

    def _default_check_cmd(self, v, baseline, out, rerun=False):
        tool = os.path.join(self.e.root, "gui", "tools", "engine_check.py")
        cmd = [_python(), "-I", "-X", "utf8", tool, "--version", v, "--out", out]
        return cmd + (["--baseline", baseline] if baseline else []) + (["--rerun-failed"] if rerun else [])

    def view(self):
        with self.mu:
            s = dict(self.state) if self.state else None
        if s and s.get("check_out") and not s.get("finished"):
            r = _read_json(os.path.join(s["check_out"], "report.json"))
            if r:
                s["progress"] = {k: r.get(k) for k in ("steps", "current", "total")}
        if s:
            s.pop("check_out", None)
        return s

    def busy(self):
        with self.mu:
            return bool(self.state and not self.state.get("finished"))

    def _lock(self):
        os.makedirs(self.e.dir, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                with open(self.lock_path, encoding="utf-8") as f:
                    pid = int(f.read().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _alive(pid):
                raise EngineError("busy", "另一个升级任务正在进行（可能是升级脚本 upgrade-engine）", 409)
            os.remove(self.lock_path)
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)

    def _unlock(self):
        try:
            os.remove(self.lock_path)
        except OSError:
            pass

    def start(self, kind, v, auto=False):
        """kind: "upgrade" (install + checks), "check" (just the check of an installed version) or "recheck" (only the
        steps that failed last time). auto: an upgrade whose check says "pass" is switched to right away (DESIGN 9r)."""
        _check_version(v)
        if kind not in ("upgrade", "check", "recheck"):
            raise EngineError("bad_kind", "不认识的任务")
        if kind == "recheck" and not (self.e.report(v) or {}).get("finished"):
            raise EngineError("no_report", "这个版本还没有检查报告：先完整检查一次", 409)
        if self.busy():
            raise EngineError("busy", "已经有一个升级任务在进行", 409)
        if kind in ("check", "recheck") and not self.e.is_installed(v):
            raise EngineError("not_installed", "版本 %s 没有安装" % v, 404)
        if kind == "upgrade" and v == self.e.active():
            raise EngineError("same", "现在用的就是 %s" % v, 409)
        if self.e.state()["legacy"] and self.e.active():
            raise EngineError("legacy", "原来的引擎还在 app\\ 里，cc-free 下次启动时会搬到 engines\\：重开 cc-free 后再升级", 409)
        if not self.e.is_installed(v):
            self.e._npm_or_fail()
        self._lock()
        with self.mu:
            self.cancelled = False
            self.state = {"kind": kind, "version": v, "step": "start", "started": time.time(), "finished": None,
                          "ok": None, "error": None, "verdict": None, "auto": bool(auto), "switched": False}
        self.thread = threading.Thread(target=self._run, args=(kind, v, bool(auto)), name="engine-job", daemon=True)
        self.thread.start()
        return self.view()

    def cancel(self):
        with self.mu:
            if not self.state or self.state.get("finished"):
                return False
            self.cancelled = True
            p = self.proc
        if p and p.poll() is None:
            _kill_tree(p)
        return True

    def _set(self, **kw):
        with self.mu:
            self.state.update(kw)

    def _check(self, v, baseline, rerun=False):
        out = os.path.join(self.e.checks, v)
        if not rerun:
            shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out, exist_ok=True)
        self._set(check_out=out)
        log = open(os.path.join(out, "check.log"), "a" if rerun else "w", encoding="utf-8")
        cmd = self.check_cmd(v, baseline, out, rerun=True) if rerun else self.check_cmd(v, baseline, out)
        try:
            p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=self.e.root,
                                 **spawn_kw())
            self._own(p)
            code = p.wait()
        finally:
            log.close()
        if self.cancelled:
            raise EngineError("cancelled", "已停止")
        r = self.e.report(v)
        if not r or not r.get("finished"):
            raise EngineError("check_crashed", "兼容检查没有跑完（退出码 %s），详情见 %s" % (code, os.path.join(out, "check.log")), 500)
        return r

    def _run(self, kind, v, auto=False):
        try:
            if kind == "upgrade" and not self.e.is_installed(v):
                self._set(step="install")
                os.makedirs(os.path.join(self.e.checks, v), exist_ok=True)
                self.e.install(v, log_path=os.path.join(self.e.checks, v, "install.log"), on_proc=self._own)
                if self.cancelled:
                    raise EngineError("cancelled", "已停止")
            act = self.e.active()
            base = act if act and act != v and self.e.is_installed(act) else None
            if kind == "recheck":
                base = (self.e.report(v) or {}).get("baseline") or base
            elif base and not self._has_results(base):
                self._set(step="baseline", baseline=base)             # the version in use has never been checked here
                self._check(base, None)
            self._set(step="check", baseline=base)
            r = self._check(v, base, rerun=kind == "recheck")
            self._set(verdict=r.get("verdict"), summary=r.get("summary"), ok=r.get("verdict") in ("pass", "diffs"))
            if auto and kind == "upgrade" and r.get("verdict") == "pass" and not self.cancelled:
                self._set(step="switch")
                self._unlock()                       # activate refuses while a job holds the lock
                self.e.activate(v)
                self._set(switched=True)
        except EngineError as e:
            self._set(ok=False, error=e.message, code=e.code)
        except Exception as e:                     # noqa: BLE001 - reported on the page
            self._set(ok=False, error="%s: %s" % (type(e).__name__, e), code="crashed")
        finally:
            with self.mu:
                self.proc = None
                self.state["finished"] = time.time()
            self._unlock()

    def _own(self, p):
        with self.mu:
            self.proc = p
            late = self.cancelled                     # 停止 was pressed while this process was being started
        if late:
            _kill_tree(p)

    def _has_results(self, v):
        r = self.e.report(v)
        return bool(r and r.get("finished") and os.path.isdir(os.path.join(self.e.checks, v, "results")))

    def stop(self):
        """Backend shutdown: stop a running job (its processes too)."""
        self.cancel()
        if self.thread:
            self.thread.join(10)


def _alive(pid):
    if pid == os.getpid():
        return True
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259                                             # STILL_ACTIVE
    except Exception:            # noqa: BLE001
        return False
