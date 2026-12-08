"""Settings from the environment.

RCON: FACTORIO_RCON_HOST, FACTORIO_RCON_PORT, FACTORIO_RCON_PASSWORD (when unset, the password is
read from ~/.local/share/claude-autopilot/rcon-password if that file exists, else it is empty),
AUTOPILOT_RCON_QUIET_S (a reply is complete after this long with no further packet; default 0.15).
Companion: AUTOPILOT_ACTION_CAP_S, AUTOPILOT_POLL_INTERVAL_S, AUTOPILOT_UNREACHABLE_GIVE_UP_S,
AUTOPILOT_RUNS_DIR,
AUTOPILOT_CLAUDE_CONFIG_DIR, AUTOPILOT_CLAUDE_BIN, AUTOPILOT_CLAUDE_MODEL (unset: the account's
default model; set: passed to Claude Code as --model).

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


@dataclass
class Settings:
    rcon_host: str = "127.0.0.1"
    rcon_port: int = 27015
    rcon_password: str = ""
    # A reply is complete once no further packet arrives for this long (Factorio has no end marker).
    rcon_quiet_s: float = 0.15
    action_cap_s: float = 120
    poll_interval_s: float = 0.25
    # How long a tool call keeps retrying an unreachable game before it reports game_unreachable.
    unreachable_give_up_s: float = 5.0
    runs_dir: Path = None  # type: ignore[assignment]  # filled in __post_init__
    claude_config_dir: Path = None  # type: ignore[assignment]
    claude_bin: str | Sequence[str] = "claude"
    claude_model: str | None = None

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
            "rcon_quiet_s": float(env.get("AUTOPILOT_RCON_QUIET_S", "0.15")),
            "action_cap_s": float(env.get("AUTOPILOT_ACTION_CAP_S", "120")),
            "poll_interval_s": float(env.get("AUTOPILOT_POLL_INTERVAL_S", "0.25")),
            "unreachable_give_up_s": float(env.get("AUTOPILOT_UNREACHABLE_GIVE_UP_S", "5")),
            "claude_bin": env.get("AUTOPILOT_CLAUDE_BIN", "claude"),
            "claude_model": env.get("AUTOPILOT_CLAUDE_MODEL") or None,
        }
        if "AUTOPILOT_RUNS_DIR" in env:
            kwargs["runs_dir"] = Path(env["AUTOPILOT_RUNS_DIR"]).expanduser()
        if "AUTOPILOT_CLAUDE_CONFIG_DIR" in env:
            kwargs["claude_config_dir"] = Path(env["AUTOPILOT_CLAUDE_CONFIG_DIR"]).expanduser()
        return cls(**kwargs)
