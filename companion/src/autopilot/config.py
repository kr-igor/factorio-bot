"""Settings from the environment.

RCON: FACTORIO_RCON_HOST, FACTORIO_RCON_PORT, FACTORIO_RCON_PASSWORD (when unset, the password is
read from ~/.local/share/claude-autopilot/rcon-password if that file exists, else it is empty),
AUTOPILOT_RCON_QUIET_S (a reply is complete after this long with no further packet; default 0.15).
Companion: AUTOPILOT_ACTION_CAP_S, AUTOPILOT_POLL_INTERVAL_S, AUTOPILOT_UNREACHABLE_GIVE_UP_S,
AUTOPILOT_RUNS_DIR,
AUTOPILOT_CLAUDE_CONFIG_DIR, AUTOPILOT_CLAUDE_BIN, AUTOPILOT_CLAUDE_MODEL (passed to Claude Code as --model; unset or empty:
DEFAULT_CLAUDE_MODEL, claude-sonnet-5-5, the player's choice of 2026-12-10).
Long runs (longrun.py): AUTOPILOT_MAX_WALL_S, AUTOPILOT_MAX_TOOL_CALLS, AUTOPILOT_MAX_GAME_TICKS
(the run's caps; unset or 0: no cap; copied into the run's setup.json when it starts, raised on
resume with `python -m autopilot resume <run> --max-...`), AUTOPILOT_CHECKPOINT_GAME_MIN (game
minutes between checkpoint saves, default 30; 0: none on a timer), AUTOPILOT_CHECKPOINT_TECHS
(comma-separated technologies whose research finishing saves a checkpoint; default: the green
science path, CHECKPOINT_TECHS).
Planner and executor (delegate.py): AUTOPILOT_PLANNER and AUTOPILOT_EXECUTOR, each
`[claude|codex|gemini|local:]model`, with AUTOPILOT_PLANNER_EFFORT and AUTOPILOT_EXECUTOR_EFFORT. The
planner defaults to AUTOPILOT_PLAYER / AUTOPILOT_CLAUDE_MODEL / AUTOPILOT_EFFORT (these name the
same thing; the PLANNER ones win); the executor defaults to the planner's model and effort, which
is no split: no `delegate` tool, the prompt unchanged. A different executor model, player or
effort turns the split on. AUTOPILOT_DELEGATE_YIELD_S (wall seconds a `delegate` call waits
before it yields, default 100), AUTOPILOT_DELEGATE_CONTINUE_S (wall seconds continue_command
waits for it, default 300, less when an alert comes) and AUTOPILOT_DELEGATE_GRACE_S (seconds the executor has to
report after its call budget is used, default 20).
Area specialists (areas.py): AUTOPILOT_SPECIALISTS ("all" or a comma list of power, research,
defence, logistics, supply; default none), AUTOPILOT_SPECIALIST (`[claude|codex|gemini|local:]model`; default the
executor's, else the planner's), AUTOPILOT_SPECIALIST_<AREA> (one area's own model, e.g.
AUTOPILOT_SPECIALIST_POWER=claude-sonnet-5-5) and AUTOPILOT_SPECIALIST_EFFORT, AUTOPILOT_SPECIALIST_AUTO (1, the
default: alerts wake them; 0: only the planner's `specialist` call), AUTOPILOT_SPECIALIST_COOLDOWN_S
(wall seconds after an area's session before an alert wakes it again, default 180) and
AUTOPILOT_SPECIALIST_CALLS (an alert's call budget and the least a specialist gets, default 200),
AUTOPILOT_SPECIALIST_CONTEXT (context tokens past which a specialist reports, default 150000).
Wiki (wiki.py): AUTOPILOT_WIKI_LOOKUPS (lookups per run for wiki_search and wiki together;
default 30, 0 turns both tools off).
Pacing: AUTOPILOT_PAUSE_WHILE_THINKING (1: the game pauses whenever no command runs; 0, the
default: it keeps running between commands, the player's decision of 2026-12-09; sent to the mod
with ap_start as the run option pause_while_thinking). The window's "Pause while thinking" box
shows it as its default and overrides it for the run it starts (kept in setup.json).
Objective check (judge.py): AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN (game minutes from the end of the
first 10-minute window to the start of the second; default 20; 0: one window only).
Rules and lessons (lessons.py, READ only): AUTOPILOT_LESSONS_FILE (default: lessons/LESSONS.md of the MAIN repo, found
with git rev-parse --git-common-dir, so a daemon in a worktree writes to the main repo).

`claude_bin` is the Claude Code executable: a path or name, or (in tests) a list such as
[sys.executable, "fake_claude.py"]; the launcher puts it in front of the arguments.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path


def data_dir() -> Path:
    """~/.local/share/claude-autopilot, resolved at call time (tests point HOME elsewhere)."""
    return Path.home() / ".local" / "share" / "claude-autopilot"


def password_file() -> Path:
    return data_dir() / "rcon-password"


def _read_password_file(path: Path) -> str:
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


# The model Claude Code plays with unless AUTOPILOT_CLAUDE_MODEL names another (passed as --model).
DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"


# Technologies on the way to green science at scale (the plan's research path through
# automation-2): finishing one saves a checkpoint.
CHECKPOINT_TECHS = ("automation", "electric-mining-drill", "logistics", "steel-processing",
                    "logistic-science-pack", "fast-inserter", "automation-2")


def _positive(env: Mapping[str, str], key: str, kind: type) -> float | int | None:
    """A cap from the environment: unset, empty or 0 means no cap; negative is an error."""
    raw = env.get(key, "").strip()
    if not raw:
        return None
    value = kind(float(raw)) if kind is int else kind(raw)
    if value < 0:
        raise ValueError(f"{key} must be >= 0, got {raw}")
    return value or None


def _flag(env: Mapping[str, str], key: str, default: bool) -> bool:
    """A boolean setting: 1 / true / yes / on or 0 / false / no / off; unset or empty is the
    default; anything else is an error."""
    raw = env.get(key, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{key} must be 0 or 1, got {env[key]!r}")


def _game_speed(env: Mapping[str, str]) -> float | None:
    """AUTOPILOT_GAME_SPEED: unset or empty leaves the game's speed alone; else 0.25..4."""
    raw = env.get("AUTOPILOT_GAME_SPEED", "").strip()
    if not raw:
        return None
    value = float(raw)
    if not 0.25 <= value <= 4:
        raise ValueError(f"AUTOPILOT_GAME_SPEED must be from 0.25 to 4, got {raw}")
    return value


