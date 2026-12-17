"""actions/place_line.lua against the fake world: a straight line of belts / pipes / walls / poles,
one tile per tick through place.lua (player path in a running tick, fallback otherwise), walking
with walk.lua's steps when the next tile is out of reach or under the character, stopping on the
first failure with placed / remaining reported."""
import pytest

from conftest import RT


def line(rt, cid="L", **args):
    return rt.act(cid, "place_line", args)


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def entities(rt, name):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].name == name]


def drive(rt, max_ticks=2000, fail_paths=0):
    """Run the game, answering each path request with a straight path to its goal (the first
    `fail_paths` requests fail). Stops when the game pauses."""
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            if fail_paths > 0:
                fail_paths -= 1
                rt.path_failed()
            else:
                g = reqs[answered - 1].params.goal
                rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break


# ------------------------------------------------------------------ in reach, no walking

def test_belt_line_in_reach_one_per_tick_facing_along(rt):
    give(rt, "transport-belt", 10)
    out = line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 3}, "to": {"x": 6, "y": 3}})
    assert out["ok"] is True, out
    s = rt.status("L")
    assert s["status"] == "running" and s["report"]["placed"] in ([], {})
    assert rt.game.tick_paused is False
    rt.run_ticks(1)
    assert len(rt.status("L")["report"]["placed"]) == 1          # one tile per tick
    rt.run_ticks(1)
    assert len(rt.status("L")["report"]["placed"]) == 2
    rt.run_ticks(20)
    s = rt.status("L")
    assert s["status"] == "finished" and rt.game.tick_paused is True, s
    r = s["report"]
    assert r["ticks"] == 5 and r["total"] == 5 and r["direction"] == "east"
    assert [p["position"] for p in r["placed"]] == [{"x": x + 0.5, "y": 3.5} for x in range(2, 7)]
    assert all(p["direction"] == "east" and p["unit_number"] > 0 for p in r["placed"])
    assert r["remaining"] in ([], {}) and r["walked"] == 0 and r["walks"] in ([], {})
    assert r["path"] == {"player": 0, "fallback": 5}
    assert count(rt, "transport-belt") == 5 and len(entities(rt, "transport-belt")) == 5


def test_player_path_builds_in_running_ticks(rt):
    rt.world.attach_player(rt.player, rt.character)
    give(rt, "transport-belt", 3)
    line(rt, **{"item": "transport-belt", "from": {"x": 3, "y": 0}, "to": {"x": 3, "y": -2}})
    rt.run_ticks(10)
    s = rt.status("L")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["path"] == {"player": 3, "fallback": 0} and r["direction"] == "north"
    assert len(rt.player.builds) == 3 and not rt.player.cursor_stack.valid_for_read
    assert count(rt, "transport-belt") == 0


def test_belt_direction_given(rt):
    give(rt, "transport-belt", 3)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 3}, "to": {"x": 4, "y": 3},
                "direction": "south"})
    rt.run_ticks(10)
    r = rt.status("L")["report"]
    assert [p["direction"] for p in r["placed"]] == ["south"] * 3


def test_pole_spacing_floor_of_wire_reach_both_ends(rt):
    give(rt, "small-electric-pole", 10)
    line(rt, **{"item": "small-electric-pole", "from": {"x": 2, "y": 3},
                "to": {"x": 8, "y": 3}})
    rt.run_ticks(10)
    r = rt.status("L")["report"]
    assert r["spacing"] == 7
    # 6 tiles: one pole at each end
    assert [p["position"]["x"] for p in r["placed"]] == [2.5, 8.5]
    rt2 = RT()
    give(rt2, "medium-electric-pole", 10)
    line(rt2, **{"item": "medium-electric-pole", "from": {"x": 0, "y": 3},
                 "to": {"x": 0, "y": -7}})
    rt2.run_ticks(10)
    r = rt2.status("L")["report"]
    assert r["spacing"] == 9 and r["total"] == 3
    assert [p["position"]["y"] for p in r["placed"]] == [3.5, -5.5, -6.5]


# ------------------------------------------------------------------ refusals

