"""contamination.lua: the belt_contaminated alert and area_status's contaminated field."""
import pytest
from test_observe import SCALE_HELPERS
from test_watch import events, settle, start

PASSES = 4000   # two passes (1800 ticks apart) and the ticks a pass takes


@pytest.fixture
def crt(rt):
    rt.lua.execute(SCALE_HELPERS)
    rt.lua.execute("""
      function inserter(unit, x, y, pick, drop, held)
        local e = world.add_entity{name = "inserter", type = "inserter", x = x, y = y,
                                   unit_number = unit, half = 0.3}
        e.pickup_target, e.drop_target = pick, drop
        if held then e.held_stack = {valid_for_read = true, name = held} end
        return e
      end
      function chain(first, x, y, n, left)
        local prev, out = nil, {}
        for i = 0, n - 1 do
          local b = belt(first + i, x + i, y, "east", left, {})
          if prev then link(prev, b) end
          prev = b
          out[#out + 1] = b
        end
        return out
      end
      function carry(b, left, right)
        local l = {belt_line_fake(left, 1), belt_line_fake(right, 1)}
        b.get_transport_line = function(i) return l[i] end
      end
    
    """)
    return rt


def lua(rt, code, *args):
    return rt.lua.eval("function(...) " + code + " end")(*args)


def iron_line(rt):
    """Iron plates on belts 100..104 east along y=10.5, an inserter at (104.5, 11.5) feeding a gear
    assembler at (104.5, 14)."""
    g = rt.lua.globals()
    belts = g.chain(100, 0.5, 10.5, 5, rt.lua.table_from({"iron-plate": 3}))
    asm = rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=4.5, y=14,
                        unit_number=200, recipe="iron-gear-wheel")
    g.inserter(201, 4.5, 11.5, belts[5], asm)
    return belts, asm


def coal_sideload(rt, belts):
    """Coal belts 110, 111 at x=2.5, y=12.5 and 11.5 going north into belt 102 at (2.5, 10.5)."""
    g = rt.lua.globals()
    coal = rt.lua.table_from({"coal": 2})
    c1 = g.belt(110, 2.5, 12.5, "north", coal, rt.lua.table_from({}))
    c2 = g.belt(111, 2.5, 11.5, "north", coal, rt.lua.table_from({}))
    g.link(c1, c2)
    g.link(c2, belts[3])
    return c1, c2


def put_coal_on_line(rt, belts):
    """Iron on both lanes of belts 102..104, coal on lane 2 as well (a side-load): mixed there
    (the transport lines are fakes: rebuild them)."""
    g = rt.lua.globals()
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, rt.lua.table_from({"iron-plate": 3}),
                rt.lua.table_from({"iron-plate": 1, "coal": 2}))


def contaminated(rt, ticks=PASSES):
    settle(rt, ticks)
    return events(rt, "belt_contaminated")


def test_a_coal_belt_side_loading_an_iron_line_names_the_entry(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    ev = contaminated(crt)
    assert len(ev) == 1
    e = ev[0]
    assert e["item"] == "coal"
    assert e["enters_at"] == {"x": 2.5, "y": 11.5}
    assert e["line_at"] == {"x": 2.5, "y": 10.5}
    assert e["via"] == "transport-belt side-load from the south"
    assert e["consumers_on_line"] == ["iron-plate"]
    assert e["lane"] == "both"       # the coal belts' lane 1 and the iron line's lane 2
    assert "entry_unknown" not in e


def test_a_clean_iron_line_raises_nothing(crt):
    start(crt)
    iron_line(crt)
    assert contaminated(crt, 12000) == []


def test_once_per_line_then_a_reminder_while_it_persists(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    assert len(contaminated(crt)) == 1
    assert contaminated(crt, 12000) == []
    assert contaminated(crt, 12000) == []          # still not 10 minutes after the first
    assert len(contaminated(crt, 14000)) == 1      # the reminder, 10+ minutes on


def test_it_starts_anew_after_the_line_was_clean(crt):
    start(crt)
    belts, _ = iron_line(crt)
    c1, c2 = coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    assert len(contaminated(crt)) == 1
    g = crt.lua.globals()
    iron, coal, none = ({"iron-plate": 3}, {"iron-plate": 1, "coal": 2}, {})
    t = crt.lua.table_from
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, t(iron), t(none))
    for b in (c1, c2):
        g.carry(b, t(none), t(none))
    assert contaminated(crt, 4000) == []
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, t(iron), t(coal))
    for b in (c1, c2):
        g.carry(b, t({"coal": 2}), t(none))
    assert len(contaminated(crt, 40000)) == 1       # clean again, but reminded not before 10 min


