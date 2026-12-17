# Factorio Autopilot

A Factorio 2.1 + Space Age mod with a **Take over / Take back** button. Type an objective, press
Take over, and a language model plays your character toward it under a regular player's rules:
walking speed, reach, hand-mining and crafting time, real items, no console commands or cheats.
A Python companion connects the game to the model: it reads the game over RCON, offers the
model a set of game tools over MCP, and records every action with the model's stated reason.
The model can be Claude (through Claude Code), OpenAI's Codex CLI, Google's Antigravity CLI (`agy`), or an
open-weights model behind an OpenAI-compatible server.

```
Factorio (mod claude-autopilot) ──RCON──> companion (Python: MCP server, run records) ──MCP──> player CLI (Claude Code / Codex / Antigravity / local)
```

![Autopilot in-game panel](assets/autopilot-panel.png)

Status: experimental, developed and played on macOS. Licence: Apache-2.0 (`LICENSE`, `NOTICE`).
Contributing: `CONTRIBUTING.md`. Security & privacy: `SECURITY.md`.

## Requirements

- **Factorio 2.1 with Space Age** (the mod depends on `space-age`). The model plays in a hosted
  multiplayer game, because RCON only runs there.
- **Python 3.11+ through [uv](https://docs.astral.sh/uv/)**: uv installs the companion's
  dependencies and Python version.
- **At least one player CLI**, signed in: [Claude Code](https://docs.claude.com/en/docs/claude-code)
  (`claude`), [Codex CLI](https://github.com/openai/codex) (`codex`),
  Antigravity CLI (`agy`) for Gemini models, or a local
  OpenAI-compatible model server. See [Players and sign-in](#players-and-sign-in).

## Install

### macOS

1. **RCON.** Quit Factorio (it rewrites `config.ini` when it exits), then run
   `scripts/setup-mac.sh`. The script writes a random RCON password to
   `~/.local/share/claude-autopilot/rcon-password` (mode 600), backs up Factorio's `config.ini`,
   and sets `local-rcon-socket=127.0.0.1:27015` and `local-rcon-password=<that password>`. Run
   from a terminal, it also offers the Claude Code sign-in (see below). You can run it again
   safely.
2. **The mod.** Link it into Factorio's mods folder (or run `scripts/package-mod.sh` to build a zip in `dist/`):
   ```bash
   ln -s "$PWD/mod/claude-autopilot" "$HOME/Library/Application Support/factorio/mods/claude-autopilot"
   ```
   In Factorio → Mods, enable **Autopilot** and the built-in mods (base, space-age, quality,
   elevated-rails, recycler). Other mods work, but they change the game: each run's `setup.json`
   lists them as `extra_mods`.
3. **The companion.** `cd companion && uv sync`.

### Linux and Windows (untested)

Nobody has tried these yet. Do by hand what the setup script does:

1. Make a password file: `mkdir -p ~/.local/share/claude-autopilot && openssl rand -hex 16 >
   ~/.local/share/claude-autopilot/rcon-password && chmod 600 ~/.local/share/claude-autopilot/rcon-password`.
   Or skip the file and set `FACTORIO_RCON_PASSWORD` in the companion's environment.
2. With Factorio closed, edit its `config.ini` (Linux: `~/.factorio/config/config.ini`;
   Windows: `%APPDATA%\Factorio\config\config.ini`). Under `[other]`, set
   `local-rcon-socket=127.0.0.1:27015` and `local-rcon-password=<the password>`.
3. Put the mod (a link or a copy of `mod/claude-autopilot`) in the mods folder as
   `claude-autopilot`: Linux `~/.factorio/mods`, Windows `%APPDATA%\Factorio\mods`.
4. `cd companion && uv sync`.

Known limits: `plan_script` (sandboxed Python for layout calculations) uses macOS `sandbox-exec`.
On other systems the tool reports itself unavailable and the rest works. The companion stops
player processes with POSIX process groups and signals, so on Windows it will probably need WSL.

## Players and sign-in

The companion starts the player CLI as a headless subprocess. That subprocess sees only the
game's tools: no shell, files, web, memory or the user's own instructions. It runs on your own
login for that CLI.

| Player | Set up | Default model |
|---|---|---|
| **Claude Code** (`claude`) | Runs with its own config dir, `~/.local/share/claude-autopilot/claude-config`, so your normal Claude Code settings, memory and plugins stay out of the game. Sign in once: `CLAUDE_CONFIG_DIR=~/.local/share/claude-autopilot/claude-config claude`, then `/login`, then `/exit` (`setup-mac.sh` offers this). `ANTHROPIC_API_KEY` is removed from its environment, so it uses your plan login. | `claude-sonnet-5-5` |
| **Codex CLI** (`codex`) | Install it and run `codex login`. Your Codex config and rules are not loaded. | `gpt-6.2-sol` |
| **Antigravity CLI** (`agy`) | Install `agy` and run `agy login` to sign in with Google. | `gemini-4-hydrogen` |
| **Local model** | Any OpenAI-compatible chat server with tool calling (for example `mlx_lm.server`). Set `AUTOPILOT_LOCAL_BASE_URL` (default `http://127.0.0.1:8090/v1`) and `AUTOPILOT_LOCAL_MODEL`, and optionally `AUTOPILOT_LOCAL_CONTEXT` (default 60000), `AUTOPILOT_LOCAL_API_KEY` and `AUTOPILOT_LOCAL_TOOLS` (`all` or `core`). Small models have not done well so far. | the server's |

The window's Model menu lists the Claude models. It adds the Codex models when a `codex` binary
is on `PATH` (or `AUTOPILOT_CODEX_BIN`), the Antigravity models when `agy` is
(`AUTOPILOT_AGY_BIN`), and the local model when any `AUTOPILOT_LOCAL_*` variable is set.

## Running

1. Start the companion and leave it running:
   `cd companion && uv run python -m autopilot`.
2. In Factorio: **Multiplayer → Host new game** (or host a save).
3. The **Autopilot** window sits at the left edge of the screen. You can drag it by its title or
   minimise it. In the window:
   - Type an **objective** in the box, for example "Automate red science at 1/s" or "Build a
     solid fuel factory".
   - **Model / Effort**: which model plays this run and how hard it thinks. The menus appear
     once the companion is connected. **Executor** picks a cheaper model for the routine work
     the main model hands off; "same" means no hand-off.
   - **Pause while thinking**: when on, the game pauses whenever no command runs, so thinking
     costs no game time. When off (the default), the game runs on while the model thinks.
   - **Add for the player**: a rule or lesson for this game only.
4. Press **Take over**. The window shows the goal, the current action and the model's usage.
   Press **Take back** to get your character back at any moment. Any of your movement, build,
   mine or shoot keys does the same.

**Suspended runs.** If the player CLI stops early (usage limit, crash, network), the run is
suspended and stays in the game. To continue it, stop the companion (Ctrl-C), then run
`uv run python -m autopilot resume <run>` with the run folder's name or the mod's run id. A run
stopped at a cap needs a higher cap: `resume <run> --max-tool-calls N` (also `--max-wall-s`,
`--max-game-ticks`, `--max-game-min`; 0 removes a cap).

## Settings

The companion reads environment variables when it starts. The full list is in
`companion/src/autopilot/config.py`. These are the ones you are most likely to set:

| Variable | Default | Meaning |
|---|---|---|
| `AUTOPILOT_PLAYER` | `claude` | Which CLI plays: `claude`, `codex`, `agy` or `local` (the window's choice overrides it for one run). |
| `AUTOPILOT_CLAUDE_MODEL` | `claude-sonnet-5-5` | Claude Code's `--model`. |
| `AUTOPILOT_CODEX_MODEL` / `AUTOPILOT_AGY_MODEL` | `gpt-6.2-sol` / `gemini-4-hydrogen` | The Codex and Antigravity models. |
| `AUTOPILOT_EFFORT` | the CLI's default | Reasoning effort: `low`, `medium`, `high`, `xhigh`, `max`. |
| `AUTOPILOT_MODEL_CHOICES` | built-in list | The window's Model menu: comma-separated `[claude\|codex\|agy\|local:]id[=label]`. |
| `AUTOPILOT_EXECUTOR` | same as the planner | `[player:]model` for delegated routine work; a different model turns delegation on. `AUTOPILOT_PLANNER` sets the main model the same way. |
| `AUTOPILOT_SPECIALISTS` | none | `all` or a comma list of `power, research, defence, logistics, supply`: area specialists that alerts wake up. `AUTOPILOT_SPECIALIST` sets their model (`[player:]model`). |
| `AUTOPILOT_WARM_S` | `270` | Seconds within which a delegated session resumes its slot's previous session instead of starting fresh (0: always fresh). |
| `AUTOPILOT_PAUSE_WHILE_THINKING` | `0` | The window checkbox's default. |
| `AUTOPILOT_GAME_SPEED` | unchanged | Game speed set at each run's start, 0.25 to 4. |
| `AUTOPILOT_MAX_TOOL_CALLS` | `0` (none) | Run cap on tool calls. |
| `AUTOPILOT_MAX_WALL_S` | `0` (none) | Run cap on wall-clock seconds, all sessions together. |
| `AUTOPILOT_MAX_GAME_TICKS` | `0` (none) | Run cap on game ticks (60 per second). |
| `AUTOPILOT_CHECKPOINT_GAME_MIN` | `30` | Game minutes between checkpoint saves (0: none on a timer). |
| `AUTOPILOT_WIKI_LOOKUPS` | `30` | Factorio wiki lookups per run (0 turns the wiki tools off). |
| `FACTORIO_RCON_HOST` / `FACTORIO_RCON_PORT` / `FACTORIO_RCON_PASSWORD` | `127.0.0.1` / `27015` / the password file | Where the game's RCON is. |
| `AUTOPILOT_RUNS_DIR` | `~/.local/share/claude-autopilot/runs` | Where run folders go. |

## Runs and reports

Each run gets its own folder, `~/.local/share/claude-autopilot/runs/<UTC time>-<run id>/`:

- `setup.json`: seed, map settings, versions, model, player, caps, active mods.
- `timeline.jsonl`: every tool call with its `why` and result, plus run events (start, end,
  checkpoints, SPM samples, usage summaries).
- `usage.json`: tokens per session.
- `transcript.jsonl` (and `transcript-executor.jsonl` and similar): the player CLI's own stream.
- `system-prompt.md`, `mcp.json`: what the session was started with.

The model's notebook, saved plans and scripts belong to the game rather than to one run. They
live in `runs/lineages/<game id>/`, so a resumed run or a run from one of that game's saves can
see them. Checkpoint saves go to Factorio's saves folder as `autopilot-<run folder>-<n>`.

Reports, run from `companion/`:

- `uv run python -m autopilot usage <run>`: tokens and approximate API price per session and in
  total.
- `uv run python -m autopilot spm <run>`: science per minute over the run, and when it first
  reached 60, 300 and 600 SPM.

**Privacy.** Claude Code adds your account email to its transcripts. Run folders are therefore
created readable by you only (mode 700), and the companion never logs message text. Don't
attach transcripts to bug reports. `setup.json` and timeline excerpts are fine. See `SECURITY.md`
for the local security model and reporting instructions.

## Troubleshooting

- **`game unreachable` / RCON connection refused:** Make sure Factorio is hosting **Multiplayer**
  (RCON only listens in multiplayer), and that you quit Factorio before running
  `scripts/setup-mac.sh` or editing `config.ini` (Factorio overwrites `config.ini` on exit).
- **`codex` or `agy` models missing from the Model dropdown:** Ensure the CLI is on `PATH` in the
  shell where you launch the companion, or set `AUTOPILOT_CODEX_BIN` / `AUTOPILOT_AGY_BIN`.
- **`plan_script` unavailable off macOS:** `plan_script` uses macOS `sandbox-exec`. On Linux or
  Windows WSL it reports `script_unavailable`; all other planning and gameplay tools still work.

## Tests

`cd companion && uv run pytest -q tests` (companion) and `uv run pytest -q ../tests_lua` (the
mod's Lua against a fake game, through `lupa`). In-game tests run against a dedicated test
server; see `CONTRIBUTING.md` and `ingame/README.md`.

## Internal name

The mod's internal name, its data folder and its RCON commands still say `claude-autopilot`.
Factorio ties a save's mod state to that name, so it will change only in a release that
migrates saves.
