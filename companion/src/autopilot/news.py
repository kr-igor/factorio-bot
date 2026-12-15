"""The news digest: the game events no sub-session acts on, for the planner, at most one of each
kind per DIGEST_TICKS of game time, merged across surfaces.

machines_underused, outdated_machines and resources_charted (areas.NEWS_ONLY: tuning, upgrades
and exploring are the planner's) come per surface, and underused again every 10 game minutes on
each: with several planets and platforms they were the biggest share of every result. Here:
- every session's tool server gives them to the run's one Digest (daemon.py) instead of
  attaching them; sub-sessions (executor, specialist, look) never see them;
- the planner's results carry them as game_events of the same kinds (the prompt's shapes), at
  most one per kind per DIGEST_TICKS, and only when one came since it last saw that kind: the
  DIGEST_GROUPS biggest groups across surfaces (each with its `surface` when more than one
  surface reports), the rest counted in `more_groups`; resources_charted's nearest patches.
resources_low (URGENT_EVENTS: a patch running dry, a new outpost to plan) is not digested: a
sub-session that sees it hands it to the Digest, and the planner's next result carries it, the
latest per group (surface, resource, place) only.
Underused / outdated reports are snapshots: the latest per surface stands for it, and one older
than STALE_TICKS (the mod stopped repeating it: it cleared) is dropped.

The sweep's run-level inputs (sweep.py) are kept here too, since every session feeds the Digest:
`held`, the alerts held outside the planner's focus (focus.split_event), and `tally` /
`destroyed`, the attack and pollution events (sweep.DEFENCE_EVENTS) any session met; take_sweep
hands them over and starts again.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

DIGEST_EVENTS = ("machines_underused", "outdated_machines", "resources_charted")
URGENT_EVENTS = ("resources_low",)  # held for the planner, given at its next result
DIGEST_TICKS = 10 * 3600     # game ticks between two digests of a kind (the underused reminder)
DIGEST_GROUPS = 8            # groups (patches) listed per digest, across surfaces
STALE_TICKS = {"machines_underused": 25 * 3600, "outdated_machines": 65 * 3600}
MAX_PATCHES = 64             # resources_charted patches kept between two digests
HELD_MAX = 200               # held alerts kept between two sweeps (the oldest dropped)
HELD_KEYS = ("event", "item", "resource", "technology", "surface", "count", "minutes_left",
             "tick")
DEFENCE_EVENTS = ("attacked", "destroyed", "pollution_at_spawner", "pollution_near_spawners",
                  "enemy_base_near")


def _idle(g: dict) -> float:
    """A group's idle machines (count x the share not working): the underused ranking."""
    c = g.get("count") if isinstance(g.get("count"), (int, float)) else 0
    w = g.get("working_pct") if isinstance(g.get("working_pct"), (int, float)) else 0
    return c * (100 - w) / 100


