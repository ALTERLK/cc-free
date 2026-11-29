"""G7: model management - providers, models (= profiles), the vision model and the default effort, all in profiles.json;
one key per provider in <config dir>\\keys\\<provider>.key.

Keys are WRITE-ONLY here: this module writes or deletes a key file and checks whether one exists, and never reads one back
(the gateway is the only reader). Changing a provider's URL to another host deletes its key, so a key typed for one
host is never sent to another. The gateway re-reads profiles.json and the key files by itself (no restart).

profiles.json, version 2 (version 1 = only "default" + "profiles" - still read as it is):
  {"version": 2, "default": "<profile>", "vision": "<profile that can see>", "default_effort": "medium",
   "providers": {"<id>": {"name": "AnonRouter", "base_url": "https://...", "preset": "anonrouter"}},
   "profiles": {"<id>": {"name", "upstream": "<provider id>", "model", "tools", "uncensored", "vision", "effort": [...],
                         "max_output", "context_window", "price": [in, out]}}}
The provider "default" (and any UPSTREAM_<NAME>) comes from endpoint.env: only its display name may live here.
"""
import json
import os
import re
import tempfile
import threading
from urllib.parse import urlparse

from .profiles import EFFORTS, ID_RE

KEY_RE = re.compile(r"^[\x21-\x7e]{8,512}$")
BAD_HOSTS = ("anthropic.com", "claude.ai", "claude.com")
ENV_PROVIDER = "default"

# Ready-made providers the Settings page offers ("从服务商拉取" uses the provider's public catalog: free, no key).
PRESETS = {
    "anonrouter": {"name": "AnonRouter", "base_url": "https://api.anonrouter.ai/v1",
                   "note": "key 要在 AnonRouter 后台打开「兼容模式」才能用在这里（OpenAI 兼容接口）。模型目录是公开的，不用 key 也能拉取。",
                   "site": "https://anonrouter.ai"},
    # DESIGN 9s 1d: DeepSeek's own Anthropic-format endpoint - thinking, deferred tools and caching are native there
    # (PROTOCOL.md 25: 4SAPI also takes /messages but drops the thinking, so it stays on the OpenAI format)
    "deepseek": {"name": "DeepSeek 官方", "base_url": "https://api.deepseek.com/anthropic", "protocol": "anthropic",
                 "note": "DeepSeek 官方的 Anthropic 兼容接口：思考、提示缓存都是原生的，不经格式转换。key 在 platform.deepseek.com 申请。",
                 "site": "https://platform.deepseek.com"},
}
PROTOCOLS = ("openai", "anthropic")
GLM_PROFILE = {"name": "GLM-5.3 Flash Uncensored", "upstream": "anonrouter", "model": "z-ai/glm-5.3-flash-uncensored",
               # no vision: AnonRouter's catalog lists it, but its API answers 400 model_not_vision (checked 2026-11-25)
               "tools": "on", "uncensored": True, "vision": False, "effort": list(EFFORTS), "context_window": 1048576,
               "max_output": 131072, "price": [0.19, 0.64]}
# the model added with the DeepSeek preset (effort levels, thinking off and the windows come from profiles.FAMILIES)
DEEPSEEK_PROFILE = {"name": "DeepSeek V4.1 Flash（官方）", "upstream": "deepseek", "model": "deepseek-flash", "tools": "on",
                    "uncensored": False, "vision": False}
# the vision model added with the AnonRouter preset (Qwen3-VL is trained for screens / GUI grounding; Venice private routing)
QWEN_VL_PROFILE = {"name": "Qwen3-VL 235B（看图）", "upstream": "anonrouter", "model": "qwen/qwen3-vl-235b", "tools": "on",
                   "uncensored": False, "vision": True, "context_window": 128000, "max_output": 16384, "price": [0.242, 2.2]}


class ModelError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def url_problem(url):
    """Same rule as the gateway: https (plain http only on loopback), never an Anthropic host. None when fine."""
    try:
        u = urlparse(url or "")
        host = (u.hostname or "").lower()
    except ValueError:
        return "不是有效的网址"
    if u.scheme not in ("http", "https") or not host:
        return "要以 https:// 开头"
    if u.scheme != "https" and host not in ("127.0.0.1", "localhost", "::1"):
        return "只能用 https（http 只允许本机地址）"
    if any(host == b or host.endswith("." + b) for b in BAD_HOSTS):
        return "不能指向 Anthropic 自己的服务器"
    return None


