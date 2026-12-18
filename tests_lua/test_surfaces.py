"""Several surfaces: the alerts watch every surface the force has buildings on (each event carries
`surface`), remote reads take a `surface`, and `surfaces` lists them."""
import pytest

from test_defences import gun, checks
from test_watch import events, settle, start


def other_surface(rt, name="aquilo", index=2, turret=True, platform=None):
    s = rt.world.new_surface(name, index)
    rt.game.surfaces[name] = s
    if turret:
        g = gun(rt, 9100 + index, 40, 10, ammo=0)
        g.surface = s
    if platform:
        p = rt.lua.eval("function(s) return {index = %d, name = '%s', surface = s, valid = true,"
                        " space_location = {name = 'nauvis'}} end" % (platform["index"],
                                                                      platform["name"]))(s)
        rt.world.force.platforms = rt.lua.table_from([p])
    return s


def test_defences_low_on_a_second_surface_names_it(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)                      # nauvis
    other_surface(rt)
    ev = checks(rt, 4)
    assert sorted(e["surface"] for e in ev) == ["aquilo", "nauvis"]
    by = {e["surface"]: e for e in ev}
    assert by["aquilo"]["count"] == 1 and by["nauvis"]["count"] == 1


def test_every_event_of_nauvis_carries_its_surface(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    ev = checks(rt, 3)
    assert [e["surface"] for e in ev] == ["nauvis"]


def test_debounce_is_per_surface(rt):
    start(rt)
    s = other_surface(rt)
    ev = checks(rt, 4)
    assert [e["surface"] for e in ev] == ["aquilo"]    # once
    assert checks(rt, 3) == []                         # still empty: said once, on that surface
    g = gun(rt, 9200, 60, 10, ammo=0)
    g.surface = s
    settle(rt, 2400)
    assert [e["surface"] for e in events(rt, "defences_low")] in (["aquilo"], [])


def test_nauvis_is_still_watched_with_the_character_on_another_surface(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    s = other_surface(rt, turret=False, platform={"index": 1, "name": "Alpha"})
    rt.character.surface = s
    ev = checks(rt, 4)
    assert [e["surface"] for e in ev] == ["nauvis"]


def test_one_other_surface_is_checked_per_tick(rt):
    start(rt)
    for name, i in (("a", 2), ("b", 3), ("c", 4)):
        other_surface(rt, name, i)
    settle(rt, 301)                                   # the list of surfaces is read every 300 ticks
    cursors = []
    for _ in range(7):
        rt.game.tick += 1
        rt.m.fire("on_tick")
        cursors.append(rt.lua.eval("storage.watch.cursor"))
    assert cursors[-6:] in ([1, 2, 3, 1, 2, 3], [2, 3, 1, 2, 3, 1], [3, 1, 2, 3, 1, 2])


def surfaces(rt, **args):
    return rt.invoke("ap_surfaces", args)


def test_surfaces_lists_both_with_the_character_marked(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    other_surface(rt, platform={"index": 3, "name": "Alpha"})
    r = surfaces(rt, platforms=True)
    rows = {x["surface"]: x for x in r["surfaces"]}
    assert set(rows) == {"nauvis", "aquilo"} and r["count"] == 2
    assert rows["nauvis"]["character"] is True and "character" not in rows["aquilo"]
    assert rows["nauvis"]["buildings"] >= 1 and rows["aquilo"]["buildings"] == 1
    assert rows["aquilo"]["platform"]["index"] == 3 and rows["aquilo"]["platform"]["name"] == "Alpha"
    assert rows["aquilo"]["platform"]["location"] == "nauvis"
    assert rows["nauvis"]["labs"] == {"count": 0, "working": 0}
    assert "networks" in rows["aquilo"]["power"]


def test_a_remote_read_takes_a_surface_by_name_platform_name_or_index(rt):
    start(rt)
    other_surface(rt, platform={"index": 3, "name": "Alpha"})
    for ref in ("aquilo", "Alpha", 3):
        r = rt.invoke("ap_production", {"items": ["iron-plate"], "surface": ref})
        assert r["surface"] == "aquilo", ref
    assert rt.world.stats_surfaces[len(rt.world.stats_surfaces)] == "item:aquilo"
    r = rt.invoke("ap_production", {"items": ["iron-plate"]})
    assert r["surface"] == "nauvis"                   # the default stays the character's


def test_a_surface_without_buildings_of_yours_is_refused(rt):
    start(rt)
    other_surface(rt, "empty", 5, turret=False)
    for tool, args in (("ap_production", {"items": ["iron-plate"], "surface": "empty"}),
                       ("ap_power", {"surface": "nowhere"})):
        r = rt.invoke(tool, args)
        assert r["ok"] is False and r["error"] == "bad_args" and "no surface" in r["detail"], r


def test_area_status_and_power_read_the_other_surface(rt):
    start(rt)
    g = other_surface(rt)
    rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 100, "y2": 100, "surface": "aquilo"})
    r = rt.invoke("ap_power", {"surface": "aquilo"})
    assert r["networks_total"] == 0


def test_scan_of_another_surface_needs_a_centre(rt):
    start(rt)
    other_surface(rt)
    r = rt.invoke("ap_scan", {"radius": 20, "surface": "aquilo"})
    assert "needs x and y" in str(r)
    r = rt.invoke("ap_scan", {"radius": 20, "surface": "aquilo", "x": 40, "y": 10})
    assert "needs x and y" not in str(r)


def test_machines_down_on_a_second_surface_names_it_and_debounces_per_surface(rt):
    from test_machines import down, machine
    start(rt)
    s = other_surface(rt, turret=False)
    for i in range(3):
        machine(rt, 9301 + i, "stone-furnace", "furnace", 40 + 2 * i, 10).surface = s
    for i in range(3):
        machine(rt, 9401 + i, "stone-furnace", "furnace", 40 + 2 * i, 10)       # nauvis
    ev = down(rt, 4)
    assert sorted(e["surface"] for e in ev) == ["aquilo", "nauvis"]
    assert all(e["count"] == 3 for e in ev)


def platform_surfaces(rt, n, first_index=10):
    plats = []
    for i in range(n):
        s = rt.world.new_surface(f"platform-{i}", first_index + i)
        rt.game.surfaces[f"platform-{i}"] = s
        plats.append(rt.lua.eval(
            "function(s) return {index = %d, name = 'P%d', surface = s, valid = true,"
            " state = 0} end" % (i + 1, i))(s))
    rt.world.force.platforms = rt.lua.table_from(plats)


def test_surfaces_groups_the_platforms_unless_asked(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    platform_surfaces(rt, 3)
    r = surfaces(rt)
    assert [x["surface"] for x in r["surfaces"]] == ["nauvis"] and r["count"] == 4
    assert r["platforms"]["count"] == 3 and sum(r["platforms"]["states"].values()) == 3
    r = surfaces(rt, platforms=True)
    assert len(r["surfaces"]) == 4 and "platforms" not in r
    r = surfaces(rt, names=True)
    assert r["names"] == ["nauvis", "platform-0", "platform-1", "platform-2"]
    assert surfaces(rt, names=1)["ok"] is False and surfaces(rt, start=0)["ok"] is False


def test_surfaces_pages_above_twenty(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    platform_surfaces(rt, 24)
    r = surfaces(rt, platforms=True)
    assert len(r["surfaces"]) == 20 and r["next_start"] == 21 and r["count"] == 25
    r = surfaces(rt, platforms=True, start=21)
    assert len(r["surfaces"]) == 5 and "next_start" not in r


def test_lookup_caps_many_surfaces_in_error_message(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    platform_surfaces(rt, 25)
    r = rt.invoke("ap_power", {"surface": "missing-surface"})
    assert r["ok"] is False and r["error"] == "bad_args"
    assert "26 total" in r["detail"]
    assert len(r["detail"]) < 600


def test_power_summary_ignores_single_pole_unpowered_island_when_grid_exists(rt):
    start(rt)
    rt.lua.execute("""
    function add_pole(unit, net, max_c, max_p, sat)
      local e = world.add_entity{ name = "small-electric-pole", type = "electric-pole",
                                  x = unit, y = 0, unit_number = unit }
      e.electric_network_id = net
      e.electric_network = { parent_network = { flow_last_tick = {
        maximum_consumption = max_c, maximum_production = max_p, consumption_satisfaction = sat } } }
      return e
    end
    add_pole(9501, 1, 1000, 2000, 1.0)
    add_pole(9502, 1, 1000, 2000, 1.0)
    add_pole(9503, 2, 100, 0, 0.0)
    """)
    r = surfaces(rt)
    p = r["surfaces"][0]["power"]
    assert p["networks"] == 2 and p["worst_satisfaction"] == 1.0

