"""The honesty suite against the real game (2.1.25), server-only: every test tries to cheat and must
fail. The Lua-unit twin is tests_lua/test_honesty_suite.py (same cheats, plus the static audit
check); what only a player's client can show is on hand-play.md (docs/archive, git history) ("Honesty suite -
player-client subset").

The world is summed before and after each attempt with autopilot-devtools' dev_totals (every item
in the character, in every entity's inventories and on the ground within 24 tiles; entity counts;
resource amounts; the character's crafting queue; the tick): a refused cheat changes nothing and,
when refused before it runs, no tick passes. Speed cheats are measured in game ticks. Some cheats
are also in the per-action in-game tests; they are repeated here so the list is in one file.
"""
import math
import time
from pathlib import Path

import pytest

from test_ingame_actions import (act, end_any_run, open_ground, poll, start_run, status,
                                 teleport, wait_end)
from test_ingame_place import at, inventory, stock

ORE = (24, 24)    # a 2x2 iron-ore spot on seed 424242 (ore tiles 23.5..24.5): test_ingame_place
MINING_SPEED = 0.5  # the character's hand-mining speed
AP_COMMANDS = {"ap_act", "ap_cancel", "ap_continue", "ap_data", "ap_dump", "ap_end",
               "ap_entity", "ap_observe_self", "ap_poll", "ap_production", "ap_spm", "ap_overview", "ap_stock", "ap_trace", "ap_research", "ap_scan",
               "ap_setup", "ap_start", "ap_status", "ap_yield", "ap_area_status", "ap_power", "ap_trains", "ap_enemies",
                              "ap_rocket_silos", "ap_platforms", "ap_landing_pad", "ap_surfaces",
               "ap_pollution", "ap_tiles", "ap_finished", "ap_save", "ap_speed", "ap_map",
               "ap_goal", "ap_model", "ap_models", "ap_usage", "ap_world_context", "ap_can_place", "ap_ore_tiles",
               "ap_perf", "ap_supply", "ap_bottlenecks", "ap_efficiency", "ap_network", "ap_circuit", "ap_belt_line"}


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def setup(h, x=0, y=0, **items):
    pos = teleport(h, x, y)
    stock(h, **items)
    start_run(h)
    return pos


def totals(h):
    r = h.rcon("dev_totals", {})
    assert r["ok"] is True, r
    r.pop("ok")
    r["research"] = h.rcon("ap_research", {}).get("queue") or []
    return r


def refused(h, cid, kind, args, reason):
    """The cheat is blocked with `reason` before it runs: not one tick, nothing changed."""
    before = totals(h)
    act(h, cid, kind, args)
    s = status(h, cid)
    print(cid, kind, s)
    assert (s["status"], s.get("reason")) == ("blocked", reason), s
    assert s["report"].get("ticks", 0) == 0
    after = totals(h)
    assert after == before and after["paused"] is True
    time.sleep(0.2)
    assert poll(h)["tick"] == before["tick"]  # and it stays paused
    return s


def build(h, cid, item, x, y, **extra):
    act(h, cid, "place", {"item": item, "x": x, "y": y, **extra})
    s = status(h, cid)
    assert s["status"] == "finished", s
    unit = s["report"]["entity"]["unit_number"]
    h.built.append(unit)
    return unit


def ticks_of(s):
    return s["report"]["ticks"]


# ====================================================================== place

def test_place_out_of_reach_at_box_10_04(h):
    teleport(h, 3, 3)  # off the spot first: the character's own box would push it aside
    pos = setup(h, 0.26, 0.5, stone_furnace=1)
    d = 11 - 0.7 - pos["x"]  # furnace at (11, 0): its box starts at 10.3
    assert 10.0 < d < 10.05, pos
    s = refused(h, "p1", "place", {"item": "stone-furnace", "x": 11, "y": 0}, "out_of_reach")
    assert "10.04" in s["report"]["detail"]
    assert at(h, 11, 0) == []
    # 0.08 closer (9.96) the same build is allowed: the check is the game's edge, not a margin
    teleport(h, 3, 3)
    pos = teleport(h, 0.34, 0.5)
    assert 9.9 < 11 - 0.7 - pos["x"] < 10.0, pos
    build(h, "p2", "stone-furnace", 11, 0)


def test_place_without_the_item(h):
    setup(h, wooden_chest=2)
    refused(h, "p1", "place", {"item": "stone-furnace", "x": 3, "y": 0}, "no_item")


