#!/bin/sh
# Second, isolated Claude Code (macOS / Linux). All logic lives in cc-free.py (process-scoped, fail-closed);
# this only finds python3. Windows: cc-free.bat.
PY="${CC_FREE_PYTHON:-}"
[ -n "$PY" ] || PY="$(command -v python3 2>/dev/null)"
for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  [ -n "$PY" ] && break
  [ -x "$p" ] && PY="$p"
done
if [ -z "$PY" ]; then
  echo "cc-free: python3 not found. Install Python 3.10 or newer, or set CC_FREE_PYTHON." >&2
  exit 1
fi
exec "$PY" -I -X utf8 "$(dirname "$0")/cc-free.py" "$@"
