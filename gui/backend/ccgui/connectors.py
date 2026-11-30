"""connectors.py - G8: MCP connectors (first: GitHub's own remote MCP server) for the engine.

What lives where (nothing here ever reaches the engine's config, command line, environment or logs):
  <config dir>\\gui\\connectors.json     the options per connector: read only or read / write, toolsets, on for new chats
  <config dir>\\keys\\<id>.token         the token, typed into Settings (write-only: never shown again, never read back)
The engine gets, per conversation, an --mcp-config file with only the URL and a headersHelper command: cc-free's own
gui\\backend\\token_header.py, which the engine runs on every connection and which prints the Authorization header
(PROTOCOL.md 20). Started with --strict-mcp-config, so a project's .mcp.json and the user's own Claude MCP settings are
never read."""
import json
import os
import shutil
import re
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_HEADER = os.path.normpath(os.path.join(HERE, "..", "token_header.py"))
MAC_HELPER = os.path.normpath(os.path.join(HERE, "..", "..", "computer", "mac", "build.noindex", "cc-free Computer.app",
                                           "Contents", "MacOS", "ccfree-computer"))


MAC_NOTES = [
    "让助手看屏幕、用鼠标和键盘操作别的应用（cc-free 自己的小助手「cc-free 电脑操控」，只在本机运行）。在输入框的「+」里按对话打开，每次打开都会先问你。",
    "第一次用要在 系统设置 → 隐私与安全性 里，给「cc-free 电脑操控」打开「辅助功能」和「屏幕与系统录音」（屏幕录制）：一次只弹一项，开好一项再弹下一项；权限只给这个助手，不给终端或 Python。",
    "看得更准：助手直接读窗口里的按钮、输入框和文字（无障碍接口），能不动鼠标就按下按钮、填好输入框；屏幕上的字在本机识别。",
    "安全：截图里只有你授权过的应用（其它应用根本不进图）；终端、钥匙串访问、密码、系统设置、活动监视器、脚本编辑器、自动操作、快捷指令和 cc-free 自己的窗口永远不能授权；密码框里不会打字。「自动」模式下截图和授权过的操作直接执行，「手动」模式每一步都问。",
    "停止：菜单栏出现「● cc-free」、屏幕顶部有红条时就在操控中。按 ⌃⌥Q、点菜单栏里的「停止电脑操控」，或把鼠标推到屏幕左上角，会立刻停下并在这个对话里关掉电脑操控。",
    "截图会发给看图模型（设置 → 模型），所以操控期间别在已授权的应用里留敏感内容。",
]

def mac_helper_built():
    return os.path.isfile(MAC_HELPER)

STOP_MARK = "[cc-free:computer-stopped]"        # computer_mcp.py says so in every answer once the user stopped it
COMPUTER_MCP = os.path.normpath(os.path.join(HERE, "..", "..", "computer", "computer_mcp.py"))   # G9

# GitHub's toolsets (github/github-mcp-server): id -> label shown in Settings
GITHUB_TOOLSETS = [
    ("context", "当前账号（建议保留）"), ("repos", "仓库和文件"), ("issues", "Issue"), ("pull_requests", "Pull Request"),
    ("actions", "Actions（CI）"), ("users", "用户"), ("notifications", "通知"), ("gists", "Gist"),
    ("discussions", "讨论"), ("code_security", "代码扫描"),
]
CATALOG = {
    "github": {
        "name": "GitHub",
        "url": "https://api.githubcopilot.com/mcp/",
        "readonly_url": "https://api.githubcopilot.com/mcp/readonly",
        "toolsets": GITHUB_TOOLSETS,
        "default_toolsets": ["context", "repos", "issues", "pull_requests"],
        "token_url": "https://github.com/settings/personal-access-tokens/new",
    },
    # G9: cc-free's own computer-control server (gui\computer\computer_mcp.py), started by the engine over stdio. No token,
    # never on by default: a conversation switches it on (the page asks first) and it is off again for new ones.
    "computer": {"name": "电脑操控", "local": True},
}
MODES = ("readonly", "readwrite")
TOKEN_RE = re.compile(r"^[\x21-\x7e]{20,255}$")
READ_PREFIXES = ("get_", "list_", "search_", "read_", "download_")


class ConnectorError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def helper_python(exe=None):
    """The Python that runs token_header.py: pythonw.exe next to this one when there is one (no console window pops
    up when the engine runs it), else this one."""
    exe = exe or sys.executable
    d, b = os.path.split(exe)
    if b.lower() == "python.exe" and os.path.isfile(os.path.join(d, "pythonw.exe")):
        return os.path.join(d, "pythonw.exe")
    return exe


