"""The rate estimate against the real game (2.1.25), server-only (green-science plan, Task 8): a
test-author module built with build_plan, then built again moved one module-width east (the
player's copy and paste), fed from chests by inserters; what the machines make over 5 game minutes
(ap_finished) against flow.estimate for one copy and flow.estimate_tiled for two ("production
roughly doubles").

The module (a test fixture; Claude never sees it) has two chains:
- smelting: an ore chest and a coal chest, each emptied by an inserter onto the two lanes of one
  belt (an inserter drops on the lane past the belt's middle), an inserter from the belt's end
  into a stone furnace (ore and its fuel from one belt), an inserter out into a chest. The
  estimate: the furnace at full speed (0.3125 plates/s, measured in Task 1).
- gears: a plate chest emptied by an inserter onto a belt, an inserter from the belt into an
  assembling machine 2 on iron-gear-wheel, an inserter out into a chest. The estimate: the first
  inserter at its measured chest cap (0.86 plates/s), so 0.43 gears/s, the machine at 29%.
Power: the dev_scene "no_gears" slot's substation and electric-energy-interface, reached through
one set-up pole. Set-up items, chest contents, the recipe set with configure and the scene are
test set-up, not a run."""
import json
import time

import pytest

from autopilot.planning import flow
from autopilot.planning import geometry as g
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData
from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import observe, ok
from test_ingame_place import stock
from test_ingame_validate import SNAPSHOT

WARMUP_TICKS = 3600      # the first plate comes ~15 s after the belt starts (Task 1)
MEASURE_TICKS = 18000    # 5 game minutes
TOLERANCE = 0.15
DX = 13                  # one module width: the copy goes east of the first
ORIGIN = (6, 14)         # the module's (0, 0) in the scene slot: clear of its power corner


def E(name, x, y, d=None, **kw):
    e = {"name": name, "x": x, "y": y, **kw}
    if d:
        e["direction"] = d
    return e


MODULE = {"entities": [
    E("wooden-chest", 0.5, 0.5), E("inserter", 0.5, 1.5, "north"),      # 1 ore chest, 2
    E("wooden-chest", 1.5, 4.5), E("inserter", 1.5, 3.5, "south"),      # 3 coal chest, 4
    *[E("transport-belt", x + 0.5, 2.5, "east") for x in range(5)],     # 5 .. 9
    E("inserter", 4.5, 1.5, "south"), E("stone-furnace", 5, 0),         # 10, 11
    E("inserter", 4.5, -1.5, "south"), E("wooden-chest", 4.5, -2.5),    # 12, 13 plates out
    E("wooden-chest", 7.5, 0.5), E("inserter", 7.5, 1.5, "north"),      # 14 plate chest, 15
    *[E("transport-belt", x + 0.5, 2.5, "east") for x in range(7, 11)],  # 16 .. 19
    E("inserter", 10.5, 1.5, "south"),                                  # 20
    E("assembling-machine-2", 10.5, -0.5, recipe="iron-gear-wheel"),    # 21
    E("inserter", 10.5, -2.5, "south"), E("wooden-chest", 10.5, -3.5),  # 22, 23 gears out
    E("small-electric-pole", 2.5, 1.5), E("small-electric-pole", 5.5, -2.5),
    E("small-electric-pole", 8.5, -0.5),
]}
# chests kept well stocked (the estimate's "a chest kept full"); the real chests get enough for
# the whole measurement
INPUTS = {"1": {"iron-ore": 100}, "3": {"coal": 100}, "14": {"iron-plate": 100}}
FILL = {1: {"iron-ore": 400}, 3: {"coal": 50}, 14: {"iron-plate": 600}}
FURNACE, ASSEMBLER = 11, 21
ITEMS = {"wooden_chest": 5, "inserter": 7, "transport_belt": 9, "stone_furnace": 1,
         "assembling_machine_2": 1, "small_electric_pole": 3}


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")


def run_ticks(h, n):
    r = h.rcon("dev_run_ticks", {"ticks": n})
    assert r["ok"] is True, r
    deadline = time.monotonic() + n / 60 * 2 + 60
    while True:
        p = h.rcon("dev_ping", {})
        if p["paused"] and p["tick"] >= r["until"]:
            return p["tick"]
        assert time.monotonic() < deadline, p
        time.sleep(0.5)


def finished(h, recipe, units):
    r = observe(h, "ap_finished", {"recipe": recipe})
    got = {m["unit_number"]: m["products_finished"] for m in r["machines"]}
    return {u: got[u] for u in units}


def build_copy(h, gd, cid, plan):
    """build_plan the copy (recipes are not build_plan's yet: set with configure, in reach),
    fill its chests; returns {plan index: unit_number}."""
    box = g.bbox(gd, plan)
    teleport(h, (box["x1"] + box["x2"]) / 2, box["y2"] + 2)
    stock(h, **ITEMS)
    bare = {"entities": [{k: x for k, x in e.items() if k != "recipe"}
                         for e in plan["entities"]]}
    act(h, cid, "build_plan", bare)
    s = wait_end(h, cid, timeout_s=120)
    assert s["status"] == "finished", s
    units = {b["index"]: b["unit_number"] for b in s["report"]["built"]}
    assert len(units) == len(plan["entities"])
    act(h, cid + "r", "configure", {"unit_number": units[ASSEMBLER],
                                    "recipe": "iron-gear-wheel"})
    c = wait_end(h, cid + "r")
    assert c["status"] == "finished", c
    for index, items in FILL.items():
        r = h.rcon("dev_insert", {"unit_number": units[index], "items": items})
        assert r["ok"] is True and r["inserted"] == items, r
    return units


