"""belt_line.lua / belts.lua: ap_belt_line, the belt line through one belt as facts."""
import pytest
from test_contamination import crt  # noqa: F401  (the fixture: Lua helpers chain, carry, ...)
from test_watch import settle, start


def inserter(rt, unit, x, y, pick, drop, held=None):
    return rt.lua.globals().inserter(unit, x, y, pick, drop, held)


def t(rt, d):
    return rt.lua.table_from(d)


def line(rt, n=5, left=None, right=None, x=0.5, y=10.5, first=100):
    g = rt.lua.globals()
    belts = g.chain(first, x, y, n, t(rt, {}))
    for b in belts.values():
        g.carry(b, t(rt, left or {}), t(rt, right or {}))
    return belts


def read(rt, unit=None, **args):
    start(rt)
    if unit is not None:
        args["unit_number"] = unit
    return rt.invoke("ap_belt_line", args)


def test_a_plain_line_gives_ends_tiers_length_and_lanes(crt):
    line(crt, 5, {"iron-plate": 3}, {"copper-plate": 2})
    r = read(crt, 102)
    assert r["line"]["start"] == {"x": 0.5, "y": 10.5} and r["line"]["end"] == {"x": 4.5, "y": 10.5}
    assert r["line"]["belts"] == 5 and r["line"]["length"] == 5
    assert r["line"]["tiers"] == {"transport-belt": 5}
    assert r["lanes"]["left"]["items"] == {"iron-plate": 15}
    assert r["lanes"]["right"]["items"] == {"copper-plate": 10}
    assert r["lanes"]["left"]["fill"] == 0.75 and r["lanes"]["left"]["belts_with_items"] == 5
    assert r["head"]["left"] == {"iron-plate": 15} and r["tail"]["right"] == {"copper-plate": 10}
    assert "truncated" not in r and "loop" not in r


def test_the_same_line_from_a_position_and_from_the_far_end(crt):
    line(crt, 5, {"iron-plate": 1})
    a = read(crt, 100)
    b = read(crt, x=3.5, y=10.5)
    c = read(crt, 104)
    assert a["line"] == b["line"] == c["line"]


def test_an_inserter_dropping_on_the_line_is_an_entry_on_the_far_lane(crt):
    belts = line(crt, 5, {"iron-plate": 1})
    chest = crt.add_entity(name="wooden-chest", type="container", x=2.5, y=8, unit_number=300)
    # north of the belt at y 10.5 -> drops on the far, south, lane: the right one (facing east)
    ins = inserter(crt, 301, 2.5, 9.5, chest, belts[3], "copper-plate")
    r = read(crt, 100)
    (e,) = [x for x in r["entries"] if x["kind"] == "inserter"]
    assert e["lane"] == "right" and e["item"] == "copper-plate"
    assert e["drops_on"] == {"x": 2.5, "y": 10.5} and e["unit_number"] == 301
    assert e["from"]["name"] == "wooden-chest"
    assert ins is not None


def test_an_inserter_from_the_other_side_drops_on_the_left_lane(crt):
    belts = line(crt, 5)
    chest = crt.add_entity(name="wooden-chest", type="container", x=2.5, y=13, unit_number=300)
    inserter(crt, 301, 2.5, 11.5, chest, belts[3], "iron-plate")
    r = read(crt, 100)
    (e,) = [x for x in r["entries"] if x["kind"] == "inserter"]
    assert e["lane"] == "left"


