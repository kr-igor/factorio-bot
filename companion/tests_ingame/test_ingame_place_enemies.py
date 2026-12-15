"""place and known worms against the real game (2.1.25), server-only (scripts/danger.lua's
in_range): a building within a charted worm's reach is refused (in_worm_range, the worm and the
safe distance named), one beyond it is built, a spawner alone refuses nothing, and
through_enemies builds anyway with a warning. A live run lost 7 gun turrets of a turret creep to
small worms (range 25) that outranged them. Measured here: a small worm hits a gun turret 25.46
tiles away (centre to centre, diagonally), not one 26 tiles away along an axis. Enemies are placed by autopilot-devtools (dev_enemy)
and the area is charted again after, so the run's map shows them; the teardown destroys them."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import ok
from test_ingame_place import place, stock
from test_ingame_walk_enemies import enemy


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_health", {})
    harness.built = []
    yield harness
    end_any_run(harness)
    if harness.built:
        harness.rcon("dev_remove", {"unit_numbers": harness.built})
    harness.rcon("dev_enemy_clear", {})
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_health", {})


def scene(h):
    """A small worm at (wx, y), a spawner 30 tiles west and 12 south of it, charted; the
    character 34 tiles west of the worm (out of its reach) with gun turrets."""
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": 44, "h": 30})
    assert r.get("left_top"), r
    wx, y = r["left_top"]["x"] + 40, r["left_top"]["y"] + 10
    enemy(h, "small-worm-turret", (wx, y))
    enemy(h, "biter-spawner", (wx - 30, y + 14))
    ok(h, "dev_chart", {"x1": wx - 128, "y1": y - 128, "x2": wx + 128, "y2": y + 128})
    teleport(h, wx - 34, y)
    stock(h, gun_turret=5)
    start_run(h)
    return wx, y


def test_a_turret_within_a_worms_reach_is_refused_and_through_enemies_builds(h):
    wx, y = scene(h)
    s = place(h, "p1", item="gun-turret", x=wx - 24, y=y)
    print("refused:", s)
    assert s["status"] == "blocked" and s["reason"] == "in_worm_range", s
    w = s["report"]["worms"][0]
    assert w["name"] == "small-worm-turret" and w["kind"] == "worm" and w["range"] == 25
    assert 23 <= w["distance"] <= 25 and w["safe_distance"] == 27  # 25 + the turret's radius 0.99, +1
    assert "small-worm-turret" in s["report"]["detail"] and "27 tiles" in s["report"]["detail"]
    # beyond the worm's reach, 6 tiles from the spawner (spawners do not shoot): built
    s = place(h, "p2", item="gun-turret", x=wx - 29, y=y + 8)
    print("beyond:", s["status"], s.get("reason"), s["report"])
    assert s["status"] == "finished", s
    assert "warning" not in s["report"] and "worms" not in s["report"]
    s = place(h, "p3", item="gun-turret", x=wx - 24, y=y, through_enemies=True)
    print("through:", s["status"], s["report"])
    assert s["status"] == "finished", s
    assert "small-worm-turret" in s["report"]["warning"]
    assert s["report"]["worms"][0]["name"] == "small-worm-turret"


def test_a_bad_through_enemies_is_bad_args(h):
    wx, y = scene(h)
    r = h.rcon("ap_act", {"command_id": "p1", "kind": "place",
                          "args": {"item": "gun-turret", "x": wx - 29, "y": y,
                                   "through_enemies": "yes"}})
    assert r["ok"] is False and r["error"] == "bad_args" and "through_enemies" in r["detail"], r
