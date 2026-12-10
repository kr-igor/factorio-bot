"""Long runs against the real game (server-only harness): game speed (dev_speed, recorded by
ap_setup), the companion daemon with fake_claude crossing a tool-call cap (checkpoint save written,
the game left paused in the run: this test runs with pause_while_thinking), resumed with a raised cap to the end (end save before ap_end),
and a second server started from the cap's checkpoint (`harness.start(save=...)`, as
`e2e.py --from-save`): the same game lineage, the tick it was saved at.

Fake Claude only (tests/fake_claude.py): no usage.
"""
import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

from autopilot.config import Settings
from autopilot.daemon import Daemon
from autopilot.runs import Run
from test_ingame_actions import end_any_run, open_ground, poll

TESTS = Path(__file__).resolve().parents[1] / "tests"
sys.path.insert(0, str(TESTS))
from fake_claude import FakeClaude  # noqa: E402

FAKE_CLAUDE = TESTS / "fake_claude.py"


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 1})
    yield harness
    harness.rcon("dev_speed", {"speed": 1})
    end_any_run(harness)


def ticks_per_s(h, wait_s=1.0) -> float:
    a, t0 = poll(h)["tick"], time.monotonic()
    time.sleep(wait_s)
    return (poll(h)["tick"] - a) / (time.monotonic() - t0)


def test_dev_speed_runs_the_game_faster_and_setup_records_it(h):
    assert poll(h)["state"] == "idle"  # idle: the game runs
    r = h.rcon("dev_speed", {"speed": 4})
    assert r["ok"] is True and r["before"] == 1 and r["speed"] == 4, r
    setup = h.rcon("ap_setup", {})
    assert setup["game_speed"] == 4 and isinstance(setup["tick"], int)
    fast = ticks_per_s(h)
    h.rcon("dev_speed", {"speed": 1})
    normal = ticks_per_s(h)
    print(f"ticks per wall second: {fast:.0f} at speed 4, {normal:.0f} at speed 1")
    assert fast > 2.5 * normal and 50 < normal < 70
    assert h.rcon("ap_setup", {})["game_speed"] == 1
    for bad in (0, 5, "x"):
        assert h.rcon("dev_speed", {"speed": bad})["error"] == "bad_args"


def run_daemon(settings, cond, timeout=60.0, **kwargs) -> None:
    """A Daemon in its own event loop (Harness.rcon runs one of its own) until cond(daemon)."""
    async def go():
        d = Daemon(settings, **kwargs)
        try:
            deadline = time.monotonic() + timeout
            while not cond(d):
                assert time.monotonic() < deadline, "condition not reached"
                await d.step()
                await asyncio.sleep(0.05)
        finally:
            await d.shutdown()
    asyncio.run(go())


def save_file(h, name: str) -> Path:
    return Path(h.server_dir) / "saves" / f"{name}.zip"


def wait_file(path: Path, timeout_s=20.0) -> None:
    t0 = time.monotonic()
    while not path.exists():
        assert time.monotonic() - t0 < timeout_s, f"no {path}"
        time.sleep(0.05)


