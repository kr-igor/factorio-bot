"""ghosts.lua / actions/ghost_actions.lua / build_plan as_ghosts: ghosts and deconstruction orders
from anywhere charted (honesty item G), against the fake world with ghost and logistic support
patched in below."""
import json

import pytest

from conftest import RT

PATCH = """
local orig_create, orig_can = world.surface.create_entity, world.surface.can_place_entity
world.ghost_checks = {}
for _, n in ipairs({"stone-furnace", "assembling-machine-2", "transport-belt", "wooden-chest"}) do
  prototypes.entity[n].items_to_place_this = { { name = n, count = 1 } }
end
world.surface.can_place_entity = function(spec)
  if spec.build_check_type == defines.build_check_type.manual_ghost then
    world.ghost_checks[#world.ghost_checks + 1] = spec
    if world.cannot_place then return false end
    return world.blocker(spec.name, spec.position, spec.direction or 0) == nil
  end
  return orig_can(spec)
end
world.surface.create_entity = function(spec)
  if spec.name ~= "entity-ghost" then return orig_create(spec) end
  world.creates[#world.creates + 1] = spec
  local proto = prototypes.entity[spec.inner_name]
  world.next_unit = world.next_unit + 1
  local g = world.add_entity({ name = "entity-ghost", type = "entity-ghost", x = spec.position.x,
                               y = spec.position.y, direction = spec.direction or 0,
                               unit_number = world.next_unit, force = spec.force, half = 0.01 })
  g.ghost_name = spec.inner_name
  g.ghost_prototype = proto
  g.set_recipe = function(r) g.recipe = r end
  g.get_recipe = function() return g.recipe and world.recipes[g.recipe] end
  return g
end
"""

MARKS = """
function world.markable(e)
  e.marked = false
  e.to_be_deconstructed = function() return e.marked end
  e.order_deconstruction = function(force, player) e.marked = true; return true end
  e.cancel_deconstruction = function(force, player) e.marked = false end
  return e
end
"""


@pytest.fixture
def g(rt):
    rt.lua.execute(PATCH)
    rt.lua.execute(MARKS)
    return rt


def act(rt, kind, args, cid="G"):
    out = rt.act(cid, kind, args)
    assert out["ok"] is True, out
    return rt.status(cid)


def ghosts(rt):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].type == "entity-ghost"]


# ------------------------------------------------------------------ place_ghost

def test_ghost_far_out_of_reach_no_item_is_placed_instantly(g):
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 90, "y": 40})
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["ghost"]["name"] == "stone-furnace" and r["ghost"]["position"] == {"x": 90, "y": 40}
    assert r["ghost"]["unit_number"] > 0
    [e] = ghosts(g)
    assert e.ghost_name == "stone-furnace" and e.force.name == "player"
    spec = g.world.creates[len(g.world.creates)]
    assert spec.name == "entity-ghost" and spec.inner_name == "stone-furnace"
    assert spec.raise_built is True and spec.force.name == "player"
    check = g.world.ghost_checks[len(g.world.ghost_checks)]
    assert check.build_check_type == g.lua.globals().defines.build_check_type.manual_ghost
    assert g.character.inventory.get_item_count("stone-furnace") == 0


def test_same_ghost_again_is_unchanged(g):
    act(g, "place_ghost", {"name": "stone-furnace", "x": 20, "y": 20}, "A")
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 20, "y": 20}, "B")
    assert s["status"] == "finished" and s["report"]["unchanged"] is True
    assert len(ghosts(g)) == 1


def test_game_refusal_is_cannot_place_and_creates_nothing(g):
    g.world.cannot_place = True
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 20, "y": 20})
    assert s["status"] == "blocked" and s["reason"] == "cannot_place"
    assert ghosts(g) == []


def test_uncharted_ground_is_refused(g):
    g.world.uncharted["3,0"] = True
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 100, "y": 5})
    assert s["status"] == "blocked" and s["reason"] == "uncharted"
    assert ghosts(g) == []


def test_recipe_is_set_on_an_assembler_ghost(g):
    s = act(g, "place_ghost", {"name": "assembling-machine-2", "x": 30, "y": 30,
                               "recipe": "iron-gear-wheel"})
    assert s["status"] == "finished", s
    assert s["report"]["ghost"]["recipe"] == "iron-gear-wheel"
    assert ghosts(g)[0].recipe == "iron-gear-wheel"


def test_recipe_on_a_furnace_is_listed_not_fatal(g):
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 30, "y": 30, "recipe": "iron-plate"})
    assert s["status"] == "finished" and "furnace" in s["report"]["recipe_failed"]
    assert len(ghosts(g)) == 1


