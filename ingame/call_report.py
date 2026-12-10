"""How a run spent its tool calls and its thinking: the baseline for `service`, the digest and the
alerts (factory-management plan, Task 1), and the scale measures of the plan_script plan (Task 1):
thinking, entities and calls per module copy.

    cd companion && uv run python ../ingame/call_report.py <run_dir> [<run_dir> ...] [--json]
        [--live-ok]

Reads each run's `timeline.jsonl` (its `tool_call`, `checkpoint` and `plan_saved` entries) and,
when present, the numbers of its `transcript.jsonl` (see `transcript_numbers`), and prints, for
the run and for each checkpoint segment (the calls written before that checkpoint's entry and
after the previous one's, then the calls after the last one):

- calls by tool, and the share of `insert` + `take`;
- status calls: a call of a status tool (STATUS_TOOLS) whose next tool call is not an acting
  action (ACTION_TOOLS minus `wait`, `continue_command`, `cancel`): another observation, a
  planning or notes call, a wait, or the end of the run. A check that went straight into an
  action is counted as acted on (`status_acted`), whatever the action was;
- service-able sequences: maximal runs of `insert` / `take` / `walk_to` calls with no other
  action between them (observations, planning and notes don't break a run; a `tool_call` without
  `tool` does, as it may have been an action). A run holding at least one `insert` or `take` and
  at least 2 calls would be one `service` call: its length minus one is the estimated saving. A
  sequence belongs to the segment where it starts;
- thinking (`null` without a transcript): the thinking tokens *estimated by Claude Code* (its
  `thinking_tokens` events), the thoughts, the longest thought (tokens, ms, the tool after it),
  and the tokens before design tools (DESIGN_TOOLS: planning and script tools) against before
  actions (ACTION_TOOLS) and before anything else;
- entities placed, read from each call's result (fields checked against `fake_game.py` and the
  real timelines of Checkpoints A-D):
  - `place`: 1 when its status is `finished`;
  - `place_line`: the length of `report.placed`;
  - `build_plan` (and a `continue_command` carrying a build report): `report.built_now` (a stored
    plan, built in chunks); else `report.chunk.built`; else the length of `report.built` (an
    inline plan; the older format of a stored plan);
  - a list cut by the result trimming counts its original length (`trimmed`); a yielded result
    counts 0, the command's end is counted when it comes;
- entities planned: the `entities` of each `plan_saved` entry, plus the `summary.entities` of each
  `script_run` that saved nothing (a saved one has its own `plan_saved`);
- thinking tokens per placed and per planned entity;
- calls and thinking per module copy: for each stored plan's save (a `plan_saved` entry),
  - `design_calls`: the design calls (DESIGN_TOOLS) after the previous `plan_saved` of any name,
    up to and including the call that saved this one; `design_thinking` sums every thought in that
    window;
  - `build_calls`: every call after the save, up to and including the first `build_plan` of this
    name whose result has `progress.done` (the older format: `finished` with nothing remaining);
    `build_thinking` sums the same window. `null` when it was never finished before the name was
    saved again or the run ended;
  - a copy is a plan saved by COPY_TOOLS (`plan_tile`, `plan_transform`, `script_run`) or under a
    name saved before.

  This is an approximation: interleaved work (designing one plan while building another) is
  counted in the window where it happens.
- scripts: written (`script_save` ok), runs (`script_run`), re-runs with other params (a run of a
  saved script whose params differ from every earlier run of it), errors by reason.
- time (`perf_report`): per tool, p50 / p95 of each phase of the calls' `perf` fields (the
  companion's compute, RCON, waiting for the connection, the mod's Lua, waiting for ticks: see
  autopilot/perf.py), and the mod's per-tick cost and the daemon's poll from `perf` entries.

A thought (see `thoughts`) is attributed to a timeline call by time: the tool_use after it is
matched to the first `tool_call` entry written at or after the tool_use's timestamp (a tool_call
entry is written when the call ends). A thought after the last call counts in the last segment.

`--json` prints the same as a list of objects (for the e2e summaries). Read-only over files; it
never contacts a game. The transcript is read for numbers and tool names only: no message text
is read into the report (the transcript carries the account email). The transcript of a run whose
timeline has no `run_end` after its last start (a live run) is refused unless `--live-ok`.
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from autopilot import perf
from autopilot.tools import ACTION_TOOLS, PLANNING_TOOLS, SCRIPT_TOOLS

STATUS_TOOLS = ("power", "area_status", "production", "entity", "finished", "observe_self")
TRANSFER_TOOLS = ("insert", "take")
SEQUENCE_TOOLS = TRANSFER_TOOLS + ("walk_to",)
NOT_ACTING = ("wait", "continue_command", "cancel")
ACTING_TOOLS = tuple(t for t in ACTION_TOOLS if t not in NOT_ACTING)
NO_TOOL = "(no tool)"
# PLANNING_TOOLS holds the script tools (tools.py adds SCRIPT_TOOLS to it); kept once each
DESIGN_TOOLS = tuple(dict.fromkeys((*PLANNING_TOOLS, *SCRIPT_TOOLS)))
COPY_TOOLS = ("plan_tile", "plan_transform", "script_run")
TOOL_PREFIX = "mcp__factorio__"
TRANSCRIPT_FILE = "transcript.jsonl"

# The transcript whitelist: only these fields are copied out of a line, each checked by type or
# by pattern. Everything else in the line (message text, thinking, tool inputs and results, the
# init event's account fields, cwd, the result text) is never read into the output.
_WORD = re.compile(r"^[a-z_]{1,30}$")
_TOOL = re.compile(r"^mcp__factorio__[a-z_]{1,40}$")
_MODEL = re.compile(r"^[a-z0-9.\-\[\]]{1,40}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$")
_VERSION = re.compile(r"^\d{1,4}(\.\d{1,6}){0,3}$")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
              "cache_creation_input_tokens")


class LiveRun(Exception):
    """The run's timeline has no run_end after its last start: its transcript is still being
    written."""


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def _usage(u) -> dict | None:
    if not isinstance(u, dict):
        return None
    out = {k: u[k] for k in USAGE_KEYS if isinstance(u.get(k), int)
           and not isinstance(u.get(k), bool)}
    return out or None


def _numbers_of(raw: dict) -> dict:
    """The whitelisted fields of one transcript line, in a new dict."""
    out: dict = {}
    for key in ("type", "subtype"):
        v = raw.get(key)
        if isinstance(v, str) and _WORD.match(v):
            out[key] = v
    for key in ("estimated_tokens", "estimated_tokens_delta", "thinking_duration_ms"):
        if _num(raw.get(key)):
            out[key] = raw[key]
    ts = raw.get("timestamp")
    if isinstance(ts, str) and _ISO.match(ts):
        out["timestamp"] = ts
    if out.get("type") == "system" and out.get("subtype") == "init":
        v = raw.get("claude_code_version")
        if isinstance(v, str) and _VERSION.match(v):
            out["claude_code_version"] = v
    if out.get("type") == "result":
        u = _usage(raw.get("usage"))
        if u:
            out["usage"] = u
    msg = raw.get("message")
    if isinstance(msg, dict):
        u = _usage(msg.get("usage"))
        if u:
            out["usage"] = u
        model = msg.get("model")
        if isinstance(model, str) and _MODEL.match(model):
            out["model"] = model
        content = msg.get("content")
        if isinstance(content, list):
            blocks, tools = [], []
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                bt = bt if isinstance(bt, str) and _WORD.match(bt) else "other"
                blocks.append(bt)
                if bt == "tool_use":
                    name = b.get("name")
                    tools.append(name if isinstance(name, str) and _TOOL.match(name)
                                 else "other")
            if blocks:
                out["blocks"] = blocks
            if tools:
                out["tools"] = tools
    return out


def transcript_numbers(path: Path, strict: bool = False) -> dict:
    """The numbers of a `transcript.jsonl`, read line by line; each line is dropped once its
    whitelisted fields are copied (`_numbers_of`). Returns {entries: [...], bad_lines,
    claude_code_version}. A malformed line is counted, never echoed; with `strict` it raises a
    ValueError naming its line number only."""
    entries: list[dict] = []
    bad = 0
    version = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                raw = None
            if not isinstance(raw, dict):
                bad += 1
                if strict:
                    raise ValueError(f"transcript line {n}: not a JSON object") from None
                continue
            entry = _numbers_of(raw)
            del raw
            if "claude_code_version" in entry:
                version = entry["claude_code_version"]
            entries.append(entry)
    return {"entries": entries, "bad_lines": bad, "claude_code_version": version}


def thoughts(entries: list[dict]) -> list[dict]:
    """The thoughts in transcript numbers: a thought is a maximal run of `thinking_tokens`
    events whose `estimated_tokens` rises; its size is the last value, its duration the next
    assistant entry's `thinking_duration_ms`, its tool and timestamp those of the next tool_use
    (`tool` None if none follows)."""
    out: list[dict] = []
    current: dict | None = None
    pending: list[dict] = []  # thoughts still waiting for their tool_use

    def close():
        nonlocal current
        if current is not None:
            pending.append(current)
            out.append(current)
            current = None

    for e in entries:
        if e.get("type") == "system" and e.get("subtype") == "thinking_tokens":
            est = e.get("estimated_tokens")
            if not _num(est):
                continue
            if current is not None and est <= current["tokens"]:
                close()
            if current is None:
                current = {"tokens": est, "ms": None, "tool": None, "timestamp": None}
            else:
                current["tokens"] = est
            continue
        if e.get("type") != "assistant":
            continue
        if _num(e.get("thinking_duration_ms")):
            close()
            if pending and pending[-1]["ms"] is None:
                pending[-1]["ms"] = e["thinking_duration_ms"]
        if e.get("tools"):
            close()
            tool = e["tools"][0]
            for t in pending:
                t["tool"] = tool[len(TOOL_PREFIX):] if tool.startswith(TOOL_PREFIX) else tool
                t["timestamp"] = e.get("timestamp")
            pending.clear()
    close()
    return out


def transcript_measures(numbers: dict) -> dict:
    """The candidate measures of thinking, side by side: the thoughts' estimated tokens (the
    report's measure), the sum of `estimated_tokens_delta`, the result events' `output_tokens`,
    the per-message `output_tokens`, and the `thinking_duration_ms` entries."""
    entries = numbers["entries"]
    th = thoughts(entries)
    result_out = [e["usage"].get("output_tokens", 0) for e in entries
                  if e.get("type") == "result" and "usage" in e]
    durations = [e["thinking_duration_ms"] for e in entries
                 if e.get("type") == "assistant" and _num(e.get("thinking_duration_ms"))]
    models = Counter(e["model"] for e in entries
                     if e.get("type") == "assistant" and "model" in e)
    return {
        "claude_code_version": numbers["claude_code_version"],
        "bad_lines": numbers["bad_lines"],
        "thinking_events": sum(1 for e in entries if e.get("subtype") == "thinking_tokens"),
        "thoughts": len(th),
        "estimated_tokens": sum(t["tokens"] for t in th),
        "estimated_tokens_delta_sum": sum(e.get("estimated_tokens_delta", 0) for e in entries
                                          if e.get("subtype") == "thinking_tokens"),
        "result_output_tokens": sum(result_out) if result_out else None,
        "result_events": len(result_out),
        "message_output_tokens": sum(e["usage"].get("output_tokens", 0) for e in entries
                                     if e.get("type") == "assistant" and "usage" in e),
        "assistant_entries": sum(1 for e in entries if e.get("type") == "assistant"),
        "thinking_entries": len(durations),
        "thinking_ms_total": sum(durations),
        "thinking_ms_max": max(durations, default=None),
        "models": dict(models),
    }


def read_timeline(path: Path) -> list[dict]:
    """The timeline's entries; blank or unreadable lines are skipped."""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                out.append(entry)
    return out


