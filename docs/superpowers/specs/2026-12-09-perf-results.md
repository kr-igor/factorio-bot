# Perf results: where Claude's time goes, and the hot spots

Measured 2026-12-09 on the dev machine (Apple silicon, Factorio 2.1.25 headless test server, game
speed 4, the player's own game and lane A's test server running beside it, so the numbers carry
some noise). Goal: Claude plays reasonably fast in the late game. Targets: zero-tick tools under
1 s at p95 at 200k buildings; actions at most ticks / speed + 0.3 s of wall time; the mod's own
per-tick overhead under 0.5 ms at 200k buildings.

## What a real session showed

The player's base (Claude's timeline, wall seconds per call): plan_save median 9.8 s, plan_transform
6.6 s, route 3.6 s, plan_check 2.7 s, script_run 1.5 s (max 14.5 s); observation tools 0.17-0.5 s;
build_plan a median 5.4 s for 123 game ticks (0.5 s of game time at speed 4) and up to 33 s;
walk_to and pickup at about 2-3x effective speed, not 4x.

## How it is measured now (permanent)

- **Every tool call** carries a compact `perf` field in its timeline `tool_call` entry
  (`companion/src/autopilot/perf.py`): `ms` (wall), `cpu` (the companion's own compute: CPU time
  of its thread), `rt` / `out` / `in` / `rcon` (RCON round trips, bytes, ms from sending to the
  whole reply), `lock` (ms waiting for the RCON connection the daemon's poll shares), `lua` (ms
  the mod spent in its command handlers), `ticks`, `tick_wait` (for an action: ms from its
  `ap_act` to the end of the last `ap_status`: the wall time spent waiting for the game's ticks)
  and `cmd` (round trips per mod command). About 150 bytes per call. `ms - cpu - rcon - lock` is
  the rest (sleeps between status polls, the plan_script sandbox's child process).
- **The mod's Lua time per command**: `bridge.lua` times every RCON command (decode, handler,
  JSON) with `helpers.create_profiler()` (2.1 has it on `helpers`, not on `game`) and appends it
  to the reply as `"_lua":"Duration: 0.123ms"`. A LuaProfiler can't be read as a number in Lua, only
  printed as a localised string, so the reply is printed as `{"", json, ',"_lua":"', profiler,
  '"}'}`; the companion's RCON client parses and strips it, so nothing Claude reads changes.
- **The mod's per-tick cost**: `scripts/perf.lua` wraps each on_tick part (take-back timeout,
  runner, events, GUI progress) and the event handlers (damaged, died, built, charted, path) in
  profilers; `ap_perf {reset?}` returns calls, totals and per-tick averages. The daemon writes a
  timeline `perf` entry every 60 s of a live run: the mod's per-tick cost and the daemon's poll
  cost (count, average and longest ms).
- **`ingame/call_report.py`** prints per tool p50 / p95 of each phase, and the mod's per-tick
  cost and the poll from the `perf` entries (older timelines: `duration_s` only).
- **`ingame/perf_bench.py`**: the benchmark. `synth --buildings N` builds a synthetic base on the
  test server (`dev_perf_base`: 32 x 32 cells, each a row of six assembling machines fed from
  chests by inserters with output inserters, chests and a belt, and a row of three electric
  drills and three steel furnaces likewise; medium poles making one electric network; an
  electric-energy-interface every 25 cells; a 2 x 2-cell open plaza in the middle; 134 buildings
  per cell: 45% belts, 18% inserters, 18% chests, 10% poles, 9% machines) and charts it with a
  64-tile margin. `run` starts a run, stands the character at the base's median building and
  calls every tool category through the companion's MCP server (`FactorioServer.dispatch`) with
  the production settings and a daemon-like poll loop sharing the RCON connection, then measures
  the UPS at speed 4 with no run and with a `wait` command running.

