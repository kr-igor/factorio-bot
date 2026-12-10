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

## Fixes

1. **RCON: a reply is its first packet** (`rcon.py`, `config.py`: `rcon_quiet_s` default 0). The
   quiet-period mode stays for `quiet_s` > 0 (`AUTOPILOT_RCON_QUIET_S`). A round trip is now
   ~2-5 ms plus the mod's Lua, and the daemon's poll holds the shared connection for ~2 ms, so
   the lock contention is gone with it.
2. **`ap_tiles` cap 1 MB** (`observe.lua`: `MAX_TILES_BYTES`, the companion's planning input;
   never shown to Claude, so no new knowledge for Claude, and only what the force sees is listed
   as before). A dense or ore-covered 64 x 64 block now comes in one reply instead of up to 64.
   Still bounded: over the cap the reply is cut and the companion splits the block as before.
3. **Actions poll their status every 20 ms** (`action_poll_s`, `AUTOPILOT_ACTION_POLL_S`; the
   daemon's own poll stays at 0.25 s). One status poll is one round trip (~2 ms) and ~0.1 ms of
   Lua.
4. **The pole lookup in `events.lua`** is done again only when a kept pole is gone, a pole was
   built or died (at most every 600 ticks), or every 18000 ticks; the per-pole pcall is gone.
   In a factory whose poles don't change there is no per-surface pole scan while a command runs.
   (The first check of a run still does one: the run-live UPS window below starts a run, so its
   average includes it.)

Not changed, because within the targets after the fixes above: the whole-map `map` (340 ms of
Lua at 200k buildings: every charted chunk and every building of the surface), area_status over
256 x 256 (105 ms), finished / power / pollution (30-60 ms), route's A* (225 ms of companion CPU
at 200k). Lane A owns `map.lua`; a per-type building count kept from built / mined events would
take `map` down further if it ever matters.

## After

Wall seconds per call, p50 / p95:

| Tool | player base (3.7k) | 10k | 50k | 200k |
|---|---|---|---|---|
| area_status#1 | 0.032 / 0.033 | 0.012 / 0.013 | 0.007 / 0.008 | 0.005 / 0.007 |
| area_status#2 | 0.059 / 0.064 | 0.11 / 0.11 | 0.11 / 0.11 | 0.11 / 0.11 |
| build_plan | 0.59 / 1.02 | 0.59 / 0.81 | 0.53 / 0.71 | 0.65 / 0.83 |
| calc_rates | 0.004 / 0.005 | 0.002 / 0.004 | 0.006 / 0.009 | 0.005 / 0.007 |
| finished | 0.009 / 0.009 | 0.006 / 0.008 | 0.019 / 0.024 | 0.057 / 0.073 |
| map#1 | 0.030 / 0.036 | 0.021 / 0.028 | 0.092 / 0.098 | 0.35 / 0.39 |
| map#2 | 0.025 / 0.027 | 0.025 / 0.030 | 0.051 / 0.058 | 0.070 / 0.077 |
| observe_self | 0.002 / 0.003 | 0.002 / 0.003 | 0.002 / 0.003 | 0.002 / 0.003 |
| pickup_many | 3.08 / 3.76 | 0.48 / 1.66 | 0.49 / 1.88 | 0.66 / 2.06 |
| plan_check#1 | 0.011 / 0.013 | 0.012 / 0.012 | 0.011 / 0.013 | 0.009 / 0.012 |
| plan_check#2 | 0.061 / 0.079 | 0.025 / 0.025 | 0.022 / 0.023 | 0.022 / 0.023 |
| plan_save#1 | 0.11 / 0.19 | 0.021 / 0.099 | 0.022 / 0.11 | 0.011 / 0.10 |
| plan_save#2 | 0.088 / 0.10 | 0.017 / 0.033 | 0.020 / 0.040 | 0.018 / 0.034 |
| plan_transform | 0.030 / 0.030 | 0.038 / 0.041 | 0.041 / 0.042 | 0.036 / 0.040 |
| pollution | 0.024 / 0.024 | 0.008 / 0.012 | 0.014 / 0.020 | 0.033 / 0.046 |
| power | 0.008 / 0.011 | 0.005 / 0.006 | 0.010 / 0.012 | 0.033 / 0.034 |
| production | 0.003 / 0.006 | 0.001 / 0.007 | 0.002 / 0.003 | 0.005 / 0.009 |
| research | 0.004 / 0.005 | 0.003 / 0.004 | 0.002 / 0.004 | 0.004 / 0.005 |
| route#1 | 0.071 / 0.071 | 0.042 / 0.042 | 0.035 / 0.044 | 0.26 / 0.31 |
| route#2 | 0.013 / 0.029 | 0.008 / 0.011 | 0.012 / 0.013 | 0.015 / 0.015 |
| scan | 0.008 / 0.014 | 0.006 / 0.008 | 0.008 / 0.008 | 0.003 / 0.006 |
| script_run | 0.052 / 0.090 | 0.054 / 0.090 | 0.053 / 0.088 | 0.053 / 0.087 |
| service | 2.69 / 3.93 | 0.007 / 1.68 | 0.012 / 1.92 | 0.011 / 1.81 |
| wait | 0.51 / 0.52 | 0.52 / 0.52 | 0.52 / 0.52 | 0.67 / 0.67 |
| walk_to | 0.61 / 0.61 | 0.62 / 0.93 | 0.63 / 1.04 | 0.85 / 1.21 |

