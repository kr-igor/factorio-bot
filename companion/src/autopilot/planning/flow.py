"""Rate estimate of Claude's own plan: what a design makes per second once it runs steadily, which
machines starve and what limits them. Pure and deterministic: GameData, a plan (build_plan's
format, `recipe` on assembling machines) and the inputs Claude names in; a small report out.

It analyses the plan it is given; it never proposes a change beyond naming the bottleneck (the
player's No templates rule).

estimate(gd, plan, inputs=None, world=None) -> {outputs, inputs, machines, belts, inserters,
bottlenecks, warnings, stats}; estimate_tiled(gd, plan, k, dx, dy, inputs, world) adds `copies`:
K copies (geometry.tile) drawing from shared trunks, and where a trunk runs out.

inputs: {key: {item: per_s, lane?} | [{item: per_s, lane?}, ...]}. key: an entity of the plan
("entities[3]" or "3"), a line's tile ("lines[2] tile 4"), or a tile "x,y" (what stands there).
A chest given items is restocked at that rate (give a large rate for a chest kept full); a belt
given items gets them at that tile ahead of everything else, on lane "left", "right" or "both"
(the default: each item half on each lane; left and right as seen looking along the belt); a
drill given an ore mines that ore (its own rate, the number is not used). Without world or an
input a drill's ore is unknown; ore comes from the world's resource tiles under its mining area.

The model: a steady-state flow over the plan's graph, solved by fixed-point iteration (forward:
supply; backward: what each part can still take), at most MAX_ITER rounds; no tick simulation.
- Belts: each belt has two lanes of belt_items_per_s / 2 (measured: 7.5 per lane on a yellow
  belt). Straight joins, curves (a belt fed from one side and not from behind turns) and
  underground pairs keep lanes; a side-load puts both lanes of the feeding belt onto the lane on
  its side; head-on and blocked joins carry nothing. A splitter shares each lane evenly between
  its two outputs (everything to one output when the other can't take it). Items already on a
  lane go first; side-loads, then inserter and drill drops fill what room is left.
- Lanes from positions: an inserter or drill drops onto the lane on the side of the belt's centre
  line its drop point lies (an inserter's drop point is past the centre: the far lane; a drill's
  is short of it: the near lane; in line with the belt: the right lane). Inserters pick from
  both lanes, upstream inserters first.
- Inserters move at most the throughput measured in the world (Task 1, hand size 1, no
  research): from a belt the lower of the moving / backed-up numbers, from a chest or a machine
  the chest number; into a machine or onto a belt the same as into a chest (measured for
  machines). They carry only what their target takes. A burner inserter that never picks up fuel
  stops (it fuels itself from fuel it carries).
- Machines craft at crafting_speed / recipe seconds when every ingredient arrives fast enough and
  every product is taken out; a furnace's recipe is the smelting recipe of what reaches it.
  Burners (furnaces, burner drills, boilers) run only as far as fuel reaches them: working power /
  fuel value per second at full speed. Drills mine mining_speed / mining time.
- Sinks: chests nothing takes from, belts leaving the plan's edge, labs (packs), boilers (fuel at
  full load). They are the outputs.
- A lane that carries an item nothing downstream takes clogs: it stops, and so does what feeds it.
Ignored: power (electric buildings are assumed powered: plan_check checks poles), fluids (fluid
ingredients assumed supplied), start-up (buffers filling), inserter stack bonuses and modules,
ore running out, the world's own belts and machines, an inserter's preference between lanes.
"""
from __future__ import annotations

import math
from typing import Any

from autopilot.planning import geometry as g
from autopilot.planning import rates
from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData

UNKNOWN = "?"  # items from a source nobody named (an edge belt, a chest without inputs)
INF = math.inf
EPS = 1e-9
FULL = 0.995  # at or above this share of a cap counts as at the cap
MAX_ITER = 600
STABLE_ROUNDS = 3
MAX_PARTS = 8000  # an estimate's parts (lines expanded, copies included)
MACHINES_CAP = 24
BELTS_CAP = 10
INSERTERS_CAP = 8
OUTPUT_POINTS_CAP = 10
BOTTLENECKS_CAP = 6
WARNINGS_CAP = 10
PER_CODE = 3
COPIES_CAP = 20
OVER_SLACK = 0.01  # a lane offered this share more than its capacity is over capacity
LANES = ("left", "right")
CONTAINERS = {"container", "logistic-container", "infinity-container", "linked-container"}
MACHINES = {"assembling-machine", "furnace"}
LINK_KINDS = ("straight", "turn", "under")
# in-edge priorities on a lane: a named input, items already on the belt, side-loads, drops
PRIO = {"source": 0, "straight": 1, "turn": 1, "under": 1, "side": 2, "drop": 3}


def _r(x: float) -> float:
    return round(x + 0.0, 4)


# ------------------------------------------------------------------ the graph

class _Edge:
    __slots__ = ("src", "dst", "kind", "prio", "items", "f", "acc", "offer", "supply", "order")

    def __init__(self, src: _Node, dst: _Node, kind: str, supply: dict | None = None):
        self.src, self.dst, self.kind = src, dst, kind
        self.prio = PRIO.get(kind, 1)
        self.items: set[str] = set()
        self.f: dict[str, float] = {}
        self.acc: dict[str, float] = {}  # what the destination still takes (backward)
        self.offer: dict[str, float] = {}  # what the source could send if all were taken
        self.supply = supply  # a source edge: {item: per_s}
        self.order = 0


class _Node:
    def __init__(self, kind: str, part: dict | None, label: str, name: str):
        self.kind, self.part, self.label, self.name = kind, part, label, name
        self.ins: list[_Edge] = []
        self.outs: list[_Edge] = []
        self.cap = INF
        self.lane = -1  # belt lanes: 0 left, 1 right
        self.balanced = False  # splitter lanes
        self.clogged: str | None = None
        self.out_items: set[str] = set()
        self.supply: dict[str, float] = {}  # a chest's named input
        self.given = False  # a chest or belt with a named input
        self.recipe = None  # machines
        self.inferred = False
        self.ore: str | None = None  # drills
        self.rate = 0.0  # drills: ore per second at full speed
        self.need_kw = 0.0  # burners: kW at full speed
        self.fuels: dict[str, float] = {}  # burners: fuel item -> kJ
        self.unfuelled = False  # burner inserters
        self.measured = True  # inserters
        self.c = 0.0  # machines: crafts/s; drills: ore/s
        self.c_max = 0.0
        self.copy = 0


class _Graph:
    def __init__(self):
        self.nodes: list[_Node] = []
        self.edges: list[_Edge] = []
        self.warnings: list[dict] = []
        self.by_part: dict[int, _Node] = {}
        self.lanes: dict[int, tuple[_Node, _Node]] = {}
        self.parts: list[dict] = []
        self.belt_parts: list[dict] = []
        self.succ: dict[int, list[tuple[dict, str]]] = {}  # belt part -> (next part, join)
        self.inputs: list[dict] = []  # {key, node, items}
        self.edge_belts: set[int] = set()  # belts fed from outside the plan (ids of parts)
        self.iterations = 0
        self.converged = False

    def node(self, kind: str, part: dict | None, label: str, name: str) -> _Node:
        n = _Node(kind, part, label, name)
        self.nodes.append(n)
        return n

    def edge(self, src: _Node, dst: _Node, kind: str, supply: dict | None = None) -> _Edge:
        e = _Edge(src, dst, kind, supply)
        e.order = len(self.edges)
        self.edges.append(e)
        src.outs.append(e)
        dst.ins.append(e)
        return e

    def warn(self, code: str, ref: str | None, msg: str) -> None:
        w: dict[str, Any] = {"code": code}
        if ref:
            w["ref"] = ref
        w["msg"] = msg
        self.warnings.append(w)


def _type(gd: GameData, p: dict) -> str:
    return gd.entities[p["name"]].type


def _side(cx: float, cy: float, direction: str, x: float, y: float) -> int:
    """The lane (0 left, 1 right, looking along `direction`) of a belt centred at (cx, cy) that a
    point (x, y) lies on; on the centre line: the right lane."""
    vx, vy = g.VECTORS[direction]
    s = (x - cx) * vy - (y - cy) * vx  # along the left normal (vy, -vx)
    return 0 if s > 1e-6 else 1


def _fuels(gd: GameData, categories: tuple[str, ...]) -> dict[str, float]:
    """Fuel items a burner of these categories burns: {item: kJ}."""
    out = {}
    for it in gd.items.values():
        if it.fuel_value_mj and set(it.fuel_categories) & set(categories):
            out[it.name] = it.fuel_value_mj * 1000
    return out


def _label(p: dict) -> str:
    return g._label(p)


