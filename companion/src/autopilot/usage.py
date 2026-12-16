"""Token accounting for a run: per session (session id) and in total, with an approximate price.

Only usage numbers are read from the player's stream (never message text). Claude Code's
stream-json repeats an assistant message's id and usage for each content block of one API
response, so each message id is counted once per process. Codex and the local player put usage 0
on assistant events and the turn's totals on the `result` event; when a process counted nothing
from assistant events, its `result` usage is taken as that session's usage.

The final `result` event of a Claude Code process also carries `usage` and `total_cost_usd`
(summed over the process's turns, priced by Claude Code at its own rates). They are stored beside
our count (session["result"]) for comparison, but our count is the source: it is live, and it
prices each request by its own model and prompt size.

A warm sub-session (delegate.py: a slot's last session resumed with --resume) keeps its session
id, so its usage goes on in the same record, with the same agent; the report counts the
sub-sessions started fresh and warm (the timeline's delegation start entries).

State is kept in the run dir's `usage.json`, so totals continue across handoffs, continues,
resumes and a companion restart. Shape: {"version": 1, "sessions": {session_id: {...}}}.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from autopilot import pricing

USAGE_FILE = "usage.json"
SAVE_EVERY_S = 5.0  # at most one write this often while messages arrive (the daemon also saves)
FIELDS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")


def _n(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def split_usage(usage: dict) -> dict[str, int]:
    """One message's usage as {input, cache_write_5m, cache_write_1h, cache_read, output}. The
    cache-write split is used when present; without it (or beyond it) writes count as 5m."""
    total_cw = _n(usage.get("cache_creation_input_tokens"))
    detail = usage.get("cache_creation")
    c5 = c1 = 0
    if isinstance(detail, dict):
        c5, c1 = _n(detail.get("ephemeral_5m_input_tokens")), _n(detail.get("ephemeral_1h_input_tokens"))
    c5 += max(0, total_cw - c5 - c1)
    return {"input": _n(usage.get("input_tokens")), "cache_write_5m": c5,
            "cache_write_1h": c1, "cache_read": _n(usage.get("cache_read_input_tokens")),
            "output": _n(usage.get("output_tokens"))}


def _new_session(model: str | None, now: float, agent: str | None = None) -> dict:
    return {"agent": agent, "model": model, **{f: 0 for f in FIELDS}, "usd": 0.0, "unpriced": 0, "messages": 0,
            "tool_calls": 0, "first_at": now, "last_at": now,
            "result": {"input": 0, "cache_write_5m": 0, "cache_write_1h": 0, "cache_read": 0,
                       "output": 0, "cost_usd": 0.0, "results": 0}}


def totals_of(sessions: list[dict]) -> dict:
    """{in, cache_write, cache_read, out, usd?} of the given session records (usd left out when
    any of their requests had no price)."""
    t = {"in": 0, "cache_write": 0, "cache_read": 0, "out": 0}
    usd, priced = 0.0, True
    for s in sessions:
        t["in"] += s["input"]
        t["cache_write"] += s["cache_write_5m"] + s["cache_write_1h"]
        t["cache_read"] += s["cache_read"]
        t["out"] += s["output"]
        usd += s["usd"]
        priced = priced and s["unpriced"] == 0
    if priced and sessions:
        t["usd"] = round(usd, 4)
    return t


class UsageTracker:
    def __init__(self, path: Path, default_model: str | None = None,
                 env: dict[str, str] | None = None, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.default_model = default_model
        self.env = env
        self.clock = clock
        self.sessions: dict[str, dict] = {}
        self.current: str | None = None
        self._seen: set[str] = set()  # message ids of this process
        self._counted = False  # this process counted tokens from assistant events
        self._dirty = False
        self._saved_at = 0.0
        self.agent: str | None = None  # "executor" on a fork (delegate.py); None: the planner
        self._parent: UsageTracker | None = None
        self._load()

    def fork(self, agent: str, default_model: str | None) -> "UsageTracker":
        """A tracker for another process of the same run (the executor): the same sessions and
        file, its own message ids, current session and default model; its sessions carry
        `agent`, and are priced by their own model."""
        t = UsageTracker.__new__(UsageTracker)
        t.__dict__.update(self.__dict__)
        t.agent, t._parent, t.default_model = agent, self, default_model
        t.current, t._seen, t._counted = None, set(), False
        return t

    # ------------------------------------------------------------ persistence

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        sessions = data.get("sessions") if isinstance(data, dict) else None
        if isinstance(sessions, dict):
            self.sessions = {k: v for k, v in sessions.items() if isinstance(v, dict)}
            for rec in self.sessions.values():  # a file from an older shape: fill the gaps
                base = _new_session(rec.get("model"), self.clock())
                for k, v in base.items():
                    rec.setdefault(k, v)

    def save(self) -> None:
        if not self._dirty:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"version": 1, "sessions": self.sessions}, indent=1) + "\n",
                           encoding="utf-8")
            os.replace(tmp, self.path)
            self._dirty = False
            self._saved_at = self.clock()
        except OSError:
            pass  # accounting must never stop a run; the next save tries again

    def _touch(self) -> None:
        self._dirty = True
        if self._parent is not None:
            self._parent._dirty = True
        if self.clock() - self._saved_at >= SAVE_EVERY_S:
            self.save()

    # ------------------------------------------------------------ the stream

    def begin_process(self) -> None:
        """A new Claude Code (or other player) process: message ids and the result check restart."""
        self._seen.clear()
        self._counted = False

    def _session(self, sid: str | None, model: str | None = None) -> dict:
        sid = sid or self.current or "unknown"
        self.current = sid
        rec = self.sessions.get(sid)
        if rec is None:
            rec = self.sessions[sid] = _new_session(model or self.default_model, self.clock(),
                                                    self.agent)
        elif model and not rec.get("model"):
            rec["model"] = model
        rec["last_at"] = self.clock()
        return rec

    def on_event(self, event: dict) -> None:
        """Take the usage numbers (and the tool-call count) from one stream-json event."""
        etype, sid = event.get("type"), event.get("session_id")
        if etype == "system" and event.get("subtype") == "init":
            m = event.get("model")
            self._session(sid, m if isinstance(m, str) else None)
            self._touch()
        elif etype == "assistant":
            msg = event.get("message")
            if isinstance(msg, dict):
                self._assistant(sid if isinstance(sid, str) else None, msg)
        elif etype == "result":
            self._result(sid if isinstance(sid, str) else None, event)

    def _assistant(self, sid: str | None, msg: dict) -> None:
        rec = self._session(sid)
        content = msg.get("content")
        if isinstance(content, list):
            rec["tool_calls"] += sum(1 for b in content
                                     if isinstance(b, dict) and b.get("type") == "tool_use")
        usage, mid = msg.get("usage"), msg.get("id")
        if isinstance(usage, dict):
            if isinstance(mid, str) and mid:
                if mid in self._seen:
                    self._touch()
                    return
                self._seen.add(mid)
            u, m = split_usage(usage), msg.get("model")
            if any(u.values()):  # (Codex and local put 0 here; their totals come on `result`)
                self._add(rec, u, m if isinstance(m, str) and m else rec.get("model"))
                self._counted = True
        self._touch()

    def _add(self, rec: dict, u: dict[str, int], model: str | None) -> None:
        for f in FIELDS:
            rec[f] += u[f]
        rec["messages"] += 1
        cost = pricing.request_cost(pricing.rates_for(model, self.env), u["input"], u["output"],
                                    u["cache_write_5m"], u["cache_write_1h"], u["cache_read"])
        if cost is None:
            rec["unpriced"] += 1
        else:
            rec["usd"] += cost

    def _result(self, sid: str | None, event: dict) -> None:
        rec = self._session(sid)
        usage = event.get("usage")
        if isinstance(usage, dict):
            u = split_usage(usage)
            r = rec["result"]
            r["results"] += 1
            for f in FIELDS:
                r[f] += u[f]
            if isinstance(event.get("total_cost_usd"), (int, float)):
                r["cost_usd"] += float(event["total_cost_usd"])
            if not self._counted and any(u.values()):  # Codex / local: the totals are on result
                self._add(rec, u, rec.get("model"))
                self._counted = True
        self._touch()
        self.save()

    # ------------------------------------------------------------ reading

    def session_totals(self, sid: str | None = None) -> dict | None:
        rec = self.sessions.get(sid or self.current or "")
        return totals_of([rec]) if rec else None

    def run_totals(self) -> dict:
        return totals_of(list(self.sessions.values())) if self.sessions else \
            {"in": 0, "cache_write": 0, "cache_read": 0, "out": 0}

    def executor_totals(self) -> dict | None:
        """Totals of the executor's sessions (all models), None when there were none."""
        recs = [r for r in self.sessions.values() if r.get("agent") == "executor"]
        return totals_of(recs) if recs else None

    def window_payload(self) -> dict:
        """The ap_usage arguments: the run's totals (planner and executor), the current
        session's, the session count, and the executor's share when it has one."""
        out: dict[str, Any] = {"run": self.run_totals(), "sessions": len(self.sessions)}
        ex = self.executor_totals()
        if ex is not None:
            out["executor"] = ex
        cur = self.session_totals()
        if cur is not None:
            out["session"] = cur
        return out

    def timeline_fields(self) -> dict:
        """What a timeline `usage` entry and run_end's `usage_totals` carry."""
        out = {"run": self.run_totals(), "sessions": len(self.sessions),
               "session_id": self.current, "session": self.session_totals()}
        ex = self.executor_totals()
        if ex is not None:
            out["executor"] = ex
        return out


