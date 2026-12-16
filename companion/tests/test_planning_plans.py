"""planning/plans.py: Claude's plan store (one per game lineage), the bill of materials, and
build_plan's chunking of a stored plan; the plan_* tools and build_plan {plan_name} over FakeGame.
Plans here are test-author fixtures; Claude never sees them."""
import json
from pathlib import Path

import pytest

from autopilot.planning import plans as P
from autopilot.planning.gamedata import GameData
from autopilot.runs import Run

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def chest(x, y):
    return {"name": "wooden-chest", "x": x + 0.5, "y": y + 0.5}


def grid(w, h, x0=0, y0=0):
    return {"entities": [chest(x0 + i, y0 + j) for j in range(h) for i in range(w)]}


def world_of(*entities):
    return {"entities": list(entities)}


# ------------------------------------------------------------------ the store

def test_store_saves_loads_lists_and_deletes(tmp_path):
    s = P.PlanStore(tmp_path / "plans")
    assert s.names() == []
    s.save("smelter-a", {"plan": grid(2, 1), "summary": {"entries": 2}})
    s.save("gears", {"plan": grid(1, 1)})
    assert s.names() == ["gears", "smelter-a"]
    assert s.load("smelter-a")["plan"] == grid(2, 1) and s.load("gears")["name"] == "gears"
    s.save("gears", {"plan": grid(3, 1)})                       # replaced
    assert len(s.load("gears")["plan"]["entities"]) == 3
    assert s.delete("gears") is True and s.delete("gears") is False
    with pytest.raises(KeyError):
        s.load("gears")
    assert not list((tmp_path / "plans").glob("*.tmp"))
    assert oct((tmp_path / "plans").stat().st_mode)[-3:] == "700"


@pytest.mark.parametrize("name", ["", "B g", "../x", "a/b", "a.json", "x" * 65, 5, None, "-a"])
def test_store_refuses_bad_names(tmp_path, name):
    with pytest.raises(ValueError):
        P.PlanStore(tmp_path).save(name, {"plan": grid(1, 1)})


def test_store_has_no_cap_on_the_number_of_plans(tmp_path):
    s = P.PlanStore(tmp_path)
    n = 225                                                     # past the old cap of 200
    for i in range(n):
        s.save(f"p{i:03d}", {"plan": grid(1, 1)})
    assert len(s.names()) == n and s.load("p224")["plan"] == grid(1, 1)
    assert not hasattr(P, "MAX_PLANS")


def test_two_lineages_never_see_each_others_plans(tmp_path):
    runs = tmp_path / "runs"
    a1 = Run.create(runs, "run-1", "o", {"lineage_id": "a" * 32}, {})
    b = Run.create(runs, "run-1", "o", {"lineage_id": "b" * 32}, {})   # a new fresh map
    a2 = Run.create(runs, "run-9", "o", {"lineage_id": "a" * 32}, {})  # from a's checkpoint
    old = Run.create(runs, "run-1", "o", {"seed": 1}, {})               # no lineage id
    P.PlanStore(a1.plans_dir).save("module", {"plan": grid(1, 1)})
    assert P.PlanStore(b.plans_dir).names() == []
    assert P.PlanStore(old.plans_dir).names() == []
    assert P.PlanStore(a2.plans_dir).names() == ["module"]
    P.PlanStore(b.plans_dir).save("other", {"plan": grid(1, 1)})
    assert P.PlanStore(a2.plans_dir).names() == ["module"]
    assert old.plans_dir == old.dir / "plans"
    assert a1.plans_dir == runs / "lineages" / ("a" * 32) / "plans"
    # a lineage id that isn't a safe name is not used as a directory
    bad = Run.create(runs, "run-1", "o", {"lineage_id": "../../x"}, {})
    assert bad.lineage_id is None and bad.plans_dir == bad.dir / "plans"


SHA_A, SHA_B = "a" * 64, "0123456789abcdef" * 4


