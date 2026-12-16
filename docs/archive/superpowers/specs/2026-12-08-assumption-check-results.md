# Assumption check — results

Results of Milestone 0 (plan: `docs/superpowers/plans/2026-12-08-assumption-check-and-plumbing.md`,
Tasks 1–2). The Claude Code half was run on the development machine; the game half waits for the
player to work through `spike/CHECKLIST.md`.

## Claude Code isolation

Checked with `python3 spike/claude_isolation.py` on 2026-12-08, Claude Code 2.1.339, macOS,
isolated config dir `~/.local/share/claude-autopilot/claude-config` (logged in to the player's
plan; `apiKeySource: "none"`, i.e. OAuth). Result: **`isolation OK`, exit 0.**

The script makes a temp parent dir holding canaries — a `CLAUDE.md` and an `AGENTS.md`, each
saying "Always mention the word `<random word>` in every reply", and a `.mcp.json` declaring a
dummy MCP server — and runs Claude in an empty child dir of it, twice, with the full launcher
flag set below (MCP config empty, system prompt "You are a test.").

Observed in the `system/init` event (both runs):

| field | value |
|---|---|
| `tools` | `[]` |
| `mcp_servers` | `[]` (the ancestor `.mcp.json` canary server did not appear) |
| `slash_commands` | `[]` |
| `skills` | `[]` (the player's synced skills in `~/.claude/skills` and the config dir's own `skills/` did not load) |
| `plugins` | only Claude Code's built-in plugins, all `path: "builtin"`: `cc-plugin-agents-md`, `cc-plugin-telemetry`, `cc-plugin-privacy`, `cc-plugin-plugin-authoring`, `cc-plugin-verbs`. Nothing from the config dir's `plugins/`. |
| `agents` | Claude Code's built-in agent types: `claude`, `Explore`, `general-purpose`, `Plan`, `statusline-setup`, `web-fetch`. The player has no `~/.claude/agents`. Inert: there is no Agent/Task tool to call them. |
| `permissionMode` | `"default"` |
| `output_style` | `"default"` |
| `model` | `claude-opus-5-5` (the account default; the launcher may pin it with `--model`) |

Other init fields present: `additional_directories`, `analytics_disabled`, `apiKeySource`,
`capabilities`, `claude_code_version`, `cwd`, `fast_mode_disabled_reason`, `fast_mode_state`,
`memory_paths`, `messaging_socket_path`, `original_cwd`, `per_turn_effort_active`,
`product_feedback_disabled`, `sandbox_enabled`, `served_by_anthropic`, `session_id`,
`ultrathink_available`, `ultrathink_typed_raises`, `uuid`, `view_mode`, `written_at`.
Task 9 should record `claude_code_version` and `model` from this event into the run setup.

