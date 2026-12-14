"""observe.lua: run setup and the character's own state."""
import json

import pytest


@pytest.fixture
def observe(lua_mod):
    return lua_mod.lua.globals().require("scripts.observe")


def make_player(lua_mod, *, character=True, cursor=None, contents=(), queue=None):
    lua = lua_mod.lua
    p = lua_mod.player()
    p.position = lua.table_from({"x": 1.5, "y": -2.25})
    p.build_distance, p.reach_distance, p.resource_reach_distance = 10, 10, 2.7
    lua.globals().contents_ = lua.table_from([lua.table_from(c) for c in contents])
    inv = lua.eval("{ get_contents = function() return contents_ end }")
    p.get_main_inventory = lua.eval("function(inv) return function() return inv end end")(inv)
    if cursor is None:
        p.cursor_stack = lua.table_from({"valid_for_read": False})
    else:
        p.cursor_stack = lua.table_from({"valid_for_read": True, **cursor})
    p.crafting_queue = lua.table_from([lua.table_from(q) for q in queue]) if queue else None
    p.character = None
    if character:
        # with a player attached, the LuaControl fields read the same on the character
        c = lua.table_from({"valid": True, "health": 180.0,
                            "position": lua.table_from({"x": 1.5, "y": -2.25})})
        for k in ("get_main_inventory", "cursor_stack", "crafting_queue", "build_distance",
                  "reach_distance", "resource_reach_distance"):
            c[k] = p[k]
        p.character = c
    return p


def test_self_reports_protocol_fields(lua_mod, observe):
    p = make_player(lua_mod, cursor={"name": "wood", "count": 3, "quality": {"name": "normal"}},
                    contents=[{"name": "wood", "count": 4, "quality": "normal"},
                              {"name": "iron-plate", "count": 8, "quality": "normal"},
                              {"name": "iron-plate", "count": 2, "quality": "rare"}],
                    queue=[{"index": 1, "recipe": "iron-gear-wheel", "count": 2,
                            "prerequisite": False}])
    s = lua_mod.to_py(observe.self(p))
    assert s["position"] == {"x": 1.5, "y": -2.25}
    assert s["health"] == 180 and s["alive"] is True
    assert s["inventory"] == {"wood": 4, "iron-plate": 8, "iron-plate@rare": 2}
    assert s["cursor"] == {"name": "wood", "count": 3}
    assert s["crafting_queue"] == [{"recipe": "iron-gear-wheel", "count": 2, "progress": 0,
                                    "ticks_left": 62}]
    assert s["reach"] == {"build": 10, "mine": 2.7, "resource": 2.7}
    assert s["tick"] == 1000


def test_mine_reach_is_the_hand_mining_reach(lua_mod, observe):
    # reach_distance (10) is how far the character reaches to build and open things; trees,
    # rocks and resources are mined by hand only within resource_reach_distance (2.7): the
    # game's can_reach_entity refused a tree ~3.3 tiles away (end-to-end run, 2026-12-08).
    p = make_player(lua_mod)
    p.character.reach_distance, p.character.resource_reach_distance = 10, 3.5
    s = lua_mod.to_py(observe.self(p))
    assert s["reach"]["mine"] == 3.5 and s["reach"]["resource"] == 3.5


def test_self_without_character(lua_mod, observe):
    p = make_player(lua_mod, character=False)
    s = lua_mod.to_py(observe.self(p))
    assert s["alive"] is False and s["health"] == 0
    assert s["position"] == {"x": 1.5, "y": -2.25}
    assert s.get("cursor") is None and s["crafting_queue"] in ([], {})


def test_setup(lua_mod, observe):
    s = lua_mod.to_py(observe.setup())
    assert s["seed"] == 1234567 and s["game_version"] == "2.1.25" and s["mod_version"] == "0.1.0"
    assert s["map_settings"]["width"] == 0
    assert set(s["active_mods"]) >= {"base", "claude-autopilot"}


# --- scan (needs the fake world) ---

def test_scan_groups_resources_trees_rocks_and_lists_entities(rt):
    rt.add_tree(5, 0)
    rt.add_tree(2, 0, name="tree-02")
    rt.add_entity(name="big-rock", type="simple-entity", x=0, y=4)
    rt.add_entity(name="iron-ore", type="resource", x=1.5, y=1.5, amount=300, half=0.5)
    rt.add_entity(name="wooden-chest", type="container", x=-3, y=0, unit_number=9)
    rt.add_entity(name="stone-furnace", type="furnace", x=6, y=6, unit_number=10)
    rt.add_tree(70, 0)
    s = rt.invoke("ap_scan", {"radius": 10})
    assert s["entities"] == [
        {"unit_number": 9, "name": "wooden-chest", "type": "container",
         "position": {"x": -3, "y": 0}, "distance": 3},
        {"unit_number": 10, "name": "stone-furnace", "type": "furnace",
         "position": {"x": 6, "y": 6}, "distance": 8.5}]
    assert s["entity_counts"] == {"container": 1, "furnace": 1}
    assert s["trees"] == {"count": 2, "nearest": [
        {"name": "tree-02", "position": {"x": 2, "y": 0}, "distance": 2},
        {"name": "tree-01", "position": {"x": 5, "y": 0}, "distance": 5}]}
    assert s["rocks"] == {"count": 1, "nearest": [
        {"name": "big-rock", "position": {"x": 0, "y": 4}, "distance": 4}]}
    assert s["resources"] == [{"name": "iron-ore", "tiles": 1, "amount": 300,
                               "bbox": {"left_top": {"x": 1, "y": 1},
                                        "right_bottom": {"x": 2, "y": 2}},
                               "nearest": {"position": {"x": 1.5, "y": 1.5}, "distance": 2.1}}]
    assert s["position"] == {"x": 0, "y": 0} and s["radius"] == 10
    assert "truncated" not in s and isinstance(s["tick"], int)


def ore(rt, name, tiles, amount=100):
    for x, y in tiles:
        rt.add_entity(name=name, type="resource", x=x + 0.5, y=y + 0.5, amount=amount, half=0.5)


