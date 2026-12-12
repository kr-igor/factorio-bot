"""Attack summaries (the player's rule: attack notices come first and override everything else).

The companion folds `attacked` and `destroyed` game events into a short `under_attack` summary
per place (events within 32 tiles of a place join it), kept while attacks there are recent. Every tool result carries it as
its FIRST field while any place is under attack, so Claude cannot read past it. Facts only: where,
what was hit or lost, by what, and how long ago."""
from __future__ import annotations

from typing import Any

CELL = 32             # tiles: events closer than this are one place
RECENT_TICKS = 3600   # 60 s of game time: a place stays "under attack" this long after its last event
MAX_PLACES = 4


class AttackLog:
    def __init__(self) -> None:
        self.places: dict[tuple[int, int], dict[str, Any]] = {}
        self.character: dict[str, Any] | None = None  # the latest hits on the character

    def add(self, events: list) -> None:
        for e in events:
            if not isinstance(e, dict) or e.get("event") not in ("attacked", "destroyed"):
                continue
            pos = e.get("position") or {}
            if e.get("name") == "character":  # the player's rule: the character comes first
                c = self.character or {"hits": 0, "by": set()}
                c["hits"] += 1
                c["at"] = pos
                c["surface"] = e.get("surface")
                c["health"] = e.get("health")
                if e.get("cause"):
                    c["by"].add(e["cause"])
                c["last_tick"] = max(c.get("last_tick", 0), e.get("tick") or 0)
                c["died"] = c.get("died", False) or e["event"] == "destroyed"
                self.character = c
                continue
            try:
                x, y = float(pos["x"]), float(pos["y"])
            except (KeyError, TypeError, ValueError):
                continue
            # one place per attack: join the nearest place within CELL tiles, else start one
            surface = e.get("surface")
            key = next((k for k, q in self.places.items()
                        if q.get("surface") == surface
                        and abs(q["at"]["x"] - x) <= CELL and abs(q["at"]["y"] - y) <= CELL),
                       (surface, round(x), round(y)))
            p = self.places.setdefault(key, {"at": {"x": pos["x"], "y": pos["y"]},
                                             "surface": surface,
                                             "attacked": 0, "destroyed": {}, "by": set(),
                                             "first_tick": e.get("tick"), "last_tick": 0})
            if e["event"] == "attacked":
                p["attacked"] += 1
            else:
                name = e.get("name", "?")
                p["destroyed"][name] = p["destroyed"].get(name, 0) + 1
            if e.get("cause"):
                p["by"].add(e["cause"])
            p["last_tick"] = max(p["last_tick"], e.get("tick") or 0)

    def summary(self, tick: int | None) -> dict | None:
        """The places attacked within RECENT_TICKS of `tick` (most recent first), or None."""
        if tick is None:
            return None
        for key in [k for k, p in self.places.items() if tick - p["last_tick"] > RECENT_TICKS]:
            del self.places[key]
        if self.character is not None and tick - self.character["last_tick"] > RECENT_TICKS:
            self.character = None
        if not self.places and self.character is None:
            return None
        res: dict[str, Any] = {}
        if self.character is not None:
            c = self.character
            res["you"] = {"hits": c["hits"], "health": c["health"], "at": c["at"],
                          **({"surface": c["surface"]} if c.get("surface") else {}),
                          "by": sorted(c["by"]),
                          "seconds_ago": round(max(0, tick - c["last_tick"]) / 60),
                          **({"died": True} if c["died"] else {})}
        places = sorted(self.places.values(), key=lambda p: -p["last_tick"])
        out = []
        for p in places[:MAX_PLACES]:
            out.append({**({"surface": p["surface"]} if p.get("surface") else {}),
                        "at": p["at"], "attacked": p["attacked"], "destroyed": p["destroyed"],
                        "by": sorted(p["by"]),
                        "seconds_ago": round(max(0, tick - p["last_tick"]) / 60)})
        if out:
            res["places"] = out
        res["notice"] = ("you are under attack: defend yourself first" if "you" in res
                         else "your buildings are under attack: this comes first")
        if len(places) > MAX_PLACES:
            res["more_places"] = len(places) - MAX_PLACES
        return res
