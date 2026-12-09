"""The science scenarios of ingame/e2e.py (green-science plan, Task 13): red, green, copy, green10.

Each one is an objective (the plan's wording), the plan's caps, a set-up, and judges that read the
world afterwards (autopilot-devtools, never visible to Claude):

- `dev_science_check` over JUDGE_S game seconds: crafts of the machines on the recipe
  (products_finished; hand-crafted packs never count), the production statistics beside it,
  machines working, and whether every one was placed by the run (tagged by its build event).
  Pass: rate >= target x 0.95 and every counted machine placed by the run.
- `dev_pollution_report` at the end, and every POLLUTION_EVERY_S wall seconds during the run
  (pollution reach over time, spawners reached, attacks and losses, evolution).
- copy only: the blueprint copy check (a decision in the plan: the test server builds the pasted
  ghosts with dev_revive_ghosts): Claude's module (a stored plan of its game, its bbox) is
  blueprinted and pasted with an offset (`dev_blueprint_paste`), the ghosts revived, and the
  module's production measured before (alone) and after (with its paste, over the same window):
  the paste makes >= 0.95 of the original and the two together >= 1.9 x the original alone.

Real Claude (Tasks 14-16): red starts on a fresh map with Freeplay's kit; green, copy and green10
start `--from-save` the previous checkpoint's end save (the world as Claude left it).

`--fake` (tests/fake_claude.py, scripted, no usage) first: the set-up builds a fixture Claude
never sees (test set-up, never in a run Claude plays): research the pack recipes need, a trunk
belt fed both lanes from infinity chests (copper plates + gears for red; inserters + belts for
green), script power, and the module's items in the character's inventory. The fake then designs
nothing: it stores the test author's module as a plan (`plan_save`), checks it tiled, builds it
with `build_plan {plan_name}`, copies it with `plan_tile` (copy, green10), waits, reads
`finished` and claims OBJECTIVE COMPLETE: the companion's objective check and the judges then
measure what it built.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

RED_OBJECTIVE = ("Automate red science (automation science packs) at 1 per second, built as a "
                 "module you can copy.")
GREEN_OBJECTIVE = ("Automate green science (logistic science packs) at 1 per second as one "
                   "copyable module, with the research it needs.")
COPY_OBJECTIVE = "Place a second copy of your green science module and reach 2 per second."
GREEN10_OBJECTIVE = "Automate green science at 10 per second, from copies of your modules."

RED, GREEN = "automation-science-pack", "logistic-science-pack"
SCIENCE = {
    # objective, item, target per second, caps (wall s, calls, game min) from the plan
    "red": (RED_OBJECTIVE, RED, 1.0, (4 * 3600, 600, 240)),
    "green": (GREEN_OBJECTIVE, GREEN, 1.0, (6 * 3600, 1000, 360)),
    "copy": (COPY_OBJECTIVE, GREEN, 2.0, (2 * 3600, 300, None)),
    "green10": (GREEN10_OBJECTIVE, GREEN, 10.0, (16 * 3600, 3000, 960)),
}
JUDGE_S = 600            # the judges' window: 10 game minutes, as the companion's check
TOLERANCE = 0.95
COPY_MIN_RATIO = 1.9     # the module and its paste together, against the module alone
POLLUTION_EVERY_S = 120  # wall seconds between pollution samples during a run

# ------------------------------------------------------------------ the fake's fixture
# Test-author layout (Claude never sees it): a trunk belt running east on row Y with the module
# below it; per assembler (4 tiles wide): a small pole in the left column, an inserter from the
# belt into an assembling machine 2, an inserter out into a wooden chest.
TRUNK = (10, 12)         # the first trunk's west end (tile), fixed so a save's fixture is found
TRUNK_GAP = 12           # rows between two trunks (green10)
MODULE_DX = 4            # the module starts this far east of the trunk's west end
PITCH = 4                # tiles per assembler
LANES = {RED: ["copper-plate", "iron-gear-wheel"], GREEN: ["inserter", "transport-belt"]}
MACHINES = {"red": 8, "green": 9, "copy": 9, "green10": 9}  # per module: 1.2/s red, 1.125 green
MODULES_PER_TRUNK = 5
FAKE_PLAN = {"red": "red-module", "green": "green-module", "copy": "green-module",
             "green10": "green-module"}
RESEARCH = ("automation-science-pack", "logistic-science-pack")


def module(x0: int, belt_y: int, recipe: str, n: int) -> dict:
    ents = []
    for i in range(n):
        cx = x0 + PITCH * i + 2.5
        ents += [
            {"name": "small-electric-pole", "x": x0 + PITCH * i + 0.5, "y": belt_y + 3.5},
            {"name": "inserter", "x": cx, "y": belt_y + 1.5, "direction": "north"},
            {"name": "assembling-machine-2", "x": cx, "y": belt_y + 3.5, "recipe": recipe},
            {"name": "inserter", "x": cx, "y": belt_y + 5.5, "direction": "north"},
            {"name": "wooden-chest", "x": cx, "y": belt_y + 6.5},
        ]
    return {"entities": ents}


def module_width(scenario: str) -> int:
    return PITCH * MACHINES[scenario]


def trunks(scenario: str) -> list[dict]:
    """The fixture's trunks: west end, length (room for the copies the scenario needs, and a
    blueprint paste beyond them)."""
    w = module_width(scenario)
    if scenario == "green10":
        n = MODULES_PER_TRUNK
        return [{"x": TRUNK[0], "y": TRUNK[1] + k * TRUNK_GAP, "length": MODULE_DX + n * w + 4}
                for k in range(2)]
    return [{"x": TRUNK[0], "y": TRUNK[1], "length": MODULE_DX + 4 * w + 4}]


def items_for(scenario: str) -> dict:
    n = MACHINES[scenario] * {"red": 1, "green": 1, "copy": 2, "green10": 10}[scenario]
    return {"assembling-machine-2": n, "inserter": 2 * n, "wooden-chest": n,
            "small-electric-pole": n}


def ref(i: int, path: str) -> dict:
    return {"$ref": f"{i}.{path}"}


def fake_steps(scenario: str) -> tuple[list[dict], str]:
    """The scripted session (fake_claude steps) and its last message."""
    _, item, per_s, _ = SCIENCE[scenario]
    name = FAKE_PLAN[scenario]
    x0, y = TRUNK[0] + MODULE_DX, TRUNK[1]
    w = module_width(scenario)
    plan = module(x0, y, item, MACHINES[scenario])
    steps: list[dict] = [
        {"call": "observe_self", "args": {}},
        {"call": "plan_save", "args": {"name": name, "plan": plan}},
        {"call": "plan_check", "args": {"plan_name": name, "tiled": {"dx": w, "dy": 0}}},
    ]
    build = name
    if scenario == "copy":
        steps.append({"call": "plan_tile", "args": {"plan_name": name, "copies": 2, "dx": w,
                                                    "dy": 0, "save_as": "green-x2"}})
        build = "green-x2"
    elif scenario == "green10":
        steps += [
            {"call": "plan_tile", "args": {"plan_name": name, "copies": MODULES_PER_TRUNK,
                                           "dx": w, "dy": 0, "save_as": "green-row"}},
            {"call": "plan_tile", "args": {"plan_name": "green-row", "copies": 2, "dx": 0,
                                           "dy": TRUNK_GAP, "save_as": "green-10"}},
        ]
        build = "green-10"
    builds = {"red": 2, "green": 2, "copy": 3, "green10": 6}[scenario]
    for k in range(builds):
        steps.append({"call": "build_plan", "args": {
            "plan_name": build, "why": f"build my module plan, part {k + 1} (what is left)"}})
    steps += [
        {"call": "wait", "args": {"ticks": 3600, "why": "let the machines fill and run"}},
        {"call": "finished", "args": {"recipe": item}},
        {"call": "notes_write", "args": {"text": f"{scenario}: module {name} built and "
                                                 f"running on {item}."}},
    ]
    return steps, (f"The {name} modules make about {per_s:g} {item} per second. "
                   "OBJECTIVE COMPLETE")


def setup_fake(h, scenario: str, fresh: bool) -> dict:
    """Test set-up for the fake: research, the trunk fixture (fresh maps; a save keeps its own),
    the module's items. Never in a run Claude plays."""
    item = SCIENCE[scenario][1]
    out: dict = {"research": [h.rcon("dev_research", {"technology": t}).get("researched")
                              for t in RESEARCH]}
    if fresh:
        out["trunks"] = [h.rcon("dev_e2e_trunk", {**t, "lanes": LANES[item]}) for t in
                         trunks(scenario)]
        h.rcon("dev_teleport", {"x": TRUNK[0] + MODULE_DX, "y": TRUNK[1] - 6})
    give = h.rcon("dev_give", {"items": items_for(scenario), "clear": True})
    out["inventory"] = give.get("inventory")
    return out


