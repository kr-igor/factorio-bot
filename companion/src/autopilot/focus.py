"""Focus: the planner works one site at a time, as a player does, until it is done or an urgent
alert pulls it away.

Live run 2026-12-14 (6 hours): walking was only 6% of game time, but attention had no locality:
the supply specialist made 1,586 positional calls over ~660 x 640 tiles, and the planner's goal
went plastic, copper, coal drills, yellow, plastic again (three times) without stepping back to
see the one cause (a coal patch going dry). A player works inside one site until it is done or
an alarm sounds, and now and then sweeps the base to pick the next site (sweep.py).

The planner's `focus` tool sets one: a centre (x, y), a radius (DEFAULT_RADIUS, at most
MAX_RADIUS), a surface (default the planner's), a `purpose` and a `done_when`. It is kept per game
lineage in `focus.json` beside the notebook (like the goal: continues, fresh sessions and runs
from a checkpoint see it) and logged on the timeline as `focus` entries. With a focus set:
- Briefs: the executor's and specialists' briefs carry it (brief()).
- Reads default to it (tools.py): `map` with no area or radius reads the focus circle, `scan`
  with no x, y reads around the focus centre while the character stands outside the focus, and
  the overview (`area_status` with no area) keeps full detail inside it and gives one short line
  per site outside it, only for sites with a problem, the fine ones counted (overview.py).
- Off-focus work is not refused (a fetch from a far chest is legitimate): a delegated session's
  calls that name a position farther than radius + MARGIN from the centre are counted
  (call_positions) and the delegation's result and timeline entry carry `off_focus_calls`.
- Alerts: a specialist alert (areas.TRIGGERS) or a resources_low news event (news.URGENT_EVENTS)
  whose positions all lie outside the focus (radius + MARGIN), or on another surface, is held
  for the next sweep instead of waking a specialist or reaching the planner (split_event); an
  event that lists places (groups, trains, bases) is split, its places inside going on as before.
  An event with no position is never held (but HELD_ANYWHERE, below). Urgent events pass
  wherever they are (is_urgent):
    attacked, destroyed            the factory or the character under attack, buildings lost
    power_short, power_low         a network short of power (a brownout stops everything)
    defences_low                   turrets out of ammo: with enemies on, an outpost is lost
    every other defence alert      defence first (the player's rule: a destroyed base costs far
                                   more than any delay, and acting early pays): defence_outgunned,
                                   evolution_tier, nest_absorbing_pollution, enemy_base_near,
                                   pollution_at_spawner, pollution_near_spawners, defence_review,
                                   buildings_damaged
    research_finished              research has stopped (an alert counts only while nothing
                                   is being researched: areas.AreaWatch)
    resources_low                  only with minutes_left <= URGENT_MINUTES, or with at least
                                   URGENT_DRY_SHARE of its drills dry (depletion.lua's stage 2)
    coverage_gap                   only when a site of it is `attacked` (a building there died
                                   lately: robots can not rebuild what lies outside coverage)
  The rest (supply_short, machines_down, belt_contaminated, construction_stalled, train_stuck,
  resources_low at 30 minutes, coverage_gap with no site attacked) wait for the sweep, which
  lists them grouped and counted; the sweep's defence line carries the defence rating too.
  The logistics alerts about a whole network (HELD_ANYWHERE: logistics_short, robots_short,
  storage_full) are held while a focus is set even though they name no place: a stock or a
  robot count wants a look at the next sweep (its logistics line), not a pull off the focus.
With no focus set, nothing here applies: every read, brief and alert is as before.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from autopilot.modules import HOME, POSITION_KEYS as MODULE_POSITION_KEYS

DEFAULT_RADIUS = 80
MIN_RADIUS = 8
MAX_RADIUS = 200
MARGIN = 32           # tiles beyond the radius that still count as the focus
PURPOSE_MAX = 160
DONE_MAX = 200
URGENT_EVENTS = ("attacked", "destroyed", "power_short", "power_low", "research_finished",
                 "defences_low", "defence_outgunned", "evolution_tier", "nest_absorbing_pollution",
                 "enemy_base_near", "pollution_at_spawner", "pollution_near_spawners",
                 "defence_review", "buildings_damaged")
HELD_ANYWHERE = ("logistics_short", "robots_short", "storage_full")
URGENT_MINUTES = 10   # resources_low at or under this many minutes left is urgent
URGENT_DRY_SHARE = 0.5  # ... or with this share of its drills dry (depletion.lua: 2 x DRY_SHARE)
FILE = "focus.json"

# where an event (or one of its places) is: modules' keys and defences_low / enemy_base_near's
POSITION_KEYS = MODULE_POSITION_KEYS + ("place",)
GROUP_KEYS = ("groups", "trains", "bases", "sites", "nests")
# where a tool call is: its own coordinates, an area's centre, a route's ends, a `do`'s steps
CALL_POINT_KEYS = ("position", "at", "start", "goal", "from", "to")


class FocusError(ValueError):
    pass


@dataclass(frozen=True)
class Focus:
    x: float
    y: float
    radius: int
    surface: str
    purpose: str
    done_when: str
    set_tick: int | None = None

    def distance(self, x: float, y: float) -> float:
        return math.hypot(x - self.x, y - self.y)

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        return self.distance(x, y) <= self.radius + margin

    def on(self, surface: Any) -> bool:
        """Whether `surface` (None: Nauvis) is the focus's."""
        return (surface if isinstance(surface, str) and surface else HOME) == self.surface

    def box(self, cap: float | None = None) -> dict:
        """The square around the focus circle (each side at most `cap` tiles)."""
        r = self.radius if cap is None else min(self.radius, cap / 2)
        return {"x1": self.x - r, "y1": self.y - r, "x2": self.x + r, "y2": self.y + r}

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def where(self) -> str:
        s = f" on {self.surface}" if self.surface != HOME else ""
        return f"({_n(self.x)}, {_n(self.y)}) r{self.radius}{s}"

    def brief(self) -> str:
        """The focus's lines in an executor's or specialist's brief."""
        return (f"Focus: {self.purpose}, around {self.where()}. Work inside it: map, scan and "
                "area_status with no area or centre read it. Going outside it (a fetch from a "
                "far chest) is allowed, but those calls are counted for the planner.")


