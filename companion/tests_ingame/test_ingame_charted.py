"""Claude sees only what its map shows, against the real game (2.1.25), server-only.

The test server (a dedicated server with no connected player) charts nothing by itself: the first
test measures it. The others clear dev_chart's marks so the character stands in uncharted land,
check that scan / tiles / entity / pollution hide what is there and count only the chunks, then
chart again and see it. The session's charting (conftest: ~200 tiles around spawn and around the
character) is put back after every test."""
import json

import pytest

from conftest import CHART_RADIUS, FOLLOW_CHUNKS
from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import ok


def recharts(h):
    ok(h, "dev_chart", {"radius": CHART_RADIUS, "follow": FOLLOW_CHUNKS})


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    recharts(harness)


def near_trees(h):
    """Stand ~8 tiles from the nearest tree around spawn; returns (character position, tree)."""
    teleport(h, 0, 0)
    f = ok(h, "dev_find", {"what": "trees", "n": 1, "radius": 150})["trees"][0]
    t = {"name": f["name"], **f["position"]}
    at = teleport(h, t["x"] - 8, t["y"])
    return at, t


def test_the_dedicated_server_charts_nothing_while_the_character_walks(h):
    """Measured: force.chart requests stay requested and the player-less character charts
    nothing as it walks (so dev_chart must chart for tests and e2e runs)."""
    ok(h, "dev_chart", {"clear": True})
    o = ok(h, "dev_find", {"what": "open", "length": 60})
    teleport(h, o["start"]["x"], o["start"]["y"])
    start_run(h)
    act(h, "w1", "walk_to", {**o["goal"], "why": "measure charting"})
    s = wait_end(h, "w1")
    assert s["status"] == "finished", s
    box = {"x1": o["start"]["x"] - 96, "y1": o["start"]["y"] - 96,
           "x2": o["goal"]["x"] + 96, "y2": o["goal"]["y"] + 96}
    c = ok(h, "dev_charted", box)
    print("charted along the walk:", c, s["report"])
    assert c["chunks"] > 0 and c["charted"] == 0
    whole = ok(h, "dev_charted", {})
    print("charted on the whole surface:", whole)
    assert whole["charted"] == 0


def test_scan_tiles_entity_hide_uncharted_land_and_count_its_chunks(h):
    at, t = near_trees(h)
    ok(h, "dev_chart", {"clear": True})
    start_run(h)
    s = ok(h, "ap_scan", {"radius": 32})
    print("uncharted scan:", json.dumps(s)[:400])
    assert s["trees"]["count"] == 0 and not s["resources"]
    assert s["uncharted_chunks"] >= 4  # a 32-tile circle touches at least 4 chunks
    area = {"x1": int(at["x"]) - 16, "y1": int(at["y"]) - 16,
            "x2": int(at["x"]) + 16, "y2": int(at["y"]) + 16}
    r = ok(h, "ap_tiles", area)
    assert r["obstacles_total"] == 0 and not r["water"] and not r["resources"]
    assert 1 <= r["uncharted_chunks"] == len(r["uncharted"]) <= 4
    e = h.rcon("ap_entity", {"x": t["x"], "y": t["y"], "name": t["name"]})
    assert e["ok"] is False and e["error"] == "bad_args", e
    # charted: the same calls see the tree
    ok(h, "dev_chart", {"x1": area["x1"] - 32, "y1": area["y1"] - 32, "x2": area["x2"] + 32,
                        "y2": area["y2"] + 32})
    s2 = ok(h, "ap_scan", {"radius": 16})
    assert s2["trees"]["count"] >= 1 and "uncharted_chunks" not in s2
    r2 = ok(h, "ap_tiles", area)
    assert r2["obstacles_total"] >= 1 and r2["uncharted_chunks"] == 0
    e2 = ok(h, "ap_entity", {"x": t["x"], "y": t["y"], "name": t["name"]})
    assert e2["name"] == t["name"]


def test_own_buildings_stay_visible_in_uncharted_land(h):
    sc = ok(h, "dev_scene", {"kind": "furnace"})
    ok(h, "dev_chart", {"clear": True})
    start_run(h)
    st = ok(h, "ap_area_status", sc["area"])
    assert "stone-furnace" in st["machines"], st
    a = sc["area"]
    r = ok(h, "ap_tiles", {"x1": a["x1"], "y1": a["y1"], "x2": a["x1"] + 32, "y2": a["y1"] + 32})
    assert "stone-furnace" in [e["name"] for e in r["entities"]] and r["uncharted_chunks"] >= 1


