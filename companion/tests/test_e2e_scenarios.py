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
    assert sc.tiled_check(calls) == {"ok": True, "method": "plan_check_tiled",
                                     "by_method": {"plan_check_tiled": 1}}
    assert sc.tiled_check_ok(calls[:1]) is None
    assert sc.tiled_check_ok([{**calls[1], "result": {"ok": False}}]) is False


def _transform(tool, ok, status="ok", check=True):
    r = {"status": status, "saved": "copy", "summary": {}}
    if check:
        r["check"] = {"ok": ok, "errors": 0 if ok else 2, "warnings": 6}
    return {"tool": tool, "args": {"plan_name": "m", "dx": 31, "dy": 0, "save_as": "copy"},
            "result": r}


@pytest.mark.parametrize("tool", ["plan_transform", "plan_tile"])
def test_tiled_check_accepts_a_transform_or_tile_whose_check_is_ok(tool):
    t = sc.tiled_check([_transform(tool, False), _transform(tool, True)])
    assert t == {"ok": True, "method": tool, "by_method": {tool: 1}}
    assert sc.tiled_check_ok([_transform(tool, False)]) is False
    # no check (no save_as: an inline plan) or a blocked call is no copy check
    assert sc.tiled_check([_transform(tool, True, check=False)]) is None
    assert sc.tiled_check([_transform(tool, True, status="blocked")]) is None


def test_tiled_check_names_the_first_ok_method():
    calls = [_transform("plan_transform", True),
             {"tool": "plan_check", "args": {"tiled": {"dx": 4, "dy": 0}},
              "result": {"ok": True}}]
    t = sc.tiled_check(calls)
    assert t["method"] == "plan_transform"
    assert t["by_method"] == {"plan_transform": 1, "plan_check_tiled": 1}


def crossing(into, lanes, mapping="same", rate=7.5):
    return {"at": {"x": into[0] - 1, "y": into[1]}, "into": {"x": into[0], "y": into[1]},
            "map": mapping, "lane_rate": rate, "lanes": lanes}


def test_plan_inputs_full_lanes_in_the_proportions_seen():
    io = {"belts": {"crossings": [crossing((8.5, 57.5), {
        "left": {"iron-plate": 3.0}, "right": {"copper-plate": 2.0, "iron-plate": 2.0}})],
        "picked": [], "heads": [], "mirror": []}, "sources": [], "fluids": []}
    assert sc.plan_inputs(io) == {"8.5,57.5": [
        {"iron-plate": 7.5, "lane": "left"},
        {"copper-plate": 3.75, "iron-plate": 3.75, "lane": "right"}]}


def test_plan_inputs_side_load_goes_onto_one_lane():
    io = {"belts": {"crossings": [crossing((3.5, 0.5), {
        "left": {"coal": 2.0}, "right": {"coal": 2.0}}, mapping="right", rate=15)]},
        "sources": [], "fluids": []}
    assert sc.plan_inputs(io) == {"3.5,0.5": [{"coal": 15.0, "lane": "right"}]}


def test_plan_inputs_follow_the_live_belts_to_the_plans_tile():
    """Claude's copy run: iron side-loads from the north onto the plan's first belt; copper runs
    in on a belt the stored plan lacks (8.5,58.5) that side-loads it from the south."""
    plan = {"lines": [{"item": "transport-belt", "from": {"x": 8.5, "y": 57.5},
                       "to": {"x": 26.5, "y": 57.5}, "direction": "east"}]}
    iron = {"at": {"x": 8.5, "y": 56.5}, "into": {"x": 8.5, "y": 57.5}, "map": "left",
            "lane_rate": 7.5, "lanes": {"left": {"iron-plate": 4}, "right": {"iron-plate": 2}},
            "path": [{"x": 9.5, "y": 57.5, "map": "same"}]}
    copper = {"at": {"x": 7.5, "y": 58.5}, "into": {"x": 8.5, "y": 58.5}, "map": "same",
              "lane_rate": 7.5, "lanes": {"left": {}, "right": {"copper-plate": 0.5}},
              "path": [{"x": 8.5, "y": 57.5, "map": "right"}]}
    io = {"belts": {"crossings": [iron, copper]}, "sources": [], "fluids": []}
    assert sc.plan_inputs(io, plan) == {"8.5,57.5": [{"iron-plate": 7.5, "lane": "left"},
                                                     {"copper-plate": 7.5, "lane": "right"}]}
    # never reaching the plan's belts: no inputs a plan can state
    lost = {**copper, "path": []}
    assert sc.plan_inputs({**io, "belts": {"crossings": [iron, lost]}}, plan) is None
    # two inputs on one lane share it
    both = {**copper, "lanes": {"right": {"iron-plate": 1}}, "path": [
        {"x": 8.5, "y": 57.5, "map": "left"}]}
    assert sc.plan_inputs({**io, "belts": {"crossings": [iron, both]}}, plan) == {
        "8.5,57.5": [{"iron-plate": 7.5, "lane": "left"}]}


