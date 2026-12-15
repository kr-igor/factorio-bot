"""`area_status` with no area: the whole factory in a few lines, for the planner.

The mod's ap_overview groups every assembling machine, furnace, drill and lab the machine sweep
has seen into modules (one label: recipe, resource or research; machines within 10 tiles of each
other chained) with their working share over the last 5-10 game minutes, idle states, missing
items and down reasons. Here each module becomes one short line:

- `modules`: the modules that are not fine (working under OK_PCT, or with machines down), worst
  first, at most MODULE_LINES: "<plan> <label> x<count> @x,y: 64% working, ~3.1 of 4.8/s;
  no_ingredients 30% (copper-cable); no_power 2; modules 3/12 filled" (the last only once
  modules matter and while some machine's module slots are not all filled); a mining module whose
  ore runs out within an hour at its measured rate (the mod's ore_minutes) adds "ore ~25 min left"
  and is not fine. `<plan>` is the stored plan the module stands
  in (the smallest plan whose machines of that label and name cover the module's box), when
  one does; a module the planner named with `modules` (modules.py, `region_boxes`) whose box
  holds the group's centre names it first; the rates are the main product at base crafting speed (no modules or beacons),
  now (x the working share) and at full speed.
- `fine`: the fine modules, one short entry each with their full-speed rate (no percentages, so a
  repeat of an unchanged list is elided: tools.UNCHANGED_KEYS).
- `power`, `research`, `alerts` (pending and quiet specialist alerts): one line each.
- With the planner's focus (focus.py) on the surface read: the lists above hold only the modules
  whose centre lies in the focus (radius + focus.MARGIN); outside it, `outside_focus` gives one
  short line per module that is not fine (OUTSIDE_LINES at most, worst first) and
  `outside_fine` counts the rest.

Pure functions over plain dicts (the caller reads the game).
"""
from __future__ import annotations

from typing import Any

from autopilot import focus as focus_mod
from autopilot.planning.listing import surface_of

OK_PCT = 85
MODULE_LINES = 10
OK_ENTRIES = 16
POWER_LINES = 3
OUTSIDE_LINES = 8
PLAN_MARGIN = 2.0  # tiles around a plan's machines that still count as inside it


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def rate_text(v: float) -> str:
    if v >= 10:
        return str(round(v))
    if v >= 1:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def max_rate(group: dict, gd: Any) -> tuple[str | None, float | None]:
    """(main product, items per second at full base speed) of a recipe module, else (None,
    None)."""
    if gd is None:
        return None, None
    recipe = getattr(gd, "recipes", {}).get(group.get("label"))
    if recipe is None or not recipe.products or not recipe.seconds:
        return None, None
    product = recipe.products[0]
    total = 0.0
    for name, n in (group.get("machines") or {}).items():
        ent = getattr(gd, "entities", {}).get(name)
        speed = getattr(ent, "crafting_speed", None)
        if not _num(speed) or not _num(n):
            return product.name, None
        total += n * speed / recipe.seconds * product.amount
    return product.name, total


def kind_of(group: dict, gd: Any) -> str:
    """recipe, mining or research, from the machines' entity type."""
    if group.get("label") == "research":
        return "research"
    for name in (group.get("machines") or {}):
        ent = getattr(gd, "entities", {}).get(name) if gd is not None else None
        if getattr(ent, "type", None) == "mining-drill":
            return "mining"
    return "recipe"


def plan_boxes(records: list[dict], surface: str | None = None) -> list[dict]:
    """Per stored plan: {name, area, keys {(entity name, recipe or None)}, box}; plans with no
    entities are skipped. A plan's box spans its entities' centres. `surface`: only the plans
    built there (a record's `surface`: saved as "nauvis", stamped again when build_plan builds
    it elsewhere; none: Nauvis)."""
    out = []
    for rec in records:
        if surface is not None and isinstance(rec, dict) and surface_of(rec) != surface:
            continue
        plan = rec.get("plan") if isinstance(rec, dict) else None
        ents = plan.get("entities") if isinstance(plan, dict) else None
        if not isinstance(ents, list):
            continue
        xs, ys, keys = [], [], set()
        for e in ents:
            if isinstance(e, dict) and _num(e.get("x")) and _num(e.get("y")) and e.get("name"):
                xs.append(e["x"])
                ys.append(e["y"])
                keys.add((e["name"], e.get("recipe")))
        if not xs:
            continue
        box = (min(xs), min(ys), max(xs), max(ys))
        out.append({"name": rec.get("name"), "keys": keys, "box": box,
                    "area": (box[2] - box[0] + 1) * (box[3] - box[1] + 1)})
    return out


