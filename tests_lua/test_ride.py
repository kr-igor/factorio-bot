"""actions/ride.lua (ride, walk_to's car mode) against the fake world.

The fake vehicles follow what was measured on the test server (2.1.25): `set_driver(character)`
puts the character in (its position is then the vehicle's; it is not found on the surface);
`character.driving = false` puts it out beside the vehicle; a player-less character's
riding_state holds until written again; a car accelerates while `accelerating` (to ~0.42 tiles
per tick), brakes at ~0.007 tiles per tick per tick, turns (orientation +-0.015 per tick, only
while it moves) and stops dead against an obstacle. Trains: LuaSchedule.add_record{station,
temporary, wait_conditions, index = {schedule_index}}, remove_record{schedule_index},
go_to_station, get_records; game.train_manager.request_train_path{train, goals} ->
{found_path}; a temporary record is removed by the game when the train leaves it."""
import math

import pytest

from conftest import RT

SETUP = r"""
defines.riding = {acceleration = {nothing = 0, accelerating = 1, braking = 2, reversing = 3},
                  direction = {left = 0, straight = 1, right = 2}}
prototypes.entity.car = {name = "car", type = "car",
  collision_box = {left_top = {x = -0.7, y = -1}, right_bottom = {x = 0.7, y = 1}},
  collision_mask = {layers = {player = true, car = true}}}
prototypes.entity.locomotive = {name = "locomotive", type = "locomotive",
  collision_box = {left_top = {x = -0.6, y = -2.6}, right_bottom = {x = 0.6, y = 2.6}},
  collision_mask = {layers = {train = true}}}
local c = world.character
rawset(c, "vehicle", nil)
rawset(c, "_rs", {acceleration = 0, direction = 1})
rawset(c, "riding_writes", 0)
c.prototype.enter_vehicle_distance = 3
local mt = getmetatable(c)
local old_new, old_index = mt.__newindex, mt.__index
mt.__index = function(t, k)
  if k == "riding_state" then
    local r = rawget(t, "_rs")
    return {acceleration = r.acceleration, direction = r.direction}
  end
  if k == "driving" then return rawget(t, "vehicle") ~= nil end
  return old_index(t, k)
end
mt.__newindex = function(t, k, v)
  if k == "riding_state" then
    assert(v.acceleration ~= nil and v.direction ~= nil, "riding_state needs both")
    rawset(t, "_rs", {acceleration = v.acceleration, direction = v.direction})
    rawset(t, "riding_writes", rawget(t, "riding_writes") + 1)
  elseif k == "driving" then
    local veh = rawget(t, "vehicle")
    if v == false and veh and not world.no_exit then
      veh.driver = nil
      rawset(t, "vehicle", nil)
      t.position = {x = veh.position.x + 2, y = veh.position.y}
    end
  else
    old_new(t, k, v)
  end
end

local function vehicle(spec)
  local proto = prototypes.entity[spec.name]
  local e = world.add_entity({name = spec.name, type = proto.type, x = spec.x, y = spec.y,
                              unit_number = spec.unit, half = 1})
  local b = proto.collision_box
  local function box()
    return {left_top = {x = e.position.x + b.left_top.x, y = e.position.y + b.left_top.y},
            right_bottom = {x = e.position.x + b.right_bottom.x, y = e.position.y + b.right_bottom.y}}
  end
  e.prototype.collision_box, e.prototype.collision_mask = b, proto.collision_mask
  setmetatable(e, {__index = function(t, k) if k == "bounding_box" then return box() end end})
  e.selection_box = nil
  e.speed, e.orientation = 0, spec.orientation or 0
  local fuel = spec.fuel == nil and 10 or spec.fuel
  e.burner = {remaining_burning_fuel = 0,
              inventory = {is_empty = function() return fuel <= 0 end}}
  e.set_fuel = function(n) fuel = n end
  e.get_driver = function() return e.driver end
  e.set_driver = function(ch)
    world.set_driver_calls = (world.set_driver_calls or 0) + 1
    e.driver = ch
    rawset(ch, "vehicle", e)
    ch.position = {x = e.position.x, y = e.position.y}
  end
  return e
end

-- one tick of car physics for the car the character drives
local step = world.step
world.step = function()
  local ch = world.character
  local v = ch and rawget(ch, "vehicle")
  if v and v.type == "car" then
    local rs = rawget(ch, "_rs")
    if rs.acceleration == 1 then v.speed = math.min(0.42, v.speed + 0.006)
    elseif rs.acceleration == 2 then
      if v.speed > 0 then v.speed = math.max(0, v.speed - 0.007)
      else v.speed = math.min(0, v.speed + 0.007) end
    elseif rs.acceleration == 3 then v.speed = math.max(-0.1, v.speed - 0.006)
    else v.speed = v.speed * 0.995 end
    if math.abs(v.speed) > 0 then
      if rs.direction == 0 then v.orientation = (v.orientation - 0.015) % 1 end
      if rs.direction == 2 then v.orientation = (v.orientation + 0.015) % 1 end
    end
    if world.car_blocked and v.speed > 0 then v.speed = 0 end
    local a = v.orientation * 2 * math.pi
    v.position = {x = v.position.x + math.sin(a) * v.speed, y = v.position.y - math.cos(a) * v.speed}
    ch.position = {x = v.position.x, y = v.position.y}
  end
  step()
end

-- trains
local stops, trains = {}, {}
game.train_manager = {
  get_train_stops = function(f)
    local out = {}
    for _, s in ipairs(stops) do
      if f.station_name == nil or s.backer_name == f.station_name then out[#out + 1] = s end
    end
    return out
  end,
  request_train_path = function(p)
    world.path_asks = (world.path_asks or 0) + 1
    return {found_path = not p.train.no_path, total_length = 100}
  end,
  get_trains = function() return trains end,
}
local function schedule()
  local sch = {current = 1, records = {}}
  function sch.add_record(r)
    local at = r.index and r.index.schedule_index or (#sch.records + 1)
    table.insert(sch.records, at, {station = r.station, temporary = r.temporary or false,
                                   wait_conditions = r.wait_conditions})
  end
  function sch.remove_record(i) table.remove(sch.records, i.schedule_index) end
  function sch.get_records() return sch.records end
  function sch.go_to_station(i) sch.current = i end
  return sch
end

return {
  car = function(unit, x, y, fuel) return vehicle({name = "car", unit = unit, x = x, y = y,
                                                  fuel = fuel}) end,
  stop = function(unit, name, x, y)
    local s = world.add_entity({name = "train-stop", type = "train-stop", x = x, y = y,
                                unit_number = unit})
    s.backer_name = name
    stops[#stops + 1] = s
    return s
  end,
  train = function(unit, x, y, manual, fuel)
    local l = vehicle({name = "locomotive", unit = unit, x = x, y = y, fuel = fuel})
    local t = {id = #trains + 1, valid = true, state = 8, manual_mode = manual, speed = 0,
               locomotives = {front_movers = {l}, back_movers = {}}, carriages = {l}}
    local sch = schedule()
    t.schedule = sch
    t.get_schedule = function() return sch end
    l.train = t
    trains[#trains + 1] = t
    return t, l
  end,
}
"""


