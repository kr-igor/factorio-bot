#!/usr/bin/env bash
# Build a Factorio mod archive (dist/<name>_<version>.zip) from mod/claude-autopilot.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MOD_DIR="$ROOT/mod/claude-autopilot"
OUT_DIR="$ROOT/dist"

read -r NAME VERSION < <(python3 -c '
import json, sys
info = json.load(open(sys.argv[1]))
print(info["name"], info["version"])
' "$MOD_DIR/info.json")

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

PKG_NAME="${NAME}_${VERSION}"
cp -R "$MOD_DIR" "$STAGE/$PKG_NAME"
find "$STAGE/$PKG_NAME" \( -name '.DS_Store' -o -name '__pycache__' -o -name '*.pyc' \) -delete

mkdir -p "$OUT_DIR"
ZIP_PATH="$OUT_DIR/${PKG_NAME}.zip"
rm -f "$ZIP_PATH"
(cd "$STAGE" && zip -qr "$ZIP_PATH" "$PKG_NAME")
echo "Built $ZIP_PATH"
