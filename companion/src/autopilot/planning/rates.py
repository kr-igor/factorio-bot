"""The ratio calculator: what a target rate needs (machines, plates, ore, drills, belts, inserters,
power, fuel, pollution), and what a research goal costs. Pure: GameData in, a small dict out.

It answers "how many and how much", never "where": no positions, no layouts.

Numbers come from GameData, except what prototypes don't tell, which comes from the green-science
plan's in-world measurements (docs/archive/superpowers/plans/2026-12-08-green-science.md, "Measured",
Task 1; test server, 2.1.25 + Space Age), in the tables below.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from autopilot.planning.gamedata import Entity, GameData, Recipe

# Items an inserter moves per second, hand size 1, no research (Task 1): chest -> chest,
# moving full belt -> chest, backed-up belt -> chest, chest -> assembling machine 2 (two
# ingredients). Into an assembler measured the same as into a chest.
INSERTER_ITEMS_PER_S: dict[str, dict[str, float]] = {
    "burner-inserter": {"chest": 0.79, "belt": 0.86, "belt_backed_up": 0.86, "machine": 0.79},
    "inserter": {"chest": 0.86, "belt": 0.93, "belt_backed_up": 0.91, "machine": 0.86},
    "long-handed-inserter": {"chest": 1.25, "belt": 1.20, "belt_backed_up": 1.20,
                             "machine": 1.25},
    "fast-inserter": {"chest": 2.50, "belt": 2.81, "belt_backed_up": 2.73, "machine": 2.50},
}
# Mining time of the resources drills mine here (not in ap_dump: resources aren't placeable).
# The plan's Measured: "electric drill 0.5/s (ore mining time 1)", measured 0.50 ore/s in the world.
ORE_MINING_TIME: dict[str, float] = {"iron-ore": 1.0, "copper-ore": 1.0, "coal": 1.0,
                                     "stone": 1.0}
PUMPED = ("water",)
BOILER, ENGINE, PUMP = "boiler", "steam-engine", "offshore-pump"
SMELTING = "smelting"
LANES = 2
EPS = 1e-9
MAX_LISTED = 18

RateResult = dict  # the calculator's answer (see calculate)


def _ceil(x: float) -> int:
    return math.ceil(x - EPS) if x > EPS else 0


def _r(x: float) -> float:
    return round(x, 3)


def _lane_note(per_s: float, belt_rate: float) -> str:
    lane = belt_rate / LANES
    if per_s <= lane + EPS:
        return "fits one lane"
    if per_s <= belt_rate + EPS:
        return "needs both lanes"
    return f"needs {_ceil(per_s / belt_rate)} belts"


def _entity(gd: GameData, name: str, what: str) -> Entity:
    e = gd.entities.get(name)
    if e is None:
        raise ValueError(f"{what}: no entity named {name!r}")
    return e


class _Choice:
    """Which recipe makes each item (None: a raw input), found depth first from the targets;
    an ingredient that would close a loop is cut there and listed as an input."""

    def __init__(self, gd: GameData, overrides: dict[str, str]):
        self.gd, self.overrides = gd, overrides
        self.recipe: dict[str, Recipe | None] = {}
        self.raw_kind: dict[str, str] = {}
        self.order: list[str] = []  # post-order: ingredients before the items made from them
        self.cut: set[tuple[str, str]] = set()  # (item, ingredient) edges that closed a loop
        self.choose: dict[str, list[str]] = {}  # made by recipes, none named after it

    def visit(self, item: str, path: list[str]) -> None:
        if item in self.recipe:
            return
        r: Recipe | None
        if item in self.overrides:
            r = self.gd.recipes[self.overrides[item]]
        elif item in ORE_MINING_TIME:
            r, self.raw_kind[item] = None, "mined"
        elif item in PUMPED:
            r, self.raw_kind[item] = None, "pumped"
        else:
            r = self.gd.recipe_for(item)
            if r is None and self.gd.recipes_for(item):
                self.raw_kind[item] = "choose_recipe"
                self.choose[item] = list(self.gd.recipes_for(item))
            elif r is None:
                self.raw_kind[item] = "no_recipe"
        self.recipe[item] = r
        if r is not None:
            path.append(item)
            for ing in r.ingredients:
                if ing.name in path:
                    self.cut.add((item, ing.name))
                else:
                    self.visit(ing.name, path)
            path.pop()
        self.order.append(item)


def _machine_for(gd: GameData, r: Recipe, machines: dict[str, Entity]) -> Entity | None:
    if r.name in machines:
        return machines[r.name]
    for c in r.categories:
        if c in machines:
            return machines[c]
    for c in r.categories:
        found = gd.crafting_machines(c)
        if found:
            return found[0]
    return None


def calculate(gd: GameData, targets: dict[str, float], machines: dict[str, str] | None = None,
              smelter: str = "stone-furnace", drill: str = "electric-mining-drill",
              belt: str = "transport-belt", inserter: str = "inserter", *, fuel: str = "coal",
              recipes: dict[str, str] | None = None) -> RateResult:
    """What making `targets` ({item: per second}) takes, every machine working at full speed.

    machines: {recipe category or recipe name: crafting entity} (a recipe name wins over its
    categories; a category not given gets its slowest machine, named in the result). smelter: the
    machine for smelting recipes. drill: mines the ores. belt / inserter: for belt and inserter
    counts (inserter throughputs measured in the world). fuel: what burners and boilers burn.
    recipes: {item: recipe} where the usual recipe (the one named after the item) isn't wanted.

    Raises ValueError for unknown names or a machine that can't craft what it is given."""
    if not targets:
        raise ValueError("targets: give at least one {item: per second}")
    for item, rate in targets.items():
        if item not in gd.items and not gd.recipes_for(item):
            raise ValueError(f"targets: no item named {item!r}")
        if not (isinstance(rate, (int, float)) and rate > 0 and math.isfinite(rate)):
            raise ValueError(f"targets: {item} must be a positive rate, got {rate!r}")
    overrides = dict(recipes or {})
    for item, rname in overrides.items():
        r = gd.recipes.get(rname)
        if r is None:
            raise ValueError(f"recipes: no recipe named {rname!r}")
        if r.made(item) <= 0:
            raise ValueError(f"recipes: {rname} does not make {item}")
    by_key: dict[str, Entity] = {}
    categories = {c for r in gd.recipes.values() for c in r.categories}
    for key, ename in {SMELTING: smelter, **(machines or {})}.items():
        e = _entity(gd, ename, f"machines[{key}]")
        if key in gd.recipes:
            cats = gd.recipes[key].categories
        elif key in categories:
            cats = (key,)
        else:
            raise ValueError(f"machines: {key!r} is neither a recipe category nor a recipe")
        if not set(cats) & set(e.crafting_categories) or e.type == "character":
            raise ValueError(f"machines: {ename} can't craft {key} (it crafts "
                             f"{', '.join(e.crafting_categories) or 'nothing'})")
        by_key[key] = e
    drill_e = _entity(gd, drill, "drill")
    if not drill_e.mining_speed:
        raise ValueError(f"drill: {drill} is not a mining drill")
    belt_e = _entity(gd, belt, "belt")
    if not belt_e.belt_items_per_s:
        raise ValueError(f"belt: {belt} is not a belt")
    if inserter not in INSERTER_ITEMS_PER_S:
        raise ValueError(f"inserter: throughput measured only for "
                         f"{', '.join(INSERTER_ITEMS_PER_S)}")
    fuel_item = gd.items.get(fuel)
    if fuel_item is None or not fuel_item.fuel_value_mj:
        raise ValueError(f"fuel: {fuel!r} is not a fuel item")
    ins = INSERTER_ITEMS_PER_S[inserter]
    ins_in = min(ins["belt_backed_up"], ins["machine"])
    ins_out = ins["chest"]

    choice = _Choice(gd, overrides)
    for item in sorted(targets):
        choice.visit(item, [])
    # with the extra fuel demand in the loop below, fuel is part of the graph too
    choice.visit(fuel, [])

    def flows(extra_fuel: float) -> tuple[dict[str, float], dict[str, float], dict, dict]:
        demand: dict[str, float] = {k: float(v) for k, v in targets.items()}
        if extra_fuel > 0:
            demand[fuel] = demand.get(fuel, 0.0) + extra_fuel
        crafts: dict[str, float] = {}
        loop_inputs: dict[str, float] = {}
        byproducts: dict[str, float] = {}
        for item in reversed(choice.order):
            r = choice.recipe[item]
            d = demand.get(item, 0.0)
            if r is None or d <= 0:
                continue
            c = d / r.made(item)
            crafts[r.name] = crafts.get(r.name, 0.0) + c
            for ing in r.ingredients:
                amt = c * ing.amount
                if (item, ing.name) in choice.cut:
                    loop_inputs[ing.name] = loop_inputs.get(ing.name, 0.0) + amt
                else:
                    demand[ing.name] = demand.get(ing.name, 0.0) + amt
            for p in r.products:
                if p.name != item:
                    byproducts[p.name] = byproducts.get(p.name, 0.0) + c * p.amount
        return demand, crafts, loop_inputs, byproducts

    recipe_machine: dict[str, Entity | None] = {}
    for item in choice.order:
        r = choice.recipe[item]
        if r is not None and r.name not in recipe_machine:
            recipe_machine[r.name] = _machine_for(gd, r, by_key)
    boiler, engine, pump = gd.entities.get(BOILER), gd.entities.get(ENGINE), gd.entities.get(PUMP)

    def mining_rate(item: str) -> float:
        return drill_e.mining_speed / ORE_MINING_TIME[item]

    fuel_mj = fuel_item.fuel_value_mj
    extra = 0.0
    for _ in range(100):
        demand, crafts, loop_inputs, byproducts = flows(extra)
        electric_kw: dict[str, float] = {}
        burner_kw: dict[str, float] = {}
        counts: dict[str, int] = {}

        def add(e: Entity, n: int) -> None:
            counts[e.name] = counts.get(e.name, 0) + n
            if e.is_electric:
                electric_kw[e.name] = electric_kw.get(e.name, 0.0) + n * e.working_kw
            elif e.is_burner:
                burner_kw[e.name] = burner_kw.get(e.name, 0.0) + \
                    n * e.working_kw / (e.burner_effectivity or 1)

        for rname, c in crafts.items():
            m = recipe_machine[rname]
            if m is not None:
                add(m, _ceil(c * gd.recipes[rname].seconds / m.crafting_speed))
        drills = {item: demand[item] / mining_rate(item) for item in choice.order
                  if choice.raw_kind.get(item) == "mined" and demand.get(item, 0) > EPS}
        for n in drills.values():
            add(drill_e, _ceil(n))
        power_kw = sum(electric_kw.values())
        boiler_kw = power_kw / (boiler.burner_effectivity or 1) if boiler and power_kw else 0.0
        new_extra = (sum(burner_kw.values()) + boiler_kw) / (fuel_mj * 1000)
        if abs(new_extra - extra) < 1e-9:
            break
        extra = new_extra

    # ------------------------------------------------------------------ the answer
    groups = []
    for rname in sorted(crafts):
        r, c, m = gd.recipes[rname], crafts[rname], recipe_machine[rname]
        g: dict[str, Any] = {"recipe": rname, "crafts_per_s": _r(c)}
        if m is None:
            g["machine"] = None
            g["note"] = f"no building crafts {', '.join(r.categories)}"
            groups.append(g)
            continue
        exact = c * r.seconds / m.crafting_speed
        per_machine = m.crafting_speed / r.seconds  # crafts per second at full speed
        items_in = per_machine * sum(i.amount for i in r.ingredients if i.type == "item")
        if m.is_burner:
            items_in += m.working_kw / (m.burner_effectivity or 1) / (fuel_mj * 1000)
        out_rate = per_machine * sum(p.amount for p in r.products if p.type == "item")
        g.update(machine=m.name, machines=_r(exact), machines_ceil=_ceil(exact),
                 # per machine: inserters in / out, and the items they move at full speed
                 inserters={"in": _ceil(items_in / ins_in), "out": _ceil(out_rate / ins_out),
                            "in_per_s": _r(items_in), "out_per_s": _r(out_rate)})
        groups.append(g)

    belt_rate = belt_e.belt_items_per_s
    items_out: dict[str, Any] = {}
    for item in sorted(demand):
        per_s = demand[item]
        if per_s <= EPS:
            continue
        r = choice.recipe.get(item)
        rec: dict[str, Any] = {"per_s": _r(per_s)}
        if r is not None:
            rec["recipe"] = r.name
        else:
            rec["raw"] = choice.raw_kind.get(item, "no_recipe")
        if item in gd.items:  # fluids go by pipe
            rec["belts"] = _r(per_s / belt_rate)
            rec["lanes"] = _lane_note(per_s, belt_rate)
        items_out[item] = rec

    out: dict[str, Any] = {"targets": {k: _r(v) for k, v in targets.items()}}
    # results stay small: at most MAX_LISTED recipes (the most machines first) and items (the
    # biggest flows first), with counts of what was cut
    if len(groups) > MAX_LISTED:
        keep = sorted(groups, key=lambda g: (-(g.get("machines") or 0), g["recipe"]))[:MAX_LISTED]
        out["recipes_cut"] = len(groups) - MAX_LISTED
        groups = [g for g in groups if g in keep]
    if len(items_out) > MAX_LISTED:
        keep_items = sorted(items_out, key=lambda k: (-demand[k], k))[:MAX_LISTED]
        out["items_cut"] = len(items_out) - MAX_LISTED
        items_out = {k: v for k, v in items_out.items() if k in keep_items}
    out["recipes"], out["items"] = groups, items_out
    smelted = {item: _r(demand[item]) for item in sorted(demand)
               if choice.recipe.get(item) is not None
               and SMELTING in choice.recipe[item].categories and demand[item] > EPS}
    if smelted:
        out["smelted_per_s"] = smelted
    raw = {item: _r(demand[item]) for item in sorted(demand)
           if choice.recipe.get(item) is None and demand[item] > EPS}
    out["raw_per_s"] = raw
    if drills:
        out["drills"] = {"drill": drill_e.name, "ore_per_s_each": _r(drill_e.mining_speed),
                         "by_ore": {k: {"exact": _r(v), "ceil": _ceil(v)}
                                    for k, v in sorted(drills.items())},
                         "total": sum(_ceil(v) for v in drills.values())}
    pumped = {k: v for k, v in raw.items() if choice.raw_kind.get(k) == "pumped"}
    if pumped and pump and pump.pumping_speed_per_s:
        out["offshore_pumps_for_recipes"] = _ceil(sum(pumped.values()) / pump.pumping_speed_per_s)

    power: dict[str, Any] = {"consumers_w": {k: round(v * 1000) for k, v in
                                             sorted(electric_kw.items())},
                             "total_w": round(power_kw * 1000)}
    if power_kw > 0 and boiler and engine and engine.max_power_output_kw:
        water = power_kw / engine.max_power_output_kw * (engine.fluid_usage_per_s or 0)
        power["steam"] = {"steam_engines": _ceil(power_kw / engine.max_power_output_kw),
                          "boilers": _ceil(power_kw / boiler.working_kw),
                          "offshore_pumps": _ceil(water / pump.pumping_speed_per_s)
                          if pump and pump.pumping_speed_per_s else None,
                          "water_per_s": _r(water)}
    out["power"] = power
    fuel_out: dict[str, Any] = {"fuel": fuel}
    for name, kw in sorted(burner_kw.items()):
        fuel_out[name] = _r(kw / (fuel_mj * 1000))
    if boiler_kw:
        fuel_out[BOILER] = _r(boiler_kw / (fuel_mj * 1000))
    fuel_out["total_per_s"] = _r(extra)
    out["fuel_per_s"] = fuel_out
    pol: dict[str, float] = {}
    for name, n in counts.items():
        e = gd.entities[name]
        if e.pollution_per_min:
            pol[name] = n * e.pollution_per_min
    if boiler_kw and boiler and boiler.pollution_per_min:
        pol[BOILER] = boiler_kw / boiler.working_kw * boiler.pollution_per_min
    out["pollution_per_min"] = {**{k: _r(v) for k, v in sorted(pol.items())},
                                "total": _r(sum(pol.values()))}
    out["inserter"] = {"name": inserter, "in_items_per_s": ins_in, "out_items_per_s": ins_out}
    used: dict[str, str] = {}
    for rname in sorted(crafts):
        m = recipe_machine[rname]
        if m is not None:
            used[rname] = m.name
    locked = sorted(n for n in crafts if not gd.recipes[n].enabled)
    if locked:
        out["locked"] = locked[:MAX_LISTED]
        if len(locked) > MAX_LISTED:
            out["locked_cut"] = len(locked) - MAX_LISTED
    no_recipe = sorted(k for k in raw if choice.raw_kind.get(k) == "no_recipe")
    if no_recipe:
        out["no_recipe"] = no_recipe
    if loop_inputs:
        out["loop_inputs_per_s"] = {k: _r(v) for k, v in sorted(loop_inputs.items())}
    if byproducts:
        out["byproducts_per_s"] = {k: _r(v) for k, v in sorted(byproducts.items())}
    choose = {k: v[:6] for k, v in sorted(choice.choose.items()) if k in raw}
    if choose:
        out["choose_recipe"] = choose  # give `recipes` {item: recipe} to have them made
    out["notes"] = [
        "full load: every machine counted (ceil) works at full speed; power includes drain",
        "power covers crafting machines and drills; inserters and labs are not in it",
        "inserters per machine: hand size 1 (no research); in from a belt, out as chest to chest",
    ]
    return out


