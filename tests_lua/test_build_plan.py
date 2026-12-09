"""actions/build_plan.lua against the fake world: an entity list (and straight lines, through
place_line's planner) built one entity per tick through place.lua, in nearest-neighbour order,
walking with walk.lua's steps when the next one is out of reach or under the character, stopping
on the first failure with built / remaining / failed reported."""
import pytest

from conftest import RT


def plan(rt, cid="B", **args):
    return rt.act(cid, "build_plan", args)


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def entities(rt, name):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].name == name]


def lst(v):
    return [] if v in ([], {}, None) else v


def drive(rt, max_ticks=3000, fail_paths=0):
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


BLOCK = [  # two drills facing north with a furnace in front of each
    {"name": "burner-mining-drill", "x": 4, "y": 4, "direction": "north"},
    {"name": "burner-mining-drill", "x": 6, "y": 4, "direction": "north"},
    {"name": "stone-furnace", "x": 4, "y": 2},
    {"name": "stone-furnace", "x": 6, "y": 2},
]


# ------------------------------------------------------------------ in reach

def test_block_in_reach_one_per_tick_nearest_first(rt):
    give(rt, "burner-mining-drill", 2)
    give(rt, "stone-furnace", 2)
    out = plan(rt, entities=BLOCK)
    assert out["ok"] is True, out
    s = rt.status("B")
    assert s["status"] == "running" and lst(s["report"]["built"]) == []
    assert rt.game.tick_paused is False
    rt.run_ticks(1)
    assert len(rt.status("B")["report"]["built"]) == 1          # one entity per tick
    rt.run_ticks(10)
    s = rt.status("B")
    assert s["status"] == "finished" and rt.game.tick_paused is True, s
    r = s["report"]
    assert r["ticks"] == 4 and r["total"] == 4 and lst(r["remaining"]) == []
    # from (0, 0): furnace (4, 2) nearest, then its neighbours greedily
    assert [o["index"] for o in r["order"]] == [3, 1, 2, 4]
    assert [b["index"] for b in r["built"]] == [3, 1, 2, 4]
    assert [(b["name"], b["position"]["x"], b["position"]["y"]) for b in r["built"]] == [
        ("stone-furnace", 4, 2), ("burner-mining-drill", 4, 4),
        ("burner-mining-drill", 6, 4), ("stone-furnace", 6, 2)]
    assert all(b["unit_number"] > 0 for b in r["built"])
    assert r["need"] == {"burner-mining-drill": 2, "stone-furnace": 2}
    assert r["walked"] == 0 and r["path"] == {"player": 0, "fallback": 4}
    assert count(rt, "burner-mining-drill") == 0 and count(rt, "stone-furnace") == 0
    assert "missing_items" not in r and "failed" not in r


def test_player_path_builds_only_in_running_ticks(rt):
    rt.world.attach_player(rt.player, rt.character)
    give(rt, "stone-furnace", 2)
    plan(rt, entities=BLOCK[2:])
    # accepted: nothing built while paused (build_from_cursor refuses while paused)
    assert len(rt.player.builds) == 0 and count(rt, "stone-furnace") == 2
    rt.run_ticks(1)
    assert len(rt.player.builds) == 1
    rt.run_ticks(5)
    s = rt.status("B")
    assert s["status"] == "finished", s
    assert s["report"]["path"] == {"player": 2, "fallback": 0}
    assert count(rt, "stone-furnace") == 0 and not rt.player.cursor_stack.valid_for_read


def test_item_defaults_and_given_item(rt):
    give(rt, "transport-belt", 1)
    plan(rt, entities=[{"name": "transport-belt", "x": 2, "y": 2, "direction": "east",
                        "item": "transport-belt"}])
    rt.run_ticks(3)
    r = rt.status("B")["report"]
    assert r["built"][0]["direction"] == "east" and r["need"] == {"transport-belt": 1}


# ------------------------------------------------------------------ items up front

def test_short_of_items_blocks_before_anything(rt):
    give(rt, "burner-mining-drill", 1)
    give(rt, "stone-furnace", 2)
    tick = rt.game.tick
    out = plan(rt, entities=BLOCK)
    assert out["ok"] is True
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    r = s["report"]
    assert r["missing_items"] == {"burner-mining-drill": 1}
    assert r["need"] == {"burner-mining-drill": 2, "stone-furnace": 2}
    assert r["have"] == {"burner-mining-drill": 1, "stone-furnace": 2}
    assert lst(r["built"]) == [] and len(r["remaining"]) == 4 and r["ticks"] == 0
    assert "1 more burner-mining-drill" in r["detail"]
    assert len(rt.world.creates) == 0 and rt.game.tick == tick and rt.game.tick_paused is True