def _build(gd: GameData, plan: dict, inputs: Any, world: dict | None) -> _Graph:
    G = _Graph()
    parts = g._parts(gd, plan)
    if len(parts) > MAX_PARTS:
        raise ValueError(f"the plan expands to {len(parts)} entities; an estimate takes at most "
                         f"{MAX_PARTS}: estimate fewer copies or a part of it")
    G.parts = parts
    occ = v._occupancy(parts)
    tiles_all = [t for p in parts for t in p["tiles"]]
    box = g._rect(tiles_all) if tiles_all else {"x1": 0, "y1": 0, "x2": 0, "y2": 0}

    def inside(t: tuple[int, int]) -> bool:
        return box["x1"] <= t[0] < box["x2"] and box["y1"] <= t[1] < box["y2"]

    # ---- nodes
    for p in parts:
        proto = gd.entities[p["name"]]
        typ, label = proto.type, _label(p)
        if typ in v.BELTS:
            cap = (proto.belt_items_per_s or 0) / 2 * (2 if typ == "splitter" else 1)
            pair = []
            for lane in (0, 1):
                n = G.node("lane", p, label, p["name"])
                n.cap, n.lane, n.balanced = cap, lane, typ == "splitter"
                pair.append(n)
            G.lanes[id(p)] = (pair[0], pair[1])
            G.belt_parts.append(p)
            continue
        if typ in CONTAINERS:
            n = G.node("chest", p, label, p["name"])
        elif typ == "inserter":
            n = G.node("inserter", p, label, p["name"])
        elif typ in MACHINES:
            n = G.node("machine", p, label, p["name"])
            if p.get("recipe"):
                r = gd.recipes.get(p["recipe"])
                if r is None:
                    raise ValueError(f"{label}: no recipe named {p['recipe']!r}")
                if not set(r.categories) & set(proto.crafting_categories):
                    raise ValueError(f"{label}: {p['name']} can't craft {r.name} (it crafts "
                                     f"{', '.join(proto.crafting_categories)})")
                n.recipe = r
        elif typ == "mining-drill":
            n = G.node("drill", p, label, p["name"])
        elif typ == "lab":
            n = G.node("lab", p, label, p["name"])
        elif typ == "boiler":
            n = G.node("boiler", p, label, p["name"])
        else:
            continue
        if proto.is_burner:
            n.need_kw = proto.working_kw / (proto.burner_effectivity or 1)
            n.fuels = _fuels(gd, proto.fuel_categories)
        G.by_part[id(p)] = n

    # ---- belts
    rep = v._Report()
    pairs = v._pair_undergrounds(gd, G.belt_parts, rep)
    tile_of_belt: dict[tuple[int, int], dict] = {}
    for p in G.belt_parts:
        for t in p["tiles"]:
            tile_of_belt.setdefault(t, p)
    sends = []
    for p in G.belt_parts:
        if _type(gd, p) == "underground-belt" and p.get("ug") == "input":
            continue
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            n = (t[0] + vx, t[1] + vy)
            if n not in p["tiles"]:
                sends.append((p, t, n))
    feeders: dict[tuple[int, int], list[dict]] = {}
    for p, _, n in sends:
        feeders.setdefault(n, []).append(p)
    for p, t, n in sends:
        a, b = G.lanes[id(p)]
        q = tile_of_belt.get(n)
        if q is None:
            if n not in occ and not inside(n):
                sink = G.node("sink", None, f"edge ({n[0] + 0.5}, {n[1] + 0.5})", "belt edge")
                sink.part = {"from": _label(p)}
                G.edge(a, sink, "straight")
                G.edge(b, sink, "straight")
            continue
        join = v._join(gd, p, q, n, feeders, tile_of_belt)
        qa, qb = G.lanes[id(q)]
        if join in ("straight", "turn"):
            G.edge(a, qa, join)
            G.edge(b, qb, join)
            G.succ.setdefault(id(p), []).append((q, join))
        elif join == "side_load":
            qx, qy = q["x"], q["y"]
            lane = _side(qx, qy, q["direction"], t[0] + 0.5, t[1] + 0.5)
            target = qa if lane == 0 else qb
            G.edge(a, target, "side")
            G.edge(b, target, "side")
    for p in G.belt_parts:
        if id(p) in pairs:
            q = pairs[id(p)]
            a, b = G.lanes[id(p)]
            qa, qb = G.lanes[id(q)]
            G.edge(a, qa, "under")
            G.edge(b, qb, "under")
            G.succ.setdefault(id(p), []).append((q, "under"))
    # edge inputs: a belt whose behind tile is outside the plan and empty
    edge_belts = set()
    for p in G.belt_parts:
        if _type(gd, p) == "underground-belt" and p.get("ug") == "output":
            continue
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            bt = (t[0] - vx, t[1] - vy)
            if bt in p["tiles"] or inside(bt) or bt in occ:
                continue
            if not any(f is not p for f in feeders.get(t, ())):
                edge_belts.add(id(p))

    # ---- inserters
    for p in parts:
        n = G.by_part.get(id(p))
        if n is None or n.kind != "inserter":
            continue
        w = g.where(gd, p["name"], p["x"], p["y"], p["direction"])
        pk, dr = w.get("pickup_position"), w.get("drop_position")
        if pk is None or dr is None:
            continue
        src = v._at_point(gd, occ, pk["x"], pk["y"], skip=p)
        dst = v._at_point(gd, occ, dr["x"], dr["y"], skip=p)
        src_kind = "chest"
        if src is not None:
            if id(src) in G.lanes:
                src_kind = "belt"
                for lane_node in G.lanes[id(src)]:
                    G.edge(lane_node, n, "pick")
            elif id(src) in G.by_part and G.by_part[id(src)].kind in ("chest", "machine"):
                G.edge(G.by_part[id(src)], n, "pick")
        n.cap, n.measured = _inserter_cap(gd, p["name"], src_kind)
        if dst is not None:
            if id(dst) in G.lanes:
                lane = _side(dst["x"], dst["y"], dst["direction"], dr["x"], dr["y"])
                G.edge(n, G.lanes[id(dst)][lane], "drop")
            elif id(dst) in G.by_part:
                d = G.by_part[id(dst)]
                if d.kind in ("chest", "machine", "lab", "boiler") or \
                        (d.kind == "drill" and d.need_kw):
                    G.edge(n, d, "drop")

    # ---- drills
    ore_at = _ores(gd, world)
    for p in parts:
        n = G.by_part.get(id(p))
        if n is None or n.kind != "drill":
            continue
        proto = gd.entities[p["name"]]
        w = g.where(gd, p["name"], p["x"], p["y"], p["direction"])
        n.ore = ore_at(w.get("mining_area")) if ore_at else None
        dp = w.get("drop_position")
        dst = v._at_point(gd, occ, dp["x"], dp["y"], skip=p) if dp else None
        if dst is not None:
            if id(dst) in G.lanes:
                lane = _side(dst["x"], dst["y"], dst["direction"], dp["x"], dp["y"])
                G.edge(n, G.lanes[id(dst)][lane], "drop")
            elif id(dst) in G.by_part and G.by_part[id(dst)].kind in ("chest", "machine"):
                G.edge(n, G.by_part[id(dst)], "drop")
        n.rate = (proto.mining_speed or 0) / rates.ORE_MINING_TIME.get(n.ore or "", 1.0)

    # ---- named inputs
    _inputs(gd, G, parts, occ, inputs)
    G.edge_belts = edge_belts
    for nd in G.nodes:
        nd.ins.sort(key=lambda e: (e.prio, e.order))
        nd.outs.sort(key=lambda e: (0 if e.kind == "pick" else 1, e.order))
    return G


def _inserter_cap(gd: GameData, name: str, src_kind: str) -> tuple[float, bool]:
    table = rates.INSERTER_ITEMS_PER_S.get(name)
    if table is not None:
        if src_kind == "belt":
            return min(table["belt"], table["belt_backed_up"]), True
        return table["chest"], True
    base = rates.INSERTER_ITEMS_PER_S["inserter"]
    rot = gd.entities[name].rotation_speed or 0
    ref = gd.entities["inserter"].rotation_speed if "inserter" in gd.entities else None
    col = min(base["belt"], base["belt_backed_up"]) if src_kind == "belt" else base["chest"]
    if not rot or not ref:
        return col, False
    return col * rot / ref, False


def _ores(gd: GameData, world: dict | None):
    """A function mining_area -> the ore most of its tiles hold (None: unknown or none)."""
    if world is None:
        return None
    W = v._World(gd, world)

    def ore(area: dict | None) -> str | None:
        if not area:
            return None
        cells = [(x, y) for y in range(area["y1"], area["y2"])
                 for x in range(area["x1"], area["x2"])]
        if not all(W.known(t) for t in cells):
            return None
        count: dict[str, int] = {}
        for t in cells:
            if t in W.ore:
                count[W.ore[t]] = count.get(W.ore[t], 0) + 1
        if not count:
            return None
        return sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return ore


# ------------------------------------------------------------------ inputs