def test_scan_resource_patches_are_connected_tiles_of_one_name(rt):
    # a 3x2 iron block and one diagonal neighbour (same patch), a separate iron tile further out,
    # and copper touching the iron block (a different resource: its own patch)
    ore(rt, "iron-ore", [(2, 2), (3, 2), (4, 2), (2, 3), (3, 3), (4, 3), (5, 4)])
    ore(rt, "iron-ore", [(9, 9)], amount=50)
    ore(rt, "copper-ore", [(5, 2), (5, 3)])
    s = rt.invoke("ap_scan", {"radius": 20})
    patches = s["resources"]
    assert [(p["name"], p["tiles"], p["amount"]) for p in patches] == [
        ("iron-ore", 7, 700), ("copper-ore", 2, 200), ("iron-ore", 1, 50)]
    assert patches[0]["bbox"] == {"left_top": {"x": 2, "y": 2}, "right_bottom": {"x": 6, "y": 5}}
    assert patches[0]["nearest"] == {"position": {"x": 2.5, "y": 2.5}, "distance": 3.5}
    assert s["entities"] in ([], {}) and s["trees"]["count"] == 0


def test_scan_near_an_ore_patch_still_shows_the_trees_beyond_it(rt):
    # The plumbing checklist's finding: 200 ore tiles hid everything else.
    ore(rt, "iron-ore", [(x, y) for x in range(-10, 10) for y in range(-10, 10)])  # 400 tiles
    rt.add_tree(15, 0)
    rt.add_entity(name="big-rock", type="simple-entity", x=-14, y=0)
    s = rt.invoke("ap_scan", {"radius": 20})
    assert len(s["resources"]) == 1 and s["resources"][0]["tiles"] == 400
    assert s["trees"]["nearest"][0]["position"] == {"x": 15, "y": 0}
    assert s["rocks"]["count"] == 1
    assert "truncated" not in s


def test_scan_caps_each_type_and_counts_all(rt):
    for i in range(40):
        rt.add_entity(name="wooden-chest", type="container", x=1 + i * 0.5, y=3, unit_number=100 + i)
    rt.add_entity(name="stone-furnace", type="furnace", x=30, y=0, unit_number=99)
    for i in range(15):
        rt.add_tree(-2 - i, 0)
    s = rt.invoke("ap_scan", {"radius": 40})
    chests = [e for e in s["entities"] if e["type"] == "container"]
    assert len(chests) == 30 and [e["unit_number"] for e in chests] == list(range(100, 130))
    assert s["entities"][-1]["name"] == "stone-furnace"  # its own cap: not crowded out
    assert s["entity_counts"] == {"container": 40, "furnace": 1}
    assert s["trees"]["count"] == 15 and len(s["trees"]["nearest"]) == 10
    assert [t["position"]["x"] for t in s["trees"]["nearest"]] == [-2 - i for i in range(10)]


def test_scan_leaves_out_stumps_and_items_on_ground_unless_asked(rt):
    rt.add_entity(name="tree-07-stump", type="corpse", x=2, y=0)
    rt.add_entity(name="item-on-ground", type="item-entity", x=3, y=0)
    rt.add_entity(name="wooden-chest", type="container", x=4, y=0, unit_number=7)
    s = rt.invoke("ap_scan", {"radius": 10})
    assert [e["name"] for e in s["entities"]] == ["wooden-chest"]
    assert s["entity_counts"] == {"container": 1}
    s = rt.invoke("ap_scan", {"radius": 10, "types": ["corpse", "item-entity"]})
    assert [e["name"] for e in s["entities"]] == ["tree-07-stump", "item-on-ground"]
    assert s["types"] == ["corpse", "item-entity"]
    # only what was asked: no resources / trees / rocks keys
    assert "resources" not in s and "trees" not in s and "rocks" not in s


def test_scan_types_filter(rt):
    rt.add_tree(2, 0)
    rt.add_entity(name="wooden-chest", type="container", x=4, y=0, unit_number=7)
    rt.add_entity(name="stone-furnace", type="furnace", x=5, y=0, unit_number=8)
    s = rt.invoke("ap_scan", {"radius": 10, "types": ["furnace", "tree"]})
    assert [e["name"] for e in s["entities"]] == ["stone-furnace"]
    assert s["trees"]["count"] == 1 and "rocks" not in s and "resources" not in s


def test_scan_takes_an_entity_name_as_its_type(rt):
    rt.add_entity(name="wooden-chest", type="container", x=4, y=0, unit_number=7)
    rt.add_entity(name="stone-furnace", type="furnace", x=5, y=0, unit_number=8)
    s = rt.invoke("ap_scan", {"radius": 10, "types": ["stone-furnace"]})
    assert s["ok"] is not False and [e["name"] for e in s["entities"]] == ["stone-furnace"]


@pytest.mark.parametrize("types", [[], "furnace", {"a": "furnace"}, [1], [""],
                                   ["no-such-type"], ["furnace"] * 33])
def test_scan_bad_types(rt, types):
    out = rt.invoke("ap_scan", {"radius": 10, "types": types})
    assert out["ok"] is False and out["error"] == "bad_args", out


def test_scan_stays_under_8_kb_and_says_truncated(rt):
    # 25 types x 30 entities each (~750 listed) would be ~70 KB
    protos = rt.lua.globals().prototypes.entity
    for t in range(25):
        name = f"thing-{t}"
        protos[name] = rt.lua.table_from({"type": f"type-{t}"})
        for i in range(30):
            rt.add_entity(name=name, type=f"type-{t}", x=1 + i, y=t, unit_number=1000 + t * 100 + i)
    for i in range(30):
        rt.add_tree(-1 - i, -1)
    s = rt.m.invoke("ap_scan", '{"radius": 64}')
    import json
    size = len(json.dumps(s, separators=(",", ":")))
    assert size <= 8192, size
    assert s["truncated"] is True
    # the farthest went first: what is listed is nearer than anything dropped
    listed = [e["distance"] for e in s["entities"]] + \
             [t["distance"] for t in s["trees"]["nearest"]]
    assert len(s["entities"]) > 50 and max(listed) < 30
    assert s["entity_counts"]["type-0"] == 30 and s["trees"]["count"] == 30


