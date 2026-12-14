"""Item modules (speed / productivity / efficiency) in machines' module slots, against the fake
world: scripts/module_slots.lua's rule and insert plans, settings.fill (fill up to a count,
replace lower tiers, nothing created or lost), the area insert (actions/module_area.lua:
nearest first, walking, filters, skip reasons, running out), build_plan's module_items (by hand
and as ghosts: the ghost's insert plan, an item request proxy for a built machine), ap_tiles'
modules and the overview's module_fill."""
import pytest

from conftest import RT
from test_machines import down, gear
from test_watch import start

SETUP = r"""
local item = prototypes.item
local function mod(name, cat, tier, fx)
  item[name] = {name = name, stack_size = 1, type = "module", category = cat, tier = tier,
                module_effects = fx}
end
mod("speed-module", "speed", 1, {speed = 0.2, consumption = 0.5, quality = -0.1})
mod("productivity-module", "productivity", 1,
    {productivity = 0.04, consumption = 0.4, pollution = 0.05, speed = -0.05})
mod("productivity-module-2", "productivity", 2,
    {productivity = 0.06, consumption = 0.6, pollution = 0.07, speed = -0.1})
mod("efficiency-module", "efficiency", 1, {consumption = -0.3})
item["coal"] = item["coal"] or {name = "coal", stack_size = 50, type = "item"}
local ALL = {consumption = true, speed = true, productivity = true, pollution = true, quality = true}
local am2 = prototypes.entity["assembling-machine-2"]
am2.module_inventory_size = 2
am2.allowed_effects = ALL
am2.items_to_place_this = {{name = "assembling-machine-2", count = 1}}
item["assembling-machine-2"] = {name = "assembling-machine-2", stack_size = 50, place_result = am2}
prototypes.entity["beacon"] = {type = "beacon", name = "beacon", tile_width = 3, tile_height = 3,
  collision_box = {left_top = {x = -1.2, y = -1.2}, right_bottom = {x = 1.2, y = 1.2}},
  module_inventory_size = 2, allowed_effects = {consumption = true, speed = true, pollution = true},
  items_to_place_this = {{name = "beacon", count = 1}}}
-- recipes: gears take productivity, belts don't
world.recipes["iron-gear-wheel"].prototype.allowed_effects = ALL
world.recipes["transport-belt"] = {name = "transport-belt", energy = 0.5, ingredients = {},
  products = {{type = "item", name = "transport-belt", amount = 2}}, categories = {"crafting"},
  enabled = true, prototype = {allowed_effects = {consumption = true, speed = true,
  productivity = false, pollution = true, quality = true}}}
prototypes.recipe["transport-belt"] = {name = "transport-belt", energy = 0.5,
  categories = {crafting = true}, allowed_effects = world.recipes["transport-belt"].prototype.allowed_effects}
prototypes.recipe["iron-gear-wheel"].allowed_effects = ALL

local BENEFIT = {speed = 1, productivity = 1, quality = 1, consumption = -1, pollution = -1}
-- A module inventory as the game's: n slots, a stack view per slot, an insert / can_insert that
-- refuse what the machine or its recipe does not allow (beneficial effects only).
function world.module_slots(e, n, effects)
  e.prototype.module_inventory_size = n
  e.prototype.allowed_effects = effects
  local inv = world.new_inventory()
  inv.slots = n
  local order = {}
  local mt = getmetatable(inv)
  mt.__index = function(t, i)
    if type(i) ~= "number" then return nil end
    local name = order[i]
    if name then return {valid_for_read = true, name = name, count = 1, quality = "normal"} end
    return {valid_for_read = false}
  end
  local function allowed(name)
    local fx = prototypes.item[name].module_effects or {}
    local r = e.get_recipe and e.get_recipe()
    local reff = r and r.prototype and r.prototype.allowed_effects
    for k, v in pairs(fx) do
      if BENEFIT[k] and v * BENEFIT[k] > 0 then
        if effects and not effects[k] then return false end
        if reff and reff[k] == false then return false end
      end
    end
    return true
  end
  local raw_insert, raw_remove = inv.insert, inv.remove
  inv.can_insert = function(s) return allowed(s.name) and inv.count_empty_stacks() > 0 end
  inv.insert = function(s)
    if not allowed(s.name) then return 0 end
    local k = raw_insert(s)
    for _ = 1, k do
      for i = 1, n do if order[i] == nil then order[i] = s.name; break end end
    end
    return k
  end
  inv.remove = function(s)
    local k = raw_remove(s)
    local left = k
    for i = n, 1, -1 do
      if left > 0 and order[i] == s.name then order[i] = nil; left = left - 1 end
    end
    return k
  end
  e.get_module_inventory = function() return inv end
  e._modules = inv
  return inv
end
local orig_attach = world.attach_machine
function world.attach_machine(e, spec)
  orig_attach(e, spec)
  local p = prototypes.entity[e.name]
  if p and p.module_inventory_size then
    world.module_slots(e, p.module_inventory_size, p.allowed_effects)
  end
end

-- ghosts and item request proxies (as test_ghosts.py's patch)
local orig_create = world.surface.create_entity
local orig_can = world.surface.can_place_entity
world.proxies = {}
world.surface.can_place_entity = function(spec)
  if spec.build_check_type == defines.build_check_type.manual_ghost then
    return world.blocker(spec.name, spec.position, spec.direction or 0) == nil
  end
  return orig_can(spec)
end
world.surface.create_entity = function(spec)
  if spec.name == "item-request-proxy" then
    world.proxies[#world.proxies + 1] = spec
    spec.target.item_request_proxy = spec
    return {valid = true}
  end
  if spec.name ~= "entity-ghost" then return orig_create(spec) end
  world.next_unit = world.next_unit + 1
  local g = world.add_entity({name = "entity-ghost", type = "entity-ghost", x = spec.position.x,
                              y = spec.position.y, direction = spec.direction or 0,
                              unit_number = world.next_unit, force = spec.force, half = 0.01})
  g.ghost_name = spec.inner_name
  g.set_recipe = function(r) g.recipe = r end
  g.get_recipe = function() return g.recipe and world.recipes[g.recipe] end
  return g
end
"""


