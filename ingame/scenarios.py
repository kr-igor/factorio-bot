"""The science scenarios of ingame/e2e.py (green-science plan, Task 13): red, green, copy, green10.

Each one is an objective (the plan's wording), the plan's caps, a set-up, and judges that read the
world afterwards (autopilot-devtools, never visible to Claude):

- `dev_science_check` over JUDGE_S game seconds: crafts of the machines on the recipe
  (products_finished; hand-crafted packs never count), the production statistics beside it,
  machines working, and whether every one was placed by the run (tagged by its build event).
  Pass: rate >= target x 0.95 and every counted machine placed by the run.
- the sustained judge: the same window again, starting SUSTAINED_GAP_S (20 game minutes) after
  the first one ends (`judge_sustained`): a factory that reached the rate for the companion's
  check and then drifted (a supply running short) shows here. `judge_sustained_rate_met`
  counts toward ok (e2e.py; `--judge-only --sustained-informational` keeps it informational).
- `dev_pollution_report` at the end, and every POLLUTION_EVERY_S wall seconds during the run
  (pollution reach over time, spawners reached, attacks and losses, evolution).
- copy only: Claude checked a copy of its module against the world (`tiled_check`: a plan_check
  with tiled, or a plan_transform / plan_tile with save_as whose own check came back ok; the
  method is named), and the blueprint copy check (a decision in the plan: the test server
  builds the pasted ghosts with dev_revive_ghosts; it checks the module, not Claude's play):
  a free spot is found (dev_free_spot: east, south, west, north at growing distances, the
  module's bbox plus PASTE_MARGIN charted, no player buildings, water or cliffs), the module's
  inputs read from the live world (dev_module_io: belts crossing its edge, belts its inserters
  pick from, containers, pipes, and what each belt lane carries, sampled IO_SAMPLE_S), the
  module blueprinted, pasted and revived there, fed the same way at full belt rate by devtools
  sources (dev_paste_feed) and given script power (dev_paste_power); after a warm-up the paste
  alone and the original over one JUDGE_S window. Pass: the paste makes >= 0.95 x the module's
  design rate (plan_rates of the stored plan fed those inputs; else the original's rate in the
  same window).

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
import math
import sys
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
COPY_MIN_RATIO = 1.9     # a module and its paste together vs the module alone (test_ingame_judges)
PASTE_MARGIN = 10        # copy check: free tiles around the paste (no player buildings)
IO_SAMPLE_S = 30         # copy check: game seconds the module's inputs are sampled
SUSTAINED_GAP_S = 1200   # the sustained judge's window starts 20 game minutes after the first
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


def science_judge(h, scenario: str, seconds: float = JUDGE_S) -> dict:
    _, item, per_s, _ = SCIENCE[scenario]
    r = science_windows(h, [{"item": item}], seconds=seconds)[0]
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


def wait_tick(h, tick: int, timeout_s: float) -> None:
    """Until the game reaches `tick` (dev_run_ticks if the run keeps it paused)."""
    deadline = time.monotonic() + timeout_s
    while h.rcon("ap_poll", {}).get("tick", 0) < tick:
        if time.monotonic() > deadline:
            raise RuntimeError(f"the game did not reach tick {tick}")
        let_time_pass(h, tick)
        time.sleep(1.0)


def game_speed(h) -> float:
    return (h.rcon("ap_setup", {}) or {}).get("game_speed") or 1


def sustained_judge(h, scenario: str, first: dict, gap_s: float = SUSTAINED_GAP_S,
                    seconds: float = JUDGE_S) -> dict:
    """The science judge again, its window starting `gap_s` game seconds after the first one's
    end: does the factory keep the rate (supply drift, belts running dry), or did it only reach
    it for the companion's check? judge_sustained_rate_met, in ok (e2e.science_judges)."""
    start = int(first["end_tick"] + gap_s * 60)
    wait_tick(h, start, gap_s / game_speed(h) * 2 + 120)
    r = science_judge(h, scenario, seconds=seconds)
    r["gap_s"] = gap_s
    r["after_tick"] = first["end_tick"]
    return r


