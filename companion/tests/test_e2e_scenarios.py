"""ingame/scenarios.py (the e2e science scenarios, Task 13) without a game: the objectives are the
plan's and the companion's objective check reads their rates; the fake's fixture gives the items
its plans need and room for the copies and a blueprint paste; every scripted call is a tool."""
import sys
from collections import Counter
from pathlib import Path

import pytest

from autopilot import judge
from autopilot.tools import ACTION_TOOLS

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ingame"))
import scenarios as sc  # noqa: E402

TOOLS = set(ACTION_TOOLS) | {"observe_self", "plan_save", "plan_check", "plan_tile", "finished",
                             "notes_write"}


@pytest.mark.parametrize("name", list(sc.SCIENCE))
def test_objective_rate_is_read_by_the_companion(name):
    objective, item, per_s, caps = sc.SCIENCE[name]
    t = judge.parse_objective(objective)
    assert t is not None and (t.item, t.per_s) == (item, per_s)
    assert caps[0] >= 3600 and caps[1] >= 300


def test_caps_are_the_plans():
    assert sc.SCIENCE["red"][3] == (4 * 3600, 600, 240)
    assert sc.SCIENCE["green"][3] == (6 * 3600, 1000, 360)
    assert sc.SCIENCE["copy"][3] == (2 * 3600, 300, None)
    assert sc.SCIENCE["green10"][3] == (16 * 3600, 3000, 960)


@pytest.mark.parametrize("name", list(sc.SCIENCE))
def test_fake_session_and_its_items(name):
    steps, result = sc.fake_steps(name)
    assert "OBJECTIVE COMPLETE" in result
    assert {s["call"] for s in steps} <= TOOLS
    assert all(s["args"].get("why") for s in steps if s["call"] in ACTION_TOOLS)
    plan = next(s["args"]["plan"] for s in steps if s["call"] == "plan_save")
    copies = {"red": 1, "green": 1, "copy": 2, "green10": 10}[name]
    need = Counter(e["name"] for e in plan["entities"])
    have = sc.items_for(name)
    assert all(have[k] == n * copies for k, n in need.items())
    # the machines make the target with the judges' tolerance to spare
    machines = need["assembling-machine-2"] * copies
    assert machines * 0.15 * (5 / 6 if sc.SCIENCE[name][1] == sc.GREEN else 1) \
        >= sc.SCIENCE[name][2]


@pytest.mark.parametrize("name", list(sc.SCIENCE))
def test_trunks_have_room_for_the_copies_and_a_paste(name):
    w = sc.module_width(name)
    for t in sc.trunks(name):
        end = t["x"] + t["length"]
        modules = sc.MODULES_PER_TRUNK if name == "green10" else 3  # original, copy, paste
        assert end >= t["x"] + sc.MODULE_DX + modules * w


def test_tiled_check_ok():
    calls = [{"tool": "plan_check", "args": {"plan_name": "m"}, "result": {"ok": False}},
             {"tool": "plan_check", "args": {"tiled": {"dx": 36, "dy": 0}},
              "result": {"ok": True}}]
    assert sc.tiled_check_ok(calls) is True
    assert sc.tiled_check_ok(calls[:1]) is None
    assert sc.tiled_check_ok([{**calls[1], "result": {"ok": False}}]) is False
