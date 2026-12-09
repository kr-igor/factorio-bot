"""Geometry of Claude's own plans: where an entity sits and what it touches, and Claude's plan
moved, turned, mirrored or copied. Pure: GameData and plain dicts in, plain dicts out.

It answers questions and transforms what Claude gives it; it never proposes a position.

A plan is build_plan's format: {"entities": [{name, x, y, direction?, ...}], "lines": [{item,
from, to, direction?, ...}]}. Other keys on an entry are carried through untouched (an
underground belt's "type", a recipe).

Conventions (Factorio's, as the mod's honesty.snap places things; checked against the game):
- Map x grows east, y grows south. Tile (tx, ty) is the square tx..tx+1, ty..ty+1; its centre is
  (tx + 0.5, ty + 0.5).
- Directions north / east / south / west; north is the default. An entity's tile size is the
  prototype's (width, height) facing north or south, swapped facing east or west.
- Snapping, per axis with the turned size: odd -> the centre of the tile holding the coordinate
  (floor(v) + 0.5), even -> the nearest tile corner (floor(v + 0.5)).
- Collision (the game's rule, measured 2.1.25 on the test server with can_place_entity beside
  an offshore pump, whose box is 1.2 wide on a 1-wide tile): two entities collide when their
  collision boxes (turned with them, around the snapped centres) overlap; boxes that only touch
  don't. A belt or chest on the tile beside the pump places (its box touches the pump's), a
  second pump one tile over doesn't (the boxes overlap by 0.2). `collide` is that rule;
  build_plan's overlap check is the same.
- The tiles an entity covers (footprint) are those its box reaches into by more than
  FOOTPRINT_EPS (build_plan's footprint): every tile it can block, the offshore pump's
  slivers included (3 x 2 tiles). Two entities on one tile collide only if their boxes overlap,
  so the footprint finds candidates and `collide` decides. A building can't stand where its
  footprint meets water (the tile is a whole square: box against tile is the same rule).
- A prototype's vectors (inserter pickup / drop, drill drop, fluid connections) are given facing
  north and turn clockwise with the entity: (x, y) -> (-y, x) per quarter turn. Measured on
  2.1.25 (observe.lua): an inserter at (3.5, 4.5) facing north picks up at (3.5, 3.5) and drops at
  (3.5, 5.7), so an inserter faces the side it picks up from; facing east it picks up on its east.
  A burner drill at (24, 24) drops at (23.65, 22.7) facing north, (25.3, 23.65) east. Fluid
  connections come per direction from the dump (positions) with the north direction turned.
- Belts and splitters face where items go; a drill faces where it drops.
"""
from __future__ import annotations

import math
from typing import Any

from autopilot.planning.gamedata import Entity, GameData

DIRECTIONS = ("north", "east", "south", "west")
VECTORS = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
BELT_TYPES = ("transport-belt", "underground-belt", "splitter")
LIST_CAP = 20  # findings listed per kind in a report (counts are always whole)
EPS = 1e-6
# A box reaching this little into a tile doesn't cover it, and boxes overlapping this little
# don't collide (build_plan's eps; game boxes sit on a 0.05 grid, so nothing real is this close).
FOOTPRINT_EPS = 0.01


# ------------------------------------------------------------------ small helpers

def _num(v: float) -> float | int:
    """A coordinate for output: whole numbers as ints, no -0, no float noise."""
    v = round(v, 6) + 0.0
    return int(v) if v == int(v) else v


def _pos(x: float, y: float) -> dict:
    return {"x": _num(x), "y": _num(y)}


def turn(direction: str, quarters: int) -> str:
    """`direction` turned clockwise by `quarters` quarter turns (negative: anticlockwise)."""
    return DIRECTIONS[(DIRECTIONS.index(direction) + quarters) % 4]


def opposite(direction: str) -> str:
    return turn(direction, 2)


def rotate_vector(x: float, y: float, direction: str) -> tuple[float, float]:
    """A prototype vector given facing north, for an entity facing `direction`."""
    for _ in range(DIRECTIONS.index(direction)):
        x, y = -y, x
    return x + 0.0, y + 0.0


def tile_of(x: float, y: float) -> tuple[int, int]:
    return math.floor(x + EPS), math.floor(y + EPS)


def tile_centre(t: tuple[int, int]) -> dict:
    return _pos(t[0] + 0.5, t[1] + 0.5)


