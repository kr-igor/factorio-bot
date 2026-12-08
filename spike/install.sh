#!/usr/bin/env bash
# Prepare Factorio for the assumption check, or undo it.
#   spike/install.sh          link the spike mod, enable it, disable non-Space-Age mods
#   spike/install.sh --undo   restore mod-list.json from the backup and remove the link
# Run with Factorio closed (it rewrites mod-list.json on exit).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
MODS="$HOME/Library/Application Support/factorio/mods"
LIST="$MODS/mod-list.json"
LINK="$MODS/autopilot-spike"
BACKUP="$LIST.bak-autopilot-spike"

if pgrep -xq factorio; then
  echo "Factorio is running. Quit it first." >&2
  exit 1
fi
[[ -f "$LIST" ]] || { echo "No mod-list.json at $LIST" >&2; exit 1; }

if [[ "${1:-}" == "--undo" ]]; then
  if [[ -f "$BACKUP" ]]; then mv "$BACKUP" "$LIST"; echo "Restored $LIST"; else echo "No backup to restore."; fi
  if [[ -L "$LINK" ]]; then rm "$LINK"; echo "Removed mod link."; fi
  exit 0
fi

if [[ -e "$LINK" && ! -L "$LINK" ]]; then
  echo "$LINK exists and is not a link; leaving it alone." >&2
  exit 1
fi
ln -sfn "$REPO/spike/autopilot-spike" "$LINK"
echo "Linked spike mod -> $LINK"

[[ -f "$BACKUP" ]] || cp "$LIST" "$BACKUP"
GAME_DATA="$HOME/Library/Application Support/Steam/steamapps/common/Factorio/factorio.app/Contents/data"
python3 - "$LIST" "$GAME_DATA" <<'EOF'
import json, os, sys
path, game_data = sys.argv[1:]
data = json.load(open(path))
# Every mod shipped with the game (base, space-age, quality, elevated-rails, recycler in 2.1, ...)
builtin = {d for d in os.listdir(game_data)
           if d != "core" and os.path.isfile(os.path.join(game_data, d, "info.json"))}
keep = builtin | {"autopilot-spike"}
mods = data.setdefault("mods", [])
names = {m["name"] for m in mods}
for name in sorted(keep - names):
    mods.append({"name": name, "enabled": True})
for m in mods:
    m["enabled"] = m["name"] in keep
json.dump(data, open(path, "w"), indent=2)
print("Enabled: " + ", ".join(m["name"] for m in mods if m["enabled"]))
print("Disabled: " + (", ".join(m["name"] for m in mods if not m["enabled"]) or "none"))
EOF
echo "Backup of your mod list: $BACKUP (spike/install.sh --undo restores it)"
echo
echo "Next: start Factorio, Multiplayer -> Host new game -> Freeplay (peaceful is fine),"
echo "then in a terminal: python3 spike/guided_check.py"