def test_scan_radius_is_clamped_to_64(rt):
    rt.add_tree(70, 0)
    assert rt.invoke("ap_scan", {"radius": 100})["trees"]["count"] == 0
    rt.add_tree(60, 0)
    assert rt.invoke("ap_scan", {"radius": 100})["trees"]["count"] == 1
    assert rt.invoke("ap_scan", {})["trees"]["count"] == 0  # default 32
    for bad in (0, -1, "5"):
        assert rt.invoke("ap_scan", {"radius": bad})["error"] == "bad_args"


def test_observe_self_over_rcon(rt):
    s = rt.invoke("ap_observe_self")
    assert s["position"] == {"x": 0, "y": 0} and s["alive"] is True


# --- ap_dump: every prototype's player-relevant facts, in parts ---

# Prototype fields as read on 2.1.25 (green-science plan, Measured), on the fake world's prototypes.
DUMP_PROTOS = """
local function inserter(name, pick, drop, rot, ext)
  local p = prototypes.entity[name] or {}
  p.name, p.type, p.tile_width, p.tile_height = name, "inserter", 1, 1
  p.collision_box = { left_top = { x = -0.15, y = -0.15 }, right_bottom = { x = 0.15, y = 0.15 } }
  p.inserter_pickup_position, p.inserter_drop_position = pick, drop
  p.get_inserter_rotation_speed = function() return rot end
  p.get_inserter_extension_speed = function() return ext end
  p.inserter_chases_belt_items = true
  p.inserter_stack_size_bonus = 0
  p.items_to_place_this = { { name = name, count = 1 } }
  prototypes.entity[name] = p
end
inserter("burner-inserter", { 0, -1 }, { 0, 1.2 }, 0.013, 0.02)
prototypes.entity["burner-inserter"].burner_prototype = {
  fuel_categories = { chemical = true }, effectivity = 1, emissions_per_joule = { pollution = 0 } }
prototypes.entity["burner-inserter"].get_max_energy_usage = function() return 2400 end
local f = prototypes.entity["stone-furnace"]
f.energy_usage = 1500
f.get_max_energy_usage = function() return 1500 end
f.burner_prototype = { fuel_categories = { chemical = true }, effectivity = 1,
                       emissions_per_joule = { pollution = 3.7037037037037037e-07, spores = 0 } }
f.emissions_per_second = { pollution = 0 }
local b = prototypes.entity["boiler"]
b.fluidbox_prototypes = { { production_type = "output", filter = { name = "steam" },
  pipe_connections = { { connection_type = "normal", direction = 0, flow_direction = "output",
    positions = { { x = 0, y = -0.5 }, { x = 0.5, y = 0 }, { x = 0, y = 0.5 },
                  { x = -0.5, y = 0 } } } } } }
prototypes.entity["small-electric-pole"].get_supply_area_distance = function() return 2.5 end
prototypes.entity["transport-belt"].belt_speed = 0.03125
local c = prototypes.entity["character"]
c.crafting_categories = { crafting = true }
c.build_distance, c.reach_distance, c.reach_resource_distance, c.running_speed = 10, 10, 2.7, 0.15
c.get_inventory_size = function(i) return i == defines.inventory.character_main and 80 or nil end
defines.inventory = { character_main = 1 }
prototypes.item["iron-plate"].hidden = false
prototypes.item["blueprint"].hidden = true
prototypes.recipe["pipe"].hidden = true
prototypes.technology = {}
for name, t in pairs(world.technologies) do
  prototypes.technology[name] = { name = name, enabled = t.enabled, hidden = t.prototype.hidden,
    prerequisites = t.prerequisites, effects = t.prototype.effects,
    research_trigger = t.prototype.research_trigger,
    research_unit_ingredients = t.research_unit_ingredients,
    research_unit_count = t.research_unit_count, research_unit_energy = t.research_unit_energy }
end
world.technologies["electronics"].researched = true
"""


def dump_all(rt):
    first = rt.invoke("ap_dump", {"what": "prototypes"})
    assert first["ok"] is True, first
    parts = [first] + [rt.invoke("ap_dump", {"what": "prototypes", "part": k})
                       for k in range(2, first["parts"] + 1)]
    out = {s: {} for s in ("recipes", "items", "entities", "technologies")}
    for p in parts:
        assert p["ok"] is True and p["parts"] == first["parts"], p
        for s in out:
            for rec in p[s] or []:
                assert rec["name"] not in out[s]
                out[s][rec["name"]] = rec
    for s in out:
        assert len(out[s]) == first["counts"][s], s
    return first, out