def _tool(entry: dict) -> str:
    tool = entry.get("tool")
    return tool if isinstance(tool, str) and tool else NO_TOOL


def _time(ts) -> float | None:
    if not isinstance(ts, str) or not _ISO.match(ts):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _live(entries: list[dict]) -> bool:
    """No run_end after the last run_start / run_resume."""
    last = None
    for e in entries:
        if e.get("kind") in ("run_start", "run_resume", "run_end"):
            last = e["kind"]
    return last != "run_end"


def _listed(result: dict, report: dict, key: str) -> int:
    lst = report.get(key)
    n = len(lst) if isinstance(lst, list) else 0
    trimmed = result.get("trimmed")
    if isinstance(trimmed, dict):
        m = re.match(r"^(\d+) items", str(trimmed.get(f"report.{key}", "")))
        if m:
            n = max(n, int(m.group(1)))
    return n


def placed(tool: str, result) -> int:
    """Entities one call placed, from its result (see the module docstring)."""
    if not isinstance(result, dict):
        return 0
    status = result.get("status")
    if status == "yielded":
        return 0
    rep = result.get("report") if isinstance(result.get("report"), dict) else {}
    if tool == "place":
        return 1 if status == "finished" else 0
    if tool in ("build_plan", "continue_command"):
        if isinstance(rep.get("built_now"), int):
            return max(0, rep["built_now"])
        chunk = rep.get("chunk")
        if isinstance(chunk, dict) and isinstance(chunk.get("built"), int):
            return chunk["built"]
        if "built" in rep:
            return _listed(result, rep, "built")
    if tool in ("place_line", "continue_command") and "placed" in rep:
        return _listed(result, rep, "placed")
    return 0


