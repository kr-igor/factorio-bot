"""Belt and pipe routes between two points Claude chose. Pure and deterministic: GameData, the
two ends, the world around them (ap_tiles as GameClient.tiles merges it) and optionally Claude's
own plan to keep clear of in, a plan (build_plan's format) of only that route out.

It never picks the ends, and returns nothing but the route between them (the player's No
templates rule): the design is Claude's.

route(gd, kind, start, goal, world=None, avoid=None, tier=None, ore="avoid", margin=MARGIN)
  kind: "belt" or "pipe". start / goal: {x, y, direction?}: the first and the last tile of the
  route, and the way items / fluid move on that tile (start: towards the route's next tile;
  goal: out of the route, into whatever it feeds). A pipe route's start with a direction is fed
  from the tile behind it, its goal feeds the tile ahead; without a direction the end is a plain
  pipe (it connects on every side). tier: the belt (default transport-belt; its underground belt
  by name: underground-belt, fast-underground-belt, ...) or the pipe (pipe; pairs of
  pipe-to-ground).

The search: A* on the tile grid inside the box around start and goal, `margin` tiles wide.
A state is (the tile the next piece goes on, the way items arrive there). Pieces:
  belt:  a transport belt facing ahead, left or right of the way items arrive (a turn);
         an underground pair: an input on this tile facing the way items arrive and its output
         1 to max_underground_distance tiles ahead (measured 2.1.25: distance 1-5, at most 4
         tiles between), over anything but uncharted ground and another underground belt of the
         same name lying along that line (it would take the pair: measured).
  pipe:  a plain pipe (fluid leaves it any way but back);
         a pipe-to-ground pair: an entrance on this tile (its open side towards the piece
         before), its exit 1 to max distance tiles ahead (2.1.25: 10, 9 between), over anything
         but uncharted ground and a pipe-to-ground lying along that line (it would take the
         connection: measured with place_line).
Costs (whole route = sum; lower is better):
  belt: 1 per belt, +0.25 per turn, 5 per underground belt (a pair = 10: belts go under only
        to cross something or where going round is clearly longer; in plates an underground
        belt costs about six belts: 5 plates + 2.5 belts of 1.5 plates each);
  pipe: 1 per pipe-to-ground, 1.5 per plain pipe, +0.1 per turn (the player's rule: pipes go
        underground wherever a pair fits; a corner or a one-tile gap is a plain pipe);
  +2 per tree or rock on a tile a piece stands on (to mine first; listed in `obstacles`).
Never on: water, cliffs, uncharted ground (unknown, never free), the box's outside, anything
built or in `avoid` (by the game's collision rule), a tile another belt runs into (it would mix
items in; the start excepted), for a plain pipe a tile a foreign fluid connection points at (it
would join that fluid; the ends excepted), and with ore="avoid" (default) ore under the mining
area of a drill in `avoid` (without a world: that whole area; ore="allow" to run a belt there).

A belt goal may instead join an existing belt: goal {join: {x, y} (a tile of a plain transport belt
of the world), lane: "left" | "right"} (left / right looking along the joined belt). A side-load
fills only the lane nearest the joining belt, so the route's last tile is the joined belt's
neighbour on that side, facing it (join_goal). The joined belt must be straight: some belt runs
into it from behind (else a belt joining its side turns it into a curve, which keeps both lanes
instead). The result then carries `joins` {at, lane, direction}.

Result: {plan: {entities, lines?} in build_plan's format (underground belts with their type;
straight runs of three or more plain belts or pipes as lines; build in any order), items (what
to hold), length (tiles from start to goal), pieces, pairs, turns, obstacles?, note? (more
pieces than one build_plan call takes), check
(validate's verdict on the route against the world and `avoid`: ok, errors, warnings, counts)}
or {error: no_route | bad_end, detail, blocked: [what stops it, nearest the goal first]}.
"""
from __future__ import annotations

import heapq
import itertools
from typing import Any

from autopilot.planning import geometry as g
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData

MARGIN = 16  # tiles around the box of start and goal the search may use
MAX_SIDE = 300  # tiles per side of the search box
MAX_EXPANSIONS = 400_000

