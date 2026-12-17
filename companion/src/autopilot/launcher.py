"""Building and running the isolated headless Claude Code (`claude -p`).

The argv and environment follow the "Launcher command" block in
2026-12-08-assumption-check-results.md (docs/archive, git history): own config dir, strict MCP config
with only the companion's `factorio` server, every built-in tool off, the game tools
pre-approved, no slash commands, no setting sources, our own system prompt file, and
ANTHROPIC_API_KEY removed so the session runs on the player's plan login. Never `--bare` (it
reads no OAuth login). Auto memory, CLAUDE.md files and bundled skills are switched off through
the environment (ISOLATION_ENV), auto memory also through a flag setting (FLAG_SETTINGS).

Isolation (player's rule: Claude's own notes and plans only, scoped to one game; nothing from
other games, the repo, the account or the people running it). The shared config dir holds the
account's synced skills and plugin marketplaces, so each session proves they are absent:
`instruction_files` lists CLAUDE.md-like files Claude Code could read from the working
directory, its parents or the config dir (checked before launch), and `isolation_problems` reads
the stream's init event: only `mcp__factorio__*` tools, only the `factorio` MCP server, no
skills, no slash commands, no plugin but Claude Code's own built-in ones, no memory paths, no
additional directories, the default output style. A run that fails either check is refused.

Claude Code's built-in plugins (`<name>@builtin`, path "builtin": telemetry, privacy, verbs,
agents-md, plugin-authoring on 2.1.339-340) ship inside the binary and are listed by every
session; no launch flag short of `--bare` turns them off (`--safe-mode` keeps them too, per
`claude --help`). They add no tools, skills or commands here (the init event shows none), so
they are allowed and recorded; any other plugin (a marketplace's, the account's, a
`--plugin-dir`) refuses the run.

Claude runs in an empty working directory per run; the MCP config and system prompt files live
in the run directory, outside it. Its stream-json output is copied line by line to
`transcript.jsonl` in the run directory. The transcript contains the account email (Claude Code
adds it to every session), so it is never logged.
"""
from __future__ import annotations

import re
import asyncio
import hashlib
import json
import logging
import os
import signal
import sys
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
# Set in Claude's environment (after the CLAUDE_* variables inherited from the companion's own
# are removed): names read from `claude` 2.1.340 itself (its help texts and settings messages).
ISOLATION_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
                 "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"}
# Files Claude Code reads as instructions from the working directory and each of its parents.
INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md",
                     ".claude/rules")
# ... and from its config dir (the user-level ones).
CONFIG_INSTRUCTION_FILES = ("CLAUDE.md", "rules", "agents", "commands", "output-styles")
# The same for auto memory as a flag setting (applies with --setting-sources ""; a key Claude
# Code does not know is ignored in print mode).
FLAG_SETTINGS = '{"autoMemoryEnabled":false}'
GAME_TOOL_PREFIX = "mcp__factorio__"
DISALLOWED_TOOLS = "Agent,Task,Skill"
ALLOWED_TOOLS = "mcp__factorio__*"
TOOL_SEARCH = "ToolSearch"  # Claude Code's on-demand tool loader: the one built-in tool allowed
KILL_GRACE_S = 3.0
STREAM_LIMIT = 64 * 1024 * 1024  # one stream-json line can carry a large tool result

OBJECTIVE_COMPLETE = "OBJECTIVE COMPLETE"
GIVING_UP = "GIVING UP"


# ------------------------------------------------------------------ prompt and config files

def system_prompt_template() -> str:
    return (resources.files("autopilot") / "prompts" / "system.md").read_text(encoding="utf-8")


# The prompt's {pacing} line: what the game does between Claude's calls (the run option
# pause_while_thinking sent with ap_start).
PACING_RUNNING = ("The game keeps running while you think: results describe the moment they "
                  "were taken, and the factory moves on between your calls. Your character "
                  "stands still between actions.")
