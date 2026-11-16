"""Creates, finds and closes sessions; owns the profile table, the gateway supervisor, the remembered permission rules
(rules.py), the backups taken before risky commands (backup.py), the engine's transcripts (history.py) and where each fork
came from (branches.py).

G6: the branch operations of a conversation (POST /api/branch/<id>/<op>) go to its open session (session.py) or, when no
engine has it open, work on the recorded transcript: switch / 回到这里 write the engine's explicit checkpoint (and put the
files back with the engine's own --rewind-files); edit / retry do that and then continue it in a new engine. A fork is a new
session that the engine starts with --fork-session (PROTOCOL.md 18)."""
import collections
import os
import re
import subprocess
import threading
import time
import uuid

from . import policy
from .backup import BackupStore
from .filepick import FilePicker
from . import preview
from .sidebar import MIN_WINDOW, SidebarStore
from .branches import ForkStore
from .config import MODES
from .connectors import Connectors, ConnectorError
from .procs import WINDOWS, kill_tree, spawn_kw
from .filevault import FileVault, prompts_on
from .history import History, one_line
from .memory import MemoryService
from .autojudge import AutoJudge
from .experience import Experience
from .enhance import Enhancer
from .modelcfg import ModelConfig, ModelError
from .skills import Library
from .websearch import WebSearch
from .profiles import EFFORTS, THINK_OFF, load_profiles
from .rules import RuleError, RuleStore
from .rules import key as rule_key
from .session import Session, SessionError

GATEWAY_RECHECK = 60.0          # a failing turn checks the local gateway at most this often
MAX_CREATE_IDS = 100
REWIND_TIMEOUT = 90             # seconds for the engine's own --rewind-files (about 3 s normally)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BRANCH_OPS = ("switch", "edit", "retry", "rewind", "rewind_preview", "fork")


