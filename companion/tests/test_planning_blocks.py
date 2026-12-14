"""blocks: a stored layout script as a component. The probe (block or one-off), the shape and
signature script_list shows, the interface check, placements and the retrospective's item.

tests/data/block_scripts/ holds layout scripts a planner wrote in a real game (game layouts, as
test material): smelt_col (a block: ox, oy move it whole), smelt_col_v2 (x only), stone_out_v1
(y only and a pole at a fixed spot), red_cells (x only), circ_v1 (ox, y0), hightech_v2 (its
defaults are module constants), w_iron_v2 (no origin at all)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from autopilot.planning import blocks as B
from autopilot.planning import script as S
from autopilot.planning.gamedata import GameData

DATA = Path(__file__).parent / "data"
SCRIPTS = DATA / "block_scripts"
macos = pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists(S.SANDBOX_EXEC),
                           reason="the plan_script sandbox is macOS-only (Seatbelt)")


def real(name: str) -> dict:
    return json.loads((SCRIPTS / f"{name}.json").read_text())


@pytest.fixture(scope="module")
def gd():
    return GameData.load(DATA / "game-2.1.25.json")


# --- origin params ---------------------------------------------------------------------------

def test_origin_params_from_the_code():
    assert B.origin_params(real("smelt_col")["code"], None) == {"x": ("ox", 110),
                                                                "y": ("oy", 0)}
    assert B.origin_params(real("circ_v1")["code"], None).keys() == {"x", "y"}
    assert B.origin_params(real("red_cells")["code"], None) == {"x": ("x", -18)}
    assert B.origin_params(real("w_iron_v2")["code"], None) == {}
    # a default named by a module constant (OX = 40.5)
    assert B.origin_params(real("hightech_v2")["code"], None) == {"x": ("ox", 40.5),
                                                                  "y": ("y0", 290.5)}


def test_origin_params_from_a_schema_and_a_pair():
    schema = {"ox": {"type": "int", "default": 4}, "oy": {"type": "number"},
              "n": {"type": "int", "default": 3}}
    assert B.origin_params("", schema) == {"x": ("ox", 4), "y": ("oy", None)}
    assert B.origin_params("def layout(p):\n    at = p.get('origin', [1, -2])\n", None) == {
        "xy": ("origin", [1, -2])}
    assert B.origin_params("def layout(p):\n    return p['nx'], p.get('count', 3)\n",
                           None) == {}
    assert B.origin_params("def layout(p:\n", None) == {}          # unparsable: nothing


def test_shifted_and_origin_of():
    o = {"x": ("ox", 0), "y": ("oy", 0)}
    assert B.shifted(o, {"ox": 1, "oy": 2, "n": 3}, 10, 6) == {"ox": 11, "oy": 8, "n": 3}
    assert B.origin_of(o, {"ox": 1, "oy": 2}) == (1.0, 2.0)
    pair = {"xy": ("at", [0, 0])}
    assert B.shifted(pair, {"at": [1, 2]}, 10, 6) == {"at": [11, 8]}
    assert B.origin_of(pair, {"at": [1, 2]}) == (1.0, 2.0)
    assert B.origin_of({}, {}) is None


def test_unmoved_compares_plans_as_multisets():
    a = {"entities": [{"name": "c", "x": 0.5, "y": 0.5}, {"name": "c", "x": 0.5, "y": 0.5}],
         "lines": [{"item": "b", "from": {"x": 0, "y": 0}, "to": {"x": 3, "y": 0}}]}
    moved = {"entities": [{"name": "c", "x": 10.5, "y": 6.5}] * 2,
             "lines": [{"item": "b", "from": {"x": 10, "y": 6}, "to": {"x": 13, "y": 6}}]}
    assert B.unmoved(a, moved, 10, 6) == (0, 3)
    assert B.unmoved(a, a, 10, 6) == (3, 3)
    half = {"entities": [{"name": "c", "x": 10.5, "y": 6.5}, {"name": "c", "x": 0.5, "y": 0.5}],
            "lines": moved["lines"]}
    assert B.unmoved(a, half, 10, 6) == (1, 3)
    assert B.unmoved(a, {"entities": moved["entities"]}, 10, 6)[0] >= 1


# --- the probe -----------------------------------------------------------------------------

def _runner(code: str, gd, schema=None):
    facts = S.facts(gd)

    async def run(p):
        res = await S.run(code, p, facts, name="t")
        return S.canonical_plan(res["plan"]) if res.get("status") == "ok" else None
    return run


@macos
@pytest.mark.parametrize("name, block, why", [
    ("smelt_col", True, None),
    ("circ_v1", True, None),
    ("hightech_v2", True, None),
    ("smelt_col_v2", False, "no y origin"),
    ("red_cells", False, "no y origin"),
    ("stone_out_v1", False, "1 of 20 entries don't move with y"),
    ("w_iron_v2", False, "no origin parameter"),
])
async def test_probe_on_real_scripts(gd, name, block, why):
    r = real(name)
    found = await B.probe(r["code"], None, {}, _runner(r["code"], gd))
    assert found["block"] is block, found
    if why:
        assert why in found["why"]
    assert found["plan"]["entities"]                       # the defaults' plan comes back


async def test_probe_without_a_runnable_default():
    async def never(p):
        raise AssertionError("not run")
    found = await B.probe("def layout(p):\n    return p['ox'] + p['oy']\n", None, {}, never)
    assert found == {"block": None, "why": "origin param ox has no default to run with",
                     "origin": ["ox", "oy"]}

    async def fails(p):
        return None
    found = await B.probe("def layout(p):\n    return p.get('ox', 1), p.get('oy', 2)\n", None,
                          {}, fails)
    assert found["block"] is None and "fails at its defaults" in found["why"]


def test_static_verdict():
    assert B.static_verdict(real("w_iron_v2")["code"], None)["block"] is False
    assert "no y origin" in B.static_verdict(real("red_cells")["code"], None)["why"]
    assert B.static_verdict(real("smelt_col")["code"], None)["block"] is None


# --- shape and signature ----------------------------------------------------------------------

def test_shape_of_a_smelting_column(gd):
    plan = {"entities": [{"name": "stone-furnace", "x": 3, "y": 1 + 2 * i} for i in range(4)],
            "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 0.5},
                       "to": {"x": 0.5, "y": 7.5}, "direction": "south"}]}
    plan = S.canonical_plan(plan)
    sh = B.shape(gd, plan, (0, 0))
    assert sh["makes"] == ["smelting"] and sh["size"] == "4x8"
    assert sh["edge_in"] == ["0.5,0.5"] and sh["edge_out"] == ["0.5,7.5"]
    asm = {"entities": [{"name": "assembling-machine-1", "x": 1.5, "y": 1.5,
                         "recipe": "iron-gear-wheel"}] * 1 + [
        {"name": "assembling-machine-1", "x": 4.5 + 3 * i, "y": 1.5,
         "recipe": "automation-science-pack"} for i in range(2)], "lines": []}
    assert B.shape(gd, asm, None)["makes"] == ["automation-science-pack", "iron-gear-wheel"]


def test_signature_prefers_the_declared_interface():
    rec = {"name": "smelt", "version": 3, "doc": "x" * 200,
           "probe": {"block": True, "origin": ["ox", "oy"]},
           "shape": {"size": "6x32", "makes": ["smelting"], "edge_in": ["0.5,0.5"]},
           "interface": {"in": [{"item": "iron-ore", "at": [0.5, 0], "rate": 15}],
                         "out": [{"item": "iron-plate", "at": [5.5, 32], "rate": 15}]},
           "placed": [{"plan_sha256": "a"}, {"plan_sha256": "b"}], "rate": {"x": 1}}
    sig = B.signature(rec)
    assert sig == {"name": "smelt", "v": 3, "makes": ["iron-plate"],
                   "in": ["iron-ore@0.5,0 15/s"], "out": ["iron-plate@5.5,32 15/s"],
                   "size": "6x32", "origin": ["ox", "oy"], "placed": 2,
                   "doc": "x" * 87 + "..."}
    del rec["interface"]
    sig = B.signature(rec)
    assert sig["edge_in"] == ["0.5,0.5"] and sig["rate"] == {"x": 1}
    assert sig["makes"] == ["smelting"]
    rec["probe"] = {"block": False, "why": "no origin parameter (ox, oy)"}
    assert B.signature(rec)["one_off"] == "no origin parameter (ox, oy)"
    rec["kind"] = "one-off"
    assert "one_off" not in B.signature(rec) and B.signature(rec)["kind"] == "one-off"


def test_placed_count_falls_back_to_saved_plans_for_old_records():
    assert B.placed_count({"runs": [{"saved_as": "a"}, {"saved_as": "a"}, {"saved_as": "b"},
                                    {}]}) == 2
    assert B.placed_count({"placed": [], "runs": [{"saved_as": "a"}]}) == 0


def test_check_interface():
    ok = {"in": [{"item": "iron-ore", "at": [0, -1]}], "out": [{"item": "water", "at": [1.5, 9],
                                                                "rate": 1200}]}
    assert B.check_interface(ok) == ok and B.check_interface(None) is None
    for bad in ({}, {"inputs": []}, {"in": "x"}, {"in": [{"item": "Iron", "at": [0, 0]}]},
                {"in": [{"item": "a", "at": [0]}]}, {"in": [{"item": "a", "at": [0, 0],
                                                            "rate": -1}]},
                {"in": [{"item": "a", "at": [0, 0], "lane": 1}]},
                {"in": [{"item": "a", "at": [0, 0]}] * 9}):
        with pytest.raises(ValueError):
            B.check_interface(bad)


def test_store_records_a_placement_once_per_plan(tmp_path):
    s = S.ScriptStore(tmp_path)
    s.save("col", "def layout(p):\n    return {}\n")
    assert s.record_placement("col", "a" * 64, "col1", 5) is True
    assert s.record_placement("col", "a" * 64, "col1", 9) is False     # the next chunk
    assert s.record_placement("col", "b" * 64, "col2", 12) is True
    rec = s.load("col")
    assert B.placed_count(rec) == 2 and rec["placed"][0] == {"plan_sha256": "a" * 64,
                                                            "plan": "col1", "tick": 5}
    s.save("col", "def layout(p):\n    return {'entities': []}\n")     # a new version keeps them
    assert B.placed_count(s.load("col")) == 2 and s.load("col")["version"] == 2
    with pytest.raises(KeyError):
        s.record_placement("nope", "a" * 64)


# --- duplicates and the retrospective ---------------------------------------------------------

def _rec(name, makes=None, block=True, kind=None):
    r = {"name": name, "probe": {"block": block}, "shape": {"makes": makes} if makes else {}}
    if kind:
        r["kind"] = kind
    return r


def test_duplicates_by_family_and_by_word_and_product():
    recs = [_rec("smelt_col", ["smelting"]), _rec("smelt_col_v2", ["smelting"]),
            _rec("steel_col_v1", ["smelting"]), _rec("mine_col_v1", ["mining"]),
            _rec("stone_out_v1", ["mining"]), _rec("cu_out_v1", ["mining"]),
            _rec("lab_block_v1", ["research"]), _rec("green_block", ["logistic-science-pack"]),
            _rec("circ_v1", ["electronic-circuit"]), _rec("circ_v2", ["electronic-circuit"])]
    assert B.duplicates(recs) == [["smelt_col", "smelt_col_v2", "steel_col_v1"],
                                  ["circ_v1", "circ_v2"]]
    recs.append(_rec("circ_v3", kind="one-off"))
    assert ["circ_v1", "circ_v2"] in B.duplicates(recs)           # a one-off joins no group


def test_retro_item():
    assert B.retro_item([_rec("a"), _rec("b", ["x"])]) is None
    recs = [_rec("smelt_col", ["smelting"]), _rec("smelt_col_v1", ["smelting"]),
            _rec("w_iron", block=False), _rec("outpost", block=False, kind="one-off")]
    item = B.retro_item(recs)
    assert item["duplicates"] == [["smelt_col", "smelt_col_v1"]]
    assert item["one_offs"] == ["w_iron"] and "Merge" in item["ask"]
    many = [_rec(f"x{i}", block=False) for i in range(9)]
    item = B.retro_item(many)
    assert len(item["one_offs"]) == 6 and item["one_offs_count"] == 9
    assert len(json.dumps(item)) < 700