# ------------------------------------------------------------------ the report

def _tok(n: float) -> str:
    return f"{n / 1e6:.2f}M" if n >= 1e5 else (f"{n / 1e3:.1f}k" if n >= 1e3 else f"{int(n)}")


def _dur(s: float) -> str:
    s = int(max(0, s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def report(run_dir: Path) -> str:
    """A per-session table (tokens, approximate price, duration, tool calls) and the run's total,
    from the run dir's usage.json and timeline. Raises FileNotFoundError without usage data."""
    from datetime import datetime
    run_dir = Path(run_dir)
    tr = UsageTracker(run_dir / USAGE_FILE)
    if not tr.sessions:
        raise FileNotFoundError(f"no token usage recorded in {run_dir / USAGE_FILE}")
    rows = [("session", "model", "input", "cache wr", "cache rd", "output", "~USD", "time",
             "calls")]
    recs = sorted(tr.sessions.items(), key=lambda kv: kv[1]["first_at"])

    def row(name, model, rs, dur, calls):
        t = totals_of(rs)
        usd = f"${t['usd']:.2f}" if "usd" in t else "-"
        return (name, model or "-", _tok(t["in"]), _tok(t["cache_write"]), _tok(t["cache_read"]),
                _tok(t["out"]), usd, _dur(dur), str(calls))

    for sid, rec in recs:
        ag = rec.get("agent") or ""
        name = ("[exec] " if ag == "executor" else "[look] " if ag == "look"
                else f"[{ag.split(':', 1)[-1]}] " if ag.startswith("specialist:") else "") \
            + sid[:12]
        rows.append(row(name, rec.get("model"), [rec], rec["last_at"] - rec["first_at"],
                        rec["tool_calls"]))
    entries: list[dict] = []
    try:
        entries = [json.loads(ln) for ln in
                   (run_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
                   if ln.strip()]
    except (OSError, ValueError):
        pass
    calls = sum(1 for e in entries if e.get("kind") == "tool_call")
    wall = 0.0
    if len(entries) >= 2:
        try:
            ts = [datetime.fromisoformat(e["ts"]) for e in (entries[0], entries[-1])]
            wall = (ts[1] - ts[0]).total_seconds()
        except (KeyError, ValueError):
            pass
    all_recs = [r for _, r in recs]
    ex_recs = [r for r in all_recs if r.get("agent") == "executor"]
    if ex_recs:
        rows.append(row("executor", None, ex_recs,
                        sum(r["last_at"] - r["first_at"] for r in ex_recs),
                        sum(r["tool_calls"] for r in ex_recs)))
    look_recs = [r for r in all_recs if r.get("agent") == "look"]
    if look_recs:
        rows.append(row("look", None, look_recs,
                        sum(r["last_at"] - r["first_at"] for r in look_recs),
                        sum(r["tool_calls"] for r in look_recs)))
    for area in sorted({r["agent"] for r in all_recs
                        if str(r.get("agent") or "").startswith("specialist:")}):
        sp = [r for r in all_recs if r.get("agent") == area]
        rows.append(row(area, None, sp, sum(r["last_at"] - r["first_at"] for r in sp),
                        sum(r["tool_calls"] for r in sp)))
    rows.append(row("TOTAL", None, all_recs,
                    wall or sum(r["last_at"] - r["first_at"] for r in all_recs),
                    calls or sum(r["tool_calls"] for r in all_recs)))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(c.ljust(w) if i < 2 else c.rjust(w)
                       for i, (c, w) in enumerate(zip(r, widths))) for r in rows]
    lines.insert(len(lines) - 1, "-" * len(lines[0]))
    lines.append("~USD is an approximate on-demand API price (see pricing.py); a subscription "
                 "bills differently. '-' means no known rates for the model.")
    starts = [e for e in entries if e.get("kind") == "delegation" and e.get("stage") == "start"]
    if starts:
        warm = sum(1 for e in starts if e.get("warm"))
        lines.append(f"Sub-sessions (executor, specialists, look): {len(starts) - warm} started "
                     f"fresh, {warm} warm (resumed)")
    res = [r["result"] for r in all_recs if r["result"]["results"]]
    cc = sum(r["cost_usd"] for r in res)
    if cc:
        lines.append(f"Claude Code's own total_cost_usd over {len(res)} result(s): ${cc:.2f}")
    return "\n".join(lines)
