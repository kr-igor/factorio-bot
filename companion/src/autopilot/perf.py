"""Where a tool call's time goes: the `perf` field of each `tool_call` timeline entry.

A `CallPerf` is made per tool call (tools.FactorioServer.dispatch) and set in a context variable,
so the RCON client (rcon.RconClient.command) adds the call's own exchanges to it, and not the
daemon's poll (another asyncio task with its own context). Fields, compact (ms rounded to 0.1):

- `ms`: the call's wall time;
- `cpu`: the companion's own compute (CPU time of its thread during the call: planning, JSON;
  the daemon's poll on the same thread is in it too, but costs ~0.1 ms);
- `rt`, `out`, `in`, `rcon`: RCON round trips, bytes sent and received, ms from sending a command
  to having its whole reply;
- `lock`: ms waiting for the shared RCON connection (the daemon's poll holding it);
- `lua`: ms the mod spent in its command handlers (the mod times each command with the game's
  profiler and appends it to the reply as "_lua"; this client strips it again);
- `ticks`: game ticks the call used (tick_after - tick_before, when both are known);
- `tick_wait`: for an action, ms from the end of its ap_act to the end of the last ap_status /
  ap_yield: the wall time spent waiting for the game to run the command's ticks;
- `cmd`: round trips per mod command (ap_ prefix dropped).

`ms - cpu - rcon - lock` is the rest: sleeps between status polls, the plan_script sandbox's
child process, file I/O.

`parse_profiler` turns the mod's profiler text ("Duration: 0.123ms", "Elapsed: 1.5ms") into ms;
`strip_lua` takes the "_lua" field off a reply.
"""
from __future__ import annotations

import contextvars
import re
import time
from collections import Counter
from typing import Any

_current: contextvars.ContextVar[CallPerf | None] = contextvars.ContextVar(
    "autopilot_call_perf", default=None)

_PROFILER_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)\s*(ms|us|µs|ns|s)\b")
_UNIT_MS = {"ms": 1.0, "s": 1000.0, "us": 0.001, "µs": 0.001, "ns": 0.000001}
# The mod's bridge appends `,"_lua":"<profiler text>"` as the reply's last field.
_LUA_TAIL_RE = re.compile(r',"_lua":"([^"]*)"\}\s*$')
WAIT_COMMANDS = ("status", "yield")


def parse_profiler(text: Any) -> float | None:
    """ms from a LuaProfiler's text, or None."""
    if not isinstance(text, str):
        return None
    m = _PROFILER_RE.search(text)
    if not m:
        return None
    return float(m.group(1)) * _UNIT_MS[m.group(2)]


def strip_lua(reply: str) -> tuple[str, float | None]:
    """(the reply without its "_lua" field, the mod's ms for the command or None)."""
    m = _LUA_TAIL_RE.search(reply)
    if not m:
        return reply, None
    return reply[:m.start()] + "}", parse_profiler(m.group(1))


def command_name(cmd: str) -> str:
    head = cmd.split(" ", 1)[0].lstrip("/")
    return head[3:] if head.startswith("ap_") else head


class CallPerf:
    def __init__(self, clock=time.perf_counter, cpu_clock=time.thread_time):
        self._clock, self._cpu_clock = clock, cpu_clock
        self.t0, self.cpu0 = clock(), cpu_clock()
        self.rt = 0
        self.out_b = self.in_b = 0
        self.rcon_ms = self.lock_ms = self.lua_ms = 0.0
        self.cmds: Counter = Counter()
        self._act_end: float | None = None
        self._wait_end: float | None = None

    def note_rcon(self, cmd: str, reply_bytes: int, sent_at: float, done_at: float,
                  lock_ms: float, lua_ms: float | None) -> None:
        name = command_name(cmd)
        self.rt += 1
        self.out_b += len(cmd.encode("utf-8"))
        self.in_b += reply_bytes
        self.rcon_ms += (done_at - sent_at) * 1000
        self.lock_ms += lock_ms
        if lua_ms is not None:
            self.lua_ms += lua_ms
        self.cmds[name] += 1
        if name == "act":
            self._act_end = done_at
        elif name in WAIT_COMMANDS and self._act_end is not None:
            self._wait_end = done_at

    def summary(self, ticks: int | None = None) -> dict:
        ms = (self._clock() - self.t0) * 1000
        out: dict[str, Any] = {"ms": round(ms, 1),
                               "cpu": round((self._cpu_clock() - self.cpu0) * 1000, 1)}
        if self.rt:
            out.update(rt=self.rt, out=self.out_b, **{"in": self.in_b},
                       rcon=round(self.rcon_ms, 1), lock=round(self.lock_ms, 1),
                       lua=round(self.lua_ms, 1), cmd=dict(self.cmds))
        if ticks is not None:
            out["ticks"] = ticks
        if self._act_end is not None and self._wait_end is not None:
            out["tick_wait"] = round((self._wait_end - self._act_end) * 1000, 1)
        return out


