"""The companion daemon: polls the mod, and starts, watches and ends runs.

One RCON connection is shared by the poll loop and the run's MCP server (the client serialises
single exchanges, so a tool call blocked waiting on a long command never holds it for long); the
two use separate GameClients so the poll's replies don't disturb the tools' tick bookkeeping.
The MCP server is served over streamable HTTP on 127.0.0.1 (a free port) inside this event loop,
one server per Claude session.

What each poll leads to:

- `requested`: ap_setup, Run.create, ap_start, launch Claude with the objective. A player who
  pressed Take over while the companion was down gets their run when it starts.
- `take_back` (our run): kill Claude, ap_end(run_id, "take_back"), `run_end`. This never waits on
  a tool call in flight: the MCP server runs concurrently and is torn down afterwards.
- Claude exits 0: ap_end(run_id, "claude_finished"), `run_end` with Claude's last message and
  whether it says OBJECTIVE COMPLETE / GIVING UP. A rate objective (judge.parse_objective) claimed
  complete is checked first (judge.objective_check: ap_finished at the claim and after 10 game
  minutes of `wait`; when that passes, again over a second 10-minute window starting
  Settings.objective_sustain_gap_min (20) game minutes later, both must pass; run as a task while
  polling goes on; `objective_check` timeline entries: start, one `window` per window, end):
  passed -> `run_end` claude_finished with the check; failed -> Claude's session is resumed with
  the measured rate (judge.failure_text) and the run goes on, up to MAX_FAILED_CHECKS failed
  checks (then `run_end` "objective_not_met"); incomplete (e.g. the game unreachable) ->
  claude_finished with the check marked incomplete. Take back during the check (either window or
  the gap) ends the run, the check marked incomplete.
- Claude exits non-zero: the run is suspended. The mod's run stays `running` (the game paused
  with pause_while_thinking, else running on with the character idle); `run_end` with reason "suspended", the session id and exit code; the log says how
  to resume (stop the companion, then `python -m autopilot resume <run>`). Take back still ends
  it.
- On the first successful poll after start (not in resume mode), a run the mod reports that no
  Claude of ours is playing is ended: `running` -> ap_end "companion_restarted"; `take_back` ->
  ap_end "take_back" (the player already asked). Either way a `run_end` goes to that run's
  directory if one is found. Later, a `running` run that is not ours is ended as "orphaned".
- Our run vanishing from the mod (`idle`, or another run id; e.g. a save was loaded): kill
  Claude, `run_end` "run_lost". If the idle poll's `last_ended` names our run, the mod ended it
  itself and that is the reason recorded instead (e.g. "take_back_no_companion": in take_back
  with no ap_poll for 300 ticks, the mod finishes the run on its own).
- RCON down: logged once per outage (and once when it comes back); polling continues at the
  poll interval, and the RCON client's backoff decides when a reconnect is really tried. An
  ap_end that could not be sent is retried on each poll.
- Shutdown (Ctrl-C, SIGTERM): a run with Claude playing is ended ("companion_stopped"); a
  suspended run is left as it is, for `resume`.

Long runs (longrun.py):

- Caps (setup.json `caps`, from Settings; raised with `resume --max-...`): a tool call past a cap
  returns `cap_reached` without running; on the next poll (and on every poll for the wall-time
  cap) the daemon stops Claude, saves a checkpoint and records `run_end` reason "capped" with
  the cap and the checkpoint's name. The run stays in the game, as after a crash: resume
  it with a raised cap (`python -m autopilot resume <run> --max-tool-calls N`), or Take back.
- Checkpoint saves on a game-time interval and when a technology on the objective's path is
  researched (the tools do these after a call), and at the run's end: before ap_end when Claude
  finished or the companion stops, and when a run is suspended or capped.
- Resume (`python -m autopilot resume <run>`): a run whose last `run_end` is "suspended" or
  "capped", or one with no `run_end` since its last session started (the companion itself died
  while Claude played; its session id is the last `claude_init`'s). The resume prompt names the
  cap and the checkpoint. The run's own timeline goes on: one run, a `run_resume` per session.
- Isolation: before launch, no CLAUDE.md-like file may be readable (launcher.instruction_files);
  when the init event arrives it must list only the game's tools, no skills, plugins (but Claude
  Code's built-in ones), slash commands or memory (launcher.isolation_problems). Tool calls wait
  for that verdict; a failing session gets `isolation_refused` for every call and the run is
  ended "isolation_refused" (an `isolation` timeline entry lists the problems).
- The stream's token usage feeds the run summaries; compaction events are recorded.

Claude's actual model and Claude Code version come from its stream-json init event, which arrives
after the run directory exists: they go into a `claude_init` timeline entry. setup.json holds what
is known before launch: the requested model (`model`, None = the account default), the version
from `claude --version`, and `prompt_tools_sha256`.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import logging
import socket
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import uvicorn

from autopilot import delegate, drops, judge, launcher, lessons, longrun, mistakes, perf, protocol, spm as spm_mod
from autopilot import news as news_mod, usage as usage_mod
from autopilot.config import Settings
from autopilot.game import GameClient
from autopilot.protocol import GameError
from autopilot.rcon import RconClient, RconUnavailable
from autopilot.runs import Run, lineage_adjustments_path
from autopilot.tools import build_server

MAX_PENDING_NOTES = 50  # player_note events kept for Claude's next result, at most
log = logging.getLogger(__name__)

WORK_DIR = ".work"  # <runs_dir>/.work/<run dir name>: Claude's empty working directory
MCP_CONFIG_FILE = "mcp.json"
SYSTEM_PROMPT_FILE = "system-prompt.md"
TRANSCRIPT_FILE = "transcript.jsonl"
STDERR_FILE = "claude-stderr.log"
EXECUTOR_MCP_FILE = "mcp-executor.json"
EXECUTOR_PROMPT_FILE = "system-prompt-executor.md"
EXECUTOR_TRANSCRIPT_FILE = "transcript-executor.jsonl"
EXECUTOR_STDERR_FILE = "executor-stderr.log"
SERVER_STOP_TIMEOUT_S = 3.0
USAGE_SEND_S = 30.0  # the window's token line (ap_usage) this often while a run is live
USAGE_RECORD_S = 300.0  # a timeline `usage` entry this often
PERF_EVERY_S = 60.0  # a timeline `perf` entry (the mod's tick cost, the poll's cost) this often
INIT_WAIT_S = 30.0  # a tool call waits this long for the init event's isolation verdict
RESUMABLE_ENDS = ("suspended", "capped")
# run_end reasons that save a checkpoint first (the game is still ours to save)
SAVE_AT_END = ("claude_finished", "companion_stopped", "objective_not_met")
MAX_FAILED_CHECKS = 3  # failed objective checks before the run ends "objective_not_met"
CAP_FLAGS = {"max_wall_s": "--max-wall-s", "max_tool_calls": "--max-tool-calls",
             "max_game_ticks": "--max-game-ticks"}



SUB_SESSION_CACHE_TTL = "5m"  # executor and specialists (Claude Code: CLAUDE_CODE_PROMPT_CACHE_TTL)

def _sub_prompt(run: Run, d: delegate.Delegation) -> str:
    """A sub-session's system prompt: the specialist's of its area, the look's or the
    executor's."""
    return (launcher.render_specialist_prompt(d.area, run_pauses(run)) if d.area
            else launcher.render_look_prompt(run_pauses(run)) if d.look
            else launcher.render_executor_prompt(run_pauses(run)))


