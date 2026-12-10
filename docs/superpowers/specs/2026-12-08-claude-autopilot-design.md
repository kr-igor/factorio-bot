# Claude Autopilot for Factorio — Design

Date: 2026-12-08
Status: draft for approval

## Intent

A Factorio 2.0 + Space Age mod with a button that hands the player's character over to
Claude. The player types an objective ("automate red and green science at 60/min"), presses
the button, and Claude plays toward it — under exactly the rules a human player has — until
the objective is met or the player takes control back.

Why it exists:

1. **To see how well Claude actually plays.** This is as much an experiment as a tool. Every
   run must leave a record that lets the player judge Claude's decisions afterwards.
2. **To take the boring, repetitive parts of the game off the player's hands.**
3. **To see how good the resulting factory is** — not only whether the objective was reached,
   but how compact and efficient the build is for that objective.

## Goals

- One-button takeover of the player's own character, and one-button handback at any moment.
- Claude plays under a regular player's constraints: walking speed, reach, inventory,
  hand-crafting time, mining time, placement rules, research, real items for every building.
- Everything a regular player may legitimately do is allowed, including:
  - placing ghosts and blueprints and having construction robots build them, from the map
    view if the player could (and on space platforms, which is the only way to build there);
  - circuit networks, logistics, and any in-game automation;
  - setting and switching machine recipes;
  - choosing research.
- Claude makes every decision on its own once started. No mid-run questions, approvals, or
  player-supplied blueprints.
- Layouts are compact and efficient. Claude has planning tools (ratio calculator, layout
  generator, belt/pipe router, validator) that it may use as it sees fit.
- A timeline of every action with Claude's reasoning for it and the outcome, kept for every run.
- An efficiency score per run, so runs can be compared.

## Non-goals (for the first version)

- Planets other than Nauvis, and space platforms. The command set and tools are designed so
  these can be added later; they are not built now.
- A separate Claude character working alongside the player.
- Real-time play in the sense of Claude racing the clock: game time is what actions take, and
  Claude is judged on decisions (see Pacing; the game itself keeps running between commands).
- Reading the screen or sending mouse/keyboard input.
- A polished timeline viewer. The first version writes a readable log; a viewer can come later.

## Anti-goals (failure even if it "works")

- **Any cheat.** No console commands, no `create_entity` of real buildings from nothing, no
  teleporting, no inventory insertion from nowhere, no instant crafting, no ignoring reach or
  placement rules. A run that reaches the objective by cheating is a failed run, because it
  defeats the reason the project exists.
- **The mod deciding for Claude.** The mod carries out commands; it does not fight, flee,
  pick targets, or "helpfully" finish things. If something happens, it stops and reports.
- **A solver playing instead of Claude.** Planning tools produce candidate layouts on request;
  Claude chooses the goal breakdown, sites, what to build and whether to use a tool's output.
- **Claude escaping the game.** Claude must have no way to touch the save, the mod's code, the
  filesystem or a shell during a run. Its only levers are the game tools.
- **The mod's commands as a back door.** The mod's commands are registered as chat commands, so
  any player could type them. They must refuse anything not coming from RCON.

## Constraints

- **Factorio mods cannot reach the network.** The Lua sandbox has no sockets or process
  spawning, and cannot read files. So an outside program is required, and the only way in is
  RCON. The game must be hosted with RCON enabled (a headless server, or the game client
  started with `--rcon-port`/`--rcon-password` and hosting the save). Plain single-player
  without hosting will not work.
- **RCON is plumbing, not a cheat channel.** The companion program calls only the mod's own
  registered commands. The rule that matters is enforced inside the mod (see the action
  runner): its code may only do what a player's hands could do.
- **Mod code must be deterministic** (Factorio multiplayer requirement). All outside input
  arrives through RCON commands, which the game synchronises, so this holds.
- **Claude Code is the agent.** It runs headless, started by the companion program, with the
  game tools offered through MCP and every other tool (Bash, file read/write, web) disabled.
