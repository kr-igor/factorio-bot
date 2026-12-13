"""supply.lua: ap_supply, ap_bottlenecks and the supply_short tracker (watch.lua)."""
from test_observe import SCALE_HELPERS, g
from test_watch import events, start, tick_to

MINE = """
function drill(unit, x, y, status, ore)
  local e = world.add_entity{ name = "electric-mining-drill", type = "mining-drill", x = x, y = y,
                              unit_number = unit, status = defines.entity_status[status] }
  e.prototype.mining_speed = 0.5
  if ore then
    e.mining_target = { name = ore, prototype = { mineable_properties = {
      mining_time = 1, products = { { name = ore } } } } }
  end
  return e
end
function speed(e, s) e.crafting_speed = s; return e end
function inserter(unit, x, y, name, drop, pick, status)
  local e = world.add_entity{ name = name, type = "inserter", x = x, y = y, unit_number = unit,
                              status = defines.entity_status[status or "working"] }
  e.drop_target = drop; e.pickup_target = pick
  return e
end
function unlock(name) world.force.recipes[name] = { enabled = true } end
"""

AREA = {"x1": 0, "y1": 0, "x2": 20, "y2": 20}


def lua(rt, code):
    return rt.lua.execute(code)


def sup(rt):
    rt.lua.execute(SCALE_HELPERS)
    rt.lua.execute(MINE)
    return rt


def mach(rt, unit, x, y, status, recipe, inp=None, speed=None, name="assembling-machine-1",
         type_="assembling-machine"):
    G = g(rt)
    e = G.machine(unit, name, type_, x, y, status, recipe, rt.lua.table_from(inp or {}))
    if speed is not None:
        e.crafting_speed = speed
    if type_ == "furnace":
        e.previous_recipe = rt.lua.table_from({"name": recipe})
    return e


def flows(rt, name, per_min_in, per_min_out=0):
    rt.world.flows[name] = rt.lua.table_from({"input": per_min_in, "output": per_min_out})


def test_supply_ratio_starved_and_trace_down_to_ore(rt):
    sup(rt)
    G = g(rt)
    # three gear assemblers at speed 0.5: 1 craft/s each, 2 plates/s each = 6 plates/s demand
    mach(rt, 20, 4.5, 4.5, "working", "iron-gear-wheel", {"iron-plate": 10}, 0.5)
    for u, x in ((21, 8.5), (22, 12.5)):
        mach(rt, u, x, 4.5, "no_ingredients", "iron-gear-wheel", {"iron-plate": 1}, 0.5)
    # two stone furnaces on iron-plate (3.2 s at speed 1: 0.3125 plates/s each); one starved
    mach(rt, 30, 4, 9, "working", "iron-plate", {"iron-ore": 4}, 1, "stone-furnace", "furnace")
    mach(rt, 31, 8, 9, "no_ingredients", "iron-plate", {}, 1, "stone-furnace", "furnace")
    G.drill(40, 4, 14, "working", "iron-ore")
    G.drill(41, 8, 14, "no_minable_resources", None)
    flows(rt, "iron-ore", 60)
    flows(rt, "iron-plate", 60, 30)          # 1 / s made, 0.5 / s taken
    tick = rt.game.tick
    r = rt.invoke("ap_supply", AREA)
    assert r["ok"] is True and rt.game.tick == tick
    plate = r["items"][0]
    assert plate["item"] == "iron-plate" and plate["produced_s"] == 1 and plate["consumed_s"] == 0.5
    assert plate["demand_s"] == 6 and plate["ratio"] == 0.17 and plate["starved"] == 2
    steps = r["trace"]["steps"]
    assert [s["item"] for s in steps] == ["iron-plate", "iron-ore"]
    assert r["trace"]["item"] == "iron-plate"
    assert steps[0]["producers"] == 2 and steps[0]["possible_s"] == 0.63
    assert steps[0]["starved"] == 1 and steps[0]["lacking"] == {"iron-ore": 1}
    assert steps[1]["drills"] == 1 and steps[1]["ore_s"] == 0.5 and steps[1]["depleted_drills"] == 1
    assert sum(steps[0]["statuses"].values()) == 2 and sum(steps[1]["statuses"].values()) == 1


