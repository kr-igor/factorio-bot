"""Building and running the isolated headless Claude Code (`claude -p`).

The argv and environment follow the "Launcher command" block in
docs/superpowers/specs/2026-12-08-assumption-check-results.md: own config dir, strict MCP config
with only the companion's `factorio` server, every built-in tool off, the game tools
pre-approved, no slash commands, no setting sources, our own system prompt file, and
ANTHROPIC_API_KEY removed so the session runs on the player's plan login. Never `--bare`.

Claude runs in an empty working directory per run; the MCP config and system prompt files live
in the run directory, outside it. Its stream-json output is copied line by line to
`transcript.jsonl` in the run directory. The transcript contains the account email (Claude Code
adds it to every session), so it is never logged.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import signal
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from autopilot.config import Settings

log = logging.getLogger(__name__)

MCP_TOOL_TIMEOUT_MS = "600000"
# Removed from Claude's environment: an API key (or token) there would bill the API instead of
# the player's plan.
REMOVED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# Also removed: every CLAUDECODE / CLAUDE_* variable inherited from the companion's own
# environment. When the companion is started from a shell inside Claude Code, these carry that
# session's id, messaging socket and settings, which must not reach the game's Claude.
INHERITED_CLAUDE_PREFIXES = ("CLAUDECODE", "CLAUDE_")
DISALLOWED_TOOLS = "Agent,Task,Skill"
ALLOWED_TOOLS = "mcp__factorio__*"
KILL_GRACE_S = 3.0
STREAM_LIMIT = 64 * 1024 * 1024  # one stream-json line can carry a large tool result

OBJECTIVE_COMPLETE = "OBJECTIVE COMPLETE"
GIVING_UP = "GIVING UP"


# ------------------------------------------------------------------ prompt and config files

def system_prompt_template() -> str:
    return (resources.files("autopilot") / "prompts" / "system.md").read_text(encoding="utf-8")


def render_system_prompt(objective: str) -> str:
    # replace, not format: the objective and the prompt may contain braces.
    return system_prompt_template().replace("{objective}", objective.strip())


def first_prompt(objective: str) -> str:
    return (f"Your objective: {objective.strip()}\n"
            "Start by observing (observe_self, scan), write a plan with notes_write, then act.")


RESUME_PROMPT = ("You were interrupted and have been restarted. The game is still paused where you "
                 "left it. Read your notes (notes_read), observe (observe_self), and carry on "
                 "with the objective.")


def mcp_config(url: str) -> dict:
    return {"mcpServers": {"factorio": {"type": "http", "url": url}}}


def tool_definitions(tools: Sequence[Any]) -> list[dict]:
    """Name, description and input schema of each MCP tool (as `list_tools` returns them)."""
    return sorted(({"name": t.name, "description": t.description or "",
                    "input_schema": t.input_schema} for t in tools), key=lambda d: d["name"])


def prompt_tools_sha256(system_prompt: str, tool_defs: list[dict]) -> str:
    blob = json.dumps({"system_prompt": system_prompt, "tools": tool_defs}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def verdict(text: str | None) -> dict:
    text = text or ""
    return {"objective_complete": OBJECTIVE_COMPLETE in text, "gave_up": GIVING_UP in text}


# ------------------------------------------------------------------ argv and env

def claude_command(settings: Settings) -> list[str]:
    b = settings.claude_bin
    return [b] if isinstance(b, (str, os.PathLike)) else [str(x) for x in b]


def claude_argv(settings: Settings, mcp_config_path: Path, system_prompt_path: Path,
                objective: str, resume_session: str | None) -> list[str]:
    prompt = RESUME_PROMPT if resume_session else first_prompt(objective)
    argv = [*claude_command(settings), "-p", prompt,
            "--output-format", "stream-json", "--verbose",
            "--strict-mcp-config", "--mcp-config", str(mcp_config_path),
            "--tools", "",
            "--allowedTools", ALLOWED_TOOLS,
            "--disallowedTools", DISALLOWED_TOOLS,
            "--disable-slash-commands",
            "--setting-sources", "",
            "--system-prompt-file", str(system_prompt_path)]
    if settings.claude_model:
        argv += ["--model", settings.claude_model]
    if resume_session:
        argv += ["--resume", resume_session]
    return argv


def claude_env(settings: Settings, base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in REMOVED_ENV and not k.startswith(INHERITED_CLAUDE_PREFIXES)}
    env["CLAUDE_CONFIG_DIR"] = str(settings.claude_config_dir)
    env["MCP_TOOL_TIMEOUT"] = MCP_TOOL_TIMEOUT_MS
    return env


async def claude_version(settings: Settings, timeout_s: float = 20.0) -> str | None:
    """`claude --version` (e.g. "2.1.339 (Claude Code)" -> "2.1.339"); None if it fails."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *claude_command(settings), "--version", env=claude_env(settings),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError as e:
        log.warning("cannot run %s --version: %s", claude_command(settings)[0], e)
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    text = out.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0 or not text:
        return None
    return text.split()[0]


