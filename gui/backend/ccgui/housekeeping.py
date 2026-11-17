"""Housekeeping (2026-11-21 plan, step 0): cc-free cleans up after itself - only inside folders that are its own.

Everything here is best-effort: a file that another process still holds open is skipped (never waited for), errors are
counted, never raised, and nothing ever follows a link or junction out of the folder it was given.

tidy_engine_tmp(root) - the engines' temp root (Config.engine_tmpdir(): %TEMP%\\cc-free; tests use their own). The engine
keeps its things in <root>\\claude:
    fswatch-probe-*                a folder made at every start-up to probe file watching. Windows does not let the engine
                                   remove it while it still watches it, so every start leaves one behind -> removed once
                                   older than PROBE_AGE (at exit, when our engines are gone: whatever its age)
    *-sandbox-status-*             sandbox probe folders -> same rule
    <16 hex>\\<session id>         per-session temp: pasted images, the model's scratchpad, background tasks' output
                                   -> removed once nothing in it changed for SESSION_AGE (30 days: the engine's own default
                                   for keeping conversations, so a conversation you resume still finds its scratchpad)
    <16 hex>\\<session id>\\tasks   background tasks' output (a build log, a dev server's output; can be large) -> each
                                   entry removed once it has not changed for TASK_OUTPUT_AGE (a running task's file is in
                                   use and stays anyway)
    cache-break-state-<id>.json    per-session prompt-cache bookkeeping -> SESSION_AGE
  Anything else there (bundled-skills, bash-edit-diff, ...) is reused by the engine and left alone. The backend calls it
  when it starts (before any engine of ours runs) and again after it has closed every engine.

tidy_edge_profile(profile) - the cc-free window's own Edge profile (gui\\edge-profile). The launcher calls it before it opens
a window and again once every window is closed. It refuses a folder that a browser is using, one that is not a browser
profile, and any of the user's own browser or Claude folders.
    * A profile without cc-free's marker (PROFILE_MARKER: every profile made before 2026-11-21, which Edge had filled with
      components, synced extensions and account data) is emptied completely, once; the marker is written only after
      everything could be removed, so an interrupted reset is simply repeated next time.
    * A marked profile keeps what Edge writes for itself at every start anyway (KEEP_TOP, KEEP_DEFAULT: removing it would
      only make Edge write it again) and loses everything else: usage statistics, crash reports, downloaded components,
      extensions, whatever a newer Edge adds.
    * Two placeholders stop Edge's usage-statistics files (a new 4 MB BrowserMetrics-*.pma at every start, which security
      software likes to scan): a FILE named BrowserMetrics where Edge wants their folder, and a FOLDER named
      BrowserMetrics-spare.pma where it wants the file for the next start. Edge then keeps those statistics in memory."""
import json
import os
import re
import stat
import tempfile
import time

PROBE_AGE = 10 * 60
TASK_OUTPUT_AGE = 24 * 3600
SESSION_AGE = 30 * 24 * 3600
TREE_SCAN_LIMIT = 5000            # entries looked at when asking "when did anything in here last change"
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_DIRECTORY = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10)
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HASH = re.compile(r"^[0-9a-f]{16}$")
_CACHE_STATE = re.compile(r"^cache-break-state-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json$")


class Tally:
    """What one clean-up did: entries removed, bytes freed, entries that could not be removed (in use, denied)."""

    def __init__(self):
        self.removed = 0
        self.bytes = 0
        self.errors = 0
        self.action = ""                        # tidy_edge_profile: "new", "reset", "tidy" or "skipped: <why>"

    def add(self, other):
        self.removed += other.removed
        self.bytes += other.bytes
        self.errors += other.errors
        return self

    def __repr__(self):
        return "removed %d (%.1f MB), %d skipped" % (self.removed, self.bytes / 1048576.0, self.errors)


