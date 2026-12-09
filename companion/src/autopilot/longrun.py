"""Long runs: caps, checkpoint saves, notes snapshots and run summaries.

**Caps** (setup.json `caps`: `max_wall_s`, `max_tool_calls`, `max_game_ticks`; None = off) are
copied from Settings when a run starts and may be raised on resume. They count the whole run
across its sessions: tool calls are the run's `tool_call` entries (rejected calls included),
wall time is the sum of its sessions (each from its `run_start` / `run_resume` to its `run_end`,
or to its last entry when the companion died), game ticks run from the tick the run started at
(`start_tick`, the poll before ap_setup). The companion checks them before every tool call (and
the wall cap on every poll as well): a call past a cap is not run and returns
`status: "cap_reached"`; the daemon then stops Claude, saves a checkpoint and records `run_end`
reason `capped`, leaving the game paused in the run so it can be resumed with a raised cap.

**Checkpoints:** `ap_save autopilot-<run dir>-<n>` (the mod refuses any other prefix, so only the
autopilot's own saves are ever written; the run directory name is unique, so a run only ever
writes its own names, numbered on from its last checkpoint after a resume): every
`checkpoint_game_min` game minutes (checked after each tool call), when a technology in
`checkpoint_techs` finishes researching (the research_finished game event), and at the run's end
(finished, capped, suspended, stopped). Each is a `checkpoint` timeline entry with the tick, the
name, the reason, the notebook's text and the run's usage. A save that fails is recorded with
its error and does not stop the run.

**Notes and summaries:** the notebook is snapshot to the timeline (`notes_snapshot`) every
NOTES_SNAPSHOT_EVERY calls; a `summary` entry (calls, wall seconds, game ticks, tokens when the
stream reported them) every SUMMARY_EVERY calls.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from autopilot.config import Settings
from autopilot.protocol import GameError
from autopilot.rcon import RconUnavailable
from autopilot.runs import Run

log = logging.getLogger(__name__)

CAP_KEYS = ("max_wall_s", "max_tool_calls", "max_game_ticks")
USED_KEYS = {"max_wall_s": "wall_s", "max_tool_calls": "tool_calls",
             "max_game_ticks": "game_ticks"}
TICKS_PER_MIN = 3600
NOTES_SNAPSHOT_EVERY = 50
SUMMARY_EVERY = 100
SAVE_PREFIX = "autopilot-"
MAX_SAVE_NAME = 100  # checkpoint.lua's limit


def caps_from_settings(s: Settings) -> dict[str, Any]:
    return {"max_wall_s": s.max_wall_s, "max_tool_calls": s.max_tool_calls,
            "max_game_ticks": s.max_game_ticks}


def run_caps(run: Run) -> dict[str, Any]:
    caps = run.setup.get("caps") if isinstance(run.setup.get("caps"), dict) else {}
    return {k: caps.get(k) or None for k in CAP_KEYS}


def _ts(entry: dict) -> float | None:
    try:
        return datetime.fromisoformat(entry["ts"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def timeline_usage(entries: list[dict]) -> dict[str, Any]:
    """What the run used so far, from its timeline: tool calls, wall seconds of its sessions,
    the last game tick seen, checkpoints saved (the highest n) and the last one's tick."""
    calls, wall = 0, 0.0
    session_start: float | None = None
    last_ts: float | None = None
    last_tick: int | None = None
    checkpoint_n, checkpoint_tick = 0, None
    for e in entries:
        ts = _ts(e)
        kind = e.get("kind")
        if kind in ("run_start", "run_resume"):
            if session_start is not None and last_ts is not None:
                wall += max(0.0, last_ts - session_start)  # a session the companion lost
            session_start = ts
        elif kind == "run_end":
            if session_start is not None and ts is not None:
                wall += max(0.0, ts - session_start)
            session_start = None
        elif kind == "tool_call":
            calls += 1
            for k in ("tick_after", "tick_before"):
                if _int(e.get(k)) is not None:
                    last_tick = e[k]
                    break
        elif kind == "checkpoint":
            if _int(e.get("tick")) is not None:
                last_tick = e["tick"]
                checkpoint_tick = e["tick"]
            if e.get("ok") and _int(e.get("n")) is not None:
                checkpoint_n = max(checkpoint_n, e["n"])
        if ts is not None:
            last_ts = ts
    if session_start is not None and last_ts is not None:
        wall += max(0.0, last_ts - session_start)
    return {"tool_calls": calls, "wall_s": wall, "last_tick": last_tick,
            "checkpoint_n": checkpoint_n, "checkpoint_tick": checkpoint_tick}


