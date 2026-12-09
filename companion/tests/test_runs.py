import json
import logging
import stat
from datetime import datetime, timezone

import pytest

from autopilot.runs import Run

T0 = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 8, 13, 0, 0, tzinfo=timezone.utc)


def _entries(run):
    return [json.loads(line) for line in (run.dir / "timeline.jsonl").read_text().splitlines()]


def test_create_writes_setup_and_run_start(tmp_path):
    r = Run.create(tmp_path, "run-1", "chop a tree", {"seed": 42}, {"model": "m"}, now=T0)
    assert r.dir_name == "20261208T120000Z-run-1" and r.dir == tmp_path / r.dir_name
    setup = json.loads((tmp_path / "20261208T120000Z-run-1/setup.json").read_text())
    assert setup["seed"] == 42 and setup["model"] == "m" and setup["run_id"] == "run-1"
    first = json.loads((r.dir / "timeline.jsonl").read_text().splitlines()[0])
    assert first["kind"] == "run_start" and first["objective"] == "chop a tree"
    assert first["run_id"] == "run-1" and first["setup"]["seed"] == 42
    assert (r.dir / "notes.md").read_text() == ""
    assert r.run_id == "run-1" and r.objective == "chop a tree"


def test_run_dir_is_private(tmp_path):
    r = Run.create(tmp_path / "runs", "run-1", "x", {}, {}, now=T0)
    assert stat.S_IMODE(r.dir.stat().st_mode) == 0o700


def test_same_second_same_run_id_does_not_clobber(tmp_path):
    a = Run.create(tmp_path, "run-1", "first", {}, {}, now=T0)
    b = Run.create(tmp_path, "run-1", "second", {}, {}, now=T0)
    assert a.dir != b.dir and b.dir_name.startswith("20261208T120000Z-run-1")
    assert _entries(a)[0]["objective"] == "first"
    assert _entries(b)[0]["objective"] == "second"
    assert Run.open(tmp_path, "run-1").dir == b.dir


def test_tool_call_entries_are_one_line_each(tmp_path):
    r = Run.create(tmp_path, "run-1", "x", {}, {}, now=T0)
    for i in range(3):
        r.timeline.record("tool_call", tool="walk_to", args={"x": i, "y": 0}, why="line\nbreak",
                          result={"status": "finished"}, tick_before=10, tick_after=20,
                          duration_s=0.5)
    lines = (r.dir / "timeline.jsonl").read_text().splitlines()
    assert len(lines) == 4
    calls = [json.loads(line) for line in lines[1:]]
    assert [c["args"]["x"] for c in calls] == [0, 1, 2]
    assert calls[0]["why"] == "line\nbreak" and calls[0]["tick_after"] == 20
    assert r.timeline_entries()[-1]["tool"] == "walk_to"


def test_notes_write_replaces_and_logs(tmp_path):
    r = Run.create(tmp_path, "run-1", "x", {}, {}, now=T0)
    assert r.notes_read() == ""
    r.notes_write("first")
    r.notes_write("second\nline")
    assert r.notes_read() == "second\nline"
    assert (r.dir / "notes.md").read_text() == "second\nline"
    notes = [e for e in _entries(r) if e["kind"] == "notes"]
    assert [n["text"] for n in notes] == ["first", "second\nline"]


def test_open_existing_run_appends(tmp_path):
    r = Run.create(tmp_path, "run-1", "chop", {"seed": 1}, {}, now=T0)
    r.notes_write("remember the tree")
    r.timeline.record("run_end", reason="suspended", session_id="sess-1")
    again = Run.open(tmp_path, r.dir_name)
    assert again.dir == r.dir and again.run_id == "run-1" and again.objective == "chop"
    assert again.setup["seed"] == 1 and again.notes_read() == "remember the tree"
    again.timeline.record("error", message="after resume")
    kinds = [e["kind"] for e in _entries(again)]
    assert kinds == ["run_start", "notes", "run_end", "error"]
    assert _entries(again)[2]["session_id"] == "sess-1"


def test_open_by_bare_run_id_picks_most_recent(tmp_path):
    Run.create(tmp_path, "run-5-1", "old", {}, {}, now=T0)
    new = Run.create(tmp_path, "run-5-1", "new", {}, {}, now=T1)
    Run.create(tmp_path, "run-5-10", "other", {}, {}, now=T1)  # prefix of nothing, not a match
    assert Run.open(tmp_path, "run-5-1").dir == new.dir


