"""Area specialists: agents that each own one part of the factory, with only that part's context.

The planner keeps the factory's design and goals. An area's specialist is a short session (the
delegate.py mechanism: its own process, MCP server, prompt and a fresh context) that owns one
area: power, research, defence, logistics or supply. It starts with a brief made of its area's
guide, its own area notes (kept per game lineage, `areas/<area>.md` beside the notebook,
written only by that area's specialist with `area_notes`), and either the planner's task or the
alert that woke it. It may design within its area (choose research, add boilers and engines, place turrets),
unlike the executor, which only carries out a settled task.

Two ways in:
- the planner calls `specialist {area, task, done_when?, max_calls?}`;
- an alert wakes it (Settings.specialist_auto): the game events of an area (TRIGGERS) seen in
  the planner's tool results are kept as pending; after the planner's next call, when no
  delegation is running and the area's cool-down (Settings.specialist_cooldown_s, wall time from
  the area's last session end) is over, the specialist starts with the alert as its task, and
  the planner's result carries `specialist` (its report, or `yielded`; continue_command waits).
  A research alert counts only while no research is running.

Supply is partitioned by place (modules.py): the planner names parts of the base with `modules`
(a box each); a supply alert or task inside one starts a session for that module alone, with
its box in the brief, its own notes (`areas/supply/<module>.md`), the lessons of its place, reads
defaulting to its box, and its own alert slot and cool-down. Outside every module: the whole-map
supply specialist, as before.

Focus (focus.py): while the planner has a focus, an alert whose places all lie outside it and
that is not urgent (focus.is_urgent: every defence alert, power, research stopped) is held for
the next sweep (`on_hold`) instead of waking a specialist; a grouped event is split, its places
inside going on as before. No focus: every alert as before.

Defence first (the player's rule: a destroyed base costs far more than any delay): a pending
defence alert wakes the defence specialist before any other area's (`due`), with the shorter
DEFENCE_COOLDOWN_S, and a proactive one (FRESH_DEFENCE: the mod raises them only on news) is
never held back by its key's back-off or a quiet period; a planner's `delegate` or other
`specialist` call made while one is due runs the defence specialist instead (tools.py,
`defence_first`). Every defence alert passes the focus (focus.is_urgent). Without alerts the
defence area is reviewed every REVIEW_TICKS of game time once a spawner is charted: the companion
reads the rating (one read, no model) and wakes the specialist (event defence_review) only when
something does not hold (review_event). A defence report line `NEEDS: <item>: why` (a production
line it cannot build) goes to the planner at once as needs_production, and stays open (Watch.
defence_gate): the planner's `delegate` / other-area `specialist` tasks are refused
(`defence_need_first`) until one names the item, or a later defence report no longer asks.

Logistics (the base as robots keep it, so it runs while the character is on another planet):
roboport coverage over every site, robots against the work, target stocks in logistic storage,
requests filled, storage room, destroyed buildings rebuilt and upgrades rolled out by robots. It
works through remote view only (network {logistics, targets, ready}, ghosts, blueprints,
deconstruction, upgrade orders, set_requests: any surface of the force): it has no walking or
hand-building tools (NO_HANDS). Wake order (`order`): defence, power, logistics, then the rest:
after defence because a rebuild follows an attack; after power because roboports charge from it
(a brownout grounds the robots, and its alerts follow from it: power first, as supply's). A
production line it needs (belts, inserters, roboports, robots, repair packs) goes to the planner
as a `NEEDS:` line, as defence's (area_needs).

Settings.specialists names the areas that are on (AUTOPILOT_SPECIALISTS, "all" or a list); none:
no `specialist` tool, no alerts, the prompt unchanged.
"""
from __future__ import annotations

import re

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from autopilot import focus as focus_mod
from autopilot.modules import slot, split, unslot

AREAS = ("power", "research", "defence", "logistics", "supply")
# Wake order (AreaWatch.order): the module docstring says why.
PRIORITY = ("defence", "power", "logistics")

# Game events (mod: events.lua, machines.lua, defences.lua, supply.lua) that wake an area.
# Every game event that asks for action has an area (watch.lua lists the events). The rest are
# news for the planner only: built, defended, alert (the player's), enemies_charted,
# resources_charted, machines_underused (tuning), outdated_machines (the planner's upgrade), platform_trouble and rocket_ready (space: no
# specialist yet), resources_low (a new outpost is design: the planner's, at once, news.URGENT_EVENTS).
TRIGGERS: dict[str, tuple[str, ...]] = {
    "power": ("power_short", "power_low"),
    "research": ("research_finished",),
    "defence": ("defences_low", "attacked", "destroyed", "enemy_base_near",
                "pollution_at_spawner", "pollution_near_spawners", "defence_outgunned",
                "evolution_tier", "nest_absorbing_pollution", "defence_review",
                "buildings_damaged"),
    # logistics before supply in AREAS: construction_stalled is the robots' (logistics) when that
    # area is on, else supply's
    "logistics": ("logistics_short", "robots_short", "storage_full", "coverage_gap",
                  "construction_stalled"),
    "supply": ("supply_short", "belt_contaminated", "machines_down", "construction_stalled",
               "train_stuck"),
}
NEWS_ONLY = ("built", "defended", "alert", "enemies_charted", "resources_charted",
             "machines_underused", "platform_trouble", "rocket_ready",
             "outdated_machines", "resources_low")