def _n(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _text(v: Any, what: str, limit: int) -> str:
    if not isinstance(v, str) or not " ".join(v.split()):
        raise FocusError(f"{what} must be a short sentence (1 to {limit} characters)")
    v = " ".join(v.split())
    if len(v) > limit:
        raise FocusError(f"{what} is at most {limit} characters, got {len(v)}")
    return v


def make(x: Any, y: Any, radius: Any = None, surface: Any = None, purpose: Any = None,
         done_when: Any = None, tick: int | None = None) -> Focus:
    """A checked Focus from a tool's arguments (FocusError says what is wrong)."""
    if not _num(x) or not _num(y):
        raise FocusError("x and y (the focus centre, map tiles) are required to set a focus")
    if radius is None:
        radius = DEFAULT_RADIUS
    if not _num(radius) or not MIN_RADIUS <= radius <= MAX_RADIUS:
        raise FocusError(f"radius must be {MIN_RADIUS} to {MAX_RADIUS} tiles (default "
                         f"{DEFAULT_RADIUS}), got {radius!r}")
    if surface is not None and not (isinstance(surface, str) and 0 < len(surface) <= 64):
        raise FocusError("surface must be a surface name, e.g. \"vulcanus\"")
    return Focus(round(float(x), 1), round(float(y), 1), int(round(radius)), surface or HOME,
                 _text(purpose, "purpose", PURPOSE_MAX), _text(done_when, "done_when", DONE_MAX),
                 tick)


# ------------------------------------------------------------------ the store

def load(path: Path | None) -> Focus | None:
    if path is None:
        return None
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return Focus(**{k: raw[k] for k in ("x", "y", "radius", "surface", "purpose",
                                            "done_when")}, set_tick=raw.get("set_tick"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def save(path: Path, f: Focus | None) -> None:
    """Store the focus (None: clear it)."""
    if f is None:
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(f.to_dict()) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ positions

def _pos(v: Any) -> tuple[float, float] | None:
    if isinstance(v, dict) and _num(v.get("x")) and _num(v.get("y")):
        return float(v["x"]), float(v["y"])
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(_num(c) for c in v):
        return float(v[0]), float(v[1])
    return None


def positions(event: Any) -> list[tuple[float, float]]:
    """Where an event (or one place of it) is: its position fields and its places."""
    if not isinstance(event, dict):
        return []
    out = [p for p in (_pos(event.get(k)) for k in POSITION_KEYS) if p is not None]
    for place in event.get("places") or []:
        p = _pos(place)
        if p is not None:
            out.append(p)
    return out


def is_urgent(event: Any) -> bool:
    """An event that passes wherever it is (the module docstring's list)."""
    if not isinstance(event, dict):
        return False
    kind = event.get("event")
    if kind in URGENT_EVENTS:
        return True
    if kind == "coverage_gap":
        return any(isinstance(x, dict) and x.get("attacked") for x in event.get("sites") or [])
    if kind == "resources_low":
        m = event.get("minutes_left")
        if _num(m) and m <= URGENT_MINUTES:
            return True
        dry, n = event.get("dry_drills"), event.get("drills")
        return _num(dry) and _num(n) and n > 0 and dry / n >= URGENT_DRY_SHARE
    return False


def _inside(f: Focus, pos: list[tuple[float, float]]) -> bool | None:
    """True / False: some / none of the positions lie in the focus (with MARGIN); None: none."""
    if not pos:
        return None
    return any(f.contains(x, y, MARGIN) for x, y in pos)


def split_event(f: Focus | None, event: dict) -> tuple[dict | None, dict | None]:
    """(the part of the event that goes on as before, the part held for the sweep). No focus,
    an urgent event, or no position: all of it goes on. An event of another surface is held
    whole. One with places (GROUP_KEYS) is split: the places inside go on, the rest is held."""
    if f is None or not isinstance(event, dict) or is_urgent(event):
        return event, None
    if event.get("surface") is not None and not f.on(event.get("surface")):
        return None, event
    if event.get("event") in HELD_ANYWHERE:
        return None, event
    key = next((k for k in GROUP_KEYS if isinstance(event.get(k), list) and event[k]), None)
    if key is None:
        inside = _inside(f, positions(event))
        return (event, None) if inside is not False else (None, event)
    keep, held = [], []
    for g in event[key]:
        (held if _inside(f, positions(g)) is False else keep).append(g)
    if not held:
        return event, None
    if not keep:
        return None, event
    base = {k: v for k, v in event.items() if k not in (key, "more_groups", "count")}
    return {**base, key: keep, "count": len(keep)}, {**base, key: held, "count": len(held)}


def call_positions(name: str, args: Any) -> list[tuple[float, float]]:
    """The map positions a tool call names: x, y; an area's centre; a route's or line's ends; a
    `do` batch's steps. A call by unit_number alone names none."""
    if not isinstance(args, dict):
        return []
    if name == "do":
        out = []
        for st in args.get("steps") or []:
            if isinstance(st, dict):
                out += call_positions(str(st.get("tool")), st.get("args") or {})
        return out
    out = []
    if _num(args.get("x")) and _num(args.get("y")):
        out.append((float(args["x"]), float(args["y"])))
    if all(_num(args.get(k)) for k in ("x1", "y1", "x2", "y2")):
        out.append(((args["x1"] + args["x2"]) / 2, (args["y1"] + args["y2"]) / 2))
    for k in CALL_POINT_KEYS:
        p = _pos(args.get(k))
        if p is not None:
            out.append(p)
    return out


def off_focus(f: Focus | None, name: str, args: Any) -> bool | None:
    """Whether a call names a position outside the focus (radius + MARGIN); None: no focus, or
    the call names no position. A read of another surface counts as outside."""
    if f is None:
        return None
    pos = call_positions(name, args)
    if not pos:
        return None
    surface = args.get("surface") if isinstance(args, dict) else None
    if isinstance(surface, str) and surface and not f.on(surface):
        return True
    return not all(f.contains(x, y, MARGIN) for x, y in pos)
