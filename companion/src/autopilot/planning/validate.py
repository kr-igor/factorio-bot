"""Static checks of Claude's own plan: what would collide, stand on water, starve, block or go
unpowered, and the player's rules (pipes underground, burners fuelled from a belt). Pure and
deterministic: GameData, a plan (build_plan's format) and optionally the world around it (ap_tiles
as GameClient.tiles merges it) in, a report out.

It reports problems; it never proposes a layout (the player's No templates rule). A finding names
the plan's entry as build_plan names it ("entities[3]", "lines[2] tile 4"), where it stands, and
one sentence.

validate(gd, plan, world=None) -> {ok, errors[], warnings[], counts, errors_count,
warnings_count, stats}; ok: no errors. Lists are capped (at most PER_CODE findings of one code,
ERRORS_CAP / WARNINGS_CAP in all); counts per code are always whole.

The world: entities already there (the force's own and others'), water, resources, trees and
rocks, cliffs, and the chunks the force has not charted. The world's buildings in the area read
always count as they stand: they collide, their poles' supply areas power the plan's buildings
and their wires join its poles, their belts and chests are inserters' targets.

World context (plan_check {context: "world"}: `world["context"]`, ap_world_context as
GameClient.world_context merges it): what the force's own buildings carry and how they are
powered, read too (poles up to 30 tiles out, beyond the ground's area, join the network for
their wires). Then a plan inserter taking from a belt in the world sees the items on it now,
a belt in the world feeding one of the plan's edge belts carries its items into the plan (as an
input would), a world inserter feeding a plan burner from a world belt is traced the same way,
and a world network counts as a source only when it has power now (production or stored energy;
unknown counts, as without context). Errors that remain name what is missing: the nearest pole
for no_power, the nearest belt of the force carrying a fuel it burns for burner_not_fed. Without
context (the default) a world belt's items are not known: a plan inserter taking from one finds
nothing from the plan reaching it. Uncharted ground is unknown, never free:
an entry there gets `unknown_ground`, and checks needing that ground (water, ore) are not passed
for it. Without a world only the plan itself is checked (`stats.world` says so).

Rules used (measured on 2.1.25, see geometry's docstring): collision = boxes overlap (touching is
fine); an offshore pump stands on land with the tile ahead and its two neighbours water; an
inserter takes from what holds its pickup point and gives to what holds its drop point; a pole
powers what its supply square overlaps, poles wire to poles within the shorter wire reach; an
underground belt is an input or an output (`type`; without one, build_plan's rule: along each line
the first is an input, the next within reach its output); `direction` is the way items travel for
both ends; an input pairs with the first underground belt of its name ahead within its max
distance when that is an output facing the same way (measured 2.1.25); a pipe-to-ground
pairs with the next one along the axis facing back, at most 10 tiles apart (9 between); an
entry's module_items fit the machine's module slots and each module's beneficial effects are
allowed by the machine and, for productivity, the recipe (GameData.module_refused: the mod's
module_slots.lua rule, which the in-game test matches against the game's own check).
"""
from __future__ import annotations

import math
from typing import Any

from autopilot.planning import geometry as g
from autopilot.planning.gamedata import GameData

ERRORS_CAP = 15
WARNINGS_CAP = 10
PER_CODE = 4
EDGE_CAP = 8
CHUNK = 32
BELTS = g.BELT_TYPES
# what an inserter can take items out of / put items into (by entity type); burner entities
# also take fuel
GIVES = {"transport-belt", "underground-belt", "splitter", "container", "logistic-container",
         "furnace", "assembling-machine", "rocket-silo", "cargo-wagon", "car", "reactor",
         "spider-vehicle", "cargo-landing-pad", "agricultural-tower"}
TAKES = {"transport-belt", "underground-belt", "splitter", "container", "logistic-container",
         "furnace", "assembling-machine", "lab", "boiler", "rocket-silo", "ammo-turret",
         "artillery-turret", "cargo-wagon", "car", "reactor", "roboport", "spider-vehicle",
         "cargo-landing-pad", "agricultural-tower", "locomotive", "artillery-wagon"}
FLUID_TYPES = {"pipe", "pipe-to-ground", "offshore-pump", "boiler", "generator", "storage-tank",
               "pump"}
WORLD: dict = {"ref": "world"}  # a feeder standing in the world, not in the plan
CLIFF_HALF = 2.0  # a cliff blocks about 4 x 4 tiles around its position (approximation)


# ------------------------------------------------------------------ findings

class _Report:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []

    def add(self, level: str, code: str, part: dict | None, msg: str, **extra: Any) -> None:
        f: dict[str, Any] = {"code": code}
        if part is not None:
            f["ref"] = g._label(part)
            f["name"] = part["name"]
            f["at"] = g._pos(part["x"], part["y"])
        f["msg"] = msg
        f.update(extra)
        (self.errors if level == "error" else self.warnings).append(f)

    def error(self, code: str, part: dict | None, msg: str, **extra: Any) -> None:
        self.add("error", code, part, msg, **extra)

    def warn(self, code: str, part: dict | None, msg: str, **extra: Any) -> None:
        self.add("warning", code, part, msg, **extra)


def _pick(findings: list[dict], cap: int) -> list[dict]:
    """At most PER_CODE of one code, `cap` in all, in the order found."""
    out, per = [], {}
    for f in findings:
        if per.get(f["code"], 0) >= PER_CODE:
            continue
        per[f["code"]] = per.get(f["code"], 0) + 1
        out.append(f)
        if len(out) >= cap:
            break
    return out


