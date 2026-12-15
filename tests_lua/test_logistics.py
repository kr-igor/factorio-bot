"""logistics.lua: the network {logistics | targets | ready} reads, the target stock, the four
alerts (logistics_short, robots_short, storage_full, coverage_gap) and their debounce, the
robot-ready verdict, and the sweep's bounded cost, against the fake world with
test_construction's logistic networks."""
import json

from conftest import to_lua
from test_construction import ghost, net, setup
from test_watch import events, settle, start

KIT = """
prototypes.item["repair-pack"] = { name = "repair-pack", stack_size = 100 }
prototypes.item["transport-belt"] = prototypes.item["transport-belt"] or { name = "transport-belt", stack_size = 100 }
-- a requester / buffer / storage chest, a roboport with a charging queue
function world.chest(x, y, mode, unit, requests, contents)
  local e = world.add_entity({ name = mode .. "-chest", type = "logistic-container", x = x, y = y,
                               unit_number = unit })
  e.prototype.logistic_mode = mode
  e.contents = contents or {}
  e.get_item_count = function(n) return e.contents[n] or 0 end
  local filters = {}
  for _, r in ipairs(requests or {}) do
    filters[#filters + 1] = { value = { name = r[1] }, min = r[2] }
  end
  e.get_logistic_sections = function() return { sections = { { filters = filters } } } end
  return e
end
function world.storage_chest(x, y, unit, slots, used, net_id)
  local e = world.add_entity({ name = "storage-chest", type = "logistic-container", x = x, y = y,
                               unit_number = unit })
  e.prototype.logistic_mode = "storage"
  local inv = world.new_inventory()
  inv.slots = slots
  inv.count_empty_stacks = function() return slots - used end
  e.get_inventory = function() return inv end
  e.logistic_network = { network_id = net_id }
  return e
end
function world.port(x, y, unit, waiting)
  local e = world.add_entity({ name = "roboport", type = "roboport", x = x, y = y,
                               unit_number = unit })
  e.logistic_cell = { to_charge_robot_count = waiting or 0 }
  return e
end
function world.building(name, x, y, unit)
  return world.add_entity({ name = name, type = "assembling-machine", x = x, y = y,
                            unit_number = unit })
end
"""

SWEEP = 1800  # logistics.CHECK_TICKS


def die(rt, name, type_, x, y, unit, ghost=None, force=None):
    """A building of `force` (default the player's) destroyed by the enemy: on_entity_died with
    it still there, then on_post_entity_died, whose force is the killer's."""
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit)
    if force is not None:
        e.force = force
    rt.m.fire("on_entity_died", entity=e)
    e.valid = False
    proto = rt.lua.table_from({"name": name, "type": type_})
    extra = {"ghost": ghost} if ghost is not None else {}
    rt.m.fire("on_post_entity_died", force=rt.lua.table_from({"name": "enemy"}), prototype=proto,
              position={"x": x, "y": y}, surface_index=1, unit_number=unit, **extra)


def kit(rt):
    setup(rt)
    rt.lua.execute(KIT)
    world = rt.world

    class W:
        def __getattr__(self, name):
            f = getattr(world, name)
            return lambda *a: f(*(to_lua(rt.lua, x) for x in a))
    rt.kit = W()
    return rt


def read(rt, **args):
    r = rt.invoke("ap_network", {"logistics": True, **args})
    assert r["ok"] is True, r
    return r


def lst(v):
    return [] if v in ([], {}, None) else v


def swept(rt, n=1):
    for _ in range(n):
        settle(rt, SWEEP)


