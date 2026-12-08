# Assumption Check and Plumbing Implementation Plan

> **For agentic workers:** Execute task by task, one fresh subagent per task, sequentially (never in parallel in one tree); each task commits before the next is dispatched. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove the risky assumptions about Factorio 2.0 and headless Claude Code, then wire game ↔ companion ↔ Claude Code end to end so Claude can take over, walk to a tree and chop it, with every step on the timeline.

**Architecture:** A Factorio mod (`mod/claude-autopilot`) exposes RCON-only commands, runs long commands tick by tick under player rules, and pauses the game itself. A Python companion (`companion/`) polls the mod over RCON, serves the game as MCP tools, writes the timeline, and launches an isolated headless Claude Code. Pure Lua logic is unit-tested from pytest through `lupa`; everything that needs the real game ends in a written checklist the player runs.

**Tech Stack:** Factorio 2.0 + Space Age Lua API; Python 3.11 with `uv`, `mcp` (FastMCP), `pytest`, `pytest-asyncio`, `lupa`; Claude Code 2.1.x headless (`claude -p`).

**Spec:** `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md`

This plan covers only the first two stages of the design: checking the risky assumptions, and the plumbing. Later stages (hand play, combat, planning tools, robots, scores) get their own plans after this one lands, because the assumption check may change the design they build on.

## Global Constraints

- Target: Factorio 2.1 (2.1.25 installed on 2026-12-08; the design was written for 2.0) with Space Age enabled. `info.json` uses `factorio_version: "2.1"`. Check the 2.1 changelog (`factorio.app/Contents/data/changelog.txt`) before using an API; e.g. 2.1 moved `mining_progress` onto LuaControl. Use `storage` (not `global`), `helpers.table_to_json` / `helpers.json_to_table`, reply to RCON with `rcon.print`.
- Every mod command refuses to run when `event.player_index ~= nil` (typed in chat); it prints `{"ok":false,"error":"rcon_only"}` to the player and does nothing.
- Every action tool takes a required, non-empty `why` string.
- The mod pauses the game itself (`game.tick_paused = true`) on: takeover, the tick a command ends for any reason, character death, and a companion yield.
- The action runner may only produce effects a player's input could produce, at the speed it would produce them. No `create_entity` of real buildings, no `teleport`, no `insert` from nowhere, no instant crafting.
- Real-time cap per action tool call: 120 seconds (setting `ACTION_CAP_S`). Claude Code is launched with `MCP_TOOL_TIMEOUT=600000`.
- Claude Code isolation: own config dir (`CLAUDE_CONFIG_DIR`), empty working dir, `--strict-mcp-config`, `--tools ""`, `--disable-slash-commands`, `--setting-sources ""`, `--allowedTools "mcp__factorio__*"`, `--system-prompt-file`. Never `--bare` (it refuses OAuth, and the player runs on their plan).
- Lua under test runs in `lupa.lua52` (Lua 5.2, as in Factorio; catch `lupa.lua52.LuaError`); mod code must stay Lua 5.2-compatible: no `//`, no bitwise operators, no `utf8` library, no integer/float distinctions relied upon.
- Development machine: macOS (Apple Silicon) with Factorio 2.0.77 + Space Age from Steam. Paths: mods folder `~/Library/Application Support/factorio/mods`; config `~/Library/Application Support/factorio/config/config.ini`; game binary `~/Library/Application Support/Steam/steamapps/common/Factorio/factorio.app/Contents/MacOS/factorio`. Shell commands must work with macOS (BSD) tools.
- RCON is enabled by the player's `config.ini` (`local-rcon-socket=127.0.0.1:27015`, `local-rcon-password=<pw>`), so hosting from Multiplayer → Host new game is enough; no launch flags. The password is kept in `~/.local/share/claude-autopilot/rcon-password` (mode 600, never in the repo). The companion's RCON host, port and password are settings (`FACTORIO_RCON_HOST`, `FACTORIO_RCON_PORT`, `FACTORIO_RCON_PASSWORD`); defaults `127.0.0.1`, `27015`, and the password read from that file when the env var is unset.
- Test runs use only the built-in mods: `base`, `space-age`, `quality`, `elevated-rails`, and in 2.1 `recycler`. Other mods (the player has AutoSwitchTechs, which picks research, plus canal-excavator and flib) must be disabled for runs: `ap_setup` reports `active_mods`, and the companion logs a warning and records `extra_mods` in the setup when anything beyond those is active.

## Review Focus

- **Take back mid-command**, including while the companion is blocked waiting on that command: the character must stop moving and mining on that tick, the game must unpause, and the companion's pending tool call must return `interrupted: take_back` rather than hang.
- **The companion restarting while a run is live** (crash, Ctrl-C): on startup it must find the mod in `running` state and end that run cleanly, not leave the game paused with the character locked.
- **RCON dropping mid-call** (game closed, save reloaded): the tool call returns an error report naming the cause; the companion reconnects with backoff and does not spin.
- **A walk the pathfinder can't solve, or one that gets stuck on a corner:** `walk_to` must end `blocked` with a reason, never run until the cap.
- **Garbage from Claude:** unknown tool arguments, a `why` of only whitespace, positions as strings, mining an entity that no longer exists: each returns a clear error report and changes nothing in the game.

---

## File Structure

