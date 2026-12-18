"""actions/space.lua (rocket_silo, platform_create, platform_schedule, platform_requests,
landing_pad_requests, platform_build), scripts/space.lua (ap_rocket_silos, ap_platforms,
ap_landing_pad, the platform_trouble and rocket_ready alerts) and ghosts.lua's platform surface
against the fake world. The fake silo, platform, hub and schedule have the 2.1.25 API shapes
measured on the test server: LuaEntity rocket_silo_status / rocket_parts / send_to_orbit_automatically
/ launch_rocket{type}, the rocket cargo in get_inventory(rocket_silo_rocket), LuaForce.platforms /
create_space_platform{name, planet, starter_pack}, LuaSpacePlatform {index, name, state, hub,
surface, space_location, paused, get_schedule()}, hubs' and pads' get_logistic_sections()."""
import pytest

from conftest import RT, to_lua
from test_watch import events, settle, start

SETUP = r"""
defines.inventory.rocket_silo_rocket = 91
defines.inventory.hub_main = 92
defines.inventory.cargo_landing_pad_main = 93
defines.rocket_silo_status = { building_rocket = 2, rocket_ready = 13, doors_opening = 6 }
defines.cargo_destination = { orbit = 1, space_platform = 2, station = 3 }
defines.space_platform_state = { no_path = 0, no_schedule = 1, on_the_path = 2, paused = 3,
  waiting_for_starter_pack = 8, waiting_at_station = 6, waiting_for_departure = 7 }
prototypes.space_location = { nauvis = { name = "nauvis" }, vulcanus = { name = "vulcanus" },
                              gleba = { name = "gleba" } }
prototypes.fluid = { ["crude-oil"] = { name = "crude-oil" } }
prototypes.item["space-platform-starter-pack"] = { name = "space-platform-starter-pack",
                                                   stack_size = 1 }
prototypes.item["iron-plate"] = prototypes.item["iron-plate"] or { name = "iron-plate", stack_size = 100 }
prototypes.item["wooden-chest"] = prototypes.item["wooden-chest"] or { name = "wooden-chest", stack_size = 50 }
prototypes.tile = { ["space-platform-foundation"] = { name = "space-platform-foundation",
  items_to_place_this = { { name = "space-platform-foundation", count = 1 } } } }
prototypes.entity["wooden-chest"] = prototypes.entity["wooden-chest"] or { name = "wooden-chest",
  type = "container", collision_box = { left_top = { x = -0.35, y = -0.35 }, right_bottom = { x = 0.35, y = 0.35 } },
  items_to_place_this = { { name = "wooden-chest", count = 1 } } }

local force = world.force
local unlocked = { nauvis = true, vulcanus = true }
force.is_space_location_unlocked = function(n) return unlocked[n] == true end
force.recipes = { ["space-platform-starter-pack"] = { enabled = true } }
force.platforms = {}
force.create_space_platform = function(spec)
  local p = world.make_platform(spec.name or "Random", "waiting_for_starter_pack")
  p.planet = spec.planet
  return p
end
local next_index = 1

local function sections()
  local ls = { sections = {} }
  ls.add_section = function()
    local sec = { is_manual = true, active = true, filters = {}, slots = {}, filters_count = 0 }
    sec.set_slot = function(i, f) sec.slots[i] = f
      sec.filters = {} for _, s in pairs(sec.slots) do sec.filters[#sec.filters + 1] = { value = s.value, min = s.min } end
      sec.filters_count = #sec.filters end
    sec.clear_slot = function(i) sec.slots[i] = nil
      sec.filters = {} for _, s in pairs(sec.slots) do sec.filters[#sec.filters + 1] = { value = s.value, min = s.min } end
      sec.filters_count = #sec.filters end
    ls.sections[#ls.sections + 1] = sec
    return sec
  end
  return ls
end

local function with_hub(p, surface)
  local hub = world.add_entity({ name = "space-platform-hub", type = "space-platform-hub", x = 0, y = 0,
                                 unit_number = 900 + p.index, half = 3, inventories = {} })
  hub.surface = surface
  local main = world.new_inventory()
  main.slots = 10
  local ls = sections()
  local auto = ls.add_section()
  auto.is_manual = false
  hub.get_inventory = function(id) if id == defines.inventory.hub_main then return main end end
  hub.get_logistic_sections = function() return ls end
  hub.request_missing_construction_materials = true
  hub.providing_to_other_platforms = false
  hub.main = main
  p.hub = hub
  return hub
end

local function surface_for(p)
  local s = { name = "platform-" .. p.index, platform = p, ghosts = {}, thrusters = {} }
  s.find_entities_filtered = function(f)
    local t = type(f.type) == "table" and f.type[1] or f.type
    if t == "thruster" then return s.thrusters end
    if t == "entity-ghost" or t == "tile-ghost" then return s.ghosts end
    return {}
  end
  s.count_entities_filtered = function(f) return 0 end
  s.get_tile = function(x, y) return { name = (s.tiles and s.tiles[x .. "," .. y]) or "empty-space" } end
  s.can_place_entity = function(spec) s.checked = (s.checked or 0) + 1 return not s.refuse end
  s.create_entity = function(spec)
    local g = { valid = true, type = spec.name, ghost_name = spec.inner_name, position = spec.position,
                direction = spec.direction or 0, unit_number = 5000 + #s.ghosts,
                force = spec.force }
    g.ghost_prototype = { items_to_place_this = { { name = spec.inner_name, count = 1 } } }
    s.ghosts[#s.ghosts + 1] = g
    s.created = (s.created or 0) + 1
    return g
  end
  return s
end

function world.make_platform(name, state)
  local idx = next_index
  next_index = idx + 1
  local p = { valid = true, index = idx, name = name, state = defines.space_platform_state[state],
              paused = false, speed = 0, damaged_tiles = {}, force = force, completed_trips = 0 }
  local sch = { current = 1, records = {} }
  function sch.add_record(r)
    sch.records[#sch.records + 1] = { station = r.station, wait_conditions = r.wait_conditions,
                                      allows_unloading = r.allows_unloading, temporary = false }
  end
  function sch.clear_records() sch.records = {} sch.current = 1 end
  function sch.get_records() return sch.records end
  function sch.get_record_count() return #sch.records end
  function sch.go_to_station(i) sch.current = i end
  p.get_schedule = function() return sch end
  p.surface = surface_for(p)
  force.platforms[idx] = p
  return p
end

local function silo(unit, x, y, status, opts)
  opts = opts or {}
  local e = world.add_entity({ name = "rocket-silo", type = "rocket-silo", x = x, y = y,
                               unit_number = unit, half = 4.5 })
  e.rocket_silo_status = defines.rocket_silo_status[status]
  e.rocket_parts = opts.parts or 0
  e.send_to_orbit_automatically = opts.auto or false
  e.use_transitional_requests = false
  e.prototype.rocket_parts_required = 100
  local inv = world.new_inventory()
  inv.slots = opts.rocket == false and 0 or 1
  e.get_inventory = function(id) if id == defines.inventory.rocket_silo_rocket and opts.rocket ~= false then return inv end end
  e.rocket = opts.rocket ~= false and {} or nil
  e.insert = function(s) return inv.insert(s) end
  e.cargo = inv
  e.launches = {}
  e.launch_rocket = function(dest)
    e.launches[#e.launches + 1] = dest
    if opts.refuse then return false end
    e.rocket_silo_status = defines.rocket_silo_status.doors_opening
    for n in pairs(inv.items) do inv.items[n] = nil end
    return true
  end
  return e
end

local function pad(unit, x, y)
  local e = world.add_entity({ name = "cargo-landing-pad", type = "cargo-landing-pad", x = x, y = y,
                               unit_number = unit, half = 2 })
  local main = world.new_inventory()
  main.slots = 20
  local ls = sections()
  e.get_inventory = function(id) if id == defines.inventory.cargo_landing_pad_main then return main end end
  e.get_logistic_sections = function() return ls end
  e.main = main
  return e
end

local function ghost(p, kind, name, n, item)
  p.surface.ghosts[#p.surface.ghosts + 1] = { valid = true, type = kind, ghost_name = name,
    ghost_prototype = { items_to_place_this = { { name = item or name, count = n } } } }
end

local function platform(name, state) return world.make_platform(name, state) end

return { ghost = ghost, clear_ghosts = function(p) p.surface.ghosts = {} end,
         platform = platform, with_hub = with_hub, silo = silo, pad = pad, force = force,
         unlocked = unlocked,
         clear_thrusters = function(p) p.surface.thrusters = {} end,
         thruster = function(p, fuel, ox)
           p.surface.thrusters[#p.surface.thrusters + 1] = { valid = true,
             get_fluid_contents = function() return { ["thruster-fuel"] = fuel, ["thruster-oxidizer"] = ox } end }
         end }
"""


