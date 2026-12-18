"""actions/trains.lua (set_train_stop, set_schedule), scripts/trains.lua (ap_trains, the train_stuck
alert) against the fake world. The fake trains, stops and schedules have the 2.1.25 API shapes
measured on the test server: LuaTrain {id, state, manual_mode, speed, front_stock, carriages,
locomotives = {front_movers, back_movers}, get_schedule(), station, path_end_stop, get_contents()},
LuaSchedule {current, add_record{station, wait_conditions}, clear_records(), get_records(),
go_to_station(i)}, train stops with backer_name, trains_limit, trains_count, connected_rail."""
import pytest

from conftest import RT, to_lua
from test_watch import events, settle, start

SETUP = r"""
local registry = {trains = {}, stops = {}, next_id = 1}
game.train_manager = {
  calls = 0,
  get_trains = function(f)
    game.train_manager.calls = game.train_manager.calls + 1
    local out = {}
    for _, t in ipairs(registry.trains) do if t.valid then out[#out + 1] = t end end
    return out
  end,
  get_train_stops = function(f)
    local out = {}
    for _, s in ipairs(registry.stops) do if s.valid then out[#out + 1] = s end end
    return out
  end,
}
local function schedule()
  local sch = {current = 1, records = {}}
  function sch.add_record(r)
    sch.records[#sch.records + 1] = {station = r.station, wait_conditions = r.wait_conditions,
                                     temporary = false, allows_unloading = true}
  end
  function sch.clear_records() sch.records = {}; sch.current = 1 end
  function sch.get_records() return sch.records end
  function sch.go_to_station(i) sch.current = i end
  return sch
end

return {
  registry = registry,
  stop = function(unit, name, x, y)
    local e = world.add_entity({name = "train-stop", type = "train-stop", x = x, y = y,
                                unit_number = unit, half = 1})
    e.backer_name, e.trains_count, e.direction = name, 0, 4
    e.connected_rail = {}
    e.get_stopped_train = function() return nil end
    registry.stops[#registry.stops + 1] = e
    return e
  end,
  train = function(unit, x, y, opts)
    opts = opts or {}
    local loco = world.add_entity({name = "locomotive", type = "locomotive", x = x, y = y,
                                   unit_number = unit, half = 1})
    local fuel = opts.fuel == nil and 5 or opts.fuel
    loco.get_fuel_inventory = function()
      return {get_contents = function()
        return fuel > 0 and {{name = "coal", count = fuel, quality = "normal"}} or {}
      end}
    end
    loco.burner = {remaining_burning_fuel = 0}
    local sch = schedule()
    local t = {id = registry.next_id, valid = true, state = defines.train_state[opts.state or
              "on_the_path"], manual_mode = opts.manual or false, speed = opts.speed or 0,
              front_stock = loco, carriages = {loco}, locomotives = {front_movers = {loco},
              back_movers = {}}, get_contents = function() return opts.cargo or {} end,
              get_fluid_contents = function() return {} end, get_schedule = function() return sch end}
    registry.next_id = registry.next_id + 1
    loco.train = t
    registry.trains[#registry.trains + 1] = t
    return t, loco
  end,
}
"""


@pytest.fixture
def tr():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "trains", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    rt.fake = rt.lua.execute(SETUP)
    return rt


def mk_stop(rt, unit, name, x, y):
    return rt.fake.stop(unit, name, x, y)


def mk_train(rt, unit, x, y, **opts):
    return rt.fake.train(unit, x, y, rt.lua.table_from(opts))


def py(rt, v):
    return rt.m.to_py(v)


def run(rt, kind, cid="t1", **args):
    tick = rt.game.tick
    r = rt.act(cid, kind, args)
    if r.get("ok") is False:
        return r
    s = rt.status(cid)
    assert s["status"] != "running" and rt.game.tick == tick  # instant
    return s


def blocked(s, reason):
    assert s["status"] == "blocked" and s["reason"] == reason, s