def _counts(findings: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in findings:
        out[f["code"]] = out.get(f["code"], 0) + 1
    return dict(sorted(out.items()))


def _xy(t: tuple[int, int]) -> dict:
    return g.tile_centre(t)


# ------------------------------------------------------------------ the world

class _World:
    """The world snapshot as sets and parts. known(tile): charted (when no world: False)."""

    def __init__(self, gd: GameData, world: dict | None):
        self.given = world is not None
        self.raw = world
        world = world or {}
        self.water: set[tuple[int, int]] = set()
        for rects in (world.get("water") or {}).values():
            for r in rects or []:
                self.water.update(_rect_cells(r))
        self.ore: dict[tuple[int, int], str] = {}
        for name, rects in sorted((world.get("resources") or {}).items()):
            for r in rects or []:
                for t in _rect_cells(r):
                    self.ore[t] = name
        self.obstacles: dict[tuple[int, int], str] = {}
        for name, lst in sorted((world.get("obstacles") or {}).items()):
            for xy in lst or []:
                if isinstance(xy, (list, tuple)) and len(xy) >= 2:
                    self.obstacles[(int(xy[0]), int(xy[1]))] = name
        self.cliffs = [(float(c["x"]), float(c["y"])) for c in world.get("cliffs") or []
                       if isinstance(c, dict) and "x" in c and "y" in c]
        self.uncharted = {(int(c[0]), int(c[1])) for c in world.get("uncharted") or []
                          if isinstance(c, (list, tuple)) and len(c) >= 2}
        ctx = world.get("context")
        self.context = isinstance(ctx, dict)
        ctx = ctx if isinstance(ctx, dict) else {}
        belt_items: dict[tuple[float, float], dict] = {}
        for b in ctx.get("belts") or []:
            if isinstance(b, dict) and "x" in b and "y" in b:
                items = b.get("items") if isinstance(b.get("items"), dict) else {}
                belt_items[(round(float(b["x"]), 2), round(float(b["y"]), 2))] = {
                    lane: {_item_name(k): n for k, n in (v or {}).items()}
                    for lane, v in items.items() if isinstance(v, dict)}
        pole_net: dict[tuple[float, float], Any] = {}
        for q in ctx.get("poles") or []:
            if isinstance(q, dict) and "x" in q and "y" in q:
                pole_net[(round(float(q["x"]), 2), round(float(q["y"]), 2))] = q.get("network")
        self.net_powered: dict[Any, bool | None] = {}
        for n in ctx.get("networks") or []:
            if isinstance(n, dict) and n.get("network") is not None:
                self.net_powered[n["network"]] = n.get("powered")
        self.parts: list[dict] = []
        self.unknown_names = 0
        for e in world.get("entities") or []:
            if not isinstance(e, dict) or e.get("name") not in gd.entities:
                self.unknown_names += 1
                continue
            if gd.entities[e["name"]].type == "character":
                continue
            d = e.get("direction") or "north"
            if d not in g.DIRECTIONS:
                d = "north"
            p = {"name": e["name"], "x": float(e["x"]), "y": float(e["y"]), "direction": d,
                 "ref": "world", "world": True}
            if e.get("force"):
                p["force"] = e["force"]
            if e.get("belt_to_ground_type") in ("input", "output"):
                p["type"] = e["belt_to_ground_type"]
            p["tiles"] = g.footprint(gd, p)
            if self.context and not p.get("force"):
                key = (round(p["x"], 2), round(p["y"], 2))
                typ = gd.entities[p["name"]].type
                if typ in BELTS:
                    lanes = belt_items.get(key, {})
                    p["items"] = {k for lane in lanes.values() for k, n in lane.items() if n}
                elif typ == "electric-pole":
                    p["network"] = pole_net.get(key)
            self.parts.append(p)
        # poles of the force the context read beyond the ground's area (a big pole's wires
        # reach 30 tiles): parts for the network only (far from the plan, they collide with
        # nothing of it)
        have = {(round(p["x"], 2), round(p["y"], 2)) for p in self.parts}
        for q in ctx.get("poles") or []:
            if not isinstance(q, dict) or q.get("name") not in gd.entities:
                continue
            key = (round(float(q["x"]), 2), round(float(q["y"]), 2))
            if key in have:
                continue
            p = {"name": q["name"], "x": float(q["x"]), "y": float(q["y"]),
                 "direction": "north", "ref": "world", "world": True,
                 "network": q.get("network")}
            p["tiles"] = g.footprint(gd, p)
            self.parts.append(p)

    def known(self, t: tuple[int, int]) -> bool:
        return self.given and (t[0] // CHUNK, t[1] // CHUNK) not in self.uncharted


def _item_name(key: str) -> str:
    """An item key as the mod lists it ("name" or "name@quality") -> the item's name."""
    return str(key).split("@", 1)[0]


def _box_gap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]
             ) -> float:
    """The distance between two boxes (0 when they touch or overlap)."""
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _where(p: dict) -> str:
    """A part as a finding names it: its ref, or "in the world"."""
    return "in the world" if p.get("world") else g._label(p)


def _rect_cells(r: Any) -> list[tuple[int, int]]:
    if not isinstance(r, (list, tuple)) or len(r) < 4:
        return []
    x, y, w, h = (int(v) for v in r[:4])
    return [(x + i, y + j) for j in range(h) for i in range(w)]


# ------------------------------------------------------------------ the plan's parts

def _plan_parts(gd: GameData, plan: dict, world: _World, rep: _Report) -> list[dict]:
    """The plan's entries (lines expanded as build_plan expands them against this world);
    unknown names reported and left out."""
    ents, lines = [], []
    for i, e in enumerate(plan.get("entities") or [], 1):
        if e.get("name") not in gd.entities:
            rep.error("unknown_entity", None, f"entities[{i}]: no placeable entity named "
                      f"{e.get('name')!r}.", ref=f"entities[{i}]")
            ents.append(None)
        else:
            ents.append(e)
    for j, line in enumerate(plan.get("lines") or [], 1):
        try:
            g._line_entity(gd, line)
            lines.append(line)
        except (ValueError, KeyError, TypeError) as ex:
            rep.error("bad_line", None, f"lines[{j}]: {ex}.", ref=f"lines[{j}]")
            lines.append(None)
    wocc: dict[tuple[int, int], list[dict]] = {}
    for p in world.parts:
        for t in p["tiles"]:
            wocc.setdefault(t, []).append(p)
    ptg = gd.entities.get("pipe-to-ground")

    def free(t: tuple[int, int]) -> bool:
        if t in world.water or t in world.obstacles:
            return False
        if ptg is None:
            return True
        probe = {"name": "pipe-to-ground", "x": t[0] + 0.5, "y": t[1] + 0.5}
        return not any(g.collide(gd, probe, q) for q in wocc.get(t, ()))

    def world_beside(t: tuple[int, int]) -> bool:
        return any(g.holds_fluid(gd, q["name"]) for q in wocc.get(t, ()))

    def cut(t: tuple[int, int], fwd: str) -> bool:
        return any(q["name"] == "pipe-to-ground" and q["direction"] in (fwd, g.opposite(fwd))
                   for q in wocc.get(t, ()))

    sub = {"entities": [e for e in ents if e is not None],
           "lines": [ln for ln in lines if ln is not None]}
    # keep build_plan's numbering although bad entries were dropped
    ent_index = [i for i, e in enumerate(ents, 1) if e is not None]
    line_index = [j for j, ln in enumerate(lines, 1) if ln is not None]
    parts = g._parts(gd, sub, free if world.given else None,
                     world_beside if world.given else None, cut if world.given else None)
    if world.given:
        # a line already built as planned: the world's pipes on its tiles are its own
        have = {_key(q) for q in world.parts}
        bare = g._parts(gd, sub, None, world_beside, None)
        done = {p["ref"] for p in bare if p["ref"].startswith("lines")}
        done -= {p["ref"] for p in bare if p["ref"].startswith("lines") and _key(p) not in have}
        if done:
            parts = [p for p in parts if p["ref"] not in done] + \
                [p for p in bare if p["ref"] in done]
    for p in parts:
        kind, n = p["ref"].split("[")
        k = int(n.rstrip("]"))
        p["ref"] = f"{kind}[{(ent_index if kind == 'entities' else line_index)[k - 1]}]"
    return parts


def _key(p: dict) -> tuple:
    return p["name"], round(p["x"], 2), round(p["y"], 2), p["direction"]


# ------------------------------------------------------------------ the checks

def _occupancy(parts: list[dict]) -> dict[tuple[int, int], list[dict]]:
    occ: dict[tuple[int, int], list[dict]] = {}
    for p in parts:
        for t in p["tiles"]:
            occ.setdefault(t, []).append(p)
    return occ


def _at_point(gd: GameData, occ: dict, x: float, y: float, skip: dict | None = None
              ) -> dict | None:
    """The part whose box holds the point (x, y) (an inserter's pickup / drop point)."""
    for q in occ.get(g.tile_of(x, y), ()):
        if q is skip:
            continue
        a = g.world_box(gd, q)
        if a[0] - g.EPS <= x <= a[2] + g.EPS and a[1] - g.EPS <= y <= a[3] + g.EPS:
            return q
    for q in occ.get(g.tile_of(x, y), ()):  # a box short of its tile: the tile's entity
        if q is not skip:
            return q
    return None