def parse_inputs(inputs: Any) -> list[tuple[str, str, dict[str, float]]]:
    """inputs -> [(key, lane, {item: per_s})]; ValueError on a bad shape."""
    if inputs is None:
        return []
    if not isinstance(inputs, dict):
        raise ValueError("inputs must be an object {key: {item: per second, lane?}}")
    out = []
    for key in sorted(inputs, key=str):
        vals = inputs[key]
        vals = vals if isinstance(vals, list) else [vals]
        for val in vals:
            if not isinstance(val, dict) or not val:
                raise ValueError(f"inputs[{key}] must be {{item: per second, lane?}} or a list "
                                 f"of them, got {val!r}")
            lane = val.get("lane", "both")
            if lane not in ("left", "right", "both"):
                raise ValueError(f"inputs[{key}].lane must be left, right or both, got {lane!r}")
            items = {}
            for item, rate in val.items():
                if item == "lane":
                    continue
                if not isinstance(item, str) or isinstance(rate, bool) or \
                        not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
                    raise ValueError(f"inputs[{key}].{item} must be a number of items per "
                                     f"second, 0 or more, got {rate!r}")
                items[item] = float(rate)
            if not items:
                raise ValueError(f"inputs[{key}] names no item")
            out.append((str(key), lane, items))
    return out


def _find(key: str, parts: list[dict], occ: dict) -> dict | None:
    k = key.strip()
    label = None
    if k.isdigit():
        label = f"entities[{int(k)}]"
    elif k.startswith(("entities[", "lines[")):
        label = k
    if label is not None:
        return next((p for p in parts if _label(p) == label or
                     (label.startswith("entities") and p["ref"] == label)), None)
    try:
        xs, ys = k.split(",")
        t = g.tile_of(float(xs), float(ys))
    except ValueError:
        raise ValueError(f"inputs: key {key!r} must be an entity (\"entities[3]\" or \"3\"), a "
                         "line's tile (\"lines[2] tile 4\") or a tile \"x,y\"") from None
    return next(iter(occ.get(t, ())), None)


def _inputs(gd: GameData, G: _Graph, parts: list[dict], occ: dict, inputs: Any) -> None:
    for key, lane, items in parse_inputs(inputs):
        p = _find(key, parts, occ)
        if p is None:
            raise ValueError(f"inputs[{key}]: nothing of the plan stands there")
        for item in items:
            if item not in gd.items:
                raise ValueError(f"inputs[{key}]: no item named {item!r}")
        label = _label(p)
        if id(p) in G.lanes:
            src = G.node("source", p, key, "input")
            a, b = G.lanes[id(p)]
            if lane in ("left", "both"):
                G.edge(src, a, "source", {k: r / (2 if lane == "both" else 1)
                                          for k, r in items.items()})
            if lane in ("right", "both"):
                G.edge(src, b, "source", {k: r / (2 if lane == "both" else 1)
                                          for k, r in items.items()})
            for nd in (a, b):
                nd.given = True
            G.inputs.append({"key": key, "node": src, "items": dict(items), "ref": label})
            continue
        n = G.by_part.get(id(p))
        if n is not None and n.kind == "chest":
            for k, r in items.items():
                n.supply[k] = n.supply.get(k, 0.0) + r
            n.given = True
            G.inputs.append({"key": key, "node": n, "items": dict(items), "ref": label})
        elif n is not None and n.kind == "drill":
            ore = sorted(items)[0]
            n.ore = ore
            n.rate = (gd.entities[p["name"]].mining_speed or 0) / \
                rates.ORE_MINING_TIME.get(ore, 1.0)
        else:
            raise ValueError(f"inputs[{key}]: {p['name']} ({label}) takes no input here; give "
                             "inputs to chests, belts or drills")


# ------------------------------------------------------------------ what items go where

def _accepts(gd: GameData, n: _Node) -> set[str] | None:
    """Items a node takes (None: anything)."""
    if n.kind in ("lane", "chest", "sink"):
        return None
    if n.kind == "inserter":
        if not n.outs:
            return set()
        return _accepts(gd, n.outs[0].dst)
    out: set[str] = set(n.fuels)
    if n.kind == "machine":
        if n.recipe is not None:
            out |= {a.name for a in n.recipe.ingredients if a.type == "item"}
        elif gd.entities[n.name].type == "furnace":
            cats = set(gd.entities[n.name].crafting_categories)
            for r in gd.recipes.values():
                if set(r.categories) & cats:
                    out |= {a.name for a in r.ingredients if a.type == "item"}
    elif n.kind == "lab":
        out |= set(gd.entities[n.name].raw.get("lab_inputs") or [])
    return out


def _propagate(gd: GameData, G: _Graph) -> None:
    """Which items can travel each edge (static, before rates): a fixed point of sets. Sources
    nobody named carry UNKNOWN; machines make their recipe's products; a furnace's recipe is the
    smelting recipe of what reaches it."""
    edge_belts = G.edge_belts
    acc_cache: dict[int, set[str] | None] = {}
    for _ in range(4):
        acc_cache.clear()
        for e in G.edges:
            e.items = set()
        for n in G.nodes:
            n.out_items = set()
        for _round in range(len(G.nodes) + 5):
            changed = False
            for n in G.nodes:
                items: set[str] = set()
                if n.kind == "lane":
                    for e in n.ins:
                        items |= e.items
                    if id(n.part) in edge_belts and not n.given and not n.ins:
                        items.add(UNKNOWN)  # fed from outside the plan, nobody said what
                elif n.kind == "chest":
                    for e in n.ins:
                        items |= e.items
                    items |= set(n.supply)
                    if not n.ins and not n.given:
                        items.add(UNKNOWN)
                elif n.kind == "inserter":
                    for e in n.ins:
                        items |= e.items
                elif n.kind == "machine":
                    if n.recipe is not None:
                        items = {a.name for a in n.recipe.products if a.type == "item"}
                elif n.kind == "drill":
                    items = {n.ore} if n.ore else {UNKNOWN}
                if items != n.out_items:
                    n.out_items = items
                    changed = True
                for e in n.outs:
                    if e.supply is not None:
                        new = set(e.supply)
                    else:
                        if id(e.dst) not in acc_cache:
                            acc_cache[id(e.dst)] = _accepts(gd, e.dst)
                        acc = acc_cache[id(e.dst)]
                        new = set(items) if acc is None else \
                            {x for x in items if x in acc or x == UNKNOWN}
                        if e.dst.kind == "machine":
                            new.discard(UNKNOWN)
                    if new != e.items:
                        e.items = new
                        changed = True
            if not changed:
                break
        # furnaces: the smelting recipe of what reaches them
        inferred = False
        for n in G.nodes:
            if n.kind != "machine" or n.recipe is not None or \
                    gd.entities[n.name].type != "furnace":
                continue
            arriving = set()
            for e in n.ins:
                arriving |= e.items
            arriving.discard(UNKNOWN)
            arriving -= set(n.fuels) - _ingredient_items(gd, n)
            r = _smelting_recipe(gd, n, arriving)
            if r is not None:
                n.recipe, n.inferred, inferred = r, True, True
        if not inferred:
            break


def _ingredient_items(gd: GameData, n: _Node) -> set[str]:
    cats = set(gd.entities[n.name].crafting_categories)
    out = set()
    for r in gd.recipes.values():
        if set(r.categories) & cats:
            out |= {a.name for a in r.ingredients if a.type == "item"}
    return out


def _smelting_recipe(gd: GameData, n: _Node, arriving: set[str]):
    cats = set(gd.entities[n.name].crafting_categories)
    best = None
    for name in sorted(gd.recipes):
        r = gd.recipes[name]
        if not set(r.categories) & cats:
            continue
        ings = {a.name for a in r.ingredients if a.type == "item"}
        if not ings or not ings <= arriving or any(a.type == "fluid" for a in r.ingredients):
            continue
        key = (-len(ings), not r.enabled, name)
        if best is None or key < best[0]:
            best = (key, r)
    return best[1] if best else None


def _clogs(gd: GameData, G: _Graph) -> None:
    """A lane carrying an item nothing downstream takes fills with it and stops: those lanes are
    clogged (they take nothing), and so is a lane behind one that carries what only the clogged
    lane would have taken."""
    lanes = [n for n in G.nodes if n.kind == "lane"]
    accepts: dict[int, set[str] | None] = {}
    while True:
        drains: dict[int, set[str] | None] = {id(n): set() for n in lanes}
        for _ in range(len(lanes) + 2):
            changed = False
            for n in lanes:
                if n.clogged:
                    continue
                cur = drains[id(n)]
                if cur is None:
                    continue
                new: set[str] | None = set(cur)
                for e in n.outs:
                    d = e.dst
                    if d.kind == "sink":
                        new = None
                        break
                    if d.kind == "inserter":
                        if id(d) not in accepts:
                            accepts[id(d)] = _accepts(gd, d)
                        a = accepts[id(d)]
                        if a is None:
                            new = None
                            break
                        new |= a
                    elif d.kind == "lane" and not d.clogged:
                        dd = drains[id(d)]
                        if dd is None:
                            new = None
                            break
                        new |= dd
                if new is None or new != cur:
                    drains[id(n)] = new
                    changed = True
            if not changed:
                break
        new_clogs = []
        for n in lanes:
            if n.clogged:
                continue
            d = drains[id(n)]
            if d is None:
                continue
            stuck = sorted(x for x in n.out_items if x != UNKNOWN and x not in d)
            if stuck:
                n.clogged = stuck[0]
                new_clogs.append(n)
        if not new_clogs:
            return