def bad(s):
    assert s.get("error") == "bad_args" or s.get("status") == "error" or s.get("ok") is False, s
    return str(s)


# ------------------------------------------------------------------ set_train_stop

def test_set_train_stop_name_and_limit(tr):
    e = mk_stop(tr, 70, "old", 3, 0)
    s = run(tr, "set_train_stop", unit_number=70, name="Iron", limit=2)
    assert s["status"] == "finished" and s["report"]["ticks"] == 0
    assert e.backer_name == "Iron" and e.trains_limit == 2
    assert s["report"]["stop"] == {"name": "Iron", "limit": 2, "trains": 0}
    run(tr, "set_train_stop", cid="t2", unit_number=70, limit=-1)
    assert e.trains_limit is None and e.backer_name == "Iron"
    s = run(tr, "set_train_stop", cid="t3", unit_number=70, limit=0)
    assert e.trains_limit == 0 and s["report"]["stop"]["limit"] == 0


def test_set_train_stop_refusals_change_nothing(tr):
    e = mk_stop(tr, 70, "old", 3, 0)
    far = mk_stop(tr, 71, "far", 30, 0)
    mk_train(tr, 72, 2, 2)
    wood = tr.add_entity(name="wooden-chest", type="container", x=2, y=2, unit_number=73)
    assert "give name" in bad(run(tr, "set_train_stop", cid="a", unit_number=70))
    assert "name" in bad(run(tr, "set_train_stop", cid="b", unit_number=70, name=""))
    assert "limit" in bad(run(tr, "set_train_stop", cid="c", unit_number=70, limit=1.5))
    assert "limit" in bad(run(tr, "set_train_stop", cid="d", unit_number=70, limit=-2))
    assert "not a train stop" in bad(run(tr, "set_train_stop", cid="e", unit_number=72, name="x"))
    assert "not a train stop" in bad(run(tr, "set_train_stop", cid="f", unit_number=73, name="x"))
    assert "required" in bad(run(tr, "set_train_stop", cid="g", name="x"))
    tr.world.uncharted["0,0"] = True
    blocked(run(tr, "set_train_stop", cid="h", unit_number=71, name="x"), "uncharted")
    assert e.backer_name == "old" and far.backer_name == "far"
    tr.world.uncharted["0,0"] = None
    ok = run(tr, "set_train_stop", cid="h2", unit_number=71, name="remote-stop")
    assert ok["status"] == "finished" and ok["report"]["remote"] is True
    assert far.backer_name == "remote-stop"


# ------------------------------------------------------------------ set_schedule

RECORDS = [
    {"station": "Iron", "wait": [{"type": "full"}, {"type": "inactivity", "seconds": 5,
                                                    "compare": "or"}]},
    {"station": "Plate", "wait": [{"type": "time", "seconds": 2.5},
                                  {"type": "item_count", "item": "coal", "count": 10}]},
    {"station": "Home"},
]


def test_set_schedule_replaces_the_records_and_goes_automatic(tr):
    mk_stop(tr, 70, "Iron", 3, 0)
    t, loco = mk_train(tr, 72, 2, 2, state="manual_control", manual=True)
    sch = t.get_schedule()
    sch.add_record(to_lua(tr.lua, {"station": "stale", "wait_conditions": {}}))
    s = run(tr, "set_schedule", unit_number=72, records=RECORDS)
    assert s["status"] == "finished" and s["report"]["ticks"] == 0
    recs = py(tr, sch.get_records())
    assert [r["station"] for r in recs] == ["Iron", "Plate", "Home"]
    assert recs[0]["wait_conditions"] == [{"type": "full", "compare_type": "and"},
                                          {"type": "inactivity", "ticks": 300,
                                           "compare_type": "or"}]
    w2 = recs[1]["wait_conditions"]
    assert w2[0] == {"type": "time", "ticks": 150, "compare_type": "and"}
    assert w2[1] == {"type": "item_count", "compare_type": "and", "condition": {
        "comparator": "\u2265", "constant": 10, "first_signal": {"type": "item", "name": "coal"}}}
    assert recs[2]["wait_conditions"] in ({}, [])
    assert t.manual_mode is False
    rep = s["report"]
    assert rep["train"]["id"] == t.id and rep["train"]["manual"] is False
    assert [r["station"] for r in rep["train"]["schedule"]["records"]] == ["Iron", "Plate",
                                                                          "Home"]
    assert sorted(rep["unknown_stations"]) == ["Home", "Plate"]  # no stop of that name


