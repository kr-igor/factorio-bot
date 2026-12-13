"""actions/walk.lua against the fake world: path request, steering, re-asserting, stuck."""
import math

import pytest


def walk(rt, x, y, **extra):
    out = rt.act("c1", "walk_to", {"x": x, "y": y, **extra})
    assert out["ok"] is True, out
    return out


def test_path_request_uses_the_character(rt):
    walk(rt, 10, 0)
    (req,) = rt.path_requests()
    p = req.params
    assert p.start.x == 0 and p.goal.x == 10 and p.goal.y == 0
    assert p.bounding_box.left_top.x == -0.2 and p.collision_mask.layers.player is True
    assert p.force.name == "player" and p.pathfind_flags.cache is False
    assert rt.lua.eval("rawequal")(p.entity_to_ignore, rt.character)


def test_waits_for_the_path_running(rt):
    walk(rt, 10, 0)
    rt.run_ticks(5)
    assert rt.status("c1")["status"] == "running"
    assert rt.character.writes.walking == 0 and rt.positions()[-1] == (0, 0)


def test_walk_finishes_within_tolerance_and_pauses(rt):
    walk(rt, 10, 0)
    rt.path_found([(5, 0), (10, 0)])
    rt.run_ticks(200)
    s = rt.status("c1")
    assert s["status"] == "finished" and rt.game.tick_paused is True
    r = s["report"]
    assert math.hypot(r["position"]["x"] - 10, r["position"]["y"]) <= 1
    assert 60 <= r["ticks"] <= 62  # 9 tiles at 0.15 / tick
    assert r["distance_walked"] == pytest.approx(r["position"]["x"], abs=0.01)
    assert rt.character.walking_state["walking"] is False
    assert [e["event"] for e in s["events"]] == ["started", "path_found", "finished"]


def test_walk_follows_waypoints_around_a_corner(rt):
    walk(rt, 5, 5, tolerance=0.5)
    rt.path_found([(5, 0), (5, 5)])
    rt.run_ticks(200)
    s = rt.status("c1")
    assert s["status"] == "finished"
    pts = rt.positions()
    assert max(abs(y) for x, y in pts if x < 4.4) < 0.01  # went east first, not diagonally
    assert 9 <= s["report"]["distance_walked"] <= 10.5


def test_walk_reasserts_every_tick(rt):
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.player_input_overwrites_walking_each_tick("north")
    rt.run_ticks(5)
    assert rt.character_moved_every_tick()
    assert all(abs(y) < 1e-9 for _, y in rt.positions())  # the mod's east wins


def test_walk_no_path_is_blocked(rt):
    walk(rt, 10, 0)
    rt.path_failed()
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_path" and rt.game.tick_paused


def test_try_again_later_requests_again(rt):
    walk(rt, 10, 0)
    rt.path_failed(try_again_later=True)
    assert rt.status("c1")["status"] == "running" and len(rt.path_requests()) == 2
    rt.path_found([(10, 0)])
    rt.run_ticks(100)
    assert rt.status("c1")["status"] == "finished"


def test_stale_path_result_is_ignored(rt):
    walk(rt, 10, 0)
    rt.path_failed(try_again_later=True)
    rt.m.fire("on_script_path_request_finished", id=1, try_again_later=False)  # old id
    assert rt.status("c1")["status"] == "running"


def test_walk_stuck_is_blocked_within_61_ticks(rt):
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.freeze_character()
    rt.run_ticks(60)
    assert rt.status("c1")["status"] == "running"
    rt.run_ticks(1)
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "stuck" and rt.game.tick_paused
    assert rt.character.walking_state["walking"] is False


def test_stuck_after_walking_a_while(rt):
    walk(rt, 20, 0)
    rt.path_found([(20, 0)])
    rt.run_ticks(30)
    rt.freeze_character()
    rt.run_ticks(62)
    s = rt.status("c1")
    assert s["reason"] == "stuck" and 89 <= s["report"]["ticks"] <= 92


def test_take_back_interrupts_and_clears_states(rt):
    walk(rt, 50, 0)
    rt.path_found([(10, 0), (50, 0)])
    rt.run_ticks(5)
    rt.run_mod.request_take_back()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "take_back"
    assert rt.character.walking_state["walking"] is False
    x = rt.positions()[-1][0]
    rt.run_ticks(5)  # unpaused (take back), nothing re-asserts walking
    assert rt.positions()[-1][0] == x


def test_already_there_finishes_at_once(rt):
    walk(rt, 0.5, 0)
    s = rt.status("c1")
    assert s["status"] == "finished" and rt.game.tick_paused is True
    assert rt.path_requests() == []


@pytest.mark.parametrize("args", [{"x": "10", "y": 0}, {"x": 1}, {}, {"x": 1, "y": 2,
                                  "tolerance": 0}, {"x": 1, "y": 2, "tolerance": "a"},
                                  {"x": 1e999, "y": 0}])
