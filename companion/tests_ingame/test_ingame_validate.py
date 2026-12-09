"""The validator against the real game (2.1.25), server-only (green-science plan, Task 7): a
test-author power module on a lake shore (offshore pump -> pipe-to-ground pair -> boiler ->
steam engine, a pole, an inserter feeding the boiler from a belt) checked with the world read by
ap_tiles, built with build_plan, then run: ap_area_status shows nothing unpowered. And the
footprint rule measured: what the game lets stand beside an offshore pump (dev_can_place) is what
the validator says. The plan is a test fixture; Claude never sees it. Set-up items, coal in the
boiler and dev_remove are test set-up, not a run."""
import json
from pathlib import Path

import pytest

from autopilot.planning import geometry as g
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData
from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import observe
from test_ingame_place import stock
from test_ingame_place_line import run_ticks

SNAPSHOT = Path(__file__).parents[1] / "tests" / "data" / "game-2.1.25.json"
MARGIN = 10

# The module facing north at a pump on tile (0, 0) (pump centre (0.5, 0.5), water to the north).
CANON = {
    "entities": [
        {"name": "offshore-pump", "x": 0.5, "y": 0.5, "direction": "north"},
        {"name": "boiler", "x": 1, "y": 6.5, "direction": "east"},
        {"name": "steam-engine", "x": 4.5, "y": 6.5, "direction": "east"},
        {"name": "inserter", "x": 0.5, "y": 8.5, "direction": "south"},
        *[{"name": "transport-belt", "x": x + 0.5, "y": 9.5, "direction": "east"}
          for x in range(-3, 2)],
        {"name": "small-electric-pole", "x": 2.5, "y": 9.5},
    ],
    "lines": [{"item": "pipe", "from": {"x": 0.5, "y": 1.5}, "to": {"x": 0.5, "y": 4.5}}],
}


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def placed(plan: dict, pump: dict, mirror: bool) -> dict:
    """CANON turned to the pump's direction (about the pump's centre) and moved onto it."""
    d = pump["direction"]

    def point(x, y):
        rx, ry = x - 0.5, y - 0.5
        if mirror:
            rx = -rx
        rx, ry = g.rotate_vector(rx, ry, d)
        return pump["x"] + rx, pump["y"] + ry

    def turn(direction):
        if mirror and direction in ("east", "west"):
            direction = g.opposite(direction)
        return g.turn(direction, g.DIRECTIONS.index(d))

    ents = []
    for e in plan["entities"]:
        x, y = point(e["x"], e["y"])
        ents.append({**e, "x": x, "y": y, "direction": turn(e.get("direction", "north"))})
    lines = []
    for ln in plan["lines"]:
        a, b = point(ln["from"]["x"], ln["from"]["y"]), point(ln["to"]["x"], ln["to"]["y"])
        lines.append({**ln, "from": {"x": a[0], "y": a[1]}, "to": {"x": b[0], "y": b[1]}})
    return {"entities": ents, "lines": lines}


def world_around(h, gd, plan):
    box = g.bbox(gd, plan)
    area = {"x1": box["x1"] - MARGIN, "y1": box["y1"] - MARGIN, "x2": box["x2"] + MARGIN,
            "y2": box["y2"] + MARGIN}
    assert area["x2"] - area["x1"] <= 64 and area["y2"] - area["y1"] <= 64
    return observe(h, "ap_tiles", area)


