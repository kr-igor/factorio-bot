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
MAX_TRACED = 2          # dropped packs traced per check (one supply call each)


def cause(trace: dict | None) -> list[str] | None:
    """supply's upstream trace, one short line per step: what is made against what could be,
    and what the producers lack; the drills step says how many are depleted."""
    if not isinstance(trace, dict) or not trace.get("steps"):
        return None
    out = []
    for s in trace["steps"]:
        if "drills" in s:
            out.append(f"{s.get('item')}: {s.get('actual_s')}/s from {s.get('drills')} drills "
                       f"({s.get('working', 0)} working, {s.get('depleted_drills', 0)} depleted)")
            continue
        lack = ", ".join(f"{k} ({v})" for k, v in (s.get("lacking") or {}).items())
        line = (f"{s.get('item')}: {s.get('actual_s')}/s of possible {s.get('possible_s')}/s, "
                f"{s.get('starved', 0)} of {s.get('producers', 0)} producers starved")
        out.append(line + (f", lacking {lack}" if lack else ""))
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
    def __init__(self) -> None:
        self.next_tick: int | None = None
        self.current: list[dict] = []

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

    def notice(self) -> dict | None:
        if not self.current:
            return None
        return {"items": self.current, "notice": NOTICE}