def _check_collisions(gd, plan_parts, world, rep) -> int:
    for a, b, _ in g.colliding_pairs(gd, plan_parts):
        rep.error("overlap", b, f"collides with {g._label(a)} ({a['name']}).",
                  other=g._label(a))
    built = 0
    keep = []
    by_key = {_key(p): p for p in plan_parts}
    for q in world.parts:
        p = by_key.get(_key(q))
        if p is not None and not q.get("force"):
            p["built"] = True
            built += 1
        else:
            keep.append(q)
    world.parts = keep
    for p, q, _ in g.colliding_pairs(gd, plan_parts, world.parts):
        whose = f" of force {q['force']}" if q.get("force") else ""
        rep.error("collides_with_world", p, f"collides with {q['name']}{whose} already at "
                  f"({g._num(q['x'])}, {g._num(q['y'])}).",
                  other={"name": q["name"], "at": g._pos(q["x"], q["y"])})
    return built


def _check_ground(gd, plan_parts, world, rep) -> int:
    unknown_tiles: set[tuple[int, int]] = set()
    if not world.given:
        return 0
    for p in plan_parts:
        if p.get("built"):
            continue
        tiles = p["tiles"]
        dark = [t for t in tiles if not world.known(t)]
        if dark:
            unknown_tiles.update(dark)
            rep.warn("unknown_ground", p, f"{len(dark)} of its tiles are in chunks you have not "
                     "charted: unknown ground, not free ground.")
        if _type(gd, p) == "offshore-pump":
            _check_pump(p, world, rep)
        else:
            wet = [t for t in tiles if t in world.water]
            if wet:
                rep.error("on_water", p, f"stands on water at {_fmt(wet)}.")
        trees = sorted({world.obstacles[t] for t in tiles if t in world.obstacles})
        if trees:
            rep.warn("obstacle", p, f"{', '.join(trees)} stand(s) on its tiles: mine them first "
                     "(mine_area).")
        box = g.world_box(gd, p)
        for cx, cy in world.cliffs:
            if g.boxes_collide(box, (cx - CLIFF_HALF, cy - CLIFF_HALF, cx + CLIFF_HALF,
                                     cy + CLIFF_HALF)):
                rep.error("cliff", p, f"a cliff at ({g._num(cx)}, {g._num(cy)}) is in the way.")
                break
    return len(unknown_tiles)


def _fmt(tiles: list[tuple[int, int]]) -> str:
    t = sorted(tiles)[0]
    more = f" (+{len(tiles) - 1} more)" if len(tiles) > 1 else ""
    c = _xy(t)
    return f"tile ({c['x']}, {c['y']}){more}"


def _check_pump(p, world, rep) -> None:
    """Measured 2.1.25: the pump's own tile is land; the tile ahead (where it faces) and both
    its neighbours across are water."""
    own = g.tile_of(p["x"], p["y"])
    vx, vy = g.VECTORS[p["direction"]]
    sx, sy = g.VECTORS[g.turn(p["direction"], 1)]
    ahead = [(own[0] + vx + s * sx, own[1] + vy + s * sy) for s in (-1, 0, 1)]
    if not world.known(own) or not all(world.known(t) for t in ahead):
        return
    if own in world.water:
        rep.error("pump_not_on_shore", p, "stands in water: an offshore pump stands on the "
                  "shore, facing the water.")
    elif not all(t in world.water for t in ahead):
        rep.error("pump_not_on_shore", p, f"the tile ahead ({p['direction']}) and both tiles "
                  "beside it must be water.")


def _check_drills(gd, plan_parts, occ, world, rep) -> None:
    for p in plan_parts:
        proto = gd.entities[p["name"]]
        if proto.type != "mining-drill":
            continue
        w = g.where(gd, p["name"], p["x"], p["y"], p["direction"])
        if "drop_position" in w:
            dp = w["drop_position"]
            q = _at_point(gd, occ, dp["x"], dp["y"], skip=p)
            if q is None:
                if not world.given or world.known(g.tile_of(dp["x"], dp["y"])):
                    rep.warn("drill_drops_on_ground", p, f"drops at ({dp['x']}, {dp['y']}) where "
                             "nothing takes the ore: it piles up on the ground and stops.")
            elif _type(gd, q) not in TAKES and not gd.entities[q["name"]].is_burner:
                rep.error("drill_drops_into_nothing", p, f"drops into {q['name']}, which takes "
                          "no items.")
        if not world.given or "mining_area" not in w:
            continue
        a = w["mining_area"]
        cells = [(x, y) for y in range(a["y1"], a["y2"]) for x in range(a["x1"], a["x2"])]
        if not all(world.known(t) for t in cells):
            continue
        ores: dict[str, int] = {}
        for t in cells:
            if t in world.ore:
                ores[world.ore[t]] = ores.get(world.ore[t], 0) + 1
        total = sum(ores.values())
        if total == 0:
            rep.error("drill_no_ore", p, "no resource in its mining area.")
            continue
        if len(ores) > 1:
            rep.warn("drill_mixed_ore", p, "mines " + ", ".join(f"{n} ({k} tiles)" for n, k in
                                                                  sorted(ores.items()))
                     + ": its output is mixed.")
        if total < len(cells) / 2:
            rep.warn("drill_little_ore", p, f"only {total} of the {len(cells)} tiles it mines "
                     "hold ore.")


def _type(gd: GameData, p: dict) -> str:
    return gd.entities[p["name"]].type


def _check_inserters(gd, plan_parts, occ, world, rep) -> dict:
    """Per inserter part (plan and world): its pickup and drop parts. Reports plan inserters
    whose ends hold nothing that gives / takes."""
    ends: dict[int, tuple[dict | None, dict | None]] = {}
    for p in plan_parts + world.parts:
        if _type(gd, p) != "inserter":
            continue
        w = g.where(gd, p["name"], p["x"], p["y"], p["direction"])
        pk, dr = w.get("pickup_position"), w.get("drop_position")
        if pk is None or dr is None:
            continue
        src = _at_point(gd, occ, pk["x"], pk["y"], skip=p)
        dst = _at_point(gd, occ, dr["x"], dr["y"], skip=p)
        ends[id(p)] = (src, dst)
        if p.get("world"):
            continue
        for what, q, pos, ok_types in (("picks up from", src, pk, GIVES),
                                       ("drops into", dst, dr, TAKES)):
            t = g.tile_of(pos["x"], pos["y"])
            if q is None:
                if world.given and not world.known(t):
                    continue
                code = "inserter_nothing_to_pick" if what == "picks up from" else \
                    "inserter_drops_on_ground"
                rep.error(code, p, f"{what} ({pos['x']}, {pos['y']}), where nothing stands.")
            elif _type(gd, q) not in ok_types and not (
                    what == "drops into" and gd.entities[q["name"]].is_burner):
                rep.error("inserter_wrong_target", p, f"{what} {q['name']} "
                          f"({g._label(q) if not q.get('world') else 'in the world'}), which "
                          f"{'gives' if what == 'picks up from' else 'takes'} no items.")
        if src is not None and dst is not None and _type(gd, src) in BELTS and \
                _type(gd, dst) in BELTS:
            rep.warn("inserter_belt_to_belt", p, "moves items from one belt to another.")
    return ends


# ------------------------------------------------------------------ belts

