-- Module slots of machines (assemblers, furnaces, drills, labs, beacons, rocket silos,
-- agricultural towers): the inventory that holds them, how many slots, what a machine holds,
-- and whether a module may go in with a recipe. Reads only (nothing here changes the world).
--
-- allowed(entity proto, recipe proto?, module): the machine window's rule, for a machine that
-- is not built yet (a ghost, a blueprint, a plan entry); a built machine's own check is its
-- module inventory's can_insert. A module is refused when one of its BENEFICIAL effects (speed,
-- productivity or quality above 0, consumption or pollution below 0) is not in the machine's or
-- the recipe's allowed_effects, or its category is not in an allowed_module_categories list.
-- Penalties do not count (a speed module's quality -0.1 goes into a beacon that allows no
-- quality: the game takes it). The in-game test compares this rule with can_insert on every
-- module and machine of the game.

local M = {}

local INVENTORY = {["assembling-machine"] = "crafter_modules", furnace = "crafter_modules",
                   ["rocket-silo"] = "crafter_modules", ["mining-drill"] = "mining_drill_modules",
                   lab = "lab_modules", beacon = "beacon_modules",
                   ["agricultural-tower"] = "agricultural_tower_modules"}
M.TYPES = {}
for t, _ in pairs(INVENTORY) do M.TYPES[#M.TYPES + 1] = t end
table.sort(M.TYPES)

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

-- defines.inventory index of a machine type's module slots, or nil.
function M.inventory_index(entity_type)
  local n = INVENTORY[entity_type]
  return n and defines.inventory[n] or nil
end

-- Module slots of an entity prototype (0 when none).
function M.slots(proto)
  if proto == nil then return 0 end
  return get(function() return proto.module_inventory_size end) or 0
end

function M.is_module(name)
  return type(name) == "string" and get(function() return prototypes.item[name].type end) == "module"
end

-- {category, tier, effects} of a module item, or nil.
function M.info(name)
  if not M.is_module(name) then return nil end
  local p = prototypes.item[name]
  return {category = get(function() return p.category end),
          tier = get(function() return p.tier end) or 0,
          effects = get(function() return p.module_effects end) or {}}
end

local BENEFIT = {speed = 1, productivity = 1, quality = 1, consumption = -1, pollution = -1}

local function effect_ok(allowed, effect)
  if allowed == nil then return true end
  return allowed[effect] == true
end

local function category_ok(cats, category)
  if cats == nil or category == nil or next(cats) == nil then return true end
  return cats[category] ~= nil and cats[category] ~= false
end

-- May module `name` go into a machine of prototype `proto` making `recipe` (a recipe prototype,
-- or nil)? Returns true, or false and why (a player's words).
function M.allowed(proto, recipe, name)
  local info = M.info(name)
  if info == nil then return false, tostring(name) .. " is not a module" end
  if M.slots(proto) == 0 then return false, proto.name .. " has no module slots" end
  local eff = get(function() return proto.allowed_effects end)
  local reff = recipe and get(function() return recipe.allowed_effects end) or nil
  for effect, v in pairs(info.effects) do
    local sign = BENEFIT[effect]
    if sign ~= nil and v * sign > 0 then
      if not effect_ok(eff, effect) then
        return false, proto.name .. " takes no " .. effect .. " modules"
      end
      if not effect_ok(reff, effect) then
        return false, "the recipe " .. recipe.name .. " does not allow " .. effect .. " modules"
      end
    end
  end
  if not category_ok(get(function() return proto.allowed_module_categories end), info.category) then
    return false, proto.name .. " takes no " .. tostring(info.category) .. " modules"
  end
  if recipe and not category_ok(get(function() return recipe.allowed_module_categories end),
                                info.category) then
    return false, "the recipe " .. recipe.name .. " does not allow " .. tostring(info.category)
                  .. " modules"
  end
  return true
end

-- A built machine's module inventory (nil when it has none).
function M.inventory(e)
  local inv = get(function() return e.get_module_inventory() end)
  if inv ~= nil and #inv > 0 then return inv end
  return nil
end

-- {module = n} a module inventory holds.
function M.contents(inv)
  local out = {}
  if inv == nil then return out end
  for _, it in pairs(get(function() return inv.get_contents() end) or {}) do
    local n = type(it.name) == "string" and it.name or get(function() return it.name.name end)
    if n then out[n] = (out[n] or 0) + it.count end
  end
  return out
end

-- {module = n more} a machine lacks of `want` ({module = n}): what it does not hold yet.
function M.lacking(e, want)
  local have = M.contents(M.inventory(e))
  local out = nil
  for name, n in pairs(want or {}) do
    local more = n - (have[name] or 0)
    if more > 0 then
      out = out or {}
      out[name] = more
    end
  end
  return out
end

-- An insert plan (BlueprintInsertPlan list) putting `want` ({module = n}) into the module slots
-- of a machine of `entity_type`, in the free 0-based stacks `stacks` (default 0, 1, 2 ...).
-- Names sorted, so the plan is the same for the same request.
function M.insert_plan(entity_type, want, stacks)
  local idx = M.inventory_index(entity_type)
  if idx == nil then return nil end
  local names = {}
  for name, _ in pairs(want) do names[#names + 1] = name end
  table.sort(names)
  local plan, k = {}, 1
  for _, name in ipairs(names) do
    local list = {}
    for _ = 1, want[name] do
      local s = stacks and stacks[k] or (k - 1)
      if s == nil then break end
      list[#list + 1] = {inventory = idx, stack = s, count = 1}
      k = k + 1
    end
    if #list > 0 then
      plan[#plan + 1] = {id = {name = name, quality = "normal"}, items = {in_inventory = list}}
    end
  end
  return plan
end

-- {module = n} an insert plan asks for (a blueprint entity's `items`, a ghost's insert_plan).
function M.from_plan(plan)
  local out = nil
  for _, p in pairs(plan or {}) do
    local id = p.id or {}
    local name = type(id.name) == "string" and id.name or get(function() return id.name.name end)
    local n = 0
    for _, pos in pairs((p.items or {}).in_inventory or {}) do n = n + (pos.count or 1) end
    if name and n > 0 and M.is_module(name) then
      out = out or {}
      out[name] = (out[name] or 0) + n
    end
  end
  return out
end

-- Check a plan entry's module request {module = n} against the entity prototype: every name
-- a module, counts positive integers, no more than the machine's slots. nil when fine, else why.
function M.check_request(proto, want)
  if type(want) ~= "table" then return "module_items must be an object {module: count}" end
  local slots, total = M.slots(proto), 0
  for name, n in pairs(want) do
    if not M.is_module(name) then return tostring(name) .. " is not a module" end
    if type(n) ~= "number" or n < 1 or n ~= math.floor(n) then
      return "the count of " .. name .. " must be a positive integer"
    end
    total = total + n
  end
  if total == 0 then return nil end
  if slots == 0 then return proto.name .. " has no module slots" end
  if total > slots then
    return string.format("%d modules but %s has %d module slots", total, proto.name, slots)
  end
  return nil
end

return M
