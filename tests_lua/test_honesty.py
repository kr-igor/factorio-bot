"""honesty.lua: every player-rule check (reach, inventory, placement) against the fake world."""
import math

import pytest


@pytest.fixture
def hon(rt):
    return rt.lua.globals().require("scripts.honesty")


def d(rt, name):
    return rt.lua.globals().defines.direction[name]


def pos(rt, x, y):
    return rt.lua.table_from({"x": x, "y": y})


def give(rt, name, count):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": count}))


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def py(rt, v):
    return rt.m.to_py(v)


def call(fn, *args):
    """Call a Lua function returning several values; always a tuple."""
    out = fn(*args)
    return out if isinstance(out, tuple) else (out,)


# ------------------------------------------------------------------ snap

@pytest.mark.parametrize("name,x,y,want", [
    # measured in the placement results (2x2 furnace, 1x1 belt and chest)
    ("stone-furnace", 6.3, 0.3, (6, 0)),
    ("stone-furnace", 9.7, 0.7, (10, 1)),
    ("stone-furnace", 4.45, 0, (4, 0)),
    ("transport-belt", 3.3, 3.8, (3.5, 3.5)),
    ("transport-belt", 3.3, -3.8, (3.5, -3.5)),
    ("wooden-chest", 5, 3, (5.5, 3.5)),
    ("wooden-chest", -0.2, -0.9, (-0.5, -0.5)),
])
def test_snap(rt, hon, name, x, y, want):
    p, box = call(hon.snap, name, pos(rt, x, y), d(rt, "north"))
    assert (p.x, p.y) == want


def test_snap_uses_the_rotated_size(rt, hon):
    # boiler is 3 wide, 2 high: facing north x is odd (tile centre), y even (tile corner);
    # facing east the sizes swap
    p, box = call(hon.snap, "boiler", pos(rt, 0.3, 0.3), d(rt, "north"))
    assert (p.x, p.y) == (0.5, 0)
    assert (box.left_top.x, box.right_bottom.x) == pytest.approx((0.5 - 1.29, 0.5 + 1.29))
    p, box = call(hon.snap, "boiler", pos(rt, 0.3, 0.3), d(rt, "east"))
    assert (p.x, p.y) == (0, 0.5)
    assert (box.left_top.x, box.right_bottom.x) == pytest.approx((-0.79, 0.79))
    assert (box.left_top.y, box.right_bottom.y) == pytest.approx((0.5 - 1.29, 0.5 + 1.29))


@pytest.mark.parametrize("direction,lt,rb", [
    # offshore pump's box is not symmetric: -0.6..0.6 x -1.05..0.3 facing north
    ("north", (-0.6, -1.05), (0.6, 0.3)),
    ("east", (-0.3, -0.6), (1.05, 0.6)),
    ("south", (-0.6, -0.3), (0.6, 1.05)),
    ("west", (-1.05, -0.6), (0.3, 0.6)),
])
def test_snap_rotates_asymmetric_boxes(rt, hon, direction, lt, rb):
    p, box = call(hon.snap, "offshore-pump", pos(rt, 0.5, 0.5), d(rt, direction))
    got_lt = (box.left_top.x - p.x, box.left_top.y - p.y)
    got_rb = (box.right_bottom.x - p.x, box.right_bottom.y - p.y)
    assert got_lt == pytest.approx(lt) and got_rb == pytest.approx(rb)


def test_snap_unknown_entity(rt, hon):
    assert hon.snap("no-such-thing", pos(rt, 0, 0), d(rt, "north")) is None


# ------------------------------------------------------------------ reach

def test_reach_build_is_box_distance_to_build_distance(rt, hon):
    # character at (0, 0), build_distance 10; the furnace's box edge is 0.7 from its centre
    ok, dist = call(hon.reach_build, rt.character, "stone-furnace", pos(rt, 10.6, 0.2),
                    d(rt, "north"))
    # snapped to (11, 0): box from 10.3 -> out of reach
    assert ok is False and dist == pytest.approx(10.3)
    ok, dist = call(hon.reach_build, rt.character, "stone-furnace", pos(rt, 10.4, 0),
                    d(rt, "north"))
    assert ok is True and dist == pytest.approx(9.3)  # (10, 0): box from 9.3


def test_reach_build_follows_the_characters_build_distance(rt, hon):
    rt.character.build_distance = 5
    ok, _ = call(hon.reach_build, rt.character, "stone-furnace", pos(rt, 7, 0), d(rt, "north"))
    assert ok is False


def test_reach_entity_is_the_games_can_reach_entity(rt, hon):
    near = rt.add_entity(name="wooden-chest", type="container", x=9, y=0, unit_number=5)
    far = rt.add_entity(name="wooden-chest", type="container", x=11, y=0, unit_number=6)
    assert call(hon.reach_entity, rt.character, near)[0] is True
    assert call(hon.reach_entity, rt.character, far)[0] is False
    ok, dist = call(hon.reach_entity, rt.character, near)
    assert dist == pytest.approx(9 - 0.9)  # to its (fake) box


