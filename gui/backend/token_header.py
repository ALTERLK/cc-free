"""token_header.py - G8: the engine's headersHelper for cc-free's connectors (PROTOCOL.md 20).

The engine runs this on every connection to a connector and puts what it prints on the request:
    {"Authorization": "Bearer <token>", "X-MCP-Toolsets": "<toolsets>"}
The token is read from <keys dir>\\<id>.token (typed into cc-free's Settings), so it is never in the engine's config,
command line, environment or logs. The model cannot read the keys folder (deny rules) nor run this script (policy.py)."""
import argparse
import json
import os
import re
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys-dir", required=True)
    ap.add_argument("--id", required=True)
    ap.add_argument("--toolsets", default="")
    a = ap.parse_args()
    if not re.match(r"^[a-z0-9_-]{1,32}$", a.id):
        sys.stderr.write("bad connector id\n")
        return 2
    try:
        with open(os.path.join(a.keys_dir, a.id + ".token"), encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        token = ""
    if not token:
        sys.stderr.write("cc-free: no token for connector %s - add it in Settings (Connectors)\n" % a.id)
        return 1
    headers = {"Authorization": "Bearer " + token}
    sets = ",".join(t for t in a.toolsets.split(",") if re.match(r"^[a-z_]{1,40}$", t))
    if sets:
        headers["X-MCP-Toolsets"] = sets
    sys.stdout.write(json.dumps(headers))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