# ------------------------------------------------------------------ the solver

def _inflow(n: _Node) -> dict[str, float]:
    tot: dict[str, float] = {}
    for e in n.ins:
        for x, r in e.f.items():
            if r:
                tot[x] = tot.get(x, 0.0) + r
    return tot


def _set(e: _Edge, new: dict[str, float], offer: dict[str, float]) -> float:
    d = 0.0
    for x in e.items:
        e.offer[x] = max(0.0, offer.get(x, 0.0))
        old = e.f.get(x, 0.0)
        nv = new.get(x, 0.0)
        if nv < EPS:
            nv = 0.0
        if abs(old - nv) > d:
            d = abs(old - nv)
        e.f[x] = nv
    return d


def _allocate(outs: list[_Edge], supply: dict[str, float], balanced: bool,
              pot: dict[str, float] | None = None) -> float:
    """Share `supply` among the out-edges (in priority order, or evenly for a splitter) within
    what each takes; each edge's offer is the potential `pot` less what the others got."""
    pot = supply if pot is None else pot
    delta = 0.0
    if balanced:
        new = {id(e): {} for e in outs}
        for x, s in supply.items():
            active = [e for e in outs if x in e.items]
            rem = s
            while rem > EPS and active:
                share = rem / len(active)
                nxt = []
                for e in active:
                    room = e.acc.get(x, INF) - new[id(e)].get(x, 0.0)
                    take = min(share, room)
                    new[id(e)][x] = new[id(e)].get(x, 0.0) + take
                    rem -= take
                    if room - take > EPS:
                        nxt.append(e)
                if len(nxt) == len(active):
                    break
                active = nxt
        for e in outs:
            others = {x: sum(new[id(o)].get(x, 0.0) for o in outs if o is not e)
                      for x in e.items}
            delta = max(delta, _set(e, new[id(e)], {x: pot.get(x, 0.0) - others[x]
                                                    for x in e.items}))
        return delta
    rem = dict(supply)
    given: dict[str, float] = {}
    for e in outs:
        new = {}
        for x in e.items:
            take = min(rem.get(x, 0.0), e.acc.get(x, INF))
            if take > 0:
                new[x] = take
                rem[x] -= take
        delta = max(delta, _set(e, new, {x: pot.get(x, 0.0) - given.get(x, 0.0)
                                         for x in e.items}))
        for x, r in new.items():
            given[x] = given.get(x, 0.0) + r
    return delta


def _inoffer(n: _Node) -> dict[str, float]:
    tot: dict[str, float] = {}
    for e in n.ins:
        for x, r in e.offer.items():
            if r:
                tot[x] = tot.get(x, 0.0) + r
    return tot


def _capped(offer: dict[str, float], flows: dict[str, float], cap: float) -> dict[str, float]:
    """Per item: what could come within `cap` while the other items keep their flows."""
    if cap >= INF:
        return offer
    tot = sum(flows.values())
    return {x: max(0.0, min(r, cap - (tot - flows.get(x, 0.0)))) for x, r in offer.items()}


def _energy(n: _Node, flows: dict[str, float]) -> float:
    return sum(flows.get(x, 0.0) * kj for x, kj in n.fuels.items())


def _machine_limits(n: _Node, inflow: dict[str, float]) -> dict[str, float]:
    """crafts/s each constraint allows: max, fuel, out, and per ingredient."""
    r = n.recipe
    lim: dict[str, float] = {"max": n.c_max}
    if n.need_kw:
        lim["fuel"] = n.c_max * min(1.0, _energy(n, inflow) / n.need_kw)
    out_lim = INF
    for p in r.products:
        if p.type != "item" or p.amount <= 0:
            continue
        a = sum(e.acc.get(p.name, INF) for e in n.outs if p.name in e.items)
        out_lim = min(out_lim, a / p.amount)
    lim["out"] = out_lim
    for a in r.ingredients:
        if a.type == "item" and a.amount > 0:
            lim["in:" + a.name] = inflow.get(a.name, 0.0) / a.amount
    return lim


def _forward(n: _Node) -> float:
    k = n.kind
    if k == "source":
        d = 0.0
        for e in n.outs:
            d = max(d, _set(e, {x: min(r, e.acc.get(x, INF)) for x, r in e.supply.items()},
                            e.supply))
        return d
    if k == "lane":
        if n.clogged:
            return max([_set(e, {}, {}) for e in n.outs] + [0.0])
        s = _inflow(n)
        return _allocate(n.outs, s, n.balanced, _capped(_inoffer(n), s, n.cap))
    if k == "chest":
        s, pot = _inflow(n), _inoffer(n)
        for x, r in n.supply.items():
            s[x] = s.get(x, 0.0) + r
            pot[x] = pot.get(x, 0.0) + r
        return _allocate(n.outs, s, False, pot)
    if k == "inserter":
        s = _inflow(n)
        tot = sum(s.values())
        cap = 0.0 if n.unfuelled else n.cap
        if tot > cap and tot > 0:
            s = {x: r * cap / tot for x, r in s.items()}
        return _allocate(n.outs, s, False, _capped(_inoffer(n), s, cap))
    if k == "machine":
        if n.recipe is None:
            n.c = 0.0
            return 0.0
        c = max(0.0, min(_machine_limits(n, _inflow(n)).values()))
        lim = _machine_limits(n, _inoffer(n))
        lim.pop("out")
        c_pot = max(0.0, min(lim.values()))
        n.c = c
        made, pot = {}, {}
        for p in n.recipe.products:
            if p.type == "item":
                made[p.name] = made.get(p.name, 0.0) + c * p.amount
                pot[p.name] = pot.get(p.name, 0.0) + c_pot * p.amount
        return _allocate(n.outs, made, False, pot)
    if k == "drill":
        if not n.ore:
            n.c = 0.0
            return 0.0
        r, r_pot = n.rate, n.rate
        if n.need_kw:
            r *= min(1.0, _energy(n, _inflow(n)) / n.need_kw)
            r_pot *= min(1.0, _energy(n, _inoffer(n)) / n.need_kw)
        d = _allocate(n.outs, {n.ore: r}, False, {n.ore: r_pot})
        n.c = sum(e.f.get(n.ore, 0.0) for e in n.outs)
        return d
    return 0.0


def _residual(n: _Node, node_acc: dict[str, float], cap: float) -> None:
    """Each in-edge (in priority order) may bring what the node still takes after the edges
    before it, within the node's cap. The edges before take what they are offered (up to what
    the node takes), not what they happen to carry now: that keeps the iteration from see-sawing
    where belts merge. An edge offered more than fits shares the room by its offers."""
    used: dict[str, float] = {}
    used_tot = 0.0
    for e in n.ins:
        want = {x: max(0.0, min(e.offer.get(x, 0.0), node_acc.get(x, 0.0) - used.get(x, 0.0)))
                for x in e.items}
        total = sum(want.values())
        room = cap - used_tot
        for x in e.items:
            a = node_acc.get(x, 0.0) - used.get(x, 0.0)
            if cap < INF:
                a = min(a, room - (total - want[x]) if total <= room + EPS
                        else room * want[x] / total)
            e.acc[x] = max(0.0, a)
        for x in e.items:
            used[x] = used.get(x, 0.0) + min(want[x], e.acc[x])
        used_tot += min(total, max(0.0, room))


def _out_acc(n: _Node) -> dict[str, float]:
    acc: dict[str, float] = {}
    for e in n.outs:
        for x in e.items:
            acc[x] = acc.get(x, 0.0) + e.acc.get(x, INF)
    return acc


