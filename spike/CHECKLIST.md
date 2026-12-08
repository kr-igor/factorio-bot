# Assumption check — player's checklist

Throwaway checks for the risky assumptions of the Claude autopilot design (Milestone 0). Each
item has exact steps and the expected result. Write down only what differs on the `Observed:`
line (or "as expected"). The answers go into
`docs/superpowers/specs/2026-12-08-assumption-check-results.md`.

All commands are run from the repo root in a terminal while the game is hosted. Every reply is
one line of JSON. `pos` values are tile coordinates; Factorio's y axis points **south**, so
walking north makes `y` smaller. A character walks about 0.15 tiles per tick (about 18 tiles in
120 ticks).

## Setup (once)

1. **Quit Factorio** (it rewrites `config.ini` on exit, so edit it only while the game is closed).
2. **RCON password file:**
   ```bash
   mkdir -p ~/.local/share/claude-autopilot
   ( umask 077; openssl rand -hex 16 > ~/.local/share/claude-autopilot/rcon-password )
   chmod 600 ~/.local/share/claude-autopilot/rcon-password
   cat ~/.local/share/claude-autopilot/rcon-password
   ```
3. **Turn on RCON** in `~/Library/Application Support/factorio/config/config.ini`: in the
   `[other]` section, replace the commented-out `; local-rcon-socket=` and
   `; local-rcon-password=` lines with (use the password printed above):
   ```ini
   local-rcon-socket=127.0.0.1:27015
   local-rcon-password=<password from the file>
   ```
4. **Install the spike mod** (symlink, so edits in the repo are picked up after a restart):
   ```bash
   ln -s "$PWD/spike/autopilot-spike" "$HOME/Library/Application Support/factorio/mods/autopilot-spike"
   ```
   If Factorio does not list the mod, replace the link with a copy:
   `rm "$HOME/Library/Application Support/factorio/mods/autopilot-spike" && cp -R spike/autopilot-spike "$HOME/Library/Application Support/factorio/mods/"`.
5. **Start Factorio → Mods:** enable `Autopilot assumption-check spike`; **disable**
   AutoSwitchTechs, canal-excavator and flib for the test. Keep base, space-age, quality,
   elevated-rails. Confirm and let the game restart.
6. **Host a game:** Multiplayer → Host new game → Freeplay. A peaceful map is fine (Map
   generator → Enemies → Peaceful mode, or no enemy bases). Local RCON only listens while a
   game is hosted, not in single player.
7. **Smoke test:** `python3 spike/probe.py spike_tick` → `{"tick":...,"tick_paused":false,"ok":true}`.
   - `connection refused` → the game isn't hosted, or `config.ini` didn't take (check the
     `[other]` section, restart Factorio).
   - `authentication failed` → the password in `config.ini` differs from the file.
   - A `warning: no end-marker echo` line on stderr means Factorio doesn't echo the empty
     terminator packet the probe sends; the reply is still printed, just after a 10 s wait.
     **Note it under item 1** — the companion's RCON client relies on that echo.

Useful any time: `python3 spike/probe.py spike_where` prints your character's position, reach
distances, nearest trees (with `can_reach`), and your wood / wooden chest counts.
`python3 spike/probe.py spike_stop` stops a running walk/mine and clears the state it set.
Commands can also be typed in chat (`/spike_where`), and the reply is printed in chat.

Before each item, make sure the game is running: `python3 spike/probe.py spike_unpause`.

---

## 1. RCON while paused

