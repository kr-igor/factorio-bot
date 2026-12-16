"""belt_clear (the F key along a belt) and belt_line's measured lane flow, state and remote
reading against the real game (2.1.25), server-only. Scenes by autopilot-devtools (dev_scene
full_chest: a belt backed up into a full chest; contamination_line: plates flowing to gear
assemblers)."""
from test_ingame_actions import act, teleport, wait_end
from test_ingame_contamination import h  # noqa: F401  (the h fixture: a run, scenes cleared)
from test_ingame_observe_scale import ok, wait_ticks
from test_ingame_place import inventory, stock


def test_belt_clear_picks_the_plates_off_a_backed_up_belt(h):
    sc = ok(h, "dev_scene", {"kind": "full_chest"})
    wait_ticks(h, "w1", 60 * 10)
    first = sc["first_belt"]
    teleport(h, first["position"]["x"] + 3, first["position"]["y"] + 2.5)
    stock(h)
    act(h, "bc1", "belt_clear", {"unit_number": first["unit_number"], "item": "coal"})
    s = wait_end(h, "bc1")
    assert s["status"] == "finished" and s["report"]["belts_cleared"] == 0, s
    act(h, "bc2", "belt_clear", {"unit_number": first["unit_number"]})
    s = wait_end(h, "bc2")
    print("belt_clear:", s)
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["belts_cleared"] == 8 and r["out_of_reach_belts"] == 0, r
    got = r["removed"]["iron-plate"]
    assert 50 <= got <= 80, r
    assert inventory(h) == {"iron-plate": got}
    assert 8 * 7 <= r["ticks"] <= 8 * 7 + 10, r   # one belt a tile walked: 7 ticks


def test_belt_clear_out_of_reach_names_the_nearest_belt(h):
    sc = ok(h, "dev_scene", {"kind": "full_chest"})
    wait_ticks(h, "w1", 60 * 5)
    first = sc["first_belt"]
    teleport(h, first["position"]["x"], first["position"]["y"] + 25)
    stock(h)
    act(h, "bc", "belt_clear", {"unit_number": first["unit_number"]})
    s = wait_end(h, "bc")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach"), s
    assert s["report"]["out_of_reach_belts"] >= 1 and "next_belt" in s["report"], s
    assert inventory(h) == {}


def lanes(r):
    return {lane: (r["lanes"][lane].get("flow_per_s"), r["lanes"][lane].get("state"))
            for lane in ("left", "right")}


def test_belt_line_measures_a_saturated_and_a_backed_up_belt(h):
    through = ok(h, "dev_scene", {"kind": "belt_through"})
    full = ok(h, "dev_scene", {"kind": "full_chest"})
    wait_ticks(h, "w1", 600)
    a, b = through["first_belt"], full["first_belt"]
    teleport(h, a["position"]["x"] + 3, a["position"]["y"] + 3)
    first = ok(h, "ap_belt_line", {"unit_number": a["unit_number"]})
    assert first["flow"]["measuring"] is True and "flow_per_s" not in first["lanes"]["left"]
    teleport(h, b["position"]["x"] + 3, b["position"]["y"] + 3)
    ok(h, "ap_belt_line", {"unit_number": b["unit_number"]})
    wait_ticks(h, "w2", 360)
    r = ok(h, "ap_belt_line", {"unit_number": b["unit_number"]})
    print("full_chest:", lanes(r), r["flow"])
    assert lanes(r) == {"left": (0, "backed_up"), "right": (0, "backed_up")}, r["lanes"]
    teleport(h, a["position"]["x"] + 3, a["position"]["y"] + 3)
    r = ok(h, "ap_belt_line", {"unit_number": a["unit_number"]})
    print("belt_through:", lanes(r), r["flow"])
    for lane in ("left", "right"):
        L = r["lanes"][lane]
        assert L["state"] == "saturated" and 7.0 <= L["flow_per_s"] <= 8.0, L
        assert L["capacity_per_s"] == 7.5 and L["flow_items"] == {"iron-plate": L["flow_per_s"]}
    assert r["flow"]["measured_s"] >= 5


