"""The MCP server Claude plays through: game tools over GameClient, recorded on the run timeline.

Claude Code sees these as `mcp__factorio__<tool>`. Arguments are validated here, against the raw
JSON Claude sent, before any RCON traffic: the SDK's own (pydantic) validation would coerce "5"
to 5.0 and silently drop unknown arguments, so `FactorioServer.call_tool` takes the raw
arguments and the declared signatures only serve as the published schemas (with
`additionalProperties: false` added). Every call, rejected ones included, records exactly one
`tool_call` timeline entry. Results are compact JSON text; an error result is flagged isError.

Game events (research finished, a building of ours built by someone else, destroyed or attacked,
a power network short of power, pollution reaching an enemy spawner, the player's alerts) come
from the mod with every ap_status the tools send; whatever has arrived since
the last tool result is attached to the next result of any tool as `game_events`
({"events": [...], "dropped"?: n}), so Claude sees them without asking.

Long runs (longrun.py; the daemon passes a RunGuard and an isolation gate): before a tool runs,
the session must have passed the isolation check (else `isolation_refused`) and no cap may be
reached (else `cap_reached`, the call not run). After it: the call is counted, and a checkpoint
save, a notes snapshot or a run summary is made when one is due. Every result is kept under a
size (RESULT_LIMIT: 12 KB, 48 KB for the tools that return a plan): past it the longest lists
are shortened from the end, and `trimmed` says which and how long they were; the tool_call entry
records `result_bytes` (the size before trimming).

The player's panel (display only; nothing Claude reads changes): `goal` sets the panel's goal line
(ap_goal; kept per game lineage beside the notebook, a `goal` timeline entry, returned by
notes_read, sent again when a session starts); every action's `why` goes with its ap_act for the
"Now:" line; `thinking_since` / `thinking_report` count the seconds since the last action ended,
which the daemon's poll sends as ap_poll's thinking_s at most once per THINKING_STEP_S.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import contextlib
import copy
import hashlib
import inspect
import json
import logging
import math
import re
import time
import uuid
from collections import Counter as collections_counter
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools import Tool
from mcp_types import CallToolResult, TextContent
from pydantic import Field

from autopilot import focus as focus_mod, sweep as sweep_mod
from autopilot import areas, compact, delegate, modules as modules_mod, tiers, attacks, drops, lessons, mistakes, news, overview, perf, protocol, rebuild, shaping, space_args, wiki
from autopilot.config import Settings, data_dir
from autopilot.game import TILES_SIDE, GameClient, _lists, error_result
from autopilot.planning import efficiency as plan_efficiency
from autopilot.planning import blocks, flow, geometry, listing, plans, rail, rates, route, validate
from autopilot.planning import script as plan_script
from autopilot.planning.gamedata import GameData
from autopilot.protocol import GameError
from autopilot.rcon import RconUnavailable
from autopilot.runs import Run

log = logging.getLogger(__name__)

SERVER_NAME = "factorio"
ACTION_TOOLS = ("do", "walk_to", "ride", "pave", "mine", "mine_area", "craft", "craft_cancel", "place", "place_line", "build_plan",
                "pickup", "pickup_many", "belt_clear", "upgrade", "insert", "take", "service",
                "equip", "unequip", "set_filters", "set_splitter", "set_requests", "insert_modules", "remove_modules",
                "wire", "set_circuit", "set_combinator",
                "configure", "set_research", "wait", "continue_command", "cancel",
                "set_train_stop", "set_schedule",
                "shoot", "attack_base", "repair", "use_item", "grid_insert", "grid_remove",
                "rocket_silo", "platform_create", "platform_schedule", "platform_requests",
                "landing_pad_requests", "platform_build", "space_travel",
                "place_ghost", "deconstruct_mark", "cancel_mark", "cancel_ghosts")
DO_ACTIONS = ("walk_to", "mine", "mine_area", "pickup", "pickup_many", "belt_clear", "upgrade",
              "place", "place_line",
              "build_plan", "craft", "craft_cancel", "insert", "take", "service", "equip",
              "unequip", "configure", "set_filters", "set_splitter", "set_requests",
              "set_research", "insert_modules", "remove_modules", "wire", "set_circuit",
              "set_combinator", "set_train_stop", "set_schedule", "wait", "place_ghost",
              "deconstruct_mark", "cancel_mark", "cancel_ghosts")
# the reads a batch may hold (a small result each); `route` only calculates
DO_READS = ("observe_self", "scan", "entity", "circuit", "area_status", "production", "stock",
            "efficiency", "supply", "bottlenecks", "power", "can_place", "finished", "belt_line",
            "route")
DO_TOOLS = DO_ACTIONS + DO_READS
# Actions that walk into reach by themselves when the target is too far (_call_reaching)
AUTO_REACH = ("insert", "take", "pickup", "place", "configure", "belt_clear")
REACH_STANCE = 3  # tiles from the target where that walk may end (reach is ~10; a building's centre is not walkable)
MAX_DO_STEPS = 20
DO_READ_BYTES = 1500  # a read step's result kept whole in a batch result up to this size
DO_STOP_ON = ("failure", "never")
OBSERVATION_TOOLS = ("belt_line", "observe_self", "scan", "research", "entity", "data", "production", "spm", "stock", "trace",
                     "area_status", "power", "pollution", "finished", "map", "can_place",
                     "supply", "bottlenecks", "efficiency", "network", "circuit", "trains", "enemies", "rocket_silos",
                     "platforms", "landing_pad", "surfaces")
ROBOTS_CHECK_EVERY = 20  # planner calls between two robots checks (on its observe_self)
ROBOT_TECHS = ("construction-robotics", "personal-roboport-equipment")
_ROBOTS = ("Construction robots are researched and you wear no roboport: robots build ghosts "
           "(place_ghost, build_plan with as_ghosts) and remove deconstruct_mark'ed buildings, "
           "with no walking or hand-building, inside the construction area of ")
ROBOTS_NOTE = _ROBOTS + "a roboport you place that holds construction robots."
ROBOTS_NOTE_PERSONAL = _ROBOTS + ("a placed roboport holding construction robots, or of "
                                  "personal-roboport-equipment in your powered armour grid "
                                  "(grid_insert) with the robots in your inventory.")
# Every this many action calls while no goal is set, a result carries `goal_unset`.
GOAL_NUDGE_EVERY = 10
# Every this many actions since this session last set its goal, a result carries `goal_stale`
# (the first one after GOAL_NUDGE_EVERY actions, for a goal left from an earlier session).
GOAL_STALE_EVERY = 60

NOTE_TOOLS = ("notes_read", "notes_write", "goal", "decide", "lesson")
WIKI_TOOLS = ("wiki_search", "wiki")  # the official Factorio wiki (wiki.py); no game time
WIKI_COUNT_FILE = "wiki_lookups.txt"  # in the run directory: lookups made so far in this run
NOTES_KEEP_FRACTION = 0.4  # notes_write refuses to shrink a notebook below this (replace: true)
NOTES_WARN_BYTES = 3000    # notes_write warns above this (the notebook is read in every session)
NOTES_REFUSE_BYTES = 6000  # ...and refuses a write above this that is not smaller than the notebook
NOTES_SHRINK_FROM = 200    # ...when the notebook is at least this many bytes
DECIDE_TEXT_MAX = 500


def facts_topics() -> dict[str, str]:
    """prompts/facts.md's "## topic" sections: the basics `data` gives with `facts`."""
    out, name = {}, None
    text = (Path(__file__).parent / "prompts" / "facts.md").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return {k: v.strip() for k, v in out.items()}
# blocks sent as UNCHANGED when this session's last copy is the same (None: from any tool)
UNCHANGED_KEYS: dict[str, frozenset[str] | None] = {
    "production_drop": None,
    "area_alerts": None,
    "needs_production": None,
    "fine": frozenset({"area_status"}),  # the overview's fine modules (overview.py)
    "equipment": frozenset({"observe_self"}),
    "personal_network": frozenset({"observe_self"}),
    "robots": frozenset({"observe_self"}),
    "notes": frozenset({"notes_read"}),   # the notebook as this session last read it
    "available": frozenset({"research"}),  # the technologies that can be researched now
}
UNCHANGED = "unchanged since you last saw it"
ALL_SURFACES = "all"  # area_status / power surface: every surface, a line each
ALL_SURFACES_PAGES = 25  # pages of the surfaces read (20 rows each) an "all" read goes through
# blocks compared by a projection, not whole (the rest of a changed-looking block is noise)
UNCHANGED_SAME: dict[str, Callable[[Any], Any]] = {
    "production_drop": drops.projection,
    "area_alerts": lambda v: _alert_keys(v), "needs_production": lambda v: _alert_keys(v)}
PLANNER_ALERTS_MAX = 5  # area_alerts / needs_production entries listed, the rest counted
DECIDE_OPTIONS_MAX = 8
GOAL_MAX = 120  # characters of the panel's goal line (the mod's cap too)
THINKING_STEP_S = 5  # the thinking seconds go to the mod in steps of this (one poll per step)
PLANNING_TOOLS = ("calc_rates", "calc_research", "where", "plan_transform", "plan_tile",
                  "plan_footprint", "plan_check", "plan_rates", "route", "rail_line", "plan_save",
                  "plan_show", "plan_list", "plan_delete", "plan_bill", "rebuild_list", "rebuild_plan")
GAMEDATA_FILE = "gamedata.json"  # the run's ap_dump, fetched once (again after research)
MAX_CALC_TARGETS = 10
MAX_CALC_RATE = 10000.0  # items per second
MAX_CALC_MAP = 40  # machines / recipes entries
MAX_CALC_TECHS = 30
MAX_CALC_LABS = 1000
MAX_SHIFT = 10000  # plan_transform / plan_tile: tiles a plan may move
MAX_TILE_COPIES = 50
MAX_RATE_INPUTS = 40  # plan_rates / plan_check: input entries
MAX_INPUT_RATE = 10000.0  # items per second
CHECK_MARGIN = 10  # plan_check: tiles of world fetched around the plan (pole reach 9, pickups)
CONTEXT_MARGIN = 30  # plan_check context world: tiles read around the plan (a big pole's wires)
MAX_CHECK_SIDE = 320  # plan_check: tiles per side of the world it fetches (5 x 5 ap_tiles blocks)
PLAN_SHOW_BYTES = 4000  # plan_show: entities per page
SCRIPT_SHOW_BYTES = 5000  # script_show: code per page
NOTES_PAGE = 8000  # notes_read: characters per page
NOTES_HEADINGS = 12  # notes_write: the section headings its result lists
# A fresh planner session's first message (orientation): these reads, bounded
ORIENT_TOOLS = ("notes_read", "observe_self", "spm", "research", "area_status")
ORIENT_NOTES_CHARS = 6000
ORIENT_PART_BYTES = 2400
FINISHED_LISTED = 20  # finished: machines listed (machines_total counts all)
RESULT_BYTES = 8000  # a planning result's JSON is kept under this
ROTATIONS_DEG = (0, 90, 180, 270)
MAX_SCAN_RADIUS = 64
MAX_SCAN_TYPES = 32
ENTITY_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PROTOTYPE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAX_CRAFT_COUNT = 10000
MAX_MINE_COUNT = 10000
MAX_NOTES_BYTES = 16384  # the notebook, as UTF-8
MAX_TRANSFER_COUNT = 1000000
TAKE_INVENTORIES = ("output", "fuel", "input", "chest", "ammo", "any")
DIRECTIONS = ("north", "east", "south", "west")
# Rails, rail signals and rolling stock take all 16 (the mod refuses the in-between ones for
# anything else, naming the entity).
DIRECTIONS16 = rail.NAMES
TRAIN_FILTER_LIMIT = 1_000_000
MAX_ENEMY_RADIUS = 256
MAX_SHOOT_S = 120
MAX_REPAIR_RADIUS = 64  # repair: tiles around the point (the mod's cap)
MAX_SCHEDULE_RECORDS = 40
MAX_WAIT_CONDITIONS = 10
WAIT_PLAIN = ("full", "empty", "passenger_present", "passenger_not_present", "robots_inactive",
              "fuel_full")
WAIT_TIMED = ("time", "inactivity")
WAIT_COMPARATORS = ("<", ">", "=", ">=", "<=", "!=")
ROTATIONS = ("cw", "ccw")
MAX_RESEARCH_QUEUE = 7
MAX_WAIT_TICKS = 36000  # the mod's cap: 10 game minutes
PLAIN_WAIT_CAP_TICKS = 3600  # a wait on `ticks` alone (no condition) runs at most 1 game minute
PLAIN_WAIT_NOTE = ("shortened to 1 game minute: a wait with no `until` only stands idle. Machines "
                   "run while you build, so build meanwhile and read rates later (`production`, "
                   "or `finished` before and after); wait `until` a condition when your next "
                   "step truly needs it.")
WAIT_CONDITIONS = ("research_done", "item_count", "entity_output", "entity_status", "respawned",
                   "queue_empty", "crafted")
ENTITY_STATUS_RE = re.compile(r"^[a-z][a-z_]*$")
DATA_KINDS = ("recipe", "item", "entity", "technology")
PRODUCTION_SECONDS = (60, 600, 3600)
MAX_PRODUCTION_NAMES = 20
MAX_PLAN_ENTITIES = 300  # the mod's cap, lines' entities included; an inline plan's cap
MAX_STORED_ENTRIES = plans.MAX_STORED_ENTRIES  # a stored plan's (build_plan sends it in chunks)
BUILT_LISTED = 30  # build_plan by name: built entries listed per call
MAX_WORLD_BLOCKS = 100  # build_plan / plan_bill by name: ap_tiles blocks read around a plan
MAX_AREA_SIDE = 256  # area_status: tiles per side (the mod's cap)
# A supply module's session (modules.py): these reads, given no area, read the module's box
AREA_KEYS = ("x1", "y1", "x2", "y2")
MODULE_AREA_TOOLS = ("area_status", "bottlenecks", "supply", "efficiency")
MAX_POLLUTION_RADIUS = 2048
SUPPLY_ITEMS = 10  # supply: items asked for (the mod's cap)
STOCK_ITEMS, STOCK_NEAREST = 8, 10  # stock: items asked for, nearest buildings listed (mod caps)
TRACE_RADIUS, TRACE_DEPTH = 256, 5  # trace: the mod's caps
MAP_TYPES = ("resources", "enemies", "buildings")
MAX_MAP_SIDE = 4096  # map: an area's tiles per side, a radius at most half (the mod's cap)
MAX_MAP_PAGE = 10000
MAX_ORE_SIDE = 256  # map ore_tiles: an area's tiles per side (the mod's cap)
MAX_GHOST_SIDE = 64  # deconstruct_mark / cancel_mark / cancel_ghosts: tiles per side (the mod's)
MAX_BELT_LINE = 3000  # belt_line: belts walked (the mod's cap)
MAX_BELT_CLEAR = 200  # belt_clear: belts of the line looked at (the mod's cap)
BELT_CLEAR_STANDOFF = 3  # belt_clear's walk into reach stops this many tiles from the belt
MAX_NETWORK_RADIUS = 128  # network: tiles around a point (the mod's cap)
MAX_CAN_PLACE = 200  # can_place: positions per call (the mod's cap)
CHECK_CONTEXTS = ("world",)  # plan_check's context (absent: the default)
MAX_MINE_AREA_SIDE = 128  # mine_area: tiles per side (the mod's cap)
MINE_AREA_KINDS = ("trees", "rocks")
MAX_UPGRADE_SIDE = 64  # upgrade: the area, tiles per side (the mod's cap)
MAX_PAVE_SIDE = 64  # pave: the area, tiles per side (the mod's cap)
MAX_PICKUP_MANY = 200  # pickup_many: buildings per command (the mod's cap)
MAX_SERVICE_TARGETS = 500  # service: buildings per call (the mod's result-size bound)
MAX_SERVICE_SIDE = 256  # service: an area's tiles per side (the mod's cap)
EQUIP_SLOTS = ("armor", "gun", "ammo")
FILTER_MODES = ("whitelist", "blacklist")
SPLITTER_PRIORITIES = ("left", "right", "none")
MAX_FILTER_ITEMS = 5
MAX_REQUESTS = 40
MAX_REQUEST_COUNT = 1_000_000
MAX_TARGETS = 40  # network {targets}: items in a surface's target stock (logistics.lua's)
MAX_SERVICE_ITEMS = 20  # service: insert / take / keep entries
SERVICE_REMAINING_LISTED = 100  # service: report.remaining unit_numbers listed
PLAN_ENTITY_KEYS = ("name", "x", "y", "direction", "item", "type")
# planning tools: the plan format's recipe and item modules ({module: count}, module_slots.lua)
PLANNING_ENTITY_KEYS = PLAN_ENTITY_KEYS + ("recipe", "module_items")
MAX_MODULE_SLOTS = 8  # module_items: per machine (the game's most is 5: an electromagnetic plant)
PLAN_LINE_KEYS = ("item", "from", "to", "direction", "underground")
UG_TYPES = ("input", "output")  # an underground belt's end
# Claude Code is launched with MCP_TOOL_TIMEOUT=600000 ms. A tool call must return well before
# that, so the cap plus the unreachable give-up time must leave this much room.
MCP_TOOL_TIMEOUT_S = 600
TIMEOUT_MARGIN_S = 60
RESULT_KEYS = ("status", "reason", "report", "events", "tick")
# Any tool result is kept under this many bytes of JSON (the ~8 KB rule, with room for the game
# events attached to it); the tools that return a whole plan (up to 300 entries) get more.
RESULT_LIMIT = 12000
PLAN_RESULT_LIMIT = 48000
PLAN_RESULT_TOOLS = ("plan_transform", "plan_tile", "route", "rail_line", "plan_show")

# The script tools (plan_script Task 5): Claude's layout code, run in the sandbox
# (planning/script.py). Planning tools: no game time passes.
SCRIPT_TOOLS = ("script_save", "script_edit", "script_run", "script_show", "script_list",
                "script_delete", "place_block")
MAX_SCRIPT_EDITS = 30  # script_edit: replacements per call
BOOK_ENTITIES = 250  # entities per blueprint_store command (build_plan.lua parses at most 300)
BLOCK_KINDS = ("block", "one-off")  # script_save kind: one-off silences the block note
PROBE_BACKFILL = 5  # scripts saved before probes existed, probed per script_list / retrospective
BLOCKS_RETRO_REPEAT = 3  # an unchanged `blocks` retrospective item comes back after 3
PLANNING_TOOLS += SCRIPT_TOOLS
PLAN_RESULT_TOOLS += ("script_run",)  # show_plan: a plan of up to 300 entries inline
SCRIPT_LIST_CAP = plan_script.LIST_CAP  # scripts per script_list page
SCRIPT_RUNS_SHOWN = 5  # script_show: the last runs listed
MAX_SCHEMA_BYTES = 4096  # a params_schema as JSON (it is shown again by script_show)
SCRIPT_CHECK_ERRORS = 10  # script_run: check errors listed when the plan is not ok
SCRIPT_RESULT_BYTES = RESULT_LIMIT - 1500  # script_run's result without show_plan, before events
TRIAL = "trial"  # script_run with inline code: the name its traceback frames carry
REBUILD_PLACES = 6  # rebuild_list: places listed
PLAN_LIST_CAP = 50  # plan_list: plans per page (the store has no cap on their number)

INSTRUCTIONS = (
    "You control one Factorio character under the same rules as a human player: walking at "
    "walking speed, mining by hand within reach, crafting at crafting speed, building, picking "
    "up and filling or emptying buildings within reach, nothing created from nothing. "
    "Observations take no game time of their own and each result carries the tick it was taken "
    "at; actions take the game time a player's would. Observe before acting; every action "
    "needs a short `why`. The planning tools (calc_rates, plan_check, plan_rates, route, ...) "
    "count and check designs you make; they never design for you. "
    "area_status, scan, map, production, power and entity results carry a `snapshot` id; call "
    "again with the same arguments and `since: <id>` to get only what changed (added, removed, "
    "changed, an `unchanged` count; `unchanged: true` when nothing did). An unknown or stale "
    "id returns the whole result with `full: true`."
)


class ArgError(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason, self.detail = reason, detail


def dumps(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)


# ------------------------------------------------------------------ raw argument checks

def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _number(args: dict, key: str) -> float:
    if key not in args or args[key] is None:
        raise ArgError("bad_args", f"{key} is required")
    v = args[key]
    if not _is_number(v):
        raise ArgError("bad_args", f"{key} must be a finite number (not a string), got {v!r}")
    return v


def _check_why(args: dict) -> None:
    why = args.get("why")
    if why is None:
        raise ArgError("why_required", "why is required: say briefly why you take this action")
    if not isinstance(why, str):
        raise ArgError("bad_args", f"why must be a string, got {why!r}")
    if not why.strip():
        raise ArgError("why_required", "why must not be blank: say briefly why you take this "
                       "action")


def _why_missing(why: Any) -> bool:
    """No why given (absent, null or blank): the call takes a default one (dispatch)."""
    return why is None or isinstance(why, str) and not why.strip()


def _given(args: dict, key: str) -> bool:
    return args.get(key) is not None


# Keys whose values are numbers in every tool: a number sent as text ("40") is taken as the number.
NUMERIC_KEYS = frozenset(("x", "y", "x1", "y1", "x2", "y2", "radius", "limit", "count",
                          "unit_number", "ticks", "max_ticks", "seconds", "nearest", "max_belts",
                          "max_calls", "dx", "dy", "depth"))
_NUMBER_TEXT_RE = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")


def _lenient(args: dict, allowed: set | frozenset | None,
             structured: frozenset | None = None, booleans: frozenset | None = None) -> dict:
    """Forgive the slips the models make most (live runs 2026-12-13: ~300 failed calls): `why`
    given to a tool that has none is dropped, and a number sent as text is the number. A list or
    object sent as JSON text to a parameter that takes one (`structured`: a second-tier tool's
    schema is not listed, and the model then writes its lists as text; live runs 2026-12-14:
    platform_build 10 refusals) is that list or object. "true" / "false" (any case) sent to a
    boolean parameter (`booleans`; live run 2026-12-15: enemies {defence: "true"}) is the
    boolean."""
    out = dict(args)
    if allowed is not None and "why" in out and "why" not in allowed:
        del out["why"]
    for k in (booleans or frozenset()) & out.keys():
        v = out[k]
        if isinstance(v, str) and v.strip().lower() in ("true", "false"):
            out[k] = v.strip().lower() == "true"
    for k in NUMERIC_KEYS & out.keys():
        v = out[k]
        if isinstance(v, str) and _NUMBER_TEXT_RE.match(v):
            f = float(v)
            out[k] = int(f) if f.is_integer() and "." not in v else f
    for k in (structured or frozenset()) & out.keys():
        v = out[k]
        if isinstance(v, str) and v.lstrip()[:1] in ("[", "{"):
            try:
                parsed = json.loads(v)
            except ValueError:
                continue
            if isinstance(parsed, (list, dict)):
                out[k] = parsed
    return out


# Wrong argument names the models send most (live run 2026-12-16: ~250 refused calls), per tool:
# {wrong: canonical}. Applied by _aliases only when the canonical name is absent and the wrong one
# is not a parameter of the tool; anything else unknown stays an error.
ARG_ALIASES: dict[str, dict[str, str]] = {
    "place": {"name": "item"},
    "place_line": {"name": "item"},
    "can_place": {"item": "name"},
    "craft": {"item": "recipe", "quantity": "count"},
    "stock": {"item": "items"},
    "supply": {"item": "items"},
    "notes_write": {"notes": "text"},
    "tool_help": {"tool": "name"},
    "take": {"from": "unit_number"},
    "goal": {"goal": "text"},
    "route": {"from": "start", "to": "goal"},
    "do": {"commands": "steps"},
    "plan_show": {"plan_name": "name"},
    "plan_delete": {"plan_name": "name"},
    "calc_research": {"technology": "technologies"},
    "where": {"item": "name"},
    "upgrade": {"from_name": "from", "to_name": "to"},
    "grid_insert": {"name": "equipment"},
    "grid_remove": {"name": "equipment"},
}
SCAN_BOX = ("x1", "y1", "x2", "y2")
# insert's slot is the game's choice (as a click): an `inventory` naming one of these is dropped
INSERT_SLOTS_DROPPED = ("fuel", "input", "chest", "ammo", "any", "main", "default")


def _as_number(v: Any) -> float | None:
    if _is_number(v):
        return v
    if isinstance(v, str) and _NUMBER_TEXT_RE.match(v):
        return float(v)
    return None


def _xy_pair(v: Any) -> list[float] | None:
    if isinstance(v, dict) and set(v) == {"x", "y"}:
        xv, yv = _as_number(v["x"]), _as_number(v["y"])
        if xv is not None and yv is not None:
            return [xv, yv]
    return None


def _unpack_box(out: dict, own: set, aliased: dict) -> None:
    """Unpack `area` / `box` (`{x1, y1, x2, y2}` or `{left_top, right_bottom}`) or top-level
    `left_top`/`right_bottom` into top-level corners when absent."""
    if any(out.get(k) is not None for k in SCAN_BOX):
        return
    if "left_top" in out and "right_bottom" in out and "left_top" not in own:
        lt, rb = _xy_pair(out["left_top"]), _xy_pair(out["right_bottom"])
        if lt is not None and rb is not None:
            del out["left_top"], out["right_bottom"]
            for c, n in zip(SCAN_BOX, (lt[0], lt[1], rb[0], rb[1])):
                out[c] = n
            aliased["left_top, right_bottom"] = "x1, y1, x2, y2"
            return
    for key in ("area", "box"):
        v = out.get(key)
        if key in own or not isinstance(v, dict):
            continue
        vals = None
        if set(v) == set(SCAN_BOX):
            cand = [_as_number(v[c]) for c in SCAN_BOX]
            if all(n is not None for n in cand):
                vals = cand
        elif set(v) == {"left_top", "right_bottom"}:
            lt, rb = _xy_pair(v["left_top"]), _xy_pair(v["right_bottom"])
            if lt is not None and rb is not None:
                vals = [lt[0], lt[1], rb[0], rb[1]]
        if vals is not None:
            del out[key]
            for c, n in zip(SCAN_BOX, vals):
                out[c] = n
            aliased[key] = "x1, y1, x2, y2"
            return


def _unpack_center(out: dict, own: set, aliased: dict) -> None:
    """Unpack `center` / `centre` `{x, y}` dicts into top-level x, y when absent."""
    if out.get("x") is not None or out.get("y") is not None:
        return
    for key in ("center", "centre"):
        v = out.get(key)
        xy = _xy_pair(v) if key not in own else None
        if xy is not None:
            del out[key]
            out["x"], out["y"] = xy
            aliased[key] = "x, y"
            return


def _check_unknown(tool: str, args: dict, allowed: set,
                   aliased: dict | None = None) -> None:
    effective = set(allowed)
    if aliased:
        if tool == "walk_to" and "radius" in aliased:
            effective.add("_tolerance")
        if tool == "scan" and ("name" in aliased or "names" in aliased):
            effective.add("_names")
    unknown = sorted(set(args) - effective)
    if not unknown:
        return
    hint = ""
    if tool == "stock" and "unit_number" in unknown:
        hint = " (to inspect one building or chest, use `entity`)"
    elif tool == "trace" and "unit_number" in unknown:
        hint = " (for one entity, use `entity`; `trace` takes {item, x?, y?})"
    elif tool == "where" and "radius" in unknown:
        hint = (" (`where` computes one placement's footprint; to find existing entities in an "
                "area, use `scan`)")
    allowed_s = ", ".join(sorted(allowed)) or "none"
    raise ArgError("bad_args", f"unknown argument(s): {', '.join(unknown)}; {tool} takes: "
                   f"{allowed_s}{hint}")


def _plan_lines(lines: Any, err_prefix: str = "lines must be a list of {item, from, to} objects") -> list[dict[str, Any]]:
    if not isinstance(lines, list):
        raise ArgError("bad_args", f"{err_prefix}, got {lines!r}")
    out = []
    for j, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise ArgError("bad_args", f"lines[{j}] must be an object {{item, from, to}}")
        if "name" in line and "item" not in line:
            line = {**line, "item": line["name"]}
            line.pop("name")
        extra = sorted(set(line) - set(PLAN_LINE_KEYS))
        if extra:
            raise ArgError("bad_args", f"lines[{j}]: unknown key(s) {', '.join(extra)}")
        try:
            out.append(_line_args(line))
        except ArgError as e:
            raise ArgError(e.reason, f"lines[{j}]: {e.detail}") from None
    return out


def _aliases(tool: str, args: dict, allowed: dict[str, set],
             have: Callable[[str], bool]) -> tuple[str, dict, dict]:
    """The call with the wrong argument names the models use most put right (ARG_ALIASES and the
    shapes below): (tool, args, aliased {given: taken as}). `have(tool)`: the session has it."""
    own = allowed.get(tool)
    if own is None:
        return tool, args, {}
    out, aliased = dict(args), {}

    def absent(k: str) -> bool:
        return out.get(k) is None

    for wrong, canon in ARG_ALIASES.get(tool, {}).items():
        if wrong in out and wrong not in own and absent(canon):
            v = out.pop(wrong)
            if tool in ("stock", "supply", "calc_research") and isinstance(v, str):
                v = [v]
            out[canon] = v
            aliased[wrong] = canon
    if tool in ("area_status", "power") and out.get("surface") == "*":
        out["surface"] = ALL_SURFACES
        aliased["surface"] = ALL_SURFACES
    if tool == "stock" and isinstance(out.get("items"), str):
        out["items"] = [out["items"]]
        aliased.setdefault("items", "list[str]")
    if tool == "calc_research" and isinstance(out.get("technologies"), str):
        out["technologies"] = [out["technologies"]]
        aliased.setdefault("technologies", "list[str]")
    if tool in compact.COMPACT_TOOLS and "detail" in own and out.get("detail") == "full":
        out["detail"] = True
        aliased["detail"] = "true"
    if tool == "walk_to" and "radius" in out and "radius" not in own and \
            absent("tolerance") and absent("_tolerance"):
        rv = _as_number(out["radius"])
        if rv is not None and 0 < rv <= 20:
            del out["radius"]
            out["_tolerance"] = rv
            aliased["radius"] = "tolerance"
    if tool == "scan" and absent("_names"):
        if "names" in out and "names" not in own:
            v = out.pop("names")
            out["_names"] = [v] if isinstance(v, str) else v
            aliased["names"] = "types"
        elif "name" in out and "name" not in own:
            v = out.pop("name")
            out["_names"] = [v] if isinstance(v, str) else v
            aliased["name"] = "types"
    if tool == "do" and out.get("stop_on") is False:
        out["stop_on"] = "never"
        aliased["stop_on"] = "never"
    if tool == "wait" and "seconds" in out and "seconds" not in own and absent("ticks") and \
            absent("until"):
        sec = _as_number(out["seconds"])
        if sec is not None and sec > 0:
            del out["seconds"]
            out["ticks"] = max(1, round(sec * 60))
            aliased["seconds"] = "ticks"
    if tool == "can_place":
        if "x" in out and "y" in out and "x" not in own and absent("positions"):
            xv, yv = _as_number(out["x"]), _as_number(out["y"])
            if xv is not None and yv is not None:
                del out["x"], out["y"]
                out["positions"] = [[xv, yv]]
                aliased["x, y"] = "positions"
        pos = out.get("positions")
        if isinstance(pos, dict) and _xy_pair(pos) is not None:
            out["positions"] = [_xy_pair(pos)]
            aliased["positions"] = "[[x, y]]"
        elif isinstance(pos, list) and any(isinstance(p, dict) for p in pos):
            conv = [_xy_pair(p) if isinstance(p, dict) else p for p in pos]
            if all(p is not None for p in conv):
                out["positions"] = conv
                aliased["positions"] = "[[x, y]]"
    if tool == "calc_rates":
        if isinstance(out.get("targets"), dict):
            cleaned = {}
            changed = False
            for k, v in out["targets"].items():
                sk = k.strip("\"'") if isinstance(k, str) and len(k) >= 2 and k[0] == k[-1] and \
                    k[0] in ("\"", "'") else k
                changed = changed or sk != k
                cleaned[sk] = v
            if changed and len(cleaned) == len(out["targets"]):
                out["targets"] = cleaned
                aliased["targets"] = "stripped quotes from keys"
        if absent("targets"):
            item_k = "item" if "item" in out else ("target" if "target" in out else None)
            rate_k = "rate" if "rate" in out else ("rate_per_s" if "rate_per_s" in out else None)
            if item_k and rate_k and item_k not in own and rate_k not in own:
                iname, rval = out.get(item_k), _as_number(out.get(rate_k))
                if isinstance(iname, str) and rval is not None:
                    del out[item_k], out[rate_k]
                    out["targets"] = {iname: rval}
                    aliased[f"{item_k}, {rate_k}"] = "targets"
    if tool in ("scan", "map", "area_status", "bottlenecks", "supply", "efficiency"):
        _unpack_box(out, own, aliased)
        _unpack_center(out, own, aliased)
    if tool == "map":
        if out.get("resources") is True and "resources" not in own and absent("types"):
            del out["resources"]
            out["types"] = ["resources"]
            aliased["resources"] = "types"
        elif isinstance(out.get("resources"), str) and "resources" not in own and absent("resource"):
            out["resource"] = out.pop("resources")
            aliased["resources"] = "resource"
        if out.get("ore_tiles") is True and isinstance(out.get("resource"), str) and \
                all(k in out for k in SCAN_BOX):
            coords = [_as_number(out[k]) for k in SCAN_BOX]
            if all(c is not None and float(c).is_integer() for c in coords):
                out["ore_tiles"] = {"resource": out.pop("resource"),
                                    **{k: int(out.pop(k)) for k in SCAN_BOX}}
                aliased["ore_tiles"] = "{resource, x1, y1, x2, y2}"
        elif isinstance(out.get("ore_tiles"), str) and "x" in out and "y" in out and "radius" in out:
            xv, yv, rv = _as_number(out["x"]), _as_number(out["y"]), _as_number(out["radius"])
            if xv is not None and yv is not None and rv is not None and rv > 0:
                del out["x"], out["y"], out["radius"]
                out["ore_tiles"] = {"resource": out["ore_tiles"],
                                    "x1": math.floor(xv - rv), "y1": math.floor(yv - rv),
                                    "x2": math.ceil(xv + rv), "y2": math.ceil(yv + rv)}
                aliased["x, y, radius"] = "ore_tiles box"
    if tool in ("area_status", "bottlenecks", "supply", "efficiency") and \
            all(absent(k) for k in SCAN_BOX) and \
            all(k in out and k not in own for k in ("x", "y", "radius")):
        xv, yv, rv = _as_number(out["x"]), _as_number(out["y"]), _as_number(out["radius"])
        if xv is not None and yv is not None and rv is not None and rv > 0:
            del out["x"], out["y"], out["radius"]
            out["x1"], out["y1"] = xv - rv, yv - rv
            out["x2"], out["y2"] = xv + rv, yv + rv
            aliased["x, y, radius"] = "x1, y1, x2, y2"
    if tool == "scan" and all(k in out for k in SCAN_BOX):
        box = [_as_number(out[k]) for k in SCAN_BOX]
        if all(v is not None for v in box):
            x1, y1, x2, y2 = box
            for k in SCAN_BOX:
                del out[k]
            need_xy = absent("x") and absent("y")
            if need_xy:
                out["x"], out["y"] = (x1 + x2) / 2, (y1 + y2) / 2
            if absent("radius"):
                half = math.ceil(max(abs(x2 - x1), abs(y2 - y1)) / 2)
                out["radius"] = min(max(half, 1), MAX_SCAN_RADIUS)
            aliased["x1, y1, x2, y2"] = "x, y, radius" if need_xy else "radius"
    if tool == "take" and "items" in out and "items" not in own and absent("item"):
        v = out["items"]
        if isinstance(v, dict) and len(v) == 1:
            (item, n), = v.items()
            del out["items"]
            out["item"] = item
            if absent("count") and _as_number(n) is not None:
                out["count"] = n
            aliased["items"] = "item, count"
        elif isinstance(v, list) and len(v) == 1 and isinstance(v[0], str):
            del out["items"]
            out["item"] = v[0]
            aliased["items"] = "item"
    if tool == "insert" and "inventory" not in own and out.get("inventory") in \
            INSERT_SLOTS_DROPPED:
        del out["inventory"]
        aliased["inventory"] = "dropped: insert picks the slot as a click does"
    if tool == "research" and "set" in out and "set" not in own and have("set_research"):
        v = out.pop("set")
        if v is True and isinstance(out.get("technology"), str):
            v = out.pop("technology")
        if isinstance(v, str) and absent("technology") or isinstance(v, list):
            out["queue" if isinstance(v, list) else "technology"] = v
            return "set_research", out, {"research set": "set_research"}
        out["set"] = v  # not a technology or a queue: refused as an unknown argument
    return tool, out, aliased


def _params_taking(schema: dict, kinds: set) -> frozenset:
    """The parameters whose schema takes one of `kinds` and never a string."""
    out = set()
    for k, p in (schema.get("properties") or {}).items():
        if not isinstance(p, dict):
            continue
        types = {x.get("type") for x in p.get("anyOf") or [] if isinstance(x, dict)}
        types.add(p.get("type"))
        if types & kinds and "string" not in types:
            out.add(k)
    return frozenset(out)


def _structured_params(schema: dict) -> frozenset:
    """The parameters whose schema takes a list or an object and never a string."""
    return _params_taking(schema, {"array", "object"})


def _boolean_params(schema: dict) -> frozenset:
    """The parameters whose schema takes a boolean and never a string."""
    return _params_taking(schema, {"boolean"})


def _target_args(args: dict, example: str) -> dict[str, Any]:
    """An entity named by unit_number, or by x, y and name (mine, pickup). Both given: the
    unit_number names it (it is exact)."""
    by_unit = _given(args, "unit_number")
    by_pos = [] if by_unit else [k for k in ("x", "y", "name") if _given(args, k)]
    if by_unit:
        unit = args["unit_number"]
        if not _is_int(unit) or unit <= 0:
            raise ArgError("bad_args", f"unit_number must be a positive integer, got {unit!r}")
        return {"unit_number": unit}
    if by_pos:
        if not _given(args, "x") or not _given(args, "y"):
            raise ArgError("bad_args", "x and y are required (`where` computes one placement's "
                           "footprint at x, y; to find existing entities, use `scan`)")
        x, y = _number(args, "x"), _number(args, "y")
        name = args.get("name")
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"name is required with x and y: the entity name as scan "
                           f"gives it ({example}), got {name!r}")
        return {"x": x, "y": y, "name": name}
    raise ArgError("bad_args", "give unit_number (from scan), or x, y and name")


def _report_position(result: dict) -> tuple[float, float] | None:
    """Where an out_of_reach action's target stands, as its report names it (take / insert:
    report.target, pickup: report.target): a building farther than any read reaches is still
    walked to (live run 2026-12-16)."""
    rep = result.get("report")
    target = rep.get("target") if isinstance(rep, dict) else None
    p = target.get("position") if isinstance(target, dict) else None
    if isinstance(p, dict) and _is_number(p.get("x")) and _is_number(p.get("y")):
        return p["x"], p["y"]
    return None


def _belt_args(args: dict) -> dict[str, Any]:
    """A belt named by unit_number, or by x and y of a tile on it (belt_line, belt_clear)."""
    if _given(args, "unit_number"):
        if _given(args, "x") or _given(args, "y"):
            raise ArgError("bad_args", "give either unit_number, or x and y, not both")
        return {"unit_number": _unit_number(args)}
    if _given(args, "x") and _given(args, "y"):
        return {"x": _number(args, "x"), "y": _number(args, "y")}
    raise ArgError("bad_args", "give a belt's unit_number, or x and y (a tile on it)")


def _surface_arg(args: dict) -> dict[str, Any]:
    """{surface: ...} for a read of another surface (remote view): a surface name, a platform
    name, or a platform index; {} for the character's own."""
    s = args.get("surface")
    if s is None:
        return {}
    if isinstance(s, bool) or not (isinstance(s, str) and s.strip() or _is_int(s) and s > 0):
        raise ArgError("bad_args", f"surface must be a surface name, a platform name or a "
                       f"platform index (see surfaces), got {s!r}")
    return {"surface": s}


def _unit_number(args: dict) -> int:
    unit = args.get("unit_number")
    if unit is None:
        raise ArgError("bad_args", "unit_number is required (the building's, from scan or place)")
    if not _is_int(unit) or unit <= 0:
        raise ArgError("bad_args", f"unit_number must be a positive integer, got {unit!r}")
    return unit


CIRCUIT_COMPARATORS = ("<", ">", "=", "==", "<=", ">=", "!=", "≠", "≤", "≥")
ARITHMETIC_OPS = ("+", "-", "*", "/", "%", "^", "<<", ">>", "AND", "OR", "XOR")
WIRE_COLORS = ("red", "green")
WIRE_SIDES = ("input", "output")
CIRCUIT_FLAGS = ("read_hand", "set_filters", "set_stack_size", "read_contents", "read_resources",
                 "set_recipe", "read_ingredients", "read_working", "read_stopped_train",
                 "send_to_train", "read_from_train", "read_trains_count", "set_trains_limit",
                 "set_priority", "connect_to_logistic_network")
CIRCUIT_ENUMS = {"hand_mode": ("hold", "pulse"),
                 "read_mode": ("pulse", "hold", "entire_belt_hold"),
                 "resource_mode": ("this_miner", "entire_patch")}
MAX_CIRCUIT_ITEMS = 20


SIGNAL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _signal(v: Any, where: str) -> Any:
    """A signal: a name ("iron-plate", "signal-A") or {name, type}."""
    if isinstance(v, str) and SIGNAL_NAME_RE.match(v):
        return v
    if (isinstance(v, dict) and set(v) <= {"name", "type"} and isinstance(v.get("name"), str)
            and SIGNAL_NAME_RE.match(v["name"]) and v.get("type", "item") in (
                "item", "fluid", "virtual")):
        return dict(v)
    raise ArgError("bad_args", f"{where} must be a signal name like \"iron-plate\" or "
                   f"\"signal-A\", or {{name, type: item | fluid | virtual}}, got {v!r}")


def _circuit_condition(v: Any, where: str) -> dict:
    """{signal, comparator, constant | second_signal}."""
    if not isinstance(v, dict) or not set(v) <= {"signal", "comparator", "constant",
                                                 "second_signal", "join"}:
        raise ArgError("bad_args", f"{where} must be {{signal, comparator, constant | "
                       f"second_signal}}, got {v!r}")
    if v.get("comparator") not in CIRCUIT_COMPARATORS:
        raise ArgError("bad_args", f"{where}: comparator must be one of < > = <= >= !=, got "
                       f"{v.get('comparator')!r}")
    out: dict[str, Any] = {"signal": _signal(v.get("signal"), f"{where} signal"),
                           "comparator": v["comparator"]}
    if _given(v, "second_signal") == _given(v, "constant"):
        raise ArgError("bad_args", f"{where}: give constant or second_signal (one of them)")
    if _given(v, "second_signal"):
        out["second_signal"] = _signal(v["second_signal"], f"{where} second_signal")
    else:
        if not _is_int(v["constant"]) or abs(v["constant"]) > 2147483647:
            raise ArgError("bad_args", f"{where}: constant must be an integer, got "
                           f"{v['constant']!r}")
        out["constant"] = v["constant"]
    if _given(v, "join"):
        if v["join"] not in ("and", "or"):
            raise ArgError("bad_args", f"{where}: join must be and or or")
        out["join"] = v["join"]
    return out


def _point(p: Any, key: str) -> dict[str, float]:
    """A {x, y} object of finite numbers."""
    if not isinstance(p, dict) or set(p) != {"x", "y"}:
        raise ArgError("bad_args", f"{key} must be an object with exactly x and y, got {p!r}")
    for k in ("x", "y"):
        if not _is_number(p[k]):
            raise ArgError("bad_args", f"{key}.{k} must be a finite number (not a string), "
                           f"got {p[k]!r}")
    return {"x": p["x"], "y": p["y"]}


def _position(args: dict, key: str) -> dict[str, float]:
    """A required {x, y} object of finite numbers (place_line's from / to)."""
    p = args.get(key)
    if p is None:
        raise ArgError("bad_args", f"{key} is required: a position {{\"x\": ..., \"y\": ...}}")
    return _point(p, key)


def _line_args(args: dict, allow_polyline: bool = False) -> dict[str, Any]:
    """A straight line or polyline's {item, from/to | points, direction?, end_direction?,
    underground?}."""
    item = args.get("item")
    if not isinstance(item, str) or not PROTOTYPE_NAME_RE.match(item):
        raise ArgError("bad_args", f"item must be an item name like \"transport-belt\" "
                       f"(lowercase, dashes), got {item!r}")
    game_args: dict[str, Any] = {"item": item}
    pts_arg = args.get("points") if allow_polyline else None
    if allow_polyline and _given(args, "points"):
        if _given(args, "from") or _given(args, "to"):
            raise ArgError("bad_args", "give points OR from and to, not both")
        if not isinstance(pts_arg, list) or len(pts_arg) < 2 or len(pts_arg) > 20:
            raise ArgError("bad_args", "points must be a list of 2 to 20 {x, y} waypoints")
        pts = [_point(p, f"points[{i}]") for i, p in enumerate(pts_arg, 1)]
        for i, (a, b) in enumerate(zip(pts, pts[1:]), 1):
            # (the mod snaps to the grid and decides; points a tile or more apart on both axes
            # are diagonal whatever the entity's size)
            if abs(a["x"] - b["x"]) >= 1 and abs(a["y"] - b["y"]) >= 1:
                raise ArgError("bad_args", f"points[{i}] -> points[{i + 1}] must be straight: "
                               "consecutive points must share x or y")
        if len(pts) > 2 and _given(args, "direction"):
            raise ArgError("bad_args", "direction is only for a straight line (from/to or 2 "
                           "points); multi-point paths follow each leg, use end_direction for the "
                           "last tile")
        game_args["points"] = pts
    else:
        start, end = _position(args, "from"), _position(args, "to")
        if abs(start["x"] - end["x"]) >= 1 and abs(start["y"] - end["y"]) >= 1:
            raise ArgError("bad_args", "the line must be straight: from and to must share x or "
                           "y")
        game_args["from"] = start
        game_args["to"] = end
    if _given(args, "direction"):
        direction = args["direction"]
        if direction not in DIRECTIONS:
            raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                           f"got {direction!r}")
        game_args["direction"] = direction
    if allow_polyline and _given(args, "end_direction"):
        end_dir = args["end_direction"]
        if end_dir not in DIRECTIONS:
            raise ArgError("bad_args", f"end_direction must be one of {', '.join(DIRECTIONS)}, "
                           f"got {end_dir!r}")
        game_args["end_direction"] = end_dir
    if _given(args, "underground"):
        if not isinstance(args["underground"], bool):
            raise ArgError("bad_args", f"underground must be true or false, got "
                           f"{args['underground']!r}")
        game_args["underground"] = args["underground"]
    return game_args


def _plan_entity(i: int, e: Any, keys: tuple[str, ...] = PLAN_ENTITY_KEYS) -> dict[str, Any]:
    """build_plan's entities[i] (1-based, as the mod names them); the planning tools also take
    `recipe` (keys=PLANNING_ENTITY_KEYS)."""
    where = f"entities[{i}]"
    if not isinstance(e, dict):
        raise ArgError("bad_args", f"{where} must be an object {{name, x, y, direction?}}, "
                       f"got {e!r}")
    extra = sorted(set(e) - set(keys))
    if extra:
        raise ArgError("bad_args", f"{where}: unknown key(s) {', '.join(extra)}; an entity "
                       f"takes {', '.join(keys)}")
    name = e.get("name")
    if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
        raise ArgError("bad_args", f"{where}: name must be an entity name like "
                       f"\"burner-mining-drill\" (lowercase, dashes), got {name!r}")
    out: dict[str, Any] = {"name": name}
    for k in ("x", "y"):
        if not _is_number(e.get(k)):
            raise ArgError("bad_args", f"{where}: {k} must be a finite number, got {e.get(k)!r}")
        out[k] = e[k]
    if _given(e, "direction"):
        if e["direction"] not in DIRECTIONS16:
            raise ArgError("bad_args", f"{where}: direction must be one of "
                           f"{', '.join(DIRECTIONS)} (rails, rail signals and rolling stock: any "
                           f"of the 16), got {e['direction']!r}")
        out["direction"] = e["direction"]
    if _given(e, "item"):
        if not isinstance(e["item"], str) or not PROTOTYPE_NAME_RE.match(e["item"]):
            raise ArgError("bad_args", f"{where}: item must be an item name, got {e['item']!r}")
        out["item"] = e["item"]
    if _given(e, "type"):
        if e["type"] not in UG_TYPES:
            raise ArgError("bad_args", f"{where}: type must be input or output (an underground "
                           f"belt's end), got {e['type']!r}")
        out["type"] = e["type"]
    if "recipe" in keys and _given(e, "recipe"):
        if not isinstance(e["recipe"], str) or not PROTOTYPE_NAME_RE.match(e["recipe"]):
            raise ArgError("bad_args", f"{where}: recipe must be a recipe name, got "
                           f"{e['recipe']!r}")
        out["recipe"] = e["recipe"]
    if "module_items" in keys and _given(e, "module_items"):
        out["module_items"] = _module_items(e["module_items"], where)
    return out


def _module_items(v: Any, where: str) -> dict[str, int]:
    """A plan entry's module_items: {module item: count}, counts 1..MAX_MODULE_SLOTS in all."""
    if not isinstance(v, dict) or not v:
        raise ArgError("bad_args", f"{where}: module_items must be an object {{module: count}}, "
                       f"e.g. {{\"productivity-module\": 4}}, got {v!r}")
    for k, n in v.items():
        if not isinstance(k, str) or not PROTOTYPE_NAME_RE.match(k):
            raise ArgError("bad_args", f"{where}: module_items: {k!r} is not an item name")
        if not _is_int(n) or n < 1:
            raise ArgError("bad_args", f"{where}: module_items[{k}] must be a positive "
                           f"integer, got {n!r}")
    if sum(v.values()) > MAX_MODULE_SLOTS:
        raise ArgError("bad_args", f"{where}: module_items: {sum(v.values())} modules; a "
                       f"machine has at most {MAX_MODULE_SLOTS} module slots")
    return dict(v)


def _item(args: dict, key: str, *, required: bool) -> str | None:
    if not _given(args, key):
        if required:
            raise ArgError("bad_args", f"{key} is required (an item name, e.g. coal)")
        return None
    v = args[key]
    if not isinstance(v, str) or not PROTOTYPE_NAME_RE.match(v):
        raise ArgError("bad_args", f"{key} must be an item name like \"iron-ore\" "
                       f"(lowercase, dashes), got {v!r}")
    return v


def _transfer_count(args: dict, *, required: bool) -> int | None:
    if not _given(args, "count"):
        if required:
            raise ArgError("bad_args", "count is required (a positive integer)")
        return None
    count = args["count"]
    if not _is_int(count) or not 1 <= count <= MAX_TRANSFER_COUNT:
        raise ArgError("bad_args", f"count must be an integer from 1 to {MAX_TRANSFER_COUNT}, "
                       f"got {count!r}")
    return count


def _targets(v: Any) -> dict[str, int]:
    """network {targets}: {item: minimum in logistic storage}; {} clears the list."""
    if not isinstance(v, dict) or len(v) > MAX_TARGETS:
        raise ArgError("bad_args", f"targets must be {{item: minimum}} with at most {MAX_TARGETS} "
                       "items ({} clears them), e.g. {\"repair-pack\": 200}")
    out = {}
    for item, n in v.items():
        _item_name(item, "a target's item")
        if not _is_int(n) or not 0 <= n <= MAX_REQUEST_COUNT:
            raise ArgError("bad_args", f"the minimum of {item} must be an integer from 0 to "
                           f"{MAX_REQUEST_COUNT}, got {n!r}")
        out[item] = n
    return out


def _item_name(v: Any, where: str) -> str:
    if not isinstance(v, str) or not PROTOTYPE_NAME_RE.match(v):
        raise ArgError("bad_args", f"{where} must be an item name like \"coal\" (lowercase, "
                       f"dashes), got {v!r}")
    return v


def _item_map(v: Any, key: str) -> dict:
    if not isinstance(v, dict) or not v:
        raise ArgError("bad_args", f"{key} must be an object {{item: ...}} with 1 to "
                       f"{MAX_SERVICE_ITEMS} items")
    if len(v) > MAX_SERVICE_ITEMS:
        raise ArgError("bad_args", f"{key}: at most {MAX_SERVICE_ITEMS} items, got {len(v)}")
    for item in v:
        _item_name(item, f"{key} key")
    return v


def _service_targets(t: Any) -> Any:
    """A list of unit_numbers, or {area: {x1, y1, x2, y2}, names?, types?}."""
    if isinstance(t, list):
        if not 1 <= len(t) <= MAX_SERVICE_TARGETS:
            raise ArgError("bad_args", f"targets: 1 to {MAX_SERVICE_TARGETS} unit_numbers per "
                           f"call, got {len(t)}")
        for i, u in enumerate(t, 1):
            if not _is_int(u) or u <= 0:
                raise ArgError("bad_args", f"targets[{i}] must be a positive integer (a "
                               f"unit_number), got {u!r}")
        if len(set(t)) != len(t):
            raise ArgError("bad_args", "targets lists a building twice")
        return list(t)
    if not isinstance(t, dict):
        raise ArgError("bad_args", "targets is required: a list of your buildings' unit_numbers, "
                       "or {\"area\": {x1, y1, x2, y2}, \"names\"?: [...], \"types\"?: [...]}")
    unknown = sorted(set(t) - {"area", "names", "types"})
    if unknown:
        raise ArgError("bad_args", f"targets: unknown field(s) {', '.join(unknown)} (area, "
                       f"names, types)")
    area = t.get("area")
    if not isinstance(area, dict) or set(area) != {"x1", "y1", "x2", "y2"}:
        raise ArgError("bad_args", "targets.area must be {x1, y1, x2, y2}")
    a = {k: _number(area, k) for k in ("x1", "y1", "x2", "y2")}
    if a["x2"] <= a["x1"] or a["y2"] <= a["y1"]:
        raise ArgError("bad_args", "targets.area: x2 must be greater than x1 and y2 greater than "
                       "y1 (x1, y1 is the top-left corner)")
    if a["x2"] - a["x1"] > MAX_SERVICE_SIDE or a["y2"] - a["y1"] > MAX_SERVICE_SIDE:
        raise ArgError("bad_args", f"targets.area is at most {MAX_SERVICE_SIDE} tiles per side")
    out: dict[str, Any] = {"area": a}
    for key, rx in (("names", PROTOTYPE_NAME_RE), ("types", ENTITY_TYPE_RE)):
        if t.get(key) is not None:
            v = t[key]
            if not isinstance(v, list) or not 1 <= len(v) <= MAX_SCAN_TYPES or \
                    any(not isinstance(n, str) or not rx.match(n) for n in v):
                raise ArgError("bad_args", f"targets.{key} must be a list of 1 to "
                               f"{MAX_SCAN_TYPES} entity {key[:-1]}s (lowercase, dashes), "
                               f"got {v!r}")
            out[key] = list(dict.fromkeys(v))
    return out


def _service_args(args: dict) -> dict[str, Any]:
    game_args: dict[str, Any] = {"targets": _service_targets(args.get("targets"))}
    if _given(args, "insert"):
        ins = _item_map(args["insert"], "insert")
        for item, spec in ins.items():
            if spec == "fill":
                continue
            if isinstance(spec, dict):
                if set(spec) != {"upto"} or not _is_int(spec["upto"]) or \
                        not 1 <= spec["upto"] <= MAX_TRANSFER_COUNT:
                    raise ArgError("bad_args", f"insert.{item}: {{\"upto\": n}} needs n an "
                                   f"integer from 1 to {MAX_TRANSFER_COUNT}, got {spec!r}")
                continue
            if not _is_int(spec) or not 1 <= spec <= MAX_TRANSFER_COUNT:
                raise ArgError("bad_args", f"insert.{item} must be a count (1 to "
                               f"{MAX_TRANSFER_COUNT}), \"fill\" or {{\"upto\": n}}, got "
                               f"{spec!r}")
        game_args["insert"] = ins
    if _given(args, "take"):
        take = args["take"]
        if not isinstance(take, dict) or "items" not in take or \
                set(take) - {"items", "inventory"}:
            raise ArgError("bad_args", "take must be {\"items\": [item, ...] or \"all\", "
                           "\"inventory\"?}")
        items = take["items"]
        if items != "all":
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_SERVICE_ITEMS:
                raise ArgError("bad_args", f"take.items must be \"all\" or a list of 1 to "
                               f"{MAX_SERVICE_ITEMS} item names, got {items!r}")
            for i, item in enumerate(items, 1):
                _item_name(item, f"take.items[{i}]")
            if len(set(items)) != len(items):
                raise ArgError("bad_args", "take.items lists an item twice")
        out: dict[str, Any] = {"items": items}
        if take.get("inventory") is not None:
            if take["inventory"] not in TAKE_INVENTORIES:
                raise ArgError("bad_args", f"take.inventory must be one of "
                               f"{', '.join(TAKE_INVENTORIES)}, got {take['inventory']!r}")
            out["inventory"] = take["inventory"]
        game_args["take"] = out
    if "insert" not in game_args and "take" not in game_args:
        raise ArgError("bad_args", "give insert and / or take: what to move")
    if _given(args, "keep"):
        keep = _item_map(args["keep"], "keep")
        for item, n in keep.items():
            if not _is_int(n) or not 0 <= n <= MAX_TRANSFER_COUNT:
                raise ArgError("bad_args", f"keep.{item} must be an integer from 0 to "
                               f"{MAX_TRANSFER_COUNT}, got {n!r}")
        game_args["keep"] = keep
    for key, allowed in (("on_short", ("skip", "stop")), ("order", ("route", "given"))):
        if _given(args, key):
            if args[key] not in allowed:
                raise ArgError("bad_args", f"{key} must be {' or '.join(allowed)}, got "
                               f"{args[key]!r}")
            game_args[key] = args[key]
    return game_args


# ------------------------------------------------------------------ the server

def _wait_condition(u: Any) -> dict[str, Any]:
    """wait's `until`: exactly one condition, its fields checked."""
    if not isinstance(u, dict) or len(u) != 1 or next(iter(u)) not in WAIT_CONDITIONS:
        raise ArgError("bad_args", f"until must be an object with exactly one of "
                       f"{', '.join(WAIT_CONDITIONS)}, got {u!r}")
    (key, v), = u.items()

    def fields(expected: tuple[str, ...]) -> dict:
        if not isinstance(v, dict) or set(v) != set(expected):
            raise ArgError("bad_args", f"until.{key} must be an object with exactly "
                           f"{', '.join(expected)}, got {v!r}")
        return v

    def count(c: Any) -> int:
        if not _is_int(c) or c < 1:
            raise ArgError("bad_args", f"until.{key}.count must be a positive integer, got {c!r}")
        return c

    def name(n: Any, what: str) -> str:
        if not isinstance(n, str) or not PROTOTYPE_NAME_RE.match(n):
            raise ArgError("bad_args", f"until.{key}.{what} must be a name like "
                           f"\"iron-plate\", got {n!r}")
        return n

    if key in ("respawned", "queue_empty"):
        if v is True:
            return {key: True}
        raise ArgError("bad_args", f"until.{key} must be true, got {v!r}")
    if key == "crafted":
        if not isinstance(v, dict) or ("recipe" in v) == ("item" in v) or \
                not set(v) <= {"recipe", "item", "count"}:
            raise ArgError("bad_args", "until.crafted must be {\"recipe\": name} or "
                           "{\"item\": name}, with an optional \"count\", got " + repr(v))
        what = "recipe" if "recipe" in v else "item"
        out: dict[str, Any] = {what: name(v[what], what)}
        if "count" in v:
            out["count"] = count(v["count"])
        return {key: out}
    if key == "research_done":
        if v is True:
            return {key: True}
        if isinstance(v, str) and PROTOTYPE_NAME_RE.match(v):
            return {key: v}
        raise ArgError("bad_args", f"until.research_done must be true (the current research) "
                       f"or a technology name, got {v!r}")
    if key == "item_count":
        f = fields(("name", "count"))
        return {key: {"name": name(f["name"], "name"), "count": count(f["count"])}}
    if key == "entity_output":
        f = fields(("unit_number", "item", "count"))
        out = {"item": name(f["item"], "item"), "count": count(f["count"])}
    else:
        f = fields(("unit_number", "status"))
        if not isinstance(f["status"], str) or not ENTITY_STATUS_RE.match(f["status"]):
            raise ArgError("bad_args", f"until.entity_status.status must be a status name like "
                           f"\"working\" or \"no_fuel\", got {f['status']!r}")
        out = {"status": f["status"]}
    unit = f["unit_number"]
    if not _is_int(unit) or unit <= 0:
        raise ArgError("bad_args", f"until.{key}.unit_number must be a positive integer, "
                       f"got {unit!r}")
    return {key: {"unit_number": unit, **out}}


class FactorioServer(MCPServer):
    def __init__(self, game: GameClient, run: Run, settings: Settings, *, guard=None,
                 gate: Callable[[], Awaitable[str | None]] | None = None,
                 context_notice: Callable[[], str | None] | None = None,
                 role: str = "planner", delegation: delegate.Delegation | None = None,
                 area: str | None = None, module: modules_mod.Module | None = None,
                 drop_watch: drops.DropWatch | None = None,
                 news_digest: news.Digest | None = None):
        self.game = game
        # "planner", "executor" (delegate.py: a restricted tool list) or "specialist" (areas.py:
        # the executor's tools, its area's extra tools and area_notes; `area` names the area)
        self.role = role
        self.area = area
        # a supply module's session (modules.py): its notes are the module's, and area reads
        # with no area default to its box (_module_defaults)
        self.module = module if role == "specialist" else None
        # planner: the Delegation behind `delegate` (None: no split, no such tool); executor:
        # the same object, whose hooks count the executor's calls
        self.delegation = delegation
        self.context_notice = context_notice  # the daemon's handoff notice (None: none due)
        self.run_record = run  # not self.run: MCPServer.run() is the transport runner
        self.app_settings = settings
        self.guard = guard  # longrun.RunGuard: caps, checkpoints (None: no long-run bookkeeping)
        self.gate = gate  # the session's isolation verdict (None: not checked)
        # the panel's "Thinking" count: since the last action ended (or the session started);
        # None while an action runs. _thinking_sent: the last step sent.
        self._clock = time.monotonic
        self.thinking_since: float | None = self._clock()
        self._thinking_sent: int | None = None
        self._handlers: dict[str, Callable[[dict], Awaitable[dict]]] = {
            "observe_self": self._observe_self, "scan": self._scan,
            "walk_to": self._walk_to, "ride": self._ride, "pave": self._pave,
            "mine": self._mine,
            "mine_area": self._mine_area,
            "pickup_many": self._pickup_many, "upgrade": self._upgrade, "craft": self._craft,
            "craft_cancel": self._craft_cancel,
            "place": self._place, "place_line": self._place_line,
            "build_plan": self._build_plan, "pickup": self._pickup,
            "belt_clear": self._belt_clear,
            "insert": self._insert, "take": self._take, "service": self._service,
            "equip": self._equip, "unequip": self._unequip,
            "set_filters": self._set_filters, "set_splitter": self._set_splitter,
            "set_requests": self._set_requests, "insert_modules": self._insert_modules,
            "remove_modules": self._remove_modules, "wire": self._wire,
            "set_circuit": self._set_circuit, "set_combinator": self._set_combinator,
            "circuit": self._circuit,
            "set_train_stop": self._set_train_stop, "set_schedule": self._set_schedule,
            "trains": self._trains, "enemies": self._enemies,
            "shoot": self._shoot, "attack_base": self._attack_base, "repair": self._repair, "use_item": self._use_item,
            "grid_insert": self._grid_insert, "grid_remove": self._grid_remove,
            "trains": self._trains, "rocket_silos": self._rocket_silos,
            "platforms": self._platforms, "landing_pad": self._landing_pad,
            "rocket_silo": self._rocket_silo, "platform_create": self._platform_create,
            "platform_schedule": self._platform_schedule,
            "platform_requests": self._platform_requests,
            "landing_pad_requests": self._landing_pad_requests,
            "platform_build": self._platform_build, "space_travel": self._space_travel,
            "configure": self._configure, "set_research": self._set_research,
            "research": self._research, "wait": self._wait,
            "entity": self._entity, "data": self._data, "production": self._production, "spm": self._spm,
            "stock": self._stock, "trace": self._trace,
            "area_status": self._area_status, "power": self._power,
            "pollution": self._pollution, "finished": self._finished, "map": self._map,
            "supply": self._supply, "bottlenecks": self._bottlenecks,
            "efficiency": self._efficiency,
            "can_place": self._can_place, "network": self._network,
            "place_ghost": self._place_ghost, "deconstruct_mark": self._deconstruct_mark,
            "cancel_mark": self._cancel_mark, "cancel_ghosts": self._cancel_ghosts,
            "surfaces": self._surfaces,
            "continue_command": self._continue_command, "cancel": self._cancel, "do": self._do,
            "belt_line": self._belt_line,
            "notes_read": self._notes_read, "notes_write": self._notes_write,
            "goal": self._goal, "decide": self._decide, "lesson": self._lesson,
            "wiki_search": self._wiki_search, "wiki": self._wiki,
            "calc_rates": self._calc_rates, "calc_research": self._calc_research,
            "where": self._where, "plan_transform": self._plan_transform,
            "plan_tile": self._plan_tile, "plan_footprint": self._plan_footprint,
            "plan_check": self._plan_check, "plan_rates": self._plan_rates,
            "route": self._route, "rail_line": self._rail_line, "plan_save": self._plan_save, "plan_show": self._plan_show,
            "plan_list": self._plan_list, "plan_delete": self._plan_delete,
            "plan_bill": self._plan_bill, "rebuild_list": self._rebuild_list,
            "rebuild_plan": self._rebuild_plan,
        }
        self._handlers.update(self._script_handlers())
        self._handlers["tool_help"] = self._tool_help
        # the planner's alert watch (areas.py): None when no specialist is woken by alerts
        self.watch: areas.AreaWatch | None = None
        if role == "planner":
            self._handlers["focus"] = self._focus
        if role == "planner" and delegation is not None:
            delegation.focus_of = self._focus_now
            if delegation.executor:
                self._handlers["delegate"] = self._delegate
                if settings.planner_lean:
                    for k in delegate.HANDS_TOOLS:
                        self._handlers.pop(k, None)
            if settings.specialists:
                self._handlers["specialist"] = self._specialist
                if "supply" in settings.specialists:
                    self._handlers["modules"] = self._modules
                if settings.specialist_auto:
                    self.watch = areas.AreaWatch(
                        tuple(settings.specialists), cooldown_s=settings.specialist_cooldown_s,
                        modules=self._module_list if "supply" in settings.specialists else None)
                    self.watch.focus = self._focus_now
                    self.watch.on_hold = self._hold
                    delegation.watch = self.watch
                    watch = self.watch
                    delegation.on_end = (lambda slot, status, report:
                                         watch.ended(slot, status, report) if slot else None)
            if settings.specialists:
                delegation.verify = self._verify
            if settings.planner_look:
                self._handlers["look"] = self._look
            delegation.on_lesson = self._report_lesson
        if role == "specialist":
            self._handlers["area_notes"] = self._area_notes
        if role in ("executor", "specialist", "look"):
            keep = set(delegate.LOOK_TOOLS) if role == "look" else set(delegate.EXECUTOR_TOOLS) | (
                set(areas.EXTRA_TOOLS.get(area or "", ())) | {"area_notes"}
                if role == "specialist" else set())
            if role == "specialist":
                keep -= (set(areas.NO_HANDS.get(area or "", ()))
                         | set(areas.AREA_EXCLUDE.get(area or "", ())))
            for k in [k for k in self._handlers if k not in keep]:
                del self._handlers[k]
        self._attack_notice_sent = False  # the last result carried under_attack's notice
        self._events_seen: dict = {}  # compact.events: the last grouped event's groups per kind
        self._snapshots = shaping.SnapshotStore()
        self._repeats = mistakes.Repeats()
        self._attacks = attacks.AttackLog()
        # the production_drop check: the run's (shared with the sub-sessions, daemon.py), or
        # this session's own; what this session was shown is its own
        self._drops = drop_watch if drop_watch is not None else drops.DropWatch()
        self._drops_shown: dict = {}
        # the run's news digest (news.py, shared with the sub-sessions, which only feed it); the
        # planner's own when none is given; what this session was shown is its own
        self._news = news_digest if news_digest is not None else (
            news.Digest() if role == "planner" else None)
        self._news_shown: dict = {}
        self._rebuild = rebuild.RebuildLog()
        self._chunk: dict | None = None  # build_plan by name: the chunk in flight
        self._batch: dict | None = None  # a `do` that yielded: where it stands (see _do)
        self._batch_deadline: float | None = None  # monotonic time a running `do`'s cap ends
        self._batch_n = 0
        self._gamedata: GameData | None = None
        tools = []
        for fn in _declarations(self) + _script_declarations(self) + [_tool_help_declaration(self)]:
            if fn.__name__ not in self._handlers and (
                    role != "planner" or fn.__name__ in ("delegate", "specialist", "area_notes",
                                                         "look", "modules", "focus")
                    or fn.__name__ in delegate.HANDS_TOOLS):
                continue  # not this session's tool (no split: no delegate)
            if fn.__name__ in WIKI_TOOLS and not settings.wiki_lookups:
                self._handlers.pop(fn.__name__, None)  # AUTOPILOT_WIKI_LOOKUPS=0: tools off
                continue
            tool = Tool.from_function(fn, description=inspect.cleandoc(fn.__doc__ or ""),
                                      structured_output=False)
            tool.parameters = slim_schema(tool.parameters)
            if self.module is not None and fn.__name__ in MODULE_AREA_TOOLS:
                req = [k for k in tool.parameters.get("required") or [] if k not in AREA_KEYS]
                tool.parameters["required"] = req  # a module session's area is its box
                if not req:
                    del tool.parameters["required"]
            tools.append(tool)
        for t in tools:  # compact results (compact.py): detail on every tool, limit on scan
            if t.name in compact.COMPACT_TOOLS:
                props = t.parameters.setdefault("properties", {})
                props["detail"] = {"type": "boolean", "description": compact.DETAIL_HELP[t.name]}
                if t.name == "scan":
                    props["limit"] = {"type": "integer", "description": compact.LIMIT_HELP}
        # two tiers (tiers.py): the full text stays here for tool_help and for usage in errors
        self._allowed = {t.name: set(t.parameters.get("properties", {})) for t in tools}
        self._full = {t.name: (t.description, t.parameters) for t in tools}
        self._structured = {t.name: _structured_params(t.parameters) for t in tools}
        self._booleans = {t.name: _boolean_params(t.parameters) for t in tools}
        for t in tools:
            t.description, t.parameters = tiers.listed(t.name, *self._full[t.name])
        super().__init__(name=SERVER_NAME, instructions=INSTRUCTIONS, tools=tools)

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        """Route our tools to `dispatch` with the raw arguments (bypassing pydantic coercion)."""
        if name not in self._handlers:
            return await super().call_tool(name, arguments, context)
        result = await self.dispatch(name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=dumps(result))],
                              is_error=result.get("status") == "error")

    def _usage(self, name: str) -> dict:
        description, schema = self._full[name]
        return {"description": description, "schema": schema}

    async def _tool_help(self, args: dict) -> dict:
        name = args.get("name")
        if isinstance(name, str):  # a client's full name, e.g. mcp__factorio__stock
            name = name.rsplit("__", 1)[-1]
        if not isinstance(name, str) or name not in self._full:
            raise ArgError("bad_args", f"name must be one of the tools: "
                           f"{', '.join(sorted(self._full))}")
        return tiers.full_help(name, *self._full[name])

    async def dispatch(self, name: str, arguments: Any) -> dict:
        """Validate, run, and record one tool call; returns the result dict."""
        t0 = time.monotonic()
        call_perf, perf_token = perf.begin()  # the call's own RCON exchanges (perf.py)
        tick_before, updates = self.game.last_tick, self.game.tick_updates
        aliased: dict = {}
        if isinstance(arguments, dict):
            name, args, aliased = _aliases(name, arguments, self._allowed,
                                           lambda t: t in self._handlers)
            args = _lenient(args, self._allowed.get(name), self._structured.get(name),
                            self._booleans.get(name))
        else:
            args = {}
        why_default = False
        if name in ACTION_TOOLS and _why_missing(args.get("why")):
            # live run 2026-12-16: 165 calls refused for a missing why; the timeline marks it
            args, why_default = {**args, "why": name}, True
        why = args.get("why") if name in ACTION_TOOLS else None
        self._why_default = why_default  # a batch's steps take theirs from their tool (_do)
        call_args: dict | None = None  # as given: the off-focus count (delegate.py) reads these
        try:
            if self.gate is not None:
                refused = await self.gate()
                if refused:
                    raise ArgError("isolation_refused",
                                   f"this Claude Code session is not isolated: {refused}")
            if self.guard is not None and self.guard.check():
                raise _CapReached()
            if self.role != "planner" and self.delegation is not None:
                over = self.delegation.budget_message(name)
                if over:
                    raise ArgError("delegation_budget", over)
            if self.role == "planner" and self.delegation is not None \
                    and self.delegation.busy and name in ACTION_TOOLS \
                    and name not in ("continue_command", "cancel"):
                raise ArgError("delegation_running", f"the {self.delegation.who} is working "
                               "with your character: continue_command waits for its report, "
                               "cancel stops it")
            if not isinstance(arguments, dict):
                raise ArgError("bad_args", "arguments must be an object")
            _check_unknown(name, args, self._allowed[name], aliased)
            if name in ACTION_TOOLS:
                _check_why(args)
                self.game.display_why = None if why_default else why.strip()
                self.thinking_since, self._thinking_sent = None, None
            defaulted = None
            call_args = args
            if self.module is not None:
                args, defaulted = self._module_defaults(name, args)
            if defaulted is None and name in ("map", "scan"):
                args, defaulted = await self._focus_defaults(name, args)
            detail, limit = _compact_options(name, args)
            if detail is not None or limit is not None:
                args = {k: v for k, v in args.items() if k not in ("detail", "limit")}
            since_given = "since" in args
            if since_given:
                args = {k: v for k, v in args.items() if k != "since"}
            try:
                result = await self._call_reaching(name, args)
                if name in shaping.SNAPSHOT_TOOLS:
                    result = self._snapshots.apply(
                        name, {**args, **({"since": arguments["since"]} if since_given else {})},
                        result)
                result = compact.apply(name, result, bool(detail), limit)
                if defaulted:
                    result["read"] = defaulted
                if name == "stock" and result.get("status") == "ok":
                    result = compact.stock(result)
            finally:
                if name in ACTION_TOOLS:
                    self.game.display_why = None
                    self.thinking_since = self._clock()
            if name in ACTION_TOOLS and result.get("reason") == "died":
                result = await self._with_death(result)
        except _CapReached:
            result = self.guard.cap_result()
        except ArgError as e:
            result = error_result(e.reason, e.detail)
            if e.reason == "bad_args" and name in self._full:
                if tiers.tier_of(name) == "other":
                    result["usage"] = self._usage(name)
                example = tiers.example(name, self._full[name][1])
                if example:  # a correct call's arguments (tiers.EXAMPLES, else from the schema)
                    result["example"] = example
        except GameError as e:
            result = error_result(e.code, e.detail)
        except RconUnavailable as e:
            result = error_result("game_unreachable", str(e))
        except Exception as e:  # a bug here must not kill the run; Claude gets a report
            log.exception("tool %s failed", name)
            result = error_result("internal_error", f"{type(e).__name__}: {e}")
        events = self.game.take_events()
        if events is not None:
            if self.role != "planner" and self.delegation is not None:
                self.delegation.on_events(events)  # the planner gets a summary, once
                if self.role == "executor" and self.delegation.watch is not None:
                    self.delegation.watch.add(events)  # alerts the executor met wake a specialist
            elif self.watch is not None:
                self.watch.add(events)
            self._attacks.add(events.get("events") or [])
            self._rebuild.add(events.get("events") or [])
            if self._news is not None:
                self._news.count(events.get("events") or [])  # the sweep's defence tally
        shown = self._news_events(events)
        if shown is not None:
            # a copy: the watches above keep the events as the game sent them
            result["game_events"] = compact.events(copy.deepcopy(shown), self._events_seen)
        if self.role == "planner" and self.watch is not None:
            quiet = self.watch.take_for_planner()  # the executor's alerts too (one watch)
            if quiet:
                result["area_alerts"] = _capped_list(quiet)
        drop = await self._production_drop()
        if drop is not None:
            result = {"production_drop": drop, **result}
        self._elide_unchanged(name, result)
        under = self._attacks.summary(self.game.last_tick)
        if under is not None:  # the player's rule: attack notices first, over everything else
            if self._attack_notice_sent:  # the notice's text only once per streak of results
                under = {k: v for k, v in under.items() if k != "notice"}
            self._attack_notice_sent = True
            result = {"under_attack": under, **result}
        else:
            self._attack_notice_sent = False
        notice = self.context_notice() if self.context_notice is not None else None
        if notice:
            result["context_handoff" if self.role == "planner" else "context_full"] = notice
        if name == "goal" and result.get("status") == "ok":
            self._actions_without_goal, self._goal_set_here = 0, True
        elif name in ACTION_TOOLS:
            # actions since this session last set its goal (a goal from an earlier session counts
            # as not set: it describes what that session was doing)
            self._actions_without_goal = getattr(self, "_actions_without_goal", 0) + 1
            n = self._actions_without_goal
            current = self.run_record.goal_read()
            if not current and n % GOAL_NUDGE_EVERY == 0:
                result["goal_unset"] = ("the player's goal line is empty: set your current "
                                        "short-term goal with `goal`")
            elif current and (n % GOAL_STALE_EVERY == 0 or (
                    n == GOAL_NUDGE_EVERY and not getattr(self, "_goal_set_here", False))):
                result["goal_stale"] = (f"the player's goal line still says: {current!r} "
                                        f"({n} actions ago or from an earlier session): set your "
                                        "current short-term goal with `goal`")
        if self.watch is not None and name not in ("delegate", "specialist", "continue_command",
                                                   "cancel") \
                and not self.delegation.busy and not (self.guard is not None and self.guard.check()):
            await self._defence_review_if_due()
            woke = await self._wake_specialist(time.monotonic() - t0)
            if woke is not None:
                result["specialist"] = woke
            need = self.watch.take_needs()
            if need is not None:
                result["needs_production"] = _capped_list(need) if isinstance(need, list) \
                    else need
                self._elide_unchanged(name, result, ("needs_production",))
        if self.role == "planner" and name != "focus" and self.run_record is not None:
            swept = await self._sweep_if_due()
            if swept is not None:
                result["sweep"] = swept
        if self.role == "planner" and name == "observe_self" and result.get("status") == "ok":
            robots = await self._robots_note(result)
            if robots:
                result["robots"] = robots
        if aliased:
            result["aliased"] = aliased
        repeated = self._repeats.note(name, result)
        if repeated:
            result["repeated"] = repeated
        if result.get("status") in ("error", "blocked") and self.run_record is not None:
            with contextlib.suppress(Exception):  # this game's lessons for the failed tool
                if not hasattr(self, "_lessons_shown"):
                    self._lessons_shown = set()
                found = lessons.for_tool(self.run_record.adjustments_path, name,
                                         self._lessons_shown)
                if found:
                    result["lessons"] = found
        if self.role == "planner":
            self._retro_calls = getattr(self, "_retro_calls", 0) + 1
            if self._retro_calls % mistakes.RETRO_EVERY == 0:
                with contextlib.suppress(Exception):
                    retro = mistakes.retrospective(self.run_record.timeline.path,
                                                   mistakes.RETRO_EVERY - 1)
                    if retro:
                        groups = lessons.similar_groups(self.run_record.adjustments_path)
                        if groups:
                            retro["merge_lessons"] = {
                                "groups": groups,
                                "ask": "Join each group into one short lesson that keeps every "
                                       "fact: lesson(text, evidence, replaces=[its ids])."}
                        item = await self._blocks_retro()
                        if item:
                            retro["blocks"] = item
                        result["retrospective"] = retro
        tick_after = self.game.last_tick if self.game.tick_updates > updates else None
        perf.end(perf_token)
        size = len(dumps(result))
        limit = PLAN_RESULT_LIMIT if name in PLAN_RESULT_TOOLS else RESULT_LIMIT
        if size > limit:
            result = _trim(result, limit)
        self.run_record.timeline.record(
            "tool_call", tool=name, args=arguments, why=why, result=result,
            tick_before=tick_before, tick_after=tick_after,
            duration_s=round(time.monotonic() - t0, 3), result_bytes=size,
            perf=call_perf.summary(tick_after - tick_before
                                   if tick_after is not None and tick_before is not None
                                   else None),
            **({"why_default": True} if why_default else {}))
        if self.role != "planner" and self.delegation is not None:
            self.delegation.after_call(name, result, call_args)
            low = self.delegation.budget_low()
            if low:
                result["budget_low"] = low
        if self.guard is not None:
            await self._after_call(tick_after if tick_after is not None else self.game.last_tick,
                                   result)
        return result

    def _news_events(self, events: dict | None) -> dict | None:
        """The game events this session's result shows: the news no sub-session acts on
        (areas.NEWS_ONLY) left out of a sub-session's; underused / outdated machines and charted
        resources go to the run's digest (news.py), which the planner's results carry at most
        once per kind per news.DIGEST_TICKS, merged across surfaces; resources_low a sub-session
        sees reaches the planner's next result (news.URGENT_EVENTS). None: nothing to show."""
        raw = list((events or {}).get("events") or [])
        kinds = news.DIGEST_EVENTS if self.role == "planner" else areas.NEWS_ONLY
        held, rest = news.split(raw, kinds)
        tick = self.game.last_tick
        if self._news is not None and held:
            self._news.add([e for e in held if e.get("event") in
                            news.DIGEST_EVENTS + news.URGENT_EVENTS], tick)
        if self.role == "planner" and self._news is not None:
            rest += self._news.take(tick, self._news_shown)
        f = self._focus_now() if self.role == "planner" else None
        if f is not None:  # resources_low far from the focus and not urgent: the sweep's
            kept = []
            for e in rest:
                out = None
                if isinstance(e, dict) and e.get("event") in news.URGENT_EVENTS:
                    e, out = focus_mod.split_event(f, e)
                if out is not None:
                    self._hold(out)
                if e is not None:
                    kept.append(e)
            rest = kept
        if not rest and not (events or {}).get("dropped"):
            return None
        return {**(events or {}), "events": rest}

    async def _robots_note(self, me: dict) -> str | None:
        """Once per session, on the planner's observe_self (once ROBOTS_CHECK_EVERY calls have
        passed since the start or the last check): when construction robots are researched and the character wears no roboport
        (no personal_network), the one sentence ROBOTS_NOTE / ROBOTS_NOTE_PERSONAL."""
        if me.get("personal_network"):
            self._robots_noted = True  # a roboport is worn: no note in this session
        if getattr(self, "_robots_noted", False):
            return None
        n = getattr(self, "_retro_calls", 0)
        if n - getattr(self, "_robots_checked", 0) < ROBOTS_CHECK_EVERY:
            return None  # (the first check after ROBOTS_CHECK_EVERY calls, not at the start)
        self._robots_checked = n
        try:
            done = set()
            for t in ROBOT_TECHS:  # the personal roboport only after construction robots
                if ((await self.game.research(t)).get("technology") or {}).get("researched"):
                    done.add(t)
                else:
                    break
        except (GameError, RconUnavailable, AttributeError) as e:
            log.debug("robots check failed: %s", e)
            return None
        if "construction-robotics" not in done:
            return None
        self._robots_noted = True
        return ROBOTS_NOTE_PERSONAL if "personal-roboport-equipment" in done else ROBOTS_NOTE

    def thinking_report(self) -> int | None:
        """The seconds Claude has been thinking (since the last action ended, or the session
        started), in whole THINKING_STEP_S steps, when a step was reached that was not sent yet;
        else None. The daemon sends it with its poll (ap_poll thinking_s), so the mod hears at
        most one figure per step."""
        if self.thinking_since is None:
            return None
        elapsed = int(self._clock() - self.thinking_since)
        step = elapsed - elapsed % THINKING_STEP_S
        if step < THINKING_STEP_S or step == self._thinking_sent:
            return None
        self._thinking_sent = step
        return step

    async def _after_call(self, tick: int | None, result: dict) -> None:
        """Count the call; save a checkpoint (not past a cap: the daemon saves then), snapshot
        the notes, summarise when due."""
        capped = result.get("status") == "cap_reached"
        for what, reason in self.guard.after_call(tick, result):
            try:
                if what == "checkpoint" and not capped:
                    await self.guard.checkpoint(self.game, reason)
                elif what == "notes":
                    self.guard.record_notes()
                elif what == "summary":
                    self.guard.record_summary()
            except Exception:  # noqa: BLE001 - bookkeeping must not fail the call
                log.exception("long-run bookkeeping (%s) failed", what)

    # -------------------------------------------------------------- handlers (args checked)

    def _wait_kwargs(self) -> dict:
        s = self.app_settings
        cap = s.action_cap_s
        if self._batch_deadline is not None:  # inside a `do`: the steps share one cap
            cap = max(0.5, min(cap, self._batch_deadline - time.monotonic()))
        return {"cap_s": cap, "poll_interval_s": s.action_poll_s,
                "give_up_s": s.unreachable_give_up_s}

    @staticmethod
    def _action_result(reply: dict) -> dict:
        if reply.get("status") == "error":
            return reply
        return {k: reply.get(k) for k in RESULT_KEYS}

    @staticmethod
    def _ok(reply: dict) -> dict:
        return {"status": "ok", **{k: v for k, v in reply.items() if k != "ok"}}

    async def _observe_self(self, args: dict) -> dict:
        return self._ok(await self.game.observe_self())

    async def _scan(self, args: dict) -> dict:
        radius = args.get("radius")
        if radius is None:
            radius = 32
        if _is_number(radius) and not _is_int(radius):
            radius = math.floor(radius + 0.5)  # 12.5 tiles: 13 (live run 2026-12-16)
        if not _is_int(radius) or not 1 <= radius <= MAX_SCAN_RADIUS:
            raise ArgError("bad_args", f"radius must be an integer from 1 to {MAX_SCAN_RADIUS}, "
                           f"got {radius!r}")
        types = args.get("types")
        if types is not None:
            if not isinstance(types, list) or not 1 <= len(types) <= MAX_SCAN_TYPES:
                raise ArgError("bad_args", f"types must be a list of 1 to {MAX_SCAN_TYPES} entity "
                               f"types, e.g. [\"furnace\", \"container\"], got {types!r}")
            for t in types:
                if not isinstance(t, str) or not ENTITY_TYPE_RE.match(t):
                    raise ArgError("bad_args", f"types must be entity type names like "
                                   f"\"mining-drill\" (lowercase, dashes), got {t!r}")
        names_filter = args.get("_names")
        if names_filter is not None:
            if not isinstance(names_filter, list) or not 1 <= len(names_filter) <= MAX_SCAN_TYPES or \
                    any(not isinstance(n, str) or not PROTOTYPE_NAME_RE.match(n)
                        for n in names_filter):
                raise ArgError("bad_args", f"names must be a list of 1 to {MAX_SCAN_TYPES} entity "
                               f"names like \"inserter\" (lowercase, dashes), got {names_filter!r}")
            names_filter = list(dict.fromkeys(names_filter))
            if types is None:
                gd = await self.gamedata()
                unknown = [n for n in names_filter if n not in gd.entities]
                if unknown:
                    raise ArgError("bad_args", f"unknown entity name(s): {', '.join(unknown)}")
                types = list(dict.fromkeys(
                    gd.entities[n].type for n in names_filter if gd.entities[n].type)) or None
        extra = _surface_arg(args)
        if _given(args, "x") != _given(args, "y"):
            raise ArgError("bad_args", "x and y go together")
        if _given(args, "x"):  # remote view (charted ground), on this surface or another
            extra.update(x=_number(args, "x"), y=_number(args, "y"))
        result = self._ok(await self.game.scan(radius, types, extra))
        if names_filter is not None:
            wanted = set(names_filter)
            if isinstance(result.get("entities"), list):
                kept = [e for e in result["entities"]
                        if isinstance(e, dict) and e.get("name") in wanted]
                result["entities"] = kept
                if isinstance(result.get("entity_counts"), dict):
                    counts: dict[str, int] = {}
                    for e in kept:
                        t = e.get("type")
                        if t:
                            counts[t] = counts.get(t, 0) + 1
                    result["entity_counts"] = counts
            if isinstance(result.get("resources"), list):
                result["resources"] = [r for r in result["resources"]
                                       if isinstance(r, dict) and r.get("name") in wanted]
        return result if types is not None else shaping.group_scan(result)

    async def _call_reaching(self, name: str, args: dict) -> dict:
        """The tool; when it is blocked out_of_reach (AUTO_REACH tools), walk to the target and
        try once more, as a player steps closer (live runs 2026-12-13: 82 out_of_reach failures,
        each a walk and a retry by the model)."""
        result = await self._handlers[name](args)
        if (name not in AUTO_REACH or not isinstance(result, dict)
                or result.get("reason") != "out_of_reach"):
            return result
        walk_args: dict[str, Any] = {}
        nb = (result.get("report") or {}).get("next_belt") if name == "belt_clear" else None
        if isinstance(nb, dict) and _is_number(nb.get("x")) and _is_number(nb.get("y")):
            # beside the nearest belt holding the items, not on it (a belt carries the character)
            pos: tuple[float, float] | None = (nb["x"], nb["y"])
            walk_args["tolerance"] = BELT_CLEAR_STANDOFF
        else:
            pos = _report_position(result) or await self._target_position(args)
        if pos is None:
            return result
        walk = await self._walk_to({"x": pos[0], "y": pos[1], "tolerance": REACH_STANCE,
                                    **walk_args})
        if walk.get("status") != "finished":
            return {**result, "walk_into_reach": {"status": walk.get("status"),
                                                  "reason": walk.get("reason")}}
        again = await self._handlers[name](args)
        if isinstance(again, dict):
            again["walked_into_reach"] = {
                "to": [pos[0], pos[1]],
                "distance": (walk.get("report") or {}).get("distance_walked")}
        return again

    async def _target_position(self, args: dict) -> tuple[float, float] | None:
        if _is_number(args.get("x")) and _is_number(args.get("y")):
            return args["x"], args["y"]
        unit = args.get("unit_number")
        if not _is_int(unit):
            return None
        try:
            e = await self.game.entity({"unit_number": unit})
        except (GameError, RconUnavailable):
            return None
        p = e.get("position") if isinstance(e, dict) else None
        if isinstance(p, dict) and _is_number(p.get("x")) and _is_number(p.get("y")):
            return p["x"], p["y"]
        return None

    async def _walk_to(self, args: dict) -> dict:
        if not _given(args, "x") or not _given(args, "y"):
            raise ArgError("bad_args", "x and y are required (`where` computes one placement's "
                           "footprint at x, y; to find existing entities, use `scan`)")
        x, y = _number(args, "x"), _number(args, "y")
        game_args: dict[str, Any] = {"x": x, "y": y}
        tol = args.get("tolerance") if args.get("tolerance") is not None else args.get("_tolerance")
        if _is_number(tol):
            game_args["tolerance"] = tol
        if _given(args, "car"):
            if not isinstance(args["car"], bool):
                raise ArgError("bad_args", f"car must be true or false, got {args['car']!r}")
            game_args["car"] = args["car"]
        if _given(args, "through_enemies"):
            if not isinstance(args["through_enemies"], bool):
                raise ArgError("bad_args", "through_enemies must be true or false")
            game_args["through_enemies"] = args["through_enemies"]
        return shaping.drop_trivial_events(self._action_result(await self.game.run_command(
            protocol.WALK_TO, game_args, **self._wait_kwargs())))

    async def _pave(self, args: dict) -> dict:
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if abs(area["x2"] - area["x1"]) > MAX_PAVE_SIDE or \
                abs(area["y2"] - area["y1"]) > MAX_PAVE_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_PAVE_SIDE} tiles per side: "
                           "split it")
        item = args.get("item")
        if not isinstance(item, str) or not PROTOTYPE_NAME_RE.match(item):
            raise ArgError("bad_args", "item must be a floor item: stone-brick, concrete, "
                           f"refined-concrete, hazard-concrete, got {item!r}")
        result = self._action_result(await self.game.run_command(
            protocol.PAVE, {**area, "item": item}, **self._wait_kwargs()))
        return shaping.drop_trivial_events(result)

    async def _ride(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "station"):
            station = args["station"]
            if not isinstance(station, str) or not 1 <= len(station) <= 200:
                raise ArgError("bad_args", "station must be a train stop's name")
            if _given(args, "x") or _given(args, "y"):
                raise ArgError("bad_args", "give station or x, y, not both")
            game_args["station"] = station
        else:
            game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        if _given(args, "vehicle"):
            if not _is_int(args["vehicle"]) or args["vehicle"] < 1:
                raise ArgError("bad_args", "vehicle must be a unit_number")
            game_args["vehicle"] = args["vehicle"]
        return shaping.drop_trivial_events(self._action_result(await self.game.run_command(
            protocol.RIDE, game_args, **self._wait_kwargs())))

    async def _mine(self, args: dict) -> dict:
        game_args = _target_args(args, "e.g. iron-ore")
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or not 1 <= count <= MAX_MINE_COUNT:
                raise ArgError("bad_args", f"count must be an integer from 1 to "
                               f"{MAX_MINE_COUNT}, got {count!r}")
            game_args["count"] = count
        return self._action_result(await self.game.run_command(
            protocol.MINE, game_args, **self._wait_kwargs()))

    async def _mine_area(self, args: dict) -> dict:
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_MINE_AREA_SIDE or \
                area["y2"] - area["y1"] > MAX_MINE_AREA_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_MINE_AREA_SIDE} tiles per side: "
                           "split it")
        game_args: dict[str, Any] = dict(area)
        if _given(args, "kinds"):
            kinds = args["kinds"]
            if not isinstance(kinds, list) or not kinds or \
                    any(k not in MINE_AREA_KINDS for k in kinds):
                raise ArgError("bad_args", f"kinds must be a list of \"trees\" and / or "
                               f"\"rocks\", got {kinds!r}")
            game_args["kinds"] = list(dict.fromkeys(kinds))
        result = self._action_result(await self.game.run_command(
            protocol.MINE_AREA, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "unreached")
            if isinstance(report.get("remaining"), dict):
                _lists(report["remaining"], "nearest")
        return shaping.drop_trivial_events(result, any_status=True)  # a path_found per tree

    async def _upgrade(self, args: dict) -> dict:
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_UPGRADE_SIDE or \
                area["y2"] - area["y1"] > MAX_UPGRADE_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_UPGRADE_SIDE} tiles per side: "
                           "split it")
        game_args: dict[str, Any] = dict(area)
        for k in ("from", "to"):
            v = args.get(k)
            if not isinstance(v, str) or not PROTOTYPE_NAME_RE.match(v):
                raise ArgError("bad_args", f"{k} must be an entity name like \"inserter\" "
                               f"(lowercase, dashes), got {v!r}")
            game_args[k] = v
        if _given(args, "max"):
            n = args["max"]
            if not _is_int(n) or n < 1:
                raise ArgError("bad_args", f"max must be a positive integer, got {n!r}")
            game_args["max"] = n
        if _given(args, "robots"):
            if not isinstance(args["robots"], bool):
                raise ArgError("bad_args", "robots must be true or false")
            game_args["robots"] = args["robots"]
        if _given(args, "surface") and not game_args.get("robots"):
            raise ArgError("bad_args", "surface goes with robots: true (upgrade orders)")
        game_args.update(_surface_arg(args))
        result = self._action_result(await self.game.run_command(
            protocol.UPGRADE, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "skipped")
            if report.get("needed_items") == []:
                report["needed_items"] = {}
        return result

    async def _pickup_many(self, args: dict) -> dict:
        units = args.get("unit_numbers")
        if not isinstance(units, list) or not 1 <= len(units) <= MAX_PICKUP_MANY:
            raise ArgError("bad_args", f"unit_numbers must be a list of 1 to {MAX_PICKUP_MANY} "
                           f"of your buildings' unit_numbers, got {units!r}")
        for u in units:
            if not _is_int(u) or u <= 0:
                raise ArgError("bad_args", f"unit_numbers must hold positive integers, got {u!r}")
        if len(set(units)) != len(units):
            raise ArgError("bad_args", "unit_numbers lists a building twice")
        result = self._action_result(await self.game.run_command(
            protocol.PICKUP_MANY, {"unit_numbers": units}, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "picked", "remaining")
        return result

    async def _craft(self, args: dict) -> dict:
        recipe = args.get("recipe")
        if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
            raise ArgError("bad_args", f"recipe must be a recipe name like \"iron-gear-wheel\" "
                           f"(lowercase, dashes), got {recipe!r}")
        count = args.get("count")
        if not _is_int(count) or not 1 <= count <= MAX_CRAFT_COUNT:
            raise ArgError("bad_args", f"count must be an integer from 1 to {MAX_CRAFT_COUNT}, "
                           f"got {count!r}")
        game_args: dict[str, Any] = {"recipe": recipe, "count": count}
        if _given(args, "wait"):
            if not isinstance(args["wait"], bool):
                raise ArgError("bad_args", f"wait must be true or false, got {args['wait']!r}")
            if args["wait"]:
                game_args["wait"] = True
        result = self._action_result(await self.game.run_command(
            protocol.CRAFT, game_args, **self._wait_kwargs()))
        if isinstance(result.get("report"), dict):
            _lists(result["report"], "queued", "missing")
        return shaping.brief_craft(args, result)

    async def _craft_cancel(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "recipe"):
            recipe = args["recipe"]
            if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
                raise ArgError("bad_args", f"recipe must be a recipe name like "
                               f"\"iron-gear-wheel\" (lowercase, dashes), got {recipe!r}")
            game_args["recipe"] = recipe
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or not 1 <= count <= MAX_CRAFT_COUNT:
                raise ArgError("bad_args", f"count must be an integer from 1 to "
                               f"{MAX_CRAFT_COUNT}, got {count!r}")
            game_args["count"] = count
        result = self._action_result(await self.game.run_command(
            protocol.CRAFT_CANCEL, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "queue")
            for k in ("cancelled", "returned"):
                if report.get(k) == []:
                    report[k] = {}
        return result

    async def _place(self, args: dict) -> dict:
        item = args.get("item")
        if not isinstance(item, str) or not PROTOTYPE_NAME_RE.match(item):
            raise ArgError("bad_args", f"item must be an item name like \"stone-furnace\" "
                           f"(lowercase, dashes), got {item!r}")
        x, y = _number(args, "x"), _number(args, "y")
        game_args: dict[str, Any] = {"item": item, "x": x, "y": y}
        if _given(args, "direction"):
            direction = args["direction"]
            if direction not in DIRECTIONS16:
                raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)} "
                               f"(rails, rail signals and rolling stock: any of the 16, e.g. "
                               f"northeast), got {direction!r}")
            game_args["direction"] = direction
        if _given(args, "entity"):
            entity = args["entity"]
            if not isinstance(entity, str) or not PROTOTYPE_NAME_RE.match(entity):
                raise ArgError("bad_args", f"entity must be an entity name (lowercase, dashes), "
                               f"got {entity!r}")
            game_args["entity"] = entity
        if _given(args, "type"):
            if args["type"] not in UG_TYPES:
                raise ArgError("bad_args", f"type must be input or output (an underground belt's "
                               f"end), got {args['type']!r}")
            game_args["type"] = args["type"]
        if _given(args, "through_enemies"):
            if not isinstance(args["through_enemies"], bool):
                raise ArgError("bad_args", "through_enemies must be true or false")
            game_args["through_enemies"] = args["through_enemies"]
        return self._action_result(await self.game.run_command(
            protocol.PLACE, game_args, **self._wait_kwargs()))

    async def _place_line(self, args: dict) -> dict:
        game_args = _line_args(args, allow_polyline=True)
        result = self._action_result(await self.game.run_command(
            protocol.PLACE_LINE, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "placed", "remaining", "walks", "segments")
            if result.get("status") == protocol.S_FINISHED:
                shaping.brief_place_line(report)
        return shaping.drop_trivial_events(result)

    async def _build_plan(self, args: dict) -> dict:
        as_ghosts = False
        if _given(args, "as_ghosts"):
            if not isinstance(args["as_ghosts"], bool):
                raise ArgError("bad_args", f"as_ghosts must be true or false, got "
                               f"{args['as_ghosts']!r}")
            as_ghosts = args["as_ghosts"]
        surface = _surface_arg(args)
        if surface and not as_ghosts:
            raise ArgError("bad_args", "surface goes with as_ghosts: true (ghost plans)")
        if _given(args, "plan_name"):
            extra = sorted(k for k in ("entities", "lines", "skip_built") if _given(args, k))
            if extra:
                raise ArgError("bad_args", f"plan_name builds a stored plan: leave out "
                               f"{', '.join(extra)}")
            if as_ghosts:
                result = await self._ghost_stored(args["plan_name"], surface=surface)
            else:
                result = await self._build_stored(args["plan_name"])
            if _given(args, "partial"):  # live run 2026-12-16: 11 calls refused for it
                result["note"] = ("partial ignored: a stored plan always builds what your "
                                  "items cover")
            return result
        game_args: dict[str, Any] = dict(surface)
        if as_ghosts:
            game_args["as_ghosts"] = True
        entities = args.get("entities")
        lines = args.get("lines")
        if entities is not None:
            if not isinstance(entities, list):
                raise ArgError("bad_args", f"entities must be a list of {{name, x, y, "
                               f"direction?}} objects, got {entities!r}")
            game_args["entities"] = [_plan_entity(i, e, PLANNING_ENTITY_KEYS)
                                     for i, e in enumerate(entities, 1)]
        if lines is not None:
            game_args["lines"] = _plan_lines(lines)
        if not game_args.get("entities") and not game_args.get("lines"):
            raise ArgError("bad_args", "give entities (a list of {name, x, y, direction?}) "
                           "and / or lines")
        if len(game_args.get("entities", [])) > MAX_PLAN_ENTITIES:
            raise ArgError("bad_args", f"at most {MAX_PLAN_ENTITIES} entities per plan, got "
                           f"{len(game_args['entities'])}: split it")
        if _given(args, "partial"):
            if not isinstance(args["partial"], bool):
                raise ArgError("bad_args", f"partial must be true or false, got "
                               f"{args['partial']!r}")
            game_args["partial"] = args["partial"]
        if _given(args, "skip_built"):
            if not isinstance(args["skip_built"], bool):
                raise ArgError("bad_args", f"skip_built must be true or false, got "
                               f"{args['skip_built']!r}")
            game_args["skip_built"] = args["skip_built"]
        self._chunk = None
        result = self._action_result(await self.game.run_command(
            protocol.BUILD_PLAN, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "built", "remaining", "order", "walks", "lines", "placed", "skipped")
            for line in report.get("lines") or []:
                if isinstance(line, dict):
                    _lists(line, "segments")
            shaping.brief_build_report(report)
            if result.get("status") == protocol.S_FINISHED:
                report.pop("have", None)  # the inventory before: `need` is what it took
        return shaping.drop_trivial_events(result)

    async def _ghost_stored(self, name: Any, *, surface: dict[str, Any] | None = None) -> dict:
        """build_plan {plan_name, as_ghosts}: the whole stored plan as ghosts, in commands of at
        most MAX_PLAN_ENTITIES entries (the entities first, then each line); what stands as
        planned is skipped by the mod, a ghost already there is left as it is. The reports are
        added up."""
        name = self._name_arg({"plan_name": name}, "plan_name")
        plan, _ = self._plan_source({"plan_name": name})
        entities = list(plan.get("entities") or [])
        batches: list[dict[str, Any]] = [
            {"entities": entities[i:i + MAX_PLAN_ENTITIES]}
            for i in range(0, len(entities), MAX_PLAN_ENTITIES)]
        batches += [{"lines": [line]} for line in plan.get("lines") or []]
        if not batches:
            raise ArgError("bad_args", f"the plan {name!r} has no entries")
        self._chunk = None
        total = {"plan_name": name, "ghost_count": 0, "by_name": {}, "need": {}, "skipped": 0,
                 "failed": [], "failed_total": 0, "commands": 0}
        last: dict = {}
        status, reason = protocol.S_FINISHED, None
        extra = dict(surface or {})
        for batch in batches:
            result = self._action_result(await self.game.run_command(
                protocol.BUILD_PLAN, {**batch, **extra, "as_ghosts": True, "skip_built": True},
                **self._wait_kwargs()))
            if result.get("status") == "error":
                return result
            last = result
            rep = result.get("report") if isinstance(result.get("report"), dict) else {}
            total["commands"] += 1
            total["ghost_count"] += rep.get("ghost_count") or 0
            total["failed_total"] += rep.get("failed_total") or 0
            total["skipped"] += len(rep.get("skipped") or [])
            for key in ("by_name", "need"):
                for k, v in (rep.get(key) or {}).items():
                    total[key][k] = total[key].get(k, 0) + v
            for f in rep.get("failed") or []:
                if len(total["failed"]) < 10:
                    total["failed"].append(f)
            mi = rep.get("module_items")
            if isinstance(mi, dict):
                tm = total.setdefault("module_items", {"requested": {}})
                for k, v in (mi.get("requested") or {}).items():
                    tm["requested"][k] = tm["requested"].get(k, 0) + v
                for f in mi.get("failed") or []:
                    tm.setdefault("failed", [])
                    if len(tm["failed"]) < 10:
                        tm["failed"].append(f)
            if result.get("status") != protocol.S_FINISHED:
                status, reason = result.get("status"), result.get("reason")
        if not total["failed_total"]:
            total.pop("failed")
            total.pop("failed_total")
        if total["ghost_count"]:
            self._count_placement(name)
        return {**last, "status": status, "reason": reason, "report": total}

    async def _pickup(self, args: dict) -> dict:
        game_args = _target_args(args, "e.g. stone-furnace")
        return shaping.drop_trivial_events(self._action_result(await self.game.run_command(
            protocol.PICKUP, game_args, **self._wait_kwargs())))

    async def _belt_clear(self, args: dict) -> dict:
        game_args = _belt_args(args)
        item = _item(args, "item", required=False)
        if item is not None:
            game_args["item"] = item
        if _given(args, "max_belts"):
            n = args["max_belts"]
            if not _is_int(n) or not 1 <= n <= MAX_BELT_CLEAR:
                raise ArgError("bad_args", f"max_belts must be an integer from 1 to "
                               f"{MAX_BELT_CLEAR}, got {n!r}")
            game_args["max_belts"] = n
        result = shaping.drop_trivial_events(self._action_result(await self.game.run_command(
            protocol.BELT_CLEAR, game_args, **self._wait_kwargs())))
        report = result.get("report")
        if isinstance(report, dict):
            for k in ("removed", "left_on_belts"):
                if report.get(k) == []:
                    report[k] = {}
        return result

    async def _insert(self, args: dict) -> dict:
        game_args = {"unit_number": _unit_number(args),
                     "item": _item(args, "item", required=True),
                     "count": _transfer_count(args, required=True)}
        return self._action_result(await self.game.run_command(
            protocol.INSERT, game_args, **self._wait_kwargs()))

    async def _equip(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"item": _item(args, "item", required=True)}
        count = _transfer_count(args, required=False)
        if count is not None:
            game_args["count"] = count
        return self._action_result(await self.game.run_command(
            protocol.EQUIP, game_args, **self._wait_kwargs()))

    async def _unequip(self, args: dict) -> dict:
        slot = args.get("slot")
        if slot not in EQUIP_SLOTS:
            raise ArgError("bad_args", f"slot must be one of {', '.join(EQUIP_SLOTS)}, "
                           f"got {slot!r}")
        game_args: dict[str, Any] = {"slot": slot}
        if _given(args, "index"):
            index = args["index"]
            if not _is_int(index) or not 1 <= index <= 3:
                raise ArgError("bad_args", f"index must be an integer from 1 to 3, got {index!r}")
            game_args["index"] = index
        return self._action_result(await self.game.run_command(
            protocol.UNEQUIP, game_args, **self._wait_kwargs()))

    async def _set_filters(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if _given(args, "items"):
            items = args["items"]
            if not isinstance(items, list) or len(items) > MAX_FILTER_ITEMS:
                raise ArgError("bad_args", f"items must be a list of 0 to {MAX_FILTER_ITEMS} "
                               "item names ([] clears the filters)")
            game_args["items"] = [_item_name(v, "an item in items") for v in items]
        if _given(args, "mode"):
            if args["mode"] not in FILTER_MODES:
                raise ArgError("bad_args", f"mode must be whitelist or blacklist, got "
                               f"{args['mode']!r}")
            game_args["mode"] = args["mode"]
        if len(game_args) == 1:
            raise ArgError("bad_args", "give items and / or mode")
        return self._action_result(await self.game.run_command(
            protocol.SET_FILTERS, game_args, **self._wait_kwargs()))

    async def _set_splitter(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        for key in ("input_priority", "output_priority"):
            if _given(args, key):
                if args[key] not in SPLITTER_PRIORITIES:
                    raise ArgError("bad_args", f"{key} must be left, right or none, got "
                                   f"{args[key]!r}")
                game_args[key] = args[key]
        if _given(args, "filter"):
            f = args["filter"]
            game_args["filter"] = "" if f == "" else _item_name(f, "filter")
        if len(game_args) == 1:
            raise ArgError("bad_args", "give input_priority, output_priority and / or filter "
                           "(\"\" clears the filter)")
        return self._action_result(await self.game.run_command(
            protocol.SET_SPLITTER, game_args, **self._wait_kwargs()))

    async def _wire(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        for k in ("from", "to"):
            v = args.get(k)
            if not _is_int(v) or v <= 0:
                raise ArgError("bad_args", f"{k} must be a building's unit_number, got {v!r}")
            game_args[k] = v
        if args.get("color") not in WIRE_COLORS:
            raise ArgError("bad_args", f"color must be red or green, got {args.get('color')!r}")
        game_args["color"] = args["color"]
        if _given(args, "connect"):
            if not isinstance(args["connect"], bool):
                raise ArgError("bad_args", "connect must be true (draw) or false (cut)")
            game_args["connect"] = args["connect"]
        for k in ("from_side", "to_side"):
            if _given(args, k):
                if args[k] not in WIRE_SIDES:
                    raise ArgError("bad_args", f"{k} must be input or output, got {args[k]!r}")
                game_args[k] = args[k]
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.WIRE, game_args, **self._wait_kwargs()))

    async def _set_circuit(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        for k in ("enable_condition", "logistic_condition"):
            if _given(args, k):
                if k == "enable_condition" and args[k] is False:
                    game_args[k] = False
                else:
                    game_args[k] = _circuit_condition(args[k], k)
        for k in CIRCUIT_FLAGS:
            if _given(args, k):
                if not isinstance(args[k], bool):
                    raise ArgError("bad_args", f"{k} must be true or false")
                game_args[k] = args[k]
        for k, values in CIRCUIT_ENUMS.items():
            if _given(args, k):
                if args[k] not in values:
                    raise ArgError("bad_args", f"{k} must be one of {', '.join(values)}, got "
                                   f"{args[k]!r}")
                game_args[k] = args[k]
        if len(game_args) == 1:
            raise ArgError("bad_args", "give enable_condition and / or a setting such as "
                           "read_contents or read_hand")
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.SET_CIRCUIT, game_args, **self._wait_kwargs()))

    async def _set_combinator(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if _given(args, "signals"):
            sigs = args["signals"]
            if not isinstance(sigs, list) or len(sigs) > MAX_CIRCUIT_ITEMS:
                raise ArgError("bad_args", f"signals must be a list of 0 to {MAX_CIRCUIT_ITEMS} "
                               "{signal, count} ([] clears them)")
            out = []
            for sg in sigs:
                if not isinstance(sg, dict) or not _is_int(sg.get("count")):
                    raise ArgError("bad_args", f"each signal is {{signal, count (integer)}}, "
                                   f"got {sg!r}")
                out.append({"signal": _signal(sg.get("signal"), "a signal"),
                            "count": sg["count"]})
            game_args["signals"] = out
        if _given(args, "enabled"):
            if not isinstance(args["enabled"], bool):
                raise ArgError("bad_args", "enabled must be true or false")
            game_args["enabled"] = args["enabled"]
        if _given(args, "op"):
            if args["op"] not in ARITHMETIC_OPS:
                raise ArgError("bad_args", f"op must be one of {' '.join(ARITHMETIC_OPS)}")
            game_args["op"] = args["op"]
        for k in ("first", "second"):
            if _given(args, k):
                v = args[k]
                game_args[k] = v if _is_int(v) else _signal(v, k)
        if _given(args, "output"):
            game_args["output"] = _signal(args["output"], "output")
        if _given(args, "conditions"):
            conds = args["conditions"]
            if not isinstance(conds, list) or not 1 <= len(conds) <= 8:
                raise ArgError("bad_args", "conditions must be a list of 1 to 8 {signal, "
                               "comparator, constant | second_signal}")
            game_args["conditions"] = [_circuit_condition(c, "a condition") for c in conds]
        if _given(args, "outputs"):
            outs = args["outputs"]
            if not isinstance(outs, list) or not 1 <= len(outs) <= 8:
                raise ArgError("bad_args", "outputs must be a list of 1 to 8 {signal, count?}")
            clean = []
            for o in outs:
                if not isinstance(o, dict) or not set(o) <= {"signal", "count"}:
                    raise ArgError("bad_args", f"each output is {{signal, count?}}, got {o!r}")
                item: dict[str, Any] = {"signal": _signal(o.get("signal"), "an output signal")}
                if _given(o, "count"):
                    if o["count"] != "input" and not _is_int(o["count"]):
                        raise ArgError("bad_args", "output count must be \"input\" or an "
                                       "integer")
                    item["count"] = o["count"]
                clean.append(item)
            game_args["outputs"] = clean
        if len(game_args) == 1:
            raise ArgError("bad_args", "give signals (constant combinator), first / op / second "
                           "/ output (arithmetic) or conditions / outputs (decider)")
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.SET_COMBINATOR, game_args, **self._wait_kwargs()))

    async def _circuit(self, args: dict) -> dict:
        return self._ok(await self.game.circuit({"unit_number": _unit_number(args)}))

    async def _set_requests(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if _given(args, "requests"):
            reqs = args["requests"]
            if not isinstance(reqs, list) or len(reqs) > MAX_REQUESTS:
                raise ArgError("bad_args", f"requests must be a list of 0 to {MAX_REQUESTS} "
                               "{item, count} ([] clears them)")
            out = []
            for r in reqs:
                if not isinstance(r, dict):
                    raise ArgError("bad_args", f"each request is {{item, count}}, got {r!r}")
                count = r.get("count")
                if not _is_int(count) or not 1 <= count <= MAX_REQUEST_COUNT:
                    raise ArgError("bad_args", f"request count must be an integer from 1 to "
                                   f"{MAX_REQUEST_COUNT}, got {count!r}")
                out.append({"item": _item_name(r.get("item"), "a request's item"),
                            "count": count})
            game_args["requests"] = out
        if _given(args, "request_from_buffers"):
            if not isinstance(args["request_from_buffers"], bool):
                raise ArgError("bad_args", "request_from_buffers must be true or false")
            game_args["request_from_buffers"] = args["request_from_buffers"]
        if len(game_args) == 1:
            raise ArgError("bad_args", "give requests and / or request_from_buffers")
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.SET_REQUESTS, game_args, **self._wait_kwargs()))

    async def _insert_modules(self, args: dict) -> dict:
        corners = [k for k in ("x1", "y1", "x2", "y2") if _given(args, k)]
        if corners:
            return await self._insert_modules_area(args)
        for k in ("entity", "recipe", "replace"):
            if _given(args, k):
                raise ArgError("bad_args", f"{k} is for an area (x1, y1, x2, y2); one machine "
                               "is given by unit_number")
        robots = False
        if _given(args, "robots"):
            if not isinstance(args["robots"], bool):
                raise ArgError("bad_args", f"robots must be true or false, got {args['robots']!r}")
            robots = args["robots"]
        surface = _surface_arg(args)
        if surface and not robots:
            raise ArgError("bad_args", "surface goes with robots: true (module requests)")
        game_args: dict[str, Any] = {"unit_number": _unit_number(args),
                                     "module": _item(args, "module", required=True), **surface}
        if robots:
            game_args["robots"] = True
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or not 1 <= count <= 100:
                raise ArgError("bad_args", f"count must be an integer from 1 to 100, got "
                               f"{count!r}")
            game_args["count"] = count
        return self._action_result(await self.game.run_command(
            protocol.INSERT_MODULES, game_args, **self._wait_kwargs()))

    async def _insert_modules_area(self, args: dict) -> dict:
        """insert_modules over an area: every matching machine filled (actions/module_area.lua)."""
        if _given(args, "unit_number"):
            raise ArgError("bad_args", "give unit_number (one machine) or x1, y1, x2, y2 (an "
                           "area), not both")
        robots = False
        if _given(args, "robots"):
            if not isinstance(args["robots"], bool):
                raise ArgError("bad_args", f"robots must be true or false, got {args['robots']!r}")
            robots = args["robots"]
        surface = _surface_arg(args)
        if surface and not robots:
            raise ArgError("bad_args", "surface goes with robots: true (module requests)")
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_UPGRADE_SIDE or \
                area["y2"] - area["y1"] > MAX_UPGRADE_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_UPGRADE_SIDE} tiles per side: "
                           "split it")
        game_args: dict[str, Any] = {**area, "module": _item(args, "module", required=True),
                                     **surface}
        if robots:
            game_args["robots"] = True
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or not 1 <= count <= MAX_MODULE_SLOTS:
                raise ArgError("bad_args", f"count (per machine) must be an integer from 1 to "
                               f"{MAX_MODULE_SLOTS}, got {count!r}")
            game_args["count"] = count
        for k in ("entity", "recipe"):
            if _given(args, k):
                v = args[k]
                if not isinstance(v, str) or not PROTOTYPE_NAME_RE.match(v):
                    raise ArgError("bad_args", f"{k} must be a name like \"assembling-machine-2\", "
                                   f"got {v!r}")
                game_args[k] = v
        if _given(args, "replace"):
            if not isinstance(args["replace"], bool):
                raise ArgError("bad_args", f"replace must be true or false, got "
                               f"{args['replace']!r}")
            if robots and args["replace"]:
                raise ArgError("bad_args", "replace is not supported with robots: true (robots "
                               "fill free module slots)")
            game_args["replace"] = args["replace"]
        result = shaping.drop_trivial_events(self._action_result(await self.game.run_command(
            protocol.INSERT_MODULES_AREA, game_args, **self._wait_kwargs())), any_status=True)
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "skipped_at")
        return result

    async def _remove_modules(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        module = _item(args, "module", required=False)
        if module is not None:
            game_args["module"] = module
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or not 1 <= count <= 100:
                raise ArgError("bad_args", f"count must be an integer from 1 to 100, got "
                               f"{count!r}")
            game_args["count"] = count
        return self._action_result(await self.game.run_command(
            protocol.REMOVE_MODULES, game_args, **self._wait_kwargs()))

    async def _set_train_stop(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if _given(args, "name"):
            name = args["name"]
            if not isinstance(name, str) or not 1 <= len(name) <= 200:
                raise ArgError("bad_args", "name must be a text of 1 to 200 characters")
            game_args["name"] = name
        if _given(args, "limit"):
            limit = args["limit"]
            if not _is_int(limit) or not -1 <= limit <= TRAIN_FILTER_LIMIT:
                raise ArgError("bad_args", f"limit must be an integer from 0 (-1 = no limit), got "
                               f"{limit!r}")
            game_args["limit"] = limit
        if len(game_args) == 1:
            raise ArgError("bad_args", "give name and / or limit")
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.SET_TRAIN_STOP, game_args, **self._wait_kwargs()))

    @staticmethod
    def _wait_condition(where: str, w: Any) -> dict[str, Any]:
        if not isinstance(w, dict):
            raise ArgError("bad_args", f"{where} must be {{type, ...}}, got {w!r}")
        kind = w.get("type")
        allowed = {"type", "compare"}
        out: dict[str, Any] = {"type": kind}
        if kind in WAIT_PLAIN:
            pass
        elif kind in WAIT_TIMED:
            allowed.add("seconds")
            sec = w.get("seconds")
            if not _is_number(sec) or not 0 <= sec <= 86400:
                raise ArgError("bad_args", f"{where}: {kind} needs seconds (0 to 86400), got "
                               f"{sec!r}")
            out["seconds"] = sec
        elif kind in ("item_count", "fluid_count"):
            key = "item" if kind == "item_count" else "fluid"
            allowed |= {key, "comparator", "count"}
            out[key] = _item_name(w.get(key), f"{where}.{key}")
            cmp = w.get("comparator", ">=")
            if cmp not in WAIT_COMPARATORS:
                raise ArgError("bad_args", f"{where}: comparator must be one of "
                               f"{' '.join(WAIT_COMPARATORS)}, got {cmp!r}")
            out["comparator"] = cmp
            count = w.get("count")
            if not _is_int(count) or not 0 <= count <= 2_000_000_000:
                raise ArgError("bad_args", f"{where}: count must be a whole number from 0, got "
                               f"{count!r}")
            out["count"] = count
        else:
            raise ArgError("bad_args", f"{where}: type must be time, inactivity, full, empty, "
                           f"item_count, fluid_count, passenger_present, passenger_not_present, "
                           f"robots_inactive or fuel_full, got {kind!r}")
        extra = sorted(set(w) - allowed)
        if extra:
            raise ArgError("bad_args", f"{where}: unknown key(s) {', '.join(extra)} for {kind}")
        if _given(w, "compare"):
            if w["compare"] not in ("and", "or"):
                raise ArgError("bad_args", f"{where}: compare must be and or or, got "
                               f"{w['compare']!r}")
            out["compare"] = w["compare"]
        return out

    async def _set_schedule(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        recs = args.get("records")
        if not isinstance(recs, list) or len(recs) > MAX_SCHEDULE_RECORDS:
            raise ArgError("bad_args", f"records must be a list of 0 to {MAX_SCHEDULE_RECORDS} "
                           "{station, wait?} ([] clears the schedule)")
        out = []
        for i, r in enumerate(recs, 1):
            where = f"records[{i}]"
            if not isinstance(r, dict) or set(r) - {"station", "wait"}:
                raise ArgError("bad_args", f"{where} must be {{station, wait?}}, got {r!r}"[:300])
            station = r.get("station")
            if not isinstance(station, str) or not 1 <= len(station) <= 200:
                raise ArgError("bad_args", f"{where}: station must be a stop's name (1 to 200 "
                               "characters)")
            rec: dict[str, Any] = {"station": station}
            if _given(r, "wait"):
                waits = r["wait"]
                if not isinstance(waits, list) or len(waits) > MAX_WAIT_CONDITIONS:
                    raise ArgError("bad_args", f"{where}.wait must be a list of at most "
                                   f"{MAX_WAIT_CONDITIONS} conditions")
                rec["wait"] = [self._wait_condition(f"{where}.wait[{j}]", w)
                               for j, w in enumerate(waits, 1)]
            out.append(rec)
        game_args["records"] = out
        if _given(args, "mode"):
            if args["mode"] not in ("automatic", "manual"):
                raise ArgError("bad_args", f"mode must be automatic or manual, got "
                               f"{args['mode']!r}")
            game_args["mode"] = args["mode"]
        if _given(args, "go_to"):
            go_to = args["go_to"]
            if not _is_int(go_to) or not 1 <= go_to <= max(len(out), 1):
                raise ArgError("bad_args", f"go_to must be a record number from 1 to {len(out)}, "
                               f"got {go_to!r}")
            game_args["go_to"] = go_to
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.SET_SCHEDULE, game_args, **self._wait_kwargs()))

    async def _enemies(self, args: dict) -> dict:
        if _given(args, "defence"):
            if not isinstance(args["defence"], bool):
                raise ArgError("bad_args", f"defence must be true or false, got "
                               f"{args['defence']!r}")
            if args["defence"]:
                if any(_given(args, k) for k in ("x", "y", "radius")):
                    raise ArgError("bad_args", "defence rates every site of yours: give no x, y "
                                   "or radius")
                return self._ok(await self.game.defence_rating())
        game_args: dict[str, Any] = {}
        for key in ("x", "y"):
            if _given(args, key):
                game_args[key] = _number(args, key)
        if _given(args, "radius"):
            r = _number(args, "radius")
            if not 0 < r <= MAX_ENEMY_RADIUS:
                raise ArgError("bad_args", f"radius must be from 0 to {MAX_ENEMY_RADIUS} tiles, "
                               f"got {r!r}")
            game_args["radius"] = r
        if ("x" in game_args) != ("y" in game_args):
            raise ArgError("bad_args", "give both x and y, or neither (around you)")
        return self._ok(await self.game.enemies(game_args))

    async def _shoot(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "unit_number"):
            game_args["unit_number"] = _unit_number(args)
        elif _given(args, "x") or _given(args, "y"):
            game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        else:
            raise ArgError("bad_args", "give the target's unit_number (from enemies), or x and y")
        if _given(args, "duration_s"):
            d = _number(args, "duration_s")
            if not 0 < d <= MAX_SHOOT_S:
                raise ArgError("bad_args", f"duration_s must be from 0 to {MAX_SHOOT_S} seconds, "
                               f"got {d!r}")
            game_args["duration_s"] = d
        return self._action_result(await self.game.run_command(
            protocol.SHOOT, game_args, **self._wait_kwargs()))

    async def _attack_base(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"x": _number(args, "x"), "y": _number(args, "y")}
        if _given(args, "retreat_health"):
            r = _number(args, "retreat_health")
            if not 0 <= r <= 0.95:
                raise ArgError("bad_args", f"retreat_health must be a fraction from 0 to 0.95, "
                               f"got {r!r}")
            game_args["retreat_health"] = r
        return self._action_result(await self.game.run_command(
            protocol.ATTACK_BASE, game_args, **self._wait_kwargs()))

    async def _repair(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"x": _number(args, "x"), "y": _number(args, "y")}
        if _given(args, "radius"):
            r = _number(args, "radius")
            if not 0 < r <= MAX_REPAIR_RADIUS:
                raise ArgError("bad_args", f"radius must be from 0 to {MAX_REPAIR_RADIUS} tiles, "
                               f"got {r!r}")
            game_args["radius"] = r
        result = self._action_result(await self.game.run_command(
            protocol.REPAIR, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "remaining", "skipped")
        return result

    async def _use_item(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"item": _item(args, "item", required=True)}
        if _given(args, "x") or _given(args, "y"):
            game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        return self._action_result(await self.game.run_command(
            protocol.USE_ITEM, game_args, **self._wait_kwargs()))

    @staticmethod
    def _grid_args(args: dict) -> dict[str, Any]:
        game_args: dict[str, Any] = {"equipment": _item(args, "equipment", required=True)}
        if _given(args, "x") or _given(args, "y"):
            for k in ("x", "y"):
                v = args.get(k)
                if not _is_int(v) or not 0 <= v < 1000:
                    raise ArgError("bad_args", f"{k} must be a whole grid cell from 0 (give both "
                                   f"x and y), got {v!r}")
                game_args[k] = v
        return game_args

    async def _grid_insert(self, args: dict) -> dict:
        return self._action_result(await self.game.run_command(
            protocol.GRID_INSERT, self._grid_args(args), **self._wait_kwargs()))

    async def _grid_remove(self, args: dict) -> dict:
        return self._action_result(await self.game.run_command(
            protocol.GRID_REMOVE, self._grid_args(args), **self._wait_kwargs()))

    async def _trains(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        for key in ("id", "unit_number", "limit"):
            if _given(args, key):
                if not _is_int(args[key]) or args[key] < 1:
                    raise ArgError("bad_args", f"{key} must be a positive integer, got "
                                   f"{args[key]!r}")
                game_args[key] = args[key]
        if _given(args, "station"):
            if not isinstance(args["station"], str) or not args["station"]:
                raise ArgError("bad_args", "station must be a stop's name")
            game_args["station"] = args["station"]
        return self._ok(await self.game.trains(game_args))

    # ------------------------------------------------------------------ space (space_args.py)

    async def _space_run(self, kind: str, game_args: dict) -> dict:
        return self._action_result(await self.game.run_command(
            kind, game_args, **self._wait_kwargs()))

    @staticmethod
    def _space_check(fn, *a):
        try:
            return fn(*a)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None

    async def _rocket_silos(self, args: dict) -> dict:
        return self._ok(await self.game.read(protocol.ROCKET_SILOS, _surface_arg(args)))

    async def _landing_pad(self, args: dict) -> dict:
        return self._ok(await self.game.read(protocol.LANDING_PAD, _surface_arg(args)))

    async def _platforms(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "name"):
            if not isinstance(args["name"], str) or not args["name"]:
                raise ArgError("bad_args", "name must be a platform's name")
            game_args["name"] = args["name"]
        for key in ("index", "limit", "start"):
            if _given(args, key):
                if not _is_int(args[key]) or args[key] < 1:
                    raise ArgError("bad_args", f"{key} must be a positive integer, got "
                                   f"{args[key]!r}")
                game_args[key] = args[key]
        if _given(args, "full"):
            if not isinstance(args["full"], bool):
                raise ArgError("bad_args", f"full must be true or false, got {args['full']!r}")
            game_args["full"] = args["full"]
        return self._ok(await self.game.read(protocol.PLATFORMS, game_args))

    async def _rocket_silo(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        for key in ("auto_launch", "transitional_requests", "unload", "launch"):
            if _given(args, key):
                if not isinstance(args[key], bool):
                    raise ArgError("bad_args", f"{key} must be true or false, got {args[key]!r}")
                game_args[key] = args[key]
        if _given(args, "load"):
            game_args["load"] = self._space_check(space_args.requests, args["load"], "load")
        if _given(args, "platform"):
            game_args["platform"] = self._space_check(space_args.platform_ref, args["platform"])
        if len(game_args) == 1 or (len(game_args) == 2 and "platform" in game_args):
            raise ArgError("bad_args", "give auto_launch, transitional_requests, load, unload "
                           "and / or launch")
        game_args.update(_surface_arg(args))
        return await self._space_run(protocol.ROCKET_SILO, game_args)

    async def _platform_create(self, args: dict) -> dict:
        planet = args.get("planet")
        if not isinstance(planet, str) or not space_args.NAME_RE.match(planet):
            raise ArgError("bad_args", f"planet must be a space location's name like nauvis, "
                           f"got {planet!r}")
        game_args: dict[str, Any] = {"planet": planet}
        if _given(args, "name"):
            name = args["name"]
            if not isinstance(name, str) or not 1 <= len(name) <= 200:
                raise ArgError("bad_args", "name must be a text of 1 to 200 characters")
            game_args["name"] = name
        return await self._space_run(protocol.PLATFORM_CREATE, game_args)

    async def _platform_schedule(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"platform": self._space_check(space_args.platform_ref,
                                                                   args.get("platform"))}
        if _given(args, "records"):
            game_args["records"] = self._space_check(space_args.records, args["records"])
        if _given(args, "paused"):
            if not isinstance(args["paused"], bool):
                raise ArgError("bad_args", "paused must be true or false")
            game_args["paused"] = args["paused"]
        if _given(args, "go_to"):
            if not _is_int(args["go_to"]) or args["go_to"] < 1:
                raise ArgError("bad_args", f"go_to must be a record number from 1, got "
                               f"{args['go_to']!r}")
            game_args["go_to"] = args["go_to"]
        if len(game_args) == 1:
            raise ArgError("bad_args", "give records, paused and / or go_to")
        return await self._space_run(protocol.PLATFORM_SCHEDULE, game_args)

    async def _platform_requests(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"platform": self._space_check(space_args.platform_ref,
                                                                   args.get("platform"))}
        if _given(args, "requests"):
            game_args["requests"] = self._space_check(space_args.requests, args["requests"])
        if _given(args, "construction_requests"):
            if not isinstance(args["construction_requests"], bool):
                raise ArgError("bad_args", "construction_requests must be true or false")
            game_args["construction_requests"] = args["construction_requests"]
        if len(game_args) == 1:
            raise ArgError("bad_args", "give requests and / or construction_requests")
        return await self._space_run(protocol.PLATFORM_REQUESTS, game_args)

    async def _landing_pad_requests(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if not _given(args, "requests"):
            raise ArgError("bad_args", "requests is required ([{item, count}], [] clears)")
        game_args["requests"] = self._space_check(space_args.requests, args["requests"])
        game_args.update(_surface_arg(args))
        return await self._space_run(protocol.LANDING_PAD_REQUESTS, game_args)

    async def _platform_build(self, args: dict) -> dict:
        return await self._space_run(protocol.PLATFORM_BUILD,
                                     self._space_check(space_args.build, args))

    async def _space_travel(self, args: dict) -> dict:
        silo, drop = args.get("silo"), args.get("drop")
        if drop is not None and not isinstance(drop, bool):
            raise ArgError("bad_args", f"drop must be true or false, got {drop!r}")
        if (silo is None) == (not drop):
            raise ArgError("bad_args", "give silo (a rocket silo's unit_number: ride up) or "
                           "drop: true (from a hub down to the planet), not both")
        if drop:
            if _given(args, "platform"):
                raise ArgError("bad_args", "platform goes with silo (drop leaves the platform "
                               "you are in)")
            return await self._space_run(protocol.DROP_TO_PLANET, {})
        if not _is_int(silo) or silo < 1:
            raise ArgError("bad_args", f"silo must be a rocket silo's unit_number, got {silo!r}")
        game_args: dict[str, Any] = {"unit_number": silo}
        if _given(args, "platform"):
            game_args["platform"] = self._space_check(space_args.platform_ref, args["platform"])
        return await self._space_run(protocol.RIDE_ROCKET, game_args)

    async def _take(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        item = _item(args, "item", required=False)
        count = _transfer_count(args, required=False)
        if item is not None:
            game_args["item"] = item
        if count is not None:
            if item is None:
                raise ArgError("bad_args", "count needs item (which item to take that many of)")
            game_args["count"] = count
        if _given(args, "inventory"):
            inventory = args["inventory"]
            if inventory not in TAKE_INVENTORIES:
                raise ArgError("bad_args", f"inventory must be one of "
                               f"{', '.join(TAKE_INVENTORIES)}, got {inventory!r}")
            game_args["inventory"] = inventory
        return self._action_result(await self.game.run_command(
            protocol.TAKE, game_args, **self._wait_kwargs()))

    async def _service(self, args: dict) -> dict:
        result = self._action_result(await self.game.run_command(
            protocol.SERVICE, _service_args(args), **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "per_target", "remaining")
            remaining = report.get("remaining")
            if isinstance(remaining, list) and len(remaining) > SERVICE_REMAINING_LISTED:
                report["remaining"] = remaining[:SERVICE_REMAINING_LISTED]
                report["remaining_listed"] = SERVICE_REMAINING_LISTED
        return result

    async def _configure(self, args: dict) -> dict:
        game_args: dict[str, Any] = {"unit_number": _unit_number(args)}
        if _given(args, "recipe"):
            recipe = args["recipe"]
            if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
                raise ArgError("bad_args", f"recipe must be a recipe name like "
                               f"\"iron-gear-wheel\" (lowercase, dashes), got {recipe!r}")
            game_args["recipe"] = recipe
        if _given(args, "rotate"):
            rotate = args["rotate"]
            if rotate not in ROTATIONS:
                raise ArgError("bad_args", f"rotate must be cw or ccw, got {rotate!r}")
            game_args["rotate"] = rotate
        if _given(args, "direction"):
            direction = args["direction"]
            if direction not in DIRECTIONS:
                raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                               f"got {direction!r}")
            game_args["direction"] = direction
        if _given(args, "rotate") and _given(args, "direction"):
            raise ArgError("bad_args", "give rotate OR direction, not both")
        if len(game_args) == 1:
            raise ArgError("bad_args", "give recipe (for an assembling machine) and / or rotate "
                           "(cw or ccw) or direction (north, east, south, west)")
        return self._action_result(await self.game.run_command(
            protocol.CONFIGURE, game_args, **self._wait_kwargs()))

    async def _set_research(self, args: dict) -> dict:
        has_tech, has_queue = _given(args, "technology"), _given(args, "queue")
        if has_tech == has_queue:
            raise ArgError("bad_args", "give technology (one name) or queue (a list), not both")
        if has_tech:
            tech = args["technology"]
            if not isinstance(tech, str) or not PROTOTYPE_NAME_RE.match(tech):
                raise ArgError("bad_args", f"technology must be a technology name like "
                               f"\"automation\", got {tech!r}")
            game_args: dict[str, Any] = {"technology": tech}
        else:
            queue = args["queue"]
            if not isinstance(queue, list) or len(queue) > MAX_RESEARCH_QUEUE:
                raise ArgError("bad_args", f"queue must be a list of at most "
                               f"{MAX_RESEARCH_QUEUE} technology names, got {queue!r}")
            for t in queue:
                if not isinstance(t, str) or not PROTOTYPE_NAME_RE.match(t):
                    raise ArgError("bad_args", f"queue must hold technology names like "
                                   f"\"automation\", got {t!r}")
            if len(set(queue)) != len(queue):
                raise ArgError("bad_args", "a technology is in the queue twice")
            game_args = {"queue": queue}
        result = self._action_result(await self.game.run_command(
            protocol.SET_RESEARCH, game_args, **self._wait_kwargs()))
        if isinstance(result.get("report"), dict):
            _lists(result["report"], "queue", "missing", "asked")
        return result

    async def _research(self, args: dict) -> dict:
        tech = None
        if _given(args, "technology"):
            tech = args["technology"]
            if not isinstance(tech, str) or not PROTOTYPE_NAME_RE.match(tech):
                raise ArgError("bad_args", f"technology must be a technology name like "
                               f"\"automation\", got {tech!r}")
        return self._ok(await self.game.research(tech))

    async def _wait(self, args: dict) -> dict:
        has_ticks, has_until = _given(args, "ticks"), _given(args, "until")
        if has_ticks == has_until:
            raise ArgError("bad_args", f"give ticks (1 to {MAX_WAIT_TICKS}; 60 ticks = 1 s) or "
                           "until (one condition), not both")
        if has_ticks:
            if _given(args, "max_ticks"):
                raise ArgError("bad_args", "max_ticks goes with until; with ticks the wait is "
                               "exactly that long")
            ticks = args["ticks"]
            if not _is_int(ticks) or not 1 <= ticks <= MAX_WAIT_TICKS:
                raise ArgError("bad_args", f"ticks must be an integer from 1 to "
                               f"{MAX_WAIT_TICKS} (60 ticks = 1 second), got {ticks!r}")
            shortened = ticks > PLAIN_WAIT_CAP_TICKS
            game_args: dict[str, Any] = {"ticks": min(ticks, PLAIN_WAIT_CAP_TICKS)}
            result = self._action_result(await self.game.run_command(
                protocol.WAIT, game_args, **self._wait_kwargs()))
            if shortened and result.get("status") != "error":
                result = {**result, "asked_ticks": ticks, "note": PLAIN_WAIT_NOTE}
            return result
        else:
            game_args = {"until": _wait_condition(args["until"])}
            if _given(args, "max_ticks"):
                mt = args["max_ticks"]
                if not _is_int(mt) or not 1 <= mt <= MAX_WAIT_TICKS:
                    raise ArgError("bad_args", f"max_ticks must be an integer from 1 to "
                                   f"{MAX_WAIT_TICKS}, got {mt!r}")
                game_args["max_ticks"] = mt
        return self._action_result(await self.game.run_command(
            protocol.WAIT, game_args, **self._wait_kwargs()))

    async def _entity(self, args: dict) -> dict:
        return self._ok(await self.game.entity(
            {**_target_args(args, "e.g. stone-furnace"), **_surface_arg(args)}))

    async def _data(self, args: dict) -> dict:
        if _given(args, "facts"):
            if isinstance(args["facts"], list):  # several topics: each one's facts
                out = {}
                for t in args["facts"]:
                    r = await self._data({"facts": t})
                    out[r["topic"]] = r["facts"]
                return {"status": "ok", "facts": out}
            topic = str(args["facts"]).strip().lower()
            topics = facts_topics()
            if topic not in topics:
                raise ArgError("bad_args", f"facts is one of {', '.join(topics)}")
            return {"status": "ok", "topic": topic, "facts": topics[topic]}
        given = [k for k in DATA_KINDS if _given(args, k)]
        if len(given) != 1:
            raise ArgError("bad_args", "give exactly one of recipe, item, entity, technology")
        name = args[given[0]]
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"{given[0]} must be a name like \"iron-gear-wheel\" "
                           f"(lowercase, dashes), got {name!r}")
        return self._ok(await self.game.data({given[0]: name}))

    def forget_seen(self) -> None:
        """After a context compaction: send every block in full again."""
        self._last_blocks = {}

    def _elide_unchanged(self, name: str, result: dict, keys: tuple | None = None) -> None:
        """A block this session already got, unchanged, becomes UNCHANGED (UNCHANGED_KEYS;
        `keys`: only these)."""
        last = self.__dict__.setdefault("_last_blocks", {})
        for key, tools in UNCHANGED_KEYS.items():
            if keys is not None and key not in keys:
                continue
            if key not in result or (tools is not None and name not in tools):
                continue
            value = result[key]
            same = UNCHANGED_SAME.get(key)
            seen = same(value) if same is not None else value
            if key in last and last[key] == seen:
                result[key] = UNCHANGED
            else:
                last[key] = copy.deepcopy(seen)

    async def _production_drop(self) -> dict | None:
        """The `production_drop` notice: checked once per game minute (drops.DropWatch); a failed
        read keeps the last answer."""
        tick = self.game.last_tick
        if self.run_record is not None and self.game.observation_events and self._drops.due(tick):
            self._drops.next_tick = tick + drops.CHECK_TICKS  # claimed: other sessions skip it
            try:
                names = await self._surface_names()
                per: dict[str, tuple] = {}
                for name in names or [None]:
                    extra = {} if name is None else {"surface": name}
                    reads = []
                    for sec in (60, 600, 3600):
                        r = await self.game.production({"items": drops.PACKS, "seconds": sec,
                                                        **extra})
                        reads.append(r.get("items") or {})
                    per[name or (r.get("surface") or "")] = tuple(reads)
                if names:
                    self._drops.update_surfaces(tick, per)
                else:
                    self._drops.update(tick, *next(iter(per.values())))
                await self._trace_drops()
            except (GameError, RconUnavailable) as e:
                log.debug("production_drop check failed: %s", e)
                self._drops.next_tick = tick + drops.CHECK_TICKS
        return self._drops.notice(tick, self._drops_shown)

    async def _surface_names(self) -> list[str]:
        """The names of the surfaces the force has buildings on (the `surfaces` read), or [] when
        it can't be read or there is one: then the default surface is read."""
        try:
            names = (await self.game.surfaces({"names": True})).get("names") or []
        except (GameError, RconUnavailable, AttributeError) as e:
            log.debug("surfaces read failed: %s", e)
            return []
        names = [n for n in names if isinstance(n, str) and n]
        return names if len(names) > 1 else []

    async def _trace_drops(self) -> None:
        """For the first dropped packs: supply over the pack recipe's item ingredients
        (force-wide), its upstream trace kept as the drop's `cause`."""
        gd = None
        for d in self._drops.current[:drops.MAX_TRACED]:
            try:
                gd = gd or await self.gamedata()
                recipe = gd.recipe_for(d["item"])
                items = [a.name for a in (recipe.ingredients if recipe else ())
                         if a.type == "item"][:SUPPLY_ITEMS]
                if not items:
                    continue
                extra = {"surface": d["surface"]} if d.get("surface") else {}
                c = drops.cause((await self.game.supply({"items": items, **extra})).get("trace"))
                if c:
                    d["cause"] = c
            except (GameError, RconUnavailable, ValueError, KeyError) as e:
                log.debug("production_drop trace for %s failed: %s", d.get("item"), e)

    async def _production(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        for key in ("items", "fluids"):
            if not _given(args, key):
                continue
            names = args[key]
            if not isinstance(names, list) or not 1 <= len(names) <= MAX_PRODUCTION_NAMES:
                raise ArgError("bad_args", f"{key} must be a list of 1 to "
                               f"{MAX_PRODUCTION_NAMES} names, got {names!r}")
            for n in names:
                if not isinstance(n, str) or not PROTOTYPE_NAME_RE.match(n):
                    raise ArgError("bad_args", f"{key} must hold names like \"iron-plate\", "
                                   f"got {n!r}")
            game_args[key] = names
        if not game_args:
            raise ArgError("bad_args", "give items (a list of item names, e.g. [\"iron-plate\"])"
                           " and / or fluids")
        if _given(args, "seconds"):
            sec = args["seconds"]
            if not _is_int(sec) or sec not in PRODUCTION_SECONDS:
                raise ArgError("bad_args", f"seconds must be 60, 600 or 3600, got {sec!r}")
            game_args["seconds"] = sec
        game_args.update(_surface_arg(args))
        return self._ok(await self.game.production(game_args))

    async def _trace(self, args: dict) -> dict:
        item = args.get("item")
        if not isinstance(item, str) or not PROTOTYPE_NAME_RE.match(item):
            raise ArgError("bad_args", "item must be an item name, e.g. \"iron-gear-wheel\"")
        game_args: dict[str, Any] = {"item": item}
        if _given(args, "x") or _given(args, "y"):
            game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        for key, top in (("radius", TRACE_RADIUS), ("depth", TRACE_DEPTH)):
            if _given(args, key):
                v = args[key]
                if not _is_int(v) or not 1 <= v <= top:
                    raise ArgError("bad_args", f"{key} must be an integer from 1 to {top}, "
                                   f"got {v!r}")
                game_args[key] = v
        return self._ok(await self.game.trace(game_args))

    async def _stock(self, args: dict) -> dict:
        items = args.get("items")
        if (not isinstance(items, list) or not 1 <= len(items) <= STOCK_ITEMS
                or not all(isinstance(n, str) and PROTOTYPE_NAME_RE.match(n) for n in items)):
            raise ArgError("bad_args", f"items must be a list of 1 to {STOCK_ITEMS} item names, "
                           "e.g. [\"stone\", \"coal\"]")
        game_args: dict[str, Any] = {"items": items}
        if _given(args, "nearest"):
            n = args["nearest"]
            if not _is_int(n) or not 1 <= n <= STOCK_NEAREST:
                raise ArgError("bad_args", f"nearest must be an integer from 1 to "
                               f"{STOCK_NEAREST}, got {n!r}")
            game_args["nearest"] = n
        return self._ok(await self.game.stock(game_args))

    async def _spm(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "seconds"):
            sec = args["seconds"]
            if not _is_int(sec) or not 60 <= sec <= 600:
                raise ArgError("bad_args", f"seconds must be 60 to 600, got {sec!r}")
            game_args["seconds"] = sec
        return self._ok(await self.game.spm(game_args))

    async def _area_status(self, args: dict) -> dict:
        corners = [k for k in ("x1", "y1", "x2", "y2") if _given(args, k)]
        if not corners:
            return await self._overview(args)
        if len(corners) < 4:
            raise ArgError("bad_args", "give all of x1, y1, x2, y2 for an area, or none for "
                           "the whole factory's overview")
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_AREA_SIDE or area["y2"] - area["y1"] > MAX_AREA_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_AREA_SIDE} tiles per side: "
                           "split it")
        area.update(_surface_arg(args))
        return shaping.brief_area_status(self._ok(await self.game.area_status(area)))

    async def _overview(self, args: dict) -> dict:
        """area_status with no area (overview.py): the factory's modules, power, research and
        alerts in a few lines."""
        if args.get("surface") == ALL_SURFACES:
            return await self._overview_all()
        surface = _surface_arg(args)
        reply = self._ok(await self.game.overview(surface))
        gd, records = None, []
        if self.run_record is not None:
            with contextlib.suppress(Exception):  # rates and plan names are extras
                gd = await self.gamedata()
            with contextlib.suppress(Exception):
                store = self._store()
                records = [store.load(n) for n in store.names()]
        power = research = None
        with contextlib.suppress(GameError, RconUnavailable):
            power = await self.game.power(surface=surface.get("surface"))
        rating = None
        with contextlib.suppress(GameError, RconUnavailable):
            rating = await self.game.defence_rating()
        with contextlib.suppress(GameError, RconUnavailable):
            research = await self.game.research()
        here = reply.get("surface") or modules_mod.HOME  # the surface the overview read
        regions = overview.region_boxes(  # the planner's named modules there
            modules_mod.on_surface(self._module_list(), here))
        return overview.build(reply, gd, regions + overview.plan_boxes(records, here), power,
                              research, self.watch, self._focus_now())

    async def _all_surface_rows(self) -> tuple[list[dict], dict]:
        """Every `surfaces` row, platforms too (at most ALL_SURFACES_PAGES pages), and what was
        left out ({surfaces_not_read: n})."""
        rows: list[dict] = []
        start: int | None = 1
        for _ in range(ALL_SURFACES_PAGES):
            reply = self._ok(await self.game.surfaces({"platforms": True, "start": start}))
            rows += [r for r in reply.get("surfaces") or [] if isinstance(r, dict)]
            start = reply.get("next_start")
            if not _is_int(start):
                return rows, {}
        total = reply.get("count")
        return rows, ({"surfaces_not_read": total - len(rows)} if _is_int(total) else {})

    async def _overview_all(self) -> dict:
        """area_status {surface: "all"}: one line per surface and the worst modules across
        every surface (overview.build_all); one overview read per surface with buildings."""
        rows, more = await self._all_surface_rows()
        gd, records = None, []
        if self.run_record is not None:
            with contextlib.suppress(Exception):
                gd = await self.gamedata()
            with contextlib.suppress(Exception):
                store = self._store()
                records = [store.load(n) for n in store.names()]
        mods = self._module_list() if self.run_record is not None else []
        out = []
        for row in rows:
            name = row.get("surface")
            groups: list[dict] = []
            if row.get("buildings"):
                with contextlib.suppress(GameError, RconUnavailable):
                    reply = await self.game.overview({"surface": name})
                    groups = [g for g in reply.get("groups") or [] if isinstance(g, dict)]
            boxes = overview.region_boxes(modules_mod.on_surface(mods, name)) + \
                overview.plan_boxes(records, name)
            out.append((row, groups, boxes))
        research = None
        with contextlib.suppress(GameError, RconUnavailable):
            research = await self.game.research()
        result = overview.build_all(out, gd, research, self.watch, more)
        result["tick"] = self.game.last_tick
        return result

    async def _supply(self, args: dict) -> dict:
        game_args: dict = {}
        if _given(args, "items"):
            items = args["items"]
            if (not isinstance(items, list) or not items or len(items) > SUPPLY_ITEMS
                    or not all(isinstance(n, str) and n for n in items)):
                raise ArgError("bad_args", f"items must be a list of 1 to {SUPPLY_ITEMS} item "
                               "names")
            game_args["items"] = items
        corners = [k for k in ("x1", "y1", "x2", "y2") if _given(args, k)]
        if corners:
            if len(corners) != 4:
                raise ArgError("bad_args", "give all of x1, y1, x2, y2, or none (the whole "
                               "force)")
            area = {k: _number(args, k) for k in corners}
            if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
                raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1")
            if area["x2"] - area["x1"] > MAX_AREA_SIDE or area["y2"] - area["y1"] > MAX_AREA_SIDE:
                raise ArgError("bad_args", f"the area is at most {MAX_AREA_SIDE} tiles per "
                               "side: split it")
            game_args.update(area)
        game_args.update(_surface_arg(args))
        try:
            return self._ok(await self.game.supply(game_args))
        except GameError as e:
            if e.code == "bad_args" and "unknown item " in e.detail:
                raise ArgError("bad_args", f"{e.detail} (supply tracks solid items only; for "
                               "fluids, use trace)") from None
            raise

    async def _bottlenecks(self, args: dict) -> dict:
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_AREA_SIDE or area["y2"] - area["y1"] > MAX_AREA_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_AREA_SIDE} tiles per side: "
                           "split it")
        area.update(_surface_arg(args))
        return self._ok(await self.game.bottlenecks(area))

    async def _efficiency(self, args: dict) -> dict:
        area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 (x1, y1 "
                           "is the area's top-left corner)")
        if area["x2"] - area["x1"] > MAX_AREA_SIDE or area["y2"] - area["y1"] > MAX_AREA_SIDE:
            raise ArgError("bad_args", f"the area is at most {MAX_AREA_SIDE} tiles per side: "
                           "split it")
        game_args = dict(area)
        game_args.update(_surface_arg(args))
        if args.get("seconds") is not None:
            game_args["seconds"] = _number(args, "seconds")
            if game_args["seconds"] < 1:
                raise ArgError("bad_args", "seconds must be at least 1")
        reply = await self.game.efficiency(game_args)
        return self._ok({"area": reply.get("area", area), "tick": reply.get("tick"),
                         **plan_efficiency.analyse(reply)})

    async def _power(self, args: dict) -> dict:
        unit = None
        if _given(args, "unit_number"):
            unit = args["unit_number"]
            if not _is_int(unit) or unit <= 0:
                raise ArgError("bad_args", f"unit_number must be a positive integer (one of your "
                               f"poles), got {unit!r}")
        if args.get("surface") == ALL_SURFACES and unit is None:
            rows, more = await self._all_surface_rows()
            return {"status": "ok", "surfaces": [overview.power_surface_line(r) for r in rows],
                    **more, "tick": self.game.last_tick}
        return self._ok(await self.game.power(unit, _surface_arg(args).get("surface")))

    async def _pollution(self, args: dict) -> dict:
        radius = None
        if _given(args, "radius"):
            radius = args["radius"]
            if not _is_int(radius) or not 1 <= radius <= MAX_POLLUTION_RADIUS:
                raise ArgError("bad_args", f"radius must be an integer from 1 to "
                               f"{MAX_POLLUTION_RADIUS}, got {radius!r}")
        return self._ok(await self.game.pollution(radius))

    async def _map(self, args: dict) -> dict:
        if _given(args, "ore_tiles"):
            return await self._ore_tiles(args)
        game_args: dict[str, Any] = {}
        corners = [k for k in ("x1", "y1", "x2", "y2") if _given(args, k)]
        if corners:
            if len(corners) != 4:
                raise ArgError("bad_args", "an area needs all of x1, y1, x2, y2")
            if _given(args, "radius"):
                raise ArgError("bad_args", "give an area (x1, y1, x2, y2) or a radius, not both")
            area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
            if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
                raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1")
            if area["x2"] - area["x1"] > MAX_MAP_SIDE or area["y2"] - area["y1"] > MAX_MAP_SIDE:
                raise ArgError("bad_args", f"the area is at most {MAX_MAP_SIDE} tiles per side")
            game_args.update(area)
        elif _given(args, "radius"):
            r = args["radius"]
            if not _is_number(r) or not 0 < r <= MAX_MAP_SIDE // 2:
                raise ArgError("bad_args", f"radius must be a number from 1 to "
                               f"{MAX_MAP_SIDE // 2}, got {r!r}")
            game_args["radius"] = r
            if _given(args, "x") or _given(args, "y"):
                game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        elif _given(args, "x") or _given(args, "y"):
            raise ArgError("bad_args", "x and y go with radius (the circle's centre)")
        if _given(args, "types"):
            types = args["types"]
            if not isinstance(types, list) or not types or any(t not in MAP_TYPES
                                                                for t in types):
                hint = (" (water is in overview/route/can_place, not map.types)"
                        if isinstance(types, list) and "water" in types else "")
                raise ArgError("bad_args", f"types must be a list of {', '.join(MAP_TYPES)}, "
                               f"got {types!r}{hint}")
            game_args["types"] = list(dict.fromkeys(types))
        if _given(args, "page"):
            page = args["page"]
            if not _is_int(page) or not 1 <= page <= MAX_MAP_PAGE:
                raise ArgError("bad_args", f"page must be an integer from 1, got {page!r}")
            game_args["page"] = page
        if _given(args, "resource"):
            res = args["resource"]
            if not isinstance(res, str) or not PROTOTYPE_NAME_RE.match(res):
                raise ArgError("bad_args", f"resource must be a resource name like "
                               f"\"iron-ore\", got {res!r}")
            game_args["resource"] = res
        game_args.update(_surface_arg(args))
        return self._ok(await self.game.map(game_args))

    async def _ore_tiles(self, args: dict) -> dict:
        """map {ore_tiles: {resource, x1, y1, x2, y2}}: one resource's tiles in a charted area
        (ap_ore_tiles), alone: no other argument of map goes with it."""
        others = sorted(k for k in args if k != "ore_tiles" and args[k] is not None)
        if others:
            raise ArgError("bad_args", f"ore_tiles goes alone (not with {', '.join(others)}): "
                           "put the area inside it")
        o = args["ore_tiles"]
        keys = {"resource", "x1", "y1", "x2", "y2"}
        if not isinstance(o, dict) or set(o) != keys:
            raise ArgError("bad_args", f"ore_tiles must be {{resource, x1, y1, x2, y2}} (a "
                           f"resource name and an area in whole tiles), got {o!r}")
        res = o["resource"]
        if not isinstance(res, str) or not PROTOTYPE_NAME_RE.match(res):
            raise ArgError("bad_args", f"ore_tiles.resource must be a resource name like "
                           f"\"iron-ore\", got {res!r}")
        area = {}
        for k in ("x1", "y1", "x2", "y2"):
            v = o[k]
            if not _is_number(v) or not float(v).is_integer():
                raise ArgError("bad_args", f"ore_tiles.{k} must be a whole number (a tile "
                               f"edge), got {v!r}")
            area[k] = int(v)
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "ore_tiles: x2 must be greater than x1 and y2 greater "
                           "than y1")
        if area["x2"] - area["x1"] > MAX_ORE_SIDE or area["y2"] - area["y1"] > MAX_ORE_SIDE:
            raise ArgError("bad_args", f"ore_tiles: the area is at most {MAX_ORE_SIDE} tiles "
                           "per side: ask for it in parts")
        return self._ok(await self.game.ore_tiles({"resource": res, **area}))

    async def _can_place(self, args: dict) -> dict:
        name = args.get("name")
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"name must be an entity name like "
                           f"\"electric-mining-drill\", got {name!r}")
        game_args: dict[str, Any] = {"name": name}
        if _given(args, "direction"):
            if args["direction"] not in DIRECTIONS16:
                raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)} "
                               f"(rails, rail signals and rolling stock: any of the 16), got "
                               f"{args['direction']!r}")
            game_args["direction"] = args["direction"]
        pos = args.get("positions")
        if not isinstance(pos, list) or not 1 <= len(pos) <= MAX_CAN_PLACE:
            raise ArgError("bad_args", f"positions must be a list of 1 to {MAX_CAN_PLACE} [x, y] "
                           f"pairs, got {pos!r}"[:300])
        for i, xy in enumerate(pos, 1):
            if not isinstance(xy, list) or len(xy) != 2 or not all(_is_number(v) for v in xy):
                raise ArgError("bad_args", f"positions[{i}] must be [x, y] (two numbers), got "
                               f"{xy!r}")
        game_args["positions"] = pos
        return shaping.brief_can_place(self._ok(await self.game.can_place(game_args)))

    # -------------------------------------------------------------- ghosts and deconstruction

    async def _place_ghost(self, args: dict) -> dict:
        name = args.get("name")
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"name must be an entity name like \"assembling-machine-2\" "
                           f"(lowercase, dashes), got {name!r}")
        game_args: dict[str, Any] = {"name": name, "x": _number(args, "x"),
                                     "y": _number(args, "y")}
        if _given(args, "direction"):
            if args["direction"] not in DIRECTIONS:
                raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                               f"got {args['direction']!r}")
            game_args["direction"] = args["direction"]
        if _given(args, "recipe"):
            recipe = args["recipe"]
            if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
                raise ArgError("bad_args", f"recipe must be a recipe name, got {recipe!r}")
            game_args["recipe"] = recipe
        game_args.update(_surface_arg(args))
        return self._action_result(await self.game.run_command(
            protocol.PLACE_GHOST, game_args, **self._wait_kwargs()))

    @staticmethod
    def _ghost_selector(args: dict, kinds: bool) -> dict[str, Any]:
        """An area {x1, y1, x2, y2}, one entity's unit_number, or a point {x, y} (one tree or
        rock); kinds (deconstruct_mark / cancel_mark): any of buildings, trees, rocks."""
        out: dict[str, Any] = {}
        if _given(args, "unit_number"):
            out["unit_number"] = _unit_number(args)
        elif any(_given(args, k) for k in ("x1", "y1", "x2", "y2")):
            area = {k: _number(args, k) for k in ("x1", "y1", "x2", "y2")}
            if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
                raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1 "
                               "(x1, y1 is the area's top-left corner)")
            if area["x2"] - area["x1"] > MAX_GHOST_SIDE or area["y2"] - area["y1"] > MAX_GHOST_SIDE:
                raise ArgError("bad_args", f"the area is at most {MAX_GHOST_SIDE} tiles per "
                               "side: split it")
            out.update(area)
        elif kinds and (_given(args, "x") or _given(args, "y")):
            out.update({"x": _number(args, "x"), "y": _number(args, "y")})
        else:
            raise ArgError("bad_args", "give an area (x1, y1, x2, y2)" + (
                ", a unit_number, or a point (x, y)" if kinds else ""))
        if kinds and _given(args, "kinds"):
            k = args["kinds"]
            if not isinstance(k, list) or not k or any(
                    v not in ("buildings", "trees", "rocks") for v in k):
                raise ArgError("bad_args", f"kinds must be a list of buildings, trees, rocks, "
                               f"got {k!r}")
            out["kinds"] = k
        out.update(_surface_arg(args))
        return out

    async def _deconstruct_mark(self, args: dict) -> dict:
        return self._action_result(await self.game.run_command(
            protocol.DECONSTRUCT_MARK, self._ghost_selector(args, True), **self._wait_kwargs()))

    async def _cancel_mark(self, args: dict) -> dict:
        return self._action_result(await self.game.run_command(
            protocol.CANCEL_MARK, self._ghost_selector(args, True), **self._wait_kwargs()))

    async def _cancel_ghosts(self, args: dict) -> dict:
        sel = self._ghost_selector(args, False)
        if "unit_number" in sel:
            raise ArgError("bad_args", "cancel_ghosts takes an area")
        return self._action_result(await self.game.run_command(
            protocol.CANCEL_GHOSTS, sel, **self._wait_kwargs()))

    async def _surfaces(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        if _given(args, "platforms"):
            if not isinstance(args["platforms"], bool):
                raise ArgError("bad_args", f"platforms must be true or false, got "
                               f"{args['platforms']!r}")
            game_args["platforms"] = args["platforms"]
        if _given(args, "start"):
            if not _is_int(args["start"]) or args["start"] < 1:
                raise ArgError("bad_args", f"start must be a positive integer, got "
                               f"{args['start']!r}")
            game_args["start"] = args["start"]
        return self._ok(await self.game.surfaces(game_args))

    async def _network(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        modes = [k for k in ("logistics", "targets", "ready") if _given(args, k)
                 and args[k] is not False]
        if modes:
            if len(modes) > 1:
                raise ArgError("bad_args", "give one of logistics, targets, ready")
            if any(_given(args, k) for k in ("x", "y", "radius")):
                raise ArgError("bad_args", f"{modes[0]} reads the whole surface: no x, y, radius")
            mode = modes[0]
            if mode == "targets":
                game_args["targets"] = _targets(args["targets"])
            elif args[mode] is not True:
                raise ArgError("bad_args", f"{mode} must be true")
            else:
                game_args[mode] = True
            game_args.update(_surface_arg(args))
            return self._ok(await self.game.network(game_args))
        if _given(args, "x") or _given(args, "y"):
            game_args["x"], game_args["y"] = _number(args, "x"), _number(args, "y")
        if _given(args, "radius"):
            r = args["radius"]
            if not _is_number(r) or not 0 < r <= MAX_NETWORK_RADIUS:
                raise ArgError("bad_args", f"radius must be a number from 0 to "
                               f"{MAX_NETWORK_RADIUS}, got {r!r}")
            if "x" not in game_args:
                raise ArgError("bad_args", "radius goes with x and y")
            game_args["radius"] = r
        game_args.update(_surface_arg(args))
        return self._ok(await self.game.network(game_args))

    async def _with_death(self, result: dict) -> dict:
        """An action ended because the character died: add the death state (observe_self while
        dead) and what a player does next, as facts."""
        try:
            me = await self.game.observe_self()
        except (GameError, RconUnavailable):
            me = {}
        dead = me.get("dead") if isinstance(me, dict) else None
        if isinstance(dead, dict):
            result["dead"] = dead
        result["note"] = (
            "Your character died. The game respawns you at the respawn point after "
            "ticks_to_respawn game ticks; game time passes only while an action runs, so wait "
            "(ticks, or until {\"respawned\": true}). Your corpse stays where you died and holds "
            "the items you carried: walk to it and mine it (name character-corpse) to get them "
            "back. observe_self lists your corpses (position and items).")
        return result

    async def _finished(self, args: dict) -> dict:
        recipe = args.get("recipe")
        if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
            raise ArgError("bad_args", f"recipe must be a recipe name like "
                           f"\"automation-science-pack\", got {recipe!r}")
        result = self._ok(await self.game.finished(recipe))
        machines = result.get("machines")
        if isinstance(machines, list) and len(machines) > FINISHED_LISTED:
            result.setdefault("machines_total", len(machines))
            del machines[FINISHED_LISTED:]
        return result

    def _current_command(self) -> str:
        if self.game.current_command_id is None:
            raise ArgError("no_command", "no command has been started in this run")
        return self.game.current_command_id

    def _planner_wake(self, attacks0: int) -> str | None:
        """Why continue_command stops waiting for a sub-session early: an alert its specialist
        could not fix (area_alerts, in this result), or attacks since the wait began."""
        if self.watch is not None and self.watch.for_planner:
            return "an alert for you: see area_alerts"
        d = self.delegation
        n = d.attack_events() - attacks0 if d is not None else 0
        if n > 0:
            return f"attacks: {n} attacked / destroyed events since you began waiting"
        return None

    async def _delegate(self, args: dict) -> dict:
        d = self.delegation
        assert d is not None
        if d.busy:
            raise ArgError("delegation_running", "an executor is already working: "
                           "continue_command waits for its report, cancel stops it")
        task, done_when = args.get("task"), args.get("done_when")
        if not isinstance(task, str) or not task.strip() \
                or len(task) > delegate.MAX_TASK_CHARS:
            raise ArgError("bad_args", f"task must be a string of 1 to {delegate.MAX_TASK_CHARS} "
                           "characters")
        if not isinstance(done_when, str) or not done_when.strip() \
                or len(done_when) > delegate.MAX_DONE_CHARS:
            raise ArgError("bad_args", f"done_when must be a string of 1 to "
                           f"{delegate.MAX_DONE_CHARS} characters")
        calls = args.get("max_calls")
        if calls is None:
            calls = delegate.DEFAULT_CALLS
        if not _is_int(calls) or not 1 <= calls <= delegate.MAX_CALLS:
            raise ArgError("bad_args", f"max_calls must be an integer from 1 to "
                           f"{delegate.MAX_CALLS}, got {calls!r}")
        first = await self._defence_first(task)
        if first is not None:
            return first
        notes = args.get("notes")
        if notes is not None and (not isinstance(notes, str)
                                  or len(notes) > delegate.MAX_NOTES_CHARS):
            raise ArgError("bad_args", f"notes must be a string of at most "
                           f"{delegate.MAX_NOTES_CHARS} characters")
        asked = calls
        calls = max(calls, d.min_calls)  # a cheap executor's calls cost little; too few fail
        self.thinking_since, self._thinking_sent = None, None
        try:
            out = await d.start(task, done_when, calls, notes)
            if calls != asked and isinstance(out, dict):
                out["max_calls"] = calls
                out["max_calls_asked"] = asked
            return out
        finally:
            self.thinking_since = self._clock()

    async def _specialist(self, args: dict) -> dict:
        d = self.delegation
        assert d is not None
        if d.busy:
            raise ArgError("delegation_running", f"the {d.who} is already working: "
                           "continue_command waits for its report, cancel stops it")
        area = args.get("area")
        on = tuple(self.app_settings.specialists)
        if area == "defense":
            area = "defence"
        if area not in on:
            raise ArgError("bad_args", f"area must be one of: {', '.join(on)}, got {area!r}")
        task = args.get("task")
        if not isinstance(task, str) or not task.strip() \
                or len(task) > delegate.MAX_TASK_CHARS:
            raise ArgError("bad_args", f"task must be a string of 1 to {delegate.MAX_TASK_CHARS} "
                           "characters")
        if area != "defence":
            # power runs what makes the ammo: an open defence need does not hold it back
            first = await self._defence_first(None if area == "power" else task)
            if first is not None:
                return first
        module = self._task_module(area, args.get("module"), task)
        if self.watch is not None:
            self.watch.handed_over(modules_mod.slot(area, module.name if module else None))
        done_when = args.get("done_when")
        if done_when is None:
            done_when = areas.ALERT_DONE[area]
        if not isinstance(done_when, str) or not done_when.strip() \
                or len(done_when) > delegate.MAX_DONE_CHARS:
            raise ArgError("bad_args", f"done_when must be a string of 1 to "
                           f"{delegate.MAX_DONE_CHARS} characters")
        calls = args.get("max_calls")
        if calls is None:
            calls = areas.DEFAULT_CALLS
        if not _is_int(calls) or not 1 <= calls <= delegate.MAX_CALLS:
            raise ArgError("bad_args", f"max_calls must be an integer from 1 to "
                           f"{delegate.MAX_CALLS}, got {calls!r}")
        calls = max(calls, d.min_calls, self.app_settings.specialist_calls)  # a floor: build jobs
        return await self._run_specialist(area, task, done_when, calls, module=module)

    def _task_module(self, area: str, name: Any, task: str) -> modules_mod.Module | None:
        """The supply module a `specialist` task goes to: the one named, else the one holding
        every position the task names; None: the whole map."""
        if name is None or name == "":
            if area != "supply" or "modules" not in self._handlers:
                return None
            return modules_mod.module_for_text(self._module_list(), task)
        if area != "supply" or "modules" not in self._handlers:
            raise ArgError("bad_args", "module is for supply tasks only")
        found = modules_mod.find(self._module_list(), name)
        if found is None:
            known = ", ".join(m.name for m in self._module_list()) or "none yet (see `modules`)"
            raise ArgError("bad_args", f"no module named {name!r}; modules: {known}")
        return found

    def _module_list(self) -> list[modules_mod.Module]:
        """The game's modules (modules.json), re-read when the file changed."""
        path = self.run_record.modules_path
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return []
        cached = getattr(self, "_modules_cache", None)
        if cached is None or cached[0] != stamp:
            cached = (stamp, modules_mod.load(path))
            self._modules_cache = cached
        return cached[1]

    async def _modules(self, args: dict) -> dict:
        """List, add or replace, or delete the game's modules (modules.py)."""
        mods = list(self._module_list())
        name = args.get("name")
        if name is None:
            if any(args.get(k) is not None for k in ("box", "makes", "takes", "delete",
                                                     "surface")):
                raise ArgError("bad_args", "name the module")
            return {"status": "ok", "modules": [m.to_dict() for m in mods]}
        path = self.run_record.modules_path
        if args.get("delete"):
            if modules_mod.find(mods, name) is None:
                raise ArgError("bad_args", f"no module named {name!r}")
            modules_mod.save(path, [m for m in mods if m.name != name])
            self.run_record.timeline.record("modules", op="delete", name=name)
            return {"status": "ok", "deleted": name, "modules": len(mods) - 1}
        surface = args.get("surface")
        if surface is None:  # the module it replaces keeps its surface; a new one is yours
            old = modules_mod.find(mods, name)
            surface = old.surface if old is not None else await self._my_surface()
        try:
            m = modules_mod.make(name, args.get("box"), args.get("makes"), args.get("takes"),
                                 surface)
            mods, replaced = modules_mod.put(mods, m)
        except modules_mod.ModuleError as e:
            raise ArgError("bad_args", str(e)) from None
        modules_mod.save(path, mods)
        self.run_record.timeline.record("modules", op="set", **m.to_dict())
        out = {"status": "ok", "module": m.to_dict(), "replaced": replaced}
        over = modules_mod.overlaps(mods, m)
        if over:
            out["overlaps"] = over  # allowed: a position goes to the smallest box holding it
        return out

    async def _my_surface(self) -> str:
        """The character's surface (observe_self names it when it is not Nauvis)."""
        try:
            me = await self.game.observe_self()
        except (GameError, RconUnavailable):
            return modules_mod.HOME
        s = me.get("surface") if isinstance(me, dict) else None
        return s if isinstance(s, str) and s else modules_mod.HOME

    def _module_defaults(self, name: str, args: dict) -> tuple[dict, str | None]:
        """A module session's read with no area or position reads the module's box (MODULE_AREA_TOOLS:
        the box; trace: from its centre; scan: its centre, a radius covering it). Explicit
        coordinates are kept. Returns (args, what was read by default or None)."""
        m = self.module
        assert m is not None
        if name in MODULE_AREA_TOOLS and not any(_given(args, k) for k in AREA_KEYS):
            return {**args, **m.box}, f"module {m.name}'s box"
        if name in ("trace", "scan") and not (_given(args, "x") or _given(args, "y")):
            cx, cy = m.centre
            out = {**args, "x": cx, "y": cy}
            if name == "scan" and not _given(args, "radius"):
                out["radius"] = max(1, min(MAX_SCAN_RADIUS, m.radius))
            return out, f"around module {m.name}'s centre"
        return args, None

    # -------------------------------------------------------------- focus and sweep (focus.py)

    def _focus_now(self) -> focus_mod.Focus | None:
        """The planner's focus (focus.json), re-read when the file changed; None: none."""
        if self.run_record is None:
            return None
        path = self.run_record.focus_path
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        cached = getattr(self, "_focus_cache", None)
        if cached is None or cached[0] != stamp:
            cached = (stamp, focus_mod.load(path))
            self._focus_cache = cached
        return cached[1]

    def _hold(self, event: dict) -> None:
        """An alert held outside the focus: the run's digest keeps it for the next sweep."""
        if self._news is not None:
            self._news.hold(event)

    async def _focus_defaults(self, name: str, args: dict) -> tuple[dict, str | None]:
        """map with no area, radius or centre reads the focus circle; scan with no x, y reads
        around the focus centre while the character stands outside the focus (inside it, around
        the character, as before). Another surface asked for, or no focus: as given."""
        f = self._focus_now()
        if f is None or (_given(args, "surface") and not f.on(args.get("surface"))):
            return args, None
        if name == "map":
            if any(_given(args, k) for k in ("ore_tiles", "radius", "x", "y") + AREA_KEYS):
                return args, None
            return ({**args, "x": f.x, "y": f.y, "radius": f.radius, "surface": f.surface},
                    f"the focus circle {f.where()}: give a radius or an area to read elsewhere")
        if name == "scan" and not (_given(args, "x") or _given(args, "y")):
            try:
                me = await self.game.observe_self()
            except (GameError, RconUnavailable):
                return args, None
            pos = me.get("position") if isinstance(me, dict) else None
            if isinstance(pos, dict) and f.on(me.get("surface")) and _is_number(pos.get("x")) \
                    and _is_number(pos.get("y")) and f.contains(pos["x"], pos["y"],
                                                                focus_mod.MARGIN):
                return args, None
            out = {**args, "x": f.x, "y": f.y, "surface": f.surface}
            if not _given(args, "radius"):
                out["radius"] = max(1, min(MAX_SCAN_RADIUS, f.radius))
            return out, (f"around the focus centre {f.where()} (you stand outside the focus): "
                         "give x, y to scan elsewhere")
        return args, None

    async def _focus(self, args: dict) -> dict:
        """Show, set or clear the planner's focus; sweep on clear or when asked (focus.py)."""
        path = self.run_record.focus_path
        cur = self._focus_now()
        setting = any(_given(args, k) for k in ("x", "y", "radius", "purpose", "done_when"))
        clear, sweep = bool(args.get("clear")), bool(args.get("sweep"))
        if setting and clear:
            raise ArgError("bad_args", "set a focus (x, y, purpose, done_when) or clear it, "
                           "not both")
        out: dict[str, Any] = {"status": "ok"}
        if setting:
            try:
                f = focus_mod.make(args.get("x"), args.get("y"), args.get("radius"),
                                   args.get("surface") or await self._my_surface(),
                                   args.get("purpose"), args.get("done_when"),
                                   self.game.last_tick)
            except focus_mod.FocusError as e:
                raise ArgError("bad_args", str(e)) from None
            focus_mod.save(path, f)
            self.run_record.timeline.record("focus", op="set", replaced=cur is not None,
                                            **f.to_dict())
            out["focus"] = f.to_dict()
            if cur is not None:
                out["replaced"] = f"{cur.where()}: {cur.purpose}"
            if sweep_mod.load(self.run_record.sweeps_path).get("tick") is None:
                # the first focus of this game: the periodic sweep counts from here
                sweep_mod.save(self.run_record.sweeps_path, {"tick": self.game.last_tick})
        elif clear:
            if cur is None:
                raise ArgError("bad_args", "no focus is set")
            focus_mod.save(path, None)
            self.run_record.timeline.record("focus", op="clear", **cur.to_dict())
            out["cleared"] = f"{cur.where()}: {cur.purpose}"
            sweep = True
        elif _given(args, "surface"):
            raise ArgError("bad_args", "surface goes with x, y, purpose and done_when")
        elif not sweep:
            if cur is None:
                return {**out, "focus": None,
                        "note": "no focus: set one with x, y, purpose and done_when"}
            out["focus"] = cur.to_dict()
            if _is_int(cur.set_tick) and self.game.last_tick is not None:
                out["set_minutes_ago"] = round((self.game.last_tick - cur.set_tick) / 3600)
        if sweep:
            out["sweep"] = await self._sweep("focus cleared" if clear else "asked")
        return out

    async def _sweep(self, reason: str) -> dict:
        """A sweep of the base (sweep.py) from the overview, spm and power reads and the run's
        digest; its state is kept for the next one and it is logged on the timeline."""
        f = self._focus_now()
        surface = {"surface": f.surface} if f is not None else {}
        reply = spm = power = gd = None
        records: list = []
        with contextlib.suppress(GameError, RconUnavailable):
            reply = await self.game.overview(surface)
        with contextlib.suppress(GameError, RconUnavailable):
            spm = await self.game.spm({})
        with contextlib.suppress(GameError, RconUnavailable):
            power = await self.game.power(surface=surface.get("surface"))
        rating = ready = None
        with contextlib.suppress(GameError, RconUnavailable):
            rating = await self.game.defence_rating()
        with contextlib.suppress(GameError, RconUnavailable):
            ready = await self.game.network({"ready": True, **surface})
        with contextlib.suppress(Exception):  # names and rates are extras
            gd = await self.gamedata()
        with contextlib.suppress(Exception):
            store = self._store()
            records = [store.load(n) for n in store.names()]
        here = (reply or {}).get("surface") or modules_mod.HOME
        plans = overview.region_boxes(modules_mod.on_surface(self._module_list(), here)) + \
            overview.plan_boxes(records, here)
        held, tally, destroyed = self._news.take_sweep() if self._news is not None else (
            [], collections_counter(), collections_counter())
        state = sweep_mod.load(self.run_record.sweeps_path)
        out, new_state = sweep_mod.build(
            reason=reason, tick=self.game.last_tick, overview_reply=reply, spm=spm, power=power,
            held=held, tally=tally, destroyed=destroyed, state=state, gd=gd, plans=plans,
            focus=f, rating=rating, logistics=ready)
        sweep_mod.save(self.run_record.sweeps_path, new_state)
        self.run_record.timeline.record("sweep", why=reason, sweep=out, held=len(held))
        return out

    async def _sweep_if_due(self) -> dict | None:
        """The periodic sweep (sweep.SWEEP_TICKS of game time since the last), while the planner
        uses focus: a focus is set, or this game had a sweep."""
        state = sweep_mod.load(self.run_record.sweeps_path)
        if not state and self._focus_now() is None:
            return None
        if state.get("tick") is None and self.game.last_tick is not None:
            sweep_mod.save(self.run_record.sweeps_path, {**state, "tick": self.game.last_tick})
            return None  # the clock starts here
        if not sweep_mod.due(state, self.game.last_tick):
            return None
        return await self._sweep(f"{sweep_mod.SWEEP_TICKS // 3600} game minutes")

    async def _look(self, args: dict) -> dict:
        """A factual question answered by a short read-only session (delegate.LOOK_TOOLS)."""
        d = self.delegation
        assert d is not None
        if d.busy:
            raise ArgError("delegation_running", f"the {d.who} is already working: "
                           "continue_command waits for its report, cancel stops it")
        q = args.get("question")
        if not isinstance(q, str) or not q.strip() or len(q) > delegate.MAX_QUESTION_CHARS:
            raise ArgError("bad_args", f"question must be a string of 1 to "
                           f"{delegate.MAX_QUESTION_CHARS} characters")
        calls = args.get("max_calls")
        if calls is None:
            calls = delegate.LOOK_DEFAULT_CALLS
        if not _is_int(calls) or not 1 <= calls <= delegate.LOOK_MAX_CALLS:
            raise ArgError("bad_args", f"max_calls must be an integer from 1 to "
                           f"{delegate.LOOK_MAX_CALLS}, got {calls!r}")
        self.thinking_since, self._thinking_sent = None, None
        try:
            return look_result(await d.start(q, "the question is answered", calls, None,
                                             brief=delegate.look_brief(q, calls), look=True))
        finally:
            self.thinking_since = self._clock()

    async def _run_specialist(self, area: str, task: str, done_when: str, calls: int,
                              wait_s: float | None = None,
                              module: modules_mod.Module | None = None) -> dict:
        d = self.delegation
        assert d is not None
        brief = areas.brief_text(area, task, done_when, calls,
                                 self.run_record.area_notes_read(
                                     area, module.name if module else None), module=module)
        self.thinking_since, self._thinking_sent = None, None
        try:
            return await d.start(task, done_when, calls, None, area=area, brief=brief,
                                 wait_s=wait_s, module=module)
        finally:
            self.thinking_since = self._clock()

    async def _defence_first(self, task: str | None = "") -> dict | None:
        """Defence first (areas.py): a defence alert is due when the planner delegates other
        work, so the defence specialist runs now instead; or the defence specialist's NEEDS are
        open and `task` takes none of them on. The refused call's result, or None."""
        w = self.watch
        if w is None or "defence" not in w.areas or self.role != "planner":
            return None
        due = w.due()
        if due is None or modules_mod.unslot(due)[0] != "defence":
            open_needs = w.defence_gate(task) if task is not None else []
            if not open_needs:
                return None
            names = ", ".join(n["item"] for n in open_needs)
            return {"status": "blocked", "reason": "defence_need_first",
                    "detail": f"the defence specialist needs {names} before other work: "
                              "delegate that first (name the item in the task), or hand it to "
                              "`specialist` defence",
                    "needs": open_needs}
        woke = await self._wake_specialist(0.0)
        if woke is None:
            return None
        return {"status": "blocked", "reason": "defence_first",
                "detail": "a defence alert was pending, so the defence specialist ran first "
                          "(its report is in `specialist`); call again for your own task",
                "specialist": woke}

    async def _defence_review_if_due(self) -> None:
        """The periodic defence review (areas.REVIEW_TICKS of game time): one rating read; a
        defence_review alert only when something does not hold (areas.review_event)."""
        w = self.watch
        if w is None or "defence" not in w.areas or self.role != "planner":
            return
        tick = self.game.last_tick
        if not _is_int(tick):
            return
        last = getattr(self, "_review_tick", None)
        if last is not None and 0 <= tick - last < areas.REVIEW_TICKS:
            return
        self._review_tick = tick
        try:
            rating = await self.game.defence_rating()
        except (GameError, RconUnavailable):
            return
        ev = areas.review_event(rating)
        if isinstance(rating, dict) and rating.get("spawners_charted"):
            self.run_record.timeline.record("defence_review", woke=ev is not None,
                                            outgunned=rating.get("outgunned"),
                                            marginal=rating.get("marginal"),
                                            nests=len(rating.get("nests_absorbing") or []))
        if ev is not None:
            w.add({"events": [ev]})

    async def _wake_specialist(self, spent_s: float) -> dict | None:
        """An alert's specialist (areas.py), when one is due: its result or `yielded`. It waits
        only what is left of the planner's call's time (spent_s used already)."""
        w = self.watch
        assert w is not None
        while True:
            slot = w.due()
            if slot is None:
                return None
            area, module_name = modules_mod.unslot(slot)
            module = modules_mod.find(self._module_list(), module_name) if module_name else None
            event = w.take(slot)
            if module_name and module is None and event is not None:  # deleted since: whole map
                w.current.pop(slot, None)
                w.current[area] = event
                slot, module_name = area, None
            if area == "research":  # only while nothing is being researched
                try:
                    r = await self.game.research(None)
                except (GameError, RconUnavailable):
                    return None
                if isinstance(r, dict) and r.get("current"):
                    continue
            if event is None:
                continue
            if area in ("supply", "research", "logistics") and "power" in w.areas:
                weak = await self._weak_networks(areas.POWER_FIRST_BELOW)
                if weak:  # power first: keep the alert for later, wake nothing now
                    w.pending.setdefault(slot, event)
                    w.current.pop(slot, None)
                    return None
            task = areas.alert_text(event)
            if area == "supply" and event.get("event") in areas.TRIAGE_EVENTS:
                trace = await self._triage_trace(event)
                need = areas.production_need(trace)
                if need is not None:  # new production: the planner's, no specialist
                    w.production_needed(slot, event, need)
                    self.run_record.timeline.record("specialist_triage", area=area, alert=event,
                                                    needs_production=need,
                                                    **({"module": module_name} if module_name else {}))
                    continue
                if trace is not None:
                    task += areas.trace_text(trace)
            batch = await self._batch_more(area, slot, module, event, task) \
                if area == "supply" else None
            if batch is not None:  # several modules' alerts: one whole-map session for them
                task, slots = batch
                w.batch(area, slots)
                module, module_name = None, None
            self.run_record.timeline.record("specialist_alert", area=area, alert=event,
                                            **({"module": module_name} if module_name else {}),
                                            **({"batch": batch[1]} if batch else {}),
                                            **w.wake_counts())
            calls = max(self.app_settings.specialist_calls, self.delegation.min_calls)
            calls = min(calls, areas.ALERT_CALLS.get(area, calls))
            left = MCP_TOOL_TIMEOUT_S - TIMEOUT_MARGIN_S - spent_s - 10
            done = areas.BATCH_DONE if batch else areas.alert_done(area, event)
            return await self._run_specialist(area, task, done, calls,
                                              wait_s=max(0.0, min(left, self.delegation.yield_s)),
                                              module=module)

    async def _batch_more(self, area: str, slot: str, module: Any, event: dict,
                          task: str) -> tuple[str, list[str]] | None:
        """Other slots of the area due at once (areas.BATCH_MAX in all): their alerts triaged
        like the first; (the batched task, its slots), or None when no other is due."""
        w = self.watch
        assert w is not None
        alerts = [(module, event, task[len(areas.alert_text(event)):])]
        slots = [slot]
        for s in w.due_more(area, slot, areas.BATCH_MAX - 1):
            e = w.take(s)
            if e is None:
                continue
            m_name = modules_mod.unslot(s)[1]
            m = modules_mod.find(self._module_list(), m_name) if m_name else None
            extra = ""
            if e.get("event") in areas.TRIAGE_EVENTS:
                trace = await self._triage_trace(e)
                need = areas.production_need(trace)
                if need is not None:
                    w.production_needed(s, e, need)
                    self.run_record.timeline.record(
                        "specialist_triage", area=area, alert=e, needs_production=need,
                        **({"module": m_name} if m_name else {}))
                    continue
                if trace is not None:
                    extra = areas.trace_text(trace)
            alerts.append((m, e, extra))
            slots.append(s)
        if len(alerts) == 1:
            return None
        return areas.batch_text(alerts), slots

    async def _triage_trace(self, event: dict) -> dict | None:
        """ap_trace of a supply alert's item, near where the alert says (else the character);
        None when it can't be read."""
        args: dict[str, Any] = {"item": event.get("item")}
        at = event.get("at")
        if isinstance(at, dict) and _is_number(at.get("x")) and _is_number(at.get("y")):
            args["x"], args["y"] = at["x"], at["y"]
        try:
            r = await self.game.trace(args)
        except (GameError, RconUnavailable):
            return None
        return r if isinstance(r, dict) and r.get("ok", True) is not False else None

    async def _weak_networks(self, below: float) -> list[dict]:
        """The electric networks with demand whose satisfaction is below `below` ([] when the
        game can't be read)."""
        try:
            r = await self.game.power()
        except (GameError, RconUnavailable):
            return []
        out = []
        for n in (r.get("networks") or []) if isinstance(r, dict) else []:
            sat, demand = n.get("satisfaction"), n.get("demand_w") or 0
            if isinstance(sat, (int, float)) and demand > 0 and sat < below:
                out.append(n)
        return out

    async def _verify(self, area: str) -> str | None:
        """A specialist said DONE: what the game says against it, or None when it agrees (or
        there is nothing to check for the area)."""
        if area == "power":
            weak = await self._weak_networks(areas.POWER_OK)
            if weak:
                n = min(weak, key=lambda x: x.get("satisfaction", 0))
                return (f"power satisfaction is {round(n['satisfaction'], 2)} on network "
                        f"{n.get('network')} after the run (demand "
                        f"{round((n.get('demand_w') or 0) / 1e6, 1)} MW, max generation "
                        f"{round((n.get('production_max_w') or 0) / 1e6, 1)} MW)")
        elif area == "research":
            try:
                r = await self.game.research(None)
            except (GameError, RconUnavailable):
                return None
            if isinstance(r, dict) and not r.get("current"):
                return "nothing is being researched after the run"
        return None

    async def _area_notes(self, args: dict) -> dict:
        text = args.get("text")
        if text is None:
            text = args.get("notes")  # the name specialists reach for first (live run 2026-12-13)
        # live run 2026-12-16 (36 refusals): the notes as a list of lines or as {topic: text}
        if isinstance(text, list) and text and all(isinstance(t, str) for t in text):
            text = "\n".join(text)
        elif isinstance(text, dict) and text and all(
                isinstance(k, str) and isinstance(v, (str, int, float)) for k, v in text.items()):
            text = "\n".join(f"{k}: {v}" for k, v in text.items())
        if not isinstance(text, str) or not text.strip():
            raise ArgError("bad_args", "pass all of your area's notes as text, e.g. "
                           "area_notes(text=\"Boilers at (-36, 37), fed by ...\")")
        size = len(text.encode("utf-8"))
        if size > areas.AREA_NOTES_MAX_BYTES:
            raise ArgError("notes_too_long", f"area notes hold at most "
                           f"{areas.AREA_NOTES_MAX_BYTES} bytes, got {size}; nothing was "
                           "written: keep what the next session of your area needs")
        assert self.area is not None
        module = self.module.name if self.module is not None else None
        self.run_record.area_notes_write(self.area, text, module)
        return {"status": "ok", "area": self.area, **({"module": module} if module else {}),
                "bytes": size}

    async def _continue_command(self, args: dict) -> dict:
        d = self.delegation
        if d is not None and self.role == "planner" and d.busy:
            attacks0 = d.attack_events()
            out = await d.wait_more(d.continue_s, wake=lambda: self._planner_wake(attacks0))
            return look_result(out) if d.look else out
        batch = self._batch
        if batch is not None and batch["command_id"] is None:  # stopped between steps (time)
            return await self._do_loop(batch, batch["index"], None)
        if self.game.current_command_id is None:  # live runs: a poll with nothing to wait for
            return {"status": "ok", "running": False, "detail": "nothing is running: no "
                    "command of yours and no delegated session to wait for"}
        command_id = self._current_command()
        result = self._action_result(await self.game.continue_command(
            command_id, **self._wait_kwargs()))
        chunk = self._chunk
        if chunk is not None and chunk["command_id"] == command_id:
            result = await self._chunk_result(chunk, result)
        if batch is not None and batch["command_id"] == command_id:
            return await self._do_loop(batch, batch["index"], result)
        return result

    # -------------------------------------------------------------- do (a batch of steps)

    @staticmethod
    def _do_steps(args: dict) -> list[dict]:
        steps = args.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_DO_STEPS:
            raise ArgError("bad_args", f"steps must be a list of 1 to {MAX_DO_STEPS} "
                           f"{{tool, args}} objects, got {type(steps).__name__}")
        out = []
        for i, st in enumerate(steps, 1):
            if not isinstance(st, dict):
                raise ArgError("bad_args", f"steps[{i}] must be {{tool, args, why?}}")
            extra = {k: v for k, v in st.items() if k not in ("tool", "args", "why")}
            if extra and isinstance(st.get("args") or {}, dict):  # args written beside tool
                st = {**st, "args": {**extra, **(st.get("args") or {})}}
                st = {k: v for k, v in st.items() if k in ("tool", "args", "why")}
            tool, sargs = st.get("tool"), st.get("args") or {}
            if tool not in DO_TOOLS:
                raise ArgError("bad_args", f"steps[{i}]: tool {tool!r} is not allowed in a batch; "
                               f"allowed: {', '.join(DO_TOOLS)}")
            if not isinstance(sargs, dict):
                raise ArgError("bad_args", f"steps[{i}]: args must be an object")
            if "since" in sargs:
                raise ArgError("bad_args", f"steps[{i}]: `since` is not available in a batch")
            if "unit_number_of" in sargs and "unit_number" not in sargs:
                sargs = {k: v for k, v in sargs.items() if k != "unit_number_of"}
                sargs["unit_number"] = {"unit_number_of": st["args"]["unit_number_of"]
                                        if isinstance(st.get("args"), dict) and "unit_number_of"
                                        in st["args"] else st.get("unit_number_of")}
            for key, v in sargs.items():
                if isinstance(v, dict) and "unit_number_of" in v:
                    k = v["unit_number_of"]
                    if set(v) != {"unit_number_of"} or not _is_int(k) or not 1 <= k < i:
                        raise ArgError("bad_args", f"steps[{i}].{key}: {{\"unit_number_of\": k}} "
                                       f"names an earlier step (1 to {i - 1}), got {v!r}")
            if st.get("why") is not None:
                sargs = {**sargs, "why": st["why"]}
            out.append({"tool": tool, "args": sargs})
        return out

    @staticmethod
    def _brief(tool: str, result: dict) -> dict:
        """A step's result trimmed to its key fields: status, reason, unit_number(s), counts,
        short detail. A read is kept whole while small."""
        out: dict[str, Any] = {"tool": tool, "status": result.get("status")}
        if result.get("reason") is not None:
            out["reason"] = result["reason"]
        if tool in DO_READS:
            if result.get("status") != "error":
                size = len(dumps(result))
                if size <= DO_READ_BYTES:
                    return {"tool": tool, **result}
                out["result_bytes"] = size
                out["note"] = f"too large for a batch: call {tool} alone"
            elif result.get("detail"):
                out["detail"] = str(result["detail"])[:200]
            return out
        if result.get("detail") and result.get("status") == "error":
            out["detail"] = str(result["detail"])[:200]
        rep = result.get("report")
        if not isinstance(rep, dict):
            return out
        units: list[Any] = []
        for k, v in rep.items():
            if k == "unit_number" and isinstance(v, int):
                units.append(v)
            elif isinstance(v, dict):
                if isinstance(v.get("unit_number"), int):
                    units.append(v["unit_number"])
                if len(dumps(v)) <= 200 and k != "entity":
                    out[k] = v
            elif isinstance(v, list):
                out[f"{k}_n"] = len(v)
                units.extend(x["unit_number"] for x in v[:10]
                             if isinstance(x, dict) and isinstance(x.get("unit_number"), int))
            elif isinstance(v, str):
                out[k] = v[:200]
            elif isinstance(v, (int, float, bool)) and k not in ("tick",):
                out[k] = v
        built = rep.get("entity")
        if isinstance(built, dict) and isinstance(built.get("unit_number"), int):
            units = [built["unit_number"]]  # what the step built, not its neighbours (inserter ends)
        if len(units) == 1:
            out["unit_number"] = units[0]
        elif units:
            out["unit_numbers"] = units[:10]
        return out

    async def _do_step(self, batch: dict, i: int, step: dict) -> dict:
        """One step through the same handler as the single tool (the checks of `dispatch`
        that make sense per step), recorded as its own timeline entry."""
        tool, sargs = step["tool"], dict(step["args"])
        t0 = time.monotonic()
        tick_before = self.game.last_tick
        for key, v in list(sargs.items()):  # {"unit_number_of": k}: what step k built / read
            if isinstance(v, dict) and "unit_number_of" in v:
                got = batch["results"][v["unit_number_of"] - 1].get("unit_number")
                if got is None:
                    result = error_result("bad_args", f"step {v['unit_number_of']} gave no "
                                          f"unit_number for {key}")
                    self.run_record.timeline.record(
                        "tool_call", tool=tool, args=step["args"], why=sargs.get("why"),
                        result=result, tick_before=tick_before, tick_after=None,
                        duration_s=0.0, result_bytes=len(dumps(result)), batch=batch["id"],
                        step=i + 1)
                    return result
                sargs[key] = got
        tool, sargs, s_aliased = _aliases(tool, sargs, self._allowed, lambda t: t in self._handlers)
        why, why_default = None, False
        if tool in ACTION_TOOLS:
            why = sargs.get("why")
            if _why_missing(why):
                why = batch["why"]
                if batch.get("why_default"):  # no why for the batch nor the step
                    why, why_default = tool, True
            sargs["why"] = why
        try:
            sargs = _lenient(sargs, self._allowed.get(tool), self._structured.get(tool),
                             self._booleans.get(tool))
            _check_unknown(tool, sargs, self._allowed[tool], s_aliased)
            if tool in ACTION_TOOLS:
                _check_why(sargs)
                self.game.display_why = None if why_default else why.strip()
            batch["command_id"] = None
            result = await self._call_reaching(tool, sargs)
            if result.get("status") == protocol.S_YIELDED:
                batch["command_id"] = self.game.current_command_id
            if tool in ACTION_TOOLS and result.get("reason") == "died":
                result = await self._with_death(result)
        except ArgError as e:
            result = error_result(e.reason, e.detail)
        except GameError as e:
            result = error_result(e.code, e.detail)
        except RconUnavailable as e:
            result = error_result("game_unreachable", str(e))
        except Exception as e:  # noqa: BLE001 - a bug here must not kill the run
            log.exception("batch step %s failed", tool)
            result = error_result("internal_error", f"{type(e).__name__}: {e}")
        finally:
            self.game.display_why = None
        tick_after = self.game.last_tick if self.game.last_tick != tick_before else None
        self.run_record.timeline.record(
            "tool_call", tool=tool, args=step["args"], why=why, result=result,
            tick_before=tick_before, tick_after=tick_after,
            duration_s=round(time.monotonic() - t0, 3), result_bytes=len(dumps(result)),
            batch=batch["id"], step=i + 1, **({"why_default": True} if why_default else {}))
        return result

    @staticmethod
    def _step_failed(tool: str, result: dict) -> bool:
        if result.get("status") not in ("finished", "ok"):
            return True
        rep = result.get("report")
        return tool == "wait" and isinstance(rep, dict) and rep.get("condition_met") is False

    async def _do(self, args: dict) -> dict:
        stop_on = args.get("stop_on", "failure")
        if stop_on not in DO_STOP_ON:
            raise ArgError("bad_args", f"stop_on must be one of {', '.join(DO_STOP_ON)}, "
                           f"got {stop_on!r}")
        steps = self._do_steps(args)
        hands = [s["tool"] for s in steps if s["tool"] in delegate.HANDS_TOOLS
                 and s["tool"] not in self._handlers]
        if hands:
            raise ArgError("bad_args", f"{', '.join(sorted(set(hands)))}: the executor's work: "
                           "hand walking, mining, crafting, fetching and filling to `delegate`")
        for i, st in enumerate(steps, 1):
            if st["tool"] not in self._handlers:
                raise ArgError("bad_args", f"steps[{i}]: tool {st['tool']!r} is not available "
                               "to this session")
        self._batch_n += 1
        batch = {"id": f"b{self._batch_n}-{uuid.uuid4().hex[:6]}", "steps": steps,
                 "stop_on": stop_on, "why": args["why"], "results": [], "failures": [],
                 "command_id": None, "index": 0,
                 "why_default": getattr(self, "_why_default", False)}
        self._batch = None
        return await self._do_loop(batch, 0, None)

    async def _do_loop(self, batch: dict, start: int, first: dict | None) -> dict:
        """Run steps from `start` (`first`: the result of the yielded step `start`, finished
        by continue_command)."""
        steps, stop_on = batch["steps"], batch["stop_on"]
        self._batch = None
        self._batch_deadline = time.monotonic() + self.app_settings.action_cap_s
        stop: dict | None = None
        stopped_at: int | None = None
        i = start
        try:
            while i < len(steps):
                step = steps[i]
                if first is not None:
                    result, first = first, None
                    if batch["results"]:
                        batch["results"].pop()  # the yielded brief: this one replaces it
                    self.run_record.timeline.record(
                        "tool_call", tool=step["tool"], args=step["args"], why=None,
                        result=result, tick_before=None, tick_after=self.game.last_tick,
                        duration_s=0.0, result_bytes=len(dumps(result)), batch=batch["id"],
                        step=i + 1, continued=True)
                else:
                    if i > start and self._batch_deadline - time.monotonic() <= 0:
                        batch["index"], batch["command_id"] = i, None
                        self._batch = batch
                        stop = {"status": protocol.S_YIELDED, "reason": "time_budget"}
                        stopped_at = i + 1
                        break
                    result = await self._do_step(batch, i, step)
                status = result.get("status")
                batch["results"].append(self._brief(step["tool"], result))
                if status == protocol.S_YIELDED:
                    batch["index"] = i
                    batch["command_id"] = batch["command_id"] or self.game.current_command_id
                    self._batch = batch
                    stop = {"status": status, "reason": result.get("reason")}
                    stopped_at = i + 1
                    break
                if self._step_failed(step["tool"], result):
                    reason = result.get("reason")
                    rep = result.get("report")
                    detail = result.get("detail") or (rep.get("detail") if isinstance(rep, dict)
                                                      else None)
                    fail = {"step": i + 1, "tool": step["tool"], "status": status,
                            "reason": reason or ("condition_not_met" if status == "finished"
                                                 else None)}
                    if detail:
                        fail["detail"] = str(detail)[:300]
                    batch["failures"].append(fail)
                    ends = status == protocol.S_INTERRUPTED or reason in (
                        "game_unreachable", "cap_reached", "no_run", "died", "run_ended")
                    if stop_on == "failure" or ends:
                        stop = {"status": status if status != "finished" else "blocked",
                                "reason": fail["reason"]}
                        stopped_at = i + 1
                        break
                i += 1
        finally:
            self._batch_deadline = None
        failed_n = len(batch["failures"])
        out: dict[str, Any] = {"done": len(batch["results"]) - failed_n
                               - (1 if stop and stop["status"] == protocol.S_YIELDED else 0),
                               "of": len(steps)}
        if stop is None:
            out["status"] = "blocked" if failed_n else "finished"
            if failed_n:
                out["reason"] = batch["failures"][0]["reason"]
        else:
            out.update(stop)
            out["stopped_at"] = stopped_at
        if self._batch is batch:
            out["next"] = ("continue_command goes on with this batch" +
                           (f" (step {batch['index'] + 1} first)" if batch["command_id"]
                            else f" from step {batch['index'] + 1}"))
        if failed_n:
            out["failed"] = batch["failures"][0]
            if failed_n > 1:
                out["failed_steps"] = [f["step"] for f in batch["failures"]]
        out["batch"] = batch["id"]
        out["steps"] = batch["results"]
        return out

    async def _belt_line(self, args: dict) -> dict:
        game_args = _belt_args(args)
        if _given(args, "max_belts"):
            n = args["max_belts"]
            if not _is_int(n) or not 1 <= n <= MAX_BELT_LINE:
                raise ArgError("bad_args", f"max_belts must be an integer from 1 to "
                               f"{MAX_BELT_LINE}, got {n!r}")
            game_args["max_belts"] = n
        return self._ok(await self.game.belt_line({**game_args, **_surface_arg(args)}))

    async def _cancel(self, args: dict) -> dict:
        if self.delegation is not None and self.role == "planner" and self.delegation.busy:
            await self.delegation.abort("cancelled")  # the executor stops; so does its command
            try:
                self._batch = None
                await self.game.cancel(self._current_command())
            except (ArgError, GameError, RconUnavailable):
                pass
            return {"status": "ok", "cancelled": "delegation",
                    "note": "the executor was stopped; what it built stays built"}
        self._batch = None
        return self._action_result(await self.game.cancel(self._current_command()))

    # -------------------------------------------------------------- planning (pure, over GameData)

    async def gamedata(self) -> GameData:
        """The game's prototype facts for the planning tools: ap_dump, fetched once per run and
        kept in the run dir (gamedata.json); fetched again when the force's researched count
        (ap_research, one small call) differs from the kept dump's, since recipes' enabled and
        technologies' researched flags change with research."""
        count = (await self.game.research()).get("researched_count")
        path = self.run_record.dir / GAMEDATA_FILE
        if self._gamedata is None and path.exists():
            try:
                self._gamedata = GameData.load(path)
            except (ValueError, OSError, KeyError, TypeError):
                log.warning("unreadable %s: fetching the dump again", path)
        gd = self._gamedata
        if gd is None or (_is_int(count) and count != len(gd.researched())):
            dump = await self.game.dump_prototypes()
            path.write_text(json.dumps(dump, separators=(",", ":"), ensure_ascii=False),
                            encoding="utf-8")
            self._gamedata = gd = GameData.from_dump(dump)
        return gd

    @staticmethod
    def _name_map(args: dict, key: str, what: str) -> dict[str, str] | None:
        if not _given(args, key):
            return None
        m = args[key]
        if not isinstance(m, dict) or not 1 <= len(m) <= MAX_CALC_MAP:
            raise ArgError("bad_args", f"{key} must be an object of 1 to {MAX_CALC_MAP} entries "
                           f"{{name: {what}}}, got {m!r}")
        for k, v in m.items():
            for n in (k, v):
                if not isinstance(n, str) or not PROTOTYPE_NAME_RE.match(n):
                    raise ArgError("bad_args", f"{key}: names like \"iron-gear-wheel\" "
                                   f"(lowercase, dashes), got {n!r}")
        return m

    async def _calc_rates(self, args: dict) -> dict:
        targets = args.get("targets")
        if not isinstance(targets, dict) or not 1 <= len(targets) <= MAX_CALC_TARGETS:
            raise ArgError("bad_args", f"targets must be an object of 1 to {MAX_CALC_TARGETS} "
                           f"{{item: per second}}, got {targets!r}")
        for item, rate in targets.items():
            if not PROTOTYPE_NAME_RE.match(item):
                raise ArgError("bad_args", f"targets: item names like \"iron-gear-wheel\", "
                               f"got {item!r}")
            if not _is_number(rate) or not 0 < rate <= MAX_CALC_RATE:
                raise ArgError("bad_args", f"targets.{item} must be a number of items per "
                               f"second above 0 and at most {MAX_CALC_RATE:g}, got {rate!r}")
        kwargs: dict[str, Any] = {}
        for key in ("smelter", "drill", "belt", "inserter", "fuel"):
            if _given(args, key):
                v = args[key]
                if not isinstance(v, str) or not PROTOTYPE_NAME_RE.match(v):
                    raise ArgError("bad_args", f"{key} must be a name like \"stone-furnace\", "
                                   f"got {v!r}")
                kwargs[key] = v
        machines = self._name_map(args, "machines", "crafting machine")
        recipes = self._name_map(args, "recipes", "recipe")
        gd = await self.gamedata()
        try:
            result = rates.calculate(gd, targets, machines, recipes=recipes, **kwargs)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        return {"status": "ok", **result}

    async def _calc_research(self, args: dict) -> dict:
        techs = args.get("technologies")
        if not isinstance(techs, list) or not 1 <= len(techs) <= MAX_CALC_TECHS:
            raise ArgError("bad_args", f"technologies must be a list of 1 to {MAX_CALC_TECHS} "
                           f"technology names, got {techs!r}")
        assume: list = []
        if _given(args, "assume_researched"):
            assume = args["assume_researched"]
            if not isinstance(assume, list) or len(assume) > 300:
                raise ArgError("bad_args", "assume_researched must be a list of technology "
                               f"names, got {assume!r}")
        for t in [*techs, *assume]:
            if not isinstance(t, str) or not PROTOTYPE_NAME_RE.match(t):
                raise ArgError("bad_args", f"technology names like \"automation\", got {t!r}")
        labs = None
        if _given(args, "labs"):
            labs = args["labs"]
            if not _is_int(labs) or not 1 <= labs <= MAX_CALC_LABS:
                raise ArgError("bad_args", f"labs must be an integer from 1 to {MAX_CALC_LABS}, "
                               f"got {labs!r}")
        gd = await self.gamedata()
        unknown = [t for t in [*techs, *assume] if t not in gd.technologies]
        if unknown:
            raise ArgError("bad_args", f"no technology named {', '.join(unknown)}")
        try:
            result = rates.research(gd, gd.researched() | set(assume), techs, labs=labs)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        return {"status": "ok", **result}

    @staticmethod
    def _plan_arg(args: dict, cap: int = MAX_PLAN_ENTITIES) -> dict:
        """A plan {entities?, lines?} in build_plan's format, checked as build_plan checks it."""
        plan = args.get("plan")
        if not isinstance(plan, dict) or not plan or set(plan) - {"entities", "lines"}:
            raise ArgError("bad_args", "plan must be an object {entities?: [{name, x, y, "
                           f"direction?}}], lines?: [{{item, from, to}}]}}, got {plan!r}")
        out: dict[str, Any] = {}
        entities, lines = plan.get("entities"), plan.get("lines")
        if entities is not None:
            if not isinstance(entities, list):
                raise ArgError("bad_args", "plan.entities must be a list")
            out["entities"] = [_plan_entity(i, e, PLANNING_ENTITY_KEYS)
                               for i, e in enumerate(entities, 1)]
        if lines is not None:
            out["lines"] = _plan_lines(lines, "plan.lines must be a list")
        n = len(out.get("entities", [])) + len(out.get("lines", []))
        if n == 0:
            raise ArgError("bad_args", "plan has no entities and no lines")
        if n > cap:
            raise ArgError("bad_args", f"at most {cap} entries in a plan, got {n}"
                           + (": save big plans with save_as / plan_save and use plan_name"
                              if cap == MAX_PLAN_ENTITIES else ""))
        return out

    # -------------------------------------------------------------- the plan store

    def _store(self) -> plans.PlanStore:
        """Claude's stored plans for this game (its lineage: runs.Run.plans_dir)."""
        return plans.PlanStore(self.run_record.plans_dir)

    @staticmethod
    def _name_arg(args: dict, key: str) -> str:
        try:
            return plans.PlanStore.check_name(args.get(key))
        except ValueError as e:
            raise ArgError("bad_args", f"{key}: {e}") from None

    def _load(self, name: str) -> dict:
        try:
            return self._store().load(name)
        except KeyError:
            known = self._store().names()
            raise ArgError("no_such_plan", f"no stored plan named {name!r}" + (
                f" (yours: {', '.join(known[:30])})" if known else
                " (none stored in this game yet: plan_save one)")) from None

    def _plan_source(self, args: dict, key: str = "plan", name_key: str = "plan_name"
                     ) -> tuple[dict, str | None]:
        """`plan` given inline (at most MAX_PLAN_ENTITIES entries) or `plan_name`, a stored
        plan (at most MAX_STORED_ENTRIES): exactly one."""
        has_plan, has_name = _given(args, key), _given(args, name_key)
        if has_plan == has_name:
            raise ArgError("bad_args", f"give {key} (inline) or {name_key} (a stored plan), "
                           "exactly one")
        if has_plan:
            return self._plan_arg({"plan": args[key]}), None
        name = self._name_arg(args, name_key)
        rec = self._load(name)
        try:
            return self._plan_arg({"plan": rec["plan"]}, MAX_STORED_ENTRIES), name
        except ArgError as e:
            raise ArgError(e.reason, f"stored plan {name}: {e.detail}") from None

    async def _plan_world(self, gd: GameData, plan: dict) -> dict:
        """The world around a plan of any size: ap_tiles for each TILES_SIDE block its entities
        (and a 2-tile margin) reach into, merged."""
        try:
            parts = geometry._parts(gd, plan)
        except (ValueError, KeyError, TypeError) as e:
            raise ArgError("bad_args", str(e)) from None
        blocks = sorted({((t[0] + dx) // TILES_SIDE, (t[1] + dy) // TILES_SIDE)
                         for p in parts for t in p["tiles"] for dx in (-2, 2) for dy in (-2, 2)})
        if len(blocks) > MAX_WORLD_BLOCKS:
            raise ArgError("bad_args", f"the plan spreads over {len(blocks)} blocks of "
                           f"{TILES_SIDE} x {TILES_SIDE} tiles; at most {MAX_WORLD_BLOCKS}: split "
                           "it into smaller plans")
        out: dict[str, Any] = {"water": {}, "resources": {}, "obstacles": {}, "cliffs": [],
                               "entities": [], "uncharted": []}
        seen: set = set()
        for bx, by in blocks:
            x1, y1 = bx * TILES_SIDE, by * TILES_SIDE
            w = await self.game.tiles(x1, y1, x1 + TILES_SIDE, y1 + TILES_SIDE)
            for k in ("water", "resources", "obstacles"):
                for name, lst in (w.get(k) or {}).items():
                    out[k].setdefault(name, []).extend(lst or [])
            out["cliffs"].extend(w.get("cliffs") or [])
            for ch in w.get("uncharted") or []:
                if tuple(ch) not in seen:
                    seen.add(tuple(ch))
                    out["uncharted"].append(ch)
            for e in w.get("entities") or []:
                k = (e.get("name"), e.get("x"), e.get("y"))
                if k not in seen:
                    seen.add(k)
                    out["entities"].append(e)
            if w.get("truncated"):
                out["truncated"] = True
        out["uncharted_chunks"] = len(out["uncharted"])
        return out

    async def _save_plan(self, gd: GameData, name: str, plan: dict, check: dict | None = None,
                         inputs: Any = None, source: dict | None = None) -> dict:
        """Store `plan` under `name` with its plan_check result (run here against the world
        unless given) and summary, and `source` (plans.plan_source) for a plan one of Claude's
        scripts made; returns {saved, replaced, summary, check}."""
        n = len(plan.get("entities", [])) + len(plan.get("lines", []))
        if n > MAX_STORED_ENTRIES:
            raise ArgError("bad_args", f"a stored plan holds at most {MAX_STORED_ENTRIES} "
                           f"entries, this one {n}")
        try:
            info = plans.summary(gd, plan)
        except (ValueError, KeyError, TypeError) as e:
            raise ArgError("bad_args", str(e)) from None
        if check is None:
            try:
                world = await self._plan_world(gd, plan)
                check = validate.validate(gd, plan, world, inputs)
            except ArgError as e:
                check = {"ok": None, "skipped": e.detail}
            except ValueError as e:
                raise ArgError("bad_args", str(e)) from None
        brief = plans.check_summary(check) if "skipped" not in check else check
        store = self._store()
        replaced = store.exists(name)
        try:
            store.save(name, {"plan": plan, "summary": info, "check": brief,
                              "saved_tick": self.game.last_tick, "surface": "nauvis",
                              **({"source": source} if source is not None else {})})
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        self.run_record.timeline.record("plan_saved", name=name, entries=n,
                                        entities=info["entities"], check=brief)
        return {"saved": name, "replaced": replaced, "summary": info, "check": check}

    async def _plan_save(self, args: dict) -> dict:
        name = self._name_arg(args, "name")
        plan = self._plan_arg(args)
        inputs = self._inputs_arg(args)
        gd = await self.gamedata()
        out = await self._save_plan(gd, name, plan, inputs=inputs)
        return {"status": "ok", **out, "check": _fit(out["check"])
                if "errors" in out["check"] else out["check"]}

    async def _plan_show(self, args: dict) -> dict:
        name = self._name_arg(args, "name")
        rec = self._load(name)
        summary_only = args.get("summary_only", False)
        if not isinstance(summary_only, bool):
            raise ArgError("bad_args", f"summary_only must be true or false, got "
                           f"{summary_only!r}")
        out: dict[str, Any] = {"status": "ok", "name": name, "summary": rec.get("summary"),
                               "check": rec.get("check"), "saved_tick": rec.get("saved_tick")}
        source = plans.source_of(rec)
        if source is not None:  # made by one of Claude's scripts
            out["source"] = source
        if summary_only:
            return out
        ents = rec["plan"].get("entities") or []
        lines = rec["plan"].get("lines") or []
        start = self._whole(args, "start", 1, max(1, len(ents)), 1)
        shown: list = []
        out["plan"] = {"lines": lines, "entities": shown}
        out["entities_from"] = start
        for e in ents[start - 1:]:
            shown.append(e)
            if len(dumps(out)) > PLAN_SHOW_BYTES:
                shown.pop()
                break
        if not shown and ents and start <= len(ents):
            shown.append(ents[start - 1])  # always at least one
        end = start + len(shown) - 1
        out["entities_to"] = end
        if end < len(ents):
            out["more"] = f"entities {end + 1} to {len(ents)} not shown: plan_show with start " \
                          f"{end + 1}"
        return out

    @staticmethod
    def _opt_area(args: dict) -> dict | None:
        """x1, y1, x2, y2 all given (an area, at most MAX_AREA_SIDE per side) or none."""
        corners = [k for k in ("x1", "y1", "x2", "y2") if _given(args, k)]
        if not corners:
            return None
        if len(corners) != 4:
            raise ArgError("bad_args", "give all of x1, y1, x2, y2, or none (everywhere)")
        area = {k: _number(args, k) for k in corners}
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise ArgError("bad_args", "x2 must be greater than x1 and y2 greater than y1")
        return area

    async def _rebuild_state(self, args: dict) -> tuple[list, list, list]:
        """(missing, blocked, rebuilt) of the destroyed buildings in the area: the world around
        them read from ap_tiles (blocks of TILES_SIDE tiles); a record whose spot now holds the
        same building is rebuilt and dropped from the log for good."""
        recs = self._rebuild.in_area(self._opt_area(args))
        if not recs:
            return [], [], []
        blocks = sorted({(int(r["x"] // TILES_SIDE), int(r["y"] // TILES_SIDE)) for r in recs})
        if len(blocks) > MAX_WORLD_BLOCKS:
            raise ArgError("bad_args", f"the lost buildings spread over {len(blocks)} blocks "
                           f"of {TILES_SIDE} x {TILES_SIDE} tiles; at most {MAX_WORLD_BLOCKS}: "
                           "give an area (x1, y1, x2, y2)")
        world: list[dict] = []
        seen: set = set()
        for bx, by in blocks:
            x1, y1 = bx * TILES_SIDE - 2, by * TILES_SIDE - 2
            w = await self.game.tiles(x1, y1, x1 + TILES_SIDE + 4, y1 + TILES_SIDE + 4)
            for e in w.get("entities") or []:
                k = (e.get("name"), e.get("x"), e.get("y"))
                if k not in seen:
                    seen.add(k)
                    world.append(e)
        missing, blocked, rebuilt = rebuild.classify(recs, world)
        self._rebuild.forget(rebuilt)
        return missing, blocked, rebuilt

    async def _rebuild_list(self, args: dict) -> dict:
        missing, blocked, rebuilt = await self._rebuild_state(args)
        shown = rebuild.places(missing + blocked)
        out: dict[str, Any] = {"status": "ok", "missing": len(missing) + len(blocked),
                               "blocked": len(blocked), "places": shown[:REBUILD_PLACES]}
        if len(shown) > REBUILD_PLACES:
            out["more_places"] = len(shown) - REBUILD_PLACES
        if rebuilt:
            out["already_rebuilt"] = len(rebuilt)
        if not shown:
            out["note"] = "no destroyed building is waiting to be rebuilt"
        return out

    async def _rebuild_plan(self, args: dict) -> dict:
        name = "rebuild" if not _given(args, "name") else self._name_arg(args, "name")
        missing, blocked, rebuilt = await self._rebuild_state(args)
        if not missing:
            raise ArgError("nothing_to_rebuild", "no destroyed building has a free spot to "
                           f"rebuild ({len(blocked)} blocked, {len(rebuilt)} already rebuilt)")
        missing.sort(key=lambda r: (r["tick"], r["y"], r["x"]))
        listed = missing[:MAX_STORED_ENTRIES]
        entities = []
        for r in listed:
            e: dict[str, Any] = {"name": r["name"], "x": r["x"], "y": r["y"]}
            for k in ("direction", "type", "recipe"):
                if r.get(k):
                    e[k] = r[k]
            entities.append(e)
        plan = self._plan_arg({"plan": {"entities": entities}}, MAX_STORED_ENTRIES)
        gd = await self.gamedata()
        saved = await self._save_plan(gd, name, plan)
        out: dict[str, Any] = {"status": "ok", **saved, "planned": len(plan["entities"]),
                               "blocked": len(blocked),
                               "check": _fit(saved["check"]) if "errors" in saved["check"]
                               else saved["check"]}
        if len(missing) > len(listed):
            out["not_planned"] = len(missing) - len(listed)
        if blocked:
            out["blocked_by"] = sorted({b["blocked_by"] for b in blocked if b.get("blocked_by")})
        return out

    def _list_filters(self, args: dict) -> tuple[str | None, str | None, Any]:
        """plan_list / script_list's prefix, surface and near {x, y, r}."""
        prefix = args.get("prefix") if _given(args, "prefix") else None
        if prefix is not None and not isinstance(prefix, str):
            raise ArgError("bad_args", f"prefix must be a string, got {prefix!r}")
        surface = args.get("surface") if _given(args, "surface") else None
        if surface is not None and not isinstance(surface, str):
            raise ArgError("bad_args", f"surface must be a surface name, got {surface!r}")
        near = None
        if _given(args, "near"):
            try:
                near = listing.check_near(args["near"])
            except ValueError as e:
                raise ArgError("bad_args", str(e)) from None
        return prefix, surface, near

    @staticmethod
    def _rows_page(rows: list[dict], start: int, cap: int, what: str, out: dict) -> dict:
        """One page of lean rows from the start-th (1-based), trimmed to fit; more says where
        to go on."""
        page = rows[start - 1:start - 1 + cap]
        out[what] = page
        while len(dumps(out)) > RESULT_BYTES - 200 and len(page) > 1:
            page.pop()
        shown = start - 1 + len(page)
        if shown < len(rows):
            out["more"] = f"{what} {shown + 1} to {len(rows)} not listed: the same call with " \
                          f"start {shown + 1}"
        return out

    async def _plan_list(self, args: dict) -> dict:
        store = self._store()
        prefix, surface, near = self._list_filters(args)
        recs = []
        for name in store.names():
            if prefix and not name.startswith(prefix):
                continue
            try:
                recs.append(store.load(name))
            except (KeyError, ValueError, OSError):
                continue
        recs = listing.select(recs, prefix, surface, near, lambda r, n: listing.box_near(
            (r.get("summary") or {}).get("bbox"), n))
        out: dict[str, Any] = {"status": "ok", "count": len(recs)}
        if not _given(args, "start") and not (prefix or surface or near):
            out.update(listing.families([r["name"] for r in recs]))
            recent = sorted(recs, key=lambda r: -(r.get("saved_tick") or 0))
            out["recent"] = [listing.plan_row(r) for r in recent[:listing.SUMMARY_TOP]]
            if len(recs) > listing.SUMMARY_TOP:
                out["more"] = "rows: prefix, near {x, y, r}, surface or start"
            return out
        start = self._whole(args, "start", 1, max(1, len(recs)), 1)
        out["from"] = start
        return self._rows_page([listing.plan_row(r) for r in recs], start, PLAN_LIST_CAP,
                               "plans", out)

    async def _plan_delete(self, args: dict) -> dict:
        name = self._name_arg(args, "name")
        if not self._store().delete(name):
            self._load(name)  # raises no_such_plan with the names
        self.run_record.timeline.record("plan_deleted", name=name)
        return {"status": "ok", "deleted": name}

    async def _plan_bill(self, args: dict) -> dict:
        plan, name = self._plan_source(args)
        have = args.get("have", True)
        if not isinstance(have, bool):
            raise ArgError("bad_args", f"have must be true or false, got {have!r}")
        gd = await self.gamedata()
        world = await self._plan_world(gd, plan)
        inventory = None
        if have:
            inventory = (await self.game.observe_self()).get("inventory") or {}
            if not isinstance(inventory, dict):
                inventory = {}
        try:
            result = plans.bill(gd, plan, world, inventory)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if name:
            result = {"plan_name": name, **result}
        return {"status": "ok", **result}

    # -------------------------------------------------------------- build_plan by name

    def _stamp_surface(self, name: str, me: Any) -> None:
        """A stored plan built off Nauvis keeps the surface it stands on (`surface`: the
        overview names modules after the plans of its own surface only)."""
        here = (me.get("surface") if isinstance(me, dict) else None) or modules_mod.HOME
        with contextlib.suppress(Exception):
            store = self._store()
            rec = store.load(name)
            if (rec.get("surface") or modules_mod.HOME) != here:
                rec = {k: v for k, v in rec.items() if k != "name"}
                store.save(name, {**rec, "surface": here})  # (plan_list filters on it too)

    async def _build_stored(self, name: Any) -> dict:
        """build_plan {plan_name}: the next chunk of the stored plan (plans.next_chunk) as one
        build_plan command (skip_built, partial), its report in the plan's own numbering and
        the progress against the whole plan, read from the world again afterwards."""
        name = self._name_arg({"plan_name": name}, "plan_name")
        plan, _ = self._plan_source({"plan_name": name})
        gd = await self.gamedata()
        world = await self._plan_world(gd, plan)
        me = await self.game.observe_self()
        self._stamp_surface(name, me)
        inventory = me.get("inventory") if isinstance(me.get("inventory"), dict) else {}
        try:
            chunk = plans.next_chunk(gd, plan, world, inventory, me.get("position") or {})
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        self._chunk = None
        if not chunk["entities"] and not chunk["lines"]:
            prog = chunk["progress"]
            report = {"plan_name": name, "progress": prog, "units": chunk["units"],
                      "next_missing": _capped_map(chunk["next_missing"])}
            if prog["done"]:
                report["detail"] = "every entry of the plan stands in the world as planned"
                return {"status": "finished", "reason": None, "report": report,
                        "events": [], "tick": self.game.last_tick}
            report["detail"] = ("nothing left that your inventory covers: craft or fetch "
                                "next_missing (plan_bill shows what that takes); nothing was "
                                "built")
            return {"status": "blocked", "reason": "no_item", "report": report, "events": [],
                    "tick": self.game.last_tick}
        game_args: dict[str, Any] = {"skip_built": True, "partial": True}
        if chunk["entities"]:
            game_args["entities"] = chunk["entities"]
        if chunk["lines"]:
            game_args["lines"] = chunk["lines"]
        result = self._action_result(await self.game.run_command(
            protocol.BUILD_PLAN, game_args, **self._wait_kwargs()))
        if result.get("status") == "error":
            return result
        self._count_placement(name)
        state = {"command_id": self.game.current_command_id, "plan_name": name, "plan": plan,
                 "map": chunk["map"], "size": chunk["size"], "before": chunk["progress"],
                 "units": chunk["units"]}
        self._chunk = state
        return await self._chunk_result(state, result)

    async def _chunk_result(self, chunk: dict, result: dict) -> dict:
        """A chunk command's result: refs in the plan's numbering, lists kept short, and (once
        the command has ended) the progress against the whole plan read from the world."""
        if result.get("status") == "error":
            return result
        rep = result.get("report") if isinstance(result.get("report"), dict) else {}
        cmap = chunk["map"]
        out: dict[str, Any] = {"plan_name": chunk["plan_name"],
                               "chunk": {"sent": chunk["size"], "units": chunk["units"]["sent"]}}
        for key in ("built", "skipped", "recipes_set", "recipes_failed", "remaining"):
            lst = rep.get(key)
            lst = lst if isinstance(lst, list) else []
            out["chunk"][key] = len(lst)
            if key == "built":  # brief: which entry, what, its unit_number (at most 40);
                # belts, pipes and poles only counted (chunk.built), as in brief_build_report
                rows = [x for x in lst if isinstance(x, dict)
                        and not shaping.LINEAR.search(str(x.get("name", "")))]
                out[key] = [{k: v for k, v in plans.plan_ref(x, cmap).items()
                             if k in ("index", "line", "tile", "name", "unit_number")}
                            for x in rows[:BUILT_LISTED]]
                if len(rows) > BUILT_LISTED:
                    out["built_listed"] = BUILT_LISTED
            elif key == "recipes_failed":
                out[key] = [plans.plan_ref(x, cmap) for x in lst if isinstance(x, dict)]
        if isinstance(rep.get("failed"), dict):
            out["failed"] = plans.plan_ref(rep["failed"], cmap)
        for key in ("detail", "walked", "ticks", "missing_items", "picked_up", "left_on_ground"):
            if rep.get(key) not in (None, {}, []):
                out[key] = rep[key]
        if isinstance(rep.get("module_items"), dict):
            mi = dict(rep["module_items"])
            if isinstance(mi.get("failed"), list):
                mi["failed"] = [plans.plan_ref(x, cmap) for x in mi["failed"]
                                if isinstance(x, dict)]
            out["module_items"] = mi
        if result.get("status") != protocol.S_YIELDED:
            self._chunk = None
            try:
                gd = await self.gamedata()
                world = await self._plan_world(gd, chunk["plan"])
                me = await self.game.observe_self()
                inventory = me.get("inventory") if isinstance(me.get("inventory"), dict) else {}
                after = plans.next_chunk(gd, chunk["plan"], world, inventory,
                                         me.get("position") or {})
            except (ValueError, ArgError, GameError, RconUnavailable) as e:
                after = None
                out["progress"] = None
                out["progress_unread"] = f"the world could not be read after the command " \
                                         f"({e}): plan_bill or build_plan again shows it"
            if after is not None:
                prog = after["progress"]
                out["progress"] = prog
                out["built_now"] = prog["built"] - chunk["before"]["built"]
                if not prog["done"]:
                    out["next_missing"] = _capped_map(after["next_missing"])
                    out["next"] = ("call build_plan with this plan_name again to build the next "
                                   "part" if after["entities"] or after["lines"] else
                                   "what is left needs items you don't hold: next_missing")
        else:
            out["next"] = "continue_command to go on building this part"
        for key in ("built", "recipes_failed"):
            while len(dumps(out)) > RESULT_BYTES - 500 and out.get(key):
                out[key].pop()
                out[f"{key}_listed"] = len(out[key])
        result = dict(result)
        result["report"] = out
        return shaping.drop_trivial_events(result)

    @staticmethod
    def _whole(args: dict, key: str, lo: int, hi: int, default: int | None = None) -> int:
        if not _given(args, key):
            if default is None:
                raise ArgError("bad_args", f"{key} is required: a whole number from {lo} to {hi}")
            return default
        v = args[key]
        if not _is_int(v) or not lo <= v <= hi:
            raise ArgError("bad_args", f"{key} must be a whole number from {lo} to {hi}, "
                           f"got {v!r}")
        return int(v)

    def _save_as(self, args: dict) -> str | None:
        return self._name_arg(args, "save_as") if _given(args, "save_as") else None

    async def _plan_result(self, gd: GameData, plan: dict, save_as: str | None = None,
                           check: dict | None = None) -> dict:
        """A plan a tool made: inline ({plan, footprint}), or with save_as stored under that
        name (with its plan_check result) and only a summary returned."""
        n = len(plan.get("entities", [])) + len(plan.get("lines", []))
        if save_as is None:
            if n > MAX_PLAN_ENTITIES:
                raise ArgError("bad_args", f"the result would hold {n} entries, more than "
                               f"{MAX_PLAN_ENTITIES} (an inline plan's cap): give save_as to "
                               f"store it (up to {MAX_STORED_ENTRIES}), or make fewer copies")
            out = {"plan": plan, "footprint": geometry.area(gd, plan)}
            if len(dumps(out)) > RESULT_BYTES:
                out["note"] = "a large plan: save_as stores it and returns a summary instead"
            return out
        saved = await self._save_plan(gd, save_as, plan, check)
        c = saved["check"]
        return {"saved": saved["saved"], "replaced": saved["replaced"],
                "summary": saved["summary"],
                "check": plans.check_summary(c) if "skipped" not in c else c}

    async def _where(self, args: dict) -> dict:
        name = args.get("name")
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"name must be an entity name like \"inserter\", "
                           f"got {name!r}")
        if not _given(args, "x") or not _given(args, "y"):
            raise ArgError("bad_args", "x and y are required (`where` computes one placement's "
                           "footprint at x, y; to find existing entities, use `scan`)")
        x, y = _number(args, "x"), _number(args, "y")
        direction = args.get("direction", "north")
        if direction not in DIRECTIONS:
            raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                           f"got {direction!r}")
        gd = await self.gamedata()
        try:
            return {"status": "ok", **geometry.where(gd, name, x, y, direction)}
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None

    async def _plan_transform(self, args: dict) -> dict:
        plan, _ = self._plan_source(args)
        save_as = self._save_as(args)
        dx = self._whole(args, "dx", -MAX_SHIFT, MAX_SHIFT, 0)
        dy = self._whole(args, "dy", -MAX_SHIFT, MAX_SHIFT, 0)
        rotate = args.get("rotate", 0)
        if rotate not in ROTATIONS_DEG or isinstance(rotate, bool):
            raise ArgError("bad_args", f"rotate must be 0, 90, 180 or 270, got {rotate!r}")
        mirror = args.get("mirror", False)
        if not isinstance(mirror, bool):
            raise ArgError("bad_args", f"mirror must be true or false, got {mirror!r}")
        gd = await self.gamedata()
        try:
            out = geometry.transform(gd, plan, dx, dy, int(rotate), mirror)
            result = {"status": "ok", **await self._plan_result(gd, out, save_as)}
            if mirror:
                warnings = geometry.mirror_warnings(gd, plan)
                if warnings:
                    result["mirror_warnings"] = warnings
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        return result

    async def _plan_tile(self, args: dict) -> dict:
        plan, _ = self._plan_source(args)
        save_as = self._save_as(args)
        copies = self._whole(args, "copies", 1, MAX_TILE_COPIES)
        dx = self._whole(args, "dx", -MAX_SHIFT, MAX_SHIFT)
        dy = self._whole(args, "dy", -MAX_SHIFT, MAX_SHIFT)
        if dx == 0 and dy == 0:
            raise ArgError("bad_args", "dx and dy can't both be 0: the copies would stack")
        n = (len(plan.get("entities", [])) + len(plan.get("lines", []))) * copies
        cap = MAX_STORED_ENTRIES if save_as else MAX_PLAN_ENTITIES
        if n > cap:
            raise ArgError("bad_args", f"the result would hold {n} entries, more than {cap}"
                           + (" (a stored plan's cap)" if save_as else
                              f" (an inline plan's cap): give save_as to store it (up to "
                              f"{MAX_STORED_ENTRIES})") + ", or make fewer copies")
        gd = await self.gamedata()
        try:
            seam = geometry.tiles_cleanly(gd, plan, dx, dy)
            out = geometry.tile(gd, plan, copies, dx, dy)
            return {"status": "ok", **await self._plan_result(gd, out, save_as), "seam": seam}
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None

    async def _plan_footprint(self, args: dict) -> dict:
        plan, _ = self._plan_source(args)
        gd = await self.gamedata()
        try:
            return {"status": "ok", **geometry.area(gd, plan)}
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None

    @staticmethod
    def _inputs_arg(args: dict) -> dict | None:
        """inputs {key: {item: per second, lane?} | [...]} as flow takes them, checked."""
        if not _given(args, "inputs"):
            return None
        inputs = args["inputs"]
        if not isinstance(inputs, dict) or not 1 <= len(inputs) <= MAX_RATE_INPUTS:
            raise ArgError("bad_args", f"inputs must be an object of 1 to {MAX_RATE_INPUTS} "
                           "entries {\"entities[3]\" | \"x,y\": {item: per second, lane?}}, "
                           f"got {inputs!r}")
        try:
            parsed = flow.parse_inputs(inputs)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if len(parsed) > MAX_RATE_INPUTS:
            raise ArgError("bad_args", f"at most {MAX_RATE_INPUTS} inputs in all")
        for key, _, items in parsed:
            for item, rate in items.items():
                if not PROTOTYPE_NAME_RE.match(item):
                    raise ArgError("bad_args", f"inputs[{key}]: item names like \"iron-plate\", "
                                   f"got {item!r}")
                if rate > MAX_INPUT_RATE:
                    raise ArgError("bad_args", f"inputs[{key}].{item}: at most "
                                   f"{MAX_INPUT_RATE:g} per second, got {rate!r}")
        return inputs

    async def _world_box(self, box: dict) -> dict:
        x1, y1 = box["x1"] - CHECK_MARGIN, box["y1"] - CHECK_MARGIN
        x2, y2 = box["x2"] + CHECK_MARGIN, box["y2"] + CHECK_MARGIN
        if x2 - x1 > MAX_CHECK_SIDE or y2 - y1 > MAX_CHECK_SIDE:
            raise ArgError("bad_args", f"the plan (with its {CHECK_MARGIN}-tile margin) spans "
                           f"{x2 - x1} x {y2 - y1} tiles; the ground is read for at most "
                           f"{MAX_CHECK_SIDE} per side: check it in parts")
        return await self.game.tiles(x1, y1, x2, y2)

    async def _plan_rates(self, args: dict) -> dict:
        plan, _ = self._plan_source(args)
        inputs = self._inputs_arg(args)
        tiled = None
        if _given(args, "tiled"):
            t = args["tiled"]
            if not isinstance(t, dict) or set(t) - {"copies", "dx", "dy"}:
                raise ArgError("bad_args", f"tiled must be an object {{copies, dx, dy}} (copies "
                               f"2 to {MAX_TILE_COPIES}, whole tiles from one copy to the "
                               f"next), got {t!r}")
            k = self._whole(t, "copies", 1, MAX_TILE_COPIES)
            dx = self._whole(t, "dx", -MAX_SHIFT, MAX_SHIFT, 0)
            dy = self._whole(t, "dy", -MAX_SHIFT, MAX_SHIFT, 0)
            if dx == 0 and dy == 0:
                raise ArgError("bad_args", "tiled: dx and dy can't both be 0: the copies would "
                               "stack")
            tiled = (k, dx, dy)
        gd = await self.gamedata()
        try:
            whole = geometry.tile(gd, plan, tiled[0], *tiled[1:]) if tiled else plan
            box = geometry.bbox(gd, whole)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if box is None:
            raise ArgError("bad_args", "plan has no entities")
        world = None
        drills = any(gd.entities.get(e["name"]) is not None and
                     gd.entities[e["name"]].type == "mining-drill"
                     for e in plan.get("entities", []))
        if drills:  # the ore under the drills
            world = await self._world_box(box)
        try:
            if tiled:
                result = flow.estimate_tiled(gd, plan, *tiled, inputs=inputs, world=world)
            else:
                result = flow.estimate(gd, plan, inputs, world)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        return {"status": "ok", **_fit_rates(result)}

    async def _plan_check(self, args: dict) -> dict:
        plan, _ = self._plan_source(args)
        inputs = self._inputs_arg(args)
        context = args.get("context")
        if context is not None and context not in CHECK_CONTEXTS:
            raise ArgError("bad_args", f"context must be \"world\" (or left out), got "
                           f"{context!r}")
        tiled = None
        if _given(args, "tiled"):
            t = args["tiled"]
            if not isinstance(t, dict) or set(t) - {"dx", "dy"}:
                raise ArgError("bad_args", f"tiled must be an object {{dx, dy}} (whole tiles "
                               f"from one copy to the next), got {t!r}")
            dx = self._whole(t, "dx", -MAX_SHIFT, MAX_SHIFT, 0)
            dy = self._whole(t, "dy", -MAX_SHIFT, MAX_SHIFT, 0)
            if dx == 0 and dy == 0:
                raise ArgError("bad_args", "tiled: dx and dy can't both be 0: the copies would "
                               "stack")
            tiled = (dx, dy)
        gd = await self.gamedata()
        try:
            whole = geometry.tile(gd, plan, 2, *tiled) if tiled else plan
            box = geometry.bbox(gd, whole)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if box is None:
            raise ArgError("bad_args", "plan has no entities")
        world = await self._world_box(box)
        if context == "world":  # the ground's area, widened for poles' wires where it can be
            a, m = world["area"], CONTEXT_MARGIN - CHECK_MARGIN
            c = (a["x1"] - m, a["y1"] - m, a["x2"] + m, a["y2"] + m)
            if c[2] - c[0] > MAX_CHECK_SIDE or c[3] - c[1] > MAX_CHECK_SIDE:
                c = (a["x1"], a["y1"], a["x2"], a["y2"])
            world["context"] = await self.game.world_context(*c)
        try:
            if tiled:
                result = validate.validate_tiling(gd, plan, *tiled, world=world, inputs=inputs)
            else:
                result = validate.validate(gd, plan, world, inputs)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if world.get("truncated") or (world.get("context") or {}).get("truncated"):
            result["stats"]["world_truncated"] = True
        return {"status": "ok", **_fit(result)}

    async def _route(self, args: dict) -> dict:
        kind = args.get("kind")
        if kind not in ("belt", "pipe"):
            raise ArgError("bad_args", f"kind must be belt or pipe, got {kind!r}")
        ends = {}
        goal = args.get("goal")
        if kind == "belt" and isinstance(goal, dict) and "join" in goal:
            args = {**args, "goal": await self._join_goal(goal)}
        for key in ("start", "goal"):
            p = args.get(key)
            if key == "goal" and isinstance(p, dict) and "join" in p:
                ends[key] = p
                continue
            if not isinstance(p, dict) or set(p) - {"x", "y", "direction"} or \
                    not _is_number(p.get("x")) or not _is_number(p.get("y")):
                raise ArgError("bad_args", f"{key} must be {{x, y, direction?}} (numbers; "
                               f"direction north / east / south / west), got {p!r}")
            if _given(p, "direction") and p["direction"] not in DIRECTIONS:
                raise ArgError("bad_args", f"{key}.direction must be one of "
                               f"{', '.join(DIRECTIONS)}, got {p['direction']!r}")
            ends[key] = p
        tier = args.get("tier")
        if tier is not None and (not isinstance(tier, str) or not PROTOTYPE_NAME_RE.match(tier)):
            raise ArgError("bad_args", f"tier must be an entity name, got {tier!r}")
        ore = args.get("ore", "avoid")
        if ore not in ("avoid", "allow"):
            raise ArgError("bad_args", f"ore must be avoid or allow, got {ore!r}")
        avoid = None
        if _given(args, "avoid"):
            if isinstance(args["avoid"], str):  # a stored plan's name
                avoid, _ = self._plan_source({"plan_name": args["avoid"]})
            else:
                avoid = self._plan_arg({"plan": args["avoid"]})
        save_as = self._save_as(args)
        margin = route.MARGIN
        gp = ends["goal"].get("join") or ends["goal"]
        box = {"x1": math.floor(min(ends["start"]["x"], gp["x"])) - margin,
               "y1": math.floor(min(ends["start"]["y"], gp["y"])) - margin,
               "x2": math.floor(max(ends["start"]["x"], gp["x"])) + margin + 1,
               "y2": math.floor(max(ends["start"]["y"], gp["y"])) + margin + 1}
        if box["x2"] - box["x1"] > MAX_CHECK_SIDE or box["y2"] - box["y1"] > MAX_CHECK_SIDE:
            raise ArgError("bad_args", f"start and goal are too far apart to route at once (the "
                           f"ground is read for at most {MAX_CHECK_SIDE} tiles per side, "
                           f"{margin} around them): route it in parts")
        gd = await self.gamedata()
        world = await self.game.tiles(box["x1"], box["y1"], box["x2"], box["y2"])
        try:
            result = route.route(gd, kind, ends["start"], ends["goal"], world=world, avoid=avoid,
                                 tier=tier, ore=ore, margin=margin)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if "error" in result:
            return {"status": "error", "reason": result.pop("error"), **result}
        if world.get("truncated"):
            result["world_truncated"] = True
        if save_as is not None:
            saved = await self._plan_result(gd, result.pop("plan"), save_as, result["check"])
            result = {**result, **saved, "check": saved["check"]}
            return {"status": "ok", **result}
        check = result["check"]
        for key in ("warnings", "errors"):
            while len(dumps(result)) > RESULT_BYTES and check[key]:
                check[key].pop()
                check[f"{key}_listed"] = len(check[key])
        return {"status": "ok", **result}

    async def _join_goal(self, goal: dict) -> dict:
        """route's goal {join: unit_number | {x, y}, lane} with the joined belt's position."""
        if set(goal) - {"join", "lane"}:
            raise ArgError("bad_args", f"a join goal is {{join, lane}}, got {goal!r}")
        lane = goal.get("lane")
        if lane not in ("left", "right"):
            raise ArgError("bad_args", f"goal.lane must be left or right (looking along the "
                           f"joined belt's direction), got {lane!r}")
        j = goal["join"]
        if _is_int(j) and j > 0:
            try:
                e = await self.game.entity({"unit_number": j})
            except GameError as err:
                raise ArgError("bad_args", f"goal.join: {err}") from None
            pos = e.get("position") if isinstance(e, dict) else None
            if not (isinstance(pos, dict) and _is_number(pos.get("x"))):
                raise ArgError("bad_args", f"goal.join: no position for unit_number {j}")
            return {"join": {"x": pos["x"], "y": pos["y"]}, "lane": lane}
        if isinstance(j, dict) and _is_number(j.get("x")) and _is_number(j.get("y")):
            return {"join": {"x": j["x"], "y": j["y"]}, "lane": lane}
        raise ArgError("bad_args", f"goal.join must be a belt's unit_number or {{x, y}}, got {j!r}")

    async def _rail_line(self, args: dict) -> dict:
        ends = {}
        for key in ("start", "goal"):
            p = args.get(key)
            if not isinstance(p, dict) or set(p) - {"x", "y", "direction"} or \
                    not _is_number(p.get("x")) or not _is_number(p.get("y")):
                raise ArgError("bad_args", f"{key} must be {{x, y, direction}} (numbers; "
                               f"direction one of the 16 names, e.g. east, southeast), got {p!r}")
            if _given(p, "direction") and p["direction"] not in DIRECTIONS16:
                raise ArgError("bad_args", f"{key}.direction must be one of "
                               f"{', '.join(DIRECTIONS16)}, got {p['direction']!r}")
            ends[key] = p
        if not _given(ends["start"], "direction"):
            raise ArgError("bad_args", "start.direction is required (the way the track heads)")
        margin = rail.MARGIN
        box = {"x1": math.floor(min(ends["start"]["x"], ends["goal"]["x"])) - margin,
               "y1": math.floor(min(ends["start"]["y"], ends["goal"]["y"])) - margin,
               "x2": math.floor(max(ends["start"]["x"], ends["goal"]["x"])) + margin + 1,
               "y2": math.floor(max(ends["start"]["y"], ends["goal"]["y"])) + margin + 1}
        if box["x2"] - box["x1"] > MAX_CHECK_SIDE or box["y2"] - box["y1"] > MAX_CHECK_SIDE:
            raise ArgError("bad_args", f"start and goal are too far apart to lay at once (the "
                           f"ground is read for at most {MAX_CHECK_SIDE} tiles per side, "
                           f"{margin} around them): lay it in parts; each result's end is where "
                           "the next part starts")
        gd = await self.gamedata()
        world = await self.game.tiles(box["x1"], box["y1"], box["x2"], box["y2"])
        try:
            result = rail.rail_line(gd, ends["start"], ends["goal"], world=world, margin=margin)
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        if "error" in result:
            return {"status": "error", "reason": result.pop("error"), **result}
        if world.get("truncated"):
            result["world_truncated"] = True
        return {"status": "ok", **result}

    # -------------------------------------------------------------- the script tools
    # Claude's layout code (plan_script). The code is data here: it is parsed by the AST gate
    # (planning/sandbox/gate.py) and run only by planning/script.run, in the sandbox child.
    # No game time passes; a run is awaited and never blocks RCON polling.

    def _script_handlers(self) -> dict[str, Callable[[dict], Awaitable[dict]]]:
        return {"script_save": self._script_save, "script_edit": self._script_edit,
                "place_block": self._place_block,
                "script_run": self._script_run,
                "script_show": self._script_show, "script_list": self._script_list,
                "script_delete": self._script_delete}

    def _scripts(self) -> plan_script.ScriptStore:
        """Claude's scripts for this game (its lineage: runs.Run.scripts_dir)."""
        return plan_script.ScriptStore(self.run_record.scripts_dir)

    @staticmethod
    def _script_name(args: dict, key: str = "name") -> str:
        try:
            return plan_script.ScriptStore.check_name(args.get(key))
        except ValueError as e:
            raise ArgError("bad_args", f"{key}: {e}") from None

    def _load_script(self, name: str) -> dict:
        store = self._scripts()
        try:
            return store.load(name)
        except KeyError:
            known = store.names()
            raise ArgError("no_such_script", f"no stored script named {name!r}" + (
                f" (yours: {', '.join(known[:30])})" if known else
                " (none stored in this game yet: script_save one)")) from None

    @staticmethod
    def _bool_arg(args: dict, key: str, default: bool) -> bool:
        v = args.get(key, default)
        if v is None:
            return default
        if not isinstance(v, bool):
            raise ArgError("bad_args", f"{key} must be true or false, got {v!r}")
        return v

    @staticmethod
    def _script_failed(res: dict, head: dict) -> dict:
        """A run that gave no plan, as Claude sees it: reason, detail, error {kind, message,
        line?, traceback? (the script's own frames, trimmed by the child)}, printed?."""
        raw = res.get("error") if isinstance(res.get("error"), dict) else {}
        err = {k: raw[k] for k in ("kind", "message", "line", "traceback")
               if raw.get(k) is not None}
        out: dict[str, Any] = {"status": "error", "reason": res.get("reason") or "script_error",
                               "detail": str(err.get("message", ""))[:300], **head,
                               "error": err}
        for k in ("printed", "printed_cut", "cpu_ms"):
            if res.get(k) is not None:
                out[k] = res[k]
        return out

    async def _script_save(self, args: dict) -> dict:
        name = self._script_name(args)
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ArgError("bad_args", "code must be Python source (a string) defining "
                           "layout(params)")
        try:
            size = len(code.encode("utf-8"))
        except UnicodeEncodeError:
            raise ArgError("bad_args", "code is not valid UTF-8 text") from None
        limit = plan_script.LIMITS.code_bytes
        if size > limit:
            raise ArgError("bad_args", f"code is {size} bytes; at most {limit}: nothing stored")
        schema = None
        if _given(args, "params_schema"):
            try:
                schema = plan_script.check_schema(args["params_schema"])
            except ValueError as e:
                raise ArgError("bad_args", str(e)) from None
            if len(dumps(schema).encode("utf-8")) > MAX_SCHEMA_BYTES:
                raise ArgError("bad_args", f"params_schema is over {MAX_SCHEMA_BYTES} bytes of "
                               "JSON: shorten its docs or choices")
        try:
            iface = blocks.check_interface(args.get("interface"))
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        kind = args.get("kind")
        if kind is not None and kind not in BLOCK_KINDS:
            raise ArgError("bad_args", f"kind must be one of {', '.join(BLOCK_KINDS)}, got "
                           f"{kind!r}")
        rejected = plan_script.gate_check(code, name)
        if rejected:
            err = rejected["error"]
            where = f"line {err['line']}: " if err.get("line") else ""
            return {"status": "error", "reason": "bad_args",
                    "detail": f"{where}{err.get('message')} (nothing stored)", "error": err}
        found = await self._probe_script(code, schema, name)
        plan_at, origin_at = found.pop("plan", None), found.pop("origin_at", None)
        try:
            rec, replaced = self._scripts().save(
                name, code, schema, args.get("doc"), saved_tick=self.game.last_tick,
                interface=iface, kind=kind, probe=found.get("probe"), shape=found.get("shape"))
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        self.run_record.timeline.record("script_saved", name=name, bytes=size,
                                        code_sha256=rec["code_sha256"])
        out: dict[str, Any] = {"status": "ok", "saved": name, "replaced": replaced,
                               "version": rec["version"], "code_sha256": rec["code_sha256"],
                               "params": list(schema) if schema is not None else None,
                               "gate": "ok"}
        out.update(self._block_note(rec))
        if (rec.get("probe") or {}).get("block") and rec.get("kind") != "one-off" \
                and plan_at is not None and origin_at is not None:
            out.update(await self._book_store(rec, plan_at, origin_at))
        return out

    @staticmethod
    def book_label(name: str, version: int) -> str:
        return f"{name} v{version}"

    async def _book_store(self, rec: dict, plan: dict, origin: tuple[float, float]) -> dict:
        """The block's plan at its defaults as the blueprint "<name> v<version>" in the
        character's Components book (actions/blueprints.lua), sent in parts: {book: label} or
        {book_error: why} (the save stands either way)."""
        label = self.book_label(rec["name"], rec["version"])
        sig = blocks.signature(rec)
        desc = "; ".join(x for x in (
            "makes " + ", ".join(sig["makes"]) if sig.get("makes") else "",
            "in " + ", ".join(sig["in"]) if sig.get("in") else "",
            "out " + ", ".join(sig["out"]) if sig.get("out") else "",
            f"size {sig['size']}" if sig.get("size") else "",
            f"origin {blocks.fmt_num(origin[0])},{blocks.fmt_num(origin[1])}") if x)
        icon = ((rec.get("interface") or {}).get("out") or [{}])[0].get("item") or \
            ((rec.get("shape") or {}).get("makes") or [None])[0]
        ents, lines = list(plan.get("entities") or []), list(plan.get("lines") or [])
        parts = [{"entities": ents[i:i + BOOK_ENTITIES]}
                 for i in range(0, len(ents), BOOK_ENTITIES)] + [{"lines": [ln]} for ln in lines]
        for i, part in enumerate(parts):
            args = {"label": label, "origin": {"x": origin[0], "y": origin[1]}, **part}
            if i == 0:
                args["description"] = desc[:500]
                if icon:
                    args["icon"] = icon
            else:
                args["append"] = True
            res = self._action_result(await self.game.run_command(
                protocol.BLUEPRINT_STORE, args, **self._wait_kwargs()))
            if res.get("status") != protocol.S_FINISHED:
                why = (res.get("report") or {}).get("detail") or res.get("detail") or \
                    res.get("reason")
                return {"book_error": f"not stored in the Components book: {why}"}
        with contextlib.suppress(KeyError):
            store = self._scripts()
            had = store.load(rec["name"]).get("book") or []
            store.update(rec["name"], book=sorted(set(had) | {label}))
        return {"book": label}

    async def _script_edit(self, args: dict) -> dict:
        """Replace text in a stored script's code and save it as script_save does (under
        save_as when given, else as the next version of the same name); its schema, doc,
        interface and kind kept unless given. All edits or none."""
        name = self._script_name(args)
        rec = self._load_script(name)
        edits = args.get("edits")
        if not isinstance(edits, list) or not edits or len(edits) > MAX_SCRIPT_EDITS:
            raise ArgError("bad_args", f"edits must be a list of 1 to {MAX_SCRIPT_EDITS} "
                           "{old, new} objects")
        code = rec["code"]
        for i, e in enumerate(edits):
            if not isinstance(e, dict) or set(e) != {"old", "new"} or not isinstance(
                    e["old"], str) or not isinstance(e["new"], str) or not e["old"]:
                raise ArgError("bad_args", f"edits[{i}] must be {{old, new}}: two strings, old "
                               "not empty")
            n = code.count(e["old"])
            if n != 1:
                raise ArgError("bad_args", f"edits[{i}].old occurs {n} times in {name} (after "
                               "the edits before it); it must occur exactly once: nothing "
                               "saved" + ("" if n else " (script_show shows the code)"))
            code = code.replace(e["old"], e["new"], 1)
        target = self._script_name(args, "save_as") if _given(args, "save_as") else name
        save = {"name": target, "code": code}
        for key in ("params_schema", "doc", "interface", "kind"):
            v = args[key] if _given(args, key) else rec.get(key)
            if v is not None:
                save[key] = v
        out = await self._script_save(save)
        if out.get("status") == "ok":
            out["edits"] = len(edits)
        return out

    async def _probe_script(self, code: str, schema: dict | None, name: str) -> dict:
        """{probe, shape}: blocks.probe of the script (run at its defaults and with its origin
        moved) and the shape of its plan at its defaults; {} when the sandbox or the game data
        can't be had (the save goes on without)."""
        try:
            gd = await self.gamedata()
            facts = plan_script.facts(gd)
            params = plan_script.check_params(schema, {}) if schema is not None else {}
        except Exception:  # noqa: BLE001 - a probe never stops a save
            return {}

        async def run(p: dict) -> dict | None:
            try:
                p = plan_script.check_params(schema, p) if schema is not None else p
                res = await plan_script.run(code, p, facts, name=name)
                if res.get("status") != "ok":
                    return None
                return plan_script.canonical_plan(res["plan"])
            except (ValueError, KeyError, TypeError):
                return None

        try:
            found = await blocks.probe(code, schema, params, run)
        except Exception:  # noqa: BLE001
            return {}
        plan, used = found.pop("plan", None), found.pop("params", None) or params
        out: dict[str, Any] = {"probe": found}
        if plan is not None:
            out["plan"] = plan
            with contextlib.suppress(Exception):
                origin = blocks.origin_of(blocks.origin_params(code, schema), used)
                out["origin_at"] = origin
                out["shape"] = blocks.shape(gd, plan, origin)
        return out

    def _block_note(self, rec: dict) -> dict:
        """What script_save says of a script as a block: block {origin, size, makes} and what
        it still lacks, one_off (why, what to do), and similar (scripts it may duplicate)."""
        probe = rec.get("probe") or {}
        shape = rec.get("shape") or {}
        out: dict[str, Any] = {}
        if rec.get("kind") != "one-off":
            if probe.get("block"):
                out["block"] = {"origin": probe.get("origin"),
                                **{k: shape[k] for k in ("size", "makes") if shape.get(k)}}
                if not rec.get("interface"):
                    out["block"]["interface"] = ("not declared: give interface {in, out} "
                                                 "(item, at [dx, dy] from the origin, rate)")
            elif probe.get("block") is False:
                out["one_off"] = f"{probe.get('why')}: {blocks.NOTE_ONE_OFF}"
            elif probe.get("why"):
                out["block_unchecked"] = probe["why"]
        others = [r for r in self._scripts().records() if r["name"] != rec["name"]]
        for group in blocks.duplicates([rec] + others, limit=50):
            if rec["name"] in group:
                out["similar"] = [n for n in group if n != rec["name"]][:6]
                out["similar_ask"] = ("one block written again? place a copy or save a version "
                                      "with a parameter instead of a new script")
                break
        return out

    async def _backfill_probes(self, limit: int) -> None:
        """Probe up to `limit` stored scripts saved before probes existed (no probe field)."""
        store = self._scripts()
        done = 0
        for rec in store.records():
            if done >= limit:
                break
            if "probe" in rec:
                continue
            found = await self._probe_script(rec["code"], rec.get("params_schema"), rec["name"])
            if not found:
                return
            with contextlib.suppress(KeyError):
                store.update(rec["name"], probe=found.get("probe"), shape=found.get("shape"))
            done += 1

    async def _blocks_retro(self) -> dict | None:
        """The retrospective's `blocks` item (blocks.retro_item), shown when it changed since
        it was last shown or every BLOCKS_RETRO_REPEAT-th retrospective."""
        await self._backfill_probes(PROBE_BACKFILL)
        item = blocks.retro_item(self._scripts().records())
        if item is None:
            return None
        key = dumps({k: item.get(k) for k in ("duplicates", "one_offs")})
        self._blocks_quiet = getattr(self, "_blocks_quiet", 0) + 1
        if key == getattr(self, "_blocks_shown", None) and \
                self._blocks_quiet < BLOCKS_RETRO_REPEAT:
            return None
        self._blocks_shown, self._blocks_quiet = key, 0
        return item

    def _count_placement(self, plan_name: str) -> None:
        """A stored plan that a script made was built (some of it): one more copy of that
        script, counted once per plan_sha256."""
        with contextlib.suppress(Exception):
            rec = self._load(plan_name)
            src = plans.source_of(rec)
            if src:
                box = (rec.get("summary") or {}).get("bbox") or {}
                at = [round((box["x1"] + box["x2"]) / 2, 1), round((box["y1"] + box["y2"]) / 2, 1)] \
                    if all(k in box for k in ("x1", "y1", "x2", "y2")) else None
                self._scripts().record_placement(src["script"], src["plan_sha256"], plan_name,
                                                 self.game.last_tick, at)

    async def _script_check(self, gd: GameData, plan: dict, tiled: tuple | None,
                            inputs: Any) -> dict:
        """plan_check's verdict on a script's plan (with tiled: two copies and the seam), or
        {ok: None, skipped: why} when the ground can't be read for it in one go."""
        try:
            whole = geometry.tile(gd, plan, 2, *tiled) if tiled else plan
            box = geometry.bbox(gd, whole)
        except ValueError as e:
            raise ArgError("bad_result", str(e)) from None
        if box is None:
            return {"ok": None, "skipped": "the plan has no entities to check"}
        try:
            world = await self._world_box(box)
        except ArgError as e:
            return {"ok": None, "skipped": e.detail}
        try:
            if tiled:
                result = validate.validate_tiling(gd, plan, *tiled, world=world, inputs=inputs)
            else:
                result = validate.validate(gd, plan, world, inputs)
        except ValueError as e:
            raise ArgError("bad_result", str(e)) from None
        if world.get("truncated"):
            result.setdefault("stats", {})["world_truncated"] = True
        return result

    async def _script_rates(self, gd: GameData, plan: dict, inputs: Any) -> dict:
        """plan_rates' estimate of a script's plan (the ore under its drills read when it has
        any), its lists shortened to fit."""
        world = None
        if any(gd.entities.get(e["name"]) is not None and
               gd.entities[e["name"]].type == "mining-drill" for e in plan.get("entities", [])):
            box = geometry.bbox(gd, plan)
            try:
                world = await self._world_box(box) if box else None
            except ArgError as e:
                return {"skipped": e.detail}
        try:
            return _fit_rates(flow.estimate(gd, plan, inputs, world))
        except ValueError as e:
            return {"skipped": str(e)}

    @staticmethod
    def _check_brief(c: dict) -> dict:
        if "skipped" in c:
            return c
        brief = plans.check_summary(c)
        if c.get("ok") is False:
            errors = c.get("errors") or []
            brief["first_errors"] = errors[:SCRIPT_CHECK_ERRORS]
            if len(errors) > SCRIPT_CHECK_ERRORS:
                brief["errors_listed"] = SCRIPT_CHECK_ERRORS
        if (c.get("stats") or {}).get("world_truncated"):
            brief["world_truncated"] = True
        return brief

    async def _script_run(self, args: dict) -> dict:
        has_name, has_code = _given(args, "name"), _given(args, "code")
        if has_name == has_code:
            raise ArgError("bad_args", "give name (one of your stored scripts) or code (a trial "
                           "run, not stored), exactly one")
        rec = None
        if has_name:
            name: str | None = self._script_name(args)
            rec = self._load_script(name)
            code, schema = rec["code"], rec.get("params_schema")
        else:
            name, code, schema = None, args["code"], None
            if not isinstance(code, str):
                raise ArgError("bad_args", "code must be Python source (a string) defining "
                               "layout(params)")
        try:
            params = plan_script.check_params(schema, args.get("params"))
        except ValueError as e:
            raise ArgError("bad_args", str(e)) from None
        save_as = self._save_as(args)
        check = self._bool_arg(args, "check", True)
        want_rates = self._bool_arg(args, "rates", False)
        show_plan = self._bool_arg(args, "show_plan", False)
        inputs = self._inputs_arg(args)
        tiled = None
        if _given(args, "tiled"):
            t = args["tiled"]
            if not isinstance(t, dict) or set(t) - {"dx", "dy"}:
                raise ArgError("bad_args", f"tiled must be an object {{dx, dy}} (whole tiles "
                               f"from one copy to the next), got {t!r}")
            dx = self._whole(t, "dx", -MAX_SHIFT, MAX_SHIFT, 0)
            dy = self._whole(t, "dy", -MAX_SHIFT, MAX_SHIFT, 0)
            if dx == 0 and dy == 0:
                raise ArgError("bad_args", "tiled: dx and dy can't both be 0: the copies would "
                               "stack")
            if not check:
                raise ArgError("bad_args", "tiled is part of the check: leave out check false")
            tiled = (dx, dy)
        gd = await self.gamedata()
        res = await plan_script.run(code, params, plan_script.facts(gd), name=name or TRIAL)
        head: dict[str, Any] = {"script": name} if name else {"trial": True}
        if res.get("status") != "ok":
            return self._script_failed(res, head)
        try:
            canon = plan_script.canonical_plan(res["plan"])
            plan = self._plan_arg({"plan": canon}, MAX_STORED_ENTRIES)
            info = plans.summary(gd, plan)
        except (plan_script.BadResult, ValueError, KeyError, TypeError) as e:
            return self._script_failed({**res, "reason": "bad_result", "error": {
                "kind": "bad_result", "message": str(e)[:600]}}, head)
        except ArgError as e:
            return self._script_failed({**res, "reason": "bad_result", "error": {
                "kind": "bad_result", "message": e.detail[:600]}}, head)
        plan_sha = plan_script.plan_sha256(canon)
        entries = info["entries"]
        if show_plan and entries > MAX_PLAN_ENTITIES:
            raise ArgError("bad_args", f"show_plan returns at most {MAX_PLAN_ENTITIES} entries "
                           f"and this plan has {entries}: run it with save_as and read it with "
                           "plan_show (in parts), or without show_plan")
        try:
            checked = await self._script_check(gd, plan, tiled, inputs) if check else None
        except ArgError as e:
            return self._script_failed({**res, "reason": e.reason, "error": {
                "kind": e.reason, "message": e.detail[:600]}}, head)
        out: dict[str, Any] = {"status": "ok", **head, "params": params,
                               "plan_sha256": plan_sha, "code_sha256": res["code_sha256"],
                               "summary": info,
                               "check": self._check_brief(checked) if checked is not None
                               else {"ok": None, "skipped": "check false"}}
        if want_rates:
            out["rates"] = await self._script_rates(gd, plan, inputs)
        if save_as is not None:
            source = plans.plan_source(name, params, res["code_sha256"], plan_sha) \
                if name else None
            if tiled:  # the store keeps the plan's own verdict: _save_plan checks it alone
                stored_check = None
            elif checked is not None:
                stored_check = checked
            else:
                stored_check = {"ok": None, "skipped": "script_run with check false"}
            saved = await self._save_plan(gd, save_as, plan, stored_check, inputs, source=source)
            out["saved"], out["replaced"] = saved["saved"], saved["replaced"]
        now = {"params": params, "plan_sha256": plan_sha, "entities": info["entities"],
               "check_ok": (checked or {}).get("ok"), "saved_as": save_as,
               "tick": self.game.last_tick, **{k: res.get(k) for k in plan_script.HASH_KEYS}}
        if rec is not None:
            before = plan_script.last_run(rec, params)
            if before and before.get("plan_sha256") and before["plan_sha256"] != plan_sha:
                out["differs_from_last"] = {
                    "plan_sha256_before": before["plan_sha256"],
                    "changed": plan_script.changed_hashes(before, now) or ["none recorded"]}
            try:
                self._scripts().record_run(name, now)
                rate = (out.get("rates") or {}).get("outputs") if want_rates else None
                if rate:  # the rate per copy script_list shows: the last rates run's outputs
                    top = sorted(rate.items(), key=lambda kv: -kv[1])[:3]
                    self._scripts().update(name, rate={k: v for k, v in top if v > 0} or None)
                if not rec.get("shape"):
                    with contextlib.suppress(Exception):
                        origin = blocks.origin_of(blocks.origin_params(code, schema), params)
                        self._scripts().update(name, shape=blocks.shape(gd, plan, origin))
            except KeyError:
                pass
        for k in ("printed", "printed_cut", "cpu_ms"):
            if res.get(k) is not None:
                out[k] = res[k]
        if show_plan:
            out["plan"] = plan
        elif len(dumps(out)) > SCRIPT_RESULT_BYTES:
            out = _trim(out, SCRIPT_RESULT_BYTES)
        return out

    async def _script_show(self, args: dict) -> dict:
        name = self._script_name(args)
        rec = self._load_script(name)
        lines = rec["code"].splitlines() or [""]
        total = len(lines)
        start = self._whole(args, "from_line", 1, total, 1)
        want = self._whole(args, "lines", 1, 10 ** 6, total)
        kept = rec["runs"][-SCRIPT_RUNS_SHOWN:]
        runs = [{k: r[k] for k in ("params", "plan_sha256", "entities", "check_ok",
                                   "saved_as", "tick") if r.get(k) is not None} for r in kept]
        out: dict[str, Any] = {"status": "ok", "name": name, "signature": blocks.signature(rec),
                               "doc": rec.get("doc"),
                               "code_sha256": rec.get("code_sha256"),
                               "saved_tick": rec.get("saved_tick"),
                               "params_schema": rec.get("params_schema"),
                               "runs": runs, "lines_total": total, "from_line": start}
        for shown, full in zip(runs, kept):  # older runs' params give way to their hash first
            if len(dumps(out)) <= SCRIPT_SHOW_BYTES // 2:
                break
            shown.pop("params", None)
            shown["params_sha256"] = full.get("params_sha256")
        room = SCRIPT_SHOW_BYTES - len(dumps(out)) - 40
        code: list[str] = []
        for ln in lines[start - 1:start - 1 + want]:
            cost = len(dumps(ln))  # the line as JSON, its quotes standing in for the \n
            if cost > room:
                if not code:  # always at least part of one line
                    code.append(ln[:max(200, room // 2)])
                    out["line_cut"] = True
                break
            code.append(ln)
            room -= cost
        end = start + len(code) - 1
        out["to_line"] = end
        out["code"] = "\n".join(code)
        if end < total:
            out["more"] = f"lines {end + 1} to {total} not shown: script_show with from_line " \
                          f"{end + 1}"
        return out

    async def _script_list(self, args: dict) -> dict:
        await self._backfill_probes(PROBE_BACKFILL)
        prefix, surface, near = self._list_filters(args)
        recs = listing.select(self._scripts().records(), prefix, surface, near,
                              listing.script_near)
        out: dict[str, Any] = {"status": "ok", "count": len(recs)}
        if not _given(args, "start") and not (prefix or surface or near):
            out.update(listing.families([r["name"] for r in recs]))
            top = sorted(recs, key=lambda r: (-blocks.placed_count(r),
                                              -(r.get("saved_tick") or 0), r["name"]))
            out["top"] = [listing.script_row(r) for r in top[:listing.SUMMARY_TOP]]
            one_offs = sum(1 for r in recs if (r.get("probe") or {}).get("block") is False
                           and r.get("kind") != "one-off")
            if one_offs:
                out["one_offs"] = one_offs
            if len(recs) > listing.SUMMARY_TOP:
                out["more"] = "rows: prefix, near {x, y, r}, surface or start"
            return out
        start = self._whole(args, "start", 1, max(1, len(recs)), 1)
        out["from"] = start
        return self._rows_page([listing.script_row(r) for r in recs], start, SCRIPT_LIST_CAP,
                               "scripts", out)

    async def _script_delete(self, args: dict) -> dict:
        name = self._script_name(args)
        try:
            in_book = self._scripts().load(name).get("book")
        except KeyError:
            in_book = None
        deleted = self._scripts().delete(name)
        out: dict[str, Any] = {"status": "ok", "name": name, "deleted": deleted}
        if deleted:
            self.run_record.timeline.record("script_deleted", name=name)
        if deleted and in_book:
            res = self._action_result(await self.game.run_command(
                protocol.BLUEPRINT_REMOVE, {"prefix": f"{name} v"}, **self._wait_kwargs()))
            removed = (res.get("report") or {}).get("removed")
            if removed:
                out["book_removed"] = removed
        return out

    async def _place_block(self, args: dict) -> dict:
        """place_block: a stored block's blueprint from the Components book as ghosts, its
        origin at x, y (actions/blueprints.lua blueprint_place); one more copy when any ghost
        was placed."""
        name = self._script_name(args)
        rec = self._load_script(name)
        version = self._whole(args, "version", 1, 10 ** 6, int(rec.get("version") or 1)) \
            if _given(args, "version") else int(rec.get("version") or 1)
        if not _given(args, "x") or not _given(args, "y"):
            raise ArgError("bad_args", "x and y are required (`where` computes one placement's "
                           "footprint at x, y; to find existing entities, use `scan`)")
        x, y = _number(args, "x"), _number(args, "y")
        label = self.book_label(name, version)
        res = self._action_result(await self.game.run_command(
            protocol.BLUEPRINT_PLACE, {"label": label, "x": x, "y": y, **_surface_arg(args)},
            **self._wait_kwargs()))
        rep = res.get("report") if isinstance(res.get("report"), dict) else {}
        if rep.get("ghost_count"):
            with contextlib.suppress(KeyError):
                self._scripts().record_placement(name, f"blueprint:{label}@{blocks.fmt_num(x)},{blocks.fmt_num(y)}",
                                                 label, self.game.last_tick, [x, y])
        if isinstance(rep, dict):
            _lists(rep, "placed", "skipped", "failed")
        return shaping.drop_trivial_events(res)

    async def orientation(self) -> str:
        """What a fresh planner session reads first (live runs 2026-12-14: notes_read,
        observe_self, spm, research and area_status took the first ~4 calls after each handoff),
        read here by the same handlers and shaped as their results are, for the session's first
        message: the notebook as text, the rest as compact JSON, each part bounded
        (ORIENT_NOTES_CHARS, ORIENT_PART_BYTES). What it carried counts as seen
        (_elide_unchanged): reading it again says unchanged. A part that fails says why."""
        parts = []
        for name in ORIENT_TOOLS:
            if name not in self._allowed:
                continue
            try:
                r = await self._handlers[name]({})
                if name in shaping.SNAPSHOT_TOOLS:
                    r = self._snapshots.apply(name, {}, r)
                r = compact.apply(name, r)
            except ArgError as e:
                r = error_result(e.reason, e.detail)
            except GameError as e:
                r = error_result(e.code, e.detail)
            except RconUnavailable as e:
                r = error_result("game_unreachable", str(e))
            if name == "notes_read" and r.get("status") == "ok":
                parts.append(self._orient_notes(r))
                continue
            if r.get("status") == "ok":
                self._elide_unchanged(name, r)  # nothing seen yet: this marks it seen
                r = {k: v for k, v in r.items() if k != "status"}
            label = "area_status (the whole factory)" if name == "area_status" else name
            parts.append(f"## {label}\n{dumps(_trim(r, ORIENT_PART_BYTES))}")
        return "\n\n".join(parts)

    def _orient_notes(self, r: dict) -> str:
        notes = r.get("notes") or ""
        head = f"## notebook (notes_read){' - goal line: ' + r['goal'] if r.get('goal') else ''}"
        if r.get("focus"):
            head += f"\nfocus: {r['focus']}"
        total = r.get("notes_chars", len(notes))
        if len(notes) > ORIENT_NOTES_CHARS or total > len(notes):
            shown = notes[:ORIENT_NOTES_CHARS]
            return (f"{head}\n{shown}\n[characters {len(shown)} to {total} not shown: "
                    f"notes_read with from_char {len(shown)}]")
        self._seen_notes(notes)
        return f"{head}\n{notes if notes.strip() else '(empty)'}"

    def _seen_notes(self, notes: str) -> None:
        """This session has the notebook as `notes` (it wrote it, or the session's first message
        carried it): a notes_read of the same first page says UNCHANGED (_elide_unchanged)."""
        self.__dict__.setdefault("_last_blocks", {})["notes"] = notes[:NOTES_PAGE]

    async def _notes_read(self, args: dict) -> dict:
        notes = self.run_record.notes_read()
        start = self._whole(args, "from_char", 0, max(0, len(notes)), 0) if \
            _given(args, "from_char") else 0
        out = {"status": "ok", "notes": notes[start:start + NOTES_PAGE]}
        if len(notes) > NOTES_PAGE or start:
            out["notes_chars"] = len(notes)
            out["from_char"] = start
            if start + NOTES_PAGE < len(notes):
                out["more"] = (f"characters {start + NOTES_PAGE} to {len(notes)} not shown: "
                               f"notes_read with from_char {start + NOTES_PAGE}")
        goal = self.run_record.goal_read()
        if goal:
            out["goal"] = goal
        f = self._focus_now() if self.role == "planner" else None
        if f is not None:
            out["focus"] = f"{f.where()}: {f.purpose}; done when {f.done_when}"
        return out

    async def _goal(self, args: dict) -> dict:
        text = args.get("text")
        if not isinstance(text, str):
            raise ArgError("bad_args", f"text must be a string, got {text!r}")
        text = " ".join(text.split())
        if not text:
            raise ArgError("bad_args", "text must not be blank: one sentence, your current "
                           "short-term goal")
        if len(text) > GOAL_MAX:
            raise ArgError("bad_args", f"the goal is at most {GOAL_MAX} characters, got "
                           f"{len(text)}: shorten it to one short sentence")
        await self.game.goal(text)
        self.run_record.goal_write(text)
        return {"status": "ok", "goal": text}

    async def _notes_write(self, args: dict) -> dict:
        text = args.get("text")
        if not isinstance(text, str):
            raise ArgError("bad_args", f"text must be a string, got {text!r}")
        size = len(text.encode("utf-8"))
        if size > MAX_NOTES_BYTES:
            raise ArgError("notes_too_long",
                           f"the notebook holds at most {MAX_NOTES_BYTES} bytes (UTF-8), got "
                           f"{size}; nothing was written. Condense it: keep what is still true "
                           "and needed (sites, modules and their plan names, what is next), drop "
                           "history, and write it again.")
        replace = args.get("replace", False)
        if not isinstance(replace, bool):
            raise ArgError("bad_args", f"replace must be true or false, got {replace!r}")
        old = len(self.run_record.notes_read().encode("utf-8"))
        if size > NOTES_REFUSE_BYTES and size >= old:
            raise ArgError("notes_too_long",
                           f"the notebook is read at the start of every session and costs context "
                           f"each time: {size} bytes is over the {NOTES_REFUSE_BYTES} limit; "
                           "nothing was written. Summarise it: keep what is still true and needed "
                           "(sites, components and their plan names, open problems, next steps), "
                           "drop history and detail the tools can tell you again, and write it "
                           "again.")
        if (not replace and old >= NOTES_SHRINK_FROM and size < old * NOTES_KEEP_FRACTION):
            raise ArgError("notes_shrink",
                           f"this write would shrink the notebook from {old} to {size} bytes "
                           f"(losing {old - size} bytes, {round(100 * (old - size) / old)}%); "
                           "nothing was written. The notebook holds the factory's state, open "
                           "problems and next steps: keep them, and drop only what is no longer "
                           "true. If you really mean to replace it, pass replace: true.")
        self.run_record.notes_write(text)
        stored = self.run_record.notes_read()
        out: dict[str, Any] = {"status": "ok", "chars": len(stored), "bytes": size,
                               "sha1": hashlib.sha1(stored.encode("utf-8")).hexdigest()[:10]}
        headings = [ln.strip()[:60] for ln in stored.splitlines() if ln.startswith("#")]
        if headings:
            out["headings"] = headings[:NOTES_HEADINGS]
        out["stored"] = "exactly the text you wrote: no need to read it back"
        self._seen_notes(stored)
        if size > NOTES_WARN_BYTES:
            out["warning"] = (f"the notebook is {size} bytes; it is read in every session, so "
                              f"keep it under {NOTES_WARN_BYTES}: summarise, drop history")
        return out

    def _report_lesson(self, text: str, who: str, quote: str) -> None:
        """A `Lesson:` line of a delegated session's report, saved as a lesson (mistakes.py)."""
        try:
            entry = lessons.append(self.run_record.adjustments_path, lessons.shorten(text),
                                   {"tool": who, "result_quote": quote[:lessons.QUOTE_MAX] or "-"},
                                   source="claude")
        except lessons.LessonError:
            return  # a duplicate, or too many: nothing to add
        self.run_record.timeline.record("lesson", lesson_kind=entry["kind"],
                                        **{k: v for k, v in entry.items() if k != "kind"})

    async def _lesson(self, args: dict) -> dict:
        try:
            entry = lessons.append(self.run_record.adjustments_path, args.get("text"),
                                   args.get("evidence"), source="claude",
                                   replaces=args.get("replaces"))
        except lessons.LessonError as e:
            raise ArgError(e.code, e.message) from None
        self.run_record.timeline.record("lesson", lesson_kind=entry["kind"], **{k: v for k, v in entry.items() if k != "kind"})
        out = {"status": "ok", "recorded": True}
        out.update({k: entry[k] for k in ("replaced", "not_found") if k in entry})
        return out

    def _wiki_cache_dir(self):
        return self.app_settings.wiki_cache_dir or (data_dir() / "wiki-cache")

    def _wiki_count(self, add: int = 0) -> int:
        path = self.run_record.dir / WIKI_COUNT_FILE
        try:
            n = int(path.read_text().strip() or 0)
        except (OSError, ValueError):
            n = 0
        if add:
            n += add
            path.write_text(str(n))
        return n

    async def _wiki_lookup(self, tool: str, what: dict, call: Callable[[], Any]) -> dict:
        """One counted wiki lookup (wiki.py) off the event loop; recorded as a `wiki` entry."""
        cap = self.app_settings.wiki_lookups
        if self._wiki_count() >= cap:
            raise ArgError("wiki_cap_reached", f"this run has used its {cap} wiki lookups "
                           "(wiki_search and wiki together); work from `data` and what you know")
        self._wiki_count(1)
        error = None
        try:
            result, cached = await asyncio.to_thread(call)
        except wiki.WikiError as e:
            result, cached, error = None, False, e
        size = len(dumps(result).encode()) if result is not None else 0
        self.run_record.timeline.record("wiki", tool=tool, **what, bytes=size, cached=cached,
                                        **({"error": error.code} if error else {}))
        if error:
            raise ArgError(error.code, error.detail)
        return result

    async def _wiki_search(self, args: dict) -> dict:
        try:
            q = wiki.check_query(args.get("query"))
        except wiki.WikiError as e:
            raise ArgError(e.code, e.detail) from None
        return await self._wiki_lookup("wiki_search", {"query": q},
                                       lambda: wiki.search(q, self._wiki_cache_dir()))

    async def _wiki(self, args: dict) -> dict:
        try:
            page = wiki.check_title(args.get("page"))
        except wiki.WikiError as e:
            raise ArgError(e.code, e.detail) from None
        section = args.get("section")
        if section is not None and (not isinstance(section, str) or len(section) > 100):
            raise ArgError("bad_args", "section must be a heading text or its number, as a string")
        start = self._whole(args, "from_char", 0, 10**7, 0) if args.get("from_char") is not None else 0
        what = {"page": page, **({"section": section} if section else {})}
        return await self._wiki_lookup("wiki", what, lambda: wiki.read_page(
            page, section, start, self._wiki_cache_dir()))

    async def _decide(self, args: dict) -> dict:
        options = args.get("options")
        if (not isinstance(options, list) or not 1 <= len(options) <= DECIDE_OPTIONS_MAX
                or not all(isinstance(o, dict) for o in options)):
            raise ArgError("bad_args", f"options must be a list of 1 to {DECIDE_OPTIONS_MAX} "
                           "objects {name, numbers?, why}")

        def text(v: Any, what: str) -> str:
            if not isinstance(v, str) or not v.strip():
                raise ArgError("bad_args", f"{what} must be a non-blank string, got {v!r}")
            return v.strip()[:DECIDE_TEXT_MAX]

        clean = []
        for o in options:
            item = {"name": text(o.get("name"), "an option's name"),
                    "why": text(o.get("why"), "an option's why")}
            if o.get("numbers") is not None:
                nums = o["numbers"]
                if not isinstance(nums, (dict, list, str, int, float)) or isinstance(nums, bool):
                    raise ArgError("bad_args", "an option's numbers: the figures you used (an "
                                   "object like {\"ore_per_s\": 57}, or a short string)")
                item["numbers"] = nums if not isinstance(nums, str) else nums[:DECIDE_TEXT_MAX]
            clean.append(item)
        chosen = text(args.get("chosen"), "chosen")
        names = [o["name"].lower() for o in clean]
        if chosen.lower() not in names:
            raise ArgError("bad_args", f"chosen must be one of the option names {names!r}; "
                           f"got {chosen!r}")
        entry = {"options": clean, "chosen": chosen, "why": text(args.get("why"), "why")}
        self.run_record.decision_append(entry)
        return {"status": "ok", "recorded": True, "options": len(clean)}


def slim_schema(schema: Any, in_properties: bool = False) -> Any:
    """A tool's input schema without noise Claude does not need: pydantic's `title`s,
    `additionalProperties` (unknown arguments are refused with a message that lists the allowed
    ones), `default: null`, and `anyOf [X, null]` for an optional parameter (written as X)."""
    if isinstance(schema, list):
        return [slim_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    if in_properties:  # {parameter name: schema}: names are kept whatever they are
        return {k: slim_schema(v) for k, v in schema.items()}
    out = {}
    for k, v in schema.items():
        if k in ("title", "additionalProperties") or (k == "default" and v is None):
            continue
        out[k] = slim_schema(v, in_properties=(k == "properties"))
    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        rest = [x for x in any_of if x != {"type": "null"}]
        if len(rest) == 1 and len(rest) < len(any_of):
            del out["anyOf"]
            out = {**rest[0], **out}
        elif len(rest) < len(any_of):
            out["anyOf"] = rest
    return out


class _CapReached(Exception):
    pass


def _lists_in(v: Any, path: str = "", depth: int = 0):
    """(path, parent, key, list) for every list in a result, a few levels deep."""
    if depth > 4:
        return
    items = v.items() if isinstance(v, dict) else enumerate(v) if isinstance(v, list) else ()
    for k, x in items:
        p = f"{path}.{k}" if path else str(k)
        if isinstance(x, list):
            yield p, v, k, x
        if isinstance(x, (dict, list)):
            yield from _lists_in(x, p, depth + 1)


def look_result(r: dict) -> dict:
    """A look's result for the planner: the answer and the calls it took (a look builds
    nothing); `yielded` and errors as they are. Its status: answered, unknown (UNKNOWN or no
    report), or budget."""
    if not isinstance(r, dict) or r.get("status") not in ("done", "blocked", "budget"):
        return r
    report = str(r.get("report") or "")
    head = report.lstrip()[:8].upper()
    if r["status"] == "budget":
        status = "budget"
    elif head.startswith("ANSWER") and r["status"] == "done":
        status = "answered"
    else:
        status = "unknown"
    out = {"status": status, "calls": r.get("calls"), "answer": report}
    if r.get("failures") and status != "answered":
        out["failures"] = r["failures"]
    return out


def _capped_list(rows: list) -> list:
    """The first PLANNER_ALERTS_MAX rows, then {more: n} for the rest."""
    if len(rows) <= PLANNER_ALERTS_MAX:
        return rows
    return rows[:PLANNER_ALERTS_MAX] + [{"more": len(rows) - PLANNER_ALERTS_MAX}]


def _alert_keys(v: Any) -> Any:
    """What a planner alert or need is, for elision: its area, module, event and item or
    verdict, not its text (minutes ago change every call)."""
    rows = v if isinstance(v, list) else [v]
    out = []
    for r in rows:
        if not isinstance(r, dict):
            out.append(r)
            continue
        a = r.get("alert") if isinstance(r.get("alert"), dict) else {}
        out.append((r.get("area"), r.get("module"), a.get("event"),
                    a.get("item") or a.get("technology"), r.get("item"), r.get("verdict"),
                    r.get("more")))
    return tuple(out)


def _compact_options(name: str, args: dict) -> tuple[bool | None, int | None]:
    """`detail` (a bool) and `limit` (an integer, scan only) of a compact tool's call."""
    detail, limit = args.get("detail"), args.get("limit")
    if name not in compact.COMPACT_TOOLS:
        return None, None
    if detail is not None and not isinstance(detail, bool):
        raise ArgError("bad_args", f"detail must be true or false, got {detail!r}")
    if limit is not None and (name != "scan" or not _is_int(limit) or not 1 <= limit <= 200):
        raise ArgError("bad_args", "limit (scan only) must be an integer from 1 to 200: the "
                       f"nearest entities listed per name, got {limit!r}")
    return detail, limit


def _trim(result: dict, limit: int) -> dict:
    """Shorten the biggest lists of a result from the end until its JSON fits `limit`;
    `trimmed` lists each shortened list's path and original length. The status and reason
    stay; if nothing is left to cut, the result is replaced by its status, reason and a note."""
    trimmed: dict[str, int] = {}
    while len(dumps(result)) > limit:
        found = [(len(dumps(x)), p, x) for p, _, _, x in _lists_in(result) if x]
        if not found:
            return {k: result.get(k) for k in ("status", "reason") if k in result} | {
                "trimmed": trimmed or "result too large", "detail": "the result was too large "
                "to return; ask for less (a smaller area, a page)"}
        _, path, biggest = max(found, key=lambda f: f[0])
        trimmed.setdefault(path, len(biggest))
        del biggest[max(1, len(biggest) * 3 // 4) if len(biggest) > 1 else 0:]
        result["trimmed"] = {p: f"{n} items, cut to fit" for p, n in trimmed.items()}
    return result


def _capped_map(m: dict, cap: int = plans.LIST_CAP) -> dict:
    """At most `cap` entries of a {name: count} map, the largest first, with "...": the rest's
    count."""
    items = sorted(m.items(), key=lambda kv: (-kv[1], kv[0]))
    out = dict(items[:cap])
    if len(items) > cap:
        out["..."] = len(items) - cap
    return out


def _fit_rates(result: dict) -> dict:
    """Keep a rate estimate under RESULT_BYTES: shorten its lists from the end (belts, then
    machines, copies, output points, warnings); the counts stay whole."""
    for key in ("belts", "machines", "copies", "output_points", "inserters_at_cap", "warnings",
                "inputs", "bottlenecks"):
        while len(dumps(result)) > RESULT_BYTES and result.get(key):
            result[key].pop()
            result[f"{key}_listed"] = len(result[key])
    return result


def _fit(result: dict) -> dict:
    """Keep a validation result under RESULT_BYTES: drop listed findings from the end (warnings
    first); counts stay whole."""
    for key in ("warnings", "errors"):
        while len(dumps(result)) > RESULT_BYTES and result[key]:
            result[key].pop()
            result[f"{key}_listed"] = len(result[key])
    return result


# ------------------------------------------------------------------ what Claude sees

ListStart = Annotated[int | None, Field(description="First row (1-based).")]
ListPrefix = Annotated[str | None, Field(description="Name prefix.")]
ListNear = Annotated[dict[str, float] | None, Field(description="{x, y, r}.")]
ListSurface = Annotated[str | None, Field(description="Surface name.")]
Why = Annotated[str, Field(description="Why you take this action, in a short sentence.")]
Coord = Annotated[float, Field(description="Map coordinate in tiles (a JSON number).")]
Plan = Annotated[dict[str, Any] | None, Field(
    description="Your plan as build_plan takes it: {\"entities\": [{name, x, y, direction?, "
                "item?, type?, recipe?}], \"lines\"?: [{item, from, to, direction?, "
                "underground?}]}, at most 300 entries. Give plan or plan_name.")]
PlanName = Annotated[str | None, Field(
    description="Instead of plan: the name of a plan you stored (plan_save, save_as; plan_list "
                "lists them), up to 2000 entries.")]
SaveAs = Annotated[str | None, Field(
    description="Store the resulting plan under this name (lowercase letters, digits, - and _; "
                "replaces a plan of that name) and return only a summary and its plan_check "
                "verdict instead of the whole plan.")]
Inputs = Annotated[dict[str, Any] | None, Field(
    description="What enters your plan: {key: {item: per second, lane?}} (or a list of those "
                "per key). key: \"entities[3]\" or \"3\", a line's tile (\"lines[2] tile 4\") "
                "or \"x,y\". A chest is restocked at that rate; a belt gets the items at that "
                "tile on lane left, right or both (default half each, looking along the belt); "
                "a drill mines the ore named.")]
Since = Annotated[str | None, Field(description="A snapshot id from an earlier call with the "
                                              "same other arguments: only what changed.")]
Shift = Annotated[int | None, Field(description="Whole tiles (default 0).")]
Surface = Annotated[str | int | None, Field(
    description="Another surface of yours (remote view): its name, or a platform's name or "
                "index (see surfaces).")]


SurfaceAll = Annotated[str | int | None, Field(
    description="Another surface of yours (remote view): a surface name, platform name or "
                "index, or \"all\": a line per surface. Default: the surface you are on.")]


def _tool_help_declaration(server: FactorioServer) -> Callable:
    async def tool_help(
        name: Annotated[str, Field(description="A tool's name.")],
    ) -> str:
        """A tool's full description and parameter schema. Tools outside the core set are
        listed with a one-line description and no parameters: call this before the first use."""
        return dumps(await server.dispatch("tool_help", {"name": name}))
    return tool_help


def _declarations(server: FactorioServer) -> list[Callable]:
    """The tool signatures and descriptions published to Claude. Calls arriving over MCP go
    through FactorioServer.call_tool with the raw arguments; these bodies only run if something
    calls the SDK's own path, and they forward to the same dispatcher."""

    async def observe_self() -> str:
        """Your character: position, health, inventory, cursor, crafting queue, reach distances
        (reach.build 10, reach.resource / reach.mine about 2.7) and the game tick. No game time
        passes. crafting_queue: in order [{recipe, count, prerequisite (an intermediate queued
        for a later craft), progress (the first entry's craft, 0..1), ticks_left (game ticks
        until that entry is done, an estimate at your crafting speed)}].
        crafted_since_last_look {recipe: crafts} (when any finished since the last
        observe_self). crafting_held "inventory_full": the queue waits because a finished
        craft doesn't fit in your inventory; make room. corpses (when there are any): your character-corpses {position, items}.
        While your character is dead: alive false and dead {ticks_to_respawn, respawn_position,
        corpses}; the game respawns you after ticks_to_respawn game ticks, which pass only while
        an action runs (wait). Other tools that need your character answer `dead` meanwhile."""
        return dumps(await server.dispatch("observe_self", {}))

    async def scan(
        radius: Annotated[int, Field(description="Tiles, 1 to 64 (default 32).")] = 32,
        types: Annotated[list[str] | None, Field(
            description="Only these entity types, e.g. [\"furnace\", \"mining-drill\"]; "
                        "\"resource\", \"tree\", \"simple-entity\" (rocks). \"corpse\" and "
                        "\"item-entity\" (items on the ground) appear only when asked for.")]
        = None,
        since: Since = None,
        surface: Surface = None,
        x: Annotated[float | None, Field(
            description="The centre of the scan (remote view, charted ground only); default: "
                        "you.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
    ) -> str:
        """What is around you within `radius` tiles; no game time passes.
        - resources: ore patches nearest first {name, tiles, amount, bbox, nearest {position,
          distance}} (counted within the radius). Mine any tile of a patch by x, y and name.
        - trees / rocks: {count, nearest: up to 10 {name, position, distance}}; mine them by
          position and name (they have no unit_number).
        - entities: everything else, grouped by name, the most numerous first {count, at:
          [[unit_number, x, y], ...] nearest first} (1 per name; with `types` 10 and the type;
          `limit` sets it); detail: true gives every name with rows {unit_number, position,
          distance} (with `types`: one row per entity). entity_counts has the totals per type.
        - truncated: true when the reply hit its size limit: use a smaller radius or `types`.
        Only charted chunks show anything but your buildings; uncharted_chunks counts the
        radius's uncharted chunks (unknown land, not empty)."""
        args: dict[str, Any] = {"radius": radius}
        if types is not None:
            args["types"] = types
        if since is not None:
            args["since"] = since
        if surface is not None:
            args["surface"] = surface
        if x is not None:
            args["x"] = x
        if y is not None:
            args["y"] = y
        return dumps(await server.dispatch("scan", args))

    async def walk_to(x: Coord, y: Coord, why: Why, car: Annotated[bool | None, Field(
            description="false: always walk (else 100+ tiles ride a fuelled car within 24 "
                        "tiles: report.via).")] = None,
                      through_enemies: Annotated[bool | None, Field(
            description="true: ignore known enemy bases (when armed).")] = None) -> str:
        """Walk to (x, y) along the game's path, around known enemy bases; you stop within about
        1 tile of it. Game time passes while you walk. finished:
        report.position, distance_walked, detour?, warning?. blocked: goal_in_enemy_zone,
        enemy_on_route (report.bases, waypoints), goal_uncharted (report.nearest_charted: the
        last charted point toward it), no_path (report.detail says why) or stuck (walk around it in
        shorter legs). Paths go only through charted land (about 2 chunks around you are revealed
        as you walk): for a long trip, walk to its edge and go on from there."""
        args = {"x": x, "y": y, "why": why, "car": car, "through_enemies": through_enemies}
        return dumps(await server.dispatch("walk_to", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def pave(
        item: Annotated[str, Field(description="stone-brick (walking +30%), concrete (+40%), "
                                               "refined-concrete (+50%) or a hazard kind.")],
        x1: Coord, y1: Coord, x2: Coord, y2: Coord, why: Why,
    ) -> str:
        """Lay floor tiles on a line or area (at most 64 x 64 tiles): paved ground speeds walking.
        As a player with the item in hand: one tile per game tick within build reach, walking
        along the rows; one item per tile. Tiles already as fast (same or better floor) and water
        are skipped; a floor replaced comes back to your inventory. A line: x1 = x2 or y1 = y2.
        finished: report.laid, skipped {paved, water, blocked}. blocked no_item: you ran out,
        report.short_of = tiles left unpaved."""
        args = {"item": item, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "why": why}
        return dumps(await server.dispatch("pave", args))

    async def ride(
        why: Why,
        x: Annotated[float | None, Field(description="Drive a car here (with y).")] = None,
        y: Annotated[float | None, Field(description="With x.")] = None,
        station: Annotated[str | None, Field(
            description="Take a train to the train stop of this name.")] = None,
        vehicle: Annotated[int | None, Field(
            description="The car's or carriage's unit_number (default: the nearest within 32 "
                        "tiles).")] = None,
    ) -> str:
        """Ride a car to (x, y), or a train to a stop by name: faster than walking on long trips.
        You walk to the vehicle (yours, within 32 tiles), get in, travel, get out; the car stays
        parked near the goal and you walk the last tiles. A car needs fuel (insert coal) and
        drives around obstacles on a path the game finds. A train gets a temporary stop and goes
        on with its own schedule after you leave; a manual train stays at the stop. finished:
        report.position, vehicle, driven / travelled tiles. blocked (nothing changed):
        no_vehicle, no_fuel, occupied, no_path, unknown_station; on the way: stuck (the car;
        you get out), stalled (the train stood still; its schedule restored)."""
        args = {"x": x, "y": y, "station": station, "vehicle": vehicle, "why": why}
        return dumps(await server.dispatch("ride", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def mine(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="The entity's unit_number, when scan gave one.")] = None,
        x: Annotated[float | None, Field(description="Position of the tree, rock, ore tile "
                                                     "or corpse (with y and name), from scan or "
                                                     "observe_self.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="Its name, e.g. iron-ore, tree-08, "
                                                      "huge-rock, character-corpse.")] = None,
        count: Annotated[int | None, Field(
            description="Ore: how many to gain (required, 1 to 10000). Trees and rocks are mined "
                        "whole: leave it out.")] = None,
    ) -> str:
        """Mine a tree, rock, neutral wreck or ore tile by hand at hand-mining speed (game time
        passes). Name it by x, y and name from scan. HAND REACH IS SHORT: about 2.7 tiles from
        you to the target's edge (reach.resource), so walk_to within about 1 tile of it first.
        finished: report.gained (a tree gives wood, a rock stone, ore its ore). blocked:
        out_of_reach (walk closer; nothing happened), depleted (that ore tile ran out: pick
        another tile of the patch), no_progress (usually your inventory is full), cannot_select.
        interrupted / target_gone: it disappeared. Buildings are picked up with pickup. Your own
        character-corpse is mined the same way: the items it holds go into your inventory."""
        args = {"why": why, "unit_number": unit_number, "x": x, "y": y, "name": name,
                "count": count}
        return dumps(await server.dispatch("mine", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def mine_area(
        x1: Annotated[float, Field(description="The area's left edge (map tiles).")],
        y1: Annotated[float, Field(description="Its top edge.")],
        x2: Annotated[float, Field(description="Its right edge, greater than x1; at most 128 "
                                               "tiles from x1.")],
        y2: Annotated[float, Field(description="Its bottom edge, greater than y1; at most 128 "
                                               "tiles from y1.")],
        why: Why,
        kinds: Annotated[list[str] | None, Field(
            description="[\"trees\"], [\"rocks\"] or both (default both).")] = None,
    ) -> str:
        """Clear the trees and / or rocks standing in an area by hand: nearest first, you walk to
        each one and mine it exactly as mine does (hand reach, hand-mining time; game time
        passes: about a second per tree plus the walking). Only what your map shows (charted
        chunks) is mined; report.uncharted_chunks counts the part of the area you have not seen.
        At most 500 trees and rocks per call (else bad_args with the count: give a smaller
        area). finished: report.mined {trees, rocks}, report.gained (wood, stone, ...),
        report.walked. blocked: inventory_full (before the next one: report.slots_needed /
        slots_free, report.remaining), unreachable (some could not be reached: report.unreached
        {name, position, reason}, the rest was mined). Partial work stays done and is reported;
        call it again to continue."""
        args = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "why": why, "kinds": kinds}
        return dumps(await server.dispatch("mine_area", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def pickup_many(
        unit_numbers: Annotated[list[int], Field(
            description="Your buildings' unit_numbers (from scan, area_status or build reports), "
                        "1 to 200, no repeats.")],
        why: Why,
    ) -> str:
        """Pick up several of your buildings by hand: nearest first, you walk to each one and
        pick it up exactly as pickup does (reach, the building's mining time, it and everything
        in it come to your inventory; game time passes). The whole list is checked first: one
        that is not your building, or can't be picked up, refuses the call (bad_args naming
        unit_numbers[i]) and nothing moves. finished: report.picked, report.gained. blocked at
        the first one that fails (inventory_full with report.slots_needed / slots_free,
        out_of_reach when no path gets near it), report.failed says which, report.remaining
        what is left; what was picked stays picked."""
        return dumps(await server.dispatch("pickup_many", {"unit_numbers": unit_numbers,
                                                           "why": why}))

    async def upgrade(
        x1: Coord, y1: Coord, x2: Coord, y2: Coord,
        from_: Annotated[str, Field(alias="from", description="Entity to replace, e.g. inserter.")],
        to: Annotated[str, Field(description="Better tier, e.g. fast-inserter; you hold "
                                             "its items unless robots.")],
        why: Why,
        max: Annotated[int | None, Field(description="At most this many (default all).")] = None,
        robots: Annotated[bool | None, Field(description="true: robot orders (remote "
                                             "view).")] = None,
        surface: Annotated[str | None, Field(description="With robots: that surface.")] = None,
    ) -> str:
        """Swap every `from` building of yours in an area (at most 64 x 64 tiles) for `to`. Nearest
        first, walking as needed: each is a place over it (settings kept, the old item back to
        your inventory). from and to must be a researched fast-replace pair (inserter ->
        fast-inserter, assembling-machine-1 -> 2); undergrounds are refused (use place). A building that fails is skipped and listed; 5 failures in a row stop it. Stops
        when your `to` items run out: blocked no_item, report.needed_items. Report: replaced,
        remaining_in_area, skipped [{unit_number, reason}], walked_tiles. Long jobs yield:
        continue_command goes on, cancel stops. robots: true is the upgrade planner instead
        (any charted ground, at most 500): orders robots fill from storage; report {ordered,
        already, uncharted, need}."""
        args = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "from": from_, "to": to, "why": why,
                "max": max, "robots": robots, "surface": surface}
        return dumps(await server.dispatch("upgrade", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def craft(
        recipe: Annotated[str, Field(description="Recipe name, e.g. iron-gear-wheel, "
                                                 "stone-furnace, burner-mining-drill.")],
        count: Annotated[int, Field(description="How many crafts, 1 to 10000; a craft makes the "
                                                "recipe's product amount (2 for copper-cable).")],
        why: Why,
        wait: Annotated[bool | None, Field(
            description="false (default): queue and return at once; true: game time passes "
                        "until these crafts are done.")] = None,
    ) -> str:
        """Hand-craft from your inventory, anywhere (reach does not matter), through your
        crafting queue. The game takes the ingredients at once and queues the intermediates it
        can make (gears for a burner-mining-drill: report.queued). Each craft takes the recipe's
        real time at your crafting speed (gear 0.5 s, burner-mining-drill 2 s plus its gears and
        furnace), and the queue is worked in order, oldest first.
        wait false (default): finished at once, no game time passes; the queue goes on working
        while later actions run (walk_to, mine, build, service, wait ...): report.queued_before
        (crafts ahead), report.queue_position, report.eta_ticks (game ticks until these crafts
        are done; they pass only while an action runs). Action results then carry
        craft_finished events {recipe, count}; observe_self shows the queue; wait until
        {"crafted": ...} or {"queue_empty": true} waits for them; craft_cancel cancels.
        wait true: game time passes until the crafts are done: report.crafted,
        report.produced; interrupted: its crafts not done are cancelled and their ingredients
        given back.
        blocked (nothing used): missing_ingredients (report.missing [{name, count}]: mine or
        smelt those first), recipe_unavailable (not researched, or made only in a machine:
        iron-plate is smelted in a furnace), inventory_full (wait true)."""
        args = {"recipe": recipe, "count": count, "why": why, "wait": wait}
        return dumps(await server.dispatch("craft", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def craft_cancel(
        why: Why,
        recipe: Annotated[str | None, Field(
            description="Only crafts of this recipe (default: any recipe).")] = None,
        count: Annotated[int | None, Field(
            description="How many crafts, counted from the end of the queue (default: all of "
                        "them).")] = None,
    ) -> str:
        """Cancel queued hand crafts from the end of the queue (the one in progress last, its progress lost); the ingredients come back. report.cancelled, returned, queue; not_queued if none."""
        args = {"why": why, "recipe": recipe, "count": count}
        return dumps(await server.dispatch("craft_cancel", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def place(
        item: Annotated[str, Field(description="The item to build from your inventory, e.g. "
                                               "stone-furnace, burner-mining-drill.")],
        x: Annotated[float, Field(description="The building's centre in map tiles, snapped "
                                              "to the grid (report.entity.position).")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        direction: Annotated[str | None, Field(
            description="north (default), east, south, west (drills drop on that side, belts move "
                        "that way, inserters pick up there); 16-way names for rails/signals/"
                        "trains.")] = None,
        entity: Annotated[str | None, Field(
            description="Only when an item places >1 entity (e.g. rail).")] = None,
        type: Annotated[str | None, Field(
            description="Underground belts: always give input or output.")] = None,
        through_enemies: Annotated[bool | None, Field(
            description="true: build in a known worm's reach.")] = None,
    ) -> str:
        """Build one building from your inventory, as a player's click: instant (at most one
        tick). You do not move: the building's box must be within build reach, 10 tiles from you
        to its nearest edge. finished: report.entity {name, position, direction, unit_number};
        report.picked_up: items from the ground under it. blocked (nothing used): no_item
        (craft it), out_of_reach (walk_to closer), cannot_place (spot taken by a building, tree
        or rock; water; a drill not on ore), in_worm_range (a known worm or enemy turret reaches
        it: report.worms, safe_distance). Placing a belt over a belt turns it. Placing an
        assembling-machine-2 over an assembling-machine-1, or an inserter over a burner-inserter,
        upgrades it in place (report.replaced): the recipe and the machine's contents stay, the
        old building (and a burner-inserter's fuel) comes back to your inventory. Rail pieces
        stand on a 2-tile grid (rail_line plans them). A train stop stands beside a rail on
        the right of the way trains run through it (direction: that way; for east, 2 tiles
        south of the rail's centre). A rail signal stands beside a rail (measured: direction east
        on the north side of an east-west rail, west on the south side). A locomotive, cargo-wagon
        or fluid-wagon is placed on a rail at its centre; wagons 7 tiles apart (centre to centre)
        on one rail couple into one train; report.entity.orientation is the way it faces."""
        args = {"item": item, "x": x, "y": y, "why": why, "direction": direction,
                "entity": entity, "type": type, "through_enemies": through_enemies}
        return dumps(await server.dispatch("place", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def place_line(
        item: Annotated[str, Field(description="belt, pipe, stone-wall or electric-pole.")],
        why: Why,
        from_: Annotated[dict[str, float] | None, Field(
            alias="from", description="Start {x, y} (with to).")] = None,
        to: Annotated[dict[str, float] | None, Field(
            description="End {x, y} (same x or y as from).")] = None,
        points: Annotated[list[dict[str, float]] | None, Field(
            description="[{x, y}, ...] (2..20, straight legs) for L/Z belts/walls/poles.")] = None,
        direction: Annotated[str | None, Field(
            description="Belts (straight): north/east/south/west.")] = None,
        end_direction: Annotated[str | None, Field(
            description="Belts: last tile's direction.")] = None,
        underground: Annotated[bool | None, Field(
            description="Pipes: true (default, pairs) or false.")] = None,
    ) -> str:
        """Build a straight line (from/to) or L/Z run (points), 1 tile/tick. WALKS beside it
        when out of reach. Belts/walls per tile (corners turn; end_direction turns last tile);
        poles every report.spacing (7/9), wired. PIPES GO UNDERGROUND (pairs up to 10 apart;
        plain where needed, report.segments says why; straight from/to per pipe run). Needs all
        items first (need/have). Stops on failure with placed, remaining, failed."""
        args = {"item": item, "from": from_, "to": to, "points": points, "why": why,
                "direction": direction, "end_direction": end_direction,
                "underground": underground}
        return dumps(await server.dispatch("place_line", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def build_plan(
        why: Why,
        entities: Annotated[list[dict[str, Any]] | None, Field(
            description="[{\"name\", \"x\", \"y\", \"direction\"?, \"item\"?, \"type\"?, "
                        "\"recipe\"?, \"module_items\"?}], at most 300. Positions as for place; "
                        "item: default the usual one. type: an underground belt's "
                        "end, input or output; direction "
                        "is the way items travel for both ends. Without a type, along each line "
                        "the first is the input and the next within reach its output. recipe: "
                        "an assembling machine's, set right after it is placed (as configure "
                        "does). module_items {module: n}: put in from your inventory after "
                        "that (report.module_items: moved, short, failed; never blocks); as "
                        "ghosts the robots bring them.")] = None,
        lines: Annotated[list[dict[str, Any]] | None, Field(
            description="Straight lines, each as place_line takes it: [{\"item\", \"from\", "
                        "\"to\", \"direction\"?, \"underground\"?}].")] = None,
        partial: Annotated[bool | None, Field(
            description="Default false: short of items, nothing is built. true: build what your "
                        "items cover (in list order) and report the rest.")] = None,
        skip_built: Annotated[bool | None, Field(
            description="Default true: an entry already standing exactly as planned (yours, "
                        "same place, direction, underground end) is skipped (report.skipped) "
                        "and needs no item; one lacking its recipe only gets the recipe.")]
        = None,
        plan_name: Annotated[str | None, Field(
            description="Build a stored plan instead of entities / lines: each call builds the "
                        "next part (at most 300 entities) of what is not built yet and that your "
                        "inventory covers, nearest you first; call again to go on.")] = None,
        as_ghosts: Annotated[bool | None, Field(
            description="true: place the entries as ghosts (as place_ghost does) instead of "
                        "building them: anywhere your map shows, no items, no walking; "
                        "construction robots build them. A whole plan_name plan is placed in "
                        "one call.")] = None,
        surface: Annotated[str | int | None, Field(description="With as_ghosts: surface.")] = None,
    ) -> str:
        """Build several buildings (and optional lines) of your own design by hand with one
        command. First it checks every entry (bad_args names entities[i] / lines[j], 1-based),
        that no two entries overlap, and that you hold every item (else blocked / no_item with
        report.missing_items {item: how many more}, NOTHING built, unless partial). Then it
        places them one per tick, nearest first, and WALKS you to the next one when it is out
        of build reach (game time passes). It stops at the first one it can't build and never
        skips: blocked cannot_place / out_of_reach / no_item, with report.built_count, built_by_name,
        report.built (machines only, not belts, pipes or poles: {index or line + tile, name,
        position, direction, unit_number}), remaining_count, remaining_by_name and report.failed (the first 10
        {index or line + tile, name, position, reason, detail}; failed_total counts all): fix
        that spot and send the plan again (what stands as planned is
        skipped). Recipes set: report.recipes_set; one refused (not researched yet) is listed in
        report.recipes_failed and the build goes on. Buildings come empty: insert fuel
        afterwards. With plan_name (a stored plan): report.progress {total, built, left, done}
        of the whole plan, read from the world after the call, report.next_missing (items you
        lack for the rest), report.built (this call's, capped); blocked / no_item when nothing
        left is covered by your inventory. A crash, a cap or a new session lose nothing: call it
        again."""
        args = {"why": why, "entities": entities, "lines": lines, "partial": partial,
                "skip_built": skip_built, "plan_name": plan_name, "as_ghosts": as_ghosts,
                "surface": surface}
        return dumps(await server.dispatch("build_plan", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def place_ghost(
        name: Annotated[str, Field(description="The entity to build, e.g. assembling-machine-2.")],
        x: Annotated[float, Field(description="The ghost's centre in map tiles; snapped to the "
                                              "grid as the cursor does.")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        direction: Annotated[str | None, Field(
            description="north (default), east, south or west.")] = None,
        recipe: Annotated[str | None, Field(
            description="An assembling machine's recipe, set on the ghost.")] = None,
        surface: Surface = None,
    ) -> str:
        """Place an entity ghost, as a player does with the build cursor in remote view: anywhere
        your map shows, out of reach, with or without the item; instant. Construction robots build
        it from a network's storage (network shows what waits). finished: report.ghost {name,
        position, direction, unit_number, recipe?}, unchanged (the same ghost was there),
        recipe_failed. blocked: cannot_place (the game's ghost check refused the spot),
        uncharted."""
        args = {"surface": surface, "name": name, "x": x, "y": y, "why": why, "direction": direction,
                "recipe": recipe}
        return dumps(await server.dispatch("place_ghost", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def deconstruct_mark(
        why: Why,
        x1: Annotated[float | None, Field(description="An area's left edge; with y1, x2, y2 "
                                                      "(at most 64 tiles a side).")] = None,
        y1: Annotated[float | None, Field(description="Top edge.")] = None,
        x2: Annotated[float | None, Field(description="Right edge.")] = None,
        y2: Annotated[float | None, Field(description="Bottom edge.")] = None,
        unit_number: Annotated[int | None, Field(
            description="Instead of an area: one entity.")] = None,
        x: Annotated[float | None, Field(
            description="Instead of an area: the tile at x, y (a tree or rock).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        kinds: Annotated[list[str] | None, Field(
            description="Only buildings, trees and / or rocks (default all three).")] = None,
        surface: Surface = None,
    ) -> str:
        """Mark your buildings, trees and rocks in an area for deconstruction, as the
        deconstruction planner does: anywhere your map shows, instant; construction robots remove
        them (buildings and what they hold go to the network's storage). At most 500 per call.
        finished: report.marked, by_name, already, found, capped. blocked: nothing_to_mark."""
        args = {"surface": surface, "why": why, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "unit_number": unit_number,
                "x": x, "y": y, "kinds": kinds}
        return dumps(await server.dispatch("deconstruct_mark", {k: v for k, v in args.items()
                                                                if v is not None}))

    async def cancel_mark(
        why: Why,
        x1: Annotated[float | None, Field(description="An area's left edge; with y1, x2, y2 "
                                                      "(at most 64 tiles a side).")] = None,
        y1: Annotated[float | None, Field(description="Top edge.")] = None,
        x2: Annotated[float | None, Field(description="Right edge.")] = None,
        y2: Annotated[float | None, Field(description="Bottom edge.")] = None,
        unit_number: Annotated[int | None, Field(
            description="Instead of an area: one entity.")] = None,
        x: Annotated[float | None, Field(
            description="Instead of an area: the tile at x, y.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        kinds: Annotated[list[str] | None, Field(
            description="Only buildings, trees and / or rocks (default all three).")] = None,
        surface: Surface = None,
    ) -> str:
        """Cancel deconstruction orders in an area that robots have not carried out yet; instant.
        finished: report.cancelled, by_name. blocked: nothing_to_mark (none were marked)."""
        args = {"surface": surface, "why": why, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "unit_number": unit_number,
                "x": x, "y": y, "kinds": kinds}
        return dumps(await server.dispatch("cancel_mark", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def cancel_ghosts(
        x1: Annotated[float, Field(description="The area's left edge (at most 64 tiles a side).")],
        y1: Annotated[float, Field(description="Top edge.")],
        x2: Annotated[float, Field(description="Right edge.")],
        y2: Annotated[float, Field(description="Bottom edge.")],
        why: Why,
        surface: Surface = None,
    ) -> str:
        """Remove your ghosts in an area (the planner's removal of a ghost); instant. At most 500
        per call. report.removed, by_name, capped."""
        args = {"surface": surface, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "why": why}
        return dumps(await server.dispatch("cancel_ghosts", args))

    async def pickup(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="The building's unit_number.")] = None,
        x: Annotated[float | None, Field(description="Its position (with y and name).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="Its name at (x, y).")] = None,
    ) -> str:
        """Pick up one of your buildings by hand: its real mining time (a stone furnace about
        0.4 s; game time passes). Within reach: 10 tiles to the building's edge. The building and
        everything in it come to your inventory (report.gained). blocked (nothing moved):
        out_of_reach, inventory_full (report.slots_needed / slots_free: make room),
        cannot_select, no_progress. Trees, rocks and ore: use mine."""
        args = {"why": why, "unit_number": unit_number, "x": x, "y": y, "name": name}
        return dumps(await server.dispatch("pickup", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def belt_clear(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="A belt, underground belt or splitter of the line.")] = None,
        x: Annotated[float | None, Field(description="Or a tile on the line (with y).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        item: Annotated[str | None, Field(
            description="Only this item, e.g. coal (default: everything).")] = None,
        max_belts: Annotated[int | None, Field(
            description=f"Belts of the line looked at, 1 to {MAX_BELT_CLEAR} (default 50).")] = None,
    ) -> str:
        """Pick the items off a belt line into your inventory, as holding F along it: the line
        through the belt is followed both ways (undergrounds, splitters; not across a
        side-load), and every belt of it within your reach is cleared, nearest first (about 7
        ticks a belt holding items; game time passes). Belts out of reach are not touched:
        report.out_of_reach_belts counts those holding the items, report.next_belt {x, y,
        unit_number} is the nearest; walk there and call again. Report: removed {item: count},
        belts_cleared. blocked inventory_full (what fitted is kept; left_on_belts), out_of_reach
        (none in reach). Belts upstream keep moving: stop what feeds the wrong item first."""
        args = {"why": why, "unit_number": unit_number, "x": x, "y": y, "item": item,
                "max_belts": max_belts}
        return dumps(await server.dispatch("belt_clear", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def insert(
        unit_number: Annotated[int, Field(description="The building's unit_number.")],
        item: Annotated[str, Field(description="An item you hold, e.g. coal, wood, iron-ore.")],
        count: Annotated[int, Field(description="How many, 1 or more; you must hold that "
                                                "many.")],
        why: Why,
    ) -> str:
        """Put items from your inventory into one of your buildings: instant. Within reach: 10
        tiles to the building's edge. The game picks the slot as for a player's click: fuel (coal,
        wood) into the fuel slot, ore into a furnace's input, anything into a chest, ammo into a
        turret's or vehicle's ammo slot (only ammo its gun fires: firearm-magazine into a
        gun-turret); a slot holds one stack (50 ore, 100 magazines). finished: report.moved,
        report.contents after; if only part went in, report.short and short_reason
        not_accepted. blocked (nothing moved):
        out_of_reach, no_item (report.have), not_accepted (it takes none of that)."""
        return dumps(await server.dispatch("insert", {"unit_number": unit_number, "item": item,
                                                      "count": count, "why": why}))

    async def equip(
        item: Annotated[str, Field(description="Armor, a gun or ammunition you hold in your "
                                               "inventory, e.g. heavy-armor, "
                                               "submachine-gun, firearm-magazine.")],
        why: Why,
        count: Annotated[int | None, Field(
            description="Ammunition only: how many (default: one stack).")] = None,
    ) -> str:
        """Put armor, a gun or ammunition on, as a click in your inventory screen: instant. Armor goes in the armor slot, a gun in a free gun slot, ammunition in the ammo slot of a gun that fires it. What was in the slot comes back to your inventory. finished: report.equipped {slot, index, item, count}, report.returned (what came back). blocked (nothing changed): no_item, not_equippable, no_gun_for_ammo (equip the gun first), slots_full (unequip a gun first), inventory_full."""
        args = {"item": item, "count": count, "why": why}
        return dumps(await server.dispatch("equip", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def unequip(
        slot: Annotated[str, Field(description="armor, gun or ammo.")],
        why: Why,
        index: Annotated[int | None, Field(
            description="Which gun or ammo slot, 1 to 3 (default: the first one that holds "
                        "something).")] = None,
    ) -> str:
        """Take armor, a gun or ammunition off, back to your inventory: instant. finished: report.returned {item, count}. blocked (nothing changed): empty_slot, inventory_full."""
        args = {"slot": slot, "index": index, "why": why}
        return dumps(await server.dispatch("unequip", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def set_filters(
        unit_number: Annotated[int, Field(description="The inserter's or storage chest's "
                                                      "unit_number.")],
        why: Why,
        items: Annotated[list[str] | None, Field(
            description="Filter items, replacing all the filter slots; [] clears them. A storage "
                        "chest takes one.")] = None,
        mode: Annotated[str | None, Field(description="Inserters: whitelist or "
                                                      "blacklist.")] = None,
    ) -> str:
        """Set a filter inserter's filter items and / or mode, or a storage chest's filter, as clicks in its window: instant, within reach (10 tiles to the edge). finished: report.settings (filters, filter_mode, filter_slots / storage_filter). blocked (nothing changed): out_of_reach. bad_args: a building without filter slots."""
        args = {"unit_number": unit_number, "items": items, "mode": mode, "why": why}
        return dumps(await server.dispatch("set_filters", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def set_splitter(
        unit_number: Annotated[int, Field(description="The splitter's unit_number.")],
        why: Why,
        input_priority: Annotated[str | None, Field(description="left, right or "
                                                                "none.")] = None,
        output_priority: Annotated[str | None, Field(description="left, right or "
                                                                 "none.")] = None,
        filter: Annotated[str | None, Field(
            description="Output filter item; empty string clears it.")] = None,
    ) -> str:
        """Set a splitter's input priority, output priority and / or output filter item, as clicks in its window: instant, within reach. finished: report.settings.splitter {input_priority, output_priority, filter}. blocked (nothing changed): out_of_reach."""
        args = {"unit_number": unit_number, "input_priority": input_priority,
                "output_priority": output_priority, "filter": filter, "why": why}
        return dumps(await server.dispatch("set_splitter", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def wire(
        from_: Annotated[int, Field(alias="from",
                                    description="unit_number of the first building.")],
        to: Annotated[int, Field(description="unit_number of the second building.")],
        color: Annotated[str, Field(description="red or green.")],
        why: Why,
        connect: Annotated[bool | None, Field(
            description="true (default) draws the wire, false cuts it.")] = None,
        from_side: Annotated[str | None, Field(
            description="Combinators only: input or output connector of `from`.")] = None,
        to_side: Annotated[str | None, Field(
            description="Combinators only: input or output connector of `to`.")] = None,
        surface: Surface = None,
    ) -> str:
        """Draw or cut a red or green circuit wire between two buildings: instant, from anywhere (remote view opens on any charted surface) and within the wire's own reach (the game's rule: a pole's wire is longer than a lamp's or an inserter's). Wires cost nothing. A combinator has two connectors: give from_side / to_side. finished: report {from, to, color, connected, changed, remote?, circuit {from, to: wires}}. blocked (nothing changed): uncharted, wire_too_far, not_connected (cutting), wire_refused."""
        args = {"from": from_, "to": to, "color": color, "connect": connect,
                "from_side": from_side, "to_side": to_side, "why": why, "surface": surface}
        return dumps(await server.dispatch("wire", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def set_circuit(
        unit_number: Annotated[int, Field(description="The building's unit_number.")],
        why: Why,
        enable_condition: Annotated[dict | bool | None, Field(
            description="{signal, comparator (< > = <= >= !=), constant | second_signal}: the "
                        "building works only while it holds; false turns circuit control off. A "
                        "signal is a name (\"iron-plate\", \"crude-oil\", \"signal-A\") or "
                        "{name, type}.")] = None,
        logistic_condition: Annotated[dict | None, Field(
            description="Same shape; with connect_to_logistic_network.")] = None,
        read_hand: Annotated[bool | None, Field(description="Inserter: read the hand.")] = None,
        hand_mode: Annotated[str | None, Field(description="Inserter: hold or pulse.")] = None,
        read_contents: Annotated[bool | None, Field(
            description="Belt, assembler, furnace, chest: put the contents on the wire.")] = None,
        read_mode: Annotated[str | None, Field(
            description="Belt: pulse, hold or entire_belt_hold.")] = None,
        read_resources: Annotated[bool | None, Field(description="Mining drill.")] = None,
        resource_mode: Annotated[str | None, Field(
            description="Mining drill: this_miner or entire_patch.")] = None,
        set_filters: Annotated[bool | None, Field(
            description="Inserter: filters come from the circuit.")] = None,
        set_stack_size: Annotated[bool | None, Field(description="Inserter.")] = None,
        set_recipe: Annotated[bool | None, Field(description="Assembler.")] = None,
        read_ingredients: Annotated[bool | None, Field(description="Assembler, furnace.")] = None,
        read_working: Annotated[bool | None, Field(description="Assembler, furnace.")] = None,
        read_stopped_train: Annotated[bool | None, Field(description="Train stop.")] = None,
        send_to_train: Annotated[bool | None, Field(description="Train stop.")] = None,
        read_from_train: Annotated[bool | None, Field(description="Train stop.")] = None,
        read_trains_count: Annotated[bool | None, Field(description="Train stop.")] = None,
        set_trains_limit: Annotated[bool | None, Field(description="Train stop.")] = None,
        set_priority: Annotated[bool | None, Field(description="Train stop.")] = None,
        connect_to_logistic_network: Annotated[bool | None, Field(
            description="Inserter, belt, ...: enable by the logistic network's condition.")] = None,
        surface: Surface = None,
    ) -> str:
        """Set what a building's circuit window sets (inserter, belt, pump, offshore pump, drill, assembler, furnace, train stop, lamp, power switch): an enable condition and what it puts on the wire; instant, from anywhere (remote view opens its window wherever charted). Chests need no setting (they put their contents on the wire when wired). finished: report.circuit {control, wires, networks}, remote?. blocked: uncharted. bad_args: an unknown signal, a setting the building lacks. Combinators: set_combinator."""
        args = {"unit_number": unit_number, "enable_condition": enable_condition,
                "logistic_condition": logistic_condition, "read_hand": read_hand,
                "hand_mode": hand_mode, "read_contents": read_contents, "read_mode": read_mode,
                "read_resources": read_resources, "resource_mode": resource_mode,
                "set_filters": set_filters, "set_stack_size": set_stack_size,
                "set_recipe": set_recipe, "read_ingredients": read_ingredients,
                "read_working": read_working, "read_stopped_train": read_stopped_train,
                "send_to_train": send_to_train, "read_from_train": read_from_train,
                "read_trains_count": read_trains_count, "set_trains_limit": set_trains_limit,
                "set_priority": set_priority,
                "connect_to_logistic_network": connect_to_logistic_network, "why": why,
                "surface": surface}
        return dumps(await server.dispatch("set_circuit", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def set_combinator(
        unit_number: Annotated[int, Field(description="The combinator's unit_number.")],
        why: Why,
        signals: Annotated[list[dict] | None, Field(
            description="Constant combinator: [{signal, count}], replacing its signals.")] = None,
        enabled: Annotated[bool | None, Field(description="Constant combinator on / off.")] = None,
        first: Annotated[str | int | dict | None, Field(
            description="Arithmetic: a signal or an integer.")] = None,
        op: Annotated[str | None, Field(
            description="Arithmetic: + - * / % ^ << >> AND OR XOR.")] = None,
        second: Annotated[str | int | dict | None, Field(
            description="Arithmetic: a signal or an integer.")] = None,
        output: Annotated[str | dict | None, Field(
            description="Arithmetic: the output signal.")] = None,
        conditions: Annotated[list[dict] | None, Field(
            description="Decider: [{signal, comparator, constant | second_signal, join? "
                        "(and | or, to the previous)}].")] = None,
        outputs: Annotated[list[dict] | None, Field(
            description="Decider: [{signal, count? (\"input\" (default) copies the input "
                        "count, or an integer)}] sent while the conditions hold.")] = None,
        surface: Surface = None,
    ) -> str:
        """Set a combinator as in its window: a constant combinator's signals, an arithmetic combinator's first op second -> output, a decider combinator's conditions and outputs; instant, from anywhere (remote view opens its window wherever charted). Signals are names (\"iron-plate\", \"signal-A\", \"signal-everything\") or {name, type}. finished: report.circuit, remote?. blocked: uncharted. bad_args: an unknown signal or a missing part."""
        args = {"unit_number": unit_number, "signals": signals, "enabled": enabled,
                "first": first, "op": op, "second": second, "output": output,
                "conditions": conditions, "outputs": outputs, "why": why, "surface": surface}
        return dumps(await server.dispatch("set_combinator", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def circuit(
        unit_number: Annotated[int, Field(description="The building's unit_number.")],
    ) -> str:
        """What a player sees hovering over a building on the circuit network; no game time passes. control (its circuit settings: enable_condition, read flags, a combinator's parameters or constant signals), wires [{connector, to [{unit_number, name, connector}]}], networks {connector: {network_id, signals [{signal, type, count}]}} (the signals now on its red and green wires), disabled_by_control (true while its condition holds it off)."""
        return dumps(await server.dispatch("circuit", {"unit_number": unit_number}))

    async def set_requests(
        unit_number: Annotated[int, Field(description="The requester or buffer chest's "
                                                      "unit_number.")],
        why: Why,
        requests: Annotated[list[dict] | None, Field(
            description="[{item, count}], replacing the chest's request slots; [] clears "
                        "them.")] = None,
        request_from_buffers: Annotated[bool | None, Field(
            description="Requester chests: also request from buffer chests.")] = None,
        surface: Surface = None,
    ) -> str:
        """Set a requester or buffer chest's requests and / or a requester chest's request-from-buffers box, as clicks in its window: instant, from anywhere (remote view opens its window wherever your map is charted, on any surface). finished: report.settings.requests [{item, count}] read back, remote? when out of reach. blocked (nothing changed): uncharted. bad_args: not a requester or buffer chest."""
        args = {"unit_number": unit_number, "requests": requests,
                "request_from_buffers": request_from_buffers, "why": why, "surface": surface}
        return dumps(await server.dispatch("set_requests", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def rocket_silo(
        unit_number: Annotated[int, Field(description="The rocket silo's unit_number.")],
        why: Why,
        auto_launch: Annotated[bool | None, Field(
            description="The silo's launch-automatically box.")] = None,
        transitional_requests: Annotated[bool | None, Field(
            description="The silo's request-items-for-the-platform-in-orbit box.")] = None,
        load: Annotated[list[dict] | None, Field(
            description="[{item, count}] from your inventory into the rocket's cargo slot (the "
                        "rocket must stand: status rocket_ready). A space-platform-starter-pack "
                        "makes a platform that waits for it.")] = None,
        unload: Annotated[bool | None, Field(
            description="Take the cargo back into your inventory.")] = None,
        launch: Annotated[bool | None, Field(
            description="Press Launch (status rocket_ready only): the cargo flies to orbit.")] = None,
        platform: Annotated[str | int | None, Field(
            description="With launch: the platform (name or index) the cargo goes to: the one "
                        "waiting for the starter pack in it (default the only one waiting), or "
                        "the hub that requested the items; without it other cargo goes to "
                        "orbit.")] = None,
        surface: Surface = None,
    ) -> str:
        """Use a rocket silo's window: its boxes, the rocket's cargo slot and the Launch button, as clicks: instant. auto_launch / transitional_requests alone work from remote view on any charted surface; load / unload / launch require reach. Applied in the order auto_launch, transitional_requests, unload, load, launch. finished: report.silo (as rocket_silos), report.loaded / unloaded / launched {cargo}, remote?. blocked (nothing changed past that step): out_of_reach, uncharted, not_ready (status not rocket_ready; report.silo), no_cargo, launch_refused. bad_args: not a rocket silo."""
        args = {"unit_number": unit_number, "auto_launch": auto_launch,
                "transitional_requests": transitional_requests, "load": load, "unload": unload,
                "launch": launch, "platform": platform, "why": why, "surface": surface}
        return dumps(await server.dispatch("rocket_silo", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def platform_create(
        planet: Annotated[str, Field(description="The planet the platform orbits, e.g. nauvis.")],
        why: Why,
        name: Annotated[str | None, Field(description="The platform's name (default: random).")] = None,
    ) -> str:
        """Press New space platform for a planet, as in the platforms window: instant, from anywhere. The platform then waits for its space-platform-starter-pack, which you launch from a silo on that planet (rocket_silo load, launch); the game builds its hub when the pack arrives. finished: report.platform {index, name, state waiting_for_starter_pack}. blocked: locked (technology or planet). bad_args: unknown planet, name taken."""
        args = {"planet": planet, "name": name, "why": why}
        return dumps(await server.dispatch("platform_create", {k: v for k, v in args.items()
                                                               if v is not None}))

    async def platform_schedule(
        platform: Annotated[str | int, Field(description="The platform's name or index.")],
        why: Why,
        records: Annotated[list[dict] | None, Field(
            description="[{station, wait?: [{type, ...}], unload?}], replacing the schedule ([] "
                        "clears it). station is a space location's name you have unlocked. wait "
                        "conditions (joined with compare: and | or, default and): time {seconds}, "
                        "inactivity {seconds}, full, empty, not_empty, item_count {item, "
                        "comparator?, count}, fluid_count {fluid, comparator?, count}, "
                        "all_requests_satisfied, any_request_not_satisfied, any_request_zero, "
                        "passenger_present, passenger_not_present, damage_taken {damage}; comparator "
                        "< > = >= <= != (default >=). No wait: it leaves at once. unload: allow "
                        "unloading at the stop (default true).")] = None,
        paused: Annotated[bool | None, Field(description="The platform's pause button; a new platform starts paused (paused false lets it go).")] = None,
        go_to: Annotated[int | None, Field(
            description="The record number (1-based) it heads for now.")] = None,
    ) -> str:
        """Set a space platform's schedule as in the platform's window: instant, from anywhere. The platform leaves for the next stop by itself when thrusters have fuel and oxidizer. finished: report.platform (as platforms). bad_args: unknown platform, a stop not unlocked, a bad record or wait condition."""
        args = {"platform": platform, "records": records, "paused": paused, "go_to": go_to,
                "why": why}
        return dumps(await server.dispatch("platform_schedule", {k: v for k, v in args.items()
                                                                 if v is not None}))

    async def platform_requests(
        platform: Annotated[str | int, Field(description="The platform's name or index.")],
        why: Why,
        requests: Annotated[list[dict] | None, Field(
            description="[{item, count}] the hub requests from the planet it orbits, replacing "
                        "its manual requests; [] clears them.")] = None,
        construction_requests: Annotated[bool | None, Field(
            description="The hub's request-missing-construction-materials box.")] = None,
    ) -> str:
        """Set a space platform hub's requests, as in the hub's window: instant, from anywhere. Requested items arrive by rockets launched from the planet (rocket_silo load, launch). finished: report.platform.hub.requests read back. blocked: no_surface (no hub yet). bad_args: unknown platform or item."""
        args = {"platform": platform, "requests": requests,
                "construction_requests": construction_requests, "why": why}
        return dumps(await server.dispatch("platform_requests", {k: v for k, v in args.items()
                                                                 if v is not None}))

    async def landing_pad_requests(
        unit_number: Annotated[int, Field(description="The cargo landing pad's unit_number.")],
        requests: Annotated[list[dict], Field(
            description="[{item, count}] the pad requests from platforms in orbit, replacing its "
                        "manual requests; [] clears them.")],
        why: Why,
        surface: Surface = None,
    ) -> str:
        """Set a cargo landing pad's requests, as in its window: instant, from anywhere (remote view opens its window wherever charted). finished: report.requests read back, remote?. blocked (nothing changed): uncharted. bad_args: not a cargo landing pad, unknown item."""
        args = {"unit_number": unit_number, "requests": requests, "why": why, "surface": surface}
        return dumps(await server.dispatch("landing_pad_requests", {k: v for k, v in args.items()
                                                                    if v is not None}))

    async def platform_build(
        platform: Annotated[str | int, Field(description="The platform's name or index.")],
        why: Why,
        entities: Annotated[list[dict] | None, Field(
            description="[{name, x, y, direction?, recipe?}] entity ghosts on the platform "
                        "(its own coordinates: the hub stands at 0, 0).")] = None,
        tiles: Annotated[list[dict] | None, Field(
            description="[{x, y} | {x1, y1, x2, y2 (exclusive)}, tile? (default "
                        "space-platform-foundation)] tile ghosts; each must touch the platform's "
                        "foundation or another ghost.")] = None,
    ) -> str:
        """Place ghosts on a space platform as in remote view: instant, from anywhere, no item. The platform's hub builds them from its own inventory (platforms shows ghosts.missing). finished: report.tiles {placed, existing, refused, first_refused}, report.ghosts, report.refused, report.platform. blocked: no_surface, cannot_place (nothing placed). bad_args: unknown platform, entity or tile."""
        args = {"platform": platform, "entities": entities, "tiles": tiles, "why": why}
        return dumps(await server.dispatch("platform_build", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def space_travel(
        why: Why,
        silo: Annotated[int | None, Field(
            description="Ride up: the rocket silo's unit_number. Its rocket must be ready "
                        "(rocket_silos) and you within 3 tiles of its edge.")] = None,
        platform: Annotated[str | int | None, Field(
            description="With silo: the platform (name or index) to ride to, one with a hub "
                        "stopped over this planet; default the only one.")] = None,
        drop: Annotated[bool | None, Field(
            description="From a platform's hub: drop to the planet it is stopped over.")] = None,
    ) -> str:
        """Ride a rocket up into a space platform's hub, or drop from the hub to the planet below. Ride up (silo): as entering a ready rocket by its silo and launching it to a platform stopped over this planet (needs the first planet-discovery technology); about 35 s of game time, then you sit in the platform's hub with your inventory. In the hub you cannot walk, mine or build by hand: take / insert with the hub (its unit_number in platforms), craft, equip, platform_build ghosts (the hub builds them), platform_schedule to fly the platform, wait; other actions answer in_hub. observe_self shows space {where: hub, platform}. Drop (drop: true): the hub's drop-to-planet button once the platform is stopped over a planet: a cargo pod takes you down (about 20 s) to the planet's cargo landing pad if it has one, else to the ground; you keep only what you carry, so take a starter kit first (drills, furnaces, power, poles, belts, inserters, chests, fuel, plates). There, every tool works on that planet's surface (observe_self.surface); alerts name it. finished: report {surface, position, platform, from (ride), landing_pad? (drop)}. blocked: out_of_reach (walk within 3 tiles of the silo), not_ready (no rocket ready), no_platform (none with a hub stopped over this planet), locked (travel not researched), launch_refused, not_in_hub, travelling (the platform is between stops: wait), not_a_planet, drop_refused, timeout."""
        args = {"silo": silo, "platform": platform, "drop": drop, "why": why}
        return dumps(await server.dispatch("space_travel", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def insert_modules(
        module: Annotated[str, Field(description="A module you hold, e.g. speed-module.")],
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="One machine within reach.")] = None,
        count: Annotated[int | None, Field(
            description="One machine: how many to add (default 1). Area: how many each "
                        "machine should hold (default all its slots).")] = None,
        x1: Annotated[float | None, Field(description="Area mode: the corners (at most 64 x 64 "
                                                      "tiles) instead of unit_number.")] = None,
        y1: Annotated[float | None, Field(description="See x1.")] = None,
        x2: Annotated[float | None, Field(description="See x1.")] = None,
        y2: Annotated[float | None, Field(description="See x1.")] = None,
        entity: Annotated[str | None, Field(description="Area: only machines of this name.")]
        = None,
        recipe: Annotated[str | None, Field(description="Area: only machines making this.")]
        = None,
        replace: Annotated[bool | None, Field(
            description="Area: take out lower tiers of the same module kind to make room (they "
                        "come back to you).")] = None,
        robots: Annotated[bool | None, Field(
            description="true: order construction robots via item-request proxies from network "
                        "storage (remote view, any charted chunk); no walking, no pocket items.")]
        = None,
        surface: Surface = None,
    ) -> str:
        """Put modules into machines' module slots (assembler, furnace, drill, lab, beacon). Default: from your inventory within reach (or walking in area mode). With robots=true: place item-request proxies so construction robots deliver into free slots from network storage (works remotely on any charted surface). One machine (unit_number): instant; report.moved or report.requested, report.slots. An area (x1..y2): report {filled (machines), used, replaced?, already, skipped {reason: n}, short_of?}."""
        args = {"unit_number": unit_number, "module": module, "count": count, "why": why,
                "x1": x1, "y1": y1, "x2": x2, "y2": y2, "entity": entity, "recipe": recipe,
                "replace": replace, "robots": robots, "surface": surface}
        return dumps(await server.dispatch("insert_modules", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def remove_modules(
        unit_number: Annotated[int, Field(description="The machine's unit_number.")],
        why: Why,
        module: Annotated[str | None, Field(
            description="Only this module (default: all modules).")] = None,
        count: Annotated[int | None, Field(
            description="How many of that module (default: all of it).")] = None,
    ) -> str:
        """Take modules out of a machine's module slots into your inventory: instant, within reach. finished: report.moved, report.slots left. blocked (nothing changed): out_of_reach, no_modules, inventory_full."""
        args = {"unit_number": unit_number, "module": module, "count": count, "why": why}
        return dumps(await server.dispatch("remove_modules", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def set_train_stop(
        unit_number: Annotated[int, Field(description="The train stop's unit_number.")],
        why: Why,
        name: Annotated[str | None, Field(
            description="The stop's name, as a schedule's station names it.")] = None,
        limit: Annotated[int | None, Field(
            description="The train limit: trains allowed to head for it at once (0 or more; "
                        "-1 = no limit).")] = None,
        surface: Surface = None,
    ) -> str:
        """Set a train stop's name and / or train limit, as clicks in its window: instant, from anywhere (remote view opens its window wherever charted). finished: report.stop {name, limit, trains}, remote?. blocked (nothing changed): uncharted. bad_args: not a train stop."""
        args = {"unit_number": unit_number, "name": name, "limit": limit, "why": why,
                "surface": surface}
        return dumps(await server.dispatch("set_train_stop", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def set_schedule(
        unit_number: Annotated[int, Field(description="A locomotive's unit_number.")],
        records: Annotated[list[dict], Field(
            description="[{station, wait?: [{type, ...}]}], replacing the whole schedule ([] "
                        "clears it). station is a stop's name. wait conditions (joined with "
                        "compare: and | or, default and): time {seconds}, inactivity {seconds}, "
                        "full, empty, passenger_present, passenger_not_present, "
                        "robots_inactive, fuel_full, item_count {item, comparator?, count}, "
                        "fluid_count {fluid, comparator?, count}; comparator < > = >= <= != "
                        "(default >=). No wait: the train goes on at once.")],
        why: Why,
        mode: Annotated[str | None, Field(
            description="automatic (default when there are records) or manual: the train's "
                        "manual / automatic switch.")] = None,
        go_to: Annotated[int | None, Field(
            description="The record number (1-based) the train heads for first.")] = None,
        surface: Surface = None,
    ) -> str:
        """Set the schedule of a locomotive's train as in the train's window, and put it in automatic mode: instant, from anywhere (remote view opens its window wherever charted). Fuel goes into the locomotive with insert. finished: report.train {id, state, manual, schedule}, report.unknown_stations (names no stop of yours has), remote?. blocked (nothing changed): uncharted. bad_args: not a locomotive, a bad record or wait condition."""
        args = {"unit_number": unit_number, "records": records, "mode": mode, "go_to": go_to,
                "why": why, "surface": surface}
        return dumps(await server.dispatch("set_schedule", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def take(
        unit_number: Annotated[int, Field(description="The building's unit_number.")],
        why: Why,
        item: Annotated[str | None, Field(description="Only this item; default: all of that "
                                                      "inventory.")] = None,
        count: Annotated[int | None, Field(description="How many of `item` (needs item); "
                                                       "default all.")] = None,
        inventory: Annotated[str | None, Field(
            description="output (default for machines: the products), chest (default for "
                        "chests), ammo (default for turrets), fuel, input or any.")] = None,
    ) -> str:
        """Take items from one of your buildings into your inventory: instant. Within reach: 10
        tiles to the building's edge. From a furnace take the output (plates). A
        burner-mining-drill has no output (it drops ore in front of it): only fuel. finished:
        report.moved, report.contents; partial: report.short with short_reason full (your
        inventory filled) or only_had. blocked (nothing moved): out_of_reach, no_item (none
        there yet: wait), full (no room at all)."""
        args = {"unit_number": unit_number, "why": why, "item": item, "count": count,
                "inventory": inventory}
        return dumps(await server.dispatch("take", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def service(
        targets: Annotated[list[int] | dict[str, Any], Field(
            description="Your buildings: a list of 1 to 500 unit_numbers (no repeats), or "
                        "{\"area\": {\"x1\", \"y1\", \"x2\", \"y2\"} (at most 256 tiles "
                        "per side), \"names\"?: [entity names], \"types\"?: [entity types]}: "
                        "every building of yours with an inventory standing there (at most "
                        "500).")],
        why: Why,
        insert: Annotated[dict[str, Any] | None, Field(
            description="{item: n} puts n into each target (fewer when you hold fewer); "
                        "{item: \"fill\"} offers one stack and the building keeps what fits; "
                        "{item: {\"upto\": n}} tops each target up to n of that item (its "
                        "fuel, input, chest and ammo inventories counted). Items go in name "
                        "order, "
                        "one transfer each.")] = None,
        take: Annotated[dict[str, Any] | None, Field(
            description="{\"items\": [item, ...] or \"all\", \"inventory\"?: output "
                        "(default for machines), chest (default for chests), ammo (default "
                        "for turrets), fuel, input or any}: as take does, one transfer per item (one for all).")] = None,
        keep: Annotated[dict[str, Any] | None, Field(
            description="{item: n}: insert never takes your own count of that item below "
                        "n.")] = None,
        on_short: Annotated[str | None, Field(
            description="When you hold none of an insert item (beyond keep): skip (default: "
                        "go on with the other items; the call ends when no insert item and "
                        "nothing to take is left) or stop (end the call there).")] = None,
        order: Annotated[str | None, Field(
            description="route (default: stances nearest first, several targets per stance) "
                        "or given (the list's order, one stance per target).")] = None,
    ) -> str:
        """Fill and / or empty many of your buildings in one call. You walk a route and insert /
        take at each, exactly as insert and take do (reach 10 tiles to a building's edge, the
        same slot rules and the one-stack-per-slot cap), one transfer per game tick, walking at
        walking speed between stances; game time passes. The route groups targets into stances:
        a stance's targets are all within reach from one spot; stances are taken nearest first
        from where you stand. Every target is checked first: one that is not your building, has
        no inventory (or not the one take names), or is on another surface refuses the call
        (bad_args naming it) and nothing moves. A target whose work would move nothing as it
        stands (an upto it already holds, nothing to take) is not walked to. finished:
        report.moved_in / moved_out (totals per item), served / skipped (skipped_by reason:
        not_accepted, out_of_item, unreachable (no path), out_of_reach, gone), per_target
        [[unit_number, name, {item: +in / -out}, reason?]] (at most 60, per_target_total),
        remaining (unit_numbers not done; remaining_total), walked, stances, transfers;
        report.stopped (out_of_item with on_short stop, inventory_full when a take filled your
        inventory) if it ended early. blocked: nothing moved (reason inventory_full,
        out_of_item, or why every target was skipped). interrupted: what moved stays moved,
        report.remaining lists the rest; call it again to continue."""
        args = {"targets": targets, "why": why, "insert": insert, "take": take, "keep": keep,
                "on_short": on_short, "order": order}
        return dumps(await server.dispatch("service", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def configure(
        unit_number: Annotated[int, Field(description="The building's unit_number.")],
        why: Why,
        recipe: Annotated[str | None, Field(
            description="Assembling machines: recipe name.")] = None,
        rotate: Annotated[str | None, Field(
            description="cw (R) or ccw (shift+R): turn one step (not with direction).")] = None,
        direction: Annotated[str | None, Field(
            description="north/east/south/west: face directly (not with rotate).")] = None,
    ) -> str:
        """Set an assembling machine's recipe and/or turn a building (reach 10; instant).
        Furnaces choose their own recipe: never set one. Turn drills, inserters or belts with
        rotate or direction. Recipe changes return contents (report.returned). finished:
        report.entity {name, recipe, direction}. blocked: out_of_reach, recipe_unavailable,
        inventory_full, cannot_rotate."""
        args = {"unit_number": unit_number, "why": why, "recipe": recipe, "rotate": rotate,
                "direction": direction}
        return dumps(await server.dispatch("configure", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def set_research(
        why: Why,
        technology: Annotated[str | None, Field(
            description="Research this next (the rest of the queue stays after it).")] = None,
        queue: Annotated[list[str] | None, Field(
            description="Replace the whole queue, in order (at most 7; [] stops "
                        "research).")] = None,
    ) -> str:
        """Choose research, from anywhere: instant. Give technology or queue. Lab research needs
        labs with power and science packs. finished: report.current, report.queue. blocked
        (nothing changed): prerequisites_missing (report.missing: research or queue those first),
        unavailable (a trigger technology: it is not researched in labs but completes when you
        do what report.trigger says, e.g. craft 10 copper-plate), already_researched,
        queue_full."""
        args: dict[str, Any] = {"why": why, "technology": technology}
        if queue is not None:
            args["queue"] = queue
        return dumps(await server.dispatch("set_research", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def research(
        technology: Annotated[str | None, Field(
            description="Also show this technology in detail.")] = None,
    ) -> str:
        """Your force's research: current (progress 0..1), queue, and what can be researched
        now (available: name with cost {packs, count, seconds_per_unit}, or trigger for
        technologies completed by doing something). No game time passes."""
        args = {} if technology is None else {"technology": technology}
        return dumps(await server.dispatch("research", args))

    async def wait(
        why: Why,
        ticks: Annotated[int | None, Field(
            description="Wait exactly this many ticks (60 = 1 s), 1 to 36000.")] = None,
        until: Annotated[dict[str, Any] | None, Field(
            description="ONE condition: {\"entity_output\": {\"unit_number\", \"item\", "
                        "\"count\"}} (a building's output or chest holds count), "
                        "{\"item_count\": {\"name\", \"count\"}} (your inventory), "
                        "{\"entity_status\": {\"unit_number\", \"status\"}} (working, no_fuel, "
                        "no_ingredients, full_output, ...), {\"research_done\": true} (the "
                        "current one), {\"research_done\": \"<technology>\"}, "
                        "{\"respawned\": true} (you have a character again after dying; while "
                        "dead only ticks, respawned and research_done are taken), "
                        "{\"queue_empty\": true} (your crafting queue is empty) or "
                        "{\"crafted\": {\"recipe\" or \"item\", \"count\"?}} (with count: that "
                        "many crafts of the recipe, or items made by your crafts, finished "
                        "during this wait; without count: none of them left in your crafting "
                        "queue).")] = None,
        max_ticks: Annotated[int | None, Field(
            description="With until: give up after this many ticks (default and at most "
                        "36000 = 10 game minutes).")] = None,
    ) -> str:
        """Let game time pass while you stand still: furnaces smelt, drills mine, labs research.
        Use it instead of repeated observations when machines need time. finished with
        report.condition_met true (report.waited, report.value; waited 0 if it already held),
        or finished / max_ticks with condition_met false (it did not happen: look with entity).
        blocked / entity_gone; blocked / inventory_full (queue_empty, crafted: your crafting
        queue waits for room in your inventory). About 2 real minutes per call: then yielded, call
        continue_command to wait on. A burner-mining-drill has no output: watch the furnace it
        feeds."""
        args = {"why": why, "ticks": ticks, "until": until, "max_ticks": max_ticks}
        return dumps(await server.dispatch("wait", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def entity(
        unit_number: Annotated[int | None, Field(
            description="The entity's unit_number.")] = None,
        x: Annotated[float | None, Field(description="Its position (with y and name).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="Its name at (x, y).")] = None,
        since: Since = None,
        surface: Surface = None,
    ) -> str:
        """One entity in detail (within 64 tiles; no game time passes): entity_status (working,
        no_fuel, no_ingredients, full_output, waiting_for_space_in_destination,
        no_minable_resources, ...), recipe, crafting_progress, inventories (yours: fuel / input /
        output / chest / ammo), burner {burning, remaining_mj}, drop_position / drop_target (where a
        drill or inserter puts items, and what takes them), pickup_position (an inserter's),
        mining_target, health. Only what your map shows (your buildings anywhere, anything else
        in a charted chunk).
        Use it to find out why a machine is not working."""
        args = {"surface": surface, "unit_number": unit_number, "x": x, "y": y, "name": name, "since": since}
        return dumps(await server.dispatch("entity", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def data(
        recipe: Annotated[str | None, Field(description="A recipe name.")] = None,
        item: Annotated[str | None, Field(description="An item name.")] = None,
        entity: Annotated[str | None, Field(description="An entity name.")] = None,
        technology: Annotated[str | None, Field(description="A technology name.")] = None,
        facts: Annotated[str | None, Field(
            description="Instead: materials, machines, directions, research or power.")] = None,
    ) -> str:
        """Game facts a player can read in game (tooltips, Factoriopedia); exactly one name; no
        game time passes. recipe: seconds, ingredients, products, enabled (researched),
        hand_craftable, made_in. item: stack_size, place_result, fuel_value_mj, made_by.
        entity: size, collision_box, crafting / mining speed, mining_area_radius,
        energy_source, energy_usage_kw, max_underground_distance, wire_reach,
        supply_area_distance; drills: drop_offset, inserters: pickup_offset and drop_offset,
        each as {north, east, south, west: {x, y}} for the direction it faces, relative to the
        entity's centre (the x, y it is placed at). technology: cost or trigger, prerequisites,
        unlocks. Use it instead of guessing numbers."""
        args = {"recipe": recipe, "item": item, "entity": entity, "technology": technology,
                "facts": facts}
        return dumps(await server.dispatch("data", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def production(
        items: Annotated[list[str] | None, Field(
            description="Item names, e.g. [\"iron-plate\", \"iron-ore\"] (at most 20).")] = None,
        fluids: Annotated[list[str] | None, Field(
            description="Fluid names (at most 20).")] = None,
        seconds: Annotated[int | None, Field(
            description="The window: 60 (default), 600 or 3600 seconds of game time.")] = None,
        since: Since = None,
        surface: Surface = None,
    ) -> str:
        """Your force's production statistics, as the production window (P) shows them; no game
        time passes. Per name: produced_per_min / consumed_per_min over the last `seconds`,
        produced / consumed in that window, and totals since the map began. Everything counts
        (hand crafting too). Use it to verify an objective: wait a game minute, then check."""
        args = {"surface": surface, "items": items, "fluids": fluids, "seconds": seconds, "since": since}
        return dumps(await server.dispatch("production", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def spm(
        seconds: Annotated[int | None, Field(
            description="The window, 60 to 600 (60 or less reads the last minute, more the last "
                        "10 minutes); default 300.")] = None,
    ) -> str:
        """Science per minute (SPM): full sets consumed by labs per minute, which is the lowest
        consumption among the packs the current research needs (making one pack in excess does
        not raise it). Returns full_set, limited_by (the pack that limits it), per-pack
        made_per_min / consumed_per_min, the labs (count, working, missing_packs, productivity_pct)
        and research_per_min (full_set with lab productivity). No game time passes."""
        args = {} if seconds is None else {"seconds": seconds}
        return dumps(await server.dispatch("spm", args))

    async def stock(
        items: Annotated[list[str], Field(description="Item names, 1 to 8, e.g. [\"stone\", "
                                          "\"iron-plate\"].")],
        nearest: Annotated[int | None, Field(description="How many of the nearest buildings to "
                                             "list per item, 1 to 10; default 3.")] = None,
    ) -> str:
        """Where items are already stored: your chests, vehicles and finished-output slots
        (furnace results, assembler outputs) on this surface that hold each item. Per item:
        total, buildings, nearest [[unit_number, name, x, y, count, inventory, distance]],
        nearest to the character first. Check it before mining, smelting or crafting something
        by hand: take it from storage when it is there. No game time passes."""
        args: dict[str, Any] = {"items": items}
        if nearest is not None:
            args["nearest"] = nearest
        return dumps(await server.dispatch("stock", args))

    async def trace(
        item: Annotated[str, Field(description="The item that is short, e.g. "
                                   "\"iron-gear-wheel\".")],
        x: Annotated[float | None, Field(description="Where to look (default: you).")] = None,
        y: Annotated[float | None, Field(description="With x.")] = None,
        radius: Annotated[int | None, Field(description="Tiles around it, 1 to 256; default "
                                            "64.")] = None,
        depth: Annotated[int | None, Field(description="Input levels followed, 1 to 5; default "
                                           "3.")] = None,
    ) -> str:
        """Why an item is short, in one read: its supply chain followed backwards near a place.
        verdict: no_producer, producers_idle_inputs (stops_at: where the chain stops),
        too_few_producers (machines_needed), delivery, power, fuel or ok. tree: made_by
        (machines by state, rate_per_s_max, measured rate_per_s), used_by (demand_per_s),
        delivered_by (belt state and flow, chest, hand), short_of (the same for missing
        inputs). No game time passes."""
        args: dict[str, Any] = {"item": item}
        for k, v in (("x", x), ("y", y), ("radius", radius), ("depth", depth)):
            if v is not None:
                args[k] = v
        return dumps(await server.dispatch("trace", args))

    async def area_status(
        x1: Annotated[float | None, Field(description="The area's left edge (map tiles); "
                                                      "no area: the whole factory.")] = None,
        y1: Annotated[float | None, Field(description="Its top edge.")] = None,
        x2: Annotated[float | None, Field(description="Its right edge, at most 256 tiles from "
                                                      "x1.")] = None,
        y2: Annotated[float | None, Field(description="Its bottom edge, at most 256 tiles "
                                                      "from y1.")] = None,
        since: Since = None,
        surface: SurfaceAll = None,
    ) -> str:
        """Your buildings in an area at a glance, as alt-mode shows them; no game time passes.
        With no area: the whole factory in one short read (start here).
        No area: modules (the ones not fine, worst first): "<plan> <recipe> xN @x,y: 64%
        working, ~3.1 of 4.8/s; no_ingredients 30% (copper-cable); no_power 2" (machines of
        one recipe within 10 tiles form a module; <plan> is the stored plan it stands in; the
        share is over the last 5-10 game minutes, rates at base speed); fine (the rest, with
        full-speed rates), power, research, alerts.
        An area: use it to find what is starved or stuck instead of opening buildings one by one.
        machines: {name: {status: count}} (working, no_ingredients, no_fuel, full_output,
        no_power, low_power, ...). problems: machines not working, grouped by name and state (at most 12 machines
        listed; problems_total counts all) {name, status, recipe, lacks (what two crafts need
        that the input does not hold: {item: count}), full (the items it is full of), ammo
        (a turret's ammo), at: [[unit_number, x, y], ...]}. Turrets count as machines: working
        (armed) or no_ammo.
        short (when machines starve): {machines_lacking: {item: how many starved machines lack
        it}, from_outside: the lacked items no machine in the area makes}.
        inserters: {status: count}. belts: counts of runs by state; runs (the backed up, then
        empty ones, at most 3; detail: true adds the moving ones, up to 5): a run is belts
        feeding one another {state backed_up / empty / moving, from,
        to, direction, belts, fill {left, right} 0..1 of each lane's capacity, items per lane}.
        backed_up: both lanes at least 90% full (nothing takes the items at its end).
        damaged (when some are): turrets, walls and gates below full health {count, worst
        [{name, unit_number, position, health_pct}]}: `repair` them."""
        args = {"surface": surface, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "since": since}
        return dumps(await server.dispatch("area_status", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def power(
        unit_number: Annotated[int | None, Field(
            description="One of your poles: only its network. Default: every network.")] = None,
        since: Since = None,
        surface: SurfaceAll = None,
    ) -> str:
        """Your electric networks, as a pole's electric network window shows them; no game time
        passes. Per network (the most demanding first, at most 10): satisfaction (0..1: the share
        of what consumers asked for that they got; below 1 machines slow down), demand_w (what
        consumers ask for now), production_max_w (what producers can give now), transfer_w,
        minute {consumption_w, production_w, consumers / producers [{name, watts}]} averaged
        over the last game minute, accumulators, poles. A power_low game event comes when a
        network stays below 1 for 5 s."""
        args = {k: v for k, v in {"surface": surface, "unit_number": unit_number, "since": since}.items()
                if v is not None}
        return dumps(await server.dispatch("power", args))

    async def supply(
        items: Annotated[list[str] | None, Field(
            description="Item names, at most 10 (default: every item the machines in the area "
                        "consume, the most short first).")] = None,
        x1: Annotated[float | None, Field(description="An area: its left edge (with y1, x2, y2; "
                                          "at most 256 tiles per side). Default: all your "
                                          "machines.")] = None,
        y1: Annotated[float | None, Field(description="The area's top edge.")] = None,
        x2: Annotated[float | None, Field(description="Its right edge.")] = None,
        y2: Annotated[float | None, Field(description="Its bottom edge.")] = None,
        surface: Surface = None,
    ) -> str:
        """What your machines consume against what is made, per item; no game time passes.
        items: {item, produced_s, consumed_s (your force's production statistics, last minute,
        items per second), demand_s (what the consumer machines in the area would take at full
        speed: ingredient amount x crafting speed / recipe time, summed), ratio (produced_s /
        demand_s), starved (consumer machines short of it), consumers}, the starved and lowest
        ratio first. trace: the shortest-supplied item followed upstream, step by step through
        what its producers lack: {item, actual_s, producers, possible_s (at full speed), working,
        starved, full_output, lacking {item: machines}}, ending at drills {drills, ore_s,
        working, full_output, depleted_drills (drills with no resource under them in the
        area)}. Numbers, not advice: produced and consumed count the whole force; demand, the
        counts and possible_s count the machines in the area."""
        args = {"surface": surface, "items": items, "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        return dumps(await server.dispatch("supply", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def bottlenecks(
        x1: Annotated[float, Field(description="The area's left edge (map tiles).")],
        y1: Annotated[float, Field(description="Its top edge.")],
        x2: Annotated[float, Field(description="Its right edge, greater than x1; at most 256 "
                                               "tiles from x1.")],
        y2: Annotated[float, Field(description="Its bottom edge, greater than y1; at most 256 "
                                               "tiles from y1.")],
        surface: Surface = None,
    ) -> str:
        """The measured limit of each machine group, belt run and inserter group in an area, and
        what the next unlocked tier would change; no game time passes. Entries: at most 12 (6
        without detail), the largest gap_s first, entries_total counts all; each with kind:
        machine {name, recipe, count, limit: speed (working with input buffered: it runs flat
        out) / input (starved: an upgrade does nothing) / output (full_output) / depleted /
        other, affected, counts, lacks, next {name, crafting_speed, from_speed, item, now_s,
        after_s, input_short [{item, produced_s, demand_after_s}: the ingredient the force does
        not make that fast]} only when the next tier is unlocked and the limit is speed};
        belt {name, from, to, belts, fill, capacity_s, limit: belt_capacity (a lane at least 90%
        full while machines in the area are starved of its item: starved_downstream) or full
        (a dense lane and nothing starved of its item), next
        {name, capacity_s, supply_short {item, produced_s}}}; inserter {feeds, side, inserter,
        inserters, have_s, need_s (items per second, estimated from rotation speed x stack size),
        next {name, have_s, resulting_s}} where the inserters feeding or emptying a machine
        carry less than it needs. gap_s is the items per second the limit costs or the next tier
        would add."""
        args = {"surface": surface, "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        return dumps(await server.dispatch("bottlenecks", args))

    async def efficiency(
        x1: Annotated[float, Field(description="The area's left edge (map tiles).")],
        y1: Annotated[float, Field(description="Its top edge.")],
        x2: Annotated[float, Field(description="Its right edge, greater than x1; at most 256 "
                                               "tiles from x1.")],
        y2: Annotated[float, Field(description="Its bottom edge, greater than y1; at most 256 "
                                               "tiles from y1.")],
        seconds: Annotated[float | None, Field(
            description="The window to average over, game seconds, at most 600 (default 60).")
                           ] = None,
        surface: Surface = None,
    ) -> str:
        """How much of the time each machine group in an area works, and where supply and demand
        differ, with the ratio change that closes it; no game time passes. The mod samples the
        machines' status icons every half second in the areas asked about (the first call starts
        it: window_s says how many seconds were sampled, so ask again later for an average).
        groups (the lowest utilisation first): {group (machine:recipe), count, utilisation (share
        of time working), states (share per working / no_ingredients / output_full / no_power),
        limited_by, max_s and actual_s (items per second at full speed and measured)}. items
        (the worst first), per item the area consumes: demand_s (consumers at 100%), supply_s
        (producers in the area at 100%), imported_s (measured on belts entering the area),
        actual_s, status short (gap_s, gap_machines; fix add {group, machines}, or raise_input_s
        when nothing in the area makes it, input_belt_full {belt, fill, upgrade_to}; already_idle
        names upstream groups with spare capacity, inputs_short the starved group's missing
        inputs) / not_arriving (supply covers the demand but the consumers wait: belts or
        inserters between) / over (excess_s; fix remove {group, machines}). belts crossing the
        edge: {kind in / out, belt, fill, lane_fill, capacity_s, saturated, next}; a full lane may
        be backed up, so its flow is an upper bound. Fluids are balanced by recipe amounts only."""
        args = {"surface": surface, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "seconds": seconds}
        return dumps(await server.dispatch("efficiency", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def rocket_silos(surface: Surface = None) -> str:
        """Your rocket silos: unit_number, position, status (building_rocket, rocket_ready, doors_opening, rocket_flying, ...), rocket_ready, parts / parts_needed, auto_launch, transitional_requests (request items for the platform in orbit), cargo (the rocket's cargo slot, once it stands) and cargo_slots. No game time passes. Game events rocket_ready and platform_trouble come by themselves."""
        return dumps(await server.dispatch("rocket_silos", {k: v for k, v in {"surface": surface}.items()
                                                            if v is not None}))

    async def landing_pad(surface: Surface = None) -> str:
        """Your cargo landing pads on this surface: unit_number, position, items (what the pad holds, delivered by rockets from platforms), free_slots and requests [{item, count}]. No game time passes."""
        return dumps(await server.dispatch("landing_pad", {k: v for k, v in {"surface": surface}.items()
                                                           if v is not None}))

    async def platforms(
        name: Annotated[str | None, Field(description="Only the platform with this name.")] = None,
        index: Annotated[int | None, Field(description="Only the platform with this index.")] = None,
        limit: Annotated[int | None, Field(description="Platforms listed (default and most: 20 lines, 10 full).")] = None,
        start: Annotated[int | None, Field(description="List from this platform on (next_start pages on).")] = None,
        full: Annotated[bool | None, Field(description="true: full rows, not lines.")] = None,
    ) -> str:
        """Your space platforms and the space locations you have unlocked (locations). Default: one line per platform (state, where, thrusters fuelled, trouble). Full rows by name, index or full: index, name, state (waiting_for_starter_pack, starter_pack_on_the_way, on_the_path, waiting_at_station, waiting_for_departure, no_path, no_schedule, paused), paused, location (where it is stopped) or route {connection, from, to, progress 0 to 1}, speed, destination, schedule {current, records [{station, wait, unload}]}, hub {unit_number, items, free_slots, requests [{item, count}], construction_requests}, thrusters {count, fuelled, fuel, oxidizer}, collectors, turrets, damaged_tiles, ghosts {count, tiles, needs, missing (what the hub lacks)}, completed_trips. No game time passes. Game event platform_trouble comes by itself."""
        args = {"name": name, "index": index, "limit": limit, "start": start, "full": full}
        return dumps(await server.dispatch("platforms", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def trains(
        id: Annotated[int | None, Field(description="Only this train (its id).")] = None,
        unit_number: Annotated[int | None, Field(
            description="Only the train this locomotive or wagon is in.")] = None,
        station: Annotated[str | None, Field(
            description="Only trains whose schedule names this stop, and the stops of that "
                        "name.")] = None,
        limit: Annotated[int | None, Field(description="Trains listed (default and most 40; "
                                                       "those in trouble first).")] = None,
    ) -> str:
        """Your trains and train stops; no game time passes. Per train: id, state (on_the_path, wait_station, wait_signal, arrive_signal, arrive_station, no_path, no_schedule, manual_control, manual_control_stop, destination_full), manual, station (where it stands), destination, speed (tiles per second), position, locomotives (unit_numbers), carriages, cargo {items, fluids}, fuel, schedule {current, records [{station, wait}]}, stuck (no_path / not_moving when it is). Per stop: unit_number, name, position, direction, limit (absent = none), trains (stopped and on their way), stopped (train id), connected (to a rail). Also train_count, stop_count and states (counts). Game event train_stuck comes by itself."""
        args = {"id": id, "unit_number": unit_number, "station": station, "limit": limit}
        return dumps(await server.dispatch("trains", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def enemies(
        x: Annotated[float | None, Field(description="Centre of the look (default: you).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        radius: Annotated[float | None, Field(
            description="Tiles around the centre (default 64, most 256).")] = None,
        defence: Annotated[bool | None, Field(
            description="true: your defence rating instead (no x, y, radius).")] = None,
    ) -> str:
        """Enemy units, spawners, worms and bases near a point, as your map and your eyes show them (charted chunks, or within 40 tiles of you), or your defence rating; no game time passes. units (nearest 30), spawners, worms, others (demolishers): each unit_number, name, kind, position, health, max_health, distance; *_total counts. bases: spawner clusters with place, radius, spawners, worms, worm_names, units nearby, distance (from you to the nearest part), nearest (that position), threat {score, level low / medium / high} (worms weighted by size, spawners by the evolution factor), nearest_base. evolution {factor, unit_tier}. Game event enemy_base_near comes by itself.

defence: true rates each defended site (your turrets chained within 24 tiles) against the units the evolution sends: evolution {factor, per_hour, units_pct (the mix now), next {at, units, eta_minutes}}; bonuses {ammo category: {damage, speed}} (research); sites (worst first): place, turrets, weapons [{turret, ammo | fluid, n}], empty / idle turrets, fill_pct, walls {total, facing (toward the nearest nest)}, nearest_nest, beats (the largest attack group of the mix it kills without losing a turret, from the prototypes' health, resistances, speed and the turrets' damage), verdict holds (20+) / marginal (8+) / outgunned, vs (the unit that slows it most), reason, in_30_min {verdict, beats} (at the current trend), under_attack, attacks_coming, damaged {count, worst [{name, unit_number, position, health_pct}]} (turrets and walls below full health); outgunned, marginal counts; nests_absorbing: charted spawners in polluted chunks within 224 tiles of your buildings (they send the attacks): place, spawners, worms, threat, distance, nearest_building. Game events defence_outgunned, evolution_tier, nest_absorbing_pollution and buildings_damaged come by themselves."""
        args = {"x": x, "y": y, "radius": radius, "defence": defence}
        return dumps(await server.dispatch("enemies", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def shoot(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="The enemy's unit_number (from enemies).")] = None,
        x: Annotated[float | None, Field(
            description="Instead of unit_number: the enemy nearest this point (within 3 tiles).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        duration_s: Annotated[float | None, Field(
            description="Most seconds to fire (default 10, most 120).")] = None,
    ) -> str:
        """Shoot an enemy you can see until it dies. You hold the shoot key with the gun that has ammunition: game time passes until the target dies, the ammunition is out or duration_s is over. The game decides range, reloading, ammo use and damage; enemy hits do not stop it. finished: report {kills, ammo_used (rounds), damage_taken, health, target {name, unit_number, alive, health}, gun}. blocked: no_gun, no_ammo, no_target, not_enemy (only enemy units, worms and spawners you can see), out_of_range (report.distance, report.range: walk closer), timeout."""
        args = {"unit_number": unit_number, "x": x, "y": y, "duration_s": duration_s, "why": why}
        return dumps(await server.dispatch("shoot", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def attack_base(
        x: Annotated[float, Field(description="A point in the enemy base (a spawner or worm).")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        retreat_health: Annotated[float | None, Field(
            description="Retreat when your health falls under this fraction (default 0.4).")] = None,
    ) -> str:
        """Clear the enemy base within 45 tiles of a point with your gun. You walk within gun range and shoot nearby biters, then worms, then spawners. It walks back to where it started when your health falls under retreat_health, your ammunition runs out or 5 game minutes pass. finished: report {cleared, kills {units, worms, spawners}, ammo_used, damage_taken, health_start, health, remaining {spawners, worms}, position}. blocked: retreated (report.retreat_reason: health, no_ammo, timeout), no_base (none seen there), no_gun, no_ammo, no_path."""
        args = {"x": x, "y": y, "why": why, "retreat_health": retreat_health}
        return dumps(await server.dispatch("attack_base", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def repair(
        x: Annotated[float, Field(description="Centre of the area.")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        radius: Annotated[float | None, Field(
            description="Tiles around x, y (default 20, most 64).")] = None,
    ) -> str:
        """Repair your damaged buildings near a point by hand, with the repair packs you carry. Turrets, walls and gates first, then the rest, nearest first: you walk within reach of each and hold repair on it until it is at full health (game time passes: 120 health a second, 240 on walls; a pack is 600 health, 1200 on walls). finished: report {repaired, packs_used, packs_left, health_restored, walked}. blocked: no_repair_packs (report.remaining: what is still damaged), nothing_damaged, under_attack (an enemy hit you: your gun answers; repair after the fight), out_of_reach, cannot_repair, timeout (5 game minutes). Robots with repair packs in their network repair inside its construction area by themselves."""
        args = {"x": x, "y": y, "why": why, "radius": radius}
        return dumps(await server.dispatch("repair", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def use_item(
        item: Annotated[str, Field(description="A capsule in your inventory: raw-fish, "
                                               "grenade, poison-capsule, ...")],
        why: Why,
        x: Annotated[float | None, Field(
            description="Where to throw it (within its range); not for raw-fish.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
    ) -> str:
        """Use a capsule from your inventory; instant. As with your hands: raw-fish heals you, a grenade or other capsule is thrown at x, y. finished: report {used, count_left, health_before, health_after, position?}. blocked: no_item, not_a_capsule, out_of_range (report.range), cooldown, uncharted, cannot_use."""
        args = {"item": item, "x": x, "y": y, "why": why}
        return dumps(await server.dispatch("use_item", {k: v for k, v in args.items()
                                                        if v is not None}))

    async def grid_insert(
        equipment: Annotated[str, Field(description="An equipment item in your inventory, e.g. "
                                                     "solar-panel-equipment, battery-equipment.")],
        why: Why,
        x: Annotated[int | None, Field(
            description="The grid cell for its top left corner (0 is the grid's left); "
                        "default: the first place that fits.")] = None,
        y: Annotated[int | None, Field(description="See x (0 is the grid's top).")] = None,
    ) -> str:
        """Put equipment from your inventory into the worn armor's equipment grid, as in the armor window: instant. finished: report {equipped {name, item, x, y}, grid {width, height, equipment {name: n}, free_cells, at [{name, x, y}], shield?, max_shield?, battery?}}. blocked (nothing changed): no_item, not_equipment, no_grid (no armor, or it has no grid), no_room."""
        args = {"equipment": equipment, "x": x, "y": y, "why": why}
        return dumps(await server.dispatch("grid_insert", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def grid_remove(
        equipment: Annotated[str, Field(description="An equipment name or its item name in "
                                                    "the grid.")],
        why: Why,
        x: Annotated[int | None, Field(description="The grid cell of the one to take out "
                                                   "(default: the first of that name).")] = None,
        y: Annotated[int | None, Field(description="See x.")] = None,
    ) -> str:
        """Take equipment out of the worn armor's grid back to your inventory: instant. finished: report {removed {name, item, x, y}, grid}. blocked: not_found, no_grid, inventory_full."""
        args = {"equipment": equipment, "x": x, "y": y, "why": why}
        return dumps(await server.dispatch("grid_remove", {k: v for k, v in args.items()
                                                           if v is not None}))

    async def pollution(
        radius: Annotated[int | None, Field(
            description="Tiles around your spawn, 1 to 2048 (default 512).")] = None,
    ) -> str:
        """The map's pollution overlay around your spawn, as your map shows it (charted chunks
        only); no game time passes. total (every charted chunk), chunks / polluted_chunks /
        polluted_sum within the radius, uncharted_chunks (within the radius, not charted: their
        pollution and spawners are unknown), most (the most polluted chunk), farthest (the
        polluted chunk farthest from spawn: how far the cloud reaches), spawners in charted
        chunks {count within the radius, polluted (standing in pollution: they will send
        attacks), nearest, nearest_polluted}, attacks since the run began {hits, attacked,
        lost}. Game events attacked and pollution_at_spawner come by themselves."""
        args = {} if radius is None else {"radius": radius}
        return dumps(await server.dispatch("pollution", args))

    async def map(
        x1: Annotated[float | None, Field(description="An area: its left edge (with y1, x2, "
                                                      "y2). Default: everything charted.")] = None,
        y1: Annotated[float | None, Field(description="The area's top edge.")] = None,
        x2: Annotated[float | None, Field(description="The area's right edge.")] = None,
        y2: Annotated[float | None, Field(description="The area's bottom edge.")] = None,
        radius: Annotated[float | None, Field(
            description="Or a circle: tiles around you (or around x, y), 1 to 2048.")] = None,
        x: Annotated[float | None, Field(description="The circle's centre (with y and "
                                                     "radius); default: you.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        types: Annotated[list[str] | None, Field(
            description="Any of \"resources\", \"enemies\", \"buildings\" (default all "
                        "three).")] = None,
        page: Annotated[int | None, Field(
            description="Page of the lists (20 per page, nearest first; default 1).")] = None,
        resource: Annotated[str | None, Field(
            description="Only this resource's patches, e.g. iron-ore.")] = None,
        ore_tiles: Annotated[dict[str, Any] | None, Field(
            description="{resource, x1, y1, x2, y2}: instead of the patches, every tile of "
                        "that resource in the area (whole tiles, at most 256 per side), as the "
                        "ore overlay shows it. Goes alone, without the other arguments.")] = None,
        since: Since = None,
        surface: Surface = None,
    ) -> str:
        """Your map, as the map screen shows it: only chunks your force has charted, never
        unknown land; no game time passes. Distances are from you to the centre.
        - resources: ore patches {name, tiles, amount, bbox, centre, distance, fluid? (crude
          oil: tiles counts its wells)}, nearest first, 20 per page {total, page, pages};
          by_name totals {patches, tiles, amount} per resource. Only the part of a patch in
          charted chunks (and in the area) is counted.
        - enemies: enemy bases in charted chunks {spawners, worms, centre, bbox, distance},
          nearest first and paged the same way; spawners / worms totals.
        - buildings: your own buildings {count, bbox, types (count per entity type)}.
        - charted: {chunks, chunk_bbox, tile_bbox} of everything charted (chunks are 32 tiles);
          with an area or radius also covered (charted chunks in it) and uncharted_chunks (in
          it, not charted: unknown land, not empty land).
        With ore_tiles: rows [[y, x, w, x, w, ...], ...] (per tile row y, the runs of ore tiles,
        each starting at x and w tiles long), tiles, amount {total, min, max, mean per tile},
        charted_chunks, uncharted_chunks and uncharted [[cx, cy], ...] (chunks of the area not
        charted: unknown, not empty; their ore is neither listed nor counted). A long answer
        lists the first rows only: truncated, rows_listed, rows_total and next_y1 (ask again
        with y1 = next_y1); the totals are always over the whole area."""
        args = {"surface": surface, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "radius": radius, "x": x, "y": y,
                "types": types, "page": page, "resource": resource, "ore_tiles": ore_tiles,
                "since": since}
        return dumps(await server.dispatch("map", {k: v for k, v in args.items()
                                                   if v is not None}))

    async def can_place(
        name: Annotated[str, Field(description="An entity name, e.g. electric-mining-drill.")],
        positions: Annotated[list[list[float]], Field(
            description="1 to 200 positions [x, y] to test.")],
        direction: Annotated[str | None, Field(
            description="north, east, south or west (default north).")] = None,
    ) -> str:
        """Could this entity stand at each position, by the game's own placement check (the
        green or red ghost a player sees while placing)? Reach and your inventory are not
        counted; no game time passes, nothing is built. Each position is snapped as the game
        snaps it. placeable: the snapped positions [x, y] that can be built. refused: grouped by
        reason and blocker [{reason, with?, at: [[x, y] or [x, y, bx, by] (bx, by: where the
        blocker stands, when not at x, y)]}]: reason collides_with_entity (a building or the
        character: with its name), collides_with_world (a tree, rock or cliff: with its name;
        or water: with "water"), needs_ore (a drill with no ore in its mining area),
        needs_shore (an offshore pump not at the water's edge facing the water), cannot_place
        (another reason), uncharted (its ground touches land your map doesn't show: not
        checked). counts {ok, refused, uncharted}."""
        args = {"name": name, "positions": positions, "direction": direction}
        return dumps(await server.dispatch("can_place", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def surfaces(
        platforms: Annotated[bool | None, Field(
            description="true: a row per platform too (default: one count by state).")] = None,
        start: Annotated[int | None, Field(
            description="List from this row on: 20 per page (next_start pages on).")] = None,
    ) -> str:
        """Every surface your force has buildings on, as a map of your holdings; no game time
        passes. surfaces: [{surface (name), index, character (true on the one you are on),
        buildings (count), power {networks, poles, worst_satisfaction}, labs {count, working},
        alerts (the game's outstanding alerts there), platform? {index, name, location, state}}];
        platforms {count, states} (the platforms, but yours, unless platforms: true).
        Pass a name or platform index as `surface` to a read to look at that surface in remote
        view; alerts of any surface carry its name as `surface`."""
        args = {"platforms": platforms, "start": start}
        return dumps(await server.dispatch("surfaces", {k: v for k, v in args.items()
                                                        if v is not None}))

    async def network(
        x: Annotated[float | None, Field(description="With y: only the networks reaching this "
                                                      "point, and what waits around it.")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        radius: Annotated[float | None, Field(
            description="Tiles around x, y (default 64, at most 128).")] = None,
        surface: Surface = None,
        logistics: Annotated[bool | None, Field(
            description="true: the base as robots keep it (coverage gaps, requests, stocks, "
                        "queue, storage, rebuild).")] = None,
        targets: Annotated[dict | None, Field(
            description="{item: minimum in logistic storage}: set the surface's target stock "
                        "(your list; {} clears); returns the logistics read.")] = None,
        ready: Annotated[bool | None, Field(
            description="true: is this surface robot-ready (safe to leave), with the reasons "
                        "it is not.")] = None,
    ) -> str:
        """Your logistic networks, their robots and what waits for them; no game time passes.
        networks: [{id, personal? (the armour's), roboports, positions, coverage {x1, y1, x2, y2},
        construction and logistic {available, total} robots, charging, waiting_to_charge,
        stationed, storage {items, kinds, top [{name, count}]}}]. pending: {ghosts, by_name,
        deconstruct (marked entities), deconstruct_by_name}. blocked: what the ghosts and marked
        entities examined (at most 400) wait for: no_coverage {count, sample} (no roboport's
        construction area reaches them), no_robots {count, sample} (a network covers them but has
        no construction robots), missing_items {item: {ghosts, have, need}} (the network holds
        fewer than the ghosts need), not_examined. personal: your armour's roboport network
        (robots_out, ghosts_in_range, ...) when you wear one.
        logistics: {roboports, construction, logistic, jobs (ghosts in coverage), targets
        [{item, have, want, short?}], coverage {buildings, uncovered, gaps [{place, x1, y1, x2,
        y2, buildings, names}]}, unfilled [{unit_number, name, position, item, have, want, minutes}]
        (requester and buffer chests), congestion {waiting_to_charge, congested, worst},
        storage [{network, slots, free, used_pct}], rebuild {pending, rebuilt, lost, blocked?,
        ghosts_on_death}, swept_s, sweep_age_s}. A target
        short 2 minutes, a request unfilled 5, too few robots, storage over 90% or buildings
        outside coverage for 5 minutes raise logistics_short, robots_short, storage_full,
        coverage_gap. ready: {ready, reasons, checks {coverage, robots, stocks, storage,
        rebuild, defence}, summary}."""
        args = {"surface": surface, "x": x, "y": y, "radius": radius, "logistics": logistics,
                "targets": targets, "ready": ready}
        return dumps(await server.dispatch("network", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def belt_line(
        unit_number: Annotated[int | None, Field(
            description="A belt, underground belt or splitter of the line.")] = None,
        x: Annotated[float | None, Field(description="Or a tile on the line (with y).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        max_belts: Annotated[int | None, Field(
            description=f"Belts walked at most, 1 to {MAX_BELT_LINE} (default "
                        f"{MAX_BELT_LINE}).")] = None,
        surface: Surface = None,
    ) -> str:
        """The belt line through one belt, followed both ways through undergrounds and
        splitters; no game time passes. Within 64 tiles, or farther (give x, y) in a charted
        chunk a working radar of yours covers. Per lane: items, fill, capacity_per_s and, from
        the second read on, measured flow and state. Facts only.
        line: {start, end, belts, tiers, length}; lanes {left, right} (left and right of the
        way the belt runs): items now on each lane {item: count}, belts carrying them, fill (0
        to 1), capacity_per_s (the belt tier's lane: yellow 7.5, red 15, blue 22.5, turbo 30),
        flow_per_s / flow_items / occupancy measured at flow.at (the belt you named, else the
        nearest plain belt; the first read starts measuring: flow.measuring, ready_in_s; read
        again after it for the last <= 10 s), state: saturated (full, moving at capacity),
        backed_up (full, held back), starved (thin while an inserter taking from it waits),
        empty, flowing. demand_per_s: what the machines fed from the line use at full speed;
        consumers_waiting. head / tail: items on the first and last few belts; entries:
        inserters dropping onto the line, grouped by source machine, recipe, item and lane
        {kind: inserters, count, machine, recipe, item, lane, at: [[unit_number, x, y], ...]
        (6 listed; detail: true gives one row per inserter)}, side-loads (which belt joins,
        which lane it fills), splitters with filter / priorities; exits: inserters picking
        from it, grouped the same way by the machine they feed and its recipe, splitters, the line's end (a machine, a chest, a
        belt beyond, a loader, or open ground). truncated: the walk hit max_belts.
        junction_risks: where a side-load or an inserter joins a lane, what happens once that
        lane has a gap: unwanted (items no consumer downstream takes: they stay and block the
        lane), mixes_with (the lane already carries another item upstream), why.
        Mechanics: a side-load fills only the lane nearest the joining belt, and only where
        that lane has gaps; a belt joining head-on (end to end) or around a curve keeps its
        lanes; an inserter drops onto the far lane and picks from both; a splitter keeps
        lanes and shares each between its outputs evenly."""
        args = {"surface": surface, "unit_number": unit_number, "x": x, "y": y,
                "max_belts": max_belts}
        return dumps(await server.dispatch("belt_line", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def do(
        steps: Annotated[list[dict[str, Any]], Field(
            description="1..20 steps, e.g. [{\"tool\": \"walk_to\", \"args\": {\"x\": 1, "
                        "\"y\": 2}}]. Tools: " + ", ".join(DO_TOOLS) + "; optional why per step; "
                        "{\"unit_number_of\": k} reuses step k's unit_number.")],
        why: Why,
        stop_on: Annotated[str | None, Field(
            description="failure (default): stop at the first step that does not finish; "
                        "never: run them all (a yield or take back still stops).")] = None,
    ) -> str:
        """Plan 2 to 10 steps, run them in one call, then check once. Each step goes through the
        same checks and handler as its single tool (reach, items, honesty), takes the game time it
        would take alone, and is recorded as its own call. Not allowed in a batch: do, the
        combat and space tools, notes / goal / wiki / plan tools.
        Result: {status, done, of, stopped_at?, failed? {step, tool, status, reason, detail},
        steps [{tool, status, reason?, unit_number(s)?, counts}]}; steps are numbered from 1,
        done counts the steps that finished. A read step keeps its result when small. A step
        that yields (a long walk or build) stops the batch with status yielded: continue_command
        goes on with that step and then the rest. Take back or a death ends the batch."""
        args = {"steps": steps, "why": why, "stop_on": stop_on}
        return dumps(await server.dispatch("do", {k: v for k, v in args.items()
                                                  if v is not None}))

    async def finished(
        recipe: Annotated[str, Field(description="A recipe name, e.g. "
                                                 "automation-science-pack.")],
    ) -> str:
        """How much your machines on one recipe have made; no game time passes. machines (at
        most 20; machines_total counts all) {unit_number, name, products_finished (crafts since
        it was built), status} and sum over all of them, with the tick. Call it twice with a
        wait between to measure a rate (hand crafting is not counted here; production counts
        everything)."""
        return dumps(await server.dispatch("finished", {"recipe": recipe}))

    async def delegate(
        task: Annotated[str, Field(description="What to do, in at most 1500 characters: "
                                   "coordinates, unit_numbers and plan names it needs.")],
        done_when: Annotated[str, Field(description="A condition the executor can check.")],
        max_calls: Annotated[int | None, Field(
            description="Tool calls the executor may make: about 3 per step you expect, or "
                        "leave it out (default 40, at least 25, at most 200; a `do` batch is one "
                        "call).")] = None,
        notes: Annotated[str | None, Field(
            description="Facts the executor needs that are not in the task.")] = None,
    ) -> str:
        """Hand a routine task (walking, placing, fetching, filling, retrying) to the executor
        model, a cheaper one, and wait for its report. It uses the same tools and rules, with
        actions, settings and reads only: no notes, goal, decide, research, lessons, scripts,
        space or combat strategy. You keep design and decisions. Your character belongs to it
        until it replies; your own actions are refused meanwhile. Result: {status: done |
        blocked | budget, calls, game_minutes, report, built [unit_numbers], failures,
        game_events}. After about two minutes you get status yielded with progress:
        continue_command keeps waiting, cancel stops the executor."""
        args = {"task": task, "done_when": done_when, "max_calls": max_calls, "notes": notes}
        return dumps(await server.dispatch("delegate", {k: v for k, v in args.items()
                                                        if v is not None}))

    async def specialist(
        area: Annotated[str, Field(description="power, research, defence, logistics or supply "
                                   "(the areas this run has on).")],
        task: Annotated[str, Field(description="What to achieve in that area, in at most 1500 "
                                   "characters, with the positions and numbers it needs.")],
        done_when: Annotated[str | None, Field(
            description="A condition it can check (default: the area's own).")] = None,
        max_calls: Annotated[int | None, Field(
            description="Leave it out: the run's specialist budget (200 by default) is "
                        "also its least.")] = None,
        module: Annotated[str | None, Field(
            description="supply: its module (see `modules`); default: the one holding the "
                        "task's positions.")] = None,
    ) -> str:
        """Hand a problem or goal in one area to that area's specialist and wait for its
        report. It owns the area (power: generation and fuel; research: the queue and lab
        supply; defence: turrets, ammo, repairs; supply: ingredients of existing lines;
        logistics: robots, coverage, stocks, rebuilds, from remote view), may
        design within it, keeps its own area notes, and starts with only that context. Alerts of
        an area wake its specialist by themselves after your next call; its report then comes
        as `specialist` in that result. Your character is its until it replies. Result:
        {area, status: done | blocked | budget, calls, report, built, failures}; yielded:
        continue_command waits, cancel stops it."""
        args = {"area": area, "task": task, "done_when": done_when, "max_calls": max_calls,
                "module": module}
        return dumps(await server.dispatch("specialist", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def look(
        question: Annotated[str, Field(description="A factual question about the factory, with "
                                       "the places, items and unit_numbers it is about.")],
        max_calls: Annotated[int | None, Field(
            description="Reads it may make (default 12, at most 30).")] = None,
    ) -> str:
        """Ask a cheaper model a factual question about the factory and get its short answer:
        why a line is starved, what a belt carries, where an item is short. It only reads (no
        actions, no walking). Result: {status: answered | unknown | budget, calls, answer};
        yielded: continue_command waits, cancel stops it."""
        args = {"question": question, "max_calls": max_calls}
        return dumps(await server.dispatch("look", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def modules(
        name: Annotated[str | None, Field(
            description="The module, e.g. \"iron-smelting\" (a-z, 0-9, - and _). Leave out to "
                        "list them.")] = None,
        box: Annotated[list[float] | None, Field(
            description="[x1, y1, x2, y2]: its left, top, right and bottom edges, at most 256 "
                        "tiles per side; with name: add it or replace it.")] = None,
        makes: Annotated[list[str] | None, Field(description="Items it makes.")] = None,
        takes: Annotated[list[str] | None, Field(description="Items it takes in.")] = None,
        delete: Annotated[bool | None, Field(description="true: remove the module named.")]
        = None,
        surface: Annotated[str | None, Field(description="Its surface (default: yours).")]
        = None,
    ) -> str:
        """Name the parts of your base (a smelting block, a science line) with a box. Supply
        alerts and supply `specialist` tasks inside a module go to a session for that module
        alone, with its own notes; elsewhere to the whole-map one. A position in two boxes goes
        to the smaller. No arguments: the list."""
        args = {"name": name, "box": box, "makes": makes, "takes": takes, "delete": delete,
                "surface": surface}
        return dumps(await server.dispatch("modules", {k: v for k, v in args.items()
                                                       if v is not None}))

    async def focus(
        x: Annotated[float | None, Field(description="The site's centre, map tiles.")] = None,
        y: Annotated[float | None, Field(description="The site's centre, map tiles.")] = None,
        radius: Annotated[int | None, Field(
            description=f"Tiles around the centre (default {focus_mod.DEFAULT_RADIUS}, at most "
                        f"{focus_mod.MAX_RADIUS}).")] = None,
        purpose: Annotated[str | None, Field(description="What you do there, one short "
                                             "sentence.")] = None,
        done_when: Annotated[str | None, Field(description="A condition you can check.")]
        = None,
        surface: Annotated[str | None, Field(description="Its surface (default: yours).")]
        = None,
        clear: Annotated[bool | None, Field(description="true: the focus is done or dropped; "
                                            "you get a sweep.")] = None,
        sweep: Annotated[bool | None, Field(description="true: a sweep of the whole base "
                                            "now.")] = None,
    ) -> str:
        """Show, set (x, y, purpose, done_when) or clear your focus site; sweep: true reviews the
        whole base. While a focus is set, map and area_status with no area default to it (the
        overview keeps detail inside it and one line per troubled site outside), scan with no x,
        y reads its centre while you stand outside it, the executor's and specialists' briefs
        carry it and their results count off_focus_calls, and alerts outside it that are not
        urgent (attacks, power, research stopped, ore nearly out) wait for the next sweep. A
        sweep (on clear, every 20 game minutes, or asked) lists what changed: sites, science,
        ore, held alerts, defence, power, and `recurring` problems. No game time."""
        args = {"x": x, "y": y, "radius": radius, "purpose": purpose, "done_when": done_when,
                "surface": surface, "clear": clear, "sweep": sweep}
        return dumps(await server.dispatch("focus", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def area_notes(
        text: Annotated[str | None, Field(description="All of your area's notes (replaces "
                                          "them), at most 3000 bytes.")] = None,
        notes: Annotated[str | None, Field(description="Same as text.")] = None,
    ) -> str:
        """Replace your area's notes: what the next session of your area needs (where its
        buildings are, what is fuelled or supplied how, open problems). Only your area's."""
        return dumps(await server.dispatch("area_notes", {"text": text, "notes": notes}))

    async def continue_command(why: Why) -> str:
        """Resume your last command after it yielded (about 2 minutes a call), or wait up to 5
        minutes for a delegated session's report (less on an alert: woken)."""
        return dumps(await server.dispatch("continue_command", {"why": why}))

    async def cancel(why: Why) -> str:
        """Cancel your last command if it is yielded or running: your character stops where it
        is. Result: interrupted / cancelled (what was done stays done)."""
        return dumps(await server.dispatch("cancel", {"why": why}))

    async def notes_read(from_char: Annotated[int | None, Field(
            description="Start at this character (default 0); a notebook over 8000 characters "
                        "comes in parts (more says where to go on).")] = None) -> str:
        """Read your notebook (it carries over within this game, including runs continued from
        its saves). Read it first after a context compaction or a restart."""
        return dumps(await server.dispatch("notes_read", {} if from_char is None
                                           else {"from_char": from_char}))

    async def notes_write(text: Annotated[str, Field(
            description="The whole notebook (replaces it), at most 16384 bytes.")],
            replace: Annotated[bool, Field(
                description="true to allow a write that shrinks the notebook to under 40% of "
                            "its size; default false.")] = False) -> str:
        """Replace your notebook with the factory's state: plan, positions of resources and
        buildings (unit_numbers), modules and their plan names, open problems, what is next.
        Never verdicts ("the map has no more iron"): a conclusion goes stale, and the next session
        reads it as settled. Long runs lose old context: keep what matters here. Over 16 KB:
        notes_too_long, nothing written (condense it). A write that would shrink the notebook to
        under 40% of its size is refused (notes_shrink, says how much would be lost) unless
        replace is true."""
        return dumps(await server.dispatch("notes_write", {"text": text, "replace": replace}))

    async def decide(
        options: Annotated[list[dict], Field(
            description="1 to 8 options you weighed: {name, numbers?, why}; numbers are the "
                        "figures you used (e.g. {\"ore_per_s\": 57, \"need\": 120}).")],
        chosen: Annotated[str, Field(description="The name of the option you chose.")],
        why: Annotated[str, Field(description="Why, in one or two sentences.")]) -> str:
        """Record a decision: call it before you give up and before you change your main plan.
        No game effect and no game time. It is kept for the player and quoted back to you if you
        give up."""
        return dumps(await server.dispatch(
            "decide", {"options": options, "chosen": chosen, "why": why}))

    async def lesson(
        text: Annotated[str, Field(description="One sentence, at most 160 characters.")],
        evidence: Annotated[dict, Field(
            description="{tool, tick?, result_quote}: what showed it.")],
        replaces: Annotated[list[str] | None, Field(
            description="Ids of lessons it joins.")] = None) -> str:
        """Record a lesson, read back in this and later games: a fact about how the game or
        the tools behave, found in play. Never about this map, its resources or an objective
        (those go in the notebook). No game time; a duplicate is refused."""
        args = {"text": text, "evidence": evidence}
        if replaces:
            args["replaces"] = replaces
        return dumps(await server.dispatch("lesson", args))

    async def wiki_search(query: Annotated[str, Field(
            description="Plain words, e.g. \"pollution\" or \"spitter\" (one or two words "
                        "match best).")]) -> str:
        """Search the official Factorio wiki (wiki.factorio.com, the only site you can read):
        up to 8 page titles with a short snippet. Counts against a per-run cap shared with
        `wiki` (cached results count too); once it is used up both refuse. No game time. The
        wiki may describe a different game version than the one running (2.1.25): prefer `data`
        for exact numbers."""
        return dumps(await server.dispatch("wiki_search", {"query": query}))

    async def wiki(
        page: Annotated[str, Field(
            description="A page name, e.g. \"Pollution\" (a name, not a URL).")],
        section: Annotated[str | None, Field(
            description="A section heading or its number from the page's section list "
                        "(omit for the section list and the opening text).")] = None,
        from_char: Annotated[int | None, Field(
            description="Continue a long section or opening text from this character (the "
                        "`more` hint says where).")] = None) -> str:
        """Read a page of the official Factorio wiki (wiki.factorio.com only) as plain text:
        without `section` the page's section list and opening text (about 3000 characters); with
        `section` that section (about 4000 characters, `more` says how to read on). Tables come
        as rows `a | b | c`. Counts against the per-run cap shared with `wiki_search` (cached
        pages count too). No game time. The wiki may describe a different game version than the
        one running (2.1.25): prefer `data` for exact numbers."""
        args = {"page": page, "section": section, "from_char": from_char}
        return dumps(await server.dispatch("wiki", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def goal(text: Annotated[str, Field(
            description=f"One sentence, at most {GOAL_MAX} characters.")]) -> str:
        """Set your current short-term goal, shown to the player on their Autopilot panel
        until you change it (it carries over within this game; notes_read returns it). Set it
        again whenever your short-term goal changes. No game time passes."""
        return dumps(await server.dispatch("goal", {"text": text}))

    async def calc_rates(
        targets: Annotated[dict[str, float], Field(
            description="What to make: {item name: items per second}, 1 to 10 items.")],
        machines: Annotated[dict[str, str] | None, Field(
            description="Which building crafts what: {recipe category or recipe name: entity "
                        "name}, e.g. {\"crafting\": \"assembling-machine-2\"}. A recipe name "
                        "wins over its category. Default per category: its slowest "
                        "building.")] = None,
        recipes: Annotated[dict[str, str] | None, Field(
            description="{item: recipe} for items made by a recipe not named after them "
                        "(the result lists those under choose_recipe).")] = None,
        smelter: Annotated[str | None, Field(
            description="The smelting building (default stone-furnace).")] = None,
        drill: Annotated[str | None, Field(
            description="The mining drill (default electric-mining-drill).")] = None,
        belt: Annotated[str | None, Field(
            description="The belt for belt counts (default transport-belt).")] = None,
        inserter: Annotated[str | None, Field(
            description="The inserter for inserter counts: burner-inserter, inserter (default), "
                        "long-handed-inserter or fast-inserter.")] = None,
        fuel: Annotated[str | None, Field(
            description="What furnaces, burner drills and boilers burn (default coal).")] = None,
    ) -> str:
        """Ratio calculator: machines, inserters, belts, drills, power and fuel to make items at a rate (per recipe, per item, raw_per_s, locked recipes); counts only."""
        args = {"targets": targets, "machines": machines, "recipes": recipes,
                "smelter": smelter, "drill": drill, "belt": belt, "inserter": inserter,
                "fuel": fuel}
        return dumps(await server.dispatch("calc_rates", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def calc_research(
        technologies: Annotated[list[str], Field(
            description="The technologies you want, e.g. [\"automation-2\"].")],
        assume_researched: Annotated[list[str] | None, Field(
            description="Technologies to count as done besides what your force has "
                        "researched.")] = None,
        labs: Annotated[int | None, Field(
            description="With this many labs: how many game seconds the research takes.")
        ] = None,
    ) -> str:
        """Research cost toward technologies: order, packs, lab_seconds, triggers, and game_seconds with labs."""
        args = {"technologies": technologies, "assume_researched": assume_researched,
                "labs": labs}
        return dumps(await server.dispatch("calc_research", {k: v for k, v in args.items()
                                                             if v is not None}))

    async def where(
        name: Annotated[str, Field(description="Entity name, e.g. \"inserter\".")],
        x: Coord, y: Coord,
        direction: Annotated[str | None, Field(
            description="north (default), east, south or west.")] = None,
    ) -> str:
        """Where an entity you might place would stand and what it would touch; no game time
        passes, nothing is placed. position (snapped as the game snaps it), size as turned,
        tiles ({x1, y1, x2, y2}: tile corners, x2 / y2 exclusive). Inserters: pickup_position /
        drop_position and pickup_tile / drop_tile (an inserter faces the side it picks up
        from). Mining drills: drop_position, drop_tile, mining_area. Poles: supply_area,
        wire_reach. Belts: next_tiles. Undergrounds: max_underground_distance. Anything with
        pipes: fluid_connections (position, outward direction, target tile, type, flow)."""
        args = {"name": name, "x": x, "y": y, "direction": direction}
        return dumps(await server.dispatch("where", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def plan_transform(
        plan: Plan = None, plan_name: PlanName = None, dx: Shift = None, dy: Shift = None,
        rotate: Annotated[int | None, Field(
            description="Clockwise degrees: 0 (default), 90, 180 or 270.")] = None,
        mirror: Annotated[bool | None, Field(
            description="Flip east and west before turning (default false).")] = None,
        save_as: SaveAs = None,
    ) -> str:
        """Your plan moved, turned or mirrored; no game time passes, nothing is built. Turning
        and mirroring happen in place (the plan's north-west corner stays), then the move by dx,
        dy. Positions are snapped first as the game would; directions of belts, inserters,
        drills and pipes' connections turn with the plan. Returns plan (build_plan's format)
        and footprint. Buildings can't be flipped in the game: mirror_warnings lists those whose
        drop, pickup or fluid connections would not land on the mirror image."""
        args = {"plan": plan, "plan_name": plan_name, "dx": dx, "dy": dy, "rotate": rotate,
                "mirror": mirror, "save_as": save_as}
        return dumps(await server.dispatch("plan_transform", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def plan_tile(
        copies: Annotated[int, Field(description="How many copies, 1 to 50, the first where "
                                                 "the plan is.")],
        dx: Annotated[int, Field(description="Whole tiles between one copy and the next, "
                                             "east positive.")],
        dy: Annotated[int, Field(description="Whole tiles between one copy and the next, "
                                             "south positive.")],
        plan: Plan = None, plan_name: PlanName = None, save_as: SaveAs = None,
    ) -> str:
        """Copies of a plan side by side (dx, dy apart) and the seam check between two copies (overlaps, belts, gaps, poles, pipes); nothing is built."""
        args = {"plan": plan, "plan_name": plan_name, "copies": copies, "dx": dx, "dy": dy,
                "save_as": save_as}
        return dumps(await server.dispatch("plan_tile", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def plan_footprint(plan: Plan = None, plan_name: PlanName = None) -> str:
        """The ground a plan covers: bbox, width, height, area, covered, entity counts by name."""
        args = {"plan": plan, "plan_name": plan_name}
        return dumps(await server.dispatch("plan_footprint", {k: v for k, v in args.items()
                                                              if v is not None}))

    async def plan_check(
        plan: Plan = None,
        plan_name: PlanName = None,
        tiled: Annotated[dict[str, int] | None, Field(
            description="{dx, dy}: also check two copies, the second moved dx, dy whole tiles, "
                        "and the seam between them.")] = None,
        inputs: Inputs = None,
        context: Annotated[str | None, Field(
            description="\"world\": also read what your buildings around the plan carry "
                        "and how their networks are powered (see below). Default: not "
                        "read.")] = None,
    ) -> str:
        """Check your plan before building it; no game time passes, nothing is built. Reads
        the ground around the plan that your map shows (water, ore, trees, rocks, cliffs, what
        is already built); ground in chunks you have not charted is unknown, not free. ok (no
        errors), errors and warnings (each: code, ref as build_plan names the entry, name, at,
        msg; lists capped, counts per code whole), stats (size, belts' edge inputs / outputs,
        pipes, power, burners, the world read). Checks: collisions (within the plan and with
        the world), water, cliffs, trees, offshore pumps on the shore, drills over ore and
        where they drop, inserters' pickup and drop targets, belts (head-on, blocked,
        side-loads, dead ends, loops, underground pairs), pipes (connections, fluids mixed,
        pipe-to-ground pairs; the player's rule: a straight surface run of more than 2 pipes
        where a pipe-to-ground pair fits is an error), power (supply areas, poles' wire reach,
        a source), burners fed fuel by an inserter from a belt that carries fuel (the
        player's rule; what a belt carries is traced from drills, machines and your inputs:
        a belt fed from outside the plan or a chest without inputs is unknown, a warning).
        With tiled: the same for two copies, plus the seam (trunk belts lining up, poles
        within reach). Your buildings already standing within 10 tiles of the plan always
        count: their poles' supply areas and wires, their belts and chests as inserters'
        targets. With context "world" the check also reads, within 30 tiles, your poles (for
        wires), what is on your belts now and whether your poles' networks have power now
        (production or stored energy): an
        inserter of the plan taking from your belt sees its items, your belt running into
        the plan's belt carries its items in, and your poles count as a power source only
        when their network has power (world_network_unpowered warns otherwise). Then
        no_power names the nearest pole and burner_not_fed the nearest belt of yours carrying
        a fuel it burns. module_items: at most the machine's module slots (module_slots),
        each module one the machine and its recipe take (module_not_allowed: productivity only
        where the recipe allows it). junction_risk warnings: where a side-load, an inserter's or drill's
        drop or a splitter input joins a lane, the items it can bring that nothing downstream
        takes (unwanted) or that mix into a lane carrying another item (mixes_with): a
        side-load fills only the near lane, and only whenever that lane has a gap, so a
        perpendicular belt contaminates the line as soon as it gaps. It reports problems; the
        design is yours."""
        args = {"plan": plan, "plan_name": plan_name, "tiled": tiled, "inputs": inputs,
                "context": context}
        return dumps(await server.dispatch("plan_check", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def plan_rates(
        plan: Plan = None,
        plan_name: PlanName = None,
        inputs: Inputs = None,
        tiled: Annotated[dict[str, int] | None, Field(
            description="{copies, dx, dy}: that many copies, each moved dx, dy whole tiles "
                        "from the one before; inputs belong to the first copy, and a belt input "
                        "the previous copy's belt runs into is fed by that belt (a shared "
                        "trunk).")] = None,
    ) -> str:
        """Steady-state output per second of a plan fed your inputs (outputs, machines, belts, bottlenecks, warnings; tiled: per copy); an estimate, nothing is built.
        belts: per run and lane the items/s it carries (items), load and capacity_per_s (the
        tier's lane: yellow 7.5, red 15, blue 22.5), and over_capacity {at, offered_per_s,
        offered} where its feeders offer more than the lane carries (warning
        lane_over_capacity: the rest waits upstream). Mechanics: a side-load fills only the
        near lane, after what is already on it; inserters drop on the far lane."""
        args = {"plan": plan, "plan_name": plan_name, "inputs": inputs, "tiled": tiled}
        return dumps(await server.dispatch("plan_rates", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def route(
        kind: Annotated[str, Field(description="belt or pipe.")],
        start: Annotated[dict[str, Any], Field(
            description="{x, y, direction?}: first tile and travel direction. For a belt, may "
                        "name an existing belt (continues from tile ahead). A directed pipe "
                        "start feeds from behind; undirected is plain pipe.")],
        goal: Annotated[dict[str, Any], Field(
            description="{x, y, direction?}: the route's last tile and the way items or fluid "
                        "leave it; or, for a belt, {join: a belt's unit_number or {x, y}, lane: "
                        "left | right}: end beside that belt, side-loading the lane.")],
        avoid: Annotated[dict[str, Any] | str | None, Field(
            description="A plan of yours not built yet (build_plan's format, or a stored plan's "
                        "name): the route keeps off its tiles, and off ore its drills will mine "
                        "(see ore).")] = None,
        tier: Annotated[str | None, Field(
            description="Belts: transport-belt (default) or a faster belt; its own underground "
                        "belt is used. Pipes: pipe.")] = None,
        ore: Annotated[str | None, Field(
            description="avoid (default): keep off ore under the mining area of drills in "
                        "avoid; allow: a belt may run there.")] = None,
        save_as: SaveAs = None,
    ) -> str:
        """A belt or pipe route between two points you choose; no game time passes, nothing is
        built. Reads the ground your map shows around the two points: never through water,
        cliffs, buildings, uncharted ground (unknown) or into a tile another belt runs into.
        Belts go round things, or underground (an underground belt pair: input and output
        facing the way items travel, at most 4 tiles between) to cross what they can't go
        round or where going round is much longer. Pipes go underground wherever a
        pipe-to-ground pair fits (the player's rule; at most 9 tiles between), plain pipe only
        at corners and short gaps, never beside another fluid's connection. Returns plan
        (build_plan's format: underground belts with their type; straight runs as lines),
        items, length, pieces, pairs, turns, obstacles (trees or rocks on the way: mine them
        first) and check (plan_check's verdict on the route). No route: error no_route with
        blocked (what stops it, nearest the goal first). The points are yours; it returns only
        the route between them. A belt goal {join, lane} ends on the joined belt's side of
        that lane, facing it (joins: {at, lane, direction, from}); the joined belt must be a
        plain belt fed from behind (one fed only from the side is a curve, keeping lanes).
        Mechanics: a side-load fills only the near lane and only where it has gaps; a belt
        joining end to end keeps its lanes."""
        args = {"kind": kind, "start": start, "goal": goal, "avoid": avoid, "tier": tier,
                "ore": ore, "save_as": save_as}
        return dumps(await server.dispatch("route", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def rail_line(
        start: Annotated[dict[str, Any], Field(
            description="{x, y, direction}: where the track starts and the way it heads "
                        "(one of the 16 names: north, northnortheast, northeast, ... east). "
                        "x, y snap to the nearest rail end for that heading; the result says "
                        "where.")],
        goal: Annotated[dict[str, Any], Field(
            description="{x, y, direction?}: where the track ends and the way it heads on "
                        "from there (default: start's direction).")],
    ) -> str:
        """A rail between two points you choose, as a plan for build_plan: straight-rail, curved-rail-a / -b and half-diagonal-rail pieces in the game's own geometry, so every piece connects to the next. No game time passes, nothing is built. Reads the ground your map shows: never through water, cliffs, buildings or uncharted ground; trees and rocks cost extra and are listed (mine them first). Returns plan {entities}, items {rail: n}, length, pieces, curves, start and end ({x, y, direction}: lay the next part from end), obstacles, note (more pieces than one build_plan call takes). No route: error no_route with blocked. Two parallel tracks are two calls. The points are yours; it returns only the rail between them."""
        args = {"start": start, "goal": goal}
        return dumps(await server.dispatch("rail_line", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def plan_save(
        name: Annotated[str, Field(description="1 to 64 lowercase letters, digits, - and _; "
                                               "replaces a plan of that name.")],
        plan: Annotated[dict[str, Any], Field(description="The plan, as build_plan takes it "
                                                          "(at most 300 entries).")],
        inputs: Inputs = None,
    ) -> str:
        """Store one of your plans under a name for this game: later calls of plan_check,
        plan_rates, plan_tile, plan_transform, plan_footprint, plan_bill and build_plan take
        plan_name instead of the whole plan. Only what you store is there: it starts empty in a
        new game and stays with this game's saves. It is checked first (as plan_check, against
        the ground your map shows) and stored with the verdict whatever it is. Returns saved,
        replaced, summary {entries, entities, bbox, width, height, names} and check."""
        args = {"name": name, "plan": plan, "inputs": inputs}
        return dumps(await server.dispatch("plan_save", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def plan_show(
        name: Annotated[str, Field(description="A stored plan's name.")],
        summary_only: Annotated[bool | None, Field(
            description="Only the summary and the stored check (default false).")] = None,
        start: Annotated[int | None, Field(
            description="Show entities from this one (1-based, default 1); a big plan comes "
                        "in parts (more says where to go on).")] = None,
    ) -> str:
        """One of your stored plans: summary, check, source (when one of your scripts made it:
        script, params, code_sha256, plan_sha256), and the plan itself (lines, then entities
        from start as far as fits in one reply)."""
        args = {"name": name, "summary_only": summary_only, "start": start}
        return dumps(await server.dispatch("plan_show", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def plan_list(
        start: ListStart = None, prefix: ListPrefix = None, near: ListNear = None,
        surface: ListSurface = None,
    ) -> str:
        """Your stored plans: count, families and recent; with a filter or start, rows
        (50 a page) of name, size, at (top-left), script, ok false."""
        args = {"start": start, "prefix": prefix, "near": near, "surface": surface}
        return dumps(await server.dispatch("plan_list", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def rebuild_list(
        x1: Annotated[float | None, Field(description="An area: its left edge (with y1, x2, y2). "
                                          "Default: everywhere.")] = None,
        y1: Annotated[float | None, Field(description="The area's top edge.")] = None,
        x2: Annotated[float | None, Field(description="Its right edge.")] = None,
        y2: Annotated[float | None, Field(description="Its bottom edge.")] = None,
    ) -> str:
        """Your buildings destroyed in this run and not rebuilt, by place. The spot is free, or
        something else stands there. Grouped by place: at, count, buildings {name: count},
        recipes, blocked (spots something else stands on), last_tick. Reads only; no game time
        passes. rebuild_plan makes the plan."""
        args = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
        return dumps(await server.dispatch("rebuild_list", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def rebuild_plan(
        name: Annotated[str | None, Field(description="The stored plan's name (default "
                                          "\"rebuild\"; replaces one of that name).")] = None,
        x1: Annotated[float | None, Field(description="An area: its left edge (with y1, x2, y2). "
                                          "Default: everywhere.")] = None,
        y1: Annotated[float | None, Field(description="The area's top edge.")] = None,
        x2: Annotated[float | None, Field(description="Its right edge.")] = None,
        y2: Annotated[float | None, Field(description="Its bottom edge.")] = None,
    ) -> str:
        """Store a plan of the destroyed buildings whose spot is free. For plan_show, plan_bill,
        build_plan with plan_name; as they stood: name, position, direction, recipe, an
        underground belt's end. Nothing is built: build_plan places it from your inventory under
        the usual rules. Spots something else stands on are counted (blocked), not planned."""
        args = {"name": name, "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        return dumps(await server.dispatch("rebuild_plan", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def plan_delete(name: Annotated[str, Field(description="A stored plan's name.")]
                          ) -> str:
        """Delete one of your stored plans (the buildings stay)."""
        return dumps(await server.dispatch("plan_delete", {"name": name}))

    async def plan_bill(
        plan_name: PlanName = None,
        plan: Plan = None,
        have: Annotated[bool | None, Field(
            description="Compare with your inventory (default true).")] = None,
    ) -> str:
        """What a plan takes to build; no game time passes. items (the whole plan), left (what
        doesn't stand in the world as planned yet), slots_for_left; with have: have, short,
        slots_needed (inventory slots the short items fill), to_make (hand-crafting the short
        items from what you hold: crafts per recipe, craft_seconds at crafting speed 1, raw
        (plates and other smelted or mined items still needed), ore (behind those plates),
        machine_only (no hand recipe)). Module items count too (left: what a built machine
        still lacks)."""
        args = {"plan_name": plan_name, "plan": plan, "have": have}
        return dumps(await server.dispatch("plan_bill", {k: v for k, v in args.items()
                                                         if v is not None}))

    return [observe_self, surfaces, scan, research, entity, data, production, spm, stock, trace, area_status, power,
            supply, bottlenecks, efficiency, trains, enemies, rocket_silos, platforms, landing_pad, pollution, finished, map, can_place, network, calc_rates, calc_research, where, plan_transform,
            plan_tile, plan_footprint, plan_check, plan_rates, route, rail_line, plan_save, plan_show,
            plan_list, plan_delete, plan_bill, rebuild_list, rebuild_plan, walk_to, ride, pave, mine, mine_area, craft, craft_cancel,
            place,
            place_line, build_plan, place_ghost, deconstruct_mark, cancel_mark, cancel_ghosts,
            pickup, pickup_many, belt_clear, upgrade,
            insert, take, service, equip, unequip,
            set_filters, set_splitter, set_requests, insert_modules, remove_modules,
            wire, set_circuit, set_combinator, circuit,
            set_train_stop, set_schedule, shoot, attack_base, repair, use_item, grid_insert, grid_remove,
            set_train_stop, set_schedule, rocket_silo, platform_create, platform_schedule,
            platform_requests, landing_pad_requests, platform_build, space_travel,
            configure, set_research, wait, continue_command, cancel, do, belt_line, delegate, specialist, look, modules, focus, area_notes,
            notes_read, notes_write, goal, decide, lesson, wiki_search, wiki]


def _script_limits() -> str:
    lim = plan_script.LIMITS
    return (f"Limits per run: {lim.cpu_soft_s} s of CPU ({lim.wall_s:g} s of wall time), "
            f"{lim.memory_bytes // 2**20} MB of memory, recursion depth {lim.recursion}, "
            f"{lim.print_chars} characters of print output returned, a plan of at most "
            f"{lim.plan_entries} entries. Code at most {lim.code_bytes} bytes; params at most "
            f"{lim.params_keys} keys and {lim.params_bytes} bytes of JSON.")


SCRIPT_SAVE_DOC = (
    "Store Python code you write for this game under a name; nothing runs. A script defines "
    "layout(params) and returns a plan in build_plan's format: {\"entities\": [{name, x, y, "
    "direction?, item?, type?, recipe?}], \"lines\": [{item, from, to, direction?, "
    "underground?}]}. script_run runs it. Only what you store is there: it starts empty in a "
    "new game and stays with this game's saves. The code is parsed and checked against the "
    "sandbox's rules first; code they refuse is not stored (bad_args with the line and the "
    "reason). The sandbox: no game, file or network access; imports only math, itertools and "
    "plankit (below); no names or attributes starting with _, no format / format_map, no "
    "open, eval, exec, compile, getattr, setattr, type, object, id or hash; no async, await "
    "or yield. The same code, params and game data always give the same plan. "
    + _script_limits() + " A block is run at its defaults and with its origin params moved: "
    "its plan must move whole. Returns saved, replaced, version, code_sha256, params, gate, "
    "and block {origin, size, makes} or one_off (why), similar (scripts it may repeat)."
    "\nplankit reference: ")

SCRIPT_RUN_DOC = (
    "Run a stored script or trial code in the sandbox and get its plan. Give name (one of "
    "your scripts) or code (a trial, not stored). No game time passes, nothing is built. params are checked "
    "against the script's params_schema (defaults filled, unknown names refused); without a "
    "schema they pass as given. The returned plan is put on the 0.5 grid and checked as "
    "build_plan's format. Then, unless check is false, it is checked as plan_check checks it "
    "against the ground your map shows (with tiled: two copies and their seam); with rates "
    "true, plan_rates' estimate fed your inputs. save_as stores it for build_plan "
    "{plan_name} and the other plan tools, with its source (script, params, code_sha256, "
    "plan_sha256). Runs are deterministic: the same code, params and game data give the same "
    "plan_sha256. Returns status, script (or trial), params (defaults filled), plan_sha256, "
    "code_sha256, summary {entries, entities, bbox, width, height, names}, check (ok, counts, "
    "first_errors when not ok), rates?, saved?, printed?, cpu_ms, differs_from_last (when the "
    "same script and params gave another plan before: the plan_sha256 before and which of "
    "code_sha256, facts_sha256 and runner_version changed), and plan only with show_plan. "
    "Errors (reason): script_error (an exception in your code: error.traceback holds your "
    "code's frames only), forbidden (the sandbox's rules), timeout, memory_limit, "
    "output_too_large, bad_result (not a plan in build_plan's format, naming the first bad "
    "entry), bad_args, no_such_script, script_unavailable (no sandbox on this system). "
    + _script_limits())


def _script_declarations(server: FactorioServer) -> list[Callable]:
    """The script tools' signatures and descriptions (plan_script Task 5); calls go through
    FactorioServer.dispatch like every other tool's."""

    def call(name: str, args: dict) -> Awaitable[dict]:
        return server.dispatch(name, {k: v for k, v in args.items() if v is not None})

    async def script_save(
        name: Annotated[str, Field(description="1 to 64 lowercase letters, digits, - and _; "
                                               "replaces your script of that name.")],
        code: Annotated[str, Field(description="Python source defining layout(params), at "
                                               "most 16384 bytes (UTF-8).")],
        params_schema: Annotated[dict[str, Any] | None, Field(
            description="The parameters it takes: {param: {type: int, number, str, bool or "
                        "list, default?, min?, max? (int and number), choices? (int, number, "
                        "str), doc?}}, at most 30 parameters and 4096 bytes of JSON. A "
                        "parameter without a default is required. Without a schema, params "
                        "pass through as given.")] = None,
        doc: Annotated[str | None, Field(
            description="Your own note on the script, at most 300 characters.")] = None,
        interface: Annotated[dict[str, Any] | None, Field(
            description="A block's inputs and outputs: {in: [{item, at: [dx, dy] from the "
                        "origin, rate? per second per copy}], out: [...]}, at most 8 each.")
        ] = None,
        kind: Annotated[str | None, Field(
            description="\"one-off\" for a layout built once (no origin, no block note); "
                        "default \"block\".")] = None,
    ) -> str:
        return dumps(await call("script_save", {"name": name, "code": code,
                                                "params_schema": params_schema, "doc": doc,
                                                "interface": interface, "kind": kind}))

    async def script_edit(
        name: Annotated[str, Field(description="One of your stored scripts.")],
        edits: Annotated[list[dict[str, str]], Field(
            description="[{old, new}]: each old must occur exactly once; all or none.")],
        save_as: Annotated[str | None, Field(
            description="Save the result as a new script; default: a new version of name.")
        ] = None,
        doc: Annotated[str | None, Field(description="A new doc (default: kept).")] = None,
        params_schema: Annotated[dict[str, Any] | None, Field(
            description="A new params_schema (default: kept).")] = None,
        interface: Annotated[dict[str, Any] | None, Field(
            description="A new interface (default: kept).")] = None,
    ) -> str:
        """Replace text in a stored script and save it. Saves as script_save does (same
        checks and block note): change a few lines without sending the script whole."""
        return dumps(await call("script_edit", {
            "name": name, "edits": edits, "save_as": save_as, "doc": doc,
            "params_schema": params_schema, "interface": interface}))

    async def script_run(
        name: Annotated[str | None, Field(
            description="One of your stored scripts. Give name or code.")] = None,
        code: Annotated[str | None, Field(
            description="Instead of name: code to run once without storing it (a trial).")
        ] = None,
        params: Annotated[dict[str, Any] | None, Field(
            description="The params layout(params) receives (a JSON object).")] = None,
        save_as: SaveAs = None,
        check: Annotated[bool | None, Field(
            description="Check the plan as plan_check does (default true).")] = None,
        tiled: Annotated[dict[str, int] | None, Field(
            description="{dx, dy}: check two copies, the second moved dx, dy whole tiles, "
                        "and the seam between them.")] = None,
        rates: Annotated[bool | None, Field(
            description="Also estimate the plan's rates as plan_rates does (default "
                        "false).")] = None,
        inputs: Inputs = None,
        show_plan: Annotated[bool | None, Field(
            description="Return the plan itself too (default false; at most 300 entries).")
        ] = None,
    ) -> str:
        return dumps(await call("script_run", {
            "name": name, "code": code, "params": params, "save_as": save_as, "check": check,
            "tiled": tiled, "rates": rates, "inputs": inputs, "show_plan": show_plan}))

    async def script_show(
        name: Annotated[str, Field(description="One of your stored scripts.")],
        from_line: Annotated[int | None, Field(
            description="Show the code from this line (1-based, default 1).")] = None,
        lines: Annotated[int | None, Field(
            description="At most this many lines (default: as many as fit in one reply; more "
                        "says where to go on).")] = None,
    ) -> str:
        """One stored script in full. Its name, signature, doc, code_sha256, saved_tick, params_schema, runs
        (the last 5: params, plan_sha256, entities, check_ok, saved_as, tick), lines_total and
        the code itself from from_line, as far as fits in one reply."""
        return dumps(await call("script_show", {"name": name, "from_line": from_line,
                                                "lines": lines}))

    async def script_list(
        start: ListStart = None, prefix: ListPrefix = None, near: ListNear = None,
        surface: ListSurface = None,
    ) -> str:
        """Your block library: a summary, or rows. Summary: count, families, top (most placed),
        one_offs. With a filter or start, rows: name, v, makes, io (in / out item@dx,dy from
        the origin, rate per copy), size, origin, placed, one_off. Look here before writing a
        script; script_show has one in full."""
        return dumps(await call("script_list", {"start": start, "prefix": prefix,
                                                "near": near, "surface": surface}))

    async def script_delete(
        name: Annotated[str, Field(description="One of your stored scripts.")],
    ) -> str:
        """Delete one of your stored scripts (plans saved from it stay)."""
        return dumps(await call("script_delete", {"name": name}))

    async def place_block(
        name: Annotated[str, Field(description="One of your stored blocks.")],
        x: Annotated[float, Field(description="Where its origin goes (map tiles).")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        version: Annotated[int | None, Field(
            description="Its blueprint's version (default: the latest).")] = None,
        surface: Surface = None,
    ) -> str:
        """Place a block's blueprint as ghosts at x, y. From your Components blueprint book,
        its origin at x, y; construction robots build it. A saved block is also stored there as the blueprint
        "<name> v<version>". Reports as build_plan as_ghosts."""
        return dumps(await call("place_block", {"name": name, "x": x, "y": y, "why": why,
                                                "version": version, "surface": surface}))

    script_save.__doc__ = SCRIPT_SAVE_DOC + plan_script.reference_text()
    script_run.__doc__ = SCRIPT_RUN_DOC
    return [script_save, script_edit, script_run, script_show, script_list, script_delete,
            place_block]


def build_server(game: GameClient, run: Run, settings: Settings, *, guard=None,
                 gate: Callable[[], Awaitable[str | None]] | None = None,
                 context_notice: Callable[[], str | None] | None = None,
                 role: str = "planner",
                 delegation: delegate.Delegation | None = None,
                 area: str | None = None,
                 module: modules_mod.Module | None = None,
                 drop_watch: drops.DropWatch | None = None,
                 news_digest: news.Digest | None = None) -> FactorioServer:
    """The `factorio` MCP server. The cap is read from `settings` on every call. `role`
    "executor" is a delegated session (delegate.py). `drop_watch`: the run's production_drop
    check, shared by its sessions; `news_digest` its news digest (news.py)."""
    budget = MCP_TOOL_TIMEOUT_S - TIMEOUT_MARGIN_S
    if settings.action_cap_s + settings.unreachable_give_up_s > budget:
        raise ValueError(
            f"action_cap_s ({settings.action_cap_s:g}) + unreachable_give_up_s "
            f"({settings.unreachable_give_up_s:g}) must stay under {budget} s so a tool call "
            f"returns before Claude Code's MCP_TOOL_TIMEOUT ({MCP_TOOL_TIMEOUT_S} s)")
    return FactorioServer(game, run, settings, guard=guard, gate=gate,
                          context_notice=context_notice, role=role, delegation=delegation,
                          area=area, module=module, drop_watch=drop_watch,
                          news_digest=news_digest)
