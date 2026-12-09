"""The script tools against the real game (plan_script Task 6), through the companion's MCP
server on the test server (the harness's RCON port; never 27015): the test author's layout script
(companion/tests/fake_claude.py, never shown to Claude) saved, run with two parameter sets and
saved as two plans, both checked against the real ground and built by build_plan from items
given at set-up (dev_give), area_status confirming the machines. An obstacle the test places
makes a run's check fail; the game tick does not move during script_run. A new session of the
same game gets the same plan_sha256; another lineage (a fresh map) lists no scripts."""
import asyncio
import sys
from pathlib import Path

import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_build_plan import companion
from test_ingame_place import inventory, stock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from fake_claude import (SCRIPT_COPY_AREA, SCRIPT_COPY_CODE, SCRIPT_COPY_NAME,  # noqa: E402
                         SCRIPT_COPY_SCHEMA, script_copy_items, script_copy_params)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the sandbox is macOS only")

OBSTACLE_GAP = 5          # rows from copy b's top to the obstacle run's row
NAMES = ("assembling-machine-1", "small-electric-pole", "wooden-chest")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def clear_spot(h):
    w, hh = SCRIPT_COPY_AREA
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": w + 4, "h": hh + OBSTACLE_GAP + 6})
    assert r.get("left_top"), r
    return r["left_top"]["x"] + 2, r["left_top"]["y"] + 2


def remove_mine(h, x0, y0):
    w, hh = SCRIPT_COPY_AREA
    units = h.rcon("dev_at", {"x": x0 + w / 2, "y": y0 + hh / 2, "radius": w + hh + 8})
    gone = [e["unit_number"] for e in units["entities"]
            if e.get("unit_number") and e["name"] in NAMES]
    if gone:
        h.rcon("dev_remove", {"unit_numbers": gone})


def test_script_runs_with_two_params_are_checked_built_and_repeatable(h, tmp_path):
    x0, y0 = clear_spot(h)
    try:
        _script_copy(h, tmp_path, x0, y0)
    finally:
        end_any_run(h)
        remove_mine(h, x0, y0)


def _script_copy(h, tmp_path, x0, y0):
    params = script_copy_params(x0, y0)
    teleport(h, x0 - 3, y0 + 2)
    stock(h, **{k.replace("-", "_"): v for k, v in script_copy_items().items()})
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)
    w, hh = SCRIPT_COPY_AREA
    out: dict = {}

    async def call(server, tool, args):
        res = await server.dispatch(tool, args)
        print(tool, {k: v for k, v in res.items() if k not in ("game_events", "plan")})
        return res

    async def tick():
        return (await asyncio.to_thread(h.rcon, "ap_poll", {}))["tick"]

    async def first():
        await client.connect()
        setup = await game.setup(lineage_id="ingamescript0123456789ab")
        run = Run.create(settings.runs_dir, "ingame-script", "test", setup, {})
        server = build_server(game, run, settings)
        listed = await call(server, "script_list", {})
        assert listed["scripts"] == [] and listed["scripts_total"] == 0, listed
        saved = await call(server, "script_save", {"name": SCRIPT_COPY_NAME,
                                                   "code": SCRIPT_COPY_CODE,
                                                   "params_schema": SCRIPT_COPY_SCHEMA})
        assert saved["status"] == "ok", saved
        for key in ("a", "b"):
            t0 = await tick()
            r = await call(server, "script_run", {"name": SCRIPT_COPY_NAME,
                                                  "params": params[key],
                                                  "save_as": f"{SCRIPT_COPY_NAME}-{key}"})
            assert await tick() == t0, "game time passed during script_run"
            assert r["status"] == "ok" and r["params"] == params[key], r
            # read against the real ground: no obstacle, so no error (no generator: a warning)
            assert r["check"]["ok"] is True, r["check"]
            assert r["summary"]["entities"] == 2 * params[key]["n"]
            out[key] = r["plan_sha256"]
        assert out["a"] != out["b"]

        # an obstacle the test places where a third run would go: its check fails
        c = {"n": 2, "x0": x0, "y0": params["b"]["y0"] + OBSTACLE_GAP}
        placed = await asyncio.to_thread(h.rcon, "dev_place", {
            "name": "wooden-chest", "positions": [{"x": x0 + 2.5, "y": c["y0"] + 1.5}]})
        assert placed["unit_numbers"], placed
        t0 = await tick()
        r = await call(server, "script_run", {"name": SCRIPT_COPY_NAME, "params": c})
        assert await tick() == t0
        assert r["status"] == "ok" and r["check"]["ok"] is False, r
        assert "collides_with_world" in r["check"]["codes"], r["check"]

        for key in ("a", "b"):
            b = await call(server, "build_plan", {"plan_name": f"{SCRIPT_COPY_NAME}-{key}",
                                                  "why": f"build copy {key} of the row"})
            while b["status"] == "yielded":
                b = await call(server, "continue_command", {"why": "go on"})
            assert b["status"] == "finished", b
            assert b["report"]["progress"]["done"] is True, b
        area = await call(server, "area_status", {"x1": x0 - 1, "y1": y0 - 1,
                                                  "x2": x0 + w + 1, "y2": y0 + hh + 1})
        machines = area["machines"].get("assembling-machine-1") or {}
        assert sum(machines.values()) == sum(p["n"] for p in params.values()), area
        await client.close()
        return run, setup

    run, setup = asyncio.run(first())
    assert inventory(h) == {}

    # a new session of the same game: same lineage, same script, same plan
    end_any_run(h)
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)

    async def second():
        await client.connect()
        setup2 = await game.setup(lineage_id="another-proposal-00000000")
        assert setup2["lineage_id"] == setup["lineage_id"]
        run2 = Run.create(settings.runs_dir, "ingame-script-2", "test", setup2, {})
        assert run2.scripts_dir == run.scripts_dir
        server = build_server(game, run2, settings)
        listed = await call(server, "script_list", {})
        assert [s["name"] for s in listed["scripts"]] == [SCRIPT_COPY_NAME], listed
        again = await call(server, "script_run", {"name": SCRIPT_COPY_NAME,
                                                  "params": params["a"]})
        assert again["status"] == "ok" and again["plan_sha256"] == out["a"], again
        assert "differs_from_last" not in again
        # another lineage (a fresh map): no scripts
        other = Run.create(settings.runs_dir, "ingame-script-3", "test",
                           {**setup2, "lineage_id": "freshmap0123456789abcdef"}, {})
        assert other.scripts_dir != run.scripts_dir
        fresh = await call(build_server(game, other, settings), "script_list", {})
        assert fresh["scripts"] == [] and fresh["scripts_total"] == 0, fresh
        await client.close()

    asyncio.run(second())
