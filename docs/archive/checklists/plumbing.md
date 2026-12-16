# Plumbing — player's checklist

Only what needs a real player at the keyboard. Everything the test server can check without a
player is covered by the in-game tests (`companion/tests_ingame/test_ingame_autopilot.py`, run
against `ingame/harness.py`): `ap_poll` / `ap_start` / `ap_end` / `ap_setup` over real RCON, the
real seed and mod list in `ap_setup`, `no_run` and `bad_args` replies, Take over pausing the
game, `ap_start`, a take-back key press unpausing the game, `ap_end` back to idle, and no script
errors in the server log. Here: the GUI, the buttons, chat rejection and your own keys.

Write down only what differs on each `Observed:` line (or "as expected").

## Part one — run state, GUI, pausing (Task 5)

### Setup (once)

RCON is already on from the assumption check (`config.ini`, password in
`~/.local/share/claude-autopilot/rcon-password`).

1. **Quit Factorio.**
2. **Install the mod** (symlink, so repo edits are picked up after a restart):
   ```bash
   ln -s "$PWD/mod/claude-autopilot" "$HOME/Library/Application Support/factorio/mods/claude-autopilot"
   ```
3. **Start Factorio → Mods:** enable `Claude Autopilot`; disable `Autopilot assumption-check
   spike` (its keys would still log but do nothing harmful; disabling keeps the run clean) and
   AutoSwitchTechs, canal-excavator, flib. Keep base, space-age, quality, elevated-rails,
   recycler. Confirm and let the game restart.
4. **Host a game:** Multiplayer → Host new game → Freeplay (peaceful is fine).
5. No companion is running for this part: you play its role with `spike/probe.py` from the repo
   root.

### 1. The Autopilot button and frame

Steps: look at the top-left of the screen; click **Autopilot**; click it again.

Expected: an `Autopilot` button at the top left. The first click opens a frame "Claude Autopilot"
on the left with `State: Idle: you are playing.`, an empty text box and a **Take over** button.
The second click hides the frame; a third shows it again with the same contents.

Observed:

### 2. Take over with no objective

Steps: with the text box empty (or only spaces), click **Take over**.

Expected: chat says `Claude Autopilot: type an objective first.`; the game keeps running; the
button still says **Take over**.

Observed:

### 3. Take over pauses the game and flips the button

Steps: type `chop a tree` in the box and click **Take over**. Then run
`python3 spike/probe.py ap_poll '{}'`.

Expected: the game pauses on the spot (biters, belts, the clock all stop; your character can't
move). The state line reads `Take over requested: waiting for the companion.`, the box shows
`chop a tree` and can't be edited, the button reads **Take back**. The probe prints one JSON
line with `"state":"requested"`, `"objective":"chop a tree"`, `"paused":true` and a
`"run_id":"run-<tick>-1"`. Note the run id.

Observed:

### 4. Commands typed in chat are refused

Steps: in chat (`~` or Enter), type `/ap_poll {}`, then `/ap_end {"run_id":"<run id>","reason":"x"}`.

Expected: each prints `{"ok":false,"error":"rcon_only"}` (key order may differ) in chat and
nothing else happens: the game stays paused, the state is still requested. No warning about
achievements (these are mod commands, not `/c`).

Observed:

### 5. Start the run, then take back with W

Steps:
1. `python3 spike/probe.py ap_start '{"run_id":"<run id>"}'`
2. `python3 spike/probe.py ap_poll '{}'`
3. In the game (still paused), press **W** once.
4. `python3 spike/probe.py ap_poll '{}'`

Expected: (1) prints `{"paused":true,"ok":true}`. (2) shows `"state":"running"`, still paused;
the state line reads `Claude is playing (running)...`. (3) the game unpauses at once (the clock
moves again) and the state line reads `Taking back: waiting for the companion to end the run.`
with the button greyed out. (4) shows `"state":"take_back"`, `"paused":false`.

Observed:

### 6. End the run

Steps: `python3 spike/probe.py ap_end '{"run_id":"<run id>","reason":"take_back"}'`, then
`python3 spike/probe.py ap_poll '{}'`.

Expected: `{"ok":true}`; the poll shows `"state":"idle"`, `"paused":false` and no run id. The
frame is back to `Idle`, an editable box and **Take over**.

Observed:

### 7. The Take back button, and the other keys

