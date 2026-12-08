"""The MCP server Claude plays through: game tools over GameClient, recorded on the run timeline.

Claude Code sees these as `mcp__factorio__<tool>`. Arguments are validated here, against the raw
JSON Claude sent, before any RCON traffic: the SDK's own (pydantic) validation would coerce "5"
to 5.0 and silently drop unknown arguments, so `FactorioServer.call_tool` takes the raw
arguments and the declared signatures only serve as the published schemas (with
`additionalProperties: false` added). Every call, rejected ones included, records exactly one
`tool_call` timeline entry. Results are compact JSON text; an error result is flagged isError.

Game events (research finished, a building of ours built by someone else or destroyed, the
player's alerts) come from the mod with every ap_status the tools send; whatever has arrived since
the last tool result is attached to the next result of any tool as `game_events`
({"events": [...], "dropped"?: n}), so Claude sees them without asking.
"""
from __future__ import annotations

import inspect
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools import Tool
from mcp_types import CallToolResult, TextContent
from pydantic import Field

from autopilot import protocol
from autopilot.config import Settings
from autopilot.game import GameClient, _lists, error_result
from autopilot.protocol import GameError
from autopilot.rcon import RconUnavailable
from autopilot.runs import Run

log = logging.getLogger(__name__)

SERVER_NAME = "factorio"
ACTION_TOOLS = ("walk_to", "mine", "craft", "place", "place_line", "build_plan", "pickup",
                "insert", "take",
                "configure", "set_research", "wait", "continue_command", "cancel")
OBSERVATION_TOOLS = ("observe_self", "scan", "research", "entity", "data", "production")
NOTE_TOOLS = ("notes_read", "notes_write")
MAX_SCAN_RADIUS = 64
MAX_SCAN_TYPES = 32
ENTITY_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PROTOTYPE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
MAX_CRAFT_COUNT = 10000
MAX_TRANSFER_COUNT = 1000000
TAKE_INVENTORIES = ("output", "fuel", "input", "chest", "any")
DIRECTIONS = ("north", "east", "south", "west")
ROTATIONS = ("cw", "ccw")
MAX_RESEARCH_QUEUE = 7
MAX_WAIT_TICKS = 36000  # the mod's cap: 10 game minutes
WAIT_CONDITIONS = ("research_done", "item_count", "entity_output", "entity_status")
ENTITY_STATUS_RE = re.compile(r"^[a-z][a-z_]*$")
DATA_KINDS = ("recipe", "item", "entity", "technology")
PRODUCTION_SECONDS = (60, 600, 3600)
MAX_PRODUCTION_NAMES = 20
MAX_PLAN_ENTITIES = 300  # the mod's cap, lines' entities included
PLAN_ENTITY_KEYS = ("name", "x", "y", "direction", "item")
PLAN_LINE_KEYS = ("item", "from", "to", "direction", "underground")
# Claude Code is launched with MCP_TOOL_TIMEOUT=600000 ms. A tool call must return well before
# that, so the cap plus the unreachable give-up time must leave this much room.
MCP_TOOL_TIMEOUT_S = 600
TIMEOUT_MARGIN_S = 60
RESULT_KEYS = ("status", "reason", "report", "events", "tick")

INSTRUCTIONS = (
    "You control one Factorio character under the same rules as a human player: walking at "
    "walking speed, mining by hand within reach, crafting at crafting speed, building, picking "
    "up and filling or emptying buildings within reach, nothing created from nothing. The game is "
    "paused while you think and runs only while an action tool is running. Observe before "
    "acting; every action needs a short `why`."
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


def _given(args: dict, key: str) -> bool:
    return args.get(key) is not None


def _target_args(args: dict, example: str) -> dict[str, Any]:
    """An entity named by unit_number, or by x, y and name (mine, pickup)."""
    by_unit = _given(args, "unit_number")
    by_pos = [k for k in ("x", "y", "name") if _given(args, k)]
    if by_unit and by_pos:
        raise ArgError("bad_args", "give either unit_number, or x, y and name, not both")
    if by_unit:
        unit = args["unit_number"]
        if not _is_int(unit) or unit <= 0:
            raise ArgError("bad_args", f"unit_number must be a positive integer, got {unit!r}")
        return {"unit_number": unit}
    if by_pos:
        x, y = _number(args, "x"), _number(args, "y")
        name = args.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ArgError("bad_args", f"name is required with x and y (the entity name, "
                           f"{example})")
        return {"x": x, "y": y, "name": name}
    raise ArgError("bad_args", "give unit_number (from scan), or x, y and name")


def _unit_number(args: dict) -> int:
    unit = args.get("unit_number")
    if unit is None:
        raise ArgError("bad_args", "unit_number is required (the building's, from scan or place)")
    if not _is_int(unit) or unit <= 0:
        raise ArgError("bad_args", f"unit_number must be a positive integer, got {unit!r}")
    return unit


def _position(args: dict, key: str) -> dict[str, float]:
    """A required {x, y} object of finite numbers (place_line's from / to)."""
    p = args.get(key)
    if p is None:
        raise ArgError("bad_args", f"{key} is required: a position {{\"x\": ..., \"y\": ...}}")
    if not isinstance(p, dict) or set(p) != {"x", "y"}:
        raise ArgError("bad_args", f"{key} must be an object with exactly x and y, got {p!r}")
    for k in ("x", "y"):
        if not _is_number(p[k]):
            raise ArgError("bad_args", f"{key}.{k} must be a finite number (not a string), "
                           f"got {p[k]!r}")
    return {"x": p["x"], "y": p["y"]}


def _line_args(args: dict) -> dict[str, Any]:
    """A straight line's {item, from, to, direction?, underground?} (place_line, build_plan)."""
    item = args.get("item")
    if not isinstance(item, str) or not PROTOTYPE_NAME_RE.match(item):
        raise ArgError("bad_args", f"item must be an item name like \"transport-belt\" "
                       f"(lowercase, dashes), got {item!r}")
    start, end = _position(args, "from"), _position(args, "to")
    # (the mod snaps to the grid and decides; points a tile or more apart on both axes are
    # diagonal whatever the entity's size)
    if abs(start["x"] - end["x"]) >= 1 and abs(start["y"] - end["y"]) >= 1:
        raise ArgError("bad_args", "the line must be straight: from and to must share x or "
                       "y (an L-shaped line is two lines)")
    game_args: dict[str, Any] = {"item": item, "from": start, "to": end}
    if _given(args, "direction"):
        direction = args["direction"]
        if direction not in DIRECTIONS:
            raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                           f"got {direction!r}")
        game_args["direction"] = direction
    if _given(args, "underground"):
        if not isinstance(args["underground"], bool):
            raise ArgError("bad_args", f"underground must be true or false, got "
                           f"{args['underground']!r}")
        game_args["underground"] = args["underground"]
    return game_args