@pytest.fixture
def rd():
    rt = RT()
    rt.fake = rt.lua.execute(SETUP)
    return rt


def same(rt, a, b):
    return rt.lua.eval("rawequal")(a, b)


def car(rt, unit=50, x=2, y=0, fuel=10):
    return rt.fake.car(unit, x, y, fuel)


def until_done(rt, cid, ticks=3000, each=None):
    for _ in range(ticks):
        if each:
            each()
        s = rt.status(cid)
        if s["status"] != "running":
            return s
        rt.run_ticks(1)
    return rt.status(cid)


def events(s):
    return [e["event"] for e in s["events"]]


# ------------------------------------------------------------------ car

def test_car_ride_boards_drives_the_path_parks_and_walks_the_rest(rd):
    v = car(rd)
    assert rd.act("r1", "ride", {"x": 100, "y": 0})["ok"] is True
    rd.run_ticks(1)
    assert same(rd, rd.character.vehicle, v) and rd.world.set_driver_calls == 1
    (req,) = rd.path_requests()
    p = req.params
    # the path keeps room on each side: a box wider than the car's
    assert p.bounding_box[2][1] > 1 and p.collision_mask.layers.car is True
    assert p.radius == 4 and rd.lua.eval("rawequal")(p.entity_to_ignore, v)
    rd.path_found([(2, -20), (2, -40), (40, -40), (100, 0)])
    s = until_done(rd, "r1", each=lambda: rd.path_requests() and len(rd.path_requests()) == 2
                   and rd.path_found([(100, 0)]))
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["vehicle"] == "car 50" and r["driven"] > 100
    assert math.hypot(r["position"]["x"] - 100, r["position"]["y"]) <= 1
    assert rd.character.vehicle is None and v.driver is None
    assert abs(v.speed) < 0.002 and math.hypot(v.position.x - 100, v.position.y) <= 5
    assert rd.character.riding_writes > 100
    assert "boarded" in events(s) and "left_vehicle" in events(s)


