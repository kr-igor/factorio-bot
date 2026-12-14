"""Claude sees only what its map shows (honesty.lua, "what the map shows"): every observation that
reveals world content other than the force's own buildings keeps only what stands in chunks the
run's force has charted, and counts the rest only as uncharted chunks. The fake force charts every
chunk except world.uncharted["cx,cy"]."""
import json

import pytest

from conftest import RT


def neutral(rt):
    return rt.lua.table_from({"name": "neutral"})


def enemy(rt):
    return rt.lua.table_from({"name": "enemy"})


def hide(rt, *chunks):
    for cx, cy in chunks:
        rt.world.uncharted[f"{cx},{cy}"] = True


def tree(rt, x, y, name="tree-01"):
    return rt.add_entity(name=name, type="tree", x=x, y=y, half=0.4, force=neutral(rt))


def ore(rt, x, y, amount=100):
    return rt.add_entity(name="iron-ore", type="resource", x=x, y=y, amount=amount, half=0.5,
                         force=neutral(rt))


# ------------------------------------------------------------------ scan

def test_scan_hides_uncharted_content_but_shows_own_buildings_and_counts_chunks(rt):
    tree(rt, 5, 5)                                  # chunk (0, 0): charted
    ore(rt, 6.5, 6.5)
    tree(rt, 40, 5, name="tree-02")                 # chunk (1, 0): uncharted
    ore(rt, 40.5, 40.5)                             # chunk (1, 1): uncharted
    rt.add_entity(name="big-rock", type="simple-entity", x=45, y=8, force=neutral(rt))
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=50, y=50, unit_number=900,
                  force=enemy(rt))                  # chunk (1, 1)
    rt.add_entity(name="wooden-chest", type="container", x=50, y=10, unit_number=9)  # own
    hide(rt, (1, 0), (1, 1), (-3, -3))              # (-3, -3) does not touch the circle
    s = rt.invoke("ap_scan", {"radius": 64})
    assert s["ok"] is True
    assert s["trees"] == {"count": 1, "nearest": [
        {"name": "tree-01", "position": {"x": 5, "y": 5}, "distance": 7.1}]}
    assert s["rocks"]["count"] == 0 and not s["rocks"]["nearest"]
    assert [p["nearest"]["position"] for p in s["resources"]] == [{"x": 6.5, "y": 6.5}]
    assert [(e["name"], e["position"]) for e in s["entities"]] == [
        ("wooden-chest", {"x": 50, "y": 10})]
    assert s["entity_counts"] == {"container": 1}
    assert s["uncharted_chunks"] == 2
    # nothing about the hidden content anywhere in the reply
    text = json.dumps(s)
    for hidden in ("tree-02", "big-rock", "biter-spawner", "40.5"):
        assert hidden not in text


def test_scan_all_charted_has_no_uncharted_key(rt):
    tree(rt, 5, 5)
    s = rt.invoke("ap_scan", {"radius": 20})
    assert "uncharted_chunks" not in s and s["trees"]["count"] == 1


def test_scan_counts_uncharted_chunks_even_when_they_are_empty(rt):
    hide(rt, (0, 0), (-1, -1))
    s = rt.invoke("ap_scan", {"radius": 10})
    assert s["uncharted_chunks"] == 2 and not s["entities"]


# ------------------------------------------------------------------ tiles

def test_tiles_keep_only_charted_chunks_and_list_where_the_map_is_black(rt):
    w = rt.world
    w.tiles["2,2"] = "water"                        # chunk (0, 0): charted
    w.tiles["40,40"] = "water"                      # chunk (1, 1): uncharted
    w.tiles["41,40"] = "out-of-map"
    ore(rt, 5.5, 5.5)
    ore(rt, 45.5, 45.5)
    tree(rt, 10.5, 40.5)                            # chunk (0, 1): charted
    tree(rt, 50.5, 50.5, name="tree-03")
    rt.add_entity(name="cliff", type="cliff", x=48, y=48, force=neutral(rt))
    rt.add_entity(name="burner-inserter", type="inserter", x=36.5, y=36.5, unit_number=81,
                  force=neutral(rt))
    rt.add_entity(name="stone-furnace", type="furnace", x=55, y=55, unit_number=80)  # own
    hide(rt, (1, 1))
    r = rt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    assert r["ok"] is True
    assert r["water"] == {"water": [[2, 2, 1, 1]]}
    assert r["resources"] == {"iron-ore": [[5, 5, 1, 1, 100]]}
    assert r["obstacles"] == {"tree-01": [[10, 40]]}
    assert not r["cliffs"]
    assert r["entities"] == [{"name": "stone-furnace", "type": "furnace", "x": 55, "y": 55}]
    assert r["uncharted_chunks"] == 1 and r["uncharted"] == [[1, 1]]
    text = json.dumps(r)
    for hidden in ("tree-03", "out-of-map", "burner-inserter", "45"):
        assert hidden not in text


