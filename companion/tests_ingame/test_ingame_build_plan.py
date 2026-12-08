"""build_plan against the real game (2.1.25), server-only: no player exists, so every entity takes
place's checked fallback (path "fallback"). autopilot-devtools finds a free iron-ore area
(dev_find ore_area) and a shore (dev_find shore_line), stocks the test character (dev_give),
reads buildings (dev_at: a mining drill's drop_position / drop_target; dev_insert {items: {}}:
contents), lets the game run (dev_run_ticks) and removes what a test built (dev_remove)."""
import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end
from test_ingame_place import at, inventory, stock
from test_ingame_place_line import run_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def build(h, cid, timeout_s=60, **args):
    act(h, cid, "build_plan", args)
    s = wait_end(h, cid, timeout_s=timeout_s)
    h.built.extend(b["unit_number"] for b in s["report"].get("built") or [])
    return s


def contents(h, unit):
    return h.rcon("dev_insert", {"unit_number": unit, "items": {}})["contents"]


def ore_area(h, w=4, h_=4):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "ore_area", "name": "iron-ore", "w": w, "h": h_,
                            "margin": 3})
    assert r.get("left_top"), r
    return r["left_top"]["x"], r["left_top"]["y"]


# The block: a 4x4 iron-ore area with left-top tile corner (x0, y0). A burner mining drill is 2x2
# (its position is a tile corner); facing north it drops its ore 1.3 tiles north of its centre
# (and 0.5 west), i.e. into the 2x2 right in front of it: furnace centre = drill centre + (0, -2).
def burner_iron_block(x0, y0):
    return [
        {"name": "burner-mining-drill", "x": x0 + 1, "y": y0 + 3, "direction": "north"},
        {"name": "burner-mining-drill", "x": x0 + 3, "y": y0 + 3, "direction": "north"},
        {"name": "stone-furnace", "x": x0 + 1, "y": y0 + 1},
        {"name": "stone-furnace", "x": x0 + 3, "y": y0 + 1},
    ]