def test_a_module_and_its_copy_make_what_the_estimate_says(h, gd):
    one = flow.estimate(gd, MODULE, INPUTS)
    two = flow.estimate_tiled(gd, MODULE, 2, DX, 0, INPUTS)
    print("estimate:", json.dumps({k: one[k] for k in ("outputs", "machines", "bottlenecks")}))
    print("estimate x2:", json.dumps({k: two[k] for k in ("outputs", "copies", "tiled")}))
    plate_est = one["outputs"]["iron-plate"]
    gear_est = one["outputs"]["iron-gear-wheel"]
    assert plate_est == pytest.approx(0.3125) and gear_est == pytest.approx(0.43)
    assert two["outputs"]["iron-plate"] == pytest.approx(2 * plate_est)
    assert two["outputs"]["iron-gear-wheel"] == pytest.approx(2 * gear_est)

    teleport(h, 0, 0)
    start_run(h)
    sc = ok(h, "dev_scene", {"kind": "no_gears"})
    ox, oy = sc["area"]["x1"] + ORIGIN[0], sc["area"]["y1"] + ORIGIN[1]
    # the scene's substation is at slot (4, 4); one pole (set-up) wires it to the module's
    bridge = h.rcon("dev_place", {"name": "small-electric-pole",
                                  "positions": [{"x": sc["area"]["x1"] + 6.5,
                                                 "y": sc["area"]["y1"] + 9.5}]})
    assert len(bridge["unit_numbers"]) == 1, bridge
    first = g.transform(gd, MODULE, ox, oy)
    second = g.transform(gd, MODULE, ox + DX, oy)
    # the plan checked against the world it is built in, with its inputs: fuel reaches the
    # furnace, nothing collides
    both = g.tile(gd, first, 2, DX, 0)
    box = g.bbox(gd, both)
    world = observe(h, "ap_tiles", {"x1": box["x1"] - 4, "y1": box["y1"] - 4,
                                    "x2": box["x2"] + 4, "y2": box["y2"] + 4})
    rep = v.validate_tiling(gd, first, DX, 0, world=world, inputs=INPUTS)
    print("plan_check:", json.dumps({k: rep[k] for k in ("ok", "counts", "tiled")}))
    assert rep["ok"] is True, rep
    assert rep["stats"]["burners"]["fuel_on_belt"] == 2

    u1 = build_copy(h, gd, "F1", first)
    u2 = build_copy(h, gd, "F2", second)
    furnaces, assemblers = [u1[FURNACE], u2[FURNACE]], [u1[ASSEMBLER], u2[ASSEMBLER]]

    run_ticks(h, WARMUP_TICKS)
    p0, g0 = finished(h, "iron-plate", furnaces), finished(h, "iron-gear-wheel", assemblers)
    run_ticks(h, MEASURE_TICKS)
    p1, g1 = finished(h, "iron-plate", furnaces), finished(h, "iron-gear-wheel", assemblers)
    secs = MEASURE_TICKS / 60
    plates = [(p1[u] - p0[u]) / secs for u in furnaces]
    gears = [(g1[u] - g0[u]) / secs for u in assemblers]
    print("measured plates/s per copy:", plates, "gears/s per copy:", gears)
    st = observe(h, "ap_area_status", {"x1": box["x1"] - 1, "y1": box["y1"] - 1,
                                       "x2": box["x2"] + 1, "y2": box["y2"] + 1})
    print("area_status:", json.dumps(st))

    # the lanes: what the world's belts carry on each lane is what the estimate put there
    want = {}
    for b in one["belts"]:
        want.setdefault(b["run"], {"left": set(), "right": set()})[b["lane"]] |= set(b["items"])
    want = {(frozenset(w["left"]), frozenset(w["right"])) for w in want.values()}
    seen = {(frozenset(k for k, n in r["items"]["left"].items() if n),
             frozenset(k for k, n in r["items"]["right"].items() if n)) for r in st["runs"]}
    assert seen == want, (seen, want)

    # one copy: the estimate within 15 %
    assert plates[0] == pytest.approx(plate_est, rel=TOLERANCE), (plates, plate_est)
    assert gears[0] == pytest.approx(gear_est, rel=TOLERANCE), (gears, gear_est)
    # two copies: the two-copy estimate, and about twice one copy
    assert sum(plates) == pytest.approx(two["outputs"]["iron-plate"], rel=TOLERANCE)
    assert sum(gears) == pytest.approx(two["outputs"]["iron-gear-wheel"], rel=TOLERANCE)
    assert sum(plates) / plates[0] == pytest.approx(2, rel=TOLERANCE)
    assert sum(gears) / gears[0] == pytest.approx(2, rel=TOLERANCE)
