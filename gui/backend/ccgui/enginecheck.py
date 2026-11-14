"""The compatibility check of an engine version (DESIGN 9p): what is checked, and how two versions' results are compared.
The runner is gui\\tools\\engine_check.py; everything here is plain functions so the unit tests can hold them.

Free and offline only: the real engine of that version + the real gateway + the scripted fake model (gui\\testkit). The
probes that need a real API key, a real GitHub token or the real desktop are deliberately NOT on the list."""
import mmap
import os
import re

# Every flag cc-free puts on an engine's command line (config.ENGINE_FLAGS, session.py, profiles.py, manager.py).
# Several are not in `claude --help` (hidden), so a new version could drop one without saying so: the check looks for
# each in the engine binary itself. tests/test_engines.py keeps this list in step with the code.
USED_FLAGS = ("--allowedTools", "--autocompact", "--disallowedTools", "--mcp-config", "--plugin-dir", "--effort", "--fork-session", "--include-partial-messages",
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
    ("h0_probe", "延迟加载的工具、hook 回调、进程内工具、追加系统提示", 600),
    ("h5_probe", "技能目录、--plugin-dir、插件的 hooks 和 MCP、--disallowedTools、includeGitInstructions", 900),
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


# ------------------------------------------------------------------------------------------------ what each step covers

# Step -> (how bad its failure is, the cc-free features it covers, the capability the switch can pause instead).
# "core": cc-free can not be used without it, so a version failing it is never switched to. "partial": one feature; the
# version can still be switched to with that feature paused (capabilities.py, DESIGN 9r). A step not listed counts as core.
FEATURES = {
    "flags": ("core", "启动引擎", None),
    "help_dump": ("partial", "只作参考（参数列表）", None),
    "g0_probe": ("core", "对话、停止、权限模式、续接、历史记录", None),
    "g4_probe": ("partial", "撤销文件修改", "rewind"),
    "g5_probe": ("core", "权限卡片、总是允许、排队消息", None),
    "g5_probe2": ("partial", "拒绝规则、批准计划时换模式", None),
    "g5_probe3": ("partial", "拒绝规则的边角", None),
    "g5_probe4": ("partial", "任务清单、后台子代理", "tasks"),
    "g6_probe": ("partial", "编辑重问、重试、版本箭头、分叉、回到这里", "branches"),
    "g6_probe2": ("partial", "编辑重问、重试、版本箭头、分叉、回到这里", "branches"),
    "g6_probe3": ("core", "历史记录", None),
    "g7_probe": ("partial", "思考强度", "effort"),
    "g7_image_probe": ("partial", "发图片", "images"),
    "g8_probe": ("partial", "连接器", "connectors"),
    "g8_probe2": ("partial", "连接器", "connectors"),
    "g9_probe": ("partial", "电脑操控", "computer"),
    "g10_probe": ("partial", "斜杠命令、@ 文件、上下文用量、压缩、重命名", "commands"),
    "g10_probe2": ("partial", "@ 文件", "commands"),
    "g10_probe3": ("partial", "斜杠命令、压缩", "commands"),
    "g10_probe4": ("partial", "上下文用量", "context"),
    "g10_probe5": ("partial", "斜杠命令", "commands"),
    "g10_probe6": ("core", "密钥文件保护", None),
    "g10_probe7": ("partial", "压缩", "context"),
    "g10_probe8": ("partial", "压缩窗口", "context"),
    "g10_probe9": ("partial", "压缩窗口", "context"),
    "sysprompt_probe": ("partial", "模型档案的系统提示", None),
    "h0_probe": ("partial", "记忆和经验送达、完成前自检、进程内工具（DESIGN 9s）", None),
    "h5_probe": ("partial", "技能和插件、网页搜索工具（DESIGN 9w）", None),
    "e2e_offline": ("core", "整体：窗口后端 + 引擎 + 网关", None),
    "network": ("core", "不连 Anthropic", None),
}
NETWORK = ("network", "网络：引擎不连 Anthropic，也不绕过守门直连外网")


def level(step_id):
    return (FEATURES.get(step_id) or ("core",))[0]


def covers(step_id):
    return (FEATURES.get(step_id) or (None, ""))[1]


def pauses(step_id):
    f = FEATURES.get(step_id)
    return f[2] if f else None


# ------------------------------------------------------------------------------------------------ network

def network_step(record, seen):
    """The egress guard's record (JSON lines of CONNECTs) + the connection sampler's outside addresses -> (status, detail,
    facts). Fails on every host the guard refused (Anthropic, telemetry: the engine tried) and on every outside connection
    an engine process opened itself (around the guard). Hosts the guard let through are only listed: in the offline check
    they come from commands the probes have the engine run (2.1.332: "npm test" asked the npm registry about npm's own
    update), and the guard can not tell which process asked - the sampler, which can, sees the engine's own."""
    refused, passed = {}, {}
    for r in record:
        h = str(r.get("host") or "")
        if r.get("verdict") == "refused":
            refused[h] = refused.get(h, 0) + 1
        elif h not in ("127.0.0.1", "localhost", "[::1]", "::1"):
            passed[h] = passed.get(h, 0) + 1
    facts = {"refused": refused, "passed": passed, "direct": sorted(seen or {})}
    bad = []
    if refused:
        bad.append("想连、被守门挡下：" + "、".join("%s（%d 次）" % (h, n) for h, n in sorted(refused.items())))
    if seen:
        bad.append("引擎绕过守门直连：" + "、".join(sorted(seen)))
    also = ("；检查里执行的命令经守门连过：" + "、".join("%s（%d 次）" % (h, n) for h, n in sorted(passed.items()))) if passed else ""
    if bad:
        return "fail", "；".join(bad) + also, facts
    return "ok", "引擎没有试过连 Anthropic 或遥测，也没有直连外网" + also, facts


# ------------------------------------------------------------------------------------------------ sorting the differences

CODE_GLOBS = (("gui", "backend", "ccgui"), ("gui", "web", "js"), ("gui", "web"), ("gateway",), ("gui", "computer"))
CODE_FILES = ("cc-free.ps1", os.path.join("gui", "launcher.py"))


def code_texts(root):
    """cc-free's own code (not its tests): {relative path: text}. What a difference is looked up in."""
    out = {}
    for parts in CODE_GLOBS:
        d = os.path.join(root, *parts)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if n.endswith((".py", ".js", ".html", ".ps1")):
                p = os.path.join(d, n)
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        out[os.path.relpath(p, root)] = f.read()
                except OSError:
                    pass
    for rel in CODE_FILES:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                out[rel] = f.read()
        except OSError:
            pass
    return out


def _leaf(path):
    leaf = re.sub(r"\[[^\]]*\]", "", path.rsplit(".", 1)[-1])
    return leaf or path


def _names_gone(path, what):
    if what == "旧版本有、新版本没有":
        return [_leaf(path)]
    m = re.search(r"少了 ([^；]+)", what)
    return [x.strip() for x in m.group(1).split("、") if x.strip()] if m else []


def where_used(name, texts):
    pat = re.compile(r"(?<![\w])%s(?![\w])" % re.escape(name))
    return sorted(rel for rel, t in texts.items() if pat.search(t))


def classify(diffs, texts):
    """Sort the differences: "added" (only in the new version: a new field, value or event - harmless, and a hint at new
    features), "unused" (gone, and cc-free's code never names it), "used" (gone, and cc-free's code names it: someone has to
    look) and "changed" (a value that differs: looked at too). -> {kind: [{"file", "diff", "where"?}]}."""
    out = {"added": [], "unused": [], "used": [], "changed": []}
    for fname, lst in sorted((diffs or {}).items()):
        for d in lst:
            path, _, what = d.partition(": ")
            row = {"file": fname, "diff": d}
            if what == "新版本多出来的" or (what.startswith("多了 ") and "少了" not in what):
                out["added"].append(row)
                continue
            gone = _names_gone(path, what)
            if gone:
                where = sorted({w for n in gone for w in where_used(n, texts)})
                if where:
                    out["used"].append(dict(row, where=where))
                else:
                    out["unused"].append(row)
                continue
            out["changed"].append(row)
    return out


def worth_a_look(kinds):
    return bool(kinds and (kinds.get("used") or kinds.get("changed")))


# ------------------------------------------------------------------------------------------------ what the new version brings

OVERLAP = (("自动模式（cc-free 的后端代答）", ("auto_mode", "automode", "classifier", "auto mode")),
           ("密钥文件拒绝规则", ("secret", "credential")),
           ("压缩窗口", ("autocompact", "compact")),
           ("连接器", ("mcp", "connector")),
           ("文件检查点与回退", ("checkpoint", "rewind")),
           ("分支与续接点", ("fork", "resume")),
           ("记忆", ("memory",)))
DEPRECATED = re.compile(r"deprecat", re.I)
ENGINE_FAULT = re.compile(r"panic|segmentation fault|access violation|unhandled (promise )?rejection|uncaught exception|"
                          r"bun has crashed|oh no: bun|fatal error", re.I)


def brings(help_d, kinds, unknown=None):
    """-> [{"what", "overlap"?}]: new flags, fields, values and events of the new version - leads for new features."""
    items = ["新参数 " + f for f in (help_d or {}).get("added") or []]
    items += [r["file"].rsplit(".", 1)[0] + " · " + r["diff"] for r in (kinds or {}).get("added") or []]
    items += ["cc-free 不认识的%s：%s" % (u.get("kind") or "事件", u.get("name")) for u in (unknown or [])]
    out = []
    for it in items:
        low = it.lower()
        hit = [lab for lab, words in OVERLAP if any(w in low for w in words)]
        out.append({"what": it, "overlap": hit[0]} if hit else {"what": it})
    return out


def scan_logs(folder, pattern, limit=10):
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for n in names:
        try:
            with open(os.path.join(folder, n), encoding="utf-8", errors="replace") as f:
                for line in f:
                    t = line.strip()
                    if pattern.search(t) and t[:200] not in found:
                        found.append(t[:200])
                        if len(found) >= limit:
                            return found
        except OSError:
            pass
    return found


def fault_of(log_text):
    """A failing step: "engine" when its log shows the engine itself crashing (likely fixed by Anthropic in a later
    version: wait), else "adapt" (something cc-free relies on behaves differently: cc-free has to adapt)."""
    return "engine" if ENGINE_FAULT.search(log_text or "") else "adapt"


# ------------------------------------------------------------------------------------------------ the verdict

VERDICT_WORDS = {"pass": "通过", "diffs": "需要看", "partial": "局部没通过", "fail": "没通过"}


def verdict(steps, diffs, missing_flags, baseline_steps=None, compared=True, kinds=None):
    """"fail": a core step failed that did not fail on the baseline too, or a flag cc-free uses is gone - never switched
    to. "partial": only partial steps failed - can be switched to with those features paused. "diffs": every step passed
    but something cc-free uses differs (with kinds: only "used" / "changed" differences count). "pass": nothing to look at.
    -> (verdict, one-line summary in Chinese)"""
    base_failed = {s["id"] for s in (baseline_steps or []) if s.get("status") == "fail"}
    failed = [s for s in steps if s.get("status") == "fail"]
    new_fail = [s for s in failed if s["id"] not in base_failed]
    old_fail = [s for s in failed if s["id"] in base_failed]
    core_fail = [s for s in new_fail if level(s["id"]) == "core"]
    part_fail = [s for s in new_fail if level(s["id"]) != "core"]
    flaky = [s for s in steps if s.get("flaky")]
    if kinds is None:
        look = sum(len(v) for v in diffs.values())
        info = 0
    else:
        look = len(kinds.get("used") or []) + len(kinds.get("changed") or [])
        info = len(kinds.get("added") or []) + len(kinds.get("unused") or [])
    parts = []
    if missing_flags:
        parts.append("%d 个启动参数新版本里找不到（%s）" % (len(missing_flags), "、".join(missing_flags[:4])))
    if core_fail:
        parts.append("%d 项核心检查没通过（%s）" % (len(core_fail), "、".join(s["label"] for s in core_fail[:3])))
    if part_fail:
        parts.append("%d 项局部检查没通过，影响：%s" % (len(part_fail), "、".join(sorted({covers(s["id"]) or s["label"] for s in part_fail}))))
    if old_fail:
        parts.append("%d 项在现在的版本上也不通过，不算新问题" % len(old_fail))
    if look:
        parts.append("%d 处不同需要看" % look if kinds is not None else
                     "%d 个探针的结果和现在的版本不同（共 %d 处）" % (len(diffs), look))
    if missing_flags or core_fail:
        return "fail", "；".join(parts)
    if part_fail:
        return "partial", "；".join(parts)
    if look:
        return "diffs", "检查都通过了，但" + "；".join(parts)
    ok = sum(1 for s in steps if s.get("status") == "ok")
    extra = []
    if info:
        extra.append("%d 处不同都不影响 cc-free" % info)
    if flaky:
        extra.append("%d 项第一次没过、重跑通过（偶发）" % len(flaky))
    said = "结果和现在的版本一致" if compared else "（没有可对比的版本，这次的结果以后当基准）"
    return "pass", ("全部 %d 项检查通过，" % ok if compared else "全部 %d 项检查通过" % ok) + said + \
        ("（%s）" % "；".join(parts + extra) if parts or extra else "")


# ------------------------------------------------------------------------------------------------ the fix brief

def fix_brief(rep, logs_dir, changelog):
    """A Markdown brief for whoever adapts cc-free to this version (DESIGN 9r): what failed with the log lines that
    matter, the differences cc-free uses, the --help changes, and the rules of the fix."""
    v, b = rep.get("version"), rep.get("baseline")
    lines = ["# 让 cc-free 适配引擎 %s" % v, "",
             "检查结论：**%s** · %s" % (VERDICT_WORDS.get(rep.get("verdict"), rep.get("verdict")), rep.get("summary") or ""),
             "对比基准：%s · 更新日志：%s" % (b or "（无）", changelog), ""]
    bad = [s for s in rep.get("steps") or [] if s.get("status") == "fail"]
    if bad:
        lines += ["## 没通过的检查", ""]
        for s in bad:
            lines.append("### %s（%s，%s）" % (s["label"], s["id"], "核心" if level(s["id"]) == "core" else "局部"))
            lines.append("- 影响的功能：%s" % (covers(s["id"]) or "?"))
            lines.append("- 判断：%s" % ("引擎自己出错（日志里有崩溃字样），可以先等下一个版本"
                                         if s.get("fault") == "engine" else "cc-free 依赖的东西变了，需要适配"))
            if s.get("detail"):
                lines.append("- 详情：%s" % s["detail"])
            tail = _tail(os.path.join(logs_dir, s["id"] + ".log"), 30)
            if tail:
                lines += ["", "```", tail, "```"]
            lines.append("")
    kinds = rep.get("diff_kinds") or {}
    if kinds.get("used") or kinds.get("changed"):
        lines += ["## cc-free 用到、但新版本里变了的", ""]
        for r in (kinds.get("used") or []):
            lines.append("- %s · %s（用到它的：%s）" % (r["file"], r["diff"], "、".join(r.get("where") or [])))
        for r in (kinds.get("changed") or []):
            lines.append("- %s · %s（值变了）" % (r["file"], r["diff"]))
        lines.append("")
    h = rep.get("help") or {}
    if h.get("added") or h.get("removed"):
        lines += ["## --help 的变化", "", "- 新增：%s" % ("、".join(h.get("added") or []) or "无"),
                  "- 去掉：%s" % ("、".join(h.get("removed") or []) or "无"), ""]
    lines += ["## 修的规矩（DESIGN 9r）", "",
              "1. 适配代码只放在 `gui\\backend\\ccgui\\compat.py`，按能力分支（引擎有 X 就这样做，否则那样做），不按版本号。",
              "2. 修完两个版本都要检查通过：现在用的 %s 和新的 %s（设置 → 引擎 → 重新检查）。" % (b or "版本", v),
              "3. 给这次的问题加一个探针（`gui\\g0`，加进 `ccgui\\enginecheck.py` 的 PROBES 和 FEATURES），以后每个版本都会查它。",
              "4. 离线、免费：不用真实模型，不碰 `endpoint.env` 和任何 key。",
              "", "检查目录：`engines\\checks\\%s`（report.json、logs\\、results\\）" % v]
    return "\n".join(lines) + "\n"


def _tail(path, n):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            rows = f.read().splitlines()
    except OSError:
        return ""
    keep = [r for r in rows if r.strip()][-n:]
    return "\n".join(r[:300] for r in keep)