def test_dump_reads_every_prototype_and_changes_nothing(rt):
    rt.lua.execute(DUMP_PROTOS)
    tick, paused = rt.game.tick, rt.game.tick_paused
    first, d = dump_all(rt)
    assert rt.game.tick == tick and rt.game.tick_paused == paused
    assert first["what"] == "prototypes" and first["game_version"] == "2.1.25"
    # recipes: not hidden; the force's enabled flag; hand-craftable by the character's categories
    assert "pipe" not in d["recipes"]
    gear = d["recipes"]["iron-gear-wheel"]
    assert gear["seconds"] == 0.5 and gear["categories"] == ["crafting"]
    assert gear["ingredients"] == [{"type": "item", "name": "iron-plate", "amount": 2}]
    assert gear["products"] == [{"type": "item", "name": "iron-gear-wheel", "amount": 1}]
    assert gear["enabled"] is True and gear["hand_craftable"] is True
    assert d["recipes"]["electronic-circuit"]["enabled"] is False
    assert d["recipes"]["iron-plate"]["hand_craftable"] is False
    # items: not hidden; fuel
    assert "blueprint" not in d["items"]
    assert d["items"]["coal"] == {"name": "coal", "stack_size": 50, "fuel_value_mj": 4,
                                  "fuel_categories": ["chemical"]}
    assert d["items"]["stone-furnace"]["place_result"] == "stone-furnace"
    # entities: what an item places, and the character
    assert "tree-01" not in d["entities"] and "iron-ore" not in d["entities"]
    ch = d["entities"]["character"]
    assert ch["main_inventory_size"] == 80 and ch["build_distance"] == 10
    assert ch["reach_resource_distance"] == 2.7 and ch["running_speed"] == 0.15
    assert ch["crafting_categories"] == ["crafting"]
    ins = d["entities"]["burner-inserter"]
    assert ins["pickup_offset"] == {"x": 0, "y": -1} and ins["drop_offset"] == {"x": 0, "y": 1.2}
    assert ins["rotation_speed"] == 0.013 and ins["extension_speed"] == 0.02
    assert ins["energy_source"] == "burner" and ins["fuel_categories"] == ["chemical"]
    assert ins["max_energy_usage_kw"] == pytest.approx(144)
    assert "emissions_per_minute" not in ins  # zero emissions are left out
    furnace = d["entities"]["stone-furnace"]
    assert furnace["size"] == [2, 2] and furnace["crafting_speed"] == 1
    assert furnace["emissions_per_minute"]["pollution"] == pytest.approx(2)
    assert furnace["energy_usage_kw"] == pytest.approx(90)
    boiler = d["entities"]["boiler"]["fluid_boxes"][0]
    assert boiler["filter"] == "steam" and boiler["production_type"] == "output"
    conn = boiler["connections"][0]
    assert conn["direction"] == "north" and conn["flow"] == "output"
    assert conn["positions"] == {"north": {"x": 0, "y": -0.5}, "east": {"x": 0.5, "y": 0},
                                 "south": {"x": 0, "y": 0.5}, "west": {"x": -0.5, "y": 0}}
    pole = d["entities"]["small-electric-pole"]
    assert pole["wire_reach"] == 7.5 and pole["supply_area_distance"] == 2.5
    assert d["entities"]["transport-belt"]["belt_items_per_s"] == 15
    assert d["entities"]["pipe-to-ground"]["max_underground_distance"] == 10
    # technologies: trigger or unit cost, prerequisites, unlocks, the force's researched flag
    auto = d["technologies"]["automation"]
    assert auto["prerequisites"] == ["automation-science-pack"]
    assert auto["unlocks"] == ["assembling-machine-1"]
    assert auto["unit"] == {"count": 10, "seconds": 10, "packs": {"automation-science-pack": 1}}
    assert auto["researched"] is False
    el = d["technologies"]["electronics"]
    assert el["researched"] is True and "unit" not in el
    assert el["trigger"]["type"] == "craft-item" and el["trigger"]["item"] == "copper-plate"
    assert el["trigger"]["count"] == 10
    assert d["technologies"]["secret"]["enabled"] is False


def test_dump_parts_stay_under_the_part_size_and_cover_everything(rt):
    rt.lua.execute(DUMP_PROTOS)
    _, whole = dump_all(rt)
    rt.lua.execute('require("scripts.observe").DUMP_PART_BYTES = 1500')
    first, parted = dump_all(rt)
    assert first["parts"] > 3
    assert parted == whole
    for k in range(1, first["parts"] + 1):
        p = rt.invoke("ap_dump", {"what": "prototypes", "part": k})
        recs = sum(len(p[s] or []) for s in ("recipes", "items", "entities", "technologies"))
        size = sum(len(json.dumps(r, separators=(",", ":")))
                   for s in ("recipes", "items", "entities", "technologies") for r in p[s] or [])
        assert recs >= 1 and (size <= 1500 or recs == 1), (k, size)


@pytest.mark.parametrize("args, says", [
    ({}, "what"), ({"what": "entities"}, "what"),
    ({"what": "prototypes", "part": 0}, "part must be 1 to"),
    ({"what": "prototypes", "part": 99}, "part must be 1 to"),
    ({"what": "prototypes", "part": 1.5}, "whole number"),
    ({"what": "prototypes", "part": "1"}, "whole number")])
def test_dump_bad_args(rt, args, says):
    rt.lua.execute(DUMP_PROTOS)
    r = rt.invoke("ap_dump", args)
    assert r["ok"] is False and r["error"] == "bad_args" and says in r["detail"], r


def test_dump_needs_no_run_and_reads_the_player_force():
    from conftest import RT
    rt = RT(attach=False)
    rt.lua.execute(DUMP_PROTOS)
    rt.lua.execute("game.forces = { player = world.force }")
    _, d = dump_all(rt)
    assert d["recipes"]["iron-gear-wheel"]["enabled"] is True
    assert d["technologies"]["electronics"]["researched"] is True


# --- observation at scale: ap_area_status, ap_power, ap_pollution, ap_tiles, ap_finished ---