class SessionManager:
    def __init__(self, cfg, gateway=None):
        self.cfg = cfg
        self.gateway = gateway
        self.engines = None                     # 9r: engines.Engines, set by the server app (None in tests without one)
        self.next_engine = None
        self.sessions = {}
        self.lock = threading.RLock()
        self.create_lock = threading.Lock()          # one create at a time, so a retried create cannot open two engines
        self._stamp = None
        self.default_profile, self.profiles, self.problems = None, {}, []
        self.rules = RuleStore(cfg.gui_dir("permissions.json"))
        self.backups = BackupStore(cfg.gui_dir("backups"))
        self.history = History(cfg.config_home())    # the engine's transcripts (the server reads the same object)
        self.forks = ForkStore(cfg.gui_dir("branches.json"))
        self.sidebar = SidebarStore(cfg.gui_dir("sidebar.json"))       # G10: your own names and pins
        self.history.names = lambda: self.sidebar.all()[0]
        self.picker = FilePicker()                    # G10: the "@" file list
        self.vault = FileVault(cfg.config_home(), cfg.gui_dir("file-vault"))
        self.models = ModelConfig(cfg.profiles_file, cfg.keys_dir())     # G7: providers, models, keys (write-only)
        # G8: connectors (GitHub ...): options in gui\connectors.json, tokens write-only in keys\<id>.token
        self.connectors = Connectors(cfg.gui_dir("connectors.json"), cfg.keys_dir(), urls=cfg.connector_urls, python=cfg.python,
                                     computer_args=cfg.computer_args)
        # the memory helper (memory.py): after each turn a cheap model saves what is worth remembering, like Claude does
        self.memory = MemoryService(cfg, self.history, complete=getattr(cfg, "memory_complete", None),
                                    default_profile=lambda: self.default_profile)
        self.memory.notify = self._memory_notice
        # DESIGN 9t: in 自动 a model decides the actions the rules can not call routine (autojudge.py)
        self.judge = AutoJudge(cfg, complete=getattr(cfg, "judge_complete", None), default_profile=lambda: self.default_profile)
        # DESIGN 9u: experience (seed pack, learned rules) + memory delivery; learns with the memory helper's model
        # DESIGN 9v: the prompt rewrite (✨) and the context for vague messages; the rewrite uses the memory helper's model
        self.enhancer = Enhancer(cfg, self.history, complete=getattr(cfg, "enhance_complete", None),
                                 default_profile=lambda: self.memory.settings()["profile_used"])
        self.experience = Experience(cfg, self.history, complete=getattr(cfg, "experience_complete", None),
                                     default_profile=lambda: self.memory.settings()["profile_used"])
        # DESIGN 9w: skills and plugins (skills.py), the web search for models whose own WebSearch can not work
        self.library = Library(cfg, fetch=getattr(cfg, "library_fetch", None))
        self.websearch = WebSearch(cfg, post=getattr(cfg, "search_post", None), get=getattr(cfg, "search_get", None))
        self.created = collections.OrderedDict()     # create request id -> session id
        self._gw_checked = 0.0
        self.reload_profiles(force=True)
        threading.Thread(target=self._prune, daemon=True, name="prune-backups").start()

    def _prune(self):
        try:
            self.backups.prune()
        except Exception:                            # housekeeping only
            pass
        try:                                         # forks that never got their first message have no transcript
            keep = {r["id"] for r in self.history.list()}
            with self.lock:
                keep |= set(self.sessions)
            self.forks.prune(keep)
            self.vault.prune(keep)
        except Exception:
            pass

    # ---- profiles ----------------------------------------------------------------------------------------
    def reload_profiles(self, force=False):
        try:
            st = os.stat(self.cfg.profiles_file)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if force or stamp != self._stamp:
            self._stamp = stamp
            self.default_profile, self.profiles, self.problems = load_profiles(self.cfg.profiles_file, self.cfg.root)

    def default_effort(self):
        try:
            return self.models.view().get("default_effort") or "medium"
        except ModelError:
            return "medium"

    def effort(self, want):
        """The effort a new engine starts with: the one asked for, else the default from Settings."""
        return want if want in EFFORTS or want == THINK_OFF else self.default_effort()

    def profile_name(self, pid):
        p = self.profiles.get(pid)
        return p.name if p else None

    def profile(self, pid):
        self.reload_profiles()
        p = self.profiles.get(pid or self.default_profile)
        if p is None:
            raise SessionError("no_such_profile", "没有这个模型档案：%s" % pid, 404)
        return p

    # ---- sessions ----------------------------------------------------------------------------------------
    @staticmethod
    def _request_id(request_id):
        if request_id is None:
            return None
        rq = str(request_id).lower()
        if not UUID_RE.match(rq):
            raise SessionError("bad_request_id", "request_id 必须是 UUID")
        return rq

    def _created(self, rq):
        """(with create_lock) The session an earlier request with this id opened, or None."""
        if rq is None:
            return None
        with self.lock:
            return self.sessions.get(self.created.get(rq))

    def _note_created(self, rq, s):
        if rq is not None:
            with self.lock:
                self.created[rq] = s.id
                while len(self.created) > MAX_CREATE_IDS:
                    self.created.popitem(last=False)

    def create(self, profile_id=None, cwd=None, mode=None, incognito=False, resume=None, request_id=None, effort=None,
               connectors=None, window=None, engine=None):
        """Open a session. Idempotent with `request_id` (a UUID the browser makes per click): the same id again returns
        the session the first request opened instead of starting a second engine."""
        rq = self._request_id(request_id)
        with self.create_lock:
            s = self._created(rq)
            if s is None:
                if engine is not None:
                    if self.engines is None or not self.engines.is_installed(str(engine)):
                        raise SessionError("bad_engine", "引擎版本 %s 没有安装" % engine, 404)
                    if engine == self.engines.active():
                        engine = None
                self.next_engine = engine
                try:
                    s = self._create(profile_id, cwd, mode, incognito, resume, effort=effort, connectors=connectors,
                                     window=window)
                finally:
                    self.next_engine = None
                self._note_created(rq, s)
            return s

    def _create(self, profile_id, cwd, mode, incognito, resume, fork=None, effort=None, connectors=None, window=None):
        return self._open(*self._prepare(profile_id, cwd, mode, incognito, resume), fork=fork, effort=effort,
                          connectors=connectors, window=window)

    def _prepare(self, profile_id, cwd, mode, incognito, resume):
        """Every check before a session is opened (so a caller can change the transcript only once they passed)."""
        mode = mode or self.rules.default_mode()
        if mode not in MODES:
            raise SessionError("bad_mode", "不支持的模式：%s" % mode)
        if mode == "skip":
            raise SessionError("bad_mode", "不能直接以「跳过权限确认」新建对话：先建好对话，再从模式菜单里选它（会先确认一次）")
        prof = self.profile(profile_id)
        cwd = os.path.abspath(cwd or self.cfg.work_dir)
        if not self.cfg.inside_root(cwd):
            raise SessionError("bad_cwd", "工作目录必须在 %s 之内（启动器只认这个范围）" % self.cfg.root)
        # key files inside the project would leak: the engine runs grep -r / rg there without asking (PROTOCOL.md 16)
        why = policy.cwd_problem(policy.PolicyContext(cwd, self.cfg.root, self.cfg.config_home()), cwd)
        if why:
            raise SessionError("bad_cwd", "这个文件夹不能当工作目录：%s" % why)
        if not os.path.isdir(cwd):
            if os.path.normcase(cwd) == os.path.normcase(os.path.abspath(self.cfg.work_dir)):
                os.makedirs(cwd, exist_ok=True)                 # the default workspace is created on first use
            else:
                raise SessionError("bad_cwd", "目录不存在：%s" % cwd)
        if resume is not None:
            try:
                resume = str(uuid.UUID(str(resume)))
            except ValueError:
                raise SessionError("bad_session_id", "会话 id 不合法")
            with self.lock:
                if resume in self.sessions and self.sessions[resume].state != "closed":
                    raise SessionError("already_open", "这个会话已经打开了", 409)
        with self.lock:
            live = [s for s in self.sessions.values() if s.state != "closed"]
            if len(live) >= self.cfg.max_sessions:
                raise SessionError("too_many", "同时打开的会话太多了（上限 %d），先关掉几个" % self.cfg.max_sessions, 429)
        if self.gateway is not None and self.cfg.manage_gateway:
            st = self.gateway.ensure()
            if not st["up"]:
                raise SessionError("gateway_down", "本地网关没有起来：%s" % (st.get("error") or "未知原因"), 503)
        return prof, cwd, mode, incognito, resume

    def _open(self, prof, cwd, mode, incognito, resume, fork=None, effort=None, connectors=None, window=None):
        if not isinstance(connectors, list):                    # G8: a new conversation starts with the default ones
            try:
                connectors = self.connectors.defaults()
            except Exception:
                connectors = []
        s = Session(self.cfg, prof, cwd, mode=mode, incognito=bool(incognito), sid=resume, resume=resume is not None,
                    rules=self.rules, backups=self.backups, history=self.history, fork=fork, vault=self.vault,
                    effort=self.effort(effort), connectors=connectors, conn_reg=self.connectors)
        s.gateway_hook = self._gateway_hook
        if self.engines is not None:              # 9r: the trial of a newly switched-to version; a version for this one
            s.engine_hook = self.engines.record_start
            s.engine_of = self.engines.active
            s.engine_version = self.next_engine
        s.namer = self.profile_name
        s.on_title = self._engine_title
        s.on_turn_end = self.memory.turn_ended if self.cfg.memory_helper else None
        s.judge = self.judge if self.cfg.auto_judge else None
        s.experience = self.experience if self.cfg.experience else None
        s.enhancer = self.enhancer if self.cfg.experience else None
        s.library = self.library
        s.websearch = self.websearch
        try:
            s.native = not prof.legacy and self.models.protocol_of(prof.upstream) == "anthropic"
        except Exception:                             # noqa: BLE001 - an unreadable profiles.json: the converted path
            s.native = False
        # G10: the auto-compact window chosen in the context panel - asked for now, else the one this conversation (or the
        # one it was forked from) had; never one larger than this model takes
        if not (isinstance(window, int) and not isinstance(window, bool)):
            window = self.sidebar.window(resume or (fork or {}).get("from") or "") if (resume or fork) else None
        if isinstance(window, int) and MIN_WINDOW <= window <= prof.window_cap():
            s.window = window
            if fork and not incognito:
                try:
                    self.sidebar.set_window(s.id, window)
                except OSError:
                    pass
        s.on_window = self.sidebar.set_window
        with self.lock:
            old = self.sessions.get(s.id)
            self.sessions[s.id] = s
        if old is not None:
            old.close()                                         # a closed (failed) one being reopened
        s.start()
        return s

    def get(self, sid):
        with self.lock:
            s = self.sessions.get(sid)
        if s is None:
            raise SessionError("no_such_session", "没有这个会话", 404)
        return s

    def list(self):
        with self.lock:
            items = list(self.sessions.values())
        try:
            pins = self.sidebar.all()[1]
        except OSError:
            pins = {}
        out = []
        for s in sorted(items, key=lambda s: -s.last_activity):
            snap = s.snapshot()
            snap["pinned"] = pins.get(s.id)                   # G10: the sidebar's 置顶 group
            out.append(snap)
        return out

    # ---- G10: your names and pins, the "@" list -----------------------------------------------------------------
    def _engine_title(self, sid, title):
        """A /rename typed by hand (the engine renamed it): remember it as the conversation's own name."""
        with self.lock:
            s = self.sessions.get(sid)
        if s is not None and s.incognito:            # never written down
            return
        try:
            self.sidebar.set(sid, title=title)
        except OSError:
            pass

    def name_conversation(self, sid, title=None, pinned=None):
        """Rename (title: a name, '' = back to the automatic one) and / or pin one conversation, open or recorded."""
        sid = str(sid).lower()
        with self.lock:
            s = self.sessions.get(sid)
        if s is None and self.history.meta(sid) is None:
            raise SessionError("no_such_history", "没有这个对话", 404)
        if title is not None and not isinstance(title, str):
            raise SessionError("bad_title", "名字要是文字")
        if pinned is not None and not isinstance(pinned, bool):
            raise SessionError("bad_pinned", "pinned 要是 true / false")
        if title is None and pinned is None:
            raise SessionError("nothing", "没有要改的")
        if s is not None and s.incognito:            # nothing of an incognito conversation is written down: the name lives with it
            if pinned:
                raise SessionError("incognito", "无痕对话不留记录，不能置顶")
            if title is not None:
                t2 = one_line(title)[:100] or s.title
                with s.lock:
                    if t2 and t2 != s.title:
                        s.title = t2
                        s._emit({"type": "title", "title": t2})
            return {"title": s.title if title else "", "pinned": None, "shown": s.title or ""}
        try:
            out = self.sidebar.set(sid, title=title, pinned=pinned)
        except OSError as e:
            raise SessionError("write_failed", "存不下来（%s）" % type(e).__name__, 500)
        if s is not None and title is not None:
            if out["title"]:
                with s.lock:
                    if s.title != out["title"]:
                        s.title = out["title"]
                        s._emit({"type": "title", "title": out["title"]})
            elif self.history.meta(sid) is not None:
                s.retitle()
            else:                                    # no transcript yet: back to its first message
                with s.lock:
                    first = next((one_line(t) for t in list(s.texts.values()) if t and not s.command_of(t)), "")
                    if first and first != s.title:
                        s.title = first
                        s._emit({"type": "title", "title": first})
        meta = self.history.meta(sid)
        out["shown"] = (s.title if s is not None else None) or (meta or {}).get("title") or ""
        return out

    def _pick_root(self, sid):
        """The folder an "@path" of conversation `sid` is relative to (open: its cwd; recorded: its old cwd; none: work dir)."""
        root = None
        if sid:
            sid = str(sid).lower()
            with self.lock:
                s = self.sessions.get(sid)
            if s is not None:
                root = s.cwd
            else:
                meta = self.history.meta(sid)
                if meta is None:
                    raise SessionError("no_such_history", "没有这个对话", 404)
                root = meta.get("cwd") or self.cfg.work_dir
        return os.path.abspath(root or self.cfg.work_dir)

    # ---- G10+: file previews (preview.py) ----------------------------------------------------------------------------
    def _preview_file(self, sid, path):
        roots = [self._pick_root(sid)]
        with self.lock:
            s = self.sessions.get(str(sid).lower())
        if s is not None:
            roots += list(getattr(s, "extra_dirs", []) or [])
        try:
            return preview.resolve(roots, path), roots[0]
        except preview.PreviewError as e:
            raise SessionError(e.code, e.message, e.status)

    def preview(self, sid, path):
        full, root = self._preview_file(sid, path)
        try:
            return preview.build(full, root)
        except preview.PreviewError as e:
            raise SessionError(e.code, e.message, e.status)

    def preview_raw(self, sid, path):
        full, _ = self._preview_file(sid, path)
        try:
            return preview.raw(full)
        except preview.PreviewError as e:
            raise SessionError(e.code, e.message, e.status)

    def open_file(self, sid, path, reveal=False):
        """用默认程序打开 (documents and media only, never a program) / 在文件夹中显示."""
        full, _ = self._preview_file(sid, path)
        if reveal:
            if WINDOWS:
                subprocess.Popen(["explorer.exe", "/select,", full], **spawn_kw())
            else:
                subprocess.Popen(["open", "-R", full], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, **spawn_kw())      # macOS: show it in Finder
            return {"ok": True}
        if preview.ext_of(full) not in preview.OPENABLE:
            raise SessionError("not_openable", "这种文件不用默认程序打开（可能会运行程序）：可以「在文件夹中显示」", 403)
        if WINDOWS:
            os.startfile(full)                                # noqa: S606 - a document, by its own app
        else:
            subprocess.Popen(["open", full], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **spawn_kw())          # macOS: the document's own app
        return {"ok": True}

    def locate(self, sid, files):
        """G10: files dragged into the page -> "@path"s (filepick.locate). Besides the project: Desktop, Downloads, Documents
        (also under OneDrive). Never a key-like name; nothing is read, only names, sizes and times are compared."""
        if not isinstance(files, list) or not files or len(files) > 20:
            raise SessionError("bad_files", "files 要是 1-20 个文件的列表")
        root = self._pick_root(sid)
        up = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        others = []
        for sub in ("Desktop", "Downloads", "Documents", os.path.join("OneDrive", "Desktop"), os.path.join("OneDrive", "Documents")):
            d = os.path.join(up, sub)
            if os.path.isdir(d) and os.path.normcase(d) != os.path.normcase(root) and d not in others:
                others.append(d)
        out = []
        self.picker.forget()                          # a file made a moment ago must be found too
        for f in files:
            if not isinstance(f, dict):
                out.append({"reason": "bad_name"})
                continue
            size = f.get("size") if isinstance(f.get("size"), int) and not isinstance(f.get("size"), bool) else None
            mtime = f.get("mtime") if isinstance(f.get("mtime"), (int, float)) and not isinstance(f.get("mtime"), bool) else None
            out.append(self.picker.locate(root if os.path.isdir(root) else None, others, f.get("name"), size, mtime, bool(f.get("dir"))))
        return {"items": out, "root": root}

    def files(self, sid, q=""):
        """G10: the "@" list - an open conversation's folder; a recorded one's (where it will go on); with no id the work dir."""
        root = None
        if sid:
            sid = str(sid).lower()
            with self.lock:
                s = self.sessions.get(sid)
            if s is not None:
                root = s.cwd
            else:
                meta = self.history.meta(sid)
                if meta is None:
                    raise SessionError("no_such_history", "没有这个对话", 404)
                root = meta.get("cwd") or self.cfg.work_dir
        root = os.path.abspath(root or self.cfg.work_dir)
        if not os.path.isdir(root):
            return {"items": [], "truncated": False, "root": root, "problem": "目录不在了：" + root}
        return self.picker.find(root, q)

    def commands_known(self):
        """G10: the slash commands of the newest open engine (a new conversation's menu before its engine is up)."""
        with self.lock:
            items = sorted(self.sessions.values(), key=lambda s: -s.last_activity)
        for s in items:
            if s.commands:
                return list(s.commands)
        return []

    def _memory_notice(self, sid, text):
        with self.lock:
            s = self.sessions.get(sid)
        if s is not None and s.state != "closed":
            s._emit({"type": "notice", "level": "info", "text": text})

    def open_ids(self):
        """Ids of the sessions whose engine is (still) running."""
        with self.lock:
            return {sid for sid, s in self.sessions.items() if s.state != "closed"}

    def close(self, sid):
        s = self.get(sid)
        s.close()
        with self.lock:
            self.sessions.pop(sid, None)

    def close_all(self):
        with self.lock:
            items = list(self.sessions.values())
            self.sessions.clear()
        for s in items:
            try:
                s.close()
            except Exception:
                pass
        self.memory.stop()
        self.experience.stop()
        if self.gateway is not None:
            self.gateway.stop()

    # ---- branches (G6, PROTOCOL.md 18) -----------------------------------------------------------------------
    def branch(self, sid, op, b):
        """POST /api/branch/<sid>/<op>: on the open session when there is one, else on the recorded conversation. -> a dict;
        'live' says whether an engine has the conversation open afterwards ('snapshot': the session to show)."""
        if op not in BRANCH_OPS:
            raise SessionError("bad_op", "不支持的操作：%s" % op)
        sid = str(sid).lower()
        if op == "fork":
            new = self.fork(sid, b.get("uuid"), profile_id=b.get("profile"), mode=b.get("mode"), request_id=b.get("request_id"),
                            effort=b.get("effort"))
            return {"live": True, "snapshot": new.snapshot()}
        with self.lock:
            s = self.sessions.get(sid)
        if s is None or s.state == "closed":
            return self._branch_recorded(sid, op, b)
        files = bool(b.get("files"))
        if op == "switch":
            res = s.switch(b.get("leaf"), request_id=b.get("request_id"))
        elif op == "edit":
            res = s.edit(b.get("uuid"), b.get("text"), files=files, client_id=b.get("client_id"))
        elif op == "retry":
            res = s.retry(b.get("uuid"), files=files, client_id=b.get("client_id"))
        elif op == "rewind":
            res = s.rewind(b.get("uuid"), convo=b.get("convo", True) is not False, files=files, request_id=b.get("request_id"))
        else:
            res = s.rewind_preview(b.get("uuid"))
        out = dict(res, live=True)
        if op in ("edit", "retry"):
            out["snapshot"] = s.snapshot()
        return out

    def _checkpoint(self, sid, leaf, last_prompt):
        try:
            self.history.checkpoint(sid, leaf, last_prompt)
        except KeyError:
            raise SessionError("no_such_history", "没有这条历史记录", 404)
        except OSError as e:
            raise SessionError("history_write_failed", "写不进对话记录（%s）" % type(e).__name__, 500)

    def _branch_recorded(self, sid, op, b):
        """No engine has it open: change the transcript itself; edit / retry then continue it in a new engine."""
        hist = self.history
        if op == "rewind_preview":
            return dict(hist.rewind_info(sid, str(b.get("uuid") or "").lower()), live=False)
        files = bool(b.get("files"))
        with self.create_lock:                       # one change at a time, and never while it is being opened
            with self.lock:
                s = self.sessions.get(sid)
            if s is not None and s.state != "closed":
                raise SessionError("open", "这个对话刚被打开了，刷新一下再试", 409)
            if op == "switch":
                leaf = b.get("leaf")
                _path, tree = hist.tree(sid)
                if tree is None:
                    raise SessionError("no_such_history", "没有这条历史记录", 404)
                if not isinstance(leaf, str) or leaf not in tree.rows:
                    raise SessionError("no_such_version", "找不到这个版本（记录可能变了，刷新一下）", 404)
                if leaf != tree.leaf:
                    self._checkpoint(sid, leaf, tree.last_prompt(tree.path(leaf)))
                return {"live": False, "leaf": leaf}
            info = hist.prompt(sid, str(b.get("uuid") or "").lower())
            meta = hist.meta(sid) or {}
            cwd = meta.get("cwd") or None
            if op == "rewind":
                convo = b.get("convo", True) is not False
                if not convo and not files:
                    raise SessionError("nothing", "没有要回退的内容")
                if files:
                    self.rewind_files_idle(sid, info["uuid"], cwd or self.cfg.work_dir)
                if convo:
                    self._checkpoint(sid, info["parent"], info["before"])
                return {"live": False, "text": info["text"] if convo else None, "files": files, "convo": convo}
            if op == "edit":
                text = Session._check_text(b.get("text"))
                c = info["content"]
                content = [{"type": "text", "text": text}] + (
                    [x for x in c if isinstance(x, dict) and x.get("type") != "text"] if isinstance(c, list) else [])
            else:
                text = info["text"] or ""
                content = info["content"] if info["content"] is not None else [{"type": "text", "text": text}]
            cid = Session._check_id(b.get("client_id"), "client_id")
            rq = self._request_id(b.get("request_id"))
            ready = self._prepare(b.get("profile"), cwd, b.get("mode") if b.get("mode") != "skip" else None, False, sid)
            if files:
                self.rewind_files_idle(sid, info["uuid"], cwd or self.cfg.work_dir)
            self._checkpoint(sid, info["parent"], info["before"])
            s = self._open(*ready, effort=b.get("effort"))
            self._note_created(rq, s)
        s.title = (hist.meta(sid) or {}).get("title") or meta.get("title") or ""
        if files:
            s.notice("文件已恢复到这条消息之前的样子")
        res = s.send_message(text, client_id=cid, content=content)
        if op == "edit" and info["before"] is None:
            s.retitle(text)
        return dict(res, live=True, snapshot=s.snapshot())

    def fork(self, origin, uuid_, profile_id=None, mode=None, request_id=None, effort=None):
        """从这里分叉: a new conversation that goes on from the end of your message uuid_'s turn; the origin stays as it is.
        Idempotent with request_id. The engine writes the fork with its first message (PROTOCOL.md 18)."""
        rq = self._request_id(request_id)
        origin = str(origin).lower()
        with self.create_lock:
            s = self._created(rq)
            if s is not None:
                return s
            with self.lock:
                o = self.sessions.get(origin)
            live = o is not None and o.state != "closed"
            if live:
                with o.lock:
                    if o.incognito:
                        raise SessionError("incognito", "无痕对话没有保存记录，不能分叉", 400)
                    if o.fork:
                        raise SessionError("fork_unsaved", "这个分叉还没有自己的记录：先发一条消息，再从它分叉", 409)
                    if o.state != "idle" or o.inflight or o.pending:
                        raise SessionError("busy", "它还在工作：等这一轮结束再分叉", 409)
            else:
                try:
                    self.history.align(origin)       # no engine has it open: make the engine load the branch shown
                except (KeyError, OSError):
                    pass
            conns = None
            info = self.history.prompt(origin, str(uuid_ or "").lower())
            at = info["end"]
            meta = self.history.meta(origin) or {}
            title = meta.get("title") or (o.title if live else "") or one_line(info["text"])
            if live:
                cwd, prof = o.cwd, profile_id or o.profile.id
                mode = mode or o.mode
                effort = effort or o.effort
                conns = [c for c in o.connectors if c != "computer"]     # G9: never carried into a fork
            else:
                cwd, prof = meta.get("cwd") or None, profile_id
            fork = {"from": origin, "at": at, "whole": at == info["tree"].leaf}
            s = self._create(prof, cwd, mode if mode != "skip" else None, False, None, fork=fork, effort=effort,
                             connectors=conns)
            s.title = one_line(title, 50) + "（分叉）"
            try:
                self.forks.add(s.id, origin, at, title)
            except OSError:
                pass                                 # only the label in the history list
            self._note_created(rq, s)
            return s

    def rewind_files_idle(self, sid, uuid_, cwd):
        """Files back to how they were right before message uuid_ of a conversation no engine has open: the engine's own
        `--resume <id> --rewind-files <uuid>` (PROTOCOL.md 15). Raises SessionError when it did not work."""
        try:                                         # the backups of the branch it loads, as that branch made them (filevault.py)
            _path, tree = self.history.tree(sid)
            turns = prompts_on(tree)
            if turns:
                self.vault.capture(sid, turns[-1])
                self.vault.restore(sid, turns)
        except Exception:
            pass
        argv = self.cfg.engine_prefix() + ["--resume", sid, "--rewind-files", uuid_]
        env = dict(os.environ)
        env.update(self.cfg.engine_env)
        env["CC_FREE_FILE_CHECKPOINTS"] = "1"
        env["CC_FREE_CWD"] = cwd
        tmp = env.get("CC_FREE_TMPDIR") or self.cfg.engine_tmpdir()
        try:
            os.makedirs(tmp, exist_ok=True)
            env["CC_FREE_TMPDIR"] = tmp
        except OSError:
            env.pop("CC_FREE_TMPDIR", None)
        try:
            p = subprocess.Popen(argv, cwd=self.cfg.root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, **spawn_kw())
        except OSError as e:
            raise SessionError("rewind_failed", "启动不了引擎来恢复文件（%s）" % type(e).__name__, 500)
        try:
            out, err = p.communicate(timeout=REWIND_TIMEOUT)
        except subprocess.TimeoutExpired:
            kill_tree(p.pid)
            try:
                p.communicate(timeout=5)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
            raise SessionError("rewind_timeout", "恢复文件超时了（%d 秒）" % REWIND_TIMEOUT, 504)
        text = (out or b"").decode("utf-8", "replace") + "\n" + (err or b"").decode("utf-8", "replace")
        if p.returncode != 0 or "Files rewound" not in text:
            lines = [x.strip() for x in text.splitlines() if x.strip() and "unrecognized_model" not in x
                     and "doesn't recognize the model" not in x and not x.startswith("cc-free:")]
            raise SessionError("rewind_failed", "没能把文件恢复到这条消息之前：%s" % (
                (lines[-1] if lines else "")[:300] or "退出码 %s" % p.returncode), 409)
        return True

    # ---- permission rules (设置 → 权限) ----------------------------------------------------------------------
    def rules_view(self):
        return self.rules.view()

    def remove_rule(self, cwd, rule):
        """Forget one "总是允许" rule (cwd None = a global one). Idempotent. Open sessions in that folder are restarted
        with the new rules (now if idle, else after their turn): the engine only reads them at launch."""
        if not isinstance(rule, str) or not rule:
            raise SessionError("bad_rule", "缺少规则")
        if cwd is not None and not isinstance(cwd, str):
            raise SessionError("bad_cwd", "cwd 必须是字符串或 null")
        try:
            removed = self.rules.remove(cwd, rule)
        except OSError as e:
            raise SessionError("rules_write_failed", "写不了规则文件（%s）" % type(e).__name__, 500)
        if removed:
            with self.lock:
                items = [s for s in self.sessions.values()
                         if s.state != "closed" and (cwd is None or rule_key(s.cwd) == rule_key(cwd))]
            for s in items:
                s.reload_rules()
        return {"removed": removed}

    # ---- G8: connectors -----------------------------------------------------------------------------------------
    def connectors_changed(self):
        """Settings changed a connector (token, read only / read-write, toolsets): open conversations that have it on
        get the new configuration at once (a removed token switches it off there)."""
        with self.lock:
            items = [s for s in self.sessions.values() if s.state != "closed" and s.connectors]
        out = {}
        for s in items:
            try:
                out[s.id] = s.refresh_connectors()
            except SessionError as e:
                out[s.id] = {"error": e.message}
        return out

    def set_default_mode(self, mode):
        try:
            self.rules.set_default_mode(mode)
        except RuleError as e:
            raise SessionError("bad_mode", str(e))
        except OSError as e:
            raise SessionError("rules_write_failed", "写不了规则文件（%s）" % type(e).__name__, 500)
        return {"default_mode": self.rules.default_mode()}

    # ---- gateway trouble during a turn -----------------------------------------------------------------------
    def _gateway_hook(self):
        """A turn failed with what looks like a connection problem. If the local gateway is down, start it again (at
        most once a minute; no blind retries of the turn itself). -> notice text or None."""
        if self.gateway is None or not self.cfg.manage_gateway:
            return None
        with self.lock:
            now = time.time()
            if now - self._gw_checked < GATEWAY_RECHECK:
                return None
            self._gw_checked = now
        try:
            if self.gateway.status().get("up"):
                return None                                   # the gateway is fine: the trouble is further upstream
            st = self.gateway.ensure()
        except Exception as e:
            return "检查本地网关时出错（%s）" % type(e).__name__
        if st.get("up"):
            return "本地网关刚才没在运行，已经重新启动了它；刚才那条消息需要的话请重发。"
        return "本地网关起不来：%s" % (st.get("error") or "未知原因")
