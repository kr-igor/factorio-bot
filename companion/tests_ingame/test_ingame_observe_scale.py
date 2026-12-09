"""Observation at scale against the real game (2.1.25), server-only (green-science plan, Task 3):
ap_area_status, ap_power, ap_pollution, ap_tiles, ap_finished and the attacked / power_low /
pollution_at_spawner game events. The factories are built by autopilot-devtools (dev_scene: script
entities on the player force, set-up items allowed: this is a test, not a run); time passes with
the run's own `wait`. Every reply is checked to stay under 8 KB (the plan's size rule) and to leave
the game paused at the same tick."""
import json

import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, teleport, wait_end

MAX_BYTES = 8192


def ok(h, cmd, args=None, timeout_s=10.0):
    r = h.rcon(cmd, {} if args is None else args, timeout_s=timeout_s)
    assert r["ok"] is True, r
    return r


def observe(h, cmd, args=None):
    """An observation: under 8 KB, no game time passes."""
    before = poll(h)
    r = ok(h, cmd, args, timeout_s=30)
    size = len(json.dumps(r, separators=(",", ":")))
    assert size <= MAX_BYTES, (cmd, size)
    after = poll(h)
    assert after["tick"] == before["tick"] and after["paused"] is True
    return r


def wait_ticks(h, cid, ticks):
    act(h, cid, "wait", {"ticks": ticks})
    s = wait_end(h, cid, timeout_s=ticks / 60 * 3 + 30)
    assert s["status"] == "finished", s
    return s


def take_events(h):
    r = ok(h, "ap_poll", {"game_events": True})
    ev = r.get("game_events")
    return [] if ev in (None, {}) else ev


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    start_run(harness)
    take_events(harness)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")


def test_an_assembler_without_gears_lacks_gears(h):
    sc = ok(h, "dev_scene", {"kind": "no_gears"})
    wait_ticks(h, "w1", 120)
    r = observe(h, "ap_area_status", sc["area"])
    print("no_gears:", json.dumps(r))
    unit = sc["assembler"]["unit_number"]
    p = [x for x in r["problems"] if x["unit_number"] == unit]
    assert len(p) == 1, r
    # burner-inserter: 1 plate + 1 gear; two crafts need 2 gears, the 10 plates cover the plates
    assert p[0]["lacks"] == {"iron-gear-wheel": 2}, p
    assert p[0]["recipe"] == "burner-inserter" and p[0]["status"] != "working"
    assert r["machines"]["assembling-machine-1"] == {p[0]["status"]: 1}


def test_a_belt_into_a_full_chest_is_backed_up(h):
    sc = ok(h, "dev_scene", {"kind": "full_chest"})
    assert sc["chest_free"] == 0
    wait_ticks(h, "w1", 600)
    r = observe(h, "ap_area_status", sc["area"])
    print("full_chest:", json.dumps(r))
    runs = [x for x in r["runs"] if x["from"] == sc["first_belt"]["position"]]
    assert len(runs) == 1, r["runs"]
    run = runs[0]
    assert run["state"] == "backed_up" and run["belts"] == 8, run
    assert run["to"] == sc["last_belt"]["position"] and run["direction"] == "east"
    assert run["fill"]["left"] >= 0.9 and run["fill"]["right"] >= 0.9
    assert set(run["items"]["left"]) == {"iron-plate"}
    assert r["inserters"] and "working" not in r["inserters"], r["inserters"]


def test_power_production_meets_demand_then_power_low_when_the_coal_runs_out(h):
    sc = ok(h, "dev_scene", {"kind": "power", "coal": 1})
    wait_ticks(h, "w1", 300)
    r = observe(h, "ap_power", {"unit_number": sc["pole"]["unit_number"]})
    print("power, running:", json.dumps(r))
    net = r["networks"][0]
    assert net["network"] == sc["network"] and net["poles"] == 1 and r["networks_total"] == 1
    assert net["satisfaction"] == 1
    # 3 assembling machines 1 at 75 kW + 2.5 kW drain each: 232.5 kW asked and given
    assert net["demand_w"] == pytest.approx(232500, rel=0.02), net
    assert net["transfer_w"] == pytest.approx(net["demand_w"], rel=0.02), net
    assert net["production_max_w"] >= net["demand_w"]
    m = net["minute"]
    assert m["production_w"] == pytest.approx(m["consumption_w"], rel=0.02), m
    assert [c["name"] for c in m["consumers"]] == ["assembling-machine-1"]
    assert [c["name"] for c in m["producers"]] == ["steam-engine"]
    every = observe(h, "ap_power")
    assert sc["network"] in [n["network"] for n in every["networks"]] or \
        every["networks_total"] > len(every["networks"])
    made = observe(h, "ap_finished", {"recipe": "iron-gear-wheel"})
    mine = {a["unit_number"] for a in sc["assemblers"]}
    ours = [m for m in made["machines"] if m["unit_number"] in mine]
    assert len(ours) == 3 and all(m["products_finished"] > 0 for m in ours), made
    assert made["sum"] >= sum(m["products_finished"] for m in ours)
    print("finished:", json.dumps(made))
    # one coal (4 MJ) lasts about 17 s at 232.5 kW, then the steam in the boiler and engine
    wait_ticks(h, "w2", 3000)
    r = observe(h, "ap_power", {"unit_number": sc["pole"]["unit_number"]})
    print("power, out of coal:", json.dumps(r))
    assert r["networks"][0]["satisfaction"] < 1
    lows = [e for e in take_events(h) if e["event"] == "power_low"
            and e["network"] == sc["network"]]
    print("power_low:", lows)
    assert len(lows) == 1 and lows[0]["satisfaction"] < 1 and lows[0]["demand_w"] > 0
    st = observe(h, "ap_area_status", sc["area"])
    assert set(st["machines"]["assembling-machine-1"]) <= {"no_power", "low_power"}, st


