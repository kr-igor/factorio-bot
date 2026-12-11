"""construction.lua: the ap_network read, observe_self's personal_network and the
construction_stalled alert, against the fake world with logistic networks patched in below."""
from test_ghosts import MARKS, PATCH
from test_watch import events, settle, start

NET = """
world.nets = {}
-- a roboport network: cells at the given positions, radius 25 construction area
function world.add_net(id, positions, spec)
  spec = spec or {}
  local net = { network_id = id, cells = {}, valid = true,
                all_construction_robots = spec.robots or 0,
                available_construction_robots = spec.available or spec.robots or 0,
                all_logistic_robots = spec.logistic or 0, available_logistic_robots = spec.logistic or 0,
                contents = spec.items or {} }
  net.get_contents = function()
    local out = {}
    for n, c in pairs(net.contents) do out[#out + 1] = { name = n, count = c, quality = "normal" } end
    return out
  end
  net.get_item_count = function(n) return net.contents[n] or 0 end
  for _, p in ipairs(positions) do
    net.cells[#net.cells + 1] = { mobile = false, owner = { position = { x = p[1], y = p[2] } },
                                  construction_radius = 25, charging_robot_count = spec.charging or 0,
                                  to_charge_robot_count = 0, stationed_construction_robot_count = 0 }
  end
  world.nets[#world.nets + 1] = net
  return net
end
world.force.logistic_networks = setmetatable({}, { __index = function(_, k)
  if k == "nauvis" then return world.nets end
end })
world.surface.find_logistic_networks_by_construction_area = function(pos, force)
  local out = {}
  for _, n in ipairs(world.nets) do
    for _, c in ipairs(n.cells) do
      local p, r = c.owner.position, c.construction_radius
      if math.abs(p.x - pos.x) <= r and math.abs(p.y - pos.y) <= r then out[#out + 1] = n; break end
    end
  end
  return out
end
local orig_find = world.surface.find_entities_filtered
world.surface.find_entities_filtered = function(f)
  local list = orig_find(f)
  if f.to_be_deconstructed then
    local out = {}
    for _, e in ipairs(list) do
      if e.to_be_deconstructed and e.to_be_deconstructed() then out[#out + 1] = e end
    end
    return out
  end
  return list
end
"""


def setup(rt):
    rt.lua.execute(PATCH)
    rt.lua.execute(MARKS)
    rt.lua.execute(NET)
    return rt


def net(rt, id, positions, **spec):
    return rt.world.add_net(id, rt.lua.table_from([rt.lua.table_from(p) for p in positions]),
                            rt.lua.table_from(spec) if not spec.get("items") else
                            rt.lua.table_from({**spec, "items": rt.lua.table_from(spec["items"])}))


def ghost(rt, name, x, y):
    n = getattr(rt, "_ghosts", 0) + 1
    rt._ghosts = n
    out = rt.act(f"g{n}", "place_ghost", {"name": name, "x": x, "y": y})
    assert out["ok"] is True, out


def read(rt, **args):
    r = rt.invoke("ap_network", args)
    assert r["ok"] is True, r
    return r


def lst(v):
    return [] if v in ([], {}, None) else v


# ------------------------------------------------------------------ the read

def test_network_reports_robots_storage_and_pending_with_blockers(rt):
    setup(rt)
    net(rt, 1, [(10, 10)], robots=4, available=3, charging=1,
        items={"stone-furnace": 1, "iron-plate": 500})
    ghost(rt, "stone-furnace", 12, 12)                  # covered, item there
    ghost(rt, "stone-furnace", 16, 12)                  # covered, the second needs another furnace
    ghost(rt, "wooden-chest", 14, 14)                   # covered, not in storage
    ghost(rt, "stone-furnace", 200, 200)                # no roboport reaches it
    tree = rt.world.markable(rt.add_tree(11.5, 11.5))
    tree.force = rt.lua.table_from({"name": "neutral"})
    rt.act("m", "deconstruct_mark", {"x": 11.5, "y": 11.5})
    r = read(rt)
    [n] = r["networks"]
    assert n["id"] == 1 and n["roboports"] == 1
    assert n["construction"] == {"available": 3, "total": 4} and n["charging"] == 1
    assert n["storage"]["items"] == 501 and n["storage"]["top"][0] == {"name": "iron-plate",
                                                                         "count": 500}
    assert n["coverage"] == {"x1": -15, "y1": -15, "x2": 35, "y2": 35}
    p = r["pending"]
    assert p["ghosts"] == 4 and p["deconstruct"] == 1
    assert {x["name"]: x["count"] for x in p["by_name"]} == {"stone-furnace": 3, "wooden-chest": 1}
    b = r["blocked"]
    assert b["no_coverage"]["count"] == 1 and b["no_coverage"]["sample"][0] == {"x": 200.0, "y": 200.0}
    assert b["missing_items"]["stone-furnace"]["ghosts"] == 1
    assert b["missing_items"]["wooden-chest"] == {"ghosts": 1, "have": 0, "need": 1}
    assert "no_robots" not in b


def test_no_robots_blocks_everything_the_network_covers(rt):
    setup(rt)
    net(rt, 7, [(0, 0)], robots=0, items={"stone-furnace": 9})
    ghost(rt, "stone-furnace", 5, 5)
    r = read(rt)
    assert r["blocked"]["no_robots"]["count"] == 1
    assert "missing_items" not in r["blocked"]