def test_a_plan_from_a_script_keeps_its_source(tmp_path):
    s = P.PlanStore(tmp_path)
    src = {"script": "col", "params": {"rows": 4}, "code_sha256": SHA_A, "plan_sha256": SHA_B}
    s.save("col-4", {"plan": grid(2, 1), "source": src})
    rec = s.load("col-4")
    assert rec["source"] == src and P.source_of(rec) == src
    assert P.plan_source(**src) == src
    s.save("hand", {"plan": grid(1, 1)})                     # a plan no script made
    assert "source" not in s.load("hand") and P.source_of(s.load("hand")) is None
    s.save("col-4", {"plan": grid(1, 1), "source": None})    # replaced by hand: no source
    assert P.source_of(s.load("col-4")) is None


@pytest.mark.parametrize("src, says", [
    ({"script": "Col", "params": {}, "code_sha256": SHA_A, "plan_sha256": SHA_B},
     "source.script"),
    ({"script": "col", "params": [], "code_sha256": SHA_A, "plan_sha256": SHA_B},
     "source.params"),
    ({"script": "col", "params": {}, "code_sha256": "abc", "plan_sha256": SHA_B},
     "source.code_sha256"),
    ({"script": "col", "params": {}, "code_sha256": SHA_A, "plan_sha256": SHA_B.upper()},
     "source.plan_sha256"),
    ({"script": "col", "params": {}, "code_sha256": SHA_A}, "source must be"),
    ({"script": "col", "params": {}, "code_sha256": SHA_A, "plan_sha256": SHA_B, "x": 1},
     "source must be"),
    ("col", "source must be"),
])
def test_a_bad_source_is_refused(tmp_path, src, says):
    with pytest.raises(ValueError, match=says):
        P.PlanStore(tmp_path).save("p", {"plan": grid(1, 1), "source": src})
    assert P.PlanStore(tmp_path).names() == []
    assert P.source_of({"source": src}) is None


# ------------------------------------------------------------------ progress and chunks

def test_progress_reads_what_stands_as_planned(gd):
    plan = {"entities": [{"name": "inserter", "x": 0.5, "y": 0.5, "direction": "east"},
                         {"name": "stone-furnace", "x": 3, "y": 3, "direction": "west"},
                         {"name": "assembling-machine-1", "x": 7.5, "y": 0.5,
                          "recipe": "iron-gear-wheel"},
                         chest(10, 10)]}
    world = world_of(
        {"name": "inserter", "x": 0.5, "y": 0.5},                      # faces north: not as planned
        {"name": "stone-furnace", "x": 3, "y": 3},                     # direction doesn't matter
        {"name": "assembling-machine-1", "x": 7.5, "y": 0.5},          # no recipe yet
        {"name": "wooden-chest", "x": 10.5, "y": 10.5, "force": "enemy"})  # not ours
    p = P.progress(gd, plan, world)
    assert (p["total"], p["built"], p["left"], p["recipes_missing"]) == (4, 2, 2, 1)
    assert p["done"] is False and p["left_items"] == {"inserter": 1, "wooden-chest": 1}
    world["entities"][0]["direction"] = "east"
    world["entities"][2]["recipe"] = "iron-gear-wheel"
    world["entities"][3].pop("force")
    assert P.progress(gd, plan, world)["done"] is True


def test_chunk_takes_what_the_inventory_covers_nearest_first(gd):
    plan = {"entities": [chest(30, 0), chest(1, 0), chest(2, 0), chest(20, 0)]}
    c = P.next_chunk(gd, plan, None, {"wooden-chest": 3}, {"x": 0, "y": 0})
    assert c["map"]["entities"] == [2, 3, 4]                       # the far one is short
    assert [e["x"] for e in c["entities"]] == [1.5, 2.5, 20.5]
    assert c["next_missing"] == {"wooden-chest": 1}
    assert c["units"] == {"total": 4, "done": 0, "sent": 3, "short": 1, "deferred": 0}
    assert c["progress"] == {"total": 4, "built": 0, "left": 4, "recipes_missing": 0,
                             "done": False}


