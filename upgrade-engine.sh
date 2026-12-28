#!/bin/sh
# cc-free: upgrade the Claude Code engine from a terminal (the same as 设置 - 引擎 in the window). Windows: upgrade-engine.bat.
#   ./upgrade-engine.sh               status;   --to latest | --to 2.1.332   install, check (free), switch if the check passes
#   --check 2.1.332   --switch 2.1.332   --rollback
PY="${CC_FREE_PYTHON:-$(command -v python3 2>/dev/null)}"
[ -n "$PY" ] || { [ -x /opt/homebrew/bin/python3 ] && PY=/opt/homebrew/bin/python3; }
if [ -z "$PY" ]; then
  echo "cc-free: python3 not found. Install Python 3.10 or newer, or set CC_FREE_PYTHON." >&2
  exit 1
fi
exec "$PY" -I -X utf8 "$(dirname "$0")/gui/tools/upgrade_engine.py" "$@"
