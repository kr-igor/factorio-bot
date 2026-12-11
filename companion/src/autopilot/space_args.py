"""Argument checks for the space tools (rocket_silo, platform_create, platform_schedule,
platform_requests, landing_pad_requests, platform_build): pure functions from the tool's raw
arguments to the mod's arguments; a bad one raises ValueError with what to fix. The mod checks the
rest (unknown items, locked planets, reach)."""
from __future__ import annotations

import math
import re
from typing import Any

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAX_REQUESTS = 40
MAX_REQUEST_COUNT = 1_000_000_000
MAX_RECORDS = 40
MAX_WAITS = 10
MAX_ENTITIES = 200
MAX_TILES = 600
PLAIN_WAITS = ("full", "empty", "not_empty", "passenger_present", "passenger_not_present",
               "all_requests_satisfied", "any_request_not_satisfied", "any_request_zero")
COMPARATORS = ("<", ">", "=", ">=", "<=", "!=")
DIRECTIONS = ("north", "east", "south", "west")


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _name(v: Any, where: str) -> str:
    if not isinstance(v, str) or not NAME_RE.match(v):
        raise ValueError(f"{where} must be a name like \"iron-plate\" (lowercase, dashes), got {v!r}")
    return v


def platform_ref(v: Any) -> str | int:
    if _int(v) and v > 0:
        return v
    if isinstance(v, str) and 1 <= len(v) <= 200:
        return v
    raise ValueError(f"platform must be a platform's name or index (from platforms), got {v!r}")


def requests(v: Any, key: str = "requests") -> list[dict]:
    if not isinstance(v, list) or len(v) > MAX_REQUESTS:
        raise ValueError(f"{key} must be a list of 0 to {MAX_REQUESTS} {{item, count}} ([] clears)")
    out = []
    for r in v:
        if not isinstance(r, dict) or set(r) - {"item", "count"}:
            raise ValueError(f"each request is {{item, count}}, got {r!r}"[:300])
        count = r.get("count")
        if not _int(count) or not 1 <= count <= MAX_REQUEST_COUNT:
            raise ValueError(f"a request's count must be an integer from 1, got {count!r}")
        out.append({"item": _name(r.get("item"), "a request's item"), "count": count})
    return out


def wait_condition(where: str, w: Any) -> dict[str, Any]:
    if not isinstance(w, dict):
        raise ValueError(f"{where} must be {{type, ...}}, got {w!r}")
    kind = w.get("type")
    allowed = {"type", "compare"}
    out: dict[str, Any] = {"type": kind}
    if kind in PLAIN_WAITS:
        pass
    elif kind in ("time", "inactivity"):
        allowed.add("seconds")
        sec = w.get("seconds")
        if not _num(sec) or not 0 <= sec <= 86400:
            raise ValueError(f"{where}: {kind} needs seconds (0 to 86400), got {sec!r}")
        out["seconds"] = sec
    elif kind == "damage_taken":
        allowed.add("damage")
        dmg = w.get("damage")
        if not _int(dmg) or dmg < 1:
            raise ValueError(f"{where}: damage_taken needs damage (a whole number from 1)")
        out["damage"] = dmg
    elif kind in ("item_count", "fluid_count"):
        key = "item" if kind == "item_count" else "fluid"
        allowed |= {key, "comparator", "count"}
        out[key] = _name(w.get(key), f"{where}.{key}")
        cmp = w.get("comparator", ">=")
        if cmp not in COMPARATORS:
            raise ValueError(f"{where}: comparator must be one of {' '.join(COMPARATORS)}, got {cmp!r}")
        out["comparator"] = cmp
        count = w.get("count")
        if not _int(count) or not 0 <= count <= 2_000_000_000:
            raise ValueError(f"{where}: count must be a whole number from 0, got {count!r}")
        out["count"] = count
    else:
        raise ValueError(f"{where}: type must be time, inactivity, full, empty, not_empty, "
                         f"item_count, fluid_count, all_requests_satisfied, "
                         f"any_request_not_satisfied, any_request_zero, passenger_present, "
                         f"passenger_not_present or damage_taken, got {kind!r}")
    extra = sorted(set(w) - allowed)
    if extra:
        raise ValueError(f"{where}: unknown key(s) {', '.join(extra)} for {kind}")
    if w.get("compare") is not None:
        if w["compare"] not in ("and", "or"):
            raise ValueError(f"{where}: compare must be and or or, got {w['compare']!r}")
        out["compare"] = w["compare"]
    return out