def test_supply_items_asked_for(rt):
    sup(rt)
    flows(rt, "copper-plate", 120)
    lua(rt, "prototypes.item['copper-plate'] = {name = 'copper-plate'}")
    r = rt.invoke("ap_supply", {"items": ["copper-plate"]})
    assert r["ok"] and r["items"][0] == {"item": "copper-plate", "produced_s": 2, "consumed_s": 0,
                                         "demand_s": 0, "starved": 0, "consumers": 0}
    assert "trace" not in r
    assert rt.invoke("ap_supply", {"items": ["no-such-item"]})["ok"] is False


def test_bottlenecks_speed_limited_machines_and_their_next_tier(rt):
    sup(rt)
    G = g(rt)
    for u, x in ((20, 4.5), (21, 8.5)):
        mach(rt, u, x, 4.5, "working", "iron-gear-wheel", {"iron-plate": 10}, 0.5)
    lua(rt, "prototypes.entity['assembling-machine-1'].crafting_speed = 0.5")
    lua(rt, "prototypes.entity['assembling-machine-2'].crafting_speed = 0.75")
    flows(rt, "iron-plate", 60)               # 1 / s made; both gear machines would take 4 / s
    r = rt.invoke("ap_bottlenecks", AREA)
    assert r["ok"] and len(r["entries"]) == 1
    e = r["entries"][0]
    assert e["kind"] == "machine" and e["limit"] == "speed" and e["affected"] == 2
    assert "next" not in e                      # assembling-machine-2 is not unlocked
    G.unlock("assembling-machine-2")
    e = rt.invoke("ap_bottlenecks", AREA)["entries"][0]
    n = e["next"]
    assert n["name"] == "assembling-machine-2" and n["from_speed"] == 0.5
    assert n["crafting_speed"] == 0.75
    assert (n["item"], n["now_s"], n["after_s"]) == ("iron-gear-wheel", 2, 3)
    assert n["input_short"] == [{"item": "iron-plate", "produced_s": 1, "demand_after_s": 6}]


def test_bottlenecks_starved_machines_get_no_upgrade(rt):
    sup(rt)
    G = g(rt)
    lua(rt, "prototypes.entity['assembling-machine-2'].crafting_speed = 0.75")
    G.unlock("assembling-machine-2")
    for u, x in ((20, 4.5), (21, 8.5)):
        mach(rt, u, x, 4.5, "no_ingredients", "iron-gear-wheel", {}, 0.5)
    mach(rt, 22, 12.5, 4.5, "working", "iron-gear-wheel", {"iron-plate": 10})
    e = rt.invoke("ap_bottlenecks", AREA)["entries"][0]
    assert e["limit"] == "input" and e["affected"] == 2 and e["lacks"] == {"iron-plate": 2}
    assert "next" not in e


def test_bottlenecks_belt_lane_at_capacity_and_the_next_belt(rt):
    sup(rt)
    G = g(rt)
    full = rt.lua.table_from({"iron-plate": 4})
    run = [G.belt(100 + i, 2.5 + i, 2.5, "east", full, None) for i in range(5)]
    for a, b in zip(run, run[1:]):
        G.link(a, b)
    mach(rt, 20, 12.5, 8.5, "no_ingredients", "iron-gear-wheel", {}, 0.5)   # short of plates
    flows(rt, "iron-plate", 600)              # 10 / s made
    e = [x for x in rt.invoke("ap_bottlenecks", AREA)["entries"] if x["kind"] == "belt"][0]
    assert e["kind"] == "belt" and e["limit"] == "belt_capacity" and e["capacity_s"] == 15
    assert e["starved_downstream"] == 1
    assert e["at_capacity_s"] == 7.5 and e["item"] == "iron-plate" and "next" not in e
    G.unlock("fast-transport-belt")
    e = [x for x in rt.invoke("ap_bottlenecks", AREA)["entries"] if x["kind"] == "belt"][0]
    assert e["next"]["name"] == "fast-transport-belt" and e["next"]["capacity_s"] == 30
    assert e["next"]["at_capacity_s"] == 15
    assert e["next"]["supply_short"] == {"item": "iron-plate", "produced_s": 10}
    assert e["gap_s"] == 7.5


