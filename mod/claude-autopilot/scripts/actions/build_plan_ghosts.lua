-- build_plan {as_ghosts = true}: the parsed plan (build_plan.lua's entries: entities and expanded
-- lines, snapped, overlap-checked) placed as GHOSTS instead of buildings, in plan order, all at
-- once (no walking, no items: construction robots build them from the network's storage).
-- Each entry goes through ghosts.place (the game's ghost check, the map must be charted, the
-- recipe as the machine's window allows), on plan.surface (blueprint_place's surface) when given. Entries that already stand as planned are skipped
-- (skip_built). An entry that can't be placed does not stop the others: it is listed in `failed`
-- and the command ends blocked / cannot_place when any failed.
--
-- Modules (an entry's module_items): the ghost's insert plan (ghosts.place, after the module
-- check of module_slots.allowed with the ghost's recipe), so the robots that build it bring the
-- modules too; an entry already built as planned that lacks some gets an item request proxy for
-- them (ghosts.request_modules: what pasting a blueprint with modules over it does). Modules
-- never fail the command: report.module_items {requested = {module = n}, failed? = [{index,
-- module?, reason, detail}]}; requested modules are in `need`.
--
-- Report: {total, ghost_count, by_name, placed = [{index | line + tile, name, position}] (first
-- 30), skipped?, recipes_set?, recipes_failed?, failed? = [first 10 {index | line + tile, name,
-- position, reason, detail}], failed_total?, need = {item = n} (what the network must hold to
-- build them), module_items?, ticks = 0}.

local ghosts = require("scripts.ghosts")

local M = {}

local MAX_PLACED, MAX_FAILED = 30, 10

function M.start(ctx, plan, existing)
  local slot = ctx.slot
  local placed, skipped, recipes_set, recipes_failed, failed = {}, {}, {}, {}, {}
  local by_name, need, count, failed_total = {}, {}, 0, 0
  local mods = {requested = {}, failed = {}, any = false}
  local function mod_failed(e, f)
    if #mods.failed < MAX_FAILED then
      mods.failed[#mods.failed + 1] = {index = e.index, line = e.line, tile = e.tile,
                                       module = f.module, reason = f.reason or "module_not_allowed",
                                       detail = f.detail}
    end
  end
  local function requested(list)
    for name, n in pairs(list or {}) do
      mods.requested[name] = (mods.requested[name] or 0) + n
      need[name] = (need[name] or 0) + n
    end
  end
  for _, e in ipairs(plan.entries) do
    local ref = {index = e.index, line = e.line, tile = e.tile, name = e.name}
    local w = plan.skip_built and existing(ctx, e, plan.surface) or nil
    if e.module_items ~= nil then mods.any = true end
    if w ~= nil then
      skipped[#skipped + 1] = {index = e.index, line = e.line, tile = e.tile, name = e.name,
                               unit_number = w.unit_number}
      if e.module_items ~= nil then
        local r = ghosts.request_modules(ctx, w, e.module_items)
        if r.reason then mod_failed(e, r) else requested(r.modules) end
      end
    else
      local r = ghosts.place(ctx, {name = e.name, x = e.x, y = e.y,
                                   direction = defines.direction[e.direction or "north"],
                                   recipe = e.recipe, type = e.type,
                                   module_items = e.module_items, surface = plan.surface})
      if r.error or r.reason then
        failed_total = failed_total + 1
        if #failed < MAX_FAILED then
          ref.position = r.position or {x = e.x, y = e.y}
          ref.reason, ref.detail = r.reason or r.error, r.detail
          failed[#failed + 1] = ref
        end
      else
        count = count + 1
        by_name[e.name] = (by_name[e.name] or 0) + 1
        need[e.item] = (need[e.item] or 0) + 1
        if #placed < MAX_PLACED then
          ref.position = r.ghost.position
          placed[#placed + 1] = ref
        end
        requested(r.modules)
        for _, f in ipairs(r.modules_failed or {}) do mod_failed(e, f) end
        if e.recipe ~= nil then
          local rr = {index = e.index, line = e.line, tile = e.tile, recipe = e.recipe}
          if r.recipe_failed then
            rr.reason, rr.detail = "recipe_failed", r.recipe_failed
            recipes_failed[#recipes_failed + 1] = rr
          else
            recipes_set[#recipes_set + 1] = rr
          end
        end
      end
    end
  end
  slot.report = {total = #plan.entries, ghost_count = count, by_name = by_name, placed = placed,
                 skipped = #skipped > 0 and skipped or nil,
                 recipes_set = #recipes_set > 0 and recipes_set or nil,
                 recipes_failed = #recipes_failed > 0 and recipes_failed or nil,
                 failed = #failed > 0 and failed or nil,
                 failed_total = failed_total > 0 and failed_total or nil,
                 lines = plan.lines, need = need}
  if mods.any then
    slot.report.module_items = {requested = mods.requested,
                                failed = #mods.failed > 0 and mods.failed or nil}
  end
  if failed_total > 0 then
    slot.report.detail = failed[1].detail
    return {status = "blocked", reason = "cannot_place"}
  end
  return {status = "finished"}
end

return M