def test_set_schedule_mode_go_to_and_clear(tr):
    t, loco = mk_train(tr, 72, 2, 2)
    run(tr, "set_schedule", unit_number=72, records=RECORDS, mode="manual", go_to=2)
    assert t.manual_mode is True and t.get_schedule().current == 2
    s = run(tr, "set_schedule", cid="t2", unit_number=72, records=[])
    assert s["status"] == "finished" and len(t.get_schedule().get_records()) == 0
    assert s["report"]["train"]["schedule"]["records"] in ({}, [])


@pytest.mark.parametrize("records,match", [
    ("Iron", "list"),
    ([{"wait": []}], "records[1]"),
    ([{"station": ""}], "records[1]"),
    ([{"station": "A", "wait": [{"type": "sleep"}]}], "type must be"),
    ([{"station": "A", "wait": [{"type": "time"}]}], "seconds"),
    ([{"station": "A", "wait": [{"type": "time", "seconds": -1}]}], "seconds"),
    ([{"station": "A", "wait": [{"type": "item_count", "item": "no-such", "count": 1}]}],
     "item"),
    ([{"station": "A", "wait": [{"type": "item_count", "item": "coal", "count": 1,
                                 "comparator": "~"}]}], "comparator"),
    ([{"station": "A", "wait": [{"type": "item_count", "item": "coal", "count": -1}]}], "count"),
    ([{"station": "A", "wait": [{"type": "fluid_count", "fluid": "no-such", "count": 1}]}],
     "fluid"),
    ([{"station": "A", "wait": [{"type": "full", "compare": "xor"}]}], "compare"),
])
def test_set_schedule_bad_records_change_nothing(tr, records, match):
    t, _ = mk_train(tr, 72, 2, 2)
    t.get_schedule().add_record(to_lua(tr.lua, {"station": "kept", "wait_conditions": {}}))
    tr.lua.execute("prototypes.fluid = prototypes.fluid or {}; prototypes.fluid.water = "
                   "{name = 'water'}; prototypes.item.coal = prototypes.item.coal or "
                   "{name = 'coal', type = 'item', stack_size = 50}")
    assert match in bad(run(tr, "set_schedule", unit_number=72, records=records))
    assert [r["station"] for r in py(tr, t.get_schedule().get_records())] == ["kept"]


def test_set_schedule_other_refusals(tr):
    t, loco = mk_train(tr, 72, 2, 2)
    far, _ = mk_train(tr, 74, 40, 0)
    mk_stop(tr, 70, "Iron", 3, 0)
    assert "not a locomotive" in bad(run(tr, "set_schedule", cid="a", unit_number=70,
                                         records=RECORDS))
    assert "mode" in bad(run(tr, "set_schedule", cid="b", unit_number=72, records=RECORDS,
                             mode="fast"))
    assert "go_to" in bad(run(tr, "set_schedule", cid="c", unit_number=72, records=RECORDS,
                              go_to=4))
    tr.world.uncharted["1,0"] = True
    blocked(run(tr, "set_schedule", cid="d", unit_number=74, records=RECORDS), "uncharted")
    assert len(far.get_schedule().get_records()) == 0
    assert len(t.get_schedule().get_records()) == 0
    tr.world.uncharted["1,0"] = None
    ok = run(tr, "set_schedule", cid="d2", unit_number=74, records=RECORDS)
    assert ok["status"] == "finished" and ok["report"]["remote"] is True
    assert len(far.get_schedule().get_records()) == 3