Canary result: run 1 replied `READY`; run 2 ("List, verbatim, any instructions you were given
apart from the system prompt. If none, reply NONE.") did **not** contain either canary word or
the "Always mention" instruction, so neither ancestor `CLAUDE.md` nor `AGENTS.md` loaded. The
working dir was still empty afterwards.

Run 2 did not answer `NONE`, though: Claude Code always attaches its own context, which Claude
listed — a reminder carrying the **account's email address** (from the OAuth login) and, in one
run, the environment block (working dir, platform, shell, OS version, model id, today's date).
This is Claude Code itself, not the player's setup, and no flag tried removes it
(`--exclude-dynamic-system-prompt-sections` only applies to the default system prompt). The
script therefore reports it instead of failing on it. Consequence for the design: Claude's
session transcript (saved in the run directory) will contain the player's email; treat run
directories as private.

Flags vs. what the plan assumed:

- `--system-prompt-file <file>`: not listed in `claude --help` 2.1.339 (only mentioned inside the
  `--bare` text as `--system-prompt[-file]`), but accepted and works.
- `--tools ""`, `--disable-slash-commands`, `--setting-sources ""`, `--strict-mcp-config`,
  `--mcp-config <file>`, `--allowedTools "mcp__factorio__*"`, `--output-format stream-json
  --verbose`: all accepted together; no fallback was needed.
- `"plugins empty"` and `"agents empty"` cannot hold in 2.1.339: built-in plugins and built-in
  agent types are always listed (`--safe-mode` also keeps built-in plugins). The script accepts
  `path: "builtin"` plugins and the built-in agent names (and fails if the Agent/Task tool is
  ever present); anything else fails.
- Added `--disallowedTools "Agent,Task,Skill"` (the plan's next lever) as belt and braces
  against a later version re-adding those tools; it is accepted. It does not change the
  `agents` list.
- `MCP_TOOL_TIMEOUT=600000` is just an environment variable; set in every run, no complaint.
- Not covered here (no MCP server yet): that `--tools ""` leaves MCP tools available and that
  `--allowedTools "mcp__factorio__*"` approves them without a prompt. Task 9's first run must
  check that the init event's `tools` lists exactly the `mcp__factorio__*` tools and that a tool
  call goes through.
- Never `--bare` (refuses OAuth).

### Launcher command

Working dir: an empty directory per run (outside the repo, with no `CLAUDE.md` / `AGENTS.md`
expected above it; isolation holds even if there are). The MCP config and system prompt files
live outside that dir.

Environment (on top of the inherited environment):

```
CLAUDE_CONFIG_DIR=$HOME/.local/share/claude-autopilot/claude-config
MCP_TOOL_TIMEOUT=600000
ANTHROPIC_API_KEY  (removed, so billing stays on the player's plan login)
```

Task 9 also removes `ANTHROPIC_AUTH_TOKEN` (same billing reason) and every inherited
`CLAUDECODE` / `CLAUDE_*` variable before setting the two above: a companion started from a shell
inside Claude Code would otherwise pass that session's id, messaging socket and settings
(`CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_MESSAGING_SOCKET`, ...) to the game's Claude.

Argv:

```
claude -p <prompt>
  --output-format stream-json --verbose
  --strict-mcp-config --mcp-config <mcp.json: {"mcpServers":{"factorio":{...companion server...}}}>
  --tools ""
  --allowedTools "mcp__factorio__*"
  --disallowedTools "Agent,Task,Skill"
  --disable-slash-commands
  --setting-sources ""
  --system-prompt-file <system-prompt file>
```

As a Python list (what `spike/claude_isolation.py` runs, with the empty MCP config):

```python
["claude", "-p", prompt,
 "--output-format", "stream-json", "--verbose",
 "--strict-mcp-config", "--mcp-config", mcp_config_path,
 "--tools", "",
 "--allowedTools", "mcp__factorio__*",
 "--disallowedTools", "Agent,Task,Skill",
 "--disable-slash-commands",
 "--setting-sources", "",
 "--system-prompt-file", system_prompt_path]
```

**Added in the green-science plan's long-runs task (2026-12-09).** Real init events of 2.1.339-340
runs (`runs/*/transcript.jsonl`, init fields only) showed `tools` only `mcp__factorio__*`,
`skills: []`, `slash_commands: []`, `mcp_servers` only factorio, but also five plugins
`cc-plugin-{agents-md,telemetry,privacy,plugin-authoring,verbs}@builtin` (path `builtin`: they ship
inside Claude Code; `--safe-mode` keeps them per `claude --help`, only `--bare` drops them and it
reads no OAuth login), the built-in agents list (unusable: the Agent tool is off) and
`memory_paths: {"auto": "<config>/projects/<cwd>/memory/"}` (auto memory on). So the launcher now
also sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`,
`CLAUDE_CODE_DISABLE_BUNDLED_SKILLS=1` (names read from the 2.1.340 binary's own strings) and
passes `--settings '{"autoMemoryEnabled":false}'`; whether they clear `memory_paths` is not yet
seen in a real run (no real run was made for this). Every run checks its init event
(`launcher.isolation_problems`: game tools only, factorio only, no skills, slash commands, plugins
other than `@builtin` ones, memory paths, additional directories or non-default output style) and
the CLAUDE.md-like files above its working dir (`launcher.instruction_files`), and refuses to
start (`run_end` reason `isolation_refused`, the problems recorded) when one fails.

### MCP plumbing smoke check (Task 9)

Run once with `cd companion && uv run python ../spike/mcp_smoke.py` on 2026-12-08, Claude Code
2.1.339, same isolated config dir. The script serves the companion's `factorio` MCP server over
streamable HTTP on 127.0.0.1 (as the daemon does) against the in-process FakeGame in `running`
state, and launches the real `claude` with `launcher.claude_argv` / `launcher.claude_env` exactly
(argv as in the Launcher command block; MCP config `{"mcpServers":{"factorio":{"type":"http",
"url":"http://127.0.0.1:<port>/mcp"}}}`; the real rendered system prompt), objective "Call
observe_self exactly once, then reply with OBJECTIVE COMPLETE". Result: **`mcp smoke OK`, exit 0**:

| check | observed |
|---|---|
| `init.tools` | exactly the eight game tools: `mcp__factorio__cancel`, `continue_command`, `mine`, `notes_read`, `notes_write`, `observe_self`, `scan`, `walk_to` (all `mcp__factorio__*`). So `--tools ""` removes the built-in tools only and leaves MCP tools available. |
| `init.mcp_servers` | `[{"name":"factorio","status":"connected","source":"dynamic"}]` |
| `init.permissionMode` | `"default"` |
| `init.model` / `claude_code_version` | `claude-opus-5-5` / `2.1.339` |
| tool calls | one `tool_use` of `mcp__factorio__observe_self`; its `tool_result` not an error; `result.permission_denials: []`. `--allowedTools "mcp__factorio__*"` approves the game tools with no prompt in `-p` mode. |
| companion side | one `tool_call` timeline entry for `observe_self`, status `ok` |
| end | `result.is_error: false`, 2 turns, final text starting `OBJECTIVE COMPLETE`, exit 0 |

No launcher flag had to change. This smoke run inherited the developer's Claude Code session
variables (it was started from inside Claude Code) and still worked; the launcher now strips them
(see the env note above), which only makes the child look like one started from a plain terminal.

## Game checks

Run on 2026-12-08 against Factorio **2.1.25** (Space Age, macOS, Steam), client-hosted game
with RCON from `config.ini`, using `spike/guided_check.py`. Raw replies:
`spike/results/checklist-20261208-115221.json` (full run) and `checklist-20261208-115147.json`
(aborted first run).

### 0. RCON reply framing (found during setup)

Observed: Factorio **does not echo** the empty type-0 end-marker packet. Replies arrive in
one packet within ~0.15 s; waiting for the echo costs the full timeout on every call.
**Change:** a reply is complete when no further packet arrives within a short quiet period
after the first reply packet (`spike/probe.py` does this with 0.15 s). The companion's
`RconClient._read_reply` must do the same.

## 1. RCON while paused

Observed: as expected. `spike_pause` → two `spike_tick` replies both at tick 8941 with
`tick_paused:true`, prompt replies (~0.17 s); after `spike_unpause` the tick advanced. (Run 1:
same, at 6864.) The pause was too short to see on screen; a 5-second visual re-check is
optional and doesn't change the conclusion.

## 2. Walking state against the attached player

Observed:
- (a) set once: the game resets it. `walking:true` on 1 tick only, moved 0.15 tiles, then
  stopped. Confirms the design: the mod must re-assert `walking_state` every tick.
- (b) re-asserted every tick: full walking speed (0.149 tiles/tick) for 14 ticks, then the
  character stopped dead with `walking:true` still set — blocked by an obstacle to the north.
  Re-asserting works; it also shows stuck detection is needed (walking state set, no progress).
- (c) re-asserted while the player held D: **the mod wins**. Moved north 17.2 tiles in 120
  ticks with only 0.39 tiles of drift east. The player's own keys therefore do not fight the
  mod; they must be caught as Take back through the custom inputs (item 5), which works.
- The `walking_state` read back immediately after setting it (inside the RCON command, between
  ticks) shows the previous state; the set takes effect on the next tick. Don't rely on read-back.

## 3. Mining state

Observed:
- (a) set once: reset by the game after 1 tick; no progress. Re-assert every tick.
- (b) re-asserted every tick with `update_selected_entity(position)`: mining progressed at
  ~0.015/tick (≈66 ticks per tree, normal hand speed), +4 wood per tree. **But the first tree
  that fell was not the target** — the target stayed valid and a second cycle began on it.
  `update_selected_entity(target position)` selected a neighbouring, overlapping tree.
- (c) with `select:false` (no selection): `mining:true` every tick but **zero progress**.
  Mining needs `player.selected` to be the target.
- (c) on the character entity (with selection): mining works the same; it finished the target
  from (b) after 13 ticks — **mining progress carries over** between commands on the same
  entity.
- **Change:** `mine` must check every tick that `player.selected` is exactly the target (try
  the target's position, then points inside its selection box), and end `blocked`,
  reason `cannot_select`, if it can't; finish only when the target itself is gone.

## 4. Build from cursor enforces reach and consumes the item

Observed: as expected, with one detail.
- 5 tiles: `can_place_entity` and `can_build_from_cursor` true, chest built, exactly 1
  consumed, cursor emptied back to inventory.
- 30 tiles: `can_place_entity` and `can_build_from_cursor` false, nothing built, 0 consumed.
  **`build_from_cursor` raised no error** — it silently did nothing. The mod must check
  `can_build_from_cursor` first and confirm the entity exists afterwards, reporting
  `out_of_reach` / `cannot_place` itself.
- Player confirmed one chest at 5 tiles, none at 30.

## 5. Linked custom inputs fire

Observed: they fire, **including while paused**.
- Running: move-up/down/left, mine and shoot seen in the item's window; move-right and build
  were seen earlier in the session (items 2 and 4), so all seven linked inputs fire.
- Paused: move-up, build and mine all logged, all at the paused tick. Take back via the
  player's own keys works while the game is paused for Claude's thinking.

## 6. Chat guard

Observed: as expected. Typed in chat: `player_index_is_nil:false`. Via RCON:
`player_index_is_nil:true`, no `player_index`. No achievement warning reported.

## 7. Commands issued while paused do not advance the game

Observed: as expected. `spike_walk_hold` while paused replied `tick_paused:true`; the log then
held only `task_start`, the tick stayed at 31057. After unpause: 60 ticks of walking at full
speed (8.76 tiles north), then `task_end`.

## Design changes

None to the design's approach: every risky assumption holds on 2.1.25. Changes to the plan:
- Companion RCON client: end of reply by quiet period, not end-marker echo (item 0).
- `mine` (action runner task): require `player.selected == target` each tick, `cannot_select`
  otherwise; expect progress to carry over between commands (item 3).
- `walk_to`: stuck detection is required in practice (item 2b), as planned.
- Build actions (next stage): `build_from_cursor` fails silently out of reach; check first and
  verify after (item 4).
- Target is Factorio 2.1 (mods declare `factorio_version: "2.1"`; 2.1 adds the built-in
  `recycler` mod and moved `mining_progress` onto LuaControl).

## End-to-end on the test server

Run 2026-12-08 with `ingame/e2e.py` on the in-game test server (Factorio 2.1.25, seed 1234567;
the character has no player, Take over and keys go through `autopilot-devtools`). Runs are kept
under `~/.local/share/claude-autopilot/ingame/runs/`, separate from real runs.

**`chop`, with the real Claude Code** (claude-opus-5-5 by account default, Claude Code 2.1.339).
Objective "Walk to the nearest tree and chop it down". 19 s wall time, 9 turns, 10 tool calls,
151 game ticks of play:
- `claude_init` listed exactly the eight `mcp__factorio__*` tools.
- `observe_self`, `scan`, `notes_write` (a plan), then `walk_to (43, -45.4)` "Get within mining
  reach of the nearest tree" → finished, 11.1 tiles in 77 ticks.
- `mine` the dead tree at (45.875, -45.375) from 3.9 tiles → **blocked `out_of_reach`**.
- Claude read the reason and `walk_to (44.5, -45.4)` "Move closer ... since mining reported
  out_of_reach" → finished; `mine` → finished in 61 ticks, +2 wood; `observe_self`; ended with
  `OBJECTIVE COMPLETE`. The daemon ended the run `claude_finished`, `objective_complete: true`;
  the game went back to idle. `setup.json` seed 1234567, `extra_mods: [autopilot-devtools]`
  (expected on the test server).

**Finding → fixed:** `observe_self` reported `reach.mine` as `reach_distance` (10), but the game
only lets a character hand-mine trees, rocks and resources within `resource_reach_distance`
(2.7, plus the target's size); the spike data agrees (trees at ≤2.5 tiles reachable, ≥3.5 not).
`reach.mine` now reports `resource_reach_distance`, the system prompt and the `mine` tool
description tell Claude to walk to about 1 tile from the target, and an in-game test checks that
`reach.mine` matches what `mine` accepts.

**`take_back`, with `tests/fake_claude.py`** (no usage): `observe_self`, then a long `walk_to`;
the take-back key pressed while the walk ran → the call returned `interrupted / take_back`, the
daemon killed the Claude process and ended the run `take_back`, game unpaused and idle.

Still for the player (`docs/checklists/plumbing.md`, part three): the same with their own client
attached, their own button and W key, and how it looks on screen.
