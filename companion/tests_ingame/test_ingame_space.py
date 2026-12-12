"""The rocket silo and space platforms against the real game (2.1.25), server-only: a silo placed
with `place`, fed rocket parts (set-up: the rocket-part recipe's ingredients are not the point),
`rocket_silos` shows its status and the rocket_ready alert comes; `platform_create` makes a
platform that waits for its pack, which `rocket_silo` loads and launches; the platform's hub
arrives; `platform_build` puts a foundation tile ghost and an entity ghost on the platform surface
and its hub builds them from its inventory; `platform_requests` asks the hub for iron plate, a
second rocket delivers it; `platform_schedule` sends the platform to another planet (set-up: a
thruster with fuel and oxidizer) and `platforms` shows its route; a cargo landing pad takes
requests. Set-up only (raw commands): research, ground clearing, the silo's power and rocket
parts, the hub's spare items, the thruster's fluids."""
import time

import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end
from test_ingame_place import stock

NAME = f"Test {int(time.time()) % 100000}"
X0, Y0 = 60, 60  # the silo's centre; pads and power beside it


@pytest.fixture
def h(harness):
    end_any_run(harness)
    # set-up researches everything; the technologies researched before are put back afterwards
    # (other tests depend on the force's bonuses)
    before = harness.rcon_raw(
        "/silent-command local t={} for n,x in pairs(game.forces.player.technologies) do "
        "if x.researched then t[#t+1]=n end end rcon.print(table.concat(t,','))").strip()
    yield harness
    end_any_run(harness)
    harness.rcon_raw(
        "/silent-command local keep={} for n in ('" + before + "'):gmatch('[^,]+') do keep[n]=true end "
        "for n,x in pairs(game.forces.player.technologies) do x.researched = keep[n] == true end")


PLAT = f"(function() for _,p in pairs(game.forces.player.platforms) do if p.name=='{NAME}' then return p end end end)()"


def lua(h, code):
    return h.rcon_raw("/silent-command " + code).strip()


def run_ticks(h, n):
    assert h.rcon("dev_run_ticks", {"ticks": n})["ok"] is not False
    for _ in range(600):
        if h.rcon("dev_ping", {}).get("paused"):
            return
        time.sleep(0.1)
    raise AssertionError("the game did not pause again")


def refused(h, cid, kind, **args):
    r = h.rcon("ap_act", {"command_id": cid, "kind": kind, "args": args})
    assert r["ok"] is False, r
    return r


def do(h, cid, kind, **args):
    act(h, cid, kind, args)
    return wait_end(h, cid, timeout_s=90)


def until(h, what, check, ticks=600, tries=25):
    for _ in range(tries):
        v = check()
        if v:
            return v
        run_ticks(h, ticks)
    raise AssertionError(f"never: {what}")


def silo_row(h):
    r = h.rcon("ap_rocket_silos", {})
    assert r["ok"] is True, r
    return r["silos"][0] if r["silos"] else None


def platform_row(h, name):
    r = h.rcon("ap_platforms", {"name": name})
    assert r["ok"] is True, r
    return r["platforms"][0] if r["platforms"] else None


def fill_parts(h):
    lua(h, "local s=game.surfaces.nauvis.find_entities_filtered{name='rocket-silo'}[1] "
           "s.rocket_parts=50")


def setup_ground(h):
    for _ in range(4):
        lua(h, "local s=game.surfaces.nauvis s.request_to_generate_chunks({60,60},6) "
               "s.force_generate_chunk_requests()")
        h.rcon("dev_chart", {"radius": 200, "follow": 2})
        time.sleep(0.5)
    lua(h, "for _,t in pairs(game.forces.player.technologies) do t.researched=true end")
    lua(h, "local s=game.surfaces.nauvis for _,e in pairs(s.find_entities_filtered{"
           "area={{30,30},{100,100}}}) do if e.type=='tree' or e.type=='simple-entity' or "
           "e.type=='cliff' or e.type=='fish' or e.type=='rocket-silo' or "
           "e.type=='cargo-landing-pad' or e.type=='electric-energy-interface' or "
           "e.type=='electric-pole' then e.destroy() end end "
           "local ts={} for x=30,100 do for y=30,100 do ts[#ts+1]={name='grass-1',position={x,y}} end end "
           "s.set_tiles(ts)")
    lua(h, "game.forces.player.platforms = nil")  # (read-only; ignored) the map is fresh anyway


