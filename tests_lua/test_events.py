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