def ug_types(gd: GameData, parts: list[dict]) -> None:
    """Set p["ug"] ("input" / "output") on every underground belt part: its `type` when given
    (the plan's or the world's), else build_plan's rule for one without: per name, direction and
    line, in the order items travel, the first is an input and the next within the prototype's
    max_underground_distance its output, then the next input."""
    lines: dict[tuple, list[dict]] = {}
    for p in parts:
        if _type(gd, p) != "underground-belt":
            continue
        if p.get("type") in ("input", "output"):
            p["ug"] = p["type"]
            continue
        d = p["direction"]
        along = p["x"] if d in ("north", "south") else p["y"]
        lines.setdefault((p["name"], d, round(along, 3)), []).append(p)
    for (name, d, _), lst in sorted(lines.items(), key=lambda kv: kv[0]):
        vx, vy = g.VECTORS[d]
        lst.sort(key=lambda p: p["x"] * vx + p["y"] * vy)
        reach = gd.entities[name].raw.get("max_underground_distance") or 0
        open_ = None
        for p in lst:
            if open_ is not None and \
                    (p["x"] - open_["x"]) * vx + (p["y"] - open_["y"]) * vy <= reach + g.EPS:
                p["ug"], open_ = "output", None
            else:
                p["ug"], open_ = "input", p


def _pair_undergrounds(gd: GameData, parts: list[dict], rep: _Report) -> dict[int, dict]:
    """Entrance -> exit by the game's pairing (measured 2.1.25 with create_entity{type}): an
    input looks ahead (the way items travel) for the first underground belt of its name on its
    line within max_underground_distance; that one is its exit only if it is an output facing
    the same way; any other (an input, or one facing back) stops it unpaired. `direction` is the
    way items travel for both ends. Unpaired entrances and exits of the plan are reported."""
    ug_types(gd, parts)
    pairs: dict[int, dict] = {}
    lines: dict[tuple, list[dict]] = {}
    for p in parts:
        if _type(gd, p) != "underground-belt":
            continue
        horizontal = p["direction"] in ("east", "west")
        along = p["y"] if horizontal else p["x"]
        lines.setdefault((p["name"], horizontal, round(along, 3)), []).append(p)
    paired_exits: set[int] = set()
    for (name, _, _), lst in sorted(lines.items(), key=lambda kv: kv[0]):
        reach = gd.entities[name].raw.get("max_underground_distance") or 0
        for p in sorted(lst, key=lambda p: (p["x"], p["y"])):
            if p.get("ug") != "input":
                continue
            vx, vy = g.VECTORS[p["direction"]]
            ahead = [(d, q) for q in lst if q is not p
                     for d in [(q["x"] - p["x"]) * vx + (q["y"] - p["y"]) * vy]
                     if g.EPS < d <= reach + g.EPS]
            if not ahead:
                _unpaired(p, reach, rep)
                continue
            _, q = min(ahead, key=lambda dq: dq[0])
            if q.get("ug") == "output" and q["direction"] == p["direction"] and \
                    id(q) not in paired_exits:
                pairs[id(p)] = q
                paired_exits.add(id(q))
            else:
                _unpaired(p, reach, rep, q)
        for q in lst:
            if q.get("ug") == "output" and id(q) not in paired_exits and not q.get("world"):
                rep.error("belt_underground_unpaired", q, f"an exit (output) with no entrance "
                          f"of its kind facing {q['direction']} within {reach} tiles behind it.")
    return pairs


def _unpaired(p: dict, reach: int, rep: _Report, stop: dict | None = None) -> None:
    if p.get("world"):
        return
    if stop is None:
        rep.error("belt_underground_unpaired", p, f"no exit of its kind facing "
                  f"{p['direction']} within {reach} tiles ahead (at most {reach - 1} tiles "
                  "between).")
    else:
        rep.error("belt_underground_unpaired", p, f"the first underground belt of its kind "
                  f"ahead is {_who(stop)}, an {stop.get('ug')} facing {stop['direction']}: it "
                  f"takes the pair (an exit faces the way items travel, as its entrance).")


def _belts(gd, plan_parts, world, occ, rep, stats) -> None:
    parts = [p for p in plan_parts + world.parts if _type(gd, p) in BELTS]
    pairs = _pair_undergrounds(gd, parts, rep)
    tile_of_belt: dict[tuple[int, int], dict] = {}
    for p in parts:
        for t in p["tiles"]:
            tile_of_belt.setdefault(t, p)
    pickups = {g.tile_of(*_point(s)) for s in _pickup_points(gd, plan_parts + world.parts)}
    plan_box = g._rect([t for p in plan_parts for t in p["tiles"]] or [(0, 0)])

    def inside(t):
        return plan_box["x1"] <= t[0] < plan_box["x2"] and plan_box["y1"] <= t[1] < plan_box["y2"]

    # where each belt sends items: (source part, its tile, target tile)
    sends: list[tuple[dict, tuple[int, int], tuple[int, int]]] = []
    for p in parts:
        typ = _type(gd, p)
        if typ == "underground-belt" and p.get("ug") == "input":
            continue  # goes under to its exit
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            n = (t[0] + vx, t[1] + vy)
            if n not in p["tiles"]:
                sends.append((p, t, n))
    feeders: dict[tuple[int, int], list[dict]] = {}
    for p, _, n in sends:
        feeders.setdefault(n, []).append(p)
    succ: dict[int, list[dict]] = {}
    preds: dict[int, list[dict]] = {}
    for p in parts:
        if id(p) in pairs:
            succ.setdefault(id(p), []).append(pairs[id(p)])
            preds.setdefault(id(pairs[id(p)]), []).append(p)
    edge_in, edge_out = [], []
    dead: list[tuple[dict, tuple[int, int], dict | None]] = []
    for p, t, n in sends:
        q = tile_of_belt.get(n)
        if q is None:
            other = next(iter(occ.get(n, ())), None)
            if other is None and not inside(n):
                if not p.get("world"):
                    edge_out.append(_xy(t))
                continue
            if not p.get("world"):
                dead.append((p, t, other))
            continue
        join = _join(gd, p, q, n, feeders, tile_of_belt)
        if join in ("straight", "turn", "side_load"):
            succ.setdefault(id(p), []).append(q)
            preds.setdefault(id(q), []).append(p)
        if p.get("world") and q.get("world"):
            continue
        who = q if p.get("world") else p
        other = p if p.get("world") else q
        if join == "head_on":
            rep.error("belt_head_on", who, f"runs head-on into {_who(other)}.")
        elif join == "blocked":
            rep.error("belt_blocked", who, f"runs into {_who(other)} from a side it can't take "
                      "items on.")
        elif join == "side_load":
            rep.warn("belt_side_load", p if not p.get("world") else q,
                     f"side-loads onto {_who(other)}: its items go onto one lane.")
    for p in parts:
        if p.get("world"):
            continue
        if _type(gd, p) == "underground-belt" and p.get("ug") == "output":
            continue
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            b = (t[0] - vx, t[1] - vy)
            if b in p["tiles"] or inside(b) or b in occ:
                continue  # an edge input: fed from outside the plan, from empty ground
            if not any(f is not p for f in feeders.get(t, ())):
                edge_in.append(_xy(t))
    # dead ends: fine when an inserter takes from the run feeding them
    for p, t, other in dead:
        if _run_has_pickup(p, preds, pickups):
            continue
        what = f"into {other['name']}" if other is not None else "into nothing"
        rep.warn("belt_dead_end", p, f"ends {what} inside the plan and no inserter takes from "
                 "its run: items stop there.")
    _loops(parts, succ, rep)
    stats["belts"] = {"count": sum(1 for p in plan_parts if _type(gd, p) in BELTS),
                      "edge_inputs": edge_in[:EDGE_CAP], "edge_inputs_count": len(edge_in),
                      "edge_outputs": edge_out[:EDGE_CAP], "edge_outputs_count": len(edge_out)}


