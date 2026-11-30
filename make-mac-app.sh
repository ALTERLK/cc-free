#!/bin/sh
# cc-free (macOS): builds cc-free.app - double-click it (or click it in the Dock / Launchpad / Spotlight) to open the GUI,
# the same as start-gui.command but with cc-free's own icon and no Terminal window.
#
#   ./make-mac-app.sh --install   -> ~/Applications/cc-free.app (Launchpad / Spotlight find it there)
#   ./make-mac-app.sh             -> cc-free.app in this folder instead (not in git)
# Only one of them at a time: two copies would show up as two cc-free apps.
#
# The app is a small shell script: it finds Python 3.10+ and starts gui/launcher.py of THIS cc-free folder (its path is
# written into the app, so a copy elsewhere still finds it; rebuild after moving the folder). Nothing is downloaded.
# The icon is gui/web/icon.icns (drawn by gui/tools/make_mac_icon.swift). Windows: start-gui.bat.
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
ID="com.ccfree.app"
LSR=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
if [ "${1:-}" = "--install" ]; then
  APP="$HOME/Applications/cc-free.app"
  OTHER="$ROOT/cc-free.app"
else
  APP="$ROOT/cc-free.app"
  OTHER="$HOME/Applications/cc-free.app"
fi
if [ -e "$APP" ] && [ "$(/usr/bin/defaults read "$APP/Contents/Info" CFBundleIdentifier 2>/dev/null)" != "$ID" ]; then
  echo "$APP exists and is not cc-free's: left alone" >&2
  exit 5
fi
# built out of Spotlight's sight (.noindex), so a half-made app is never listed
BUILDDIR="$ROOT/gui/state/app.noindex"
TMP="$BUILDDIR/cc-free.app"
rm -rf "$TMP"
mkdir -p "$TMP/Contents/MacOS" "$TMP/Contents/Resources"
cp "$ROOT/gui/web/icon.icns" "$TMP/Contents/Resources/icon.icns"
cat > "$TMP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>cc-free</string>
  <key>CFBundleDisplayName</key><string>cc-free</string>
  <key>CFBundleIdentifier</key><string>$ID</string>
  <key>CFBundleExecutable</key><string>cc-free</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
EOF
# the app's program: the cc-free folder is the one this app sits in, else the one it was built from
cat > "$TMP/Contents/MacOS/cc-free" <<EOF
#!/bin/sh
HERE="\$(cd "\$(dirname "\$0")/../../.." && pwd)"
ROOT="$ROOT"
[ -f "\$HERE/cc-free.py" ] && [ -f "\$HERE/gui/launcher.py" ] && ROOT="\$HERE"
alert() {
  /usr/bin/osascript -e 'on run argv' -e 'display alert "cc-free" message (item 1 of argv) as critical' -e 'end run' "\$1" >/dev/null 2>&1
}
if [ ! -f "\$ROOT/gui/launcher.py" ]; then
  alert "找不到 cc-free 文件夹：\$ROOT。cc-free 文件夹挪过地方的话，在新位置运行 make-mac-app.sh 重新生成。"
  exit 1
fi
# apps get a bare PATH (/usr/bin:/bin:...): add Homebrew's, as a Terminal would have it
PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
export PATH
PY=""
for p in "\${CC_FREE_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 "\$(command -v python3 2>/dev/null)"; do
  [ -n "\$p" ] && [ -x "\$p" ] || continue
  if "\$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="\$p"; break; fi
done
if [ -z "\$PY" ]; then
  alert "没有找到 Python 3.10 或更新的版本。请先安装（brew install python），再打开 cc-free。"
  exit 1
fi
cd "\$ROOT" || exit 1
mkdir -p gui/state
nohup "\$PY" -I -X utf8 gui/launcher.py >> gui/state/launcher.out 2>&1 &
exit 0
EOF
chmod 755 "$TMP/Contents/MacOS/cc-free"
codesign --force --sign - --identifier "$ID" "$TMP" >/dev/null 2>&1 || true
mkdir -p "$(dirname "$APP")"
rm -rf "$APP"
mv "$TMP" "$APP"
rmdir "$BUILDDIR" 2>/dev/null || true
touch "$APP"                                   # Finder picks up the icon
"$LSR" -f "$APP" >/dev/null 2>&1 || true
echo "built: $APP"
# the other place's copy (from an earlier run) goes: one cc-free app in the lists, not two
if [ -e "$OTHER" ] && [ "$(/usr/bin/defaults read "$OTHER/Contents/Info" CFBundleIdentifier 2>/dev/null)" = "$ID" ]; then
  "$LSR" -u "$OTHER" >/dev/null 2>&1 || true
  rm -rf "$OTHER"
  echo "removed the other copy: $OTHER"
fi
[ "${1:-}" = "--install" ] && echo "drag it from ~/Applications to the Dock to keep it there"
exit 0
