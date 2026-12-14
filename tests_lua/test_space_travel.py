"""actions/space_travel.lua (ride_rocket, drop_to_planet), the runner's in_hub / in_flight
refusals, observe_self's `space` and the chart scan of a planet the character landed on
(watch.lua, depletion.lua) against the fake world. The fake shapes are the ones measured on the
test server (2.1.25, 2026-12-14): LuaEntity.launch_rocket(destination, character), the character
in the hub (character.hub, its surface the platform's) or in a pod (character.cargo_pod),
LuaPlayer.land_on_planet(), LuaSurface.planet, LuaForce.unlock_travel_to_space_platforms."""
import pytest

from conftest import RT, to_lua
from test_space import SETUP
from test_watch import tick_to

TRAVEL = r"""
local fake = ...
local force = world.force
force.unlock_travel_to_space_platforms = true
world.surface.planet = { name = "nauvis" }
local vulcanus = world.new_surface("vulcanus", 3)
vulcanus.planet = { name = "vulcanus" }
game.surfaces.vulcanus = vulcanus
game.planets = { nauvis = { name = "nauvis", surface = world.surface },
                 vulcanus = { name = "vulcanus", surface = vulcanus } }
world.character.prototype.enter_vehicle_distance = 3

-- a platform with a hub stopped over `loc` (nil: between stops)
local function over(name, loc)
  local p = fake.platform(name, loc and "waiting_at_station" or "on_the_path")
  fake.with_hub(p, p.surface)
  p.space_location = loc and { name = loc } or nil
  return p
end

-- a silo whose launch takes the character up: the next ticks see it in the pod, then the hub
local function silo(unit, x, y, status)
  local e = fake.silo(unit, x, y, status)
  e.riders = {}
  e.launch_rocket = function(dest, character)
    e.launches[#e.launches + 1] = dest
    e.riders[#e.riders + 1] = character
    e.rocket_silo_status = defines.rocket_silo_status.doors_opening
    if character then character.cargo_pod = { cargo_pod_state = "ascending" } end
    return true
  end
  return e
end

-- the rocket arrives: the character sits in the hub on the platform's surface
local function arrive(c, p)
  c.cargo_pod = nil
  c.hub = p.hub
  c.surface = p.surface
  c.position = { x = 0, y = 0 }
end

-- the pod lands: on the planet's surface, out of the pod
local function land(c, surface, x, y)
  c.cargo_pod = nil
  c.hub = nil
  c.surface = surface
  c.position = { x = x, y = y }
end

return { over = over, silo = silo, arrive = arrive, land = land, vulcanus = vulcanus }
"""


def _travel(rt):
    rt.fake = rt.lua.execute(SETUP)
    rt.t = rt.lua.execute(TRAVEL, rt.fake)
    return rt


@pytest.fixture
def tr():
    """The test server's shape: devtools, a player-less test character."""
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "space", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    return _travel(rt)


@pytest.fixture
def trp():
    """A player's game: player 1 with the character, no devtools."""
    return _travel(RT())


def py(rt, v):
    return rt.m.to_py(v)


def start(rt, kind, cid="t1", **args):
    r = rt.act(cid, kind, args)
    return r


def status(rt, cid="t1"):
    return rt.status(cid)


def blocked(s, reason):
    assert s["status"] == "blocked" and s["reason"] == reason, s
    return s


# ------------------------------------------------------------------ ride_rocket

def test_ride_rocket_launches_the_character_to_the_hub_and_ends_there(tr):
    p = tr.t.over("Alpha", "nauvis")
    silo = tr.t.silo(70, 0, 7, "rocket_ready")
    r = start(tr, "ride_rocket", unit_number=70)
    assert r.get("ok") is not False, r
    assert status(tr)["status"] == "running"
    dest = silo.launches[1]
    same = tr.lua.eval("function(a, b) return a == b end")
    assert dest.type == 3 and same(dest.station, p.hub)
    assert same(silo.riders[1], tr.character)
    tr.run_ticks(30)
    s = status(tr)
    assert s["status"] == "running" and s["report"]["where"]["where"] == "pod", s
    tr.t.arrive(tr.character, p)
    tr.run_ticks(1)
    s = status(tr)
    assert s["status"] == "finished", s
    assert s["report"]["platform"]["name"] == "Alpha" and s["report"]["from"] == "nauvis"
    assert s["report"]["surface"] == "platform-1"
    me = py(tr, tr.invoke("ap_observe_self"))
    assert me["space"]["where"] == "hub" and me["space"]["platform"]["name"] == "Alpha", me
    assert me["space"]["platform"]["location"] == "nauvis"