# Tools a specialist has beyond the executor's (delegate.EXECUTOR_TOOLS), per area; every
# specialist also has `area_notes`.
EXTRA_TOOLS: dict[str, tuple[str, ...]] = {
    "power": ("calc_rates", "where", "route"),
    "research": ("set_research", "calc_research", "calc_rates"),
    "defence": ("enemies", "shoot", "attack_base", "repair", "use_item", "grid_insert",
                "grid_remove"),
    "supply": ("calc_rates", "where", "route", "belt_line", "trace"),
    "logistics": ("place_block", "rebuild_list", "rebuild_plan", "enemies"),
}
# Tools an area's specialist does not get: logistics works from remote view (the character may
# be on another planet), so nothing that walks or builds by hand.
NO_HANDS: dict[str, tuple[str, ...]] = {
    "logistics": ("walk_to", "ride", "pave", "mine", "mine_area", "pickup", "pickup_many",
                  "belt_clear", "insert", "take", "service", "place", "place_line", "equip",
                  "unequip", "insert_modules", "remove_modules", "configure"),
}
# Domain-irrelevant tools excluded per specialist area to shrink sub-session tool schemas.
AREA_EXCLUDE: dict[str, tuple[str, ...]] = {
    "power": ("belt_clear", "belt_line", "set_filters", "set_splitter", "set_requests",
              "set_train_stop", "set_schedule", "place_ghost", "deconstruct_mark",
              "cancel_mark", "cancel_ghosts", "trains", "surfaces", "spm", "bottlenecks",
              "efficiency", "supply"),
    "research": ("belt_clear", "belt_line", "set_filters", "set_splitter", "set_requests",
                 "wire", "set_circuit", "set_combinator", "set_train_stop", "set_schedule",
                 "place_ghost", "deconstruct_mark", "cancel_mark", "cancel_ghosts", "trains",
                 "surfaces", "ride", "pave"),
    "defence": ("belt_clear", "belt_line", "set_filters", "set_splitter", "set_requests",
                "wire", "set_circuit", "set_combinator", "set_train_stop", "set_schedule",
                "place_ghost", "deconstruct_mark", "cancel_mark", "cancel_ghosts", "trains",
                "surfaces", "spm", "bottlenecks", "efficiency", "supply"),
    "supply": ("place_ghost", "deconstruct_mark", "cancel_mark", "cancel_ghosts", "set_requests"),
}

