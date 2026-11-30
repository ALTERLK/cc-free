#!/bin/sh
# Start the local Anthropic->OpenAI translator (127.0.0.1:4010) for terminal use of cc-free.sh. Keep this window open.
# Windows: start-gateway.bat. (The GUI starts the gateway by itself.)
PY="${CC_FREE_PYTHON:-$(command -v python3 2>/dev/null)}"
[ -n "$PY" ] || { [ -x /opt/homebrew/bin/python3 ] && PY=/opt/homebrew/bin/python3; }
export NO_PROXY=127.0.0.1,localhost
exec "$PY" -I -X utf8 "$(dirname "$0")/gateway.py" --port 4010
