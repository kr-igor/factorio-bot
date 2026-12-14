"""actions/pave.lua against the fake world: tiles laid one per tick within build reach, walking
along the rows, skips (already paved / water), the replaced floor's item back, running out.

The fake ground has the 2.1.25 shapes measured on the test server: LuaSurface.get_tile(x, y) ->
{name, prototype = {walking_speed_modifier, collision_mask = {layers}, mineable_properties}};
set_tiles keeps the ground below as the hidden tile; an item's place_as_tile_result = {result =
tile prototype, condition = {layers}} (stone-brick: stone-path, 1.3, not on water_tile)."""
import pytest

from conftest import RT

SETUP = r"""
local function tile(name, speed, layers, product)
  return {name = name, walking_speed_modifier = speed, collision_mask = {layers = layers or {}},
          mineable_properties = {minable = product ~= nil,
                                 products = product and {{type = "item", name = product, amount = 1}} or {}}}
end
local T = {["grass-1"] = tile("grass-1", 1), water = tile("water", 1, {water_tile = true}),
           ["stone-path"] = tile("stone-path", 1.3, {}, "stone-brick"),
           concrete = tile("concrete", 1.4, {}, "concrete"),
           landfill = tile("landfill", 1, {}, "landfill")}
prototypes.tile = T
local function floor(item, t)
  prototypes.item[item] = {name = item, stack_size = 100,
    place_as_tile_result = {result = T[t], condition = {layers = {water_tile = true}}}}
end
floor("stone-brick", "stone-path")
floor("concrete", "concrete")
floor("landfill", "landfill")
world.set_tile_calls = {}
world.surface.get_tile = function(x, y)
  local name = world.tiles[math.floor(x) .. "," .. math.floor(y)] or "grass-1"
  return {name = name, prototype = T[name], position = {x = x, y = y}}
end
world.surface.set_tiles = function(tiles, correct, remove, decoratives, raise, player)
  world.set_tile_calls[#world.set_tile_calls + 1] = {remove = remove, raise = raise,
                                                       tick = game.tick}
  if world.tiles_refused then return end
  for _, t in ipairs(tiles) do
    world.tiles[t.position[1] .. "," .. t.position[2]] = t.name
  end
end
"""


@pytest.fixture
def pv():
    rt = RT()
    rt.lua.execute(SETUP)
    return rt


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def count(rt, name):
    return int(rt.character.inventory.get_item_count(name))


def tile(rt, x, y):
    return rt.world.tiles[f"{x},{y}"] or "grass-1"


def set_tile(rt, x, y, name):
    rt.world.tiles[f"{x},{y}"] = name


def until_done(rt, cid, ticks=2000, on_path=None):
    answered = 0
    for _ in range(ticks):
        s = rt.status(cid)
        if s["status"] != "running":
            return s
        reqs = rt.path_requests()
        if len(reqs) > answered:
            answered = len(reqs)
            goal = reqs[-1].params.goal
            rt.path_found([(goal.x, goal.y)])
        rt.run_ticks(1)
    return rt.status(cid)


def test_a_line_in_reach_is_laid_one_tile_per_tick(pv):
    give(pv, "stone-brick", 20)
    pv.act("p1", "pave", {"item": "stone-brick", "x1": -3, "y1": 1, "x2": 3, "y2": 1})
    s = until_done(pv, "p1")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["laid"] == 6 and r["tiles"] == 6 and count(pv, "stone-brick") == 14
    assert all(tile(pv, x, 1) == "stone-path" for x in range(-3, 3))
    ticks = [c.tick for c in pv.world.set_tile_calls.values()]
    assert len(set(ticks)) == len(ticks) == 6  # one per game tick
    call = pv.world.set_tile_calls[1]
    assert call.remove == "abort_on_collision" and call["raise"] is True


def test_far_tiles_are_walked_to(pv):
    give(pv, "stone-brick", 100)
    pv.act("p1", "pave", {"item": "stone-brick", "x1": 0, "y1": 2, "x2": 40, "y2": 2})
    s = until_done(pv, "p1")
    assert s["status"] == "finished" and s["report"]["laid"] == 40, s
    assert s["report"]["walked"] > 20
    assert len(pv.path_requests()) >= 1


def test_paved_and_water_tiles_are_skipped(pv):
    give(pv, "stone-brick", 20)
    set_tile(pv, 1, 0, "concrete")    # better already
    set_tile(pv, 2, 0, "stone-path")  # the same
    set_tile(pv, 3, 0, "water")
    pv.act("p1", "pave", {"item": "stone-brick", "x1": 0, "y1": 0, "x2": 5, "y2": 0})
    s = until_done(pv, "p1")
    assert s["report"]["laid"] == 2 and s["report"]["skipped"] == {"paved": 2, "water": 1}
    assert tile(pv, 3, 0) == "water" and tile(pv, 1, 0) == "concrete"


def test_concrete_over_stone_path_gives_the_brick_back(pv):
    give(pv, "concrete", 3)
    for x in range(3):
        set_tile(pv, x, 0, "stone-path")
    pv.act("p1", "pave", {"item": "concrete", "x1": 0, "y1": 0, "x2": 3, "y2": 0})
    s = until_done(pv, "p1")
    assert s["status"] == "finished" and s["report"]["laid"] == 3
    assert count(pv, "concrete") == 0 and count(pv, "stone-brick") == 3


def test_running_out_is_no_item_with_short_of(pv):
    give(pv, "stone-brick", 2)
    pv.act("p1", "pave", {"item": "stone-brick", "x1": 0, "y1": 0, "x2": 5, "y2": 0})
    s = until_done(pv, "p1")
    assert s["status"] == "blocked" and s["reason"] == "no_item", s
    assert s["report"]["laid"] == 2 and s["report"]["short_of"] == 3


def test_a_tile_the_game_refuses_is_skipped_and_nothing_taken(pv):
    give(pv, "stone-brick", 5)
    pv.world.tiles_refused = True
    pv.act("p1", "pave", {"item": "stone-brick", "x1": 0, "y1": 0, "x2": 2, "y2": 0})
    s = until_done(pv, "p1")
    assert s["report"]["laid"] == 0 and s["report"]["skipped"] == {"blocked": 2}
    assert count(pv, "stone-brick") == 5


@pytest.mark.parametrize("args", [
    {"item": "iron-plate", "x1": 0, "y1": 0, "x2": 3, "y2": 0},
    {"item": "landfill", "x1": 0, "y1": 0, "x2": 3, "y2": 0},
    {"item": "stone-brick", "x1": 0, "y1": 0, "x2": 70, "y2": 0},
    {"item": "stone-brick", "x1": 0, "y1": 0, "x2": "a", "y2": 0},
])
def test_bad_args(pv, args):
    out = pv.act("p1", "pave", args)
    assert out["ok"] is False and out["error"] == "bad_args", out