GUIDES: dict[str, str] = {
    "power": (
        "You own electric power: every network has enough generation for its demand, with "
        "headroom for what is being built. Keep boilers fuelled (automate their fuel with a "
        "belt or inserters from a chest when you can), add offshore pumps, boilers and steam "
        "engines at the ratio 1 : 20 : 40, and later solar panels and accumulators. Use "
        "`power` to read networks: satisfaction, demand and generation. Connect new "
        "generation to the network that is short. Don't move or remove machines that use the "
        "power: that is the planner's."),
    "research": (
        "You own research: a technology is always running and the labs never wait. Choose the "
        "next research toward the objective (calc_research gives the cost and what it needs), "
        "queue several with set_research, and keep the labs supplied with every pack the "
        "current research needs, by hand when there is no belt yet. If a pack type is not "
        "made at all, say so in your report: building a science line is the planner's. While "
        "the enemy's evolution climbs (`enemies {defence: true}`: per_hour, the next unit tier, "
        "sites marginal or outgunned), military research keeps pace in the queue: weapon "
        "damage and shooting speed, stronger turrets and ammo, walls, armour."),
    "defence": (
        "You own defence: every defended site holds ahead of the enemy's evolution, and attacks "
        "are stopped before they cost buildings. `enemies {defence: true}` rates each site "
        "(holds / marginal / outgunned, the `reason` and the unit that limits it, in_30_min), "
        "the evolution's trend and next tier, and the nests absorbing your pollution. Keep "
        "every site at holds before the evolution gets there: better ammo, more turrets on the "
        "side facing the nests, walls in front, flamethrower or laser turrets once researched; "
        "keep turrets supplied, a stock of ammo, and rebuild what attacks destroyed. After an "
        "attack, repair the damaged turrets and walls (`repair`; keep repair packs in stock) "
        "unless robots with repair packs cover the site. A nest "
        "absorbing pollution near the base is cleared while it is weak (`attack_base` with "
        "your gear, or a supplied turret creep) when its threat is within what your gear and "
        "the rating can beat; else defend the side facing it and report. Turret creep goes "
        "outside worm range: worms outrange gun turrets, so kill worms with longer-range "
        "weapons or range upgrades. Name the research you need (weapon damage, shooting speed, stronger turrets "
        "or ammo, armour) in your report. Short of ammo or turrets with plates at hand: craft "
        "them yourself, don't ask. A production line you need (ammo, turrets, walls) is "
        "the planner's: put it on its own report line `NEEDS: <item>: why`, and the planner "
        "gets it at once. A review whose rating holds everywhere ends at once with DONE. "
        "Attack other bases only when the task says so."),
    "supply": (
        "You own supply: machines get their ingredients. Start from `trace` of the short item "
        "(your task may hold one): its verdict names the cause. Else find where it is made "
        "(supply, bottlenecks, production) and why it is short: a miner out "
        "of ore, a full or empty belt, a missing input, too few machines. Fix it at the "
        "source: refill, move or add miners, add furnaces or assemblers to an existing line, "
        "clear a jam. An overextended pipeline (alert pipeline_overextended) is split in two "
        "with a storage tank and a pump. Keep changes to existing lines; a new production "
        "line is the planner's: report it. Drills out of ore: report that to the planner "
        "with the nearest untouched patches of that ore (`map` resources), not only BLOCKED: "
        "a new outpost is the planner's."),
    "logistics": (
        "You own the base as robots keep it, so it runs, is repaired and rebuilt while the "
        "player is on another planet. You work from remote view only (any surface: pass "
        "`surface`), never walking. `network {logistics: true}` reads coverage gaps by site, "
        "unfilled requests, robots, the charging queue, storage and destroyed buildings; "
        "`network {ready: true}` says what keeps the planet from being left. Keep: roboports "
        "covering every site with buildings (ghosts or a blueprint, chained in reach of the "
        "network), robots sized to the work and the queue, a target stock of building "
        "materials, repair packs and ammo (`network {targets}`: your list), requests filled, "
        "storage below 90%, destroyed buildings rebuilt (ghosts need their items in storage), "
        "upgrades as robot orders (`upgrade` with robots). A production line you need (belts, "
        "inserters, roboports, robots, repair packs) is the planner's: put it on its own report "
        "line `NEEDS: <item>: why`."),
}

# Defence first (module docstring).
DEFENCE_COOLDOWN_S = 60.0
FRESH_DEFENCE = ("defence_outgunned", "nest_absorbing_pollution", "evolution_tier",
                 "defence_review", "attacked", "destroyed", "buildings_damaged")
REVIEW_TICKS = 15 * 3600      # game ticks between two defence reviews without alerts
REVIEW_ETA_MINUTES = 30       # a next unit tier closer than this is worth a review wake
NEEDS_PREFIX = "NEEDS:"
ITEM_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")  # a prototype name, e.g. firearm-magazine

AREA_NOTES_MAX_BYTES = 3000
AREAS_DIR = "areas"
DEFAULT_CALLS = 100  # 40 was too few for build jobs; 200 let a stuck task run 70+ minutes
                     # (the planner passes max_calls for a big build)
ALERT_DETAIL_CHARS = 400


def parse_areas(raw: str | None) -> tuple[str, ...]:
    """AUTOPILOT_SPECIALISTS: "all", or a comma-separated list of AREAS; "" or None: none."""
    raw = (raw or "").strip().lower()
    if not raw or raw in ("0", "none", "off", "no"):
        return ()
    if raw in ("all", "1", "on", "yes"):
        return AREAS
    out = []
    for part in raw.split(","):
        p = part.strip()
        if p == "defense":
            p = "defence"
        if p not in AREAS:
            raise ValueError(f"AUTOPILOT_SPECIALISTS: unknown area {p!r}; areas: "
                             f"{', '.join(AREAS)} (or all)")
        if p not in out:
            out.append(p)
    return tuple(out)


def area_of(event: Any, areas: tuple[str, ...]) -> str | None:
    if not isinstance(event, dict):
        return None
    name = event.get("event")
    for area in areas:
        if name in TRIGGERS.get(area, ()):
            return area
    return None


POWER_ASK = ("Restore it so it lasts: if max generation is below demand, build more generation "
             "(boilers and engines, fuelled automatically); refuelling by hand is only a stopgap.")
