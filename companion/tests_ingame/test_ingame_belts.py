"""belt_line, the lane-aware belt_contaminated alert and the `do` batch against the real game
(2.1.25), server-only. Scenes by autopilot-devtools (dev_scene furnace_feed, belt_lanes,
contamination_line)."""
import asyncio

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_build_plan import companion
from test_ingame_contamination import box, contaminated, h  # noqa: F401  (the h fixture)
from test_ingame_observe_scale import ok, take_events, wait_ticks
from test_ingame_place import at, stock

REMIND_TICKS = 36000   # 10 game minutes


def near(h, sc):
    a = sc["area"]
    teleport(h, a["x1"] + 8, a["y1"] + 13)


def test_ore_and_coal_on_separate_lanes_feeding_furnaces_is_not_flagged(h):
    sc = ok(h, "dev_scene", {"kind": "furnace_feed"})
    wait_ticks(h, "w1", 60 * 140)
    ev = contaminated(h)
    print("belt_contaminated:", ev)
    assert ev == []
    near(h, sc)
    r = ok(h, "ap_belt_line", {"unit_number": sc["join"]["unit_number"]})
    print("belt_line:", r["lanes"])
    # coal rides the right lane (side-loaded from the south), ore the left (from the north)
    assert "coal" in r["lanes"]["right"]["items"] and "coal" not in r["lanes"]["left"]["items"]
    assert "iron-ore" in r["lanes"]["left"]["items"] and "iron-ore" not in r["lanes"]["right"]["items"]


def test_belt_line_reports_the_lanes_of_an_inserter_drop_and_a_side_load(h):
    sc = ok(h, "dev_scene", {"kind": "belt_lanes"})
    wait_ticks(h, "w1", 60 * 20)
    near(h, sc)
    r = ok(h, "ap_belt_line", {"unit_number": sc["join"]["unit_number"]})
    print("belt_line:", {k: v for k, v in r.items() if k != "note"})
    assert r["line"]["belts"] == 15 and r["line"]["tiers"] == {"transport-belt": 15}
    assert r["line"]["start"] == sc["start"]["position"] and r["line"]["end"] == sc["last"]["position"]
    ins = [e for e in r["entries"] if e["kind"] == "inserter"]
    assert [(e["unit_number"], e["lane"]) for e in ins] == [(sc["dropper"]["unit_number"], "right")]
    assert ins[0]["from"]["name"] == "infinity-chest"
    side = [e for e in r["entries"] if e["kind"] == "side_load"]
    assert len(side) == 2, side
    assert [e for e in side if e["at"] == sc["join"]["position"]][0]["lane"] == "left"
    taker = [e for e in r["exits"] if e["kind"] == "inserter"]
    assert [e["unit_number"] for e in taker] == [sc["taker"]["unit_number"]]
    end = [e for e in r["exits"] if e["kind"] == "end"]
    assert len(end) == 1 and end[0]["what"] == "open ground"
    # coal reaches only the left lane (side-load from the north), iron plates the right
    assert "coal" in r["lanes"]["left"]["items"] and "coal" not in r["lanes"]["right"]["items"]
    assert "iron-plate" in r["lanes"]["right"]["items"]
    assert "iron-plate" not in r["lanes"]["left"]["items"]
    sides = {(e["lane"], e["from"]["y"] < e["at"]["y"]) for e in r["entries"]
             if e["kind"] == "side_load"}
    assert sides == {("left", True), ("right", False)}, sides
    # the coal belts are a line of their own that ends in a side-load into the iron line
    c = ok(h, "ap_belt_line", {"unit_number": sc["first"]["unit_number"]})
    assert c["line"]["belts"] == 8
    assert [(e["kind"], e["lane"]) for e in c["exits"] if e["kind"] == "side_load_into"] == [
        ("side_load_into", "left")]
    # an inserter's unit_number reads the belt it drops on
    via = ok(h, "ap_belt_line", {"unit_number": sc["dropper"]["unit_number"]})
    assert via["line"]["belts"] == 15 and "drop belt" in via["started_from"], via
    # not a belt, nor an inserter on one
    far = h.rcon("ap_belt_line", {"unit_number": sc["taker"]["unit_number"] + 100000})
    assert far["ok"] is False and far["error"] == "bad_args", far