def _build_done(result) -> bool:
    """A build_plan result that says the whole plan stands."""
    if not isinstance(result, dict) or result.get("status") != "finished":
        return False
    rep = result.get("report") if isinstance(result.get("report"), dict) else {}
    prog = rep.get("progress")
    if isinstance(prog, dict):
        return prog.get("done") is True
    return isinstance(rep.get("remaining"), list) and not rep["remaining"] and "total" in rep


def _sequences(tools: list[str]) -> list[tuple[int, int]]:
    """(start index, length in calls) of each service-able sequence over the tool names."""
    out = []
    current: list[int] = []

    def close():
        if len(current) >= 2 and any(tools[i] in TRANSFER_TOOLS for i in current):
            out.append((current[0], len(current)))
        current.clear()

    for i, tool in enumerate(tools):
        if tool in SEQUENCE_TOOLS:
            current.append(i)
        elif tool in ACTION_TOOLS or tool == NO_TOOL:
            close()
    close()
    return out


def _thinking(th: list[dict] | None) -> dict | None:
    if th is None:
        return None
    tokens = sum(t["tokens"] for t in th)
    design = sum(t["tokens"] for t in th if t["tool"] in DESIGN_TOOLS)
    action = sum(t["tokens"] for t in th if t["tool"] in ACTION_TOOLS)
    longest = max(th, key=lambda t: t["tokens"], default=None)
    ms = [t["ms"] for t in th if _num(t["ms"])]
    return {
        "tokens": tokens,
        "thoughts": len(th),
        "longest": ({k: longest[k] for k in ("tokens", "ms", "tool")} if longest else None),
        "longest_ms": max(ms, default=None),
        "before_design": design,
        "before_actions": action,
        "before_other": tokens - design - action,
        "design_share": round(design / tokens, 3) if tokens else None,
        "action_share": round(action / tokens, 3) if tokens else None,
    }