def module_io(h, bbox: dict, seconds: float = IO_SAMPLE_S) -> dict:
    """dev_module_io over `seconds` game seconds: the module's inputs and outputs across its
    bbox edge, with what flows on them; waits."""
    r = h.rcon("dev_module_io", {**bbox, "seconds": seconds})
    if not r.get("ok"):
        raise RuntimeError(f"dev_module_io: {r}")
    deadline = time.monotonic() + seconds / game_speed(h) * 2 + 60
    while True:
        let_time_pass(h, r["end_tick"])
        res = h.rcon("dev_module_io", {"id": r["id"]})
        if not res.get("pending"):
            return res
        if time.monotonic() > deadline:
            raise RuntimeError(f"dev_module_io window did not end (id {r['id']})")
        time.sleep(0.5)


def _key(p: dict) -> str:
    return f"{p['x']:g},{p['y']:g}"


def _split(lane: dict, rate: float) -> dict:
    total = sum(lane.values())
    return {k: round(rate * v / total, 4) for k, v in sorted(lane.items()) if v > 0} \
        if total > 0 else {}


def plan_belt_tiles(plan: dict) -> set[str]:
    """The "x,y" tile keys of the plan's belts (entities and lines)."""
    out = set()
    for e in plan.get("entities") or []:
        if "belt" in str(e.get("name")) or "splitter" in str(e.get("name")):
            out.add(_key({"x": math.floor(e["x"]) + 0.5, "y": math.floor(e["y"]) + 0.5}))
    for ln in plan.get("lines") or []:
        a, b = ln["from"], ln["to"]
        x0, y0, x1, y1 = (math.floor(v) for v in (a["x"], a["y"], b["x"], b["y"]))
        n = max(abs(x1 - x0), abs(y1 - y0))
        for k in range(n + 1):
            x = x0 + (round(k * (x1 - x0) / n) if n else 0)
            y = y0 + (round(k * (y1 - y0) / n) if n else 0)
            out.add(_key({"x": x + 0.5, "y": y + 0.5}))
    return out


def _apply(lanes: dict, mapping: str) -> dict:
    """A tile's lanes after flowing on with that lane mapping (same, or all onto one side)."""
    if mapping in ("left", "right"):
        both: dict = {}
        for side in ("left", "right"):
            for k, v in (lanes.get(side) or {}).items():
                both[k] = both.get(k, 0) + v
        return {mapping: both, ("right" if mapping == "left" else "left"): {}}
    return {"left": dict(lanes.get("left") or {}), "right": dict(lanes.get("right") or {})}


def plan_inputs(io: dict, plan: dict | None = None) -> dict | None:
    """plan_rates' inputs for the stored plan, from dev_module_io: every belt crossing into the
    module fed at full lane rate (the paste's supply), each lane's items in the proportions seen
    on the original. The input goes on the first belt tile of its path inside the module that
    the plan has (the live module may have belts the stored plan lacks), its lanes mapped
    along the way (side-loads). None when the module also takes something a plan's inputs
    can't say (belts outside it that its inserters pick from, containers, pipes), nothing
    crosses, or a crossing never reaches a belt of the plan."""
    belts = io.get("belts") or {}
    if belts.get("picked") or io.get("sources") or io.get("fluids") or not belts.get("crossings"):
        return None
    tiles = plan_belt_tiles(plan) if plan else None
    out: dict = {}
    for c in belts["crossings"]:
        rate = c.get("lane_rate") or 7.5
        lanes = _apply(c.get("lanes") or {}, c.get("map", "same"))
        key = _key(c["into"])
        steps = list(c.get("path") or [])
        while tiles is not None and key not in tiles:
            if not steps:
                return None
            step = steps.pop(0)
            lanes = _apply(lanes, step.get("map", "same"))
            key = _key(step)
        for lane in ("left", "right"):
            for k, v in _split(lanes.get(lane) or {}, rate).items():
                at = out.setdefault(key, {}).setdefault(lane, ({}, rate))[0]
                at[k] = at.get(k, 0) + v
    # two inputs onto one lane share it: at most a lane's rate
    merged: dict = {}
    for key, by_lane in out.items():
        for lane in ("left", "right"):
            if lane not in by_lane:
                continue
            items, rate = by_lane[lane]
            total = sum(items.values())
            scale = min(1.0, rate / total) if total else 0
            merged.setdefault(key, []).append(
                {**{k: round(v * scale, 4) for k, v in sorted(items.items())}, "lane": lane})
    return merged or None


