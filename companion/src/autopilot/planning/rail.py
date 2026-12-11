"""A rail route between two points Claude chose, as a plan for build_plan. Pure and deterministic:
GameData, the two ends, and the world around them (ap_tiles as GameClient.tiles merges it) in, a
plan of only that rail out. It never picks the ends (the player's No templates rule).

The geometry is the game's own, measured on 2.1.25 (create_entity of each piece in every
direction, LuaEntity.get_rail_end): a rail piece has two ENDS, each a point and an outward
direction (0-15: north = 0, 4 = east, 8 = south, 12 = west, 2 = northeast, ...). Two pieces
connect when they have an end at the same point with opposite directions (d and d + 8). The table
below is every piece the rail planner's item places in every shape: its ends relative to the
piece's position (straight-rail, curved-rail-a / -b, half-diagonal-rail), and the 2-tile grid
phase its position lies on (the mod's rails.lua snaps the same way).

rail_line(gd, start, goal, world=None, avoid=None, margin=MARGIN)
  start / goal: {x, y, direction}. The track starts at a rail end at start (heading direction) and
  ends at a rail end at goal (the track then heads on in goal.direction; default: start's).
  Directions: the 16 names (north, northnortheast, northeast, ...). x, y snap to the nearest point
  that is a rail end for that heading; the result says which.
The search: A* over (end point, heading) states; a move is one piece placed on the frontier end.
Costs: the piece's length (the distance between its ends); +CURVE per curved-rail piece, +HALF per
half-diagonal piece (so straight runs and few turns win); +OBSTACLE per tile of a tree or rock.
Never on: water, cliffs, uncharted ground, buildings (existing rails do not count: a line may
start from the end of one), the search box's outside. A piece's tiles are those within the
rail's half width of its centre line (a sampled Bezier for the curves): a sound approximation;
the game's own check decides at each build (build_plan stops at the first piece that does not fit).

Result: {plan: {entities}, items: {rail: n}, length, pieces, curves, start, end (the point and
heading to continue from), obstacles?, note?} or {error: no_route | bad_end, detail, blocked}.
"""
from __future__ import annotations

import heapq
import itertools
import math
from typing import Any

from autopilot.planning import geometry as g
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData

MARGIN = 20
MAX_SIDE = 300
MAX_EXPANSIONS = 300_000
CURVE = 4.0
HALF = 2.0
OBSTACLE = 3.0
BUILD_PLAN_CAP = 300
BLOCKED_CAP = 12
HALF_WIDTH = 0.75  # rail collision box half width 0.7, plus a little
SAMPLES = 10

NAMES = ("north", "northnortheast", "northeast", "eastnortheast", "east", "eastsoutheast",
         "southeast", "southsoutheast", "south", "southsouthwest", "southwest", "westsouthwest",
         "west", "westnorthwest", "northwest", "northnorthwest")

# name, direction, (dx, dy, d) of one end, (dx, dy, d) of the other: relative to the piece's
# position (measured 2.1.25). Only one entry per shape.
_PIECES = [
    ("straight-rail", 0, (0, -1, 0), (0, 1, 8)),
    ("straight-rail", 2, (-1, 1, 10), (1, -1, 2)),
    ("straight-rail", 4, (1, 0, 4), (-1, 0, 12)),
    ("straight-rail", 6, (-1, -1, 14), (1, 1, 6)),
    ("curved-rail-a", 0, (0, 2, 8), (-1, -3, 15)),
    ("curved-rail-a", 2, (0, 2, 8), (1, -3, 1)),
    ("curved-rail-a", 4, (-2, 0, 12), (3, -1, 3)),
    ("curved-rail-a", 6, (-2, 0, 12), (3, 1, 5)),
    ("curved-rail-a", 8, (0, -2, 0), (1, 3, 7)),
    ("curved-rail-a", 10, (0, -2, 0), (-1, 3, 9)),
    ("curved-rail-a", 12, (2, 0, 4), (-3, 1, 11)),
    ("curved-rail-a", 14, (2, 0, 4), (-3, -1, 13)),
    ("curved-rail-b", 0, (1, 2, 7), (-2, -2, 14)),
    ("curved-rail-b", 2, (-1, 2, 9), (2, -2, 2)),
    ("curved-rail-b", 4, (-2, 1, 11), (2, -2, 2)),
    ("curved-rail-b", 6, (-2, -1, 13), (2, 2, 6)),
    ("curved-rail-b", 8, (-1, -2, 15), (2, 2, 6)),
    ("curved-rail-b", 10, (1, -2, 1), (-2, 2, 10)),
    ("curved-rail-b", 12, (2, -1, 3), (-2, 2, 10)),
    ("curved-rail-b", 14, (2, 1, 5), (-2, -2, 14)),
    ("half-diagonal-rail", 0, (1, 2, 7), (-1, -2, 15)),
    ("half-diagonal-rail", 2, (-1, 2, 9), (1, -2, 1)),
    ("half-diagonal-rail", 4, (-2, 1, 11), (2, -1, 3)),
    ("half-diagonal-rail", 6, (-2, -1, 13), (2, 1, 5)),
]