@pytest.fixture
def sp():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "space", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    rt.fake = rt.lua.execute(SETUP)
    return rt


def py(rt, v):
    return rt.m.to_py(v)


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
    return s


def bad(s):
    assert s.get("error") == "bad_args" or s.get("ok") is False, s
    return str(s)


def mk(rt, fn, *a):
    return getattr(rt.fake, fn)(*a)


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def have(rt, name):
    return int(rt.character.inventory.get_item_count(name))


# ------------------------------------------------------------------ reads

def test_silos_read_shows_status_parts_cargo(sp):
    s = mk(sp, "silo", 70, 20, 20, "rocket_ready", to_lua(sp.lua, {"parts": 0}))
    s.cargo["items"]["iron-plate"] = 100
    r = sp.invoke("ap_rocket_silos", {})
    assert r["count"] == 1
    row = r["silos"][0]
    assert row["unit_number"] == 70 and row["status"] == "rocket_ready" and row["rocket_ready"]
    assert row["parts_needed"] == 100 and row["auto_launch"] is False
    assert row["cargo"] == {"iron-plate": 100} and row["cargo_slots"] == 1


def test_platforms_read_lists_state_route_hub_thrusters_ghosts(sp):
    p = mk(sp, "platform", "Alpha", "on_the_path")
    hub = mk(sp, "with_hub", p, p.surface)
    hub.main["items"]["space-platform-foundation"] = 10
    p.space_connection = {"name": "nauvis-vulcanus", "length": 15000,
                          "from": {"name": "nauvis"}, "to": {"name": "vulcanus"}}
    p.distance, p.speed = 0.25, 2.8
    mk(sp, "thruster", p, 100, 100)
    mk(sp, "thruster", p, 0, 100)
    p.get_schedule().add_record(to_lua(sp.lua, {"station": "vulcanus", "wait_conditions": {}}))
    sp.fake.ghost(p, "entity-ghost", "wooden-chest", 2)
    q = mk(sp, "platform", "Beta", "waiting_for_starter_pack")
    r = py(sp, sp.invoke("ap_platforms", {"full": True}))
    assert r["count"] == 2 and "vulcanus" in r["locations"] and "gleba" not in r["locations"]
    a = r["platforms"][0]
    assert a["name"] == "Alpha" and a["state"] == "on_the_path" and a["speed"] == 2.8
    assert a["route"]["from"] == "nauvis" and a["route"]["to"] == "vulcanus"
    assert a["route"]["progress"] == 0.25 and a["destination"] == "vulcanus"
    assert a["hub"]["items"] == {"space-platform-foundation": 10}
    assert a["hub"]["requests"] in ([], {}) and a["thrusters"]["count"] == 2
    assert a["thrusters"]["fuelled"] == 1
    assert a["ghosts"]["count"] == 1 and a["ghosts"]["missing"] == {"wooden-chest": 2}
    assert r["platforms"][1]["state"] == "waiting_for_starter_pack" and "hub" not in r["platforms"][1]
    one = py(sp, sp.invoke("ap_platforms", {"name": "Beta"}))
    assert [x["name"] for x in one["platforms"]] == ["Beta"]
    assert sp.invoke("ap_platforms", {"limit": 0})["ok"] is False
    assert sp.invoke("ap_platforms", {"start": 0})["ok"] is False
    assert sp.invoke("ap_platforms", {"full": 1})["ok"] is False
    lines = py(sp, sp.invoke("ap_platforms", {}))["platforms"]
    assert lines == [
        "#1 Alpha: on_the_path nauvis->vulcanus 25%; thrusters 1/2 fuelled; "
        "trouble: ghosts 1 (hub lacks wooden-chest x2)",
        "#2 Beta: waiting_for_starter_pack"], lines


