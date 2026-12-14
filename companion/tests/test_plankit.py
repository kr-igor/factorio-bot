"""plankit, the helper library a layout script may import, and the facts it answers from
(plan_script Task 3).

The plan's "The line for the helper library": plankit names directions, does coordinate
arithmetic, answers prototype facts one prototype at a time, builds one plan entry from fields
the caller gives, and moves the caller's own entries (as many out as in). It never picks a name,
a position, a direction, a count or a recipe. Enforced here by the API snapshot (a new public
name fails until it is reviewed), the count-preserving property test against
geometry.transform, and the scan for modules; the docs scan is in test_prompt_no_templates.py.

The companion never imports plankit (test_sandbox_escape.py); tests load it by path.
"""
from __future__ import annotations

import ast
import importlib.util
import inspect
import os
import random
import sys
import types
from pathlib import Path

import pytest

from autopilot.planning import geometry, script
from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"
SRC = Path(script.__file__).resolve().parent.parent  # companion/src/autopilot

macos = pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists(script.SANDBOX_EXEC),
                           reason="the plan_script sandbox is macOS-only (Seatbelt)")


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


@pytest.fixture(scope="module")
def pk(gd):
    spec = importlib.util.spec_from_file_location("plankit_under_test", script.PLANKIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._load(script.facts(gd))
    return mod


def public(mod):
    return {k: v for k, v in vars(mod).items() if not k.startswith("_")}


# --- the API snapshot ----------------------------------------------------------------------------

# Frozen. A change here is a review item against the plan's "The line for the helper library":
# does the new name decide anything for Claude?
API = {
    "NORTH": "'north'", "EAST": "'east'", "SOUTH": "'south'", "WEST": "'west'",
    "DIRECTIONS": "('north', 'east', 'south', 'west')",
    "math": "module",
    "turn": "(d, quarter_turns)",
    "opposite": "(d)",
    "step": "(d)",
    "centre": "(name, tx, ty, direction='north')",
    "tiles": "(name, x, y, direction='north')",
    "bbox": "(entries)",
    "size": "(name)",
    "kind": "(name)",
    "inserter": "(name, direction='north')",
    "underground_max": "(name)",
    "pole": "(name)",
    "belt_speed": "(name)",
    "machine": "(name)",
    "recipe": "(name)",
    "drill": "(name, direction='north')",
    "entity": "(name, x, y, direction=None, recipe=None, type=None, item=None, "
              "module_items=None)",
    "line": "(item, start, end, direction=None, underground=None)",
    "plan": "(entities, lines=None)",
    "shift": "(entries, dx, dy)",
    "rotate": "(entries, quarter_turns, about=None)",
    "mirror": "(entries, about_x=None)",
}


def test_api_snapshot(pk):
    got = {}
    for k, v in public(pk).items():
        if isinstance(v, types.ModuleType):
            got[k] = "module"
        elif callable(v):
            got[k] = str(inspect.signature(v))
        else:
            got[k] = repr(v)
    assert got == API


def test_no_module_is_exposed_but_math(pk):
    mods = {k for k, v in public(pk).items() if isinstance(v, types.ModuleType)}
    assert mods <= {"math"}
    assert all(v.__module__ == pk.__name__ for v in public(pk).values()
               if isinstance(v, types.FunctionType))


def test_plankit_is_stdlib_only():
    tree = ast.parse(script.PLANKIT.read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported == {"math"}


def test_every_public_function_has_a_one_line_doc(pk):
    for k, v in public(pk).items():
        if isinstance(v, types.FunctionType):
            assert (v.__doc__ or "").strip(), k


# --- the reference text ----------------------------------------------------------------------------

def test_reference_text_lists_every_function_and_fits(pk):
    text = script.reference_text()
    assert len(text.encode("utf-8")) <= 2048
    for k, v in public(pk).items():
        if isinstance(v, types.FunctionType):
            assert f"\n{k}(" in text, k
    for c in ("NORTH", "EAST", "SOUTH", "WEST", "DIRECTIONS"):
        assert c in text
    assert "_load" not in text and "math(" not in text


def test_reference_text_is_read_without_importing_plankit():
    before = {m.__file__ for m in list(sys.modules.values())
              if getattr(m, "__file__", None)}
    script.reference_text()
    after = {m.__file__ for m in list(sys.modules.values()) if getattr(m, "__file__", None)}
    assert str(script.PLANKIT) not in after - before


# --- facts -----------------------------------------------------------------------------------------

def test_facts_hold_what_the_data_tool_shows(gd):
    f = script.facts(gd)
    assert set(f) == {"game_version", "entities", "recipes", "items"}
    assert "character" not in f["entities"]
    ins = f["entities"]["inserter"]
    assert ins["pickup"] == [0.0, -1.0] and ins["drop"] == [0.0, 1.2] and ins["size"] == [1, 1]
    am = f["entities"]["assembling-machine-2"]
    assert am["crafting_speed"] == 0.75 and am["module_slots"] == 2
    assert "crafting" in am["categories"]
    assert f["entities"]["underground-belt"]["underground"] == 5
    assert f["entities"]["pipe-to-ground"]["underground"] == 10
    assert f["entities"]["small-electric-pole"]["wire_reach"] == 7.5
    assert f["entities"]["electric-mining-drill"]["mining_area_radius"] == 2.49
    assert f["items"]["iron-gear-wheel"]["stack_size"] == 100
    assert f["items"]["transport-belt"]["place_result"] == "transport-belt"
    gear = f["recipes"]["iron-gear-wheel"]
    assert gear["seconds"] == 0.5 and gear["ingredients"] == [
        {"name": "iron-plate", "amount": 2, "type": "item"}]
    assert len(f["recipes"]) == len(gd.recipes)


def test_facts_are_cached_and_hashed(gd):
    a = script.facts(gd)
    assert script.facts(gd) is a
    h = script.facts_sha256(gd)
    assert h == script.sha256_text(script.canonical_json(a))
    other = GameData.load(SNAPSHOT)
    assert script.facts(other) is not a and script.facts_sha256(other) == h


def test_facts_are_small_against_the_snapshot(gd):
    assert len(script.canonical_json(script.facts(gd))) < SNAPSHOT.stat().st_size / 2


# --- coordinates against geometry.py ---------------------------------------------------------------

def test_centre_and_tiles_agree_with_geometry_for_every_entity(gd, pk):
    names = sorted(script.facts(gd)["entities"])
    assert len(names) > 100
    for name in names:
        proto = gd.entities[name]
        for d in geometry.DIRECTIONS:
            cx, cy = pk.centre(name, 7, -4, d)
            w, h = geometry.size_facing(proto, d)
            assert (cx - w / 2, cy - h / 2) == (7, -4), (name, d)
            assert geometry.snap(gd, name, cx, cy, d) == (cx, cy), (name, d)
            for x, y in ((cx, cy), (3.3, -8.7), (0, 0), (-5.5, 12.25)):
                want = geometry.footprint(gd, {"name": name, "x": x, "y": y, "direction": d})
                assert pk.tiles(name, x, y, d) == want, (name, d, x, y)


def test_facts_per_prototype_agree_with_geometry_where(gd, pk):
    for name, e in gd.entities.items():
        if e.type == "inserter":
            for d in geometry.DIRECTIONS:
                w = geometry.where(gd, name, 0.5, 0.5, d)
                off = pk.inserter(name, d)
                assert (0.5 + off["pickup"][0], 0.5 + off["pickup"][1]) == \
                    (w["pickup_position"]["x"], w["pickup_position"]["y"]), (name, d)
                assert (round(0.5 + off["drop"][0], 6), round(0.5 + off["drop"][1], 6)) == \
                    (w["drop_position"]["x"], w["drop_position"]["y"]), (name, d)
        if e.type == "mining-drill" and e.raw.get("drop_offset"):
            for d in geometry.DIRECTIONS:
                x, y = pk.centre(name, 0, 0, d)
                w = geometry.where(gd, name, x, y, d)
                drop = pk.drill(name, d)["drop"]
                assert (round(x + drop[0], 6), round(y + drop[1], 6)) == \
                    (w["drop_position"]["x"], w["drop_position"]["y"]), (name, d)
    assert pk.size("assembling-machine-2") == (3, 3)
    assert pk.size("splitter") == (2, 1)
    assert pk.kind("splitter") == "splitter"
    assert pk.underground_max("underground-belt") == {"max_distance": 5, "max_between": 4}
    assert pk.underground_max("pipe-to-ground") == {"max_distance": 10, "max_between": 9}
    assert pk.pole("small-electric-pole") == {"wire_reach": 7.5, "supply_area_distance": 2.5}
    assert pk.belt_speed("transport-belt") == 15
    assert pk.machine("assembling-machine-2") == {
        "crafting_speed": 0.75, "module_slots": 2,
        "categories": list(gd.entities["assembling-machine-2"].crafting_categories)}
    r = pk.recipe("electronic-circuit")
    assert r["seconds"] == gd.recipes["electronic-circuit"].seconds
    assert {i["name"] for i in r["ingredients"]} == {"iron-plate", "copper-cable"}
    d = pk.drill("electric-mining-drill")
    assert d["mining_area_radius"] == 2.49 and d["mining_speed"] == 0.5
    assert d["categories"] == ["basic-solid"]


def test_direction_arithmetic(pk):
    assert pk.turn("north", 1) == "east" and pk.turn("north", -1) == "west"
    assert pk.turn("west", 6) == "east"
    assert pk.opposite("south") == "north"
    assert [pk.step(d) for d in pk.DIRECTIONS] == [(0, -1), (1, 0), (0, 1), (-1, 0)]
    for d in pk.DIRECTIONS:
        for q in range(-5, 6):
            assert pk.turn(d, q) == geometry.turn(d, q)


# --- building entries ------------------------------------------------------------------------------

def test_entity_line_and_plan_carry_only_what_the_caller_gave(pk):
    e = pk.entity("assembling-machine-2", 1.5, 2.5)
    assert e == {"name": "assembling-machine-2", "x": 1.5, "y": 2.5}
    e = pk.entity("underground-belt", 0.5, 0.5, "east", type="input", item="underground-belt")
    assert e == {"name": "underground-belt", "x": 0.5, "y": 0.5, "direction": "east",
                 "type": "input", "item": "underground-belt"}
    assert pk.entity("assembling-machine-2", 0, 0, recipe="iron-gear-wheel")["recipe"] == \
        "iron-gear-wheel"
    ln = pk.line("transport-belt", (0.5, 0.5), {"x": 0.5, "y": 9.5}, "south")
    assert ln == {"item": "transport-belt", "from": {"x": 0.5, "y": 0.5},
                  "to": {"x": 0.5, "y": 9.5}, "direction": "south"}
    assert pk.line("pipe", [1, 1], [8, 1], underground=False)["underground"] is False
    p = pk.plan([e], [ln])
    assert p == {"entities": [e], "lines": [ln]}
    assert pk.plan([]) == {"entities": [], "lines": []}


@pytest.mark.parametrize("call,message", [
    (lambda pk: pk.entity("asembling-machine-2", 0, 0),
     "entity: unknown entity name 'asembling-machine-2'"),
    (lambda pk: pk.entity("inserter", 0, 0, "up"), "entity: direction must be one of"),
    (lambda pk: pk.entity("inserter", float("nan"), 0), "entity: x must be a finite number"),
    (lambda pk: pk.entity("inserter", True, 0), "entity: x must be a finite number"),
    (lambda pk: pk.entity("assembling-machine-2", 0, 0, recipe="gear"),
     "entity: unknown recipe name 'gear'"),
    (lambda pk: pk.entity("underground-belt", 0, 0, type="in"), "entity: type must be input"),
    (lambda pk: pk.line("iron-plate", (0, 0), (0, 5)), "line: item 'iron-plate' places no"),
    (lambda pk: pk.line("transport-belt", (0, 0), (5, 5)), "line: start and end must share"),
    (lambda pk: pk.line("transport-belt", (0, 0), "a"), "line: end must be a pair"),
    (lambda pk: pk.plan([{"name": "inserter"}]), "plan: entities[1] needs name, x and y"),
    (lambda pk: pk.inserter("assembling-machine-2"),
     "inserter: 'assembling-machine-2' is a assembling-machine, not an inserter"),
    (lambda pk: pk.underground_max("pipe"), "underground_max: 'pipe' is a pipe, not an"),
    (lambda pk: pk.machine("inserter"), "machine: 'inserter' is a inserter, not a crafting"),
    (lambda pk: pk.recipe("nope"), "recipe: unknown recipe name 'nope'"),
    (lambda pk: pk.centre("inserter", 0.5, 0), "centre: tx must be a whole number"),
    (lambda pk: pk.shift([], 0.5, 0), "shift: dx must be a whole number"),
    (lambda pk: pk.rotate([], 1, (0, 0.5)), "rotate: about must be a tile corner"),
    (lambda pk: pk.mirror([], 0.25), "mirror: about_x must be a whole or a half"),
    (lambda pk: pk.rotate({"entities": [], "belts": []}, 1), "rotate: a plan holds only"),
    (lambda pk: pk.bbox([{"name": "nope", "x": 0, "y": 0}]),
     "bbox: unknown entity name 'nope'"),
])
def test_errors_name_the_call_and_the_value(pk, call, message):
    with pytest.raises((ValueError, TypeError)) as e:
        call(pk)
    assert str(e.value).startswith(message), str(e.value)


def test_no_facts_loaded_is_an_error():
    spec = importlib.util.spec_from_file_location("plankit_empty", script.PLANKIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._load(None)
    with pytest.raises(RuntimeError, match="size: no prototype facts"):
        mod.size("inserter")
    assert mod.turn("north", 1) == "east"  # arithmetic needs no facts


# --- transforms: as many out as in, exactly geometry.transform -------------------------------------

LINE_ITEMS = ("transport-belt", "pipe", "small-electric-pole", "medium-electric-pole",
              "big-electric-pole", "stone-wall", "splitter")


def random_plan(rng: random.Random, gd: GameData, names: list[str]) -> dict:
    ents = []
    for _ in range(rng.randint(0, 8)):
        name = rng.choice(names)
        e = {"name": name, "x": rng.randint(-20, 20) + rng.choice((0, 0.5, 0.3, 0.75)),
             "y": rng.randint(-20, 20) + rng.choice((0, 0.5, 0.2))}
        r = rng.random()
        if r < 0.7:
            e["direction"] = rng.choice(geometry.DIRECTIONS)
        if gd.entities[name].crafting_speed and rng.random() < 0.3:
            e["recipe"] = "iron-gear-wheel"
        if gd.entities[name].type == "underground-belt":
            e["type"] = rng.choice(("input", "output"))
        ents.append(e)
    lines = []
    for _ in range(rng.randint(0, 4)):
        item = rng.choice([i for i in LINE_ITEMS if i in gd.items])
        ax, ay = rng.randint(-15, 15) + 0.5, rng.randint(-15, 15) + 0.5
        n = rng.randint(0, 14) * rng.choice((1, -1))
        bx, by = (ax + n, ay) if rng.random() < 0.5 else (ax, ay + n)
        ln = {"item": item, "from": {"x": ax, "y": ay}, "to": {"x": bx, "y": by}}
        if item == "transport-belt" and rng.random() < 0.5:
            ln["direction"] = rng.choice(geometry.DIRECTIONS)
        if item == "pipe" and rng.random() < 0.3:
            ln["underground"] = False
        lines.append(ln)
    plan = {}
    shape = rng.random()
    if shape < 0.8 or not lines:
        plan["entities"] = ents
    if shape > 0.2 or not ents:
        plan["lines"] = lines
    return plan


def entry_count(p) -> int:
    if isinstance(p, list):
        return len(p)
    return len(p.get("entities") or []) + len(p.get("lines") or [])


def as_list(plan: dict) -> list:
    return list(plan.get("entities") or []) + list(plan.get("lines") or [])


def test_transforms_equal_geometry_transform_on_random_plans(gd, pk):
    names = sorted(n for n, e in gd.entities.items()
                   if e.type not in ("character",) and "rail" not in e.type)
    rng = random.Random(20261209)
    checked = 0
    for _ in range(200):
        plan = random_plan(rng, gd, names)
        n = entry_count(plan)
        q = rng.randint(-2, 5)
        dx, dy = rng.randint(-30, 30), rng.randint(-30, 30)
        cases = [
            (pk.shift(plan, dx, dy), geometry.transform(gd, plan, dx=dx, dy=dy)),
            (pk.rotate(plan, q), geometry.transform(gd, plan, rotate=(q % 4) * 90)),
            (pk.mirror(plan), geometry.transform(gd, plan, mirror=True)),
        ]
        for got, want in cases:
            assert got == want, plan
            assert entry_count(got) == n
        # a list of entries comes back as a list, in its order, with the same entries
        listed = as_list(plan)
        assert pk.rotate(listed, q) == as_list(geometry.transform(gd, plan, rotate=(q % 4) * 90))
        assert len(pk.shift(listed, dx, dy)) == len(listed)
        # bbox is geometry's
        assert pk.bbox(plan) == geometry.bbox(gd, plan)
        # about a point: the in-place result moved by whole tiles
        if n:
            ax, ay = rng.randint(-10, 10), rng.randint(-10, 10)
            about = pk.rotate(plan, q, (ax, ay))
            inplace = pk.rotate(plan, q)
            b1, b2 = pk.bbox(about), pk.bbox(inplace)
            assert about == pk.shift(inplace, b1["x1"] - b2["x1"], b1["y1"] - b2["y1"])
            m = pk.mirror(plan, ax + 0.5)
            assert entry_count(m) == n
            mb, ib = pk.bbox(m), pk.bbox(pk.mirror(plan))
            assert m == pk.shift(pk.mirror(plan), mb["x1"] - ib["x1"], 0)
            checked += 1
    assert checked > 150


def test_transforms_never_change_the_caller_entries(pk):
    plan = {"entities": [{"name": "inserter", "x": 0.5, "y": 0.5, "direction": "north"}],
            "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 2.5},
                       "to": {"x": 6.5, "y": 2.5}}]}
    before = repr(plan)
    pk.rotate(plan, 1)
    pk.mirror(plan)
    pk.shift(plan, 3, 4)
    assert repr(plan) == before


def test_empty_entries(pk, gd):
    assert pk.rotate([], 1) == [] and pk.bbox([]) is None
    assert pk.shift({"entities": []}, 1, 1) == geometry.transform(gd, {"entities": []}, 1, 1)


# --- in the sandbox --------------------------------------------------------------------------------

SCRIPT = '''
import plankit as pk

def layout(params):
    e = pk.entity("assembling-machine-2", params["x"], 0.5, recipe="iron-gear-wheel")
    ln = pk.line("transport-belt", (0.5, 2.5), (5.5, 2.5))
    return pk.rotate(pk.plan([e], [ln]), 1)
'''

BAD_NAME = '''
import plankit

def layout(params):
    return plankit.plan([plankit.entity("asembling-machine-2", 0, 0)])
'''


@macos
async def test_a_script_uses_plankit_with_the_run_facts(gd, pk):
    facts = script.facts(gd)
    res = await script.run(SCRIPT, {"x": 1.5}, facts, name="cell")
    assert res["status"] == "ok", res
    want = pk.rotate(pk.plan([pk.entity("assembling-machine-2", 1.5, 0.5,
                                        recipe="iron-gear-wheel")],
                             [pk.line("transport-belt", (0.5, 2.5), (5.5, 2.5))]), 1)
    assert res["plan"] == want
    assert res["facts_sha256"] == script.facts_sha256(gd)


@macos
async def test_a_plankit_error_names_the_call_in_the_traceback(gd):
    res = await script.run(BAD_NAME, {}, script.facts(gd), name="cell")
    assert res["reason"] == "script_error", res
    err = res["error"]
    assert err["kind"] == "ValueError"
    assert err["message"] == "entity: unknown entity name 'asembling-machine-2'"
    assert err["line"] == 5
    tb = err["traceback"].splitlines()
    assert tb[-1] == "plankit.entity: unknown entity name 'asembling-machine-2'"
    assert "_proto" not in err["traceback"] and "plankit.py" not in str(res)


# --- nothing shipped ------------------------------------------------------------------------------

SELFTEST_SCRIPT = "def layout(params):\n    return {'entities': [], 'lines': []}\n"


def test_no_script_is_shipped():
    assert not [p for p in SRC.rglob("scripts") if p.is_dir()]
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            assert not (isinstance(node, ast.FunctionDef) and node.name == "layout"), path
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                    "def layout" in node.value:
                # the only one: the sandbox self-test's script, which returns an empty plan
                assert path.name == "script.py" and node.value == SELFTEST_SCRIPT, path
    for path in SRC.rglob("*"):
        if path.is_file() and path.suffix not in (".py", ".md", ".sb", ".pyc"):
            raise AssertionError(f"unexpected package file {path}")
    pyproject = (SRC.parent.parent / "pyproject.toml").read_text()
    assert "scripts" not in pyproject.replace("[project.scripts]", "")