def test_plan_belt_tiles():
    plan = {"entities": [{"name": "underground-belt", "x": 3.5, "y": 0.5},
                         {"name": "inserter", "x": 1.5, "y": 1.5}],
            "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 0.5},
                       "to": {"x": 2.5, "y": 0.5}}]}
    assert sc.plan_belt_tiles(plan) == {"0.5,0.5", "1.5,0.5", "2.5,0.5", "3.5,0.5"}


@pytest.mark.parametrize("extra", [
    {"picked": [{"at": {"x": 1.5, "y": 0.5}}]},
    {"sources": [{"kind": "chest", "at": {"x": 1.5, "y": 0.5}, "items": {"coal": 1}}]},
    {"fluids": [{"entity": {"x": 1.5, "y": 0.5}, "fluid": "water"}]},
    {"no_crossings": True},
])
def test_plan_inputs_none_when_a_plan_cannot_state_them(extra):
    io = {"belts": {"crossings": [] if extra.get("no_crossings") else
                    [crossing((8.5, 57.5), {"left": {"iron-plate": 1}})],
                    "picked": extra.get("picked", [])},
          "sources": extra.get("sources", []), "fluids": extra.get("fluids", [])}
    assert sc.plan_inputs(io) is None


def small_module():
    """Two assembling machines 2 on red science below a belt the module's own, with an
    underground pair in it (the in-game copy test's module)."""
    x0, y = 14, -130
    plan = sc.module(x0, y, sc.RED, 2)
    plan["lines"] = [{"item": "transport-belt", "from": {"x": x0 + 0.5, "y": y + 0.5},
                      "to": {"x": x0 + 2.5, "y": y + 0.5}, "direction": "east"},
                     {"item": "transport-belt", "from": {"x": x0 + 6.5, "y": y + 0.5},
                      "to": {"x": x0 + 7.5, "y": y + 0.5}, "direction": "east"}]
    plan["entities"] += [
        {"name": "underground-belt", "x": x0 + 3.5, "y": y + 0.5, "direction": "east",
         "type": "input"},
        {"name": "underground-belt", "x": x0 + 5.5, "y": y + 0.5, "direction": "east",
         "type": "output"}]
    io = {"belts": {"crossings": [crossing((x0 + 0.5, y + 0.5), {
        "left": {"copper-plate": 4.0}, "right": {"iron-gear-wheel": 4.0}})]},
        "sources": [], "fluids": []}
    return plan, io


def test_plan_rate_of_the_stored_plan_fed_its_inputs():
    plan, io = small_module()
    r = sc.plan_rate(plan, io, sc.RED)
    assert r["per_s"] == pytest.approx(0.3, rel=0.02), r
    assert r["inputs"] == {"14.5,-129.5": [{"copper-plate": 7.5, "lane": "left"},
                                           {"iron-gear-wheel": 7.5, "lane": "right"}]}
    starved = sc.plan_rate(plan, {**io, "belts": {"crossings": [crossing(
        (14.5, -129.5), {"left": {"copper-plate": 1.0}})]}}, sc.RED)
    assert starved["per_s"] is None and "no automation-science-pack" in starved["why"]
    assert sc.plan_rate(None, io, sc.RED)["per_s"] is None
    assert sc.plan_rate(plan, {"belts": {"crossings": []}}, sc.RED)["per_s"] is None


class FakeJudgeServer:
    """dev_science_check / ap_poll / ap_setup / dev_run_ticks as the judges use them: the game
    runs 600 ticks per poll."""

    def __init__(self):
        self.tick = 1000
        self.checks = {}
        self.calls = []

    def rcon(self, cmd, args):
        self.calls.append((cmd, dict(args)))
        if cmd == "ap_poll":
            self.tick += 600
            return {"tick": self.tick, "paused": False, "state": "idle"}
        if cmd == "ap_setup":
            return {"game_speed": 4}
        if cmd == "dev_science_check":
            if "id" in args:
                c = self.checks[args["id"]]
                if self.tick < c["end_tick"]:
                    return {"pending": True}
                return {"rate_per_s": c["rate"], "start_tick": c["start_tick"],
                        "end_tick": c["end_tick"], "machines": {"total": 4, "placed_by_run": 4}}
            i = len(self.checks) + 1
            rate = 2.0 if i == 1 else 0.7
            self.checks[i] = {"start_tick": self.tick, "end_tick": self.tick + 36000,
                              "rate": rate}
            return {"ok": True, "id": i, "start_tick": self.tick,
                    "end_tick": self.tick + 36000}
        raise AssertionError(cmd)


