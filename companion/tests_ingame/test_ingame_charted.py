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
