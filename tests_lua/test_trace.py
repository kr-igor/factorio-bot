"""trace.lua: ap_trace, an item's supply chain followed backwards near a place. Reads only."""
import json

import pytest
from test_observe import SCALE_HELPERS, g
from test_supply import MINE, flows, mach


@pytest.fixture
def trt(rt):
    rt.lua.execute(SCALE_HELPERS)
    rt.lua.execute(MINE)
    for n in ("iron-gear-wheel", "iron-plate", "iron-ore", "burner-mining-drill"):
        rt.lua.execute(f"prototypes.item['{n}'] = prototypes.item['{n}'] or "
                       f"{{name = '{n}', stack_size = 50}}")
    return rt


def gears(rt, unit, x, y, status, inp=None):
    """A gear assembler at speed 0.5: 1 craft / s, 2 plates / s in, 1 gear / s out."""
    return mach(rt, unit, x, y, status, "iron-gear-wheel", inp or {}, 0.5)


def furnace(rt, unit, x, y, status="working"):
    """A stone furnace on iron plates: 1 / 3.2 s = 0.3125 plates / s."""
    return mach(rt, unit, x, y, status, "iron-plate", {"iron-ore": 4} if status == "working" else {},
                1, "stone-furnace", "furnace")


def drills(rt, unit, x, y, status="no_ingredients", gears_in=0):
    """A burner-mining-drill assembler (speed 0.5): wants iron-gear-wheel 3 per 2 s craft."""
    return mach(rt, unit, x, y, status, "burner-mining-drill",
                {"iron-gear-wheel": gears_in, "iron-plate": 6, "stone-furnace": 2}, 0.5)


def trace(rt, **args):
    return rt.invoke("ap_trace", args)


def test_nothing_makes_it_no_producer(trt):
    drills(trt, 20, 4.5, 4.5)
    r = trace(trt, item="iron-gear-wheel")
    assert r["ok"] is True
    v = r["verdict"]
    assert v["verdict"] == "no_producer" and v["item"] == "iron-gear-wheel"
    assert v["detail"]["used_by"] == 1
    t = r["tree"]
    assert t["made_by"]["machines"] == 0 and t["case"] == "no_producer"
    assert t["used_by"] == {"machines": 1, "demand_per_s": 0.75, "waiting": 1}
    assert t["delivered_by"] == [{"kind": "hand", "machines": 1}]


def test_producers_flat_out_and_too_few(trt):
    furnace(trt, 30, 4, 12)
    furnace(trt, 31, 8, 12)
    for i in range(3):
        gears(trt, 20 + i, 4.5 + 4 * i, 4.5, "no_ingredients")
    flows(trt, "iron-plate", 37.5, 37.5)
    r = trace(trt, item="iron-plate")
    v, mb = r["verdict"], r["tree"]["made_by"]
    assert mb["machines"] == 2 and mb["working"] == 2 and mb["rate_per_s_max"] == 0.63
    assert mb["per_machine_per_s"] == 0.31
    assert r["tree"]["used_by"]["demand_per_s"] == 6
    assert r["tree"]["surface_per_s"] == {"made": 0.63, "used": 0.63}
    assert v["verdict"] == "too_few_producers"
    d = v["detail"]
    assert d["machines_needed"] == 20 and d["machines"] == 2 and d["short_per_s"] == 5.37
    assert "20 machines" in v["why"]


def test_idle_on_inputs_follows_the_chain_to_where_it_stops(trt):
    furnace(trt, 30, 4, 12)
    for i in range(3):
        gears(trt, 20 + i, 4.5 + 4 * i, 4.5, "no_ingredients")
    drills(trt, 40, 20.5, 4.5)
    r = trace(trt, item="iron-gear-wheel")
    v, t = r["verdict"], r["tree"]
    assert t["made_by"]["waiting"] == {"iron-plate": 3} and t["made_by"]["working"] == 0
    assert t["case"] == "producers_idle_inputs"
    (plate,) = t["short_of"]
    assert plate["item"] == "iron-plate" and plate["case"] == "too_few_producers"
    assert v["verdict"] == "producers_idle_inputs" and v["missing"] == "iron-plate"
    assert v["stops_at"]["case"] == "too_few_producers"
    # 6 plates / s for gears and 0.75 for the drill assembler: 6.75 / 0.3125 = 21.6
    assert v["stops_at"]["detail"]["machines_needed"] == 22
    # depth 1: no inputs followed
    r1 = trace(trt, item="iron-gear-wheel", depth=1)
    assert "short_of" not in r1["tree"] and r1["verdict"]["missing"] == "iron-plate"


