"""The sweep: a short, diff-based review of the whole base, from which the planner picks its next
focus (focus.py).

The planner gets one (`sweep` in its result) when it clears its focus, every SWEEP_TICKS of game
time while it uses focus (a focus is set, or a sweep was made in this game), and on demand
(`focus {sweep: true}`). It is composed here from reads the companion already has, no new mod
read: the overview (ap_overview: sites, their working share, idle states, missing items, down
reasons, ore minutes), spm (full_set, limited_by), power (each network's demand and max
generation), the defence rating (ap_enemies {defence}), and the run's news digest (news.Digest: the alerts held outside the focus and the
attack / pollution events since the last sweep). Only what changed or matters, well under
SIZE_BYTES:
- `sites`: the overview's sites (one recipe, resource or lab group each) that are not working,
  or whose state changed since the last sweep ("was ..."); `sites_ok` counts the working ones.
  State: working (fine), starved (no ingredients, no ore, down for fuel or power, ...), idle
  (output full and the like); a site matches the last sweep's of the same name within
  MATCH_TILES.
- `science`: full sets per minute and the pack that limits it, with the change.
- `ore`: mining sites with ore minutes left (under an hour) or dry drills, worst first.
- `held_alerts`: the alerts held outside the focus since the last sweep, grouped and counted.
- `defence`: attacked / destroyed and pollution-on-spawner events since the last sweep, and the
  defence rating (`enemies {defence}`, read at each sweep): the evolution factor, its trend and
  the next unit tier, the sites outgunned or marginal, the nests absorbing pollution.
- `power`: the most loaded network's demand against its max generation (headroom).
- `logistics`: once the surface has a roboport, the robot-ready verdict (`network {ready}`):
  coverage, construction and logistic robots, items short against the target stock, and
  ready yes / no with the first reasons (LOGISTICS_REASONS) when not.
- `recurring`: a site starved or idle, or an item short (a starved site's missing item, the
  science limit, a held supply_short), in at least RECURRING_OF of the last RECURRING_WINDOW
  sweeps: a local fix did not hold, so the cause is upstream (a new patch or outpost, more
  smelting).
Its state (the last sweep's sites and science, the starved / short sets of the last sweeps) is
kept per game lineage in `sweeps.json` beside the notebook, so `recurring` spans sessions (news.Digest's held alerts and
tally are the run's: a new run starts them empty).
"""
from __future__ import annotations

import json
import math
import os
from collections import Counter
from pathlib import Path
from typing import Any

from autopilot import overview

SWEEP_TICKS = 20 * 3600      # game ticks between two periodic sweeps
FILE = "sweeps.json"
SIZE_BYTES = 1500
MATCH_TILES = 20             # a site this close to the last sweep's of its name is the same
SITE_LINES = 8
ORE_LINES = 4
HELD_LINES = 6
RATING_SITES = 2             # sites outgunned / marginal named on the defence line
LOGISTICS_REASONS = 3        # reasons the logistics line names when not robot-ready
REASON_CHARS = 90
LOGISTICS_CHARS = 360        # the logistics line at most
RECURRING_LINES = 5
RECURRING_WINDOW = 3         # sweeps looked at for `recurring`, this one included
RECURRING_OF = 2
ORE_MINUTES = 60
STARVED = ("no_ingredients", "no_minable_resources", "no_input_fluid", "no_fuel", "no_power",
           "low_power", "missing_required_fluid", "waiting_for_source_items",
           "missing_science_packs", "no_research_in_progress")


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def load(path: Path | None) -> dict:
    if path is None:
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def due(state: dict, tick: int | None) -> bool:
    """A periodic sweep is due: SWEEP_TICKS since the last one."""
    last = state.get("tick")
    return _num(tick) and _num(last) and tick - last >= SWEEP_TICKS


# ------------------------------------------------------------------ the parts

def state_of(g: dict) -> str | None:
    """working, starved or idle; None while not sampled."""
    if overview.fine(g) or (_num(g.get("working_pct")) and g["working_pct"] >= overview.OK_PCT
                            and not g.get("down")):
        return "working"
    if g.get("working_pct") is None and not g.get("down"):
        return None
    if g.get("down"):
        return "starved"
    idle = g.get("idle") or {}
    if isinstance(idle, dict) and idle:
        main = max(idle.items(), key=lambda kv: (kv[1], kv[0]))[0]
        return "starved" if main in STARVED else "idle"
    return "idle"


def _site(g: dict, gd: Any, plans: list[dict]) -> dict:
    return {"name": overview._name(g, gd, plans),
            "x": round((g.get("x1", 0) + g.get("x2", 0)) / 2),
            "y": round((g.get("y1", 0) + g.get("y2", 0)) / 2)}


