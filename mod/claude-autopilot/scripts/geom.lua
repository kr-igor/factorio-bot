-- Pure geometry helpers. No game state; safe to unit-test outside Factorio.
-- Positions are MapPosition tables: {x=, y=} or {x, y}. Factorio's y axis points south.

local geom = {}

-- tan(22.5 degrees): the octant boundary between a cardinal and a diagonal direction.
local TAN_22_5 = math.sqrt(2) - 1

local function xy(p)
  return p.x or p[1], p.y or p[2]
end

function geom.distance(a, b)
  local ax, ay = xy(a)
  local bx, by = xy(b)
  local dx, dy = bx - ax, by - ay
  return math.sqrt(dx * dx + dy * dy)
end

-- True when b is at most r tiles from a (inclusive).
function geom.within(a, b, r)
  local ax, ay = xy(a)
  local bx, by = xy(b)
  local dx, dy = bx - ax, by - ay
  return dx * dx + dy * dy <= r * r
end

-- The nearest of the eight compass directions (defines.direction north, northeast,
-- ..., northwest) pointing from `from` to `to`.
-- Returns nil when the two positions are equal: there is no direction to face.
-- Uses ratio comparisons against tan(22.5 deg) rather than atan, whose name and
-- argument order differ between Lua versions. A vector exactly on a 22.5 deg
-- boundary snaps to the cardinal direction.
function geom.direction_to(from, to)
  local fx, fy = xy(from)
  local tx, ty = xy(to)
  local dx, dy = tx - fx, ty - fy
  if dx == 0 and dy == 0 then
    return nil
  end
  local d = defines.direction
  local ax, ay = math.abs(dx), math.abs(dy)
  if ay <= ax * TAN_22_5 then
    if dx > 0 then return d.east else return d.west end
  elseif ax <= ay * TAN_22_5 then
    if dy < 0 then return d.north else return d.south end
  elseif dy < 0 then
    if dx > 0 then return d.northeast else return d.northwest end
  else
    if dx > 0 then return d.southeast else return d.southwest end
  end
end

return geom