def _is_link(st):
    """A symlink or a junction (any reparse point): never descend into it."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _is_dir(st):
    return stat.S_ISDIR(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _DIRECTORY)


def remove_tree(path, tally=None):
    """Delete a file or a folder tree. A link or junction is removed itself - its target is never touched. Files that are
    in use or denied are counted in tally.errors and left; their folders stay too. Returns the tally."""
    t = tally if tally is not None else Tally()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return t
    except OSError:
        t.errors += 1
        return t
    if _is_link(st):
        try:
            if _is_dir(st):
                os.rmdir(path)                  # a junction / directory link: removes the link, not what it points to
            else:
                os.unlink(path)
            t.removed += 1
        except OSError:
            t.errors += 1
        return t
    if _is_dir(st):
        try:
            names = os.listdir(path)
        except OSError:
            t.errors += 1
            return t
        for n in names:
            remove_tree(os.path.join(path, n), t)
        try:
            os.rmdir(path)
            t.removed += 1
        except OSError:
            t.errors += 1
        return t
    try:
        if not st.st_mode & stat.S_IWRITE:
            os.chmod(path, stat.S_IWRITE)      # read-only files (git objects, browser components) refuse plain delete
        os.unlink(path)
        t.removed += 1
        t.bytes += st.st_size
    except OSError:
        t.errors += 1
    return t


def newest_change(path, limit=TREE_SCAN_LIMIT):
    """The newest modification time of path or anything inside it (links are not followed; at most `limit` entries)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0.0
    newest = st.st_mtime
    if _is_link(st) or not _is_dir(st):
        return newest
    todo, seen = [path], 0
    while todo and seen < limit:
        d = todo.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                seen += 1
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                newest = max(newest, s.st_mtime)
                if _is_dir(s) and not _is_link(s):
                    todo.append(e.path)
    return newest


def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def _too_broad(folder):
    """Folders that are never cc-free's own: a drive root, the user's home, the system temp folder itself."""
    n = _norm(folder)
    if not n or os.path.splitdrive(n)[1] in ("", "\\", "/"):
        return True
    return n in (_norm(os.path.expanduser("~")), _norm(tempfile.gettempdir()))


def tidy_engine_tmp(root, now=None, probe_age=PROBE_AGE, session_age=SESSION_AGE, task_output_age=TASK_OUTPUT_AGE):
    """Remove the engines' leftovers in <root>\\claude (see the module notes). Returns a Tally."""
    t = Tally()
    if not root or _too_broad(root):
        return t
    base = os.path.join(root, "claude")
    try:
        st = os.lstat(base)
    except OSError:
        return t
    if _is_link(st) or not _is_dir(st):
        return t
    now = time.time() if now is None else now
    try:
        names = os.listdir(base)
    except OSError:
        return t
    for name in names:
        p = os.path.join(base, name)
        if name.startswith("fswatch-probe-") or "-sandbox-status-" in name:
            if now - newest_change(p) >= probe_age:
                remove_tree(p, t)
        elif _CACHE_STATE.match(name):
            if now - newest_change(p) >= session_age:
                remove_tree(p, t)
        elif _HASH.match(name):
            try:
                hst = os.lstat(p)
                if _is_link(hst) or not _is_dir(hst):
                    continue
                sessions = os.listdir(p)
            except OSError:
                continue
            for sid in sessions:
                sp = os.path.join(p, sid)
                if not _UUID.match(sid) or not _real_dir(sp):
                    continue
                if now - newest_change(sp) >= session_age:
                    remove_tree(sp, t)
                    continue
                tasks = os.path.join(sp, "tasks")
                if _real_dir(tasks):
                    for n in _listdir(tasks):
                        tp = os.path.join(tasks, n)
                        if now - newest_change(tp) >= task_output_age:
                            remove_tree(tp, t)
            try:
                os.rmdir(p)                     # only succeeds once no session folder is left in it
                t.removed += 1
            except OSError:
                pass
    return t


# ---- the cc-free window's own Edge profile (gui\edge-profile) -----------------------------------------------------
PROFILE_FORMAT = 1                                 # raise it to empty every cc-free Edge profile once more
PROFILE_MARKER = "cc-free-profile.json"
METRICS_DIR_BLOCK = "BrowserMetrics"               # a FILE where Edge wants its usage-statistics folder
METRICS_SPARE_BLOCK = "BrowserMetrics-spare.pma"   # a FOLDER where Edge wants next start's statistics file
_SQLITE_SIDE = ("-journal", "-wal", "-shm")        # a kept database keeps its companion files


def _names(*names):
    return frozenset(n.lower() for n in names)


# What Edge 153 writes for itself at every start of a cc-free window (launcher.EDGE_FLAGS), measured 2026-11-21 on fresh
# profiles: kept, because removing it would only make Edge write it again at the next start.
KEEP_TOP = _names(
    "Default", "Local State", "Last Browser", "Last Version", "First Run", "FirstLaunchAfterInstallation", "lockfile",
    "Variations", "VariationsSeedV2", "VariationsSafeSeedV2", "VariationsRuntimeSeedV2", "first_party_sets.db",
    "Breadcrumbs", "Crashpad", "CrashpadMetrics-active.pma", "GPUPersistentCache", "GrShaderCache", "ShaderCache",
    "Ad Blocking", "Nurturing", "Safe Browsing", "SmartScreen", "component_crx_cache", "extensions_crx_cache",
    PROFILE_MARKER, METRICS_DIR_BLOCK, METRICS_SPARE_BLOCK)