def test_belt_line_reads_a_far_belt_only_under_a_working_radar(h):
    plain = ok(h, "dev_scene", {"kind": "belt_through"})
    wait_ticks(h, "w1", 60)
    p = plain["first_belt"]
    teleport(h, p["position"]["x"], p["position"]["y"] - 100)
    far = h.rcon("ap_belt_line", {"x": p["position"]["x"], "y": p["position"]["y"]})
    assert far["ok"] is False and "radars watch" in far["detail"], far
    watched = ok(h, "dev_scene", {"kind": "belt_through", "radar": True})
    wait_ticks(h, "w2", 120)
    w = watched["first_belt"]
    teleport(h, w["position"]["x"], w["position"]["y"] - 100)
    r = ok(h, "ap_belt_line", {"x": w["position"]["x"], "y": w["position"]["y"]})
    print("remote:", r["line"], r.get("remote"))
    assert r["remote"] == "radar" and r["line"]["belts"] == 10


def test_belt_line_names_the_coal_side_load_onto_the_iron_line_as_a_junction_risk(h):
    sc = ok(h, "dev_scene", {"kind": "contamination_line", "coal": True})
    wait_ticks(h, "w1", 60 * 15)
    j = sc["join"]
    teleport(h, j["position"]["x"], j["position"]["y"] + 6)
    r = ok(h, "ap_belt_line", {"unit_number": j["unit_number"]})
    print("junction_risks:", r.get("junction_risks"))
    risks = [x for x in r.get("junction_risks", []) if x["kind"] == "side_load"]
    assert len(risks) == 1, r.get("junction_risks")
    x = risks[0]
    assert x["at"] == j["position"] and x["from"] == sc["entry"]["position"]
    assert x["joins_lane"] == "right" and x["unwanted"] == ["coal"], x
    assert x["mixes_with"] == ["iron-plate"], x


def test_belt_clear_snaps_to_the_only_belt_beside_the_point(h):
    sc = ok(h, "dev_scene", {"kind": "full_chest"})
    wait_ticks(h, "w1", 60 * 5)
    first = sc["first_belt"]
    fx, fy = first["position"]["x"], first["position"]["y"]
    teleport(h, fx + 3, fy + 2.5)
    stock(h)
    # 1.4 tiles below the third belt (the belts run east): the only belt that near
    act(h, "bc", "belt_clear", {"x": fx + 2, "y": fy + 1.4})
    s = wait_end(h, "bc")
    print("snapped:", s)
    assert s["status"] == "finished", s
    assert s["report"]["snapped_from"] == {"x": fx + 2, "y": fy + 1.4}, s
    assert s["report"]["belt"]["position"] == {"x": fx + 2, "y": fy}, s
    assert s["report"]["belts_cleared"] >= 1 and inventory(h).get("iron-plate", 0) > 0
    # a point as near to three belts: refused, the nearest three named
    r = h.rcon("ap_act", {"command_id": "bc2", "kind": "belt_clear",
                          "args": {"x": fx + 2, "y": fy + 1.0}})
    print("ambiguous:", r)
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert "nearest: transport-belt" in r["detail"] and "facing east" in r["detail"], r


def test_belt_line_beside_no_belt_names_the_nearest(h):
    sc = ok(h, "dev_scene", {"kind": "full_chest"})
    first = sc["first_belt"]
    fx, fy = first["position"]["x"], first["position"]["y"]
    teleport(h, fx + 3, fy + 2.5)
    r = h.rcon("ap_belt_line", {"x": fx + 2, "y": fy + 5})
    print("belt_line:", r)
    assert r["ok"] is False and "no belt there" in r["detail"], r
    assert f"transport-belt {first['unit_number'] + 2}" in r["detail"] or \
        "nearest: transport-belt" in r["detail"], r
    beside = ok(h, "ap_belt_line", {"x": fx + 2, "y": fy + 1.4})
    assert beside["snapped_from"] == {"x": fx + 2, "y": fy + 1.4}, beside


def test_entity_reads_a_far_building_only_under_a_working_radar(h):
    plain = ok(h, "dev_scene", {"kind": "belt_through"})
    wait_ticks(h, "w1", 60)
    p = plain["first_belt"]
    teleport(h, p["position"]["x"], p["position"]["y"] - 100)
    far = h.rcon("ap_entity", {"unit_number": p["unit_number"]})
    print("far:", far)
    assert far["ok"] is False and "radars watch" in far["detail"], far
    assert f"is at ({p['position']['x']:g}, {p['position']['y']:g})" in far["detail"], far
    watched = ok(h, "dev_scene", {"kind": "belt_through", "radar": True})
    wait_ticks(h, "w2", 120)
    w = watched["first_belt"]
    teleport(h, w["position"]["x"], w["position"]["y"] - 100)
    r = ok(h, "ap_entity", {"unit_number": w["unit_number"]})
    print("remote entity:", r)
    assert r["remote"] == "radar" and r["name"] == "transport-belt"
