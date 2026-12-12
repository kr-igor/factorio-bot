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
Wiki (wiki.py): AUTOPILOT_WIKI_LOOKUPS (lookups per run for wiki_search and wiki together;
default 30, 0 turns both tools off).
Pacing: AUTOPILOT_PAUSE_WHILE_THINKING (1: the game pauses whenever no command runs; 0, the
default: it keeps running between commands, the player's decision of 2026-12-09; sent to the mod
with ap_start as the run option pause_while_thinking).
Objective check (judge.py): AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN (game minutes from the end of the
first 10-minute window to the start of the second; default 20; 0: one window only).
Rules and lessons (lessons.py, READ only): AUTOPILOT_LESSONS_FILE (default: lessons/LESSONS.md of the MAIN repo, found
with git rev-parse --git-common-dir, so a daemon in a worktree writes to the main repo).

`claude_bin` is the Claude Code executable: a path or name, or (in tests) a list such as
[sys.executable, "fake_claude.py"]; the launcher puts it in front of the arguments.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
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


def _player(value: str | None) -> str:
    v = (value or "claude").strip().lower()
    if v not in ("claude", "local", "codex"):
        raise ValueError(f"AUTOPILOT_PLAYER must be claude, local or codex, not {value!r}")
    return v


def _effort(value):
    """AUTOPILOT_EFFORT: one of EFFORTS, or unset/empty for Claude Code's default."""
    if not value:
        return None
    if value not in EFFORTS:
        raise ValueError(f"AUTOPILOT_EFFORT must be one of {', '.join(EFFORTS)}, got {value!r}")
    return value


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
    handoff_tokens: int = 100_000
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
    # keeps and compacts its own context, so the daemon's handoff never fires for it.
    player: str = "claude"

    def player_model(self) -> tuple[str | None, str]:
        """The model the chosen player uses, and the player kind: what the panel shows. Claude:
        claude_model (None: the account default, unnamed); local / codex: the model their own
        config would use (AUTOPILOT_LOCAL_MODEL / AUTOPILOT_CODEX_MODEL)."""
        if self.player == "local":
            from autopilot import localplayer
            return localplayer.Config().model, "local"
        if self.player == "codex":
            from autopilot import codexplayer
            return codexplayer.Config().model, "codex"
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
            "handoff_tokens": int(_non_negative(env, "AUTOPILOT_HANDOFF_TOKENS", 100_000)),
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
        }
        techs = env.get("AUTOPILOT_CHECKPOINT_TECHS")
        if techs is not None:
            kwargs["checkpoint_techs"] = tuple(t.strip() for t in techs.split(",") if t.strip())
        if "AUTOPILOT_RUNS_DIR" in env:
            kwargs["runs_dir"] = Path(env["AUTOPILOT_RUNS_DIR"]).expanduser()
        if "AUTOPILOT_CLAUDE_CONFIG_DIR" in env:
            kwargs["claude_config_dir"] = Path(env["AUTOPILOT_CLAUDE_CONFIG_DIR"]).expanduser()
        return cls(**kwargs)