ALERT_ASK = {
    "power_low": POWER_ASK,
    "power_short": POWER_ASK,
    "belt_contaminated": "A belt carries an item its consumers do not take. Find where it gets on "
                         "(the event's via / enters_at, else its suspects: inserters that may put "
                         "it there), stop that leak, then clear the item off the belts.",
    "defence_outgunned": "A site will not hold against what the evolution sends (now, or in 30 "
                         "minutes at its trend). Read `enemies {defence: true}`, strengthen the "
                         "site until it rates holds (its reason names what limits it), and name "
                         "the research that would help.",
    "evolution_tier": "Stronger enemies come soon or just came. Read `enemies {defence: true}` "
                      "and bring every site that does not hold against the new mix up to holds; "
                      "name the research that would help.",
    "nest_absorbing_pollution": "These nests absorb your pollution and will send attacks. If "
                                "your gear and the rating beat a nest's threat, clear it now "
                                "(attack_base, or supplied turrets within range of it); else "
                                "make the sites facing it hold and report.",
    "buildings_damaged": "Turrets or walls are under half health and the attack there is "
                         "over. Repair them (`repair` at each place named, with repair packs "
                         "in your inventory: craft them if you have none) unless robots with "
                         "repair packs cover the site; a site whose turrets keep getting "
                         "damaged needs more turrets or walls.",
    "defence_review": "A periodic defence review: the rating below shows what does not hold. "
                      "Fix that (better ammo, turrets, walls, clearing a weak nest absorbing "
                      "pollution); if everything holds when you read it, report DONE at once.",
    "coverage_gap": "Buildings stand outside every roboport's construction area, so robots can "
                    "not repair or rebuild them. Extend coverage to each site named (roboports "
                    "as ghosts within reach of the network, or a new network with its own "
                    "robots), the attacked ones first.",
    "logistics_short": "Items are short in logistic storage against your target stock or a "
                       "chest's request. Find why (nothing makes it, too few robots, no "
                       "provider), fix it remotely, or report NEEDS for a missing line.",
    "robots_short": "Robots fall behind: more work than construction robots, a congested "
                    "charging queue, or requests waiting with no logistic robot free. Add robots "
                    "(a request for them) or roboports where the queue is.",
    "storage_full": "Storage chests are nearly full: robots soon have nowhere to put what they "
                    "pick up. Add storage chests (ghosts) or find what floods them.",
    "research_finished": "Nothing is being researched now: queue the next several researches "
                         "toward the objective. If the labs lack packs or power, name what is "
                         "missing in your report and stop there: making packs is the supply "
                         "area's work and power the power area's.",
}

# An alert's call budget where the area's usual one is too much: queueing research takes a few
# calls (5-12 in the live run of 2026-12-13); the rest was spent on packs, another area's work.
ALERT_CALLS = {"research": 15}
# A defence review that finds everything holding ends in a few calls; one that finds work gets
# the area's budget (the event says which: review_event).


def alert_text(event: dict) -> str:
    """The alert as the specialist's task: what to do, the event and its fields, short."""
    body = json.dumps(event, separators=(",", ":"), sort_keys=True)
    if len(body) > ALERT_DETAIL_CHARS:
        body = body[:ALERT_DETAIL_CHARS] + "..."
    ask = ALERT_ASK.get(str(event.get("event")), "Find the cause and fix it.")
    return f"Alert from the game: {event.get('event')}. {capacity(event)}{ask} Event: {body}"


def capacity(event: dict) -> str:
    """A power alert's demand against the network's max generation, in MW, when both are known."""
    d, g = event.get("demand_w"), event.get("production_max_w")
    if not isinstance(d, (int, float)) or not isinstance(g, (int, float)) or d <= 0:
        return ""
    short = f": {round((d - g) / 1e6, 1)} MW short" if g < d else ""
    return f"Demand {round(d / 1e6, 1)} MW, max generation {round(g / 1e6, 1)} MW{short}. "


# The done condition of an event when it differs from its area's (ALERT_DONE).
EVENT_DONE = {
    "machines_down": "the machines named work again, or you report why not",
    "construction_stalled": "the ghosts named are built, or you report why not",
    "train_stuck": "the trains named run again, or you report why not",
    "destroyed": "what was destroyed is defended and rebuilt, or you report why not",
    "enemy_base_near": "the base named is cleared or the buildings near it defended, or you "
                       "report why not",
    "pollution_at_spawner": "the spawners the pollution reaches are cleared or the factory's "
                            "edge toward them is defended, or you report why not",
    "pollution_near_spawners": "the spawners the pollution reaches are cleared or the factory's "
                               "edge toward them is defended, or you report why not",
    "belt_contaminated": "nothing puts the item on the line any more and its belts are clear of "
                         "it, or you report why not",
    "defence_outgunned": "every site named rates holds (`enemies {defence: true}`), or you "
                         "report why not",
    "evolution_tier": "every site rates holds against the new mix, or you report why not",
    "nest_absorbing_pollution": "the nests named are cleared or the sites facing them hold, or "
                                "you report why not",
    "buildings_damaged": "the damaged turrets and walls named are back at full health, or "
                         "you report why not",
    "defence_review": "every site rates holds and no nest near the base absorbs pollution "
                      "unanswered, or you report why not",
    "coverage_gap": "every site named is inside construction coverage (`network {logistics}`), "
                    "or you report why not",
    "construction_stalled": "the ghosts named are built, or you report why not",
}