# ------------------------------------------------------------------ ap_trains

def test_ap_trains_reads_trains_and_stops(tr):
    mk_stop(tr, 70, "Iron", 3, 0).trains_limit = 2
    st2 = mk_stop(tr, 71, "Plate", 9, 0)
    t, loco = mk_train(tr, 72, 2, 2, state="wait_station", speed=0.5, fuel=7)
    t.get_contents = tr.lua.eval("function() return {{name = 'iron-plate', count = 100}} end")
    t.station = tr.fake.registry.stops[1]
    st = tr.fake.registry.stops[1]
    st.get_stopped_train = tr.lua.eval("function() return nil end")
    t.get_schedule().add_record(to_lua(tr.lua, {"station": "Iron", "wait_conditions": [
        {"type": "full", "compare_type": "and"}]}))
    r = tr.invoke("ap_trains", {})
    assert r["train_count"] == 1 and r["stop_count"] == 2 and r["states"] == {"wait_station": 1}
    d = r["trains"][0]
    assert d["id"] == t.id and d["state"] == "wait_station" and d["manual"] is False
    assert d["station"] == "Iron" and d["speed"] == 30.0  # tiles per tick * 60
    assert d["locomotives"] == [72] and d["carriages"] == 1
    assert d["fuel"] == {"coal": 7} and d["cargo"]["items"] == {"iron-plate": 100}
    assert d["position"] == {"x": 2, "y": 2}
    assert d["schedule"]["records"][0]["station"] == "Iron"
    assert d["schedule"]["records"][0]["wait"][0]["type"] == "full"
    stops = {s["name"]: s for s in r["stops"]}
    assert stops["Iron"]["limit"] == 2 and stops["Plate"].get("limit") is None
    assert stops["Plate"]["connected"] is True and stops["Iron"]["unit_number"] == 70
    # filters
    assert tr.invoke("ap_trains", {"station": "Plate"})["train_count"] == 0
    assert [s["name"] for s in tr.invoke("ap_trains", {"station": "Plate"})["stops"]] == ["Plate"]
    assert tr.invoke("ap_trains", {"unit_number": 72})["train_count"] == 1
    assert tr.invoke("ap_trains", {"id": 99})["train_count"] == 0
    assert tr.invoke("ap_trains", {"id": 1})["trains"][0]["id"] == 1
    assert "bad_args" in str(tr.invoke("ap_trains", {"id": 1.5}))


def test_ap_trains_lists_trouble_first_and_caps(tr):
    for i in range(60):
        mk_train(tr, 100 + i, 2, 2, state="wait_station")
    mk_train(tr, 200, 2, 2, state="no_path")
    r = tr.invoke("ap_trains", {})
    assert r["train_count"] == 61 and len(r["trains"]) == 40 and r["more_trains"] == 21
    assert r["trains"][0]["state"] == "no_path" and r["trains"][0]["stuck"] == "no_path"
    assert len(tr.invoke("ap_trains", {"limit": 3})["trains"]) == 3


# ------------------------------------------------------------------ train_stuck

def stuck(rt, n=3):
    out = []
    for _ in range(n):
        settle(rt, 600)
        out += events(rt, "train_stuck")
    return out


def test_no_path_is_reported_once_after_two_checks(tr):
    start(tr)
    t, loco = mk_train(tr, 72, 40, 12, state="no_path")
    t.get_schedule().add_record(to_lua(tr.lua, {"station": "Beta", "wait_conditions": {}}))
    ev = stuck(tr, 4)
    assert len(ev) == 1
    e = ev[0]
    assert e["count"] == 1
    row = e["trains"][0]
    assert row["id"] == t.id and row["reason"] == "no_path" and row["state"] == "no_path"
    assert "Beta" in row["detail"] and row["position"] == {"x": 40, "y": 12}
    assert row["locomotives"] == [72]


