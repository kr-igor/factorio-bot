"""The ap_* RCON protocol shared with the mod (see the plan's protocol table).

Every command is `/ap_<name> <json-args>`; every reply is one line of JSON with "ok".
"""
from __future__ import annotations

import json
from typing import Any, Protocol

# Command names (without the ap_ prefix).
POLL = "poll"
START = "start"
END = "end"
SETUP = "setup"
OBSERVE_SELF = "observe_self"
SCAN = "scan"
ACT = "act"
STATUS = "status"
YIELD = "yield"
CONTINUE = "continue"
CANCEL = "cancel"
RESEARCH = "research"
ENTITY = "entity"
DATA = "data"
PRODUCTION = "production"
SPM = "spm"  # full science sets consumed per minute (ap_spm)
STOCK = "stock"  # where items are stored: chests and finished outputs, nearest first
TRACE = "trace"  # an item's supply chain followed backwards near a place, with a verdict
AREA_STATUS = "area_status"
OVERVIEW = "overview"  # the factory's modules from the machine sweep (area_status, no area)
POWER = "power"
POLLUTION = "pollution"
TILES = "tiles"
FINISHED = "finished"
SUPPLY = "supply"
BOTTLENECKS = "bottlenecks"
EFFICIENCY = "efficiency"
TRAINS = "trains"
ENEMIES = "enemies"
ROCKET_SILOS, PLATFORMS, LANDING_PAD = "rocket_silos", "platforms", "landing_pad"
SAVE = "save"
SPEED = "speed"  # the game speed the companion sets at a run start (never a Claude tool)
DUMP = "dump"
MAP = "map"
MODEL = "model"  # the panel's model line (display only)
MODELS = "models"  # the window's Model / Effort drop-down options (display only)
USAGE = "usage"  # the window's token line (display only)
GOAL = "goal"  # the panel's goal line (display only)
WORLD_CONTEXT = "world_context"  # plan_check's world context: the force's belts' items, poles
CAN_PLACE = "can_place"  # the game's manual placement check at many positions
ORE_TILES = "ore_tiles"  # one resource's tiles in an area, as run-length rows
SURFACES = "surfaces"  # the surfaces the force has buildings on
BELT_LINE = "belt_line"  # the belt line through one belt, as facts
CIRCUIT = "circuit"  # a building's circuit settings, wires and signals
NETWORK = "network"  # logistic networks, robots, what waits for them and what blocks it
COMMANDS = (POLL, START, END, SETUP, OBSERVE_SELF, SCAN, ACT, STATUS, YIELD, CONTINUE, CANCEL,
            RESEARCH, ENTITY, DATA, PRODUCTION, SPM, STOCK, TRACE, AREA_STATUS, OVERVIEW, POWER, POLLUTION, TILES, FINISHED,
            SUPPLY, BOTTLENECKS, TRAINS, ENEMIES, ROCKET_SILOS, PLATFORMS, LANDING_PAD,
            SAVE, SPEED, DUMP, MAP, GOAL, MODEL, MODELS, USAGE, WORLD_CONTEXT, CAN_PLACE, ORE_TILES, NETWORK,
            CIRCUIT, BELT_LINE,
            SURFACES)
# ap_save names: the mod refuses any other (never one of the player's own saves).
SAVE_PREFIX = "autopilot-"

# ap_poll states.
IDLE, REQUESTED, RUNNING, TAKE_BACK = "idle", "requested", "running", "take_back"
# ap_status statuses.
S_RUNNING, S_FINISHED, S_BLOCKED, S_INTERRUPTED, S_YIELDED = (
    "running", "finished", "blocked", "interrupted", "yielded")
# Action kinds in this plan.
WALK_TO, MINE, CRAFT, PLACE, PICKUP = "walk_to", "mine", "craft", "place", "pickup"
CRAFT_CANCEL = "craft_cancel"
INSERT, TAKE = "insert", "take"
EQUIP, UNEQUIP = "equip", "unequip"
SET_FILTERS, SET_SPLITTER, SET_REQUESTS = "set_filters", "set_splitter", "set_requests"
WIRE, SET_CIRCUIT, SET_COMBINATOR = "wire", "set_circuit", "set_combinator"
INSERT_MODULES, REMOVE_MODULES = "insert_modules", "remove_modules"
INSERT_MODULES_AREA = "insert_modules_area"
SET_TRAIN_STOP, SET_SCHEDULE = "set_train_stop", "set_schedule"
SHOOT, ATTACK_BASE, USE_ITEM = "shoot", "attack_base", "use_item"
REPAIR = "repair"
GRID_INSERT, GRID_REMOVE = "grid_insert", "grid_remove"
ROCKET_SILO, PLATFORM_CREATE = "rocket_silo", "platform_create"
PLATFORM_SCHEDULE, PLATFORM_REQUESTS = "platform_schedule", "platform_requests"
LANDING_PAD_REQUESTS, PLATFORM_BUILD = "landing_pad_requests", "platform_build"
RIDE_ROCKET, DROP_TO_PLANET = "ride_rocket", "drop_to_planet"  # the space_travel tool
CONFIGURE, SET_RESEARCH = "configure", "set_research"
PLACE_LINE = "place_line"
BUILD_PLAN = "build_plan"
WAIT = "wait"
MINE_AREA, PICKUP_MANY = "mine_area", "pickup_many"
SERVICE = "service"
UPGRADE = "upgrade"
RIDE = "ride"
PAVE = "pave"
BELT_CLEAR = "belt_clear"
PLACE_GHOST, DECONSTRUCT_MARK = "place_ghost", "deconstruct_mark"
CANCEL_MARK, CANCEL_GHOSTS = "cancel_mark", "cancel_ghosts"
# The Components blueprint book (actions/blueprints.lua): one blueprint per block version.
BLUEPRINT_STORE, BLUEPRINT_REMOVE = "blueprint_store", "blueprint_remove"
BLUEPRINT_LIST, BLUEPRINT_PLACE = "blueprint_list", "blueprint_place"
# Error codes the mod sends; bad_reply is the companion's own (reply was not protocol JSON).
ERROR_CODES = ("rcon_only", "bad_args", "no_run", "busy", "unknown_command_id", "unknown_kind",
               "not_multiplayer", "save_failed", "dead", "no_character")
BAD_REPLY = "bad_reply"


class GameError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class CommandClient(Protocol):
    async def command(self, cmd: str) -> str: ...


def command_line(name: str, args: dict) -> str:
    return f"/ap_{name} {json.dumps(args, separators=(',', ':'), ensure_ascii=False)}"


def parse_reply(raw: str) -> dict[str, Any]:
    try:
        reply = json.loads(raw)
    except ValueError:
        raise GameError(BAD_REPLY, raw.strip()[:500]) from None
    if not isinstance(reply, dict) or "ok" not in reply:
        raise GameError(BAD_REPLY, raw.strip()[:500])
    if reply["ok"] is not True:
        raise GameError(str(reply.get("error") or "unknown_error"), str(reply.get("detail") or ""))
    return reply


async def call(client: CommandClient, name: str, args: dict) -> dict[str, Any]:
    """Send /ap_<name> <json> and return the reply; GameError when ok is false.
    RconUnavailable from the client passes through."""
    return parse_reply(await client.command(command_line(name, args)))
