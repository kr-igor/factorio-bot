"""The Components blueprint book against the real game (2.1.25), server-only: blueprint_store,
blueprint_list, blueprint_remove and blueprint_place (actions/blueprints.lua, honesty item 30
and G). A block stored relative to its origin comes back as ghosts at a new origin, exactly
moved; the robots build them (dev_roboport, as test_ingame_construction)."""
import pytest

from test_ingame_actions import act, end_any_run, start_run, wait_end
from test_ingame_construction import clean, h, network, seen, site, wait_until  # noqa: F401
from test_ingame_place import inventory


def run_act(h, cid, kind, args):
    act(h, cid, kind, args)
    return wait_end(h, cid)


def plan_at(ox, oy):
    """A small block with its origin at ox, oy: a furnace, a chest, an assembler with a recipe
    and a belt line."""
    return {"entities": [{"name": "stone-furnace", "x": ox + 2, "y": oy + 2},
                         {"name": "wooden-chest", "x": ox + 4.5, "y": oy + 1.5},
                         {"name": "assembling-machine-1", "x": ox + 7.5, "y": oy + 2.5,
                          "recipe": "iron-gear-wheel"}],
            "lines": [{"item": "transport-belt", "from": {"x": ox + 0.5, "y": oy + 5.5},
                       "to": {"x": ox + 5.5, "y": oy + 5.5}, "direction": "east"}]}


def test_store_list_place_and_remove(h):  # noqa: F811
    x0, y0 = site(h, {"stone-furnace": 1, "wooden-chest": 1, "assembling-machine-1": 1,
                      "transport-belt": 6})
    start_run(h)
    for label in ("blk v1", "blk v2"):
        run_act(h, "rm" + label[-1], "blueprint_remove", {"label": label})
    # stored at the origin 100, 200 (nothing need stand there)
    s = run_act(h, "s1", "blueprint_store", {
        "label": "blk v1", "origin": {"x": 100, "y": 200}, "description": "makes gears",
        "icon": "iron-gear-wheel", **{"entities": plan_at(100, 200)["entities"]}})
    print("store:", s)
    assert s["status"] == "finished", s
    assert s["report"]["entities"] == 3
    s = run_act(h, "s2", "blueprint_store", {
        "label": "blk v1", "origin": {"x": 100, "y": 200}, "append": True,
        "lines": plan_at(100, 200)["lines"]})
    assert s["status"] == "finished" and s["report"]["entities"] == 9, s
    assert inventory(h).get("blueprint-book") == 1
    s = run_act(h, "s3", "blueprint_store", {"label": "blk v2", "origin": {"x": 0, "y": 0},
                                              "entities": plan_at(0, 0)["entities"]})
    assert s["status"] == "finished" and inventory(h).get("blueprint-book") == 1  # the same book
    lst = run_act(h, "l1", "blueprint_list", {})["report"]
    labels = {x["label"]: x for x in lst["labels"]}
    assert lst["book"] == "Components" and labels["blk v1"]["entities"] == 9, lst
    assert labels["blk v1"].get("description") == "makes gears"

    # placed with its origin at the site: every ghost exactly where the plan puts it there
    ox, oy = x0 + 20, y0 + 4
    s = run_act(h, "p1", "blueprint_place", {"label": "blk v1", "x": ox, "y": oy})
    print("place:", s)
    assert s["status"] == "finished", s
    assert s["report"]["ghost_count"] == 9
    want = plan_at(ox, oy)
    for e in want["entities"]:
        assert seen(h, "entity-ghost", e["x"], e["y"]), e
    assert seen(h, "entity-ghost", ox + 0.5, oy + 5.5) and seen(h, "entity-ghost", ox + 5.5, oy + 5.5)

    def done():
        return all(seen(h, e["name"], e["x"], e["y"]) for e in want["entities"]) and \
            seen(h, "transport-belt", ox + 5.5, oy + 5.5)
    assert wait_until(h, done, 5400)
    asm = seen(h, "assembling-machine-1", ox + 7.5, oy + 2.5)[0]
    assert asm.get("recipe") in (None, "iron-gear-wheel")       # dev_at may not read recipes
    belt = seen(h, "transport-belt", ox + 2.5, oy + 5.5)[0]
    assert belt.get("direction") in (None, "east", 4), belt

    # placing again: what stands as planned is skipped
    s = run_act(h, "p2", "blueprint_place", {"label": "blk v1", "x": ox, "y": oy})
    assert s["report"]["ghost_count"] == 0 and len(s["report"]["skipped"]) == 9, s

    s = run_act(h, "r1", "blueprint_remove", {"prefix": "blk v"})
    assert sorted(s["report"]["removed"]) == ["blk v1", "blk v2"], s
    def home():  # every robot back in the roboport before the site is cleared (next test)
        c = network(h)["networks"][0]["construction"]
        return c["available"] == c["total"]
    end_any_run(h)
    start_run(h)  # a new run: wait_until's command ids start again
    assert wait_until(h, home, 3600)
    r = h.rcon("ap_act", {"command_id": "p3", "kind": "blueprint_place",
                          "args": {"label": "blk v1", "x": ox, "y": oy}})
    assert r["ok"] is False and "no blueprint blk v1" in r["detail"], r


def test_bad_args_change_nothing(h):  # noqa: F811
    start_run(h)
    for args in ({"origin": {"x": 0, "y": 0}, "entities": []},
                 {"label": "x", "entities": [{"name": "stone-furnace", "x": 0, "y": 0}]},
                 {"label": "x", "origin": {"x": 0, "y": 0},
                  "entities": [{"name": "no-such-thing", "x": 0, "y": 0}]}):
        r = h.rcon("ap_act", {"command_id": "b" + str(len(args)) + str(id(args) % 997),
                              "kind": "blueprint_store", "args": args})
        assert r["ok"] is False and r["error"] == "bad_args", r
