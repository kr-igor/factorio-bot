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
