"""depletion.lua: resources_low (ore under drills running out at the measured rate), the nearest
untouched charted patches, and overview's ore_minutes; watch.lua's patch amounts on a re-read."""
from test_watch import chart, events, ore, settle, start

DRILL = """
function drill(unit, x, y, ore, r, infinite)
  r = r or 2.5
  local e = world.add_entity{ name = "electric-mining-drill", type = "mining-drill", x = x, y = y,
                              unit_number = unit, status = defines.entity_status.working }
  e.mining_area = { left_top = { x = x - r, y = y - r }, right_bottom = { x = x + r, y = y + r } }
  e.mining_target = { name = ore, prototype = { infinite_resource = infinite or false } }
  return e
end
function dig(name, per_tile)
  for _, e in ipairs(world.entities) do
    if e.valid and e.type == "resource" and e.name == name then
      e.amount = math.max(0, e.amount - per_tile)
    end
  end
end
"""


def setup(rt):
    start(rt)
    rt.lua.execute(DRILL)
    return rt.lua.globals()


def mine(rt, minutes, per_tile_min, name="iron-ore", kind="resources_low"):
    """`minutes` game minutes, each tile of `name` losing per_tile_min a minute; events of kind."""
    g = rt.lua.globals()
    out = []
    for _ in range(int(minutes * 6)):
        g.dig(name, per_tile_min / 6)
        settle(rt, 600)
        out += events(rt, kind)
    return out


def test_a_patch_running_out_raises_under_30_then_under_10_minutes_once_each(rt):
    g = setup(rt)
    ore(rt, 98, 8, 5, 5, amount=100)          # 25 tiles x 100 under one drill at (100, 10)
    g.drill(9001, 100, 10, "iron-ore")
    ev = mine(rt, 3, 4)                       # 100 ore a minute: 2500 -> 25 minutes
    assert len(ev) == 1, ev
    e = ev[0]
    assert (e["resource"], e["drills"], e["position"]) == ("iron-ore", 1, {"x": 100, "y": 10})
    assert 20 <= e["minutes_left"] < 30 and 90 <= e["per_min"] <= 110
    assert 2000 <= e["ore_left"] <= 2300
    assert e["surface"] == "nauvis"
    assert mine(rt, 8, 4) == []               # the same stage is not raised again
    ev = mine(rt, 6, 4)
    assert len(ev) == 1 and ev[0]["minutes_left"] < 10
    assert mine(rt, 5, 4) == []


def test_a_long_lasting_patch_and_an_idle_drill_raise_nothing(rt):
    g = setup(rt)
    ore(rt, 98, 8, 5, 5, amount=10000)
    g.drill(9001, 100, 10, "iron-ore")
    ore(rt, 198, 8, 5, 5, name="copper-ore", amount=10)
    g.drill(9002, 200, 10, "copper-ore")      # little ore, but nothing is mined: no rate
    assert mine(rt, 6, 4) == []


def test_overlapping_drills_count_each_tile_once(rt):
    g = setup(rt)
    ore(rt, 98, 8, 8, 5, amount=100)          # x 98..105: 40 tiles, 4000 ore
    g.drill(9001, 100, 10, "iron-ore")        # areas 97.5..102.5 and 100.5..105.5 overlap
    g.drill(9002, 103, 10, "iron-ore")
    ev = mine(rt, 3, 5)                       # 200 a minute over 40 tiles: ~17 minutes
    assert len(ev) == 1
    e = ev[0]
    assert e["drills"] == 2 and e["bbox"] == {"x1": 100, "y1": 10, "x2": 103, "y2": 10}
    assert 3200 <= e["ore_left"] <= 3700       # each tile once, not the 50 tiles of both areas
    assert 170 <= e["per_min"] <= 230


def test_untouched_charted_patches_of_the_ore_are_listed_nearest_first(rt):
    g = setup(rt)
    ore(rt, 98, 8, 5, 5, amount=100)          # the mined patch, chunk (3, 0)
    ore(rt, 290, 10, 2, 2, amount=500)        # chunk (9, 0): 190 tiles away
    ore(rt, 170, 74, 3, 3, amount=1000)       # chunk (5, 2): 96 away
    ore(rt, 120, 10, 2, 2, name="copper-ore", amount=900)   # another ore: not listed
    ore(rt, 600, 10, 2, 2, amount=900)        # chunk (18, 0): never charted (honesty)
    for cx, cy in ((3, 0), (9, 0), (5, 2)):
        chart(rt, cx, cy)
    settle(rt)
    events(rt)
    g.drill(9001, 100, 10, "iron-ore")
    e, = mine(rt, 3, 4)
    assert [(p["position"], p["amount"], p["tiles"]) for p in e["patches"]] == [
        ({"x": 171, "y": 75}, 9000, 9), ({"x": 290.5, "y": 10.5}, 2000, 4)]
    assert e["patches"][0]["distance"] == 96 and "note" not in e


