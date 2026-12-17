"""GameClient: typed calls to the mod over RCON, and running one command under the real-time cap.

Every call returns the mod's reply dict (GameError when ok is false; RconUnavailable passes
through). `last_tick` / `tick_updates` follow the `tick` field of any reply that carries one, so
callers can stamp tool calls with game ticks without extra round trips.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from autopilot import protocol
from autopilot.protocol import GameError
from autopilot.rcon import RconUnavailable

YIELD_ON_CANCEL_TIMEOUT_S = 2.0


def _lists(reply: dict, *keys: str) -> dict:
    """Factorio's helpers.table_to_json writes an empty Lua table as {} (checked on 2.1.25), so
    an empty list arrives as an empty object: turn it back into []."""
    for k in keys:
        if reply.get(k) == {}:
            reply[k] = []
    return reply


def _logistics_lists(reply: Any) -> Any:
    """The logistics read and the robot-ready verdict with their lists as lists (an empty Lua
    table comes as {})."""
    if not isinstance(reply, dict):
        return reply
    _lists(reply, "targets", "unfilled", "storage", "reasons")
    for k in ("coverage", "congestion", "rebuild", "summary"):
        if isinstance(reply.get(k), dict):
            _lists(reply[k], "gaps", "worst", "places", "short")
    for g in (reply.get("coverage") or {}).get("gaps") or []:
        if isinstance(g, dict):
            _lists(g, "names")
    return reply


def error_result(reason: str, detail: str = "") -> dict[str, Any]:
    return {"status": "error", "reason": reason, "detail": detail}


MAX_PENDING_EVENTS = 100
TILES_SIDE = 64  # ap_tiles: tiles per side of one request (the mod's cap)
MAX_DISPLAY_WHY = 200  # characters of an action's why sent for the panel


# The observations that also ask for the game events when a client has observation_events: the
# game may run between commands (pause_while_thinking off), so an attack while Claude thinks
# reaches the next result even when that is an observation.
OBSERVATIONS = frozenset((protocol.OBSERVE_SELF, protocol.SCAN, protocol.RESEARCH, protocol.ENTITY,
                          protocol.PRODUCTION, protocol.STOCK, protocol.TRACE,
                          protocol.AREA_STATUS, protocol.POWER,
                          protocol.POLLUTION, protocol.TILES, protocol.FINISHED, protocol.MAP,
                          protocol.SUPPLY, protocol.BOTTLENECKS, protocol.TRAINS, protocol.ENEMIES,
                          protocol.ROCKET_SILOS, protocol.PLATFORMS, protocol.LANDING_PAD,
                          protocol.ORE_TILES, protocol.WORLD_CONTEXT, protocol.CAN_PLACE,
                          protocol.NETWORK, protocol.CIRCUIT, protocol.BELT_LINE))


class GameClient:
    """`status` asks the mod for its game events (ap_status {game_events: true}: what happened in
    the world since the last such read, cleared on read; the daemon's poll never asks, so it
    doesn't take them) and keeps them until `take_events` (the tools attach them to the next tool
    result). With `observation_events` (the tools' client) every observation asks for them too
    (the mod adds them to any reply asked with game_events: true)."""

    def __init__(self, client: protocol.CommandClient, *, poll_interval_s: float = 0.25,
                 give_up_s: float = 5.0, clock=time.monotonic, observation_events: bool = False):
        self.client = client
        self.observation_events = observation_events
        self.poll_interval_s = poll_interval_s
        self.give_up_s = give_up_s
        self._clock = clock
        self.last_tick: int | None = None
        self.tick_updates = 0  # bumped whenever a reply carried a tick
        self.current_command_id: str | None = None  # the last command this client started
        self.pending_events: list[dict] = []
        self.events_dropped = 0  # events the mod or this client could not keep
        # the running tool call's `why`, sent with each ap_act for the panel's "Now:" line
        # (display only; the tools set it for the call and clear it after)
        self.display_why: str | None = None

    async def _call(self, name: str, args: dict) -> dict[str, Any]:
        events = self.observation_events and name in OBSERVATIONS
        if events:
            args = {**args, "game_events": True}
        reply = await protocol.call(self.client, name, args)
        tick = reply.get("tick")
        if isinstance(tick, int) and not isinstance(tick, bool):
            self.last_tick = tick
            self.tick_updates += 1
        return self._keep_events(reply) if events else reply

    def _keep_events(self, reply: dict) -> dict:
        """Move the reply's game_events (and game_events_dropped) into pending_events."""
        events = reply.pop("game_events", None)
        dropped = reply.pop("game_events_dropped", 0)
        if isinstance(dropped, int) and not isinstance(dropped, bool):
            self.events_dropped += dropped
        if isinstance(events, list):
            for e in events:
                if len(self.pending_events) >= MAX_PENDING_EVENTS:
                    self.events_dropped += 1
                elif isinstance(e, dict):
                    self.pending_events.append(e)
        return reply

    def take_events(self) -> dict | None:
        """The game events kept since the last call ({"events": [...], "dropped": n?}), cleared;
        None when there are none."""
        if not self.pending_events and not self.events_dropped:
            return None
        out: dict[str, Any] = {"events": self.pending_events}
        if self.events_dropped:
            out["dropped"] = self.events_dropped
        self.pending_events, self.events_dropped = [], 0
        return out

    async def poll(self, thinking_s: int | None = None,
                   objective_rate: dict | None = None,
                   ack_notes: list[int] | None = None) -> dict:
        """ap_poll; `thinking_s`: seconds Claude has been thinking, `objective_rate`: the live
        run's rate target (judge.panel_rate), both for the panel (display only); `ack_notes`:
        ids of the player's notes (the reply's `notes`) the companion has written down."""
        args: dict[str, Any] = {}
        if ack_notes:
            args["ack_notes"] = ack_notes
        if thinking_s is not None:
            args["thinking_s"] = thinking_s
        if objective_rate is not None:
            args["objective_rate"] = objective_rate
        return await self._call(protocol.POLL, args)

    async def goal(self, text: str) -> dict:
        """ap_goal: the panel's goal line (display only)."""
        return await self._call(protocol.GOAL, {"text": text})

    async def start(self, run_id: str, pause_while_thinking: bool | None = None,
                    model: str | None = None, player: str | None = None) -> dict:
        """ap_start. `pause_while_thinking`: the run option (None: left out, the mod's default,
        which pauses); False keeps the game running between commands. `model` / `player`: the
        panel's model line (display only; left out when None)."""
        args: dict[str, Any] = {"run_id": run_id}
        if pause_while_thinking is not None:
            args["pause_while_thinking"] = bool(pause_while_thinking)
        if model:
            args["model"] = model
            if player:
                args["player"] = player
        return await self._call(protocol.START, args)

    async def set_model(self, model: str | None, player: str | None = None) -> dict:
        """ap_model: the panel's model line again (a resumed run; display only)."""
        args: dict[str, Any] = {}
        if model:
            args["model"] = model
            if player:
                args["player"] = player
        return await self._call(protocol.MODEL, args)

    async def models(self, options: list[dict], current: dict, notice: str | None = None) -> dict:
        """ap_models: what the window's Model and Effort drop-downs offer ({id, label, player}
        each), what they show first ({id, effort}), and a notice under them (display only)."""
        args: dict[str, Any] = {"options": options, "current": current}
        if notice:
            args["notice"] = notice
        return await self._call(protocol.MODELS, args)

    async def usage(self, payload: dict) -> dict:
        """ap_usage: the window's token line ({run, session?, sessions}; display only)."""
        return await self._call(protocol.USAGE, payload)

    async def end(self, run_id: str, reason: str) -> dict:
        return await self._call(protocol.END, {"run_id": run_id, "reason": reason})

    async def setup(self, lineage_id: str | None = None) -> dict:
        """ap_setup. `lineage_id`: a proposal the mod keeps only if this game has none yet (a
        fresh map); the reply's lineage_id is the game's own (see control.lua's ap_setup)."""
        return await self._call(protocol.SETUP, {} if lineage_id is None
                                else {"lineage_id": lineage_id})

    async def observe_self(self) -> dict:
        reply = _lists(await self._call(protocol.OBSERVE_SELF, {}), "crafting_queue")
        pn = reply.get("personal_network")
        if isinstance(pn, dict):
            _lists(pn, "storage_top")
        eq = reply.get("equipment")
        if isinstance(eq, dict):  # armor / ammo are null when empty (Lua drops nil keys)
            _lists(eq, "guns", "spare_ammo")
            eq.setdefault("armor", None)
            for gun in eq["guns"]:
                gun.setdefault("ammo", None)
        return reply

    async def scan(self, radius: int, types: list[str] | None = None,
                   extra: dict | None = None) -> dict:
        args: dict[str, Any] = {"radius": radius, **(extra or {})}
        if types is not None:
            args["types"] = types
        reply = _lists(await self._call(protocol.SCAN, args), "entities", "resources")
        if reply.get("entity_counts") == []:
            reply["entity_counts"] = {}
        for k in ("trees", "rocks"):
            if isinstance(reply.get(k), dict):
                _lists(reply[k], "nearest")
        return reply

    async def act(self, kind: str, args: dict) -> str:
        """Start a command; returns its command id (GameError if the mod refuses it)."""
        command_id = uuid.uuid4().hex[:12]
        msg: dict[str, Any] = {"command_id": command_id, "kind": kind, "args": args}
        if self.display_why and self.display_why.strip().lower() != kind.lower():
            msg["why"] = self.display_why[:MAX_DISPLAY_WHY]
        await self._call(protocol.ACT, msg)
        self.current_command_id = command_id
        return command_id

    async def status(self, command_id: str) -> dict:
        return self._keep_events(await self._call(
            protocol.STATUS, {"command_id": command_id, "game_events": True}))

    async def research(self, technology: str | None = None) -> dict:
        args = {} if technology is None else {"technology": technology}
        reply = _lists(await self._call(protocol.RESEARCH, args), "queue", "available")
        tech = reply.get("technology")
        if isinstance(tech, dict):
            _lists(tech, "prerequisites", "unlocks")
        return reply

    async def entity(self, target: dict) -> dict:
        """One entity in detail: target is {unit_number} or {x, y, name}."""
        return await self._call(protocol.ENTITY, target)

    async def data(self, query: dict) -> dict:
        """A prototype: query is exactly one of {recipe | item | entity | technology: name}."""
        reply = _lists(await self._call(protocol.DATA, query), "ingredients", "products",
                       "categories", "made_in", "made_by", "fuel_categories",
                       "crafting_categories", "resource_categories", "placed_by",
                       "prerequisites", "unlocks")
        return reply

    async def production(self, args: dict) -> dict:
        """{items?, fluids?, seconds?}: per-minute flows and totals for the run's force."""
        return await self._call(protocol.PRODUCTION, args)

    async def spm(self, args: dict | None = None) -> dict:
        """{seconds?}: full science sets consumed per minute, per pack, the limiting pack, labs."""
        reply = await self._call(protocol.SPM, args or {})
        if reply.get("packs") == []:
            reply["packs"] = {}
        return reply

    async def stock(self, args: dict) -> dict:
        """{items, nearest?}: per item, where the force stores it (total, buildings, nearest)."""
        reply = await self._call(protocol.STOCK, args)
        items = reply.get("items")
        if isinstance(items, dict):
            for v in items.values():
                if isinstance(v, dict):
                    _lists(v, "nearest")
        return reply

    async def trace(self, args: dict) -> dict:
        """{item, x?, y?, radius?, depth?}: the item's supply chain backwards (ap_trace)."""
        return await self._call(protocol.TRACE, args)

    async def area_status(self, area: dict) -> dict:
        """{x1, y1, x2, y2}: the force's buildings there as alt-mode shows them."""
        reply = _lists(await self._call(protocol.AREA_STATUS, area), "problems", "runs")
        for k in ("machines", "inserters"):
            if reply.get(k) == []:
                reply[k] = {}
        for run in reply.get("runs") or []:
            items = run.get("items") if isinstance(run, dict) else None
            if isinstance(items, dict):
                for lane in ("left", "right"):
                    if items.get(lane) == []:
                        items[lane] = {}
        return reply

    async def overview(self, args: dict | None = None) -> dict:
        """{surface?}: the factory's production modules from the machine sweep's state."""
        return _lists(await self._call(protocol.OVERVIEW, args or {}), "groups")

    async def surfaces(self, args: dict | None = None) -> dict:
        """Every surface the force has buildings on: buildings, power, labs, alerts, the
        character's surface, platforms with their location (args: platforms?, start?; names:
        only {names})."""
        reply = _lists(await self._call(protocol.SURFACES, args or {}), "surfaces", "names")
        for row in reply.get("surfaces") or []:
            if isinstance(row, dict) and row.get("power") == []:
                row["power"] = {}
        return reply

    async def power(self, unit_number: int | None = None, surface: str | int | None = None) -> dict:
        """Every electric network with a pole of the force, or that pole's."""
        args: dict[str, Any] = {} if unit_number is None else {"unit_number": unit_number}
        if surface is not None:
            args["surface"] = surface
        reply = _lists(await self._call(protocol.POWER, args), "networks")
        for net in reply.get("networks") or []:
            if isinstance(net, dict) and isinstance(net.get("minute"), dict):
                _lists(net["minute"], "consumers", "producers")
        return reply

    async def supply(self, args: dict) -> dict:
        """{items?, x1, y1, x2, y2?}: produced / consumed / demanded per second per item and the
        shortest supply traced upstream."""
        reply = _lists(await self._call(protocol.SUPPLY, args), "items")
        trace = reply.get("trace")
        if isinstance(trace, dict):
            _lists(trace, "steps")
        return reply

    async def bottlenecks(self, area: dict) -> dict:
        """{x1, y1, x2, y2}: the measured limit of each machine group, belt run and inserter
        group there, and what the next unlocked tier would change."""
        return _lists(await self._call(protocol.BOTTLENECKS, area), "entries")

    async def efficiency(self, args: dict) -> dict:
        """{x1, y1, x2, y2, seconds?}: per machine group the share of time in each state over the
        last seconds, its full-speed flows, and the belts crossing the area's edge."""
        reply = _lists(await self._call(protocol.EFFICIENCY, args), "groups", "belts")
        for k in ("imports", "exports"):
            if not isinstance(reply.get(k), dict):
                reply[k] = {}
        for g in reply["groups"]:
            for k in ("states", "full_in", "full_out"):
                if not isinstance(g.get(k), dict):
                    g[k] = {}
        return reply

    async def enemies(self, args: dict) -> dict:
        """{x?, y?, radius?}: enemy units, spawners, worms and bases near a point."""
        reply = _lists(await self._call(protocol.ENEMIES, args), "units", "spawners", "worms",
                       "others", "bases")
        for b in reply["bases"]:
            if isinstance(b, dict) and b.get("worm_names") == []:
                b["worm_names"] = {}
        return reply

    async def defence_rating(self) -> dict:
        """The defence rating (ap_enemies {defence}): sites, evolution trend, polluted nests."""
        reply = _lists(await self._call(protocol.ENEMIES, {"defence": True}), "sites",
                       "nests_absorbing")
        for site in reply["sites"]:
            if isinstance(site, dict):
                _lists(site, "weapons")
        return reply

    async def trains(self, args: dict) -> dict:
        """{id?, unit_number?, station?, limit?}: the force's trains (state, station, schedule,
        cargo, fuel, speed, position) and train stops (name, limit, trains on their way)."""
        reply = _lists(await self._call(protocol.TRAINS, args), "trains", "stops")
        for t in reply["trains"]:
            if isinstance(t, dict):
                _lists(t, "locomotives")
                sched = t.get("schedule")
                if isinstance(sched, dict):
                    _lists(sched, "records")
                    for r in sched["records"]:
                        if isinstance(r, dict):
                            _lists(r, "wait")
        return reply

    # The lists of each space read (Lua sends an empty one as {}).
    SPACE_READS = {
        protocol.ROCKET_SILOS: ("silos",), protocol.LANDING_PAD: ("pads",),
        protocol.PLATFORMS: ("platforms", "locations"),
    }

    async def read(self, name: str, args: dict) -> dict:
        """Generic dispatch of the space reads (rocket_silos, platforms, landing_pad): the reply
        with its list fields as lists."""
        if name not in self.SPACE_READS:
            raise ValueError(f"unknown read {name!r}")
        reply = _lists(await self._call(name, args), *self.SPACE_READS[name])
        for p in reply.get("platforms", []):
            if isinstance(p, dict):
                sched = p.get("schedule")
                if isinstance(sched, dict):
                    _lists(sched, "records")
                    for r in sched["records"]:
                        if isinstance(r, dict):
                            _lists(r, "wait")
                if isinstance(p.get("hub"), dict):
                    _lists(p["hub"], "requests")
        for pad in reply.get("pads", []):
            if isinstance(pad, dict):
                _lists(pad, "requests")
        return reply

    async def pollution(self, radius: int | None = None) -> dict:
        args = {} if radius is None else {"radius": radius}
        return await self._call(protocol.POLLUTION, args)

    async def map(self, args: dict) -> dict:
        """The map view: ore patches, enemy bases and the force's buildings over the charted
        area (args: area or radius, types, page, resource)."""
        reply = await self._call(protocol.MAP, args)
        for key, lst in (("resources", "patches"), ("enemies", "bases")):
            if isinstance(reply.get(key), dict):
                _lists(reply[key], lst)
        return reply

    async def finished(self, recipe: str) -> dict:
        """products_finished of every machine of the force on `recipe`, and their sum."""
        return _lists(await self._call(protocol.FINISHED, {"recipe": recipe}), "machines")

    async def tiles(self, x1: int, y1: int, x2: int, y2: int, *, min_side: int = 8) -> dict:
        """The world in [x1, x2) x [y1, y2) (whole tiles) for the planning tools, from ap_tiles:
        asked in blocks of at most TILES_SIDE tiles, and a block the mod had to cut (truncated:
        it keeps each reply under its size limit) asked again in quarters, down to `min_side`.
        Merged: water / resources as rectangle lists per name (rectangles are not merged across
        blocks), obstacles per name, cliffs, entities (an entity reaching into two blocks is
        listed once), uncharted (the chunks [cx, cy] the force has not charted: unknown ground,
        never free ground; only the force's own buildings are listed there) and
        uncharted_chunks (their count). `truncated` stays true only if a smallest block was
        still cut."""
        out: dict[str, Any] = {"area": {"x1": x1, "y1": y1, "x2": x2, "y2": y2}, "water": {},
                               "resources": {}, "obstacles": {}, "cliffs": [], "entities": [],
                               "uncharted": []}
        seen: set[tuple] = set()
        cut = False

        async def block(a: int, b: int, c: int, d: int) -> None:
            nonlocal cut
            r = await self._call(protocol.TILES, {"x1": a, "y1": b, "x2": c, "y2": d})
            if r.get("truncated") and (c - a > min_side or d - b > min_side):
                mx, my = (a + c) // 2, (b + d) // 2
                for q in ((a, b, mx, my), (mx, b, c, my), (a, my, mx, d), (mx, my, c, d)):
                    if q[2] > q[0] and q[3] > q[1]:
                        await block(*q)
                return
            cut = cut or bool(r.get("truncated"))
            for ch in r.get("uncharted") or []:
                k = ("uncharted", *ch)
                if k not in seen:
                    seen.add(k)
                    out["uncharted"].append(ch)
            for key in ("water", "resources"):
                src = r.get(key)
                if isinstance(src, dict):
                    for name, lst in src.items():
                        if isinstance(lst, list):
                            out[key].setdefault(name, []).extend(lst)
            obstacles = r.get("obstacles")
            for name, lst in (obstacles.items() if isinstance(obstacles, dict) else ()):
                for xy in lst if isinstance(lst, list) else ():
                    k = ("obstacle", name, *xy)
                    if k not in seen:
                        seen.add(k)
                        out["obstacles"].setdefault(name, []).append(xy)
            for cl in r.get("cliffs") or []:
                k = ("cliff", cl.get("x"), cl.get("y"))
                if k not in seen:
                    seen.add(k)
                    out["cliffs"].append(cl)
            for e in r.get("entities") or []:
                k = (e.get("name"), e.get("x"), e.get("y"))
                if k not in seen:
                    seen.add(k)
                    out["entities"].append(e)

        for by in range(y1, y2, TILES_SIDE):
            for bx in range(x1, x2, TILES_SIDE):
                await block(bx, by, min(bx + TILES_SIDE, x2), min(by + TILES_SIDE, y2))
        if cut:
            out["truncated"] = True
        out["uncharted"].sort()
        out["uncharted_chunks"] = len(out["uncharted"])
        out["tick"] = self.last_tick
        return out

    async def world_context(self, x1: int, y1: int, x2: int, y2: int) -> dict:
        """What the force's own belts in [x1, x2) x [y1, y2) carry and its poles' networks
        (ap_world_context, asked in blocks of at most TILES_SIDE tiles), merged: belts and
        poles listed once each (by name and position), networks once per id, belts_empty
        summed; truncated when any block was cut."""
        out: dict[str, Any] = {"belts": [], "poles": [], "networks": [], "belts_empty": 0}
        seen: set[tuple] = set()
        nets: set[Any] = set()
        cut = False
        for by in range(y1, y2, TILES_SIDE):
            for bx in range(x1, x2, TILES_SIDE):
                r = await self._call(protocol.WORLD_CONTEXT, {
                    "x1": bx, "y1": by, "x2": min(bx + TILES_SIDE, x2),
                    "y2": min(by + TILES_SIDE, y2)})
                cut = cut or bool(r.get("truncated"))
                out["belts_empty"] += r.get("belts_empty") or 0
                for key in ("belts", "poles"):
                    for e in r.get(key) or []:
                        if not isinstance(e, dict):
                            continue
                        k = (key, e.get("name"), e.get("x"), e.get("y"))
                        if k not in seen:
                            seen.add(k)
                            out[key].append(e)
                for n in r.get("networks") or []:
                    if isinstance(n, dict) and n.get("network") not in nets:
                        nets.add(n.get("network"))
                        out["networks"].append(n)
        if cut:
            out["truncated"] = True
        return out

    async def can_place(self, args: dict) -> dict:
        """ap_can_place {name, direction?, positions}: the game's manual placement check at
        each position (placeable, refused, counts)."""
        return _lists(await self._call(protocol.CAN_PLACE, args), "placeable", "refused")

    async def belt_line(self, args: dict) -> dict:
        """ap_belt_line {unit_number | x, y, max_belts?}: the belt line through one belt."""
        reply = await self._call(protocol.BELT_LINE, args)
        _lists(reply, "entries", "exits", "starts", "ends")
        return reply

    async def circuit(self, args: dict) -> dict:
        """ap_circuit {unit_number}: a building's circuit settings, wires and network signals."""
        reply = self._lists_circuit(await self._call(protocol.CIRCUIT, args))
        return reply

    @staticmethod
    def _lists_circuit(reply: dict) -> dict:
        _lists(reply, "wires")
        for w in reply.get("wires") or []:
            _lists(w, "to")
        nets = reply.get("networks")
        if isinstance(nets, dict):
            for n in nets.values():
                _lists(n, "signals")
        ctl = reply.get("control")
        if isinstance(ctl, dict):
            _lists(ctl, "signals")
        return reply

    async def network(self, args: dict) -> dict:
        """ap_network {x?, y?, radius?}: the force's logistic networks (near a point, else all)
        with their robots and storage, what waits for robots and what blocks it. With
        logistics, targets or ready: the logistics read or the robot-ready verdict
        (logistics.lua)."""
        if any(args.get(k) not in (None, False) for k in ("logistics", "targets", "ready")):
            return _logistics_lists(await self._call(protocol.NETWORK, args))
        reply = _lists(await self._call(protocol.NETWORK, args), "networks")
        for n in reply["networks"]:
            _lists(n, "positions")
            if isinstance(n.get("storage"), dict):
                _lists(n["storage"], "top")
        pend = reply.get("pending")
        if isinstance(pend, dict):
            _lists(pend, "by_name", "deconstruct_by_name")
        blocked = reply.get("blocked")
        if isinstance(blocked, dict):
            for v in blocked.values():
                if isinstance(v, dict):
                    _lists(v, "sample")
        personal = reply.get("personal")
        if isinstance(personal, dict):
            _lists(personal, "storage_top")
        return reply

    async def ore_tiles(self, args: dict) -> dict:
        """ap_ore_tiles {resource, x1, y1, x2, y2}: that resource's tiles in the charted part of
        the area as run-length rows, with amounts."""
        return _lists(await self._call(protocol.ORE_TILES, args), "rows", "uncharted")

    async def dump_prototypes(self, *, max_parts: int = 100) -> dict:
        """Every part of ap_dump {what: "prototypes"}, merged: {game_version, counts, parts,
        recipes, items, entities, technologies}, each section a {name: record} map (GameData's
        input). Raises GameError(bad_reply) when the parts don't add up to the dump's counts."""
        sections = ("recipes", "items", "entities", "technologies")
        out: dict[str, Any] = {s: {} for s in sections}
        part, parts = 1, 1
        while part <= parts:
            r = await self._call(protocol.DUMP, {"what": "prototypes", "part": part})
            parts = r.get("parts") if isinstance(r.get("parts"), int) else 1
            if parts > max_parts:
                raise GameError(protocol.BAD_REPLY, f"ap_dump says {parts} parts")
            out["game_version"], out["counts"] = r.get("game_version"), r.get("counts") or {}
            for s in sections:
                recs = r.get(s)
                for rec in recs if isinstance(recs, list) else ():  # {} is an empty list
                    if isinstance(rec, dict) and isinstance(rec.get("name"), str):
                        out[s][rec["name"]] = rec
            part += 1
        for s in sections:
            if len(out[s]) != out["counts"].get(s, 0):
                raise GameError(protocol.BAD_REPLY, f"ap_dump {s}: got {len(out[s])}, the dump "
                                f"counted {out['counts'].get(s)}")
        out["parts"] = parts
        return out

    async def set_speed(self, speed: float) -> dict:
        """game.speed through ap_speed (0.25..4): {before, speed, tick}."""
        return await self._call(protocol.SPEED, {"speed": speed})

    async def save(self, name: str) -> dict:
        """game.server_save(name) through ap_save: {saved, tick, paused}. The name must start with
        protocol.SAVE_PREFIX (checked here too, before any RCON traffic); the mod refuses other
        names (bad_args) and a single-player game (not_multiplayer)."""
        if not isinstance(name, str) or not name.startswith(protocol.SAVE_PREFIX):
            raise GameError("bad_args", f"the save name must start with {protocol.SAVE_PREFIX}")
        return await self._call(protocol.SAVE, {"name": name})

    async def yield_(self, command_id: str) -> dict:
        return await self._call(protocol.YIELD, {"command_id": command_id})

    async def continue_(self, command_id: str) -> dict:
        return await self._call(protocol.CONTINUE, {"command_id": command_id})

    async def cancel(self, command_id: str) -> dict:
        return await self._call(protocol.CANCEL, {"command_id": command_id})

    # ------------------------------------------------------------------ long commands

    async def run_command(self, kind: str, args: dict, cap_s: float, *,
                          poll_interval_s: float | None = None,
                          give_up_s: float | None = None) -> dict:
        """Start a command and wait for it under the real-time cap (see wait_command).
        Never raises for game trouble: returns {"status":"error","reason":...,"detail":...}."""
        try:
            command_id = await self.act(kind, args)
        except GameError as e:
            return error_result(e.code, e.detail)
        except RconUnavailable as e:
            return error_result("game_unreachable", str(e))
        return await self.wait_command(command_id, cap_s, poll_interval_s=poll_interval_s,
                                       give_up_s=give_up_s)

    async def continue_command(self, command_id: str, cap_s: float, *,
                               poll_interval_s: float | None = None,
                               give_up_s: float | None = None) -> dict:
        """Resume a yielded command and wait for it under a fresh cap."""
        try:
            reply = await self.continue_(command_id)
        except GameError as e:
            return error_result(e.code, e.detail)
        except RconUnavailable as e:
            return error_result("game_unreachable", str(e))
        if reply.get("status") != protocol.S_RUNNING:
            return reply
        return await self.wait_command(command_id, cap_s, poll_interval_s=poll_interval_s,
                                       give_up_s=give_up_s)

    async def wait_command(self, command_id: str, cap_s: float, *,
                           poll_interval_s: float | None = None,
                           give_up_s: float | None = None) -> dict:
        """Poll ap_status every poll_interval_s until the command is no longer running.

        At cap_s, send ap_yield (the mod pauses) and return the yielded status. If the game stays
        unreachable for give_up_s (counted from the first failed poll; the RCON client's own
        backoff decides when a reconnect is actually tried), return game_unreachable. A mod
        error reply returns at once with its code. If this wait is cancelled, the command is
        yielded on the way out so the game does not run unattended.
        """
        interval = self.poll_interval_s if poll_interval_s is None else poll_interval_s
        give_up = self.give_up_s if give_up_s is None else give_up_s
        deadline = self._clock() + cap_s
        failing_since: float | None = None
        try:
            while True:
                try:
                    reply = await self.status(command_id)
                except GameError as e:
                    return error_result(e.code, e.detail)
                except RconUnavailable as e:
                    now = self._clock()
                    failing_since = now if failing_since is None else failing_since
                    if now - failing_since >= give_up:
                        return error_result("game_unreachable", str(e))
                    await asyncio.sleep(interval)
                    continue
                failing_since = None
                if reply.get("status") != protocol.S_RUNNING:
                    return reply
                remaining = deadline - self._clock()
                if remaining <= 0:
                    try:
                        return await self.yield_(command_id)
                    except GameError as e:
                        return error_result(e.code, e.detail)
                    except RconUnavailable as e:
                        return error_result("game_unreachable", str(e))
                await asyncio.sleep(min(interval, remaining))
        except asyncio.CancelledError:
            await self._yield_quietly(command_id)
            raise

    async def _yield_quietly(self, command_id: str) -> None:
        """Best-effort yield after a cancelled wait; never raises (the cancellation goes on)."""
        task = asyncio.ensure_future(self.yield_(command_id))
        try:
            await asyncio.wait_for(asyncio.shield(task), YIELD_ON_CANCEL_TIMEOUT_S)
        except BaseException:  # noqa: BLE001 - cancelled again, timed out, game gone: give up
            pass