def collect(rt, ticks, kind):
    out = []
    step = 900
    for _ in range(ticks // step):
        settle(rt, step)
        out += events(rt, kind)
    return out


# ------------------------------------------------------------------ the read

def test_logistics_read_reports_unfilled_requests_gaps_congestion_and_storage(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=10, available=4, logistic=5)
    rt.kit.port(0, 0, 900, 12)                                  # congested: 12 waiting
    rt.kit.chest(5, 5, "requester", 901, [("iron-plate", 100), ("copper-plate", 50)],
                   {"iron-plate": 30, "copper-plate": 50})       # iron short, copper filled
    rt.kit.chest(6, 5, "buffer", 902, [("repair-pack", 20)], {})
    rt.kit.storage_chest(8, 8, 903, 48, 40, 1)
    rt.kit.building("assembling-machine-1", 10, 10, 904)        # covered
    rt.kit.building("assembling-machine-1", 200, 200, 905)      # outside: one site of two
    rt.kit.building("assembling-machine-1", 236, 200, 906)
    rt.kit.building("assembling-machine-1", 600, 600, 907)      # another site
    rt.add_entity(name="transport-belt", type="transport-belt", x=400, y=400)  # a link: no site
    ghost(rt, "stone-furnace", 3, 3)                               # a job in coverage
    swept(rt, 2)
    r = read(rt)
    print(json.dumps(r))
    assert r["roboports"] == 1 and r["construction"] == {"available": 4, "total": 10}
    assert r["jobs"] == 1
    unf = {(u["unit_number"], u["item"]): u for u in r["unfilled"]}
    assert set(unf) == {(901, "iron-plate"), (902, "repair-pack")}
    assert unf[(901, "iron-plate")]["have"] == 30 and unf[(901, "iron-plate")]["want"] == 100
    assert r["congestion"]["congested"] == 1 and r["congestion"]["waiting_to_charge"] == 12
    assert r["congestion"]["worst"][0]["waiting"] == 12
    [s] = r["storage"]
    assert s == {"network": 1, "slots": 48, "free": 8, "used_pct": 83}
    cov = r["coverage"]
    assert cov["uncovered"] == 3 and len(cov["gaps"]) == 2
    big = cov["gaps"][0]
    assert big["buildings"] == 2 and big["names"] == ["assembling-machine-1"]
    assert (big["x1"], big["x2"]) == (192, 256) and big["place"] == {"x": 224, "y": 208}


def test_targets_are_set_read_and_cleared(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2, items={"repair-pack": 30, "transport-belt": 500})
    r = rt.invoke("ap_network", {"targets": {"repair-pack": 100, "transport-belt": 200}})
    assert r["ok"] is True, r
    t = {x["item"]: x for x in r["targets"]}
    assert t["repair-pack"] == {"item": "repair-pack", "have": 30, "want": 100, "short": 70}
    assert "short" not in t["transport-belt"] and t["transport-belt"]["have"] == 500
    assert r["targets"][0]["item"] == "repair-pack"               # short first
    assert len(read(rt)["targets"]) == 2                           # kept
    assert rt.invoke("ap_network", {"targets": {"nope": 1}})["error"] == "bad_args"
    assert rt.invoke("ap_network", {"targets": {"repair-pack": -1}})["error"] == "bad_args"
    assert rt.invoke("ap_network", {"targets": {"repair-pack": 1}, "x": 1, "y": 1})["error"] == \
        "bad_args"
    assert rt.invoke("ap_network", {"targets": {"repair-pack": 1}, "ready": True})["error"] == \
        "bad_args"
    r = rt.invoke("ap_network", {"targets": {}})
    assert lst(r["targets"]) == []


# ------------------------------------------------------------------ alerts and their debounce

def test_target_shortfall_alerts_once_then_again_after_it_was_met(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2, items={"repair-pack": 10})
    rt.invoke("ap_network", {"targets": {"repair-pack": 50}})
    assert collect(rt, 3600, "logistics_short") == []              # not 2 minutes yet
    ev = collect(rt, 5400, "logistics_short")
    assert len(ev) == 1, ev
    [it] = ev[0]["items"]
    assert it["item"] == "repair-pack" and it["kind"] == "target"
    assert it["have"] == 10 and it["want"] == 50 and it["minutes"] >= 2
    assert collect(rt, 9000, "logistics_short") == []              # debounced
    rt.lua.execute("world.nets[1].contents['repair-pack'] = 60")
    assert collect(rt, 3600, "logistics_short") == []              # met: rearmed
    rt.lua.execute("world.nets[1].contents['repair-pack'] = 5")
    assert len(collect(rt, 9000, "logistics_short")) == 1


def test_an_old_unfilled_request_alerts(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2, logistic=3)
    rt.kit.chest(5, 5, "requester", 901, [("iron-plate", 100)], {"iron-plate": 10})
    assert collect(rt, 9000, "logistics_short") == []
    ev = collect(rt, 14400, "logistics_short")
    assert len(ev) == 1
    [it] = ev[0]["items"]
    assert it["kind"] == "request" and it["chests"] == 1 and it["want"] == 100
    assert it["place"] == {"x": 5, "y": 5}


def test_coverage_gap_waits_five_minutes_and_says_when_the_site_was_hit(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2)
    rt.kit.building("assembling-machine-1", 200, 200, 905)
    assert collect(rt, 9000, "coverage_gap") == []
    # a building of the site died (its ghost is what robots would rebuild)
    die(rt, "assembling-machine-1", "assembling-machine", 202, 201, 907)
    ev = collect(rt, 14400, "coverage_gap")
    assert len(ev) == 1, ev
    [s] = ev[0]["sites"]
    assert s["buildings"] == 1 and s["attacked"] is True and ev[0]["roboports"] == 1
    assert collect(rt, 9000, "coverage_gap") == []                 # debounced
    rt.kit.building("assembling-machine-1", 600, 600, 906)       # a new site: news
    assert len(collect(rt, 23400, "coverage_gap")) == 1


def test_no_coverage_gap_without_any_roboport(rt):
    start(rt)
    kit(rt)
    rt.kit.building("assembling-machine-1", 200, 200, 905)
    assert collect(rt, 27000, "coverage_gap") == []


def test_robots_short_on_a_congested_queue_after_two_sweeps_once(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=10)
    port = rt.kit.port(0, 0, 900, 15)
    ev = collect(rt, 9000, "robots_short")
    assert len(ev) == 1, ev
    e = ev[0]
    assert "congested" in e["reasons"] and e["congested"] == 1 and e["waiting_to_charge"] == 15
    assert collect(rt, 9000, "robots_short") == []
    port.logistic_cell.to_charge_robot_count = 0
    assert collect(rt, 5400, "robots_short") == []


def test_robots_short_when_jobs_far_exceed_the_robots(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2)
    for i in range(60):
        ghost(rt, "stone-furnace", 4 + (i % 10) * 2, 4 + (i // 10) * 2)
    ev = collect(rt, 9000, "robots_short")
    assert len(ev) == 1 and ev[0]["reasons"] == ["jobs"] and ev[0]["jobs"] == 60


def test_storage_full_fires_once_and_rearms_under_eighty_percent(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=2)
    rt.kit.storage_chest(8, 8, 903, 100, 95, 1)
    rt.lua.execute("""
      function set_used(u)
        for _, e in ipairs(world.entities) do
          if e.unit_number == 903 then e.get_inventory().count_empty_stacks = function() return 100 - u end end
        end
      end""")
    ev = collect(rt, 3600, "storage_full")
    assert len(ev) == 1 and ev[0]["networks"][0]["used_pct"] == 95
    rt.lua.eval("set_used")(85)                                    # between: still full, quiet
    assert collect(rt, 5400, "storage_full") == []
    rt.lua.eval("set_used")(50)
    assert collect(rt, 3600, "storage_full") == []
    rt.lua.eval("set_used")(92)
    assert len(collect(rt, 3600, "storage_full")) == 1


# ------------------------------------------------------------------ rebuild

def test_destroyed_buildings_are_tracked_until_rebuilt(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=3, items={})
    ghost(rt, "stone-furnace", 5, 5)
    g = rt.lua.eval("(function() for _, e in ipairs(world.entities) do "
                    "if e.type == 'entity-ghost' then return e end end end)()")
    die(rt, "stone-furnace", "furnace", 5, 5, 908, ghost=g)
    r = read(rt)["rebuild"]
    assert r["pending"] == 1 and r["blocked"]["missing_items"] == {"stone-furnace": 1}
    assert r["places"][0]["reason"] == "missing_items"
    g.valid = False                                                # robots built it
    rt.add_entity(name="stone-furnace", type="furnace", x=5, y=5)
    r = read(rt)["rebuild"]
    assert r["pending"] == 0 and r["rebuilt"] == 1 and "blocked" not in r


def test_enemy_deaths_are_not_tracked(rt):
    start(rt)
    kit(rt)
    die(rt, "biter-spawner", "unit-spawner", 5, 5, 909,
        force=rt.lua.table_from({"name": "enemy"}))
    r = read(rt)["rebuild"]
    assert r["pending"] == 0 and r["lost"] == 0


# ------------------------------------------------------------------ robot-ready

def view(**kw):
    v = {"surface": "nauvis", "roboports": 4, "construction": {"available": 20, "total": 20},
         "jobs": 0, "targets": [{"item": "repair-pack", "have": 200, "want": 100}],
         "coverage": {"buildings": 300, "uncovered": 0, "gaps": []}, "unfilled": [],
         "congestion": {"waiting_to_charge": 0, "congested": 0, "worst": []},
         "storage": [{"network": 1, "slots": 100, "free": 60, "used_pct": 40}],
         "rebuild": {"pending": 0, "rebuilt": 2, "lost": 0, "ghosts_on_death": True}}
    v.update(kw)
    return v


HOLDS = {"outgunned": 0, "marginal": 0, "sites_total": 3, "spawners_charted": 12,
         "sites": [{"verdict": "holds", "in_30_min": {"verdict": "holds"}}]}


def verdict(require_mod, rt, v, d):
    lg = require_mod("scripts.logistics")
    out = lg.verdict(v, d)
    return rt.to_py(out) if hasattr(rt, "to_py") else out


def py(lua_table):
    if lua_table is None or isinstance(lua_table, (int, float, str, bool)):
        return lua_table
    keys = list(lua_table.keys())
    if keys and all(isinstance(k, int) for k in keys):
        return [py(lua_table[k]) for k in sorted(keys)]
    return {k: py(lua_table[k]) for k in keys}


def test_verdict_ready_when_everything_holds(require_mod):
    lg = require_mod("scripts.logistics")
    out = py(lg.verdict(view(), HOLDS))
    assert out["ready"] is True and out.get("reasons") in (None, [], {})


def test_verdict_names_every_reason(require_mod):
    lg = require_mod("scripts.logistics")
    v = view(coverage={"buildings": 300, "uncovered": 7,
                       "gaps": [{"place": {"x": 224, "y": 208}, "buildings": 7}]},
             construction={"available": 0, "total": 2}, jobs=90,
             targets=[{"item": "repair-pack", "have": 10, "want": 100, "short": 90}],
             unfilled=[{"item": "iron-plate", "minutes": 7}],
             storage=[{"network": 1, "slots": 100, "free": 5, "used_pct": 95}],
             rebuild={"pending": 3, "ghosts_on_death": True,
                      "blocked": {"missing_items": {"stone-furnace": 3}}})
    d = {"outgunned": 1, "marginal": 0, "sites_total": 2, "spawners_charted": 5,
         "sites": [{"verdict": "outgunned", "place": {"x": 50, "y": 60}}]}
    out = py(lg.verdict(v, d))
    print(out)
    assert out["ready"] is False
    assert all(out["checks"][k] is False
               for k in ("coverage", "robots", "stocks", "storage", "rebuild", "defence"))
    text = " | ".join(out["reasons"])
    assert "7 buildings outside construction coverage" in text and "224,208" in text
    assert "90 jobs for 2 construction robots" in text
    assert "repair-pack 10/100" in text and "requests unfilled" in text
    assert "95% full" in text and "3 need stone-furnace" in text
    assert "1 sites outgunned" in text and "50,60" in text


def test_verdict_without_targets_or_turrets_is_not_ready(require_mod):
    lg = require_mod("scripts.logistics")
    out = py(lg.verdict(view(targets=[]), {"outgunned": 0, "marginal": 0, "sites_total": 0,
                                           "spawners_charted": 3, "sites": []}))
    assert out["ready"] is False
    assert out["checks"]["stocks"] is False and out["checks"]["defence"] is False
    out = py(lg.verdict(view(), {"outgunned": 0, "marginal": 0, "sites_total": 0,
                                 "spawners_charted": 0, "sites": []}))
    assert out["ready"] is True                                    # nothing to defend against


def test_ready_read_through_the_command(rt):
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=10, items={"repair-pack": 200})
    rt.kit.building("assembling-machine-1", 5, 5, 904)
    rt.invoke("ap_network", {"targets": {"repair-pack": 100}})
    swept(rt, 2)
    r = rt.invoke("ap_network", {"ready": True})
    print(r)
    assert r["ok"] is True and r["surface"] == "nauvis"
    assert r["ready"] is True, r


# ------------------------------------------------------------------ cost

def test_sweep_cost_per_tick_is_bounded(rt):
    """A sweep visits PER_TICK entities a tick: 600 buildings never cost 600 coverage checks in
    one tick."""
    start(rt)
    kit(rt)
    net(rt, 1, [(0, 0)], robots=3)
    rt.lua.execute("""
      for i = 1, 600 do world.building("assembling-machine-1", (i % 30) * 3.0, math.floor(i / 30) * 3.0, 2000 + i) end
      calls = 0
      local orig = world.surface.find_logistic_networks_by_construction_area
      world.surface.find_logistic_networks_by_construction_area = function(p, f)
        calls = calls + 1
        return orig(p, f)
      end""")
    worst = 0
    for _ in range(2 * SWEEP):
        before = rt.lua.eval("calls")
        rt.game.tick += 1
        rt.m.fire("on_tick")
        worst = max(worst, rt.lua.eval("calls") - before)
    assert worst > 0
    assert worst <= 30 + 20                                         # logistics + construction