def test_not_enough_items_blocks_before_anything(rt):
    give(rt, "pipe", 3)
    tick = rt.game.tick
    out = line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 6, "y": 3},
                      "underground": False})
    assert out["ok"] is True
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    r = s["report"]
    assert r["need"] == {"pipe": 5} and r["have"] == {"pipe": 3} and r["ticks"] == 0
    assert "2 more pipe" in r["detail"]
    assert len(r["remaining"]) == 5 and r["placed"] in ([], {})
    assert count(rt, "pipe") == 3 and len(rt.world.creates) == 0
    assert rt.game.tick == tick and rt.game.tick_paused is True


@pytest.mark.parametrize("args", [
    {},
    {"item": "transport-belt", "from": {"x": 0, "y": 0}},
    {"item": "transport-belt", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 5}},   # diagonal
    {"item": "transport-belt", "from": {"x": "0", "y": 0}, "to": {"x": 5, "y": 0}},
    {"item": "transport-belt", "from": {"x": 0, "y": 0}, "to": {"x": 500, "y": 0}},  # too long
    {"item": "transport-belt", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0},
     "direction": "up"},
    {"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0}, "direction": "east"},
    {"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0}, "underground": "yes"},
    {"item": "transport-belt", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0},
     "underground": True},
    {"item": "stone-furnace", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0}},
    {"item": "iron-plate", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0}},
    {"item": "no-such-item", "from": {"x": 0, "y": 0}, "to": {"x": 5, "y": 0}},
])
def test_bad_args_change_nothing(rt, args):
    for n in ("transport-belt", "pipe", "stone-furnace"):
        give(rt, n, 600)
    out = line(rt, **args)
    assert out["ok"] is False and out["error"] == "bad_args" and out["detail"], out
    assert len(rt.world.creates) == 0 and rt.game.tick_paused is True


# ------------------------------------------------------------------ walking

def test_long_line_walks_beside_it_and_places_everything(rt):
    give(rt, "transport-belt", 40)
    # where the character stood at each build
    rt.lua.execute("""
      local orig = world.surface.create_entity
      world.build_stances = {}
      world.surface.create_entity = function(spec)
        local c = world.character.position
        world.build_stances[#world.build_stances + 1] = {cx = c.x, cy = c.y, x = spec.position.x,
                                                         y = spec.position.y}
        return orig(spec)
      end""")
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 31, "y": 0}})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    r = s["report"]
    assert len(r["placed"]) == 30 and r["remaining"] in ([], {})
    assert count(rt, "transport-belt") == 10
    assert r["walked"] > 10 and len(r["walks"]) >= 1
    for w in r["walks"]:
        assert w["status"] == "finished" and w["to"]["y"] in (2.5, -1.5)  # 2 tiles off the line
    # the path requests are ordinary walk_to requests (the character's box and mask)
    req = rt.path_requests()[0].params
    assert req.bounding_box.left_top.x == -0.2 and req.radius == 1
    # every belt was built within reach: the fallback create calls happened while the character
    # stood within build reach (box distance <= 10) of the tile
    for p in r["placed"]:
        assert p["direction"] == "east"
    st = rt.lua.globals().world.build_stances
    assert len(st) == 30
    for i in range(1, 31):
        b = st[i]
        dx = max(abs(b.x - b.cx) - 0.4, 0)
        dy = max(abs(b.y - b.cy) - 0.4, 0)
        assert (dx * dx + dy * dy) ** 0.5 <= 10, (b.x, b.cx, b.cy)   # in build reach
        assert abs(b.cy - b.y) >= 0.6 or abs(b.cx - b.x) >= 0.6       # not standing on it
    assert [e["event"] for e in s["events"]].count("line_walk") == len(r["walks"])


def test_character_standing_on_the_line_steps_aside_first(rt):
    rt.character.position = rt.lua.table_from({"x": 1.5, "y": 0.5})  # on the second pipe's tile
    give(rt, "pipe", 4)
    line(rt, **{"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 3, "y": 0},
                "underground": False})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    r = s["report"]
    assert len(r["walks"]) == 1 and len(r["placed"]) == 4
    c = rt.character.position
    assert abs(c.y - 0.5) >= 0.9  # beside the line (stance 2 tiles off, walk tolerance 1)


