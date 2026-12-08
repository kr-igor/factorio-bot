#!/usr/bin/env bash
# One-time setup on the player's Mac:
#   1. an RCON password in ~/.local/share/claude-autopilot/rcon-password
#   2. RCON turned on in Factorio's config.ini (127.0.0.1:27015, that password)
#   3. optionally, the login for the isolated Claude Code config dir
# Safe to run again: it reuses the existing password and rewrites the same two lines.
set -euo pipefail

DATA_DIR="$HOME/.local/share/claude-autopilot"
PW_FILE="$DATA_DIR/rcon-password"
CONFIG="$HOME/Library/Application Support/factorio/config/config.ini"
SOCKET="127.0.0.1:27015"

if pgrep -xq factorio; then
  echo "Factorio is running. Quit it first (it rewrites config.ini on exit)." >&2
  exit 1
fi
if [[ ! -f "$CONFIG" ]]; then
  echo "No config.ini at: $CONFIG" >&2
  echo "Start Factorio once so it creates it, quit, then rerun." >&2
  exit 1
fi

mkdir -p "$DATA_DIR"
if [[ -s "$PW_FILE" ]]; then
  echo "Reusing RCON password in $PW_FILE"
else
  (umask 077; openssl rand -hex 16 > "$PW_FILE")
  echo "Created RCON password in $PW_FILE"
fi
chmod 600 "$PW_FILE"
PW="$(tr -d '[:space:]' < "$PW_FILE")"

BACKUP="$CONFIG.bak-autopilot-$(date +%Y%m%d%H%M%S)"
cp "$CONFIG" "$BACKUP"
echo "Backed up config.ini to $BACKUP"

# Replace the commented or existing lines; add them under [other] if missing.
python3 - "$CONFIG" "$SOCKET" "$PW" <<'EOF'
import re, sys
path, socket, pw = sys.argv[1:]
text = open(path).read()
want = {"local-rcon-socket": socket, "local-rcon-password": pw}
for key, val in want.items():
    pat = re.compile(r"^[ \t]*;?[ \t]*" + re.escape(key) + r"[ \t]*=.*$", re.M)
    line = f"{key}={val}"
    if pat.search(text):
        text = pat.sub(lambda m: line, text, count=1)
    elif re.search(r"^\[other\][ \t]*$", text, re.M):
        text = re.sub(r"^\[other\][ \t]*$", lambda m: m.group(0) + "\n" + line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n\n[other]\n" + line + "\n"
open(path, "w").write(text)
EOF

echo "config.ini now has:"
grep -E '^local-rcon-(socket|password)=' "$CONFIG" | sed -E 's/(password=).*/\1<hidden>/'

echo
ans=""
if [[ -t 0 ]]; then
  read -r -p "Log in the isolated Claude Code config now? [y/N] " ans || ans=""
else
  echo "To log in the isolated Claude Code config, run in a terminal:"
  echo "  CLAUDE_CONFIG_DIR=$DATA_DIR/claude-config claude    (then /login, /exit)"
fi
if [[ "$ans" =~ ^[Yy]$ ]]; then
  echo "Claude Code will open. Type /login, finish logging in, then /exit."
  CLAUDE_CONFIG_DIR="$DATA_DIR/claude-config" claude
fi
echo "Done."