def _snap_axis(v: float, size: int) -> float:
    if size % 2 == 0:
        return float(math.floor(v + 0.5))
    return math.floor(v) + 0.5


def entity_of(gd: GameData, name: str) -> Entity:
    e = gd.entities.get(name)
    if e is None:
        raise ValueError(f"no placeable entity named {name}")
    return e


def _direction(d: Any) -> str:
    d = d or "north"
    if d not in DIRECTIONS:
        raise ValueError(f"direction must be one of {', '.join(DIRECTIONS)}, got {d!r}")
    return d


def size_facing(proto: Entity, direction: str) -> tuple[int, int]:
    w, h = proto.size
    return (h, w) if direction in ("east", "west") else (w, h)


def snap(gd: GameData, name: str, x: float, y: float, direction: str = "north"
         ) -> tuple[float, float]:
    """Where the game puts `name` asked at (x, y) facing `direction` (honesty.snap)."""
    w, h = size_facing(entity_of(gd, name), direction)
    return _snap_axis(x, w), _snap_axis(y, h)


def _box(proto: Entity, direction: str) -> tuple[float, float, float, float]:
    """The collision box turned to `direction`, around (0, 0): (x1, y1, x2, y2)."""
    cb = proto.raw.get("collision_box") or {}
    lt, rb = cb.get("left_top") or {}, cb.get("right_bottom") or {}
    try:
        a, b, c, d = float(lt["x"]), float(lt["y"]), float(rb["x"]), float(rb["y"])
    except (KeyError, TypeError, ValueError):
        a = b = c = d = 0.0
    if c - a <= EPS or d - b <= EPS:  # no box: the tile size
        w, h = proto.size
        a, b, c, d = -w / 2 + 0.01, -h / 2 + 0.01, w / 2 - 0.01, h / 2 - 0.01
    corners = [rotate_vector(px, py, direction) for px, py in ((a, b), (c, d))]
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    return min(xs), min(ys), max(xs), max(ys)


def _rect_tiles(x1: float, y1: float, x2: float, y2: float, margin: float = EPS
                ) -> list[tuple[int, int]]:
    """Tiles a rectangle reaches more than `margin` into (touching an edge is not reaching)."""
    tx1, ty1 = math.floor(x1 + margin), math.floor(y1 + margin)
    tx2, ty2 = math.ceil(x2 - margin), math.ceil(y2 - margin)
    tx2, ty2 = max(tx2, tx1 + 1), max(ty2, ty1 + 1)
    return [(tx, ty) for ty in range(ty1, ty2) for tx in range(tx1, tx2)]


def _rect(tiles: list[tuple[int, int]]) -> dict:
    """The tile-corner rectangle around tiles: {x1, y1, x2, y2} (x2, y2 exclusive corners)."""
    return {"x1": min(t[0] for t in tiles), "y1": min(t[1] for t in tiles),
            "x2": max(t[0] for t in tiles) + 1, "y2": max(t[1] for t in tiles) + 1}


# ------------------------------------------------------------------ one entity

def world_box(gd: GameData, entity: dict) -> tuple[float, float, float, float]:
    """The collision box of a plan entry {name, x, y, direction?} once placed (snapped, turned):
    (x1, y1, x2, y2) in map coordinates."""
    direction = _direction(entity.get("direction"))
    proto = entity_of(gd, entity["name"])
    x, y = snap(gd, entity["name"], entity["x"], entity["y"], direction)
    a, b, c, d = _box(proto, direction)
    return x + a, y + b, x + c, y + d


def boxes_collide(a: tuple[float, float, float, float], b: tuple[float, float, float, float]
                  ) -> bool:
    """Do two boxes overlap (by more than FOOTPRINT_EPS on both axes)? Touching is not."""
    return (min(a[2], b[2]) - max(a[0], b[0]) > FOOTPRINT_EPS
            and min(a[3], b[3]) - max(a[1], b[1]) > FOOTPRINT_EPS)


def collide(gd: GameData, a: dict, b: dict) -> bool:
    """Would two plan entries collide in the game (their placed collision boxes overlap)?"""
    return boxes_collide(world_box(gd, a), world_box(gd, b))


def footprint(gd: GameData, entity: dict) -> list[tuple[int, int]]:
    """The tiles a plan entry {name, x, y, direction?} covers once placed, row by row: those its
    collision box reaches into (build_plan's footprint)."""
    return _rect_tiles(*world_box(gd, entity), FOOTPRINT_EPS)