def test_platforms_read_pages_short_lines(sp):
    for i in range(25):
        mk(sp, "platform", f"P{i:02}", "waiting_for_starter_pack")
    r = py(sp, sp.invoke("ap_platforms", {}))
    assert r["count"] == 25 and len(r["platforms"]) == 20 and r["next_start"] == 21
    r = py(sp, sp.invoke("ap_platforms", {"start": 21}))
    assert len(r["platforms"]) == 5 and "next_start" not in r
    assert r["platforms"][0].startswith("#21 P20: ")
    r = py(sp, sp.invoke("ap_platforms", {"full": True, "start": 11}))
    assert len(r["platforms"]) == 10 and r["platforms"][0]["name"] == "P10"
    assert r["next_start"] == 21


def test_landing_pad_read(sp):
    e = mk(sp, "pad", 60, -20, 20)
    e.main["items"]["coal"] = 30
    r = py(sp, sp.invoke("ap_landing_pad", {}))
    assert r["count"] == 1 and r["pads"][0]["items"] == {"coal": 30}
    assert r["pads"][0]["requests"] in ([], {})


# ------------------------------------------------------------------ rocket_silo

def test_silo_settings_load_launch(sp):
    s = mk(sp, "silo", 70, 5, 0, "rocket_ready")
    give(sp, "iron-plate", 300)
    r = run(sp, "rocket_silo", unit_number=70, auto_launch=True, transitional_requests=True,
            load=[{"item": "iron-plate", "count": 100}])
    assert r["status"] == "finished", r
    assert s.send_to_orbit_automatically is True and s.use_transitional_requests is True
    assert s.cargo["items"]["iron-plate"] == 100 and have(sp, "iron-plate") == 200
    assert r["report"]["loaded"] == {"iron-plate": 100}
    r = run(sp, "rocket_silo", cid="s2", unit_number=70, launch=True)
    assert r["status"] == "finished" and r["report"]["launched"]["cargo"] == {"iron-plate": 100}
    assert py(sp, s.launches)[0] == {"type": 1}
    r = run(sp, "rocket_silo", cid="s3", unit_number=70, launch=True)
    blocked(r, "not_ready")
    assert r["report"]["silo"]["status"] == "doors_opening"