def _match(site: dict, olds: list[dict]) -> dict | None:
    best = None
    for o in olds:
        if not isinstance(o, dict) or o.get("name") != site["name"]:
            continue
        d = math.hypot((o.get("x") or 0) - site["x"], (o.get("y") or 0) - site["y"])
        if d <= MATCH_TILES and (best is None or d < best[0]):
            best = (d, o)
    return best[1] if best else None


def _why(g: dict) -> str:
    idle = g.get("idle") or {}
    parts = []
    if isinstance(idle, dict) and idle:
        state, share = max(idle.items(), key=lambda kv: (kv[1], kv[0]))
        missing = g.get("missing") or {}
        miss = f" ({', '.join(sorted(missing, key=lambda k: -missing[k])[:2])})" \
            if isinstance(missing, dict) and missing else ""
        parts.append(f"{state}{miss}")
    down = g.get("down") or {}
    if isinstance(down, dict) and down:
        parts.append(", ".join(f"{r} {n}" for r, n in sorted(down.items())))
    return "; ".join(parts)


def _sites(groups: list[dict], gd: Any, plans: list[dict], last: list[dict]
           ) -> tuple[list[str], int, list[dict], list[dict]]:
    """(lines, working count, this sweep's sites, the starved / idle ones)."""
    rows, ok, now, bad = [], 0, [], []
    for g in groups:
        st = state_of(g)
        if st is None:
            continue
        s = {**_site(g, gd, plans), "state": st}
        now.append(s)
        old = _match(s, last)
        was = old.get("state") if old else None
        if st == "working":
            ok += 1
            if was and was != "working":
                rows.append((1, 0, f"{s['name']} @{s['x']},{s['y']}: working (was {was})"))
            continue
        bad.append(s)
        pct = g.get("working_pct")
        head = f"{s['name']} x{g.get('count', 0)} @{s['x']},{s['y']}: {st}"
        head += f" {pct}%" if _num(pct) else ""
        why = _why(g)
        change = f" (was {was})" if was and was != st else (" (new)" if not old and last else "")
        lost = (g.get("count") or 0) * (1 - (pct if _num(pct) else 0) / 100)
        rows.append((0, -lost, head + (f", {why}" if why else "") + change))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows], ok, now, bad


def _ore(groups: list[dict], gd: Any, plans: list[dict]) -> list[str]:
    rows = []
    for g in groups:
        if overview.kind_of(g, gd) != "mining":
            continue
        dry = (g.get("down") or {}).get("no_minable_resources") if isinstance(
            g.get("down"), dict) else None
        mins = g.get("ore_minutes")
        if not (_num(mins) and mins < ORE_MINUTES) and not (_num(dry) and dry > 0):
            continue
        s = _site(g, gd, plans)
        parts = []
        if _num(mins):
            parts.append(f"~{mins} min left")
        if _num(dry) and dry > 0:
            parts.append(f"dry {dry}/{g.get('count', 0)}")
        rows.append((mins if _num(mins) else 1e9, f"{s['name']} @{s['x']},{s['y']}: "
                     + ", ".join(parts)))
    rows.sort(key=lambda r: r[0])
    return [r[1] for r in rows[:ORE_LINES]]


def _science(spm: Any, last: dict) -> str | None:
    if not isinstance(spm, dict):
        return None
    fs, lim = spm.get("full_set"), spm.get("limited_by")
    if not _num(fs):
        return spm.get("reason")
    text = f"{fs:g} full sets/min"
    was = last.get("full_set")
    if _num(was) and was != fs:
        text += f" (was {was:g})"
    if lim:
        text += f", limited by {lim}"
        if last.get("limited_by") and last["limited_by"] != lim:
            text += f" (was {last['limited_by']})"
    elif spm.get("reason"):
        text += f": {spm['reason']}"
    return text


def _power(power: Any) -> str | None:
    nets = power.get("networks") if isinstance(power, dict) else None
    worst = None
    for n in nets if isinstance(nets, list) else []:
        if not isinstance(n, dict):
            continue
        d, g = n.get("demand_w") or 0, n.get("production_max_w") or 0
        if not (_num(d) and d > 0 and _num(g)):
            continue
        head = (g - d) / g if g > 0 else -1.0
        if worst is None or head < worst[0]:
            worst = (head, n, d, g)
    if worst is None:
        return None
    head, n, d, g = worst
    sat = n.get("satisfaction")
    sat_t = f", {round(sat * 100)}% satisfied" if _num(sat) and sat < 1 else ""
    room = f"{round(head * 100)}% headroom" if head >= 0 else "over max"
    return f"network {n.get('network')}: {d / 1e6:.1f} of {g / 1e6:.1f} MW max ({room}{sat_t})"


def held_key(e: dict) -> str:
    what = e.get("item") or e.get("resource") or e.get("technology") or ""
    return f"{e.get('event')} {what}".strip()