KEEP_TOP_SUFFIXES = (".bdic",)                     # spell-check dictionaries (Edge fetches one again when you type)
# kept folders that keep only these: crash reports, downloaded components and extension packages go
TRIM_TOP = {"crashpad": _names("settings.dat", "metadata", "throttle_store.dat"),
            "component_crx_cache": _names("metadata.json"),
            "extensions_crx_cache": _names("metadata.json")}
KEEP_DEFAULT = _names(
    "Affiliation Database", "AutofillAiModelCache", "AutofillStrikeDatabase", "BookmarkMergedSurfaceOrdering", "Bookmarks",
    "BudgetDatabase", "Cache", "ClientCertificates", "Code Cache", "DIPS", "DawnGraphiteCache", "DawnWebGPUCache",
    "DualEngine", "EdgeCoupons", "EdgePushStorageWithConnectTokenAndKey", "EdgeSessions", "EdgeWallet", "EntityExtraction",
    "Extension Rules", "Extension Scripts", "Extension State", "ExtensionActivityComp", "ExtensionActivityEdge",
    "Favicons", "Feature Engagement Tracker", "GPUCache", "History", "HubApps Icons", "JumpListIconsRecentWorkspacesV2",
    "LOCK", "LOG", "LOG.old",
    "Local Extension Settings", "Local Storage", "Login Data", "Login Data For Account", "Network",
    "Network Action Predictor", "Nurturing", "PersistentOriginTrials", "Preferences", "PreferredApps", "README",
    "Secure Preferences", "Segmentation Platform", "ServerCertificate", "Service Worker", "Session Storage", "Sessions",
    "Shared Dictionary", "Shortcuts", "Site Characteristics Database", "SiteList.xml", "Storage", "Sync Data",
    "Top Sites", "Vpn Tokens", "Web Data", "WebStorage", "Workspaces", "arbitration_service_config.json",
    "blob_storage", "commerce_subscription_db", "declarative_performance_observer.db", "discount_infos_db",
    "discounts_db", "favorites_diagnostic.log", "heavy_ad_intervention_opt_out.db", "load_statistics.db",
    "optimization_guide_hint_cache_store", "parcel_tracking_db", "settings_diagnostic.log", "shared_proto_db")
# evidence that an unmarked folder is a browser profile (or one whose reset was interrupted)
_PROFILE_SIGNS = _names("Local State", "Default", "lockfile", "Last Version", "CrashpadMetrics-active.pma",
                        PROFILE_MARKER, METRICS_DIR_BLOCK, METRICS_SPARE_BLOCK)
_PLACEHOLDER_TEXT = ("cc-free: this placeholder keeps Edge from writing usage-statistics files (*.pma) into the cc-free "
                     "window's profile. cc-free puts it back if it goes. See E:\\cc-free\\gui\\DESIGN.md.\n")


def _kept(name, keep):
    low = name.lower()
    if low in keep:
        return True
    for side in _SQLITE_SIDE:
        if low.endswith(side) and low[:-len(side)] in keep:
            return True
    return False


def _listdir(path):
    try:
        return os.listdir(path)
    except OSError:
        return []


