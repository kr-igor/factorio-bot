"""ap_map (scripts/map.lua): the map view over the charted area. Ore patches grouped from the
charted chunks' resource tiles, enemy bases, the force's own buildings, the charted extent; paged
nearest first; a per-chunk cache in mod storage, refreshed when the game charts the chunk again.
Uncharted chunks show nothing (the fake force charts every chunk except world.uncharted)."""
import json

import pytest

from conftest import RT


def force(rt, name):
    return rt.lua.table_from({"name": name})


def ore(rt, x, y, name="iron-ore", amount=1000):
    return rt.add_entity(name=name, type="resource", x=x + 0.5, y=y + 0.5, amount=amount,
                         half=0.1, force=force(rt, "neutral"))


def block(rt, x1, y1, w, h, **kw):
    """w x h ore tiles from tile (x1, y1)."""
    for x in range(x1, x1 + w):
        for y in range(y1, y1 + h):
            ore(rt, x, y, **kw)


def chunks(rt, x1, y1, x2, y2):
    """Generated chunks cx1..cx2 x cy1..cy2."""
    lst = [{"x": cx, "y": cy} for cx in range(x1, x2 + 1) for cy in range(y1, y2 + 1)]
    rt.world.chunks = rt.lua.table_from([rt.lua.table_from(c) for c in lst])


def hide(rt, *cs):
    for cx, cy in cs:
        rt.world.uncharted[f"{cx},{cy}"] = True


@pytest.fixture
def m():
    rt = RT()
    rt.world.surface.index = 1
    rt.lua.execute('prototypes.entity["copper-ore"] = {name = "copper-ore", type = "resource"}')
    chunks(rt, -4, -4, 4, 4)
    return rt


def view(rt, **args):
    r = rt.invoke("ap_map", args)
    assert r["ok"] is True, r
    return r


def test_patches_grouped_nearest_first_with_totals(m):
    block(m, 10, 10, 6, 5)                          # 30 iron tiles, near
    block(m, 60, -40, 4, 4)                         # 16 iron tiles, farther: its own patch
    block(m, -50, 20, 3, 3, name="copper-ore", amount=500)
    block(m, 30, 0, 4, 4)                           # crosses into chunk (1, 0): one patch
    r = view(m, types=["resources"])
    res = r["resources"]
    assert res["total"] == 4 and res["page"] == 1 and res["pages"] == 1
    names = [(p["name"], p["tiles"]) for p in res["patches"]]
    assert names == [("iron-ore", 30), ("iron-ore", 16), ("copper-ore", 9),
                     ("iron-ore", 16)]
    near = res["patches"][0]
    assert near["amount"] == 30000
    assert near["bbox"] == {"left_top": {"x": 10, "y": 10}, "right_bottom": {"x": 16, "y": 15}}
    assert near["centre"] == {"x": 13, "y": 12.5}
    assert near["distance"] == 18.0  # (0, 0) to the centre
    assert res["patches"][1]["bbox"] == {"left_top": {"x": 30, "y": 0},
                                         "right_bottom": {"x": 34, "y": 4}}
    assert res["by_name"] == {"iron-ore": {"patches": 3, "tiles": 62, "amount": 62000},
                              "copper-ore": {"patches": 1, "tiles": 9, "amount": 4500}}
    assert "enemies" not in r and "buildings" not in r
    assert r["charted"]["chunks"] == 81
    assert r["charted"]["chunk_bbox"] == {"left_top": {"x": -4, "y": -4},
                                          "right_bottom": {"x": 4, "y": 4}}
    assert r["charted"]["tile_bbox"] == {"left_top": {"x": -128, "y": -128},
                                         "right_bottom": {"x": 160, "y": 160}}


def test_tiles_a_few_apart_are_two_patches_and_a_ragged_patch_is_one(m):
    block(m, 0, 40, 3, 3)
    block(m, 12, 40, 3, 3)                          # 9 tiles of gap: another patch
    for i in range(10):                             # a diagonal string of tiles: one patch
        ore(m, -60 + i, -60 + i)
    r = view(m, types=["resources"])
    assert sorted(p["tiles"] for p in r["resources"]["patches"]) == [9, 9, 10]