def test_a_chest_downstream_takes_everything(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    chest = crt.add_entity(name="wooden-chest", type="container", x=4.5, y=8, unit_number=300)
    crt.lua.globals().inserter(301, 4.5, 9.5, belts[5], chest)
    assert contaminated(crt) == []


def test_a_fuel_consumer_makes_coal_welcome(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    boiler = crt.add_entity(name="boiler", type="boiler", x=6.5, y=14, unit_number=310)
    crt.lua.eval("function(e) e.prototype.burner_prototype = {fuel_categories = {chemical = true}} "
                 "prototypes.item = prototypes.item or {} "
                 "prototypes.item.coal = {fuel_category = 'chemical', fuel_value = 4e6} end")(boiler)
    crt.lua.globals().inserter(311, 5.5, 11.5, belts[5], boiler)
    assert contaminated(crt) == []


def test_an_inserter_dropping_the_wrong_item_is_the_entry(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    crt.lua.globals().inserter(320, 2.5, 11.5, None, belts[3], "coal")
    (e,) = contaminated(crt)
    assert e["item"] == "coal" and e["via"] == "inserter from unknown"
    assert e["enters_at"] == {"x": 2.5, "y": 11.5} and e["line_at"] == {"x": 2.5, "y": 10.5}


def test_an_unexplained_item_says_entry_unknown(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    (e,) = contaminated(crt)
    assert e["entry_unknown"] is True and "via" not in e
    assert e["line_at"] == {"x": 2.5, "y": 10.5}


def test_a_loop_is_not_flagged(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    crt.lua.globals().link(belts[5], belts[1])
    assert contaminated(crt) == []


def test_a_line_with_no_consumer_is_not_flagged(crt):
    start(crt)
    g = crt.lua.globals()
    belts = g.chain(100, 0.5, 10.5, 3, crt.lua.table_from({"coal": 3}))
    chest = crt.add_entity(name="wooden-chest", type="container", x=9.5, y=8, unit_number=300)
    assert contaminated(crt) == []
    assert chest is not None and belts is not None


def test_other_forces_inserters_are_not_scanned(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    crt.lua.eval("function() for _, e in ipairs(world.entities) do "
                 "if e.type == 'inserter' then e.force = {name = 'enemy'} end end end")()
    assert contaminated(crt) == []


def test_area_status_lists_the_confirmed_contamination(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    settle(crt, 1900)
    r = crt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 20, "y2": 20})
    assert "contaminated" not in r                  # seen once: not confirmed yet
    settle(crt, 2100)
    r = crt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 20, "y2": 20})
    assert [c["item"] for c in r["contaminated"]] == ["coal"]
    far = crt.invoke("ap_area_status", {"x1": 100, "y1": 100, "x2": 120, "y2": 120})
    assert "contaminated" not in far


def test_the_entry_is_found_before_the_coal_reaches_the_iron_line(crt):
    start(crt)
    belts, _ = iron_line(crt)
    c1, c2 = coal_sideload(crt, belts)
    t = crt.lua.table_from
    for b in (c1, c2):
        crt.lua.globals().carry(b, t({"coal": 2}), t({}))
    (e,) = contaminated(crt)
    assert e["belts"] == 2 and e["via"] == "transport-belt side-load from the south"
    assert e["enters_at"] == {"x": 2.5, "y": 11.5} and e["line_at"] == {"x": 2.5, "y": 10.5}


def set_furnace_prototypes(rt, new_names=True):
    """Furnace / recipe / fuel prototypes with the game's 2.1 names (lists) or the older ones."""
    rt.lua.execute("""
      local new = ...
      prototypes.recipe = {
        ["iron-plate"] = new and {categories = {"smelting"}, ingredients = {{type = "item", name = "iron-ore"}}}
                         or {category = "smelting", ingredients = {{type = "item", name = "iron-ore"}}},
        ["iron-gear-wheel"] = new and {categories = {"crafting"}, ingredients = {{type = "item", name = "iron-plate"}}}
                         or {category = "crafting", ingredients = {{type = "item", name = "iron-plate"}}} }
      prototypes.item = prototypes.item or {}
      prototypes.item.coal = new and {fuel_categories = {"chemical"}, fuel_value = 4e6}
                             or {fuel_category = "chemical", fuel_value = 4e6}
    """, new_names)


def furnace_line(rt, left, right, new_names=True):
    """Belts 100..104 east along y=10.5 carrying `left` / `right` per lane, a stone furnace fed by an
    inserter at belt 104."""
    set_furnace_prototypes(rt, new_names)
    g = rt.lua.globals()
    t = rt.lua.table_from
    belts = g.chain(100, 0.5, 10.5, 5, t({}))
    for b in belts.values():
        g.carry(b, t(left), t(right))
    f = rt.add_entity(name="stone-furnace", type="furnace", x=4.5, y=13, unit_number=210)
    rt.lua.eval("function(e, new) e.prototype.crafting_categories = {smelting = true}; "
                "e.prototype.burner_prototype = {fuel_categories = new and {chemical = true}} end")(f, new_names)
    g.inserter(211, 4.5, 11.5, belts[5], f)
    return belts, f


@pytest.mark.parametrize("new_names", [True, False])
def test_ore_and_coal_on_separate_lanes_feeding_furnaces_is_not_flagged(crt, new_names):
    start(crt)
    furnace_line(crt, {"iron-ore": 4}, {"coal": 4}, new_names)
    assert contaminated(crt, 12000) == []


def test_ore_and_coal_mixed_on_one_lane_for_furnaces_is_not_flagged(crt):
    start(crt)
    furnace_line(crt, {"iron-ore": 4}, {"iron-ore": 2, "coal": 2})
    assert contaminated(crt, 12000) == []


def test_a_wrong_item_beside_what_the_furnaces_take_is_flagged_with_its_lane(crt):
    start(crt)
    furnace_line(crt, {"iron-ore": 4}, {"iron-ore": 2, "stone": 2})
    (e,) = contaminated(crt)
    assert e["item"] == "stone" and e["lane"] == "right"
    assert e["consumers_on_line"] == ["iron-ore"]


def test_two_plates_on_a_bus_with_a_consumer_each_are_not_flagged(crt):
    """Iron on the left lane, copper on the right; a gear assembler takes iron at belt 103, a
    cable assembler takes copper at belt 105: nothing is in the way on either lane, even on the
    belts past the iron consumer where only copper is wanted."""
    start(crt)
    g, t = crt.lua.globals(), crt.lua.table_from
    belts = g.chain(100, 0.5, 10.5, 6, t({}))
    for b in belts.values():
        g.carry(b, t({"iron-plate": 4}), t({"copper-plate": 4}))
    gear = crt.add_entity(name="assembling-machine-1", type="assembling-machine", x=3.5, y=14,
                          unit_number=230, recipe="iron-gear-wheel")
    cable = crt.add_entity(name="assembling-machine-1", type="assembling-machine", x=5.5, y=14,
                           unit_number=231, recipe="copper-cable")
    crt.lua.execute("prototypes.recipe = prototypes.recipe or {}")
    g.inserter(232, 3.5, 11.5, belts[4], gear)
    g.inserter(233, 5.5, 11.5, belts[6], cable)
    assert contaminated(crt, 12000) == []


def test_a_lane_holding_only_what_nobody_takes_beside_a_wanted_lane_is_not_flagged(crt):
    start(crt)
    belts, _ = iron_line(crt)
    t = crt.lua.table_from
    for b in (belts[3], belts[4], belts[5]):
        crt.lua.globals().carry(b, t({"iron-plate": 3}), t({"coal": 4}))
    assert contaminated(crt, 12000) == []


def test_a_line_bringing_nothing_the_consumers_take_is_flagged(crt):
    start(crt)
    belts, _ = iron_line(crt)
    t = crt.lua.table_from
    for b in belts.values():
        crt.lua.globals().carry(b, t({"coal": 3}), t({"coal": 3}))
    (e,) = contaminated(crt)
    assert e["item"] == "coal" and e["lane"] == "both"


def test_a_line_that_flickers_is_not_raised_again_within_ten_minutes(crt):
    start(crt)
    belts, _ = iron_line(crt)
    coal_sideload(crt, belts)
    t, g = crt.lua.table_from, crt.lua.globals()
    total = 0
    for round_ in range(6):          # coal on / off, each phase 4000 ticks (about 2 passes)
        if round_ % 2 == 0:
            put_coal_on_line(crt, belts)
        else:
            for b in (belts[3], belts[4], belts[5]):
                g.carry(b, t({"iron-plate": 3}), t({}))
        total += len(contaminated(crt, 4000))
    assert total == 1                # one event in 24000 ticks (6.7 minutes)


def test_a_second_item_or_line_is_raised_at_once(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    assert [e["item"] for e in contaminated(crt)] == ["coal"]
    t, g = crt.lua.table_from, crt.lua.globals()
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, t({"iron-plate": 3}), t({"iron-plate": 1, "coal": 1, "stone": 1}))
    assert [e["item"] for e in contaminated(crt, 4000)] == ["stone"]


def test_an_unknown_entry_lists_suspect_inserters_feeding_the_item(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    g = crt.lua.globals()
    coal_chest = crt.add_entity(name="wooden-chest", type="container", x=1.5, y=12.5,
                                unit_number=330, half=0.35, inventories=[{"coal": 40}])
    plate_chest = crt.add_entity(name="wooden-chest", type="container", x=0.5, y=12.5,
                                 unit_number=331, half=0.35, inventories=[{"iron-plate": 9}])
    g.inserter(332, 1.5, 11.5, coal_chest, belts[2])   # upstream of the coal, idle: a suspect
    g.inserter(333, 0.5, 11.5, plate_chest, belts[1])  # feeds iron: not a suspect
    (e,) = contaminated(crt)
    assert e["entry_unknown"] is True
    assert e["suspects"] == [{"x": 1.5, "y": 11.5, "unit_number": 332,
                              "why": "from wooden-chest holding coal"}]


def test_no_suspects_without_a_feeding_inserter(crt):
    start(crt)
    belts, _ = iron_line(crt)
    put_coal_on_line(crt, belts)
    (e,) = contaminated(crt)
    assert e["entry_unknown"] is True and "suspects" not in e


def test_a_belt_removed_while_its_line_is_read_does_not_stop_the_game(crt):
    """A pass reads a line over several ticks: a belt mined in between is skipped, not used."""
    contam = crt.lua.globals().require("scripts.contamination")
    contam.NODES_PER_TICK = 1
    start(crt)
    belts, _ = iron_line(crt)
    c1, c2 = coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    for _ in range(PASSES):
        settle(crt, 1)
        mid = lua(crt, "local d = storage.watch; local p = d and d.contam and d.contam.pass;"
                       " return p ~= nil and p.a ~= nil and p.a.count >= 3")
        if mid:
            break
    assert mid
    lua(crt, """
      for _, e in ipairs({...}) do      -- as the game does: any read of a removed entity raises
        for k in pairs(e) do e[k] = nil end
        e.valid = false
        setmetatable(e, {__index = function(_, k)
          error("LuaEntity API call when LuaEntity was invalid.") end})
      end""", belts[5], c1)
    settle(crt, PASSES)          # no error raised; the next passes read the line as it is now
