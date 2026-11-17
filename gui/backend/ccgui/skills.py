"""skills.py - DESIGN 9w (plan phase 5): skills, Claude Code plugins and DSH plugins, from a local folder or a GitHub link.

What the engine takes (gui\\g0\\h5_probe.py, PROTOCOL.md 26):
  - a skill folder <config dir>\\skills\\<name>\\SKILL.md is listed and the Skill tool loads it. Installed skills go there;
    a switched-off one waits in <gui>\\skills-off\\<name>. New conversations see the change.
  - a plugin folder given with --plugin-dir: its skills, commands and agents are loaded, and its command hooks RUN
    WITHOUT ASKING. Its .mcp.json servers do not start under --strict-mcp-config (cc-free always uses it), so cc-free
    adds them itself with mcp_set_servers, like the connectors. Plugins live in <gui>\\plugins\\<name>.
  - hooks and MCP servers run programs on this computer, so each needs its own yes: off, the hooks file is set aside
    inside the plugin folder (hooks\\hooks.json -> hooks.json.cc-free-off, a "hooks" key of plugin.json goes to
    .claude-plugin\\cc-free-off.json) and the servers are not added.

Installing is two steps, so you see what a thing carries before it is on this computer for good:
  inspect({"path": folder} | {"url": github link}) -> a report (kind, skills with their scripts and the tools they ask
      for, commands, agents, hooks with their commands, MCP servers with their commands, what can not be used) and a
      staging id. A GitHub link is downloaded once (a zip, size-limited, extracted safely) into <gui>\\staging\\<id>.
  install(stage, pick, hooks, mcp) -> installs from the staging copy.

Kinds: "skill" (a folder with SKILL.md), "skills" (a folder of skill folders), "plugin" (.claude-plugin\\plugin.json),
"marketplace" (.claude-plugin\\marketplace.json: pick one of its plugins; one in another repository is inspected on its
own), "dsh" (a DeepSeek Harness plugin: package.json with a "dsh" field or @deepseek-ai/cordis - its skills, MCP servers
and Claude-format hooks are turned into a plugin folder; its TypeScript runtime part is listed as not supported).
"""
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
STAGE_RE = re.compile(r"^[a-f0-9]{16}$")
GITHUB_RE = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?"
                       r"(?:/(?:tree|blob)/([^/?#]+)(/[^?#]*)?)?/?(?:[?#].*)?$")
SHORT_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")
MAX_ZIP = 30 * 1024 * 1024                # download
MAX_TREE = 100 * 1024 * 1024              # extracted / copied
MAX_FILES = 5000
STAGE_TTL = 3600
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".hg", ".svn"}
SCRIPT_EXT = {".py", ".sh", ".bash", ".zsh", ".command", ".ps1", ".psm1", ".bat", ".cmd", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php",
              ".exe", ".dll", ".so", ".dylib", ".jar", ".vbs"}
BINARY_EXT = {".exe", ".dll", ".so", ".dylib", ".jar"}
HOOKS_OFF = "hooks.json.cc-free-off"
MANIFEST_OFF = "cc-free-off.json"


class SkillError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def secret_name(name):
    n = name.lower()
    return n in (".env", "endpoint.env", "github.token", "id_rsa", "id_ed25519") or n.startswith(".env.") or \
        n.endswith((".key", ".pem", ".pfx", ".p12", ".token"))


def slug(text, fallback="plugin"):
    s = re.sub(r"[^a-z0-9._-]+", "-", str(text or "").lower().split("/")[-1]).strip("-._")[:64]
    return s if NAME_RE.match(s or "") else fallback


# ---- reading what a folder carries ---------------------------------------------------------------------------------
def frontmatter(text):
    """The small YAML head of a SKILL.md / command / agent: key: value, [a, b] and "- a" lists. -> dict."""
    m = re.match(r"\A﻿?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", text or "", re.S)
    out, key = {}, None
    if not m:
        return out
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        li = re.match(r"^\s+-\s+(.*)$", line)
        if li and key:
            v = out.get(key)
            out[key] = (v if isinstance(v, list) else []) + [li.group(1).strip().strip("\"'")]
            continue
        kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not kv:
            continue
        key, v = kv.group(1), kv.group(2).strip()
        if v.startswith("[") and v.endswith("]"):
            out[key] = [x.strip().strip("\"'") for x in v[1:-1].split(",") if x.strip()]
        elif v in ("|", ">", "|-", ">-", ""):
            out[key] = ""
        else:
            out[key] = v.strip("\"'")
    return out


