"""The run's character dies (runner.dead / corpses, wait while dead, observations while dead,
mining the corpse). A player's death is the game's: the character goes, a character-corpse holds
its items, LuaPlayer.ticks_to_respawn counts down while the game runs and the game gives the
player a new character at the respawn point. On the test server devtools emulates the respawn
through the test interface (respawn_pending, set_character)."""
import pytest

from conftest import RT

RESPAWN = 600


def die(rt, respawn=RESPAWN, items=None):
    """The game kills the run's character: on_entity_died (the entity still valid), a corpse
    with its items at its position, then on_player_died; the player has no character and a
    respawn scheduled."""
    c = rt.character
    tick = rt.game.tick
    corpse = rt.add_entity(name="character-corpse", type="character-corpse", x=c.position.x,
                           y=c.position.y, inventories=[items or {"iron-plate": 37, "coal": 5}])
    corpse.character_corpse_tick_of_death = tick
    rt.m.fire("on_entity_died", entity=c)
    c.valid = False
    rt.player.character = None
    rt.player.ticks_to_respawn = respawn
    rt.m.fire("on_player_died", player_index=1)
    return corpse


def respawn(rt, x=0, y=0):
    """The game respawns the player: a new character at the respawn point."""
    c = rt.world.new_character(x, y)
    rt.character = c
    rt.player.character = c
    rt.player.ticks_to_respawn = None
    return c


@pytest.fixture
def d():
    rt = RT()
    rt.player.surface = rt.world.surface
    rt.player.force = rt.world.force
    rt.player.connected = True
    rt.character.position = rt.lua.table_from({"x": 40, "y": 3})
    rt.player.position = rt.character.position
    return rt


def test_death_mid_action_then_observe_self_shows_the_death_state(d):
    assert d.act("w", "walk_to", {"x": 60, "y": 3})["ok"] is True
    d.run_ticks(2)
    die(d)
    s = d.status("w")
    assert (s["status"], s["reason"]) == ("interrupted", "died") and d.game.tick_paused
    me = d.invoke("ap_observe_self")
    assert me["ok"] is True and me["alive"] is False and me["health"] == 0
    dead = me["dead"]
    assert dead["ticks_to_respawn"] == RESPAWN
    assert dead["respawn_position"] == {"x": 0, "y": 0}
    assert len(dead["corpses"]) == 1
    corpse = dead["corpses"][0]
    assert corpse["name"] == "character-corpse" and corpse["items"] == {"iron-plate": 37,
                                                                        "coal": 5}
    assert corpse["position"] == {"x": 40, "y": 3} and corpse["distance"] == 40.1


def test_while_dead_only_wait_runs_and_observations_say_dead(d):
    die(d)
    r = d.act("p", "place", {"item": "stone-furnace", "x": 3, "y": 0})
    assert r["ok"] is False and r["error"] == "dead"
    assert "respawns" in r["detail"] and "wait" in r["detail"] and "corpse" in r["detail"]
    for cmd, args in (("ap_scan", {}), ("ap_entity", {"unit_number": 5}),
                      ("ap_production", {"items": ["iron-plate"]})):
        r = d.invoke(cmd, args)
        assert r["ok"] is False and r["error"] == "dead", (cmd, r)
    # the force's observations still answer
    assert d.invoke("ap_research")["ok"] is True
    assert d.invoke("ap_pollution", {"radius": 64})["ok"] is True
    assert d.invoke("ap_map", {"types": ["buildings"]})["ok"] is True
    # wait: conditions on the character or a building are refused
    r = d.act("w0", "wait", {"until": {"item_count": {"name": "wood", "count": 1}}})
    assert r["ok"] is False and r["error"] == "bad_args" and "dead" in r["detail"]


