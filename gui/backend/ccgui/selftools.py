"""selftools.py - DESIGN 9u 3d: cc-free's own in-process MCP server "ccfree" (PROTOCOL.md 25: --mcp-config with
{"type": "sdk"} + initialize.sdkMcpServers; the engine wraps each JSON-RPC message in control_request mcp_message).

Two read-only tools over the conversation history the GUI already indexes (history.py), so the model can look up "how
did we do this last time" itself:
  search_history {query, limit?}  -> the matching earlier conversations: id, title, date, folder, a snippet
  read_history   {id, max_chars?} -> the user's messages and the visible answers of one conversation (no tool output)
Never the conversation asking (it has its own context). Key-shaped strings are blanked. policy.py allows mcp__ccfree__*.

DESIGN 9w 5d adds a third when a search service is set up and the model's own WebSearch can not work (websearch.py):
  web_search {query, count?}       -> titles, URLs, snippets
"""
import json
import time

from .memory import blank_secrets, conversation_since
from .websearch import TOOL as SEARCH_TOOL

SERVER = "ccfree"
TOOLS = [
    {"name": "search_history",
     "description": "Search the user's earlier conversations with this assistant (all projects) for words. Use it when the "
                    "user refers to something done before (\"like last time\", \"the script we wrote\"), or before redoing "
                    "work that may exist. Returns conversation ids, titles, dates, folders and a snippet; read one with "
                    "read_history.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "words that must all appear (any language)"},
         "limit": {"type": "integer", "description": "at most this many results (default 6, max 15)"}},
         "required": ["query"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "read_history",
     "description": "Read one earlier conversation found with search_history: the user's messages and the assistant's "
                    "answers (tool outputs left out), newest part last.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "the conversation id from search_history"},
         "max_chars": {"type": "integer", "description": "default 8000, max 20000"}},
         "required": ["id"]},
     "annotations": {"readOnlyHint": True}},
]


HISTORY_TOOLS = [t["name"] for t in TOOLS]


def tools_for(names):
    """The tool definitions of these names (history ones and / or web_search), in a fixed order."""
    return [t for t in TOOLS + [SEARCH_TOOL] if t["name"] in names]


def _int(v, default, lo, hi):
    return max(lo, min(hi, v)) if isinstance(v, int) and not isinstance(v, bool) else default


def _date(ms):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime((ms or 0) / 1000))
    except (OverflowError, OSError, ValueError):
        return "?"


def call(history, me, name, args):
    """-> (text, is_error)."""
    args = args if isinstance(args, dict) else {}
    if name == "search_history":
        q = " ".join(str(args.get("query") or "").split())[:200]
        if not q:
            return "query is empty", True
        n = _int(args.get("limit"), 6, 1, 15)
        rows = [r for r in history.list(q) if r.get("id") != me][:n]
        if not rows:
            return "No earlier conversation contains all of: %s" % q, False
        out = []
        for r in rows:
            snip = (r.get("snippet") or {}).get("text") or ""
            out.append("- id: %s\n  title: %s\n  date: %s\n  folder: %s\n  snippet: %s" % (
                r["id"], r.get("title") or "(untitled)", _date(r.get("updated")), r.get("cwd") or "?", snip))
        return blank_secrets("\n".join(out)), False
    if name == "read_history":
        sid = str(args.get("id") or "").strip()
        if not sid or sid == me:
            return "unknown conversation id", True
        path, tree = history.tree(sid)
        if not path or tree is None:
            return "no conversation with id %s" % sid, True
        rows = [(u, tree.rows[u].off) for u in tree.path()]
        text, _ = conversation_since(path, rows, None)
        cap = _int(args.get("max_chars"), 8000, 500, 20000)
        if len(text) > cap:
            text = "(earlier part left out)\n" + text[-cap:]
        meta = history.meta(sid) or {}
        head = "Conversation %s - %s (%s, %s)\n\n" % (sid, meta.get("title") or "", _date(meta.get("updated")), meta.get("cwd") or "?")
        return blank_secrets(head + (text or "(no messages)")), False
    return "unknown tool %s" % name, True


def handle(msg, history, me, names=None, search=None):
    """One JSON-RPC message from the engine -> the JSON-RPC answer. names: the tools this conversation has (default: the
    history ones); search: a websearch.WebSearch for web_search."""
    names = list(names) if names is not None else HISTORY_TOOLS
    msg = msg if isinstance(msg, dict) else {}
    mid, meth = msg.get("id"), msg.get("method")
    if mid is None:                                  # a notification (notifications/initialized ...)
        return {"jsonrpc": "2.0", "result": {}}
    if meth == "initialize":
        res = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
               "capabilities": {"tools": {}}, "serverInfo": {"name": SERVER, "version": "1.0"}}
    elif meth == "tools/list":
        res = {"tools": tools_for(names)}
    elif meth == "tools/call":
        p = msg.get("params") or {}
        try:
            if p.get("name") not in names:
                text, err = "unknown tool %s" % p.get("name"), True
            elif p.get("name") == SEARCH_TOOL["name"]:
                text, err = search.tool_call(p.get("arguments")) if search is not None else ("web search is off", True)
            else:
                text, err = call(history, me, p.get("name"), p.get("arguments"))
        except Exception as e:                       # noqa: BLE001 - a broken index must not hang the engine
            text, err = "%s failed (%s)" % (p.get("name"), type(e).__name__), True
        res = {"content": [{"type": "text", "text": text}]}
        if err:
            res["isError"] = True
    elif meth == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % meth}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def config_doc():
    return {"mcpServers": {SERVER: {"type": "sdk", "name": SERVER}}}


def config_json():
    return json.dumps(config_doc())
