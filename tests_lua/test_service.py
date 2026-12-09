"""actions/service.lua against the fake world: many of the character's own buildings filled and
emptied on one walked route, with walk.lua's steps to each stance and transfer.lua's insert /
take for one target per game tick; every target checked before anything moves; character plus
buildings conserved."""
import pytest


def svc(rt, cid="sv", **args):
    return rt.act(cid, "service", args)


def drive(rt, max_ticks=5000, fail_paths=0, each_tick=None):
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
        if each_tick:
            each_tick()


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items() if v}


def ent_items(e):
    out = {}
    for i in range(1, len(e.inventories) + 1):
        for k, v in e.inventories[i]["items"].items():
            out[k] = out.get(k, 0) + int(v)
    return out


def total(rt, ents):
    out = dict(inv(rt))
    for e in ents:
        for k, v in ent_items(e).items():
            out[k] = out.get(k, 0) + v
    return {k: v for k, v in out.items() if v}


def furnace(rt, x, y=0, unit=70, inventories=None):
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=inventories or [])


def drill(rt, x, y=0, unit=90):
    return rt.add_entity(name="burner-mining-drill", type="mining-drill", x=x, y=y,
                         unit_number=unit, half=0.7)


def chest(rt, x, y=0, unit=95, inventories=None):
    return rt.add_entity(name="wooden-chest", type="container", x=x, y=y, unit_number=unit,
                         half=0.35, inventories=inventories or [])


def column(rt, n=10, x=3, unit=70, pitch=2):
    return [furnace(rt, x, y * pitch, unit=unit + y) for y in range(n)]


def fuel(e):
    return int(e.inventories[1]["items"]["coal"] or 0)


# ------------------------------------------------------------------ route and stances

def test_ten_furnaces_in_a_column_two_stances_all_fuelled(rt):
    give(rt, coal=100)
    fs = column(rt)
    before = total(rt, fs)
    svc(rt, targets=[f.unit_number for f in fs], insert={"coal": {"upto": 5}})
    drive(rt)
    s = rt.status("sv")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["stances"] == 2, r
    assert [fuel(f) for f in fs] == [5] * 10
    assert r["moved_in"] == {"coal": 50} and r["served"] == 10 and r["skipped"] == 0
    assert r["transfers"] == 10 and r["ticks"] >= 10
    assert inv(rt) == {"coal": 50} and total(rt, fs) == before
    assert len(r["per_target"]) == 10 and r["per_target"][0][2] == {"coal": 5}
    assert r["remaining"] in ([], {}) and r["walked"] > 5
    assert rt.game.tick_paused is True and rt.character.walking_state["walking"] is False


def test_an_area_resolves_the_forces_buildings_with_an_inventory(rt):
    give(rt, coal=40)
    fs = [furnace(rt, 3, 0, unit=70), furnace(rt, 5, 0, unit=71)]
    d = drill(rt, 4, 3, unit=72)
    rt.add_tree(4, -3)
    rt.add_entity(name="small-electric-pole", type="electric-pole", x=6, y=3, unit_number=73,
                  half=0.2)
    svc(rt, targets={"area": {"x1": 0, "y1": -5, "x2": 8, "y2": 5}},
        insert={"coal": {"upto": 5}})
    drive(rt)
    s = rt.status("sv")
    assert s["status"] == "finished", s
    assert s["report"]["targets"] == 3 and s["report"]["moved_in"] == {"coal": 15}
    assert [fuel(f) for f in fs] == [5, 5] and ent_items(d) == {"coal": 5}


def test_area_names_filter_and_empty_area(rt):
    give(rt, coal=40)
    furnace(rt, 3, 0, unit=70)
    d = drill(rt, 4, 3, unit=72)
    svc(rt, targets={"area": {"x1": 0, "y1": -5, "x2": 8, "y2": 5},
                     "names": ["burner-mining-drill"]}, insert={"coal": 3})
    drive(rt)
    s = rt.status("sv")
    assert s["report"]["targets"] == 1 and ent_items(d) == {"coal": 3}, s
    r = svc(rt, "e", targets={"area": {"x1": 50, "y1": 50, "x2": 60, "y2": 60}},
            insert={"coal": 3})
    assert r["ok"] is False and "no building" in r["detail"], r


def test_order_given_keeps_the_list_order_one_stance_each(rt):
    give(rt, coal=30)
    a, b, c = furnace(rt, 40, unit=70), furnace(rt, 3, unit=71), furnace(rt, -30, unit=72)
    svc(rt, targets=[70, 71, 72], insert={"coal": 2}, order="given")
    drive(rt)
    r = rt.status("sv")["report"]
    assert [p[0] for p in r["per_target"]] == [70, 71, 72] and r["stances"] == 3, r
    svc(rt, "route", targets=[70, 71, 72], insert={"coal": 1})
    drive(rt)
    r = rt.status("route")["report"]
    # route: nearest first from where the character stands now (beside the last one)
    assert r["per_target"][0][0] == 72, r


