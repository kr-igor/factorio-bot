"""Lua test harness: loads mod modules into a Lua 5.2 runtime through lupa.

Factorio runs Lua 5.2, and lupa ships a Lua 5.2 build (``lupa.lua52``), so mod
code is tested on the same language version it runs on in the game.

The runtime mirrors the game's sandbox where it matters for tests:
- ``require("scripts.geom")`` resolves relative to the mod root, dots as path
  separators, as Factorio does.
- ``io``, ``os``, ``loadfile`` and ``dofile`` don't exist in Factorio, so they
  are removed here and accidental use fails in tests. C modules can't be loaded.
- ``defines`` is a minimal fake; extend ``FAKE_DEFINES`` as modules need more.

Later fixtures (``lua_mod``, ``rt``) build on ``new_runtime`` / ``require_mod``
and add fakes for ``game``, ``commands``, ``rcon``, ``helpers`` and the world.
"""

from pathlib import Path

import pytest
from lupa import lua52

MOD_ROOT = Path(__file__).resolve().parent.parent / "mod" / "claude-autopilot"

# Factorio 2.0 has 16 directions.
DIRECTIONS = [
    "north", "northnortheast", "northeast", "eastnortheast",
    "east", "eastsoutheast", "southeast", "southsoutheast",
    "south", "southsouthwest", "southwest", "westsouthwest",
    "west", "westnorthwest", "northwest", "northnorthwest",
]

FAKE_DEFINES = """
defines = {
  direction = {},
  shooting = { not_shooting = 0, shooting_enemies = 1, shooting_selected = 2 },
  events = {},
}
"""

SANDBOX = """
local mod_root = ...
package.path = mod_root .. "/?.lua"
package.cpath = ""
-- keep only the Lua-file searchers (preload, package.path); drop C loaders
package.searchers[3] = nil
package.searchers[4] = nil
package.loadlib = nil
io = nil
os = nil
loadfile = nil
dofile = nil
"""


def new_runtime() -> lua52.LuaRuntime:
    """A fresh Lua 5.2 runtime with the Factorio-like sandbox and fake defines."""
    lua = lua52.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(SANDBOX, str(MOD_ROOT))
    lua.execute(FAKE_DEFINES)
    direction = lua.globals().defines.direction
    for value, name in enumerate(DIRECTIONS):
        direction[name] = value
    return lua


def to_lua(lua, value):
    """Convert Python dicts/lists (recursively) into Lua tables."""
    if isinstance(value, (dict, list, tuple)):
        return lua.table_from(value, recursive=True)
    return value


class LuaModule:
    """Wraps a Lua module table so Python dict/list arguments become Lua tables."""

    def __init__(self, lua, table):
        self._lua = lua
        self._table = table

    def __getattr__(self, name):
        member = self._table[name]
        if member is None:
            raise AttributeError(name)
        if callable(member):
            return lambda *args: member(*(to_lua(self._lua, a) for a in args))
        return member


@pytest.fixture
def lua():
    return new_runtime()


@pytest.fixture
def require_mod(lua):
    """``require_mod("scripts.geom")`` → the module, with Python-friendly calls."""
    require = lua.globals().require

    def _require(name):
        return LuaModule(lua, require(name))

    return _require