Steps: Take over again (any objective), `ap_poll` for the run id, `ap_start` it. Click **Take
back** in the frame. `ap_end` it. Repeat with each of: S, A, D, left-click on the ground
(build), right-click on a tree (mine), Space (shoot) instead of the button.

Expected: each one unpauses the game and moves the state to take_back (`ap_poll`), exactly as
W did. While **requested** (before `ap_start`), the keys do nothing: the game stays paused.
Note: a left-click on any GUI may also count as "build"; write down if clicking the Autopilot
button itself while running takes back.

Observed:

## Part two — action runner (Task 6)

The test server already checks `walk_to` and `mine` on a player-less test character
(`companion/tests_ingame/test_ingame_actions.py`): walking ~20 tiles at 0.15 tiles/tick and
pausing on the end tick, `no_path` into a lake, `stuck` about 61 ticks after walking into a wall,
mining a tree at hand speed (+wood, that tree gone), `out_of_reach` changing nothing, `bad_args`
for a missing target, yield / continue / supersede / cancel, a take-back key mid-walk, and
`ap_end` mid-command. The mod drives the **character entity** (`walking_state`, `mining_state`,
`selected`, `update_selected_entity`), not the LuaPlayer. What only you can check: that this
still wins with you attached to that character, and your real keys and mouse.

Setup: as in part one (mod installed and enabled, a hosted Freeplay game, no companion). Stand
on open ground near a few trees, ideally a clump whose crowns overlap. Before each item: Take over
(any objective), `ap_poll` for the run id, `ap_start` it. After each item: `ap_end` it (reason
`x`). **Don't touch W/A/S/D, the mouse buttons or Space during a command unless the item says
so:** they take back.

Commands (from the repo root): `python3 spike/probe.py <command> '<json>'`. To see where you
are and what is around: `ap_observe_self '{}'` and `ap_scan '{"radius":20}'` (trees are listed
with `name` and `position`, nearest first; they have no `unit_number`).

### 8. Walk with you attached

Steps: pick a point ~20 tiles away on open ground from `ap_observe_self` (e.g. x + 20). Then
`ap_act '{"command_id":"w1","kind":"walk_to","args":{"x":<x>,"y":<y>}}'`, and every second or so
`ap_status '{"command_id":"w1"}'` until it isn't `running`. Keep your hands off the keyboard;
move the mouse around freely.

Expected: the game unpauses and your character walks there smoothly at normal walking speed
(about 3 seconds for 20 tiles), in a straight line or along gentle turns, then stops and the game
pauses by itself. The status is `finished` with `report.ticks` about 135 and `report.position`
within 1 tile of the point. Moving the mouse changes nothing. (This is the check that the mod's
per-tick walking state on the character beats the game resetting it from your idle keys.)

Observed:

### 9. W mid-walk takes back

Steps: as item 8 but to a point ~40 tiles away; about a second after `ap_act`, press **W** once.
Then `ap_status '{"command_id":"w1"}'` and `ap_poll '{}'`.

