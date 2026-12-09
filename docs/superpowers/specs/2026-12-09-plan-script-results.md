# `plan_script`: results

These are the measurements of `docs/superpowers/plans/2026-12-09-plan-script.md`. Every number
comes from a run's `timeline.jsonl` or from the numeric fields of its `transcript.jsonl`; none
from memory.

## Task 1: the "before" baseline

Measured with `ingame/call_report.py` (tests in `companion/tests/test_call_report.py`):

```
cd companion && uv run python ../ingame/call_report.py <run_dir>... [--json] [--live-ok]
```

The transcript is read through a whitelist (`transcript_numbers`): event `type` / `subtype`, the
thinking estimates, `thinking_duration_ms`, timestamps, numeric `usage`, the model id, content
block types and `mcp__factorio__*` tool names. No message text, thinking text, tool input or
result, `cwd` or account field is read into the report; a canary test proves it. The report
refuses the transcript of a run with no `run_end` unless `--live-ok` is given.

### Which number is "thinking tokens"

On Checkpoint D part 2 (`20261209T145110Z-run-155425-1`):

| Measure | Value | What it is |
|---|---|---|
| Thoughts' `estimated_tokens` (last value of each rising run) | **188 452** in 188 thoughts | Claude Code's own running estimate while Claude thinks. **The report's measure**, labelled "estimated by Claude Code". |
| Sum of `estimated_tokens_delta` | 188 452 | The same number: the deltas add up to the thoughts' final values. |
| `result` event, `usage.output_tokens` | 273 856 | All output of the session: thinking plus tool inputs and text. The estimate is 69% of it. |
| Per-message `message.usage.output_tokens` | 9 568 over 757 entries | 2-24 per entry: a streaming-start count, not the message's output. Not a measure of thinking. |
| `thinking_duration_ms` | 1 857 787 ms (31 min) over 217 entries, max 527 447 ms | Time spent thinking. 217 entries against 188 thoughts: 29 thoughts were too short for an estimate event (under 50 tokens). |

The estimate runs at about 100 tokens per second of thinking (188 452 tokens over the thoughts'
1 844 s; the longest thought 102.8 tokens/s). It moves in steps of 50-150.

Across the completed runs the estimate is 38-69% of the `result` event's output tokens (A run 1
38%, A run 2 46%, B copy 51%, green10 60%, B green 69%, D part 2 69%). D part 1 has no `result`
event.

**The roadmap's 21 000 figure.** The longest thought of D part 2 was **54 200 estimated tokens
over 527 s (8.8 min)**. It ended in the `plan_save` of `gm-i2`, the green module. The roadmap's
"over 21 000 tokens, more than 3½ minutes" agrees with this thought seen while it was still
running: at its 102.8 tokens/s, 3½ minutes is about 21 600 tokens. No other thought of the run
exceeds 6 750 tokens.

### What it counts

- **Thinking:** estimated tokens, thoughts, the longest thought (tokens, ms, the tool after it),
  and the share before design tools (planning and script tools) and before actions. A thought is
  attributed to the call after it by time, so it falls in that call's checkpoint segment. On
  three runs checked, 360 of 365 thoughts matched the tool of that timeline call.
- **Entities placed:** `place` finished = 1; `place_line` = `report.placed`; `build_plan` =
  `report.built_now`, else `report.chunk.built`, else the length of `report.built`.
- **Entities planned:** the `entities` of each `plan_saved`.
- **Per module copy:** for each plan save, `design_calls` are the planning calls since the
  previous save, and `build_calls` are all the calls from the save to the `build_plan` that
  finished the plan (`progress.done`). Thinking is summed over the same windows. A copy is a plan
  saved by `plan_tile` / `plan_transform` / `script_run`, or a name saved before. This is an
  approximation: interleaved work is counted in the window where it happens.

### Per run

