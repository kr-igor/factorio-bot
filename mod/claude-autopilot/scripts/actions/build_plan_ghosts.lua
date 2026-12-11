-- build_plan {as_ghosts = true}: the parsed plan (build_plan.lua's entries: entities and expanded
-- lines, snapped, overlap-checked) placed as GHOSTS instead of buildings, in plan order, all at
-- once (no walking, no items: construction robots build them from the network's storage).
-- Each entry goes through ghosts.place (the game's ghost check, the map must be charted, the
-- recipe as the machine's window allows). Entries that already stand as planned are skipped
-- (skip_built). An entry that can't be placed does not stop the others: it is listed in `failed`
-- and the command ends blocked / cannot_place when any failed.
--
-- Report: {total, ghost_count, by_name, placed = [{index | line + tile, name, position}] (first
-- 30), skipped?, recipes_set?, recipes_failed?, failed? = [first 10 {index | line + tile, name,
-- position, reason, detail}], failed_total?, need = {item = n} (what the network must hold to
-- build them), ticks = 0}.

local ghosts = require("scripts.ghosts")

local M = {}

local MAX_PLACED, MAX_FAILED = 30, 10

function M.start(ctx, plan, existing)
  local slot = ctx.slot
  local placed, skipped, recipes_set, recipes_failed, failed = {}, {}, {}, {}, {}
  local by_name, need, count, failed_total = {}, {}, 0, 0
  for _, e in ipairs(plan.entries) do
    local ref = {index = e.index, line = e.line, tile = e.tile, name = e.name}
    local w = plan.skip_built and existing(ctx, e) or nil
    if w ~= nil then
      skipped[#skipped + 1] = {index = e.index, line = e.line, tile = e.tile, name = e.name,
                               unit_number = w.unit_number}
    else
      local r = ghosts.place(ctx, {name = e.name, x = e.x, y = e.y,
                                   direction = defines.direction[e.direction or "north"],
                                   recipe = e.recipe, type = e.type})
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
  if failed_total > 0 then
    slot.report.detail = failed[1].detail
    return {status = "blocked", reason = "cannot_place"}
  end
  return {status = "finished"}
end

return M