SCALE_HELPERS = """
function status_of(name) return defines.entity_status[name] end
-- a belt at (x, y) facing `dir` (defines.direction name) with lane contents {left = {item = n},
-- right = ...}; neighbours are linked with link(a, b) (a outputs into b)
-- a transport line holding `contents` ({item = n}, copied): get_contents, remove_item (what the
-- pick-up key takes) and get_detailed_contents (one entry per item, ids from a world counter)
function belt_line_fake(contents, l)
  local c = {}
  for n, k in pairs(contents or {}) do c[n] = k end
  local t = { line_length = l or 1, contents = c }
  t.get_contents = function()
    local out = {}
    for n, k in pairs(c) do
      if k > 0 then out[#out + 1] = { name = n, count = k, quality = "normal" } end
    end
    return out
  end
  -- t.moving = function(tick) -> {{name, id}, ...}: the items on the line at that tick (a test's
  -- moving belt); else the contents, each item with a fixed id
  t.get_detailed_contents = function()
    local out = {}
    if t.moving then
      for _, it in ipairs(t.moving(game.tick)) do
        out[#out + 1] = { stack = { name = it[1], count = 1 }, unique_id = it[2], position = 0 }
      end
      return out
    end
    local names = {}
    for n in pairs(c) do names[#names + 1] = n end
    table.sort(names)
    for ni, n in ipairs(names) do
      for j = 1, c[n] do
        out[#out + 1] = { stack = { name = n, count = 1 }, unique_id = ni * 1000 + j, position = 0 }
      end
    end
    return out
  end
  t.remove_item = function(s)
    local n = math.min(s.count or 1, c[s.name] or 0)
    c[s.name] = (c[s.name] or 0) - n
    if c[s.name] == 0 then c[s.name] = nil end
    world.belt_removed = (world.belt_removed or 0) + n
    return n
  end
  return t
end
function belt(unit, x, y, dir, left, right, opts)
  opts = opts or {}
  local e = world.add_entity{ name = opts.name or "transport-belt", type = opts.type or "transport-belt",
                              x = x, y = y, unit_number = unit, half = 0.4,
                              direction = defines.direction[dir] }
  e.belt_neighbours = { inputs = {}, outputs = {} }
  local lines = {}
  local len = opts.len or 1
  local function line(contents, l)
    return belt_line_fake(contents, l)
  end
  lines[1], lines[2] = line(left, len), line(right, len)
  if opts.type == "underground-belt" then
    e.belt_to_ground_type = opts.ug
    lines[3], lines[4] = line({}, opts.ug_len or 0), line({}, opts.ug_len or 0)
  end
  e.get_max_transport_line_index = function() return #lines end
  e.get_transport_line = function(i) return lines[i] end
  return e
end
function link(a, b)
  a.belt_neighbours.outputs[#a.belt_neighbours.outputs + 1] = b
  b.belt_neighbours.inputs[#b.belt_neighbours.inputs + 1] = a
end
function machine(unit, name, type_, x, y, status, recipe, input, output, force)
  local invs = { {}, {}, {} }
  if type_ == "assembling-machine" then invs = { input or {}, output or {} }
  elseif type_ == "furnace" then invs = { {}, input or {}, output or {} } end
  local e = world.add_entity{ name = name, type = type_, x = x, y = y, unit_number = unit,
                              status = defines.entity_status[status], recipe = recipe,
                              inventories = invs, force = force }
  return e
end
function pole(unit, x, y, net, flow, inputs, outputs)
  local e = world.add_entity{ name = "small-electric-pole", type = "electric-pole", x = x, y = y,
                              unit_number = unit, half = 0.2 }
  e.electric_network_id = net
  e.electric_network = { parent_network = { flow_last_tick = flow } }
  e.electric_network_statistics = {
    input_counts = inputs or {}, output_counts = outputs or {},
    get_flow_count = function(spec)
      local t = spec.category == "input" and (inputs or {}) or (outputs or {})
      return t[spec.name] or 0
    end }
  return e
end
"""


@pytest.fixture
def srt(rt):
    rt.lua.execute(SCALE_HELPERS)
    return rt


def g(rt):
    return rt.lua.globals()


def lt(rt, v):
    return rt.lua.table_from(v) if isinstance(v, dict) else v


def machine(rt, unit, name, type_, x, y, status, recipe=None, input=None, output=None, force=None):
    return g(rt).machine(unit, name, type_, x, y, status, recipe,
                         rt.lua.table_from(input or {}), rt.lua.table_from(output or {}), force)


def jsize(r):
    return len(json.dumps(r, separators=(",", ":")))


def test_area_status_counts_machines_and_says_what_problem_machines_lack(srt):
    rt = srt
    machine(rt, 20, "assembling-machine-1", "assembling-machine", 4.5, 4.5, "working",
            "iron-gear-wheel", {"iron-plate": 10})
    # no gears: two crafts of assembling-machine-1 need 10 gears and 18 plates; it holds 12 plates
    machine(rt, 21, "assembling-machine-1", "assembling-machine", 8.5, 4.5, "no_ingredients",
            "assembling-machine-1", {"iron-plate": 12})
    machine(rt, 22, "assembling-machine-1", "assembling-machine", 12.5, 4.5, "full_output",
            "iron-gear-wheel", {}, {"iron-gear-wheel": 100})
    machine(rt, 23, "stone-furnace", "furnace", 4, 9, "no_fuel")
    machine(rt, 24, "assembling-machine-1", "assembling-machine", 8.5, 9.5, "working",
            "iron-gear-wheel", force=rt.lua.table_from({"name": "enemy"}))  # not ours
    machine(rt, 25, "assembling-machine-1", "assembling-machine", 80.5, 4.5, "no_ingredients",
            "iron-gear-wheel")  # outside the area
    for u, st in ((30, "waiting_for_source_items"), (31, "waiting_for_source_items"),
                  (32, "working")):
        rt.add_entity(name="burner-inserter", type="inserter", x=u - 20.5, y=12.5, unit_number=u,
                      status=g(rt).status_of(st))
    tick = rt.game.tick
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 20, "y2": 20})
    assert r["ok"] is True and rt.game.tick == tick
    assert r["machines"] == {"assembling-machine-1": {"working": 1, "no_ingredients": 1,
                                                      "full_output": 1},
                             "stone-furnace": {"no_fuel": 1}}
    assert r["inserters"] == {"waiting_for_source_items": 2, "working": 1}
    probs = {p["unit_number"]: p for p in r["problems"]}
    assert set(probs) == {21, 22, 23} and r["problems_total"] == 3
    assert probs[21]["lacks"] == {"iron-gear-wheel": 10, "iron-plate": 6}
    assert probs[21]["recipe"] == "assembling-machine-1" and probs[21]["status"] == "no_ingredients"
    assert probs[21]["position"] == {"x": 8.5, "y": 4.5} and probs[21]["name"] == "assembling-machine-1"
    assert probs[22]["full"] == {"iron-gear-wheel": 100} and "lacks" in probs[22]
    assert probs[23]["status"] == "no_fuel" and "lacks" not in probs[23]
    assert r["belts"] == {"runs_total": 0, "backed_up": 0, "empty": 0, "moving": 0}
    assert r["area"] == {"x1": 0, "y1": 0, "x2": 20, "y2": 20} and "truncated" not in r