# ------------------------------------------------------------------ the process

@dataclass
class ExitInfo:
    code: int
    session_id: str | None
    last_result: str | None
    killed: bool = False


class ClaudeProcess:
    """A running `claude -p`; stdout (stream-json) is copied to the transcript as it arrives.

    `on_event(event)` is called for every parsed stream-json event (the daemon records the init
    event on the timeline). `session_id` comes from the init event (or a later one that carries
    it); `last_result` is the final `result` event's text, else the last assistant text.
    """

    def __init__(self, proc: asyncio.subprocess.Process, transcript_path: Path,
                 on_event: Callable[[dict], None] | None):
        self.proc = proc
        self.transcript_path = Path(transcript_path)
        self.on_event = on_event
        self.session_id: str | None = None
        self.init: dict | None = None
        self.last_result: str | None = None
        self.result_event: dict | None = None
        self.killed = False
        self._reader = asyncio.create_task(self._read_stdout())

    @classmethod
    async def start(cls, argv: list[str], env: dict[str, str], cwd: Path, transcript_path: Path,
                    *, stderr_path: Path | None = None,
                    on_event: Callable[[dict], None] | None = None) -> ClaudeProcess:
        stderr = open(stderr_path, "ab") if stderr_path else asyncio.subprocess.DEVNULL
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=stderr, limit=STREAM_LIMIT,
                # Own process group: a Ctrl-C in the companion's terminal must not reach Claude;
                # the companion decides how Claude stops.
                start_new_session=True)
        finally:
            if stderr_path:
                stderr.close()
        log.info("Claude Code started (pid %d)", proc.pid)
        return cls(proc, transcript_path, on_event)

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def running(self) -> bool:
        return self.proc.returncode is None

    @property
    def done(self) -> bool:
        """Exited and its output fully read."""
        return self.proc.returncode is not None and self._reader.done()

    async def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        fd = os.open(self.transcript_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with open(fd, "ab") as transcript:
            while True:
                try:
                    line = await self.proc.stdout.readline()
                except ValueError:  # a line beyond STREAM_LIMIT: keep what we can
                    log.warning("Claude Code output line too long; truncated in the transcript")
                    line = b'{"type":"companion_note","note":"line too long, dropped"}\n'
                if not line:
                    break
                transcript.write(line if line.endswith(b"\n") else line + b"\n")
                transcript.flush()
                self._handle_line(line)

    def _handle_line(self, line: bytes) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        sid = event.get("session_id")
        if isinstance(sid, str) and sid:
            self.session_id = sid
        etype = event.get("type")
        if etype == "system" and event.get("subtype") == "init":
            self.init = event
        elif etype == "result":
            self.result_event = event
            if isinstance(event.get("result"), str):
                self.last_result = event["result"]
        elif etype == "assistant" and self.result_event is None:
            text = _assistant_text(event)
            if text:
                self.last_result = text
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:  # noqa: BLE001 - a recording bug must not stop the transcript
                log.exception("stream-json event handler failed")

    async def wait(self) -> ExitInfo:
        code = await self.proc.wait()
        await self._reader
        return ExitInfo(code, self.session_id, self.last_result, self.killed)

    def _signal(self, sig: int) -> None:
        try:
            os.killpg(self.proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                self.proc.send_signal(sig)
            except ProcessLookupError:
                pass

    async def kill(self, grace_s: float = KILL_GRACE_S) -> ExitInfo:
        """SIGTERM, then SIGKILL after `grace_s`; returns once it has exited."""
        if self.running:
            self.killed = True
            self._signal(signal.SIGTERM)
            try:
                await asyncio.wait_for(asyncio.shield(self.proc.wait()), grace_s)
            except asyncio.TimeoutError:
                log.warning("Claude Code ignored SIGTERM for %.1fs; killing it", grace_s)
                self._signal(signal.SIGKILL)
        return await self.wait()


def _assistant_text(event: dict) -> str:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return ""
    return "".join(c.get("text", "") for c in content
                   if isinstance(c, dict) and c.get("type") == "text")