def test_chunk_skips_what_is_built_and_counts_lines_whole(gd):
    line = {"item": "transport-belt", "from": {"x": 0.5, "y": 5.5}, "to": {"x": 9.5, "y": 5.5}}
    plan = {"entities": [chest(0, 0), chest(1, 0)], "lines": [line]}
    world = world_of({"name": "wooden-chest", "x": 0.5, "y": 0.5},
                     {"name": "transport-belt", "x": 0.5, "y": 5.5, "direction": "east"})
    c = P.next_chunk(gd, plan, world, {"wooden-chest": 5, "transport-belt": 9},
                     {"x": 0, "y": 0})
    assert c["map"] == {"entities": [2], "lines": [1]}
    assert c["size"] == 11                                         # the line goes whole
    assert c["progress"]["built"] == 2 and c["progress"]["total"] == 12
    # one belt short: the line waits
    c = P.next_chunk(gd, plan, world, {"wooden-chest": 5, "transport-belt": 8}, {"x": 0, "y": 0})
    assert c["map"] == {"entities": [2], "lines": []}
    assert c["next_missing"] == {"transport-belt": 1}


def test_chunk_stays_under_the_cap(gd):
    plan = grid(25, 28)                                            # 700
    c = P.next_chunk(gd, plan, None, {"wooden-chest": 1000}, {"x": 0, "y": 0})
    assert c["size"] == 300 and len(c["entities"]) == 300
    assert c["units"]["deferred"] == 400 and c.get("next_missing", {}) == {}


def test_chunk_sends_a_built_machine_lacking_its_recipe(gd):
    am = {"name": "assembling-machine-1", "x": 1.5, "y": 1.5, "recipe": "iron-gear-wheel"}
    c = P.next_chunk(gd, {"entities": [am]},
                     world_of({"name": "assembling-machine-1", "x": 1.5, "y": 1.5}), {},
                     {"x": 0, "y": 0})
    assert c["entities"] == [am] and c["progress"]["recipes_missing"] == 1


def test_unknown_entity_is_a_value_error(gd):
    with pytest.raises(ValueError, match="no-such"):
        P.next_chunk(gd, {"entities": [{"name": "no-such", "x": 0, "y": 0}]}, None, {},
                     {"x": 0, "y": 0})


def test_plan_ref_maps_chunk_numbers_back():
    m = {"entities": [5, 9], "lines": [3]}
    assert P.plan_ref({"index": 2, "name": "x"}, m) == {"index": 9, "name": "x"}
    assert P.plan_ref({"line": 1, "tile": 4}, m) == {"line": 3, "tile": 4}


# ------------------------------------------------------------------ the bill

def test_bill_short_slots_and_what_making_it_takes(gd):
    plan = {"entities": [{"name": "assembling-machine-1", "x": 1.5, "y": 1.5},
                         {"name": "assembling-machine-1", "x": 5.5, "y": 1.5}, chest(9, 9)]}
    world = world_of({"name": "assembling-machine-1", "x": 1.5, "y": 1.5})
    b = P.bill(gd, plan, world, {"wooden-chest": 4, "iron-gear-wheel": 2})
    assert b["items"] == {"assembling-machine-1": 2, "wooden-chest": 1}
    assert b["left"] == {"assembling-machine-1": 1, "wooden-chest": 1}
    assert b["built"] == 1 and b["entities"] == 3 and b["slots_for_left"] == 2
    assert b["have"] == {"wooden-chest": 1} and b["short"] == {"assembling-machine-1": 1}
    assert b["slots_needed"] == 1
    m = b["to_make"]
    # one AM1: 9 plates + 5 gears + 3 circuits (snapshot recipes); 2 gears held: 3 crafted
    # (6 plates); circuits: 3 plates + 9 cable = 5 cable crafts (5 copper)
    assert m["crafts"] == {"assembling-machine-1": 1, "copper-cable": 5,
                           "electronic-circuit": 3, "iron-gear-wheel": 3}
    assert m["raw"] == {"copper-plate": 5, "iron-plate": 18}
    assert m["ore"] == {"copper-ore": 5, "iron-ore": 18}
    assert m["craft_seconds"] == 0.5 + 2.5 + 1.5 + 1.5
    assert m["machine_only"] == {}


