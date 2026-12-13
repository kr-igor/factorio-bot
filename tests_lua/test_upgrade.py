"""actions/upgrade.lua against the fake world: refusals before anything moves, nearest-first
fast-replace through place.lua (same position and direction, old items back), running out of
items, skip and continue, 5 failures in a row, max, walking to far buildings, cancel."""
import pytest

AREA = {"x1": -20, "y1": -20, "x2": 20, "y2": 20}


def up(rt, cid="u", **over):
    args = {**AREA, "from": "inserter", "to": "fast-inserter", **over}
    return rt.act(cid, "upgrade", args)


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def inserter(rt, x, y, unit, d=0, name="inserter"):
    return rt.add_entity(name=name, type="inserter", x=x, y=y, unit_number=unit, half=0.15,
                         direction=d)


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def names(rt):
    es = rt.world.entities
    return sorted((es[i].name, es[i].position.x, es[i].direction)
                  for i in range(1, len(es) + 1) if es[i].valid and es[i].type == "inserter")


def drive(rt, max_ticks=3000):
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break


def test_six_inserters_become_fast_with_the_same_direction(rt):
    dirs = (0, 4, 8, 12, 4, 0)
    for i, d in enumerate(dirs):
        inserter(rt, 2.5 + i, 0.5, 100 + i, d)
    give(rt, "fast-inserter", 6)
    up(rt)
    drive(rt)
    s = rt.status("u")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["replaced"] == 6 and r["remaining_in_area"] == 0
    assert not r["skipped"] and "needed_items" not in r
    assert names(rt) == sorted(("fast-inserter", 2.5 + i, d) for i, d in enumerate(dirs))
    assert count(rt, "inserter") == 6 and count(rt, "fast-inserter") == 0


@pytest.mark.parametrize("over,why", [
    ({"to": "transport-belt"}, "not a fast-replace"),
    ({"to": "assembling-machine-2", "from": "assembling-machine-1"}, "not unlocked"),
    ({"x2": 100}, "at most 64"),
    ({"to": "inserter"}, "same entity"),
    ({"from": "no-such"}, "unknown entity"),
    ({"from": "underground-belt", "to": "transport-belt"}, "underground"),
    ({"max": 0}, "max"),
    ({"x1": 30}, "x2 must be greater"),
])
def test_refusals_change_nothing(rt, over, why):
    inserter(rt, 3.5, 0.5, 100)
    give(rt, "fast-inserter", 2)
    r = up(rt, **over)
    assert r["ok"] is False and r["error"] == "bad_args" and why in r["detail"], r
    assert names(rt) == [("inserter", 3.5, 0)] and count(rt, "fast-inserter") == 2


def test_an_item_in_hand_unlocks_the_tier(rt):
    give(rt, "assembling-machine-2", 1)
    rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=5.5, y=0.5,
                  unit_number=101, half=1.4)
    up(rt, **{"from": "assembling-machine-1", "to": "assembling-machine-2"})
    drive(rt)
    s = rt.status("u")
    assert s["status"] == "finished" and s["report"]["replaced"] == 1, s


def test_nearest_first(rt):
    for i, x in enumerate((8, 2, 5)):
        inserter(rt, x + 0.5, 0.5, 100 + i)
    give(rt, "fast-inserter", 3)
    up(rt)
    drive(rt)
    cr = rt.world.creates
    placed = [cr[i].position.x for i in range(1, len(cr) + 1)]
    assert placed == [2.5, 5.5, 8.5]


def test_max_stops_early(rt):
    for i in range(4):
        inserter(rt, 2.5 + i, 0.5, 100 + i)
    give(rt, "fast-inserter", 4)
    up(rt, max=2)
    drive(rt)
    s = rt.status("u")
    assert s["status"] == "finished" and s["report"]["replaced"] == 2
    assert s["report"]["remaining_in_area"] == 2 and count(rt, "fast-inserter") == 2


def test_running_out_reports_how_many_more_are_needed(rt):
    for i in range(5):
        inserter(rt, 2.5 + i, 0.5, 100 + i)
    give(rt, "fast-inserter", 3)
    up(rt)
    drive(rt)
    s = rt.status("u")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    r = s["report"]
    assert r["replaced"] == 3 and r["remaining_in_area"] == 2
    assert r["needed_items"] == {"fast-inserter": 2}


def test_a_failure_is_skipped_and_the_rest_goes_on(rt):
    for i in range(4):
        inserter(rt, 2.5 + i, 0.5, 100 + i)
    give(rt, "fast-inserter", 4)
    rt.world.cannot_place_at = rt.lua.table_from({"3.5,0.5": True})
    up(rt)
    drive(rt)
    s = rt.status("u")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["replaced"] == 3 and r["remaining_in_area"] == 1
    assert [k["unit_number"] for k in r["skipped"]] == [101]
    assert r["skipped"][0]["reason"] == "cannot_place"


def test_five_failures_in_a_row_stop_it(rt):
    for i in range(7):
        inserter(rt, 2.5 + i, 0.5, 100 + i)
    give(rt, "fast-inserter", 7)
    rt.world.cannot_place = True
    up(rt)
    drive(rt)
    s = rt.status("u")
    assert (s["status"], s["reason"]) == ("blocked", "too_many_failures"), s
    assert len(s["report"]["skipped"]) == 5 and s["report"]["remaining_in_area"] == 7


def test_walks_to_a_far_inserter(rt):
    inserter(rt, 40.5, 0.5, 100)
    give(rt, "fast-inserter", 1)
    up(rt, x1=30, x2=50)
    drive(rt)
    s = rt.status("u")
    assert s["status"] == "finished" and s["report"]["replaced"] == 1, s
    assert s["report"]["walked_tiles"] > 20


def test_cancel_stops_it_and_keeps_what_was_done(rt):
    for i in range(3):
        inserter(rt, 40.5 + i, 0.5, 100 + i)
    give(rt, "fast-inserter", 3)
    up(rt, x1=30, x2=60)
    rt.run_ticks(2)
    rt.invoke("ap_cancel", {"command_id": "u"})
    s = rt.status("u")
    assert s["status"] == "interrupted", s
    assert count(rt, "fast-inserter") == 3