def gamedata():
    """The planning tools' prototype facts: the newest committed snapshot."""
    from autopilot.planning.gamedata import GameData
    snaps = sorted((Path(__file__).resolve().parents[1] / "companion" / "tests" / "data")
                   .glob("game-*.json"))
    return GameData.load(snaps[-1]) if snaps else None


def plan_rate(plan: dict | None, io: dict, item: str, gd=None) -> dict:
    """The stored plan's rate of `item` by plan_rates (flow.estimate) fed plan_inputs(io):
    {per_s, inputs} or {per_s: None, why}."""
    if not plan:
        return {"per_s": None, "why": "no stored plan"}
    inputs = plan_inputs(io, plan)
    if inputs is None:
        return {"per_s": None, "why": "inputs a plan can't state (belts outside it, containers, "
                                      "pipes) or none"}
    try:
        from autopilot.planning import flow
        gd = gd or gamedata()
        r = flow.estimate(gd, plan, inputs)
    except Exception as e:  # noqa: BLE001 - reported, the fallback is used
        return {"per_s": None, "why": f"plan_rates failed: {e}", "inputs": inputs}
    per_s = (r.get("outputs") or {}).get(item)
    if not per_s:
        return {"per_s": None, "why": f"plan_rates makes no {item}", "inputs": inputs,
                "outputs": r.get("outputs")}
    return {"per_s": per_s, "inputs": inputs, "outputs": r.get("outputs")}


def io_summary(io: dict) -> dict:
    """dev_module_io, short: what crosses the module's edge."""
    b = io.get("belts") or {}
    return {
        "heads": [{"at": _key(x["at"]), "dir": x["at"].get("dir"), "lanes": x.get("lanes"),
                   "lane_rate": x.get("lane_rate")} for x in b.get("heads") or []],
        "crossings": [{"at": _key(x["at"]), "into": _key(x["into"]), "map": x.get("map"),
                       "lanes": x.get("lanes")} for x in b.get("crossings") or []],
        "picked": len(b.get("picked") or []),
        "belts_rebuilt": len(b.get("mirror") or []),
        "sources": [{k: x.get(k) for k in ("kind", "at", "source_at", "items")}
                    for x in io.get("sources") or []],
        "fluids": [{"at": _key(x["entity"]), "fluid": x.get("fluid")}
                   for x in io.get("fluids") or []],
        "outputs": [{"kind": x.get("kind"), "at": x.get("at") or x.get("exit")}
                    for x in io.get("outputs") or []],
        "unsupported": io.get("unsupported") or [],
        "samples": io.get("samples"),
    }


