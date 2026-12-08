# Handoff — Claude Autopilot for Factorio

Written 2026-12-08, at the moment design and the first plan were finished and nothing had been
built. Work continues on the machine where Factorio is installed.

## Where things are

- **Design (approved):** `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md`.
  Read it first; it is the source of truth for what is being built and why.
- **First plan (written, not yet reviewed by the player, not started):**
  `docs/superpowers/plans/2026-12-08-assumption-check-and-plumbing.md`. Covers only the first
  two stages: checking the risky assumptions, and connecting game ↔ companion ↔ Claude Code.
- No code exists yet.
- Repo: `git@github.com:kr-igor/factorio-bot.git` (branch `master`).

## What was decided, in one breath

A Factorio 2.0 + Space Age mod with a Take over / Take back button. Claude takes over the
player's own character and plays toward typed objectives under exactly a regular player's
rules — no console commands, no cheats — with robots, blueprints, circuits and recipe switching
allowed because players may use them. Enemies are in scope. The game pauses while Claude thinks
and runs while its commands play out. Claude makes every decision with no player input; it has
planning tools (calculator, layout generator, belt/pipe router, validator) for compact,
efficient layouts. Every action is recorded on a timeline with Claude's reason. Runs start from
a fresh map from a fixed seed and are scored (time, footprint per output, resources, deaths) so
they can be compared. Architecture: mod ↔ RCON ↔ Python companion (MCP server, planning tools,
timeline) ↔ isolated headless Claude Code.

## Open with the player when resuming

1. **The player has not yet confirmed the plan** captures what they want. Ask before starting.
2. The game runs on this machine now, so RCON host defaults (`127.0.0.1:27015`) should just work.

## How to work (player's standing instructions)

- Execute the plan with **subagent-driven development, one subagent at a time**: each task to a
  fresh subagent, wait for it to finish and commit before dispatching the next. Never parallel in
  one tree.
- **Report after every task**: what it delivered and its test counts, how many tasks are done and
  which remain by name, anything found that wasn't asked for, anything left out and why.
  Verify yourself (git log, run the tests) before reporting.
- Never refer to anything by its number alone; say what it is.

## Next steps

1. Check the new machine has: Python ≥ 3.11, `uv`, Claude Code (`claude --version`, 2.1.x was
   used for the flag check), git, Factorio 2.0 with Space Age. Note the Factorio `mods` folder
   path (Linux: `~/.factorio/mods`; Windows: `%APPDATA%\Factorio\mods`). If this machine is
   Windows, the plan's shell commands and paths need adjusting — flag it to the player first.
2. Get the player's confirmation of the plan.
3. Run the plan's first task (the throwaway assumption-check mod, RCON probe and checklist), then
   the Claude Code isolation check. The isolation check needs a one-time login into a separate
   config dir: `CLAUDE_CONFIG_DIR=$HOME/.local/share/claude-autopilot/claude-config claude`,
   then `/login` — the player runs that.
4. Ask the player to run `spike/CHECKLIST.md` in the game (start the client with
   `--rcon-port 27015 --rcon-password <pw>`, host a new multiplayer game). Record results in
   `docs/superpowers/specs/2026-12-08-assumption-check-results.md`; if any contradict the design,
   update the design before the mod tasks start. Pure companion tasks may proceed meanwhile.
5. Continue the plan's remaining tasks in order, ending with the in-game end-to-end checklist.
6. Then write the plan for the next stage (hand play: all hand actions including line placement
   and building a whole plan by hand, and the honesty tests).

## Riskiest assumptions still unverified

- RCON commands are processed while `game.tick_paused` is set.
- The mod can hold `walking_state` / `mining_state` against the attached player by re-asserting
  them every tick.
- `build_from_cursor` enforces reach and consumes the item.
- Custom inputs linked to movement/build/mine/shoot controls fire, so player input can mean
  Take back.
- Headless `claude -p` with the planned flags and its own `CLAUDE_CONFIG_DIR` loads nothing from
  the player's own setup (`--bare` is ruled out: it refuses OAuth logins).

## Prompt to start the next session

> Read `docs/HANDOFF.md`, then the design and plan it points to. Check this machine has what the
> handoff lists, then let's go through the plan before starting.
