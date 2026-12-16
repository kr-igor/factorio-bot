-- Belt lines as facts (reads only; honesty.lua's audit list, item 12): the shared belt reading of
-- the belt_line tool (ap_belt_line) and the belt_contaminated alert (contamination.lua).
--
-- Lanes: a belt's transport lines 1 / 2 are its left / right lane looking along the way it runs
-- (an underground belt or a splitter has more lines: line i is lane ((i - 1) % 2) + 1). A belt
-- feeding the side of a straight belt (a side-load) puts everything on the lane nearest to it;
-- a belt feeding the end of another, or a curve, keeps its lanes. An inserter drops on the lane
-- its drop position lies in (the far one, for a plain inserter beside the belt).
--
-- A "line" here is the belts connected through belt_neighbours, undergrounds (an entrance to its
-- exit) and splitters; it does NOT cross a side-load in either direction (the belt that joins is
-- an entry of the line, the belt a line joins is an exit of it).

local belts = {}

belts.TYPES = {["transport-belt"] = true, ["underground-belt"] = true, ["splitter"] = true,
               ["lane-splitter"] = true}

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
function belts.pos_of(p) return {x = r2(p.x), y = r2(p.y)} end

function belts.valid(e)
  return e and e.valid and belts.TYPES[e.type] and e.unit_number ~= nil or false
end

-- The direction's unit vector (x east, y south) and its left-hand vector.
local function dir_vec(d)
  local D = defines.direction
  if d == D.north then return 0, -1 end
  if d == D.east then return 1, 0 end
  if d == D.south then return 0, 1 end
  if d == D.west then return -1, 0 end
  return 0, 0
end
function belts.front(e)
  local dx, dy = dir_vec(e.direction)
  return {x = e.position.x + dx, y = e.position.y + dy}
end
local function left_vec(d)
  local dx, dy = dir_vec(d)
  return dy, -dx   -- north (0,-1) -> (-1, 0): west is the left of a northbound belt
end

-- "left" | "right": the lane of belt `b` that point `p` lies in.
function belts.lane_at(b, p)
  local lx, ly = left_vec(b.direction)
  local dot = (p.x - b.position.x) * lx + (p.y - b.position.y) * ly
  return dot > 0 and "left" or "right"
end

-- The items on a belt: {left = {item = n}, right = {item = n}}, and the totals per lane.
function belts.lane_items(e)
  local out = {left = {}, right = {}}
  local n = try(function() return e.get_max_transport_line_index() end) or 0
  for i = 1, n do
    local lane = ((i - 1) % 2 == 0) and "left" or "right"
    local line = try(function() return e.get_transport_line(i) end)
    for _, it in pairs(line and try(function() return line.get_contents() end) or {}) do
      out[lane][it.name] = (out[lane][it.name] or 0) + it.count
    end
  end
  return out
end

-- Belts into and out of `e` (valid belts only), and whether something that is not a belt (a
-- loader, a linked belt) takes its output.
function belts.neighbours(e)
  local ins, outs, open = {}, {}, false
  local nb = try(function() return e.belt_neighbours end)
  local ug = e.type == "underground-belt" and try(function() return e.belt_to_ground_type end)
  local pair = e.type == "underground-belt" and
               try(function() return e.underground_belt_neighbour end)
  if ug == "input" then
    if belts.valid(pair) then outs[1] = pair else open = true end
  else
    for _, o in pairs(nb and nb.outputs or {}) do
      if belts.valid(o) then outs[#outs + 1] = o
      elseif o ~= nil and o.valid then open = true end
    end
  end
  for _, i in pairs(nb and nb.inputs or {}) do
    if belts.valid(i) then ins[#ins + 1] = i end
  end
  if ug ~= "input" and belts.valid(pair) then ins[#ins + 1] = pair end
  return ins, outs, open
end

-- Whether belt `a` feeding belt `b` is a side-load, and which lane of b it fills: "left" |
-- "right" | nil (a straight feed or a curve: the lanes are kept).
function belts.side_load(a, b)
  if b.type ~= "transport-belt" and b.type ~= "underground-belt" then return nil end
  if a.direction == b.direction then return nil end
  if b.type == "transport-belt" then
    local shape = try(function() return b.belt_shape end)
    if shape == nil then
      -- (no shape given: straight when some other belt feeds it from behind)
      shape = "left"
      for _, i in ipairs((belts.neighbours(b))) do
        if i.direction == b.direction then shape = "straight" end
      end
    end
    if shape ~= "straight" then return nil end
  end
  return belts.lane_at(b, a.position)
end

-- Walks the line through `start`: {nodes = {unit_number = node}, list (in walk order), order
-- (the main thread from a source), sources, ends, truncated, loop, hidden}. node = {e, id, ins,
-- outs, side_in = {{from, lane}}, side_out = {{to, lane}}, open}. `visible(e)` (optional) hides
-- belts the force cannot see; `max` bounds the belts read.
function belts.walk(start, max, visible)
  local nodes, list, queue, head = {}, {}, {start}, 1
  local truncated, hidden = false, false
  while head <= #queue do
    local e = queue[head]
    head = head + 1
    if e.valid and nodes[e.unit_number] == nil then
      if #list >= max then truncated = true break end
      local ins, outs, open = belts.neighbours(e)
      local n = {e = e, id = e.unit_number, ins = {}, outs = {}, side_in = {}, side_out = {},
                 open = open}
      nodes[n.id] = n
      list[#list + 1] = n
      for _, o in ipairs(outs) do
        if visible and not visible(o) then hidden = true
        else
          local lane = belts.side_load(e, o)
          if lane then n.side_out[#n.side_out + 1] = {to = o, lane = lane}
          else n.outs[#n.outs + 1] = o; queue[#queue + 1] = o end
        end
      end
      for _, i in ipairs(ins) do
        if visible and not visible(i) then hidden = true
        else
          local lane = belts.side_load(i, e)
          if lane then n.side_in[#n.side_in + 1] = {from = i, lane = lane}
          else n.ins[#n.ins + 1] = i; queue[#queue + 1] = i end
        end
      end
    end
  end
  -- belts whose neighbours were left unread (the cap) are not line ends
  local sources, ends = {}, {}
  for _, n in ipairs(list) do
    local nin, nout = 0, 0
    for _, i in ipairs(n.ins) do if nodes[i.unit_number] then nin = nin + 1 end end
    for _, o in ipairs(n.outs) do if nodes[o.unit_number] then nout = nout + 1 end end
    n.nin, n.nout = nin, nout
    if nin == 0 and #n.ins == 0 then sources[#sources + 1] = n end
    if nout == 0 and #n.outs == 0 then ends[#ends + 1] = n end
  end
  local function by_pos(a, b)
    if a.e.position.y ~= b.e.position.y then return a.e.position.y < b.e.position.y end
    return a.e.position.x < b.e.position.x
  end
  table.sort(sources, by_pos)
  table.sort(ends, by_pos)
  local loop = #sources == 0 and #list > 0
  -- the main thread: from the first source (the start belt in a loop) along the first outputs
  local order, seen = {}, {}
  local cur = sources[1] or list[1]
  while cur and not seen[cur.id] do
    seen[cur.id] = true
    order[#order + 1] = cur
    local nxt = nil
    for _, o in ipairs(cur.outs) do
      if nodes[o.unit_number] and not seen[o.unit_number] then nxt = nodes[o.unit_number] break end
    end
    cur = nxt
  end
  return {nodes = nodes, list = list, order = order, sources = sources, ends = ends,
          truncated = truncated, loop = loop, hidden = hidden}
end

belts.TYPE_LIST = {"transport-belt", "underground-belt", "splitter", "lane-splitter"}

local direction_names = nil
local function direction_name(v)
  if direction_names == nil then
    direction_names = {}
    for k, n in pairs(defines.direction) do direction_names[n] = k end
  end
  return direction_names[v] or v
end

-- The belts of `surface` within `radius` tiles of `pos` that `keep(e)` allows (nil: all),
-- nearest first: {{e = belt, d = distance}, ...}. Reads only.
function belts.near(surface, pos, radius, keep)
  local out = {}
  local found = try(function()
    return surface.find_entities_filtered{
      area = {{pos.x - radius, pos.y - radius}, {pos.x + radius, pos.y + radius}},
      type = belts.TYPE_LIST}
  end) or {}
  for _, b in pairs(found) do
    if belts.valid(b) and (keep == nil or keep(b)) then
      local dx, dy = b.position.x - pos.x, b.position.y - pos.y
      local d = math.sqrt(dx * dx + dy * dy)
      if d <= radius then out[#out + 1] = {e = b, d = d} end
    end
  end
  table.sort(out, function(a, b) return a.d < b.d end)
  return out
end

belts.SNAP_RADIUS = 1.5     -- a point beside a belt: the only belt this near is the one meant
belts.NEAREST_RADIUS = 32   -- how far the refusal's nearest belts are looked for
belts.NEAREST_LISTED = 3

-- The belt at (x, y) for a tool given a point (belt_line, belt_clear): the belt on that tile, else
-- the only belt within SNAP_RADIUS (and snapped_from, the point given), else nil and a refusal
-- naming the nearest belts (position, unit_number, direction) so the next call can use one.
-- `keep(e)`: the belts the caller may name (what the force sees, its own).
function belts.at_point(surface, x, y, keep, what)
  local pos = {x = x, y = y}
  local on = try(function()
    return surface.find_entities_filtered{area = {{x - 0.5, y - 0.5}, {x + 0.5, y + 0.5}},
                                          type = belts.TYPE_LIST}
  end) or {}
  for _, b in pairs(on) do
    if belts.valid(b) and (keep == nil or keep(b)) then return b, nil end
  end
  local close = belts.near(surface, pos, belts.SNAP_RADIUS, keep)
  if #close == 1 then return close[1].e, nil, {x = x, y = y} end
  local listed = {}
  for _, b in ipairs(belts.near(surface, pos, belts.NEAREST_RADIUS, keep)) do
    if #listed >= belts.NEAREST_LISTED then break end
    local p = belts.pos_of(b.e.position)
    listed[#listed + 1] = string.format("%s %d at (%s, %s) facing %s", b.e.name,
      b.e.unit_number, tostring(p.x), tostring(p.y), tostring(direction_name(b.e.direction)))
  end
  local head = "no " .. (what or "belt") .. " at (" .. x .. ", " .. y .. ")"
  if #close > 1 then head = head .. " and " .. #close .. " within " .. belts.SNAP_RADIUS ..
                          " tiles (give one's unit_number)" end
  if #listed == 0 then
    return nil, head .. "; none within " .. belts.NEAREST_RADIUS .. " tiles"
  end
  return nil, head .. "; nearest: " .. table.concat(listed, "; ")
end

return belts
