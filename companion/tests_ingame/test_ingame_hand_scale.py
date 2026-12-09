"""Hand actions at scale against the real game (2.1.25), server-only (the test character):
mine_area, pickup_many, upgrades by fast-replace (place an assembling machine 2 over a 1, an
inserter over a burner inserter), labs and boilers fed by insert, and ap_save. The honesty cheats
for these (mine_area from afar / faster than mining time, pickup_many of another force's
building, ap_save under another name) are in test_ingame_honesty.py.

Set-up only through autopilot-devtools (dev_give, dev_teleport, dev_insert, dev_remove, /sc for
another force's building); timings are printed (pytest -s) next to a player's: hand-mining time
mining_time / mining speed 0.5, walking at running speed 0.15 tiles / tick."""
import math
import time
from pathlib import Path

import pytest

from test_ingame_actions import act, poll, start_run, status, teleport, wait_end
from test_ingame_place import h, inventory, place, stock  # noqa: F401  (h is a fixture)

MINING_SPEED = 0.5
SPEED = 0.15


def setup(h, x=0, y=0, **items):
    pos = teleport(h, x, y)
    stock(h, **items)
    start_run(h)
    return pos


def build(h, cid, item, x, y, **extra):
    s = place(h, cid, item=item, x=x, y=y, **extra)
    assert s["status"] == "finished", s
    return s["report"]["entity"]["unit_number"]


def contents(h, unit):
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {}})
    assert r["ok"] is True, r
    return {k: v for k, v in r["contents"].items() if v}


def totals(h):
    r = h.rcon("dev_totals", {})
    assert r["ok"] is True, r
    r.pop("ok")
    return r


def trees_in(h, x1, y1, x2, y2):
    """The trees standing in the rectangle (dev_find around its centre)."""
    teleport(h, (x1 + x2) / 2, (y1 + y2) / 2)
    r = h.rcon("dev_find", {"what": "trees", "n": 200, "radius": max(x2 - x1, y2 - y1)})
    assert r["ok"] is True, r
    return [t for t in r["trees"]
            if x1 <= t["position"]["x"] <= x2 and y1 <= t["position"]["y"] <= y2], \
        r["character_mining_speed"]


def tree_cluster(h, n=3, side=10):
    """A side x side rectangle around the nearest tree holding at least n trees."""
    teleport(h, 0, 0)
    near = h.rcon("dev_find", {"what": "trees", "n": 40})["trees"]
    for t in near:
        x, y = t["position"]["x"], t["position"]["y"]
        box = (math.floor(x) - side / 2, math.floor(y) - side / 2,
               math.floor(x) + side / 2, math.floor(y) + side / 2)
        trees, speed = trees_in(h, *box)
        if n <= len(trees) <= 12:
            return box, trees, speed
    pytest.skip("no tree cluster near spawn")


# ------------------------------------------------------------------ mine_area

def test_mine_area_clears_a_cluster_and_reports_conservation(h):
    box, trees, speed = tree_cluster(h)
    x1, y1, x2, y2 = box
    # start 15 tiles west of the area: the character walks there
    setup(h, x1 - 15, (y1 + y2) / 2)
    wood_expected = sum(t["wood"] for t in trees)
    before = inventory(h)
    tick = poll(h)["tick"]
    act(h, "ma", "mine_area", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "kinds": ["trees"]})
    s = wait_end(h, "ma", timeout_s=120)
    r = s["report"]
    print("mine_area", {k: v for k, v in r.items() if k != "remaining"}, "trees", len(trees))
    assert s["status"] in ("finished", "blocked"), s
    if s["status"] == "blocked":
        assert s["reason"] == "unreachable", s
    assert r["targets"] == len(trees)
    mined = r["mined"]["trees"]
    assert mined + r["unreached_count"] + r["gone"] == len(trees) and mined >= 1
    after = inventory(h)
    gained = {k: after.get(k, 0) - before.get(k, 0) for k in after}
    assert {k: v for k, v in gained.items() if v} == r["gained"]  # report = inventory delta
    if s["status"] == "finished":
        assert r["gained"].get("wood", 0) == wood_expected
    # never faster than a player: the mining time of every tree, plus the walk
    mining = sum(t["mining_time"] for t in trees[:mined]) / speed * 60
    ticks = r["ticks"]
    print(f"mine_area timing: {ticks} ticks for {mined} trees; a player's hand-mining alone "
          f"{mining:.0f} ticks + walking {r['walked']} tiles = "
          f"{mining + r['walked'] / SPEED:.0f} ticks")
    assert ticks >= mining and poll(h)["tick"] - tick >= mining
    left, _ = trees_in(h, *box)
    assert len(left) == len(trees) - mined - r["gone"]


def test_mine_area_with_nothing_there_finishes_at_once(h):
    setup(h, 0, 0)
    act(h, "ma", "mine_area", {"x1": 0.2, "y1": 0.2, "x2": 0.3, "y2": 0.3})
    s = status(h, "ma")
    assert s["status"] == "finished" and s["report"]["targets"] == 0
    assert s["report"]["ticks"] == 0 and poll(h)["paused"] is True


