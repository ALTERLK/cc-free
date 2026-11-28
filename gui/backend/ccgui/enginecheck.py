"""The compatibility check of an engine version (DESIGN 9p): what is checked, and how two versions' results are compared.
The runner is gui\\tools\\engine_check.py; everything here is plain functions so the unit tests can hold them.

Free and offline only: the real engine of that version + the real gateway + the scripted fake model (gui\\testkit). The
probes that need a real API key, a real GitHub token or the real desktop are deliberately NOT on the list."""
import mmap
import re

# Every flag cc-free puts on an engine's command line (config.ENGINE_FLAGS, session.py, profiles.py, manager.py).
# Several are not in `claude --help` (hidden), so a new version could drop one without saying so: the check looks for
# each in the engine binary itself. tests/test_engines.py keeps this list in step with the code.
USED_FLAGS = ("--allowedTools", "--autocompact", "--effort", "--fork-session", "--include-partial-messages",
              "--input-format", "--no-session-persistence", "--output-format", "--permission-mode",
              "--permission-prompt-tool", "--permission-prompts", "--replay-user-messages", "--resume",
              "--resume-session-at", "--rewind-files", "--session-id", "--settings", "--strict-mcp-config",
              "--system-prompt-file", "--system-prompt-snapshot", "--tools", "--verbose")

# (script in gui\\g0, what it covers, timeout in seconds). Order: quick and basic first.
PROBES = (
    ("g0_probe", "基础协议：启动、中断、模式、续接、转录、并发、标志", 1200),
    ("g4_probe", "文件检查点与回退", 600),
    ("g5_probe", "权限建议、总是允许、排队消息", 900),
    ("g5_probe2", "拒绝规则挡不住的搜索、批准计划时换模式", 600),
    ("g5_probe3", "拒绝规则的边角", 600),
    ("g5_probe4", "任务清单、后台子代理、引擎自己开的一轮", 900),
    ("g6_probe", "分支：续接点、检查点、分叉、文件回退", 900),
    ("g6_probe2", "分支的边角", 900),
    ("g6_probe3", "消息 uuid 与转录", 600),
    ("g7_probe", "思考强度、思考块", 900),
    ("g7_image_probe", "图片消息的形状", 300),
    ("g8_probe", "MCP 连接器：headersHelper、运行中增删", 900),
    ("g8_probe2", "关掉连接器后它的工具是否真停用", 600),
    ("g9_probe", "运行中加入本机 MCP 服务器（假桌面）", 600),
    ("g10_probe", "斜杠命令、@ 文件、上下文用量、压缩、重命名", 900),
    ("g10_probe2", "@ 文件与拒绝规则", 600),
    ("g10_probe3", "本地斜杠命令和 /compact 在转录里的写法", 600),
    ("g10_probe4", "--autocompact 对上下文用量的影响", 600),
    ("g10_probe5", "本地斜杠命令的全部事件", 600),
    ("g10_probe6", "按文件名的拒绝规则（密钥类文件）", 600),
    ("g10_probe7", "引擎自己的 /autocompact 命令", 600),
    ("g10_probe8", "不写设置文件改压缩窗口", 600),
    ("g10_probe9", "运行中改窗口是否真移动压缩阈值", 600),
    ("sysprompt_probe", "引擎发给上游的系统提示", 600),
)
E2E = ("e2e_offline", "端到端：真引擎 + 真启动器 + 真网关 + 假模型（19 项）", 3600)


# ------------------------------------------------------------------------------------------------ flags

def scan_flags(exe, flags=USED_FLAGS):
    """Which of these flags never appear in the engine binary? A flag is there when "--name" is followed by something
    that cannot continue a flag name (so "--tools" is not found inside "--tools-foo")."""
    want = {f.encode() for f in flags}
    pat = re.compile(rb"--[A-Za-z][A-Za-z-]*")
    found = set()
    with open(exe, "rb") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            for hit in pat.finditer(m):
                w = hit.group(0)
                if w in want:
                    found.add(w)
                    if len(found) == len(want):
                        break
    return sorted(f for f in flags if f.encode() not in found)


def help_options(text):
    return set(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]+)", text or ""))


def help_diff(old, new):
    a, b = help_options(old), help_options(new)
    return {"added": sorted(b - a), "removed": sorted(a - b)}


# ------------------------------------------------------------------------------------------------ comparing results

# Values worth comparing: booleans, None, and short words ("success", "allow", "tool_use", "error_during_execution").
# Everything else (ids, paths, times, counts, free text) differs from run to run and says nothing about the interface.
WORD = re.compile(r"^[A-Za-z_][A-Za-z_.:/-]{0,47}$")
VOLATILE_KEY = re.compile(r"(^|_)(t|t0|ts|at|time|took|secs?|elapsed|ms|duration|started|finished|pid|port|uuid|id|ids|"
                          r"session|session_id|sid|path|paths|env|environ|file|files|dir|cwd|home|tmp|text|texts|stderr|stdout|raw|"
                          r"tail|head|preview|transcript|lines?|log|bytes|size|tokens|cost|hash|digest|mtime|version)($|_)",
                          re.I)
