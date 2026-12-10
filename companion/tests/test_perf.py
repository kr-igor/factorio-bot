"""autopilot/perf.py: the `perf` field of tool calls, the mod's "_lua" timing, ap_perf's reply."""
import asyncio

import pytest

from autopilot import perf


def test_parse_profiler_units():
    assert perf.parse_profiler("Duration: 3.676375ms") == pytest.approx(3.676375)
    assert perf.parse_profiler("Elapsed: 0.5s") == pytest.approx(500)
    assert perf.parse_profiler("Duration: 12us") == pytest.approx(0.012)
    assert perf.parse_profiler("nothing") is None
    assert perf.parse_profiler(None) is None


def test_strip_lua_takes_the_last_field_only():
    reply = '{"state":"idle","ok":true,"_lua":"Duration: 0.25ms"}'
    text, ms = perf.strip_lua(reply)
    assert text == '{"state":"idle","ok":true}' and ms == pytest.approx(0.25)
    assert perf.strip_lua('{"ok":true}') == ('{"ok":true}', None)
    # a "_lua" inside a string value is not the mod's field
    inner = '{"ok":true,"detail":"x,\\"_lua\\":\\"y\\"}"}'
    assert perf.strip_lua(inner) == (inner, None)


def test_command_name():
    assert perf.command_name('/ap_tiles {"x1":0}') == "tiles"
    assert perf.command_name("/dev_ping") == "dev_ping"


def test_call_perf_summary_counts_exchanges_and_tick_wait():
    clock = iter([0.0, 1.0]).__next__
    cpu = iter([0.0, 0.2]).__next__
    p = perf.CallPerf(clock=clock, cpu_clock=cpu)
    p.note_rcon('/ap_act {"kind":"wait"}', 30, 0.10, 0.11, 0.5, 0.2)
    p.note_rcon('/ap_status {}', 40, 0.30, 0.31, 0.0, 0.1)
    p.note_rcon('/ap_status {}', 40, 0.60, 0.62, 2.0, None)
    s = p.summary(ticks=120)
    assert s["ms"] == 1000.0 and s["cpu"] == 200.0
    assert s["rt"] == 3 and s["in"] == 110 and s["cmd"] == {"act": 1, "status": 2}
    assert s["rcon"] == pytest.approx(40.0) and s["lock"] == 2.5 and s["lua"] == pytest.approx(0.3)
    assert s["ticks"] == 120 and s["tick_wait"] == pytest.approx(510.0)


def test_context_is_per_task():
    """The daemon's poll task (started before any call) never sees a tool call's CallPerf."""
    async def main():
        go, seen = asyncio.Event(), {}

        async def daemon():
            await go.wait()
            seen["daemon"] = perf.current()
        task = asyncio.create_task(daemon())
        p, token = perf.begin()
        go.set()
        await task
        seen["call"] = perf.current()
        perf.end(token)
        seen["after"] = perf.current()
        return p, seen
    p, seen = asyncio.run(main())
    assert seen == {"daemon": None, "call": p, "after": None}


def test_mod_perf_reads_buckets():
    reply = {"ticks": 600, "speed": 4, "paused": False,
             "buckets": {"tick_runner": {"calls": 600}, "ev_built": {"calls": 3}},
             "tick_runner_total": "Duration: 6ms", "tick_runner_per_tick": "Duration: 0.01ms",
             "ev_built_total": "Duration: 0.3ms", "ev_built_per_tick": "Duration: 0.0005ms"}
    m = perf.mod_perf(reply)
    assert m["per_tick_ms"] == {"tick_runner": 0.01, "ev_built": 0.0005, "all": 0.0105}
    assert m["calls"] == {"tick_runner": 600, "ev_built": 3} and m["ticks"] == 600


def test_by_tool_percentiles_and_speed():
    calls = [("walk_to", {"ms": 1000.0, "cpu": 5.0, "rcon": 50.0, "lock": 0.0, "ticks": 240,
                          "tick_wait": 1000.0, "rt": 5}),
             ("walk_to", {"ms": 3000.0, "cpu": 5.0, "rcon": 50.0, "lock": 0.0, "ticks": 480,
                          "tick_wait": 2000.0, "rt": 9}),
             ("map", {"ms": 10.0, "cpu": 1.0, "rcon": 8.0, "lock": 0.0, "rt": 1}),
             ("map", None)]
    rows = perf.by_tool(calls)
    assert rows["map"]["n"] == 1 and rows["map"]["rest"]["p50"] == 1.0
    w = rows["walk_to"]
    assert w["n"] == 2 and w["ms"] == {"p50": 1000.0, "p95": 3000.0}
    assert w["speed"] == 4.0  # 240 ticks in 1 s; 480 ticks in 2 s
    assert perf.format_by_tool(rows)[0].startswith("map n=1 ms 10/10")


def test_percentile_nearest_rank():
    v = list(range(1, 101))
    assert perf.percentile(v, 50) == 50 and perf.percentile(v, 95) == 95
    assert perf.percentile([7], 95) == 7 and perf.percentile([], 50) is None