def test_car_far_away_is_walked_to_first(rd):
    car(rd, x=15)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    (req,) = rd.path_requests()
    assert req.params.bounding_box.left_top.x == -0.2  # the character's walk to the car
    assert req.params.radius == 3
    rd.path_found([(13, 0)])
    rd.run_ticks(150)
    assert rd.world.set_driver_calls == 1
    assert len(rd.path_requests()) == 2  # now the car's


@pytest.mark.parametrize("fuel,driver,reason", [(0, False, "no_fuel"), (5, True, "occupied")])
def test_car_refusals_change_nothing(rd, fuel, driver, reason):
    v = car(rd, fuel=fuel)
    if driver:
        v.driver = rd.lua.eval("{name = 'character'}")
    rd.act("r1", "ride", {"x": 100, "y": 0})
    s = rd.status("r1")
    assert s["status"] == "blocked" and s["reason"] == reason, s
    assert "car 50" in s["report"]["detail"]
    assert rd.character.vehicle is None and rd.path_requests() == []


def test_no_car_near_is_no_vehicle(rd):
    car(rd, x=60)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    s = rd.status("r1")
    assert s["reason"] == "no_vehicle" and "32 tiles" in s["report"]["detail"]


@pytest.mark.parametrize("args", [{"x": 1}, {"station": ""}, {"station": "A", "x": 1, "y": 2},
                                  {"x": 5, "y": 5, "tolerance": 99}, {"x": 5, "y": 5, "vehicle": -1}])
def test_bad_args(rd, args):
    out = rd.act("r1", "ride", args)
    assert out["ok"] is False and out["error"] == "bad_args", out


def test_a_vehicle_that_is_not_a_car_is_bad_args(rd):
    rd.add_entity(name="wooden-chest", type="container", x=2, y=2, unit_number=70)
    out = rd.act("r1", "ride", {"x": 50, "y": 0, "vehicle": 70})
    assert out["ok"] is False and "is not a car" in out["detail"]


def test_a_stuck_car_backs_up_then_is_blocked_and_the_character_gets_out(rd):
    v = car(rd)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    rd.run_ticks(1)
    rd.path_found([(2, -50), (100, 0)])
    rd.world.car_blocked = True
    s = until_done(rd, "r1")
    assert s["status"] == "blocked" and s["reason"] == "stuck", s
    assert events(s).count("car_backing_up") == 4
    assert rd.character.vehicle is None and v.driver is None


def test_no_path_for_the_car_tries_smaller_box_then_farther_parking(rd):
    car(rd)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    rd.run_ticks(1)
    rd.path_failed()
    rd.path_failed()
    reqs = rd.path_requests()
    assert len(reqs) == 3
    assert reqs[1].params.bounding_box[2][1] == pytest.approx(1)  # the car's own box
    assert reqs[2].params.radius == 16
    rd.path_failed()
    s = until_done(rd, "r1", ticks=10)
    assert s["status"] == "blocked" and s["reason"] == "no_path", s
    assert rd.character.vehicle is None


def test_cancel_while_rolling_brakes_then_gets_out(rd):
    v = car(rd)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    rd.run_ticks(1)
    rd.path_found([(2, -100), (100, 0)])
    rd.run_ticks(60)
    assert v.speed > 0.2
    rd.invoke("ap_cancel", {"command_id": "r1"})
    assert same(rd, rd.character.vehicle, v)  # still in: braking first
    assert rd.character.riding_state["acceleration"] == 2
    rd.act("w2", "wait", {"ticks": 100})
    rd.run_ticks(100)
    assert abs(v.speed) < 0.002 and rd.character.vehicle is None