Tools benchmarked (3 rounds each): observe_self, scan (radius 32), area_status (64 x 64 = #1,
256 x 256 = #2), map (whole map = #1; buildings within 256 = #2), production, power, research,
pollution, finished, calc_rates, plan_check (a 120-entry block = #1; a 120-tile belt line through
the base = #2), plan_save (8 chests = #1; the 120-entry block = #2), plan_transform (the block
moved 40 tiles, saved), route (100 x 40 tiles across the base = #1, it ends on buildings so it
reports bad_end after reading the ground; 30 tiles in the plaza = #2), script_run (10 machines
and poles, saved), walk_to (16 tiles), wait (120 ticks), build_plan (the stored 8 chests),
service (the iron chests within 32 tiles topped up to 1 iron plate), pickup_many (the 8 chests).

Bases: the player's base (a copy of `base-d3-end.zip`: 3,669 buildings, 544 charted chunks)
and synthetic bases of 10,054, 50,132 and 200,122 buildings.

## Before

Wall seconds per call, p50 / p95:

| Tool | player base (3.7k) | 10k | 50k | 200k |
|---|---|---|---|---|
| area_status#1 | 0.20 / 0.35 | 0.31 / 0.33 | 0.31 / 0.31 | 0.31 / 0.32 |
| area_status#2 | 0.39 / 0.39 | 0.26 / 0.43 | 0.28 / 0.41 | 0.27 / 0.43 |
| build_plan | 33.43 / 33.75 | 2.29 / 2.52 | 7.85 / 8.02 | 2.57 / 2.72 |
| calc_rates | 0.31 / 0.32 | 0.16 / 0.16 | 0.16 / 0.32 | 0.32 / 0.32 |
| finished | 0.17 / 0.33 | 0.31 / 0.32 | 0.32 / 0.34 | 0.23 / 0.23 |
| map#1 | 0.19 / 0.36 | 0.33 / 0.35 | 0.41 / 0.41 | 0.67 / 0.70 |
| map#2 | 0.35 / 0.36 | 0.17 / 0.19 | 0.21 / 0.36 | 0.40 / 0.40 |
| observe_self | 0.15 / 0.31 | 0.31 / 0.31 | 0.30 / 0.31 | 0.31 / 0.31 |
| pickup_many | 3.38 / 4.18 | 0.89 / 2.11 | 0.89 / 2.09 | 1.33 / 2.59 |
| plan_check#1 | 0.49 / 0.50 | 0.47 / 0.49 | 0.47 / 0.50 | 0.50 / 0.50 |
| plan_check#2 | 10.58 / 10.59 | 1.90 / 1.92 | 0.94 / 0.97 | 0.97 / 0.98 |
| plan_save#1 | 16.08 / 16.80 | 0.31 / 1.22 | 3.20 / 3.96 | 0.32 / 1.26 |
| plan_save#2 | 16.00 / 16.07 | 0.49 / 0.51 | 3.26 / 3.36 | 0.50 / 0.51 |
| plan_transform | 4.60 / 4.62 | 5.56 / 5.57 | 8.28 / 8.31 | 5.28 / 5.31 |
| pollution | 0.34 / 0.34 | 0.16 / 0.17 | 0.18 / 0.31 | 0.35 / 0.35 |
| power | 0.32 / 0.32 | 0.16 / 0.17 | 0.18 / 0.31 | 0.36 / 0.36 |
| production | 0.15 / 0.31 | 0.31 / 0.31 | 0.30 / 0.31 | 0.16 / 0.16 |
| research | 0.16 / 0.31 | 0.31 / 0.31 | 0.31 / 0.31 | 0.16 / 0.16 |
| route#1 | 22.75 / 22.85 | 8.21 / 8.25 | 5.43 / 5.48 | 9.43 / 9.44 |
| route#2 | 1.42 / 1.45 | 0.48 / 0.48 | 0.49 / 0.51 | 0.48 / 0.48 |
| scan | 0.31 / 0.32 | 0.16 / 0.33 | 0.16 / 0.31 | 0.16 / 0.32 |
| script_run | 0.52 / 0.54 | 0.53 / 0.56 | 0.53 / 0.54 | 0.55 / 0.73 |
| service | 2.93 / 4.15 | 0.46 / 2.12 | 0.47 / 2.08 | 0.47 / 2.54 |
| wait | 0.87 / 0.88 | 0.87 / 0.87 | 0.87 / 0.88 | 0.90 / 0.90 |
| walk_to | 0.88 / 1.28 | 1.27 / 1.29 | 1.28 / 1.69 | 1.31 / 1.72 |

Where the time went, p50 ms (player's base):

| Tool | ms | cpu | rcon | lock | lua | rest | tick_wait | rt | speed |
|---|---|---|---|---|---|---|---|---|---|
| area_status#1 | 202.9 | 1.4 | 199.2 | 0 | 45.5 | 0 | - | 1 | - |
| area_status#2 | 386.2 | 1.6 | 234 | 151.9 | 77.6 | 0 | - | 1 | - |
| build_plan | 33433.1 | 201.6 | 22310.1 | 10754.7 | 608.7 | 136.5 | 725.4 | 139 | 2.58 |
| calc_rates | 312.2 | 2.2 | 158.3 | 152.8 | 2.3 | 0 | - | 1 | - |
| finished | 170.5 | 1.3 | 170.2 | 0 | 13.9 | 0 | - | 1 | - |
| map#1 | 194.9 | 1.2 | 194.3 | 0 | 39.4 | 0.3 | - | 1 | - |
| map#2 | 346 | 1.5 | 188.3 | 157 | 35.5 | 0 | - | 1 | - |
| observe_self | 153.9 | 0.8 | 153.6 | 0 | 0.1 | 0 | - | 1 | - |
| pickup_many | 3379.1 | 15.2 | 1458.4 | 161.9 | 43.3 | 1754.7 | 3187.7 | 9 | 3.82 |
| plan_check#1 | 494.5 | 16.1 | 313.6 | 155.7 | 4.2 | 3.2 | - | 2 | - |
| plan_check#2 | 10576.1 | 111.1 | 7045.1 | 3439.7 | 208.5 | 0 | - | 44 | - |
| plan_save#1 | 16077.7 | 152.2 | 10758.1 | 5237.5 | 334.3 | 0 | - | 67 | - |
| plan_save#2 | 15999.7 | 155.8 | 10739.5 | 5164.6 | 322.3 | 0 | - | 67 | - |
| plan_transform | 4600.6 | 56 | 3022.6 | 1550 | 66.9 | 0 | - | 19 | - |
| pollution | 341.8 | 1.4 | 187.8 | 154.5 | 33.7 | 0 | - | 1 | - |
| power | 317.1 | 1.7 | 167.6 | 153.7 | 12.6 | 0 | - | 1 | - |
| production | 154.1 | 1.2 | 153.3 | 0 | 0.2 | 0 | - | 1 | - |
| research | 158.1 | 1.2 | 157.7 | 0 | 2.4 | 0 | - | 1 | - |
| route#1 | 22754 | 141.7 | 15289.6 | 7344.2 | 497.7 | 0 | - | 95 | - |
| route#2 | 1422.8 | 21.6 | 945.3 | 460.9 | 13.2 | 0 | - | 6 | - |
| scan | 312.4 | 1.8 | 166.3 | 153.5 | 9.3 | 0 | - | 1 | - |
| script_run | 524 | 18.9 | 309.2 | 155.2 | 2.6 | 42.2 | - | 2 | - |
| service | 2926.1 | 12.6 | 1263.5 | 158.6 | 3.5 | 1495.4 | 2771.3 | 8 | 3.84 |
| wait | 874.1 | 3.8 | 468.5 | 155 | 0.6 | 249.3 | 717.7 | 3 | 2.79 |
| walk_to | 882.1 | 4.2 | 475.7 | 155.2 | 0.8 | 247.8 | 719.9 | 3 | 3.13 |

Where the time went, p50 ms (200k):

| Tool | ms | cpu | rcon | lock | lua | rest | tick_wait | rt | speed |
|---|---|---|---|---|---|---|---|---|---|
| area_status#1 | 313 | 1.6 | 162.6 | 152.4 | 5.6 | 0 | - | 1 | - |
| area_status#2 | 273.7 | 0.9 | 269.2 | 0 | 116.1 | 0 | - | 1 | - |
| build_plan | 2570.1 | 12.7 | 1585.3 | 475.3 | 7.9 | 494.5 | 991.9 | 10 | 1.85 |
| calc_rates | 318.5 | 2.2 | 159.8 | 156.6 | 2.8 | 0 | - | 1 | - |
| finished | 231.7 | 1.2 | 230.8 | 0 | 76.2 | 0 | - | 1 | - |
| map#1 | 666.1 | 1.4 | 510.5 | 154.3 | 356.4 | 0 | - | 1 | - |
| map#2 | 395.5 | 1 | 244.1 | 155.5 | 87 | 0 | - | 1 | - |
| observe_self | 308.1 | 1.5 | 153.8 | 154.5 | 0.2 | 0 | - | 1 | - |
| pickup_many | 1334.9 | 4.5 | 677 | 156.5 | 22.8 | 497.4 | 1001 | 4 | 2.53 |
| plan_check#1 | 498.8 | 19.5 | 320.8 | 156.5 | 4.7 | 2.1 | - | 2 | - |
| plan_check#2 | 969.2 | 27.1 | 633.8 | 311.2 | 10.8 | 0 | - | 4 | - |
| plan_save#1 | 323.2 | 5.6 | 315.2 | 0 | 3.9 | 2.4 | - | 2 | - |
| plan_save#2 | 496.7 | 22.9 | 311.9 | 156.5 | 2 | 0 | - | 2 | - |
| plan_transform | 5276.6 | 50.7 | 3535.5 | 1704.8 | 108.9 | 0 | - | 22 | - |
| pollution | 350.5 | 1.3 | 196.1 | 155.8 | 44.1 | 0 | - | 1 | - |
| power | 358.9 | 1.6 | 200.6 | 158.8 | 44.9 | 0 | - | 1 | - |
| production | 156.7 | 0.8 | 156.4 | 0 | 0.1 | 0 | - | 1 | - |
| research | 157.4 | 0.9 | 157.3 | 0 | 1.9 | 0 | - | 1 | - |
| route#1 | 9432.2 | 289.5 | 6188.2 | 2972.7 | 136.6 | 0 | - | 39 | - |
| route#2 | 482.2 | 12.9 | 314.2 | 155.9 | 5.2 | 1 | - | 2 | - |
| scan | 161.5 | 1.4 | 161 | 0 | 5 | 0 | - | 1 | - |
| script_run | 546.6 | 29.4 | 317.7 | 157.2 | 4.4 | 46.4 | - | 2 | - |
| service | 468.3 | 2.7 | 311.3 | 155.5 | 0.9 | 0 | 312.1 | 2 | 0.11 |
| wait | 896.2 | 2.5 | 472.2 | 168.1 | 0.2 | 248.8 | 739.7 | 3 | 2.7 |
| walk_to | 1306.9 | 4 | 637.5 | 156 | 0.7 | 498 | 1154.1 | 4 | 2.55 |

UPS at speed 4 (target 240), the mod's per-tick cost (ms, average over a 5 s window) and the daemon-like poll (ms per poll):

| Base | UPS idle | UPS run live | mod ms/tick idle | mod ms/tick run live | daemon poll avg / max ms |
|---|---|---|---|---|---|
| player base (3.7k) | 239.9 | 240.1 | 0.0156 | 0.099 | 222.94 / 337.5 |
| 10k | 240.1 | 239.9 | 0.0069 | 0.0341 | 218.31 / 338.4 |
| 50k | 240.1 | 239.9 | 0.0126 | 0.058 | 216.02 / 353.6 |
| 200k | 182.1 | 180.0 | 0.0077 | 0.0713 | 232.29 / 488.6 |

### Where the time goes

1. **A 0.15 s quiet period on every RCON reply.** The RCON client ended a reply when no further
   packet came for 0.15 s (Factorio sends no end marker). Checked on 2.1.25: Factorio answers
   every exec with exactly one response packet holding all the command printed (an empty one
   when it printed nothing; a 3 MB `rcon.print` came as one packet in 28 ms). So every round trip
   cost ~2-5 ms of real work plus 150 ms of waiting. Every observation was ~0.16 s for this
   alone.
2. **Lock contention with the daemon's poll.** The daemon polls every 0.25 s on the same RCON
   connection and each poll held the lock for the 0.15 s quiet period too: a tool call waited
   ~0.15 s for the lock on about half its round trips (`lock` above; the poll itself averaged
   ~220 ms).
3. **`ap_tiles` capped at 8 KB.** The planning tools (plan_check, plan_save, plan_transform,
   route, build_plan by name, script_run's check) read the ground in 64 x 64 blocks with
   `ap_tiles`, whose reply was cut at the observation tools' 8 KB. In a built-up area (and next to
   ore fields: resources come as rectangles with amounts) nearly every block was cut, and the
   companion re-asked each cut block in quarters, down to 8 x 8: 19-139 round trips per call,
   each with the quiet period and the lock. That is the 4.6-33 s of plan_save, plan_transform,
   route and build_plan on the player's base (the build spot there is next to ore and trees).
4. **Status polling every 0.25 s while an action runs.** An action's end was seen up to 0.25 s
   late, plus the quiet period: `wait` of 120 ticks (0.5 s of game time at speed 4) took 0.87 s;
   walk_to 16 tiles 0.9-1.3 s.
5. **The mod's own Lua is small next to these**: at 200k buildings the whole-map `map` is 356 ms
   of Lua (the whole surface's buildings and every charted chunk), area_status 256 x 256 116 ms,
   finished 76 ms, power and pollution 45 ms; everything else under 10 ms. The companion's own
   compute is under 0.3 s everywhere (route's A* at 200k: 290 ms).
6. **The mod's per-tick cost is tiny** (0.01-0.1 ms per tick on average), but one part is a
   spike: while a command runs, `events.lua` looked up one pole per electric network every 600
   ticks by reading every pole of the surface (`find_entities_filtered` + a pcall per pole): at
   200k buildings (~20k poles) ~30 ms in one tick every 10 s of game time.
7. **The game itself** reaches speed 4 (240 UPS) up to 50k synthetic buildings and 3.0x (182
   UPS) at 200k, with or without a run: at 200k the UPS limit is the game, not the mod.
