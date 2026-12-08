"""place_line against the real game (2.1.25), server-only: no player exists, so every tile takes
place's checked fallback (path "fallback"). The character walks with walk_to's machinery when the
next tile is out of reach. autopilot-devtools finds open ground and a shore (dev_find), stocks the
test character (dev_give), reads tiles and pole wires (dev_at) and removes what a test built
(dev_remove)."""
import math
import time

import pytest

from test_ingame_actions import (act, end_any_run, open_ground, poll, start_run, state, status,
                                 teleport, wait_end)
from test_ingame_place import at, inventory, stock


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def line(h, cid, item, a, b, **extra):
    act(h, cid, "place_line", {"item": item, "from": a, "to": b, **extra})
    s = wait_end(h, cid, timeout_s=60)
    h.built.extend(p["unit_number"] for p in s["report"].get("placed") or [])
    return s


def belts_at(h, x, y):
    return [e for e in at(h, x, y, 0.3) if e["name"] == "transport-belt"]


def test_twenty_belts_walking_along(h):
    start, _ = open_ground(h, length=30)
    sx, sy = start["x"], start["y"]
    stock(h, transport_belt=25)
    start_run(h)
    a = {"x": sx + 2, "y": sy}
    b = {"x": sx + 21, "y": sy}
    s = line(h, "L1", "transport-belt", a, b)
    print("belts", {k: v for k, v in s["report"].items() if k != "placed"})
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["total"] == 20 and len(r["placed"]) == 20 and not r["remaining"]
    assert r["direction"] == "east" and all(p["direction"] == "east" for p in r["placed"])
    assert r["path"] == {"player": 0, "fallback": 20}
    xs = [p["position"]["x"] for p in r["placed"]]
    assert xs == [math.floor(sx + 2) + 0.5 + i for i in range(20)]
    # the far end is beyond build reach from the start: the character walked
    assert r["walked"] > 3 and len(r["walks"]) >= 1
    assert all(w["status"] == "finished" for w in r["walks"])
    assert state(h)["position"]["x"] > sx + 5
    assert r["ticks"] >= 20  # one tile per tick at most
    assert inventory(h) == {"transport-belt": 5}
    for p in r["placed"]:
        found = belts_at(h, p["position"]["x"], p["position"]["y"])
        assert len(found) == 1 and found[0]["direction"] == "east", (p, found)
    assert poll(h)["paused"] is True


def test_small_pole_line_connects(h):
    start, _ = open_ground(h, length=30)
    sx, sy = start["x"], start["y"]
    stock(h, small_electric_pole=10)
    start_run(h)
    s = line(h, "P1", "small-electric-pole", {"x": sx + 1, "y": sy}, {"x": sx + 22, "y": sy})
    print("poles", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["spacing"] == 7 and r["total"] == 4 and r["connected"] is True
    pos = [p["position"] for p in r["placed"]]
    assert [p["x"] - pos[0]["x"] for p in pos] == [0, 7, 14, 21]
    assert inventory(h) == {"small-electric-pole": 6}
    # every pole is wired to its neighbours in the line (the game connected them)
    for i, p in enumerate(pos):
        poles = [e for e in at(h, p["x"], p["y"], 0.3) if e["name"] == "small-electric-pole"]
        assert len(poles) == 1
        wired = {(c["x"], c["y"]) for c in poles[0]["copper"]}
        for j in (i - 1, i + 1):
            if 0 <= j < len(pos):
                assert (pos[j]["x"], pos[j]["y"]) in wired, (i, j, wired)


def test_line_into_water_stops_at_the_shore(h):
    teleport(h, 0, 0)
    sl = h.rcon("dev_find", {"what": "shore_line", "dry": 6, "wet": 3})
    assert sl["ok"] is True, sl
    a, b, wet = sl["from"], sl["to"], sl["wet"]
    teleport(h, a["x"], a["y"])
    stock(h, transport_belt=6 + wet)
    start_run(h)
    s = line(h, "W1", "transport-belt", a, b)
    print("shore", sl, s["report"])
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    r = s["report"]
    assert len(r["placed"]) == 6 and len(r["remaining"]) == wet
    assert r["failed"]["position"] == sl["first_water"] and r["detail"]
    assert r["remaining"][0] == sl["first_water"] and r["remaining"][-1] == b
    assert inventory(h) == {"transport-belt": wet}
    assert belts_at(h, sl["first_water"]["x"], sl["first_water"]["y"]) == []


def test_not_enough_belts_builds_nothing(h):
    start, _ = open_ground(h, length=30)
    stock(h, transport_belt=4)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "N1", "place_line", {"item": "transport-belt",
                                "from": {"x": start["x"] + 2, "y": start["y"]},
                                "to": {"x": start["x"] + 11, "y": start["y"]}})
    s = status(h, "N1")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    assert s["report"]["need"] == {"transport-belt": 10}
    assert s["report"]["have"] == {"transport-belt": 4}
    assert inventory(h) == {"transport-belt": 4} and poll(h)["tick"] == tick