def test_a_side_load_is_an_entry_on_the_near_lane(crt):
    belts = line(crt, 5, {"iron-plate": 1})
    g = crt.lua.globals()
    # coal belts coming from the south at x 2.5 into belt 102: the near lane is the right one
    c1 = g.belt(110, 2.5, 12.5, "north", t(crt, {"coal": 2}), t(crt, {"coal": 1}))
    c2 = g.belt(111, 2.5, 11.5, "north", t(crt, {"coal": 2}), t(crt, {}))
    g.link(c1, c2)
    g.link(c2, belts[3])
    r = read(crt, 100)
    (e,) = [x for x in r["entries"] if x["kind"] == "side_load"]
    assert e["lane"] == "right" and e["at"] == {"x": 2.5, "y": 10.5}
    assert e["from"] == {"x": 2.5, "y": 11.5} and e["carries"] == {"coal": 2}
    assert r["line"]["belts"] == 5          # the coal belts are not part of the line
    # read from the coal belt: that line is two belts, and it side-loads into the iron line
    r2 = read(crt, 110)
    assert r2["line"]["belts"] == 2
    (x,) = [x for x in r2["exits"] if x["kind"] == "side_load_into"]
    assert x["lane"] == "right" and x["joins"] == {"x": 2.5, "y": 10.5}


def test_a_side_load_from_the_north_fills_the_left_lane(crt):
    belts = line(crt, 5)
    g = crt.lua.globals()
    c1 = g.belt(110, 2.5, 8.5, "south", t(crt, {"coal": 2}), t(crt, {}))
    c2 = g.belt(111, 2.5, 9.5, "south", t(crt, {"coal": 2}), t(crt, {}))
    g.link(c1, c2)
    g.link(c2, belts[3])
    r = read(crt, 100)
    (e,) = [x for x in r["entries"] if x["kind"] == "side_load"]
    assert e["lane"] == "left"


def test_a_curve_keeps_the_lanes_and_is_part_of_the_line(crt):
    belts = line(crt, 3, {"iron-plate": 1})
    g = crt.lua.globals()
    # belt 103 turns the line south: it takes belt 102 from behind-the-side (no belt behind it)
    turn = g.belt(103, 3.5, 10.5, "south", t(crt, {}), t(crt, {}))
    turn.belt_shape = "right"
    g.link(belts[3], turn)
    down = g.belt(104, 3.5, 11.5, "south", t(crt, {}), t(crt, {}))
    g.link(turn, down)
    r = read(crt, 100)
    assert r["line"]["belts"] == 5 and not r.get("entries")


def test_a_splitter_is_listed_with_its_filter_and_priorities(crt):
    belts = line(crt, 3, {"iron-plate": 1})
    g = crt.lua.globals()
    sp = g.belt(120, 3.5, 10.5, "east", t(crt, {}), t(crt, {}),
                t(crt, {"name": "splitter", "type": "splitter"}))
    sp.splitter_filter = t(crt, {"name": "iron-plate"})
    sp.splitter_output_priority = "left"
    sp.splitter_input_priority = "none"
    g.link(belts[3], sp)
    o1 = g.belt(121, 4.5, 10.5, "east", t(crt, {}), t(crt, {}))
    o2 = g.belt(122, 4.5, 9.5, "east", t(crt, {}), t(crt, {}))
    g.link(sp, o1)
    g.link(sp, o2)
    r = read(crt, 100)
    (s,) = [x for x in r["entries"] if x["kind"] == "splitter"]
    assert s["filter"] == "iron-plate" and s["output_priority"] == "left"
    assert "input_priority" not in s and s["outputs"] == 2
    assert r["branches"] == 1 and len(r["ends"]) == 2


def test_an_underground_pair_is_followed_and_its_gap_counted(crt):
    belts = line(crt, 2, {"iron-plate": 1})
    g = crt.lua.globals()
    a = g.belt(130, 2.5, 10.5, "east", t(crt, {}), t(crt, {}),
               t(crt, {"name": "underground-belt", "type": "underground-belt", "ug": "input"}))
    b = g.belt(131, 6.5, 10.5, "east", t(crt, {}), t(crt, {}),
               t(crt, {"name": "underground-belt", "type": "underground-belt", "ug": "output"}))
    a.underground_belt_neighbour, b.underground_belt_neighbour = b, a
    g.link(belts[2], a)
    tail = g.belt(132, 7.5, 10.5, "east", t(crt, {}), t(crt, {}))
    g.link(b, tail)
    r = read(crt, 100)
    assert r["line"]["belts"] == 5 and r["line"]["length"] == 8
    assert r["line"]["tiers"] == {"transport-belt": 3, "underground-belt": 2}


