"""One GUI session = one engine process (restarted with --resume when needed) + its display-event log.

G5 adds, on top of the G1-G4 session:
- the five GUI modes (config.MODES). 自动 and 跳过权限确认 are answered here by the policy layer (policy.py) while the
  engine stays in its own manual mode; key files are refused in every mode (engine deny rules via --settings, plus
  policy level 'secret').
- "总是允许": the engine's own session rules (updatedPermissions, destination session), remembered in rules.py and given
  back to every later launch through --settings.
- queued messages: every message carries a uuid; queued ones can be withdrawn or sent now; stop cancels the queue and
  hands the texts back (PROTOCOL.md 16).
- reliability: every action is idempotent (a retried request changes nothing); commands that delete or overwrite
  project files are backed up first and can be undone (backup.py); a turn that keeps failing or keeps asking for what
  was refused is stopped instead of retried forever (guard.py); a crashed engine is reconnected a bounded number of
  times, then the session shows an error with a reconnect button.
Permission questions are judged on a worker thread, never on the engine's reader thread.

G6 (PROTOCOL.md section 18): versions of the conversation. Edit / retry / switch version / 回到这里 = stop the (idle) engine,
append the engine's own explicit checkpoint to the transcript, resume, and (edit / retry) send the new message; the files are
put back first if asked (rewind_files, while the message is still on the loaded branch). The page is told with a 'rebase'
event: it shows the branch up to that point again (GET /api/sessions/<id>/view), then the events after it. A fork is a new
session started with --fork-session; until its first message the engine has not written it, so its restarts fork again."""
import collections
import json
import ntpath
import os
import queue
import re
import tempfile
import threading
import time
import uuid

from . import policy
from .compat import note_unknown
from .connectors import STOP_MARK
from .backup import TooBig
from .config import BACKEND_MODES, ENGINE_FLAGS, ENGINE_MODE, LAUNCH_MODE, MODES, TASK_TOOLS
from .engine import EngineGone, EngineProcess
from .guard import LoopGuard
from .hooks import HookHub
from . import recall, selftools
from .experience import CORRECTION
from .memory import user_dir
from .profiles import EFFORTS, THINK_OFF
from .sidebar import MIN_WINDOW
from . import preview
from .history import MISSING, HistoryError, one_line
from .filevault import prompts_on
from .rules import RuleError, rule_string, valid_rule
from .translate import EDIT_TOOLS, Translator

MAX_MESSAGE = 200000
# G7: pictures pasted / dropped into the box (the browser shrinks them first). The gateway hands a turn with new pictures to
# the vision model; the engine gets them as ordinary image blocks.
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
MAX_IMAGES = 8                    # per message
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # per picture, decoded (the Anthropic format's own limit)
MAX_THUMB = 80000                 # the small preview the page shows in the bubble (a data: URL)
_B64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
MAX_LOG = 20000
MAX_REMEMBER = 300                 # answered permission ids / client message ids kept for idempotency
RESTART_LIMIT = 2                  # automatic reconnects after an engine crash ...
RESTART_WINDOW = 600.0             # ... within this many seconds; after that: error card + 重新连接
RESTART_DELAYS = (1.0, 3.0)
PLAN_MODES = ("auto", "acceptEdits", "default")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
GATEWAY_TROUBLE = re.compile(r"(?i)ECONNREFUSED|ECONNRESET|connection (?:refused|error|reset)|fetch failed|"
                             r"socket hang up|Unable to connect|\b50[234]\b")


class SessionError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def exit_code_text(code):
    """Windows hands exit codes over as unsigned 32-bit numbers: 4294967295 is -1 (killed), 3221225477 is 0xC0000005."""
    if isinstance(code, int) and code >= 0x80000000:
        return "-1" if code == 0xFFFFFFFF else "0x%08X" % code
    return str(code)


def _remember(od, k, v):
    od[k] = v
    od.move_to_end(k)
    while len(od) > MAX_REMEMBER:
        od.popitem(last=False)


_VERIFY = re.compile(r"\b(?:py\.?test|pytest|unittest|tox|nox|jest|vitest|mocha|cargo\s+(?:test|build|run|check)|"
                     r"go\s+(?:test|build|run|vet)|make|cmake|ninja|msbuild|dotnet|mvn|gradlew?|npm\s+(?:test|run|start)|"
                     r"pnpm|yarn|npx|tsc|deno|bun|node\s+\S|python[0-9.]*\s|py\s|ruff|mypy|eslint|flake8|pylint|"
                     r"run_tests|test\w*\.(?:py|js|ts|sh|ps1)|\.\/\S+|bash\s+\S+\.sh|php|ruby|rspec|java\s)", re.I)
_DOC_EXT = (".md", ".markdown", ".txt", ".rst", ".adoc", ".log", ".csv")


def _doc_file(path):
    return str(path).lower().endswith(_DOC_EXT)


def _rules_text(rules, lead):
    return lead + "\n" + "\n".join("- " + r["do"] for r in rules)


def blank_note(text):
    if not text:
        return text
    from .memory import blank_secrets
    return blank_secrets(text)


def _rule_dir(content):
    """'//e/a/b/**' or 'E:/a/b/**' (an engine Read rule) -> 'E:\\a\\b', else None. macOS / Linux: '//a/b/**' (the
    engine's spelling of an absolute path) or '~/a/b/**' -> '/a/b' / '<home>/a/b'."""
    if os.name != "nt":
        c = content or ""
        m = re.match(r"^//(.+?)/?(?:\*\*)?$", c) or re.match(r"^~/(.+?)/?(?:\*\*)?$", c)
        if not m:
            return None
        return os.path.normpath(("/" if c.startswith("//") else os.path.expanduser("~") + "/") + m.group(1))
    m = re.match(r"^//([a-zA-Z])/(.*?)/?(?:\*\*)?$", content or "") or re.match(r"^([a-zA-Z]):/(.*?)/?(?:\*\*)?$", content or "")
    if not m:
        return None
    return ntpath.normpath(m.group(1).upper() + ":\\" + m.group(2).replace("/", "\\"))


def _bash_label(rule):
    for suffix in (" *", ":*"):
        if rule.endswith(suffix):
            return "总是允许以 %s 开头的命令（这个项目）" % rule[:-len(suffix)]
    return "总是允许 %s（这个项目）" % (rule if len(rule) <= 80 else rule[:77] + "…")