class Digest:
    def __init__(self) -> None:
        self.latest: dict[tuple[str, str], tuple[int, dict]] = {}  # (kind, surface): (tick, ev)
        self.patches: list[tuple[int, int, dict]] = []  # (seq, tick, patch with surface)
        self.seq: dict[str, int] = {}                  # events added per kind so far
        self._n = 0
        self.urgent: dict[tuple, dict] = {}            # (kind, surface, resource, place): event
        self.held: list[dict] = []                     # alerts held outside the focus
        self.tally: Counter = Counter()                # DEFENCE_EVENTS since the last sweep
        self.destroyed: Counter = Counter()            # destroyed buildings by name, the same

    def hold(self, event: dict) -> None:
        """An alert held outside the focus, for the next sweep (its key fields only)."""
        self.held.append({k: event[k] for k in HELD_KEYS if event.get(k) is not None})
        del self.held[:-HELD_MAX]

    def count(self, events: list) -> None:
        """Attack and pollution events any session met, for the next sweep."""
        for e in events:
            kind = e.get("event") if isinstance(e, dict) else None
            if kind in DEFENCE_EVENTS:
                self.tally[kind] += 1
                if kind == "destroyed" and e.get("name") != "character":
                    self.destroyed[str(e.get("name"))] += 1

    def take_sweep(self) -> tuple[list[dict], Counter, Counter]:
        """(held alerts, defence tally, destroyed by name) since the last sweep; cleared."""
        out = (self.held, self.tally, self.destroyed)
        self.held, self.tally, self.destroyed = [], Counter(), Counter()
        return out

    def add(self, events: list[dict], tick: int | None) -> None:
        tick = tick or 0
        for e in events:
            kind = e.get("event") if isinstance(e, dict) else None
            if kind in URGENT_EVENTS:
                pos = e.get("position") if isinstance(e.get("position"), dict) else {}
                place = tuple(round(v / 32) if isinstance(v, (int, float)) else None
                              for v in (pos.get("x"), pos.get("y")))
                self.urgent.pop((kind, e.get("surface"), e.get("resource"), place), None)
                self.urgent[(kind, e.get("surface"), e.get("resource"), place)] = e
                continue
            if kind not in DIGEST_EVENTS:
                continue
            self._n += 1
            self.seq[kind] = self._n
            surface = str(e.get("surface") or "")
            if kind == "resources_charted":
                for p in e.get("patches") or []:
                    if isinstance(p, dict):
                        self.patches.append((self._n, tick, {**p, "surface": surface}))
                more = e.get("more")
                if isinstance(more, int) and more > 0:
                    self.patches.append((self._n, tick, {"more": more, "surface": surface}))
                del self.patches[:-MAX_PATCHES]
            else:
                self.latest[(kind, surface)] = (tick, e)

    def take(self, tick: int | None, shown: dict) -> list[dict]:
        """The digest events due for a session (`shown`: its memory {kind: (tick, seq)})."""
        tick = tick or 0
        out = list(self.urgent.values())
        self.urgent.clear()
        for kind in DIGEST_EVENTS:
            seq = self.seq.get(kind, 0)
            last = shown.get(kind)
            if seq == 0 or (last is not None and (seq <= last[1]
                                                  or tick - last[0] < DIGEST_TICKS)):
                continue
            e = (self._patches(last[1] if last else 0) if kind == "resources_charted"
                 else self._groups(kind, tick))
            shown[kind] = (tick, seq)
            if e is not None:
                out.append(e)
        return out

    def _groups(self, kind: str, tick: int) -> dict | None:
        stale = STALE_TICKS.get(kind, 0)
        for k in [k for k, (t, _) in self.latest.items()
                  if k[0] == kind and stale and tick - t > stale]:
            del self.latest[k]
        reports = [(k[1], e) for k, (_, e) in self.latest.items() if k[0] == kind]
        if not reports:
            return None
        several = len(reports) > 1
        groups: list[dict] = []
        more = 0
        for surface, e in reports:
            for g in e.get("groups") or []:
                if isinstance(g, dict):
                    groups.append({**g, "surface": surface} if several and surface else g)
            if isinstance(e.get("more_groups"), int):
                more += e["more_groups"]
        rank = _idle if kind == "machines_underused" else (lambda g: g.get("count") or 0)
        groups.sort(key=lambda g: -rank(g))
        out: dict[str, Any] = {"event": kind, "groups": groups[:DIGEST_GROUPS]}
        if not several:
            out.update({k: v for k, v in reports[0][1].items()
                        if k not in ("groups", "more_groups", "event")})
        else:
            out["surfaces"] = len(reports)
        more += max(0, len(groups) - DIGEST_GROUPS)
        if more:
            out["more_groups"] = more
        return out

    def _patches(self, after: int) -> dict | None:
        new = [p for s, _, p in self.patches if s > after]
        listed = sorted((p for p in new if "more" not in p),
                        key=lambda p: p.get("distance") if isinstance(p.get("distance"),
                                                                     (int, float)) else 1e9)
        more = sum(p["more"] for p in new if "more" in p) + max(0, len(listed) - DIGEST_GROUPS)
        if not listed and not more:
            return None
        surfaces = {p.get("surface") for p in new}
        rows = [p if len(surfaces) > 1 else {k: v for k, v in p.items() if k != "surface"}
                for p in listed[:DIGEST_GROUPS]]
        out: dict[str, Any] = {"event": "resources_charted", "patches": rows}
        if len(surfaces) == 1 and next(iter(surfaces)):
            out["surface"] = next(iter(surfaces))
        if more:
            out["more"] = more
        return out


def split(events: list[dict], kinds: tuple[str, ...]) -> tuple[list[dict], list[dict]]:
    """(the events of `kinds`, the rest), in order."""
    news = [e for e in events if isinstance(e, dict) and e.get("event") in kinds]
    rest = [e for e in events if not (isinstance(e, dict) and e.get("event") in kinds)]
    return news, rest
