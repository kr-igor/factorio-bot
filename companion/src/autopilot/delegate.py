"""Delegation: a planning model hands routine work to an executor model.

Offered only when the run's settings name a different executor (config.Settings.executor_settings):
the planner gets a `delegate {task, done_when, max_calls?, notes?}` tool. A call starts an executor
session on the same run: its own process (launcher: Claude Code, Codex or a local model), its own
MCP server (a second FactorioServer on the same game client, run and guard, role "executor": the
restricted tool list EXECUTOR_TOOLS, no notes, goal, decide, research, lesson, script or
space and combat strategy tools, no `delegate`), its own system prompt (prompts/executor.md) with
the rules appended, and a fresh context. Its tool_calls are on the timeline with `agent: executor`;
its stream is in transcript-executor.jsonl; a `delegation` entry marks the start, the init event
and the end (status, calls, game minutes, the session's usage by model).

The planner's call blocks while the executor works (one character). After Settings.delegate_yield_s
of wall time it returns `yielded` with progress; `continue_command` keeps waiting (up to
Settings.delegate_continue_s, ended early by an alert for the planner: `woken`), `cancel` stops
the executor. The planner's own action tools are refused meanwhile. The executor ends when it
replies (its report starts DONE, BLOCKED or BUDGET), at max_calls (a call past it is refused; it
has Settings.delegate_grace_s to reply, then it is killed), when its character dies, on cancel,
and with the run (take back, end, a new planner session).

Result: {status: done|blocked|budget, calls, game_minutes, report (2 KB), built [unit_numbers],
failures [{tool, reason, detail, times? (the same failure in a row)}], game_events {event: count}}.

The same object runs area specialists (areas.py): `start(..., area=..., brief=...)` sets `area`
for that session (the daemon's starter reads it: the specialist's prompt, tools and notes), its
timeline entries and result carry `area`, and `on_end(slot, status, report)` is called when it ends
(the slot: the area, or `supply/<module>` for a supply module's session, `module`: modules.py).
One session at a time either way, modules included: there is one character.

And `look` sessions (`start(..., look=True)`): the planner asks a factual question about the
factory and a short read-only session answers it (role "look": LOOK_TOOLS only, which observe
and change nothing; prompts/look.md; a small call budget and a short report). The planner keeps
every decision; the look spares it the reads, each of which re-reads its whole context.

Focus (focus.py): while the planner has a focus, an executor's or specialist's brief carries it
(a look's does not: a question may be about anywhere), and the session's calls that name a
position outside it (focus.off_focus) are counted: the result carries `off_focus_calls`, the
timeline's end entry `off_focus_calls` and `positional_calls`. Nothing is refused for it.

Warm sessions: each slot (warm_slot: the area or `supply/<module>`, "executor", "look") keeps its
last session when it ended normally (done, blocked or budget by its own reply: not killed, failed,
died or stopped), as a WarmSession {session_id, player, model, fingerprint, ended_at, context,
reuses}. The slot's next start resumes it (`resume` is set for the starter: Claude Code's
`--resume`, the brief as the next user message, warm_brief) when the player kind can resume
(WARM_PLAYERS) and its model and fingerprint (system prompt, tools) are the same, it ended less
than warm_s ago (under the sub-sessions' prompt cache TTL), its context at the end is known and
under warm_max_context, and it was resumed fewer than warm_max_reuses times; otherwise the session
starts fresh. The start entry carries `warm, reused_session, reuse`, or `warm_skip` (why a kept
session was not resumed). A fresh session pays the cache write of its system prompt and tools; a
resumed one reads them, and its earlier turns, from the cache.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from autopilot import focus as focus_mod, mistakes, modules as modules_mod
from autopilot.game import error_result

log = logging.getLogger(__name__)

# What an executor session can call: actions, settings and reads that carry out a task (the
# `do` batch, `wait` with until included); the planner keeps notes, goal, decide, research,
# lessons, plans and scripts that are written, and the space and combat strategy tools.
EXECUTOR_TOOLS = (
    "do", "walk_to", "ride", "pave", "mine", "mine_area", "craft", "craft_cancel", "place", "place_line",
    "build_plan", "pickup", "pickup_many", "belt_clear", "upgrade", "insert", "take", "service", "equip", "unequip",
    "set_filters", "set_splitter", "set_requests", "insert_modules", "remove_modules", "wire",
    "set_circuit", "set_combinator", "configure", "wait", "continue_command", "cancel",
    "set_train_stop", "set_schedule", "place_ghost", "deconstruct_mark", "cancel_mark",
    "cancel_ghosts",
    "observe_self", "scan", "entity", "circuit", "area_status", "production", "spm", "stock", "efficiency",
    "supply", "bottlenecks", "power", "can_place", "finished", "belt_line", "route", "where",
    "map", "data", "research", "pollution", "network", "trains", "surfaces", "notes_read",
    "plan_show", "plan_list", "tool_help")

# What a look session can call: reads only (no action, no setting, no walking: every read here
# works from where the character stands, and the planner's character stays where it is), the
# notebook and the stored plans and scripts to read, and calc_rates (a calculation).
LOOK_TOOLS = (
    "observe_self", "scan", "entity", "circuit", "area_status", "production", "spm", "stock",
    "efficiency", "supply", "bottlenecks", "power", "finished", "belt_line", "trace", "map",
    "data", "research", "pollution", "network", "trains", "enemies", "surfaces", "rocket_silos",
    "platforms", "landing_pad", "notes_read", "plan_show", "plan_list", "script_show",
    "script_list", "calc_rates", "tool_help") + (
    # Moving only (live run 2026-12-14: 59 of a look's reads were refused as farther than 64
    # tiles and outside radar cover). Sessions run one at a time: the character is free.
    "walk_to", "ride")
LOOK_MOVE_TOOLS = ("walk_to", "ride")
MAX_QUESTION_CHARS = 800
LOOK_DEFAULT_CALLS = 12
LOOK_MAX_CALLS = 30
LOOK_REPORT_CHARS = 1200
LOOK_CONTEXT_TOKENS = 50_000  # a look is told to answer past this much context

# The hands-on tools a lean planner (Settings.planner_lean, with an executor) does not have, in
# a call or a `do` step: the executor walks, mines, crafts, fetches and fills; the planner keeps
# placing and building (layouts are its own) and every read.
HANDS_TOOLS = ("walk_to", "mine", "mine_area", "craft", "craft_cancel", "pickup", "pickup_many",
               "belt_clear",
               "insert", "take", "service", "equip", "unequip")

MAX_TASK_CHARS = 1500
MAX_DONE_CHARS = 500
MAX_NOTES_CHARS = 800
DEFAULT_CALLS = 40
MIN_CALLS = 25  # Settings.delegate_min_calls: a planner's lower max_calls is raised to it
WAKE_POLL_S = 2.0  # continue_command's wait: how often it checks for an alert for the planner
MAX_CALLS = 200
REPORT_CHARS = 2000
BUILT_KEEP = 200
FAILURES_KEEP = 5
BUILD_TOOLS = ("place", "place_line", "build_plan", "place_ghost")
FREE_TOOLS = ("area_notes",)  # not counted against the budget, allowed past it
LOW_CALLS = 3  # budget_low's notice on the last calls
# The player kinds whose sessions can be resumed (codexplayer: `codex exec resume`;
# geminiplayer: `gemini --resume <id>`). A local player keeps no session. Codex and Gemini put
# usage 0 on their turns, so their context at the end is unknown and the context check sends
# them fresh until they report one.
WARM_PLAYERS = ("claude", "codex", "gemini")
NORMAL_HALTS = (None, "budget")  # a session that ended this way (and was not killed) is kept


@dataclass
class WarmSession:
    """A slot's last session, kept for the slot's next start (resumed instead of a fresh one)."""
    session_id: str
    player: str | None
    model: str | None
    fingerprint: str | None  # the system prompt and tools it ran with (the starter's `plays`)
    ended_at: float  # wall clock (time.time)
    context: int  # its last turn's input + cache tokens
    reuses: int = 0  # times this session was resumed
    extra_sha: str | None = None  # the rules and lessons it was given (the starter sets it)


def warm_brief(brief: str) -> str:
    """The brief of a resumed session: marked as a new task, its notes as the current ones."""
    return ("New task (your earlier task in this session is over; what follows replaces it, and "
            "any notes below are the current ones, newer than what you read before):\n" + brief)


@dataclass
class ExecutorSession:
    """What the daemon's starter returns: the running process, a coroutine that stops its MCP
    server, and the session's usage (filled by its event handler)."""
    process: Any  # launcher.ClaudeProcess
    stop: Callable[[], Awaitable[None]]
    model: str | None = None
    player: str | None = None
    usage: dict = field(default_factory=lambda: {
        "input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
        "output_tokens": 0, "turns": 0})
    seen: set = field(default_factory=set)
    context: int = 0
    session_id: str | None = None  # from the init event (the starter's event handler)
    extra_sha: str | None = None  # the rules and lessons sent to it (WarmSession.extra_sha)

    def add_usage(self, message_id: str | None, usage: Any) -> None:
        if not isinstance(usage, dict) or (message_id and message_id in self.seen):
            return
        if message_id:
            self.seen.add(message_id)
        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                  "output_tokens"):
            v = usage.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                self.usage[k] += v
        self.usage["turns"] += 1
        self.context = sum(int(usage.get(k) or 0) for k in (
            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def brief_text(task: str, done_when: str, max_calls: int, notes: str | None) -> str:
    parts = [f"Task: {task.strip()}", f"Done when: {done_when.strip()}"]
    if notes and notes.strip():
        parts.append(f"Notes: {notes.strip()}")
    parts.append(f"Call budget: {max_calls} tool calls (a `do` batch is one call).")
    return "\n".join(parts)


def trim_report(text: str | None, limit: int = REPORT_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " ... (trimmed)"


def look_brief(question: str, max_calls: int) -> str:
    return (f"Question: {question.strip()}\n"
            f"Call budget: {max_calls} tool calls.")


def parse_status(text: str, exit_code: int) -> str:
    head = (text or "").lstrip()[:12].upper()
    if exit_code != 0 or head.startswith("BLOCKED"):
        return "blocked"
    if head.startswith("BUDGET"):
        return "budget"
    return "done"


def _built(tool: str, result: dict) -> list[int]:
    """unit_numbers a build call made (place, place_line, build_plan, and the same steps of a
    `do`)."""
    out: list[int] = []

    def take(r: Any) -> None:
        if not isinstance(r, dict):
            return
        n = r.get("unit_number")
        if isinstance(n, int) and not isinstance(n, bool):
            out.append(n)
        for n in r.get("unit_numbers") or []:
            if isinstance(n, int) and not isinstance(n, bool):
                out.append(n)

    if tool == "do":
        for st in result.get("steps") or []:
            if isinstance(st, dict) and st.get("tool") in BUILD_TOOLS:
                take(st)
    elif tool in BUILD_TOOLS:
        take(result)
    return out


class Delegation:
    """One run's delegation state; the planner's FactorioServer calls start / wait_more / abort,
    the executor's FactorioServer calls the hooks (budget_message, after_call, on_events)."""

    def __init__(self, *, timeline, game,
                 starter: Callable[["Delegation", str], Awaitable[ExecutorSession]],
                 yield_s: float = 100.0, grace_s: float = 20.0, min_calls: int = MIN_CALLS,
                 executor: bool = True, continue_s: float = 300.0,
                 warm_s: float = 0.0, warm_max_context: int = 40_000, warm_max_reuses: int = 8,
                 plays: Callable[["Delegation"], tuple] | None = None,
                 clock: Callable[[], float] = time.time):
        self.timeline = timeline
        self.game = game
        self.starter = starter
        self.yield_s = yield_s
        self.continue_s = continue_s  # continue_command's wait (wait_more with wake)
        self.grace_s = grace_s
        self.min_calls = min_calls
        self.executor = executor  # the planner has `delegate` (a different executor model)
        self.session: ExecutorSession | None = None
        self._task: asyncio.Task | None = None
        self._halt = asyncio.Event()
        self.halt_reason: str | None = None
        self.max_calls = DEFAULT_CALLS
        self.calls = 0
        self.built: list[int] = []
        self.failures: list[dict] = []
        self.events: Counter = Counter()
        self.recent: list[dict] = []
        self.tick0: int | None = None
        self.n = 0
        self.area: str | None = None  # the running session's area; None: an executor
        self.look = False  # the running session is a look (read-only, answers a question)
        self.module: Any = None  # a supply module's session: its modules.Module
        self.on_end: Callable[[str | None, str, str], None] | None = None
        # A specialist's DONE checked against the game (tools.py `_verify`): a disagreement, or None
        self.verify: Callable[[str], Awaitable[str | None]] | None = None
        # (text, who, quote): a report's `Lesson:` line to keep (tools.py: lessons.append)
        self.on_lesson: Callable[[str, str, str], None] | None = None
        self.watch: Any = None  # the planner's areas.AreaWatch, when alerts wake specialists
        self.focus_of: Callable[[], Any] | None = None  # the planner's focus (focus.Focus)
        self.focus: Any = None  # the running session's focus, taken at its start
        self.off_focus = 0
        self.positional = 0
        # Warm sessions: the slot's kept session; `plays(d)` -> (model, player kind,
        # fingerprint) of the session the starter would start for d's slot.
        self.warm_s, self.warm_max_context = warm_s, warm_max_context
        self.warm_max_reuses = warm_max_reuses
        self.plays = plays
        self.clock = clock
        self.warm: dict[str, WarmSession] = {}
        self.resume: WarmSession | None = None  # the running session resumed this one
        self._plays_now: tuple = (None, None, None)

    @property
    def busy(self) -> bool:
        """A delegation is running, or finished with its result not yet taken."""
        return self._task is not None

    # ------------------------------------------------------------ the planner's side

    async def start(self, task: str, done_when: str, max_calls: int, notes: str | None, *,
                    area: str | None = None, brief: str | None = None,
                    wait_s: float | None = None, look: bool = False,
                    module: Any = None) -> dict:
        self.n += 1
        self.area = area
        self.look = look
        self.module = module if area else None
        self.max_calls, self.calls = max_calls, 0
        self.built, self.failures, self.events, self.recent = [], [], Counter(), []
        self.halt_reason = None
        self._halt = asyncio.Event()
        self.tick0 = self.game.last_tick
        self.focus, self.off_focus, self.positional = None, 0, 0
        if self.focus_of is not None and not look:
            with contextlib.suppress(Exception):  # an unreadable focus: none
                self.focus = self.focus_of()
        if self.focus is not None:
            base = brief if brief is not None else brief_text(task, done_when, max_calls, notes)
            brief = f"{base}\n{self.focus.brief()}"
        if brief is None:
            brief = brief_text(task, done_when, max_calls, notes)
        self.resume, skip = self._warm_pick()
        warm: dict = {}
        if self.resume is not None:
            warm = {"warm": True, "reused_session": self.resume.session_id,
                    "reuse": self.resume.reuses + 1}
            brief = warm_brief(brief)
        elif skip:
            warm = {"warm_skip": skip}
        self.timeline.record("delegation", stage="start", n=self.n, task=task,
                             done_when=done_when, max_calls=max_calls, notes=notes,
                             **warm, **self._kind())
        try:
            self.session = await self.starter(self, brief)
        except Exception as e:  # noqa: BLE001 - the planner gets a report, the run goes on
            log.exception("could not start the executor")
            self.timeline.record("delegation", stage="end", n=self.n, status="failed",
                                 error=f"{type(e).__name__}: {e}", **self._kind())
            if self.on_end is not None:
                self.on_end(self.slot, "failed", "")
            return error_result("executor_failed", f"{type(e).__name__}: {e}")
        self._task = asyncio.create_task(self._supervise())
        return await self.wait_more(wait_s)

    async def wait_more(self, wait_s: float | None = None,
                        wake: Callable[[], str | None] | None = None) -> dict:
        """Wait for the executor up to yield_s (or wait_s); its result, or `yielded` with
        progress. `wake` is asked every WAKE_POLL_S: a reason (an alert for the planner) ends
        the wait early, as `woken` in the yielded result."""
        task = self._task
        if task is None:
            return error_result("no_delegation", "no delegation is running")
        timeout = self.yield_s if wait_s is None else wait_s
        woken = None
        deadline = time.monotonic() + timeout
        while timeout > 0 and not task.done():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            await asyncio.wait({task}, timeout=min(left, WAKE_POLL_S) if wake else left)
            if wake is not None and not task.done():
                woken = wake()
                if woken:
                    break
        if not task.done():
            return {**(self._kind() if self.area else {}), "status": "yielded", "calls": self.calls, "max_calls": self.max_calls,
                    "game_minutes": self._minutes(), "last": self.recent[-3:],
                    **({"off_focus_calls": self.off_focus} if self.off_focus else {}),
                    **({"woken": woken} if woken else {}),
                    "next": f"continue_command keeps waiting for the {self.who} (up to "
                            + (f"{round(self.continue_s / 60)} min" if self.continue_s >= 60
                               else f"{self.continue_s:g} s")
                            + ", less if an alert comes); cancel stops it"}
        self._task = None
        return task.result()

    def attack_events(self) -> int:
        """The attacked / destroyed events the running session's calls met so far."""
        return self.events["attacked"] + self.events["destroyed"]

    async def abort(self, reason: str = "aborted") -> None:
        """Stop the executor (the run is ending, the planner cancelled, a new session starts)."""
        task = self._task
        if task is None:
            return
        if not task.done():
            self._set_halt(reason)
        with contextlib.suppress(BaseException):
            await task
        self._task = None

    @property
    def who(self) -> str:
        if self.look:
            return "look"
        if self.module is not None:
            return f"{self.area} specialist of module {self.module.name}"
        return f"{self.area} specialist" if self.area else "executor"

    @property
    def slot(self) -> str | None:
        """The running session's alert slot (areas.AreaWatch); None: an executor or a look."""
        if not self.area:
            return None
        return modules_mod.slot(self.area, self.module.name if self.module is not None else None)

    @property
    def warm_slot(self) -> str:
        """The running session's warm slot: its alert slot (the area, or `supply/<module>`),
        "look" or "executor"."""
        return "look" if self.look else (self.slot or "executor")

    def _warm_pick(self) -> tuple[WarmSession | None, str | None]:
        """The slot's kept session if this start can resume it, else (None, why not; None when
        there was none). The kept one is dropped either way: this start's session replaces it."""
        try:
            self._plays_now = tuple(self.plays(self)) if self.plays is not None else (None, None, None)
        except Exception:  # noqa: BLE001 - unknown: fresh
            log.exception("could not tell the sub-session's player")
            self._plays_now = (None, None, None)
        w = self.warm.pop(self.warm_slot, None)
        if w is None:
            return None, None
        model, player, fingerprint = self._plays_now
        if self.warm_s <= 0:
            why = "off"
        elif player not in WARM_PLAYERS:
            why = "player"
        elif (w.player, w.model) != (player, model):
            why = "model"
        elif w.fingerprint != fingerprint:
            why = "prompt"
        elif self.clock() - w.ended_at >= self.warm_s:
            why = "expired"
        elif w.context <= 0:
            why = "context_unknown"
        elif w.context >= self.warm_max_context:
            why = "context"
        elif w.reuses >= self.warm_max_reuses:
            why = "reuses"
        else:
            return w, None
        return None, why

    def _keep_warm(self, s: ExecutorSession, resumed: WarmSession | None, reason: str | None,
                   killed: bool, code: int, status: str) -> None:
        """Keep the session that just ended for its slot's next start, when it ended normally."""
        model, player, fingerprint = self._plays_now
        if (self.warm_s <= 0 or killed or code != 0 or reason not in NORMAL_HALTS
                or status not in ("done", "blocked", "budget") or not s.session_id
                or player not in WARM_PLAYERS):
            return
        self.warm[self.warm_slot] = WarmSession(
            session_id=s.session_id, player=player, model=model, fingerprint=fingerprint,
            ended_at=self.clock(), context=s.context,
            reuses=resumed.reuses + 1 if resumed is not None else 0, extra_sha=s.extra_sha)

    def _kind(self) -> dict:
        """The timeline's marks of the running session: its area (and module), or look."""
        if self.area:
            return {"area": self.area,
                    **({"module": self.module.name} if self.module is not None else {})}
        return {"look": True} if self.look else {}

    # ------------------------------------------------------------ the executor's hooks

    def budget_message(self, tool: str | None = None) -> str | None:
        if tool in FREE_TOOLS:
            return None
        if self.calls >= self.max_calls:
            return (f"the call budget of {self.max_calls} is used: reply with your report now "
                    "(start it with BUDGET)")
        return None

    def budget_low(self) -> str | None:
        """A notice on the last few calls of the budget (an area specialist's notes come
        first)."""
        left = self.max_calls - self.calls
        if 0 < left <= LOW_CALLS:
            notes = " write your area_notes (allowed past the budget) and" if self.area else ""
            return f"{left} call(s) of your budget left:{notes} finish or reply with your report"
        return None

    def on_events(self, events: Any) -> None:
        for e in (events.get("events") if isinstance(events, dict) else None) or []:
            if isinstance(e, dict) and isinstance(e.get("event"), str):
                self.events[e["event"]] += 1

    def after_call(self, name: str, result: dict, args: Any = None) -> None:
        if result.get("reason") == "delegation_budget" or name in FREE_TOOLS:
            return
        self.calls += 1
        off = focus_mod.off_focus(self.focus, name, args)
        if off is not None:
            self.positional += 1
            self.off_focus += int(off)
        for n in _built(name, result):
            if len(self.built) < BUILT_KEEP:
                self.built.append(n)
        self.recent.append({"tool": name, "status": result.get("status")})
        del self.recent[:-5]
        failed = result.get("failed") if isinstance(result.get("failed"), dict) else None
        if result.get("status") == "error" or failed:
            f = failed or result
            row = {"tool": f.get("tool") or name, "reason": f.get("reason"),
                   "detail": str(f.get("detail") or "")[:160]}
            last = self.failures[-1] if self.failures else None
            if last is not None and {k: last.get(k) for k in row} == row:
                last["times"] = last.get("times", 1) + 1  # the same failure again: counted
            else:
                self.failures.append(row)
            del self.failures[:-FAILURES_KEEP]
        if result.get("reason") == "died":
            self._set_halt("died")
        elif self.calls >= self.max_calls:
            self._set_halt("budget")

    # ------------------------------------------------------------ internals

    def _set_halt(self, reason: str) -> None:
        if self.halt_reason is None:
            self.halt_reason = reason
        self._halt.set()

    def _minutes(self) -> float | None:
        now = self.game.last_tick
        if now is None or self.tick0 is None:
            return None
        return round((now - self.tick0) / 3600, 1)

    async def _supervise(self) -> dict:
        s = self.session
        assert s is not None
        resumed = self.resume
        killed = False
        waiter = asyncio.ensure_future(s.process.wait())
        halted = asyncio.ensure_future(self._halt.wait())
        try:
            await asyncio.wait({waiter, halted}, return_when=asyncio.FIRST_COMPLETED)
            if not waiter.done() and self.halt_reason == "budget":
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(waiter), self.grace_s)
            killed = not waiter.done()
            info = waiter.result() if waiter.done() else await s.process.kill()
        except asyncio.CancelledError:
            await s.process.kill()
            raise
        finally:
            halted.cancel()
            with contextlib.suppress(Exception):
                await s.stop()
        reason = self.halt_reason
        report = trim_report(info.last_result, LOOK_REPORT_CHARS if self.look else REPORT_CHARS)
        if reason == "budget":
            status = "budget"
        elif reason in ("died", "aborted", "cancelled", "stopped"):
            status = "blocked"
        else:
            status = parse_status(report, info.code)
        if reason == "died":
            self.failures.append({"tool": "-", "reason": "died",
                                  "detail": "the character died; the executor was stopped"})
        elif reason in ("aborted", "cancelled", "stopped"):
            self.failures.append({"tool": "-", "reason": reason,
                                  "detail": "the executor was stopped before it finished"})
        elif status == "blocked" and info.code != 0 and not report:
            self.failures.append({"tool": "-", "reason": "executor_exit",
                                  "detail": f"the executor exited with code {info.code}"})
        result = {**(self._kind() if self.area else {}),
                  "status": status, "calls": self.calls, "game_minutes": self._minutes(),
                  "report": report or "(no report)", "built": self.built,
                  "failures": self.failures[-FAILURES_KEEP:]}
        if self.events:
            result["game_events"] = dict(self.events.most_common(8))
        focus = {}
        if self.focus is not None:
            result["off_focus_calls"] = self.off_focus
            focus = {"off_focus_calls": self.off_focus, "positional_calls": self.positional}
        self.timeline.record("delegation", stage="end", n=self.n, status=status,
                             halt=reason, calls=self.calls, game_minutes=self._minutes(),
                             model=s.model, player=s.player, usage=s.usage,
                             session_id=s.session_id, context=s.context,
                             exit_code=info.code, **focus, **self._kind())
        self._keep_warm(s, resumed, reason, killed, info.code, status)
        watch_status = status
        if self.area and status == "done" and self.verify is not None:
            with contextlib.suppress(Exception):
                disagree = await self.verify(self.area)
                if disagree:
                    result["check"] = {"ok": False, "detail": disagree}
                    self.timeline.record("delegation", stage="check", n=self.n, area=self.area,
                                         ok=False, detail=disagree)
                    watch_status = "unverified"
                    report = f"DONE said, but {disagree}. {report or ''}"
        if self.on_lesson is not None and not self.look:  # `Lesson:` lines: kept for every later session
            first = (report or "").strip().splitlines()[0] if (report or "").strip() else ""
            for text in mistakes.report_lessons(report):
                with contextlib.suppress(Exception):
                    self.on_lesson(text, f"{self.area or 'executor'} report", first)
        if self.on_end is not None:
            self.on_end(self.slot, watch_status, report or "")
        return result