def test_silo_launch_refused_and_unload(sp):
    s = mk(sp, "silo", 70, 5, 0, "rocket_ready", to_lua(sp.lua, {"refuse": True}))
    s.cargo["items"]["iron-plate"] = 5
    blocked(run(sp, "rocket_silo", unit_number=70, launch=True), "launch_refused")
    r = run(sp, "rocket_silo", cid="s2", unit_number=70, unload=True)
    assert r["status"] == "finished" and have(sp, "iron-plate") == 5 and not s.cargo["items"]["iron-plate"]
    assert r["report"]["unloaded"] == {"iron-plate": 5}


def test_silo_without_a_rocket_has_no_cargo_slot(sp):
    mk(sp, "silo", 70, 5, 0, "building_rocket", to_lua(sp.lua, {"rocket": False}))
    give(sp, "iron-plate", 5)
    blocked(run(sp, "rocket_silo", unit_number=70, load=[{"item": "iron-plate", "count": 5}]),
            "not_ready")
    assert have(sp, "iron-plate") == 5
    blocked(run(sp, "rocket_silo", cid="s2", unit_number=70, unload=True), "no_cargo")


def test_silo_refusals(sp):
    mk(sp, "silo", 70, 5, 0, "rocket_ready")
    mk(sp, "silo", 71, 300, 0, "rocket_ready")
    bad(run(sp, "rocket_silo", unit_number=70))
    bad(run(sp, "rocket_silo", unit_number=70, launch="yes"))
    bad(run(sp, "rocket_silo", unit_number=999, launch=True))
    blocked(run(sp, "rocket_silo", cid="s2", unit_number=71, launch=True), "out_of_reach")
    bad(run(sp, "rocket_silo", cid="s3", unit_number=70, load=[{"item": "nothing", "count": 1}]))


# ------------------------------------------------------------------ platforms

