"""Item modules against the real game (2.1.25 + Space Age), server-only: the module rule for
machines not built yet against the game's own check (dev_module_rule), the area insert walking
from machine to machine, build_plan's module_items by hand and as ghosts (the robots bring the
modules with the machine, and to a built machine through an item request proxy), and a
blueprint keeping its modules (store, place, robots)."""
import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_construction import clean, seen, site, wait_until
from test_ingame_place import inventory, stock

MACHINES = ("assembling-machine-2", "entity-ghost", "item-request-proxy")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    harness.extra = []
    yield harness
    end_any_run(harness)
    units = []
    for cx, cy in harness.extra:
        units += [e["unit_number"] for e in harness.rcon(
            "dev_at", {"x": cx, "y": cy, "radius": 30}).get("entities", [])
            if e.get("unit_number") and e["name"] in MACHINES]
    if units:
        harness.rcon("dev_remove", {"unit_numbers": units})
    clean(harness)


def run_act(h, cid, kind, args, timeout_s=60.0):
    act(h, cid, kind, args)
    return wait_end(h, cid, timeout_s)


def modules_of(h, unit):
    r = h.rcon("ap_entity", {"unit_number": unit})
    return (r.get("settings") or {}).get("modules") or {}


def machine_at(h, x, y):
    found = seen(h, "assembling-machine-2", x, y)
    return found[0]["unit_number"] if found else None


def test_the_module_rule_matches_the_games_check(h):
    r = h.rcon("dev_module_rule", {"x": 150, "y": 150})
    print("rule:", r.get("checked"), r.get("machines"))
    assert r["checked"] > 300, r
    assert r["mismatches"] in ([], {}), r["mismatches"]


def test_area_insert_walks_to_every_machine(h):
    r = h.rcon("dev_find", {"what": "clear_area", "w": 50, "h": 10})
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"]
    h.extra = [(x0 + 25, y0 + 5)]
    teleport(h, x0, y0 + 5)
    stock(h, assembling_machine_2=3, productivity_module=5)
    start_run(h)
    spots = [(x0 + 3.5, y0 + 5.5), (x0 + 7.5, y0 + 5.5), (x0 + 45.5, y0 + 5.5)]
    s = run_act(h, "b1", "build_plan", {"entities": [
        {"name": "assembling-machine-2", "x": x, "y": y, "recipe": "iron-gear-wheel"}
        for x, y in spots]})
    assert s["status"] == "finished", s
    units = [machine_at(h, x, y) for x, y in spots]
    teleport(h, x0, y0 + 5)
    s = run_act(h, "m1", "insert_modules_area", {"x1": x0, "y1": y0, "x2": x0 + 50,
                                                 "y2": y0 + 10, "module": "productivity-module"})
    print("area:", s)
    r = s["report"]
    assert s["status"] == "blocked" and s["reason"] == "no_item", s
    assert r["used"] == 5 and r["filled"] == 3 and r["short_of"] == {"productivity-module": 1}
    assert r["walked_tiles"] > 25
    got = sorted(sum(modules_of(h, u).values()) for u in units)
    assert got == [1, 2, 2]
    assert inventory(h).get("productivity-module", 0) == 0


def test_build_plan_by_hand_puts_the_modules_in(h):
    r = h.rcon("dev_find", {"what": "clear_area", "w": 20, "h": 10})
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"]
    h.extra = [(x0 + 10, y0 + 5)]
    teleport(h, x0, y0 + 5)
    stock(h, assembling_machine_2=2, productivity_module=3)
    start_run(h)
    s = run_act(h, "b1", "build_plan", {"entities": [
        {"name": "assembling-machine-2", "x": x0 + 3.5, "y": y0 + 5.5,
         "recipe": "iron-gear-wheel", "module_items": {"productivity-module": 2}},
        {"name": "assembling-machine-2", "x": x0 + 7.5, "y": y0 + 5.5,
         "recipe": "transport-belt", "module_items": {"productivity-module": 1}}]})
    print("plan:", s["report"].get("module_items"))
    assert s["status"] == "finished", s
    mi = s["report"]["module_items"]
    assert mi["moved"] == {"productivity-module": 2} and mi["machines"] == 1
    assert mi["failed"][0]["reason"] == "module_not_allowed"
    assert modules_of(h, machine_at(h, x0 + 3.5, y0 + 5.5)) == {"productivity-module": 2}
    assert modules_of(h, machine_at(h, x0 + 7.5, y0 + 5.5)) == {}
    assert inventory(h) == {"productivity-module": 1}


def test_ghosts_bring_their_modules_and_a_built_machine_gets_a_request(h):
    x0, y0 = site(h, {"assembling-machine-2": 2, "speed-module": 4})
    h.extra = [(x0 + 17, y0 + 8)]
    start_run(h)
    a, b = (x0 + 20.5, y0 + 4.5), (x0 + 26.5, y0 + 4.5)
    s = run_act(h, "g1", "build_plan", {"as_ghosts": True, "entities": [
        {"name": "assembling-machine-2", "x": a[0], "y": a[1],
         "module_items": {"speed-module": 2}},
        {"name": "assembling-machine-2", "x": b[0], "y": b[1]}]})
    print("ghosts:", s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["module_items"]["requested"] == {"speed-module": 2}
    assert s["report"]["need"] == {"assembling-machine-2": 2, "speed-module": 2}

    def built():
        ua, ub = machine_at(h, *a), machine_at(h, *b)
        return ua and ub and modules_of(h, ua) == {"speed-module": 2}
    assert wait_until(h, built, 5400)
    ub = machine_at(h, *b)
    assert modules_of(h, ub) == {}
    # the plan again, now with modules for the built machine: an item request proxy
    s = run_act(h, "g2", "build_plan", {"as_ghosts": True, "entities": [
        {"name": "assembling-machine-2", "x": a[0], "y": a[1],
         "module_items": {"speed-module": 2}},
        {"name": "assembling-machine-2", "x": b[0], "y": b[1],
         "module_items": {"speed-module": 2}}]})
    print("again:", s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["module_items"]["requested"] == {"speed-module": 2}
    assert len(s["report"]["skipped"]) == 2
    end_any_run(h)
    start_run(h)  # a new run: wait_until's command ids start again
    assert wait_until(h, lambda: modules_of(h, ub) == {"speed-module": 2}, 5400)


def test_a_blueprint_keeps_its_modules(h):
    x0, y0 = site(h, {"assembling-machine-2": 1, "productivity-module": 2})
    h.extra = [(x0 + 17, y0 + 8)]
    start_run(h)
    run_act(h, "rm", "blueprint_remove", {"label": "mod v1"})
    s = run_act(h, "s1", "blueprint_store", {
        "label": "mod v1", "origin": {"x": 0, "y": 0},
        "entities": [{"name": "assembling-machine-2", "x": 1.5, "y": 1.5,
                      "recipe": "iron-gear-wheel",
                      "module_items": {"productivity-module": 2}}]})
    assert s["status"] == "finished", s
    ox, oy = x0 + 22, y0 + 3
    s = run_act(h, "p1", "blueprint_place", {"label": "mod v1", "x": ox, "y": oy})
    print("place:", s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["module_items"]["requested"] == {"productivity-module": 2}

    def done():
        u = machine_at(h, ox + 1.5, oy + 1.5)
        return u and modules_of(h, u) == {"productivity-module": 2}
    assert wait_until(h, done, 5400)
    run_act(h, "rm2", "blueprint_remove", {"label": "mod v1"})