def test_bill_without_a_world_or_inventory(gd):
    b = P.bill(gd, grid(150, 1))
    assert b["left"] == b["items"] == {"wooden-chest": 150}
    assert b["slots_for_left"] == 3 and b["built"] is None and "short" not in b


def test_raw_materials_follow_smelting_down_to_ore(gd):
    m = P.raw_materials(gd, {"steel-plate": 2})
    assert m["raw"] == {"steel-plate": 2} and m["ore"] == {"iron-ore": 10}
    assert m["crafts"] == {} and m["craft_seconds"] == 0


# ------------------------------------------------------------------ the tools over FakeGame

@pytest.fixture
def world_game(fake_game):
    fake_game.tiles_fn = fake_game.world_tiles
    fake_game.entities = []
    fake_game.inventory = {}
    return fake_game


async def test_plan_save_show_list_delete(tools, world_game, run):
    r = await tools.call("plan_save", {"name": "row", "plan": grid(3, 1)})
    assert r["status"] == "ok" and r["saved"] == "row" and r["replaced"] is False, r
    assert r["summary"]["entities"] == 3 and r["check"]["ok"] is True
    r = await tools.call("plan_list", {"start": 1})
    assert [p["name"] for p in r["plans"]] == ["row"] and "ok" not in r["plans"][0]
    r = await tools.call("plan_show", {"name": "row"})
    assert r["plan"]["entities"] == grid(3, 1)["entities"] and "more" not in r
    r = await tools.call("plan_show", {"name": "row", "summary_only": True})
    assert "plan" not in r and r["summary"]["entities"] == 3
    r = await tools.call("plan_check", {"plan_name": "row"})
    assert r["status"] == "ok" and r["ok"] is True
    r = await tools.call("plan_footprint", {"plan_name": "row"})
    assert r["entities"] == 3
    r = await tools.call("plan_delete", {"name": "row"})
    assert r["status"] == "ok"
    r = await tools.call("plan_check", {"plan_name": "row"})
    assert r["status"] == "error" and r["reason"] == "no_such_plan"
    saved = [e for e in run.timeline_entries() if e["kind"] == "plan_saved"]
    assert saved and saved[0]["name"] == "row"


@pytest.mark.parametrize("tool, args, says", [
    ("plan_check", {}, "exactly one"),
    ("plan_check", {"plan": grid(1, 1), "plan_name": "x"}, "exactly one"),
    ("plan_check", {"plan_name": "Bad Name"}, "plan_name"),
    ("plan_save", {"name": "../x", "plan": grid(1, 1)}, "name"),
    ("plan_tile", {"plan": grid(1, 1), "copies": 2, "dx": 1, "dy": 0, "save_as": "a b"},
     "save_as"),
    ("plan_show", {"name": "nope"}, "no stored plan"),
    ("build_plan", {"plan_name": "x", "entities": [chest(0, 0)], "why": "w"}, "leave out"),
])
async def test_store_tool_bad_args(tools, world_game, tool, args, says):
    r = await tools.call(tool, args)
    assert r["status"] == "error" and says in r["detail"], r