def test_mine_area_inventory_full_stops_before_the_next_tree(h):
    box, trees, _ = tree_cluster(h)
    x1, y1, x2, y2 = box
    teleport(h, (x1 + x2) / 2, (y1 + y2) / 2)
    stock(h, iron_plate=80 * 100)  # every slot full: no room for wood
    start_run(h)
    act(h, "ma", "mine_area", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})
    s = wait_end(h, "ma")
    print("full", s["report"])
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    assert s["report"]["slots_free"] == 0 and s["report"]["mined"]["trees"] == 0
    assert s["report"]["remaining"]["count"] >= len(trees)


def rocks_near(h):
    teleport(h, 0, 0)
    start_run(h)
    r = h.rcon("ap_scan", {"radius": 64, "types": ["simple-entity"]})
    assert r["ok"] is True, r
    return (r.get("rocks") or {}).get("nearest") or []


def test_mine_area_a_rock(h):
    rocks = rocks_near(h)
    if not rocks:
        pytest.skip("no rock within 64 tiles of spawn on this map")
    rock = rocks[0]
    p = rock["position"]
    end = poll(h)
    h.rcon("ap_end", {"run_id": end["run_id"], "reason": "test"})
    setup(h, p["x"] - 6, p["y"])
    act(h, "ma", "mine_area", {"x1": p["x"] - 0.5, "y1": p["y"] - 0.5, "x2": p["x"] + 0.5,
                               "y2": p["y"] + 0.5, "kinds": ["rocks"]})
    s = wait_end(h, "ma", timeout_s=60)
    print("rock", rock, s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["mined"] == {"trees": 0, "rocks": 1}
    assert s["report"]["gained"].get("stone", 0) > 0


# ------------------------------------------------------------------ pickup_many

def test_pickup_many_three_furnaces_one_far_with_contents(h):
    setup(h, 0, 0, stone_furnace=3, coal=10)
    a = build(h, "f1", "stone-furnace", 3, 0)
    b = build(h, "f2", "stone-furnace", -3, 0)
    act(h, "i1", "insert", {"unit_number": a, "item": "coal", "count": 7})
    assert status(h, "i1")["status"] == "finished"
    teleport(h, 24, 3)
    c = build(h, "f3", "stone-furnace", 27, 0)
    teleport(h, 0, 3)
    before = totals(h)
    tick = poll(h)["tick"]
    act(h, "pm", "pickup_many", {"unit_numbers": [c, a, b]})
    s = wait_end(h, "pm", timeout_s=60)
    r = s["report"]
    print("pickup_many", r)
    assert s["status"] == "finished", s
    for u in (a, b, c):
        h.built.remove(u)
    assert [p["unit_number"] for p in r["picked"]][0] in (a, b)  # nearest first
    assert {p["unit_number"] for p in r["picked"]} == {a, b, c}
    assert r["gained"] == {"stone-furnace": 3, "coal": 7}
    assert inventory(h) == {"stone-furnace": 3, "coal": 10}
    # a player: 3 x 24 ticks of mining plus ~17 tiles of walking to the far one
    ticks = r["ticks"]
    print(f"pickup_many timing: {ticks} ticks, walked {r['walked']}; a player's mining alone "
          f"{3 * 24} ticks + walking {r['walked'] / SPEED:.0f}")
    assert ticks >= 3 * 24 + r["walked"] / SPEED - 5 and poll(h)["tick"] - tick >= 3 * 24
    assert r["walked"] > 5
    after = totals(h)
    # conserved: the furnaces became their items, the coal moved to the character
    assert after["items"] == {**before["items"], "stone-furnace": 3}


def test_pickup_many_stops_at_the_first_failure(h):
    setup(h, 0, 0, stone_furnace=2)
    a = build(h, "f1", "stone-furnace", 3, 0)
    b = build(h, "f2", "stone-furnace", -3, 0)
    h.rcon("dev_insert", {"unit_number": b, "items": {"coal": 5}})
    stock(h, wood=79 * 100)  # one free slot: the first furnace fits, then nothing
    act(h, "pm", "pickup_many", {"unit_numbers": [a, b]})
    s = wait_end(h, "pm")
    r = s["report"]
    print("first failure", r)
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    assert len(r["picked"]) == 1 and len(r["remaining"]) == 1
    picked = r["picked"][0]["unit_number"]
    h.built.remove(picked)
    assert r["failed"]["unit_number"] == ({a, b} - {picked}).pop()


# ------------------------------------------------------------------ upgrades (fast replace)

def test_upgrade_assembler_1_to_2_keeps_recipe_and_returns_the_old_one(h):
    setup(h, 0, 0, assembling_machine_1=1, assembling_machine_2=1, iron_plate=20)
    am1 = build(h, "a1", "assembling-machine-1", 4.5, 0.5)
    act(h, "c1", "configure", {"unit_number": am1, "recipe": "iron-gear-wheel"})
    assert status(h, "c1")["status"] == "finished"
    act(h, "i1", "insert", {"unit_number": am1, "item": "iron-plate", "count": 20})
    assert status(h, "i1")["status"] == "finished"
    before = totals(h)
    s = place(h, "a2", item="assembling-machine-2", x=4.5, y=0.5)
    print("upgrade am", s["report"])
    assert s["status"] == "finished", s
    h.built.remove(am1)
    am2 = s["report"]["entity"]["unit_number"]
    assert s["report"]["replaced"]["unit_number"] == am1
    e = h.rcon("ap_entity", {"unit_number": am2})
    print("am2", e)
    assert e["name"] == "assembling-machine-2" and e.get("recipe") == "iron-gear-wheel"
    after = totals(h)
    print("contents after", contents(h, am2), "inventory", inventory(h))
    assert inventory(h).get("assembling-machine-1") == 1
    assert "assembling-machine-2" not in inventory(h)
    # conservation: the two buildings swapped places, every other item is where the game put it
    b, a = dict(before["items"]), dict(after["items"])
    for d in (b, a):
        d.pop("assembling-machine-1", None)
        d.pop("assembling-machine-2", None)
    assert a == b
    assert after["entities"].get("assembling-machine-2") == 1
    assert "assembling-machine-1" not in after["entities"]


def test_upgrade_burner_inserter_to_inserter_returns_it_and_its_fuel(h):
    setup(h, 0, 0, burner_inserter=1, inserter=1, coal=5)
    bi = build(h, "b1", "burner-inserter", 2.5, 0.5, direction="east")
    act(h, "i1", "insert", {"unit_number": bi, "item": "coal", "count": 5})
    assert status(h, "i1")["status"] == "finished"
    before = totals(h)
    s = place(h, "b2", item="inserter", x=2.5, y=0.5, direction="east")
    print("upgrade inserter", s["report"], "inventory", inventory(h))
    assert s["status"] == "finished", s
    h.built.remove(bi)
    assert s["report"]["replaced"]["unit_number"] == bi
    assert s["report"]["entity"]["direction"] == "east"
    inv = inventory(h)
    assert inv.get("burner-inserter") == 1 and "inserter" not in inv
    after = totals(h)
    b, a = dict(before["items"]), dict(after["items"])
    for d in (b, a):
        d.pop("burner-inserter", None)
        d.pop("inserter", None)
    assert a == b  # the coal went somewhere the game put it (the character), not lost
    assert inv.get("coal", 0) == 5


# ------------------------------------------------------------------ labs, boilers fed by insert

def test_insert_science_packs_into_a_lab(h):
    setup(h, 0, 0, lab=1, automation_science_pack=10)
    lab = build(h, "l1", "lab", 4.5, 0.5)
    act(h, "i1", "insert", {"unit_number": lab, "item": "automation-science-pack", "count": 10})
    s = status(h, "i1")
    print("lab", s["report"])
    assert s["status"] == "finished" and s["report"]["moved"] == {"automation-science-pack": 10}
    assert contents(h, lab) == {"automation-science-pack": 10}
    assert "automation-science-pack" not in inventory(h)


def test_insert_coal_into_a_boiler(h):
    setup(h, 0, 0, boiler=1, coal=20)
    boiler = build(h, "b1", "boiler", 4.5, 0)
    act(h, "i1", "insert", {"unit_number": boiler, "item": "coal", "count": 20})
    s = status(h, "i1")
    print("boiler", s["report"])
    assert s["status"] == "finished" and s["report"]["moved"] == {"coal": 20}
    assert contents(h, boiler) == {"coal": 20} and "coal" not in inventory(h)


# ------------------------------------------------------------------ ap_save

def saves_dir(h):
    return Path(h.server_dir) / "saves"


def test_ap_save_writes_into_the_harness_dir_without_ticking(h):
    setup(h, 0, 0)
    name = f"autopilot-test-{int(time.time())}"
    path = saves_dir(h) / f"{name}.zip"
    p = poll(h)
    assert p["paused"] is True
    t0 = time.monotonic()
    r = h.rcon("ap_save", {"name": name})
    assert r["ok"] is True and r["saved"] == name and r["paused"] is True, r
    try:
        while not path.exists():
            assert time.monotonic() - t0 < 20, "no save file"
            time.sleep(0.05)
        print(f"ap_save: {path} after {time.monotonic() - t0:.2f} s, "
              f"{path.stat().st_size} bytes")
        time.sleep(0.5)
        q = poll(h)
        assert q["paused"] is True and q["tick"] == p["tick"]  # no tick ran, still paused
        # saving again under the same autopilot- name overwrites only that save
        assert h.rcon("ap_save", {"name": name})["ok"] is True
        time.sleep(1.0)  # let the second write finish before the clean-up
    finally:
        path.unlink(missing_ok=True)
