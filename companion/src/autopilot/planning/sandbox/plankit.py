"""plankit: plan JSON, coordinate arithmetic and prototype facts for a plan script.

Every function answers a question or builds or moves what the caller names. None of them picks
an entity, a count, a position, a direction or a recipe: the design is the caller's.

Conventions (the game's, the same as the planning tools'):
- Map x grows east and y grows south. Tile (tx, ty) is the square from its north-west corner
  tx, ty; its centre is half a tile in from that corner on both axes.
- Directions are the strings "north", "east", "south" and "west"; north is the default.
- An entity's size is its width and height facing north or south, swapped facing east or west.
- A plan entry's x, y is the entity's centre. The game snaps it: on an axis of odd size to the
  centre of the tile holding it, on an axis of even size to the nearest tile corner.
- Prototype vectors (inserter pickup and drop, drill drop) are offsets from the entity's
  centre; they turn clockwise with the entity.
- Errors raise ValueError or TypeError naming the call and the bad value.

Stdlib only. Loaded only inside the sandbox child, which calls _load(facts) with the run's
prototype facts (planning/script.py, facts()) before the script runs.
"""
import math

NORTH = "north"
EAST = "east"
SOUTH = "south"
WEST = "west"
DIRECTIONS = (NORTH, EAST, SOUTH, WEST)

_VECTORS = {NORTH: (0, -1), EAST: (1, 0), SOUTH: (0, 1), WEST: (-1, 0)}
_EPS = 1e-6
_FOOTPRINT_EPS = 0.01
_UG_TYPES = ("input", "output")
_BELT = "transport-belt"

_facts = None


def _load(facts):
    """Called by the sandbox child before the script runs; out of the script's reach."""
    global _facts
    _facts = facts


# --- checks and small helpers (private) -------------------------------------------------------------

def _fail(fn, message, kind=ValueError):
    raise kind(f"{fn}: {message}")


def _section(fn, key):
    if not isinstance(_facts, dict) or not isinstance(_facts.get(key), dict):
        _fail(fn, "no prototype facts were loaded", RuntimeError)
    return _facts[key]


def _name(fn, value, what="name"):
    if type(value) is not str:
        _fail(fn, f"{what} must be a string, got {type(value).__name__}", TypeError)
    return value


def _proto(fn, name):
    _name(fn, name)
    p = _section(fn, "entities").get(name)
    if p is None:
        _fail(fn, f"unknown entity name {name!r}")
    return p


def _of_kind(fn, name, kinds, what):
    p = _proto(fn, name)
    if p["type"] not in kinds:
        _fail(fn, f"{name!r} is a {p['type']}, not {what}")
    return p


def _number(fn, value, what):
    if type(value) not in (int, float) or not math.isfinite(value):
        _fail(fn, f"{what} must be a finite number, got {value!r}"[:200], TypeError)
    return value


def _whole(fn, value, what):
    _number(fn, value, what)
    if value != math.floor(value):
        _fail(fn, f"{what} must be a whole number, got {value!r}")
    return int(value)


def _direction(fn, value, what="direction"):
    if value is None:
        return NORTH
    if value not in DIRECTIONS:
        _fail(fn, f"{what} must be one of {', '.join(DIRECTIONS)}, got {value!r}"[:200])
    return value


def _point(fn, value, what):
    """A point given as a pair [x, y] or a dict {x, y}: (x, y)."""
    if type(value) is dict and set(value) == {"x", "y"}:
        x, y = value["x"], value["y"]
    elif type(value) in (list, tuple) and len(value) == 2:
        x, y = value
    else:
        _fail(fn, f"{what} must be a pair [x, y] or a dict {{x, y}}, got {value!r}"[:200],
              TypeError)
    return _number(fn, x, f"{what} x"), _number(fn, y, f"{what} y")


def _num(v):
    """A coordinate for output: whole numbers as ints, no negative zero, no float noise."""
    v = round(v, 6) + 0.0
    return int(v) if v == int(v) else v


def _turn_vector(x, y, direction):
    for _ in range(DIRECTIONS.index(direction)):
        x, y = -y, x
    return x + 0.0, y + 0.0


