"""actions/mine_area.lua against the fake world: the trees and rocks of a rectangle that the
force can see, nearest first, each with walk.lua's steps (when out of reach) and mine.lua's
steps; stops on a full inventory, skips what it can't reach, reports partial work."""
import json

from conftest import RT


def area(rt, cid="ma", **args):
    return rt.act(cid, "mine_area", args)


def drive(rt, max_ticks=5000, fail_paths=0):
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


def rock(rt, x, y):
    return rt.add_entity(name="big-rock", type="simple-entity", x=x, y=y, half=0.75)


def neutral_tree(rt, x, y):
    """A tree as the game has it: force neutral (not the character's: the map decides what the
    force sees of it)."""
    return rt.add_entity(name="tree-01", type="tree", x=x, y=y, half=0.9,
                         force=rt.lua.table_from({"name": "neutral"}))


def count(rt, name):
    return int(rt.character.inventory.get_item_count(name))


def test_trees_and_rocks_nearest_first_with_walking(rt):
    rt.character.reach_distance = 2.7
    near, far = rt.add_tree(2, 0), rt.add_tree(9, 0)
    r1 = rock(rt, 5, 3)
    rt.add_tree(30, 30)  # outside the area: stays
    area(rt, x1=-1, y1=-2, x2=12, y2=5)
    gone_order = []
    answered = 0
    for _ in range(3000):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        alive = {id(e): e for e in (near, r1, far) if e.valid}
        if rt.run_ticks(1) == 0:
            break
        for e in (near, r1, far):
            if id(e) in alive and not e.valid:
                gone_order.append(e.name + str(e.position.x))
    s = rt.status("ma")
    assert s["status"] == "finished", s
    r = s["report"]
    assert gone_order == ["tree-012", "big-rock5", "tree-019"]
    assert r["targets"] == 3 and r["mined"] == {"trees": 2, "rocks": 1}
    assert r["gained"] == {"wood": 8, "stone": 20}
    assert count(rt, "wood") == 8 and count(rt, "stone") == 20
    assert r["remaining"]["count"] == 0 and r["gone"] == 0 and r["walks"] >= 1
    assert rt.game.tick_paused is True and rt.character.mining_state["mining"] is False
    assert rt.character.walking_state["walking"] is False


def test_kinds_rocks_only(rt):
    t = rt.add_tree(2, 0)
    r1 = rock(rt, 0, 2)
    area(rt, x1=-4, y1=-4, x2=4, y2=4, kinds=["rocks"])
    drive(rt)
    s = rt.status("ma")
    assert s["status"] == "finished" and s["report"]["mined"] == {"trees": 0, "rocks": 1}
    assert t.valid is True and r1.valid is False


def test_what_the_map_does_not_show_is_not_a_target(rt):
    """A tree in an uncharted chunk is neither mined nor named: only the count of uncharted
    chunks says the area reaches beyond the map."""
    neutral_tree(rt, 2, 0)
    hidden = neutral_tree(rt, 40, 0)
    rt.world.uncharted["1,0"] = True
    area(rt, x1=-4, y1=-4, x2=44, y2=4)
    drive(rt)
    s = rt.status("ma")
    r = s["report"]
    assert s["status"] == "finished" and r["targets"] == 1 and r["mined"]["trees"] == 1
    assert r["uncharted_chunks"] == 1 and hidden.valid is True
    assert "40" not in json.dumps(r["remaining"]) and r["remaining"]["count"] == 0


def test_nothing_there_finishes_at_once(rt):
    area(rt, x1=50, y1=50, x2=60, y2=60)
    s = rt.status("ma")
    assert s["status"] == "finished" and s["report"]["targets"] == 0
    assert s["report"]["ticks"] == 0 and rt.game.tick_paused is True


