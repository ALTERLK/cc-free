#!/bin/bash
# Build the two download packages from the committed files (git archive: nothing untracked, no keys, no engine):
#   dist/cc-free-windows-<version>.zip   and   dist/cc-free-macos-<version>.zip
# Each package is the same repository minus the other system's launch scripts, its guide and the manual's
# screenshots and videos. Python code is NOT split: computer_mcp.py imports both desktop.py and macdesk.py.
#   ./make-release.sh [version]        version defaults to the short commit id
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
VER="${1:-$(git rev-parse --short HEAD)}"
OUT="$ROOT/dist"
mkdir -p "$OUT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/cc-free-release.XXXXXX")"
trap 'rm -rf "${WORK:?}"' EXIT

COMMON_DROP=(
  'docs/manual' 'make-release.sh'
)
WIN_DROP=(
  'start-gui.command' 'cc-free.sh' 'upgrade-engine.sh' 'gateway/start-gateway.sh'
  'make-mac-app.sh' 'gui/tools/make_mac_icon.swift' 'gui/computer/mac/*' 'gui/web/icon.icns'
  'docs/macos.md'
)
MAC_DROP=(
  'start-gui.bat' 'cc-free.bat' 'cc-free.ps1' 'upgrade-engine.bat' 'gateway/start-gateway.bat'
  'gui/tools/make_icon.py' 'docs/windows.md'
)

build() {  # build <windows|macos> <drop patterns...>
  local name="$1"; shift
  local dir="$WORK/cc-free-$name"
  mkdir -p "$dir"
  git archive --format=tar HEAD | tar -x -C "$dir"
  local p
  for p in "${COMMON_DROP[@]}" "$@"; do
    # shellcheck disable=SC2086
    (cd "$dir" && rm -rf -- ${p:?}) || true
  done
  local zip="$OUT/cc-free-$name-$VER.zip"
  rm -f "$zip"
  (cd "$WORK" && zip -qr -X "$zip" "cc-free-$name")
  echo "wrote $zip ($(du -h "$zip" | cut -f1))"
}

build windows "${WIN_DROP[@]}"
build macos "${MAC_DROP[@]}"