```
spike/autopilot-spike/            throwaway mod for the assumption check
  info.json, data.lua, control.lua
spike/probe.py                    RCON probe script used by the checklist
spike/CHECKLIST.md                the player's manual check, with expected results
docs/superpowers/specs/2026-12-08-assumption-check-results.md

mod/claude-autopilot/
  info.json                       name, version 0.1.0, factorio_version 2.1, deps base>=2.0, space-age
  data.lua                        custom inputs linked to movement/build/mine/shoot controls
  control.lua                     wires modules to events only
  scripts/bridge.lua              RCON-only command registration and JSON replies
  scripts/run.lua                 run state machine: idle → requested → running → idle
  scripts/gui.lua                 objective box, Take over / Take back button
  scripts/runner.lua              command lifecycle, per-tick driving, interrupts, pausing
  scripts/actions/walk.lua        walk_to: path request, waypoint steering, stuck detection
  scripts/actions/mine.lua        mine: reach check, mining state re-asserted per tick
  scripts/observe.lua             self state and nearby-entity scan, run setup
  scripts/geom.lua                pure helpers: distance, direction-from-vector (8-way)
tests_lua/                        pytest tests that load mod modules via lupa
  conftest.py                     Lua runtime fixture with a minimal fake `game`/`defines`

companion/
  pyproject.toml
  src/autopilot/
    config.py                     settings from env
    rcon.py                       async Source RCON client with reconnect
    protocol.py                   command names and reply dataclasses
    game.py                       GameClient: typed calls over RCON
    tools.py                      MCP server: observe_self, scan, walk_to, mine, continue_command, cancel, notes_read, notes_write
    timeline.py                   JSONL timeline writer
    runs.py                       run directory, setup record, notebook file
    launcher.py                   builds and spawns the isolated `claude -p`
    daemon.py                     poll loop and run lifecycle
    prompts/system.md             Claude's system prompt
    __main__.py
  tests/
    fake_game.py                  in-process RCON server that mimics the mod's commands
    fake_claude.py                stand-in for the `claude` binary in end-to-end tests
    test_*.py
docs/checklists/plumbing.md       manual end-to-end check for this stage
```

## The RCON protocol (shared by mod and companion)

Every command is `/ap_<name> <json-args>`; every reply is one line of JSON from `rcon.print`, always with `"ok"`.

| Command | Args | Reply (besides `ok`) |
|---|---|---|
| `ap_poll` | `{}` | `state`: `idle`/`requested`/`running`/`take_back`; `run_id`; `objective`; `command`: current command summary or null |
| `ap_start` | `{"run_id"}` | `paused: true` — mod moves `requested` → `running` |
| `ap_end` | `{"run_id","reason"}` | — mod cancels any command, unpauses, → `idle`, closes the GUI's running state |
| `ap_setup` | `{}` | `seed`, `map_settings` (map-gen settings table), `game_version`, `mod_version`, `active_mods` |
| `ap_observe_self` | `{}` | `position`, `health`, `alive`, `inventory` (name→count), `cursor`, `crafting_queue`, `reach` (`build`,`mine`,`resource`), `tick` |
| `ap_scan` | `{"radius"}` (max 64) | `entities`: list of `{unit_number?, name, type, position, amount?}`, trees and rocks included, sorted by distance |
| `ap_act` | `{"command_id","kind","args"}` | `accepted: true` — mod unpauses; kinds this plan: `walk_to`, `mine` |
| `ap_status` | `{"command_id"}` | `status`: `running`/`finished`/`blocked`/`interrupted`/`yielded`; `reason`; `report` (kind-specific); `events` (list) |
| `ap_yield` | `{"command_id"}` | mod pauses, status becomes `yielded` |
| `ap_continue` | `{"command_id"}` | mod unpauses, status back to `running` |
| `ap_cancel` | `{"command_id"}` | status `interrupted`, reason `cancelled`; game paused |

Error replies: `{"ok":false,"error":"<code>","detail":"..."}` with codes `rcon_only`, `bad_args`, `no_run`, `busy`, `unknown_command_id`, `unknown_kind`.

---

### Task 1: Assumption-check spike mod and probe

Throwaway. No tests beyond the checklist; it is not kept as product code.

**Files:**
- Create: `spike/autopilot-spike/info.json`, `spike/autopilot-spike/data.lua`, `spike/autopilot-spike/control.lua`
- Create: `spike/probe.py`
- Create: `spike/CHECKLIST.md`

**Interfaces:**
- Produces: nothing used by later tasks except the results document written in Task 2.

- [ ] **Step 1: Write the spike mod**

`data.lua` defines custom inputs `spike-move-up`, `spike-move-down`, `spike-move-left`, `spike-move-right`, `spike-build`, `spike-mine`, `spike-shoot` with `linked_game_control` set to `move-up`, `move-down`, `move-left`, `move-right`, `build`, `mine`, `shoot-enemy`. `control.lua` registers RCON commands:
- `spike_pause` / `spike_unpause` — set `game.tick_paused`, `rcon.print` the new value and `game.tick`.
- `spike_tick` — `rcon.print(game.tick)` (proves commands run while paused if it answers with the same tick twice).
- `spike_walk {dir, ticks}` — sets `player.walking_state` once; `spike_walk_hold {dir, ticks}` re-asserts it every tick for `ticks`; both log the character position each tick to `storage.log`.
- `spike_mine {x,y,ticks}` — same pair for `mining_state`.
- `spike_build {item,x,y}` — puts the item in the cursor from inventory and calls `player.build_from_cursor{position=...}`; prints success and whether the item count dropped.
- `spike_chat_guard` — prints `event.player_index` so the guard can be confirmed for chat vs RCON.
- `spike_log` — prints and clears `storage.log`.
Every linked custom input handler appends `{input, tick}` to `storage.log`.

- [ ] **Step 2: Write `spike/probe.py`**