PACING_PAUSED = "The game is paused while you think: nothing changes between your calls."


# Added to the planner's prompt only when the run has a different executor model (delegate.py).
DELEGATE_PARAGRAPH = (
    "`delegate` hands a routine task (walking, placing, fetching, filling, retrying) to an "
    "executor model, a cheaper one, and returns its short report. The executor has the same "
    "tools and rules, but actions, settings and reads only: no notes, goal, decide, research, "
    "lessons, scripts, space or combat strategy tools. Your own actions are refused while it "
    "works. Design, research, notes and goals stay with you.")
# Added with DELEGATE_PARAGRAPH when the planner is lean (Settings.planner_lean).
LEAN_PARAGRAPH = ("You have no walking, mining, crafting, fetching or filling tools: delegate "
                  "them, batched into one task with what to bring where.")


# Added to the planner's prompt when it has `look` (Settings.planner_look).
LOOK_PARAGRAPH = (
    "**Looking.** Leave digging to `look`: ask it a factual question (why a line is starved, "
    "what a belt carries, where an item is short) and a cheaper read-only model answers in a "
    "few lines. Read the overview (`area_status` with no area) yourself; a question that takes "
    "more than two reads is a `look`. Decide from the answer: the design stays yours.")


# Added to the planner's prompt when the run has area specialists (areas.py).
SPECIALISTS_PARAGRAPH = (
    "Areas of the factory have their own specialists: {areas}. Each owns its area, may design "
    "within it, keeps its own area notes, and starts with only that context. Hand an area's "
    "problems and goals to its specialist with `specialist` (an area, a task, a done "
    "condition) instead of working them yourself, for example: fuelling boilers or adding "
    "generation (power), choosing research and keeping labs fed (research), turrets and ammo "
    "(defence), robots, coverage and stocks (logistics), an existing line short of an "
    "ingredient (supply). You keep the factory's "
    "design, the production lines, the objective and the notebook. {auto}Read its report; "
    "give the next task or take over only if it reports BLOCKED.")
SPECIALISTS_AUTO = ("Alerts of an area (power short, research idle, defences low or attacked, "
                    "an item short) wake its specialist by themselves after your next call; "
                    "its report comes as `specialist` in that call's result. An alert its "
                    "specialist could not fix comes to you as `area_alerts` instead: yours to "
                    "decide. A shortage only new production fixes comes as `needs_production` "
                    "{item, verdict, detail}: build it. ")
# Added with SPECIALISTS_PARAGRAPH when supply is one of the areas (modules.py).
MODULES_PARAGRAPH = ("Register each part of the base you build (a smelting block, a science "
                     "line) with `modules`: a name, a box, what it makes and takes. Supply work "
                     "inside a module goes to a supply session for that module alone, with its "
                     "own notes; pass `module` to `specialist` or name positions in the task. ")


def render_system_prompt(objective: str, pause_while_thinking: bool = False,
                         split: bool = False, specialists: tuple = (),
                         specialist_auto: bool = True, lean: bool = False,
                         look: bool = False) -> str:
    # replace, not format: the objective and the prompt may contain braces (pacing first: the
    # objective is the player's text and is not looked into).
    pacing = PACING_PAUSED if pause_while_thinking else PACING_RUNNING
    text = (system_prompt_template().replace("{pacing}", pacing)
            .replace("{objective}", objective.strip()))
    if split:
        text += f"\n\n**Delegation.** {DELEGATE_PARAGRAPH}" + (
            f" {LEAN_PARAGRAPH}" if lean else "") + "\n"
    if specialists:
        para = SPECIALISTS_PARAGRAPH.replace("{areas}", ", ".join(specialists)).replace(
            "{auto}", (SPECIALISTS_AUTO if specialist_auto else "")
            + (MODULES_PARAGRAPH if "supply" in specialists else ""))
        text += f"\n\n**Specialists.** {para}\n"
    if look:
        text += f"\n\n{LOOK_PARAGRAPH}\n"
    return text


