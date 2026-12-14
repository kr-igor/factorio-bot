"""Modules: named map regions (a smelting block, a science line, ...) that partition supply work.

The planner names each part of its base with the `modules` tool: a name, a bounding box
{x1, y1, x2, y2} (map tiles, at most MAX_SIDE per side), what it makes and takes. They are kept
per game lineage in `modules.json` beside the notebook (runs.Run.modules_path).

What they are for (areas.py, tools.py, daemon.py): the supply specialist works one module at a
time.
- Routing: a supply alert's positions (`positions`) pick the module that contains them; an event
  that lists groups or trains in several places (machines_down, construction_stalled,
  train_stuck) is split per module (`split`). A planner's `specialist` task for supply names its
  module, or the positions it names (`text_positions`) pick one. A position in no module goes to
  the whole-map supply specialist, as before modules.
- A module's session: its brief holds the module's box, makes / takes and its own notes
  (`areas/supply/<module>.md`); its lessons are the ones that name no map position or a position
  in or near the box (lessons.prompt_section `box`); area reads with no area (area_status,
  bottlenecks, supply, trace, scan) default to the box (tools.py).
- Each module has its own alert slot and cool-down (areas.AreaWatch), so two modules do not
  block each other; sessions still run one at a time (one character: delegate.py).
- Surfaces: a module lies on one surface (`surface`, default "nauvis": stored modules without one
  are Nauvis's). An event is routed only to the modules of its own `surface`.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_SIDE = 256   # area_status / bottlenecks / supply read at most 256 tiles per side
MAX_MODULES = 40
MAX_ITEMS = 12
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
NEAR_TILES = 32  # a lesson naming a position this close to a module's box is that module's
HOME = "nauvis"  # the surface of a module, event or plan that names none


class ModuleError(ValueError):
    pass


@dataclass(frozen=True)
class Module:
    name: str
    x1: float
    y1: float
    x2: float
    y2: float
    makes: tuple[str, ...] = ()
    takes: tuple[str, ...] = ()
    surface: str = HOME

    @property
    def box(self) -> dict:
        return {"x1": self.x1, "y1": self.y1, "x2": self.x2, "y2": self.y2}

    @property
    def area(self) -> float:
        return (self.x2 - self.x1) * (self.y2 - self.y1)

    @property
    def centre(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2)

    @property
    def radius(self) -> int:
        """The radius of a circle around the centre that covers the box (whole tiles)."""
        return math.ceil(math.hypot(self.x2 - self.x1, self.y2 - self.y1) / 2)

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        return (self.x1 - margin <= x <= self.x2 + margin
                and self.y1 - margin <= y <= self.y2 + margin)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name, "box": self.box}
        if self.makes:
            out["makes"] = list(self.makes)
        if self.takes:
            out["takes"] = list(self.takes)
        if self.surface != HOME:
            out["surface"] = self.surface
        return out

    def brief(self) -> str:
        """The module's lines in a specialist's brief."""
        b = self.box
        out = (f"Module: {self.name}, box x {_n(b['x1'])}..{_n(b['x2'])}, "
               f"y {_n(b['y1'])}..{_n(b['y2'])}")
        if self.surface != HOME:
            out += f" on {self.surface}"
        if self.makes:
            out += f"; makes {', '.join(self.makes)}"
        if self.takes:
            out += f"; takes {', '.join(self.takes)}"
        return out + "."


def _n(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _items(v: Any, what: str) -> tuple[str, ...]:
    if v is None:
        return ()
    if not isinstance(v, list) or len(v) > MAX_ITEMS or not all(
            isinstance(i, str) and 0 < len(i) <= 64 for i in v):
        raise ModuleError(f"{what} must be a list of at most {MAX_ITEMS} item names")
    return tuple(dict.fromkeys(i.strip() for i in v))


def make(name: Any, box: Any, makes: Any = None, takes: Any = None,
         surface: Any = None) -> Module:
    """A checked Module from a tool's arguments (ModuleError says what is wrong)."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ModuleError("name must be 1 to 32 characters: lower-case letters, digits, - and _, "
                          f"e.g. \"iron-smelting\"; got {name!r}")
    if isinstance(box, list) and len(box) == 4:
        box = dict(zip(("x1", "y1", "x2", "y2"), box))
    if not isinstance(box, dict) or not all(_num(box.get(k)) for k in ("x1", "y1", "x2", "y2")):
        raise ModuleError("box must be {x1, y1, x2, y2} in map tiles (left, top, right, bottom)")
    x1, y1, x2, y2 = (float(box[k]) for k in ("x1", "y1", "x2", "y2"))
    if not (x2 > x1 and y2 > y1):
        raise ModuleError("box: x2 must be greater than x1 and y2 greater than y1")
    if x2 - x1 > MAX_SIDE or y2 - y1 > MAX_SIDE:
        raise ModuleError(f"box: at most {MAX_SIDE} tiles per side (one module is one part of "
                          "the base: split a bigger one)")
    if surface is not None and not (isinstance(surface, str) and 0 < len(surface) <= 64):
        raise ModuleError("surface must be a surface name, e.g. \"vulcanus\"")
    return Module(name, *(int(v) if v.is_integer() else v for v in (x1, y1, x2, y2)),
                  makes=_items(makes, "makes"), takes=_items(takes, "takes"),
                  surface=surface or HOME)


# ------------------------------------------------------------------ the store

def load(path: Path | None) -> list[Module]:
    """The game's modules; [] when none (or the file can't be read)."""
    if path is None:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for m in raw.get("modules") or [] if isinstance(raw, dict) else []:
        try:
            out.append(make(m.get("name"), m.get("box"), m.get("makes"), m.get("takes"),
                            m.get("surface")))
        except (ModuleError, AttributeError):
            continue
    return out