def _size_facing(p, direction):
    w, h = p["size"]
    return (h, w) if direction in (EAST, WEST) else (w, h)


def _snap_axis(v, size):
    if size % 2 == 0:
        return float(math.floor(v + 0.5))
    return math.floor(v) + 0.5


def _snap(p, x, y, direction):
    w, h = _size_facing(p, direction)
    return _snap_axis(x, w), _snap_axis(y, h)


def _tile_of(x, y):
    return math.floor(x + _EPS), math.floor(y + _EPS)


def _footprint(p, x, y, direction):
    """The tiles the entity's collision box reaches into once placed (snapped, turned)."""
    sx, sy = _snap(p, x, y, direction)
    a, b, c, d = p["box"]
    corners = [_turn_vector(px, py, direction) for px, py in ((a, b), (c, d))]
    xs, ys = [q[0] for q in corners], [q[1] for q in corners]
    x1, y1, x2, y2 = sx + min(xs), sy + min(ys), sx + max(xs), sy + max(ys)
    m = _FOOTPRINT_EPS
    tx1, ty1 = math.floor(x1 + m), math.floor(y1 + m)
    tx2, ty2 = math.ceil(x2 - m), math.ceil(y2 - m)
    tx2, ty2 = max(tx2, tx1 + 1), max(ty2, ty1 + 1)
    return [(tx, ty) for ty in range(ty1, ty2) for tx in range(tx1, tx2)]


def _line_entity(fn, item):
    _name(fn, item, "item")
    rec = _section(fn, "items").get(item)
    name = rec.get("place_result") if rec is not None else None
    if not name or name not in _section(fn, "entities"):
        _fail(fn, f"item {item!r} places no entity")
    return name


def _entries(fn, entries):
    """(kind, entities, lines, order) from a plan dict or a list of plan entries."""
    if type(entries) is dict:
        extra = [k for k in entries if k not in ("entities", "lines")]
        if extra:
            _fail(fn, f"a plan holds only 'entities' and 'lines', not {extra[0]!r}"[:200])
        ents, lines = entries.get("entities") or [], entries.get("lines") or []
        if type(ents) not in (list, tuple) or type(lines) not in (list, tuple):
            _fail(fn, "a plan's entities and lines must be lists", TypeError)
        return "plan", list(ents), list(lines), None
    if type(entries) not in (list, tuple):
        _fail(fn, f"give a plan dict or a list of entries, not a {type(entries).__name__}",
              TypeError)
    ents, lines, order = [], [], []
    for e in entries:
        if type(e) is dict and "from" in e:
            order.append(("l", len(lines)))
            lines.append(e)
        else:
            order.append(("e", len(ents)))
            ents.append(e)
    return "list", ents, lines, order


def _check_entity(fn, i, e):
    where = f"entities[{i}]"
    if type(e) is not dict:
        _fail(fn, f"{where} must be a dict, not a {type(e).__name__}", TypeError)
    if "name" not in e or "x" not in e or "y" not in e:
        _fail(fn, f"{where} needs name, x and y")
    p = _proto(fn, e["name"])
    d = _direction(fn, e.get("direction"), f"{where}.direction")
    _number(fn, e["x"], f"{where}.x")
    _number(fn, e["y"], f"{where}.y")
    return p, d


def _check_line(fn, j, line):
    where = f"lines[{j}]"
    if type(line) is not dict or not {"item", "from", "to"} <= set(line):
        _fail(fn, f"{where} needs item, from and to")
    name = _line_entity(fn, line["item"])
    a = _point(fn, line["from"], f"{where}.from")
    b = _point(fn, line["to"], f"{where}.to")
    if line.get("direction"):
        _direction(fn, line["direction"], f"{where}.direction")
    return name, a, b


def _line_tiles_at_ends(fn, j, line):
    """The tiles the first and the last entity of a line cover (a line is one entity repeated
    along a straight row of tiles, so these two bound it)."""
    name, a, b = _check_line(fn, j, line)
    p = _section(fn, "entities")[name]
    (ax, ay), (bx, by) = _tile_of(*a), _tile_of(*b)
    sx, sy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
    d = NORTH
    if p["type"] == _BELT:
        d = line.get("direction") or next(
            (k for k, v in _VECTORS.items() if v == (sx, sy)), NORTH)
    out = []
    for tx, ty in ((ax, ay), (bx, by)):
        out.extend(_footprint(p, tx + 0.5, ty + 0.5, d))
    return out