def _non_negative(env: Mapping[str, str], key: str, default: float) -> float:
    """A float setting: unset or empty is the default; negative is an error."""
    raw = env.get(key, "").strip()
    if not raw:
        return default
    value = float(raw)
    if value < 0:
        raise ValueError(f"{key} must be >= 0, got {raw}")
    return value


EFFORTS = ("low", "medium", "high", "xhigh", "max")
# What the game window's Effort drop-down offers ("default": the companion's own effort).
WINDOW_EFFORTS = ("low", "medium", "high", "default")

# The window's Model drop-down when AUTOPILOT_MODEL_CHOICES is not set: (player, id, label).
DEFAULT_CHOICES = (("claude", "claude-fable-5-2", "Fable 5.2"),
                   ("claude", "claude-opus-5-5", "Opus 5.5"),
                   ("claude", "claude-sonnet-5-5", "Sonnet 5.5"),
                   ("claude", "claude-haiku-5-5", "Haiku 5.5"))
DEFAULT_CODEX_CHOICES = (("codex", "gpt-6.2-astra", "Codex Astra"),
                         ("codex", "gpt-6.2-sol", "Codex Sol"),
                         ("codex", "gpt-6-luna", "Codex Luna"))
# Antigravity CLI models (AUTOPILOT_AGY_MODELS / AUTOPILOT_GEMINI_MODELS, comma-separated `id[=label]`).
DEFAULT_AGY_CHOICES = (("agy", "gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
                       ("agy", "gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
                       ("agy", "gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)"))
PLAYERS = ("claude", "local", "codex", "agy")
PLAYER_ALIASES = {"gemini": "agy"}


def _norm_player(value: str) -> str:
    v = value.strip().lower()
    return PLAYER_ALIASES.get(v, v)


def _parse_choices(raw: str) -> list[dict]:
    """AUTOPILOT_MODEL_CHOICES: comma-separated `[player:]id[=label]` (player claude, local,
    codex, agy or gemini; default claude)."""
    out = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        player = "claude"
        head, _, label = item.partition("=")
        if ":" in head:
            player, _, head = head.partition(":")
            player = _norm_player(player)
        if player not in PLAYERS or not head.strip():
            raise ValueError(f"AUTOPILOT_MODEL_CHOICES: bad item {item!r} "
                             "(want [claude|local|codex|agy:]id[=label])")
        out.append({"id": head.strip(), "label": label.strip() or head.strip(), "player": player})
    return out


def default_choices(env: Mapping[str, str]) -> list[dict]:
    """The built-in list: the four Claude models; Codex Astra, Sol and Luna (and AUTOPILOT_CODEX_MODEL) when the codex binary is found; the
    Antigravity models (AUTOPILOT_AGY_MODELS / AUTOPILOT_GEMINI_MODELS, else Gemini 4 Hydrogen,
    and AUTOPILOT_AGY_MODEL) when the agy binary is found; the local model when any
    AUTOPILOT_LOCAL_* is set."""
    out = [{"id": i, "label": label, "player": p} for p, i, label in DEFAULT_CHOICES]
    if shutil.which(env.get("AUTOPILOT_CODEX_BIN") or "codex"):
        out += [{"id": i, "label": label, "player": p} for p, i, label in DEFAULT_CODEX_CHOICES]
        own = env.get("AUTOPILOT_CODEX_MODEL")
        if own and own not in {c["id"] for c in out}:
            out.append({"id": own, "label": f"Codex ({own})", "player": "codex"})
    if shutil.which(env.get("AUTOPILOT_AGY_BIN") or env.get("AUTOPILOT_GEMINI_BIN") or "agy"):
        listed = (env.get("AUTOPILOT_AGY_MODELS") or env.get("AUTOPILOT_GEMINI_MODELS") or "").strip()
        if listed:
            out += [dict(c, player="agy") for c in _parse_choices(listed)]
        else:
            out += [{"id": i, "label": label, "player": p} for p, i, label in DEFAULT_AGY_CHOICES]
        own = env.get("AUTOPILOT_AGY_MODEL") or env.get("AUTOPILOT_GEMINI_MODEL")
        if own and own not in {c["id"] for c in out}:
            out.append({"id": own, "label": f"Antigravity ({own})", "player": "agy"})
    if any(k.startswith("AUTOPILOT_LOCAL_") for k in env):
        model = env.get("AUTOPILOT_LOCAL_MODEL") or "default"
        out.append({"id": model, "label": f"Local model ({model})", "player": "local"})
    return out


def _player(value: str | None) -> str:
    v = _norm_player(value or "claude")
    if v not in PLAYERS:
        raise ValueError(f"AUTOPILOT_PLAYER must be claude, local, codex or agy, not {value!r}")
    return v


def _effort(value):
    """AUTOPILOT_EFFORT: one of EFFORTS, or unset/empty for Claude Code's default."""
    if not value:
        return None
    if value not in EFFORTS:
        raise ValueError(f"AUTOPILOT_EFFORT must be one of {', '.join(EFFORTS)}, got {value!r}")
    return value


def _split_from_env(env: Mapping[str, str]) -> dict:
    """AUTOPILOT_PLANNER / AUTOPILOT_EXECUTOR (`[player:]model`) and their _EFFORT settings, as
    Settings fields. A planner given here replaces AUTOPILOT_PLAYER, AUTOPILOT_CLAUDE_MODEL and
    AUTOPILOT_EFFORT; an executor left unset is the planner's own."""
    out: dict = {}

    def spec(key: str) -> tuple[str | None, str | None]:
        raw = env.get(key, "").strip()
        if not raw:
            return None, None
        head, sep, rest = raw.partition(":")
        norm = _norm_player(head)
        player, model = (norm, rest) if sep and norm in PLAYERS else (None, raw)
        return player, model.strip() or None

    p_player, p_model = spec("AUTOPILOT_PLANNER")
    if p_player or p_model:
        out["player"] = p_player or _player(env.get("AUTOPILOT_PLAYER"))
        if p_model:
            out["claude_model" if out["player"] == "claude" else "player_model_id"] = p_model
    if env.get("AUTOPILOT_PLANNER_EFFORT"):
        out["effort"] = _effort(env["AUTOPILOT_PLANNER_EFFORT"])
    e_player, e_model = spec("AUTOPILOT_EXECUTOR")
    out["executor_player"], out["executor_model_id"] = e_player, e_model
    if env.get("AUTOPILOT_EXECUTOR_EFFORT"):
        out["executor_effort"] = _effort(env["AUTOPILOT_EXECUTOR_EFFORT"])
    return out


def _player_model(raw: str) -> tuple[str | None, str | None]:
    """`[claude|local|codex|gemini|agy:]model` as (player or None, model or None)."""
    head, sep, rest = raw.partition(":")
    norm = _norm_player(head)
    if sep and norm in PLAYERS:
        return norm, rest.strip() or None
    return None, raw


def _specialists_from_env(env: Mapping[str, str]) -> dict:
    from autopilot import areas
    out: dict = {"specialists": areas.parse_areas(env.get("AUTOPILOT_SPECIALISTS")),
                 "specialist_auto": _flag(env, "AUTOPILOT_SPECIALIST_AUTO", True),
                 "specialist_cooldown_s": _non_negative(env, "AUTOPILOT_SPECIALIST_COOLDOWN_S",
                                                        180.0),
                 "specialist_calls": int(_non_negative(env, "AUTOPILOT_SPECIALIST_CALLS", 100)),
                 "specialist_context_tokens": int(_non_negative(
                     env, "AUTOPILOT_SPECIALIST_CONTEXT", 90_000)),
                 "planner_lean": _flag(env, "AUTOPILOT_PLANNER_LEAN", True),
                 "planner_look": _flag(env, "AUTOPILOT_LOOK", True),
                 "sub_tool_search": _flag(env, "AUTOPILOT_SUB_TOOL_SEARCH", True)}
    raw = env.get("AUTOPILOT_SPECIALIST", "").strip()
    if raw:
        out["specialist_player"], out["specialist_model_id"] = _player_model(raw)
    # AUTOPILOT_SPECIALIST_<AREA>: one area's own model (e.g. POWER=claude-sonnet-5-5)
    per_area = {area: _player_model(env[f"AUTOPILOT_SPECIALIST_{area.upper()}"].strip())
                for area in areas.AREAS
                if env.get(f"AUTOPILOT_SPECIALIST_{area.upper()}", "").strip()}
    if per_area:
        out["specialist_area_models"] = per_area
    if env.get("AUTOPILOT_SPECIALIST_EFFORT"):
        out["specialist_effort"] = _effort(env["AUTOPILOT_SPECIALIST_EFFORT"])
    return out


@dataclass
class Settings:
    rcon_host: str = "127.0.0.1"
    rcon_port: int = 27015
    rcon_password: str = ""
    # 0: a reply is its first packet (Factorio sends one per command); > 0: a reply is complete
    # once no further packet arrives for this long (rcon.py).
    rcon_quiet_s: float = 0.0
    action_cap_s: float = 120
    poll_interval_s: float = 0.25
    # A running action's ap_status poll (tools: wait_command). Short: an action's end is seen
    # within this much wall time; one poll is one RCON round trip (~2 ms) and ~0.1 ms of Lua.
    action_poll_s: float = 0.02
    # How long a tool call keeps retrying an unreachable game before it reports game_unreachable.
    unreachable_give_up_s: float = 5.0
    runs_dir: Path = None  # type: ignore[assignment]  # filled in __post_init__
    claude_config_dir: Path = None  # type: ignore[assignment]
    claude_bin: str | Sequence[str] = "claude"
    claude_model: str | None = DEFAULT_CLAUDE_MODEL
    # Claude Code's auto-compact window in tokens (--autocompact; its minimum is 100000).
    # Compacting near this size instead of 300k+ halves what every API call re-reads. 0: Claude Code's own.
    # Context size (tokens) past which Claude is asked to update its notebook and reply HANDOFF;
    # the daemon then starts a fresh session. 0: no handoffs. Hard limit: this + 40000.
    # Default 100000 (was 130000), from the measured cost of a session: the fixed part of the
    # context (system prompt, rules, tool list) is about 20k after the context cuts (it was 57k)
    # and a turn adds about 1.8k (result 0.4k, thinking and call 1.4k), so a session of N turns
    # holds F + 1.8k*N tokens and every turn re-reads all of it. At 130000 a session is 61
    # turns and re-reads 75k per turn on average; at 100000, 44 turns and 60k per turn (-20%),
    # at a handoff cost of about 3 calls per session (notes_read, observe_self, goal; 7% of 44
    # turns) plus the notebook's 1 to 1.5k tokens. Lower thresholds lose more to handoffs than
    # they save (70000: 28 turns, 11% in handoff calls, 45k per turn).
    # 80000 since the planner's tools load on demand (planner_tool_search): its fixed part F fell
    # from ~32k to ~15k, so at 80000 a session has more room than before at 100000 and
    # re-reads ~47k per turn instead of ~66k (live run 2026-12-13: 506 turns, 66k mean).
    handoff_tokens: int = 80_000
    # The planner's game tools load on demand too (AUTOPILOT_PLANNER_TOOL_SEARCH).
    planner_tool_search: bool = True
    # An executor is told to report past this many context tokens (AUTOPILOT_EXECUTOR_CONTEXT).
    executor_context_tokens: int = 60_000
    autocompact_tokens: int = 180_000
    # Claude Code's --effort (low, medium, high, xhigh, max); None: its default
    # (AUTOPILOT_EFFORT).
    effort: str | None = None
    # Long runs: caps (None: off) and checkpoint saves.
    max_wall_s: float | None = None
    max_tool_calls: int | None = None
    max_game_ticks: int | None = None
    checkpoint_game_min: float = 30
    checkpoint_techs: tuple[str, ...] = CHECKPOINT_TECHS
    # The objective check's second window starts this many game minutes after the first (0: off).
    objective_sustain_gap_min: float = 20
    # The run option sent with ap_start: pause the game whenever no command runs (True), or keep
    # it running between commands (False: the default, the player's decision of 2026-12-09).
    pause_while_thinking: bool = False
    # How many times a "GIVING UP" reply is sent back to Claude's session with a review message
    # (daemon.py) before the give-up is accepted (0: accepted at once).
    give_up_reviews: int = 2
    # Code-0 exits with neither OBJECTIVE COMPLETE nor GIVING UP resumed with CONTINUE_TEXT
    # (AUTOPILOT_CONTINUES; the daemon's environment default is 20, 0 here keeps tests plain).
    continues: int = 0
    # New sessions after the API flags a session (AUTOPILOT_FRESH_SESSIONS, default 3 per run).
    fresh_sessions: int = 3
    # The repo rules and lessons file (lessons.py), read only. None: the main working tree's lessons/LESSONS.md.
    lessons_file: Path | None = None
    # The official Factorio wiki (wiki.py): lookups per run, both tools counted (0: the tools are
    # off; AUTOPILOT_WIKI_LOOKUPS), and where fetched pages are kept for 7 days (None: a shared
    # wiki-cache directory under the data directory).
    wiki_lookups: int = 30
    # Who plays: "claude" (Claude Code, claude_bin) or "local" (autopilot.localplayer against an
    # OpenAI-compatible server; AUTOPILOT_LOCAL_* in localplayer.py). With local, the context it
    # reports is trimmed to AUTOPILOT_LOCAL_CONTEXT (60000), so set AUTOPILOT_HANDOFF_TOKENS
    # below that (about 50000) if handoffs are wanted; the default 100000 is not forced. "codex":
    # autopilot.codexplayer runs OpenAI's Codex CLI (AUTOPILOT_CODEX_* in codexplayer.py), which
    # keeps and compacts its own context, so the daemon's handoff never fires for it. "gemini":
    # autopilot.agyplayer runs Antigravity CLI `agy` (AUTOPILOT_AGY_* in agyplayer.py),
    # which reports per-step usage on assistant events and keeps its own context.
    player: str = "claude"
    # The model id a local / codex / agy player uses when the window chose it (None: its own env).
    player_model_id: str | None = None
    # The window's Model options [{id, label, player}] (AUTOPILOT_MODEL_CHOICES; None: the
    # built-in list, default_choices).
    model_choices: tuple | None = None
    # The executor (delegate.py); None: the same as the planner (these three together say so).
    # executor_model_id is a model id for whichever player runs it.
    executor_player: str | None = None
    executor_model_id: str | None = None
    executor_effort: str | None = None
    delegate_yield_s: float = 100.0
    delegate_continue_s: float = 300.0  # continue_command's wait for a running sub-session
    delegate_grace_s: float = 20.0
    delegate_min_calls: int = 25  # a planner's lower max_calls is raised to this
    # Warm sub-sessions (delegate.py): the next session of a slot (an area, `supply/<module>`,
    # "executor", "look") resumes the slot's last session when it ended normally less than
    # warm_s ago (under the sub-sessions' 5-minute prompt cache, daemon.SUB_SESSION_CACHE_TTL)
    # with a context under warm_max_context tokens, at most warm_max_reuses times in a row.
    # warm_s 0: every session starts fresh.
    warm_s: float = 270.0
    warm_max_context: int = 20_000  # past ~20k the carried history re-read costs more than the write saved
    warm_max_reuses: int = 8
    # Area specialists (areas.py): the areas on (none: no `specialist`, no alerts); their model
    # (None: the executor's, else the planner's).
    specialists: tuple = ()
    specialist_player: str | None = None
    specialist_model_id: str | None = None
    specialist_effort: str | None = None
    specialist_auto: bool = True
    specialist_cooldown_s: float = 180.0
    specialist_calls: int = 100  # an alert's budget, and the floor of the planner's
    # A specialist is told to report past this many context tokens (an executor: 0.6 x
    # handoff_tokens, 60k). Live run 2026-12-13: every specialist hit 60k after 25-40 calls,
    # mid-build; Haiku's window is 200k and its calls are cheap. 90k since the specialists play
    # on Sonnet: every call re-reads the context, so a 90k session costs twice a 45k one per call.
    specialist_context_tokens: int = 90_000
    # The executor's and specialists' game tools load on demand (Claude Code's ToolSearch):
    # their sessions start without every schema (AUTOPILOT_SUB_TOOL_SEARCH). Trial 13 Dec
    # (areas_power): a sub-session starts at 4.7k tokens instead of 18.6k, after 1-2 lookups.
    sub_tool_search: bool = True
    # One area's own (player, model) over specialist_player / specialist_model_id.
    specialist_area_models: dict = field(default_factory=dict)
    # With an executor, the planner has no hands-on tools (delegate.HANDS_TOOLS: walking, mining,
    # crafting, fetching, filling): a planner call costs ~16x an executor's (live run 2026-12-13:
    # 40% of the planner's calls were these). AUTOPILOT_PLANNER_LEAN=0 keeps them.
    planner_lean: bool = True
    # With an executor or specialists, the planner has `look`: a factual question about the
    # factory answered by a short read-only session on the specialists' model (delegate.py).
    # Live run 2026-12-13: 60% of the planner's 506 calls were reads, each re-reading ~66k
    # tokens of Opus context. AUTOPILOT_LOOK=0 turns it off.
    planner_look: bool = True

    def specialist_settings(self, area: str | None = None) -> Settings:
        """These settings for an area specialist's session: the area's own model when one is
        set, else the specialists' model, else the executor's, else the planner's."""
        base = self.executor_settings() or replace(
            self, executor_player=None, executor_model_id=None, executor_effort=None)
        own = self.specialist_area_models.get(area) if area else None
        s_player, s_model = own if own else (self.specialist_player, self.specialist_model_id)
        if not (s_player or s_model or self.specialist_effort):
            return base
        player = s_player or self.player
        changes: dict = {"player": player, "effort": self.specialist_effort or self.effort,
                         "executor_player": None, "executor_model_id": None,
                         "executor_effort": None}
        if s_model:
            if player == "claude":
                changes.update(claude_model=s_model, player_model_id=None)
            else:
                changes["player_model_id"] = s_model
        elif player != self.player:
            changes["player_model_id"] = None
        return replace(self, **changes)

    def executor_settings(self) -> Settings | None:
        """These settings for the executor session, or None when it would be the planner's own
        model, player and effort (no split)."""
        if not (self.executor_player or self.executor_model_id or self.executor_effort):
            return None
        player = self.executor_player or self.player
        changes: dict = {"player": player, "effort": self.executor_effort or self.effort,
                         "executor_player": None, "executor_model_id": None,
                         "executor_effort": None}
        if self.executor_model_id:
            if player == "claude":
                changes.update(claude_model=self.executor_model_id, player_model_id=None)
            else:
                changes["player_model_id"] = self.executor_model_id
        elif player != self.player:  # that player's own configured model
            changes["player_model_id"] = None
        ex = replace(self, **changes)
        if (ex.player, ex.player_model()[0], ex.effort) == \
                (self.player, self.player_model()[0], self.effort):
            return None
        return ex

    @property
    def split(self) -> bool:
        return self.executor_settings() is not None

    def choices(self) -> list[dict]:
        """The options the window offers: the configured list, plus the configured model itself
        when it is not in it."""
        out = [dict(c) for c in (self.model_choices if self.model_choices is not None
                                 else default_choices(os.environ))]
        model, kind = self.player_model()
        if model and not any(c["id"] == model and c["player"] == kind for c in out):
            out.insert(0, {"id": model, "label": model, "player": kind})
        return out

    def current_choice(self) -> dict:
        """What the window shows first: the configured model id and effort ("default": none)."""
        model, _ = self.player_model()
        ex_model = self.executor_model_id if self.executor_model_id and self.executor_settings() \
            else "same"
        ex_effort = self.executor_effort if self.executor_effort in ("low", "medium", "high") \
            and self.executor_settings() else "same"
        return {"id": model, "effort": self.effort if self.effort in WINDOW_EFFORTS else "default",
                "executor": ex_model, "executor_effort": ex_effort,
                "pause_while_thinking": bool(self.pause_while_thinking)}

    def for_choice(self, choice: dict | None) -> tuple[Settings | None, str | None]:
        """(these settings with the window's choice {model, effort, executor_model,
        executor_effort, pause_while_thinking} applied for one run, None) or (None, why it is
        refused). No choice: these settings; a key left out keeps its setting."""
        if not choice:
            return self, None
        model, effort = choice.get("model"), choice.get("effort")
        if effort is not None and effort not in WINDOW_EFFORTS:
            return None, f"Unknown effort {str(effort)[:40]!r}."
        changes: dict = {}
        pause = choice.get("pause_while_thinking")
        if pause is not None:
            if not isinstance(pause, bool):
                return None, "Pause while thinking must be on or off."
            changes["pause_while_thinking"] = pause
        if model is not None:
            matches = [c for c in self.choices() if c["id"] == model]
            if not matches:
                return None, f"Unknown model {str(model)[:60]!r}; the run did not start."
            c = next((c for c in matches if c["player"] == self.player), matches[0])
            changes["player"] = c["player"]
            if c["player"] == "claude":
                changes["claude_model"], changes["player_model_id"] = c["id"], None
            else:
                changes["player_model_id"] = c["id"]
        if effort not in (None, "default"):
            changes["effort"] = effort
        ex_model, ex_effort = choice.get("executor_model"), choice.get("executor_effort")
        if ex_effort is not None and ex_effort not in ("same", "low", "medium", "high"):
            return None, f"Unknown executor effort {str(ex_effort)[:40]!r}."
        if ex_model is not None:
            if ex_model == "same":
                changes.update(executor_player=None, executor_model_id=None)
            else:
                matches = [c for c in self.choices() if c["id"] == ex_model]
                if not matches:
                    return None, f"Unknown executor model {str(ex_model)[:60]!r}; the run did not start."
                changes.update(executor_player=matches[0]["player"], executor_model_id=ex_model)
        if ex_effort is not None:
            changes["executor_effort"] = None if ex_effort == "same" else ex_effort
        return replace(self, **changes), None

    def player_model(self) -> tuple[str | None, str]:
        """The model the chosen player uses, and the player kind: what the panel shows. Claude:
        claude_model (None: the account default, unnamed); local / codex / agy: the model their
        own config would use (AUTOPILOT_LOCAL_MODEL / AUTOPILOT_CODEX_MODEL /
        AUTOPILOT_AGY_MODEL)."""
        if self.player == "local":
            from autopilot import localplayer
            return self.player_model_id or localplayer.Config().model, "local"
        if self.player == "codex":
            from autopilot import codexplayer
            return self.player_model_id or codexplayer.Config().model, "codex"
        if self.player == "agy":
            from autopilot import agyplayer
            return self.player_model_id or agyplayer.Config().model, "agy"
        return self.claude_model, "claude"
    model_base_url: str | None = None  # a local Anthropic-compatible endpoint (open-weights trial)
    game_speed: float | None = None  # set at each run start (0.25..4); None: left as it is
    wiki_cache_dir: Path | None = None

    def __post_init__(self) -> None:
        if self.runs_dir is None:
            self.runs_dir = data_dir() / "runs"
        if self.claude_config_dir is None:
            self.claude_config_dir = data_dir() / "claude-config"
        self.runs_dir = Path(self.runs_dir)
        self.claude_config_dir = Path(self.claude_config_dir)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ
        password = env.get("FACTORIO_RCON_PASSWORD")
        if password is None:
            password = _read_password_file(password_file())
        kwargs: dict = {
            "rcon_host": env.get("FACTORIO_RCON_HOST", "127.0.0.1"),
            "rcon_port": int(env.get("FACTORIO_RCON_PORT", "27015")),
            "rcon_password": password,
            "rcon_quiet_s": float(env.get("AUTOPILOT_RCON_QUIET_S", "0")),
            "action_cap_s": float(env.get("AUTOPILOT_ACTION_CAP_S", "120")),
            "poll_interval_s": float(env.get("AUTOPILOT_POLL_INTERVAL_S", "0.25")),
            "action_poll_s": float(env.get("AUTOPILOT_ACTION_POLL_S", "0.02")),
            "unreachable_give_up_s": float(env.get("AUTOPILOT_UNREACHABLE_GIVE_UP_S", "5")),
            "claude_bin": env.get("AUTOPILOT_CLAUDE_BIN", "claude"),
            "claude_model": env.get("AUTOPILOT_CLAUDE_MODEL") or DEFAULT_CLAUDE_MODEL,
            "handoff_tokens": int(_non_negative(env, "AUTOPILOT_HANDOFF_TOKENS", 80_000)),
            "planner_tool_search": _flag(env, "AUTOPILOT_PLANNER_TOOL_SEARCH", True),
            "executor_context_tokens": int(_non_negative(env, "AUTOPILOT_EXECUTOR_CONTEXT",
                                                         60_000)),
            "autocompact_tokens": int(env.get("AUTOPILOT_AUTOCOMPACT_TOKENS", "180000")),
            "effort": _effort(env.get("AUTOPILOT_EFFORT")),
            "max_wall_s": _positive(env, "AUTOPILOT_MAX_WALL_S", float),
            "max_tool_calls": _positive(env, "AUTOPILOT_MAX_TOOL_CALLS", int),
            "max_game_ticks": _positive(env, "AUTOPILOT_MAX_GAME_TICKS", int),
            "checkpoint_game_min": float(env.get("AUTOPILOT_CHECKPOINT_GAME_MIN", "30")),
            "objective_sustain_gap_min": _non_negative(env, "AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN",
                                                       20.0),
            "pause_while_thinking": _flag(env, "AUTOPILOT_PAUSE_WHILE_THINKING", False),
            "lessons_file": Path(env["AUTOPILOT_LESSONS_FILE"]).expanduser()
            if env.get("AUTOPILOT_LESSONS_FILE") else None,
            "give_up_reviews": int(_non_negative(env, "AUTOPILOT_GIVE_UP_REVIEWS", 2)),
            "continues": int(_non_negative(env, "AUTOPILOT_CONTINUES", 20)),
            "fresh_sessions": int(_non_negative(env, "AUTOPILOT_FRESH_SESSIONS", 3)),
            "wiki_lookups": int(_non_negative(env, "AUTOPILOT_WIKI_LOOKUPS", 30)),
            "game_speed": _game_speed(env),
            "player": _player(env.get("AUTOPILOT_PLAYER")),
            "model_base_url": env.get("AUTOPILOT_MODEL_BASE_URL") or None,
            "delegate_yield_s": _non_negative(env, "AUTOPILOT_DELEGATE_YIELD_S", 100.0),
            "delegate_continue_s": _non_negative(env, "AUTOPILOT_DELEGATE_CONTINUE_S", 300.0),
            "delegate_grace_s": _non_negative(env, "AUTOPILOT_DELEGATE_GRACE_S", 20.0),
            "delegate_min_calls": int(_non_negative(env, "AUTOPILOT_DELEGATE_MIN_CALLS", 25)),
            "warm_s": _non_negative(env, "AUTOPILOT_WARM_S", 270.0),
            "warm_max_context": int(_non_negative(env, "AUTOPILOT_WARM_MAX_CONTEXT", 20_000)),
            "warm_max_reuses": int(_non_negative(env, "AUTOPILOT_WARM_MAX_REUSES", 8)),
            "model_choices": tuple(_parse_choices(env["AUTOPILOT_MODEL_CHOICES"]))
            if env.get("AUTOPILOT_MODEL_CHOICES") else tuple(default_choices(env)),
        }
        kwargs.update(_split_from_env(env))
        kwargs.update(_specialists_from_env(env))
        techs = env.get("AUTOPILOT_CHECKPOINT_TECHS")
        if techs is not None:
            kwargs["checkpoint_techs"] = tuple(t.strip() for t in techs.split(",") if t.strip())
        if "AUTOPILOT_RUNS_DIR" in env:
            kwargs["runs_dir"] = Path(env["AUTOPILOT_RUNS_DIR"]).expanduser()
        if "AUTOPILOT_CLAUDE_CONFIG_DIR" in env:
            kwargs["claude_config_dir"] = Path(env["AUTOPILOT_CLAUDE_CONFIG_DIR"]).expanduser()
        return cls(**kwargs)
