"""actions/belt_clear.lua: picking items off a belt line by hand (the F key along the belts), at
a walking pace per belt, only belts in reach, into the main inventory; sums kept."""
from test_contamination import crt  # noqa: F401  (the fixture: chain, carry, belt, link)


def t(rt, d):
    return rt.lua.table_from(d)


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def chain(rt, first, x, y, n, left, right=None):
    g = rt.lua.globals()
    belts = g.chain(first, x, y, n, t(rt, {}))
    for b in belts.values():
        g.carry(b, t(rt, left), t(rt, right or {}))
    return belts


def on_belts(rt, belts):
    out = {}
    for b in belts.values():
        for i in (1, 2):
            for it in b.get_transport_line(i).get_contents().values():
                out[it.name] = out.get(it.name, 0) + int(it.count)
    return out


def clear(rt, cid="bc", **args):
    return rt.act(cid, "belt_clear", args)


def test_clears_the_belts_in_reach_and_counts_the_rest(crt):
    # 20 belts east from x 0.5: the character at (0, 0) reaches the first ten or so
    belts = chain(crt, 100, 0.5, 0.5, 20, {"coal": 2}, {"iron-plate": 1})
    before = on_belts(crt, belts)
    assert clear(crt, unit_number=103)["ok"] is True
    crt.run_ticks(400)
    s = crt.status("bc")
    assert s["status"] == "finished", s
    r = s["report"]
    cleared = r["belts_cleared"]
    assert 5 <= cleared < 20 and r["out_of_reach_belts"] == 20 - cleared
    assert r["removed"] == {"coal": 2 * cleared, "iron-plate": cleared}
    assert r["next_belt"]["x"] == cleared + 0.5 and r["next_belt"]["unit_number"] == 100 + cleared
    # nothing lost: belts + inventory as before
    after = on_belts(crt, belts)
    for k, v in before.items():
        assert after.get(k, 0) + inv(crt).get(k, 0) == v
    # a walking pace: 7 ticks a belt (running speed 0.15)
    assert 7 * cleared <= r["ticks"] <= 7 * cleared + 3


def test_only_the_item_asked_for(crt):
    belts = chain(crt, 100, 0.5, 0.5, 4, {"coal": 2}, {"iron-plate": 1})
    clear(crt, x=1.5, y=0.5, item="coal")
    crt.run_ticks(100)
    s = crt.status("bc")
    assert s["status"] == "finished" and s["report"]["removed"] == {"coal": 8}
    assert on_belts(crt, belts) == {"iron-plate": 4} and inv(crt) == {"coal": 8}


def test_a_full_inventory_stops_with_what_fitted(crt):
    crt.character.inventory.slots = 2
    crt.character.inventory.insert(crt.lua.table_from({"name": "wood", "count": 100}))
    crt.character.inventory.insert(crt.lua.table_from({"name": "coal", "count": 45}))
    belts = chain(crt, 100, 0.5, 0.5, 4, {"coal": 2})
    clear(crt, unit_number=100)
    crt.run_ticks(100)
    s = crt.status("bc")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full")
    assert s["report"]["removed"] == {"coal": 5} and s["report"]["left_on_belts"] == {"coal": 1}
    assert inv(crt)["coal"] == 50 and on_belts(crt, belts) == {"coal": 3}


def test_no_belt_in_reach_is_blocked_with_the_nearest(crt):
    belts = chain(crt, 100, 30.5, 0.5, 3, {"coal": 1})
    clear(crt, unit_number=101)
    s = crt.status("bc")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert s["report"]["out_of_reach_belts"] == 3 and s["report"]["next_belt"]["x"] == 30.5
    assert on_belts(crt, belts) == {"coal": 3} and inv(crt) == {}


def test_an_empty_line_finishes_at_once(crt):
    chain(crt, 100, 0.5, 0.5, 3, {})
    clear(crt, unit_number=100)
    s = crt.status("bc")
    assert s["status"] == "finished" and s["report"]["belts_cleared"] == 0


def test_refusals(crt):
    chain(crt, 100, 0.5, 0.5, 3, {"coal": 1})
    crt.add_entity(name="wooden-chest", type="container", x=2.5, y=3.5, unit_number=300)
    for cid, args in (("a", {"unit_number": 300}), ("b", {"x": 40.5, "y": 40.5}),
                      ("c", {"unit_number": 100, "item": "no-such-item"}),
                      ("d", {"unit_number": 100, "max_belts": 0})):
        r = clear(crt, cid, **args)
        assert r["ok"] is False and r["error"] == "bad_args", (args, r)
    assert inv(crt) == {}


def test_a_point_beside_one_belt_snaps_to_it(crt):
    belts = chain(crt, 100, 0.5, 0.5, 4, {"coal": 1})
    clear(crt, x=1.5, y=2.0)          # 1.5 tiles below belt 101, the only one that near
    crt.run_ticks(100)
    s = crt.status("bc")
    assert s["status"] == "finished", s
    assert s["report"]["snapped_from"] == {"x": 1.5, "y": 2.0}
    assert s["report"]["belt"]["unit_number"] == 101
    assert on_belts(crt, belts) == {} and inv(crt) == {"coal": 4}


def test_a_point_near_several_belts_lists_the_nearest(crt):
    chain(crt, 100, 0.5, 0.5, 4, {"coal": 1})
    r = clear(crt, "a", x=1.5, y=1.4)   # 0.9 from 101, 1.35 from 100 and 102: ambiguous
    assert r["ok"] is False and r["error"] == "bad_args"
    assert "3 within 1.5 tiles" in r["detail"]
    assert "transport-belt 101 at (1.5, 0.5) facing east" in r["detail"]
    assert r["detail"].count(" at (") == 4      # the point and three belts
    r = clear(crt, "b", x=40.5, y=40.5)
    assert r["ok"] is False and "none within 32 tiles" in r["detail"]
    assert inv(crt) == {}