def _ratio(a, b):
    return round(a / b, 1) if a is not None and b else None


def _stats(tools: list[str], idx: range, status_flags: list[bool | None],
           seqs: list[tuple[int, int]], placed_n: list[int], planned_at: list[int],
           th: list[dict] | None) -> dict:
    by_tool = Counter(tools[i] for i in idx)
    calls = len(idx)
    transfers = sum(by_tool[t] for t in TRANSFER_TOOLS)
    status_by_tool = Counter(tools[i] for i in idx if status_flags[i])
    status_tool_calls = sum(1 for i in idx if status_flags[i] is not None)
    mine = [length for start, length in seqs if start in idx]
    ent_placed = sum(placed_n[i] for i in idx)
    ent_planned = sum(planned_at[i] for i in idx)
    thinking = _thinking(th)
    tokens = thinking["tokens"] if thinking else None
    return {
        "calls": calls,
        "by_tool": dict(sorted(by_tool.items(), key=lambda kv: (-kv[1], kv[0]))),
        "insert_take": transfers,
        "insert_take_share": round(transfers / calls, 3) if calls else 0.0,
        "status_tool_calls": status_tool_calls,
        "status_calls": sum(status_by_tool.values()),
        "status_acted": status_tool_calls - sum(status_by_tool.values()),
        "status_by_tool": dict(sorted(status_by_tool.items(), key=lambda kv: (-kv[1], kv[0]))),
        "serviceable_sequences": len(mine),
        "serviceable_calls": sum(mine),
        "serviceable_saving": sum(n - 1 for n in mine),
        "longest_sequence": max(mine, default=0),
        "thinking": thinking,
        "entities_placed": ent_placed,
        "entities_planned": ent_planned,
        "thinking_per_placed": _ratio(tokens, ent_placed),
        "thinking_per_planned": _ratio(tokens, ent_planned),
    }