def records(v: Any) -> list[dict]:
    if not isinstance(v, list) or len(v) > MAX_RECORDS:
        raise ValueError(f"records must be a list of 0 to {MAX_RECORDS} {{station, wait?, unload?}} "
                         "([] clears the schedule)")
    out = []
    for i, r in enumerate(v, 1):
        where = f"records[{i}]"
        if not isinstance(r, dict) or set(r) - {"station", "wait", "unload"}:
            raise ValueError(f"{where} must be {{station, wait?, unload?}}, got {r!r}"[:300])
        rec: dict[str, Any] = {"station": _name(r.get("station"), f"{where}.station")}
        if r.get("wait") is not None:
            waits = r["wait"]
            if not isinstance(waits, list) or len(waits) > MAX_WAITS:
                raise ValueError(f"{where}.wait must be a list of at most {MAX_WAITS} conditions")
            rec["wait"] = [wait_condition(f"{where}.wait[{j}]", w) for j, w in enumerate(waits, 1)]
        if r.get("unload") is not None:
            if not isinstance(r["unload"], bool):
                raise ValueError(f"{where}.unload must be true or false")
            rec["unload"] = r["unload"]
        out.append(rec)
    return out


def build(args: dict) -> dict[str, Any]:
    out: dict[str, Any] = {"platform": platform_ref(args.get("platform"))}
    ents, tiles = args.get("entities"), args.get("tiles")
    if ents is None and tiles is None:
        raise ValueError("give entities [{name, x, y, direction?, recipe?}] and / or tiles "
                         "[{x, y} | {x1, y1, x2, y2}]")
    if ents is not None:
        if not isinstance(ents, list) or len(ents) > MAX_ENTITIES:
            raise ValueError(f"entities must be a list of at most {MAX_ENTITIES}")
        clean = []
        for i, e in enumerate(ents, 1):
            where = f"entities[{i}]"
            if not isinstance(e, dict) or set(e) - {"name", "x", "y", "direction", "recipe"}:
                raise ValueError(f"{where} must be {{name, x, y, direction?, recipe?}}, got {e!r}"[:300])
            if not _num(e.get("x")) or not _num(e.get("y")):
                raise ValueError(f"{where}: x and y must be numbers")
            c = {"name": _name(e.get("name"), f"{where}.name"), "x": e["x"], "y": e["y"]}
            if e.get("direction") is not None:
                if e["direction"] not in DIRECTIONS:
                    raise ValueError(f"{where}.direction must be one of {', '.join(DIRECTIONS)}")
                c["direction"] = e["direction"]
            if e.get("recipe") is not None:
                c["recipe"] = _name(e["recipe"], f"{where}.recipe")
            clean.append(c)
        out["entities"] = clean
    if tiles is not None:
        if not isinstance(tiles, list) or len(tiles) > MAX_TILES:
            raise ValueError(f"tiles must be a list of at most {MAX_TILES} entries")
        clean_t = []
        for i, t in enumerate(tiles, 1):
            where = f"tiles[{i}]"
            keys = ("x1", "y1", "x2", "y2") if isinstance(t, dict) and "x1" in t else ("x", "y")
            if not isinstance(t, dict) or set(t) - set(keys) - {"tile"} \
                    or not all(_int(t.get(k)) for k in keys):
                raise ValueError(f"{where} must be {{x, y}} or {{x1, y1, x2, y2}} (whole tile "
                                 f"numbers; x2, y2 exclusive), optional tile name, got {t!r}"[:300])
            c = {k: t[k] for k in keys}
            if t.get("tile") is not None:
                c["tile"] = _name(t["tile"], f"{where}.tile")
            clean_t.append(c)
        out["tiles"] = clean_t
    return out