BELT_COST = 1.0
BELT_TURN = 0.25
BELT_UNDERGROUND = 5.0  # per underground belt
PIPE_UNDERGROUND = 1.0  # per pipe-to-ground
PIPE_PLAIN = 1.5
PIPE_TURN = 0.1
OBSTACLE_COST = 2.0
BUILD_PLAN_CAP = 300  # build_plan's entries per call, lines expanded
LINE_MIN = 3  # straight runs of plain pieces this long or longer become lines
BLOCKED_CAP = 12


class RouteError(ValueError):
    pass


# ------------------------------------------------------------------ the pieces' names

def _names(gd: GameData, kind: str, tier: str | None) -> tuple[str, str, int]:
    """(surface piece, underground piece, max distance entrance to exit)."""
    if kind == "belt":
        surface = tier or "transport-belt"
        if surface not in gd.entities or gd.entities[surface].type != "transport-belt":
            raise RouteError(f"tier must be a transport belt (e.g. transport-belt), got "
                             f"{surface!r}")
        under = surface.replace("transport-belt", "underground-belt")
        if under not in gd.entities or gd.entities[under].type != "underground-belt":
            raise RouteError(f"no underground belt for {surface}")
        dist = int(gd.entities[under].raw.get("max_underground_distance") or 0)
    elif kind == "pipe":
        surface = tier or "pipe"
        if surface != "pipe" or surface not in gd.entities:
            raise RouteError(f"tier for a pipe route must be pipe, got {surface!r}")
        ug = g._underground_pipe(gd, surface)
        if ug is None:
            raise RouteError("no pipe-to-ground in the game data")
        under, dist = ug[0], ug[1] - 1
    else:
        raise RouteError(f"kind must be belt or pipe, got {kind!r}")
    return surface, under, dist


def _item_for(gd: GameData, name: str) -> str:
    if name in gd.items and gd.items[name].place_result == name:
        return name
    for it in sorted(gd.items):
        if gd.items[it].place_result == name:
            return it
    return name


def _end(p: Any, what: str) -> tuple[tuple[int, int], str | None]:
    if not isinstance(p, dict) or not all(isinstance(p.get(k), (int, float)) and
                                          not isinstance(p.get(k), bool) for k in ("x", "y")):
        raise RouteError(f"{what} must be {{x, y, direction?}} with numbers, got {p!r}")
    d = p.get("direction")
    if d is not None and d not in g.DIRECTIONS:
        raise RouteError(f"{what}.direction must be one of {', '.join(g.DIRECTIONS)}, got {d!r}")
    return g.tile_of(float(p["x"]), float(p["y"])), d


def join_goal(gd: GameData, goal: dict, world: dict | None) -> tuple[dict, dict]:
    """The goal {x, y, direction} that side-loads onto goal["join"]'s `lane`, and the joins
    fact {at, lane, direction}. RouteError when it can't be."""
    j, lane = goal.get("join"), goal.get("lane")
    if lane not in ("left", "right"):
        raise RouteError(f"goal.lane must be left or right (looking along the joined belt), got "
                         f"{lane!r}")
    if not isinstance(j, dict) or not all(isinstance(j.get(k), (int, float)) and
                                          not isinstance(j.get(k), bool) for k in ("x", "y")):
        raise RouteError(f"goal.join must be {{x, y}} of a belt, got {j!r}")
    t = g.tile_of(float(j["x"]), float(j["y"]))
    w = v._World(gd, world)
    target = next((p for p in w.parts if t in p["tiles"] and
                   v._type(gd, p) in g.BELT_TYPES), None)
    if target is None:
        raise RouteError(f"no belt at ({t[0] + 0.5}, {t[1] + 0.5}) to join")
    if v._type(gd, target) != "transport-belt":
        raise RouteError(f"goal.join is a {target['name']}: a side-load is planned only onto a "
                         "plain transport belt")
    d = target["direction"]
    behind = _add(t, d, -1)
    fed_straight = False
    for p in w.parts:
        if behind in p["tiles"] and v._type(gd, p) in g.BELT_TYPES and p["direction"] == d and \
                not (v._type(gd, p) == "underground-belt" and p.get("type") == "input"):
            fed_straight = True
    side = g.turn(d, 3) if lane == "left" else g.turn(d, 1)   # where the joining belt stands
    other = _add(t, g.turn(d, 1) if lane == "left" else g.turn(d, 3))
    other_side_load = any(other in p["tiles"] and v._type(gd, p) in g.BELT_TYPES and
                          p["direction"] == g.turn(d, 3 if lane == "left" else 1)
                          for p in w.parts)
    if not fed_straight and not other_side_load:
        raise RouteError(f"the belt at ({t[0] + 0.5}, {t[1] + 0.5}) has no belt running into it "
                         f"from behind: a belt joining its {side} side would turn it into a "
                         "curve (both lanes kept), not a side-load. Join a belt further along "
                         "its line.")
    last = _add(t, side)
    facing = g.opposite(side)
    return ({"x": last[0] + 0.5, "y": last[1] + 0.5, "direction": facing},
            {"at": g.tile_centre(t), "lane": lane, "direction": d, "from": side})