def test_drills_at_the_root_and_depleted_ones(trt):
    G = g(trt)
    furnace(trt, 30, 4, 12, "no_ingredients")
    G.drill(40, 4, 16, "working", "iron-ore")
    G.drill(41, 8, 16, "no_minable_resources", None)
    r = trace(trt, item="iron-plate")
    (ore,) = r["tree"]["short_of"]
    assert ore["item"] == "iron-ore" and ore["made_by"]["machines"] == 1
    assert ore["made_by"]["rate_per_s_max"] == 0.5


def test_delivery_from_a_chest_and_from_a_belt(trt):
    G = g(trt)
    for i in range(4):
        gears(trt, 50 + i, 30.5 + 4 * i, 30.5, "working", {"iron-plate": 10})
    chest = trt.add_entity(name="wooden-chest", type="container", x=4.5, y=2.5, unit_number=60,
                           inventories=[{"iron-gear-wheel": 7}])
    m = drills(trt, 20, 4.5, 4.5)
    G.inserter(61, 4.5, 3.0, "inserter", m, chest, "waiting_for_source_items")
    belt = G.belt(70, 9.5, 2.5, "east", trt.lua.table_from({"copper-plate": 1}),
                  trt.lua.table_from({}))
    m2 = drills(trt, 21, 9.5, 4.5)
    G.inserter(62, 9.5, 3.0, "inserter", m2, belt, "waiting_for_source_items")
    r = trace(trt, item="iron-gear-wheel", x=6, y=4)
    t = r["tree"]
    kinds = {d["kind"]: d for d in t["delivered_by"]}
    assert kinds["chest"]["count"] == 7 and kinds["chest"]["inserters"] == 1
    b = kinds["belt"]
    assert b["carries_item"] is False and b["items"] == {"copper-plate": 1}
    assert b["capacity_per_s"] == 15 and b["measuring"] is True
    assert b["state"] == "starved"
    # gear makers work (4 of 4, 4 / s at full speed) while consumers wait: delivery
    assert t["made_by"]["working"] == 4 and r["verdict"]["verdict"] == "delivery"


def test_made_only_beyond_the_radius_is_delivery(trt):
    drills(trt, 20, 4.5, 4.5)
    gears(trt, 50, 150.5, 4.5, "working", {"iron-plate": 10})
    r = trace(trt, item="iron-gear-wheel", radius=30)
    v = r["verdict"]
    assert v["verdict"] == "delivery"
    assert v["detail"]["made_beyond_radius"]["machines"] == 1
    assert v["detail"]["made_beyond_radius"]["distance"] == 151


def test_measured_rate_from_products_finished(trt):
    furnace(trt, 30, 4, 12).products_finished = 10
    f2 = furnace(trt, 31, 8, 12)
    f2.products_finished = 20
    r = trace(trt, item="iron-plate")
    assert "rate_per_s" not in r["tree"]["made_by"]
    trt.game.tick += 600
    g(trt).world.entities  # noqa: B018
    trt.lua.execute("for _, e in ipairs(world.entities) do "
                    "if e.unit_number == 30 then e.products_finished = 13 end "
                    "if e.unit_number == 31 then e.products_finished = 23 end end")
    mb = trace(trt, item="iron-plate")["tree"]["made_by"]
    assert mb["rate_per_s"] == 0.6 and mb["measured_s"] == 10


def test_the_reply_stays_small(trt):
    G = g(trt)
    for i in range(40):
        furnace(trt, 300 + i, 2 + (i % 10) * 3, 40 + (i // 10) * 3, "no_ingredients")
        gears(trt, 400 + i, 2.5 + (i % 10) * 4, 60.5 + (i // 10) * 4, "no_ingredients")
    for i in range(12):
        chest = trt.add_entity(name="wooden-chest", type="container", x=2.5 + 3 * i, y=10.5,
                               unit_number=500 + i, inventories=[{"iron-plate": i}])
        m = drills(trt, 600 + i, 2.5 + 3 * i, 13.5)
        G.inserter(700 + i, 2.5 + 3 * i, 12, "inserter", m, chest)
    G.drill(800, 4, 30, "no_fuel", "iron-ore")
    r = trace(trt, item="iron-gear-wheel", depth=5)
    assert len(json.dumps(r, separators=(",", ":"))) <= 4100


def test_a_read_changes_nothing(trt):
    gears(trt, 20, 4.5, 4.5, "no_ingredients")
    tick = trt.game.tick
    r = trace(trt, item="iron-gear-wheel")
    assert r["ok"] and trt.game.tick == tick and len(trt.world.creates) == 0


@pytest.mark.parametrize("args", [{}, {"item": "no-such-item"}, {"item": "iron-plate", "radius": 0},
                                  {"item": "iron-plate", "radius": 300},
                                  {"item": "iron-plate", "depth": 6},
                                  {"item": "iron-plate", "depth": 1.5},
                                  {"item": "iron-plate", "x": 3}])
def test_bad_args(trt, args):
    assert trace(trt, **args)["error"] == "bad_args"

