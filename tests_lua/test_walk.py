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


def _belts(rt, xs, y=0.5):
    # the fake's radius query matches entity centres, not boxes: a belt line is placed every
    # half tile so each probe along it finds one
    for x in xs:
        rt.add_entity(name="transport-belt", type="transport-belt", x=x, y=y, half=0.5)


def _events(rt):
    return [e["event"] for e in rt.status("c1")["events"]]


def test_a_path_that_only_crosses_a_belt_is_walked(rt):
    _belt_layer(rt)
    _belts(rt, [5.5], y=0.0)  # one belt across the way
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    assert len(rt.path_requests()) == 1  # no second request
    assert "belts_avoided" not in _events(rt) and "belts_walked" not in _events(rt)


def test_a_path_along_a_belt_takes_a_short_detour(rt):
    _belt_layer(rt)
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)  # a belt along the way
    walk(rt, 10, 0)
    first = rt.path_requests()[0].params.collision_mask.layers
    assert first.transport_belt is None  # the first path may cross belts
    rt.path_found([(10, 0)])
    reqs = rt.path_requests()
    assert len(reqs) == 2 and reqs[1].params.collision_mask.layers.transport_belt is True
    rt.path_found([(0, 2), (10, 2), (10, 0)])  # 14 tiles: within 1.5 x 10 + 10
    assert "belts_avoided" in _events(rt)
    rt.run_ticks(200)
    assert rt.status("c1")["status"] == "finished"
    assert max(abs(y) for _, y in rt.positions()) > 1.5  # went the detour


def test_a_long_detour_walks_the_belt_instead(rt):
    _belt_layer(rt)
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.path_found([(0, 30), (10, 30), (10, 0)])  # 70 tiles: too long
    assert "belts_walked" in _events(rt) and "belts_shifted" in _events(rt)
    rt.run_ticks(300)
    assert max(abs(y) for _, y in rt.positions()) < 1.5  # beside the belt, not the detour


def test_no_belt_free_path_walks_beside_the_belt(rt):
    _belt_layer(rt)
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.path_failed()  # belts close the way: no path with belts as obstacles
    ev = _events(rt)
    assert rt.status("c1")["status"] == "running" and "belts_walked" in ev
    assert "belts_shifted" in ev
    rt.run_ticks(300)
    assert rt.status("c1")["status"] == "finished"
    # beside the belt, not on it, for the stretch along it
    assert min(abs(y) for x, y in rt.positions() if 3 < x < 8) > 0.6


def test_no_free_ground_beside_the_belt_walks_it(rt):
    _belt_layer(rt)
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)
    rt.lua.execute("world.blocked = {{0.5, -4, 9.5, -0.6}, {0.5, 0.6, 9.5, 4}}")
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    rt.path_failed()
    assert "belts_walked" in _events(rt) and "belts_shifted" not in _events(rt)
    rt.run_ticks(300)
    assert rt.status("c1")["status"] == "finished"


def test_a_goal_on_a_belt_ends_beside_it(rt):
    _belt_layer(rt)
    for y in (-0.5, 0.0, 0.5):  # (the fake's area query matches centres: fill the belt's box)
        _belts(rt, [x / 2 for x in range(14, 26)], y=y)  # a belt under the goal, x 7..12.5
    walk(rt, 10, 0)
    assert "goal_off_belt" in _events(rt)
    goal = rt.path_requests()[0].params.goal
    assert abs(goal.y) > 0.6 and abs(goal.x - 10) < 1.5


def test_belt_immunity_equipment_skips_the_check(rt):
    _belt_layer(rt)
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)
    rt.lua.execute("""
      local c = game.get_player(1).character
      c.grid = {equipment = {{type = "belt-immunity-equipment", name = "belt-immunity-equipment"}}}
    """)
    walk(rt, 10, 0)
    rt.path_found([(10, 0)])
    assert len(rt.path_requests()) == 1


def test_an_unknown_belt_layer_skips_the_check(rt):
    _belts(rt, [x / 2 for x in range(2, 20)], y=0.0)
    walk(rt, 10, 0)  # the fake has no prototypes.collision_layer
    rt.path_found([(10, 0)])
    assert len(rt.path_requests()) == 1


# ---- goals inside a building (live run 2026-12-16: walk_to a furnace's own position, no_path)

def _furnace_at(rt, x, y, name="stone-furnace"):
    rt.lua.execute(f"world.blocked = world.blocked or {{}}; table.insert(world.blocked, "
                   f"{{{x - 1}, {y - 1}, {x + 1}, {y + 1}, '{name}'}})")


def test_a_goal_inside_a_building_is_moved_to_free_ground_beside_it(rt):
    _furnace_at(rt, 10, 0)
    walk(rt, 10, 0)
    (req,) = rt.path_requests()
    g = req.params.goal
    # beside the furnace's box (+-1 tile, the character's half-box 0.2), on the near side
    assert max(abs(g.x - 10), abs(g.y)) >= 1.2 and math.hypot(g.x - 10, g.y) <= 2
    assert g.x < 10
    rt.path_found([(g.x, g.y)])
    rt.run_ticks(200)
    s = rt.status("c1")
    assert s["status"] == "finished"
    adj = s["report"]["goal_adjusted"]
    assert adj["from"] == {"x": 10, "y": 0}
    assert adj["to"] == {"x": round(g.x, 3), "y": round(g.y, 3)}
    assert adj["because"] == "stone-furnace stands there"
    # also an event (companion shaping drops it: the report says the same)
    assert "goal_adjusted" in [e["event"] for e in s["events"]]


def test_a_goal_inside_a_building_moves_even_with_free_ground_within_the_tolerance(rt):
    # live 2026-12-16: an assembler with free ground 0.49 tiles away was still no_path: the
    # pathfinder needs a goal point it can stand on
    _furnace_at(rt, 10, 0)
    walk(rt, 10, 0, tolerance=3)
    (req,) = rt.path_requests()
    assert (req.params.goal.x, req.params.goal.y) != (10, 0)
    rt.path_found([(8, 0)])
    rt.run_ticks(200)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["goal_adjusted"]["from"] == {"x": 10, "y": 0}


def test_a_free_goal_is_not_adjusted(rt):
    walk(rt, 10, 0)
    (req,) = rt.path_requests()
    assert req.params.goal.x == 10
    rt.path_found([(10, 0)])
    rt.run_ticks(200)
    assert "goal_adjusted" not in rt.status("c1")["report"]


def test_no_path_detail_names_what_is_at_the_goal(rt):
    walk(rt, 10, 0)
    _furnace_at(rt, 10, 0, name="boiler")  # placed after the walk started
    rt.path_failed()
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_path"
    d = s["report"]["detail"]
    assert "inside boiler" in d and "nearest free ground" in d


def test_no_path_detail_names_water_at_the_goal(rt):
    rt.lua.execute("world.blocking_tiles = {{5, -5, 15, 5, 'water'}}")
    walk(rt, 10, 0)
    rt.path_failed()
    d = rt.status("c1")["report"]["detail"]
    assert "on water" in d and "(4." in d  # the shore toward the character


def test_no_path_detail_for_a_free_goal_says_the_way_is_closed(rt):
    walk(rt, 10, 0)
    rt.path_failed()
    d = rt.status("c1")["report"]["detail"]
    assert "no way found to (10, 0)" in d