def begin() -> tuple[CallPerf, contextvars.Token]:
    p = CallPerf()
    return p, _current.set(p)


def end(token: contextvars.Token) -> None:
    _current.reset(token)


def current() -> CallPerf | None:
    return _current.get()


class Stats:
    """Running count / total / max of a repeated cost in ms (the daemon's poll)."""

    def __init__(self):
        self.n, self.total, self.max = 0, 0.0, 0.0

    def add(self, ms: float) -> None:
        self.n += 1
        self.total += ms
        self.max = max(self.max, ms)

    def take(self) -> dict:
        out = {"n": self.n, "avg_ms": round(self.total / self.n, 2) if self.n else None,
               "max_ms": round(self.max, 1)}
        self.n, self.total, self.max = 0, 0.0, 0.0
        return out


def mod_perf(reply: dict) -> dict:
    """ap_perf's reply, compact: {ticks, speed, paused, per_tick_ms: {bucket: ms}, total_ms,
    calls}; per_tick_ms sums every bucket as `all`."""
    buckets = reply.get("buckets") if isinstance(reply.get("buckets"), dict) else {}
    per_tick: dict[str, float] = {}
    total: dict[str, float] = {}
    calls: dict[str, int] = {}
    for name, b in buckets.items():
        t = parse_profiler(reply.get(f"{name}_total"))
        p = parse_profiler(reply.get(f"{name}_per_tick"))
        if t is not None:
            total[name] = round(t, 3)
        if p is not None:
            per_tick[name] = round(p, 4)
        if isinstance(b, dict) and isinstance(b.get("calls"), int):
            calls[name] = b["calls"]
    if per_tick:
        per_tick["all"] = round(sum(v for k, v in per_tick.items()), 4)
    return {"ticks": reply.get("ticks"), "speed": reply.get("speed"),
            "paused": reply.get("paused"), "per_tick_ms": per_tick, "total_ms": total,
            "calls": calls}


# ------------------------------------------------------------------ summaries (call_report, bench)

PHASES = ("ms", "cpu", "rcon", "lock", "lua", "rest", "tick_wait")


def percentile(values: list[float], q: float) -> float | None:
    """The q-th percentile (0..100), nearest rank; None for no values."""
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, -(-len(s) * q // 100) - 1))
    return s[int(k)]


def phases(p: dict) -> dict:
    """One call's perf field with `rest` (ms - cpu - rcon - lock, at least 0) added."""
    out = dict(p)
    if isinstance(p.get("ms"), (int, float)):
        rest = p["ms"] - sum(p.get(k) or 0 for k in ("cpu", "rcon", "lock"))
        out["rest"] = round(max(0.0, rest), 1)
    return out


def by_tool(calls: list[tuple[str, dict]]) -> dict:
    """{tool: {n, <phase>: {p50, p95}, rt: {p50, p95}, speed?}} from (tool, perf) pairs.
    `speed`: the median game seconds per wall second while an action waited for its ticks
    (ticks / 60 / tick_wait), when both are known."""
    grouped: dict[str, list[dict]] = {}
    for tool, p in calls:
        if isinstance(p, dict):
            grouped.setdefault(tool, []).append(phases(p))
    out: dict[str, dict] = {}
    for tool, ps in sorted(grouped.items()):
        row: dict[str, Any] = {"n": len(ps)}
        for k in PHASES + ("rt",):
            vals = [p[k] for p in ps if isinstance(p.get(k), (int, float))]
            if vals:
                row[k] = {"p50": percentile(vals, 50), "p95": percentile(vals, 95)}
        speeds = [p["ticks"] / 60 / (p["tick_wait"] / 1000) for p in ps
                  if isinstance(p.get("ticks"), int) and p["ticks"] > 0
                  and isinstance(p.get("tick_wait"), (int, float)) and p["tick_wait"] > 0]
        if speeds:
            row["speed"] = round(percentile(speeds, 50), 2)
        out[tool] = row
    return out


def format_by_tool(rows: dict) -> list[str]:
    """One line per tool: n, then p50/p95 of each phase in ms."""
    lines = []
    for tool, row in rows.items():
        parts = [f"{tool} n={row['n']}"]
        for k in PHASES + ("rt",):
            if k in row:
                parts.append(f"{k} {row[k]['p50']:g}/{row[k]['p95']:g}")
        if "speed" in row:
            parts.append(f"speed x{row['speed']:g}")
        lines.append(" ".join(parts))
    return lines