class RailError(ValueError):
    pass


def _phase(name: str, d: int) -> tuple[int, int]:
    """The 2-tile grid phase of a piece's position (the mod's rails.phase)."""
    d = (d - d % 2) % 16
    if name == "straight-rail":
        return (1, 1) if d % 4 == 0 else (0, 0)
    if name == "curved-rail-a":
        return (1, 0) if d in (0, 2, 8, 10) else (0, 1)
    return (1, 1)


def _vec(d: int) -> tuple[float, float]:
    a = d * math.pi / 8
    return math.sin(a), -math.cos(a)


class _Piece:
    __slots__ = ("name", "d", "ends", "phase", "cost", "tiles")

    def __init__(self, name, d, e1, e2):
        self.name, self.d, self.ends = name, d, (e1, e2)
        self.phase = _phase(name, d)
        chord = math.hypot(e1[0] - e2[0], e1[1] - e2[1])
        self.cost = chord + (CURVE if name.startswith("curved") else
                             HALF if name == "half-diagonal-rail" else 0.0)
        self.tiles = _offsets(e1, e2)


def _offsets(a, b) -> list[tuple[int, int]]:
    """Tile offsets (from the piece's position) the piece's centre line is within HALF_WIDTH of."""
    ax, ay, ad = a
    bx, by, bd = b
    ux, uy = _vec(ad)
    wx, wy = _vec(bd)
    # tangents point inward: a - t*u == b - s*w
    pts = []
    c = None
    if abs(ux * wy - uy * wx) > 1e-6:
        # a - t u = b - s w  ->  t u - s w = a - b
        rx, ry = ax - bx, ay - by
        den = ux * (-wy) - uy * (-wx)
        t = (rx * (-wy) - ry * (-wx)) / den
        c = (ax - t * ux, ay - t * uy)
    for i in range(SAMPLES + 1):
        s = i / SAMPLES
        if c is None:
            pts.append((ax + (bx - ax) * s, ay + (by - ay) * s))
        else:
            pts.append(((1 - s) ** 2 * ax + 2 * s * (1 - s) * c[0] + s * s * bx,
                        (1 - s) ** 2 * ay + 2 * s * (1 - s) * c[1] + s * s * by))
    out: set[tuple[int, int]] = set()
    for px, py in pts:
        for tx in range(math.floor(px - HALF_WIDTH), math.floor(px + HALF_WIDTH) + 1):
            for ty in range(math.floor(py - HALF_WIDTH), math.floor(py + HALF_WIDTH) + 1):
                dx = max(tx - px, 0, px - (tx + 1))
                dy = max(ty - py, 0, py - (ty + 1))
                if math.hypot(dx, dy) < HALF_WIDTH:
                    out.add((tx, ty))
    return sorted(out)


PIECES = [_Piece(n, d, e1, e2) for n, d, e1, e2 in _PIECES]
# attach[d]: (piece, which end is on the frontier) for ends whose direction is d
ATTACH: dict[int, list[tuple[_Piece, int]]] = {}
for _p in PIECES:
    for _i in (0, 1):
        ATTACH.setdefault(_p.ends[_i][2], []).append((_p, _i))
# the grid phase of a rail end point, per heading
END_PHASES: dict[int, set[tuple[int, int]]] = {}
for _p in PIECES:
    for _e in _p.ends:
        END_PHASES.setdefault(_e[2], set()).add(((_p.phase[0] + _e[0]) % 2,
                                                 (_p.phase[1] + _e[1]) % 2))


