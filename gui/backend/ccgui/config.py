"""Paths and switches. Nothing here reads endpoint.env: the backend never sees a key (the launcher and the gateway do)."""
import os
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Optional, Tuple

# The cc-free root: four levels up from this file (gui/backend/ccgui/config.py). On the Windows machine this is E:\cc-free.
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# Launch line verified in G0 (PROTOCOL.md section 1). The permission mode is inserted per session.
ENGINE_FLAGS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--replay-user-messages",
                "--permission-prompts", "host", "--permission-prompt-tool", "stdio")

# The five GUI modes (menu order 1-5). 'auto' (自动) and 'skip' (跳过权限确认) are answered by the backend's policy layer
# (policy.py) while the engine stays in its own 'manual' mode, so it keeps asking us and the guard rails stay in place:
# the engine's own 'auto' needs Anthropic's server, and its 'bypassPermissions' would stop asking altogether (G0, PROTOCOL 16).
MODES = ("auto", "default", "acceptEdits", "plan", "skip")
BACKEND_MODES = ("auto", "skip")
LAUNCH_MODE = {"auto": "manual", "default": "manual", "acceptEdits": "acceptEdits", "plan": "plan", "skip": "manual"}
ENGINE_MODE = {"auto": "default", "default": "default", "acceptEdits": "acceptEdits", "plan": "plan", "skip": "default"}
CYCLE_MODES = ("auto", "default", "acceptEdits", "plan")      # Shift+Tab; 'skip' has to be picked on purpose

# 2.1.328 keeps its task-list tools off for models it does not know (anything but older Claude models), unless the launch's
# allowed-tools list names one of them: that is the SDK's opt-in (PROTOCOL.md section 17). They never ask for permission;
# they only keep the model's own to-do list, which the 进度 panel turns into a progress bar.
TASK_TOOLS = "TaskCreate,TaskUpdate,TaskList,TaskGet"