def test_ride_rocket_refusals_change_nothing(tr):
    silo = tr.t.silo(70, 0, 20, "rocket_ready")
    # no platform over this planet (one between stops, one over vulcanus)
    tr.t.over("Away", None)
    tr.t.over("There", "vulcanus")
    blocked(py(tr, (start(tr, "ride_rocket", "a", unit_number=70), status(tr, "a"))[1]),
            "no_platform")
    tr.t.over("Home", "nauvis")
    # out of reach: the silo's edge 15.5 tiles away
    s = blocked(py(tr, (start(tr, "ride_rocket", "b", unit_number=70), status(tr, "b"))[1]),
                "out_of_reach")
    assert "walk closer" in s["report"]["detail"]
    silo.position = {"x": 0, "y": 7}
    silo.bounding_box = to_lua(tr.lua, {"left_top": {"x": -4.5, "y": 2.5},
                                        "right_bottom": {"x": 4.5, "y": 11.5}})
    # the named platform is not over nauvis
    blocked(py(tr, (start(tr, "ride_rocket", "c", unit_number=70, platform="There"),
                    status(tr, "c"))[1]), "no_platform")
    # travel not researched
    tr.world.force.unlock_travel_to_space_platforms = False
    blocked(py(tr, (start(tr, "ride_rocket", "d", unit_number=70), status(tr, "d"))[1]), "locked")
    tr.world.force.unlock_travel_to_space_platforms = True
    # no rocket ready
    silo.rocket_silo_status = tr.lua.globals().defines.rocket_silo_status.building_rocket
    blocked(py(tr, (start(tr, "ride_rocket", "e", unit_number=70), status(tr, "e"))[1]),
            "not_ready")
    assert len(silo.launches) == 0
    # two platforms over nauvis: which one?
    silo.rocket_silo_status = tr.lua.globals().defines.rocket_silo_status.rocket_ready
    tr.t.over("Home2", "nauvis")
    r = start(tr, "ride_rocket", "f", unit_number=70)
    assert r["ok"] is False and r["error"] == "bad_args" and "Home2" in r["detail"], r
    r = start(tr, "ride_rocket", "g", unit_number=70, platform="Home2")
    assert r.get("ok") is not False and len(silo.launches) == 1


def test_ride_rocket_bad_args(tr):
    tr.t.over("Home", "nauvis")
    assert start(tr, "ride_rocket", "a")["error"] == "bad_args"
    tr.world.add_entity(to_lua(tr.lua, {"name": "wooden-chest", "type": "container", "x": 2,
                                        "y": 0, "unit_number": 71}))
    assert start(tr, "ride_rocket", "b", unit_number=71)["error"] == "bad_args"
    assert start(tr, "ride_rocket", "c", unit_number=70, platform=True)["error"] == "bad_args"


# ------------------------------------------------------------------ in the hub, in flight

def test_in_the_hub_only_what_a_player_can_do_there(tr):
    p = tr.t.over("Alpha", "nauvis")
    tr.t.arrive(tr.character, p)
    for kind, args in [("walk_to", {"x": 5, "y": 5}), ("mine", {"x": 1, "y": 1, "name": "rock"}),
                       ("place", {"item": "wooden-chest", "x": 2, "y": 2}),
                       ("ride_rocket", {"unit_number": 70})]:
        r = tr.act("k-" + kind, kind, args)
        assert r["ok"] is False and r["error"] == "in_hub", (kind, r)
        assert "drop_to_planet" in r["detail"]
    # the hub's inventory: take works (within reach: the character is inside it)
    p.hub.main["items"]["iron-plate"] = 30
    p.hub.inventories = to_lua(tr.lua, [])
    r = tr.act("w", "wait", {"ticks": 1})
    assert r.get("ok") is not False, r


def test_in_flight_only_wait(tr):
    tr.character.cargo_pod = to_lua(tr.lua, {"cargo_pod_state": "descending"})
    r = tr.act("a", "walk_to", {"x": 5, "y": 5})
    assert r["ok"] is False and r["error"] == "in_flight", r
    r = tr.act("b", "drop_to_planet", {})
    assert r["ok"] is False and r["error"] == "in_flight", r
    assert tr.act("c", "wait", {"ticks": 1}).get("ok") is not False
    me = py(tr, tr.invoke("ap_observe_self"))
    assert me["space"] == {"where": "pod", "pod_state": "descending"}


