"""events.lua: the "since last report" buffer, read with ap_poll / ap_status {game_events: true}
and cleared on that read: research finished, buildings built by someone else for the run's force
(the mod's own place builds are muted), the force's buildings destroyed, the run's player's alerts;
only while a run is running; capped."""
import json

from conftest import RT


def take(rt, via="poll"):
    if via == "poll":
        r = rt.invoke("ap_poll", {"game_events": True})
    else:
        r = rt.invoke("ap_status", {"command_id": "c1", "game_events": True})
    ev = r.get("game_events")
    return ([] if ev in (None, {}) else ev), r


def furnace(rt, x=3, y=0, unit=70, force=None):
    spec = dict(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit, half=0.7)
    if force is not None:
        spec["force"] = force
    return rt.add_entity(**spec)


def test_no_events_unless_asked(rt):
    rt.m.fire("on_research_finished", research=rt.world.technologies["electronics"])
    r = rt.poll()
    assert "game_events" not in r
    ev, _ = take(rt)
    assert [e["event"] for e in ev] == ["research_finished"]


def test_research_finished_then_cleared(rt):
    tech = rt.world.technologies["electronics"]
    rt.m.fire("on_research_finished", research=tech, by_script=False)
    ev, r = take(rt)
    assert ev == [{"event": "research_finished", "technology": "electronics", "tick": rt.game.tick}]
    assert "game_events_dropped" not in r
    assert take(rt)[0] == []  # cleared on read


def test_other_forces_research_is_ignored(rt):
    other = rt.lua.table_from({"name": "enemy"})
    t = rt.lua.table_from({"name": "military", "force": other})
    rt.m.fire("on_research_finished", research=t)
    assert take(rt)[0] == []


def test_built_by_someone_else_and_destroyed(rt):
    f = furnace(rt)
    rt.m.fire("on_built_entity", entity=f, player_index=2)
    g = furnace(rt, x=6, unit=71)
    rt.m.fire("script_raised_built", entity=g)
    rt.m.fire("on_entity_died", entity=f, cause=rt.character)
    ev, _ = take(rt)
    assert [(e["event"], e.get("by"), e["unit_number"]) for e in ev] == [
        ("built", "player", 70), ("built", "script", 71), ("destroyed", None, 70)]
    assert ev[2]["cause"] == "character" and ev[2]["position"] == {"x": 3, "y": 0}


def test_trees_ghosts_other_forces_are_not_events(rt):
    tree = rt.add_tree(3, 3)
    rt.m.fire("on_entity_died", entity=tree)
    enemy = furnace(rt, unit=72, force=rt.lua.table_from({"name": "enemy"}))
    rt.m.fire("on_entity_died", entity=enemy)
    ghost = rt.add_entity(name="entity-ghost", type="entity-ghost", x=1, y=1, unit_number=73)
    rt.m.fire("on_built_entity", entity=ghost, player_index=1)
    assert take(rt)[0] == []


def test_the_mods_own_place_is_not_repeated(rt):
    """The fallback's create_entity{raise_built} raises script_raised_built inside the call: the
    place report names the entity, so it is not a game event."""
    rt.character.inventory.insert(rt.lua.table_from({"name": "stone-furnace", "count": 1}))
    assert rt.act("c1", "place", {"item": "stone-furnace", "x": 3, "y": 0})["ok"] is True
    assert rt.status("c1")["status"] == "finished"
    built = rt.world.built_events
    assert len(built) == 1 and built[1].event == "script_raised_built"
    assert take(rt)[0] == []


def test_the_mods_own_player_path_place_is_not_repeated(rt):
    rt.world.attach_player(rt.player, rt.character)
    rt.character.inventory.insert(rt.lua.table_from({"name": "stone-furnace", "count": 1}))
    rt.act("c1", "place", {"item": "stone-furnace", "x": 3, "y": 0})
    rt.run_ticks(3)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["path"] == "player", s
    assert rt.world.built_events[1].event == "on_built_entity"
    assert take(rt)[0] == []