def test_stops_at_water_with_remaining(rt):
    for x in range(8, 20):
        rt.world.water[f"{x},0"] = True
    give(rt, "transport-belt", 11)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 12, "y": 0}})
    drive(rt)
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    r = s["report"]
    assert [p["position"]["x"] for p in r["placed"]] == [2.5, 3.5, 4.5, 5.5, 6.5, 7.5]
    assert [p["x"] for p in r["remaining"]] == [8.5, 9.5, 10.5, 11.5, 12.5]
    assert r["failed"]["position"] == {"x": 8.5, "y": 0.5} and r["failed"]["reason"] == "cannot_place"
    assert r["detail"]
    assert count(rt, "transport-belt") == 5 and rt.game.tick_paused is True


def test_path_fails_from_every_stance_is_out_of_reach(rt):
    give(rt, "transport-belt", 30)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 29, "y": 0}})
    drive(rt, fail_paths=4)
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach"), s
    r = s["report"]
    n = len(r["placed"])
    assert 0 < n < 28 and len(r["remaining"]) == 28 - n
    assert [w["reason"] for w in r["walks"]] == ["no_path"] * 4
    w = [(x["to"]["x"], x["to"]["y"]) for x in r["walks"]]
    # ahead on both sides, then level with the tile on both sides
    assert w[0][1] == -w[1][1] + 1 and w[2][1] == w[0][1] and w[3][1] == w[1][1]
    assert w[0][0] == w[1][0] == w[2][0] + 8 == w[3][0] + 8
    assert r["failed"]["position"]["x"] == w[2][0]
    assert rt.character.walking_state["walking"] is False


# ------------------------------------------------------------------ interrupts

def walk_started(rt):
    for _ in range(300):
        if rt.path_requests():
            return
        rt.run_ticks(1)
    raise AssertionError("never walked")


def test_take_back_mid_line_reports_what_was_built(rt):
    give(rt, "transport-belt", 30)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 29, "y": 0}})
    walk_started(rt)
    g = rt.path_requests()[0].params.goal
    rt.path_found([(g.x, g.y)])
    rt.run_ticks(10)
    rt.run_mod.request_take_back()
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    r = s["report"]
    n = len(r["placed"])
    assert n > 0 and len(r["remaining"]) == 28 - n
    assert count(rt, "transport-belt") == 30 - n == 30 - len(entities(rt, "transport-belt"))
    assert r["walks"][-1]["status"] == "interrupted" and r["walked"] > 0
    assert rt.character.walking_state["walking"] is False


def test_damage_interrupts_mid_walk(rt):
    give(rt, "transport-belt", 30)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 29, "y": 0}})
    walk_started(rt)
    rt.damage_character()
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert rt.character.walking_state["walking"] is False


def test_first_stance_unreachable_tries_the_next(rt):
    give(rt, "transport-belt", 30)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 29, "y": 0}})
    drive(rt, fail_paths=1)
    s = rt.status("L")
    assert s["status"] == "finished", s
    ws = s["report"]["walks"]
    assert ws[0]["reason"] == "no_path" and ws[1]["status"] == "finished"


def test_yield_and_continue_resume_the_line(rt):
    give(rt, "transport-belt", 30)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 0}, "to": {"x": 29, "y": 0}})
    rt.run_ticks(3)
    rt.invoke("ap_yield", {"command_id": "L"})
    assert rt.status("L")["status"] == "yielded" and rt.run_ticks(5) == 0
    rt.invoke("ap_continue", {"command_id": "L"})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished" and len(s["report"]["placed"]) == 28


# ------------------------------------------------------------------ pipes go underground

def plan(require_mod, n, free=None, span=11, start_plain=False, end_plain=False, cut=None):
    pl = require_mod("scripts.actions.place_line")
    free = free or {i: True for i in range(1, n + 1)}
    kinds, segs = pl.plan_pipes(n, free, span, start_plain, end_plain, cut or {})
    ks = [kinds[i] for i in range(1, n + 1)]
    ss = [(segs[i].kind, segs[i].first, segs[i].last, segs[i].reason)
          for i in range(1, len(segs) + 1)]
    return ks, ss