def test_pollution_near_a_burning_furnace(h):
    sc = ok(h, "dev_scene", {"kind": "furnace"})
    wait_ticks(h, "w1", 600)
    r = observe(h, "ap_pollution", {"radius": 1024})
    print("pollution:", json.dumps(r))
    assert r["total"] > 0 and r["polluted_chunks"] >= 1 and r["polluted_sum"] > 0
    assert r["attacks"] == {"hits": 0, "attacked": 0, "lost": 0}
    assert r["spawners"]["count"] >= 0 and "farthest" in r
    f = sc["furnace"]["position"]
    fd = (f["x"] ** 2 + f["y"] ** 2) ** 0.5
    assert r["farthest"]["distance"] >= fd - 46  # the furnace's chunk (or one beyond it)


def test_tiles_on_a_lake_shore(h):
    w = ok(h, "dev_find", {"what": "water", "radius": 200})
    wx, wy = int(w["water"]["x"] // 1), int(w["water"]["y"] // 1)
    area = {"x1": wx - 16, "y1": wy - 16, "x2": wx + 16, "y2": wy + 16}
    r = observe(h, "ap_tiles", area)
    counts = ok(h, "dev_tile_count", area)
    print("tiles:", {k: r[k] for k in ("water", "resources", "entities_total",
                                       "obstacles_total")}, counts)
    rects = [rc for lst in (r["water"] or {}).values() for rc in lst]
    assert sum(rc[2] * rc[3] for rc in rects) == counts["water"] > 0
    assert any(rc[0] <= wx < rc[0] + rc[2] and rc[1] <= wy < rc[1] + rc[3] for rc in rects)
    # rectangles never overlap and stay inside the area
    cells = set()
    for x, y, cw, ch in rects:
        assert area["x1"] <= x and x + cw <= area["x2"] and area["y1"] <= y and y + ch <= area["y2"]
        for i in range(cw):
            for j in range(ch):
                assert (x + i, y + j) not in cells
                cells.add((x + i, y + j))
    assert len(rects) < counts["water"] or counts["water"] == 1  # merged
    if not r.get("truncated"):
        assert r["obstacles_total"] == sum(len(v) for v in (r["obstacles"] or {}).values())


def test_tiles_of_a_scene_list_its_buildings(h):
    sc = ok(h, "dev_scene", {"kind": "power"})
    a = sc["area"]
    r = observe(h, "ap_tiles", {"x1": a["x1"], "y1": a["y1"], "x2": a["x1"] + 32,
                                "y2": a["y1"] + 32})
    names = sorted(e["name"] for e in r["entities"])
    assert names == sorted(["infinity-pipe", "boiler", "steam-engine", "small-electric-pole",
                            "small-electric-pole", "assembling-machine-1",
                            "assembling-machine-1", "assembling-machine-1"]), names
    assert r["water"] in ({}, []) and r["obstacles"] in ({}, [])


@pytest.mark.parametrize("cmd,args", [
    ("ap_area_status", {"x1": 0, "y1": 0, "x2": 300, "y2": 10}),
    ("ap_tiles", {"x1": 0, "y1": 0, "x2": 10.5, "y2": 10}),
    ("ap_power", {"unit_number": 987654321}),
    ("ap_pollution", {"radius": 0}),
    ("ap_finished", {"recipe": "no-such-recipe"}),
])
def test_bad_args(h, cmd, args):
    r = h.rcon(cmd, args)
    assert r["ok"] is False and r["error"] == "bad_args", r


def test_attacked_event_from_an_enemy_hit(h):
    sc = ok(h, "dev_scene", {"kind": "furnace"})
    unit = sc["furnace"]["unit_number"]
    ok(h, "dev_damage", {"unit_number": unit, "amount": 5, "force": "enemy"})
    ok(h, "dev_damage", {"unit_number": unit, "amount": 5, "force": "enemy"})
    ok(h, "dev_damage", {"unit_number": unit, "amount": 5, "force": "player"})  # ours: not
    ev = [e for e in take_events(h) if e["event"] == "attacked"]
    print("attacked:", ev)
    assert len(ev) == 1 and ev[0]["unit_number"] == unit and ev[0]["name"] == "stone-furnace"
    r = observe(h, "ap_pollution", {})
    assert r["attacks"] == {"hits": 2, "attacked": 1, "lost": 0}


def test_pollution_at_spawner_event(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 80})
    assert sp["pollution"] > 0
    wait_ticks(h, "w1", 700)
    ev = [e for e in take_events(h) if e["event"] == "pollution_at_spawner"]
    print("pollution_at_spawner:", ev)
    assert [e["unit_number"] for e in ev] == [sp["spawner"]["unit_number"]]
    assert ev[0]["pollution"] > 0 and ev[0]["distance"] > 0
    wait_ticks(h, "w2", 700)
    assert [e for e in take_events(h) if e["event"] == "pollution_at_spawner"] == []
    r = observe(h, "ap_pollution", {"radius": 1024})
    assert r["spawners"]["polluted"] >= 1