def _direction(p: Any, what: str, default: int | None = None) -> int:
    d = p.get("direction")
    if d is None:
        if default is None:
            raise RailError(f"{what}.direction is required (one of {', '.join(NAMES)})")
        return default
    if d not in NAMES:
        raise RailError(f"{what}.direction must be one of {', '.join(NAMES)}, got {d!r}")
    return NAMES.index(d)


def _point(p: Any, what: str) -> tuple[float, float]:
    if not isinstance(p, dict) or not all(isinstance(p.get(k), (int, float)) and
                                          not isinstance(p.get(k), bool) for k in ("x", "y")):
        raise RailError(f"{what} must be {{x, y, direction}} with numbers, got {p!r}")
    return float(p["x"]), float(p["y"])


def snap_end(x: float, y: float, d: int) -> tuple[int, int]:
    """The nearest point that is a rail end for heading d."""
    best = None
    for px, py in END_PHASES[d]:
        cx = px + 2 * math.floor((x - px) / 2 + 0.5)
        cy = py + 2 * math.floor((y - py) / 2 + 0.5)
        key = ((cx - x) ** 2 + (cy - y) ** 2, cx, cy)
        if best is None or key < best:
            best = key
    return best[1], best[2]


class _Ground:
    def __init__(self, gd: GameData, world: dict | None, avoid: dict | None,
                 box: tuple[int, int, int, int]):
        self.box = box
        self.w = v._World(gd, world)
        rep = v._Report()
        parts = list(self.w.parts)
        if avoid:
            parts += v._plan_parts(gd, avoid, self.w, rep)
        self.occ: dict[tuple[int, int], str] = {}
        for p in parts:
            if gd.entities[p["name"]].type in ("straight-rail", "curved-rail-a", "curved-rail-b",
                                               "half-diagonal-rail"):
                continue
            for t in p["tiles"]:
                self.occ.setdefault(t, p["name"])
        self.cliff_tiles: set[tuple[int, int]] = set()
        for cx, cy in self.w.cliffs:
            for tx in range(math.floor(cx - v.CLIFF_HALF), math.ceil(cx + v.CLIFF_HALF)):
                for ty in range(math.floor(cy - v.CLIFF_HALF), math.ceil(cy + v.CLIFF_HALF)):
                    self.cliff_tiles.add((tx, ty))
        self._cache: dict[tuple[int, int], str | None] = {}

    def why(self, t: tuple[int, int]) -> str | None:
        if t in self._cache:
            return self._cache[t]
        x1, y1, x2, y2 = self.box
        r = None
        if not (x1 <= t[0] < x2 and y1 <= t[1] < y2):
            r = "outside"
        elif self.w.given and not self.w.known(t):
            r = "uncharted"
        elif t in self.w.water:
            r = "water"
        elif t in self.cliff_tiles:
            r = "cliff"
        elif t in self.occ:
            r = self.occ[t]
        self._cache[t] = r
        return r

    def obstacle(self, t: tuple[int, int]) -> str | None:
        return self.w.obstacles.get(t)


def rail_line(gd: GameData, start: dict, goal: dict, world: dict | None = None,
              avoid: dict | None = None, margin: int = MARGIN) -> dict:
    """See the module docstring."""
    sd = _direction(start, "start")
    sx, sy = _point(start, "start")
    gdir = _direction(goal, "goal", sd)
    tx, ty = _point(goal, "goal")
    s = snap_end(sx, sy, sd)
    t = snap_end(tx, ty, gdir)
    margin = max(0, int(margin))
    box = (math.floor(min(s[0], t[0])) - margin, math.floor(min(s[1], t[1])) - margin,
           math.floor(max(s[0], t[0])) + margin + 1, math.floor(max(s[1], t[1])) + margin + 1)
    if box[2] - box[0] > MAX_SIDE or box[3] - box[1] > MAX_SIDE:
        raise RailError(f"start and goal (with the {margin}-tile margin) span {box[2] - box[0]} x "
                        f"{box[3] - box[1]} tiles; at most {MAX_SIDE} per side: lay it in parts "
                        "(the result's end is where the next part starts)")
    ground = _Ground(gd, world, avoid, box)
    found = _search(ground, (s[0], s[1], sd), (t[0], t[1], gdir))
    if isinstance(found, dict):
        return found
    return _result(ground, found, s, sd, t, gdir)