def test_yield_brakes_the_car_and_continue_drives_on():
    rd = RT(pause_while_thinking=False)  # the game runs on while the command is yielded
    rd.fake = rd.lua.execute(SETUP)
    v = car(rd)
    rd.act("r1", "ride", {"x": 100, "y": 0})
    rd.run_ticks(1)
    rd.path_found([(2, -100), (100, 0)])
    rd.run_ticks(40)
    rd.invoke("ap_yield", {"command_id": "r1"})
    assert rd.character.riding_state["acceleration"] == 2
    rd.invoke("ap_continue", {"command_id": "r1"})
    rd.run_ticks(5)
    assert rd.character.riding_state["acceleration"] in (0, 1) and v.speed > 0


# ------------------------------------------------------------------ walk_to's car mode

def test_walk_to_a_long_trip_takes_a_fuelled_car_near(rd):
    car(rd, x=10)
    rd.act("w1", "walk_to", {"x": 150, "y": 0})
    s = rd.status("w1")
    assert "via_car" in events(s)
    rd.path_found([(8, 0)])  # the walk to the car
    s = until_done(rd, "w1", ticks=200, each=lambda: None)
    assert rd.character.vehicle is not None
    rd.path_found([(150, 0)])
    s = until_done(rd, "w1", ticks=3000, each=lambda: len(rd.path_requests()) == 3
                   and rd.path_found([(150, 0)]))
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["via"] == "car 50" and r["driven"] > 100 and "distance_walked" in r


def test_walk_to_walks_when_the_car_finds_no_path(rd):
    car(rd)
    rd.act("w1", "walk_to", {"x": 150, "y": 0})
    rd.run_ticks(1)
    for _ in range(3):
        rd.path_failed()
    s = until_done(rd, "w1", ticks=5)
    assert rd.character.vehicle is None
    assert "car_failed" in events(s)
    rd.path_found([(150, 0)])  # the walk
    s = until_done(rd, "w1", ticks=1200)
    assert s["status"] == "finished" and s["report"]["car_failed"] == "no_path", s


@pytest.mark.parametrize("args,x", [({"car": False}, 150), ({}, 60)])
def test_walk_to_walks_short_trips_and_when_told(rd, args, x):
    car(rd)
    rd.act("w1", "walk_to", {"x": x, "y": 0, **args})
    s = rd.status("w1")
    assert "via_car" not in events(s) and rd.path_requests()[0].params.bounding_box.left_top.x == -0.2
    rd.path_found([(x, 0)])
    s = until_done(rd, "w1", ticks=1200)
    assert s["status"] == "finished" and "via" not in s["report"]


def test_walk_to_ignores_an_empty_car(rd):
    car(rd, fuel=0)
    rd.act("w1", "walk_to", {"x": 150, "y": 0})
    assert "via_car" not in events(rd.status("w1"))


def test_walk_to_by_car_drives_a_detour_around_a_nest_and_refuses_a_goal_in_one(rd):
    rd.lua.execute('world.enemy = { name = "enemy" }')
    nest = rd.add_entity(name="biter-spawner", type="unit-spawner", x=80, y=0, half=1,
                         force=rd.world.enemy)
    nest.unit_number = 9001
    car(rd, x=10)
    rd.act("w0", "walk_to", {"x": 90, "y": 0})
    s = rd.status("w0")
    assert s["status"] == "blocked" and s["reason"] == "goal_in_enemy_zone"
    rd.act("w1", "walk_to", {"x": 160, "y": 0})
    s = rd.status("w1")
    assert "enemy_detour" in events(s) and "via_car" in events(s)
    rd.path_found([(8, 0)])  # the walk to the car
    until_done(rd, "w1", ticks=200)
    assert rd.character.vehicle is not None
    goals = []
    done = [len(rd.path_requests()) - 1]  # the first car leg is not answered yet

    def answer():
        reqs = rd.path_requests()
        while done[0] < len(reqs):
            g = reqs[done[0]].params.goal
            goals.append((g.x, g.y))
            done[0] += 1
            rd.path_found([(g.x, g.y)], request=done[0])
    g = rd.path_requests()[-1].params.goal
    assert math.hypot(g.x - 80, g.y) > 40  # the first leg is a waypoint around the nest
    s = until_done(rd, "w1", ticks=6000, each=answer)
    assert s["status"] == "finished", s
    assert s["report"]["detour"]["bases"][0]["spawners"] == 1
    assert len(goals) >= 2


