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
- Real-time play: the game pauses while Claude thinks (see Pacing).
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
- Target: Factorio 2.0 with Space Age enabled. First milestone plays on Nauvis.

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

- *Pause while Claude thinks, run while commands execute — chosen.* Judged on decisions, not
  reply latency; nothing changes while Claude thinks, so it never acts on stale state.
- *Always running.* Rejected: Claude would look slow and be punished for latency rather than
  judgement.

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
3. The mod records the request; the companion sees it on its next poll, pauses the game,
   and spawns Claude Code with the objective, a system prompt describing the rules and tools,
   and the MCP config. A run directory is created for the timeline and notebook.
4. Claude observes, plans, and issues commands (the turn loop below).
5. The run ends when Claude declares the objective met (the companion verifies it where it can
   — e.g. production rate from production statistics), when Claude gives up, or when the player
   presses **Take back**. On Take back the mod cancels the current command cleanly, returns
   the character to the player, unpauses, and the companion kills Claude Code.
6. The companion writes the final score to the timeline.

### The turn loop (pacing)

- The game is paused (`game.tick_paused`) whenever Claude is thinking.
- Observation tools run while paused and return immediately.
- An action tool call: the companion sends the command, unpauses the game, and blocks the tool
  call until the mod reports the command finished, blocked, interrupted, or timed out. The game
  is paused again before the tool call returns its report.
- A report always says what the command achieved and what changed meanwhile that Claude would
  want to know (attacks, machines out of input, research finished, alerts).
- Interrupts: the character taking damage, the player pressing Take back, a target entity
  disappearing, inventory full, path blocked. Each stops the command and returns.
- A `wait` action lets game time pass (e.g. for research or a buffer to fill) until a condition
  or a time limit.

### Who's in control while Claude plays

The player becomes a spectator whose camera follows the character, so their keys don't fight
Claude's commands. Pressing Take back restores normal control immediately. How exactly this is
done in the 2.0 API is left to the builder (see Open for the builder), but the requirements are:
the character stays in the world with its inventory; player input cannot move it; player-only
actions the action runner needs (e.g. building from the cursor, placing blueprints) still work
honestly.

## Mod: what Claude can see

Structured text (JSON), never screenshots. Starting set:

- **Self:** position, health, inventory, cursor, crafting queue, reach distances, current
  command, research state and queue.
- **Area scan:** entities and resources in a rectangle, compressed (runs of belts summarised,
  resource tiles as patches with amounts). Includes machine status: working, no input, output
  full, no power.
- **Map overview:** charted resource patches, water, cliffs, enemy bases, the extent of the
  built factory.
- **Entity detail:** one entity's recipe, inventories, circuit settings, status.
- **Production stats:** rates per item over a time window, from the force's statistics.
- **Game data:** recipes, machines, items, technologies, planet properties, read from
  prototypes at runtime so Space Age and any other loaded mods are covered without hard-coding.

## Mod: what Claude can do (the action runner)

Every action tool takes a required `why` string, which goes to the timeline.

- `walk_to(position)` — path from the game's pathfinder; driven with the character's walking
  state at walking speed, tick by tick.
- `mine(target, count?)` — resource tiles, trees, rocks, or picking up buildings; uses the
  character's mining state at the real mining speed; requires reach.
- `craft(recipe, count)` — the real hand-crafting queue.
- `place(item, position, direction)` — from the character's inventory, within reach, subject to
  the game's own placement check.
- `place_ghosts(blueprint|entities, position)` — ghosts for construction robots, within the
  range the player could place them (including the map view where the game allows it).
- `insert/take(entity, item, count)` — moving items between the character and an entity, within
  reach.
- `configure(entity, …)` — recipe, filters, circuit conditions, limits, rotate.
- `set_research(technology | queue)`.
- `equip(item, slot)` — armour, guns, ammo and armour equipment, from the inventory, the way a
  player moves them into those slots.
- `shoot(target | position)` — the character's own gun, at its real range, rate of fire and ammo
  use, driven through the character's shooting state; needs a gun and ammo equipped. A long
  form ("keep shooting enemies in range until none remain or ammo runs out") so a fight is one
  command, not one per shot.
- Defences use the ordinary actions: turrets and walls with `place`/`place_ghosts`, ammo with
  `insert`.
- `wait(condition | duration)`.
- `cancel()`.

