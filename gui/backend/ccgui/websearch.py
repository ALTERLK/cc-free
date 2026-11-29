"""websearch.py - DESIGN 9w 5d: a web search the model can use when the engine's own WebSearch can not work.

The engine's WebSearch is a server tool of Anthropic's API: through the gateway's OpenAI conversion it does nothing. With
a provider on the Anthropic-format protocol (DeepSeek's own endpoint, DESIGN 9s) it is passed on as it is, and the
provider searches. For every other model cc-free offers mcp__ccfree__web_search (selftools.py) from one of these:
  bocha    博查 (api.bochaai.com, China)          key
  tavily   Tavily (api.tavily.com)                key
  brave    Brave Search (api.search.brave.com)    key
  searxng  your own SearXNG (format=json)         a URL, no key
Settings in <gui>\\websearch.json; the key write-only in <config dir>\\keys\\search-<provider>.key (never sent to the
browser, never in a prompt). The backend calls the service itself - the engine and the model never see the key.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .memory import blank_secrets

PROVIDERS = {
    "bocha": {"name": "博查", "key": True, "site": "https://open.bochaai.com"},
    "tavily": {"name": "Tavily", "key": True, "site": "https://tavily.com"},
    "brave": {"name": "Brave Search", "key": True, "site": "https://brave.com/search/api/"},
    "searxng": {"name": "SearXNG（自己搭的）", "key": False, "site": "https://docs.searxng.org"},
}
URLS = {"bocha": "https://api.bochaai.com/v1/web-search", "tavily": "https://api.tavily.com/search",
        "brave": "https://api.search.brave.com/res/v1/web/search"}
DEFAULTS = {"provider": None, "count": 6, "searxng_url": ""}
KEY_RE = re.compile(r"^[\x21-\x7e]{8,300}$")
TOOL = {"name": "web_search",
        "description": "Search the web. Use it for anything that may have changed after your training or that you are not "
                       "sure of: current versions, docs, error messages, news, prices. Returns titles, URLs and snippets; "
                       "open a page with WebFetch when the snippet is not enough. Write the query like a search engine query.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "the search words"},
            "count": {"type": "integer", "description": "how many results (default 6, max 10)"}},
            "required": ["query"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": True}}


class SearchError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _post(url, body, headers, timeout):
    rq = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                headers=dict({"content-type": "application/json", "user-agent": "cc-free"}, **headers))
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        return json.loads(r.read(4 * 1048576).decode("utf-8", "replace"))


def _get(url, headers, timeout):
    rq = urllib.request.Request(url, headers=dict({"accept": "application/json", "user-agent": "cc-free"}, **headers))
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        return json.loads(r.read(4 * 1048576).decode("utf-8", "replace"))


def searxng_problem(url):
    try:
        u = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return "地址不对"
    if u.scheme not in ("http", "https") or not u.hostname:
        return "要 http:// 或 https:// 开头的地址"
    return None


def parse(provider, doc):
    """A service's answer -> [{"title", "url", "snippet", "date"}]."""
    rows = []
    if provider == "bocha":
        for r in (((doc.get("data") or {}).get("webPages") or {}).get("value") or []):
            rows.append({"title": r.get("name"), "url": r.get("url"), "snippet": r.get("summary") or r.get("snippet"),
                         "date": r.get("datePublished") or r.get("dateLastCrawled")})
    elif provider == "tavily":
        for r in doc.get("results") or []:
            rows.append({"title": r.get("title"), "url": r.get("url"), "snippet": r.get("content"), "date": r.get("published_date")})
    elif provider == "brave":
        for r in ((doc.get("web") or {}).get("results") or []):
            rows.append({"title": r.get("title"), "url": r.get("url"), "snippet": re.sub(r"</?strong>", "", r.get("description") or ""),
                         "date": r.get("age") or r.get("page_age")})
    elif provider == "searxng":
        for r in doc.get("results") or []:
            rows.append({"title": r.get("title"), "url": r.get("url"), "snippet": r.get("content"), "date": r.get("publishedDate")})
    return [{k: (str(v)[:600] if v else "") for k, v in r.items()} for r in rows if r.get("url")]


def render(query, rows):
    if not rows:
        return "No results for: %s" % query
    out = ["Web results for: %s" % query]
    for i, r in enumerate(rows, 1):
        out.append("%d. %s\n   %s%s\n   %s" % (i, r["title"] or "(no title)", r["url"], ("  (%s)" % r["date"][:10]) if r["date"] else "",
                                             " ".join((r["snippet"] or "").split())[:400]))
    return blank_secrets("\n".join(out))


