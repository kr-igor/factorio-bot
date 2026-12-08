"""ap_scan's compressed shape and honesty.can_place against the real game (test server, seed
424242: see ingame/seeds.md). The test character is moved with dev_teleport and given items with
dev_give (test tooling only)."""
import json
import math

import pytest

from test_ingame_actions import end_any_run, poll, same_spot, start_run, teleport

IRON = (20.5, 19.5)  # the iron patch's nearest tile to spawn (ingame/seeds.md)


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_give", {"items": {}, "clear": True})


def scan(h, **args):
    s = h.rcon("ap_scan", args)
    assert s["ok"] is True, s
    return s


def size_of(reply):
    return len(json.dumps(reply, separators=(",", ":")))


def test_scan_near_an_ore_patch_shows_trees_beyond_it(h):
    """The plumbing checklist's finding: next to an ore patch the old scan listed 200 ore tiles
    (16.5 KB) and no tree. Now the patch is one entry and the trees beyond it are listed."""
    teleport(h, *IRON)
    start_run(h)
    s = scan(h, radius=64)
    iron = [p for p in s["resources"] if p["name"] == "iron-ore"]
    print("scan r=64 near iron:", size_of(s), "bytes;",
          [(p["name"], p["tiles"], p["nearest"]["distance"]) for p in s["resources"]],
          "trees", s["trees"]["count"], "rocks", s["rocks"]["count"],
          "entity_counts", s["entity_counts"], "truncated", s.get("truncated"))
    assert size_of(s) <= 8192
    assert iron and iron[0]["tiles"] > 100 and iron[0]["nearest"]["distance"] < 2
    assert iron[0]["amount"] > 0
    bb = iron[0]["bbox"]
    assert bb["left_top"]["x"] < bb["right_bottom"]["x"] and bb["left_top"]["y"] < bb["right_bottom"]["y"]
    # the nearest tree (the game's own search) is the scan's first tree, beyond the patch's edge
    tree = h.rcon("dev_find", {"what": "trees", "n": 1, "radius": 64})["trees"][0]
    assert s["trees"]["count"] > 0, s["trees"]
    first = s["trees"]["nearest"][0]
    assert same_spot(first["position"], tree["position"]), (first, tree)
    assert first["distance"] > iron[0]["nearest"]["distance"]
    assert s["rocks"]["count"] >= 1  # a rock at (20.4, 25.9), next to the patch
    # no ore tile is listed one by one
    assert all(e["type"] != "resource" for e in s["entities"])


def test_scan_types_filter(h):
    teleport(h, *IRON)
    start_run(h)
    s = scan(h, radius=64, types=["tree"])
    assert s["types"] == ["tree"] and s["trees"]["count"] > 0
    assert "resources" not in s and "rocks" not in s
    assert s["entities"] in ([], {})
    s = scan(h, radius=20, types=["resource"])
    assert any(p["name"] == "iron-ore" for p in s["resources"]) and "trees" not in s
    bad = h.rcon("ap_scan", {"radius": 10, "types": ["no-such-type"]})
    assert bad["ok"] is False and bad["error"] == "bad_args"
    p = poll(h)
    assert p["paused"] is True


# ------------------------------------------------------------------ honesty.can_place

def can_place(h, name, x, y, **kw):
    r = h.rcon("dev_can_place", {"name": name, "x": x, "y": y, **kw})
    assert r["ok"] is True, r
    return r


def char_pos(h):
    return h.rcon("dev_state", {})["position"]


def test_can_place_order_and_reach_agree_with_the_game(h):
    o = h.rcon("dev_find", {"what": "open", "length": 16})
    teleport(h, o["start"]["x"], o["start"]["y"])
    c = char_pos(h)
    y = c["y"] - 0.5
    h.rcon("dev_give", {"items": {}, "clear": True})
    r = can_place(h, "stone-furnace", c["x"] + 4.3, y)
    assert r["result"] == "no_item", r
    # no item AND out of reach: no_item first (the decision's order)
    assert can_place(h, "stone-furnace", c["x"] + 14, y)["result"] == "no_item"
    h.rcon("dev_give", {"items": {"stone-furnace": 1}})
    r = can_place(h, "stone-furnace", c["x"] + 4.3, y + 0.3)
    assert r["result"] == "ok", r
    # a 2x2 furnace snaps to the nearest tile corner
    assert r["position"] == {"x": math.floor(c["x"] + 4.3 + 0.5),
                             "y": math.floor(y + 0.3 + 0.5)}, r
    # the reach edge: honesty and the game's character.can_place_entity agree on open ground
    seen = set()
    for dx in (9.6, 9.9, 10.2, 10.5, 10.8, 11.1, 11.4, 11.7, 12.0):
        r = can_place(h, "stone-furnace", c["x"] + dx, y)
        print("furnace dx", dx, r)
        seen.add(r["result"])
        assert (r["result"] == "ok") == r["character_can_place"], (dx, r)
        assert r["result"] in ("ok", "out_of_reach"), r
    assert seen == {"ok", "out_of_reach"}


def test_can_place_on_water_and_drill_off_ore(h):
    w = h.rcon("dev_find", {"what": "water"})
    teleport(h, w["shore"]["x"], w["shore"]["y"])
    h.rcon("dev_give", {"items": {"stone-furnace": 1, "burner-mining-drill": 1}, "clear": True})
    r = can_place(h, "stone-furnace", w["water"]["x"], w["water"]["y"])
    print("furnace on water", w, r)
    assert r["result"] == "cannot_place" and r["character_can_place"] is False, r
    # a burner drill off ore: the manual check refuses it (the default check type would not)
    o = h.rcon("dev_find", {"what": "open", "length": 16})
    teleport(h, o["start"]["x"], o["start"]["y"])
    c = char_pos(h)
    r = can_place(h, "burner-mining-drill", c["x"] + 4, c["y"] - 0.5)
    print("drill off ore", r)
    assert r["result"] == "cannot_place" and r["character_can_place"] is False, r
    # ... and on the iron patch it is accepted
    teleport(h, *IRON)
    c = char_pos(h)
    r = can_place(h, "burner-mining-drill", c["x"] + 3, c["y"] + 3)
    print("drill on ore", r)
    assert r["result"] == "ok" and r["character_can_place"] is True, r
