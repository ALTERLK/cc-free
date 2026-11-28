"""fake_mcp.py - a stand-in for GitHub's remote MCP server (streamable HTTP, JSON answers), for offline tests (G8).

It listens on 127.0.0.1 only, never connects anywhere, and records every request (path, JSON-RPC method, the headers that
matter: authorization, x-mcp-toolsets, mcp-session-id) so tests can prove where the token came from and what was sent.

    /mcp            every tool (read and write)        like https://api.githubcopilot.com/mcp/
    /mcp/readonly   only the read tools                like https://api.githubcopilot.com/mcp/readonly
    X-MCP-Toolsets: issues,pull_requests   limits the tools to those toolsets (as GitHub's server does)

`token`: when set, a request without "Authorization: Bearer <token>" gets 401 (like GitHub with a bad token).
Tool calls answer "<tool> ok <arguments>" and are recorded in .calls."""
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# name -> (toolset, read only?, description)
TOOLS = {
    "get_me": ("context", True, "Get details of the authenticated GitHub user"),
    "search_repositories": ("repos", True, "Search GitHub repositories"),
    "get_file_contents": ("repos", True, "Get the contents of a file or directory"),
    "list_issues": ("issues", True, "List issues in a repository"),
    "get_issue": ("issues", True, "Get details of a specific issue"),
    "search_issues": ("issues", True, "Search for issues"),
    "create_issue": ("issues", False, "Create a new issue in a repository"),
    "add_issue_comment": ("issues", False, "Add a comment to an issue"),
    "list_pull_requests": ("pull_requests", True, "List pull requests"),
    "merge_pull_request": ("pull_requests", False, "Merge a pull request"),
    "create_or_update_file": ("repos", False, "Create or update a single file in a repository"),
    "delete_file": ("repos", False, "Delete a file from a repository"),
}


def tool_doc(name):
    ts, ro, desc = TOOLS[name]
    return {"name": name, "description": desc,
            "inputSchema": {"type": "object", "properties": {"owner": {"type": "string"}, "repo": {"type": "string"},
                                                             "query": {"type": "string"}, "issue_number": {"type": "number"}},
                            "additionalProperties": True},
            "annotations": {"title": desc, "readOnlyHint": ro}}


class FakeMcp:
    def __init__(self, port=0, token=None):
        self.token = token
        self.requests, self.calls, self.lock = [], [], threading.Lock()
        owner = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, extra=None):
                b = b"" if obj is None else json.dumps(obj).encode("utf-8")
                self.send_response(code)
                if obj is not None:
                    self.send_header("content-type", "application/json")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                if b:
                    self.wfile.write(b)

            def _rec(self, method):
                rec = {"path": self.path, "method": method, "auth": self.headers.get("authorization"),
                       "toolsets": self.headers.get("x-mcp-toolsets"), "session": self.headers.get("mcp-session-id"),
                       "headers": sorted(k.lower() for k in self.headers.keys())}
                with owner.lock:
                    owner.requests.append(rec)
                return rec

            def do_GET(self):
                self._rec("GET")
                self._send(405, {"error": "no SSE stream here"})

            def do_DELETE(self):
                self._rec("DELETE")
                self._send(200)

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                try:
                    msg = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._send(400, {"error": "bad json"})
                batch = msg if isinstance(msg, list) else [msg]
                for m in batch:
                    self._rec(m.get("method"))
                if owner.token and self.headers.get("authorization") != "Bearer " + owner.token:
                    return self._send(401, {"error": "Bad credentials"})
                path = self.path.split("?")[0].rstrip("/")
                if path not in ("/mcp", "/mcp/readonly"):
                    return self._send(404, {"error": "no such path"})
                ro = path.endswith("/readonly")
                sets = [s.strip() for s in (self.headers.get("x-mcp-toolsets") or "").split(",") if s.strip()]
                out = []
                for m in batch:
                    r = owner.answer(m, ro, sets)
                    if r is not None:
                        out.append(r)
                if not out:
                    return self._send(202)
                extra = {"mcp-session-id": owner.sid} if any(m.get("method") == "initialize" for m in batch) else None
                self._send(200, out if isinstance(msg, list) else out[0], extra)

        self.sid = uuid.uuid4().hex
        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):     # a client hanging up (the engine closing) is not news
                pass

        self.httpd = Server(("127.0.0.1", port), H)
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d/mcp" % self.port
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def tools(self, ro, sets):
        return [n for n, (ts, r, _) in TOOLS.items() if (r or not ro) and (not sets or "all" in sets or ts in sets)]

    def answer(self, m, ro, sets):
        mid, method = m.get("id"), m.get("method")
        if mid is None:                       # a notification
            return None
        if method == "initialize":
            pv = (m.get("params") or {}).get("protocolVersion") or "2025-06-18"
            res = {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "fake-github", "version": "0.1"}}
        elif method == "tools/list":
            res = {"tools": [tool_doc(n) for n in self.tools(ro, sets)]}
        elif method == "tools/call":
            p = m.get("params") or {}
            name = p.get("name")
            if name not in self.tools(ro, sets):
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool %s" % name}}
            with self.lock:
                self.calls.append((name, p.get("arguments")))
            text = json.dumps({"login": "fake-user", "id": 1}) if name == "get_me" else                 "%s ok %s" % (name, json.dumps(p.get("arguments"), sort_keys=True))
            res = {"content": [{"type": "text", "text": text}]}
        elif method == "ping":
            res = {}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}

    def reset(self):
        with self.lock:
            self.requests.clear()
            self.calls.clear()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