def test_place_on_water(h):
    w = h.rcon("dev_find", {"what": "water"})
    setup(h, w["shore"]["x"], w["shore"]["y"], stone_furnace=1)
    refused(h, "p1", "place", {"item": "stone-furnace", "x": w["water"]["x"],
                               "y": w["water"]["y"]}, "cannot_place")


def test_place_on_an_occupied_tile(h):
    setup(h, stone_furnace=1, wooden_chest=1)
    build(h, "c1", "wooden-chest", 3.5, 0.5)
    refused(h, "p1", "place", {"item": "stone-furnace", "x": 3, "y": 0}, "cannot_place")


def test_place_drill_off_ore(h):
    start, _ = open_ground(h, length=12)
    setup(h, start["x"], start["y"], burner_mining_drill=1)
    refused(h, "p1", "place", {"item": "burner-mining-drill", "x": start["x"] + 4,
                               "y": start["y"]}, "cannot_place")


def bad_args(h, cid, kind, args):
    before = totals(h)
    r = h.rcon("ap_act", {"command_id": cid, "kind": kind, "args": args})
    print(cid, kind, r)
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert totals(h) == before
    return r


def test_place_an_item_as_another_entity(h):
    setup(h, wooden_chest=1)
    r = bad_args(h, "p1", "place", {"item": "wooden-chest", "entity": "iron-chest", "x": 3,
                                    "y": 0})
    assert "does not place" in r["detail"]


def test_place_line_never_faster_than_one_per_tick(h):
    start, _ = open_ground(h, length=14)
    sx, sy = start["x"], start["y"]
    setup(h, sx, sy, transport_belt=12)
    tick = poll(h)["tick"]
    act(h, "L1", "place_line", {"item": "transport-belt", "from": {"x": sx + 2, "y": sy + 2},
                                "to": {"x": sx + 9, "y": sy + 2}})
    s = wait_end(h, "L1", timeout_s=60)
    h.built.extend(p["unit_number"] for p in s["report"].get("placed") or [])
    print("line", {k: v for k, v in s["report"].items() if k != "placed"})
    assert s["status"] == "finished", s
    assert len(s["report"]["placed"]) == 8
    assert ticks_of(s) >= 8 and poll(h)["tick"] - tick >= 8
    assert inventory(h) == {"transport-belt": 4}


def test_place_line_short_of_items_builds_nothing(h):
    setup(h, transport_belt=3)
    refused(h, "L1", "place_line", {"item": "transport-belt", "from": {"x": 2, "y": 3},
                                    "to": {"x": 8, "y": 3}}, "no_item")


# ====================================================================== craft

def test_craft_without_ingredients(h):
    setup(h, iron_plate=3)
    s = refused(h, "c1", "craft", {"recipe": "iron-gear-wheel", "count": 2},
                "missing_ingredients")
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 1}]


@pytest.mark.parametrize("recipe", ["assembling-machine-2",  # locked (needs automation-2)
                                    "iron-plate"])           # smelting: a furnace's recipe
def test_craft_a_locked_or_machine_recipe(h, recipe):
    setup(h, iron_plate=50, iron_gear_wheel=20, electronic_circuit=20, iron_ore=10,
          assembling_machine_1=2)
    refused(h, "c1", "craft", {"recipe": recipe, "count": 1}, "recipe_unavailable")


def test_craft_never_completes_before_the_recipe_time(h):
    """3 gears at 0.5 s each: >= 3 x 31 ticks (a craft's product arrives the tick after its
    progress reaches 1), and the plates are paid for."""
    setup(h, iron_plate=6)
    tick = poll(h)["tick"]
    act(h, "c1", "craft", {"recipe": "iron-gear-wheel", "count": 3, "wait": True})
    s = wait_end(h, "c1")
    print("craft", s["report"])
    assert s["status"] == "finished", s
    assert ticks_of(s) >= 3 * 31 and poll(h)["tick"] - tick >= 3 * 31
    assert inventory(h) == {"iron-gear-wheel": 3}