def test_uncharted_chunks_show_nothing(m):
    block(m, 10, 10, 2, 2)                          # chunk (0, 0)
    block(m, 40, 40, 2, 2, name="copper-ore")       # chunk (1, 1): uncharted
    m.add_entity(name="biter-spawner", type="unit-spawner", x=100, y=-50,
                 force=force(m, "enemy"))           # chunk (3, -2): uncharted
    hide(m, (1, 1), (3, -2))
    r = view(m)
    assert [p["name"] for p in r["resources"]["patches"]] == ["iron-ore"]
    assert r["enemies"]["total"] == 0 and r["enemies"]["spawners"] == 0
    assert r["charted"]["chunks"] == 79
    text = json.dumps(r)
    assert "copper" not in text and "spawner\"" not in text
    # charted, they show
    del m.world.uncharted["1,1"]
    del m.world.uncharted["3,-2"]
    r = view(m)
    assert {p["name"] for p in r["resources"]["patches"]} == {"iron-ore", "copper-ore"}
    assert r["enemies"]["spawners"] == 1


def test_enemy_bases_counted_and_grouped(m):
    enemy = force(m, "enemy")
    for x, y in ((100, 100), (106, 102), (103, 108)):
        m.add_entity(name="biter-spawner", type="unit-spawner", x=x, y=y, force=enemy)
    m.add_entity(name="small-worm-turret", type="turret", x=110, y=104, force=enemy)
    m.add_entity(name="medium-worm-turret", type="turret", x=-120, y=-120, force=enemy)
    m.add_entity(name="gun-turret", type="turret", x=20, y=20, unit_number=77)   # ours
    r = view(m, types=["enemies"])
    e = r["enemies"]
    assert (e["total"], e["spawners"], e["worms"]) == (2, 3, 2)
    near, far = e["bases"]
    assert (near["spawners"], near["worms"]) == (3, 1)
    assert near["centre"] == {"x": 104.8, "y": 103.5}
    assert near["bbox"] == {"left_top": {"x": 100, "y": 100}, "right_bottom": {"x": 110, "y": 108}}
    assert (far["spawners"], far["worms"]) == (0, 1)
    assert near["distance"] < far["distance"]


def test_own_buildings_summary(m):
    for i in range(3):
        m.add_entity(name="stone-furnace", type="furnace", x=5 + 2 * i, y=-5, unit_number=60 + i)
    m.add_entity(name="wooden-chest", type="container", x=-20, y=30, unit_number=70)
    hide(m, (-1, 0))                                 # own buildings show in uncharted land too
    b = view(m, types=["buildings"])["buildings"]
    assert b["count"] == 4 and b["types"] == {"furnace": 3, "container": 1}
    assert b["types_total"] == 2
    assert b["bbox"] == {"left_top": {"x": -20, "y": -5}, "right_bottom": {"x": 9, "y": 30}}