def write_fake_scenario(path: Path, scenario: str) -> None:
    steps, result = fake_steps(scenario)
    path.write_text(json.dumps({"session_id": f"e2e-{scenario}", "exit_code": 0,
                                "result": result, "steps": steps}))


# ------------------------------------------------------------------ judges

def let_time_pass(h, until_tick: int) -> None:
    """The game must run until `until_tick`: a run that keeps it paused (capped, suspended) gets
    dev_run_ticks (set-up: the judge's window, not Claude's time)."""
    state = h.rcon("ap_poll", {})
    if state.get("paused") and state.get("tick", 0) < until_tick:
        h.rcon("dev_run_ticks", {"ticks": min(36000, until_tick - state["tick"] + 1)})


def science_windows(h, specs: list[dict], seconds: float = JUDGE_S,
                    timeout_s: float | None = None) -> list[dict]:
    """dev_science_check over the same window for each spec ({item, x1.. optional}); waits."""
    ids = []
    for spec in specs:
        r = h.rcon("dev_science_check", {**spec, "seconds": seconds})
        if not r.get("ok"):
            raise RuntimeError(f"dev_science_check: {r}")
        ids.append(r["id"])
        end = r["end_tick"]
    speed = (h.rcon("ap_setup", {}) or {}).get("game_speed") or 1
    deadline = time.monotonic() + (timeout_s or seconds / speed * 2 + 120)
    results: dict[int, dict] = {}
    while len(results) < len(ids):
        if time.monotonic() > deadline:
            raise RuntimeError(f"science window did not end (ids {ids})")
        let_time_pass(h, end)
        for i in ids:
            if i not in results:
                r = h.rcon("dev_science_check", {"id": i})
                if not r.get("pending"):
                    results[i] = r
        time.sleep(1.0)
    return [results[i] for i in ids]