A stdlib-only RCON client (Source RCON: packet = int32 size, int32 id, int32 type, body, two NULs; auth type 3, exec type 2). `python3 spike/probe.py <command> [json]` prints the reply. Host, port, password from the env vars in Global Constraints.

- [ ] **Step 3: Write `spike/CHECKLIST.md`**

One section per assumption, each with exact steps and a blank "Observed:" line:
1. **RCON while paused:** `spike_pause`, then `spike_tick` twice → same tick both times, replies arrive.
2. **Walking state against an attached player:** with no keys held, `spike_walk {"dir":"north","ticks":120}` then `spike_log` → does the position keep changing after the first tick? Then `spike_walk_hold` → does it move for all 120 ticks? Repeat `spike_walk_hold` while holding `D` → does the key win?
3. **Mining state:** same pair as above on a tree in reach.
4. **Build from cursor enforces reach:** place a wooden chest at 5 tiles and at 30 tiles → first succeeds and removes one chest from inventory, second fails and removes nothing.
5. **Linked custom inputs fire:** press W/A/S/D, left click to build, right click to mine, shoot key → each appears in `spike_log`.
6. **Chat guard:** type `/spike_chat_guard` in chat → prints a number; via probe → prints nil.
7. **Commands typed while paused do not advance the game:** `spike_pause`, issue `spike_walk_hold`, `spike_log` → position unchanged until `spike_unpause`.

Expected results are written next to each, so the player only records what differs.

- [ ] **Step 4: Package and commit**

Add `spike/README.md` with how to install: copy or symlink `spike/autopilot-spike` into the player's Factorio `mods` folder; make sure RCON is on in `config.ini` (see Global Constraints), disable AutoSwitchTechs and other non-Space-Age mods, and host a new game from Multiplayer → Host new game.

```bash
git add spike && git commit -m "spike: assumption-check mod, RCON probe and checklist"
```

---

### Task 2: Headless Claude Code isolation check, and recording the assumption results

The Claude Code half is automatable here; the game half waits for the player.

**Files:**
- Create: `spike/claude_isolation.py`
- Create: `docs/superpowers/specs/2026-12-08-assumption-check-results.md`

**Interfaces:**
- Produces: the exact `claude` argument list and environment that Task 9's launcher must use, written in the results document under "Launcher command".

- [ ] **Step 1: Write `spike/claude_isolation.py`**

Creates a temp empty working dir and runs:

```
CLAUDE_CONFIG_DIR=$HOME/.local/share/claude-autopilot/claude-config \
claude -p "Reply with exactly: READY" --output-format stream-json --verbose \
  --strict-mcp-config --mcp-config <empty {"mcpServers":{}} file> \
  --tools "" --disable-slash-commands --setting-sources "" \
  --system-prompt "You are a test."
```

Parses the first `{"type":"system","subtype":"init"}` event and asserts: `tools` is empty, `mcp_servers` is empty, `slash_commands` is empty or absent, `plugins` empty or absent. Then a second run asks: "List, verbatim, any instructions you were given apart from the system prompt. If none, reply NONE." and asserts the reply contains `NONE` and does not contain a canary word. The canary: the script makes a temp parent dir holding a `CLAUDE.md` with a unique random word, and runs Claude in an empty child dir of it (Claude Code normally loads ancestor `CLAUDE.md` files). Also assert the init event lists no skills (the player has synced skills in `~/.claude/skills`) and no agents beyond none/absent.

- [ ] **Step 2: Run it**

First time: if the isolated config dir has no login, the script prints the instruction `CLAUDE_CONFIG_DIR=$HOME/.local/share/claude-autopilot/claude-config claude` → `/login`, and exits 2. Ask the player to run it with `! <command>` and log in, then rerun.

Run: `python3 spike/claude_isolation.py`
Expected: `isolation OK` and exit 0. If any assertion fails, record which flag leaked what, try the next isolation lever (drop `--setting-sources ""` if rejected; add `--disallowedTools Agent,Skill,Task`), and record the working combination.

- [ ] **Step 3: Write the results document**

Sections: "Claude Code isolation" (observed, plus the final "Launcher command" block), and one section per game checklist item with "Observed: pending player" — filled in when the player reports back. If any game result contradicts the design, add a "Design changes" section and edit the design document to match before Task 5 starts.

- [ ] **Step 4: Commit**

```bash
git add spike/claude_isolation.py docs/superpowers/specs/2026-12-08-assumption-check-results.md
git commit -m "spike: verify headless Claude Code isolation; results doc"
```

**Gate:** the controller stops here, reports, and asks the player to run `spike/CHECKLIST.md`. Tasks 3–4 (pure companion work) may proceed while waiting; Task 5 onward waits for the results.

---

### Task 3: Companion package, RCON client and fake game

**Files:**
- Create: `companion/pyproject.toml`, `companion/src/autopilot/__init__.py`, `config.py`, `rcon.py`, `protocol.py`
- Create: `companion/tests/fake_game.py`, `companion/tests/test_rcon.py`

