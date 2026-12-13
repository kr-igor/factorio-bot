-- Where items are stored (ap_stock): the force's buildings on the character's surface that hold
-- an item in a chest (containers, logistic chests, car trunks, wagons) or in a finished-output
-- slot (furnace results, assembler outputs), nearest to the character first. Reads only.
--
-- A player knows the chests they filled and can open any building of theirs; this answers
-- "is there stone somewhere already" before mining or crafting it (live run 2026-12-13: an
-- executor hand-mined stone with a chest of stone in the base).
--   {items = {name = {total, buildings, nearest = {{unit_number, name, x, y, count, distance,
--    inventory}}}}, tick}

local honesty = require("scripts.honesty")

local stock = {}

stock.MAX_ITEMS = 5
stock.MAX_NEAREST, stock.DEFAULT_NEAREST = 10, 3
stock.TYPES = {"container", "logistic-container", "furnace", "assembling-machine", "car",
               "cargo-wagon", "spider-vehicle"}
local CLASSES = {chest = true, output = true}

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

function stock.find(force, surface, origin, names, nearest)
  local want, out = {}, {}
  for _, n in ipairs(names) do
    want[n] = true
    out[n] = {total = 0, buildings = 0, nearest = {}}
  end
  local found = surface.find_entities_filtered{force = force, type = stock.TYPES}
  for _, e in ipairs(found) do
    if e.valid then
      local here = {}
      for _, inv in ipairs(honesty.entity_inventories(e)) do
        if CLASSES[inv.class] then
          for n in pairs(want) do
            local ok, c = pcall(function() return inv.inventory.get_item_count(n) end)
            if ok and type(c) == "number" and c > 0 then
              local h = here[n]
              if h == nil then
                here[n] = {count = c, inventory = inv.class}
              else
                h.count = h.count + c
              end
            end
          end
        end
      end
      for n, h in pairs(here) do
        local o = out[n]
        o.total, o.buildings = o.total + h.count, o.buildings + 1
        o.nearest[#o.nearest + 1] = {
          unit_number = e.unit_number, name = e.name, x = r1(e.position.x), y = r1(e.position.y),
          count = h.count, inventory = h.inventory,
          distance = r1(math.sqrt((e.position.x - origin.x) ^ 2 + (e.position.y - origin.y) ^ 2)),
        }
      end
    end
  end
  for _, o in pairs(out) do
    table.sort(o.nearest, function(a, b)
      if a.distance ~= b.distance then return a.distance < b.distance end
      return (a.unit_number or 0) < (b.unit_number or 0)
    end)
    for i = #o.nearest, nearest + 1, -1 do o.nearest[i] = nil end
  end
  return {items = out}
end

return stock
