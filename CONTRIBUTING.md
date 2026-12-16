# Contributing

Thanks for helping. This file covers the repo layout, the three levels of tests, and the rules
that the code doesn't make obvious.

## Layout

| Path | What it is |
|---|---|
| `mod/claude-autopilot/` | The Factorio mod (Lua 5.2). `control.lua` wires events and RCON commands (`ap_*`). `scripts/` holds the modules: `honesty.lua` (every reach, inventory and placement check), `runner.lua` and `scripts/actions/` (the character's actions), `gui.lua` / `panel.lua` (the window), and the rest. |
| `mod/autopilot-devtools/` | A test-only mod: `dev_*` RCON commands for the in-game harness (set-up, measurements, judges). It is never installed in a player's game. |
| `companion/src/autopilot/` | The Python companion. `daemon.py` (poll loop, run lifecycle), `launcher.py` (the isolated `claude -p` argv), `codexplayer.py` / `geminiplayer.py` / `localplayer.py` (other players behind the same argv and stream-json), `tools.py` (the MCP game tools), `planning/` (layout and rate maths, sandboxed `plan_script`), `prompts/` (system prompts), `config.py` (all settings). |
| `companion/tests/` | Unit tests, with a fake game (`fake_game.py`) and fake player CLIs (`fake_claude.py`, `fake_gemini.py`, `fake_openai.py`). |
| `tests_lua/` | The mod's Lua run in Lua 5.2 through `lupa`, against a fake game (`conftest.py`). |
| `companion/tests_ingame/` | Tests against a real Factorio server, driven by `ingame/harness.py`. |
| `ingame/` | The harness, end-to-end scenarios (`e2e.py`, `scenarios.py`), perf bench, map seed notes. See `ingame/README.md`. |
| `lessons/LESSONS.md` | Rules and lessons sent to the model at the start of every game. Edited in git only; nothing in a game writes to it. |
| `scripts/setup-mac.sh` | One-time RCON and sign-in setup for macOS players. |
| `docs/archive/` | Historical design notes, plans and results. Not kept up to date. |

## Tests

Run every command from `companion/`. Install with `uv sync` first.

1. **Unit:** `uv run pytest -q tests`. Fast, no game needed. The `plan_script` sandbox tests
   need macOS `sandbox-exec` and skip elsewhere.
2. **Lua:** `uv run pytest -q ../tests_lua`. The mod's modules load into `lupa`'s Lua 5.2 with
   a fake `game`. This includes the static honesty audit (`test_honesty_suite.py`, see below).
   A bare `uv run pytest` runs both levels.
3. **In-game:** a dedicated headless Factorio server, separate from your own game, with its own
   ports and data folder:
   ```bash
   uv run python ../ingame/harness.py start      # fresh fixed-seed map (~3 s)
   AUTOPILOT_INGAME=1 uv run pytest tests_ingame
   uv run python ../ingame/harness.py stop
   ```
   By default the harness uses RCON 27016, game port 34198 and
   `~/.local/share/claude-autopilot/ingame/`. To run a second server beside it, set
   `AUTOPILOT_INGAME_RCON_PORT`, `AUTOPILOT_INGAME_GAME_PORT` and `AUTOPILOT_INGAME_DIR`. The
   harness refuses the player's ports (27015 / 34197). It runs the macOS Steam copy of Factorio
   by default; set `AUTOPILOT_FACTORIO_BIN` to point it at another binary (untested off macOS).
   Without `AUTOPILOT_INGAME=1` the in-game tests skip.

Unit and Lua tests run on every push and pull request (`.github/workflows/tests.yml`, Linux).
Please run the in-game tests yourself when you change mod Lua beyond text, and say in the pull
request which ones you ran.

## Rules the code doesn't make obvious

- **`require` only at load time, and no cycles.** Factorio allows `require` only while
  `control.lua` is being parsed. Requiring inside a function or an event handler fails. Circular
  requires between scripts crash the mod at load. So pure helpers that several modules share
  live in modules that require no game module, for example `scripts/weapons.lua` and
  `scripts/geom.lua`. Put a new shared helper in a module like these rather than in one of the
  big modules.
- **The model plays by a player's rules.** Every action goes through the same checks a player
  faces (reach, inventory, placement, walking, crafting time), all in `scripts/honesty.lua`. No
  console commands, cheats or `game.*` shortcuts in actions. Every line in `control.lua` and
  `scripts/` that changes the world outside a player-path API must end with an
  `-- audit: <key>` marker pointing at the audit list at the top of `honesty.lua`.
  `tests_lua/test_honesty_suite.py` fails on any such line without one.
- **`dev_*` is test-only.** The `dev_*` commands live in `mod/autopilot-devtools` and the
  `claude-autopilot-test` remote interface exists only when that mod is active. Don't call them
  from the companion's tools or the mod's actions. The companion flags extra mods in each run's
  `setup.json`.
- **The model's context has a budget.** `companion/tests/test_context_cost.py` caps the tokens
  of the tool list (`TOOL_LIST_BUDGET_TOKENS`) and of the system prompt
  (`PROMPT_BUDGET_TOKENS`). Every session pays for these on every call. Keep tool descriptions
  short and make room before you add text. Raise a budget only with a reason in the commit
  message. `uv run pytest tests/test_context_cost.py -s` prints the current numbers.
- **Player-visible text is model-neutral.** The game window and its tooltips say "the model" or
  "the player", never a vendor's model name, except the line that names the model playing.
- **The isolated sessions stay isolated.** The player CLI gets only the game's MCP tools, no
  user config, memory, skills or instruction files (`launcher.py` checks the init event and
  refuses a run that isn't clean). Don't weaken these checks.
- **Never log message text.** Transcripts contain the account email. Logs and timeline entries
  carry numbers, names and tool results only.

## Internal name

The project is called Factorio Autopilot, but the mod's internal name stays `claude-autopilot`.
That covers `info.json` `name`, the mod folder, the `claude-autopilot-test` remote interface,
storage keys, the data folder `~/.local/share/claude-autopilot` and the environment variable
names. Factorio keys a save's mod state by the mod name, so renaming it would make existing
saves lose all autopilot state. Keep the name until a release that migrates saves.

## Commits and pull requests

- Commit subjects say what changed in plain words, often with the area first:
  `walk_to: a spawner's ground our armed turrets hold is ours`,
  `Gemini player: the Gemini CLI headless behind the claude -p argv`. The body explains why and
  what was measured. Keep each commit to one change, with its tests.
- To propose a change: fork the repo, create a branch, commit, push, and open a pull request
  against `master`. Before you open it, unit and Lua tests must pass, and in-game tests must
  pass too if you touched the mod. Describe what you checked in the game, if anything.
- By contributing you agree that your contribution is licensed under Apache-2.0, the project's
  licence.
