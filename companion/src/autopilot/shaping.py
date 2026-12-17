"""Shorter tool results: what Claude receives, not what the game reports.

The game is read in full on every call; only the reply to Claude shrinks. Two mechanisms:

- `brief_*`: counts and failures instead of one line per item (area_status, build_plan, scan,
  walk_to / craft / pickup).
- `SnapshotStore`: area_status, scan, map, production, power and entity results carry a short
  `snapshot` id; a call with `since: <id>` and the same other arguments gets only what changed
  since that result (added / removed / changed entries and an `unchanged` count), or a one-line
  result when nothing did. A missing, stale or mismatched id returns the full result with
  `full: true`.
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from typing import Any

SNAPSHOT_TOOLS = ("area_status", "scan", "map", "production", "power", "entity")
# Keys that change on every read without the world changing.
VOLATILE = ("tick", "snapshot", "game_events", "since", "full")
MAX_SNAPSHOT_KEYS = 24  # (tool, arguments) pairs kept per run
MAX_SNAPSHOT_BYTES = 60000  # one stored result; a bigger one is not stored (always full)

AREA_PROBLEMS_LISTED = 12
AREA_RUNS_LISTED = 5
SCAN_NEAREST_PER_NAME = 5
BUILD_FAILED_LISTED = 10
BUILT_LISTED = 40
LINEAR = re.compile(r"belt|pipe|pole|splitter|wall|gate|rail|wire")
# (yielded / continued: the steps of a command continued past its cap; goal_off_belt: a walk's
# goal moved off a belt; goal_adjusted: the same in report.goal_adjusted; nothing to act on once
# the command has ended)
TRIVIAL_EVENTS = ("started", "finished", "path_found", "plan_walk", "yielded", "continued",
                  "goal_off_belt", "goal_adjusted", "via_car", "boarded", "left_vehicle", "train_sent")


def _dumps(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"), sort_keys=True)


# ------------------------------------------------------------------ brief results

def brief_area_status(r: dict) -> dict:
    """area_status: counts per state stay whole; problem machines of one kind and state are
    grouped {name, status, recipe, lacks, full, at: [[unit_number, x, y], ...]}; the problems and
    belt runs are capped (the totals say how many there were); the area asked for is not
    echoed."""
    r.pop("area", None)
    problems = r.get("problems")
    if isinstance(problems, list):
        short = shortages(problems)
        if short:
            r["short"] = short
        total = r.get("problems_total", len(problems))
        groups: dict[str, dict] = {}
        for p in problems[:AREA_PROBLEMS_LISTED]:
            if not isinstance(p, dict):
                continue
            shared = {k: v for k, v in p.items() if k not in ("unit_number", "position", "full")}
            if isinstance(p.get("full"), dict):
                shared["full"] = sorted(p["full"])
            g = groups.setdefault(_dumps(shared), {**{k: v for k, v in p.items()
                                                      if k not in ("unit_number", "position")},
                                                   "at": []})
            pos = p.get("position") or {}
            g["at"].append([p.get("unit_number"), pos.get("x"), pos.get("y")])
        r["problems"] = list(groups.values())
        r["problems_total"] = total
        r["problems_listed"] = min(len(problems), AREA_PROBLEMS_LISTED)
    runs = r.get("runs")
    if isinstance(runs, list) and len(runs) > AREA_RUNS_LISTED:
        del runs[AREA_RUNS_LISTED:]
        r["runs_listed"] = AREA_RUNS_LISTED
    if r.get("truncated") is False:
        r.pop("truncated")
    return r


STARVED = ("item_ingredient_shortage", "no_ingredients", "fluid_ingredient_shortage")


def shortages(problems: list) -> dict:
    """From all problem machines (before the list is capped): for each item that starved machines
    lack, how many lack it, most first, and `from_outside`, the lacked items that no machine in the
    area makes (so they must come in: plates, ore, fluids)."""
    count: dict[str, int] = {}
    made = {p.get("recipe") for p in problems if isinstance(p, dict)}
    for p in problems:
        if not isinstance(p, dict) or p.get("status") not in STARVED:
            continue
        for item in (p.get("lacks") or {}):
            count[item] = count.get(item, 0) + 1
    if not count:
        return {}
    ranked = dict(sorted(count.items(), key=lambda kv: (-kv[1], kv[0])))
    outside = [i for i in ranked if i not in made]
    return {"machines_lacking": ranked, **({"from_outside": outside} if outside else {})}


def brief_build_report(report: dict) -> dict:
    """build_plan (entities / lines given inline): counts and failures only. `built` lists
    only machines (belts, pipes and poles are counted by name) and `remaining` becomes counts, `failed` keeps its first entries; the
    build order, walks and per-line segments go."""
    built = report.get("built")
    if isinstance(built, list):
        report["built_count"] = len(built)
        by_name: dict[str, int] = {}
        for e in built:
            if isinstance(e, dict):
                by_name[e.get("name", "?")] = by_name.get(e.get("name", "?"), 0) + 1
        report["built_by_name"] = by_name
        # machines are listed (their unit_numbers are needed to fuel and fill them); belts, pipes,
        # poles and the like are only counted
        report["built"] = [e for e in built if not (isinstance(e, dict) and
                                                    LINEAR.search(str(e.get("name", ""))))
                           ][:BUILT_LISTED]
    remaining = report.pop("remaining", None)
    if isinstance(remaining, list):
        report["remaining_count"] = len(remaining)
        by_name: dict[str, int] = {}
        for e in remaining:
            if isinstance(e, dict) and e.get("name"):
                by_name[e["name"]] = by_name.get(e["name"], 0) + 1
        if by_name:
            report["remaining_by_name"] = by_name
    for key in ("order", "walks", "lines", "path"):  # path: counts of paths found / fallen back
        report.pop(key, None)
    failed = report.get("failed")
    if isinstance(failed, list) and len(failed) > BUILD_FAILED_LISTED:
        report["failed_total"] = len(failed)
        del failed[BUILD_FAILED_LISTED:]
    return report


LINE_KEEP_ENDS = 8


def brief_place_line(report: dict) -> dict:
    """place_line (finished, long lines): summarize placed counts and keep endpoints and corners
    instead of repeating every middle tile."""
    placed = report.get("placed")
    if not isinstance(placed, list) or len(placed) <= LINE_KEEP_ENDS:
        return report
    report["placed_count"] = len(placed)
    by_name: dict[str, int] = {}
    kept: list[dict] = []
    last_i = len(placed) - 1
    prev_dir = None
    for i, e in enumerate(placed):
        if not isinstance(e, dict):
            continue
        name = e.get("name", "?")
        by_name[name] = by_name.get(name, 0) + 1
        d = e.get("direction")
        if i == 0 or i == last_i or d != prev_dir:
            kept.append(e)
        prev_dir = d
    report["placed_by_name"] = by_name
    report["placed"] = kept[:BUILT_LISTED]
    report.pop("path", None)
    return report


def brief_can_place(r: dict) -> dict:
    """can_place: refusals grouped by reason and what is in the way {reason, with?, at: [[x, y]
    or [x, y, bx, by] when the blocker stands elsewhere (bx, by: its position)]}."""
    refused = r.get("refused")
    if not isinstance(refused, list):
        return r
    groups: dict[tuple, dict] = {}
    for f in refused:
        if not isinstance(f, dict):
            continue
        g = groups.setdefault((f.get("reason"), f.get("with")),
                              {"reason": f.get("reason"), **({"with": f["with"]}
                                                             if f.get("with") else {}),
                               "at": []})
        xy = [f.get("x"), f.get("y")]
        b = f.get("at") if isinstance(f.get("at"), dict) else None
        if b is not None and [b.get("x"), b.get("y")] != xy:
            xy += [b.get("x"), b.get("y")]
        g["at"].append(xy)
    r["refused"] = list(groups.values())
    return r


def group_scan(r: dict) -> dict:
    """scan without `types`: entities grouped by name {count, type, nearest (a few, with
    unit_number, position, distance)}; entity_counts stays. A scan with `types` keeps the full
    per-entity list."""
    ents = r.get("entities")
    if not isinstance(ents, list) or not ents:
        return r
    groups: dict[str, dict] = {}
    for e in ents:
        if not isinstance(e, dict):
            continue
        g = groups.setdefault(e.get("name", "?"), {"count": 0, "type": e.get("type"),
                                                   "nearest": []})
        g["count"] += 1
        if len(g["nearest"]) < SCAN_NEAREST_PER_NAME:
            g["nearest"].append({k: e[k] for k in ("unit_number", "position", "distance")
                                 if k in e})
    r["entities"] = groups
    return r


def drop_trivial_events(result: dict, any_status: bool = False) -> dict:
    """walk_to / craft / pickup / build_plan: the TRIVIAL_EVENTS say nothing the status does not; other events (a craft finishing meanwhile) stay.
    Only on a finished result, unless `any_status` (mine_area: one path_found per tree)."""
    events = result.get("events")
    if isinstance(events, list) and (any_status or result.get("status") == "finished"):
        kept = [e for e in events
                if not (isinstance(e, dict) and e.get("event") in TRIVIAL_EVENTS)]
        if kept:
            result["events"] = kept
        else:
            result.pop("events")
    return result


def brief_craft(args: dict, result: dict) -> dict:
    """craft: the recipe and count asked for are not echoed back."""
    rep = result.get("report")
    if isinstance(rep, dict):
        if rep.get("recipe") == args.get("recipe"):
            rep.pop("recipe", None)
        if rep.get("count") == args.get("count"):
            rep.pop("count", None)
        if rep.get("wait") is False:
            rep.pop("wait", None)
        queued = rep.get("queued")
        if isinstance(queued, list) and len(queued) == 1 and isinstance(queued[0], dict) \
                and queued[0].get("recipe") == args.get("recipe") \
                and queued[0].get("prerequisite") is False:
            rep.pop("queued")
    return drop_trivial_events(result)


# ------------------------------------------------------------------ snapshots

def _identity(item: Any) -> str | None:
    if isinstance(item, dict):
        if "unit_number" in item:
            return f"unit {item['unit_number']}"
        if "from" in item and "to" in item:
            return f"from {_dumps(item['from'])} to {_dumps(item['to'])}"
        if "name" in item and "position" in item:
            return f"{item['name']} {_dumps(item['position'])}"
    return None


def diff(a: Any, b: Any) -> Any | None:
    """What changed from `a` to `b`; None when equal."""
    if a == b:
        return None
    if isinstance(a, dict) and isinstance(b, dict):
        out: dict[str, Any] = {}
        added = {k: b[k] for k in b if k not in a and k not in VOLATILE}
        removed = [k for k in a if k not in b and k not in VOLATILE]
        changed = {}
        same = 0
        for k in b:
            if k in a and k not in VOLATILE:
                d = diff(a[k], b[k])
                if d is None:
                    same += 1
                else:
                    changed[k] = d
        if added:
            out["added"] = added
        if removed:
            out["removed"] = removed
        if changed:
            out["changed"] = changed
        if not out:
            return None
        if same:
            out["unchanged"] = same
        return out
    if isinstance(a, list) and isinstance(b, list):
        ids_a = [_identity(x) for x in a]
        ids_b = [_identity(x) for x in b]
        if all(i is not None for i in ids_a + ids_b) and len(set(ids_a)) == len(ids_a) \
                and len(set(ids_b)) == len(ids_b):
            ma, mb = dict(zip(ids_a, a)), dict(zip(ids_b, b))
            added = [mb[i] for i in ids_b if i not in ma]
            removed = [i for i in ids_a if i not in mb]
            changed = []
            for i in ids_b:
                if i in ma:
                    d = diff(ma[i], mb[i])
                    if d is not None:
                        changed.append({"id": i, **({"changes": d} if isinstance(d, dict)
                                                    else {"now": mb[i]})})
        else:
            sa, sb = [_dumps(x) for x in a], [_dumps(x) for x in b]
            added = [x for x, s in zip(b, sb) if s not in sa]
            removed = [x for x, s in zip(a, sa) if s not in sb]
            changed = []
        out = {}
        if added:
            out["added"] = added
        if removed:
            out["removed"] = removed
        if changed:
            out["changed"] = changed
        if not out:
            return {"reordered": True}
        out["unchanged"] = len(b) - len(added) - len(changed)
        return out
    return {"was": a, "now": b}


class SnapshotStore:
    """The previous full result per (tool, other arguments), in memory, bounded."""

    def __init__(self) -> None:
        self._last: OrderedDict[str, tuple[str, dict]] = OrderedDict()
        self._n = 0

    @staticmethod
    def key(tool: str, args: dict) -> str:
        return tool + _dumps({k: v for k, v in args.items() if k not in ("since", "why")})

    def apply(self, tool: str, args: dict, result: dict) -> dict:
        """Number `result` and, when args["since"] names the stored previous result of the same
        call, replace it by the changes."""
        if result.get("status") != "ok":
            return result
        since = args.get("since")
        key = self.key(tool, args)
        prev = self._last.get(key)
        self._n += 1
        sid = f"s{self._n}"
        full = dict(result)
        stored = len(_dumps(full)) <= MAX_SNAPSHOT_BYTES
        if stored:
            self._last[key] = (sid, full)
            self._last.move_to_end(key)
            while len(self._last) > MAX_SNAPSHOT_KEYS:
                self._last.popitem(last=False)
        else:
            self._last.pop(key, None)
        if since is None:
            return {**result, "snapshot": sid}
        if prev is None or prev[0] != since:
            return {**result, "snapshot": sid, "full": True}
        d = diff(prev[1], full)
        out: dict[str, Any] = {"status": "ok", "snapshot": sid, "since": since}
        if "tick" in result:
            out["tick"] = result["tick"]
        if d is None:
            out["unchanged"] = True
        else:
            out["changes"] = d
        if len(_dumps(out)) >= len(_dumps(full)):  # no gain: the full result
            return {**result, "snapshot": sid, "full": True}
        return out