def test_platform_create(sp):
    r = run(sp, "platform_create", planet="nauvis", name="Alpha")
    assert r["status"] == "finished", r
    assert r["report"]["platform"]["name"] == "Alpha" and "launch a rocket" in r["report"]["platform"]["note"]
    bad(run(sp, "platform_create", cid="s2", planet="nauvis", name="Alpha"))
    bad(run(sp, "platform_create", cid="s3", planet="mars"))
    blocked(run(sp, "platform_create", cid="s4", planet="gleba"), "locked")
    sp.fake.force.recipes["space-platform-starter-pack"]["enabled"] = False
    blocked(run(sp, "platform_create", cid="s5", planet="nauvis"), "locked")


def test_platform_schedule(sp):
    p = mk(sp, "platform", "Alpha", "no_schedule")
    r = run(sp, "platform_schedule", platform="Alpha", records=[
        {"station": "vulcanus", "wait": [{"type": "time", "seconds": 10},
                                         {"type": "item_count", "item": "iron-plate",
                                          "comparator": ">=", "count": 5, "compare": "or"}]},
        {"station": "nauvis", "unload": False}], go_to=2, paused=True)
    assert r["status"] == "finished", r
    recs = r["report"]["platform"]["schedule"]
    assert [x["station"] for x in recs["records"]] == ["vulcanus", "nauvis"] and recs["current"] == 2
    assert recs["records"][0]["wait"][0] == {"type": "time", "compare": "and", "seconds": 10}
    w = recs["records"][0]["wait"][1]
    assert w["compare"] == "or" and w["item"] == "iron-plate" and w["count"] == 5
    assert w["comparator"] == "≥"
    assert recs["records"][1]["unload"] is False and p.paused is True
    r = run(sp, "platform_schedule", cid="s2", platform=1, records=[])
    assert r["report"]["platform"]["schedule"]["records"] in ([], {})


def test_platform_schedule_refusals(sp):
    mk(sp, "platform", "Alpha", "no_schedule")
    bad(run(sp, "platform_schedule", platform="Nope", records=[]))
    bad(run(sp, "platform_schedule", platform="Alpha"))
    bad(run(sp, "platform_schedule", platform="Alpha", records=[{"station": "gleba"}]))
    bad(run(sp, "platform_schedule", platform="Alpha", records=[{"station": "mars"}]))
    bad(run(sp, "platform_schedule", platform="Alpha", records=[{"station": "nauvis",
                                                                 "wait": [{"type": "dance"}]}]))
    bad(run(sp, "platform_schedule", platform="Alpha", records=[{"station": "nauvis"}], go_to=3))
    assert py(sp, sp.fake.force.platforms[1].get_schedule().get_records()) in ([], {})


def test_platform_requests_and_pad_requests(sp):
    p = mk(sp, "platform", "Alpha", "paused")
    hub = mk(sp, "with_hub", p, p.surface)
    r = run(sp, "platform_requests", platform="Alpha",
            requests=[{"item": "iron-plate", "count": 50}], construction_requests=False)
    assert r["status"] == "finished", r
    assert r["report"]["platform"]["hub"]["requests"] == [{"item": "iron-plate", "count": 50}]
    assert hub.request_missing_construction_materials is False
    r = run(sp, "platform_requests", cid="s2", platform=1, requests=[])
    assert r["report"]["platform"]["hub"]["requests"] in ([], {})
    bad(run(sp, "platform_requests", cid="s3", platform=1))
    bad(run(sp, "platform_requests", cid="s4", platform=1, requests=[{"item": "iron-plate", "count": 0}]))
    q = mk(sp, "platform", "Beta", "waiting_for_starter_pack")
    blocked(run(sp, "platform_requests", cid="s5", platform="Beta", requests=[]), "no_surface")
    e = mk(sp, "pad", 60, 5, 5)
    r = run(sp, "landing_pad_requests", cid="s6", unit_number=60,
            requests=[{"item": "iron-plate", "count": 10}])
    assert r["status"] == "finished" and r["report"]["requests"] == [{"item": "iron-plate", "count": 10}]
    r = run(sp, "landing_pad_requests", cid="s7", unit_number=60, requests=[{"item": "coal", "count": 1}])
    assert r["report"]["requests"] == [{"item": "coal", "count": 1}]
    bad(run(sp, "landing_pad_requests", cid="s8", unit_number=70, requests=[]))
    far = mk(sp, "pad", 61, 300, 5)
    sp.world.uncharted["9,0"] = True
    blocked(run(sp, "landing_pad_requests", cid="s9", unit_number=61, requests=[]), "uncharted")
    sp.world.uncharted["9,0"] = None
    r = run(sp, "landing_pad_requests", cid="s10", unit_number=61,
            requests=[{"item": "coal", "count": 2}])
    assert r["status"] == "finished" and r["report"]["remote"] is True
    assert r["report"]["requests"] == [{"item": "coal", "count": 2}]
    far_silo = mk(sp, "silo", 72, 300, 5)
    r_silo = run(sp, "rocket_silo", cid="s11", unit_number=72, auto_launch=True)
    assert r_silo["status"] == "finished" and r_silo["report"]["remote"] is True
    assert far_silo.send_to_orbit_automatically is True