def host_of(url):
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _clean_effort(v):
    if v is None:
        return []
    if not isinstance(v, list) or not all(x in EFFORTS for x in v):
        raise ModelError("bad_effort", "强度档位只能是 %s" % " / ".join(EFFORTS))
    return [e for e in EFFORTS if e in v]


def _pos_int(v, what, lo=1000, hi=100_000_000):
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ModelError("bad_number", "%s要是 %d 到 %d 之间的整数" % (what, lo, hi))
    return v


class ModelConfig:
    def __init__(self, path, keys_dir):
        self.path, self.keys_dir = path, keys_dir
        self.lock = threading.Lock()

    # ---- the file
    def load(self):
        try:
            with open(self.path, encoding="utf-8-sig") as f:
                doc = json.load(f)
        except FileNotFoundError:
            return {"version": 2, "profiles": {}}
        except (OSError, ValueError) as e:
            raise ModelError("unreadable", "profiles.json 读不了（%s），为了不弄坏它，先不改" % type(e).__name__, 409)
        if not isinstance(doc, dict) or not isinstance(doc.get("profiles", {}), dict):
            raise ModelError("unreadable", "profiles.json 的格式不对，为了不弄坏它，先不改", 409)
        return doc

    def save(self, doc):
        doc["version"] = 2
        d = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix=".profiles-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise ModelError("write_failed", "写不了 profiles.json（%s）" % type(e).__name__, 500)

    # ---- keys (write-only)
    def key_path(self, pid):
        if not ID_RE.match(pid or ""):
            raise ModelError("bad_id", "服务商名字只能用小写字母、数字、- 和 _")
        return os.path.join(self.keys_dir, pid + ".key")

    def protocol_of(self, pid):
        """DESIGN 9w: "anthropic" when this provider takes Anthropic's format as it is (9s), else "openai"."""
        p = (self.load().get("providers") or {}).get(str(pid or "").lower())
        return "anthropic" if isinstance(p, dict) and p.get("protocol") == "anthropic" else "openai"

    def has_key(self, pid):
        try:
            return os.path.getsize(self.key_path(pid)) > 0
        except (OSError, ModelError):
            return False

    def set_key(self, pid, key):
        """Write (key = str) or delete (key = None) a provider's key. Returns nothing about the key itself."""
        with self.lock:
            doc = self.load()
            p = (doc.get("providers") or {}).get(pid)
            if not isinstance(p, dict) or not p.get("base_url"):
                raise ModelError("no_provider", "只能给设置页里添加的服务商填 key（endpoint.env 里的服务商，key 也在那个文件里改）", 404)
            path = self.key_path(pid)
            if key is None:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    raise ModelError("write_failed", "删不掉 key 文件（%s）" % type(e).__name__, 500)
                return
            key = str(key).strip()
            if key.lower().startswith("bearer "):
                key = key[7:].strip()
            if not KEY_RE.match(key):
                raise ModelError("bad_key", "这不像一个 API key：要是一整串没有空格的字符（8 到 512 个）")
            os.makedirs(self.keys_dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".key-", suffix=".tmp", dir=self.keys_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(key)
                os.replace(tmp, path)
            except OSError as e:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise ModelError("write_failed", "写不了 key 文件（%s）" % type(e).__name__, 500)

    # ---- what the Settings page shows
    def view(self, gw=None):
        """Providers and their key state (never a key), the raw model entries, options and presets. `gw` = the gateway's
        /_cc/status (or None): it knows endpoint.env's providers and which keys it can use."""
        doc = self.load()
        gwp = {p["id"]: p for p in (gw or {}).get("providers") or []}
        provs = []
        names = {}
        for pid, p in (doc.get("providers") or {}).items():
            if isinstance(p, dict):
                names[pid] = str(p.get("name") or pid)
        used = {str((p or {}).get("upstream", ENV_PROVIDER)).lower() for p in (doc.get("profiles") or {}).values() if isinstance(p, dict)}
        env_ids = [i for i, p in gwp.items() if p.get("source") == "env"] or ([ENV_PROVIDER] if ENV_PROVIDER in used else [])
        for pid in env_ids:
            provs.append({"id": pid, "name": names.get(pid) or (gwp.get(pid) or {}).get("name") or pid, "source": "env",
                          "host": (gwp.get(pid) or {}).get("host"), "has_key": bool((gwp.get(pid) or {}).get("key")) if gw else None,
                          "base_url": None, "preset": None, "editable": False, "protocol": "openai"})
        for pid, p in (doc.get("providers") or {}).items():
            if pid in env_ids or not isinstance(p, dict) or not p.get("base_url"):
                continue
            pre = PRESETS.get(p.get("preset") or "")
            provs.append({"id": pid, "name": names[pid], "source": "file", "host": host_of(p.get("base_url")),
                          "base_url": p.get("base_url"), "has_key": self.has_key(pid), "preset": p.get("preset"),
                          "protocol": p.get("protocol") if p.get("protocol") in PROTOCOLS else "openai",
                          "note": pre["note"] if pre else None, "problem": url_problem(p.get("base_url")), "editable": True,
                          "used_by": sorted(k for k, v in (doc.get("profiles") or {}).items()
                                            if isinstance(v, dict) and str(v.get("upstream", ENV_PROVIDER)).lower() == pid)})
        return {"providers": provs, "vision": doc.get("vision"), "default": doc.get("default"),
                "default_effort": doc.get("default_effort") if doc.get("default_effort") in EFFORTS else "medium",
                "presets": [dict(v, id=k) for k, v in PRESETS.items()], "efforts": list(EFFORTS), "file": self.path,
                "keys_dir": self.keys_dir}

    # ---- changes
    def set_provider(self, pid, name=None, base_url=None, preset=None, protocol=None):
        """Add or change a provider. -> {"key_removed": bool}. A new host drops the old key. protocol: "openai" (default) or
        "anthropic" (DESIGN 9s: the gateway forwards Anthropic's format as it is)."""
        if protocol is not None and protocol not in PROTOCOLS:
            raise ModelError("bad_protocol", "接口格式只能是 OpenAI 兼容或 Anthropic 原生")
        if preset:
            pre = PRESETS.get(preset)
            if not pre:
                raise ModelError("bad_preset", "没有这个预设")
            pid = pid or preset
            name = name or pre["name"]
            base_url = base_url or pre["base_url"]
            protocol = protocol or pre.get("protocol")
        if not ID_RE.match(pid or ""):
            raise ModelError("bad_id", "服务商 ID 只能用小写字母、数字、- 和 _，以字母或数字开头，最多 32 个字符")
        with self.lock:
            doc = self.load()
            provs = doc.setdefault("providers", {})
            old = provs.get(pid) if isinstance(provs.get(pid), dict) else {}
            if pid == ENV_PROVIDER or (old and not old.get("base_url") and not base_url):
                provs[pid] = dict(old, name=str(name or old.get("name") or pid).strip()[:60])  # endpoint.env provider: name only
                self.save(doc)
                return {"key_removed": False}
            base_url = str(base_url or old.get("base_url") or "").strip().rstrip("/")
            why = url_problem(base_url)
            if why:
                raise ModelError("bad_url", "服务商地址不行：" + why)
            removed = False
            if old.get("base_url") and host_of(old["base_url"]) != host_of(base_url) and self.has_key(pid):
                os.remove(self.key_path(pid))          # a key typed for one host never goes to another
                removed = True
            entry = dict(old, name=str(name or old.get("name") or pid).strip()[:60] or pid, base_url=base_url)
            if preset:
                entry["preset"] = preset
            if protocol == "anthropic":
                entry["protocol"] = "anthropic"
            elif protocol == "openai":
                entry.pop("protocol", None)
            provs[pid] = entry
            self.save(doc)
            return {"key_removed": removed}

    def remove_provider(self, pid):
        with self.lock:
            doc = self.load()
            users = [k for k, v in (doc.get("profiles") or {}).items()
                     if isinstance(v, dict) and str(v.get("upstream", ENV_PROVIDER)).lower() == pid]
            if users:
                raise ModelError("in_use", "还有模型在用这个服务商（%s），先删掉它们" % "、".join(users), 409)
            if pid not in (doc.get("providers") or {}):
                raise ModelError("no_provider", "没有这个服务商", 404)
            del doc["providers"][pid]
            self.save(doc)
        try:
            os.remove(self.key_path(pid))
        except OSError:
            pass

    def set_profile(self, pid, fields, create=False):
        """Add (create=True) or change a model entry; fields not given keep their value, unknown keys stay untouched."""
        if not ID_RE.match(pid or ""):
            raise ModelError("bad_id", "模型 ID 只能用小写字母、数字、- 和 _，以字母或数字开头，最多 32 个字符")
        with self.lock:
            doc = self.load()
            profs = doc.setdefault("profiles", {})
            if create and pid in profs:
                raise ModelError("exists", "已经有一个叫 %s 的模型了" % pid, 409)
            if not create and pid not in profs:
                raise ModelError("no_profile", "没有这个模型", 404)
            p = dict(profs.get(pid) or {})
            f = fields or {}
            if "name" in f or create:
                p["name"] = str(f.get("name") or p.get("name") or pid).strip()[:60] or pid
            if "upstream" in f or create:
                up = str(f.get("upstream") or ENV_PROVIDER).lower()
                provs = doc.get("providers") or {}
                if up != ENV_PROVIDER and not (isinstance(provs.get(up), dict) and provs[up].get("base_url")):
                    raise ModelError("no_provider", "没有这个服务商：%s" % up, 404)
                p["upstream"] = up
            if "model" in f or create:
                m = str(f.get("model") or "").strip()
                if not m or len(m) > 200 or any(c.isspace() for c in m):
                    raise ModelError("bad_model", "要填服务商那边的模型 ID（不能有空格）")
                p["model"] = m
            for k in ("vision", "uncensored"):
                if k in f:
                    p[k] = bool(f[k])
            if "tools" in f:
                if f["tools"] not in ("on", "off"):
                    raise ModelError("bad_tools", "工具只能是开或关")
                p["tools"] = f["tools"]
            if "effort" in f:
                p["effort"] = _clean_effort(f["effort"])
            if "max_output" in f:
                p["max_output"] = _pos_int(f["max_output"], "输出上限", 256, 10_000_000)
            if "context_window" in f:
                p["context_window"] = _pos_int(f["context_window"], "上下文长度")
            if "price" in f:
                pr = f["price"]
                if pr is not None and not (isinstance(pr, list) and len(pr) == 2 and all(
                        isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < 10000 for x in pr)):
                    raise ModelError("bad_price", "价格要是 [输入, 输出]（每百万 token 的美元数）")
                p["price"] = pr
            for k in [k for k, v in p.items() if v is None]:
                del p[k]
            profs[pid] = p
            if not doc.get("default") or doc["default"] not in profs:
                doc["default"] = pid
            self.save(doc)

    def remove_profile(self, pid):
        with self.lock:
            doc = self.load()
            profs = doc.get("profiles") or {}
            if pid not in profs:
                raise ModelError("no_profile", "没有这个模型", 404)
            if len(profs) == 1:
                raise ModelError("last_one", "这是最后一个模型，不能删", 409)
            del profs[pid]
            if doc.get("default") == pid:
                doc["default"] = next(iter(profs))
            if doc.get("vision") == pid:
                doc.pop("vision", None)
            self.save(doc)

    def set_options(self, default=None, vision=None, default_effort=None, clear_vision=False):
        with self.lock:
            doc = self.load()
            profs = doc.get("profiles") or {}
            if default is not None:
                if default not in profs:
                    raise ModelError("no_profile", "没有这个模型", 404)
                doc["default"] = default
            if clear_vision:
                doc.pop("vision", None)
            elif vision is not None:
                if vision not in profs or not (profs[vision] or {}).get("vision"):
                    raise ModelError("not_vision", "看图模型要选一个能看图的模型")
                doc["vision"] = vision
            if default_effort is not None:
                if default_effort not in EFFORTS:
                    raise ModelError("bad_effort", "强度档位只能是 %s" % " / ".join(EFFORTS))
                doc["default_effort"] = default_effort
            self.save(doc)