def _backward(n: _Node) -> None:
    k = n.kind
    if not n.ins:
        return
    if k == "lane":
        if n.clogged:
            for e in n.ins:
                e.acc = {x: 0.0 for x in e.items}
            return
        _residual(n, _out_acc(n), n.cap)
    elif k == "chest":
        if not n.outs:
            _residual(n, {x: INF for e in n.ins for x in e.items}, INF)
            return
        acc = _out_acc(n)
        for x, r in n.supply.items():
            acc[x] = acc.get(x, 0.0) - r
        _residual(n, acc, INF)
    elif k == "inserter":
        cap = 0.0 if n.unfuelled else n.cap
        acc = {x: a for x, a in _out_acc(n).items()} if n.outs else {}
        _residual(n, acc, cap)
    elif k == "machine":
        if n.recipe is None:
            for e in n.ins:
                e.acc = {x: 0.0 for x in e.items}
            return
        inflow = _inoffer(n)  # what could arrive: sized by potential, not by current flows
        lim = _machine_limits(n, inflow)
        acc: dict[str, float] = {}
        for a in n.recipe.ingredients:
            if a.type != "item" or a.amount <= 0:
                continue
            other = min(v_ for kk, v_ in lim.items() if kk != "in:" + a.name)
            acc[a.name] = acc.get(a.name, 0.0) + max(0.0, other) * a.amount
        if n.need_kw:
            act = min(v_ for kk, v_ in lim.items() if kk != "fuel") / n.c_max if n.c_max else 0
            _fuel_acc(n, acc, inflow, min(1.0, max(0.0, act)))
        _residual(n, acc, INF)
    elif k == "drill":
        if n.need_kw and n.rate:
            act = min(1.0, sum(e.acc.get(n.ore, INF) for e in n.outs) / n.rate) if n.ore else 0
            acc: dict[str, float] = {}
            _fuel_acc(n, acc, _inflow(n), act)
            _residual(n, acc, INF)
    elif k == "lab":
        _residual(n, {x: INF for e in n.ins for x in e.items}, INF)
    elif k == "boiler":
        acc = {}
        _fuel_acc(n, acc, _inflow(n), 1.0)
        _residual(n, acc, INF)
    elif k == "sink":
        _residual(n, {x: INF for e in n.ins for x in e.items}, INF)


def _fuel_acc(n: _Node, acc: dict[str, float], inflow: dict[str, float], act: float) -> None:
    """Fuel each fuel item may bring: the energy the burner needs at activity `act` less what the
    other fuels bring."""
    need = n.need_kw * act
    for x, kj in n.fuels.items():
        other = _energy(n, inflow) - inflow.get(x, 0.0) * kj
        acc[x] = max(0.0, need - other) / kj


def _order(G: _Graph) -> list[_Node]:
    """Nodes upstream first (Kahn's order; in loops the earliest built node goes next)."""
    indeg = {id(n): len(n.ins) for n in G.nodes}
    ready = [n for n in G.nodes if indeg[id(n)] == 0]
    done: set[int] = set()
    out: list[_Node] = []
    pos = {id(n): i for i, n in enumerate(G.nodes)}
    pending = list(G.nodes)
    while len(out) < len(G.nodes):
        if not ready:
            nxt = next(n for n in pending if id(n) not in done)
            ready = [nxt]
        ready.sort(key=lambda n: pos[id(n)])
        n = ready.pop(0)
        if id(n) in done:
            continue
        done.add(id(n))
        out.append(n)
        for e in n.outs:
            indeg[id(e.dst)] -= 1
            if indeg[id(e.dst)] == 0 and id(e.dst) not in done:
                ready.append(e.dst)
    return out


def _solve(gd: GameData, G: _Graph) -> None:
    for n in G.nodes:
        if n.kind == "machine" and n.recipe is not None:
            n.c_max = (gd.entities[n.name].crafting_speed or 0) / (n.recipe.seconds or 1)
        if n.kind == "inserter" and gd.entities[n.name].is_burner:
            carried = set()  # a burner inserter fuels itself from fuel where it picks up
            for e in n.ins:
                carried |= e.src.out_items
            if not set(n.fuels) & carried and UNKNOWN not in carried:
                n.unfuelled = True
    for e in G.edges:
        e.f = {x: 0.0 for x in e.items}
        e.acc = {x: INF for x in e.items}
        e.offer = {x: 0.0 for x in e.items}
    order = _order(G)
    stable = 0
    for it in range(1, MAX_ITER + 1):
        delta = 0.0
        for n in order:
            delta = max(delta, _forward(n))
        for n in reversed(order):
            _backward(n)
        G.iterations = it
        stable = stable + 1 if delta < 1e-9 else 0
        if stable >= STABLE_ROUNDS:
            G.converged = True
            break


# ------------------------------------------------------------------ the report

def _why_node(n: _Node) -> str:
    return f"{n.label} ({n.name})"


class _Causes:
    """What limits a machine: traced upstream (what it lacks) or downstream (what doesn't take its
    products) to the part at its cap."""

    def __init__(self, G: _Graph):
        self.G = G
        self.memo: dict[int, tuple[str, dict | None]] = {}
        self.active: set[int] = set()

    def machine(self, n: _Node) -> tuple[str, dict | None]:
        if id(n) in self.memo:
            return self.memo[id(n)]
        if id(n) in self.active:  # machines holding each other back
            return "loop", {"ref": n.label, "name": n.name,
                            "why": "held back by machines it feeds and is fed by"}
        self.active.add(id(n))
        try:
            out = self._machine(n)
        finally:
            self.active.discard(id(n))
        self.memo[id(n)] = out
        return out

    def _machine(self, n: _Node) -> tuple[str, dict | None]:
        if n.kind == "drill":
            if not n.ore:
                return "no_ore", {"ref": n.label, "name": n.name,
                                  "why": "its ore is unknown: name it in inputs or check the "
                                         "ground under it"}
            full = n.rate
            if n.c >= full * FULL:
                return "full_speed", None
            if n.need_kw:
                got = min(1.0, _energy(n, _inflow(n)) / n.need_kw)
                if got * full <= n.c + 1e-9 and got < FULL:
                    return "fuel", self.supply(n, "fuel", set())
            return "output", self.demand(n, n.ore, set())
        if n.recipe is None:
            why = "no recipe: give it one" if gd_type(n) != "furnace" else \
                "nothing it can smelt reaches it"
            return "no_recipe", {"ref": n.label, "name": n.name, "why": why}
        if n.c >= n.c_max * FULL:
            return "full_speed", None
        lim = _machine_limits(n, _inflow(n))
        lim.pop("max")
        low = min(lim.values())
        bound = [k for k in sorted(lim) if lim[k] <= low + 1e-9 + 1e-6 * low]
        # what arrives adapts to what the machine takes: a product not taken out or a burner
        # short of fuel holds it back before an ingredient does
        if "out" in bound:
            prods = [p.name for p in n.recipe.products if p.type == "item"
                     and p.amount > 0 and
                     sum(e.acc.get(p.name, INF) for e in n.outs if p.name in e.items)
                     / p.amount <= low + 1e-9 + 1e-6 * low]
            return "output", self.demand(n, prods[0] if prods else "", set())
        if "fuel" in bound:
            return "fuel", self.supply(n, "fuel", set())
        # the ingredient that could arrive least (by what is offered, not what is taken)
        offer = _inoffer(n)
        amt = {a.name: a.amount for a in n.recipe.ingredients if a.type == "item"}
        x = min((k[3:] for k in bound if k.startswith("in:")),
                key=lambda i: (offer.get(i, 0.0) / amt.get(i, 1), i))
        return "input", self.supply(n, x, set())

    def supply(self, n: _Node, x: str, seen: set[int]) -> dict:
        """Why `x` reaches node n no faster: walk upstream to the first part at its cap."""
        cur, item = n, x
        full: _Node | None = None  # the first full lane met walking up a belt
        for _ in range(4000):
            if id(cur) in seen:
                break
            seen.add(id(cur))
            if item == "fuel":
                ins = [e for e in cur.ins if set(e.items) & set(cur.fuels)]
                if not ins:
                    return {"ref": cur.label, "name": cur.name,
                            "why": "no fuel reaches it"}
                item = max(((e.f.get(y, 0.0), y) for e in ins for y in sorted(e.items)
                            if y in cur.fuels))[1]
            else:
                ins = [e for e in cur.ins if item in e.items]
            if not ins:
                if full is not None:
                    return self._full(full)
                return {"ref": cur.label, "name": cur.name,
                        "why": f"nothing brings {item} to it"}
            e = max(ins, key=lambda e: (e.f.get(item, 0.0), -e.order))
            src = e.src
            if src.kind == "inserter":
                tot = sum(f for ed in src.outs for f in ed.f.values())
                cap = 0.0 if src.unfuelled else src.cap
                if src.unfuelled:
                    return {"ref": src.label, "name": src.name,
                            "why": "a burner inserter that never picks up fuel: it stops"}
                if tot >= cap * FULL:
                    m = "measured" if src.measured else "estimated (not measured)"
                    return {"ref": src.label, "name": src.name,
                            "why": f"moves {_r(tot)}/s, its {m} cap"}
            elif src.kind == "lane":
                if src.clogged:
                    return {"ref": src.label, "name": src.name,
                            "why": f"its {LANES[src.lane]} lane is clogged with {src.clogged}"}
                tot = sum(f for ed in src.ins for f in ed.f.values())
                if tot >= src.cap * FULL and full is None:
                    # full here, yet less reaches the machine: taken on the way, or the belt
                    # can't carry more; walk on to see whether the input or the belt limits
                    full = src
            elif src.kind == "source":
                given = sum(ed.supply.get(item, 0.0) for ed in src.outs)
                drawn = sum(ed.f.get(item, 0.0) for ed in src.outs)
                if full is not None and drawn < given * FULL:
                    return self._full(full)
                return {"ref": f"inputs[{src.label}]", "name": "input",
                        "why": f"gives {_r(given)}/s of {item}" +
                               ("; inserters before this machine take some of it"
                                if full is not None else "")}
            elif src.kind == "chest" and src.supply:
                drawn = sum(ed.f.get(item, 0.0) for ed in src.outs)
                given = src.supply.get(item, 0.0)
                if given and drawn >= given * FULL:
                    return {"ref": src.label, "name": src.name,
                            "why": f"its input gives {_r(given)}/s of {item}"}
                if not given and not src.ins:
                    return {"ref": src.label, "name": src.name,
                            "why": f"no {item} in its inputs"}
            elif src.kind in ("machine", "drill"):
                kind, cause = self.machine(src)
                if kind == "full_speed":
                    what = f"{src.recipe.name}" if src.kind == "machine" else f"{src.ore}"
                    return {"ref": src.label, "name": src.name,
                            "why": f"makes {what} at full speed"}
                return cause or {"ref": src.label, "name": src.name, "why": kind}
            cur = src
        if full is not None:
            return self._full(full)
        return {"ref": cur.label, "name": cur.name, "why": f"little {item} reaches it"}

    @staticmethod
    def _full(lane: _Node) -> dict:
        return {"ref": lane.label, "name": lane.name,
                "why": f"its {LANES[lane.lane]} lane is full ({_r(lane.cap)}/s): the belt "
                       "carries no more, and inserters before this machine take some of it"}

    def demand(self, n: _Node, x: str, seen: set[int]) -> dict:
        """Why n's product `x` leaves no faster: the first part downstream that takes no more."""
        outs = [e for e in n.outs if x in e.items]
        if not outs:
            return {"ref": n.label, "name": n.name, "why": f"nothing takes its {x} out"}
        e = outs[0]
        d = e.dst
        if d.kind == "inserter":
            tot = sum(f for ed in d.outs for f in ed.f.values())
            if tot >= d.cap * FULL:
                return {"ref": d.label, "name": d.name,
                        "why": f"moves {_r(tot)}/s, its measured cap"}
            if not d.outs:
                return {"ref": d.label, "name": d.name, "why": "drops onto nothing that takes it"}
            t = d.outs[0].dst
            if t.kind == "lane":
                if t.clogged:
                    return {"ref": t.label, "name": t.name,
                            "why": f"its {LANES[t.lane]} lane is clogged with {t.clogged}"}
                return {"ref": t.label, "name": t.name,
                        "why": f"its {LANES[t.lane]} lane takes no more {x} (full or backed "
                               "up)"}
            if t.kind == "machine":
                kind, cause = self.machine(t) if id(t) not in seen else ("", None)
                seen.add(id(t))
                return cause or {"ref": t.label, "name": t.name,
                                 "why": f"needs no more {x}"}
            return {"ref": t.label, "name": t.name, "why": f"takes no more {x}"}
        if d.kind == "lane":
            if d.clogged:
                return {"ref": d.label, "name": d.name,
                        "why": f"its {LANES[d.lane]} lane is clogged with {d.clogged}"}
            return {"ref": d.label, "name": d.name,
                    "why": f"its {LANES[d.lane]} lane takes no more {x} (full or backed up)"}
        return {"ref": d.label, "name": d.name, "why": f"takes no more {x}"}