def test_silo_platform_build_requests_and_a_schedule(h):
    setup_ground(h)
    teleport(h, X0 - 8, Y0 + 7)
    stock(h, **{"rocket-silo": 1, "cargo-landing-pad": 1, "space-platform-starter-pack": 2,
                "iron-plate": 100, "wooden-chest": 1})
    start_run(h)
    s = do(h, "silo", "place", item="rocket-silo", x=X0, y=Y0)
    assert s["status"] == "finished", s
    unit = s["report"]["entity"]["unit_number"]
    # power: a substation and an energy interface (set-up)
    lua(h, "local s=game.surfaces.nauvis local f=game.forces.player "
           f"local e=s.create_entity{{name='electric-energy-interface',position={{{X0},{Y0 + 12}}},force=f}} "
           "e.power_production=1e9/60 e.power_usage=0 e.electric_buffer_size=1e10 e.energy=1e10 "
           f"s.create_entity{{name='substation',position={{{X0},{Y0 + 7}}},force=f}}")
    fill_parts(h)
    row = silo_row(h)
    assert row["unit_number"] == unit and row["parts_needed"] == 50 and not row["rocket_ready"]
    assert row["auto_launch"] is False and row["cargo"] in ({}, []) 

    # a platform that waits for its starter pack
    s = do(h, "pc", "platform_create", planet="nauvis", name=NAME)
    assert s["status"] == "finished", s
    p = platform_row(h, NAME)
    assert p["state"] == "waiting_for_starter_pack" and "hub" not in p
    assert refused(h, "pc2", "platform_create", planet="nauvis", name=NAME)["error"] == "bad_args"
    s = do(h, "pb0", "platform_build", platform=NAME, tiles=[{"x": 5, "y": 0}])
    assert s["status"] == "blocked" and s["reason"] == "no_surface", s

    # the rocket stands: rocket_ready is announced once, with auto-launch off
    row = until(h, "rocket_ready", lambda: (lambda r: r if r and r["rocket_ready"] and r["cargo_slots"] else None)(
        silo_row(h)), ticks=1200)
    assert row["cargo_slots"] >= 1
    events = []
    for _ in range(10):
        run_ticks(h, 600)
        events += [e for e in h.rcon("ap_poll", {"game_events": True}).get("game_events") or []
                   if e["event"] == "rocket_ready"]
    assert len(events) == 1 and events[0]["silos"][0]["unit_number"] == unit, events

    # load the pack and launch: the platform's hub arrives
    s = do(h, "ld", "rocket_silo", unit_number=unit, launch=True, platform=NAME, load=[
        {"item": "space-platform-starter-pack", "count": 1}])
    assert s["status"] == "finished", s
    assert s["report"]["loaded"] == {"space-platform-starter-pack": 1}
    assert s["report"]["launched"]["cargo"] == {"space-platform-starter-pack": 1}
    s = do(h, "ld2", "rocket_silo", unit_number=unit, launch=True)
    assert s["status"] == "blocked" and s["reason"] == "not_ready", s
    p = until(h, "the hub arrives", lambda: (lambda r: r if r and r.get("hub") else None)(
        platform_row(h, NAME)), ticks=600)
    assert p["state"] != "waiting_for_starter_pack"
    assert p["hub"]["items"].get("space-platform-foundation", 0) > 0, p["hub"]
    assert p["location"] == "nauvis" and p["thrusters"]["count"] == 0

    # ghosts on the platform: foundation, and an entity the hub lacks until it holds it
    s = do(h, "pb1", "platform_build", platform=NAME,
           tiles=[{"x1": 5, "y1": -1, "x2": 7, "y2": 1}],
           entities=[{"name": "inserter", "x": -4.5, "y": 0.5}])
    assert s["status"] == "finished", s
    assert s["report"]["tiles"]["placed"] == 4, s["report"]["tiles"]
    assert len(s["report"]["ghosts"]) == 1, s["report"]
    p = platform_row(h, NAME)
    assert p["ghosts"]["missing"].get("inserter") == 1, p["ghosts"]
    lua(h, f"local p={PLAT} "
           "p.hub.get_inventory(defines.inventory.hub_main).insert{name='inserter',count=1}")
    p = until(h, "ghosts built", lambda: (lambda r: r if r["ghosts"]["count"] == 0 else None)(
        platform_row(h, NAME)), ticks=300)
    built = lua(h, f"local s={PLAT}.surface "
                   "rcon.print(s.get_tile(5,-1).name .. ' ' .. #s.find_entities_filtered{name='inserter'})")
    assert built == "space-platform-foundation 1", built
    # a thruster (set-up: the game's own placement check refuses it as a ghost on 2.1.25)
    lua(h, f"local p={PLAT} p.surface.create_entity{{name='thruster',position={{-2,-4}},"
           "direction=defines.direction.north,force=game.forces.player}")
    p = platform_row(h, NAME)
    assert p["thrusters"]["count"] == 1 and p["thrusters"]["fuelled"] == 0

    # a request to the hub, delivered by a second rocket
    s = do(h, "rq", "platform_requests", platform=NAME,
           requests=[{"item": "iron-plate", "count": 60}])
    assert s["status"] == "finished", s
    assert s["report"]["platform"]["hub"]["requests"] == [{"item": "iron-plate", "count": 60}]
    assert refused(h, "rq2", "platform_requests", platform=NAME,
                   requests=[{"item": "nothing", "count": 1}])["error"] == "bad_args"
    fill_parts(h)
    until(h, "second rocket", lambda: (lambda r: r if r and r["rocket_ready"] and r["cargo_slots"] else None)(
        silo_row(h)), ticks=1200)
    s = do(h, "ld3", "rocket_silo", unit_number=unit, load=[{"item": "iron-plate", "count": 60}])
    assert s["status"] == "finished" and s["report"]["silo"]["cargo"] == {"iron-plate": 60}, s
    s = do(h, "ld4", "rocket_silo", unit_number=unit, unload=True)
    assert s["status"] == "finished" and s["report"]["unloaded"] == {"iron-plate": 60}, s
    s = do(h, "ld5", "rocket_silo", unit_number=unit, auto_launch=True,
           load=[{"item": "iron-plate", "count": 60}])
    assert s["status"] == "finished" and s["report"]["silo"]["auto_launch"] is True, s
    s = do(h, "ld6", "rocket_silo", unit_number=unit, launch=True, platform=NAME)
    assert s["status"] == "finished", s
    until(h, "the plates arrive", lambda: platform_row(h, NAME)["hub"]["items"].get(
        "iron-plate", 0) >= 60, ticks=600)

    # a schedule to another planet; the thruster gets fuel (set-up)
    lua(h, f"local s={PLAT}.surface "
           "local t=s.find_entities_filtered{name='thruster'}[1] "
           "t.insert_fluid{name='thruster-fuel',amount=1000} "
           "t.insert_fluid{name='thruster-oxidizer',amount=1000}")
    s = do(h, "sc", "platform_schedule", platform=NAME, paused=False, records=[
        {"station": "vulcanus", "wait": [{"type": "time", "seconds": 30}]},
        {"station": "nauvis", "wait": [{"type": "time", "seconds": 30}]}])
    assert s["status"] == "finished", s
    assert [r["station"] for r in s["report"]["platform"]["schedule"]["records"]] == [
        "vulcanus", "nauvis"]
    assert refused(h, "sc2", "platform_schedule", platform=NAME,
                   records=[{"station": "nowhere"}])["error"] == "bad_args"
    p = until(h, "departure", lambda: (lambda r: r if r.get("route") and r["speed"] > 0 else None)(
        platform_row(h, NAME)), ticks=300)
    assert p["state"] == "on_the_path" and p["speed"] > 0 and p["destination"] == "vulcanus"
    assert p["route"]["from"] == "nauvis" and p["route"]["to"] == "vulcanus", p["route"]
    assert p["thrusters"]["fuelled"] == 1

    # a cargo landing pad takes requests
    teleport(h, X0 + 8, Y0 + 7)
    s = do(h, "pad", "place", item="cargo-landing-pad", x=X0 + 14, y=Y0 + 2)
    assert s["status"] == "finished", s
    pu = s["report"]["entity"]["unit_number"]
    s = do(h, "padr", "landing_pad_requests", unit_number=pu,
           requests=[{"item": "iron-plate", "count": 40}])
    assert s["status"] == "finished", s
    r = h.rcon("ap_landing_pad", {})
    assert r["count"] == 1 and r["pads"][0]["requests"] == [{"item": "iron-plate", "count": 40}], r