Steps:
```bash
python3 spike/probe.py spike_pause
python3 spike/probe.py spike_tick
python3 spike/probe.py spike_tick
python3 spike/probe.py spike_unpause
python3 spike/probe.py spike_tick
```
Expected: `spike_pause` replies `"tick_paused":true`; both `spike_tick` replies arrive promptly
and show the **same** `tick` with `"tick_paused":true`; the game visibly freezes (character
can't move). After `spike_unpause` the tick advances again. No `no end-marker echo` warning on
any of them.

Observed:

## 2. Walking state against the attached player

Take your hands off the keyboard and mouse. Stand somewhere with open ground to the north.

Steps (a) — set once:
```bash
python3 spike/probe.py spike_walk '{"dir":"north","ticks":120}'
# wait 3 seconds
python3 spike/probe.py spike_log
```
Steps (b) — re-asserted every tick:
```bash
python3 spike/probe.py spike_walk_hold '{"dir":"north","ticks":120}'
# wait 3 seconds
python3 spike/probe.py spike_log
```
Steps (c) — re-asserted while you fight it: start holding **D** (move right), then, still
holding D, run
```bash
python3 spike/probe.py spike_walk_hold '{"dir":"north","ticks":120}'
# keep holding D for 3 seconds, then release
python3 spike/probe.py spike_log
```
Optional (d): repeat (a) and (b) with `"on":"character"` added to the JSON (sets the state on
the character entity instead of the player), e.g. `'{"dir":"north","ticks":120,"on":"character"}'`.

Expected:
- (a) The design assumes the game rewrites the walking state from the player's real input every
  tick, so the `pos` entries stop changing after the first tick or two (`walking:false` in
  later entries). If `y` keeps decreasing for all 120 ticks, a one-shot set is enough.
- (b) `y` decreases by about 0.15 per tick for all 120 `pos` entries (≈ 18 tiles north), then
  a `task_end` entry with `reason:"ticks_done"`, and the character stops.
- (c) Record which wins: the character goes north (mod wins), east (key wins), or north-east /
  jitters (mixed). Look at `pos` x and y over the entries. The design only needs the key press
  to be *seen* (item 5) — either outcome here is usable, but note it.

Observed (a):

Observed (b):

Observed (c):

Observed (d, optional):

## 3. Mining state

Find two trees in reach: `python3 spike/probe.py spike_where` → pick two entries in `trees`
with `"can_reach":true` (walk closer if none). Use their `position` values below as
`X1,Y1` and `X2,Y2`. Hands off the keyboard and mouse; don't point the mouse at a tree.

Steps (a) — set once, on tree 1:
```bash
python3 spike/probe.py spike_mine '{"x":X1,"y":Y1,"ticks":120}'
# wait 3 seconds
python3 spike/probe.py spike_log
```
Steps (b) — re-asserted every tick, on tree 2:
```bash
python3 spike/probe.py spike_mine_hold '{"x":X2,"y":Y2,"ticks":120}'
# wait 3 seconds
python3 spike/probe.py spike_log
```
Optional (c): repeat (b) on another tree with `"select":false` (skips
`player.update_selected_entity`, to see whether selection is needed), and with
`"on":"character"`.

The reply to each `spike_mine*` names the `target` it found and `can_reach_entity`. Each `pos`
log entry has `mining`, `mining_progress` (0–1), `selected`, `target_valid` and `wood`.

Expected:
- (a) Same question as walking: the design assumes the state is reset by real input, so
  `mining` turns false / `mining_progress` stops rising after a tick or two and the tree
  survives. If the tree falls, a one-shot set is enough.
- (b) `mining_progress` rises tick after tick, the tree falls (`target_valid:false`) within
  about a second, and `wood` goes up by 4 (normal hand-mining speed — not instant).
- `selected` shows the tree's name while mining.

Observed (a):

Observed (b):

Observed (c, optional):

## 4. Build from cursor enforces reach and consumes the item

You need at least 2 wooden chests in your **main inventory**. Craft them legitimately: chop a
tree or two (item 3 gives wood, or right-click trees by hand), then craft Wooden chest (2 wood
each) from the crafting menu. Check with `spike_where` (`wooden_chest`). If you can't get them
the item can't be tested, but note why — what matters is reach and consumption, not the chest.

Read your position from `python3 spike/probe.py spike_where` (`pos`, call it `X,Y`) and note
`build_distance` (normally 10). Make sure the ground 5 and 30 tiles east of you is free (no
trees, water or buildings). Stand still.

Steps — replace `X+5`, `X+30` and `Y` with numbers (e.g. pos x = 12.3 → 17.3 and 42.3):
```bash
python3 spike/probe.py spike_build '{"item":"wooden-chest","x":X+5,"y":Y}'
python3 spike/probe.py spike_build '{"item":"wooden-chest","x":X+30,"y":Y}'
```
Each reply has: `distance`, `before` / `in_cursor` / `after_build` / `after_clear` counts
(`inventory`, `cursor`, `total`), `transferred` (stack moved from inventory to hand),
`can_place_entity`, `can_build_from_cursor`, `build_call_ok` / `build_error`,
`entity_at_position`, and `consumed` (total chests lost).

Expected:
- 5 tiles: `transferred:true`, `can_build_from_cursor:true`, `entity_at_position:true`, a chest
  appears 5 tiles east, `consumed:1`, `after_clear.cursor:0` (the rest went back to inventory).
- 30 tiles: `can_place_entity:false` and `can_build_from_cursor:false` (out of reach),
  `entity_at_position:false`, `consumed:0`, no chest appears; `build_error` may be set or the
  call may silently do nothing — note which.
- In both, the chests never exceed what you had (`before.total` ≥ `after_clear.total`).

Observed (5 tiles):

Observed (30 tiles):

## 5. Linked custom inputs fire

Steps:
```bash
python3 spike/probe.py spike_log          # clears the log
```
Then in the game, once each, slowly: press **W**, **A**, **S**, **D**; **left-click** on empty
ground with an item in hand (e.g. a wooden chest) to build; **right-click** a tree or rock to
mine; press the **Shoot enemy** key (Space by default; see Settings → Controls). Then:
```bash
python3 spike/probe.py spike_log
```
Then the same while paused — design-relevant, because Take back must work while the game is
paused for Claude's thinking:
```bash
python3 spike/probe.py spike_pause
# press W, then left-click, then right-click in the game
python3 spike/probe.py spike_log
python3 spike/probe.py spike_unpause
```

Expected: the first `spike_log` after the key presses has `kind:"input"` entries with `input`
`spike-move-up`, `spike-move-left`, `spike-move-down`, `spike-move-right`, `spike-build`,
`spike-mine`, `spike-shoot`, each with a `tick` (holding a key may log one entry per press, not
per tick). While paused: entries still appear (all with the same `tick`). If no entry appears
while paused, note that — the mod then needs another way to see Take back during the pause.

Observed (running):

Observed (paused):

## 6. Chat guard

Steps: in the game, open the console (the `` ` `` / `~` key) and type `/spike_chat_guard`. Then:
```bash
python3 spike/probe.py spike_chat_guard
```
Expected: in chat the reply has `"player_index":1` (your index) and
`"player_index_is_nil":false`; via the probe there is no `player_index` field and
`"player_index_is_nil":true`. Typing the command does not disable achievements or ask for
confirmation (it is a mod command, not `/c`) — note if it does.

Observed (chat):

Observed (probe):

## 7. Commands issued while paused do not advance the game

Steps:
```bash
python3 spike/probe.py spike_pause
python3 spike/probe.py spike_log           # clears the log
python3 spike/probe.py spike_walk_hold '{"dir":"north","ticks":60}'
# wait 3 seconds
python3 spike/probe.py spike_log
python3 spike/probe.py spike_tick
python3 spike/probe.py spike_unpause
# wait 3 seconds
python3 spike/probe.py spike_log
```
Expected: the `spike_walk_hold` reply shows `"tick_paused":true`. The first `spike_log` has
only a `task_start` entry (no `pos` entries) and the character hasn't moved; `spike_tick`
shows the same tick as the pause. After `spike_unpause`, the last `spike_log` has 60 `pos`
entries with `y` decreasing, then `task_end`.

Observed:

---

## Clean-up

When done: quit Factorio, then remove the mod link
(`rm "$HOME/Library/Application Support/factorio/mods/autopilot-spike"`) and re-enable your
other mods if you want them back for normal play. Keep the RCON lines in `config.ini`; the
companion uses them.
