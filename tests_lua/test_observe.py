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
    p.character = lua.table_from({"valid": True, "health": 180.0,
                                  "position": lua.table_from({"x": 1.5, "y": -2.25})}) \
        if character else None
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
    assert s["reach"] == {"build": 10, "mine": 10, "resource": 2.7}
    assert s["tick"] == 1000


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
