"""ingame/call_report.py (factory-management plan, Task 1; plan_script plan, Task 1) on
hand-written timelines and transcripts."""
import json
import sys
from pathlib import Path

import pytest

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


# --- plan_script plan, Task 1: thinking, entities, copies, scripts --------------------------

CANARY = "canary-7f3e@example.invalid plus a sentence"
CANARY_PARTS = ("canary", "7f3e", "example.invalid", "plus a sentence")


def _ts(s, z="+00:00"):
    """`s` seconds after 10:00, as the timeline (+00:00) or the transcript (Z) writes it."""
    return f"2026-12-09T10:{s // 60:02d}:{s % 60:02d}.000{z}"


def _tc(tool, s, args=None, result=None):
    return {"ts": _ts(s), "kind": "tool_call", "tool": tool, "args": args or {},
            "result": result if result is not None else {"status": "ok"},
            "tick_before": 0, "tick_after": 0}


def _think(*values):
    prev = 0
    out = []
    for v in values:
        out.append({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": v,
                    "estimated_tokens_delta": v - prev if v > prev else v,
                    "session_id": "s", "uuid": "u"})
        prev = v
    return out


def _asst(s, *, ms=None, tool=None, out=3):
    content = []
    if ms is not None:
        content.append({"type": "thinking", "thinking": "", "signature": "x"})
    if tool is not None:
        content.append({"type": "tool_use", "id": "t", "name": f"mcp__factorio__{tool}",
                        "input": {}})
    e = {"type": "assistant", "timestamp": _ts(s, "Z"),
         "message": {"model": "claude-opus-5-5", "content": content,
                     "usage": {"input_tokens": 1, "output_tokens": out,
                               "cache_read_input_tokens": 10,
                               "cache_creation_input_tokens": 2}}}
    if ms is not None:
        e["thinking_duration_ms"] = ms
    return e


def _run(tmp_path, timeline, transcript=None, name="20261209T000000Z-run-1-0", end=True):
    run = tmp_path / name
    run.mkdir()
    with open(run / "timeline.jsonl", "w") as f:
        f.write(json.dumps({"kind": "run_start", "ts": _ts(0)}) + "\n")
        for e in timeline:
            f.write(json.dumps(e) + "\n")
        if end:
            f.write(json.dumps({"kind": "run_end", "ts": _ts(3000)}) + "\n")
    if transcript is not None:
        with open(run / "transcript.jsonl", "w") as f:
            for e in transcript:
                f.write((e if isinstance(e, str) else json.dumps(e)) + "\n")
    return run


def _canary_everywhere():
    c = CANARY
    return [
        {"type": "system", "subtype": "init", "claude_code_version": "2.1.340", "cwd": c,
         "apiKeySource": c, "account": {"email": c, "name": c}, "model": c, "tools": [c],
         c: c, "session_id": c},
        {"type": "user", "timestamp": c, "message": {"role": "user", "content": [
            {"type": "text", "text": c}]}},
        *_think(50, 200),
        {"type": "assistant", "timestamp": _ts(5, "Z"), "thinking_duration_ms": 1200,
         "message": {"model": c, "id": c, "content": [
             {"type": "thinking", "thinking": c, "signature": c}], c: c}},
        {"type": "assistant", "timestamp": _ts(5, "Z"), "message": {"model": "claude-opus-5-5",
         "content": [{"type": "text", "text": c},
                     {"type": "tool_use", "id": c, "name": "mcp__factorio__walk_to",
                      "input": {"why": c, c: c}},
                     {"type": "tool_use", "id": c, "name": c, "input": {"x": c}},
                     {"type": c, c: c}],
         "usage": {"input_tokens": 1, "output_tokens": 2, "service_tier": c, c: 5}}},
        {"type": "user", "timestamp": _ts(6, "Z"), "tool_use_result": c, "message": {
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": c,
                                         "content": [{"type": "text", "text": c}]}]}},
        *_think(50),
        {"type": "assistant", "timestamp": _ts(8, "Z"), "message": {"content": [
            {"type": "tool_use", "id": "x", "name": c, "input": c}]}},
        {"type": c, "subtype": c, "estimated_tokens": c, "thinking_duration_ms": c},
        {"type": "result", "subtype": "success", "result": c, "cwd": c, "is_error": False,
         "usage": {"input_tokens": 3, "output_tokens": 400, c: c}, "modelUsage": {c: {c: 1}},
         "permission_denials": [{"tool_name": c, "tool_input": {c: c}}]},
        "{" + c,
        json.dumps([c, {c: c}]),
    ]


