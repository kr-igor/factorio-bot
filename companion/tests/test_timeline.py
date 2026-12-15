import json
import threading
from datetime import datetime
from pathlib import Path

import pytest

from autopilot.timeline import KINDS, Timeline


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_record_appends_one_line_with_ts_and_kind(tmp_path):
    t = Timeline(tmp_path / "timeline.jsonl")
    t.record("error", message="boom")
    (e,) = _lines(tmp_path / "timeline.jsonl")
    assert e["kind"] == "error" and e["message"] == "boom"
    assert datetime.fromisoformat(e["ts"]).utcoffset().total_seconds() == 0


def test_unknown_kind_rejected_and_nothing_written(tmp_path):
    t = Timeline(tmp_path / "timeline.jsonl")
    with pytest.raises(ValueError):
        t.record("chat", text="hi")
    assert not (tmp_path / "timeline.jsonl").exists() or (tmp_path / "timeline.jsonl").read_text() == ""


def test_kinds_are_the_planned_set():
    assert set(KINDS) == {"run_start", "tool_call", "notes", "run_end", "error",
                          "claude_init", "run_resume", "plan_saved", "plan_deleted",
                          "checkpoint", "notes_snapshot", "summary", "compaction", "isolation",
                          "objective_check", "script_saved", "script_deleted", "goal", "perf",
                          "give_up_review", "decision", "continue", "lesson", "fresh_session",
                          "handoff", "wiki", "usage", "delegation", "spm", "area_notes",
                          "specialist_alert", "specialist_triage", "modules", "orientation",
                          "focus", "sweep", "defence_review"}


def test_ts_field_cannot_be_overridden(tmp_path):
    with pytest.raises(ValueError):
        Timeline(tmp_path / "t.jsonl").record("error", ts="yesterday")


def test_non_json_values_are_stringified(tmp_path):
    t = Timeline(tmp_path / "t.jsonl")
    t.record("tool_call", tool="scan", args={"where": tmp_path}, result=object())
    (e,) = _lines(tmp_path / "t.jsonl")
    assert e["args"]["where"] == str(tmp_path)
    assert isinstance(e["result"], str)


def test_each_record_is_on_disk_immediately(tmp_path):
    t = Timeline(tmp_path / "t.jsonl")
    t.record("error", n=1)
    assert len(_lines(tmp_path / "t.jsonl")) == 1  # read by another handle, no close/flush call
    t.record("error", n=2)
    assert [e["n"] for e in _lines(tmp_path / "t.jsonl")] == [1, 2]


def test_concurrent_records_do_not_interleave(tmp_path):
    t = Timeline(tmp_path / "t.jsonl")
    big = "x" * 20000

    def write(i):
        for j in range(25):
            t.record("tool_call", tool="w", args={"i": i, "j": j}, why=big)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    entries = _lines(tmp_path / "t.jsonl")
    assert len(entries) == 200 and all(e["why"] == big for e in entries)


def test_entries_reads_back(tmp_path):
    t = Timeline(tmp_path / "t.jsonl")
    assert t.entries() == []
    t.record("notes", text="a\nb")
    assert t.entries()[0]["text"] == "a\nb"