def test_partial_builds_what_it_can_and_reports_the_rest(rt):
    give(rt, "burner-mining-drill", 1)
    give(rt, "stone-furnace", 2)
    plan(rt, entities=BLOCK, partial=True)
    rt.run_ticks(10)
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    r = s["report"]
    # items go to entries in plan order: drill 1 gets the one drill, drill 2 goes without
    assert sorted(b["index"] for b in r["built"]) == [1, 3, 4]
    assert [(x["index"], x["name"]) for x in r["remaining"]] == [(2, "burner-mining-drill")]
    assert r["missing_items"] == {"burner-mining-drill": 1}
    assert "built 3 of 4" in r["detail"]
    assert count(rt, "burner-mining-drill") == 0 and count(rt, "stone-furnace") == 0


def test_partial_with_nothing_affordable_blocks_at_once(rt):
    plan(rt, entities=BLOCK, partial=True)
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    assert s["report"]["ticks"] == 0 and len(s["report"]["remaining"]) == 4


# ------------------------------------------------------------------ refusals

@pytest.mark.parametrize("args, says", [
    ({}, "entities"),
    ({"entities": []}, "entities"),
    ({"entities": "x"}, "list"),
    ({"entities": [{"name": "stone-furnace", "x": 1}]}, "entities[1]"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1},
                   {"name": "no-such", "x": 5, "y": 5}]}, "entities[2]: unknown entity"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1, "direction": "up"}]}, "direction"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1, "item": "pipe"}]},
     "does not place"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1}], "partial": "yes"}, "partial"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1}] * 301}, "too many"),
    ({"lines": [{"item": "transport-belt", "from": {"x": 0, "y": 0},
                 "to": {"x": 3, "y": 3}}]}, "lines[1]: the line must be straight"),
    ({"entities": [{"name": "underground-belt", "x": 1, "y": 1, "type": "in"}]},
     "entities[1]: type must be input or output"),
    ({"entities": [{"name": "stone-furnace", "x": 1, "y": 1, "type": "input"}]},
     "entities[1]: type (input / output) is for underground belts"),
])
def test_bad_args_change_nothing(rt, args, says):
    give(rt, "stone-furnace", 400)
    out = plan(rt, **args)
    assert out["ok"] is False and out["error"] == "bad_args", out
    assert says in out["detail"], out
    assert len(rt.world.creates) == 0 and rt.game.tick_paused is True


def test_overlap_names_both_entries(rt):
    give(rt, "stone-furnace", 3)
    out = plan(rt, entities=[{"name": "stone-furnace", "x": 2, "y": 2},
                             {"name": "transport-belt", "x": 9, "y": 9},
                             {"name": "stone-furnace", "x": 3, "y": 3}])
    assert out["ok"] is False and out["error"] == "bad_args"
    assert "entities[1]" in out["detail"] and "entities[3]" in out["detail"], out
    assert "overlap" in out["detail"]
    # side by side (2x2 at 2,2 and 4,2) is fine
    out = plan(rt, "B2", entities=[{"name": "stone-furnace", "x": 2, "y": 2},
                                   {"name": "stone-furnace", "x": 4, "y": 2}])
    assert out["ok"] is True, out


def test_overlap_is_the_games_box_rule(rt):
    # measured 2.1.25: the offshore pump's box (1.2 wide) only touches a belt's on the tile
    # beside it (placeable), but overlaps a second pump's one tile over (refused)
    out = plan(rt, entities=[{"name": "offshore-pump", "x": 0.5, "y": 0.5},
                             {"name": "transport-belt", "x": 1.5, "y": 0.5},
                             {"name": "wooden-chest", "x": -0.5, "y": 0.5}])
    assert out["ok"] is True, out
    out = plan(rt, "B2", entities=[{"name": "offshore-pump", "x": 0.5, "y": 0.5},
                                   {"name": "offshore-pump", "x": 1.5, "y": 0.5}])
    assert out["ok"] is False and "overlap" in out["detail"], out
    out = plan(rt, "B3", entities=[{"name": "offshore-pump", "x": 0.5, "y": 0.5},
                                   {"name": "offshore-pump", "x": 2.5, "y": 0.5}])
    assert out["ok"] is True, out