def is_local(cid):
    return bool((CATALOG.get(cid) or {}).get("local"))


class Connectors:
    def __init__(self, path, keys_dir, urls=None, python=None, computer_args=None):
        """urls: {id: base url} - tests point a connector at a local fake server.
        computer_args: extra arguments for computer_mcp.py (tests: a fake desktop, no red bar)."""
        self.path, self.keys_dir, self.urls, self.python = path, keys_dir, dict(urls or {}), python
        self.computer_args = list(computer_args or [])

    # ---- storage ---------------------------------------------------------------------------------------------------------
    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                doc = json.load(f)
            return doc if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, doc):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".connectors-", suffix=".tmp", dir=os.path.dirname(self.path))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def options(self, cid):
        cat = self._cat(cid)
        if cat.get("local"):
            return {"mode": "local", "toolsets": [], "default_on": False}
        o = self.load().get(cid) or {}
        mode = o.get("mode") if o.get("mode") in MODES else "readonly"
        known = [t for t, _ in cat["toolsets"]]
        sets = [t for t in (o.get("toolsets") or cat["default_toolsets"]) if t in known] or list(cat["default_toolsets"])
        return {"mode": mode, "toolsets": sets, "default_on": o.get("default_on", True) is not False}

    def _cat(self, cid):
        if cid not in CATALOG:
            raise ConnectorError("no_such_connector", "没有这个连接器：%s" % cid, 404)
        return CATALOG[cid]

    def token_path(self, cid):
        self._cat(cid)
        return os.path.join(self.keys_dir, "%s.token" % cid)

    def has_token(self, cid):
        if is_local(cid):
            return False
        try:
            return os.path.getsize(self.token_path(cid)) > 0
        except OSError:
            return False

    # ---- what Settings changes ------------------------------------------------------------------------------------------
    def set_token(self, cid, token):
        """Write-only. None / "" removes it. Returns nothing about the token itself."""
        if is_local(cid):
            raise ConnectorError("no_token", "这个连接器不用令牌")
        p = self.token_path(cid)
        if token is None or (isinstance(token, str) and not token.strip()):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
            return
        if not isinstance(token, str):
            raise ConnectorError("bad_token", "令牌格式不对")
        t = token.strip()
        if t.lower().startswith("bearer "):
            t = t[7:].strip()
        if not TOKEN_RE.match(t):
            raise ConnectorError("bad_token", "令牌格式不对：应该是一串不含空格的字符（GitHub 的细粒度令牌以 github_pat_ 开头）")
        os.makedirs(self.keys_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tok-", suffix=".tmp", dir=self.keys_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(t)
        os.replace(tmp, p)

    def set_options(self, cid, mode=None, toolsets=None, default_on=None):
        cat = self._cat(cid)
        if cat.get("local"):
            raise ConnectorError("no_options", "这个连接器没有可改的设置")
        doc = self.load()
        o = dict(doc.get(cid) or {})
        if mode is not None:
            if mode not in MODES:
                raise ConnectorError("bad_mode", "模式只能是只读或读写")
            o["mode"] = mode
        if toolsets is not None:
            known = [t for t, _ in cat["toolsets"]]
            if not isinstance(toolsets, list) or not toolsets or any(t not in known for t in toolsets):
                raise ConnectorError("bad_toolsets", "至少选一组工具")
            o["toolsets"] = [t for t in known if t in toolsets]
        if default_on is not None:
            o["default_on"] = bool(default_on)
        doc[cid] = o
        self.save(doc)

    def available(self, cid):
        """A local connector this machine can run (computer control: Windows; macOS with its helper app built or
        buildable here - the Xcode command line tools' swiftc - and the server file is there)."""
        if cid != "computer" or not os.path.isfile(COMPUTER_MCP):
            return False
        if sys.platform == "win32":
            return True
        return sys.platform == "darwin" and (mac_helper_built() or bool(shutil.which("swiftc")))

    @staticmethod
    def unavailable_why(cid):
        """Why a local connector can not run here (shown in the menu and in Settings), or None."""
        if cid == "computer" and sys.platform == "darwin":
            return "这台 Mac 缺少编译工具（先在终端运行 xcode-select --install）"
        if cid == "computer" and sys.platform != "win32":
            return "这个系统暂不支持（电脑操控有 Windows 和 macOS 版）"
        return None

    def mac_dir(self):
        """macOS: cc-free's own folder for the computer-control helper's private socket (next to the keys folder)."""
        return os.path.join(os.path.dirname(self.keys_dir), "gui", "computer")

    def view(self):
        out = []
        for cid, cat in CATALOG.items():
            if cat.get("local"):
                ok = self.available(cid)
                row = {"id": cid, "name": cat["name"], "local": True, "has_token": False, "ready": ok,
                       "why": None if ok else self.unavailable_why(cid)}
                if cid == "computer" and sys.platform == "darwin":
                    row["stop"] = "⌃⌥Q 或菜单栏「停止」"
                    row["notes"] = MAC_NOTES
                out.append(dict(row, **{
                            "mode": "local", "toolsets": [], "default_on": False, "all_toolsets": [], "host": None}))
                continue
            o = self.options(cid)
            out.append({"id": cid, "name": cat["name"], "has_token": self.has_token(cid), "mode": o["mode"],
                        "toolsets": o["toolsets"], "default_on": o["default_on"],
                        "all_toolsets": [{"id": t, "label": l} for t, l in cat["toolsets"]],
                        "token_url": cat["token_url"], "host": _host(self.url(cid, o["mode"]))})
        return out

    def ready(self):
        """Connectors a conversation can switch on: the ones with a token, and the local ones this machine can run."""
        return [c for c in CATALOG if (self.available(c) if is_local(c) else self.has_token(c))]

    def defaults(self):
        return [c for c in self.ready() if not is_local(c) and self.options(c)["default_on"]]

    # ---- what the engine gets -------------------------------------------------------------------------------------------
    def url(self, cid, mode):
        base = self.urls.get(cid)
        if base:
            return base.rstrip("/") + ("/readonly" if mode == "readonly" else "")
        cat = self._cat(cid)
        return cat["readonly_url"] if mode == "readonly" else cat["url"]

    def helper_command(self, cid):
        o = self.options(cid)
        return '"%s" -I "%s" --keys-dir "%s" --id %s --toolsets %s' % (
            helper_python(self.python), TOKEN_HEADER, self.keys_dir, cid, ",".join(o["toolsets"]))

    def server_config(self, cid):
        if cid == "computer":
            mac = ["--mac-dir", self.mac_dir()] if sys.platform == "darwin" else []
            return {"type": "stdio", "command": helper_python(self.python),
                    "args": ["-I", "-X", "utf8", COMPUTER_MCP] + mac + self.computer_args}
        o = self.options(cid)
        return {"type": "http", "url": self.url(cid, o["mode"]), "headersHelper": self.helper_command(cid)}

    def mcp_servers(self, ids):
        ready = self.ready()
        return {c: self.server_config(c) for c in ids if c in CATALOG and c in ready}

    def tool_info(self, ids):
        """For the permission policy: {server id: {"name", "readonly"[, "computer"]}} of the connectors a conversation has on."""
        out = {}
        for c in ids:
            if c == "computer":
                out[c] = {"name": "电脑", "readonly": False, "computer": True}
            elif c in CATALOG:
                out[c] = {"name": CATALOG[c]["name"], "readonly": self.options(c)["mode"] == "readonly"}
        return out

    # ---- 测试连接 (free: initialize + tools/list, and get_me when the token can see it) ------------------------------------
    def test(self, cid, timeout=20):
        if is_local(cid):
            return {"ok": self.available(cid), "local": True,
                    **({} if self.available(cid) else {"error": "这台电脑上用不了（只支持 Windows）"})}
        if not self.has_token(cid):
            return {"ok": False, "has_token": False, "error": "还没填令牌"}
        o = self.options(cid)
        with open(self.token_path(cid), encoding="utf-8") as f:
            token = f.read().strip()
        url = self.url(cid, o["mode"])
        headers = {"authorization": "Bearer " + token, "x-mcp-toolsets": ",".join(o["toolsets"]),
                   "content-type": "application/json", "accept": "application/json, text/event-stream"}
        out = {"ok": False, "has_token": True, "mode": o["mode"]}
        try:
            init, sid = _rpc(url, headers, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "cc-free", "version": "1"}}}, timeout)
            if sid:
                headers["mcp-session-id"] = sid
            _rpc(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout)
            tl, _ = _rpc(url, headers, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, timeout)
            tools = [t.get("name") for t in ((tl or {}).get("result") or {}).get("tools") or []]
            out.update(ok=True, status=200, tools=len(tools), server=((init or {}).get("result") or {}).get("serverInfo", {}).get("name"))
            if "get_me" in tools:
                me, _ = _rpc(url, headers, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                            "params": {"name": "get_me", "arguments": {}}}, timeout)
                out["login"] = _login(me)
        except urllib.error.HTTPError as e:
            out.update(status=e.code, error="令牌无效或没有权限" if e.code in (401, 403) else "服务器回答 %d" % e.code)
        except Exception as e:                        # network down, TLS, bad answer: say what kind, never the token
            out.update(error="连不上（%s）" % type(e).__name__)
        return out


