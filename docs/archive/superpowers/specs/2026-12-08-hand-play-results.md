# Hand-play results (Milestone 2), 2026-12-08

Objective, all runs: "Automate iron plate smelting with burner drills: at least 2 burner drills on
iron ore feeding stone furnaces, all fuelled, producing iron plates."
Claude Code (claude-opus-5-5) through the companion's 22 MCP tools; nothing else allowed.

| Run | Where | Start | Calls | Turns | Wall | Game time | Result |
|---|---|---|---|---|---|---|---|
| 1 | Test server, fresh map seed 424242 | Freeplay kit, no wreck | 25 | 26 | 234 s | 3.0 min | Complete; 2 drills working, 29 plates/min. The e2e check failed on a checker bug (`dev_iron_check` searched too small an area for each furnace), fixed in f9e99e2 |
| 2 | Test server, fresh map | same | 24 | 27 | 264 s | 3.6 min | **All checks pass**: 2 fuelled drill→furnace pairs on iron, 29 plates/min, no refusals |
| 3 | Player's client, new Freeplay game seed 98765, starting area 300%, only base + Space Age + claude-autopilot (no devtools) | Real Freeplay start | 31 | 32 | 270 s | 3.5 min | **Complete**: drills 14/17 at (-32,34)/(-30,34) feeding furnaces 15/16, 30 plates in the last minute, topped up fuel before finishing. Screenshot confirmed drills and furnaces on the iron patch; the game was unpaused and the player was back in control |
| after de-templating (green-science plan, Task 2) | Test server, fresh map seed 424242 | Freeplay kit | 26 | 27 | 207 s | 2.6 min (9298 ticks) | **All 8 checks pass**: 2 fuelled drill→furnace pairs on iron (drills (21, 21) / (23, 21) north, furnaces 2 tiles north), 29 plates/min, 0 `blocked`, OBJECTIVE COMPLETE. The prompt no longer gave the block geometry: Claude called `data {entity: burner-mining-drill}` once (before building) for the per-direction `drop_offset`, and `entity` on all 4 buildings before claiming; no `data` on stone-furnace (its 2x2 size it already knew) |

What Claude did, every run, in this order (after de-templating: one `data` lookup between 2 and 3, the rest the same):
1. observe and scan;
2. write a plan in notes;
3. hand-mine coal;
4. `build_plan` drill and furnace on iron (runs 1-3: the block geometry from the prompt; after de-templating: from `data`'s `drop_offset`);
5. fuel both;
6. mine a rock for stone and craft furnaces;
7. `wait` for the furnace to make the plates it lacked, `take`, craft the second drill;
8. second `build_plan`, fuel;
9. wait a game minute;
10. `production` and `entity` checks;
11. OBJECTIVE COMPLETE.

Zero `blocked` results, zero honesty complaints, zero daemon warnings on the client.

Seen:
- Claude cancelled a long coal-mining command early once it had enough (run 2), as the prompt teaches.
- On the client it went back for more coal before finishing ("drills hold 10–12 coal each"), and said in its final message that no coal drill exists yet.
- The game's trigger technology steam-power finished on its own from the 50 plates.

## Resetting the client test game

The clean start is saved as **`autopilot-clean-98765`** in the player's saves. It was made via
RCON `/server-save autopilot-clean-98765`, at tick ~5100 of a new hosted Freeplay game, before
anything was done. To reset: Multiplayer → Host saved game → `autopilot-clean-98765`.