def test_canary_no_transcript_text_reaches_the_output(tmp_path, capsys):
    run = _run(tmp_path, [_tc("walk_to", 7), _tc("scan", 9)], _canary_everywhere())
    numbers = cr.transcript_numbers(run / "transcript.jsonl")
    assert numbers["bad_lines"] == 2 and numbers["claude_code_version"] == "2.1.340"
    dumped = json.dumps(numbers)
    rep = cr.report(run)
    assert cr.main([str(run), "--json"]) == 0
    as_json = capsys.readouterr().out
    assert cr.main([str(run)]) == 0
    as_text = capsys.readouterr().out
    with pytest.raises(ValueError) as err:
        cr.transcript_numbers(run / "transcript.jsonl", strict=True)
    for out in (dumped, json.dumps(rep), as_json, as_text, str(err.value)):
        for part in CANARY_PARTS:
            assert part not in out
    assert "line 12" in str(err.value)
    # The numbers still came through: two thoughts, the tool names whitelisted or "other".
    th = rep["thinking"]
    assert th["thoughts"] == 2 and th["tokens"] == 250
    assert th["longest"] == {"tokens": 200, "ms": 1200, "tool": "walk_to"}
    assert rep["measures"]["result_output_tokens"] == 400
    assert rep["measures"]["models"] == {"claude-opus-5-5": 1}


def test_thoughts_split_on_resets_and_go_to_the_next_tool_and_segment(tmp_path):
    transcript = [
        *_think(50, 150, 300), _asst(9, ms=4000), _asst(9, tool="plan_check"),
        *_think(50, 120), _asst(19, ms=900, tool="build_plan"),
        _asst(28, tool="scan"),                      # no thinking
        *_think(100, 400, 700), _asst(39, ms=7000), _asst(39, tool="insert"),
        *_think(80),                                 # a last thought, no tool after it
    ]
    timeline = [_tc("plan_check", 10), _tc("build_plan", 20),
                {"ts": _ts(21), "kind": "checkpoint", "n": 1, "reason": "research:x",
                 "tick": 100},
                _tc("scan", 30), _tc("insert", 40)]
    th = cr.thoughts(cr.transcript_numbers(_run(tmp_path, timeline, transcript)
                                           / "transcript.jsonl")["entries"])
    assert [(t["tokens"], t["ms"], t["tool"]) for t in th] == [
        (300, 4000, "plan_check"), (120, 900, "build_plan"), (700, 7000, "insert"),
        (80, None, None)]
    rep = cr.report(tmp_path / "20261209T000000Z-run-1-0")
    t = rep["thinking"]
    assert t["tokens"] == 1200 and t["thoughts"] == 4
    assert t["longest"] == {"tokens": 700, "ms": 7000, "tool": "insert"}
    assert t["before_design"] == 300 and t["before_actions"] == 820 and t["before_other"] == 80
    assert t["design_share"] == 0.25
    segs = rep["segments"]
    assert [s["thinking"]["tokens"] for s in segs] == [420, 780]
    assert segs[1]["thinking"]["longest"]["tool"] == "insert"
    assert sum(s["thinking"]["thoughts"] for s in segs) == 4


