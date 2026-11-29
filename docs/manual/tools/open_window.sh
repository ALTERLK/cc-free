#!/bin/sh
# Opens one extra cc-free window for recording the manual: on the running cc-free (its launch link is read from the
# window the launcher opened), in a throw-away browser profile with Chrome's DevTools port on 127.0.0.1 only.
#   docs/manual/tools/open_window.sh <profile dir> [devtools port]
set -eu
PROFILE="$1"
PORT="${2:-9333}"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
URL="$(ps -ax -o command | grep -- '--user-data-dir=.*browser-profile' | grep -o -- '--app=http[^ ]*token=[^ ]*' | head -1 | cut -c7-)"
[ -n "$URL" ] || { echo "cc-free is not running (no launcher window found)" >&2; exit 2; }
mkdir -p "$PROFILE"
exec "$CHROME" --user-data-dir="$PROFILE" --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 \
  --app="$URL" --window-size=1280,860 --window-position=80,60 --no-first-run --no-default-browser-check \
  --disable-sync --disable-extensions --disable-component-update --disable-background-networking --disable-default-apps \
  --use-mock-keychain --force-device-scale-factor=2 >/dev/null 2>&1
