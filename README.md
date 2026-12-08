# Claude Autopilot for Factorio

A Factorio 2.1 + Space Age mod with a **Take over / Take back** button. Type an objective, press
Take over, and Claude plays your character toward it under a regular player's rules: walking
speed, reach, hand-mining time, real items, no console commands. The game pauses while Claude
thinks and runs while its commands play out. Every action is recorded with Claude's reason.

Design: `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md`.
Status: the plumbing stage — Claude can take over, walk and mine; see
`docs/superpowers/plans/` for what's next.

## How it fits together

```
Factorio (mod claude-autopilot) ──RCON──> companion (Python: MCP server, timeline) ──MCP──> Claude Code (headless, game tools only)
```

## Install (macOS)

1. **RCON and the isolated Claude login:** with Factorio closed, run `scripts/setup-mac.sh`.
   It writes an RCON password to `~/.local/share/claude-autopilot/rcon-password`, turns on
   `local-rcon-socket=127.0.0.1:27015` in Factorio's `config.ini`, and (in a real terminal)
   offers the one-time login for Claude Code's separate config dir:
   `CLAUDE_CONFIG_DIR=~/.local/share/claude-autopilot/claude-config claude`, then `/login`.
2. **The mod:**
   ```bash
   ln -s "$PWD/mod/claude-autopilot" "$HOME/Library/Application Support/factorio/mods/claude-autopilot"
   ```
   In Factorio → Mods, enable `Claude Autopilot` and the built-in mods (base, space-age,
   quality, elevated-rails, recycler); disable everything else (other mods change the game and
   make runs incomparable — the companion flags them in each run's `setup.json`).
3. **The companion:** needs [uv](https://docs.astral.sh/uv/); `cd companion && uv sync`.

## Run

1. `cd companion && uv run python -m autopilot` and leave it running.
2. In Factorio: Multiplayer → Host new game (RCON only works in a hosted game).
3. Open the Autopilot frame, type an objective, press **Take over**. Press **Take back** (or
   W/A/S/D, a mouse button or Space) at any moment to get your character back.

If Claude Code stops early (usage limit, crash) the run is suspended and the game stays paused;
`uv run python -m autopilot resume <run>` continues it.

## Runs

Each run is a folder `~/.local/share/claude-autopilot/runs/<UTC time>-run-<tick>-<player>/`
(readable only by you: the transcript contains your account email) with `setup.json` (seed, map
settings, versions, model, mods), `timeline.jsonl` (every tool call with its `why` and result),
`notes.md` (Claude's notebook) and `transcript.jsonl` (Claude Code's own log).

## Tests

- Companion and mod logic: `cd companion && uv run pytest` (Python tests, plus the mod's Lua
  run in Lua 5.2 through `lupa`, against a fake game).
- Real game, no player needed: a dedicated test server on port 27016 with its own files —
  `cd companion && uv run python ../ingame/harness.py start`, then
  `AUTOPILOT_INGAME=1 uv run pytest tests_ingame`, then `... harness.py stop`.
  End to end with Claude: `uv run python ../ingame/e2e.py chop`. See `ingame/README.md`.
- With your own client: `docs/checklists/plumbing.md`.