def _read(path, limit=200000):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _json(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _files(root):
    """Relative paths of the files under root (no links, no .git / node_modules)."""
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not os.path.islink(os.path.join(d, x)))
        for f in sorted(files):
            p = os.path.join(d, f)
            if not os.path.islink(p):
                out.append(os.path.relpath(p, root))
    return out


def _tools(v):
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    return [x.strip() for x in re.split(r"[,\s]+(?![^()]*\))", str(v or "")) if x.strip()]


def skill_info(folder):
    fm = frontmatter(_read(os.path.join(folder, "SKILL.md")))
    files = _files(folder)
    scripts = [f.replace("\\", "/") for f in files if os.path.splitext(f)[1].lower() in SCRIPT_EXT]
    return {"name": slug(fm.get("name") or os.path.basename(folder), "skill"), "title": fm.get("name") or os.path.basename(folder),
            "description": str(fm.get("description") or "")[:600], "tools": _tools(fm.get("allowed-tools")),
            "files": len(files), "scripts": scripts,
            "binaries": [s for s in scripts if os.path.splitext(s)[1].lower() in BINARY_EXT]}


def _skill_dirs(root):
    """Skill folders right under root (root\\<x>\\SKILL.md)."""
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for n in names:
        p = os.path.join(root, n)
        if os.path.isdir(p) and not os.path.islink(p) and os.path.isfile(os.path.join(p, "SKILL.md")):
            out.append(p)
    return out


def _md_names(folder):
    try:
        return sorted(os.path.splitext(n)[0] for n in os.listdir(folder) if n.lower().endswith(".md"))
    except OSError:
        return []


def hooks_of(doc):
    """{"hooks": {Event: [{"matcher", "hooks": [{type, command}]}]}} (or the inner dict) -> [{event, matcher, type, command}]."""
    out = []
    if not isinstance(doc, dict):
        return out
    events = doc.get("hooks") if isinstance(doc.get("hooks"), dict) else doc
    for ev, groups in events.items():
        for g in groups if isinstance(groups, list) else []:
            if not isinstance(g, dict):
                continue
            for h in g.get("hooks") or []:
                if isinstance(h, dict):
                    out.append({"event": str(ev), "matcher": str(g.get("matcher") or ""), "type": str(h.get("type") or "command"),
                                "command": str(h.get("command") or h.get("prompt") or "")[:500]})
    return out


def mcp_of(doc):
    """.mcp.json ({"mcpServers": {...}} or the inner dict) -> {name: config}."""
    if not isinstance(doc, dict):
        return {}
    inner = doc.get("mcpServers") if isinstance(doc.get("mcpServers"), dict) else doc
    return {str(k): v for k, v in inner.items() if isinstance(v, dict) and (v.get("command") or v.get("url"))}


def mcp_view(servers):
    out = []
    for name, c in servers.items():
        t = c.get("type") or ("stdio" if c.get("command") else "http")
        out.append({"name": name, "type": t, "command": " ".join([str(c.get("command") or "")] + [str(a) for a in c.get("args") or []]).strip()[:500],
                    "url": str(c.get("url") or "")[:300], "env": sorted(str(k) for k in (c.get("env") or {}))})
    return out


def _plugin_hooks(root, manifest):
    h = manifest.get("hooks") if isinstance(manifest, dict) else None
    if isinstance(h, dict):
        return hooks_of(h)
    if isinstance(h, str):
        p = _inside(root, h)
        return hooks_of(_json(p)) if p else []
    for rel in (os.path.join("hooks", "hooks.json"), os.path.join("hooks", HOOKS_OFF)):
        doc = _json(os.path.join(root, rel))
        if doc is not None:
            return hooks_of(doc)
    off = _json(os.path.join(root, ".claude-plugin", MANIFEST_OFF)) or {}
    return hooks_of(off.get("hooks")) if isinstance(off.get("hooks"), dict) else []


def _plugin_mcp(root, manifest):
    m = manifest.get("mcpServers") if isinstance(manifest, dict) else None
    if isinstance(m, dict):
        return mcp_of(m)
    if isinstance(m, str):
        p = _inside(root, m)
        return mcp_of(_json(p)) if p else {}
    return mcp_of(_json(os.path.join(root, ".mcp.json")))