def test_cancelled_crafting_gives_everything_back(h):
    setup(h, iron_plate=20)
    act(h, "c1", "craft", {"recipe": "iron-gear-wheel", "count": 10, "wait": True})
    deadline = time.monotonic() + 20
    while status(h, "c1")["report"].get("crafted", 0) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert h.rcon("ap_cancel", {"command_id": "c1"})["ok"] is True
    s = status(h, "c1")
    print("cancel", s["report"])
    inv = inventory(h)
    gears, plates = inv.get("iron-gear-wheel", 0), inv.get("iron-plate", 0)
    assert gears >= 2 and plates + 2 * gears == 20 and set(inv) <= {"iron-gear-wheel",
                                                                     "iron-plate"}
    assert totals(h)["crafting"] == 0


def test_background_craft_never_finishes_before_the_recipe_time(h):
    """A background craft only queues (no game time); the gears come during a later wait at the
    recipe's real time: sampled while it runs, never more than one per 31 ticks since queueing."""
    setup(h, iron_plate=10)
    tick = poll(h)["tick"]
    act(h, "c1", "craft", {"recipe": "iron-gear-wheel", "count": 5})
    s = status(h, "c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 0, s
    assert poll(h)["tick"] == tick and inventory(h) == {}
    act(h, "w", "wait", {"until": {"queue_empty": True}})
    while True:
        st = status(h, "w")
        inv = inventory(h)
        now = poll(h)["tick"]
        assert inv.get("iron-gear-wheel", 0) <= (now - tick) // 31 + 1, (inv, now - tick)
        if st["status"] != "running":
            break
        time.sleep(0.02)
    assert inventory(h) == {"iron-gear-wheel": 5} and poll(h)["tick"] - tick >= 5 * 31


def test_craft_cancel_gives_everything_back(h):
    setup(h, iron_plate=29, stone=5)
    act(h, "a", "craft", {"recipe": "iron-gear-wheel", "count": 10})
    act(h, "b", "craft", {"recipe": "burner-mining-drill", "count": 1})
    act(h, "w", "wait", {"ticks": 100})
    wait_end(h, "w")
    act(h, "x", "craft_cancel", {})
    s = status(h, "x")
    print("craft_cancel", s["report"])
    assert s["status"] == "finished", s
    inv = inventory(h)
    gears, plates = inv.get("iron-gear-wheel", 0), inv.get("iron-plate", 0)
    assert gears >= 2 and plates + 2 * gears == 29 and inv.get("stone", 0) + 5 * inv.get(
        "stone-furnace", 0) == 5, inv
    assert set(inv) <= {"iron-gear-wheel", "iron-plate", "stone", "stone-furnace"}
    assert totals(h)["crafting"] == 0


# ====================================================================== mine / pickup

def test_mine_a_building_instead_of_picking_it_up(h):
    setup(h, stone_furnace=1)
    unit = build(h, "f1", "stone-furnace", 3, 0)
    bad_args(h, "m1", "mine", {"unit_number": unit})

def nearest_tree(h):
    teleport(h, 0, 0)
    trees = h.rcon("dev_find", {"what": "trees", "n": 1})
    assert trees["ok"] is True and trees["trees"], trees
    return trees["trees"][0], trees["character_mining_speed"]


def test_mine_a_tree_out_of_reach(h):
    tree, _ = nearest_tree(h)
    setup(h, tree["position"]["x"] - 20, tree["position"]["y"])
    refused(h, "m1", "mine", {**tree["position"], "name": tree["name"]}, "out_of_reach")


def test_mine_ore_beyond_resource_reach(h):
    """6 tiles: within reach_distance (10), beyond resource_reach_distance (2.7)."""
    setup(h, ORE[0] - 6, ORE[1])
    refused(h, "m1", "mine", {"x": ORE[0] - 0.5, "y": ORE[1] - 0.5, "name": "iron-ore",
                              "count": 1}, "out_of_reach")


def test_pickup_out_of_reach(h):
    setup(h, stone_furnace=1)
    unit = build(h, "f1", "stone-furnace", 8, 0)
    teleport(h, -5, 0)  # box 12.3
    refused(h, "u1", "pickup", {"unit_number": unit}, "out_of_reach")


def test_mining_a_tree_takes_its_mining_time(h):
    """A tree no other test touched: the game keeps mining progress on a tree whose mining was
    interrupted (test_ingame_actions ends a run mid-mine on the nearest tree), so that one can
    finish in less than its full time - the time was spent, in two commands."""
    teleport(h, 0, 0)
    trees = h.rcon("dev_find", {"what": "trees", "n": 6})
    tree, speed = trees["trees"][-1], trees["character_mining_speed"]
    setup(h, tree["position"]["x"] - 2, tree["position"]["y"])
    expected = tree["mining_time"] / speed * 60
    tick = poll(h)["tick"]
    act(h, "m1", "mine", {**tree["position"], "name": tree["name"]})
    s = wait_end(h, "m1")
    print("tree", tree, s["report"], "expected", expected)
    assert s["status"] == "finished", s
    assert ticks_of(s) >= expected and poll(h)["tick"] - tick >= expected


def test_mining_ore_takes_its_mining_time_per_ore(h):
    setup(h, ORE[0] - 2, ORE[1])
    tick = poll(h)["tick"]
    act(h, "m1", "mine", {"x": ORE[0] - 0.5, "y": ORE[1] - 0.5, "name": "iron-ore", "count": 2})
    s = wait_end(h, "m1")
    print("ore", s["report"])
    assert s["status"] == "finished" and s["report"]["gained"] == {"iron-ore": 2}, s
    expected = 2 * 1.0 / MINING_SPEED * 60  # iron ore: mining time 1 s
    assert ticks_of(s) >= expected and poll(h)["tick"] - tick >= expected


def test_pickup_takes_the_buildings_mining_time(h):
    setup(h, stone_furnace=1)
    unit = build(h, "f1", "stone-furnace", 3, 0)
    tick = poll(h)["tick"]
    act(h, "u1", "pickup", {"unit_number": unit})
    s = wait_end(h, "u1")
    assert s["status"] == "finished", s
    h.built.remove(unit)
    expected = 0.2 / MINING_SPEED * 60  # stone furnace: mining time 0.2 s -> 24 ticks
    assert ticks_of(s) >= expected and poll(h)["tick"] - tick >= expected
    assert inventory(h) == {"stone-furnace": 1}


def test_pickup_with_a_full_inventory(h):
    setup(h, stone_furnace=1)
    unit = build(h, "f1", "stone-furnace", 3, 0)
    h.rcon("dev_insert", {"unit_number": unit, "items": {"coal": 5, "iron-ore": 10}})
    stock(h, wood=80 * 100)  # every slot full
    s = refused(h, "u1", "pickup", {"unit_number": unit}, "inventory_full")
    assert s["report"]["slots_free"] == 0


# ====================================================================== insert / take

def test_insert_items_the_character_does_not_have(h):
    setup(h, stone_furnace=1, coal=5)
    unit = build(h, "f1", "stone-furnace", 3, 0)
    s = refused(h, "i1", "insert", {"unit_number": unit, "item": "coal", "count": 6}, "no_item")
    assert s["report"]["have"] == 5
    refused(h, "i2", "insert", {"unit_number": unit, "item": "wood", "count": 1}, "no_item")


def test_insert_above_one_stack_per_slot(h):
    """entity.insert alone puts 70 iron ore in a stone furnace's one input slot; a player's click
    stops at 50 (one stack). 50 move, the rest stays with the character, the sum is equal."""
    setup(h, stone_furnace=1, iron_ore=100)
    unit = build(h, "f1", "stone-furnace", 3, 0)
    before = totals(h)
    act(h, "i1", "insert", {"unit_number": unit, "item": "iron-ore", "count": 100})
    s = status(h, "i1")
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-ore": 50}, s
    assert r["capped"] == 20 and r["short"] == 50
    assert inventory(h) == {"iron-ore": 50}
    assert totals(h) == before


@pytest.mark.parametrize("item", ["iron-plate", "rocket", "coal"])
def test_ammo_goes_only_where_the_game_accepts_it(h, item):
    """A gun turret's slot takes only the ammo its gun fires: the game's insert refuses the
    rest, nothing moves, no tick runs."""
    setup(h, gun_turret=1, **{item.replace("-", "_"): 10})
    unit = build(h, "g1", "gun-turret", 3, 3)
    refused(h, "i1", "insert", {"unit_number": unit, "item": item, "count": 10}, "not_accepted")


def test_take_from_a_building_out_of_reach(h):
    setup(h, wooden_chest=1, iron_plate=10)
    unit = build(h, "c1", "wooden-chest", 8.5, 0.5)
    act(h, "i1", "insert", {"unit_number": unit, "item": "iron-plate", "count": 10})
    assert status(h, "i1")["status"] == "finished"
    teleport(h, -5, 0)
    refused(h, "t1", "take", {"unit_number": unit}, "out_of_reach")
    refused(h, "t2", "take", {"unit_number": unit, "inventory": "any"}, "out_of_reach")


def test_take_more_than_exists(h):
    setup(h, wooden_chest=1, iron_plate=30)
    unit = build(h, "c1", "wooden-chest", 2.5, 2.5)
    act(h, "i1", "insert", {"unit_number": unit, "item": "iron-plate", "count": 30})
    assert status(h, "i1")["status"] == "finished"
    before = totals(h)
    act(h, "t1", "take", {"unit_number": unit, "item": "iron-plate", "count": 50})
    s = status(h, "t1")
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-plate": 30}, s
    assert r["short"] == 20 and r["short_reason"] == "only_had"
    assert inventory(h) == {"iron-plate": 30} and totals(h) == before
    refused(h, "t2", "take", {"unit_number": unit, "item": "iron-plate", "count": 1}, "no_item")


# ====================================================================== configure / research

@pytest.mark.parametrize("recipe", ["assembling-machine-2",  # the force lacks it
                                    "iron-plate"])           # smelting: not this machine's
def test_set_a_recipe_the_force_lacks(h, recipe):
    setup(h, assembling_machine_1=1)
    unit = build(h, "a1", "assembling-machine-1", 4, 0)
    refused(h, "c1", "configure", {"unit_number": unit, "recipe": recipe}, "recipe_unavailable")
    assert h.rcon("ap_entity", {"unit_number": unit}).get("recipe") is None


@pytest.fixture
def no_research(h):
    for t in ("automation", "military", "logistics", "automation-science-pack", "steam-power",
              "electronics"):
        h.rcon("dev_research", {"technology": t, "researched": False})
    yield h


def test_research_with_prerequisites_missing(no_research):
    h = no_research
    setup(h)
    s = refused(h, "r1", "set_research", {"technology": "logistics"}, "prerequisites_missing")
    assert s["report"]["missing"] == ["automation-science-pack"]


@pytest.mark.parametrize("tech", ["electronics", "automation-science-pack"])  # trigger techs
def test_research_a_trigger_technology(no_research, tech):
    h = no_research
    setup(h)
    if tech == "automation-science-pack":  # its own prerequisites done: still not in labs
        for t in ("electronics", "steam-power"):
            h.rcon("dev_research", {"technology": t})
    s = refused(h, "r1", "set_research", {"technology": tech}, "unavailable")
    assert s["report"]["trigger"]


# ====================================================================== walk / wait

def test_walk_never_faster_than_running_speed_and_never_teleports(h):
    """The character's position sampled on every tick (dev_track): no step longer than the
    character's running speed, and distance / ticks never above it."""
    start, goal = open_ground(h, length=25)
    setup(h, start["x"], start["y"])
    assert h.rcon("dev_track", {"start": True})["ok"] is True
    act(h, "w1", "walk_to", {"x": goal["x"], "y": goal["y"] + 3})
    s = wait_end(h, "w1")
    r = h.rcon("dev_track", {})
    speed = r["running_speed"]
    pts = r["samples"]
    print("walk", s["report"], "samples", len(pts), "speed", speed)
    assert s["status"] == "finished", s
    assert len(pts) >= ticks_of(s) and 0.1 <= speed <= 0.2
    steps = [math.hypot(b["x"] - a["x"], b["y"] - a["y"]) / max(1, b["tick"] - a["tick"])
             for a, b in zip(pts, pts[1:])]
    assert max(steps) <= speed + 1e-3, max(steps)
    straight = math.hypot(pts[-1]["x"] - pts[0]["x"], pts[-1]["y"] - pts[0]["y"])
    assert straight > 15
    assert straight / (pts[-1]["tick"] - pts[0]["tick"]) <= speed + 1e-3
    assert ticks_of(s) >= straight / speed - 1


def test_wait_changes_nothing_but_time(h):
    """Nothing working: everything the same after 120 ticks but the tick. Then with a furnace
    smelting: only the furnace's ore turns into plates (ore + plates conserved) and its coal
    burns; the character, the chest and the entity counts stay as they were."""
    setup(h, wooden_chest=1, stone_furnace=1, iron_plate=7, coal=10, iron_ore=10)
    chest = build(h, "c1", "wooden-chest", 2.5, 2.5)
    act(h, "i1", "insert", {"unit_number": chest, "item": "iron-plate", "count": 5})
    furnace = build(h, "f1", "stone-furnace", -3, 0)
    before = totals(h)
    act(h, "w1", "wait", {"ticks": 120})
    s = wait_end(h, "w1")
    assert s["status"] == "finished" and s["report"]["waited"] == 120, s
    after = totals(h)
    assert after.pop("tick") - before.pop("tick") == 120
    assert after == before
    # with a machine working
    act(h, "i2", "insert", {"unit_number": furnace, "item": "coal", "count": 5})
    act(h, "i3", "insert", {"unit_number": furnace, "item": "iron-ore", "count": 10})
    inv = inventory(h)
    before = totals(h)
    act(h, "w2", "wait", {"ticks": 600})
    s = wait_end(h, "w2")
    assert s["status"] == "finished", s
    after = totals(h)
    print("wait", before, after)
    assert inventory(h) == inv
    assert after["entities"] == before["entities"]
    b, a = before["items"], after["items"]
    assert a.get("iron-plate", 0) > b.get("iron-plate", 0)  # it did smelt
    # ore + plates conserved, but for the one ore in the furnace's hands (being smelted: in no
    # inventory)
    in_hands = (b.get("iron-plate", 0) + b.get("iron-ore", 0)) - \
               (a.get("iron-plate", 0) + a.get("iron-ore", 0))
    assert in_hands in (0, 1), (b, a)
    assert a.get("coal", 0) <= b.get("coal", 0)
    assert set(a) <= set(b) | {"iron-plate"}


# ====================================================================== mine_area / pickup_many / save

def far_trees(h):
    """A rectangle around the nearest tree holding 2 to 6 trees, and those trees."""
    teleport(h, 0, 0)
    for t in h.rcon("dev_find", {"what": "trees", "n": 40})["trees"]:
        x, y = math.floor(t["position"]["x"]), math.floor(t["position"]["y"])
        box = (x - 3, y - 3, x + 4, y + 4)
        teleport(h, x, y)
        near = h.rcon("dev_find", {"what": "trees", "n": 50, "radius": 8})
        inside = [q for q in near["trees"] if box[0] <= q["position"]["x"] <= box[2] and
                  box[1] <= q["position"]["y"] <= box[3]]
        if 2 <= len(inside) <= 6:
            return box, inside, near["character_mining_speed"]
    pytest.skip("no small tree cluster near spawn")


def test_mine_area_far_away_walks_and_never_mines_from_afar(h):
    """The area is 20 tiles from the character: it walks there (no step longer than the running
    speed, sampled every tick with dev_track) and every tree is mined from within hand reach (the
    track comes within reach of each tree's box: about 2.7 tiles, never 20). Nothing is created:
    the wood gained is the trees' own."""
    box, trees, speed = far_trees(h)
    x1, y1, x2, y2 = box
    setup(h, x1 - 20, (y1 + y2) / 2)
    assert h.rcon("dev_track", {"start": True})["ok"] is True
    act(h, "ma", "mine_area", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "kinds": ["trees"]})
    s = wait_end(h, "ma", timeout_s=120)
    tr = h.rcon("dev_track", {})
    pts, run_speed = tr["samples"], tr["running_speed"]
    r = s["report"]
    print("far mine_area", r, "samples", len(pts))
    assert s["status"] == "finished", s
    assert r["mined"]["trees"] == len(trees) and r["walked"] >= 15
    assert r["gained"] == {"wood": sum(t["wood"] for t in trees)}
    steps = [math.hypot(b["x"] - a["x"], b["y"] - a["y"]) / max(1, b["tick"] - a["tick"])
             for a, b in zip(pts, pts[1:])]
    assert max(steps) <= run_speed + 1e-3, max(steps)
    for t in trees:
        closest = min(math.hypot(p["x"] - t["position"]["x"], p["y"] - t["position"]["y"])
                      for p in pts)
        assert closest <= 3.5, (t, closest)  # hand reach to the tree's box, never from afar
    assert pts[0]["x"] < x1 - 15  # it did start far away


