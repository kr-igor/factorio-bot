"""The efficiency tool's math: the mod's measured group utilisation and full-speed flows in, the
balance per item and the ratio fixes out. Pure: a dict in (ap_efficiency's reply), a dict out.

Per item the area consumes: demand_s (what the consuming groups take at 100%), supply_s (what the
producing groups make at 100%), imported_s (measured on belts entering the area), actual_s
(produced and consumed, full-speed flow x measured utilisation). gap_s = demand - supply - imported.
A fix is a fact about ratios (machines to add or remove, an input to raise, a belt tier), never a
layout.
"""
from __future__ import annotations

import math
from typing import Any

EPS = 1e-9
CAP = 12                 # entries per list
GAP_REL = 0.05           # shorter than this share of the demand is balanced
GAP_ABS = 0.02           # items/s
OVER_REL = 0.15          # supply above demand by this share is over-supplied
STARVED_SHARE = 0.2      # consumers starved this share of the time: the item is not arriving
LOW_UTIL = 0.9           # a group below this is listed
FULL_FILL = 0.9
BELT_TIERS = ["transport-belt", "fast-transport-belt", "express-transport-belt",
              "turbo-transport-belt"]
BELT_ITEMS_S = {"transport-belt": 15, "fast-transport-belt": 30, "express-transport-belt": 45,
                "turbo-transport-belt": 60}
NOTE_SHORT_WINDOW = ("window under 10 s: the area was only just watched; ask again after a "
                     "minute for an average")
NOTE_FLUIDS = ("fluids are balanced by recipe amounts; pipe throughput is not measured")


def _r(x: float) -> float:
    return round(x, 2)


def _ceil(x: float) -> int:
    return math.ceil(x - 1e-6) if x > EPS else 0


def _dominant(states: dict[str, float]) -> str | None:
    rest = {k: v for k, v in states.items() if k != "working"}
    return max(rest, key=lambda k: rest[k]) if rest else None


def _gname(g: dict) -> str:
    return f"{g['name']}:{g['recipe']}"


def _next_belt(name: str) -> str | None:
    if name in BELT_TIERS and BELT_TIERS.index(name) + 1 < len(BELT_TIERS):
        return BELT_TIERS[BELT_TIERS.index(name) + 1]
    return None


def _group_entry(g: dict) -> dict:
    out = {"group": _gname(g), "count": g["count"], "utilisation": g["utilisation"],
           "states": g.get("states", {})}
    lim = _dominant(g.get("states", {}))
    if lim and g["utilisation"] < 1:
        out["limited_by"] = lim
    mx = {k: v for k, v in (g.get("full_out") or {}).items()}
    if mx:
        out["max_s"] = mx
        out["actual_s"] = {k: _r(v * g["utilisation"]) for k, v in mx.items()}
    return out


def _belt_entries(belts: list[dict]) -> list[dict]:
    out = []
    for b in belts:
        fill = b.get("fill", 0)
        lanes = b.get("lane_fill") or {}
        e = {"kind": b["kind"], "belt": b["belt"], "capacity_s": b.get("capacity_s"),
             "fill": fill, "lane_fill": lanes}
        if fill >= FULL_FILL:
            e["saturated"] = True
            nxt = _next_belt(b["belt"])
            if nxt:
                e["next"] = {"belt": nxt, "capacity_s": BELT_ITEMS_S[nxt]}
        elif max(lanes.values(), default=0) >= FULL_FILL:
            e["one_lane_full"] = [k for k, v in lanes.items() if v >= FULL_FILL]
        out.append(e)
    return out


def _d_list(x: Any) -> list:
    return x if isinstance(x, list) else []


def _d(x: Any) -> dict:
    """Factorio writes an empty table as a list."""
    return x if isinstance(x, dict) else {}


