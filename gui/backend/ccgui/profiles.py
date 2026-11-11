"""Model profiles (profiles.json): names and launch options only - never keys.

The gateway reads `upstream` + `model` (+ G7: vision, effort, max_output) from the same file and routes by profile id;
this module reads what the GUI needs (display name, tools, system prompt file, auto-compact window, what the model can do)
and turns a profile into engine launch arguments. modelcfg.py changes the file.
"""
import json
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
TOOL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
MIN_AUTOCOMPACT = 100000            # the engine refuses anything smaller (PROTOCOL.md section 12)
EFFORTS = ("low", "medium", "high", "xhigh", "max")   # the engine's effort levels (--effort, PROTOCOL.md section 19)
THINK_OFF = "off"                   # DESIGN 9s: "不思考" - not an engine level; set_max_thinking_tokens 0 (PROTOCOL.md 25)
# What a model family takes when its profile does not say (DESIGN 9s). The SAME table as gateway\gateway.py FAMILIES
# (testkit\test_gateway_think.py compares them): effort levels and how the engine's other levels map onto them, whether
# thinking can be switched off, reasoning sent back, the context window and the default compaction window.
FAMILIES = (
    (re.compile(r"deepseek[-_.]?(v4|flash|pro)", re.I),
     {"effort": ["low", "high", "max"], "effort_map": {"medium": "high", "xhigh": "max"},
      "thinking_off": {"thinking": {"type": "disabled"}}, "reasoning_passback": "tools",
      "context_window": 1048576, "autocompact": 250000}),
)


def family_defaults(model):
    for rx, d in FAMILIES:
        if rx.search(str(model or "")):
            return d
    return {}


@dataclass
class Profile:
    id: str
    name: str
    upstream: str = "default"
    model: str = ""
    uncensored: bool = False
    tools: object = "on"                 # "on" | "off" | [tool names]
    system_prompt_file: Optional[str] = None
    autocompact: object = None           # None | "auto" | int >= 100000
    context_window: Optional[int] = None
    legacy: bool = False                 # synthetic profile: no profiles.json, engine started the old way
    vision: bool = False                 # G7: the model can look at images
    effort: tuple = ()                   # G7: effort levels the model takes (the gateway passes them on); () = none
    effort_map: Optional[dict] = None    # DESIGN 9s: engine level -> the level actually sent (e.g. medium -> high)
    thinking_off: bool = False           # DESIGN 9s: thinking can be switched off ("不思考")
    max_output: Optional[int] = None
    price: Optional[list] = None         # [input, output] USD per million tokens (shown only)

    def public(self):
        """What the browser may see (no paths)."""
        return {"id": self.id, "name": self.name, "uncensored": self.uncensored,
                "tools": self.tools if isinstance(self.tools, str) else list(self.tools),
                "model": self.model, "context_window": self.context_window, "legacy": self.legacy,
                "upstream": self.upstream, "vision": self.vision, "effort": list(self.effort),
                "effort_map": dict(self.effort_map or {}), "thinking_off": self.thinking_off,
                "max_output": self.max_output, "price": self.price}

    def default_window(self):
        """G10: the --autocompact value when no window was chosen for the conversation: the profile's own autocompact, else
        its context window (at least MIN_AUTOCOMPACT), else 'auto'."""
        if self.autocompact is not None:
            return self.autocompact
        if self.context_window:
            return max(MIN_AUTOCOMPACT, int(self.context_window))
        return "auto"

    def window_cap(self):
        """The largest window that may be chosen for this model (its context window; unknown -> the engine's 1,000,000)."""
        return max(MIN_AUTOCOMPACT, int(self.context_window)) if self.context_window else 1000000

    def launch_args(self, window=None) -> List[str]:
        # Always: the engine would otherwise keep the system prompt of the FIRST launch on --resume (PROTOCOL.md section 12).
        args = ["--system-prompt-snapshot", "off"]
        if self.tools == "off":
            args.append("--tools=")                      # NOT '--tools ""': an empty argument does not survive cmd -> powershell
        elif isinstance(self.tools, list):
            args += ["--tools", ",".join(self.tools)]
        if self.system_prompt_file:
            args += ["--system-prompt-file", self.system_prompt_file]
        # G10: --autocompact <n> IS the window the engine assumes (it compacts 33,000 before it); without it every model behind
        # the gateway counts as 1,000,000 (PROTOCOL.md section 23, g10_probe4). ALWAYS given, 'auto' too: the engine's own
        # "/autocompact N" writes N into its settings.json and a launch without the flag would take that (g10_probe8).
        if isinstance(window, int) and not isinstance(window, bool):
            window = min(max(MIN_AUTOCOMPACT, window), self.window_cap())
        else:
            window = self.default_window()
        args += ["--autocompact", str(window)]
        return args