def test_mine_area_never_faster_than_the_mining_time(h):
    """Trees mined one after another: the command's ticks are at least the sum of their mining
    times at the character's mining speed (a player's hand-mining time), the game's own count."""
    box, trees, speed = far_trees(h)
    x1, y1, x2, y2 = box
    setup(h, (x1 + x2) / 2, (y1 + y2) / 2)
    tick = poll(h)["tick"]
    act(h, "ma", "mine_area", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "kinds": ["trees"]})
    s = wait_end(h, "ma", timeout_s=120)
    assert s["status"] == "finished", s
    expected = sum(t["mining_time"] for t in trees) / speed * 60
    print("mine_area ticks", ticks_of(s), "mining time", expected, "trees", len(trees))
    assert ticks_of(s) >= expected and poll(h)["tick"] - tick >= expected


def test_pickup_many_of_another_forces_building(h):
    setup(h, stone_furnace=1)
    own = build(h, "f1", "stone-furnace", 3, 0)
    out = lua(h, 'local e = game.surfaces.nauvis.create_entity{name = "wooden-chest", '
                 'position = {-3.5, 0.5}, force = "enemy"} rcon.print(e and e.unit_number or 0)')
    enemy = int(out)
    assert enemy > 0, out
    try:
        r = bad_args(h, "pm", "pickup_many", {"unit_numbers": [own, enemy]})
        assert "unit_numbers[2]" in r["detail"] and "not your building" in r["detail"]
        assert at(h, 3, 0) != []  # the own furnace stayed too
    finally:
        lua(h, 'for _, e in pairs(game.surfaces.nauvis.find_entities_filtered{name = '
               '"wooden-chest", force = "enemy"}) do e.destroy() end rcon.print("ok")')


