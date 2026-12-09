"""ingame/call_report.py (factory-management plan, Task 1) on hand-written timelines."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ingame"))
import call_report as cr  # noqa: E402


def _call(tool, **extra):
    entry = {"ts": "t", "kind": "tool_call", "args": {}, "result": {"status": "finished"},
             "tick_before": 0, "tick_after": 0, **extra}
    if tool is not None:
        entry["tool"] = tool
    return entry


def _cp(n, reason, tick):
    return {"ts": "t", "kind": "checkpoint", "n": n, "name": f"autopilot-x-{n}", "reason": reason,
            "ok": True, "tick": tick, "paused": True}


def _write(tmp_path, entries, name="20261209T000000Z-run-1-0"):
    run = tmp_path / name
    run.mkdir()
    with open(run / "timeline.jsonl", "w") as f:
        f.write(json.dumps({"kind": "run_start", "ts": "t"}) + "\n")
        for e in entries:
            f.write(json.dumps(e) + "\n")
        f.write(json.dumps({"kind": "run_end", "ts": "t"}) + "\n")
    return run


def test_empty_run(tmp_path):
    rep = cr.report(_write(tmp_path, []))
    assert rep["run"] == "20261209T000000Z-run-1-0"
    assert rep["calls"] == 0 and rep["by_tool"] == {}
    assert rep["insert_take_share"] == 0.0
    assert rep["status_calls"] == 0 and rep["serviceable_sequences"] == 0
    assert [s["segment"] for s in rep["segments"]] == ["whole run"]
    assert rep["segments"][0]["calls"] == 0
    assert "0 calls" in cr.format_text(rep)


def test_two_sequences_split_by_craft(tmp_path):
    tools = ["walk_to", "insert", "insert", "scan", "take",  # 4 calls (scan doesn't break)
             "craft",
             "take", "walk_to", "take",                      # 3 calls
             "build_plan",
             "insert",                                       # alone: not service-able
             "mine",
             "walk_to", "walk_to"]                           # no transfer: not service-able
    rep = cr.report(_write(tmp_path, [_call(t) for t in tools]))
    assert rep["calls"] == 14
    assert rep["insert_take"] == 6
    assert rep["insert_take_share"] == round(6 / 14, 3)
    assert rep["serviceable_sequences"] == 2
    assert rep["serviceable_calls"] == 7
    assert rep["serviceable_saving"] == 5
    assert rep["longest_sequence"] == 4
    assert rep["by_tool"]["insert"] == 3 and rep["by_tool"]["walk_to"] == 4


def test_status_calls_count_checks_not_followed_by_an_action(tmp_path):
    tools = ["power", "insert",          # acted on
             "area_status", "plan_rates",  # status call: planning next
             "entity", "wait",           # status call: a wait is not acting
             "scan", "craft",            # scan is no status tool
             "finished"]                 # status call: the run ends
    rep = cr.report(_write(tmp_path, [_call(t) for t in tools]))
    assert rep["status_tool_calls"] == 4
    assert rep["status_calls"] == 3
    assert rep["status_acted"] == 1
    assert rep["status_by_tool"] == {"area_status": 1, "entity": 1, "finished": 1}


def test_checkpoint_splitting(tmp_path):
    entries = [_call("insert"), _call("take"), _call("power"),
               _cp(1, "research:automation", 100),
               _call("take"), _call("craft"),
               _cp(2, "research:logistics", 200),
               _call("insert"), _call("insert"), _call("walk_to")]
    rep = cr.report(_write(tmp_path, entries))
    segs = rep["segments"]
    assert [s["segment"] for s in segs] == ["checkpoint 1 (research:automation)",
                                            "checkpoint 2 (research:logistics)",
                                            "after the last checkpoint"]
    assert [s["tick"] for s in segs] == [100, 200, None]
    assert [s["calls"] for s in segs] == [3, 2, 3]
    assert sum(s["calls"] for s in segs) == rep["calls"] == 8
    # insert, take, (power), take is one sequence across the checkpoint: it belongs to the
    # segment where it starts.
    assert [s["serviceable_sequences"] for s in segs] == [1, 0, 1]
    assert [s["serviceable_saving"] for s in segs] == [2, 0, 2]
    assert rep["serviceable_saving"] == 4
    # power was followed by a take (acting), so it is no status call.
    assert segs[0]["status_tool_calls"] == 1 and segs[0]["status_calls"] == 0


def test_run_ending_on_a_checkpoint_has_no_empty_tail(tmp_path):
    rep = cr.report(_write(tmp_path, [_call("craft"), _cp(1, "run_end", 50)]))
    assert [s["segment"] for s in rep["segments"]] == ["checkpoint 1 (run_end)"]


def test_a_result_without_tool(tmp_path):
    entries = [_call("insert"), _call(None), _call("take"),
               {"ts": "t", "kind": "tool_call", "tool": "", "result": "error text"}]
    rep = cr.report(_write(tmp_path, entries))
    assert rep["calls"] == 4
    assert rep["by_tool"] == {cr.NO_TOOL: 2, "insert": 1, "take": 1}
    # An unknown call may have been an action: it breaks the sequence.
    assert rep["serviceable_sequences"] == 0


def test_bad_lines_are_skipped(tmp_path):
    run = _write(tmp_path, [_call("take"), _call("take")])
    with open(run / "timeline.jsonl", "a") as f:
        f.write("\n{not json\n[1, 2]\n")
    rep = cr.report(run)
    assert rep["calls"] == 2 and rep["serviceable_saving"] == 1


def test_cli_json_and_text(tmp_path, capsys):
    run = _write(tmp_path, [_call("walk_to"), _call("take"), _call("power")])
    assert cr.main([str(run), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and data[0]["run"] == run.name
    assert data[0]["serviceable_saving"] == 1 and data[0]["status_calls"] == 1
    assert cr.main([str(run / "timeline.jsonl")]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"== {run.name}") and "by tool:" in out
    assert cr.main([str(tmp_path / "missing")]) == 2


def test_tool_lists_are_the_companions():
    from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS
    assert set(cr.STATUS_TOOLS) <= set(OBSERVATION_TOOLS)
    assert set(cr.SEQUENCE_TOOLS) <= set(ACTION_TOOLS)
    assert "wait" not in cr.ACTING_TOOLS and "insert" in cr.ACTING_TOOLS
