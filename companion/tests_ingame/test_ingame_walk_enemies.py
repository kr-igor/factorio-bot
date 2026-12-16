"""walk_to and known enemy bases against the real game (2.1.25), server-only (scripts/danger.lua):
a nest and a worm between the character and the goal are walked around, a goal inside a base's
reach is refused, through_enemies walks anyway. Enemies are placed by autopilot-devtools
(dev_enemy: the spawner sends nothing) and the area is charted again after, so the run's map
shows them; the teardown destroys every enemy placed."""
import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import ok


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_health", {})
    harness.rcon("dev_slots", {"clear": True})
    yield harness
    end_any_run(harness)
    harness.rcon("dev_enemy_clear", {})
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_health", {})


def enemy(h, name, *positions):
    r = h.rcon("dev_enemy", {"name": name, "positions": [{"x": x, "y": y} for x, y in positions]})
    assert r.get("entities"), r
    return r["entities"]


def scene(h):
    """Start at (sx, y), goal at (gx, y), a nest and a small worm half way: charted."""
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": 60, "h": 30})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"] + 15
    sx, gx, mx = x0 - 40, x0 + 120, x0 + 40
    enemy(h, "biter-spawner", (mx, y0))
    enemy(h, "small-worm-turret", (mx, y0 - 8))
    # the map shows them (the run's cache of known bases is read again after charting)
    ok(h, "dev_chart", {"x1": sx - 96, "y1": y0 - 128, "x2": gx + 96, "y2": y0 + 128})
    teleport(h, sx, y0)
    return sx, gx, mx, y0


def health(h):
    return ok(h, "dev_combat_state", {})["health"]


def test_a_walk_goes_around_a_nest_and_a_worm(h):
    sx, gx, mx, y = scene(h)
    start_run(h)
    act(h, "w1", "walk_to", {"x": gx, "y": y, "car": False})
    s = wait_end(h, "w1", timeout_s=120)
    print("detour:", s["status"], s.get("reason"), s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["detour"]["bases"][0]["spawners"] == 1 and r["detour"]["bases"][0]["worms"] == 1
    assert r["detour"]["extra"] > 0 and abs(r["position"]["x"] - gx) <= 1.5
    assert "no gun" in r["warning"]               # unarmed, no armour
    assert health(h) == 250                        # the worm never reached it


def test_a_goal_in_a_base_is_refused_and_through_enemies_walks(h):
    sx, gx, mx, y = scene(h)
    start_run(h)
    act(h, "w1", "walk_to", {"x": mx - 25, "y": y + 20})
    s = wait_end(h, "w1")
    print("refused:", s)
    assert s["status"] == "blocked" and s["reason"] == "goal_in_enemy_zone", s
    assert s["report"]["base"]["spawners"] == 1 and s["report"]["distance_walked"] == 0
    # within the nest's guard, beyond the worm's reach (small worm: 25 tiles)
    act(h, "w2", "walk_to", {"x": mx - 25, "y": y + 20, "through_enemies": True})
    s = wait_end(h, "w2", timeout_s=60)
    print("through:", s["status"], s["report"])
    assert s["status"] == "finished", s
    assert health(h) == 250


def test_a_goal_our_loaded_turret_holds_is_walked_to_without_through_enemies(h):
    # the same goal as above (the nest's guard, beyond the worm's reach), but our loaded turret
    # stands beside it: our ground, so walk_to goes in (an unloaded one would not count)
    sx, gx, mx, y = scene(h)
    placed = ok(h, "dev_place", {"name": "gun-turret",
                                 "positions": [{"x": mx - 31, "y": y + 22}]})["unit_numbers"]
    try:
        start_run(h)
        act(h, "w0", "walk_to", {"x": mx - 25, "y": y + 20})
        s = wait_end(h, "w0")
        assert s["reason"] == "goal_in_enemy_zone", s       # an empty turret holds nothing
        ok(h, "dev_insert", {"unit_number": placed[0], "items": {"firearm-magazine": 10}})
        act(h, "w1", "walk_to", {"x": mx - 25, "y": y + 20})
        s = wait_end(h, "w1", timeout_s=60)
        print("held:", s)
        assert s["status"] == "finished", s
        assert health(h) == 250
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})