def render_look_prompt(pause_while_thinking: bool = False) -> str:
    pacing = PACING_PAUSED if pause_while_thinking else PACING_RUNNING
    return ((resources.files("autopilot") / "prompts" / "look.md")
            .read_text(encoding="utf-8").replace("{pacing}", pacing))


def render_specialist_prompt(area: str, pause_while_thinking: bool = False) -> str:
    from autopilot import areas
    pacing = PACING_PAUSED if pause_while_thinking else PACING_RUNNING
    return ((resources.files("autopilot") / "prompts" / "specialist.md")
            .read_text(encoding="utf-8").replace("{pacing}", pacing)
            .replace("{area}", area).replace("{guide}", areas.GUIDES[area]))


def render_executor_prompt(pause_while_thinking: bool = False) -> str:
    pacing = PACING_PAUSED if pause_while_thinking else PACING_RUNNING
    return ((resources.files("autopilot") / "prompts" / "executor.md")
            .read_text(encoding="utf-8").replace("{pacing}", pacing))


NOTES_ARE_A_RECORD = ("Your notes are a record of what you saw and did, not a verdict: check "
                      "what they say against the game and your tools before you rely on it.")


def first_prompt(objective: str) -> str:
    return (f"Your objective: {objective.strip()}\n"
            "Start by observing (observe_self, scan), write a plan with notes_write, then act. "
            "If your notes (notes_read) already hold earlier conclusions, they are a record to "
            "check, not a verdict.")


# The sentence of the handoff and resume prompts that `oriented` replaces by the state itself.
READ_AND_OBSERVE = ("Read your notes (notes_read), observe (observe_self), and carry on with the "
                    "objective.")
ORIENTED = ("Your notebook and the game's state now are below, read for you (notes_read, "
            "observe_self, spm, research, area_status): do not read them again; carry on with "
            "the objective.")
HANDOFF_PROMPT = ("This is a new session continuing the same run after a planned handoff: the previous "
                  "session's context was full. " + READ_AND_OBSERVE + " " + NOTES_ARE_A_RECORD)
HANDOFF_WORD = "HANDOFF"
HANDOFF_NOTICE = ("Your context is nearly full. Bring your notebook up to date now (notes_write: "
                  "state, components, open problems, next steps), then reply HANDOFF. A fresh "
                  "session continues from your notebook, and reads all of it: keep it short, "
                  "under 3 KB. Summarise, drop history.")


RESUME_PROMPT = ("You were interrupted and have been restarted; the game may have moved on since "
                 "your last result. " + READ_AND_OBSERVE + " " + NOTES_ARE_A_RECORD)
CAP_NAMES = {"max_wall_s": "wall-time", "max_tool_calls": "tool-call",
             "max_game_ticks": "game-time"}


def resume_prompt(reason: str | None = None, cap: dict | None = None,
                  checkpoint: str | None = None, check: dict | None = None,
                  text: str | None = None) -> str:
    """The first message of a resumed session: why it stopped (a cap, with the checkpoint it was
    saved as; the objective check's measured rate after a failed check) or RESUME_PROMPT after a
    crash."""
    if reason == "give_up_review":
        return text or GIVE_UP_REVIEW
    if reason == "continue":
        return text or CONTINUE_TEXT
    if reason == "objective_check_failed":
        from autopilot.judge import failure_text
        return failure_text(check or {})
    if reason != "capped":
        if checkpoint:
            return RESUME_PROMPT.replace(
                "; the game", f"; the game was saved as {checkpoint} when you stopped and", 1)
        return RESUME_PROMPT
    what = CAP_NAMES.get((cap or {}).get("cap"), "a")
    saved = f"The game was saved as {checkpoint} when you stopped and" if checkpoint \
        else "The game"
    return (f"Your run stopped at its {what} cap (used {(cap or {}).get('used')} of "
            f"{(cap or {}).get('limit')}); the cap has been raised and you have been restarted. "
            f"{saved} may have moved on since. " + READ_AND_OBSERVE + " " + NOTES_ARE_A_RECORD)


