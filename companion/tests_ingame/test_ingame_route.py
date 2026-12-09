"""Underground belts' ends and the router against the real game (2.1.25), server-only
(green-science plan, Task 9). Measured: which way an underground belt's direction points for
its input and its output, whether the order they are built in matters, what create_entity makes
without a type, what stops a pair. Then routes from route.route on the ground ap_tiles reads,
checked by the validator, built with build_plan: a belt route crossing a trunk underground
carries plates into a chest; a pipe route from an offshore pump to a boiler 30 tiles away fills
the boiler. The ends of each route are the test author's (Claude never sees them); set-up items,
scenes and dev_remove are test set-up, not a run."""
import json
from pathlib import Path

import pytest

from autopilot.planning import geometry as g
from autopilot.planning import route as R
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData
from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import observe
from test_ingame_place import stock
from test_ingame_flow import run_ticks

SNAPSHOT = Path(__file__).parents[1] / "tests" / "data" / "game-2.1.25.json"
BLOCK = 64  # ap_tiles' largest side


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def ground(h, x1, y1, x2, y2):
    """ap_tiles over the box in blocks of at most 64, merged (as GameClient.tiles does)."""
    out = {"water": {}, "resources": {}, "obstacles": {}, "cliffs": [], "entities": [],
           "uncharted": []}
    seen = set()
    for bx in range(x1, x2, BLOCK):
        for by in range(y1, y2, BLOCK):
            r = observe(h, "ap_tiles", {"x1": bx, "y1": by, "x2": min(bx + BLOCK, x2),
                                        "y2": min(by + BLOCK, y2)})
            assert not r.get("truncated"), r.get("entities_total")
            for key in ("water", "resources"):
                for name, lst in (r.get(key) or {}).items():
                    out[key].setdefault(name, []).extend(lst)
            for name, lst in (r.get("obstacles") or {}).items():
                out["obstacles"].setdefault(name, []).extend(lst)
            out["cliffs"].extend(r.get("cliffs") or [])
            for ch in r.get("uncharted") or []:
                if tuple(ch) not in seen:
                    seen.add(tuple(ch))
                    out["uncharted"].append(ch)
            for e in r.get("entities") or []:
                k = (e["name"], e["x"], e["y"])
                if k not in seen:
                    seen.add(k)
                    out["entities"].append(e)
    return out


