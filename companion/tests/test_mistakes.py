import json

from autopilot import mistakes


def err(reason, detail):
    return {"status": "error", "reason": reason, "detail": detail}


def test_failure_key_blanks_numbers_and_ignores_success():
    assert mistakes.failure_key("belt_line", {"status": "ok"}) is None
    k1 = mistakes.failure_key("belt_line", err("bad_args", "belt 120 tiles away, farther than 64"))
    k2 = mistakes.failure_key("belt_line", err("bad_args", "belt 98 tiles away, farther than 64"))
    assert k1 == k2 == ("belt_line", "bad_args", "belt # tiles away, farther than #")
    blocked = {"status": "blocked", "reason": "out_of_reach", "report": {"detail": "9 tiles"}}
    assert mistakes.failure_key("insert", blocked) == ("insert", "out_of_reach", "# tiles")


def test_repeats_flags_the_third_same_failure():
    r = mistakes.Repeats()
    assert r.note("scan", err("bad_args", "unknown entity type stone-furnace")) is None
    assert r.note("walk_to", {"status": "finished"}) is None
    assert r.note("scan", err("bad_args", "unknown entity type stone-furnace")) is None
    text = r.note("scan", err("bad_args", "unknown entity type stone-furnace"))
    assert text and text.startswith("3rd time") and "scan bad_args" in text


def _timeline(tmp_path, results):
    p = tmp_path / "timeline.jsonl"
    with p.open("w") as f:
        for i, (tool, res) in enumerate(results):
            f.write(json.dumps({"kind": "tool_call", "tool": tool, "result": res,
                                "tick_before": i * 600, "tick_after": i * 600 + 60}) + "\n")
    return p


def test_digest_and_prompt_section(tmp_path):
    p = _timeline(tmp_path, [("belt_line", err("bad_args", "farther than 64 tiles"))] * 4
                  + [("pickup", err("out_of_reach", "x"))] * 2 + [("scan", {"status": "ok"})])
    rows = mistakes.digest(p)
    assert rows == [{"tool": "belt_line", "reason": "bad_args",
                     "detail": "farther than # tiles", "count": 4}]
    text = mistakes.prompt_section(p)
    assert "Repeated failures" in text and "belt_line bad_args x4" in text
    assert mistakes.prompt_section(tmp_path / "none.jsonl") == ""


def test_retrospective(tmp_path):
    p = _timeline(tmp_path, [("walk_to", {"status": "finished"})] * 5
                  + [("pickup", err("out_of_reach", "x"))] * 2)
    r = mistakes.retrospective(p)
    assert r["calls"] == 7 and r["failed"] == 2 and r["by_tool"]["walk_to"] == 5
    assert r["top_failures"] == ["pickup out_of_reach x2: x"] and "lesson" in r["ask"]
    assert r["game_minutes"] == round((6 * 600 + 60) / 3600, 1)


def test_report_lessons():
    rep = "DONE fixed power\nbuilt 3 engines\nLesson: offshore pumps need water on 3 sides\n" \
          "- lesson: steam engines take 30 water/s\nLesson: a third"
    assert mistakes.report_lessons(rep) == ["offshore pumps need water on 3 sides",
                                            "steam engines take 30 water/s"]
    assert mistakes.report_lessons(None) == []
