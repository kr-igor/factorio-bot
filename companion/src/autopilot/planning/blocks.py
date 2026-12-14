"""Blocks: a stored layout script seen as a reusable component (the player's rule: modules
are components, the factory is a codebase).

- probe: is a script a block or a one-off? It is run at its defaults and again with its origin
  parameters moved (SHIFT); a block's plan moves with them, whole. No origin parameter, a plan
  that stays put or only partly moves (hard-coded coordinates) makes a one-off.
- signature: what script_list shows of a script: makes, in / out (relative to its origin),
  rate per copy, size, times placed.
- interface: the inputs and outputs a script declares (check_interface).
- retro_item: the retrospective's `blocks` item: one-offs and likely duplicates to merge.

Claude's code is data here too: it is only parsed with `ast` (origin_params) and run by
planning/script.run in the sandbox.
"""
from __future__ import annotations

import ast
import re
from typing import Any, Awaitable, Callable

from autopilot.planning import geometry

SHIFT = (10, 6)  # tiles the origin moves in the probe (even: rails and 2x2s keep their grid)
EDGE = 1.0       # a line end this close to the bounding box's edge is a port
PORTS_MAX = 4    # edge ports listed per side (in / out)
IFACE_MAX = 8    # declared inputs and outputs per side
NOTE_ONE_OFF = ("a one-off, not a block: give it origin params (ox, oy) that move the whole "
                "plan and declare its interface, or save it with kind \"one-off\"")

_X = re.compile(r"^(o|b|s|a|c|base_?|start_?|origin_?|at_?)?x0?$", re.I)
_Y = re.compile(r"^(o|b|s|a|c|base_?|start_?|origin_?|at_?)?y0?$", re.I)
_XY = re.compile(r"^(origin|at|pos|o|base|start)$", re.I)
_VERSION = re.compile(r"(?:[_-]v?\d+|\d+)$")
_SKIP_TOKENS = {"v", "block", "mod", "module", "new", "old", "a", "b", "test"}


# --- the origin -------------------------------------------------------------------------------

