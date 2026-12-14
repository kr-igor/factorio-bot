"""ap_overview (scripts/overview.lua): the factory's modules from the machine sweep's state."""
from test_machines import down, gear, set_status
from test_watch import start


def overview(rt, **args):
    r = rt.invoke("ap_overview", args)
    assert r["ok"], r
    return r


def test_before_any_sweep_nothing_is_known(rt):
    r = overview(rt)
    assert r["swept"] is False and r["groups_total"] == 0
    assert r["surface"] == "nauvis"  # the surface read (the companion picks its modules)


def test_machines_of_one_recipe_close_together_are_one_module_far_ones_another(rt):
    start(rt)
    for i in range(3):
        gear(rt, 9101 + i, 40 + 4 * i, None)          # working, at x 40..48
    for i in range(2):
        gear(rt, 9201 + i, 200 + 4 * i, "no_ingredients")  # starved, far away
    down(rt, 2)
    r = overview(rt)
    assert r["swept"] is True and r["groups_total"] == 2
    starved, ok = r["groups"]                            # the worst first
    assert (starved["label"], starved["count"], starved["working_pct"]) == ("iron-gear-wheel", 2, 0)
    assert starved["idle"] == {"no_ingredients": 100}
    assert starved["missing"] == {"iron-plate": starved["missing"]["iron-plate"]}
    assert (starved["x1"], starved["x2"]) == (200, 204)
    assert ok["machines"] == {"assembling-machine-1": 3} and ok["working_pct"] == 100
    assert (ok["x1"], ok["y1"], ok["x2"], ok["y2"]) == (40, 10, 48, 10)
    assert "idle" not in ok or ok["idle"] in ({}, [])


def test_a_down_machine_counts_as_not_working_with_its_reason(rt):
    start(rt)
    gear(rt, 9101, 40, None)
    gear(rt, 9102, 44, "no_power")
    down(rt, 3)
    g, = overview(rt)["groups"]
    assert (g["count"], g["working_pct"], g["down"]) == (2, 50, {"no_power": 1})


def test_a_machine_that_recovers_is_working_again(rt):
    start(rt)
    ms = [gear(rt, 9101 + i, 40 + 4 * i, "full_output") for i in range(2)]
    down(rt, 1)
    assert overview(rt)["groups"][0]["working_pct"] == 0
    for m in ms:
        set_status(rt, m, None)
    down(rt, 11)                                         # both halves of the window rolled over
    assert overview(rt)["groups"][0]["working_pct"] == 100