def test_paging_nearest_first(m):
    for i in range(25):                              # 25 single-tile patches 8 tiles apart
        ore(m, -100 + (i % 5) * 8, -100 + (i // 5) * 8)
    p1 = view(m, types=["resources"])["resources"]
    p2 = view(m, types=["resources"], page=2)["resources"]
    assert (p1["total"], p1["pages"], len(p1["patches"])) == (25, 2, 20)
    assert (p2["page"], len(p2["patches"])) == (2, 5)
    d = [p["distance"] for p in p1["patches"] + p2["patches"]]
    assert d == sorted(d)
    p3 = view(m, types=["resources"], page=3)["resources"]
    assert p3["patches"] == {} or p3["patches"] == []


def test_area_and_radius_cover_only_their_chunks(m):
    block(m, 10, 10, 2, 2)                          # chunk (0, 0)
    block(m, 100, 100, 2, 2, name="copper-ore")     # chunk (3, 3)
    hide(m, (5, 5))                                  # not generated: outside the fake's chunks
    r = view(m, x1=0, y1=0, x2=64, y2=64)
    assert [p["name"] for p in r["resources"]["patches"]] == ["iron-ore"]
    assert r["charted"]["covered"] == 4 and r["uncharted_chunks"] == 0
    assert r["area"] == {"x1": 0, "y1": 0, "x2": 64, "y2": 64}
    r = view(m, radius=20, x=104, y=104)
    assert [p["name"] for p in r["resources"]["patches"]] == ["copper-ore"]
    assert r["centre"] == {"x": 104, "y": 104} and r["radius"] == 20
    r = view(m, radius=30)                           # around the character at (0, 0)
    assert [p["name"] for p in r["resources"]["patches"]] == ["iron-ore"]
    r = view(m, x1=150, y1=150, x2=200, y2=200)     # chunks 4..6: only (4, 4) generated
    assert r["uncharted_chunks"] == 1 and r["charted"]["covered"] == 1


def test_resource_filter(m):
    block(m, 10, 10, 2, 2)
    block(m, -40, 10, 2, 2, name="copper-ore")
    r = view(m, types=["resources"], resource="copper-ore")
    assert [p["name"] for p in r["resources"]["patches"]] == ["copper-ore"]
    assert r["resources"]["resource"] == "copper-ore"


def test_cache_reads_a_chunk_once_and_again_when_charted_after_refresh(m):
    block(m, 10, 10, 2, 2)
    assert view(m)["chunks_read"] == 81
    assert view(m)["chunks_read"] == 0
    block(m, 14, 10, 1, 2)                           # more ore: not on the map until re-charted
    assert view(m)["resources"]["patches"][0]["tiles"] == 4
    m.m.fire("on_chunk_charted", surface_index=1, position={"x": 0, "y": 0},
             force=force(m, "player"))
    r = view(m)                                      # charted again, but the entry is fresh
    assert r["chunks_read"] == 0 and r["resources"]["patches"][0]["tiles"] == 4
    m.game.tick += 3600
    r = view(m)
    assert r["chunks_read"] == 1 and r["resources"]["patches"][0]["tiles"] == 6
    m.game.tick += 7200                              # not charted again: kept as it was
    assert view(m)["chunks_read"] == 0


def test_test_interface_marks_forget_cached_chunks():
    rt = RT(devtools=True)
    rt.world.surface.index = 1
    chunks(rt, -1, -1, 1, 1)
    block(rt, 10, 10, 2, 2)
    assert view(rt)["chunks_read"] == 9
    block(rt, 12, 10, 1, 2)
    chart = rt.m.fake.interfaces["claude-autopilot-test"].chart
    chart(rt.world.surface, 0, 0, 0, 0, False)
    r = view(rt)
    assert r["chunks_read"] == 1 and r["resources"]["patches"][0]["tiles"] == 6
    chart(rt.world.surface, None, None, None, None, True)
    assert view(rt)["chunks_read"] == 9


@pytest.mark.parametrize("args", [
    {"x1": 0, "y1": 0, "x2": 10},
    {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "radius": 5},
    {"radius": 0}, {"radius": 5000}, {"x": 3, "y": 3}, {"radius": 10, "x": 1},
    {"types": []}, {"types": ["ores"]}, {"page": 0}, {"page": 1.5},
    {"resource": "stone-furnace"}, {"resource": "nope"},
])
def test_bad_args(m, args):
    r = m.invoke("ap_map", args)
    assert r["ok"] is False and r["error"] == "bad_args", r


def test_map_changes_nothing_in_the_world(m):
    block(m, 10, 10, 3, 3)
    before = [(e.name, e.position.x, e.position.y, e.amount) for e in m.world.entities.values()]
    view(m)
    after = [(e.name, e.position.x, e.position.y, e.amount) for e in m.world.entities.values()]
    assert before == after and len(m.world.creates) == 0
    tick, paused = m.game.tick, m.game.tick_paused
    view(m)
    assert (m.game.tick, m.game.tick_paused) == (tick, paused)  # no game time