**The honesty rule.** The action runner may only produce effects a player's input could produce,
at the speed it would produce them. Every action checks reach, inventory and placement the way
the game does for a player. This rule lives in one module of the mod so it can be read and
audited in one place, and it has tests that try to break it (placing out of reach, placing
without the item, mining faster than possible, crafting instantly).

## Companion program

Language: **Python** (builder's call accepted by the designer): first-class MCP SDK, and
OR-Tools / numerical libraries for the layout work.

- RCON client; polls the mod for takeover/takeback requests a few times per second.
- MCP server on localhost exposing the observation and action tools above, plus the planning
  tools and the notebook.
- Spawns `claude -p` with an MCP config pointing at it and with every non-game tool disallowed;
  kills it on Take back.
- **Notebook:** `notes_read` / `notes_write` MCP tools backed by a file in the run directory, so
  Claude can keep its plan, landmarks, and what it has built across a long session without file
  system access.

### Planning tools

Pure functions over the game data and an area scan. They never act on the world. Claude may call
them, ignore them, or ask them to try again with different constraints.

- **Ratio calculator.** Target items and rates → machine counts, belt counts, inputs; respects
  machine speed, modules, productivity, and quality where relevant.
- **Layout generator.** A production block for a given recipe chain and rate, packed as tightly
  as possible within a given area and orientation, with input/output points. Approach is the
  builder's call: parameterised known-good patterns plus a constraint solver for packing is the
  expected starting point.
- **Router.** Belts and pipes between points around obstacles, using underground belts and pipes,
  minimising length and footprint (A* or similar on the tile grid, aware of belt lanes and
  underground limits).
- **Validator.** Given a planned layout: collisions, unconnected belts/pipes, machines that will
  starve or back up, power coverage, inserter reach.

Each returns a plan as a blueprint-like entity list that `place` / `place_ghosts` can consume.

## Timeline and score

- **Timeline:** a JSON Lines file per run. One entry per tool call: wall-clock time, game tick,
  tool, arguments, `why`, result. Plus run start (objective, map seed, settings), Claude's
  notebook snapshots at intervals, and run end. Claude Code's own session transcript is saved
  next to it.
- **Score** at the end of a run:
  - objective reached or not;
  - game time to reach it;
  - footprint: tiles of the bounding area of buildings built for the objective, per unit of
    output rate;
  - raw resources spent on buildings;
  - number of actions and Claude turns.
  The score is for comparing runs, so its exact formula can change; the raw numbers are always
  kept.

## Milestones

1. **Plumbing.** Mod + companion + Claude Code wired up; Take over / Take back; pause loop;
   self-state observation; `walk_to` and `mine`. Claude can walk to a tree and chop it, and the
   timeline shows it.
2. **Hand play.** All hand actions and observations; the honesty rule's tests. Claude can
   reach "automate iron plate smelting with burner drills".
3. **Combat and defence.** `equip`, `shoot`, attack reports, turret ammo; honesty tests for
   combat. Claude can clear a small nest near its base and keep a turret line supplied.
4. **Planning tools.** Calculator, router, validator, then the layout generator. Claude can
   reach "red science at N/min" with a compact build.
5. **Robots and blueprints.** Ghost placement and construction robots.
6. **Scores and comparison.** Score at run end; a simple way to compare two runs.
7. Later: other planets, space platforms and vehicles.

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
  expansion, and pollution reaching enemies. Being attacked interrupts the current command and
  pauses the game, as already described, and Claude decides what to do; the mod never fights on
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
- **Vehicles** (car, tank, trains as transport the player rides) are left for later; nothing in
  defending a base requires them. Trains as part of the factory's logistics are just buildings
  and are allowed.
- **Fidelity beats spectating.** The player stays attached to the character, so the mod can use
  the real player build path (placing from the cursor, blueprints). The player watches, and any
  manual movement or build input counts as Take back. Placing with `create_entity` after
  removing the item and running the placement check is the fallback, used only where no
  player-path API exists, and each such place is listed in the honesty module.

## Open for the builder

- The exact 2.0 API calls for each action, and how to put the player in a spectating state
  while the mod drives the character with player-only actions still available honestly.
- Whether RCON commands are processed while `game.tick_paused` is set, and if not, a
  workaround (e.g. single-step ticks).
- How observation output is compressed to keep Claude's context small.
- The layout generator's algorithm.
- The exact system prompt for Claude.