@pytest.mark.parametrize("n", range(1, 26))
def test_pipe_plan_all_free_lengths_1_to_25(require_mod, n):
    ks, ss = plan(require_mod, n)
    # every tile is covered, pairs alternate in ... out with at most span (11) tiles inclusive
    pos = 1
    for kind, first, last, _ in ss:
        assert first == pos
        if kind == "underground":
            assert 2 <= last - first + 1 <= 11
            assert ks[first - 1] == "in" and ks[last - 1] == "out"
            assert all(k == "under" for k in ks[first:last - 1])
        else:
            assert all(k == "pipe" for k in ks[first - 1:last])
        pos = last + 1
    assert pos == n + 1
    pairs = [s for s in ss if s[0] == "underground"]
    pipes = ks.count("pipe")
    # pairs as long as they can be; plain pipe only for a remainder of one tile
    assert pipes == (1 if n % 11 == 1 else 0)
    assert len(pairs) == n // 11 + (1 if n % 11 >= 2 else 0)
    if pipes:
        assert ss[-1] == ("pipe", n, n, "remainder")


def test_pipe_plan_examples(require_mod):
    assert plan(require_mod, 12)[1] == [("underground", 1, 11, None), ("pipe", 12, 12, "remainder")]
    assert plan(require_mod, 25)[1] == [("underground", 1, 11, None), ("underground", 12, 22, None),
                                        ("underground", 23, 25, None)]


def test_pipe_plan_blocked_exit_shifts_the_pair(require_mod):
    free = {i: True for i in range(1, 16)}
    free[11] = False                       # the would-be exit (water, a building)
    ks, ss = plan(require_mod, 15, free)
    # exit at 9 so the next entrance (10) is free and that pair runs under 11
    assert ss == [("underground", 1, 9, None), ("underground", 10, 15, None)]
    assert ks[10] == "under"


def test_pipe_plan_blocked_entrance_is_a_plain_pipe_that_fails(require_mod):
    free = {i: True for i in range(1, 6)}
    free[1] = False
    ks, ss = plan(require_mod, 5, free)
    assert ss[0] == ("pipe", 1, 1, "blocked") and ss[1] == ("underground", 2, 5, None)


def test_pipe_plan_too_long_a_blocked_stretch(require_mod):
    free = {i: True for i in range(1, 21)}
    for i in range(3, 16):
        free[i] = False                    # 13 blocked tiles: no pair can span them
    ks, ss = plan(require_mod, 20, free)
    assert ("pipe", 3, 15, "blocked") in ss  # planned where it must fail: the build stops at 3


def test_pipe_plan_ends_that_connect_sideways_are_plain(require_mod):
    ks, ss = plan(require_mod, 8, start_plain=True, end_plain=True)
    assert ss == [("pipe", 1, 1, "end_connects_sideways"), ("underground", 2, 7, None),
                  ("pipe", 8, 8, "end_connects_sideways")]
    assert plan(require_mod, 1, start_plain=True, end_plain=True)[0] == ["pipe"]


def test_pipe_plan_never_runs_under_an_underground_on_the_axis(require_mod):
    ks, ss = plan(require_mod, 15, cut={6: True},
                  free={i: i != 6 for i in range(1, 16)})
    assert ss[0] == ("underground", 1, 4, None) or ss[0][2] < 6
    assert all(not (s[0] == "underground" and s[1] < 6 < s[2]) for s in ss)


def test_pipe_line_lays_undergrounds_facing_the_right_way(rt):
    give(rt, "pipe-to-ground", 4)
    line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 14, "y": 3}})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    r = s["report"]
    assert [(p["name"], p["position"]["x"], p["direction"]) for p in r["placed"]] == [
        ("pipe-to-ground", 2.5, "west"), ("pipe-to-ground", 12.5, "east"),
        ("pipe-to-ground", 13.5, "west"), ("pipe-to-ground", 14.5, "east")]
    assert r["need"] == {"pipe-to-ground": 4}
    assert [(g["kind"], g["from"]["x"], g["to"]["x"], g["tiles"]) for g in r["segments"]] == [
        ("underground", 2.5, 12.5, 11), ("underground", 13.5, 14.5, 2)]
    assert count(rt, "pipe-to-ground") == 0 and count(rt, "pipe") == 0
    assert entities(rt, "pipe") == []


def test_pipe_line_short_of_undergrounds_is_no_item_for_each(rt):
    give(rt, "pipe", 30)
    give(rt, "pipe-to-ground", 1)
    line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 13, "y": 3}})
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    r = s["report"]
    assert r["need"] == {"pipe-to-ground": 2, "pipe": 1}
    assert r["have"] == {"pipe-to-ground": 1, "pipe": 30}
    assert "1 more pipe-to-ground" in r["detail"] and len(rt.world.creates) == 0