VOLATILE_DICT_KEY = re.compile(r"[0-9a-f]{8}|\d{3,}|[\\/]|\s", re.I)
MAX_DIFFS = 40


def _comparable(v):
    return v is None or isinstance(v, bool) or (isinstance(v, str) and bool(WORD.match(v)) and not re.search(r"\d{3,}", v))


def compare(old, new, path="", out=None):
    """Differences between two results of the same probe that may mean the engine behaves differently:
    -> ["Q20.results[1]: success -> error", "init.capabilities: 字段没了", ...] (at most MAX_DIFFS)."""
    out = [] if out is None else out
    if len(out) >= MAX_DIFFS:
        return out
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old) | set(new), key=str):
            if VOLATILE_KEY.search(str(k)) or VOLATILE_DICT_KEY.search(str(k)):
                continue
            p = "%s.%s" % (path, k) if path else str(k)
            if k not in new:
                out.append("%s: 旧版本有、新版本没有" % p)
            elif k not in old:
                out.append("%s: 新版本多出来的" % p)
            else:
                compare(old[k], new[k], p, out)
            if len(out) >= MAX_DIFFS:
                break
    elif isinstance(old, list) and isinstance(new, list):
        # Lists are compared as bags, not position by position: the order of events within a turn (system/status
        # before or after system/init ...) changes from run to run. What counts is a value or a field that appears
        # in one version and never in the other.
        (wo, do), (wn, dn) = _bag(old), _bag(new)
        gone, added = wo - wn, wn - wo
        if gone or added:
            out.append("%s: %s" % (path, "；".join(x for x in (
                ("少了 " + "、".join(_short(v) for v in sorted(gone, key=str))) if gone else "",
                ("多了 " + "、".join(_short(v) for v in sorted(added, key=str))) if added else "") if x)))
        if do and dn:
            compare(_merge(do), _merge(dn), path + "[*]", out)
    elif _comparable(old) and _comparable(new):
        if old != new:
            out.append("%s: %s -> %s" % (path, _short(old), _short(new)))
    elif _comparable(old) != _comparable(new) and (isinstance(old, bool) or isinstance(new, bool) or old is None or new is None):
        out.append("%s: %s -> %s" % (path, _short(old), _short(new)))
    return out


def _bag(items):
    """A list (nested lists flattened) -> (the set of its comparable values, its dicts)."""
    words, dicts = set(), []
    for x in items:
        if isinstance(x, list):
            w, d = _bag(x)
            words |= w
            dicts += d
        elif isinstance(x, dict):
            dicts.append(x)
        elif _comparable(x):
            words.add(x)
    return words, dicts


def _merge(dicts):
    """Several dicts -> one: every key that appears in any of them, with all their values as a list."""
    m = {}
    for d in dicts:
        for k, v in d.items():
            m.setdefault(k, []).append(v)
    return m


def _short(v):
    s = repr(v) if not isinstance(v, str) else v
    return s if len(s) <= 60 else s[:57] + "..."


# ------------------------------------------------------------------------------------------------ the verdict

def verdict(steps, diffs, missing_flags, baseline_steps=None, compared=True):
    """"fail": a step failed that did not fail on the baseline too, or a flag cc-free uses is gone.
    "diffs": every step passed but results differ from the version in use. "pass": nothing to look at.
    -> (verdict, one-line summary in Chinese)"""
    base_failed = {s["id"] for s in (baseline_steps or []) if s.get("status") == "fail"}
    failed = [s for s in steps if s.get("status") == "fail"]
    new_fail = [s for s in failed if s["id"] not in base_failed]
    old_fail = [s for s in failed if s["id"] in base_failed]
    nd = sum(len(v) for v in diffs.values())
    parts = []
    if missing_flags:
        parts.append("%d 个启动参数新版本里找不到（%s）" % (len(missing_flags), "、".join(missing_flags[:4])))
    if new_fail:
        parts.append("%d 项检查没通过（%s）" % (len(new_fail), "、".join(s["label"] for s in new_fail[:3])))
    if old_fail:
        parts.append("%d 项在现在的版本上也不通过，不算新问题" % len(old_fail))
    if nd:
        parts.append("%d 个探针的结果和现在的版本不同（共 %d 处）" % (len(diffs), nd))
    if missing_flags or new_fail:
        return "fail", "；".join(parts)
    if nd:
        return "diffs", "检查都通过了，但" + "；".join(parts)
    ok = sum(1 for s in steps if s.get("status") == "ok")
    said = "结果和现在的版本一致" if compared else "（没有可对比的版本，这次的结果以后当基准）"
    return "pass", ("全部 %d 项检查通过，" % ok if compared else "全部 %d 项检查通过" % ok) + said + \
        ("（%s）" % "；".join(parts) if parts else "")