def _copies(calls: list[dict], saves: list[dict], call_tokens: list[int] | None) -> list[dict]:
    """The design and build windows of each plan save (see the module docstring)."""
    tools = [c["tool"] for c in calls]

    def tokens(lo: int, hi: int):  # thoughts attributed to calls lo..hi-1
        return None if call_tokens is None else sum(call_tokens[lo:hi])

    out = []
    seen: set[str] = set()
    prev = -1
    for k, s in enumerate(saves):
        c = s["call"]  # the index of the call that saved it
        lo = prev + 1
        design = sum(1 for i in range(lo, min(c + 1, len(tools))) if tools[i] in DESIGN_TOOLS)
        nxt_same = next((o["call"] for o in saves[k + 1:] if o["name"] == s["name"]),
                        len(calls))
        done = None
        for i in range(c + 1, min(nxt_same + 1, len(calls))):
            args = calls[i]["args"]
            if (tools[i] == "build_plan" and isinstance(args, dict)
                    and args.get("plan_name") == s["name"] and _build_done(calls[i]["result"])):
                done = i
                break
        by = tools[c] if c < len(tools) else NO_TOOL
        out.append({
            "name": s["name"],
            "saved_by": by,
            "copy": by in COPY_TOOLS or s["name"] in seen,
            "entities": s["entities"],
            "design_calls": design,
            "design_thinking": tokens(lo, c + 1),
            "build_calls": None if done is None else done - c,
            "build_thinking": None if done is None else tokens(c + 1, done + 1),
        })
        seen.add(s["name"])
        prev = c
    return out


def _copy_summary(copies: list[dict]) -> dict:
    def part(rows):
        built = [r for r in rows if r["build_calls"] is not None]
        mean = (lambda xs: round(sum(xs) / len(xs), 1) if xs else None)
        th = [r["design_thinking"] for r in rows if r["design_thinking"] is not None]
        bth = [r["build_thinking"] for r in built if r["build_thinking"] is not None]
        return {"saves": len(rows), "built": len(built),
                "design_calls": mean([r["design_calls"] for r in rows]),
                "design_thinking": mean(th) if th else None,
                "build_calls": mean([r["build_calls"] for r in built]),
                "build_thinking": mean(bth) if bth else None}
    return {"originals": part([r for r in copies if not r["copy"]]),
            "copies": part([r for r in copies if r["copy"]])}