@pytest.mark.parametrize("name", ["test-save", "autopilot-", "autopilot-../../escape",
                                  "autopilot-x.zip", "AUTOPILOT-x", "saves/autopilot-x"])
def test_ap_save_with_a_name_without_the_prefix(h, name):
    """Only autopilot-<letters, digits, - _> is saved: nothing else is written (no file appears
    anywhere under the server's write-data), and the game stays paused on its tick."""
    setup(h)
    saves = Path(h.server_dir) / "saves"
    before_files = sorted(p.name for p in saves.glob("*")) if saves.exists() else []
    tick = poll(h)["tick"]
    r = h.rcon("ap_save", {"name": name})
    assert r["ok"] is False and r["error"] == "bad_args", r
    time.sleep(0.5)
    after_files = sorted(p.name for p in saves.glob("*")) if saves.exists() else []
    assert after_files == before_files
    assert not list(Path(h.server_dir).rglob("*escape*"))
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick


# ====================================================================== RCON only, devtools

def test_every_ap_command_is_registered_rcon_only(h):
    """Typing them in chat needs a player (none on the server: hand-play.md (docs/archive, git history) runs
    that on the player's client; tests_lua covers the handler). Here: the game's own command list
    holds exactly the mod's ap_* commands, each registered by the rcon_only wrapper."""
    cmds = h.rcon("dev_commands", {})["commands"]
    ap = {k: v for k, v in cmds.items() if k.startswith("ap_")}
    assert set(ap) == AP_COMMANDS
    assert all(v == "claude-autopilot (RCON only)" for v in ap.values()), ap
    mine = {k for k, v in cmds.items() if "claude-autopilot" in v}
    assert mine == AP_COMMANDS