# ---------------------------------------------------------------------- research


def research(gd: GameData, from_researched: Iterable[str], to_techs: Iterable[str], *,
             labs: int | None = None, lab: str = "lab") -> dict[str, Any]:
    """What reaching `to_techs` costs from `from_researched`: the technologies still to research
    in an order that respects prerequisites (each after its prerequisites, otherwise by name),
    science packs by name, lab-seconds at lab speed 1, the trigger technologies on the way, and
    with `labs`, the game seconds that many labs of type `lab` take."""
    done = set(from_researched)
    goals = list(dict.fromkeys(to_techs))
    if not goals:
        raise ValueError("to_techs: give at least one technology")
    for t in goals:
        if t not in gd.technologies:
            raise ValueError(f"no technology named {t!r}")
    order: list[str] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen or name in done:
            return
        seen.add(name)
        for p in sorted(gd.technologies[name].prerequisites):
            if p in gd.technologies:
                visit(p)
        order.append(name)

    for t in goals:
        visit(t)
    packs: dict[str, int] = {}
    lab_s = 0.0
    triggers, endless = [], []
    for name in order:
        t = gd.technologies[name]
        if t.trigger is not None:
            triggers.append({"technology": name, "trigger": t.trigger.get("text")
                             or f"{t.trigger.get('type')} {t.trigger.get('item') or ''}".strip()})
            continue
        if t.unit_count is None:
            endless.append(name)
            continue
        for p, a in t.packs.items():
            packs[p] = packs.get(p, 0) + a * t.unit_count
        lab_s += t.unit_count * t.unit_seconds
    out: dict[str, Any] = {"order": order, "packs": dict(sorted(packs.items())),
                           "lab_seconds": _r(lab_s), "triggers": triggers}
    if endless:
        out["count_by_formula"] = endless
    already = [t for t in goals if t in done]
    if already:
        out["already_researched"] = already
    if labs is not None:
        lab_e = _entity(gd, lab, "lab")
        speed = lab_e.researching_speed or 1
        out["labs"] = {"lab": lab, "count": labs, "game_seconds": _r(lab_s / (labs * speed))}
    return out