def _num(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _num(node.operand)
        return -v if v is not None else None
    return None


def param_defaults(code: str) -> dict[str, Any]:
    """The params a script reads with `p.get("k", default)` (default a number or a list of two
    numbers) or `p["k"]` (default None), by name, as the code's own text says."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return {}
    consts: dict[str, float] = {}  # module-level NAME = number, a default's stand-in
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name) and _num(node.value) is not None:
            consts[node.targets[0].id] = _num(node.value)
    out: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "get" and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            d = node.args[1] if len(node.args) > 1 else None
            val: Any = _num(d) if d is not None else None
            if isinstance(d, ast.Name):
                val = consts.get(d.id)
            if isinstance(d, (ast.List, ast.Tuple)) and len(d.elts) == 2:
                pair = [_num(e) for e in d.elts]
                val = pair if None not in pair else None
            out.setdefault(node.args[0].value, val)
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and isinstance(node.slice.value, str):
            out.setdefault(node.slice.value, None)
    return out


def origin_params(code: str, schema: dict | None) -> dict[str, tuple[str, Any]]:
    """{"x": (name, default), "y": (name, default)} or {"xy": (name, [x, y])}: the parameters
    that look like the script's origin, from its params_schema (int / number / list) or, without
    one, from the code. A default of None means the code gives none (the param is required)."""
    if schema:
        found = {n: s.get("default") for n, s in schema.items()
                 if s.get("type") in ("int", "number", "list")}
    else:
        found = param_defaults(code)
    out: dict[str, tuple[str, Any]] = {}
    for name, d in found.items():
        if isinstance(d, list) or (schema and schema[name]["type"] == "list"):
            if _XY.match(name) and "xy" not in out:
                out["xy"] = (name, d)
        elif _X.match(name) and "x" not in out:
            out["x"] = (name, d)
        elif _Y.match(name) and "y" not in out:
            out["y"] = (name, d)
    if "xy" in out and ("x" in out or "y" in out):
        del out["xy"]
    return out


def origin_of(origin: dict, params: dict) -> tuple[float, float] | None:
    """The origin point under these params (the missing axis 0), or None without an origin."""
    if not origin:
        return None
    if "xy" in origin:
        v = params.get(origin["xy"][0])
        return (float(v[0]), float(v[1])) if isinstance(v, list) and len(v) == 2 else None
    x = params.get(origin["x"][0], 0) if "x" in origin else 0
    y = params.get(origin["y"][0], 0) if "y" in origin else 0
    return (float(x), float(y)) if isinstance(x, (int, float)) and isinstance(
        y, (int, float)) else None


def shifted(origin: dict, params: dict, dx: int, dy: int) -> dict:
    """params with the origin moved dx, dy (each axis the script has)."""
    p = dict(params)
    if "xy" in origin:
        name = origin["xy"][0]
        x, y = p[name]
        p[name] = [x + dx, y + dy]
        return p
    for axis, d in (("x", dx), ("y", dy)):
        if axis in origin:
            p[origin[axis][0]] = p[origin[axis][0]] + d
    return p


# --- comparing plans ----------------------------------------------------------------------------

def _key(entry: dict, dx: float, dy: float) -> str:
    e = dict(entry)
    if "from" in e:
        e["from"] = {"x": e["from"]["x"] + dx, "y": e["from"]["y"] + dy}
        e["to"] = {"x": e["to"]["x"] + dx, "y": e["to"]["y"] + dy}
    else:
        e["x"], e["y"] = e["x"] + dx, e["y"] + dy
    return repr(sorted(e.items()))


def unmoved(a: dict, b: dict, dx: float, dy: float) -> tuple[int, int]:
    """(entries of plan `a` that do not reappear in plan `b` moved dx, dy, entries of a);
    (0, n) when b is a moved whole and they hold the same entries."""
    entries_a = list(a.get("entities") or []) + list(a.get("lines") or [])
    entries_b = list(b.get("entities") or []) + list(b.get("lines") or [])
    have: dict[str, int] = {}
    for e in entries_b:
        k = _key(e, 0, 0)
        have[k] = have.get(k, 0) + 1
    missing = 0
    for e in entries_a:
        k = _key(e, dx, dy)
        if have.get(k, 0) > 0:
            have[k] -= 1
        else:
            missing += 1
    if len(entries_a) != len(entries_b):
        missing = max(missing, 1)
    return missing, len(entries_a)


# --- what a plan is ------------------------------------------------------------------------------

MAIN_TYPES = {"furnace": "smelting", "mining-drill": "mining", "lab": "research",
              "rocket-silo": "rocket", "offshore-pump": "water", "boiler": "steam",
              "generator": "power", "solar-panel": "power", "reactor": "power"}


def shape(gd: Any, plan: dict, origin: tuple[float, float] | None) -> dict:
    """{makes, size, ports}: what the plan makes (its assemblers' recipes, most copies first,
    or what its main machines do: smelting, mining, research...), its size in tiles (w x h) and
    the belt / pipe ends on its edge as in / out, relative to the origin (to the box's corner
    without one)."""
    a = geometry.area(gd, plan)
    out: dict[str, Any] = {"size": f"{a['width']}x{a['height']}"}
    recipes: dict[str, int] = {}
    kinds: dict[str, int] = {}
    for e in plan.get("entities") or []:
        if e.get("recipe"):
            recipes[e["recipe"]] = recipes.get(e["recipe"], 0) + 1
        proto = gd.entities.get(e["name"]) if hasattr(gd, "entities") else None
        kind = MAIN_TYPES.get(getattr(proto, "type", None))
        if kind:
            kinds[kind] = kinds.get(kind, 0) + 1
    if recipes:
        out["makes"] = [r for r, _ in sorted(recipes.items(), key=lambda kv: (-kv[1], kv[0]))][:3]
    elif kinds:
        out["makes"] = [max(sorted(kinds), key=lambda k: kinds[k])]
    box = a["bbox"]
    if box:
        ox, oy = origin if origin is not None else (box["x1"], box["y1"])

        def edge(p: dict) -> bool:
            return (p["x"] - box["x1"] <= EDGE or box["x2"] - p["x"] <= EDGE
                    or p["y"] - box["y1"] <= EDGE or box["y2"] - p["y"] <= EDGE)

        def rel(p: dict) -> str:
            return f"{fmt_num(p['x'] - ox)},{fmt_num(p['y'] - oy)}"

        ins = [rel(ln["from"]) for ln in plan.get("lines") or [] if edge(ln["from"])]
        outs = [rel(ln["to"]) for ln in plan.get("lines") or [] if edge(ln["to"])]
        if ins:
            out["edge_in"] = ins[:PORTS_MAX]
        if outs:
            out["edge_out"] = outs[:PORTS_MAX]
    return out


def fmt_num(v: float) -> str:
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else str(v)


# --- the probe ------------------------------------------------------------------------------------

Runner = Callable[[dict], Awaitable[dict | None]]


async def probe(code: str, schema: dict | None, params: dict, run: Runner) -> dict:
    """Block or one-off. `params` are the defaults (check_params of {}); `run(params)` gives the
    script's canonical plan or None when it fails. Returns {block: true, origin: [names]} or
    {block: false, why}, or {block: None, why} when it could not be run; plus `plan` (the
    defaults' plan) when there is one."""
    origin = origin_params(code, schema)
    if not origin:
        plan = await run(dict(params))
        return {"block": False, "why": "no origin parameter (ox, oy)",
                **({"plan": plan, "params": dict(params)} if plan is not None else {})}
    names = [origin[k][0] for k in ("xy", "x", "y") if k in origin]
    base = dict(params)
    for axis, (name, default) in origin.items():  # a code default stands in for a missing one
        if name not in base:
            if default is None:
                return {"block": None, "why": f"origin param {name} has no default to run with",
                        "origin": names}
            base[name] = default
    plan = await run(base)
    if plan is None:
        return {"block": None, "why": "it fails at its defaults", "origin": names}
    dx = SHIFT[0] if ("x" in origin or "xy" in origin) else 0
    dy = SHIFT[1] if ("y" in origin or "xy" in origin) else 0
    moved = await run(shifted(origin, base, dx, dy))
    out: dict[str, Any] = {"plan": plan, "params": base}
    if moved is None:
        return {**out, "block": None, "why": "it fails with its origin moved", "origin": names}
    stuck, total = unmoved(plan, moved, dx, dy)
    if stuck:
        return {**out, "block": False, "origin": names,
                "why": f"{stuck} of {total} entries don't move with {', '.join(names)} "
                       "(hard-coded coordinates)"}
    if not dx or not dy:
        fixed = "x" if not dx else "y"
        return {**out, "block": False, "origin": names,
                "why": f"no {fixed} origin: it can't be placed elsewhere along {fixed}"}
    return {**out, "block": True, "origin": names}


def static_verdict(code: str, schema: dict | None) -> dict:
    """Without running: one-off when it has no origin parameter, else unknown."""
    origin = origin_params(code, schema)
    if not origin:
        return {"block": False, "why": "no origin parameter (ox, oy)"}
    if "xy" not in origin and len(origin) < 2:
        fixed = "y" if "x" in origin else "x"
        return {"block": False, "why": f"no {fixed} origin: it can't be placed elsewhere along "
                                       f"{fixed}"}
    return {"block": None, "why": "not probed yet"}


# --- the interface --------------------------------------------------------------------------------

_ITEM = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")


def check_interface(iface: Any) -> dict | None:
    """{in?: [{item, at: [dx, dy], rate?}], out?: [...]} checked: `at` relative to the origin,
    rate per second per copy. None stays None; raises ValueError."""
    if iface is None:
        return None
    if not isinstance(iface, dict) or not iface or set(iface) - {"in", "out"}:
        raise ValueError("interface must be {in?: [{item, at: [dx, dy], rate?}], out?: [...]}")
    out: dict[str, list] = {}
    for side, ports in iface.items():
        if not isinstance(ports, list) or len(ports) > IFACE_MAX:
            raise ValueError(f"interface.{side} must be a list of at most {IFACE_MAX} ports")
        rows = []
        for i, p in enumerate(ports):
            where = f"interface.{side}[{i}]"
            if not isinstance(p, dict) or set(p) - {"item", "at", "rate"}:
                raise ValueError(f"{where} must be {{item, at: [dx, dy], rate?}}")
            if not isinstance(p.get("item"), str) or not _ITEM.match(p["item"]):
                raise ValueError(f"{where}.item must be an item or fluid name")
            at = p.get("at")
            if not (isinstance(at, list) and len(at) == 2 and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e4
                    for v in at)):
                raise ValueError(f"{where}.at must be [dx, dy] from the origin, in tiles")
            row: dict[str, Any] = {"item": p["item"], "at": [at[0], at[1]]}
            if p.get("rate") is not None:
                r = p["rate"]
                if not isinstance(r, (int, float)) or isinstance(r, bool) or not 0 <= r < 1e5:
                    raise ValueError(f"{where}.rate must be items per second, a number >= 0")
                row["rate"] = r
            rows.append(row)
        out[side] = rows
    return out


def _port(p: dict) -> str:
    s = f"{p['item']}@{fmt_num(p['at'][0])},{fmt_num(p['at'][1])}"
    return s + (f" {fmt_num(p['rate'])}/s" if p.get("rate") is not None else "")


# --- what script_list shows -------------------------------------------------------------------

def placed_count(rec: dict) -> int:
    """Copies built: distinct plans of this script that build_plan built; for a record from
    before that was counted, the distinct plans it saved (save_as)."""
    if isinstance(rec.get("placed"), list):
        return len(rec["placed"])
    return len({r.get("saved_as") for r in rec.get("runs") or [] if r.get("saved_as")})


def signature(rec: dict, doc_chars: int = 90) -> dict:
    """A stored script as one compact row: name, v, makes, in / out (declared, else the belt
    ends on its edge), rate (per copy: declared, else the last rates run), size, origin, placed,
    and one_off (why) for a one-off; doc cut short."""
    probe_ = rec.get("probe") or {}
    shp = rec.get("shape") or {}
    out: dict[str, Any] = {"name": rec["name"], "v": rec.get("version") or 1}
    iface = rec.get("interface") or {}
    makes = shp.get("makes")
    if iface.get("out"):
        makes = list(dict.fromkeys(p["item"] for p in iface["out"]))
    if makes:
        out["makes"] = makes
    if iface:
        for side in ("in", "out"):
            if iface.get(side):
                out[side] = [_port(p) for p in iface[side]]
    else:
        if shp.get("edge_in"):
            out["edge_in"] = shp["edge_in"]
        if shp.get("edge_out"):
            out["edge_out"] = shp["edge_out"]
    if rec.get("rate") and not any(p.get("rate") is not None for p in iface.get("out", [])):
        out["rate"] = rec["rate"]
    if shp.get("size"):
        out["size"] = shp["size"]
    if probe_.get("origin"):
        out["origin"] = probe_["origin"]
    out["placed"] = placed_count(rec)
    if rec.get("kind") == "one-off":
        out["kind"] = "one-off"
    elif probe_.get("block") is False:
        out["one_off"] = probe_.get("why")
    doc = rec.get("doc")
    if doc:
        out["doc"] = doc if len(doc) <= doc_chars else doc[:doc_chars - 3] + "..."
    return out


# --- the retrospective's item ------------------------------------------------------------------

def family(name: str) -> str:
    """A name without its version suffix (_v2, _2, 2)."""
    return _VERSION.sub("", name) or name


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[_\-\d]+", family(name)) if t and t not in _SKIP_TOKENS
            and len(t) > 1}