@pytest.fixture
def m():
    rt = RT()
    rt.lua.execute(SETUP)
    rt.lua.execute("defines.inventory.crafter_modules = 4; defines.inventory.beacon_modules = 1")
    return rt


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def mods(e):
    return {k: int(v) for k, v in e._modules["items"].items()}


def am2(rt, unit, x, y=0, recipe="iron-gear-wheel"):
    return rt.add_entity(name="assembling-machine-2", type="assembling-machine", x=x, y=y,
                         unit_number=unit, half=1.2, recipe=recipe)


def drive(rt, max_ticks=3000):
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break


def total(rt, machines, name):
    return inv(rt).get(name, 0) + sum(mods(e).get(name, 0) for e in machines)


# ------------------------------------------------------------------ module_slots.lua

def test_the_allowed_rule_counts_beneficial_effects_only(m):
    ms = m.lua.globals().require("scripts.module_slots")
    lua = m.lua
    beacon = lua.eval("prototypes.entity.beacon")
    machine = lua.eval("prototypes.entity['assembling-machine-2']")
    belt = lua.eval("prototypes.recipe['transport-belt']")
    gears = lua.eval("prototypes.recipe['iron-gear-wheel']")
    assert ms.allowed(beacon, None, "speed-module") is True          # quality -0.1 is a penalty
    assert ms.allowed(beacon, None, "efficiency-module") is True
    ok, why = ms.allowed(beacon, None, "productivity-module")
    assert ok is False and "beacon takes no productivity" in why
    assert ms.allowed(machine, gears, "productivity-module") is True
    ok, why = ms.allowed(machine, belt, "productivity-module")
    assert ok is False and "transport-belt" in why
    ok, why = ms.allowed(machine, None, "coal")
    assert ok is False and "not a module" in why