def test_own_build_mutes_only_inside_the_build(rt):
    events = rt.lua.globals().require("scripts.events")
    f = furnace(rt)
    fire = rt.m.fire
    events.own_build(lambda: fire("script_raised_built", entity=f))
    assert take(rt)[0] == []
    fire("script_raised_built", entity=f)
    assert len(take(rt)[0]) == 1


def test_ap_status_carries_them_too(rt):
    rt.character.inventory.insert(rt.lua.table_from({"name": "coal", "count": 1}))
    f = furnace(rt)
    rt.act("c1", "insert", {"unit_number": 70, "item": "coal", "count": 1})
    rt.m.fire("on_entity_died", entity=f)
    ev, r = take(rt, via="status")
    assert r["status"] == "finished" and isinstance(r["events"], list)  # the command's own events
    assert [e["event"] for e in ev] == ["destroyed"]


def test_capped_with_dropped_count(rt):
    tech = rt.world.technologies["electronics"]
    for _ in range(60):
        rt.m.fire("on_research_finished", research=tech)
    ev, r = take(rt)
    assert len(ev) == 50 and r["game_events_dropped"] == 10
    ev, r = take(rt)
    assert ev == [] and "game_events_dropped" not in r


def test_nothing_recorded_without_a_running_run():
    rt = RT(attach=False)
    rt.player.character = rt.character
    rt.m.fire("on_research_finished", research=rt.world.technologies["electronics"])
    r = rt.invoke("ap_poll", {"game_events": True})
    assert r["game_events"] in ([], {})


def test_ap_start_clears_old_events(rt):
    rt.m.fire("on_research_finished", research=rt.world.technologies["electronics"])
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "done"})
    rt.run_id = rt._start(1)
    assert take(rt)[0] == []


def test_alerts_from_the_player_new_ones_once(rt):
    f = furnace(rt)
    at = rt.lua.globals().defines.alert_type
    alerts = {"current": {1: {at.entity_destroyed: [{"tick": 5, "target": f}]}}}

    def get_alerts(_):
        return to_table(rt, alerts["current"])
    rt.player.get_alerts = get_alerts
    ev, _ = take(rt)
    assert ev == [{"event": "alert", "alert": "entity_destroyed", "name": "stone-furnace",
                   "position": {"x": 3, "y": 0}, "tick": rt.game.tick}]
    assert take(rt)[0] == []  # still up: not again
    alerts["current"] = {}
    assert take(rt)[0] == []
    alerts["current"] = {1: {at.entity_destroyed: [{"tick": 9, "target": f}]}}
    assert len(take(rt)[0]) == 1  # gone and back: again


def to_table(rt, alerts):
    """{surface: {type: [{tick, target}]}} as Lua tables keeping the LuaEntity stand-in."""
    lua = rt.lua
    out = lua.table()
    for s, by_type in alerts.items():
        bt = lua.table()
        for t, lst in by_type.items():
            arr = lua.table()
            for i, a in enumerate(lst, 1):
                arr[i] = lua.table_from({"tick": a["tick"]})
                arr[i].target = a["target"]
            bt[t] = arr
        out[s] = bt
    return out


def test_no_alerts_without_a_player():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "x", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    r = rt.invoke("ap_poll", {"game_events": True})
    assert r["game_events"] in ([], {})
    json.dumps(r)


# --- attacked, power_low, pollution_at_spawner ---

def enemy(rt):
    return rt.lua.table_from({"name": "enemy"})


def hit(rt, entity, force, cause=None):
    fields = {"entity": entity, "force": force, "final_damage_amount": 10}
    if cause is not None:
        fields["cause"] = cause
    rt.m.fire("on_entity_damaged", **fields)