def _who(p: dict) -> str:
    if p.get("world"):
        return f"{p['name']} at ({g._num(p['x'])}, {g._num(p['y'])})"
    return f"{g._label(p)} ({p['name']})"


def _point(pos: dict) -> tuple[float, float]:
    return pos["x"], pos["y"]


def _pickup_points(gd, parts) -> list[dict]:
    out = []
    for p in parts:
        if _type(gd, p) == "inserter":
            w = g.where(gd, p["name"], p["x"], p["y"], p["direction"])
            if "pickup_position" in w:
                out.append(w["pickup_position"])
    return out


def _join(gd, p: dict, q: dict, n: tuple[int, int], feeders: dict, tile_of_belt: dict) -> str:
    """How belt p's items enter belt q on tile n: straight, turn (q curves), side_load,
    head_on, blocked."""
    dp, dq, tq = p["direction"], q["direction"], _type(gd, q)
    if tq == "splitter":
        return "straight" if dp == dq else "blocked"
    if tq == "underground-belt":
        if q.get("ug") == "output":
            return "side_load" if dp not in (dq, g.opposite(dq)) else "blocked"
        if dp == dq:
            return "straight"
        return "blocked" if dp == g.opposite(dq) else "side_load"
    if dp == dq:
        return "straight"
    if dp == g.opposite(dq):
        return "head_on"
    vx, vy = g.VECTORS[dq]
    behind = tile_of_belt.get((n[0] - vx, n[1] - vy))
    rear = behind is not None and any(f is behind for f in feeders.get(n, ())) and \
        behind["direction"] == dq
    sides = [f for f in feeders.get(n, ()) if f["direction"] not in (dq, g.opposite(dq))]
    return "turn" if not rear and len(sides) == 1 else "side_load"


def _run_has_pickup(p: dict, preds: dict, pickups: set) -> bool:
    seen, todo = set(), [p]
    while todo and len(seen) < 2000:
        q = todo.pop()
        if id(q) in seen:
            continue
        seen.add(id(q))
        if any(t in pickups for t in q["tiles"]):
            return True
        todo.extend(preds.get(id(q), ()))
    return False


def _loops(parts: list[dict], succ: dict, rep: _Report) -> None:
    state: dict[int, int] = {}
    for start in parts:
        if id(start) in state:
            continue
        stack = [(start, iter(succ.get(id(start), ())))]
        path = [start]
        state[id(start)] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[id(node)] = 2
                stack.pop()
                path.pop()
                continue
            s = state.get(id(nxt))
            if s == 1:
                cycle = path[path.index(nxt):]
                first = next((c for c in cycle if not c.get("world")), None)
                if first is not None:
                    rep.warn("belt_loop", first, f"is part of a belt loop of {len(cycle)} "
                             "belts: items circle forever.")
            elif s is None:
                state[id(nxt)] = 1
                path.append(nxt)
                stack.append((nxt, iter(succ.get(id(nxt), ()))))


# ------------------------------------------------------------------ fluids

def _fluid_parts(gd, parts) -> list[dict]:
    out = []
    for p in parts:
        typ = _type(gd, p)
        if typ in FLUID_TYPES:
            out.append(p)
        elif p.get("recipe") and gd.entities[p["name"]].raw.get("fluid_boxes"):
            r = gd.recipes.get(p["recipe"])
            if r and any(a.type == "fluid" for a in (*r.ingredients, *r.products)):
                out.append(p)
    return out


def _fluids(gd, plan_parts, world, rep, stats) -> None:
    parts = _fluid_parts(gd, plan_parts + world.parts)
    conns = {id(p): g.connections_with_box(gd, p["name"], p["x"], p["y"], p["direction"])
             for p in parts}
    at: dict[tuple[int, int], list[dict]] = {}
    for p in parts:
        for t in p["tiles"]:
            at.setdefault(t, []).append(p)
    parent: dict[tuple[int, int], tuple[int, int]] = {}

    def node(p, box):
        return (id(p), box)

    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    linked: dict[tuple, set[str]] = {}  # node -> directions it connects on (normal)
    degree: dict[tuple, int] = {}  # node -> connections made (normal and underground)

    def link(a, b):
        union(a, b)
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    for p in parts:
        for c in conns[id(p)]:
            find(node(p, c["box"]))
            pt = g.tile_of(c["position"]["x"], c["position"]["y"])
            if c["type"] == "underground":
                q, c2 = _ptg_partner(gd, p, c, pt, at, conns)
                if q is None:
                    if not p.get("world"):
                        rep.error("pipe_underground_unpaired", p, "no pipe-to-ground facing "
                                  f"back within {c.get('max_distance')} tiles "
                                  f"{c['direction']} (at most {c.get('max_distance', 1) - 1} "
                                  "tiles between).")
                    continue
                if id(p) < id(q):
                    link(node(p, c["box"]), node(q, c2["box"]))
                continue
            tt = g.tile_of(c["target"]["x"], c["target"]["y"])
            for q in at.get(tt, ()):
                if q is p:
                    continue
                for c2 in conns[id(q)]:
                    if c2["type"] != "normal":
                        continue
                    if g.tile_of(c2["position"]["x"], c2["position"]["y"]) == tt and \
                            g.tile_of(c2["target"]["x"], c2["target"]["y"]) == pt:
                        link(node(p, c["box"]), node(q, c2["box"]))
                        linked.setdefault(node(p, c["box"]), set()).add(c["direction"])
    # per system: fluids, sources, consumers, world
    systems: dict[tuple, dict] = {}
    for p in parts:
        boxes = gd.entities[p["name"]].raw.get("fluid_boxes") or []
        for b, fb in enumerate(boxes):
            if not isinstance(fb, dict):
                continue
            s = systems.setdefault(find(node(p, b)), {"filters": set(), "source": False,
                                                      "consumer": None, "world": False,
                                                      "parts": []})
            s["parts"].append(p)
            if p.get("world"):
                s["world"] = True
            if fb.get("filter"):
                s["filters"].add(fb["filter"])
            elif _type(gd, p) == "offshore-pump":
                s["filters"].add("water")  # what it pumps is the tile's fluid: water here
            pt = fb.get("production_type")
            if _type(gd, p) == "offshore-pump" or (_type(gd, p) == "boiler" and pt == "output"):
                s["source"] = True
            elif pt == "input" and s["consumer"] is None and not p.get("world"):
                s["consumer"] = p
            if pt in ("input", "output") and not p.get("world") and \
                    not degree.get(node(p, b)):
                rep.warn("fluid_unconnected", p, f"its {fb.get('filter') or 'fluid'} "
                         f"{'output' if pt == 'output' else 'input'} connects to nothing.")
    for s in systems.values():
        first = next((p for p in s["parts"] if not p.get("world")), None)
        if first is None:
            continue
        if len(s["filters"]) > 1:
            rep.error("fluid_mix", first, "connects " + " and ".join(sorted(s["filters"]))
                      + " in one pipe system.")
        elif s["consumer"] is not None and not s["source"] and not s["world"]:
            rep.warn("fluid_no_source", s["consumer"], "nothing in its pipe system makes the "
                     "fluid it needs.")
    _surface_runs(gd, plan_parts, parts, conns, linked, node, rep)
    stats["pipes"] = {"plain": sum(1 for p in plan_parts if _type(gd, p) == "pipe"),
                      "underground": sum(1 for p in plan_parts
                                         if _type(gd, p) == "pipe-to-ground")}


