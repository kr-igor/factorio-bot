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
        local function line(c)
          return {line_length = 1, get_contents = function()
            local out = {}
            for n, k in pairs(c) do out[#out + 1] = {name = n, count = k, quality = "normal"} end
            return out
          end}
        end
        local l = {line(left), line(right)}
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
    """Lane 2 of belts 102..104 carries coal (the transport lines are fakes: rebuild them)."""
    g = rt.lua.globals()
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, rt.lua.table_from({"iron-plate": 3}), rt.lua.table_from({"coal": 2}))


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
    assert len(contaminated(crt, 8000)) == 1       # 5 minutes after the first


def test_it_starts_anew_after_the_line_was_clean(crt):
    start(crt)
    belts, _ = iron_line(crt)
    c1, c2 = coal_sideload(crt, belts)
    put_coal_on_line(crt, belts)
    assert len(contaminated(crt)) == 1
    g = crt.lua.globals()
    iron, coal, none = ({"iron-plate": 3}, {"coal": 2}, {})
    t = crt.lua.table_from
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, t(iron), t(none))
    for b in (c1, c2):
        g.carry(b, t(none), t(none))
    assert contaminated(crt, 4000) == []
    for b in (belts[3], belts[4], belts[5]):
        g.carry(b, t(iron), t(coal))
    for b in (c1, c2):
        g.carry(b, t(coal), t(none))
    assert len(contaminated(crt)) == 1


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
