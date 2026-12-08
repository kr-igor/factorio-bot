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

import json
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


# ---------------------------------------------------------------- the whole mod (control.lua)

# Event ids control.lua may subscribe to. Strings keep failures readable; a name missing here makes
# control.lua index a nil id, which the fake script.on_event rejects.
FAKE_EVENTS = ["on_tick", "on_gui_click", "on_player_created", "on_player_joined_game",
               "on_player_removed"]

FAKE_GAME_API = r"""
fake = { commands = {}, events = {}, rcon_out = {}, logs = {}, interfaces = {} }

script = {
  active_mods = { base = "2.1.25", ["space-age"] = "2.1.25", quality = "2.1.25",
                  ["elevated-rails"] = "2.1.25", recycler = "2.1.25",
                  ["claude-autopilot"] = "0.1.0" },
  on_init = function(f) fake.on_init = f end,
  on_load = function(f) fake.on_load = f end,
  on_configuration_changed = function(f) fake.on_configuration_changed = f end,
  on_event = function(id, f)
    local ids = type(id) == "table" and id or { id }
    for _, i in ipairs(ids) do
      assert(i ~= nil, "on_event with a nil event id")
      fake.events[i] = f
    end
  end,
}

commands = {
  add_command = function(name, help, f)
    assert(fake.commands[name] == nil, "command registered twice: " .. name)
    fake.commands[name] = f
  end,
}

rcon = { print = function(s) fake.rcon_out[#fake.rcon_out + 1] = s end }

remote = {
  add_interface = function(name, fns)
    assert(fake.interfaces[name] == nil, "interface added twice: " .. name)
    fake.interfaces[name] = fns
  end,
}

log = function(s) fake.logs[#fake.logs + 1] = tostring(s) end

storage = {}

-- A LuaGuiElement stand-in: children are reachable by name (element.child_name), as in Factorio.
function fake.gui_element(spec, parent)
  local el = { type = spec.type, name = spec.name, caption = spec.caption, text = spec.text or "",
               visible = spec.visible ~= false, enabled = spec.enabled ~= false,
               read_only = spec.read_only or false, direction = spec.direction,
               style = {}, children = {}, valid = true, parent = parent }
  el.add = function(s)
    assert(type(s) == "table" and s.type, "add needs a spec with a type")
    assert(s.name == nil or rawget(el, s.name) == nil, "duplicate child name " .. tostring(s.name))
    local child = fake.gui_element(s, el)
    if s.name then el[s.name] = child end
    el.children[#el.children + 1] = child
    return child
  end
  el.destroy = function()
    el.valid = false
    if parent then
      if el.name then parent[el.name] = nil end
      for i, c in ipairs(parent.children) do
        if c == el then table.remove(parent.children, i) break end
      end
    end
  end
  el.clear = function()
    while #el.children > 0 do el.children[1].destroy() end
  end
  return el
end

function fake.new_player(index, name)
  local p = { index = index, name = name or ("player" .. index), valid = true, connected = true,
              printed = {} }
  p.gui = { top = fake.gui_element({ type = "flow", name = "top" }),
            left = fake.gui_element({ type = "flow", name = "left" }),
            center = fake.gui_element({ type = "flow", name = "center" }),
            screen = fake.gui_element({ type = "empty-widget", name = "screen" }) }
  p.print = function(msg, settings) p.printed[#p.printed + 1] = tostring(msg) end
  game.players[index] = p
  return p
end

function fake.new_game()
  game = {
    tick = 1000,
    tick_paused = false,
    players = {},
    surfaces = { nauvis = { name = "nauvis", map_gen_settings = {
      seed = 1234567, width = 0, height = 0, starting_area = 1, peaceful_mode = false,
      autoplace_controls = { ["iron-ore"] = { frequency = 1, size = 1, richness = 1 } },
    } } },
  }
  game.get_player = function(i) return game.players[i] end
  return game
end
"""