def test_bad_args_change_nothing(rt):
    rt.add_tree(2, 0)
    for args in ({"x1": 0, "y1": 0, "x2": 0, "y2": 5},
                 {"x1": 0, "y1": 0, "x2": 200, "y2": 5},
                 {"x1": 0, "y1": 0, "x2": 5},
                 {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": ["ore"]},
                 {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": []}):
        r = area(rt, **args)
        assert r["ok"] is False and r["error"] == "bad_args", (args, r)
    assert rt.wood() == 0 and rt.character.writes.mining == 0


def test_too_many_targets_is_bad_args(rt):
    for i in range(501):
        rt.add_tree(1 + (i % 50) * 1.0, 1 + (i // 50) * 1.0, half=0.3)
    r = area(rt, x1=0, y1=0, x2=60, y2=20)
    assert r["ok"] is False and "501" in r["detail"] and "at most 500" in r["detail"]


def test_inventory_full_stops_before_mining(rt):
    rt.character.inventory.slots = 1
    rt.character.inventory.insert(rt.lua.table_from({"name": "coal", "count": 50}))
    t = rt.add_tree(2, 0)
    area(rt, x1=-4, y1=-4, x2=4, y2=4)
    assert rt.run_ticks(10) == 1  # checked on the first tick, before any mining
    s = rt.status("ma")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    r = s["report"]
    assert r["slots_free"] == 0 and r["slots_needed"] == 1 and r["remaining"]["count"] == 1
    assert t.valid is True and rt.character.writes.mining == 0


def test_inventory_fills_midway_partial_work_reported(rt):
    """Room for one tree's wood only: the first is mined, then blocked inventory_full with the
    second left in remaining."""
    rt.character.inventory.slots = 1
    rt.character.inventory.insert(rt.lua.table_from({"name": "wood", "count": 96}))
    rt.add_tree(2, 0)
    second = rt.add_tree(-2, 0)
    area(rt, x1=-4, y1=-4, x2=4, y2=4)
    drive(rt)
    s = rt.status("ma")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    r = s["report"]
    assert r["mined"]["trees"] == 1 and r["gained"] == {"wood": 4} and count(rt, "wood") == 100
    assert r["remaining"]["count"] == 1 and second.valid is True


def test_unreachable_target_is_skipped_and_reported(rt):
    rt.character.reach_distance = 2.7
    rt.add_tree(2, 0)
    far = rt.add_tree(10, 0)
    area(rt, x1=-4, y1=-4, x2=12, y2=4)
    drive(rt, fail_paths=1)  # the walk to the far tree finds no path
    s = rt.status("ma")
    assert (s["status"], s["reason"]) == ("blocked", "unreachable"), s
    r = s["report"]
    assert r["mined"]["trees"] == 1 and far.valid is True
    assert r["unreached_count"] == 1 and r["unreached"][0]["position"] == {"x": 10, "y": 0}
    assert r["unreached"][0]["reason"] == "no_path"
    assert r["remaining"]["count"] == 1


def test_gives_up_after_five_unreachable_in_a_row(rt):
    rt.character.reach_distance = 2.7
    for x in range(10, 17):
        rt.add_tree(x, 0, half=0.3)
    area(rt, x1=8, y1=-2, x2=18, y2=2)
    drive(rt, fail_paths=100)
    s = rt.status("ma")
    assert (s["status"], s["reason"]) == ("blocked", "unreachable")
    assert s["report"]["unreached_count"] == 5 and s["report"]["remaining"]["count"] == 7


def test_yield_and_continue_resume_where_it_stopped(rt):
    for x, y in ((2, 0), (0, 2), (-2, 0)):
        rt.add_tree(x, y)
    area(rt, x1=-4, y1=-4, x2=4, y2=4)
    rt.run_ticks(45)  # one tree and a half
    y = rt.invoke("ap_yield", {"command_id": "ma"})
    assert y["status"] == "yielded" and rt.run_ticks(10) == 0
    assert y["report"]["mined"]["trees"] == 1 and y["report"]["current"] is not None
    rt.invoke("ap_continue", {"command_id": "ma"})
    rt.run_ticks(500)
    s = rt.status("ma")
    assert s["status"] == "finished" and s["report"]["mined"]["trees"] == 3
    assert rt.wood() == 12


def test_damage_interrupts_and_stops_mining(rt):
    rt.add_tree(2, 0)
    rt.add_tree(-2, 0)
    area(rt, x1=-4, y1=-4, x2=4, y2=4)
    rt.run_ticks(40)
    rt.damage_character()
    s = rt.status("ma")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert s["report"]["mined"]["trees"] == 1 and s["report"]["gained"] == {"wood": 4}
    assert rt.character.mining_state["mining"] is False and rt.game.tick_paused is True


def test_a_tree_gone_meanwhile_counts_gone(rt):
    rt.add_tree(2, 0)
    other = rt.add_tree(-3, 0)
    area(rt, x1=-4, y1=-4, x2=4, y2=4)
    rt.run_ticks(5)
    other.valid = False  # someone else took it
    drive(rt)
    s = rt.status("ma")
    assert s["status"] == "finished" and s["report"]["gone"] == 1
    assert s["report"]["mined"]["trees"] == 1


def test_a_run_without_a_charted_map_mines_nothing():
    rt = RT()
    t = neutral_tree(rt, 2, 0)
    rt.world.uncharted["0,0"] = True
    rt.act("ma", "mine_area", {"x1": -4, "y1": -4, "x2": 4, "y2": 4})
    s = rt.status("ma")
    assert s["status"] == "finished" and s["report"]["targets"] == 0
    assert s["report"]["uncharted_chunks"] == 1 and rt.wood() == 0 and t.valid is True