def test_reach_mine_trees_use_can_reach_and_resources_also_resource_reach(rt, hon):
    tree = rt.add_tree(5, 0)
    assert hon.reach_mine(rt.character, tree) is True   # the fake can_reach_entity says 10
    rt.character.reach_distance = 4
    assert hon.reach_mine(rt.character, tree) is False
    rt.character.reach_distance = 10
    ore_near = rt.add_entity(name="iron-ore", type="resource", x=2.5, y=0.5, amount=10, half=0.5)
    ore_far = rt.add_entity(name="iron-ore", type="resource", x=4.5, y=0.5, amount=10, half=0.5)
    assert hon.reach_mine(rt.character, ore_near) is True   # box 2.0 <= 2.7
    assert hon.reach_mine(rt.character, ore_far) is False   # box 4.0 > 2.7


# ------------------------------------------------------------------ inventory

def test_has_items_counts_the_characters_main_inventory(rt, hon):
    give(rt, "stone-furnace", 2)
    assert hon.has_items(rt.character, "stone-furnace", 2) is True
    assert hon.has_items(rt.character, "stone-furnace", 3) is False
    assert hon.has_items(rt.character, "wood", 1) is False


def test_has_items_never_reads_the_player(rt, hon):
    # the player's inventory (e.g. what a LuaPlayer reports) does not count; only the character's
    rt.player.get_main_inventory = rt.lua.eval("function() error('read the player') end")
    give(rt, "wood", 1)
    assert hon.has_items(rt.character, "wood", 1) is True


def test_has_items_without_a_main_inventory(rt, hon):
    rt.character.get_main_inventory = rt.lua.eval("function() return nil end")
    assert hon.has_items(rt.character, "wood", 1) is False
    assert hon.take_items(rt.character, "wood", 1) == 0
    over = py(rt, hon.give_items(rt.character, rt.lua.table_from(
        [rt.lua.table_from({"name": "wood", "count": 3})])))
    assert over == [{"name": "wood", "count": 3}]


def test_take_items_takes_at_most_what_is_there(rt, hon):
    give(rt, "wood", 3)
    assert hon.take_items(rt.character, "wood", 2) == 2 and count(rt, "wood") == 1
    assert hon.take_items(rt.character, "wood", 5) == 1 and count(rt, "wood") == 0
    assert hon.take_items(rt.character, "coal", 1) == 0


def test_give_items_returns_the_overflow_and_never_loses_items(rt, hon):
    rt.character.inventory.capacity = 10
    give(rt, "wood", 6)
    stacks = rt.lua.table_from([rt.lua.table_from({"name": "stone", "count": 3}),
                                rt.lua.table_from({"name": "coal", "count": 5})])
    over = py(rt, hon.give_items(rt.character, stacks))
    assert count(rt, "stone") == 3 and count(rt, "coal") == 1
    assert over == [{"name": "coal", "count": 4}]
    # conservation: given = inserted + overflow
    assert count(rt, "stone") + count(rt, "coal") + sum(o["count"] for o in over) == 8


def test_give_items_all_fit(rt, hon):
    over = hon.give_items(rt.character, rt.lua.table_from(
        [rt.lua.table_from({"name": "stone", "count": 3})]))
    assert py(rt, over) in ([], {}) and count(rt, "stone") == 3


# ------------------------------------------------------------------ can_place

def can_place(rt, hon, x, y, item="stone-furnace", name="stone-furnace", direction="north"):
    out = call(hon.can_place, rt.character, item, name, pos(rt, x, y), d(rt, direction))
    err, p = out[0], (out[1] if len(out) > 1 else None)
    return (py(rt, err) if err is not None else None), (py(rt, p) if p is not None else None)


def test_can_place_ok_returns_the_snapped_position(rt, hon):
    give(rt, "stone-furnace", 1)
    err, p = can_place(rt, hon, 5.3, 0.3)
    assert err is None and p == {"x": 5, "y": 0}
    check = rt.world.place_checks[len(rt.world.place_checks)]
    assert check.build_check_type == rt.lua.globals().defines.build_check_type.manual
    assert (check.position.x, check.position.y) == (5, 0) and check.name == "stone-furnace"
    assert count(rt, "stone-furnace") == 1  # a check changes nothing


def test_can_place_no_item_first(rt, hon):
    # out of reach AND blocked AND no item: no_item is reported (the decision's order)
    rt.world.cannot_place = True
    err, p = can_place(rt, hon, 30, 0)
    assert err["error"] == "no_item" and p == {"x": 30, "y": 0}
    assert len(rt.world.place_checks) == 0


