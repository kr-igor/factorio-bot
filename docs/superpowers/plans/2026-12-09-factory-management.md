# Factory Management Implementation Plan

> **For agentic workers:** Execute task by task, one fresh subagent per task, sequentially (never in parallel in one tree); each task commits before the next is dispatched. The controller verifies (git log, normal suite, in-game suite) and reports after each task.

**Goal:** Give the Claude player generic factory-management skills, so one agent can keep a large factory running: the 10/s green science now, and many planets and space platforms later. In the player's words: "the more generic 'skills' we have for claude to help managing the factory the better. With many planets and platforms in the late game I don't think it's possible to keep up with everything only by agent. We need monitoring and alerting system at scale."

Concretely:

- **Batch service:** one call refuels, fills or empties many buildings on a walked route.
- **Status digest:** a small block on results that says what broke since Claude last looked.
- **Alerts Claude defines:** the mod evaluates them cheaply at scale, and `wait` can stop on them.
- **Plan vs actual:** a stored plan's estimated rates against what its machines really make, naming the first starved stage.
- **Multi-surface readiness:** every observation, rule and digest is keyed by surface.

**Spec:** `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md` (the honesty rule, "Claude sees only what its map shows", "The ultimate test" with the player's rules *Scalable* and *No templates*, the turn loop and its pacing).
**Builds on:** `docs/superpowers/plans/2026-12-08-green-science.md` (Tasks 1-13 done; Checkpoints A and B done), `docs/superpowers/specs/2026-12-08-green-science-results.md`.

## The player's rules (every task, every reviewer)

All the rules of the green-science plan still hold (pipes underground, nothing the character didn't make or carry, the audit marker on every world-changing line, Claude sees only what its map shows, Scalable, No templates, subagents never touch the player's client, real Claude runs only where a task says so). For this plan they mean:

> - **The honesty rule.** Claude sees and does only what a player could.
>   - Monitoring reads only what a player could see: the force's own buildings (always visible, as in alt-mode, the power and production windows), charted land (`honesty.sight`), the game's own alerts (`player.get_alerts`), and the force's production statistics. A player could build the same watches in game with circuit conditions and programmable speakers; these rules are that, without the copper.
>   - Batch actions take the game's real time for every step, exactly like `mine_area` and `pickup_many`: walking at walking speed along the game's path, the reach check per building at the moment of the transfer, and the same per-item rules as `insert` / `take` (`honesty.insert_into` / `take_from`, the stack-size cap, conservation).
>   - Every world-changing line is on the audit list in `honesty.lua`. The new mod code either writes nothing itself (a composition of audited steps) or only reads, and says so in a new audit item.
> - **No templates.** Tools compute, monitor, report and carry out what Claude specifies. They never design layouts, choose fixes or act on their own initiative.
>   - No background refuelling, no auto-restock, no "fix" suggestions. Claude may ask for a service round over a set of buildings; each round is a call it makes.
>   - The mod creates no alert rule by itself. The events that exist today (research finished, destroyed, attacked, power_low, pollution_at_spawner, the game's alerts) stay as they are.
>   - Reports name what is wrong ("stage iron-gear-wheel at 41% of its estimate, 6 of 10 machines no_ingredients, lacking iron-plate"); never what to build.
> - **Pause-free observation.** Reading costs no game time, as today. The digest, alert lists and plan-vs-actual are read while paused. History they need (rates over a window) is sampled by the mod while the game runs anyway during Claude's actions; nothing unpauses the game to observe.
> - **Scale.** Designs work with many surfaces (planets, platforms) and thousands of entities.
>   - The mod's per-tick work has a fixed budget (entities visited per tick), measured with the game's profiler.
>   - Every result has a size bound below the companion's 12 KB trim (`RESULT_LIMIT`), with counts of what was cut.

## Global Constraints

Everything in the previous plans' Global Constraints still holds: 2.1 APIs, `storage`, RCON-only commands, `why` on every action, the mod pauses on every command end, Lua 5.2 via `lupa.lua52`, the honesty module as the one audit point, devtools-only test hooks, measured numbers only. In addition:

- **The mod watches, the companion explains.**
  - The mod keeps the registry, sweeps statuses, evaluates rules and samples counters, because only it can do that every few ticks without RCON round-trips.
  - The companion turns stored plans and samples into explanations (plan vs actual, stage order) in pure Python (`planning/`), with unit tests on hand-written cases.
- **Alert rules live in the mod's `storage`.** They are saved with the game, so they belong to the game's lineage: a fresh map starts with none, a checkpoint save carries them, and two lineages never see each other's rules (the same scope as stored plans and notes). The companion keeps no second copy; the timeline records every `alert_set` call.
- **No caps on how much Claude may monitor; a fixed budget per tick instead** (the player, 2026-12-09:
  "no need to limit rules. Huge bases may require a lot of rules to manage"):
  - **No cap** on rules, rules' entities, watches or registered entities.
  - The mod spends a fixed amount of work per tick: entities swept, rule entities evaluated and
    watch samples, constants in one place. Everything is visited round-robin, so a bigger base
    means a longer cycle per rule or watch, never a slower tick.
  - Each rule and watch reports its current cycle length (`checked_every_s`), so Claude sees
    how fresh it is. `for_s` hysteresis is measured in game time against those checks.
  - The perf tests (Tasks 4 and 6) measure the per-tick budget at 5 000 and 50 000 entities and
    1 000 rules, and set the budget so the tick cost stays within the target.
  - **Results stay bounded:** a `service` call takes at most 500 targets (a result-size bound,
    not a monitoring limit; Claude makes more calls). The fired-alert log is a ring of the last
    200. The digest is at most 1 500 bytes. Every result is under `RESULT_LIMIT`, and long lists
    are paged.
  - **Where later tasks still name a cap** (e.g. "capped at 50 000", "100 rules", "at most 50
    watches"), read it as the perf-test size, not a limit.

  Over a cap is `bad_args` with the cap named, never a silent cut. Lists in reports are capped with `*_total` counts.
- **Surface is an argument, not an assumption.** Every new command, rule and digest section takes or carries a surface name. The default is the character's surface. Code paths that hard-code `character.surface` or `"nauvis"` in the new code are review findings.
- **No change to a live run.** New tools change the run setup's tool-definition hash. They land between runs, never into a run in progress. Comparisons are made only between runs whose setups match, plus the before/after runs this plan schedules (Task 12).
- **Test servers only.** In-game tests use `ingame/harness.py` on RCON 27016. Never RCON 27015, never `~/Library/Application Support/factorio`: a real run is live on the player's game.

## Review Focus

- **Honesty:**
  - `service` never transfers out of reach, never more than one transfer per game tick, never faster than walking. Test this with `dev_track` positions.
  - Its sums of character plus buildings are equal before and after.
  - Rules and digests read only the force's own buildings, its statistics, charted land and the game's alerts. An enemy entity or an uncharted chunk never shows up through a rule (sight rule).
- **No templates:** grep the diff for anything that chooses for Claude:
  - default rules created without a call;
  - a result that recommends a build or a fix;
  - auto-generated service rounds;
  - placement recipes in descriptions (the regex test plus a read).
- **Pause-free:** no new observation unpauses the game; `ap_digest` and `ap_alert_list` work with `game.tick_paused = true` (Lua tests assert the tick doesn't move).
- **Scale:**
  - per-tick work bounded by constants;
  - no `find_entities_filtered` over a whole surface on a tick path (only at registry rebuild, which is rare and logged);
  - results under their caps with a 5 000-entity fake world.
- **Determinism:** the mod's sweep order and rule evaluation depend only on game state (unit numbers, ticks), never on `pairs` order over tables keyed by objects.

---

## Evidence (what real runs showed)

From `docs/superpowers/specs/2026-12-08-green-science-results.md` and the hand-play results:

- **Hand feeding and collecting dominate calls.**
  - Checkpoint A run 2: 446 calls, of which `insert` 155 and `take` 100 (57%).
  - In the bootstrap, `insert` and `take` are 50-75% of calls: one call per burner drill, boiler or furnace to refuel it, one per furnace or chest to collect plates.
- **Status checks cost calls.** `power`, `area_status`, `production` and `entity` are called to find out whether something broke, mostly to learn that nothing did.
- **Decay goes unnoticed.**
  - The 2-module copy passed its 2.0/s check, then fell to 1.33/s as the extended smelter's ore flowed on and module A's last furnaces starved.
  - Nothing told Claude, although Claude had flagged the cause in its own notes.
  - Its stored plans had `plan_rates` estimates (not stored with the plan) that could have been compared with reality.
- **Waiting is coarse.** `wait` takes ticks or one condition (`research_done`, `item_count`, `entity_output`, `entity_status`). There is no "until power is satisfied", "until any of these goes wrong", or "until this chest group holds N".
- **Single surface everywhere.**
  - `events.lua` checks power and spawners on `character.surface` only.
  - Every observation's `observer()` takes the character's surface.
  - `observe.setup` names `nauvis`.

## Architecture

```
 Mod (claude-autopilot)                                   Companion (Python)
 ┌──────────────────────────────────────────────┐        ┌──────────────────────────────────┐
 │ monitor.lua                                   │        │ tools.py                          │
 │  registry: the force's watchable entities,    │  RCON  │  service, digest, alert_*,        │
 │    per surface, kept by build/destroy events  │◄──────►│  plan_actual, wait until {...},   │
 │  sweeper: K entities per tick -> status       │        │  surface arg on observations      │
 │    aggregates, idle_since, fuel left          │        │  digest attached to results       │
 │  rules: Claude's alerts, round-robin, each    │        │ planning/actual.py (pure)         │
 │    at its own period; fired log; events       │        │  plan vs actual by stage,         │
 │  watches: products_finished samples per       │        │  first starved stage              │
 │    group (ring), for rates without a pause    │        │ planning/plans.py                 │
 │  digest: deltas since a sequence number       │        │  estimate stored with the plan    │
 │ actions/service.lua                           │        └──────────────────────────────────┘
 │  walk.lua steps + transfer's insert / take,   │
 │  stance by stance, one transfer per tick      │
 └──────────────────────────────────────────────┘
```

- **Registry.**
  - `monitor.lua` keeps `storage.monitor.entities[surface_index][unit_number] = {entity, kind, since...}` for the force's own crafting machines, furnaces, mining drills, labs, boilers, generators, reactors, rocket silos, containers named by a rule, and one pole per electric network.
  - It is maintained by `on_built_entity`, `on_robot_built_entity`, `on_space_platform_built_entity`, `script_raised_built`, `script_raised_revive`, `on_entity_cloned`, and `script.register_on_object_destroyed` / `on_object_destroyed`.
  - It is rebuilt from `find_entities_filtered{force}` per surface only on `on_init`, `on_configuration_changed`, `ap_start`, and when a consistency check finds a hole. Each rebuild is logged as a monitor event.
- **Sweeper.**
  - Each tick while a run is running, it visits the next `SWEEP_PER_TICK` registered entities (default 200, measured in Task 3) in unit-number order.
  - It updates per-surface aggregates: status counts by name, `idle_since` per entity, and burner fuel left in seconds (fuel inventory energy divided by max energy usage).
  - At 5 000 entities a full pass takes 25 ticks.
  - The game runs only during actions, so the sweep costs no thinking time. Reads while paused see the last pass, stamped `as_of_tick`.
- **Rules.**
  - Each rule has a period (min 60 ticks, default 300).
  - Due rules are evaluated round-robin, at most `RULES_PER_TICK` per tick. Rules over an entity set evaluate in slices of at most `RULE_SLICE` entities per tick.
  - A rule fires after its condition holds `for_s`, and re-arms after it has cleared for `for_s`.
  - A firing pushes `alert_fired` into the event buffer and the fired log; clearing pushes `alert_cleared`.
- **Digest.** `ap_digest {since}` returns what changed since sequence number `since`, per surface, under 1 500 bytes. The companion attaches it to results after any call that advanced game time.
- **Watches.**
  - A watch is a named group of machines (resolved from a stored plan, a list or an area).
  - The mod samples their `products_finished` every `WATCH_SAMPLE_TICKS` (600) into a ring of 31 samples, so a 5-minute rate is readable while paused.
  - Plan-vs-actual and `plan_rate` alerts read them.

### Multi-surface readiness

Planet and platform play is out of scope. The design must not preclude it:

- **Surface keys everywhere.** Registry, aggregates, rules, watches and digest sections are keyed by surface index and report surface names. Statistics come from `force.get_item_production_statistics(surface)` per surface, as `ap_production` already does.
- **Observations take `surface`.** `area_status`, `power`, `production`, `finished`, `scan`, `entity` (by unit number), the digest and the rules take `surface?`. Actions stay on the character's surface: a player's hands reach only where the character stands, so `service` refuses targets on another surface.
- **What Space Age adds later, and what to keep room for:**
  - *Space platforms:* each is its own surface with a hub (a container-like inventory), thrusters (fuel and oxidizer fluids), asteroid collectors and crushers, and a schedule. Building there is by ghosts only. Rules need: hub item below N (an `item_below` on the hub entity), platform state (waiting at a planet, in transit, paused), thruster fluid low, platform health and asteroid damage (a `destroyed` or `attacked` rule over the platform surface). Room kept: rule targets are entities by unit number on any surface; a `platform_state` rule kind can be added without changing the scheduler.
  - *Other planets:*
    - Vulcanus (lava, foundries), Fulgora (scrap, lightning, recycling) and Gleba each have their own power networks, stats and alerts per surface.
    - Gleba adds spoilage: a `spoil` rule (items in these inventories older than freshness F).
    - Aquilo adds heating: a `frozen` status is a status like any other.
    - Room kept: item keys carry quality (`name` plus optional `quality`), fluids are first-class in rate rules, statuses are read by name from `defines.entity_status` (not a fixed list).
  - *Quality:* production statistics and inventories split by quality. Item rules take `quality?` (default: any).
  - *Logistic networks and robots:* per-surface networks. A later `network` rule kind (robots idle, charging, missing items) fits the same scheduler.
  - *Cross-surface logistics:* rocket launches and cargo pods. Later rule kinds `rocket_ready` and `requests_unfulfilled` fit the same scheduler.
- **The character's surface is not the only one watched.** Rules on other surfaces keep evaluating while the character is elsewhere, as a player sees alerts from every surface.

---

## File Structure (new and changed)

```
mod/claude-autopilot/scripts/
  monitor.lua                registry, sweeper, aggregates, digest, rules, watches (reads only)
  actions/service.lua        batch insert / take on a walked route (walk + transfer steps)
  actions/wait.lua           + until {alert}, {power_satisfied}, {rule}
  events.lua                 power and spawner checks over every surface of the force;
                             alert_fired / alert_cleared events
  honesty.lua                audit items 20 (service) and 21 (monitor); item 12 and R updated
  observe.lua                surface argument; ap_surfaces
control.lua                  ap_digest, ap_alert_*, ap_watch_*, ap_surfaces, ap_units_at;
                             surface arg on observations; service registered
mod/autopilot-devtools/control.lua
                             + dev_surface (a second surface for tests), dev_spawn_many (perf
                               rigs), dev_starve (remove items from a belt run / chest, set-up only)
companion/src/autopilot/
  tools.py                   service, digest, alert_set / alert_list / alert_delete, watch_set /
                             watch_delete, plan_actual, surfaces; surface on observations; wait until
  game.py                    digest fetch and attach; new commands
  planning/actual.py         plan vs actual by stage (pure)
  planning/plans.py          estimate stored with a plan
  prompts/system.md          the new tools as facts
  config.py                  digest_full_every, digest_bytes
companion/tests/             test_tools.py, test_planning_actual.py, test_prompt_no_templates.py,
                             fake_game.py (+ the new commands), test_call_report.py
companion/tests_ingame/      test_ingame_service.py, test_ingame_monitor.py,
                             test_ingame_alerts.py, test_ingame_plan_actual.py,
                             test_ingame_surfaces.py, test_ingame_monitor_perf.py
tests_lua/                   test_service.py, test_monitor.py, test_wait.py, test_honesty_suite.py
ingame/call_report.py        calls by kind per run; service-able sequences; status calls
ingame/e2e.py, scenarios.py  + scenarios `service` and `decay` (fake Claude), call summaries
docs/superpowers/specs/2026-12-09-factory-management-results.md
```

## Protocol additions

| Kind / command | Args | Ends with / reply |
|---|---|---|
| `service` (action) | `targets: [unit_number] \| {area: {x1,y1,x2,y2}, names?, types?}`, `insert?: {item: count \| "fill" \| {upto: n}}`, `take?: {items: [item] \| "all", inventory?}`, `keep?: {item: n}`, `on_short?: "stop" \| "skip"` (default `skip`), `order?: "route" \| "given"` | finished / blocked / interrupted / yielded. Report: `served`, `skipped` (reason per target), `moved_in` / `moved_out` totals, `per_target` (capped 60, compact), `remaining`, `walked`, `stances`, `stopped?` (`inventory_full`, `out_of_item`, `take_back`, ...). |
| `ap_digest` (command) | `{since?: seq, full?: bool, surface?}` | `{seq, as_of_tick, surfaces: {name: {power, idle, fuel_low, ...}}, research, alerts_fired, game_alerts, cut?}`, under 1 500 bytes. Read-only. |
| `ap_alert_set` / `_list` / `_delete` | rule spec (below) / `{fired?: bool}` / `{id}` | rule id, its estimated cost (entities per evaluation); list of rules with state (`armed`, `firing since`, `last value`); the fired log |
| `ap_watch_set` / `_delete` / `_read` | `{name, unit_numbers \| area + filter, surface?}` / `{name}` / `{name, window_s}` | per machine: `products_finished` delta over the window, `status`, `idle_s`; per recipe sums; `window_ticks` actually covered |
| `ap_units_at` (command) | `{surface?, entries: [{name, x, y, direction?}]}` (≤ 500) | the force's own entity standing exactly there per entry: `unit_number` or null (read-only; what `skip_built` already checks) |
| `ap_surfaces` (command) | `{}` | surfaces where the force has buildings or the character stands: name, index, kind (`planet` / `platform` / `other`), registered entity count, charted chunks count |
| `wait` (changed) | `until`: + `{alert: id \| "any"}`, `{power_satisfied: {min?: 0.99, network?: pole_unit}}`, `{rule: <inline rule spec>}` | as before; `max_ticks` stays required in effect (default the cap) |
| observations (changed) | + `surface?` on `area_status`, `power`, `production`, `finished`, `scan`, `entity` | as before, with `surface` echoed |

**Rule spec** (`alert_set`): `{name, kind, surface?, period_s?, for_s?, ...kind fields}`. Kinds:

| Kind | Fields | Fires when |
|---|---|---|
| `item_below` | `item, quality?, below, targets` (unit numbers or area + filter: chests, a hub, any inventory) | the sum of `item` in the targets' inventories < `below` |
| `item_above` | same, `above` | sum > `above` (an output chest filling up) |
| `machines_idle` | `targets` or `watch`, `statuses?` (default: every non-working status), `min_count?` or `min_fraction?`, `idle_s` | at least that many machines have been in such a status for `idle_s` |
| `fuel_low` | `targets`, `below_s` | at least one burner has less than `below_s` seconds of fuel at full use |
| `rate_below` | `item` or `fluid`, `per_s`, `window` (`1m` / `5m` / `10m` / `1h`), `side` (`produced` / `consumed`) | the force's statistics on that surface over the window < `per_s` |
| `power_below` | `satisfaction` (default 0.99), `network?` (a pole's unit number; default any network on the surface) | consumption satisfaction < threshold for `for_s` |
| `plan_rate` | `watch` (made from a stored plan by `plan_actual` or `watch_set`), `fraction` (default 0.9) | the watch's 5-minute rate < fraction × the plan's stored estimate (Task 9) |
| `destroyed` | `targets?` (default all the force's buildings on the surface) | an entity of the force was destroyed |
| `attacked` | `targets?` | an enemy force damaged one (the existing event, as a rule so `wait` can stop on it) |
| `research_idle` | | nothing is being researched and the queue is empty |
| `game_alert` | `types?` (`defines.alert_type` names) | the run's player has such an alert (none on the test server: no player) |

---

### Task 1: Baseline: how calls are spent today

The measurement comes first so every later task can show its effect against numbers, not impressions.

**Files:**
- create `ingame/call_report.py` and `companion/tests/test_call_report.py`;
- create `docs/superpowers/specs/2026-12-09-factory-management-results.md`.

**What it does:**
- `call_report.py <run_dir>...` reads a run's `timeline.jsonl` and prints, per run and per checkpoint (between `checkpoint` entries):
  - calls by tool;
  - the share of `insert` / `take`;
  - **status calls** (`power`, `area_status`, `production`, `entity`, `finished`, `observe_self` used without a following action on the result);
  - **service-able sequences:** maximal runs of `insert` / `take` / `walk_to` calls with no other action between. Each run would be one `service` call, so the run's length minus one is the estimated saving.
  - With `--json` it prints the same as data for e2e summaries.
- Read-only over files; it never contacts a game.

**Tests:** hand-written timelines in `test_call_report.py`: an empty run; a run with two service-able sequences split by a `craft`; checkpoint splitting; a result without `tool`.

**Done when:** the report, run on the three real runs of Checkpoints A and B (`20261209T092050Z-run-605-0`, `20261209T095713Z-run-186300-0`, `20261209T102802Z-run-327163-0`, in the test server's runs dir), is recorded as the baseline table in the new results doc, and the script and tests are committed.

---

### Task 2: `service`: batch insert and take on a walked route

**Files:**
- create `mod/claude-autopilot/scripts/actions/service.lua`;
- modify `control.lua` (register), `honesty.lua` (audit item 20), `companion/src/autopilot/tools.py` (`service`, argument checks, report trimming), `companion/tests/fake_game.py`;
- tests: `tests_lua/test_service.py`, `tests_lua/test_honesty_suite.py`, `companion/tests/test_tools.py`, `companion/tests_ingame/test_ingame_service.py`.

**What it does:**
- **Targets:** a list of unit numbers (≤ 500, no repeats), or an area (≤ 256 per side) plus `names` / `types` filters, resolved once at start to the force's own buildings with an inventory on the character's surface.
  - All are checked first (`bad_args` naming the first bad entry; nothing changes).
  - A target on another surface is `bad_args` ("you are on nauvis; that building is on <surface>").
- **What to move:**
  - `insert {item: n}` moves exactly n into each target.
  - `"fill"` moves up to the slot's stack cap (`honesty.insert_into`'s cap).
  - `{upto: n}` tops up to n of that item in the building (fuel rounds: "every furnace to 10 coal").
  - `take {items | "all", inventory?}` uses take's own inventory rules.
  - `keep {item: n}` never lets the character's own count fall below n (reserve for crafting).
- **Route:**
  - The mod groups targets into **stances**: a target joins the current stance when the stance point is within reach of its box (`honesty.reach_entity`).
  - Stance points are chosen nearest-first from the character, greedy, re-chosen after each stance.
  - `order: "given"` keeps Claude's order, with one stance per target.
  - This is pathing, as `build_plan`'s stances are; it chooses no building and no item.
- **Steps, per stance:**
  - walk.lua's steps until the stance is reached (item 1);
  - then for each target in it, one transfer per game tick through transfer.lua's own `insert.start` / `take.start` (item 8). That includes the reach check at that tick, the per-item rules, the stack cap and the `blocked` / `short` semantics.
  - A target's transfers for several items happen on consecutive ticks.
- **Stop rules:**
  - `out_of_item` (the character holds none of an insert item, or only `keep`): `stop` ends the command (blocked if nothing moved, else finished with `stopped`); `skip` goes on with the other items.
  - `inventory_full` on take stops the command.
  - An unreachable stance (`no_path`, `stuck`) skips its targets with reason `unreachable` and goes on.
  - A target gone meanwhile is `gone`.
  - Interrupts: `damaged`, `take_back`, `died`, `run_ended`, `cancelled`.
  - Yields at the real-time cap and continues like every long action.
- **Report:**
  - totals moved in and out per item;
  - `served` / `skipped` counts;
  - `per_target` compact entries `[unit_number, name, {item: ±n}, reason?]` (capped 60, `per_target_total`);
  - `remaining` (unit numbers not reached);
  - `walked` (tiles), `stances`, `ticks`.
- **Honesty:** service.lua writes nothing itself. Audit item 20 reads: "service writes nothing itself: walk.lua's steps (item 1), then transfer.lua's insert / take start for one target per game tick (item 8, with its reach check at that tick); its stance grouping only reads (reach_entity)".

**Tests:**
- **Lua (fake world):**
  - stance grouping (10 furnaces in a column, 2 stances);
  - `upto` arithmetic;
  - `keep` respected;
  - `on_short` stop vs skip;
  - `gone` target;
  - one transfer per tick (ticks ≥ number of transfers);
  - a refused target leaves the others served;
  - conservation (character plus buildings sums equal).
- **Honesty suite (new cheats):**
  - service of a building 40 tiles away without walking (it walks; `dev_track` shows the character within reach at every transfer tick);
  - more transfers than ticks;
  - another force's chest;
  - a target on another surface;
  - `ap_act service` typed in chat (`rcon_only`).
- **In-game (test server):**
  - 20 burner drills and 10 stone furnaces spread over 60 tiles, set up with devtools.
  - One `service {targets: area, insert: {coal: {upto: 5}}}` fuels all 30.
  - Game ticks ≥ the walking time of the route at running speed.
  - The inventory difference equals the coal inserted.
  - A second call `take {items: ["iron-plate"]}` over the furnaces collects their output.
  - Interrupted once by `dev_press_input`: what moved stays moved, `remaining` lists the rest.

**Done when:** the suites pass, the in-game test passes on the test server, audit item 20 is in place, and `service` is listed in `ACTION_TOOLS` with a factual description.

---

### Task 3: Surfaces as an argument

**Files:**
- modify `control.lua` (`observer(args)` takes `surface`), `observe.lua` (`ap_surfaces`; `setup` no longer assumes `nauvis` for anything but the map settings it records), `events.lua` (power and spawner checks over every surface where the force has a pole or a spawner is charted), `tools.py` (`surface?` on `area_status`, `power`, `production`, `finished`, `scan`, `entity`; tool `surfaces`), `fake_game.py`;
- modify `mod/autopilot-devtools/control.lua` (`dev_surface {name}`: a second surface with a few of the test force's buildings, set-up only);
- tests: `tests_lua/test_observe.py`, `test_events.py`, `companion/tests/test_tools.py`, `companion/tests_ingame/test_ingame_surfaces.py`.

**What it does:**
- `surface` is a surface name. Unknown → `bad_args`.
- **On another surface,** the sight rule is that surface's own (`honesty.sight(force, surface)`): own buildings are always visible; anything else only in that surface's charted chunks.
- **`scan` on another surface** is centred on a given `x, y` (required there, since the character isn't on it), radius capped as today.
- **`ap_surfaces`** lists only surfaces where the force has a building or the character stands, so no unvisited planet is revealed.
- **The `power_low` event** carries `surface`.
- Every result echoes `surface`.

**Tests:**
- Lua: `observer` with and without `surface`; an unknown surface; sight per surface (an uncharted chunk on the second surface hidden).
- In-game: `dev_surface` with an assembler and a pole there; `area_status {surface}` shows it; `power {surface}` shows its network; `power_low` fires on the second surface while the character stands on nauvis; `scan` there without `x, y` is `bad_args`.

**Done when:** all observations take `surface`, the existing tests still pass unchanged (default = the character's surface), and the new tests pass.

---

### Task 4: The monitor: registry and sweeper

**Files:**
- create `mod/claude-autopilot/scripts/monitor.lua`;
- modify `control.lua` (events wired; `on_tick` calls `monitor.on_tick`), `honesty.lua` (audit item 21; item R names monitor.lua);
- modify `mod/autopilot-devtools/control.lua` (`dev_spawn_many {name, count, area}` for perf rigs, set-up only);
- tests: `tests_lua/test_monitor.py`, `companion/tests_ingame/test_ingame_monitor.py`, `companion/tests_ingame/test_ingame_monitor_perf.py`.

**What it does:**
- **Registry,** as in Architecture: kinds `machine` (assembling machine, furnace, mining drill, lab, rocket silo), `power` (boiler, generator, reactor, solar, accumulator), `burner` (any entity with a burner fuel inventory, in addition to its kind), `pole` (one per network, refreshed by the sweep).
  - Keyed by surface index and unit number, holding the LuaEntity.
  - Built at `on_init` / `on_configuration_changed` / `ap_start`, kept by build and destroy events (list in Architecture).
  - Capped at 50 000; over the cap a `monitor_full` event is raised once and new entities are not registered.
- **Sweeper:** `SWEEP_PER_TICK` entities per tick in a fixed order (surface index, then unit number). Per entity it records:
  - its status name;
  - `idle_since` (first tick of the current non-working status, nil when working);
  - for burners, `fuel_s` (energy in the fuel inventory plus the burner's remaining heat, over max energy usage).

  Aggregates per surface: `{name: {status: count}}`, the idle list ordered by `idle_since` (only unit numbers; positions read on report), and the fuel-low list.
- **Runs only while a run is running** (like events.lua's periodic checks). With no run it does nothing.
- **Reads only.** It writes only `storage.monitor`. Audit item 21: "monitor.lua reads the force's own entities (status, inventories, burner energy, products_finished, network flow), the force's statistics and the run player's alerts; it writes only the mod's own storage and registers entities for on_object_destroyed (a script registration, not a world change)".

**Measured first (write in the code comment, as for `ap_power`):**
- the profiler cost per entity visited (`helpers.create_profiler`) on 2.1.25;
- whether `get_entity_by_unit_number` finds every registered kind (pickup_many found it misses a stone furnace, so the registry holds the LuaEntity, not the number);
- `on_space_platform_built_entity` exists on 2.1.25 with Space Age (the registry must catch platform builds later).

**Tests:**
- **Lua:**
  - registry add and remove through each event;
  - the rebuild finds what events missed;
  - sweep order is deterministic;
  - `idle_since` set and cleared;
  - `fuel_s` from a fake burner;
  - cap behaviour;
  - nothing runs without a run.
- **In-game:**
  - Build 30 machines, sweep, and the aggregates match `area_status` over the same area.
  - Starve one assembler: its `idle_since` is set within one pass.
  - Mine one (pickup): it leaves the registry.
- **Perf (in-game):**
  - `dev_spawn_many` of 5 000 assemblers (half without ingredients) plus 1 000 stone furnaces.
  - Mean sweep cost per tick ≤ 0.5 ms and max ≤ 2 ms over 3 600 ticks, measured with the game's profiler.
  - `SWEEP_PER_TICK` is set from this measurement and written in the code.

**Done when:** the registry and sweeper are committed with the tests, the perf numbers are recorded in the results doc, and audit item 21 is in place.

---

### Task 5: The status digest

**Files:**
- modify `monitor.lua` (`ap_digest`), `control.lua`, `companion/src/autopilot/game.py` (fetch and keep), `tools.py` (attach; tool `digest`), `config.py` (`digest_full_every` = 25 calls, `digest_bytes` = 1 500), `fake_game.py`;
- tests: `tests_lua/test_monitor.py`, `companion/tests/test_tools.py`, `companion/tests_ingame/test_ingame_monitor.py`.

**What it does:**
- **The mod keeps a sequence number** that rises with every change worth reporting: a machine enters or leaves a non-working status, a network's satisfaction crosses 1.0 or 0.9, a burner crosses its fuel-low threshold (60 s by default, a constant), a research finishes or the queue empties, a Claude alert fires or clears, a game alert appears.
- **`ap_digest {since}`** returns, per surface, only what changed since `since`. With `full: true` it returns the whole current picture.

  ```
  {seq, as_of_tick,
   surfaces: {nauvis: {
     power: [{network, satisfaction, used_w, available_w}] (≤ 4, worst first; networks_total),
     idle: {no_ingredients: {count, delta, sample: [[unit, name, x, y, idle_s]] (≤ 3)}, ...},
     fuel_low: {count, delta, sample (≤ 3)},
     working: {count, of}}},
   research: {current, progress, queue_len, finished_since: [...]} ,
   alerts_fired: [{id, name, value, since_tick}] (≤ 5; alerts_fired_total),
   game_alerts: {type: count},
   cut: n}
  ```

  - Over `digest_bytes`, samples go first, then networks beyond the worst two, then surfaces with no change; `cut` counts what was dropped.
  - Reading it never unpauses the game.
  - It finishes the current sweep pass first, bounded by the cap of one full pass, so `as_of_tick` is the current tick.
- **The companion:**
  - After any tool call whose game tick advanced, the companion reads `ap_digest {since: last_seen}` and attaches it as `digest` when it holds anything. The first call of a session and every `digest_full_every` calls get a full one.
  - Observations, planning tools and notes don't move time and get no digest.
  - The `digest` tool returns the full one on request (an observation, no `why`).
  - `_trim` never trims `digest` (it is already bounded); it is counted in `result_bytes`.
  - The timeline records each digest's size, so its context cost is measured.
- **Resume:** after a session resume or compaction the next digest is full.

**Tests:**
- Lua: sequence numbers; deltas; size cap with 3 surfaces and 40 idle kinds; paused read leaves `game.tick` unchanged; full vs delta.
- Python: attach only after time moved; the full cadence; the trim leaves `digest` whole; FakeGame digest shape.
- In-game: a boiler runs out of coal under 5 assemblers, and the next action's result carries `power` with satisfaction < 1 and `idle.no_power`; refuelled, the next digest shows the recovery delta.

**Done when:** every action result that moved time carries a digest when something changed, the sizes are measured in a fake 1 000-call session (mean and max bytes recorded in the results doc), and the tests pass.

---

### Task 6: Alert rules in the mod

**Files:**
- modify `monitor.lua` (rules, scheduler, fired log), `events.lua` (`alert_fired` / `alert_cleared` events into the buffer), `control.lua` (`ap_alert_set` / `_list` / `_delete`), `honesty.lua` (item 21 names the rules; item 12 names the new events);
- tests: `tests_lua/test_monitor.py`, `tests_lua/test_honesty_suite.py`, `companion/tests_ingame/test_ingame_alerts.py`.

**What it does:**
- **Rule kinds** from the table above except `plan_rate` (Task 9), and `machines_idle` over a `watch` (Task 8).
  - Each is checked fully at `ap_alert_set`: `bad_args` on an unknown item, status, surface or kind, or on targets that aren't the force's own.
  - An area target is resolved through the registry at evaluation, so new buildings in the area count. A list target stays fixed.
  - The reply gives `id` and `cost` (entities read per evaluation).
- **Sight:**
  - Targets are only the force's own buildings.
  - `rate_below` reads only the force's statistics.
  - `destroyed` / `attacked` come from the existing events.
  - `game_alert` reads `player.get_alerts` (no player on the test server: a rule of this kind there is accepted and never fires; tested on the client checklist only).
  - No rule kind reads enemies, resources or tiles.
- **Scheduler:**
  - `RULES_PER_TICK` (default 4) due rules start per tick.
  - A rule over many entities proceeds `RULE_SLICE` (default 200) per tick and concludes when its set is done.
  - Period minimum 60 ticks.
  - With 100 rules at 5 000 entities in total the per-tick cost is measured and kept ≤ 0.5 ms (profiler, as in Task 4).
  - `machines_idle` and `fuel_low` read the sweeper's per-entity state instead of the entities, so they cost a table read each.
- **Firing and clearing:**
  - A rule fires after its condition has held for `for_s` (default 10 s), with `{id, name, kind, surface, value, threshold, sample (≤ 3 entities)}`.
  - It clears after the condition has been false for `for_s`.
  - One `alert_fired` per firing, one `alert_cleared` per clearing, never repeated while firing.
  - Fired log ring of 200 in storage.
- **Storage:** `storage.monitor.rules` (saved with the game: the lineage's own). `ap_alert_list` shows each rule with `state`, `since_tick`, `last_value`, `fired_count`, and the fired log with `fired: true`.
- **No default rules:** the mod creates none (the No-templates rule). A test asserts the rules table is empty after `ap_start` on a fresh map.

**Tests:**
- **Lua:** each kind on a fake world (fires, holds, clears, re-fires); `for_s` hysteresis; slicing finishes a 1 000-entity rule over 5 ticks; caps (100 rules, 5 000 entities per rule); determinism; rules survive a save/load (storage round-trip in the fake); empty rules on a fresh start.
- **Honesty suite:** a rule naming another force's chest (refused); a rule over an area that holds enemy spawners reports nothing about them; `ap_alert_set` from chat (`rcon_only`).
- **In-game:**
  - `item_below` on a chest emptied by an inserter fires.
  - `rate_below` iron-plate 1/s with 2 furnaces fires (measure `get_flow_count`'s units on 2.1.25 first and write them in the code comment).
  - `power_below` fires when the boiler starves.
  - `destroyed` fires when devtools kills a building.
  - A checkpoint save loaded again (`harness.py start --save`) keeps the rules.
  - Perf with 100 rules.

**Done when:** all rule kinds but `plan_rate` work in game, the rules persist across a save, the perf number is recorded, and the honesty suite passes.

---

### Task 7: Alerts and conditions for Claude: tools and `wait until`

**Files:**
- modify `companion/src/autopilot/tools.py` (`alert_set`, `alert_list`, `alert_delete`; `wait` conditions), `game.py`, `fake_game.py`, `mod/claude-autopilot/scripts/actions/wait.lua` (`alert`, `power_satisfied`, `rule`), `honesty.lua` (item 15 lists the new reads);
- tests: `companion/tests/test_tools.py`, `tests_lua/test_wait.py`, `companion/tests_ingame/test_ingame_wait.py`.

**What it does:**
- **MCP tools:**
  - `alert_set {name, kind, ...}`, `alert_list {fired?}` and `alert_delete {id | name}` are observations in time terms (no game time) but change the mod's monitoring state. They take no `why`, like `notes_write`.
  - Argument checks mirror the mod's.
  - `alert_set` results carry the rule's cost.
  - The timeline records rule changes as their own entries (`alert_rule`), so the player can read which watches Claude set and when.
- **`wait until` additions:**
  - `{alert: id | "any"}`: ends when that rule (or any rule) fires during the wait. A rule already firing at the start ends it at once with `condition_met` and `value`.
  - `{power_satisfied: {min?: 0.99, network?}}`: every network on the character's surface (or that one) at or above `min` for 60 ticks.
  - `{rule: <spec>}`: an inline, temporary rule of any kind, evaluated every tick for small sets (≤ 200 entities) or per its slice. It is removed when the wait ends, and is never stored.
  - `max_ticks` keeps its cap (36 000). Every `until` wait has a game-time limit, the default being the cap.
- **Not added:** long actions (`build_plan`, `service`, `mine_area`) do not stop on Claude's alerts in this plan (open question 3). They already stop on `damaged` and return the digest.

**Tests:**
- Python: argument checks for each kind and each `until`; FakeGame rules round-trip.
- Lua: wait on an inline `item_below` ends on the tick it holds; `alert: "any"` ends on the first firing; `power_satisfied` with no networks is `bad_args`; the temporary rule is gone after the wait.
- In-game: `wait {until: {rule: {kind: "item_above", item: "iron-plate", above: 100, targets: [chest]}}, max_ticks: 7200}` ends when the chest fills; `wait {until: {alert: "any"}}` ends when a boiler runs dry.

**Done when:** the tools and conditions work in game and the existing wait tests pass unchanged.

---

### Task 8: Estimates stored with plans; watches

**Files:**
- modify `companion/src/autopilot/planning/plans.py` (record field `estimate`), `tools.py` (`plan_rates {plan_name, save: true}`; `plan_save` with `inputs` stores the estimate; `watch_set` / `watch_delete`), `monitor.lua` (watches, samples), `control.lua` (`ap_watch_set` / `_delete` / `_read`, `ap_units_at`), `fake_game.py`;
- tests: `companion/tests/test_planning_plans.py`, `test_tools.py`, `tests_lua/test_monitor.py`, `companion/tests_ingame/test_ingame_plan_actual.py`.

**What it does:**
- **Stored estimate:**
  - A stored plan record gains `estimate`: `{inputs, outputs, machines: [{index, recipe, utilisation, limited_by, expected_per_s}], tick}`, taken from `flow.estimate` with the inputs Claude named.
  - `plan_rates {plan_name, save: true}` writes it. `plan_save` with `inputs` writes it too.
  - `plan_show {summary_only}` shows the outputs.
  - Old records without an estimate still load.
- **`ap_units_at`:** for each `{name, x, y, direction?}` entry, the force's own entity of that name standing exactly there (the same match as `build_plan`'s `skip_built`). Read-only, own buildings only, ≤ 500 entries per call; the companion chunks bigger plans.
- **Watches:**
  - `watch_set {name, plan_name, dx?, dy?, surface?}` resolves the plan's machines in the world (offset for a copy) through `ap_units_at` and registers them as a watch in the mod.
  - `watch_set {name, unit_numbers | area + filter}` works without a plan.
  - The mod samples `products_finished` per member every 600 ticks into a 31-slot ring (5 minutes), and `idle_since` from the sweeper.
  - At most 50 watches, 5 000 machines in all.
  - A watch is in mod storage (lineage scope) and records the plan name and offset it came from.
  - `machines_idle` rules accept `watch` in place of `targets`.
- **`ap_watch_read {name, window_s}`:** per machine, the delta of `products_finished` over the newest samples covering at most `window_s`, `window_ticks` actually covered, status and `idle_s`; per recipe sums.

**Tests:**
- Python: an estimate stored and reloaded; old records; `ap_units_at` chunking for a 700-entity plan; a copy at `dx` resolves to the copy's machines, not the original's.
- Lua: ring sampling; a window shorter than the history; a member destroyed is reported `gone`.
- In-game: a test-author module (set-up items allowed) built twice with an offset; `watch_set` on each copy resolves 10 machines each; after 5 game minutes `ap_watch_read` sums equal `ap_finished` deltas for the same machines.

**Done when:** estimates persist with plans, watches resolve copies correctly, and the window rates match `ap_finished` in game.

---

### Task 9: Plan vs actual and the `plan_rate` alert

**Files:**
- create `companion/src/autopilot/planning/actual.py`;
- modify `tools.py` (`plan_actual`; `alert_set` kind `plan_rate`), `monitor.lua` (`plan_rate` rule kind over a watch, threshold values sent by the companion);
- tests: `companion/tests/test_planning_actual.py`, `test_tools.py`, `tests_lua/test_monitor.py`, `companion/tests_ingame/test_ingame_plan_actual.py`.

**What it does:**
- **`actual.compare(gd, plan, estimate, watch_read, area_status=None) -> report`** (pure):
  - Groups the plan's machines by recipe into **stages**, ordered upstream to downstream by the recipe graph inside the plan (a stage whose products another stage consumes comes first; ties by recipe name).
  - Per stage it reports: expected per s (the estimate), actual per s (the watch window), ratio, status counts, idle machines, and `lacks` (from `area_status` problems in the plan's bbox).
  - **First starved stage:** the most upstream stage with ratio < 0.9 and at least half its machines in `no_ingredients` / `no_input_fluid`, with what they lack. When its lacking items come from outside the plan (the plan's inputs), it says "starved at the input: <item>, expected <n>/s".
  - **Backed up:** the most downstream stage with ratio < 0.9 and half its machines `full_output`.
  - It never says what to build or change.
- **`plan_actual {plan_name, watch?, window_s?: 300}`** (observation):
  - uses the plan's watch (made with `watch_set`, or made now when none exists, in which case the result says the window is empty and when it will have data);
  - fetches `area_status` over the plan's bbox (≤ 256 per side, in blocks);
  - returns the report under 6 KB.
- **`alert_set {kind: "plan_rate", watch, fraction?: 0.9, for_s?: 120}`:**
  - The companion sends the mod the watch's expected total per s (from the stored estimate's outputs).
  - The mod fires when the watch's 5-minute output < fraction × expected for `for_s`.
  - The fired alert names the watch and plan. Claude then calls `plan_actual` for the stage report.

**Tests:**
- **Python, hand-written cases:**
  - a 3-stage plan (gear → inserter → pack) with stage 1 starved reports stage 1 and `iron-plate` at the input;
  - all stages at ratio 1 report none;
  - a backed-up output stage;
  - a stage absent from the estimate is reported `unestimated`;
  - ties are ordered deterministically;
  - size under 6 KB with a 120-machine plan.
- **In-game, the Checkpoint B decay reproduced:**
  - A test-author 2-copy module fed from one smelter line (set-up items allowed); `watch_set` and `alert_set plan_rate` on copy A.
  - Then `dev_starve` cuts copy A's iron input to half.
  - The rule fires within 10 game minutes.
  - `plan_actual` names the first stage that uses iron plates and `iron-plate` at the input.
  - Copy B's rule does not fire.

**Done when:** the decay test passes on the test server, the result is recorded in the results doc (ticks from the cut to the alert), and the tests pass.

---

### Task 10: Prompt and tool descriptions

**Files:**
- modify `companion/src/autopilot/prompts/system.md`, `tools.py` (descriptions, `INSTRUCTIONS`);
- tests: `companion/tests/test_prompt_no_templates.py` (still passes with an empty `ALLOWED`), `test_tools.py` (every tool documented).

**What it does.** Facts only, no recipes, no thresholds chosen for Claude:
- **Time:** `service` is an action that walks and takes game time; `alert_set`, `alert_list`, `watch_set`, `plan_actual`, `digest` and `surfaces` don't move time.
- **The digest:** what it holds, that it comes on results after time moved, that a full one comes every N calls and on `digest`, and that it carries `as_of_tick`.
- **Alerts:** the kinds and their fields; that they persist with the game (lineage); that they fire once and clear once; their cost; the caps.
- **`wait until`:** the new conditions, always with `max_ticks`.
- **Plan vs actual:**
  - `plan_rates` with `save` stores an estimate;
  - `watch_set` ties a plan to the machines standing per it (with an offset for a copy);
  - `plan_actual` compares per stage;
  - a `plan_rate` alert watches it.
- **Surfaces:** observations and rules take `surface`; actions happen where the character stands.
- **The objective check paragraph** stays as is (two windows). One fact is added: a `plan_rate` or `rate_below` alert keeps watching after the check.
- **Review:** the reviewer reads the whole prompt diff for advice that turns into a recipe ("set an alert at 0.9 on every module" is a choice for Claude, not a fact; only "the default fraction is 0.9" is a fact).

**Tests:** the no-templates test with an empty allowlist; every new tool has a description and parameter descriptions; the prompt hash changes (recorded in setup).

**Done when:** the tests pass and the reviewer's read finds no recipe.

---

### Task 11: Scenarios and the call measurement in e2e

**Files:**
- modify `ingame/e2e.py`, `ingame/scenarios.py` (scenarios `service` and `decay` with fake Claude), `companion/tests/fake_claude.py` scripts, `ingame/call_report.py` (used by the e2e summary);
- tests: `companion/tests/test_fake_claude_*.py`, the e2e fake runs on the test server.

**What it does:**
- **`service`** (fake Claude, scripted):
  - On a set-up bootstrap of 12 burner drills, 8 stone furnaces and 2 boilers, the script keeps everything fuelled and collects plates for 20 game minutes.
  - One variant uses `insert` / `take` per building, as Checkpoint A did; the other uses `service`.
  - The summary prints calls by tool, game ticks and plates collected for both; same game outcome within 5%.
- **`decay`** (fake Claude, scripted):
  - On the two-copy fixture of Task 9, the script sets a `plan_rate` alert, waits `until {alert: "any"}`, and calls `plan_actual`.
  - The summary prints ticks from the starve to the alert and the named stage.
  - The judge checks the stage is the expected one.
- **The e2e summary of every scenario gains** `calls_by_tool`, `status_calls`, `serviceable_sequences` (from `call_report.py --json`) and `digest_bytes` (mean, max).

**Done when:** both fake scenarios pass on the test server, and their numbers (calls saved by `service`; the decay caught, with the tick delay) are in the results doc.

---

### Task 12: Real Claude, before and after (test server; only with the player's go-ahead)

Runs only after the player answers open question 8, within the caps stated there. At most two runs per item.

1. **Checkpoint A again:**
   - `e2e.py red` on a fresh 424242 map with the new tools, the same objective and caps as Checkpoint A (4 h wall, 600 calls, 4 game hours, game speed 4×).
   - Compare with run 605: total calls, `insert` + `take` vs `service`, status calls, game time to the claim, refused actions, honesty complaints (must be 0).
2. **Copy with decay:**
   - `e2e.py copy --from-save autopilot-green-186300`, objective as in Checkpoint B's copy, caps 2 h / 300 calls.
   - The sustained judge runs as now.
   - Record whether Claude set alerts (which kinds), whether a `plan_rate` or `rate_below` alert fired before the second window, what Claude did after it fired, and whether the second window passed (it failed at 1.33/s before).
3. **Results** in `docs/superpowers/specs/2026-12-09-factory-management-results.md`: a before/after table like the green-science results, the digest sizes and their share of result bytes, and what Claude ignored.

**Done when:** the runs are recorded and the controller reports them to the player.

---

## Risks

- **Context cost of the digest:**
  - 1 500 bytes on every action result could cost more context than the status calls it replaces.
  - Guard: deltas only, full every 25 calls, sizes in the timeline, and Task 5's measured mean.
  - If the mean exceeds ~400 bytes per call, the cadence becomes a setting to tune before Task 12.
- **UPS at scale:**
  - Lua sweeps over 5 000+ entities and 100 rules every tick could slow the game, and on the player's client that is the player's game.
  - Guard: fixed per-tick budgets set from profiler measurements (Tasks 4 and 6). The monitor runs only while a run is running.
- **Honesty of `service`'s pace:**
  - One transfer per tick is as fast as `build_plan` places entities, but faster than a human clicks (open question 1).
  - Walking dominates in practice; the pace only matters inside one stance.
- **Alert spam and Claude's attention:**
  - Badly chosen rules could fire constantly and drown the digest.
  - Guard: hysteresis (`for_s`), one event per firing, the 5-alert cap in the digest with a total.
  - It is Claude's choice to set them well; the timeline shows which it set.
- **Stale or wrong estimates mislead `plan_actual`:**
  - The flow estimate can be off (lanes, inserters), and a "starved" verdict on a stage that the estimate overrated would send Claude the wrong way.
  - Guard: the report shows expected vs actual numbers and statuses, never a verdict alone; in-game tests against measured rates.
- **Registry holes:**
  - An entity built by a path that raises no event (some mod, a cloned area) is not watched until the next rebuild.
  - Guard: the consistency check (registered count vs a cheap per-surface count at rebuild points) and the `monitor_full` event.
- **Test-server gaps:**
  - No player on the test server means no `get_alerts` there (the `game_alert` kind is untested in game) and no on-player events.
  - Guard: the player-client checklist row, run by the controller only, with permission.
- **Space Age APIs not exercised:** platform build events and platform surfaces are measured for existence only (Task 4). Their real behaviour is checked when platform play is planned.

## Open questions for the player

**Decided by the player, 2026-12-09** ("lgtm, but no need to limit rules. Huge bases may require a lot
of rules to manage"): all proposals below are accepted, except question 6, where there are no caps
on rules, watches or registered entities, only a per-tick work budget (see Global Constraints).

1. **`service` pace.** One transfer per game tick, the same pace as `build_plan` places entities (proposed), or a slower pace closer to a human's clicks, e.g. 4 transfers per second? Walking between stances takes most of the time either way.
2. **Digest cadence.** On every action result that moved time, as deltas, with a full digest every 25 calls (proposed)? Or only every N calls, or only when Claude asks?
3. **Long actions stopping on Claude's alerts.** Should `build_plan`, `service`, `mine_area` and `walk_to` take an opt-in `stop_on_alert: true`, so a long build stops when, for example, power fails? Proposed: not in this plan; only `wait` stops on alerts.
4. **Alerts visible to you.** Should Claude's fired alerts also show in your game, for example in the mod's GUI panel or as the game's custom alerts (`player.add_custom_alert`, which changes your alert bar)? Proposed: the mod's GUI panel only, listing rule names and states, read-only.
5. **No default rules.** Proposed: the mod creates no rules; the existing events stay. Do you want a fixed small set always on instead (e.g. destroyed, attacked, power below 1)? That set would be ours, not Claude's choice.
6. **Caps.** 100 rules, 50 watches, 50 000 registered entities, 500 service targets per call. Enough for the late game you have in mind, or should the caps be measured up after Task 4's perf test?
7. **When to land it.** The new tools change the run setup's hash. Proposed: land after the current live run ends and is reported, and never into a run in progress. Should Checkpoint D (or its resume) use the new tools, or finish with the tools it started with?
8. **Real Claude runs for Task 12.** Two runs (Checkpoint A again: 4 h / 600 calls; the copy run: 2 h / 300 calls) on the test server at 4×. Acceptable?
