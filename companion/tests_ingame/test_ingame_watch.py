"""Proactive map alerts against the real game (2.1.25), server-only: resources_charted,
enemies_charted and pollution_near_spawners arrive in game_events (watch.lua).

The test server charts nothing by itself: dev_chart marks chunks charted (and, while a run runs,
tells watch.lua they were charted just now, as on_chunk_charted would). The baseline (the map at
the run's start) is read silently, so each test clears the map, starts the run, lets the baseline
finish, and then charts what it wants to be news."""
import pytest

from conftest import CHART_RADIUS, FOLLOW_CHUNKS
from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_map import CHUNK, FAR_IRON, only_chart
from test_ingame_observe_scale import ok, take_events, wait_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    yield harness
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_chart", {"clear": True})
    ok(harness, "dev_chart", {"radius": CHART_RADIUS, "follow": FOLLOW_CHUNKS})


def box_of(x, y, around=1):
    cx, cy = x // CHUNK * CHUNK, y // CHUNK * CHUNK
    return {"x1": cx - around * CHUNK, "y1": cy - around * CHUNK,
            "x2": cx + (around + 1) * CHUNK, "y2": cy + (around + 1) * CHUNK}


def run_on_empty_map(h):
    only_chart(h)
    start_run(h)
    wait_ticks(h, "base", 300)      # the baseline reads nothing: nothing is charted
    take_events(h)


def test_resources_charted_when_the_ore_is_charted(h):
    run_on_empty_map(h)
    ok(h, "dev_chart", box_of(FAR_IRON["x"], FAR_IRON["y"]), timeout_s=120)
    wait_ticks(h, "w1", 400)
    ev = [e for e in take_events(h) if e["event"] == "resources_charted"]
    print("resources_charted:", ev)
    assert len(ev) == 1
    iron = [p for p in ev[0]["patches"] if p["resource"] == "iron-ore"]
    assert iron and iron[0]["tiles"] > 0 and iron[0]["amount"] > 0 and iron[0]["distance"] > 100
    assert abs(iron[0]["position"]["x"] - FAR_IRON["x"]) < 100
    # the same chunks again: the same patch is not news again
    ok(h, "dev_chart", box_of(FAR_IRON["x"], FAR_IRON["y"]), timeout_s=120)
    wait_ticks(h, "w2", 400)
    assert [e for e in take_events(h) if e["event"] == "resources_charted"] == []


def test_enemies_charted_when_the_spawner_is_charted(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 0})
    run_on_empty_map(h)
    ok(h, "dev_chart", sp["area"], timeout_s=120)
    wait_ticks(h, "w1", 400)
    ev = [e for e in take_events(h) if e["event"] == "enemies_charted"]
    print("enemies_charted:", ev)
    assert len(ev) == 1 and ev[0]["spawners"] >= 1 and ev[0]["count"] >= 1
    near = ev[0]["nearest"]
    assert near["name"].endswith("spawner") or near["name"].endswith("worm-turret")
    assert "position" in near


def test_pollution_near_spawners_when_the_cloud_reaches_one(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 80})    # charts its slot
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 1400)
    ev = [e for e in take_events(h) if e["event"] == "pollution_near_spawners"]
    print("pollution_near_spawners:", ev, ok(h, "ap_pollution", {"radius": 1024}).get("spawners"))
    assert any(e["distance_chunks"] == 0 and e["touching"] >= 1 for e in ev)
    # unchanged band: nothing more
    wait_ticks(h, "w2", 1300)
    assert [e for e in take_events(h) if e["event"] == "pollution_near_spawners"] == []
    assert sp["pollution"] > 0