SITE_BOUND = ("mining", "water")  # fit to one ore patch or shore: alike by nature, not copies


def duplicates(recs: list[dict], limit: int = 3, size: int = 8) -> list[list[str]]:
    """Groups of scripts that look like one block written several times: the same name without
    its version, or a shared name word and the same product (shape.makes; not mining, which is
    fit to its patch). At most `limit`
    groups of at most `size` names, the biggest first."""
    n = len(recs)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i):
            a, b = recs[i], recs[j]
            if a.get("kind") == "one-off" or b.get("kind") == "one-off":
                continue
            ma = tuple(((a.get("shape") or {}).get("makes") or [])[:1])
            mb = tuple(((b.get("shape") or {}).get("makes") or [])[:1])
            same = family(a["name"]) == family(b["name"])
            if not same and ma and ma == mb and ma[0] not in SITE_BOUND and _tokens(a["name"]) & _tokens(b["name"]):
                same = True
            if same:
                parent[find(i)] = find(j)
    groups: dict[int, list[str]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(recs[i]["name"])
    found = sorted((sorted(g) for g in groups.values() if len(g) > 1),
                   key=lambda g: (-len(g), g))
    return [g[:size] for g in found[:limit]]


def retro_item(recs: list[dict], limit: int = 6) -> dict | None:
    """The retrospective's `blocks` item: one-offs placed or saved as blocks (not marked
    kind one-off) and likely duplicates, with what to do; None when there are none."""
    one_offs = [r["name"] for r in recs if r.get("kind") != "one-off"
                and (r.get("probe") or {}).get("block") is False]
    dups = duplicates(recs)
    if not one_offs and not dups:
        return None
    out: dict[str, Any] = {}
    if dups:
        out["duplicates"] = dups
    if one_offs:
        out["one_offs"] = one_offs[:limit]
        if len(one_offs) > limit:
            out["one_offs_count"] = len(one_offs)
    out["ask"] = ("Merge each duplicate group into one block with parameters (origin, count, "
                  "furnace or recipe...) and delete the rest; give one-offs that you will place "
                  "again an origin and an interface, or mark them kind one-off.")
    return out