def test_burner_iron_block_from_one_command_smelts_iron(h):
    x0, y0 = ore_area(h)
    # start away from the ore so the plan has to walk
    teleport(h, x0 - 14, y0 - 6)
    stock(h, burner_mining_drill=2, stone_furnace=2, coal=20)
    start_run(h)
    s = build(h, "BLK", entities=burner_iron_block(x0, y0))
    print("block", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert len(r["built"]) == 4 and not r["remaining"] and r["total"] == 4
    assert r["path"] == {"player": 0, "fallback": 4}
    assert r["walked"] > 2 and all(w["status"] == "finished" for w in r["walks"])
    assert sorted(o["index"] for o in r["order"]) == [1, 2, 3, 4]
    assert r["ticks"] >= 4  # one entity per tick at most
    assert inventory(h) == {"coal": 20}
    by_index = {b["index"]: b for b in r["built"]}
    drills = [by_index[1], by_index[2]]
    furnaces = [by_index[3], by_index[4]]
    assert [d["position"] for d in drills] == [{"x": x0 + 1, "y": y0 + 3},
                                               {"x": x0 + 3, "y": y0 + 3}]
    assert all(d["direction"] == "north" for d in drills)
    # each drill drops into the furnace in front of it
    for d, f in zip(drills, furnaces):
        e = [e for e in at(h, d["position"]["x"], d["position"]["y"], 0.3)
             if e["name"] == "burner-mining-drill"][0]
        print("drop", e["drop_position"], "furnace", f["position"])
        dp = e["drop_position"]
        assert abs(dp["x"] - f["position"]["x"]) < 1 and abs(dp["y"] - f["position"]["y"]) < 1
    # fuel everything by hand (insert), then let the game run
    for i, b in enumerate(drills + furnaces):
        act(h, f"F{i}", "insert", {"unit_number": b["unit_number"], "item": "coal", "count": 5})
        t = status(h, f"F{i}")
        assert t["status"] == "finished", t
    run_ticks(h, 900)  # 15 s: a burner drill mines 0.25 ore/s, a plate takes 3.2 s
    for f in furnaces:
        c = contents(h, f["unit_number"])
        print("furnace", f["position"], c)
        assert c.get("iron-plate", 0) >= 1, c


def test_drop_position_per_direction(h):
    # the geometry for every direction: the furnace goes 2 tiles from the drill's centre on the
    # side it faces
    x0, y0 = ore_area(h, 6, 6)
    cx, cy = x0 + 3, y0 + 3
    teleport(h, cx - 8, cy)
    stock(h, burner_mining_drill=4)
    start_run(h)
    ents = [{"name": "burner-mining-drill", "x": cx - 1, "y": cy - 1, "direction": "north"},
            {"name": "burner-mining-drill", "x": cx + 1, "y": cy - 1, "direction": "east"},
            {"name": "burner-mining-drill", "x": cx + 1, "y": cy + 1, "direction": "south"},
            {"name": "burner-mining-drill", "x": cx - 1, "y": cy + 1, "direction": "west"}]
    s = build(h, "DIR", entities=ents)
    assert s["status"] == "finished", s
    off = {"north": (0, -2), "east": (2, 0), "south": (0, 2), "west": (-2, 0)}
    for b in s["report"]["built"]:
        e = [e for e in at(h, b["position"]["x"], b["position"]["y"], 0.3)
             if e["name"] == "burner-mining-drill"][0]
        dp = e["drop_position"]
        rel = (dp["x"] - b["position"]["x"], dp["y"] - b["position"]["y"])
        print("drop", b["direction"], rel)
        ox, oy = off[b["direction"]]
        # the drop point lies inside the 2x2 whose centre is drill + off
        assert abs(rel[0] - ox) < 1 and abs(rel[1] - oy) < 1, (b["direction"], rel)


def test_plan_into_water_stops_with_failed_and_remaining(h):
    teleport(h, 0, 0)
    sl = h.rcon("dev_find", {"what": "shore_line", "dry": 5, "wet": 3})
    assert sl["ok"] is True, sl
    a, b, wet = sl["from"], sl["to"], sl["wet"]
    dx = (b["x"] > a["x"]) - (b["x"] < a["x"])
    dy = (b["y"] > a["y"]) - (b["y"] < a["y"])
    n = 5 + wet
    tiles = [{"x": a["x"] + dx * i, "y": a["y"] + dy * i} for i in range(n)]
    teleport(h, a["x"] - dx * 2 + dy * 2, a["y"] - dy * 2 + dx * 2)
    stock(h, wooden_chest=n)
    start_run(h)
    s = build(h, "WAT", entities=[{"name": "wooden-chest", **t} for t in tiles])
    print("water", sl, s["report"])
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    r = s["report"]
    assert len(r["built"]) == 5
    assert sorted(b["index"] for b in r["built"]) == [1, 2, 3, 4, 5]
    assert r["failed"]["index"] == 6 and r["failed"]["position"] == sl["first_water"]
    assert r["failed"]["reason"] == "cannot_place" and r["detail"]
    assert sorted(x["index"] for x in r["remaining"]) == list(range(6, n + 1))
    assert inventory(h) == {"wooden-chest": wet}
    assert [e for e in at(h, sl["first_water"]["x"], sl["first_water"]["y"], 0.3)
            if e["name"] == "wooden-chest"] == []
    assert poll(h)["paused"] is True


def test_short_of_items_builds_nothing(h):
    x0, y0 = ore_area(h)
    teleport(h, x0 - 3, y0)
    stock(h, burner_mining_drill=1, stone_furnace=2)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "NI", "build_plan", {"entities": burner_iron_block(x0, y0)})
    s = status(h, "NI")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    assert s["report"]["missing_items"] == {"burner-mining-drill": 1}
    assert inventory(h) == {"burner-mining-drill": 1, "stone-furnace": 2}
    assert poll(h)["tick"] == tick