def _sub_plays(run: Run, es: Settings, d: delegate.Delegation) -> tuple:
    """(model, player kind, fingerprint) of the sub-session d's starter would start: a kept
    session is resumed only with the same three (delegate.Delegation._warm_pick). The
    fingerprint covers what makes its cached prefix: the system prompt, the role's tools, tool
    search, effort and endpoint."""
    model, kind = es.player_model()
    role = f"specialist:{d.area}" if d.area else "look" if d.look else "executor"
    key = json.dumps([_sub_prompt(run, d), role, es.sub_tool_search, es.effort,
                      es.model_base_url])
    return model, kind, hashlib.sha256(key.encode("utf-8")).hexdigest()


def _places_in_play(run) -> frozenset[str]:
    """Planets and platforms the objective or the notebook names (lessons.PLACES)."""
    try:
        notes = run.notes_read()
    except Exception:
        notes = ""
    return lessons.places_of(f"{run.objective or ''}\n{notes}")

class ResumeError(Exception):
    pass


# ------------------------------------------------------------------ MCP over HTTP

class _QuietServer(uvicorn.Server):
    """uvicorn without its own SIGINT/SIGTERM handling: the daemon owns the signals."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class McpHttpServer:
    """Serves an MCPServer over streamable HTTP on 127.0.0.1:<free port> in this event loop."""

    def __init__(self, server, host: str = "127.0.0.1"):
        self.mcp = server
        self.host = host
        self.port: int | None = None
        self._uvicorn: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"

    async def start(self) -> None:
        # No idle timeout: Claude may think for a long time between calls, and the server lives
        # only as long as one Claude session anyway.
        app = self.mcp.streamable_http_app(host=self.host, session_idle_timeout=None)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, 0))
        self.port = sock.getsockname()[1]
        config = uvicorn.Config(app, log_level="warning", lifespan="on",
                                timeout_graceful_shutdown=1)
        self._uvicorn = _QuietServer(config)
        self._task = asyncio.create_task(self._uvicorn.serve(sockets=[sock]))
        while not self._uvicorn.started:
            if self._task.done():
                self._task.result()  # raises the startup error
                raise RuntimeError("MCP server stopped during startup")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        """Stop serving; requests still in flight are cancelled after a short grace."""
        if self._task is None:
            return
        self._uvicorn.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(self._task), SERVER_STOP_TIMEOUT_S)
        except asyncio.TimeoutError:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        except Exception:  # noqa: BLE001 - shutting down; nothing to do with its error
            log.exception("MCP server stopped with an error")
        self._task = None


# ------------------------------------------------------------------ runs

@dataclass
class ActiveRun:
    run: Run
    claude: launcher.ClaudeProcess | None = None
    http: McpHttpServer | None = None
    server: Any = None  # the session's FactorioServer (the panel's thinking count)
    session_id: str | None = None
    suspended: bool = False
    tool_defs_sha: str | None = None
    extra: dict = field(default_factory=dict)
    guard: longrun.RunGuard | None = None
    # None until the init event is checked; [] when it passed; the problems when it did not
    isolation: list[str] | None = None
    init_seen: asyncio.Event = field(default_factory=asyncio.Event)
    # the objective check in flight (judge.objective_check) and the exit it checks
    check: asyncio.Task | None = None
    check_exit: launcher.ExitInfo | None = None
    checks_failed: int = 0
    fresh_sessions: int = 0  # new sessions started after a flagged API error
    continues: int = 0  # exits without a verdict sent back to work so far
    give_up_reviews: int = 0  # "GIVING UP" replies sent back for review so far
    # the panel's progress target (judge.panel_rate) went with a poll this session
    rate_sent: bool = False
    # context handoff (this session): the latest context size, the notice, the reason to hand off
    context: int = 0
    handoff_noticed: bool = False
    calls_since_notice: int = 0
    handoff_reason: str | None = None  # "hard": the daemon is stopping the process
    handoffs: int = 0  # planned handoffs to a fresh session so far (the run's)
    delegation: delegate.Delegation | None = None  # the planner's `delegate` (a split run only)
    usage: usage_mod.UsageTracker | None = None  # the run's token accounting (usage.json)
    usage_sent_at: float | None = None  # monotonic: last ap_usage
    usage_recorded_at: float | None = None  # monotonic: last timeline `usage`
    spm_recorded_at: float | None = None  # monotonic: last timeline `spm`
    # the production_drop check, one for the run's sessions (planner and sub-sessions)
    drop_watch: drops.DropWatch = field(default_factory=drops.DropWatch)
    news: news_mod.Digest = field(default_factory=news_mod.Digest)  # the planner's news digest

    def reset_context(self) -> None:
        self.context, self.handoff_noticed = 0, False
        self.calls_since_notice, self.handoff_reason = 0, None

    @property
    def run_id(self) -> str:
        return self.run.run_id


HANDOFF_HARD_MARGIN = 40_000  # tokens past the handoff threshold at which the process is stopped
HANDOFF_REPEAT_CALLS = 15  # tool calls after a notice before it is repeated
ORIENT_TIMEOUT_S = 30.0  # the reads a new session's first message carries (_oriented)


def run_pauses(run: Run) -> bool:
    """The run's pause_while_thinking, as its ap_start sent it (setup.json); a run from before
    the option paused."""
    return bool(run.setup.get("pause_while_thinking", True))


def work_dir(settings: Settings, run: Run) -> Path:
    return Path(settings.runs_dir) / WORK_DIR / run.dir_name


def resume_point(run: Run) -> dict | None:
    """Where a run can be resumed from: {session_id, reason, cap?, checkpoint?}, or None.

    Resumable: the last `run_end` is "suspended" or "capped"; or there is no `run_end` after the
    last `run_start` / `run_resume` and a session was playing (the companion died under it;
    reason "companion_lost", the session id of the last `claude_init` since)."""
    entries = run.timeline_entries()
    session = None
    for e in reversed(entries):
        kind = e.get("kind")
        if kind == "run_end":
            if e.get("reason") not in RESUMABLE_ENDS or not e.get("session_id"):
                return None
            return {"session_id": e["session_id"], "reason": e["reason"],
                    "cap": e.get("cap"), "checkpoint": e.get("checkpoint")}
        if kind == "claude_init" and session is None and e.get("session_id"):
            session = e["session_id"]
        if kind in ("run_start", "run_resume"):
            if session is None:
                session = e.get("session_id") if kind == "run_resume" else None
            if session is None:
                return None
            return {"session_id": session, "reason": "companion_lost", "cap": None,
                    "checkpoint": None}
    return None


def suspended_session(run: Run) -> str | None:
    point = resume_point(run)
    return point["session_id"] if point else None


class Daemon:
    def __init__(self, settings: Settings, *, resume: str | None = None,
                 rcon: RconClient | None = None, raise_caps: dict | None = None):
        self.settings = settings
        self.rcon = rcon or RconClient(settings.rcon_host, settings.rcon_port,
                                       settings.rcon_password,
                                       quiet_s=settings.rcon_quiet_s)
        self.game = GameClient(self.rcon, poll_interval_s=settings.poll_interval_s,
                               give_up_s=settings.unreachable_give_up_s)
        self.active: ActiveRun | None = None
        self.resume_run: Run | None = None
        self.resume_from: dict | None = None
        if resume is not None:
            self.resume_run = Run.open(settings.runs_dir, resume)
            self.resume_from = resume_point(self.resume_run)
            if self.resume_from is None:
                raise ResumeError(f"run {self.resume_run.dir_name} was not suspended or capped "
                                  "(its last run_end is neither, or no session was playing it); "
                                  "nothing to resume")
            self._apply_caps(self.resume_run, raise_caps or {})
        self._startup_done = False
        self._unreachable = False
        self._pending_end: tuple[str, str] | None = None  # (run_id, reason) ap_end to retry
        self._claude_version: str | None = None
        self._claude_version_known = False
        self._tool_defs: dict[str, list[dict]] = {}
        # the poll's own cost, and when the last timeline `perf` entry was written (_perf_due)
        self._poll_stats = perf.Stats()
        self._perf_at: float | None = None
        # ids of the player's notes written down, sent back with the next poll (ack_notes)
        self._ack_notes: list[int] = []
        self._models_unsupported = False  # the game's mod has no ap_models: not asked again
        self._models_sent = False       # send the current companion's choices once on connect/reconnect

    def _apply_caps(self, run: Run, new: dict) -> None:
        """Raise (or set, or clear with 0) the run's caps for its resume; refuse a resume that
        would stop at once on the cap it stopped at."""
        caps = longrun.run_caps(run)
        changed = {k: (v or None) for k, v in new.items() if k in longrun.CAP_KEYS}
        caps.update(changed)
        cap = (self.resume_from or {}).get("cap") or {}
        key = cap.get("cap")
        if self.resume_from and self.resume_from["reason"] == "capped" and key in caps:
            limit, used = caps.get(key), cap.get("used")
            if limit is not None and used is not None and used >= limit:
                raise ResumeError(
                    f"run {run.dir_name} stopped at its {key} cap ({used} of {cap.get('limit')}); "
                    f"resume it with a higher cap: {CAP_FLAGS[key]} N (N > {used}), or 0 for none")
        if changed:
            run.update_setup(caps=caps)

    # -------------------------------------------------------------- main loop

    async def run_forever(self) -> None:
        log.info("companion polling %s:%d every %.2fs", self.settings.rcon_host,
                 self.settings.rcon_port, self.settings.poll_interval_s)
        try:
            while True:
                await self.step()
                await asyncio.sleep(self.settings.poll_interval_s)
        finally:
            await self.shutdown()

    async def step(self) -> None:
        """One poll and whatever it leads to."""
        a = self.active
        if a is not None and not a.suspended and a.isolation:
            await self._end_run(a, "isolation_refused", problems=a.isolation)
        elif a is not None and not a.suspended and a.claude is not None and a.guard is not None \
                and (a.guard.cap_hit or a.guard.check_wall()):
            await self._cap_run(a)
        elif a is not None and a.claude is not None and a.claude.done:
            await self._claude_exited()
        rate = self._objective_rate(a)
        try:
            t_poll = time.perf_counter()
            acking = list(self._ack_notes)
            reply = await self.game.poll(thinking_s=self._thinking(a), objective_rate=rate,
                                         ack_notes=acking)
            self._ack_notes = [i for i in self._ack_notes if i not in acking]
            self._poll_stats.add((time.perf_counter() - t_poll) * 1000)
            if rate is not None:
                a.rate_sent = True
        except RconUnavailable as e:
            if not self._unreachable:
                log.warning("game unreachable: %s (still polling; logged once per outage)", e)
                self._unreachable = True
            return
        except GameError as e:
            log.error("ap_poll failed: %s", e)
            if rate is not None:  # (a mod that refuses it: the panel goes without, polls go on)
                a.rate_sent = True
            return
        if self._unreachable:
            log.info("game reachable again")
            self._unreachable = False
            self._models_sent = False
        await self._perf_due(a)
        await self._usage_due(a)
        await self._spm_due(a)
        await self._send_models(reply)
        self._player_notes(a, reply)
        if self._pending_end and not await self._retry_pending_end(reply):
            return
        state, run_id = reply.get("state"), reply.get("run_id")
        if not self._startup_done:
            self._startup_done = True
            if self.resume_run is not None:
                await self._resume(state, run_id, reply.get("tick"))
                return
            if await self._end_stale(state, run_id):
                return
        await self._handle(state, run_id, reply)

    def _player_notes(self, a: ActiveRun | None, reply: dict) -> None:
        """The notes the player typed into the game's window (ap_poll's `notes`): each goes into
        this game's adjustments (source "player"), is delivered to the live session as a
        `player_note` game event on its next tool result, and is acked with the next poll. The
        game is the live run's, else the lineage the game reports (the loaded save's); with
        neither (a fresh map no run has set up yet) the notes are held: not acked, so the mod
        keeps them and the next poll brings them again."""
        notes = reply.get("notes")
        if not isinstance(notes, list) or not notes:
            return
        path = a.run.adjustments_path if a is not None else \
            lineage_adjustments_path(self.settings.runs_dir, reply.get("lineage_id"))
        if path is None:
            return
        for n in notes:
            nid = n.get("id") if isinstance(n, dict) else None
            if isinstance(nid, bool) or not isinstance(nid, int) or nid in self._ack_notes:
                continue
            kind, text, tick = n.get("kind"), n.get("text"), n.get("tick")
            try:
                lessons.append_player(path, kind, text, tick)
            except lessons.LessonError as e:
                if e.code != "duplicate_lesson":
                    log.warning("player note %s not recorded: %s", nid, e.message)
            else:
                if a is not None and not a.suspended and a.server is not None:
                    pending = a.server.game.pending_events
                    if len(pending) < MAX_PENDING_NOTES:
                        pending.append({"event": "player_note", "kind": kind, "text": text,
                                        "tick": tick})
            self._ack_notes.append(nid)

    async def _perf_due(self, a: ActiveRun | None) -> None:
        """Every PERF_EVERY_S of wall time while a run is live: a timeline `perf` entry with the
        mod's own per-tick and event-handler cost since the last one (ap_perf, reset on read)
        and the daemon's poll cost (count, average and longest ms). The first call only resets
        the mod's counters. Never fails the poll."""
        now = time.monotonic()
        if a is None or a.suspended:
            self._perf_at = None
            return
        if self._perf_at is not None and now - self._perf_at < PERF_EVERY_S:
            return
        first = self._perf_at is None
        self._perf_at = now
        try:
            reply = await protocol.call(self.rcon, "perf", {"reset": True})
        except (GameError, RconUnavailable) as e:
            log.debug("ap_perf failed: %s", e)
            return
        if first:
            self._poll_stats.take()
            return
        a.run.timeline.record("perf", mod=perf.mod_perf(reply), poll=self._poll_stats.take())

    async def _send_usage(self, a: ActiveRun) -> None:
        """ap_usage: the window's token line (display only). Never fails the poll."""
        if a.usage is None:
            return
        a.usage.save()
        try:
            await self.game.usage(a.usage.window_payload())
        except (GameError, RconUnavailable) as e:
            log.debug("ap_usage failed: %s", e)

    async def _spm_due(self, a: ActiveRun | None) -> None:
        """While a run is live: a timeline `spm` entry every SPM_RECORD_S of wall time (the first
        a full period after the session starts): full sets per minute, per pack, the limiting
        pack (spm.py). Never fails the poll."""
        if a is None or a.suspended:
            return
        now = time.monotonic()
        if a.spm_recorded_at is None:
            a.spm_recorded_at = now
            return
        if now - a.spm_recorded_at < spm_mod.SPM_RECORD_S:
            return
        a.spm_recorded_at = now
        try:
            reply = await self.game.spm({})
        except (GameError, RconUnavailable) as e:
            log.debug("ap_spm failed: %s", e)
            return
        a.run.timeline.record("spm", **spm_mod.entry_fields(reply))

    async def _usage_due(self, a: ActiveRun | None) -> None:
        """While a run is live: ap_usage every USAGE_SEND_S of wall time (the first poll after
        a session starts sends at once) and a timeline `usage` entry every USAGE_RECORD_S."""
        if a is None or a.suspended or a.usage is None:
            return
        now = time.monotonic()
        if a.usage_recorded_at is None:
            a.usage_recorded_at = now
        elif now - a.usage_recorded_at >= USAGE_RECORD_S:
            a.usage_recorded_at = now
            a.run.timeline.record("usage", **a.usage.timeline_fields())
        if a.usage_sent_at is None or now - a.usage_sent_at >= USAGE_SEND_S:
            a.usage_sent_at = now
            await self._send_usage(a)

    @staticmethod
    def _thinking(a: ActiveRun | None) -> int | None:
        """The panel's thinking seconds to send with this poll (display only): while Claude
        plays and no action runs, one figure per tools.THINKING_STEP_S step; else None."""
        if a is None or a.suspended or a.server is None or a.claude is None or a.claude.done:
            return None
        return a.server.thinking_report()

    @staticmethod
    def _objective_rate(a: ActiveRun | None) -> dict | None:
        """The panel's progress target to send with this poll (display only): the run's rate
        objective as the objective check reads it (judge.panel_rate), once per session (after
        ap_start, which clears the mod's); else None."""
        if a is None or a.suspended or a.server is None or a.rate_sent:
            return None
        rate = judge.panel_rate(a.run.objective)
        if rate is None:
            a.rate_sent = True  # nothing to send for this objective
        return rate

    async def _handle(self, state: str, run_id: str | None, reply: dict) -> None:
        a = self.active
        if a is not None:
            if state == protocol.TAKE_BACK and run_id == a.run_id:
                await self._end_run(a, "take_back")
                return
            if state == protocol.RUNNING and run_id == a.run_id and a.check is not None:
                if a.check.done():
                    await self._check_done(a)
                return
            if state not in (protocol.RUNNING, protocol.TAKE_BACK) or run_id != a.run_id:
                last = reply.get("last_ended")
                if (state == protocol.IDLE and isinstance(last, dict)
                        and last.get("run_id") == a.run_id and last.get("reason")):
                    log.warning("run %s was ended by the game: %s", a.run.dir_name,
                                last["reason"])
                    await self._end_run(a, str(last["reason"]), send_end=False)
                    return
                log.warning("run %s is gone from the game (state %s, run %s); ending it",
                            a.run.dir_name, state, run_id)
                await self._end_run(a, "run_lost", send_end=False)
                # fall through: the game may be showing a new request
            else:
                return
        if state == protocol.REQUESTED and run_id:
            choice = reply.get("choice")
            await self._start_run(run_id, reply.get("objective") or "", reply.get("tick"),
                                  choice if isinstance(choice, dict) else None)
        elif state in (protocol.RUNNING, protocol.TAKE_BACK) and run_id:
            reason = "take_back" if state == protocol.TAKE_BACK else "orphaned"
            log.warning("ending run %s that no player of ours is playing (%s)", run_id, reason)
            await self._send_end(run_id, reason)

    # -------------------------------------------------------------- startup

    async def _end_stale(self, state: str, run_id: str | None) -> bool:
        """On startup: end a run the mod reports as live (no Claude of ours can be playing it)."""
        if state not in (protocol.RUNNING, protocol.TAKE_BACK) or not run_id:
            return False
        reason = "companion_restarted" if state == protocol.RUNNING else "take_back"
        log.warning("game has run %s in state %s from before this companion started; ending it "
                    "(%s)", run_id, state, reason)
        try:
            run = Run.open(self.settings.runs_dir, run_id)
        except (FileNotFoundError, ValueError, OSError):
            run = None
        if run is not None:
            run.timeline.record("run_end", reason=reason, session_id=None)
        await self._send_end(run_id, reason)
        return True

    async def _resume(self, state: str, run_id: str | None, tick: int | None) -> None:
        run = self.resume_run
        point = self.resume_from
        assert run is not None and point is not None
        if state != protocol.RUNNING or run_id != run.run_id:
            raise ResumeError(
                f"cannot resume {run.dir_name}: the game reports state {state!r} with run "
                f"{run_id!r}, not the suspended run {run.run_id!r} (the run is resumable only "
                "while the game still has it)")
        session = point["session_id"]
        log.info("resuming run %s (session %s, after %s)", run.dir_name, session,
                 point["reason"])
        active = ActiveRun(run)
        self.active = active
        await self._launch(active, resume_session=session, tick=tick, resume_from=point)

    # -------------------------------------------------------------- starting a run

    async def _send_models(self, reply: dict, notice: str | None = None) -> None:
        """The window's Model / Effort options (config.Settings.choices), sent once on connect or
        reconnect, whenever the game has none (ap_poll's `models_set`), and with a refusal notice."""
        if self._models_unsupported or (self._models_sent and reply.get("models_set") and notice is None):
            return
        try:
            await self.game.models(self.settings.choices(), self.settings.current_choice(), notice)
            self._models_sent = True
        except GameError as e:
            log.warning("ap_models failed: %s; the window keeps no model list", e)
            self._models_unsupported = True
        except RconUnavailable:
            pass

    def _run_settings(self, run: Run) -> Settings:
        """The settings this run plays with: the env defaults with the model, effort, player and
        pause while thinking the window chose at Take over (kept in setup.json, so a resume, a handoff and a continue
        play with the same); a run without them uses the defaults."""
        st = run.setup
        if "player" not in st:
            return self.settings
        return replace(self.settings, player=st["player"], effort=st.get("effort"),
                       pause_while_thinking=run_pauses(run),
                       claude_model=st.get("claude_model", self.settings.claude_model),
                       player_model_id=st.get("player_model_id"),
                       executor_player=st.get("executor_player"),
                       executor_model_id=st.get("executor_model_id"),
                       executor_effort=st.get("executor_effort"))

    async def _refuse_choice(self, run_id: str, why: str) -> None:
        log.warning("run %s: take-over refused: %s", run_id, why)
        try:
            await self.game.models(self.settings.choices(), self.settings.current_choice(), why)
            await self.game.end(run_id, "model_refused")
        except (GameError, RconUnavailable) as e:
            log.error("could not refuse take-over %s: %s", run_id, e)

    async def _start_run(self, run_id: str, objective: str, tick: int | None = None,
                         choice: dict | None = None) -> None:
        rs, why = self.settings.for_choice(choice)
        if rs is None:
            await self._refuse_choice(run_id, why or "Unknown model.")
            return
        try:
            # the game's lineage id: kept by the game once set (its saves carry it); a fresh
            # map takes this random proposal (Claude's stored plans are keyed by it)
            setup = await self.game.setup(lineage_id=uuid.uuid4().hex)
        except (GameError, RconUnavailable) as e:
            log.error("ap_setup failed for run %s: %s; will retry", run_id, e)
            return
        setup = {k: v for k, v in setup.items() if k != "ok"}
        pause = rs.pause_while_thinking  # the window's choice, else the env default
        ex = rs.executor_settings()
        prompt = launcher.render_system_prompt(objective, pause_while_thinking=pause,
                                               split=ex is not None,
                                               specialists=tuple(rs.specialists),
                                               specialist_auto=rs.specialist_auto,
                                               lean=ex is not None and rs.planner_lean,
                                               look=rs.planner_look and (
                                                   ex is not None or bool(rs.specialists)))
        model, kind = rs.player_model()
        ex_model, ex_kind = ex.player_model() if ex is not None else (None, None)
        meta = {"model": model, "player": kind, "effort": rs.effort,
                "claude_model": rs.claude_model, "player_model_id": rs.player_model_id,
                "executor": {"model": ex_model, "player": ex_kind, "effort": ex.effort}
                if ex is not None else None,
                "executor_player": rs.executor_player,
                "executor_model_id": rs.executor_model_id,
                "executor_effort": rs.executor_effort,
                "claude_code_version": await self._get_claude_version(),
                "prompt_tools_sha256": launcher.prompt_tools_sha256(
                    prompt, await self._tool_definitions(ex is not None)),
                "caps": longrun.caps_from_settings(self.settings),
                "start_tick": setup.get("tick", tick),
                "checkpoint_game_min": self.settings.checkpoint_game_min,
                "checkpoint_techs": list(self.settings.checkpoint_techs),
                "pause_while_thinking": pause,
                "set_game_speed": self.settings.game_speed}
        run = Run.create(self.settings.runs_dir, run_id, objective, setup, meta)
        log.info("run %s: objective %r", run.dir_name, objective)
        try:
            await self.game.start(run_id, pause_while_thinking=pause, model=model, player=kind)
        except (GameError, RconUnavailable) as e:
            log.error("ap_start failed for run %s: %s", run_id, e)
            run.timeline.record("run_end", reason="start_failed", error=str(e), session_id=None)
            return
        if self.settings.game_speed is not None:
            try:
                sp = await self.game.set_speed(self.settings.game_speed)
                log.info("run %s: game speed %s (was %s)", run.dir_name, sp.get("speed"),
                         sp.get("before"))
            except (GameError, RconUnavailable) as e:
                log.error("ap_speed failed for run %s: %s", run.dir_name, e)
        active = ActiveRun(run)
        self.active = active
        await self._launch(active, resume_session=None, tick=setup.get("tick", tick))

    async def _launch(self, a: ActiveRun, resume_session: str | None, *, tick: int | None = None,
                      resume_from: dict | None = None, first_text: str | None = None) -> None:
        run, s = a.run, self._run_settings(a.run)
        exec_settings = s.executor_settings()
        prompt = launcher.render_system_prompt(run.objective,
                                               pause_while_thinking=run_pauses(run),
                                               split=exec_settings is not None,
                                               specialists=tuple(s.specialists),
                                               specialist_auto=s.specialist_auto,
                                               lean=exec_settings is not None
                                               and s.planner_lean,
                                               look=s.planner_look and (
                                                   exec_settings is not None
                                                   or bool(s.specialists)))
        prompt_path = run.dir / SYSTEM_PROMPT_FILE
        prompt_path.write_text(prompt, encoding="utf-8")
        cwd = work_dir(s, run)
        cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(cwd.iterdir()):
            log.warning("the player's working dir %s is not empty", cwd)
        found = launcher.instruction_files(cwd, s.claude_config_dir)
        if found:
            problems = [f"instruction files Claude Code could read: {', '.join(found)}"]
            log.error("run %s refused: %s", run.dir_name, problems[0])
            run.timeline.record("isolation", ok=False, stage="launch", problems=problems)
            await self._end_run(a, "isolation_refused", problems=problems)
            return
        a.guard = longrun.RunGuard(run, s, tick=tick)
        if a.usage is None:  # the run's totals so far are in usage.json (a resume carries on)
            a.usage = usage_mod.UsageTracker(run.dir / usage_mod.USAGE_FILE,
                                             default_model=s.player_model()[0])
        a.usage.begin_process()
        a.usage_sent_at = None  # the window shows this session's tokens at the next poll
        a.reset_context()
        tools_game = GameClient(self.rcon, poll_interval_s=s.poll_interval_s,
                                give_up_s=s.unreachable_give_up_s, observation_events=True)
        warm: dict = {}
        if a.delegation is not None:  # a new planner session: no executor outlives its caller
            await a.delegation.abort("stopped")
            warm = a.delegation.warm  # the sessions that ended normally stay warm
        a.delegation = None
        if exec_settings is not None or s.specialists:

            def sub_settings(d: delegate.Delegation) -> Settings:
                return s.specialist_settings(d.area) if d.area or d.look else exec_settings

            a.delegation = delegate.Delegation(
                timeline=run.timeline, game=tools_game, yield_s=s.delegate_yield_s,
                continue_s=s.delegate_continue_s,
                grace_s=s.delegate_grace_s, min_calls=s.delegate_min_calls,
                executor=exec_settings is not None,
                warm_s=s.warm_s, warm_max_context=s.warm_max_context,
                warm_max_reuses=s.warm_max_reuses,
                plays=lambda d: _sub_plays(run, sub_settings(d), d),
                starter=lambda d, brief: self._start_executor(
                    a, sub_settings(d), tools_game, d, brief))
            a.delegation.warm = warm
        server = build_server(tools_game, run, s, guard=a.guard,
                              gate=lambda: self._isolation_gate(a),
                              context_notice=lambda: self._context_notice(a),
                              delegation=a.delegation, drop_watch=a.drop_watch,
                              news_digest=a.news)
        a.http = McpHttpServer(server)
        a.server = server
        if resume_session is not None or resume_from is not None:  # a resumed run: the mod's model line, as ap_start sent it
            try:
                model, kind = s.player_model()
                await self.game.set_model(model, kind)
            except (GameError, RconUnavailable) as e:
                log.warning("run %s: could not show the model on the panel: %s", run.dir_name, e)
        goal = run.goal_read()
        if goal:  # the panel's goal line, as Claude last set it in this game (display only)
            try:
                await self.game.goal(goal)
            except (GameError, RconUnavailable) as e:
                log.warning("run %s: could not show the goal on the panel: %s", run.dir_name, e)
        try:
            await a.http.start()
            config_path = run.dir / MCP_CONFIG_FILE
            config_path.write_text(json.dumps(launcher.mcp_config(a.http.url), indent=2) + "\n",
                                   encoding="utf-8")
            if resume_session:
                sha = launcher.prompt_tools_sha256(
                    prompt, await self._tool_definitions(exec_settings is not None))
                changed = sha != run.setup.get("prompt_tools_sha256")
                if changed:
                    log.warning("run %s: system prompt or tools changed since the run started",
                                run.dir_name)
                point = resume_from or {}
                run.timeline.record("run_resume", session_id=resume_session,
                                    prompt_tools_sha256=sha, prompt_tools_changed=changed,
                                    after=point.get("reason"), caps=longrun.run_caps(run),
                                    usage=a.guard.usage())
            resume_text = launcher.resume_prompt(**{k: (resume_from or {}).get(k) for k in
                                                    ("reason", "cap", "checkpoint", "check", "text")})
            if resume_session:
                resume_text = await self._oriented(a, server, resume_text)
            elif first_text:
                first_text = await self._oriented(a, server, first_text)
            argv = launcher.claude_argv(s, config_path, prompt_path, run.objective,
                                        resume_session, resume_text,
                                        lessons.prompt_section(
                                            s.lessons_file or lessons.repo_file(),
                                            run.adjustments_path, "planner",
                                            _places_in_play(run))
                                        + mistakes.prompt_section(run.timeline.path),
                                        first_text=first_text,
                                        tool_search=s.planner_tool_search)
            env = launcher.claude_env(s)
            if s.planner_tool_search:
                env["ENABLE_TOOL_SEARCH"] = "true"
            a.claude = await launcher.ClaudeProcess.start(
                argv, env, cwd, run.dir / TRANSCRIPT_FILE,
                stderr_path=run.dir / STDERR_FILE,
                on_event=lambda event: self._on_claude_event(a, event))
        except Exception as e:  # noqa: BLE001 - Claude can't be started: end the run cleanly
            log.error("run %s: could not start the player: %s", run.dir_name, e)
            run.timeline.record("error", where="launch", message=f"{type(e).__name__}: {e}")
            await self._end_run(a, "launch_failed")
            return
        a.session_id = resume_session
        log.info("run %s: %s playing; run dir %s", run.dir_name, s.player_model()[0] or s.player, run.dir)

    async def _oriented(self, a: ActiveRun, server: Any, text: str) -> str:
        """A handoff or resume prompt with the state the session would read first (notebook,
        character, spm, research, factory overview: tools.FactorioServer.orientation), when the
        prompt asks for those reads; the prompt as it is if the reads fail or take too long."""
        if launcher.READ_AND_OBSERVE not in text:
            return text
        t0 = time.monotonic()
        try:
            status = await asyncio.wait_for(server.orientation(), ORIENT_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - the session reads them itself, as before
            log.warning("run %s: no orientation for the new session: %s", a.run.dir_name, e)
            a.run.timeline.record("orientation", ok=False, error=f"{type(e).__name__}: {e}")
            return text
        a.run.timeline.record("orientation", ok=True, chars=len(status),
                              duration_s=round(time.monotonic() - t0, 3))
        return launcher.oriented(text, status)

    async def _start_executor(self, a: ActiveRun, es: Settings, game: GameClient,
                              d: delegate.Delegation, brief: str) -> delegate.ExecutorSession:
        """One executor session for a `delegate` call: its own MCP server (the restricted
        executor tools on the planner's game client, run and guard; its tool calls marked
        `agent: executor`), its own prompt, a fresh process of the executor's player kind."""
        run = a.run
        agent = f"specialist:{d.area}" if d.area else "look" if d.look else "executor"
        tag = f"specialist-{d.area}" if d.area else "look" if d.look else "executor"  # files
        ex_run = copy.copy(run)
        module = d.module if d.area else None  # a supply module's session (modules.py)
        ex_run.timeline = run.timeline.tagged(agent=agent, **(
            {"module": module.name} if module is not None else {}))
        model, kind = es.player_model()
        session = delegate.ExecutorSession(process=None, stop=None,  # type: ignore[arg-type]
                                           model=model, player=kind)
        verdict: list[str] | None = None
        init_seen = asyncio.Event()

        async def gate() -> str | None:
            if verdict is None:
                try:
                    await asyncio.wait_for(init_seen.wait(), INIT_WAIT_S)
                except asyncio.TimeoutError:
                    return f"no init event from the executor within {INIT_WAIT_S:g} s"
            return "; ".join(verdict) if verdict else None

        def notice() -> str | None:
            limit = (es.specialist_context_tokens if d.area
                     else delegate.LOOK_CONTEXT_TOKENS if d.look
                     else es.executor_context_tokens)
            if limit and session.context >= limit:
                return "your context is nearly full: reply with your report now and stop"
            return None

        server = build_server(game, ex_run, es, guard=a.guard, gate=gate, context_notice=notice,
                              role="specialist" if d.area else "look" if d.look else "executor",
                              delegation=d,
                              area=d.area, module=module, drop_watch=a.drop_watch,
                              news_digest=a.news)
        http = McpHttpServer(server)

        tracker = a.usage.fork(agent, model) if a.usage is not None else None
        if tracker is not None:
            tracker.begin_process()

        def on_event(event: dict) -> None:
            nonlocal verdict
            if tracker is not None:  # priced by the executor's own model, by message id
                tracker.on_event(event)
            etype = event.get("type")
            if etype == "system" and event.get("subtype") == "init":
                problems = launcher.isolation_problems(event)
                sid = event.get("session_id")
                if isinstance(sid, str) and sid:
                    session.session_id = sid
                run.timeline.record("delegation", stage="init", n=d.n, ok=not problems,
                                    problems=problems, model=event.get("model"),
                                    session_id=sid,
                                    tools=len(event.get("tools") or []))
                verdict = problems
                init_seen.set()
            elif etype == "assistant":
                message = event.get("message")
                if isinstance(message, dict):
                    session.add_usage(message.get("id"), message.get("usage"))

        await http.start()
        try:
            config_path = run.dir / EXECUTOR_MCP_FILE.replace("executor", tag)
            config_path.write_text(json.dumps(launcher.mcp_config(http.url), indent=2) + "\n",
                                   encoding="utf-8")
            prompt_path = run.dir / EXECUTOR_PROMPT_FILE.replace("executor", tag)
            prompt_path.write_text(_sub_prompt(run, d), encoding="utf-8")
            cwd = work_dir(es, run).with_name(run.dir_name + "-" + tag)
            cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
            found = launcher.instruction_files(cwd, es.claude_config_dir)
            if found:
                raise RuntimeError(f"instruction files the executor could read: {', '.join(found)}")
            extra = (lessons.prompt_section(es.lessons_file or lessons.repo_file(),
                                            run.adjustments_path,
                                            d.area or ("look" if d.look else "executor"),
                                            _places_in_play(run), module=module)
                     + mistakes.prompt_section(run.timeline.path))
            session.extra_sha = hashlib.sha256(extra.encode("utf-8")).hexdigest()
            resume = d.resume  # a warm start: the slot's last session, the brief as its next turn
            if resume is not None and resume.extra_sha == session.extra_sha:
                extra = ""  # the rules and lessons it has are still the current ones
            argv = launcher.claude_argv(
                es, config_path, prompt_path, run.objective,
                resume.session_id if resume is not None else None, brief, extra,
                first_text=brief, tool_search=es.sub_tool_search)
            env = launcher.claude_env(es)
            env["AUTOPILOT_AGENT"] = agent
            if es.sub_tool_search:
                env["ENABLE_TOOL_SEARCH"] = "true"
            # a sub-session calls tools every few seconds: the 5-minute cache is enough, and its
            # writes cost 1.25x input against the 1-hour cache's 2x (the planner keeps 1 hour: it
            # waits out long delegations)
            env.setdefault("CLAUDE_CODE_PROMPT_CACHE_TTL", SUB_SESSION_CACHE_TTL)
            session.process = await launcher.ClaudeProcess.start(
                argv, env, cwd, run.dir / EXECUTOR_TRANSCRIPT_FILE.replace("executor", tag),
                stderr_path=run.dir / EXECUTOR_STDERR_FILE.replace("executor", tag),
                on_event=on_event)
        except BaseException:
            await http.stop()
            raise
        session.stop = http.stop
        log.info("run %s: %s %s (%s) started", run.dir_name, agent, model, kind)
        return session

    def _on_claude_event(self, a: ActiveRun, event: dict) -> None:
        etype, subtype = event.get("type"), event.get("subtype")
        if a.usage is not None:  # only the usage numbers are read
            a.usage.on_event(event)
        if etype == "system" and subtype == "init":
            a.session_id = event.get("session_id") or a.session_id
            seen = launcher.init_summary(event)
            tools, servers = seen["tools"], seen["mcp_servers"]
            a.run.timeline.record(
                "claude_init", session_id=event.get("session_id"), model=event.get("model"),
                claude_code_version=event.get("claude_code_version"),
                permission_mode=event.get("permissionMode"), **seen)
            problems = launcher.isolation_problems(event)
            a.run.timeline.record("isolation", ok=not problems, stage="init", problems=problems)
            if problems:
                log.error("run %s: the player's session is not isolated; refusing the run: %s",
                          a.run.dir_name, "; ".join(problems))
            if not any(str(t).startswith("mcp__factorio__") for t in tools):
                log.warning("the player lists no factorio tools (MCP server status: %s)",
                            [(x.get("name"), x.get("status")) for x in servers
                             if isinstance(x, dict)])
            a.isolation = problems
            a.init_seen.set()
        elif etype == "system" and isinstance(subtype, str) and "compact" in subtype:
            fields = {k: v for k, v in event.items()
                      if k not in ("type", "message", "content", "summary", "uuid")}
            a.run.timeline.record("compaction", **fields)
            log.info("run %s: the player compacted its history", a.run.dir_name)
            if a.server is not None:
                a.server.forget_seen()  # blocks sent as unchanged are gone from its context
        elif etype == "assistant":
            message = event.get("message")
            if isinstance(message, dict):
                usage = message.get("usage")
                if isinstance(usage, dict):  # only the numbers; the context is their sum
                    a.context = sum(int(usage.get(k) or 0) for k in (
                        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if a.guard is not None:
                    a.guard.add_usage(message.get("id"), usage)

    def _context_notice(self, a: ActiveRun) -> str | None:
        """Called with every tool result: the handoff notice when the context passed the
        threshold (once, then again after HANDOFF_REPEAT_CALLS more calls); past the hard limit
        the process is stopped (the daemon then starts a fresh session)."""
        limit = self.settings.handoff_tokens
        if limit <= 0 or a.context < limit:
            return None
        if a.context >= limit + HANDOFF_HARD_MARGIN and a.handoff_reason is None \
                and a.claude is not None:
            a.handoff_reason = "hard"
            claude = a.claude
            self._handoff_stop = asyncio.ensure_future(claude.kill())
        if not a.handoff_noticed:
            a.handoff_noticed, a.calls_since_notice = True, 0
            return launcher.HANDOFF_NOTICE
        a.calls_since_notice += 1
        if a.calls_since_notice >= HANDOFF_REPEAT_CALLS:
            a.calls_since_notice = 0
            return launcher.HANDOFF_NOTICE
        return None

    async def _handoff(self, a: ActiveRun, info: launcher.ExitInfo, reason: str) -> None:
        """A new session (not --resume) in the same run; the notebook carries the state."""
        a.handoffs += 1
        session = info.session_id or a.session_id
        a.run.timeline.record("handoff", n=a.handoffs, context_tokens=a.context, reason=reason,
                              session_id=session)
        log.info("run %s: handoff %d (%s) at %d context tokens", a.run.dir_name, a.handoffs,
                 reason, a.context)
        await self._stop_http(a)
        a.isolation, a.init_seen, a.session_id = None, asyncio.Event(), None
        await self._launch(a, resume_session=None, first_text=launcher.HANDOFF_PROMPT)

    async def _isolation_gate(self, a: ActiveRun) -> str | None:
        """None when the session passed the init check; else why its tool calls are refused."""
        if a.isolation is None:
            try:
                await asyncio.wait_for(a.init_seen.wait(), INIT_WAIT_S)
            except asyncio.TimeoutError:
                a.isolation = [f"no init event from Claude Code within {INIT_WAIT_S:g} s"]
        if a.isolation:
            return "; ".join(a.isolation)
        return None

    async def _get_claude_version(self) -> str | None:
        if not self._claude_version_known:
            self._claude_version = await launcher.claude_version(self.settings)
            self._claude_version_known = True
        return self._claude_version

    async def _tool_definitions(self, split: bool = False) -> list[dict]:
        key = "split" if split else "plain"
        if key not in self._tool_defs:
            game = GameClient(self.rcon)
            d = delegate.Delegation(timeline=None, game=game, starter=None, executor=split) \
                if split or self.settings.specialists else None  # type: ignore[arg-type]
            server = build_server(game, None, self.settings, delegation=d)  # type: ignore[arg-type]
            self._tool_defs[key] = launcher.tool_definitions(await server.list_tools())
        return self._tool_defs[key]

    # -------------------------------------------------------------- ending

    async def _claude_exited(self) -> None:
        a = self.active
        assert a is not None and a.claude is not None
        info = await a.claude.wait()
        session = info.session_id or a.session_id
        if a.usage is not None:
            a.usage.save()
        if a.guard is not None and a.guard.cap_hit:
            await self._cap_run(a, exit_info=info)
            return
        if a.handoff_reason == "hard":
            await self._handoff(a, info, "hard")
            return
        if info.code == 0:
            log.info("run %s: the player finished", a.run.dir_name)
            target = judge.parse_objective(a.run.objective)
            if target is not None and launcher.verdict(info.last_result)["objective_complete"]:
                self._start_check(a, target, info)
                return
            if await self._review_give_up(a, info):
                return
            if (a.handoff_noticed and launcher.HANDOFF_WORD in (info.last_result or "")
                    and not any(launcher.verdict(info.last_result).get(k)
                                for k in ("objective_complete", "gave_up"))):
                await self._handoff(a, info, "reply")
                return
            if await self._continue_unfinished(a, info):
                return
            await self._end_run(a, "claude_finished", exit_info=info)
            return
        if (launcher.SAFEGUARD_FLAG in (info.last_result or "")
                and a.fresh_sessions < self.settings.fresh_sessions):
            # The API refused the session's context; resuming it is refused again, so a new
            # session starts (the notebook carries the game's state).
            a.fresh_sessions += 1
            a.run.timeline.record("fresh_session", n=a.fresh_sessions, session_id=session,
                                  exit_code=info.code,
                                  last_result=(info.last_result or "")[:300])
            log.warning("run %s: the API flagged the session; new session %d of %d",
                        a.run.dir_name, a.fresh_sessions, self.settings.fresh_sessions)
            await self._stop_http(a)
            a.isolation, a.init_seen, a.session_id = None, asyncio.Event(), None
            await self._launch(a, resume_session=None)
            return
        await self._stop_http(a)
        a.claude, a.suspended, a.session_id = None, True, session
        cp = await self._checkpoint(a, "suspended")
        a.run.timeline.record("run_end", reason="suspended", session_id=session,
                              exit_code=info.code, last_result=info.last_result,
                              checkpoint=cp, **self._usage(a))
        await self._send_usage(a)
        log.warning("run %s: the player exited with code %d; the run is suspended and stays "
                    "in the game. To resume: stop this companion (Ctrl-C), then run "
                    "`python -m autopilot resume %s`. Take back in the game ends the run.",
                    a.run.dir_name, info.code, a.run.dir_name)

    # -------------------------------------------------------------- the give-up review

    async def _review_give_up(self, a: ActiveRun, info: launcher.ExitInfo) -> bool:
        """Claude ended with "GIVING UP": unless the reason is an honest blocker
        (launcher.is_honest_blocker), or the reviews of this run (settings.give_up_reviews) are
        used up, resume its session with the review message (launcher.give_up_review_text) and
        record `give_up_review`. True when Claude was resumed."""
        text = info.last_result or ""
        if not launcher.verdict(text)["gave_up"] or launcher.verdict(text)["objective_complete"]:
            return False
        reason = launcher.give_up_reason(text)
        session = info.session_id or a.session_id
        if (a.give_up_reviews >= self.settings.give_up_reviews or not session
                or launcher.is_honest_blocker(reason)):
            return False
        a.give_up_reviews += 1
        a.run.timeline.record("give_up_review", n=a.give_up_reviews, reason=reason[:500],
                              session_id=session)
        log.info("run %s: the model gave up (%.80s); review %d of %d", a.run.dir_name, reason,
                 a.give_up_reviews, self.settings.give_up_reviews)
        review = launcher.give_up_review_text(a.run.objective, reason, a.run.last_decision())
        await self._stop_http(a)
        a.isolation, a.init_seen = None, asyncio.Event()
        await self._launch(a, resume_session=session, resume_from={"reason": "give_up_review",
                                                                    "text": review})
        return True

    async def _continue_unfinished(self, a: ActiveRun, info: launcher.ExitInfo) -> bool:
        """Claude ended its turn with neither OBJECTIVE COMPLETE nor GIVING UP (a status report):
        resume its session with launcher.continue_text, up to settings.continues times per run,
        and record `continue`. True when Claude was resumed."""
        v = launcher.verdict(info.last_result or "")
        session = info.session_id or a.session_id
        if v["objective_complete"] or v["gave_up"] or not session \
                or a.continues >= self.settings.continues:
            return False
        a.continues += 1
        a.run.timeline.record("continue", n=a.continues, session_id=session,
                              last_result=(info.last_result or "")[:500])
        log.info("run %s: the model stopped without a verdict; continue %d of %d", a.run.dir_name,
                 a.continues, self.settings.continues)
        await self._stop_http(a)
        a.isolation, a.init_seen = None, asyncio.Event()
        await self._launch(a, resume_session=session,
                           resume_from={"reason": "continue",
                                        "text": launcher.continue_text(a.run.objective)})
        return True

    # -------------------------------------------------------------- the objective check

    def _start_check(self, a: ActiveRun, target: judge.RateTarget,
                     info: launcher.ExitInfo) -> None:
        """Claude claimed a rate objective: check it from the world in a task (the poll loop goes
        on, so Take back still ends the run)."""
        s = self.settings
        a.claude, a.check_exit = None, info
        a.session_id = info.session_id or a.session_id
        game = GameClient(self.rcon, poll_interval_s=s.poll_interval_s,
                          give_up_s=s.unreachable_give_up_s)
        gap_s = max(0.0, s.objective_sustain_gap_min) * 60
        a.run.timeline.record("objective_check", stage="start", target=target.as_dict(),
                              window_s=judge.WINDOW_S, sustain_gap_s=gap_s,
                              tick=self.game.last_tick)
        log.info("run %s: the model says the objective is complete; checking %s at %g/s over %g "
                 "game seconds%s", a.run.dir_name, target.item, target.per_s, judge.WINDOW_S,
                 f", again {gap_s:g} game seconds later" if gap_s else "")

        def on_window(w: dict) -> None:
            a.run.timeline.record("objective_check", stage="window", **w)
            log.info("run %s: objective check window %s %s (%s per second)", a.run.dir_name,
                     w.get("n"), w.get("status"), w.get("measured_per_s"))

        a.check = asyncio.create_task(judge.objective_check(
            game, target, sustain_gap_s=gap_s, on_window=on_window, cap_s=s.action_cap_s,
            poll_interval_s=s.poll_interval_s, give_up_s=s.unreachable_give_up_s))

    async def _check_done(self, a: ActiveRun) -> None:
        task, a.check = a.check, None
        try:
            result = task.result()
        except Exception as e:  # noqa: BLE001 - a bug in the check must not lose the run
            log.exception("objective check failed")
            result = {"status": "incomplete", "reason": "internal_error",
                      "detail": f"{type(e).__name__}: {e}"}
        a.run.timeline.record("objective_check", stage="end", **result)
        info = a.check_exit
        status = result.get("status")
        log.info("run %s: objective check %s (%s per second measured)", a.run.dir_name, status,
                 result.get("measured_per_s"))
        if status != "failed":
            await self._end_run(a, "claude_finished", exit_info=info, objective_check=result)
            return
        a.checks_failed += 1
        if a.checks_failed >= MAX_FAILED_CHECKS:
            await self._end_run(a, "objective_not_met", exit_info=info, objective_check=result)
            return
        session = (info.session_id if info else None) or a.session_id
        if not session:
            await self._end_run(a, "objective_not_met", exit_info=info, objective_check=result)
            return
        await self._stop_http(a)
        a.isolation, a.init_seen = None, asyncio.Event()  # the new session's init decides
        await self._launch(a, resume_session=session, tick=result.get("end_tick"),
                           resume_from={"reason": "objective_check_failed", "check": result})

    async def _cap_run(self, a: ActiveRun, exit_info: launcher.ExitInfo | None = None) -> None:
        """A cap was reached: stop Claude, save, record run_end "capped"; the run stays in the
        game (resumable with a raised cap)."""
        assert a.guard is not None
        cap = a.guard.cap_hit or a.guard.check() or {}
        if exit_info is None and a.claude is not None:
            exit_info = await a.claude.kill()
        await self._stop_http(a)
        session = (exit_info.session_id if exit_info else None) or a.session_id
        a.claude, a.suspended, a.session_id = None, True, session
        cp = await self._checkpoint(a, "cap")
        a.run.timeline.record("run_end", reason="capped", session_id=session, cap=cap,
                              checkpoint=cp,
                              exit_code=exit_info.code if exit_info else None,
                              last_result=exit_info.last_result if exit_info else None,
                              **self._usage(a))
        await self._send_usage(a)
        flag = CAP_FLAGS.get(cap.get("cap"), "--max-tool-calls")
        log.warning("run %s reached its %s cap (%s of %s); Claude stopped, the run stays%s. "
                    "To go on: stop this companion (Ctrl-C), then run `python -m autopilot "
                    "resume %s %s N` with a higher N. Take back in the game ends the run.",
                    a.run.dir_name, cap.get("cap"), cap.get("used"), cap.get("limit"),
                    f" and saved as {cp}" if cp else "", a.run.dir_name, flag)

    async def _checkpoint(self, a: ActiveRun, reason: str) -> str | None:
        """Save a checkpoint with the daemon's client; its name, or None if it failed."""
        if a.guard is None:
            return None
        entry = await a.guard.checkpoint(self.game, reason)
        return entry["name"] if entry.get("ok") else None

    @staticmethod
    def _usage(a: ActiveRun) -> dict:
        out = {"usage": a.guard.usage()} if a.guard is not None else {}
        if a.usage is not None:  # the run's tokens (and price) over all its sessions
            a.usage.save()
            out["usage_totals"] = a.usage.timeline_fields()
        return out

    async def _end_run(self, a: ActiveRun, reason: str, *, send_end: bool = True,
                       exit_info: launcher.ExitInfo | None = None, **extra) -> None:
        """Kill Claude (if running), save (SAVE_AT_END), tell the mod, record run_end, stop the
        MCP server."""
        if a.delegation is not None:
            await a.delegation.abort("stopped")  # the executor first: it holds the character
        if exit_info is None and a.claude is not None:
            exit_info = await a.claude.kill()
        if a.check is not None:
            a.check.cancel()  # its wait is yielded on the way out (GameClient.wait_command)
            with contextlib.suppress(BaseException):
                await a.check
            a.check = None
            exit_info = exit_info or a.check_exit
            extra.setdefault("objective_check", {"status": "incomplete", "reason": reason})
            a.run.timeline.record("objective_check", stage="end", status="incomplete",
                                  reason=reason)
        self.active = None
        fields: dict = {"session_id": (exit_info.session_id if exit_info else None)
                        or a.session_id, **extra}
        if exit_info is not None:
            fields.update(exit_code=exit_info.code, last_result=exit_info.last_result,
                          **launcher.verdict(exit_info.last_result))
        if send_end and reason in SAVE_AT_END:
            fields["checkpoint"] = await self._checkpoint(a, "run_end")
        fields.update(self._usage(a))
        if send_end:
            await self._send_end(a.run_id, reason)
        a.run.timeline.record("run_end", reason=reason, **fields)
        await self._send_usage(a)
        await self._stop_http(a)
        log.info("run %s ended: %s", a.run.dir_name, reason)

    async def _stop_http(self, a: ActiveRun) -> None:
        if a.delegation is not None:  # the executor ends with the planner's session
            await a.delegation.abort("stopped")
        if a.http is not None:
            await a.http.stop()
            a.http = None

    async def _send_end(self, run_id: str, reason: str) -> None:
        try:
            await self.game.end(run_id, reason)
            self._pending_end = None
        except RconUnavailable as e:
            log.warning("ap_end %s (%s) not delivered: %s; will retry", run_id, reason, e)
            self._pending_end = (run_id, reason)
        except GameError as e:  # e.g. no_run: the mod already ended it
            log.info("ap_end %s (%s): %s", run_id, reason, e)
            self._pending_end = None

    async def _retry_pending_end(self, reply: dict) -> bool:
        """Retry an undelivered ap_end if the mod still has that run; True when settled."""
        run_id, reason = self._pending_end
        if reply.get("run_id") != run_id or reply.get("state") == protocol.IDLE:
            self._pending_end = None
            return True
        await self._send_end(run_id, reason)
        return self._pending_end is None

    # -------------------------------------------------------------- shutdown

    async def shutdown(self) -> None:
        a = self.active
        if a is not None:
            if (a.claude is not None or a.check is not None) and not a.suspended:
                log.info("stopping: ending run %s", a.run.dir_name)
                await self._end_run(a, "companion_stopped")
            else:
                log.info("stopping: run %s stays suspended for resume", a.run.dir_name)
                await self._stop_http(a)
                self.active = None
        elif self._pending_end:
            await self._send_end(*self._pending_end)
        await self.rcon.close()

