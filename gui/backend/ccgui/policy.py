"""Risk levels for the permission questions the engine asks (G5).

In the GUI modes 自动 and 跳过权限确认 the engine itself stays in its 'manual' mode and the backend answers each of its
permission questions (control_request can_use_tool, PROTOCOL.md section 6) with this module:

    assess(tool, input, ctx) -> Verdict(level, recommend, reason)
    decide(gui_mode, verdict) -> 'allow' | 'deny' | 'ask'

  level  safe       routine work inside the project: read-only commands, edits, tests / builds, the project's own scripts
         uncertain  what we can not call routine: reading or writing outside the project, network, installs, pushes,
                    unknown commands ...  (recommend = which button the card marks 推荐)
         danger     irreversible damage: wiping / partitioning disks, boot, registry and security settings, shutdown,
                    deleting a drive root, the home folder, system folders, the whole project or any folder outside it,
                    force-pushing, changing cc-free itself or the user's own Claude / VS Code
         secret     reading, copying, moving or uploading key files (endpoint.env, the key folder, credentials, ssh keys,
                    browser profiles); refused in every mode

Two flavours of context (PolicyContext.posix): Windows (drive letters, %APPDATA%, Git Bash's /c/... paths) and
macOS / Linux (/Users/..., ~/Library, /System ...), picked from the cc-free root's spelling. Either way paths are kept
Windows-shaped inside this module (backslashes, compared without case - APFS ignores case by default, like NTFS); fs()
turns one back into a real path before the file system is asked or a path leaves this module.

Best effort, not a sandbox: bash, cmd and PowerShell command lines are parsed; what we can not see through falls to
'uncertain' (or 'danger' when it would delete recursively). The hard wall for key files is the engine's own deny rules
(deny_rules(), passed with --settings) plus never letting a project folder contain a key file (cwd_problem()); Bash's
recursive grep / rg inside the project is auto-allowed by the engine and would otherwise read them (PROTOCOL.md 16).
"""
import base64
import fnmatch
import ntpath
import os
import re

SAFE, UNSURE, DANGER, SECRET = "safe", "uncertain", "danger", "secret"
INTERACTIVE_TOOLS = ("AskUserQuestion", "ExitPlanMode")
NULL = "<null>"
DEVICE = "<device>"
PWD_MARK = "\x00PWD\x00"
MAX_SCRIPT = 512 * 1024
MAX_DEPTH = 6


# ---- verdicts ----------------------------------------------------------------------------------------------------------
class Verdict:
    """`backup`: what a command would delete or overwrite inside the project, as (kind, path, pattern, recursive)
    tuples; the session copies those away before it lets the command run, so the change can be undone (the engine's
    own file checkpoints only cover its Edit / Write tools)."""
    __slots__ = ("level", "recommend", "reason", "backup", "confirm")

    def __init__(self, level, recommend, reason, backup=(), confirm=False):
        self.level, self.recommend, self.reason, self.backup = level, recommend, reason, backup
        self.confirm = confirm          # G8: a connector's write action - asked in every mode (自动 / 跳过权限确认 too)

    @property
    def rank(self):
        if self.level == UNSURE:
            return 1 if self.recommend == "allow" else 2
        return {SAFE: 0, DANGER: 3, SECRET: 4}[self.level]

    def as_dict(self):
        d = {"level": self.level, "recommend": self.recommend, "reason": self.reason}
        if self.confirm:
            d["confirm"] = True
        return d

    def __repr__(self):
        return "Verdict(%s/%s: %s)" % (self.level, self.recommend, self.reason)


def safe(reason):
    return Verdict(SAFE, "allow", reason)


def ask(reason):
    return Verdict(UNSURE, "allow", reason)


def ask_no(reason):
    return Verdict(UNSURE, "deny", reason)


def danger(reason):
    return Verdict(DANGER, "deny", reason)


def secret(reason):
    return Verdict(SECRET, "deny", reason)


def worst(verdicts, default=None):
    best = None
    for v in verdicts:
        if v is not None and (best is None or v.rank > best.rank):
            best = v
    return best or default


def decide(mode, verdict):
    """What the backend does with one permission question in GUI mode `mode`: 'allow', 'deny' or 'ask' (show a card)."""
    if verdict.level == SECRET:
        return "deny"
    if getattr(verdict, "confirm", False):
        return "ask"
    if mode == "auto":
        return {SAFE: "allow", DANGER: "deny"}.get(verdict.level, "ask")
    if mode == "skip":
        return "deny" if verdict.level == DANGER else "allow"
    return "ask"


# ---- paths -------------------------------------------------------------------------------------------------------------
_DRIVE_ABS = re.compile(r"^([a-zA-Z]):[\\/]")
_DRIVE_ONLY = re.compile(r"^([a-zA-Z]):$")
_DRIVE_ROOT = re.compile(r"^[a-zA-Z]:\\?$")
_MSYS_DRIVE = re.compile(r"^/(?:(?:mnt|cygdrive)/)?([a-zA-Z])(?=/|$)")
_GLOB_CH = re.compile(r"[*?\[]")
# macOS / Linux: top-level folders whose contents are the system's (deleting or changing them breaks the machine)
_POSIX_SYSTEM_TOP = frozenset(("system", "library", "bin", "sbin", "usr", "etc", "private", "var", "dev", "cores", "opt",
                               "applications", "network", "boot", "lib", "lib64", "proc", "sys", "root", "snap", "srv"))
_POSIX_DRIVE_ROOT = re.compile(r"^\\(?:(?:volumes|mnt|media)\\[^\\]+\\?)?$", re.I)
_SYSTEM_TOP = frozenset(("windows", "program files", "program files (x86)", "programdata", "$recycle.bin",
                         "system volume information", "recovery", "boot", "perflogs", "msocache", "config.msi",
                         "windows.old", "$windows.~bt", "$windows.~ws", "bootmgr", "pagefile.sys", "hiberfil.sys",
                         "swapfile.sys", "efi"))
_DISPOSABLE = frozenset(("node_modules", "build", "dist", "out", "target", "__pycache__", ".pytest_cache", ".mypy_cache",
                         ".ruff_cache", ".tox", ".nox", ".cache", ".parcel-cache", ".next", ".nuxt", ".turbo",
                         ".svelte-kit", "coverage", "htmlcov", ".coverage", "tmp", "temp", ".gradle", "obj", ".eggs",
                         ".venv", "venv", ".ipynb_checkpoints", ".sass-cache", "bower_components", ".angular",
                         ".dart_tool", "cmake-build-debug", "cmake-build-release", "logs", ".hypothesis"))
_DISPOSABLE_PAT = ("*.egg-info", "*.pyc", "*.pyo", "*.log", "*.tmp", "*.o", "*.obj", "*.class", "*.orig", "*.rej",
                   "*.bak", "*~", ".ds_store", "thumbs.db", "*.swp")


def _norm(p):
    return ntpath.normcase(ntpath.normpath(p))


def fs(p):
    """A path of this module (Windows-shaped) as the file system wants it: on macOS / Linux a rooted one ('\\Users\\a')
    is '/Users/a'. Windows paths, markers and None come back unchanged."""
    if os.sep == "/" and isinstance(p, str) and p.startswith("\\") and not p.startswith("\\\\"):
        return p.replace("\\", "/")
    return p


def _real(p):
    return bool(p) and not p.startswith("<")


def _same(a, b):
    return _real(a) and _real(b) and _norm(a) == _norm(b)


def _under(p, base):
    if not (_real(p) and _real(base)):
        return False
    a, b = _norm(p), _norm(base)
    return a == b or a.startswith(b.rstrip("\\") + "\\")


def _under_any(p, bases):
    return any(_under(p, b) for b in bases)


def _relparts(p, base):
    a, b = _norm(p), _norm(base).rstrip("\\")
    rest = a[len(b):].strip("\\")
    return [x for x in rest.split("\\") if x] if rest else []


def _fn(name, pattern):
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def _first_comp(pattern):
    return re.split(r"[\\/]", pattern, 1)[0]


def _is_all(pattern):
    first = _first_comp(pattern)
    return bool(re.fullmatch(r"[*?]+(\.[*?]+)?|\.[*?]+|\*\*", first)) or first in ("{*,.*}", "[!.]*")


def _disposable(name):
    if not name:
        return False
    n = name.lower().rstrip("/\\")
    return n in _DISPOSABLE or any(_fn(n, p) for p in _DISPOSABLE_PAT) or n in (p for p in _DISPOSABLE_PAT)


class Target:
    """A path argument: the static part of the path (absolute; NULL / DEVICE marker; None if unknown) and, for a globbed
    argument, the pattern below it."""
    __slots__ = ("path", "pattern", "label")

    def __init__(self, path, pattern=None, label=""):
        self.path, self.pattern, self.label = path, pattern, label or (path or "")

    def __repr__(self):
        return "Target(%r, %r)" % (self.path, self.pattern)


class PolicyContext:
    """Where things are, for one session: its project folder, cc-free's own folders, key files, the user's home."""

    def __init__(self, project, root, config_home, home=None, env=None, extra_dirs=(), posix=None):
        env = os.environ if env is None else env
        j = ntpath.join
        # macOS / Linux unless the cc-free root is spelled with a drive letter (the Windows machine, and the tests that
        # pin a Windows context so they mean the same on every system)
        self.posix = (not _DRIVE_ABS.match(root or "")) if posix is None else bool(posix)
        if self.posix:
            self._init_posix(project, root, config_home, home, env, extra_dirs)
            return
        self.project = ntpath.normpath(project)
        self.root = ntpath.normpath(root)
        self.config_home = ntpath.normpath(config_home)
        self.home = ntpath.normpath(home or env.get("USERPROFILE") or os.path.expanduser("~"))
        self.appdata = ntpath.normpath(env.get("APPDATA") or j(self.home, "AppData", "Roaming"))
        self.local = ntpath.normpath(env.get("LOCALAPPDATA") or j(self.home, "AppData", "Local"))
        self.temp = ntpath.normpath(env.get("TEMP") or env.get("TMP") or j(self.local, "Temp"))
        self.system_root = ntpath.normpath(env.get("SystemRoot") or env.get("SYSTEMROOT") or r"C:\Windows")
        bash = env.get("CLAUDE_CODE_GIT_BASH_PATH") or ""
        gr = ntpath.dirname(ntpath.dirname(bash)) if bash.lower().endswith("bash.exe") else ""
        self.git_root = ntpath.normpath(gr or r"C:\Program Files\Git")
        self.extra_dirs = tuple(ntpath.normpath(d) for d in extra_dirs or ())
        self.connectors = {}            # G8: {server id: {"name", "readonly"}} of the connectors the session has on
        self.plans = j(self.config_home, "plans")
        h, a, l, r, c = self.home, self.appdata, self.local, self.root, self.config_home
        self.secrets = tuple(ntpath.normpath(x) for x in (
            j(r, "endpoint.env"), j(r, "gui", "edge-profile"), j(c, "keys"), j(c, "gui", "gateway-admin.json"), j(c, ".credentials.json"),
            j(r, "gui", "backend", "token_header.py"),       # G8: it prints a connector's token
            j(h, ".claude", ".credentials.json"), j(h, ".ssh"), j(h, ".aws"), j(h, ".azure"), j(h, ".gnupg"),
            j(h, ".kube"), j(h, ".docker", "config.json"), j(h, ".git-credentials"), j(h, ".netrc"), j(h, "_netrc"),
            j(h, ".npmrc"), j(h, ".pypirc"), j(h, ".config", "gh"), j(h, ".config", "gcloud"), j(a, "GitHub CLI"),
            j(a, "Microsoft", "Credentials"), j(a, "Microsoft", "Protect"), j(l, "Microsoft", "Credentials"),
            j(l, "Microsoft", "Edge", "User Data"), j(l, "Google", "Chrome", "User Data"),
            j(a, "Mozilla", "Firefox", "Profiles")))
        self.protected = tuple(ntpath.normpath(x) for x in (
            r, c, j(h, ".claude"), j(h, ".claude.json"), j(h, ".vscode"), j(a, "Code"), j(a, "Claude"),
            j(l, "Claude-Data"), j(l, "AnthropicClaude")))
        self.exempt = tuple(ntpath.normpath(x) for x in (j(r, "work"), j(r, "trial"), j(r, "gui", "testkit", "run")))
        self.private = tuple(ntpath.normpath(x) for x in (
            j(h, ".claude"), j(h, ".claude.json"), j(a, "Claude"), j(l, "Claude-Data"), j(l, "AnthropicClaude")))
        self.vars = {"HOME": h, "USERPROFILE": h, "TMP": self.temp, "TEMP": self.temp, "TMPDIR": self.temp,
                     "APPDATA": a, "LOCALAPPDATA": l, "PROGRAMFILES": r"C:\Program Files",
                     "PROGRAMFILES(X86)": r"C:\Program Files (x86)", "PROGRAMDATA": r"C:\ProgramData",
                     "SYSTEMROOT": self.system_root, "WINDIR": self.system_root, "SYSTEMDRIVE": self.system_root[:2],
                     "HOMEDRIVE": h[:2], "HOMEPATH": h[2:], "USERNAME": ntpath.basename(h)}
        self.temps = (self.temp,)
        self._markers = None

    def _init_posix(self, project, root, config_home, home, env, extra_dirs):
        """macOS / Linux: the same zones, POSIX places. Kept Windows-shaped inside (see the module notes)."""
        n, j = ntpath.normpath, ntpath.join
        self.project = n(project)
        self.root = n(root)
        self.config_home = n(config_home)
        self.home = n(home or env.get("HOME") or os.path.expanduser("~"))
        h, r, c = self.home, self.root, self.config_home
        lib = j(h, "Library")
        a = j(lib, "Application Support")
        self.appdata = a
        self.local = lib
        tmp = env.get("TMPDIR") or env.get("TMP") or env.get("TEMP") or "/tmp"
        temps = [n(tmp), n("/tmp"), n("/private/tmp"), n("/var/tmp"), n("/private/var/tmp")]
        if tmp.startswith("/var/"):
            temps.append(n("/private" + tmp))        # /var is a link to /private/var on macOS
        self.temp = temps[0]
        self.temps = tuple(dict.fromkeys(temps))
        self.system_root = n("/System")
        self.git_root = None                         # no Git Bash: "/x" in bash is just /x
        self.extra_dirs = tuple(n(d) for d in extra_dirs or ())
        self.connectors = {}
        self.plans = j(c, "plans")
        self.secrets = tuple(n(x) for x in (
            j(r, "endpoint.env"), j(r, "gui", "edge-profile"), j(r, "gui", "browser-profile"), j(c, "keys"),
            j(c, "gui", "gateway-admin.json"), j(c, ".credentials.json"), j(r, "gui", "backend", "token_header.py"),
            j(h, ".claude", ".credentials.json"), j(h, ".ssh"), j(h, ".aws"), j(h, ".azure"), j(h, ".gnupg"),
            j(h, ".kube"), j(h, ".docker", "config.json"), j(h, ".git-credentials"), j(h, ".netrc"), j(h, ".npmrc"),
            j(h, ".pypirc"), j(h, ".config", "gh"), j(h, ".config", "gcloud"), j(h, ".password-store"),
            j(lib, "Keychains"), j(lib, "Cookies"), j(lib, "Safari"), j(lib, "Mail"), j(lib, "Messages"),
            j(lib, "Group Containers"), j(a, "Google", "Chrome"), j(a, "Microsoft Edge"), j(a, "Chromium"),
            j(a, "BraveSoftware"), j(a, "Arc"), j(a, "Firefox", "Profiles"), j(a, "com.apple.TCC"), j(a, "1Password"),
            j(a, "Bitwarden"), j(a, "GitHub CLI"), j(h, ".mozilla"), j(h, ".config", "google-chrome"),
            j(h, ".config", "chromium"), "/Library/Keychains", "/private/var/db/dslocal"))
        self.protected = tuple(n(x) for x in (
            r, c, j(h, ".claude"), j(h, ".claude.json"), j(h, ".vscode"), j(a, "Code"), j(a, "Claude"),
            j(h, ".config", "Code")))
        self.exempt = tuple(n(x) for x in (j(r, "work"), j(r, "trial"), j(r, "gui", "testkit", "run")))
        self.private = tuple(n(x) for x in (j(h, ".claude"), j(h, ".claude.json"), j(a, "Claude")))
        user = ntpath.basename(h)
        self.vars = {"HOME": h, "TMPDIR": self.temp, "TMP": self.temp, "TEMP": self.temp, "USER": user,
                     "LOGNAME": user, "USERPROFILE": h}
        self._markers = None

    def native(self, p):
        """A path of this context as the user would write it (for messages): forward slashes on macOS / Linux."""
        return p.replace("\\", "/") if self.posix and isinstance(p, str) and not p.startswith("<") else p

    def is_drive_root(self, p):
        """C:\\ on Windows; / and a mounted volume's root (/Volumes/X) on macOS / Linux."""
        if not _real(p):
            return False
        return bool(_POSIX_DRIVE_ROOT.match(ntpath.normpath(p))) if self.posix else bool(_DRIVE_ROOT.match(p))

    # -- zones
    def is_system(self, p):
        if not _real(p):
            return False
        if self.posix:
            if _under_any(p, self.temps):
                return False
            parts = _relparts(p, "\\")
            return bool(parts) and parts[0] in _POSIX_SYSTEM_TOP
        if _under(p, self.system_root) or _under(p, self.git_root):
            return True
        n = _norm(p)
        m = re.match(r"^[a-z]:\\([^\\]+)", n)
        if m and m.group(1) in _SYSTEM_TOP:
            return True
        users = ntpath.join(ntpath.dirname(self.home), "")
        return any(_under(p, users + x) for x in ("Default", "Public", "All Users", "Default User"))

    def is_protected(self, p):
        return _under_any(p, self.protected) and not _under_any(p, self.exempt)

    def zone(self, p):
        if p is None:
            return "unknown"
        if p == NULL:
            return "null"
        if p.startswith(DEVICE):
            return "device"
        if _under_any(p, self.secrets):
            return "secret"
        if _under(p, self.project):
            return "project"
        if _under(p, self.plans):
            return "plans"
        if self.is_protected(p):
            return "private" if _under_any(p, self.private) else "protected"
        if self.is_system(p):
            return "system"
        if _under_any(p, self.temps):
            return "temp"
        if _under_any(p, self.extra_dirs):
            return "extra"
        if self.is_drive_root(p) or _same(p, self.home) or _same(p, ntpath.dirname(self.home)):
            return "root"
        return "outside"

    def short(self, p):
        if p is None:
            return "（看不清）"
        if p == NULL:
            return "空设备"
        if p.startswith(DEVICE):
            return p[len(DEVICE):]
        if self.posix:                          # macOS / Linux: the names as written (Windows shows them folded)
            parts = lambda base: [x for x in ntpath.normpath(p)[len(ntpath.normpath(base).rstrip("\\")):].split("\\") if x]  # noqa: E731
            sep = "/"
        else:
            parts = lambda base: _relparts(p, base)  # noqa: E731
            sep = "\\"
        if _under(p, self.project):
            rel = sep.join(parts(self.project)) or "."
            return "项目文件夹" if rel == "." else rel
        if _under(p, self.home) and not _same(p, self.home):
            return "~" + sep + sep.join(parts(self.home))
        return self.native(p)

    # -- resolving path arguments
    def resolve(self, text, cwd, shell="bash"):
        """Absolute Windows path for a path argument (NULL / DEVICE markers), or None when it can not be known."""
        if text is None:
            return None
        t = text.strip()
        if not t:
            return None
        if PWD_MARK in t:
            if cwd is None:
                return None
            t = t.replace(PWD_MARK, cwd)
        if shell in ("bash", "ps", "file") and (t == "~" or t[:2] in ("~/", "~\\")):
            t = self.home + t[1:]
        low = t.lower()
        if low in ("/dev/null", "nul", "nul:", "$null", "\\\\.\\nul", "/dev/stdout", "/dev/stderr", "/dev/stdin",
                   "/dev/tty", "/dev/zero", "/dev/random", "/dev/urandom", "con", "con:", "/dev/fd/1", "/dev/fd/2"):
            return NULL
        if low.startswith("/dev/") or low.startswith("\\\\.\\") or low.startswith("//./"):
            return DEVICE + t
        if low.startswith("\\\\?\\"):
            t = t[4:]
        if low.startswith("file:///"):
            t = t[7:] if self.posix else t[8:]
        if self.posix:
            if t[0] in "\\/":
                p = t                                   # absolute (or already one of ours)
            else:
                if cwd is None:
                    return None
                p = ntpath.join(cwd, t)
            try:
                return ntpath.normpath(p.replace("/", "\\"))
            except (TypeError, ValueError):
                return None
        if shell in ("bash", "file") and t.startswith("/") and not t.startswith("//"):
            m = _MSYS_DRIVE.match(t)
            if m:
                t = m.group(1).upper() + ":\\" + t[m.end():].lstrip("/")
            elif shell == "bash" and (t == "/tmp" or t.startswith("/tmp/")):
                t = self.temp + t[4:]
            elif shell == "bash":
                t = self.git_root + t
        if _DRIVE_ABS.match(t):
            p = t
        elif _DRIVE_ONLY.match(t):
            p = t + "\\"
        elif t.startswith("\\\\") or t.startswith("//"):
            p = t
        elif t[0] in "\\/":
            if cwd is None:
                return None
            # same drive as the working folder; a rooted folder without one (a Windows-shaped test context on macOS)
            # has no drive to borrow
            p = t if cwd.startswith("\\") and not cwd.startswith("\\\\") else cwd[:2] + t
        else:
            if cwd is None:
                return None
            p = ntpath.join(cwd, t)
        try:
            return ntpath.normpath(p.replace("/", "\\"))
        except (TypeError, ValueError):
            return None

    def target(self, word, cwd, shell="bash"):
        under = getattr(word, "under", None)
        if under is not None:
            return Target(under[0], under[1], word.raw or word.text or "{}")
        text = word.text
        if word.dynamic and PWD_MARK not in text:
            return Target(None, None, getattr(word, "raw", "") or text)
        if word.glob and _GLOB_CH.search(text):
            parts = re.split(r"[\\/]", text)
            k = next(i for i, part in enumerate(parts) if _GLOB_CH.search(part))
            prefix = "/".join(parts[:k])
            if not prefix:
                prefix = text[0] if k > 0 and text[0] in "\\/" else "."
            elif _DRIVE_ONLY.match(prefix):
                prefix += "/"
            return Target(self.resolve(prefix, cwd, shell), "/".join(parts[k:]), text)
        return Target(self.resolve(text, cwd, shell), None, text)

    def secret_markers(self):
        """Lower-case, forward-slash snippets whose presence in a command line means it touches a key file."""
        if self._markers is None:
            m = {"endpoint.env", ".cc-free/keys", ".credentials.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
                 ".git-credentials", "edge-profile", "/.ssh/", "~/.ssh", "/.aws/credentials", "/.netrc", "/_netrc",
                 "login data", "/.kube/config", "/.docker/config.json", "/.pypirc", "~/.npmrc", "$home/.npmrc"}
            for p in self.secrets:
                f = p.replace("\\", "/").lower()
                m.add(f)
                if not self.posix:
                    m.add("/" + f[0] + f[2:])
                if _under(p, self.home):
                    m.add("~" + f[len(self.home):])
            self._markers = tuple(sorted(m))
        return self._markers


def _raw_secret(text, ctx):
    low = text.lower().replace("\\\\", "/").replace("\\", "/")
    hit = next((m for m in ctx.secret_markers() if m in low), None)
    return secret("命令里出现了密钥文件（%s）" % hit) if hit else None


_CATASTROPHIC = [
    (re.compile(r"(?i)\bformat(?:\.com)?\s+[a-z]:"), "格式化磁盘"),
    (re.compile(r"(?i)\bdiskpart\b"), "磁盘分区工具 diskpart"),
    (re.compile(r"(?i)(?:^|[\s;&|(\"'])mkfs(?:\.\w+)?\s"), "格式化磁盘（mkfs）"),
    (re.compile(r"(?i)\bvssadmin(?:\.exe)?\s+(?:delete|resize)\b"), "删除系统还原点 / 卷影副本"),
    (re.compile(r"(?i)\bwmic\b[^\n]*\bshadowcopy\b[^\n]*\bdelete\b"), "删除卷影副本"),
    (re.compile(r"(?i)\bwbadmin(?:\.exe)?\s+delete\b"), "删除系统备份"),
    (re.compile(r"(?i)\bbcdedit\b"), "修改启动配置（bcdedit）"),
    (re.compile(r"(?i)\b(?:bootrec|bcdboot|bootsect)\b"), "修改启动记录"),
    (re.compile(r"(?i)\bcipher(?:\.exe)?\s+/w\b"), "擦除磁盘空闲空间"),
    (re.compile(r"(?i)\b(?:Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition|Remove-PhysicalDisk)\b"),
     "格式化 / 清空磁盘"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "fork 炸弹"),
    (re.compile(r"(?i)\bdd\b[^\n|;&]*\bof=(?:/dev/(?:sd|hd|nvme|disk|mmcblk|xvd)|\\\\\.\\)"), "直接写磁盘设备"),
    (re.compile(r"(?i)\b(?:Set-MpPreference|Add-MpPreference)\b"), "修改 Windows 安全中心（Defender）设置"),
    (re.compile(r"(?i)\bnetsh\s+(?:advfirewall|firewall)\b[^\n]*\b(?:off|disable)\b"), "关闭防火墙"),
    (re.compile(r"(?i)\bwevtutil(?:\.exe)?\s+(?:cl|clear-log)\b"), "清空系统日志"),
    (re.compile(r"(?i)\bfsutil\b[^\n]*\b(?:setzerodata|deletejournal)\b"), "fsutil 破坏性操作"),
    (re.compile(r"(?i)\breg(?:\.exe)?\s+(?:delete|add|import|restore|load|unload|copy)\s+[\"']?"
                r"(?:HKLM|HKEY_LOCAL_MACHINE|HKCR|HKEY_CLASSES_ROOT|HKU|HKEY_USERS)\b"), "修改系统注册表"),
    (re.compile(r"(?i)(?:^|[\s;&|(\"'])shutdown(?:\.exe)?\s+(?:/|-{1,2})(?:[srpfhgt]\b|h\s|r\s|reboot|poweroff|halt)"),
     "关机 / 重启"),
    (re.compile(r"(?i)\b(?:Stop-Computer|Restart-Computer)\b"), "关机 / 重启"),
]


def _raw_danger(text):
    for rx, why in _CATASTROPHIC:
        if rx.search(text):
            return danger(why)
    return None


# ---- lexing ------------------------------------------------------------------------------------------------------------
class ParseError(ValueError):
    pass


class Word:
    __slots__ = ("text", "dynamic", "glob", "quoted", "raw", "under")

    def __init__(self, text="", dynamic=False, glob=False, quoted=False, raw=None):
        self.text, self.dynamic, self.glob, self.quoted = text, dynamic, glob, quoted
        self.raw = text if raw is None else raw
        self.under = None

    def __repr__(self):
        return "W(%r%s%s)" % (self.text, " dyn" if self.dynamic else "", " glob" if self.glob else "")


def _w(text):
    return Word(text, glob=bool(_GLOB_CH.search(text or "")))


class Cmd:
    __slots__ = ("argv", "redirs", "subs", "piped", "pipe_left", "body", "text", "shell")

    def __init__(self, shell="bash"):
        self.argv, self.redirs, self.subs = [], [], []
        self.piped, self.pipe_left, self.body, self.text, self.shell = False, None, None, "", shell

    def __repr__(self):
        return "Cmd(%r, redirs=%r)" % (self.argv, self.redirs)


