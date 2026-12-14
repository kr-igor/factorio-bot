"""Travel between planets against the real game (2.1.25), server-only: the character rides a
rocket from a Nauvis silo to a platform's hub (`ride_rocket`), sits in the hub (observe_self
says so; walk_to / mine are refused, take from the hub works), the platform flies to Vulcanus
(`platform_schedule`), the character drops to Vulcanus (`drop_to_planet`), walks, places, mines
and picks up there; the watch reads Vulcanus (surfaces lists it, an unfuelled drill there raises
machines_down with surface vulcanus, ore charted there comes as resources_charted); then back:
a silo on Vulcanus, a ride up, the platform home, a drop onto the cargo landing pad on Nauvis.

Set-up only (raw commands): research, ground, the platforms (create_space_platform +
apply_starter_pack: the starter-pack launch is test_ingame_space.py's), thrusters and their
fluids, silo power and rocket parts, the Vulcanus silo, ore entities to mine, items in the hub.
The test server has no player: drop_to_planet uses devtools' stand-in for the hub's button
(the game keeps a player-less character in the hub otherwise)."""
import time

import pytest

from test_ingame_actions import act, end_any_run, start_run, status, teleport, wait_end
from test_ingame_place import inventory, stock

NAME = f"Trip {int(time.time()) % 100000}"
X0, Y0 = 60, 60  # the Nauvis silo's centre
VX, VY = 0, 30   # the Vulcanus silo's centre (set-up)
PLAT = ("(function() for _,p in pairs(game.forces.player.platforms) do if p.name=='" + NAME +
        "' then return p end end end)()")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    before = harness.rcon_raw(
        "/silent-command local t={} for n,x in pairs(game.forces.player.technologies) do "
        "if x.researched then t[#t+1]=n end end rcon.print(table.concat(t,','))").strip()
    yield harness
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 1})
    harness.rcon_raw(
        "/silent-command local keep={} for n in ('" + before + "'):gmatch('[^,]+') do keep[n]=true end "
        "for n,x in pairs(game.forces.player.technologies) do x.researched = keep[n] == true end")


def lua(h, code):
    return h.rcon_raw("/silent-command " + code).strip()


def run_ticks(h, n):
    assert h.rcon("dev_run_ticks", {"ticks": n})["ok"] is not False
    for _ in range(1200):
        if h.rcon("dev_ping", {}).get("paused"):
            return
        time.sleep(0.1)
    raise AssertionError("the game did not pause again")


def until(h, what, check, ticks=600, tries=40):
    for _ in range(tries):
        v = check()
        if v:
            return v
        run_ticks(h, ticks)
    raise AssertionError(f"never: {what}")


def do(h, cid, kind, timeout_s=120, **args):
    act(h, cid, kind, args)
    return wait_end(h, cid, timeout_s=timeout_s)


def refused(h, cid, kind, **args):
    r = h.rcon("ap_act", {"command_id": cid, "kind": kind, "args": args})
    assert r["ok"] is False, r
    return r


def me(h):
    r = h.rcon("ap_observe_self", {})
    assert r["ok"] is True, r
    return r


def platform_row(h):
    r = h.rcon("ap_platforms", {"name": NAME, "full": True})
    assert r["ok"] is True, r
    return r["platforms"][0]


def silo_ready(h, surface):
    return lua(h, f"local s=game.surfaces['{surface}'].find_entities_filtered{{name='rocket-silo'}}[1] "
                  "rcon.print(s and s.rocket_silo_status==defines.rocket_silo_status.rocket_ready "
                  "and 'yes' or 'no')") == "yes"


def power_and_silo(h, surface, x, y):
    """A powered silo full of rocket parts (set-up); its unit_number."""
    return int(lua(h, f"local s=game.surfaces['{surface}'] local f=game.forces.player "
                      f"local silo=s.create_entity{{name='rocket-silo',position={{{x},{y}}},force=f}} "
                      f"local e=s.create_entity{{name='electric-energy-interface',position={{{x},{y + 12}}},force=f}} "
                      "e.power_production=1e9/60 e.power_usage=0 e.electric_buffer_size=1e10 e.energy=1e10 "
                      f"s.create_entity{{name='substation',position={{{x},{y + 7}}},force=f}} "
                      "silo.rocket_parts=50 rcon.print(silo.unit_number)"))


def clear_ground(h, surface, x1, y1, x2, y2, tile):
    lua(h, f"local s=game.surfaces['{surface}'] s.request_to_generate_chunks({{{(x1 + x2) // 2},"
           f"{(y1 + y2) // 2}}},4) s.force_generate_chunk_requests() "
           f"for _,e in pairs(s.find_entities_filtered{{area={{{{{x1},{y1}}},{{{x2},{y2}}}}}}}) do "
           "if e.type~='character' then e.destroy() end end "
           f"local ts={{}} for x={x1},{x2} do for y={y1},{y2} do ts[#ts+1]={{name='{tile}',position={{x,y}}}} end end "
           "s.set_tiles(ts)")