def _plan_entity(i: int, e: Any) -> dict[str, Any]:
    """build_plan's entities[i] (1-based, as the mod names them)."""
    where = f"entities[{i}]"
    if not isinstance(e, dict):
        raise ArgError("bad_args", f"{where} must be an object {{name, x, y, direction?}}, "
                       f"got {e!r}")
    extra = sorted(set(e) - set(PLAN_ENTITY_KEYS))
    if extra:
        raise ArgError("bad_args", f"{where}: unknown key(s) {', '.join(extra)}; an entity "
                       f"takes {', '.join(PLAN_ENTITY_KEYS)}")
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
        if e["direction"] not in DIRECTIONS:
            raise ArgError("bad_args", f"{where}: direction must be one of "
                           f"{', '.join(DIRECTIONS)}, got {e['direction']!r}")
        out["direction"] = e["direction"]
    if _given(e, "item"):
        if not isinstance(e["item"], str) or not PROTOTYPE_NAME_RE.match(e["item"]):
            raise ArgError("bad_args", f"{where}: item must be an item name, got {e['item']!r}")
        out["item"] = e["item"]
    return out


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
    def __init__(self, game: GameClient, run: Run, settings: Settings):
        self.game = game
        self.run_record = run  # not self.run: MCPServer.run() is the transport runner
        self.app_settings = settings
        self._handlers: dict[str, Callable[[dict], Awaitable[dict]]] = {
            "observe_self": self._observe_self, "scan": self._scan,
            "walk_to": self._walk_to, "mine": self._mine, "craft": self._craft,
            "place": self._place, "place_line": self._place_line,
            "build_plan": self._build_plan, "pickup": self._pickup,
            "insert": self._insert, "take": self._take,
            "configure": self._configure, "set_research": self._set_research,
            "research": self._research, "wait": self._wait,
            "entity": self._entity, "data": self._data, "production": self._production,
            "continue_command": self._continue_command, "cancel": self._cancel,
            "notes_read": self._notes_read, "notes_write": self._notes_write,
        }
        tools = []
        for fn in _declarations(self):
            tool = Tool.from_function(fn, description=inspect.cleandoc(fn.__doc__ or ""),
                                      structured_output=False)
            tool.parameters["additionalProperties"] = False
            tools.append(tool)
        self._allowed = {t.name: set(t.parameters.get("properties", {})) for t in tools}
        super().__init__(name=SERVER_NAME, instructions=INSTRUCTIONS, tools=tools)

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        """Route our tools to `dispatch` with the raw arguments (bypassing pydantic coercion)."""
        if name not in self._handlers:
            return await super().call_tool(name, arguments, context)
        result = await self.dispatch(name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=dumps(result))],
                              is_error=result.get("status") == "error")

    async def dispatch(self, name: str, arguments: Any) -> dict:
        """Validate, run, and record one tool call; returns the result dict."""
        t0 = time.monotonic()
        tick_before, updates = self.game.last_tick, self.game.tick_updates
        args = arguments if isinstance(arguments, dict) else {}
        why = args.get("why") if name in ACTION_TOOLS else None
        try:
            if not isinstance(arguments, dict):
                raise ArgError("bad_args", "arguments must be an object")
            unknown = sorted(set(args) - self._allowed[name])
            if unknown:
                allowed = ", ".join(sorted(self._allowed[name])) or "none"
                raise ArgError("bad_args", f"unknown argument(s): {', '.join(unknown)}; "
                               f"{name} takes: {allowed}")
            if name in ACTION_TOOLS:
                _check_why(args)
            result = await self._handlers[name](args)
        except ArgError as e:
            result = error_result(e.reason, e.detail)
        except GameError as e:
            result = error_result(e.code, e.detail)
        except RconUnavailable as e:
            result = error_result("game_unreachable", str(e))
        except Exception as e:  # a bug here must not kill the run; Claude gets a report
            log.exception("tool %s failed", name)
            result = error_result("internal_error", f"{type(e).__name__}: {e}")
        events = self.game.take_events()
        if events is not None:
            result["game_events"] = events
        tick_after = self.game.last_tick if self.game.tick_updates > updates else None
        self.run_record.timeline.record(
            "tool_call", tool=name, args=arguments, why=why, result=result,
            tick_before=tick_before, tick_after=tick_after,
            duration_s=round(time.monotonic() - t0, 3))
        return result

    # -------------------------------------------------------------- handlers (args checked)

    def _wait_kwargs(self) -> dict:
        s = self.app_settings
        return {"cap_s": s.action_cap_s, "poll_interval_s": s.poll_interval_s,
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
        return self._ok(await self.game.scan(radius, types))

    async def _walk_to(self, args: dict) -> dict:
        x, y = _number(args, "x"), _number(args, "y")
        return self._action_result(await self.game.run_command(
            protocol.WALK_TO, {"x": x, "y": y}, **self._wait_kwargs()))

    async def _mine(self, args: dict) -> dict:
        game_args = _target_args(args, "e.g. iron-ore")
        if _given(args, "count"):
            count = args["count"]
            if not _is_int(count) or count <= 0:
                raise ArgError("bad_args", f"count must be a positive integer, got {count!r}")
            game_args["count"] = count
        return self._action_result(await self.game.run_command(
            protocol.MINE, game_args, **self._wait_kwargs()))

    async def _craft(self, args: dict) -> dict:
        recipe = args.get("recipe")
        if not isinstance(recipe, str) or not PROTOTYPE_NAME_RE.match(recipe):
            raise ArgError("bad_args", f"recipe must be a recipe name like \"iron-gear-wheel\" "
                           f"(lowercase, dashes), got {recipe!r}")
        count = args.get("count")
        if not _is_int(count) or not 1 <= count <= MAX_CRAFT_COUNT:
            raise ArgError("bad_args", f"count must be an integer from 1 to {MAX_CRAFT_COUNT}, "
                           f"got {count!r}")
        result = self._action_result(await self.game.run_command(
            protocol.CRAFT, {"recipe": recipe, "count": count}, **self._wait_kwargs()))
        if isinstance(result.get("report"), dict):
            _lists(result["report"], "queued", "missing")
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
            if direction not in DIRECTIONS:
                raise ArgError("bad_args", f"direction must be one of {', '.join(DIRECTIONS)}, "
                               f"got {direction!r}")
            game_args["direction"] = direction
        if _given(args, "entity"):
            entity = args["entity"]
            if not isinstance(entity, str) or not PROTOTYPE_NAME_RE.match(entity):
                raise ArgError("bad_args", f"entity must be an entity name (lowercase, dashes), "
                               f"got {entity!r}")
            game_args["entity"] = entity
        return self._action_result(await self.game.run_command(
            protocol.PLACE, game_args, **self._wait_kwargs()))

    async def _place_line(self, args: dict) -> dict:
        game_args = _line_args(args)
        result = self._action_result(await self.game.run_command(
            protocol.PLACE_LINE, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "placed", "remaining", "walks", "segments")
        return result

    async def _build_plan(self, args: dict) -> dict:
        game_args: dict[str, Any] = {}
        entities = args.get("entities")
        lines = args.get("lines")
        if entities is not None:
            if not isinstance(entities, list):
                raise ArgError("bad_args", f"entities must be a list of {{name, x, y, "
                               f"direction?}} objects, got {entities!r}")
            game_args["entities"] = [_plan_entity(i, e) for i, e in enumerate(entities, 1)]
        if lines is not None:
            if not isinstance(lines, list):
                raise ArgError("bad_args", f"lines must be a list of {{item, from, to}} objects, "
                               f"got {lines!r}")
            out = []
            for j, line in enumerate(lines, 1):
                if not isinstance(line, dict):
                    raise ArgError("bad_args", f"lines[{j}] must be an object {{item, from, to}}")
                extra = sorted(set(line) - set(PLAN_LINE_KEYS))
                if extra:
                    raise ArgError("bad_args", f"lines[{j}]: unknown key(s) {', '.join(extra)}")
                try:
                    out.append(_line_args(line))
                except ArgError as e:
                    raise ArgError(e.reason, f"lines[{j}]: {e.detail}") from None
            game_args["lines"] = out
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
        result = self._action_result(await self.game.run_command(
            protocol.BUILD_PLAN, game_args, **self._wait_kwargs()))
        report = result.get("report")
        if isinstance(report, dict):
            _lists(report, "built", "remaining", "order", "walks", "lines")
            for line in report.get("lines") or []:
                if isinstance(line, dict):
                    _lists(line, "segments")
        return result

    async def _pickup(self, args: dict) -> dict:
        game_args = _target_args(args, "e.g. stone-furnace")
        return self._action_result(await self.game.run_command(
            protocol.PICKUP, game_args, **self._wait_kwargs()))

    async def _insert(self, args: dict) -> dict:
        game_args = {"unit_number": _unit_number(args),
                     "item": _item(args, "item", required=True),
                     "count": _transfer_count(args, required=True)}
        return self._action_result(await self.game.run_command(
            protocol.INSERT, game_args, **self._wait_kwargs()))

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
        if len(game_args) == 1:
            raise ArgError("bad_args", "give recipe (for an assembling machine) and / or rotate "
                           "(cw or ccw)")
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
            game_args: dict[str, Any] = {"ticks": ticks}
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
        return self._ok(await self.game.entity(_target_args(args, "e.g. stone-furnace")))

    async def _data(self, args: dict) -> dict:
        given = [k for k in DATA_KINDS if _given(args, k)]
        if len(given) != 1:
            raise ArgError("bad_args", "give exactly one of recipe, item, entity, technology")
        name = args[given[0]]
        if not isinstance(name, str) or not PROTOTYPE_NAME_RE.match(name):
            raise ArgError("bad_args", f"{given[0]} must be a name like \"iron-gear-wheel\" "
                           f"(lowercase, dashes), got {name!r}")
        return self._ok(await self.game.data({given[0]: name}))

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
        return self._ok(await self.game.production(game_args))

    def _current_command(self) -> str:
        if self.game.current_command_id is None:
            raise ArgError("no_command", "no command has been started in this run")
        return self.game.current_command_id

    async def _continue_command(self, args: dict) -> dict:
        command_id = self._current_command()
        return self._action_result(await self.game.continue_command(
            command_id, **self._wait_kwargs()))

    async def _cancel(self, args: dict) -> dict:
        return self._action_result(await self.game.cancel(self._current_command()))

    async def _notes_read(self, args: dict) -> dict:
        return {"status": "ok", "notes": self.run_record.notes_read()}

    async def _notes_write(self, args: dict) -> dict:
        text = args.get("text")
        if not isinstance(text, str):
            raise ArgError("bad_args", f"text must be a string, got {text!r}")
        self.run_record.notes_write(text)
        return {"status": "ok", "chars": len(text)}


# ------------------------------------------------------------------ what Claude sees

Why = Annotated[str, Field(description="Why you take this action, in a short sentence. "
                                       "Required, not blank.")]
Coord = Annotated[float, Field(description="Map coordinate in tiles (a JSON number).")]


def _declarations(server: FactorioServer) -> list[Callable]:
    """The tool signatures and descriptions published to Claude. Calls arriving over MCP go
    through FactorioServer.call_tool with the raw arguments; these bodies only run if something
    calls the SDK's own path, and they forward to the same dispatcher."""

    async def observe_self() -> str:
        """Your character: position, health, alive, inventory, cursor, crafting queue, reach
        distances (build, mine, resource) and the game tick. The game stays paused."""
        return dumps(await server.dispatch("observe_self", {}))

    async def scan(
        radius: Annotated[int, Field(description="Tiles, 1 to 64.")] = 32,
        types: Annotated[list[str] | None, Field(
            description="Only these entity types, e.g. [\"furnace\", \"mining-drill\"] "
                        "(\"resource\", \"tree\", \"simple-entity\" for rocks; \"corpse\" and "
                        "\"item-entity\" (items on the ground) appear only when asked for).")]
        = None,
    ) -> str:
        """What is around your character within `radius` tiles. The game stays paused.
        - resources: ore patches, nearest first: {name, tiles, amount (total), bbox (tile edges
          left_top / right_bottom), nearest {position, distance}} - only the part within the
          radius is counted. Mine a resource at any tile of the patch (x, y and name).
        - trees / rocks: {count, nearest: up to 10 {name, position, distance}}; mine them by
          position and name.
        - entities: everything else (buildings, characters, ...), nearest first, at most 30 per
          type: {unit_number (when it has one), name, type, position, distance};
          entity_counts gives the total found per type.
        - truncated: true when the reply hit its size limit and the farthest items were left
          out: use a smaller radius or `types`."""
        args: dict[str, Any] = {"radius": radius}
        if types is not None:
            args["types"] = types
        return dumps(await server.dispatch("scan", args))

    async def walk_to(x: Coord, y: Coord, why: Why) -> str:
        """Walk your character to (x, y) at normal walking speed, along a path the game finds.
        The game runs while you walk (things around you keep happening) and pauses again when
        the walk ends. Result status: finished (arrived), blocked (reason no_path or stuck),
        interrupted (e.g. take_back: the player took control; damaged; died), or yielded (the
        real-time cap per call was reached: call continue_command to keep walking)."""
        return dumps(await server.dispatch("walk_to", {"x": x, "y": y, "why": why}))

    async def mine(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="The entity's unit_number from scan.")] = None,
        x: Annotated[float | None, Field(description="Position of the tree, rock or resource "
                                                     "tile (with y and name).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="Entity or resource name at (x, y), "
                                                      "e.g. iron-ore.")] = None,
        count: Annotated[int | None, Field(
            description="How many to mine; default 1 for trees and rocks, required for "
                        "resources.")] = None,
    ) -> str:
        """Mine a tree, rock or resource by hand, at hand-mining speed. Identify it by
        unit_number (from scan) or by x, y and name (trees and rocks have no unit_number: use
        their position and name from scan). It must be within your mining reach (reach.mine in
        observe_self, a few tiles): walk_to about 1 tile from it first, or the result is
        blocked / out_of_reach and nothing happens. The game runs while you mine and pauses when mining ends. Same result
        statuses as walk_to; on yielded, call continue_command."""
        args = {"why": why, "unit_number": unit_number, "x": x, "y": y, "name": name,
                "count": count}
        return dumps(await server.dispatch("mine", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def craft(
        recipe: Annotated[str, Field(description="Recipe name, e.g. iron-gear-wheel, "
                                                 "stone-furnace, burner-mining-drill.")],
        count: Annotated[int, Field(description="How many crafts (a positive integer); a craft "
                                                "makes the recipe's product amount (one for "
                                                "most, two for copper-cable).")],
        why: Why,
    ) -> str:
        """Hand-craft `count` of a recipe from your inventory, as a player does from the crafting
        menu. Reach does not matter (you can craft anywhere). The game takes the ingredients at
        once and also queues the intermediates it can make (gears and a stone furnace for a
        burner-mining-drill); report.queued lists what it queued. Crafting takes the recipe's
        real time at your crafting speed (iron-gear-wheel 0.5 s each, burner-mining-drill 2 s
        plus its intermediates); the game runs while you craft and pauses when the crafts are
        done. Results: finished (report.crafted, report.produced); blocked with reason
        recipe_unavailable (not researched yet, or needs a machine, e.g. iron-plate is smelted
        in a furnace), missing_ingredients (report.missing lists the base items you are short;
        nothing was used), inventory_full; interrupted (take_back, cancelled, ...) cancels the
        crafts not done yet and gives their ingredients back (report.crafted says what was
        done); yielded: call continue_command."""
        return dumps(await server.dispatch("craft", {"recipe": recipe, "count": count,
                                                     "why": why}))

    async def place(
        item: Annotated[str, Field(description="The item to build from your inventory, e.g. "
                                               "stone-furnace, burner-mining-drill, "
                                               "transport-belt.")],
        x: Annotated[float, Field(description="Where to build (map tiles); snapped to the grid "
                                              "as the game's cursor does: report.entity."
                                              "position is where it went.")],
        y: Annotated[float, Field(description="See x.")],
        why: Why,
        direction: Annotated[str | None, Field(
            description="north (default), east, south or west: where the building faces "
                        "(a burner-mining-drill drops its ore on that side, a belt moves items "
                        "that way).")] = None,
        entity: Annotated[str | None, Field(
            description="Only when the item can place more than one entity; default: the "
                        "item's own building.")] = None,
    ) -> str:
        """Build one item from your inventory at (x, y), as a player's click does: instant (at
        most one game tick passes). Your character does not move: the building's box must be within your
        build reach (reach.build in observe_self, 10 tiles from you to the nearest edge of the
        building), so walk_to near the spot first. Placing a belt over a belt facing another way
        turns it (the old belt comes back to you). Results: finished (report.entity: name,
        position, direction, unit_number; report.picked_up: items that lay on the ground under
        it and went into your inventory); blocked with reason no_item (none in your inventory),
        out_of_reach (too far: walk closer), cannot_place (the spot is taken, the ground is wrong
        (water), a drill is not on ore, an offshore pump not facing water); nothing is used or
        changed when blocked."""
        args = {"item": item, "x": x, "y": y, "why": why, "direction": direction,
                "entity": entity}
        return dumps(await server.dispatch("place", {k: v for k, v in args.items()
                                                     if v is not None}))

    async def place_line(
        item: Annotated[str, Field(description="transport-belt (or fast-/express-), pipe, "
                                               "stone-wall, small-electric-pole or "
                                               "medium-electric-pole, from your inventory.")],
        from_: Annotated[dict[str, float], Field(
            alias="from", description="First tile of the line: {\"x\": ..., \"y\": ...}.")],
        to: Annotated[dict[str, float], Field(
            description="Last tile: {\"x\": ..., \"y\": ...}; same x or same y as from "
                        "(straight lines only).")],
        why: Why,
        direction: Annotated[str | None, Field(
            description="Belts only: north, east, south or west; default: along the line, from "
                        "`from` towards `to`.")] = None,
        underground: Annotated[bool | None, Field(
            description="Pipes only. Default true: the line is laid with underground pipes "
                        "(pipe-to-ground pairs); false: plain pipe on every tile.")] = None,
    ) -> str:
        """Build a straight line of belts, pipes, walls or electric poles from `from` to `to`,
        in order, as a player dragging the cursor along it does: one tile per game tick, each
        with the same checks as place. Your character WALKS along beside the line (at walking
        speed, along a path the game finds) whenever the next tile is out of build reach or
        under it; the game runs meanwhile and pauses when the command ends. Belts, pipes and
        walls go on every tile; belts face along the line unless you give direction. Poles go
        every report.spacing tiles (their wire reach rounded down: 7 for small, 9 for medium),
        with one at each end, so each pole connects to the one before it (report.connected).
        PIPES GO UNDERGROUND by default: pipe-to-ground pairs (an entrance and its exit up to 11
        tiles apart inclusive, running under anything in between, even water) cover the line,
        so it takes almost no ground and does not join pipes or machines beside it; plain pipe
        only for a one-tile remainder, a tile with no free exit within reach, or an end with a
        machine or pipe beside it (report.segments: {kind underground|pipe, from, to, tiles,
        reason}). It costs pipe-to-ground (2 per pair; craft 2 from 10 pipe + 5 iron-plate),
        not pipe: report.need / have per item. underground: false lays plain pipe.
        You must hold enough for the whole line first (report.need / have), else blocked /
        no_item and nothing is built: craft first. It stops at the first tile it cannot build
        and never skips one: blocked with reason cannot_place (water, a tree, rock or building
        in the way), out_of_reach (no path to walk near it), no_item; report.placed lists what
        was built ({name, position, direction, unit_number}), report.remaining the positions
        not built, report.failed the tile and why, report.walked the tiles walked.
        interrupted (take_back, damaged, ...) keeps what was built (same report); yielded:
        call continue_command. For one building use place; an L-shaped line is two calls."""
        args = {"item": item, "from": from_, "to": to, "why": why, "direction": direction,
                "underground": underground}
        return dumps(await server.dispatch("place_line", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def build_plan(
        why: Why,
        entities: Annotated[list[dict[str, Any]] | None, Field(
            description="The buildings: [{\"name\": entity name, \"x\": ..., \"y\": ..., "
                        "\"direction\"?: north|east|south|west, \"item\"?: the item that "
                        "places it (default: the usual one)}], at most 300. Positions as for "
                        "place (the building's centre; snapped to the grid).")] = None,
        lines: Annotated[list[dict[str, Any]] | None, Field(
            description="Straight lines laid as part of the plan, each as place_line takes it: "
                        "[{\"item\", \"from\": {x, y}, \"to\": {x, y}, \"direction\"?, "
                        "\"underground\"?}]; pipes go underground as in place_line.")] = None,
        partial: Annotated[bool | None, Field(
            description="Default false: if you lack items for the whole plan nothing is built. "
                        "true: build what your items cover (in list order) and report the "
                        "rest.")] = None,
    ) -> str:
        """Build a whole layout by hand with one command: a list of buildings (and optional
        straight lines of belts, pipes, poles or walls). Use it for any group of 2+ buildings
        placed together, e.g. a smelting block: burner mining drills on ore, each facing a stone
        furnace right in front of its output, so the drill drops ore straight into the furnace.
        First everything is checked: each entry (bad_args names it, entities[i] / lines[j]
        1-based), the plan must not overlap itself (bad_args names both entries), and you must
        hold every item (report.need / have; short -> blocked / no_item with
        report.missing_items {item: how many more} and NOTHING built, unless partial: true).
        Then the buildings are placed one per game tick, nearest first from where you stand
        (report.order), each with the same checks as place; your character WALKS (at walking
        speed) to beside the next one when it is out of build reach; the game runs meanwhile.
        It stops at the first building it cannot place and never skips one: blocked with
        cannot_place (water, a tree, rock or building in the way, a drill not on ore),
        out_of_reach (no path near it) or no_item; report.built lists what was built ({index or
        line + tile, name, position, direction, unit_number}), report.remaining what was not,
        report.failed the entry and why. interrupted (take_back, damaged, ...) keeps what was
        built (same report); yielded: call continue_command. Buildings come empty: fuel and
        fill them with insert afterwards."""
        args = {"why": why, "entities": entities, "lines": lines, "partial": partial}
        return dumps(await server.dispatch("build_plan", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def pickup(
        why: Why,
        unit_number: Annotated[int | None, Field(
            description="The building's unit_number from scan or place.")] = None,
        x: Annotated[float | None, Field(description="Position of the building (with y and "
                                                     "name).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="The building's name at (x, y), e.g. "
                                                      "stone-furnace.")] = None,
    ) -> str:
        """Pick up (mine) one of your buildings by hand, as a player holding the mine key over
        it. It takes the building's real mining time (a stone furnace about 0.4 s); the game runs
        meanwhile and pauses when it is done. The building's item and everything inside it (fuel,
        ore, plates) go into your inventory: report.gained lists them. It must be within reach
        (10 tiles to the building's edge). Results: finished; blocked with reason out_of_reach,
        inventory_full (the building and its contents don't fit: report.slots_needed /
        slots_free; nothing was moved), cannot_select, no_progress; interrupted (take_back,
        damaged, ...); yielded: call continue_command. Trees, rocks and ore: use mine."""
        args = {"why": why, "unit_number": unit_number, "x": x, "y": y, "name": name}
        return dumps(await server.dispatch("pickup", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def insert(
        unit_number: Annotated[int, Field(description="The building's unit_number from scan "
                                                      "or place.")],
        item: Annotated[str, Field(description="The item from your inventory, e.g. coal, "
                                               "iron-ore, wood.")],
        count: Annotated[int, Field(description="How many (a positive integer); you must hold "
                                                "that many.")],
        why: Why,
    ) -> str:
        """Put items from your inventory into one of your buildings, as a player's click does:
        instant (no game time passes). The game decides where they go, as for a player: fuel
        (coal, wood) into the fuel slot, ore into a furnace's input, a recipe's ingredients into
        an assembler, anything into a chest. The building must be within reach (10 tiles from
        you to its edge). Results: finished (report.moved, report.contents: the building's
        fuel / input / output / chest after); if the building took only part, still finished
        with report.short (how many stayed with you) and short_reason not_accepted (a slot holds
        one stack: 50 ore in a furnace's input). Blocked
        with reason out_of_reach (walk closer), no_item (you hold fewer: report.have),
        not_accepted (it took none: it doesn't use that item, or that slot is full or holds
        another item); nothing moves when blocked."""
        return dumps(await server.dispatch("insert", {"unit_number": unit_number, "item": item,
                                                      "count": count, "why": why}))

    async def take(
        unit_number: Annotated[int, Field(description="The building's unit_number from scan "
                                                      "or place.")],
        why: Why,
        item: Annotated[str | None, Field(description="Only this item; default: everything "
                                                      "in that inventory.")] = None,
        count: Annotated[int | None, Field(description="How many of `item` (needs item); "
                                                       "default: all of it.")] = None,
        inventory: Annotated[str | None, Field(
            description="output (default for furnaces, drills, assemblers: the products), "
                        "chest (default for chests), fuel, input, or any.")] = None,
    ) -> str:
        """Take items out of one of your buildings into your inventory, as a player does from
        its window: instant (no game time passes). From a furnace you normally take the output
        (the plates); fuel and input only to move them elsewhere. A burner-mining-drill has no
        output (it drops its ore in front of it): only fuel. Within reach (10 tiles to the
        building's edge). Results: finished (report.moved, report.contents after); if not all
        of it moved, still finished with report.short and short_reason full (your inventory
        filled up: report.stayed is what is left in the building) or only_had (you asked for
        more than was there). Blocked with reason out_of_reach, no_item (nothing of that there),
        full (no room in your inventory at all); nothing moves when blocked."""
        args = {"unit_number": unit_number, "why": why, "item": item, "count": count,
                "inventory": inventory}
        return dumps(await server.dispatch("take", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def configure(
        unit_number: Annotated[int, Field(description="The building's unit_number from scan "
                                                      "or place.")],
        why: Why,
        recipe: Annotated[str | None, Field(
            description="Assembling machines only: the recipe it should make, e.g. "
                        "iron-gear-wheel.")] = None,
        rotate: Annotated[str | None, Field(
            description="cw (clockwise, as R) or ccw (counter-clockwise, as shift+R): turn the "
                        "building one step.")] = None,
    ) -> str:
        """Set an assembling machine's recipe and / or turn a building, as a player does in the
        machine's window and with R: instant. Within reach (10 tiles to the building's edge).
        An assembling machine makes nothing until it has a recipe (and power, and its
        ingredients). Furnaces choose their recipe themselves from what you put in: no recipe
        for them. Changing a recipe hands back to you the machine's products and the ingredients
        the new recipe doesn't use (report.returned; report.spilled if some had to go on the
        ground at your feet). Turn
        inserters (they take from behind and drop in front), drills (they drop ore in front),
        belts; assemblers and furnaces without pipes don't turn. Results: finished
        (report.entity: name, recipe, direction); blocked with reason out_of_reach,
        recipe_unavailable (not researched yet, or the machine can't make it),
        inventory_full (what a recipe change hands back would not fit: nothing changed),
        cannot_rotate; nothing changes when blocked."""
        args = {"unit_number": unit_number, "why": why, "recipe": recipe, "rotate": rotate}
        return dumps(await server.dispatch("configure", {k: v for k, v in args.items()
                                                         if v is not None}))

    async def set_research(
        why: Why,
        technology: Annotated[str | None, Field(
            description="Research this next: it becomes the current research and the rest of "
                        "the queue stays after it.")] = None,
        queue: Annotated[list[str] | None, Field(
            description="Replace the whole research queue with these, in order (at most 7; "
                        "[] stops researching).")] = None,
    ) -> str:
        """Choose what your force researches, from anywhere, instantly (no game time passes).
        Research then progresses only in labs that have power and science packs (automation
        science packs for the first technologies). Give technology or queue. A technology can be
        queued when its prerequisites are researched or queued before it. Results: finished
        (report.current, report.queue); blocked with reason already_researched,
        prerequisites_missing (report.missing: research or queue those first), unavailable
        (report.trigger: technologies like electronics or steam-power are not researched in labs
        but complete by themselves when you do what the trigger says, e.g. craft 10
        copper-plate), queue_full; nothing changes when blocked. See `research` for what can be
        researched now."""
        args: dict[str, Any] = {"why": why, "technology": technology}
        if queue is not None:
            args["queue"] = queue
        return dumps(await server.dispatch("set_research", {k: v for k, v in args.items()
                                                            if v is not None}))

    async def research(
        technology: Annotated[str | None, Field(
            description="Also show this technology in detail (prerequisites, cost, what it "
                        "unlocks).")] = None,
    ) -> str:
        """Your force's research: current (and progress 0..1), queue, and the technologies you
        can research now (available: name and cost {packs: {science pack: per unit}, count
        units, seconds_per_unit} - or trigger, for technologies completed by doing something,
        e.g. "craft-item 10 copper-plate"). The game stays paused."""
        args = {} if technology is None else {"technology": technology}
        return dumps(await server.dispatch("research", args))

    async def wait(
        why: Why,
        ticks: Annotated[int | None, Field(
            description="Wait exactly this many game ticks (60 ticks = 1 second), 1 to "
                        "36000.")] = None,
        until: Annotated[dict[str, Any] | None, Field(
            description="Wait until ONE condition holds: {\"entity_output\": {\"unit_number\", "
                        "\"item\", \"count\"}} (a building's output - a chest's contents - "
                        "holds at least count), {\"item_count\": {\"name\", \"count\"}} (your "
                        "inventory holds at least count), {\"entity_status\": {\"unit_number\", "
                        "\"status\"}} (e.g. working, no_fuel, no_ingredients, full_output, "
                        "waiting_for_space_in_destination, no_minable_resources), "
                        "{\"research_done\": true} (the current research) or "
                        "{\"research_done\": \"<technology>\"}.")] = None,
        max_ticks: Annotated[int | None, Field(
            description="With until: give up after this many ticks (default and at most "
                        "36000 = 10 game minutes).")] = None,
    ) -> str:
        """Let game time pass while your character stands still and does nothing: your
        furnaces smelt, drills mine, labs research, your crafting queue goes on. Use it instead
        of repeated observations or pointless actions when you are waiting for machines, e.g.
        until a furnace holds 10 iron plates (entity_output) before you take them. The condition
        is checked every tick. Results: finished with report.condition_met true (report.value
        is the count / status / research progress now; report.waited the ticks waited; at once,
        waited 0, if it already held), or finished with reason max_ticks and condition_met
        false (it did not happen in time: look at why with entity); blocked / entity_gone (the
        building disappeared); interrupted (take_back, damaged: something hurts you, ...);
        yielded at the real-time cap per call (about 2 minutes of real time, ~7200 ticks): call
        continue_command to keep waiting. Refused (error bad_args, no time passes) for an
        unknown item / status / technology, a building not yours or more than 64 tiles away,
        entity_output on a burner-mining-drill (it has no output: watch the furnace it feeds)."""
        args = {"why": why, "ticks": ticks, "until": until, "max_ticks": max_ticks}
        return dumps(await server.dispatch("wait", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def entity(
        unit_number: Annotated[int | None, Field(
            description="The entity's unit_number from scan or place.")] = None,
        x: Annotated[float | None, Field(description="Its position (with y and name).")] = None,
        y: Annotated[float | None, Field(description="See x.")] = None,
        name: Annotated[str | None, Field(description="Its name at (x, y).")] = None,
    ) -> str:
        """One entity in detail, as you see it hovering over or opening it (within 64 tiles of
        you; the game stays paused): name, type, position, direction, entity_status (working,
        no_fuel, no_ingredients, waiting_for_space_in_destination, full_output,
        no_minable_resources, ...), health, recipe and crafting_progress (0..1; furnaces show
        the recipe they are smelting), products_finished, inventories (your buildings only: fuel / input / output /
        chest, item -> count, the same names as take uses), burner {burning, remaining_mj},
        energy_kj, fluids, drop_position and drop_target (where a drill or inserter puts its
        items: check a drill really feeds its furnace), mining_target (the ore under a drill and
        how much is left), pickup_position / pickup_target / held (inserters), on_belt (belts).
        Use it to find out why a machine is not working."""
        args = {"unit_number": unit_number, "x": x, "y": y, "name": name}
        return dumps(await server.dispatch("entity", {k: v for k, v in args.items()
                                                      if v is not None}))

    async def data(
        recipe: Annotated[str | None, Field(description="A recipe name.")] = None,
        item: Annotated[str | None, Field(description="An item name.")] = None,
        entity: Annotated[str | None, Field(description="An entity (building) name.")] = None,
        technology: Annotated[str | None, Field(description="A technology name.")] = None,
    ) -> str:
        """Game facts a player can read in the game (crafting menu tooltips, Factoriopedia, the
        technology screen); give exactly one name; the game stays paused.
        - recipe: seconds (at crafting speed 1), ingredients, products, categories, enabled (for
          your force: researched), hand_craftable, made_in (machines that can make it).
        - item: stack_size, place_result (the building it places), fuel_value_mj and
          fuel_categories (fuels), subgroup, made_by (recipes that make it).
        - entity: size [w, h], collision_box, crafting_speed / crafting_categories, mining_speed
          / mining_area_radius / drop_offset (drills), energy_source (burner, electric, ...),
          fuel_categories, energy_usage_kw, module_slots, max_underground_distance
          (pipe-to-ground, underground belts), wire_reach / supply_area_distance (poles),
          belt_items_per_s, max_health, placed_by.
        - technology: cost or trigger, researched, prerequisites, unlocks.
        Use it instead of guessing numbers."""
        args = {"recipe": recipe, "item": item, "entity": entity, "technology": technology}
        return dumps(await server.dispatch("data", {k: v for k, v in args.items()
                                                    if v is not None}))

    async def production(
        items: Annotated[list[str] | None, Field(
            description="Item names, e.g. [\"iron-plate\", \"iron-ore\", \"coal\"] (at most "
                        "20).")] = None,
        fluids: Annotated[list[str] | None, Field(
            description="Fluid names, e.g. [\"water\"] (at most 20).")] = None,
        seconds: Annotated[int | None, Field(
            description="The window: 60 (default), 600 or 3600 seconds of game time.")] = None,
    ) -> str:
        """Your force's production statistics on your surface, as the production window (P)
        shows them; the game stays paused. Per name: produced_per_min and consumed_per_min
        (averaged over the last `seconds` of game time), produced / consumed (how many in that
        window) and produced_total / consumed_total (since the map began). Everything counts:
        smelting, mining, crafting by hand and in machines. Use it to check an objective (e.g.
        iron plates are being produced) after letting the game run with wait."""
        args = {"items": items, "fluids": fluids, "seconds": seconds}
        return dumps(await server.dispatch("production", {k: v for k, v in args.items()
                                                          if v is not None}))

    async def continue_command(why: Why) -> str:
        """Resume your last command after it hit the real-time cap (status yielded). The game
        runs again until the command ends or the cap is reached again."""
        return dumps(await server.dispatch("continue_command", {"why": why}))

    async def cancel(why: Why) -> str:
        """Cancel your last command if it is still yielded or running; the character stops and
        the game stays paused. Result status interrupted, reason cancelled."""
        return dumps(await server.dispatch("cancel", {"why": why}))

    async def notes_read() -> str:
        """Read your notebook for this run (empty at the start)."""
        return dumps(await server.dispatch("notes_read", {}))

    async def notes_write(text: Annotated[str, Field(
            description="The whole notebook; replaces what was there.")]) -> str:
        """Replace your notebook for this run with `text`. Keep what you learn and plan here:
        positions of resources, what worked, what to do next."""
        return dumps(await server.dispatch("notes_write", {"text": text}))

    return [observe_self, scan, research, entity, data, production, walk_to, mine, craft, place,
            place_line, build_plan, pickup,
            insert, take,
            configure, set_research, wait, continue_command, cancel,
            notes_read, notes_write]


def build_server(game: GameClient, run: Run, settings: Settings) -> FactorioServer:
    """The `factorio` MCP server. The cap is read from `settings` on every call."""
    budget = MCP_TOOL_TIMEOUT_S - TIMEOUT_MARGIN_S
    if settings.action_cap_s + settings.unreachable_give_up_s > budget:
        raise ValueError(
            f"action_cap_s ({settings.action_cap_s:g}) + unreachable_give_up_s "
            f"({settings.unreachable_give_up_s:g}) must stay under {budget} s so a tool call "
            f"returns before Claude Code's MCP_TOOL_TIMEOUT ({MCP_TOOL_TIMEOUT_S} s)")
    return FactorioServer(game, run, settings)
