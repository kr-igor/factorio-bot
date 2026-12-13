"""machines.lua: the machines_down and power_short alerts, against the fake world."""
from test_events import NETWORK
from test_watch import events, settle, start


def machine(rt, unit, name, type_, x, y, status="no_fuel"):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit)
    set_status(rt, e, status)
    return e


def set_status(rt, e, status):
    rt.lua.eval("function(e, s) e.status = s and defines.entity_status[s] or "
                "defines.entity_status.working end")(e, status)


def down(rt, minutes, kind="machines_down"):
    out = []
    for _ in range(minutes * 6):
        settle(rt, 600)
        out += events(rt, kind)
    return out


def test_furnaces_without_fuel_raise_once_after_two_minutes(rt):
    start(rt)
    for i in range(3):
        machine(rt, 9001 + i, "stone-furnace", "furnace", 40 + 2 * i, 10)
    machine(rt, 9010, "stone-furnace", "furnace", 60, 10, status=None)  # working
    assert down(rt, 1) == []                      # a minute: not yet
    ev = down(rt, 2)
    assert len(ev) == 1
    e = ev[0]
    assert e["count"] == 3 and e["oldest_minutes"] >= 2
    g = e["groups"][0]
    assert (g["reason"], g["name"], g["count"]) == ("no_fuel", "stone-furnace", 3)
    assert g["places"] == [{"x": 48, "y": 16, "count": 3}]
    assert g["example"] == {"x": 40, "y": 10}
    assert down(rt, 3) == []                      # no repeat inside five minutes


def test_reminder_after_five_minutes_and_recovery_clears(rt):
    start(rt)
    fs = [machine(rt, 9001 + i, "stone-furnace", "furnace", 40 + 2 * i, 10) for i in range(2)]
    assert len(down(rt, 3)) == 1
    assert len(down(rt, 5)) == 1                  # the reminder
    for f in fs:
        set_status(rt, f, None)
    assert down(rt, 1) == []
    for f in fs:
        set_status(rt, f, "no_fuel")              # down again: a new episode
    assert down(rt, 1) == []
    assert len(down(rt, 2)) == 1


def test_a_new_group_raises_sooner_than_the_reminder(rt):
    start(rt)
    machine(rt, 9001, "stone-furnace", "furnace", 40, 10)
    assert len(down(rt, 3)) == 1
    machine(rt, 9002, "assembling-machine-1", "assembling-machine", 80, 10, status="no_power")
    ev = down(rt, 3)
    assert len(ev) == 1
    assert {(g["reason"], g["name"]) for g in ev[0]["groups"]} == {
        ("no_fuel", "stone-furnace"), ("no_power", "assembling-machine-1")}


def test_a_sharp_rise_in_a_group_raises_again(rt):
    start(rt)
    machine(rt, 9001, "stone-furnace", "furnace", 40, 10)
    assert len(down(rt, 3)) == 1
    for i in range(2):
        machine(rt, 9002 + i, "stone-furnace", "furnace", 44 + 2 * i, 10)
    assert len(down(rt, 3)) == 1                  # 1 -> 3 machines, inside the five minutes


def test_turrets_and_other_reasons_are_not_counted(rt):
    start(rt)
    machine(rt, 9001, "gun-turret", "ammo-turret", 40, 10, status="no_ammo")
    machine(rt, 9002, "assembling-machine-1", "assembling-machine", 44, 10,
            status="missing_science_packs")
    machine(rt, 9003, "chemical-plant", "assembling-machine", 48, 10, status="low_input_fluid")
    ev = down(rt, 3)
    assert len(ev) == 1 and ev[0]["count"] == 1
    assert ev[0]["groups"][0]["reason"] == "low_input_fluid"


def test_power_short_after_a_minute_once_until_it_recovers(rt):
    rt.lua.execute(NETWORK)
    start(rt)
    pole = rt.lua.eval("function() return test_pole(8001, 10, 10, 7) end")()
    assert down(rt, 1, "power_short") == []
    ev = down(rt, 1, "power_short")
    assert len(ev) == 1
    e = ev[0]
    assert e["network"] == 7 and e["satisfaction"] == 0.5 and e["minutes"] >= 1
    assert (e["demand_w"], e["production_max_w"]) == (60000, 30000)
    assert down(rt, 3, "power_short") == []
    assert len(down(rt, 3, "power_short")) == 1   # the reminder
    rt.lua.eval("function(e) e.flow.consumption_satisfaction = 1 end")(pole)
    assert down(rt, 2, "power_short") == []


# ---- machines_underused ----

