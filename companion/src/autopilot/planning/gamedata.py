"""GameData: the game's prototype facts (recipes, items, placeable entities, technologies) as
ap_dump gives them, in frozen dataclasses for the planning tools.

`GameData.from_dump(d)` takes the merged dump ({game_version, recipes, items, entities,
technologies}, each section a {name: record} map or a list of records: GameClient.dump_prototypes,
or the committed snapshot companion/tests/data/game-2.1.25.json); `GameData.load(path)` reads such a
file. Empty Lua tables arrive as {} where a list is meant: read here as empty lists.

`enabled` (recipes) and `researched` (technologies) are the force's flags at the time of the dump;
everything else is fixed for the game version.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SECTIONS = ("recipes", "items", "entities", "technologies")


def _list(v: Any) -> list:
    if isinstance(v, list):
        return v
    return []  # None, or {} (an empty Lua table)


@dataclass(frozen=True)
class Amount:
    name: str
    amount: float
    type: str = "item"  # or "fluid"


def _amounts(v: Any) -> tuple[Amount, ...]:
    out = []
    for a in _list(v):
        if not isinstance(a, dict) or "name" not in a:
            continue
        amt = a.get("amount")
        if amt is None:  # a range / probability (none on the 2.1.25 dump; kept general)
            lo, hi = a.get("amount_min", 0), a.get("amount_max", 0)
            amt = (lo + hi) / 2
        amt = amt * a.get("probability", 1)
        out.append(Amount(a["name"], amt, a.get("type", "item")))
    return tuple(out)


@dataclass(frozen=True)
class Recipe:
    name: str
    seconds: float
    categories: tuple[str, ...]
    ingredients: tuple[Amount, ...]
    products: tuple[Amount, ...]
    enabled: bool
    hand_craftable: bool
    allow_productivity: bool = False  # productivity modules allowed (ap_dump: true only)

    def made(self, item: str) -> float:
        """How many of `item` one craft makes (0 if it isn't a product)."""
        return sum(p.amount for p in self.products if p.name == item)


@dataclass(frozen=True)
class Item:
    name: str
    type: str
    stack_size: int
    place_result: str | None = None
    fuel_value_mj: float | None = None
    fuel_categories: tuple[str, ...] = ()
    module_effects: dict | None = field(default=None, compare=False, hash=False)
    module_category: str | None = None
    module_tier: int | None = None


@dataclass(frozen=True)
class Entity:
    """A placeable entity (or the character). The common facts as fields; the whole dump record
    in `raw` (fluid boxes, offsets, collision box ...) for the geometry tools."""
    name: str
    type: str
    size: tuple[int, int]
    energy_source: str | None = None
    energy_usage_kw: float | None = None
    max_energy_usage_kw: float | None = None
    drain_kw: float = 0.0
    crafting_categories: tuple[str, ...] = ()
    crafting_speed: float | None = None
    mining_speed: float | None = None
    resource_categories: tuple[str, ...] = ()
    researching_speed: float | None = None
    max_power_output_kw: float | None = None
    fluid_usage_per_s: float | None = None
    pumping_speed_per_s: float | None = None
    belt_items_per_s: float | None = None
    rotation_speed: float | None = None
    fuel_categories: tuple[str, ...] = ()
    burner_effectivity: float | None = None
    pollution_per_min: float = 0.0
    placed_by: tuple[str, ...] = ()
    module_slots: int = 0
    allowed_effects: tuple[str, ...] | None = None  # None: not in the dump (unknown)
    raw: dict = field(default_factory=dict, compare=False, hash=False, repr=False)

    @property
    def is_burner(self) -> bool:
        return self.energy_source == "burner"

    @property
    def is_electric(self) -> bool:
        return self.energy_source == "electric"

    @property
    def working_kw(self) -> float:
        """Energy while working: the full-load use (kW), drain on top for electric machines
        (measured: an assembling machine 2 draws 150 + 5 kW working)."""
        use = self.max_energy_usage_kw or self.energy_usage_kw or 0.0
        return use + (self.drain_kw if self.is_electric else 0.0)


@dataclass(frozen=True)
class Technology:
    name: str
    prerequisites: tuple[str, ...]
    unlocks: tuple[str, ...]
    enabled: bool
    researched: bool
    trigger: dict | None = field(default=None, compare=False, hash=False)
    unit: dict | None = field(default=None, compare=False, hash=False)

    @property
    def unit_count(self) -> int | None:
        return (self.unit or {}).get("count")

    @property
    def unit_seconds(self) -> float:
        return (self.unit or {}).get("seconds") or 0

    @property
    def packs(self) -> dict[str, int]:
        p = (self.unit or {}).get("packs")
        return dict(p) if isinstance(p, dict) else {}


def _records(section: Any) -> list[dict]:
    if isinstance(section, dict):
        return [r for r in section.values() if isinstance(r, dict)]
    return [r for r in _list(section) if isinstance(r, dict)]


def _recipe(r: dict) -> Recipe:
    return Recipe(name=r["name"], seconds=float(r.get("seconds") or 0),
                  categories=tuple(_list(r.get("categories"))),
                  ingredients=_amounts(r.get("ingredients")), products=_amounts(r.get("products")),
                  enabled=r.get("enabled") is True, hand_craftable=r.get("hand_craftable") is True,
                  allow_productivity=r.get("allow_productivity") is True)


def _item(r: dict) -> Item:
    return Item(name=r["name"], type=r.get("type", "item"),
                stack_size=int(r.get("stack_size") or 0),
                place_result=r.get("place_result"), fuel_value_mj=r.get("fuel_value_mj"),
                fuel_categories=tuple(_list(r.get("fuel_categories"))),
                module_effects=r.get("module_effects") if isinstance(r.get("module_effects"),
                                                                     dict) else None,
                module_category=r.get("module_category"), module_tier=r.get("module_tier"))


def _entity(r: dict) -> Entity:
    size = r.get("size") or [1, 1]
    em = r.get("emissions_per_minute")
    return Entity(
        name=r["name"], type=r.get("type", ""), size=(int(size[0]), int(size[1])),
        energy_source=r.get("energy_source"), energy_usage_kw=r.get("energy_usage_kw"),
        max_energy_usage_kw=r.get("max_energy_usage_kw"), drain_kw=r.get("drain_kw") or 0.0,
        crafting_categories=tuple(_list(r.get("crafting_categories"))),
        crafting_speed=r.get("crafting_speed"), mining_speed=r.get("mining_speed"),
        resource_categories=tuple(_list(r.get("resource_categories"))),
        researching_speed=r.get("researching_speed"),
        max_power_output_kw=r.get("max_power_output_kw"),
        fluid_usage_per_s=r.get("fluid_usage_per_s"),
        pumping_speed_per_s=r.get("pumping_speed_per_s"),
        belt_items_per_s=r.get("belt_items_per_s"), rotation_speed=r.get("rotation_speed"),
        fuel_categories=tuple(_list(r.get("fuel_categories"))),
        burner_effectivity=r.get("burner_effectivity"),
        pollution_per_min=(em.get("pollution") or 0.0) if isinstance(em, dict) else 0.0,
        placed_by=tuple(_list(r.get("placed_by"))), module_slots=int(r.get("module_slots") or 0),
        allowed_effects=tuple(_list(r.get("allowed_effects"))) if "allowed_effects" in r else None,
        raw=r)


def _technology(r: dict) -> Technology:
    return Technology(name=r["name"], prerequisites=tuple(_list(r.get("prerequisites"))),
                      unlocks=tuple(_list(r.get("unlocks"))), enabled=r.get("enabled") is not False,
                      researched=r.get("researched") is True,
                      trigger=r.get("trigger") if isinstance(r.get("trigger"), dict) else None,
                      unit=r.get("unit") if isinstance(r.get("unit"), dict) else None)


@dataclass(frozen=True)
class GameData:
    game_version: str
    recipes: dict[str, Recipe]
    items: dict[str, Item]
    entities: dict[str, Entity]
    technologies: dict[str, Technology]
    _producers: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False,
                                                   compare=False)
    # the dump carries the recipes' productivity flags (an older dump does not: then unknown)
    _productivity_known: bool = field(default=False, repr=False, compare=False)

    @classmethod
    def from_dump(cls, d: dict) -> GameData:
        recipes = {r["name"]: _recipe(r) for r in _records(d.get("recipes"))}
        producers: dict[str, list[str]] = {}
        for name in sorted(recipes):
            for p in recipes[name].products:
                lst = producers.setdefault(p.name, [])
                if name not in lst:
                    lst.append(name)
        return cls(game_version=str(d.get("game_version") or ""), recipes=recipes,
                   _productivity_known=any(r.allow_productivity for r in recipes.values()),
                   items={r["name"]: _item(r) for r in _records(d.get("items"))},
                   entities={r["name"]: _entity(r) for r in _records(d.get("entities"))},
                   technologies={r["name"]: _technology(r)
                                 for r in _records(d.get("technologies"))},
                   _producers={k: tuple(v) for k, v in producers.items()})

    @classmethod
    def load(cls, path: Path | str) -> GameData:
        return cls.from_dump(json.loads(Path(path).read_text(encoding="utf-8")))

    # ------------------------------------------------------------------ lookups

    def recipes_for(self, item: str) -> tuple[str, ...]:
        """Every recipe that makes `item` (by name)."""
        return self._producers.get(item, ())

    def recipe_for(self, item: str) -> Recipe | None:
        """The usual recipe for `item`: the one named after it (iron-plate for iron-plate). None
        when no recipe has its name: then recipes_for lists what makes it, and the choice is the
        caller's (the calculator doesn't guess between oil processing and barrels)."""
        r = self.recipes.get(item)
        return r if r is not None and r.made(item) > 0 else None

    def crafting_machines(self, category: str) -> list[Entity]:
        """Buildings that craft recipes of `category` (the character is not one), slowest first."""
        out = [e for e in self.entities.values()
               if category in e.crafting_categories and e.type != "character"]
        return sorted(out, key=lambda e: (e.crafting_speed or 0, e.name))

    def module_refused(self, machine: str, recipe: str | None, module: str) -> str | None:
        """Why `module` may not go into `machine` making `recipe` (the mod's module_slots.lua
        rule, measured against the game: a beneficial effect the machine, or for productivity
        the recipe, does not allow), or None. Facts missing from the dump: None (unknown)."""
        it, ent = self.items.get(module), self.entities.get(machine)
        if it is None or it.type != "module":
            return f"{module} is not a module"
        if ent is None or ent.module_slots == 0:
            return f"{machine} has no module slots"
        benefit = {"speed": 1, "productivity": 1, "quality": 1, "consumption": -1,
                   "pollution": -1}
        for effect, v in (it.module_effects or {}).items():
            if effect in benefit and isinstance(v, (int, float)) and v * benefit[effect] > 0:
                if ent.allowed_effects is not None and effect not in ent.allowed_effects:
                    return f"{machine} takes no {effect} modules"
                r = self.recipes.get(recipe) if recipe else None
                if effect == "productivity" and r is not None and self._productivity_known \
                        and not r.allow_productivity:
                    return f"the recipe {recipe} does not allow productivity modules"
        return None

    def researched(self) -> set[str]:
        return {n for n, t in self.technologies.items() if t.researched}