def _held(held: list[dict]) -> list[str]:
    c = Counter(held_key(e) for e in held if isinstance(e, dict))
    rows = [f"{k} x{n}" if n > 1 else k for k, n in c.most_common(HELD_LINES)]
    if len(c) > HELD_LINES:
        rows.append(f"+{len(c) - HELD_LINES} more kinds")
    return rows


def _n(v: Any) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def _rating(r: Any) -> list[str]:
    """The defence rating's summary (enemies {defence}): the evolution and its trend, the sites
    outgunned or marginal, the nests absorbing pollution."""
    if not isinstance(r, dict):
        return []
    parts = []
    ev = r.get("evolution") if isinstance(r.get("evolution"), dict) else {}
    if _num(ev.get("factor")):
        text = f"evolution {_n(ev['factor'])}"
        if _num(ev.get("per_hour")):
            text += f" ({ev['per_hour']:+g}/h)"
        nxt = ev.get("next") if isinstance(ev.get("next"), dict) else None
        if nxt and nxt.get("units"):
            text += f", {'/'.join(nxt['units'][:2])} from {_n(nxt.get('at'))}"
            if _num(nxt.get("eta_minutes")):
                text += f" in ~{nxt['eta_minutes']} min"
        parts.append(text)
    sites = [s for s in r.get("sites") or [] if isinstance(s, dict)]
    total = r.get("sites_total") if _num(r.get("sites_total")) else len(sites)
    bad = [s for s in sites if s.get("verdict") in ("outgunned", "marginal")]
    soon = [s for s in sites if s.get("verdict") == "marginal"
            and (s.get("in_30_min") or {}).get("verdict") == "outgunned"]
    if bad:
        where = ", ".join(f"{s['verdict']} @{_n(s['place']['x'])},{_n(s['place']['y'])} vs "
                          f"{s.get('vs')}" for s in bad[:RATING_SITES]
                          if isinstance(s.get("place"), dict))
        parts.append(f"sites {r.get('outgunned', 0)} outgunned, {r.get('marginal', 0)} marginal "
                     f"of {total} ({where})" + (f"; {len(soon)} outgunned in 30 min"
                                                if soon else ""))
    elif total:
        parts.append(f"all {total} sites hold")
    else:
        parts.append("no turrets")
    nests = [n for n in r.get("nests_absorbing") or [] if isinstance(n, dict)]
    if nests:
        n = nests[0]
        lvl = (n.get("threat") or {}).get("level")
        parts.append(f"nests absorbing pollution {len(nests) + (r.get('nests_more') or 0)} "
                     f"(nearest {_n(n.get('distance'))} tiles, threat {lvl})")
    return parts


def logistics_line(r: Any) -> str | None:
    """The robot-ready verdict (network {ready}) as one line; None before the first roboport."""
    if not isinstance(r, dict) or not isinstance(r.get("summary"), dict):
        return None
    s = r["summary"]
    if not s.get("roboports"):
        return None
    parts = [f"robot-ready {'yes' if r.get('ready') else 'no'}"]
    if _num(s.get("uncovered")):
        parts.append(f"{s['uncovered']} buildings outside coverage in {s.get('gap_sites') or 0} "
                     "sites" if s["uncovered"] else "coverage complete")
    c, lg = s.get("construction") or {}, s.get("logistic") or {}
    robots = f"robots {c.get('available', 0)}/{c.get('total', 0)} construction, " \
             f"{lg.get('available', 0)}/{lg.get('total', 0)} logistic"
    if s.get("jobs"):
        robots += f", {s['jobs']} jobs"
    if s.get("congested"):
        robots += f", {s['congested']} roboports congested"
    parts.append(robots)
    if s.get("short"):
        parts.append("short: " + ", ".join(str(x) for x in s["short"][:4]))
    reasons = [str(x)[:REASON_CHARS] for x in r.get("reasons") or []]
    if reasons and not r.get("ready"):
        parts.append("why: " + "; ".join(reasons[:LOGISTICS_REASONS]) +
                     (f" (+{len(reasons) - LOGISTICS_REASONS})"
                      if len(reasons) > LOGISTICS_REASONS else ""))
    line = "; ".join(parts)
    return line if len(line) <= LOGISTICS_CHARS else line[:LOGISTICS_CHARS - 3] + "..."


def _defence(tally: Counter, destroyed: Counter, rating: Any = None) -> str | None:
    parts = []
    if tally.get("attacked"):
        parts.append(f"attacked {tally['attacked']}")
    if tally.get("destroyed"):
        names = ", ".join(f"{k} {n}" for k, n in destroyed.most_common(3))
        parts.append(f"destroyed {tally['destroyed']}" + (f" ({names})" if names else ""))
    pol = tally.get("pollution_at_spawner", 0) + tally.get("pollution_near_spawners", 0)
    if pol:
        parts.append(f"pollution reaching spawners {pol}")
    if tally.get("enemy_base_near"):
        parts.append(f"enemy bases near {tally['enemy_base_near']}")
    parts += _rating(rating)
    return "; ".join(parts) or None