def region_boxes(modules: list) -> list[dict]:
    """The planner's named modules (modules.Module) as plan_of entries: matched by box only."""
    return [{"name": m.name, "area": m.area, "region": True, "keys": set(),
             "box": (m.x1, m.y1, m.x2, m.y2)} for m in modules]


def plan_of(group: dict, plans: list[dict], kind: str) -> str | None:
    """The smallest named module (region_boxes) holding the group's centre, else the smallest
    stored plan that covers the group's box and holds its machines (with its recipe, for a
    recipe module)."""
    cx = (group.get("x1", 0) + group.get("x2", 0)) / 2
    cy = (group.get("y1", 0) + group.get("y2", 0)) / 2
    regions = [p for p in plans if p.get("region") and p["box"][0] <= cx <= p["box"][2]
               and p["box"][1] <= cy <= p["box"][3]]
    if regions:
        return min(regions, key=lambda p: p["area"])["name"]
    best = None
    for p in plans:
        if p.get("region"):
            continue
        x1, y1, x2, y2 = p["box"]
        if not (group.get("x1", 0) >= x1 - PLAN_MARGIN and group.get("y1", 0) >= y1 - PLAN_MARGIN
                and group.get("x2", 0) <= x2 + PLAN_MARGIN
                and group.get("y2", 0) <= y2 + PLAN_MARGIN):
            continue
        names = {n for n, _ in p["keys"]}
        recipes = {(n, r) for n, r in p["keys"]}
        machines = list(group.get("machines") or {})
        if kind == "recipe":
            hit = any((m, group.get("label")) in recipes for m in machines)
        else:
            hit = any(m in names for m in machines)
        if hit and (best is None or p["area"] < best["area"]):
            best = p
    return best["name"] if best else None


def _centre(g: dict) -> str:
    x = round((g.get("x1", 0) + g.get("x2", 0)) / 2)
    y = round((g.get("y1", 0) + g.get("y2", 0)) / 2)
    return f"@{x},{y}"


def _name(g: dict, gd: Any, plans: list[dict]) -> str:
    kind = kind_of(g, gd)
    label = g.get("label") or "?"
    what = {"mining": f"{label} mining", "research": "labs"}.get(kind, label)
    plan = plan_of(g, plans, kind) if plans else None
    return f"{plan} {what}" if plan else what


def module_line(g: dict, gd: Any, plans: list[dict]) -> str:
    head = f"{_name(g, gd, plans)} x{g.get('count', 0)} {_centre(g)}:"
    pct = g.get("working_pct")
    parts = []
    _, mx = max_rate(g, gd)
    if pct is None:
        parts.append("not sampled yet")
    else:
        rate = f", ~{rate_text(mx * pct / 100)} of {rate_text(mx)}/s" if mx else ""
        parts.append(f"{pct}% working{rate}")
    idle = g.get("idle") or {}
    if isinstance(idle, dict) and idle:
        state, share = max(idle.items(), key=lambda kv: (kv[1], kv[0]))
        missing = g.get("missing") or {}
        miss = f" ({', '.join(sorted(missing, key=lambda k: -missing[k]))})" \
            if isinstance(missing, dict) and missing else ""
        parts.append(f"{state} {share}%{miss}")
    down = g.get("down") or {}
    if isinstance(down, dict) and down:
        parts.append(", ".join(f"{r} {n}" for r, n in sorted(down.items())))
    mods = module_text(g)
    if mods:
        parts.append(mods)
    if _num(g.get("ore_minutes")):
        parts.append(f"ore ~{g['ore_minutes']} min left")
    return f"{head} {'; '.join(parts)}"


def module_text(g: dict) -> str | None:
    """"modules 3/12 filled" (machines with every module slot filled / with module slots) while
    some are not full; the mod sends module_fill only once modules matter (a module recipe
    enabled, or one held), so an early factory's lines stay as they were."""
    mf = g.get("module_fill")
    if not isinstance(mf, dict) or not _num(mf.get("machines")) or not _num(mf.get("full")):
        return None
    if mf["machines"] <= 0 or mf["full"] >= mf["machines"]:
        return None
    return f"modules {mf['full']}/{mf['machines']} filled"


def fine(g: dict) -> bool:
    pct = g.get("working_pct")
    return _num(pct) and pct >= OK_PCT and not g.get("down") and not _num(g.get("ore_minutes"))


def ok_entry(g: dict, gd: Any, plans: list[dict]) -> str:
    _, mx = max_rate(g, gd)
    rate = f" {rate_text(mx)}/s" if mx else ""
    mods = module_text(g)
    return f"{_name(g, gd, plans)} x{g.get('count', 0)}{rate}" + (f", {mods}" if mods else "")