def _vector(raw: dict, key: str) -> tuple[float, float] | None:
    v = raw.get(key)
    if isinstance(v, dict) and "x" in v and "y" in v:
        return float(v["x"]), float(v["y"])
    return None


def fluid_connections(gd: GameData, name: str, x: float, y: float, direction: str = "north"
                      ) -> list[dict]:
    """Every pipe connection of the entity placed at (x, y) (snapped) facing `direction`:
    position (the centre of the entity's own tile that connects), direction (outward), target
    (the neighbouring tile's centre it connects to), type (normal / underground), flow,
    max_distance for an underground, and the box's filter / production_type."""
    return [{k: v for k, v in c.items() if k != "box"}
            for c in connections_with_box(gd, name, x, y, direction)]


def connections_with_box(gd: GameData, name: str, x: float, y: float, direction: str = "north"
                         ) -> list[dict]:
    """fluid_connections, each with `box`: the index of its fluid box in the prototype (one
    box's connections share its fluid; a boiler's water and steam are two boxes)."""
    direction = _direction(direction)
    proto = entity_of(gd, name)
    x, y = snap(gd, name, x, y, direction)
    out = []
    for box, fb in enumerate(proto.raw.get("fluid_boxes") or []):
        if not isinstance(fb, dict):
            continue
        for c in fb.get("connections") or []:
            if not isinstance(c, dict) or c.get("direction") not in DIRECTIONS:
                continue
            positions = c.get("positions") or {}
            p = positions.get(direction) if isinstance(positions, dict) else None
            if isinstance(p, dict) and "x" in p and "y" in p:
                px, py = float(p["x"]), float(p["y"])
            else:
                n = positions.get("north") if isinstance(positions, dict) else None
                if not isinstance(n, dict):
                    continue
                px, py = rotate_vector(float(n["x"]), float(n["y"]), direction)
            out_dir = turn(c["direction"], DIRECTIONS.index(direction))
            vx, vy = VECTORS[out_dir]
            conn = {"position": _pos(x + px, y + py), "direction": out_dir,
                    "target": _pos(x + px + vx, y + py + vy),
                    "type": c.get("type", "normal"), "flow": c.get("flow"), "box": box}
            if c.get("max_underground_distance"):
                conn["max_distance"] = c["max_underground_distance"]
            if fb.get("filter"):
                conn["filter"] = fb["filter"]
            if fb.get("production_type") and fb["production_type"] != "none":
                conn["production_type"] = fb["production_type"]
            out.append(conn)
    return out


def where(gd: GameData, name: str, x: float, y: float, direction: str = "north") -> dict:
    """What an entity placed at (x, y) facing `direction` covers and touches: position (snapped),
    size (as turned), tiles ({x1, y1, x2, y2} tile corners); an inserter's pickup / drop points
    and the tiles holding them; a drill's drop point and tile and the area it mines; a pole's
    supply area and wire reach; a belt's next tile; an underground's reach; fluid connections."""
    direction = _direction(direction)
    proto = entity_of(gd, name)
    sx, sy = snap(gd, name, x, y, direction)
    w, h = size_facing(proto, direction)
    tiles = footprint(gd, {"name": name, "x": sx, "y": sy, "direction": direction})
    out: dict[str, Any] = {"name": name, "type": proto.type, "direction": direction,
                           "position": _pos(sx, sy), "size": [w, h], "tiles": _rect(tiles)}
    raw = proto.raw
    if proto.type == "inserter":
        for key in ("pickup", "drop"):
            v = _vector(raw, f"{key}_offset")
            if v is not None:
                vx, vy = rotate_vector(*v, direction)
                out[f"{key}_position"] = _pos(sx + vx, sy + vy)
                out[f"{key}_tile"] = tile_centre(tile_of(sx + vx, sy + vy))
    if proto.type == "mining-drill":
        v = _vector(raw, "drop_offset")
        if v is not None:
            vx, vy = rotate_vector(*v, direction)
            out["drop_position"] = _pos(sx + vx, sy + vy)
            out["drop_tile"] = tile_centre(tile_of(sx + vx, sy + vy))
        r = raw.get("mining_area_radius")
        if r:
            out["mining_area"] = _rect(_rect_tiles(sx - r, sy - r, sx + r, sy + r))
    if proto.type == "electric-pole":
        r = raw.get("supply_area_distance")
        if r:
            out["supply_area"] = _rect(_rect_tiles(sx - r, sy - r, sx + r, sy + r))
        if raw.get("wire_reach"):
            out["wire_reach"] = raw["wire_reach"]
    if proto.type in BELT_TYPES:
        vx, vy = VECTORS[direction]
        out["next_tiles"] = [tile_centre((t[0] + vx, t[1] + vy)) for t in tiles
                             if (t[0] + vx, t[1] + vy) not in tiles]
    if proto.type == "underground-belt" and raw.get("max_underground_distance"):
        out["max_underground_distance"] = raw["max_underground_distance"]
    conns = fluid_connections(gd, name, sx, sy, direction)
    if conns:
        out["fluid_connections"] = conns
    return out