def test_area_status_counts_turrets_armed_or_without_ammo(srt):
    rt = srt
    rt.add_entity(name="gun-turret", type="ammo-turret", x=3, y=3, unit_number=50,
                  status=g(rt).status_of("working"), inventories=[{"firearm-magazine": 10}])
    rt.add_entity(name="gun-turret", type="ammo-turret", x=7, y=3, unit_number=51,
                  status=g(rt).status_of("no_ammo"))
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
    assert r["machines"] == {"gun-turret": {"working": 1, "no_ammo": 1}}
    assert [p["unit_number"] for p in r["problems"]] == [51]
    assert r["problems"][0]["status"] == "no_ammo" and "ammo" not in r["problems"][0]


def test_area_status_lab_lacks_the_current_researchs_packs(srt):
    rt = srt
    rt.world.queue = rt.lua.table_from(["logistics"])
    rt.add_entity(name="lab", type="lab", x=3.5, y=3.5, unit_number=40,
                  status=g(rt).status_of("missing_science_packs"))
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
    assert r["problems"][0]["lacks"] == {"automation-science-pack": 1}


def test_area_status_belt_runs_backed_up_empty_moving(srt):
    rt = srt
    G = g(rt)
    full = rt.lua.table_from({"iron-plate": 4})
    # run A: 5 belts east, both lanes full (4 per lane per tile): backed up
    a = [G.belt(100 + i, 2.5 + i, 2.5, "east", full, full) for i in range(5)]
    for x, y in zip(a, a[1:]):
        G.link(x, y)
    # run B: 3 belts south, nothing on them: empty; its last belt side-loads onto run C
    b = [G.belt(200 + i, 2.5, 5.5 + i, "south", None, None) for i in range(3)]
    for x, y in zip(b, b[1:]):
        G.link(x, y)
    # run C: 3 belts east, one lane half full: moving; B's last belt (facing south) feeds C's first
    half = rt.lua.table_from({"copper-plate": 2})
    c = [G.belt(300 + i, 1.5 + i, 8.5, "east", half, None) for i in range(3)]
    for x, y in zip(c, c[1:]):
        G.link(x, y)
    prev = G.belt(299, 0.5, 8.5, "east", half, None)
    G.link(prev, c[0])
    G.link(b[-1], c[1])  # side-load: c[1] has two inputs and b[-1] faces another way
    # an underground pair continues its run: entrance -> exit through underground_belt_neighbour
    u_in = G.belt(400, 10.5, 12.5, "east", full, full,
                  rt.lua.table_from({"type": "underground-belt", "name": "underground-belt",
                                     "ug": "input", "len": 0.5, "ug_len": 0}))
    u_out = G.belt(401, 13.5, 12.5, "east", full, full,
                   rt.lua.table_from({"type": "underground-belt", "name": "underground-belt",
                                      "ug": "output", "len": 0.5, "ug_len": 0}))
    u_in.underground_belt_neighbour = u_out
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 20, "y2": 20})
    assert r["belts"] == {"runs_total": 4, "backed_up": 2, "empty": 1, "moving": 1}
    runs = r["runs"]
    assert [x["state"] for x in runs] == ["backed_up", "backed_up", "empty", "moving"]
    assert runs[0]["belts"] == 5 and runs[0]["from"] == {"x": 2.5, "y": 2.5}
    assert runs[0]["to"] == {"x": 6.5, "y": 2.5} and runs[0]["direction"] == "east"
    assert runs[0]["fill"] == {"left": 1, "right": 1}
    assert runs[0]["items"]["left"] == {"iron-plate": 20}
    assert runs[1]["belts"] == 2 and runs[1]["from"] == {"x": 10.5, "y": 12.5}
    assert runs[2]["belts"] == 3 and runs[2]["direction"] == "south"
    # C (with the belt before it) is one run of 4; B's side-load ends B
    assert runs[3]["belts"] == 4 and runs[3]["from"] == {"x": 0.5, "y": 8.5}
    assert runs[3]["fill"] == {"left": 0.5, "right": 0}
    assert runs[3]["items"]["left"] == {"copper-plate": 8}


def test_area_status_a_belt_loop_is_one_run(srt):
    rt = srt
    G = g(rt)
    ring = [G.belt(500 + i, x, y, d, None, None)
            for i, (x, y, d) in enumerate([(1.5, 1.5, "east"), (2.5, 1.5, "south"),
                                           (2.5, 2.5, "west"), (1.5, 2.5, "north")])]
    for x, y in zip(ring, ring[1:] + ring[:1]):
        G.link(x, y)
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    assert r["belts"]["runs_total"] == 1 and r["runs"][0]["belts"] == 4


def test_area_status_caps_problems_and_runs_and_stays_under_8_kb(srt):
    rt = srt
    G = g(rt)
    for i in range(120):
        machine(rt, 1000 + i, "assembling-machine-1", "assembling-machine", 1.5 + (i % 12) * 3,
                1.5 + (i // 12) * 3, "no_ingredients", "assembling-machine-1")
    for i in range(60):
        G.belt(3000 + i, 0.5 + i, 60.5, "east", None, None)
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 100, "y2": 100})
    assert r["problems_total"] == 120 and 0 < len(r["problems"]) <= 30
    assert r["belts"]["runs_total"] == 60 and 0 < len(r["runs"]) <= 20
    assert r["machines"]["assembling-machine-1"]["no_ingredients"] == 120
    assert jsize(r) <= 8192


@pytest.mark.parametrize("args", [{}, {"x1": 0, "y1": 0, "x2": 10}, {"x1": 0, "y1": 0, "x2": "9",
                                                                      "y2": 9},
                                  {"x1": 5, "y1": 0, "x2": 5, "y2": 9},
                                  {"x1": 0, "y1": 0, "x2": 300, "y2": 9}])
def test_area_status_bad_args(srt, args):
    r = srt.invoke("ap_area_status", args)
    assert r["ok"] is False and r["error"] == "bad_args"