def _scripts(calls: list[dict]) -> dict:
    written = runs = reruns = 0
    errors: Counter = Counter()
    seen: dict[str, list[str]] = {}
    for c in calls:
        res = c["result"] if isinstance(c["result"], dict) else {}
        args = c["args"] if isinstance(c["args"], dict) else {}
        if c["tool"] not in ("script_save", "script_run"):
            continue
        if res.get("status") == "error":
            reason = res.get("reason")
            errors[reason if isinstance(reason, str) and _WORD.match(reason) else "other"] += 1
        if c["tool"] == "script_save" and res.get("status") != "error":
            written += 1
        elif c["tool"] == "script_run":
            runs += 1
            name = args.get("name")
            if isinstance(name, str) and res.get("status") != "error":
                params = json.dumps(res.get("params", args.get("params")), sort_keys=True)
                earlier = seen.setdefault(name, [])
                if earlier and params not in earlier:
                    reruns += 1
                earlier.append(params)
    return {"written": written, "runs": runs, "reruns_other_params": reruns,
            "errors": dict(sorted(errors.items()))}


def report(run_dir: Path, live_ok: bool = False) -> dict:
    """The call report of one run directory (or a timeline.jsonl path). Raises LiveRun when the
    run has a transcript but no run_end and `live_ok` is false."""
    run_dir = Path(run_dir)
    path = run_dir if run_dir.is_file() else run_dir / "timeline.jsonl"
    name = path.parent.name if path.name == "timeline.jsonl" else path.name
    entries = read_timeline(path)
    calls: list[dict] = []
    marks: list[tuple[int, dict]] = []  # (calls before it, checkpoint entry)
    saves: list[dict] = []
    for entry in entries:
        kind = entry.get("kind")
        if kind == "tool_call":
            calls.append({"tool": _tool(entry), "ts": _time(entry.get("ts")),
                          "args": entry.get("args"), "result": entry.get("result")})
        elif kind == "checkpoint":
            marks.append((len(calls), entry))
        elif kind == "plan_saved":
            ent = entry.get("entities")
            saves.append({"call": len(calls), "name": str(entry.get("name")),
                          "entities": ent if isinstance(ent, int) else 0})
    tools = [c["tool"] for c in calls]

    transcript = path.parent / TRANSCRIPT_FILE
    th: list[dict] | None = None
    measures = None
    if transcript.exists():
        if _live(entries) and not live_ok:
            raise LiveRun(f"{name}: the timeline has no run_end (a live run?); pass --live-ok "
                          f"to read its transcript")
        numbers = transcript_numbers(transcript)
        measures = transcript_measures(numbers)
        th = thoughts(numbers["entries"])
    call_ts = [c["ts"] if c["ts"] is not None else float("-inf") for c in calls]
    for i in range(1, len(call_ts)):  # keep it sorted for bisect
        call_ts[i] = max(call_ts[i], call_ts[i - 1])
    call_of: list[int] = []
    if th is not None:
        for t in th:
            ts = _time(t["timestamp"]) if t["tool"] is not None else None
            call_of.append(len(calls) if ts is None else bisect.bisect_left(call_ts, ts))
    call_tokens = None
    if th is not None:
        call_tokens = [0] * (len(calls) + 1)
        for t, i in zip(th, call_of):
            call_tokens[i] += t["tokens"]

    status_flags: list[bool | None] = []
    for i, tool in enumerate(tools):
        if tool not in STATUS_TOOLS:
            status_flags.append(None)
            continue
        nxt = tools[i + 1] if i + 1 < len(tools) else None
        status_flags.append(nxt not in ACTING_TOOLS)
    seqs = _sequences(tools)
    placed_n = [placed(c["tool"], c["result"]) for c in calls]
    planned_at = [0] * (len(calls) + 1)
    for s in saves:
        planned_at[min(s["call"], len(calls))] += s["entities"]
    for i, c in enumerate(calls):
        res = c["result"] if isinstance(c["result"], dict) else {}
        summ = res.get("summary")
        if (c["tool"] == "script_run" and res.get("status") != "error" and not res.get("saved")
                and isinstance(summ, dict) and isinstance(summ.get("entities"), int)):
            planned_at[i] += summ["entities"]

    def stats(lo: int, hi: int, tail: bool) -> dict:
        idx = range(lo, hi)
        mine = None
        if th is not None:
            top = len(calls) + 1 if tail else hi
            mine = [t for t, i in zip(th, call_of) if lo <= i < top]
        out = _stats(tools, idx, status_flags, seqs, placed_n, planned_at, mine)
        if tail and hi == len(calls) and planned_at[len(calls)]:
            out["entities_planned"] += planned_at[len(calls)]
            if out["thinking"]:
                out["thinking_per_planned"] = _ratio(out["thinking"]["tokens"],
                                                     out["entities_planned"])
        return out

    segments = []
    start = 0
    for k, (end, cp) in enumerate(marks):
        last = k == len(marks) - 1
        label = f"checkpoint {cp.get('n', '?')} ({cp.get('reason') or '?'})"
        segments.append({"segment": label, "tick": cp.get("tick"),
                         **stats(start, end, tail=last and end >= len(tools))})
        start = end
    if start < len(tools) or not marks:
        label = "after the last checkpoint" if marks else "whole run"
        segments.append({"segment": label, "tick": None, **stats(start, len(tools), True)})

    copies = _copies(calls, saves, call_tokens)
    return {"run": name, "live": _live(entries), **stats(0, len(tools), True),
            "measures": measures, "segments": segments, "copies": copies,
            "per_copy": _copy_summary(copies), "scripts": _scripts(calls),
            "perf": perf_report(entries)}