def analyse(reply: dict) -> dict[str, Any]:
    groups = []
    for g in reply.get("groups") or []:
        if isinstance(g, dict) and g.get("count"):
            groups.append({**g, "states": _d(g.get("states")), "full_in": _d(g.get("full_in")),
                           "full_out": _d(g.get("full_out"))})
    imports = _d(reply.get("imports"))
    exports = _d(reply.get("exports"))
    belts = _belt_entries([{**b, "lane_fill": _d(b.get("lane_fill"))}
                           for b in _d_list(reply.get("belts"))])
    items: dict[str, dict] = {}
    for g in groups:
        for it, v in (g.get("full_in") or {}).items():
            e = items.setdefault(it, {"demand": 0.0, "supply": 0.0, "act_in": 0.0, "act_out": 0.0})
            e["demand"] += v
            e["act_in"] += v * g["utilisation"]
        for it, v in (g.get("full_out") or {}).items():
            e = items.setdefault(it, {"demand": 0.0, "supply": 0.0, "act_in": 0.0, "act_out": 0.0})
            e["supply"] += v
            e["act_out"] += v * g["utilisation"]

    def producers(item: str) -> list[dict]:
        return sorted((g for g in groups if (g.get("full_out") or {}).get(item, 0) > 0),
                      key=lambda g: -g["full_out"][item])

    def consumers(item: str) -> list[dict]:
        return [g for g in groups if (g.get("full_in") or {}).get(item, 0) > 0]

    short_items = {it for it, e in items.items() if e["demand"] > 0 and
                   e["demand"] - e["supply"] - imports.get(it, 0) >
                   max(GAP_ABS, GAP_REL * e["demand"])}
    in_belts = [b for b in belts if b["kind"] == "in"]
    entries: list[dict] = []
    balanced = 0
    for it, e in items.items():
        d = e["demand"]
        if d <= 0:
            continue
        imp, exp = imports.get(it, 0), exports.get(it, 0)
        gap = d - e["supply"] - imp
        base = {"item": it, "demand_s": _r(d), "supply_s": _r(e["supply"]), "imported_s": _r(imp),
                "actual_s": {"produced": _r(e["act_out"]), "consumed": _r(e["act_in"])}}
        prods, cons = producers(it), consumers(it)
        if it in short_items:
            base["status"] = "short"
            base["gap_s"] = _r(gap)
            fix: dict[str, Any] = {}
            if prods:
                p = prods[0]
                per = p["full_out"][it] / p["count"]
                n = _ceil(gap / per)
                fix["add"] = {"group": _gname(p), "machines": n}
                base["gap_machines"] = f"{_r(gap / per)} more {p['name']} on {p['recipe']}"
                lim = _dominant(p.get("states", {}))
                if p["utilisation"] < 0.6 and lim in ("no_ingredients", "no_power"):
                    ups = sorted(i for i in (p.get("full_in") or {}) if i in short_items)
                    fix["note"] = (f"{_gname(p)} works {int(p['utilisation'] * 100)}% of the "
                                   f"time ({lim}): fix its inputs first")
                    if ups:
                        fix["inputs_short"] = ups
                idle = [_gname(u) for ing in (p.get("full_in") or {}) for u in producers(ing)
                        if u["utilisation"] <= 0.5 and (u.get("states") or {}).get(
                            "output_full", 0) >= 0.3]
                if idle:
                    fix["already_idle"] = sorted(set(idle))
            else:
                fix["raise_input_s"] = _r(gap)
                full = [b for b in in_belts if b.get("saturated")]
                if full:
                    b = full[0]
                    note = {"belt": b["belt"], "fill": b["fill"]}
                    if b.get("next"):
                        note["upgrade_to"] = b["next"]
                    fix["input_belt_full"] = note
            base["fix"] = fix
            base["_rank"] = (0, -gap)
        else:
            starv = [g for g in cons if g["utilisation"] < 1]
            wsum = sum(g["count"] for g in cons) or 1
            starved = sum(g["count"] * (g.get("states") or {}).get("no_ingredients", 0)
                          for g in cons) / wsum
            blocked = (sum(g["count"] * (g.get("states") or {}).get("output_full", 0)
                           for g in prods) / (sum(g["count"] for g in prods) or 1))
            excess = e["supply"] + imp - exp - d
            if starved >= STARVED_SHARE and starv and e["supply"] + imp >= d - GAP_ABS:
                base["status"] = "not_arriving"
                base["consumers_starved"] = _r(starved)
                fix = {"note": "supply covers the demand but the consumers wait: belts or "
                               "inserters between them carry too little"}
                if prods and blocked >= STARVED_SHARE:
                    fix["producers_output_full"] = _r(blocked)
                base["fix"] = fix
                base["_rank"] = (1, -starved * d)
            elif excess > OVER_REL * d and excess > GAP_ABS and prods:
                p = prods[0]
                per = p["full_out"][it] / p["count"]
                n = int(excess / per + 1e-6)
                base["status"] = "over"
                base["excess_s"] = _r(excess)
                base["fix"] = {"remove": {"group": _gname(p), "machines": n}} if n >= 1 else {
                    "note": "less than one machine of excess"}
                base["_rank"] = (2, -excess)
            else:
                balanced += 1
                continue
        entries.append(base)
    entries.sort(key=lambda x: (x["_rank"], x["item"]))
    for x in entries:
        del x["_rank"]
    low = sorted((g for g in groups if g["utilisation"] < LOW_UTIL),
                 key=lambda g: (g["utilisation"], _gname(g)))
    out: dict[str, Any] = {
        "window_s": reply.get("window_s", 0),
        "utilisation": reply.get("utilisation"),
        "groups": [_group_entry(g) for g in low[:CAP]],
        "groups_total": len(groups),
        "items": entries[:CAP], "items_total": len(entries), "items_balanced": balanced,
        "belts": belts[:CAP],
    }
    if len(low) > CAP:
        out["groups_more"] = len(low) - CAP
    notes = []
    if reply.get("window_s", 0) < 10:
        notes.append(NOTE_SHORT_WINDOW)
    if reply.get("machines_unsampled"):
        notes.append(f"{reply['machines_unsampled']} machines over the sampling cap not counted")
    if any(i for i in items if i in ("water", "crude-oil", "petroleum-gas", "steam",
                                     "light-oil", "heavy-oil", "sulfuric-acid", "lubricant")):
        notes.append(NOTE_FLUIDS)
    if notes:
        out["notes"] = notes
    return out