def test_tiles_count_the_chunks_an_unaligned_area_touches(rt):
    # x 30..70, y -10..10 touches chunks x 0..2, y -1..0: six; hide three of them
    hide(rt, (0, -1), (2, -1), (2, 0), (5, 5))
    r = rt.invoke("ap_tiles", {"x1": 30, "y1": -10, "x2": 70, "y2": 10})
    assert r["uncharted_chunks"] == 3
    assert sorted(map(tuple, r["uncharted"])) == [(0, -1), (2, -1), (2, 0)]


def test_tiles_all_charted(rt):
    r = rt.invoke("ap_tiles", {"x1": 0, "y1": 0, "x2": 8, "y2": 8})
    assert r["uncharted_chunks"] == 0 and r["uncharted"] in ([], {})


# ------------------------------------------------------------------ pollution

def test_pollution_counts_charted_chunks_only_and_hides_uncharted_spawners(rt):
    w = rt.world
    for cx, cy, p in [(0, 0, 50.0), (1, 0, 20.0), (3, 0, 2.5), (-1, -1, 0), (2, 2, 7.0),
                      (40, 0, 99.0), (41, 0, 1.0)]:
        w.chunks[len(w.chunks) + 1] = rt.lua.table_from({"x": cx, "y": cy})
        w.pollution[f"{cx},{cy}"] = p
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=110, y=10, unit_number=900,
                  force=enemy(rt))  # chunk (3, 0): uncharted, polluted
    rt.add_entity(name="spitter-spawner", type="unit-spawner", x=-20, y=-20, unit_number=901,
                  force=enemy(rt))  # chunk (-1, -1): charted, clean
    hide(rt, (3, 0), (2, 2), (41, 0))   # (41, 0) is beyond the radius
    r = rt.invoke("ap_pollution", {"radius": 512})
    assert r["ok"] is True
    assert r["chunks"] == 3 and r["uncharted_chunks"] == 2
    assert r["polluted_chunks"] == 2 and r["polluted_sum"] == 70
    assert r["total"] == 169      # every charted chunk of the surface: 50 + 20 + 0 + 99
    assert r["farthest"]["position"] == {"x": 48, "y": 16}
    assert r["spawners"]["count"] == 1 and r["spawners"]["polluted"] == 0
    assert r["spawners"]["nearest"]["name"] == "spitter-spawner"
    assert "nearest_polluted" not in r["spawners"]
    assert "biter-spawner" not in json.dumps(r)


def test_pollution_at_spawner_event_waits_until_the_spawner_is_charted(rt):
    rt.add_entity(name="biter-spawner", type="unit-spawner", x=100, y=10, unit_number=900,
                  force=enemy(rt))
    rt.world.pollution["3,0"] = 4.0
    hide(rt, (3, 0))
    rt.game.tick = 6000
    for _ in range(1200):
        rt.game.tick += 1
        rt.m.fire("on_tick")
    ev = rt.invoke("ap_poll", {"game_events": True}).get("game_events") or []
    assert not [e for e in ev if e["event"] == "pollution_at_spawner"]
    rt.world.uncharted["3,0"] = None
    for _ in range(600):
        rt.game.tick += 1
        rt.m.fire("on_tick")
    ev = rt.invoke("ap_poll", {"game_events": True}).get("game_events") or []
    got = [e for e in ev if e["event"] == "pollution_at_spawner"]
    assert len(got) == 1 and got[0]["unit_number"] == 900


# ------------------------------------------------------------------ entity

def test_entity_in_an_uncharted_chunk_answers_as_if_nothing_were_there(rt):
    tree(rt, 40, 5, name="tree-02")                 # chunk (1, 0): uncharted
    rt.add_entity(name="small-worm-turret", type="turret", x=45, y=6, unit_number=777,
                  force=enemy(rt))
    rt.add_entity(name="wooden-chest", type="container", x=50, y=10, unit_number=9)  # own
    hide(rt, (1, 0))
    hidden = rt.invoke("ap_entity", {"x": 40, "y": 5, "name": "tree-02"})
    absent = rt.invoke("ap_entity", {"x": 41, "y": 9, "name": "tree-02"})
    assert hidden["error"] == absent["error"] == "bad_args"
    assert hidden["detail"].replace("40", "X").replace("5)", "Y)") == \
        absent["detail"].replace("41", "X").replace("9)", "Y)")
    by_unit = rt.invoke("ap_entity", {"unit_number": 777})
    no_unit = rt.invoke("ap_entity", {"unit_number": 778})
    assert by_unit["error"] == "bad_args"
    assert by_unit["detail"].replace("777", "N") == no_unit["detail"].replace("778", "N")
    own = rt.invoke("ap_entity", {"unit_number": 9})
    assert own["ok"] is True and own["name"] == "wooden-chest"
    rt.world.uncharted["1,0"] = None
    assert rt.invoke("ap_entity", {"unit_number": 777})["name"] == "small-worm-turret"


