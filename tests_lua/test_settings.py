"""actions/settings.lua (set_filters, set_splitter, set_requests, insert_modules, remove_modules)
and its read (ap_entity `settings`) against the fake world: each is a click in a building's window,
instant, within reach, refused with nothing changed; modules come from and go back to the main
inventory, nothing is created or lost. The fake entities get the 2.1.25 API shapes measured on the
test server (filters, splitter priorities, logistic sections, a module inventory whose insert
refuses what the machine or recipe disallows)."""
import pytest

from conftest import RT

SETUP = r"""
return function(e, kind, opts)
  opts = opts or {}
  if kind == "inserter" then
    e.filter_slot_count = opts.slots or 5
    e.inserter_filter_mode = "whitelist"
    local f = {}
    e.set_filter = function(i, v) f[i] = v and {name = v, quality = "normal", comparator = "="} end
    e.get_filter = function(i) return f[i] end
  elseif kind == "splitter" then
    e.splitter_input_priority, e.splitter_output_priority = "none", "none"
    e.splitter_filter = nil
  elseif kind == "logistic" then
    e.prototype.logistic_mode = opts.mode
    e.request_from_buffers = false
    e.storage_filter = nil
    local slots = {}
    local sec = {}
    sec.clear_slot = function(i) slots[i] = nil end
    sec.set_slot = function(i, f) slots[i] = f end
    setmetatable(sec, {__index = function(t, k)
      if k == "filters" then
        local out = {}
        for i = 1, 100 do if slots[i] then out[#out + 1] = slots[i] end end
        return out
      elseif k == "filters_count" then
        local n = 0
        for i = 1, 100 do if slots[i] then n = i end end
        return n
      end
    end})
    local ls = {sections = {}}
    ls.add_section = function() ls.sections[1] = sec return sec end
    if opts.mode ~= "storage" then e.get_logistic_sections = function() return ls end end
  elseif kind == "modules" then
    local inv = world.new_inventory()
    inv.slots = opts.slots or 2
    e.prototype.allowed_effects = opts.effects
    local mt = getmetatable(inv)
    mt.__index = function(t, i)
      if type(i) ~= "number" then return nil end
      local n = 0
      for name, c in pairs(rawget(t, "items")) do
        for _ = 1, c do
          n = n + 1
          if n == i then return {valid_for_read = true, name = name, count = 1} end
        end
      end
      return {valid_for_read = false}
    end
    local raw_insert = inv.insert
    local function allowed(name)
      local fx = prototypes.item[name].module_effects or {}
      if (fx.productivity or 0) > 0 then
        if opts.effects and opts.effects.productivity == false then return false end
        local r = e.get_recipe and e.get_recipe()
        if r and r.prototype and r.prototype.allowed_effects
           and r.prototype.allowed_effects.productivity == false then
          return false
        end
      end
      return true
    end
    inv.can_insert = function(s) return allowed(s.name) and inv.count_empty_stacks() > 0 end
    inv.insert = function(s)
      if not allowed(s.name) then return 0 end
      return raw_insert(s)
    end
    e.get_module_inventory = function() return inv end
    e._modules = inv
  end
end
"""

PROTOS = """
local item = prototypes.item
for _, n in ipairs({"coal", "iron-plate", "copper-plate"}) do
  item[n] = item[n] or {name = n, stack_size = 100, type = "item"}
end
item["speed-module"] = {name = "speed-module", stack_size = 1, type = "module",
                        module_effects = {speed = 0.2, consumption = 0.5}}
item["productivity-module"] = {name = "productivity-module", stack_size = 1, type = "module",
                               module_effects = {productivity = 0.04, speed = -0.05}}
"""


@pytest.fixture
def np():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "settings", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    rt.lua.execute(PROTOS)
    return rt


def setup(rt, e, kind, **opts):
    rt.lua.execute(SETUP)(e, kind, rt.lua.table_from(opts))
    return e


def ent(rt, name, type_, unit, kind, x=3, y=0, half=0.5, **opts):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit, half=half)
    return setup(rt, e, kind, **opts)


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def mods(e):
    return {k: int(v) for k, v in e._modules["items"].items()}


def run(rt, kind, cid="s1", **args):
    tick = rt.game.tick
    r = rt.act(cid, kind, args)
    if r.get("ok") is False:
        return r
    s = rt.status(cid)
    assert s["status"] != "running" and rt.game.tick == tick  # instant
    return s


def blocked(s, reason):
    assert s["status"] == "blocked" and s["reason"] == reason, s
    return s["report"]


def bad(r):
    assert r["ok"] is False and r["error"] == "bad_args", r
    return r["detail"]