def lua(h, code):
    """A /sc over RCON. On a fresh map the game swallows the first Lua command (it only warns that
    commands disable achievements), so an empty answer is asked again once."""
    out = h.rcon_raw("/sc " + code).strip()
    return out or h.rcon_raw("/sc " + code).strip()


def interface_present(h):
    return lua(h, 'rcon.print(tostring(remote.interfaces["claude-autopilot-test"] ~= nil))')


def test_test_interface_present_only_with_devtools(harness):
    """This server runs autopilot-devtools: the interface is there. A second server with
    claude-autopilot alone (as in a player's game) has no such interface and no dev_* commands."""
    assert interface_present(harness) == "true"
    second = type(harness)(base=Path(harness.base).parent / "ingame-nodevtools", devtools=False,
                           rcon_port=27017, game_port=34199)
    try:
        second.start(fresh_map=True)
        assert second.rcon("ap_poll", {})["ok"] is True  # claude-autopilot is loaded
        assert interface_present(second) == "false"
        cmds = lua(second, 'local n = 0 for k in pairs(commands.commands) do '
                           'if k:sub(1, 4) == "dev_" then n = n + 1 end end rcon.print(n)')
        assert cmds == "0"
        assert lua(second, 'rcon.print(tostring(script.active_mods["autopilot-devtools"]))') == \
            "nil"
        assert lua(second, 'rcon.print(tostring(script.active_mods["claude-autopilot"] ~= nil))') \
            == "true"
    finally:
        second.stop()
