"""How a run spent its tool calls (factory-management plan, Task 1): the baseline for `service`,
the digest and the alerts.

    cd companion && uv run python ../ingame/call_report.py <run_dir> [<run_dir> ...] [--json]

Reads each run's `timeline.jsonl` (its `tool_call` entries and its `checkpoint` entries) and
prints, for the run and for each checkpoint segment (the calls written before that checkpoint's
entry and after the previous one's, then the calls after the last one):

- calls by tool, and the share of `insert` + `take`;
- status calls: a call of a status tool (STATUS_TOOLS) whose next tool call is not an acting
  action (ACTION_TOOLS minus `wait`, `continue_command`, `cancel`): another observation, a
  planning or notes call, a wait, or the end of the run. A check that went straight into an
  action is counted as acted on (`status_acted`), whatever the action was;
- service-able sequences: maximal runs of `insert` / `take` / `walk_to` calls with no other
  action between them (observations, planning and notes don't break a run; a `tool_call` without
  `tool` does, as it may have been an action). A run holding at least one `insert` or `take` and
  at least 2 calls would be one `service` call: its length minus one is the estimated saving. A
  sequence belongs to the segment where it starts.

`--json` prints the same as a list of objects (for the e2e summaries). Read-only over files; it
never contacts a game. Transcript files are never read (they carry the account email).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from autopilot.tools import ACTION_TOOLS

STATUS_TOOLS = ("power", "area_status", "production", "entity", "finished", "observe_self")
TRANSFER_TOOLS = ("insert", "take")
SEQUENCE_TOOLS = TRANSFER_TOOLS + ("walk_to",)
NOT_ACTING = ("wait", "continue_command", "cancel")
ACTING_TOOLS = tuple(t for t in ACTION_TOOLS if t not in NOT_ACTING)
NO_TOOL = "(no tool)"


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


def _stats(tools: list[str], idx: range, status_flags: list[bool | None],
           seqs: list[tuple[int, int]]) -> dict:
    by_tool = Counter(tools[i] for i in idx)
    calls = len(idx)
    transfers = sum(by_tool[t] for t in TRANSFER_TOOLS)
    status_by_tool = Counter(tools[i] for i in idx if status_flags[i])
    status_tool_calls = sum(1 for i in idx if status_flags[i] is not None)
    mine = [length for start, length in seqs if start in idx]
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
    }


def report(run_dir: Path) -> dict:
    """The call report of one run directory (or a timeline.jsonl path)."""
    run_dir = Path(run_dir)
    path = run_dir if run_dir.is_file() else run_dir / "timeline.jsonl"
    entries = read_timeline(path)
    tools: list[str] = []
    marks: list[tuple[int, dict]] = []  # (calls before it, checkpoint entry)
    for entry in entries:
        kind = entry.get("kind")
        if kind == "tool_call":
            tools.append(_tool(entry))
        elif kind == "checkpoint":
            marks.append((len(tools), entry))

    status_flags: list[bool | None] = []
    for i, tool in enumerate(tools):
        if tool not in STATUS_TOOLS:
            status_flags.append(None)
            continue
        nxt = tools[i + 1] if i + 1 < len(tools) else None
        status_flags.append(nxt not in ACTING_TOOLS)
    seqs = _sequences(tools)

    segments = []
    start = 0
    for end, cp in marks:
        label = f"checkpoint {cp.get('n', '?')} ({cp.get('reason') or '?'})"
        segments.append({"segment": label, "tick": cp.get("tick"),
                         **_stats(tools, range(start, end), status_flags, seqs)})
        start = end
    if start < len(tools) or not marks:
        label = "after the last checkpoint" if marks else "whole run"
        segments.append({"segment": label, "tick": None,
                         **_stats(tools, range(start, len(tools)), status_flags, seqs)})

    name = path.parent.name if path.name == "timeline.jsonl" else path.name
    return {"run": name, **_stats(tools, range(len(tools)), status_flags, seqs),
            "segments": segments}


def _line(stats: dict) -> str:
    return (f"{stats['calls']} calls, insert+take {stats['insert_take']} "
            f"({stats['insert_take_share'] * 100:.0f}%), status calls {stats['status_calls']} "
            f"of {stats['status_tool_calls']}, service-able sequences "
            f"{stats['serviceable_sequences']} ({stats['serviceable_calls']} calls, saving "
            f"{stats['serviceable_saving']}, longest {stats['longest_sequence']})")


def format_text(rep: dict) -> str:
    lines = [f"== {rep['run']}", _line(rep)]
    lines.append("  by tool: " + ", ".join(f"{k} {v}" for k, v in rep["by_tool"].items()))
    if rep["status_by_tool"]:
        lines.append("  status calls by tool: "
                     + ", ".join(f"{k} {v}" for k, v in rep["status_by_tool"].items()))
    for seg in rep["segments"]:
        tick = f" @ tick {seg['tick']}" if seg["tick"] is not None else ""
        lines.append(f"  -- {seg['segment']}{tick}: {_line(seg)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="call_report.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (or timeline.jsonl)")
    ap.add_argument("--json", action="store_true", help="print the reports as JSON")
    args = ap.parse_args(argv)
    reports = []
    for run in args.runs:
        path = run if run.is_file() else run / "timeline.jsonl"
        if not path.exists():
            print(f"no timeline: {path}", file=sys.stderr)
            return 2
        reports.append(report(run))
    if args.json:
        print(json.dumps(reports, indent=1))
    else:
        print("\n\n".join(format_text(r) for r in reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