def test_insert_plan_round_trip(m):
    ms = m.lua.globals().require("scripts.module_slots")
    plan = ms.insert_plan("assembling-machine", m.lua.table_from(
        {"speed-module": 1, "productivity-module": 1}))
    p = m.m.to_py(plan)
    assert [x["id"]["name"] for x in p] == ["productivity-module", "speed-module"]
    assert [x["items"]["in_inventory"][0]["stack"] for x in p] == [0, 1]   # 0-based stacks
    assert all(x["items"]["in_inventory"][0]["inventory"] == 4 for x in p)
    assert m.m.to_py(ms.from_plan(plan)) == {"productivity-module": 1, "speed-module": 1}
    assert ms.check_request(m.lua.eval("prototypes.entity['assembling-machine-2']"),
                            m.lua.table_from({"speed-module": 3})).startswith("3 modules")


# ------------------------------------------------------------------ the area insert

def area(rt, cid="A", **over):
    args = {"x1": -30, "y1": -30, "x2": 30, "y2": 30, "module": "productivity-module", **over}
    return rt.act(cid, "insert_modules_area", args)


def test_area_fills_every_machine_nearest_first_walking_to_the_far_one(m):
    near = [am2(m, 100 + i, 4 + 4 * i) for i in range(2)]
    far = am2(m, 110, 25, 25)
    give(m, productivity_module=6)
    assert area(m)["ok"] is True
    drive(m)
    s = m.status("A")
    assert s["status"] == "finished", s
    r = s["report"]
    assert (r["filled"], r["used"], r["machines"]) == (3, 6, 3)
    assert r["walked_tiles"] > 20
    assert all(mods(e) == {"productivity-module": 2} for e in near + [far])
    assert inv(m) == {}


def test_area_count_filters_and_skip_reasons(m):
    gears = am2(m, 100, 4)
    belts = am2(m, 101, 8, recipe="transport-belt")            # no productivity for belts
    other = am2(m, 102, 12, recipe="pipe")
    give(m, productivity_module=5)
    area(m, recipe="iron-gear-wheel", count=1)
    drive(m)
    r = m.status("A")["report"]
    assert (r["filled"], r["used"], r["machines"]) == (1, 1, 1)
    assert mods(gears) == {"productivity-module": 1} and mods(other) == {}
    area(m, cid="B")
    drive(m)
    r = m.status("B")["report"]
    assert r["skipped"] == {"module_not_allowed": 1} and r["skipped_at"][0]["unit_number"] == 101
    assert r["filled"] == 2 and r["used"] == 3 and mods(belts) == {}
    assert total(m, [gears, belts, other], "productivity-module") == 5


def test_area_replaces_lower_tiers_only_when_asked(m):
    a = am2(m, 100, 4)
    m.lua.eval("function(e) e._modules.insert({name = 'productivity-module', count = 2}) end")(a)
    give(m, productivity_module_2=2)
    area(m, module="productivity-module-2")
    drive(m)
    r = m.status("A")["report"]
    assert r["skipped"] == {"slots_full": 1} and r["filled"] == 0
    area(m, cid="B", module="productivity-module-2", replace=True)
    drive(m)
    r = m.status("B")["report"]
    assert r["filled"] == 1 and r["replaced"] == {"productivity-module": 2}
    assert mods(a) == {"productivity-module-2": 2} and inv(m) == {"productivity-module": 2}


def test_area_already_full_and_running_out(m):
    ms = [am2(m, 100 + i, 4 + 4 * i) for i in range(3)]
    m.lua.eval("function(e) e._modules.insert({name = 'speed-module', count = 2}) end")(ms[0])
    give(m, speed_module=3)
    area(m, module="speed-module")
    drive(m)
    s = m.status("A")
    assert s["status"] == "blocked" and s["reason"] == "no_item", s
    r = s["report"]
    assert r["already"] == 1 and r["used"] == 3 and r["short_of"] == {"speed-module": 1}
    assert total(m, ms, "speed-module") == 5