def test_exits_list_inserters_with_their_machine_and_the_line_end(crt):
    belts = line(crt, 5, {"iron-plate": 2})
    asm = crt.add_entity(name="assembling-machine-1", type="assembling-machine", x=2.5, y=14,
                         unit_number=200, recipe="iron-gear-wheel")
    inserter(crt, 201, 2.5, 11.5, belts[3], asm)
    chest = crt.add_entity(name="wooden-chest", type="container", x=5.5, y=10.5, unit_number=300)
    r = read(crt, 100)
    ins = [x for x in r["exits"] if x["kind"] == "inserter"]
    assert ins[0]["to"]["name"] == "assembling-machine-1" and ins[0]["to"]["recipe"] == "iron-gear-wheel"
    assert ins[0]["picks_from"] == {"x": 2.5, "y": 10.5}
    (end,) = [x for x in r["exits"] if x["kind"] == "end"]
    assert end["what"] == "wooden-chest" and end["at"] == {"x": 4.5, "y": 10.5}
    assert chest is not None


def test_a_line_end_on_open_ground_says_so(crt):
    line(crt, 3)
    r = read(crt, 100)
    (end,) = [x for x in r["exits"] if x["kind"] == "end"]
    assert end["what"] == "open ground"


def test_the_walk_is_capped_and_says_truncated(crt):
    line(crt, 30, {"iron-plate": 1})
    r = read(crt, 115, max_belts=10)
    assert r["truncated"] is True and r["line"]["belts"] == 10
    assert not [x for x in r["exits"] if x["kind"] == "end"]    # the cut is not a line end


def test_a_loop_is_marked(crt):
    belts = line(crt, 4)
    crt.lua.globals().link(belts[4], belts[1])
    r = read(crt, 100)
    assert r["loop"] is True and r["line"]["belts"] == 4


def bad(r):
    assert r["ok"] is False and r["error"] == "bad_args", r
    return r["detail"]


def test_not_a_belt_or_too_far_is_refused(crt):
    line(crt, 3)
    crt.add_entity(name="wooden-chest", type="container", x=2.5, y=8, unit_number=300)
    start(crt)
    assert "no belt there" in bad(crt.invoke("ap_belt_line", {"unit_number": 300}))
    assert "no belt there" in bad(crt.invoke("ap_belt_line", {"x": 40.5, "y": 40.5}))
    near = bad(crt.invoke("ap_belt_line", {"x": 20.5, "y": 10.5}))   # the nearest are listed
    assert "no belt there" in near and "nearest: transport-belt 102 at (2.5, 10.5)" in near
    crt.lua.globals().chain(500, 200.5, 10.5, 2, t(crt, {}))
    far = bad(crt.invoke("ap_belt_line", {"unit_number": 500}))
    assert "farther than" in far and "is at (200.5, 10.5)" in far
    bad(crt.invoke("ap_belt_line", {}))
    bad(crt.invoke("ap_belt_line", {"unit_number": 100, "max_belts": 0}))


# ------------------------------------------------------------------ measured flow and lane state

def moving(rt, b, lane, n_items, every, item="iron-plate"):
    """Lane `lane` (1 left, 2 right) of belt b holds n_items; one leaves every `every` ticks (0:
    none moves)."""
    fn = rt.lua.eval("""function(n, every, item)
      return function(tick)
        local base = every > 0 and math.floor(tick / every) or 0
        local out = {}
        for j = 0, n - 1 do out[#out + 1] = {item, base + j} end
        return out
      end
    end""")(n_items, every, item)
    b.get_transport_line(lane).moving = fn
    b.get_transport_line(lane).contents[item] = n_items