def _all_tiles(fn, ents, lines):
    tiles = []
    for i, e in enumerate(ents, 1):
        p, d = _check_entity(fn, i, e)
        tiles.extend(_footprint(p, e["x"], e["y"], d))
    for j, line in enumerate(lines, 1):
        tiles.extend(_line_tiles_at_ends(fn, j, line))
    return tiles


def _rect(tiles):
    if not tiles:
        return None
    return {"x1": min(t[0] for t in tiles), "y1": min(t[1] for t in tiles),
            "x2": max(t[0] for t in tiles) + 1, "y2": max(t[1] for t in tiles) + 1}


def _map_point(x, y, quarters, flip, px, py):
    x, y = x - px, y - py
    if flip:
        x = -x
    for _ in range(quarters):
        x, y = -y, x
    return x + px, y + py


def _map_direction(d, quarters, flip):
    if flip and d in (EAST, WEST):
        d = DIRECTIONS[(DIRECTIONS.index(d) + 2) % 4]
    return DIRECTIONS[(DIRECTIONS.index(d) + quarters) % 4]


def _move(fn, entries, quarters, flip, dx, dy, about):
    """The caller's entries mirrored (first), turned clockwise by `quarters`, then moved by whole
    tiles. about None: in place (the bounding box keeps its north-west corner), as plan_transform
    does; else about the point given (no re-anchoring)."""
    kind, ents, lines, order = _entries(fn, entries)
    if about is None:
        box = _rect(_all_tiles(fn, ents, lines))
        if box is None:
            return {k: list(entries.get(k) or []) for k in entries} if kind == "plan" else []
        px, py = box["x1"], box["y1"]
    else:
        px, py = about

    def entry(e, x, y, d):
        out = dict(e)
        out["x"], out["y"] = x, y
        if "direction" in e or d != NORTH:
            out["direction"] = d
        return out

    new_ents = []
    for i, e in enumerate(ents, 1):
        p, d = _check_entity(fn, i, e)
        x, y = _snap(p, e["x"], e["y"], d)
        x, y = _map_point(x, y, quarters, flip, px, py)
        new_ents.append(entry(e, x, y, _map_direction(d, quarters, flip)))
    new_lines = []
    for j, line in enumerate(lines, 1):
        _, a, b = _check_line(fn, j, line)
        new = dict(line)
        for k, pt in (("from", a), ("to", b)):
            t = _tile_of(*pt)
            x, y = _map_point(t[0] + 0.5, t[1] + 0.5, quarters, flip, px, py)
            new[k] = {"x": x, "y": y}
        if line.get("direction"):
            new["direction"] = _map_direction(line["direction"], quarters, flip)
        new_lines.append(new)

    sx, sy = dx, dy
    if about is None:
        nb = _rect(_all_tiles(fn, new_ents, new_lines))
        sx, sy = px - nb["x1"] + dx, py - nb["y1"] + dy
    new_ents = [dict(e, x=_num(e["x"] + sx), y=_num(e["y"] + sy)) for e in new_ents]
    new_lines = [dict(ln, **{"from": {"x": _num(ln["from"]["x"] + sx),
                                      "y": _num(ln["from"]["y"] + sy)},
                             "to": {"x": _num(ln["to"]["x"] + sx),
                                    "y": _num(ln["to"]["y"] + sy)}})
                 for ln in new_lines]
    if kind == "list":
        return [new_ents[i] if k == "e" else new_lines[i] for k, i in order]
    out = {}
    if "entities" in entries or not new_lines:
        out["entities"] = new_ents
    if new_lines or "lines" in entries:
        out["lines"] = new_lines
    return out


# --- directions and coordinates ----------------------------------------------------------------------

def turn(d, quarter_turns):
    """d turned clockwise by quarter_turns (negative: anticlockwise)."""
    d = _direction("turn", d, "d")
    q = _whole("turn", quarter_turns, "quarter_turns")
    return DIRECTIONS[(DIRECTIONS.index(d) + q) % 4]


