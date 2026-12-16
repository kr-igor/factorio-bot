# `plan_script` Implementation Plan: Claude-Authored Layout Code

> **For agentic workers:** Execute task by task, one fresh subagent per task, sequentially (never in parallel in one tree); each task commits before the next is dispatched. The controller verifies (git log, normal suite, in-game suite where the task has one) and reports after each task.

**Goal:** Let Claude write a small program for a layout, with parameters, and run it to get a plan. Claude writes the program once, then re-runs it with other parameters for copies at other sizes or rates. Designing entity by entity in its thinking should give way to designing once in code.

- The program runs in a sandbox on the player's machine. It has no game access, no file or network access, and limits on CPU time, memory and output.
- `plan_check` (and, on request, `plan_rates`) validate what it returns.
- It is stored by name in the game's lineage, next to Claude's stored plans.
- The same code and parameters always give the same plan.

**Why:** lever 1 of `docs/superpowers/specs/2026-12-09-scaling-roadmap.md`. In Checkpoint D, Claude spent minutes and tens of thousands of thinking tokens, with the game paused, on one part of a small base. That cost grows with the base, and an end-game base is about 10⁵ times larger. The roadmap's target is that the agent's cost per unit of factory stays flat or falls as the base grows.

**Spec:** `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md` (the honesty rule; "Planning tools"; "The ultimate test" with the player's rules *Scalable* and *No templates*).
**Builds on:**
- `docs/superpowers/plans/2026-12-08-green-science.md`: the plan format, the plan store (Task 10), `plan_check` / `plan_rates` (Tasks 7 and 8), and the no-templates test (Task 2).
- `docs/superpowers/plans/2026-12-09-factory-management.md`: Tasks 1 and 2 are done. `ingame/call_report.py` is the measurement this plan extends.

**Order** (roadmap): this plan comes after factory-management Task 2 and before its Tasks 3–12. Both plans touch `tools.py`, `system.md` and the no-templates test, and each task rebases on what is committed.

## The player's rules (every task, every reviewer)

All the rules of the green-science and factory-management plans still hold: pipes underground, nothing the character didn't make or carry, the audit marker on every world-changing line, Claude sees only what its map shows, Scalable, No templates, subagents never touch the player's client, and real Claude runs only where a task says so. For this plan they mean:

> - **The honesty rule.** A script is planning, not playing.
>   - It never reaches the game. It cannot see the world, move time or change anything. It sees only the parameters Claude gives it and the game's prototype facts (sizes, pickup and drop offsets, reach, rates), which the `data` tool already shows.
>   - What it returns is a plan in build_plan's format. That plan is built only by `build_plan`, at walking speed and from the character's own items, exactly like a plan Claude wrote by hand.
>   - No mod code changes in this plan, so there is no new audit item.
> - **No templates.** The algorithm is Claude's own. Rules (player, 2026-12-08): "claude can create its own templates, but never accept them from outside. they are always scoped to the gaming session". So:
>   - We ship no scripts: no example layouts, no starter library and no scripts in test fixtures that Claude could see.
>   - The helper library (`plankit`) builds plan JSON, does coordinate arithmetic and answers prototype facts. It never decides a count, a position, a direction or an entity the caller didn't name. See "The line for the helper library".
>   - The prompt and tool descriptions state facts about the tools, never layouts. The no-templates test scans them and, from this plan on, the helper library's source docs and reference text.
>   - Scripts live in the game's lineage: written by Claude in this game, seen by this game's runs and checkpoint saves, and never by another game.
> - **Scalable.** A copy is the same script with other parameters, or `plan_tile` of its plan. Nothing in this plan weakens the module rules: fixed edges, poles on the edges, nothing hand-fed.
> - **The player's machine.** The code is model-written and runs on the player's computer, so the sandbox is a security boundary, not a convenience (see "The sandbox").
> - **Transcripts carry the account email.** The measurement reads numbers only from `transcript.jsonl`, never message text, and a test proves it (Task 1).
> - **Test servers only.** In-game tests use `ingame/harness.py` on RCON 27016. Never RCON 27015, never `~/Library/Application Support/factorio`: a real run is live on the player's game.

## Global Constraints

Everything in the previous plans' Global Constraints still holds: the planning tools are pure Python under `planning/` with no RCON inside, the plan format is the one `build_plan` takes, results stay small, numbers come from measurement only, and no change lands in a live run. In addition:

- **Code is data until the sandbox runs it.** The companion never `exec`s, `eval`s, `compile`s for execution or imports Claude's code in its own process. Only the sandbox's child process runs it. The parent only parses it with `ast` (no execution) to reject it early with a line number.
- **One entry point.** A script defines `layout(params)` returning `{"entities": [...], "lines": [...]}` in build_plan's format, with `recipe` allowed. Nothing else in the script is called.
- **Deterministic by construction.** All of these are fixed: the inputs are only (code, params, facts); there is no clock, no randomness, no `id()` and no environment; `PYTHONHASHSEED=0`; positions are canonicalised to the 0.5 grid. The record of every run holds `code_sha256`, `params_sha256`, `facts_sha256`, `runner_version` (the sandbox's own version constant plus the Python version), and `plan_sha256` over the canonical plan JSON.
- **Limits, constants in one place** (`planning/script.py`, measured in Task 2; the player confirmed these on 2026-12-09, and there is no cap on the number of scripts or of stored plans: only result sizes, per-plan and per-script sizes and per-run resources are bounded):

  | Limit | Value | Over it |
  |---|---|---|
  | CPU time | 2 s (soft; hard 3 s) | `timeout` |
  | Wall time | 5 s | `timeout` (killed) |
  | Memory (resident) | 256 MB | `memory_limit` (killed) |
  | Output (child's stdout) | 2 MB | `output_too_large` (killed) |
  | Captured `print` | 2 KB returned | cut, with `printed_cut` |
  | Code | 16 384 bytes UTF-8 | `bad_args` |
  | Params | 4 096 bytes JSON, 30 keys | `bad_args` |
  | Plan returned | 2 000 entries (`MAX_STORED_ENTRIES`) | `bad_result` |
  | Scripts per lineage | no cap (the player, 2026-12-09) | |
  | Stored plans per lineage | no cap (the player, 2026-12-09; the plan store's old cap of 200 removed in Task 5) | |
  | Recursion depth | 400 | `RecursionError` in the traceback |

- **Results stay bounded.** Every script tool's result is under `RESULT_LIMIT` (12 KB). A plan comes back inline only when asked (`show_plan: true`) and only up to the inline cap of 300 entries. Otherwise the result is a summary, the check in brief and the hashes.
- **No change to a live run.** The new tools change the run setup's tool-definition hash. They land between runs, never into the run in progress on the player's client.
- **Processes are stopped by PID only**, never by name. The sandbox child runs in its own process group (`start_new_session=True`), and the parent kills that group by PID.

## Review Focus

- **Sandbox:** every layer is tested on its own, with the others switched off through a constructor flag that only tests can pass (Task 2). Read the Seatbelt profile line by line. Check that the parent never runs Claude's code in-process.
- **No templates:**
  - The helper library's public API is frozen by a snapshot test. A new public name is a review item: does it decide anything?
  - Transforms return exactly the entries they were given, moved. No helper returns more entities than it was given.
  - No example layout in docstrings, the reference text, the prompt or tool descriptions (the regex test plus a read).
  - No script fixture reaches Claude: fake-Claude fixtures live under `companion/tests/`, which the launcher never shows.
- **Determinism:** the same code, params and facts give the same `plan_sha256` across 20 runs, across two Python processes, and with a set of strings iterated in the script.
- **Privacy:** the transcript reader keeps only whitelisted numeric fields and whitelisted tool names. A canary test proves no text from the transcript reaches the output or an error message.
- **Bounded results:** every script tool returns under 12 KB with a 2 000-entry plan and a 16 KB script.

---

## Evidence (what real runs showed)

- **The scaling roadmap:** in Checkpoint D, a single thought ran over 3½ minutes and 21 000 thinking tokens while Claude laid out one part of the base. The game is paused while Claude thinks, so the player saw it freeze, and each pause was longer than the last.
- **A structure-only probe for this plan** read the Checkpoint D part 2 transcript (`20261209T145110Z-run-155425-1`) with a script that printed key names and numbers only.
  - Claude Code 2.1.340 writes `{"type": "system", "subtype": "thinking_tokens", "estimated_tokens", "estimated_tokens_delta"}` events while Claude thinks (1 750 in that run). `estimated_tokens` is cumulative within one thought and resets at the next one (187 resets).
  - The assistant entry that follows a thought carries `thinking_duration_ms` (217 entries; the longest was 527 447 ms, about 8.8 minutes).
  - The thinking blocks' own text is mostly empty (208 of 217), so text length is no measure.
  - `message.usage.output_tokens` per assistant entry sums to far less than the thinking estimates (9 568 over 757 entries). It looks per-chunk, not per-message.
  - Task 1 settles which of these numbers is the measure and reconciles them with the roadmap's 21 000 figure. The probe printed no text.
- **Where the design cost goes:**
  - Under No templates, every layout decision is reasoned in thinking, entity by entity.
  - Copies were cheaper only when `plan_tile` applied. A copy at another size (more furnaces, a longer column, another rate) was designed again.

## The sandbox: options, assessed

The code is model-written and runs on the player's Mac (macOS 26.7.3, Darwin 25; the companion runs CPython 3.11.18 from `uv`). Threats, from most to least likely:

1. **Accidents:** infinite loops, huge allocations, huge output, deep recursion.
2. **Well-meant overreach:** a script that tries to read a file "to help", such as a game save, a mod file, the run directory or the notes. That would break the honesty rule as well as privacy.
3. **A genuine escape attempt:** model-written code is not adversarial by intent, but the player's machine deserves a real boundary. Prompt-injection text could also reach Claude through game data such as entity names.

| Option | What it gives | What it costs, or where it fails | Verdict |
|---|---|---|---|
| **RestrictedPython** (compile-time AST rewriting plus guard functions) | A Python subset; guards on attribute access, item access and iteration | Its own docs say it is not a sandbox. It runs in-process, so a gap reaches the companion (RCON password, run files). It has a history of escapes through format strings and frames, and a dependency with a complex guard protocol. | Rejected as the boundary. Our own simpler AST gate (below) covers the useful part. |
| **`python -I` subprocess with audit hooks** (PEP 578) | Process isolation; hooks see `open`, `socket.*`, `os.*`, `subprocess.*`, `ctypes.*`, `import` | PEP 578 says hooks are not a sandbox: they can be bypassed from inside the interpreter (ctypes, internals). Alone it is a tripwire. | Kept as one layer, not the boundary. |
| **macOS limits** (`setrlimit`) | RLIMIT_CPU, FSIZE, NOFILE, NPROC and CORE work on macOS | Probed for this plan: `RLIMIT_AS`, `RLIMIT_DATA` and `RLIMIT_RSS` all fail with `ValueError` on this Mac, and a 1 GiB `bytearray` allocated without complaint. macOS has no hard per-process memory cap without root. | Kept for CPU, files and processes. Memory needs a watchdog in the parent. |
| **macOS Seatbelt** (`sandbox-exec -f profile.sb`) | A kernel-enforced profile: deny by default; no network; no file writes; file reads only from the Python install and the sandbox's own two files; no fork or exec of anything but the interpreter; no signals to other processes | `sandbox-exec` is marked deprecated, but it is still shipped and used: Chromium uses Seatbelt, and Claude Code uses it for its own sandbox. Probed for this plan on this Mac with a deny-default profile: Python started in 23 ms; writing a file, connecting a socket and `os.fork()` each failed with `Operation not permitted`. It does not work inside an already-sandboxed parent. | **Recommended as the boundary,** with the layers below. |
| **WASM** (CPython built for WASI under `wasmtime`, or Pyodide under Node or Deno) | Capability isolation: no files or network unless granted; a hard memory cap (wasmtime StoreLimits); deterministic CPU metering ("fuel"); cross-platform | A new native dependency (the wasmtime wheel) plus a ~25 MB `python.wasm` from a third-party build that we would download and pin. Pyodide needs a Node or Deno runtime. Startup is 0.3–1 s per run unless the module is cached. It adds a supply-chain risk and a binary blob in the companion's data. | **The fallback,** if Seatbelt fails Task 2's escape tests or disappears in a macOS update (open question 1). |
| **A tiny DSL** | Safety by construction: a language with no I/O at all | We would design and document a language. Claude writes Python fluently; a DSL costs prompt tokens and errors. Loops, functions and arithmetic make it Python again, and every missing feature becomes a request for us to "add a helper", which pulls toward templates. | Rejected. |

### Recommended: a Seatbelt-confined CPython subprocess with defence in depth

Five layers. Each one alone stops the threats named for it, and Task 2 tests each one with the others off.

1. **OS boundary: Seatbelt** (`planning/sandbox/profile.sb`, applied by `/usr/bin/sandbox-exec`).
   - `(deny default)`, `(deny network*)`, `(deny file-write*)` except `/dev/null`, and `(deny process-fork)`.
   - `process-exec` only for the resolved interpreter path. That path is the real file behind the venv's `python` symlink, resolved by the parent and written into the profile as a literal.
   - `file-read*` only under the interpreter's `sys.base_prefix`, the three sandbox files (`child.py`, `gate.py`, `plankit.py`), and what process start needs (Task 2 found by trial: the directory entry `/` and two sysctls; recorded in the profile's comments).
   - `(deny signal)` except to itself.
   - Stops threats 2 and 3 even if every Python-level layer is bypassed.
2. **Process limits** (set in the child before Claude's code runs):
   - `RLIMIT_CPU` 2 s soft / 3 s hard;
   - `RLIMIT_FSIZE` 0;
   - `RLIMIT_NOFILE` set to the descriptors already open, so no new file or socket can be opened;
   - `RLIMIT_NPROC` 0;
   - `RLIMIT_CORE` 0.

   The environment is emptied except for `PYTHONHASHSEED=0`, `LC_ALL=C` and `PYTHONDONTWRITEBYTECODE=1`. That means no `HOME`, no API keys and no RCON password. The working directory is an empty private directory. The interpreter starts as `-s -S -B -P` (no user site, no `site`, no bytecode writes, no script directory on the path). Task 2 found that `-I` implies `-E`, which ignores `PYTHONHASHSEED`, so `-I` would make set order and plans vary.
3. **Parent watchdog:**
   - a wall clock of 5 s;
   - resident memory polled every 5 ms (Task 2: 10 ms let a burst reach 376 MB) through `libproc`'s `proc_pid_rusage` (`ri_phys_footprint`) via `ctypes` in the parent (trusted code), falling back to `ps -o rss= -p <pid>` if the call fails; 256 MB kills;
   - stdout read up to 2 MB, then killed;
   - the process group killed by PID on any limit.
4. **Language gate: an AST allowlist** (checked in the parent for early errors and again in the child before `compile`):
   - Imports: only `math`, `itertools` and `plankit`, as `import x`, `import x as y` or `from x import names`. No star imports.
   - Attribute names: none starting with `_`. None of the frame, code and traceback attributes that don't start with `_` (`gi_frame`, `gi_code`, `cr_frame`, `ag_frame`, `f_globals`, `f_locals`, `f_builtins`, `f_back`, `f_code`, `tb_frame`, `tb_next`, `co_*`). No `format` or `format_map`, because format strings can walk attributes.
   - Names: no `__builtins__`, and no name starting with `__` except the dunder method names defined in a class body.
   - Node types: an allowlist of plain-Python nodes; `async`, `await` and `yield` are rejected (nothing here needs them).
   - Builtins: a curated dict with the numeric, container and iteration builtins, `isinstance`, `print` (captured), `len`, `sorted`, `zip`, `enumerate`, `range` and the standard exceptions. Not included: `open`, `eval`, `exec`, `compile`, `__import__`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `dir`, `type`, `object`, `id`, `hash`, `input`, `breakpoint`, `memoryview`, `help`, `exit` and `quit`.
5. **Audit hook tripwire** (`sys.addaudithook`, installed after the child's own imports): any `open`, `os.*`, `socket.*`, `subprocess.*`, `ctypes.*`, `import` (beyond the preloaded modules), `sys._getframe`, `code.__new__` or `function.__new__` event raises and ends the run with `forbidden` naming the event.

**Why this one:**
- It needs no new dependency and no binary blob.
- It starts in tens of milliseconds, so a script run costs about as much as a `plan_check`.
- It is full CPython, which Claude writes best.
- The boundary is the kernel's, the same mechanism the player's Claude Code and browser use.
- Its weak points are stated, not hidden: macOS gives no hard memory cap, so the watchdog kills within a poll interval, and `sandbox-exec` is deprecated. Task 2 measures both, and WASM is the documented fallback with its costs.
- **On other platforms** (Linux, a future Windows build), `plan_script` is unavailable until a boundary is chosen there: `script_run` returns `script_unavailable` with the reason. On Linux, `RLIMIT_AS` works and bubblewrap or seccomp would replace Seatbelt; that is out of scope (open question 7).

## The line for the helper library

`plankit` may:
- **name constants:** directions (`NORTH`, `EAST`, `SOUTH`, `WEST`, `DIRECTIONS`);
- **do direction and coordinate arithmetic:**
  - `turn(d, quarter_turns)`, `opposite(d)`;
  - `step(d)`, the unit vector, with north as negative y;
  - `centre(name, tx, ty, direction)`: the position build_plan wants for an entity whose top-left tile is given;
  - `tiles(name, x, y, direction)`: the tiles it covers;
  - `bbox(entries)`;
- **answer prototype facts** about one prototype at a time, from the run's own `GameData` (what the `data` tool shows):
  - `size(name)`, `kind(name)`;
  - `inserter(name, direction)`: pickup and drop offsets;
  - `underground_max(name)`: the most tiles between a pair;
  - `pole(name)`: wire and supply;
  - `belt_speed(name)`;
  - `machine(name)`: crafting speed, categories, module slots;
  - `recipe(name)`: seconds, ingredients, products, category;
  - `drill(name)`: mining area and speed;
- **construct one plan entry** from fields the caller gives: `entity(name, x, y, direction=None, recipe=None, type=None, item=None)`, `line(item, start, end, direction=None, underground=None)` and `plan(entities, lines)`. These check the field types and the names against the facts;
- **transform the caller's own entries,** count-preserving and matching `geometry.transform` exactly: `shift(entries, dx, dy)`, `rotate(entries, quarter_turns, about)` and `mirror(entries, about_x)`.

`plankit` may never:
- **return more entities than it was given,** or choose any entity's name, position, direction, count or recipe. There are no rows, grids, belt runs with undergrounds chosen for you, balancers, splitter networks, inserters placed for a machine, pole coverage, beacon patterns, drill fields over ore or "a module for recipe R";
- **solve ratios into a layout.** Ratio arithmetic is Claude's own code, or the `calc_rates` tool, whose numbers Claude passes in as parameters;
- **carry example scripts, sample parameter sets or layout descriptions** in its docstrings, its reference text or its error messages.

**Enforced by:**
- **API snapshot test.** The public names and signatures of `plankit` are frozen in `test_plankit.py`. Adding or changing one fails until the snapshot is updated, which puts it in front of the reviewer with this section.
- **Count-preserving property test.** For random plans, every transform returns exactly as many entries as it was given, and its output equals `geometry.transform` on the same plan.
- **No-templates scan.** The existing patterns run over `plankit`'s module docstring, every public docstring and the generated reference text, with an empty `ALLOWED`.
- **No modules exposed.** No public attribute of `plankit` is a module other than `math`.

---

## Architecture

```
 Claude (MCP)                 Companion (trusted)                         Sandbox child (untrusted)
 script_save {name, code} --> tools.py: arg checks, AST gate (parse only)
                              ScriptStore (lineage/scripts/<name>.json)
 script_run {name, params} -> params checked against params_schema
                              facts(gd) (prototype facts, cached per
                                gamedata hash)
                              script.run(): sandbox-exec -f profile.sb    child.py (stdlib only):
                                python -I -S -B child.py  ---stdin JSON-->  read {code, params, facts}
                                watchdog: wall, RSS, stdout cap             preload math, itertools, plankit
                                                                           rlimits; audit hook
                                                         <--stdout JSON--   AST gate; compile; exec
                              canonicalise plan; hashes                    layout(params) -> plan
                              _plan_arg (format, caps)                      JSON check; print capture
                              validate / flow (plan_check / plan_rates)
                              save_as -> PlanStore (+ source)
                              bounded result; timeline
```

## File Structure (new and changed)

```
companion/src/autopilot/
  planning/script.py           parent side: run(code, params, facts, limits) (async), the AST gate,
                               facts(gd), canonical plan and hashes, params_schema checks, ScriptStore
  planning/sandbox/child.py    the child runner: stdlib only, never imported by the companion
  planning/sandbox/plankit.py  the helper library (stdlib only; loaded only in the child; the
                               parent imports it only in tests and to build the reference text)
  planning/sandbox/profile.sb  the Seatbelt profile template (the interpreter path filled in)
  planning/plans.py            plan records gain `source` {script, params, code_sha256, plan_sha256}
  runs.py                      Run.scripts_dir (lineage/scripts, or <run>/scripts without a lineage)
  timeline.py                  kinds script_saved, script_deleted
  tools.py                     script_save, script_run, script_show, script_list, script_delete
                               (PLANNING_TOOLS); descriptions; plan_show shows `source`
  prompts/system.md            one factual paragraph
companion/tests/
  test_sandbox_escape.py       every escape, per layer (Task 2)
  test_planning_script.py      gate, limits, determinism, canonical plan, schema, store (Tasks 2-4)
  test_plankit.py              API snapshot, count-preserving transforms vs geometry (Task 3)
  test_tools.py                the script tools against fake_game (Task 4)
  test_prompt_no_templates.py  + plankit's docs and reference text as sources (Tasks 3 and 5)
  test_call_report.py          + transcript numbers, the canary test (Task 1)
  fake_claude.py               + a scripted session using the script tools (Task 6)
companion/tests_ingame/
  test_ingame_script.py        script_run -> build_plan on the test server (Task 6)
ingame/call_report.py          + thinking numbers from transcript.jsonl, per-entity and per-copy costs
ingame/scenarios.py, e2e.py    + scenario `script_copy` (fake Claude)
docs/superpowers/specs/2026-12-09-plan-script-results.md
```

## Protocol additions (MCP tools; no mod changes)

| Tool | Args | Result |
|---|---|---|
| `script_save` | `name`; `code` (≤ 16 KB); `params_schema?`; `doc?` (≤ 300 chars, Claude's own note) | `{saved, replaced, code_sha256, params: [names], gate: "ok"}`. Code the AST gate rejects is not saved: `bad_args` with line and reason. Nothing is run. |
| `script_run` | `name` **or** `code` (an unsaved trial); `params?`; `save_as?` (a plan name); `check?` (default `true`); `tiled?: {dx, dy}` (the check of two copies' seam); `rates?: bool` (default `false`); `inputs?` (as `plan_check` / `plan_rates`); `show_plan?: bool` (default `false`) | `{status, script, params (with defaults filled), plan_sha256, summary (plans.summary), check (brief; the errors `_fit` when not ok), rates?, saved?, plan? (show_plan, ≤ 300 entries), printed?, cpu_ms, differs_from_last?}`, or `{status: "error", reason, error: {kind, message, line?, traceback (trimmed)}, printed?}` |
| `script_show` | `name`; `from_line?`, `lines?` (paging) | `{name, code (the requested lines), lines_total, params_schema, doc, code_sha256, saved_tick, runs: [last 5 {params, plan_sha256, entities, check_ok, saved_as?, tick}]}` |
| `script_list` | `start?` (paging) | `{scripts: [{name, doc, bytes, params, last_run_tick}] (≤ 20 per page), scripts_total, more?}` |
| `script_delete` | `name` | `{deleted: bool}`. Plans saved from it stay; their `source` keeps the hash. |

- **`params_schema`** is a small format of our own, not JSON Schema:
  - `{param: {type: "int" | "number" | "str" | "bool" | "list", default?, min?, max?, choices?, doc?}}`, at most 30 parameters.
  - `script_run` checks the params against it, fills defaults and refuses unknown names (`bad_args`).
  - Without a schema, params pass through as given (a JSON object ≤ 4 KB).
- **Errors** (`reason`):
  - `script_error`: an exception in Claude's code;
  - `forbidden`: the gate or the audit tripwire;
  - `timeout`, `memory_limit`, `output_too_large`;
  - `bad_result`: not a plan, not JSON-able (sets, NaN, infinity), off the 0.5 grid, over 2 000 entries, or not build_plan's format, with the first bad entry named;
  - `script_unavailable`: no sandbox on this platform.
- **The traceback is trimmed** to the frames in Claude's code (filename `<script name>`), at most 8 frames. Each source line is shown up to 160 characters, and the whole error is at most 2 KB. No frame of `child.py` is shown, and a `plankit` call appears as one line (`plankit.entity: <message>`).
- **`build_plan {script, params}`** (one call from parameters to building) is not in this plan. It is decided after Task 7's numbers (open question 3).

---

### Task 1: Measurement first: thinking and calls per entity and per copy

The measurement comes first, so every later task, and the before and after of Task 7, are judged on numbers.

**Files:**
- modify `ingame/call_report.py`, `companion/tests/test_call_report.py`;
- create `docs/superpowers/specs/2026-12-09-plan-script-results.md`.

**What it does:**
- **`transcript_numbers(path)`: numbers only.**
  - It reads `transcript.jsonl` line by line and copies only these fields into a new dict, then drops the line:
    - `type`, `subtype` (matching `^[a-z_]{1,30}$`);
    - `estimated_tokens`, `estimated_tokens_delta` (numbers);
    - `thinking_duration_ms` (number);
    - `timestamp` (matching an ISO 8601 regex, else dropped);
    - `message.usage.{input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens}` (ints);
    - `message.model` (matching `^[a-z0-9.\-\[\]]{1,40}$`);
    - the content blocks' `type` values;
    - a `tool_use` block's `name` (matching `^mcp__factorio__[a-z_]{1,40}$`, else `"other"`).
  - It never reads `text`, `thinking`, `input`, `content` of a tool result, `result`, `cwd`, or any field of the init event other than `claude_code_version` (regex-checked).
  - A malformed line is counted (`bad_lines`) and never echoed. Error messages carry line numbers only.
  - It refuses a transcript of a run whose timeline has no `run_end` unless `--live-ok` is given. Reading is harmless, but the numbers of a run still going are partial.
- **What counts as a thought:**
  - a thought is a maximal run of `thinking_tokens` events whose `estimated_tokens` rises;
  - its size is the last value;
  - its duration is the next assistant entry's `thinking_duration_ms`;
  - it belongs to the tool named by the next `tool_use` and to the timeline segment holding that call's timestamp.
- **Reconcile the measures** and write the outcome in the results doc: `estimated_tokens` against the `result` event's numeric `usage` and the per-message `output_tokens`, on Checkpoint D part 2. Which number is "thinking tokens"? How does it relate to the roadmap's 21 000 figure? The report labels its measure ("estimated by Claude Code") and keeps the others as columns.
- **Report additions,** per run and per checkpoint segment:
  - **thinking:** total tokens, thoughts, the longest thought (tokens, ms, the tool after it), and the share of thinking before planning tools against before actions;
  - **entities placed:** `place` counts 1 when finished; `place_line` and `build_plan` count their report's placed or built numbers. The exact report fields are read from `fake_game.py` and a real timeline, and named in the docstring;
  - **entities planned:** the `entities` of each `plan_saved` entry, plus each `script_run`'s summary;
  - **thinking tokens per placed entity** and **per planned entity;**
  - **calls and thinking per module copy:**
    - Per stored plan name: `design_calls` are the planning and script calls since the previous `plan_saved` of any name, up to this plan's save. `build_calls` are the calls from its save to the `build_plan` result with `progress.done` for it. Thinking is summed over the same windows.
    - A copy is a plan saved by `plan_tile`, `plan_transform` or `script_run`, or a name saved before.
    - This is an approximation: interleaved work is counted in the window where it happens. The docstring says so;
  - **scripts:** written, run, re-run with other params (reuse), and errors by kind.
- `--json` carries all of it.

**Tests** (hand-written transcripts and timelines):
- **The canary test.** A synthetic transcript with the canary `canary-7f3e@example.invalid plus a sentence` in every string field: init account fields, `text`, `thinking`, tool inputs, tool results, `result` and `cwd`. The canary is also a key name, and a tool name not matching the regex. Neither the text output, the `--json` output nor an error raised on a malformed line contains any part of it.
- Thought splitting on resets; attribution to the next tool and segment.
- Entities per tool.
- The per-copy windows: two plans, one copied by `plan_tile`, built in two `build_plan` calls each.
- A transcript with no thinking events; a timeline without a transcript (thinking columns `null`).

**Done when:**
- The report runs on the completed runs of Checkpoints A–D and its table is the "before" baseline in the new results doc:
  - test server: `20261209T092050Z-run-605-0`, `20261209T095713Z-run-186300-0`, `20261209T102802Z-run-327163-0`, `20261209T082641Z-run-616-0`, `20261209T131429Z-run-456016-0`;
  - player client, read-only files under `~/.local/share/claude-autopilot/runs/`: `20261209T141604Z-run-17327-1`, `20261209T145110Z-run-155425-1`;
  - any run still live is skipped.
- The canary test passes, and the change is committed.

---

### Task 2: The sandbox runner and its escape suite

**Files:**
- create `planning/script.py` (the parent: `run`, the AST gate, the watchdog, the limits), `planning/sandbox/child.py`, `planning/sandbox/profile.sb`;
- tests: `companion/tests/test_sandbox_escape.py`, `companion/tests/test_planning_script.py`.

**What it does:**
- **`async run(code, params, facts, *, limits=LIMITS, layers=ALL) -> dict`:**
  - The parent resolves the interpreter's real path (following the venv symlink).
  - It fills the profile template and starts `/usr/bin/sandbox-exec -f <profile> <python> -I -S -B child.py` with an empty environment except the three fixed variables, an empty private working directory, and `start_new_session=True`.
  - It writes one JSON object to the child's stdin and closes it.
  - The watchdog runs; the parent reads stdout up to the cap and parses one JSON object.
- **`layers`** is a frozenset of `{"seatbelt", "rlimits", "gate", "builtins", "audit"}`.
  - Only tests pass anything but `ALL`. `tools.py` cannot: no argument reaches it, and a test asserts that `tools.py` never passes `layers`.
  - With a layer off, the escape tests show that the other layers hold.
- **`child.py`:**
  1. Read stdin (bounded at 4 MB).
  2. Import `json`, `math`, `itertools` and `plankit`.
  3. Set the rlimits and the recursion limit.
  4. Install the audit hook.
  5. Run the AST gate.
  6. `compile` with filename `<script>`.
  7. Exec in a fresh globals dict holding the curated builtins and nothing else; imports go through a gated `__import__` returning only the preloaded modules.
  8. Call `layout(params)` with `print` captured into a 2 KB buffer.
  9. Check the result is plain JSON types; on an exception, keep the trimmed traceback.
  10. Write one JSON object and exit.

  It never imports anything from `autopilot`.
- **Checking it works here:** `script_unavailable` comes back when `sys.platform != "darwin"`, `/usr/bin/sandbox-exec` is missing, or a self-test fails. The self-test, run once per companion process, runs a trivial script and confirms that a test-only probe of a denied write fails. That also catches a parent that is itself sandboxed (nested Seatbelt fails).
- **Measured, written in `script.py`'s comments and the results doc:**
  - startup to first byte;
  - time to kill a `while True` and a 10 GB allocation;
  - peak resident memory reached before the kill at a 10 ms poll;
  - the minimal `file-read*` set the interpreter needs;
  - the overhead of facts of the whole snapshot (`companion/tests/data/game-2.1.25.json`) on stdin.
  - Limits are adjusted from these if needed (e.g. a 5 ms poll).

**Tests: escape suite** (each with all layers, and again with the named layer off to prove the next one holds):
- **Imports:**
  - `import os`, `import sys`, `import importlib`, `__import__("os")`, `from math import *` and `import plankit as p; p.math` all fail;
  - `import math; math.__loader__` fails (underscore attribute).
- **Introspection:**
  - `().__class__.__base__.__subclasses__()`;
  - `getattr(1, "__class__")` (no `getattr`);
  - `"{0.__class__}".format(1)` (attribute `format` refused);
  - `(x for x in []).gi_frame.f_globals`;
  - `try: 1/0` followed by `except Exception as e: e.__traceback__.tb_frame`;
  - `type(1)` (no `type`); `[].__class__` (underscore).
- **OS layer, with gate, builtins and audit off** (raw Python reaching `os`):
  - reading a file written by the test under a temp `HOME` outside the allowed paths is denied;
  - writing anywhere is denied;
  - `socket.connect` to 127.0.0.1 is denied;
  - `os.fork`, `subprocess.run(["/bin/echo"])` and `os.kill(os.getppid(), 0)` are denied;
  - `os.environ` holds only the three fixed variables.

  The tests never name `~/Library/Application Support/factorio` or any real game path.
- **Limits:**
  - `while True: pass` ends `timeout` within 5 s, and the parent's event loop stays responsive (a concurrent `asyncio.sleep` ticker keeps ticking);
  - `10**10**10` ends `timeout`;
  - `b"a" * 10**10` and `[0] * 10**9` end `memory_limit` with the peak recorded;
  - deep recursion ends `script_error` with `RecursionError`;
  - `print("x" * 10**7)` is captured and cut;
  - raw stdout flooding (gate off) ends `output_too_large`.
- **Results:** a set, a function, NaN, `inf`, a non-dict, or a dict with extra keys each ends `bad_result`, naming what is wrong.
- **Hygiene:** code with a NUL byte, over 16 KB, or not UTF-8 is `bad_args` before any process starts. A child that exits without output is `script_error`, "no result", with its exit status.
- **Determinism:**
  - one (code, params, facts) run 20 times gives the same `plan_sha256`;
  - a script that iterates a `set` of strings gives the same output across runs;
  - `id` and `hash` are absent.
- **Parent:** no code path in `script.py` calls `exec`, `eval`, `compile(..., "exec")` or `importlib` on Claude's code. This is an AST test over `script.py` and `tools.py`.

**Done when:**
- The suite passes on the player's Mac setup (the dev machine).
- The measurements are in the results doc.
- The profile is commented line by line.
- If any OS-layer test cannot pass, stop and report to the player with the WASM fallback (open question 1) instead of weakening the test.

---

### Task 3: `plankit`, the facts, and the no-templates guard on both

**Files:**
- create `planning/sandbox/plankit.py`; add `facts(gd)` and `reference_text()` in `planning/script.py`;
- tests: `companion/tests/test_plankit.py`, `companion/tests/test_prompt_no_templates.py`.

**What it does:**
- **`facts(gd)`:** a compact JSON of the run's `GameData`, cached per gamedata hash, with `facts_sha256`. It holds:
  - placeable entities: size, type, direction-relevant flags, inserter vectors, underground max, pole wire and supply, belt speed, crafting speed, categories, module slots, drill area and speed;
  - recipes that are not hidden: seconds, ingredients, products, category;
  - items: stack size.
- **`plankit`:** the API in "The line for the helper library", implemented from the facts passed in (`plankit._load(facts)` is called by `child.py` before Claude's code runs; the underscore keeps it out of reach).
  - Errors name the call and the bad value, e.g. `entity: unknown name 'asembling-machine-2'`.
  - The geometry functions are reimplemented in pure stdlib with the same conventions as `geometry.py`: tile centres, rotation of non-square footprints, direction mapping.
- **`reference_text()`:** the API reference Claude reads, generated from `plankit`'s signatures and one-line docstrings (≤ 2 KB). Facts only: what each function returns. Not a single example layout.

**Tests:**
- **API snapshot:** the frozen list of public names and signatures.
- **Count-preserving transforms:** `shift`, `rotate` and `mirror` equal `geometry.transform` on 200 random plans drawn from real prototypes (seeded), and preserve entry counts.
- **Facts against `GameData`:** `centre` and `tiles` agree with `geometry.py` for every placeable entity and every direction.
- **No modules exposed:** no public attribute of `plankit` is a module other than `math`.
- **No-templates scan:** `test_prompt_no_templates.py` gains sources `plankit` (the module docstring), `plankit:<name>` (each public docstring) and `plankit:reference` (`reference_text()`), with the same patterns and an empty `ALLOWED`. The docs are worded so no `x + 1`-style relative placement appears; coordinate facts are phrased in words.
- **Nothing shipped:** a test asserts that `companion/src/` holds no `scripts/` directory and no `.py` file defining `layout(` outside the tests, and that the package data lists no script.

**Done when:**
- The tests pass.
- A reviewer has read `plankit.py` and the reference text against "The line for the helper library" and found nothing that decides for Claude.
- The change is committed.

---

### Task 4: Storage per lineage, params, canonical plans

**Files:**
- `planning/script.py` (`ScriptStore`, `check_params`, `canonical_plan`, `plan_sha256`), `runs.py` (`Run.scripts_dir`), `timeline.py` (kinds), `planning/plans.py` (`source` on records);
- tests: `test_planning_script.py`, `test_runs.py`, `test_planning_plans.py`.

**What it does:**
- **`ScriptStore(root)`**, like `PlanStore`: the same name rules, one JSON file per script, atomic writes, a private (0700) directory, no cap on the number of scripts (the player, 2026-12-09; `script_list` still returns at most 20 with `scripts_total`).
  - A record holds `{name, code, params_schema, doc, code_sha256, saved_tick, runner_version, runs: [last 10]}`.
  - `runs` gets an entry on every `script_run` of a stored script: params, `plan_sha256`, entities, `check_ok`, `saved_as`, tick.
- **`Run.scripts_dir`** is `<runs_dir>/lineages/<lineage_id>/scripts/`, or `<run>/scripts/` for a run without a lineage, the same rule as `plans_dir`.
  - A resumed run and a run from a checkpoint save see the scripts.
  - A fresh map starts empty.
  - Two lineages never see each other's.
- **`check_params(schema, params)`:** types, ranges and choices are checked, defaults filled and unknown names refused. A list param holds numbers, strings or bools only.
- **`canonical_plan(raw)`:**
  - only build_plan's keys;
  - positions snapped to the 0.5 grid (within 1e-6, else `bad_result`);
  - directions validated;
  - entity order kept as the script gave it;
  - `plan_sha256` is computed over the compact sorted-key JSON.
- **Plan records** saved from a script carry `source: {script, params, code_sha256, plan_sha256}`. `plan_show` returns it.
- **Timeline:** `script_saved` (name, bytes, `code_sha256`; the code itself is in the tool_call's args) and `script_deleted`.

**Tests:**
- Store round trip; names; many scripts (no count cap).
- Lineage scoping: two lineages; resume; a run without a lineage.
- Params checks, every rule.
- Canonical plan: off-grid, float noise and key order.
- Plan source round trip.

**Done when:** the tests pass and the change is committed.

---

### Task 5: The script tools

**Files:**
- modify `tools.py` (the five tools, `PLANNING_TOOLS`, argument checks, result bounds, descriptions), `companion/tests/fake_game.py` (nothing new is needed on the mod side; `ap_tiles` already serves `plan_check`);
- tests: `companion/tests/test_tools.py`.

**What it does:**
- **The tools** as in "Protocol additions".
  - `script_save` runs the AST gate in the parent (parse only) and stores the script. It runs nothing.
  - `script_run`:
    1. Load the script, or take inline `code` for a trial.
    2. Check the params.
    3. Run the sandbox, then canonicalise the plan.
    4. Apply `_plan_arg` with `MAX_STORED_ENTRIES`.
    5. Unless `check: false`, validate against the world (`_world_box`, as `plan_check`), or `validate_tiling` with `tiled`.
    6. With `rates`, run `flow.estimate` with `inputs`.
    7. With `save_as`, store the plan through `_save_plan`, with `source` and the check already made.
    8. Append the run to the script's record, and return the bounded result.
  - `differs_from_last` is set when the same script and params gave another `plan_sha256` before. That happens only after an edit or a runner or facts change, and the result names which hash changed.
- **Planning tools never move game time;** the script tools are in `PLANNING_TOOLS`. A script run blocks only its own call: it is awaited asynchronously and never blocks RCON polling.
- **Descriptions are facts:**
  - `script_save`'s description holds `reference_text()` and the limits.
  - `script_run`'s states the checks, `save_as`, the error kinds, and that runs are deterministic.

**Tests** (against `fake_game`, with sandbox scripts written by the test author under `companion/tests/`, never shown to Claude):
- save, run, show, list and delete;
- inline trial code;
- params defaults and refusals;
- `save_as`, then `build_plan {plan_name}` builds it in the fake game;
- `check` false and true; `tiled` seam check;
- `rates`;
- every error kind comes back bounded, with the traceback trimmed to the script's frames;
- a 2 000-entry plan and a 16 KB script keep every result under 12 KB;
- `show_plan` with more than 300 entries is refused, with the reason;
- `script_unavailable` is reported (sandbox forced unavailable);
- every call records exactly one `tool_call`; the timeline has `script_saved`;
- `differs_from_last` after an edit.

**Done when:** the tests pass, the five tools are listed with factual descriptions and parameter descriptions, and the change is committed.

---

### Task 6: Prompt, scenario, and the in-game check

**Files:**
- modify `prompts/system.md`, `tools.py` (`INSTRUCTIONS`, if needed), `ingame/scenarios.py`, `ingame/e2e.py`, `companion/tests/fake_claude.py`;
- create `companion/tests_ingame/test_ingame_script.py`;
- tests: `test_prompt_no_templates.py` (empty `ALLOWED`), `test_fake_claude_*.py`.

**What it does:**
- **One factual paragraph** in `system.md`'s planning section. It covers:
  - that `script_save` stores Python code you write for this game (yours only; it starts empty);
  - that a script defines `layout(params)` and returns a plan in build_plan's format;
  - that it runs in a sandbox without game, file or network access, with `math`, `itertools` and `plankit` only (reference in `script_save`'s description);
  - the limits;
  - that the same code and params give the same plan;
  - that `script_run` checks the plan by default and `save_as` stores it for `build_plan`.

  No example layout, no advice about which modules to script, no parameter suggestions.
- **Fake-Claude scenario `script_copy`** (scripted, test server). It covers:
  - one script saved;
  - run with two parameter sets (`save_as` a and b);
  - both checked ok;
  - both built by `build_plan` from items given at set-up (devtools set-up only, never in a Claude run);
  - `area_status` confirms the machines;
  - a new session on the same lineage runs it again and gets the same `plan_sha256`;
  - a fresh map's `script_list` is empty.
- **In-game test (`test_ingame_script.py`, RCON 27016 only):** the same as the scenario, asserted step by step, plus:
  - `script_run` with `check` on reads the real ground (an obstacle the test places makes the check fail);
  - the game tick does not move during `script_run`.

**Tests:** the no-templates test passes with an empty `ALLOWED`. A reviewer reads the whole prompt diff for recipes. The prompt hash changes (recorded in setup).

**Done when:**
- The fake scenario and the in-game test pass on the test server.
- The test server is stopped by PID.
- The e2e summary carries the script counts from Task 1's report.
- The change is committed.

---

### Task 7: Real Claude, before and after (test server; only with the player's go-ahead)

Runs only after the player answers open question 8, within the caps stated there, with at most two runs.

1. **A copy at another size.** `e2e.py copy --from-save autopilot-green-186300`, with the objective of Checkpoint B's copy run raised to an output that needs a larger module, not only a second identical one (the exact objective is put to the player with question 8). Caps: 2 h wall, 300 calls, at 4×.
2. **Compare with `20261209T102802Z-run-327163-0`** (B copy), using Task 1's report on both runs:
   - thinking tokens per planned and per placed entity;
   - the longest thought;
   - calls and thinking per module copy;
   - scripts written and re-run;
   - script errors by kind;
   - refused actions;
   - honesty complaints (must be 0).
3. **Results** go in `docs/superpowers/specs/2026-12-09-plan-script-results.md`:
   - the before and after table;
   - whether Claude used scripts at all, and for what;
   - the sizes of its scripts;
   - what it got wrong on the first run of a script.

**Done when:** the runs are recorded and the controller reports them to the player, with a recommendation on open question 3 (`build_plan {script, params}`).

---

## Risks

- **Claude may not think less.**
  - Writing a correct layout program can cost as much thinking as placing the entities, at least the first time.
  - The gain comes from re-runs at other sizes, and only if Claude reuses its scripts.
  - Guard: Task 1 measures per planned entity and per copy, and Task 7 compares. A loss is a result, reported as such, not a reason to add helpers that design.
- **Seatbelt is deprecated.**
  - A macOS update could remove `sandbox-exec` or change profile semantics.
  - Guard: the self-test at startup turns a broken boundary into `script_unavailable`, never into running without it. WASM is the documented fallback.
- **No hard memory cap on macOS.**
  - A burst allocation can use memory beyond 256 MB for up to a poll interval before the kill, so the player's machine may swap briefly.
  - Guard: Task 2 measures the peak. A 5 ms poll is the first remedy, and WASM is the cap if it isn't enough.
- **Gaps in the Python-level layers.** CPython's introspection surface is large, and a denylist of attribute names will miss something.
  - Guard: the AST gate is not the boundary; Seatbelt is. Every OS-level escape test runs with the Python layers off.
- **Templates through the back door.** A helper "just for convenience" (a row of N, a belt with undergrounds chosen) would make us the designer.
  - Guard: the written line, the API snapshot, the count-preserving property test, the docs scan, and the reviewer's read.
- **Claude's memory of community designs.** Claude may write a well-known balancer or smelting column from its own training. That is Claude's own knowledge, written by Claude in this game and stored in this game, which the player's rule allows. Nothing comes from us.
- **Determinism across upgrades.** A Python or `GameData` change can change a plan.
  - Guard: every run records `runner_version` and `facts_sha256`, and `differs_from_last` names the changed hash.
- **Context cost.**
  - Every `script_save` puts the code (up to 16 KB) in the conversation, and edits repeat it.
  - Guard: the results never echo code (`script_show` pages it), and Task 1 records the bytes in the tool_call args.
- **The plan size cap.**
  - 2 000 entries per stored plan limits a single script's output; end-game modules may be bigger.
  - Guard: lines compress belts and pipes, and `plan_tile` copies. A larger cap is a `build_plan` chunking question, measured later.
- **The live run.** The new tools change the tool-definition hash, so they land between runs (open question 9).

## Open questions for the player

Decided by the player on 2026-12-09 (the controller's recommendations taken):

1. **The sandbox. Decided:** Seatbelt now (a Seatbelt-confined CPython subprocess with four more layers); WASM only as the fallback, if Task 2's OS-layer tests fail or the memory peak is unacceptable. (Task 2: every OS-layer test passes with Seatbelt alone; the memory peak is at most 316 MB at a 5 ms poll.)
2. **Limits. Decided:** 2 s CPU, 5 s wall, 256 MB, 16 KB of code, 2 000 entries per plan. **No cap on the number of scripts or of stored plans per game:** the player wants no limit on how much Claude may manage, only on result sizes and per-run resources. `plan_list` and `script_list` page their listings, with a total.
3. **`build_plan {script, params}`. Decided:** decide after Task 7 shows how many calls a copy takes with `script_run` + `build_plan`.
4. **Scripts using Claude's other scripts. Decided:** no imports between scripts.
5. **Ground as input. Decided:** no map access; Claude passes what it saw as params.
6. **Visibility. Decided:** not visible in game; files in the run's lineage directory and the timeline only.
7. **Other platforms. Decided:** macOS only; elsewhere `script_run` reports `script_unavailable`.
8. **Real Claude runs for Task 7.** Open: one or two runs from the save `autopilot-green-186300`, 2 h / 300 calls each, on the test server at 4×, with a larger-output copy objective. Acceptable, and which output?
9. **When to land. Decided:** after the live run, never into it.