Expected: the character stops at once (it doesn't keep walking east), the game keeps running,
and you have control. The status is `interrupted` with reason `take_back`; the poll shows
`"state":"take_back"`, `"paused":false`.

Observed:

### 10. Mine a tree next to other trees, with the mouse on a different tree

Steps: walk close to a clump of trees (with your own keys before Take over, or with item 8).
`ap_scan '{"radius":8}'`; pick a tree that has another tree within about 1 tile (overlapping
crowns), and note its `name` and `position`. Take over, start, then
`ap_act '{"command_id":"m1","kind":"mine","args":{"x":<x>,"y":<y>,"name":"<name>"}}'`.
While it runs, hover the mouse over the **neighbouring** tree (don't click). Then `ap_status`
and `ap_scan '{"radius":8}'`.

Expected: the mining bar and sound play for about 1 to 2 seconds (hand-mining speed, not
instant) and **the tree you named** falls; its neighbour stays (it is still in the scan, the
named one isn't). The status is `finished` with `report.gained` `{"wood":4}` (2 for dead trees)
and the wood appears in your inventory. If the status is `blocked` / `cannot_select` instead,
write down which tree and whether the mouse was over it: the mod couldn't select exactly that
tree against your cursor.

Observed:

### 11. Mine a tree out of reach

Steps: `ap_scan '{"radius":30}'`, pick a tree more than 12 tiles away and `ap_act` a `mine` on
it as in item 10. Then `ap_status`.

Expected: nothing happens on screen, the game stays paused; the status is `blocked` with reason
`out_of_reach` and `report.ticks` 0.

Observed:

## Part three — end to end, Claude playing (Task 10)

The test server already runs this end to end with the real Claude Code
(`ingame/e2e.py chop`, results in `docs/superpowers/specs/2026-12-08-assumption-check-results.md`,
"End-to-end on the test server"): Take over → the companion starts the run → Claude calls
`observe_self`, `scan`, `walk_to`, `mine` with a `why` each → the tree is gone → `OBJECTIVE
COMPLETE` → the run ends `claude_finished` and the game is back to idle; and a take-back key
mid-walk ends the run `take_back` (`ingame/e2e.py take_back`). There, though, the character has no
player, the buttons are pressed over RCON and nobody watches. What only you can check: your
client, your own buttons and keys, and what it looks like while Claude plays.

### Setup (once)

1. **Quit Factorio.**
2. **The real mod in, the spike mod out.** If part one's link is not there yet:
   ```bash
   ln -s "$PWD/mod/claude-autopilot" "$HOME/Library/Application Support/factorio/mods/claude-autopilot"
   ```
   (from the repo root). Start Factorio → Mods: **on**: `Claude Autopilot`, base, space-age,
   quality, elevated-rails, recycler. **Off**: `Autopilot assumption-check spike`,
   AutoSwitchTechs (it picks research on its own), canal-excavator, flib, and anything else.
   Never enable `autopilot-devtools` here (it is the test server's mod and isn't in your mods
   folder anyway). Confirm and let the game restart.
3. **RCON:** already on from the assumption check (`config.ini`: `local-rcon-socket=127.0.0.1:27015`
   and the password in `~/.local/share/claude-autopilot/rcon-password`; `scripts/setup-mac.sh`
   sets both if not).
4. **Claude login:** the isolated config dir is logged in already (the assumption check used
   it). If not: `CLAUDE_CONFIG_DIR=~/.local/share/claude-autopilot/claude-config claude`, then
   `/login`, `/exit`.

When you are done with all the checklists and want your own mods back: quit Factorio, run
`spike/install.sh --undo` (restores the mod list saved before the assumption check and removes
the spike link), and `rm "$HOME/Library/Application Support/factorio/mods/claude-autopilot"` if
you don't want the autopilot mod either.

### 12. Claude walks to a tree and chops it

Steps:
1. In a terminal: `cd companion && uv run python -m autopilot`. Leave it running; it logs
   `companion polling 127.0.0.1:27015 ...` (and `game unreachable` until the game is up; that's
   fine).
2. Factorio: Multiplayer → Host new game → Freeplay (peaceful is fine). Walk to somewhere a tree
   is within about 30 tiles, if your start has none that close.
3. Open the Autopilot frame, type `Walk to the nearest tree and chop it down`, click **Take
   over**. Keep your hands off W/A/S/D, the mouse buttons and Space until the run ends.

Expected:
- The game pauses on the click. Within a second or two the state line reads `Claude is playing
  (running)...` and the companion logs `run <dir>: Claude Code playing`.
- Nothing moves for a while (Claude thinks while the game is paused: `observe_self`, `scan`,
  notes). On the test server the first action came about 20–40 s after Take over.
- Then the game runs only while your character walks: at normal walking speed, straight or
  along gentle turns, to next to a tree, and pauses again when it arrives. Then it chops that
  tree: the mining bar and sound for about a second (dead trees 0.5 s, others ~1–2 s), the tree
  falls, wood appears in your inventory, and the game pauses again.
- After a last check Claude ends: the companion logs `Claude Code finished` and `run <dir>
  ended: claude_finished`; the game unpauses, the frame is back to `Idle` with **Take over**, and
  you have your character back.
- In `~/.local/share/claude-autopilot/runs/<UTC time>-run-<tick>-1/`: `timeline.jsonl` has a
  `claude_init` entry listing only `mcp__factorio__*` tools, a `tool_call` per tool used (each
  `walk_to` / `mine` with a non-empty `why`), and a `run_end` with `reason: "claude_finished"`
  and `objective_complete: true`; `setup.json`'s `seed` is your map's seed (`/seed` in chat... or
  Map settings), `extra_mods` is absent or empty (if it lists mods, they were still on).

Observed (whether the walk and chop looked like a player's, how long Claude thought before
acting, anything odd on screen):

### 13. W during the walk takes back

Steps: as item 12, but with an objective that walks far, e.g. `Walk 60 tiles east`, from open
ground. As soon as your character starts walking, press **W** once.

Expected: your character stops on the spot (it doesn't keep walking east), the game keeps
running and you have control. Within about a second the companion logs `run <dir> ended:
take_back`; the frame is back to `Idle`. The run's `timeline.jsonl` ends with the `walk_to`
`tool_call` showing `status: "interrupted"`, `reason: "take_back"`, then a `run_end` with
`reason: "take_back"`. Claude's process is gone (the companion killed it; no `claude` left
running for that run).

Observed:

Then stop the companion with Ctrl-C (it logs nothing about a run: none is live).

---

## Results — 2026-12-08, run by Claude through screen control

Run on the player's own Mac client (Factorio 2.1.25, Steam), hosted Freeplay, seed 3989709934
(not public, not Steam, not LAN), mods: built-ins + claude-autopilot only. Claude drove the
game with real mouse clicks and key presses (macOS CoreGraphics events, with the player's
Screen Recording + Accessibility permission for iTerm) and read screenshots, RCON replies and
the run folders. No step was simulated through devtools.

| Item | Result |
|---|---|
| 1. Button and frame | **Pass**, with a note: the `Autopilot` button is hidden under the debug FPS counter (top left) when "show FPS" is on; it works (tooltip, click) and is visible in map view. Frame toggles open/closed/open with the right contents. |
| 2. Take over, no objective | **Pass**: chat `Claude Autopilot: type an objective first.`, still idle, unpaused. |
| 3. Take over pauses | **Pass**: tick frozen at 6718, state line and button flipped, box read-only, `ap_poll` `requested` with `run-6718-1`. |
| 4. Chat refused | **Pass**: `/ap_poll {}` and `/ap_end …` each printed `{"ok":false,"error":"rcon_only"}`; state unchanged; no achievements warning. |
| 5. Start, W takes back | **Pass**: real W → `take_back`, unpaused, button greyed. |
| 6. End the run | **Pass** (ends in idle). The first try was ended by the mod itself after 300 ticks without a poll (`take_back_no_companion`, as designed); `ap_end` itself verified in item 7. |
| 7. Button and other keys | **Pass** for the Take back button, S, A, D, left click, right click, Space: each `running` → `take_back`, unpaused; fast `ap_end` → idle. S while `requested` does nothing. Clicking the Autopilot button while running does **not** take back. |
| 8. Walk, player attached | **Pass**: 19.15 tiles in 131 ticks, within 1 tile, paused on the end tick; mouse moved meanwhile. |
| 9. W mid-walk | **Pass**: `interrupted` / `take_back` after 73 ticks (10.5 tiles), unpaused. |
| 10. Mine with the cursor on a neighbour | **Pass with rocks** (no trees near spawn on this desert seed): mined the named big sand rock (242 ticks, +21 stone) while the mouse pointed at another rock; the named one gone, the other kept. Overlapping trees were covered by the spike and the test server. |
| 11. Mine out of reach | **Pass** (rock 24 tiles away): `blocked` / `out_of_reach`, 0 ticks, nothing changed. |
| 12. Claude plays | **Pass** (objective: nearest big sand rock, no trees nearby): observe_self → scan → notes_write → walk_to → mine (+21 stone) → scan, `OBJECTIVE COMPLETE`, run ended `claude_finished` in 15 s; only `mcp__factorio__*` tools; `setup.json` seed = live seed, `extra_mods: []`. |
| 13. W during Claude's walk | **Pass**: walk_to `interrupted` / `take_back` after 10.2 tiles, run ended `take_back`, Claude's process gone, game idle. |

Findings for the next stage:
- **`ap_scan` is flooded by ore tiles.** It lists the nearest 200 entities; next to an ore patch
  all 200 are resource tiles and trees/rocks further out never appear. Resource tiles must be
  summarised as patches (the design already says so) before Claude plays near ore.
- **The objective box keeps the last objective** after a run; typing a new one appends unless
  the old text is cleared first. Consider clearing or selecting it when a run ends.
- **The Autopilot button can be covered** by the debug FPS counter; a different spot or a
  sprite button would avoid it.