# ------------------------------------------------------------------ drop_to_planet

def test_drop_to_planet_presses_the_players_button(trp):
    tr = trp
    p = tr.t.over("Alpha", "vulcanus")
    tr.t.arrive(tr.character, p)
    calls = []

    def land_on_planet(*_):
        calls.append(1)
        tr.character.cargo_pod = to_lua(tr.lua, {"cargo_pod_state": "awaiting_launch"})
        return True
    tr.player.land_on_planet = land_on_planet
    r = start(tr, "drop_to_planet")
    assert r.get("ok") is not False, r
    assert calls == [1]
    tr.run_ticks(20)
    assert status(tr)["status"] == "running"
    tr.t.land(tr.character, tr.t.vulcanus, 3, 4)
    tr.run_ticks(1)
    s = status(tr)
    assert s["status"] == "finished", s
    assert s["report"]["surface"] == "vulcanus" and s["report"]["position"] == {"x": 3, "y": 4}
    me = py(tr, tr.invoke("ap_observe_self"))
    assert me["surface"] == "vulcanus" and "space" not in me


def test_drop_to_planet_on_the_test_server_asks_devtools(tr):
    p = tr.t.over("Alpha", "vulcanus")
    tr.t.arrive(tr.character, p)
    seen = tr.lua.eval("{}")
    tr.lua.execute(r"""
      local seen = ...
      remote.interfaces = { ["autopilot-devtools"] = { drop_test_character = true } }
      remote.call = function(iface, fn, c, planet)
        seen[#seen + 1] = fn .. ":" .. planet
        c.cargo_pod = { cargo_pod_state = "awaiting_launch" }
        return true
      end
    """, seen)
    r = start(tr, "drop_to_planet")
    assert r.get("ok") is not False, r
    assert list(py(tr, seen)) == ["drop_test_character:vulcanus"]
    tr.t.land(tr.character, tr.t.vulcanus, 1, 1)
    tr.run_ticks(1)
    assert status(tr)["status"] == "finished"


def test_drop_to_planet_refusals(tr):
    # not in a hub
    blocked(py(tr, (start(tr, "drop_to_planet", "a"), status(tr, "a"))[1]), "not_in_hub")
    # between stops
    p = tr.t.over("Alpha", None)
    tr.t.arrive(tr.character, p)
    s = blocked(py(tr, (start(tr, "drop_to_planet", "b"), status(tr, "b"))[1]), "travelling")
    assert s["report"]["platform"]["name"] == "Alpha"
    # over a space location that is no planet
    p.space_location = to_lua(tr.lua, {"name": "solar-system-edge"})
    blocked(py(tr, (start(tr, "drop_to_planet", "c"), status(tr, "c"))[1]), "not_a_planet")
    # no player and no devtools stand-in
    p.space_location = to_lua(tr.lua, {"name": "vulcanus"})
    tr.lua.execute("remote.interfaces = {}")
    blocked(py(tr, (start(tr, "drop_to_planet", "d"), status(tr, "d"))[1]), "drop_refused")


# ------------------------------------------------------------------ the chart scan follows

def test_ore_charted_on_a_planet_landed_on_is_news(tr):
    w = tr.world
    tr.t.land(tr.character, tr.t.vulcanus, 10, 10)
    watch = tr.lua.globals().require("scripts.watch")
    honesty = tr.lua.globals().require("scripts.honesty")
    for i in range(4):
        w.add_entity(to_lua(tr.lua, {"name": "tungsten-ore", "type": "resource", "x": 5 + i,
                                     "y": 5, "amount": 1000, "surface": tr.t.vulcanus}))
    honesty.test_chart_mark(tr.t.vulcanus, 0, 0, 0, 0)
    watch.test_charted(0, 0, 0, 0, "vulcanus")
    tick_to(tr, tr.game.tick + 400)
    evs = [e for e in py(tr, tr.invoke("ap_poll", {"game_events": True})).get("game_events", [])
           if e["event"] == "resources_charted"]
    assert evs and evs[0]["surface"] == "vulcanus", evs
    assert evs[0]["patches"][0]["resource"] == "tungsten-ore"
    # the home surface's scan is its own: nothing of vulcanus in it
    assert not [e for e in evs if e["surface"] == "nauvis"]