# ------------------------------------------------------------------ inserter filters

def test_filter_inserter_whitelists_coal(np):
    e = ent(np, "fast-inserter", "inserter", 90, "inserter")
    s = run(np, "set_filters", unit_number=90, items=["coal"])
    assert s["status"] == "finished", s
    assert s["report"]["settings"] == {"filters": ["coal"], "filter_mode": "whitelist",
                                       "filter_slots": 5}
    assert e.get_filter(1).name == "coal"


def test_filters_replace_and_blacklist_and_clear(np):
    ent(np, "fast-inserter", "inserter", 90, "inserter")
    run(np, "set_filters", unit_number=90, items=["coal", "iron-plate"])
    s = run(np, "set_filters", cid="s2", unit_number=90, items=["copper-plate"], mode="blacklist")
    assert s["report"]["settings"]["filters"] == ["copper-plate"]
    assert s["report"]["settings"]["filter_mode"] == "blacklist"
    s = run(np, "set_filters", cid="s3", unit_number=90, items=[])
    assert "filters" not in s["report"]["settings"]
    s = run(np, "set_filters", cid="s4", unit_number=90, mode="whitelist")
    assert s["report"]["settings"]["filter_mode"] == "whitelist"


def test_filter_refusals(np):
    ent(np, "inserter", "inserter", 91, "inserter", slots=0)
    ent(np, "fast-inserter", "inserter", 90, "inserter", x=0, y=3)
    assert "no filter slots" in bad(run(np, "set_filters", unit_number=91, items=["coal"]))
    assert "not an item" in bad(run(np, "set_filters", cid="a", unit_number=90, items=["no-such"]))
    bad(run(np, "set_filters", cid="b", unit_number=90))
    bad(run(np, "set_filters", cid="c", unit_number=90, mode="grey"))
    bad(run(np, "set_filters", cid="d", unit_number=999, items=[]))


def test_too_many_filters(np):
    ent(np, "fast-inserter", "inserter", 90, "inserter", slots=1)
    assert "1 filter slots" in bad(run(np, "set_filters", unit_number=90,
                                       items=["coal", "iron-plate"]))


def test_filters_out_of_reach_from_remote_view_only_where_charted(np):
    e = ent(np, "fast-inserter", "inserter", 90, "inserter", x=40)
    np.world.uncharted["1,0"] = True
    r = blocked(run(np, "set_filters", unit_number=90, items=["coal"]), "uncharted")
    assert e.get_filter(1) is None and "remote view" in r["detail"]
    np.world.uncharted["1,0"] = None
    s = run(np, "set_filters", cid="s2", unit_number=90, items=["coal"])
    assert s["status"] == "finished" and s["report"]["remote"] is True, s
    assert e.get_filter(1).name == "coal"


# ------------------------------------------------------------------ storage chest filter

def test_storage_chest_filter(np):
    e = ent(np, "storage-chest", "logistic-container", 92, "logistic", mode="storage")
    s = run(np, "set_filters", unit_number=92, items=["iron-plate"])
    assert s["status"] == "finished", s
    assert s["report"]["settings"] == {"storage_filter": "iron-plate"}
    assert "one filter slot" in bad(run(np, "set_filters", cid="s2", unit_number=92,
                                        items=["coal", "iron-plate"]))
    run(np, "set_filters", cid="s3", unit_number=92, items=[])
    assert e.storage_filter is None


# ------------------------------------------------------------------ splitter

def test_splitter_priorities_and_filter(np):
    e = ent(np, "splitter", "splitter", 93, "splitter")
    s = run(np, "set_splitter", unit_number=93, input_priority="left", output_priority="right",
            filter="iron-plate")
    assert s["status"] == "finished", s
    assert e.splitter_input_priority == "left" and e.splitter_output_priority == "right"
    assert e.splitter_filter == "iron-plate"
    run(np, "set_splitter", cid="s2", unit_number=93, filter="", input_priority="none")
    assert e.splitter_filter is None and e.splitter_input_priority == "none"
    assert e.splitter_output_priority == "right"  # untouched
    assert "left, right or none" in bad(run(np, "set_splitter", cid="s3", unit_number=93,
                                            input_priority="up"))
    bad(run(np, "set_splitter", cid="s4", unit_number=93))
    bad(run(np, "set_splitter", cid="s5", unit_number=93, filter="no-such"))


def test_set_splitter_on_a_non_splitter(np):
    ent(np, "fast-inserter", "inserter", 90, "inserter")
    assert "not a splitter" in bad(run(np, "set_splitter", unit_number=90, filter="coal"))


# ------------------------------------------------------------------ requests