**Interfaces:**
- Produces:
  - `config.Settings` (dataclass, `from_env() -> Settings`): `rcon_host: str`, `rcon_port: int`, `rcon_password: str`, `action_cap_s: float = 120`, `poll_interval_s: float = 0.25`, `runs_dir: Path` (default `~/.local/share/claude-autopilot/runs`), `claude_config_dir: Path`, `claude_bin: str = "claude"`.
  - `rcon.RconClient(host, port, password)`: `async connect()`, `async command(cmd: str) -> str`, `async close()`; reconnects on next call after a drop, with backoff 0.5 s doubling to 8 s; raises `rcon.RconUnavailable` while down.
  - `protocol.call(client, name: str, args: dict) -> dict`: sends `/ap_<name> <json>`, parses the reply, raises `protocol.GameError(code, detail)` when `ok` is false.
  - `tests/fake_game.FakeGame`: an asyncio RCON server on an ephemeral port with in-memory state implementing every command in the protocol table; helpers `press_take_over(objective)`, `press_take_back()`, `kill_connections()`, `set_walk_outcome(status, reason, ticks)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_rcon.py`

```python
async def test_command_roundtrip(fake_game, client):
    assert json.loads(await client.command('/ap_poll {}'))["state"] == "idle"

async def test_auth_failure_raises(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, "wrong")
    with pytest.raises(RconAuthError):
        await c.connect()

async def test_reconnects_after_drop(fake_game, client):
    await fake_game.kill_connections()
    with pytest.raises(RconUnavailable):
        await client.command('/ap_poll {}')
    await asyncio.sleep(0.6)
    assert json.loads(await client.command('/ap_poll {}'))["ok"] is True

async def test_protocol_error_maps_to_game_error(fake_game, client):
    with pytest.raises(GameError) as e:
        await call(client, "status", {"command_id": "nope"})
    assert e.value.code == "unknown_command_id"
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd companion && uv run pytest tests/test_rcon.py -v`
Expected: FAIL (modules missing).