def _ptg_partner(gd, p, c, pt, at, conns):
    """The underground pipe p's underground connection c pairs with: along c's direction, the
    first pipe-to-ground of its name lying along the axis; a partner only if its underground
    side faces back."""
    vx, vy = g.VECTORS[c["direction"]]
    for k in range(1, int(c.get("max_distance") or 0) + 1):
        t = (pt[0] + vx * k, pt[1] + vy * k)
        for q in at.get(t, ()):
            if q["name"] != p["name"] or q["direction"] not in (c["direction"],
                                                                g.opposite(c["direction"])):
                continue
            for c2 in conns[id(q)]:
                if c2["type"] == "underground" and c2["direction"] == g.opposite(c["direction"]):
                    return q, c2
            return None, None
    return None, None


def _surface_runs(gd, plan_parts, parts, conns, linked, node, rep) -> None:
    """The player's rule: straight runs of more than 2 connected plain pipes break it where a
    pipe-to-ground pair fits (a pipe connecting sideways must stay plain)."""
    pipes = {g.tile_of(p["x"], p["y"]): p for p in plan_parts if _type(gd, p) == "pipe"}

    def dirs(p):
        return linked.get(node(p, 0), set())

    for axis in ("east", "south"):
        back = g.opposite(axis)
        vx, vy = g.VECTORS[axis]
        for t0, p0 in sorted(pipes.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            prev = pipes.get((t0[0] - vx, t0[1] - vy))
            if prev is not None and back in dirs(p0):
                continue  # not the start of a run
            run = [p0]
            t = t0
            while axis in dirs(run[-1]):
                t = (t[0] + vx, t[1] + vy)
                q = pipes.get(t)
                if q is None:
                    break
                run.append(q)
            if len(run) <= 2:
                continue
            side = {g.turn(axis, 1), g.turn(axis, 3)}
            fixed = [bool(dirs(p) & side) for p in run]
            best, cur = [], []
            for p, f in zip(run, fixed):
                cur = [] if f else cur + [p]
                if len(cur) > len(best):
                    best = list(cur)
            a, b = run[0], run[-1]
            span = f"{len(run)} plain pipes in a row from ({g._num(a['x'])}, {g._num(a['y'])}) " \
                f"to ({g._num(b['x'])}, {g._num(b['y'])})"
            if len(best) >= 2:
                best = best[:_ptg_span(gd)]
                rep.error("pipe_surface_run", a, f"{span}: a pipe-to-ground pair fits from "
                          f"({g._num(best[0]['x'])}, {g._num(best[0]['y'])}) to "
                          f"({g._num(best[-1]['x'])}, {g._num(best[-1]['y'])}) (the player's "
                          "rule: pipes go underground wherever a pair fits).")
            else:
                rep.warn("pipe_surface_run_forced", a, f"{span}: no pair fits, every other pipe "
                         "connects sideways.")


def _ptg_span(gd: GameData) -> int:
    ug = g._underground_pipe(gd, "pipe")
    return ug[1] if ug else 2


# ------------------------------------------------------------------ power

def _power(gd, plan_parts, world, rep, stats) -> None:
    allp = plan_parts + world.parts
    poles = [p for p in allp if _type(gd, p) == "electric-pole" and not p.get("force")]
    supply = []
    for p in poles:
        r = gd.entities[p["name"]].raw.get("supply_area_distance") or 0
        supply.append((p["x"] - r, p["y"] - r, p["x"] + r, p["y"] + r))
    # wires: poles within the shorter reach (union-find)
    parent = list(range(len(poles)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(poles):
        ra = gd.entities[a["name"]].raw.get("wire_reach") or 0
        for j in range(i + 1, len(poles)):
            b = poles[j]
            rb = gd.entities[b["name"]].raw.get("wire_reach") or 0
            if math.hypot(a["x"] - b["x"], a["y"] - b["y"]) <= min(ra, rb) + g.EPS:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    electric, covered = 0, 0
    sources: set[int] = set()
    covers: list[tuple[dict, list[int]]] = []
    for p in allp:
        proto = gd.entities[p["name"]]
        if not proto.is_electric or proto.type == "electric-pole" or p.get("force"):
            continue
        box = g.world_box(gd, p)
        net = [find(i) for i, s in enumerate(supply) if g.boxes_collide(box, s)]
        if proto.type in ("generator", "solar-panel", "accumulator", "fusion-generator"):
            sources.update(net)
        if p.get("world"):
            continue
        electric += 1
        if net:
            covered += 1
            covers.append((p, net))
        else:
            what = "can't feed the network" if proto.type == "generator" else "gets no power"
            msg = f"is in no pole's supply area: it {what}."
            if world.context:
                msg += " " + _nearest_pole(box, poles, supply)
            rep.error("no_power", p, msg)
    # a world pole's network powers the plan; with context only when it has power now (unknown:
    # counted, as without context)
    world_nets = {find(i) for i, p in enumerate(poles) if p.get("world")}
    live_nets = {find(i) for i, p in enumerate(poles) if p.get("world") and (
        not world.context or world.net_powered.get(p.get("network")) is not False)}
    nets = {}
    for i, p in enumerate(poles):
        if not p.get("world"):
            nets.setdefault(find(i), p)
    for root, p in sorted(nets.items()):
        if root in live_nets or root in sources:
            continue
        if root in world_nets:
            rep.warn("power_no_source", p, "its poles reach poles of yours in the world whose "
                     "network has no power now (no production, no stored energy), and no "
                     "generator.")
            continue
        where = "no pole of yours in the world within wire reach and " if world.given else ""
        rep.warn("power_no_source", p, f"its poles reach {where}no generator: the network "
                 "has no power source.")
    if world.context:
        dead = (world_nets - live_nets) - sources - set(nets)
        for p, net in covers:
            if set(net) <= dead:
                rep.warn("world_network_unpowered", p, "its only supply is from poles of yours "
                         "in the world whose network has no power now (no production, no "
                         "stored energy).")
    stats["power"] = {"electric": electric, "covered": covered,
                      "poles": sum(1 for p in plan_parts if _type(gd, p) == "electric-pole"),
                      "networks": len(nets)}


def _nearest_pole(box: tuple, poles: list[dict], supply: list[tuple]) -> str:
    """With world context: the pole whose supply area is nearest to `box`, as a fact."""
    best = None
    for p, s in zip(poles, supply):
        d = _box_gap(box, s)
        if best is None or d < best[0]:
            best = (d, p)
    if best is None:
        return "No pole of yours stands in the area read around the plan."
    d, p = best
    return (f"Nearest pole: {p['name']} ({_where(p)}) at ({p['x']}, {p['y']}); its supply "
            f"area ends {round(d, 2)} tiles from it.")


# ------------------------------------------------------------------ fuel

def _fuel(gd, plan, plan_parts, ends, rep, stats, world, inputs, lanes_ok) -> None:
    """The player's rule: every burner is fed by an inserter from a belt, and that belt carries
    fuel. What a belt carries comes from flow's item tracing (lanes from drills, machines,
    inserters and the plan's named `inputs`); a belt fed from outside the plan with nothing
    named in inputs is unknown (a warning), a belt known to carry no fuel an error. With world
    context, a belt in the world carries what is on it now (and feeds it into the plan's belts
    it runs into)."""
    from autopilot.planning import flow  # flow builds on this module's belt rules
    burners = [p for p in plan_parts if gd.entities[p["name"]].is_burner]
    carried: dict[str, set[str]] | None = None
    if lanes_ok:
        try:
            flow_inputs = _context_inputs(gd, plan_parts, world, inputs) if world.context \
                else inputs
            carried = flow.pickup_items(gd, plan, flow_inputs,
                                        world.raw if world.given else None)
        except (ValueError, KeyError):
            carried = None
    inserters = {id(q): q for q in plan_parts + world.parts}

    def items_of(q: dict) -> set[str]:
        """What the inserter q finds where it picks up."""
        src = ends.get(id(q), (None, None))[0]
        if world.context and src is not None and src.get("world") and "items" in src:
            return set(src["items"])  # a belt of yours in the world: what is on it now
        if q.get("world"):
            return {"?"}
        return carried.get(g._label(q), {"?"}) if carried is not None else {"?"}

    fed = fuelled = unknown = 0
    for p in burners:
        feeders = []
        if _type(gd, p) == "inserter":
            src = ends.get(id(p), (None, None))[0]
            if src is not None and _type(gd, src) in BELTS:
                feeders.append(p)
        else:
            feeders = [inserters.get(k, WORLD) for k, (src, dst) in ends.items()
                       if dst is p and src is not None and _type(gd, src) in BELTS]
        fuels = {n for n, it in gd.items.items() if it.fuel_value_mj and
                 set(it.fuel_categories) & set(gd.entities[p["name"]].fuel_categories)}
        if not feeders:
            msg = ("no inserter feeds it fuel from a belt (the player's rule: burners are "
                   "fuelled by inserters from a belt, nothing by hand).")
            if world.context:
                msg += " " + _nearest_fuel_belt(gd, p, world, fuels)
            rep.error("burner_not_fed", p, msg)
            continue
        fed += 1
        items: set[str] = set()
        from_world = foreign = False
        for q in feeders:
            if q is WORLD:
                items |= {"?"}
                continue
            items |= items_of(q)
            src = ends.get(id(q), (None, None))[0]
            from_world = from_world or bool(src is not None and src.get("world"))
            foreign = foreign or bool(src is not None and src.get("force"))
        if items & fuels:
            fuelled += 1
        elif "?" in items:
            unknown += 1
            known = ", ".join(sorted(items - {"?"}))
            what = f"{known} and " if known else ""
            rep.warn("fuel_lane_unknown", p, f"the belt its inserter takes from carries {what}"
                     "items from outside the plan or from chests nothing fills: name what enters "
                     "there in plan_check's inputs to have its fuel checked.")
        else:
            what = ", ".join(sorted(items)) or "nothing"
            if world.context and foreign:
                msg = ("the belt its inserter takes from belongs to another force: what it "
                       "carries is not read.")
            elif world.context and from_world:
                msg = (f"the belt its inserter takes from (yours, in the world) carries {what} "
                       "now, no fuel it burns.")
            elif from_world:
                msg = ("the belt its inserter takes from stands in the world: nothing of the "
                       "plan reaches it, so it carries nothing known (plan_check with context "
                       "\"world\" reads what is on it).")
            else:
                msg = (f"the belt its inserter takes from carries {what}, no fuel it burns (the "
                       "player's rule: burners are fuelled from a belt).")
            rep.error("burner_no_fuel", p, msg)
    stats["burners"] = {"count": len(burners), "fed_from_belt": fed, "fuel_on_belt": fuelled,
                        "fuel_unknown": unknown}


def _junctions(gd, plan, plan_parts, world, inputs, rep) -> None:
    """junction_risk warnings (flow.junction_risks): where a side-load, a drop or a splitter's
    input joins a lane, what happens once that lane has a gap: an item nothing downstream takes,
    or a side-load mixing an item into a lane that carries another."""
    from autopilot.planning import flow
    try:
        flow_inputs = _context_inputs(gd, plan_parts, world, inputs) if world.context else inputs
        risks = flow.junction_risks(gd, plan, flow_inputs, world.raw if world.given else None)
    except (ValueError, KeyError):
        return
    for r in risks:
        extra = {k: r[k] for k in ("joins_lane", "from", "kind", "items", "unwanted",
                                   "mixes_with") if k in r}
        rep.warn("junction_risk", r["part"], r["why"] + ".", **extra)


def _context_inputs(gd: GameData, plan_parts: list[dict], world: _World, inputs: Any) -> Any:
    """The plan's inputs plus, for each belt of yours in the world that runs into one of the
    plan's belts, what is on it now (at a nominal 1 item/s: only which items matter here). A
    key Claude named itself keeps Claude's entry."""
    out = dict(inputs) if isinstance(inputs, dict) else {}
    plan_belt: dict[tuple[int, int], dict] = {}
    for p in plan_parts:
        if _type(gd, p) in BELTS:
            for t in p["tiles"]:
                plan_belt.setdefault(t, p)
    for p in world.parts:
        items = [i for i in sorted(p.get("items") or ()) if i in gd.items]
        if not items or _type(gd, p) not in BELTS:
            continue
        if _type(gd, p) == "underground-belt" and p.get("type") == "input":
            continue  # its items go under the ground to its output
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            n = (t[0] + vx, t[1] + vy)
            q = plan_belt.get(n)
            if n in p["tiles"] or q is None or g.VECTORS[q["direction"]] == (-vx, -vy):
                continue
            key = f"{n[0] + 0.5},{n[1] + 0.5}"
            if key not in out:
                out[key] = {i: 1.0 for i in items}
    return out or None


def _nearest_fuel_belt(gd: GameData, p: dict, world: _World, fuels: set[str]) -> str:
    """With world context: the nearest belt of yours in the world with a fuel p burns on it."""
    best = None
    for q in world.parts:
        on = sorted(set(q.get("items") or ()) & fuels)
        if not on:
            continue
        d = math.hypot(q["x"] - p["x"], q["y"] - p["y"])
        if best is None or d < best[0]:
            best = (d, q, on)
    if best is None:
        return "No belt of yours in the area read around the plan carries a fuel it burns now."
    d, q, on = best
    return (f"Nearest belt of yours carrying a fuel it burns ({', '.join(on)}): at "
            f"({q['x']}, {q['y']}), {round(d, 1)} tiles away.")



# ------------------------------------------------------------------ entry points

def validate(gd: GameData, plan: dict, world: dict | None = None, inputs: Any = None) -> dict:
    """Check Claude's plan (build_plan's format), against `world` (ap_tiles as GameClient.tiles
    merges it) when given; `inputs` (flow's format) say what enters the plan's belts and chests,
    for the burners' fuel check. See the module docstring."""
    rep = _Report()
    w = _World(gd, world)
    parts = _plan_parts(gd, plan, w, rep)
    stats: dict[str, Any] = {}
    built = _check_collisions(gd, parts, w, rep)
    unknown = _check_ground(gd, parts, w, rep)
    occ = _occupancy(parts + w.parts)
    _check_drills(gd, parts, occ, w, rep)
    ends = _check_inserters(gd, parts, occ, w, rep)
    _belts(gd, parts, w, occ, rep, stats)
    _fluids(gd, parts, w, rep, stats)
    _power(gd, parts, w, rep, stats)
    _modules(gd, parts, rep)
    lanes_ok = not any(f["code"] in ("unknown_entity", "bad_line") for f in rep.errors)
    _fuel(gd, plan, parts, ends, rep, stats, w, inputs, lanes_ok)
    if lanes_ok:
        _junctions(gd, plan, parts, w, inputs, rep)
    tiles = {t for p in parts for t in p["tiles"]}
    box = g._rect(list(tiles)) if tiles else None
    names: dict[str, int] = {}
    for p in parts:
        names[p["name"]] = names.get(p["name"], 0) + 1
    head = {"entities": len(parts), "bbox": box,
            "area": (box["x2"] - box["x1"]) * (box["y2"] - box["y1"]) if box else 0,
            "names": dict(sorted(names.items()))}
    if w.given:
        head["world"] = {"entities": len(w.parts) + built, "already_built": built,
                         "uncharted_chunks": len(w.uncharted), "unknown_ground_tiles": unknown}
        if w.unknown_names:
            head["world"]["unknown_names"] = w.unknown_names
        if w.context:
            head["world"]["context"] = {
                "belts_with_items": sum(1 for p in w.parts if p.get("items")),
                "poles": sum(1 for p in w.parts if "network" in p),
                "networks_powered": sum(1 for v in w.net_powered.values() if v is True),
                "networks_unpowered": sum(1 for v in w.net_powered.values() if v is False)}
    else:
        head["world"] = "not checked (no world given): the plan against itself only"
    return _result(rep, {**head, **stats})


def _modules(gd: GameData, plan_parts: list[dict], rep: _Report) -> None:
    """An entry's module_items: module items, at most the machine's module slots, and each one
    the machine and its recipe take (gd.module_refused: the mod's rule, measured)."""
    for p in plan_parts:
        want = p.get("module_items")
        if not isinstance(want, dict) or not want:
            continue
        ent = gd.entities.get(p["name"])
        slots = ent.module_slots if ent is not None else 0
        n = sum(v for v in want.values() if isinstance(v, int))
        if n > slots:
            rep.error("module_slots", p, f"asks for {n} modules; {p['name']} has {slots} "
                      "module slots.")
            continue
        for m in sorted(want):
            why = gd.module_refused(p["name"], p.get("recipe"), m)
            if why:
                rep.error("module_not_allowed", p, f"module_items: {why}.")


def _result(rep: _Report, stats: dict) -> dict:
    return {"ok": not rep.errors, "errors": _pick(rep.errors, ERRORS_CAP),
            "warnings": _pick(rep.warnings, WARNINGS_CAP),
            "errors_count": len(rep.errors), "warnings_count": len(rep.warnings),
            "counts": _counts(rep.errors + rep.warnings), "stats": stats}


def _copy_ref(ref: str, n_ent: int, n_line: int) -> str:
    """A ref in the two-copy plan -> "copy k: ref" in the copy's own numbering."""
    kind, rest = ref.split("[", 1)
    k, tail = rest.split("]", 1)
    n = n_ent if kind == "entities" else n_line
    k = int(k)
    return f"copy {1 if k <= n else 2}: {kind}[{k if k <= n else k - n}]{tail}"


def validate_tiling(gd: GameData, plan: dict, dx: int, dy: int, world: dict | None = None,
                    inputs: Any = None) -> dict:
    """Two copies of the plan, the second moved by (dx, dy), checked as one plan (with `world`
    when given), plus the seam: a trunk belt that leaves copy 1 towards copy 2 and meets nothing
    (seam_belt_gap), runs into copy 2 head-on or into a building (seam_belt_blocked) or from the
    side (seam_belt_side); no pole of one copy within wire reach of the other's
    (seam_poles_apart); pipes meeting without connecting (seam_pipe_not_connected). Refs read
    "copy k: entities[i]"."""
    two = g.tile(gd, plan, 2, dx, dy)
    two_inputs = None
    if inputs:
        from autopilot.planning import flow
        two_inputs = flow.tiled_inputs(gd, plan, inputs, 2, dx, dy)
    rep = validate(gd, two, world, two_inputs)
    n_ent, n_line = len(plan.get("entities") or []), len(plan.get("lines") or [])
    for key in ("errors", "warnings"):
        for f in rep[key]:
            for k in ("ref", "other"):
                if isinstance(f.get(k), str) and "[" in f[k]:
                    f[k] = _copy_ref(f[k], n_ent, n_line)
    seam = g.tiles_cleanly(gd, plan, dx, dy)
    extra = _Report()
    for b in seam["belts"]:
        part = {"name": b["name"], "x": b["position"]["x"], "y": b["position"]["y"],
                "ref": f"copy {b['copy']}: {b['ref']}"}
        if b["join"] in ("head_on", "blocked"):
            extra.error("seam_belt_blocked", part, f"runs {b['join'].replace('_', '-')} into copy "
                        f"{b['meets']['copy']}'s {b['meets']['ref']} ({b['meets']['name']}).")
        elif b["join"] == "side":
            extra.warn("seam_belt_side", part, f"meets copy {b['meets']['copy']}'s "
                       f"{b['meets']['ref']} from the side.")
    for b in seam["gaps"]:
        part = {"name": b["name"], "x": b["position"]["x"], "y": b["position"]["y"],
                "ref": f"copy {b['copy']}: {b['ref']}"}
        extra.error("seam_belt_gap", part, f"leaves its copy towards the other and meets "
                    f"nothing at ({b['next']['x']}, {b['next']['y']}): the trunk doesn't line "
                    "up.")
    near = seam["poles"]["nearest"]
    if near is not None and seam["poles"]["pairs_in_reach"] == 0:
        extra.error("seam_poles_apart", None, f"no pole of one copy is within wire reach of the "
                    f"other's: nearest {near['copy1']} / {near['copy2']}, {near['distance']} "
                    f"tiles, reach {near['reach']}.")
    for pp in seam["pipes"]:
        if not pp["connected"]:
            part = {"name": pp["name"], "x": pp["position"]["x"], "y": pp["position"]["y"],
                    "ref": f"copy {pp['copy']}: {pp['ref']}"}
            extra.warn("seam_pipe_not_connected", part, f"meets copy {pp['meets']['copy']}'s "
                       f"{pp['meets']['ref']} without connecting.")
    # merge: seam findings first (they're what tiling adds), then the rest, caps kept
    errors = extra.errors + rep["errors"]
    warnings = extra.warnings + rep["warnings"]
    counts = dict(rep["counts"])
    for f in extra.errors + extra.warnings:
        counts[f["code"]] = counts.get(f["code"], 0) + 1
    out = {"ok": rep["ok"] and not extra.errors, "errors": _pick(errors, ERRORS_CAP),
           "warnings": _pick(warnings, WARNINGS_CAP),
           "errors_count": rep["errors_count"] + len(extra.errors),
           "warnings_count": rep["warnings_count"] + len(extra.warnings),
           "counts": dict(sorted(counts.items())), "stats": rep["stats"],
           "tiled": {"dx": dx, "dy": dy,
                     "belts_joined": sum(1 for b in seam["belts"] if b["join"] == "straight"),
                     "gaps": seam["gaps_count"],
                     "poles_in_reach": seam["poles"]["pairs_in_reach"],
                     "pipes_connected": sum(1 for p in seam["pipes"] if p["connected"])}}
    return out