def test_entities_placed_per_tool(tmp_path):
    fin = "finished"
    timeline = [
        _tc("place", 1, result={"status": fin, "report": {"item": "inserter"}}),
        _tc("place", 2, result={"status": "blocked", "report": {}}),
        _tc("place_line", 3, result={"status": fin, "report": {"placed": [{}] * 5,
                                                                "total": 5}}),
        # an inline plan: report.built lists every placed entry; one cut by trimming
        _tc("build_plan", 4, result={"status": fin, "report": {"total": 4, "built": [{}] * 4,
                                                                "remaining": []}}),
        _tc("build_plan", 5, result={"status": fin, "report": {"built": [{}] * 3},
                                     "trimmed": {"report.built": "40 items, cut to fit"}}),
        # a stored plan in chunks: built_now, else chunk.built
        _tc("build_plan", 6, result={"status": "blocked", "report": {
            "chunk": {"built": 30}, "built": [{}] * 30, "built_now": 31,
            "progress": {"done": False}}}),
        _tc("build_plan", 7, result={"status": fin, "report": {"chunk": {"built": 12},
                                                                "built": [{}] * 12}}),
        _tc("build_plan", 8, result={"status": "yielded", "report": {"chunk": {"built": 9}}}),
        _tc("continue_command", 9, result={"status": fin, "report": {
            "chunk": {"built": 20}, "built_now": 20, "progress": {"done": True}}}),
        _tc("build_plan", 10, result={"status": "error", "reason": "bad_args"}),
        _tc("build_plan", 11, result="not a dict"),
        _tc("walk_to", 12, result={"status": fin, "report": {"built": [1, 2]}}),
    ]
    rep = cr.report(_run(tmp_path, timeline))
    assert rep["entities_placed"] == 1 + 5 + 4 + 40 + 31 + 12 + 20
    assert rep["thinking"] is None and rep["measures"] is None
    assert rep["thinking_per_placed"] is None


def _saved(name, entities, s):
    return {"ts": _ts(s), "kind": "plan_saved", "name": name, "entries": 3,
            "entities": entities, "check": {"ok": True}}


def _built(name, s, done):
    return _tc("build_plan", s, {"plan_name": name},
               {"status": "finished" if done else "blocked",
                "report": {"built_now": 10, "progress": {"done": done}}})


def test_per_copy_windows(tmp_path):
    timeline = [
        _tc("calc_rates", 10), _tc("scan", 20), _tc("plan_check", 30),  # design a: 2 + save
        _saved("a", 20, 39), _tc("plan_save", 40, {"name": "a"}),
        _tc("craft", 50), _built("a", 60, False), _tc("take", 70), _built("a", 80, True),
        _saved("b", 20, 89), _tc("plan_tile", 90, {"plan_name": "a", "save_as": "b"}),
        _built("b", 100, False), _built("b", 110, True),
    ]
    transcript = [
        *_think(1000), _asst(9, ms=1, tool="calc_rates"),
        *_think(500), _asst(39, ms=1, tool="plan_save"),
        *_think(200), _asst(69, ms=1, tool="take"),
        *_think(50), _asst(89, ms=1, tool="plan_tile"),
        *_think(30), _asst(109, ms=1, tool="build_plan"),
    ]
    rep = cr.report(_run(tmp_path, timeline, transcript))
    a, b = rep["copies"]
    assert a == {"name": "a", "saved_by": "plan_save", "copy": False, "entities": 20,
                 "design_calls": 3, "design_thinking": 1500, "build_calls": 4,
                 "build_thinking": 200}
    assert b == {"name": "b", "saved_by": "plan_tile", "copy": True, "entities": 20,
                 # the window since a's save holds a's build too (the take's 200): the stated
                 # approximation
                 "design_calls": 1, "design_thinking": 250, "build_calls": 2,
                 "build_thinking": 30}
    pc = rep["per_copy"]
    assert pc["originals"]["design_calls"] == 3 and pc["copies"]["build_calls"] == 2
    assert rep["entities_planned"] == 40 and rep["entities_placed"] == 40
    assert rep["thinking_per_placed"] == round(1780 / 40, 1)
    assert rep["thinking_per_planned"] == round(1780 / 40, 1)


