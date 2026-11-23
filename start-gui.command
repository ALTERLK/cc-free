#!/bin/sh
# cc-free (macOS): double-click to open the GUI in its own window (gui/launcher.py). This Terminal window may close at
# once; the launcher keeps running on its own and ends cc-free when the last cc-free window has closed.
# Uses python3 from PATH, Homebrew's, or the one named in CC_FREE_PYTHON. Windows: start-gui.bat.
cd "$(dirname "$0")" || exit 1
PY=""
# the first one that is 3.10 or newer (macOS's own /usr/bin/python3 is 3.9)
for p in "${CC_FREE_PYTHON:-}" "$(command -v python3 2>/dev/null)" /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  [ -n "$p" ] && [ -x "$p" ] || continue
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "cc-free: Python 3.10 or newer was not found. Install it (brew install python) or set CC_FREE_PYTHON."
  read -r _
  exit 1
fi
mkdir -p gui/state
nohup "$PY" -I -X utf8 gui/launcher.py >> gui/state/launcher.out 2>&1 &
echo "cc-free is starting (its window opens in a moment). You can close this Terminal window."
