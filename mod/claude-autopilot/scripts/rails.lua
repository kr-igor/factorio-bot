-- Rail geometry the placement code needs (pure: no game writes, no honesty dependency; honesty.snap
-- and place.lua call it).
--
-- Directions: 2.1 has 16 (north = 0, northnortheast = 1, northeast = 2 ... east = 4 ... west = 12 ...
-- northnorthwest = 15). Rails and rail signals take the even ones (an odd one is floored to the
-- even one before it, measured 2.1.25). Rolling stock takes all 16 (its orientation). Everything
-- else takes north / east / south / west only.
--
-- Rails stand on a 2-tile grid whose phase depends on the piece and its direction (measured
-- 2.1.25: create_entity at any position snaps to it):
--   straight-rail   north / east / south / west: odd, odd; the four diagonals: even, even
--   curved-rail-a   north, northeast, south, southwest: odd, even; east, southeast, west,
--                   northwest: even, odd
--   curved-rail-b, half-diagonal-rail   odd, odd
-- Rolling stock (locomotive, cargo-wagon, fluid-wagon, artillery-wagon) is not on a grid: it stands
-- on a rail, wherever the position says (the game finds the rail).

local rails = {}

rails.DIRECTIONS = {"north", "northnortheast", "northeast", "eastnortheast", "east",
                    "eastsoutheast", "southeast", "southsoutheast", "south", "southsouthwest",
                    "southwest", "westsouthwest", "west", "westnorthwest", "northwest",
                    "northnorthwest"}

local RAIL_TYPES = {["straight-rail"] = true, ["curved-rail-a"] = true, ["curved-rail-b"] = true,
                    ["half-diagonal-rail"] = true}
local STOCK_TYPES = {locomotive = true, ["cargo-wagon"] = true, ["fluid-wagon"] = true,
                     ["artillery-wagon"] = true}
local SIGNALS = {["rail-signal"] = true, ["rail-chain-signal"] = true}

local function proto_type(name)
  local ok, t = pcall(function() return prototypes.entity[name].type end)
  if ok then return t end
  return nil
end

function rails.is_rail(name)
  return RAIL_TYPES[name] == true or RAIL_TYPES[proto_type(name) or ""] == true
end

function rails.is_stock(name)
  return STOCK_TYPES[name] == true or STOCK_TYPES[proto_type(name) or ""] == true
end

function rails.is_signal(name)
  return SIGNALS[name] == true
end

-- Does the entity take all 16 direction names?
function rails.takes_sixteen(name)
  return rails.is_rail(name) or rails.is_stock(name) or rails.is_signal(name)
end

function rails.direction_value(name)
  for i, n in ipairs(rails.DIRECTIONS) do
    if n == name then return i - 1 end
  end
  return nil
end

function rails.direction_name(value)
  if type(value) ~= "number" then return value end
  return rails.DIRECTIONS[(value % 16) + 1] or value
end

-- The grid phase (x, y: 0 or 1) a rail piece stands on in `direction` (0-15), nil if not a rail.
function rails.phase(name, direction)
  local d = (direction - direction % 2) % 16
  local type_ = RAIL_TYPES[name] and name or proto_type(name)
  if type_ == "straight-rail" then
    if d % 4 == 0 then return 1, 1 end
    return 0, 0
  elseif type_ == "curved-rail-a" then
    if d == 0 or d == 2 or d == 8 or d == 10 then return 1, 0 end
    return 0, 1
  elseif type_ == "curved-rail-b" or type_ == "half-diagonal-rail" then
    return 1, 1
  end
  return nil
end

local function snap_phase(v, phase)
  return phase + 2 * math.floor((v - phase) / 2 + 0.5)
end

-- The position the game puts a rail piece at, asked at `position` facing `direction` (0-15);
-- nil for anything but a rail.
function rails.snap(name, position, direction)
  local px, py = rails.phase(name, direction or 0)
  if px == nil then return nil end
  return {x = snap_phase(position.x, px), y = snap_phase(position.y, py)}
end

-- A box around a rail or rolling stock position for reach and ground planning; the game's own
-- placement check decides whether the piece can stand there.
function rails.box(name, pos)
  local r = rails.is_stock(name) and 3 or 2
  if rails.is_signal(name) then r = 0.5 end
  return {left_top = {x = pos.x - r, y = pos.y - r}, right_bottom = {x = pos.x + r, y = pos.y + r}}
end

return rails
