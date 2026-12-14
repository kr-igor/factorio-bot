"""ride and walk_to's car mode against the real game (2.1.25), server-only: a car driven around a
wall to a goal and parked there, walk_to taking a fuelled car near it on a long trip, a train
boarded and sent to a named stop (a manual train set back to manual; an automatic one resuming
its schedule), and the measured speeds (tiles per game second) of walking, the car and the train.
Set-up only by raw commands: a cleared, generated test ground, rails, stops, rolling stock, walls
and fuel are created by script."""
import math
import time

import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end

X0, Y0 = 200, -330       # the test ground: X0..X0+240, Y0..Y0+100
RAIL_Y = -239            # the rail line's row (straight rails at odd x)
SPEEDS: dict[str, float] = {}


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)
    # leave no vehicles, rails or stops behind: later tests count the map's trains
    harness.rcon_raw("/silent-command local s=game.surfaces.nauvis "
                     "for _,c in pairs(s.find_entities_filtered{type='character'}) do "
                     "c.driving=false end "
                     "for _,e in pairs(s.find_entities_filtered{type={'car','locomotive',"
                     "'cargo-wagon','fluid-wagon','straight-rail','curved-rail-a','curved-rail-b',"
                     "'half-diagonal-rail','train-stop','rail-signal','rail-chain-signal'}}) do "
                     "if e.valid then e.destroy() end end rcon.print('.')")


def lua(h, code):
    """A /silent-command; it always prints, so an empty answer means the game swallowed it (the
    first Lua command on a fresh map only warns) and it is sent again."""
    if "rcon.print" not in code:
        code += " rcon.print('.')"
    out = h.rcon_raw("/silent-command " + code).strip()
    return out or h.rcon_raw("/silent-command " + code).strip()


def ground(h):
    """Generate, chart and clear the test ground (grass, no trees, rocks, cliffs, water or old
    test buildings)."""
    x1, y1, x2, y2 = X0, Y0, X0 + 240, Y0 + 100
    for _ in range(3):
        lua(h, f"local s=game.surfaces.nauvis s.request_to_generate_chunks({{{x1 + 120},{y1 + 50}}},6) "
               "s.force_generate_chunk_requests()")
        time.sleep(0.5)
    h.rcon("dev_chart", {"x1": x1 - 64, "y1": y1 - 64, "x2": x2 + 64, "y2": y2 + 64})
    lua(h, f"local s=game.surfaces.nauvis local a={{{{{x1},{y1}}},{{{x2},{y2}}}}} "
           "for _,e in pairs(s.find_entities_filtered{area=a}) do "
           "if e.valid and e.type~='character' then e.destroy() end end "
           "local t={} for x=" + str(x1) + "," + str(x2 - 1) + " do for y=" + str(y1) + ","
           + str(y2 - 1) + " do t[#t+1]={name='grass-1',position={x,y}} end end s.set_tiles(t)")


def spawn(h, name, x, y, fuel=20, direction="north"):
    return int(lua(h, f"local e=game.surfaces.nauvis.create_entity{{name='{name}',position={{{x},{y}}},"
                      f"direction=defines.direction.{direction},force='player'}} "
                      f"if {fuel}>0 then e.insert{{name='coal',count={fuel}}} end rcon.print(e.unit_number)"))


def entity(h, unit):
    import json
    return json.loads(lua(h, f"local e=game.get_entity_by_unit_number({unit}) "
                             "rcon.print(helpers.table_to_json({x=e.position.x,y=e.position.y,"
                             "speed=e.speed,health=e.health,driver=e.get_driver() and 1 or 0}))"))


def walls(h, x, y1, y2):
    """A stone wall from (x, y1) to (x, y2): what the car must drive around."""
    lua(h, f"local s=game.surfaces.nauvis for y={y1},{y2} do s.create_entity{{name='stone-wall',"
           f"position={{{x}+0.5,y+0.5}},force='player'}} end")


def wall_damage(h):
    return float(lua(h, "local n=0 for _,e in pairs(game.surfaces.nauvis.find_entities_filtered"
                        "{name='stone-wall'}) do n=n+(e.max_health-e.health) end rcon.print(n)"))


def in_vehicle(h):
    return lua(h, "local v=nil for _,e in pairs(game.surfaces.nauvis.find_entities_filtered"
                  "{type={'car','locomotive','cargo-wagon'}}) do if e.get_driver() then v=e end end "
                  "rcon.print(v and v.unit_number or 0)")


