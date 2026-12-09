"""The companion's objective check (spec: "Objective check"; green-science plan, Task 13).

A rate objective (`<item> at <n> per second|minute`, or `<n>/s`, `<n>/min`) is not taken on
Claude's word: when Claude ends its session with OBJECTIVE COMPLETE, the daemon samples
`ap_finished {recipe}` (the crafts every machine of the force on that recipe has finished since it
was built) at the claim, lets the game run WINDOW_S game seconds with the mod's own `wait` action
(yielded at the real-time cap and continued, as Claude's waits are), samples again, and passes the
claim when

    (sum after - sum before) x products per craft  >=  rate x WINDOW_S x TOLERANCE

Hand-crafted items are not in products_finished, so they never count; a machine taken away during
the window takes its crafts with it (the sum only drops), one built during it counts from zero.
The check reads the world only (ap_finished, ap_data for the recipe's products) and runs the game
with `wait`, which changes nothing (honesty.lua item 15). A failed check returns the measured rate;
the daemon tells Claude and the run goes on (daemon.py).

Objectives without a recognisable rate (or naming an item without a recipe of that name) are not
checked: Claude's word is recorded, as before.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from autopilot import protocol
from autopilot.game import GameClient
from autopilot.protocol import GameError
from autopilot.rcon import RconUnavailable

WINDOW_S = 600          # 10 game minutes
TOLERANCE = 0.95
TICKS_PER_S = 60
MAX_WAIT_TICKS = 36000  # wait.lua's MAX_TICKS
# interrupted waits the check goes on after (the character was bitten: the game still ran)
RETRY_REASONS = ("damaged",)

# Plain-language names of items in objectives -> the item (and its recipe, named after it).
ITEM_ALIASES = (
    (r"red science|automation[ -]science[ -]packs?", "automation-science-pack"),
    (r"green science|logistic[ -]science[ -]packs?", "logistic-science-pack"),
    (r"military science|military[ -]science[ -]packs?", "military-science-pack"),
    (r"blue science|chemical[ -]science[ -]packs?", "chemical-science-pack"),
    (r"(?:green|electronic) circuits?|electronic[ -]circuits?", "electronic-circuit"),
    (r"iron gears?(?: wheels?)?|iron-gear-wheels?|gears?", "iron-gear-wheel"),
    (r"iron plates?|iron-plates?", "iron-plate"),
    (r"copper plates?|copper-plates?", "copper-plate"),
    (r"steel plates?|steel-plates?", "steel-plate"),
    (r"copper cables?|copper-cables?", "copper-cable"),
)
_RATE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:/\s*|per\s+|an?\s+|each\s+)(s|sec|second|m|min|minute)s?\b", re.I)
_NAME_RE = re.compile(r"\b([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\b")


@dataclass(frozen=True)
class RateTarget:
    item: str
    recipe: str
    per_s: float
    text: str  # the part of the objective the rate was read from

    def as_dict(self) -> dict:
        return asdict(self)


def parse_objective(objective: str | None) -> RateTarget | None:
    """The rate an objective asks for, or None. The item: the first alias (ITEM_ALIASES) or
    dashed prototype-like name in the objective; the rate: the first `<n> per second|minute`
    (`<n>/s`, `<n>/min`)."""
    if not objective:
        return None
    text = objective.strip()
    m = _RATE_RE.search(text)
    if m is None:
        return None
    n = float(m.group(1))
    if n <= 0:
        return None
    unit = m.group(2).lower()
    per_s = n / 60 if unit.startswith("m") else n
    lowered = text.lower()
    best: tuple[int, str] | None = None
    for pattern, item in ITEM_ALIASES:
        found = re.search(r"\b(?:" + pattern + r")\b", lowered)
        if found and (best is None or found.start() < best[0]):
            best = (found.start(), item)
    named = _NAME_RE.search(lowered)
    if named and (best is None or named.start() < best[0]):
        name = named.group(1)
        best = (named.start(), name[:-1] if name.endswith("s") and not name.endswith("ss")
                else name)
    if best is None:
        return None
    return RateTarget(item=best[1], recipe=best[1], per_s=per_s, text=m.group(0))


def needed(target: RateTarget, window_s: float = WINDOW_S, tolerance: float = TOLERANCE) -> float:
    return target.per_s * window_s * tolerance


async def products_per_craft(game: GameClient, target: RateTarget) -> float | None:
    """How many of the item one craft of the recipe makes (ap_data), None if the recipe is
    unknown or does not make it."""
    try:
        r = await game.data({"recipe": target.recipe})
    except GameError:
        return None
    total = 0.0
    for p in r.get("products") or []:
        if isinstance(p, dict) and p.get("name") == target.item:
            amount = p.get("amount")
            if isinstance(amount, (int, float)):
                total += amount
            elif isinstance(p.get("amount_min"), (int, float)):
                total += (p["amount_min"] + p.get("amount_max", p["amount_min"])) / 2
    return total or None


def _machines(reply: dict) -> dict[int, int]:
    return {m["unit_number"]: int(m.get("products_finished") or 0)
            for m in reply.get("machines") or [] if isinstance(m, dict)
            and isinstance(m.get("unit_number"), int)}


async def _run_ticks(game: GameClient, ticks: int, *, cap_s: float, poll_interval_s: float,
                     give_up_s: float) -> dict:
    """One `wait {ticks}`, continued through every real-time-cap yield; the final status."""
    kw = {"poll_interval_s": poll_interval_s, "give_up_s": give_up_s}
    result = await game.run_command(protocol.WAIT, {"ticks": ticks}, cap_s, **kw)
    while result.get("status") == protocol.S_YIELDED and game.current_command_id:
        result = await game.continue_command(game.current_command_id, cap_s, **kw)
    return result


async def objective_check(game: GameClient, target: RateTarget, *, window_s: float = WINDOW_S,
                          tolerance: float = TOLERANCE, cap_s: float = 120.0,
                          poll_interval_s: float = 0.25, give_up_s: float = 5.0) -> dict:
    """Sample, run the game window_s game seconds, sample again; the verdict.

    status: "passed" / "failed" (measured), or "incomplete" (the window could not be run: the
    run was taken back or ended, the game unreachable; `reason` says why; the claim is then
    unverified)."""
    out: dict[str, Any] = {"target": target.as_dict(), "window_s": window_s,
                           "tolerance": tolerance}
    try:
        per_craft = await products_per_craft(game, target)
        out["products_per_craft"] = per_craft or 1.0
        before = await game.finished(target.recipe)
    except GameError as e:
        return {**out, "status": "incomplete", "reason": e.code, "detail": e.detail}
    except RconUnavailable as e:
        return {**out, "status": "incomplete", "reason": "game_unreachable", "detail": str(e)}
    t0 = before.get("tick")
    out.update(claim_tick=t0, machines_at_claim=before.get("machines_total"),
               finished_at_claim=before.get("sum"))
    window_ticks = int(round(window_s * TICKS_PER_S))
    tick = t0 if isinstance(t0, int) else None
    after, waits = before, 0
    while True:
        remaining = window_ticks if tick is None or t0 is None else window_ticks - (tick - t0)
        if remaining <= 0:
            break
        result = await _run_ticks(game, min(remaining, MAX_WAIT_TICKS), cap_s=cap_s,
                                  poll_interval_s=poll_interval_s, give_up_s=give_up_s)
        waits += 1
        status, reason = result.get("status"), result.get("reason")
        if status == "error" or (status not in (protocol.S_FINISHED,) and
                                 not (status == protocol.S_INTERRUPTED
                                      and reason in RETRY_REASONS)):
            return {**out, "status": "incomplete", "reason": reason or status,
                    "detail": result.get("detail"), "waits": waits}
        try:
            now = await game.finished(target.recipe)
        except (GameError, RconUnavailable) as e:
            return {**out, "status": "incomplete", "reason": "finished_failed",
                    "detail": str(e), "waits": waits}
        new_tick = now.get("tick")
        if not isinstance(new_tick, int) or (tick is not None and new_tick <= tick):
            # the game did not move: don't loop on a wait that runs no time
            return {**out, "status": "incomplete", "reason": "no_game_time", "waits": waits}
        tick = new_tick
        after = now
        if t0 is None:
            break
    ticks = (tick - t0) if isinstance(tick, int) and isinstance(t0, int) else None
    crafts = int((after.get("sum") or 0) - (before.get("sum") or 0))
    products = crafts * (per_craft or 1.0)
    seconds = (ticks / TICKS_PER_S) if ticks else window_s
    need = needed(target, window_s, tolerance)
    m0, m1 = _machines(before), _machines(after)
    statuses: dict[str, int] = {}
    for m in after.get("machines") or []:
        if isinstance(m, dict):
            statuses[str(m.get("status"))] = statuses.get(str(m.get("status")), 0) + 1
    out.update(
        status="passed" if products >= need else "failed", end_tick=tick, ticks=ticks,
        waits=waits, crafts=crafts, products=products, needed=round(need, 3),
        measured_per_s=round(products / seconds, 4) if seconds else None,
        machines=after.get("machines_total"),
        machines_listed=len(m1),
        machines_gone=len(set(m0) - set(m1)), machines_new=len(set(m1) - set(m0)),
        statuses=statuses)
    return out


def failure_text(check: dict) -> str:
    """What Claude is told after a failed check (the resume prompt)."""
    t = check.get("target") or {}
    rate = t.get("per_s")
    measured = check.get("measured_per_s")
    secs = check.get("window_s", WINDOW_S)
    return (f"Your objective was checked from the world and is NOT met yet: over {secs / 60:g} "
            f"game minutes after your claim, your machines on {t.get('recipe')} finished "
            f"{check.get('products')} {t.get('item')} ({measured} per second; hand-crafted ones "
            f"do not count), and the objective needs {rate:g} per second "
            f"({check.get('needed')} in that time, {check.get('tolerance', TOLERANCE):.0%} of "
            f"{rate:g} x {secs:g} s). Machines on that recipe now: {check.get('machines')} "
            f"({check.get('statuses')}). The game is paused where the check ended. Find what "
            "holds production back (area_status, power, finished), fix it, and say OBJECTIVE "
            "COMPLETE again when the rate is there.")
