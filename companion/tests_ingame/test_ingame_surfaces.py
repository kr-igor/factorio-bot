"""Several surfaces against the real game (2.1.25), server-only: a space platform (with its hub) and
a second surface made with game.create_surface each get an empty gun turret (set-up, raw Lua), the
character stays on nauvis. defences_low arrives for each surface with `surface`; `surfaces` lists
all three and marks the character's; production, power, area_status, scan and entity read a named
surface (by surface name, platform name and platform index); a ghost goes onto the platform's
surface; a surface without buildings of the force is refused."""
import time

import pytest

from test_ingame_actions import end_any_run, start_run, teleport, wait_end, act
from test_ingame_observe_scale import ok, take_events, wait_ticks
from test_ingame_defences import clear_spot, put

PNAME = f"Surf {int(time.time()) % 100000}"
OTHER = f"ap-surfaces-{int(time.time()) % 100000}"   # (a deleted surface goes at the next tick)


def lua(h, code):
    one_line = " ".join(code.split())
    return h.rcon_raw("/silent-command " + one_line, timeout_s=90).strip()


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    # a platform with its hub, and a plain second surface, each with an empty gun turret
    out = lua(harness, f"""
      local f = game.forces.player
      local p = f.create_space_platform{{name = "{PNAME}", planet = "nauvis",
                                         starter_pack = "space-platform-starter-pack"}}
      p.apply_starter_pack()
      p.surface.create_entity{{name = "gun-turret", position = {{4, 4}}, force = "player"}}
      local s = game.surfaces["{OTHER}"] or game.create_surface("{OTHER}")
      s.request_to_generate_chunks({{0, 0}}, 1)
      s.force_generate_chunk_requests()
      local pos = s.find_non_colliding_position("gun-turret", {{0, 0}}, 64, 1)
      s.create_entity{{name = "gun-turret", position = pos, force = "player"}}
      rcon.print(p.surface.name .. "|" .. p.index)
    """)
    assert "|" in out, out
    harness.psurface, pidx = out.split("|")
    harness.pindex = int(pidx)
    yield harness
    end_any_run(harness)
    lua(harness, f"""
      for _, p in pairs(game.forces.player.platforms) do
        if p.name == "{PNAME}" then p.destroy(1) end
      end
      if game.surfaces["{OTHER}"] then game.delete_surface("{OTHER}") end
    """)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def rows(h):
    r = ok(h, "ap_surfaces", {"platforms": True})
    return {x["surface"]: x for x in r["surfaces"]}