def _inside(root, rel):
    """root + a path a manifest gives, only when it stays inside root."""
    p = os.path.normpath(os.path.join(root, str(rel).replace("${CLAUDE_PLUGIN_ROOT}", "").lstrip("/\\")))
    r = os.path.normpath(root)
    return p if os.path.normcase(p).startswith(os.path.normcase(r) + os.sep) and os.path.isfile(p) else None


def plugin_info(root):
    man = _json(os.path.join(root, ".claude-plugin", "plugin.json")) or {}
    skills_root = os.path.join(root, "skills")
    return {"name": slug(man.get("name") or os.path.basename(root)), "version": str(man.get("version") or "")[:40],
            "description": str(man.get("description") or "")[:600],
            "skills": [skill_info(d) for d in _skill_dirs(skills_root)],
            "commands": _md_names(os.path.join(root, "commands")), "agents": _md_names(os.path.join(root, "agents")),
            "hooks": _plugin_hooks(root, man), "mcp": mcp_view(_plugin_mcp(root, man))}


# ---- DeepSeek Harness plugins --------------------------------------------------------------------------------------
def dsh_package(root):
    pkg = _json(os.path.join(root, "package.json"))
    if not pkg:
        return None
    deps = {}
    for k in ("dependencies", "peerDependencies", "devDependencies"):
        if isinstance(pkg.get(k), dict):
            deps.update(pkg[k])
    if "dsh" in pkg or any(d.startswith("@deepseek-ai/") for d in deps):
        return pkg
    return None


def _dsh_parts(root, pkg):
    """-> (skills root, mcp servers, hooks doc, unsupported list)."""
    meta = pkg.get("dsh") if isinstance(pkg.get("dsh"), dict) else {}
    sroot = os.path.join(root, "skills")
    if isinstance(meta.get("skills"), str):
        cand = os.path.normpath(os.path.join(root, meta["skills"]))
        if os.path.normcase(cand).startswith(os.path.normcase(os.path.normpath(root))) and os.path.isdir(cand):
            sroot = cand
    servers = {}
    for name in (".mcp.json", "mcp.json"):
        servers.update(mcp_of(_json(os.path.join(root, name))))
    for k in ("mcpServers", "mcp"):
        if isinstance(meta.get(k), dict):
            servers.update(mcp_of(meta[k]))
    hooks = None
    for rel in (os.path.join("hooks", "hooks.json"), "hooks.json"):
        hooks = _json(os.path.join(root, rel))
        if hooks is not None:
            break
    if hooks is None and isinstance(meta.get("hooks"), dict):
        hooks = {"hooks": meta["hooks"]}
    unsupported = []
    entry = meta.get("main") or meta.get("entry") or pkg.get("main") or pkg.get("module")
    deps = {}
    for k in ("dependencies", "peerDependencies"):
        if isinstance(pkg.get(k), dict):
            deps.update(pkg[k])
    if entry or "@deepseek-ai/cordis" in deps:
        unsupported.append({"what": "TypeScript 运行时插件" + ("（%s）" % entry if entry else ""),
                            "why": "它要在 DeepSeek Harness 自己的运行时（@deepseek-ai/cordis）里跑，Claude Code 引擎跑不了"})
    return sroot, servers, hooks, unsupported


# ---- downloading -----------------------------------------------------------------------------------------------------
def parse_github(url):
    """-> (owner, repo, ref or None, subpath or "") or None."""
    u = str(url or "").strip()
    m = GITHUB_RE.match(u) or (SHORT_RE.match(u) if "://" not in u and u.count("/") == 1 else None)
    if not m:
        return None
    g = m.groups() + (None, None)
    owner, repo, ref, sub = g[0], g[1], g[2], (g[3] or "")
    return owner, repo, (urllib.parse.unquote(ref) if ref else None), urllib.parse.unquote(sub).strip("/")