def test_attacked_by_an_enemy_once_per_entity_per_10_s(rt):
    f = furnace(rt)
    f.health = 150
    biter = rt.add_entity(name="small-biter", type="unit", x=5, y=0, force=enemy(rt))
    hit(rt, f, enemy(rt), biter)
    hit(rt, f, enemy(rt), biter)          # within 10 s: counted, no second event
    ev, _ = take(rt)
    assert ev == [{"event": "attacked", "surface": "nauvis", "name": "stone-furnace", "unit_number": 70,
                   "position": {"x": 3, "y": 0}, "cause": "small-biter", "health": 150,
                   "tick": rt.game.tick}]
    rt.game.tick += 599
    hit(rt, f, enemy(rt))
    assert take(rt)[0] == []
    rt.game.tick += 1
    hit(rt, f, enemy(rt))
    assert [e["event"] for e in take(rt)[0]] == ["attacked"]
    rt.m.fire("on_entity_died", entity=f, force=enemy(rt), cause=biter)
    assert rt.invoke("ap_pollution", {})["attacks"] == {"hits": 4, "attacked": 2, "lost": 1}


def test_attacked_is_only_enemies_hitting_our_buildings_or_character(rt):
    f = furnace(rt)
    hit(rt, f, rt.world.force)                       # our own force (e.g. a grenade)
    hit(rt, f, None)                                 # no force (fire, acid on the ground)
    tree = rt.add_tree(3, 3)
    hit(rt, tree, enemy(rt))                         # not a building
    theirs = furnace(rt, x=9, unit=71, force=enemy(rt))
    hit(rt, theirs, rt.world.force)                  # we hit theirs
    assert take(rt)[0] == []
    hit(rt, rt.character, enemy(rt))
    ev = take(rt)[0]
    assert [(e["event"], e["name"]) for e in ev] == [("attacked", "character")]
    assert rt.invoke("ap_pollution", {})["attacks"]["hits"] == 1


def test_attacked_still_interrupts_a_command_that_asks_for_damage(rt):
    """on_entity_damaged is unfiltered now: the runner still sees the character's damage."""
    rt.act("c1", "walk_to", {"x": 5, "y": 0})
    hit(rt, rt.character, enemy(rt))
    ev, s = take(rt, via="status")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert [e["event"] for e in ev] == ["attacked"]


NETWORK = """
function test_pole(unit, x, y, net)
  local e = world.add_entity{ name = "small-electric-pole", type = "electric-pole", x = x, y = y,
                              unit_number = unit, half = 0.2 }
  e.electric_network_id = net
  e.flow = { maximum_consumption = 1000, maximum_production = 500, total_transfer = 500,
             consumption_satisfaction = 0.5 }
  e.electric_network = { parent_network = setmetatable({}, { __index = function(t, k)
    if k == "flow_last_tick" then return e.flow end
  end }) }
  return e
end
"""


def tick_to(rt, t):
    """Run events.on_tick at every tick up to t (as on_tick does while a command runs)."""
    while rt.game.tick < t:
        rt.game.tick += 1
        rt.m.fire("on_tick")


def test_power_low_after_5_s_once_until_it_recovers(rt):
    rt.lua.execute(NETWORK)
    rt.game.tick = 6000
    p = rt.lua.globals().test_pole(50, 1.5, 1.5, 4)
    tick_to(rt, 6359)                                # first seen low at the check of 6060
    assert take(rt)[0] == []
    tick_to(rt, 6360)                                # low for 5 s
    ev = take(rt)[0]
    assert ev == [{"event": "power_low", "surface": "nauvis", "network": 4, "satisfaction": 0.5, "demand_w": 60000,
                   "production_max_w": 30000, "position": {"x": 1.5, "y": 1.5}, "tick": 6360}]
    tick_to(rt, 7200)
    assert take(rt)[0] == []                         # still low: said once
    p.flow.consumption_satisfaction = 1
    tick_to(rt, 7260)
    p.flow.consumption_satisfaction = 0.9
    tick_to(rt, 7620)
    assert [e["satisfaction"] for e in take(rt)[0]] == [0.9]   # recovered, then low again