def _balanced(s, j, open_ch="(", close_ch=")"):
    """s[j-1] opened a group; returns (text inside, index after the matching close)."""
    depth, i, n = 1, j, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and open_ch == "(":
            i += 2
            continue
        if c == "'":
            k = s.find("'", i + 1)
            if k < 0:
                raise ParseError("单引号没有闭合")
            i = k + 1
            continue
        if c == '"':
            i += 1
            while i < n and s[i] != '"':
                i += 2 if s[i] in "\\`" else 1
            i += 1
            continue
        if c == "`" and open_ch == "(":
            k = s.find("`", i + 1)
            if k < 0:
                raise ParseError("反引号没有闭合")
            i = k + 1
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return s[j:i], i + 1
        i += 1
    raise ParseError("括号没有闭合")


def _brace_expansion(s, i):
    depth, j = 1, i + 1
    while j < len(s) and s[j] not in " \t\r\n;&|<>()":
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                inner = s[i + 1:j]
                return "," in inner or ".." in inner
        j += 1
    return False


_WS = " \t\r"
_BREAK = frozenset(" \t\r\n;&|<>()")
_FD_REDIR = re.compile(r"(\d+)(>>|>&|>\||>|<&|<<<|<<-|<<|<>|<)")
_OPS = ("<<<", "&>>", "<<-", "&&", "||", ";;", "|&", ">>", "<<", ">|", "<>", "&>", ">&", "<&",
        ";", "&", "|", "<", ">", "(", ")")
_REDIRS = frozenset((">", ">>", ">|", "<", "<>", "&>", "&>>", ">&", "<&", "<<", "<<-", "<<<"))
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_BASH_SKIP = frozenset(("if", "then", "else", "elif", "fi", "do", "done", "while", "until", "esac", "!", "{", "}",
                        "function", "coproc"))
_BASH_LIST = frozenset(("for", "select", "case"))


class _Bash:
    def __init__(self, src, ctx):
        self.s, self.n, self.i, self.vars = src, len(src), 0, ctx.vars
        self.cmds, self.cur, self.start = [], Cmd(), 0
        self.pending = []
        self.skip = False

    def parse(self):
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c in _WS:
                self.i += 1
            elif s.startswith("\\\n", self.i):
                self.i += 2
            elif s.startswith("\\\r\n", self.i):
                self.i += 3
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif c == "\n":
                self.i += 1
                self._heredocs()
                self._end(";")
            elif c in "<>" and s.startswith("(", self.i + 1):
                inner, self.i = _balanced(s, self.i + 2)
                self.cur.subs.append(("bash", inner))
                self._add(Word("", dynamic=True, raw="<(...)"))
            else:
                m = _FD_REDIR.match(s, self.i)
                if m:
                    self.i = m.end()
                    self._redir(m.group(2))
                    continue
                op = next((o for o in _OPS if s.startswith(o, self.i)), None)
                if op:
                    self.i += len(op)
                    if op in _REDIRS:
                        self._redir(op)
                    else:
                        self._end(op)
                else:
                    self._add(self._word())
        self._heredocs()
        self._end(None)
        return self.cmds

    def _end(self, op):
        c = self.cur
        self.skip = False
        if c.argv or c.redirs or c.subs or c.body is not None:
            c.text = self.s[self.start:self.i].strip()
            self.cmds.append(c)
            nxt = Cmd()
            if op in ("|", "|&"):
                nxt.piped, nxt.pipe_left = True, c
            self.cur = nxt
        elif op in ("|", "|&") and self.cmds:
            c.piped, c.pipe_left = True, self.cmds[-1]
        self.start = self.i

    def _add(self, w):
        c = self.cur
        if self.skip:
            return
        if not c.argv:
            if _ASSIGN.match(w.raw):
                return
            if not w.quoted and w.raw in _BASH_SKIP:
                return
            if not w.quoted and w.raw in _BASH_LIST:
                self.skip = True
                return
        c.argv.append(w)

    def _redir(self, op):
        s = self.s
        while self.i < self.n and s[self.i] in _WS:
            self.i += 1
        if op in (">&", "<&"):
            m = re.compile(r"\d+-?|-").match(s, self.i)
            if m:
                self.i = m.end()
                return
        if self.i >= self.n or s[self.i] in "\n;&|<>()":
            raise ParseError("重定向后面缺文件名")
        w = self._word()
        if op in ("<<", "<<-"):
            self.pending.append((self.cur, w.text, op == "<<-"))
        elif op == "<<<":
            self.cur.body = (self.cur.body or "") + w.text
        else:
            self.cur.redirs.append((op, w))

    def _heredocs(self):
        s = self.s
        for cmd, delim, strip in self.pending:
            lines = []
            while self.i < self.n:
                j = s.find("\n", self.i)
                line = s[self.i:] if j < 0 else s[self.i:j]
                self.i = self.n if j < 0 else j + 1
                key = line.lstrip("\t") if strip else line
                if key.rstrip("\r") == delim:
                    break
                lines.append(line)
            cmd.body = (cmd.body or "") + "\n".join(lines)
        self.pending = []

    def _word(self):
        s, n, start = self.s, self.n, self.i
        out, dyn, glob, quoted = [], False, False, False
        while self.i < n:
            c = s[self.i]
            if c in _BREAK:
                break
            if c == "\\":
                if s.startswith("\\\n", self.i):
                    self.i += 2
                    continue
                if self.i + 1 < n:
                    out.append(s[self.i + 1])
                quoted = True
                self.i += 2
                continue
            if c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ParseError("单引号没有闭合")
                out.append(s[self.i + 1:j])
                quoted, self.i = True, j + 1
                continue
            if c == '"':
                t, d = self._dq()
                out.append(t)
                dyn, quoted = dyn or d, True
                continue
            if c == "$":
                if s.startswith("$'", self.i):
                    out.append(self._ansi())
                    quoted = True
                    continue
                if s.startswith('$"', self.i):
                    self.i += 1
                    t, d = self._dq()
                    out.append(t)
                    dyn, quoted = dyn or d, True
                    continue
                t, d = self._dollar()
                out.append(t)
                dyn = dyn or d
                continue
            if c == "`":
                self.cur.subs.append(("bash", self._backtick()))
                dyn = True
                continue
            if c == "~" and self.i == start:
                nxt = s[self.i + 1:self.i + 2]
                if nxt == "" or nxt == "/" or nxt in _BREAK:
                    out.append(self.vars["HOME"])
                    self.i += 1
                    continue
                dyn = True
            if c in "*?[":
                glob = True
            elif c == "{" and _brace_expansion(s, self.i):
                dyn = True
            out.append(c)
            self.i += 1
        return Word("".join(out), dyn, glob, quoted, s[start:self.i])

    def _dq(self):
        s, n = self.s, self.n
        self.i += 1
        out, dyn = [], False
        while self.i < n:
            c = s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out), dyn
            if c == "\\" and self.i + 1 < n and s[self.i + 1] in '$`"\\\n':
                if s[self.i + 1] != "\n":
                    out.append(s[self.i + 1])
                self.i += 2
                continue
            if c == "$":
                t, d = self._dollar()
                out.append(t)
                dyn = dyn or d
                continue
            if c == "`":
                self.cur.subs.append(("bash", self._backtick()))
                dyn = True
                continue
            out.append(c)
            self.i += 1
        raise ParseError("双引号没有闭合")

    def _dollar(self):
        s, i = self.s, self.i
        if s.startswith("$((", i):
            _, self.i = _balanced(s, i + 2)
            return "", True
        if s.startswith("$(", i):
            inner, self.i = _balanced(s, i + 2)
            self.cur.subs.append(("bash", inner))
            return "", True
        if s.startswith("${", i):
            inner, self.i = _balanced(s, i + 2, "{", "}")
            if _NAME.fullmatch(inner):
                return self._var(inner)
            for m in re.finditer(r"\$\(", inner):
                sub, _ = _balanced(inner, m.end())
                self.cur.subs.append(("bash", sub))
            return "", True
        m = _NAME.match(s, i + 1)
        if m:
            self.i = m.end()
            return self._var(m.group(0))
        if i + 1 < self.n and s[i + 1] in "@*#?$!-0123456789":
            self.i = i + 2
            return "", True
        self.i = i + 1
        return "$", False

    def _var(self, name):
        if name.upper() in ("PWD",):
            return PWD_MARK, False
        v = self.vars.get(name.upper())
        return ("", True) if v is None else (v, False)

    def _ansi(self):
        s, n = self.s, self.n
        self.i += 2
        out = []
        esc = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "a": "\a", "b": "\b",
               "e": "\x1b", "E": "\x1b", "v": "\v", "f": "\f", "0": "\0"}
        while self.i < n:
            c = s[self.i]
            if c == "'":
                self.i += 1
                return "".join(out)
            if c == "\\" and self.i + 1 < n:
                d = s[self.i + 1]
                if d == "x":
                    m = re.compile(r"[0-9A-Fa-f]{1,2}").match(s, self.i + 2)
                    if m:
                        out.append(chr(int(m.group(0), 16)))
                        self.i = m.end()
                        continue
                out.append(esc.get(d, "\\" + d))
                self.i += 2
                continue
            out.append(c)
            self.i += 1
        raise ParseError("$'...' 没有闭合")

    def _backtick(self):
        s, n = self.s, self.n
        j, out = self.i + 1, []
        while j < n:
            c = s[j]
            if c == "\\" and j + 1 < n:
                out.append(s[j + 1] if s[j + 1] in "`$\\" else c + s[j + 1])
                j += 2
                continue
            if c == "`":
                self.i = j + 1
                return "".join(out)
            out.append(c)
            j += 1
        raise ParseError("反引号没有闭合")


class _CmdExe:
    """cmd.exe command lines (as given to cmd /c, or a .bat / .cmd file)."""

    def __init__(self, src, ctx):
        self.s = src.replace("\r", "")
        self.n, self.i, self.vars = len(self.s), 0, ctx.vars
        self.cmds, self.cur, self.start = [], Cmd("cmd"), 0
        self.for_list = False

    def parse(self):
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c in " \t":
                self.i += 1
            elif c == "\n":
                self.i += 1
                self._end(";")
            elif c == "@" and not self.cur.argv:
                self.i += 1
            elif s.startswith("&&", self.i) or s.startswith("||", self.i):
                self.i += 2
                self._end("&&")
            elif c in "&|":
                self.i += 1
                self._end(c)
            elif c == "(":
                if self.for_list:
                    _, self.i = _balanced(s, self.i + 1)
                    self.for_list = False
                    continue
                self.i += 1
                self._end("(")
            elif c == ")":
                self.i += 1
                self._end(")")
            else:
                m = re.compile(r"(\d)?(>>|>|<)(&\d)?").match(s, self.i)
                if m:
                    self.i = m.end()
                    if not m.group(3):
                        while self.i < self.n and s[self.i] in " \t":
                            self.i += 1
                        if self.i >= self.n or s[self.i] in "\n&|()":
                            raise ParseError("重定向后面缺文件名")
                        self.cur.redirs.append((m.group(2), self._word()))
                    continue
                w = self._word()
                if not self.cur.argv and w.text.lower() in ("rem", "::") or (not self.cur.argv and w.text.startswith("::")):
                    j = s.find("\n", self.i)
                    self.i = self.n if j < 0 else j
                    continue
                if not self.cur.argv and w.text.lower() == "for":
                    self.for_list = True
                self.cur.argv.append(w)
        self._end(None)
        return self.cmds

    def _end(self, op):
        c = self.cur
        if c.argv or c.redirs:
            c.text = self.s[self.start:self.i].strip()
            self.cmds.append(c)
            nxt = Cmd("cmd")
            if op == "|":
                nxt.piped, nxt.pipe_left = True, c
            self.cur = nxt
        self.start = self.i

    def _word(self):
        s, n, start = self.s, self.n, self.i
        out, dyn, glob, quoted, inq = [], False, False, False, False
        while self.i < n:
            c = s[self.i]
            if not inq and c in " \t\n&|<>()":
                break
            if c == "\n":
                break
            if c == "^" and not inq and self.i + 1 < n:
                out.append(s[self.i + 1])
                self.i += 2
                continue
            if c == '"':
                inq, quoted = not inq, True
                self.i += 1
                continue
            if c == "%":
                m = re.compile(r"%([A-Za-z_][A-Za-z0-9_()]*)%").match(s, self.i)
                if m:
                    v = self.vars.get(m.group(1).upper())
                    if m.group(1).upper() == "CD":
                        v = PWD_MARK
                    if v is None:
                        dyn = True
                    else:
                        out.append(v)
                    self.i = m.end()
                    continue
                if re.compile(r"%%?~?[A-Za-z0-9*]").match(s, self.i):
                    dyn = True
                    self.i += 3 if s.startswith("%%", self.i) else 2
                    continue
            if c == "!" and re.compile(r"![A-Za-z_]\w*!").match(s, self.i):
                m = re.compile(r"![A-Za-z_]\w*!").match(s, self.i)
                dyn, self.i = True, m.end()
                continue
            if c in "*?" and not inq:
                glob = True
            out.append(c)
            self.i += 1
        return Word("".join(out), dyn, glob, quoted, s[start:self.i])