def test_the_first_read_starts_measuring_and_a_later_one_gives_flow_and_state(crt):
    belts = line(crt, 5)
    moving(crt, belts[3], 1, 4, 8)      # full and moving at 7.5/s: saturated
    moving(crt, belts[3], 2, 4, 0)      # full and still: backed up
    r = read(crt, 102)
    assert r["flow"]["measuring"] is True and r["flow"]["ready_in_s"] == 2
    assert r["flow"]["at"] == {"x": 2.5, "y": 10.5}
    assert r["lanes"]["left"]["capacity_per_s"] == 7.5
    assert "flow_per_s" not in r["lanes"]["left"] and "state" not in r["lanes"]["left"]
    settle(crt, 300)
    r = crt.invoke("ap_belt_line", {"unit_number": 102})
    left, right = r["lanes"]["left"], r["lanes"]["right"]
    assert 7.0 <= left["flow_per_s"] <= 8.0 and left["state"] == "saturated", left
    assert left["flow_items"]["iron-plate"] == left["flow_per_s"]
    assert right["flow_per_s"] == 0 and right["state"] == "backed_up", right
    assert r["flow"]["measured_s"] >= 4


def test_a_thin_moving_lane_is_flowing_and_an_empty_one_empty(crt):
    belts = line(crt, 5)
    moving(crt, belts[1], 1, 2, 16)
    read(crt, 100)
    settle(crt, 300)
    r = crt.invoke("ap_belt_line", {"unit_number": 100})
    assert r["lanes"]["left"]["state"] == "flowing" and 3 <= r["lanes"]["left"]["flow_per_s"] <= 4.5
    assert r["lanes"]["right"]["state"] == "empty"


def test_waiting_consumers_on_a_thin_line_are_starved_and_demand_is_given(crt):
    belts = line(crt, 5)
    asm = crt.add_entity(name="assembling-machine-1", type="assembling-machine", x=2.5, y=14,
                         unit_number=200, recipe="iron-gear-wheel")
    ins = inserter(crt, 201, 2.5, 11.5, belts[3], asm)
    ins.status = crt.lua.globals().defines.entity_status.waiting_for_source_items
    r = read(crt, 100)
    assert r["consumers_waiting"] == 1
    assert r["lanes"]["left"]["state"] == "starved"   # told before any flow is measured
    assert set(r["demand_per_s"]) == {"iron-plate"} and r["demand_per_s"]["iron-plate"] > 0


def test_a_far_belt_is_read_when_a_working_radar_covers_its_chunk(crt):
    g = crt.lua.globals()
    g.chain(500, 200.5, 10.5, 3, t(crt, {"coal": 1}))
    start(crt)
    r = crt.invoke("ap_belt_line", {"unit_number": 500})
    assert r["ok"] is False and "radars watch" in r["detail"]
    radar = crt.add_entity(name="radar", type="radar", x=180.5, y=10.5, unit_number=600,
                           status=g.defines.entity_status.working)
    radar.prototype.max_distance_of_nearby_sector_revealed = 3   # chunks 2..8 around chunk 5
    r = crt.invoke("ap_belt_line", {"unit_number": 500})
    assert r["ok"] is True and r["remote"] == "radar" and r["line"]["belts"] == 3
    radar.status = g.defines.entity_status.no_power           # an unpowered radar watches nothing
    assert crt.invoke("ap_belt_line", {"unit_number": 500})["ok"] is False
    radar.status = g.defines.entity_status.working
    crt.world.uncharted["6,0"] = True                         # covered but not charted
    assert crt.invoke("ap_belt_line", {"unit_number": 500})["ok"] is False


# ------------------------------------------------------------------ junction risks