def _add(t: tuple[int, int], d: str, k: int = 1) -> tuple[int, int]:
    vx, vy = g.VECTORS[d]
    return t[0] + vx * k, t[1] + vy * k


def _dist(a: tuple[int, int], b: tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


# ------------------------------------------------------------------ the ground

class _Ground:
    """What each tile allows, from the world and the plan to avoid."""

    def __init__(self, gd: GameData, kind: str, surface: str, under: str, world: dict | None,
                 avoid: dict | None, ore: str, box: tuple[int, int, int, int],
                 ends: set[tuple[int, int]], start: tuple[int, int]):
        self.gd, self.kind, self.surface, self.under = gd, kind, surface, under
        self.box, self.ends, self.start = box, ends, start
        rep = v._Report()
        self.w = v._World(gd, world)
        self.avoid_parts = v._plan_parts(gd, avoid, self.w, rep) if avoid else []
        parts = self.w.parts + self.avoid_parts
        self.parts = parts
        self.occ: dict[tuple[int, int], list[dict]] = {}
        for p in parts:
            for t in p["tiles"]:
                self.occ.setdefault(t, []).append(p)
        belts = [p for p in parts if v._type(gd, p) in g.BELT_TYPES]
        v.ug_types(gd, belts)
        # tiles some belt runs into (an underground input runs under, not into its next tile)
        self.fed: dict[tuple[int, int], dict] = {}
        for p in belts:
            if v._type(gd, p) == "underground-belt" and p.get("ug") == "input":
                continue
            for t in p["tiles"]:
                n = _add(t, p["direction"])
                if n not in p["tiles"]:
                    self.fed.setdefault(n, p)
        # tiles a foreign fluid connection points at (a plain pipe there joins that fluid)
        self.wet: dict[tuple[int, int], dict] = {}
        self.ptg_along: dict[tuple[int, int], set[str]] = {}
        self.ug_along: dict[tuple[int, int], set[str]] = {}
        for p in parts:
            typ = v._type(gd, p)
            if g.holds_fluid(gd, p["name"]):
                for c in g.fluid_connections(gd, p["name"], p["x"], p["y"], p["direction"]):
                    if c["type"] == "normal":
                        self.wet.setdefault(g.tile_of(c["target"]["x"], c["target"]["y"]), p)
            if p["name"] == "pipe-to-ground":
                axis = "h" if p["direction"] in ("east", "west") else "v"
                self.ptg_along.setdefault(g.tile_of(p["x"], p["y"]), set()).add(axis)
            if typ == "underground-belt" and p["name"] == under:
                axis = "h" if p["direction"] in ("east", "west") else "v"
                self.ug_along.setdefault(g.tile_of(p["x"], p["y"]), set()).add(axis)
        # ore under the mining areas of the drills Claude plans
        self.ore_blocked: set[tuple[int, int]] = set()
        if ore == "avoid":
            for p in self.avoid_parts:
                if v._type(gd, p) != "mining-drill":
                    continue
                a = g.where(gd, p["name"], p["x"], p["y"], p["direction"]).get("mining_area")
                if not a:
                    continue
                for y in range(a["y1"], a["y2"]):
                    for x in range(a["x1"], a["x2"]):
                        if not self.w.given or (x, y) in self.w.ore:
                            self.ore_blocked.add((x, y))
        self._cache: dict[tuple, str | None] = {}

    def inside(self, t: tuple[int, int]) -> bool:
        x1, y1, x2, y2 = self.box
        return x1 <= t[0] < x2 and y1 <= t[1] < y2

    def known(self, t: tuple[int, int]) -> bool:
        return not self.w.given or self.w.known(t)

    def under_ok(self, t: tuple[int, int], axis: str) -> str | None:
        """Why an underground can't run under tile t along axis ("h" / "v"), or None."""
        if not self.inside(t):
            return "outside"
        if not self.known(t):
            return "uncharted"
        along = (self.ug_along if self.kind == "belt" else self.ptg_along).get(t)
        if along and axis in along:
            return self.under
        return None

    def surface_why(self, t: tuple[int, int], name: str, plain_pipe: bool = False) -> str | None:
        """Why a piece `name` can't stand on tile t, or None."""
        key = (t, name, plain_pipe)
        if key in self._cache:
            return self._cache[key]
        why = self._surface_why(t, name, plain_pipe)
        self._cache[key] = why
        return why

    def _surface_why(self, t, name, plain_pipe) -> str | None:
        if not self.inside(t):
            return "outside"
        if not self.known(t):
            return "uncharted"
        if t in self.w.water:
            return "water"
        probe = {"name": name, "x": t[0] + 0.5, "y": t[1] + 0.5, "direction": "north"}
        for q in self.occ.get(t, ()):
            if g.collide(self.gd, probe, q):
                return q["name"]
        box = g.world_box(self.gd, probe)
        for cx, cy in self.w.cliffs:
            if g.boxes_collide(box, (cx - v.CLIFF_HALF, cy - v.CLIFF_HALF, cx + v.CLIFF_HALF,
                                     cy + v.CLIFF_HALF)):
                return "cliff"
        if t in self.ore_blocked and t not in self.ends:
            return "ore under a planned drill"
        if self.kind == "belt" and t in self.fed and t != self.start:
            return f"{self.fed[t]['name']} running into it"
        if plain_pipe and t in self.wet and t not in self.ends:
            return f"{self.wet[t]['name']}'s fluid connection"
        return None

    def obstacle(self, t: tuple[int, int]) -> str | None:
        return self.w.obstacles.get(t)


# ------------------------------------------------------------------ the search

_TURNS = {d: (d, g.turn(d, 3), g.turn(d, 1)) for d in g.DIRECTIONS}  # ahead, left, right


def route(gd: GameData, kind: str, start: dict, goal: dict, world: dict | None = None,
          avoid: dict | None = None, tier: str | None = None, ore: str = "avoid",
          margin: int = MARGIN) -> dict:
    """See the module docstring."""
    surface, under, reach = _names(gd, kind, tier)
    if ore not in ("avoid", "allow"):
        raise RouteError(f"ore must be avoid or allow, got {ore!r}")
    joins = None
    if isinstance(goal, dict) and "join" in goal:
        if kind != "belt":
            raise RouteError("goal.join is for belt routes")
        goal, joins = join_goal(gd, goal, world)
    s, sd = _end(start, "start")
    t_goal, gdir = _end(goal, "goal")
    margin = max(0, int(margin))
    box = (min(s[0], t_goal[0]) - margin, min(s[1], t_goal[1]) - margin,
           max(s[0], t_goal[0]) + margin + 1, max(s[1], t_goal[1]) + margin + 1)
    if box[2] - box[0] > MAX_SIDE or box[3] - box[1] > MAX_SIDE:
        raise RouteError(f"start and goal (with the {margin}-tile margin) span "
                         f"{box[2] - box[0]} x {box[3] - box[1]} tiles; at most {MAX_SIDE} "
                         "per side: route it in parts")
    ground = _Ground(gd, kind, surface, under, world, avoid, ore, box, {s, t_goal}, s)
    continued_from = None
    start_in = None
    if kind == "belt" and s != t_goal:
        belts_at_s = [q for q in ground.occ.get(s, ()) if v._type(gd, q) in g.BELT_TYPES]
        if belts_at_s:
            existing = belts_at_s[0]
            if v._type(gd, existing) == "underground-belt" and existing.get("ug") == "input":
                return {"error": "bad_end",
                        "detail": f"the start tile ({s[0] + 0.5}, {s[1] + 0.5}) holds an "
                                  "underground-belt input (going underground); start from its "
                                  "output end instead."}
            edir = existing["direction"]
            if sd is not None and sd != edir:
                return {"error": "bad_end",
                        "detail": f"the start tile ({s[0] + 0.5}, {s[1] + 0.5}) already holds a "
                                  f"{existing['name']} facing {edir}, not {sd}. Omit direction or "
                                  f"pass direction=\"{edir}\" to continue from it, or configure "
                                  f"it to turn."}
            continued_from = g.tile_centre(s)
            s = _add(s, edir)
            sd = sd or edir
            start_in = edir
            ground.box = (min(box[0], s[0]), min(box[1], s[1]),
                          max(box[2], s[0] + 1), max(box[3], s[1] + 1))
            ground.ends = {s, t_goal}
            ground.start = s
            ground._cache.clear()
    for t, what in ((s, "start"), (t_goal, "goal")):
        plain = kind == "pipe"
        why = ground.surface_why(t, surface, plain)
        if why is not None and (kind == "belt" or ground.surface_why(t, under) is not None):
            detail = f"the {what} tile ({t[0] + 0.5}, {t[1] + 0.5}) can't hold the route: {why}."
            if what == "start" and continued_from is not None:
                detail = (f"the tile ({t[0] + 0.5}, {t[1] + 0.5}) ahead of the existing belt at "
                          f"({continued_from['x']}, {continued_from['y']}) can't hold the route: "
                          f"{why}.")
            if kind == "belt" and what == "goal" and why in gd.entities and \
                    gd.entities[why].type in g.BELT_TYPES:
                detail += (" To feed that belt, give goal {join: {x, y} of it, lane: left | "
                           "right}: the route then ends beside it, side-loading that lane.")
            return {"error": "bad_end", "detail": detail}
    found = _search(gd, kind, ground, s, sd, t_goal, gdir, surface, under, reach, start_in)
    if isinstance(found, dict):
        return found
    out = _result(gd, kind, ground, found, world, avoid, s, t_goal)
    if continued_from is not None:
        out["continued_from"] = continued_from
    if joins is not None:
        out["joins"] = joins
    return out


def _search(gd, kind, ground: _Ground, s, sd, goal, gdir, surface, under, reach, start_in=None):
    belt = kind == "belt"
    per_tile = BELT_COST if belt else 2 * PIPE_UNDERGROUND / (reach + 1)
    counter = itertools.count()
    # state: (tile, arrival heading or None at the start); value: best cost
    best: dict[tuple, float] = {}
    came: dict[tuple, tuple] = {}  # state -> (previous state, pieces placed on the move)
    start_state = (s, start_in)
    best[start_state] = 0.0
    heap = [(_dist(s, goal) * per_tile, 0.0, next(counter), start_state)]
    done = ("done", None)
    blocked: dict[tuple[int, int], str] = {}
    expansions = 0

    def push(state, cost, prev, pieces):
        if cost < best.get(state, float("inf")) - 1e-9:
            best[state] = cost
            came[state] = (prev, pieces)
            h = 0.0 if state == done else _dist(state[0], goal) * per_tile
            heapq.heappush(heap, (cost + h, cost, next(counter), state))

    def obstacle_cost(t):
        return OBSTACLE_COST if ground.obstacle(t) else 0.0

    while heap:
        _, cost, _, state = heapq.heappop(heap)
        if state == done:
            return _walk_back(came, done)
        if cost > best.get(state, float("inf")) + 1e-9:
            continue
        expansions += 1
        if expansions > MAX_EXPANSIONS:
            break
        c, h_in = state
        at_start = h_in is None
        # headings the piece on c may take
        if at_start:
            heads = [sd] if sd else list(g.DIRECTIONS)
        elif belt:
            heads = list(_TURNS[h_in])
        else:
            heads = [d for d in g.DIRECTIONS if d != g.opposite(h_in)]
        # 1) a plain piece on c
        why = ground.surface_why(c, surface, not belt)
        if why is None:
            for h in heads:
                turn = (not at_start) and h != h_in
                if belt and turn:
                    # a curve: nothing may feed c from behind (it would side-load instead)
                    if _add(c, h, -1) in ground.fed:
                        continue
                step = (BELT_COST if belt else PIPE_PLAIN) + obstacle_cost(c)
                step += (BELT_TURN if belt else PIPE_TURN) if turn else 0.0
                piece = {"name": surface, "tile": c, "heading": h}
                if c == goal and (gdir is None or h == gdir or not belt):  # a pipe: every side
                    push(done, cost + step, state, [piece])
                if c != goal:
                    push((_add(c, h), h), cost + step, state, [piece])
        else:
            blocked.setdefault(c, why)
        # 2) an underground pair: entrance on c, exit k ahead
        if ground.surface_why(c, under) is not None:
            blocked.setdefault(c, ground.surface_why(c, under) or "")
            continue
        if at_start:
            # a pipe entrance's open side faces back: only with a source behind it (a direction)
            pair_heads = [sd] if sd else ([] if not belt else list(g.DIRECTIONS))
        else:
            pair_heads = [h_in]
        if c == goal:
            continue
        for h in pair_heads:
            axis = "h" if h in ("east", "west") else "v"
            for k in range(1, reach + 1):
                e = _add(c, h, k)
                if k > 1:
                    mid = _add(c, h, k - 1)
                    why_under = ground.under_ok(mid, axis)
                    if why_under is not None:
                        blocked.setdefault(mid, why_under)
                        break
                if ground.surface_why(e, under) is not None:
                    blocked.setdefault(e, ground.surface_why(e, under) or "")
                    continue
                if e == s:
                    continue
                step = 2 * (BELT_UNDERGROUND if belt else PIPE_UNDERGROUND) + \
                    obstacle_cost(c) + obstacle_cost(e)
                pieces = [{"name": under, "tile": c, "heading": h, "type": "input"},
                          {"name": under, "tile": e, "heading": h, "type": "output"}]
                if e == goal:
                    if gdir is None or h == gdir:
                        if belt or gdir is not None:
                            push(done, cost + step, state, pieces)
                    continue
                push((_add(e, h), h), cost + step, state, pieces)
    return _no_route(ground, blocked, goal, expansions)


def _walk_back(came: dict, state: tuple) -> list[dict]:
    pieces: list[dict] = []
    while state in came:
        prev, placed = came[state]
        pieces[:0] = placed
        state = prev
    return pieces


def _no_route(ground: _Ground, blocked: dict, goal, expansions: int) -> dict:
    reasons = [(t, why) for t, why in blocked.items() if why and why != "outside"]
    reasons.sort(key=lambda tw: (_dist(tw[0], goal), tw[0]))
    by_what: dict[str, int] = {}
    for _, why in reasons:
        by_what[why] = by_what.get(why, 0) + 1
    out = {"error": "no_route",
           "detail": "no route between start and goal inside the "
                     f"{ground.box[2] - ground.box[0]} x {ground.box[3] - ground.box[1]} tiles "
                     "searched around them"
                     + (" (search cap reached)" if expansions > MAX_EXPANSIONS else "")
                     + ": what stops it is listed in blocked, nearest the goal first.",
           "blocked": [{"tile": g.tile_centre(t), "by": why} for t, why in
                       reasons[:BLOCKED_CAP]],
           "blocked_count": len(reasons),
           "blocked_by": dict(sorted(by_what.items(), key=lambda kv: (-kv[1], kv[0]))[:8])}
    return out


# ------------------------------------------------------------------ the result

def _result(gd, kind, ground: _Ground, pieces: list[dict], world, avoid, s, goal) -> dict:
    entities: list[dict] = []
    lines: list[dict] = []
    i = 0
    while i < len(pieces):
        p = pieces[i]
        j = _run_end(pieces, i, kind)
        if j - i + 1 >= LINE_MIN:  # a straight run of plain pieces -> a line
            line = {"item": _item_for(gd, p["name"]), "from": g.tile_centre(p["tile"]),
                    "to": g.tile_centre(pieces[j]["tile"])}
            if kind == "belt":
                line["direction"] = p["heading"]
            else:
                line["underground"] = False
            lines.append(line)
            i = j + 1
            continue
        e: dict[str, Any] = {"name": p["name"], **g.tile_centre(p["tile"])}
        if kind == "belt":
            e["direction"] = p["heading"]
            if p.get("type"):
                e["type"] = p["type"]
        elif p.get("type"):  # a pipe-to-ground: an entrance's open side faces back
            e["direction"] = g.opposite(p["heading"]) if p["type"] == "input" else p["heading"]
        entities.append(e)
        i += 1
    plan: dict[str, Any] = {"entities": entities}
    if lines:
        plan["lines"] = lines
    items: dict[str, int] = {}
    for p in pieces:
        it = _item_for(gd, p["name"])
        items[it] = items.get(it, 0) + 1
    tiles = [p["tile"] for p in pieces]
    length = 1 + sum(_dist(a, b) for a, b in zip(tiles, tiles[1:]))
    out: dict[str, Any] = {"plan": plan, "items": dict(sorted(items.items())),
                           "length": length, "pieces": len(pieces),
                           "pairs": sum(1 for p in pieces if p.get("type") == "input"),
                           "turns": sum(1 for a, b in zip(pieces, pieces[1:])
                                        if a["heading"] != b["heading"])}
    if len(pieces) > BUILD_PLAN_CAP:
        out["note"] = (f"{len(pieces)} pieces: build_plan takes at most {BUILD_PLAN_CAP} per "
                       "call, lines counted per tile: send it in parts.")
    on_obstacles = [t for t in tiles if ground.obstacle(t)]
    if on_obstacles:
        out["obstacles"] = {"count": len(on_obstacles),
                            "names": sorted({ground.obstacle(t) for t in on_obstacles}),
                            "tiles": [g.tile_centre(t) for t in on_obstacles[:10]],
                            "note": "trees or rocks stand where the route goes: mine them "
                                    "first (mine_area)."}
    out["check"] = _check(gd, plan, world, ground)
    return out


def _run_end(pieces: list[dict], i: int, kind: str) -> int:
    """The last index of the straight run of plain pieces starting at i (i itself if none):
    belts facing one way one after another; pipes in one line (a corner pipe ends the run)."""
    if pieces[i].get("type") is not None:
        return i
    h = pieces[i]["heading"]
    j = i
    while j + 1 < len(pieces):
        a, b = pieces[j], pieces[j + 1]
        if b.get("type") is not None or a["heading"] != h or _add(a["tile"], h) != b["tile"]:
            break
        if kind == "belt" and b["heading"] != h:
            break
        j += 1
    return j


def _check(gd: GameData, plan: dict, world: dict | None, ground: _Ground) -> dict:
    """validate's verdict on the route alone, the world holding what Claude plans to avoid as
    if built."""
    w = dict(world) if world is not None else None
    if ground.avoid_parts:
        extra = []
        for p in ground.avoid_parts:
            e = {"name": p["name"], "x": p["x"], "y": p["y"], "direction": p["direction"]}
            if p.get("ug") in ("input", "output"):
                e["belt_to_ground_type"] = p["ug"]
            extra.append(e)
        if w is None:
            w = {"entities": extra}
        else:
            w["entities"] = list(w.get("entities") or []) + extra
    res = v.validate(gd, plan, w)
    return {k: res[k] for k in ("ok", "errors", "warnings", "errors_count", "warnings_count",
                                "counts")}
