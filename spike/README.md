# Assumption-check spike

Throwaway mod and RCON probe for Milestone 0 of the Claude autopilot design: checks that RCON
works while paused, whether walking/mining states hold against the attached player, that
building from the cursor enforces reach, that linked custom inputs fire, and the chat guard.
Not product code; the real mod lives in `mod/claude-autopilot`.

- `autopilot-spike/` — the mod (`info.json`, `data.lua`, `control.lua`).
- `probe.py` — stdlib-only Source RCON client (Python 3.9+):
  `python3 spike/probe.py <command> [json]` sends `/<command> <json>` and prints the reply.
  Reads `FACTORIO_RCON_HOST` (default `127.0.0.1`), `FACTORIO_RCON_PORT` (default `27015`),
  `FACTORIO_RCON_PASSWORD` (default: `~/.local/share/claude-autopilot/rcon-password`).
- `CHECKLIST.md` — the checks to run in the game, with expected results.

## Install (macOS)

1. With Factorio closed, enable RCON in
   `~/Library/Application Support/factorio/config/config.ini`, section `[other]`:
   ```ini
   local-rcon-socket=127.0.0.1:27015
   local-rcon-password=<contents of ~/.local/share/claude-autopilot/rcon-password>
   ```
   (Create the password file first — see `CHECKLIST.md`, Setup.)
2. Link (or copy) the mod into the mods folder:
   ```bash
   ln -s "$PWD/spike/autopilot-spike" "$HOME/Library/Application Support/factorio/mods/autopilot-spike"
   ```
3. In Factorio → Mods: enable the spike mod; disable AutoSwitchTechs, canal-excavator, flib and
   any other mod beyond base, space-age, quality and elevated-rails.
4. Multiplayer → Host new game (Freeplay; peaceful is fine). RCON only listens while hosting.
5. `python3 spike/probe.py spike_tick` should print a JSON line with the tick.

Then follow `CHECKLIST.md`.

## Commands

| Command | Args (JSON) | What it does |
|---|---|---|
| `spike_pause` / `spike_unpause` | — | set `game.tick_paused`, print it and the tick |
| `spike_tick` | — | print `game.tick` and `tick_paused` |
| `spike_where` | — | character position, reach, nearest trees, wood/chest counts |
| `spike_walk` / `spike_walk_hold` | `dir`, `ticks`, `on?` | set `walking_state` once / every tick; log position each tick |
| `spike_mine` / `spike_mine_hold` | `x`, `y`, `ticks`, `select?`, `on?` | same for `mining_state` |
| `spike_stop` | — | stop the walk/mine task and clear its state |
| `spike_build` | `item`, `x`, `y`, `dir?` | move the item stack from inventory to cursor, `build_from_cursor`, report counts |
| `spike_chat_guard` | — | print `event.player_index` (absent from RCON) |
| `spike_log` | `keep?` | print and clear `storage.log` (last 2000 entries) |

`dir` is a `defines.direction` name (`north`, `east`, `south`, `west`, …). `on:"character"`
sets the state on the character entity instead of the player. Every linked custom input
(movement, build, mine, shoot) appends `{kind:"input", input, tick}` to the log.
