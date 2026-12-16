"""The perf benchmark (ingame/perf_bench.py) on the test server, with time budgets
(docs/archive/superpowers/specs/2026-12-09-perf-results.md). Slow (about a minute) and opt-in: runs only
with AUTOPILOT_INGAME_PERF=1 as well as AUTOPILOT_INGAME=1.

    cd companion && AUTOPILOT_INGAME=1 AUTOPILOT_INGAME_PERF=1 uv run pytest -q \
        tests_ingame/test_ingame_perf.py

Budgets: every zero-tick tool under 1 s at p95; an action's wall time at most its ticks at
speed 4 plus 0.3 s (the `wait` of 120 ticks: 0.8 s); the mod's own per-tick cost under 0.5 ms;
the daemon-like poll under 50 ms on average."""
import asyncio
import importlib.util
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("AUTOPILOT_INGAME_PERF") != "1",
                                reason="the perf benchmark is opt-in: AUTOPILOT_INGAME_PERF=1")

BENCH_PY = Path(__file__).resolve().parents[2] / "ingame" / "perf_bench.py"
ZERO_TICK_P95_MS = 1000
WAIT_TICKS, SPEED = 120, 4
ACTION_SLACK_MS = 300
MOD_TICK_MS = 0.5


def bench_module():
    spec = importlib.util.spec_from_file_location("perf_bench", BENCH_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tools_and_ticks_within_budget(harness):
    pb = bench_module()
    speed = harness.rcon("ap_perf", {})["speed"]
    try:
        _within_budget(harness, pb)
    finally:
        harness.rcon("ap_speed", {"speed": speed})


def _within_budget(harness, pb):
    out = asyncio.run(pb.bench(harness, "ingame-perf", 2, pb.prepare(harness)))
    rows = out["by_tool"]
    actions = {"walk_to", "wait", "build_plan", "service", "pickup_many"}
    slow = {t: r["ms"]["p95"] for t, r in rows.items()
            if t not in actions and r["ms"]["p95"] > ZERO_TICK_P95_MS}
    assert slow == {}, slow
    wait = rows["wait"]["ms"]["p95"]
    assert wait <= WAIT_TICKS / 60 / SPEED * 1000 + ACTION_SLACK_MS, rows["wait"]
    assert out["poll"]["avg_ms"] < 50, out["poll"]
    ups = pb.ups(harness, 3.0)
    for window in ("idle", "run_live"):
        assert ups[window]["mod_per_tick_ms"].get("all", 0) < MOD_TICK_MS, ups
