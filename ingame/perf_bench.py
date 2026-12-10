"""Performance benchmark: every tool category against the test server, with the companion's
production settings (poll interval, RCON client, a daemon-like poll loop sharing the connection),
and the game's speed with the mod idle and with a command running.

    cd companion && uv run python ../ingame/perf_bench.py synth --buildings 10000
    cd companion && uv run python ../ingame/perf_bench.py run --label synth-10k [--reps 5]
        [--json out.json]
    cd companion && uv run python ../ingame/perf_bench.py ups [--seconds 5]

`synth` builds a synthetic late-game base around spawn on the running test server
(autopilot-devtools dev_perf_base: cells of assembling machines, drills, furnaces, inserters,
belts, chests and poles, one electric network) and charts it with a 64-tile margin; start the
harness on a fresh map first. `run` starts a run (dev_take_over, ap_start), stands the test
character at the base's median entity, and calls each tool `reps` times through the companion's
MCP server (FactorioServer.dispatch), then prints p50 / p95 per tool and phase from the calls'
timeline `perf` fields (autopilot/perf.py), the daemon poll's cost, and the UPS. `ups` only
measures the UPS.

The harness's settings come from the environment (AUTOPILOT_INGAME_DIR, _RCON_PORT, ...); never
the player's game (27015). Test tooling only: the world is changed only by the tools themselves
(builds, walks) and by dev_* set-up (teleport, items, charting, the synthetic base).
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import math
import sys
import tempfile
import time
from pathlib import Path

from autopilot import perf
from autopilot.config import Settings
from autopilot.game import GameClient
from autopilot.rcon import RconClient
from autopilot.runs import Run
from autopilot.tools import build_server

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "companion" / "tests"))
from fake_claude import SCRIPT_COPY_CODE, SCRIPT_COPY_SCHEMA  # noqa: E402

CELL = 32
CELL_BUILDINGS = 134  # dev_perf_base: buildings per cell (measured)
CELLS_PER_CALL = 60
SPEED = 4


def harness():
    spec = importlib.util.spec_from_file_location("ingame_harness", HERE / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    h = mod.Harness()
    if h.rcon_port == 27015:
        raise SystemExit("never the player's game")
    if h._alive_pid("server") is None:
        raise SystemExit("harness not running")
    return h


def ok(r: dict, what: str) -> dict:
    if r.get("ok") is not True:
        raise SystemExit(f"{what} failed: {r}")
    return r


# ------------------------------------------------------------------ synthetic base

def synth(h, buildings: int) -> dict:
    cells = max(1, math.ceil(buildings / CELL_BUILDINGS)) + 4
    nx = max(2, round(math.sqrt(cells)))
    ny = max(2, math.ceil(cells / nx))
    cells = max(cells, nx * (ny - 1) + 2)
    # an open plaza of 2 x 2 cells in the middle (the build spot the benchmark needs)
    mx, my = nx // 2 - 1, ny // 2 - 1
    empty = [(my + j) * nx + mx + i for i in (0, 1) for j in (0, 1)]
    x0, y0 = -(nx * CELL) // 2, -(ny * CELL) // 2
    # snap to the chunk grid so cells and chunks line up
    x0, y0 = (x0 // CELL) * CELL, (y0 // CELL) * CELL
    t0 = time.monotonic()
    built = 0
    for first in range(0, cells, CELLS_PER_CALL):
        last = min(cells, first + CELLS_PER_CALL) - 1
        args = {"x0": x0, "y0": y0, "nx": nx, "first": first, "last": last, "empty": empty}
        r = ok(h.rcon("dev_perf_base", args, timeout_s=300), "dev_perf_base")
        built += r["built"]
    t_build = time.monotonic() - t0
    margin = 64
    ok(h.rcon("dev_chart", {"x1": x0 - margin, "y1": y0 - margin, "x2": x0 + nx * CELL + margin,
                            "y2": y0 + ny * CELL + margin}, timeout_s=300), "dev_chart")
    info = ok(h.rcon("dev_perf_info", {}, timeout_s=120), "dev_perf_info")
    return {"cells": cells, "nx": nx, "ny": ny, "x0": x0, "y0": y0, "built": built,
            "build_s": round(t_build, 1), "info": info}


# ------------------------------------------------------------------ UPS

def ups(h, seconds: float) -> dict:
    """Ticks per wall second, unpaused at speed SPEED: with no run (the mod idle), with a
    run live and no command (Claude thinking, the game unpaused) and with a `wait` running;
    the mod's own per-tick cost (ap_perf) in each window."""
    end_any_run(h)
    ok(h.rcon("ap_speed", {"speed": SPEED}), "ap_speed")
    if h.rcon("ap_poll", {}).get("paused"):
        # paused (the test server): run just past the window, then the game pauses again
        ticks = int(seconds * 60 * SPEED * 1.5) + 60
        ok(h.rcon("dev_run_ticks", {"ticks": ticks}), "dev_run_ticks")
    out = {}
    out["idle"] = _window(h, seconds)
    start_run(h)
    # the game runs between commands (pause_while_thinking false): no command, Claude thinking
    out["run_thinking"] = _window(h, seconds)
    ok(h.rcon("ap_act", {"command_id": "perfwait", "kind": "wait",
                         "args": {"ticks": int(seconds * 60 * SPEED * 3)}}), "ap_act wait")
    out["run_live"] = _window(h, seconds)
    h.rcon("ap_cancel", {"command_id": "perfwait"})
    end_any_run(h)
    return out