def test_pipe_line_underground_false_is_plain_pipe(rt):
    give(rt, "pipe", 5)
    line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 6, "y": 3},
                "underground": False})
    drive(rt)
    r = rt.status("L")["report"]
    assert [p["name"] for p in r["placed"]] == ["pipe"] * 5 and "segments" not in r


def test_pipe_line_end_beside_a_machine_is_plain_and_blocked_exit_shifts(rt):
    m = rt.add_entity(name="boiler", type="boiler", x=2.5, y=4.5, unit_number=50, half=0.4)
    m.prototype.fluidbox_prototypes = rt.lua.table_from([{}])
    rt.add_entity(name="wooden-chest", type="container", x=12.5, y=3.5, unit_number=51, half=0.3)
    give(rt, "pipe-to-ground", 6)
    give(rt, "pipe", 2)
    line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 16, "y": 3}})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    segs = [(g["kind"], g["from"]["x"], g["to"]["x"], g.get("reason"))
            for g in s["report"]["segments"]]
    assert segs[0] == ("pipe", 2.5, 2.5, "end_connects_sideways")
    # 3.5 .. 13.5 would end on the chest at 12.5's neighbour; the exit avoids the chest's tile
    assert all(not (k == "underground" and (a == 12.5 or b == 12.5)) for k, a, b, _ in segs)
    built = {(p["position"]["x"]) for p in s["report"]["placed"]}
    assert 12.5 not in built


# ------------------------------------------------------------------ points / end_direction

def test_points_L_path_turns_corner_without_duplicate(rt):
    give(rt, "transport-belt", 10)
    out = line(rt, **{"item": "transport-belt",
                      "points": [{"x": 2, "y": 3}, {"x": 5, "y": 3}, {"x": 5, "y": 6}]})
    assert out["ok"] is True, out
    rt.run_ticks(20)
    s = rt.status("L")
    assert s["status"] == "finished", s
    placed = s["report"]["placed"]
    assert s["report"]["total"] == 7 and len(placed) == 7
    assert [(p["position"]["x"], p["position"]["y"], p["direction"]) for p in placed] == [
        (2.5, 3.5, "east"), (3.5, 3.5, "east"), (4.5, 3.5, "east"),
        (5.5, 3.5, "south"), (5.5, 4.5, "south"), (5.5, 5.5, "south"), (5.5, 6.5, "south"),
    ]
    assert count(rt, "transport-belt") == 3


def test_points_Z_path_walking_and_end_direction(rt):
    give(rt, "transport-belt", 25)
    out = line(rt, **{"item": "transport-belt",
                      "points": [{"x": 0, "y": 0}, {"x": 8, "y": 0}, {"x": 8, "y": 6},
                                 {"x": 14, "y": 6}],
                      "end_direction": "north"})
    assert out["ok"] is True, out
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    placed = {(p["position"]["x"], p["position"]["y"]): p["direction"]
              for p in s["report"]["placed"]}
    assert len(placed) == 21
    assert placed[(7.5, 0.5)] == "east"
    assert placed[(8.5, 0.5)] == "south"
    assert placed[(8.5, 6.5)] == "east"
    assert placed[(13.5, 6.5)] == "east"
    assert placed[(14.5, 6.5)] == "north"


def test_straight_line_end_direction_turns_last_tile(rt):
    give(rt, "transport-belt", 4)
    line(rt, **{"item": "transport-belt", "from": {"x": 2, "y": 3}, "to": {"x": 5, "y": 3},
                "end_direction": "south"})
    rt.run_ticks(10)
    s = rt.status("L")
    assert s["status"] == "finished", s
    assert [p["direction"] for p in s["report"]["placed"]] == ["east", "east", "east", "south"]


@pytest.mark.parametrize("bad", [
    {"item": "pipe", "points": [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 2, "y": 2}]},
    {"item": "transport-belt", "points": [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 2, "y": 2}],
     "direction": "east"},
    {"item": "transport-belt", "points": [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 1, "y": 0}]},
    {"item": "stone-wall", "from": {"x": 0, "y": 0}, "to": {"x": 2, "y": 0},
     "end_direction": "north"},
])
def test_points_and_end_direction_bad_args(rt, bad):
    r = line(rt, **bad)
    assert r["ok"] is False and r["error"] == "bad_args", r