# ------------------------------------------------------------------ plans

def _line_entity(gd: GameData, line: dict) -> str:
    item = gd.items.get(line.get("item", ""))
    name = item.place_result if item is not None else None
    if not name or name not in gd.entities:
        raise ValueError(f"lines: {line.get('item')!r} places no entity")
    return name


def _line_ends(line: dict) -> tuple[tuple[int, int], tuple[int, int]]:
    a, b = line["from"], line["to"]
    return tile_of(a["x"], a["y"]), tile_of(b["x"], b["y"])


def plan_pipes(n: int, free: list[bool], span: int, start_plain: bool, end_plain: bool,
               cut: set[int] | None = None) -> list[str]:
    """place_line.plan_pipes (the mod's underground plan for a straight pipe line), ported: per
    tile (0-based) "pipe", "in", "out" or "under" (a pair runs under it, nothing built). free[i]:
    tile i can hold a pipe; span: an entrance and its exit at most span tiles apart inclusive;
    start_plain / end_plain: that end connects sideways and stays a plain pipe; cut: tiles where
    an underground pipe facing along the line already lies (a pair may not run under it).
    Greedy from the start, the farthest free exit within span, preferring one whose next tile
    is free too."""
    cut = cut or set()
    kinds = [""] * n
    limit = n - 2 if end_plain else n - 1
    i = 0
    if start_plain and n >= 1:
        kinds[0] = "pipe"
        i = 1
    while i <= limit:
        j_any = j_good = None
        if free[i]:
            top = min(i + span - 1, limit)
            for k in range(i + 1, top + 1):
                if k in cut:
                    top = k - 1
                    break
            for j in range(top, i, -1):
                if free[j]:
                    j_any = j if j_any is None else j_any
                    if j == limit or free[j + 1]:
                        j_good = j
                        break
        j = j_good if j_good is not None else j_any
        if j is not None:
            kinds[i], kinds[j] = "in", "out"
            for k in range(i + 1, j):
                kinds[k] = "under"
            i = j + 1
        else:
            kinds[i] = "pipe"
            i += 1
    if end_plain and n >= 2:
        kinds[n - 1] = "pipe"
    return kinds


def _underground_pipe(gd: GameData, pipe: str) -> tuple[str, int] | None:
    """The underground pipe a pipe line is laid with (place_line: pipe -> pipe-to-ground) and its
    span (max_underground_distance + 1 tiles, entrance to exit inclusive; measured: 10 apart
    connects, 11 doesn't)."""
    if pipe != "pipe" or "pipe-to-ground" not in gd.entities:
        return None
    dist = gd.entities["pipe-to-ground"].raw.get("max_underground_distance")
    return ("pipe-to-ground", int(dist) + 1) if dist else None


def holds_fluid(gd: GameData, name: str) -> bool:
    e = gd.entities.get(name)
    return bool(e is not None and e.raw.get("fluid_boxes"))


