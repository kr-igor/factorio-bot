"""belt_contaminated and walk_to's goal_uncharted against the real game (2.1.25), server-only.
Scenes by autopilot-devtools (dev_scene contamination_line); time passes with the run's own
`wait` (a pass reads the force's inserters every 1800 ticks, an alert needs two passes)."""
import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import observe, ok, take_events, wait_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    start_run(harness)
    take_events(harness)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")


def box(sc):
    a = sc["area"]
    return {k: a[k] for k in ("x1", "y1", "x2", "y2")}


def contaminated(h):
    return [e for e in take_events(h) if e["event"] == "belt_contaminated"]


def test_a_coal_belt_side_loading_an_iron_line_raises_the_alert(h):
    sc = ok(h, "dev_scene", {"kind": "contamination_line", "coal": True})
    wait_ticks(h, "w1", 60 * 70)
    ev = contaminated(h)
    print("belt_contaminated:", ev)
    coal = [e for e in ev if e["item"] == "coal"]
    assert len(coal) == 1, ev
    e = coal[0]
    assert e["enters_at"] == sc["entry"]["position"]
    assert e["line_at"] == sc["join"]["position"]
    assert e["via"] == "transport-belt side-load from the south"
    assert e["consumers_on_line"] == ["iron-plate"] and "entry_unknown" not in e
    r = observe(h, "ap_area_status", box(sc))
    assert [c["item"] for c in r["contaminated"]] == ["coal"]
    # persists: not raised again before the reminder
    wait_ticks(h, "w2", 3600)
    assert contaminated(h) == []


def test_a_clean_line_raises_nothing(h):
    sc = ok(h, "dev_scene", {"kind": "contamination_line"})
    wait_ticks(h, "w1", 60 * 70)
    assert contaminated(h) == []
    assert "contaminated" not in observe(h, "ap_area_status", box(sc))


def test_the_cost_of_the_scan_per_tick(h):
    ok(h, "dev_scene", {"kind": "contamination_line", "coal": True})
    ok(h, "ap_perf", {"reset": True})
    wait_ticks(h, "w1", 60 * 70)
    r = ok(h, "ap_perf", {})
    print("perf:", {k: v for k, v in r.items() if "contamination" in str(k)}, r.get("ticks"))
    assert "tick_contamination" in str(r)


def test_walk_to_an_ungenerated_goal_is_goal_uncharted(h):
    teleport(h, 0, 0)
    act(h, "g1", "walk_to", {"x": 20000, "y": 20000, "why": "far, never generated"})
    s = wait_end(h, "g1")
    print("walk:", s)
    assert s["status"] == "blocked" and s["reason"] == "goal_uncharted"
    assert "ungenerated" in s["report"]["detail"]
    near = s["report"]["nearest_charted"]
    assert near is not None and 0 <= near["x"] < 20000


def test_walk_to_a_normal_goal_still_works(h):
    o = ok(h, "dev_find", {"what": "open", "length": 30})
    teleport(h, o["start"]["x"], o["start"]["y"])
    act(h, "n1", "walk_to", {**o["goal"], "why": "normal walk"})
    s = wait_end(h, "n1")
    assert s["status"] == "finished", s


def water_walk(h):
    w = h.rcon("dev_find", {"what": "water"})
    assert w["ok"] is True, w
    teleport(h, w["shore"]["x"], w["shore"]["y"])
    return w


def test_a_free_start_with_no_path_is_not_retried(h):
    o = ok(h, "dev_find", {"what": "open", "length": 8})
    w = h.rcon("dev_find", {"what": "water"})
    assert w["ok"] is True, w
    teleport(h, o["start"]["x"], o["start"]["y"])
    act(h, "n1", "walk_to", w["water"])
    s = wait_end(h, "n1")
    assert s["status"] == "blocked" and s["reason"] == "no_path", s
    print("free walk:", s["events"])
    assert [e for e in s["events"] if e["event"] == "start_blocked"] == []


def test_a_start_overlapping_a_building_retries_from_a_free_spot(h):
    teleport(h, 0, 0)
    w = water_walk(h)
    # a wall tile whose edge the character's box overlaps (a wall's box is 0.58 wide, the character's 0.4): the pathfinder
    # refuses the start; a free spot lies within 2 tiles
    wall = {"x": int(w["shore"]["x"]) + 1.5, "y": int(w["shore"]["y"]) + 0.5}
    placed = h.rcon("dev_place", {"name": "stone-wall", "positions": [wall]})["unit_numbers"]
    try:
        h.rcon("dev_teleport", {"x": wall["x"] - 0.4, "y": wall["y"], "raw": True})
        act(h, "c1", "walk_to", w["water"])
        s = wait_end(h, "c1")
        print("collide walk:", s["status"], s.get("reason"), s["events"])
        assert [e for e in s["events"] if e["event"] == "start_blocked"], s
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})