def test_take_back_mid_line(h):
    start, _ = open_ground(h, length=45)
    sx, sy = start["x"], start["y"]
    stock(h, transport_belt=40)
    start_run(h)
    act(h, "T1", "place_line", {"item": "transport-belt", "from": {"x": sx + 2, "y": sy},
                                "to": {"x": sx + 41, "y": sy}})
    deadline = time.monotonic() + 20
    while True:
        s = status(h, "T1")
        assert s["status"] == "running", s
        if s["report"]["walked"] > 2:  # mid-walk, after the tiles in reach of the start
            break
        assert time.monotonic() < deadline, s
        time.sleep(0.02)
    h.rcon("dev_press_input", {})  # the run's player presses a movement key
    s = status(h, "T1")
    print("take back", {k: v for k, v in s["report"].items() if k != "placed"})
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    r = s["report"]
    n = len(r["placed"])
    h.built.extend(p["unit_number"] for p in r["placed"])
    assert 5 <= n < 40 and len(r["remaining"]) == 40 - n
    assert r["walked"] > 2 and r["walks"][-1]["status"] == "interrupted"
    assert inventory(h) == {"transport-belt": 40 - n}
    built = [p for p in r["placed"] if belts_at(h, p["position"]["x"], p["position"]["y"])]
    assert len(built) == n
    nxt = r["remaining"][0]
    assert belts_at(h, nxt["x"], nxt["y"]) == []  # nothing beyond what is reported
    st = state(h)
    assert st["walking_state"]["walking"] is False


# ------------------------------------------------------------------ pipes go underground

def run_ticks(h, n):
    r = h.rcon("dev_run_ticks", {"ticks": n})
    assert r["ok"] is True, r
    deadline = time.monotonic() + 30
    while True:
        p = h.rcon("dev_ping", {})
        if p["paused"] and p["tick"] >= r["until"]:
            return
        assert time.monotonic() < deadline, p
        time.sleep(0.05)


def seg(s):
    return [(g["kind"], g["tiles"], g.get("reason")) for g in s["report"]["segments"]]


def test_pipe_line_from_an_offshore_pump_goes_underground_and_water_flows(h):
    teleport(h, 0, 0)
    pl = h.rcon("dev_pump_line", {"length": 25})
    assert pl["ok"] is True, pl
    pump, a, b = pl["pump"], pl["from"], pl["to"]
    teleport(h, a["x"] + 2, a["y"] + 2)
    stock(h, offshore_pump=1, pipe_to_ground=6)
    start_run(h)
    act(h, "OP", "place", {"item": "offshore-pump", "x": pump["x"], "y": pump["y"],
                           "direction": pump["direction"]})
    s = status(h, "OP")
    assert s["status"] == "finished", s
    h.built.append(s["report"]["entity"]["unit_number"])
    s = line(h, "PL", "pipe", a, b)
    print("pump line", {k: v for k, v in s["report"].items() if k not in ("placed",)})
    assert s["status"] == "finished", s
    r = s["report"]
    # 25 tiles at span 11: 11 + 11 + 3, all underground
    assert seg(s) == [("underground", 11, None), ("underground", 11, None),
                      ("underground", 3, None)]
    assert [p["name"] for p in r["placed"]] == ["pipe-to-ground"] * 6
    assert r["need"] == {"pipe-to-ground": 6} and inventory(h) == {}
    assert r["connected"] is True
    run_ticks(h, 300)
    end = [e for e in at(h, b["x"], b["y"], 0.3) if e["name"] == "pipe-to-ground"]
    print("far end", end)
    assert len(end) == 1 and end[0]["fluid"].get("water", 0) > 0, end
    first = [e for e in at(h, a["x"], a["y"], 0.3) if e["name"] == "pipe-to-ground"]
    assert first[0]["segment"] == end[0]["segment"]


def test_pipe_line_with_a_blocked_exit_tile_shifts_the_pair(h):
    start, _ = open_ground(h, length=30)
    sx, sy = start["x"], start["y"]
    x0 = math.floor(sx + 2) + 0.5
    wall = h.rcon("dev_place", {"name": "stone-wall", "positions": [{"x": x0 + 10, "y": sy}]})
    assert len(wall["unit_numbers"]) == 1
    h.built.extend(wall["unit_numbers"])
    stock(h, pipe_to_ground=4)
    start_run(h)
    s = line(h, "PB", "pipe", {"x": x0, "y": sy}, {"x": x0 + 14, "y": sy})
    print("blocked exit", {k: v for k, v in s["report"].items() if k not in ("placed",)})
    assert s["status"] == "finished", s
    r = s["report"]
    # tile 11 (the wall) can't be the exit: 1..9 and 10..15, the second pair under the wall
    assert seg(s) == [("underground", 9, None), ("underground", 6, None)]
    assert [p["position"]["x"] - x0 for p in r["placed"]] == [0, 8, 9, 14]
    assert r["connected"] is True
    assert [e["name"] for e in at(h, x0 + 10, sy, 0.3)] == ["stone-wall"]
