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

Added with the action runner.