def perf_report(entries: list[dict]) -> dict:
    """Where the time went: per tool, p50 / p95 of each phase of the calls' `perf` fields
    (autopilot/perf.py: ms, cpu, rcon, lock, lua, rest, tick_wait; rt round trips; speed). A call
    with no `perf` (an older timeline) counts its duration_s as `ms` only. `mod`: from the
    `perf` entries, the mod's per-tick cost (p50 / max of their `all`, ms) and the daemon's
    poll (calls, average and longest ms)."""
    calls = []
    per_tick, poll_avg, poll_max, polls = [], [], [], 0
    for e in entries:
        if e.get("kind") == "tool_call":
            p = e.get("perf")
            if not isinstance(p, dict) and isinstance(e.get("duration_s"), (int, float)):
                p = {"ms": round(e["duration_s"] * 1000, 1)}
            calls.append((_tool(e), p))
        elif e.get("kind") == "perf":
            mod = e.get("mod") if isinstance(e.get("mod"), dict) else {}
            v = (mod.get("per_tick_ms") or {}).get("all")
            if isinstance(v, (int, float)):
                per_tick.append(v)
            poll = e.get("poll") if isinstance(e.get("poll"), dict) else {}
            if isinstance(poll.get("n"), int):
                polls += poll["n"]
            if isinstance(poll.get("avg_ms"), (int, float)):
                poll_avg.append(poll["avg_ms"])
            if isinstance(poll.get("max_ms"), (int, float)):
                poll_max.append(poll["max_ms"])
    mod = None
    if per_tick or polls:
        mod = {"entries": len(per_tick), "tick_ms_p50": perf.percentile(per_tick, 50),
               "tick_ms_max": max(per_tick) if per_tick else None, "polls": polls,
               "poll_ms_avg": perf.percentile(poll_avg, 50),
               "poll_ms_max": max(poll_max) if poll_max else None}
    return {"by_tool": perf.by_tool(calls), "mod": mod}


def _line(stats: dict) -> str:
    return (f"{stats['calls']} calls, insert+take {stats['insert_take']} "
            f"({stats['insert_take_share'] * 100:.0f}%), status calls {stats['status_calls']} "
            f"of {stats['status_tool_calls']}, service-able sequences "
            f"{stats['serviceable_sequences']} ({stats['serviceable_calls']} calls, saving "
            f"{stats['serviceable_saving']}, longest {stats['longest_sequence']})")