def _short_items(bad_groups: list[dict], spm: Any, held: list[dict]) -> list[str]:
    items = set()
    for g in bad_groups:
        miss = g.get("missing") or {}
        if isinstance(miss, dict):
            items.update(k for k in miss if isinstance(k, str))
    if isinstance(spm, dict) and isinstance(spm.get("limited_by"), str):
        items.add(spm["limited_by"])
    for e in held:
        if isinstance(e, dict) and e.get("event") == "supply_short" and e.get("item"):
            items.add(e["item"])
    return sorted(items)


def _recurring(bad: list[dict], items: list[str], history: list[dict]) -> list[str]:
    """Sites starved / idle and items short in RECURRING_OF of the last RECURRING_WINDOW sweeps
    (this one and the ones before it in `history`, newest last)."""
    past = history[-(RECURRING_WINDOW - 1):]
    out = []
    for s in bad:
        n = 1 + sum(1 for h in past if _match(s, h.get("sites") or []))
        if n >= RECURRING_OF:
            out.append(f"site {s['name']} @{s['x']},{s['y']}: {s['state']} in {n} of "
                       f"{len(past) + 1} sweeps")
    for it in items:
        n = 1 + sum(1 for h in past if it in (h.get("items") or []))
        if n >= RECURRING_OF:
            out.append(f"item {it}: short in {n} of {len(past) + 1} sweeps")
    return out[:RECURRING_LINES]


# ------------------------------------------------------------------ the whole

def build(*, reason: str, tick: int | None, overview_reply: Any, spm: Any, power: Any,
          held: list[dict], tally: Counter, destroyed: Counter, state: dict, gd: Any = None,
          plans: list[dict] | None = None, focus: Any = None, rating: Any = None,
          logistics: Any = None) -> tuple[dict, dict]:
    """(the sweep for the planner's result, the state to keep for the next one)."""
    plans = plans or []
    groups = [g for g in ((overview_reply or {}).get("groups") or []) if isinstance(g, dict)] \
        if isinstance(overview_reply, dict) else []
    last_sites = state.get("sites") or []
    out: dict[str, Any] = {"why": reason}
    if _num(state.get("tick")) and _num(tick):
        out["since_min"] = round((tick - state["tick"]) / 3600)
    lines, ok, now, bad = _sites(groups, gd, plans, last_sites)
    if lines:
        out["sites"] = lines[:SITE_LINES]
        if len(lines) > SITE_LINES:
            out["sites_not_listed"] = len(lines) - SITE_LINES
    was_ok = sum(1 for s in last_sites if isinstance(s, dict) and s.get("state") == "working")
    out["sites_ok"] = f"{ok}" + (f" (was {was_ok})" if last_sites and was_ok != ok else "")
    if isinstance(overview_reply, dict) and not overview_reply.get("swept"):
        out["note"] = "no machine sweep yet: sites appear about 10 game seconds into a run"
    sci = _science(spm, state)
    if sci:
        out["science"] = sci
    ore = _ore(groups, gd, plans)
    if ore:
        out["ore"] = ore
    h = _held(held)
    if h:
        out["held_alerts"] = h
    d = _defence(tally, destroyed, rating)
    if d:
        out["defence"] = d
    p = _power(power)
    if p:
        out["power"] = p
    lg = logistics_line(logistics)
    if lg:
        out["logistics"] = lg
    bad_groups = [g for g in groups if state_of(g) in ("starved", "idle")]
    items = _short_items(bad_groups, spm, held)
    history = [x for x in state.get("history") or [] if isinstance(x, dict)]
    rec = _recurring(bad, items, history)
    if rec:
        out["recurring"] = rec
        out["ask"] = "a recurring item is not fixed where it shows: fix its cause upstream"
    out["focus"] = focus.where() + f": {focus.purpose}" if focus is not None else "none"
    while len(json.dumps(out)) > SIZE_BYTES and out.get("sites") and len(out["sites"]) > 2:
        out["sites_not_listed"] = out.get("sites_not_listed", 0) + 1
        out["sites"] = out["sites"][:-1]
    new_state = {
        "tick": tick, "sites": now,
        "full_set": spm.get("full_set") if isinstance(spm, dict) else None,
        "limited_by": spm.get("limited_by") if isinstance(spm, dict) else None,
        "history": (history + [{"sites": bad, "items": items}])[-(RECURRING_WINDOW - 1):],
    }
    return out, new_state