def save(path: Path, modules: list[Module]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"modules": [m.to_dict() for m in modules]}, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def put(modules: list[Module], m: Module) -> tuple[list[Module], bool]:
    """The list with `m` added or replacing the one of its name; (list, replaced)."""
    replaced = any(x.name == m.name for x in modules)
    if not replaced and len(modules) >= MAX_MODULES:
        raise ModuleError(f"at most {MAX_MODULES} modules: delete or merge some first")
    return [m if x.name == m.name else x for x in modules] + ([] if replaced else [m]), replaced


def find(modules: list[Module], name: Any) -> Module | None:
    return next((m for m in modules if m.name == name), None)


def overlaps(modules: list[Module], m: Module) -> list[str]:
    """Names of other modules whose boxes overlap m's (allowed; the smaller box wins a point)."""
    return [x.name for x in modules if x.name != m.name and x.surface == m.surface
            and x.x1 < m.x2 and m.x1 < x.x2 and x.y1 < m.y2 and m.y1 < x.y2]


# ------------------------------------------------------------------ routing

def on_surface(modules: list[Module], surface: Any) -> list[Module]:
    """The modules of a surface (None: Nauvis, HOME)."""
    s = surface if isinstance(surface, str) and surface else HOME
    return [m for m in modules if m.surface == s]


def module_at(modules: list[Module], x: float, y: float,
              surface: Any = None) -> Module | None:
    """The module whose box holds (x, y) on `surface` (None: any surface): the smallest when
    boxes overlap; None: none."""
    if surface is not None:
        modules = on_surface(modules, surface)
    inside = [m for m in modules if m.contains(x, y)]
    return min(inside, key=lambda m: m.area) if inside else None


def _pos(v: Any) -> tuple[float, float] | None:
    if isinstance(v, dict) and _num(v.get("x")) and _num(v.get("y")):
        return float(v["x"]), float(v["y"])
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(_num(c) for c in v):
        return float(v[0]), float(v[1])
    return None


# the fields of an event (or of one of its groups / trains) that say where it is, best first
POSITION_KEYS = ("at", "line_at", "enters_at", "position", "example")
GROUP_KEYS = ("groups", "trains")  # events that list several places: split per module


def positions(event: Any) -> list[tuple[float, float]]:
    """Where an event (or one group of it) is: its position fields and its places."""
    if not isinstance(event, dict):
        return []
    out = [p for p in (_pos(event.get(k)) for k in POSITION_KEYS) if p is not None]
    for place in event.get("places") or []:
        p = _pos(place)
        if p is not None:
            out.append(p)
    return out


def module_of(modules: list[Module], event: Any) -> Module | None:
    """The module of an event or group: the module of its first position; None when it has
    none or lies in no module."""
    pos = positions(event)
    return module_at(modules, *pos[0]) if pos and modules else None


def split(modules: list[Module], event: dict) -> list[tuple[str | None, dict]]:
    """An event as (module name or None, the event's part there). An event with groups or
    trains is split by where each one is (a part per module, its count the sum of its groups');
    any other the module of its position. Only the modules of the event's surface count. No
    modules there: [(None, event)]."""
    modules = on_surface(modules, event.get("surface"))
    if not modules:
        return [(None, event)]
    key = next((k for k in GROUP_KEYS if isinstance(event.get(k), list) and event[k]), None)
    if key is None:
        m = module_of(modules, event)
        return [(m.name if m else None, event)]
    parts: dict[str | None, list] = {}
    for g in event[key]:
        m = module_of(modules, g)
        parts.setdefault(m.name if m else None, []).append(g)
    if len(parts) == 1:
        return [(next(iter(parts)), event)]
    out = []
    for name, groups in parts.items():
        e = {k: v for k, v in event.items() if k not in (key, "more_groups")}
        e[key] = groups
        counts = [g.get("count") for g in groups]
        e["count"] = sum(c for c in counts if _num(c)) if all(_num(c) for c in counts) \
            else len(groups)
        out.append((name, e))
    return out


_TEXT_POS = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)"
                       r"|(?<![a-z0-9_])x\s*[=:]\s*(-?\d+(?:\.\d+)?)\s*,?\s*y\s*[=:]\s*"
                       r"(-?\d+(?:\.\d+)?)")


def text_positions(text: str) -> list[tuple[float, float]]:
    """Map positions a text names: "(12, -40)", "x=12, y=-40"."""
    out = []
    for m in _TEXT_POS.finditer((text or "").lower()):
        a, b = (m.group(1), m.group(2)) if m.group(1) is not None else (m.group(3), m.group(4))
        out.append((float(a), float(b)))
    return out


def module_for_text(modules: list[Module], text: str) -> Module | None:
    """The one module every position a text names lies in; None when it names none, or
    positions in no module or in several."""
    found = {(m.name if m else None) for m in
             (module_at(modules, x, y) for x, y in text_positions(text))}
    if len(found) != 1 or None in found:
        return None
    return find(modules, found.pop())


def near(m: Module, text: str, margin: float = NEAR_TILES) -> bool | None:
    """Whether a text names a position in or near the module's box; None when it names none."""
    pos = text_positions(text)
    if not pos:
        return None
    return any(m.contains(x, y, margin) for x, y in pos)


def slot(area: str, module: str | None) -> str:
    """An alert slot (areas.AreaWatch): the area, or `area/module`."""
    return f"{area}/{module}" if module else area


def unslot(s: str) -> tuple[str, str | None]:
    area, _, module = s.partition("/")
    return area, module or None