Where the time went, p50 ms (player's base):

| Tool | ms | cpu | rcon | lock | lua | rest | tick_wait | rt | speed |
|---|---|---|---|---|---|---|---|---|---|
| area_status#1 | 31.7 | 0.5 | 29.4 | 0 | 27 | 0 | - | 1 | - |
| area_status#2 | 59.3 | 0.6 | 59 | 0 | 57.6 | 0 | - | 1 | - |
| build_plan | 587 | 41.6 | 165.1 | 0.3 | 69.5 | 384.2 | 470.3 | 28 | 3.93 |
| calc_rates | 3.8 | 0.5 | 3.4 | 0 | 0.7 | 0 | - | 1 | - |
| finished | 8.9 | 0.3 | 8.7 | 0 | 5.1 | 0 | - | 1 | - |
| map#1 | 30.3 | 0.5 | 30.1 | 0 | 26.2 | 0 | - | 1 | - |
| map#2 | 25.1 | 0.3 | 24.9 | 0 | 21.4 | 0 | - | 1 | - |
| observe_self | 1.7 | 0.3 | 1.6 | 0 | 0.1 | 0 | - | 1 | - |
| pickup_many | 3077.8 | 84.6 | 475.9 | 3.9 | 74.9 | 2514.7 | 3037.7 | 121 | 4.02 |
| plan_check#1 | 11.2 | 4.8 | 6.7 | 0 | 1.1 | 0 | - | 2 | - |
| plan_check#2 | 61.1 | 37.4 | 22.4 | 0 | 12.7 | 0.1 | - | 4 | - |
| plan_save#1 | 106.6 | 51.4 | 55.3 | 0 | 43.6 | 0.4 | - | 3 | - |
| plan_save#2 | 88.5 | 55.4 | 30.6 | 1 | 19 | 0.1 | - | 3 | - |
| plan_transform | 30 | 13.8 | 16.1 | 0 | 8.1 | 0 | - | 3 | - |
| pollution | 23.8 | 0.3 | 23.6 | 0 | 19.5 | 0 | - | 1 | - |
| power | 7.7 | 0.2 | 7.6 | 0 | 5.2 | 0 | - | 1 | - |
| production | 3.3 | 0.2 | 3.2 | 0 | 0.1 | 0 | - | 1 | - |
| research | 4.2 | 0.2 | 4.1 | 0 | 0.8 | 0 | - | 1 | - |
| route#1 | 71.2 | 15.8 | 56.3 | 0 | 31.8 | 0 | - | 7 | - |
| route#2 | 13.5 | 4.1 | 9.6 | 0 | 1.8 | 0 | - | 2 | - |
| scan | 7.9 | 0.5 | 7.7 | 0 | 4 | 0 | - | 1 | - |
| script_run | 51.6 | 10.7 | 6.3 | 0 | 1.3 | 34.3 | - | 2 | - |
| service | 2686.6 | 71.1 | 396.6 | 2.7 | 44.1 | 2218 | 2682.9 | 107 | 3.96 |
| wait | 511.9 | 14.2 | 76.8 | 0.2 | 3.1 | 420.5 | 507.8 | 22 | 3.94 |
| walk_to | 606 | 13.1 | 84.7 | 1.5 | 3.4 | 494.9 | 604.5 | 26 | 3.86 |

Where the time went, p50 ms (200k):

| Tool | ms | cpu | rcon | lock | lua | rest | tick_wait | rt | speed |
|---|---|---|---|---|---|---|---|---|---|
| area_status#1 | 5.5 | 0.2 | 5.4 | 0 | 1.8 | 0 | - | 1 | - |
| area_status#2 | 106.7 | 0.5 | 106.4 | 0 | 104.7 | 0 | - | 1 | - |
| build_plan | 654.8 | 10.4 | 216.1 | 22.5 | 6 | 415 | 624.7 | 28 | 2.98 |
| calc_rates | 5 | 0.6 | 4.6 | 0 | 0.7 | 0 | - | 1 | - |
| finished | 57.3 | 0.4 | 57.1 | 0 | 55.5 | 0 | - | 1 | - |
| map#1 | 346.2 | 0.8 | 342.5 | 2.4 | 339.1 | 0 | - | 1 | - |
| map#2 | 70.4 | 0.4 | 67.4 | 2.4 | 63.6 | 0 | - | 1 | - |
| observe_self | 1.9 | 0.2 | 1.8 | 0 | 0.1 | 0 | - | 1 | - |
| pickup_many | 660.6 | 8.5 | 214.1 | 22.3 | 7.4 | 427.8 | 650.8 | 23 | 2.93 |
| plan_check#1 | 9.3 | 5 | 4.7 | 0 | 1.4 | 0 | - | 2 | - |
| plan_check#2 | 22.4 | 7.4 | 15.9 | 0 | 3.7 | 0 | - | 4 | - |
| plan_save#1 | 10.9 | 1.9 | 9.2 | 0 | 1.8 | 0 | - | 2 | - |
| plan_save#2 | 18.3 | 6.2 | 7.4 | 2.2 | 1.2 | 0 | - | 2 | - |
| plan_transform | 36 | 18.1 | 17.9 | 0 | 13.3 | 0 | - | 2 | - |
| pollution | 32.8 | 0.3 | 32.7 | 0 | 29.6 | 0 | - | 1 | - |
| power | 32.6 | 0.3 | 32.5 | 0 | 28.4 | 0 | - | 1 | - |
| production | 4.8 | 0.2 | 4.7 | 0 | 0.1 | 0 | - | 1 | - |
| research | 4.1 | 0.2 | 4 | 0 | 0.6 | 0 | - | 1 | - |
| route#1 | 257.8 | 225.2 | 30.4 | 0 | 11.1 | 4.3 | - | 7 | - |
| route#2 | 15 | 3.3 | 8.4 | 2.4 | 2.1 | 0 | - | 2 | - |
| scan | 3.4 | 0.3 | 3.3 | 0 | 0.5 | 0 | - | 1 | - |
| script_run | 53 | 10.7 | 6.9 | 0 | 1.9 | 35.5 | - | 2 | - |
| service | 10.9 | 0.6 | 10.7 | 0 | 0.3 | 0 | 5.7 | 2 | 3.0 |
| wait | 671.9 | 8.6 | 204.8 | 13.8 | 1.3 | 435.4 | 666.7 | 23 | 3.0 |
| walk_to | 850.7 | 10.8 | 270.5 | 28.3 | 1.9 | 552 | 845.4 | 29 | 2.97 |

UPS at speed 4 (target 240), the mod's per-tick cost (ms, average over a 5 s window) and the daemon-like poll (ms per poll):

| Base | UPS idle | UPS run live | mod ms/tick idle | mod ms/tick run live | daemon poll avg / max ms |
|---|---|---|---|---|---|
| player base (3.7k) | 239.7 | 240.2 | 0.0122 | 0.0976 | 5.16 / 58.2 |
| 10k | 239.9 | 240.0 | 0.0252 | 0.1065 | 4.3 / 21.9 |
| 50k | 240.0 | 240.3 | 0.0137 | 0.0566 | 9.16 / 97.2 |
| 200k | 184.9 | 182.1 | 0.0077 | 0.0709 | 29.98 / 363.5 |

### UPS with the game running between commands (after merging master 061b9d0)

Master's pacing keeps the game running while Claude thinks (`pause_while_thinking` false, the
companion's default). `perf_bench.py ups` now starts its run that way and measures three 8 s
windows at speed 4: no run, a run live with no command (Claude thinking, game unpaused), and a
`wait` command running.

| Base | UPS idle | UPS run, thinking | UPS run, command | mod ms/tick idle / thinking / command |
|---|---|---|---|---|
| player base (3.7k) | 240.4 | 239.9 | 238.4 | 0.039 / 0.064 / 0.126 |
| 50k | 240.0 | 239.8 | 239.8 | 0.009 / 0.030 / 0.055 |
| 200k | 238.5 | 239.9 | 239.9 | 0.004 / 0.029 / 0.028 |

While Claude thinks the mod costs 0.03-0.06 ms per tick (mostly `tick_events`: the run's event
watch), under the 0.5 ms target at every size. The same synthetic 200k base (200,122 entities, the
same cells) now reaches 240 UPS where the earlier windows read 182-185. The cause is not pinned
down; the likeliest is machine load (another lane's test server runs on the same machine), so
182 UPS is not a fixed limit of the save. The mod's share was ~0.07 ms of a tick either way.

### Against the targets

- **Zero-tick tools under 1 s at p95 at 200k: met.** The slowest is the whole-map `map` at
  0.39 s (its Lua); every planning tool is under 0.31 s (route across the base, A* in Python),
  most under 0.05 s. On the player's base: plan_save 16 s -> 0.1 s, plan_transform 4.6 s -> 0.03
  s, route 22.8 s -> 0.07 s, plan_check 10.6 s -> 0.06 s, observations 0.15-0.39 s -> 0.002-0.06 s.
- **Actions at most ticks / speed + 0.3 s: met where the game reaches speed 4.** `wait` 120 ticks:
  0.51 s (0.5 s of game time at speed 4); walk_to, service, pickup_many, build_plan now run at
  3.9-4.0x effective speed on the player's base (`speed` column; was 2.6-3.8x), `ms - tick_wait`
  is 2-120 ms (build_plan by name reads the plan's ground before and after). At 200k buildings
  the game itself reaches only 3.0x (182 UPS, with or without the mod's run): actions there take
  ticks / 3 / 60 s, as fast as the game runs; the mod's part of a tick is ~0.07 ms of the
  game's ~5.5 ms.
- **The mod's per-tick overhead under 0.5 ms at 200k: met** (0.008 ms idle, 0.07 ms with a command
  running, averages; the run-live window includes the run's one pole lookup).
- **The daemon's poll**: ~5 ms on average (was ~220 ms); its longest waits are behind a tool's
  long command on the shared connection (the whole-map `map` at 200k: 0.36 s).

### Regression tests

- `companion/tests/test_perf_budget.py` (normal suite, fake game, <1 s): 100 round trips under
  1 s (no quiet period), a tool call's `perf` field, plan_check and route in a dense world within
  CPU budgets and without block splitting.
- `companion/tests/test_perf.py`: the perf field's bookkeeping, the mod's `_lua` field, ap_perf's
  reply, the percentiles call_report prints.
- `tests_lua`: `ap_tiles` returns a dense block whole and is cut over its cap; the pole lookup
  happens only when poles change.
- `companion/tests_ingame/test_ingame_perf.py` (opt-in: `AUTOPILOT_INGAME_PERF=1`, about a minute
  on the test server): the benchmark with the budgets above.

## Token cost per call (measured, cuts not applied)

Source: the four latest long runs in `~/.local/share/claude-autopilot/runs` (2026-12-09/10):
`system-prompt.md`, the tool definitions as the MCP server lists them (`list_tools`), the
timeline's `result_bytes`, and from `transcript.jsonl` only the usage numbers, block types,
tool names and byte sizes (no message text read). A block's cost is its bytes times the API
calls after it that re-read it, up to the next compaction (a context drop); bytes convert to
tokens by the measured ratio (history tokens / weighted bytes).

### What the context is made of

The 62M session is run `20261209T232144Z-run-1102703-1`: 506 tool calls but 333 API calls
(Claude often calls tools in parallel), 62.2M cache-read tokens, 0.61M cache-write, two
compactions. So a call reads **189k tokens on average, not 80k**: the context starts at 39k and
grows to 300-365k before Claude Code compacts it.

| Run | API calls | cache read | fixed per call | context p50 / p95 / max | compactions |
|---|---|---|---|---|---|
| 1102703 (the 62M one) | 333 | 62.2M | 39.3k | 190k / 339k / 365k | 2 |
| 1364371 (latest) | 180 | 29.3M | 39.3k | 157k / 280k / 300k | 0 |
| 281843 | 356 | 53.5M | 31.5k | 114k / 329k / 366k | 1 |
| 155425 | 306 | 46.0M | 28.6k | 138k / 337k / 366k | 1 |

Share of all tokens read in the 62M run (history weighted by how many later calls re-read it;
measured 0.33-0.37 tokens per byte):

| Part | share | tokens |
|---|---|---|
| Fixed part, every call (39.3k): 52 tool definitions 80 KB ~22-28k, our system prompt 16.8 KB ~5-6k, Claude Code's own rest ~5-12k | 21% | 13.1M |
| History: tool results | 43% | 27.3M |
| History: Claude's thinking blocks | 26% | 16.3M |
| History: tool_use inputs (plans, scripts) | 8% | 5.3M |
| History: other (text, the first user message) | 1% | 0.9M |

Results that cost most (share of the whole run's tokens):

| Result | 62M run | latest run | 281843 run | calls / p50 / max bytes (4 runs, 934 calls) |
|---|---|---|---|---|
| area_status | 11.6% (7.3M) | 15.3% (4.5M) | 5.3% | 99 / 2819 / 7648 |
| build_plan | 8.6% (5.4M) | 2.5% | 4.3% | 80 / 2652 / 19262 |
| scan | 2.0% | 9.6% (2.9M) | 5.2% | 48 / 2581 / 6232 |
| plan_show | 2.5% | - | 2.8% | 23 / 2344 / 8082 |
| script_run | 2.1% | - | - | 39 / 719 / 6276 |
| walk_to | 0.8% | 1.2% | 6.1% | 90 / 269 / 755 |
| craft | - | - | 6.0% | 40 / 361 / 525 |
| mine_area, can_place, entity, finished, map, service | 1-2% each | | | |

Tool definitions (bytes as listed to Claude: name, description, input schema): 52 tools, 80.0 KB;
descriptions 35.3 KB, input schemas 41.6 KB of which parameter descriptions 18.5 KB, pydantic
`title` fields 4.3 KB (241), `anyOf` with null for optional parameters 3.5 KB (122),
`additionalProperties: false` 2.4 KB. Largest: script_save 4.2 KB, script_run 3.9, plan_check
3.9, service 3.6, map 3.3, build_plan 3.3, plan_rates 2.9, route 2.8, calc_rates 2.5, plan_tile
2.3, plan_transform 2.2, place 2.2, wait 2.1, place_line 2.1, craft 2.1 (17 tools over 1.5 KB:
46.9 KB). Never called in those 934 calls: plan_rates, calc_rates, plan_tile, plan_footprint,
craft_cancel, calc_research, script_delete, plan_delete (11.7 KB), cancel and continue_command.

### Cuts, with estimated savings (for the 62M run; not applied)

| # | Cut | per call | run tokens saved |
|---|---|---|---|
| 1 | Compact earlier (context 300-365k now): a ~150k threshold, or a fresh session from the notes when the context passes it, roughly halves the average context | ~90k | ~25-30M (40-45%) |
| 2 | area_status: no per-entity repeats (group identical status, counts not lists, drop fields Claude asked nothing about), cap ~1.5 KB | | ~3.5M (6%) |
| 3 | build_plan result: counts plus failures only (not one line per entry), cap ~1 KB | | ~3.5M (6%) |
| 4 | scan: group by name with counts and a bounding box instead of positions, cap ~1.5 KB | | 0.6M here, 1.5M (5%) in the latest run |
| 5 | Trim descriptions of the 17 tools over 1.5 KB by a third (examples and repeated rules belong in the system prompt once) | ~4.2k | 1.4M (2.2%) |
| 6 | Drop the 8 never-called tools from the default set (calculators behind one `calc` tool or an option) | ~3.3k | 1.1M (1.8%) |
| 7 | Schemas: drop pydantic `title`s, `additionalProperties`, null `anyOf` (plain optional) | ~2.8k | 0.9M (1.5%) |
| 8 | plan_show, script_show, plan_list, notes_read, finished: page or summarise above ~2 KB | | ~1.5M (2.5%) |
| 9 | walk_to / craft / pickup results: no echo of the arguments, ~150 bytes | | 0.3M here, 1.5M (3%) in run 281843 |
| 10 | System prompt 16.8 KB trimmed by a quarter | ~1.1k | 0.4M (0.6%) |

Thinking blocks (26%) are Claude's own and stay in the history; a lower thinking budget would
cut them but costs play quality, so it is not listed as a cut. Cuts 2-10 together save about
13-15M of 62M (~22%); with cut 1 the run would read roughly half of what it read.

### Cuts applied (lane B, 2026-12-10)

Measured on the bytes Claude receives (tool definitions as `list_tools` returns them; results
re-shaped from the recorded results of the six latest runs, game data unchanged).

| Cut | Before | After |
|---|---|---|
| 1 Compaction | Claude Code's default (context grew to 300-365k) | `--autocompact 150000` on every launch (`AUTOPILOT_AUTOCOMPACT_TOKENS`, 0 = off). Found in `claude --help` of 2.1.340: `--autocompact <auto\|tokens>`, minimum 100k (also env `CLAUDE_CODE_AUTO_COMPACT_WINDOW`). Not run against a real Claude (rules), so the actual compaction point is unverified. |
| 4 Tool definitions (53 tools, incl. six new `since` parameters) | 81,316 bytes | 65,770 bytes (-19%): schemas without `title`, `additionalProperties`, `default: null` and null `anyOf`; the 8 never-called tools have one-line descriptions; `Plan` and `Inputs` parameter text shortened |
| 3 area_status (97 calls) | median 3,467 / mean 3,959 / max 7,875 | median 1,631 / mean 1,576 / max 3,089 (problems grouped by name and state with `at: [[unit, x, y]]`, 12 machines and 5 belt runs listed, totals kept, area not echoed) |
| 3 build_plan inline (17 calls) | median 1,133 / mean 1,514 / max 6,721 | median 611 / mean 839 / max 2,624 (counts, `built_by_name`, `remaining_by_name`, first 10 failures; `built` lists machines only; belts, pipes and poles counted) |
| 3 scan (3 calls) | median 1,627 / mean 3,042 / max 6,230 | median 1,444 / mean 1,606 / max 2,225 (entities grouped by name, 5 nearest each; with `types` the full list) |
| 3 walk_to / craft / pickup | 269 / 392 / 289 median | 135 / 238 / 207 (started, path_found, finished events and echoed recipe, count, queued dropped) |
| 2 Change-only observations | n/a | `since: <snapshot>` on area_status, scan, map, production, power, entity: an unchanged result is about 100 bytes; changed results carry added / removed / changed and an `unchanged` count; missing or stale ids return the full result with `full: true`. Companion memory: last full result per (tool, arguments), 24 keys, 60 KB each. |
| 3 Paging | plan_show 8 KB, script_show 8 KB, notes_read whole, finished 80 machines | 4 KB, 5 KB, 8,000 characters (`from_char`), 20 machines |

Not measured here: the effect of `since` (it depends on how often Claude uses it) and the real
compaction point.