def gd_type(n: _Node) -> str:
    return n.part.get("_type", "") if n.part else ""


def _belt_runs(gd: GameData, G: _Graph) -> list[dict]:
    """Belts in runs (a run follows straight joins, curves and underground pairs while each belt
    has one such next belt and it has one such feeder); per run and lane the highest flow."""
    preds: dict[int, int] = {}
    for p in G.belt_parts:
        for q, _ in G.succ.get(id(p), ()):
            preds[id(q)] = preds.get(id(q), 0) + 1
    seen: set[int] = set()
    runs = []
    for p in G.belt_parts:
        if id(p) in seen:
            continue
        if preds.get(id(p), 0) == 1:
            continue  # not a run's start (loops are picked up below)
        runs.append(_follow(G, p, preds, seen))
    for p in G.belt_parts:  # loops
        if id(p) not in seen:
            runs.append(_follow(G, p, preds, seen))
    out = []
    for run in runs:
        first, last = run[0], run[-1]
        name = _label(first) if len(run) == 1 else f"{_label(first)} .. {_label(last)}"
        for lane in (0, 1):
            best, items = 0.0, {}
            offered, offered_items, over_at = 0.0, {}, None
            for p in run:
                n = G.lanes[id(p)][lane]
                flows = _inflow(n)
                tot = sum(flows.values())
                if tot >= best:
                    best, items = tot, flows
                # what the feeders would put on the lane if it took everything (offers)
                off = {x: r for x, r in _inoffer(n).items() if x != UNKNOWN and r < INF}
                off_tot = sum(off.values())
                if off_tot > offered:
                    offered, offered_items = off_tot, off
                    if n.cap and off_tot > n.cap * (1 + OVER_SLACK) and over_at is None:
                        over_at = _label(p)
            cap = G.lanes[id(first)][lane].cap
            rec = {"run": name, "belts": len(run), "lane": LANES[lane], "per_s": _r(best),
                   "load": _r(best / cap) if cap else 0.0, "capacity_per_s": _r(cap)}
            if items:
                rec["items"] = {k: _r(r) for k, r in sorted(items.items()) if r > EPS}
            if over_at is not None:
                rec["over_capacity"] = {"at": over_at, "offered_per_s": _r(offered),
                                        "offered": {k: _r(r) for k, r in
                                                    sorted(offered_items.items()) if r > EPS}}
            clog = next((G.lanes[id(p)][lane].clogged for p in run
                         if G.lanes[id(p)][lane].clogged), None)
            if clog:
                rec["clogged_with"] = clog
            out.append(rec)
    return out


def _follow(G: _Graph, p: dict, preds: dict, seen: set[int]) -> list[dict]:
    run = [p]
    seen.add(id(p))
    cur = p
    while True:
        nxt = G.succ.get(id(cur), [])
        if len(nxt) != 1:
            break
        q = nxt[0][0]
        if id(q) in seen or preds.get(id(q), 0) != 1:
            break
        run.append(q)
        seen.add(id(q))
        cur = q
    return run


def _pick(findings: list[dict], cap: int) -> list[dict]:
    out, per = [], {}
    for f in findings:
        if per.get(f["code"], 0) >= PER_CODE:
            continue
        per[f["code"]] = per.get(f["code"], 0) + 1
        out.append(f)
        if len(out) >= cap:
            break
    return out


def _sinks(G: _Graph) -> tuple[dict[str, float], list[dict], dict[str, float]]:
    """Outputs (chests nothing takes from, belt edges) and what labs and boilers consume."""
    totals: dict[str, float] = {}
    points = []
    consumed: dict[str, float] = {}
    for n in G.nodes:
        if n.kind == "sink" or (n.kind == "chest" and not n.outs):
            flows = _inflow(n)
            if not flows:
                continue
            for x, r in flows.items():
                totals[x] = totals.get(x, 0.0) + r
            pt = {"at": n.label, "per_s": {x: _r(r) for x, r in sorted(flows.items())}}
            if n.kind == "sink":
                pt["from"] = n.part.get("from")
            pt["copy"] = n.copy
            points.append(pt)
        elif n.kind in ("lab", "boiler"):
            for x, r in _inflow(n).items():
                consumed[x] = consumed.get(x, 0.0) + r
    return totals, points, consumed


def _analyse(gd: GameData, plan: dict, inputs: Any, world: dict | None) -> _Graph:
    G = _build(gd, plan, inputs, world)
    for p in G.parts:
        p["_type"] = gd.entities[p["name"]].type
    _propagate(gd, G)
    _clogs(gd, G)
    _solve(gd, G)
    return G


def estimate(gd: GameData, plan: dict, inputs: Any = None, world: dict | None = None) -> dict:
    """The steady-state rates of Claude's plan fed `inputs` (see the module docstring)."""
    G = _analyse(gd, plan, inputs, world)
    return _report(gd, G)