def blueprint_copy_check(h, bbox: dict, item: str, offset: tuple[int, int] | None = None,
                         plan: dict | None = None, seconds: float = JUDGE_S,
                         warmup_s: float = 60, io_s: float = IO_SAMPLE_S,
                         margin: int = PASTE_MARGIN) -> dict:
    """The module in bbox blueprinted and pasted at a free spot (dev_free_spot; `offset` given:
    there), its ghosts revived, fed as the original is (dev_module_io sampled first, then
    dev_paste_feed: the same belts across its edge fed at full rate on the same lanes, drains
    where it outputs) and powered by script (dev_paste_power). After a warm-up, the paste alone
    and the original over the same window. Passes when the paste makes >= TOLERANCE x the
    module's design rate: plan_rates of the stored plan fed those inputs, or else the
    original's best measured rate."""
    area = {k: bbox[k] for k in ("x1", "y1", "x2", "y2")}
    out: dict = {"bbox": area}
    if offset is None:
        spot = h.rcon("dev_free_spot", {**area, "margin": margin})
        out["free_spot"] = {k: spot.get(k) for k in ("ok", "error", "offset", "checked",
                                                     "rejected", "margin")}
        if not spot.get("offset"):
            out.update(passed=False, reason="no_free_spot")
            return out
        dx, dy = spot["offset"]["dx"], spot["offset"]["dy"]
    else:
        dx, dy = offset
    out["offset"] = {"dx": dx, "dy": dy, "auto": offset is None}
    io = module_io(h, area, io_s)
    out["inputs"] = io_summary(io)
    out["plan_rate"] = plan_rate(plan, io, item)
    paste = h.rcon("dev_blueprint_paste", {**area, "dx": dx, "dy": dy, "clear": margin})
    out["paste"] = {k: paste.get(k) for k in ("ok", "error", "blueprinted", "ghosts", "offset",
                                              "pasted", "cleared", "at")}
    if not paste.get("ok") or not paste.get("pasted"):
        out.update(passed=False, reason="paste_failed")
        return out
    pasted = paste["pasted"]
    out["revive"] = h.rcon("dev_revive_ghosts", pasted)
    out["feed"] = h.rcon("dev_paste_feed", {"id": io["id"], "dx": dx, "dy": dy})
    out["power"] = h.rcon("dev_paste_power", pasted)
    # the pasted machines start empty: give them a while before the window
    tick = h.rcon("ap_poll", {})["tick"]
    science_windows(h, [{"item": item, **pasted}], seconds=warmup_s)
    orig, pst = science_windows(h, [{"item": item, **area}, {"item": item, **pasted}],
                                seconds=seconds)
    o, p = round(orig.get("rate_per_s") or 0, 4), round(pst.get("rate_per_s") or 0, 4)
    if out["plan_rate"].get("per_s"):
        design = {"per_s": out["plan_rate"]["per_s"], "source": "plan_rates"}
    else:
        design = {"per_s": o, "source": "original_best"}
    out.update(original=orig, pasted_window=pst, warmup_from_tick=tick, original_rate=o,
               paste_rate=p, design=design, needed_per_s=round(TOLERANCE * design["per_s"], 4),
               ratio_to_original=round(p / o, 3) if o else None,
               offset_ok=paste.get("offset") == {"x": dx, "y": dy})
    problems = []
    if not design["per_s"]:
        problems.append("no_design_rate")
    elif p < TOLERANCE * design["per_s"]:
        problems.append("paste_below_design")
    if not out["offset_ok"]:
        problems.append("offset")
    if out["revive"].get("failed_count"):
        problems.append("revive_failed")
    if (out["feed"].get("failed_count") or 0) or not out["feed"].get("ok", True):
        problems.append("feed_failed")
    if out["power"].get("ok") is False or (out["power"].get("needed")
                                           and not out["power"].get("network_ok")):
        problems.append("power")
    out["problems"] = problems
    out["passed"] = not problems
    return out


TILED_METHODS = ("plan_check", "plan_transform", "plan_tile")


def tiled_check(calls: list[dict]) -> dict | None:
    """How Claude checked a copy of its module against the world (None: it never did): a
    plan_check with tiled that came back ok, or a plan_transform / plan_tile (with save_as)
    whose own check came back ok. {ok, method (the first ok one), by_method {tool: oks}}."""
    seen: dict = {}
    method = None
    for c in calls:
        tool = c.get("tool")
        if tool not in TILED_METHODS:
            continue
        r = c.get("result") or {}
        if tool == "plan_check":
            if not (c.get("args") or {}).get("tiled"):
                continue
            ok = bool(r.get("ok"))
        else:
            check = r.get("check")
            if r.get("status") != "ok" or not isinstance(check, dict):
                continue
            ok = check.get("ok") is True
        name = f"{tool}_tiled" if tool == "plan_check" else tool
        seen[name] = seen.get(name, 0) + (1 if ok else 0)
        if ok and method is None:
            method = name
    if not seen:
        return None
    return {"ok": method is not None, "method": method, "by_method": seen}


def tiled_check_ok(calls: list[dict]) -> bool | None:
    """Whether a copy check came back ok (None: none was made); see tiled_check."""
    t = tiled_check(calls)
    return None if t is None else t["ok"]


# ------------------------------------------------------------------ script_copy (plan_script)
# Fake Claude only (tests/fake_claude.py's script_copy session; the layout script is the test
# author's, under companion/tests/, never shown to Claude). On a fresh map: one script saved, run
# with two parameter sets (save_as a and b), both checked ok, both built by build_plan from items
# given at set-up (dev_give, set-up only), area_status confirming the machines; then a new
# session on the same game (lineage) runs it again and gets the same plan_sha256. The first
# session's script_list, on the fresh map, is empty.

