"""service against the real game (2.1.25), server-only (the test character): many buildings
filled and emptied on one walked route, one transfer per game tick.

Set-up only through autopilot-devtools (dev_find clear_area, dev_place for the buildings,
dev_give, dev_teleport, dev_insert for plates in the furnaces' output, dev_press_input for the
take-back, dev_track for the positions); timings are printed (pytest -s) next to a player's:
walking at running speed 0.15 tiles / tick."""
import math
import time

import pytest

from test_ingame_actions import act, poll, start_run, status, teleport, wait_end
from test_ingame_place import h, inventory, stock  # noqa: F401  (h is a fixture)

SPEED = 0.15
W, H = 66, 12  # the clear area: 20 drills and 10 furnaces spread over 60 tiles


def contents(h, unit):
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {}})
    assert r["ok"] is True, r
    return {k: v for k, v in r["contents"].items() if v}


def place(h, name, positions):
    r = h.rcon("dev_place", {"name": name, "positions": positions})
    assert r["ok"] is True and len(r["unit_numbers"]) == len(positions), r
    h.built.extend(r["unit_numbers"])
    return r["unit_numbers"]


def site(h):
    """20 burner drills (one row, every 3 tiles) and 10 stone furnaces (a row below, every 6
    tiles) over 60 tiles; the character at the west end. Returns (area, drills, furnaces)."""
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": W, "h": H})
    assert r["ok"] is True, r
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"]
    drills = place(h, "burner-mining-drill", [{"x": x0 + 4 + 3 * i, "y": y0 + 3}
                                              for i in range(20)])
    furnaces = place(h, "stone-furnace", [{"x": x0 + 5 + 6 * i, "y": y0 + 9}
                                          for i in range(10)])
    teleport(h, x0 + 1, y0 + 6)
    return {"x1": x0, "y1": y0, "x2": x0 + W, "y2": y0 + H}, drills, furnaces


def steps_ok(track):
    pts = track["samples"]
    speed = track["running_speed"]
    steps = [math.hypot(b["x"] - a["x"], b["y"] - a["y"]) / max(1, b["tick"] - a["tick"])
             for a, b in zip(pts, pts[1:])]
    return max(steps or [0]) <= speed + 1e-3, max(steps or [0])


def test_service_fuels_thirty_buildings_then_collects_plates(h):
    area, drills, furnaces = site(h)
    stock(h, coal=200)
    start_run(h)
    assert h.rcon("dev_track", {"start": True})["ok"] is True
    tick = poll(h)["tick"]
    act(h, "s1", "service", {"targets": {"area": area}, "insert": {"coal": {"upto": 5}}})
    s = wait_end(h, "s1", timeout_s=120)
    track = h.rcon("dev_track", {})
    r = s["report"]
    print("service fuel", {k: v for k, v in r.items() if k != "per_target"})
    assert s["status"] == "finished", s
    assert r["targets"] == 30 and r["served"] == 30 and r["moved_in"] == {"coal": 150}
    assert r["transfers"] == 30 and r["ticks"] >= 30
    assert inventory(h) == {"coal": 50}
    for u in drills + furnaces:
        assert contents(h, u) == {"coal": 5}, u
    ok, fastest = steps_ok(track)
    assert ok, fastest
    walk_ticks = r["walked"] / SPEED
    print(f"service timing: {r['ticks']} ticks, walked {r['walked']} tiles in "
          f"{r['stances']} stances; walking alone at running speed {walk_ticks:.0f} ticks")
    assert r["walked"] > 30 and r["ticks"] >= walk_ticks - 2
    assert poll(h)["tick"] - tick >= r["ticks"]

    # the furnaces' output collected in a second call
    for u in furnaces:
        assert h.rcon("dev_insert", {"unit_number": u, "items": {"iron-plate": 10},
                                     "inventory": "output"})["ok"] is True
    act(h, "s2", "service", {"targets": furnaces, "take": {"items": ["iron-plate"]}})
    s = wait_end(h, "s2", timeout_s=120)
    r = s["report"]
    print("service take", {k: v for k, v in r.items() if k != "per_target"})
    assert s["status"] == "finished", s
    assert r["moved_out"] == {"iron-plate": 100} and r["served"] == 10
    assert inventory(h) == {"coal": 50, "iron-plate": 100}
    for u in furnaces:
        assert contents(h, u) == {"coal": 5}, u


def test_service_interrupted_keeps_what_moved(h):
    area, drills, furnaces = site(h)
    stock(h, coal=400)
    start_run(h)
    act(h, "s1", "service", {"targets": {"area": area}, "insert": {"coal": {"upto": 10}}})
    deadline = time.monotonic() + 60
    while True:
        s = status(h, "s1")
        assert s["status"] == "running", s
        if s["report"].get("transfers", 0) >= 1:
            break
        assert time.monotonic() < deadline, s
        time.sleep(0.02)
    assert h.rcon("dev_press_input", {})["ok"] is True
    s = wait_end(h, "s1")
    r = s["report"]
    print("service interrupted", {k: v for k, v in r.items() if k != "per_target"})
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    moved = r["moved_in"].get("coal", 0)
    assert moved >= 10 and r["remaining"] and r["remaining_total"] == len(r["remaining"])
    assert inventory(h) == {"coal": 400 - moved}
    fuelled = {u: contents(h, u).get("coal", 0) for u in drills + furnaces}
    assert sum(fuelled.values()) == moved  # what moved stays moved
    # a remaining target holds only what the report says moved to it: untouched if not reached;
    # the take-back can land between its transfer and its done mark (a fast RCON client does)
    moved_to = {e[0]: (e[2] or {}).get("coal", 0) for e in r["per_target"]}
    for u in r["remaining"]:
        assert fuelled[u] == moved_to.get(u, 0), (u, fuelled[u], moved_to.get(u))


def test_service_of_a_far_building_walks_and_ends_within_reach(h):
    """The honesty cheat: a furnace 40 tiles away. service walks there at running speed (dev_track:
    no step faster) and transfers only within reach: the insert is the command's last transfer,
    one tick before it ends, where the character stands within reach of the furnace."""
    area, drills, furnaces = site(h)
    target = furnaces[-1]
    far = h.rcon("dev_insert", {"unit_number": target, "items": {}})
    stock(h, coal=10)
    start_run(h)
    me = poll(h)
    assert h.rcon("dev_track", {"start": True})["ok"] is True
    act(h, "s1", "service", {"targets": [target], "insert": {"coal": 5}})
    s = wait_end(h, "s1", timeout_s=60)
    track = h.rcon("dev_track", {})
    r = s["report"]
    assert s["status"] == "finished" and r["moved_in"] == {"coal": 5}, s
    ok, fastest = steps_ok(track)
    assert ok, fastest
    at = {p["tick"]: p for p in track["samples"]}
    end_tick = s["events"][-1]["tick"]
    p = at.get(end_tick - 1) or track["samples"][-1]
    fpos = {"x": area["x1"] + 5 + 6 * 9, "y": area["y1"] + 9}  # where site() put it
    d = math.hypot(p["x"] - fpos["x"], p["y"] - fpos["y"])
    print(f"far service: walked {r['walked']} in {r['ticks']} ticks, transfer at {d:.2f} tiles "
          f"from the furnace's centre (tick {p['tick']}, ended {end_tick}); start tick "
          f"{me['tick']}, contents before {far['contents']}")
    assert d <= 10 + 1.5 and r["walked"] > 25 and r["ticks"] >= r["walked"] / SPEED - 2
    assert contents(h, target) == {"coal": 5}