def _host(url):
    m = re.match(r"^[a-z]+://([^/:]+)", url or "")
    return m.group(1) if m else None


def _rpc(url, headers, msg, timeout):
    req = urllib.request.Request(url, data=json.dumps(msg).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        sid = r.headers.get("mcp-session-id")
        body = r.read().decode("utf-8", "replace")
        ctype = r.headers.get("content-type") or ""
    if not body.strip():
        return None, sid
    if "text/event-stream" in ctype:                 # streamable HTTP may answer as a one-event stream
        for line in body.splitlines():
            if line.startswith("data:"):
                try:
                    return json.loads(line[5:].strip()), sid
                except ValueError:
                    continue
        return None, sid
    return json.loads(body), sid


def _login(res):
    try:
        for c in (res.get("result") or {}).get("content") or []:
            if c.get("type") == "text":
                d = json.loads(c["text"])
                return d.get("login") or (d.get("user") or {}).get("login")
    except (ValueError, AttributeError, TypeError):
        pass
    return None


READ_SUFFIXES = ("_read", "_get", "_list", "_search")
COMPUTER_LABELS = {"screenshot": "截图", "zoom": "放大查看", "list_windows": "列出窗口", "request_access": "申请操控应用",
                   "open_application": "打开应用", "click": "点击", "move": "移动鼠标", "drag": "拖动", "scroll": "滚动",
                   "type": "输入文字", "key": "按键", "wait": "等待"}


def tool_kind(server_info, tool):
    """'read' or 'write' for one connector tool (the policy asks for every 'write' whatever the mode). Unknown names
    count as writes: asking once too often is better than changing something on GitHub without asking."""
    if server_info.get("readonly"):
        return "read"                                # the read-only endpoint has no write tools at all
    t = (tool or "").lower()
    return "read" if t.startswith(READ_PREFIXES) or t.endswith(READ_SUFFIXES) else "write"


_VERBS = {"get": "查看", "list": "列出", "search": "搜索", "read": "查看", "download": "下载", "create": "新建",
          "update": "修改", "delete": "删除", "merge": "合并", "add": "添加", "push": "推送", "remove": "移除",
          "assign": "指派", "request": "请求", "submit": "提交", "fork": "fork", "close": "关闭", "reopen": "重新打开",
          "run": "运行", "rerun": "重新运行", "cancel": "取消", "dismiss": "忽略", "mark": "标记", "star": "加星",
          "unstar": "取消加星", "write": "修改", "create_or_update": "新建或修改", "manage": "管理", "trigger": "触发"}
_NOUNS = {"me": "我的账号", "issue": "issue", "issues": "issue", "pull_request": "PR", "pull_requests": "PR",
          "pull_request_review": "PR 评审", "repository": "仓库", "repositories": "仓库", "repo": "仓库",
          "file_contents": "文件", "file": "文件", "files": "文件", "commit": "提交",
          "commits": "提交", "branch": "分支", "branches": "分支", "tag": "标签", "tags": "标签", "comment": "评论",
          "issue_comment": "issue 评论", "comments": "评论", "code": "代码", "users": "用户", "user": "用户",
          "notifications": "通知", "gist": "Gist", "gists": "Gist", "label": "标签", "labels": "标签",
          "workflow": "工作流", "workflows": "工作流", "workflow_run": "工作流运行", "workflow_runs": "工作流运行",
          "job_logs": "任务日志", "releases": "发布", "release": "发布", "discussions": "讨论", "discussion": "讨论",
          "sub_issue": "子 issue", "teams": "团队", "orgs": "组织", "actions": "Actions"}


def tool_label(tool):
    """A short Chinese name for a connector tool: 'search_issues' -> '搜索 issue', 'issue_read' -> '查看 issue'."""
    t = (tool or "").lower()
    if not t:
        return "工具"
    for suf in READ_SUFFIXES + ("_write",):
        if t.endswith(suf) and len(t) > len(suf):                 # issue_read, pull_request_read, label_write
            noun, verb = t[:-len(suf)], suf[1:]
            return _join(_VERBS.get(verb, verb), _NOUNS.get(noun, noun.replace("_", " ")))
    verb, _, noun = t.partition("_")
    if verb == "create" and noun.startswith("or_update_"):
        verb, noun = "create_or_update", noun[10:]
    if verb in _VERBS and noun:
        return _join(_VERBS[verb], _NOUNS.get(noun, noun.replace("_", " ")))
    return t.replace("_", " ")


def _join(verb, noun):
    """'搜索 issue' but '查看我的账号': a space only next to a Latin word."""
    return verb + (" " if (noun[:1].isascii() or verb[-1:].isascii()) else "") + noun