def oriented(prompt: str, status: str) -> str:
    """A handoff or resume prompt carrying the state (tools.FactorioServer.orientation) instead
    of asking for the reads; a prompt without READ_AND_OBSERVE is returned as it is."""
    if READ_AND_OBSERVE not in prompt or not status.strip():
        return prompt
    return prompt.replace(READ_AND_OBSERVE, ORIENTED, 1) + "\n\n" + status.strip() + "\n"


# ---- the give-up review (daemon.py): what the companion says when Claude replies "GIVING UP".
GIVE_UP_REVIEW = ("Your reason names work you can still do. A far patch, an outpost by belt or "
                  "rail, research, or fixing a supply is work, not a reason to stop. There is no "
                  "effort budget: hours of building across many sessions is the expected path. "
                  "Continue, "
                  "or if the game itself makes the objective impossible, give the measurement "
                  "that proves it.")
# Reasons that are honest blockers: no review, the give-up is accepted at once (matched on the
# lower-cased reason). A tool or game error that stops play, no character, the caps. Anything
# else is reviewed: when in doubt, review.
HONEST_BLOCKERS = ("no character", "no_character", "game_unreachable", "game unreachable",
                   "rcon", "tool error", "tool_error", "tool failed",
                   "internal_error", "server error", "cap reached", "tool-call cap",
                   "wall-time cap", "game-time cap", "max_tool_calls", "max_wall_s",
                   "max_game_ticks", "isolation", "mcp", "not connected", "tools are unavailable")


def give_up_reason(text: str | None) -> str:
    """What follows "GIVING UP" in Claude's final reply (":" and spaces dropped)."""
    text = text or ""
    i = text.find(GIVING_UP)
    return text[i + len(GIVING_UP):].lstrip(" :-\n\t").strip() if i >= 0 else text.strip()


def is_honest_blocker(reason: str) -> bool:
    low = reason.lower()
    return any(k in low for k in HONEST_BLOCKERS)


# Claude Code's message when the API's safeguards refuse a session's context.
SAFEGUARD_FLAG = "safeguards flagged"

CONTINUE_TEXT = ("You ended your turn without OBJECTIVE COMPLETE or GIVING UP, so the run goes on: "
                 "the objective is not verified yet. Continue with the next step toward it. No "
                 "progress report is needed: every reply calls a tool until one of those two "
                 "replies.")


def continue_text(objective: str) -> str:
    """The message that sends Claude back to work after an exit without a verdict."""
    return f"Your objective is: {objective.strip()}\n{CONTINUE_TEXT}"


def give_up_review_text(objective: str, reason: str, decision: dict | None = None) -> str:
    """The review message, written as the player would."""
    parts = [f"Your objective is: {objective.strip()}",
             f"You replied GIVING UP: {reason[:500]}"]
    if decision:
        opts = "; ".join(
            f"{o.get('name')}" + (f" ({json.dumps(o['numbers'], ensure_ascii=False)})"
                                  if o.get("numbers") else "")
            + (f": {o.get('why')}" if o.get("why") else "")
            for o in decision.get("options") or [] if isinstance(o, dict))
        parts.append(f"Your last recorded decision (decide) weighed: {opts}. You chose "
                     f"{decision.get('chosen')}: {decision.get('why')}")
    parts.append(GIVE_UP_REVIEW)
    parts.append(NOTES_ARE_A_RECORD)
    return "\n".join(parts)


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


_NEGATION = re.compile(r"\b(not|no|neither|nor|never|without)\b|n't\b", re.I)


