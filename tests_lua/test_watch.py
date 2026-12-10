"""watch.lua: resources_charted, enemies_charted, pollution_near_spawners as game events."""


def enemy(rt):
    return rt.lua.table_from({"name": "enemy"})


def tick_to(rt, t):
    while rt.game.tick < t:
        rt.game.tick += 1
        rt.m.fire("on_tick")


def events(rt, kind=None):
    r = rt.invoke("ap_poll", {"game_events": True})
    ev = r.get("game_events")
    ev = [] if ev in (None, {}) else ev
    return [e for e in ev if kind is None or e["event"] == kind]


def ore(rt, x, y, w, h, name="iron-ore", amount=100):
    for i in range(w):
        for j in range(h):
            rt.add_entity(name=name, type="resource", x=x + i, y=y + j, amount=amount,
                          unit_number=5000 + len(rt.world.entities), half=0.4)


def chart(rt, cx, cy):
    rt.m.fire("on_chunk_charted", surface_index=1, position={"x": cx, "y": cy},
              force=rt.character.force)


def settle(rt, ticks=400):
    tick_to(rt, rt.game.tick + ticks)


def start(rt):
    """The baseline (the map as it is at the start) is read silently."""
    rt.world.surface.index = 1
    rt.game.tick = 6000
    settle(rt, 10)


def test_resources_charted_once_per_patch(rt):
    start(rt)
    ore(rt, 100, 10, 3, 2, amount=50)                   # chunk (3, 0)
    ore(rt, 220, 10, 2, 2, name="copper-ore", amount=10)
    chart(rt, 3, 0)
    chart(rt, 6, 0)
    settle(rt)
    ev = events(rt)
    assert [e["event"] for e in ev] == ["resources_charted"]
    p = ev[0]["patches"]
    assert [(x["resource"], x["tiles"], x["amount"]) for x in p] == [
        ("iron-ore", 6, 300), ("copper-ore", 4, 40)]
    assert p[0]["position"] == {"x": 101, "y": 10.5} and p[0]["distance"] == 101.5
    chart(rt, 3, 0)                                      # charted again: nothing new
    settle(rt, 8000)
    chart(rt, 3, 0)
    settle(rt)
    assert events(rt) == []


def test_patch_over_several_chunks_is_one_event(rt):
    start(rt)
    ore(rt, 62, 10, 2, 1)
    ore(rt, 65, 10, 2, 1)                                # chunks (1, 0) and (2, 0)
    chart(rt, 1, 0)
    settle(rt, 130)
    chart(rt, 2, 0)
    settle(rt)
    ev = events(rt)
    assert len(ev) == 1 and ev[0]["patches"][0]["tiles"] == 4 and len(ev[0]["patches"]) == 1


def test_many_patches_are_summarised(rt):
    start(rt)
    for i in range(8):
        ore(rt, 100 + i * 100, 10, 1, 1, name="stone" if i % 2 else "coal")
        chart(rt, (100 + i * 100) // 32, 0)
    settle(rt, 600)
    ev = events(rt)
    assert len(ev) == 1 and len(ev[0]["patches"]) == 5
    assert ev[0]["more"] == 3 and sum(ev[0]["more_by_resource"].values()) == 3


def test_ore_already_charted_at_the_start_is_not_news(rt):
    rt.world.surface.index = 1
    rt.world.chunks[1] = rt.lua.table_from({"x": 3, "y": 0})
    ore(rt, 100, 10, 2, 2)
    rt.game.tick = 6000
    settle(rt, 600)
    assert events(rt) == []


def test_uncharted_ore_is_not_reported(rt):
    rt.world.surface.index = 1
    rt.world.chunks[1] = rt.lua.table_from({"x": 3, "y": 0})
    rt.world.uncharted["3,0"] = True
    ore(rt, 100, 10, 2, 2)
    rt.game.tick = 6000
    settle(rt, 600)
    assert events(rt) == []


def test_enemies_charted_with_distance_to_nearest_building(rt):
    start(rt)
    rt.add_entity(name="stone-furnace", type="furnace", x=10, y=0, unit_number=70, half=0.7)
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=100, y=10, unit_number=900,
                  force=enemy(rt))
    rt.add_entity(name="medium-worm-turret", type="turret", x=300, y=10, unit_number=901,
                  force=enemy(rt))
    chart(rt, 3, 0)
    chart(rt, 9, 0)
    settle(rt)
    ev = events(rt, "enemies_charted")
    assert len(ev) == 1
    e = ev[0]
    assert (e["count"], e["spawners"], e["worms"]) == (2, 1, 1)
    assert e["nearest"]["name"] == "biter-spawner"
    assert e["nearest"]["position"] == {"x": 100, "y": 10}
    assert e["nearest"]["distance_to_building"] == 90.6
    assert e["nearest"]["building"]["name"] == "stone-furnace"
    chart(rt, 3, 0)
    settle(rt, 8000)
    assert events(rt) == []


