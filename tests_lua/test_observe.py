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
    assert s["crafting_queue"] == [{"recipe": "iron-gear-wheel", "count": 2}]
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