def iron_line_with_gears(rt, right=None):
    """Belts 100..104 east along y 10.5, iron plates on the left lane (and `right` on the right),
    an inserter at the end into a gear assembler."""
    from test_contamination import iron_line
    belts, asm = iron_line(rt)
    g = rt.lua.globals()
    for b in belts.values():
        g.carry(b, t(rt, {"iron-plate": 3}), t(rt, right or {}))
    return belts


def side_load(rt, belts, item):
    """Two belts from the south at x 2.5 into belt 102, carrying `item` (both lanes)."""
    g = rt.lua.globals()
    c1 = g.belt(110, 2.5, 12.5, "north", t(rt, {item: 2}), t(rt, {item: 1}))
    c2 = g.belt(111, 2.5, 11.5, "north", t(rt, {item: 2}), t(rt, {}))
    g.link(c1, c2)
    g.link(c2, belts[3])


def test_coal_side_loaded_onto_an_iron_line_is_a_junction_risk(crt):
    belts = iron_line_with_gears(crt, {"iron-plate": 2})
    side_load(crt, belts, "coal")
    r = read(crt, 100)
    (j,) = r["junction_risks"]
    assert j["kind"] == "side_load" and j["at"] == {"x": 2.5, "y": 10.5}
    assert j["joins_lane"] == "right" and j["items"] == ["coal"] and j["unwanted"] == ["coal"]
    assert j["mixes_with"] == ["iron-plate"] and j["from"] == {"x": 2.5, "y": 11.5}
    assert j["why"].startswith("a side-load from the south fills the right lane whenever it has "
                               "a gap; consumers downstream take only iron-plate, not coal")


def test_a_side_load_of_the_same_item_is_no_risk(crt):
    belts = iron_line_with_gears(crt, {"iron-plate": 2})
    side_load(crt, belts, "iron-plate")
    assert "junction_risks" not in read(crt, 100)


def test_a_side_load_onto_an_empty_lane_the_consumers_take_is_no_risk(crt):
    belts = iron_line_with_gears(crt)          # the right lane is empty
    side_load(crt, belts, "coal")
    boiler = crt.add_entity(name="boiler", type="boiler", x=6.5, y=14, unit_number=310)
    crt.lua.eval("function(e) e.prototype.burner_prototype = {fuel_categories = {chemical = true}} "
                 "prototypes.item = prototypes.item or {} "
                 "prototypes.item.coal = {fuel_category = 'chemical', fuel_value = 4e6} end")(boiler)
    crt.lua.globals().inserter(311, 4.5, 11.5, belts[5], boiler)
    assert "junction_risks" not in read(crt, 100)


def test_an_inserter_dropping_an_item_nobody_downstream_takes_is_a_risk(crt):
    belts = iron_line_with_gears(crt)
    inserter(crt, 320, 1.5, 11.5, None, belts[2], "copper-plate")
    (j,) = read(crt, 100)["junction_risks"]
    assert j["kind"] == "inserter" and j["unwanted"] == ["copper-plate"]
    assert j["joins_lane"] == "left" and "mixes_with" not in j


def test_an_inserter_or_a_point_beside_a_belt_reads_that_belt(crt):
    belts = line(crt, 5)
    chest = crt.add_entity(name="wooden-chest", type="container", x=2.5, y=8, unit_number=300)
    inserter(crt, 301, 2.5, 9.5, chest, belts[3])
    start(crt)
    r = crt.invoke("ap_belt_line", {"unit_number": 301})
    assert r["line"]["belts"] == 5 and r["started_from"] == "inserter 301's drop belt"
    r = crt.invoke("ap_belt_line", {"x": 3.5, "y": 11.5})      # one tile off the line
    assert r["line"]["belts"] == 5 and r["started_from"] == "nearest belt, 1 tile away"
    assert r["snapped_from"] == {"x": 3.5, "y": 11.5}
    assert "started_from" not in crt.invoke("ap_belt_line", {"x": 2.5, "y": 10.5})