@dataclass
class Config:
    root: str = ROOT
    work_dir: Optional[str] = None               # default working directory of a session
    profiles_file: Optional[str] = None
    bat: Optional[str] = None                    # Windows launcher (cc-free.bat -> cc-free.ps1)
    launcher_py: Optional[str] = None            # macOS / Linux launcher (cc-free.py), run with `python`
    gateway_script: Optional[str] = None
    gateway_port: int = 4010
    gateway_args: Tuple[str, ...] = ()           # extra arguments for the gateway script (tests)
    manage_gateway: bool = True                  # start the gateway when its port does not answer
    web_dir: Optional[str] = None                # static front-end files
    engine_argv_prefix: Optional[Tuple[str, ...]] = None   # tests: (python, mockclaude.py) instead of the launcher
    engine_env: dict = field(default_factory=dict)         # extra environment for engines (tests: CC_FREE_ENV / CC_FREE_HOME)
    file_checkpoints: bool = True                # engine file checkpoints, so files can be put back as they were at a message
    task_tools: bool = True                      # the engine's own task list (TaskCreate...), shown as the 进度 panel's bar
    home: Optional[str] = None                   # the engine's config dir (tests); default: what the launcher would choose
    engine_tmp: Optional[str] = None             # the engines' temp root; default %TEMP%\cc-free (see engine_tmpdir)
    max_sessions: int = 6
    init_timeout: float = 60.0
    python: str = sys.executable
    connector_urls: dict = field(default_factory=dict)     # G8 tests: {connector id: base url of a fake MCP server}
    computer_args: list = field(default_factory=list)      # G9 tests: extra computer_mcp.py arguments (a fake desktop)
    memory_helper: bool = True                   # the memory helper (memory.py); tests that count model requests turn it off
    memory_complete: Optional[object] = None     # tests: a fake memory model (profile, system, user, purpose) -> {ok, text, usage}
    auto_judge: bool = True                      # DESIGN 9t: 自动 asks a model about uncertain actions before showing a card
    judge_complete: Optional[object] = None      # tests: a fake judge model, same shape as memory_complete
    experience: bool = True                      # DESIGN 9u: memory delivery, experience, finish check, history tools
    experience_complete: Optional[object] = None # tests: a fake model for the experience learner
    enhance_complete: Optional[object] = None    # tests: a fake model for the prompt rewrite (DESIGN 9v)
    library_fetch: Optional[object] = None       # tests: (url, timeout) -> zip bytes instead of downloading (DESIGN 9w)
    search_post: Optional[object] = None         # tests: a fake search service (url, body, headers, timeout) -> dict
    search_get: Optional[object] = None          # tests: same for GET services (url, headers, timeout) -> dict

    def __post_init__(self):
        r = self.root
        self.work_dir = self.work_dir or os.path.join(r, "work")
        self.profiles_file = self.profiles_file or os.path.join(r, "profiles.json")
        self.bat = self.bat or os.path.join(r, "cc-free.bat")
        self.launcher_py = self.launcher_py or os.path.join(r, "cc-free.py")
        self.gateway_script = self.gateway_script or os.path.join(r, "gateway", "gateway.py")
        self.web_dir = self.web_dir or os.path.join(r, "gui", "web")

    def engine_prefix(self):
        """How an engine is started: through the launcher, which clears the environment, checks the endpoint and the
        egress guard, and only then runs claude. Windows: cmd.exe /c cc-free.bat (-> cc-free.ps1). macOS / Linux:
        python -I -X utf8 cc-free.py (it execs claude, so the engine keeps the launcher's pid and process group)."""
        if self.engine_argv_prefix:
            return list(self.engine_argv_prefix)
        if os.name == "nt":
            return ["cmd.exe", "/c", self.bat]
        return [self.python, "-I", "-X", "utf8", self.launcher_py]

    def engine_tmpdir(self):
        """Where the engines keep temporary files (a background agent's output, start-up probes): a folder of cc-free's
        own. The engine's default is %TEMP%\\claude, which the user's own Claude uses too (PROTOCOL.md section 17)."""
        return os.path.abspath(self.engine_tmp) if self.engine_tmp else os.path.join(tempfile.gettempdir(), "cc-free")

    def config_home(self):
        """The engine's config dir (CLAUDE_CONFIG_DIR), chosen exactly like the launcher does it (cc-free.ps1, step 4):
        %USERPROFILE%\\.cc-free, unless CC_FREE_HOME points inside the cc-free root. Transcripts live in <home>\\projects."""
        if self.home:
            return os.path.abspath(self.home)
        env = dict(os.environ)
        env.update(self.engine_env)
        want = env.get("CC_FREE_HOME")
        if want and self.inside_root(want):
            return os.path.abspath(want)
        return os.path.join(env.get("USERPROFILE") or os.path.expanduser("~"), ".cc-free")

    def gui_dir(self, *parts):
        """cc-free's own GUI data (permission rules, launch settings, backups): <config dir>\\gui. Never the project folder,
        never ~/.claude."""
        return os.path.join(self.config_home(), "gui", *parts)

    def keys_dir(self):
        """G7: one key file per provider typed into Settings (<config dir>\\keys\\<provider>.key). Written by modelcfg.py,
        read only by the gateway; the engine is denied this folder (policy.py)."""
        return os.path.join(self.config_home(), "keys")

    def gateway_admin_file(self):
        """Where the gateway leaves the token of its management interface (/_cc/*) when it starts."""
        return self.gui_dir("gateway-admin.json")

    def inside_root(self, path):
        """The launcher only honours a working directory inside the cc-free root (DESIGN section 7), so we enforce the same."""
        try:
            if os.name == "nt":
                full = os.path.normcase(os.path.abspath(path))
                base = os.path.normcase(os.path.abspath(self.root))
            else:                       # links resolved, and (macOS: APFS ignores case) folded - as cc-free.py does it
                fold = (lambda x: x.lower()) if sys.platform == "darwin" else (lambda x: x)
                full = fold(os.path.realpath(os.path.abspath(path)))
                base = fold(os.path.realpath(os.path.abspath(self.root)))
            return full == base or full.startswith(base + os.sep)
        except (TypeError, ValueError):
            return False