def _real_dir(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return _is_dir(st) and not _is_link(st)


def _protected_roots():
    """The user's own browsers' data and Claude's own folders: never a cc-free window profile."""
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    roots = [os.path.join(local, *p) for p in (("Microsoft", "Edge"), ("Microsoft", "Edge Beta"), ("Microsoft", "Edge Dev"),
                                                 ("Microsoft", "Edge SxS"), ("Google", "Chrome"), ("Chromium",))]
    support = os.path.join(home, "Library", "Application Support")          # macOS
    roots += [os.path.join(support, *p) for p in (("Google", "Chrome"), ("Google", "Chrome Beta"), ("Google", "Chrome Canary"),
                                                  ("Microsoft Edge",), ("Microsoft Edge Beta",), ("Microsoft Edge Dev",),
                                                  ("Chromium",), ("BraveSoftware",), ("Arc",), ("Firefox",))]
    roots += [os.path.join(home, ".config", p) for p in ("google-chrome", "chromium", "microsoft-edge")]   # Linux
    return roots + [os.path.join(home, ".claude"), os.path.join(home, ".cc-free")]


def browser_using(profile):
    """True while a Chromium-based browser runs on this profile: it holds <profile>\\lockfile open for writing without
    sharing it (a file left behind by a crashed browser opens fine). Anything unexpected counts as 'in use'.
    macOS / Linux: Chromium leaves a link <profile>/SingletonLock -> "<host>-<pid>"; in use while that process lives."""
    if os.name != "nt":
        lock = os.path.join(profile, "SingletonLock")
        try:
            target = os.readlink(lock)
        except FileNotFoundError:
            return False
        except OSError:
            return os.path.lexists(lock)
        try:
            pid = int(target.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            return True
        from .procs import pid_alive
        return pid_alive(pid)
    try:
        fd = os.open(os.path.join(profile, "lockfile"), os.O_RDWR)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    os.close(fd)
    return False


def _refusal(profile):
    if not profile:
        return "no folder given"
    if _too_broad(profile):
        return "too broad a folder"
    n = _norm(profile)
    for root in _protected_roots():
        r = _norm(root)
        if n == r or n.startswith(r + os.sep):
            return "the user's own browser or Claude data"
    try:
        st = os.lstat(profile)
    except FileNotFoundError:
        return None
    except OSError:
        return "cannot look at it"
    if _is_link(st):
        return "a link"
    if not _is_dir(st):
        return "not a folder"
    if browser_using(profile):
        return "a browser is using it"
    return None


def _marker_format(profile):
    try:
        with open(os.path.join(profile, PROFILE_MARKER), encoding="utf-8") as fh:
            f = json.load(fh).get("format")
        return f if isinstance(f, int) else 0
    except (OSError, ValueError, AttributeError):
        return 0


def _write_marker(profile):
    path = os.path.join(profile, PROFILE_MARKER)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"format": PROFILE_FORMAT, "about": "cc-free's own Edge profile for its window (gui\\launcher.py). "
                   "cc-free tidies it before and after every use; see gui\\DESIGN.md."}, fh)
    os.replace(tmp, path)


def _placeholders(profile, t):
    f = os.path.join(profile, METRICS_DIR_BLOCK)
    if os.path.lexists(f) and (_real_dir(f) or os.path.islink(f) or os.path.isdir(f)):
        remove_tree(f, t)                       # Edge's own statistics folder (or a link): it goes
    if not os.path.lexists(f):
        try:
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(_PLACEHOLDER_TEXT)
        except OSError:
            t.errors += 1
    d = os.path.join(profile, METRICS_SPARE_BLOCK)
    if os.path.lexists(d) and not _real_dir(d):
        remove_tree(d, t)                       # Edge's 4 MB spare statistics file: it goes
    if not os.path.lexists(d):
        try:
            os.mkdir(d)
        except OSError:
            t.errors += 1


def _tidy_marked(profile, t):
    for name in _listdir(profile):
        low, p = name.lower(), os.path.join(profile, name)
        if low == "default" or low in TRIM_TOP:
            if not _real_dir(p):
                remove_tree(p, t)               # a file or a link where Edge keeps a folder
                continue
            keep = KEEP_DEFAULT if low == "default" else TRIM_TOP[low]
            for n in _listdir(p):
                if not _kept(n, keep):
                    remove_tree(os.path.join(p, n), t)
        elif not (_kept(name, KEEP_TOP) or low.endswith(KEEP_TOP_SUFFIXES)):
            remove_tree(p, t)


def tidy_edge_profile(profile):
    """Tidy (or, once, empty) the cc-free window's own Edge profile - see the module notes. Never raises for what it finds
    on disk; returns a Tally whose .action says what it did."""
    t = Tally()
    why = _refusal(profile)
    if why:
        t.action = "skipped: " + why
        return t
    names = _listdir(profile)
    low = {n.lower() for n in names}
    if PROFILE_MARKER.lower() in low and _marker_format(profile) >= PROFILE_FORMAT:
        t.action = "tidy"
        _tidy_marked(profile, t)
    elif not names or low & _PROFILE_SIGNS:
        t.action = "reset" if names else "new"
        try:
            os.makedirs(profile, exist_ok=True)
        except OSError:
            t.errors += 1
            return t
        for name in names:
            remove_tree(os.path.join(profile, name), t)
        if not t.errors:
            try:
                _write_marker(profile)
            except OSError:
                t.errors += 1
    else:
        t.action = "skipped: not a browser profile"
        return t
    _placeholders(profile, t)
    return t
