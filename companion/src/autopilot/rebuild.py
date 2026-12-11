"""What attackers destroyed, kept for the run so it can be put back (rebuild_list, rebuild_plan).

The mod's `destroyed` game event (read before the entity is gone) carries name, position,
direction, recipe and an underground belt's end. The log keeps one record per position, the most
recent; nothing here touches the game: whether a record is still missing is read from the world
by the tools (ap_tiles) and the plan is placed by build_plan like any plan."""
from __future__ import annotations

from typing import Any

MAX_RECORDS = 3000
CELL = 32                 # tiles: records closer than this are one place
SAME_SPOT = 0.5           # tiles: an entity of the same name this close is the rebuilt building
BLOCKING = 1.0            # tiles: another entity this close to the position is in the way


class RebuildLog:
    def __init__(self) -> None:
        self.records: dict[tuple[float, float], dict[str, Any]] = {}

    def add(self, events: list) -> None:
        for e in events:
            if not isinstance(e, dict) or e.get("event") != "destroyed":
                continue
            pos = e.get("position") or {}
            name = e.get("name")
            try:
                x, y = float(pos["x"]), float(pos["y"])
            except (KeyError, TypeError, ValueError):
                continue
            if not isinstance(name, str):
                continue
            rec: dict[str, Any] = {"name": name, "x": pos["x"], "y": pos["y"],
                                   "tick": e.get("tick") or 0}
            for src, dst in (("direction", "direction"), ("recipe", "recipe"),
                             ("belt_type", "type")):
                if e.get(src):
                    rec[dst] = e[src]
            self.records.pop((x, y), None)  # one record per position: the latest, kept last
            self.records[(x, y)] = rec
        while len(self.records) > MAX_RECORDS:
            self.records.pop(next(iter(self.records)))

    def in_area(self, area: dict | None) -> list[dict]:
        out = list(self.records.values())
        if area is not None:
            out = [r for r in out if area["x1"] <= r["x"] < area["x2"]
                   and area["y1"] <= r["y"] < area["y2"]]
        return out

    def forget(self, recs: list[dict]) -> None:
        for r in recs:
            self.records.pop((float(r["x"]), float(r["y"])), None)


def classify(recs: list[dict], world_entities: list[dict]
             ) -> tuple[list[dict], list[dict], list[dict]]:
    """(missing, blocked, rebuilt) among `recs` given the world's entities (ap_tiles format):
    rebuilt = the same name stands at the spot; blocked = something else stands there (its name
    in blocked_by); missing = the spot is free."""
    by_cell: dict[tuple[int, int], list[dict]] = {}
    for w in world_entities:
        try:
            by_cell.setdefault((int(w["x"] // 4), int(w["y"] // 4)), []).append(w)
        except (KeyError, TypeError, ValueError):
            continue
    missing, blocked, rebuilt = [], [], []
    for r in recs:
        cx, cy = int(r["x"] // 4), int(r["y"] // 4)
        near = [w for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for w in by_cell.get((cx + dx, cy + dy), ())]
        if any(w.get("name") == r["name"] and abs(w["x"] - r["x"]) <= SAME_SPOT
               and abs(w["y"] - r["y"]) <= SAME_SPOT for w in near):
            rebuilt.append(r)
            continue
        other = next((w for w in near if abs(w["x"] - r["x"]) < BLOCKING
                      and abs(w["y"] - r["y"]) < BLOCKING), None)
        if other is not None:
            blocked.append({**r, "blocked_by": other.get("name")})
        else:
            missing.append(r)
    return missing, blocked, rebuilt


def places(recs: list[dict]) -> list[dict]:
    """Records grouped by place (a CELL-tile cell), the most recent loss first."""
    cells: dict[tuple[int, int], list[dict]] = {}
    for r in recs:
        cells.setdefault((int(r["x"] // CELL), int(r["y"] // CELL)), []).append(r)
    out = []
    for rs in cells.values():
        xs = [r["x"] for r in rs]
        ys = [r["y"] for r in rs]
        buildings: dict[str, int] = {}
        recipes: dict[str, int] = {}
        for r in rs:
            buildings[r["name"]] = buildings.get(r["name"], 0) + 1
            if r.get("recipe"):
                recipes[r["recipe"]] = recipes.get(r["recipe"], 0) + 1
        p: dict[str, Any] = {"at": {"x": round(sum(xs) / len(xs), 1),
                                    "y": round(sum(ys) / len(ys), 1)},
                             "count": len(rs), "buildings": dict(sorted(buildings.items())),
                             "last_tick": max(r["tick"] for r in rs)}
        if recipes:
            p["recipes"] = dict(sorted(recipes.items()))
        blocked = sum(1 for r in rs if r.get("blocked_by"))
        if blocked:
            p["blocked"] = blocked
        out.append(p)
    out.sort(key=lambda p: -p["last_tick"])
    return out