def test_open_unknown_run_errors(tmp_path):
    Run.create(tmp_path, "run-1", "x", {}, {}, now=T0)
    with pytest.raises(FileNotFoundError):
        Run.open(tmp_path, "run-2")
    with pytest.raises(FileNotFoundError):
        Run.open(tmp_path / "missing", "run-1")


@pytest.mark.parametrize("bad", ["", "../x", "a/b", ".", ".."])
def test_open_rejects_path_like_names(tmp_path, bad):
    with pytest.raises((ValueError, FileNotFoundError)):
        Run.open(tmp_path, bad)


def test_bad_run_id_rejected(tmp_path):
    for bad in ["", "../escape", "a/b"]:
        with pytest.raises(ValueError):
            Run.create(tmp_path, bad, "x", {}, {}, now=T0)


@pytest.mark.parametrize("active", [
    {"base": "2.0.77", "space-age": "2.0.77", "quality": "2.0.77", "elevated-rails": "2.0.77",
     "flib": "0.16.2", "AutoSwitchTechs": "1.0"},
    ["base", "space-age", "quality", "elevated-rails", "flib", "AutoSwitchTechs"],
])
def test_extra_mods_recorded_and_warned(tmp_path, caplog, active):
    with caplog.at_level(logging.WARNING, logger="autopilot.runs"):
        r = Run.create(tmp_path, "run-1", "x", {"active_mods": active}, {}, now=T0)
    assert r.setup["extra_mods"] == ["AutoSwitchTechs", "flib"]
    assert json.loads((r.dir / "setup.json").read_text())["extra_mods"] == ["AutoSwitchTechs", "flib"]
    assert any("flib" in rec.getMessage() for rec in caplog.records)


def test_no_extra_mods_no_warning(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="autopilot.runs"):
        r = Run.create(tmp_path, "run-1", "x", {"active_mods": {
            "base": "2.0", "space-age": "2.0", "claude-autopilot": "0.1.0"}}, {}, now=T0)
    assert r.setup["extra_mods"] == []
    assert not caplog.records


def test_extra_mods_absent_without_active_mods(tmp_path):
    r = Run.create(tmp_path, "run-1", "x", {"seed": 1}, {}, now=T0)
    assert "extra_mods" not in r.setup


def test_default_clock_names_dir_with_utc_timestamp(tmp_path):
    r = Run.create(tmp_path, "run-1", "x", {}, {})
    stamp = r.dir_name.split("-", 1)[0]
    parsed = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    assert abs((datetime.now(timezone.utc) - parsed).total_seconds()) < 5


def test_open_by_run_id_orders_suffixes_numerically(tmp_path):
    runs = [Run.create(tmp_path, "run-1", f"n{i}", {}, {}, now=T0) for i in range(11)]
    assert runs[-1].dir_name.endswith("_11")
    assert Run.open(tmp_path, "run-1").dir == runs[-1].dir


def test_scripts_dir_follows_the_lineage_like_plans_dir(tmp_path):
    lid = "c" * 32
    a = Run.create(tmp_path, "run-1", "x", {"lineage_id": lid}, {}, now=T0)
    assert a.scripts_dir == tmp_path / "lineages" / lid / "scripts"
    assert a.scripts_dir.parent == a.plans_dir.parent == a.lineage_dir
    assert Run.open(tmp_path, a.dir_name).scripts_dir == a.scripts_dir           # a resume
    from_save = Run.create(tmp_path, "run-7", "x", {"lineage_id": lid}, {}, now=T1)
    assert from_save.scripts_dir == a.scripts_dir                                # a checkpoint
    other = Run.create(tmp_path, "run-1", "x", {"lineage_id": "d" * 32}, {}, now=T1)
    assert other.scripts_dir != a.scripts_dir                                    # a fresh map
    none = Run.create(tmp_path, "run-1", "x", {"seed": 1}, {}, now=T1)
    assert none.scripts_dir == none.dir / "scripts"                              # no lineage
    bad = Run.create(tmp_path, "run-1", "x", {"lineage_id": "../../etc"}, {}, now=T1)
    assert bad.scripts_dir == bad.dir / "scripts"
    assert not a.scripts_dir.exists()          # made by the store on the first save only


def test_script_kinds_are_timeline_kinds(tmp_path):
    r = Run.create(tmp_path, "run-1", "x", {}, {}, now=T0)
    r.timeline.record("script_saved", name="col", bytes=120, code_sha256="a" * 64)
    r.timeline.record("script_deleted", name="col")
    kinds = [e["kind"] for e in _entries(r)]
    assert kinds[-2:] == ["script_saved", "script_deleted"]
