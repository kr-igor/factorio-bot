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
import math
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
  build_check_type = { script = 0, manual = 1, manual_ghost = 2, script_ghost = 3,
                       blueprint_ghost = 4, ghost_revive = 5 },
  events = {},
  controllers = { ghost = 0, character = 1, god = 2, editor = 4, cutscene = 6, spectator = 5,
                  remote = 7 },
  entity_status = { working = 1, normal = 2, no_power = 5, low_power = 9, no_ingredients = 18,
                    no_minable_resources = 21, missing_science_packs = 25,
                    waiting_for_source_items = 30, full_output = 32,
                    waiting_for_space_in_destination = 38, no_ammo = 57, low_input_fluid = 11, no_fuel = 59 },
  inventory = { character_corpse = 1, character_armor = 3, character_guns = 4,
                character_ammo = 5, turret_ammo = 7, artillery_turret_ammo = 8 },
  flow_precision_index = { five_seconds = 0, one_minute = 1, ten_minutes = 2, one_hour = 3 },
  train_state = { on_the_path = 0, no_schedule = 1, no_path = 2, arrive_signal = 3,
                  wait_signal = 4, arrive_station = 5, wait_station = 6, manual_control_stop = 7,
                  manual_control = 8, destination_full = 9 },
  alert_type = { entity_destroyed = 0, entity_under_attack = 1, not_enough_construction_robots = 2,
                 no_material_for_construction = 3, custom = 4 },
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
FAKE_EVENTS = ["on_tick", "on_gui_click", "on_gui_selection_state_changed",
               "on_gui_checked_state_changed", "on_player_created", "on_player_joined_game",
               "on_player_removed", "on_script_path_request_finished", "on_entity_damaged",
               "on_entity_died", "on_player_died", "on_research_finished", "on_built_entity",
               "script_raised_built", "on_chunk_charted", "on_biter_base_built",
               "on_post_entity_died"]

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
               style = { name = spec.style }, children = {}, valid = true, parent = parent,
               tags = spec.tags or {}, sprite = spec.sprite, tooltip = spec.tooltip,
               value = spec.value, items = spec.items, selected_index = spec.selected_index,
               state = spec.state }
  el.add = function(s)
    assert(type(s) == "table" and s.type, "add needs a spec with a type")
    assert(s.name == nil or rawget(el, s.name) == nil, "duplicate child name " .. tostring(s.name))
    local child = fake.gui_element(s, el)
    if s.name then el[s.name] = child end
    table.insert(el.children, math.min(s.index or (#el.children + 1), #el.children + 1), child)
    return child
  end
  el.get_index_in_parent = function()
    for i, c in ipairs(parent and parent.children or {}) do
      if c == el then return i end
    end
    return 0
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
    speed = 1,
    players = {},
    surfaces = { nauvis = { name = "nauvis", map_gen_settings = {
      seed = 1234567, width = 0, height = 0, starting_area = 1, peaceful_mode = false,
      autoplace_controls = { ["iron-ore"] = { frequency = 1, size = 1, richness = 1 } },
    } } },
  }
  game.connected_players = {}
  game.get_surface = function(i)
    for name, s in pairs(game.surfaces) do
      if name == i or s.index == i then return s end
    end
    return nil
  end
  game.get_player = function(i) return game.players[i] end
  -- a dedicated server unless a test sets game.multiplayer = false; server_save calls are kept
  game.multiplayer, game.saves = true, {}
  game.is_multiplayer = function() return game.multiplayer end
  game.server_save = function(name) game.saves[#game.saves + 1] = name end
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

    def select(self, element, index: int, player_index: int = 1) -> None:
        """The player picks item `index` (1-based) of a drop-down."""
        element.selected_index = index
        self.fire("on_gui_selection_state_changed", element=element, player_index=player_index)

    def check(self, element, state: bool, player_index: int = 1) -> None:
        """The player ticks (True) or clears (False) a checkbox."""
        element.state = state
        self.fire("on_gui_checked_state_changed", element=element, player_index=player_index)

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


# ---------------------------------------------------------------- a fake world for the runner (rt)

# A surface, a character and trees/rocks/resources, with a physics step that does what the
# assumption check found on 2.1.25:
#   * walking_state / mining_state only act on the tick after they were written (they must be
#     re-asserted every tick; the fake keeps the last written value readable);
#   * the character moves 0.15 tiles per tick in the asserted direction (unless frozen);
#   * mining progresses only while `selected` is exactly the entity being mined, in reach;
#     MINING_TICKS ticks per entity; progress carries over while the same entity stays selected;
#   * update_selected_entity(position) picks the FIRST-added entity whose selection box contains
#     the position (so an overlapping neighbour can win); assigning `selected` works unless
#     world.select_mode is "position" (assignment ignored) or "none" (nothing selectable).
FAKE_WORLD = r"""
world = { entities = {}, next_unit = 500, path_requests = {}, next_path_id = 1, frozen = false,
          select_mode = "assign", mining_ticks = 30, player_input = nil, positions = {} }

-- a deep copy (tables reached again, e.g. a force and its technologies, are shared, not looped)
local function copy(t, seen)
  if type(t) ~= "table" then return t end
  seen = seen or {}
  if seen[t] then return seen[t] end
  local o = {}
  seen[t] = o
  for k, v in pairs(t) do o[k] = copy(v, seen) end
  return o
end

local function dist(a, b)
  local dx, dy = (b.x - a.x), (b.y - a.y)
  return math.sqrt(dx * dx + dy * dy)
end

local function in_box(box, p)
  return p.x >= box.left_top.x and p.x <= box.right_bottom.x and
         p.y >= box.left_top.y and p.y <= box.right_bottom.y
end

local PRODUCTS = { tree = { { type = "item", name = "wood", amount = 4 } },
                   ["simple-entity"] = { { type = "item", name = "stone", amount = 20 } } }

local FUEL = { coal = true, wood = true }
local SMELTABLE = { ["iron-ore"] = true, ["copper-ore"] = true, stone = true }
local function fuel(n) return FUEL[n] == true end
local function smeltable(n) return SMELTABLE[n] == true end
local function anything() return true end
-- a gun turret's (and a car's) guns fire bullets: only magazines go into their ammo slot
local BULLETS = { ["firearm-magazine"] = true, ["piercing-rounds-magazine"] = true }
local function bullets(n) return BULLETS[n] == true end
INVENTORY_LAYOUT = {
  -- 2.1.25 (measured): a gun turret has one inventory, turret_ammo, one slot
  ["ammo-turret"] = { names = { "turret_ammo" }, slots = { 1 }, accepts = { bullets } },
  -- a car: fuel 1, car_trunk 80, car_ammo 1, car_trash 0, burnt_result 0
  car = { names = { "fuel", "car_trunk", "car_ammo" }, slots = { 1, 80, 1 },
          accepts = { fuel, anything, bullets } },
  furnace = { names = { "fuel", "crafter_input", "crafter_output", "crafter_modules" },
              slots = { 1, 1, 1, 0 }, accepts = { fuel, smeltable }, overfill = { nil, 20 } },
  ["mining-drill"] = { names = { "fuel", "mining_drill_modules" }, slots = { 1, 0 },
                       accepts = { fuel } },
  container = { names = { "chest" }, slots = { 16 }, accepts = { anything } },
  -- accepts for an assembler: its recipe's ingredients (set per entity in add_entity)
  ["assembling-machine"] = { names = { "crafter_input", "crafter_output", "crafter_modules",
                                       "crafter_trash" }, slots = { 2, 1, 0, 0 } },
}

function world.add_entity(spec)
  local e = { valid = true, name = spec.name, type = spec.type,
              position = { x = spec.x, y = spec.y }, amount = spec.amount,
              direction = spec.direction or 0, force = spec.force or world.force,
              minable = spec.minable ~= false, status = spec.status, surface = spec.surface or world.surface,
              productivity_bonus = spec.productivity_bonus }
  local half = spec.half or 0.9
  e.selection_box = { left_top = { x = spec.x - half, y = spec.y - half },
                      right_bottom = { x = spec.x + half, y = spec.y + half } }
  e.bounding_box = e.selection_box
  if spec.unit_number then e.unit_number = spec.unit_number end
  local products = spec.products or PRODUCTS[spec.type]
                   or { { type = "item", name = spec.name, amount = 1 } }
  local proto = prototypes.entity[spec.name] or {}
  e.prototype = { name = spec.name, type = spec.type,
                  fast_replaceable_group = proto.fast_replaceable_group,
                  crafting_categories = proto.crafting_categories,
                  mineable_properties = { minable = spec.proto_minable ~= false,
                                          products = products } }
  if spec.stack then
    e.stack = { valid_for_read = true, name = spec.stack.name, count = spec.stack.count,
                quality = { name = "normal" } }
  end
  -- inventories: a list of {item = count} maps (index 1 = fuel, 2 = input, 3 = output, ...)
  -- names (get_inventory_name) and slots per type as on 2.1.25; a type listed here gets all its
  -- inventories, empty when spec.inventories doesn't fill them.
  local layout = INVENTORY_LAYOUT[spec.type] or { names = {}, slots = {} }
  e.inventories = {}
  e.inventory_names = {}
  local n_inv = math.max(#(spec.inventories or {}), #layout.names)
  for i = 1, n_inv do
    local inv = world.new_inventory()
    for name, n in pairs((spec.inventories or {})[i] or {}) do inv.items[name] = n end
    inv.slots = layout.slots[i]
    inv.accepts = layout.accepts and layout.accepts[i]
    inv.overfill = layout.overfill and layout.overfill[i]
    e.inventories[i] = inv
    e.inventory_names[i] = layout.names[i]
  end
  e.get_max_inventory_index = function() return #e.inventories end
  e.get_inventory = function(i) return e.inventories[i] end
  e.get_inventory_name = function(i) return e.inventory_names[i] end
  -- LuaEntity.insert: into the first inventory whose `accepts` takes the item (fuel: fuel items;
  -- a furnace's input: smeltables, one slot; a chest: anything), as much
  -- as fits there; 0 when none takes it.
  e.insert = function(s)
    if world.refuse_insert then return 0 end
    for _, inv in ipairs(e.inventories) do
      if inv.accepts and inv.accepts(s.name) then return inv.insert(s) end
    end
    return 0
  end
  e.destroy = function() e.valid = false end
  world.attach_machine(e, spec)
  world.entities[#world.entities + 1] = e
  return e
end

-- capacity: the most items (of all names together) it holds; nil = unlimited.
-- slots: the number of slots (items of a name fill ceil(count / stack_size) of them); nil = 1000.
local function stack_size(name)
  local p = prototypes.item[name]
  return p and p.stack_size or 50
end
local function item_name(item)
  if type(item) == "table" then return item.name end
  return item
end
function world.new_inventory()
  local inv = setmetatable({ items = {}, capacity = nil, slots = nil },
                           { __len = function(t) return t.slots or 1000 end })
  inv.get_item_count = function(name) return inv.items[name] or 0 end
  inv.total = function()
    local n = 0
    for _, c in pairs(inv.items) do n = n + c end
    return n
  end
  inv.count_empty_stacks = function()
    local used = 0
    for name, c in pairs(inv.items) do used = used + math.ceil(c / stack_size(name)) end
    return math.max(0, (inv.slots or 1000) - used)
  end
  -- overfill: extra items a script insert puts over a full slot (2.1.25: a stone furnace's input
  -- slot takes 70 iron ore from entity.insert, stack size 50)
  inv.get_insertable_count = function(item)
    local name = item_name(item)
    local size, c = stack_size(name), inv.items[name] or 0
    if inv.overfill and inv.slots then
      return math.max(0, inv.slots * size + inv.overfill - c)
    end
    return inv.count_empty_stacks() * size + (math.ceil(c / size) * size - c)
  end
  inv.insert = function(s)
    local n = s.count or 1
    if inv.capacity then n = math.max(0, math.min(n, inv.capacity - inv.total())) end
    n = math.min(n, inv.get_insertable_count(s.name))
    if n > 0 then inv.items[s.name] = (inv.items[s.name] or 0) + n end
    return n
  end
  -- a stack view of (part of) the items of a name: at most one stack's worth
  inv.find_item_stack = function(item)
    local name = item_name(item)
    local c = inv.items[name] or 0
    if c <= 0 then return nil end
    return { valid_for_read = true, name = name, count = math.min(c, stack_size(name)),
             quality = { name = "normal" }, _inv = inv }
  end
  inv.remove = function(s)
    local n = math.min(s.count or 1, inv.items[s.name] or 0)
    if n > 0 then
      inv.items[s.name] = inv.items[s.name] - n
      if inv.items[s.name] == 0 then inv.items[s.name] = nil end
    end
    return n
  end
  inv.get_contents = function()
    local out = {}
    for n, c in pairs(inv.items) do out[#out + 1] = { name = n, count = c, quality = "normal" } end
    return out
  end
  -- an empty stack of the main inventory a transfer_stack can fill (nil when none is free)
  inv.find_empty_stack = function(name)
    if inv.count_empty_stacks() < 1 then return nil end
    local es = { valid_for_read = false, _inv = inv }
    es.transfer_stack = function(src)
      if not src.valid_for_read then return false end
      local name, n = src.name, src.count
      src.clear()
      inv.insert({ name = name, count = n })
      return true
    end
    return es
  end
  return inv
end

-- The character's armor / gun / ammo slots: arrays of stacks with the stack calls a click uses.
-- A source given to transfer_stack / swap_stack is a slot stack or a find_item_stack view of the
-- main inventory (one stack's worth of one name).
function world.new_slots(n)
  local slots = setmetatable({}, { __len = function() return n end })
  for i = 1, n do
    local s = { valid_for_read = false, name = nil, count = 0 }
    s.set_stack = function(spec)
      if spec == nil or (spec.count or 1) < 1 then
        s.valid_for_read, s.name, s.count = false, nil, 0
      else
        s.valid_for_read, s.name, s.count = true, spec.name, spec.count or 1
      end
      return true
    end
    s.clear = function() s.set_stack(nil) end
    local function take_from(src)
      local name, count = src.name, src.count
      if src._inv then src._inv.remove({ name = name, count = count }) else src.clear() end
      return name, count
    end
    s.transfer_stack = function(src)
      if not src.valid_for_read then return true end
      if s.valid_for_read and s.name ~= src.name then return false end
      local name, count = take_from(src)
      s.set_stack({ name = name, count = (s.valid_for_read and s.count or 0) + count })
      return true
    end
    s.swap_stack = function(other)
      local oname, ocount = other.name, other.count
      local mname, mcount = s.name, s.count
      if other._inv then
        other._inv.remove({ name = oname, count = ocount })
        if mname then other._inv.insert({ name = mname, count = mcount }) end
      else
        other.set_stack(mname and { name = mname, count = mcount } or nil)
      end
      s.set_stack({ name = oname, count = ocount })
      return true
    end
    slots[i] = s
  end
  return slots
end

-- dirs: defines.direction value (16 directions) -> unit vector
local function dir_vector(d)
  local a = d * (2 * math.pi / 16)
  return math.sin(a), -math.cos(a)
end

-- Hand crafting as on 2.1.25 (probed on the test server): begin_crafting takes the ingredients
-- at once and queues the intermediates it auto-crafts (the force's recipe of the item's name)
-- as prerequisite entries before the main entry, all appended to the queue; a main entry of the
-- same recipe as the queue's last (non-prerequisite) entry is merged into it. The head entry
-- progresses by speed / (energy * 60) per tick up to 1, and the craft completes on the tick
-- after it reached 1; a finished prerequisite craft's product is held
-- for its batch (not in the inventory); a finished main craft goes into the inventory, or the
-- queue holds at progress >= 1 while it doesn't fit. cancel_crafting{index, count} gives back
-- the ingredients of uncrafted crafts and, when a main entry goes, cancels its batch's
-- prerequisite entries too (returning their ingredients, and the held products as items).
local function R(energy, ingredients, product, amount, cats, enabled)
  local ings = {}
  for name, n in pairs(ingredients) do ings[#ings + 1] = { type = "item", name = name, amount = n } end
  table.sort(ings, function(a, b) return a.name < b.name end)
  return { energy = energy, ingredients = ings, enabled = enabled ~= false,
           categories = cats or { "crafting" },
           products = { { type = "item", name = product, amount = amount or 1 } } }
end
world.recipes = {
  ["iron-gear-wheel"] = R(0.5, { ["iron-plate"] = 2 }, "iron-gear-wheel"),
  ["wooden-chest"] = R(0.5, { wood = 2 }, "wooden-chest"),
  ["stone-furnace"] = R(0.5, { stone = 5 }, "stone-furnace"),
  ["burner-mining-drill"] = R(2, { ["iron-gear-wheel"] = 3, ["iron-plate"] = 3,
                                   ["stone-furnace"] = 1 }, "burner-mining-drill"),
  ["copper-cable"] = R(0.5, { ["copper-plate"] = 1 }, "copper-cable", 2),
  ["iron-plate"] = R(3.2, { ["iron-ore"] = 1 }, "iron-plate", 1, { "smelting" }),
  ["electronic-circuit"] = R(0.5, { ["iron-plate"] = 1, ["copper-cable"] = 3 },
                             "electronic-circuit", 1, { "crafting" }, false),
  ["pipe"] = R(0.5, { ["iron-plate"] = 1 }, "pipe"),
  ["assembling-machine-1"] = R(0.5, { ["iron-gear-wheel"] = 5, ["iron-plate"] = 9 },
                               "assembling-machine-1", 1, { "crafting" }, false),
}
for name, r in pairs(world.recipes) do
  r.name = name
  r.prototype = { main_product = r.products[1], hidden_from_player_crafting = false }
end
world.recipes["fast-inserter"] = R(0.5, { ["iron-plate"] = 2 }, "fast-inserter")
world.recipes["fast-inserter"].name = "fast-inserter"
world.recipes["fast-inserter"].prototype = { main_product = world.recipes["fast-inserter"].products[1], hidden_from_player_crafting = false }
world.force = { name = "player", recipes = world.recipes, manual_crafting_speed_modifier = 0 }

-- Rotation as measured on 2.1.25: entity.rotatable is true for an assembler and a furnace, but
-- their rotate returns false (no fluid boxes); inserters, drills, belts turn by 4 (of 16) per step.
-- A chest is not rotatable. Assumed (not measured: no player on the test server): rotate with
-- by_player refuses while the game is paused, like build_from_cursor (configure turns in the
-- command's first tick when a player is attached). world.rotate_calls keeps every call.
local TURNS = { inserter = true, ["mining-drill"] = true, ["transport-belt"] = true,
                boiler = true, ["offshore-pump"] = true }
world.rotate_calls = {}
-- set_recipe / get_recipe on assembling machines as measured on 2.1.25: set_recipe checks nothing
-- (any recipe name, even a smelting one), removes the machine's output and the input items the new
-- recipe doesn't use and returns them as {name, quality, count} (input items it uses stay); its
-- input then takes only the new recipe's ingredients.
function world.attach_machine(e, spec)
  e.rotatable = spec.type ~= "container"
  e.rotate = function(opts)
    opts = opts or {}
    world.rotate_calls[#world.rotate_calls + 1] = { unit = e.unit_number, reverse = opts.reverse,
                                                    by_player = opts.by_player,
                                                    paused = game.tick_paused }
    if opts.by_player ~= nil and game.tick_paused then return false end
    if not TURNS[e.type] then return false end
    e.direction = (e.direction + (opts.reverse and 12 or 4)) % 16
    return true
  end
  if e.type ~= "assembling-machine" then return end
  e.recipe = spec.recipe
  e.get_recipe = function()
    if e.recipe == nil then return nil end
    return world.recipes[e.recipe]
  end
  e.inventories[1].accepts = function(name)
    local r = e.recipe and world.recipes[e.recipe]
    for _, ing in ipairs(r and r.ingredients or {}) do
      if ing.name == name then return true end
    end
    return false
  end
  e.set_recipe = function(name)
    local back, uses = {}, {}
    local r = world.recipes[name]
    for _, ing in ipairs(r and r.ingredients or {}) do uses[ing.name] = true end
    for i = 1, 2 do
      local keep = {}
      for item, n in pairs(e.inventories[i].items) do
        if i == 1 and uses[item] then
          keep[item] = n
        else
          back[#back + 1] = { name = item, quality = "normal", count = n }
        end
      end
      e.inventories[i].items = keep
    end
    e.recipe = name
    return back
  end
end

-- Technologies and the research queue as measured on 2.1.25: a technology can be queued when its
-- prerequisites are researched or queued earlier; research_queue assignment silently drops the
-- others (and researched / trigger technologies) and keeps at most 7; an unknown name is an
-- error; the first entry is current_research.
local function T(name, prereqs, opts)
  opts = opts or {}
  return { name = name, researched = opts.researched or false, enabled = opts.enabled ~= false,
           prereq_names = prereqs,
           prototype = { hidden = opts.hidden or false, research_trigger = opts.trigger,
                         effects = opts.effects or {} },
           research_unit_ingredients = opts.trigger and {} or
             { { type = "item", name = "automation-science-pack", amount = 1 } },
           research_unit_count = opts.count or 10, research_unit_energy = opts.energy or 600 }
end
world.technologies = {}
for _, t in ipairs({
  T("electronics", {}, { trigger = { type = "craft-item", item = { name = "copper-plate" },
                                     count = 10 } }),
  T("steam-power", {}, { trigger = { type = "craft-item", item = { name = "iron-plate" },
                                     count = 50 } }),
  T("automation-science-pack", { "steam-power", "electronics" },
    { trigger = { type = "craft-item", item = { name = "lab" }, count = 1 } }),
  T("automation", { "automation-science-pack" },
    { effects = { { type = "unlock-recipe", recipe = "assembling-machine-1" } } }),
  T("logistics", { "automation-science-pack" }, { count = 20, energy = 900 }),
  T("military", { "automation-science-pack" }),
  T("physical-projectile-damage-1", { "military" }),
  T("fast-inserter", { "automation-science-pack" }),
  T("turrets", { "automation-science-pack" }),
  T("stone-wall", { "automation-science-pack" }),
  T("optics", { "automation-science-pack" }),
  T("secret", {}, { enabled = false }),
}) do
  world.technologies[t.name] = t
  t.force = world.force
end
for _, t in pairs(world.technologies) do
  t.prerequisites = {}
  for _, p in ipairs(t.prereq_names) do t.prerequisites[p] = world.technologies[p] end
end
world.queue = {}
world.research_progress = 0
local function queueable(t, earlier)
  if t.researched or not t.enabled or t.prototype.research_trigger then return false end
  for name, p in pairs(t.prerequisites) do
    if not p.researched and not earlier[name] then return false end
  end
  return true
end
world.force.technologies = world.technologies
setmetatable(world.force, {
  __index = function(t, k)
    if k == "research_queue" then
      local out = {}
      for i, n in ipairs(world.queue) do out[i] = world.technologies[n] end
      return out
    end
    if k == "current_research" then
      return world.queue[1] and world.technologies[world.queue[1]] or nil
    end
    if k == "research_progress" then return world.research_progress end
    return nil
  end,
  __newindex = function(t, k, v)
    if k == "research_queue" then
      world.queue_sets = (world.queue_sets or 0) + 1
      local new, earlier = {}, {}
      for _, x in ipairs(v) do
        local name = type(x) == "table" and x.name or x
        local tech = world.technologies[name]
        if tech == nil then error("Unknown technology name: " .. tostring(name)) end
        if #new < 7 and not earlier[name] and queueable(tech, earlier) then
          new[#new + 1] = name
          earlier[name] = true
        end
      end
      if world.queue_keeps_only then  -- a game that takes less than asked (test knob)
        while #new > world.queue_keeps_only do table.remove(new) end
      end
      world.queue = new
    else
      rawset(t, k, v)
    end
  end,
})

function world.attach_crafting(raw)
  raw.crafting_queue_raw = {}
  raw.crafting_queue_progress = 0
  raw.character_crafting_speed_modifier = 0
  raw.next_batch = 1
  raw.begin_calls = {}
  raw.cancel_calls = {}
  local inv = raw.inventory
  local function craftable_with(avail, recipe, n, depth, plan)
    -- try to reserve ingredients for n crafts; plan collects {recipe, count} prerequisites
    for _, ing in ipairs(recipe.ingredients) do
      local need = ing.amount * n
      local use = math.min(avail[ing.name] or 0, need)
      avail[ing.name] = (avail[ing.name] or 0) - use
      need = need - use
      if need > 0 then
        local sub = world.recipes[ing.name]
        if sub == nil or not sub.enabled or depth > 5 or sub.categories[1] ~= "crafting" then
          return false
        end
        local crafts = math.ceil(need / sub.products[1].amount)
        if not craftable_with(avail, sub, crafts, depth + 1, plan) then return false end
        plan[#plan + 1] = { recipe = sub.name, count = crafts,
                            extra = crafts * sub.products[1].amount - need }
      end
    end
    return true
  end
  local function snapshot()
    local a = {}
    for k, v in pairs(inv.items) do a[k] = v end
    return a
  end
  raw.get_craftable_count = function(name)
    local r = world.recipes[name]
    assert(r, "get_craftable_count: unknown recipe " .. tostring(name))
    if not r.enabled then return 0 end
    local n = 0
    while n < 10000 and craftable_with(snapshot(), r, n + 1, 0, {}) do n = n + 1 end
    return n
  end
  raw.begin_crafting = function(spec)
    assert(type(spec) == "table" and spec.recipe and spec.count, "begin_crafting{recipe, count}")
    raw.begin_calls[#raw.begin_calls + 1] = copy(spec)
    local r = world.recipes[spec.recipe]
    local n = math.min(spec.count, raw.get_craftable_count(spec.recipe))
    if n == 0 then return 0 end
    local plan = {}
    craftable_with(snapshot(), r, n, 0, plan)
    -- take what comes from the inventory: everything the batch consumes minus what it makes
    local consumed, made = {}, {}
    local function add(t, k, v) t[k] = (t[k] or 0) + v end
    for _, ing in ipairs(r.ingredients) do add(consumed, ing.name, ing.amount * n) end
    for _, p in ipairs(plan) do
      local sub = world.recipes[p.recipe]
      for _, ing in ipairs(sub.ingredients) do add(consumed, ing.name, ing.amount * p.count) end
      add(made, p.recipe, p.count * sub.products[1].amount)
    end
    local batch = raw.next_batch
    raw.next_batch = batch + 1
    local q = raw.crafting_queue_raw
    for _, p in ipairs(plan) do
      local sub = world.recipes[p.recipe]
      local per = {}
      for _, ing in ipairs(sub.ingredients) do per[ing.name] = ing.amount end
      q[#q + 1] = { recipe = p.recipe, count = p.count, prerequisite = true, batch = batch,
                    refund = per, held = 0 }
    end
    local direct = {}
    for k, v in pairs(consumed) do
      local net = v - (made[k] or 0)
      if net > 0 then inv.remove({ name = k, count = net }) end
    end
    -- the main entry's own ingredients that came straight from the inventory
    local from_prereq = {}
    for _, p in ipairs(plan) do
      local sub = world.recipes[p.recipe]
      from_prereq[sub.products[1].name] = (from_prereq[sub.products[1].name] or 0) +
        p.count * sub.products[1].amount - p.extra
    end
    for _, ing in ipairs(r.ingredients) do
      local d = ing.amount * n - (from_prereq[ing.name] or 0)
      if d > 0 then direct[ing.name] = d end
    end
    local last = q[#q]
    if #plan == 0 and last and last.recipe == spec.recipe and not last.prerequisite then
      last.count = last.count + n
      for k, v in pairs(direct) do last.direct[k] = (last.direct[k] or 0) + v end
    else
      q[#q + 1] = { recipe = spec.recipe, count = n, prerequisite = false, batch = batch,
                    direct = direct }
    end
    return n
  end
  -- a share of n of an entry's `direct` totals (all of it when n is the whole entry)
  local function share(e, n)
    local out = {}
    for k, v in pairs(e.direct) do
      local give = (n >= e.count) and v or math.floor(v * n / e.count)
      e.direct[k] = v - give
      out[k] = give
    end
    return out
  end
  world.share = share
  raw.cancel_crafting = function(spec)
    assert(type(spec) == "table" and spec.index and spec.count, "cancel_crafting{index, count}")
    raw.cancel_calls[#raw.cancel_calls + 1] = copy(spec)
    local q = raw.crafting_queue_raw
    local e = q[spec.index]
    if e == nil then error("Invalid crafting queue index: " .. spec.index) end
    local n = math.min(spec.count, e.count)
    -- (the game spills what does not fit on the ground; the fake gives it all back)
    local cap = inv.capacity
    inv.capacity = nil
    if e.prerequisite then
      for k, v in pairs(e.refund) do inv.insert({ name = k, count = v * n }) end
    else
      for k, v in pairs(share(e, n)) do if v > 0 then inv.insert({ name = k, count = v }) end end
    end
    e.count = e.count - n
    if spec.index == 1 and n > 0 then raw.crafting_queue_progress = 0 end
    if e.count == 0 then
      table.remove(q, spec.index)
      if not e.prerequisite then
        for i = #q, 1, -1 do
          local p = q[i]
          if p.prerequisite and p.batch == e.batch then
            for k, v in pairs(p.refund) do inv.insert({ name = k, count = v * p.count }) end
            if i == 1 then raw.crafting_queue_progress = 0 end
            table.remove(q, i)
          end
        end
        for item, held in pairs(world.held[e.batch] or {}) do
          if held > 0 then inv.insert({ name = item, count = held }) end
        end
        world.held[e.batch] = nil
      end
    end
    inv.capacity = cap
  end
end
world.held = {}

function world.craft_step(c)
  local q = c.crafting_queue_raw
  local e = q and q[1]
  if e == nil then c.crafting_queue_progress = 0 return end
  local r = world.recipes[e.recipe]
  local speed = 1 + c.character_crafting_speed_modifier + world.force.manual_crafting_speed_modifier
  -- as on 2.1.25: progress reaches 1 on one tick and the product is handed over on the next
  -- (a 0.5 s craft takes 31 ticks)
  if c.crafting_queue_progress < 1 - 1e-9 then
    c.crafting_queue_progress = math.min(1, c.crafting_queue_progress + speed / (r.energy * 60))
    return
  end
  do
    local p = r.products[1]
    if e.prerequisite then
      world.held[e.batch] = world.held[e.batch] or {}
      world.held[e.batch][p.name] = (world.held[e.batch][p.name] or 0) + p.amount
    else
      if c.inventory.insert({ name = p.name, count = p.amount }) < p.amount then return end
      -- this craft uses its share of the entry's direct ingredients, the rest from the batch's
      -- held intermediates
      local used = world.share(e, 1)
      local h = world.held[e.batch] or {}
      for _, ing in ipairs(r.ingredients) do
        local rest = ing.amount - (used[ing.name] or 0)
        if rest > 0 and h[ing.name] then h[ing.name] = math.max(0, h[ing.name] - rest) end
      end
    end
    c.crafting_queue_progress = 0
    e.count = e.count - 1
    if e.count == 0 then
      table.remove(q, 1)
      if not e.prerequisite then  -- leftover intermediates of the batch go to the inventory
        for item, held in pairs(world.held[e.batch] or {}) do
          if held > 0 then c.inventory.insert({ name = item, count = held }) end
        end
        world.held[e.batch] = nil
      end
    end
  end
end

function world.new_character(x, y)
  local raw = { valid = true, name = "character", type = "character", unit_number = 1,
                position = { x = x, y = y }, health = 250, reach_distance = 10,
                resource_reach_distance = 2.7, build_distance = 10, mining_progress = 0,
                cursor_stack = { valid_for_read = false },
                force = world.force, surface = world.surface,
                prototype = { collision_box = { left_top = { x = -0.2, y = -0.2 },
                                                right_bottom = { x = 0.2, y = 0.2 } },
                              collision_mask = { layers = { player = true } } },
                _ws = { walking = false, direction = 0 }, _ms = { mining = false },
                _wfresh = false, _mfresh = false, _sel = nil, _mining_entity = nil,
                writes = { walking = 0, mining = 0 } }
  local inv = world.new_inventory()
  raw.inventory = inv
  raw.get_main_inventory = function() return inv end
  raw.slots = { [defines.inventory.character_armor] = world.new_slots(1),
                [defines.inventory.character_guns] = world.new_slots(3),
                [defines.inventory.character_ammo] = world.new_slots(3) }
  raw.get_inventory = function(id) return raw.slots[id] end
  raw.prototype.crafting_categories = { crafting = true }
  world.attach_crafting(raw)
  raw.get_item_count = function(name) return inv.get_item_count(name) end
  raw.can_reach_entity = function(e) return dist(raw.position, e.position) <= raw.reach_distance end
  raw.update_selected_entity = function(p)
    raw._sel = nil
    if world.select_mode == "none" then return end
    for _, e in ipairs(world.entities) do
      if e.valid and in_box(e.selection_box, p) then raw._sel = e return end
    end
  end
  raw.clear_selected_entity = function() raw._sel = nil end
  local c = setmetatable(raw, {
    __index = function(t, k)
      if k == "walking_state" then return copy(rawget(t, "_ws")) end
      if k == "mining_state" then return copy(rawget(t, "_ms")) end
      if k == "crafting_queue" then
        local q = rawget(t, "crafting_queue_raw")
        if #q == 0 then return nil end
        local out = {}
        for i, e in ipairs(q) do
          out[i] = { index = i, recipe = e.recipe, count = e.count, prerequisite = e.prerequisite }
        end
        return out
      end
      if k == "crafting_queue_size" then return #rawget(t, "crafting_queue_raw") end
      if k == "selected" then
        local s = rawget(t, "_sel")
        if s and s.valid then return s end
        return nil
      end
      return nil
    end,
    __newindex = function(t, k, v)
      if k == "walking_state" then
        assert(type(v) == "table" and v.walking ~= nil and v.direction ~= nil,
               "walking_state needs walking and direction")
        rawset(t, "_ws", copy(v)); rawset(t, "_wfresh", true)
        t.writes.walking = t.writes.walking + 1
      elseif k == "mining_state" then
        assert(type(v) == "table" and v.mining ~= nil, "mining_state needs mining")
        if v.mining then assert(v.position, "mining_state needs a position") end
        rawset(t, "_ms", copy(v)); rawset(t, "_mfresh", true)
        t.writes.mining = t.writes.mining + 1
      elseif k == "selected" then
        if world.select_mode == "assign" and v and v.valid then rawset(t, "_sel", v)
        elseif v == nil then rawset(t, "_sel", nil) end
      else
        rawset(t, k, v)
      end
    end,
  })
  world.character = c
  return c
end

-- One game tick after on_tick: the engine reads the states the mod asserted.
function world.step()
  local c = world.character
  if c == nil or not c.valid then return end
  local ws, ms = rawget(c, "_ws"), rawget(c, "_ms")
  -- world.sticky_states: a stricter world where a written state holds until it is written again
  -- (tests that a command leaves nothing set behind)
  local sticky = world.sticky_states
  if (sticky or rawget(c, "_wfresh")) and ws.walking and not world.frozen then
    local vx, vy = dir_vector(ws.direction)
    c.position = { x = c.position.x + 0.15 * vx, y = c.position.y + 0.15 * vy }
  end
  if (sticky or rawget(c, "_mfresh")) and ms.mining then
    local target = c.selected
    if target and target.valid and c.can_reach_entity(target) and not world.refuse_mining then
      if rawget(c, "_mining_entity") ~= target then
        rawset(c, "_mining_entity", target); c.mining_progress = 0
      end
      c.mining_progress = c.mining_progress + 1 / world.mining_ticks
      if c.mining_progress >= 1 - 1e-9 then
        c.mining_progress = 0
        for _, p in ipairs(target.prototype.mineable_properties.products) do
          c.inventory.insert({ name = p.name, count = p.amount })
        end
        for _, inv in ipairs(target.inventories or {}) do  -- a building's contents
          for name, n in pairs(inv.items) do c.inventory.insert({ name = name, count = n }) end
        end
        if target.type == "resource" then
          target.amount = target.amount - 1
          if target.amount <= 0 then target.valid = false end
        else
          target.valid = false
        end
      end
    end
  end
  world.craft_step(c)
  rawset(c, "_wfresh", false); rawset(c, "_mfresh", false)
  world.positions[#world.positions + 1] = { x = c.position.x, y = c.position.y }
end

world.surface = {
  name = "nauvis", valid = true,
  -- tests set world.free_spot to the spot the game would find; nil: none (or the same spot)
  find_non_colliding_position = function(name, pos, radius, precision)
    return world.free_spot
  end,
  -- world.ungenerated["cx,cy"] = true: a chunk that is not generated
  is_chunk_generated = function(c)
    local cx, cy = c.x or c[1], c.y or c[2]
    return not world.ungenerated[cx .. "," .. cy]
  end,
  request_path = function(params)
    local id = world.next_path_id
    world.next_path_id = id + 1
    world.path_requests[#world.path_requests + 1] = { id = id, params = params }
    return id
  end,
  find_entities_filtered = function(f) return world.find_in(world.surface, f) end,
  count_entities_filtered = function(f)
    local n = #world.find_in(world.surface, f)
    if f.limit and n > f.limit then n = f.limit end
    return n
  end,
  -- Refuses when the snapped collision box would overlap a valid entity's selection box (items on
  -- the ground don't block; an entity of the same fast_replaceable_group at the same position
  -- facing another way is fast-replaceable), or when world.cannot_place is set. Every call is
  -- kept in world.place_checks.
  can_place_entity = function(spec)
    world.place_checks[#world.place_checks + 1] = copy(spec)
    if world.cannot_place then return false end
    if world.cannot_place_at and world.cannot_place_at[spec.position.x .. "," .. spec.position.y] then
      return false
    end
    return world.blocker(spec.name, spec.position, spec.direction or 0) == nil
  end,
  -- world.water["x,y"] (tile left-top corner) = true: a water tile; nothing is built there
  -- create_entity as on 2.1.25: checks nothing; an entity of the same fast_replaceable_group at
  -- the spot makes it return nil unless fast_replace (then the old one goes, and its item goes to
  -- `character` when given). world.create_returns_nil forces nil. Calls kept in world.creates.
  create_entity = function(spec)
    world.creates[#world.creates + 1] = copy(spec)
    if world.create_returns_nil then return nil end
    -- an underground belt: the type asked for; none -> an input (measured 2.1.25)
    local ug_type = spec.type or "input"
    world.next_ug_type = ug_type
    local e = world.build(spec.name, spec.position, spec.direction or 0, spec.fast_replace,
                          spec.character, spec.raise_built and "script_raised_built" or nil)
    world.next_ug_type = nil
    return e
  end,
  find_entity = function(name, position)
    for _, e in ipairs(world.entities) do
      if e.valid and e.name == name and e.position.x == position.x and
         e.position.y == position.y then
        return e
      end
    end
    return nil
  end,
}
world.place_checks = {}

-- The entities of `surface` that match a find_entities_filtered filter (an entity's `surface`
-- field; none: nauvis, world.surface).
function world.find_in(surface, f)
  -- the game raises on an unknown entity name; tests list such names in world.unknown_names
  if type(f.name) == "string" and world.unknown_names and world.unknown_names[f.name] then
    error("Unknown entity name: " .. f.name)
  end
    local out = {}
    -- a query by collision layers (walk.lua's start check): tests set world.start_collides = true
    -- for "something overlaps the box"
    if f.collision_mask ~= nil then
      if world.start_collides then out[1] = { valid = true } end
      -- world.blocked = list of {x1, y1, x2, y2, name?}: ground the character's box collides
      -- with (a name: an entity of that name stands there)
      local a = f.area and (f.area[1] or f.area.left_top)
      local z = f.area and (f.area[2] or f.area.right_bottom)
      for _, bx in ipairs(world.blocked or {}) do
        if a and (a.x or a[1]) < bx[3] and (z.x or z[1]) > bx[1] and (a.y or a[2]) < bx[4]
           and (z.y or z[2]) > bx[2] then
          out[#out + 1] = { valid = true, name = bx[5] or "rock-huge",
                            bounding_box = { left_top = { x = bx[1], y = bx[2] },
                                             right_bottom = { x = bx[3], y = bx[4] } } }
          break
        end
      end
      return out
    end
    local types = nil
    if f.type then
      types = {}
      for _, t in ipairs(type(f.type) == "table" and f.type or { f.type }) do types[t] = true end
    end
    local force_name = nil
    if f.force then force_name = type(f.force) == "table" and f.force.name or f.force end
    for _, e in ipairs(world.entities) do
      local name_ok = f.name == nil or e.name == f.name
      if type(f.name) == "table" then
        name_ok = false
        for _, n in ipairs(f.name) do if n == e.name then name_ok = true end end
      end
      if e.valid and (e.surface or world.surface) == surface and name_ok and (types == nil or types[e.type]) and
         (force_name == nil or (e.force and e.force.name) == force_name) then
        local ok = true
        if f.position and f.radius then ok = dist(e.position, f.position) <= f.radius end
        if f.area then
          local a, b = f.area[1] or f.area.left_top, f.area[2] or f.area.right_bottom
          ok = in_box({ left_top = { x = a.x or a[1], y = a.y or a[2] },
                        right_bottom = { x = b.x or b[1], y = b.y or b[2] } }, e.position)
        end
        if ok then out[#out + 1] = e end
      end
    end
    if surface == world.surface and f.position and f.radius and world.character and world.character.valid and
       (f.name == nil or f.name == "character") and (types == nil or types.character) and
       dist(world.character.position, f.position) <= f.radius then
      out[#out + 1] = world.character
    end
    return out
end

-- Another surface (a planet, a platform's): its own entities; world.add_entity{surface = s}.
-- Tests add it to game.surfaces[name] (and the platform's `surface`).
function world.new_surface(name, index)
  local s = { name = name, valid = true, index = index }
  s.find_entities_filtered = function(f) return world.find_in(s, f) end
  s.count_entities_filtered = function(f)
    local n = #world.find_in(s, f)
    if f.limit and n > f.limit then n = f.limit end
    return n
  end
  s.get_chunks = function() return function() return nil end end
  s.get_pollution = function() return 0 end
  s.find_tiles_filtered = function() return {} end
  s.is_chunk_generated = function() return true end
  -- the placement calls of nauvis, with the new entity on this surface (a test that patched
  -- world.surface.create_entity / can_place_entity is followed, as the lookup is at call time)
  s.can_place_entity = function(spec) return world.surface.can_place_entity(spec) end
  s.create_entity = function(spec)
    local e = world.surface.create_entity(spec)
    if e then e.surface = s end
    return e
  end
  return s
end
-- Tiles, pollution and chunks for the observations at scale: world.tiles["x,y"] = tile name (left
-- top corner; anything else is grass), world.water_tiles = {name = true} (collision layer
-- water_tile), world.pollution["cx,cy"] = pollution of that chunk, world.chunks = list of {x, y}
-- (generated chunks).
world.tiles, world.pollution, world.chunks = {}, {}, {}
world.water_tiles = { water = true, deepwater = true }
world.surface.find_tiles_filtered = function(f)
  if f.collision_mask and f.limit then
    -- world.blocking_tiles = list of {x1, y1, x2, y2, name}: tiles the character collides with
    local a, b = f.area[1] or f.area.left_top, f.area[2] or f.area.right_bottom
    for _, bx in ipairs(world.blocking_tiles or {}) do
      if (a.x or a[1]) < bx[3] and (b.x or b[1]) > bx[1] and (a.y or a[2]) < bx[4]
         and (b.y or b[2]) > bx[2] then
        return { { name = bx[5], position = { x = bx[1], y = bx[2] } } }
      end
    end
    return {}
  end
  local a, b = f.area[1] or f.area.left_top, f.area[2] or f.area.right_bottom
  local x1, y1, x2, y2 = a.x or a[1], a.y or a[2], b.x or b[1], b.y or b[2]
  local out = {}
  local want_water = false
  for _, l in ipairs(type(f.collision_mask) == "table" and f.collision_mask or {}) do
    if l == "water_tile" then want_water = true end
  end
  for key, name in pairs(world.tiles) do
    local x, y = key:match("^(-?%d+),(-?%d+)$")
    x, y = tonumber(x), tonumber(y)
    if x >= x1 and x < x2 and y >= y1 and y < y2 then
      if (want_water and world.water_tiles[name]) or (f.name ~= nil and f.name == name) then
        out[#out + 1] = { name = name, position = { x = x, y = y } }
      end
    end
  end
  return out
end
world.surface.get_pollution = function(p)
  local cx, cy = math.floor(p.x / 32), math.floor(p.y / 32)
  return world.pollution[cx .. "," .. cy] or 0
end
world.surface.get_total_pollution = function()
  local n = 0
  for _, v in pairs(world.pollution) do n = n + v end
  return n
end
world.surface.get_chunks = function()
  local i = 0
  return function()
    i = i + 1
    local c = world.chunks[i]
    if c == nil then return nil end
    return { x = c.x, y = c.y, area = { left_top = { x = c.x * 32, y = c.y * 32 },
                                        right_bottom = { x = c.x * 32 + 32, y = c.y * 32 + 32 } } }
  end
end
rawset(world.force, "get_spawn_position", function() return { x = 0, y = 0 } end)
-- The force's map: every chunk is charted except world.uncharted["cx,cy"] = true;
-- world.chart_calls counts is_chunk_charted calls.
world.uncharted, world.chart_calls = {}, 0
world.ungenerated = {}
rawset(world.force, "is_chunk_charted", function(surface, c)
  world.chart_calls = world.chart_calls + 1
  local cx, cy = c.x or c[1], c.y or c[2]
  return not world.uncharted[cx .. "," .. cy]
end)
rawset(world.force, "is_enemy", function(other)
  return other ~= nil and other.name == "enemy"
end)
world.water = {}
world.spilled = {}
-- surface.spill_item_stack{position, stack, ...}: the items go on the ground (kept in world.spilled)
world.surface.spill_item_stack = function(spec)
  world.spilled[#world.spilled + 1] = copy(spec)
  return {}
end
world.creates = {}
world.built_events = {}

local function box_at(name, pos)
  local cb = prototypes.entity[name].collision_box
  return { left_top = { x = pos.x + cb.left_top.x, y = pos.y + cb.left_top.y },
           right_bottom = { x = pos.x + cb.right_bottom.x, y = pos.y + cb.right_bottom.y } }
end
world.box_at = box_at

local function overlaps(a, b)
  return a.left_top.x < b.right_bottom.x and a.right_bottom.x > b.left_top.x and
         a.left_top.y < b.right_bottom.y and a.right_bottom.y > b.left_top.y
end

-- The entity that blocks building `name` at pos facing dir, "replace" and the entity when it
-- would be fast-replaced, nil when the spot is free.
function world.blocker(name, pos, dir)
  local box = box_at(name, pos)
  local group = prototypes.entity[name].fast_replaceable_group
  local replace = nil
  if world.water[math.floor(pos.x) .. "," .. math.floor(pos.y)] then return "water" end
  -- measured 2.1.25: everything but a belt is refused on the character
  local c = world.character
  if c and c.valid and prototypes.entity[name].type ~= "transport-belt" then
    local cb = c.prototype.collision_box
    local cbox = { left_top = { x = c.position.x + cb.left_top.x, y = c.position.y + cb.left_top.y },
                   right_bottom = { x = c.position.x + cb.right_bottom.x,
                                    y = c.position.y + cb.right_bottom.y } }
    if overlaps(cbox, box) then return c end
  end
  for _, e in ipairs(world.entities) do
    if e.valid and e.type ~= "item-entity" and overlaps(e.selection_box, box) then
      if group and e.prototype.fast_replaceable_group == group and e.position.x == pos.x and
         e.position.y == pos.y and (e.direction ~= dir or e.name ~= name) then
        replace = e
      else
        return e
      end
    end
  end
  if replace then return nil, replace end
  return nil
end

-- Put an entity in the world (create_entity and build_from_cursor).
function world.build(name, pos, dir, fast_replace, character, event)
  local _, old = world.blocker(name, pos, dir)
  if old then
    if not fast_replace then return nil end
    old.valid = false
    if character then character.inventory.insert({ name = old.name, count = 1 }) end
  end
  local proto = prototypes.entity[name]
  local cb = proto.collision_box
  world.next_unit = world.next_unit + 1
  local e = world.add_entity({ name = name, type = proto.type, x = pos.x, y = pos.y,
                               direction = dir, unit_number = world.next_unit,
                               half = cb.right_bottom.x })
  -- underground belts: create_entity's type, or an input (the fake cursor build)
  if proto.type == "underground-belt" then e.belt_to_ground_type = world.next_ug_type or "input" end
  if event then
    world.built_events[#world.built_events + 1] = { event = event, entity = e }
    -- the game raises the build event inside the call (synchronously)
    local handler = fake and fake.events[event]
    if handler then
      handler({ name = event, tick = game.tick, entity = e,
                player_index = event == "on_built_entity" and 1 or nil })
    end
  end
  return e
end

-- The items on the ground whose position is in `box`.
function world.ground_items_in(box)
  local out = {}
  for _, e in ipairs(world.entities) do
    if e.valid and e.type == "item-entity" and in_box(box, e.position) then out[#out + 1] = e end
  end
  return out
end

-- A LuaItemStack for a cursor: transfer_stack moves items from a find_item_stack view.
local function new_cursor()
  local cs = { valid_for_read = false, name = nil, count = 0, quality = nil, transfers = 0 }
  cs.set = function(name, count)
    if count > 0 then
      cs.valid_for_read, cs.name, cs.count, cs.quality = true, name, count, { name = "normal" }
    else
      cs.valid_for_read, cs.name, cs.count, cs.quality = false, nil, 0, nil
    end
  end
  cs.transfer_stack = function(src, amount)
    cs.transfers = cs.transfers + 1
    if cs.valid_for_read and cs.name ~= src.name then return false end
    local n = math.min(amount or src.count, src.count, stack_size(src.name) - cs.count)
    if n <= 0 then return false end
    n = src._inv.remove({ name = src.name, count = n })
    cs.set(src.name, cs.count + n)
    return n == (amount or src.count)
  end
  return cs
end

-- The player's own build API on 2.1.25 (measured on the player's client): can_build_from_cursor
-- and build_from_cursor do the game's placement check but NOT the player's reach (built at box
-- 19.1), and refuse while game.tick_paused is true; a build consumes one item from the cursor, fast-replaces (the old item back to the
-- inventory), and picks up items on the ground under the building. world.map_open: the player's
-- own inventory reads nil (remote view).
function world.attach_player(p, c)
  p.controller_type = defines.controllers.character
  p.cursor_stack = new_cursor()
  p.cursor_ghost = nil
  p.builds = {}
  p.get_main_inventory = function()
    if p.controller_type ~= defines.controllers.character then return nil end
    return c.inventory
  end
  p.clear_cursor = function()
    local cs = p.cursor_stack
    if cs.valid_for_read then
      local n = c.inventory.insert({ name = cs.name, count = cs.count })
      cs.set(cs.name, cs.count - n)
    end
    p.cursor_ghost = nil
    return not cs.valid_for_read
  end
  local function placeable(spec)
    local cs = p.cursor_stack
    -- measured on the player's client: both refuse while the game is paused
    if game.tick_paused then return nil end
    if not cs.valid_for_read then return nil end
    local ip = prototypes.item[cs.name]
    local result = ip and ip.place_result
    if result == nil or world.cannot_place then return nil end
    if world.blocker(result.name, spec.position, spec.direction or 0) ~= nil then return nil end
    return result.name
  end
  p.can_build_from_cursor = function(spec) return placeable(spec) ~= nil end
  p.build_from_cursor = function(spec)
    p.builds[#p.builds + 1] = copy(spec)
    local name = placeable(spec)
    if name == nil then return end
    local e = world.build(name, spec.position, spec.direction or 0, true, c, "on_built_entity")
    if e == nil then return end
    e.last_user = p
    p.cursor_stack.set(p.cursor_stack.name, p.cursor_stack.count - 1)
    for _, g in ipairs(world.ground_items_in(box_at(name, spec.position))) do
      local n = c.inventory.insert({ name = g.stack.name, count = g.stack.count })
      g.stack.count = g.stack.count - n
      if g.stack.count <= 0 then g.valid = false end
    end
  end
end

-- Entity prototypes for snapping, placement and scan's type validation (sizes as on 2.1.25).
local function proto(type_, w, h, lt, rb)
  return { type = type_, tile_width = w, tile_height = h,
           collision_box = { left_top = { x = lt[1], y = lt[2] },
                             right_bottom = { x = rb[1], y = rb[2] } } }
end
prototypes = { entity = {
  ["stone-furnace"] = proto("furnace", 2, 2, { -0.7, -0.7 }, { 0.7, 0.7 }),
  ["burner-mining-drill"] = proto("mining-drill", 2, 2, { -0.7, -0.7 }, { 0.7, 0.7 }),
  ["transport-belt"] = proto("transport-belt", 1, 1, { -0.4, -0.4 }, { 0.4, 0.4 }),
  ["fast-transport-belt"] = proto("transport-belt", 1, 1, { -0.4, -0.4 }, { 0.4, 0.4 }),
  ["wooden-chest"] = proto("container", 1, 1, { -0.35, -0.35 }, { 0.35, 0.35 }),
  ["boiler"] = proto("boiler", 3, 2, { -1.29, -0.79 }, { 1.29, 0.79 }),
  ["offshore-pump"] = proto("offshore-pump", 1, 1, { -0.6, -1.05 }, { 0.6, 0.3 }),
  ["tree-01"] = proto("tree", 1, 1, { -0.4, -0.4 }, { 0.4, 0.4 }),
  ["big-rock"] = proto("simple-entity", 2, 2, { -0.75, -0.75 }, { 0.75, 0.75 }),
  ["iron-ore"] = proto("resource", 1, 1, { -0.1, -0.1 }, { 0.1, 0.1 }),
  ["tree-07-stump"] = proto("corpse", 1, 1, { 0, 0 }, { 0, 0 }),
  ["item-on-ground"] = proto("item-entity", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 }),
  ["character"] = proto("character", 1, 1, { -0.2, -0.2 }, { 0.2, 0.2 }),
  ["pipe"] = proto("pipe", 1, 1, { -0.29, -0.29 }, { 0.29, 0.29 }),
  ["underground-belt"] = proto("underground-belt", 1, 1, { -0.4, -0.4 }, { 0.4, 0.4 }),
  ["stone-wall"] = proto("wall", 1, 1, { -0.29, -0.29 }, { 0.29, 0.29 }),
  ["small-electric-pole"] = proto("electric-pole", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 }),
  ["medium-electric-pole"] = proto("electric-pole", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 }),
}, item = {} }
prototypes.entity["pipe-to-ground"] = proto("pipe-to-ground", 1, 1, { -0.29, -0.29 }, { 0.29, 0.2 })
prototypes.entity["pipe-to-ground"].name = "pipe-to-ground"
-- as on 2.1.25: a normal connection (the direction it faces) and an underground one behind it
prototypes.entity["pipe-to-ground"].fluidbox_prototypes = { { pipe_connections = {
  { connection_type = "normal", direction = 0 },
  { connection_type = "underground", direction = 8, max_underground_distance = 10 } } } }
prototypes.entity["pipe"].fluidbox_prototypes = { { pipe_connections = {} } }
prototypes.entity["underground-belt"].max_underground_distance = 5  -- as on 2.1.25
-- LuaEntityPrototype.get_max_wire_distance(quality?) as on 2.1.25
for name, d in pairs({ ["small-electric-pole"] = 7.5, ["medium-electric-pole"] = 9 }) do
  prototypes.entity[name].get_max_wire_distance = function() return d end
end
for name, p in pairs(prototypes.entity) do p.name = name end
prototypes.entity["assembling-machine-1"] = proto("assembling-machine", 3, 3, { -1.2, -1.2 },
                                                 { 1.2, 1.2 })
prototypes.entity["assembling-machine-1"].crafting_categories = { crafting = true,
                                                                  ["advanced-crafting"] = true }
prototypes.entity["burner-inserter"] = proto("inserter", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 })
prototypes.entity["assembling-machine-1"].name = "assembling-machine-1"
prototypes.entity["burner-inserter"].name = "burner-inserter"
-- upgrades (fast replace by a better building of the same group, as on 2.1.25)
prototypes.entity["assembling-machine-2"] = proto("assembling-machine", 3, 3, { -1.2, -1.2 },
                                                 { 1.2, 1.2 })
prototypes.entity["assembling-machine-2"].name = "assembling-machine-2"
prototypes.entity["assembling-machine-2"].crafting_categories =
  prototypes.entity["assembling-machine-1"].crafting_categories
prototypes.entity["inserter"] = proto("inserter", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 })
prototypes.entity["inserter"].name = "inserter"
prototypes.entity["fast-inserter"] = proto("inserter", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 })
prototypes.entity["fast-inserter"].name = "fast-inserter"
for n, g in pairs({ ["fast-inserter"] = "inserter", ["assembling-machine-1"] = "assembling-machine",
                    ["assembling-machine-2"] = "assembling-machine",
                    ["burner-inserter"] = "inserter", inserter = "inserter" }) do
  prototypes.entity[n].fast_replaceable_group = g
  prototypes.item[n] = { name = n, stack_size = 50, place_result = prototypes.entity[n] }
  prototypes.entity[n].items_to_place_this = { { name = n, count = 1 } }
end
prototypes.entity["transport-belt"].fast_replaceable_group = "transport-belt"
prototypes.entity["fast-transport-belt"].fast_replaceable_group = "transport-belt"
for _, n in ipairs({ "stone-furnace", "burner-mining-drill", "transport-belt", "wooden-chest",
                     "boiler", "offshore-pump", "fast-transport-belt", "pipe", "stone-wall",
                     "small-electric-pole", "medium-electric-pole", "pipe-to-ground",
                     "underground-belt" }) do
  local ep = prototypes.entity[n]
  prototypes.item[n] = { name = n, stack_size = (n:find("belt") and 100) or 50, place_result = ep }
  ep.items_to_place_this = { { name = n, count = 1 } }
end
for name, size in pairs({ ["iron-plate"] = 100, ["iron-ore"] = 50, coal = 50, wood = 100,
                          stone = 50, ["iron-gear-wheel"] = 100, blueprint = 1,
                          ["copper-plate"] = 100, ["copper-cable"] = 200, ["electronic-circuit"] = 200,
                          pipe = 100, ["stone-wall"] = 100, ["small-electric-pole"] = 50,
                          ["medium-electric-pole"] = 50, ["pipe-to-ground"] = 50,
                          ["firearm-magazine"] = 100, rocket = 100 }) do
  local it = prototypes.item[name] or { name = name }
  it.stack_size = size
  prototypes.item[name] = it
end
-- armor, guns and ammunition (types and categories as on 2.1.25)
for name, spec in pairs({
  ["heavy-armor"] = { type = "armor", stack_size = 1 },
  ["light-armor"] = { type = "armor", stack_size = 1 },
  pistol = { type = "gun", stack_size = 5, attack_parameters = { ammo_categories = { "bullet" } } },
  ["submachine-gun"] = { type = "gun", stack_size = 5,
                         attack_parameters = { ammo_categories = { "bullet" } } },
  shotgun = { type = "gun", stack_size = 5,
              attack_parameters = { ammo_categories = { "shotgun-shell" } } },
  ["piercing-rounds-magazine"] = { type = "ammo", stack_size = 200,
                                   ammo_category = { name = "bullet" } },
  ["shotgun-shell"] = { type = "ammo", stack_size = 200,
                        ammo_category = { name = "shotgun-shell" } } }) do
  spec.name = name
  prototypes.item[name] = spec
end
prototypes.item["firearm-magazine"].type = "ammo"
prototypes.item["firearm-magazine"].ammo_category = { name = "bullet" }
prototypes.item.coal.fuel_value = 4000000
prototypes.item.coal.fuel_categories = { "chemical" }
prototypes.fluid = { water = { name = "water" } }
prototypes.entity["stone-furnace"].crafting_categories = { smelting = true }
prototypes.entity["stone-furnace"].get_crafting_speed = function() return 1 end
prototypes.entity["character"].crafting_categories = { crafting = true }
-- recipe prototypes from the force's recipes (2.1.25 fields: energy, categories, ingredients,
-- products, hidden, hidden_from_player_crafting)
prototypes.recipe = {}
for name, r in pairs(world.recipes) do
  prototypes.recipe[name] = { name = name, energy = r.energy, categories = r.categories,
                              ingredients = r.ingredients, products = r.products, hidden = false,
                              hidden_from_player_crafting = false }
end
-- prototypes.get_entity_filtered{{filter = "crafting-category", crafting_category}} only; as on
-- 2.1.25 the character is not among them (measured: iron-gear-wheel -> assembling machines 1-3)
prototypes.get_entity_filtered = function(filters)
  local out = {}
  for name, p in pairs(prototypes.entity) do
    for _, f in ipairs(filters) do
      if f.filter == "crafting-category" and p.type ~= "character" and
         p.crafting_categories and p.crafting_categories[f.crafting_category] then
        out[name] = p
      end
    end
  end
  return out
end
-- Production statistics as measured on 2.1.25: get_flow_count is items per minute averaged over
-- the window (count = true: the number in the window); world.flows[name] = {input, output} =
-- counts within every window here, world.totals[name] = {input, output}.
world.flows, world.totals, world.stats_surfaces = {}, {}, {}
local WINDOW_MIN = { [0] = 5 / 60, [1] = 1, [2] = 10, [3] = 60 }
local function stats(kind)
  return function(surface)
    world.stats_surfaces[#world.stats_surfaces + 1] = kind .. ":" .. surface.name
    return {
      get_flow_count = function(spec)
        local f = world.flows[spec.name] or {}
        local n = f[spec.category] or 0
        if spec.count then return n end
        return n / WINDOW_MIN[spec.precision_index]
      end,
      get_input_count = function(name) return (world.totals[name] or {}).input or 0 end,
      get_output_count = function(name) return (world.totals[name] or {}).output or 0 end,
    }
  end
end
rawset(world.force, "get_item_production_statistics", stats("item"))
rawset(world.force, "get_fluid_production_statistics", stats("fluid"))
"""


class RT:
    """The mod with a running run, player 1 attached to a fake character at (0, 0)."""

    def __init__(self, *, devtools: bool = False, attach: bool = True,
                 pause_while_thinking: bool | None = None):
        """pause_while_thinking: ap_start's run option (None: left out, as the mod's default)."""
        self.pause_while_thinking = pause_while_thinking
        lua = new_runtime()
        mods = None
        if devtools:
            mods = {"base": "2.1.25", "claude-autopilot": "0.1.0", "autopilot-devtools": "0.1.0"}
        self.m = LuaMod(lua, active_mods=mods)
        self.lua = lua
        lua.execute(FAKE_WORLD)
        g = lua.globals()
        self.world = g.world
        self.game = self.m.game
        self.game.surfaces.nauvis = self.world.surface
        self.game.get_entity_by_unit_number = lua.eval("""function(n)
          for _, e in ipairs(world.entities) do
            if e.valid and e.unit_number == n then return e end
          end
          return nil
        end""")
        self.character = self.world.new_character(0, 0)
        self.player = self.m.player(1)
        self.run_mod = self.m.run
        self.runner = g.require("scripts.runner")
        if attach:
            self.player.character = self.character
            self.player.position = self.character.position
            self.run_id = self._start(1)

    def _start(self, player_index):
        self.run_mod.request(player_index, "chop a tree")
        rid = self.m.invoke("ap_poll", "{}")["run_id"]
        args = {"run_id": rid}
        if self.pause_while_thinking is not None:
            args["pause_while_thinking"] = self.pause_while_thinking
        assert self.m.invoke("ap_start", json.dumps(args))["ok"] is True
        return rid

    # -- protocol --

    def invoke(self, name, args=None):
        return self.m.invoke(name, json.dumps(args if args is not None else {}))

    def act(self, command_id, kind, args):
        return self.invoke("ap_act", {"command_id": command_id, "kind": kind, "args": args})

    def status(self, command_id):
        return self.invoke("ap_status", {"command_id": command_id})

    def poll(self):
        return self.invoke("ap_poll")

    # -- time --

    def run_ticks(self, n):
        """Advance up to n ticks; stops early when the game is paused (no tick happens)."""
        done = 0
        for _ in range(n):
            if self.game.tick_paused:
                break
            self.game.tick += 1
            if self.world.player_input is not None:  # the player's own keys, before the mod
                self.character.walking_state = self.world.player_input
            self.m.fire("on_tick")
            self.world.step()
            done += 1
        return done

    # -- world --

    def path_found(self, points, request=-1):
        reqs = self.world.path_requests
        req = reqs[len(reqs) if request == -1 else request]
        path = [{"position": {"x": x, "y": y}, "needs_destroy_to_reach": False}
                for x, y in points]
        self.m.fire("on_script_path_request_finished", id=req.id, path=path,
                    try_again_later=False)

    def path_failed(self, try_again_later=False):
        reqs = self.world.path_requests
        self.m.fire("on_script_path_request_finished", id=reqs[len(reqs)].id,
                    try_again_later=try_again_later)

    def path_requests(self):
        reqs = self.world.path_requests
        return [reqs[i] for i in range(1, len(reqs) + 1)]

    def player_input_overwrites_walking_each_tick(self, direction="north"):
        d = self.lua.globals().defines.direction[direction]
        self.world.player_input = to_lua(self.lua, {"walking": True, "direction": d})

    def positions(self):
        p = self.world.positions
        return [(p[i].x, p[i].y) for i in range(1, len(p) + 1)]

    def character_moved_every_tick(self, step=0.15):
        pts = [(0.0, 0.0)] + self.positions()
        return len(pts) > 1 and all(
            abs(math.hypot(b[0] - a[0], b[1] - a[1]) - step) < 1e-6
            for a, b in zip(pts, pts[1:]))

    def freeze_character(self):
        self.world.frozen = True

    def add_tree(self, x, y, name="tree-01", half=0.9):
        return self.world.add_entity(to_lua(self.lua, {"name": name, "type": "tree", "x": x,
                                                       "y": y, "half": half}))

    def add_entity(self, **spec):
        return self.world.add_entity(to_lua(self.lua, spec))

    def wood(self):
        return self.character.inventory.get_item_count("wood")

    def kill_character(self):
        self.character.valid = False
        self.m.fire("on_player_died", player_index=1)

    def damage_character(self):
        self.m.fire("on_entity_damaged", entity=self.character, final_damage_amount=10)


@pytest.fixture
def rt():
    return RT()