def test_requester_chest_request_read_back(np):
    e = ent(np, "requester-chest", "logistic-container", 94, "logistic", mode="requester")
    s = run(np, "set_requests", unit_number=94, requests=[
        {"item": "iron-plate", "count": 200}, {"item": "coal", "count": 50}],
        request_from_buffers=True)
    assert s["status"] == "finished", s
    st = s["report"]["settings"]
    assert st["requests"] == [{"item": "iron-plate", "count": 200}, {"item": "coal", "count": 50}]
    assert st["request_from_buffers"] is True and e.request_from_buffers is True
    s = run(np, "set_requests", cid="s2", unit_number=94, requests=[{"item": "coal", "count": 5}])
    assert s["report"]["settings"]["requests"] == [{"item": "coal", "count": 5}]  # replaced
    s = run(np, "set_requests", cid="s3", unit_number=94, requests=[])
    assert "requests" not in s["report"]["settings"]


def test_buffer_chest_requests_but_no_buffer_flag(np):
    ent(np, "buffer-chest", "logistic-container", 95, "logistic", mode="buffer")
    s = run(np, "set_requests", unit_number=95, requests=[{"item": "coal", "count": 5}])
    assert s["status"] == "finished", s
    assert "requester chest" in bad(run(np, "set_requests", cid="s2", unit_number=95,
                                        request_from_buffers=True))


def test_request_refusals(np):
    ent(np, "storage-chest", "logistic-container", 92, "logistic", mode="storage")
    ent(np, "requester-chest", "logistic-container", 94, "logistic", mode="requester", x=0, y=3)
    assert "not a requester" in bad(run(np, "set_requests", unit_number=92, requests=[]))
    for reqs in ([{"item": "coal", "count": 0}], [{"item": "coal", "count": 1.5}],
                 [{"item": "nope", "count": 1}],
                 [{"item": "coal", "count": 1}, {"item": "coal", "count": 2}]):
        bad(run(np, "set_requests", cid="x", unit_number=94, requests=reqs))
    bad(run(np, "set_requests", cid="y", unit_number=94))


# ------------------------------------------------------------------ modules

def test_speed_modules_into_an_assembler(np):
    a = ent(np, "assembling-machine-2", "assembling-machine", 80, "modules", half=1.2)
    give(np, speed_module=3)
    s = run(np, "insert_modules", unit_number=80, module="speed-module", count=2)
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["moved"] == {"speed-module": 2} and mods(a) == {"speed-module": 2}
    assert [x["index"] for x in r["slots"]] == [1, 2]
    assert r["settings"]["modules"] == {"speed-module": 2}
    assert r["settings"]["module_slots"] == 2 and r["settings"]["module_slots_free"] == 0
    assert inv(np) == {"speed-module": 1}  # conservation: 3 = 1 + 2


def test_insert_modules_refusals_change_nothing(np):
    a = ent(np, "assembling-machine-2", "assembling-machine", 80, "modules", half=1.2)
    give(np, speed_module=1, productivity_module=2)
    r = blocked(run(np, "insert_modules", unit_number=80, module="speed-module", count=2),
                "no_item")
    assert r["have"] == 1
    run(np, "insert_modules", cid="s2", unit_number=80, module="speed-module")
    r = blocked(run(np, "insert_modules", cid="s3", unit_number=80,
                    module="productivity-module", count=2), "slots_full")
    assert r["free"] == 1
    assert mods(a) == {"speed-module": 1} and inv(np) == {"productivity-module": 2}
    assert "not a module" in bad(run(np, "insert_modules", cid="s4", unit_number=80,
                                     module="coal"))
    bad(run(np, "insert_modules", cid="s5", unit_number=80, module="speed-module", count=0))


def test_productivity_refused_where_not_allowed(np):
    a = ent(np, "assembling-machine-2", "assembling-machine", 80, "modules", half=1.2)
    np.lua.execute("""
      world.recipes["transport-belt"] = {name = "transport-belt", ingredients = {},
        prototype = {allowed_effects = {productivity = false}}}
    """)
    a.recipe = "transport-belt"
    give(np, productivity_module=1)
    r = blocked(run(np, "insert_modules", unit_number=80, module="productivity-module"),
                "module_not_allowed")
    assert "transport-belt" in r["detail"] and "productivity" in r["detail"]
    assert mods(a) == {} and inv(np) == {"productivity-module": 1}


