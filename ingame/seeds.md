# Map seeds

Chosen 2026-12-08 (Factorio 2.1.25, Space Age installed, Nauvis) for Task 1 of
`docs/archive/superpowers/plans/2026-12-08-hand-play.md`: iron ore, copper ore, coal, stone and trees
within ~60 tiles of spawn, water within ~100, no enemy base within ~400.

## Map settings: default, but **Starting area 300%**

With default map settings no candidate qualified: across 7 seeds (1234567, 1001, 2024, 31337,
424242, 777777, 98765) the nearest spawner was 151–245 tiles from spawn. A 300% starting area
(`"starting_area": 3`, `ingame/map-gen-settings.json`) moved every enemy base out to ~450+ tiles
and **left the starting resources, trees and water exactly where they were** (same nearest
positions and counts for 424242 and 98765 at 100%, 200% and 300%). At 200% enemies were still at
302–356 tiles.

## Test server: seed **424242**

`ingame/harness.py` uses it by default with `ingame/map-gen-settings.json` (override:
`AUTOPILOT_MAP_SEED=… ` or `harness.py start --seed …`). Around spawn (0, 0):

| what | nearest (tiles) | at | within 60 tiles |
|---|---|---|---|
| iron ore | 28.3 | (20.5, 19.5) | 710 ore tiles |
| copper ore | 36.9 | (-28.5, 23.5) | 404 |
| stone | 33.0 | (5.5, -32.5) | 161 |
| coal | 53.9 | (23.5, -48.5) | 94 |
| trees | 46.5 | (19.2, -42.4) | 82 trees |
| rocks | 33.0 | (20.4, 25.9) | 6 |
| water | 43.1 | (-35.5, -24.5) | |
| enemy spawners / worms | 471 / 468 | (-90.5, 462.5) | none within 400 |

No crude oil or uranium within 400; no cliffs within 300.

## Player-client runs: seed **98765**

New game → Freeplay → Map seed `98765`, everything default except **Starting area 300%**.

| what | nearest (tiles) | at | within 60 tiles |
|---|---|---|---|
| iron ore | 27.6 | (-10.5, 25.5) | 894 ore tiles |
| copper ore | 44.0 | (-41.5, 14.5) | 253 |
| stone | 38.5 | (-37.5, -8.5) | 288 |
| coal | 53.7 | (-37.5, 38.5) | 53 |
| trees | 44.4 | (42.9, -11.1) | 44 trees |
| rocks | 25.4 | (-20.0, -15.7) | 4 |
| water | 44.8 | (37.5, 24.5) | |
| crude oil | 245.5 | (-84.5, -230.5) | |
| enemy spawners / worms | 449 / 450 | (-422.5, -150.5) | none within 400 |

These numbers are from a map made by `factorio --create --map-gen-seed 98765 --map-gen-settings
ingame/map-gen-settings.json`; a map made in the game's New game screen with the same seed and
settings should match (the controller checks spawn surroundings on the first player-client run).

## How measured

`autopilot-devtools`' `dev_survey {radius = 400}` (test tooling): generates the chunks around
spawn, then counts with `find_entities_filtered` / `find_tiles_filtered`: resources by name
(ore tiles, total amount, nearest), trees, rocks (`simple-entity`), `unit-spawner`s, enemy
`turret`s (worms), nearest water tile. Enemy distances for the two chosen seeds were rechecked
with radius 800. Each candidate: a fresh harness map per seed, one survey, harness stopped.

| seed | iron | copper | coal | stone | trees (nearest / within 60) | water | spawner at 100% |
|---|---|---|---|---|---|---|---|
| 1234567 (old) | 47.7 | 52.8 | 72.8 | 58.4 | 64.5 / 0 | 47.6 | 237 |
| 1001 | 37.7 | 64.0 | 42.4 | 42.4 | 46.5 / 114 | 57.5 | 187 |
| 2024 | 29.7 | 60.5 | 67.5 | 48.2 | 86.9 / 0 | 45.0 | 151 |
| 31337 | 18.4 | 54.9 | 32.1 | 33.3 | 51.5 / 14 | 48.1 | 245 |
| 424242 | 28.3 | 36.9 | 53.9 | 33.0 | 46.5 / 82 | 43.1 | 214 |
| 777777 | 24.1 | 70.5 | 50.8 | 34.7 | 55.0 / 18 | 52.5 | 183 |
| 98765 | 27.6 | 44.0 | 53.7 | 38.5 | 44.4 / 44 | 44.8 | 178 |

424242 has the most trees close by of those that fit; 98765 is the runner-up.