def test_no_untouched_patch_says_so(rt):
    g = setup(rt)
    ore(rt, 98, 8, 5, 5, amount=100)
    chart(rt, 3, 0)
    settle(rt)
    g.drill(9001, 100, 10, "iron-ore")
    e, = mine(rt, 3, 4)
    assert "patches" not in e and "chart more" in e["note"]


def test_infinite_resources_are_skipped(rt):
    g = setup(rt)
    rt.add_entity(name="crude-oil", type="resource", x=100, y=10, amount=3000, unit_number=5001)
    g.drill(9001, 100, 10, "crude-oil", 1.5, True)
    assert mine(rt, 4, 900, name="crude-oil") == []


def test_a_new_drill_beside_does_not_fake_a_rate(rt):
    """A neighbour placed between two reads changes the split: those reads are not compared."""
    g = setup(rt)
    ore(rt, 98, 8, 8, 5, amount=10000)
    g.drill(9001, 100, 10, "iron-ore")
    assert mine(rt, 2.5, 0) == []
    g.drill(9002, 103, 10, "iron-ore")        # halves 9001's share of 15 tiles
    assert mine(rt, 6, 0) == []


def test_overview_shows_ore_minutes_for_a_short_mining_module_only(rt):
    g = setup(rt)
    ore(rt, 98, 8, 5, 5, amount=100)
    g.drill(9001, 100, 10, "iron-ore")
    ore(rt, 298, 8, 5, 5, amount=100000)
    g.drill(9002, 300, 10, "iron-ore")
    mine(rt, 3, 4)
    r = rt.invoke("ap_overview", {})
    groups = {gr["x1"]: gr for gr in r["groups"]}
    assert 20 <= groups[100]["ore_minutes"] < 30
    assert "ore_minutes" not in groups[300]


def test_a_patch_charted_again_keeps_its_amount_and_a_mined_out_chunk_empties(rt):
    g = setup(rt)
    ore(rt, 98, 8, 2, 2, amount=100)
    chart(rt, 3, 0)
    settle(rt)
    w = lambda: rt.lua.eval("function() local p = storage.watch.patches[1] "
                            "return {p.count, p.amount} end")()
    assert tuple(w().values()) == (4, 400)
    events(rt)
    g.dig("iron-ore", 50)
    settle(rt, 8000)                          # past RESCAN_TICKS
    chart(rt, 3, 0)
    settle(rt)
    assert tuple(w().values()) == (4, 200)    # replaced, not added
    rt.lua.execute("for _, e in ipairs(world.entities) do "
                   "if e.type == 'resource' then e.valid = false end end")
    settle(rt, 8000)
    chart(rt, 3, 0)
    settle(rt)
    assert tuple(w().values()) == (0, 0)
    assert events(rt, "resources_charted") == []


def dry_out(rt, unit):
    rt.lua.execute(f"""for _, e in ipairs(world.entities) do
      if e.unit_number == {unit} then e.mining_target = nil
        e.status = defines.entity_status.no_minable_resources end end""")


def test_a_group_with_a_quarter_of_its_drills_dry_is_raised_with_dry_drills(rt):
    g = setup(rt)
    ore(rt, 90, 8, 30, 5, amount=10000)       # a long-lasting patch under four drills
    for i in range(4):
        g.drill(9100 + i, 92 + 6 * i, 10, "iron-ore")
    assert mine(rt, 3, 1) == []
    dry_out(rt, 9100)
    assert mine(rt, 1, 1) == []               # one of four dry: under the DRY_MIN of two
    dry_out(rt, 9101)
    ev = mine(rt, 1, 1)
    assert len(ev) == 1 and ev[0]["dry_drills"] == 2 and ev[0]["drills"] == 4, ev
    assert ev[0]["resource"] == "iron-ore" and ev[0]["minutes_left"] > 45
    assert mine(rt, 2, 1) == []               # the same stage is not raised again


def test_drills_dry_when_first_seen_join_their_neighbours_group(rt):
    g = setup(rt)
    ore(rt, 90, 8, 30, 5, amount=10000)
    for i in range(3):
        g.drill(9200 + i, 92 + 6 * i, 10, "iron-ore")
    for i in (3, 4):                          # already out of ore when the mod first sees them
        g.drill(9200 + i, 92 + 6 * i, 10, "iron-ore")
        dry_out(rt, 9200 + i)
    ev = mine(rt, 3, 1)
    assert len(ev) == 1 and ev[0]["dry_drills"] == 2 and ev[0]["drills"] == 5, ev
