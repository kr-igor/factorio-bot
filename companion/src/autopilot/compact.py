"""Compact results by default, so the player's context does not grow with the factory.

`apply(name, result, detail, limit)` runs on the result of one of COMPACT_TOOLS after the tool
ran (and after the snapshot diff, so `since` keeps working on the full result):
- `slim`: drops empty values (None, "", [], {}) and rounds floats to 2 decimals;
- one function per tool (`_research`, `_scan`, `_area_status`, `_observe_self`, `_belt_line`)
  that shows the summary first and keeps the full lists behind `detail: true` (or `limit` for
  scan): positions of the entities a summary names stay, as [unit_number, x, y];
- `cap`: a hard size cap (CAP_DEFAULT bytes, CAP_DETAIL with `detail`): the longest lists and
  maps are cut from the end and `truncated` says which and how many there were.
Errors and blocked results are not touched. Nothing here changes what the game was asked.

`events(events, seen)` shortens the game_events every result carries (they are the biggest
share of all results): the machines_underused / machines_down groups lose their fixed hint
text, and a group reported unchanged in the previous event of its kind comes `again` without
its places.
"""
from __future__ import annotations

import json
from typing import Any

COMPACT_TOOLS = ("area_status", "scan", "research", "observe_self", "build_plan", "wait",
                 "walk_to", "do", "belt_line", "bottlenecks", "calc_rates")
CAP_TOOL = {"bottlenecks": 3072, "calc_rates": 3072}  # default caps other than CAP_DEFAULT
TOP_ENTRIES = 6           # bottlenecks entries; calc_rates recipes and items (default)
CAP_DEFAULT = 2048
CAP_DETAIL = 8192
SCAN_NEAREST = 1          # nearest entities listed per name (scan `limit`, default)
SCAN_NAMES = 14           # names listed in a scan's entity groups, most numerous first
AREA_GROUPS = 6           # problem groups listed by area_status
AREA_AT = 3               # places per problem group
AREA_RUNS = 3             # belt runs listed by area_status: backed up or empty only
SCAN_TYPES_AT = 10        # places per name of a scan with `types` (default)
BELT_UNITS = 6            # inserters listed per group by belt_line
QUEUE_LISTED = 5          # crafting_queue entries listed by observe_self
AVAILABLE_NAMES = 40
ROUND = 2
MAP_CUTTABLE = 12         # a map is cut only above this many entries
_MORE = "true: the full result (up to 8 KB; the default is a short summary under 2 KB)."
DETAIL_HELP = {
    "area_status": "true: every problem group with all its places, not the top few, and the "
                   "moving belt runs too.",
    "scan": "true: every name, rows {unit_number, position, distance} (with types: every "
            "entity).",
    "research": "true: every available technology with its cost or trigger, not just names.",
    "observe_self": "true: also the reach distances and the whole crafting queue.",
    "build_plan": _MORE, "wait": _MORE, "walk_to": _MORE, "do": _MORE,
    "belt_line": "true: one row per inserter in entries / exits (default: grouped by machine "
                 "and recipe) and up to 8 KB.",
    "bottlenecks": "true: all entries, not 6.",
    "calc_rates": "true: all recipes, items, notes.",
}
LIMIT_HELP = "Entities per name, nearest first, 1 to 200 (default 1; types 10; detail 5)."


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


def _at(e: dict) -> list:
    """[unit_number, x, y] of a {unit_number, position} row."""
    pos = e.get("position") if isinstance(e.get("position"), dict) else {}
    return [e.get("unit_number"), pos.get("x"), pos.get("y")]