class LuaMod:
    """The whole mod loaded through control.lua, against fake game globals.

    ``game`` does not exist while control.lua loads (as in Factorio); it is created afterwards,
    with player 1 already present, and then on_init runs.
    """

    def __init__(self, lua, *, active_mods: dict | None = None, players=(1,)):
        self.lua = lua
        g = lua.globals()
        for name in FAKE_EVENTS:
            g.defines.events[name] = name
        lua.execute("defines.print_skip = { never = 0, if_redundant = 1, if_visible = 2 }")
        g.helpers = lua.table_from({"table_to_json": self._table_to_json,
                                    "json_to_table": self._json_to_table})
        lua.execute(FAKE_GAME_API)
        self.fake = g.fake
        if active_mods is not None:
            g.script.active_mods = to_lua(lua, active_mods)
        g.require("control")
        self.game = self.fake.new_game()
        for i in players:
            self.fake.new_player(i)
        self.fake.on_init()
        self.run = LuaModule(lua, g.require("scripts.run"))

    # -- JSON as Factorio's helpers do it (nil from json_to_table when invalid) --

    def to_py(self, v):
        if lupa_typeof(self.lua, v) == "table":
            keys = list(v.keys())
            if keys and all(isinstance(k, int) for k in keys) and \
                    sorted(keys) == list(range(1, len(keys) + 1)):
                return [self.to_py(v[k]) for k in range(1, len(keys) + 1)]
            return {str(k): self.to_py(v[k]) for k in keys}
        if isinstance(v, float) and v.is_integer():
            return int(v)
        return v

    def _table_to_json(self, t):
        return json.dumps(self.to_py(t), separators=(",", ":"))

    def _json_to_table(self, s):
        try:
            value = json.loads(s)
        except (ValueError, TypeError):
            return None
        return to_lua(self.lua, value)

    # -- driving it --

    def invoke(self, name: str, parameter: str | None, player_index: int | None = None) -> dict:
        """Run a command as Factorio would (RCON when player_index is None, else typed in chat);
        return the one JSON line it printed to RCON or to that player."""
        player = self.game.players[player_index] if player_index is not None else None
        n_rcon = len(self.fake.rcon_out)
        n_player = len(player.printed) if player is not None else 0
        handler = self.fake.commands[name]
        assert handler is not None, f"command {name} not registered"
        handler(to_lua(self.lua, {"name": name, "parameter": parameter,
                                  "player_index": player_index, "tick": self.game.tick}))
        out = [self.fake.rcon_out[i] for i in range(n_rcon + 1, len(self.fake.rcon_out) + 1)]
        if player is not None:
            out += [player.printed[i] for i in range(n_player + 1, len(player.printed) + 1)]
        assert len(out) == 1, f"{name} printed {out!r}"
        assert "\n" not in out[0]
        return json.loads(out[0])

    def fire(self, event: str, **fields) -> None:
        handler = self.fake.events[event]
        assert handler is not None, f"no handler for {event}"
        fields.setdefault("tick", self.game.tick)
        fields.setdefault("name", event)
        handler(to_lua(self.lua, fields))

    def press(self, input_name: str, player_index: int = 1) -> None:
        """The player presses a key whose linked custom input is input_name."""
        self.fire(input_name, player_index=player_index, input_name=input_name)

    def click(self, element, player_index: int = 1) -> None:
        self.fire("on_gui_click", element=element, player_index=player_index)

    def player(self, index: int = 1):
        return self.game.players[index]

    def printed(self, index: int = 1) -> list[str]:
        p = self.game.players[index]
        return [p.printed[i] for i in range(1, len(p.printed) + 1)]

    def logs(self) -> list[str]:
        return [self.fake.logs[i] for i in range(1, len(self.fake.logs) + 1)]


def lupa_typeof(lua, v) -> str | None:
    return lua52.lua_type(v)


@pytest.fixture
def lua_mod(lua):
    return LuaMod(lua)