def test_pollution_near_spawners_fires_once_per_band(rt):
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=500, y=10, unit_number=900,
                  force=enemy(rt))
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=530, y=10, unit_number=901,
                  force=enemy(rt))
    rt.world.chunks[1] = rt.lua.table_from({"x": 15, "y": 0})
    rt.world.chunks[2] = rt.lua.table_from({"x": 16, "y": 0})
    start(rt)
    settle(rt, 1300)
    assert events(rt, "pollution_near_spawners") == []
    # spawner 900 is in chunk (15, 0), 901 in (16, 0)
    rt.world.pollution["12,0"] = 3.0                       # 3 chunks away from 900
    settle(rt, 700)
    ev = events(rt, "pollution_near_spawners")
    assert len(ev) == 1
    assert ev[0]["distance_chunks"] == 3 and ev[0]["touching"] == 0
    assert ev[0]["nearest"]["position"] == {"x": 500, "y": 10}
    settle(rt, 1300)                                       # same band: silent
    assert events(rt, "pollution_near_spawners") == []
    rt.world.pollution["14,0"] = 1.0                       # 1 chunk away
    settle(rt, 700)
    assert [e["distance_chunks"] for e in events(rt, "pollution_near_spawners")] == [1]
    rt.world.pollution["15,0"] = 1.0                       # reached 900
    settle(rt, 700)
    assert [(e["distance_chunks"], e["touching"])
            for e in events(rt, "pollution_near_spawners")] == [(0, 1)]
    rt.world.pollution["16,0"] = 1.0                       # and 901
    settle(rt, 700)
    assert [(e["distance_chunks"], e["touching"])
            for e in events(rt, "pollution_near_spawners")] == [(0, 2)]
    settle(rt, 1300)
    assert events(rt, "pollution_near_spawners") == []


def test_pollution_near_ignores_uncharted_and_dead_spawners(rt):
    s = rt.add_entity(name="biter-spawner", type="unit-spawner", x=500, y=10, unit_number=900,
                      force=enemy(rt))
    rt.world.chunks[1] = rt.lua.table_from({"x": 15, "y": 0})
    rt.world.uncharted["15,0"] = True
    start(rt)
    rt.world.pollution["15,0"] = 5.0
    settle(rt, 1300)
    assert events(rt) == []
    rt.world.uncharted["15,0"] = None
    chart(rt, 15, 0)
    settle(rt, 1300)
    ev = events(rt, "pollution_near_spawners")
    assert len(ev) == 1 and ev[0]["distance_chunks"] == 0
    rt.world.pollution["15,0"] = 0
    settle(rt, 700)
    s.valid = False
    rt.m.fire("on_entity_died", entity=s)
    rt.world.pollution["15,0"] = 5.0
    settle(rt, 1300)
    assert events(rt) == []


def test_new_enemy_base_in_charted_land_joins_the_pollution_watch(rt):
    start(rt)
    s = rt.add_entity(name="biter-spawner", type="unit-spawner", x=500, y=10, unit_number=900,
                      force=enemy(rt))
    rt.m.fire("on_biter_base_built", entity=s)
    rt.world.pollution["15,0"] = 5.0
    settle(rt, 1300)
    ev = events(rt, "pollution_near_spawners")
    assert len(ev) == 1 and ev[0]["nearest"]["unit_number"] == 900