def test_power_module_checks_ok_builds_and_runs_powered(h, gd):
    teleport(h, 0, 0)
    start_run(h)
    pump = h.rcon("dev_pump_line", {"length": 8})
    assert pump.get("ok") is True, pump
    pump = pump["pump"]
    tried = []
    for mirror in (False, True):
        plan = placed(CANON, pump, mirror)
        rep = v.validate(gd, plan, world_around(h, gd, plan))
        tried.append(rep)
        if rep["ok"] and "obstacle" not in rep["counts"]:
            break
    else:
        pytest.fail(f"no clean spot at the pump {pump}: {json.dumps(tried)}")
    print("plan_check:", json.dumps(rep))
    # the boiler's belt comes in from outside the plan: what it carries is unknown
    assert set(rep["counts"]) <= {"fuel_lane_unknown", "belt_dead_end"}, rep
    assert rep["stats"]["pipes"] == {"plain": 0, "underground": 2}
    assert rep["stats"]["power"]["covered"] == rep["stats"]["power"]["electric"] == 2

    box = g.bbox(gd, plan)
    teleport(h, (box["x1"] + box["x2"]) / 2, box["y2"] + 2)
    stock(h, offshore_pump=1, boiler=1, steam_engine=1, inserter=1, transport_belt=5,
          small_electric_pole=1, pipe_to_ground=2)
    act(h, "VAL", "build_plan", plan)
    s = wait_end(h, "VAL", timeout_s=90)
    h.built.extend(b["unit_number"] for b in s["report"].get("built") or [])
    assert s["status"] == "finished", s
    assert len(s["report"]["built"]) == 12
    boiler = next(b for b in s["report"]["built"] if b["name"] == "boiler")
    r = h.rcon("dev_insert", {"unit_number": boiler["unit_number"], "items": {"coal": 10}})
    assert r["ok"] is True, r
    run_ticks(h, 600)
    st = observe(h, "ap_area_status", {"x1": box["x1"] - 1, "y1": box["y1"] - 1,
                                       "x2": box["x2"] + 1, "y2": box["y2"] + 1})
    print("area_status:", json.dumps(st))
    statuses = {k for m in st["machines"].values() for k in m}
    statuses |= set(st.get("inserters") or {})
    assert not statuses & {"no_power", "low_power", "disabled"}, st
    # the world now holds the module exactly as planned: checked again, it is already built
    again = v.validate(gd, plan, world_around(h, gd, plan))
    print("again:", json.dumps(again["stats"]["world"]))
    assert again["stats"]["world"]["already_built"] == 12
    assert "collides_with_world" not in again["counts"], again


def test_the_footprint_rule_is_the_games(h, gd):
    """Beside an offshore pump on the shore: the game's manual placement check
    (dev_try_place, create false) agrees with geometry.collide for belts, chests, poles and a
    second pump on the land tiles around it."""
    teleport(h, 0, 0)
    spot = h.rcon("dev_pump_line", {"length": 4})
    assert spot.get("ok") is True, spot
    p = spot["pump"]
    vx, vy = g.VECTORS[p["direction"]]
    sx, sy = -vy, vx
    teleport(h, p["x"] - 4 * vx + 3 * sx, p["y"] - 4 * vy + 3 * sy)
    stock(h, offshore_pump=2, transport_belt=2, wooden_chest=2, small_electric_pole=2)
    made = h.rcon("dev_try_place", {"name": "offshore-pump", "x": p["x"], "y": p["y"],
                                    "direction": p["direction"], "create": True})
    assert made.get("created"), made
    h.built.append(made["created"]["unit_number"])
    pump = {"name": "offshore-pump", "x": p["x"], "y": p["y"], "direction": p["direction"]}
    seen = []
    for name in ("transport-belt", "wooden-chest", "small-electric-pole", "offshore-pump"):
        for side in (1, -1):
            for back in (0, 1):  # the pump's row and the row behind it (land)
                e = {"name": name, "x": p["x"] + side * sx - back * vx,
                     "y": p["y"] + side * sy - back * vy, "direction": p["direction"]}
                r = h.rcon("dev_try_place", {**e, "create": False})
                game_ok = r["can_place"]["manual"]
                ours = not g.collide(gd, pump, e)
                seen.append((name, side, back, game_ok, ours))
                if name != "offshore-pump":  # a lone pump there also needs water ahead
                    assert game_ok == ours, (e, r)
                elif not ours:
                    assert game_ok is False, (e, r)
    print("beside the pump:", seen)
    # the measured cases: a belt beside the pump places, a second pump beside it doesn't
    assert ("transport-belt", 1, 0, True, True) in seen
    assert ("offshore-pump", 1, 0, False, False) in seen