def test_alerts_and_reads_on_other_surfaces(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    put(h, "gun-turret", x0 + 1, y0 + 1)                        # an empty one on nauvis too
    start_run(h)
    take_events(h)
    h.rcon("ap_perf", {"reset": True})
    wait_ticks(h, "w1", 5000)                                   # defences checks, 600 ticks apart
    from autopilot.perf import mod_perf
    perf = mod_perf(h.rcon("ap_perf", {}))
    print("perf per tick (ms):", {k: v for k, v in perf["per_tick_ms"].items()
                                  if k in ("tick_other_surfaces", "tick_watch", "all")})
    assert perf["calls"].get("tick_other_surfaces", 0) >= 1500        # one surface per tick, in turn
    assert perf["per_tick_ms"]["tick_other_surfaces"] < 0.5           # (a small share of a tick)
    ev = [e for e in take_events(h) if e["event"] == "defences_low"]
    print("defences_low:", [(e["surface"], e["count"]) for e in ev])
    assert {e["surface"] for e in ev} == {"nauvis", h.psurface, OTHER}
    assert all(e["count"] == 1 and e["empty"] == 1 for e in ev)

    r = rows(h)
    print("surfaces:", r)
    assert {"nauvis", h.psurface, OTHER} <= set(r)
    assert r["nauvis"]["character"] is True and "character" not in r[h.psurface]
    assert r[h.psurface]["platform"]["state"]  # (read at load: a run-time require is refused)
    assert r[h.psurface]["platform"]["name"] == PNAME and r[h.psurface]["platform"]["index"] == h.pindex
    # (a new surface may hold a few entities of the force from map generation: at least the turret)
    assert r[OTHER]["buildings"] >= 1 and r[h.psurface]["buildings"] >= 2

    # production: by surface name, by platform name, by platform index
    for ref in (h.psurface, PNAME, h.pindex):
        p = ok(h, "ap_production", {"items": ["iron-plate"], "surface": ref})
        assert p["surface"] == h.psurface, (ref, p)
    assert ok(h, "ap_production", {"items": ["iron-plate"]})["surface"] == "nauvis"
    assert ok(h, "ap_production", {"items": ["iron-plate"], "surface": OTHER})["surface"] == OTHER

    # the other reads
    area = {"x1": -20, "y1": -20, "x2": 20, "y2": 20}
    a = ok(h, "ap_area_status", {**area, "surface": h.psurface})
    assert a["machines"].get("gun-turret") == {"no_ammo": 1} or "gun-turret" in str(a), a
    ok(h, "ap_power", {"surface": h.psurface})
    ok(h, "ap_supply", {"surface": h.psurface})
    ok(h, "ap_network", {"surface": h.psurface})
    s = ok(h, "ap_scan", {"radius": 20, "x": 4, "y": 4, "surface": h.psurface})
    assert "gun-turret" in str(s)
    bad = h.rcon("ap_scan", {"radius": 20, "surface": h.psurface})
    assert bad["ok"] is False and "x and y" in bad["detail"]
    e = ok(h, "ap_entity", {"x": 4, "y": 4, "name": "gun-turret", "surface": h.psurface})
    assert e["name"] == "gun-turret"
    m = ok(h, "ap_map", {"surface": h.psurface})
    assert m["surface"] == h.psurface
    # a surface of nobody's is refused
    nope = h.rcon("ap_power", {"surface": "no-such-surface"})
    assert nope["ok"] is False and nope["error"] == "bad_args" and "no surface" in nope["detail"]

    # a ghost order names its surface: on the plain surface the ground is not charted (nauvis's
    # is, there), so the refusal shows where the order went; on the platform it is the platform's
    act(h, "g1", "place_ghost", {"name": "wooden-chest", "x": 90.5, "y": 40.5, "surface": OTHER})
    st = wait_end(h, "g1")
    assert st["status"] == "blocked" and st["reason"] == "uncharted", st
    act(h, "g2", "place_ghost", {"name": "wooden-chest", "x": 6.5, "y": 6.5, "surface": h.psurface})
    st = wait_end(h, "g2")
    print("place_ghost on the platform:", st["status"], st.get("reason"))
    assert st["status"] in ("finished", "blocked") and st.get("reason") != "uncharted", st
    for kind in ("deconstruct_mark", "cancel_mark", "cancel_ghosts"):
        r = h.rcon("ap_act", {"command_id": "m" + kind, "kind": kind, "args": {
            "x1": -10, "y1": -10, "x2": 10, "y2": 10, "surface": "no-such-surface"}})
        assert r["ok"] is False and r["error"] == "bad_args", r

    # the character stayed on nauvis
    assert lua(h, "local c = game.players[1] and game.players[1].character or "
                  "game.surfaces.nauvis.find_entities_filtered{type='character'}[1]; "
                  "rcon.print(c.surface.name)") == "nauvis"
    assert rows(h)["nauvis"]["character"] is True


def test_short_reads_of_platforms_and_surfaces(h):
    """ap_surfaces groups the platforms by state unless platforms: true, names: true gives the
    names only; ap_platforms gives one line per platform, full rows by name; ap_overview names
    the surface it read; observe_self names no surface on nauvis."""
    teleport(h, 0, 0)
    start_run(h)
    r = ok(h, "ap_surfaces", {})
    print("surfaces (short):", r)
    listed = {x["surface"] for x in r["surfaces"]}
    assert "nauvis" in listed and OTHER in listed and h.psurface not in listed
    assert r["platforms"]["count"] >= 1 and sum(r["platforms"]["states"].values()) >= 1
    assert "unknown" not in r["platforms"]["states"], r  # the platform's state is read
    names = ok(h, "ap_surfaces", {"names": True})["names"]
    assert {"nauvis", OTHER, h.psurface} <= set(names)
    p = ok(h, "ap_platforms", {})
    print("platforms (lines):", p["platforms"])
    mine = [line for line in p["platforms"] if f" {PNAME}: " in line]
    assert len(mine) == 1 and mine[0].startswith(f"#{h.pindex} {PNAME}: "), p
    full = ok(h, "ap_platforms", {"name": PNAME})["platforms"]
    assert full[0]["name"] == PNAME and "hub" in full[0]
    assert ok(h, "ap_overview", {})["surface"] == "nauvis"
    assert ok(h, "ap_overview", {"surface": h.psurface})["surface"] == h.psurface
    assert "surface" not in ok(h, "ap_observe_self", {})