# ------------------------------------------------------------------ trains

def setup_line(rd, manual=True, fuel=10):
    rd.fake.stop(80, "East", 200, 2)
    t, loco = rd.fake.train(60, 3, 0, manual, fuel)
    return t, loco


def arrive(rd, t, stop_name="East"):
    stop = rd.lua.eval("function(n) return game.train_manager.get_train_stops{station_name=n}[1] end")(stop_name)
    t.state, t.station = 6, stop
    t.speed = 0


def test_train_ride_manual_train_temporary_stop_then_back_to_manual(rd):
    t, loco = setup_line(rd)
    rd.act("t1", "ride", {"station": "East"})
    rd.run_ticks(1)
    assert same(rd, rd.character.vehicle, loco)
    recs = t.schedule.records
    assert len(recs) == 1 and recs[1].station == "East" and recs[1].temporary is True
    assert recs[1].wait_conditions[1].type == "passenger_not_present"
    assert t.manual_mode is False and t.schedule.current == 1
    t.speed = 0.5
    loco.position = rd.lua.table_from({"x": 100, "y": 0})
    rd.run_ticks(5)
    arrive(rd, t)
    s = until_done(rd, "t1", ticks=10)
    assert s["status"] == "finished", s
    assert t.manual_mode is True and len(t.schedule.records) == 0
    assert rd.character.vehicle is None and s["report"]["station"] == "East"


def test_train_ride_busy_train_resumes_its_schedule(rd):
    t, loco = setup_line(rd, manual=False)
    t.schedule.add_record(rd.lua.table_from({"station": "Mine"}))
    t.schedule.add_record(rd.lua.table_from({"station": "Smelter"}))
    t.schedule.current = 2
    rd.act("t1", "ride", {"station": "East"})
    rd.run_ticks(1)
    recs = t.schedule.records
    assert [recs[i].station for i in range(1, 4)] == ["Mine", "East", "Smelter"]
    assert t.schedule.current == 2
    arrive(rd, t)
    s = until_done(rd, "t1", ticks=10)
    assert s["status"] == "finished" and s["report"]["resumes"] == "Smelter", s
    assert t.manual_mode is False


def test_train_ride_cancel_restores_the_schedule(rd):
    t, loco = setup_line(rd, manual=False)
    t.schedule.add_record(rd.lua.table_from({"station": "Mine"}))
    t.schedule.add_record(rd.lua.table_from({"station": "Smelter"}))
    t.schedule.current = 2
    rd.act("t1", "ride", {"station": "East"})
    rd.run_ticks(3)
    rd.invoke("ap_cancel", {"command_id": "t1"})
    recs = t.schedule.records
    assert [recs[i].station for i in range(1, 3)] == ["Mine", "Smelter"]
    assert t.schedule.current == 2 and t.manual_mode is False
    assert rd.character.vehicle is None


def test_train_that_stands_with_no_path_is_stalled_and_restored(rd):
    t, loco = setup_line(rd)
    rd.act("t1", "ride", {"station": "East"})
    rd.run_ticks(1)
    t.state = 2  # no_path
    s = until_done(rd, "t1", ticks=200)
    assert s["status"] == "blocked" and s["reason"] == "stalled", s
    assert t.manual_mode is True and len(t.schedule.records) == 0
    assert rd.character.vehicle is None


@pytest.mark.parametrize("what,reason", [("station", "unknown_station"), ("fuel", "no_fuel"),
                                         ("path", "no_path"), ("far", "no_vehicle")])
def test_train_refusals_change_nothing(rd, what, reason):
    t, loco = setup_line(rd, fuel=0 if what == "fuel" else 10)
    if what == "path":
        t.no_path = True
    if what == "far":
        loco.position = rd.lua.table_from({"x": 80, "y": 0})
    rd.act("t1", "ride", {"station": "Nowhere" if what == "station" else "East"})
    s = rd.status("t1")
    assert s["status"] == "blocked" and s["reason"] == reason, s
    assert len(t.schedule.records) == 0 and rd.character.vehicle is None
    assert rd.path_requests() == []