class WebSearch:
    def __init__(self, cfg, post=None, get=None):
        self.cfg = cfg
        self.post = post or _post
        self.get = get or _get
        self.lock = threading.Lock()
        self.today = {"day": None, "calls": 0, "failed": 0}

    def path(self):
        return self.cfg.gui_dir("websearch.json")

    def key_path(self, provider):
        if provider not in PROVIDERS:
            raise SearchError("bad_provider", "没有这个搜索服务")
        return os.path.join(self.cfg.keys_dir(), "search-%s.key" % provider)

    def settings(self):
        try:
            with open(self.path(), encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            doc = {}
        s = dict(DEFAULTS)
        if isinstance(doc, dict):
            if doc.get("provider") in PROVIDERS:
                s["provider"] = doc["provider"]
            if isinstance(doc.get("count"), int) and 1 <= doc["count"] <= 10:
                s["count"] = doc["count"]
            if isinstance(doc.get("searxng_url"), str) and not searxng_problem(doc["searxng_url"]):
                s["searxng_url"] = doc["searxng_url"]
        return s

    def has_key(self, provider):
        try:
            return os.path.getsize(self.key_path(provider)) > 0
        except OSError:
            return False

    def ready(self):
        s = self.settings()
        p = s["provider"]
        if not p:
            return False
        return bool(s["searxng_url"]) if p == "searxng" else self.has_key(p)

    def status(self):
        s = self.settings()
        return {"settings": s, "ready": self.ready(), "today": dict(self._today()),
                "providers": [dict(v, id=k, has_key=self.has_key(k) if v["key"] else None) for k, v in PROVIDERS.items()]}

    def set_settings(self, body):
        body = body if isinstance(body, dict) else {}
        s = self.settings()
        if "provider" in body:
            if body["provider"] not in list(PROVIDERS) + [None, ""]:
                raise SearchError("bad_provider", "没有这个搜索服务")
            s["provider"] = body["provider"] or None
        if "count" in body:
            if not (isinstance(body["count"], int) and not isinstance(body["count"], bool) and 1 <= body["count"] <= 10):
                raise SearchError("bad_count", "结果数要在 1 到 10 之间")
            s["count"] = body["count"]
        if "searxng_url" in body:
            u = str(body["searxng_url"] or "").strip()
            if u and searxng_problem(u):
                raise SearchError("bad_url", "SearXNG 地址：%s" % searxng_problem(u))
            s["searxng_url"] = u.rstrip("/")
        os.makedirs(os.path.dirname(self.path()), exist_ok=True)
        tmp = self.path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path())
        return self.status()

    def set_key(self, provider, key):
        """Write-only: the key goes into its file and is never read back to the browser. "" removes it."""
        path = self.key_path(provider)
        if not PROVIDERS[provider]["key"]:
            raise SearchError("no_key", "这个服务不用 key")
        key = str(key or "").strip()
        if not key:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            return self.status()
        if not KEY_RE.match(key):
            raise SearchError("bad_key", "key 的格式不对（8–300 个字符，不能有空格）")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(key)
        os.replace(tmp, path)
        return self.status()

    def _key(self, provider):
        with open(self.key_path(provider), encoding="utf-8") as f:
            return f.read().strip()

    def _today(self):
        day = time.strftime("%Y-%m-%d")
        if self.today["day"] != day:
            self.today = {"day": day, "calls": 0, "failed": 0}
        return self.today

    def search(self, query, count=None, timeout=20):
        """-> [{"title", "url", "snippet", "date"}]; raises SearchError."""
        q = " ".join(str(query or "").split())[:400]
        if not q:
            raise SearchError("empty", "query is empty")
        s = self.settings()
        p = s["provider"]
        if not p or not self.ready():
            raise SearchError("not_ready", "web search is not set up (设置 → 网页搜索)", 409)
        n = count if isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= 10 else s["count"]
        with self.lock:
            self._today()["calls"] += 1
        try:
            if p == "bocha":
                doc = self.post(URLS[p], {"query": q, "count": n, "summary": True, "freshness": "noLimit"},
                                {"authorization": "Bearer " + self._key(p)}, timeout)
            elif p == "tavily":
                doc = self.post(URLS[p], {"query": q, "max_results": n, "search_depth": "basic"},
                                {"authorization": "Bearer " + self._key(p)}, timeout)
            elif p == "brave":
                doc = self.get(URLS[p] + "?" + urllib.parse.urlencode({"q": q, "count": n}),
                               {"x-subscription-token": self._key(p)}, timeout)
            else:
                doc = self.get(s["searxng_url"] + "/search?" + urllib.parse.urlencode({"q": q, "format": "json"}), {}, timeout)
            if not isinstance(doc, dict):
                raise ValueError("not an object")
            return parse(p, doc)[:n]
        except SearchError:
            raise
        except urllib.error.HTTPError as e:
            self._failed()
            raise SearchError("upstream", "the search service answered HTTP %s%s" % (
                e.code, " (key wrong or out of quota?)" if e.code in (401, 403, 429) else ""), 502)
        except Exception as e:                       # noqa: BLE001 - offline, a slow service, an answer that is not JSON
            self._failed()
            raise SearchError("upstream", "the search failed (%s)" % type(getattr(e, "reason", e)).__name__, 502)

    def _failed(self):
        with self.lock:
            self._today()["failed"] += 1

    def tool_call(self, args):
        """For selftools: -> (text, is_error)."""
        args = args if isinstance(args, dict) else {}
        q = str(args.get("query") or "")
        try:
            return render(" ".join(q.split()), self.search(q, args.get("count"))), False
        except SearchError as e:
            return e.message, True

    def test(self):
        try:
            rows = self.search("cc-free test", 2)
            return {"ok": True, "results": len(rows), "first": (rows[0]["title"] if rows else None)}
        except SearchError as e:
            return {"ok": False, "error": e.message}