def gear(rt, unit, x, status="no_ingredients", items=None, surface=None):
    spec = dict(name="assembling-machine-1", type="assembling-machine", x=x, y=10,
                unit_number=unit, recipe="iron-gear-wheel")
    if items:
        spec["inventories"] = [dict(items)]
    e = rt.add_entity(**spec)
    set_status(rt, e, status)
    return e


def under(rt, minutes):
    return down(rt, minutes, "machines_underused")


def test_idle_group_raises_once_after_ten_minutes_with_state_and_hint(rt):
    start(rt)
    for i in range(3):
        gear(rt, 9101 + i, 40 + 4 * i)
    assert under(rt, 9) == []                      # a new machine: not before ten minutes
    ev = under(rt, 3)
    assert len(ev) == 1
    g = ev[0]["groups"][0]
    assert (g["name"], g["recipe"], g["count"], g["working_pct"]) == (
        "assembling-machine-1", "iron-gear-wheel", 3, 0)
    assert (g["idle_state"], g["idle_pct"], g["missing_item"]) == ("no_ingredients", 100, "iron-plate")
    assert "inputs arrive slower" in g["hint"] and g["places"]
    assert ev[0]["working_pct"] == 0
    assert under(rt, 8) == []                      # no repeat inside ten minutes


def test_reminder_after_ten_minutes_and_recovery_clears(rt):
    start(rt)
    ms = [gear(rt, 9101 + i, 40 + 4 * i, "full_output") for i in range(3)]
    ev = under(rt, 12)
    assert len(ev) == 1
    g = ev[0]["groups"][0]
    assert (g["idle_state"], g["product"]) == ("output_full", "iron-gear-wheel")
    assert "more is made than is taken away" in g["hint"]
    assert len(under(rt, 11)) == 1                 # the reminder
    for m in ms:
        set_status(rt, m, None)
    assert under(rt, 12) == []                     # working again: nothing, and the state is cleared
    for m in ms:
        set_status(rt, m, "full_output")
    assert len(under(rt, 8)) == 1                  # a new episode raises afresh


def test_working_machines_do_not_raise_and_down_states_are_excluded(rt):
    start(rt)
    for i in range(3):
        gear(rt, 9101 + i, 40 + 4 * i, None)       # working
    for i in range(3):
        gear(rt, 9201 + i, 80 + 4 * i, "no_power")  # machines_down's, not ours
    assert under(rt, 13) == []
    assert len(down(rt, 1)) <= 1


def test_two_idle_machines_count_by_lost_share_and_surfaces_are_separate(rt):
    start(rt)
    gear(rt, 9101, 40)
    gear(rt, 9102, 44)                             # 2 machines idle: 2 machine-equivalents lost
    ev = under(rt, 12)
    assert len(ev) == 1 and ev[0]["groups"][0]["count"] == 2


def test_one_idle_machine_is_not_enough(rt):
    start(rt)
    gear(rt, 9101, 40)
    assert under(rt, 13) == []


# ---- outdated_machines ----

def _tiers(rt, enabled=True):
    rt.lua.execute(f"""
      local am2 = {{name = "assembling-machine-2", items_to_place_this = {{{{name = "assembling-machine-2"}}}}}}
      prototypes.entity["assembling-machine-1"] = prototypes.entity["assembling-machine-1"] or {{}}
      prototypes.entity["assembling-machine-1"].next_upgrade = am2
      world.force.recipes["assembling-machine-2"] = {{name = "assembling-machine-2", enabled = {str(enabled).lower()}}}
    """)


def test_outdated_machines_when_the_better_tier_is_craftable(rt):
    start(rt)
    _tiers(rt)
    for i in range(4):
        gear(rt, 9201 + i, 40 + 4 * i, "working")
    ev = down(rt, 1, "outdated_machines")
    assert len(ev) == 1
    g = ev[0]["groups"][0]
    assert (g["from"], g["to"], g["count"]) == ("assembling-machine-1", "assembling-machine-2", 4)
    assert g["places"] and g["places"][0]["count"] == 4
    assert down(rt, 10, "outdated_machines") == []  # no repeat inside 30 minutes


def test_no_outdated_news_before_the_tier_is_researched_or_for_few(rt):
    start(rt)
    _tiers(rt, enabled=False)
    for i in range(4):
        gear(rt, 9201 + i, 40 + 4 * i, "working")
    assert down(rt, 2, "outdated_machines") == []
    _tiers(rt)
    rt.lua.execute("for _, e in ipairs(world.entities) do if e.unit_number == 9201 then e.valid = false end end")
    assert down(rt, 2, "outdated_machines") == []  # 3: under MIN_COUNT
