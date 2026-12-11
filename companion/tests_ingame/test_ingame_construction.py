"""Ghosts, deconstruction orders and robots against the real game (2.1.25), server-only.

autopilot-devtools sets up a roboport with construction robots, power (an electric energy
interface) and a provider chest holding the items (dev_roboport); the test character stands far
from everything, so every build is a ghost out of reach that the robots build. Claude's side is
the mod's own: place_ghost, build_plan as_ghosts, deconstruct_mark, cancel_ghosts, the network
read and the construction_stalled alert."""
import time

import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import ok, take_events, wait_ticks
from test_ingame_place import at, stock

SPAN = 34


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    harness.units = []
    yield harness
    end_any_run(harness)
    harness.rcon("dev_personal_roboport", {"clear": True})
    harness.rcon("dev_speed", {"speed": 1})
    clean(harness)


def clean(h):
    for cx, cy in getattr(h, "centres", []):
        units = [e["unit_number"] for e in at(h, cx, cy, radius=45)
                 if e.get("unit_number") and e["name"] in (
                     "roboport", "passive-provider-chest", "medium-electric-pole",
                     "electric-energy-interface", "stone-furnace", "transport-belt",
                     "wooden-chest", "assembling-machine-1", "entity-ghost", "iron-chest")]
        if units:
            h.rcon("dev_remove", {"unit_numbers": units})
    h.centres = []


def site(h, items, robots=4, power=True):
    """A clear area with a roboport at its left and a chest of `items`; returns (x0, y0)."""
    r = h.rcon("dev_find", {"what": "clear_area", "w": SPAN, "h": 16})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"]
    h.centres = [(x0 + SPAN / 2, y0 + 8)]
    port = ok(h, "dev_roboport", {"x": x0 + 3, "y": y0 + 8, "robots": robots, "items": items,
                                  "power": power})
    assert port["network"], port
    teleport(h, 0, 0)
    stock(h)
    return x0, y0


def seen(h, name, x, y):
    return [e for e in at(h, x, y) if e["name"] == name]


def wait_until(h, cond, timeout_game_ticks=3600):
    waited = 0
    while waited < timeout_game_ticks:
        if cond():
            return True
        wait_ticks(h, f"w{waited}", 300)
        waited += 300
    return cond()


def network(h, **args):
    return ok(h, "ap_network", args)


def test_a_ghost_out_of_reach_is_built_by_the_robots(h):
    x0, y0 = site(h, {"stone-furnace": 2})
    start_run(h)
    gx, gy = x0 + 30, y0 + 8
    act(h, "g1", "place_ghost", {"name": "stone-furnace", "x": gx, "y": gy})
    s = wait_end(h, "g1")
    assert s["status"] == "finished", s
    assert s["report"]["ghost"]["name"] == "stone-furnace"
    me = ok(h, "ap_observe_self")
    assert abs(me["position"]["x"] - gx) > 11           # out of reach
    assert seen(h, "entity-ghost", gx, gy)
    n = network(h)
    print("network:", n)
    assert n["pending"]["ghosts"] == 1 and n["networks"][0]["construction"]["total"] == 4
    assert wait_until(h, lambda: seen(h, "stone-furnace", gx, gy))
    assert not seen(h, "entity-ghost", gx, gy)
    assert network(h)["pending"]["ghosts"] == 0


def test_build_plan_as_ghosts_is_built_by_the_robots(h):
    x0, y0 = site(h, {"stone-furnace": 1, "wooden-chest": 1, "transport-belt": 4})
    start_run(h)
    act(h, "p1", "build_plan", {
        "as_ghosts": True,
        "entities": [{"name": "stone-furnace", "x": x0 + 22, "y": y0 + 10},
                     {"name": "wooden-chest", "x": x0 + 26.5, "y": y0 + 10.5}],
        "lines": [{"item": "transport-belt", "from": {"x": x0 + 20.5, "y": y0 + 3.5},
                   "to": {"x": x0 + 23.5, "y": y0 + 3.5}}]})
    s = wait_end(h, "p1")
    print("PLAN", s["report"].get("failed"), s["report"].get("detail"))
    assert s["status"] == "finished", s
    r = s["report"]
    print("plan:", r)
    assert r["ghost_count"] == 6 and r["by_name"]["transport-belt"] == 4
    assert r["need"]["stone-furnace"] == 1
    assert network(h)["pending"]["ghosts"] == 6

    def done():
        return (seen(h, "stone-furnace", x0 + 22, y0 + 10) and
                seen(h, "wooden-chest", x0 + 26.5, y0 + 10.5) and
                seen(h, "transport-belt", x0 + 23.5, y0 + 3.5))
    assert wait_until(h, done, 5400)
    assert network(h)["pending"]["ghosts"] == 0


