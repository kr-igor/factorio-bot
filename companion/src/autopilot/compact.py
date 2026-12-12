"""Compact results by default, so the player's context does not grow with the factory.

`apply(name, result, detail, limit)` runs on the result of one of COMPACT_TOOLS after the tool
ran (and after the snapshot diff, so `since` keeps working on the full result):
- `slim`: drops empty values (None, "", [], {}) and rounds floats to 2 decimals;
- one function per tool (`_research`, `_scan`, `_area_status`, `_observe_self`) that shows the
  summary first and keeps the full lists behind `detail: true` (or `limit` for scan);
- `cap`: a hard size cap (CAP_DEFAULT bytes, CAP_DETAIL with `detail`): the longest lists and
  maps are cut from the end and `truncated` says which and how many there were.
Errors and blocked results are not touched. Nothing here changes what the game was asked.
"""
from __future__ import annotations

import json
from typing import Any

COMPACT_TOOLS = ("area_status", "scan", "research", "observe_self", "build_plan", "wait",
                 "walk_to", "do", "belt_line")
CAP_DEFAULT = 2048
CAP_DETAIL = 8192
SCAN_NEAREST = 3          # nearest entities listed per name (scan `limit`, default)
SCAN_NAMES = 14           # names listed in a scan's entity groups, most numerous first
AREA_GROUPS = 6           # problem groups listed by area_status
AREA_AT = 3               # places per problem group
QUEUE_LISTED = 5          # crafting_queue entries listed by observe_self
AVAILABLE_NAMES = 40
ROUND = 2
MAP_CUTTABLE = 12         # a map is cut only above this many entries
_MORE = "true: the full result (up to 8 KB; the default is a short summary under 2 KB)."
DETAIL_HELP = {
    "area_status": "true: every problem group with all its places, not the top few.",
    "scan": "true: every entity name with 5 nearest each, not the most numerous few.",
    "research": "true: every available technology with its cost or trigger, not just names.",
    "observe_self": "true: also the reach distances and the whole crafting queue.",
    "build_plan": _MORE, "wait": _MORE, "walk_to": _MORE, "do": _MORE, "belt_line": _MORE,
}
LIMIT_HELP = "Nearest entities listed per name (default 3; with detail 5), 1 to 200."


def _size(v: Any) -> int:
    return len(json.dumps(v, separators=(",", ":"), ensure_ascii=False, default=str))


def slim(v: Any) -> Any:
    """`v` without None, "", [] and {} values, floats rounded to ROUND places."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            x = slim(x)
            if x is None or x == "" or x == [] or x == {}:
                continue
            out[k] = x
        return out
    if isinstance(v, list):
        return [slim(x) for x in v]
    if isinstance(v, float):
        r = round(v, ROUND)
        return int(r) if r == int(r) and abs(r) < 1e15 else r
    return v


# ------------------------------------------------------------------ per-tool summaries

def _research(r: dict, detail: bool, limit: int | None) -> dict:
    """The current technology, its progress, the queue and the counts; `available` is the
    names only (with detail: each with its cost or trigger)."""
    avail = r.get("available")
    if isinstance(avail, list) and not detail:
        r["available"] = [a.get("name") if isinstance(a, dict) else a
                          for a in avail[:AVAILABLE_NAMES]]
    return r


def _scan(r: dict, detail: bool, limit: int | None) -> dict:
    """Entity groups {name: {count, type, nearest}}: the most numerous names first, `limit`
    nearest per name (default SCAN_NEAREST), at most SCAN_NAMES names (more with detail).
    Ore patches, trees and rocks stay as the game reports them."""
    ents = r.get("entities")
    if isinstance(ents, dict):
        per = limit if limit is not None else (5 if detail else SCAN_NEAREST)
        names = sorted(ents, key=lambda n: -(ents[n].get("count", 0) if isinstance(ents[n], dict)
                                              else 0))
        keep = names if detail else names[:SCAN_NAMES]
        out = {}
        for n in keep:
            g = ents[n]
            if isinstance(g, dict) and isinstance(g.get("nearest"), list):
                g = {**g, "nearest": g["nearest"][:per]}
            out[n] = g
        if len(keep) < len(names):
            r["names_not_listed"] = len(names) - len(keep)
        r["entities"] = out
    elif isinstance(ents, list) and limit is not None:
        if len(ents) > limit:
            r["entities_total"] = len(ents)
            r["entities"] = ents[:limit]
    return r


def _area_status(r: dict, detail: bool, limit: int | None) -> dict:
    """Totals per machine type and state stay whole; problem groups are the top few with a few
    places each (all of them with detail)."""
    problems = r.get("problems")
    if isinstance(problems, list) and not detail:
        total_groups = len(problems)
        r["problems"] = [{**g, "at": g["at"][:AREA_AT]} if isinstance(g, dict) and
                         isinstance(g.get("at"), list) else g for g in problems[:AREA_GROUPS]]
        if total_groups > AREA_GROUPS:
            r["problem_groups_total"] = total_groups
        r.pop("problems_listed", None)
    return r


def _observe_self(r: dict, detail: bool, limit: int | None) -> dict:
    """The reach distances are in the prompt (shown with detail); the crafting queue is cut to
    its first entries with the total."""
    if not detail:
        r.pop("reach", None)
        q = r.get("crafting_queue")
        if isinstance(q, list) and len(q) > QUEUE_LISTED:
            r["crafting_queue_total"] = len(q)
            r["crafting_queue"] = q[:QUEUE_LISTED]
    return r


_SUMMARIES = {"research": _research, "scan": _scan, "area_status": _area_status,
              "observe_self": _observe_self}


# ------------------------------------------------------------------ the size cap

def _containers(v: Any, path: str = "", depth: int = 0):
    """(path, container) for every list and map inside a result, a few levels deep."""
    if depth > 4:
        return
    items = v.items() if isinstance(v, dict) else enumerate(v) if isinstance(v, list) else ()
    for k, x in items:
        p = f"{path}.{k}" if path else str(k)
        if isinstance(x, (list, dict)) and x:
            yield p, x
            yield from _containers(x, p, depth + 1)


def cap(result: dict, limit: int) -> dict:
    """Shorten the biggest lists and maps from the end until the JSON fits `limit`; `truncated`
    says each one's path and how many entries it had."""
    cut: dict[str, int] = {}
    while _size(result) > limit:
        found = [(_size(x), p, x) for p, x in _containers(result)
                 if isinstance(x, list) and len(x) > 1]
        if not found:  # then maps with many entries (counts by name), never a result's structure
            found = [(_size(x), p, x) for p, x in _containers(result)
                     if isinstance(x, dict) and len(x) > MAP_CUTTABLE]
        if not found:
            break
        _, path, biggest = max(found, key=lambda f: f[0])
        n = len(biggest)
        cut.setdefault(path, n)
        keep = max(1, n * 3 // 4)
        if isinstance(biggest, list):
            del biggest[keep:]
        else:
            for k in list(biggest)[keep:]:
                del biggest[k]
        result["truncated"] = dict(cut)
    return result


def apply(name: str, result: dict, detail: bool = False, limit: int | None = None) -> dict:
    """The compact form of one tool's result (see the module docstring)."""
    if name not in COMPACT_TOOLS or result.get("status") in ("error", "cap_reached"):
        return result
    fn = _SUMMARIES.get(name)
    if fn is not None:
        result = fn(result, detail, limit)
    result = slim(result)
    return cap(result, CAP_DETAIL if detail else CAP_DEFAULT)