def alert_done(area: str, event: dict) -> str:
    return EVENT_DONE.get(str(event.get("event")), ALERT_DONE[area])


# A specialist's DONE is checked against the game after its session (tools.py `_verify`): power
# networks at least this satisfied.
POWER_OK = 0.95
# While a network is below this, supply and research alerts wait: their shortages follow from it.
POWER_FIRST_BELOW = 0.5


ALERT_DONE = {
    "power": "every electric network's satisfaction is back to 1 (read `power`), or you report "
             "what stops it",
    "research": "a technology is researching and more are queued, or you report what stops "
                "research",
    "defence": "the attacked place has working, supplied turrets and no enemies are near it",
    "supply": "the short item is made at least as fast as it is used, or you report why not",
    "logistics": "`network {logistics}` shows no coverage gap, no item short against its target "
                 "and no request unfilled for long, or you report why not",
}


MODULE_BRIEF = ("Work inside this box: area_status, bottlenecks, supply, trace and scan read it "
                "when you give no area or position. What lies outside it is another module's or "
                "the planner's: report what you need from there.")


def brief_text(area: str, task: str, done_when: str, max_calls: int, notes: str,
               module: Any = None) -> str:
    """A specialist's first message; `module` (modules.Module): a supply module's session."""
    parts = [f"Area: {area}"]
    if module is not None:
        parts += [module.brief(), MODULE_BRIEF]
    whose = "module" if module is not None else "area"
    parts += [f"Task: {task.strip()}", f"Done when: {done_when.strip()}",
              f"Your {whose} notes (from your earlier sessions; check them against the game):\n"
              f"{notes.strip() or '(none yet)'}",
              f"Call budget: {max_calls} tool calls (a `do` batch is one call)."]
    return "\n".join(parts)


# After an alert's specialist reports BLOCKED or BUDGET, the same alert (area, event, item) does
# not wake it again for this long: it goes to the planner as `area_alerts` instead. Live run
# 2026-12-13: the supply specialist woke ~20 times in 90 minutes on shortages only a new line
# fixes, mostly BLOCKED, holding the one character ~26 minutes.
QUIET_S = 1200.0
NOTE_REPORT_CHARS = 300
NEEDS_STATUS = "needs_production"  # quiet's status for an alert triage gave the planner


def alert_key(slot: str, event: dict) -> tuple:
    """An alert's identity for `quiet`: its slot (the area, or `supply/<module>`), event, item."""
    return (slot, event.get("event"), event.get("item") or event.get("technology"))


# Triage before a supply_short wakes the supply specialist (tools.py `_wake_specialist`): the
# companion traces the item (ap_trace, one read, no model call). A shortage only new production
# fixes (nothing makes the item, or its makers run flat out and are too few, here or where its
# chain stops) goes to the planner as `needs_production` and the alert is quiet for QUIET_S; any
# other verdict wakes the specialist with the trace in its task. Live run 2026-12-13: the supply
# specialist ended 13 of 21 sessions BLOCKED, most on shortages only a new line fixes.
TRIAGE_EVENTS = ("supply_short",)
NEEDS_PRODUCTION = ("no_producer", "too_few_producers")
TRACE_BRIEF_CHARS = 3500


def production_need(trace: Any) -> dict | None:
    """{item, verdict, detail} when the trace says new production is needed, else None."""
    v = trace.get("verdict") if isinstance(trace, dict) else None
    if not isinstance(v, dict) or not v.get("item"):
        return None
    verdict = v.get("verdict")
    detail: dict[str, Any] = {"why": v.get("why")}
    if verdict in NEEDS_PRODUCTION:
        if isinstance(v.get("detail"), dict):
            detail.update(v["detail"])
        return {"item": v["item"], "verdict": verdict, "detail": detail}
    stop = v.get("stops_at")
    if verdict == "producers_idle_inputs" and isinstance(stop, dict) \
            and stop.get("case") in NEEDS_PRODUCTION:
        detail["stops_at"] = stop
        return {"item": v["item"], "verdict": stop["case"], "detail": detail}
    return None