def test_bottlenecks_a_full_belt_with_nothing_starved_is_not_called_capacity(rt):
    sup(rt)
    G = g(rt)
    full = rt.lua.table_from({"iron-plate": 4})
    run = [G.belt(100 + i, 2.5 + i, 2.5, "east", full, full) for i in range(3)]
    for a, b in zip(run, run[1:]):
        G.link(a, b)
    e = rt.invoke("ap_bottlenecks", AREA)["entries"][0]
    assert e["limit"] == "full" and "next" not in e


def test_bottlenecks_inserters_that_carry_less_than_the_machine_needs(rt):
    sup(rt)
    G = g(rt)
    m = mach(rt, 20, 4.5, 4.5, "working", "iron-gear-wheel", {"iron-plate": 10}, 0.5)
    lua(rt, "prototypes.entity['fast-inserter'] = {type = 'inserter'}")
    G.unlock("fast-inserter")
    G.inserter(60, 2.5, 4.5, "inserter", m, None)
    r = rt.invoke("ap_bottlenecks", AREA)
    ins = [e for e in r["entries"] if e["kind"] == "inserter"][0]
    assert ins["side"] == "input" and ins["inserters"] == 1 and ins["need_s"] == 2
    assert ins["have_s"] == 0.83 and ins["next"]["name"] == "fast-inserter"
    assert ins["next"]["have_s"] == 2.31 and ins["next"]["resulting_s"] == 2


def test_bottlenecks_at_most_12_entries_most_limiting_first(rt):
    sup(rt)
    G = g(rt)
    for i in range(14):                      # 14 groups of different recipes, one starved each
        lua(rt, f"world.recipes['r{i}'] = {{name = 'r{i}', energy = 1, categories = {{'crafting'}}, "
                f"ingredients = {{{{type='item', name='i{i}', amount = {i + 1}}}}}, "
                f"products = {{{{type='item', name='p{i}', amount = 1}}}}}}; "
                f"prototypes.recipe['r{i}'] = world.recipes['r{i}']")
        mach(rt, 100 + i, 2.5 + 3 * (i % 5), 2.5 + 3 * (i // 5), "no_ingredients", f"r{i}", {}, 1)
    r = rt.invoke("ap_bottlenecks", {"x1": 0, "y1": 0, "x2": 40, "y2": 20})
    assert len(r["entries"]) == 12 and r["entries_total"] == 14
    gaps = [e["gap_s"] for e in r["entries"]]
    assert gaps == sorted(gaps, reverse=True)


def test_supply_short_event_once_per_item_after_three_minutes(rt):
    sup(rt)
    G = g(rt)
    start(rt)
    lua(rt, "world.chunks = {{x = 0, y = 0}}")
    for i in range(6):
        mach(rt, 200 + i, 2.5 + 3 * i, 4.5, "no_ingredients", "iron-gear-wheel", {}, 0.5)
    for i in range(3):                       # not starved: not counted
        mach(rt, 300 + i, 2.5 + 3 * i, 20.5, "working", "iron-gear-wheel", {"iron-plate": 10}, 0.5)
    flows(rt, "iron-plate", 60)
    t0 = rt.game.tick
    tick_to(rt, t0 + 3 * 3600 - 200)
    assert events(rt, "supply_short") == []
    tick_to(rt, t0 + 3 * 3600 + 4000)
    ev = events(rt, "supply_short")
    assert len(ev) == 1
    assert ev[0]["item"] == "iron-plate" and ev[0]["machines"] == 6
    assert ev[0]["produced_per_s"] == 1 and ev[0]["demand_per_s"] == 18
    assert ev[0]["at"]["y"] == 4.5          # a starved machine: where a trace starts
    tick_to(rt, rt.game.tick + 6000)         # still starved, inside the 10 minutes: silent
    assert events(rt, "supply_short") == []


def test_supply_short_needs_five_machines(rt):
    sup(rt)
    G = g(rt)
    start(rt)
    lua(rt, "world.chunks = {{x = 0, y = 0}}")
    for i in range(4):
        mach(rt, 200 + i, 2.5 + 3 * i, 4.5, "no_ingredients", "iron-gear-wheel", {})
    tick_to(rt, rt.game.tick + 3 * 3600 + 4000)
    assert events(rt, "supply_short") == []