def test_point_filters_networks_and_pending(rt):
    setup(rt)
    net(rt, 1, [(0, 0)], robots=1)
    net(rt, 2, [(500, 0)], robots=1)
    ghost(rt, "stone-furnace", 5, 5)
    ghost(rt, "stone-furnace", 505, 5)
    r = read(rt, x=500, y=0, radius=30)
    assert [n["id"] for n in r["networks"]] == [2]
    assert r["pending"]["ghosts"] == 1 and r["area"] == {"x": 500, "y": 0, "radius": 30}
    assert len(read(rt)["networks"]) == 2


def test_empty_force_reads_clean(rt):
    setup(rt)
    r = read(rt)
    assert lst(r["networks"]) == [] and r["pending"]["ghosts"] == 0


def test_bad_args(rt):
    setup(rt)
    assert rt.invoke("ap_network", {"x": 1})["error"] == "bad_args"
    assert rt.invoke("ap_network", {"x": 1, "y": 1, "radius": -3})["error"] == "bad_args"


def test_personal_network_in_observe_self(rt):
    setup(rt)
    assert "personal_network" not in rt.invoke("ap_observe_self", {})
    n = net(rt, 3, [(0, 0)], robots=5, items={"construction-robot": 2})
    rt.lua.execute("""
      local n = world.nets[1]
      n.cells[1].mobile = true
      n.cells[1].logistic_network = n
      n.cells[1].stationed_construction_robot_count = 2
      world.character.logistic_cell = n.cells[1]""")
    ghost(rt, "stone-furnace", 3, 3)
    ghost(rt, "stone-furnace", 90, 3)
    p = rt.invoke("ap_observe_self", {})["personal_network"]
    assert p["construction"]["total"] == 5 and p["robots_out"] == 3
    assert p["ghosts_in_range"] == 1 and p["construction_radius"] == 25
    assert read(rt)["networks"][0]["personal"] is True


# ------------------------------------------------------------------ the alert

def stalled(rt, minutes=4):
    out = []
    for _ in range(minutes * 4):
        settle(rt, 900)
        out += events(rt, "construction_stalled")
    return out


def test_missing_items_alert_after_three_minutes_once(rt):
    start(rt)
    setup(rt)
    net(rt, 1, [(0, 0)], robots=3, items={})
    ghost(rt, "stone-furnace", 5, 5)
    ghost(rt, "stone-furnace", 8, 5)
    ev = stalled(rt, 2)
    assert ev == []                                     # not three minutes yet
    ev = stalled(rt, 3)
    assert len(ev) == 1
    e = ev[0]
    assert e["count"] == 2 and e["oldest_minutes"] >= 3
    [g] = e["groups"]
    assert g["reason"] == "missing_items" and g["item"] == "stone-furnace" and g["count"] == 2
    assert g["places"][0]["count"] == 2
    assert stalled(rt, 3) == []                         # debounced (reminder is 5 minutes)


def test_no_coverage_and_no_robots_are_grouped_separately(rt):
    start(rt)
    setup(rt)
    net(rt, 1, [(0, 0)], robots=0)
    ghost(rt, "stone-furnace", 5, 5)
    ghost(rt, "stone-furnace", 300, 5)
    ev = stalled(rt, 5)
    assert len(ev) == 1
    assert {g["reason"] for g in ev[0]["groups"]} == {"no_robots", "no_coverage"}


def test_a_ghost_that_is_served_never_alerts(rt):
    start(rt)
    setup(rt)
    net(rt, 1, [(0, 0)], robots=3, items={"stone-furnace": 5})
    ghost(rt, "stone-furnace", 5, 5)
    assert stalled(rt, 6) == []


def test_reason_change_restarts_the_clock(rt):
    start(rt)
    setup(rt)
    n = net(rt, 1, [(0, 0)], robots=3, items={})
    ghost(rt, "stone-furnace", 5, 5)
    stalled(rt, 2)
    rt.lua.execute("world.nets[1].contents['stone-furnace'] = 5")
    assert stalled(rt, 2) == []
    rt.lua.execute("world.nets[1].contents['stone-furnace'] = nil")
    assert stalled(rt, 2) == []                         # two minutes since it broke again
    assert len(stalled(rt, 3)) == 1


def test_scan_cost_per_tick_is_bounded(rt):
    """The alert classifies PER_TICK ghosts a tick, so 500 ghosts never cost 500 in one tick."""
    start(rt)
    setup(rt)
    net(rt, 1, [(0, 0)], robots=3, items={})
    rt.lua.execute("""
      for i = 1, 500 do
        world.surface.create_entity({ name = "entity-ghost", inner_name = "stone-furnace",
          position = { x = (i % 20) * 2.0, y = math.floor(i / 20) * 2.0 }, force = world.force })
      end
      calls = 0
      local orig = world.surface.find_logistic_networks_by_construction_area
      world.surface.find_logistic_networks_by_construction_area = function(p, f)
        calls = calls + 1
        return orig(p, f)
      end""")
    worst = 0
    for _ in range(1200):
        before = rt.lua.eval("calls")
        rt.game.tick += 1
        rt.m.fire("on_tick")
        worst = max(worst, rt.lua.eval("calls") - before)
    assert 0 < worst <= 20