def default_fetch(url, timeout=60, limit=MAX_ZIP):
    rq = urllib.request.Request(url, headers={"User-Agent": "cc-free", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise SkillError("download_failed", "下载失败（GitHub 回答 %s）：仓库不存在、是私有的或分支名不对" % e.code, 502)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise SkillError("download_failed", "下载失败（%s）：连不上 GitHub" % type(getattr(e, "reason", e)).__name__, 502)
    if len(data) > limit:
        raise SkillError("too_big", "太大了（超过 %d MB），没有下载完" % (limit // 1048576), 413)
    return data


def extract(data, dest):
    """A GitHub zipball into dest, without its top folder. Refuses absolute paths, '..', too many or too large files."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SkillError("bad_zip", "下载的不是 zip 文件", 502)
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        raise SkillError("too_many", "文件太多（超过 %d 个）" % MAX_FILES, 413)
    if sum(i.file_size for i in infos) > MAX_TREE:
        raise SkillError("too_big", "解压后太大（超过 %d MB）" % (MAX_TREE // 1048576), 413)
    tops = {i.filename.replace("\\", "/").split("/", 1)[0] for i in z.infolist()}
    strip = len(tops) == 1 and all("/" in i.filename.replace("\\", "/") for i in infos)
    base = os.path.normcase(os.path.abspath(dest))
    for i in infos:
        name = i.filename.replace("\\", "/")
        if strip:
            name = name.split("/", 1)[1]
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or ".." in parts or ":" in parts[0] or name.startswith("/"):
            raise SkillError("bad_zip", "zip 里有不安全的路径：%s" % i.filename[:120], 400)
        if any(p in SKIP_DIRS for p in parts[:-1]) or secret_name(parts[-1]):
            continue
        out = os.path.abspath(os.path.join(dest, *parts))
        if not os.path.normcase(out).startswith(base + os.sep):
            raise SkillError("bad_zip", "zip 里有不安全的路径：%s" % i.filename[:120], 400)
        if (i.external_attr >> 16) & 0o170000 == 0o120000:           # a symlink entry: skipped
            continue
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with z.open(i) as src, open(out, "wb") as f:
            shutil.copyfileobj(src, f)


def copy_tree(src, dest):
    """A local folder into dest: no links or junctions, no .git / node_modules, no key-shaped files; size-limited."""
    total = count = 0
    for rel in _files(src):
        if secret_name(os.path.basename(rel)):
            continue
        p = os.path.join(src, rel)
        try:
            total += os.path.getsize(p)
        except OSError:
            continue
        count += 1
        if count > MAX_FILES or total > MAX_TREE:
            raise SkillError("too_big", "文件夹太大（最多 %d 个文件、%d MB）" % (MAX_FILES, MAX_TREE // 1048576), 413)
        out = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        shutil.copyfile(p, out)


def _is_link(path):
    try:
        return os.path.islink(path) or bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)   # reparse point
    except OSError:
        return False


class Library:
    def __init__(self, cfg, fetch=None):
        self.cfg = cfg
        self.fetch = fetch or default_fetch
        self.lock = threading.RLock()

    # ---- places
    def skills_dir(self):
        return os.path.join(self.cfg.config_home(), "skills")

    def off_dir(self):
        return self.cfg.gui_dir("skills-off")

    def plugins_dir(self):
        return self.cfg.gui_dir("plugins")

    def stage_dir(self, sid=""):
        return self.cfg.gui_dir("staging", sid) if sid else self.cfg.gui_dir("staging")

    def state_file(self):
        return self.cfg.gui_dir("library.json")

    def _state(self):
        doc = _json(self.state_file()) or {}
        doc.setdefault("skills", {})
        doc.setdefault("plugins", {})
        return doc

    def _save(self, doc):
        path = self.state_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    # ---- what is installed
    def view(self):
        with self.lock:
            st = self._state()
            skills = []
            for base, on in ((self.skills_dir(), True), (self.off_dir(), False)):
                for d in _skill_dirs(base):
                    info = skill_info(d)
                    name = os.path.basename(d)
                    meta = st["skills"].get(name) or {}
                    skills.append(dict(info, name=name, enabled=on, source=meta.get("source"), installed=meta.get("installed"),
                                       plugin=meta.get("plugin")))
            plugins = []
            for name, meta in sorted(st["plugins"].items()):
                root = os.path.join(self.plugins_dir(), name)
                if not os.path.isdir(root):
                    continue
                info = plugin_info(root)
                plugins.append(dict(info, name=name, enabled=bool(meta.get("enabled")), allow_hooks=bool(meta.get("hooks")),
                                    allow_mcp=bool(meta.get("mcp")), source=meta.get("source"), kind=meta.get("kind") or "plugin",
                                    installed=meta.get("installed"), unsupported=meta.get("unsupported") or []))
        return {"skills": sorted(skills, key=lambda s: s["name"]), "plugins": plugins}

    def plugin_dirs(self):
        """For Session._argv: one --plugin-dir per plugin that is on."""
        with self.lock:
            st = self._state()
            return [os.path.join(self.plugins_dir(), n) for n, m in sorted(st["plugins"].items())
                    if m.get("enabled") and os.path.isfile(os.path.join(self.plugins_dir(), n, ".claude-plugin", "plugin.json"))]

    def mcp_servers(self):
        """{"plugin-<plugin>-<server>": config} of the plugins that are on and whose servers you allowed. ${CLAUDE_PLUGIN_ROOT}
        becomes the plugin folder (the engine does that for servers it starts itself)."""
        out = {}
        with self.lock:
            st = self._state()
            for n, m in sorted(st["plugins"].items()):
                if not (m.get("enabled") and m.get("mcp")):
                    continue
                root = os.path.join(self.plugins_dir(), n)
                man = _json(os.path.join(root, ".claude-plugin", "plugin.json")) or {}
                for s, c in _plugin_mcp(root, man).items():
                    c = json.loads(json.dumps(c).replace("${CLAUDE_PLUGIN_ROOT}", root.replace("\\", "\\\\")))
                    c.setdefault("type", "stdio" if c.get("command") else "http")
                    if c["type"] == "stdio":
                        c.setdefault("env", {})
                        c["env"].setdefault("CLAUDE_PLUGIN_ROOT", root)
                    out[re.sub(r"[^a-z0-9_-]+", "-", ("plugin-%s-%s" % (n, s)).lower())[:60]] = c
        return out

    # ---- step 1: look at it
    def _prune_stages(self):
        base = self.stage_dir()
        try:
            for n in os.listdir(base):
                p = os.path.join(base, n)
                if STAGE_RE.match(n) and time.time() - os.path.getmtime(p) > STAGE_TTL:
                    shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass

    def inspect(self, source):
        source = source if isinstance(source, dict) else {}
        self._prune_stages()
        sid = secrets.token_hex(8)
        stage = self.stage_dir(sid)
        src = os.path.join(stage, "src")
        os.makedirs(src, exist_ok=True)
        try:
            if source.get("url"):
                gh = parse_github(source["url"])
                if not gh:
                    raise SkillError("bad_url", "只认 GitHub 地址，比如 https://github.com/owner/repo 或 owner/repo")
                owner, repo, ref, sub = gh
                url = "https://api.github.com/repos/%s/%s/zipball%s" % (owner, repo, "/" + urllib.parse.quote(ref) if ref else "")
                extract(self.fetch(url), src)
                origin = "https://github.com/%s/%s%s" % (owner, repo, ("/tree/%s/%s" % (ref or "HEAD", sub)).rstrip("/") if (ref or sub) else "")
                root = os.path.join(src, *sub.split("/")) if sub else src
            elif source.get("path"):
                p = os.path.abspath(str(source["path"]))
                if not os.path.isdir(p) or _is_link(p):
                    raise SkillError("no_folder", "找不到这个文件夹：%s" % p, 404)
                copy_tree(p, src)
                origin, root = p, src
            else:
                raise SkillError("no_source", "给一个 GitHub 地址或本地文件夹")
            if not os.path.isdir(root):
                raise SkillError("no_folder", "仓库里没有这个子目录", 404)
            rep = self._report(root)
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        rep.update(stage=sid, source=origin)
        with open(os.path.join(stage, "report.json"), "w", encoding="utf-8") as f:
            json.dump(dict(rep, root=os.path.relpath(root, src)), f, ensure_ascii=False)
        return rep

    def _report(self, root):
        if os.path.isfile(os.path.join(root, ".claude-plugin", "marketplace.json")):
            mk = _json(os.path.join(root, ".claude-plugin", "marketplace.json")) or {}
            items = []
            proot = str((mk.get("metadata") or {}).get("pluginRoot") or "")
            for e in mk.get("plugins") or []:
                if not isinstance(e, dict) or not e.get("name"):
                    continue
                it = {"name": slug(e["name"]), "description": str(e.get("description") or "")[:400]}
                s = e.get("source")
                if isinstance(s, str):
                    rel = s if s.startswith((".", "/")) or not proot else proot.rstrip("/") + "/" + s
                    p = os.path.normpath(os.path.join(root, rel.lstrip("/")))
                    if os.path.normcase(p).startswith(os.path.normcase(os.path.normpath(root))) and os.path.isdir(p):
                        it.update(path=os.path.relpath(p, root).replace("\\", "/"), plugin=self._plugin_like(p))
                    else:
                        it["problem"] = "这个插件的目录不在仓库里"
                elif isinstance(s, dict) and s.get("source") == "github" and s.get("repo"):
                    it["url"] = "https://github.com/%s%s" % (s["repo"], "/tree/" + s["ref"] if s.get("ref") else "")
                elif isinstance(s, dict) and s.get("source") in ("url", "git") and parse_github(s.get("url")):
                    it["url"] = s["url"]
                else:
                    it["problem"] = "这种来源不支持（只认仓库里的目录和 GitHub 仓库）"
                items.append(it)
            return {"kind": "marketplace", "name": slug(mk.get("name") or "marketplace"), "description":
                    str((mk.get("metadata") or {}).get("description") or mk.get("description") or "")[:600], "plugins": items}
        if os.path.isfile(os.path.join(root, ".claude-plugin", "plugin.json")):
            return dict(plugin_info(root), kind="plugin")
        pkg = dsh_package(root)
        if pkg is not None:
            return dict(self._dsh_view(root, pkg), kind="dsh")
        if os.path.isfile(os.path.join(root, "SKILL.md")):
            return {"kind": "skill", "name": skill_info(root)["name"], "skills": [skill_info(root)]}
        found = _skill_dirs(os.path.join(root, "skills")) or _skill_dirs(root)
        if found:
            return {"kind": "skills", "name": slug(os.path.basename(root), "skills"), "skills": [skill_info(d) for d in found]}
        raise SkillError("nothing", "这里没有技能（SKILL.md）、插件（.claude-plugin）或 DSH 插件（package.json）", 422)

    def _plugin_like(self, p):
        if os.path.isfile(os.path.join(p, ".claude-plugin", "plugin.json")):
            return dict(plugin_info(p), kind="plugin")
        pkg = dsh_package(p)
        if pkg is not None:
            return dict(self._dsh_view(p, pkg), kind="dsh")
        info = plugin_info(p)                   # a plugin folder without a manifest (strict: false in the marketplace)
        return dict(info, kind="plugin")

    def _dsh_view(self, root, pkg):
        sroot, servers, hooks, unsupported = _dsh_parts(root, pkg)
        return {"name": slug(pkg.get("name") or os.path.basename(root)), "version": str(pkg.get("version") or "")[:40],
                "description": str(pkg.get("description") or "")[:600], "skills": [skill_info(d) for d in _skill_dirs(sroot)],
                "commands": _md_names(os.path.join(root, "commands")), "agents": _md_names(os.path.join(root, "agents")),
                "hooks": hooks_of(hooks), "mcp": mcp_view(servers), "unsupported": unsupported}

    # ---- step 2: install
    def _stage(self, sid):
        if not STAGE_RE.match(str(sid or "")):
            raise SkillError("no_stage", "先查看再安装")
        stage = self.stage_dir(sid)
        rep = _json(os.path.join(stage, "report.json"))
        if rep is None:
            raise SkillError("no_stage", "查看的结果过期了，请重新查看", 410)
        return stage, rep, os.path.normpath(os.path.join(stage, "src", rep.get("root") or "."))

    def install(self, stage, pick=None, hooks=False, mcp=False, replace=False):
        """-> {"installed": [{"kind", "name"}], "skipped": [...]}. pick: skill names (kinds skill / skills) or the plugin
        name (marketplace). hooks / mcp: you allowed the plugin's hooks / MCP servers to run."""
        with self.lock:
            sdir, rep, root = self._stage(stage)
            kind = rep.get("kind")
            out = self._install(rep, root, kind, pick, hooks, mcp, replace)
            if kind != "marketplace":                    # a marketplace stays, for its next plugin (pruned after an hour)
                shutil.rmtree(sdir, ignore_errors=True)
            return out

    def _install(self, rep, root, kind, pick, hooks, mcp, replace):
        if kind in ("skill", "skills"):
            dirs = [root] if kind == "skill" else (_skill_dirs(os.path.join(root, "skills")) or _skill_dirs(root))
            want = set(pick) if isinstance(pick, list) and pick else None
            done = []
            for d in dirs:
                info = skill_info(d)
                if want is None or info["name"] in want:
                    done.append(self._put_skill(d, info["name"], rep.get("source"), replace))
            if not done:
                raise SkillError("nothing_picked", "没有选中技能")
            return {"installed": [{"kind": "skill", "name": n} for n in done]}
        if kind == "marketplace":
            item = next((i for i in rep.get("plugins") or [] if i.get("name") == pick), None)
            if not item:
                raise SkillError("nothing_picked", "在这个插件市场里选一个插件")
            if item.get("url"):
                raise SkillError("remote_plugin", "这个插件在另一个仓库，先查看 %s" % item["url"], 409)
            if not item.get("path"):
                raise SkillError("bad_plugin", item.get("problem") or "这个插件装不了")
            p = os.path.normpath(os.path.join(root, item["path"]))
            sub = item.get("plugin") or {}
            name = self._put_plugin(p, sub.get("kind") or "plugin", item["name"], rep.get("source") + " → " + item["name"],
                                    hooks, mcp, replace)
            return {"installed": [{"kind": "plugin", "name": name}]}
        if kind in ("plugin", "dsh"):
            return {"installed": [{"kind": "plugin", "name": self._put_plugin(root, kind, rep.get("name"), rep.get("source"),
                                                                             hooks, mcp, replace)}]}
        raise SkillError("bad_stage", "看不懂这次查看的结果，请重新查看")

    def _put_skill(self, src, name, source, replace):
        if not NAME_RE.match(name):
            raise SkillError("bad_name", "技能名不对：%s" % name)
        dest, off = os.path.join(self.skills_dir(), name), os.path.join(self.off_dir(), name)
        for d in (dest, off):
            if os.path.exists(d):
                if not replace:
                    raise SkillError("exists", "已经有一个叫 %s 的技能了" % name, 409)
                self._trash(d, "skill-" + name)
        os.makedirs(self.skills_dir(), exist_ok=True)
        shutil.copytree(src, dest)
        st = self._state()
        st["skills"][name] = {"source": source, "installed": int(time.time())}
        self._save(st)
        return name

    def _put_plugin(self, src, kind, name, source, hooks, mcp, replace):
        name = slug(name)
        dest = os.path.join(self.plugins_dir(), name)
        st = self._state()
        if os.path.exists(dest):
            if not replace:
                raise SkillError("exists", "已经有一个叫 %s 的插件了" % name, 409)
            self._trash(dest, "plugin-" + name)
        os.makedirs(self.plugins_dir(), exist_ok=True)
        unsupported = []
        if kind == "dsh":
            unsupported = self._from_dsh(src, dest, name)
        else:
            shutil.copytree(src, dest)
            manp = os.path.join(dest, ".claude-plugin", "plugin.json")
            if not os.path.isfile(manp):
                os.makedirs(os.path.dirname(manp), exist_ok=True)
                with open(manp, "w", encoding="utf-8") as f:
                    json.dump({"name": name}, f)
        self._set_hooks(dest, bool(hooks))
        st["plugins"][name] = {"enabled": True, "hooks": bool(hooks), "mcp": bool(mcp), "source": source, "kind": kind,
                               "installed": int(time.time()), "unsupported": unsupported}
        self._save(st)
        return name

    def _from_dsh(self, src, dest, name):
        """A DSH plugin -> a Claude Code plugin folder: the whole tree (hooks may call its scripts), a plugin.json, the skills
        under skills\\, the MCP servers in .mcp.json, the hooks in hooks\\hooks.json."""
        pkg = dsh_package(src) or {}
        sroot, servers, hooks, unsupported = _dsh_parts(src, pkg)
        shutil.copytree(src, dest)
        if os.path.normcase(os.path.normpath(sroot)) != os.path.normcase(os.path.join(os.path.normpath(src), "skills")) \
                and os.path.isdir(sroot):
            shutil.copytree(sroot, os.path.join(dest, "skills"), dirs_exist_ok=True)
        os.makedirs(os.path.join(dest, ".claude-plugin"), exist_ok=True)
        with open(os.path.join(dest, ".claude-plugin", "plugin.json"), "w", encoding="utf-8") as f:
            json.dump({"name": name, "version": str(pkg.get("version") or "0.0.0"),
                       "description": str(pkg.get("description") or "")[:600] + "（从 DeepSeek Harness 插件导入）"}, f, ensure_ascii=False)
        with open(os.path.join(dest, ".mcp.json"), "w", encoding="utf-8") as f:
            json.dump({"mcpServers": servers}, f, ensure_ascii=False, indent=1)
        if hooks is not None:
            os.makedirs(os.path.join(dest, "hooks"), exist_ok=True)
            with open(os.path.join(dest, "hooks", "hooks.json"), "w", encoding="utf-8") as f:
                json.dump(hooks if "hooks" in hooks else {"hooks": hooks}, f, ensure_ascii=False, indent=1)
        top = os.path.join(dest, "hooks.json")
        if os.path.isfile(top):
            os.remove(top)
        return unsupported

    def _set_hooks(self, root, on):
        hd = os.path.join(root, "hooks")
        live, off = os.path.join(hd, "hooks.json"), os.path.join(hd, HOOKS_OFF)
        manp = os.path.join(root, ".claude-plugin", "plugin.json")
        stash = os.path.join(root, ".claude-plugin", MANIFEST_OFF)
        man = _json(manp) or {}
        kept = _json(stash) or {}
        if on:
            if os.path.isfile(off) and not os.path.exists(live):
                os.replace(off, live)
            if "hooks" in kept:
                man["hooks"] = kept.pop("hooks")
        else:
            if os.path.isfile(live):
                os.replace(live, off)
            if "hooks" in man:
                kept["hooks"] = man.pop("hooks")
        with open(manp, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=1)
        if kept:
            with open(stash, "w", encoding="utf-8") as f:
                json.dump(kept, f, ensure_ascii=False, indent=1)
        elif os.path.exists(stash):
            os.remove(stash)

    # ---- switching and removing
    def set_skill(self, name, enabled):
        with self.lock:
            if not NAME_RE.match(str(name or "")):
                raise SkillError("bad_name", "技能名不对")
            on, off = os.path.join(self.skills_dir(), name), os.path.join(self.off_dir(), name)
            src, dst = (off, on) if enabled else (on, off)
            if os.path.isdir(dst) and not os.path.isdir(src):
                return {"name": name, "enabled": bool(enabled)}
            if not os.path.isdir(src):
                raise SkillError("not_found", "没有这个技能：%s" % name, 404)
            if os.path.exists(dst):
                raise SkillError("exists", "开着的和关着的里都有 %s，先删掉一个" % name, 409)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            return {"name": name, "enabled": bool(enabled)}

    def remove_skill(self, name):
        with self.lock:
            if not NAME_RE.match(str(name or "")):
                raise SkillError("bad_name", "技能名不对")
            gone = False
            for d in (os.path.join(self.skills_dir(), name), os.path.join(self.off_dir(), name)):
                if os.path.isdir(d):
                    self._trash(d, "skill-" + name)
                    gone = True
            if not gone:
                raise SkillError("not_found", "没有这个技能：%s" % name, 404)
            st = self._state()
            st["skills"].pop(name, None)
            self._save(st)
            return {"removed": name}

    def set_plugin(self, name, enabled=None, hooks=None, mcp=None):
        with self.lock:
            st = self._state()
            m = st["plugins"].get(str(name or ""))
            root = os.path.join(self.plugins_dir(), str(name or ""))
            if m is None or not NAME_RE.match(str(name)) or not os.path.isdir(root):
                raise SkillError("not_found", "没有这个插件：%s" % name, 404)
            if enabled is not None:
                m["enabled"] = bool(enabled)
            if hooks is not None:
                m["hooks"] = bool(hooks)
                self._set_hooks(root, bool(hooks))
            if mcp is not None:
                m["mcp"] = bool(mcp)
            self._save(st)
            return {"name": name, "enabled": m["enabled"], "allow_hooks": m["hooks"], "allow_mcp": m["mcp"]}

    def remove_plugin(self, name):
        with self.lock:
            st = self._state()
            if str(name or "") not in st["plugins"] or not NAME_RE.match(str(name)):
                raise SkillError("not_found", "没有这个插件：%s" % name, 404)
            root = os.path.join(self.plugins_dir(), name)
            if os.path.isdir(root):
                self._trash(root, "plugin-" + name)
            st["plugins"].pop(name, None)
            self._save(st)
            return {"removed": name}

    def _trash(self, path, label):
        """Removed things go to <gui>\\trash, not away for good (housekeeping can empty it)."""
        d = self.cfg.gui_dir("trash")
        os.makedirs(d, exist_ok=True)
        os.replace(path, os.path.join(d, "%s-%d-%s" % (label, int(time.time()), secrets.token_hex(3))))