def _window(h, seconds: float) -> dict:
    h.rcon("ap_perf", {"reset": True})
    t0, k0 = time.perf_counter(), h.rcon("ap_poll", {})["tick"]
    time.sleep(seconds)
    t1, k1 = time.perf_counter(), h.rcon("ap_poll", {})["tick"]
    mod = perf.mod_perf(h.rcon("ap_perf", {}))
    tps = (k1 - k0) / (t1 - t0)
    return {"ticks_per_s": round(tps, 1), "speed_reached": round(tps / 60, 2),
            "mod_per_tick_ms": mod["per_tick_ms"]}


# ------------------------------------------------------------------ the run

def end_any_run(h) -> None:
    r = h.rcon("ap_poll", {})
    if r.get("state") != "idle":
        h.rcon("ap_end", {"run_id": r["run_id"], "reason": "perf_bench"})
    h.rcon("dev_clear_crafting", {})


def start_run(h, pause_while_thinking: bool = False) -> str:
    """A run paced as the companion's default: the game keeps running between commands."""
    r = ok(h.rcon("dev_take_over", {"objective": "perf bench"}), "dev_take_over")
    ok(h.rcon("ap_start", {"run_id": r["run_id"],
                          "pause_while_thinking": pause_while_thinking}), "ap_start")
    return r["run_id"]


def block_plan(x0: float, y0: float) -> dict:
    """120 entries on 32 x 12 tiles (the in-game build_plan test's fixture)."""
    ents = [{"name": "assembling-machine-1", "x": x0 + 1.5 + 3 * i, "y": y0 + 1.5,
             "recipe": "iron-gear-wheel"} for i in range(10)]
    for row, n in ((0, 27), (1, 27), (2, 26)):
        ents += [{"name": "wooden-chest", "x": x0 + 0.5 + i, "y": y0 + 6.5 + 2 * row}
                 for i in range(n)]
    line = {"item": "transport-belt", "from": {"x": x0 + 0.5, "y": y0 + 4.5},
            "to": {"x": x0 + 29.5, "y": y0 + 4.5}}
    return {"entities": ents, "lines": [line]}


def small_plan(x0: float, y0: float) -> dict:
    return {"entities": [{"name": "wooden-chest", "x": x0 + 0.5 + i, "y": y0 + 0.5}
                         for i in range(8)]}