def _said(text: str, token: str) -> bool:
    """`token` is said as the verdict: some occurrence whose sentence, before it, holds no
    negation. "This is not an OBJECTIVE COMPLETE or a GIVING UP" is neither (a live game ended
    on that sentence, taken as both)."""
    for m in re.finditer(re.escape(token), text):
        before = re.split(r"[.!?\n]", text[:m.start()])[-1]
        if not _NEGATION.search(before):
            return True
    return False


def verdict(text: str | None) -> dict:
    text = text or ""
    return {"objective_complete": _said(text, OBJECTIVE_COMPLETE),
            "gave_up": _said(text, GIVING_UP)}


# ------------------------------------------------------------------ argv and env

# The env setting that names the model of a player other than Claude Code.
PLAYER_MODEL_ENV = {"codex": "AUTOPILOT_CODEX_MODEL", "agy": "AUTOPILOT_AGY_MODEL",
                    "local": "AUTOPILOT_LOCAL_MODEL"}


def claude_command(settings: Settings) -> list[str]:
    if settings.player == "local":  # the own agent loop (localplayer.py), same argv subset
        return [sys.executable, "-m", "autopilot.localplayer"]
    if settings.player == "codex":  # OpenAI's Codex CLI behind the same argv (codexplayer.py)
        return [sys.executable, "-m", "autopilot.codexplayer"]
    if settings.player == "agy":  # Antigravity CLI (`agy`) behind the same argv (agyplayer.py)
        return [sys.executable, "-m", "autopilot.agyplayer"]
    b = settings.claude_bin
    return [b] if isinstance(b, (str, os.PathLike)) else [str(x) for x in b]


def claude_argv(settings: Settings, mcp_config_path: Path, system_prompt_path: Path,
                objective: str, resume_session: str | None,
                resume_text: str | None = None, extra: str = "",
                first_text: str | None = None, tool_search: bool = False) -> list[str]:
    """`extra`: the rules and this game's adjustments (lessons.prompt_section), appended to the
    first or resume prompt. `tool_search`: the game tools' schemas load on demand through
    Claude Code's ToolSearch (only their names are in the context at first; claude_env sets
    ENABLE_TOOL_SEARCH)."""
    prompt = ((resume_text or RESUME_PROMPT) if resume_session else (first_text or first_prompt(objective))) + extra
    argv = [*claude_command(settings), "-p", prompt,
            "--output-format", "stream-json", "--verbose",
            "--strict-mcp-config", "--mcp-config", str(mcp_config_path),
            "--tools", TOOL_SEARCH if tool_search else "",
            "--allowedTools", ALLOWED_TOOLS + ("," + TOOL_SEARCH if tool_search else ""),
            "--disallowedTools", DISALLOWED_TOOLS,
            "--disable-slash-commands",
            "--setting-sources", "",
            "--settings", FLAG_SETTINGS,
            "--system-prompt-file", str(system_prompt_path)]
    if settings.claude_model:
        argv += ["--model", settings.claude_model]
    if settings.effort:
        argv += ["--effort", settings.effort]
    if settings.autocompact_tokens:
        argv += ["--autocompact", str(max(100_000, settings.autocompact_tokens))]
    if resume_session:
        argv += ["--resume", resume_session]
    return argv


def claude_env(settings: Settings, base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in REMOVED_ENV and not k.startswith(INHERITED_CLAUDE_PREFIXES)}
    env["CLAUDE_CONFIG_DIR"] = str(settings.claude_config_dir)
    env["MCP_TOOL_TIMEOUT"] = MCP_TOOL_TIMEOUT_MS
    env.update(ISOLATION_ENV)
    if settings.player_model_id and settings.player in PLAYER_MODEL_ENV:  # the window's choice
        env[PLAYER_MODEL_ENV[settings.player]] = settings.player_model_id
    if settings.player == "codex" and settings.effort in ("low", "medium", "high"):
        env["AUTOPILOT_CODEX_EFFORT"] = settings.effort
    if settings.player == "agy" and settings.effort in ("low", "medium", "high"):
        env["AUTOPILOT_AGY_EFFORT"] = settings.effort
    if settings.model_base_url:  # an open-weights trial: a local endpoint, not the plan login
        env["ANTHROPIC_BASE_URL"] = settings.model_base_url
        env["ANTHROPIC_AUTH_TOKEN"] = "local"
    return env


