"""map (ap_map) against the real game (2.1.25, seed 424242, 300% starting area), server-only.

The map view lists ore patches, enemy bases and the force's buildings over the charted chunks
only. The test server charts nothing by itself, so dev_chart sets what Claude's map shows: the
tests clear it, chart what they need, and put the session's charting back afterwards. Known on
this seed (ingame/seeds.md): the spawn iron patch (731 tiles, ~395k) and the next iron patch
far east, centred at about (298, -62)."""
import json
import time

import pytest

from conftest import CHART_RADIUS, FOLLOW_CHUNKS
from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import ok

FAR_IRON = {"x": 298, "y": -62}
CHUNK = 32


@pytest.fixture
def h(harness):
    end_any_run(harness)
    teleport(harness, 0, 0)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_chart", {"clear": True})
    ok(harness, "dev_chart", {"radius": CHART_RADIUS, "follow": FOLLOW_CHUNKS})


def only_chart(h, *boxes):
    """Claude's map shows exactly these tile boxes (whole chunks), nothing else."""
    ok(h, "dev_chart", {"clear": True})
    for b in boxes:
        ok(h, "dev_chart", b, timeout_s=120)


def inside(bbox, box):
    lt, rb = bbox["left_top"], bbox["right_bottom"]
    return (lt["x"] >= box["x1"] and lt["y"] >= box["y1"] and rb["x"] <= box["x2"] and
            rb["y"] <= box["y2"])


