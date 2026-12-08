import math

import pytest
from lupa.lua52 import LuaError

O = {"x": 0, "y": 0}


@pytest.fixture
def geom(require_mod):
    return require_mod("scripts.geom")


def at(angle_deg, r=10.0):
    """Point at a compass angle (0 = north, clockwise) from the origin; y points south."""
    a = math.radians(angle_deg)
    return {"x": r * math.sin(a), "y": -r * math.cos(a)}


# --- harness ---

def test_runtime_is_lua_52(lua):
    assert lua.eval("_VERSION") == "Lua 5.2"


def test_sandbox_removes_io_os_loadfile_dofile(lua):
    for name in ("io", "os", "loadfile", "dofile"):
        assert lua.eval(name) is None


def test_defines_direction_has_16_values(lua):
    d = lua.globals().defines.direction
    assert d.north == 0 and d.northnortheast == 1 and d.northeast == 2
    assert d.east == 4 and d.south == 8 and d.west == 12
    assert d.northwest == 14 and d.northnorthwest == 15
    assert len(list(d.keys())) == 16


def test_require_unknown_module_fails(lua):
    with pytest.raises(LuaError):
        lua.globals().require("scripts.does_not_exist")


# --- direction_to ---

def test_direction_to_cardinals(geom):
    assert geom.direction_to({"x": 0, "y": 0}, {"x": 0, "y": -5}) == 0   # north
    assert geom.direction_to({"x": 0, "y": 0}, {"x": 5, "y": 0}) == 4    # east
    assert geom.direction_to({"x": 0, "y": 0}, {"x": -3, "y": 3}) == 10  # southwest


@pytest.mark.parametrize("target, expected", [
    ({"x": 0, "y": -1}, 0),    # north
    ({"x": 1, "y": -1}, 2),    # northeast
    ({"x": 1, "y": 0}, 4),     # east
    ({"x": 1, "y": 1}, 6),     # southeast
    ({"x": 0, "y": 1}, 8),     # south
    ({"x": -1, "y": 1}, 10),   # southwest
    ({"x": -1, "y": 0}, 12),   # west
    ({"x": -1, "y": -1}, 14),  # northwest
])
def test_direction_to_all_eight(geom, target, expected):
    assert geom.direction_to(O, target) == expected


@pytest.mark.parametrize("octant", range(8))
def test_direction_to_octant_boundaries(geom, octant):
    """Just inside each side of a 22.5° boundary snaps to the nearer direction."""
    center = octant * 45
    expected = octant * 2
    for delta in (-22.4, -10, 0, 10, 22.4):
        assert geom.direction_to(O, at(center + delta)) == expected, (center, delta)


def test_direction_to_uses_relative_vector(geom):
    assert geom.direction_to({"x": 100, "y": 100}, {"x": 103, "y": 100}) == 4
    assert geom.direction_to({"x": -5.5, "y": 2.25}, {"x": -10, "y": -2.25}) == 14


def test_direction_to_zero_vector_is_nil(geom):
    assert geom.direction_to({"x": 1, "y": 2}, {"x": 1, "y": 2}) is None


def test_direction_to_does_not_use_atan(lua, geom):
    lua.execute("math.atan = nil; math.atan2 = nil")
    assert geom.direction_to(O, {"x": 1, "y": -1}) == 2


# --- distance / within ---

def test_distance(geom):
    assert geom.distance({"x": 0, "y": 0}, {"x": 3, "y": 4}) == 5
    assert geom.distance({"x": 1, "y": 1}, {"x": 1, "y": 1}) == 0
    assert geom.distance({"x": -1, "y": 2}, {"x": 2, "y": -2}) == 5


def test_within_is_inclusive(geom):
    assert geom.within({"x": 0, "y": 0}, {"x": 3, "y": 4}, 5) is True
    assert geom.within({"x": 0, "y": 0}, {"x": 3, "y": 4.01}, 5) is False