def test_bad_args(rt, args):
    out = rt.act("c1", "walk_to", args)
    assert out["ok"] is False and out["error"] == "bad_args"
    assert rt.path_requests() == [] and rt.game.tick_paused is True


def test_yield_and_continue_keep_the_path(rt):
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.run_ticks(10)
    rt.invoke("ap_yield", {"command_id": "c1"})
    rt.invoke("ap_continue", {"command_id": "c1"})
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and len(rt.path_requests()) == 1
    assert 60 <= s["report"]["ticks"] <= 62


def test_a_blocked_start_retries_once_from_the_nearest_free_spot(rt):
    # the character's box overlaps a cliff edge: the pathfinder refuses its position; the walk
    # paths from the nearest free spot instead and walks there first
    walk(rt, 10, 0)
    rt.world.free_spot = rt.lua.table_from({"x": 0.6, "y": 0})
    rt.world.start_collides = True
    rt.path_failed()
    reqs = rt.path_requests()
    assert rt.status("c1")["status"] == "running" and len(reqs) == 2
    assert reqs[1].params.start.x == 0.6
    rt.path_found([(10, 0)])
    rt.run_ticks(200)
    assert rt.status("c1")["status"] == "finished"


def test_a_refusal_from_the_free_spot_too_is_no_path(rt):
    walk(rt, 10, 0)
    rt.world.free_spot = rt.lua.table_from({"x": 0.6, "y": 0})
    rt.world.start_collides = True
    rt.path_failed()
    rt.path_failed()
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_path" and len(rt.path_requests()) == 2


def test_a_start_that_does_not_collide_is_not_retried_on_a_rounding_difference(rt):
    walk(rt, 10, 0)
    rt.world.free_spot = rt.lua.table_from({"x": 0.1, "y": 0})  # differs by > 0.05, box is free
    rt.path_failed()
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_path" and len(rt.path_requests()) == 1


def test_ungenerated_goal_names_the_last_charted_point_before_it(rt):
    for cx in range(3, 20):
        rt.world.ungenerated[f"{cx},0"] = True
    out = rt.act("c1", "walk_to", {"x": 300, "y": 0})
    assert out["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "goal_uncharted"
    assert rt.path_requests() == [] and rt.game.tick_paused is True
    assert s["report"]["nearest_charted"] == {"x": 64, "y": 0}
    assert "ungenerated" in s["report"]["detail"] and "(64, 0)" in s["report"]["detail"]


def test_uncharted_goal_is_judged_only_while_a_player_is_connected(rt):
    rt.world.uncharted["9,0"] = True  # x 288..320
    walk(rt, 300, 0)  # no player connected (a dedicated test server): a path is asked for
    assert len(rt.path_requests()) == 1


def test_uncharted_goal_with_a_player_connected_is_refused(rt):
    rt.world.uncharted["9,0"] = True
    rt.game.connected_players = rt.lua.table_from([{}])
    rt.act("c1", "walk_to", {"x": 300, "y": 0})
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "goal_uncharted"
    assert s["report"]["nearest_charted"] == {"x": 256, "y": 0}
    assert "uncharted" in s["report"]["detail"] and rt.path_requests() == []


def _belt_layer(rt):
    rt.lua.execute("prototypes.collision_layer = {transport_belt = {}, player = {}}")


def test_the_path_avoids_belts_first_then_crosses_them(rt):
    _belt_layer(rt)
    walk(rt, 10, 0)
    (first,) = rt.path_requests()
    layers = first.params.collision_mask.layers
    assert layers.transport_belt is True and layers.player is True
    rt.path_failed()  # no way around the belts
    s = rt.status("c1")
    assert s["status"] == "running" and len(rt.path_requests()) == 2
    second = rt.path_requests()[1].params.collision_mask.layers
    assert second.transport_belt is None and second.player is True
    assert "belts_crossed" in [e["event"] for e in s["events"]]
    rt.path_failed()  # nor across them
    assert rt.status("c1")["reason"] == "no_path"


def test_belt_immunity_equipment_walks_over_belts(rt):
    _belt_layer(rt)
    rt.lua.execute("""
      local c = game.get_player(1).character
      c.grid = {equipment = {{type = "belt-immunity-equipment", name = "belt-immunity-equipment"}}}
    """)
    walk(rt, 10, 0)
    (req,) = rt.path_requests()
    assert req.params.collision_mask.layers.transport_belt is None


def test_an_unknown_belt_layer_leaves_the_mask_alone(rt):
    walk(rt, 10, 0)  # the fake has no prototypes.collision_layer
    (req,) = rt.path_requests()
    assert req.params.collision_mask.layers.transport_belt is None