def test_platform_build_places_ghosts_on_the_platform_surface(sp):
    p = mk(sp, "platform", "Alpha", "paused")
    mk(sp, "with_hub", p, p.surface)
    surf = p.surface
    before = len(sp.world.entities)
    r = run(sp, "platform_build", platform="Alpha",
            tiles=[{"x1": 5, "y1": 0, "x2": 7, "y2": 2}],
            entities=[{"name": "wooden-chest", "x": 1, "y": 1}])
    assert r["status"] == "finished", r
    rep = r["report"]
    assert rep["tiles"]["placed"] == 4 and rep["tiles"]["refused"] == 0
    assert len(rep["ghosts"]) == 1 and rep["ghosts"][0]["name"] == "wooden-chest"
    assert int(surf.created) == 5 and len(sp.world.entities) == before  # nothing on the player's surface
    assert rep["platform"]["ghosts"]["tiles"] == 4


def test_platform_build_refusals(sp):
    p = mk(sp, "platform", "Alpha", "paused")
    mk(sp, "with_hub", p, p.surface)
    p.surface.refuse = True
    r = run(sp, "platform_build", platform="Alpha", tiles=[{"x": 50, "y": 50}])
    blocked(r, "cannot_place")
    assert r["report"]["tiles"]["refused"] == 1 and int(p.surface.created or 0) == 0
    bad(run(sp, "platform_build", cid="s2", platform="Alpha"))
    bad(run(sp, "platform_build", cid="s3", platform="Alpha", tiles=[{"x": 1, "y": 1, "tile": "lava"}]))
    bad(run(sp, "platform_build", cid="s4", platform="Alpha", entities=[{"name": "nope", "x": 1, "y": 1}]))
    q = mk(sp, "platform", "Beta", "waiting_for_starter_pack")
    q.hub = None
    blocked(run(sp, "platform_build", cid="s5", platform="Beta", tiles=[{"x": 1, "y": 1}]), "no_surface")


# ------------------------------------------------------------------ alerts

def trouble(rt, n=3):
    out = []
    for _ in range(n):
        settle(rt, 600)
        out += events(rt, "platform_trouble")
    return out


def test_rocket_ready_once_until_launched(sp):
    start(sp)
    s = mk(sp, "silo", 70, 5, 0, "building_rocket")
    settle(sp, 700)
    assert events(sp, "rocket_ready") == []
    s.rocket_silo_status = sp.lua.globals().defines.rocket_silo_status.rocket_ready
    s.cargo["items"]["iron-plate"] = 7
    settle(sp, 700)
    ev = events(sp, "rocket_ready")
    assert len(ev) == 1 and ev[0]["silos"][0]["unit_number"] == 70
    assert ev[0]["silos"][0]["cargo"] == {"iron-plate": 7}
    settle(sp, 1300)
    assert events(sp, "rocket_ready") == []
    settle(sp, 18000)
    assert len(events(sp, "rocket_ready")) == 1  # the reminder
    s.send_to_orbit_automatically = True
    settle(sp, 18000)
    assert events(sp, "rocket_ready") == []