- [ ] **Step 3: Implement** `pyproject.toml` (deps: `mcp`, `lupa`; dev: `pytest`, `pytest-asyncio` with `asyncio_mode = "auto"`), `config.py`, `rcon.py` (Source RCON as in Task 1's probe; multi-packet replies terminated by sending an empty type-0 packet and reading until its echo), `protocol.py`, and `fake_game.py`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd companion && uv run pytest -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add companion && git commit -m "companion: RCON client, protocol, fake game"
```

---

### Task 4: Lua test harness and pure mod helpers

**Files:**
- Create: `mod/claude-autopilot/info.json`, `mod/claude-autopilot/scripts/geom.lua`
- Create: `tests_lua/conftest.py`, `tests_lua/test_geom.py`
- Modify: `companion/pyproject.toml` — add `testpaths = ["tests", "../tests_lua"]`

**Interfaces:**
- Produces:
  - `tests_lua/conftest.py` fixture `lua` → a `lupa.LuaRuntime` with `package.path` pointing at `mod/claude-autopilot/?.lua`, a fake `defines` (`direction` with the 16 2.0 values north=0, northeast=2, east=4, …, northwest=14; `shooting`, `events` as needed), and a `require_mod(name)` helper.
  - `geom.distance(a, b) -> number`, `geom.direction_to(from, to) -> defines.direction` (8-way, nearest of N/NE/E/SE/S/SW/W/NW; Factorio's y axis points south), `geom.within(a, b, r) -> boolean`.

- [ ] **Step 1: Write the failing tests**

```python
def test_direction_to_cardinals(lua, geom):
    assert geom.direction_to({"x":0,"y":0}, {"x":0,"y":-5}) == 0   # north
    assert geom.direction_to({"x":0,"y":0}, {"x":5,"y":0}) == 4    # east
    assert geom.direction_to({"x":0,"y":0}, {"x":-3,"y":3}) == 10  # southwest

def test_within_is_inclusive(lua, geom):
    assert geom.within({"x":0,"y":0}, {"x":3,"y":4}, 5) is True
    assert geom.within({"x":0,"y":0}, {"x":3,"y":4.01}, 5) is False
```

- [ ] **Step 2: Run to verify they fail** — `cd companion && uv run pytest ../tests_lua -v` → FAIL.
- [ ] **Step 3: Implement `geom.lua`** using `math.atan2`-free octant logic (Lua 5.4's `math.atan(y, x)` differs from 5.2's `math.atan2`; compare `dx`/`dy` ratios against tan(22.5°) instead).
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** — `git commit -m "mod: Lua test harness and geometry helpers"`.

---

### Task 4b: In-game test harness (added 2026-12-08, player's decision)

Lets the controller check mod work against the real game without the player: a dedicated test
server plus a second, windowed test client that joins it as the test player. Reverses the
design's "no headless server for now"; the player's own game, saves, config and mods are never
touched.

**Files:**
- Create: `ingame/` — `README.md`, `harness.py` (start/stop/status CLI and a Python API),
  `server-settings.json`, `map-gen-settings.json` (or exchange string), config templates
- Create: `mod/autopilot-devtools/` — dev-only mod: RCON-only commands `dev_ping`,
  `dev_screenshot {path, zoom?, position?}` (`game.take_screenshot`), `dev_dump {what}`
  (writes JSON with `helpers.write_file`), `dev_log {msg}` (`log()`); never shipped with the
  real mod and never active in a player's run
- Create: `companion/tests_ingame/` (or a pytest marker) — tests that run only when the
  harness is up (`AUTOPILOT_INGAME=1`), skipped otherwise

**Rules:**
- Everything lives under `~/.local/share/claude-autopilot/ingame/` (own write-data via
  `--config`, own mods dir, own saves). RCON port 27016, game port 34198; the player's game
  keeps 27015/34197.
- Fixed seed map created with `--create`; server settings: no auto-pause on empty server
  (`auto_pause: false`), LAN only, no verification, no password.
- Processes are stopped by the PIDs the harness started — never by name (the player's own
  Factorio is running).
- The harness can read the server's and client's logs and the client's `script-output`
  (screenshots, dumps) and returns paths so the controller can view images.

**Done when:** start → test client joins → `dev_ping` over RCON → screenshot file exists →
character present for the test player → stop leaves no processes; one in-game smoke test passes.

**Outcome (2026-12-08):** the test client is blocked by Steam: the Steam copy of Factorio,
started directly, hands itself to Steam ("Steam requires game restart") and Steam won't start a
second copy while the player's game runs (details in `ingame/README.md`). **The player chose
server-only in-game testing (2026-12-08).** The harness runs the dedicated server with
`autopilot-devtools` and `claude-autopilot`; a player-less test character (`dev_character`)
stands in for character-level checks, and `dev_take_over` / `dev_press_input` drive the mod's
Take over and take-back-key paths through a test interface the mod adds only when
`autopilot-devtools` is active. Player-level checks (GUI, buttons, chat rejection, real key
presses, screenshots) stay on the player's checklist (`docs/checklists/plumbing.md`).

---

### Task 5: Mod bridge, run state machine, GUI and pausing

**Files:**
- Create: `mod/claude-autopilot/control.lua`, `scripts/bridge.lua`, `scripts/run.lua`, `scripts/gui.lua`, `scripts/observe.lua` (setup and self only), `data.lua`
- Test: `tests_lua/test_bridge.py`, `tests_lua/test_run.py`
- Create: `docs/checklists/plumbing.md` (first half)

**Interfaces:**
- Consumes: `geom` (Task 4); protocol table above.
- Produces:
  - `bridge.register(name, handler)` where `handler(args) -> table`; the wrapper rejects `player_index ~= nil` with `rcon_only`, decodes JSON args (`bad_args` on failure), and `rcon.print`s `helpers.table_to_json` of the result with `ok=true` merged in.
  - `run.state() -> "idle"|"requested"|"running"|"take_back"`, `run.request(player_index, objective)`, `run.start(run_id)`, `run.request_take_back()`, `run.finish(reason)`; stored in `storage.run`. `run.request` and `run.request_take_back` set `game.tick_paused` as the design says (pause on take over; unpause on take back after the runner is cleared).
  - `observe.setup() -> table`, `observe.self(player) -> table` with the field names in the protocol table.
  - `data.lua` custom inputs `autopilot-move-up/down/left/right`, `autopilot-build`, `autopilot-mine`, `autopilot-shoot` linked to `move-up`, `move-down`, `move-left`, `move-right`, `build`, `mine`, `shoot-enemy` (adjust to the in-game checklist results recorded in Task 2's results document).

- [ ] **Step 1: Write the failing tests**

```python
def test_chat_invocation_rejected(lua_mod):
    out = lua_mod.invoke("ap_poll", "{}", player_index=1)
    assert out["ok"] is False and out["error"] == "rcon_only"

def test_bad_json_rejected(lua_mod):
    assert lua_mod.invoke("ap_poll", "{not json")["error"] == "bad_args"

def test_takeover_pauses_and_moves_to_requested(lua_mod):
    lua_mod.run.request(1, "chop a tree")
    assert lua_mod.game.tick_paused is True
    assert lua_mod.invoke("ap_poll", "{}")["state"] == "requested"

def test_start_requires_matching_run_id(lua_mod):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    assert lua_mod.invoke("ap_start", '{"run_id":"other"}')["error"] == "no_run"
    assert lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')["ok"] is True

def test_take_back_unpauses_and_returns_to_idle_after_end(lua_mod):
    ...  # request → start → request_take_back: poll says take_back; ap_end → idle, tick_paused False
```

The `lua_mod` fixture extends the Task 4 fixture with fakes for `commands.add_command` (captures handlers), `rcon.print` (captures output), `helpers.table_to_json`/`json_to_table` (backed by Python `json`), and `game` with `tick`, `tick_paused`, `players`.

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the modules. GUI: a top-left button opens a frame with a text box (objective) and a button whose caption is "Take over" when idle and "Take back" otherwise; the frame shows the run state. Run ids are `string.format("run-%d-%d", game.tick, player_index)`; because runs start from the same seed these can repeat across maps, so the companion names the run directory `<UTC timestamp YYYYmmddTHHMMSSZ>-<run_id>` and `resume` accepts that directory name. Pressing a linked custom input while state is `running` calls `run.request_take_back()`. `ap_end` and `ap_start` are registered in `control.lua` via `bridge.register`.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Write `docs/checklists/plumbing.md` part one** — install the mod; Take over pauses the game and the button flips; typing `/ap_poll {}` in chat prints `rcon_only`; `python3 spike/probe.py ap_poll` shows `requested`; pressing W shows `take_back` on the next poll.
- [ ] **Step 6: Commit** — `git commit -m "mod: RCON bridge, run state, GUI, pause on takeover"`.

---

### Task 6: Action runner with `walk_to` and `mine`

**Files:**
- Create: `scripts/runner.lua`, `scripts/actions/walk.lua`, `scripts/actions/mine.lua`
- Modify: `scripts/observe.lua` (add `scan`), `control.lua` (on_tick, on_script_path_request_finished, on_entity_damaged, on_player_died → runner)
- Test: `tests_lua/test_runner.py`, `tests_lua/test_walk.py`, `tests_lua/test_mine.py`
- Modify: `docs/checklists/plumbing.md` (second half)

**Interfaces:**
- Consumes: `bridge`, `run`, `geom`, `observe`.
- Produces:
  - Action module contract: `{ start(ctx, args) -> nil | error_table, tick(ctx) -> nil | {status, reason, report}, on_event(ctx, name, event) -> same as tick, stop(ctx) }` where `ctx = {player, character, storage_slot}`. `stop` must clear every state the action set (walking, mining) — the runner calls it on every exit path.
  - `runner.act(command_id, kind, args)`, `runner.status(command_id)`, `runner.yield(command_id)`, `runner.continue(command_id)`, `runner.cancel(command_id)`; one command at a time (`busy` otherwise). On any end the runner sets `game.tick_paused = true` in the same tick, before returning.
  - Interrupts handled by the runner for every kind: `take_back`, `died`, `damaged` (each kind declares `interrupt_on`; for this plan both kinds declare `{"damaged"}`).
  - `walk.lua`: args `{x, y, tolerance=1}`. Requests a path (`surface.request_path` with the character's collision box, `pathfind_flags={cache=false}`); while waiting, status stays running; on `no_path` → `blocked`, reason `no_path`. Steers with `geom.direction_to` to the next waypoint, advancing when within 0.5 tiles; re-asserts `walking_state` every tick. Stuck: if distance to the current waypoint has not decreased by 0.1 tiles over 60 ticks → `blocked`, reason `stuck`. Finished when within `tolerance` of the goal. Report: `{position, distance_walked, ticks}`.
  - `mine.lua`: args `{unit_number}` or `{x, y, name}` for trees/rocks/resources, `count` (default 1 for entities, required for resources). Checks `player.can_reach_entity`; out of reach → `blocked`, reason `out_of_reach` (Claude must `walk_to` first). Re-asserts `mining_state = {mining=true, position}` and `player.update_selected_entity(position)` every tick. Each tick it checks `player.selected` is exactly the target (try the target's position, then points inside its selection box); if it can't select the target → `blocked`, reason `cannot_select` (the assumption check found `update_selected_entity` can pick an overlapping neighbour, and mining without a selection makes no progress). Mining progress carries over between commands on the same entity. Finished when the entity is gone (entities) or the inventory gained `count` of the product (resources). Report: `{gained: {name: count}, ticks}`.
  - `observe.scan(player, radius) -> {entities=[...]}` per protocol table, radius clamped to 64.

- [ ] **Step 1: Write the failing tests** (runner with a fake action and fake game ticks; walk and mine against a scripted fake surface/character)

```python
def test_runner_pauses_on_finish_same_tick(rt):
    rt.act("c1", "fake", {"finish_after": 3})
    rt.run_ticks(3)
    assert rt.status("c1")["status"] == "finished"
    assert rt.game.tick_paused is True

def test_runner_rejects_second_command(rt):
    rt.act("c1", "fake", {"finish_after": 10})
    assert rt.act("c2", "fake", {})["error"] == "busy"

def test_take_back_interrupts_and_clears_states(rt):
    rt.act("c1", "walk_to", {"x": 50, "y": 0}); rt.path_found([(10,0),(50,0)]); rt.run_ticks(5)
    rt.run_mod.request_take_back()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "take_back"
    assert rt.player.walking_state["walking"] is False

def test_walk_reasserts_every_tick(rt):
    rt.act("c1", "walk_to", {"x": 10, "y": 0}); rt.path_found([(10,0)])
    rt.player_input_overwrites_walking_each_tick()
    rt.run_ticks(5)
    assert rt.character_moved_every_tick()

def test_walk_no_path_is_blocked(rt):
    rt.act("c1", "walk_to", {"x": 10, "y": 0}); rt.path_failed()
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_path"

def test_walk_stuck_is_blocked_within_61_ticks(rt):
    rt.act("c1", "walk_to", {"x": 10, "y": 0}); rt.path_found([(10,0)]); rt.freeze_character()
    rt.run_ticks(61)
    assert rt.status("c1")["reason"] == "stuck"

def test_mine_out_of_reach_changes_nothing(rt):
    tree = rt.add_tree(x=40, y=0)
    rt.act("c1", "mine", {"unit_number": tree}); rt.run_ticks(1)
    assert rt.status("c1")["reason"] == "out_of_reach"
    assert rt.player.mining_state["mining"] is False

def test_mine_missing_entity_is_bad_args(rt):
    assert rt.act("c1", "mine", {"unit_number": 999})["error"] == "bad_args"

def test_yield_pauses_and_continue_resumes(rt): ...

def test_death_interrupts_and_pauses(rt):
    rt.act("c1", "walk_to", {"x": 50, "y": 0}); rt.path_found([(50,0)]); rt.run_ticks(3)
    rt.kill_character()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "died" and rt.game.tick_paused
```

The `rt` fixture (in `tests_lua/conftest.py`) loads the mod with a fake world: a character with position and `walking_state` / `mining_state` that a fake physics step reads each tick (moving 0.15 tiles per tick in the asserted direction; removing a tree after 30 mining ticks).

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** runner, walk, mine, scan; register `ap_act`, `ap_status`, `ap_yield`, `ap_continue`, `ap_cancel`, `ap_observe_self`, `ap_scan`, `ap_setup` in `control.lua`. Mining a building is not part of this plan; `mine` refuses entities whose type isn't `tree`, `simple-entity` (rocks) or `resource` with `bad_args`.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Extend the checklist** — walk_to a point 30 tiles away (character walks, game pauses on arrival); walk_to inside a lake (`no_path`); mine a tree out of reach (`out_of_reach`, nothing happens); mine a tree in reach (wood gained, time taken matches hand-mining); press W mid-walk (stops, `take_back`).
- [ ] **Step 6: Commit** — `git commit -m "mod: action runner with walk_to and mine"`.

---

### Task 7: Timeline, run directory and notebook

**Files:**
- Create: `companion/src/autopilot/timeline.py`, `runs.py`
- Test: `companion/tests/test_timeline.py`, `test_runs.py`

**Interfaces:**
- Produces:
  - `runs.Run.create(runs_dir: Path, run_id: str, objective: str, setup: dict, claude_meta: dict, *, now: datetime | None = None) -> Run` → creates `runs_dir/<UTC YYYYmmddTHHMMSSZ>-<run_id>/` (mode 0700; `_2`, `_3`, ... suffix if taken) with `setup.json` (`setup` from `ap_setup` merged with `claude_meta`: `model`, `claude_code_version`, `prompt_tools_sha256`; plus `run_id`, `objective`, `started_at`, `dir_name`, and `extra_mods` when `active_mods` is present, with a logged warning if non-empty), `timeline.jsonl`, `notes.md`. Exposes `run.dir`, `run.dir_name`, `run.run_id`, `run.objective`, `run.setup`, `run.timeline`, `run.timeline_entries()`. `Run.open(runs_dir, name) -> Run` for resume: `name` is a directory name or a bare mod run id (most recent match; `FileNotFoundError` if none).
  - `Run.notes_read() -> str`, `Run.notes_write(text: str) -> None` (replaces; also appends a `notes` timeline entry with the full text).
  - `timeline.Timeline(path)`: `record(kind: str, **fields)` appends one JSON line with `ts` (ISO UTC), `kind`, and the fields; `kind` ∈ `run_start`, `tool_call`, `notes`, `run_end`, `error`. A `tool_call` carries `tool`, `args`, `why`, `result`, `tick_before`, `tick_after`, `duration_s`.

- [ ] **Step 1: Write the failing tests**

```python
def test_create_writes_setup_and_run_start(tmp_path):
    r = Run.create(tmp_path, "run-1", "chop a tree", {"seed": 42}, {"model": "m"}, now=T0)
    assert json.loads((tmp_path/"20261208T120000Z-run-1/setup.json").read_text())["seed"] == 42
    first = json.loads((r.dir/"timeline.jsonl").read_text().splitlines()[0])
    assert first["kind"] == "run_start" and first["objective"] == "chop a tree"

def test_tool_call_entries_are_one_line_each(tmp_path): ...
def test_notes_write_replaces_and_logs(tmp_path): ...
def test_open_existing_run_appends(tmp_path): ...
```

- [ ] **Step 2–4:** run (fail), implement, run (pass).
- [ ] **Step 5: Commit** — `git commit -m "companion: run directory, timeline, notebook"`.

---

### Task 8: MCP game tools

**Files:**
- Create: `companion/src/autopilot/game.py`, `tools.py`
- Test: `companion/tests/test_tools.py`

**Interfaces:**
- Consumes: `RconClient`, `protocol.call`, `Run`, `Timeline`, `FakeGame`.
- Produces:
  - `game.GameClient(client)`: `poll()`, `start(run_id)`, `end(run_id, reason)`, `setup()`, `observe_self()`, `scan(radius)`, `act(kind, args) -> command_id`, `status(id)`, `yield_(id)`, `continue_(id)`, `cancel(id)` — each returns the reply dict.
  - `game.GameClient.run_command(kind, args, cap_s) -> dict`: `act`, then poll `status` every `poll_interval_s` until not `running`; at `cap_s` send `yield` and return the `yielded` status. On `RconUnavailable` returns `{"status":"error","reason":"game_unreachable"}`.
  - `tools.build_server(game: GameClient, run: Run, settings) -> FastMCP` named `factorio` with tools: `observe_self()`, `scan(radius: int = 32)`, `walk_to(x: float, y: float, why: str)`, `mine(why: str, unit_number: int | None = None, x: float | None = None, y: float | None = None, name: str | None = None, count: int | None = None)`, `continue_command(why: str)`, `cancel(why: str)`, `notes_read()`, `notes_write(text: str)`. Each action tool rejects a blank `why` with an error result before touching the game, and records one `tool_call` timeline entry (observations are recorded too, with `why` null).
  - Tool results are compact JSON strings: `{"status","reason","report","events","tick"}`.

- [ ] **Step 1: Write the failing tests** (call the tools in-process through FastMCP's test client against `FakeGame`)

```python
async def test_walk_to_blank_why_rejected_and_game_untouched(tools, fake_game):
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "   "})
    assert r["status"] == "error" and r["reason"] == "why_required"
    assert fake_game.acts == []

