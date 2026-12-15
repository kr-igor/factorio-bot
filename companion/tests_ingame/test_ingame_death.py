"""The run's character dies, against the real game (2.1.25), server-only.

On a player's game the game itself respawns a dead player at the respawn point after the respawn
time and leaves a character-corpse with the inventory. The test server has no player: the game
still leaves the corpse with the inventory for the player-less test character (measured), and
autopilot-devtools emulates the respawn (a new test character at the force's spawn once the
character prototype's respawn_time, 10 s = 600 ticks, of game time has passed). Claude's side:
the dying command ends interrupted / died, observe_self shows the death state, every action but
`wait` answers `dead`, `wait until respawned` runs the game until the new character is there,
and mining the corpse gives the items back."""
import json

import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, teleport, wait_end
from test_ingame_observe_scale import ok
from test_ingame_place import stock

RESPAWN_TICKS = 600


@pytest.fixture
def h(harness):
    end_any_run(harness)
    # corpses an earlier test left (the paused-death test leaves its own) would count here
    harness.rcon_raw("/silent-command for _, e in pairs(game.surfaces.nauvis.find_entities_filtered"
                     "{name = 'character-corpse'}) do e.destroy() end")
    yield harness
    end_any_run(harness)
    # a test character for the next tests, whatever happened here
    assert harness.rcon("dev_character", {})["ok"] is True


def test_death_wait_for_the_respawn_and_mine_the_corpse(h):
    at = teleport(h, 12, -6)
    assert stock(h, iron_plate=37, coal=5) == {"iron-plate": 37, "coal": 5}
    start_run(h)
    unit = ok(h, "dev_ping")["test_character"]["unit_number"]

    # killed while a command runs: it ends interrupted / died and the game pauses
    act(h, "w0", "wait", {"ticks": 36000})
    k = ok(h, "dev_kill", {"unit_number": unit})
    assert k["died"] is True
    s = wait_end(h, "w0")
    assert (s["status"], s["reason"]) == ("interrupted", "died"), s
    assert poll(h)["paused"] is True

    me = ok(h, "ap_observe_self")
    print("dead:", json.dumps(me))
    assert me["alive"] is False and me["health"] == 0
    dead = me["dead"]
    assert 0 < dead["ticks_to_respawn"] <= RESPAWN_TICKS
    assert abs(dead["respawn_position"]["x"]) < 1 and abs(dead["respawn_position"]["y"]) < 1
    assert len(dead["corpses"]) == 1
    corpse = dead["corpses"][0]
    assert corpse["name"] == "character-corpse"
    assert corpse["items"] == {"iron-plate": 37, "coal": 5}
    assert abs(corpse["position"]["x"] - at["x"]) < 1 and abs(corpse["position"]["y"] - at["y"]) < 1

    # dead: other actions and the observations around the character say so; time stands still
    tick = poll(h)["tick"]
    r = h.rcon("ap_act", {"command_id": "x", "kind": "walk_to", "args": {"x": 0, "y": 0}})
    assert r["ok"] is False and r["error"] == "dead" and "wait" in r["detail"], r
    r = h.rcon("ap_scan", {})
    assert r["ok"] is False and r["error"] == "dead", r
    assert ok(h, "ap_map", {"types": ["resources"]})["resources"]["total"] > 0
    assert poll(h)["tick"] == tick and ok(h, "dev_ping").get("test_character") is None

    # wait runs the game time until the respawn
    to_go = ok(h, "ap_observe_self")["dead"]["ticks_to_respawn"]
    act(h, "w1", "wait", {"until": {"respawned": True}, "max_ticks": 2000})
    s = wait_end(h, "w1", timeout_s=60)
    print("respawn wait:", s["report"])
    assert s["status"] == "finished" and s.get("reason") is None, s
    r = s["report"]
    assert r["condition_met"] is True and r["respawned"] is True
    assert to_go <= r["waited"] <= to_go + 2, (to_go, r)

    me = ok(h, "ap_observe_self")
    assert me["alive"] is True and me["inventory"] == {}
    assert abs(me["position"]["x"]) < 3 and abs(me["position"]["y"]) < 3
    assert me["corpses"][0]["items"] == {"iron-plate": 37, "coal": 5}
    assert ok(h, "dev_ping")["test_character"]["unit_number"] != unit

    # walk back to the corpse and mine it: the items come back
    act(h, "w2", "walk_to", {**corpse["position"], "why": "to my corpse"})
    s = wait_end(h, "w2", timeout_s=30)
    assert s["status"] == "finished", s
    act(h, "m", "mine", {**corpse["position"], "name": "character-corpse"})
    s = wait_end(h, "m", timeout_s=30)
    print("mine the corpse:", s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["gained"] == {"iron-plate": 37, "coal": 5}
    me = ok(h, "ap_observe_self")
    assert me["inventory"] == {"iron-plate": 37, "coal": 5} and "corpses" not in me


def test_a_test_character_killed_while_paused_respawns_only_while_time_passes(h):
    teleport(h, 6, 6)
    start_run(h)
    unit = ok(h, "dev_ping")["test_character"]["unit_number"]
    ok(h, "dev_kill", {"unit_number": unit})
    first = ok(h, "ap_observe_self")["dead"]["ticks_to_respawn"]
    assert first == RESPAWN_TICKS
    r = h.rcon("ap_act", {"command_id": "c", "kind": "craft",
                          "args": {"recipe": "iron-gear-wheel", "count": 1}})
    assert r["ok"] is False and r["error"] == "dead"
    act(h, "w", "wait", {"ticks": 100})
    s = wait_end(h, "w")
    assert s["status"] == "finished" and s["report"]["respawned"] is False
    assert ok(h, "ap_observe_self")["dead"]["ticks_to_respawn"] == RESPAWN_TICKS - 100
    act(h, "w2", "wait", {"until": {"respawned": True}})
    s = wait_end(h, "w2", timeout_s=60)
    assert s["report"]["condition_met"] is True and s["report"]["waited"] in (500, 501)
