"""actions/pickup_many.lua against the fake world: a list of the character's own buildings, all
checked before anything moves, picked up nearest first with walk.lua's and pickup.lua's steps;
the first failure stops it with picked / remaining / failed reported."""


def many(rt, units, cid="pm"):
    return rt.act(cid, "pickup_many", {"unit_numbers": units})


def drive(rt, max_ticks=3000, fail_paths=0):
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


def furnace(rt, x, y=0, unit=70, inventories=None):
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=inventories or [])


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items() if v}


def test_three_furnaces_nearest_first_walking_to_the_far_one(rt):
    a = furnace(rt, 20, unit=72, inventories=[{"coal": 2}])
    b = furnace(rt, 3, unit=70, inventories=[{"coal": 5}, {"iron-ore": 4}])
    c = furnace(rt, -4, unit=71)
    many(rt, [72, 70, 71])
    drive(rt)
    s = rt.status("pm")
    assert s["status"] == "finished", s
    r = s["report"]
    assert [p["unit_number"] for p in r["picked"]] == [70, 71, 72]  # nearest first
    assert r["gained"] == {"stone-furnace": 3, "coal": 7, "iron-ore": 4}
    assert inv(rt) == {"stone-furnace": 3, "coal": 7, "iron-ore": 4}
    assert r["remaining"] == {} or r["remaining"] == []
    assert r["walks"] >= 1 and r["walked"] > 5 and r["total"] == 3
    assert not (a.valid or b.valid or c.valid)
    assert rt.character.mining_state["mining"] is False and rt.game.tick_paused is True


def test_the_list_is_checked_before_anything_moves(rt):
    furnace(rt, 3, unit=70)
    rt.add_tree(2, 2)
    for units, why in (([], "required"), ([70, 70], "twice"), ([70, 1.5], "positive integer"),
                       ([70, 999], "no building"), (list(range(1, 202)), "at most 200")):
        r = many(rt, units)
        assert r["ok"] is False and r["error"] == "bad_args" and why in r["detail"], r
    assert rt.character.writes.mining == 0 and inv(rt) == {}


def test_a_tree_in_the_list_is_bad_args(rt):
    furnace(rt, 3, unit=70)
    rt.add_entity(name="tree-01", type="tree", x=2, y=2, unit_number=95, half=0.4)
    r = many(rt, [70, 95])
    assert r["ok"] is False and "unit_numbers[2]" in r["detail"] and "mine" in r["detail"]


def test_inventory_full_on_the_second_stops_with_partial_work(rt):
    rt.character.inventory.slots = 2
    rt.character.inventory.insert(rt.lua.table_from({"name": "wood", "count": 100}))
    furnace(rt, 3, unit=70)                                    # 1 slot: fits
    second = furnace(rt, -3, unit=71, inventories=[{"coal": 5}])  # needs 1 more: none left
    many(rt, [70, 71])
    drive(rt)
    s = rt.status("pm")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    r = s["report"]
    assert [p["unit_number"] for p in r["picked"]] == [70]
    assert [p["unit_number"] for p in r["remaining"]] == [71]
    assert r["failed"]["unit_number"] == 71 and r["slots_free"] == 0
    assert second.valid is True and r["gained"] == {"stone-furnace": 1}


def test_no_path_to_one_stops_out_of_reach(rt):
    furnace(rt, 3, unit=70)
    far = furnace(rt, 30, unit=71)
    many(rt, [70, 71])
    drive(rt, fail_paths=5)
    s = rt.status("pm")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach"), s
    r = s["report"]
    assert [p["unit_number"] for p in r["picked"]] == [70] and far.valid is True
    assert r["failed"]["unit_number"] == 71


def test_one_gone_meanwhile_counts_gone(rt):
    furnace(rt, 3, unit=70)
    other = furnace(rt, -4, unit=71)
    many(rt, [70, 71])
    rt.run_ticks(5)
    other.valid = False
    drive(rt)
    s = rt.status("pm")
    assert s["status"] == "finished" and s["report"]["gone"] == 1
    assert [p["unit_number"] for p in s["report"]["picked"]] == [70]


def test_damage_interrupts(rt):
    furnace(rt, 3, unit=70)
    furnace(rt, -3, unit=71)
    many(rt, [70, 71])
    rt.run_ticks(10)
    rt.damage_character()
    s = rt.status("pm")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert rt.character.mining_state["mining"] is False
    assert len(s["report"]["remaining"]) == 2
