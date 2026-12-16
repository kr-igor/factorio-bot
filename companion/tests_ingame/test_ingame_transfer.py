"""insert and take against the real game (2.1.25), server-only (the test character). Buildings are
placed with the real `place` action and removed afterwards (dev_remove); dev_give stocks the
character, dev_insert {items: {}} reads a building's contents, dev_run_ticks lets the game run
between commands (smelting) as there is no wait action yet. Every check sums character +
building before and after: only smelting changes totals."""
import time

from test_ingame_actions import poll, start_run, teleport
from test_ingame_place import h, inventory, place, stock  # noqa: F401  (h is a fixture)
from test_ingame_actions import act, status, wait_end

ORE = (24, 24)  # a 2x2 iron-ore spot on seed 424242 (as in test_ingame_place)


def setup(h, x=0, y=0, **items):
    teleport(h, x, y)
    stock(h, **items)
    start_run(h)


def contents(h, unit):
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {}})
    assert r["ok"] is True, r
    return {k: v for k, v in r["contents"].items() if v}


def total(h, unit):
    out = dict(inventory(h))
    for k, v in contents(h, unit).items():
        out[k] = out.get(k, 0) + v
    return out


def transfer(h, cid, kind, **args):
    tick = poll(h)["tick"]
    act(h, cid, kind, args)
    s = status(h, cid)
    assert s["status"] in ("finished", "blocked"), s
    assert s["report"]["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick  # instant: no tick ran
    return s


def build(h, cid, item, x, y, direction=None):
    args = {"item": item, "x": x, "y": y}
    if direction:
        args["direction"] = direction
    s = place(h, cid, **args)
    assert s["status"] == "finished", s
    return s["report"]["entity"]["unit_number"]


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


# ------------------------------------------------------------------ furnace: fuel, ore, plates

def test_furnace_fuel_and_ore_then_plates_after_smelting(h):
    setup(h, stone_furnace=1, coal=10, iron_ore=5)
    unit = build(h, "f", "stone-furnace", 3, 0)
    before = total(h, unit)
    s = transfer(h, "i1", "insert", unit_number=unit, item="coal", count=4)
    print("coal", s)
    assert s["status"] == "finished" and s["report"]["moved"] == {"coal": 4}
    assert s["report"]["contents"] == {"fuel": {"coal": 4}}
    s = transfer(h, "i2", "insert", unit_number=unit, item="iron-ore", count=5)
    print("ore", s)
    assert s["status"] == "finished" and s["report"]["moved"] == {"iron-ore": 5}
    assert s["report"]["contents"] == {"fuel": {"coal": 4}, "input": {"iron-ore": 5}}
    assert inventory(h) == {"coal": 6} and total(h, unit) == before

    # nothing smelted yet: the output is empty
    s = transfer(h, "t0", "take", unit_number=unit)
    assert (s["status"], s["reason"]) == ("blocked", "no_item")

    run_ticks(h, 5 * 192 + 30)  # iron plate 3.2 s at stone furnace speed 1: 192 ticks each
    s = transfer(h, "t1", "take", unit_number=unit)
    print("take", s)
    assert s["status"] == "finished" and s["report"]["inventory"] == "output"
    assert s["report"]["moved"] == {"iron-plate": 5}
    assert "output" not in s["report"]["contents"] and "input" not in s["report"]["contents"]
    inv = inventory(h)
    assert inv["iron-plate"] == 5 and inv["coal"] == 6
    left = contents(h, unit)
    assert set(left) == {"coal"} and left["coal"] <= 4  # fuel burnt while smelting


def test_furnace_source_full_partial_then_not_accepted(h):
    # a player's click stops at one stack (50 iron ore) in the furnace's one input slot; the
    # game's entity.insert alone would put 70 there, the mod caps it
    setup(h, stone_furnace=1, iron_ore=200, copper_ore=5)
    unit = build(h, "f", "stone-furnace", 3, 0)
    before = total(h, unit)
    s = transfer(h, "i0", "insert", unit_number=unit, item="iron-ore", count=100)
    print("partial", s)
    r = s["report"]
    assert s["status"] == "finished" and r["short_reason"] == "not_accepted"
    assert r["moved"] == {"iron-ore": 50} and r["short"] == 50 and r["capped"] == 20
    assert r["contents"] == {"input": {"iron-ore": 50}}
    assert inventory(h)["iron-ore"] == 150 and contents(h, unit) == {"iron-ore": 50}
    s = transfer(h, "i2", "insert", unit_number=unit, item="iron-ore", count=1)
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted") and s["report"]["moved"] == {}
    assert inventory(h)["iron-ore"] == 150 and contents(h, unit) == {"iron-ore": 50}
    s = transfer(h, "i3", "insert", unit_number=unit, item="copper-ore", count=5)
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted")
    s = transfer(h, "i4", "insert", unit_number=unit, item="iron-plate", count=1)
    assert s["status"] == "blocked"  # no_item: the character holds none
    assert total(h, unit) == before


# ------------------------------------------------------------------ drill, chest

def test_coal_into_a_burner_drill_and_take_it_back(h):
    setup(h, ORE[0] - 4, ORE[1] - 3, burner_mining_drill=1, coal=8, iron_ore=3)
    unit = build(h, "d", "burner-mining-drill", ORE[0], ORE[1], "east")
    s = transfer(h, "i1", "insert", unit_number=unit, item="coal", count=8)
    print("drill", s)
    assert s["status"] == "finished" and s["report"]["contents"] == {"fuel": {"coal": 8}}
    s = transfer(h, "i2", "insert", unit_number=unit, item="iron-ore", count=3)
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted")
    r = h.rcon("ap_act", {"command_id": "t1", "kind": "take", "args": {"unit_number": unit}})
    assert r["ok"] is False and r["error"] == "bad_args" and "fuel" in r["detail"], r
    s = transfer(h, "t2", "take", unit_number=unit, inventory="fuel", item="coal", count=5)
    assert s["report"]["moved"] == {"coal": 5}
    assert inventory(h) == {"coal": 5, "iron-ore": 3} and contents(h, unit) == {"coal": 3}


def test_chest_insert_take_more_than_exists(h):
    setup(h, wooden_chest=1, iron_plate=30, wood=10)
    unit = build(h, "c", "wooden-chest", 2, 2)
    before = total(h, unit)
    assert transfer(h, "i1", "insert", unit_number=unit, item="iron-plate",
                    count=30)["report"]["contents"] == {"chest": {"iron-plate": 30}}
    transfer(h, "i2", "insert", unit_number=unit, item="wood", count=10)
    s = transfer(h, "t1", "take", unit_number=unit, item="iron-plate", count=50)
    print("more", s)
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-plate": 30}
    assert r["short"] == 20 and r["short_reason"] == "only_had" and r["have"] == 30
    assert r["inventory"] == "chest" and r["contents"] == {"chest": {"wood": 10}}
    s = transfer(h, "t2", "take", unit_number=unit, item="iron-plate")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    assert total(h, unit) == before and contents(h, unit) == {"wood": 10}


def test_take_into_a_full_character(h):
    setup(h, wooden_chest=1, iron_plate=10)
    unit = build(h, "c", "wooden-chest", 2, 2)
    transfer(h, "i1", "insert", unit_number=unit, item="iron-plate", count=10)
    r = h.rcon("dev_give", {"items": {"stone": 100000}})  # fill every slot
    assert r["ok"] is True
    before = total(h, unit)
    s = transfer(h, "t1", "take", unit_number=unit)
    print("full", s)
    assert (s["status"], s["reason"]) == ("blocked", "full") and s["report"]["moved"] == {}
    assert total(h, unit) == before and contents(h, unit) == {"iron-plate": 10}


# ------------------------------------------------------------------ refusals

def test_out_of_reach_and_not_held_change_nothing(h):
    setup(h, stone_furnace=1, coal=5)
    unit = build(h, "f", "stone-furnace", 8, 0)
    teleport(h, -5, 0)  # furnace box at 8 - 0.7 - (-5) = 12.3 tiles
    before = total(h, unit)
    s = transfer(h, "i1", "insert", unit_number=unit, item="coal", count=5)
    print("far", s)
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    s = transfer(h, "t1", "take", unit_number=unit, inventory="any")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    teleport(h, 0, 0)
    s = transfer(h, "i2", "insert", unit_number=unit, item="wood", count=1)
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["have"] == 0
    s = transfer(h, "i3", "insert", unit_number=unit, item="coal", count=6)
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["have"] == 5
    assert total(h, unit) == before == {"coal": 5}


def test_unknown_entity_is_bad_args(h):
    setup(h, coal=5)
    for cid, kind, args in [("a", "insert", {"unit_number": 987654, "item": "coal", "count": 1}),
                            ("b", "take", {"unit_number": 987654}),
                            ("c", "insert", {"unit_number": 1, "item": "coal", "count": 1})]:
        r = h.rcon("ap_act", {"command_id": cid, "kind": kind, "args": args})
        assert r["ok"] is False and r["error"] == "bad_args", r
    assert inventory(h) == {"coal": 5}


# ------------------------------------------------------------------ turret ammo

def test_gun_turret_magazines_in_and_out_then_service(h):
    """A player puts magazines into a gun turret and takes them out by hand: insert / take /
    service reach its ammo slot (turret_ammo, one slot of 100) as any other inventory."""
    setup(h, gun_turret=2, firearm_magazine=200)
    unit = build(h, "g", "gun-turret", 3, 3)
    before = total(h, unit)
    s = transfer(h, "i1", "insert", unit_number=unit, item="firearm-magazine", count=30)
    print("turret insert", s)
    assert s["status"] == "finished" and s["report"]["moved"] == {"firearm-magazine": 30}
    assert s["report"]["contents"] == {"ammo": {"firearm-magazine": 30}}
    s = transfer(h, "i2", "insert", unit_number=unit, item="firearm-magazine", count=100)
    r = s["report"]
    print("turret insert past the stack", s)
    assert s["status"] == "finished" and r["moved"] == {"firearm-magazine": 70}
    assert r["short"] == 30 and r["short_reason"] == "not_accepted"
    assert contents(h, unit) == {"firearm-magazine": 100} and total(h, unit) == before
    s = transfer(h, "t1", "take", unit_number=unit, item="firearm-magazine", count=40)
    print("turret take", s)
    assert s["status"] == "finished" and s["report"]["inventory"] == "ammo"
    assert s["report"]["moved"] == {"firearm-magazine": 40}
    assert contents(h, unit) == {"firearm-magazine": 60} and total(h, unit) == before

    e = h.rcon("ap_entity", {"unit_number": unit})
    assert e["ok"] is True and e["inventories"] == {"ammo": {"firearm-magazine": 60}}, e

    unit2 = build(h, "g2", "gun-turret", -3, 3)
    act(h, "s1", "service", {"targets": [unit, unit2],
                             "insert": {"firearm-magazine": {"upto": 50}}})
    s = wait_end(h, "s1")
    r = s["report"]
    print("turret service", s)
    assert s["status"] == "finished", s
    assert r["moved_in"] == {"firearm-magazine": 50} and r["served"] == 2
    assert contents(h, unit) == {"firearm-magazine": 60}
    assert contents(h, unit2) == {"firearm-magazine": 50}
    a = h.rcon("ap_area_status", {"x1": -8, "y1": -2, "x2": 8, "y2": 8})
    print("area_status", a)
    assert a["ok"] is True and a["machines"]["gun-turret"] == {"working": 2}, a
    act(h, "s2", "service", {"targets": [unit, unit2], "take": {"items": "all"}})
    s = wait_end(h, "s2")
    assert s["status"] == "finished" and s["report"]["moved_out"] == {"firearm-magazine": 110}, s
    assert inventory(h) == {"firearm-magazine": 200}
    a = h.rcon("ap_area_status", {"x1": -8, "y1": -2, "x2": 8, "y2": 8})
    assert a["machines"]["gun-turret"] == {"no_ammo": 2}, a
    assert {p["unit_number"] for p in a["problems"]} == {unit, unit2}


# ------------------------------------------------------------------ beyond 64 tiles: walk there

def test_take_and_pickup_walk_to_a_building_beyond_64_tiles(h, tmp_path):
    """A building of yours 80 tiles away: the mod finds it among your buildings (not only within
    64 tiles), its out_of_reach report names where it stands, and the companion walks there and
    tries once more (walked_into_reach)."""
    import asyncio

    from test_ingame_actions import end_any_run
    from test_ingame_build_plan import companion
    r = h.rcon("dev_find", {"what": "clear_area", "w": 8, "h": 8})
    assert r.get("left_top"), r
    cx, cy = r["left_top"]["x"] + 4.5, r["left_top"]["y"] + 4.5
    units = h.rcon("dev_place", {"name": "wooden-chest",
                                 "positions": [{"x": cx, "y": cy}, {"x": cx + 2, "y": cy}]})
    chest, other = units["unit_numbers"]
    h.built.extend([chest, other])
    assert h.rcon("dev_insert", {"unit_number": chest, "items": {"coal": 7}})["ok"] is True
    teleport(h, cx + 80, cy)
    stock(h)
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)

    async def main():
        await client.connect()
        setup = await game.setup(lineage_id="ingamereach0123456789abc")
        run = Run.create(settings.runs_dir, "ingame-reach", "test", setup, {})
        server = build_server(game, run, settings)
        took = await server.dispatch("take", {"unit_number": chest, "why": "fetch the coal"})
        print("take:", took)
        assert took["status"] == "finished", took
        assert took["report"]["moved"] == {"coal": 7} and "walked_into_reach" in took, took
        await asyncio.to_thread(teleport, h, cx - 80, cy)
        picked = await server.dispatch("pickup", {"unit_number": other})  # no why: defaulted
        print("pickup:", picked)
        assert picked["status"] == "finished" and "walked_into_reach" in picked, picked
        assert picked["report"]["gained"].get("wooden-chest") == 1, picked
        calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
        assert calls[-1]["why_default"] is True and calls[-1]["why"] == "pickup"
        await client.close()

    try:
        asyncio.run(main())
    finally:
        end_any_run(h)
    assert inventory(h).get("coal") == 7