def opposite(d):
    """The direction opposite d."""
    d = _direction("opposite", d, "d")
    return DIRECTIONS[(DIRECTIONS.index(d) + 2) % 4]


def step(d):
    """The unit vector (dx, dy) of d; north is negative y."""
    return _VECTORS[_direction("step", d, "d")]


def centre(name, tx, ty, direction=NORTH):
    """The x, y placing name with its north-west tile at (tx, ty)."""
    p = _proto("centre", name)
    d = _direction("centre", direction)
    tx, ty = _whole("centre", tx, "tx"), _whole("centre", ty, "ty")
    w, h = _size_facing(p, d)
    return _num(tx + w / 2), _num(ty + h / 2)


def tiles(name, x, y, direction=NORTH):
    """The tiles (tx, ty) name covers placed at x, y (snapped)."""
    p = _proto("tiles", name)
    d = _direction("tiles", direction)
    return _footprint(p, _number("tiles", x, "x"), _number("tiles", y, "y"), d)


def bbox(entries):
    """The tile-corner box {x1, y1, x2, y2} around the entries' tiles, or None."""
    _, ents, lines, _ = _entries("bbox", entries)
    return _rect(_all_tiles("bbox", ents, lines))


# --- prototype facts ---------------------------------------------------------------------------------

def size(name):
    """(width, height) in tiles, facing north."""
    w, h = _proto("size", name)["size"]
    return w, h


def kind(name):
    """The prototype type of name."""
    return _proto("kind", name)["type"]


def inserter(name, direction=NORTH):
    """{pickup, drop}: offsets (dx, dy) from the inserter's centre."""
    p = _of_kind("inserter", name, ("inserter",), "an inserter")
    d = _direction("inserter", direction)
    out = {}
    for k in ("pickup", "drop"):
        if k in p:
            vx, vy = _turn_vector(p[k][0], p[k][1], d)
            out[k] = (_num(vx), _num(vy))
    return out


def underground_max(name):
    """{max_distance, max_between}: a pair's reach, tiles apart and between."""
    p = _proto("underground_max", name)
    dist = p.get("underground")
    if not dist:
        _fail("underground_max", f"{name!r} is a {p['type']}, not an underground belt or pipe")
    return {"max_distance": dist, "max_between": dist - 1}


def pole(name):
    """{wire_reach, supply_area_distance} of a pole."""
    p = _of_kind("pole", name, ("electric-pole",), "an electric pole")
    return {"wire_reach": p.get("wire_reach"),
            "supply_area_distance": p.get("supply_area_distance")}


def belt_speed(name):
    """Items per second a belt, underground or splitter moves (both lanes)."""
    p = _proto("belt_speed", name)
    if p.get("belt_items_per_s") is None:
        _fail("belt_speed", f"{name!r} is a {p['type']}, not a belt")
    return p["belt_items_per_s"]


def machine(name):
    """{crafting_speed, categories, module_slots} of a crafting machine."""
    p = _proto("machine", name)
    if p.get("crafting_speed") is None:
        _fail("machine", f"{name!r} is a {p['type']}, not a crafting machine")
    return {"crafting_speed": p["crafting_speed"], "categories": list(p.get("categories") or []),
            "module_slots": p.get("module_slots", 0)}


def recipe(name):
    """{seconds, categories, ingredients, products}; each {name, amount, type}."""
    _name("recipe", name)
    r = _section("recipe", "recipes").get(name)
    if r is None:
        _fail("recipe", f"unknown recipe name {name!r}")
    return {"seconds": r["seconds"], "categories": list(r["categories"]),
            "ingredients": [dict(a) for a in r["ingredients"]],
            "products": [dict(a) for a in r["products"]]}


def drill(name, direction=NORTH):
    """{mining_area_radius, mining_speed, categories, drop (an offset)}."""
    p = _of_kind("drill", name, ("mining-drill",), "a mining drill")
    d = _direction("drill", direction)
    out = {"mining_area_radius": p.get("mining_area_radius"),
           "mining_speed": p.get("mining_speed"),
           "categories": list(p.get("resource_categories") or [])}
    if "drop" in p:
        vx, vy = _turn_vector(p["drop"][0], p["drop"][1], d)
        out["drop"] = (_num(vx), _num(vy))
    return out