@pytest.mark.parametrize("over,why", [
    ({"module": "coal"}, "module item"), ({"x2": 100}, "at most 64"),
    ({"count": 0}, "count"), ({"entity": "nope"}, "unknown entity"),
    ({"recipe": "nope"}, "unknown recipe"), ({"replace": "yes"}, "replace"),
])
def test_area_refusals(m, over, why):
    a = am2(m, 100, 4)
    give(m, productivity_module=2)
    r = area(m, **over)
    assert r["ok"] is False and r["error"] == "bad_args" and why in r["detail"], r
    assert mods(a) == {} and inv(m) == {"productivity-module": 2}


# ------------------------------------------------------------------ build_plan module_items

def plan(rt, cid="P", **args):
    return rt.act(cid, "build_plan", args)


def machines(rt):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1)
            if es[i].valid and es[i].name == "assembling-machine-2"]


def test_build_plan_puts_the_modules_in_after_placing(m):
    give(m, assembling_machine_2=2, productivity_module=3)
    plan(m, entities=[
        {"name": "assembling-machine-2", "x": 4.5, "y": 0.5, "recipe": "iron-gear-wheel",
         "module_items": {"productivity-module": 2}},
        {"name": "assembling-machine-2", "x": 8.5, "y": 0.5, "recipe": "iron-gear-wheel",
         "module_items": {"productivity-module": 2}}])
    drive(m)
    s = m.status("P")
    assert s["status"] == "finished", s
    mi = s["report"]["module_items"]
    assert mi["machines"] == 2 and mi["moved"] == {"productivity-module": 3}
    assert mi["short"] == {"productivity-module": 1}
    assert sorted(sum(mods(e).values()) for e in machines(m)) == [1, 2]
    assert inv(m) == {}


def test_build_plan_fills_a_built_machine_that_lacks_its_modules(m):
    a = am2(m, 100, 4.5, 0.5)
    give(m, speed_module=2)
    plan(m, entities=[{"name": "assembling-machine-2", "x": 4.5, "y": 0.5,
                       "module_items": {"speed-module": 2}}])
    drive(m)
    s = m.status("P")
    assert s["status"] == "finished", s
    assert mods(a) == {"speed-module": 2} and s["report"]["module_items"]["machines"] == 1
    plan(m, cid="Q", entities=[{"name": "assembling-machine-2", "x": 4.5, "y": 0.5,
                                "module_items": {"speed-module": 2}}])
    drive(m)
    s = m.status("Q")
    assert [x["unit_number"] for x in s["report"]["skipped"]] == [100]   # holds them: skipped


def test_build_plan_lists_a_module_the_recipe_refuses(m):
    give(m, assembling_machine_2=1, productivity_module=1)
    plan(m, entities=[{"name": "assembling-machine-2", "x": 4.5, "y": 0.5,
                       "recipe": "transport-belt", "module_items": {"productivity-module": 1}}])
    drive(m)
    s = m.status("P")
    assert s["status"] == "finished", s
    f = s["report"]["module_items"]["failed"][0]
    assert (f["index"], f["module"], f["reason"]) == (1, "productivity-module",
                                                      "module_not_allowed")
    assert inv(m) == {"productivity-module": 1}


@pytest.mark.parametrize("mi,why", [
    ({"coal": 1}, "not a module"), ({"speed-module": 3}, "module slots"),
    ({"speed-module": 0}, "positive integer"),
])
def test_build_plan_refuses_bad_module_items(m, mi, why):
    give(m, assembling_machine_2=1, speed_module=3)
    r = plan(m, entities=[{"name": "assembling-machine-2", "x": 4.5, "y": 0.5,
                           "module_items": mi}])
    assert r["ok"] is False and "module_items" in r["detail"] and why in r["detail"], r


