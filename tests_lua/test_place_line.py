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
    out = line(rt, **{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 6, "y": 3}})
    assert out["ok"] is True
    s = rt.status("L")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    r = s["report"]
    assert r["need"] == 5 and r["have"] == 3 and r["ticks"] == 0 and "2 more" in r["detail"]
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
    line(rt, **{"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 3, "y": 0}})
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
