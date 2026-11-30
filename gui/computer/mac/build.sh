#!/bin/sh
# Build the cc-free computer-control helper (macOS) from main.swift with the Xcode command line tools: swiftc and the
# system frameworks only, nothing is downloaded. Output: gui/computer/mac/build.noindex/cc-free Computer.app (not in git;
# ".noindex" keeps Spotlight - and so the Launchpad / Apps list - from showing this helper as an app to open),
# signed ad hoc as com.ccfree.computer. The stamp file records the sources' hash: unchanged sources are not rebuilt,
# because macOS ties the 辅助功能 / 屏幕录制 permissions to this exact build (a rebuild asks for them again).
# When a build replaces an older one, the old build's permission records are removed (tccutil, this bundle id only):
# they no longer work for the new build, yet they stay switched on in System Settings and keep macOS from asking.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/build.noindex"
APP="$OUT/cc-free Computer.app"
HASH="$(cat "$HERE/main.swift" "$HERE/Info.plist" | shasum -a 256 | cut -c1-64)"
if [ -x "$APP/Contents/MacOS/ccfree-computer" ] && [ "$(cat "$OUT/stamp" 2>/dev/null)" = "$HASH" ] && [ "${1:-}" != "--force" ]; then
  echo "up to date: $APP"
  exit 0
fi
command -v swiftc >/dev/null 2>&1 || { echo "swiftc not found: run  xcode-select --install" >&2; exit 3; }
TMP="$OUT/.building"
rm -rf "$TMP"
mkdir -p "$TMP/cc-free Computer.app/Contents/MacOS"
swiftc -O -swift-version 5 -o "$TMP/cc-free Computer.app/Contents/MacOS/ccfree-computer" "$HERE/main.swift" 2>"$TMP/swiftc.log" || {
  cat "$TMP/swiftc.log" >&2; exit 4; }
cp "$HERE/Info.plist" "$TMP/cc-free Computer.app/Contents/Info.plist"
codesign --force --sign - --identifier com.ccfree.computer "$TMP/cc-free Computer.app" >/dev/null 2>&1
OLD=0
[ -d "$APP" ] && OLD=1
rm -rf "$APP"
mv "$TMP/cc-free Computer.app" "$APP"
rm -rf "$TMP"
echo "$HASH" > "$OUT/stamp"
if [ "$OLD" = 1 ]; then
  tccutil reset Accessibility com.ccfree.computer >/dev/null 2>&1 || true
  tccutil reset ScreenCapture com.ccfree.computer >/dev/null 2>&1 || true
  echo "old permission records of com.ccfree.computer removed: macOS will ask again"
fi
echo "built: $APP"