def science_judge(h, scenario: str) -> dict:
    _, item, per_s, _ = SCIENCE[scenario]
    r = science_windows(h, [{"item": item}])[0]
    m = r.get("machines") or {}
    r["target_per_s"] = per_s
    r["needed_per_s"] = round(per_s * TOLERANCE, 4)
    r["rate_met"] = (r.get("rate_per_s") or 0) >= per_s * TOLERANCE
    r["all_placed_by_run"] = bool(m.get("total")) and m.get("placed_by_run") == m.get("total")
    r["passed"] = r["rate_met"] and r["all_placed_by_run"]
    return r


def pollution(h) -> dict:
    return h.rcon("dev_pollution_report", {})


def pollution_sample(h) -> dict:
    r = pollution(h)
    far = r.get("farthest") or {}
    sp = r.get("spawners") or {}
    a = r.get("attacks") or {}
    return {"tick": r.get("tick"), "total": r.get("total"),
            "polluted_chunks": r.get("polluted_chunks"), "reach": far.get("distance"),
            "spawners_polluted": sp.get("polluted"), "hits": a.get("hits"),
            "lost": a.get("lost"), "evolution": (r.get("evolution") or {}).get("factor")}


def stored_plan(runs_dir: Path, lineage_id: str | None, name: str) -> dict | None:
    if not lineage_id:
        return None
    path = runs_dir / "lineages" / lineage_id / "plans" / f"{name}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def blueprint_copy_check(h, bbox: dict, dx: int, dy: int, item: str,
                         warmup_s: float = 60) -> dict:
    """Blueprint the module in bbox, paste it dx, dy away, revive the ghosts; the module's rate
    alone before, and the module's and its paste's after (one window)."""
    area = {k: bbox[k] for k in ("x1", "y1", "x2", "y2")}
    before = science_windows(h, [{"item": item, **area}])[0]
    paste = h.rcon("dev_blueprint_paste", {**area, "dx": dx, "dy": dy})
    out: dict = {"bbox": area, "offset_asked": {"dx": dx, "dy": dy}, "before": before,
                 "paste": paste}
    if not paste.get("ok") or not paste.get("pasted"):
        out.update(passed=False, reason="paste_failed")
        return out
    out["revive"] = h.rcon("dev_revive_ghosts", paste["pasted"])
    # the pasted machines start empty: give them a minute before the window
    tick = h.rcon("ap_poll", {})["tick"]
    science_windows(h, [{"item": item, **paste["pasted"]}], seconds=warmup_s)
    after_orig, after_paste = science_windows(
        h, [{"item": item, **area}, {"item": item, **paste["pasted"]}])
    b = before.get("rate_per_s") or 0
    o, p = after_orig.get("rate_per_s") or 0, after_paste.get("rate_per_s") or 0
    out.update(after_original=after_orig, after_paste=after_paste, warmup_from_tick=tick,
               rate_before=b, rate_after=round(o + p, 4), paste_rate=p,
               ratio=round((o + p) / b, 3) if b else None,
               offset_ok=paste.get("offset") == {"x": dx, "y": dy})
    out["passed"] = bool(b) and p >= TOLERANCE * b and (o + p) >= COPY_MIN_RATIO * b \
        and out["offset_ok"] and not (out["revive"].get("failed_count") or 0)
    return out


def tiled_check_ok(calls: list[dict]) -> bool | None:
    """Whether a `plan_check` with tiled came back ok (None: none was made)."""
    seen = None
    for c in calls:
        if c.get("tool") == "plan_check" and (c.get("args") or {}).get("tiled"):
            ok = (c.get("result") or {}).get("ok")
            seen = bool(ok) or bool(seen)
    return seen