def test_a_name_saved_again_is_a_copy_and_an_unfinished_build_is_null(tmp_path):
    timeline = [_saved("a", 5, 1), _tc("plan_save", 2, {"name": "a"}), _built("a", 3, False),
                _saved("a", 5, 4), _tc("plan_save", 5, {"name": "a"})]
    rep = cr.report(_run(tmp_path, timeline))
    first, second = rep["copies"]
    assert not first["copy"] and second["copy"]
    assert first["build_calls"] is None and first["design_thinking"] is None
    assert rep["per_copy"]["copies"]["built"] == 0


def test_no_thinking_events_and_no_transcript(tmp_path):
    rep = cr.report(_run(tmp_path, [_tc("scan", 10)], [_asst(9, tool="scan")]))
    assert rep["thinking"]["tokens"] == 0 and rep["thinking"]["thoughts"] == 0
    assert rep["thinking"]["longest"] is None and rep["thinking"]["design_share"] is None
    assert rep["measures"]["result_output_tokens"] is None
    rep = cr.report(_run(tmp_path, [_tc("scan", 10)], name="20261209T000000Z-run-2-0"))
    assert rep["thinking"] is None and rep["segments"][0]["thinking"] is None
    assert rep["thinking_per_planned"] is None
    assert "no transcript" in cr.format_text(rep)


def test_a_live_run_is_refused_unless_live_ok(tmp_path, capsys):
    run = _run(tmp_path, [_tc("scan", 10)], [*_think(60), _asst(9, tool="scan")], end=False)
    with pytest.raises(cr.LiveRun):
        cr.report(run)
    assert cr.main([str(run)]) == 2
    assert "--live-ok" in capsys.readouterr().err
    rep = cr.report(run, live_ok=True)
    assert rep["live"] and rep["thinking"]["tokens"] == 60
    assert cr.main([str(run), "--live-ok"]) == 0
    assert "(live: a snapshot)" in capsys.readouterr().out
    # without a transcript, a live timeline is read as before
    assert cr.report(_run(tmp_path, [_tc("scan", 1)], name="x", end=False))["calls"] == 1


def test_scripts_counted(tmp_path):
    ok = {"status": "ok", "summary": {"entities": 7}}
    timeline = [
        _tc("script_save", 1, {"name": "s"}, {"status": "ok"}),
        _tc("script_save", 2, {"name": "t"}, {"status": "error", "reason": "bad_args"}),
        _tc("script_run", 3, {"name": "s", "params": {"n": 1}}, ok),
        _tc("script_run", 4, {"name": "s", "params": {"n": 1}}, ok),
        _tc("script_run", 5, {"name": "s", "params": {"n": 2}}, ok),
        _tc("script_run", 6, {"name": "s", "params": {"n": 3}},
            {"status": "error", "reason": "timeout"}),
        _tc("script_run", 7, {"code": "x"}, {"status": "error", "reason": "script_error"}),
        _saved("p", 9, 8),
        _tc("script_run", 9, {"name": "s", "params": {"n": 4}, "save_as": "p"},
            {"status": "ok", "saved": "p", "summary": {"entities": 9}}),
    ]
    rep = cr.report(_run(tmp_path, timeline))
    assert rep["scripts"] == {"written": 1, "runs": 6, "reruns_other_params": 2,
                              "errors": {"bad_args": 1, "script_error": 1, "timeout": 1}}
    # three unsaved runs of 7, plus the saved plan's 9 (not counted twice)
    assert rep["entities_planned"] == 3 * 7 + 9
    assert rep["copies"][0]["copy"] and rep["copies"][0]["saved_by"] == "script_run"
    assert set(cr.SCRIPT_TOOLS) <= set(cr.DESIGN_TOOLS)
    # PLANNING_TOOLS already holds the script tools: each design tool is listed once
    assert len(cr.DESIGN_TOOLS) == len(set(cr.DESIGN_TOOLS))
