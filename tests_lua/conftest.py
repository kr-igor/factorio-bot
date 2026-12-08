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
               "on_player_removed", "on_script_path_request_finished", "on_entity_damaged",
               "on_entity_died", "on_player_died"]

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

local function copy(t)
  if type(t) ~= "table" then return t end
  local o = {}
  for k, v in pairs(t) do o[k] = copy(v) end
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

function world.add_entity(spec)
  local e = { valid = true, name = spec.name, type = spec.type,
              position = { x = spec.x, y = spec.y }, amount = spec.amount }
  local half = spec.half or 0.9
  e.selection_box = { left_top = { x = spec.x - half, y = spec.y - half },
                      right_bottom = { x = spec.x + half, y = spec.y + half } }
  if spec.unit_number then e.unit_number = spec.unit_number end
  local products = PRODUCTS[spec.type] or { { type = "item", name = spec.name, amount = 1 } }
  e.prototype = { mineable_properties = { minable = true, products = products } }
  e.destroy = function() e.valid = false end
  world.entities[#world.entities + 1] = e
  return e
end

-- capacity: the most items (of all names together) it holds; nil = unlimited.
local function new_inventory()
  local inv = { items = {}, capacity = nil }
  inv.get_item_count = function(name) return inv.items[name] or 0 end
  inv.total = function()
    local n = 0
    for _, c in pairs(inv.items) do n = n + c end
    return n
  end
  inv.insert = function(s)
    local n = s.count or 1
    if inv.capacity then n = math.max(0, math.min(n, inv.capacity - inv.total())) end
    if n > 0 then inv.items[s.name] = (inv.items[s.name] or 0) + n end
    return n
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
  return inv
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
  ["assembling-machine-1"] = R(0.5, { ["iron-gear-wheel"] = 5, ["iron-plate"] = 9 },
                               "assembling-machine-1", 1, { "crafting" }, false),
}
for name, r in pairs(world.recipes) do
  r.name = name
  r.prototype = { main_product = r.products[1], hidden_from_player_crafting = false }
end
world.force = { name = "player", recipes = world.recipes, manual_crafting_speed_modifier = 0 }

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
  local inv = new_inventory()
  raw.inventory = inv
  raw.get_main_inventory = function() return inv end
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
  if rawget(c, "_wfresh") and ws.walking and not world.frozen then
    local vx, vy = dir_vector(ws.direction)
    c.position = { x = c.position.x + 0.15 * vx, y = c.position.y + 0.15 * vy }
  end
  if rawget(c, "_mfresh") and ms.mining then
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
  request_path = function(params)
    local id = world.next_path_id
    world.next_path_id = id + 1
    world.path_requests[#world.path_requests + 1] = { id = id, params = params }
    return id
  end,
  find_entities_filtered = function(f)
    local out = {}
    local types = nil
    if f.type then
      types = {}
      for _, t in ipairs(type(f.type) == "table" and f.type or { f.type }) do types[t] = true end
    end
    for _, e in ipairs(world.entities) do
      if e.valid and (f.name == nil or e.name == f.name) and (types == nil or types[e.type]) then
        local ok = true
        if f.position and f.radius then ok = dist(e.position, f.position) <= f.radius end
        if f.area then ok = in_box({ left_top = { x = f.area[1][1], y = f.area[1][2] },
                                     right_bottom = { x = f.area[2][1], y = f.area[2][2] } },
                                   e.position) end
        if ok then out[#out + 1] = e end
      end
    end
    if f.position and f.radius and world.character and world.character.valid and
       (f.name == nil or f.name == "character") and (types == nil or types.character) and
       dist(world.character.position, f.position) <= f.radius then
      out[#out + 1] = world.character
    end
    return out
  end,
  -- Refuses when the snapped collision box would overlap a valid entity's selection box, or when
  -- world.cannot_place is set. Every call is kept in world.place_checks.
  can_place_entity = function(spec)
    world.place_checks[#world.place_checks + 1] = copy(spec)
    if world.cannot_place then return false end
    local proto = prototypes.entity[spec.name]
    local cb = proto.collision_box
    local lt = { x = spec.position.x + cb.left_top.x, y = spec.position.y + cb.left_top.y }
    local rb = { x = spec.position.x + cb.right_bottom.x, y = spec.position.y + cb.right_bottom.y }
    for _, e in ipairs(world.entities) do
      local b = e.selection_box
      if e.valid and b.left_top.x < rb.x and b.right_bottom.x > lt.x and
         b.left_top.y < rb.y and b.right_bottom.y > lt.y then
        return false
      end
    end
    return true
  end,
}
world.place_checks = {}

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
  ["wooden-chest"] = proto("container", 1, 1, { -0.35, -0.35 }, { 0.35, 0.35 }),
  ["boiler"] = proto("boiler", 3, 2, { -1.29, -0.79 }, { 1.29, 0.79 }),
  ["offshore-pump"] = proto("offshore-pump", 1, 1, { -0.6, -1.05 }, { 0.6, 0.3 }),
  ["tree-01"] = proto("tree", 1, 1, { -0.4, -0.4 }, { 0.4, 0.4 }),
  ["big-rock"] = proto("simple-entity", 2, 2, { -0.75, -0.75 }, { 0.75, 0.75 }),
  ["iron-ore"] = proto("resource", 1, 1, { -0.1, -0.1 }, { 0.1, 0.1 }),
  ["tree-07-stump"] = proto("corpse", 1, 1, { 0, 0 }, { 0, 0 }),
  ["item-on-ground"] = proto("item-entity", 1, 1, { -0.15, -0.15 }, { 0.15, 0.15 }),
  ["character"] = proto("character", 1, 1, { -0.2, -0.2 }, { 0.2, 0.2 }),
} }
"""


class RT:
    """The mod with a running run, player 1 attached to a fake character at (0, 0)."""

    def __init__(self, *, devtools: bool = False, attach: bool = True):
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
        assert self.m.invoke("ap_start", json.dumps({"run_id": rid}))["ok"] is True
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