def _line_parts(gd: GameData, j: int, line: dict, beside=None, free=None, cut=None
                ) -> list[dict]:
    """A line as the entities build_plan makes of it: belts on every tile facing along it (or
    its direction), walls on every tile, poles every floor(wire reach) tiles and at both ends
    (place_line's spacing), pipes as pipe-to-ground pairs with plain pipe only where a pair
    can't go (place_line's plan, unless underground is false). For pipes: beside(tile) says
    something off the line beside that tile holds fluid (that end stays plain), free(tile) the
    ground allows a pipe there (default: yes), cut(tile, axis_direction) an underground pipe
    already lies there along the line. Parts carry ref "lines[j]" and tile (1-based, the place
    in the expanded list, as build_plan names them)."""
    name = _line_entity(gd, line)
    proto = gd.entities[name]
    (ax, ay), (bx, by) = _line_ends(line)
    sx, sy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
    n = max(abs(bx - ax), abs(by - ay))
    steps = list(range(n + 1))
    if proto.type == "electric-pole":
        spacing = max(1, math.floor(proto.raw.get("wire_reach") or 1))
        steps = sorted(set(range(0, n + 1, spacing)) | {n})
    direction = line.get("direction")
    if proto.type != "transport-belt":
        direction = None
    elif direction is None:
        direction = next((d for d, v in VECTORS.items() if v == (sx, sy)), "north")
    tiles = [(ax + sx * i, ay + sy * i) for i in steps]
    kinds = ["plain"] * len(tiles)
    ug = _underground_pipe(gd, name) if proto.type == "pipe" else None
    fwd = next((d for d, v in VECTORS.items() if v == (sx, sy)), None)
    if ug is not None and fwd is not None and line.get("underground") is not False:
        ok = [free(t) if free else True for t in tiles]
        cuts = {i for i, t in enumerate(tiles) if cut and cut(t, fwd)}
        kinds = plan_pipes(len(tiles), ok, ug[1], bool(beside and beside(tiles[0], fwd)),
                           bool(beside and beside(tiles[-1], fwd)), cuts)
    out = []
    for t, kind in zip(tiles, kinds):
        if kind == "under":
            continue
        e: dict[str, Any] = {"name": name, "x": t[0] + 0.5, "y": t[1] + 0.5, "ref": f"lines[{j}]",
                             "tile": len(out) + 1}
        if kind in ("in", "out"):
            e["name"] = ug[0]
            e["direction"] = opposite(fwd) if kind == "in" else fwd
        elif direction:
            e["direction"] = direction
        out.append(e)
    return out


def _parts(gd: GameData, plan: dict, free=None, world_beside=None, cut=None) -> list[dict]:
    """Every entity of the plan (lines expanded as build_plan expands them), snapped, with `ref`
    ("entities[i]", "lines[j]" + tile; 1-based as build_plan names them) and `tiles`. A pipe
    line's end stays a plain pipe beside a fluid holder the plan builds (or another pipe
    line), as build_plan plans it; free / world_beside / cut add what the world holds."""
    out = []
    for i, e in enumerate(plan.get("entities") or [], 1):
        d = _direction(e.get("direction"))
        x, y = snap(gd, e["name"], e["x"], e["y"], d)
        out.append({**e, "x": x, "y": y, "direction": d, "ref": f"entities[{i}]"})
    for p in out:
        p["tiles"] = footprint(gd, p)
    fluid_tiles = {t for p in out if holds_fluid(gd, p["name"]) for t in p["tiles"]}
    lines = plan.get("lines") or []
    line_tiles: dict[tuple[int, int], int] = {}
    for j, line in enumerate(lines, 1):
        if gd.entities[_line_entity(gd, line)].type == "pipe":
            (ax, ay), (bx, by) = _line_ends(line)
            sx, sy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
            for i in range(max(abs(bx - ax), abs(by - ay)) + 1):
                line_tiles[(ax + sx * i, ay + sy * i)] = j
    for j, line in enumerate(lines, 1):
        def beside(t: tuple[int, int], fwd: str, j=j) -> bool:
            vx, vy = VECTORS[turn(fwd, 1)]
            for s in (-1, 1):
                q = (t[0] + vx * s, t[1] + vy * s)
                if q in fluid_tiles or line_tiles.get(q, j) != j:
                    return True
                if world_beside and world_beside(q):
                    return True
            return False
        out.extend(_line_parts(gd, j, line, beside, free, cut))
    for p in out:
        p.setdefault("direction", "north")
        p.setdefault("tiles", footprint(gd, p))
    return out


def bbox(gd: GameData, plan: dict) -> dict | None:
    """The tile-corner rectangle {x1, y1, x2, y2} around every tile the plan covers (None for an
    empty plan)."""
    tiles = [t for p in _parts(gd, plan) for t in p["tiles"]]
    return _rect(tiles) if tiles else None


