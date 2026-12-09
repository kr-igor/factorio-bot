"""Scenario script_copy (plan_script Task 6) with a scripted "Claude" against FakeGame: the
daemon launches fake_claude.py, which saves one layout script (the test author's, under
companion/tests/), runs it with two parameter sets (save_as a and b), builds both with
build_plan and reads the area; a second session of the same game runs it again and gets the same
plan_sha256; a fresh map (a new lineage) lists no scripts. The real sandbox runs the script."""
import asyncio
import sys
import time
from pathlib import Path

import pytest

from autopilot.runs import Run

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ingame"))
import scenarios as sc  # noqa: E402
from fake_claude import (SCRIPT_COPY_NAME, script_copy_items, script_copy_params,
                         script_copy_sessions)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the sandbox is macOS only")

X0, Y0 = 2, 3


async def play(daemon, fake_game, fake_claude, steps, objective):
    fake_claude.set(steps=steps, result="Rows built. OBJECTIVE COMPLETE")
    run_id = fake_game.press_take_over(objective)
    deadline = time.monotonic() + 60
    while fake_game.state != "idle":
        assert time.monotonic() < deadline, "the scripted run did not end"
        await daemon.step()
        await asyncio.sleep(0.02)
    return run_id


def calls_of(dsettings, run_id):
    run = Run.open(dsettings.runs_dir, run_id)
    entries = run.timeline_entries()
    end = [e for e in entries if e["kind"] == "run_end"][-1]
    assert end["reason"] == "claude_finished", end
    return run, [e for e in entries if e["kind"] == "tool_call"], entries


async def test_script_copy_two_sizes_built_and_the_same_plan_next_session(
        daemon, fake_game, fake_claude, dsettings):
    fake_game.tiles_fn = fake_game.world_tiles
    fake_game.entities = []
    fake_game.inventory = dict(script_copy_items())
    fake_game.area_status_reply["machines"] = {"assembling-machine-1": {"no_power": 5}}
    first, second = script_copy_sessions(X0, Y0)

    run_id = await play(daemon, fake_game, fake_claude, first, "build two rows from a script")
    run, calls, entries = calls_of(dsettings, run_id)
    assert [c["tool"] for c in calls] == [s["call"] for s in first]
    listed, saved, run_a, run_b, build_a, build_b, area = (c["result"] for c in calls)
    assert listed["scripts"] == [] and listed["scripts_total"] == 0   # a fresh map
    assert saved["status"] == "ok" and saved["saved"] == SCRIPT_COPY_NAME, saved
    params = script_copy_params(X0, Y0)
    for r, key in ((run_a, "a"), (run_b, "b")):
        assert r["status"] == "ok", r
        assert r["params"] == params[key] and r["check"]["ok"] is True, r
        assert r["saved"] == f"{SCRIPT_COPY_NAME}-{key}"
        assert r["summary"]["entities"] == 2 * params[key]["n"]
    assert run_a["plan_sha256"] != run_b["plan_sha256"]
    for r in (build_a, build_b):
        assert r["status"] == "finished" and r["report"]["progress"]["done"] is True, r
    assert area["status"] == "ok", area
    machines = [e for e in fake_game.entities if e["name"] == "assembling-machine-1"]
    assert len(machines) == 5 and all(e.get("recipe") == "iron-gear-wheel" for e in machines)
    assert fake_game.inventory.get("assembling-machine-1", 0) == 0
    kinds = [e["kind"] for e in entries]
    assert kinds.count("script_saved") == 1 and kinds.count("plan_saved") == 2
    # planning calls move no game time
    ticks = {c[k] for c in calls[:4] for k in ("tick_before", "tick_after")} - {None}
    assert len(ticks) <= 1, [(c["tick_before"], c["tick_after"]) for c in calls[:4]]

    # a new session of the same game (the same lineage): the script is there, same plan
    run_id2 = await play(daemon, fake_game, fake_claude, second, "run my script again")
    run2, calls2, _ = calls_of(dsettings, run_id2)
    assert run2.scripts_dir == run.scripts_dir
    listed2, again = (c["result"] for c in calls2)
    assert listed2["scripts_total"] == 1
    assert [s["name"] for s in listed2["scripts"]] == [SCRIPT_COPY_NAME]
    assert again["status"] == "ok" and again["plan_sha256"] == run_a["plan_sha256"], again
    assert "differs_from_last" not in again

    # the e2e scenario's checks pass on these sessions
    checks = sc.script_copy_checks(calls, calls2, X0, Y0)
    assert checks and all(checks.values()), checks
    assert not all(sc.script_copy_checks(calls, calls2[:1], X0, Y0).values())

    # a fresh map: a new lineage, and no scripts
    fake_game.lineage_id = None
    run_id3 = await play(daemon, fake_game, fake_claude, [{"call": "script_list", "args": {}}],
                         "list my scripts")
    run3, calls3, _ = calls_of(dsettings, run_id3)
    assert run3.scripts_dir != run.scripts_dir
    assert calls3[0]["result"]["scripts"] == [] and calls3[0]["result"]["scripts_total"] == 0