# ------------------------------------------------------------------ what moves

def test_upto_tops_up_and_skips_what_already_holds_enough(rt):
    give(rt, coal=20)
    low = furnace(rt, 3, 0, unit=70, inventories=[{"coal": 3}])
    full = furnace(rt, -3, 0, unit=71, inventories=[{"coal": 7}])
    svc(rt, targets=[70, 71], insert={"coal": {"upto": 5}})
    drive(rt)
    r = rt.status("sv")["report"]
    assert fuel(low) == 5 and fuel(full) == 7 and inv(rt) == {"coal": 18}
    assert r["transfers"] == 1 and r["served"] == 2, r
    reasons = {p[0]: (p[3] if len(p) > 3 else None) for p in r["per_target"]}
    assert reasons == {70: None, 71: "nothing_needed"}


def test_far_targets_needing_nothing_are_not_walked_to(rt):
    give(rt, coal=20)
    furnace(rt, 40, 0, unit=70, inventories=[{"coal": 9}])
    svc(rt, targets=[70], insert={"coal": {"upto": 5}})
    drive(rt)
    s = rt.status("sv")
    assert s["status"] == "finished" and s["report"]["walked"] == 0, s
    assert len(rt.path_requests()) == 0


def test_fill_offers_one_stack_the_building_keeps_what_fits(rt):
    give(rt, coal=120)
    f = furnace(rt, 3, 0, unit=70, inventories=[{"coal": 30}])
    c = chest(rt, -3, 0, unit=95)
    svc(rt, targets=[70, 95], insert={"coal": "fill"})
    drive(rt)
    r = rt.status("sv")["report"]
    assert fuel(f) == 50 and ent_items(c) == {"coal": 50}, r
    assert r["moved_in"] == {"coal": 70} and inv(rt) == {"coal": 50}


def test_keep_is_never_spent(rt):
    give(rt, coal=12)
    fs = [furnace(rt, 3, y, unit=70 + i) for i, y in enumerate((0, 2, 4))]
    svc(rt, targets=[70, 71, 72], insert={"coal": 5}, keep={"coal": 5})
    drive(rt)
    s = rt.status("sv")
    r = s["report"]
    assert inv(rt) == {"coal": 5}, s
    assert sorted(fuel(f) for f in fs) == [0, 2, 5]
    assert r["stopped"] == "out_of_item" and s["status"] == "finished"


def test_on_short_skip_goes_on_with_the_other_items(rt):
    give(rt, coal=5, iron_ore=40)
    fs = [furnace(rt, 3, y, unit=70 + i) for i, y in enumerate((0, 2, 4))]
    svc(rt, targets=[70, 71, 72], insert={"coal": 5, "iron-ore": 10})
    drive(rt)
    s = rt.status("sv")
    r = s["report"]
    assert s["status"] == "finished" and "stopped" not in r, s
    assert r["moved_in"] == {"coal": 5, "iron-ore": 30}
    assert sorted(fuel(f) for f in fs) == [0, 0, 5]
    assert all(int(f.inventories[2]["items"]["iron-ore"]) == 10 for f in fs)
    assert sum(1 for p in r["per_target"] if len(p) > 3 and p[3] == "out_of_item") == 2


def test_on_short_stop_ends_the_command(rt):
    give(rt, coal=5, iron_ore=40)
    fs = [furnace(rt, 3, y, unit=70 + i) for i, y in enumerate((0, 2, 4))]
    svc(rt, targets=[70, 71, 72], insert={"coal": 5, "iron-ore": 10}, on_short="stop")
    drive(rt)
    s = rt.status("sv")
    r = s["report"]
    assert s["status"] == "finished" and r["stopped"] == "out_of_item", s
    assert len(r["remaining"]) == 2 and inv(rt) == {"iron-ore": 30}
    # nothing held at all: blocked, nothing moved
    svc(rt, "b", targets=[70, 71, 72], insert={"wood": 5}, on_short="stop")
    drive(rt)
    s = rt.status("b")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_item"), s