def test_power_per_network_from_the_networks_flow(srt):
    rt = srt
    G = g(rt)
    flow = rt.lua.table_from({"maximum_consumption": 28933.33, "maximum_production": 15000,
                              "total_transfer": 15000, "consumption_satisfaction": 0.5184,
                              "accumulator_energy": 0, "accumulator_capacity": 0})
    p1 = G.pole(50, 1.5, 1.5, 7, flow, rt.lua.table_from({"assembling-machine-1": 3875}),
                rt.lua.table_from({"steam-engine": 3875}))
    G.pole(51, 5.5, 1.5, 7, flow)
    small = rt.lua.table_from({"maximum_consumption": 100, "maximum_production": 1000,
                               "total_transfer": 100, "consumption_satisfaction": 1,
                               "accumulator_energy": 5e6, "accumulator_capacity": 1e7})
    G.pole(52, 30.5, 1.5, 9, small, rt.lua.table_from({"lab": 100}),
           rt.lua.table_from({"accumulator": 100}))
    r = rt.invoke("ap_power")
    assert r["ok"] is True and r["networks_total"] == 2
    n7, n9 = r["networks"]
    assert n7["network"] == 7 and n7["poles"] == 2 and n7["satisfaction"] == 0.52
    assert n7["demand_w"] == 1736000 and n7["production_max_w"] == 900000
    assert n7["transfer_w"] == 900000 and "accumulators" not in n7
    assert n7["minute"] == {"consumption_w": 232500, "production_w": 232500,
                            "consumers": [{"name": "assembling-machine-1", "watts": 232500}],
                            "producers": [{"name": "steam-engine", "watts": 232500}]}
    assert n7["pole"]["unit_number"] == 50
    assert n9["satisfaction"] == 1 and n9["accumulators"] == {"energy_mj": 5, "capacity_mj": 10}
    one = rt.invoke("ap_power", {"unit_number": 52})
    assert [n["network"] for n in one["networks"]] == [9] and one["networks"][0]["poles"] == 1
    for bad in (999, 0, "52", 1.5):
        assert rt.invoke("ap_power", {"unit_number": bad})["error"] == "bad_args", bad
    assert p1.valid


def test_power_lists_at_most_ten_networks(srt):
    rt = srt
    flow = rt.lua.table_from({"maximum_consumption": 10, "maximum_production": 10,
                              "total_transfer": 10, "consumption_satisfaction": 1})
    for i in range(14):
        g(rt).pole(60 + i, 1.5 + i * 20, 1.5, 100 + i, flow)
    r = rt.invoke("ap_power")
    assert r["networks_total"] == 14 and len(r["networks"]) == 10


def test_pollution_chunks_spawners_and_attacks(srt):
    rt = srt
    w = rt.world
    for cx, cy, p in [(0, 0, 50.0), (1, 0, 20.0), (3, 0, 2.5), (-1, -1, 0), (40, 0, 99.0)]:
        w.chunks[len(w.chunks) + 1] = rt.lua.table_from({"x": cx, "y": cy})
        w.pollution[f"{cx},{cy}"] = p
    enemy = rt.lua.table_from({"name": "enemy"})
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=110, y=10, unit_number=900,
                  force=enemy)  # chunk (3, 0): polluted
    rt.add_entity(name="spitter-spawner", type="unit-spawner", x=-100, y=-200, unit_number=901,
                  force=enemy)  # clean
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=1290, y=10, unit_number=902,
                  force=enemy)  # beyond the radius
    tick = rt.game.tick
    r = rt.invoke("ap_pollution", {"radius": 512})
    assert r["ok"] is True and rt.game.tick == tick
    assert r["chunks"] == 4 and r["polluted_chunks"] == 3 and r["polluted_sum"] == 72.5
    assert r["total"] == 171.5
    assert r["farthest"] == {"position": {"x": 112, "y": 16}, "distance": 113.1, "pollution": 2.5}
    assert r["most"] == {"position": {"x": 16, "y": 16}, "pollution": 50}
    assert r["spawners"]["count"] == 2 and r["spawners"]["polluted"] == 1
    assert r["spawners"]["nearest"]["position"] == {"x": 110, "y": 10}
    assert r["spawners"]["nearest_polluted"]["pollution"] == 2.5
    assert r["attacks"] == {"hits": 0, "attacked": 0, "lost": 0}
    assert r["spawn"] == {"x": 0, "y": 0} and r["radius"] == 512
    assert rt.invoke("ap_pollution", {})["radius"] == 512
    for bad in (0, -5, 5000, "100"):
        assert rt.invoke("ap_pollution", {"radius": bad})["error"] == "bad_args"


def test_finished_sums_the_machines_on_a_recipe(srt):
    rt = srt
    a = machine(rt, 70, "assembling-machine-1", "assembling-machine", 1.5, 1.5, "working",
                "iron-gear-wheel")
    a.products_finished = 30
    b = machine(rt, 71, "assembling-machine-1", "assembling-machine", 5.5, 1.5, "no_ingredients",
                "iron-gear-wheel")
    b.products_finished = 12
    c = machine(rt, 72, "assembling-machine-1", "assembling-machine", 9.5, 1.5, "working",
                "copper-cable")
    c.products_finished = 99
    f = machine(rt, 73, "stone-furnace", "furnace", 20, 1, "no_ingredients")
    f.previous_recipe = rt.lua.table_from({"name": rt.lua.table_from({"name": "iron-plate"})})
    f.products_finished = 7
    r = rt.invoke("ap_finished", {"recipe": "iron-gear-wheel"})
    assert r["sum"] == 42 and r["machines_total"] == 2 and r["recipe"] == "iron-gear-wheel"
    assert r["machines"] == [
        {"unit_number": 70, "name": "assembling-machine-1", "products_finished": 30,
         "status": "working"},
        {"unit_number": 71, "name": "assembling-machine-1", "products_finished": 12,
         "status": "no_ingredients"}]
    assert rt.invoke("ap_finished", {"recipe": "iron-plate"})["sum"] == 7
    assert rt.invoke("ap_finished", {"recipe": "unobtainium"})["error"] == "bad_args"
    assert rt.invoke("ap_finished", {})["error"] == "bad_args"


