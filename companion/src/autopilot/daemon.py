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
  whether it says OBJECTIVE COMPLETE / GIVING UP. (Checking the objective in the game is a later
  stage of the design; for now Claude's word is recorded, not verified.)
- Claude exits non-zero: the run is suspended. The game stays paused and the mod's run stays
  `running`; `run_end` with reason "suspended", the session id and exit code; the log says how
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

Claude's actual model and Claude Code version come from its stream-json init event, which arrives
after the run directory exists: they go into a `claude_init` timeline entry. setup.json holds what
is known before launch: the requested model (`model`, None = the account default), the version
from `claude --version`, and `prompt_tools_sha256`.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn

from autopilot import launcher, protocol
from autopilot.config import Settings
from autopilot.game import GameClient
from autopilot.protocol import GameError
from autopilot.rcon import RconClient, RconUnavailable
from autopilot.runs import Run
from autopilot.tools import build_server

log = logging.getLogger(__name__)

WORK_DIR = ".work"  # <runs_dir>/.work/<run dir name>: Claude's empty working directory
MCP_CONFIG_FILE = "mcp.json"
SYSTEM_PROMPT_FILE = "system-prompt.md"
TRANSCRIPT_FILE = "transcript.jsonl"
STDERR_FILE = "claude-stderr.log"
SERVER_STOP_TIMEOUT_S = 3.0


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
    session_id: str | None = None
    suspended: bool = False
    tool_defs_sha: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def run_id(self) -> str:
        return self.run.run_id


def work_dir(settings: Settings, run: Run) -> Path:
    return Path(settings.runs_dir) / WORK_DIR / run.dir_name


def suspended_session(run: Run) -> str | None:
    """The session id of the last `run_end` with reason "suspended", if that is the last end."""
    for e in reversed(run.timeline_entries()):
        if e.get("kind") == "run_end":
            return e.get("session_id") if e.get("reason") == "suspended" else None
    return None


class Daemon:
    def __init__(self, settings: Settings, *, resume: str | None = None,
                 rcon: RconClient | None = None):
        self.settings = settings
        self.rcon = rcon or RconClient(settings.rcon_host, settings.rcon_port,
                                       settings.rcon_password,
                                       quiet_s=settings.rcon_quiet_s)
        self.game = GameClient(self.rcon, poll_interval_s=settings.poll_interval_s,
                               give_up_s=settings.unreachable_give_up_s)
        self.active: ActiveRun | None = None
        self.resume_run: Run | None = None
        if resume is not None:
            self.resume_run = Run.open(settings.runs_dir, resume)
            if suspended_session(self.resume_run) is None:
                raise ResumeError(f"run {self.resume_run.dir_name} was not suspended (its last "
                                  "run_end is not 'suspended'); nothing to resume")
        self._startup_done = False
        self._unreachable = False
        self._pending_end: tuple[str, str] | None = None  # (run_id, reason) ap_end to retry
        self._claude_version: str | None = None
        self._claude_version_known = False
        self._tool_defs: list[dict] | None = None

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
        if self.active and self.active.claude and self.active.claude.done:
            await self._claude_exited()
        try:
            reply = await self.game.poll()
        except RconUnavailable as e:
            if not self._unreachable:
                log.warning("game unreachable: %s (still polling; logged once per outage)", e)
                self._unreachable = True
            return
        except GameError as e:
            log.error("ap_poll failed: %s", e)
            return
        if self._unreachable:
            log.info("game reachable again")
            self._unreachable = False
        if self._pending_end and not await self._retry_pending_end(reply):
            return
        state, run_id = reply.get("state"), reply.get("run_id")
        if not self._startup_done:
            self._startup_done = True
            if self.resume_run is not None:
                await self._resume(state, run_id)
                return
            if await self._end_stale(state, run_id):
                return
        await self._handle(state, run_id, reply)

    async def _handle(self, state: str, run_id: str | None, reply: dict) -> None:
        a = self.active
        if a is not None:
            if state == protocol.TAKE_BACK and run_id == a.run_id:
                await self._end_run(a, "take_back")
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
            await self._start_run(run_id, reply.get("objective") or "")
        elif state in (protocol.RUNNING, protocol.TAKE_BACK) and run_id:
            reason = "take_back" if state == protocol.TAKE_BACK else "orphaned"
            log.warning("ending run %s that no Claude of ours is playing (%s)", run_id, reason)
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

    async def _resume(self, state: str, run_id: str | None) -> None:
        run = self.resume_run
        assert run is not None
        if state != protocol.RUNNING or run_id != run.run_id:
            raise ResumeError(
                f"cannot resume {run.dir_name}: the game reports state {state!r} with run "
                f"{run_id!r}, not the suspended run {run.run_id!r} (the run is resumable only "
                "while the game is still paused in it)")
        session = suspended_session(run)
        log.info("resuming run %s (Claude session %s)", run.dir_name, session)
        active = ActiveRun(run)
        self.active = active
        await self._launch(active, resume_session=session)

    # -------------------------------------------------------------- starting a run

    async def _start_run(self, run_id: str, objective: str) -> None:
        try:
            # the game's lineage id: kept by the game once set (its saves carry it); a fresh
            # map takes this random proposal (Claude's stored plans are keyed by it)
            setup = await self.game.setup(lineage_id=uuid.uuid4().hex)
        except (GameError, RconUnavailable) as e:
            log.error("ap_setup failed for run %s: %s; will retry", run_id, e)
            return
        setup = {k: v for k, v in setup.items() if k != "ok"}
        prompt = launcher.render_system_prompt(objective)
        meta = {"model": self.settings.claude_model,
                "claude_code_version": await self._get_claude_version(),
                "prompt_tools_sha256": launcher.prompt_tools_sha256(
                    prompt, await self._tool_definitions())}
        run = Run.create(self.settings.runs_dir, run_id, objective, setup, meta)
        log.info("run %s: objective %r", run.dir_name, objective)
        try:
            await self.game.start(run_id)
        except (GameError, RconUnavailable) as e:
            log.error("ap_start failed for run %s: %s", run_id, e)
            run.timeline.record("run_end", reason="start_failed", error=str(e), session_id=None)
            return
        active = ActiveRun(run)
        self.active = active
        await self._launch(active, resume_session=None)

    async def _launch(self, a: ActiveRun, resume_session: str | None) -> None:
        run, s = a.run, self.settings
        prompt = launcher.render_system_prompt(run.objective)
        prompt_path = run.dir / SYSTEM_PROMPT_FILE
        prompt_path.write_text(prompt, encoding="utf-8")
        cwd = work_dir(s, run)
        cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(cwd.iterdir()):
            log.warning("Claude's working dir %s is not empty", cwd)
        tools_game = GameClient(self.rcon, poll_interval_s=s.poll_interval_s,
                                give_up_s=s.unreachable_give_up_s)
        server = build_server(tools_game, run, s)
        a.http = McpHttpServer(server)
        try:
            await a.http.start()
            config_path = run.dir / MCP_CONFIG_FILE
            config_path.write_text(json.dumps(launcher.mcp_config(a.http.url), indent=2) + "\n",
                                   encoding="utf-8")
            if resume_session:
                sha = launcher.prompt_tools_sha256(prompt, await self._tool_definitions())
                changed = sha != run.setup.get("prompt_tools_sha256")
                if changed:
                    log.warning("run %s: system prompt or tools changed since the run started",
                                run.dir_name)
                run.timeline.record("run_resume", session_id=resume_session,
                                    prompt_tools_sha256=sha, prompt_tools_changed=changed)
            argv = launcher.claude_argv(s, config_path, prompt_path, run.objective,
                                        resume_session)
            a.claude = await launcher.ClaudeProcess.start(
                argv, launcher.claude_env(s), cwd, run.dir / TRANSCRIPT_FILE,
                stderr_path=run.dir / STDERR_FILE,
                on_event=lambda event: self._on_claude_event(a, event))
        except Exception as e:  # noqa: BLE001 - Claude can't be started: end the run cleanly
            log.error("run %s: could not start Claude Code: %s", run.dir_name, e)
            run.timeline.record("error", where="launch", message=f"{type(e).__name__}: {e}")
            await self._end_run(a, "launch_failed")
            return
        a.session_id = resume_session
        log.info("run %s: Claude Code playing; run dir %s", run.dir_name, run.dir)

    def _on_claude_event(self, a: ActiveRun, event: dict) -> None:
        if event.get("type") == "system" and event.get("subtype") == "init":
            a.session_id = event.get("session_id") or a.session_id
            tools = event.get("tools") or []
            servers = event.get("mcp_servers") or []
            a.run.timeline.record(
                "claude_init", session_id=event.get("session_id"), model=event.get("model"),
                claude_code_version=event.get("claude_code_version"), tools=tools,
                mcp_servers=servers, permission_mode=event.get("permissionMode"))
            not_game = [t for t in tools if not str(t).startswith("mcp__factorio__")]
            if not_game:
                log.warning("Claude Code reports tools beyond the game's: %s", not_game)
            if not any(str(t).startswith("mcp__factorio__") for t in tools):
                log.warning("Claude Code lists no factorio tools (MCP server status: %s)",
                            [(x.get("name"), x.get("status")) for x in servers
                             if isinstance(x, dict)])

    async def _get_claude_version(self) -> str | None:
        if not self._claude_version_known:
            self._claude_version = await launcher.claude_version(self.settings)
            self._claude_version_known = True
        return self._claude_version

    async def _tool_definitions(self) -> list[dict]:
        if self._tool_defs is None:
            server = build_server(GameClient(self.rcon), None, self.settings)  # type: ignore[arg-type]
            self._tool_defs = launcher.tool_definitions(await server.list_tools())
        return self._tool_defs

    # -------------------------------------------------------------- ending

    async def _claude_exited(self) -> None:
        a = self.active
        assert a is not None and a.claude is not None
        info = await a.claude.wait()
        session = info.session_id or a.session_id
        if info.code == 0:
            log.info("run %s: Claude Code finished", a.run.dir_name)
            await self._end_run(a, "claude_finished", exit_info=info)
            return
        await self._stop_http(a)
        a.claude, a.suspended, a.session_id = None, True, session
        a.run.timeline.record("run_end", reason="suspended", session_id=session,
                              exit_code=info.code, last_result=info.last_result)
        log.warning("run %s: Claude Code exited with code %d; the run is suspended and the game "
                    "stays paused. To resume: stop this companion (Ctrl-C), then run "
                    "`python -m autopilot resume %s`. Take back in the game ends the run.",
                    a.run.dir_name, info.code, a.run.dir_name)

    async def _end_run(self, a: ActiveRun, reason: str, *, send_end: bool = True,
                       exit_info: launcher.ExitInfo | None = None) -> None:
        """Kill Claude (if running), tell the mod, record run_end, stop the MCP server."""
        if exit_info is None and a.claude is not None:
            exit_info = await a.claude.kill()
        self.active = None
        fields: dict = {"session_id": (exit_info.session_id if exit_info else None)
                        or a.session_id}
        if exit_info is not None:
            fields.update(exit_code=exit_info.code, last_result=exit_info.last_result,
                          **launcher.verdict(exit_info.last_result))
        if send_end:
            await self._send_end(a.run_id, reason)
        a.run.timeline.record("run_end", reason=reason, **fields)
        await self._stop_http(a)
        log.info("run %s ended: %s", a.run.dir_name, reason)

    async def _stop_http(self, a: ActiveRun) -> None:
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
            if a.claude is not None and not a.suspended:
                log.info("stopping: ending run %s", a.run.dir_name)
                await self._end_run(a, "companion_stopped")
            else:
                log.info("stopping: run %s stays suspended for resume", a.run.dir_name)
                await self._stop_http(a)
                self.active = None
        elif self._pending_end:
            await self._send_end(*self._pending_end)
        await self.rcon.close()