def trace_text(trace: dict) -> str:
    """The trace for a specialist's task: its verdict and tree as compact JSON, capped."""
    body = json.dumps({k: trace[k] for k in ("verdict", "tree", "at", "radius") if k in trace},
                      separators=(",", ":"), sort_keys=True)
    if len(body) > TRACE_BRIEF_CHARS:
        body = body[:TRACE_BRIEF_CHARS] + "..."
    return f"\nThe game's `trace` of the item (taken just now; start from its verdict): {body}"


# Several supply slots due at once (modules' alerts piling up while one session runs at a
# time): one session takes up to BATCH_MAX of them, its task listing each alert and its module.
BATCH_MAX = 4
# An alert key that comes back after its session: its own cool-down doubles each time, from the
# area's up to BACKOFF_MAX_S; forgotten after BACKOFF_RESET_S without a wake.
BACKOFF_MAX_S = 900.0
BACKOFF_RESET_S = 3600.0
WAKE_WINDOW_S = 3600.0  # wakes per slot counted over this (the timeline's backlog figures)
BATCH_TRACE_CHARS = 1500  # of each alert's trace in a batched task
BATCH_DONE = "each alert listed is fixed, or you report why not"


def batch_text(alerts: list[tuple[Any, dict, str]]) -> str:
    """A batched supply session's task: each alert (its module's box first when it has one)."""
    lines = [f"{len(alerts)} supply alerts at once: fix each, most machines first, and report "
             "on each. Your reads have no default box: give the module's area."]
    for i, (module, event, extra) in enumerate(alerts, 1):
        where = module.brief() + " " if module is not None else "Outside every module. "
        if len(extra) > BATCH_TRACE_CHARS:
            extra = extra[:BATCH_TRACE_CHARS] + "..."
        lines.append(f"{i}. {where}{alert_text(event)}{extra}")
    return "\n".join(lines)