def test_take_collects_the_output_and_stops_when_the_inventory_is_full(rt):
    fs = [furnace(rt, 3, y, unit=70 + i, inventories=[{}, {}, {"iron-plate": 30}])
          for i, y in enumerate((0, 2, 4))]
    before = total(rt, fs)
    svc(rt, targets=[70, 71, 72], take={"items": ["iron-plate"]})
    drive(rt)
    r = rt.status("sv")["report"]
    assert r["moved_out"] == {"iron-plate": 90} and inv(rt) == {"iron-plate": 90}, r
    assert all(p[2] == {"iron-plate": -30} for p in r["per_target"])
    assert total(rt, fs) == before
    # a nearly full character: the first take fills it, the command stops
    for f in fs:
        f.inventories[3]["items"]["iron-plate"] = 30
    rt.character.inventory.slots = 1  # 90 plates in one slot of 100: room for 10
    svc(rt, "full", targets=[70, 71, 72], take={"items": "all"})
    drive(rt)
    s = rt.status("full")
    assert s["status"] == "finished" and s["report"]["stopped"] == "inventory_full", s
    assert s["report"]["moved_out"] == {"iron-plate": 10} and len(s["report"]["remaining"]) == 3
    svc(rt, "full2", targets=[70, 71, 72], take={"items": "all"})
    drive(rt)
    s = rt.status("full2")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s


def test_take_from_empty_buildings_moves_nothing_and_is_not_a_refusal(rt):
    furnace(rt, 3, 0, unit=70)
    svc(rt, targets=[70], take={"items": "all"})
    drive(rt)
    s = rt.status("sv")
    assert s["status"] == "finished" and s["report"]["served"] == 1, s


def test_a_refused_target_leaves_the_others_served(rt):
    give(rt, iron_ore=40)
    full = furnace(rt, 3, 0, unit=70, inventories=[{}, {"iron-ore": 50}])
    ok = furnace(rt, 3, 2, unit=71)
    before = total(rt, [full, ok])
    svc(rt, targets=[70, 71], insert={"iron-ore": 10})
    drive(rt)
    s = rt.status("sv")
    r = s["report"]
    assert s["status"] == "finished", s
    assert r["served"] == 1 and r["skipped"] == 1 and r["skipped_by"] == {"not_accepted": 1}
    assert int(ok.inventories[2]["items"]["iron-ore"]) == 10
    assert total(rt, [full, ok]) == before


def test_one_transfer_per_tick(rt):
    give(rt, coal=100, iron_ore=100)
    fs = [furnace(rt, 3, y, unit=70 + i) for i, y in enumerate((0, 2, 4, 6))]
    seen = []

    def watch():
        seen.append((int(rt.game.tick), tuple(sorted(ent_items(f).items()) for f in fs)))

    svc(rt, targets=[f.unit_number for f in fs], insert={"coal": 3, "iron-ore": 4})
    drive(rt, each_tick=watch)
    r = rt.status("sv")["report"]
    assert r["transfers"] == 8 and r["ticks"] >= 8, r
    changes = [sum(1 for a, b in zip(p[1], q[1]) for _ in [0] if a != b)
               for p, q in zip(seen, seen[1:])]
    assert max(changes) <= 1  # at most one building changed per tick
    assert all(len(dict(x)) == 2 for x in seen[-1][1])


def test_conservation_over_insert_and_take(rt):
    give(rt, coal=30, iron_ore=30)
    fs = [furnace(rt, 3, y, unit=70 + i, inventories=[{}, {}, {"iron-plate": 7}])
          for i, y in enumerate((0, 2, 4))]
    before = total(rt, fs)
    svc(rt, targets=[70, 71, 72], insert={"coal": 4, "iron-ore": {"upto": 9}},
        take={"items": ["iron-plate"]})
    drive(rt)
    s = rt.status("sv")
    assert s["status"] == "finished", s
    assert total(rt, fs) == before
    assert s["report"]["moved_in"] == {"coal": 12, "iron-ore": 27}
    assert s["report"]["moved_out"] == {"iron-plate": 21}


# ------------------------------------------------------------------ stops and refusals

def test_gone_target(rt):
    give(rt, coal=20)
    furnace(rt, 3, 0, unit=70)
    far = furnace(rt, 30, 0, unit=71)
    svc(rt, targets=[70, 71], insert={"coal": 2})
    rt.run_ticks(3)
    far.valid = False
    drive(rt)
    s = rt.status("sv")
    r = s["report"]
    assert s["status"] == "finished" and r["skipped_by"] == {"gone": 1}, s


def test_unreachable_stance_is_skipped_and_the_rest_served(rt):
    give(rt, coal=20)
    near = furnace(rt, 3, 0, unit=70)
    far = furnace(rt, 30, 0, unit=71)
    svc(rt, targets=[70, 71], insert={"coal": 2})
    drive(rt, fail_paths=1)
    s = rt.status("sv")
    r = s["report"]
    assert s["status"] == "finished" and r["skipped_by"] == {"unreachable": 1}, s
    assert fuel(near) == 2 and fuel(far) == 0


def test_nothing_reachable_is_blocked(rt):
    give(rt, coal=20)
    furnace(rt, 30, 0, unit=71)
    svc(rt, targets=[71], insert={"coal": 2})
    drive(rt, fail_paths=1)
    s = rt.status("sv")
    assert (s["status"], s["reason"]) == ("blocked", "unreachable"), s