def _search(ground: _Ground, start, goal):
    counter = itertools.count()
    best = {start: 0.0}
    came: dict[tuple, tuple] = {}
    gx, gy = goal[0], goal[1]
    heap = [(math.hypot(start[0] - gx, start[1] - gy), 0.0, next(counter), start)]
    blocked: dict[tuple[int, int], str] = {}
    expansions = 0
    while heap:
        _, cost, _, state = heapq.heappop(heap)
        if state == goal:
            out = []
            while state in came:
                prev, piece, pos = came[state]
                out.append((piece, pos))
                state = prev
            out.reverse()
            return out
        if cost > best.get(state, float("inf")) + 1e-9:
            continue
        expansions += 1
        if expansions > MAX_EXPANSIONS:
            break
        x, y, d = state
        for piece, i in ATTACH.get((d + 8) % 16, ()):
            a = piece.ends[i]
            b = piece.ends[1 - i]
            px, py = x - a[0], y - a[1]
            if (px % 2, py % 2) != piece.phase:
                continue
            step = piece.cost
            bad = None
            for ox, oy in piece.tiles:
                tile = (px + ox, py + oy)
                why = ground.why(tile)
                if why is not None:
                    bad = (tile, why)
                    break
                if ground.obstacle(tile):
                    step += OBSTACLE
            if bad is not None:
                blocked.setdefault(bad[0], bad[1])
                continue
            nxt = (px + b[0], py + b[1], b[2])
            c = cost + step
            if c < best.get(nxt, float("inf")) - 1e-9:
                best[nxt] = c
                came[nxt] = (state, piece, (px, py))
                heapq.heappush(heap, (c + math.hypot(nxt[0] - gx, nxt[1] - gy), c,
                                      next(counter), nxt))
    reasons = [(t_, w) for t_, w in blocked.items() if w != "outside"]
    reasons.sort(key=lambda tw: (abs(tw[0][0] - gx) + abs(tw[0][1] - gy), tw[0]))
    by_what: dict[str, int] = {}
    for _, w in reasons:
        by_what[w] = by_what.get(w, 0) + 1
    return {"error": "no_route",
            "detail": "no rail between start and goal inside the "
                      f"{ground.box[2] - ground.box[0]} x {ground.box[3] - ground.box[1]} tiles "
                      "searched around them" + (" (search cap reached)" if expansions >
                                                MAX_EXPANSIONS else "")
                      + ": what stops it is listed in blocked, nearest the goal first.",
            "blocked": [{"tile": g.tile_centre(t_), "by": w} for t_, w in reasons[:BLOCKED_CAP]],
            "blocked_count": len(reasons),
            "blocked_by": dict(sorted(by_what.items(), key=lambda kv: (-kv[1], kv[0]))[:8])}


def _result(ground: _Ground, found: list, s, sd: int, t, gdir: int) -> dict:
    entities = []
    length = 0.0
    curves = 0
    on_obstacles: list[tuple[int, int]] = []
    for piece, (px, py) in found:
        entities.append({"name": piece.name, "x": px, "y": py, "direction": NAMES[piece.d]})
        a, b = piece.ends
        length += math.hypot(a[0] - b[0], a[1] - b[1])
        if piece.name != "straight-rail":
            curves += 1
        for ox, oy in piece.tiles:
            tile = (px + ox, py + oy)
            if ground.obstacle(tile) and tile not in on_obstacles:
                on_obstacles.append(tile)
    out: dict[str, Any] = {
        "plan": {"entities": entities}, "items": {"rail": len(entities)},
        "length": round(length, 1), "pieces": len(entities), "curves": curves,
        "start": {"x": s[0], "y": s[1], "direction": NAMES[sd]},
        "end": {"x": t[0], "y": t[1], "direction": NAMES[gdir]}}
    if len(entities) > BUILD_PLAN_CAP:
        out["note"] = (f"{len(entities)} pieces: build_plan takes at most {BUILD_PLAN_CAP} per "
                       "call: send it in parts.")
    if on_obstacles:
        names = sorted({ground.obstacle(t_) for t_ in on_obstacles})
        out["obstacles"] = {"count": len(on_obstacles), "names": names,
                            "tiles": [g.tile_centre(t_) for t_ in on_obstacles[:10]],
                            "note": "trees or rocks stand where the rail goes: mine them first "
                                    "(mine_area)."}
    return out