@dataclass
class AreaWatch:
    """The planner's view of pending alerts: the latest triggering event per slot, and when
    each slot's last specialist session ended (wall clock). A slot is an area, or a supply
    module (`supply/<module>`, modules.py): a supply alert goes to the module its position lies
    in (`modules`: the game's modules, read when events come), so each module has its own
    pending alert and cool-down. An alert whose specialist could not fix it (`quiet`) goes to
    the planner (`for_planner`) instead of waking it again."""
    areas: tuple[str, ...]
    cooldown_s: float = 180.0
    clock: Callable[[], float] = time.monotonic
    quiet_s: float = QUIET_S
    modules: Callable[[], list] | None = None
    pending: dict[str, dict] = field(default_factory=dict)
    last_end: dict[str, float] = field(default_factory=dict)
    woken: int = 0
    current: dict[str, dict] = field(default_factory=dict)  # the alert a woken session works on
    quiet: dict[tuple, tuple[float, str, str]] = field(default_factory=dict)  # until, status, report
    for_planner: dict[tuple, dict] = field(default_factory=dict)
    needs: list[dict] = field(default_factory=list)  # needs_production for the planner
    defence_open: dict[str, dict] = field(default_factory=dict)  # defence NEEDS not taken on
    batches: dict[str, list[str]] = field(default_factory=dict)  # run slot: the slots it holds
    key_wakes: dict[tuple, tuple[int, float]] = field(default_factory=dict)  # key: (n, last end)
    wakes: dict[str, list[float]] = field(default_factory=dict)  # slot: its wake times
    focus: Callable[[], Any] | None = None  # the planner's focus (focus.Focus or None)
    on_hold: Callable[[dict], None] | None = None  # an alert held outside the focus
    held: int = 0  # alerts (or parts) held so far

    def _parts(self, area: str, e: dict) -> list[tuple[str, dict]]:
        if area != "supply" or self.modules is None:
            return [(area, e)]
        try:
            mods = self.modules()
        except Exception:  # noqa: BLE001 - an unreadable store: the whole map, as before
            mods = []
        return [(slot(area, m), part) for m, part in split(mods, e)]

    def _focus(self) -> Any:
        try:
            return self.focus() if self.focus is not None else None
        except Exception:  # noqa: BLE001 - an unreadable focus: no focus
            return None

    def add(self, events: Any) -> None:
        now = self.clock()
        f = self._focus()
        for ev in (events.get("events") if isinstance(events, dict) else None) or []:
            area = area_of(ev, self.areas)
            if area is None:
                continue
            if f is not None:
                ev, out = focus_mod.split_event(f, ev)
                if out is not None:
                    self.held += 1
                    if self.on_hold is not None:
                        self.on_hold(out)
                if ev is None:
                    continue
            for s, e in self._parts(area, ev):
                key = alert_key(s, e)
                q = self.quiet.get(key)
                if area == "defence" and e.get("event") in FRESH_DEFENCE:
                    q = None  # news, not the alert the specialist could not fix
                if q is not None and now < q[0] and q[1] == NEEDS_STATUS:
                    continue  # the planner was told (needs_production)
                if q is not None and now < q[0]:
                    module = unslot(s)[1]
                    who = f"{area} specialist" + (f" of module {module}" if module else "")
                    self.for_planner[key] = {
                        "area": area, **({"module": module} if module else {}),
                        "alert": _brief_event(e),
                        "note": f"the {who} reported {q[1].upper()} on this alert "
                                f"{round((now - (q[0] - self.quiet_s)) / 60)} min ago and is not "
                                f"woken for it again for {round((q[0] - now) / 60)} min: decide "
                                f"yourself, or hand it over with `specialist`. Its report: {q[2]}"}
                    continue
                self.pending[s] = e

    def take_for_planner(self) -> list[dict]:
        out = list(self.for_planner.values())
        self.for_planner.clear()
        return out

    def production_needed(self, s: str, event: dict, need: dict) -> None:
        """Triage found the alert needs new production: the planner gets `need` once, and the
        alert stays quiet for quiet_s (its specialist is not woken for it)."""
        self.current.pop(s, None)
        self.needs.append(need)
        why = str((need.get("detail") or {}).get("why") or "")
        self.quiet[alert_key(s, event)] = (self.clock() + self.quiet_s, NEEDS_STATUS,
                                           why[:NOTE_REPORT_CHARS])

    def take_needs(self) -> dict | list[dict] | None:
        """The needs_production news for the planner's result: one {item, verdict, detail}, a
        list when several, None when none."""
        out, self.needs = self.needs, []
        if not out:
            return None
        return out[0] if len(out) == 1 else out

    def handed_over(self, s: str) -> None:
        """The planner called `specialist` for an area (all its slots) or a module (its slot):
        their quiet alerts may wake it again."""
        area, module = unslot(s)
        for key in [k for k in self.quiet
                    if k[0] == s or (module is None and unslot(k[0])[0] == area)]:
            del self.quiet[key]

    def backoff(self, key: tuple, now: float) -> float:
        """The cool-down of an alert key: the area's, doubled for each session it already had
        (the same key coming back), up to BACKOFF_MAX_S."""
        n, last = self.key_wakes.get(key, (0, -1e18))
        if n == 0 or now - last > BACKOFF_RESET_S:
            return 0.0
        return min(BACKOFF_MAX_S, self.cooldown_s * 2 ** (n - 1))

    def _ready(self, s: str, now: float) -> bool:
        defence = unslot(s)[0] == "defence"
        cool = min(self.cooldown_s, DEFENCE_COOLDOWN_S) if defence else self.cooldown_s
        if now - self.last_end.get(s, -1e18) < cool:
            return False
        if defence and self.pending[s].get("event") in FRESH_DEFENCE:
            return True  # news: never held back by an older alert's back-off
        key = alert_key(s, self.pending[s])
        return now - self.key_wakes.get(key, (0, -1e18))[1] >= self.backoff(key, now)

    def order(self) -> tuple[str, ...]:
        """The areas in wake order: PRIORITY first (defence, power, logistics), then the rest."""
        return tuple(a for a in PRIORITY if a in self.areas) + \
            tuple(a for a in self.areas if a not in PRIORITY)

    def due(self) -> str | None:
        """The first slot with a pending alert past its cool-down and its key's back-off (areas
        in order, defence first, an area's whole-map slot before its modules), or None."""
        now = self.clock()
        for area in self.order():
            for s in sorted((s for s in self.pending if unslot(s)[0] == area),
                            key=lambda s: unslot(s)[1] is not None):
                if self._ready(s, now):
                    return s
        return None

    def due_more(self, area: str, besides: str, limit: int) -> list[str]:
        """Other slots of `area` that are due too (at most `limit`), for one batched session."""
        now = self.clock()
        out = [s for s in sorted(self.pending) if s != besides and unslot(s)[0] == area
               and self._ready(s, now)]
        return out[:limit]

    def take(self, s: str) -> dict | None:
        event = self.pending.pop(s, None)
        if event is not None:
            self.current[s] = event
            now = self.clock()
            times = [t for t in self.wakes.get(s, []) if now - t < WAKE_WINDOW_S] + [now]
            self.wakes[s] = times
        return event

    def wake_counts(self) -> dict:
        """For the timeline: wakes per slot over the last WAKE_WINDOW_S and the slots pending."""
        now = self.clock()
        return {"wakes_last_hour": {s: n for s, n in (
                    (s, len([t for t in ts if now - t < WAKE_WINDOW_S]))
                    for s, ts in self.wakes.items()) if n},
                "pending": sorted(self.pending)}

    def batch(self, run_slot: str, slots: list[str]) -> None:
        """One session (its slot `run_slot`) works the alerts of `slots`: its end ends them all."""
        self.batches[run_slot] = list(dict.fromkeys(slots))

    def ended(self, s: str, status: str | None = None, report: str = "") -> None:
        for one in self.batches.pop(s, None) or [s]:
            self._ended(one, status, report)

    def _ended(self, s: str, status: str | None, report: str) -> None:
        now = self.clock()
        self.last_end[s] = now
        self.pending.pop(s, None)  # what came in while it worked was its to see
        event = self.current.pop(s, None)
        if event is not None:
            key = alert_key(s, event)
            n, last = self.key_wakes.get(key, (0, -1e18))
            self.key_wakes[key] = (1 if now - last > BACKOFF_RESET_S else n + 1, now)
        if event is not None and status in ("blocked", "budget", "unverified"):
            head = " ".join(str(report).split())[:NOTE_REPORT_CHARS]
            self.quiet[alert_key(s, event)] = (now + self.quiet_s, status, head)
        if unslot(s)[0] in NEEDS_AREAS:
            got = area_needs(report, unslot(s)[0])
            self.needs[:0] = got  # the planner's top item
            if unslot(s)[0] == "defence":  # the latest defence report says what is still open
                self.defence_open = {n["item"]: n for n in got}

    def defence_gate(self, task: str) -> list[dict]:
        """Defence first for the defence specialist's NEEDS: the open needs a planner's task for
        another area must take on before it runs (none: it runs). A task naming an open need's
        item (dashes or spaces) takes it on, which closes it; the next defence report opens
        what is still missing."""
        text = " ".join(str(task).lower().replace("-", " ").split())
        for item in list(self.defence_open):
            words = " ".join(item.lower().replace("-", " ").split())
            stem = words.rstrip("s")
            if words in text or (len(stem) > 3 and stem in text):
                del self.defence_open[item]
        return list(self.defence_open.values())