# ------------------------------------------------------------------ the force's own buildings

def test_area_status_power_finished_read_own_buildings_in_uncharted_chunks(rt):
    rt.add_entity(name="stone-furnace", type="furnace", x=40, y=5, unit_number=80)
    hide(rt, (1, 0))
    r = rt.invoke("ap_area_status", {"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    assert r["ok"] is True and "stone-furnace" in r["machines"]


# ------------------------------------------------------------------ honesty helpers

def honesty(rt):
    return rt.lua.globals().require("scripts.honesty")


def test_charted_area_counts_and_lists(rt):
    h = honesty(rt)
    hide(rt, (0, 0), (1, 1))
    area = rt.lua.table_from({"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    r = h.charted_area(rt.world.force, rt.world.surface, area)
    assert r.uncharted == 2
    got = sorted((r.charted[i].x, r.charted[i].y) for i in range(1, len(r.charted) + 1))
    assert got == [(0, 1), (1, 0)]


def test_visible_own_force_anywhere_others_only_charted(rt):
    h = honesty(rt)
    hide(rt, (1, 0))
    own = rt.add_entity(name="wooden-chest", type="container", x=40, y=5, unit_number=9)
    t = tree(rt, 41, 5)
    t2 = tree(rt, 5, 5)
    f, s = rt.world.force, rt.world.surface
    assert h.visible(f, s, own) is True
    assert h.visible(f, s, t) is False and h.visible(f, s, t2) is True
    assert h.visible(f, s, rt.lua.table_from({"x": 40, "y": 5})) is False
    assert h.visible(f, s, rt.lua.table_from({"x": -1, "y": -1})) is True


def test_sight_caches_one_lookup_per_chunk(rt):
    for i in range(50):
        tree(rt, 1 + i * 0.5, 1)
    rt.world.chart_calls = 0
    rt.invoke("ap_scan", {"radius": 10})
    # 4 chunks touch a 10-tile circle at the origin: one lookup each, not one per tree
    assert rt.world.chart_calls <= 4


def test_test_chart_marks_count_only_with_devtools():
    dev = RT(devtools=True)
    # the dedicated server charts nothing: every chunk uncharted
    dev.lua.execute('rawset(world.force, "is_chunk_charted", function() return false end)')
    tree(dev, 5, 5)
    assert "uncharted_chunks" in dev.invoke("ap_scan", {"radius": 10})
    iface = dev.m.fake.interfaces["claude-autopilot-test"]
    assert iface.chart(dev.world.surface, -1, -1, 0, 0).marked == 4
    s = dev.invoke("ap_scan", {"radius": 10})
    assert "uncharted_chunks" not in s and s["trees"]["count"] == 1
    assert iface.chart(dev.world.surface, None, None, None, None, True).marked == 0
    assert dev.invoke("ap_scan", {"radius": 10})["trees"]["count"] == 0

    plain = RT()
    plain.lua.execute('rawset(world.force, "is_chunk_charted", function() return false end)')
    tree(plain, 5, 5)
    honesty(plain).test_chart_mark(plain.world.surface, -1, -1, 0, 0)  # storage set by hand
    assert plain.invoke("ap_scan", {"radius": 10})["trees"]["count"] == 0


def test_scan_centres_on_x_y_on_the_characters_own_surface(rt):
    tree(rt, 5, 5)
    tree(rt, 300, 5, name="tree-02")
    near = rt.invoke("ap_scan", {"radius": 10})
    assert [t["name"] for t in near["trees"]["nearest"]] == ["tree-01"]
    far = rt.invoke("ap_scan", {"radius": 10, "x": 300, "y": 5})
    assert [t["name"] for t in far["trees"]["nearest"]] == ["tree-02"]
    bad = rt.invoke("ap_scan", {"radius": 10, "x": 300})
    assert bad["ok"] is False and "x and y go together" in json.dumps(bad)
