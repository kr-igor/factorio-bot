"""Claude's own stored plans, the bill of materials of a plan, and build_plan's chunking.

The store (PlanStore) keeps plans Claude saved under names, one JSON file per plan, in the
directory of the game's lineage (runs.Run.plans_dir: `<runs_dir>/lineages/<lineage_id>/plans/`).
The lineage id is created with the fresh map and carried by that game's saves, so a resumed run or
a run from one of the game's checkpoint saves sees the plans, and a new fresh map starts with an
empty store (the player's rule: Claude's own templates are fine, scoped to the game; nothing is
ever preloaded from other games, the repo or the people running it). The store only holds what
Claude saved (plan_save, or save_as on plan_transform / plan_tile / route / script_run). A plan
saved from one of Claude's scripts carries `source: {script, params, code_sha256, plan_sha256}`
(plan_source); deleting the script leaves the plan and its source as they are.

Everything else here is pure and deterministic (no RCON, no clock): GameData, a plan (build_plan's
format), the world (ap_tiles as GameClient.tiles merges it) and the character's inventory in,
plain dicts out.

- `progress(gd, plan, world)`: which of the plan's entities stand in the world exactly as planned
  (name, snapped position, the direction where it matters (DIRECTED, the same list as
  build_plan.lua's skip_built), an underground belt's end when the plan gives one), and which of
  those machines still lack their planned recipe or module_items (ap_tiles' `modules`). Lines
  count per tile as build_plan lays them.
- `bill(gd, plan, world?, inventory?)`: the items of the whole plan and of what is not built
  yet (module_items count as items: a built machine's only what it lacks); against the inventory: what is short, the slots it needs, and the raw materials behind the
  short items (hand-crafting recipes followed down to plates and other smelted or mined items,
  the ore behind the plates, the hand-crafting seconds at crafting speed 1; held intermediates
  are used first).
- `next_chunk(gd, plan, world, inventory, position)`: the next build_plan command for a stored
  plan: the not-yet-built entries the character holds the items for, nearest the character first
  (greedy nearest neighbour), at most CHUNK_CAP entities (the mod's cap; a line counts as every
  entity it expands to, and goes whole: the mod skips its tiles already built), with the mapping
  back to the plan's own entry numbers. Resuming after a crash, a cap or a new session is just
  asking again: what is built is read from the world, never remembered.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from autopilot.planning import geometry as g
from autopilot.planning.gamedata import GameData

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_STORED_ENTRIES = 2000  # entities + lines in one stored plan
CHUNK_CAP = 300  # build_plan's cap per command (the mod's MAX_ENTRIES), lines expanded
LIST_CAP = 20
# No cap on the number of stored plans (the player, 2026-12-09, as for scripts): only a plan's
# size is bounded, and plan_list pages its listing.
SOURCE_KEYS = ("script", "params", "code_sha256", "plan_sha256")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Entity types whose direction is part of "built as planned" (build_plan.lua's DIRECTED, plus
# assembling machines with fluid boxes there too).
DIRECTED = frozenset({"transport-belt", "underground-belt", "splitter", "inserter", "mining-drill",
                      "offshore-pump", "boiler", "generator", "pipe-to-ground", "pump",
                      "storage-tank", "loader", "loader-1x1"})


# ------------------------------------------------------------------ the store

class PlanStore:
    """Plans by name in one directory (the game lineage's). Files are written atomically; the
    directory is private (0700) like the run directories."""

    def __init__(self, root: Path):
        self.root = Path(root)

    @staticmethod
    def check_name(name: Any) -> str:
        """The name, lower-cased (names are case-blind: "feedA" is "feeda")."""
        if not isinstance(name, str) or not NAME_RE.match(name.lower()):
            raise ValueError(f"a plan name is 1 to 64 lowercase letters, digits, - and _ "
                             f"(starting with a letter or digit), got {name!r}")
        return name.lower()

    def _path(self, name: str) -> Path:
        return self.root / f"{self.check_name(name)}.json"

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.stem for p in self.root.glob("*.json") if NAME_RE.match(p.stem))

    def exists(self, name: str) -> bool:
        return self._path(name).is_file()

    def save(self, name: str, record: dict) -> dict:
        """Store `record` ({plan, source?, ...}) under `name` (replacing a plan of that name).
        A `source` must be plan_source's form (ValueError otherwise)."""
        path = self._path(name)
        if record.get("source") is not None:
            src = record["source"]
            if not isinstance(src, dict) or set(src) != set(SOURCE_KEYS):
                raise ValueError(f"source must be {{{', '.join(SOURCE_KEYS)}}}")
            record = {**record, "source": plan_source(**src)}
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        rec = {"name": self.check_name(name), **record}
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(rec, separators=(",", ":"), ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)
        return rec

    def load(self, name: str) -> dict:
        path = self._path(name)
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(name) from None
        if not isinstance(rec, dict) or not isinstance(rec.get("plan"), dict):
            raise KeyError(name)
        return rec

    def delete(self, name: str) -> bool:
        path = self._path(name)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False


def plan_source(script: str, params: dict, code_sha256: str, plan_sha256: str) -> dict:
    """Where a stored plan came from when one of Claude's scripts made it: the script's name,
    the params it ran with (defaults filled), and the sha256 of the code and of the plan.
    Raises ValueError."""
    if not isinstance(script, str) or not NAME_RE.match(script):
        raise ValueError(f"source.script must be a script name, got {script!r}")
    if not isinstance(params, dict):
        raise ValueError(f"source.params must be an object, got {params!r}")
    for k, v in (("code_sha256", code_sha256), ("plan_sha256", plan_sha256)):
        if not isinstance(v, str) or not SHA256_RE.match(v):
            raise ValueError(f"source.{k} must be a sha256 (64 hex digits), got {v!r}")
    return {"script": script, "params": params, "code_sha256": code_sha256,
            "plan_sha256": plan_sha256}


def source_of(record: dict) -> dict | None:
    """A stored plan's source (plan_source's form), or None for a plan no script made."""
    src = record.get("source")
    if not isinstance(src, dict) or set(src) != set(SOURCE_KEYS):
        return None
    try:
        return plan_source(**src)
    except ValueError:
        return None


def summary(gd: GameData, plan: dict) -> dict:
    """entries (entities + lines as given), entities (lines expanded), bbox, width, height and
    counts per name."""
    a = g.area(gd, plan)
    return {"entries": len(plan.get("entities") or []) + len(plan.get("lines") or []),
            "entities": a["entities"], "bbox": a["bbox"], "width": a["width"],
            "height": a["height"], "names": a["names"]}


def check_summary(result: dict) -> dict:
    """A validation result in brief: ok, error / warning counts, counts per code."""
    return {"ok": result.get("ok"), "errors": result.get("errors_count", 0),
            "warnings": result.get("warnings_count", 0), "codes": result.get("counts", {})}


# ------------------------------------------------------------------ what is built

def _round(v: float) -> float:
    return round(float(v), 2)


def direction_matters(gd: GameData, name: str) -> bool:
    e = gd.entities.get(name)
    if e is None:
        return False
    return e.type in DIRECTED or (e.type == "assembling-machine" and g.holds_fluid(gd, name))


def _key(gd: GameData, name: str, x: float, y: float, direction: str | None) -> tuple:
    d = (direction or "north") if direction_matters(gd, name) else None
    return name, _round(x), _round(y), d


def world_entities(gd: GameData, world: dict | None) -> dict[tuple, list[dict]]:
    """The world's entities of the character's force (no `force` field) by key."""
    out: dict[tuple, list[dict]] = {}
    for e in (world or {}).get("entities") or []:
        if not isinstance(e, dict) or e.get("force") or e.get("name") not in gd.entities:
            continue
        try:
            k = _key(gd, e["name"], e["x"], e["y"], e.get("direction"))
        except (KeyError, TypeError, ValueError):
            continue
        out.setdefault(k, []).append(e)
    return out


def item_for(gd: GameData, part: dict) -> str:
    """The item that builds a plan entry: its own `item`, else the first that places it."""
    if part.get("item"):
        return part["item"]
    proto = gd.entities.get(part["name"])
    placed = proto.placed_by if proto is not None else ()
    if placed:
        return placed[0]
    if part["name"] in gd.items:
        return part["name"]
    raise ValueError(f"{part.get('ref', part['name'])}: {part['name']} is not built from an item")


def _units(gd: GameData, plan: dict, world: dict | None = None) -> list[dict]:
    """The plan's entries as build units: an entity, or a whole line (its expanded parts, laid
    against the world as build_plan lays them: validate's expansion). Unknown names: ValueError."""
    from autopilot.planning import validate as v
    rep = v._Report()
    parts = v._plan_parts(gd, plan, v._World(gd, world), rep)
    if rep.errors:
        raise ValueError(rep.errors[0]["msg"])
    units: list[dict] = []
    by_ref: dict[str, dict] = {}
    for i, e in enumerate(plan.get("entities") or [], 1):
        u = {"kind": "entity", "index": i, "entry": e, "parts": []}
        units.append(u)
        by_ref[f"entities[{i}]"] = u
    for j, line in enumerate(plan.get("lines") or [], 1):
        u = {"kind": "line", "index": j, "entry": line, "parts": []}
        units.append(u)
        by_ref[f"lines[{j}]"] = u
    for p in parts:
        by_ref[p["ref"]]["parts"].append(p)
    return units


def _lacking(want: Any, have: Any) -> dict[str, int]:
    """{module: n} of `want` (an entry's module_items) a machine holding `have` lacks."""
    if not isinstance(want, dict):
        return {}
    have = have if isinstance(have, dict) else {}
    return {k: n - int(have.get(k) or 0) for k, n in want.items()
            if isinstance(n, int) and n > int(have.get(k) or 0)}


def _mark(gd: GameData, units: list[dict], world: dict | None) -> None:
    """Each part: built (as planned), needs_recipe (built, but its recipe isn't the plan's),
    modules ({module: n} it still lacks of its module_items: all of them when not built, what
    the world's machine does not hold when built: ap_tiles' `modules`). A unit's `items` are
    what placing it takes, its `modules` the module items it lacks."""
    have = world_entities(gd, world)
    for u in units:
        for p in u["parts"]:
            found = None
            for w in have.get(_key(gd, p["name"], p["x"], p["y"], p.get("direction")), ()):
                if p.get("type") and w.get("belt_to_ground_type") not in (None, p["type"]):
                    continue
                found = w
                break
            p["built"] = found is not None
            p["needs_recipe"] = bool(found is not None and p.get("recipe") and
                                     found.get("recipe") != p["recipe"])
            p["modules"] = _lacking(p.get("module_items"),
                                    found.get("modules") if found is not None else None)
        u["done"] = all(p["built"] and not p["needs_recipe"] and not p["modules"]
                        for p in u["parts"])
        u["items"], u["modules"] = {}, {}
        for p in u["parts"]:
            if not p["built"]:
                it = item_for(gd, p)
                u["items"][it] = u["items"].get(it, 0) + 1
            for it, n in p["modules"].items():
                u["modules"][it] = u["modules"].get(it, 0) + n


def progress(gd: GameData, plan: dict, world: dict | None) -> dict:
    """total / built / left entities (lines expanded), recipes_missing (built machines without
    their planned recipe), modules_missing (built machines lacking planned modules), done, and
    the items for what is left (modules_left: the module items still to put in)."""
    units = _units(gd, plan, world)
    _mark(gd, units, world)
    parts = [p for u in units for p in u["parts"]]
    built = sum(1 for p in parts if p["built"])
    left_items: dict[str, int] = {}
    for u in units:
        for it, n in u["items"].items():
            left_items[it] = left_items.get(it, 0) + n
    missing_recipes = sum(1 for p in parts if p["needs_recipe"])
    missing_modules = sum(1 for p in parts if p["built"] and p["modules"])
    mods_left: dict[str, int] = {}
    for u in units:
        for it, n in u["modules"].items():
            mods_left[it] = mods_left.get(it, 0) + n
    out = {"total": len(parts), "built": built, "left": len(parts) - built,
           "recipes_missing": missing_recipes,
           "done": built == len(parts) and missing_recipes == 0 and missing_modules == 0,
           "left_items": dict(sorted(left_items.items()))}
    if mods_left:
        out["modules_missing"] = missing_modules
        out["modules_left"] = dict(sorted(mods_left.items()))
    return out


# ------------------------------------------------------------------ the bill of materials

def _stack(gd: GameData, item: str) -> int:
    it = gd.items.get(item)
    return it.stack_size if it is not None and it.stack_size > 0 else 1


def slots(gd: GameData, items: dict[str, int]) -> int:
    return sum(math.ceil(n / _stack(gd, it)) for it, n in items.items() if n > 0)


def _num(v: float) -> float | int:
    r = round(v, 3)
    return int(r) if r == int(r) else r


def raw_materials(gd: GameData, wants: dict[str, int], stock: dict[str, int] | None = None
                  ) -> dict:
    """What making `wants` by hand takes, using `stock` (held items) first: crafts per recipe,
    hand-craft seconds at crafting speed 1, raw (smelted items such as plates, and mined ones
    such as stone, wood, coal, ore) and the ore behind the smelted ones, machine_only (items no
    hand recipe makes: an assembler or a chemical plant must), unknown (no recipe and not
    mined: the calculator doesn't guess)."""
    stock = dict(stock or {})
    crafts: dict[str, int] = {}
    raw: dict[str, float] = {}
    ore: dict[str, float] = {}
    machine_only: dict[str, float] = {}
    seconds = 0.0

    def smelted_ore(item: str, n: float, depth: int = 0) -> None:
        r = gd.recipe_for(item)
        if r is None or "smelting" not in r.categories or depth > 10:
            ore[item] = ore.get(item, 0) + n
            return
        per = r.made(item) or 1
        for ing in r.ingredients:
            smelted_ore(ing.name, n * ing.amount / per, depth + 1)

    def need(item: str, n: float, depth: int) -> None:
        nonlocal seconds
        use = min(stock.get(item, 0), n)
        if use > 0:
            stock[item] -= use
            n -= use
        if n <= 1e-9:
            return
        r = gd.recipe_for(item)
        if r is None or depth > 20:
            raw[item] = raw.get(item, 0) + n
            return
        if "smelting" in r.categories:
            raw[item] = raw.get(item, 0) + n
            smelted_ore(item, n)
            return
        if not r.hand_craftable or any(i.type != "item" for i in r.ingredients):
            machine_only[item] = machine_only.get(item, 0) + n
            return
        per = r.made(item) or 1
        k = math.ceil(n / per - 1e-9)
        crafts[r.name] = crafts.get(r.name, 0) + k
        seconds += k * r.seconds
        extra = k * per - n
        if extra > 1e-9:
            stock[item] = stock.get(item, 0) + extra
        for ing in r.ingredients:
            need(ing.name, ing.amount * k, depth + 1)

    for item, n in sorted(wants.items()):
        if n > 0:
            need(item, n, 0)
    return {"crafts": dict(sorted(crafts.items())), "craft_seconds": _num(seconds),
            "raw": {k: _num(v) for k, v in sorted(raw.items())},
            "ore": {k: _num(v) for k, v in sorted(ore.items())},
            "machine_only": {k: _num(v) for k, v in sorted(machine_only.items())}}


def bill(gd: GameData, plan: dict, world: dict | None = None,
         inventory: dict[str, int] | None = None) -> dict:
    """The plan's items: `items` for the whole plan, `left` for what the world doesn't hold as
    planned yet (= items without a world), the slots carrying `left` takes; with `inventory`:
    have (held, of the items left), short, slots_needed (for the short items), and what making
    the short items by hand takes (raw_materials, held intermediates used first)."""
    units = _units(gd, plan, world)
    _mark(gd, units, world)
    items: dict[str, int] = {}
    left: dict[str, int] = {}
    for u in units:
        for p in u["parts"]:
            it = item_for(gd, p)
            items[it] = items.get(it, 0) + 1
            if not p["built"]:
                left[it] = left.get(it, 0) + 1
            for m, n in (p.get("module_items") or {}).items():  # modules count as items
                items[m] = items.get(m, 0) + n
            for m, n in p["modules"].items():
                left[m] = left.get(m, 0) + n
    parts = [p for u in units for p in u["parts"]]
    out: dict[str, Any] = {
        "entities": len(parts), "built": sum(1 for p in parts if p["built"]),
        "items": dict(sorted(items.items())), "left": dict(sorted(left.items())),
        "slots_for_left": slots(gd, left)}
    if world is None:
        out["built"] = None
        out["world"] = "not read: left is the whole plan"
    recipes = sum(1 for p in parts if p["needs_recipe"])
    if recipes:
        out["recipes_missing"] = recipes
    if inventory is not None:
        inv = {k: int(v) for k, v in inventory.items() if isinstance(v, (int, float)) and v > 0}
        have = {it: min(inv.get(it, 0), n) for it, n in left.items() if inv.get(it, 0) > 0}
        short = {it: n - inv.get(it, 0) for it, n in left.items() if n > inv.get(it, 0)}
        spare = dict(inv)
        for it, n in have.items():
            spare[it] -= n
        out.update({"have": dict(sorted(have.items())), "short": dict(sorted(short.items())),
                    "slots_needed": slots(gd, short)})
        if short:
            out["to_make"] = raw_materials(gd, short, spare)
    return out


# ------------------------------------------------------------------ build_plan's chunks

def _anchor(u: dict) -> tuple[float, float]:
    for p in u["parts"]:
        if not p["built"] or p["needs_recipe"] or p["modules"]:
            return p["x"], p["y"]
    p = u["parts"][0]
    return p["x"], p["y"]


ENTRY_KEYS = ("name", "x", "y", "direction", "item", "type", "recipe", "module_items")


def next_chunk(gd: GameData, plan: dict, world: dict | None, inventory: dict[str, int],
               position: dict, cap: int = CHUNK_CAP) -> dict:
    """The next build_plan command for `plan` (see the module docstring): {entities, lines,
    map: {entities: [plan index per chunk entity], lines: [...]}, size (entities, lines
    expanded), progress (as progress()), units {total, done, sent, short, deferred},
    next_missing (items short for the entries not sent: {item: how many more})}."""
    units = _units(gd, plan, world)
    _mark(gd, units, world)
    pending = [u for u in units if not u["done"] and u["parts"]]
    inv = {k: int(v) for k, v in (inventory or {}).items()
           if isinstance(v, (int, float)) and v > 0}
    px, py = float(position.get("x", 0)), float(position.get("y", 0))
    chosen: list[dict] = []
    short: list[dict] = []
    deferred: list[dict] = []
    size = 0
    left = list(pending)
    anchors = {id(u): _anchor(u) for u in left}
    while left:
        best_i, best_d = 0, None
        for i, u in enumerate(left):
            ax, ay = anchors[id(u)]
            d = (ax - px) ** 2 + (ay - py) ** 2
            if best_d is None or d < best_d - 1e-9:
                best_i, best_d = i, d
        u = left.pop(best_i)
        if any(inv.get(it, 0) < n for it, n in u["items"].items()):
            short.append(u)
            continue
        if not u["items"] and u["modules"] and \
                not any(p["needs_recipe"] for p in u["parts"]) and \
                not any(inv.get(it, 0) > 0 for it in u["modules"]):
            short.append(u)  # built; only modules missing, and none of them held
            continue
        n = len(u["parts"])
        if size + n > cap:
            deferred.append(u)
            continue
        for it, k in u["items"].items():
            inv[it] -= k
        chosen.append(u)
        size += n
        px, py = anchors[id(u)]
    entities, lines, emap, lmap = [], [], [], []
    for u in chosen:
        if u["kind"] == "entity":
            e = u["entry"]
            entities.append({k: e[k] for k in ENTRY_KEYS if e.get(k) is not None})
            emap.append(u["index"])
        else:
            lines.append(dict(u["entry"]))
            lmap.append(u["index"])
    rest: dict[str, int] = {}
    for u in short + deferred:
        for it, k in u["items"].items():
            rest[it] = rest.get(it, 0) + k
        for it, k in u["modules"].items():
            rest[it] = rest.get(it, 0) + k
    next_missing = {it: k - inv.get(it, 0) for it, k in sorted(rest.items())
                    if k > inv.get(it, 0)}
    parts = [p for u in units for p in u["parts"]]
    built = sum(1 for p in parts if p["built"])
    recipes = sum(1 for p in parts if p["needs_recipe"])
    mods = sum(1 for p in parts if p["built"] and p["modules"])
    prog = {"total": len(parts), "built": built, "left": len(parts) - built,
            "recipes_missing": recipes, "done": built == len(parts) and recipes == 0 and mods == 0}
    if mods:
        prog["modules_missing"] = mods
    return {"entities": entities, "lines": lines, "map": {"entities": emap, "lines": lmap},
            "size": size,
            "progress": prog,
            "units": {"total": len(units), "done": len(units) - len(pending),
                      "sent": len(chosen), "short": len(short), "deferred": len(deferred)},
            "next_missing": next_missing}


def plan_ref(ref: dict, cmap: dict) -> dict:
    """A ref of the chunk ({index} or {line, tile}) in the plan's own numbering."""
    out = dict(ref)
    try:
        if out.get("index") is not None:
            out["index"] = cmap["entities"][int(out["index"]) - 1]
        if out.get("line") is not None:
            out["line"] = cmap["lines"][int(out["line"]) - 1]
    except (IndexError, ValueError, TypeError):
        pass
    return out