@pytest.mark.parametrize("args", [
    {"x": 1, "y": 1}, {"name": "stone-furnace", "x": "a", "y": 1},
    {"name": "nope", "x": 1, "y": 1}, {"name": "stone-furnace", "x": 1, "y": 1, "direction": "up"},
    {"name": "tree-01", "x": 1, "y": 1},
])
def test_bad_args(g, args):
    out = g.act("X", "place_ghost", args)
    assert out["ok"] is False and out["error"] == "bad_args", out
    assert ghosts(g) == []


# ------------------------------------------------------------------ build_plan as_ghosts

def test_build_plan_as_ghosts_places_all_without_items_or_walking(g):
    out = g.act("P", "build_plan", {
        "as_ghosts": True,
        "entities": [{"name": "stone-furnace", "x": 60, "y": 60},
                     {"name": "assembling-machine-2", "x": 70, "y": 60, "recipe": "iron-gear-wheel"},
                     {"name": "wooden-chest", "x": 80, "y": 60}],
        "lines": [{"item": "transport-belt", "from": {"x": 60, "y": 66}, "to": {"x": 64, "y": 66}}],
    })
    assert out["ok"] is True, out
    s = g.status("P")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["total"] == 8 and r["ghost_count"] == 8
    assert r["by_name"] == {"stone-furnace": 1, "assembling-machine-2": 1, "wooden-chest": 1,
                            "transport-belt": 5}
    assert r["need"]["transport-belt"] == 5 and r["need"]["stone-furnace"] == 1
    assert len(ghosts(g)) == 8
    assert r["recipes_set"][0]["recipe"] == "iron-gear-wheel"
    assert g.character.position.x == 0  # nobody walked


def test_build_plan_as_ghosts_skips_what_stands_and_reports_refusals(g):
    g.add_entity(name="wooden-chest", type="container", x=80.5, y=60.5, unit_number=777)
    g.lua.execute("""
      local orig = world.surface.can_place_entity
      world.surface.can_place_entity = function(spec)
        if spec.position.x < 65 then return false end
        return orig(spec)
      end""")
    out = g.act("P", "build_plan", {"as_ghosts": True, "entities": [
        {"name": "stone-furnace", "x": 60, "y": 60}, {"name": "wooden-chest", "x": 80.5, "y": 60.5},
        {"name": "stone-furnace", "x": 70, "y": 60}]})
    assert out["ok"] is True
    s = g.status("P")
    assert s["status"] == "blocked" and s["reason"] == "cannot_place"
    r = s["report"]
    assert r["ghost_count"] == 1 and r["failed_total"] == 1 and r["failed"][0]["index"] == 1
    assert [x["index"] for x in r["skipped"]] == [2]


def test_as_ghosts_must_be_boolean(g):
    out = g.act("P", "build_plan", {"as_ghosts": "yes", "entities": [
        {"name": "stone-furnace", "x": 60, "y": 60}]})
    assert out["ok"] is False and out["error"] == "bad_args"


# ------------------------------------------------------------------ deconstruction

def neutral(rt):
    return rt.lua.table_from({"name": "neutral"})


def markable(rt, e):
    return rt.world.markable(e)


def test_deconstruct_mark_marks_buildings_trees_and_rocks_in_an_area(g):
    chest = markable(g, g.add_entity(name="wooden-chest", type="container", x=50.5, y=50.5,
                                     unit_number=801))
    tree = markable(g, g.add_tree(52.5, 50.5))
    tree.force = neutral(g)
    rock = markable(g, g.add_entity(name="big-rock", type="simple-entity", x=54, y=52,
                                    force=neutral(g)))
    ore = markable(g, g.add_entity(name="iron-ore", type="resource", x=51.5, y=51.5, amount=5,
                                   force=neutral(g)))
    s = act(g, "deconstruct_mark", {"x1": 48, "y1": 48, "x2": 60, "y2": 60})
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["marked"] == 3 and r["by_name"] == {"wooden-chest": 1, "tree-01": 1, "big-rock": 1}
    assert chest.marked and tree.marked and rock.marked and not ore.marked
    # kinds filter
    for e in (chest, tree, rock):
        e.marked = False
    s = act(g, "deconstruct_mark", {"x1": 48, "y1": 48, "x2": 60, "y2": 60, "kinds": ["trees"]}, "K")
    assert s["report"]["marked"] == 1 and tree.marked and not chest.marked


