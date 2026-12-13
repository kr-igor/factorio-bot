"""Learning from mistakes, by the companion (no model calls).

1. Repeats, at once: each session's server keeps its last WINDOW calls. When a call fails the way
   one of them failed (same tool, reason and detail with numbers blanked) for the REPEAT-th time,
   its result carries `repeated`: the count and that the same call fails the same way. (Live run
   2026-12-13: belt_line failed "farther than 64 tiles" 25 times, scan on entity names 27.)
2. A digest, at every session start: the failures repeated at least DIGEST_MIN times in the
   game's last DIGEST_CALLS tool calls, most first, read from the timeline into the prompt beside
   the lessons (prompt_section). Every session reads it: planner, executor, specialists.
3. Lessons from reports: a delegated session's report may end with `Lesson: <fact>` lines
   (report_lessons); delegate.py saves them to the game's lessons with the report as evidence.
"""
from __future__ import annotations

import json
import re
from collections import Counter, deque
from pathlib import Path

WINDOW = 40
REPEAT = 3
DIGEST_CALLS = 600
DIGEST_MIN = 3
DIGEST_TOP = 6
DETAIL_KEY = 90
LESSON_RE = re.compile(r"^\s*[-*]?\s*lesson\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
MAX_REPORT_LESSONS = 2


def _detail(result: dict) -> str:
    d = result.get("detail")
    if not isinstance(d, str):
        rep = result.get("report")
        d = rep.get("detail") if isinstance(rep, dict) else None
    return d if isinstance(d, str) else ""


def failure_key(tool: str, result) -> tuple[str, str, str] | None:
    """(tool, reason, detail with numbers blanked) of a failed result; None when it didn't fail."""
    if not isinstance(result, dict) or result.get("status") not in ("error", "blocked"):
        return None
    reason = result.get("reason")
    if not isinstance(reason, str) or reason in ("yielded", "cap_reached", "busy"):
        return None
    detail = re.sub(r"-?\d+(\.\d+)?", "#", _detail(result))
    return tool, reason, " ".join(detail.split())[:DETAIL_KEY]


class Repeats:
    """One session's recent calls; `note` gives the `repeated` text for a repeated failure."""

    def __init__(self, window: int = WINDOW, repeat: int = REPEAT):
        self.recent: deque = deque(maxlen=window)
        self.repeat = repeat

    def note(self, tool: str, result) -> str | None:
        key = failure_key(tool, result)
        self.recent.append(key)
        if key is None:
            return None
        n = sum(1 for k in self.recent if k == key)
        if n < self.repeat:
            return None
        nth = {1: "st", 2: "nd", 3: "rd"}.get(n if n < 20 else n % 10, "th")
        return (f"{n}{nth} time in your last {len(self.recent)} calls: {tool} {key[1]}"
                f"{' (' + key[2] + ')' if key[2] else ''}. The same call fails the same way: "
                "change the arguments or the approach; record what works with `lesson`.")


def digest(timeline_path: Path | None, calls: int = DIGEST_CALLS) -> list[dict]:
    """The failures repeated at least DIGEST_MIN times in the last `calls` tool calls."""
    if timeline_path is None:
        return []
    try:
        lines = Path(timeline_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    keys: deque = deque(maxlen=calls)
    for line in lines:
        if '"tool_call"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("kind") != "tool_call":
            continue
        keys.append(failure_key(e.get("tool") or "", e.get("result")))
    counts = Counter(k for k in keys if k is not None)
    return [{"tool": k[0], "reason": k[1], "detail": k[2], "count": n}
            for k, n in counts.most_common(DIGEST_TOP) if n >= DIGEST_MIN]


def prompt_section(timeline_path: Path | None) -> str:
    rows = digest(timeline_path)
    if not rows:
        return ""
    out = []
    for r in rows:
        d = f": {r['detail']}" if r["detail"] else ""
        out.append(f"- {r['tool']} {r['reason']} x{r['count']}{d}")
    return ("\n\nRepeated failures in this game (its last 600 tool calls; each failed the same "
            "way every time, so don't make these calls this way again):\n" + "\n".join(out))


def report_lessons(report: str | None) -> list[str]:
    """The `Lesson:` lines of a report (at most MAX_REPORT_LESSONS)."""
    if not report:
        return []
    return [m.strip() for m in LESSON_RE.findall(report)][:MAX_REPORT_LESSONS]


# 4. A retrospective, every RETRO_EVERY planner calls: the companion's figures for those calls
#    and the question what would do it better (the planner answers with `lesson` and its plans).
RETRO_EVERY = 150


def _tool_calls(timeline_path: Path | None, last: int) -> list[dict]:
    if timeline_path is None:
        return []
    try:
        lines = Path(timeline_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: deque = deque(maxlen=last)
    for line in lines:
        if '"tool_call"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("kind") == "tool_call":
            out.append(e)
    return list(out)


WALK_TILES_PER_TICK = 0.15  # the character's running speed without exoskeletons (9 tiles/s)


def _number(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def character_minutes(calls: list[dict]) -> dict:
    """Where the character's game time went in these calls: `hand_craft_minutes`, the time its
    crafting queue was busy with what craft calls ordered (a craft that waited: its report.ticks;
    one that queued: until its eta_ticks, minus the part the queue was already busy with), and
    `walk_minutes`, walk_to's report.ticks plus the tiles other actions walked (report.walked:
    build_plan, mine_area, service, ...) at the speed walk_to measured (else 9 tiles/s)."""
    craft = 0.0
    queue_end: float | None = None
    walk_ticks = walk_dist = other_tiles = 0.0
    for e in calls:
        r = e.get("result") if isinstance(e.get("result"), dict) else {}
        rep = r.get("report") if isinstance(r.get("report"), dict) else {}
        tool, t0 = e.get("tool"), e.get("tick_before")
        if tool == "craft" and r.get("status") == "finished" and isinstance(t0, int):
            span = _number(rep.get("eta_ticks")) or _number(rep.get("ticks"))
            if span > 0:
                end = t0 + span
                craft += max(0.0, end - max(t0, queue_end if queue_end is not None else t0))
                queue_end = max(queue_end or 0.0, end)
        elif tool == "walk_to":
            walk_ticks += _number(rep.get("ticks"))
            walk_dist += _number(rep.get("distance_walked"))
        else:
            other_tiles += _number(rep.get("walked"))
    speed = walk_dist / walk_ticks if walk_ticks > 0 and walk_dist > 0 else WALK_TILES_PER_TICK
    return {"hand_craft_minutes": round(craft / 3600, 1),
            "walk_minutes": round((walk_ticks + other_tiles / speed) / 3600, 1)}


def retrospective(timeline_path: Path | None, last: int = RETRO_EVERY) -> dict | None:
    calls = _tool_calls(timeline_path, last)
    if not calls:
        return None
    tools = Counter(e.get("tool") for e in calls)
    keys = [failure_key(e.get("tool") or "", e.get("result")) for e in calls]
    fails = Counter(k for k in keys if k is not None)
    ticks = [t for e in calls for t in (e.get("tick_before"), e.get("tick_after"))
             if isinstance(t, int)]
    out = {"calls": len(calls),
           "failed": sum(fails.values()),
           "by_tool": dict(tools.most_common(6)),
           "top_failures": [f"{k[0]} {k[1]} x{n}{': ' + k[2] if k[2] else ''}"
                            for k, n in fails.most_common(3)],
           "ask": ("Look back over these calls: what took the most calls or game time (the "
                   "character's: hand_craft_minutes, walk_minutes), what "
                   "failed, and what would do it better next time (a tool, a batch, a script, "
                   "automating it)? Record each real finding with `lesson` (at most 2) and work "
                   "that way from now on.")}
    if len(ticks) >= 2:
        out["game_minutes"] = round((max(ticks) - min(ticks)) / 3600, 1)
    out.update(character_minutes(calls))  # where the character's time went
    return out