# ------------------------------------------------------------------ isolation checks

def instruction_files(cwd: Path, config_dir: Path) -> list[str]:
    """CLAUDE.md-like files (and user-level rules, agents, commands, output styles) a session
    started in `cwd` with `config_dir` could read; each one found is a reason to refuse."""
    found = []
    d = Path(cwd).resolve()
    for folder in (d, *d.parents):
        for name in INSTRUCTION_FILES:
            if (folder / name).exists():
                found.append(str(folder / name))
    for name in CONFIG_INSTRUCTION_FILES:
        if (Path(config_dir) / name).exists():
            found.append(str(Path(config_dir) / name))
    return found


def _names(items: Any) -> list[str]:
    out = []
    for x in items if isinstance(items, list) else []:
        out.append(str(x.get("name") or x.get("source") or x) if isinstance(x, dict) else str(x))
    return out


def builtin_plugin(p: Any) -> bool:
    """A plugin that ships inside Claude Code (`<name>@builtin`, path "builtin")."""
    return (isinstance(p, dict) and p.get("path") == "builtin"
            and str(p.get("source", "")).endswith("@builtin"))


def isolation_problems(init: dict) -> list[str]:
    """What in a stream-json init event breaks the isolation rule (empty: none)."""
    problems = []
    tools = init.get("tools")
    if not isinstance(tools, list):
        problems.append("the init event lists no tools field")
        tools = []
    other = [str(t) for t in tools if not str(t).startswith(GAME_TOOL_PREFIX)
             and str(t) != TOOL_SEARCH]  # loads the game tools' schemas, nothing else
    if other:
        problems.append(f"tools beyond the game's: {', '.join(other)}")
    servers = [n for n in _names(init.get("mcp_servers")) if n != "factorio"]
    if servers:
        problems.append(f"MCP servers beyond factorio: {', '.join(servers)}")
    for key in ("skills", "slash_commands"):
        listed = _names(init.get(key))
        if listed:
            problems.append(f"{key}: {', '.join(listed)}")
    plugins = init.get("plugins")
    others = [p for p in plugins if not builtin_plugin(p)] if isinstance(plugins, list) else []
    if others:
        problems.append(f"plugins: {', '.join(_names(others))}")
    memory = init.get("memory_paths")
    if isinstance(memory, dict):
        on = sorted(k for k, v in memory.items() if v)
        if on:
            problems.append(f"memory: {', '.join(on)} memory is on")
    elif memory:
        problems.append("memory paths are listed")
    if init.get("additional_directories"):
        problems.append("additional directories are listed")
    style = init.get("output_style")
    if style not in (None, "default"):
        problems.append(f"output style {style!r}")
    return problems


def init_summary(init: dict) -> dict:
    """The init event's fields about what the session can use (never message text)."""
    return {"tools": init.get("tools") or [], "mcp_servers": init.get("mcp_servers") or [],
            "skills": init.get("skills"), "slash_commands": init.get("slash_commands"),
            "plugins": init.get("plugins"), "agents": init.get("agents"),
            "memory_paths": init.get("memory_paths"),
            "additional_directories": init.get("additional_directories"),
            "output_style": init.get("output_style")}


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
        log.info("player started (pid %d)", proc.pid)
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
                    log.warning("player output line too long; truncated in the transcript")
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
                log.warning("player ignored SIGTERM for %.1fs; killing it", grace_s)
                self._signal(signal.SIGKILL)
        return await self.wait()


def _assistant_text(event: dict) -> str:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return ""
    return "".join(c.get("text", "") for c in content
                   if isinstance(c, dict) and c.get("type") == "text")