def test_beacon_takes_no_productivity(np):
    b = ent(np, "beacon", "beacon", 81, "modules", half=1.5,
            effects={"speed": True, "consumption": True, "productivity": False})
    give(np, productivity_module=1, speed_module=1)
    r = blocked(run(np, "insert_modules", unit_number=81, module="productivity-module"),
                "module_not_allowed")
    assert "beacon" in r["detail"]
    s = run(np, "insert_modules", cid="s2", unit_number=81, module="speed-module")
    assert s["status"] == "finished" and mods(b) == {"speed-module": 1}


def test_building_without_module_slots(np):
    ent(np, "stone-furnace", "furnace", 82, "none")  # no get_module_inventory
    give(np, speed_module=1)
    assert "no module slots" in bad(run(np, "insert_modules", unit_number=82,
                                        module="speed-module"))


def test_remove_modules_back_to_the_inventory(np):
    a = ent(np, "assembling-machine-2", "assembling-machine", 80, "modules", half=1.2)
    give(np, speed_module=1, productivity_module=1)
    run(np, "insert_modules", unit_number=80, module="speed-module")
    run(np, "insert_modules", cid="s2", unit_number=80, module="productivity-module")
    s = run(np, "remove_modules", cid="s3", unit_number=80, module="speed-module")
    assert s["report"]["moved"] == {"speed-module": 1} and mods(a) == {"productivity-module": 1}
    s = run(np, "remove_modules", cid="s4", unit_number=80)
    assert s["report"]["moved"] == {"productivity-module": 1} and mods(a) == {}
    assert inv(np) == {"speed-module": 1, "productivity-module": 1}
    blocked(run(np, "remove_modules", cid="s5", unit_number=80), "no_modules")


def test_remove_modules_needs_room(np):
    a = ent(np, "assembling-machine-2", "assembling-machine", 80, "modules", half=1.2)
    give(np, speed_module=1)
    run(np, "insert_modules", unit_number=80, module="speed-module")
    np.character.inventory.slots = 1
    give(np, coal=10)
    r = blocked(run(np, "remove_modules", cid="s2", unit_number=80), "inventory_full")
    assert r["slots_needed"] == 1 and mods(a) == {"speed-module": 1}


def test_the_entity_read_shows_settings(np):
    ent(np, "fast-inserter", "inserter", 90, "inserter")
    run(np, "set_filters", unit_number=90, items=["coal"])
    r = np.invoke("ap_entity", {"unit_number": 90})
    assert r["settings"]["filters"] == ["coal"]


def test_insert_modules_robots_remote_and_area(np):
    np.lua.execute("""
    defines.inventory.crafter_modules = 4
    defines.inventory.mining_drill_modules = 2
    defines.inventory.lab_modules = 3
    defines.inventory.beacon_modules = 1
    defines.inventory.agricultural_tower_modules = 5
    prototypes.entity["assembling-machine-2"] = {
      name = "assembling-machine-2", type = "assembling-machine", module_inventory_size = 2
    }
    """)
    s = np.world.new_surface("vulcanus", 3)
    np.game.surfaces["vulcanus"] = s
    np.lua.eval("""function(s)
      local orig = s.create_entity
      world.proxies = {}
      s.create_entity = function(spec)
        if spec.name == "item-request-proxy" then
          world.proxies[#world.proxies + 1] = spec
          spec.target.item_request_proxy = spec
          return {valid = true}
        end
        return orig(spec)
      end
    end""")(s)
    a = ent(np, "assembling-machine-2", "assembling-machine", 85, "modules", x=40, half=1.2)
    a.surface = s
    a.prototype.module_inventory_size = 2
    np.world.uncharted["1,0"] = True
    blocked(run(np, "insert_modules", cid="r1", unit_number=85, module="speed-module",
                robots=True, surface="vulcanus"), "uncharted")
    np.world.uncharted["1,0"] = None
    r = run(np, "insert_modules", cid="r2", unit_number=85, module="speed-module", count=2,
            robots=True, surface="vulcanus")
    assert r["status"] == "finished" and r["report"]["robots"] is True, r
    assert r["report"]["remote"] is True
    assert r["report"]["requested"] == {"speed-module": 2}
    assert len(np.world.proxies) == 1

    b = ent(np, "assembling-machine-2", "assembling-machine", 86, "modules", x=45, half=1.2)
    b.surface = s
    b.prototype.module_inventory_size = 2
    r_area = run(np, "insert_modules_area", cid="r3", x1=35, y1=-5, x2=50, y2=5,
                 module="speed-module", count=1, robots=True, surface="vulcanus")
    assert r_area["status"] == "finished", r_area
    assert r_area["report"]["robots"] is True and r_area["report"]["filled"] == 1
    assert r_area["report"]["used"] == 1 and r_area["report"]["skipped"] == {
        "already_requested": 1}