async def test_plan_tile_save_as_returns_a_summary_not_the_plan(tools, world_game):
    r = await tools.call("plan_tile", {"plan": grid(10, 10), "copies": 7, "dx": 10, "dy": 0,
                                       "save_as": "seven"})
    assert r["status"] == "ok", r
    assert "plan" not in r and r["saved"] == "seven" and r["summary"]["entities"] == 700
    assert r["check"]["ok"] is True and len(json.dumps(r)) < 8000
    # too big inline
    r = await tools.call("plan_tile", {"plan": grid(10, 10), "copies": 7, "dx": 10, "dy": 0})
    assert r["status"] == "error" and "save_as" in r["detail"]
    r = await tools.call("plan_transform", {"plan_name": "seven", "dx": 0, "dy": 20,
                                            "save_as": "seven-b"})
    assert r["saved"] == "seven-b" and r["summary"]["bbox"]["y1"] == 20
    r = await tools.call("plan_show", {"name": "seven"})
    assert 0 < r["entities_to"] < 700 and "start" in r["more"]
    r2 = await tools.call("plan_show", {"name": "seven", "start": r["entities_to"] + 1})
    assert r2["entities_from"] == r["entities_to"] + 1


async def test_build_plan_by_name_ignores_partial_with_a_note(tools, world_game):
    # live run 2026-12-16: 11 calls refused for partial beside plan_name
    await tools.call("plan_save", {"name": "two", "plan": grid(2, 1)})
    world_game.inventory = {"wooden-chest": 2}
    r = await tools.call("build_plan", {"plan_name": "two", "partial": True, "why": "w"})
    assert r["status"] == "finished", r
    assert r["note"].startswith("partial ignored")


async def test_build_plan_by_name_builds_700_in_chunks_nothing_twice(tools, world_game, run):
    g = world_game
    await tools.call("plan_tile", {"plan": grid(10, 10), "copies": 7, "dx": 10, "dy": 0,
                                   "save_as": "seven"})
    g.inventory = {"wooden-chest": 250}
    r = await tools.call("build_plan", {"plan_name": "seven", "why": "first part"})
    assert r["status"] == "finished", r
    rep = r["report"]
    assert g.acts[-1][1]["skip_built"] is True and g.acts[-1][1]["partial"] is True
    assert len(g.acts[-1][1]["entities"]) == 250 and rep["chunk"]["sent"] == 250
    assert rep["progress"] == {"total": 700, "built": 250, "left": 450, "recipes_missing": 0,
                               "done": False}
    assert rep["next_missing"] == {"wooden-chest": 450} and rep["built_now"] == 250
    # nearest the character (at 0, 0) first
    assert max(e["x"] for e in g.acts[-1][1]["entities"]) < 30
    assert len(json.dumps(r, separators=(",", ":"))) < 8000
    # refs are the stored plan's own numbers
    assert {b["index"] for b in rep["built"]} <= set(range(1, 701))
    g.inventory = {"wooden-chest": 500}
    r = await tools.call("build_plan", {"plan_name": "seven", "why": "second"})
    assert len(g.acts[-1][1]["entities"]) == 300
    assert r["report"]["progress"]["built"] == 550 and "next" in r["report"]
    r = await tools.call("build_plan", {"plan_name": "seven", "why": "third"})
    assert len(g.acts[-1][1]["entities"]) == 150
    assert r["report"]["progress"]["done"] is True and "next_missing" not in r["report"]
    acts = len(g.acts)
    r = await tools.call("build_plan", {"plan_name": "seven", "why": "again"})
    assert r["status"] == "finished" and r["report"]["progress"]["done"] is True
    assert len(g.acts) == acts                                   # no command sent
    positions = [(e["position"]["x"], e["position"]["y"]) for e in g.entities]
    assert len(positions) == 700 == len(set(positions))          # nothing placed twice
    assert g.inventory["wooden-chest"] == 50


