"""The defence rating (rating.lua) against the real game (2.1.25), server-only: `enemies
{defence}`'s verdict follows the evolution factor, and the defence_outgunned, evolution_tier and
nest_absorbing_pollution alerts arrive in game_events.

Set-up only: turrets by dev_place (force player), ammo by dev_insert, the evolution factor by
`game.forces.enemy.set_evolution_factor`, a disabled spawner in a polluted chunk by
dev_scene_spawner (then polluted more: a spawner absorbs ~20 pollution a second). Teardown removes
every enemy entity within TEARDOWN_TILES of spawn (natural bases lie beyond ~450 tiles), the
pollution and the turrets, and sets the evolution back to 0."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import ok, take_events, wait_ticks

TEARDOWN_TILES = 400
CHECK = 3600            # rating.CHECK_TICKS


def evo(h, f):
    h.rcon_raw(f"/silent-command game.forces.enemy.set_evolution_factor({f}, game.surfaces.nauvis)")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    evo(harness, 0)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 1})
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})
    harness.rcon("dev_scene_clear")
    harness.rcon_raw(
        "/silent-command local s = game.surfaces.nauvis "
        f"for _, e in pairs(s.find_entities_filtered{{force = 'enemy', position = {{0, 0}}, "
        f"radius = {TEARDOWN_TILES}}}) do if e.valid then e.destroy() end end "
        "s.clear_pollution()")
    evo(harness, 0)
    left = harness.rcon_raw(
        "/silent-command rcon.print(game.surfaces.nauvis.count_entities_filtered{force = 'enemy', "
        f"position = {{0, 0}}, radius = {TEARDOWN_TILES}}})")
    assert left.strip() == "0", left
    teleport(harness, 0, 0)


def turrets(h, n=4, ammo="firearm-magazine"):
    r = h.rcon("dev_find", {"what": "clear_area", "w": 3 * n + 2, "h": 4})
    assert r.get("left_top"), r
    x, y = r["left_top"]["x"] + 1, r["left_top"]["y"] + 1
    placed = ok(h, "dev_place", {"name": "gun-turret",
                                 "positions": [{"x": x + 1 + 3 * i, "y": y + 1}
                                               for i in range(n)]})["unit_numbers"]
    assert len(placed) == n
    h.placed.extend(placed)
    for u in placed:
        ok(h, "dev_insert", {"unit_number": u, "items": {ammo: 20}})
    return x + 1 + 1.5 * (n - 1), y + 1


def rating(h):
    r = ok(h, "ap_enemies", {"defence": True}, timeout_s=30)
    print("rating:", {k: r[k] for k in ("evolution", "outgunned", "marginal", "sites_total")})
    return r


def events_of(h, name):
    return [e for e in take_events(h) if e["event"] == name]


def test_the_verdict_flips_from_holds_to_outgunned_as_evolution_climbs(h):
    teleport(h, 0, 0)
    cx, cy = turrets(h)
    start_run(h)
    r = rating(h)
    assert r["sites_total"] == 1
    s = r["sites"][0]
    print(s)
    assert s["turrets"] == {"gun-turret": 4}
    assert s["weapons"] == [{"turret": "gun-turret", "ammo": "firearm-magazine", "n": 4}]
    assert abs(s["place"]["x"] - cx) < 2 and abs(s["place"]["y"] - cy) < 2
    assert s["verdict"] == "holds" and s["vs"] == "small-biter"
    assert r["evolution"]["units_pct"] == {"small-biter": 100}
    assert r["evolution"]["next"]["at"] == 0.2
    assert "medium-biter" in r["evolution"]["next"]["units"]
    evo(h, 0.6)
    s = rating(h)["sites"][0]
    print(s)
    assert s["verdict"] == "outgunned" and s["beats"] < 8
    assert s["vs"].startswith("big-")
    assert "physical resistance 8/10%" in s["reason"]


def test_an_outgunned_site_raises_defence_outgunned(h):
    teleport(h, 0, 0)
    cx, cy = turrets(h)
    evo(h, 0.6)
    start_run(h)
    take_events(h)
    ok(h, "dev_speed", {"speed": 4})
    ev = []
    for i in range(4):                     # two checks confirm it; allow two more for slack
        wait_ticks(h, f"w1{i}", CHECK)
        ev += events_of(h, "defence_outgunned")
        if ev:
            break
    print("defence_outgunned:", ev)
    if not ev:
        rating(h)
        print("state:", h.rcon_raw("/silent-command local r = (storage.watch or {}).rating "
                                   "rcon.print(serpent.line(r and {last = r.last, now = game.tick, "
                                   "pass = r.pass ~= nil, sites = r.alerts and r.alerts.sites}))"))
    assert len(ev) == 1
    site = ev[0]["sites"][0]
    assert site["verdict"] == "outgunned" and site["turrets"] == {"gun-turret": 4}
    assert abs(site["place"]["x"] - cx) < 2
    assert ev[0]["evolution"]["factor"] >= 0.6
    wait_ticks(h, "w2", 2 * CHECK)
    assert events_of(h, "defence_outgunned") == []          # not again before the reminder


def test_crossing_a_tier_raises_evolution_tier(h):
    teleport(h, 0, 0)
    evo(h, 0.19)
    start_run(h)
    take_events(h)
    ok(h, "dev_speed", {"speed": 4})
    wait_ticks(h, "w1", CHECK + 600)                       # the first check: the baseline
    evo(h, 0.21)
    wait_ticks(h, "w2", CHECK + 600)
    ev = events_of(h, "evolution_tier")
    print("evolution_tier:", ev)
    changed = [e for e in ev if e["stage"] == "changed"]
    assert len(changed) == 1 and changed[0]["at"] == 0.2
    assert "medium-biter" in changed[0]["units"]


def test_a_spawner_in_a_polluted_chunk_raises_nest_absorbing_pollution(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 0})
    pos = sp["spawner"]["position"]
    h.rcon_raw("/silent-command game.surfaces.nauvis.pollute("
               f"{{{pos['x']}, {pos['y']}}}, 200000)")
    teleport(h, pos["x"] - 70, pos["y"])
    turrets(h, n=1)
    start_run(h)
    take_events(h)
    ok(h, "dev_speed", {"speed": 4})
    wait_ticks(h, "w1", 2 * CHECK + 600)
    ev = events_of(h, "nest_absorbing_pollution")
    print("nest_absorbing_pollution:", ev)
    assert len(ev) == 1 and ev[0]["count"] == 1
    n = ev[0]["nests"][0]
    assert n["spawners"] == 1 and n["distance"] < 224
    assert abs(n["place"]["x"] - pos["x"]) < 2 and abs(n["place"]["y"] - pos["y"]) < 2
    assert n["nearest_building"]["name"] == "gun-turret"
    assert n["threat"]["score"] >= 1
    r = rating(h)
    assert len(r["nests_absorbing"]) == 1
    assert r["sites"][0]["nearest_nest"]["distance"] < 100
    assert r["sites"][0].get("attacks_coming") is True


def test_a_spawner_the_pollution_alert_touched_counts_while_its_chunk_reads_0(h):
    """A spawner absorbs up to 20 pollution a second, so a thin cloud's spawner chunk often reads
    0 between updates: a live run's defence review said nests 0 while pollution_near_spawners had
    just said the cloud touched it. A spawner watch's pass saw touched counts as absorbing for
    rating.ABSORB_TICKS, whatever its chunk reads now."""
    sp = ok(h, "dev_scene_spawner", {"pollution": 0})
    pos = sp["spawner"]["position"]
    h.rcon_raw("/silent-command game.surfaces.nauvis.pollute("
               f"{{{pos['x']}, {pos['y']}}}, 200000)")
    teleport(h, pos["x"] - 70, pos["y"])
    turrets(h, n=1)
    start_run(h)
    take_events(h)
    ok(h, "dev_speed", {"speed": 4})
    wait_ticks(h, "w1", 1500)                              # two pollution passes (600 ticks)
    ev = events_of(h, "pollution_near_spawners")
    print("pollution_near_spawners:", ev)
    assert ev and ev[-1]["distance_chunks"] == 0 and ev[-1]["touching"] == 1
    h.rcon_raw("/silent-command game.surfaces.nauvis.clear_pollution()")
    r = rating(h)
    print("nests:", r["nests_absorbing"])
    assert len(r["nests_absorbing"]) == 1
    n = r["nests_absorbing"][0]
    assert abs(n["place"]["x"] - pos["x"]) < 2 and abs(n["place"]["y"] - pos["y"]) < 2