def test_line_overlapping_an_entity_is_refused(rt):
    out = plan(rt, entities=[{"name": "stone-furnace", "x": 4, "y": 2}],
               lines=[{"item": "transport-belt", "from": {"x": 0, "y": 1}, "to": {"x": 8, "y": 1}}])
    assert out["ok"] is False and "entities[1]" in out["detail"] and "lines[1] tile" in out["detail"]


# ------------------------------------------------------------------ failure, walking

def test_stops_at_first_failure_with_remaining(rt):
    rt.world.water["4,0"] = True
    give(rt, "wooden-chest", 6)
    ents = [{"name": "wooden-chest", "x": x + 0.5, "y": 0.5} for x in range(1, 7)]
    plan(rt, entities=ents)
    drive(rt)
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    r = s["report"]
    assert [b["index"] for b in r["built"]] == [1, 2, 3]
    assert [x["index"] for x in r["remaining"]] == [4, 5, 6]
    assert r["failed"]["index"] == 4 and r["failed"]["reason"] == "cannot_place"
    assert r["failed"]["position"] == {"x": 4.5, "y": 0.5} and r["detail"]
    assert count(rt, "wooden-chest") == 3


def test_far_entities_walk_and_build_everything_in_reach(rt):
    give(rt, "stone-furnace", 3)
    rt.lua.execute("""
      local orig = world.surface.create_entity
      world.build_stances = {}
      world.surface.create_entity = function(spec)
        local c = world.character.position
        world.build_stances[#world.build_stances + 1] = {cx = c.x, cy = c.y, x = spec.position.x,
                                                         y = spec.position.y}
        return orig(spec)
      end""")
    plan(rt, entities=[{"name": "stone-furnace", "x": 40, "y": 0},
                       {"name": "stone-furnace", "x": 20, "y": 0},
                       {"name": "stone-furnace", "x": 22, "y": 0}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    assert [b["index"] for b in r["built"]] == [2, 3, 1]
    assert r["walked"] > 20 and len(r["walks"]) == 2
    assert all(w["status"] == "finished" for w in r["walks"])
    st = rt.lua.globals().world.build_stances
    for i in range(1, 4):
        b = st[i]
        dx = max(abs(b.x - b.cx) - 0.7, 0)
        dy = max(abs(b.y - b.cy) - 0.7, 0)
        assert (dx * dx + dy * dy) ** 0.5 <= 10                 # built within reach
    assert [e["event"] for e in s["events"]].count("plan_walk") == 2


def test_character_on_the_spot_steps_aside(rt):
    give(rt, "stone-furnace", 1)
    plan(rt, entities=[{"name": "stone-furnace", "x": 0, "y": 0}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    assert len(s["report"]["walks"]) == 1


def test_walk_failing_on_every_side_is_out_of_reach(rt):
    give(rt, "stone-furnace", 1)
    plan(rt, entities=[{"name": "stone-furnace", "x": 40, "y": 0}])
    drive(rt, fail_paths=4)
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach"), s
    r = s["report"]
    assert len(r["walks"]) == 4 and {w["reason"] for w in r["walks"]} == {"no_path"}
    assert len({(w["to"]["x"], w["to"]["y"]) for w in r["walks"]}) == 4
    assert r["failed"]["index"] == 1 and lst(r["built"]) == [] and len(r["remaining"]) == 1
    assert rt.character.walking_state["walking"] is False


def test_stance_avoids_the_plans_own_tiles(rt):
    give(rt, "stone-furnace", 2)
    # the stance between the two (towards the next) would be on the second furnace's tiles
    plan(rt, entities=[{"name": "stone-furnace", "x": 30, "y": 0},
                       {"name": "stone-furnace", "x": 32.5, "y": 0}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    w = s["report"]["walks"][0]["to"]
    assert not (31 <= w["x"] <= 34 and -1 <= w["y"] <= 1)


# ------------------------------------------------------------------ interrupts

def walk_started(rt):
    for _ in range(300):
        if rt.path_requests():
            return
        rt.run_ticks(1)
    raise AssertionError("never walked")


def test_take_back_mid_plan_reports_what_was_built(rt):
    give(rt, "stone-furnace", 3)
    plan(rt, entities=[{"name": "stone-furnace", "x": 2, "y": 2},
                       {"name": "stone-furnace", "x": 4, "y": 2},
                       {"name": "stone-furnace", "x": 40, "y": 2}])
    walk_started(rt)
    rt.run_ticks(3)
    rt.run_mod.request_take_back()
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    r = s["report"]
    assert [b["index"] for b in r["built"]] == [1, 2]
    assert [x["index"] for x in r["remaining"]] == [3]
    assert r["walks"][-1]["status"] == "interrupted"
    assert rt.character.walking_state["walking"] is False
    assert count(rt, "stone-furnace") == 1


def test_damage_interrupts_mid_walk(rt):
    give(rt, "stone-furnace", 1)
    plan(rt, entities=[{"name": "stone-furnace", "x": 40, "y": 2}])
    walk_started(rt)
    rt.damage_character()
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert rt.character.walking_state["walking"] is False


def test_cancel_and_superseded(rt):
    give(rt, "stone-furnace", 2)
    plan(rt, entities=[{"name": "stone-furnace", "x": 40, "y": 2}])
    walk_started(rt)
    rt.invoke("ap_cancel", {"command_id": "B"})
    s = rt.status("B")
    assert (s["status"], s["reason"]) == ("interrupted", "cancelled")
    plan(rt, "B2", entities=[{"name": "stone-furnace", "x": 40, "y": 2}])
    walk_started(rt)
    rt.invoke("ap_yield", {"command_id": "B2"})
    rt.act("W", "walk_to", {"x": 1, "y": 1})
    s = rt.status("B2")
    assert (s["status"], s["reason"]) == ("interrupted", "superseded")


def test_yield_and_continue_resume(rt):
    give(rt, "wooden-chest", 6)
    plan(rt, entities=[{"name": "wooden-chest", "x": x + 0.5, "y": 2.5} for x in range(6)])
    rt.run_ticks(2)
    rt.invoke("ap_yield", {"command_id": "B"})
    assert rt.status("B")["status"] == "yielded" and rt.run_ticks(5) == 0
    assert len(rt.status("B")["report"]["built"]) == 2
    rt.invoke("ap_continue", {"command_id": "B"})
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished" and len(s["report"]["built"]) == 6


# ------------------------------------------------------------------ lines

def test_lines_expand_with_place_lines_planner_pipes_underground(rt):
    give(rt, "pipe-to-ground", 2)
    give(rt, "transport-belt", 3)
    plan(rt, lines=[{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 8, "y": 3}},
                    {"item": "transport-belt", "from": {"x": 2, "y": 5}, "to": {"x": 4, "y": 5}}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["need"] == {"pipe-to-ground": 2, "transport-belt": 3}
    built = sorted((b["line"], b["tile"], b["name"], b["position"]["x"], b["direction"])
                   for b in r["built"])
    assert built == [(1, 1, "pipe-to-ground", 2.5, "west"), (1, 2, "pipe-to-ground", 8.5, "east"),
                     (2, 1, "transport-belt", 2.5, "east"), (2, 2, "transport-belt", 3.5, "east"),
                     (2, 3, "transport-belt", 4.5, "east")]
    assert r["lines"][0]["segments"][0]["kind"] == "underground"
    assert r["lines"][1]["total"] == 3


def test_pipe_line_end_beside_a_planned_fluid_holder_stays_plain(rt):
    rt.lua.execute('prototypes.entity["boiler"].fluidbox_prototypes = {{}}')
    give(rt, "boiler", 1)
    give(rt, "pipe-to-ground", 4)
    give(rt, "pipe", 2)
    # the boiler (3x2 at 2.5, 5) covers tiles x 1..3, y 4..5: beside the line's first tile (2, 3)
    plan(rt, entities=[{"name": "boiler", "x": 2.5, "y": 5}],
         lines=[{"item": "pipe", "from": {"x": 2, "y": 3}, "to": {"x": 9, "y": 3}}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    seg = s["report"]["lines"][0]["segments"]
    assert seg[0]["kind"] == "pipe" and seg[0]["reason"] == "end_connects_sideways"


# ------------------------------------------------------------------ underground belts

def ug_built(r):
    return sorted((b["index"], b["position"]["x"], b["position"]["y"], b["direction"], b["type"])
                  for b in r["built"])


def test_underground_types_are_built_as_given_exit_first_too(rt):
    """type picks the end; direction is the way items travel for both. The exit is nearer the
    character, so it is built first: with its type that is fine (measured: order doesn't
    matter for create_entity{type})."""
    give(rt, "underground-belt", 2)
    plan(rt, entities=[{"name": "underground-belt", "x": 9.5, "y": 0.5, "direction": "west",
                        "type": "input"},
                       {"name": "underground-belt", "x": 5.5, "y": 0.5, "direction": "west",
                        "type": "output"}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    assert [o["index"] for o in r["order"]] == [2, 1]  # the exit first (nearest)
    assert ug_built(r) == [(1, 9.5, 0.5, "west", "input"), (2, 5.5, 0.5, "west", "output")]
    creates = rt.world.creates
    assert [creates[i].type for i in (1, 2)] == ["output", "input"]


def test_underground_without_type_gets_one_by_the_validators_pairing(rt):
    give(rt, "underground-belt", 5)
    plan(rt, entities=[
        {"name": "underground-belt", "x": 7.5, "y": 2.5, "direction": "east"},   # output of 1
        {"name": "underground-belt", "x": 2.5, "y": 2.5, "direction": "east"},   # input
        {"name": "underground-belt", "x": 8.5, "y": 2.5, "direction": "east"},   # next input
        {"name": "underground-belt", "x": 14.5, "y": 2.5, "direction": "east"},  # 6 on: unpaired
        {"name": "underground-belt", "x": 2.5, "y": 4.5, "direction": "north"},  # alone: input
    ])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    types = {b["index"]: b["type"] for b in s["report"]["built"]}
    assert types == {1: "output", 2: "input", 3: "input", 4: "input", 5: "input"}


def test_typed_underground_takes_the_fallback_with_a_player_attached(rt):
    rt.world.attach_player(rt.player, rt.character)
    give(rt, "underground-belt", 1)
    give(rt, "transport-belt", 1)
    plan(rt, entities=[{"name": "underground-belt", "x": 2.5, "y": 2.5, "direction": "east",
                        "type": "output"},
                       {"name": "transport-belt", "x": 3.5, "y": 2.5, "direction": "east"}])
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    assert s["report"]["path"] == {"player": 1, "fallback": 1}
    assert len(rt.player.builds) == 1  # the belt only
    assert {b["name"]: b.get("type") for b in s["report"]["built"]} == {
        "underground-belt": "output", "transport-belt": None}


# ------------------------------------------------------------------ skip_built, recipes (resume)

def test_plan_sent_again_skips_what_is_built_and_needs_no_items(rt):
    give(rt, "burner-mining-drill", 2)
    give(rt, "stone-furnace", 2)
    plan(rt, entities=BLOCK)
    rt.run_ticks(10)
    assert rt.status("B")["status"] == "finished"
    creates = len(rt.world.creates)
    tick = rt.game.tick
    plan(rt, "B2", entities=BLOCK)                      # nothing held any more
    s = rt.status("B2")
    assert s["status"] == "finished", s
    r = s["report"]
    assert lst(r["built"]) == [] and lst(r["remaining"]) == [] and r["need"] in ({}, [])
    assert sorted(x["index"] for x in r["skipped"]) == [1, 2, 3, 4]
    assert all(x["unit_number"] > 0 for x in r["skipped"])
    assert len(rt.world.creates) == creates and rt.game.tick == tick   # nothing placed twice
    assert len(entities(rt, "burner-mining-drill")) == 2


def test_resume_after_cancel_builds_only_the_rest(rt):
    give(rt, "stone-furnace", 3)
    ents = [{"name": "stone-furnace", "x": 2, "y": 2}, {"name": "stone-furnace", "x": 4, "y": 2},
            {"name": "stone-furnace", "x": 40, "y": 2}]
    plan(rt, entities=ents)
    walk_started(rt)
    rt.invoke("ap_cancel", {"command_id": "B"})
    assert len(entities(rt, "stone-furnace")) == 2 and count(rt, "stone-furnace") == 1
    plan(rt, "B2", entities=ents)
    drive(rt)
    s = rt.status("B2")
    assert s["status"] == "finished", s
    r = s["report"]
    assert [b["index"] for b in r["built"]] == [3]
    assert sorted(x["index"] for x in r["skipped"]) == [1, 2]
    assert r["need"] == {"stone-furnace": 1}
    assert len(entities(rt, "stone-furnace")) == 3 and count(rt, "stone-furnace") == 0


def test_skip_built_false_places_again_and_is_refused(rt):
    give(rt, "stone-furnace", 2)
    plan(rt, entities=[{"name": "stone-furnace", "x": 4, "y": 2}])
    rt.run_ticks(3)
    plan(rt, "B2", entities=[{"name": "stone-furnace", "x": 4, "y": 2}], skip_built=False)
    rt.run_ticks(3)
    s = rt.status("B2")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    assert "skipped" not in s["report"]


def test_a_drill_facing_another_way_is_not_built_as_planned(rt):
    give(rt, "burner-mining-drill", 2)
    give(rt, "stone-furnace", 1)
    plan(rt, entities=[BLOCK[0], BLOCK[2]])
    rt.run_ticks(5)
    # the furnace's direction doesn't matter (not DIRECTED): skipped; the drill's does
    plan(rt, "B2", entities=[{**BLOCK[0], "direction": "east"},
                             {**BLOCK[2], "direction": "west"}])
    rt.run_ticks(5)
    s = rt.status("B2")
    assert [x["index"] for x in s["report"]["skipped"]] == [2]
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    assert s["report"]["failed"]["index"] == 1


def assembler_at(rt, x, y):
    return [e for e in entities(rt, "assembling-machine-1")
            if e.position.x == x and e.position.y == y][0]


def test_recipe_is_set_after_placing_through_configure(rt):
    give(rt, "assembling-machine-1", 1)
    plan(rt, entities=[{"name": "assembling-machine-1", "x": 4.5, "y": 2.5,
                        "recipe": "iron-gear-wheel"}])
    rt.run_ticks(3)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    b = r["built"][0]
    assert r["recipes_set"] == [{"index": 1, "unit_number": b["unit_number"],
                                 "recipe": "iron-gear-wheel"}]
    assert assembler_at(rt, 4.5, 2.5).recipe == "iron-gear-wheel"
    assert "recipes_failed" not in r and r["ticks"] == 1


def test_a_recipe_configure_refuses_is_reported_and_the_build_goes_on(rt):
    give(rt, "assembling-machine-1", 2)
    plan(rt, entities=[{"name": "assembling-machine-1", "x": 4.5, "y": 2.5,
                        "recipe": "electronic-circuit"},             # not researched
                       {"name": "assembling-machine-1", "x": 8.5, "y": 2.5,
                        "recipe": "iron-gear-wheel"}])
    rt.run_ticks(5)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    assert len(r["built"]) == 2
    (f,) = r["recipes_failed"]
    assert f["index"] == 1 and f["recipe"] == "electronic-circuit"
    assert f["reason"] == "recipe_unavailable" and f["detail"]
    assert [x["index"] for x in r["recipes_set"]] == [2]
    assert assembler_at(rt, 4.5, 2.5).recipe is None


def test_built_machine_without_its_recipe_is_configured_not_skipped(rt):
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=4.5, y=2.5,
                  unit_number=80, half=1.2)
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=30.5, y=2.5,
                  unit_number=81, half=1.2, recipe="iron-gear-wheel")
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=40.5, y=2.5,
                  unit_number=82, half=1.2)
    tick = rt.game.tick
    plan(rt, entities=[{"name": "assembling-machine-1", "x": 4.5, "y": 2.5,
                        "recipe": "iron-gear-wheel"},
                       {"name": "assembling-machine-1", "x": 30.5, "y": 2.5,
                        "recipe": "iron-gear-wheel"},
                       {"name": "assembling-machine-1", "x": 40.5, "y": 2.5,
                        "recipe": "iron-gear-wheel"}])     # no machine held: none needed
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    r = s["report"]
    assert lst(r["built"]) == [] and [x["index"] for x in r["skipped"]] == [2]
    assert sorted((x["index"], x["unit_number"]) for x in r["recipes_set"]) == [(1, 80), (3, 82)]
    assert len(r["walks"]) == 1 and r["walked"] > 20      # walked within reach of the far one
    assert assembler_at(rt, 40.5, 2.5).recipe == "iron-gear-wheel"
    assert len(rt.world.creates) == 0 and rt.game.tick > tick


@pytest.mark.parametrize("entity, says", [
    ({"name": "stone-furnace", "x": 1, "y": 1, "recipe": "iron-plate"}, "recipe is for assembling"),
    ({"name": "assembling-machine-1", "x": 1, "y": 1, "recipe": "unobtainium"}, "unknown recipe"),
    ({"name": "assembling-machine-1", "x": 1, "y": 1, "recipe": 5}, "unknown recipe"),
])
def test_bad_recipe_entries_change_nothing(rt, entity, says):
    give(rt, "assembling-machine-1", 1)
    give(rt, "stone-furnace", 1)
    out = plan(rt, entities=[entity])
    assert out["ok"] is False and out["error"] == "bad_args" and says in out["detail"], out
    assert len(rt.world.creates) == 0


def test_skip_built_must_be_a_boolean(rt):
    out = plan(rt, entities=BLOCK[2:3], skip_built="no")
    assert out["error"] == "bad_args" and "skip_built" in out["detail"]