def chunk_box(box):
    """The whole chunks a tile box touches, as a tile box."""
    return {"x1": box["x1"] // CHUNK * CHUNK, "y1": box["y1"] // CHUNK * CHUNK,
            "x2": -(-box["x2"] // CHUNK) * CHUNK, "y2": -(-box["y2"] // CHUNK) * CHUNK}


def contains(bbox, p):
    lt, rb = bbox["left_top"], bbox["right_bottom"]
    return lt["x"] <= p["x"] <= rb["x"] and lt["y"] <= p["y"] <= rb["y"]


SPAWN_BOX = {"x1": -200, "y1": -200, "x2": 200, "y2": 200}
FAR_BOX = {"x1": 256, "y1": -96, "x2": 352, "y2": -32}


def test_map_lists_the_spawn_patches_and_nothing_beyond_the_charted_land(h):
    only_chart(h, SPAWN_BOX)
    start_run(h)
    m = ok(h, "ap_map", {"types": ["resources"]})
    print("spawn map:", json.dumps(m)[:1500])
    charted = chunk_box(SPAWN_BOX)
    assert m["charted"]["tile_bbox"] == {"left_top": {"x": charted["x1"], "y": charted["y1"]},
                                         "right_bottom": {"x": charted["x2"],
                                                          "y": charted["y2"]}}
    patches = m["resources"]["patches"]
    assert patches and all(inside(p["bbox"], charted) for p in patches)
    iron = [p for p in patches if p["name"] == "iron-ore"]
    assert iron[0]["tiles"] == 731 and 380000 < iron[0]["amount"] < 400000, iron
    # the far iron patch is beyond what the map shows
    assert not any(contains(p["bbox"], FAR_IRON) for p in patches)
    assert "enemies" not in m and "buildings" not in m
    # the game's own count over the spawn patch's box agrees (other ores may share the box)
    b = iron[0]["bbox"]
    n = ok(h, "dev_tile_count", {"x1": b["left_top"]["x"], "y1": b["left_top"]["y"],
                                 "x2": b["right_bottom"]["x"], "y2": b["right_bottom"]["y"]})
    assert n["resources"] >= 731


def test_map_lists_the_far_iron_patch_once_charted_and_only_its_charted_part(h):
    only_chart(h, SPAWN_BOX, FAR_BOX)
    start_run(h)
    m = ok(h, "ap_map", {"types": ["resources"], "resource": "iron-ore"})
    far = [p for p in m["resources"]["patches"] if contains(p["bbox"], FAR_IRON)]
    print("far iron:", far, m["resources"]["by_name"])
    assert len(far) == 1
    p = far[0]
    assert inside(p["bbox"], FAR_BOX)  # FAR_BOX is whole chunks
    # (1090 tiles, ~4.9M on a fresh map; observation scenes east of spawn clear their slots)
    assert abs(p["centre"]["x"] - FAR_IRON["x"]) < 20 and abs(p["centre"]["y"] - FAR_IRON["y"]) < 20
    assert p["tiles"] > 300 and p["amount"] > 1000000
    assert 280 < p["distance"] < 330          # from the character at spawn
    assert {q["name"] for q in m["resources"]["patches"]} == {"iron-ore"}
    # a circle around it gives the same patch
    c = ok(h, "ap_map", {"types": ["resources"], "radius": 48, **FAR_IRON})
    assert [q["tiles"] for q in c["resources"]["patches"] if q["name"] == "iron-ore"] == \
        [p["tiles"]]
    # only one chunk of it charted: only that chunk's part is counted
    cx, cy = FAR_IRON["x"] // CHUNK * CHUNK, FAR_IRON["y"] // CHUNK * CHUNK
    one = {"x1": cx, "y1": cy, "x2": cx + CHUNK, "y2": cy + CHUNK}
    only_chart(h, one)
    part = ok(h, "ap_map", {"types": ["resources"]})["resources"]["patches"]
    print("one chunk of it:", part)
    assert part and all(inside(q["bbox"], one) for q in part)
    assert sum(q["tiles"] for q in part if q["name"] == "iron-ore") < p["tiles"]


def test_uncharted_resources_and_enemies_are_invisible(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 0})   # the scene charts its slot
    pos = sp["spawner"]["position"]
    start_run(h)
    m = ok(h, "ap_map", {})
    near = [b for b in m["enemies"]["bases"] if contains(b["bbox"], pos)]
    assert m["enemies"]["spawners"] >= 1 and len(near) == 1, m["enemies"]
    assert near[0]["spawners"] == 1
    # nothing charted: no resources, no enemies, no extent; the spawner nowhere in the reply
    only_chart(h)
    r = ok(h, "ap_map", {})
    print("nothing charted:", r)
    assert r["charted"] == {"chunks": 0}
    assert r["resources"]["total"] == 0 and r["enemies"]["total"] == 0
    assert r["enemies"]["spawners"] == 0 and r["enemies"]["worms"] == 0
    text = json.dumps(r)
    assert str(pos["x"]) not in text and "iron-ore" not in text
    # an area over uncharted land: counted as uncharted chunks only
    a = ok(h, "ap_map", {"x1": -64, "y1": -64, "x2": 64, "y2": 64})
    assert a["uncharted_chunks"] == 16 and a["charted"]["covered"] == 0
    assert a["resources"]["total"] == 0
    # the spawner's slot charted again: it shows
    sx, sy = pos["x"] // CHUNK * CHUNK, pos["y"] // CHUNK * CHUNK
    ok(h, "dev_chart", {"x1": sx, "y1": sy, "x2": sx + CHUNK, "y2": sy + CHUNK})
    r = ok(h, "ap_map", {"types": ["enemies"]})
    assert r["enemies"]["spawners"] == 1 and r["charted"]["chunks"] == 1


def test_map_speed_on_1600_charted_chunks(h):
    """A 300%-starting-area map charted 640 tiles each way (1600 chunks, enemy bases at 450+):
    the first view reads every chunk, later ones read the cache. Wall time includes the RCON
    round trip (ap_poll's, measured beside it)."""
    t = time.monotonic()
    only_chart(h, {"radius": 620})
    print(f"charting 1600 chunks (generating them first): {time.monotonic() - t:.1f} s")
    start_run(h)

    def timed(cmd, args):
        t0 = time.monotonic()
        r = ok(h, cmd, args, timeout_s=60)
        return time.monotonic() - t0, r

    rtt = min(timed("ap_poll", {})[0] for _ in range(3))
    cold, m = timed("ap_map", {})
    warm = [timed("ap_map", {}) for _ in range(3)]
    print(f"ap_poll {rtt:.3f} s; ap_map cold {cold:.3f} s (chunks_read {m['chunks_read']}), "
          f"warm {[round(w[0], 3) for w in warm]} s; {len(json.dumps(m))} bytes; "
          f"{m['resources']['total']} patches, {m['enemies']['total']} enemy bases")
    assert m["charted"]["chunks"] == 1600 and m["chunks_read"] == 1600
    assert all(w[1]["chunks_read"] == 0 for w in warm)
    assert m["enemies"]["total"] >= 1 and m["resources"]["total"] > 20
    assert len(json.dumps(m)) < 12000
    assert cold - rtt < 2.0 and min(w[0] for w in warm) - rtt < 0.5
    p2 = ok(h, "ap_map", {"types": ["resources"], "page": 2})["resources"]
    assert p2["page"] == 2 and len(p2["patches"]) == p2["total"] - 20
