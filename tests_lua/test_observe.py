"""observe.lua: run setup and the character's own state."""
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

def test_scan_lists_entities_nearest_first(rt):
    rt.add_tree(5, 0)
    rt.add_tree(2, 0, name="tree-02")
    rt.add_entity(name="iron-ore", type="resource", x=1.5, y=1.5, amount=300, half=0.5)
    rt.add_entity(name="wooden-chest", type="container", x=-3, y=0, unit_number=9)
    rt.add_tree(70, 0)
    s = rt.invoke("ap_scan", {"radius": 10})
    ents = s["entities"]
    assert [e["name"] for e in ents] == ["tree-02", "iron-ore", "wooden-chest", "tree-01"]
    assert ents[1] == {"name": "iron-ore", "type": "resource",
                       "position": {"x": 1.5, "y": 1.5}, "amount": 300}
    assert ents[2]["unit_number"] == 9 and "unit_number" not in ents[0]
    assert s["total"] == 4 and "truncated" not in s
    assert isinstance(s["tick"], int)


def test_scan_radius_is_clamped_to_64(rt):
    rt.add_tree(70, 0)
    assert rt.invoke("ap_scan", {"radius": 100})["entities"] in ([], {})
    assert len(rt.invoke("ap_scan", {})["entities"]) == 0  # default 32
    for bad in (0, -1, "5"):
        assert rt.invoke("ap_scan", {"radius": bad})["error"] == "bad_args"


def test_observe_self_over_rcon(rt):
    s = rt.invoke("ap_observe_self")
    assert s["position"] == {"x": 0, "y": 0} and s["alive"] is True
