# Scaling roadmap

The player, 2026-12-09, during Checkpoint D (10/s green science on the player's client): "This is
not a large layout, it's 0.001% of the end game setup, maybe even less. How do we make sure that
autopilot scales?"

## The problem, measured

In Checkpoint D, Claude stopped making calls for more than 3½ minutes in a single thought: over
21 000 thinking tokens while it laid out one part of the base. The game is paused while Claude
thinks, so the player saw it freeze, and each pause was longer than the last.

Under the No-templates rule the planning tools only check and estimate (`plan_check`,
`plan_rates`, `route`). All layout reasoning happens in Claude's thinking, entity by entity. That
cost grows with the size of the base. Before the first belt runs, hand feeding and collecting take
57–72% of calls (see `2026-12-09-factory-management-results.md`). An end-game base is about 10⁵
times larger than this one.

**Target:** the agent's cost (calls, thinking tokens, wall time) per unit of factory stays flat or
falls as the base grows.

## The levers, in order

1. **Claude-authored layout code (`plan_script`).** This is the next plan.
   - Claude writes a small program, a layout function with parameters such as length, rate, lane
     use or input side. A sandbox runs it with no game access, no file or network access, and
     limits on time and memory.
   - The program returns a plan. `plan_check` / `plan_rates` validate it, and the program is
     stored by name in the game's lineage next to the plans.
   - "A smelting column of N furnaces" or "an assembler row for recipe R at rate X" becomes one
     program, reused at any size.
   - It keeps the player's rules: the algorithm is Claude's own and scoped to the game session.
     We supply none, and the no-templates check covers the prompt and tool descriptions.
2. **Managing by exception.** This is the factory-management plan
   (`plans/2026-12-09-factory-management.md`), in progress:
   - batch `service`;
   - a status digest;
   - alert rules Claude sets, uncapped, with a per-tick budget;
   - plan against actual;
   - waiting on conditions.
3. **Measuring how it scales**, on every run:
   - calls, thinking tokens and wall time per building placed and per unit rate;
   - the longest single thought;
   - how often design and reuse happen.

   `call_report.py` grows into this, and it becomes part of each checkpoint's result.
4. **Ghosts and robots.** Robots arrive with chemical science, after green science.
   - Claude places ghosts from its plans, as a player pastes a blueprint, and construction
     robots build them.
   - Claude manages roboports, the logistic network, and requester and provider chests.
   - Until then, building by hand at one entity per tick is the ceiling.
5. **A team of agents.** This comes with the multi-planet milestone.
   - A coordinating agent owns goals, budgets and the map of who owns what.
   - Worker agents each own an area (a smelting array, an outpost, later a planet or a platform),
     each with its own context, notes and alerts.
   - They coordinate through notes, alerts and stored plans, never through hidden state.
   - Honesty still applies per agent: one character per agent, as in multiplayer.
   - **Model tiers** (the player, 2026-12-09: "Claude may use fastest models for subagents, if the
     task is not super complex"):
     - The coordinator and design work use the strongest model: layouts, `plan_script`
       programs, diagnosing failures.
     - Routine, well-specified work goes to workers on the fastest model: service rounds,
       building a stored plan, answering an alert with a known remedy, scouting.
     - A worker that is blocked or unsure escalates to a stronger model instead of guessing.
     - The scale measurements record the model per call, so savings and failures are measured.

## Guard rails (unchanged)

- **The honesty rule:** Claude sees and does only what a player could, at the game's own speed.
- **No templates:** we supply tools, calculators and algorithms for checking and estimating.
  Designs and decisions are Claude's, including any code it writes. Its own templates and
  programs are scoped to the game session.
- **Scalable modules:** copy and paste doubles output. `plan_script` makes this easier, since
  the same program with different parameters produces the copy.

## Order

1. Finish factory-management Task 2 (`service`), then write the `plan_script` plan and implement
   it.
2. Continue factory-management Tasks 3–12.
3. Add the scaling measurements to the call report, and backfill them for Checkpoints A–D.
4. Robots, with the milestone after green science (defence and perimeter come first, as the
   player decided).
5. The agent team, with the multi-planet milestone.