def area(gd: GameData, plan: dict) -> dict:
    """bbox, width, height, area (width x height tiles), covered (distinct tiles the plan's
    entities stand on), entities (lines expanded) and counts per entity name."""
    parts = _parts(gd, plan)
    tiles = {t for p in parts for t in p["tiles"]}
    names: dict[str, int] = {}
    for p in parts:
        names[p["name"]] = names.get(p["name"], 0) + 1
    if not tiles:
        return {"bbox": None, "width": 0, "height": 0, "area": 0, "covered": 0, "entities": 0,
                "names": {}}
    r = _rect(list(tiles))
    w, h = r["x2"] - r["x1"], r["y2"] - r["y1"]
    return {"bbox": r, "width": w, "height": h, "area": w * h, "covered": len(tiles),
            "entities": len(parts), "names": dict(sorted(names.items()))}


def _map_point(x: float, y: float, quarters: int, mirror: bool, px: float, py: float
               ) -> tuple[float, float]:
    x, y = x - px, y - py
    if mirror:
        x = -x
    for _ in range(quarters):
        x, y = -y, x
    return x + px, y + py


def _map_direction(d: str, quarters: int, mirror: bool) -> str:
    if mirror and d in ("east", "west"):
        d = opposite(d)
    return turn(d, quarters)


def transform(gd: GameData, plan: dict, dx: int = 0, dy: int = 0, rotate: int = 0,
              mirror: bool = False) -> dict:
    """Claude's plan mirrored (east <-> west, first), turned clockwise by `rotate` degrees (0, 90,
    180, 270) in place (the plan's bbox keeps its north-west corner), then moved by whole tiles
    (dx, dy). Positions are snapped first, as the game would. Directions turn with it (belts,
    inserters, drills, fluid boxes follow their direction); other keys are kept (an underground
    belt's type stays input / output). A direction is written when the entry had one or it is
    not north."""
    if rotate not in (0, 90, 180, 270):
        raise ValueError(f"rotate must be 0, 90, 180 or 270, got {rotate!r}")
    if not (isinstance(dx, int) and isinstance(dy, int)):
        raise ValueError("dx and dy must be whole tiles")
    q = rotate // 90
    box = bbox(gd, plan)
    if box is None:
        return {k: list(v) for k, v in plan.items() if k in ("entities", "lines")}
    px, py = box["x1"], box["y1"]

    def entry(e: dict, x: float, y: float, d: str | None) -> dict:
        out = {**e, "x": x, "y": y}
        if d is not None and ("direction" in e or d != "north"):
            out["direction"] = d
        return out

    ents = []
    for e in plan.get("entities") or []:
        d = _direction(e.get("direction"))
        x, y = snap(gd, e["name"], e["x"], e["y"], d)
        x, y = _map_point(x, y, q, mirror, px, py)
        ents.append(entry(e, x, y, _map_direction(d, q, mirror)))
    lines = []
    for line in plan.get("lines") or []:
        _line_entity(gd, line)
        new = dict(line)
        for k in ("from", "to"):
            t = tile_of(line[k]["x"], line[k]["y"])
            x, y = _map_point(t[0] + 0.5, t[1] + 0.5, q, mirror, px, py)
            new[k] = {"x": x, "y": y}
        if line.get("direction"):
            new["direction"] = _map_direction(_direction(line["direction"]), q, mirror)
        lines.append(new)
    out: dict[str, Any] = {}
    if "entities" in plan or not lines:
        out["entities"] = ents
    if lines or "lines" in plan:
        out["lines"] = lines
    # back in place: the turned bbox's north-west corner where it was, then the move
    nb = bbox(gd, out)
    sx, sy = px - nb["x1"] + dx, py - nb["y1"] + dy
    return _shift(out, sx, sy)


def _shift(plan: dict, dx: float, dy: float) -> dict:
    out: dict[str, Any] = {}
    if "entities" in plan:
        out["entities"] = [{**e, "x": _num(e["x"] + dx), "y": _num(e["y"] + dy)}
                           for e in plan["entities"]]
    if "lines" in plan:
        out["lines"] = [{**ln, "from": _pos(ln["from"]["x"] + dx, ln["from"]["y"] + dy),
                         "to": _pos(ln["to"]["x"] + dx, ln["to"]["y"] + dy)}
                        for ln in plan["lines"]]
    return out