def test_daemon_caps_saves_and_resumes_on_the_real_game(h, tmp_path, monkeypatch):
    start, goal = open_ground(h, length=30)
    fake = FakeClaude(tmp_path, monkeypatch)
    s = Settings(rcon_host="127.0.0.1", rcon_port=h.rcon_port, rcon_password=h._password(),
                 runs_dir=tmp_path / "runs", claude_config_dir=tmp_path / "claude-config",
                 claude_bin=[sys.executable, str(FAKE_CLAUDE)], poll_interval_s=0.05,
                 max_tool_calls=4, checkpoint_game_min=0,
                 # this test checks the capped run stands still (no tick runs): the paused pacing
                 pause_while_thinking=True)
    walk = [{"call": "walk_to", "args": {"x": start["x"] + 4 * i, "y": start["y"],
                                         "why": f"leg {i}"}} for i in range(1, 7)]
    steps = [{"call": "notes_write", "args": {"text": "legs east"}}, {"call": "observe_self"},
             *walk]
    saves: list[Path] = []
    fake.set(session_id="ingame-long", steps=steps)
    r = h.rcon("dev_take_over", {"objective": "walk east in legs"})
    assert r["ok"] is True, r
    run_daemon(s, lambda d: d.active is not None and d.active.suspended)
    run = Run.open(s.runs_dir, r["run_id"])
    end = [e for e in run.timeline_entries() if e["kind"] == "run_end"][-1]
    assert end["reason"] == "capped" and end["cap"]["used"] == 4
    saves.append(save_file(h, end["checkpoint"]))
    try:
        wait_file(saves[-1])
        p = poll(h)
        assert p["state"] == "running" and p["paused"] is True and p["run_id"] == r["run_id"]
        time.sleep(0.5)
        assert poll(h)["tick"] == p["tick"]  # capped: paused, no tick runs
        setup = json.loads((run.dir / "setup.json").read_text())
        assert setup["game_speed"] == 1 and setup["caps"]["max_tool_calls"] == 4
        assert isinstance(setup["start_tick"], int) and setup["lineage_id"]
        done = [c for c in run.timeline_entries() if c["kind"] == "tool_call"
                and c["result"].get("status") != "cap_reached"]
        assert len(done) == 4

        # resumed with a raised cap: the rest of the legs, then the end save before ap_end
        fake.set(steps=steps[4:], result="OBJECTIVE COMPLETE")
        run_daemon(s, lambda d: d.active is None and d._startup_done, resume=run.dir_name,
                   raise_caps={"max_tool_calls": 100})
        assert poll(h)["state"] == "idle"
        entries = run.timeline_entries()
        resumes = [e for e in entries if e["kind"] == "run_resume"]
        assert len(resumes) == 1 and resumes[0]["after"] == "capped"
        launch = fake.launches()[-1]
        assert end["checkpoint"] in launch["argv"][launch["argv"].index("-p") + 1]
        last = [e for e in entries if e["kind"] == "run_end"][-1]
        assert last["reason"] == "claude_finished" and last["checkpoint"]
        saves.append(save_file(h, last["checkpoint"]))
        wait_file(saves[-1])
        done = [c for c in entries if c["kind"] == "tool_call"
                and c["result"].get("status") != "cap_reached"]
        assert [c["tool"] for c in done] == [x["call"] for x in steps]
        assert all(c["result"]["status"] == "finished" for c in done if c["tool"] == "walk_to")
        assert run.notes_read() == "legs east"
        iso = [e for e in entries if e["kind"] == "isolation"]
        assert len(iso) == 2 and all(e["ok"] for e in iso)
        assert poll(h)["paused"] is False  # back to the player

        # a second server from the cap's checkpoint: the same lineage, the tick it was saved at
        cp = next(e for e in entries if e["kind"] == "checkpoint" and e["reason"] == "cap")
        second = type(h)(base=Path(h.base).parent / "ingame-fromsave", rcon_port=27018,
                         game_port=34200)
        (second.server_dir / "saves").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(saves[0], second.server_dir / "saves" / saves[0].name)
        try:
            second.start(save=cp["name"])
            s2 = second.rcon("ap_setup", {})
            assert s2["lineage_id"] == setup["lineage_id"] and "lineage_new" not in s2
            q = second.rcon("ap_poll", {})
            assert q["state"] == "running" and q["run_id"] == r["run_id"]
            assert q["tick"] >= cp["tick"]
            assert second.rcon("ap_end", {"run_id": r["run_id"], "reason": "test"})["ok"]
        finally:
            second.stop()
            shutil.rmtree(second.base, ignore_errors=True)
    finally:
        for f in saves:
            f.unlink(missing_ok=True)