class Session:
    def __init__(self, cfg, profile, cwd, mode="default", incognito=False, sid=None, resume=False, rules=None,
                 backups=None, history=None, fork=None, vault=None, effort=None, connectors=None, conn_reg=None):
        self.cfg = cfg
        # G8: the connectors (connectors.Connectors) and the ones this conversation has on; the engine gets them through
        # mcp_set_servers, right after initialize and whenever they change (PROTOCOL.md 20)
        self.conn_reg = conn_reg
        self.connectors = self._usable(connectors)
        self.conn_info = conn_reg.tool_info(self.connectors) if conn_reg is not None else {}
        self.effort = effort if effort in EFFORTS or effort == THINK_OFF else None    # G7: --effort at launch, apply_flag_settings
        self.namer = None                        # G7: set by the manager: profile id -> display name (the 'via' note)
        self.id = sid or str(uuid.uuid4())
        self.profile = profile
        self.cwd = cwd
        self.mode = mode if mode in MODES else "default"
        self.incognito = incognito
        self.created = time.time()
        self.last_activity = self.created
        self.title = ""
        self.state = "starting"                  # starting | idle | busy | closed
        self.error = None
        self.lock = threading.RLock()
        self.send_lock = threading.Lock()        # serialises send_message and the branch operations (see there)
        self.log = []                            # persisted display events (each has seq and t)
        self.seq = 0
        self.subs = set()
        self.pending = {}                        # rid -> {'request', 'event', 'shown', 'verdict'}
        self.inflight = 0                        # user messages sent (+ turns the engine began itself) whose result has not arrived
        self.bg_tasks = set()                    # background tasks (async sub-agents, background commands) still running
        self.has_turns = bool(resume)            # a transcript exists on disk (needed for --resume)
        self.gen = 0                             # bumps on every engine restart; stale callbacks are ignored
        self.engine = None
        self.translator = Translator()
        self.launcher_text = []
        self._resume_first = resume
        self.rules, self.backups = rules, backups
        self.extra_dirs = []                     # folders granted for this session ("总是允许访问 …（本会话）")
        self._ctx = None
        self.answered = collections.OrderedDict()    # rid -> 'allow' | 'deny'
        self.answer_lock = threading.Lock()          # one answer at a time: a double click must not back up twice
        self.sent = collections.OrderedDict()        # client message id -> engine message uuid
        self.texts = collections.OrderedDict()       # engine message uuid -> text (recent messages)
        self.queued = collections.OrderedDict()      # engine message uuid -> text (sent while busy, not started yet)
        self.guard = LoopGuard()
        self.skip_ok = False                     # 跳过权限确认 was confirmed once in this conversation
        self.restart_after_turn = False          # the permission rules (or the window) changed while it was busy
        self.restart_why = "rules"
        self.window = None                       # G10: auto-compact window chosen in the context panel (None: the model's)
        self.turn_t0 = None                      # G10+: when the running turn began (its files become cards)
        self.on_window = None                    # G10, set by the manager: (session id, window or None) -> remember it
        self.crashes = []
        self.gateway_hook = None                 # set by the manager: () -> notice text or None
        self.engine_version = None               # 9r: an installed engine version this conversation runs on (None: the one in use)
        self.engine_ran = None                   # the version the running engine was started from (for the trial)
        self.engine_hook = None                  # 9r, set by the manager: (version, started ok) -> notice text or None
        self.engine_of = None                    # 9r, set by the manager: () -> the version in use
        self.on_title = None                     # G10, set by the manager: (session id, name) when the engine renamed it
        self.on_turn_end = None                  # memory helper, set by the manager: (session id, memory folder)
        self.judge = None                        # DESIGN 9t auto-mode judge (autojudge.AutoJudge), set by the manager
        self.hooks = HookHub(host=self)          # DESIGN 9t/9u: the engine's hook callbacks, answered here (hooks.py)
        self.experience = None                   # DESIGN 9u (experience.Experience), set by the manager
        self.enhancer = None                     # DESIGN 9v (enhance.Enhancer): context for vague messages
        self.last_steps = []                     # short labels of the last turn's tool calls (for a vague next message)
        self.library = None                      # DESIGN 9w (skills.Library): the plugins that are on (--plugin-dir, MCP)
        self.websearch = None                    # DESIGN 9w (websearch.WebSearch): mcp__ccfree__web_search
        self.native = False                      # the profile's provider takes Anthropic's format: WebSearch works as it is
        self.self_names = []                     # the in-process tools of this launch (selftools), fixed at _spawn
        self.delivered = set()                   # memory notes already put in this conversation ("label:file")
        self.rules_sent = set()                  # experience rules already put in this conversation (ids)
        self.prompts_seen = 0
        self.edited = collections.OrderedDict()  # files the model changed in this conversation (for the compaction notes)
        self.turn_results = []                   # (tool, ok, error excerpt, input) of this turn - the learner's signals
        self.stop_nudged = False                 # the finish check spoke this turn already
        self.compact_note = None
        self.judge_cache = {}                    # action key -> (Judgement, user message count when judged)
        self.turn_calls = []                     # (tool, input) of this turn's tool calls - what the judge may see
        self.user_n = 0                          # messages the user sent (a block is only reused until the next one)
        self.commands = []                       # G10: the engine's slash commands (initialize)
        self.settings_file = None
        self.final = False                       # close() was called: never restarted again
        self.workq = queue.Queue()
        self.worker = None
        self.history = history                   # history.History: the transcripts (G6 branch operations)
        self.vault = vault                       # filevault.FileVault: every version of the engine's file backups (G6)
        # a fork: {'from': origin id, 'at': the row it continues from, 'whole': at is the origin's current leaf}, until the
        # fork's own transcript exists (the engine writes it with the first message)
        self.fork = fork
        if fork:
            self.has_turns = True                # the conversation so far is the origin's
        # what the page shows before this session's own events: the transcript's branch up to 'leaf' (for a fork from the
        # origin's transcript until it has its own), and the event seq it is good from; None for a new conversation
        self.base = {"leaf": fork["at"], "seq": 0, "from": fork["from"]} if fork else None
        self._predict = False                    # the next message may be a new version (after a rebase / a resume): tell it
        self.branch_done = collections.OrderedDict()     # request id -> result of a switch / 回到这里 (idempotency)

    # ---- lifecycle ---------------------------------------------------------------------------------------
    def start(self):
        self._ensure_worker()
        with self.lock:
            leaf = self._spawn(resume=self._resume_first)
            if self.base is None and self._resume_first and leaf is not MISSING:
                self.base = {"leaf": leaf, "seq": 0, "from": None}       # a recorded conversation continued: shown up to here
                self._predict = True
        return self

    def _align(self):
        """Before every resume: make the engine continue the branch the page shows (PROTOCOL.md 18) - in a transcript with
        versions, write an explicit checkpoint for it unless the last one already names it. No engine has this session open
        here (it is starting). -> the current leaf (None: empty so far), or MISSING when there is no transcript to read."""
        if self.history is None or self.incognito or self.fork:
            return MISSING
        try:
            _path, tree = self.history.tree(self.id)
            if tree is None:
                return MISSING
            if tree.needs_checkpoint():
                self.history.checkpoint(self.id, tree.leaf, tree.last_prompt(tree.path()))
            if self.vault is not None:                 # the backups this branch made, as it made them (filevault.py)
                try:
                    self.vault.restore(self.id, prompts_on(tree))
                except Exception:
                    pass
            return tree.leaf
        except (OSError, HistoryError, KeyError):
            return MISSING

    def policy_ctx(self):
        with self.lock:
            if self._ctx is None:
                self._ctx = policy.PolicyContext(self.cwd, self.cfg.root, self.cfg.config_home(), extra_dirs=self.extra_dirs)
            self._ctx.connectors = self.conn_info
            return self._ctx

    def _usable(self, ids):
        reg = self.conn_reg
        if reg is None or not isinstance(ids, (list, tuple)):
            return []
        ready = reg.ready()
        return [c for c in dict.fromkeys(x for x in ids if isinstance(x, str)) if c in ready]

    def _write_settings(self):
        """The engine's permissions for this launch (--settings): allow = the remembered 总是允许 rules for this folder,
        deny = every key file. Fails closed: without the deny rules the engine is not started.
        useAutoModeDuringPlan=false: by default 2.1.328 judges plan-mode actions with auto mode's safety check, which runs
        on Anthropic's server and never through the gateway - every command that is not read-only would be refused ("Auto
        mode is unavailable ...") and some 总是允许 rules dropped. Off, plan mode asks a person, like Claude Code without
        auto mode (PROTOCOL.md section 17)."""
        allow = [r for r in (self.rules.rules_for(self.cwd) if self.rules is not None else []) if valid_rule(r)]
        doc = {"permissions": {"allow": allow, "deny": policy.deny_rules(self.policy_ctx())}, "useAutoModeDuringPlan": False}
        if self._in_install_repo():
            # The engine's startup git snapshot would show cc-free's own repository as "the project" (PROTOCOL.md 26f).
            doc["includeGitInstructions"] = False
        d = self.cfg.gui_dir("launch")
        try:
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".launch-", suffix=".tmp", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            path = os.path.join(d, "%s.json" % self.id)
            os.replace(tmp, path)
        except OSError as e:
            raise SessionError("settings_failed", "写不了引擎的启动设置（%s）；没有密钥保护规则就不启动引擎" % type(e).__name__, 500)
        self.settings_file = path

    def _in_install_repo(self):
        """True when the project folder is inside cc-free's own folder and has no git repository of its own on the way up:
        git (and the engine's git snapshot) would then take cc-free's repository for the project's."""
        try:
            root = os.path.normcase(os.path.abspath(self.cfg.root))
            here = os.path.normcase(os.path.abspath(self.cwd))
        except (TypeError, ValueError):
            return False
        if here == root or not here.startswith(root.rstrip("\\/") + os.sep):
            return False
        while here != root:
            if os.path.exists(os.path.join(here, ".git")):
                return False
            up = os.path.dirname(here)
            if up == here:
                return False
            here = up
        return os.path.exists(os.path.join(root, ".git"))

    def _install_note(self):
        if not self._in_install_repo():
            return ""
        return ("The project is the current working directory (%s) and nothing above it. The folders above it (%s) are the "
                "install of the app you run in, not part of the task: do not search, read or run git there unless the user "
                "names a file there. This folder has no git repository of its own; `git` commands here would act on that "
                "install's repository, so use them only if the user asks for git." % (self.cwd, self.cfg.root))

    def _argv(self, resume):
        argv = self.cfg.engine_prefix() + list(ENGINE_FLAGS) + ["--permission-mode", LAUNCH_MODE[self.mode]]
        if self.settings_file:
            argv += ["--settings", self.settings_file]
        # G8: no MCP server from anywhere else (a project's .mcp.json, the user's own Claude settings). The connectors are not
        # given here either: a server from --mcp-config can not be removed again while the engine runs, only one added with
        # mcp_set_servers can (PROTOCOL.md 20, Q36) - so they are all added right after initialize (_spawn)
        argv.append("--strict-mcp-config")
        if self._self_tools():                     # DESIGN 9u 3d: cc-free's own in-process server (selftools.py), for good
            argv += ["--mcp-config", self._self_tools_file()]
        allowed = []
        if self.cfg.task_tools and self.profile.tools == "on":
            allowed.append(TASK_TOOLS)                  # a profile's own tool list decides for itself
        if self._self_tools():                     # read-only and answered by us: never a card, in any mode
            allowed += ["mcp__%s__%s" % (selftools.SERVER, n) for n in self.self_names]
        if allowed:
            argv += ["--allowedTools", ",".join(allowed)]
        if not self.native:                        # DESIGN 9w 5d: Anthropic's server tool does nothing through the conversion
            argv += ["--disallowedTools", "WebSearch"]
        for d in self._plugin_dirs():              # DESIGN 9w: plugins that are on (skills, commands, agents, allowed hooks)
            argv += ["--plugin-dir", d]
        if self.incognito:
            argv.append("--no-session-persistence")
        if self.fork:                              # (PROTOCOL.md 18) the engine copies the origin's branch up to 'at'
            argv += ["--resume", self.fork["from"]]
            if not self.fork.get("whole"):
                argv += ["--resume-session-at", self.fork["at"]]
            argv += ["--fork-session", "--session-id", self.id]
        else:
            argv += ["--resume", self.id] if resume else ["--session-id", self.id]
        if self.effort in EFFORTS:
            argv += ["--effort", self.effort]           # THINK_OFF has no flag: set_max_thinking_tokens right after initialize
        return argv + self.profile.launch_args(self.window)

    def _thinking_off(self):
        return self.effort == THINK_OFF and self.profile.thinking_off

    def _spawn(self, resume):
        """Start the engine. -> the current leaf of the transcript when resuming (see _align), else MISSING."""
        if self.fork and self.history is not None and self.history.find(self.id):
            self.fork = None                       # its first message got through: the fork has its own transcript now
        leaf = self._align() if resume else MISSING
        self._write_settings()
        self.connectors = self._usable(self.connectors)     # a token removed meanwhile: that connector is off
        self.self_names = self._self_tool_names()
        self.conn_info = self.conn_reg.tool_info(self.connectors) if self.conn_reg is not None else {}
        self.gen += 1
        gen = self.gen
        env = dict(os.environ)
        env.update(self.cfg.engine_env)
        if self.cfg.file_checkpoints:
            # cc-free.ps1 clears every CLAUDE* variable, then turns this switch into the engine's own
            # CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=true (backups go to <config dir>\file-history; PROTOCOL.md section 15)
            env.setdefault("CC_FREE_FILE_CHECKPOINTS", "1")
        # cc-free.ps1 turns this into CLAUDE_CODE_TMPDIR when the folder exists; if it can not be made, the engine falls
        # back to its default temp folder rather than not starting
        tmp = env.get("CC_FREE_TMPDIR") or self.cfg.engine_tmpdir()
        try:
            os.makedirs(tmp, exist_ok=True)
            env["CC_FREE_TMPDIR"] = tmp
        except OSError:
            env.pop("CC_FREE_TMPDIR", None)
        env["CC_FREE_CWD"] = self.cwd
        if self.engine_version:                   # 9r: "用 2.1.340 开一个对话": cc-free.ps1 starts exactly this version
            env["CC_FREE_ENGINE"] = self.engine_version
        else:
            env.pop("CC_FREE_ENGINE", None)
        try:
            self.engine_ran = self.engine_version or (self.engine_of() if self.engine_of else None)
        except Exception:                         # noqa: BLE001 - only the trial bookkeeping needs it
            self.engine_ran = None
        if self.profile.legacy:
            env.pop("CC_FREE_PROFILE", None)
        else:
            env["CC_FREE_PROFILE"] = self.profile.id
        self.translator = Translator()
        self.translator.mode = ENGINE_MODE[self.mode]
        self.translator.expect_model = None if self.profile.legacy else self.profile.id
        self.translator.namer = self.namer
        self.bg_tasks = set()                       # a new engine runs nothing in the background yet
        self.guard.reset()
        self.launcher_text = []
        self.state = "starting"
        eng = EngineProcess(self._argv(resume), env, self.cfg.root, on_event=lambda ev: self._on_event(ev, gen),
                            on_exit=lambda code: self._on_exit(code, gen), name="eng-" + self.id[:8])
        self.engine = eng
        eng.start()
        try:
            # written before _spawn returns: nothing can overtake it on stdin
            waiter = eng.control_start("initialize", **self._init_fields())
            if self._thinking_off():                       # DESIGN 9s "不思考" (PROTOCOL.md 25), also before any message
                eng.control_start("set_max_thinking_tokens", max_thinking_tokens=0)
            servers = self._mcp_set(self.connectors)
            mcpw = eng.control_start("mcp_set_servers", servers=servers) if servers else None    # G8, also before any message
        except EngineGone:
            waiter = mcpw = None
        threading.Thread(target=self._init, args=(eng, gen, waiter, mcpw), daemon=True, name="init-" + self.id[:8]).start()
        return leaf

    def _init(self, eng, gen, waiter, mcpw=None):
        try:
            if waiter is None:
                raise EngineGone("engine exited right after launch")
            resp = waiter.wait(self.cfg.init_timeout)
            if resp.get("subtype") != "success":
                raise EngineGone("initialize refused: %s" % resp.get("error"))
            cmds = (resp.get("response") or {}).get("commands")
            if isinstance(cmds, list) and gen == self.gen:          # G10: what the "/" menu offers (PROTOCOL.md 23)
                self.commands = [{"name": str(c.get("name") or ""), "description": str(c.get("description") or "")[:300],
                                  "hint": str(c.get("argumentHint") or "")[:200], "builtin": bool(c.get("builtin"))}
                                 for c in cmds if isinstance(c, dict) and c.get("name")][:200]
        except (EngineGone, TimeoutError) as e:
            if gen == self.gen:
                self._started(False)
                self._fail("引擎没有完成初始化（%s）。%s" % (e, self._why()))
            return
        if gen == self.gen:
            self._started(True)
        if mcpw is not None:                              # G8: the connectors; a failure is a note, the engine runs anyway
            try:
                r = mcpw.wait(60)
                errs = (r.get("response") or {}).get("errors") or {} if r.get("subtype") == "success" else {"*": r.get("error")}
            except (EngineGone, TimeoutError) as e:
                errs = {"*": str(e)}
            if errs and gen == self.gen:
                self._conn_note(errs)
        with self.lock:
            if gen == self.gen and self.state == "starting":
                self.state = "busy" if self.inflight else "idle"
                self._emit({"type": "state", "state": self.state})

    def _conn_note(self, errs):
        names = [(self.conn_info.get(k) or {}).get("name") or k for k in errs if k != "*"] or ["连接器"]
        self._emit({"type": "notice", "level": "warn",
                    "text": "%s 没连上（%s）。在 设置 → 连接器 里点「测试连接」看看令牌和网络。" % (
                        "、".join(names), "; ".join(str(v)[:120] for v in errs.values() if v) or "原因不明")})

    def _why(self):
        bits = list(self.launcher_text[-3:])
        if self.engine:                                 # (the launcher's own status line on stderr is not an error)
            bits += [s for s in list(self.engine.stderr_tail)
                     if "unrecognized_model" not in s and not s.startswith("cc-free: endpoint host =")][-3:]
        return " ".join(b for b in bits if b)[:600]

    def _fail(self, text):
        with self.lock:
            if self.state == "closed":
                return
            self.state, self.error = "closed", text
            self.pending.clear()
            for u in list(self.queued):                     # never sent to the model: the browser puts them back
                self._emit({"type": "queue", "uuid": u, "state": "cancelled", "lost": True})
            self.queued.clear()
            self.inflight = 0
            self._emit({"type": "error", "text": text, "can_restart": bool(self.has_turns and not self.incognito)})
            self._emit({"type": "state", "state": "closed"})
        if self.engine:
            threading.Thread(target=self.engine.close, kwargs={"grace": 0.5}, daemon=True).start()

    def close(self):
        """Final: the engine stops and the session can not be reconnected (restart() refuses)."""
        with self.lock:
            if self.final:
                return
            self.final = True
            self.gen += 1
            already = self.state == "closed"
            self.state = "closed"
            self.pending.clear()
            eng = self.engine
            if not already:
                self._emit({"type": "state", "state": "closed"})
        self.workq.put(None)
        if eng:
            eng.close()
        if self.settings_file:
            try:
                os.remove(self.settings_file)
            except OSError:
                pass

    # ---- events ------------------------------------------------------------------------------------------
    def _emit(self, ev):
        persist = ev.pop("persist", True)
        with self.lock:
            ev["t"] = int(time.time() * 1000)
            if persist:
                self.seq += 1
                ev["seq"] = self.seq
                self.log.append(ev)
                if len(self.log) > MAX_LOG:
                    del self.log[:MAX_LOG // 5]
            self.last_activity = time.time()
            for q in list(self.subs):
                try:
                    q.put_nowait(ev)
                except queue.Full:                 # a client that does not read: drop it, it reconnects with Last-Event-ID
                    q.lagged = True
                    self.subs.discard(q)

    def subscribe(self, after=0):
        """-> (queue, backlog). Atomic: every event is either in the backlog or arrives on the queue, never both."""
        q = queue.Queue(maxsize=10000)
        q.lagged = False
        with self.lock:
            backlog = [e for e in self.log if e["seq"] > after]
            self.subs.add(q)
        return q, backlog

    def unsubscribe(self, q):
        with self.lock:
            self.subs.discard(q)

    def _gui_mode(self, engine_mode):
        """The engine reports its own mode names; auto / skip / default all run the engine in 'default'."""
        if engine_mode in ("plan", "acceptEdits"):
            return engine_mode
        if engine_mode == "default" and self.mode in ("auto", "skip", "default"):
            return self.mode
        return "default"

    def _on_event(self, ev, gen):
        if gen != self.gen:
            return
        t = ev.get("type")
        if t == "_text":
            self.launcher_text.append(ev.get("text", ""))
            return
        if t == "control_request" and (ev.get("request") or {}).get("subtype") == "hook_callback":
            self._hook_callback(ev, gen)
            return
        if t == "control_request" and (ev.get("request") or {}).get("subtype") == "mcp_message":
            threading.Thread(target=self._mcp_message, args=(ev, gen), daemon=True, name="mcp-" + self.id[:8]).start()
            return
        if t == "control_request" and (ev.get("request") or {}).get("subtype") != "can_use_tool":
            self._unknown_request(ev, gen)
            return
        with self.lock:
            if gen != self.gen:
                return
            if t == "control_request" and (ev.get("request") or {}).get("subtype") == "can_use_tool":
                shown = []
                for d in self.translator.feed(ev):
                    if d["type"] == "ask":                  # judged on the worker; the card (if any) is emitted there
                        self.pending[d["rid"]] = {"request": ev["request"], "event": d, "shown": False, "verdict": None}
                        self.workq.put(("ask", gen, d["rid"]))
                    else:
                        shown.append(d)
            elif t == "control_cancel_request":
                p = self.pending.pop(ev.get("request_id"), None)
                shown = self.translator.feed(ev) if p is not None and p.get("shown") else []
            else:
                n0 = self.translator.unknown
                shown = self.translator.feed(ev)
                if self.translator.unknown != n0:
                    note_unknown("事件", t)
            for d in shown:
                k = d["type"]
                if k == "mode":
                    gm = self._gui_mode(d["mode"])
                    if gm == self.mode:
                        continue
                    self.mode = gm
                    d = dict(d, mode=gm, engine_mode=d["mode"])
                elif k == "tool":
                    tin = (self.translator.tools.get(d.get("id")) or {}).get("input")
                    self.guard.on_tool(d.get("id"), d.get("name"), tin)
                    self.turn_calls.append((str(d.get("name") or ""), tin))
                    del self.turn_calls[:-30]
                elif k == "tool_result":
                    self._note_result(d)
                    why = self.guard.on_result(d.get("id"), d.get("ok"))
                    if why:
                        self.workq.put(("stop", gen, why))
                    tname = str((self.translator.tools.get(d.get("id")) or {}).get("name") or "")
                    if not d.get("ok") and tname.startswith("mcp__computer__") and \
                            STOP_MARK in ((d.get("out") or {}).get("text") or ""):
                        self.workq.put(("computer_stop", gen, (d.get("out") or {}).get("text") or ""))
                elif k == "notice" and d.get("tool") and d.get("tool_id"):        # the engine's own deny rules said no
                    known = self.translator.tools.get(d["tool_id"]) or {}
                    why = self.guard.on_deny(d["tool"], known.get("input"))
                    if why:
                        self.workq.put(("stop", gen, why))
                elif k == "queue":
                    # each uuid's bubble changes state once, whichever side (engine event / our API) sees it first
                    u, st = d.get("uuid"), d.get("state")
                    if st == "queued":
                        if u in self.queued:
                            self.queued[u]["acked"] = True
                            continue
                        if u not in self.texts:
                            continue
                        self.queued[u] = {"text": self.texts[u], "acked": True}   # one we thought it would take at once
                    elif self.queued.pop(u, None) is None:
                        continue
                    elif st == "cancelled":
                        self.inflight = max(0, self.inflight - 1)
                    else:
                        d["state"] = "started"                  # 'completed' without 'started': it ran all the same
                elif k == "title":
                    t2 = str(d.get("title") or "").strip()
                    if not t2:
                        continue
                    self.title = t2
                    if self.on_title is not None:
                        self.workq.put(("title", gen, t2))
                elif k == "auto_turn":
                    # the engine began a turn of its own (it answers a background task that ended): count it like a message
                    # of ours, so its result does not end another turn's bookkeeping, and show the conversation as busy
                    self.inflight += 1
                    self._emit(d)
                    if self.state == "idle":
                        self.state = "busy"
                        self.turn_t0 = time.time()
                        self._emit({"type": "state", "state": "busy"})
                    continue
                elif k == "task" and d.get("task_id"):
                    if d.get("status") != "running":
                        self.bg_tasks.discard(d["task_id"])
                    elif d.get("background"):
                        self.bg_tasks.add(d["task_id"])
                elif k == "done" and not d.get("ok") and GATEWAY_TROUBLE.search(d.get("error") or "") and self.gateway_hook:
                    self.workq.put(("gateway", gen))
                self._emit(d)
            if t == "result":
                self.pending.clear()
                self.has_turns = True
                self._turn_signals(ev)
                if self.on_turn_end is not None and not self.incognito and self.translator.memory_dir:
                    try:
                        self.on_turn_end(self.id, self.translator.memory_dir)   # memory.py: queued, runs in its own thread
                    except Exception:                                           # noqa: BLE001
                        pass
                if self.fork:                                   # has the engine written the fork's own transcript yet?
                    self.workq.put(("forked", gen))
                elif self.vault is not None and not self.incognito:
                    self.workq.put(("vault", gen))              # keep the file backups this turn made (filevault.py)
                self.inflight = max(0, self.inflight - 1)
                self.guard.reset()
                if self.turn_calls:
                    self.last_steps = ["%s %s" % (n, " ".join(str((i or {}).get("command") or (i or {}).get("file_path") or
                                                                (i or {}).get("pattern") or "").split())[:80])
                                       for n, i in self.turn_calls[-6:] if isinstance(i, dict) or i is None]
                self.turn_calls = []
                self.turn_results = []
                self.stop_nudged = False
                # A message we marked as queued that the engine never confirmed as queued reached it only after this turn
                # ended (stdout is ordered: a confirmation would have come before this result), so it starts now. Ones the
                # engine did confirm get their own 'started' / 'cancelled'.
                if self.queued and not any(r["acked"] for r in self.queued.values()):
                    u, _ = self.queued.popitem(last=False)
                    self._emit({"type": "queue", "uuid": u, "state": "started"})
                if self.inflight == 0 and self.state == "busy":
                    self.state = "idle"
                    self._emit({"type": "state", "state": "idle"})
                    if self.turn_t0:                       # G10+: the documents this turn made -> cards (preview.py)
                        self.workq.put(("files", gen, self.turn_t0))
                        self.turn_t0 = None
                if self.inflight == 0 and self.restart_after_turn and not self.bg_tasks:
                    self.restart_after_turn = False
                    self.workq.put(("respawn", gen, 0.0, self.restart_why))

    def _on_exit(self, code, gen):
        with self.lock:
            if gen != self.gen or self.state == "closed":
                return
            self.bg_tasks.clear()                           # they ran inside the process that just ended
            now = time.time()
            self.crashes = [x for x in self.crashes if now - x < RESTART_WINDOW]
            if self.has_turns and not self.incognito and len(self.crashes) < RESTART_LIMIT:
                self.crashes.append(now)
                n = len(self.crashes)
                delay = RESTART_DELAYS[min(n, len(RESTART_DELAYS)) - 1]
                lost = self.inflight > len(self.queued)
                for u in list(self.queued):
                    self._emit({"type": "queue", "uuid": u, "state": "cancelled", "lost": True})
                self.queued.clear()
                self.pending.clear()
                self.inflight = 0
                self.state = "starting"
                self._emit({"type": "notice", "level": "warn", "crash": True, "text": "引擎意外退出（退出码 %s），%d 秒后自动重连（第 %d 次，最多 %d 次）。%s" % (
                    exit_code_text(code), delay, n, RESTART_LIMIT, "刚才进行中的那一轮没有完成，需要的话请重发。" if lost else "")})
                self._emit({"type": "state", "state": "starting"})
                self.workq.put(("respawn", gen, delay, "crash"))
                return
        self._fail(("引擎进程意外退出（退出码 %s）。%s" % (exit_code_text(code), self._why())).strip())

    # ---- the worker: permission questions, stops, restarts ---------------------------------------------------
    def _ensure_worker(self):
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._work, daemon=True, name="work-" + self.id[:8])
            self.worker.start()

    def _work(self):
        while True:
            job = self.workq.get()
            if job is None:
                return
            try:
                kind, gen = job[0], job[1]
                if kind == "ask":
                    self._route(gen, job[2])
                elif kind == "stop":
                    self._guard_stop(gen, job[2])
                elif kind == "computer_stop":
                    self._computer_stop(gen, job[2])
                elif kind == "respawn":
                    self._respawn(gen, job[2], job[3])
                elif kind == "files":
                    self._turn_files(gen, job[2])
                elif kind == "gateway":
                    self._gateway(gen)
                elif kind == "forked":
                    self._forked(gen)
                elif kind == "title":
                    if gen == self.gen and self.on_title is not None:
                        self.on_title(self.id, job[2])       # G10: a /rename typed by hand becomes the conversation's name
                elif kind == "vault":
                    if gen == self.gen:                     # (after a branch switch the old branch was kept already)
                        self._vault_capture()
            except Exception as e:                          # never let one job kill the worker
                try:
                    self._emit({"type": "notice", "level": "warn", "text": "后台处理出错（%s：%s）" % (type(e).__name__, e)})
                except Exception:
                    pass

    def _route(self, gen, rid):
        """One permission question: judge it, then answer it automatically (自动 / 跳过权限确认, key files in every
        mode) or show the card with the recommended button."""
        with self.answer_lock:                              # never at the same time as the user's own answer
            with self.lock:
                if gen != self.gen:
                    return
                p = self.pending.get(rid)
                if p is None:
                    return
                req, mode = p["request"], self.mode
            tool, inp = req.get("tool_name") or "", req.get("input") or {}
            try:
                v = policy.assess(tool, inp, self.policy_ctx())
            except Exception as e:                          # a bug in the classifier must not leave the engine waiting
                v = policy.Verdict(policy.UNSURE, "deny", "风险判断出错（%s），请你自己看一下" % type(e).__name__)
            interactive = bool(req.get("requires_user_interaction")) or tool in policy.INTERACTIVE_TOOLS
            decision = "ask" if interactive and v.level != policy.SECRET else policy.decide(mode, v)
            note = None
            judged = None
            if decision == "ask" and mode == "auto" and not interactive and v.level == policy.UNSURE and \
                    not v.confirm and self.judge is not None and self.judge.enabled():
                judged = self._judge(tool, inp, v)
                if judged.decision == "allow":
                    decision = "allow"
                    with self.lock:
                        self.guard.judge_allowed()
                elif judged.decision == "block":
                    with self.lock:
                        within = self.guard.judge_block()
                    if within:
                        decision = "deny"
                    else:
                        note = "自动判断已经连续拦了几次（这次：%s），所以问你" % judged.reason
                else:
                    note = "自动判断没给出结果（%s），所以问你" % judged.reason
            if decision == "allow":
                with self.lock:
                    within = self.guard.allow_auto()
                    first = not within and not self.guard.capped
                    if first:
                        self.guard.capped = True
                if not within:
                    decision = "ask"
                    if first:
                        note = "这一轮已经自动放行了 %d 次，接下来的操作改为逐个问你" % self.guard.AUTO_CAP
            if decision == "allow" and v.backup:
                ok, why = self._backup(req.get("tool_use_id") or rid, v)
                if not ok:
                    decision, note = "ask", "没能先备份要改动的文件（%s），所以先问你" % why
            if decision in ("allow", "deny"):
                auto = {"level": v.level, "reason": v.reason, "mode": mode}
                if judged is not None and judged.decision in ("allow", "block"):
                    auto.update(reason="自动判断：" + judged.reason, judge=judged.stage, cached=judged.cached)
                if decision == "allow":
                    body = {"behavior": "allow", "updatedInput": inp}
                elif judged is not None and judged.decision == "block":
                    body = {"behavior": "deny",
                            "message": "cc-free 的自动判断拦下了这个操作：%s。请换一种做法；如果确实需要这样做，"
                                       "先向用户说明并请用户明确同意。" % judged.reason}
                else:
                    body = {"behavior": "deny",
                            "message": "cc-free 自动拒绝了这个操作：%s。请换一种不碰这些的做法，或请用户自己处理。" % v.reason}
                try:
                    self._respond(gen, rid, body, decision, auto=auto)
                except SessionError:
                    pass                                    # the engine is gone; its exit handler reports that
                return
            if p.get("shown"):
                return                                      # re-judged after a mode change and still a question
            try:
                card = self._card(req, p["event"], v, mode, note)
            except Exception as e:
                card = dict(p["event"], verdict=v.as_dict(), options=[], recommend=v.recommend, backup_n=0,
                            unsure=mode == "auto", note="生成选项时出错（%s）" % type(e).__name__)
            with self.lock:
                if gen != self.gen or self.pending.get(rid) is not p:
                    return
                p["event"], p["verdict"], p["shown"] = card, v, True
                self._emit(card)

    def _judge(self, tool, inp, v):
        """DESIGN 9t: ask the auto-mode judge, reusing an earlier decision about the very same action in this
        conversation (an allow for good; a block only until the user writes again)."""
        key = self.guard.key(tool, inp)
        with self.lock:
            hit = self.judge_cache.get(key)
            msgs = list(self.texts.values())
            calls = list(self.turn_calls)
            n = self.user_n
        if hit is not None and (hit[0].decision == "allow" or hit[1] == n):
            return self.judge.remember_cached(self.id, tool, inp, hit[0])
        j = self.judge.judge(self.id, msgs, calls, self.cwd, tool, inp, v)
        if j.decision in ("allow", "block"):
            with self.lock:
                self.judge_cache[key] = (j, n)
                while len(self.judge_cache) > 300:
                    self.judge_cache.pop(next(iter(self.judge_cache)))
        return j

    def _card(self, req, ev, v, mode, note):
        card = dict(ev)
        card["verdict"] = v.as_dict()
        card["backup_n"] = len(v.backup)
        card["unsure"] = mode == "auto" and v.level != policy.SAFE
        if note:
            card["note"] = note
        tool = req.get("tool_name")
        if tool == "ExitPlanMode":
            card.update(options=[], plan_modes=list(PLAN_MODES), recommend="acceptEdits")
        elif tool == "AskUserQuestion":
            card.update(options=[], recommend=None)
        else:
            opts = self._options(req, v)
            card["options"] = opts
            if v.level == policy.SAFE:
                card["recommend"] = next((o["id"] for o in opts if o.get("persist")), "allow")
            else:
                card["recommend"] = v.recommend
        return card

    def _options(self, req, v):
        """The "总是允许 …" choices, from the engine's own suggestions. Never for dangerous or key-file actions; a
        wildcard Bash rule only when every command it matches is routine (policy.bash_rule_ok), otherwise the exact
        command; folders only when they hold no key files and are not too broad (policy.grant_problem)."""
        if v.level in (policy.DANGER, policy.SECRET):
            return []
        tool, inp, ctx = req.get("tool_name"), req.get("input") or {}, self.policy_ctx()
        out, seen = [], set()

        def add(o):
            if o["label"] not in seen and len(out) < 4:
                seen.add(o["label"])
                o["id"] = "o%d" % (len(out) + 1)
                out.append(o)

        for s in req.get("permission_suggestions") or []:
            if not isinstance(s, dict):
                continue
            kind = s.get("type")
            if kind == "addRules" and s.get("behavior", "allow") == "allow":
                for r in s.get("rules") or []:
                    tn, rc = (r or {}).get("toolName"), (r or {}).get("ruleContent")
                    if tn in ("Bash", "PowerShell"):
                        rule = rc if rc and policy.bash_rule_ok(rc) else None
                        cmd = inp.get("command") if isinstance(inp.get("command"), str) else ""
                        if rule is None and cmd and policy.bash_rule_ok(cmd) and valid_rule(rule_string(tn, cmd)) \
                                and len(cmd) <= 300 and "(" not in cmd and ")" not in cmd:
                            rule = cmd                      # the exact command, as Claude Code offers it
                        if rule:
                            add({"kind": "rules", "rules": [{"toolName": tn, "ruleContent": rule}], "persist": True,
                                 "label": _bash_label(rule)})
                    elif tn == "Read" and rc:
                        d = _rule_dir(rc)
                        if d and not policy.grant_problem(ctx, d):
                            add({"kind": "rules", "rules": [{"toolName": "Read", "ruleContent": rc}], "persist": False,
                                 "label": "总是允许读 %s（本会话）" % d})
                    elif isinstance(tn, str) and tn.startswith("mcp__computer__"):
                        # G9: granting apps is asked every time; the other computer tools only for this conversation
                        if tn != "mcp__computer__request_access" and not rc and valid_rule(tn):
                            add({"kind": "rules", "rules": [{"toolName": tn}], "persist": False,
                                 "label": "本会话总是允许 %s" % policy.mcp_label(tn, ctx)})
                    elif isinstance(tn, str) and tn.startswith("mcp__") and not rc and valid_rule(tn):
                        add({"kind": "rules", "rules": [{"toolName": tn}], "persist": True,
                             "label": "总是允许 %s（这个项目）" % policy.mcp_label(tn, ctx)})
                    elif tn == "WebFetch" and rc and rc.startswith("domain:"):
                        add({"kind": "rules", "rules": [{"toolName": "WebFetch", "ruleContent": rc}], "persist": True,
                             "label": "总是允许访问 %s（这个项目）" % rc[7:]})
            elif kind == "addDirectories":
                dirs = [os.path.normpath(x) for x in s.get("directories") or [] if isinstance(x, str) and x.strip()]
                dirs = [x for x in dirs if not policy.grant_problem(ctx, x)]
                if dirs:
                    add({"kind": "dirs", "directories": dirs, "persist": False,
                         "label": "总是允许访问 %s（本会话）" % "、".join(dirs)})
            elif kind == "setMode" and s.get("mode") == "acceptEdits" and tool in EDIT_TOOLS:
                add({"kind": "edits", "persist": False, "label": "本会话允许所有编辑"})
        return out

    def _started(self, ok):
        """Tell the engine versions how this start went (a newly switched-to version is on trial, DESIGN 9r)."""
        hook, v = self.engine_hook, self.engine_ran
        if not hook or not v or self.engine_version:     # a conversation pinned to a version does not count for the trial
            return
        try:
            text = hook(v, ok)
        except Exception:                         # noqa: BLE001
            text = None
        if text:
            self._emit({"type": "notice", "level": "warn", "text": text})

    # ---- DESIGN 9u: memory, experience, the finish check, compaction notes, the history tools ------------------------
    def _self_tools(self):
        return bool(self.self_names)

    def _self_tool_names(self):
        """The in-process tools this launch offers: the history ones (9u, with experience on) and web_search (9w, when a
        search service is set up and the model's own WebSearch can not work)."""
        if self.profile.tools != "on":
            return []
        names = list(selftools.HISTORY_TOOLS) if self.experience is not None and self.history is not None else []
        try:
            if self.websearch is not None and not self.native and self.websearch.ready():
                names.append(selftools.SEARCH_TOOL["name"])
        except Exception:                         # noqa: BLE001 - a broken settings file: no search, still an engine
            pass
        return names

    def _plugin_dirs(self):
        try:
            return self.library.plugin_dirs() if self.library is not None else []
        except Exception:                         # noqa: BLE001 - a broken library file must not stop the engine
            return []

    def _mcp_set(self, connectors):
        """The MCP servers mcp_set_servers gets: the connectors that are on + the allowed servers of the plugins that are on
        (--strict-mcp-config keeps the engine from starting those itself; h5_probe B / D). The set replaces every server
        the engine has, the in-process one from --mcp-config too (h5_probe E), so that one is named in it as well (F)."""
        out = {}
        if self.conn_reg is not None and connectors:
            out.update(self.conn_reg.mcp_servers(connectors))
        if self.library is not None:
            try:
                for k, v in self.library.mcp_servers().items():
                    out.setdefault(k, v)
            except Exception:                     # noqa: BLE001
                pass
        if out and self._self_tools():
            out[selftools.SERVER] = {"type": "sdk", "name": selftools.SERVER}
        return out

    def _self_tools_file(self):
        d = self.cfg.gui_dir("launch")
        path = os.path.join(d, "ccfree-mcp.json")
        try:
            os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(selftools.config_json())
        except OSError:
            pass
        return path

    def _init_fields(self):
        f = {}
        reg = self.hooks.registration() if self.experience is not None else HookHub().registration()
        if reg:
            f["hooks"] = reg
        parts = []
        if self.experience is not None and self.profile.tools == "on":
            try:
                parts.append(self.experience.system_text(self.profile.model))
            except Exception:                     # noqa: BLE001 - no experience is better than no engine
                pass
        if self.profile.tools == "on":
            parts.append(self._install_note())
        text = "\n\n".join(p for p in parts if p)
        if text:
            f["appendSystemPrompt"] = text
        if self._self_tools():
            f["sdkMcpServers"] = [selftools.SERVER]
        return f

    def _mcp_message(self, ev, gen):
        rq = ev.get("request") or {}
        rid = ev.get("request_id")
        if rq.get("server_name") == selftools.SERVER and self.self_names:
            resp = selftools.handle(rq.get("message") or {}, self.history, self.id, names=self.self_names, search=self.websearch)
            body = {"subtype": "success", "request_id": rid, "response": {"mcp_response": resp}}
        else:
            body = {"subtype": "error", "request_id": rid, "error": "unknown server %s" % rq.get("server_name")}
        with self.lock:
            eng = self.engine if gen == self.gen else None
        if eng is not None and rid:
            try:
                eng.send({"type": "control_response", "response": body})
            except (EngineGone, AttributeError):
                pass

    def _note_result(self, d):
        """(under self.lock) A tool finished: what the learner and the compaction notes need."""
        known = self.translator.tools.get(d.get("id")) or {}
        name, inp = str(known.get("name") or ""), known.get("input") if isinstance(known.get("input"), dict) else {}
        out = (d.get("out") or {}).get("text") or ""
        self.turn_results.append((name, bool(d.get("ok")), "" if d.get("ok") else out[:400], inp))
        del self.turn_results[:-40]
        path = inp.get("file_path") or inp.get("notebook_path")
        if d.get("ok") and name in EDIT_TOOLS + ("NotebookEdit",) and isinstance(path, str):
            _remember(self.edited, path, True)

    def _turn_signals(self, ev):
        """(under self.lock, at a result) Did this turn teach something? -> the experience learner (its own thread)."""
        if self.experience is None or self.incognito:
            return
        sig = {}
        last = next(reversed(self.texts.values()), "") if self.texts else ""
        # a correction answers an earlier answer: the first message ("the result is wrong, fix it") is a bug report
        if self.prompts_seen >= 2 and isinstance(last, str) and CORRECTION.search(last):
            sig["correction"] = last[:600]
        fixed = []
        for i, (name, ok, err, inp) in enumerate(self.turn_results):
            if not ok and name and any(n == name and o for n, o, _e, _i in self.turn_results[i + 1:]):
                after = next(x for x in self.turn_results[i + 1:] if x[0] == name and x[1])
                fixed.append({"tool": name, "error": err, "input": json.dumps(after[3], ensure_ascii=False)[:300]})
        if fixed:
            sig["fixed"] = fixed[:3]
        if ev.get("subtype") != "success" or ev.get("is_error"):
            sig["stopped"] = True
        if sig:
            try:
                self.experience.turn_ended(self.id, sig)
            except Exception:                     # noqa: BLE001
                pass

    def user_memory_dir(self):
        return user_dir(self.cfg.config_home())

    def on_prompt(self, inp):
        """UserPromptSubmit: the memory notes and the experience rules that fit this message (recall.py, experience.py),
        and for a vague message what it most likely refers to (enhance.py)."""
        if self.experience is None:
            return ""
        prompt = str((inp or {}).get("prompt") or "")
        parts, notes = [], []
        with self.lock:
            first = self.prompts_seen == 0
            self.prompts_seen += 1
            delivered = set(self.delivered)
            sent = set(self.rules_sent)
        if self.experience.on("deliver_memory") and not self.incognito:
            proj = recall.memory_dir_of((inp or {}).get("transcript_path")) or self.translator.memory_dir
            notes = recall.pick(prompt, [("project", proj), ("user", self.user_memory_dir())], delivered, first=first)
            if notes:
                parts.append(recall.render(notes))
        rules = self.experience.matching(prompt, exclude=sent)
        if rules:
            parts.append(_rules_text(rules, "cc-free experience: rules learned from this user's earlier corrections that "
                                            "apply to this message:"))
        vague_shown = None
        if self.enhancer is not None:                        # DESIGN 9v 4b: a short / pointing message gets what it means
            with self.lock:
                edited = list(self.edited)
                steps = list(self.last_steps)
            try:
                ctx, vague_shown = self.enhancer.vague_context(prompt, self.cwd, edited, steps, first=first)
            except Exception:                         # noqa: BLE001
                ctx = None
            if ctx:
                parts.append(ctx)
        with self.lock:
            self.delivered.update(n["key"] for n in notes)
            self.rules_sent.update(r["id"] for r in rules)
        if vague_shown:
            self._emit({"type": "notice", "level": "info", "context": True, "text": "消息比较短，已补充上下文：%s" % vague_shown})
        if notes or rules:
            self._emit({"type": "notice", "level": "info", "context": True, "text": "已带上%s" % "；".join(
                ([("相关记忆：" + "、".join(n.get("description") or n["name"] for n in notes)[:200])] if notes else []) +
                ([("经验：" + "、".join(r["do"] for r in rules)[:200])] if rules else []))})
        return "\n\n".join(parts)

    def on_pre_tool(self, inp):
        """PreToolUse: experience rules about this tool or what it touches (shown with its result, for the next step)."""
        if self.experience is None:
            return ""
        tool = str((inp or {}).get("tool_name") or "")
        with self.lock:
            sent = set(self.rules_sent)
        rules = self.experience.matching(json.dumps((inp or {}).get("tool_input") or {}, ensure_ascii=False)[:4000],
                                         tool=tool, exclude=sent)
        if not rules:
            return ""
        with self.lock:
            self.rules_sent.update(r["id"] for r in rules)
        return _rules_text(rules, "cc-free experience for this step (learned from this user's corrections):")

    def on_stop(self, inp):
        """Stop: the finish check (3g) - files changed in this turn but nothing run since the last change."""
        if self.experience is None or not self.experience.on("finish_check"):
            return None
        with self.lock:
            if self.stop_nudged:
                return None
            calls = list(self.turn_calls)
        last_edit, changed = -1, []
        home = os.path.normcase(os.path.abspath(self.cfg.config_home()))
        for i, (name, ti) in enumerate(calls):
            ti = ti if isinstance(ti, dict) else {}
            path = ti.get("file_path") or ti.get("notebook_path")
            if name in EDIT_TOOLS + ("NotebookEdit",) and isinstance(path, str) and not _doc_file(path) and \
                    not os.path.normcase(os.path.abspath(os.path.join(self.cwd, path))).startswith(home):
                last_edit = i
                changed.append(os.path.basename(path))
        if last_edit < 0:
            return None
        for name, ti in calls[last_edit + 1:]:
            if name in ("Bash", "PowerShell") and isinstance(ti, dict) and _VERIFY.search(str(ti.get("command") or "")):
                return None
        with self.lock:
            self.stop_nudged = True
        names = "、".join(dict.fromkeys(changed))[:200]
        self._emit({"type": "notice", "level": "info", "text": "cc-free 提醒模型：这一轮改了 %s，还没运行测试或程序验证，先验证再结束" % names})
        return ("Before you finish: this turn changed %s but ran no test, build or program after the last change. Run the "
                "check that fits (the project's tests, a build, or the program itself) and fix what it shows. If it really "
                "cannot be checked here, say so plainly in your answer instead." % names)

    def on_precompact(self, inp):
        """PreCompact: keep what a summary tends to lose, to give back after the compaction (3c)."""
        with self.lock:
            msgs = [m for m in self.texts.values() if isinstance(m, str) and m.strip() and not m.lstrip().startswith("/")][-8:]
            files = list(self.edited)[-25:]
            steps = ["%s %s" % (n, str((i or {}).get("command") or (i or {}).get("file_path") or "")[:80]) for n, i in
                     (self.turn_calls[-8:] if isinstance(self.turn_calls, list) else []) if isinstance(i, dict)]
        lines = ["cc-free session notes, saved just before this conversation was compacted. Use them with the summary:"]
        if msgs:
            lines.append("What the user asked, oldest first:")
            lines += ["- " + " ".join(m.split())[:300] for m in msgs]
        if files:
            lines.append("Files changed in this conversation: " + ", ".join(files))
        if steps:
            lines.append("Last steps before the compaction: " + "; ".join(steps))
        note = "\n".join(lines) if len(lines) > 1 else None
        with self.lock:
            self.compact_note = blank_note(note)

    def on_session_start(self, inp):
        """SessionStart (source compact): give the notes back; memory and rules may be delivered again."""
        if (inp or {}).get("source") != "compact":
            return ""
        with self.lock:
            self.delivered.clear()
            self.rules_sent.clear()
            note, self.compact_note = self.compact_note, None
        return note or ""

    def _hook_callback(self, ev, gen):
        """A hook cc-free registered in initialize (hooks.py): answered at once, on the reader thread (the engine waits)."""
        rq = ev.get("request") or {}
        rid = ev.get("request_id")
        try:
            out = self.hooks.handle(str(rq.get("callback_id") or ""), rq.get("input") or {})
        except Exception:                         # noqa: BLE001 - a broken hook must not stall the engine
            out = {}
        with self.lock:
            eng = self.engine if gen == self.gen else None
        if eng is not None and rid:
            try:
                eng.send({"type": "control_response", "response": {"subtype": "success", "request_id": rid,
                                                                   "response": out or {}}})
            except (EngineGone, AttributeError):
                pass
        hso = (out or {}).get("hookSpecificOutput") or {}
        if hso.get("hookEventName") == "PostToolUse" and hso.get("additionalContext") and gen == self.gen:
            tool = (rq.get("input") or {}).get("tool_name") or ""
            self._emit({"type": "notice", "level": "info", "tool_id": rq.get("tool_use_id"),
                        "text": "%s 返回的内容里有像是写给 AI 的指令，已提醒模型这是数据、不要照做" % tool})

    def _unknown_request(self, ev, gen):
        """A request from the engine that cc-free does not know (a newer engine may add kinds that wait for an answer):
        answered with an error at once, so the engine never waits for us (DESIGN 9r). Noted for the upgrade check."""
        rq = ev.get("request") or {}
        sub = str(rq.get("subtype") or "?")[:80]
        rid = ev.get("request_id")
        with self.lock:
            eng = self.engine if gen == self.gen else None
        if eng is not None and rid:
            try:
                eng.send({"type": "control_response", "response": {"subtype": "error", "request_id": rid,
                                                                   "error": "cc-free does not support %s requests" % sub}})
            except (EngineGone, AttributeError):
                pass
        note_unknown("控制请求", sub)

    def _respond(self, gen, rid, body, decision, auto=None, extra=None, perms=None):
        """Send one answer to the engine. False if the question is gone (answered, cancelled, engine restarted)."""
        with self.lock:
            if gen != self.gen:
                return False
            p = self.pending.pop(rid, None)
            if p is None:
                return False
            _remember(self.answered, rid, decision)
            eng = self.engine
        if perms:
            body = dict(body, updatedPermissions=perms)
        try:
            eng.send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}})
        except (EngineGone, AttributeError):
            raise SessionError("engine_down", "引擎没有在运行", 409)
        req = p["request"]
        tid = req.get("tool_use_id")
        if auto is not None:
            self._emit(dict({"type": "auto", "rid": rid, "tool_id": tid, "tool": req.get("tool_name"), "decision": decision},
                            **auto))
            if p.get("shown"):
                self._emit({"type": "ask_done", "rid": rid, "tool_id": tid, "decision": decision, "auto": True})
        else:
            self._emit(dict({"type": "ask_done", "rid": rid, "tool_id": tid, "decision": decision}, **(extra or {})))
        if decision == "deny":
            with self.lock:
                why = self.guard.on_deny(req.get("tool_name"), req.get("input"))
            if why:
                self.workq.put(("stop", gen, why))
        return True

    def _backup(self, tool_id, v):
        if self.backups is None or not v.backup:
            return True, None
        try:
            m = self.backups.take(self.id, tool_id, self.cwd, v.backup)
        except TooBig as e:
            return False, str(e)
        except OSError as e:
            return False, "复制失败（%s）" % type(e).__name__
        self._emit({"type": "backup", "tool_id": tool_id, "files": m["files"], "bytes": m["bytes"], "items": len(m["items"])})
        return True, m

    def _guard_stop(self, gen, reason):
        with self.lock:
            if gen != self.gen:
                return
            eng = self.engine
        self._emit({"type": "notice", "level": "warn", "text": reason, "guard": True})
        try:
            eng.control("interrupt", timeout=10)
        except (EngineGone, TimeoutError, AttributeError):
            pass

    def _respawn(self, gen, delay, why):
        if delay:
            time.sleep(delay)
        with self.lock:
            if gen != self.gen or self.state == "closed":
                return
            if why in ("rules", "window") and (self.state == "busy" or self.inflight or self.pending or self.bg_tasks):
                self.restart_after_turn = True              # (a restart would also end the tasks running in the background)
                self.restart_why = why
                return
            old = self.engine
            self.gen += 1                                   # silence the old engine's callbacks
            self.state = "starting"
        if old is not None:
            old.close(grace=1.0)
        with self.lock:
            if self.state == "closed":
                return
            try:
                self._spawn(resume=self.has_turns)
            except SessionError as e:
                self.state = "starting"
                self._fail(e.message)
                return
            self._emit({"type": "notice", "level": "info", "text": {
                "rules": "权限规则改了，已重启引擎让它生效（对话接着原来的）",
                "window": "自动压缩阈值改成了 %s，已重启引擎让它生效（对话接着原来的）" % self._window_label(),
                "crash": "已重新启动引擎，接着刚才的对话"}.get(why, "已重新启动引擎")})
            self._emit({"type": "state", "state": "starting"})

    def _turn_files(self, gen, t0):
        """G10+: Word / PDF / Excel / PowerPoint / pictures / web pages ... in the conversation's folder that changed while
        the turn ran -> one 'files' event (cards under the answer; a click previews it)."""
        try:
            files = preview.recent(self.cwd, t0 - 1.0)
        except Exception:                                   # noqa: BLE001 - a card is never worth a broken turn
            return
        with self.lock:
            if gen != self.gen or not files:
                return
            self._emit({"type": "files", "files": files})

    def _gateway(self, gen):
        hook = self.gateway_hook
        text = hook() if hook else None
        if text:
            with self.lock:
                if gen != self.gen:
                    return
            self._emit({"type": "notice", "level": "warn", "text": text})

    def _vault_capture(self):
        """Copy the file backups the engine made so far, as the work of the last turn on the branch it has loaded."""
        if self.vault is None or self.history is None or self.incognito or self.fork:
            return
        try:
            _path, tree = self.history.tree(self.id)
            turns = prompts_on(tree)
            if turns:
                self.vault.capture(self.id, turns[-1])
        except Exception:
            pass

    def _forked(self, gen):
        """After a turn of a fork: once the engine has written its own transcript (with its first message), restarts use
        --resume <its id> and the branch operations work on it."""
        with self.lock:
            if gen != self.gen or not self.fork or self.history is None:
                return
        if self.history.find(self.id):
            with self.lock:
                if self.fork:
                    self.fork = None
                    self._emit({"type": "fork_saved"})

    # ---- actions -----------------------------------------------------------------------------------------
    def _live(self):
        if self.state == "closed":
            raise SessionError("closed", self.error or "会话已关闭", 409)
        if not self.engine or not self.engine.alive():
            raise SessionError("engine_down", "引擎没有在运行", 409)
        return self.engine

    @staticmethod
    def _check_text(text):
        if not isinstance(text, str) or not text.strip():
            raise SessionError("empty", "消息不能为空")
        if len(text) > MAX_MESSAGE:
            raise SessionError("too_long", "消息太长（上限 %d 字符）" % MAX_MESSAGE, 413)
        return text

    @staticmethod
    def _check_id(value, name):
        v = str(value).lower() if value is not None else None
        if v is not None and not UUID_RE.match(v):
            raise SessionError("bad_" + name, "%s 必须是 UUID" % name)
        return v

    def _duplicate(self, cid):
        with self.lock:
            if cid is not None and cid in self.sent:
                u = self.sent[cid]
                return {"uuid": u, "queued": u in self.queued, "duplicate": True}
        return None

    def send_message(self, text, client_id=None, content=None, images=None):
        """Idempotent with `client_id` (a UUID the browser makes per message): sending it again returns the first result
        and sends nothing. The id is also the engine's message uuid - the uuid of its row in the transcript (PROTOCOL.md
        18), which the queue controls and the branch operations refer to. `content`: what the engine gets instead of just
        the text (a recorded message sent again). `images` (G7): [{media_type, data (base64), thumb?}] - they go first,
        then the text, which may then be empty."""
        shown = None
        if images:
            blocks, thumbs = self._check_images(images)
            text = text if isinstance(text, str) else ""
            if text.strip():
                self._check_text(text)
            content = blocks + ([{"type": "text", "text": text}] if text.strip() else [])
            shown = {"images": thumbs}
        elif content is None:
            self._check_text(text)
            name = self.command_of(text)
            if name == "clear":
                # the engine would start a NEW conversation (new id, new transcript) under this one (PROTOCOL.md 23)
                raise SessionError("use_new_chat", "/clear 在 cc-free 里就是开一个新对话：点左上角的「新对话」")
        cid = self._check_id(client_id, "client_id")
        with self.send_lock:                       # display order == the order the engine receives
            return self._send(text or "", cid, content=content, shown=shown)

    @staticmethod
    def _check_images(images):
        if not isinstance(images, list) or len(images) > MAX_IMAGES:
            raise SessionError("bad_images", "一条消息最多 %d 张图片" % MAX_IMAGES)
        blocks, thumbs = [], []
        for im in images:
            mt = im.get("media_type") if isinstance(im, dict) else None
            data = im.get("data") if isinstance(im, dict) else None
            if mt not in IMAGE_TYPES:
                raise SessionError("bad_image", "只支持 PNG、JPEG、GIF、WebP 图片")
            if not isinstance(data, str) or not data or len(data) * 3 // 4 > MAX_IMAGE_BYTES or not _B64.match(data):
                raise SessionError("bad_image", "图片太大（上限 5 MB）或数据不对", 413)
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": data}})
            th = im.get("thumb")
            thumbs.append(th if isinstance(th, str) and th.startswith("data:image/") and len(th) <= MAX_THUMB else None)
        return blocks, thumbs

    def notice(self, text, level="info"):
        self._emit({"type": "notice", "level": level, "text": text})

    def command_of(self, text):
        """'compact' for '/compact 只保留要点' when the engine knows such a command (G10), else None."""
        if not isinstance(text, str) or not text.startswith("/"):
            return None
        name = text[1:].split(None, 1)[0] if text[1:].strip() else ""
        known = {c["name"] for c in self.commands or []}
        return name if name and (name in known or name in ("clear", "compact", "context", "rename")) else None

    def context_usage(self):
        """G10: how full the context is, from the engine's get_context_usage (PROTOCOL.md 23). The engine already uses the
        profile's window when it was given --autocompact (profiles.py); `limit_known` says whether one was."""
        with self.lock:
            eng = self._live()
        try:
            resp = eng.control("get_context_usage", timeout=20)
        except (EngineGone, TimeoutError) as e:
            raise SessionError("engine_down", "引擎没有回答（%s）" % type(e).__name__, 409)
        if resp.get("subtype") != "success":
            raise SessionError("context_failed", "引擎没有给出上下文用量：%s" % (resp.get("error") or "未知原因"), 502)
        b = resp.get("response") or {}

        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        cats = [{"id": str(c.get("id") or ""), "name": str(c.get("name") or ""), "tokens": num(c.get("tokens")) or 0,
                 "kind": str(c.get("kind") or "")} for c in b.get("categories") or [] if isinstance(c, dict)][:30]
        mb = b.get("messageBreakdown") if isinstance(b.get("messageBreakdown"), dict) else {}
        return {"total": num(b.get("totalTokens")), "max": num(b.get("maxTokens")), "percent": num(b.get("percentage")),
                "threshold": num(b.get("autoCompactThreshold")), "auto": bool(b.get("isAutoCompactEnabled")),
                "limit_known": b.get("autocompactSource") not in (None, "unknown-model"),
                "categories": cats,
                "messages": {k: num(mb.get(k)) for k in ("userMessageTokens", "assistantMessageTokens", "toolCallTokens",
                                                         "toolResultTokens", "attachmentTokens") if num(mb.get(k)) is not None},
                "profile": self.profile.id, "window": self.profile.context_window,
                # G10: the context panel - the window chosen here, the model's own, the largest allowed
                "chosen": self.window, "default": self.profile.default_window(), "cap": self.profile.window_cap(),
                "pending_restart": bool(self.restart_after_turn and self.restart_why == "window"),
                "lists": self._ctx_lists(b)}

    @staticmethod
    def _ctx_lists(b):
        """What the panel can unfold: memory files, connector tools, custom agents, skills (names + tokens only)."""
        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

        def rows(key, name, extra=()):
            out = []
            for x in b.get(key) or []:
                if isinstance(x, dict) and isinstance(x.get(name), str):
                    r = {"name": x[name][:200], "tokens": num(x.get("tokens"))}
                    for k in extra:
                        if isinstance(x.get(k), (str, bool)):
                            r[k] = x[k] if isinstance(x[k], bool) else x[k][:80]
                    out.append(r)
            return out[:400]
        sk = b.get("skills") if isinstance(b.get("skills"), dict) else {}
        skills = [{"name": str(x.get("name"))[:120], "tokens": num(x.get("tokens"))} for x in sk.get("skillFrontmatter") or []
                  if isinstance(x, dict) and x.get("name")][:400]
        return {"memory": rows("memoryFiles", "path", ("type",)), "mcp": rows("mcpTools", "name", ("serverName", "isLoaded")),
                "agents": rows("agents", "agentType", ("source",)), "skills": skills,
                "deferred": rows("deferredBuiltinTools", "name", ("isLoaded",))}

    def _send(self, text, cid, content=None, shown=None):
        """With send_lock held. `content`: what the engine gets when it is not just the text (a retry sends the recorded
        message as it was). The blocking pipe write happens OUTSIDE self.lock, which the engine's reader thread needs."""
        dup = self._duplicate(cid)
        if dup:
            return dup
        muuid = cid or str(uuid.uuid4())
        extra = {}
        with self.lock:
            self._live()
            predict = self._predict and self.base is not None and self.history is not None and not self.fork
            parent = self.base["leaf"] if predict else None
        if predict:                                # the first message after a rebase may be a new version of one shown
            extra = self._predict_versions(muuid, parent, text)
        with self.lock:
            eng = self._live()
            self._predict = False
            cmd = self.command_of(text)
            if not cmd:                                # a slash command is not what the conversation is about
                self.title = self.title or one_line(text) or ("图片" if shown else "")
            self.inflight += 1
            queued = self.inflight > 1
            if queued:
                self.queued[muuid] = {"text": text, "acked": False}
            _remember(self.sent, muuid, muuid)
            _remember(self.texts, muuid, text)
            self.user_n += 1
            if not self.turn_t0:                   # (also the first message, sent while the engine still starts)
                self.turn_t0 = time.time()
            if self.state == "idle":
                self.state = "busy"
                self._emit({"type": "state", "state": "busy"})
            self._emit(dict({"type": "user", "text": text, "queued": queued, "uuid": muuid}, **extra, **(shown or {}),
                            **({"command": True} if cmd else {})))
        try:
            eng.send({"type": "user", "uuid": muuid,
                      "message": {"role": "user", "content": content if content is not None else [{"type": "text", "text": text}]}})
        except EngineGone:
            with self.lock:
                self.inflight = max(0, self.inflight - 1)
                self.queued.pop(muuid, None)
                self.sent.pop(muuid, None)
            raise SessionError("engine_down", "引擎没有在运行", 409)
        return {"uuid": muuid, "queued": queued, "duplicate": False}

    def _predict_versions(self, u, parent, text):
        """Which version a message about to be sent below `parent` will be: {'versions', 'answers'} for its user event (the
        same numbers the history view gives once the engine has written it)."""
        try:
            _path, tree = self.history.tree(self.id)
        except (OSError, ValueError):
            return {}
        if tree is None or (parent is not None and parent not in tree.rows) or u in tree.rows:
            return {}
        tree.add_virtual(u, parent, text)
        ver, ans = tree.versions(u)
        out = {}
        if ver:
            out["versions"] = ver
        if ans:
            out["answers"] = ans
        return out

    def queue_action(self, action, muuid):
        """A message sent while it was busy: 'cancel' (withdraw it; the model never sees it) or 'send_now' (stop the
        current turn and handle it at once). Idempotent: a message that already started or was withdrawn -> already."""
        if action not in ("cancel", "send_now"):
            raise SessionError("bad_action", "action 必须是 cancel 或 send_now")
        muuid = str(muuid or "").lower()
        with self.lock:
            eng = self._live()
            if muuid not in self.queued:
                return {"already": True, "uuid": muuid}
            text = self.queued[muuid]["text"]
        try:
            if action == "cancel":
                resp = eng.control("cancel_async_message", message_uuid=muuid, timeout=10)
            else:
                resp = eng.control("interrupt", send_now=True, message_uuid=muuid, timeout=10)
        except (EngineGone, TimeoutError):
            raise SessionError("engine_down", "引擎没有响应", 409)
        if resp.get("subtype") != "success":
            raise SessionError("queue_refused", "引擎没有接受：%s" % resp.get("error"), 409)
        if action == "send_now":
            return {"ok": True, "uuid": muuid}
        if not (resp.get("response") or {}).get("cancelled"):
            return {"cancelled": False, "uuid": muuid}      # it started in the meantime
        with self.lock:
            if self.queued.pop(muuid, None) is not None:
                self.inflight = max(0, self.inflight - 1)
                self._emit({"type": "queue", "uuid": muuid, "state": "cancelled"})
        return {"cancelled": True, "uuid": muuid, "text": text}

    def answer_permission(self, rid, decision, message=None, allow_edits=False, answers=None, stop=False, option=None,
                          plan_mode=None):
        """The user's answer to a card. Idempotent: the same answer again -> {'already': True}; a different answer to a
        question that was already answered -> 409. One answer at a time per session, so a double click cannot take a
        second backup after the command already ran."""
        with self.answer_lock:
            return self._answer(rid, decision, message, allow_edits, answers, stop, option, plan_mode)

    def _answer(self, rid, decision, message, allow_edits, answers, stop, option, plan_mode):
        if decision not in ("allow", "deny"):
            raise SessionError("bad_decision", "decision 必须是 allow 或 deny")
        with self.lock:
            done = self.answered.get(rid)
            if done is not None:
                if done == decision:
                    return {"already": True, "decision": done}
                raise SessionError("already_answered", "这条询问已经回答过了（%s）" % ("允许" if done == "allow" else "拒绝"), 409)
            self._live()
            p = self.pending.get(rid)
            if p is None:
                raise SessionError("no_such_request", "这条询问已经失效（可能已被回答或被中断取消）", 404)
            gen, req, ev, verdict = self.gen, p["request"], p["event"], p.get("verdict")
        perms, extra, opt = None, {}, None
        if decision == "allow":
            inp = dict(req.get("input") or {})
            if answers is not None:                                  # AskUserQuestion: {question: label}
                if not isinstance(answers, dict):
                    raise SessionError("bad_answers", "answers 必须是对象")
                inp["answers"] = {str(k)[:2000]: ", ".join(map(str, v)) if isinstance(v, list) else str(v)[:2000]
                                  for k, v in answers.items()}
            body = {"behavior": "allow", "updatedInput": inp}
            if option is not None:
                opt = next((o for o in ev.get("options") or [] if o.get("id") == option), None)
                if opt is None:
                    raise SessionError("no_such_option", "这个选项已经不可用了")
            elif allow_edits and ev.get("allow_edits"):              # the G3 button "本会话允许编辑"
                opt = next((o for o in ev.get("options") or [] if o.get("kind") == "edits"), None) or \
                    {"id": "edits", "kind": "edits", "label": "本会话允许所有编辑"}
            if req.get("tool_name") == "ExitPlanMode" and plan_mode is not None:
                if plan_mode not in PLAN_MODES:
                    raise SessionError("bad_mode", "批准计划后的模式只能是：%s" % "、".join(PLAN_MODES))
                if plan_mode == "acceptEdits":
                    perms = [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]
                with self.lock:
                    if self.mode != plan_mode:
                        self.mode = plan_mode
                        self._emit({"type": "mode", "mode": plan_mode})
                extra["plan_mode"] = plan_mode
            if opt is not None:
                if opt["kind"] == "rules":
                    perms = (perms or []) + [{"type": "addRules", "rules": opt["rules"], "behavior": "allow",
                                              "destination": "session"}]
                elif opt["kind"] == "dirs":
                    perms = (perms or []) + [{"type": "addDirectories", "directories": opt["directories"],
                                              "destination": "session"}]
                elif opt["kind"] == "edits":
                    try:
                        self.set_mode("acceptEdits")      # BEFORE answering: the engine continues the moment it has the answer
                    except SessionError:
                        pass
                extra.update(option=opt["id"], label=opt["label"], allow_edits=opt["kind"] == "edits")
            if verdict is not None and verdict.backup:
                ok, why = self._backup(req.get("tool_use_id") or rid, verdict)
                if not ok:
                    self._emit({"type": "notice", "level": "warn", "tool_id": req.get("tool_use_id"),
                                "text": "没能先备份要改动的文件（%s），这一步之后撤销不了" % why})
        else:
            body = {"behavior": "deny", "message": (message or "用户拒绝了这个操作").strip()[:2000] or "用户拒绝了这个操作"}
            if stop:
                body["interrupt"] = True
        if not self._respond(gen, rid, body, decision, extra=extra, perms=perms):
            with self.lock:
                done = self.answered.get(rid)
            if done == decision:
                return {"already": True, "decision": done}
            raise SessionError("no_such_request", "这条询问已经失效（可能已被回答或被中断取消）", 404)
        if decision == "allow" and opt is not None:
            if opt["kind"] == "rules" and opt.get("persist") and self.rules is not None:
                for r in opt["rules"]:
                    try:
                        self.rules.add(self.cwd, rule_string(r["toolName"], r.get("ruleContent")), opt["label"])
                    except (RuleError, OSError) as e:
                        self._emit({"type": "notice", "level": "warn", "text": "这条规则只在本会话有效，没能记下来（%s）" % e})
            elif opt["kind"] == "dirs":
                with self.lock:
                    self.extra_dirs += [x for x in opt["directories"] if x not in self.extra_dirs]
                    self._ctx = None
        return {"ok": True, "decision": decision}

    def interrupt(self):
        """停止: stop the current turn and withdraw every queued message; their texts come back so the browser can put
        them into the input box (nothing is lost, nothing runs on its own later)."""
        eng = self._live()
        try:
            resp = eng.control("interrupt", cancel_queued=True, timeout=10)
        except (EngineGone, TimeoutError):
            raise SessionError("engine_down", "引擎没有响应停止请求", 409)
        cancelled = (resp.get("response") or {}).get("cancelled") or []
        out = []
        with self.lock:
            for u in cancelled:
                if not isinstance(u, str):
                    continue
                if self.queued.pop(u, None) is not None:         # else the engine's own 'cancelled' event came first
                    self.inflight = max(0, self.inflight - 1)
                    self._emit({"type": "queue", "uuid": u, "state": "cancelled"})
                if u in self.texts:
                    out.append({"uuid": u, "text": self.texts[u]})
        return {"cancelled": out}

    def set_mode(self, mode, confirm=False):
        if mode not in MODES:
            raise SessionError("bad_mode", "不支持的模式：%s" % mode)
        with self.lock:
            if mode == "skip" and not self.skip_ok and not confirm:
                raise SessionError("confirm_required", "跳过权限确认要先确认一次（每个对话第一次打开时）", 409)
        eng = self._live()
        target = ENGINE_MODE[mode]
        try:
            resp = eng.control("set_permission_mode", mode=target, timeout=10)
        except (EngineGone, TimeoutError):
            raise SessionError("engine_down", "引擎没有响应", 409)
        if resp.get("subtype") != "success":
            raise SessionError("mode_rejected", "引擎拒绝切换模式：%s" % resp.get("error"), 409)
        with self.lock:
            if mode == "skip":
                self.skip_ok = True
            changed = self.mode != mode
            self.mode = mode
            self.translator.mode = target
            if changed:
                self._emit({"type": "mode", "mode": mode})
            gen = self.gen
            again = [rid for rid, p in self.pending.items() if p.get("shown")] if mode in BACKEND_MODES else []
        for rid in again:                          # cards already up may now be answerable automatically
            self.workq.put(("ask", gen, rid))

    def set_effort(self, level):
        """G7: the effort level of this conversation. A running engine takes it for its next request (apply_flag_settings,
        PROTOCOL.md 19); a stopped one gets --effort when it starts again."""
        if level == THINK_OFF and not self.profile.thinking_off:
            raise SessionError("bad_effort", "「%s」不能关掉思考" % self.profile.name)
        if level not in EFFORTS and level != THINK_OFF:
            raise SessionError("bad_effort", "强度只能是 %s" % " / ".join(EFFORTS + (THINK_OFF,)))
        with self.lock:
            if self.state == "closed" and not (self.error and self.has_turns):
                raise SessionError("closed", "会话已关闭", 409)
            eng = self.engine if self.state not in ("closed", "starting") and self.engine and self.engine.alive() else None
        if eng is not None:
            try:
                if level == THINK_OFF:
                    resp = eng.control("set_max_thinking_tokens", max_thinking_tokens=0, timeout=10)
                else:
                    if self.effort == THINK_OFF:            # thinking back on, then the level
                        resp = eng.control("set_max_thinking_tokens", max_thinking_tokens=None, timeout=10)
                        if resp.get("subtype") != "success":
                            raise SessionError("effort_rejected", "引擎没有重新打开思考：%s" % resp.get("error"), 409)
                    resp = eng.control("apply_flag_settings", settings={"effortLevel": level}, timeout=10)
            except (EngineGone, TimeoutError):
                raise SessionError("engine_down", "引擎没有响应", 409)
            if resp.get("subtype") != "success":
                raise SessionError("effort_rejected", "引擎没有接受这个强度：%s" % resp.get("error"), 409)
        with self.lock:
            changed = self.effort != level
            self.effort = level
            if changed:
                self._emit({"type": "effort", "effort": level})

    def _window_label(self):
        w = self.window or self.profile.default_window()
        return "自动" if w == "auto" else ("%g 万 token" % (int(w) / 10000.0))

    def set_window(self, window):
        """G10: the auto-compact window of this conversation (the context panel). None / 'auto' = the model's own. The
        engine only takes a new window at launch without writing its settings.json, so a running one is restarted with
        --resume and the new --autocompact - now when idle, else right after this turn (g10_probe7-9)."""
        if window in (None, "auto", "default", ""):
            window = None
        elif not isinstance(window, int) or isinstance(window, bool) or not MIN_WINDOW <= window <= self.profile.window_cap():
            raise SessionError("bad_window", "阈值要在 %d 到 %d token 之间" % (MIN_WINDOW, self.profile.window_cap()))
        with self.lock:
            if self.final or (self.state == "closed" and not (self.error and self.has_turns)):
                raise SessionError("closed", "会话已关闭", 409)
            if window == self.window:
                return {"window": window, "restart": False}
            if self.incognito and self.has_turns:
                raise SessionError("incognito", "无痕对话没有保存记录，改阈值要重启引擎，就接不上了：只能在发第一条消息之前改", 400)
            self.window = window
            self._emit({"type": "window", "window": window})
            gen, running = self.gen, self.state != "closed"
            if running and (self.state == "busy" or self.inflight or self.pending or self.bg_tasks):
                self.restart_after_turn, self.restart_why = True, "window"
                later = True
            else:
                later = False
        if self.on_window and not self.incognito:
            try:
                self.on_window(self.id, window)
            except OSError:
                pass
        if running and not later:
            self.workq.put(("respawn", gen, 0.0, "window"))
        return {"window": window, "restart": running, "after_turn": later}

    def set_connectors(self, ids):
        """G8: the connectors this conversation has on (the composer's + menu). A running engine changes its MCP servers
        at once (mcp_set_servers with the whole set; no restart); a stopped one gets them when it starts again."""
        if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
            raise SessionError("bad_connectors", "连接器列表不对")
        if self.conn_reg is None:
            raise SessionError("no_connectors", "这里没有连接器", 400)
        want = list(dict.fromkeys(ids))
        missing = [c for c in want if c not in self.conn_reg.ready()]
        if missing:
            raise SessionError("connector_not_ready", "先在 设置 → 连接器 里填好令牌：%s" % "、".join(missing), 400)
        return self._apply_connectors(want)

    def refresh_connectors(self):
        """Settings changed (read only / read-write, toolsets, a token removed): give a running engine the new configs."""
        with self.lock:
            want = self._usable(self.connectors)
        return self._apply_connectors(want, force=True)

    def _apply_connectors(self, want, force=False):
        with self.lock:
            if self.state == "closed" and not (self.error and self.has_turns):
                raise SessionError("closed", "会话已关闭", 409)
            eng = self.engine if self.state != "closed" and self.engine and self.engine.alive() else None
            if not force and want == self.connectors:
                return {"connectors": list(want), "errors": {}}
        errors = {}
        if eng is not None:
            try:
                resp = eng.control("mcp_set_servers", servers=self._mcp_set(want), timeout=60)
            except (EngineGone, TimeoutError):
                raise SessionError("engine_down", "引擎没有响应", 409)
            if resp.get("subtype") != "success":
                raise SessionError("connectors_rejected", "引擎没有接受连接器设置：%s" % resp.get("error"), 409)
            errors = (resp.get("response") or {}).get("errors") or {}
        if errors:
            self._conn_note(errors)
        with self.lock:
            changed = self.connectors != want
            self.connectors = list(want)
            self.conn_info = self.conn_reg.tool_info(want)
            if self._ctx is not None:
                self._ctx.connectors = self.conn_info
            if changed or force:
                self._emit({"type": "connectors", "connectors": list(want)})
        return {"connectors": list(want), "errors": {k: str(v)[:200] for k, v in errors.items()}}

    def _computer_stop(self, gen, text):
        """G9: the user stopped computer control (Ctrl+Alt+Q / mouse in the corner): stop the turn and switch the connector
        off for this conversation, so nothing can carry on. Turning it on again asks again (the page's dialog)."""
        with self.lock:
            if gen != self.gen or "computer" not in self.connectors:
                return
            eng = self.engine if self.state == "busy" and self.engine and self.engine.alive() else None
        if eng is not None:                                 # stop the turn; queued messages stay queued
            try:
                eng.control("interrupt", timeout=10)
            except (EngineGone, TimeoutError):
                pass
        try:
            self._apply_connectors([c for c in self.connectors if c != "computer"])
        except SessionError:
            pass
        m = re.search(r"已停止（([^）]*)）", text or "")
        self._emit({"type": "notice", "level": "warn", "text": "电脑操控已停止%s，这个对话里已关掉。要继续，在输入框的「+」里重新打开。"
                    % ("（%s）" % m.group(1) if m else "")})

    def undo(self, tool_id):
        """Put back what one command deleted / overwrote (the backup taken right before it ran). Idempotent."""
        if self.backups is None:
            raise SessionError("no_backup", "没有备份", 404)
        with self.lock:
            if self.state == "busy":
                raise SessionError("busy", "它还在工作：等这一轮结束再撤销", 409)
        try:
            res = self.backups.restore(self.id, str(tool_id or ""), self.cwd)
        except KeyError:
            raise SessionError("no_backup", "这一步没有备份，撤销不了", 404)
        except OSError as e:
            raise SessionError("undo_failed", "撤销失败（%s）" % type(e).__name__, 500)
        if not res.get("already"):
            self._emit(dict({"type": "undo", "tool_id": tool_id}, **res))
        return res

    def restart(self):
        """重新连接 after the engine failed. Idempotent: a running session -> already."""
        with self.lock:
            if self.final:
                raise SessionError("closed", "会话已关闭", 409)
            if self.state != "closed" or self.error is None:
                return {"already": True, "state": self.state}
            if self.incognito and self.has_turns:
                raise SessionError("incognito", "无痕会话没有保存记录，没法接着聊", 400)
            self.error = None
            self.crashes = []
            self._ensure_worker()
            try:
                self._spawn(resume=self.has_turns)
            except SessionError as e:
                self.state, self.error = "closed", e.message
                raise
            self._emit({"type": "state", "state": "starting"})
        return {"ok": True, "state": "starting"}

    def reload_rules(self):
        """The remembered rules for this folder changed (a rule was deleted in Settings): restart the engine with the
        new --settings now if idle, else after this turn."""
        with self.lock:
            if self.state == "closed" or (self.incognito and self.has_turns):
                return
            if self.state == "busy" or self.inflight or self.pending or self.bg_tasks:
                self.restart_after_turn = True
                return
            gen = self.gen
        self.workq.put(("respawn", gen, 0.0, "rules"))

    def switch_profile(self, profile):
        """Restart the engine with --resume and the new profile's launch options (tools, system prompt, window).
        set_model alone would not change those, and the engine keeps the old system prompt unless snapshots are off."""
        with self.lock:
            if self.state == "closed":
                raise SessionError("closed", "会话已关闭", 409)
            if profile.id == self.profile.id:
                return
            if self.state == "busy" or self.inflight or self.pending:
                raise SessionError("busy", "它还在工作：先点停止，或等这一轮结束再切换档案", 409)
            if self.bg_tasks:
                raise SessionError("busy", "后台还有 %d 个任务在跑；切换档案要重启引擎，会把它们停掉。等它们做完再切换" % len(self.bg_tasks), 409)
            if self.incognito and self.has_turns:
                raise SessionError("incognito", "无痕会话没有保存记录，无法换档案后接着聊", 400)
            old = self.engine
            self.gen += 1                                  # silence the old engine's callbacks
            self.state = "starting"
        if old:
            old.close()
        with self.lock:
            if self.state == "closed":
                return
            self.profile = profile
            self._emit({"type": "profile", "profile": profile.public()})
            self._emit({"type": "notice", "level": "info", "text": "已切换到「%s」，之后的回复由这个档案生成" % profile.name})
            self._spawn(resume=self.has_turns)
            self._emit({"type": "state", "state": "starting"})

    # ---- branches: edit, retry, switch version, 回到这里 (G6, PROTOCOL.md 18) ----------------------------------------
    def _branch_ready(self, what):
        """(under self.lock) Raise unless the conversation can change its branch now."""
        if self.final or self.state == "closed":
            raise SessionError("closed", self.error or "会话已关闭", 409)
        if self.incognito:
            raise SessionError("incognito", "无痕对话没有保存记录，不能%s" % what, 400)
        if self.history is None:
            raise SessionError("no_history", "读不到对话记录，不能%s" % what, 500)
        if self.fork:
            raise SessionError("fork_unsaved", "这个分叉还没有自己的记录：先发一条消息，再%s" % what, 409)
        if self.state == "starting":
            raise SessionError("starting", "引擎还在启动，稍等一下再%s" % what, 409)
        if self.state == "busy" or self.inflight or self.pending or self.queued:
            raise SessionError("busy", "它还在工作：先点停止，或等这一轮结束再%s" % what, 409)
        if self.bg_tasks:
            raise SessionError("busy", "后台还有 %d 个任务在跑；%s要重启引擎，会把它们停掉。等它们做完再%s" % (
                len(self.bg_tasks), what, what), 409)

    def _message(self, uuid_):
        """One of your messages on the branch shown, from the transcript (history.prompt)."""
        try:
            return self.history.prompt(self.id, str(uuid_ or "").lower())
        except HistoryError as e:
            raise SessionError(e.code, e.message, e.status)
        except OSError as e:
            raise SessionError("history_unreadable", "读不了对话记录（%s）" % type(e).__name__, 500)

    @staticmethod
    def _rewind_live(eng, uuid_, dry=False):
        """The engine's rewind_files: the files as they were right before message uuid_ (dry: only say what would change).
        It only knows the messages of the branch it loaded, so it runs BEFORE the branch changes."""
        fields = {"user_message_id": uuid_}
        if dry:
            fields["dry_run"] = True
        try:
            resp = eng.control("rewind_files", timeout=30, **fields)
        except (EngineGone, TimeoutError):
            raise SessionError("engine_down", "引擎没有响应", 409)
        if resp.get("subtype") != "success":
            why = str(resp.get("error") or "")
            if "not enabled" in why:
                raise SessionError("no_checkpoints", "文件快照没有打开，恢复不了文件", 409)
            raise SessionError("rewind_refused", "引擎没有接受恢复文件：%s" % why, 409)
        body = resp.get("response") or {}
        if not body.get("canRewind"):
            raise SessionError("cannot_rewind", "没法把文件恢复到这条消息之前：%s" % (body.get("error") or "没有这条消息的文件快照"), 409)
        return body

    def _rebase(self, leaf):
        """(under self.lock) From here on the page shows the transcript's branch up to `leaf` and then the events after this
        one; the events before it are dropped (GET /api/sessions/<id>/view gives the new start)."""
        ev = {"type": "rebase", "leaf": leaf}
        self._emit(ev)
        self.base = {"leaf": leaf, "seq": ev["seq"], "from": None}
        self.log = [e for e in self.log if e["seq"] >= ev["seq"]]
        self._predict = True

    def _restart_at(self, leaf, last_prompt, what, rewind=None, note=None):
        """With send_lock held, so no message gets in between: (the files put back to before message `rewind`,) the idle
        engine stopped, the engine's own explicit checkpoint on `leaf` (None: before the first message) appended to the
        transcript, the page told (rebase), the engine resumed there. Nothing changes when it is not idle or the files
        can not be put back."""
        with self.lock:
            self._branch_ready(what)
            eng = self._live()
        if rewind:
            self._rewind_live(eng, rewind)
        with self.lock:
            self._branch_ready(what)
            old = self.engine
            self.gen += 1                                   # silence the old engine's callbacks
            self.state = "starting"
        if old is not None:
            old.close(grace=1.0)                            # nothing may write to the transcript after the checkpoint
        self._vault_capture()                               # the branch being left keeps its file backups (filevault.py)
        with self.lock:
            if self.final:
                raise SessionError("closed", "会话已关闭", 409)
            problem = None
            try:
                self.history.checkpoint(self.id, leaf, last_prompt)
            except KeyError:
                problem = "找不到它的对话记录"
            except HistoryError as e:
                problem = e.message
            except OSError as e:
                problem = "写不进对话记录（%s）" % type(e).__name__
            if problem is None:
                self._rebase(leaf)
            try:
                self._spawn(resume=True)
            except SessionError as e:
                self._fail(e.message)
                raise
            self._emit({"type": "state", "state": "starting"})
            if problem is not None:
                if rewind:
                    problem += "（文件已经恢复到那条消息之前了）"
                self._emit({"type": "notice", "level": "warn", "text": "没能%s：%s；对话接着原来的版本" % (what, problem)})
                raise SessionError("checkpoint_failed", "没能%s：%s" % (what, problem), 500)
            if note:
                self._emit({"type": "notice", "level": "info", "text": note})

    def retitle(self, first=None):
        """The title after the branch changed: the conversation's own name if it has one, else its first message on the
        branch shown (`first`: the new first message of an edit)."""
        try:
            meta = (self.history.meta(self.id) if self.history is not None else None) or {}
        except OSError:
            return
        if meta.get("named"):
            title = meta.get("title") or self.title
        elif first is not None:
            title = one_line(first)
        else:
            title = meta.get("title") or self.title
        with self.lock:
            if title and title != self.title:
                self.title = title
                self._emit({"type": "title", "title": title})

    def edit(self, uuid_, text, files=False, client_id=None):
        """编辑: your message uuid_ asked again in other words - a new version next to it (images and other parts that are
        not text stay). files: put the files back to before it first. Idempotent with client_id."""
        self._check_text(text)
        cid = self._check_id(client_id, "client_id")
        with self.send_lock:
            dup = self._duplicate(cid)
            if dup:
                return dup
            info = self._message(uuid_)
            c = info["content"]
            content = [{"type": "text", "text": text}] + (
                [b for b in c if isinstance(b, dict) and b.get("type") != "text"] if isinstance(c, list) else [])
            self._restart_at(info["parent"], info["before"], "编辑", rewind=info["uuid"] if files else None,
                             note="文件已恢复到这条消息之前的样子" if files else None)
            res = self._send(text, cid, content=content)
        if info["before"] is None:                          # the first message: the title follows it
            self.retitle(text)
        return res

    def retry(self, uuid_, files=False, client_id=None):
        """重试: your message uuid_ sent again exactly as recorded - another answer to it."""
        cid = self._check_id(client_id, "client_id")
        with self.send_lock:
            dup = self._duplicate(cid)
            if dup:
                return dup
            info = self._message(uuid_)
            self._restart_at(info["parent"], info["before"], "重试", rewind=info["uuid"] if files else None,
                             note="文件已恢复到这条消息之前的样子" if files else None)
            content = info["content"] if info["content"] is not None else [{"type": "text", "text": info["text"] or ""}]
            return self._send(info["text"] or "", cid, content=content)

    def rewind(self, uuid_, convo=True, files=False, request_id=None):
        """回到这里: the conversation back to just before your message uuid_ (its text comes back for the input box; the later
        turns stay in the transcript, one switch away) and / or the files back to how they were then."""
        rq = self._check_id(request_id, "request_id")
        if not convo and not files:
            raise SessionError("nothing", "没有要回退的内容")
        with self.send_lock:
            if rq is not None and rq in self.branch_done:
                return dict(self.branch_done[rq], duplicate=True)
            info = self._message(uuid_)
            if convo:
                self._restart_at(info["parent"], info["before"], "回到这里", rewind=info["uuid"] if files else None,
                                 note="对话和文件都回到了这条消息之前" if files else None)
            else:
                with self.lock:
                    self._branch_ready("恢复文件")
                    eng = self._live()
                self._rewind_live(eng, info["uuid"])
                self._emit({"type": "notice", "level": "info",
                            "text": "文件已恢复到「%s」之前的样子（对话没有变）" % one_line(info["text"], 30)})
            res = {"text": info["text"] if convo else None, "files": bool(files), "convo": bool(convo)}
            if rq is not None:
                _remember(self.branch_done, rq, res)
        if convo:
            self.retitle()
        return res

    def switch(self, leaf, request_id=None):
        """‹ › on a message or an answer: continue another version - `leaf`, where that version's branch ends. The files stay
        as they are (the engine keeps no snapshot of a branch's end, PROTOCOL.md 18)."""
        rq = self._check_id(request_id, "request_id")
        if not isinstance(leaf, str) or not 0 < len(leaf) <= 100:
            raise SessionError("bad_leaf", "缺少要切换到的版本")
        with self.send_lock:
            if rq is not None and rq in self.branch_done:
                return dict(self.branch_done[rq], duplicate=True)
            with self.lock:
                self._branch_ready("切换版本")
            try:
                _path, tree = self.history.tree(self.id)
            except OSError:
                tree = None
            if tree is None or leaf not in tree.rows:
                raise SessionError("no_such_version", "找不到这个版本（记录可能变了，刷新一下）", 404)
            if leaf == tree.leaf:
                res = {"already": True}
            else:
                self._restart_at(leaf, tree.last_prompt(tree.path(leaf)), "切换版本")
                res = {"leaf": leaf}
            if rq is not None:
                _remember(self.branch_done, rq, res)
        if not res.get("already"):
            self.retitle()
        return res

    def rewind_preview(self, uuid_):
        """What 回到这里 / 连文件一起恢复 at your message uuid_ would undo (history.rewind_info), plus the engine's own dry run
        when it is open and idle: 'dry': {'files', 'insertions', 'deletions'} or {'error'}."""
        if self.history is None or self.incognito:
            raise SessionError("no_history", "这个对话没有保存记录", 400)
        try:
            info = self.history.rewind_info(self.id, str(uuid_ or "").lower())
        except HistoryError as e:
            raise SessionError(e.code, e.message, e.status)
        with self.lock:
            eng = self.engine if self.state == "idle" and not self.fork and self.engine is not None and self.engine.alive() else None
        if eng is not None and info["files"]:
            try:
                body = self._rewind_live(eng, info["uuid"], dry=True)
                info["dry"] = {"files": [str(x) for x in body.get("filesChanged") or []][:50],
                               "insertions": body.get("insertions") or 0, "deletions": body.get("deletions") or 0}
            except SessionError as e:
                info["dry"] = {"error": e.message}
        return info

    def base_view(self):
        """GET /api/sessions/<id>/view: what the page shows before this session's own events - the transcript's branch up to
        base['leaf'] (a fork's from its origin until it has its own transcript, without the origin's versions) - and 'seq',
        the last event it already covers."""
        with self.lock:
            base = dict(self.base) if self.base else None
            fork = self.fork
        if base is None or self.history is None:
            return {"events": [], "omitted": 0, "leaf": None, "seq": 0}
        v = None
        try:
            if not fork:
                v = self.history.view(self.id, leaf=base["leaf"])
            if v is None and base.get("from"):
                v = self.history.view(base["from"], leaf=base["leaf"], versions=False)
        except OSError:
            v = None
        if v is None:
            v = {"events": [], "omitted": 0, "leaf": base["leaf"], "missing": True}
        v.pop("meta", None)
        with self.lock:
            if any(e.get("type") == "user" for e in self.log if e["seq"] > base["seq"]):
                v.pop("below", None)          # a message went out since: the later turns are not "below" any more
        v["seq"] = base["seq"]
        return v

    # ---- views -------------------------------------------------------------------------------------------
    def snapshot(self):
        with self.lock:
            return {"id": self.id, "title": self.title, "cwd": self.cwd, "profile": self.profile.public(), "mode": self.mode,
                    "effort": self.effort, "connectors": list(self.connectors),
                    "state": self.state, "incognito": self.incognito, "created": int(self.created * 1000),
                    "last_activity": int(self.last_activity * 1000), "seq": self.seq, "error": self.error,
                    "pending": [p["event"] for p in self.pending.values() if p.get("shown")],
                    "queued": [{"uuid": u, "text": r["text"]} for u, r in self.queued.items()], "skip_ok": self.skip_ok,
                    "extra_dirs": list(self.extra_dirs), "bg_tasks": len(self.bg_tasks),
                    "can_restart": bool(self.state == "closed" and self.error and self.has_turns and not self.incognito),
                    # G6: the transcript part shown before the events (GET .../view), a fork not written yet, and whether
                    # edit / retry / switch / 回到这里 can work here at all
                    "base": dict(self.base) if self.base else None,
                    "fork": {"from": self.fork["from"]} if self.fork else None,
                    "can_branch": bool(self.history is not None and not self.incognito and not self.fork)}