SCRIPT_COPY_OBJECTIVE = "e2e: build two copies of a layout script at two sizes"
SCRIPT_COPY_AGAIN_OBJECTIVE = "e2e: run the layout script again"
SCRIPT_COPY_CAPS = (600, 40, None)  # wall s, calls, game min (the companion's caps)


def _fake_claude():
    tests = Path(__file__).resolve().parents[1] / "companion" / "tests"
    if str(tests) not in sys.path:
        sys.path.insert(0, str(tests))
    import fake_claude
    return fake_claude


def setup_script_copy(h) -> dict:
    """Test set-up: a clear spot near the character, the character beside it, and the items the
    two copies take. Never in a run Claude plays."""
    fc = _fake_claude()
    w, hh = fc.SCRIPT_COPY_AREA
    spot = h.rcon("dev_find", {"what": "clear_area", "w": w + 4, "h": hh + 4})
    if not spot.get("left_top"):
        raise RuntimeError(f"no clear area for script_copy: {spot}")
    x0, y0 = int(spot["left_top"]["x"]) + 2, int(spot["left_top"]["y"]) + 2
    at = h.rcon("dev_teleport", {"x": x0 - 3, "y": y0 + 2}).get("position")
    give = h.rcon("dev_give", {"items": fc.script_copy_items(), "clear": True})
    return {"x0": x0, "y0": y0, "start": at, "inventory": give.get("inventory")}


def script_copy_sessions(x0: int, y0: int) -> tuple[list[dict], list[dict]]:
    return _fake_claude().script_copy_sessions(x0, y0)


def write_session(path: Path, steps: list[dict], session_id: str) -> None:
    path.write_text(json.dumps({"session_id": session_id, "exit_code": 0,
                                "result": "Done. OBJECTIVE COMPLETE", "steps": steps}))


def script_copy_checks(first: list[dict], second: list[dict], x0: int, y0: int) -> dict:
    """The scenario's checks from the two sessions' tool calls (timeline entries)."""
    fc = _fake_claude()
    params = fc.script_copy_params(x0, y0)
    by = [{"tool": c.get("tool"), "result": c.get("result") or {}} for c in first]
    want = [s["call"] for s in script_copy_sessions(x0, y0)[0]]
    checks = {"first_session_calls": [c["tool"] for c in by] == want}
    if not checks["first_session_calls"]:
        return checks
    listed, saved, run_a, run_b, build_a, build_b, area = (c["result"] for c in by)
    machines = (area.get("machines") or {}).get("assembling-machine-1") or {}
    checks.update({
        "fresh_map_script_list_empty": listed.get("scripts_total") == 0,
        "script_saved": saved.get("status") == "ok",
        "runs_ok_with_their_params": all(
            r.get("status") == "ok" and r.get("params") == params[k]
            for r, k in ((run_a, "a"), (run_b, "b"))),
        "both_checked_ok": all((r.get("check") or {}).get("ok") is True
                               for r in (run_a, run_b)),
        "both_saved": (run_a.get("saved"), run_b.get("saved")) == (
            f"{fc.SCRIPT_COPY_NAME}-a", f"{fc.SCRIPT_COPY_NAME}-b"),
        "two_sizes_differ": bool(run_a.get("plan_sha256"))
        and run_a.get("plan_sha256") != run_b.get("plan_sha256"),
        "both_built": all(b.get("status") == "finished"
                          and ((b.get("report") or {}).get("progress") or {}).get("done") is True
                          for b in (build_a, build_b)),
        "area_status_machines": sum(machines.values()) == sum(p["n"] for p in params.values()),
    })
    again = [c.get("result") or {} for c in second if c.get("tool") == "script_run"]
    listed2 = [c.get("result") or {} for c in second if c.get("tool") == "script_list"]
    checks.update({
        "next_session_lists_the_script": bool(listed2)
        and listed2[0].get("scripts_total") == 1,
        "next_session_same_plan_sha256": bool(again) and again[0].get("status") == "ok"
        and again[0].get("plan_sha256") == run_a.get("plan_sha256"),
    })
    return checks