def test_mark_one_tree_by_point_then_cancel_it(g):
    tree = markable(g, g.add_tree(52.5, 50.5))
    tree.force = neutral(g)
    s = act(g, "deconstruct_mark", {"x": 52.5, "y": 50.5})
    assert s["report"]["marked"] == 1 and tree.marked
    s = act(g, "cancel_mark", {"x": 52.5, "y": 50.5}, "C")
    assert s["report"]["cancelled"] == 1 and not tree.marked


def test_mark_nothing_is_blocked(g):
    s = act(g, "deconstruct_mark", {"x1": 0, "y1": 0, "x2": 4, "y2": 4})
    assert s["status"] == "blocked" and s["reason"] == "nothing_to_mark"


def test_mark_ignores_uncharted_trees_and_other_forces(g):
    g.world.uncharted["1,0"] = True
    t = markable(g, g.add_tree(40.5, 5.5))
    t.force = neutral(g)
    enemy = markable(g, g.add_entity(name="wooden-chest", type="container", x=10.5, y=10.5,
                                     unit_number=900, force=g.lua.table_from({"name": "enemy"})))
    s = act(g, "deconstruct_mark", {"x1": 0, "y1": 0, "x2": 60, "y2": 60})
    assert s["status"] == "blocked" and not t.marked and not enemy.marked


@pytest.mark.parametrize("args", [
    {"x1": 0, "y1": 0, "x2": 100, "y2": 10}, {"x1": 5, "y1": 0, "x2": 1, "y2": 3}, {},
    {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": ["cars"]},
])
def test_mark_bad_args(g, args):
    out = g.act("X", "deconstruct_mark", args)
    assert out["ok"] is False and out["error"] == "bad_args", out


def test_cancel_ghosts_removes_the_forces_ghosts_in_the_area(g):
    act(g, "place_ghost", {"name": "stone-furnace", "x": 20, "y": 20}, "A")
    act(g, "place_ghost", {"name": "stone-furnace", "x": 40, "y": 40}, "B")
    s = act(g, "cancel_ghosts", {"x1": 10, "y1": 10, "x2": 30, "y2": 30}, "C")
    assert s["status"] == "finished" and s["report"]["removed"] == 1
    assert s["report"]["by_name"] == {"stone-furnace": 1}
    assert len(ghosts(g)) == 1


# ------------------------------------------------------------------ surface

def test_place_ghost_takes_a_surface_of_the_force(g):
    other = g.world.new_surface("aquilo", 2)
    g.game.surfaces["aquilo"] = other
    gun = g.add_entity(name="gun-turret", type="ammo-turret", x=5, y=5, unit_number=777)
    gun.surface = other                                   # the force has a building there
    s = act(g, "place_ghost", {"name": "stone-furnace", "x": 90, "y": 40, "surface": "aquilo"})
    assert s["status"] == "finished", s
    [e] = ghosts(g)
    assert e.surface.name == "aquilo" and e.ghost_name == "stone-furnace"
    assert len(g.world.find_in(g.world.surface, g.lua.table_from({"type": "entity-ghost"}))) == 0


def test_place_ghost_and_marks_refuse_a_surface_without_buildings(g):
    for kind, args in (("place_ghost", {"name": "stone-furnace", "x": 1, "y": 1}),
                       ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
                       ("cancel_mark", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
                       ("cancel_ghosts", {"x1": 0, "y1": 0, "x2": 5, "y2": 5})):
        out = g.act("S", kind, {**args, "surface": "nowhere"})
        assert out["ok"] is False and out["error"] == "bad_args" and "no surface" in out["detail"], out
        assert ghosts(g) == []


def test_build_plan_as_ghosts_on_remote_surface(g):
    other = g.world.new_surface("aquilo", 2)
    g.game.surfaces["aquilo"] = other
    gun = g.add_entity(name="gun-turret", type="ammo-turret", x=5, y=5, unit_number=777)
    gun.surface = other
    s = act(g, "build_plan", {
        "as_ghosts": True, "surface": "aquilo",
        "entities": [{"name": "stone-furnace", "x": 90, "y": 40}]})
    assert s["status"] == "finished" and s["report"]["ghost_count"] == 1, s
    [e] = ghosts(g)
    assert e.surface.name == "aquilo" and e.ghost_name == "stone-furnace"
    bad = g.act("P2", "build_plan", {
        "surface": "aquilo", "entities": [{"name": "stone-furnace", "x": 92, "y": 40}]})
    assert bad["ok"] is False and bad["error"] == "bad_args"