def test_a_wrong_item_is_flagged_once_and_not_again_within_ten_minutes(h):
    sc = ok(h, "dev_scene", {"kind": "contamination_line", "coal": True})
    old = ok(h, "dev_speed", {"speed": 4})["before"]
    try:
        wait_ticks(h, "w1", 60 * 70)
        first = [e for e in contaminated(h) if e["item"] == "coal"]
        assert len(first) == 1, first
        assert first[0]["lane"] in ("left", "right", "both")
        t0 = first[0]["tick"]
        wait_ticks(h, "w2", 20000)
        wait_ticks(h, "w3", REMIND_TICKS - 20000 - (60 * 70 + 1800))
        assert [e for e in contaminated(h) if e["item"] == "coal"] == [], "raised again early"
        wait_ticks(h, "w4", 6000)
        again = [e for e in contaminated(h) if e["item"] == "coal"]
        assert len(again) == 1 and again[0]["tick"] - t0 >= REMIND_TICKS, again
    finally:
        ok(h, "dev_speed", {"speed": old})
    assert sc


def test_do_a_batch_of_walk_place_insert_set_filters_and_one_that_stops(h, tmp_path):
    r = h.rcon("dev_find", {"what": "clear_area", "w": 12, "h": 8})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"] + 1, r["left_top"]["y"] + 1
    teleport(h, x0 - 12, y0)
    stock(h, wooden_chest=2, fast_inserter=1, iron_plate=20)
    end_any_run(h)
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)
    built = []

    async def main():
        await client.connect()
        setup = await game.setup(lineage_id="ingamedo0123456789abcdef")
        run = Run.create(settings.runs_dir, "ingame-do", "test", setup, {})
        server = build_server(game, run, settings)
        res = await server.dispatch("do", {"why": "set up a chest and a fast inserter", "steps": [
            {"tool": "walk_to", "args": {"x": x0 + 1.5, "y": y0 + 2.5}},
            {"tool": "place", "args": {"item": "wooden-chest", "x": x0 + 3.5, "y": y0 + 0.5}},
            {"tool": "insert", "args": {"unit_number": {"unit_number_of": 2},
                                        "item": "iron-plate", "count": 5}},
            {"tool": "place", "args": {"item": "fast-inserter", "x": x0 + 4.5, "y": y0 + 0.5,
                                       "direction": "east"}},
            {"tool": "set_filters", "args": {"unit_number": {"unit_number_of": 4},
                                             "items": ["iron-plate"]}}]})
        print("do:", res)
        assert res["status"] == "finished" and res["done"] == 5 and res["of"] == 5, res
        assert [s["tool"] for s in res["steps"]] == ["walk_to", "place", "insert", "place",
                                                     "set_filters"]
        chest, fi = res["steps"][1]["unit_number"], res["steps"][3]["unit_number"]
        built.extend([chest, fi])
        ent = await server.dispatch("entity", {"unit_number": fi})
        assert "iron-plate" in str(ent.get("settings")), ent
        around = await asyncio.to_thread(at, h, x0 + 3.5, y0 + 0.5)
        assert any(e["name"] == "wooden-chest" and e["unit_number"] == chest for e in around)
        entries = [e for e in run.timeline_entries()
                   if e["kind"] == "tool_call" and e.get("batch") == res["batch"]]
        assert [e["step"] for e in entries] == [1, 2, 3, 4, 5]

        # a step that fails stops the batch there; later steps never run (out of reach no
        # longer fails: the step walks into reach)
        stopped = await server.dispatch("do", {"why": "one not held", "steps": [
            {"tool": "place", "args": {"item": "rocket-silo", "x": x0 + 40.5, "y": y0 + 0.5}},
            {"tool": "insert", "args": {"unit_number": chest, "item": "iron-plate", "count": 1}}]})
        print("do stopped:", stopped)
        assert stopped["status"] == "blocked" and stopped["reason"] == "no_item", stopped
        assert stopped["done"] == 0 and stopped["stopped_at"] == 1 and len(stopped["steps"]) == 1
        assert stopped["failed"]["step"] == 1 and stopped["failed"]["tool"] == "place"
        await client.close()

    try:
        asyncio.run(main())
    finally:
        end_any_run(h)
        if built:
            h.rcon("dev_remove", {"unit_numbers": built})