def _scan(r: dict, detail: bool, limit: int | None) -> dict:
    """Entity groups {name: {count, at: [[unit_number, x, y], ...] nearest first}}: the
    most numerous names first, `limit` per name (default SCAN_NEAREST), at most SCAN_NAMES names
    (with detail: every name, `nearest` rows {unit_number, position, distance}). A scan with
    `types` (a list of rows) is grouped the same way, SCAN_TYPES_AT per name; with detail it
    stays one row per entity. Ore patches, trees and rocks stay as the game reports them."""
    ents = r.get("entities")
    if isinstance(ents, list) and not detail:
        per = limit if limit is not None else SCAN_TYPES_AT
        groups: dict[str, dict] = {}
        for e in ents:
            if not isinstance(e, dict):
                continue
            g = groups.setdefault(e.get("name", "?"), {"count": 0, "type": e.get("type"),
                                                       "at": []})
            g["count"] += 1
            if len(g["at"]) < per:
                g["at"].append(_at(e))
        r["entities"] = groups
        return r
    if isinstance(ents, dict):
        per = limit if limit is not None else (5 if detail else SCAN_NEAREST)
        names = sorted(ents, key=lambda n: -(ents[n].get("count", 0) if isinstance(ents[n], dict)
                                              else 0))
        keep = names if detail else names[:SCAN_NAMES]
        out = {}
        for n in keep:
            g = ents[n]
            if isinstance(g, dict) and isinstance(g.get("nearest"), list):
                rows = g["nearest"][:per]
                g = {k: v for k, v in g.items() if k != "nearest"}
                if detail:
                    g["nearest"] = rows
                else:  # the type is in entity_counts' keys; types / detail give it per name
                    g.pop("type", None)
                    g["at"] = [_at(e) for e in rows if isinstance(e, dict)]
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
    places each (all of them with detail); belt runs: the backed-up and empty ones, at most
    AREA_RUNS (with detail the moving ones too)."""
    problems = r.get("problems")
    if isinstance(problems, list) and not detail:
        total_groups = len(problems)
        r["problems"] = [{**g, "at": g["at"][:AREA_AT]} if isinstance(g, dict) and
                         isinstance(g.get("at"), list) else g for g in problems[:AREA_GROUPS]]
        if total_groups > AREA_GROUPS:
            r["problem_groups_total"] = total_groups
        r.pop("problems_listed", None)
    runs = r.get("runs")
    if isinstance(runs, list) and not detail:  # moving runs are counted in `belts`
        stuck = [x for x in runs if isinstance(x, dict) and x.get("state") != "moving"]
        r["runs"] = stuck[:AREA_RUNS]
        r.pop("runs_listed", None)
    return r


def _belt_side(rows: list, key: str) -> list:
    """entries / exits: the inserters grouped by the machine they serve and its recipe (and
    the item and lane they drop), {kind: inserters, count, machine, recipe, item?, lane?, at:
    [[unit_number, x, y], ...] (at most BELT_UNITS)}; side-loads, splitters and ends stay."""
    out: list = []
    groups: dict[tuple, dict] = {}
    for e in rows:
        if not (isinstance(e, dict) and e.get("kind") == "inserter"):
            out.append(e)
            continue
        m = e.get(key) if isinstance(e.get(key), dict) else {}
        k = (m.get("name"), m.get("recipe"), e.get("item"), e.get("lane"))
        g = groups.get(k)
        if g is None:
            g = groups[k] = {"kind": "inserters", "count": 0, "machine": m.get("name"),
                             "recipe": m.get("recipe"), "item": e.get("item"),
                             "lane": e.get("lane"), "at": []}
            out.append(g)
        g["count"] += 1
        if len(g["at"]) < BELT_UNITS:
            at = e.get("at") if isinstance(e.get("at"), dict) else {}
            g["at"].append([e.get("unit_number"), at.get("x"), at.get("y")])
    return out


def _belt_line(r: dict, detail: bool, limit: int | None) -> dict:
    """The inserters along the line grouped (see _belt_side); with detail one row each."""
    if not detail:
        for side, key in (("entries", "from"), ("exits", "to")):
            if isinstance(r.get(side), list):
                r[side] = _belt_side(r[side], key)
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


def _bottlenecks(r: dict, detail: bool, limit: int | None) -> dict:
    """The TOP_ENTRIES largest gaps (the mod lists them largest first); entries_total counts
    all."""
    ents = r.get("entries")
    if isinstance(ents, list) and not detail and len(ents) > TOP_ENTRIES:
        r.setdefault("entries_total", len(ents))
        r["entries"] = ents[:TOP_ENTRIES]
    return r


def _calc_rates(r: dict, detail: bool, limit: int | None) -> dict:
    """Totals stay (targets, raw, drills, power, fuel, what to choose or unlock); recipes: the
    TOP_ENTRIES with the most machines, without the inserter figures; items: the TOP_ENTRIES
    biggest flows; the fixed notes, pollution and inserter speeds only with detail."""
    if detail:
        return r
    for k in ("notes", "pollution_per_min", "inserter"):
        r.pop(k, None)
    recipes = r.get("recipes")
    if isinstance(recipes, list):
        keep = sorted((g for g in recipes if isinstance(g, dict)),
                      key=lambda g: -(g.get("machines") or 0))[:TOP_ENTRIES]
        if len(recipes) > len(keep):
            r["recipes_cut"] = (r.get("recipes_cut") or 0) + len(recipes) - len(keep)
        r["recipes"] = [{k: v for k, v in g.items() if k != "inserters"} for g in keep]
    items = r.get("items")
    if isinstance(items, dict):
        keep_i = sorted(items, key=lambda k: -((items[k] or {}).get("per_s") or 0)
                        if isinstance(items[k], dict) else 0)[:TOP_ENTRIES]
        if len(items) > len(keep_i):
            r["items_cut"] = (r.get("items_cut") or 0) + len(items) - len(keep_i)
        r["items"] = {k: {x: y for x, y in items[k].items() if x != "lanes"}
                      if isinstance(items[k], dict) else items[k] for k in keep_i}
    return r


_SUMMARIES = {"research": _research, "scan": _scan, "area_status": _area_status,
              "observe_self": _observe_self, "belt_line": _belt_line,
              "bottlenecks": _bottlenecks, "calc_rates": _calc_rates}


# ------------------------------------------------------------------ game events

GROUPED_EVENTS = ("machines_underused", "machines_down")
_GROUP_SAME = ("name", "reason", "idle_state", "recipe", "resource", "count", "surface")


def events(ev: dict, seen: dict) -> dict:
    """game_events, shorter: machines_underused / machines_down lose sweep_s, window_minutes
    and each group's hint (the prompt explains the idle states); a group with the same name,
    state, recipe and count as in the previous event of its kind (`seen`, the caller's memory)
    keeps its figures but not its places (`again: true`). Remembered per kind and surface: each
    surface raises its own events, and alternating surfaces must not reset each other."""
    for e in ev.get("events") or []:
        if not isinstance(e, dict) or e.get("event") not in GROUPED_EVENTS:
            continue
        e.pop("sweep_s", None)
        e.pop("window_minutes", None)
        kind = (e["event"], e.get("surface"))
        before = seen.get(kind, set())
        now = set()
        groups = e.get("groups")
        for i, g in enumerate(groups if isinstance(groups, list) else []):
            if not isinstance(g, dict):
                continue
            g.pop("hint", None)
            key = json.dumps([g.get(k) for k in _GROUP_SAME])
            now.add(key)
            if key in before:
                groups[i] = {**{k: v for k, v in g.items()
                                if k not in ("places", "example")},
                             "again": True}
        seen[kind] = now
    _merge_short(ev)
    return slim(ev)


def _merge_short(ev: dict) -> None:
    """Several supply_short events of one surface become one, at the first one's place, its
    `items` one row each: {item, machines, at, produced_per_s, demand_per_s}."""
    evs = ev.get("events")
    if not isinstance(evs, list):
        return
    merged: dict = {}
    out = []
    for e in evs:
        if not (isinstance(e, dict) and e.get("event") == "supply_short"):
            out.append(e)
            continue
        m = merged.get(e.get("surface"))
        row = {k: v for k, v in e.items() if k not in ("event", "surface")}
        if m is None:
            merged[e.get("surface")] = m = {"event": "supply_short", "items": [row]}
            if e.get("surface") is not None:
                m["surface"] = e["surface"]
            out.append(m)
        else:
            m["items"].append(row)
    for i, e in enumerate(out):  # one alone keeps its own shape
        if isinstance(e, dict) and e.get("event") == "supply_short" and len(e["items"]) == 1:
            out[i] = {"event": "supply_short", **e["items"][0],
                      **({"surface": e["surface"]} if "surface" in e else {})}
    ev["events"] = out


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


STOCK_ROW = ("unit_number", "name", "x", "y", "count", "inventory", "distance")


def stock(result: dict) -> dict:
    """stock's rows as lists in STOCK_ROW order (the keys once, not on every row)."""
    items = result.get("items")
    if not isinstance(items, dict):
        return result
    for it in items.values():
        rows = it.get("nearest") if isinstance(it, dict) else None
        if isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
            it["nearest"] = [[r.get(k) for k in STOCK_ROW] for r in rows]
    return result


def apply(name: str, result: dict, detail: bool = False, limit: int | None = None) -> dict:
    """The compact form of one tool's result (see the module docstring)."""
    if name not in COMPACT_TOOLS or result.get("status") in ("error", "cap_reached"):
        return result
    fn = _SUMMARIES.get(name)
    if fn is not None:
        result = fn(result, detail, limit)
    if name not in CAP_TOOL:  # (these keep their empty lists: callers rely on the keys)
        result = slim(result)
    return cap(result, CAP_DETAIL if detail else CAP_TOOL.get(name, CAP_DEFAULT))