def test_build_plan_as_ghosts_requests_the_modules(m):
    a = am2(m, 100, 20.5, 0.5)
    r = plan(m, as_ghosts=True, entities=[
        {"name": "assembling-machine-2", "x": 4.5, "y": 0.5, "recipe": "iron-gear-wheel",
         "module_items": {"productivity-module": 2}},
        {"name": "assembling-machine-2", "x": 8.5, "y": 0.5, "recipe": "transport-belt",
         "module_items": {"productivity-module": 1, "speed-module": 1}},
        {"name": "assembling-machine-2", "x": 20.5, "y": 0.5,
         "module_items": {"speed-module": 2}}])
    assert r["ok"] is True, r
    s = m.status("P")
    assert s["status"] == "finished", s
    rep = s["report"]
    assert rep["module_items"]["requested"] == {"productivity-module": 2, "speed-module": 3}
    assert rep["need"]["productivity-module"] == 2 and rep["need"]["speed-module"] == 3
    f = rep["module_items"]["failed"][0]
    assert f["index"] == 2 and f["module"] == "productivity-module"
    es = m.world.entities
    gh = [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].type == "entity-ghost"]
    plans = [m.m.to_py(g.insert_plan) for g in gh]
    assert plans[0][0]["id"]["name"] == "productivity-module"
    assert len(plans[0][0]["items"]["in_inventory"]) == 2
    assert plans[1][0]["id"]["name"] == "speed-module"
    px, = [m.world.proxies[i] for i in range(1, len(m.world.proxies) + 1)]
    assert px.target.unit_number == 100 and m.m.to_py(px.modules)[0]["id"]["name"] == "speed-module"
    # a second paste over the same machine: the request already stands
    plan(m, cid="Q", as_ghosts=True, entities=[{"name": "assembling-machine-2", "x": 20.5,
                                                "y": 0.5, "module_items": {"speed-module": 2}}])
    f = m.status("Q")["report"]["module_items"]["failed"][0]
    assert f["reason"] == "already_requested" and len(m.world.proxies) == 1


# ------------------------------------------------------------------ reads

def test_ap_tiles_lists_the_modules_a_machine_holds(m):
    a = am2(m, 100, 4.5, 0.5)
    am2(m, 101, 9.5, 0.5)
    m.lua.eval("function(e) e._modules.insert({name = 'speed-module', count = 1}) end")(a)
    r = m.invoke("ap_tiles", {"x1": 0, "y1": -4, "x2": 14, "y2": 4})
    rows = {e["x"]: e for e in r["entities"] if e["name"] == "assembling-machine-2"}
    assert rows[4.5]["modules"] == {"speed-module": 1} and "modules" not in rows[9.5]


def test_overview_module_fill_only_once_modules_matter():
    rt = RT()
    rt.lua.execute(SETUP)
    start(rt)
    ms = [gear(rt, 9101 + i, 40 + 4 * i, None) for i in range(3)]
    for e in ms:
        rt.lua.eval("function(e) world.module_slots(e, 2, nil) end")(e)
    down(rt, 1)
    g, = rt.invoke("ap_overview", {})["groups"]
    assert "module_fill" not in g                       # no module recipe, none held
    rt.lua.eval("function(e) e._modules.insert({name = 'speed-module', count = 2}) end")(ms[0])
    down(rt, 1)
    g, = rt.invoke("ap_overview", {})["groups"]
    assert g["module_fill"] == {"machines": 3, "full": 1, "empty": 2}


def test_ap_data_shows_module_facts(m):
    r = m.invoke("ap_data", {"item": "productivity-module-2"})
    assert r["module_effects"]["productivity"] == 0.06 and r["module_tier"] == 2
    assert r["module_category"] == "productivity"
    r = m.invoke("ap_data", {"recipe": "iron-gear-wheel"})
    assert r["allow_productivity"] is True
    r = m.invoke("ap_data", {"recipe": "transport-belt"})
    assert "allow_productivity" not in r