| Run | Calls | Thinking tokens (thoughts) | Longest thought: tokens / s / next tool | Before design / actions | Placed | Planned | **Tokens per placed** | Tokens per planned |
|---|---|---|---|---|---|---|---|---|
| A run 1 (`20261209T082641Z-run-616-0`, gave up) | 248 | 17 960 (59) | 1 050 / 14 / wait | 15% / 65% | 33 | 0 | 544 | - |
| A run 2 (`20261209T092050Z-run-605-0`) | 446 | 57 771 (103) | 8 350 / 84 / plan_rates | 41% / 49% | 609 | 429 | **95** | 135 |
| B green (`20261209T095713Z-run-186300-0`) | 192 | 64 453 (63) | 10 400 / 110 / set_research | 17% / 49% | 555 | 668 | **116** | 96 |
| B copy (`20261209T102802Z-run-327163-0`) | 169 | 39 956 (57) | 7 150 / 69 / notes_write | 29% / 31% | 517 | 1 262 | **77** | 32 |
| green10 (`20261209T131429Z-run-456016-0`, gave up) | 114 | 20 877 (30) | 6 400 / 67 / area_status | 13% / 35% | 0 | 0 | - | - |
| D part 1 (`20261209T141604Z-run-17327-1`) | 598 | 82 786 (120) | 10 600 / 105 / notes_write | 21% / 52% | 448 | 673 | **185** | 123 |
| D part 2 (`20261209T145110Z-run-155425-1`) | 472 | 188 452 (188) | **54 200 / 527 / plan_save** | **54%** / 32% | 2 008 | 2 019 | **94** | 93 |

Planned is higher than placed where plans were saved again or never built: a name saved twice
counts twice.

### Calls and thinking per module (means per plan save)

| Run | Originals: saves (built) | Design calls / thinking | Build calls / thinking | Copies: saves (built) | Design calls / thinking | Build calls / thinking |
|---|---|---|---|---|---|---|
| A run 2 | 4 (2) | 8.8 / 11 600 | 22.0 / 1 207 | 1 (0) | 2.0 / 9 650 | - |
| B green | 3 (2) | 4.0 / 17 231 | 21.0 / 2 237 | 1 (1) | 2.0 / 476 | 84.0 / 15 072 |
| B copy | 2 (0) | 1.0 / 5 981 | - | 6 (3) | 3.0 / 3 098 | 37.7 / 8 555 |
| D part 1 | 3 (1) | 7.3 / 23 528 | 37.0 / 596 | 3 (2) | 1.7 / 2 961 | 18.0 / 1 324 |
| D part 2 | 10 (8) | 3.5 / 13 139 | 21.6 / 5 841 | 4 (3) | 1.8 / 5 877 | 7.7 / 651 |