def mirror_warnings(gd: GameData, plan: dict) -> list[dict]:
    """Entities a mirrored copy would get wrong: the game turns buildings but this plan format
    can't flip them, so an entity whose drop / pickup / fluid connections are not left-right
    symmetric lands somewhere else than the mirror image. {ref, name, what} per entity."""
    out = []
    for i, e in enumerate(plan.get("entities") or [], 1):
        d = _direction(e.get("direction"))
        a = where(gd, e["name"], e["x"], e["y"], d)
        b = where(gd, e["name"], -a["position"]["x"], a["position"]["y"],
                  _map_direction(d, 0, True))
        bad = []
        for key in ("pickup_tile", "drop_tile"):
            if key in a and (-a[key]["x"], a[key]["y"]) != (b[key]["x"], b[key]["y"]):
                bad.append(key.split("_")[0])
        ca = sorted((-c["target"]["x"], c["target"]["y"], c.get("flow") or "")
                    for c in a.get("fluid_connections", []))
        cb = sorted((c["target"]["x"], c["target"]["y"], c.get("flow") or "")
                    for c in b.get("fluid_connections", []))
        if ca != cb:
            bad.append("fluid connections")
        if bad:
            out.append({"ref": f"entities[{i}]", "name": e["name"], "what": bad})
    return out


def tile(gd: GameData, plan: dict, k: int, dx: int, dy: int) -> dict:
    """K copies of the plan, copy i moved by (i dx, i dy) whole tiles, i = 0 .. k-1; entities
    and lines in copy order."""
    if not isinstance(k, int) or k < 1:
        raise ValueError(f"k must be a whole number of copies, at least 1, got {k!r}")
    if not (isinstance(dx, int) and isinstance(dy, int)):
        raise ValueError("dx and dy must be whole tiles")
    out: dict[str, Any] = {}
    copies = [_shift(plan, i * dx, i * dy) for i in range(k)]
    if "entities" in plan:
        out["entities"] = [e for c in copies for e in c["entities"]]
    if "lines" in plan:
        out["lines"] = [ln for c in copies for ln in c["lines"]]
    return out


# ------------------------------------------------------------------ seams

def _occupancy(parts: list[dict]) -> dict[tuple[int, int], dict]:
    occ: dict[tuple[int, int], dict] = {}
    for p in parts:
        for t in p["tiles"]:
            occ.setdefault(t, p)
    return occ


def _label(p: dict) -> str:
    """An entry's name as build_plan gives it: entities[i], or lines[j] tile k."""
    return f"{p['ref']} tile {p['tile']}" if "tile" in p else p["ref"]


def _brief(p: dict) -> dict:
    return {"ref": _label(p), "name": p["name"], "position": _pos(p["x"], p["y"]),
            "direction": p["direction"]}


def colliding_pairs(gd: GameData, one: list[dict], two: list[dict] | None = None
                    ) -> list[tuple[dict, dict, int]]:
    """Pairs of parts that collide (the game's rule: boxes overlap), each with the number of
    footprint tiles they share; within `one` when `two` is None, else between the lists. In
    the order of the first part, then the second."""
    occ: dict[tuple[int, int], list[int]] = {}
    other = one if two is None else two
    for k, q in enumerate(other):
        for t in q["tiles"]:
            occ.setdefault(t, []).append(k)
    out = []
    for i, p in enumerate(one):
        shared: dict[int, int] = {}
        for t in p["tiles"]:
            for k in occ.get(t, ()):
                if two is None and k <= i:
                    continue
                shared[k] = shared.get(k, 0) + 1
        for k in sorted(shared):
            q = other[k]
            if boxes_collide(world_box(gd, p), world_box(gd, q)):
                out.append((p, q, shared[k]))
    return out


def _capped(lst: list, key: str) -> dict:
    out: dict[str, Any] = {key: lst[:LIST_CAP], f"{key}_count": len(lst)}
    return out


