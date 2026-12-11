"""efficiency.lua: ap_efficiency and the sampling of the areas asked about."""
from test_observe import SCALE_HELPERS, g
from test_supply import MINE, mach

AREA = {"x1": 0, "y1": 0, "x2": 20, "y2": 20}


def prep(rt):
    rt.lua.execute(SCALE_HELPERS)
    rt.lua.execute(MINE)
    rt.game.tick = 6000
    return g(rt)


def run_ticks(rt, n):
    for _ in range(n):
        rt.game.tick += 1
        rt.m.fire("on_tick")


def set_status(e, name):
    e.status = g_status(name)


def g_status(name):
    from conftest import RT  # noqa: F401  (statuses are the fake's defines)
    return STATUS[name]


STATUS = {}


def statuses(rt):
    STATUS.update({k: v for k, v in rt.lua.globals().defines.entity_status.items()})


def test_utilisation_is_the_share_of_samples_working_and_states_add_up(rt):
    prep(rt)
    statuses(rt)
    a = mach(rt, 20, 4.5, 4.5, "working", "iron-gear-wheel", {"iron-plate": 10}, 0.5)
    b = mach(rt, 21, 8.5, 4.5, "no_ingredients", "iron-gear-wheel", {}, 0.5)
    r = rt.invoke("ap_efficiency", AREA)
    assert r["ok"] and r["samples"] == 1 and r["window_s"] == 0.5
    run_ticks(rt, 300)
    b.status = STATUS["working"]
    run_ticks(rt, 300)
    r = rt.invoke("ap_efficiency", {**AREA, "seconds": 60})
    grp = r["groups"][0]
    assert grp["name"] == "assembling-machine-1" and grp["recipe"] == "iron-gear-wheel"
    assert grp["count"] == 2 and grp["speed"] == 0.5
    # a: always working; b: starved for the first half
    assert 0.72 <= grp["utilisation"] <= 0.78
    assert abs(sum(grp["states"].values()) - 1) < 0.02
    assert grp["states"]["no_ingredients"] > 0.2
    # full speed: 2 machines x (2 plates / 0.5 s x 0.5) = 4 plates/s in, 2 gears/s out
    assert grp["full_in"]["iron-plate"] == 4 and grp["full_out"]["iron-gear-wheel"] == 2
    assert r["utilisation"] == grp["utilisation"]
    assert 10 <= r["window_s"] <= 11


def test_window_covers_only_the_last_seconds(rt):
    prep(rt)
    statuses(rt)
    a = mach(rt, 20, 4.5, 4.5, "no_power", "iron-gear-wheel", {}, 0.5)
    rt.invoke("ap_efficiency", AREA)
    run_ticks(rt, 600)
    a.status = STATUS["working"]
    run_ticks(rt, 600)
    a.status = STATUS["working"]
    run_ticks(rt, 600)
    last = rt.invoke("ap_efficiency", {**AREA, "seconds": 8})["groups"][0]
    assert last["utilisation"] == 1
    whole = rt.invoke("ap_efficiency", {**AREA, "seconds": 60})["groups"][0]
    assert 0.6 < whole["utilisation"] < 0.7 and whole["states"]["no_power"] > 0.3


def test_drills_and_furnaces_and_labs_are_groups(rt):
    G = prep(rt)
    mach(rt, 30, 4, 9, "working", "iron-plate", {"iron-ore": 4}, 1, "stone-furnace", "furnace")
    G.drill(40, 4, 14, "working", "iron-ore")
    G.drill(41, 8, 14, "no_minable_resources", None)
    r = rt.invoke("ap_efficiency", AREA)
    by = {(x["name"], x["recipe"]): x for x in r["groups"]}
    assert by[("stone-furnace", "iron-plate")]["utilisation"] == 1
    assert by[("electric-mining-drill", "iron-ore")]["full_out"]["iron-ore"] == 0.5
    assert by[("electric-mining-drill", "no resource")]["states"] == {"no_resource": 1}


def test_belts_crossing_the_edge_give_flow_and_lane_fill(rt):
    G = prep(rt)
    t = rt.lua.table_from
    outside = G.belt(60, -0.5, 5.5, "east", t({}), t({}))
    edge = G.belt(61, 0.5, 5.5, "east", t({"iron-plate": 2}), t({"iron-plate": 4}))
    inner = G.belt(62, 1.5, 5.5, "east", t({}), t({}))
    G.link(outside, edge)
    G.link(edge, inner)
    r = rt.invoke("ap_efficiency", AREA)
    assert r["imports"] == {"iron-plate": 11.25} and r["exports"] == {}
    b = r["belts"][0]
    assert b["kind"] == "in" and b["belt"] == "transport-belt" and b["capacity_s"] == 15
    assert b["lane_fill"] == {"left": 0.5, "right": 1.0} and b["fill"] == 0.75


def test_sampling_only_every_sample_ticks_and_only_for_asked_areas(rt):
    prep(rt)
    mach(rt, 20, 4.5, 4.5, "working", "iron-gear-wheel", {}, 0.5)
    run_ticks(rt, 600)   # nobody asked: nothing stored
    assert rt.lua.eval("storage.efficiency") is None
    rt.invoke("ap_efficiency", AREA)
    run_ticks(rt, 300)
    r = rt.invoke("ap_efficiency", {**AREA, "seconds": 600})
    assert r["samples"] == 11    # the first sample plus one every 30 ticks


def test_unasked_areas_expire_and_at_most_four_are_watched(rt):
    prep(rt)
    mach(rt, 20, 4.5, 4.5, "working", "iron-gear-wheel", {}, 0.5)
    for i in range(6):
        rt.invoke("ap_efficiency", {"x1": 0, "y1": 0, "x2": 20 + i, "y2": 20})
    assert rt.lua.eval("(function() local n = 0 for _ in pairs(storage.efficiency.areas) "
                       "do n = n + 1 end return n end)()") == 4
    rt.game.tick += 40000
    run_ticks(rt, 30)
    assert rt.lua.eval("next(storage.efficiency.areas)") is None


def test_bad_arguments(rt):
    prep(rt)
    assert rt.invoke("ap_efficiency", {**AREA, "seconds": 0})["ok"] is False
    assert rt.invoke("ap_efficiency", {"x1": 0})["ok"] is False