def calls(cx: float, cy: float, fx: float, fy: float, rep: int) -> list[tuple[str, dict]]:
    """One round of representative calls. (cx, cy): the base's middle; (fx, fy): a clear spot
    near it for builds."""
    side = 1 if rep % 2 == 0 else -1
    why = {"why": "perf bench"}
    return [
        ("observe_self", {}),
        ("scan", {"radius": 32}),
        ("area_status", {"x1": cx - 32, "y1": cy - 32, "x2": cx + 32, "y2": cy + 32}),
        ("area_status", {"x1": cx - 128, "y1": cy - 128, "x2": cx + 128, "y2": cy + 128}),
        ("supply", {}),
        ("supply", {"x1": cx - 128, "y1": cy - 128, "x2": cx + 128, "y2": cy + 128}),
        ("bottlenecks", {"x1": cx - 128, "y1": cy - 128, "x2": cx + 128, "y2": cy + 128}),
        ("map", {}),
        ("map", {"types": ["buildings"], "radius": 256}),
        ("production", {"items": ["iron-plate", "iron-gear-wheel"]}),
        ("power", {}),
        ("research", {}),
        ("pollution", {}),
        ("finished", {"recipe": "iron-gear-wheel"}),
        ("calc_rates", {"targets": {"electronic-circuit": 1}}),
        ("plan_check", {"plan": block_plan(fx, fy)}),
        ("plan_check", {"plan": {"lines": [{"item": "transport-belt",
                                            "from": {"x": cx - 60.5, "y": cy + 0.5},
                                            "to": {"x": cx + 59.5, "y": cy + 0.5}}]}}),
        ("plan_save", {"name": "bench-block", "plan": block_plan(fx, fy)}),
        ("plan_transform", {"plan_name": "bench-block", "dx": 40, "save_as": "bench-moved"}),
        ("route", {"kind": "belt", "start": {"x": cx - 50.5, "y": cy - 20.5},
                   "goal": {"x": cx + 50.5, "y": cy + 20.5}}),
        ("route", {"kind": "belt", "start": {"x": fx + 0.5, "y": fy + 3.5},
                   "goal": {"x": fx + 29.5, "y": fy + 3.5}}),
        ("script_run", {"name": "bench-row", "params": {"n": 10, "x0": int(fx), "y0": int(fy)},
                        "save_as": "bench-row-plan"}),
        ("walk_to", {"x": fx + 16 * side, "y": fy - 3, **why}),
        ("wait", {"ticks": 120, **why}),
        ("build_plan", {"plan_name": "bench-small", **why}),
        ("service", {"targets": {"area": {"x1": cx - 32, "y1": cy - 32, "x2": cx + 32,
                                          "y2": cy + 32}, "names": ["iron-chest"]},
                     "insert": {"iron-plate": {"upto": 1}}, **why}),
        ("pickup_many", {"unit_numbers": "BUILT", **why}),
    ]


def prepare(h) -> dict:
    info = ok(h.rcon("dev_perf_info", {}, timeout_s=120), "dev_perf_info")
    med = info.get("median") or {"x": 0, "y": 0}
    cx, cy = round(med["x"]), round(med["y"])
    end_any_run(h)
    ok(h.rcon("ap_speed", {"speed": SPEED}), "ap_speed")
    ok(h.rcon("dev_teleport", {"x": cx, "y": cy}), "dev_teleport")
    spot = ok(h.rcon("dev_find", {"what": "clear_area", "w": 34, "h": 14}, timeout_s=60),
              "dev_find clear_area")
    fx, fy = spot["left_top"]["x"] + 1, spot["left_top"]["y"] + 1
    ok(h.rcon("dev_teleport", {"x": fx - 2, "y": fy + 6}), "dev_teleport")
    ok(h.rcon("dev_give", {"items": {"wooden-chest": 400, "iron-plate": 400,
                                     "assembling-machine-1": 20,
                                     "small-electric-pole": 20}}), "dev_give")
    start_run(h)
    return {"info": info, "cx": cx, "cy": cy, "fx": fx, "fy": fy}