def test_sustained_judge_starts_twenty_game_minutes_after_the_first(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    h = FakeJudgeServer()
    first = sc.science_judge(h, "copy")
    sus = sc.sustained_judge(h, "copy", first)
    assert first["rate_met"] is True and sus["rate_met"] is False
    assert sus["start_tick"] >= first["end_tick"] + 20 * 3600
    assert sus["gap_s"] == 1200 and sus["target_per_s"] == 2.0


def test_e2e_judges_count_the_sustained_check_toward_ok(monkeypatch):
    import e2e
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    h = FakeJudgeServer()
    monkeypatch.setattr(sc, "pollution", lambda h: {"total": 0})
    summary, checks = {}, {}
    e2e.science_judges(h, "green", summary, checks, [], None, None, None)
    assert checks == {"judge_rate_met": True, "judge_machines_placed_by_run": True,
                      "judge_sustained_rate_met": False}
    assert summary["informational_checks"] == {}
    assert summary["judge_sustained"]["rate_per_s"] == 0.7


def test_e2e_judges_sustained_informational_keeps_it_out_of_ok(monkeypatch):
    import e2e
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    h = FakeJudgeServer()
    monkeypatch.setattr(sc, "pollution", lambda h: {"total": 0})
    summary, checks = {}, {}
    e2e.science_judges(h, "green", summary, checks, [], None, None, None,
                       sustained_informational=True)
    assert checks == {"judge_rate_met": True, "judge_machines_placed_by_run": True}
    assert summary["informational_checks"] == {"judge_sustained_rate_met": False}


def test_e2e_judges_without_a_sustained_window(monkeypatch):
    import e2e
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "pollution", lambda h: {"total": 0})
    summary, checks = {}, {}
    e2e.science_judges(FakeJudgeServer(), "green", summary, checks, [], None, None, None,
                       sustained_gap_s=None)
    assert "judge_sustained_rate_met" not in checks and "judge_sustained" not in summary


@pytest.mark.parametrize("argv", [
    ["copy", "--judge-only"],                                  # no save
    ["chop", "--judge-only", "--from-save", "s"],              # not a science scenario
    ["copy", "--judge-only", "--from-save", "s", "--fake"],
    ["copy", "--from-save", "s", "--lineage-id", "abcdefgh"],  # lineage without judge-only
    ["copy", "--from-save", "s", "--sustained-informational"],  # informational: judge-only
    ["script_copy", "--fake"],                                 # script_copy: always fake
    ["script_copy", "--from-save", "s"],                       # script_copy: a fresh map
    ["script_copy", "--resume", "r"],
])
def test_judge_only_arguments(argv):
    import e2e
    with pytest.raises(SystemExit):
        e2e.main(argv)


def test_judge_only_runs_no_claude(monkeypatch, tmp_path):
    import e2e
    seen = {}

    def fake_judge_only(*a, **k):
        seen["args"] = a
        return {"ok": True}

    monkeypatch.setattr(e2e, "judge_only", fake_judge_only)
    monkeypatch.setattr(e2e, "run", lambda *a, **k: pytest.fail("a run was started"))
    monkeypatch.setattr(e2e, "E2E_DIR", tmp_path)
    assert e2e.main(["copy", "--judge-only", "--from-save", "autopilot-x", "--module-plan",
                     "m", "--lineage-id", "abcdefgh12", "--speed", "4"]) == 0
    assert (tmp_path / "copy-judge-only-summary.json").exists()
    assert seen["args"] == ("copy", "autopilot-x", "m", "abcdefgh12", 4.0, None, 1200.0, False)


def test_script_copy_sessions_call_tools_and_dispatch(monkeypatch, tmp_path):
    from autopilot.tools import PLANNING_TOOLS
    import e2e
    first, second = sc.script_copy_sessions(10, 20)
    known = set(ACTION_TOOLS) | set(PLANNING_TOOLS) | {"area_status"}
    assert {s["call"] for s in first + second} <= known
    assert all(s["args"].get("why") for s in first + second if s["call"] in ACTION_TOOLS)
    monkeypatch.setattr(e2e, "run_script_copy", lambda speed: {"ok": True, "speed": speed})
    monkeypatch.setattr(e2e, "run", lambda *a, **k: pytest.fail("the science run was started"))
    monkeypatch.setattr(e2e, "E2E_DIR", tmp_path)
    assert e2e.main(["script_copy", "--speed", "2"]) == 0
    assert (tmp_path / "script_copy-summary.json").exists()