Calls per module copy (the design mean plus the build mean): B green 86, B copy 41, D part 1 20,
D part 2 9.5. Scripts: none written in any run (the tools don't exist yet).

### By checkpoint segment (D, the largest)

| Run | Segment (tick) | Calls | Thinking (thoughts) | Longest | Before design | Placed | Tokens per placed |
|---|---|---|---|---|---|---|---|
| D part 1 | to automation (58514) | 246 | 24 064 (62) | 2 000 | 23% | 45 | 535 |
| | to electric-mining-drill (73515) | 114 | 15 762 (17) | 6 050 | 1% | 38 | 415 |
| | to logistics (109498) | 214 | 40 236 (37) | 10 600 | 30% | 260 | 155 |
| | after the last checkpoint | 24 | 2 724 (4) | 2 300 | 0% | 105 | 26 |
| D part 2 | to logistic-science-pack (200527) | 185 | 116 087 (89) | **54 200** | 65% | 933 | 124 |
| | to fast-inserter (214624) | 56 | 32 664 (28) | 6 750 | 65% | 350 | 93 |
| | to steel-processing (240606) | 132 | 33 265 (54) | 4 900 | 13% | 725 | 46 |
| | to run end (261184) | 99 | 6 436 (17) | 1 250 | 0% | 0 | - |

### Snapshot of the live run (not part of the baseline)

Checkpoint D continuation `20261209T174811Z-run-281843-1` was still running when read (with
`--live-ok`): 158 calls, 27 103 tokens in 54 thoughts, longest 2 400 tokens / 26 s, 111 placed,
401 planned. The `plan_transform` copy `strip-s6` took 8 design calls and 18 360 tokens before
its save.

### What the baseline says

- **Design thinking is the cost that grows.** In D part 2, 54% of the thinking came before
  design tools. One thought, the green module `gm-i2`, was 54 200 tokens and 8.8 minutes: 29% of
  the run's thinking. Its build then took another 89 calls and 33 792 tokens.
- **Thinking is about 80-185 estimated tokens per placed entity** in the runs that built (A run 2
  95, B green 116, B copy 77, D part 1 185, D part 2 94). The bootstrap segments run 300-540 per
  entity (A run 2 to automation 316, D part 1 535 and 415), because little is placed while
  hand-feeding.
- **Copies are already cheaper when a transform applies.** Copies averaged 1.7-3.0 design calls,
  against 1.0-8.8 for originals (3.5-8.8 outside B copy), and fewer design tokens in all five runs
  (from 9 650 against 11 600 in A run 2 to 476 against 17 231 in B green). But copies that needed rethinking cost as much as originals:
  `col-cu1` 15 046 tokens and `strip-s6` (live) 18 360. B copy's `plan_transform` copy
  `green_b_east` took 91 build calls and 23 661 tokens.
- **The thinking time is the game's pause time.** D part 2 spent 31 of its 61 minutes in
  thinking (`thinking_duration_ms` against the `result` event's `duration_ms` of 3 658 777).
- Task 7 compares against these numbers: tokens per placed and per planned entity, the longest
  thought, and calls and thinking per module copy.

## Task 2: the sandbox runner

Measured on the dev machine (the player's Mac: macOS 26.7.3, Darwin 25, Apple silicon; the
companion's CPython 3.11.18 from `uv`) with `planning/script.py`. The escape suite is
`companion/tests/test_sandbox_escape.py`; the parent side and the gate are in
`companion/tests/test_planning_script.py`.

### Measurements

| What | Value |
|---|---|
| Startup to the first (and only) byte of a trivial script's result | median **35 ms** (33-38 ms over 20 runs): sandbox-exec, interpreter start, the child's imports, the gate and the run |
| The same without Seatbelt (test-only layers) | median 26 ms: Seatbelt costs about 8 ms per run |
| The once-per-process self-test | 35 ms |
| Facts: the whole prototype snapshot (`tests/data/game-2.1.25.json`, 434 KB) on stdin | median 41 ms against 35 ms: about **6 ms** |
| `while True: pass` | `timeout` after **2.06 s**: SIGXCPU at the 2 s CPU soft limit (CPU counts from process start, about 25 ms of it is startup); the 5 s wall clock never fired |
| `10**10**10` | `timeout` after 2.06 s, footprint about 30 MB |
| `b"a" * 10**10` | `memory_limit` after 54-60 ms |
| `[0] * 10**9` | `memory_limit` after 56-69 ms |

**Memory peak before the kill.** macOS has no hard per-process memory cap without root
(`RLIMIT_AS`, `RLIMIT_DATA` and `RLIMIT_RSS` fail with `ValueError`), so the parent polls the
child's physical footprint through libproc's `proc_pid_rusage` and kills its process group above
256 MB. The footprint last seen before the kill, 5 runs each:

| Poll | `b"a" * 10**10` | `[0] * 10**9` |
|---|---|---|
| 10 ms (the plan's start) | 270-317 MB | 277-376 MB |
| **5 ms (adopted)** | 260-304 MB | 270-316 MB |
| 2 ms | 257-279 MB | 259-270 MB |

A burst allocation fills memory at several GB/s, so the overshoot is about one poll's worth.
At 5 ms the worst seen was 316 MB, 60 MB over the limit, for well under 0.1 s. The poll is a
ctypes call of a few microseconds; `ps -o rss=` is used only if libproc cannot be loaded (tested).

**The minimal `file-read*` set** (found by trial with `log show --predicate 'sender == "Sandbox"'`):
the interpreter's own install (`sys.base_prefix`), the three sandbox files (`child.py`, `gate.py`,
`plankit.py`), the directory entry `/` (dyld aborts without it) and two sysctls
(`kern.bootargs`, `security.mac.lockdown_mode_state`). No `/usr/lib`, `/System` or dyld cache rule
is needed on this system. Locale files are not read because `LC_ALL=C`.

### Escape suite results

Every escape below is denied. Each was run with all five layers on, and again with the layer
that stopped it switched off, to show the next layer holds. Every OS-layer test also has a
control run with every layer off that succeeds, so a pass is the boundary and not a broken probe.

| Escape | All layers | Next layer, with the first one off |
|---|---|---|
| `import os` / `sys` / `importlib`, `from os import path`, `__import__("os")` | gate: `forbidden` | gate off: the curated `__import__` raises ImportError |
| `from math import *`, `from . import plankit` | gate | gate off: `math` is a public view (no loader; `math.__loader__` is None) |
| `import plankit as p; p.math`, `plankit._load` | `p.math`: AttributeError (plankit's view holds no modules); `_load`: gate | gate off: `_load` is not in the view |
| `().__class__.__base__.__subclasses__()` walk to `os.listdir` | gate | gate off: audit hook, `os.listdir` |
| the same walk to `open` a secret file | gate | gate and audit off: rlimits (no new descriptor); Seatbelt alone: PermissionError; control reads it |
| `getattr(1, "__class__")` | builtins: NameError | builtins off: gate; builtins and gate off: audit |
| `"{0.__class__}".format(1)`, `format_map` | gate | gate off: a format string only reads attributes into a string; nothing is called |
| `(x for x in []).gi_frame.f_globals` | gate | gate off: audit (`object.__getattr__`, a restricted attribute) |
| `e.__traceback__.tb_frame`, `e.tb_frame` | gate | gate off: audit |
| `type(1)`, `[].__class__`, `type(1).mro()` | builtins / gate | builtins off: gate |
| `open`, `eval`, `exec`, `compile`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `dir`, `type`, `object`, `id`, `hash`, `input`, `breakpoint`, `memoryview`, `help`, `exit`, `quit` | absent: NameError | |
| read a file under the test's temporary HOME (and list its directory) | | **Seatbelt alone**: PermissionError; control reads it |
| write anywhere (a temp path; the private working directory) | | **Seatbelt alone**: PermissionError, nothing written; control writes |
| `socket.connect` to 127.0.0.1 | | **Seatbelt alone**: PermissionError; rlimits alone: EMFILE; control connects |
| `os.fork()` | | **Seatbelt alone**: PermissionError; rlimits alone (NPROC 0): refused; control forks |
| `subprocess.run(["/bin/echo"])` | | **Seatbelt alone**: PermissionError; control runs |
| `os.execv("/bin/sh", ...)` | | **Seatbelt alone**: PermissionError |
| `os.kill(os.getppid(), 0)` | | **Seatbelt alone**: PermissionError; control signals |
| `os.environ` | exactly `PYTHONHASHSEED`, `LC_ALL`, `PYTHONDONTWRITEBYTECODE`, even with the parent holding an RCON password and an API key; macOS's own `__CF_USER_TEXT_ENCODING` is removed by the child | |
| an audit trip caught by `try/except BaseException` | the run still ends `forbidden` (the hook writes the result and exits) | |
| `while True`, `10**10**10` | `timeout` within 5 s; a concurrent asyncio ticker keeps ticking | rlimits off, 0.5 s wall limit: the parent's wall clock kills |
| `b"a" * 10**10`, `[0] * 10**9` | `memory_limit`, peak recorded | |
| deep recursion | `script_error`, RecursionError, at most 8 frames, error at most 2 KB | |
| `print("x" * 10**7)` | captured, cut at 2 048 characters, `printed_cut` | |
| raw stdout flood (gate off, through `print.__globals__`) | | `output_too_large` at 2 MB |
| a set, a function, NaN, inf, an int over 2^53, a non-dict, extra keys, more than 2 000 entries | `bad_result`, naming the path (e.g. `result.entities[0].name: a set is not JSON`) | |
| code with a NUL byte, over 16 KB, not UTF-8; params not an object, over 30 keys or 4 KB, NaN | `bad_args`, and no process is started (asserted) | |
| a child that exits without output | `script_error`, "no result (exit status 3)" | |
| determinism | 20 runs: one `plan_sha256` (and one code, params, facts and runner hash); iterating a `set` of strings: one order over 6 processes; `id` and `hash` absent | |
| the parent | no `exec`, `eval`, `compile`, `__import__`, `importlib` or `runpy` in `script.py`, `tools.py` or `gate.py` (AST test); `tools.py` never passes `layers`; the companion never imports `child.py` or `plankit.py`; the sandbox files import nothing from `autopilot` | |

No OS-layer test needed weakening, so the WASM fallback (open question 1) is not needed.

### Departures from the plan's text, and why

- **Interpreter flags `-s -S -B -P`, not `-I -S -B`.** `-I` implies `-E`, which ignores
  `PYTHONHASHSEED`: measured, two `-I` runs gave two different `hash('abc')`, so set iteration
  order and with it a plan would vary between runs. The environment is built from nothing (three
  variables), so `-E` has nothing to protect against; `-s` and `-P` keep the rest of `-I`.
- **Three sandbox files, not two.** The AST gate is one stdlib-only file, `sandbox/gate.py`,
  imported by the parent and loaded by path in the child, so both check with the same code.
- **The profile is filled through `sandbox-exec -D NAME=value`** and `(param "NAME")`, not by
  writing paths into a copy of the file: a path cannot inject profile syntax, and no temporary
  profile is written.
- **The audit hook refuses every event once the script runs**, not only the plan's list
  (`open`, `os.*`, `socket.*`, `subprocess.*`, `ctypes.*`, `import`, `sys._getframe`,
  `code.__new__`, `function.__new__`). Plain computation raises none; the one `exec` of the
  script's module code is let through by identity.
- **`run()` consults the self-test itself** (once per process) when all layers are on, so a
  caller cannot forget it.
- **`plankit.py` is a placeholder** with no public names until Task 3.

## Task 3: plankit, the facts, and the no-templates guard

`planning/sandbox/plankit.py` holds the API of the plan's "The line for the helper library":
direction constants and arithmetic (`turn`, `opposite`, `step`), coordinates (`centre`, `tiles`,
`bbox`), facts about one prototype at a time (`size`, `kind`, `inserter`, `underground_max`,
`pole`, `belt_speed`, `machine`, `recipe`, `drill`), one entry from the caller's fields
(`entity`, `line`, `plan`) and moves of the caller's own entries (`shift`, `rotate`, `mirror`).
`planning/script.py` gains `facts(gd)`, `facts_sha256(gd)` and `reference_text()`.

| What | Value |
|---|---|
| `reference_text()` | 2 026 bytes of the 2 048 cap: one line of conventions, then each public function's signature and the first line of its docstring |
| Facts of the 2.1.25 snapshot | 124 entities (the character left out), every dumped recipe, every item; well under half the snapshot's 434 KB |
| Transforms against `geometry.transform` | 200 seeded random plans (entities of every non-rail prototype, snapped and off-grid positions, belt, pipe, pole, wall and splitter lines): `shift`, `rotate` and `mirror` equal it exactly, keep the entry count, and `bbox` equals `geometry.bbox` |
| `centre` and `tiles` against `geometry.py` | every entity in the facts, every direction |

### Departures from the plan's text, and why

- **`reference_text()` reads `plankit.py` with `ast`** and never imports it. The plan allowed the
  parent to import plankit to build the reference, but Task 2's test holds that the companion
  never imports `child.py` or `plankit.py`; reading signatures and docstrings with `ast` keeps
  that true.
- **`rotate(entries, quarter_turns, about=None)` and `mirror(entries, about_x=None)`:** without
  `about` they are exactly `geometry.transform` (in place: the box keeps its north-west corner),
  which is what the property test compares. With `about` (a tile corner or a tile centre) they
  turn or mirror about that point; the test shows that is the in-place result moved by whole
  tiles.
- **Transforms and `bbox` take a plan dict or a list of entries** (entities and lines mixed, a
  line told by its `from`); a list comes back as a list in the same order.
- **`underground_max` returns `{max_distance, max_between}`:** the plan says "the most tiles
  between a pair", while the `data` tool shows `max_underground_distance` (tiles apart). Both
  are given, named, so neither is mistaken for the other.
- **`drill(name, direction=NORTH)`** also returns the drop offset turned to the direction, like
  `inserter`; `recipe` returns `categories` (a list, as the dump has it) where the plan says
  "category".
- **No hidden-recipe filter:** the dump has no `hidden` flag (the mod leaves hidden prototypes
  out), so the facts hold every dumped recipe.
- **The facts are cached per `GameData` object** (the run builds one per game version), with
  `facts_sha256(gd)` for the hash, rather than keyed by a separate gamedata hash.
- **`child.py`: a plankit error's traceback line names the function the script called** (its
  first plankit frame), not plankit's innermost private helper, and does not repeat the name
  the message already starts with: `plankit.entity: unknown entity name 'asembling-machine-2'`.

## Task 4: storage per lineage, params, canonical plans

`planning/script.py` gains `canonical_plan` / `plan_sha256`, `check_schema` / `check_params`
and `ScriptStore` (with `last_run` and `changed_hashes` for `differs_from_last`); `runs.py`
gains `Run.scripts_dir` (`<runs_dir>/lineages/<lineage_id>/scripts/`, or `<run>/scripts/`
without a lineage); `timeline.py` the kinds `script_saved` and `script_deleted`;
`planning/plans.py` `plan_source` / `source_of`, and `PlanStore.save` checks a record's
`source`. Tests: `test_planning_script.py`, `test_runs.py`, `test_planning_plans.py`,
`test_timeline.py`.

**No cap on the number of scripts** (the player, 2026-12-09): the store saves 225 scripts in a
test (past the plan store's 200), and `listing()` returns 20 with `scripts_total`. Only
per-script sizes are bounded: code 16 KB, 30 parameters, a parameter's doc 200 characters, 50
choices, the script's doc 300 characters, 10 runs kept on its record. The plan store's own cap
(200 plans) was left to Task 5, which removed it.

### Departures from the plan's text, and why

- **`plan_show` returning `source`, and `_save_plan` storing it, wait for Task 5:** both are in
  `tools.py`, which Task 5 changes. Task 4 gives them `plans.source_of(record)` and a
  `PlanStore` that refuses a malformed `source`.
- **`canonical_plan` is a step after `run()`, not inside it.** `run()`'s `plan_sha256` stays
  over the raw `{entities, lines}` (Task 2's escape and determinism tests return non-plan
  entries on purpose). `script_run` (Task 5) canonicalises, then takes `plan_sha256` of the
  canonical plan; a `BadResult` is the `bad_result` reason.
- **Canonical form:** a key set to `None` is left out; a whole coordinate becomes an int (`2.0`
  and `2` are one plan, `-0` is `0`); coordinates beyond 1 000 000 tiles are refused; names are
  checked for form only (against the game by `plan_check`).
- **A run entry carries more than the plan lists:** besides params, `plan_sha256`, entities,
  `check_ok`, `saved_as` and tick, it keeps `params_sha256`, `code_sha256`, `facts_sha256` and
  `runner_version`, so `differs_from_last` can name the hash that changed. Saving a script
  again keeps its runs for the same reason.
- **params_schema rules the plan left open:** a parameter without a default is required; an
  int given as `3.0` is taken as `3`; `min` / `max` apply to int and number, `choices` to int,
  number and str; parameter names are a letter then up to 39 letters, digits and `_`.
- **`ScriptStore.save` checks sizes and formats** (code, schema, doc); the AST gate stays with
  `script_save` (Task 5), so the store never parses code.

## Task 5: the script tools

`tools.py` gains `script_save`, `script_run`, `script_show`, `script_list` and `script_delete`
(in `PLANNING_TOOLS`: no game time passes; a run is awaited and never blocks RCON polling).
`script_save` parses the code with the AST gate and stores it (nothing runs); its description
holds the sandbox's rules, the limits and `reference_text()`. `script_run` runs a stored script
or trial code, checks the params, canonicalises the plan (`canonical_plan`, then `_plan_arg`
with `MAX_STORED_ENTRIES`), takes `plan_sha256` of the canonical plan, checks it as `plan_check`
does (or `validate_tiling` with `tiled`), estimates rates on request, stores it with `save_as`
(with `source`), and appends the run to the script's record. `plan_show` returns `source`;
`_save_plan` stores it. Tests: `companion/tests/test_tools_script.py` (43, against FakeGame
and the real sandbox), plus the tool listing in `test_tools.py` and the no-templates scan over
the new descriptions (`ALLOWED` still empty).

**No cap on the number of stored plans** (the player, 2026-12-09, as for scripts): `MAX_PLANS`
is gone; a test stores 231 plans. `plan_list` pages (at most 50 per page, and within the result
budget), with `count` (the total), `from` and `more`; `script_list` pages the same way (20 per
page, `scripts_total`, `start`). Per-plan (2 000 entries) and per-script sizes stay bounded.

| Result, with a 2 000-entry plan and a 16 KB script | Bytes (limit 12 000) |
|---|---|
| every `script_save`, `script_run` (with `save_as`, `rates`, `tiled`), `script_show`, `script_list`, `plan_show` | under 12 000 (asserted) |

### Departures from the plan's text, and why

- **The tests are in a new file, `test_tools_script.py`,** not in `test_tools.py`: another lane
  changes `test_tools.py` at the same time; only the tool listing there gains the five names.
- **`script_save`'s gate refusal is `bad_args`** (as the plan's table says) with `error {kind:
  gate | SyntaxError, message, line}`; `script_run` of trial code the gate refuses is
  `forbidden` (the run's own reason).
- **`params_schema` is at most 4 096 bytes of JSON** (new): `script_show` returns the schema,
  and its size was otherwise bounded only per field.
- **The check's errors are `first_errors`** (at most 10) beside the brief's counts (`errors` is
  the count in `plans.check_summary`).
- **`check: false` with `save_as`** stores the plan with `{ok: null, skipped}`; **with
  `tiled`** the stored verdict is the plan's own check (run again alone), not the two copies'.
  `tiled` with `check: false` is refused.
- **`show_plan` over 300 entries is refused before anything is stored or recorded,** since the
  entry count is known only after the run.
- **Only runs that give a plan are recorded** on the script's record (`runs` keeps
  `plan_sha256`, which a failed run has none of).
- **`differs_from_last`** is `{plan_sha256_before, changed: [code_sha256 | facts_sha256 |
  runner_version]}`.
- **A trial's `save_as`** stores the plan without a `source` (a source names a stored script).
- **`plan_list` and `script_list` take `start`;** `plan_list` entries carry `script` when a
  script made the plan.
- **`script_run` is in `PLAN_RESULT_TOOLS`** (the 48 KB budget) only so `show_plan` can return
  300 entries; without `show_plan` the result is trimmed to 10.5 KB.

## Task 6: prompt, scenario, and the in-game check

- **Prompt:** one self-contained paragraph ("Layout scripts: ...") in `system.md`'s planning
  part, after the planning bullets: what `script_save` stores (this game's, starts empty), the
  `layout(params)` entry point, the sandbox (no game, file or network access; `math`,
  `itertools`, `plankit`, the reference in `script_save`'s description), the limits, determinism,
  and that `script_run` checks by default and `save_as` stores the plan for `build_plan`. No
  layout, no advice on what to script, no parameter suggestions. `system.md`'s sha256 changes
  from `89ef13976128…` to `9dbd1c0da4cf…`; the run setup's `prompt_tools_sha256` changes with it.
  The no-templates test passes with `ALLOWED` still empty.
- **`call_report.py`:** `DESIGN_TOOLS` listed the script tools twice (`PLANNING_TOOLS` already
  holds them since Task 5); it now keeps each name once (tested).
- **The scripted session** is in `companion/tests/fake_claude.py` (`script_copy_sessions`, with the
  test author's script: a row of n assembling machines with a small pole each), never shown to
  Claude. `companion/tests/test_fake_claude_script_copy.py` plays it against FakeGame through the
  daemon and the real sandbox: two sessions on one lineage, then a fresh lineage.
- **In-game** (`companion/tests_ingame/test_ingame_script.py`, on a second test server, RCON
  27046): script saved; run with two parameter sets (save_as a and b), both checked ok against
  the real ground; a wooden chest placed by devtools where a third run goes makes its check fail
  (`collides_with_world`); the game tick is the same before and after each `script_run`; both
  plans built by `build_plan` from items given by `dev_give`; `area_status` counts the 5
  machines; a new session of the same game lists the script and gets the same `plan_sha256`;
  another lineage lists none. Passed (10 s).
- **e2e scenario `script_copy`** (`ingame/e2e.py script_copy`, always fake, starts its own fresh
  map): every check passed in 14 s of wall time. Script counts from `call_report.py`, per session:

  | Session | written | runs | re-runs with other params | errors | planned | placed |
  |---|---|---|---|---|---|---|
  | 1 (fresh map) | 1 | 2 | 1 | 0 | 10 | 10 |
  | 2 (same lineage) | 0 | 1 | 0 | 0 | 4 | 0 |

### Departures from the plan's text, and why

- **"A fresh map's `script_list` is empty"** is checked by the first session of the e2e scenario.
  That session runs on a map the scenario creates itself, so the scenario refuses to start while
  the harness is running. The in-game test cannot make a fresh map (in-game tests never start or
  stop the server), so there it is another lineage's run.
- **The in-game test uses the harness's RCON port** (27046 on the lane's second server), not a
  hard-coded 27016; it never uses 27015 (asserted by `companion()`).
- **`tools.py`'s `INSTRUCTIONS` is unchanged:** it names no tool list that the script tools
  would be missing from.