def _thinking_line(stats: dict) -> str:
    t = stats["thinking"]
    ents = (f"entities placed {stats['entities_placed']}, planned {stats['entities_planned']}")
    if t is None:
        return f"thinking: no transcript; {ents}"
    lg = t["longest"]
    longest = (f"longest {lg['tokens']} tokens / {lg['ms']} ms before {lg['tool']}"
               if lg else "longest -")
    share = (f"{t['design_share'] * 100:.0f}% before design, "
             f"{t['action_share'] * 100:.0f}% before actions" if t["tokens"] else "-")
    return (f"thinking (estimated by Claude Code): {t['tokens']} tokens in {t['thoughts']} "
            f"thoughts, {longest}; {share}; {ents}; tokens per placed "
            f"{stats['thinking_per_placed']}, per planned {stats['thinking_per_planned']}")


def format_text(rep: dict) -> str:
    lines = [f"== {rep['run']}" + (" (live: a snapshot)" if rep.get("live") else ""),
             _line(rep), "  " + _thinking_line(rep)]
    lines.append("  by tool: " + ", ".join(f"{k} {v}" for k, v in rep["by_tool"].items()))
    if rep["status_by_tool"]:
        lines.append("  status calls by tool: "
                     + ", ".join(f"{k} {v}" for k, v in rep["status_by_tool"].items()))
    m = rep.get("measures")
    if m:
        lines.append(f"  measures: estimated {m['estimated_tokens']} (delta sum "
                     f"{m['estimated_tokens_delta_sum']}), result output_tokens "
                     f"{m['result_output_tokens']}, per-message output_tokens "
                     f"{m['message_output_tokens']}, thinking ms {m['thinking_ms_total']} "
                     f"(max {m['thinking_ms_max']}), bad lines {m['bad_lines']}")
    for seg in rep["segments"]:
        tick = f" @ tick {seg['tick']}" if seg["tick"] is not None else ""
        lines.append(f"  -- {seg['segment']}{tick}: {_line(seg)}")
        lines.append("     " + _thinking_line(seg))
    pc = rep["per_copy"]
    for kind, label in (("originals", "original"), ("copies", "copy")):
        p = pc[kind]
        lines.append(f"  per module {label}: {p['saves']} saves ({p['built']} built); mean "
                     f"design calls {p['design_calls']}, design thinking {p['design_thinking']}, "
                     f"build calls {p['build_calls']}, build thinking {p['build_thinking']}")
    sc = rep["scripts"]
    lines.append(f"  scripts: written {sc['written']}, runs {sc['runs']}, re-runs with other "
                 f"params {sc['reruns_other_params']}, errors {sc['errors'] or 0}")
    pr = rep.get("perf") or {}
    if pr.get("by_tool"):
        lines.append("  time per tool (ms, p50/p95):")
        lines.extend("    " + line for line in perf.format_by_tool(pr["by_tool"]))
    if pr.get("mod"):
        m = pr["mod"]
        lines.append(f"  mod per tick: p50 {m['tick_ms_p50']} ms, max {m['tick_ms_max']} ms "
                     f"({m['entries']} samples); daemon poll: {m['polls']} polls, avg "
                     f"{m['poll_ms_avg']} ms, max {m['poll_ms_max']} ms")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="call_report.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (or timeline.jsonl)")
    ap.add_argument("--json", action="store_true", help="print the reports as JSON")
    ap.add_argument("--live-ok", action="store_true",
                    help="read the transcript of a run without run_end (numbers are partial)")
    args = ap.parse_args(argv)
    reports = []
    for run in args.runs:
        path = run if run.is_file() else run / "timeline.jsonl"
        if not path.exists():
            print(f"no timeline: {path}", file=sys.stderr)
            return 2
        try:
            reports.append(report(run, live_ok=args.live_ok))
        except LiveRun as e:
            print(str(e), file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps(reports, indent=1))
    else:
        print("\n\n".join(format_text(r) for r in reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