def test_wait_until_respawned_runs_through_the_respawn(d):
    die(d)
    assert d.act("w", "wait", {"until": {"respawned": True}, "max_ticks": 2000})["ok"] is True
    assert d.game.tick_paused is False
    assert d.run_ticks(100) == 100                  # dead: the wait goes on
    s = d.status("w")
    assert s["status"] == "running" and s["report"]["respawned"] is False
    respawn(d)
    d.run_ticks(5)
    s = d.status("w")
    assert (s["status"], s.get("reason")) == ("finished", None)
    r = s["report"]
    assert r["condition_met"] is True and r["respawned"] is True and r["waited"] == 101
    me = d.invoke("ap_observe_self")
    assert me["alive"] is True and me["position"] == {"x": 0, "y": 0}
    assert me["corpses"][0]["items"] == {"iron-plate": 37, "coal": 5}  # still there


def test_wait_ticks_while_dead_keeps_waiting_after_the_respawn(d):
    die(d)
    assert d.act("w", "wait", {"ticks": 50})["ok"] is True
    d.run_ticks(10)
    respawn(d)
    assert d.run_ticks(100) == 40
    s = d.status("w")
    assert s["status"] == "finished" and s["report"]["respawned"] is True


def test_respawned_holds_at_once_while_alive(d):
    r = d.act("w", "wait", {"until": {"respawned": True}})
    assert r["ok"] is True
    s = d.status("w")
    assert s["status"] == "finished" and s["report"]["condition_met"] is True
    assert s["report"]["waited"] == 0 and "respawned" not in s["report"]


def test_dying_again_while_waiting_ends_the_wait(d):
    die(d)
    d.act("w", "wait", {"ticks": 5000})
    d.run_ticks(3)
    respawn(d)
    d.run_ticks(3)
    die(d)
    s = d.status("w")
    assert (s["status"], s["reason"]) == ("interrupted", "died")


def test_a_disconnected_dead_player_is_no_character(d):
    die(d)
    d.player.connected = False
    r = d.act("w", "wait", {"ticks": 5})
    assert r["ok"] is False and r["error"] == "no_character"


def test_mining_the_corpse_gives_the_items_back(d):
    corpse = die(d)
    respawn(d, 38, 3)                                # walked back next to it
    r = d.act("m", "mine", {"x": 40, "y": 3, "name": "character-corpse"})
    assert r["ok"] is True, r
    d.run_ticks(100)
    s = d.status("m")
    assert s["status"] == "finished", s
    assert s["report"]["gained"]["iron-plate"] == 37 and s["report"]["gained"]["coal"] == 5
    assert d.character.inventory.get_item_count("iron-plate") == 37
    assert corpse.valid is False
    assert "corpses" not in d.invoke("ap_observe_self")


def test_test_server_respawn_through_the_test_interface():
    """No player (index 0): the test character dies, devtools says when the new one comes
    (respawn_pending) and hands it over (set_character)."""
    rt = RT(devtools=True, attach=False)
    iface = rt.m.fake.interfaces["claude-autopilot-test"]
    assert iface.take_over(0, "test", rt.character)["ok"] is True
    rid = rt.invoke("ap_poll")["run_id"]
    assert rt.invoke("ap_start", {"run_id": rid})["ok"] is True
    c = rt.character
    rt.m.fire("on_entity_died", entity=c)
    c.valid = False
    iface.respawn_pending(rt.game.tick + 60, rt.world.surface, rt.world.force)
    me = rt.invoke("ap_observe_self")
    assert me["alive"] is False and me["dead"]["ticks_to_respawn"] == 60
    assert rt.act("w", "wait", {"until": {"respawned": True}})["ok"] is True
    rt.run_ticks(30)
    assert rt.invoke("ap_observe_self")["dead"]["ticks_to_respawn"] == 30
    new = rt.world.new_character(1, 1)
    iface.set_character(new)
    rt.run_ticks(5)
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["respawned"] is True
    assert rt.invoke("ap_observe_self")["alive"] is True


def test_no_dead_state_without_devtools_on_a_test_style_run(d):
    """storage.test_respawn is read only with autopilot-devtools active."""
    d.lua.execute("storage.test_respawn = {tick = 99999}")
    d.character.valid = False
    d.player.character = None
    d.player.ticks_to_respawn = None
    r = d.act("w", "wait", {"ticks": 5})
    assert r["ok"] is False and r["error"] == "no_character"
