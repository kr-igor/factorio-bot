"""Production drops (the rule "keep the factory producing"): the companion compares the last
minute's output of the science packs with the last ten minutes' and the last hour's (the
higher of the two, so a pack that has been down for a while stays reported), once per game minute, and puts a
`production_drop` notice at the top of tool results while one has fallen. Facts only: which pack,
its rate now and before; the tools that show why are named, not a fix."""
from __future__ import annotations

from typing import Any

PACKS = ["automation-science-pack", "logistic-science-pack", "military-science-pack",
         "chemical-science-pack", "production-science-pack", "utility-science-pack",
         "space-science-pack", "metallurgic-science-pack", "electromagnetic-science-pack",
         "agricultural-science-pack", "cryogenic-science-pack", "promethium-science-pack"]
CHECK_TICKS = 3600      # one game minute between checks
MIN_BEFORE = 6.0        # per minute over the last ten minutes: below this, too small to judge
DROP_RATIO = 0.5        # the last minute under half of the ten-minute rate is a drop
NOTICE = ("production has fallen: find why before building more (area_status `short`, "
          "supply, efficiency show what is missing and where; `cause` is supply's trace of "
          "the pack's shortest ingredient, force-wide)")
REMIND_TICKS = 18000    # 5 game minutes: a drop that lasts is shown again after this
MAX_TRACED = 1          # dropped packs traced per check (one supply call each): the worst
MAX_ITEMS = 5           # drops listed in the notice, worst first; the rest counted in `more`


def _statuses(s: dict) -> str:
    """The producers' statuses of a step, most common first, `working` left out."""
    st = s.get("statuses")
    if not isinstance(st, dict):
        return ""
    return ", ".join(f"{k} {v}" for k, v in sorted(st.items(), key=lambda kv: (-kv[1], kv[0]))
                     if k != "working" and v)


def cause(trace: dict | None) -> list[str] | None:
    """supply's upstream trace, one short line per step: what is made against what could be,
    and what the producers lack; the drills step says how many are depleted."""
    if not isinstance(trace, dict) or not trace.get("steps"):
        return None
    out = []
    for s in trace["steps"]:
        if "drills" in s:
            line = (f"{s.get('item')}: {s.get('actual_s')}/s from {s.get('drills')} drills "
                    f"({s.get('working', 0)} working, {s.get('depleted_drills', 0)} depleted)")
            idle = (s.get("drills") or 0) - (s.get("working") or 0)
            why = _statuses(s)
            if idle > 0 and why:
                line += f"; {idle} of {s.get('drills')} drills not working: {why}"
            out.append(line)
            continue
        lack = ", ".join(f"{k} ({v})" for k, v in (s.get("lacking") or {}).items())
        line = (f"{s.get('item')}: {s.get('actual_s')}/s of possible {s.get('possible_s')}/s, "
                f"{s.get('starved', 0)} of {s.get('producers', 0)} producers starved")
        line += f", lacking {lack}" if lack else ""
        idle = (s.get("producers") or 0) - (s.get("working") or 0)
        why = _statuses(s)
        if idle > 0 and why:
            line += f"; {idle} of {s.get('producers')} producers not working: {why}"
        out.append(line)
    return out


def drops(last_min: dict, last_ten: dict, last_hour: dict | None = None) -> list[dict]:
    out = []
    names = set(last_ten or {}) | set(last_hour or {})
    for name in names:
        before = max(((last_ten or {}).get(name) or {}).get("produced_per_min") or 0,
                     ((last_hour or {}).get(name) or {}).get("produced_per_min") or 0)
        now = ((last_min or {}).get(name) or {}).get("produced_per_min") or 0
        if before >= MIN_BEFORE and now < DROP_RATIO * before:
            out.append({"item": name, "now_per_min": round(now, 1),
                        "before_per_min": round(before, 1)})
        elif before < MIN_BEFORE and now < MIN_BEFORE:
            # stopped: made before (a lifetime total) but under MIN_BEFORE for an hour and more
            made = max(((src or {}).get(name) or {}).get("produced_total") or 0
                       for src in (last_min, last_ten, last_hour))
            if made > 0:
                out.append({"item": name, "now_per_min": round(now, 1), "stopped": True,
                            "made_total": int(made)})
    return sorted(out, key=lambda d: d["now_per_min"] - d.get("before_per_min", MIN_BEFORE))


class DropWatch:
    """The check: the current drops, read at most once per game minute. One per run, shared by
    the planner's and its sub-sessions' tool servers (daemon.py), so N sessions do not read
    production N times; each session keeps its own `shown` state for `notice`."""
    def __init__(self) -> None:
        self.next_tick: int | None = None
        self.current: list[dict] = []
        self._shown: dict = {}

    def due(self, tick: int | None) -> bool:
        return tick is not None and (self.next_tick is None or tick >= self.next_tick)

    def update(self, tick: int, last_min: dict, last_ten: dict,
               last_hour: dict | None = None) -> None:
        self.next_tick = tick + CHECK_TICKS
        self.current = drops(last_min, last_ten, last_hour)

    def update_surfaces(self, tick: int, per_surface: dict[str, tuple]) -> None:
        """The same per surface (production statistics are per surface): `per_surface` is
        {surface: (last_min, last_ten, last_hour)}; each drop names its surface."""
        self.next_tick = tick + CHECK_TICKS
        out: list[dict] = []
        for name, (a, b, c) in per_surface.items():
            out.extend({**d, "surface": name} for d in drops(a, b, c))
        self.current = sorted(out, key=lambda d: d["now_per_min"] - d.get("before_per_min",
                                                                          MIN_BEFORE))

    def notice(self, tick: int | None = None, shown: dict | None = None) -> dict | None:
        """The notice, once when a drop starts or its items change, then again at most every
        REMIND_TICKS while it lasts; None on every other call (and once it has recovered).
        `shown`: the calling session's memory (default: this watch's own). The MAX_ITEMS worst
        drops are listed, the rest counted in `more`; only the worst carries its `cause`."""
        shown = self._shown if shown is None else shown
        if not self.current:
            shown.clear()
            return None
        items = tuple(sorted((d["item"], d.get("surface") or "") for d in self.current))
        due = (items != shown.get("items") or shown.get("tick") is None or tick is None
               or tick - shown["tick"] >= REMIND_TICKS)
        if not due:
            return None
        shown["items"], shown["tick"] = items, tick if tick is not None else 0
        listed = [d if i == 0 else {k: v for k, v in d.items() if k != "cause"}
                  for i, d in enumerate(self.current[:MAX_ITEMS])]
        out = Notice(items=listed)
        out.key = tuple(sorted((d["item"], d.get("surface") or "", bool(d.get("stopped")))
                               for d in self.current))
        if len(self.current) > MAX_ITEMS:
            out["more"] = len(self.current) - MAX_ITEMS
        out["notice"] = NOTICE
        return out


class Notice(dict):
    """A notice; `key`: every drop's (item, surface, stopped), listed or counted in `more`."""
    key: tuple | None = None


def projection(notice) -> object:
    """What a session compares to elide a notice it already saw (tools.py UNCHANGED_KEYS):
    every drop's item, surface and stopped state, not the rates, which change every minute,
    nor the order of the listed few."""
    if not isinstance(notice, dict):
        return notice
    if getattr(notice, "key", None) is not None:
        return notice.key
    return (tuple(sorted((d.get("item"), d.get("surface") or "", bool(d.get("stopped")))
                         for d in notice.get("items") or [] if isinstance(d, dict))),
            notice.get("more") or 0)