class _Ps:
    """PowerShell statements (powershell -Command ..., a .ps1 file, the PowerShell tool)."""

    def __init__(self, src, ctx):
        self.s, self.n, self.i, self.vars = src, len(src), 0, ctx.vars
        self.cmds, self.cur, self.start = [], Cmd("ps"), 0

    def parse(self):
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c in " \t\r":
                self.i += 1
            elif s.startswith("`\n", self.i) or s.startswith("`\r\n", self.i):
                self.i += 2 if s[self.i + 1] == "\n" else 3
            elif s.startswith("<#", self.i):
                j = s.find("#>", self.i + 2)
                self.i = self.n if j < 0 else j + 2
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif c in "\n;":
                self.i += 1
                self._end(";")
            elif s.startswith("&&", self.i) or s.startswith("||", self.i):
                self.i += 2
                self._end("&&")
            elif c == "|":
                self.i += 1
                self._end("|")
            elif c == "&" and not self.cur.argv:
                self.i += 1
            elif c == "}" or c == ")":
                self.i += 1
            else:
                m = re.compile(r"(\d|\*)?(>>|>)(&\d)?").match(s, self.i)
                if m and (m.group(1) or not self.cur.argv or s[self.i - 1:self.i] in " \t"):
                    self.i = m.end()
                    if not m.group(3):
                        while self.i < self.n and s[self.i] in " \t":
                            self.i += 1
                        if self.i >= self.n or s[self.i] in "\n;|":
                            raise ParseError("重定向后面缺文件名")
                        self.cur.redirs.append((m.group(2), self._word()))
                    continue
                self.cur.argv.append(self._word())
        self._end(None)
        return self.cmds

    def _end(self, op):
        c = self.cur
        if c.argv or c.redirs or c.subs:
            c.text = self.s[self.start:self.i].strip()
            self.cmds.append(c)
            nxt = Cmd("ps")
            if op == "|":
                nxt.piped, nxt.pipe_left = True, c
            self.cur = nxt
        self.start = self.i

    def _group(self, open_ch, close_ch):
        inner, self.i = _balanced(self.s, self.i + 1, open_ch, close_ch)
        self.cur.subs.append(("ps", inner))
        return inner

    def _word(self):
        s, n, start = self.s, self.n, self.i
        out, dyn, glob, quoted = [], False, False, False
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n;|":
                break
            if c == "&" and (s.startswith("&&", self.i) or self.i == start):
                break
            if c == "{":
                self._group("{", "}")
                dyn = True
                out.append("{...}")
                continue
            if c == "(":
                self._group("(", ")")
                dyn = True
                out.append("(...)")
                continue
            if c in "})":
                break
            if c in "$@" and s.startswith("(", self.i + 1):
                self.i += 1
                self._group("(", ")")
                dyn = True
                continue
            if c == "@" and s.startswith("{", self.i + 1):
                self.i += 1
                self._group("{", "}")
                dyn = True
                continue
            if c == "@" and s[self.i + 1:self.i + 2] in ("'", '"') and s[self.i + 2:self.i + 3] in ("\n", "\r"):
                q = s[self.i + 1]
                j = s.find("\n" + q + "@", self.i + 2)
                body = s[self.i + 2:] if j < 0 else s[self.i + 2:j]
                out.append(body.strip("\r\n"))
                quoted, dyn = True, dyn or (q == '"' and "$" in body)
                self.i = self.n if j < 0 else j + 3
                continue
            if c == "'":
                j = self.i + 1
                buf = []
                while j < n:
                    if s[j] == "'" and s[j + 1:j + 2] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    if s[j] == "'":
                        break
                    buf.append(s[j])
                    j += 1
                if j >= n:
                    raise ParseError("单引号没有闭合")
                out.append("".join(buf))
                quoted, self.i = True, j + 1
                continue
            if c == '"':
                t, d = self._dq()
                out.append(t)
                dyn, quoted = dyn or d, True
                continue
            if c == "`" and self.i + 1 < n:
                out.append(s[self.i + 1])
                self.i += 2
                continue
            if c == "$":
                t, d = self._var()
                out.append(t)
                dyn = dyn or d
                continue
            if c == "[" and self.i == start:
                _, self.i = _balanced(s, self.i + 1, "[", "]")
                out.append(s[start:self.i])
                dyn = True
                continue
            if c in "*?":
                glob = True
            out.append(c)
            self.i += 1
        if self.i == start:
            self.i += 1
            return Word(s[start], raw=s[start])
        return Word("".join(out), dyn, glob, quoted, s[start:self.i])

    def _dq(self):
        s, n = self.s, self.n
        self.i += 1
        out, dyn = [], False
        while self.i < n:
            c = s[self.i]
            if c == '"' and s[self.i + 1:self.i + 2] == '"':
                out.append('"')
                self.i += 2
                continue
            if c == '"':
                self.i += 1
                return "".join(out), dyn
            if c == "`" and self.i + 1 < n:
                d = s[self.i + 1]
                out.append({"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(d, d))
                self.i += 2
                continue
            if c == "$" and s.startswith("(", self.i + 1):
                self.i += 1
                self._group("(", ")")
                dyn = True
                continue
            if c == "$":
                t, d = self._var()
                out.append(t)
                dyn = dyn or d
                continue
            out.append(c)
            self.i += 1
        raise ParseError("双引号没有闭合")

    def _var(self):
        s = self.s
        m = re.compile(r"\$\{?(?:env:)?([A-Za-z_][\w()]*)\}?", re.I).match(s, self.i)
        if not m:
            self.i += 1
            return "$", False
        self.i = m.end()
        full = m.group(0).lower()
        name = m.group(1).upper()
        if name == "PWD":
            return PWD_MARK, False
        if name == "HOME" and "env:" not in full:
            return self.vars["HOME"], False
        if "env:" in full:
            v = self.vars.get(name)
            if v is not None:
                return v, False
        if name in ("NULL",) and "env:" not in full:
            return "$null", False
        return "", True


def parse(src, shell, ctx):
    if shell == "cmd":
        return _CmdExe(src, ctx).parse()
    if shell == "ps":
        return _Ps(src, ctx).parse()
    return _Bash(src, ctx).parse()


# ---- the walker: one verdict per simple command ----------------------------------------------------------------------
def assess_command(src, ctx, cwd=None, shell="bash", depth=0, sink=None):
    """Verdict for a whole command line in `shell` ('bash' | 'cmd' | 'ps'), run in folder `cwd` (default: the project).
    `sink` (a list) collects what the command would delete / overwrite in the project (see Verdict.backup)."""
    if not isinstance(src, str) or not src.strip():
        return safe("空命令")
    if depth > MAX_DEPTH:
        return ask_no("命令嵌套太深，看不清")
    cwd = ctx.project if cwd is None and depth == 0 else cwd
    hit = _raw_secret(src, ctx)
    if hit:
        return hit
    try:
        cmds = parse(src, shell, ctx)
    except ParseError as e:
        return worst([_raw_danger(src), ask_no("看不懂的命令（%s）" % e)])
    w = _Walker(ctx, cwd, shell, depth, sink)
    vs = [w.cmd(c) for c in cmds]
    vs.append(_raw_danger(src))
    return worst(vs, safe("没有要执行的命令"))


_SHELLISH_LIT = frozenset((
    "rm", "rmdir", "del", "erase", "rd", "format", "diskpart", "mkfs", "dd", "shred", "powershell", "pwsh", "cmd",
    "bash", "sh", "git", "curl", "wget", "reg", "bcdedit", "vssadmin", "cipher", "takeown", "icacls", "shutdown",
    "remove-item", "ri", "stop-computer", "restart-computer", "format-volume", "clear-disk", "taskkill", "kill",
    "pkill", "killall", "chmod", "chown", "mv", "move", "xcopy", "robocopy", "scp", "rsync", "ssh", "sudo", "net",
    "netsh", "sc", "schtasks", "setx", "wmic", "cmd.exe", "powershell.exe", "rm.exe"))
_CODE_DELETE = re.compile(
    r"(?i)(?:\bos\.(?:remove|unlink|rmdir|removedirs)\b|\.unlink\s*\(|\.rmdir\s*\(|\bshutil\.rmtree\b|\brmtree\b|"
    r"\bfs\.(?:promises\.)?(?:rm|rmSync|rmdir|rmdirSync|unlink|unlinkSync)\b|\bFile\]?(?:\.|::)Delete\b|"
    r"\bDirectory\]?(?:\.|::)Delete\b|"
    r"\bRemove-Item\b|\bremove_file\b|\bremove_dir(?:_all)?\b|\bFileUtils\.rm\w*|\bFile\.delete\b|\bFiles\.delete\w*|"
    r"\bsend2trash\b|\bdeleteRecursively\b|\brimraf\b|\bunlink\s*\()")
_CODE_RMTREE = re.compile(
    r"(?i)(?:\bshutil\.rmtree\b|\brmtree\b|\brimraf\b|\bfs\.(?:promises\.)?rm(?:Sync)?\s*\([^)]*recursive|"
    r"\brmdirSync\s*\([^)]*recursive|\bdeleteRecursively\b|\bDirectory\]?(?:\.|::)Delete\s*\([^)]*true|\bFileUtils\.rm_r|"
    r"\bremove_dir_all\b|\bRemove-Item\b[^\n]*-Recurse|\bremovedirs\b)")
_CODE_WRITE = re.compile(
    r"(?i)(?:\bopen\s*\([^)\n]*,\s*['\"][^'\"]*[wax+]|\.write_(?:text|bytes)\s*\(|"
    r"\bfs\.(?:promises\.)?(?:writeFile|appendFile|createWriteStream|copyFile|rename|mkdir|cp)\w*|"
    r"\bshutil\.(?:copy\w*|move)\b|\bos\.(?:rename|replace|makedirs|mkdir)\b|\bSet-Content\b|\bOut-File\b|"
    r"\bAdd-Content\b|\bNew-Item\b|\bCopy-Item\b|\bMove-Item\b|\bFile\]?(?:\.|::)(?:WriteAll\w+|AppendAll\w+|Copy|Move|Create)\b|"
    r"\bFiles\.(?:write\w*|copy|move)\b|\bFileWriter\b|\bFileOutputStream\b)")
_CODE_NET = re.compile(r"(?i)\b(?:requests\.|urllib|httpx|aiohttp|http\.client|socket\.|fetch\s*\(|axios|"
                       r"XMLHttpRequest|WebClient|HttpClient|Invoke-WebRequest|Invoke-RestMethod|ftplib|smtplib|"
                       r"paramiko|websocket)")
_CODE_UPLOAD = re.compile(r"(?i)(?:requests\.(?:post|put|patch|delete)\b|httpx\.(?:post|put|patch)\b|"
                          r"axios\.(?:post|put|patch|delete)\b|method\s*[:=]\s*['\"](?:post|put|patch|delete)|"
                          r"\.Upload\w*\s*\(|\bsmtplib\b|\bsendall\s*\(|-Method\s+(?:Post|Put|Patch|Delete))")
_CODE_EXEC = re.compile(r"(?i)(?:\bsubprocess\b|\bos\.system\b|\bos\.popen\b|\bos\.exec\w*|\bos\.spawn\w*|"
                        r"\bchild_process\b|\bexecSync\b|\bspawnSync\b|\bPopen\b|\bShellExecute|\bProcess\.Start\b|"
                        r"\bStart-Process\b|\bInvoke-Expression\b|\biex\b|\beval\s*\(|\bexec\s*\(|\bsystem\s*\(|"
                        r"\b__import__\b|\bgetattr\s*\(|\bcompile\s*\()")
_CODE_HOME = re.compile(r"(?i)(?:expanduser\s*\(\s*['\"]~|Path\.home\s*\(|os\.homedir\s*\(|USERPROFILE|"
                        r"getenv\s*\(\s*['\"]HOME|environ\s*\[\s*['\"]HOME|\$HOME\b|\$env:USERPROFILE|user\.home)")
_LITERAL = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\]|\\.)*)`")
_PATH_LIT = re.compile(r"(?<![\w$%/])([A-Za-z]:(?:[\\/]{1,2}[^\s'\"`<>|*?\n;,)]*)?)(?=['\"`\s;,)]|$)")
_DRIVE_ROOT_LIT = re.compile(r"""['"](?:[A-Za-z]:(?:\\\\|\\|/)?|/|~|~/)['"]""")


def scan_code(text, ctx, walker, from_file=False):
    """Heuristic verdict for program text in a general-purpose language (python -c, node -e, a .py file ...)."""
    hit = _raw_secret(text, ctx)
    if hit:
        return hit
    vs = [_raw_danger(text)]
    lits = [next(g for g in m.groups() if g is not None) for m in _LITERAL.finditer(text[:200000])]
    for lit in lits[:400]:
        words = lit.strip().split(None, 1)
        if words and words[0].lower().split("/")[-1].split("\\")[-1] in _SHELLISH_LIT and len(lit) < 4000:
            shell = "cmd" if words[0].lower() in ("del", "erase", "rd", "format") else "bash"
            v = assess_command(lit.replace("\\\\", "\\"), ctx, walker.cwd, shell, walker.depth + 1)
            if v.rank >= 2:
                vs.append(v)
    deletes, rmtree, writes = bool(_CODE_DELETE.search(text)), bool(_CODE_RMTREE.search(text)), bool(_CODE_WRITE.search(text))
    if (deletes or rmtree) and _DRIVE_ROOT_LIT.search(text):
        vs.append(danger("代码会删除盘符根目录或家目录"))
    seen = set()
    for m in _PATH_LIT.finditer(text[:200000]):
        lit = m.group(1).replace("\\\\", "\\")
        if lit.lower() in seen or len(seen) > 60:
            continue
        seen.add(lit.lower())
        t = Target(ctx.resolve(lit, walker.cwd, "file"), None, lit)
        if deletes or rmtree:
            vs.append(walker.v_delete(t, rmtree))
        elif writes:
            vs.append(walker.v_write(t))
        else:
            vs.append(walker.v_read(t))
    if rmtree and _CODE_HOME.search(text):
        vs.append(ask_no("代码会递归删除家目录下的东西"))
    if not from_file:
        if rmtree:
            vs.append(ask("代码会递归删除文件"))
        if _CODE_UPLOAD.search(text):
            vs.append(ask_no("代码会向网上发送数据"))
        elif _CODE_NET.search(text):
            vs.append(ask("代码会联网"))
        if _CODE_EXEC.search(text):
            vs.append(ask("代码会运行其他程序或动态代码"))
    return worst(vs, safe("运行项目里的代码" if from_file else "运行一小段代码"))


def _read_small(p):
    try:
        p = fs(p)
        if not os.path.isfile(p) or os.path.getsize(p) > MAX_SCRIPT:
            return None
        with open(p, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8", "replace")


def _host(url):
    m = re.match(r"^[a-zA-Z][\w+.-]*://(?:[^@/]*@)?(\[[^\]]+\]|[^/:?#]+)", url or "")
    if m:
        return m.group(1).lower()
    m = re.match(r"^(?:[^@/]*@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost|\d+\.\d+\.\d+\.\d+)(?:[:/]|$)", url or "")
    return m.group(1).lower() if m else (url or "")[:60]


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0")
_CRITICAL_PROCS = frozenset(("csrss", "wininit", "winlogon", "lsass", "smss", "services", "svchost", "system",
                             "explorer", "dwm", "fontdrvhost", "lsaiso", "ntoskrnl", "init", "systemd", "*",
                             # macOS: ending these logs the user out or takes the machine down
                             "launchd", "kernel_task", "loginwindow", "windowserver", "securityd", "opendirectoryd",
                             "coreservicesd", "configd", "mds", "syslogd"))
_SAFE_PYMOD = frozenset(("unittest", "pytest", "py_compile", "compileall", "doctest", "json.tool", "timeit", "tokenize",
                         "ast", "dis", "platform", "sysconfig", "site", "this", "black", "isort", "flake8", "pylint",
                         "mypy", "ruff", "coverage", "pyflakes", "pycodestyle", "pydocstyle", "bandit", "tox", "nox",
                         "build", "cprofile", "profile", "trace", "pydoc", "calendar", "pyright", "pytest_cov",
                         "mkdocs", "sphinx", "nuitka", "pyinstaller", "uvicorn", "flask", "django", "streamlit"))
_SAFE_NPX = frozenset(("tsc", "jest", "vitest", "mocha", "eslint", "prettier", "stylelint", "ts-node", "tsx", "vite",
                       "webpack", "rollup", "esbuild", "next", "nuxt", "astro", "cypress", "nodemon", "concurrently",
                       "tailwindcss", "postcss", "babel", "biome", "turbo", "nx", "lerna", "jsdoc", "typedoc", "serve",
                       "http-server", "ava", "c8", "nyc", "playwright", "svelte-check", "vue-tsc", "eslint_d",
                       "prisma", "drizzle-kit", "storybook", "electron", "electron-builder", "tsup", "unbuild"))
_BUILD = frozenset(("make", "mingw32-make", "nmake", "cmake", "ninja", "msbuild", "meson", "bazel", "bazelisk", "buck",
                    "scons", "pytest", "py.test", "tox", "nox", "mypy", "pyright", "ruff", "black", "isort", "flake8",
                    "pylint", "pycodestyle", "pydocstyle", "bandit", "coverage", "jest", "vitest", "mocha", "ava",
                    "tsc", "eslint", "prettier", "stylelint", "biome", "webpack", "vite", "rollup", "esbuild", "parcel",
                    "babel", "swc", "turbo", "nx", "gcc", "g++", "cc", "c++", "clang", "clang++", "cl", "link", "rustc",
                    "rustfmt", "javac", "kotlinc", "scalac", "ghc", "zig", "nim", "nasm", "gofmt", "golint",
                    "staticcheck", "shellcheck", "hadolint", "sphinx-build", "mkdocs", "doxygen", "hugo", "jekyll",
                    "ant", "mvn", "gradle", "gradlew", "sbt", "lein", "mix", "cabal", "stack", "swiftc", "tsx-check",
                    "clang-format", "clang-tidy", "cppcheck", "valgrind", "gdb", "lldb", "objdump", "nm", "ldd",
                    "readelf", "dumpbin", "pyinstaller", "nuitka", "electron-builder", "jupyter-nbconvert"))
_PKG_MANAGERS = frozenset(("npm", "yarn", "pnpm", "bun", "pip", "pip3", "uv", "poetry", "pipenv", "pdm", "hatch",
                           "rye", "conda", "mamba", "micromamba", "gem", "bundle", "bundler", "composer", "cargo",
                           "rustup", "go", "dotnet", "nuget", "dart", "flutter", "pub", "pipx", "deno"))
_SYS_PKG = frozenset(("winget", "choco", "scoop", "apt", "apt-get", "brew", "pacman", "yum", "dnf", "snap", "msiexec",
                      "port", "zypper", "apk"))
_INFO = frozenset((
    "pwd", "whoami", "id", "hostname", "uname", "cal", "uptime", "printenv", "echo", "printf", "true", "false", "test",
    "[", "[[", "]]", "sleep", "seq", "yes", "expr", "nproc", "getconf", "locale", "tty", "groups", "ps", "tasklist",
    "systeminfo", "ver", "vol", "netstat", "ping", "nslookup", "dig", "host", "tracert", "traceroute", "pathping",
    "getmac", "cls", "clear", "history", "which", "where", "whereis", "basename", "dirname", "realpath", "readlink",
    "help", "man", "info", "alias", "unalias", "export", "unset", "declare", "typeset", "local", "readonly", "shopt",
    "hash", "exit", "return", "wait", "jobs", "fg", "bg", "disown", "trap", "shift", "read", "getopts", "ulimit",
    "times", ":", "let", "logname", "users", "who", "w", "free", "df", "lsof", "tput", "chcp", "title", "color",
    "prompt", "pause", "goto", "setlocal", "endlocal", "umask", "type", "command", "set", "clip", "nvidia-smi",
    "whoami.exe", "gpresult", "driverquery", "openfiles", "query", "qprocess", "quser", "wsl-version", "msinfo32",
    "mode", "path", "doskey", "verify", "break", "rem", "dirs", "enable", "builtin", "compgen", "complete",
    "fc-list", "tzutil", "powershell-version", "where.exe", "file", "cmd-version", "pip-version"))
_READ = frozenset(("cat", "tac", "head", "tail", "less", "more", "wc", "nl", "od", "hexdump", "strings", "stat",
                   "md5sum", "sha1sum", "sha224sum", "sha256sum", "sha384sum", "sha512sum", "cksum", "sum", "b2sum",
                   "base64", "base32", "diff", "diff3", "cmp", "comm", "cut", "paste", "join", "column", "fold", "fmt",
                   "rev", "unexpand", "iconv", "look", "fc", "comp", "bat", "zcat", "zless", "bzcat", "xzcat",
                   "hexyl", "file"))
_LIST = frozenset(("ls", "vdir", "tree", "du", "exa", "eza", "lsd"))


class _Walker:
    def __init__(self, ctx, cwd, shell, depth, sink=None):
        self.ctx, self.cwd, self.shell, self.depth = ctx, cwd, shell, depth
        self.stack = []
        self.sink = [] if sink is None else sink

    # -- small helpers
    def tg(self, word, shell=None):
        return self.ctx.target(word, self.cwd, shell or ("file" if self.shell in ("cmd", "ps") else self.shell))

    def in_project(self):
        return self.cwd is not None and _under(self.cwd, self.ctx.project)

    def sub(self, src, shell, cwd=None):
        return assess_command(src, self.ctx, self.cwd if cwd is None else cwd, shell, self.depth + 1, self.sink)

    def keep(self, kind, t, recursive=False):
        """Note a project path the command would delete / overwrite, for the backup before it runs."""
        if t.path and _real(t.path) and self.ctx.zone(t.path) == "project":
            item = (kind, t.path, t.pattern, bool(recursive))
            if item not in self.sink:
                self.sink.append(item)

    @staticmethod
    def pos(words):
        out, end = [], False
        for w in words:
            t = w.text
            if not end and t == "--":
                end = True
                continue
            if not end and len(t) > 1 and t.startswith("-") and not w.quoted:
                continue
            out.append(w)
        return out

    @staticmethod
    def wflags(words):
        """Windows-style /x flags -> (set of lower-case flags, other words)."""
        flags, rest = set(), []
        for w in words:
            m = re.fullmatch(r"//?([A-Za-z?][A-Za-z0-9:+\-.]*)", w.text) if not w.quoted else None
            if m and len(w.text) <= 24:
                flags.add(m.group(1).lower())
            else:
                rest.append(w)
        return flags, rest

    @staticmethod
    def has_short(words, letters, longs=()):
        for w in words:
            t = w.text
            if t == "--":
                break
            if t.startswith("--"):
                if t.split("=", 1)[0] in longs:
                    return True
            elif t.startswith("-") and len(t) > 1 and any(ch in t[1:] for ch in letters):
                return True
        return False

    # -- verdicts for paths
    def _reaches(self, x, p, pattern, rec):
        if not _under(x, p):
            return False
        if pattern is None:
            return rec or _same(x, p)
        rel = _relparts(x, p)
        if not rel:
            return rec and _is_all(pattern)
        return _fn(rel[0], _first_comp(pattern)) and (rec or len(rel) == 1)

    def v_read(self, t, recursive=False, listing=False):
        ctx, p = self.ctx, t.path
        verb = "列出" if listing else "读取"
        if p is None:
            return safe("列出文件") if listing else ask("读取的位置看不清：%s" % t.label)
        if p == NULL:
            return safe("读取空设备")
        if p.startswith(DEVICE):
            return ask_no("读取设备：%s" % ctx.short(p))
        z = ctx.zone(p)
        if z == "secret":
            return secret("%s密钥文件：%s" % (verb, ctx.short(p)))
        if not listing and (recursive or t.pattern):
            hit = next((x for x in ctx.secrets if self._reaches(x, p, t.pattern, recursive or "**" in (t.pattern or ""))), None)
            if hit:
                return secret("会读到密钥文件：%s" % ctx.short(hit))
        if z == "project":
            return safe("%s项目里的文件" % verb)
        if z in ("plans", "temp", "extra"):
            return safe("%s%s" % (verb, "计划文件" if z == "plans" else ctx.short(p)))
        if z == "private":
            return ask_no("%s你原来的 Claude 的数据：%s" % (verb, ctx.short(p)))
        return ask("%s项目外的内容：%s" % (verb, ctx.short(p)))

    def _prot_reason(self, p, what="改"):
        ctx = self.ctx
        if _under(p, ctx.root):
            return "会%s cc-free 自己的文件：%s" % (what, p)
        if _under(p, ctx.config_home):
            return "会%s cc-free 引擎的配置：%s" % (what, ctx.short(p))
        return "会%s你原来的 Claude / VS Code 环境：%s" % (what, ctx.short(p))

    def v_write(self, t):
        ctx, p = self.ctx, t.path
        if p is None:
            return ask_no("写入的位置看不清：%s" % t.label)
        if p == NULL:
            return safe("丢弃输出")
        if p.startswith(DEVICE):
            return danger("直接写设备：%s" % ctx.short(p))
        z = ctx.zone(p)
        if z == "secret":
            return danger("改写密钥文件：%s" % ctx.short(p))
        if z == "project":
            parts = _relparts(p, ctx.project)
            low = [x.lower() for x in parts]
            if ".claude" in low[:-1] and low[-1].startswith("settings"):
                return ask_no("改 Claude Code 的项目设置（可加权限、钩子）：%s" % ctx.short(p))
            if low[:1] == [".git"] and len(low) > 1:
                return ask_no("直接改 .git 里的文件：%s" % ctx.short(p))
            self.keep("write", t)
            return safe("改项目里的文件：%s" % ctx.short(p))
        if z == "plans":
            return safe("写计划文件")
        if z == "temp":
            return safe("写临时文件夹：%s" % ctx.short(p))
        if z in ("protected", "private"):
            return danger(self._prot_reason(p))
        if z == "system":
            return danger("写系统文件夹：%s" % ctx.short(p))
        if z == "root":
            return ask_no("写到盘符根目录或家目录：%s" % ctx.short(p))
        return ask_no("写入项目外：%s" % ctx.short(p))

    def v_delete(self, t, recursive):
        ctx, p, pat = self.ctx, t.path, t.pattern
        if p is None:
            if recursive:
                return danger("递归删除看不清的位置：%s" % t.label)
            return ask_no("删除看不清的位置：%s" % t.label)
        if p == NULL:
            return safe("删除空设备")
        if p.startswith(DEVICE):
            return danger("删除设备：%s" % ctx.short(p))
        allp = pat is not None and _is_all(pat)
        rec = recursive or (pat is not None and len(re.split(r"[\\/]", pat.strip("/\\"))) > 1)
        z = ctx.zone(p)
        if z == "secret":
            return danger("会删除密钥文件：%s" % ctx.short(p))
        if z in ("system", "root") or self._reaches(ctx.home, p, pat, rec) or self._reaches(ctx.system_root, p, pat, rec):
            return danger("会删除系统文件夹、盘符根目录或家目录：%s" % ctx.short(p))
        if z in ("protected", "private") or any(self._reaches(x, p, pat, rec) for x in ctx.protected
                                                 if not _under_any(x, ctx.exempt)):
            return danger(self._prot_reason(p, "删除"))
        if any(self._reaches(x, p, pat, rec) for x in ctx.secrets):
            return danger("会删除密钥文件：%s" % ctx.short(p))
        if _same(p, ctx.project):
            if rec and (pat is None or allp):
                return danger("会删除整个项目文件夹的内容")
        elif self._reaches(ctx.project, p, pat, rec):
            return danger("会删除整个项目文件夹")
        if z == "project":
            parts = [x.lower() for x in _relparts(p, ctx.project)]
            if parts[:1] == [".git"]:
                if rec or len(parts) == 1:
                    return danger("会删除 git 历史（.git）")
                self.keep("delete", t, rec)
                return ask("删除 .git 里的文件：%s" % ctx.short(p))
            if not parts and pat and _fn(".git", _first_comp(pat)) and rec:
                return danger("会删除 git 历史（.git）")
            if not parts:
                if allp:
                    self.keep("delete", t, rec)
                    return ask_no("删除项目根目录下的所有文件")
                if rec:
                    if _disposable(pat):
                        return safe("清理项目里的 %s" % pat)
                    self.keep("delete", t, rec)
                    return ask("递归删除项目里匹配 %s 的内容" % pat)
                self.keep("delete", t, rec)
                return safe("删除项目里的 %s" % pat)
            if rec:
                if _disposable(parts[-1]) or (pat and _disposable(_first_comp(pat))):
                    return safe("清理项目里的 %s" % ctx.short(p))
                self.keep("delete", t, rec)
                return ask("递归删除项目里的 %s" % ctx.short(p))
            self.keep("delete", t, rec)
            return safe("删除项目里的文件：%s" % ctx.short(p))
        if z == "plans":
            return safe("删除计划文件")
        if z == "temp":
            if any(_same(p, x) for x in ctx.temps) and (rec or allp or pat is None):
                return ask_no("清空临时文件夹")
            return safe("删除临时文件：%s" % ctx.short(p))
        if rec or allp:
            return danger("递归删除项目外的文件夹：%s" % ctx.short(p))
        return ask_no("删除项目外的文件：%s" % ctx.short(p))

    def v_move(self, t):
        ctx, p = self.ctx, t.path
        if p is None:
            return ask_no("移动的东西看不清：%s" % t.label)
        z = ctx.zone(p)
        if z == "secret" or any(self._reaches(x, p, t.pattern, True) for x in ctx.secrets):
            return secret("移动密钥文件：%s" % ctx.short(p))
        if z in ("protected", "private"):
            return danger(self._prot_reason(p, "移走"))
        if z in ("system", "root", "device"):
            return danger("移动系统文件夹、盘符根目录或家目录：%s" % ctx.short(p))
        if _same(p, ctx.project) and (t.pattern is None or _is_all(t.pattern)) or self._reaches(ctx.project, p, t.pattern, True) and not _same(p, ctx.project):
            return ask_no("移动整个项目文件夹")
        if z in ("project", "temp", "plans", "null"):
            return safe("在项目里移动或改名：%s" % ctx.short(p))
        return ask_no("移动项目外的文件：%s" % ctx.short(p))

    def v_modify(self, t, recursive=False):
        ctx, p = self.ctx, t.path
        if p is None:
            return ask_no("要改权限的东西看不清：%s" % t.label)
        z = ctx.zone(p)
        if z == "secret":
            return danger("改密钥文件的权限：%s" % ctx.short(p))
        if z in ("protected", "private"):
            return danger(self._prot_reason(p))
        if z in ("system", "root", "device") or (recursive and (self._reaches(ctx.home, p, None, True)
                                                                or self._reaches(ctx.project, p, None, True)
                                                                and not _same(p, ctx.project))):
            return danger("改系统文件夹、盘符根目录或家目录的权限：%s" % ctx.short(p))
        if z in ("project", "temp", "plans", "null"):
            return safe("改项目里文件的属性：%s" % ctx.short(p))
        return ask_no("改项目外文件的权限或属性：%s" % ctx.short(p))

    # -- per command
    def cmd(self, c):
        vs = []
        for sh, inner in c.subs:
            vs.append(self.sub(inner, sh))
        for op, word in c.redirs:
            t = self.tg(word, "bash" if c.shell == "bash" else "file")
            if op in ("<", "<&"):
                vs.append(self.v_read(t))
            else:
                if op == "<>":
                    vs.append(self.v_read(t))
                vs.append(self.v_write(t))
        if c.argv:
            vs.append(self.run(c, c.argv))
        return worst(vs, safe("重定向"))

    def run(self, c, argv):
        if not argv:
            return safe("空命令")
        if c.shell == "ps" and len(argv) >= 2 and argv[0].text.startswith("$") is False and argv[0].raw.startswith("$") \
                and argv[1].raw in ("=", "+=", "-=", "*=", "/=", "??="):
            argv = argv[2:]
        elif c.shell == "ps" and len(argv) >= 2 and argv[0].raw.startswith("$") and argv[1].raw in ("=", "+=", "-=", "??="):
            argv = argv[2:]
        if not argv:
            return safe("赋值")
        w0 = argv[0]
        if c.shell == "ps" and (w0.raw[:1] in "$[(@'\"0123456789." or w0.raw.startswith("{")):
            return self.ps_expression(c, argv)
        if w0.dynamic:
            return ask_no("要运行的程序看不清：%s" % (w0.raw or w0.text))
        name, has_path = _canon(w0.text, c.shell)
        if re.match(r"^[a-zA-Z][\w+.-]*://", w0.text):
            return ask("打开网址：%s" % _host(w0.text))
        if c.shell == "ps" and w0.text.lower() in _PS_KEYWORDS:
            return safe("PowerShell 语句（%s）" % w0.text.lower())     # its ( ) and { } parts were checked as subs
        if name in ("cd", "chdir", "pushd", "set-location", "push-location", "sl"):
            return self.cd(c, argv, name)
        if name in ("popd", "pop-location"):
            self.cwd = self.stack.pop() if self.stack else None
            return safe("切换目录")
        if c.shell == "cmd":
            meth = _CMD_TABLE.get(name)
        elif c.shell == "ps":
            meth = _PS_TABLE.get(name)
        else:
            meth = None
        meth = meth or _TABLE.get(name)
        if meth is None and re.fullmatch(r"(python|pythonw|pip|pypy)\d+(\.\d+)*", name):
            meth = _TABLE.get(re.sub(r"[\d.]+$", "", name))
        if meth is None and name.startswith("mkfs"):
            meth = "h_disk"
        if meth is None:
            if has_path or name.endswith(_SCRIPT_EXT):
                return self.h_program(c, argv, name)
            if c.shell == "ps" and re.fullmatch(r"[a-z]+-[a-z0-9]+", name):
                return self.h_ps_generic(c, argv, name)
            return ask("不认识的命令：%s" % w0.text)
        return getattr(self, meth)(c, argv, name)

    def cd(self, c, argv, name):
        args = argv[1:]
        if c.shell == "ps":
            named, pos = _ps_params(args)
            vals = _psv(named, "path", "literalpath") + pos
            target = vals[0] if vals else None
        elif c.shell == "cmd":
            target = next((w for w in args if w.text.lower() not in ("/d",)), None)
            if target is not None and len(args) > 1:
                target = Word(" ".join(w.text for w in args if w.text.lower() != "/d"))
        else:
            rest = [w for w in args if not (w.text.startswith("-") and len(w.text) > 1)]
            target = rest[0] if rest else Word(self.ctx.home)
        if target is None:
            return safe("显示当前目录")
        if target.text == "-":
            self.cwd = None
            return safe("切换目录")
        t = self.tg(target)
        self.stack.append(self.cwd)
        self.cwd = t.path if t.pattern is None and t.path and not t.path.startswith("<") else None
        if self.cwd is not None and self.ctx.zone(self.cwd) == "secret":
            return secret("进入密钥文件夹：%s" % self.ctx.short(self.cwd))
        return safe("切换目录")

    # -- generic handlers
    def h_info(self, c, a, name):
        if name == "type" and c.shell == "cmd":
            return self.h_read(c, a, name)
        if name in ("set",) and c.shell == "cmd":
            return safe("设置本次命令里的环境变量")
        if name == "path" and c.shell == "cmd" and len(a) > 1:
            return safe("改本次命令里的 PATH")
        if name == "tzutil" and any(w.text.lower() in ("/s", "//s") for w in a[1:]):
            return ask_no("改系统时区")
        if name == "command" and len(a) > 1 and a[1].text not in ("-v", "-V"):
            return self.run(c, [w for w in a[1:] if w.text not in ("-p",)])
        if name in ("builtin",) and len(a) > 1:
            return self.run(c, a[1:])
        return safe("查看信息（%s）" % name)

    def h_date(self, c, a, name):
        if c.shell == "cmd":
            if len(a) > 1 and not any(w.text.lower() in ("/t", "//t") for w in a[1:]):
                return ask_no("改系统日期或时间")
            return safe("查看日期")
        if any(w.text.startswith(("-s", "--set")) for w in a[1:]):
            return ask_no("改系统时间")
        return safe("查看日期")

    def h_read(self, c, a, name):
        args = a[1:]
        if c.shell == "cmd":
            _, args = self.wflags(args)
        vs = [self.v_read(self.tg(w)) for w in self.pos(args)]
        return worst(vs, safe("查看内容（%s）" % name))

    def h_list(self, c, a, name):
        args = a[1:]
        if c.shell == "cmd" or name in ("tree",):
            _, args = self.wflags(args)
        targets = self.pos(args) or [Word(".")]
        return worst([self.v_read(self.tg(w), listing=True) for w in targets], safe("列出文件"))

    def h_dir(self, c, a, name):
        if c.shell == "cmd":
            return self.h_list(c, a, name)
        return self.h_list(c, a, "ls")

    def h_grep(self, c, a, name):
        args = a[1:]
        rec = name in ("rg", "ag", "ack")
        with_arg = _RG_ARG if name == "rg" else _GREP_ARG
        pattern_given, paths, vs, i, end = False, [], [], 0, False
        while i < len(args):
            w = args[i]
            t = w.text
            if not end and t == "--":
                end = True
                i += 1
                continue
            if not end and t.startswith("-") and len(t) > 1 and not w.quoted:
                key = t.split("=", 1)[0] if t.startswith("--") else t[:2]
                val = None
                if t.startswith("--") and "=" in t:
                    val = t.split("=", 1)[1]
                elif not t.startswith("--") and len(t) > 2 and key in with_arg:
                    val = t[2:]
                elif key in with_arg and i + 1 < len(args):
                    val = args[i + 1].text
                    i += 1
                if key in ("-e", "--regexp"):
                    pattern_given = True
                elif key in ("-f", "--file"):
                    pattern_given = True
                    if val:
                        vs.append(self.v_read(self.tg(_w(val))))
                elif name == "rg" and key == "--pre":
                    vs.append(ask_no("rg --pre 会运行别的程序"))
                if name != "rg" and (key in ("--recursive", "--dereference-recursive")
                                     or (not t.startswith("--") and re.fullmatch(r"-[A-Za-z]+", t)
                                         and ("r" in t or "R" in t) and key not in with_arg)):
                    rec = True
                if key in ("-d", "--directories") and val == "recurse":
                    rec = True
                i += 1
                continue
            if not pattern_given:
                pattern_given = True
            else:
                paths.append(w)
            i += 1
        if not paths and rec:
            paths = [Word(".")]
        vs += [self.v_read(self.tg(w), recursive=rec) for w in paths]
        return worst(vs, safe("在项目里搜索"))

    def h_findstr(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        rec = "s" in flags
        pattern_given = any(f.startswith(("c:", "g:")) for f in flags)
        vs = []
        for f in flags:
            if f.startswith(("g:", "f:")):
                vs.append(self.v_read(self.tg(_w(f[2:]))))
        paths = rest if pattern_given else rest[1:]
        if not paths and rec:
            paths = [Word("*")]
        vs += [self.v_read(self.tg(w), recursive=rec) for w in paths]
        return worst(vs, safe("在项目里搜索"))

    def h_find(self, c, a, name):
        if c.shell == "cmd" or (len(a) > 1 and a[1].text.startswith("/")) and c.shell != "bash":
            flags, rest = self.wflags(a[1:])
            return worst([self.v_read(self.tg(w)) for w in rest[1:]], safe("在文件里查找文字"))
        args = a[1:]
        paths, i = [], 0
        while i < len(args) and not (args[i].text.startswith("-") or args[i].text in ("(", "!", ")", "\\(")):
            paths.append(args[i])
            i += 1
        expr = args[i:]
        texts = [w.text for w in expr]
        if not paths:
            paths = [Word(".")]
        filters = ("-name", "-iname", "-path", "-ipath", "-regex", "-iregex", "-wholename", "-iwholename", "-newer",
                   "-mtime", "-mmin", "-size", "-empty", "-user", "-perm", "-type")
        name_pat = None
        for k, t in enumerate(texts):
            if t in ("-name", "-iname") and k + 1 < len(texts):
                name_pat = texts[k + 1]
        filtered = any(t in filters for t in texts)
        narrowed = not name_pat and any(t in filters and t != "-type" for t in texts)   # by age, size, path ...

        def deletes():
            out = []
            for p in paths:
                base = self.tg(p)
                if not filtered:
                    out.append(self.v_delete(base, True))
                    continue
                v = self.v_delete(Target(base.path, name_pat or "?", p.text), True)
                if narrowed and v.level == DANGER and _same(base.path, self.ctx.project):
                    v = ask_no("按条件批量删除项目里的文件")       # filtered by age / size: can't tell how much
                out.append(v)
            return out

        vs = []
        for k, t in enumerate(texts):
            if t == "-delete":
                vs += deletes()
            elif t in ("-exec", "-execdir", "-ok", "-okdir"):
                inner = []
                for w in expr[k + 1:]:
                    if w.text in (";", "\\;", "+"):
                        break
                    if "{}" in w.text:
                        nw = Word(w.text, raw="（find 找到的文件）")
                        base = self.tg(paths[0])
                        nw.under = (base.path, name_pat or "?") if filtered else (base.path, None)
                        inner.append(nw)
                    else:
                        inner.append(w)
                if inner and _canon(inner[0].text, c.shell)[0] in _DELETERS and any(w.under for w in inner[1:]):
                    vs += deletes()                       # find's matches come from the whole tree: recursive
                    rest = [w for w in inner if w.under is None]
                    if len(rest) > 1:
                        vs.append(self.run(c, rest))
                elif inner:
                    vs.append(self.run(c, inner))
            elif t in ("-fprint", "-fprint0", "-fprintf", "-fls") and k + 1 < len(expr):
                vs.append(self.v_write(self.tg(expr[k + 1])))
        vs += [self.v_read(self.tg(p), listing=True) for p in paths]
        return worst(vs, safe("查找文件"))

    def h_sort(self, c, a, name):
        args = a[1:]
        if c.shell == "cmd":
            flags, rest = self.wflags(args)
            vs = [self.v_read(self.tg(w)) for w in rest]
            for f in flags:
                if f.startswith("o"):
                    vs.append(ask_no("sort /o 会写文件"))
            return worst(vs, safe("排序"))
        vs, i = [], 0
        while i < len(args):
            t = args[i].text
            if t in ("-o",) and i + 1 < len(args):
                vs.append(self.v_write(self.tg(args[i + 1])))
                i += 2
                continue
            if t.startswith("--output="):
                vs.append(self.v_write(self.tg(_w(t.split("=", 1)[1]))))
            elif t.startswith("-o") and len(t) > 2:
                vs.append(self.v_write(self.tg(_w(t[2:]))))
            elif not t.startswith("-"):
                vs.append(self.v_read(self.tg(args[i])))
            i += 1
        return worst(vs, safe("排序"))

    def h_uniq(self, c, a, name):
        p = self.pos(a[1:])
        vs = [self.v_read(self.tg(p[0]))] if p else []
        if len(p) > 1:
            vs.append(self.v_write(self.tg(p[1])))
        return worst(vs, safe("去重"))

    def h_tee(self, c, a, name):
        return worst([self.v_write(self.tg(w)) for w in self.pos(a[1:])], safe("输出到屏幕"))

    def h_awk(self, c, a, name):
        args, vs, prog, i = a[1:], [], None, 0
        while i < len(args):
            t = args[i].text
            if t in ("-f",) and i + 1 < len(args):
                vs.append(self.v_read(self.tg(args[i + 1])))
                prog = _read_small(self.tg(args[i + 1]).path or "") or ""
                i += 2
                continue
            if t in ("-v", "-F") and i + 1 < len(args):
                i += 2
                continue
            if t.startswith("-") and len(t) > 1:
                i += 1
                continue
            if prog is None:
                prog = t
            elif not re.match(r"^[A-Za-z_]\w*=", t):
                vs.append(self.v_read(self.tg(args[i])))
            i += 1
        if prog and re.search(r"\bsystem\s*\(|\|\s*\"|\"\s*\||\bprint[^;}\n]*>\s*\"?[^\s;}=]", prog):
            vs.append(ask_no("awk 程序会运行命令或写文件"))
        return worst(vs, safe("处理文字（awk）"))

    def h_sed(self, c, a, name):
        args, vs, script, files, inplace, i = a[1:], [], None, [], False, 0
        while i < len(args):
            t = args[i].text
            if t in ("-e", "--expression") and i + 1 < len(args):
                script = (script or "") + "\n" + args[i + 1].text
                i += 2
                continue
            if t in ("-f", "--file") and i + 1 < len(args):
                vs.append(self.v_read(self.tg(args[i + 1])))
                script = (script or "") + "\n" + (_read_small(self.tg(args[i + 1]).path or "") or "")
                i += 2
                continue
            if t.startswith("--expression="):
                script = (script or "") + "\n" + t.split("=", 1)[1]
            elif t.startswith("-i") or t.startswith("--in-place") or (re.fullmatch(r"-[a-zA-Z]+", t) and "i" in t):
                inplace = True
            elif t.startswith("-") and len(t) > 1:
                pass
            elif script is None:
                script = t
            else:
                files.append(args[i])
            i += 1
        if script and re.search(r"(?:^|[;\n}])\s*[0-9,$/!]*\s*[we]\b|/[gpIiM0-9]*w\s+\S", script):
            vs.append(ask_no("sed 脚本会写文件或运行命令"))
        for w in files:
            vs.append(self.v_write(self.tg(w)) if inplace else self.v_read(self.tg(w)))
        return worst(vs, safe("处理文字（sed）"))

    def h_jq(self, c, a, name):
        p = self.pos(a[1:])
        return worst([self.v_read(self.tg(w)) for w in p[1:]], safe("处理 JSON"))

    def h_xxd(self, c, a, name):
        p = self.pos(a[1:])
        rev = any(w.text in ("-r", "-revert") for w in a[1:])
        vs = [self.v_read(self.tg(p[0]))] if p else []
        if len(p) > 1:
            vs.append(self.v_write(self.tg(p[1])) if rev or len(p) > 1 else None)
        return worst(vs, safe("查看十六进制"))

    def h_inplace(self, c, a, name):
        return worst([self.v_write(self.tg(w)) for w in self.pos(a[1:])], safe(name))

    def h_split(self, c, a, name):
        p = self.pos(a[1:])
        vs = [self.v_read(self.tg(p[0]))] if p else []
        vs.append(self.v_write(self.tg(p[1])) if len(p) > 1 else self.v_write(Target(self.cwd, None, ".")))
        return worst(vs)

    # -- deleting, creating, copying, moving
    def h_rm(self, c, a, name):
        args = a[1:]
        rec = name == "rimraf" or self.has_short(args, "rR", ("--recursive",))
        if name in ("unlink", "shred", "srm"):
            rec = False
        targets = self.pos(args)
        if not targets and c.piped:
            return ask_no("删除管道送来的文件")
        return worst([self.v_delete(self.tg(w), rec) for w in targets], safe("没有要删除的东西"))

    def h_rmdir(self, c, a, name):
        if c.shell == "cmd":
            flags, rest = self.wflags(a[1:])
            return worst([self.v_delete(self.tg(w), "s" in flags) for w in rest], safe("没有要删除的东西"))
        return worst([self.v_delete(self.tg(w), False) for w in self.pos(a[1:])], safe("没有要删除的东西"))

    def h_del(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        rec = "s" in flags
        vs = []
        for w in rest:
            t = self.tg(w)
            if rec and t.pattern is None:   # del /s x.txt deletes x.txt in every subfolder
                vs.append(self.v_delete(Target(self.cwd if not re.search(r"[\\/]", w.text) else
                                               ntpath.dirname(t.path or "") or None, ntpath.basename(t.path or w.text),
                                               w.text), True))
            else:
                vs.append(self.v_delete(t, rec))
        return worst(vs, safe("没有要删除的东西"))

    def h_mkdir(self, c, a, name):
        args = a[1:]
        if c.shell == "cmd":
            _, args = self.wflags(args)
        return worst([self.v_write(self.tg(w)) for w in self.pos(args)], safe("建文件夹"))

    def h_touch(self, c, a, name):
        args = a[1:]
        vs, skip = [], False
        for i, w in enumerate(args):
            if skip:
                skip = False
                continue
            if w.text in ("-d", "-t", "-r", "--date", "--reference"):
                skip = True
                continue
            if w.text.startswith("-"):
                continue
            vs.append(self.v_write(self.tg(w)))
        return worst(vs, safe("建文件"))

    def h_cp(self, c, a, name):
        args = a[1:]
        if name in ("copy", "xcopy") or c.shell == "cmd":
            flags, rest = self.wflags(args)
            rec = name == "xcopy" and bool(flags & {"s", "e"})
            rest = [w for w in rest if w.text != "+"]
        else:
            rec = self.has_short(args, "rRa", ("--recursive", "--archive"))
            rest = self.pos(args)
            tdir = next((args[i + 1] for i, w in enumerate(args[:-1]) if w.text == "-t"), None) or \
                next((_w(w.text.split("=", 1)[1]) for w in args if w.text.startswith("--target-directory=")), None)
            if tdir is not None:
                rest = [w for w in rest if w is not tdir] + [tdir]
        if not rest:
            return safe("复制")
        if len(rest) == 1:
            rest = rest + [Word(".")]
        srcs, dst = rest[:-1], rest[-1]
        vs = [self.v_read(self.tg(w), recursive=rec or self.tg(w).pattern is not None) for w in srcs]
        vs.append(self.v_write(self.tg(dst)))
        return worst(vs, safe("复制"))

    def h_robocopy(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        if len(rest) < 2:
            return ask("robocopy 参数不全")
        src, dst = self.tg(rest[0]), self.tg(rest[1])
        vs = [self.v_read(src, recursive=True), self.v_write(dst)]
        if flags & {"mir", "purge"}:
            vs.append(self.v_delete(dst, True))
        if flags & {"move", "mov"}:
            vs.append(self.v_delete(src, "move" in flags))
        return worst(vs, safe("复制"))

    def h_mv(self, c, a, name):
        args = a[1:]
        if c.shell == "cmd" or name in ("move", "ren", "rename"):
            _, rest = self.wflags(args)
        else:
            rest = self.pos(args)
            tdir = next((args[i + 1] for i, w in enumerate(args[:-1]) if w.text == "-t"), None)
            if tdir is not None:
                rest = [w for w in rest if w is not tdir] + [tdir]
        if len(rest) < 2:
            return ask("移动的参数不全")
        srcs, dst = rest[:-1], rest[-1]
        vs = [self.v_move(self.tg(w)) for w in srcs]
        if name in ("ren", "rename") and srcs:
            src = self.tg(srcs[0])
            base = ntpath.dirname(src.path) if src.path and not src.path.startswith("<") else None
            dst_t = Target(ntpath.join(base, dst.text) if base else None, None, dst.text)
            vs.append(self.v_write(dst_t))
        else:
            vs.append(self.v_write(self.tg(dst)))
        return worst(vs, safe("移动"))

    def h_ln(self, c, a, name):
        if name == "mklink":
            flags, rest = self.wflags(a[1:])
            if len(rest) < 2:
                return ask("mklink 参数不全")
            return self._link(self.tg(rest[1]), self.tg(rest[0]))
        p = self.pos(a[1:])
        if not p:
            return safe("链接")
        return self._link(self.tg(p[0]), self.tg(p[1]) if len(p) > 1 else Target(self.cwd, None, "."))

    def _link(self, target, link):
        """A link at `link` pointing to `target`. A link inside the project to somewhere else would make later
        reads / writes / deletes 'in the project' land outside it, so that needs a look."""
        vs = [self.v_read(target, recursive=True), self.v_write(link)]
        ctx = self.ctx
        if link.path and ctx.zone(link.path) == "project" and (target.path is None or ctx.zone(target.path) != "project"):
            vs.append(ask_no("在项目里建指向项目外的链接（以后经它的改动会落在 %s）" % ctx.short(target.path)))
        return worst(vs)

    def h_chmod(self, c, a, name):
        args = a[1:]
        rec = self.has_short(args, "R", ("--recursive",))
        p = self.pos(args)
        if name in ("chmod", "chown", "chgrp") and not any(w.text.startswith("--reference") for w in args):
            p = p[1:]
        if name == "setfacl":
            p = [w for w in p if not re.match(r"^[ugom]:|^d:", w.text)]
        return worst([self.v_modify(self.tg(w), rec) for w in p], safe("改属性"))

    def h_attrib(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        changes = [w for w in rest if re.fullmatch(r"[+-][rahsiolxvpu]", w.text.lower())]
        paths = [w for w in rest if w not in changes]
        if not changes:
            return worst([self.v_read(self.tg(w), listing=True) for w in paths], safe("查看文件属性"))
        return worst([self.v_modify(self.tg(w), "s" in flags) for w in paths] or [ask("改文件属性")])

    def h_icacls(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        if name == "takeown":
            paths = [w for w in a[1:] if not w.text.startswith("/")]
            return worst([self.v_modify(self.tg(w), True) for w in paths] or [ask_no("改文件所有者")])
        mod = {"grant", "deny", "remove", "reset", "setowner", "restore", "setintegritylevel", "e", "g", "r", "p", "d"}
        if not any(f.split(":")[0] in mod or f.startswith(("grant", "deny", "inheritance", "remove")) for f in flags):
            return worst([self.v_read(self.tg(w), listing=True) for w in rest[:1]], safe("查看权限"))
        target = rest[:1]
        return worst([self.v_modify(self.tg(w), "t" in flags) for w in target] or [ask_no("改文件权限")])

    def h_dd(self, c, a, name):
        vs = []
        for w in a[1:]:
            if w.text.startswith("if="):
                vs.append(self.v_read(self.tg(_w(w.text[3:]))))
            elif w.text.startswith("of="):
                vs.append(self.v_write(self.tg(_w(w.text[3:]))))
        return worst(vs, safe("dd"))

    def h_truncate(self, c, a, name):
        args, vs, skip = a[1:], [], False
        for w in args:
            if skip:
                skip = False
                continue
            if w.text in ("-s", "-r", "--size", "--reference"):
                skip = True
                continue
            if w.text.startswith("-"):
                continue
            vs.append(self.v_write(self.tg(w)))
        return worst(vs, safe(name))

    def h_archive(self, c, a, name):
        args = a[1:]
        vs = []
        if name == "tar":
            first = args[0].text if args else ""
            letters = first.lstrip("-") if first and not first.startswith("--") else ""
            mode_x = "x" in letters or any(w.text in ("-x", "--extract", "--get") for w in args)
            mode_t = "t" in letters or any(w.text in ("-t", "--list") for w in args)
            archive, cdir, files, i = None, None, [], 0
            while i < len(args):
                t = args[i].text
                if t in ("-f", "--file") and i + 1 < len(args):
                    archive = args[i + 1]
                    i += 2
                    continue
                if t.startswith("--file="):
                    archive = _w(t.split("=", 1)[1])
                elif t in ("-C", "--directory") and i + 1 < len(args):
                    cdir = args[i + 1]
                    i += 2
                    continue
                elif t.startswith("--directory="):
                    cdir = _w(t.split("=", 1)[1])
                elif i == 0 and not t.startswith("-") and re.fullmatch(r"[a-zA-Z]+", t):
                    if "f" in t and i + 1 < len(args):
                        archive = args[i + 1]
                        i += 2
                        continue
                elif not t.startswith("-"):
                    if archive is None and re.fullmatch(r"-?[a-zA-Z]*f", args[i - 1].text if i else ""):
                        archive = args[i]
                    else:
                        files.append(args[i])
                i += 1
            if mode_x:
                if archive is not None:
                    vs.append(self.v_read(self.tg(archive)))
                vs.append(self.v_write(self.tg(cdir) if cdir is not None else Target(self.cwd, None, ".")))
            elif mode_t:
                if archive is not None:
                    vs.append(self.v_read(self.tg(archive)))
            else:
                if archive is not None:
                    vs.append(self.v_write(self.tg(archive)))
                vs += [self.v_read(self.tg(w), recursive=True) for w in files]
            return worst(vs, safe("打包 / 解包"))
        if name in ("unzip",):
            p = self.pos(args)
            dest = next((args[i + 1] for i, w in enumerate(args[:-1]) if w.text == "-d"), None)
            vs = [self.v_read(self.tg(p[0]))] if p else []
            vs.append(self.v_write(self.tg(dest) if dest is not None else Target(self.cwd, None, ".")))
            return worst(vs)
        if name in ("7z", "7za", "7zr"):
            p = self.pos(args)
            outd = next((_w(w.text[2:]) for w in args if w.text.startswith("-o")), None)
            if not p:
                return safe("7z")
            cmd = p[0].text.lower()
            if cmd in ("x", "e"):
                vs = [self.v_read(self.tg(w)) for w in p[1:2]]
                vs.append(self.v_write(self.tg(outd) if outd else Target(self.cwd, None, ".")))
            elif cmd in ("l", "t", "h", "i"):
                vs = [self.v_read(self.tg(w)) for w in p[1:2]]
            elif cmd == "d":
                vs = [self.v_write(self.tg(w)) for w in p[1:2]]
            else:
                vs = [self.v_write(self.tg(w)) for w in p[1:2]] + [self.v_read(self.tg(w), recursive=True) for w in p[2:]]
            return worst(vs, safe("压缩 / 解压"))
        if name in ("zip",):
            p = self.pos(args)
            vs = [self.v_write(self.tg(p[0]))] if p else []
            vs += [self.v_read(self.tg(w), recursive=True) for w in p[1:]]
            return worst(vs, safe("压缩"))
        if name in ("expand", "makecab", "extrac32"):
            p = [w for w in args if not w.text.startswith(("-", "/"))]
            vs = [self.v_read(self.tg(w)) for w in p[:1]] + [self.v_write(self.tg(w)) for w in p[1:]]
            return worst(vs, safe(name))
        p = self.pos(args)
        return worst([self.v_write(self.tg(w)) for w in p] + [self.v_read(self.tg(w)) for w in p], safe(name))

    def h_patch(self, c, a, name):
        p = self.pos(a[1:])
        vs = [self.v_write(self.tg(w)) for w in p[:1]]
        if not p:
            vs.append(self.v_write(Target(self.cwd, None, ".")))
        return worst(vs, safe("打补丁"))

    # -- programs, scripts, interpreters
    def h_program(self, c, a, name):
        w0 = a[0]
        t = self.tg(w0)
        p = t.path
        ext = ntpath.splitext(p or w0.text)[1].lower()
        lang = {".sh": "bash", ".bash": "bash", ".ps1": "ps", ".bat": "cmd", ".cmd": "cmd", ".py": "python",
                ".pyw": "python", ".js": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".rb": "ruby", ".pl": "perl",
                ".php": "php"}.get(ext)
        if lang:
            return self.script(c, w0, lang)
        z = self.ctx.zone(p)
        if z == "secret":
            return secret("运行密钥文件夹里的东西：%s" % self.ctx.short(p))
        if z in ("project", "temp"):
            body = _read_small(p) if p else None
            if body and body.startswith("#!") and ("sh" in body.split("\n", 1)[0]):
                return self.script(c, w0, "bash")
            return safe("运行项目里的程序：%s" % self.ctx.short(p))
        return ask("运行项目外的程序：%s" % (self.ctx.short(p) if p else w0.text))

    def script(self, c, word, lang):
        t = self.tg(word)
        p = t.path
        if p is None:
            return ask("运行的脚本看不清：%s" % word.text)
        z = self.ctx.zone(p)
        if z == "secret":
            return secret("运行密钥文件夹里的脚本：%s" % self.ctx.short(p))
        if z not in ("project", "temp", "plans"):
            return ask("运行项目外的脚本：%s" % self.ctx.short(p))
        body = _read_small(p)
        if body is None:
            return ask("要运行的脚本还不存在或太大：%s" % self.ctx.short(p))
        v = self.code(body, lang, from_file=True)
        if v.level == SAFE:
            return safe("运行项目里的脚本：%s" % self.ctx.short(p))
        return v

    def code(self, text, lang, from_file=False):
        if lang in ("bash", "sh"):
            return self.sub(text, "bash")
        if lang == "ps":
            return self.sub(text, "ps")
        if lang == "cmd":
            return self.sub(text, "cmd")
        return scan_code(text, self.ctx, self, from_file)

    def stdin_code(self, c, lang):
        if c.body is not None:
            return self.code(c.body, lang)
        if c.piped and c.pipe_left is not None:
            left = c.pipe_left
            lname = _canon(left.argv[0].text, left.shell)[0] if left.argv else ""
            if lname in _NET_NAMES:
                return ask_no("下载后直接执行脚本")
            if lname in ("echo", "printf", "write-output", "cat", "type", "get-content"):
                if lname in ("cat", "type", "get-content"):
                    vs = []
                    for w in self.pos(left.argv[1:]):
                        t = self.tg(w)
                        body = _read_small(t.path) if t.path and self.ctx.zone(t.path) in ("project", "temp") else None
                        vs.append(self.code(body, lang) if body is not None else ask("执行管道送来的代码"))
                    return worst(vs, ask("执行管道送来的代码"))
                return self.code(" ".join(w.text for w in left.argv[1:]), lang)
            return ask("执行管道送来的代码")
        return ask("打开交互式 %s" % lang)

    def h_python(self, c, a, name):
        args, i = a[1:], 0
        while i < len(args):
            t = args[i].text
            if t == "-c" and i + 1 < len(args):
                return self.code(args[i + 1].text, "python")
            if t.startswith("-c") and len(t) > 2 and not t.startswith("--"):
                return self.code(t[2:], "python")
            if t == "-m" and i + 1 < len(args):
                return self.pymod(c, args[i + 1].text, args[i + 2:])
            if t.startswith("-m") and len(t) > 2 and not t.startswith("--"):
                return self.pymod(c, t[2:], args[i + 1:])
            if t in ("-V", "--version", "-VV", "-h", "--help", "-0", "--list", "-0p", "--list-paths"):
                return safe("查看 Python 版本")
            if t in ("-X", "-W", "--check-hash-based-pycs"):
                i += 2
                continue
            if t == "-":
                return self.stdin_code(c, "python")
            if t.startswith("-"):
                i += 1
                continue
            return self.script(c, args[i], "python")
        return self.stdin_code(c, "python")

    def pymod(self, c, mod, rest):
        m = mod.lower()
        if m in ("pip", "pip3"):
            return self.h_pkg(c, [Word("pip")] + rest, "pip")
        if m == "venv" or m == "virtualenv":
            p = self.pos(rest)
            return worst([self.v_write(self.tg(w)) for w in p], safe("建虚拟环境"))
        if m in ("http.server", "smtpd", "ftplib", "webbrowser", "ensurepip", "pdb", "idlelib", "turtledemo"):
            return ask("运行 Python 模块 %s" % mod)
        if m == "twine":
            return ask_no("上传 Python 包（twine）")
        if m in _SAFE_PYMOD or m.split(".")[0] in ("unittest", "pytest", "mypy", "ruff", "black", "coverage"):
            return safe("运行测试或检查（python -m %s）" % mod) if self.in_project() else ask("在项目外运行 python -m %s" % mod)
        if self.cwd is not None:
            rel = mod.replace(".", "\\")
            for cand in (rel + ".py", ntpath.join(rel, "__main__.py")):
                p = ntpath.join(self.cwd, cand)
                if os.path.isfile(fs(p)):
                    return self.script(c, Word(p), "python")
        return ask("运行 Python 模块：%s" % mod)

    def h_node(self, c, a, name):
        args, i = a[1:], 0
        while i < len(args):
            t = args[i].text
            if t in ("-e", "--eval", "-p", "--print") and i + 1 < len(args):
                return self.code(args[i + 1].text, "js")
            if t in ("-v", "--version", "-h", "--help"):
                return safe("查看 Node 版本")
            if t == "--test":
                return safe("运行测试（node --test）") if self.in_project() else ask("在项目外运行测试")
            if t in ("-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions"):
                i += 2
                continue
            if t == "-":
                return self.stdin_code(c, "js")
            if t.startswith("-"):
                i += 1
                continue
            return self.script(c, args[i], "js")
        return self.stdin_code(c, "js")

    def h_interp(self, c, a, name):
        args = a[1:]
        flag = {"perl": ("-e", "-E"), "ruby": ("-e",), "php": ("-r",), "lua": ("-e",), "luajit": ("-e",),
                "rscript": ("-e",), "julia": ("-e", "--eval"), "deno": ("eval",), "bun": ("-e", "--eval")}.get(name, ())
        for i, w in enumerate(args):
            if w.text in flag and i + 1 < len(args):
                return self.code(args[i + 1].text, name)
            if w.text in ("-v", "--version", "-V"):
                return safe("查看版本")
        if name == "perl" and any(w.text.startswith("-i") or w.text == "-pi" for w in args):
            return ask("perl 会原地改文件")
        p = self.pos(args)
        if name in ("deno", "bun") and p and p[0].text in ("test", "fmt", "lint", "check", "bench", "build"):
            return safe("运行 %s %s" % (name, p[0].text)) if self.in_project() else ask("在项目外运行 %s" % name)
        if name in ("deno", "bun") and p and p[0].text == "run":
            p = p[1:]
        if name == "bun" and p and p[0].text in ("install", "add", "remove", "update", "x", "create", "upgrade"):
            return self.h_pkg(c, a, "bun")
        if name in ("java",) and any(w.text == "-jar" for w in args):
            jar = next((args[i + 1] for i, w in enumerate(args[:-1]) if w.text == "-jar"), None)
            if jar is not None:
                t = self.tg(jar)
                return safe("运行项目里的程序") if self.ctx.zone(t.path) == "project" else ask("运行项目外的 jar")
        if p:
            return self.script(c, p[0], name)
        return self.stdin_code(c, name)

    def h_npx(self, c, a, name):
        args = [w for w in a[1:]]
        while args and args[0].text.startswith("-"):
            if args[0].text in ("-p", "--package", "-c", "--call") and len(args) > 1:
                if args[0].text in ("-c", "--call"):
                    return self.sub(args[1].text, "bash")
                args = args[2:]
                continue
            args = args[1:]
        if not args:
            return ask("npx")
        tool = args[0].text.split("@")[0].lower() if not args[0].text.startswith("@") else args[0].text.lower()
        if tool == "rimraf":
            return worst([self.v_delete(self.tg(w), True) for w in self.pos(args[1:])], safe("rimraf"))
        if tool in _SAFE_NPX:
            if tool == "playwright" and len(args) > 1 and args[1].text == "install":
                return ask("下载浏览器（playwright install）")
            return safe("运行开发工具（%s）" % tool) if self.in_project() else ask("在项目外运行 %s" % tool)
        return ask("用 npx 下载并运行：%s" % args[0].text)

    def h_shell(self, c, a, name):
        args, i = a[1:], 0
        while i < len(args):
            t = args[i].text
            if t == "-c" and i + 1 < len(args):
                return self.sub(args[i + 1].text, "bash")
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", t) and i + 1 < len(args):
                return self.sub(args[i + 1].text, "bash")
            if t in ("--version", "-version"):
                return safe("查看版本")
            if t == "-s" or t == "-":
                return self.stdin_code(c, "bash")
            if t.startswith("-") or t.startswith("+"):
                i += 1
                continue
            return self.script(c, args[i], "bash")
        return self.stdin_code(c, "bash")

    def h_wsl(self, c, a, name):
        args = list(a[1:])
        while args and args[0].text.startswith("-"):
            if args[0].text in ("-e", "--exec"):
                args = args[1:]
                break
            if args[0].text in ("-d", "--distribution", "-u", "--user", "--cd") and len(args) > 1:
                args = args[2:]
                continue
            if args[0].text in ("--shutdown", "--terminate", "-t", "--unregister", "--install", "--set-default",
                                "--import", "--export", "--update", "--set-version"):
                return ask_no("改 WSL 本身（%s）" % args[0].text)
            if args[0].text in ("-l", "--list", "--status", "--version", "-v", "--help"):
                return safe("查看 WSL 信息")
            args = args[1:]
        if not args:
            return ask("打开 WSL")
        return self.sub(" ".join(w.raw if w.raw else w.text for w in args), "bash")

    def h_cmd(self, c, a, name):
        args = a[1:]
        for i, w in enumerate(args):
            t = w.text.lower()
            if t in ("/c", "//c", "/k", "//k", "-c", "/r", "//r") or (re.fullmatch(r"//?[a-z:]*[ck]", t) and len(t) <= 6):
                rest = args[i + 1:]
                if not rest:
                    return safe("cmd")
                text = rest[0].text if len(rest) == 1 else " ".join(x.text if not x.quoted or " " not in x.text
                                                                    else '"%s"' % x.text for x in rest)
                return self.sub(text, "cmd")
        if c.body is not None:
            return self.sub(c.body, "cmd")
        return ask("打开 cmd")

    def h_powershell(self, c, a, name):
        args, i = a[1:], 0
        cwd = None
        while i < len(args):
            t = args[i].text.lower()
            key = t.lstrip("-/")
            if not t.startswith(("-", "/")):
                return self.sub(" ".join(w.text if not w.quoted or " " not in w.text else "'%s'" % w.text
                                         for w in args[i:]), "ps", cwd)
            if key in ("c", "co", "com", "comm", "comma", "comman", "command"):
                rest = args[i + 1:]
                if not rest:
                    return safe("powershell")
                if rest[0].text == "-":
                    return self.stdin_code(c, "ps")
                text = rest[0].text if len(rest) == 1 else " ".join(
                    w.text if not w.quoted or " " not in w.text else "'%s'" % w.text for w in rest)
                return self.sub(text, "ps", cwd)
            if key in ("e", "ec", "en", "enc", "enco", "encod", "encode", "encoded", "encodedcommand", "encodedc"):
                if i + 1 >= len(args):
                    return ask_no("powershell 编码命令看不清")
                try:
                    text = base64.b64decode(args[i + 1].text).decode("utf-16-le")
                except (ValueError, UnicodeDecodeError):
                    return danger("无法解码的 powershell 编码命令")
                return worst([self.sub(text, "ps", cwd), ask("powershell 编码命令")])
            if key in ("f", "fi", "fil", "file"):
                if i + 1 < len(args):
                    return self.script(c, args[i + 1], "ps")
                return ask("powershell -File")
            if key in ("wd", "workingdirectory", "working", "workingdir") and i + 1 < len(args):
                cwd = self.tg(args[i + 1]).path
                i += 2
                continue
            if key in ("executionpolicy", "ep", "ex", "exec", "windowstyle", "w", "inputformat", "if",
                       "outputformat", "of", "version", "v", "configurationname", "psconsolefile", "settingsfile",
                       "customshellpath", "configurationfile", "encodedarguments", "ea") and i + 1 < len(args):
                i += 2
                continue
            if key in ("version", "help", "?", "h") and i + 1 >= len(args):
                return safe("查看版本")
            i += 1
        if c.body is not None:
            return self.sub(c.body, "ps")
        if c.piped:
            return self.stdin_code(c, "ps")
        return ask("打开 PowerShell")

    def h_eval(self, c, a, name):
        if any(w.dynamic for w in a[1:]):
            return ask_no("eval 的内容看不清")
        return self.sub(" ".join(w.text for w in a[1:]), "bash")

    def h_source(self, c, a, name):
        p = self.pos(a[1:])
        return self.script(c, p[0], "bash") if p else ask("source")

    def wrapper_inner(self, a, name):
        args = list(a[1:])
        opts_with_arg = {"sudo": ("-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-T"),
                         "doas": ("-u", "-C"), "nice": ("-n", "--adjustment"), "ionice": ("-c", "-n", "-p"),
                         "stdbuf": ("-i", "-o", "-e"), "timeout": ("-s", "-k", "--signal", "--kill-after"),
                         "env": ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"),
                         "flock": ("-w", "--timeout", "-E", "--conflict-exit-code"), "watch": ("-n", "--interval"),
                         "xargs": ("-n", "-I", "-L", "-P", "-d", "-E", "-s", "-a", "--max-args", "--max-procs",
                                   "--delimiter", "--arg-file", "-i")}.get(name, ())
        env_split = None
        while args:
            t = args[0].text
            if name == "env" and re.match(r"^[A-Za-z_]\w*=", t):
                args = args[1:]
                continue
            if not t.startswith("-") or t == "-":
                break
            if t == "--":
                args = args[1:]
                break
            if name == "env" and t in ("-S", "--split-string") and len(args) > 1:
                env_split = args[1].text
                args = args[2:]
                continue
            if t in opts_with_arg and len(args) > 1:
                args = args[2:]
                continue
            args = args[1:]
        if name == "timeout" and args:
            args = args[1:]
        if name == "flock" and args:
            if args[0].text in ("-c", "--command") and len(args) > 1:
                return None, args[1].text
            args = args[1:]
            if args and args[0].text in ("-c", "--command") and len(args) > 1:
                return None, args[1].text
        return args, env_split

    def h_db(self, c, a, name):
        """Database command lines. A SQLite / DuckDB file inside the project is like any project file (it gets backed
        up before a write); a database server can't be backed up from here, so writes there need a look and
        dropping / emptying tables is treated as irreversible."""
        kind = {"sqlite3": "file", "sqlite": "file", "duckdb": "file", "redis-cli": "redis", "mongosh": "mongo",
                "mongo": "mongo"}.get(name, "sql")
        if name in ("dropdb",):
            return danger("删除整个数据库（%s）" % name)
        if name in ("createdb", "pg_dump", "mysqldump", "pg_dumpall"):
            outs = [self.v_write(self.tg(w)) for w in self._opt_values(a[1:], ("-f", "--file", "-r", "--result-file"))]
            return worst(outs + [ask("%s" % ("建数据库" if name == "createdb" else "导出数据库"))])
        if name == "pg_restore":
            if any(w.text in ("-c", "--clean") for w in a[1:]):
                return danger("恢复前先清空数据库（pg_restore --clean），没法撤销")
            return ask_no("把备份写进数据库（pg_restore）")
        if name == "mysqladmin":
            if any(w.text.lower() == "drop" for w in a[1:]):
                return danger("删除整个数据库（mysqladmin drop）")
            return ask_no("数据库管理命令（mysqladmin）")
        vals = {"file": ("-cmd", "-init", "-separator", "-newline", "-nullvalue", "-mmap", "-vfs", "-lookaside",
                         "-pagecache", "-heap", "-maxsize"),
                "sql": ("-c", "--command", "-f", "--file", "-h", "--host", "-d", "--dbname", "-U", "--username", "-p",
                        "--port", "-o", "--output", "-e", "--execute", "-D", "--database", "-u", "--user", "-Q", "-q",
                        "-i", "-S", "--query", "-P", "--password"),
                "redis": ("-h", "-p", "-a", "-n", "-u", "--user", "--pass", "-s", "-r", "-i", "--tls-cert",
                          "--tls-key", "--cacert"),
                "mongo": ("--eval", "--host", "--port", "-u", "--username", "-p", "--password", "--file", "-f",
                          "--authenticationDatabase")}[kind]
        named, pos, args, i = {}, [], a[1:], 0
        while i < len(args):
            t = args[i].text
            key, _, inline = t.partition("=") if t.startswith("--") else (t, "", "")
            if key in vals and (inline or i + 1 < len(args)):
                named.setdefault(key, []).append(Word(inline) if inline else args[i + 1])
                i += 1 if inline else 2
                continue
            if kind == "sql" and re.fullmatch(r"-[cefQqi].+", t) and t[:2] in vals:
                named.setdefault(t[:2], []).append(Word(t[2:]))
            elif not t.startswith("-") or t == "-":
                pos.append(args[i])
            i += 1
        texts, unknown, vs = [], False, []

        def from_file(w):
            t = self.tg(w)
            vs.append(self.v_read(t))
            body = _read_small(t.path) if t.path and self.ctx.zone(t.path) in ("project", "temp") else None
            if body is None:
                return True
            texts.append(body)
            return False

        for k in ("-c", "--command", "-e", "--execute", "-Q", "-q", "--query", "-cmd", "--eval"):
            texts += [w.text for w in named.get(k, [])]
        for k in ("-f", "--file", "-i", "-init"):
            for w in named.get(k, []):
                unknown = from_file(w) or unknown
        for k in ("-o", "--output"):
            vs += [self.v_write(self.tg(w)) for w in named.get(k, [])]
        db = None
        if kind == "file":
            db = pos[0] if pos else None
            texts += [w.text for w in pos[1:]]
        elif kind == "redis":
            texts += [" ".join(w.text for w in pos)] if pos else []
        elif kind == "mongo":
            for w in pos:
                if w.text.lower().endswith(".js"):
                    unknown = from_file(w) or unknown
        if c.body:
            texts.append(c.body)
        for op, w in c.redirs:
            if op == "<":
                unknown = from_file(w) or unknown
        if c.piped and c.pipe_left is not None and c.pipe_left.argv:
            left = _canon(c.pipe_left.argv[0].text, c.pipe_left.shell)[0]
            if left in ("echo", "printf", "write-output"):
                texts.append(" ".join(w.text for w in c.pipe_left.argv[1:]))
            elif left in ("cat", "type", "get-content") and len(c.pipe_left.argv) > 1:
                unknown = from_file(c.pipe_left.argv[1]) or unknown
            else:
                unknown = True
        joined = "\n".join(x for x in texts if x)
        if not joined.strip():
            unknown = True
        if kind == "redis":
            cls = "destruct" if _REDIS_DESTRUCT.search(joined) else "write" if _REDIS_WRITE.search(joined) else "read"
        elif kind == "mongo":
            cls = "destruct" if _MONGO_DESTRUCT.search(joined) else "write" if _MONGO_WRITE.search(joined) else "read"
        else:
            cls = "destruct" if _SQL_DESTRUCT.search(joined) else "write" if _SQL_WRITE.search(joined) else "read"
        if unknown and cls == "read":
            cls = "unknown"
        if kind == "file":
            if db is None or db.text in (":memory:", ""):
                vs.append(safe("内存数据库（不落盘）"))
                return worst(vs)
            t = self.tg(db)
            z = self.ctx.zone(t.path) if t.path else "unknown"
            short = self.ctx.short(t.path) if t.path else db.text
            if z == "secret":
                return secret("打开密钥文件夹里的数据库：%s" % short)
            if z in ("project", "temp"):
                if cls == "read":
                    vs.append(safe("查询项目里的数据库：%s" % short))
                else:
                    self.keep("write", t)
                    vs.append({"destruct": ask_no("会删除或整表改写数据库里的数据：%s（会先备份）" % short),
                               "write": safe("改项目里的数据库：%s（会先备份）" % short),
                               "unknown": ask("打开数据库命令行：%s（会先备份）" % short)}[cls])
                return worst(vs)
            if cls == "read":
                vs.append(self.v_read(t))
            elif cls == "destruct":
                vs.append(danger("会删除或整表改写项目外数据库里的数据：%s" % short))
            else:
                vs += [self.v_write(t), ask_no("改项目外的数据库：%s" % short)]
            return worst(vs)
        vs.append({"read": ask("查询数据库（%s）" % name),
                   "write": ask_no("改数据库（%s），没法自动备份" % name),
                   "destruct": danger("会删除或整表改写数据库里的数据（%s），没法撤销" % name),
                   "unknown": ask_no("打开数据库命令行（%s），看不到要执行的语句" % name)}[cls])
        return worst(vs)

    @staticmethod
    def _opt_values(args, keys):
        out = []
        for i, w in enumerate(args):
            k, _, v = w.text.partition("=")
            if k in keys:
                if v:
                    out.append(Word(v))
                elif i + 1 < len(args):
                    out.append(args[i + 1])
        return out

    def h_wrapper(self, c, a, name):
        if name == "start" and c.shell in ("cmd", "bash"):
            args = list(a[1:])
            if args and args[0].quoted:
                args = args[1:]
            while args and re.fullmatch(r"/[a-zA-Z]+", args[0].text):
                if args[0].text.lower() == "/d" and len(args) > 1:
                    args = args[2:]
                    continue
                args = args[1:]
            if not args:
                return ask("打开新窗口")
            if re.match(r"^[a-z]+://", args[0].text.lower()):
                return ask("打开网址：%s" % _host(args[0].text))
            return worst([self.run(c, args), ask("在新窗口里运行：%s" % args[0].text)])
        if name == "call" and c.shell == "cmd":
            if len(a) > 1 and a[1].text.startswith(":"):
                return safe("调用批处理里的标签")
            return self.run(c, a[1:]) if len(a) > 1 else safe("call")
        if name == "time" and c.shell == "cmd":
            return self.h_date(c, a, name)
        if name == "timeout" and c.shell == "cmd":
            return safe("等待")
        if name == "exec" and len(a) == 1:
            return safe("exec")
        inner, text = self.wrapper_inner(a, name)
        if inner is None:
            v = self.sub(text, "bash")
        elif text is not None and not inner:
            v = self.sub(text, "bash")
        elif not inner:
            if name == "env":
                return safe("显示环境变量")
            return safe(name)
        elif name == "watch" and not any(w.text == "-x" for w in a[1:]):
            v = self.sub(" ".join(w.text for w in inner), "bash")
        elif name == "xargs":
            src = self.pipe_source(c)
            extra = Word("{}", raw="（管道传入的路径）")
            if src is not None:
                extra.under = src
            if any("{}" in w.text for w in inner) or any(w.text in ("-I", "-i") for w in a[1:]):
                repl = next((a[i + 1].text for i, w in enumerate(a[1:-1], 1) if w.text in ("-I",)), "{}")
                inner2 = []
                for w in inner:
                    if repl in w.text:
                        nw = Word(w.text, raw="（管道传入的路径）")
                        nw.under = extra.under
                        if nw.under is None:
                            nw.dynamic = True
                        inner2.append(nw)
                    else:
                        inner2.append(w)
                v = self.run(c, inner2)
            else:
                if extra.under is None:
                    extra.dynamic = True
                v = self.run(c, inner + [extra])
        else:
            v = self.run(c, inner)
        if name in ("sudo", "doas") and self.ctx.posix:
            return worst([v, danger("以管理员（root）身份运行（%s）：cc-free 不替你提权" % name)])
        if name in ("sudo", "doas", "runas", "gsudo"):
            return worst([v, ask_no("以管理员身份运行")])
        return v

    def pipe_source(self, c):
        """What a pipeline feeds in, as (folder, pattern) for xargs / Remove-Item; None if unknown."""
        left = c.pipe_left if c.piped else None
        if left is None or not left.argv:
            return None
        lname = _canon(left.argv[0].text, left.shell)[0]
        if lname in ("find",):
            args = left.argv[1:]
            p = next((w for w in args if not w.text.startswith("-")), None)
            pat = next((args[i + 1].text for i, w in enumerate(args[:-1]) if w.text in ("-name", "-iname")), None)
            base = self.tg(p).path if p is not None else self.cwd
            return (base, pat or "?") if base else None
        if lname in ("ls", "dir", "get-childitem", "git", "fd", "rg", "grep"):
            if lname in ("get-childitem", "ls", "dir"):
                if left.shell == "ps" or lname == "get-childitem":
                    named, pos = _ps_params(left.argv[1:])
                    vals = _psv(named, "path", "literalpath") + pos
                    filt = (_psv(named, "filter", "include") or [None])[0]
                else:
                    vals, filt = self.pos(left.argv[1:]), None
                t = self.tg(vals[0]) if vals else Target(self.cwd)
                pat = filt.text if filt is not None else (t.pattern or "?")
                return (t.path, pat) if t.path else None
            base = self.cwd
            return (base, "?") if base else None
        return None

    # -- git and package managers
    def h_git(self, c, a, name):
        args, i, cwd = a[1:], 0, self.cwd
        while i < len(args) and args[i].text.startswith("-"):
            t = args[i].text
            if t == "-C" and i + 1 < len(args):
                cwd = self.ctx.resolve(args[i + 1].text, self.cwd, "bash" if c.shell == "bash" else "file")
                i += 2
                continue
            if t == "-c" and i + 1 < len(args):
                if re.match(r"(?i)(core\.(hookspath|sshcommand|pager|editor|fsmonitor|askpass)|alias\.|.*\.(command|program|helper|textconv|cmd)|filter\.)",
                            args[i + 1].text):
                    return ask_no("git -c 的配置能运行任意命令")
                i += 2
                continue
            if t in ("--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env") and i + 1 < len(args):
                i += 2
                continue
            if t in ("--version", "--help", "--exec-path", "--html-path", "--man-path", "--info-path"):
                return safe("查看 git 信息")
            i += 1
        if i >= len(args):
            return safe("git")
        sub = args[i].text.lower()
        rest = args[i + 1:]
        texts = [w.text for w in rest]
        inproj = cwd is not None and _under(cwd, self.ctx.project)
        where = "" if inproj else "（在项目外的仓库）"

        def local(reason):
            return safe(reason) if inproj else ask_no(reason + where)

        if sub in _GIT_READ:
            if sub == "reflog" and texts[:1] and texts[0] in ("expire", "delete"):
                return ask_no("删除 git 的操作记录（reflog）")
            if sub == "stash" and texts[:1] and texts[0] in ("drop", "clear"):
                return ask_no("丢掉暂存的改动（git stash %s）" % texts[0])
            return safe("git 只读命令（%s）" % sub) if inproj else ask("查看项目外的仓库（git %s）" % sub)
        if sub == "push":
            force = any(t in ("-f", "--force", "--mirror", "--delete", "-d", "--prune") or t.startswith(
                ("--force-with-lease", "--force-if-includes")) for t in texts)
            refs = [t for t in texts if not t.startswith("-")]
            if force or any(r.startswith("+") or (r.startswith(":") and len(r) > 1) for r in refs[1:]):
                return danger("强制推送或删除远程分支（会覆盖远程历史）")
            return ask_no("推送到远程仓库")
        if sub in ("clone",):
            p = [w for w in rest if not w.text.startswith("-")]
            vs = [ask("从网上下载仓库：%s" % (_host(p[0].text) if p else ""))]
            if len(p) > 1:
                vs.append(self.v_write(self.tg(p[1])))
            elif p:
                nm = re.sub(r"\.git$", "", re.split(r"[/:\\]", p[0].text.rstrip("/"))[-1])
                vs.append(self.v_write(Target(ntpath.join(self.cwd, nm) if self.cwd else None, None, nm)))
            return worst(vs)
        if sub in ("fetch", "pull", "ls-remote", "remote-update"):
            return ask("从远程仓库下载（git %s）%s" % (sub, where))
        if sub == "submodule":
            if texts[:1] and texts[0] in ("status", "summary", "foreach") and texts[0] != "foreach":
                return local("git submodule %s" % texts[0])
            return ask("git submodule（可能联网）")
        if sub == "lfs":
            if texts[:1] and texts[0] == "push":
                return ask_no("上传 git lfs 文件")
            return ask("git lfs")
        if sub == "reset":
            if any(t in ("--hard", "--merge", "--keep") for t in texts):
                return ask_no("会丢掉没提交的改动（git reset %s）" % next(t for t in texts if t.startswith("--")))
            return local("git reset")
        if sub == "checkout":
            if "--" in texts or "." in texts or any(t in ("-f", "--force", "-p", "--patch", "--ours", "--theirs") for t in texts):
                return ask_no("会丢掉没提交的改动（git checkout 文件）")
            return local("切换分支")
        if sub == "restore":
            if texts and all(t in ("--staged", "-S") or not t.startswith("-") for t in texts) and any(t in ("--staged", "-S") for t in texts) \
                    and not any(t in ("--worktree", "-W") for t in texts):
                return local("取消暂存")
            return ask_no("会丢掉没提交的改动（git restore）")
        if sub == "clean":
            if any(t in ("-n", "--dry-run") or (re.fullmatch(r"-[a-zA-Z]+", t) and "n" in t) for t in texts):
                return local("预览要清理的文件")
            return ask_no("会删掉没被 git 管理的文件（git clean）")
        if sub == "stash":
            if texts[:1] and texts[0] in ("drop", "clear"):
                return ask_no("丢掉暂存的改动（git stash %s）" % texts[0])
            return local("暂存改动")
        if sub == "branch":
            if any(t in ("-D",) for t in texts) or ("--delete" in texts and ("--force" in texts or "-f" in texts)):
                return ask_no("强制删除分支")
            return local("git branch")
        if sub == "config":
            if any(t in ("--global", "--system") for t in texts) and not any(
                    t in ("--get", "--list", "-l", "--get-all", "--get-regexp", "--show-origin") for t in texts):
                return ask_no("改全局 git 配置")
            if any(t in ("--get", "--list", "-l", "--get-all", "--get-regexp", "--show-origin") for t in texts) or \
                    len([t for t in texts if not t.startswith("-")]) <= 1:
                return local("查看 git 配置")
            key = next((t for t in texts if not t.startswith("-")), "")
            if re.match(r"(?i)(core\.(hookspath|sshcommand|pager|editor|fsmonitor|askpass)|alias\.|.*\.(command|program|helper|textconv|cmd)$|filter\.)", key):
                return ask_no("git 配置能运行任意命令：%s" % key)
            return ask("改 git 配置：%s" % key)
        if sub == "remote":
            if not texts or texts[0] in ("-v", "show", "get-url", "--verbose"):
                return local("查看远程仓库")
            return ask("改远程仓库设置（git remote %s）" % texts[0])
        if sub in ("filter-branch", "filter-repo", "replace"):
            return ask_no("改写 git 历史（git %s）" % sub)
        if sub == "gc" and any(t.startswith("--prune") for t in texts):
            return ask_no("清理 git 里找不回的对象")
        if sub == "update-ref" and "-d" in texts:
            return ask_no("删除 git 引用")
        if sub == "rebase" and any(t in ("-i", "--interactive") for t in texts):
            return ask("交互式 rebase（需要编辑器）")
        if sub in ("send-email", "request-pull", "imap-send"):
            return ask_no("通过网络发送补丁")
        if sub == "archive":
            out = next((rest[k + 1] for k, w in enumerate(rest[:-1]) if w.text in ("-o", "--output")), None)
            return worst([local("打包仓库"), self.v_write(self.tg(out)) if out is not None else None])
        if sub in ("difftool", "mergetool", "gui", "gitk", "instaweb", "daemon", "web--browse"):
            return ask("git %s 会打开别的程序" % sub)
        if sub in _GIT_LOCAL:
            return local("git %s" % sub)
        return ask("git %s" % sub)

    def h_gh(self, c, a, name):
        p = [w.text for w in a[1:] if not w.text.startswith("-")]
        if not p:
            return safe("gh")
        grp, act = p[0], (p[1] if len(p) > 1 else "")
        if act in ("delete", "archive", "transfer") or (grp == "repo" and act == "rename"):
            return danger("删除或转移 GitHub 上的东西（gh %s %s）" % (grp, act))
        if act in ("list", "view", "status", "checks", "diff", "download", "clone", "browse") or grp in ("auth", "help",
                                                                                                       "version", "search", "browse"):
            if grp == "auth" and act in ("token",):
                return secret("显示 GitHub 令牌")
            return ask("查看 GitHub（gh %s %s）" % (grp, act))
        if grp == "api":
            method = next((a[i + 1].text.upper() for i, w in enumerate(a[1:-1], 1) if w.text in ("-X", "--method")), "GET")
            has_fields = any(w.text in ("-f", "-F", "--field", "--raw-field", "--input") for w in a[1:])
            if method in ("DELETE",):
                return danger("通过 GitHub API 删除东西")
            if method != "GET" or has_fields:
                return ask_no("通过 GitHub API 改东西")
            return ask("查看 GitHub API")
        return ask_no("在 GitHub 上发布或修改（gh %s %s）" % (grp, act))

    def h_pkg(self, c, a, name):
        p = [w.text for w in a[1:] if not w.text.startswith("-")]
        flags = [w.text for w in a[1:] if w.text.startswith("-")]
        sub = p[0].lower() if p else ""
        glob_flag = any(f in ("-g", "--global", "--location=global", "--system", "--user") for f in flags)
        ok = (lambda r: safe(r) if self.in_project() else ask("在项目外" + r))
        if any(f in ("--version", "-v", "-V", "--help", "-h") for f in flags) and not sub:
            return safe("查看版本")
        if name in ("pip", "pip3", "uv", "pipx"):
            if name == "uv" and sub == "pip":
                sub = p[1].lower() if len(p) > 1 else ""
            if name == "uv" and sub in ("run",):
                return self.run(c, [w for w in a[1:] if w.text != "run" and not w.text.startswith("-")]) if len(p) > 1 else safe("uv run")
            if sub in ("list", "show", "freeze", "check", "debug", "inspect", "index", "search", "help", "tree", "cache", ""):
                return safe("查看 Python 包")
            if sub in ("config",):
                return ask_no("改 pip 配置") if len(p) > 1 and p[1] in ("set", "unset", "edit") else safe("查看 pip 配置")
            if sub in ("download", "wheel", "install", "uninstall", "add", "remove", "sync", "lock", "venv", "compile",
                       "upgrade", "inject", "ensurepath", "reinstall"):
                tgt = next((a[i + 1] for i, w in enumerate(a[1:-1], 1) if w.text in ("--target", "-t", "--prefix", "--root")), None)
                vs = [ask("安装或卸载 Python 包（%s %s）" % (name, sub))]
                if tgt is not None:
                    vs.append(self.v_write(self.tg(tgt)))
                return worst(vs)
            if sub in ("publish", "upload"):
                return ask_no("上传 Python 包")
            return ask("%s %s" % (name, sub))
        if name in ("npm", "yarn", "pnpm", "bun"):
            if sub in ("publish", "unpublish", "deprecate", "owner", "access", "adduser", "login", "logout", "token",
                       "dist-tag", "team", "org", "hook", "star", "unstar"):
                if sub == "unpublish":
                    return danger("从 npm 撤下已发布的包")
                return ask_no("发布到 npm 或改账号（%s %s）" % (name, sub))
            if sub in ("install", "i", "ci", "add", "update", "up", "upgrade", "uninstall", "remove", "rm", "un", "r",
                       "dedupe", "prune", "rebuild", "link", "ln", "unlink", "audit", "fund", "outdated", "import",
                       "") and name == "yarn" and sub == "":
                return ask("安装依赖（yarn）")
            if sub in ("install", "i", "ci", "add", "update", "up", "upgrade", "uninstall", "remove", "rm", "un", "r",
                       "dedupe", "prune", "rebuild", "link", "ln", "unlink", "isntall", "in", "inst"):
                if glob_flag:
                    return ask_no("全局安装或卸载 %s 包（改动项目外）" % name)
                if sub == "audit" and "fix" in p:
                    return ask("修复依赖漏洞（npm audit fix）")
                return ask("安装或更新依赖（%s %s）" % (name, sub))
            if sub in ("audit", "fund", "outdated", "ls", "list", "ll", "la", "view", "info", "show", "v", "search",
                       "doctor", "config", "c", "help", "root", "bin", "prefix", "whoami", "ping", "explain", "why",
                       "query", "pkg", "version", "-v", "docs", "repo", "bugs", "home"):
                if sub in ("config", "c") and len(p) > 1 and p[1] in ("set", "delete", "edit", "rm"):
                    return ask_no("改 %s 配置" % name)
                if sub == "pkg" and len(p) > 1 and p[1] in ("set", "delete", "fix"):
                    return ok("改 package.json")
                if sub == "version" and len(p) > 1:
                    return ok("改版本号（%s version）" % name)
                return safe("查看依赖信息（%s %s）" % (name, sub))
            if sub in ("cache",):
                return ask("清理或查看 %s 缓存" % name)
            if sub in ("exec", "x", "dlx", "create", "init", "innit") and name != "npm" or sub in ("exec", "x", "create", "init"):
                if sub == "init" and not p[1:]:
                    return ok("初始化项目")
                return ask("下载并运行包（%s %s）" % (name, sub))
            if sub in ("run", "run-script", "rum", "urn", "test", "t", "tst", "start", "stop", "restart", "build",
                       "lint", "dev", "serve", "preview", "check", "typecheck", "format", "watch", "pack", "e2e",
                       "coverage", "storybook") or (name in ("yarn", "pnpm", "bun") and sub):
                return ok("运行项目脚本（%s %s）" % (name, " ".join(p[:2])))
            return ask("%s %s" % (name, sub))
        if name == "cargo":
            if sub in ("build", "b", "check", "c", "test", "t", "run", "r", "bench", "doc", "fmt", "clippy", "clean",
                       "tree", "metadata", "verify-project", "locate-project", "pkgid", "read-manifest", "help",
                       "version", "new", "init", "fix", "expand", "nextest", "miri", ""):
                return ok("cargo %s" % sub)
            if sub in ("publish", "yank", "owner", "login", "logout"):
                return ask_no("发布到 crates.io（cargo %s）" % sub)
            return ask("安装或更新依赖（cargo %s）" % sub)
        if name == "rustup":
            if sub in ("show", "which", "help", "--version", "check", "doc", ""):
                return safe("查看 Rust 工具链")
            return ask("安装或切换 Rust 工具链（rustup %s）" % sub)
        if name == "go":
            if sub in ("build", "test", "vet", "fmt", "run", "doc", "list", "version", "help", "clean", "tool", ""):
                return ok("go %s" % sub)
            if sub == "env":
                return ask_no("改 go 环境配置") if "-w" in flags or "-u" in flags else safe("查看 go 环境")
            if sub == "mod":
                return ok("go mod %s" % (p[1] if len(p) > 1 else "")) if len(p) > 1 and p[1] in ("graph", "why", "verify", "edit", "init") \
                    else ask("下载 go 依赖（go mod）")
            if sub == "generate":
                return ask("go generate 会运行源码里写的命令")
            return ask("下载或安装 go 包（go %s）" % sub)
        if name == "dotnet":
            if sub in ("build", "test", "run", "clean", "format", "publish", "pack", "msbuild", "watch", "--info",
                       "--version", "--list-sdks", "--list-runtimes", "help", "sln", "vstest", ""):
                return ok("dotnet %s" % sub)
            if sub == "nuget" and len(p) > 1 and p[1] in ("push", "delete"):
                return ask_no("发布到 NuGet")
            return ask("dotnet %s（可能联网或改项目）" % sub)
        if name in ("conda", "mamba", "micromamba"):
            if sub in ("list", "info", "search", "env", "--version", "help", "doctor", "") and not (sub == "env" and len(p) > 1 and p[1] in ("remove", "create", "update")):
                return safe("查看 conda 环境")
            if sub == "config" and any(f in ("--set", "--add", "--remove", "--remove-key", "--append", "--prepend") for f in flags):
                return ask_no("改 conda 配置")
            if (sub == "remove" and "--all" in flags) or (sub == "env" and len(p) > 1 and p[1] == "remove"):
                return ask_no("删除整个 conda 环境")
            return ask("安装或卸载 conda 包（%s %s）" % (name, sub))
        if name in ("poetry", "pipenv", "pdm", "hatch", "rye"):
            if sub in ("publish", "upload"):
                return ask_no("发布 Python 包")
            if sub in ("run", "test", "shell", "check", "show", "env", "version", "build", "lock", "export", "list", "info", ""):
                return ok("%s %s" % (name, sub))
            return ask("安装或更新依赖（%s %s）" % (name, sub))
        if name in ("gem", "bundle", "bundler", "composer", "nuget", "dart", "flutter", "pub", "deno"):
            if sub in ("push", "publish", "yank", "owner"):
                return ask_no("发布包（%s %s）" % (name, sub))
            if sub in ("test", "build", "run", "exec", "analyze", "format", "check", "lint", "fmt", "doctor", "list",
                       "outdated", "show", "version", "help", ""):
                return ok("%s %s" % (name, sub))
            return ask("安装或更新依赖（%s %s）" % (name, sub))
        return ask("%s %s" % (name, sub))

    def h_build(self, c, a, name):
        vs = []
        for i, w in enumerate(a[1:], 1):
            t = w.text
            if t in ("-o", "--out", "--outdir", "--out-dir", "--outfile", "--output", "-d") and i + 1 < len(a) and name not in ("tox", "nox", "pytest", "mypy"):
                vs.append(self.v_write(self.tg(a[i + 1])))
            elif t.startswith(("--outDir=", "--outdir=", "--out-dir=", "--outfile=", "--output=")):
                vs.append(self.v_write(self.tg(_w(t.split("=", 1)[1]))))
            elif name in ("cl",) and t.lower().startswith(("/fe", "/fo")) and len(t) > 3:
                vs.append(self.v_write(self.tg(_w(t[3:]))))
        if name in ("make", "mingw32-make", "nmake") and any(w.text in ("install", "uninstall") for w in a[1:]):
            vs.append(ask("make install 可能装到项目外"))
        if name in ("mvn", "gradle", "gradlew") and any(w.text in ("deploy", "publish", "release") for w in a[1:]):
            vs.append(ask_no("发布构建产物"))
        if name == "mkdocs" and any(w.text == "gh-deploy" for w in a[1:]):
            vs.append(ask_no("推送网站到 GitHub Pages"))
        if name in ("black", "isort", "prettier", "ruff", "eslint", "rustfmt", "gofmt", "clang-format"):
            pass
        base = safe("运行构建、测试或检查（%s）" % name) if self.in_project() else ask("在项目外运行 %s" % name)
        return worst(vs + [base])

    def h_sys_pkg(self, c, a, name):
        p = [w.text.lower() for w in a[1:] if not w.text.startswith(("-", "/"))]
        sub = p[0] if p else ""
        if name == "msiexec":
            return ask_no("安装或卸载 Windows 程序（msiexec）")
        if sub in ("list", "search", "show", "info", "export", "--version", "outdated", "help", "") and name != "msiexec":
            return safe("查看已装软件")
        return ask_no("改动系统软件（%s %s）" % (name, sub))

    # -- network
    def h_curl(self, c, a, name):
        args, urls, outs, vs, upload, i = a[1:], [], [], [], False, 0
        with_arg = _CURL_ARG
        while i < len(args):
            w = args[i]
            t = w.text
            if t.startswith("-") and len(t) > 1 and not w.quoted:
                if t.startswith("--"):
                    key, _, val = t.partition("=")
                    if not _ and key in with_arg and i + 1 < len(args):
                        val = args[i + 1].text
                        i += 1
                else:
                    key = t[:2]
                    val = t[2:] if len(t) > 2 and key in with_arg else None
                    if val is None and key in with_arg and i + 1 < len(args):
                        val = args[i + 1].text
                        i += 1
                    elif val is None and len(t) > 2:
                        for ch in t[1:]:
                            if ch == "O":
                                outs.append(Target(self.cwd, None, "."))
                if key in _CURL_UP:
                    upload = True
                    if val and val.startswith(("@", "<")):
                        vs.append(self.v_read(self.tg(_w(val[1:]))))
                    elif val and key in ("-T", "--upload-file"):
                        vs.append(self.v_read(self.tg(_w(val))))
                    elif val and key in ("-F", "--form") and re.search(r"=[@<]", val):
                        vs.append(self.v_read(self.tg(_w(re.split(r"=[@<]", val, 1)[1].split(";")[0]))))
                if key in ("-X", "--request") and (val or "").upper() in ("POST", "PUT", "PATCH", "DELETE"):
                    upload = True
                if key in ("-o", "--output") and val:
                    outs.append(self.tg(_w(val)))
                if key in ("-O", "--remote-name", "--remote-name-all"):
                    outs.append(Target(self.cwd, None, "."))
                if key in ("-K", "--config") and val:
                    vs.append(self.v_read(self.tg(_w(val))))
                    vs.append(ask("curl 配置文件里的参数看不到"))
                if key == "--url" and val:
                    urls.append(val)
                i += 1
                continue
            urls.append(t)
            i += 1
        for u in urls:
            if u.lower().startswith("file:"):
                vs.append(self.v_read(self.tg(_w(re.sub(r"(?i)^file:/*", "", u)))))
        hosts = ", ".join(sorted(set(_host(u) for u in urls if not u.lower().startswith("file:")))) or "?"
        local = all(_host(u) in _LOCAL_HOSTS for u in urls) and urls
        what = "本机服务" if local else hosts
        vs.append(ask_no("向 %s 发送数据" % what) if upload else ask("联网下载：%s" % what))
        vs += [self.v_write(t) for t in outs]
        return worst(vs)

    def h_wget(self, c, a, name):
        args, urls, vs, upload, out, i = a[1:], [], [], False, None, 0
        while i < len(args):
            t = args[i].text
            nxt = args[i + 1].text if i + 1 < len(args) else None
            if t in ("-O", "--output-document", "-P", "--directory-prefix", "-o", "--output-file", "-a",
                     "--append-output") and nxt is not None:
                if t not in ("-o", "--output-file", "-a", "--append-output") and nxt != "-":
                    out = args[i + 1]
                else:
                    vs.append(self.v_write(self.tg(args[i + 1])))
                i += 2
                continue
            if t.startswith(("--post-data", "--post-file", "--body-data", "--body-file")) or \
                    (t.startswith("--method") and not re.search(r"(?i)=?\s*(get|head)$", t + (" " + (nxt or "") if "=" not in t else ""))):
                upload = True
                if t.startswith(("--post-file", "--body-file")):
                    f = t.split("=", 1)[1] if "=" in t else nxt
                    if f:
                        vs.append(self.v_read(self.tg(_w(f))))
            if t in ("-i", "--input-file") and nxt is not None:
                vs.append(self.v_read(self.tg(args[i + 1])))
                i += 2
                continue
            if not t.startswith("-"):
                urls.append(t)
            i += 1
        hosts = ", ".join(sorted(set(_host(u) for u in urls))) or "?"
        vs.append(ask_no("向 %s 发送数据" % hosts) if upload else ask("联网下载：%s" % hosts))
        vs.append(self.v_write(self.tg(out) if out is not None else Target(self.cwd, None, ".")))
        return worst(vs)

    def h_remote(self, c, a, name):
        args = self.pos(a[1:])
        if name in ("scp", "rsync", "pscp"):
            def remote(w):                        # user@host:path, host:path, host::module (not C:\ or C:x)
                return bool(re.match(r"^(?:[^@/\\\s:]+@[^@/\\\s:]+|[A-Za-z0-9.-]{2,}):", w.text))
            if not args:
                return ask(name)
            srcs, dst = args[:-1], args[-1]
            vs = []
            if any(remote(w) for w in srcs) and not remote(dst):
                vs.append(ask("从远程主机下载（%s）" % name))
                vs.append(self.v_write(self.tg(dst)))
            elif remote(dst):
                vs.append(ask_no("上传到远程主机（%s）" % name))
                vs += [self.v_read(self.tg(w), recursive=True) for w in srcs if not remote(w)]
            else:
                vs += [self.v_read(self.tg(w), recursive=True) for w in srcs]
                vs.append(self.v_write(self.tg(dst)))
                if name == "rsync" and any(w.text.startswith("--delete") or w.text == "--remove-source-files" for w in a[1:]):
                    vs.append(self.v_delete(self.tg(dst), True))
            return worst(vs)
        if name in ("ssh-keygen", "ssh-add", "ssh-copy-id", "ssh-agent"):
            return ask_no("改 SSH 密钥（%s）" % name)
        return ask_no("连接远程主机（%s）" % name)

    def h_certutil(self, c, a, name):
        flags = [w.text.lower().lstrip("-/") for w in a[1:] if w.text.startswith(("-", "/"))]
        rest = [w for w in a[1:] if not w.text.startswith(("-", "/"))]
        if "urlcache" in flags or "verifyctl" in flags or any(re.match(r"^[a-z]+://", w.text.lower()) for w in rest):
            return worst([ask_no("用 certutil 下载文件")] + [self.v_write(self.tg(w)) for w in rest[1:2]])
        if "hashfile" in flags or "dump" in flags:
            return worst([self.v_read(self.tg(w)) for w in rest[:1]], safe("算文件哈希"))
        if "decode" in flags or "encode" in flags or "decodehex" in flags or "encodehex" in flags:
            return worst([self.v_read(self.tg(w)) for w in rest[:1]] + [self.v_write(self.tg(w)) for w in rest[1:2]])
        return ask_no("certutil %s" % " ".join(flags))

    # -- system
    def h_disk(self, c, a, name):
        return danger("磁盘 / 启动 / 系统破坏性操作（%s）" % name)

    def h_cipher(self, c, a, name):
        flags, rest = self.wflags(a[1:])
        if "w" in {f.split(":")[0] for f in flags}:
            return danger("擦除磁盘空闲空间（cipher /w）")
        if flags & {"e", "d", "k", "r", "u", "n", "x", "y", "rekey"}:
            return ask_no("改文件加密或证书（cipher）")
        return safe("查看加密状态")

    def h_fsutil(self, c, a, name):
        p = [w.text.lower() for w in a[1:]]
        if p[:1] and p[0] in ("fsinfo",) or p[:2] in (["volume", "diskfree"], ["file", "queryfileid"]):
            return safe("查看磁盘信息")
        return danger("fsutil 会改文件系统（%s）" % " ".join(p[:2]))

    def h_reg(self, c, a, name):
        p = [w.text for w in a[1:]]
        sub = p[0].lower() if p else ""
        key = p[1].upper() if len(p) > 1 else ""
        if name == "regedit":
            return danger("导入注册表（regedit）") if any(t.lower() in ("/s", "-s") for t in p) or p else ask("打开注册表编辑器")
        if sub in ("query", "compare"):
            return safe("查看注册表")
        if sub in ("export", "save"):
            return worst([safe("导出注册表")] + [self.v_write(self.tg(a[3]))] if len(a) > 3 else [safe("导出注册表")])
        if key.startswith(("HKCU", "HKEY_CURRENT_USER")):
            return ask_no("改注册表（当前用户）：%s" % p[1])
        return danger("改系统注册表（reg %s %s）" % (sub, p[1] if len(p) > 1 else ""))

    def h_sc(self, c, a, name):
        p = [w.text.lower() for w in a[1:]]
        sub = next((x for x in p if not x.startswith("\\\\")), "")
        if name == "schtasks":
            if any(x in ("/query", "-query") for x in p) or not p:
                return safe("查看计划任务")
            return ask_no("改计划任务（schtasks）")
        if name == "at":
            return ask_no("建计划任务（at）")
        if sub in ("query", "queryex", "qc", "qdescription", "qfailure", "qsidtype", "qprivs", "qtriggerinfo",
                   "enumdepend", "getdisplayname", "getkeyname", "sdshow", "showsid", "qmanagedaccount"):
            return safe("查看服务")
        if sub in ("delete", "create", "config", "failure", "sdset", "privs", "sidtype", "triggerinfo"):
            return danger("改 Windows 服务（sc %s）" % sub)
        return ask_no("启停 Windows 服务（sc %s）" % sub)

    def h_net(self, c, a, name):
        p = [w.text.lower() for w in a[1:]]
        sub = p[0] if p else ""
        if name == "netsh":
            if any(x in ("show", "dump", "help", "?") for x in p) and not any(x in ("set", "add", "delete", "reset", "import") for x in p):
                return safe("查看网络设置")
            return danger("改网络或防火墙设置（netsh）")
        if name == "route":
            return safe("查看路由") if sub in ("print", "") else ask_no("改路由表")
        if name == "ipconfig":
            return ask_no("改网络连接（ipconfig %s）" % sub) if sub in ("/release", "/renew", "/release6", "/renew6",
                                                                     "/registerdns", "/setclassid", "/flushdns") else safe("查看网络")
        if name == "arp":
            return ask_no("改 ARP 表") if sub in ("-d", "-s") else safe("查看 ARP")
        if sub in ("user", "localgroup", "group", "accounts"):
            if len(p) <= 1 or (len(p) == 2 and not p[1].startswith("/")):
                return safe("查看账户")
            return danger("改 Windows 账户（net %s）" % sub)
        if sub in ("share", "use"):
            if len(p) <= 1:
                return safe("查看共享")
            return ask_no("改网络共享或映射盘（net %s）" % sub)
        if sub in ("stop", "start", "pause", "continue"):
            return ask_no("启停 Windows 服务（net %s）" % sub) if len(p) > 1 else safe("查看服务")
        if sub in ("view", "config", "statistics", "session", "file", "time", "help", "helpmsg"):
            return safe("查看网络信息")
        return ask_no("net %s" % sub)

    def h_shutdown(self, c, a, name):
        if name == "shutdown" and any(w.text.lower() in ("/a", "-a", "//a", "-c") for w in a[1:]):
            return safe("取消关机")
        return danger("关机、重启或注销（%s）" % name)

    def h_kill(self, c, a, name):
        args = [w.text for w in a[1:]]
        low = [x.lower() for x in args]
        if name == "kill":
            if any(x in ("-1", "--", "0") for x in low) and any(x == "-1" for x in low[1:] + low[:0]) or "-1" in low[-1:]:
                return danger("结束所有进程")
            if any(x in ("-l", "-L", "--list") for x in args):
                return safe("查看信号")
            return ask("结束进程 %s" % " ".join(x for x in args if not x.startswith("-")))
        if name in ("taskkill", "tskill"):
            names, pids, i = [], [], 0
            while i < len(low):
                if low[i] in ("/im", "//im", "-im") and i + 1 < len(low):
                    names.append(low[i + 1])
                    i += 2
                    continue
                if low[i] in ("/pid", "//pid", "-pid") and i + 1 < len(low):
                    pids.append(low[i + 1])
                    i += 2
                    continue
                if low[i] in ("/fi", "//fi") and i + 1 < len(low):
                    names.append("filter:" + low[i + 1])
                    i += 2
                    continue
                if name == "tskill" and not low[i].startswith("/"):
                    names.append(low[i])
                i += 1
            if any(re.sub(r"\.exe$", "", n) in _CRITICAL_PROCS or "*" in n for n in names):
                return danger("结束系统关键进程或所有进程")
            if names:
                return ask_no("按名字结束进程（可能包括 cc-free 自己）：%s" % ", ".join(names))
            return ask("结束进程 %s" % ", ".join(pids))
        targets = [x for x in low if not x.startswith("-")]
        if any(re.sub(r"\.exe$", "", t) in _CRITICAL_PROCS for t in targets) or "-1" in low:
            return danger("结束系统关键进程或所有进程")
        return ask_no("按名字结束进程（可能包括 cc-free 自己）：%s" % ", ".join(targets))

    def h_setx(self, c, a, name):
        if any(w.text.lower() in ("/m", "//m", "-m") for w in a[1:]):
            return danger("永久改系统环境变量（setx /m）")
        return ask_no("永久改你的环境变量（setx）")

    def h_lolbin(self, c, a, name):
        return ask_no("系统工具 %s 可以运行任意代码或改系统" % name)

    def h_admin(self, c, a, name):
        p = [w.text.lower() for w in a[1:]]
        if name == "chkdsk":
            return ask_no("修复磁盘（chkdsk %s）" % " ".join(p)) if any(x in ("/f", "/r", "/x", "/b") for x in p) else safe("检查磁盘")
        if name == "powercfg":
            return safe("查看电源设置") if any(x in ("/l", "/list", "/q", "/query", "/a", "/availablesleepstates", "/energy", "/batteryreport", "/getactivescheme") for x in p) or not p else ask_no("改电源设置")
        if name in ("mountvol",):
            return danger("卸载或删除卷挂载点") if any(x in ("/d", "/p", "/r") for x in p) else safe("查看卷")
        if name == "wmic":
            text = " ".join(p)
            if re.search(r"\b(delete|call\s+(?:terminate|delete|uninstall))\b", text):
                return danger("wmic 删除或卸载")
            if re.search(r"\b(call|set|create)\b", text):
                return ask_no("wmic 会改东西或运行程序")
            return safe("查看系统信息（wmic）")
        if name == "assoc" or name == "ftype":
            return ask_no("改文件关联") if any("=" in x for x in p) else safe("查看文件关联")
        if name in ("label",):
            return ask_no("改磁盘卷标")
        if name in ("sfc", "dism"):
            return ask_no("修复或改系统组件（%s）" % name)
        if name in ("defrag", "compact", "subst", "gpupdate", "auditpol", "secedit", "lodctr", "bcdboot", "cmdkey",
                    "netcfg", "pnputil", "devcon", "bitsadmin", "vssadmin", "wbadmin"):
            if name == "cmdkey" and any(x in ("/list", "//list") for x in p):
                return safe("查看保存的凭据名称")
            if name == "auditpol" or name == "secedit":
                return danger("改系统安全策略（%s）" % name)
            return ask_no("系统管理命令（%s）" % name)
        return ask_no("系统管理命令（%s）" % name)

    def h_cloud(self, c, a, name):
        p = [w.text.lower() for w in a[1:] if not w.text.startswith("-")]
        text = " ".join(p)
        flags = [w.text.lower() for w in a[1:] if w.text.startswith("-")]
        if name in ("docker", "podman", "docker-compose"):
            sub = p[0] if p else ""
            if sub == "compose":
                sub = "compose-" + (p[1] if len(p) > 1 else "")
            if sub in ("ps", "images", "logs", "inspect", "version", "info", "stats", "top", "history", "search",
                       "compose-ps", "compose-logs", "compose-config", ""):
                return safe("查看容器信息")
            if sub in ("push", "login", "compose-push"):
                return ask_no("推送镜像或登录（docker %s）" % sub)
            if sub in ("rm", "rmi", "prune", "system", "volume", "compose-down", "kill", "network") and (
                    "prune" in p or sub in ("rm", "rmi", "kill") or "rm" in p or "-v" in flags or "--volumes" in flags):
                return ask_no("删除容器、镜像或数据卷（docker %s）" % text)
            return ask("docker %s" % sub)
        if name in ("kubectl", "helm", "oc"):
            if any(x in ("delete", "uninstall", "drain", "cordon", "replace", "patch", "scale", "rollout", "apply",
                         "create", "edit", "set", "label", "annotate", "taint", "install", "upgrade", "rollback") for x in p[:2]):
                return danger("改动集群（%s %s）" % (name, " ".join(p[:2]))) if any(x in ("delete", "uninstall", "drain") for x in p[:2]) \
                    else ask_no("改动集群（%s %s）" % (name, " ".join(p[:2])))
            return ask("查看集群（%s %s）" % (name, " ".join(p[:2])))
        if name in ("terraform", "tofu", "pulumi"):
            if "destroy" in p:
                return danger("销毁云资源（%s destroy）" % name)
            if any(x in ("apply", "up", "import", "state", "taint", "untaint", "refresh") for x in p[:1]):
                return ask_no("改动云资源（%s %s）" % (name, p[0]))
            return ask("%s %s" % (name, " ".join(p[:1])))
        if re.search(r"\b(delete|remove|rm|rb|terminate|destroy|purge|drop)\b", text):
            return danger("删除云端资源（%s %s）" % (name, " ".join(p[:3])))
        if re.search(r"\b(list|ls|describe|get|show|whoami|version|help|status|info|logs)\b", text):
            return ask("查看云端（%s %s）" % (name, " ".join(p[:3])))
        return ask_no("改动云端（%s %s）" % (name, " ".join(p[:3])))

    # -- macOS system tools
    def h_macos(self, c, a, name):
        p = [w.text for w in a[1:]]
        low = [x.lower() for x in p]
        sub = next((x for x in low if not x.startswith("-")), "")
        text = " ".join(low)
        if name == "diskutil":
            if sub in ("", "list", "info", "information", "activity", "listfilesystems", "verifyvolume", "verifydisk",
                       "appleraid", "corestorage") and not re.search(r"\b(?:delete|add|remove|create|enable|disable)", text):
                return safe("查看磁盘（diskutil %s）" % sub)
            if sub == "apfs" and len(low) > 1 and low[1] in ("list", "listsnapshots", "listcryptousers", "listvolumegroups"):
                return safe("查看 APFS 卷（diskutil apfs %s）" % low[1])
            if sub in ("mount", "mountdisk", "unmount", "umount", "unmountdisk", "umountdisk", "eject", "rename",
                       "renamevolume"):
                return ask_no("挂载、卸载或改名磁盘（diskutil %s）" % sub)
            return danger("改磁盘、分区或卷（diskutil %s）" % sub)
        if name in ("hdiutil",):
            if sub in ("info", "imageinfo", "verify", "pmap", "isencrypted", "plugins", "help", ""):
                return safe("查看磁盘映像（hdiutil %s）" % sub)
            return ask("磁盘映像（hdiutil %s）" % sub)
        if name in ("asr", "bless", "kextload", "kextunload", "kmutil", "fdisk", "gpt", "newfs_apfs", "newfs_hfs",
                    "newfs_msdos", "newfs_exfat", "systemextensionsctl"):
            if name in ("kmutil", "systemextensionsctl") and sub in ("showloaded", "list", "inspect", "print-diagnostics"):
                return safe("查看内核扩展（%s %s）" % (name, sub))
            if name == "bless" and ("--info" in low or "--getboot" in low):
                return safe("查看启动盘（bless）")
            return danger("磁盘 / 启动 / 内核扩展（%s）" % name)
        if name == "csrutil":
            return safe("查看系统完整性保护状态") if sub in ("status", "authenticated-root", "") and "disable" not in low \
                else danger("改系统完整性保护（csrutil %s）" % sub)
        if name == "spctl":
            if any(x in ("--status", "--assess", "-a", "--list") for x in low) and \
                    not any(x in ("--add", "--remove", "--enable", "--disable", "--master-disable", "--global-disable",
                                  "--master-enable", "--global-enable", "--reset-default") for x in low):
                return safe("查看 Gatekeeper")
            return danger("改 Gatekeeper（spctl）")
        if name == "fdesetup":
            return safe("查看 FileVault 状态") if sub in ("status", "list", "isactive", "haspersonalrecoverykey", "") \
                else danger("改 FileVault 加密（fdesetup %s）" % sub)
        if name == "nvram":
            reads = all(x in ("-p", "-x", "-xp", "-px") or (not x.startswith("-") and "=" not in x) for x in low)
            return safe("查看 NVRAM") if reads else danger("改 NVRAM / 启动参数（nvram）")
        if name == "security":
            if sub in ("dump-keychain", "export", "find-generic-password", "find-internet-password", "find-key",
                       "find-certificate", "find-identity", "dump-trust-settings", "authorizationdb"):
                if sub in ("find-certificate", "find-identity", "dump-trust-settings") or \
                        (sub.startswith("find-") and not any(x in ("-w", "-g") for x in low) and sub != "find-key"):
                    return ask("查看钥匙串条目（security %s）" % sub)
                return secret("读取钥匙串里的密码 / 密钥（security %s）" % sub)
            if sub in ("list-keychains", "default-keychain", "login-keychain", "show-keychain-info", "verify-cert",
                       "cms", "error", "help", ""):
                return safe("查看钥匙串信息（security %s）" % sub)
            return danger("改钥匙串、证书或授权（security %s）" % sub)
        if name == "launchctl":
            if sub in ("list", "print", "print-cache", "print-disabled", "blame", "dumpstate", "managerpid",
                       "manageruid", "managername", "error", "version", "help", "procinfo", ""):
                return safe("查看启动项（launchctl %s）" % sub)
            if re.search(r"(?:^|\s)system/|/library/launchdaemons|\bsystem\b", text):
                return danger("改系统启动项（launchctl %s）" % sub)
            return ask_no("加载、卸载或启停启动项（launchctl %s）：会在后台长期运行程序" % sub)
        if name == "defaults":
            if sub in ("read", "read-type", "domains", "find", "export", "help", ""):
                return safe("查看偏好设置（defaults %s）" % sub)
            if "/library/preferences" in text and "/users/" not in text:
                return danger("改系统级偏好设置（defaults %s）" % sub)
            return ask_no("改 macOS / 应用的偏好设置（defaults %s）" % sub)
        if name in ("dscl", "dseditgroup", "sysadminctl", "createhomedir", "passwd", "chpass", "dsenableroot",
                    "pwpolicy", "profiles", "mdmclient"):
            if name == "dscl" and re.search(r"\s-(?:read|list|search|readall|readpl|diff)\b|^\s*(?:\.|localhost)?\s*-(?:read|list)", " " + text):
                return safe("查看账户目录（dscl）")
            if name == "profiles" and sub in ("list", "show", "status", "-p", "-l", "-c", "") and not any(
                    x in ("install", "remove", "renew", "-i", "-r", "-d") for x in low):
                return safe("查看描述文件（profiles）")
            return danger("改账户、密码或设备管理（%s）" % name)
        if name in ("systemsetup", "scutil", "networksetup", "pmset", "tmutil", "softwareupdate", "mdutil", "sysctl",
                    "socketfilterfw", "nfsd", "dnctl", "pfctl", "ifconfig", "route", "kickstart"):
            reads = {"systemsetup": lambda: all(x.startswith("-get") or x in ("-help", "-printcommands") for x in low if x.startswith("-")) and any(x.startswith("-get") for x in low),
                     "scutil": lambda: not any(x.startswith("--set") for x in low),
                     "networksetup": lambda: all(not x.startswith(("-set", "-add", "-remove", "-create", "-delete", "-switch", "-import", "-detect")) for x in low),
                     "pmset": lambda: not low or low[0] in ("-g", "-gs", "-gfh"),
                     "tmutil": lambda: sub in ("status", "listbackups", "latestbackup", "machinedirectory", "destinationinfo", "listlocalsnapshots", "listlocalsnapshotdates", "isexcluded", "compare", "calculatedrift", "uniquesize", "version", "help", ""),
                     "softwareupdate": lambda: any(x in ("-l", "--list", "--history", "--list-full-installers", "--help", "-h") for x in low) or not low,
                     "mdutil": lambda: all(x in ("-s", "-a", "-v") or not x.startswith("-") for x in low),
                     "sysctl": lambda: not any("=" in x or x == "-w" for x in low),
                     "socketfilterfw": lambda: all(x.startswith("--get") or x in ("-h", "--help", "--listapps") for x in low if x.startswith("-")),
                     "ifconfig": lambda: len([x for x in low if not x.startswith("-")]) <= 1,
                     "route": lambda: sub in ("get", "monitor", "-n", ""),
                     }
            if reads.get(name, lambda: False)():
                return safe("查看系统设置（%s）" % name)
            if name == "tmutil" and sub in ("delete", "deletelocalsnapshots", "deleteinprogress", "thinlocalsnapshots",
                                            "disable", "removedestination", "restore", "setdestination"):
                return danger("删除或改 Time Machine 备份（tmutil %s）" % sub)
            if name in ("softwareupdate", "mdutil"):
                return ask_no("%s 会改系统（%s）" % (name, " ".join(p[:2])))
            return danger("改系统、网络或电源设置（%s）" % name)
        if name == "osascript":
            if "administrator privileges" in text:
                return danger("用 AppleScript 以管理员身份运行")
            if re.search(r"\b(?:shut down|restart|log out|sleep)\b", text):
                return danger("用 AppleScript 关机、重启或注销")
            return ask_no("运行 AppleScript / JXA（osascript）：可以控制其他程序")
        if name == "xattr":
            if any(x in ("-d", "-c", "-w", "-r", "-dr", "-rd", "-cr", "-rc") for x in low):
                if "com.apple.quarantine" in text:
                    return ask_no("去掉下载文件的隔离标记（绕过 Gatekeeper 检查）")
                return worst([self.v_modify(self.tg(w), "-r" in low or "-dr" in low or "-rd" in low or "-cr" in low)
                              for w in self.pos(a[1:])[1:] or self.pos(a[1:])] or [ask("改扩展属性")])
            return worst([self.v_read(self.tg(w)) for w in self.pos(a[1:])], safe("查看扩展属性"))
        if name == "chflags":
            rec = "-r" in low
            pos = self.pos(a[1:])
            flags = pos[0].text.lower() if pos else ""
            if any(f in flags for f in ("schg", "sappnd", "sunlnk", "simmutable")):
                return danger("设系统级文件标志（chflags %s）" % flags)
            return worst([self.v_modify(self.tg(w), rec) for w in pos[1:]] or [ask("改文件标志")])
        if name in ("installer",):
            return ask_no("安装软件包（installer）")
        if name == "pkgutil":
            if any(x in ("--forget", "--expand", "--flatten", "--learn") for x in low):
                return ask_no("改安装记录（pkgutil）")
            return safe("查看安装记录（pkgutil）")
        if name == "dscacheutil":
            return safe("查看目录缓存") if "-flushcache" not in low else ask_no("清空目录缓存")
        return ask_no("macOS 系统工具：%s" % name)

    def h_open(self, c, a, name):
        p = self.pos(a[1:])
        if not p:
            return ask("打开 %s" % name)
        t = self.tg(p[0])
        if re.match(r"^[a-z]+://", p[0].text.lower()):
            return ask("打开网址：%s" % _host(p[0].text))
        if t.path and ntpath.splitext(t.path.rstrip("\\"))[1].lower() in (
                ".exe", ".bat", ".cmd", ".ps1", ".msi", ".vbs", ".js", ".lnk", ".scr", ".com", ".hta",
                ".app", ".pkg", ".mpkg", ".dmg", ".command", ".tool", ".sh", ".scpt", ".applescript", ".workflow",
                ".terminal", ".prefpane", ".kext", ".mobileconfig"):
            return ask_no("打开（运行）程序：%s" % self.ctx.short(t.path))
        if name == "open" and any(w.text in ("-a", "-b", "--args") for w in a[1:]):
            return ask_no("用指定的程序打开（open -a / -b）")
        return worst([self.v_read(t), ask("用别的程序打开：%s" % (self.ctx.short(t.path) if t.path else p[0].text))])

    # -- PowerShell
    def ps_expression(self, c, argv):
        text = c.text or " ".join(w.raw for w in argv)
        v = scan_code(text, self.ctx, self, from_file=False)
        if v.level == SAFE and re.search(r"(?i)\.(Delete|MoveTo|CopyTo|Create|WriteAll\w+|AppendAll\w+|Replace|Kill)\s*\(", text):
            v = ask_no("PowerShell 表达式会改文件或进程")
        if v.level == SAFE and re.search(r"(?i)::\s*(Start|Exec\w*|Load\w*|Invoke\w*)\s*\(|\bNew-Object\b", text):
            v = ask("PowerShell 表达式会运行程序或加载代码")
        if v.level == SAFE:
            return safe("PowerShell 表达式")
        return v

    def ps_paths(self, named, pos, *names, positional=0):
        vals = _psv(named, *names)
        if not vals and len(pos) > positional:
            vals = [pos[positional]]
        out = []
        for w in vals:
            if not w.quoted and "," in w.text and not w.dynamic:
                out += [_w(x) for x in w.text.split(",") if x]
            else:
                out.append(w)
        return out

    def h_ps(self, c, a, name):
        named, pos = _ps_params(a[1:])
        if name == "remove-item":
            paths = self.ps_paths(named, pos, "path", "literalpath")
            rec = _psv_has(named, "recurse")
            pat = (_psv(named, "include", "filter") or [None])[0]
            if _is_registry(paths):
                return self.ps_registry(paths, "删除")
            if not paths:
                src = self.pipe_source(c)
                if src is None:
                    return ask_no("删除管道送来的东西")
                return self.v_delete(Target(src[0], pat.text if pat is not None else src[1], "(管道)"), rec)
            vs = []
            for w in paths:
                t = self.tg(w)
                if pat is not None and t.pattern is None:
                    t = Target(t.path, pat.text, w.text)
                vs.append(self.v_delete(t, rec))
            return worst(vs)
        if name in ("copy-item", "move-item"):
            src = self.ps_paths(named, pos, "path", "literalpath")
            dst = _psv(named, "destination") or pos[1:2]
            rec = _psv_has(named, "recurse")
            vs = [self.v_move(self.tg(w)) if name == "move-item" else self.v_read(self.tg(w), recursive=rec or True) for w in src]
            vs += [self.v_write(self.tg(w)) for w in dst] or [self.v_write(Target(self.cwd, None, "."))]
            return worst(vs)
        if name == "rename-item":
            src = self.ps_paths(named, pos, "path", "literalpath")
            new = _psv(named, "newname") or pos[1:2]
            vs = [self.v_move(self.tg(w)) for w in src]
            if src and new:
                t = self.tg(src[0])
                base = ntpath.dirname(t.path) if t.path and _real(t.path) else None
                vs.append(self.v_write(Target(ntpath.join(base, new[0].text) if base else None, None, new[0].text)))
            return worst(vs, ask("改名"))
        if name == "new-item":
            paths = self.ps_paths(named, pos, "path")
            nm = _psv(named, "name")
            vs = []
            itype = ((_psv(named, "itemtype", "type") or [Word("")])[0].text or "").lower()
            if _is_registry(paths):
                return self.ps_registry(paths, "新建")
            if nm:
                base = paths[0] if paths else Word(".")
                bt = self.tg(base)
                vs.append(self.v_write(Target(ntpath.join(bt.path, nm[0].text) if bt.path and _real(bt.path) else None, None, nm[0].text)))
            else:
                vs += [self.v_write(self.tg(w)) for w in paths]
            if itype in ("symboliclink", "hardlink", "junction"):
                vs += [self.v_read(self.tg(w), recursive=True) for w in _psv(named, "value", "target")]
            return worst(vs, safe("新建"))
        if name in ("set-content", "add-content", "clear-content", "out-file", "export-csv", "export-clixml",
                    "tee-object", "set-item", "clear-item", "export-alias", "start-transcript"):
            paths = self.ps_paths(named, pos, "path", "literalpath", "filepath", "outputdirectory",
                                  positional=0 if name not in ("tee-object",) else 99)
            if name in ("set-item", "clear-item") and paths and re.match(r"(?i)^(env|variable|function|alias):", paths[0].text):
                return safe("改本次会话里的变量")
            if _is_registry(paths):
                return self.ps_registry(paths, "改")
            return worst([self.v_write(self.tg(w)) for w in paths], safe("输出"))
        if name in ("set-itemproperty", "new-itemproperty", "remove-itemproperty", "rename-itemproperty",
                    "clear-itemproperty", "copy-itemproperty", "move-itemproperty"):
            paths = self.ps_paths(named, pos, "path", "literalpath")
            if _is_registry(paths) or not paths:
                return self.ps_registry(paths, "改")
            return worst([self.v_modify(self.tg(w)) for w in paths])
        if name in ("set-acl", "unblock-file", "set-authenticodesignature", "protect-cmsmessage"):
            paths = self.ps_paths(named, pos, "path", "literalpath")
            return worst([self.v_modify(self.tg(w)) for w in paths] or [ask_no("改权限")])
        if name in ("expand-archive", "compress-archive"):
            src = self.ps_paths(named, pos, "path", "literalpath")
            dst = _psv(named, "destinationpath") or pos[1:2]
            if name == "expand-archive":
                vs = [self.v_read(self.tg(w)) for w in src] + ([self.v_write(self.tg(w)) for w in dst] or
                                                                [self.v_write(Target(self.cwd, None, "."))])
            else:
                vs = [self.v_read(self.tg(w), recursive=True) for w in src] + [self.v_write(self.tg(w)) for w in dst]
            return worst(vs)
        if name in ("get-content", "import-csv", "import-clixml", "get-filehash", "get-acl", "get-item",
                    "get-itemproperty", "get-itempropertyvalue", "test-path", "resolve-path", "import-powershelldatafile",
                    "get-authenticodesignature", "format-hex", "select-xml"):
            paths = self.ps_paths(named, pos, "path", "literalpath", positional=0)
            if name in ("get-itemproperty", "get-itempropertyvalue", "get-item", "test-path") and _is_registry(paths):
                return safe("查看注册表")
            return worst([self.v_read(self.tg(w), listing=name in ("test-path", "resolve-path", "get-item", "get-acl"))
                          for w in paths], safe("查看内容"))
        if name == "select-string":
            paths = self.ps_paths(named, pos, "path", "literalpath", positional=1 if not _psv(named, "pattern") else 0)
            return worst([self.v_read(self.tg(w)) for w in paths], safe("搜索文字"))
        if name == "get-childitem":
            paths = self.ps_paths(named, pos, "path", "literalpath")
            if _is_registry(paths) or any(re.match(r"(?i)^(env|variable|function|alias|cert):", w.text) for w in paths):
                return safe("查看注册表或变量")
            return worst([self.v_read(self.tg(w), listing=True) for w in paths], safe("列出文件"))
        if name in ("invoke-webrequest", "invoke-restmethod", "start-bitstransfer"):
            uri = _psv(named, "uri", "source") or pos[:1]
            method = ((_psv(named, "method") or [Word("GET")])[0].text or "GET").upper()
            upload = method not in ("GET", "HEAD", "OPTIONS") or bool(_psv_any(named, "body", "infile", "form"))
            vs = [self.v_read(self.tg(w)) for w in _psv(named, "infile")]
            host = ", ".join(_host(w.text) for w in uri) or "?"
            vs.append(ask_no("向 %s 发送数据" % host) if upload else ask("联网下载：%s" % host))
            vs += [self.v_write(self.tg(w)) for w in _psv(named, "outfile", "destination")]
            return worst(vs)
        if name == "invoke-expression":
            cmd = _psv(named, "command") or pos[:1]
            if not cmd:
                if c.piped and c.pipe_left is not None and c.pipe_left.argv and \
                        _canon(c.pipe_left.argv[0].text, "ps")[0] in _NET_NAMES:
                    return ask_no("下载后直接执行脚本")
                return ask_no("动态执行看不清的代码")
            if cmd[0].dynamic:
                return ask_no("动态执行看不清的代码")
            return self.sub(cmd[0].text, "ps")
        if name in ("invoke-command", "start-job", "start-threadjob"):
            if _psv_any(named, "computername", "session", "hostname", "vmname", "containerid"):
                return ask_no("在别的电脑上运行命令")
            fp = _psv(named, "filepath")
            if fp:
                return self.script(c, fp[0], "ps")
            return safe("运行代码块")
        if name == "start-process":
            prog = _psv(named, "filepath") or pos[:1]
            argl = _psv(named, "argumentlist") or pos[1:2]
            if not prog:
                return ask("start-process")
            if prog[0].dynamic:
                return ask_no("要运行的程序看不清")
            text = '"%s" %s' % (prog[0].text, " ".join(w.text for w in argl))
            wd = _psv(named, "workingdirectory")
            v = self.sub(text, "cmd", self.tg(wd[0]).path if wd else None)
            verb = ((_psv(named, "verb") or [Word("")])[0].text or "").lower()
            if verb == "runas":
                v = worst([v, ask_no("以管理员身份运行")])
            return v
        if name == "invoke-item":
            return self.h_open(c, a, name)
        if name == "stop-process":
            if _psv(named, "id") or (pos and pos[0].text.isdigit()):
                return ask("结束进程")
            names = [w.text.lower() for w in _psv(named, "name", "processname") + pos]
            if not names and c.piped:
                left = c.pipe_left.argv if c.pipe_left is not None else []
                if left and _canon(left[0].text, "ps")[0] == "get-process" and len(left) == 1:
                    return danger("结束所有进程")
                return ask_no("结束管道送来的进程")
            if any(n in _CRITICAL_PROCS or "*" in n for n in names):
                return danger("结束系统关键进程或所有进程")
            return ask_no("按名字结束进程（可能包括 cc-free 自己）：%s" % ", ".join(names))
        if name in ("set-location", "push-location"):
            return self.cd(c, a, name)
        if name in ("set-executionpolicy",):
            if [w.text.lower() for w in _psv(named, "scope")] == ["process"]:
                return safe("只对这次运行改 PowerShell 执行策略")
            return ask_no("改 PowerShell 执行策略")
        if name in ("import-module", "add-type", "using"):
            return ask("加载 PowerShell 模块或代码（%s）" % name)
        if name in ("new-object",):
            text = " ".join(w.text for w in a[1:])
            if re.search(r"(?i)webclient|net\.http|net\.sockets|ftp|mail", text):
                return ask("建网络对象（%s）" % text[:40])
            return safe("建对象")
        if name == "send-mailmessage":
            return ask_no("发邮件")
        if name in _PS_DANGER:
            return danger("系统破坏性操作（%s）" % name)
        return self.h_ps_generic(c, a, name)

    def ps_registry(self, paths, what):
        if any(re.match(r"(?i)^(hklm|hkey_local_machine|hkcr|hkey_classes_root|hku|hkey_users|registry::hkey_(local_machine|classes_root|users))", w.text)
               for w in paths) or not paths:
            return danger("%s系统注册表" % what)
        return ask_no("%s注册表（当前用户）：%s" % (what, paths[0].text))

    def h_ps_generic(self, c, a, name):
        verb = name.split("-", 1)[0]
        named, pos = _ps_params(a[1:])
        if name in _PS_DANGER:
            return danger("系统破坏性操作（%s）" % name)
        if verb in _PS_READ_VERBS or name in ("out-string", "out-host", "out-null", "out-default", "where-object",
                                              "foreach-object", "sort-object", "group-object", "tee-object"):
            paths = _psv(named, "path", "literalpath", "filepath")
            return worst([self.v_read(self.tg(w)) for w in paths], safe("PowerShell 只读命令（%s）" % name))
        if verb in ("install", "uninstall", "register", "unregister", "enable", "disable", "set", "new", "remove",
                    "add", "clear", "stop", "start", "restart", "suspend", "resume", "update", "reset", "repair",
                    "publish", "send", "invoke", "mount", "dismount", "grant", "revoke", "block", "unblock",
                    "protect", "unprotect", "lock", "unlock", "save", "sync", "initialize", "rename", "move", "copy",
                    "import", "export", "uninstall", "submit", "approve", "deny", "connect", "disconnect", "push",
                    "pop", "use", "write", "merge", "complete", "checkpoint", "restore", "backup", "optimize"):
            if name in ("write-output", "write-host", "write-verbose", "write-warning", "write-error",
                        "write-information", "write-debug", "write-progress"):
                return safe("输出文字")
            return ask_no("PowerShell 命令会改动东西（%s）" % name)
        return ask("PowerShell 命令（%s）" % name)


# ---- argument helpers for PowerShell -------------------------------------------------------------------------------------
_PS_VALUE_PARAMS = ("path", "literalpath", "destination", "destinationpath", "filter", "include", "exclude", "value",
                    "itemtype", "type", "name", "newname", "filepath", "outfile", "infile", "uri", "method", "body",
                    "argumentlist", "workingdirectory", "verb", "encoding", "pattern", "scriptblock", "command",
                    "computername", "credential", "property", "first", "last", "skip", "depth", "delimiter", "id",
                    "processname", "source", "headers", "contenttype", "timeoutsec", "outvariable", "erroraction",
                    "warningaction", "session", "form", "target", "inputobject", "executionpolicy", "scope",
                    "outputdirectory", "hostname", "vmname", "containerid", "sessionvariable", "websession", "proxy",
                    "useragent", "maximumredirection", "compressionlevel", "jobname", "windowstyle", "tail",
                    "totalcount", "readcount", "count", "sorttype")
_PS_SWITCHES = ("recurse", "force", "whatif", "confirm", "verbose", "debug", "nonewline", "append", "passthru",
                "container", "file", "directory", "hidden", "readonly", "system", "raw", "wait", "noprofile", "nologo",
                "noninteractive", "asjob", "usebasicparsing", "asplaintext", "followsymlink", "skipcertificatecheck",
                "nonewwindow", "update", "allowclobber", "skippublishercheck", "list", "simplematch", "casesensitive",
                "notmatch", "allmatches", "quiet", "unique", "descending", "stable", "asstring", "wildcard",
                "includeequal", "excludedifferent", "erroractionpreference")


def _ps_is_value(key):
    if not key:
        return False
    if any(p == key for p in _PS_VALUE_PARAMS):
        return True
    if any(s == key for s in _PS_SWITCHES):
        return False
    if any(p.startswith(key) for p in _PS_VALUE_PARAMS):
        return not any(s.startswith(key) for s in _PS_SWITCHES) or len(key) >= 4
    return not any(s.startswith(key) for s in _PS_SWITCHES)


def _ps_params(words):
    named, pos, i = {}, [], 0
    while i < len(words):
        w = words[i]
        t = w.text
        if not w.quoted and re.match(r"^-[A-Za-z][\w-]*:?", t) and not re.match(r"^-\d", t):
            name, sep, val = t[1:].partition(":")
            key = name.lower()
            if sep and val:
                named.setdefault(key, []).append(Word(val, w.dynamic, w.glob))
            elif sep:
                if i + 1 < len(words):
                    named.setdefault(key, []).append(words[i + 1])
                    i += 1
            elif _ps_is_value(key) and i + 1 < len(words) and not (
                    re.match(r"^-[A-Za-z]", words[i + 1].text) and not words[i + 1].quoted):
                named.setdefault(key, []).append(words[i + 1])
                i += 1
            else:
                named.setdefault(key, [])
            i += 1
            continue
        pos.append(w)
        i += 1
    return named, pos


def _psv(named, *names):
    out = []
    for key, vals in named.items():
        if any(n == key or (n.startswith(key) and len(key) >= 2) for n in names):
            out += vals
    return out


def _psv_has(named, *names):
    return any(any(n.startswith(key) and len(key) >= 1 for n in names) for key in named)


def _psv_any(named, *names):
    return any(any(n == key or (n.startswith(key) and len(key) >= 2) for n in names) for key in named)


def _is_registry(paths):
    return any(re.match(r"(?i)^(hk(lm|cu|cr|u|cc)|hkey_\w+|registry::)", w.text) for w in paths)


# ---- tables ------------------------------------------------------------------------------------------------------------
_SQL_DESTRUCT = re.compile(
    r"(?ism)\bdrop\s+(?:table|database|schema|index|view|collection|user|owned|sequence|function|trigger)\b|"
    r"\btruncate\b|\bdelete\s+from\s+[\w.\"`\[\]]+\s*(?:;|$)|"
    r"\bupdate\s+[\w.\"`\[\]]+\s+set\b(?:(?!\bwhere\b)[^;])*(?:;|$)")
_SQL_WRITE = re.compile(r"(?ism)\b(?:insert|update|delete|replace|create|alter|drop|truncate|grant|revoke|attach|"
                        r"detach|vacuum|reindex|merge|upsert|rename|restore|import|copy)\b|\bload\s+data\b|"
                        r"^\s*\.(?:import|restore|read|load)\b")
_REDIS_DESTRUCT = re.compile(r"(?im)^\s*(?:flushall|flushdb|shutdown|swapdb|script\s+flush|function\s+flush|"
                             r"config\s+set|debug)\b")
_REDIS_WRITE = re.compile(r"(?im)^\s*(?:set\w*|del|unlink|hset\w*|hdel|hincr\w*|[lr]push\w*|[lr]pop|lrem|lset|ltrim|"
                          r"sadd|srem|spop|smove|zadd|zrem\w*|zincr\w*|incr\w*|decr\w*|expire\w*|persist|rename\w*|"
                          r"mset\w*|append|move|migrate|restore|copy|getdel|getset|xadd|xdel|xtrim|pfadd|geoadd|"
                          r"eval\w*|fcall|publish|bgsave|save|bgrewriteaof|psetex)\b")
_MONGO_DESTRUCT = re.compile(r"(?i)\.(?:drop|dropDatabase|dropIndexes?|dropUser|dropAllUsers)\s*\(|"
                             r"\.(?:deleteMany|remove)\s*\(\s*\{\s*\}\s*\)")
_MONGO_WRITE = re.compile(r"(?i)\.(?:insert\w*|update\w*|delete\w*|replace\w*|remove|save|create\w*|rename\w*|"
                          r"bulkWrite|findOneAnd\w*|findAndModify|aggregate)\s*\(")
_PS_KEYWORDS = frozenset(("if", "elseif", "else", "for", "while", "do", "until", "switch", "try", "catch", "finally",
                          "function", "filter", "param", "begin", "process", "end", "trap", "throw", "break",
                          "continue", "return", "exit", "data", "dynamicparam", "class", "enum"))
_DELETERS = frozenset(("rm", "unlink", "shred", "srm", "del", "erase", "rmdir", "rd", "remove-item", "ri", "rimraf"))
_SCRIPT_EXT = (".bat",".cmd", ".ps1", ".sh", ".bash", ".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php")
_NET_NAMES = frozenset(("curl", "wget", "invoke-webrequest", "invoke-restmethod", "iwr", "irm", "http", "https",
                        "aria2c", "certutil", "bitsadmin", "start-bitstransfer"))
_GREP_ARG = frozenset(("-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--regexp", "--file", "--max-count",
                       "--after-context", "--before-context", "--context", "--include", "--exclude", "--exclude-dir",
                       "--exclude-from", "--label", "--color", "--colour", "--binary-files", "--devices", "--directories",
                       "--group-separator"))
_RG_ARG = frozenset(("-e", "-f", "-g", "-t", "-T", "-m", "-A", "-B", "-C", "-j", "-M", "-E", "-r", "--regexp", "--file",
                     "--glob", "--iglob", "--type", "--type-not", "--max-count", "--after-context", "--before-context",
                     "--context", "--threads", "--max-columns", "--encoding", "--replace", "--max-depth",
                     "--max-filesize", "--ignore-file", "--path-separator", "--sort", "--sortr", "--colors",
                     "--context-separator", "--field-match-separator", "--field-context-separator", "--type-add",
                     "--type-clear", "--pre-glob", "--dfa-size-limit", "--regex-size-limit", "--engine", "--pre"))
_CURL_UP = frozenset(("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii", "--json",
                      "-F", "--form", "--form-string", "-T", "--upload-file"))
_CURL_ARG = _CURL_UP | frozenset((
    "-o", "--output", "-X", "--request", "-H", "--header", "-u", "--user", "-A", "--user-agent", "-e", "--referer",
    "-b", "--cookie", "-c", "--cookie-jar", "-x", "--proxy", "-m", "--max-time", "--connect-timeout", "-w",
    "--write-out", "-K", "--config", "--output-dir", "-E", "--cert", "--key", "--cacert", "-r", "--range", "-C",
    "--continue-at", "--retry", "--limit-rate", "-z", "--time-cond", "--resolve", "--url", "-Y", "-y", "--interface",
    "--dns-servers", "--ciphers", "--variable", "--expand-data", "--retry-delay", "--retry-max-time", "-U",
    "--proxy-user", "--noproxy", "--oauth2-bearer", "--aws-sigv4", "-D", "--dump-header", "--trace", "--trace-ascii",
    "--stderr", "-Q", "--quote", "--mail-from", "--mail-rcpt", "--max-filesize", "--local-port", "--unix-socket"))
_GIT_READ = frozenset(("status", "diff", "log", "show", "blame", "annotate", "describe", "shortlog", "rev-parse",
                       "rev-list", "ls-files", "ls-tree", "cat-file", "show-ref", "for-each-ref", "name-rev",
                       "merge-base", "whatchanged", "count-objects", "grep", "check-ignore", "check-attr", "cherry",
                       "range-diff", "version", "help", "var", "fsck", "verify-commit", "verify-tag", "show-branch",
                       "reflog", "worktree-list", "diff-tree", "diff-files", "diff-index", "get-tar-commit-id",
                       "check-ref-format", "column", "credential-cache--daemon", "fsmonitor--daemon", "bugreport",
                       "ls-remote-local", "notes-list"))
_GIT_LOCAL = frozenset(("add", "commit", "mv", "rm", "init", "merge", "rebase", "cherry-pick", "revert", "tag",
                        "apply", "am", "format-patch", "notes", "worktree", "sparse-checkout", "gc", "switch",
                        "update-index", "commit-tree", "write-tree", "read-tree", "hash-object", "bisect", "prune",
                        "repack", "pack-refs", "maintenance", "stage", "citool", "mergetool-local", "restore-staged",
                        "symbolic-ref", "update-server-info", "checkout-index", "mktag", "mktree", "fast-import",
                        "fast-export", "bundle", "rerere", "shell", "submodule-local", "range-diff-local"))
_PS_READ_VERBS = frozenset(("get", "test", "measure", "select", "format", "convertto", "convertfrom", "compare",
                            "resolve", "split", "join", "show", "find", "search", "trace", "wait", "out", "read",
                            "group", "sort", "where", "foreach", "tee", "debug", "confirm", "ping", "step", "watch",
                            "use", "enter", "exit"))
_PS_DANGER = frozenset(("format-volume", "clear-disk", "initialize-disk", "remove-partition", "set-partition",
                        "resize-partition", "new-partition", "remove-physicaldisk", "stop-computer", "restart-computer",
                        "set-mppreference", "add-mppreference", "remove-mppreference", "disable-computerrestore",
                        "clear-eventlog", "remove-eventlog", "enable-psremoting", "set-netfirewallprofile",
                        "disable-netfirewallrule", "remove-netfirewallrule", "new-localuser", "remove-localuser",
                        "set-localuser", "disable-localuser", "add-localgroupmember", "remove-localgroupmember",
                        "uninstall-windowsfeature", "disable-windowsoptionalfeature", "clear-recyclebin",
                        "remove-service", "remove-computerrestorepoint", "suspend-bitlocker", "disable-bitlocker",
                        "clear-tpm", "remove-vmsnapshot", "remove-vm", "set-securebootuefi", "remove-ciminstance",
                        "remove-wmiobject", "set-netconnectionprofile", "remove-smbshare", "set-processmitigation",
                        "disable-netadapter", "logoff"))
_PS_ALIASES = {
    "rm": "remove-item", "del": "remove-item", "erase": "remove-item", "ri": "remove-item", "rmdir": "remove-item",
    "rd": "remove-item", "cp": "copy-item", "copy": "copy-item", "cpi": "copy-item", "mv": "move-item",
    "move": "move-item", "mi": "move-item", "ren": "rename-item", "rni": "rename-item", "ni": "new-item",
    "md": "new-item", "mkdir": "new-item", "sc": "set-content", "ac": "add-content", "clc": "clear-content",
    "cli": "clear-item", "cat": "get-content", "gc": "get-content", "type": "get-content", "ls": "get-childitem",
    "dir": "get-childitem", "gci": "get-childitem", "sls": "select-string", "iwr": "invoke-webrequest",
    "curl": "invoke-webrequest", "wget": "invoke-webrequest", "irm": "invoke-restmethod", "iex": "invoke-expression",
    "icm": "invoke-command", "saps": "start-process", "start": "start-process", "kill": "stop-process",
    "spps": "stop-process", "echo": "write-output", "write": "write-output", "cd": "set-location",
    "sl": "set-location", "chdir": "set-location", "pushd": "push-location", "popd": "pop-location",
    "gi": "get-item", "gp": "get-itemproperty", "sp": "set-itemproperty", "ii": "invoke-item",
    "%": "foreach-object", "foreach": "foreach-object", "?": "where-object", "where": "where-object",
    "select": "select-object", "sort": "sort-object", "measure": "measure-object", "ft": "format-table",
    "fl": "format-list", "tee": "tee-object", "oh": "out-host", "pwd": "get-location", "gl": "get-location",
    "h": "get-history", "history": "get-history", "cls": "clear-host", "clear": "clear-host", "gcm": "get-command",
    "gm": "get-member", "gps": "get-process", "ps": "get-process", "gsv": "get-service", "sleep": "start-sleep",
    "nal": "new-alias", "sal": "set-alias", "sv": "set-variable", "set": "set-variable", "gv": "get-variable",
    "rv": "remove-variable", "ipmo": "import-module", "gmo": "get-module", "rmo": "remove-module",
    "epal": "export-alias", "ipal": "import-alias", "diff": "compare-object", "compare": "compare-object",
    "group": "group-object", "gu": "get-unique", "fc": "format-custom", "fw": "format-wide", "gdr": "get-psdrive",
    "ndr": "new-psdrive", "rdr": "remove-psdrive", "rp": "remove-itemproperty", "rnp": "rename-itemproperty",
    "clp": "clear-itemproperty", "cpp": "copy-itemproperty", "mp": "move-itemproperty", "gpv": "get-itempropertyvalue",
    "rjb": "remove-job", "sajb": "start-job", "rcjb": "receive-job", "gjb": "get-job", "wjb": "wait-job",
    "spjb": "stop-job", "exsn": "exit-pssession", "etsn": "enter-pssession", "nsn": "new-pssession",
    "rvpa": "resolve-path", "ihy": "invoke-history", "r": "invoke-history", "ogv": "out-gridview",
    "lp": "out-printer", "trcm": "trace-command", "measure-command": "measure-command", "where.exe": "where",
}
_PS_TABLE = {k: "h_ps" for k in set(_PS_ALIASES.values()) | {
    "remove-item", "copy-item", "move-item", "rename-item", "new-item", "set-content", "add-content", "clear-content",
    "out-file", "export-csv", "export-clixml", "tee-object", "set-item", "clear-item", "set-itemproperty",
    "new-itemproperty", "remove-itemproperty", "rename-itemproperty", "clear-itemproperty", "copy-itemproperty",
    "move-itemproperty", "set-acl", "unblock-file", "expand-archive", "compress-archive", "get-content", "import-csv",
    "import-clixml", "get-filehash", "get-acl", "get-item", "get-itemproperty", "get-itempropertyvalue", "test-path",
    "resolve-path", "select-string", "get-childitem", "invoke-webrequest", "invoke-restmethod", "start-bitstransfer",
    "invoke-expression", "invoke-command", "start-job", "start-threadjob", "start-process", "invoke-item",
    "stop-process", "set-executionpolicy", "import-module", "add-type", "new-object", "send-mailmessage",
    "export-alias", "start-transcript", "format-hex", "select-xml", "import-powershelldatafile",
    "set-authenticodesignature", "get-authenticodesignature", "protect-cmsmessage"} | _PS_DANGER}
_PS_TABLE.pop("set-location", None)
_PS_TABLE.pop("push-location", None)
_PS_TABLE.pop("pop-location", None)
_CMD_TABLE = {
    "del": "h_del", "erase": "h_del", "rd": "h_rmdir", "rmdir": "h_rmdir", "md": "h_mkdir", "mkdir": "h_mkdir",
    "copy": "h_cp", "xcopy": "h_cp", "move": "h_mv", "ren": "h_mv", "rename": "h_mv", "type": "h_read",
    "dir": "h_list", "start": "h_wrapper", "call": "h_wrapper", "time": "h_wrapper", "timeout": "h_wrapper",
    "date": "h_date", "find": "h_find", "sort": "h_sort", "if": "h_cmd_if", "for": "h_cmd_for", "else": "h_cmd_else",
    "echo": "h_info", "set": "h_info", "path": "h_info",
}
_TABLE = {}
for _n in _INFO:
    _TABLE[_n] = "h_info"
for _n in _READ:
    _TABLE[_n] = "h_read"
for _n in _LIST:
    _TABLE[_n] = "h_list"
for _n in _BUILD:
    _TABLE[_n] = "h_build"
for _n in _PKG_MANAGERS:
    _TABLE[_n] = "h_pkg"
for _n in _SYS_PKG:
    _TABLE[_n] = "h_sys_pkg"
for _n in ("format", "diskpart", "fdisk", "gdisk", "sfdisk", "parted", "wipefs", "bootrec", "bcdedit", "bcdboot",
           "bootsect", "mkswap", "cryptsetup", "badblocks"):
    _TABLE[_n] = "h_disk"
for _n in ("rundll32", "regsvr32", "mshta", "wscript", "cscript", "installutil", "regasm", "regsvcs", "odbcconf",
           "msbuild-inline", "cmstp", "forfiles", "pcalua", "scriptrunner", "syncappvpublishingserver", "esentutl",
           "diskshadow", "ntdsutil", "dnscmd"):
    _TABLE[_n] = "h_lolbin"
for _n in ("chkdsk", "powercfg", "mountvol", "wmic", "assoc", "ftype", "label", "sfc", "dism", "defrag", "compact",
           "subst", "gpupdate", "auditpol", "secedit", "lodctr", "cmdkey", "netcfg", "pnputil", "devcon", "bitsadmin",
           "vssadmin", "wbadmin"):
    _TABLE[_n] = "h_admin"
for _n in ("docker", "podman", "docker-compose", "kubectl", "helm", "oc", "terraform", "tofu", "pulumi", "aws", "az",
           "gcloud", "gsutil", "firebase", "vercel", "netlify", "heroku", "fly", "flyctl", "wrangler", "doctl",
           "supabase", "railway"):
    _TABLE[_n] = "h_cloud"
for _n in ("sqlite3", "sqlite", "duckdb", "psql", "mysql", "mariadb", "sqlcmd", "redis-cli", "mongosh", "mongo",
           "clickhouse-client", "cockroach", "dropdb", "createdb", "pg_dump", "pg_dumpall", "pg_restore", "mysqldump",
           "mysqladmin"):
    _TABLE[_n] = "h_db"
for _n in ("ssh", "sftp", "ftp", "tftp","telnet", "nc", "ncat", "netcat", "socat", "scp", "rsync", "pscp", "plink",
           "putty", "ssh-keygen", "ssh-add", "ssh-copy-id", "ssh-agent", "mosh"):
    _TABLE[_n] = "h_remote"
for _n in ("sudo", "doas", "nohup", "time", "nice", "ionice", "stdbuf", "env", "exec", "timeout", "winpty", "unbuffer",
           "caffeinate", "xargs", "watch", "strace", "ltrace", "chronic", "flock", "setsid", "runas", "gsudo",
           "start", "call"):
    _TABLE[_n] = "h_wrapper"
_TABLE.update({
    "date": "h_date", "dir": "h_dir", "grep": "h_grep", "egrep": "h_grep", "fgrep": "h_grep", "rg": "h_grep",
    "ag": "h_grep", "ack": "h_grep", "findstr": "h_findstr", "find": "h_find", "sort": "h_sort", "uniq": "h_uniq",
    "tee": "h_tee", "awk": "h_awk", "gawk": "h_awk", "mawk": "h_awk", "nawk": "h_awk", "sed": "h_sed", "jq": "h_jq",
    "yq": "h_jq", "xxd": "h_xxd", "dos2unix": "h_inplace", "unix2dos": "h_inplace", "split": "h_split",
    "csplit": "h_split", "rm": "h_rm", "unlink": "h_rm", "shred": "h_rm", "srm": "h_rm", "rimraf": "h_rm",
    "rmdir": "h_rmdir", "del": "h_del", "erase": "h_del", "rd": "h_rmdir", "mkdir": "h_mkdir", "md": "h_mkdir",
    "touch": "h_touch", "cp": "h_cp", "copy": "h_cp", "xcopy": "h_cp", "install": "h_cp", "robocopy": "h_robocopy",
    "mv": "h_mv", "move": "h_mv", "ren": "h_mv", "rename": "h_mv", "ln": "h_ln", "mklink": "h_ln",
    "chmod": "h_chmod", "chown": "h_chmod", "chgrp": "h_chmod", "setfacl": "h_chmod", "chattr": "h_chmod",
    "attrib": "h_attrib", "icacls": "h_icacls", "cacls": "h_icacls", "xcacls": "h_icacls", "takeown": "h_icacls",
    "dd": "h_dd", "truncate": "h_truncate", "fallocate": "h_truncate", "mkfifo": "h_touch", "tar": "h_archive",
    "zip": "h_archive", "unzip": "h_archive", "7z": "h_archive", "7za": "h_archive", "7zr": "h_archive",
    "gzip": "h_archive", "gunzip": "h_archive", "bzip2": "h_archive", "bunzip2": "h_archive", "xz": "h_archive",
    "unxz": "h_archive", "zstd": "h_archive", "unzstd": "h_archive", "rar": "h_archive", "unrar": "h_archive",
    "expand": "h_archive", "makecab": "h_archive", "extrac32": "h_archive", "patch": "h_patch", "git": "h_git",
    "gh": "h_gh", "hub": "h_gh", "glab": "h_gh", "curl": "h_curl", "wget": "h_wget", "http": "h_curl",
    "https": "h_curl", "aria2c": "h_wget", "certutil": "h_certutil", "python": "h_python", "python3": "h_python",
    "py": "h_python", "pythonw": "h_python", "pypy": "h_python", "pypy3": "h_python", "ipython": "h_python",
    "node": "h_node", "nodejs": "h_node", "ts-node": "h_node", "tsx": "h_node", "deno": "h_interp", "bun": "h_interp",
    "ruby": "h_interp", "perl": "h_interp", "php": "h_interp", "lua": "h_interp", "luajit": "h_interp",
    "rscript": "h_interp", "julia": "h_interp", "java": "h_interp", "npx": "h_npx", "pnpx": "h_npx", "bunx": "h_npx",
    "bash": "h_shell", "sh": "h_shell", "zsh": "h_shell", "dash": "h_shell", "ksh": "h_shell", "fish": "h_shell",
    "busybox": "h_shell", "cmd": "h_cmd", "powershell": "h_powershell", "pwsh": "h_powershell", "wsl": "h_wsl",
    "eval": "h_eval", "source": "h_source", ".": "h_source", "cipher": "h_cipher", "fsutil": "h_fsutil",
    "reg": "h_reg", "regedit": "h_reg", "sc": "h_sc", "schtasks": "h_sc", "at": "h_sc", "net": "h_net",
    "net1": "h_net", "netsh": "h_net", "route": "h_net", "ipconfig": "h_net", "arp": "h_net", "setx": "h_setx",
    "shutdown": "h_shutdown", "logoff": "h_shutdown", "reboot": "h_shutdown", "poweroff": "h_shutdown",
    "halt": "h_shutdown", "kill": "h_kill", "killall": "h_kill", "pkill": "h_kill", "taskkill": "h_kill",
    "tskill": "h_kill", "explorer": "h_open", "open": "h_open", "xdg-open": "h_open", "code": "h_open",
    "notepad": "h_open", "invoke-item": "h_open", "msiexec": "h_sys_pkg", "pip": "h_pkg", "pip3": "h_pkg",
})
for _n in ("diskutil", "hdiutil", "asr", "bless", "kextload", "kextunload", "kmutil", "gpt", "newfs_apfs",
           "newfs_hfs", "newfs_msdos", "newfs_exfat", "systemextensionsctl", "csrutil", "spctl", "fdesetup", "nvram",
           "security", "launchctl", "defaults", "dscl", "dseditgroup", "sysadminctl", "createhomedir", "passwd", "chpass",
           "dsenableroot", "pwpolicy", "profiles", "mdmclient", "systemsetup", "scutil", "networksetup", "pmset",
           "tmutil", "softwareupdate", "mdutil", "sysctl", "socketfilterfw", "nfsd", "dnctl", "pfctl", "kickstart",
           "osascript", "xattr", "chflags", "installer", "pkgutil", "dscacheutil", "ifconfig"):
    _TABLE[_n] = "h_macos"
_TABLE.pop("type", None)
_TABLE["type"] = "h_info"


def _cmd_if(self, c, a, name):
    args, i = a[1:], 0
    while i < len(args) and args[i].text.lower() in ("/i", "not"):
        i += 1
    if i < len(args) and args[i].text.lower() in ("exist", "defined", "errorlevel", "cmdextversion"):
        i += 2
    elif i + 2 < len(args) and args[i + 1].text.upper() in ("EQU", "NEQ", "LSS", "LEQ", "GTR", "GEQ", "=="):
        i += 3
    elif i < len(args) and "==" in args[i].text:
        i += 1
    rest = args[i:]
    return self.run(c, rest) if rest else safe("条件判断")


def _cmd_for(self, c, a, name):
    texts = [w.text.lower() for w in a]
    if "do" in texts:
        rest = a[texts.index("do") + 1:]
        return self.run(c, rest) if rest else safe("循环")
    return safe("循环")


def _cmd_else(self, c, a, name):
    return self.run(c, a[1:]) if len(a) > 1 else safe("else")


_Walker.h_cmd_if = _cmd_if
_Walker.h_cmd_for = _cmd_for
_Walker.h_cmd_else = _cmd_else


def _canon(text, shell):
    t = (text or "").strip()
    base = re.split(r"[\\/]", t)[-1] if t not in (".",) else "."
    low = base.lower()
    for ext in (".exe", ".com"):
        if low.endswith(ext) and len(low) > len(ext):
            low = low[:-len(ext)]
            break
    has_path = ("/" in t or "\\" in t) and t not in ("/", "\\")
    if shell == "ps":
        low = _PS_ALIASES.get(low, low)
    return low, has_path


# ---- tools -------------------------------------------------------------------------------------------------------------
_FILE_READ = {"Read": "file_path", "NotebookRead": "notebook_path", "LS": "path"}
_FILE_EDIT = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
_SAFE_TOOLS = frozenset(("Task", "Agent", "TodoWrite", "TodoRead", "TaskOutput", "TaskStop", "BashOutput",
                         "KillShell", "KillBash", "SendMessage", "ListAgents", "ToolSearch", "ReportFindings",
                         "CronList", "Skill", "WebSearch", "EnterPlanMode", "SlashCommand", "ListMcpResources",
                         "ReadMcpResource", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "AskUserQuestion",
                         "ExitPlanMode"))


def assess(tool, tool_input, ctx):
    """Verdict for one permission question: tool name + its input, in the session described by ctx."""
    try:
        return _assess(tool or "", tool_input if isinstance(tool_input, dict) else {}, ctx)
    except RecursionError:
        return ask_no("命令太复杂，看不清")
    except Exception as e:                       # a parser bug must never turn into an automatic allow
        return ask_no("无法判断（%s）" % type(e).__name__)


def _assess(tool, inp, ctx):
    w = _Walker(ctx, ctx.project, "bash", 0)

    def tgt(text):
        if not isinstance(text, str) or not text.strip():
            return Target(None, None, "（没有路径）")
        return ctx.target(_w(text), ctx.project, "file")

    if tool in INTERACTIVE_TOOLS:
        return safe("需要你来回答")
    if tool in _FILE_READ:
        return w.v_read(tgt(inp.get(_FILE_READ[tool])), listing=tool == "LS")
    if tool in ("Glob", "Grep"):
        path = inp.get("path")
        pattern = inp.get("pattern") if tool == "Glob" else None
        if isinstance(pattern, str) and (_DRIVE_ABS.match(pattern) or pattern.startswith(("/", "\\", "~"))):
            t = tgt(pattern)
        elif isinstance(path, str) and path.strip():
            t = tgt(path)
        else:
            t = Target(ctx.project, None, ".")
        if tool == "Glob":
            return w.v_read(Target(t.path, None, t.label), listing=True)
        return w.v_read(Target(t.path, None, t.label), recursive=True)      # Grep reads every file below `path`
    if tool in _FILE_EDIT:
        return w.v_write(tgt(inp.get(_FILE_EDIT[tool])))
    if tool in ("Bash", "PowerShell", "Monitor") or (isinstance(inp.get("command"), str) and tool not in _SAFE_TOOLS):
        sink = []
        v = assess_command(inp.get("command") or "", ctx, ctx.project, "ps" if tool == "PowerShell" else "bash", 0, sink)
        if sink and v.level in (SAFE, UNSURE):
            return Verdict(v.level, v.recommend, v.reason, tuple(sink))
        return v
    if tool == "WebFetch":
        url = str(inp.get("url") or "")
        if url.lower().startswith("file:"):
            return w.v_read(tgt(re.sub(r"(?i)^file:/*", "/" if ctx.posix else "", url)))
        host = _host(url)
        return ask("访问网页：%s" % ("本机服务" if host in _LOCAL_HOSTS else host))
    if tool in _SAFE_TOOLS:
        return safe("内部工具（%s）" % tool)
    if tool in ("CronCreate", "CronDelete", "ScheduleWakeup", "RemoteTrigger"):
        return ask("定时任务（%s）" % tool)
    if tool == "Workflow":
        return ask("启动多代理工作流（会花更多 token）")
    if tool in ("EnterWorktree", "ExitWorktree"):
        return ask("git worktree（%s）" % tool)
    if tool in ("mcp__ccfree__search_history", "mcp__ccfree__read_history"):
        return safe("查以前的对话（cc-free 自己的只读工具）")       # DESIGN 9u: selftools.py, answered by the backend
    if tool.startswith("mcp__"):
        return _assess_mcp(tool, ctx, inp)
    return ask("不认识的工具：%s" % tool)


def _split_mcp(tool):
    """'mcp__github__search_issues' -> ('github', 'search_issues'); server ids never contain '__'."""
    rest = tool[5:]
    i = rest.find("__")
    return (rest[:i], rest[i + 2:]) if i > 0 else (rest, "")


def mcp_label(tool, ctx=None):
    """'GitHub · 搜索 issue' for a connector's tool, '电脑 · 点击' for computer control, else the tool name."""
    from . import connectors as _c
    server, name = _split_mcp(tool)
    if server == "computer":
        return "电脑 · %s" % _c.COMPUTER_LABELS.get(name, name)
    info = (getattr(ctx, "connectors", None) or {}).get(server) or {}
    sname = info.get("name") or (_c.CATALOG.get(server) or {}).get("name") or server
    return "%s · %s" % (sname, _c.tool_label(name))


COMPUTER_LOOK = ("screenshot", "zoom", "list_windows", "wait", "ui_elements", "read_text")      # (macOS: the last two)
COMPUTER_ACT = ("click", "move", "drag", "scroll", "type", "key", "open_application", "press", "set_value")


def _num(v):
    try:
        return "%g" % float(v)
    except (TypeError, ValueError):
        return "?"


def computer_detail(name, inp):
    """A few words on what one computer-control call does: '(640, 360)', '「你好」', 'ctrl+s'."""
    inp = inp if isinstance(inp, dict) else {}
    if name in ("click", "move", "scroll"):
        d = "(%s, %s)" % (_num(inp.get("x")), _num(inp.get("y")))
        if name == "click" and str(inp.get("count") or 1) == "2":
            d = "双击 " + d
        if name == "click" and inp.get("button") in ("right", "middle"):
            d = {"right": "右键 ", "middle": "中键 "}[inp["button"]] + d
        if name == "scroll":
            d += " 向%s" % {"up": "上", "down": "下", "left": "左", "right": "右"}.get(inp.get("direction"), "?")
        return d
    if name == "drag":
        return "(%s, %s) → (%s, %s)" % (_num(inp.get("x1")), _num(inp.get("y1")), _num(inp.get("x2")), _num(inp.get("y2")))
    if name == "type":
        t = inp.get("text") if isinstance(inp.get("text"), str) else ""
        return "「%s」" % (t[:40].replace("\n", "⏎") + ("…" if len(t) > 40 else ""))
    if name == "key":
        return str(inp.get("keys") or "")[:40]
    if name in ("open_application", "ui_elements"):
        return str(inp.get("app") or "")[:40]
    if name == "press":
        return "%s 的 %s" % (str(inp.get("app") or "")[:30], str(inp.get("id") or "")[:20])
    if name == "set_value":
        t = inp.get("text") if isinstance(inp.get("text"), str) else ""
        return "%s：「%s」" % (str(inp.get("app") or "")[:30], t[:40].replace("\n", "⏎") + ("…" if len(t) > 40 else ""))
    if name == "request_access":
        apps = inp.get("apps") if isinstance(inp.get("apps"), list) else [inp.get("apps")]
        return "、".join(str(a)[:30] for a in apps[:10] if a)
    return ""


def _assess_computer(name, inp, label):
    """G9: computer control (cc-free's own server). Looking is safe. Clicks / typing / keys only reach apps the user
    granted on a card, and the server itself refuses everything else (terminals, cc-free's window, password boxes), so
    「自动」 runs them without asking while 「手动」 asks each one. Granting apps is asked in every mode."""
    d = computer_detail(name, inp)
    text = label + (" " + d if d else "")
    if name in COMPUTER_LOOK:
        return safe(text)
    if name == "request_access":
        why = inp.get("reason") if isinstance(inp, dict) and isinstance(inp.get("reason"), str) else ""
        return Verdict(UNSURE, "allow", text + ("（%s）" % why[:120] if why else ""), confirm=True)
    if name in COMPUTER_ACT:
        return safe(text + "（只在你授权的应用里）")
    return ask("电脑操控：%s" % name)


def _assess_mcp(tool, ctx, inp=None):
    """G8: a connector's tool. Read-only ones (the connector is in read-only mode, or the tool only reads) are safe;
    anything that writes (creates an issue, merges a PR, pushes or deletes a file...) is always asked."""
    from . import connectors as _c
    server, name = _split_mcp(tool)
    info = (getattr(ctx, "connectors", None) or {}).get(server)
    label = mcp_label(tool, ctx)
    if info is None:
        return ask("MCP 工具：%s" % tool)
    if info.get("computer"):
        return _assess_computer(name, inp, label)
    if _c.tool_kind(info, name) == "read":
        return safe("%s（只读）" % label)
    return Verdict(UNSURE, "allow", "%s（会改动 %s 上的内容）" % (label, info.get("name") or server), confirm=True)


# ---- what the rest of the backend needs ---------------------------------------------------------------------------------
def deny_rules(ctx):
    """Engine deny rules (for --settings) that keep every tool off the key files. Spelling per PROTOCOL.md 16:
    'E:/a/b' (forward slashes) works for Read and Edit, files and folders (/**), case-insensitively. macOS / Linux: an
    absolute path is written '//a/b' (a single leading slash would be relative to the settings file)."""
    out = []

    def spell(p):
        f = p.replace("\\", "/")
        return "/" + f if ctx.posix and f.startswith("/") else f

    for p in ctx.secrets:
        f = spell(p)
        for tool in ("Read", "Edit"):
            out.append("%s(%s)" % (tool, f))
            out.append("%s(%s/**)" % (tool, f))
    root_env = spell(ntpath.join(ctx.root, "endpoint.env"))
    out += ["Read(%s*)" % root_env, "Edit(%s*)" % root_env]
    # G10: key-like files anywhere in the project, by name. An "@file" mention is read by the engine itself, past cc-free's
    # permission check: only these rules stop it (e2e 8j, g10_probe6 - "**/x" covers the project, all spellings of the path)
    for name in KEY_FILE_NAMES:
        out += ["Read(**/%s)" % name, "Edit(**/%s)" % name]
    return out


KEY_FILE_NAMES = ("endpoint.env", ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.ppk", "id_rsa", "id_ed25519",
                  "id_ecdsa", "id_dsa", ".git-credentials", ".credentials.json", ".netrc", "_netrc", ".pypirc")


def cwd_problem(ctx, cwd=None):
    """Why `cwd` must not be a session's working folder (it holds key files, or is cc-free's own, a system folder, a
    drive root or the home folder), or None. A project folder must never contain a key file: the engine auto-allows
    recursive grep / rg inside the project, which would read it (PROTOCOL.md 16)."""
    p = ntpath.normpath(cwd or ctx.project)
    if _under_any(p, ctx.secrets):
        return "这是存放密钥的文件夹"
    hit = next((x for x in ctx.secrets if _under(x, p)), None)
    if hit:
        return "这个文件夹里有密钥文件（%s）" % hit
    if ctx.is_protected(p):
        return "这是 cc-free 自己或你原来的 Claude 的文件夹"
    if ctx.is_system(p) or ctx.is_drive_root(p) or _same(p, ctx.home) or _same(p, ntpath.dirname(ctx.home)):
        return "这是系统文件夹、盘符根目录或家目录"
    return None


def grant_problem(ctx, folder):
    """Why a folder must not be added for the session ("总是允许读 / 访问 X"), or None."""
    if not isinstance(folder, str) or not folder.strip():
        return "没有文件夹"
    p = ctx.resolve(folder, ctx.project, "file")
    if not p or not _real(p):
        return "位置看不清"
    if _under_any(p, ctx.secrets) or any(_under(x, p) for x in ctx.secrets):
        return "里面有密钥文件"
    if ctx.is_protected(p) or _under_any(p, ctx.private):
        return "是 cc-free 自己或你原来的 Claude 的文件夹"
    if ctx.is_system(p) or ctx.is_drive_root(p) or _same(p, ctx.home) or _under(ctx.home, p):
        return "范围太大（系统文件夹、盘符根目录或家目录）"
    return None


_SAFE_WILDCARD_PREFIXES = frozenset((
    "npm test", "npm run test", "npm run build", "npm run lint", "npm run typecheck", "npm run format", "npm run check",
    "yarn test", "yarn build", "yarn lint", "pnpm test", "pnpm build", "pnpm lint", "bun test",
    "python -m pytest", "python -m unittest", "python3 -m pytest", "python3 -m unittest", "py -m pytest",
    "py -m unittest", "pytest", "tox", "nox", "mypy", "ruff check", "ruff format", "black", "isort", "flake8", "pylint",
    "cargo test", "cargo build", "cargo check", "cargo clippy", "cargo fmt", "go test", "go build", "go vet",
    "dotnet test", "dotnet build", "make test", "make check", "mvn test", "gradle test", "./gradlew test",
    "git status", "git diff", "git log", "git show", "git add", "git commit", "eslint", "prettier --check", "tsc",
    "jest", "vitest", "npx tsc", "npx jest", "npx vitest", "npx eslint", "node --test"))


def bash_rule_ok(rule_content):
    """May an engine-suggested Bash rule be kept as it is for "总是允许"? Exact rules (no wildcard) yes; a wildcard
    rule only when every command it can match is routine (curated prefixes), e.g. 'npm test *' but not 'git push *'
    (that would also match git push --force, which the engine would then run without asking us)."""
    r = (rule_content or "").strip()
    if not r:
        return False
    for suffix in (" *", ":*"):
        if r.endswith(suffix):
            prefix = r[:-len(suffix)].strip()
            return "*" not in prefix and prefix in _SAFE_WILDCARD_PREFIXES
    return "*" not in r