- Target: Factorio 2.1 (the player's game updated from 2.0 to 2.1.25) with Space Age enabled. First milestone plays on Nauvis.

## Approaches considered

**What drives Claude.**

- *Claude Code, headless, with the game exposed as MCP tools — chosen.* Claude Code already
  handles long sessions (history compaction) and runs on the player's existing plan. The cost is
  less control over exactly what Claude sees each turn.
- *Companion program calls the Claude API directly.* Full control over prompts, model, and
  cost; better for rigorous comparison. Rejected for now: the long-session memory would have to
  be built and tuned by hand, and it is billed per token. The mod and tools are the same in
  both, so switching later is possible without rebuilding them.

**How strictly Claude follows player rules.**

- *Same rules, high-level commands — chosen.* Claude issues commands like "walk to", "mine",
  "craft", "place", "place blueprint"; the mod carries them out over real game time using
  player mechanics. Honest test, and handles tedium well.
- *Free building (skip walking/mining/crafting).* Rejected by the player: not the same rules.
- *Screen and mouse.* Rejected: slow, expensive, and most of Claude's effort goes to reading
  pixels instead of playing.

**Takeover vs companion.** Takeover of the player's own character — chosen.

**Pacing.**

- *Pause while Claude thinks, run while commands execute* — the first choice. Judged on
  decisions, not reply latency; nothing changes while Claude thinks, so it never acts on stale
  state.
- *Always running.* Rejected at first: Claude would look slow and be punished for latency rather
  than judgement.
- **Decision (the player, 2026-12-09): on the player's game the game keeps running between
  commands.** The factory keeps producing while Claude thinks; the character stands still, as a
  player pausing to plan would (every command ends with the character idle; a yielded command is
  not driven, and the mod turns walking and mining off when it yields, since a character with no
  player keeps the last state written: measured on the test server). It is a run option, `pause_while_thinking`, sent by the companion with
  `ap_start`: the companion's default comes from `AUTOPILOT_PAUSE_WHILE_THINKING` (default `0`:
  the game runs); `1` keeps the old pacing, for tests that need nothing to move between calls.
  The mod's own default when the option is left out is to pause. Results are snapshots at the
  `tick` they carry; game events (attacks, destroyed buildings, ...) recorded while Claude thinks
  reach the next tool result, an observation's included (the tools' observations ask for them).

**Who designs layouts.**