# --- plan entries --------------------------------------------------------------------------------

def entity(name, x, y, direction=None, recipe=None, type=None, item=None, module_items=None):
    """One plan entity (names checked)."""
    fn = "entity"
    _proto(fn, name)
    out = {"name": name, "x": _number(fn, x, "x"), "y": _number(fn, y, "y")}
    if direction is not None:
        out["direction"] = _direction(fn, direction)
    if recipe is not None:
        _name(fn, recipe, "recipe")
        if recipe not in _section(fn, "recipes"):
            _fail(fn, f"unknown recipe name {recipe!r}")
        out["recipe"] = recipe
    if type is not None:
        if type not in _UG_TYPES:
            _fail(fn, f"type must be input or output (an underground belt's end), got {type!r}"
                  [:200])
        out["type"] = type
    if item is not None:
        _name(fn, item, "item")
        if item not in _section(fn, "items"):
            _fail(fn, f"unknown item name {item!r}")
        out["item"] = item
    if module_items is not None:
        if _type_of(module_items) is not dict or not module_items:
            _fail(fn, "module_items must be a non-empty dict {module: count}", TypeError)
        for k, n in module_items.items():
            _name(fn, k, "item")
            if k not in _section(fn, "items"):
                _fail(fn, f"unknown item name {k!r}")
            if _type_of(n) is not int or n < 1:
                _fail(fn, f"module_items[{k!r}] must be a positive int, got {n!r}"[:200])
        out["module_items"] = dict(module_items)
    return out


_type_of = type  # entity() shadows `type` with its own argument


def line(item, start, end, direction=None, underground=None):
    """One straight plan line; start, end: [x, y] or {x, y}."""
    fn = "line"
    _line_entity(fn, item)
    a, b = _point(fn, start, "start"), _point(fn, end, "end")
    if abs(a[0] - b[0]) >= 1 and abs(a[1] - b[1]) >= 1:
        _fail(fn, "start and end must share a row or a column (a line is straight)")
    out = {"item": item, "from": {"x": a[0], "y": a[1]}, "to": {"x": b[0], "y": b[1]}}
    if direction is not None:
        out["direction"] = _direction(fn, direction)
    if underground is not None:
        if underground is not True and underground is not False:
            _fail(fn, f"underground must be True or False, got {underground!r}"[:200], TypeError)
        out["underground"] = underground
    return out


def plan(entities, lines=None):
    """The plan {entities, lines} for layout to return."""
    fn = "plan"
    ents = list(entities or [])
    lns = list(lines or [])
    for i, e in enumerate(ents, 1):
        _check_entity(fn, i, e)
    for j, ln in enumerate(lns, 1):
        _check_line(fn, j, ln)
    return {"entities": ents, "lines": lns}


# --- moving the caller's entries (as many out as in) ------------------------------------------

def shift(entries, dx, dy):
    """The entries (a plan or a list) moved by whole tiles, snapped first."""
    dx, dy = _whole("shift", dx, "dx"), _whole("shift", dy, "dy")
    return _move("shift", entries, 0, False, dx, dy, None)


def rotate(entries, quarter_turns, about=None):
    """The entries turned clockwise; about None keeps the box's north-west corner."""
    fn = "rotate"
    q = _whole(fn, quarter_turns, "quarter_turns") % 4
    if about is not None:
        about = _point(fn, about, "about")
        if (about[0] * 2) % 2 != (about[1] * 2) % 2 or (about[0] * 2) % 1:
            _fail(fn, "about must be a tile corner or a tile centre")
    return _move(fn, entries, q, False, 0, 0, about)


def mirror(entries, about_x=None):
    """The entries mirrored east to west; about_x None keeps the box."""
    fn = "mirror"
    about = None
    if about_x is not None:
        ax = _number(fn, about_x, "about_x")
        if (ax * 2) % 1:
            _fail(fn, "about_x must be a whole or a half number")
        about = (ax, 0)
    return _move(fn, entries, 0, True, 0, 0, about)