def tiles_cleanly(gd: GameData, plan: dict, dx: int, dy: int) -> dict:
    """Two copies of the plan, the second moved by (dx, dy): do they overlap, and what meets at
    the seam? Refs name the entry in its own copy (copy 1 or 2).
    - overlaps: pairs of entries of the two copies on the same tiles (tiles: how many).
    - belts: belts of one copy whose next tile holds an entity of the other copy: joins
      "straight" (same direction), "side" (side-load), "head_on", or "blocked" (not a belt).
    - gaps: belts that leave their copy's bbox heading towards the other copy and meet
      nothing (a trunk that misses its continuation).
    - poles: pole pairs across the copies within wire reach (the shorter reach), and the
      nearest pair.
    - pipes: fluid connections of one copy reaching an entity of the other: connected when that
      entity has a connection back. (Underground connections are not followed here.)
    ok: no overlaps."""
    one = _parts(gd, plan)
    two = _parts(gd, _shift(plan, dx, dy))
    for p in two:
        p["copy"] = 2
    for p in one:
        p["copy"] = 1
    occ1, occ2 = _occupancy(one), _occupancy(two)
    box1 = _rect([t for p in one for t in p["tiles"]] or [(0, 0)])
    box2 = _rect([t for p in two for t in p["tiles"]] or [(0, 0)])

    overlaps = [{"copy1": _label(a), "copy2": _label(b), "names": [a["name"], b["name"]],
                 "tiles": n} for a, b, n in colliding_pairs(gd, one, two)]

    def inside(t: tuple[int, int], box: dict) -> bool:
        return box["x1"] <= t[0] < box["x2"] and box["y1"] <= t[1] < box["y2"]

    belts, gaps = [], []
    for mine, own_occ, occ, own_box, toward in ((one, occ1, occ2, box1, 1),
                                                (two, occ2, occ1, box2, -1)):
        for p in mine:
            proto = gd.entities[p["name"]]
            if proto.type not in BELT_TYPES or p.get("type") == "input":
                continue
            vx, vy = VECTORS[p["direction"]]
            for t in p["tiles"]:
                n = (t[0] + vx, t[1] + vy)
                if n in p["tiles"]:
                    continue
                q = occ.get(n)
                if q is None:
                    if (not inside(n, own_box) and own_occ.get(n) is None
                            and (vx * dx + vy * dy) * toward > 0):
                        gaps.append({"copy": p["copy"], **_brief(p), "next": tile_centre(n)})
                    continue
                qtype = gd.entities[q["name"]].type
                if qtype not in BELT_TYPES:
                    join = "blocked"
                elif q["direction"] == p["direction"]:
                    join = "straight"
                elif q["direction"] == opposite(p["direction"]):
                    join = "head_on"
                else:
                    join = "side"
                belts.append({"copy": p["copy"], **_brief(p),
                              "meets": {"copy": q["copy"], **_brief(q)}, "join": join})

    poles_in_reach, nearest = 0, None
    poles1 = [p for p in one if gd.entities[p["name"]].type == "electric-pole"]
    poles2 = [p for p in two if gd.entities[p["name"]].type == "electric-pole"]
    for a in poles1:
        for b in poles2:
            dist = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            reach = min(gd.entities[a["name"]].raw.get("wire_reach") or 0,
                        gd.entities[b["name"]].raw.get("wire_reach") or 0)
            if dist <= reach + EPS:
                poles_in_reach += 1
            if nearest is None or dist < nearest["distance"] - EPS:
                nearest = {"copy1": a["ref"], "copy2": b["ref"], "distance": round(dist, 3),
                           "reach": reach, "in_reach": dist <= reach + EPS}

    pipes = []
    conns: dict[str, list[dict]] = {}

    def connections(p: dict) -> list[dict]:
        key = f"{p['copy']}:{p['ref']}:{p['x']}:{p['y']}"
        if key not in conns:
            conns[key] = [c for c in fluid_connections(gd, p["name"], p["x"], p["y"],
                                                       p["direction"])
                          if c["type"] == "normal"]
        return conns[key]

    for mine, occ in ((one, occ2), (two, occ1)):
        for p in mine:
            for c in connections(p):
                t = tile_of(c["target"]["x"], c["target"]["y"])
                q = occ.get(t)
                if q is None:
                    continue
                back = any(tile_of(c2["target"]["x"], c2["target"]["y"]) ==
                           tile_of(c["position"]["x"], c["position"]["y"])
                           for c2 in connections(q))
                pipes.append({"copy": p["copy"], **_brief(p),
                              "meets": {"copy": q["copy"], **_brief(q)}, "connected": back})

    report: dict[str, Any] = {"ok": not overlaps, "dx": dx, "dy": dy}
    report.update(_capped(overlaps, "overlaps"))
    report.update(_capped(belts, "belts"))
    report.update(_capped(gaps, "gaps"))
    report["poles"] = {"pairs_in_reach": poles_in_reach, "nearest": nearest}
    report.update(_capped(pipes, "pipes"))
    return report