def test_a_deconstruction_mark_is_carried_out_by_the_robots(h):
    x0, y0 = site(h, {})
    cx, cy = x0 + 26.5, y0 + 10.5
    r = ok(h, "dev_place", {"name": "wooden-chest", "positions": [{"x": cx, "y": cy}]})
    assert len(r["unit_numbers"]) == 1
    start_run(h)
    act(h, "m1", "deconstruct_mark", {"x1": cx - 2, "y1": cy - 2, "x2": cx + 2, "y2": cy + 2,
                                      "kinds": ["buildings"]})
    s = wait_end(h, "m1")
    assert s["status"] == "finished" and s["report"]["marked"] == 1, s
    assert s["report"]["by_name"] == {"wooden-chest": 1}
    assert network(h)["pending"]["deconstruct"] in (0, 1)  # robots may already be on it
    assert wait_until(h, lambda: not seen(h, "wooden-chest", cx, cy), 5400)


def test_cancel_ghosts_removes_the_ghost_before_robots_build_it(h):
    x0, y0 = site(h, {}, robots=0, power=False)
    start_run(h)
    act(h, "g", "place_ghost", {"name": "wooden-chest", "x": x0 + 20.5, "y": y0 + 8.5})
    assert wait_end(h, "g")["status"] == "finished"
    assert seen(h, "entity-ghost", x0 + 20.5, y0 + 8.5)
    act(h, "c", "cancel_ghosts", {"x1": x0 + 18, "y1": y0 + 6, "x2": x0 + 24, "y2": y0 + 11})
    s = wait_end(h, "c")
    assert s["status"] == "finished" and s["report"]["removed"] == 1, s
    assert not seen(h, "entity-ghost", x0 + 20.5, y0 + 8.5)


def test_a_ghost_with_no_item_in_the_network_is_reported_and_alerts(h):
    x0, y0 = site(h, {"stone-furnace": 1})
    start_run(h)
    take_events(h)
    gx, gy = x0 + 28.5, y0 + 6.5
    act(h, "g", "place_ghost", {"name": "assembling-machine-1", "x": gx, "y": gy})
    assert wait_end(h, "g")["status"] == "finished"
    n = network(h)
    print("blocked:", n["blocked"])
    miss = n["blocked"]["missing_items"]["assembling-machine-1"]
    assert miss["ghosts"] == 1 and miss["have"] == 0 and miss["need"] == 1
    assert n["networks"][0]["storage"]["top"][0]["name"] == "stone-furnace"
    h.rcon("dev_speed", {"speed": 4})
    wait_ticks(h, "long", 12600)                         # three minutes of game time and a scan
    ev = [e for e in take_events(h) if e["event"] == "construction_stalled"]
    print("construction_stalled:", ev)
    assert len(ev) == 1
    assert ev[0]["groups"][0]["reason"] == "missing_items"
    assert ev[0]["groups"][0]["item"] == "assembling-machine-1"
    assert ev[0]["groups"][0]["oldest_minutes"] >= 3


def test_personal_roboport_builds_ghosts_near_the_character(h):
    teleport(h, 0, 0)
    stock(h)
    r = ok(h, "dev_personal_roboport", {"robots": 2, "items": {"wooden-chest": 1}})
    assert r["roboport_equipment"] is True, r
    h.centres = [(0, 0)]
    start_run(h)
    me = ok(h, "ap_observe_self")
    print("personal:", me.get("personal_network"))
    assert me["personal_network"]["construction"]["total"] >= 2
    assert me["personal_network"]["ghosts_in_range"] == 0
    act(h, "g", "place_ghost", {"name": "wooden-chest", "x": 6.5, "y": 6.5})
    assert wait_end(h, "g")["status"] == "finished"
    assert ok(h, "ap_observe_self")["personal_network"]["ghosts_in_range"] == 1
    assert wait_until(h, lambda: seen(h, "wooden-chest", 6.5, 6.5), 3600)
    assert ok(h, "ap_observe_self")["personal_network"]["ghosts_in_range"] == 0
    ok(h, "dev_personal_roboport", {"clear": True})


def test_the_alert_scan_costs_little_per_tick_with_hundreds_of_ghosts(h):
    from autopilot import perf
    x0, y0 = site(h, {}, robots=0, power=False)
    start_run(h)
    for k in range(4):                                   # 4 x 60 wooden chests, none reachable
        act(h, f"p{k}", "build_plan", {"as_ghosts": True, "entities": [
            {"name": "wooden-chest", "x": x0 + 8 + (i % 20), "y": y0 + 1 + k * 3.5 + i // 20}
            for i in range(60)]})
        assert wait_end(h, f"p{k}")["status"] == "finished"
    assert network(h)["pending"]["ghosts"] == 240
    h.rcon("ap_perf", {"reset": True})
    wait_ticks(h, "w", 2400)
    mod = perf.mod_perf(h.rcon("ap_perf", {}))
    print("perf:", mod["per_tick_ms"], mod["calls"])
    assert mod["calls"]["tick_construction"] >= 2000
    assert mod["per_tick_ms"]["tick_construction"] < 0.1, mod