def power_lines(power: Any) -> list[str]:
    out = []
    nets = power.get("networks") if isinstance(power, dict) else None
    for n in nets if isinstance(nets, list) else []:
        if not isinstance(n, dict) or not (n.get("demand_w") or 0) > 0:
            continue
        sat = n.get("satisfaction")
        sat_t = f"{round(sat * 100)}% satisfied" if _num(sat) else "satisfaction unknown"
        d, g = n.get("demand_w") or 0, n.get("production_max_w") or 0
        out.append(f"network {n.get('network')}: {sat_t}, demand {d / 1e6:.1f} of "
                   f"{g / 1e6:.1f} MW max")
        if len(out) >= POWER_LINES:
            break
    return out


def research_line(r: Any) -> str | None:
    if not isinstance(r, dict):
        return None
    cur = r.get("current")
    queue = r.get("queue") if isinstance(r.get("queue"), list) else []
    if not cur:
        return "nothing is being researched"
    prog = r.get("progress")
    p = f" {round(prog * 100)}%" if _num(prog) else ""
    more = len([q for q in queue if q != cur])
    return f"{cur}{p}" + (f", {more} more queued" if more else ", nothing queued after it")


def alert_lines(watch: Any) -> list[str]:
    """The alerts the planner's watch holds: pending (a specialist will be woken) and quiet
    (its specialist could not fix them)."""
    if watch is None:
        return []
    out = []
    for area, e in (watch.pending or {}).items():
        if isinstance(e, dict):
            what = e.get("item") or e.get("technology") or ""
            out.append(f"{e.get('event')} {what}".strip() + f" (pending, {area})")
    for key, (_, status, _) in (watch.quiet or {}).items():
        area, event, what = (list(key) + [None, None, None])[:3]
        out.append(f"{event} {what or ''}".strip() + f" ({area}: {status})")
    return out[:6]


def in_focus(g: dict, focus: Any) -> bool:
    cx = (g.get("x1", 0) + g.get("x2", 0)) / 2
    cy = (g.get("y1", 0) + g.get("y2", 0)) / 2
    return focus.contains(cx, cy, focus_mod.MARGIN)


def outside_line(g: dict, gd: Any, plans: list[dict]) -> str:
    """A module outside the focus in one short line: name, place, share, main idle state."""
    pct = g.get("working_pct")
    parts = [f"{pct}%" if _num(pct) else "not sampled"]
    idle = g.get("idle") or {}
    if isinstance(idle, dict) and idle:
        state = max(idle.items(), key=lambda kv: (kv[1], kv[0]))[0]
        missing = g.get("missing") or {}
        top = max(missing, key=lambda k: missing[k]) if isinstance(missing, dict) and missing \
            else None
        parts.append(state + (f" ({top})" if top else ""))
    down = g.get("down") or {}
    if isinstance(down, dict) and down:
        parts.append(", ".join(f"{r} {n}" for r, n in sorted(down.items())))
    if _num(g.get("ore_minutes")):
        parts.append(f"ore ~{g['ore_minutes']} min")
    return f"{_name(g, gd, plans)} {_centre(g)}: {', '.join(parts)}"


def build(reply: dict, gd: Any = None, plans: list[dict] | None = None, power: Any = None,
          research: Any = None, watch: Any = None, focus: Any = None) -> dict:
    groups = [g for g in (reply.get("groups") or []) if isinstance(g, dict)]
    plans = plans or []
    out: dict[str, Any] = {"status": "ok"}
    if focus is not None and focus.on(reply.get("surface")):
        outside = [g for g in groups if not in_focus(g, focus)]
        groups = [g for g in groups if in_focus(g, focus)]
        out["focus"] = f"{focus.where()}: {focus.purpose}"
        bad_out = sorted((g for g in outside if not fine(g)), key=lambda g: -_lost(g))
        if bad_out:
            out["outside_focus"] = [outside_line(g, gd, plans) for g in bad_out[:OUTSIDE_LINES]]
            if len(bad_out) > OUTSIDE_LINES:
                out["outside_not_listed"] = len(bad_out) - OUTSIDE_LINES
        out["outside_fine"] = len(outside) - len(bad_out)
    bad = [g for g in groups if not fine(g)]
    good = [g for g in groups if fine(g)]
    out["modules"] = [module_line(g, gd, plans) for g in bad[:MODULE_LINES]]
    out["fine"] = sorted(ok_entry(g, gd, plans) for g in good)[:OK_ENTRIES]
    total = reply.get("groups_total")
    shown = len(out["modules"]) + len(out["fine"]) + len(out.get("outside_focus") or []) + \
        out.get("outside_not_listed", 0) + out.get("outside_fine", 0)
    if _num(total) and total > shown:
        out["modules_not_listed"] = total - shown
    if not reply.get("swept"):
        out["note"] = ("no machine sweep yet: modules appear about 10 game seconds into a run, "
                       "with working shares once sampled")
    p = power_lines(power)
    if p:
        out["power"] = p
    r = research_line(research)
    if r:
        out["research"] = r
    a = alert_lines(watch)
    if a:
        out["alerts"] = a
    if "tick" in reply:
        out["tick"] = reply["tick"]
    return out