def refuel(h):
    """Thrusters hold 1000 of each fluid and burn ~0.9 a tick: topped up while it flies (set-up:
    a real platform makes its own)."""
    lua(h, f"local p={PLAT} for _,t in pairs(p.surface.find_entities_filtered{{name='thruster'}}) do "
           "t.insert_fluid{name='thruster-fuel',amount=1000} "
           "t.insert_fluid{name='thruster-oxidizer',amount=1000} end")


def arrived(h, to):
    refuel(h)
    r = platform_row(h)
    return r if r.get("location") == to else None


def fly(h, to):
    """The platform's schedule to `to`, unpaused (the tool); then until it stops there."""
    s = do(h, f"sc-{to}", "platform_schedule", platform=NAME, paused=False,
           records=[{"station": to}])
    assert s["status"] == "finished", s
    return until(h, f"stopped over {to}", lambda: arrived(h, to), ticks=600, tries=120)


def test_ride_up_fly_drop_work_and_return(h):
    # ------------------------------------------------------------ set-up
    lua(h, "for _,t in pairs(game.forces.player.technologies) do t.researched=true end")
    lua(h, "game.forces.player.unlock_space_location('vulcanus')")
    # no asteroids on the way (the test platform has no turrets; set-up, put back below)
    rate = lua(h, "rcon.print(game.map_settings.asteroids.spawning_rate)")
    lua(h, "game.map_settings.asteroids.spawning_rate = 0")
    clear_ground(h, "nauvis", 30, 30, 100, 100, "grass-1")
    unit = power_and_silo(h, "nauvis", X0, Y0)
    lua(h, f"local p=game.forces.player.create_space_platform{{name='{NAME}',planet='nauvis',"
           "starter_pack='space-platform-starter-pack'} p.apply_starter_pack() "
           "local s=p.surface local ts={} for x=-6,6 do for y=-6,10 do "
           "ts[#ts+1]={name='space-platform-foundation',position={x,y}} end end s.set_tiles(ts) "
           "for _,x in ipairs({-3,3}) do local t=s.create_entity{name='thruster',position={x,7},"
           "direction=defines.direction.north,force='player'} "
           "t.insert_fluid{name='thruster-fuel',amount=20000} "
           "t.insert_fluid{name='thruster-oxidizer',amount=20000} end "
           "p.hub.get_inventory(defines.inventory.hub_main).insert{name='iron-plate',count=200}")
    kit = {"burner-mining-drill": 2, "stone-furnace": 4, "wooden-chest": 4, "coal": 50,
           "iron-plate": 20, "transport-belt": 20}
    stock(h, **kit)
    teleport(h, X0 - 20, Y0)
    start_run(h)
    until(h, "rocket_ready", lambda: silo_ready(h, "nauvis"), ticks=600)

    # ------------------------------------------------------------ ride up
    s = do(h, "far", "ride_rocket", unit_number=unit)
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach", s
    teleport(h, X0, Y0 + 7)
    s = do(h, "nope", "ride_rocket", unit_number=unit, platform="nowhere")
    assert s["status"] == "blocked" and s["reason"] == "no_platform", s
    s = do(h, "up", "ride_rocket", unit_number=unit)
    assert s["status"] == "finished", s
    rep = s["report"]
    assert rep["platform"]["name"] == NAME and rep["surface"].startswith("platform-"), rep
    assert rep["from"] == "nauvis" and s["report"]["ticks"] > 600, rep
    m = me(h)
    assert m["space"]["where"] == "hub" and m["space"]["platform"]["name"] == NAME, m
    assert m["surface"] == rep["surface"]
    assert m["inventory"].get("coal") == 50, m["inventory"]  # the inventory came along

    # ------------------------------------------------------------ in the hub
    r = refused(h, "w", "walk_to", x=5, y=5)
    assert r["error"] == "in_hub", r
    assert refused(h, "mn", "mine", x=1, y=1)["error"] == "in_hub"
    hub = rep["platform"]["hub"]["unit_number"]
    s = do(h, "tk", "take", unit_number=hub, item="iron-plate", count=50)
    assert s["status"] == "finished", s
    assert inventory(h).get("iron-plate") == 70
    s = do(h, "dr0", "drop_to_planet")  # the platform stands over Nauvis: possible, not wanted
    # (kept for the return leg; here only that it is offered is not tested)
    assert s["status"] == "finished" and s["report"]["surface"] == "nauvis", s
    # back up: a second rocket
    lua(h, "local s=game.surfaces.nauvis.find_entities_filtered{name='rocket-silo'}[1] s.rocket_parts=50")
    until(h, "second rocket", lambda: silo_ready(h, "nauvis"), ticks=600)
    teleport(h, X0, Y0 + 7)
    s = do(h, "up2", "ride_rocket", unit_number=unit, platform=NAME)
    assert s["status"] == "finished", s

    # ------------------------------------------------------------ fly to Vulcanus
    h.rcon("dev_speed", {"speed": 4})
    s = do(h, "sc-go", "platform_schedule", platform=NAME, paused=False,
           records=[{"station": "vulcanus"}])
    assert s["status"] == "finished", s
    p = until(h, "on its way", lambda: (lambda r: r if r["state"] == "on_the_path" else None)(
        platform_row(h)), ticks=120)
    s = do(h, "dr1", "drop_to_planet")
    assert s["status"] == "blocked" and s["reason"] == "travelling", s
    p = until(h, "over vulcanus", lambda: arrived(h, "vulcanus"), ticks=600, tries=120)

    # ------------------------------------------------------------ drop to Vulcanus
    s = do(h, "dr2", "drop_to_planet")
    assert s["status"] == "finished", s
    assert s["report"]["surface"] == "vulcanus", s
    m = me(h)
    assert m["surface"] == "vulcanus" and "space" not in m, m
    assert m["inventory"].get("burner-mining-drill") == 2 and m["inventory"].get("iron-plate") == 70

    # ------------------------------------------------------------ work there
    x, y = round(m["position"]["x"]), round(m["position"]["y"])
    clear_ground(h, "vulcanus", x - 12, y - 12, x + 40, y + 40, "volcanic-soil-dark")
    # ore on Vulcanus (set-up): coal for a drill without fuel (machines_down there), tungsten
    # and calcite; then the land around is charted (resources_charted there)
    lua(h, f"local s=game.surfaces.vulcanus for dx=0,3 do for dy=0,3 do "
           f"s.create_entity{{name='coal',position={{{x + 12}+dx,{y + 4}+dy}},amount=500}} "
           f"s.create_entity{{name='tungsten-ore',position={{{x + 20}+dx,{y + 4}+dy}},amount=500}} end end "
           f"s.create_entity{{name='calcite',position={{{x + 7},{y + 3}}},amount=100}}")
    h.rcon("dev_chart", {"surface": "vulcanus", "radius": 96, "x": x, "y": y})
    s = do(h, "wv", "walk_to", x=x + 6, y=y)
    assert s["status"] == "finished", s
    s = do(h, "pc", "place", item="wooden-chest", x=x + 8, y=y)
    assert s["status"] == "finished", s
    chest = s["report"]["entity"]["unit_number"]
    s = do(h, "pd", "place", item="burner-mining-drill", x=x + 13, y=y + 5)
    assert s["status"] == "finished", s
    s = do(h, "wc", "walk_to", x=x + 6, y=y + 3.5)
    assert s["status"] == "finished", s
    s = do(h, "mc", "mine", x=x + 7.5, y=y + 3.5, name="calcite", count=2)
    assert s["status"] == "finished", s
    assert inventory(h).get("calcite") == 2
    s = do(h, "pk", "pickup", unit_number=chest)
    assert s["status"] == "finished", s
    r = h.rcon("ap_surfaces", {"names": True})
    assert "vulcanus" in r["names"], r
    seen = []
    for _ in range(12):
        run_ticks(h, 1200)
        seen += h.rcon("ap_poll", {"game_events": True}).get("game_events") or []
        if any(e["event"] == "machines_down" and e.get("surface") == "vulcanus" for e in seen):
            break
    down = [e for e in seen if e["event"] == "machines_down" and e.get("surface") == "vulcanus"]
    assert down, [e["event"] for e in seen]
    assert down[0]["groups"][0]["name"] == "burner-mining-drill", down
    res = [e for e in seen if e["event"] == "resources_charted" and e.get("surface") == "vulcanus"]
    assert res and any(p["resource"] == "tungsten-ore" for p in res[0]["patches"]), \
        [(e["event"], e.get("surface")) for e in seen]

    # ------------------------------------------------------------ return: up from Vulcanus
    vunit = power_and_silo(h, "vulcanus", x + 2, y + 24)
    until(h, "vulcanus rocket", lambda: silo_ready(h, "vulcanus"), ticks=600)
    s = do(h, "wv2", "walk_to", x=x + 5, y=y + 30)
    assert s["status"] == "finished", s
    s = do(h, "up3", "ride_rocket", unit_number=vunit)
    assert s["status"] == "finished" and s["report"]["from"] == "vulcanus", s
    # a cargo landing pad on Nauvis catches the drop (set-up: placed for the force)
    pad = int(lua(h, f"local e=game.surfaces.nauvis.create_entity{{name='cargo-landing-pad',"
                     f"position={{{X0 + 20},{Y0}}},force='player'}} rcon.print(e.unit_number)"))
    fly(h, "nauvis")
    s = do(h, "dr3", "drop_to_planet")
    assert s["status"] == "finished", s
    assert s["report"]["surface"] == "nauvis" and s["report"].get("landing_pad") == pad, s
    m = me(h)
    assert m.get("surface") in (None, "nauvis") and "space" not in m, m
    assert m["inventory"].get("calcite") == 2
    lua(h, f"game.map_settings.asteroids.spawning_rate = {rate}")