def legacy_profile() -> Profile:
    return Profile(id="default", name="默认模型", legacy=True)


def _parse(pid, p, root, problems) -> Optional[Profile]:
    if not ID_RE.match(pid or ""):
        problems.append("profile id %r is not valid" % (pid,))
        return None
    if not isinstance(p, dict):
        problems.append("profile %s: not an object" % pid)
        return None
    tools = p.get("tools", "on")
    if isinstance(tools, list):
        tools = [str(t) for t in tools]
        if not tools or not all(TOOL_RE.match(t) for t in tools):
            problems.append("profile %s: bad tools list" % pid)
            return None
    elif tools not in ("on", "off"):
        problems.append("profile %s: tools must be 'on', 'off' or a list" % pid)
        return None
    spf = p.get("system_prompt_file")
    if spf:
        full = os.path.abspath(spf if os.path.isabs(spf) else os.path.join(root, spf))
        base = os.path.normcase(os.path.abspath(root))
        if not (os.path.normcase(full).startswith(base + os.sep) and os.path.isfile(full)):
            problems.append("profile %s: system_prompt_file must be an existing file inside %s" % (pid, root))
            return None
        spf = full
    ac = p.get("autocompact")
    if ac is not None and ac != "auto":
        if isinstance(ac, bool) or not isinstance(ac, int) or ac < MIN_AUTOCOMPACT:
            problems.append("profile %s: autocompact must be 'auto' or an integer >= %d" % (pid, MIN_AUTOCOMPACT))
            return None
    cw = p.get("context_window")
    if cw is not None and (isinstance(cw, bool) or not isinstance(cw, int) or cw < 1000):
        problems.append("profile %s: bad context_window" % pid)
        return None
    fam = family_defaults(p.get("model"))
    eff = p.get("effort", fam.get("effort"))
    eff = tuple(e for e in EFFORTS if e in eff) if isinstance(eff, list) else ()
    emap = p.get("effort_map", None if "effort" in p else fam.get("effort_map"))
    emap = {k: v for k, v in emap.items() if k in EFFORTS and v in eff} if isinstance(emap, dict) else {}
    toff = isinstance(p.get("thinking_off", fam.get("thinking_off")), dict)
    if cw is None and "context_window" not in p:
        cw = fam.get("context_window")
    if ac is None and "autocompact" not in p:
        ac = fam.get("autocompact")
    mo = p.get("max_output")
    mo = mo if isinstance(mo, int) and not isinstance(mo, bool) and mo > 0 else None
    pr = p.get("price")
    pr = [float(x) for x in pr] if isinstance(pr, list) and len(pr) == 2 and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) for x in pr) else None
    return Profile(id=pid, name=str(p.get("name") or p.get("label") or pid)[:60], upstream=str(p.get("upstream", "default")).lower(),
                   model=str(p.get("model") or ""), uncensored=bool(p.get("uncensored", False)), tools=tools,
                   system_prompt_file=spf, autocompact=ac, context_window=cw, vision=bool(p.get("vision", False)),
                   effort=eff, effort_map=emap, thinking_off=toff, max_output=mo, price=pr)


def load_profiles(path, root) -> Tuple[Optional[str], Dict[str, Profile], List[str]]:
    """-> (default id, {id: Profile}, problems). A missing file means 'legacy mode' (one synthetic profile)."""
    problems: List[str] = []
    try:
        with open(path, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        lp = legacy_profile()
        return lp.id, {lp.id: lp}, problems
    except (OSError, ValueError) as e:
        problems.append("profiles.json unreadable: %s" % type(e).__name__)
        lp = legacy_profile()
        return lp.id, {lp.id: lp}, problems
    out: Dict[str, Profile] = {}
    for pid, p in ((doc.get("profiles") or {}) if isinstance(doc, dict) else {}).items():
        prof = _parse(pid, p, root, problems)
        if prof:
            out[pid] = prof
    if not out:
        problems.append("profiles.json has no valid profile; using the legacy single model")
        lp = legacy_profile()
        return lp.id, {lp.id: lp}, problems
    default = doc.get("default")
    return (default if default in out else next(iter(out))), out, problems