def test_network_poles_are_looked_up_again_only_when_poles_change(rt):
    """A second network's pole is found after a pole is built (POLE_REFRESH_TICKS later at
    most), not by a scan of every pole every 10 s; with no pole events, after
    POLE_FULL_REFRESH_TICKS."""
    rt.lua.execute(NETWORK)
    ev_mod = rt.lua.globals().require("scripts.events")
    rt.game.tick = 6000
    rt.lua.globals().test_pole(50, 1.5, 1.5, 4)
    tick_to(rt, 6400)                                 # network 4 seen (power_low at 6360)
    assert [e["network"] for e in take(rt)[0] if e["event"] == "power_low"] == [4]
    p2 = rt.lua.globals().test_pole(51, 9.5, 1.5, 5)  # appears without any event
    tick_to(rt, 6000 + 2 * ev_mod.POLE_REFRESH_TICKS + 400)
    assert take(rt)[0] == []                          # not looked up again: nothing changed
    rt.m.fire("on_built_entity", entity=p2, player_index=1)
    take(rt)
    tick_to(rt, rt.game.tick + ev_mod.POLE_REFRESH_TICKS + 400)
    assert [e["network"] for e in take(rt)[0] if e["event"] == "power_low"] == [5]
    rt.lua.globals().test_pole(52, 19.5, 1.5, 6)
    tick_to(rt, rt.game.tick + ev_mod.POLE_FULL_REFRESH_TICKS + 400)
    assert [e["network"] for e in take(rt)[0] if e["event"] == "power_low"] == [6]


def test_power_low_ignores_networks_with_nothing_asking(rt):
    rt.lua.execute(NETWORK)
    rt.game.tick = 6000
    p = rt.lua.globals().test_pole(50, 1.5, 1.5, 4)
    p.flow.maximum_consumption = 0
    p.flow.consumption_satisfaction = 0
    tick_to(rt, 6600)
    assert take(rt)[0] == []


def test_pollution_at_spawner_first_time_only(rt):
    w = rt.world
    sp = rt.add_entity(name="biter-spawner", type="unit-spawner", x=100, y=10, unit_number=900,
                       force=enemy(rt))
    rt.game.tick = 6000
    tick_to(rt, 6600)
    assert take(rt)[0] == []
    w.pollution["3,0"] = 4.25
    tick_to(rt, 7200)
    ev = take(rt)[0]
    assert ev == [{"event": "pollution_at_spawner", "surface": "nauvis", "name": "biter-spawner", "unit_number": 900,
                   "position": {"x": 100, "y": 10}, "pollution": 4.3, "distance": 100.5,
                   "tick": 7200}]
    tick_to(rt, 9000)
    assert take(rt)[0] == []
    assert sp.valid


def test_periodic_checks_do_nothing_without_a_running_run():
    rt = RT(attach=False)
    rt.player.character = rt.character
    rt.lua.execute(NETWORK)
    rt.lua.globals().test_pole(50, 1.5, 1.5, 4)
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=100, y=10, unit_number=900,
                  force=rt.lua.table_from({"name": "enemy"}))
    rt.world.pollution["3,0"] = 4
    rt.game.tick = 6000
    tick_to(rt, 7200)
    r = rt.invoke("ap_poll", {"game_events": True})
    assert r["game_events"] in ([], {})


def test_destroyed_carries_what_a_rebuild_needs(rt):
    d = rt.lua.globals().defines.direction
    asm = rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=9, y=9,
                        unit_number=90, direction=d.east, recipe="iron-gear-wheel")
    rt.m.fire("on_entity_died", entity=asm)
    ev, _ = take(rt)
    assert ev[0]["direction"] == "east" and ev[0]["recipe"] == "iron-gear-wheel"
    ug = rt.add_entity(name="underground-belt", type="underground-belt", x=4, y=4, unit_number=91,
                       direction=d.south)
    ug.belt_to_ground_type = "output"
    rt.m.fire("on_entity_died", entity=ug)
    ev, _ = take(rt)
    assert ev[0]["direction"] == "south" and ev[0]["belt_type"] == "output" and "recipe" not in ev[0]
