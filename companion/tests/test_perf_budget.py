"""Time budgets for the companion's own work (docs/archive/superpowers/specs/2026-12-09-perf-results.md),
against the fake game: fast, so they run in the normal suite. The game's side is measured by the
opt-in in-game benchmark (tests_ingame/test_ingame_perf.py, ingame/perf_bench.py).

Budgets are several times what the dev machine measures, so a slower machine passes and a
regression of the kind the perf work fixed (a quiet period per RCON reply, a block split into
dozens of requests, a Python loop per tile of a big box) still fails."""
import json
import time

import pytest

from autopilot.game import GameClient
from autopilot.rcon import RconClient
from autopilot.tools import build_server
from fake_game import PASSWORD

ROUND_TRIPS = 100
ROUND_TRIPS_BUDGET_S = 1.0     # measured ~0.03 s; one 0.15 s quiet period each would be 15 s
PLAN_CHECK_CPU_BUDGET_MS = 500  # measured ~5 ms for 120 entries in a dense world
ROUTE_CPU_BUDGET_MS = 1000       # measured ~240 ms: 160 tiles across 3 dense blocks


def dense_world(area):
    """Every other tile of every other row holds a wooden chest (~1000 per 64 x 64 block), but
    a clear strip x -80..80, y -8..24 where the plan and the route go."""
    ents = [{"name": "wooden-chest", "type": "container", "x": x + 0.5, "y": y + 0.5}
            for y in range(area["y1"], area["y2"]) if y % 2 == 0
            for x in range(area["x1"], area["x2"])
            if x % 2 == 0 and not (-80 <= x < 80 and -8 <= y < 24)]  # a clear strip
    return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {}, "entities": ents or {},
            "entities_total": len(ents), "obstacles_total": 0}


@pytest.fixture
async def fast_client(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD)   # production default: no quiet period
    await c.connect()
    try:
        yield c
    finally:
        await c.close()


async def test_round_trips_cost_no_quiet_period(fake_game, fast_client):
    t0 = time.monotonic()
    for _ in range(ROUND_TRIPS):
        assert json.loads(await fast_client.command("/ap_poll {}"))["state"] == "idle"
    assert time.monotonic() - t0 < ROUND_TRIPS_BUDGET_S


def _block(x0, y0):
    ents = [{"name": "assembling-machine-1", "x": x0 + 1.5 + 3 * i, "y": y0 + 1.5,
             "recipe": "iron-gear-wheel"} for i in range(10)]
    for row, n in ((0, 27), (1, 27), (2, 26)):
        ents += [{"name": "wooden-chest", "x": x0 + 0.5 + i, "y": y0 + 6.5 + 2 * row}
                 for i in range(n)]
    return {"entities": ents, "lines": [{"item": "transport-belt",
                                         "from": {"x": x0 + 0.5, "y": y0 + 4.5},
                                         "to": {"x": x0 + 29.5, "y": y0 + 4.5}}]}


def _perf(run, tool):
    return [e for e in run.timeline.entries()
            if e.get("kind") == "tool_call" and e["tool"] == tool][-1]["perf"]


async def test_tool_calls_record_their_perf(fake_game, fast_client, run, settings, live_run):
    server = build_server(GameClient(fast_client), run, settings)
    await server.dispatch("observe_self", {})
    p = _perf(run, "observe_self")
    assert p["rt"] == 1 and p["cmd"] == {"observe_self": 1} and p["in"] > 0 and p["out"] > 0
    assert p["ms"] >= p["rcon"] >= 0 and p["cpu"] >= 0 and "lock" in p


async def test_plan_check_and_route_in_a_dense_world_within_budget(fake_game, fast_client, run,
                                                                    settings, live_run):
    fake_game.tiles_fn = dense_world
    server = build_server(GameClient(fast_client), run, settings)
    await server.dispatch("plan_check", {"plan": _block(-32, -6)})   # gamedata loaded once first
    r = await server.dispatch("plan_check", {"plan": _block(-32, -6)})
    assert r["status"] == "ok", r
    p = _perf(run, "plan_check")
    assert p["cpu"] < PLAN_CHECK_CPU_BUDGET_MS, p
    assert p["rt"] <= 2, p          # the box is one block: no splitting
    r = await server.dispatch("route", {"kind": "belt", "start": {"x": -78.5, "y": 22.5},
                                        "goal": {"x": 77.5, "y": -7.5}})
    assert r["status"] == "ok", r
    p = _perf(run, "route")
    assert p["cpu"] < ROUTE_CPU_BUDGET_MS, p
    assert p["rt"] <= 4, p
