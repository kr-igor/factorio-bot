"""Item modules on the companion's side: insert_modules' area mode (argument checks, the mod's
insert_modules_area command), build_plan's module_items (checked, passed through), the plan
format (script canonical plans, plankit), plan progress / bill / chunks counting modules, the
validator's module checks (gamedata's rule from the snapshot's module facts) and the overview's
module coverage."""
import pytest

from autopilot import overview
from autopilot.planning import plans, validate
from autopilot.planning import script as plan_script
from autopilot.planning.gamedata import GameData
from fake_game import SNAPSHOT

GD = GameData.load(SNAPSHOT)
AREA = {"x1": 0, "y1": 0, "x2": 20, "y2": 10}


# ------------------------------------------------------------------ insert_modules, area mode

async def test_area_mode_reaches_the_mods_area_command(tools, fake_game):
    r = await tools.call("insert_modules", {**AREA, "module": "productivity-module", "count": 2,
                                            "recipe": "iron-gear-wheel", "replace": True,
                                            "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("insert_modules_area", {
        **AREA, "module": "productivity-module", "count": 2, "recipe": "iron-gear-wheel",
        "replace": True})]


async def test_one_machine_mode_is_unchanged(tools, fake_game):
    r = await tools.call("insert_modules", {"unit_number": 8, "module": "speed-module",
                                            "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("insert_modules", {"unit_number": 8, "module": "speed-module"})]


@pytest.mark.parametrize("args", [
    {**AREA, "x2": 0}, {**AREA, "x2": 70}, {**AREA, "count": 0}, {**AREA, "count": 9},
    {**AREA, "replace": "yes"}, {**AREA, "entity": "Assembler"}, {**AREA, "unit_number": 3},
    {"x1": 0, "y1": 0}, {"unit_number": 3, "recipe": "iron-gear-wheel"}, {**AREA},
])
async def test_area_bad_args_never_reach_the_game(tools, fake_game, args):
    args = {"module": "speed-module", "why": "w", **args}
    if args == {**AREA, "module": "speed-module", "why": "w"}:
        args.pop("module")
    r = await tools.call("insert_modules", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


# ------------------------------------------------------------------ build_plan module_items

async def test_build_plan_passes_module_items(tools, fake_game):
    e = {"name": "assembling-machine-2", "x": 0.5, "y": 0.5, "recipe": "iron-gear-wheel",
         "module_items": {"productivity-module": 2}}
    r = await tools.call("build_plan", {"entities": [e], "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("build_plan", {"entities": [e]})


@pytest.mark.parametrize("mi", [{}, [], {"Speed": 1}, {"speed-module": 0},
                                {"speed-module": 9}, {"speed-module": True}])
async def test_build_plan_refuses_bad_module_items(tools, fake_game, mi):
    e = {"name": "assembling-machine-2", "x": 0.5, "y": 0.5, "module_items": mi}
    r = await tools.call("build_plan", {"entities": [e], "why": "w"})
    assert r["status"] == "error" and "module_items" in r["detail"], r
    assert fake_game.acts == []


# ------------------------------------------------------------------ the plan format

def test_canonical_plan_keeps_module_items_sorted():
    raw = {"entities": [{"name": "assembling-machine-2", "x": 1.5, "y": 1.5,
                         "module_items": {"speed-module": 1, "productivity-module": 1}}]}
    out = plan_script.canonical_plan(raw)
    assert list(out["entities"][0]["module_items"]) == ["productivity-module", "speed-module"]
    for bad in ({}, {"speed-module": 0}, {"Speed": 1}, ["speed-module"]):
        with pytest.raises(plan_script.BadResult, match="module_items"):
            plan_script.canonical_plan({"entities": [{**raw["entities"][0],
                                                      "module_items": bad}]})


def test_plankit_entity_takes_module_items():
    import importlib.util
    spec = importlib.util.spec_from_file_location("plankit_mods", plan_script.PLANKIT)
    pk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pk)
    pk._load(plan_script.facts(GD))
    e = pk.entity("assembling-machine-2", 1.5, 1.5, module_items={"speed-module": 2})
    assert e["module_items"] == {"speed-module": 2}
    for bad in ({}, {"speed-module": 0}, {"no-such-item": 1}, ["speed-module"]):
        with pytest.raises((ValueError, TypeError)):
            pk.entity("assembling-machine-2", 1.5, 1.5, module_items=bad)


# ------------------------------------------------------------------ progress, bill, chunks

PLAN = {"entities": [
    {"name": "assembling-machine-2", "x": 1.5, "y": 1.5, "recipe": "iron-gear-wheel",
     "module_items": {"productivity-module": 2}},
    {"name": "assembling-machine-2", "x": 5.5, "y": 1.5, "recipe": "iron-gear-wheel",
     "module_items": {"productivity-module": 2}}]}


def world(mods_first=None):
    e = {"name": "assembling-machine-2", "type": "assembling-machine", "x": 1.5, "y": 1.5,
         "recipe": "iron-gear-wheel"}
    if mods_first:
        e["modules"] = mods_first
    return {"entities": [e]}


def test_bill_counts_modules_and_what_a_built_machine_lacks():
    b = plans.bill(GD, PLAN)
    assert b["items"] == {"assembling-machine-2": 2, "productivity-module": 4}
    b = plans.bill(GD, PLAN, world({"productivity-module": 1}))
    assert b["left"] == {"assembling-machine-2": 1, "productivity-module": 3}


def test_progress_is_done_only_with_the_modules_in():
    w = {"entities": world({"productivity-module": 1})["entities"] + [
        {"name": "assembling-machine-2", "type": "assembling-machine", "x": 5.5, "y": 1.5,
         "recipe": "iron-gear-wheel", "modules": {"productivity-module": 2}}]}
    p = plans.progress(GD, PLAN, w)
    assert p["built"] == 2 and p["done"] is False
    assert p["modules_missing"] == 1 and p["modules_left"] == {"productivity-module": 1}
    w["entities"][0]["modules"] = {"productivity-module": 2}
    assert plans.progress(GD, PLAN, w)["done"] is True


def test_next_chunk_sends_a_built_machine_for_its_modules_only_when_some_are_held():
    w = world()
    c = plans.next_chunk(GD, PLAN, w, {"assembling-machine-2": 1}, {"x": 0, "y": 0})
    assert [e["x"] for e in c["entities"]] == [5.5]          # the unbuilt one only
    assert c["entities"][0]["module_items"] == {"productivity-module": 2}
    assert c["next_missing"] == {"productivity-module": 2}
    c = plans.next_chunk(GD, PLAN, w, {"assembling-machine-2": 1, "productivity-module": 1},
                         {"x": 0, "y": 0})
    assert sorted(e["x"] for e in c["entities"]) == [1.5, 5.5]


# ------------------------------------------------------------------ plan_check

def codes(r):
    return [(f["code"], f.get("ref")) for f in r["errors"]]


def test_validator_checks_module_items():
    plan = {"entities": [
        {"name": "assembling-machine-2", "x": 1.5, "y": 1.5, "recipe": "transport-belt",
         "module_items": {"productivity-module": 1}},
        {"name": "assembling-machine-2", "x": 5.5, "y": 1.5, "recipe": "iron-gear-wheel",
         "module_items": {"productivity-module": 2}},
        {"name": "beacon", "x": 9.5, "y": 1.5, "module_items": {"productivity-module": 1}},
        {"name": "lab", "x": 13.5, "y": 1.5, "module_items": {"speed-module": 3}},
        {"name": "stone-furnace", "x": 17, "y": 1, "module_items": {"speed-module": 1}}]}
    r = validate.validate(GD, plan)
    got = {(f["code"], f["ref"]) for f in r["errors"]
           if f["code"] in ("module_slots", "module_not_allowed")}
    assert got == {("module_not_allowed", "entities[1]"), ("module_not_allowed", "entities[3]"),
                   ("module_slots", "entities[4]"), ("module_slots", "entities[5]")}
    msg = next(f["msg"] for f in r["errors"]
               if f["ref"] == "entities[1]" and f["code"] == "module_not_allowed")
    assert "transport-belt" in msg


def test_gamedata_module_rule_matches_the_mods():
    assert GD.module_refused("assembling-machine-2", "iron-gear-wheel", "productivity-module") \
        is None
    assert GD.module_refused("beacon", None, "speed-module") is None   # quality -0.1 is a penalty
    assert GD.module_refused("beacon", None, "efficiency-module") is None
    assert "productivity" in GD.module_refused("beacon", None, "productivity-module")
    assert GD.module_refused("lab", None, "productivity-module") is None
    assert GD.module_refused("assembling-machine-2", "automation-science-pack",
                             "productivity-module") is None
    assert "not a module" in GD.module_refused("lab", None, "iron-plate")


# ------------------------------------------------------------------ the overview

def group(**kw):
    return {"label": "iron-gear-wheel", "machines": {"assembling-machine-2": 12}, "count": 12,
            "x1": 0, "y1": 0, "x2": 9, "y2": 3, "working_pct": 50, "sampled": 12, **kw}


def test_overview_shows_module_coverage_only_while_some_slots_are_free():
    line = overview.module_line(group(module_fill={"machines": 12, "full": 3, "empty": 8}),
                                GD, [])
    assert line.endswith("; modules 3/12 filled"), line
    full = group(module_fill={"machines": 12, "full": 12, "empty": 0})
    assert "modules" not in overview.module_line(full, GD, [])
    assert "modules" not in overview.module_line(group(), GD, [])
    ok = group(working_pct=100, module_fill={"machines": 12, "full": 0, "empty": 12})
    assert overview.ok_entry(ok, GD, []).endswith(", modules 0/12 filled")
