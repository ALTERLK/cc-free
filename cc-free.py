#!/usr/bin/env python3
"""cc-free.py - run a SECOND, isolated Claude Code against YOUR OWN endpoint (macOS / Linux).

The POSIX twin of cc-free.ps1: the same steps in the same order, the same refusals (exit code 2), the same environment.
Process-scoped only: nothing is written to ~/.claude, the shell profile or the keychain. Fails closed: if the endpoint is
missing, unlisted, or an Anthropic/Claude host, it refuses to start. Standard library only.

Usage:  ./cc-free.sh            -> interactive session in <cc-free>/work
        ./cc-free.sh -p "task"  -> headless one-shot (extra args go to claude)
        python3 -I -X utf8 cc-free.py [claude args...]     (what the GUI backend runs)
Optional (set by the GUI backend, process-scoped): CC_FREE_PROFILE=<id from profiles.json> selects a model profile;
CC_FREE_FILE_CHECKPOINTS=1 turns on file checkpoints; CC_FREE_TMPDIR, CC_FREE_CWD, CC_FREE_ENGINE (see below).
Tests only: CC_FREE_ENV, CC_FREE_HOME (both must point inside the cc-free root)."""
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.realpath(os.path.abspath(__file__)))
ANTHROPIC_HOSTS = ("anthropic.com", "claude.ai", "claude.com")
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
CLEAR_PREFIXES = ("ANTHROPIC_", "CLAUDE", "DISABLE_", "MAX_THINKING_", "MCP_TIMEOUT", "API_TIMEOUT_")
REQUIRED = ("BASE_URL", "AUTH_TOKEN", "MODEL", "ALLOWED_HOSTS")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
VERSION_RE = re.compile(r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}$")


class Refuse(Exception):
    pass


def _fold(p):
    # APFS (the macOS default) and NTFS ignore case, so "inside the root" is compared without it, like cc-free.ps1 does
    return os.path.realpath(os.path.abspath(p)).lower()


def inside_root(path, root=ROOT):
    """True only for a path strictly INSIDE the cc-free root (links resolved first, so a link can not lead outside)."""
    base = _fold(root).rstrip(os.sep) + os.sep
    return _fold(path).startswith(base)


def clear_inherited(env):
    """Step 1: drop everything inherited from other Claude sessions / gateways (case-insensitive, like Windows)."""
    for n in list(env):
        if n.upper().startswith(CLEAR_PREFIXES):
            del env[n]
    left = [n for n in env if n.upper().startswith(("ANTHROPIC_", "CLAUDE"))]
    if left:
        raise Refuse("could not clear inherited variables: " + ", ".join(left))


def read_env_file(path):
    """Step 2: KEY=VALUE lines, '#' comments, surrounding quotes dropped. Values are never printed."""
    cfg = {}
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            t = line.strip()
            if not t or t.startswith("#"):
                continue
            i = t.find("=")
            if i < 1:
                continue
            cfg[t[:i].strip()] = t[i + 1:].strip().strip('"').strip("'")
    return cfg


def check_endpoint(cfg):
    """Step 3: fail-closed endpoint check. -> the host (lower case)."""
    for k in REQUIRED:
        if not cfg.get(k):
            raise Refuse("endpoint.env: " + k + " is empty")
    try:
        u = urllib.parse.urlsplit(cfg["BASE_URL"])
        host = (u.hostname or "").lower()
        u.port                                              # noqa: B018 - raises on a bad port
    except ValueError:
        raise Refuse("BASE_URL is not a valid absolute URL") from None
    if u.scheme not in ("http", "https") or not host:
        raise Refuse("BASE_URL is not a valid absolute URL")
    shown = "[" + host + "]" if ":" in host else host       # cc-free.ps1 sees IPv6 hosts in brackets
    loopback = host in LOOPBACK or shown in LOOPBACK
    if u.scheme != "https" and not loopback:
        raise Refuse("BASE_URL must be https (plain http is allowed only for a local gateway on 127.0.0.1)")
    for bad in ANTHROPIC_HOSTS:
        if host == bad or host.endswith("." + bad):
            raise Refuse("BASE_URL points at an Anthropic host (" + host + ") - refusing")
    allowed = [x.strip().lower() for x in cfg["ALLOWED_HOSTS"].split(",") if x.strip()]
    if host not in allowed and shown not in allowed:
        raise Refuse("host '" + shown + "' is not in ALLOWED_HOSTS")
    return shown