# ------------------------------------------------------------------ every surface at once

ALL_WORST = 10        # modules listed across every surface, worst first
ALL_FINE_NAMES = 20   # surfaces with nothing to report, listed by name
POWER_OK = 0.95       # a surface's worst network below this is reported


def _lost(g: dict) -> float:
    pct = g.get("working_pct")
    return (g.get("count") or 0) * (1 - (pct if _num(pct) else 100) / 100) + \
        (sum((g.get("down") or {}).values()) if isinstance(g.get("down"), dict) else 0)


def _label(row: dict) -> str:
    p = row.get("platform") if isinstance(row.get("platform"), dict) else None
    return f"{row.get('surface')} (platform {p.get('name')})" if p else str(row.get("surface"))


def surface_line(row: dict, groups: list[dict], gd: Any, plans: list[dict]) -> str | None:
    """One surface in a line, None when nothing there needs a look: its modules not fine (the
    worst named), its worst power network, labs not working, the game's alerts."""
    parts = []
    bad = [g for g in groups if not fine(g)]
    if bad:
        worst = max(bad, key=_lost)
        parts.append(f"{len(bad)} of {len(groups)} modules not fine, worst "
                     f"{module_line(worst, gd, plans)}")
    sat = (row.get("power") or {}).get("worst_satisfaction")
    if _num(sat) and sat < POWER_OK:
        parts.append(f"power {round(sat * 100)}% satisfied")
    labs = row.get("labs") or {}
    if _num(labs.get("count")) and labs["count"] > (labs.get("working") or 0):
        parts.append(f"labs {labs.get('working') or 0} of {labs['count']} working")
    if _num(row.get("alerts")) and row["alerts"] > 0:
        parts.append(f"{row['alerts']} alerts")
    return f"{_label(row)}: " + "; ".join(parts) if parts else None


def build_all(surfaces: list[tuple[dict, list[dict], list[dict]]], gd: Any = None,
              research: Any = None, watch: Any = None, more: dict | None = None) -> dict:
    """`area_status` with surface "all": `surfaces` is [(the `surfaces` row, its overview
    groups, its plan / module boxes)]. One line per surface that needs a look (`surfaces`),
    the rest by name (`fine_surfaces`), the ALL_WORST worst modules across every surface
    (`worst`, each "<surface>: <module line>"), research and alerts once."""
    out: dict[str, Any] = {"status": "ok"}
    lines, ok_names, ranked = [], [], []
    for row, groups, plans in surfaces:
        line = surface_line(row, groups, gd, plans)
        (lines.append(line) if line else ok_names.append(_label(row)))
        ranked += [(_lost(g), row, g, plans) for g in groups if not fine(g)]
    out["surfaces"] = lines
    if ok_names:
        out["fine_surfaces"] = ok_names[:ALL_FINE_NAMES]
        if len(ok_names) > ALL_FINE_NAMES:
            out["fine_surfaces_not_listed"] = len(ok_names) - ALL_FINE_NAMES
    ranked.sort(key=lambda t: -t[0])
    out["worst"] = [f"{t[1].get('surface')}: {module_line(t[2], gd, t[3])}"
                    for t in ranked[:ALL_WORST]]
    if len(ranked) > ALL_WORST:
        out["worst_not_listed"] = len(ranked) - ALL_WORST
    if more:
        out.update(more)
    r = research_line(research)
    if r:
        out["research"] = r
    a = alert_lines(watch)
    if a:
        out["alerts"] = a
    return out


def power_surface_line(row: dict) -> str:
    """power {surface: "all"}: a surface's networks in a line (the `surfaces` row's)."""
    p = row.get("power") if isinstance(row.get("power"), dict) else {}
    sat = p.get("worst_satisfaction")
    worst = f", worst {round(sat * 100)}% satisfied" if _num(sat) else ""
    return f"{_label(row)}: {p.get('networks') or 0} networks{worst}"
