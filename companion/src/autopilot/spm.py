"""Science per minute over a run: the timeline `spm` entries and the milestone report.

The daemon records an `spm` entry every SPM_RECORD_S of a run (daemon.py): `full_set` (full sets
consumed by labs per minute, the lowest consumption among the current research's packs),
`packs` ({pack: consumed_per_min}), `limited_by`, `research`, `game_tick`. `python -m autopilot
spm <run_dir>` prints them and the time each of MILESTONES was first reached.
"""
from __future__ import annotations

import json
from pathlib import Path

SPM_RECORD_S = 600.0
MILESTONES = (60, 300, 600)


def entry_fields(reply: dict) -> dict:
    """The timeline fields of an ap_spm reply: only numbers and names."""
    packs = reply.get("packs") or {}
    return {"full_set": reply.get("full_set", 0), "limited_by": reply.get("limited_by"),
            "research": reply.get("research"),
            "research_per_min": reply.get("research_per_min"),
            "packs": {k: v.get("consumed_per_min", 0) for k, v in packs.items()
                      if isinstance(v, dict)},
            "game_tick": reply.get("tick")}


def _entries(run_dir: Path) -> tuple[list[dict], dict | None]:
    spm, start = [], None
    for ln in (Path(run_dir) / "timeline.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("kind") == "spm":
            spm.append(e)
        elif e.get("kind") == "run_start" and start is None:
            start = e
    return spm, start


def milestones(entries: list[dict]) -> dict[int, dict | None]:
    """For each milestone, the first entry whose full_set reached it (None: never)."""
    out: dict[int, dict | None] = {}
    for m in MILESTONES:
        out[m] = next((e for e in entries if (e.get("full_set") or 0) >= m), None)
    return out


def _minutes(e: dict, first_tick: float | None) -> str:
    t = e.get("game_tick")
    if isinstance(t, (int, float)) and first_tick is not None:
        return f"{(t - first_tick) / 3600:.0f} game min"
    return str(e.get("ts", "?"))


def report(run_dir: Path) -> str:
    """The SPM timeline and the milestones. FileNotFoundError without a timeline."""
    entries, start = _entries(run_dir)
    if not entries:
        return "no spm entries recorded"
    first_tick = ((start.get("setup") or {}).get("tick") or None) if start else None
    if not isinstance(first_tick, (int, float)):
        first_tick = None
    rows = ["time            SPM  limited by                 packs consumed/min"]
    for e in entries:
        packs = ", ".join(f"{k.replace('-science-pack', '')} {v:g}"
                          for k, v in (e.get("packs") or {}).items())
        rows.append(f"{_minutes(e, first_tick):<14}{e.get('full_set', 0):>5g}  "
                    f"{str(e.get('limited_by') or '-'):<25}  {packs}")
    rows.append("")
    for m, e in milestones(entries).items():
        rows.append(f"{m} SPM: " + (f"first seen at {_minutes(e, first_tick)}" if e else "not reached"))
    return "\n".join(rows)