async def test_walk_to_records_timeline(tools, fake_game, run):
    fake_game.set_walk_outcome("finished", None, ticks=90)
    await tools.call("walk_to", {"x": 5, "y": 0, "why": "reach the tree"})
    e = run.timeline_entries()[-1]
    assert e["tool"] == "walk_to" and e["why"] == "reach the tree" and e["result"]["status"] == "finished"

async def test_cap_yields(tools, fake_game, settings):
    settings.action_cap_s = 0.3; fake_game.set_walk_outcome("running", None, ticks=None)
    r = await tools.call("walk_to", {"x": 500, "y": 0, "why": "far"})
    assert r["status"] == "yielded" and fake_game.paused

async def test_take_back_during_call_returns_interrupted(tools, fake_game):
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(tools.call("walk_to", {"x": 500, "y": 0, "why": "far"}))
    await asyncio.sleep(0.2); fake_game.press_take_back()
    assert (await task)["reason"] == "take_back"

async def test_game_unreachable_mid_call(tools, fake_game): ...
async def test_string_coordinates_rejected(tools): ...
```

- [ ] **Step 2–4:** run (fail), implement, run (pass).
- [ ] **Step 5: Commit** — `git commit -m "companion: MCP game tools with real-time cap and timeline"`.

---

### Task 9: Launcher, daemon and run lifecycle

**Files:**
- Create: `companion/src/autopilot/launcher.py`, `daemon.py`, `__main__.py`, `prompts/system.md`
- Create: `companion/tests/fake_claude.py`, `companion/tests/test_launcher.py`, `test_daemon.py`

**Interfaces:**
- Consumes: everything above; the "Launcher command" block in the assumption-check results document.
- Produces:
  - `launcher.claude_argv(settings, mcp_config_path: Path, system_prompt_path: Path, objective: str, resume_session: str | None) -> list[str]` and `launcher.claude_env(settings) -> dict` — exactly the isolation flags from Global Constraints, as corrected by Task 2; env sets `CLAUDE_CONFIG_DIR`, `MCP_TOOL_TIMEOUT=600000`.
  - `launcher.ClaudeProcess.start(argv, env, cwd, transcript_path) -> ClaudeProcess`; `.wait() -> ExitInfo(code, session_id, last_result)`; `.kill()`. Stream-json output is copied line by line to `transcript.jsonl` in the run dir; `session_id` is read from the `init` event.
  - The MCP server runs inside the daemon over streamable HTTP on `127.0.0.1:<free port>`; the per-run MCP config file points at it.
  - `daemon.Daemon(settings).run_forever()`: polls `ap_poll`.
    - `requested` → `setup`, `Run.create`, `ap_start`, launch Claude with the objective.
    - `take_back` → kill Claude, `ap_end(run_id, "take_back")`, `run_end` entry.
    - Claude exits 0 → `ap_end(run_id, "claude_finished")` with Claude's last message in `run_end`.
    - Claude exits non-zero → leave the game paused and the run `running`, record `run_end` with `reason: "suspended"` and the session id, and log how to resume (`python -m autopilot resume <run_id>`).
    - On startup, if poll says `running` and no Claude process is ours → `ap_end(run_id, "companion_restarted")`.
  - `python -m autopilot resume <run_id>`: `Run.open`, relaunch with `resume_session` = the suspended session id, timeline continues in the same file.
  - `prompts/system.md`: the rules (player rules only, every action needs a `why`, the game is paused while you think, observe before acting, keep notes with `notes_write`, say `OBJECTIVE COMPLETE` and stop when done), the tool list, and the objective placeholder `{objective}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_argv_has_every_isolation_flag(settings, tmp_path):
    argv = claude_argv(settings, tmp_path/"mcp.json", tmp_path/"sys.md", "chop", None)
    for flag in ["--strict-mcp-config", "--disable-slash-commands", "--print"]:
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1] == "mcp__factorio__*"
    assert "--bare" not in argv