def _report(gd: GameData, G: _Graph, copies: int = 1) -> dict:
    causes = _Causes(G)
    machines, limited = [], []
    counts: dict[str, int] = {}
    for n in G.nodes:
        if n.kind not in ("machine", "drill"):
            continue
        kind, cause = causes.machine(n)
        counts[kind] = counts.get(kind, 0) + 1
        if n.kind == "machine":
            full = n.c_max
            rec = {"ref": n.label, "name": n.name,
                   "recipe": n.recipe.name if n.recipe else None,
                   "crafts_per_s": _r(n.c), "max_per_s": _r(full),
                   "utilisation": _r(n.c / full) if full else 0.0, "limited_by": kind}
            if n.inferred:
                rec["recipe_from_input"] = True
        else:
            full = n.rate if n.ore else 0.0
            rec = {"ref": n.label, "name": n.name, "ore": n.ore, "per_s": _r(n.c),
                   "max_per_s": _r(full), "utilisation": _r(n.c / full) if full else 0.0,
                   "limited_by": kind}
        if cause:
            rec["cause"] = cause
            limited.append((n, kind, cause))
        if copies > 1:
            rec["copy"] = n.copy
        machines.append(rec)
    machines_count = len(machines)
    if len(machines) > MACHINES_CAP:
        machines = sorted(machines, key=lambda m: (m["utilisation"], m["ref"]))[:MACHINES_CAP]

    # bottlenecks: the causes, by how many machines they hold back
    groups: dict[tuple, dict] = {}
    for n, kind, cause in limited:
        key = (cause["ref"], cause["why"])
        g_ = groups.setdefault(key, {**cause, "limits": [], "limits_count": 0})
        g_["limits_count"] += 1
        if len(g_["limits"]) < 4:
            g_["limits"].append(n.label)
    bottlenecks = sorted(groups.values(), key=lambda b: (-b["limits_count"], b["ref"]))
    if not bottlenecks and machines_count:
        bottlenecks = [{"ref": "machines", "why": "every machine and drill works at full "
                        "speed: the plan makes what its machines can"}]
    bottlenecks = bottlenecks[:BOTTLENECKS_CAP]

    totals, points, consumed = _sinks(G)
    out: dict[str, Any] = {"outputs": {x: _r(r) for x, r in sorted(totals.items())}}
    if copies == 1:
        for pt in points:
            pt.pop("copy", None)
    out["output_points"] = points[:OUTPUT_POINTS_CAP]
    out["output_points_count"] = len(points)
    if consumed:
        out["consumed"] = {x: _r(r) for x, r in sorted(consumed.items())}
    ins = []
    for inp in G.inputs:
        n = inp["node"]
        drawn: dict[str, float] = {}
        for e in n.outs:
            for x, r in e.f.items():
                if x in inp["items"]:
                    drawn[x] = drawn.get(x, 0.0) + r
        ins.append({"key": inp["key"], "ref": inp["ref"],
                    "given": {x: _r(r) for x, r in sorted(inp["items"].items())},
                    "drawn": {x: _r(drawn.get(x, 0.0)) for x in sorted(inp["items"])}})
    out["inputs"] = ins[:OUTPUT_POINTS_CAP]
    out["machines"] = machines
    out["machines_count"] = machines_count
    out["machines_by_limit"] = dict(sorted(counts.items()))
    belts = sorted(_belt_runs(gd, G), key=lambda b: (-b["load"], b["run"], b["lane"]))
    out["belts"] = [b for b in belts if b["per_s"] > 0 or b.get("clogged_with")][:BELTS_CAP]
    out["belt_lanes_count"] = len(belts)
    out["belt_lanes_full"] = sum(1 for b in belts if b["load"] >= FULL)
    over = [b for b in belts if b.get("over_capacity")]
    out["belt_lanes_over_capacity"] = len(over)
    for b in over[:PER_CODE]:
        oc = b["over_capacity"]
        G.warn("lane_over_capacity", oc["at"], f"{b['run']}: its {b['lane']} lane is offered "
               f"{oc['offered_per_s']}/s ({', '.join(f'{k} {r}' for k, r in oc['offered'].items())})"
               f" but carries at most {b['capacity_per_s']}/s: the rest waits upstream.")
    capped = []
    for n in G.nodes:
        if n.kind == "inserter" and n.outs:
            tot = sum(f for e in n.outs for f in e.f.values())
            if n.cap and tot >= n.cap * FULL:
                capped.append({"ref": n.label, "name": n.name, "per_s": _r(tot),
                               "cap": _r(n.cap)})
    out["inserters_at_cap"] = capped[:INSERTERS_CAP]
    out["inserters_at_cap_count"] = len(capped)
    out["bottlenecks"] = bottlenecks
    _warnings(gd, G)
    out["warnings"] = _pick(G.warnings, WARNINGS_CAP)
    wc: dict[str, int] = {}
    for w in G.warnings:
        wc[w["code"]] = wc.get(w["code"], 0) + 1
    out["warnings_count"] = dict(sorted(wc.items()))
    out["stats"] = {"entities": len(G.parts), "iterations": G.iterations,
                    "converged": G.converged}
    return out


def _warnings(gd: GameData, G: _Graph) -> None:
    seen_clog: set[tuple[str, str]] = set()
    for n in G.nodes:
        if n.kind == "lane" and n.clogged:
            # report where the item enters: a lane none of whose feeders is clogged with it
            if any(e.src.kind == "lane" and e.src.clogged == n.clogged for e in n.ins):
                continue
            key = (n.label, n.clogged)
            if key in seen_clog:
                continue
            seen_clog.add(key)
            G.warn("lane_clogged", n.label, f"its {LANES[n.lane]} lane gets {n.clogged}, which "
                   "nothing downstream takes: the lane fills and stops.")
        elif n.kind == "inserter" and n.unfuelled:
            G.warn("burner_inserter_unfuelled", n.label, "a burner inserter that never picks up "
                   "fuel: it stops once its fuel is gone.")
        elif n.kind == "inserter" and not n.measured:
            G.warn("inserter_not_measured", n.label, f"{n.name}'s throughput was not measured: "
                   f"{_r(n.cap)}/s scaled from the inserter's by rotation speed.")
        elif n.kind == "drill" and not n.ore:
            G.warn("drill_ore_unknown", n.label, "its ore is unknown (no ground read there): "
                   "name it in inputs.")
        elif n.kind == "machine" and n.recipe is not None and \
                any(a.type == "fluid" for a in n.recipe.ingredients):
            G.warn("fluid_assumed", n.label, f"{n.recipe.name} takes a fluid: assumed supplied.")
    for inp in G.inputs:
        n = inp["node"]
        if n.kind == "chest" and not n.outs:
            G.warn("input_unused", inp["ref"], "an input chest nothing takes from.")
    if not G.converged:
        G.warn("not_converged", None, f"the estimate did not settle in {MAX_ITER} rounds: "
               "numbers are approximate.")


# ------------------------------------------------------------------ copies

def _copy_of(ref: str, n_ent: int, n_line: int) -> int:
    kind, rest = ref.split("[", 1)
    k = int(rest.split("]", 1)[0])
    n = n_ent if kind == "entities" else n_line
    return (k - 1) // n if n else 0


def tiled_inputs(gd: GameData, plan: dict, inputs: Any, k: int, dx: int, dy: int) -> dict:
    """`inputs` of one copy for K copies: each copy's chests and drills get their own; a belt
    input is kept only where that belt is still fed from outside (a trunk entering the first copy):
    a belt the previous copy's belt runs into is fed by it."""
    parsed = parse_inputs(inputs)
    if not parsed:
        return {}
    parts = g._parts(gd, plan)
    occ = v._occupancy(parts)
    tiled = g.tile(gd, plan, k, dx, dy)
    tparts = g._parts(gd, tiled)
    tocc = v._occupancy(tparts)
    n_ent, n_line = len(plan.get("entities") or []), len(plan.get("lines") or [])
    fed, fed_one = _fed_tiles(gd, tparts), _fed_tiles(gd, parts)
    out: dict[str, list] = {}
    for key, lane, items in parsed:
        p = _find(key, parts, occ)
        if p is None:
            raise ValueError(f"inputs[{key}]: nothing of the plan stands there")
        typ = gd.entities[p["name"]].type
        # a belt fed inside one copy already is not a trunk's entry: every copy keeps its input
        fed_alone = any(t in fed_one for t in p["tiles"])
        for c in range(k):
            ox, oy = c * dx, c * dy
            t0 = p["tiles"][0]
            tt = (t0[0] + ox, t0[1] + oy)
            if typ in v.BELTS and c > 0:
                q = next(iter(tocc.get(tt, ())), None)
                if q is not None and not fed_alone and any(t in fed for t in q["tiles"]):
                    continue
            ref = p["ref"]
            kind, rest = ref.split("[", 1)
            idx = int(rest.split("]", 1)[0])
            idx += c * (n_ent if kind == "entities" else n_line)
            new_key = f"{kind}[{idx}]" + (f" tile {p['tile']}" if "tile" in p else "")
            val = dict(items)
            if typ in v.BELTS:
                val["lane"] = lane
            out.setdefault(new_key, []).append(val)
    return out