def pick_profile(env, cfg, env_file):
    """Step 3b: optional profile = a NAME (never a secret); the gateway routes by model name. -> (model, small, note)"""
    model = cfg["MODEL"]
    small = cfg.get("SMALL_MODEL") or model
    pid = env.get("CC_FREE_PROFILE")
    if not pid:
        return model, small, ""
    if not PROFILE_RE.match(pid):
        raise Refuse("CC_FREE_PROFILE is not a valid profile id")
    pf = os.path.join(os.path.dirname(env_file), "profiles.json")
    if not os.path.isfile(pf):
        raise Refuse("CC_FREE_PROFILE is set but profiles.json is missing next to the env file")
    try:
        with open(pf, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        raise Refuse("profiles.json is not valid JSON") from None
    known = list((doc.get("profiles") or {}).keys()) if isinstance(doc, dict) and isinstance(doc.get("profiles"), dict) else []
    if pid not in known:                                    # case-sensitive, like -cnotcontains
        raise Refuse("profile '" + pid + "' is not defined in profiles.json")
    return pid, pid, " | profile = " + pid


def egress_port(base_url, token, timeout=4.0):
    """Step 4b: ask the gateway which port its egress guard listens on. No guard -> no engine (fail closed)."""
    rq = urllib.request.Request(base_url.rstrip("/") + "/_egress", headers={"Authorization": "Bearer " + token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a system proxy
    try:
        with opener.open(rq, timeout=timeout) as r:
            port = int(json.loads(r.read().decode("utf-8")).get("port"))
    except Exception:            # noqa: BLE001
        raise Refuse("the gateway's egress guard does not answer - start (or restart) the gateway first "
                     "(gateway/start-gateway.sh)") from None
    if port < 1 or port > 65535:
        raise Refuse("the gateway named no egress guard port")
    return port


def pick_engine(env, root=ROOT):
    """Step 6: engines/active.json names the version in use; CC_FREE_ENGINE picks another INSTALLED version. Without
    active.json the original install in app/ is used. -> (engine folder, claude program)"""
    eng_dir = os.path.join(root, "app")
    eng_root = os.path.join(root, "engines")
    want = env.get("CC_FREE_ENGINE")
    if not want:
        act = os.path.join(eng_root, "active.json")
        if os.path.isfile(act):
            try:
                with open(act, encoding="utf-8-sig") as fh:
                    want = str(json.load(fh).get("active") or "")
            except (OSError, ValueError, AttributeError):
                raise Refuse("engines/active.json is not valid JSON") from None
            if not want:
                raise Refuse("engines/active.json names no engine")
    if want:
        if not VERSION_RE.match(want):
            raise Refuse("the engine version is not valid")
        eng_dir = os.path.join(eng_root, want)
    claude = os.path.join(eng_dir, "node_modules", ".bin", "claude")
    if not os.path.isfile(claude):
        raise Refuse("the engine is not installed: " + eng_dir)
    return eng_dir, claude


def prepare(argv, environ=None, root=ROOT, probe_egress=egress_port):
    """Everything but the exec: -> (program, argv, env, cwd, note). Raises Refuse."""
    env = dict(os.environ if environ is None else environ)

    # 1) inherited Claude / gateway variables go
    clear_inherited(env)

    # 2) endpoint.env (or CC_FREE_ENV: offline test/mock configs only, INSIDE the root; an invalid value refuses)
    env_file = os.path.join(root, "endpoint.env")
    env_note = ""
    if env.get("CC_FREE_ENV"):
        want = os.path.abspath(env["CC_FREE_ENV"])
        if not inside_root(want, root):
            raise Refuse("CC_FREE_ENV must point inside " + root)
        env_file = want
        env_note = " | env = " + os.path.basename(want)
    if not os.path.isfile(env_file):
        raise Refuse("missing endpoint.env - copy endpoint.env.example to endpoint.env and fill it in")
    try:
        cfg = read_env_file(env_file)
    except (OSError, UnicodeDecodeError):
        raise Refuse("endpoint.env can not be read") from None

    # 3) fail-closed endpoint check, 3b) profile
    host = check_endpoint(cfg)
    model, small, prof_note = pick_profile(env, cfg, env_file)

    # 4) process-scoped configuration
    cfg_dir = os.path.join(os.path.expanduser("~"), ".cc-free")
    if env.get("CC_FREE_HOME"):          # separate config/history dir for tests: INSIDE the root, otherwise refuse
        want = os.path.abspath(env["CC_FREE_HOME"])
        if not inside_root(want, root):
            raise Refuse("CC_FREE_HOME must point inside " + root)
        os.makedirs(want, exist_ok=True)
        cfg_dir = want
    env["CLAUDE_CONFIG_DIR"] = cfg_dir
    env["ANTHROPIC_BASE_URL"] = cfg["BASE_URL"]
    env["ANTHROPIC_AUTH_TOKEN"] = cfg["AUTH_TOKEN"]
    env["ANTHROPIC_MODEL"] = model
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = small      # background/small-model alias must also exist on YOUR endpoint
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
    for p in ("NO_PROXY", "no_proxy"):                # never send loopback gateway traffic through a system/HTTP proxy
        cur = env.get(p)
        env[p] = cur + ",127.0.0.1,localhost" if cur else "127.0.0.1,localhost"
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["DISABLE_TELEMETRY"] = "1"
    env["DISABLE_AUTOUPDATER"] = "1"

    # 4b) the egress guard: every https connection the engine opens goes through it (fail closed without it)
    port = probe_egress(cfg["BASE_URL"], cfg["AUTH_TOKEN"])
    env["HTTPS_PROXY"] = "http://127.0.0.1:%d" % port
    env["https_proxy"] = env["HTTPS_PROXY"]
    if env.get("CC_FREE_FILE_CHECKPOINTS") == "1":   # re-added on purpose after step 1 (backups go to cfg_dir)
        env["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"] = "true"
    tmp = env.get("CC_FREE_TMPDIR")
    if tmp and os.path.isabs(tmp) and os.path.isdir(tmp):
        env["CLAUDE_CODE_TMPDIR"] = tmp

    # 5) dedicated workspace so no .claude/ folders appear in real projects; CC_FREE_CWD only INSIDE the root
    work = os.path.join(root, "work")
    want = env.get("CC_FREE_CWD")
    if want and os.path.exists(want):
        full = os.path.realpath(want)
        if inside_root(full, root):
            work = full
    os.makedirs(work, exist_ok=True)

    # 6) which engine
    eng_dir, claude = pick_engine(env, root)

    # node (when the engine is a script) and git are found through PATH; a Finder start may lack Homebrew's folders
    path = env.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
    for d in ("/opt/homebrew/bin", "/usr/local/bin"):
        if os.path.isdir(d) and d not in path.split(os.pathsep):
            path = path + os.pathsep + d
    env["PATH"] = path

    note = ("cc-free: endpoint host = " + host + " | model = " + model + " | config = " + cfg_dir + " | engine = "
            + os.path.basename(eng_dir) + env_note + prof_note)
    return claude, [claude] + list(argv), env, work, note


def main(argv):
    try:
        prog, args, env, cwd, note = prepare(argv)
    except Refuse as e:
        sys.stderr.write("cc-free: " + str(e) + "\n")
        return 2
    sys.stderr.write(note + "\n")         # stderr, so -p JSON on stdout stays clean
    sys.stderr.flush()
    os.chdir(cwd)
    os.execve(prog, args, env)            # the engine takes over this process (same pid, same process group)
    return 0                              # not reached


if __name__ == "__main__":
    if os.name == "nt":
        sys.stderr.write("cc-free: on Windows use cc-free.bat (cc-free.ps1)\n")
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