def test_can_place_out_of_reach_before_cannot_place(rt, hon):
    give(rt, "stone-furnace", 1)
    rt.world.cannot_place = True
    err, _ = can_place(rt, hon, 30, 0)
    assert err["error"] == "out_of_reach" and "10" in err["detail"]
    assert len(rt.world.place_checks) == 0


def test_can_place_reach_edge_uses_the_snapped_box(rt, hon):
    give(rt, "stone-furnace", 1)
    assert can_place(rt, hon, 10.4, 0)[0] is None              # (10, 0), box 9.3
    assert can_place(rt, hon, 10.6, 0)[0]["error"] == "out_of_reach"  # (11, 0), box 10.3


def test_can_place_blocked(rt, hon):
    give(rt, "stone-furnace", 1)
    rt.add_entity(name="wooden-chest", type="container", x=4, y=0, unit_number=5, half=0.4)
    err, _ = can_place(rt, hon, 4, 0)
    assert err["error"] == "cannot_place"
    assert can_place(rt, hon, 7, 0)[0] is None


def test_can_place_needs_the_item_not_the_entity_name(rt, hon):
    give(rt, "stone-furnace", 1)
    err, _ = can_place(rt, hon, 3, 0, item="burner-mining-drill", name="burner-mining-drill")
    assert err["error"] == "no_item"


def test_can_place_unknown_entity(rt, hon):
    err, p = can_place(rt, hon, 3, 0, item="x", name="no-such-entity")
    assert err["error"] == "bad_args" and p is None


def test_box_distance(rt, hon):
    box = rt.lua.table_from({"left_top": pos(rt, 1, 1), "right_bottom": pos(rt, 3, 2)})
    assert hon.box_distance(pos(rt, 2, 1.5), box) == 0
    assert hon.box_distance(pos(rt, 0, 1.5), box) == 1
    assert hon.box_distance(pos(rt, 0, 0), box) == pytest.approx(math.sqrt(2))


# ------------------------------------------------------------------ place / pickup helpers

def stacks(rt, *items):
    return rt.lua.table_from([rt.lua.table_from({"name": n, "count": c, "quality": "normal"})
                              for n, c in items])


def test_fits_counts_slots_after_partial_stacks(rt, hon):
    rt.character.inventory.slots = 4
    give(rt, "coal", 40)     # one slot, room for 10 more
    give(rt, "wood", 100)    # one full slot
    ok, room = call(hon.fits, rt.character, stacks(rt, ("coal", 10), ("stone-furnace", 1)))
    assert ok is True and py(rt, room) == {"slots_needed": 1, "slots_free": 2}
    ok, room = call(hon.fits, rt.character, stacks(rt, ("coal", 11), ("stone-furnace", 1),
                                                   ("iron-ore", 5)))
    assert ok is False and py(rt, room) == {"slots_needed": 3, "slots_free": 2}


def test_fits_merges_the_same_item(rt, hon):
    rt.character.inventory.slots = 1
    ok, room = call(hon.fits, rt.character, stacks(rt, ("coal", 30), ("coal", 30)))
    assert ok is False and py(rt, room)["slots_needed"] == 2


def test_pick_up_ground_items_partial(rt, hon):
    rt.character.inventory.slots = 1
    give(rt, "iron-plate", 97)
    g = rt.add_entity(name="item-on-ground", type="item-entity", x=3, y=0, half=0.15,
                      stack={"name": "iron-plate", "count": 5})
    box = rt.lua.table_from({"left_top": pos(rt, 2, -1), "right_bottom": pos(rt, 4, 1)})
    picked, left = call(hon.pick_up_ground_items, rt.character, box)
    assert py(rt, picked) == {"iron-plate": 3} and py(rt, left) == {"iron-plate": 2}
    assert g.valid is True and g.stack.count == 2 and count(rt, "iron-plate") == 100


def test_fast_replace_target_same_group_same_tile(rt, hon):
    belt = rt.add_entity(name="transport-belt", type="transport-belt", x=3.5, y=0.5,
                         unit_number=9, half=0.4)
    assert hon.fast_replace_target(rt.character, "fast-transport-belt", pos(rt, 3.5, 0.5),
                                   d(rt, "east")).unit_number == belt.unit_number
    assert hon.fast_replace_target(rt.character, "transport-belt", pos(rt, 4.5, 0.5),
                                   d(rt, "east")) is None
    assert hon.fast_replace_target(rt.character, "stone-furnace", pos(rt, 3, 0),
                                   d(rt, "north")) is None


def test_reach_pickup_is_can_reach_entity(rt, hon):
    near = rt.add_entity(name="stone-furnace", type="furnace", x=9.5, y=0, half=0.7)
    far = rt.add_entity(name="stone-furnace", type="furnace", x=10.5, y=0, half=0.7)
    assert call(hon.reach_pickup, rt.character, near)[0] is True
    assert call(hon.reach_pickup, rt.character, far)[0] is False