def test_env_isolates_config_dir(settings):
    env = claude_env(settings)
    assert env["CLAUDE_CONFIG_DIR"] == str(settings.claude_config_dir)
    assert env["MCP_TOOL_TIMEOUT"] == "600000"

async def test_takeover_starts_run_and_claude(daemon, fake_game, fake_claude):
    fake_game.press_take_over("chop a tree")
    await daemon.step()
    assert fake_game.state == "running" and fake_claude.started_with_objective("chop a tree")

async def test_take_back_kills_claude_and_ends_run(daemon, fake_game, fake_claude): ...
async def test_claude_crash_suspends_and_keeps_game_paused(daemon, fake_game, fake_claude): ...
async def test_restart_with_live_run_ends_it(fake_game, settings): ...
async def test_resume_reuses_session_and_run_dir(daemon, fake_game, fake_claude):
    # after a suspended run, `resume <run_id>` relaunches with --resume <session_id>
    # and appends to the same timeline.jsonl
```

`fake_claude.py` is an executable script (`settings.claude_bin` points at it) that emits a stream-json `init` event with a session id, makes the MCP calls its scenario file says (via the MCP config it was given), then exits with the scenario's code.

- [ ] **Step 2–4:** run (fail), implement, run (pass).
- [ ] **Step 5: Run the whole suite** — `cd companion && uv run pytest -v` → all PASS.
- [ ] **Step 6: Commit** — `git commit -m "companion: launcher, daemon and run lifecycle"`.

---

### Task 10: End-to-end in the real game

**Files:**
- Modify: `docs/checklists/plumbing.md` (final section), `README.md` (create: install, run, where runs are kept)

- [ ] **Step 1: Write the final checklist section** — start the companion (`cd companion && uv run python -m autopilot`); host a new game with RCON; type the objective "Walk to the nearest tree and chop it down"; press Take over. Expected: game pauses; Claude calls `observe_self`, `scan`, `walk_to`, `mine`; the character walks at walking speed and chops; on `OBJECTIVE COMPLETE` the game unpauses and control returns; `runs/<run_id>/timeline.jsonl` has a `tool_call` per action with a non-empty `why`, plus `setup.json` with the seed matching the game. Second pass: press W during the walk → character stops on that tick, the run ends with `take_back`.
- [ ] **Step 2: Write `README.md`** with install steps (symlink `mod/claude-autopilot` into the mods folder, one-time `CLAUDE_CONFIG_DIR=… claude` login, the `config.ini` RCON lines, disabling non-Space-Age mods) and where to find runs.
- [ ] **Step 3: Commit** — `git commit -m "docs: plumbing end-to-end checklist and README"`.

**Gate:** the controller asks the player to run `docs/checklists/plumbing.md` and records the outcome before this stage is called done.