def route_ground(h, start, goal):
    x1 = int(min(start["x"], goal["x"]) // 1) - R.MARGIN
    y1 = int(min(start["y"], goal["y"]) // 1) - R.MARGIN
    x2 = int(max(start["x"], goal["x"]) // 1) + R.MARGIN + 1
    y2 = int(max(start["y"], goal["y"]) // 1) + R.MARGIN + 1
    return ground(h, x1, y1, x2, y2)


def build(h, cid, plan, timeout_s=120):
    act(h, cid, "build_plan", plan)
    s = wait_end(h, cid, timeout_s=timeout_s)
    h.built.extend(b["unit_number"] for b in s["report"].get("built") or [])
    return s


# ------------------------------------------------------------------ underground belts' ends

def test_underground_belt_ends_as_measured(h):
    m = h.rcon("dev_measure_underground_ends", {})
    print("underground ends:", json.dumps(m))
    # direction is the way items travel for both ends: an input and an output facing east pair
    assert [(b["type"], b["direction"], b["neighbour"]) for b in m["typed_east"]] == [
        ("input", "east", 3), ("output", "east", 0)]
    # built output first, they pair all the same: the order doesn't matter with a type
    assert [(b["type"], b["neighbour"]) for b in m["output_first"]] == [
        ("output", 0), ("input", 3)]
    # without a type create_entity makes an input every time (the fallback must give one)
    assert [(b["type"], b["neighbour"]) for b in m["untyped"]] == [
        ("input", "none"), ("input", "none")]
    # rotate flips the end and turns it round
    assert m["rotate_returned"] is True
    assert (m["rotated"][0]["type"], m["rotated"][0]["direction"]) == ("output", "west")
    # what stops a pair: the first of its name ahead takes it, unless it is an exit facing on
    assert m["input_between"][0]["neighbour"] == "none"
    assert m["input_between"][1]["neighbour"] == 4
    assert m["output_back_between"][0]["neighbour"] == "none"
    assert m["other_tier_between"][0]["neighbour"] == 4


def test_build_plan_builds_the_exit_first_and_the_pair_connects(h, gd):
    """The exit nearest the character is built first (nearest first); with its type it pairs
    with the entrance built after it. Without types build_plan gives them by the validator's
    rule. ap_tiles reads the ends back."""
    teleport(h, 0, 0)
    start_run(h)
    sc = h.rcon("dev_scene", {"kind": "furnace"})  # a cleared, charted slot
    ox, oy = sc["area"]["x1"], sc["area"]["y1"]
    for e in sc.get("furnace") and [sc["furnace"]] or []:
        h.rcon("dev_remove", {"unit_numbers": [e["unit_number"]]})
    teleport(h, ox + 4, oy + 10)
    stock(h, underground_belt=4)
    plan = {"entities": [
        {"name": "underground-belt", "x": ox + 12.5, "y": oy + 10.5, "direction": "west",
         "type": "input"},
        {"name": "underground-belt", "x": ox + 8.5, "y": oy + 10.5, "direction": "west",
         "type": "output"},
        # untyped: entrance at x 8 facing east, exit at x 12 (by the rule)
        {"name": "underground-belt", "x": ox + 12.5, "y": oy + 14.5, "direction": "east"},
        {"name": "underground-belt", "x": ox + 8.5, "y": oy + 14.5, "direction": "east"},
    ]}
    rep = v.validate(gd, plan)
    assert "belt_underground_unpaired" not in rep["counts"], rep
    s = build(h, "UG", plan)
    assert s["status"] == "finished", s
    r = s["report"]
    print("order:", r["order"], "built:", r["built"])
    order = [o["index"] for o in r["order"]]
    assert order == [2, 1, 3, 4]  # both exits (2; 3 by the rule) before their entrances
    types = {b["index"]: (b["type"], b["direction"]) for b in r["built"]}
    assert types == {1: ("input", "west"), 2: ("output", "west"), 3: ("output", "east"),
                     4: ("input", "east")}
    w = observe(h, "ap_tiles", {"x1": ox + 6, "y1": oy + 8, "x2": ox + 16, "y2": oy + 17})
    got = sorted((e["x"] - ox, e["y"] - oy, e.get("direction", "north"),
                  e["belt_to_ground_type"]) for e in w["entities"]
                 if e["name"] == "underground-belt")
    assert got == [(8.5, 10.5, "west", "output"), (8.5, 14.5, "east", "input"),
                   (12.5, 10.5, "west", "input"), (12.5, 14.5, "east", "output")]
    # the world read back pairs as the plan did
    again = v.validate(gd, plan, w)
    assert again["stats"]["world"]["already_built"] == 4, again["stats"]
    assert "belt_underground_unpaired" not in again["counts"], again


# ------------------------------------------------------------------ routes built

def test_belt_route_crosses_a_trunk_underground_and_carries_plates(h, gd):
    teleport(h, 0, 0)
    start_run(h)
    sc = h.rcon("dev_scene", {"kind": "route_belt"})
    start, goal = sc["start"], sc["goal"]
    world = route_ground(h, start, goal)
    assert not world["uncharted"], world["uncharted"]
    r = R.route(gd, "belt", start, goal, world=world)
    print("route:", json.dumps(r))
    assert "error" not in r, r
    assert r["check"]["ok"] is True, r["check"]
    assert r["pairs"] == 1 and r["turns"] == 0
    ug = [e for e in r["plan"]["entities"] if e["name"] == "underground-belt"]
    assert ug[0]["x"] < sc["trunk_x"] < ug[1]["x"]
    assert len(json.dumps(r)) < 8000
    teleport(h, goal["x"] - 2, goal["y"] + 3)
    stock(h, **{k.replace("-", "_"): n for k, n in r["items"].items()})
    s = build(h, "RB", r["plan"])
    assert s["status"] == "finished", s
    assert {b.get("type") for b in s["report"]["built"]} >= {"input", "output"}
    run_ticks(h, 2400)  # 28 tiles at 1.875 tiles/s, then a burner inserter (0.86/s)
    chest = h.rcon("dev_insert", {"unit_number": sc["chest"]["unit_number"], "items": {}})
    print("chest:", chest)
    assert chest["contents"].get("iron-plate", 0) >= 5, chest
    # the trunk stayed empty: nothing leaked onto it
    trunk = observe(h, "ap_area_status", {"x1": int(sc["trunk_x"]) - 1, "y1": int(goal["y"]) - 20,
                                          "x2": int(sc["trunk_x"]) + 1,
                                          "y2": int(goal["y"]) + 20})
    print("trunk:", json.dumps(trunk)[:1500])
    south = [run for run in trunk["runs"] if run["direction"] == "south"]
    assert south and all(run["state"] == "empty" for run in south), trunk


def boiler_at(gd, goal_tile, u):
    """A boiler whose water input takes from goal_tile + u: its direction and position."""
    for d in g.DIRECTIONS:
        w = g.where(gd, "boiler", 0, 0, d)
        for c in w.get("fluid_connections") or []:
            if c["type"] == "normal" and c["direction"] == g.opposite(u) and \
                    c.get("production_type") != "output" and c.get("filter") != "steam":
                # c["target"] must land on goal_tile's centre
                tx, ty = g.tile_centre(goal_tile)["x"], g.tile_centre(goal_tile)["y"]
                dx, dy = tx - c["target"]["x"], ty - c["target"]["y"]
                pos = w["position"]
                return d, pos["x"] + dx, pos["y"] + dy
    raise AssertionError("no boiler direction")


def test_pipe_route_from_an_offshore_pump_fills_a_boiler_30_tiles_away(h, gd):
    teleport(h, 0, 0)
    start_run(h)
    spot = h.rcon("dev_pump_line", {"length": 36})
    assert spot.get("pump"), spot
    p, a = spot["pump"], spot["from"]
    u = next(d for d, vec in g.VECTORS.items()
             if (vec[0], vec[1]) == (int(round(a["x"] - p["x"])), int(round(a["y"] - p["y"]))))
    start_tile = g.tile_of(a["x"], a["y"])
    goal_tile = (start_tile[0] + 30 * g.VECTORS[u][0], start_tile[1] + 30 * g.VECTORS[u][1])
    bd, bx, by = boiler_at(gd, goal_tile, u)
    setup = {"entities": [{"name": "offshore-pump", "x": p["x"], "y": p["y"],
                           "direction": p["direction"]},
                          {"name": "boiler", "x": bx, "y": by, "direction": bd}]}
    h.rcon("dev_chart", {"x1": min(start_tile[0], goal_tile[0]) - 40,
                         "y1": min(start_tile[1], goal_tile[1]) - 40,
                         "x2": max(start_tile[0], goal_tile[0]) + 40,
                         "y2": max(start_tile[1], goal_tile[1]) + 40})
    teleport(h, a["x"], a["y"])
    stock(h, offshore_pump=1, boiler=1)
    s = build(h, "PB", setup)
    assert s["status"] == "finished", s
    boiler = next(b for b in s["report"]["built"] if b["name"] == "boiler")
    start = {**g.tile_centre(start_tile), "direction": u}
    goal = {**g.tile_centre(goal_tile), "direction": u}
    world = route_ground(h, start, goal)
    r = R.route(gd, "pipe", start, goal, world=world)
    print("route:", json.dumps(r))
    assert "error" not in r, r
    assert r["check"]["ok"] is True, r["check"]
    names = {}
    for e in r["plan"]["entities"]:
        names[e["name"]] = names.get(e["name"], 0) + 1
    assert r["pairs"] == 3 and names == {"pipe-to-ground": 6}, r  # 31 tiles: three pairs
    # the whole thing (pump, pipes, boiler) as one plan in the world: one fluid, connected
    whole = {"entities": setup["entities"] + r["plan"]["entities"]}
    full = v.validate(gd, whole, route_ground(h, start, goal))
    assert "pipe_underground_unpaired" not in full["counts"], full
    teleport(h, (a["x"] + goal["x"]) / 2, (a["y"] + goal["y"]) / 2 + 3)
    stock(h, **{k.replace("-", "_"): n for k, n in r["items"].items()})
    s = build(h, "PR", r["plan"])
    assert s["status"] == "finished", s
    run_ticks(h, 120)
    at = h.rcon("dev_at", {"x": boiler["position"]["x"], "y": boiler["position"]["y"]})
    fluid = next(e for e in at["entities"] if e["name"] == "boiler").get("fluid") or {}
    print("boiler:", at)
    assert fluid.get("water", 0) > 100, at
