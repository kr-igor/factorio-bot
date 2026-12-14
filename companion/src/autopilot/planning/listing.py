"""plan_list / script_list at any size: a summary by default (how many, counts per name family,
the few that matter most), lean rows when filtered (prefix, near {x, y, r}, surface) or paged.
The token-scaling audit (13 Dec): a full listing grew with the base (1000 plans ~ 32k tokens).

Plans and scripts carry `surface` (default "nauvis": records from before have none)."""
from __future__ import annotations

import math
from typing import Any, Callable

from autopilot.planning import blocks

SUMMARY_TOP = 10      # rows in a summary (most placed / most recent)
FAMILIES_TOP = 20     # families counted in a summary (the biggest)
DEFAULT_SURFACE = "nauvis"


def check_near(v: Any) -> tuple[float, float, float]:
    """near {x, y, r} -> (x, y, r); ValueError."""
    if not isinstance(v, dict) or set(v) - {"x", "y", "r"} or not {"x", "y"} <= set(v):
        raise ValueError("near must be {x, y, r?} (map tiles; r default 32)")
    vals = [v["x"], v["y"], v.get("r", 32)]
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
               for n in vals) or vals[2] < 0:
        raise ValueError("near: x, y and r must be numbers (r >= 0)")
    return float(vals[0]), float(vals[1]), float(vals[2])


def box_near(box: Any, near: tuple[float, float, float]) -> bool:
    """Does the box {x1, y1, x2, y2} come within r of the point?"""
    if not isinstance(box, dict) or not all(isinstance(box.get(k), (int, float))
                                            for k in ("x1", "y1", "x2", "y2")):
        return False
    x, y, r = near
    dx = max(box["x1"] - x, 0.0, x - box["x2"])
    dy = max(box["y1"] - y, 0.0, y - box["y2"])
    return dx * dx + dy * dy <= r * r


def surface_of(rec: dict) -> str:
    s = rec.get("surface")
    return s if isinstance(s, str) and s else DEFAULT_SURFACE


def families(names: list[str]) -> dict[str, Any]:
    """{family: count} of the biggest FAMILIES_TOP families (blocks.family: the name without
    its version or number), and families_more when there are more."""
    counts: dict[str, int] = {}
    for n in names:
        f = blocks.family(n)
        counts[f] = counts.get(f, 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    out: dict[str, Any] = {"families": dict(top[:FAMILIES_TOP])}
    if len(top) > FAMILIES_TOP:
        out["families_more"] = len(top) - FAMILIES_TOP
    return out


def select(recs: list[dict], prefix: str | None, surface: str | None,
           near: tuple[float, float, float] | None,
           near_fn: Callable[[dict, tuple[float, float, float]], bool]) -> list[dict]:
    """The records whose name starts with prefix, on surface, and near (near_fn decides)."""
    out = []
    for r in recs:
        if prefix and not r["name"].startswith(prefix):
            continue
        if surface and surface_of(r) != surface:
            continue
        if near is not None and not near_fn(r, near):
            continue
        out.append(r)
    return out


def size_at(box: Any) -> dict:
    """{size: "WxH", at: "x1,y1"} of a bbox, {} without one."""
    if not isinstance(box, dict) or not all(isinstance(box.get(k), (int, float))
                                            for k in ("x1", "y1", "x2", "y2")):
        return {}
    f = blocks.fmt_num
    return {"size": f"{f(box['x2'] - box['x1'])}x{f(box['y2'] - box['y1'])}",
            "at": f"{f(box['x1'])},{f(box['y1'])}"}


def plan_row(rec: dict) -> dict:
    """A stored plan in one lean row: name, size, at (its box's top-left), script?, ok false?,
    surface when not nauvis."""
    info = rec.get("summary") or {}
    row: dict[str, Any] = {"name": rec["name"], **size_at(info.get("bbox"))}
    src = rec.get("source")
    if isinstance(src, dict) and src.get("script"):
        row["script"] = src["script"]
    if (rec.get("check") or {}).get("ok") is False:
        row["ok"] = False
    if surface_of(rec) != DEFAULT_SURFACE:
        row["surface"] = surface_of(rec)
    return row


def script_row(rec: dict, doc_chars: int = 60) -> dict:
    """A stored script in one lean row: name, v, makes, io (its interface, or its edge belt
    ends, and rate, in one line) or doc, size, origin, placed, one_off (why)."""
    sig = blocks.signature(rec, doc_chars)
    row: dict[str, Any] = {k: sig[k] for k in ("name", "v", "makes") if k in sig}
    io = []
    if sig.get("in"):
        io.append("in " + ", ".join(sig["in"]))
    if sig.get("out"):
        io.append("out " + ", ".join(sig["out"]))
    if not io and (sig.get("edge_in") or sig.get("edge_out")):
        io.append("edges in " + " ".join(sig.get("edge_in") or ["-"]) + " out " +
                  " ".join(sig.get("edge_out") or ["-"]))
    if sig.get("rate"):
        io.append("rate " + ", ".join(f"{k} {blocks.fmt_num(v)}/s"
                                      for k, v in sig["rate"].items()))
    if io:
        row["io"] = "; ".join(io)
    elif sig.get("doc"):
        row["doc"] = sig["doc"]
    for k in ("size", "origin", "placed", "kind", "one_off"):
        if k in sig:
            row[k] = sig[k]
    if isinstance(row.get("origin"), list):
        row["origin"] = ",".join(row["origin"])
    if surface_of(rec) != DEFAULT_SURFACE:
        row["surface"] = surface_of(rec)
    return row


def script_near(rec: dict, near: tuple[float, float, float]) -> bool:
    """A script is near a point when a copy of it was placed there (placed[].at)."""
    x, y, r = near
    for p in rec.get("placed") or []:
        at = p.get("at") if isinstance(p, dict) else None
        if isinstance(at, list) and len(at) == 2 and (at[0] - x) ** 2 + (at[1] - y) ** 2 <= r * r:
            return True
    return False