def save_name(run: Run, n: int) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]", "-", run.dir_name)
    suffix = f"-{n}"
    stem = stem[:MAX_SAVE_NAME - len(SAVE_PREFIX) - len(suffix)]
    return f"{SAVE_PREFIX}{stem}{suffix}"


class RunGuard:
    """The caps, checkpoint and snapshot bookkeeping of one session of a run (a new one per
    launch, starting from what the timeline says was used before)."""

    def __init__(self, run: Run, settings: Settings, *, tick: int | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.run = run
        self.caps = run_caps(run)
        used = timeline_usage(run.timeline_entries())
        self.tool_calls = used["tool_calls"]
        self.prior_wall_s = used["wall_s"]
        self._clock = clock
        self._t0 = clock()
        start = run.setup.get("start_tick")
        self.start_tick: int | None = start if _int(start) is not None else None
        self.tick: int | None = tick if _int(tick) is not None else used["last_tick"]
        if self.start_tick is None:
            self.start_tick = self.tick
        self.checkpoint_n = used["checkpoint_n"]
        self.last_checkpoint_tick = used["checkpoint_tick"]
        if self.last_checkpoint_tick is None:
            self.last_checkpoint_tick = self.start_tick
        minutes = settings.checkpoint_game_min
        self.interval_ticks = int(minutes * TICKS_PER_MIN) if minutes and minutes > 0 else None
        self.techs = frozenset(settings.checkpoint_techs or ())
        self.cap_hit: dict | None = None
        self.output_tokens = 0
        self.context_tokens: int | None = None
        self._messages: set[str] = set()

    # ---------------------------------------------------------------- usage and caps

    def wall_s(self) -> float:
        return self.prior_wall_s + (self._clock() - self._t0)

    def game_ticks(self) -> int | None:
        if self.tick is None or self.start_tick is None:
            return None
        return max(0, self.tick - self.start_tick)

    def usage(self) -> dict[str, Any]:
        out: dict[str, Any] = {"tool_calls": self.tool_calls, "wall_s": round(self.wall_s(), 1),
                               "game_ticks": self.game_ticks()}
        if self.output_tokens or self.context_tokens is not None:
            out["tokens"] = {"output": self.output_tokens, "context": self.context_tokens}
        return out

    def check(self, keys: tuple[str, ...] = CAP_KEYS) -> dict | None:
        """The first cap reached ({cap, limit, used}), remembered in `cap_hit`; None if none."""
        if self.cap_hit is not None:
            return self.cap_hit
        used = self.usage()
        for key in keys:
            limit = self.caps.get(key)
            value = used[USED_KEYS[key]]
            if limit is not None and value is not None and value >= limit:
                self.cap_hit = {"cap": key, "limit": limit, "used": value}
                return self.cap_hit
        return None

    def check_wall(self) -> dict | None:
        return self.check(("max_wall_s",))

    def cap_result(self) -> dict:
        cap = self.cap_hit or {}
        return {"status": "cap_reached", "cap": cap.get("cap"), "limit": cap.get("limit"),
                "used": cap.get("used"),
                "detail": "this run has reached its cap; the call was not run. The game is "
                          "paused and saved; stop here (the run can be resumed later with a "
                          "higher cap)."}

    # ---------------------------------------------------------------- after a call

    def after_call(self, tick: int | None, result: dict) -> list[tuple[str, Any]]:
        """Count the call; what is due now: ("checkpoint", reason), ("notes", None),
        ("summary", None)."""
        self.tool_calls += 1
        if _int(tick) is not None:
            self.tick = tick
            if self.start_tick is None:
                self.start_tick = tick
            if self.last_checkpoint_tick is None:
                self.last_checkpoint_tick = tick
        due: list[tuple[str, Any]] = []
        techs = self.finished_techs(result)
        if techs:
            due.append(("checkpoint", "research:" + ",".join(techs)))
        elif (self.interval_ticks and self.tick is not None
              and self.last_checkpoint_tick is not None
              and self.tick - self.last_checkpoint_tick >= self.interval_ticks):
            due.append(("checkpoint", "interval"))
        if self.tool_calls % NOTES_SNAPSHOT_EVERY == 0:
            due.append(("notes", None))
        if self.tool_calls % SUMMARY_EVERY == 0:
            due.append(("summary", None))
        return due

    def finished_techs(self, result: dict) -> list[str]:
        events = result.get("game_events")
        events = events.get("events") if isinstance(events, dict) else None
        if not isinstance(events, list):
            return []
        return [e["technology"] for e in events
                if isinstance(e, dict) and e.get("event") == "research_finished"
                and e.get("technology") in self.techs]

    def add_usage(self, message_id: str | None, usage: Any) -> None:
        """Token counts from a stream-json assistant message (each message once: its content
        blocks may arrive as separate events carrying the same usage)."""
        if not isinstance(usage, dict):
            return
        if message_id:
            if message_id in self._messages:
                return
            self._messages.add(message_id)
        out = usage.get("output_tokens")
        if _int(out) is not None:
            self.output_tokens += out
        ctx = [usage.get(k) for k in ("input_tokens", "cache_creation_input_tokens",
                                       "cache_read_input_tokens")]
        if any(_int(v) is not None for v in ctx):
            self.context_tokens = sum(v for v in ctx if _int(v) is not None)

    # ---------------------------------------------------------------- records

    def record_notes(self) -> dict:
        text = self.run.notes_read()
        return self.run.timeline.record("notes_snapshot", calls=self.tool_calls,
                                        chars=len(text), text=text)

    def record_summary(self) -> dict:
        usage = self.usage()
        log.info("run %s: %d tool calls, %.0f s wall, %s game ticks%s", self.run.dir_name,
                 usage["tool_calls"], usage["wall_s"], usage["game_ticks"],
                 f", {usage['tokens']['output']} output tokens" if "tokens" in usage else "")
        return self.run.timeline.record("summary", **usage)

    async def checkpoint(self, game, reason: str, **extra: Any) -> dict:
        """Save the game as the run's next checkpoint; the timeline entry (ok or not)."""
        n = self.checkpoint_n + 1
        name = save_name(self.run, n)
        fields: dict[str, Any] = {"n": n, "name": name, "reason": reason}
        try:
            reply = await game.save(name)
            fields.update(ok=True, tick=reply.get("tick"), paused=reply.get("paused"))
            self.checkpoint_n = n
        except (GameError, RconUnavailable) as e:
            fields.update(ok=False, error=str(e), tick=game.last_tick)
            log.warning("run %s: checkpoint %s not saved: %s", self.run.dir_name, name, e)
        if _int(fields.get("tick")) is not None:
            self.tick = fields["tick"]
        # a failed save waits for the next interval too (a game that can't save is not retried
        # on every call)
        self.last_checkpoint_tick = self.tick if self.tick is not None else \
            self.last_checkpoint_tick
        text = self.run.notes_read()
        return self.run.timeline.record("checkpoint", **fields, notes=text,
                                        usage=self.usage(), **extra)