def dist(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


def test_ride_a_car_around_a_wall_and_park_at_the_goal(h):
    ground(h)
    walls(h, X0 + 100, Y0 + 10, Y0 + 60)
    start = teleport(h, X0 + 20, Y0 + 40)
    car = spawn(h, "car", X0 + 24, Y0 + 40)
    goal = {"x": X0 + 200, "y": Y0 + 35}
    start_run(h)
    act(h, "r1", "ride", {**goal, "vehicle": car})
    s = wait_end(h, "r1", timeout_s=120)
    print("ride car", s["report"], [e["event"] for e in s["events"]])
    assert s["status"] == "finished", s
    r = s["report"]
    assert dist(r["position"], goal) <= 1.0
    assert r["vehicle"] == f"car {car}" and r["driven"] > 150
    parked = entity(h, car)
    assert parked["driver"] == 0 and abs(parked["speed"]) < 0.01
    assert dist(parked, goal) <= 6
    assert wall_damage(h) == 0
    assert in_vehicle(h) == "0"
    SPEEDS["car"] = (r["driven"] + r["walked"]) / (r["ticks"] / 60)
    print("car tiles/s (whole trip):", SPEEDS["car"], "ticks", r["ticks"], "start", start)


def test_walk_compare_and_walk_to_takes_a_near_car_on_a_long_trip(h):
    ground(h)
    teleport(h, X0 + 20, Y0 + 80)
    start_run(h)
    goal = {"x": X0 + 220, "y": Y0 + 80}
    act(h, "w1", "walk_to", {**goal, "car": False})
    s = wait_end(h, "w1", timeout_s=120)
    assert s["status"] == "finished", s
    SPEEDS["walk"] = s["report"]["distance_walked"] / (s["report"]["ticks"] / 60)
    walk_ticks = s["report"]["ticks"]
    end_any_run(h)

    teleport(h, X0 + 20, Y0 + 80)
    car = spawn(h, "car", X0 + 30, Y0 + 85)
    start_run(h)
    act(h, "w2", "walk_to", goal)
    s = wait_end(h, "w2", timeout_s=120)
    print("walk_to via car", s["report"], [e["event"] for e in s["events"]])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["via"] == f"car {car}" and dist(r["position"], goal) <= 1.0
    assert r["ticks"] < walk_ticks * 0.8, (r["ticks"], walk_ticks)
    print("walk tiles/s", SPEEDS["walk"], "walk ticks", walk_ticks, "car ticks", r["ticks"])


def test_walk_to_without_a_car_near_walks(h):
    ground(h)
    teleport(h, X0 + 20, Y0 + 80)
    start_run(h)
    act(h, "w3", "walk_to", {"x": X0 + 140, "y": Y0 + 80})
    s = wait_end(h, "w3", timeout_s=60)
    assert s["status"] == "finished" and "via" not in s["report"], s


def rails(h):
    """A straight east-west line, a stop at each end ("Ride West", "Ride East")."""
    lua(h, f"local s=game.surfaces.nauvis for x={X0 + 1},{X0 + 239},2 do s.create_entity{{"
           f"name='straight-rail',position={{x,{RAIL_Y}}},direction=defines.direction.east,"
           "force='player'} end "
           f"local w=s.create_entity{{name='train-stop',position={{{X0 + 5},{RAIL_Y - 2}}},"
           "direction=defines.direction.west,force='player'} w.backer_name='Ride West' "
           f"local e=s.create_entity{{name='train-stop',position={{{X0 + 235},{RAIL_Y + 2}}},"
           "direction=defines.direction.east,force='player'} e.backer_name='Ride East'")


def train(h, x):
    """A locomotive at each end (east and west facing), fuelled; manual mode."""
    a = spawn(h, "locomotive", x, RAIL_Y, direction="east")
    b = spawn(h, "locomotive", x - 7, RAIL_Y, direction="west")
    return a, b


def schedule(h, unit):
    import json
    return json.loads(lua(h, f"local t=game.get_entity_by_unit_number({unit}).train "
                             "local s=t.get_schedule() rcon.print(helpers.table_to_json({manual="
                             "t.manual_mode,current=s.current,records=s.get_records(),state=t.state}))"))


def test_ride_a_manual_train_to_a_stop_and_it_stays_manual(h):
    ground(h)
    rails(h)
    a, _ = train(h, X0 + 40)
    teleport(h, X0 + 40, RAIL_Y - 4)
    start_run(h)
    act(h, "t1", "ride", {"station": "Ride East"})
    s = wait_end(h, "t1", timeout_s=120)
    print("ride train", s["report"], [e["event"] for e in s["events"]])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["station"] == "Ride East" and r["travelled"] > 150
    assert r["position"]["x"] > X0 + 200
    sch = schedule(h, a)
    assert sch["manual"] is True and sch.get("records", []) in ([], {}), sch
    assert in_vehicle(h) == "0"
    SPEEDS["train"] = r["travelled"] / (r["ticks"] / 60)
    print("train tiles/s (boarding included):", SPEEDS["train"], "ticks", r["ticks"])


def test_ride_a_scheduled_train_resumes_its_schedule(h):
    ground(h)
    rails(h)
    a, _ = train(h, X0 + 200)
    lua(h, f"local t=game.get_entity_by_unit_number({a}).train local s=t.get_schedule() "
           "s.add_record{station='Ride East',wait_conditions={{type='time',ticks=36000}}} "
           "s.add_record{station='Ride West',wait_conditions={{type='time',ticks=36000}}} "
           "s.go_to_station(1) t.manual_mode=false")
    lua(h, "game.tick_paused=false")
    time.sleep(1.0)  # the train drives to Ride East and waits there
    lua(h, "game.tick_paused=true")
    for _ in range(40):
        if schedule(h, a)["state"] == 6:  # wait_station
            break
        lua(h, "game.tick_paused=false")
        time.sleep(0.25)
        lua(h, "game.tick_paused=true")
    teleport(h, X0 + 230, RAIL_Y - 4)
    start_run(h)
    act(h, "t2", "ride", {"station": "Ride West"})
    s = wait_end(h, "t2", timeout_s=120)
    print("ride scheduled train", s["report"], [e["event"] for e in s["events"]])
    assert s["status"] == "finished", s
    assert s["report"]["resumes"] == "Ride East"
    assert s["report"]["position"]["x"] < X0 + 40
    lua(h, "game.tick_paused=false")
    time.sleep(0.5)
    lua(h, "game.tick_paused=true")
    sch = schedule(h, a)
    assert sch["manual"] is False
    assert [r["station"] for r in sch["records"]] == ["Ride East", "Ride West"], sch


def test_ride_refusals(h):
    ground(h)
    rails(h)
    teleport(h, X0 + 120, Y0 + 20)
    start_run(h)
    act(h, "n1", "ride", {"station": "Nowhere"})
    assert wait_end(h, "n1")["reason"] == "unknown_station"
    act(h, "n2", "ride", {"station": "Ride East"})
    assert wait_end(h, "n2")["reason"] == "no_vehicle"
    act(h, "n3", "ride", {"x": X0 + 10, "y": Y0 + 10})
    assert wait_end(h, "n3")["reason"] == "no_vehicle"
    car = spawn(h, "car", X0 + 124, Y0 + 20, fuel=0)
    act(h, "n4", "ride", {"x": X0 + 10, "y": Y0 + 10})
    s = wait_end(h, "n4")
    assert s["reason"] == "no_fuel" and str(car) in s["report"]["detail"], s


def pocket(h, cx, cy, r=6):
    """A square of walls around (cx, cy) with a one-tile gap in its west side: a car cannot get
    within PARK tiles of the centre, a character walks in."""
    lua(h, f"local s=game.surfaces.nauvis for d=-{r},{r} do for _,p in pairs{{{{d,-{r}}},{{d,{r}}},"
           f"{{{r},d}},{{-{r},d}}}} do if not (p[1]==-{r} and p[2]==0) then s.create_entity{{"
           f"name='stone-wall',position={{{cx}+p[1]+0.5,{cy}+p[2]+0.5}},force='player'}} end end end")


def test_walk_to_parks_outside_a_walled_goal_and_walks_in(h):
    ground(h)
    goal = {"x": X0 + 200.5, "y": Y0 + 50.5}
    pocket(h, X0 + 200, Y0 + 50, r=10)
    teleport(h, X0 + 20, Y0 + 50)
    car = spawn(h, "car", X0 + 26, Y0 + 50)
    start_run(h)
    act(h, "p1", "walk_to", goal)
    s = wait_end(h, "p1", timeout_s=120)
    print("walk_to pocket", s["report"], [e["event"] for e in s["events"]])
    assert s["status"] == "finished", s
    r = s["report"]
    assert dist(r["position"], goal) <= 1.0 and r["via"] == f"car {car}"
    # the car cannot get within PARK tiles: it parks up to 16 tiles away and the character walks in
    assert "car_failed" not in r and r["driven"] > 140 and r["distance_walked"] < 40, r
    assert wall_damage(h) == 0
    assert in_vehicle(h) == "0"


def test_cancel_mid_ride_gets_out_and_brakes(h):
    ground(h)
    teleport(h, X0 + 20, Y0 + 50)
    car = spawn(h, "car", X0 + 24, Y0 + 50)
    start_run(h)
    act(h, "c1", "ride", {"x": X0 + 220, "y": Y0 + 50, "vehicle": car})
    deadline = time.monotonic() + 30
    while h.rcon("ap_status", {"command_id": "c1"})["report"].get("driven", 0) < 30:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    s = h.rcon("ap_cancel", {"command_id": "c1"})
    assert s["status"] == "interrupted"
    # a player brakes, then gets out: the car stands within a second, the character beside it
    lua(h, "game.tick_paused=false")
    time.sleep(1.5)
    lua(h, "game.tick_paused=true")
    assert abs(entity(h, car)["speed"]) < 0.01
    assert in_vehicle(h) == "0"


def test_cancel_mid_train_ride_restores_the_schedule(h):
    ground(h)
    rails(h)
    a, _ = train(h, X0 + 40)
    teleport(h, X0 + 40, RAIL_Y - 4)
    start_run(h)
    act(h, "c2", "ride", {"station": "Ride East"})
    deadline = time.monotonic() + 30
    while h.rcon("ap_status", {"command_id": "c2"})["report"].get("travelled", 0) < 20:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    h.rcon("ap_cancel", {"command_id": "c2"})
    sch = schedule(h, a)
    assert sch["manual"] is True and sch.get("records", []) in ([], {}), sch
    assert in_vehicle(h) == "0"