async def bench(h, label: str, reps: int, ctx: dict) -> dict:
    info, cx, cy, fx, fy = (ctx[k] for k in ("info", "cx", "cy", "fx", "fy"))
    tmp = Path(tempfile.mkdtemp(prefix="perf-bench-"))
    s = Settings(rcon_host="127.0.0.1", rcon_port=h.rcon_port, rcon_password=h._password(),
                 runs_dir=tmp / "runs", claude_config_dir=tmp / "cc")
    client = RconClient(s.rcon_host, s.rcon_port, s.rcon_password, quiet_s=s.rcon_quiet_s,
                        timeout_s=60)
    game = GameClient(client, poll_interval_s=s.poll_interval_s,
                      give_up_s=s.unreachable_give_up_s)
    daemon_game = GameClient(client, poll_interval_s=s.poll_interval_s)
    poll_stats = perf.Stats()
    stop = asyncio.Event()

    async def daemon_poll():  # the daemon's loop: one ap_poll per poll interval
        while not stop.is_set():
            t = time.perf_counter()
            try:
                await daemon_game.poll()
            except Exception:  # noqa: BLE001
                pass
            poll_stats.add((time.perf_counter() - t) * 1000)
            await asyncio.sleep(s.poll_interval_s)

    await client.connect()
    setup = await game.setup(lineage_id="perfbench0123456789abcdef")
    run = Run.create(s.runs_dir, "perf", label, setup, {})
    server = build_server(game, run, s)
    poller = asyncio.create_task(daemon_poll())
    statuses: dict[str, set] = {}
    try:
        r = await server.dispatch("script_save", {"name": "bench-row", "code": SCRIPT_COPY_CODE,
                                                   "params_schema": SCRIPT_COPY_SCHEMA,
                                                   "doc": "perf bench row"})
        assert r.get("status") != "error", r
        built: list[int] = []
        for rep in range(reps):
            ok(await asyncio.to_thread(h.rcon, "dev_give", {"items": {"wooden-chest": 8}}),
               "dev_give")
            r = await server.dispatch("plan_save", {"name": "bench-small",
                                                    "plan": small_plan(fx, fy + 12)})
            for tool, args in calls(cx, cy, fx, fy, rep):
                if args.get("unit_numbers") == "BUILT":
                    if not built:
                        continue
                    args = {**args, "unit_numbers": built}
                res = await server.dispatch(tool, args)
                statuses.setdefault(tool, set()).add(
                    str(res.get("status")) + (f":{res.get('reason')}" if res.get("reason")
                                              else ""))
                if tool == "build_plan":
                    built = [b["unit_number"] for b in (res.get("report") or {}).get("built", [])
                             if isinstance(b, dict) and b.get("unit_number")]
                elif tool == "pickup_many":
                    built = []
    finally:
        stop.set()
        await poller
        await client.close()
        await asyncio.to_thread(end_any_run, h)
    entries = run.timeline.entries()
    tool_calls = [(e["tool"], e.get("perf")) for e in entries if e.get("kind") == "tool_call"
                  and e["tool"] not in ("script_save",)]
    # area_status / map / plan_check / route twice per round: tell them apart by their order
    labelled, seen = [], {}
    for tool, p in tool_calls:
        if tool in ("area_status", "map", "plan_check", "route", "plan_save", "supply"):
            k = seen.get(tool, 0)
            seen[tool] = k + 1
            tool = f"{tool}#{k % 2 + 1}"
        labelled.append((tool, p))
    return {"label": label, "buildings": info.get("total"), "charted_chunks": info.get("charted"),
            "centre": [cx, cy], "spot": [fx, fy], "reps": reps,
            "by_tool": perf.by_tool(labelled), "statuses": {k: sorted(v)
                                                            for k, v in statuses.items()},
            "poll": poll_stats.take()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="perf_bench.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("synth")
    a.add_argument("--buildings", type=int, required=True)
    a = sub.add_parser("run")
    a.add_argument("--label", required=True)
    a.add_argument("--reps", type=int, default=5)
    a.add_argument("--json", type=Path)
    a.add_argument("--ups-seconds", type=float, default=5.0)
    a = sub.add_parser("ups")
    a.add_argument("--seconds", type=float, default=5.0)
    args = ap.parse_args(argv)
    h = harness()
    if args.cmd == "synth":
        print(json.dumps(synth(h, args.buildings), indent=1))
        return 0
    if args.cmd == "ups":
        print(json.dumps(ups(h, args.seconds), indent=1))
        return 0
    out = asyncio.run(bench(h, args.label, args.reps, prepare(h)))
    out["ups"] = ups(h, args.ups_seconds)
    text = "\n".join(perf.format_by_tool(out["by_tool"]))
    print(f"== {out['label']}: {out['buildings']} buildings, {out['charted_chunks']} charted "
          f"chunks, {out['reps']} reps")
    print(text)
    print("statuses:", json.dumps(out["statuses"]))
    print("daemon poll:", out["poll"])
    print("ups:", json.dumps(out["ups"]))
    if args.json:
        args.json.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