def test_damage_interrupts_what_moved_stays_moved(rt):
    give(rt, coal=20)
    near = furnace(rt, 3, 0, unit=70)
    furnace(rt, 30, 0, unit=71)
    svc(rt, targets=[70, 71], insert={"coal": 2})
    for _ in range(20):
        reqs = rt.path_requests()
        if reqs:
            g = reqs[-1].params.goal
            rt.path_found([(g.x, g.y)])
            break
        rt.run_ticks(1)
    rt.run_ticks(5)
    rt.damage_character()
    s = rt.status("sv")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged"), s
    assert fuel(near) == 2 and s["report"]["remaining"] == [71]
    assert rt.character.walking_state["walking"] is False


@pytest.mark.parametrize("args,why", [
    ({"targets": [70], "insert": {}}, "insert and / or take"),
    ({"targets": [70]}, "insert and / or take"),
    ({"targets": [], "insert": {"coal": 1}}, "at least one"),
    ({"targets": [70, 70], "insert": {"coal": 1}}, "twice"),
    ({"targets": [70, 1.5], "insert": {"coal": 1}}, "targets[2]"),
    ({"targets": [70, 999], "insert": {"coal": 1}}, "no building"),
    ({"targets": list(range(1, 502)), "insert": {"coal": 1}}, "at most 500"),
    ({"targets": [70], "insert": {"coal": 0}}, "positive integer"),
    ({"targets": [70], "insert": {"no-such-item": 1}}, "not a known item"),
    ({"targets": [70], "insert": {"coal": {"upto": -1}}}, "upto"),
    ({"targets": [70], "insert": {"coal": "lots"}}, "fill"),
    ({"targets": [70], "take": {"items": []}}, "take.items"),
    ({"targets": [70], "take": {"items": "all", "inventory": "pocket"}}, "inventory"),
    ({"targets": [70], "insert": {"coal": 1}, "keep": {"coal": -1}}, "keep.coal"),
    ({"targets": [70], "insert": {"coal": 1}, "on_short": "panic"}, "on_short"),
    ({"targets": [70], "insert": {"coal": 1}, "order": "random"}, "order"),
    ({"targets": [90], "take": {"items": "all"}}, "no output, chest or ammo"),
    ({"targets": {"area": {"x1": 0, "y1": 0, "x2": 300, "y2": 5}}, "insert": {"coal": 1}},
     "256"),
    ({"targets": {"area": {"x1": 5, "y1": 0, "x2": 0, "y2": 5}}, "insert": {"coal": 1}},
     "greater"),
])
def test_bad_args_change_nothing(rt, args, why):
    give(rt, coal=10)
    furnace(rt, 3, 0, unit=70)
    drill(rt, -3, 0, unit=90)
    r = svc(rt, **args)
    assert r["ok"] is False and r["error"] == "bad_args" and why in r["detail"], r
    assert inv(rt) == {"coal": 10} and rt.game.tick_paused is True


def test_a_tree_in_the_list_is_bad_args(rt):
    furnace(rt, 3, unit=70)
    rt.add_entity(name="tree-01", type="tree", x=2, y=2, unit_number=96, half=0.4)
    r = svc(rt, targets=[70, 96], insert={"coal": 1})
    assert r["ok"] is False and "targets[2]" in r["detail"], r


# ------------------------------------------------------------------ turrets (ammo)

def test_upto_tops_turrets_up_with_magazines(rt):
    give(rt, firearm_magazine=100)
    low = rt.add_entity(name="gun-turret", type="ammo-turret", x=3, y=0, unit_number=60,
                        half=0.9, inventories=[{"firearm-magazine": 5}])
    ok = rt.add_entity(name="gun-turret", type="ammo-turret", x=-3, y=0, unit_number=61,
                       half=0.9, inventories=[{"firearm-magazine": 25}])
    before = total(rt, [low, ok])
    svc(rt, targets=[60, 61], insert={"firearm-magazine": {"upto": 20}})
    drive(rt)
    r = rt.status("sv")["report"]
    assert ent_items(low) == {"firearm-magazine": 20}, r
    assert ent_items(ok) == {"firearm-magazine": 25}
    assert r["moved_in"] == {"firearm-magazine": 15} and total(rt, [low, ok]) == before
    # take from turrets: their default inventory is the ammo
    svc(rt, "sv2", targets=[60, 61], take={"items": "all"})
    drive(rt)
    r = rt.status("sv2")["report"]
    assert r["moved_out"] == {"firearm-magazine": 45}, r
    assert ent_items(low) == {} and ent_items(ok) == {} and total(rt, [low, ok]) == before