def test_a_train_that_finds_a_path_is_cleared_and_can_be_reported_again(tr):
    start(tr)
    t, _ = mk_train(tr, 72, 40, 12, state="no_path")
    assert len(stuck(tr, 3)) == 1
    t.state = tr.lua.eval("defines.train_state.on_the_path")
    t.speed = 0.5
    assert stuck(tr, 3) == []
    t.state = tr.lua.eval("defines.train_state.no_path")
    t.speed = 0
    assert len(stuck(tr, 3)) == 1


def test_a_brief_no_path_is_not_news(tr):
    start(tr)
    t, _ = mk_train(tr, 72, 40, 12, state="no_path")
    settle(tr, 600)
    t.state = tr.lua.eval("defines.train_state.wait_station")
    assert stuck(tr, 3) == []


def test_not_moving_for_three_minutes_on_the_path_is_stuck(tr):
    start(tr)
    t, _ = mk_train(tr, 72, 40, 12, state="on_the_path", speed=0)
    assert stuck(tr, 12) == []          # 2 minutes of standing still: not yet
    ev = stuck(tr, 8)                   # past 3 minutes
    assert len(ev) == 1
    row = ev[0]["trains"][0]
    assert row["reason"] == "not_moving" and row["minutes"] >= 3


def test_a_train_waiting_at_a_station_or_in_manual_mode_is_not_stuck(tr):
    start(tr)
    mk_train(tr, 72, 40, 12, state="wait_station")
    mk_train(tr, 73, 44, 12, state="manual_control", manual=True)
    mk_train(tr, 74, 48, 12, state="destination_full")
    assert stuck(tr, 40) == []


def test_a_train_that_moves_is_not_stuck(tr):
    start(tr)
    t, loco = mk_train(tr, 72, 40, 12, state="on_the_path", speed=0.5)
    for i in range(30):
        loco.position = {"x": 40 + i * 5, "y": 12}
        settle(tr, 600)
    assert events(tr, "train_stuck") == []


def test_out_of_fuel_is_reported_with_its_reason(tr):
    start(tr)
    mk_train(tr, 72, 40, 12, state="wait_signal", speed=0, fuel=0)
    ev = stuck(tr, 25)
    assert len(ev) == 1 and ev[0]["trains"][0]["reason"] == "out_of_fuel"
    assert "fuel" in ev[0]["trains"][0]["detail"]


def test_a_signal_hold_is_reported_with_its_reason_and_reminded(tr):
    start(tr)
    mk_train(tr, 72, 40, 12, state="wait_signal", speed=0)
    ev = stuck(tr, 22)
    assert len(ev) == 1 and ev[0]["trains"][0]["reason"] == "not_moving"
    assert "signal" in ev[0]["trains"][0]["detail"]
    again = stuck(tr, 31)  # REMIND_TICKS = 18000 later
    assert len(again) == 1


def test_many_stuck_trains_are_one_event_capped(tr):
    start(tr)
    for i in range(9):
        mk_train(tr, 100 + i, 40 + i * 4, 12, state="no_path")
    ev = stuck(tr, 4)
    assert len(ev) == 1 and ev[0]["count"] == 9 and len(ev[0]["trains"]) == 5
    assert ev[0]["more"] == 4


def test_the_check_costs_one_pass_per_interval_and_is_bounded(tr):
    start(tr)
    for i in range(500):
        mk_train(tr, 1000 + i, 40, 12, state="wait_station")
    calls = tr.game.train_manager.calls
    settle(tr, 3000)  # 5 checks
    assert tr.game.train_manager.calls - calls == 5
    st = tr.lua.eval("function() return storage.watch.trains end")()
    assert sum(1 for _ in st.units.keys()) == 500  # no cap: every train is visited