def _brief_event(e: dict) -> dict:
    return {k: v for k, v in e.items() if k in ("event", "item", "technology", "produced_per_s",
                                                "demand_per_s", "satisfaction", "name", "tick")}


NEEDS_AREAS = ("defence", "logistics")  # areas whose reports hand NEEDS: lines to the planner


def area_needs(report: Any, area: str = "defence") -> list[dict]:
    """The production lines an area's report asks the planner for: its `NEEDS: <item>: why`
    lines, as needs_production entries ({item, verdict: <area>_needs, detail {why, area}})."""
    out = []
    for line in str(report or "").splitlines():
        line = line.strip().lstrip("-* ").strip()
        if not line.upper().startswith(NEEDS_PREFIX):
            continue
        body = line[len(NEEDS_PREFIX):].strip()
        item, _, why = body.partition(":")
        item = item.strip().strip("*`'\" ").lower()
        if ITEM_NAME.fullmatch(item):  # an item's name, not prose ("nothing new ...")
            out.append({"item": item[:60], "verdict": f"{area}_needs",
                        "detail": {"why": (why.strip() or body)[:NOTE_REPORT_CHARS],
                                   "area": area}})
    return out


def defence_needs(report: Any) -> list[dict]:
    return area_needs(report, "defence")


def review_event(rating: Any) -> dict | None:
    """The defence_review event for a periodic review (the rating read just now), or None when
    there is nothing to do: no spawner charted, or every site holds now and in 30 minutes with
    no turret idle or empty, no nest absorbs pollution, and no new unit tier is near."""
    if not isinstance(rating, dict) or not rating.get("spawners_charted"):
        return None
    sites = [x for x in rating.get("sites") or [] if isinstance(x, dict)]
    weak = [x for x in sites if x.get("verdict") != "holds"
            or (x.get("in_30_min") or {}).get("verdict") not in (None, "holds")
            or x.get("idle") or x.get("empty")]
    nests = [n for n in rating.get("nests_absorbing") or [] if isinstance(n, dict)]
    ev = rating.get("evolution") if isinstance(rating.get("evolution"), dict) else {}
    nxt = ev.get("next") if isinstance(ev.get("next"), dict) else {}
    eta = nxt.get("eta_minutes")
    near = isinstance(eta, (int, float)) and eta <= REVIEW_ETA_MINUTES
    if not (weak or nests or near):
        return None
    out: dict[str, Any] = {"event": "defence_review", "factor": ev.get("factor"),
                           "per_hour": ev.get("per_hour")}
    if near:
        out["next"] = nxt
    if weak:
        out["sites"] = [{k: x[k] for k in ("place", "verdict", "in_30_min", "beats", "vs",
                                           "reason", "idle", "empty") if x.get(k) is not None}
                        for x in weak[:3]]
    if nests:
        out["nests"] = [{k: n[k] for k in ("place", "spawners", "worms", "threat", "distance")
                         if k in n} for n in nests[:3]]
    return out