def _fed_tiles(gd: GameData, parts: list[dict]) -> set[tuple[int, int]]:
    """Tiles some belt sends items into."""
    fed: set[tuple[int, int]] = set()
    for p in parts:
        if gd.entities[p["name"]].type not in v.BELTS:
            continue
        vx, vy = g.VECTORS[p["direction"]]
        for t in p["tiles"]:
            n = (t[0] + vx, t[1] + vy)
            if n not in p["tiles"]:
                fed.add(n)
    return fed


def estimate_tiled(gd: GameData, plan: dict, k: int, dx: int, dy: int, inputs: Any = None,
                   world: dict | None = None) -> dict:
    """K copies of the plan (copy i moved i * (dx, dy)), the first copy's belt inputs feeding the
    trunk they share: the estimate of the whole, per copy what it makes, and the first copy that
    makes less than the first (where a trunk runs out)."""
    if not isinstance(k, int) or k < 1:
        raise ValueError(f"k must be a whole number of copies, at least 1, got {k!r}")
    tiled = g.tile(gd, plan, k, dx, dy)
    tin = tiled_inputs(gd, plan, inputs, k, dx, dy)
    G = _analyse(gd, tiled, tin, world)
    n_ent, n_line = len(plan.get("entities") or []), len(plan.get("lines") or [])
    for n in G.nodes:
        if n.part is not None and "ref" in n.part:
            n.copy = _copy_of(n.part["ref"], n_ent, n_line) + 1
        elif n.kind == "sink":
            ref = n.part.get("from", "")
            n.copy = _copy_of(ref.split(" tile")[0], n_ent, n_line) + 1 if "[" in ref else 0
    out = _report(gd, G, copies=k)
    per: list[dict[str, float]] = [dict() for _ in range(k)]
    busy = [[0, 0] for _ in range(k)]
    for n in G.nodes:
        if n.kind == "sink" or (n.kind == "chest" and not n.outs):
            c = n.copy - 1
            if 0 <= c < k:
                for x, r in _inflow(n).items():
                    per[c][x] = per[c].get(x, 0.0) + r
        if n.kind in ("machine", "drill") and 1 <= n.copy <= k:
            full = n.c_max if n.kind == "machine" else n.rate
            busy[n.copy - 1][1] += 1
            if full and n.c >= full * FULL:
                busy[n.copy - 1][0] += 1
    first = {x: r for x, r in per[0].items() if r > EPS}
    copies = []
    short = None
    for c in range(k):
        rec = {"copy": c + 1, "outputs": {x: _r(r) for x, r in sorted(per[c].items())},
               "machines_full": busy[c][0], "machines": busy[c][1]}
        if first:  # the least, per item the first copy makes, of what this copy makes
            share = min(per[c].get(x, 0.0) / r for x, r in first.items())
            rec["of_first"] = _r(share)
            if short is None and c > 0 and share < FULL:
                short = c + 1
        copies.append(rec)
    out["copies"] = copies[:COPIES_CAP]
    out["copies_count"] = k
    out["tiled"] = {"k": k, "dx": dx, "dy": dy, "first_short_copy": short}
    if short is not None:  # what holds the first short copy's machines back
        causes = _Causes(G)
        for n in G.nodes:
            if n.kind in ("machine", "drill") and n.copy == short:
                kind, cause = causes.machine(n)
                if cause is not None:
                    out["tiled"]["why"] = {"machine": n.label, "limited_by": kind, **cause}
                    break
    return out


# ------------------------------------------------------------------ for the validator
JOIN_KINDS = {"side": "side-load", "drop": "drop"}
MAIN_KINDS = ("straight", "turn", "under", "source")


def _drains(gd: GameData, G: _Graph) -> dict[int, set[str] | None]:
    """Per lane: the items something downstream of it takes (None: anything; a belt leaving the
    plan, a chest, an inserter onto another belt). Lanes are not clogged here."""
    lanes = [n for n in G.nodes if n.kind == "lane"]
    accepts: dict[int, set[str] | None] = {}
    drains: dict[int, set[str] | None] = {id(n): set() for n in lanes}
    for _ in range(len(lanes) + 2):
        changed = False
        for n in lanes:
            cur = drains[id(n)]
            if cur is None:
                continue
            new: set[str] | None = set(cur)
            for e in n.outs:
                d = e.dst
                if d.kind == "sink":
                    new = None
                elif d.kind == "inserter":
                    if id(d) not in accepts:
                        accepts[id(d)] = _accepts(gd, d)
                    a = accepts[id(d)]
                    new = None if a is None else new | a
                elif d.kind == "lane":
                    dd = drains[id(d)]
                    new = None if dd is None else new | dd
                if new is None:
                    break
            if new != cur:
                drains[id(n)] = new
                changed = True
        if not changed:
            break
    return drains


def _compass(src: dict, dst: dict) -> str:
    dx, dy = src["x"] - dst["x"], src["y"] - dst["y"]
    if abs(dx) >= abs(dy):
        return "east" if dx > 0 else "west"
    return "south" if dy > 0 else "north"


def junction_risks(gd: GameData, plan: dict, inputs: Any = None, world: dict | None = None
                   ) -> list[dict]:
    """Where something joins a lane (a side-load, an inserter's or a drill's drop, a splitter's
    inputs), what happens once that lane has a gap: {at (the joined belt's ref), part,
    joins_lane, from (the source's ref), kind, items, unwanted?, mixes_with?, why}. unwanted: items
    the source can carry that nothing downstream takes (told only when something downstream
    takes items and nothing takes anything); mixes_with (side-loads and splitters): what the lane
    carries from upstream, when the source brings an item it does not."""
    G = _build(gd, plan, inputs, world)
    for p in G.parts:
        p["_type"] = gd.entities[p["name"]].type
    _propagate(gd, G)
    drains = _drains(gd, G)
    out: list[dict] = []
    for n in G.nodes:
        if n.kind != "lane":
            continue
        d = drains[id(n)]
        straight = [e for e in n.ins if e.kind in MAIN_KINDS]
        groups: dict[int, list[_Edge]] = {}
        order: list[int] = []
        for e in n.ins:
            if e.kind in JOIN_KINDS:
                key = id(e.src.part) if e.src.kind == "lane" else id(e.src)
            elif n.balanced and e.kind == "straight" and \
                    len({id(x.src.part) for x in straight}) > 1:
                key = id(e.src.part)
            else:
                continue
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(e)
        for key in order:
            edges = groups[key]
            e0 = edges[0]
            items: set[str] = set()
            for e in edges:
                items |= e.items
            items.discard(UNKNOWN)
            if not items:
                continue
            main: set[str] = set()
            for e in straight:
                if key != (id(e.src.part) if e.src.kind == "lane" else id(e.src)):
                    main |= e.items
            main.discard(UNKNOWN)
            src = e0.src.part or {}
            lane = LANES[n.lane]
            if e0.kind == "side":
                kind = "side_load"
                how = (f"a side-load from the {_compass(src, n.part)} fills the {lane} lane "
                       "whenever it has a gap")
            elif e0.kind == "drop":
                kind = e0.src.kind  # inserter / drill
                how = f"the {e0.src.name} drops onto the {lane} lane whenever it has a gap"
            else:
                kind = "splitter"
                how = f"the splitter takes this input onto its {lane} lane whenever it has a gap"
            rec: dict[str, Any] = {"at": n.label, "part": n.part, "joins_lane": lane,
                                   "from": e0.src.label, "kind": kind, "items": sorted(items)}
            whys = []
            if d:  # something downstream takes items, nothing takes anything
                bad = sorted(items - d)
                if bad:
                    rec["unwanted"] = bad
                    whys.append(f"consumers downstream take only {', '.join(sorted(d))}, not "
                                f"{', '.join(bad)}: it stays on the lane and blocks it")
            if kind in ("side_load", "splitter") and main and items - main:
                rec["mixes_with"] = sorted(main)
                whys.append(f"the lane already carries {', '.join(sorted(main))} from upstream: "
                            f"{', '.join(sorted(items - main))} mixes in")
            if whys:
                rec["why"] = how + "; " + "; ".join(whys)
                out.append(rec)
    return out



def pickup_items(gd: GameData, plan: dict, inputs: Any = None, world: dict | None = None
                 ) -> dict[str, set[str]]:
    """For each inserter of the plan (its ref as build_plan names it): the items that can reach
    the belt, chest or machine it picks up from. UNKNOWN ("?") among them: some of what feeds it
    comes from outside the plan or a chest nobody named."""
    G = _build(gd, plan, inputs, world)
    for p in G.parts:
        p["_type"] = gd.entities[p["name"]].type
    _propagate(gd, G)
    out: dict[str, set[str]] = {}
    for n in G.nodes:
        if n.kind != "inserter":
            continue
        items: set[str] = set()
        for e in n.ins:
            items |= e.src.out_items
        out[n.label] = items
    return out
