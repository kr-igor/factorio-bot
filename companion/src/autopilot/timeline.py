"""The run timeline: one JSON object per line, appended and flushed as it happens.

Every entry has `ts` (ISO 8601, UTC) and `kind`. A `tool_call` carries `tool`, `args`, `why`,
`result`, `tick_before`, `tick_after`, `duration_s`. `claude_init` records what Claude Code
reported when a session started (session id, actual model, Claude Code version, tools);
`run_resume` marks a suspended run relaunched with `python -m autopilot resume`. `plan_saved` /
`plan_deleted` record changes to Claude's plan store (name, entries, entities, check; the plan
itself is in the store and, when given inline, in the tool_call's args). `script_saved` /
`script_deleted` record changes to Claude's script store (name, bytes, code_sha256; the code
itself is in the store and in the script_save tool_call's args). Each step of a `do` batch is a
`tool_call` of its own tool (args, why, result as the single tool's) with `batch` (the batch id)
and `step` (1-based); `continued: true` marks the result of a step that yielded and was continued;
the `do` call itself is a `tool_call` with tool `do` and the trimmed summary. Long runs
(longrun.py): `checkpoint` (n, name, reason, tick, ok / error, the notebook's text, usage),
`notes_snapshot` (the notebook every 50 calls), `summary` (calls, wall_s, game_ticks, tokens every
100 calls), `compaction` (Claude Code compacted its history: the stream's event fields),
`isolation` (what the session's init event showed and whether it passed; a run that fails it
ends `isolation_refused`), `objective_check` (judge.py: stage start with the target at Claude's
claim, stage end with the measured result), `goal` (Claude's short-term goal for the player's
panel, from the `goal` tool), `give_up_review` (daemon.py: n, reason, session_id: a "GIVING UP"
reply sent back to the session), `delegation` (delegate.py: the planner's task for the executor model: stage start / init / end, with status, calls, game minutes and the executor session's usage by model; the executor's own tool_calls carry `agent: executor`), `decision` (the `decide` tool: options, chosen, why). `wiki` (a wiki_search / wiki lookup: tool, query or page (and section), bytes of the result, cached, error). A tool_call also carries `result_bytes` (its result's JSON size
before any trimming) and `perf` (where its time went: perf.py). `perf` entries (daemon.py, every
PERF_EVERY_S of wall time while a run is live): the mod's own per-tick and event-handler cost
(ap_perf) and the daemon's poll cost since the last one. Values JSON can't encode are written
with str() rather than failing the run. `usage` entries (daemon.py, every USAGE_RECORD_S of wall
time while a run is live; run_end carries the same as `usage_totals`): the run's tokens {in,
cache_write, cache_read, out, usd?} over all its sessions, the current session's, and the session
count (usage.py; usd is an approximate on-demand API price, see pricing.py). Only numbers.
Area specialists (areas.py): `specialist_alert` (an alert that woke an area's specialist: area,
alert), `specialist_triage` (a supply alert traced and given to the planner as needs_production
instead: area, alert, needs_production) and `area_notes` (an area's notes written: area, text);
their sessions are `delegation`
entries with `area`, their tool calls carry `agent: specialist:<area>`.
Focus (focus.py): `focus` (op set / clear, the focus's fields) and `sweep` (sweep.py: why, the
sweep as the planner got it); a delegation's end entry carries `off_focus_calls` and
`positional_calls` while a focus is set. `defence_review` (areas.py: the periodic defence
review's rating read: woke, outgunned, marginal, nests).
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

KINDS = ("run_start", "tool_call", "notes", "run_end", "error", "claude_init", "run_resume",
         "plan_saved", "plan_deleted", "checkpoint", "notes_snapshot", "summary", "compaction",
         "isolation", "objective_check", "script_saved", "script_deleted", "goal", "perf",
         "give_up_review", "decision", "continue", "lesson", "fresh_session", "handoff",
         "wiki", "usage", "delegation", "spm", "area_notes", "specialist_alert",
         "specialist_triage", "modules", "orientation", "focus", "sweep",
         "defence_review")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Timeline:
    def __init__(self, path: Path, defaults: dict | None = None,
                 lock: threading.Lock | None = None):
        self.path = Path(path)
        self._lock = lock or threading.Lock()
        self._defaults = dict(defaults or {})

    def tagged(self, **fields: Any) -> "Timeline":
        """The same file with `fields` added to every entry (the executor's calls: agent)."""
        return Timeline(self.path, {**self._defaults, **fields}, self._lock)

    def record(self, kind: str, **fields: Any) -> dict:
        """Append one entry and return it. Raises ValueError for an unknown kind or a `ts` field."""
        if kind not in KINDS:
            raise ValueError(f"unknown timeline kind {kind!r}; expected one of {KINDS}")
        if "ts" in fields:
            raise ValueError("'ts' is set by the timeline")
        entry = {"ts": utc_now_iso(), "kind": kind, **self._defaults, **fields}
        line = json.dumps(entry, default=str, ensure_ascii=False) + "\n"
        with self._lock:
            # Opened per entry: each line is written and closed (so flushed) before returning,
            # and no handle outlives the call.
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
        return entry

    def entries(self) -> list[dict]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]