def test_finished_lists_at_most_80_but_sums_all(srt):
    rt = srt
    for i in range(100):
        m = machine(rt, 2000 + i, "assembling-machine-1", "assembling-machine", i * 3.5, 50.5,
                    "working", "iron-gear-wheel")
        m.products_finished = 1
    r = rt.invoke("ap_finished", {"recipe": "iron-gear-wheel"})
    assert r["sum"] == 100 and r["machines_total"] == 100 and len(r["machines"]) <= 80
    assert jsize(r) <= 8192


def test_tiles_water_resources_obstacles_cliffs_entities_as_rectangles(srt):
    rt = srt
    w = rt.world
    # water: an L of 3x2 + 1x1 below its left column; deepwater one tile; out-of-map one tile
    for x, y in [(2, 2), (3, 2), (4, 2), (2, 3), (3, 3), (4, 3), (2, 4)]:
        w.tiles[f"{x},{y}"] = "water"
    w.tiles["9,9"] = "deepwater"
    w.tiles["0,9"] = "out-of-map"
    w.tiles["50,50"] = "water"  # outside the area
    for x in range(5, 8):
        for y in range(5, 7):
            rt.add_entity(name="iron-ore", type="resource", x=x + 0.5, y=y + 0.5, amount=100,
                          half=0.5)
    rt.add_tree(1.4, 7.6)
    rt.add_entity(name="big-rock", type="simple-entity", x=8.5, y=1.5)
    rt.add_entity(name="cliff", type="cliff", x=12, y=12)
    rt.add_entity(name="stone-furnace", type="furnace", x=11, y=3, unit_number=80)
    rt.add_entity(name="burner-inserter", type="inserter", x=12.5, y=5.5, unit_number=81,
                  direction=rt.lua.globals().defines.direction.east,
                  force=rt.lua.table_from({"name": "neutral"}))
    rt.add_entity(name="tree-07-stump", type="corpse", x=13.5, y=1.5)
    ug = rt.add_entity(name="underground-belt", type="underground-belt", x=14.5, y=9.5,
                       unit_number=82, direction=rt.lua.globals().defines.direction.west)
    ug.belt_to_ground_type = "output"
    r = rt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 16, "y2": 16})
    assert r["ok"] is True
    assert r["water"] == {"water": [[2, 2, 3, 2], [2, 4, 1, 1]], "deepwater": [[9, 9, 1, 1]],
                          "out-of-map": [[0, 9, 1, 1]]}
    assert r["resources"] == {"iron-ore": [[5, 5, 3, 2, 600]]}
    assert r["obstacles"] == {"tree-01": [[1, 7]], "big-rock": [[8, 1]]}
    assert r["cliffs"] == [{"x": 12, "y": 12}]
    assert r["entities"] == [
        {"name": "stone-furnace", "type": "furnace", "x": 11, "y": 3},
        {"name": "burner-inserter", "type": "inserter", "x": 12.5, "y": 5.5,
         "direction": "east", "force": "neutral"},
        {"name": "underground-belt", "type": "underground-belt", "x": 14.5, "y": 9.5,
         "direction": "west", "belt_to_ground_type": "output"}]
    assert r["entities_total"] == 3 and r["obstacles_total"] == 2 and "truncated" not in r


def test_tiles_lists_an_assemblers_recipe(srt):
    rt = srt
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=4.5, y=4.5,
                  unit_number=90, half=1.2, recipe="iron-gear-wheel")
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=8.5, y=4.5,
                  unit_number=91, half=1.2)
    r = rt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 16, "y2": 16})
    assert r["entities"] == [
        {"name": "assembling-machine-1", "type": "assembling-machine", "x": 4.5, "y": 4.5,
         "recipe": "iron-gear-wheel"},
        {"name": "assembling-machine-1", "type": "assembling-machine", "x": 8.5, "y": 4.5}]


def _forest(rt):
    for x in range(64):
        for y in range(0, 64, 2):
            rt.add_tree(x + 0.5, y + 0.5, name=f"tree-0{(x + y) % 9 + 1}")
    for i in range(200):
        rt.add_entity(name="wooden-chest", type="container", x=i % 64 + 0.5, y=i // 64 * 2 + 1.5,
                      unit_number=5000 + i)


def test_tiles_of_a_dense_block_come_whole(srt):
    """ap_tiles is the companion's (never Claude's): a whole 64 x 64 forest with 200 chests
    fits its cap, so the companion need not split the block."""
    _forest(srt)
    r = srt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    assert "truncated" not in r and jsize(r) > 8192
    assert len(r["entities"]) == 200 and sum(len(v) for v in r["obstacles"].values()) == 2048


def test_tiles_over_their_cap_are_cut_and_say_so(srt):
    rt = srt
    _forest(rt)
    rt.lua.execute('require("scripts.observe").MAX_TILES_BYTES = 8000')
    r = rt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    assert r["truncated"] is True and jsize(r) <= 8192
    assert r["obstacles_total"] == 2048 and r["entities_total"] == 200
    assert len(r["entities"]) < 200


@pytest.mark.parametrize("args", [{}, {"x1": 0.5, "y1": 0, "x2": 10, "y2": 10},
                                  {"x1": 0, "y1": 0, "x2": 65, "y2": 10},
                                  {"x1": 0, "y1": 10, "x2": 10, "y2": 0}])
def test_tiles_bad_args(srt, args):
    assert srt.invoke("ap_tiles", args)["error"] == "bad_args"


def test_scale_observations_need_a_run():
    from conftest import RT
    rt = RT(attach=False)
    for cmd, args in [("ap_area_status", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
                      ("ap_power", {}), ("ap_pollution", {}),
                      ("ap_tiles", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
                      ("ap_finished", {"recipe": "iron-gear-wheel"})]:
        assert rt.invoke(cmd, args)["error"] == "no_run", cmd


def test_self_names_its_surface_off_nauvis_only(lua_mod, observe):
    lua = lua_mod.lua
    p = make_player(lua_mod)
    p.character.surface = lua.table_from({"name": "nauvis"})
    assert "surface" not in lua_mod.to_py(observe.self(p))
    p.character.surface = lua.table_from({"name": "vulcanus"})
    assert lua_mod.to_py(observe.self(p))["surface"] == "vulcanus"