async def test_build_plan_by_name_with_nothing_held_is_blocked_at_once(tools, world_game):
    await tools.call("plan_save", {"name": "row", "plan": grid(3, 1)})
    r = await tools.call("build_plan", {"plan_name": "row", "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", "no_item"), r
    assert r["report"]["next_missing"] == {"wooden-chest": 3} and world_game.acts == []


async def test_build_plan_by_name_sets_recipes_of_built_machines(tools, world_game):
    g = world_game
    am = [{"name": "assembling-machine-1", "x": 1.5 + 4 * i, "y": 1.5,
           "recipe": "iron-gear-wheel"} for i in range(3)]
    await tools.call("plan_save", {"name": "gears", "plan": {"entities": am}})
    g.entities = [{"unit_number": 300, "name": "assembling-machine-1", "type": "building",
                   "position": {"x": 1.5, "y": 1.5}, "direction": "north"}]
    g.inventory = {"assembling-machine-1": 2}
    r = await tools.call("build_plan", {"plan_name": "gears", "why": "w"})
    assert r["status"] == "finished", r
    assert r["report"]["chunk"]["recipes_set"] == 3 and r["report"]["progress"]["done"] is True
    assert all(e.get("recipe") == "iron-gear-wheel" for e in g.entities)


async def test_build_plan_by_name_yield_and_continue_translate_refs(tools, world_game,
                                                                    settings):
    g = world_game
    await tools.call("plan_save", {"name": "row", "plan": grid(3, 1)})
    g.inventory = {"wooden-chest": 3}
    settings.action_cap_s = 0.2
    g.set_outcome("build_plan", "running", None, ticks=None)
    r = await tools.call("build_plan", {"plan_name": "row", "why": "w"})
    assert r["status"] == "yielded" and r["report"]["plan_name"] == "row"
    assert "progress" not in r["report"] and "continue_command" in r["report"]["next"]
    r = await tools.call("continue_command", {"why": "go on"})
    assert r["status"] == "yielded" and r["report"]["plan_name"] == "row"
    # another command in between: continue no longer belongs to the chunk
    g.set_outcome("walk_to", "running", None, ticks=None)
    await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    r = await tools.call("continue_command", {"why": "go on"})
    assert "plan_name" not in (r.get("report") or {})


async def test_plan_bill_tool(tools, world_game):
    g = world_game
    await tools.call("plan_save", {"name": "row", "plan": grid(3, 1)})
    g.entities = [{"unit_number": 300, "name": "wooden-chest", "type": "container",
                   "position": {"x": 0.5, "y": 0.5}}]
    g.inventory = {"wooden-chest": 1, "wood": 1}
    r = await tools.call("plan_bill", {"plan_name": "row"})
    assert r["status"] == "ok", r
    assert r["left"] == {"wooden-chest": 2} and r["short"] == {"wooden-chest": 1}
    assert r["to_make"]["raw"] == {"wood": 1} and r["to_make"]["crafts"] == {"wooden-chest": 1}


async def test_place_passes_an_underground_belts_type(tools, fake_game):
    r = await tools.call("place", {"item": "underground-belt", "x": 1, "y": 1,
                                   "direction": "east", "type": "output", "why": "w"})
    assert r["status"] == "finished"
    assert fake_game.acts[-1][1]["type"] == "output"
    r = await tools.call("place", {"item": "underground-belt", "x": 1, "y": 1, "type": "out",
                                   "why": "w"})
    assert r["status"] == "error" and "input or output" in r["detail"]


async def test_route_save_as_and_avoid_by_name(tools, world_game):
    await tools.call("plan_save", {"name": "block", "plan": {"entities": [chest(5, 0)]}})
    r = await tools.call("route", {"kind": "belt", "start": {"x": 0.5, "y": 0.5,
                                                             "direction": "east"},
                                   "goal": {"x": 10.5, "y": 0.5, "direction": "east"},
                                   "avoid": "block", "save_as": "belt-1"})
    assert r["status"] == "ok", r
    assert "plan" not in r and r["saved"] == "belt-1" and "ok" in r["check"]
    shown = await tools.call("plan_show", {"name": "belt-1"})
    tiles = [(e["x"], e["y"]) for e in shown["plan"].get("entities", [])]
    assert (5.5, 0.5) not in tiles