def test_platform_trouble_hull_fuel_and_stuck(sp):
    start(sp)
    p = mk(sp, "platform", "Alpha", "on_the_path")
    mk(sp, "with_hub", p, p.surface)
    mk(sp, "thruster", p, 0, 0)
    p.get_schedule().add_record(to_lua(sp.lua, {"station": "vulcanus", "wait_conditions": {}}))
    p.damaged_tiles = to_lua(sp.lua, [{"position": {"x": 1, "y": 1}}])
    ev = trouble(sp, 3)
    assert len(ev) == 1 and ev[0]["count"] == 1
    row = ev[0]["platforms"][0]
    reasons = {t["reason"] for t in row["trouble"]}
    assert reasons == {"hull_damaged", "out_of_fuel"}
    assert row["name"] == "Alpha" and "damaged" in [t["detail"] for t in row["trouble"] if t["reason"] == "hull_damaged"][0]
    assert trouble(sp, 2) == []                       # not again at once
    p.damaged_tiles = to_lua(sp.lua, [])
    sp.fake.clear_thrusters(p)
    sp.fake.thruster(p, 5, 5)
    assert trouble(sp, 3) == []                       # cleared; a platform that does not move is stuck
    settle(sp, 10800)
    ev = trouble(sp, 2)
    assert ev and {t["reason"] for t in ev[0]["platforms"][0]["trouble"]} == {"schedule_stuck"}


def test_platform_trouble_ghosts_unbuilt_names_missing_items(sp):
    start(sp)
    p = mk(sp, "platform", "Alpha", "paused")
    hub = mk(sp, "with_hub", p, p.surface)
    sp.fake.ghost(p, "tile-ghost", "space-platform-foundation", 1)
    assert trouble(sp, 5) == []                       # 5 minutes first
    settle(sp, 18000)
    ev = trouble(sp, 2)
    assert len(ev) == 1
    t = ev[0]["platforms"][0]["trouble"][0]
    assert t["reason"] == "ghosts_unbuilt" and "space-platform-foundation x1" in t["detail"]
    sp.fake.clear_ghosts(p)
    assert trouble(sp, 3) == []


def test_a_platform_waiting_for_its_pack_or_a_quiet_one_raises_nothing(sp):
    start(sp)
    mk(sp, "platform", "Beta", "waiting_for_starter_pack")
    p = mk(sp, "platform", "Alpha", "waiting_at_station")
    mk(sp, "with_hub", p, p.surface)
    assert trouble(sp, 4) == []


def test_a_starter_pack_launches_to_the_platform_waiting_for_it(sp):
    s = mk(sp, "silo", 70, 5, 0, "rocket_ready")
    q = mk(sp, "platform", "Beta", "waiting_for_starter_pack")
    s.cargo["items"]["space-platform-starter-pack"] = 1
    r = run(sp, "rocket_silo", unit_number=70, launch=True)
    assert r["status"] == "finished", r
    d = s.launches[1]
    assert d["type"] == 2 and d["space_platform"].name == "Beta"
    mk(sp, "platform", "Gamma", "waiting_for_starter_pack")
    s.rocket_silo_status = sp.lua.globals().defines.rocket_silo_status.rocket_ready
    s.cargo["items"]["space-platform-starter-pack"] = 1
    run(sp, "rocket_silo", cid="s2", unit_number=70, launch=True)
    assert s.launches[2]["type"] == 1                   # two wait: to orbit unless named
    s.rocket_silo_status = sp.lua.globals().defines.rocket_silo_status.rocket_ready
    s.cargo["items"]["space-platform-starter-pack"] = 1
    run(sp, "rocket_silo", cid="s3", unit_number=70, launch=True, platform="Gamma")
    assert s.launches[3]["space_platform"].name == "Gamma"
    s.rocket_silo_status = sp.lua.globals().defines.rocket_silo_status.rocket_ready
    bad(run(sp, "rocket_silo", cid="s4", unit_number=70, launch=True, platform="Nope"))


def test_cargo_goes_to_the_named_platforms_hub(sp):
    s = mk(sp, "silo", 70, 5, 0, "rocket_ready")
    p = mk(sp, "platform", "Alpha", "paused")
    hub = mk(sp, "with_hub", p, p.surface)
    s.cargo["items"]["iron-plate"] = 5
    r = run(sp, "rocket_silo", unit_number=70, launch=True, platform="Alpha")
    assert r["status"] == "finished", r
    d = s.launches[1]
    assert d["type"] == 3 and d["station"].unit_number == hub.unit_number
