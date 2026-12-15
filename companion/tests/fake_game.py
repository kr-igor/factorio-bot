"""In-process stand-in for Factorio + the claude-autopilot mod, reached over real Source RCON.

Implements every command of the plan's protocol table against in-memory state. It does not
simulate the world: an action's outcome is set in advance with set_walk_outcome /
set_mine_outcome / set_craft_outcome / set_outcome(kind, ...). An outcome other than "running" ends the command at once
(the game pauses, as the mod does on the tick a command ends, unless the run was started with
pause_while_thinking false: then it runs on, as the mod's does) and advances `tick` by `ticks`;
"running" stays running until yield / cancel / take back / end, advancing `tick` by one per
ap_status call while unpaused.

Things tests look at: state, run_id, objective, paused, tick, position, inventory, entities,
acts (list of (kind, args) accepted by ap_act), commands (command_id -> dict), received (every
command line), connections_accepted, type0_packets_received. fail_next[name] = (code, detail)
makes the next ap_<name> fail with that error (any command: the observations' error path).
Game events: tests put dicts in game_events; ap_poll / ap_status with game_events = true hand them
over and clear them (with game_events_dropped when set). Research: research_queue (names),
researched (a set), available_techs (ap_research's available list). ap_entity reads `entities`
(with optional status / recipe / contents ...), ap_data `data` ((kind, name) -> fields),
ap_production `production` (name -> (produced, consumed) within the window); ap_area_status /
ap_power / ap_pollution / ap_map the canned area_status_reply / power_reply / pollution_reply /
map_reply (map_calls keeps ap_map's args), `dead` (a death state) makes ap_observe_self answer it, ap_tiles
tiles_fn(area), ap_finished the `entities` with that recipe. ap_world_context: world_context_fn(area)
(default: the `entities` with `items` (belts) or `network` (poles) in the area, and the
`networks` list), ap_can_place: refused[(x, y)] = {reason, with?} per snapped position, the rest
placeable (calls kept in can_place_calls), ap_ore_tiles: the resource `entities` of that name in
the area, as run-length rows (uncharted_chunks: chunks [cx, cy] answered as uncharted). ap_dump serves the committed
prototype snapshot (tests/data/game-2.1.25.json) in three parts, with `researched` technologies
researched and the recipes they unlock enabled (`dump_calls` counts the parts asked for). mine
by x, y and name finds the entity at exactly that position: a resource tile gives `count` of its name.

RCON as real Factorio 2.1 does it: the whole reply in one packet, and no answer to an empty type-0
packet (the srcds end-marker trick). Knobs: max_packet_body + packet_gap_s split a reply over
several packets with small gaps; late_packet_after_s sends one extra packet with the exec's id
after the reply, long after it ended.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import math
import re
import struct
from pathlib import Path
from typing import Any

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"

TYPE_RESPONSE = 0
TYPE_EXEC = 2
TYPE_AUTH_RESPONSE = 2
TYPE_AUTH = 3

PASSWORD = "test-password"
# Quiet period the tests' RCON clients use: the fake game is local and fast, so a short one keeps
# the suite quick. Split replies are sent back to back unless packet_gap_s is set.
TEST_QUIET_S = 0.005

KINDS = ("walk_to", "ride", "pave", "mine", "craft", "place", "pickup", "insert", "take", "configure",
         "set_research", "place_line", "build_plan", "wait", "mine_area", "pickup_many", "upgrade", "belt_clear",
         "service", "craft_cancel", "equip", "unequip", "set_filters", "set_splitter",
         "set_requests", "insert_modules", "insert_modules_area", "remove_modules", "wire", "set_circuit", "set_combinator", "place_ghost", "deconstruct_mark",
         "cancel_mark", "cancel_ghosts", "set_train_stop", "set_schedule", "shoot",
         "attack_base", "repair", "use_item", "grid_insert", "grid_remove", "rocket_silo",
         "platform_create", "platform_schedule", "platform_requests", "landing_pad_requests",
         "platform_build", "ride_rocket", "drop_to_planet", "blueprint_store", "blueprint_remove", "blueprint_list",
         "blueprint_place")


def _encode(req_id: int, ptype: int, body: bytes) -> bytes:
    payload = struct.pack("<ii", req_id, ptype) + body + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


class _BadArgs(Exception):
    pass


class _Error(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _drop_nulls(v: Any) -> Any:
    """The mod can't send null: helpers.table_to_json leaves out keys whose value is nil (checked
    on 2.1.25: an idle ap_poll has no run_id / objective / command). Mirror that."""
    if isinstance(v, dict):
        return {k: _drop_nulls(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_drop_nulls(x) for x in v]
    return v


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class FakeGame:
    def __init__(self, password: str = PASSWORD, *, seed: int = 123456):
        self.password = password
        self.seed = seed
        self.port: int | None = None
        # RCON behaviour knobs.
        self.max_packet_body: int | None = None  # reply bytes per packet; None: whole reply
        self.packet_gap_s = 0.0          # pause between the packets of a split reply
        self.late_packet_after_s: float | None = None  # one-shot: stray packet this long after
        self.type0_packets_received = 0  # empty end-marker packets a client sent (ignored)
        self.reply_delay_s = 0.0         # delay before answering each exec
        self.raw_reply_override: str | None = None  # one-shot: next exec replies with this text
        # one-shot per command name (e.g. "scan"): its next call fails with (code, detail)
        self.fail_next: dict[str, tuple[str, str]] = {}
        self.connections_accepted = 0
        self.received: list[str] = []
        # Game state.
        self.state = "idle"
        self.run_id: str | None = None
        self.objective: str | None = None
        self.last_ended: dict | None = None  # {run_id, reason, tick} of the last run that ended
        self.paused = False
        # the run option ap_start sent (left out: True, as the mod); pause_options: every one sent
        self.pause_while_thinking = True
        self.pause_options: list = []
        self.tick = 1000
        self.position = {"x": 0.0, "y": 0.0}
        self.health = 250.0
        self.alive = True
        self.inventory: dict[str, int] = {"wood": 0, "iron-plate": 8, "burner-mining-drill": 1}
        self.book: dict[str, dict] = {}  # the Components blueprint book (blueprint_store)
        self.entities: list[dict] = [
            # (real trees and rocks have no unit_number; scan leaves it out for them, and the
            # fake's mine finds them by it)
            {"unit_number": 101, "name": "tree-01", "type": "tree", "position": {"x": 6, "y": 2}},
            {"unit_number": 102, "name": "big-rock", "type": "simple-entity",
             "position": {"x": -10, "y": 4}},
            {"unit_number": 103, "name": "wooden-chest", "type": "container",
             "position": {"x": 3, "y": -4}},
        ]
        self.active_mods = {"base": "2.0.77", "space-age": "2.0.77", "quality": "2.0.77",
                            "elevated-rails": "2.0.77", "claude-autopilot": "0.1.0"}
        self.game_events: list[dict] = []
        self.game_events_dropped = 0
        self.research_queue: list[str] = []
        self.researched: set[str] = set()
        self.personal_network: dict | None = None  # observe_self's, when the armour has one
        self.available_techs: list[dict] = [
            {"name": "electronics", "trigger": "craft-item 10 copper-plate"},
            {"name": "steam-power", "trigger": "craft-item 50 iron-plate"}]
        self.data: dict[tuple[str, str], dict] = {
            ("recipe", "iron-gear-wheel"): {
                "seconds": 0.5, "categories": ["crafting"],
                "ingredients": [{"type": "item", "name": "iron-plate", "amount": 2}],
                "products": [{"type": "item", "name": "iron-gear-wheel", "amount": 1}],
                "enabled": True, "hand_craftable": True, "made_in": {}},
            ("entity", "pipe-to-ground"): {"type": "pipe-to-ground", "size": [1, 1],
                                           "max_underground_distance": 10, "placed_by": {}},
        }
        self.production: dict[str, tuple[float, float]] = {}  # name -> (produced, consumed)
        # surface name -> production of that surface (a surface not here reads self.production)
        self.surface_production: dict[str, dict[str, tuple[float, float]]] = {}
        self.surface_rows: list[dict] = [{"surface": "nauvis", "index": 1, "character": True,
                                          "buildings": 0, "power": {"networks": 0, "poles": 0},
                                          "labs": {"count": 0, "working": 0}, "alerts": 0}]
        self.surface_calls: list[tuple[str, dict]] = []  # (command, args) of reads with `surface`
        # Observations at scale: canned replies (as the mod sends them: empty lists as {}), and
        # ap_tiles from a function of the area (tests set it). ap_finished reads `entities`
        # (recipe, products_finished, entity_status).
        # ap_supply / ap_bottlenecks: canned replies (tests set them), supply_calls the args
        self.supply_reply: dict = {"items": []}
        self.bottlenecks_reply: dict = {"entries": []}
        # ap_network: a canned reply (tests set it), network_calls the args
        self.circuit_reply: dict = {"entity": {"name": "inserter", "unit_number": 103},
                                    "control": {}, "wires": [], "networks": {}}
        self.circuit_calls: list[dict] = []
        self.belt_line_reply: dict = {"line": {"belts": 3}, "entries": {}, "exits": {}}
        self.belt_line_calls: list[dict] = []
        self.network_reply: dict = {"networks": {}, "pending": {
            "ghosts": 0, "by_name": {}, "deconstruct": 0, "deconstruct_by_name": {}},
            "blocked": {"examined": 0}}
        self.network_calls: list[dict] = []
        self.supply_calls: list[dict] = []
        self.efficiency_reply: dict = {"groups": [], "belts": [], "imports": {}, "exports": {}}
        self.area_status_reply: dict = {
            "machines": {}, "problems": {}, "problems_total": 0, "inserters": {},
            "belts": {"runs_total": 0, "backed_up": 0, "empty": 0, "moving": 0}, "runs": {}}
        self.power_reply: dict = {"networks": {}, "networks_total": 0}
        self.pollution_reply: dict = {
            "radius": 512, "spawn": {"x": 0, "y": 0}, "chunks": 0, "total": 0,
            "polluted_chunks": 0, "polluted_sum": 0, "spawners": {"count": 0, "polluted": 0},
            "attacks": {"hits": 0, "attacked": 0, "lost": 0}}
        self.tiles_fn = lambda area: {"water": {}, "resources": {}, "obstacles": {},
                                      "cliffs": {}, "entities": {}, "entities_total": 0,
                                      "obstacles_total": 0}
        # ap_map: the canned view (as the mod sends it: empty lists as {}); map_calls keeps args
        self.map_reply: dict = {
            "from": {"x": 0, "y": 0}, "surface": "nauvis",
            "charted": {"chunks": 196, "chunk_bbox": {"left_top": {"x": -7, "y": -7},
                                                      "right_bottom": {"x": 6, "y": 6}},
                        "tile_bbox": {"left_top": {"x": -224, "y": -224},
                                      "right_bottom": {"x": 224, "y": 224}}},
            "chunks_read": 0,
            "resources": {"total": 1, "page": 1, "pages": 1, "by_name": {
                "iron-ore": {"patches": 1, "tiles": 731, "amount": 395000}},
                "patches": [{"name": "iron-ore", "tiles": 731, "amount": 395000,
                             "centre": {"x": 30.5, "y": 25.5}, "distance": 39.7,
                             "bbox": {"left_top": {"x": 10, "y": 10},
                                      "right_bottom": {"x": 50, "y": 40}}}]},
            "enemies": {"total": 0, "page": 1, "pages": 1, "bases": {}, "spawners": 0,
                        "worms": 0},
            "buildings": {"count": 0, "types_total": 0, "types": {}}}
        self.map_calls: list[dict] = []
        # facts for design: plan_check's world context, can_place, ore tiles
        self.world_context_fn = None
        self.networks: list[dict] = []
        self.refused: dict[tuple[float, float], dict] = {}
        self.can_place_calls: list[dict] = []
        self.uncharted_chunks: set[tuple[int, int]] = set()
        # the character's death (tests set it): observe_self answers the death state
        self.dead: dict | None = None
        self.saves: list[str] = []  # ap_save names
        self.player_notes: list[dict] = []  # the window's notes: {id, player, kind, text, tick, seen}
        self.lineage_id: str | None = None  # the game's lineage id (ap_setup keeps the first)
        self.dump_calls = 0
        self.multiplayer = True
        self.acts: list[tuple[str, dict]] = []
        # the panel's display-only lines: ap_act's why per command, ap_goal, ap_poll's thinking_s
        self.whys: list[str | None] = []
        self.goal: str | None = None
        self.model: str | None = None  # the panel's model line (ap_start / ap_model)
        self.model_player: str | None = None
        self.choice: dict | None = None  # the window's {model, effort} sent with Take over
        self.models: dict | None = None  # ap_models: {options, current, notice}
        self.models_calls: list[dict] = []
        self.thinking: list[int] = []
        self.objective_rates: list[dict] = []  # ap_poll's objective_rate (the progress row)
        # called with the number of finished `wait`s so far after each one's effects (tests of
        # the objective check change the factory between its windows)
        self.on_wait = None
        self.waits_done = 0
        self.commands: dict[str, dict] = {}
        self._outcomes: dict[str, dict] = {k: {"status": "finished", "reason": None, "ticks": 60,
                                               "report": None} for k in KINDS}
        self._run_ids = itertools.count(1)
        self._server: asyncio.base_events.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._late_tasks: set[asyncio.Task] = set()

    # ---------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Listen on 127.0.0.1; an ephemeral port the first time, the same port on restart."""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port or 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Stop listening (as if the game closed) and drop every connection."""
        if self._server is not None:
            self._server.close()
            self._server = None
        for task in list(self._late_tasks):
            task.cancel()
        await self.kill_connections()

    async def kill_connections(self) -> None:
        """Drop every live RCON connection; keep listening (as if a save was reloaded)."""
        writers, self._writers = list(self._writers), set()
        for w in writers:
            w.close()
        for w in writers:
            try:
                await w.wait_closed()
            except (ConnectionError, OSError):
                pass

    # ---------------------------------------------------------------- player / test controls

    def player_note(self, kind: str, text: str, player: str = "alice") -> int:
        """The player pressed Add rule / Add lesson in the window."""
        nid = len(self.player_notes) + 1
        self.player_notes.append({"id": nid, "player": player, "kind": kind, "text": text,
                                  "tick": self.tick, "seen": False})
        return nid

    def press_take_over(self, objective: str, run_id: str | None = None,
                        choice: dict | None = None) -> str:
        if self.state != "idle":
            raise AssertionError(f"press_take_over in state {self.state}")
        self.state = "requested"
        self.objective = objective
        self.last_ended = None
        self.choice = choice
        self.run_id = run_id or f"run-{next(self._run_ids)}"
        return self.run_id

    def press_take_back(self) -> None:
        """The player takes control back: interrupt any command, unpause, state take_back."""
        if self.state not in ("requested", "running"):
            raise AssertionError(f"press_take_back in state {self.state}")
        self._interrupt_live_commands("take_back")
        self.paused = False
        self.state = "take_back"

    def take_back_times_out(self) -> None:
        """No ap_poll for 300 ticks while in take_back (no companion running): the mod ends the
        run itself, reason take_back_no_companion, and ap_poll reports it as last_ended."""
        if self.state != "take_back":
            raise AssertionError(f"take_back_times_out in state {self.state}")
        self.tick += 300
        self._finish_run("take_back_no_companion")

    def _finish_run(self, reason: str) -> None:
        self._interrupt_live_commands("run_ended")
        self.last_ended = {"run_id": self.run_id, "reason": reason, "tick": self.tick}
        self.state = "idle"
        self.paused = False
        self.run_id = self.objective = None

    def set_walk_outcome(self, status: str, reason: str | None, ticks: int | None,
                         report: dict | None = None) -> None:
        self._outcomes["walk_to"] = {"status": status, "reason": reason, "ticks": ticks,
                                     "report": report}

    def set_mine_outcome(self, status: str, reason: str | None, ticks: int | None,
                         report: dict | None = None) -> None:
        self._outcomes["mine"] = {"status": status, "reason": reason, "ticks": ticks,
                                  "report": report}

    def set_craft_outcome(self, status: str, reason: str | None, ticks: int | None,
                          report: dict | None = None) -> None:
        self._outcomes["craft"] = {"status": status, "reason": reason, "ticks": ticks,
                                   "report": report}

    def set_outcome(self, kind: str, status: str, reason: str | None, ticks: int | None,
                    report: dict | None = None) -> None:
        self._outcomes[kind] = {"status": status, "reason": reason, "ticks": ticks,
                                "report": report}

    # ---------------------------------------------------------------- RCON server

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections_accepted += 1
        self._writers.add(writer)
        authed = False
        try:
            while True:
                (size,) = struct.unpack("<i", await reader.readexactly(4))
                data = await reader.readexactly(size)
                req_id, ptype = struct.unpack("<ii", data[:8])
                body = data[8:-2].decode("utf-8", errors="replace")
                if ptype == TYPE_AUTH:
                    ok = body == self.password
                    writer.write(_encode(req_id, TYPE_RESPONSE, b""))
                    writer.write(_encode(req_id if ok else -1, TYPE_AUTH_RESPONSE, b""))
                    await writer.drain()
                    if not ok:
                        break
                    authed = True
                elif not authed:
                    break
                elif ptype == TYPE_EXEC:
                    if self.reply_delay_s:
                        await asyncio.sleep(self.reply_delay_s)
                    reply = self._exec(body).encode("utf-8")
                    n = max(1, self.max_packet_body or len(reply) or 1)
                    for i in range(0, max(len(reply), 1), n):
                        if i and self.packet_gap_s:
                            await asyncio.sleep(self.packet_gap_s)
                        writer.write(_encode(req_id, TYPE_RESPONSE, reply[i:i + n]))
                        await writer.drain()
                    if self.late_packet_after_s is not None:
                        delay, self.late_packet_after_s = self.late_packet_after_s, None
                        task = asyncio.create_task(self._send_late(writer, req_id, delay))
                        self._late_tasks.add(task)
                        task.add_done_callback(self._late_tasks.discard)
                elif ptype == TYPE_RESPONSE:
                    self.type0_packets_received += 1  # Factorio does not answer these
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    @staticmethod
    async def _send_late(writer: asyncio.StreamWriter, req_id: int, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            writer.write(_encode(req_id, TYPE_RESPONSE, b"late stray text\n"))
            await writer.drain()
        except (ConnectionError, OSError, RuntimeError):
            pass

    def _exec(self, line: str) -> str:
        self.received.append(line)
        if self.raw_reply_override is not None:
            raw, self.raw_reply_override = self.raw_reply_override, None
            return raw
        head, _, rest = line.partition(" ")
        name = head.lstrip("/")
        handler = getattr(self, "_cmd_" + name[3:], None) if name.startswith("ap_") else None
        if handler is None:
            return f'Unknown command "{name}".\n'  # Factorio's plain-text answer, not JSON
        if name[3:] in self.fail_next:
            code, detail = self.fail_next.pop(name[3:])
            return json.dumps({"ok": False, "error": code, "detail": detail}) + "\n"
        try:
            args = json.loads(rest) if rest.strip() else {}
            if not isinstance(args, dict):
                raise _BadArgs("args must be a JSON object")
            reply = {"ok": True, **handler(args)}
            if args.get("game_events") is True and "game_events" not in reply \
                    and self.state == "running":  # any command asked for them (the mod's hook)
                reply = self._with_game_events(args, reply)
        except ValueError as e:
            reply = {"ok": False, "error": "bad_args", "detail": f"invalid JSON: {e}"}
        except _BadArgs as e:
            reply = {"ok": False, "error": "bad_args", "detail": str(e)}
        except _Error as e:
            reply = {"ok": False, "error": e.code, "detail": e.detail}
        return json.dumps(_drop_nulls(reply), ensure_ascii=False) + "\n"

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _str_arg(args: dict, key: str) -> str:
        v = args.get(key)
        if not isinstance(v, str) or not v:
            raise _BadArgs(f"{key} must be a non-empty string")
        return v

    def _command(self, args: dict) -> dict:
        cid = self._str_arg(args, "command_id")
        if cid not in self.commands:
            raise _Error("unknown_command_id", cid)
        return self.commands[cid]

    def _require_run(self) -> None:
        if self.state != "running":
            raise _Error("no_run", f"state is {self.state}")

    def _end_command(self, cmd: dict, status: str, reason: str | None) -> None:
        cmd["status"], cmd["reason"] = status, reason
        cmd["events"].append({"tick": self.tick, "event": status, "reason": reason})
        if self.pause_while_thinking:
            self.paused = True

    def _interrupt_live_commands(self, reason: str) -> None:
        for cmd in self.commands.values():
            if cmd["status"] in ("running", "yielded"):
                cmd["status"], cmd["reason"] = "interrupted", reason
                cmd["events"].append({"tick": self.tick, "event": "interrupted", "reason": reason})

    def _live_command(self) -> dict | None:
        for cmd in self.commands.values():
            if cmd["status"] in ("running", "yielded"):
                return cmd
        return None

    def _status_reply(self, cmd: dict) -> dict:
        return {"command_id": cmd["command_id"], "status": cmd["status"], "reason": cmd["reason"],
                "report": cmd["report"], "events": list(cmd["events"]), "tick": self.tick}

    def _with_game_events(self, args: dict, reply: dict) -> dict:
        """As the mod: only when asked; {} for an empty list (table_to_json)."""
        if args.get("game_events") is True:
            reply["game_events"] = list(self.game_events) or {}
            if self.game_events_dropped:
                reply["game_events_dropped"] = self.game_events_dropped
            self.game_events, self.game_events_dropped = [], 0
        return reply

    # ---------------------------------------------------------------- protocol commands

    def _cmd_goal(self, args: dict) -> dict:
        text = args.get("text")
        if not isinstance(text, str) or len(text.strip()) > 120:
            raise _BadArgs("text must be a string of at most 120 characters")
        if self.state == "idle":
            raise _Error("no_run", "no run")
        self.goal = text.strip() or None
        return {"goal": self.goal}

    def _cmd_poll(self, args: dict) -> dict:
        if "thinking_s" in args:
            t = args["thinking_s"]
            if not _num(t) or t < 0:
                raise _BadArgs("thinking_s must be a number of seconds, 0 or more")
            self.thinking.append(t)
        if "objective_rate" in args:
            r = args["objective_rate"]
            if not isinstance(r, dict) or not isinstance(r.get("item"), str) or \
                    not r["item"] or not _num(r.get("per_s")) or r["per_s"] <= 0 or \
                    r.get("unit") not in ("s", "min"):
                raise _BadArgs("objective_rate must be {item, per_s > 0, unit}")
            if self.state != "idle":
                self.objective_rates.append(r)
        for nid in args.get("ack_notes") or []:
            for n in self.player_notes:
                if n["id"] == nid:
                    n["seen"] = True
        live = self._live_command()
        summary = None if live is None else {"command_id": live["command_id"],
                                             "kind": live["kind"], "status": live["status"]}
        pending = [{k: n[k] for k in ("id", "player", "kind", "text", "tick")}
                   for n in self.player_notes if not n["seen"]]
        return self._with_game_events(args, {
            "state": self.state, "run_id": self.run_id, "objective": self.objective,
            "command": summary, "last_ended": self.last_ended, "paused": self.paused,
            "tick": self.tick, "notes": pending or None, "lineage_id": self.lineage_id,
            "choice": self.choice if self.state != "idle" else None,
            "models_set": True if self.models else None})

    def _cmd_model(self, args: dict) -> dict:
        if self.state == "idle":
            raise _Error("no_run", "no run")
        self.model = args.get("model")
        self.model_player = args.get("player")
        return {"model": self.model}

    def _cmd_usage(self, args: dict) -> dict:
        self.usage_calls = getattr(self, "usage_calls", []) + [json.loads(json.dumps(args))]
        return {"sessions": args.get("sessions")}

    def _cmd_models(self, args: dict) -> dict:
        if not isinstance(args.get("options"), list) or not args["options"]:
            raise _BadArgs("options must be a list of models")
        self.models = args
        self.models_calls.append(args)
        return {"count": len(args["options"])}

    def _cmd_start(self, args: dict) -> dict:
        run_id = self._str_arg(args, "run_id")
        if self.state != "requested" or run_id != self.run_id:
            raise _Error("no_run", f"no requested run {run_id} (state {self.state})")
        pause = args.get("pause_while_thinking")
        if pause is not None and not isinstance(pause, bool):
            raise _BadArgs("pause_while_thinking must be true or false")
        self.pause_options.append(pause)
        self.model = args.get("model")
        self.model_player = args.get("player")
        self.state = "running"
        self.pause_while_thinking = pause is not False
        self.paused = self.pause_while_thinking
        return {"paused": self.paused, "pause_while_thinking": self.pause_while_thinking}

    def _cmd_end(self, args: dict) -> dict:
        run_id = self._str_arg(args, "run_id")
        self._str_arg(args, "reason")
        if self.state == "idle" or run_id != self.run_id:
            raise _Error("no_run", f"no live run {run_id} (state {self.state})")
        self._finish_run(args["reason"])
        return {}

    def _cmd_setup(self, args: dict) -> dict:
        out = {"seed": self.seed,
               "map_settings": {"seed": self.seed, "width": 0, "height": 0,
                                "autoplace_controls": {}},
               "game_version": "2.0.77", "mod_version": "0.1.0",
               "active_mods": dict(self.active_mods)}
        # the game's lineage id: the first proposal is kept (a fresh map has none)
        if self.lineage_id is None and isinstance(args.get("lineage_id"), str):
            self.lineage_id = args["lineage_id"]
            out["lineage_new"] = True
        if self.lineage_id is not None:
            out["lineage_id"] = self.lineage_id
        return out

    def world_tiles(self, area: dict) -> dict:
        """ap_tiles from `entities` (tiles_fn can be set to this): the ones whose position is
        in the area, in the mod's entity format."""
        ents = []
        for e in self.entities:
            p = e.get("position") or {}
            if not (_num(p.get("x")) and _num(p.get("y"))):
                continue
            if not (area["x1"] <= p["x"] < area["x2"] and area["y1"] <= p["y"] < area["y2"]):
                continue
            if e.get("type") in ("tree", "simple-entity", "resource"):
                continue
            d = {"name": e["name"], "type": e.get("type"), "x": p["x"], "y": p["y"]}
            if e.get("direction", "north") != "north":
                d["direction"] = e["direction"]
            if e.get("recipe"):
                d["recipe"] = e["recipe"]
            ents.append(d)
        return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {},
                "entities": ents or {}, "entities_total": len(ents), "obstacles_total": 0}

    def _cmd_observe_self(self, args: dict) -> dict:
        if self.dead is not None:
            return {"alive": False, "health": 0, "position": dict(self.position),
                    "dead": json.loads(json.dumps(self.dead)), "inventory": {},
                    "crafting_queue": {}, "tick": self.tick}
        return {"position": dict(self.position), "health": self.health, "alive": self.alive,
                "inventory": {k: v for k, v in self.inventory.items() if v},
                "cursor": None, "crafting_queue": [],
                "equipment": {"armor": None, "guns": []},
                "reach": {"build": 10, "mine": 2.7, "resource": 2.7}, "tick": self.tick,
                **({"personal_network": self.personal_network} if self.personal_network
                   else {})}

    def _cmd_scan(self, args: dict) -> dict:
        """The mod's scan shape: resources as patches (simplified here: all tiles of one name are
        one patch), trees / rocks counted with the nearest 10, other entities nearest first with
        30 per type, corpses and items on the ground only when `types` asks for them."""
        radius = args.get("radius", 32)
        if not _num(radius) or radius <= 0 or radius > 64:
            raise _BadArgs("radius must be a number in (0, 64]")
        types = args.get("types")
        if types is not None and (not isinstance(types, list) or not 1 <= len(types) <= 32
                                  or not all(isinstance(t, str) and t for t in types)):
            raise _BadArgs("types must be a list of 1 to 32 entity types")
        px, py = self.position["x"], self.position["y"]

        def dist(e: dict) -> float:
            return math.hypot(e["position"]["x"] - px, e["position"]["y"] - py)

        found = sorted((e for e in self.entities if dist(e) <= radius), key=dist)
        if types is not None:
            found = [e for e in found if e["type"] in types]
        patches: dict[str, dict] = {}
        trees, rocks, entities = [], [], []
        counts: dict[str, int] = {}
        for e in found:
            d = round(dist(e), 1)
            brief = {"name": e["name"], "position": dict(e["position"]), "distance": d}
            if e["type"] == "resource":
                p = patches.setdefault(e["name"], {
                    "name": e["name"], "tiles": 0, "amount": 0,
                    "nearest": {"position": dict(e["position"]), "distance": d}})
                p["tiles"] += 1
                p["amount"] += e.get("amount", 0)
            elif e["type"] == "tree":
                trees.append(brief)
            elif e["type"] == "simple-entity":
                rocks.append(brief)
            elif types is not None or e["type"] not in ("corpse", "item-entity"):
                counts[e["type"]] = counts.get(e["type"], 0) + 1
                if counts[e["type"]] <= 30:
                    entities.append({k: v for k, v in e.items() if k != "amount"}
                                    | {"distance": d})
        reply: dict[str, Any] = {"radius": radius, "position": dict(self.position),
                                 "entities": entities, "entity_counts": counts, "tick": self.tick}
        if types is None or "resource" in types:
            reply["resources"] = list(patches.values())
        if types is None or "tree" in types:
            reply["trees"] = {"count": len(trees), "nearest": trees[:10]}
        if types is None or "simple-entity" in types:
            reply["rocks"] = {"count": len(rocks), "nearest": rocks[:10]}
        if types is not None:
            reply["types"] = types
        return reply

    def _cmd_act(self, args: dict) -> dict:
        cid = self._str_arg(args, "command_id")
        kind = self._str_arg(args, "kind")
        act_args = args.get("args")
        if not isinstance(act_args, dict):
            raise _BadArgs("args must be an object")
        self._require_run()
        if kind not in KINDS:
            raise _Error("unknown_kind", kind)
        if cid in self.commands:
            raise _BadArgs(f"command_id {cid} already used")
        live = self._live_command()
        if live is not None and live["status"] == "running":
            raise _Error("busy", f"command {live['command_id']} is running")
        if live is not None:  # a yielded command is superseded by a new one
            live["status"], live["reason"] = "interrupted", "superseded"
        self.acts.append((kind, act_args))
        self.whys.append(args.get("why"))
        outcome = self._outcomes[kind]
        cmd = {"command_id": cid, "kind": kind, "args": act_args, "status": "running",
               "reason": None, "report": outcome["report"],
               "events": [{"tick": self.tick, "event": "started"}]}
        self.commands[cid] = cmd
        self.paused = False
        if outcome["status"] != "running":
            self.tick += outcome["ticks"] or 0
            if cmd["report"] is None:
                cmd["report"] = {"ticks": outcome["ticks"]}
            if outcome["status"] == "finished":
                self._apply_effects(kind, act_args, cmd)
                self._apply_research_and_configure(kind, act_args, cmd)
                if kind == "service":
                    self._apply_service(act_args, cmd)
            self._end_command(cmd, outcome["status"], outcome["reason"])
        return {"accepted": True, "command_id": cid}

    def _apply_effects(self, kind: str, args: dict, cmd: dict) -> None:
        if kind == "walk_to" and _num(args.get("x")) and _num(args.get("y")):
            self.position = {"x": args["x"], "y": args["y"]}
            cmd["report"].setdefault("position", dict(self.position))
        elif kind == "mine":
            # by unit_number, or by x, y and name (exact position). A resource tile gives
            # `count` of its own name and stays; a tree gives 4 wood, a rock 4 stone, and goes.
            for e in self.entities:
                if "unit_number" in args:
                    if e.get("unit_number") != args["unit_number"]:
                        continue
                elif e["name"] != args.get("name") or e["position"] != {
                        "x": args.get("x"), "y": args.get("y")}:
                    continue
                if e["type"] == "resource":
                    item, n = e["name"], args.get("count", 1)
                else:
                    self.entities.remove(e)
                    item, n = ("wood" if e["type"] == "tree" else "stone"), 4
                self.inventory[item] = self.inventory.get(item, 0) + n
                cmd["report"].setdefault("gained", {item: n})
                break
        elif kind == "craft" and isinstance(args.get("recipe"), str) and \
                isinstance(args.get("count"), int):
            # no recipes here: the product is named after the recipe, one per craft
            name, n = args["recipe"], args["count"]
            self.inventory[name] = self.inventory.get(name, 0) + n
            cmd["report"].setdefault("crafted", n)
            cmd["report"].setdefault("produced", {name: n})
            cmd["report"].setdefault("queued", [{"recipe": name, "count": n,
                                                 "prerequisite": False}])
        elif kind == "place" and isinstance(args.get("item"), str):
            # the item is its own building; positions are not snapped here
            item = args["item"]
            self.inventory[item] = self.inventory.get(item, 0) - 1
            unit = max([e.get("unit_number", 0) for e in self.entities] + [100]) + 1
            pos = {"x": args.get("x"), "y": args.get("y")}
            self.entities.append({"unit_number": unit, "name": item, "type": "building",
                                  "position": pos})
            cmd["report"].setdefault("entity", {"name": item, "position": pos,
                                                "direction": args.get("direction", "north"),
                                                "unit_number": unit})
            cmd["report"].setdefault("path", "fallback")
        elif kind == "place_line" and isinstance(args.get("item"), str):
            # every tile from `from` to `to` (no snapping, no pole spacing); the character ends
            # beside the last tile. Empty lists come back as {} as from the real game.
            item, a, b = args["item"], args.get("from") or {}, args.get("to") or {}
            if not all(_num(p.get(k)) for p in (a, b) for k in ("x", "y")):
                return
            dx = (b["x"] > a["x"]) - (b["x"] < a["x"])
            dy = (b["y"] > a["y"]) - (b["y"] < a["y"])
            n = int(max(abs(b["x"] - a["x"]), abs(b["y"] - a["y"]))) + 1
            direction = args.get("direction") or {(1, 0): "east", (-1, 0): "west",
                                                  (0, 1): "south"}.get((dx, dy), "north")
            placed = []
            for i in range(n):
                unit = max([e.get("unit_number", 0) for e in self.entities] + [100]) + 1
                pos = {"x": a["x"] + dx * i, "y": a["y"] + dy * i}
                self.entities.append({"unit_number": unit, "name": item, "type": "building",
                                      "position": pos, "direction": direction})
                placed.append({"name": item, "position": pos, "direction": direction,
                               "unit_number": unit})
            self.inventory[item] = self.inventory.get(item, 0) - n
            self.position = {"x": b["x"], "y": b["y"] + 2}
            rep = cmd["report"]
            rep.setdefault("item", item)
            rep.setdefault("total", n)
            rep.setdefault("placed", placed)
            rep.setdefault("remaining", {})
            rep.setdefault("walks", {})
            rep.setdefault("walked", 0)
            rep.setdefault("path", {"player": 0, "fallback": n})
        elif kind == "place_ghost" and isinstance(args.get("name"), str):
            # a ghost entity at the position (no snapping, no checks); nothing is consumed
            unit = max([e.get("unit_number", 0) for e in self.entities] + [100]) + 1
            pos = {"x": args.get("x"), "y": args.get("y")}
            direction = args.get("direction", "north")
            self.entities.append({"unit_number": unit, "name": args["name"], "type": "entity-ghost",
                                  "position": pos, "direction": direction})
            ghost = {"name": args["name"], "position": pos, "direction": direction,
                     "unit_number": unit}
            if args.get("recipe"):
                ghost["recipe"] = args["recipe"]
            cmd["report"].setdefault("ghost", ghost)
        elif kind == "blueprint_store":
            # the Components book: label -> {origin-relative entities, lines, description, icon}
            bp = self.book.get(args["label"]) if args.get("append") else None
            if bp is None:
                bp = self.book[args["label"]] = {"entities": [], "lines": [],
                                                 "description": args.get("description"),
                                                 "icon": args.get("icon")}
            o = args["origin"]
            for e in args.get("entities") or []:
                bp["entities"].append({**e, "x": e["x"] - o["x"], "y": e["y"] - o["y"]})
            bp["lines"] += args.get("lines") or []
            cmd["report"].setdefault("label", args["label"])
            cmd["report"].setdefault("entities", len(bp["entities"]))
        elif kind == "blueprint_remove":
            gone = [k for k in self.book if k == args.get("label") or (
                args.get("prefix") and k.startswith(args["prefix"]))]
            for k in gone:
                del self.book[k]
            cmd["report"].setdefault("removed", gone)
        elif kind == "blueprint_place":
            bp = self.book.get(args.get("label"))
            placed = []
            for e in (bp or {}).get("entities", []):
                unit = max([x.get("unit_number", 0) for x in self.entities] + [100]) + 1
                pos = {"x": e["x"] + args["x"], "y": e["y"] + args["y"]}
                self.entities.append({"unit_number": unit, "name": e["name"],
                                      "type": "entity-ghost", "position": pos,
                                      "direction": e.get("direction", "north")})
                placed.append({"name": e["name"], "position": pos})
            cmd["report"].setdefault("ghost_count", len(placed))
            cmd["report"].setdefault("placed", placed)
        elif kind == "cancel_ghosts" and all(_num(args.get(k)) for k in ("x1", "y1", "x2", "y2")):
            gone = [e for e in self.entities if e["type"] == "entity-ghost" and
                    args["x1"] <= e["position"]["x"] <= args["x2"] and
                    args["y1"] <= e["position"]["y"] <= args["y2"]]
            for e in gone:
                self.entities.remove(e)
            cmd["report"].setdefault("removed", len(gone))
            cmd["report"].setdefault("by_name", {e["name"]: 1 for e in gone})
        elif kind == "build_plan" and args.get("as_ghosts") and isinstance(
                args.get("entities") or args.get("lines"), list):
            # every entity (lines count one ghost per call, their tiles are not expanded here)
            placed, by_name, need = [], {}, {}
            for i, e in enumerate(args.get("entities") or [], 1):
                unit = max([x.get("unit_number", 0) for x in self.entities] + [100]) + 1
                pos = {"x": e.get("x"), "y": e.get("y")}
                self.entities.append({"unit_number": unit, "name": e.get("name"),
                                      "type": "entity-ghost", "position": pos,
                                      "direction": e.get("direction", "north")})
                placed.append({"index": i, "name": e.get("name"), "position": pos})
                by_name[e.get("name")] = by_name.get(e.get("name"), 0) + 1
                item = e.get("item") or e.get("name")
                need[item] = need.get(item, 0) + 1
            rep = cmd["report"]
            rep.setdefault("total", len(placed))
            rep.setdefault("ghost_count", len(placed))
            rep.setdefault("by_name", by_name or {})
            rep.setdefault("need", need or {})
            rep.setdefault("placed", placed or {})
        elif kind == "build_plan" and isinstance(args.get("entities"), list):
            # every entity in list order (no snapping, no ordering, lines ignored); the items are
            # the entities' names. skip_built (default true): an entity already there (name,
            # position, direction) is skipped (its recipe set if it lacks it); partial: only
            # what the inventory covers is built. A recipe is set on what is built. Empty lists
            # come back as {} as from the real game.
            built, skipped, recipes, remaining = [], [], [], []
            for i, e in enumerate(args["entities"], 1):
                pos = {"x": e.get("x"), "y": e.get("y")}
                direction = e.get("direction", "north")
                there = next((x for x in self.entities if x.get("name") == e.get("name") and
                              x.get("position") == pos and
                              x.get("direction", "north") == direction), None)
                if there is not None and args.get("skip_built", True):
                    if e.get("recipe") and there.get("recipe") != e["recipe"]:
                        there["recipe"] = e["recipe"]
                        recipes.append({"index": i, "unit_number": there["unit_number"],
                                        "recipe": e["recipe"]})
                    else:
                        skipped.append({"index": i, "name": e.get("name"),
                                        "unit_number": there.get("unit_number")})
                    continue
                item = e.get("item") or e.get("name")
                if args.get("partial") and self.inventory.get(item, 0) <= 0:
                    remaining.append({"index": i, "name": e.get("name"), **pos})
                    continue
                unit = max([x.get("unit_number", 0) for x in self.entities] + [100]) + 1
                ent = {"unit_number": unit, "name": e.get("name"), "type": "building",
                       "position": pos, "direction": direction}
                if e.get("recipe"):
                    ent["recipe"] = e["recipe"]
                    recipes.append({"index": i, "unit_number": unit, "recipe": e["recipe"]})
                self.entities.append(ent)
                self.inventory[item] = self.inventory.get(item, 0) - 1
                built.append({"index": i, "name": e.get("name"), "position": pos,
                              "direction": direction, "unit_number": unit})
            rep = cmd["report"]
            rep.setdefault("total", len(args["entities"]))
            if skipped:
                rep.setdefault("skipped", skipped)
            if recipes:
                rep.setdefault("recipes_set", recipes)
            if remaining:
                rep.setdefault("remaining", remaining)
            rep.setdefault("built", built)
            rep.setdefault("order", [{"index": b["index"]} for b in built])
            rep.setdefault("remaining", {})
            rep.setdefault("walks", {})
            rep.setdefault("lines", {})
            rep.setdefault("walked", 0)
            rep.setdefault("path", {"player": 0, "fallback": len(built)})
        elif kind == "mine_area" and all(_num(args.get(k)) for k in ("x1", "y1", "x2", "y2")):
            # every tree / rock whose position is in the area (kinds as asked) goes: 4 wood or 4
            # stone each. Empty lists come back as {} as from the real game.
            kinds = args.get("kinds") or ["trees", "rocks"]
            types = {"tree"} if kinds == ["trees"] else {"simple-entity"} \
                if kinds == ["rocks"] else {"tree", "simple-entity"}
            mined, gained = {"trees": 0, "rocks": 0}, {}
            for e in list(self.entities):
                p = e["position"]
                if e["type"] in types and args["x1"] <= p["x"] <= args["x2"] and \
                        args["y1"] <= p["y"] <= args["y2"]:
                    self.entities.remove(e)
                    tree = e["type"] == "tree"
                    item = "wood" if tree else "stone"
                    mined["trees" if tree else "rocks"] += 1
                    gained[item] = gained.get(item, 0) + 4
                    self.inventory[item] = self.inventory.get(item, 0) + 4
            rep = cmd["report"]
            rep.setdefault("targets", mined["trees"] + mined["rocks"])
            rep.setdefault("mined", mined)
            rep.setdefault("gained", gained or {})
            rep.setdefault("remaining", {"count": 0, "nearest": {}})
            rep.setdefault("unreached", {})
            rep.setdefault("unreached_count", 0)
            rep.setdefault("gone", 0)
            rep.setdefault("walked", 0)
            rep.setdefault("uncharted_chunks", 0)
        elif kind == "pickup_many" and isinstance(args.get("unit_numbers"), list):
            picked, gained = [], {}
            for u in args["unit_numbers"]:
                e = self._entity(u)
                if e is not None:
                    self.entities.remove(e)
                    self.inventory[e["name"]] = self.inventory.get(e["name"], 0) + 1
                    gained[e["name"]] = gained.get(e["name"], 0) + 1
                    picked.append({"unit_number": u, "name": e["name"],
                                   "position": e["position"]})
            rep = cmd["report"]
            rep.setdefault("total", len(args["unit_numbers"]))
            rep.setdefault("picked", picked or {})
            rep.setdefault("gained", gained or {})
            rep.setdefault("remaining", {})
            rep.setdefault("gone", 0)
            rep.setdefault("walked", 0)
        elif kind == "pickup" and "unit_number" in args:
            for e in self.entities:
                if e.get("unit_number") == args["unit_number"]:
                    self.entities.remove(e)
                    self.inventory[e["name"]] = self.inventory.get(e["name"], 0) + 1
                    cmd["report"].setdefault("gained", {e["name"]: 1})
                    break
        elif kind == "insert" and isinstance(args.get("item"), str):
            # every building takes everything; contents are kept per building under "chest"
            e = self._entity(args.get("unit_number"))
            item, n = args["item"], min(args.get("count", 0), self.inventory.get(args["item"], 0))
            if e is not None and n > 0:
                self.inventory[item] -= n
                box = e.setdefault("contents", {}).setdefault("chest", {})
                box[item] = box.get(item, 0) + n
                cmd["report"].setdefault("moved", {item: n})
                cmd["report"].setdefault("contents", e["contents"])
        elif kind == "take":
            e = self._entity(args.get("unit_number"))
            moved: dict[str, int] = {}
            for box in (e or {}).get("contents", {}).values():
                for item in list(box):
                    if args.get("item") not in (None, item):
                        continue
                    n = min(box[item], args.get("count", box[item]))
                    box[item] -= n
                    if not box[item]:
                        del box[item]
                    self.inventory[item] = self.inventory.get(item, 0) + n
                    moved[item] = moved.get(item, 0) + n
            cmd["report"].setdefault("moved", moved)
            if e is not None:
                cmd["report"].setdefault("contents", e.get("contents", {}))

    def _apply_service(self, args: dict, cmd: dict) -> None:
        """service over a list of unit_numbers (an area: the entities whose position is in it):
        insert as the fake insert (counts, "fill" = 50, {upto} against the chest), then take as
        the fake take; keep, on_short and order are not simulated. Empty lists come back as {}
        as from the real game."""
        t = args.get("targets")
        if isinstance(t, dict):
            a = t.get("area", {})
            ents = [e for e in self.entities if "contents" in e or e.get("type") == "container"
                    if a.get("x1", 0) <= e["position"]["x"] <= a.get("x2", 0) and
                    a.get("y1", 0) <= e["position"]["y"] <= a.get("y2", 0)]
        else:
            ents = [e for u in t or [] if (e := self._entity(u)) is not None]
        moved_in: dict[str, int] = {}
        moved_out: dict[str, int] = {}
        per_target = []
        for e in ents:
            box = e.setdefault("contents", {}).setdefault("chest", {})
            moved: dict[str, int] = {}
            for item, spec in sorted((args.get("insert") or {}).items()):
                want = 50 if spec == "fill" else \
                    spec["upto"] - box.get(item, 0) if isinstance(spec, dict) else spec
                n = max(0, min(want, self.inventory.get(item, 0)))
                if n:
                    self.inventory[item] -= n
                    box[item] = box.get(item, 0) + n
                    moved[item] = moved.get(item, 0) + n
                    moved_in[item] = moved_in.get(item, 0) + n
            take = args.get("take")
            if take:
                for item in list(box):
                    if take["items"] != "all" and item not in take["items"]:
                        continue
                    n = box.pop(item)
                    self.inventory[item] = self.inventory.get(item, 0) + n
                    moved[item] = moved.get(item, 0) - n
                    moved_out[item] = moved_out.get(item, 0) + n
            per_target.append([e["unit_number"], e["name"], moved or {}])
        rep = cmd["report"]
        rep.setdefault("targets", len(ents))
        rep.setdefault("served", len(ents))
        rep.setdefault("skipped", 0)
        rep.setdefault("skipped_by", {})
        rep.setdefault("moved_in", moved_in or {})
        rep.setdefault("moved_out", moved_out or {})
        rep.setdefault("per_target", per_target or {})
        rep.setdefault("per_target_total", len(per_target))
        rep.setdefault("remaining", {})
        rep.setdefault("remaining_total", 0)
        rep.setdefault("walked", 0)
        rep.setdefault("stances", 1 if ents else 0)
        rep.setdefault("transfers", len(per_target))

    def _apply_research_and_configure(self, kind: str, args: dict, cmd: dict) -> None:
        if kind == "configure":
            e = self._entity(args.get("unit_number"))
            if e is None:
                return
            returned = {}
            if isinstance(args.get("recipe"), str) and e.get("recipe") != args["recipe"]:
                # a recipe change hands the machine's contents back
                for box in e.get("contents", {}).values():
                    for item, n in box.items():
                        returned[item] = returned.get(item, 0) + n
                        self.inventory[item] = self.inventory.get(item, 0) + n
                e["contents"] = {}
                e["recipe"] = args["recipe"]
            if args.get("rotate") in ("cw", "ccw"):
                order = ["north", "east", "south", "west"]
                i = order.index(e.get("direction", "north"))
                e["direction"] = order[(i + (1 if args["rotate"] == "cw" else -1)) % 4]
            cmd["report"].setdefault("entity", {"name": e["name"], "unit_number": e["unit_number"],
                                                "position": e["position"],
                                                "recipe": e.get("recipe"),
                                                "direction": e.get("direction", "north")})
            cmd["report"].setdefault("returned", returned)
        elif kind == "wait":
            rep = cmd["report"]
            # machines with "crafts_per_s" (tests of the objective check) craft while time passes
            for e in self.entities:
                if _num(e.get("crafts_per_s")):
                    e["_crafted"] = e.get("_crafted", 0.0) + e["crafts_per_s"] * (
                        rep.get("ticks") or 0) / 60
                    e["products_finished"] = int(e["_crafted"])
            self.waits_done += 1
            if self.on_wait is not None:
                self.on_wait(self.waits_done)
            rep.setdefault("waited", rep.get("ticks") or 0)
            rep.setdefault("condition_met", True)
            if "ticks" in args:
                rep.setdefault("wait_ticks", args["ticks"])
            else:
                rep.setdefault("until", args.get("until"))
                rep.setdefault("max_ticks", args.get("max_ticks", 36000))
        elif kind == "set_research":
            if isinstance(args.get("technology"), str):
                t = args["technology"]
                self.research_queue = [t] + [x for x in self.research_queue if x != t]
            elif isinstance(args.get("queue"), list):
                self.research_queue = list(args["queue"])
            cmd["report"].setdefault("queue", list(self.research_queue) or {})
            if self.research_queue:
                cmd["report"].setdefault("current", self.research_queue[0])

    def _entity(self, unit_number: Any) -> dict | None:
        for e in self.entities:
            if e.get("unit_number") == unit_number:
                return e
        return None

    def _cmd_status(self, args: dict) -> dict:
        cmd = self._command(args)
        if cmd["status"] == "running" and not self.paused:
            self.tick += 1
        return self._with_game_events(args, self._status_reply(cmd))

    def _cmd_research(self, args: dict) -> dict:
        """The mod's shape: empty lists arrive as {} (table_to_json)."""
        self._require_run()
        reply: dict[str, Any] = {"queue": list(self.research_queue) or {},
                                 "available": list(self.available_techs) or {},
                                 "available_total": len(self.available_techs),
                                 "researched_count": len(self.researched), "tick": self.tick}
        if self.research_queue:
            reply["current"], reply["progress"] = self.research_queue[0], 0
        tech = args.get("technology")
        if tech is not None:
            if not isinstance(tech, str) or not tech:
                raise _BadArgs("technology must be a technology name")
            reply["technology"] = {"name": tech, "researched": tech in self.researched,
                                   "enabled": True, "prerequisites": {}, "unlocks": {}}
        return reply

    def _cmd_entity(self, args: dict) -> dict:
        """ap_entity: an entity of `entities` by unit_number or by x, y and name (exact)."""
        self._require_run()
        e = None
        if "unit_number" in args:
            e = self._entity(args["unit_number"])
        else:
            for x in self.entities:
                if x["name"] == args.get("name") and x["position"] == {
                        "x": args.get("x"), "y": args.get("y")}:
                    e = x
        if e is None:
            raise _BadArgs("no such entity within 64 tiles of you")
        out = {"name": e["name"], "type": e["type"], "position": e["position"],
               "tick": self.tick, "inventories": {}}
        if "unit_number" in e:
            out["unit_number"] = e["unit_number"]
        for k in ("entity_status", "recipe", "direction", "drop_position", "burner"):
            if k in e:
                out[k] = e[k]
        for box, items in e.get("contents", {}).items():
            out["inventories"][box] = dict(items)
        return out

    def _cmd_data(self, args: dict) -> dict:
        """ap_data: entries of `data` keyed (kind, name); empty lists arrive as {}."""
        self._require_run()
        given = [k for k in ("recipe", "item", "entity", "technology") if k in args]
        if len(given) != 1:
            raise _BadArgs("give exactly one of recipe, item, entity, technology (a name)")
        kind, name = given[0], args[given[0]]
        d = self.data.get((kind, name))
        if d is None:
            raise _BadArgs(f"unknown {kind} {name}")
        return {"name": name, "kind": kind, **d, "tick": self.tick}

    spm_reply: dict = {"full_set": 0, "window_s": 600, "packs": {}, "reason": "no research is running"}

    def _cmd_spm(self, args: dict) -> dict:
        """ap_spm: `spm_reply` (a test sets it), the mod's shape."""
        self._require_run()
        sec = args.get("seconds", 300)
        if not _num(sec) or not 60 <= sec <= 600:
            raise _BadArgs("seconds must be between 60 and 600")
        return {**self.spm_reply, "tick": self.tick}

    trace_reply: dict = {}  # {item: ap_trace's reply}; a test sets it
    trace_calls: list = []

    def _cmd_trace(self, args: dict) -> dict:
        """ap_trace: `trace_reply[item]`, else a trace that finds nothing wrong (verdict ok)."""
        self._require_run()
        item = args.get("item")
        if not isinstance(item, str) or not item:
            raise _BadArgs("item must be an item or fluid name")
        self.trace_calls = [*self.trace_calls, dict(args)]
        r = self.trace_reply.get(item)
        if r is None:
            r = {"verdict": {"verdict": "ok", "item": item, "why": f"{item}: 0 making it"},
                 "tree": {"item": item, "made_by": {"machines": 0, "working": 0,
                                                    "rate_per_s_max": 0}, "case": "ok"}}
        return {"at": {"x": args.get("x", 0), "y": args.get("y", 0)},
                "radius": args.get("radius", 64), "depth": args.get("depth", 3), **r,
                "tick": self.tick}

    stock_reply: dict = {}  # {item: {total, buildings, nearest}}; a test sets it

    def _cmd_stock(self, args: dict) -> dict:
        """ap_stock: `stock_reply` per item asked (none stored: total 0, nearest {} as the mod's
        empty table)."""
        self._require_run()
        items = args.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 5:
            raise _BadArgs("items must be a list of 1 to 5 item names")
        empty = {"total": 0, "buildings": 0, "nearest": {}}
        return {"items": {n: self.stock_reply.get(n, empty) for n in items}, "tick": self.tick}

    def _cmd_production(self, args: dict) -> dict:
        """ap_production: per-minute flows from `production` ({name: (produced, consumed) in
        the window}); per minute = count / window minutes."""
        self._require_run()
        seconds = args.get("seconds", 60)
        if seconds not in (60, 600, 3600):
            raise _BadArgs("seconds must be 60, 600 or 3600")
        surface = args.get("surface") or "nauvis"
        stats = self.surface_production.get(surface, self.production)
        out: dict[str, Any] = {"seconds": seconds, "surface": surface, "tick": self.tick}
        for key in ("items", "fluids"):
            if key in args:
                out[key] = {}
                for n in args[key]:
                    p, c = stats.get(n, (0, 0))
                    out[key][n] = {"produced_per_min": p * 60 / seconds,
                                   "consumed_per_min": c * 60 / seconds,
                                   "produced": p, "consumed": c,
                                   "produced_total": p, "consumed_total": c}
        if "items" not in out and "fluids" not in out:
            raise _BadArgs("give items")
        return out

    def _area(self, args: dict, max_side: int) -> dict:
        area = {k: args.get(k) for k in ("x1", "y1", "x2", "y2")}
        if not all(_num(v) for v in area.values()):
            raise _BadArgs("give x1, y1, x2, y2")
        if area["x2"] <= area["x1"] or area["y2"] <= area["y1"]:
            raise _BadArgs("x2 must be greater than x1 and y2 greater than y1")
        if area["x2"] - area["x1"] > max_side or area["y2"] - area["y1"] > max_side:
            raise _BadArgs(f"the area is at most {max_side} tiles per side: split it")
        return area

    def _cmd_surfaces(self, args: dict) -> dict:
        """As surfaces.lua: platforms other than the character's grouped unless `platforms`,
        pages of 20 (`start`), `names`: the names only."""
        self._require_run()
        rows = json.loads(json.dumps(self.surface_rows))
        if args.get("names"):
            return {"names": [r["surface"] for r in rows], "count": len(rows), "tick": self.tick}
        listed = [r for r in rows if args.get("platforms") or not r.get("platform")
                  or r.get("character")]
        grouped = [r for r in rows if r not in listed]
        start = args.get("start", 1)
        out = {"surfaces": listed[start - 1:start + 19], "count": len(rows), "tick": self.tick}
        if grouped:
            states: dict = {}
            for r in grouped:
                st = r["platform"].get("state") or "unknown"
                states[st] = states.get(st, 0) + 1
            out["platforms"] = {"count": len(grouped), "states": states}
        if start + 19 < len(listed):
            out["next_start"] = start + 20
        return out

    def _cmd_area_status(self, args: dict) -> dict:
        self._require_run()
        if "surface" in args:
            self.surface_calls.append(("area_status", dict(args)))
        area = self._area(args, 256)
        return {"area": area, **json.loads(json.dumps(self.area_status_reply)), "tick": self.tick}

    overview_reply: dict = {"groups": {}, "groups_total": 0, "swept": False}

    def _cmd_overview(self, args: dict) -> dict:
        """ap_overview: `overview_reply` (a test sets it), the mod's shape."""
        self._require_run()
        if "surface" in args:
            self.surface_calls.append(("overview", dict(args)))
        return {**json.loads(json.dumps(self.overview_reply)), "tick": self.tick}

    def _cmd_supply(self, args: dict) -> dict:
        self._require_run()
        self.supply_calls.append(dict(args))
        return {**json.loads(json.dumps(self.supply_reply)), "tick": self.tick}

    def _cmd_belt_line(self, args: dict) -> dict:
        self._require_run()
        self.belt_line_calls.append(dict(args))
        return {**json.loads(json.dumps(self.belt_line_reply)), "tick": self.tick}

    def _cmd_circuit(self, args: dict) -> dict:
        self._require_run()
        self.circuit_calls.append(dict(args))
        return {**json.loads(json.dumps(self.circuit_reply)), "tick": self.tick}

    def _cmd_network(self, args: dict) -> dict:
        self._require_run()
        self.network_calls.append(dict(args))
        return {**json.loads(json.dumps(self.network_reply)), "tick": self.tick}

    def _cmd_bottlenecks(self, args: dict) -> dict:
        self._require_run()
        area = self._area(args, 256)
        return {"area": area, **json.loads(json.dumps(self.bottlenecks_reply)), "tick": self.tick}

    def _cmd_efficiency(self, args: dict) -> dict:
        self._require_run()
        area = self._area(args, 256)
        return {"area": area, **json.loads(json.dumps(self.efficiency_reply)), "tick": self.tick}

    def _cmd_power(self, args: dict) -> dict:
        self._require_run()
        reply = json.loads(json.dumps(self.power_reply))
        unit = args.get("unit_number")
        if unit is not None:
            nets = [n for n in reply.get("networks") or [] if n.get("pole", {}).get(
                "unit_number") == unit]
            if not nets:
                raise _BadArgs(f"no pole of yours with unit_number {unit}")
            reply["networks"], reply["networks_total"] = nets, len(nets)
        return {**reply, "tick": self.tick}

    def _cmd_enemies(self, args: dict) -> dict:
        self._require_run()
        self.enemies_calls = getattr(self, "enemies_calls", []) + [dict(args)]
        if args.get("defence"):
            reply = json.loads(json.dumps(getattr(self, "defence_reply", {
                "evolution": {"factor": 0.0, "units_pct": {"small-biter": 100}}, "bonuses": {},
                "sites": {}, "sites_total": 0, "outgunned": 0, "marginal": 0,
                "nests_absorbing": {}})))
            return {**reply, "tick": self.tick}
        reply = json.loads(json.dumps(getattr(self, "enemies_reply", {
            "units": [], "spawners": [], "worms": [], "others": [], "bases": [],
            "units_total": 0, "spawners_total": 0, "worms_total": 0,
            "evolution": {"factor": 0.0, "unit_tier": "small"}})))
        return {**reply, "tick": self.tick}

    def _cmd_trains(self, args: dict) -> dict:
        self._require_run()
        self.trains_calls = getattr(self, "trains_calls", []) + [dict(args)]
        reply = json.loads(json.dumps(getattr(self, "trains_reply", {
            "trains": [], "stops": [], "train_count": 0, "stop_count": 0, "states": {}})))
        return {**reply, "tick": self.tick}

    def _space_read(self, name: str, empty: dict, args: dict) -> dict:
        self._require_run()
        calls = getattr(self, "space_calls", {})
        calls[name] = calls.get(name, []) + [dict(args)]
        self.space_calls = calls
        reply = json.loads(json.dumps(getattr(self, "space_replies", {}).get(name, empty)))
        return {**reply, "tick": self.tick}

    def _cmd_rocket_silos(self, args: dict) -> dict:
        return self._space_read("rocket_silos", {"silos": [], "count": 0}, args)

    def _cmd_platforms(self, args: dict) -> dict:
        return self._space_read("platforms", {"platforms": [], "count": 0, "locations": []}, args)

    def _cmd_landing_pad(self, args: dict) -> dict:
        return self._space_read("landing_pad", {"pads": [], "count": 0}, args)

    def _cmd_pollution(self, args: dict) -> dict:
        self._require_run()
        radius = args.get("radius", 512)
        if not _num(radius) or not 0 < radius <= 2048:
            raise _BadArgs("radius must be a number from 1 to 2048")
        return {**json.loads(json.dumps(self.pollution_reply)), "radius": radius,
                "tick": self.tick}

    def _cmd_map(self, args: dict) -> dict:
        self._require_run()
        self.map_calls.append(dict(args))
        types = args.get("types", ["resources", "enemies", "buildings"])
        reply = json.loads(json.dumps(self.map_reply))
        for k in ("resources", "enemies", "buildings"):
            if k not in types:
                reply.pop(k, None)
        return {**reply, "tick": self.tick}

    def _cmd_tiles(self, args: dict) -> dict:
        self._require_run()
        area = self._area(args, 64)
        if not all(float(v).is_integer() for v in area.values()):
            raise _BadArgs("whole tiles")
        return {"area": area, **self.tiles_fn(area), "tick": self.tick}

    def _cmd_world_context(self, args: dict) -> dict:
        self._require_run()
        area = self._area(args, 64)
        if self.world_context_fn is not None:
            return {"area": area, **self.world_context_fn(area), "tick": self.tick}
        belts, poles, empty = [], [], 0
        for e in self.entities:
            p = e.get("position") or {}
            if not (area["x1"] <= p.get("x", 1e9) < area["x2"] and
                    area["y1"] <= p.get("y", 1e9) < area["y2"]):
                continue
            if e.get("type") in ("transport-belt", "underground-belt", "splitter"):
                if e.get("items"):
                    belts.append({"name": e["name"], "x": p["x"], "y": p["y"],
                                  "items": e["items"]})
                else:
                    empty += 1
            elif e.get("type") == "electric-pole":
                poles.append({"name": e["name"], "x": p["x"], "y": p["y"],
                              "network": e.get("network")})
        ids = {q["network"] for q in poles}
        nets = [n for n in self.networks if n.get("network") in ids]
        return {"area": area, "belts": belts or {}, "belts_total": len(belts),
                "belts_empty": empty, "poles": poles or {}, "poles_total": len(poles),
                "networks": nets or {}, "tick": self.tick}

    def _cmd_can_place(self, args: dict) -> dict:
        self._require_run()
        self.can_place_calls.append(json.loads(json.dumps(args)))
        name = args.get("name")
        if not isinstance(name, str) or not name:
            raise _BadArgs("name must be an entity name")
        pos = args.get("positions")
        if not isinstance(pos, list) or not 1 <= len(pos) <= 200:
            raise _BadArgs("positions must be a list of 1 to 200 [x, y] pairs")
        ok, refused = [], []
        counts = {"ok": 0, "refused": 0, "uncharted": 0}
        for xy in pos:
            x, y = math.floor(xy[0]) + 0.5, math.floor(xy[1]) + 0.5
            r = self.refused.get((x, y))
            if r is None:
                ok.append([x, y])
                counts["ok"] += 1
            else:
                refused.append({"x": x, "y": y, **r})
                counts["uncharted" if r["reason"] == "uncharted" else "refused"] += 1
        return {"name": name, "direction": args.get("direction", "north"), "placeable": ok or {},
                "refused": refused or {}, "counts": counts, "tick": self.tick}

    def _cmd_ore_tiles(self, args: dict) -> dict:
        self._require_run()
        area = self._area(args, 256)
        res = args.get("resource")
        rows: dict[int, list[int]] = {}
        amounts = []
        for e in self.entities:
            p = e.get("position") or {}
            if e.get("type") != "resource" or e.get("name") != res:
                continue
            tx, ty = math.floor(p["x"]), math.floor(p["y"])
            if (tx // 32, ty // 32) in self.uncharted_chunks:
                continue
            if area["x1"] <= tx < area["x2"] and area["y1"] <= ty < area["y2"]:
                rows.setdefault(ty, []).append(tx)
                amounts.append(e.get("amount", 0))
        out_rows = []
        for y in sorted(rows):
            r, xs = [y], sorted(rows[y])
            start = prev = xs[0]
            for x in xs[1:] + [None]:
                if x is not None and x == prev + 1:
                    prev = x
                    continue
                r += [start, prev - start + 1]
                if x is not None:
                    start = prev = x
            out_rows.append(r)
        n = len(amounts)
        unch = sorted(c for c in self.uncharted_chunks
                      if area["x1"] // 32 <= c[0] <= (area["x2"] - 1) // 32 and
                      area["y1"] // 32 <= c[1] <= (area["y2"] - 1) // 32)
        return {"resource": res, "area": area, "rows": out_rows or {}, "tiles": n,
                "amount": {"total": sum(amounts), "min": min(amounts, default=0),
                           "max": max(amounts, default=0),
                           "mean": round(sum(amounts) / n) if n else 0},
                "uncharted_chunks": len(unch), "uncharted": [list(c) for c in unch] or {},
                "tick": self.tick}

    def _cmd_finished(self, args: dict) -> dict:
        self._require_run()
        recipe = args.get("recipe")
        if not isinstance(recipe, str) or not recipe:
            raise _BadArgs("recipe must be a recipe name")
        machines = [{"unit_number": e["unit_number"], "name": e["name"],
                     "products_finished": e.get("products_finished", 0),
                     "status": e.get("entity_status", "working")}
                    for e in self.entities if e.get("recipe") == recipe]
        return {"recipe": recipe, "machines": machines or {}, "machines_total": len(machines),
                "sum": sum(m["products_finished"] for m in machines), "tick": self.tick}

    def _cmd_dump(self, args: dict) -> dict:
        """ap_dump {what: "prototypes", part?}: the snapshot in three parts (recipes; items and
        entities; technologies), as lists of records; the force's flags from `researched`."""
        if args.get("what") != "prototypes":
            raise _BadArgs('what must be "prototypes"')
        part = args.get("part", 1)
        if not isinstance(part, int) or not 1 <= part <= 3:
            raise _BadArgs("part must be 1 to 3")
        self.dump_calls += 1
        snap = json.loads(SNAPSHOT.read_text())
        techs = snap["technologies"]
        enabled = {r for t in self.researched if t in techs for r in techs[t]["unlocks"]}
        for t in techs.values():
            t["researched"] = t["name"] in self.researched
        for r in snap["recipes"].values():
            r["enabled"] = r["enabled"] or r["name"] in enabled
        sections = {1: ("recipes",), 2: ("items", "entities"), 3: ("technologies",)}[part]
        out: dict[str, Any] = {"what": "prototypes", "part": part, "parts": 3,
                               "game_version": snap["game_version"], "counts": snap["counts"],
                               "tick": self.tick}
        for sec in ("recipes", "items", "entities", "technologies"):
            out[sec] = list(snap[sec].values()) if sec in sections else {}
        return out

    def _cmd_speed(self, args: dict) -> dict:
        """ap_speed: game.speed, 0.25..4."""
        sp = args.get("speed")
        if not isinstance(sp, (int, float)) or not 0.25 <= sp <= 4:
            raise _BadArgs("speed must be a number from 0.25 to 4")
        before, self.speed = getattr(self, "speed", 1), sp
        return {"before": before, "speed": sp, "tick": self.tick}

    def _cmd_save(self, args: dict) -> dict:
        """ap_save: the name kept in `saves` (no file); the mod's refusals."""
        name = args.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"autopilot-[A-Za-z0-9_-]+", name):
            raise _BadArgs("the save name must start with autopilot- (letters, digits, - and _)")
        if not self.multiplayer:
            raise _Error("not_multiplayer", "game.server_save saves only a multiplayer game")
        self.saves.append(name)
        return {"saved": name, "tick": self.tick, "paused": self.paused}

    def _cmd_yield(self, args: dict) -> dict:
        cmd = self._command(args)
        if cmd["status"] == "running":
            cmd["status"] = "yielded"
            cmd["events"].append({"tick": self.tick, "event": "yielded"})
            if self.pause_while_thinking:
                self.paused = True
        return self._status_reply(cmd)

    def _cmd_continue(self, args: dict) -> dict:
        cmd = self._command(args)
        if cmd["status"] != "yielded":
            raise _BadArgs(f"command {cmd['command_id']} is {cmd['status']}, not yielded")
        self._require_run()
        cmd["status"] = "running"
        cmd["events"].append({"tick": self.tick, "event": "continued"})
        self.paused = False
        return self._status_reply(cmd)

    def _cmd_cancel(self, args: dict) -> dict:
        cmd = self._command(args)
        if cmd["status"] in ("running", "yielded"):
            self._end_command(cmd, "interrupted", "cancelled")
        return self._status_reply(cmd)