- *Claude decides, tools design on request — chosen* (framed by the player as "everything is
  on Claude"). Claude may use the planning tools or lay things out itself.
- *Claude designs, tools only check.* Purest test, but layouts would be worse, and the player
  explicitly wants compact, algorithmically sound layouts.
- *A solver designs the whole factory.* Rejected: nothing left to judge about Claude.

## Architecture

```
 ┌──────────── Factorio (hosted, RCON on) ────────────┐
 │  Mod "claude-autopilot"                            │
 │   • GUI: objective box, Take over / Take back      │
 │   • Observer: state & area reports                 │
 │   • Action runner: long commands, player rules     │
 │   • Pause controller                               │
 │   • Prototype dump (recipes, machines, planets)    │
 └──────────────────────▲─────────────────────────────┘
                        │ RCON (mod's own /commands only)
 ┌──────────────────────┴─────────────────────────────┐
 │  Companion program (Python)                        │
 │   • RCON client; polls for "takeover requested"    │
 │   • MCP server (localhost) exposing game tools     │
 │   • Planning tools: calculator, layout, router,    │
 │     validator                                      │
 │   • Timeline writer, notebook store, scorer        │
 │   • Spawns / kills the Claude Code process         │
 └──────────────────────▲─────────────────────────────┘
                        │ MCP
 ┌──────────────────────┴─────────────────────────────┐
 │  Claude Code (headless, only game tools allowed)   │
 └────────────────────────────────────────────────────┘
```

### The run lifecycle

1. The player starts the companion program, then hosts the save with RCON on.
2. In game, the player types one or more objectives and presses **Take over**.
3. The mod pauses the game on the same tick and records the request; the companion sees it
   on its next poll and spawns Claude Code with the objective, a system prompt describing the rules and tools,
   and the MCP config. A run directory is created for the timeline and notebook, and the run's
   setup is recorded (see Timeline and score).
4. Claude observes, plans, and issues commands (the turn loop below).
5. The run ends when Claude declares the objective met (the companion verifies it where it can
   — e.g. production rate from production statistics), when Claude gives up, or when the player
   presses **Take back**. On Take back the mod cancels the current command cleanly, returns
   the character to the player, unpauses, and the companion kills Claude Code.
6. The companion writes the final score to the timeline.

While a run is live the panel also shows three status lines, display only (nothing Claude
observes or does changes; mod storage only, audit item R): **Goal:** Claude's short-term goal, set
with the `goal` tool (at most 120 characters; kept per game lineage beside the notebook, on the
timeline and in `notes_read`, sent again when a session starts); **Now:** the running command and
its `why` (sent with ap_act), "Last:" once it ended; **Thinking… 42 s** whenever no command runs
and the run waits for Claude (paused or not; the tooltip says which) (the companion counts the real seconds since the last action ended and sends them on
its ap_poll, at most once per 5 s; the mod drops the figure when a command starts or ends). Long
lines are cut with an ellipsis, the whole text in the tooltip.

The window (gui.lua; fixed 380 px wide, docked at the left edge, draggable by its header):

- **Header:** "Claude Autopilot", a coloured status chip — Idle (grey), Starting (yellow: Take over
  requested), Thinking / Thinking 42 s (light blue: no command runs, Claude decides), Playing
  (green: a command runs), Handing back (orange: Take back pressed) — the Take over / Take back
  button and a minimise toggle that collapses the window to the header (per player, in mod
  storage).
- **Goal** in bold, wrapping onto up to two lines (an ellipsis past them); **Now** / **Last** on
  one line in a smaller grey font.
- **Progress row** (only when the objective has a rate the objective check reads): the measured
  rate against the target, e.g. "Green science 3.8 / 10 per s", label and progress bar. The
  companion parses the objective with the objective check's own parser and sends the target once
  per session on its ap_poll (`objective_rate`); the mod reads the force's item production
  statistics for that item (the 1-minute window, hand-crafting included) at most once per 5 game
  seconds. Display only: it is an approximate live figure, not the check's verdict.
- **Objective:** an editable box while idle; one line with an expand toggle while a run is live.
  A window built by an older version is rebuilt at its location on load.

### The turn loop (pacing)

- With `pause_while_thinking` off (the default, see Pacing) the game runs all the time; the
  character moves only while a command drives it. With it on, the game is paused
  (`game.tick_paused`) whenever Claude is thinking.
- Observation tools return immediately and take no game time of their own; each result carries
  the tick it was taken at.
- An action tool call: the companion sends the command (the mod unpauses a paused game), and the
  tool call blocks until the mod reports the command finished, blocked, interrupted, or timed
  out. **The mod ends the command on its tick and clears every state it set, so the character
  stands still from that tick**; with `pause_while_thinking` it also pauses the game on that
  tick (the companion's polling is too slow to do it without extra ticks slipping by).
- A tool call never blocks longer than a fixed real-time cap (a couple of minutes, kept under
  Claude Code's MCP tool timeout, which is also raised). If a command is still running at the
  cap, the mod stops driving it (and pauses the game with `pause_while_thinking`), and the call
  returns "still running" with progress so far;
  Claude then calls `continue` to resume it, or gives a different command. Long `wait`s and the
  objective check work the same way.
- A report always says what the command achieved and what changed meanwhile that Claude would
  want to know (attacks, machines out of input, research finished, alerts).
- Interrupts: the character taking damage, the character dying, a building being attacked,
  the player pressing Take back, a target entity disappearing, inventory full, path blocked.
  Each command declares which interrupts stop it: a fight is not stopped by the first hit, for
  example, but stops when health falls below a threshold Claude chose when giving the command.
  Take back and death always stop every command.
- A `wait` action lets game time pass (e.g. for research or a buffer to fill) until a condition
  or a time limit.

### Who's in control while Claude plays

The player stays attached to their character. That is what the real player paths need:
placing from the cursor, and the character's walking, mining and shooting states all require it.
The player watches through their normal view.

- **The mod re-asserts the character's walking, mining and shooting states every tick** while a
  command runs, because the game rewrites them from the attached player's real input each tick.
- **The player's own input counts as Take back.** The mod listens for the movement, build, mine
  and shoot keys through custom inputs linked to those game controls. Build events can't be used
  for this, because they also fire for the mod's own building.
- Pressing Take back (or any of those keys) cancels the current command cleanly, clears the
  states the mod set, unpauses (when paused), and hands control back.
- Placing with `create_entity` after removing the item and running the placement check is a
  fallback, used only where no player-path API exists; each such place is listed in the honesty
  module.

## Mod: what Claude can see

Structured text (JSON), never screenshots. Starting set:

- **Self:** position, health, armour and equipment, gun and ammo, inventory, cursor, crafting
  queue, reach distances, current command, research state and queue, alive or dead (and where
  the corpse is).
- **Since last report:** a list of events since Claude last looked: attacks on the character or
  buildings, buildings destroyed, deaths, enemy expansion, research finished, alerts (no fuel,
  no ammo, output full, power shortage), robots finished or failed building ghosts.
- **Area scan:** entities and resources in a rectangle, compressed (runs of belts summarised,
  resource tiles as patches with amounts). Includes machine status: working, no input, output
  full, no power.
- **Map overview:** charted resource patches, water, cliffs, enemy bases, the extent of the
  built factory.
- **Entity detail:** one entity's recipe, inventories, fuel, circuit settings, status.
- **Power and pollution:** each electric network's production against demand and its
  accumulators; the pollution cloud and whether it reaches enemy bases.
- **Ghosts and robots:** outstanding ghosts, what is missing to build them, robot counts per
  network.
- **Production stats:** rates per item over a time window, from the force's statistics.
- **Game data:** recipes, machines, items, technologies, planet properties, read from
  prototypes at runtime so Space Age and any other loaded mods are covered without hard-coding.

## Mod: what Claude can do (the action runner)

Every action tool takes a required `why` string, which goes to the timeline.

- `walk_to(position)` — path from the game's pathfinder; driven with the character's walking
  state at walking speed, tick by tick. Path requests are asynchronous and only finish while the
  game runs, so the path is requested as part of the command, with the game running. The path is
  built for units, and the character walks in eight directions, so the mod steers between
  waypoints and detects being stuck (no progress for a short time), then reports it.
- `mine(target, count?)` — resource tiles, trees, rocks, or picking up buildings; uses the
  character's mining state at the real mining speed; requires reach.
- `craft(recipe, count, wait?)` — the real hand-crafting queue: queued and returns (the queue
  works at the character's speed during other actions), or with `wait` until done;
  `craft_cancel(recipe?, count?)` cancels from the queue's tail (tool-gaps spec, gap 1).
- `place(item, position, direction)` — from the character's inventory, within reach, subject to
  the game's own placement check.
- `place_line(item, from, to)` — belts, pipes, poles or walls in a line, the way a player
  drags them, from inventory and within reach as the character walks along it.
- `build_plan(plan)` — places a whole entity list (from a planning tool, or written by Claude) by
  hand: walks within reach of each part, places from inventory in a sensible order, and stops on
  a missing item or a blocked tile, reporting what was built and what is left. It is a sequence
  of ordinary `walk_to` and `place` steps, and it is what makes hand-building a block take one
  command instead of hundreds.
- `place_ghosts(blueprint|entities, position)` — ghosts for construction robots. In 2.0 a player
  in remote view can place ghosts anywhere on the charted map, so that is the rule.
- `insert/take(entity, item, count)` — moving items between the character and an entity, within
  reach.
- `configure(entity, …)` — recipe, filters, circuit conditions, limits, rotate.
- `set_research(technology | queue)`.
- `equip(item, slot)` — armour, guns, ammo and armour equipment, from the inventory, the way a
  player moves them into those slots.
- `shoot(target | position)` — the character's own gun, at its real range, rate of fire and ammo
  use, driven through the character's shooting state; needs a gun and ammo equipped. The "shoot
  enemies" state aims with the game's own targeting, exactly as it does for a player holding the
  fire key, so the mod still picks no targets. A long
  form ("keep shooting enemies in range until none remain or ammo runs out") so a fight is one
  command, not one per shot.
- Defences use the ordinary actions: turrets and walls with `place`/`place_ghosts`, ammo with
  `insert`.
- `wait(condition | duration)`.
- `continue()` — resumes a command that hit the real-time cap.
- `loot_corpse()` — after dying and respawning, walk to the corpse and take its items back, as a
  player would. Respawning itself is the game's own timer.
- `cancel()`.

**The honesty rule.** The action runner may only produce effects a player's input could produce,
at the speed it would produce them. Every action checks reach, inventory and placement the way
the game does for a player. This rule lives in one module of the mod so it can be read and
audited in one place, and it has tests that try to break it (placing out of reach, placing
without the item, mining faster than possible, crafting instantly, shooting beyond range or
without ammo, a player typing the mod's commands in chat).

**Claude sees only what its map shows** (2026-12-08). A player knows the world only through the
chunks its force has charted (the map, including the screen around the character) and its own
buildings. Every observation that reveals world content other than the force's own buildings
(scan, tiles, entity, pollution and its spawners, the pollution_at_spawner event, can_place,
map's ore tiles) keeps only what
stands in chunks the run's force has charted (`force.is_chunk_charted`), and reports what it left
out only as a count of uncharted chunks (tiles also says which chunks: where the map is black,
never what is there); an entity the force can't see gets the same answer as no entity. The
force's own buildings are always visible (area status, power, finished). The rule lives in the
honesty module (`honesty.sight` / `visible` / `charted_area`) and is part of the audit list's
item R. The in-game test server charts nothing by itself (a dedicated server with no connected
player: measured on 2.1.25, chart requests stay pending and the walking character charts
nothing), so tests and end-to-end set-up chart through the dev-only `dev_chart` (~200 tiles
around spawn, as a player's game starts, and a few chunks around the character as it moves).

## Companion program

Language: **Python** (builder's call accepted by the designer): first-class MCP SDK, and
OR-Tools / numerical libraries for the layout work.

- RCON client; polls the mod for takeover/takeback requests a few times per second.
- MCP server on localhost exposing the observation and action tools above, plus the planning
  tools and the notebook.
- Spawns `claude -p` with `--model claude-sonnet-5-5` (the player's decision, 2026-12-10: the
  companion's default model; `AUTOPILOT_CLAUDE_MODEL` names another, empty means the default)
  and kills it on Take back. Claude Code is isolated from everything but the
  game: an empty working directory; its own config directory, so nothing from the player's own
  Claude setup (instructions, hooks, skills, plugins, other MCP servers) loads; a strict MCP
  config with only the companion's server; every built-in tool disabled (including subagents,
  skills, web search, shell and file tools); and an allow-list of the game tools only.
- **Notebook:** `notes_read` / `notes_write` MCP tools backed by a file in the run directory, so
  Claude can keep its plan, landmarks, and what it has built across a long session without file
  system access.

### Planning tools

Pure functions over the game data and an area scan. They never act on the world. Claude may call
them, ignore them, or ask them to try again with different constraints.

- **Ratio calculator.** Target items and rates → machine counts, belt counts, inputs; respects
  machine speed, modules, productivity, and quality where relevant.
- ~~Layout generator~~ — dropped by the player's "no templates" rule (2026-12-08, below): no tool
  hands back a finished block. In its place, **geometry helpers**: footprints, where an inserter
  or drill picks up and drops, pole coverage, a Claude-made plan transformed or tiled K times at an
  offset, and a check that a plan tiles; and a **rate estimate** of a plan Claude wrote. A search
  may only repair or optimise a layout Claude proposed, or answer a question Claude asked.
- **Router.** Belts and pipes between points Claude chooses, around obstacles, using underground belts and pipes
  (pipes underground wherever possible — the player's rule, 2026-12-08),
  minimising length and footprint (A* or similar on the tile grid, aware of belt lanes and
  underground limits).
- **Validator.** Given a planned layout: collisions, unconnected belts/pipes, machines that will
  starve or back up, power coverage, inserter reach. And that a plan tiled twice is still valid (no collisions, belts
  and poles joined across the seam), and that nothing in it needs hand-inserted items.

Each returns a plan as a blueprint-like entity list that `place` / `place_ghosts` can consume.

## Timeline and score

- **Run setup**, recorded at the start of every run: the seed and map settings read from the
  live game by the mod (not trusted from what the player meant to start), game and mod versions,
  Claude model id, Claude Code version, and a hash of the system prompt and tool definitions.
  Two runs are only compared if their setup matches. Claude doesn't play the same way twice, so
  a comparison means several runs per setup.
- **Timeline:** a JSON Lines file per run. One entry per tool call: wall-clock time, game tick,
  tool, arguments, `why`, result. Plus run start (objective and the setup above), Claude's
  notebook snapshots at intervals, and run end. Claude Code's own session transcript is saved
  next to it.
- **Score** at the end of a run:
  - objective reached or not;
  - game time to reach it;
  - footprint: tiles covered by every building Claude placed during the run, per unit of the
    objective's output rate;
  - deaths, and buildings lost to enemies;
  - raw resources spent on buildings;
  - number of actions and Claude turns.
  The score is for comparing runs, so its exact formula can change; the raw numbers are always
  kept.

## Milestones

0. **Check the risky assumptions** in a throwaway mod on a client-hosted game with RCON:
   do RCON commands run while the game is paused; do the walking and mining states the mod sets
   hold against the attached player's input; does building from the cursor enforce reach; do
   custom inputs linked to the movement keys fire; does headless Claude Code really load nothing
   from the player's own setup. The answers may change parts of this design; if they do, the
   design is updated before building on it.
1. **Plumbing.** Mod + companion + Claude Code wired up; Take over / Take back; pause loop;
   self-state observation; `walk_to` and `mine`. Claude can walk to a tree and chop it, and the
   timeline shows it.
2. **Hand play.** All hand actions, including `place_line` and `build_plan`, and observations;
   the honesty rule's tests. Claude can reach "automate iron plate smelting with burner
   drills".
3. **Combat and defence.** `equip`, `shoot`, attack reports, death and corpse recovery,
   turret ammo; honesty tests for combat. Claude can clear a small nest near its base and keep a turret line supplied.
4. **Planning tools.** Calculator, router, validator, then the layout generator; their plans
   are built by hand with `build_plan`. Claude can reach "red science at N/min" with a compact
   build.
5. **Robots and blueprints.** Ghost placement and construction robots.
6. **Scores and comparison.** Score at run end; a simple way to compare two runs.
7. Later: other planets, space platforms and vehicles.

### The ultimate test (set by the player, 2026-12-08)

**From a fresh map, Claude automates green science (logistic science packs) at 10 per second**,
under the same player rules, with no help. This is the acceptance test for the whole project;
each milestone above is a checkpoint towards it.

What 10/s means (Factorio 2.1 base recipes; to be re-checked with the ratio calculator):
- Logistic science pack: 6 s, 1 inserter + 1 transport belt → 1 pack. 60 crafting-seconds per
  second: **80 assembling machine 2** (speed 0.75), or 120 assembling machine 1, or 48 assembling
  machine 3.
- Per pack: 1 inserter (1 electronic circuit + 1 gear + 1 iron plate) and 1 belt (half of
  1 gear + 1 plate → 2 belts) = **5.5 iron plates + 1.5 copper plates**. At 10/s:
  **55 iron/s and 15 copper/s**, i.e. ~176 stone furnaces or ~88 steel furnaces for iron alone,
  ~140 electric mining drills, plus the gear, circuit, inserter and belt assemblers feeding them.
- Power on the order of **30 MW** (steam: ~17 engines, ~9 boilers, coal or solid fuel supply).
- Research on the way: automation, logistics, electronics, steel processing, logistic science
  itself, automation 2 (which needs green science), probably fast inserters and more.
- Hundreds of buildings: the build has to come from the planning tools (ratio calculator, layout
  generator, router, validator) and either `build_plan` by hand or, after Milestone 5, ghosts and
  construction robots. Placing them one tool call each is not realistic.
- A long run: many game hours and a long Claude session. Notes, resume after a context limit,
  and the run cap need to hold up; this is a real test of the companion too.

Rules for this test (set by the player, 2026-12-08):
- **Scalable: the player can copy and paste a cluster of buildings and double the production.**
  The factory is built from self-contained, tileable modules (smelting, circuits, science, ...),
  each with its input and output belts on fixed edges and power poles on its edges so a copy
  placed beside it chains belts and power with no rework. Trunk belts carry what the copies will
  draw, or the module's notes state the limit and the next step. Modules are blueprint-friendly:
  electric machines, and any burner (furnace, boiler) fed fuel by inserters from a belt — nothing
  that needs items inserted by hand. 1/s is one module; 10/s is K copies.
- **No templates: Claude gets tools, calculators and algorithms, but makes the design decisions
  itself.** No canned layouts, no coordinates or placement recipes in the prompt, no blueprint
  strings or template libraries. Game facts (sizes, drop and pickup offsets, reach, rates) and
  general advice ("build in modules", "check the rates") are fine. Claude designs every module.

Measured on 2.1.25 + Space Age (test server, 2026-12-08; details and in-world checks in
`docs/superpowers/plans/2026-12-08-green-science.md`, Task 1), which correct the estimate above:
- 10/s needs, with assembling machine 2: 80 science, 7 inserter, 4 belt, 10 gear, 7 circuit,
  10 cable assemblers (118); 55 iron + 15 copper plates/s = 176 + 48 stone furnaces (or 88 + 24
  steel); 110 + 30 electric drills (0.5 ore/s each) plus ~27 on coal.
- Power ~33-35 MW at full load: **~38 steam engines (0.9 MW) and ~19 boilers (1.8 MW)**, one
  offshore pump per 20 boilers; boilers burn ~8.6 coal/s, furnaces ~5 coal/s.
- Pollution at full load ~3000/min (drill 10/min, boiler 30, stone furnace 2, assembler 2 3).
- **The starting patches cannot supply 10/s for long.** Seed 424242: iron 731 tiles / 395k ore
  (room for ~70 drills, ~35 ore/s; 2 hours at 55/s), copper 404 / 227k; the next iron is ~300
  tiles out (~3-5M), next copper ~390-400 tiles, ~300 tiles from spawners. Seed 98765 (the
  player's): iron 909 / 516k, copper 308 / 223k; next iron ~309 tiles out (648k).
- Electric mining drill is a research in 2.1 (25 red); pipes, offshore pump, boiler and steam
  engine come from the steam-power trigger (craft 50 iron plates); inserters, cable, circuits,
  small poles and labs from the electronics trigger (craft 10 copper plates).
- In the world (test server, 120 game seconds each): inserters move, chest→chest / full moving
  belt→chest / backed-up belt→chest / chest→assembling machine 2, items/s: burner 0.79 / 0.86 /
  0.86 / 0.79, inserter 0.86 / 0.93 / 0.91 / 0.86, long-handed 1.25 / 1.20 / 1.20 / 1.25, fast
  2.50 / 2.81 / 2.73 / 2.50 (hand size 1). A compressed yellow belt carries 15.0 items/s, 7.5 per
  lane. An electric mining drill gives 0.50 ore/s (chest, belt or furnace alike); a stone furnace
  fed from a mixed ore/coal belt by an inserter makes 0.3125 plates/s. One boiler + 2 engines
  under 10 assembling machines 2 deliver 1.55 MW (150 kW + 5 kW drain each) on 0.389 coal/s,
  after a first minute at ~0.45 coal/s filling steam buffers. A lab does one automation unit in
  10.0 s. Underground belts span at most 4 tiles between the pair (distance 5), pipe-to-ground 9
  (distance 10). The prototype facts are frozen in `companion/tests/data/game-2.1.25.json`
  (from `ap_dump`) and asserted by `companion/tests/test_gamedata_snapshot.py`.

Order (changed by the player, 2026-12-08, after Milestone 2): **green science at 10/s, with the
research that needs, comes next; defence comes later.** So Milestone 4's planning tools
(calculator, layout generator, router, validator) are built as part of the green-science
milestone, with "red science at N/min" as its checkpoint on the way. Construction robots
(Milestone 5) are not on the way: in 2.1 they need research beyond green science, so the
build is `build_plan` driven by the planning tools. Then Milestone 3 (combat and defence), then
the perimeter below.

Risk accepted with this order: a ~30 MW base pollutes for many game hours; with the starting area
at 300% the nearest nests are ~450 tiles out, but a pollution cloud that reaches them brings
attacks before Claude has defences. Runs record pollution reach and any attack; a run lost to
biters is a finding, not a bug.

### After that: secure the perimeter (set by the player, 2026-12-08)

The last milestone, after green science at 10/s: **Claude secures the base's whole perimeter
with walls and turrets, with an automated ammo supply** (no hand-filling: ammo made in the
base and delivered to every turret, e.g. a belt or, later, logistic robots), and keeps it
holding against attacks. Judged from the world: a closed wall ring around everything Claude
built, turrets covering it with no gaps, every turret supplied, and the base surviving attacks
over a set game time without losses beyond what repairs restore.


## Decided by the player

- **Runs start from a fresh map from a fixed seed.** Each run records the map exchange string
  (seed and all map settings) so a run can be repeated and two runs compared from the same
  start. The player starts the new game in their client, hosted with RCON on. Using the
  player's own mid-game saves is out of scope for now, so there is no need to tell the
  player's buildings from Claude's beyond the run tagging below.
- **No headless server for now.** Testing is split:
  - automated: the companion, planning tools and scorer, tested in Python against a fake
    game that speaks the same RCON commands; and any mod logic that can run outside the game;
  - by hand: each milestone ends with a short scripted checklist the player runs in their
    client, including the honesty tests (try to place out of reach, without the item, and so on),
    with the expected result written down.
  The test layout should let an automated in-game harness be added later without restructuring,
  if a headless server is set up.

- **Enemies are in scope.** Runs are played on maps with biters, under normal map settings.
  Claude must defend itself and its factory: shooting, armour, turrets, walls, ammo supply.
  The observation side reports attacks on the character and on buildings, enemy bases and
  expansion, and pollution reaching enemies. Being attacked interrupts the current command (the
  game pauses only with `pause_while_thinking`), as already described, and Claude decides what
  to do; an attack while Claude thinks is a game event in the next result; the mod never fights on
  its own. Combat follows the same honesty rule (range, rate of fire, ammo consumed), with its
  own cheat attempts in the honesty checklist. Early milestones may be developed on a peaceful
  map for convenience, but the first finished version plays with enemies.

## Calls made by the designer (player may override)

- **Objective check.** When Claude declares an objective met, the companion checks it where it
  can (rates from production statistics, sustained over a 10-minute game-time window). If the
  check disagrees, Claude is told why and the run continues.
- **What the score counts.** Every building Claude placed during the run, including bootstrap
  power, smelting and burner drills. The mod tags each entity Claude builds (run id, tick), so
  other splits can be computed later from the same data.
- **Runs cut short.** If Claude Code stops for any other reason (usage limit, crash, context
  exhausted), the game stays paused, the character stays under Claude's control, the run is
  marked suspended, and the companion offers to resume the same Claude Code session. Take back
  then Take over with the same objective continues the same run and notebook; a new objective
  starts a new run. An optional per-run budget (turns or wall-clock time) is a setting, off by
  default.
- **Death.** Dying ends the current command and pauses the game; the report says where the
  corpse is. It does not fail the run, but deaths are counted in the score.
- **Vehicles** (car, tank, trains as transport the player rides) are left for later; nothing in
  defending a base requires them. Trains as part of the factory's logistics are just buildings
  and are allowed.
- **Fidelity beats spectating.** The player stays attached to the character, and their own
  input counts as Take back (see "Who's in control while Claude plays").

## Open for the builder

- The exact 2.0 API calls for each action. Notes: 2.0 uses `storage` (not `global`),
  `helpers.table_to_json` / `helpers.write_file`, and replies to RCON with `rcon.print`.
- Workarounds for whatever the assumption check in the first milestone turns up.
- How observation output is compressed to keep Claude's context small.
- The layout generator's algorithm.
- The exact system prompt for Claude.