def test_pollution_hides_an_uncharted_spawner(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 80})   # the scene charts its slot
    start_run(h)
    seen = ok(h, "ap_pollution", {"radius": 1024})
    assert seen["spawners"]["count"] >= 1 and seen["polluted_chunks"] >= 1
    ok(h, "dev_chart", {"clear": True})
    r = ok(h, "ap_pollution", {"radius": 1024})
    print("pollution, nothing charted:", r)
    assert r["spawners"]["count"] == 0 and r["polluted_chunks"] == 0 and r["total"] == 0
    assert r["chunks"] == 0 and r["uncharted_chunks"] > 0
    assert sp["spawner"]["name"] not in json.dumps(r)


CHUNK = 32


def chunk_box(x, y, r):
    """The tile box of the (2r+1)^2 chunks around the chunk holding (x, y)."""
    cx, cy = int(x // CHUNK), int(y // CHUNK)
    return {"x1": (cx - r) * CHUNK, "y1": (cy - r) * CHUNK,
            "x2": (cx + r + 1) * CHUNK, "y2": (cy + r + 1) * CHUNK}


def test_session_chart_area_is_generated(h):
    """dev_chart's ~200 tiles around spawn: every chunk on Claude's map is generated land."""
    c = ok(h, "dev_charted", {"x1": -CHART_RADIUS, "y1": -CHART_RADIUS,
                              "x2": CHART_RADIUS, "y2": CHART_RADIUS})
    print("spawn area:", c)
    assert c["box_chunks"] == c["generated"] == c["on_map"]
    assert c["on_map_not_generated"] == 0


@pytest.mark.parametrize("direction", [(1, 0), (0, -1)], ids=["east", "north"])
def test_walks_far_from_spawn_through_generated_charted_land(h, direction):
    """The player-less test character has no map generated around it (a player's character
    does): past the land generated at map creation, walk_to was refused no_path. dev_chart's
    follow generates the land ahead of it and charts only generated chunks, so walking in ~60-tile
    steps to ~450 tiles from spawn finishes every step, through generated, charted chunks."""
    dx, dy = direction
    teleport(h, 0, 0)
    start_run(h)
    x, y = 0.0, 0.0
    steps = 0
    while abs(x) + abs(y) < 450:
        tx, ty = x + 60 * dx, y + 60 * dy
        cid = f"far{steps}"
        act(h, cid, "walk_to", {"x": tx, "y": ty, "why": "walk far from spawn"})
        s = wait_end(h, cid, 120)
        assert s["status"] == "finished", (steps, (tx, ty), s)
        at = s["report"]["position"]
        assert abs(at["x"] - tx) + abs(at["y"] - ty) < 4, (at, (tx, ty))
        x, y = at["x"], at["y"]
        steps += 1
        # the charted square around the character: generated, on the map
        c = ok(h, "dev_charted", chunk_box(x, y, FOLLOW_CHUNKS))
        assert c["box_chunks"] == c["generated"] == c["on_map"], (at, c)
        assert c["on_map_not_generated"] == 0
    print("walked", steps, "steps to", (x, y))
    # the whole corridor from spawn: generated and charted, nothing charted that is not generated
    lo_x, hi_x = min(0, x), max(0, x)
    lo_y, hi_y = min(0, y), max(0, y)
    w = FOLLOW_CHUNKS * CHUNK
    c = ok(h, "dev_charted", {"x1": lo_x - w, "y1": lo_y - w, "x2": hi_x + w, "y2": hi_y + w})
    print("corridor:", c)
    assert c["generated"] == c["box_chunks"] and c["on_map_not_generated"] == 0
    assert c["on_map"] == c["box_chunks"]
    # and the land beyond the charted square is being generated ahead of the walk
    ahead = ok(h, "dev_charted", chunk_box(x + dx * CHUNK * (FOLLOW_CHUNKS + 2),
                                            y + dy * CHUNK * (FOLLOW_CHUNKS + 2), 0))
    assert ahead["box_chunks"] == 1 and ahead["on_map"] == 0
    teleport(h, 0, 0)
