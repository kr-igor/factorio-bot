import pytest
from pathlib import Path

from autopilot.config import Settings


def test_defaults_without_env_or_password_file():
    s = Settings.from_env()
    data = Path.home() / ".local/share/claude-autopilot"
    assert (s.rcon_host, s.rcon_port, s.rcon_password) == ("127.0.0.1", 27015, "")
    assert s.runs_dir == data / "runs"
    assert s.claude_config_dir == data / "claude-config"
    assert s.action_cap_s == 120 and s.poll_interval_s == 0.25 and s.claude_bin == "claude"


def test_password_from_file_when_env_unset():
    f = Path.home() / ".local/share/claude-autopilot/rcon-password"
    f.parent.mkdir(parents=True)
    f.write_text("from-file\n")
    assert Settings.from_env().rcon_password == "from-file"


def test_env_overrides(monkeypatch, tmp_path):
    f = Path.home() / ".local/share/claude-autopilot/rcon-password"
    f.parent.mkdir(parents=True)
    f.write_text("from-file\n")
    monkeypatch.setenv("FACTORIO_RCON_HOST", "10.0.0.2")
    monkeypatch.setenv("FACTORIO_RCON_PORT", "27100")
    monkeypatch.setenv("FACTORIO_RCON_PASSWORD", "from-env")
    monkeypatch.setenv("AUTOPILOT_ACTION_CAP_S", "30")
    monkeypatch.setenv("AUTOPILOT_RUNS_DIR", str(tmp_path / "r"))
    s = Settings.from_env()
    assert (s.rcon_host, s.rcon_port, s.rcon_password) == ("10.0.0.2", 27100, "from-env")
    assert s.action_cap_s == 30.0
    assert s.runs_dir == tmp_path / "r"


def test_settings_are_mutable_for_tests(settings):
    settings.action_cap_s = 0.3
    assert settings.action_cap_s == 0.3


def test_unreachable_give_up_setting(monkeypatch):
    assert Settings.from_env().unreachable_give_up_s == 5.0
    monkeypatch.setenv("AUTOPILOT_UNREACHABLE_GIVE_UP_S", "2.5")
    assert Settings.from_env().unreachable_give_up_s == 2.5


def test_claude_model_setting(monkeypatch):
    monkeypatch.delenv("AUTOPILOT_CLAUDE_MODEL", raising=False)
    assert Settings.from_env().claude_model == "claude-sonnet-5-5" == Settings().claude_model
    monkeypatch.setenv("AUTOPILOT_CLAUDE_MODEL", "claude-opus-5")
    assert Settings.from_env().claude_model == "claude-opus-5"
    monkeypatch.setenv("AUTOPILOT_CLAUDE_MODEL", "")  # empty: the default
    assert Settings.from_env().claude_model == "claude-sonnet-5-5"


def test_objective_sustain_gap_from_env():
    assert Settings.from_env({}).objective_sustain_gap_min == 20
    assert Settings.from_env({"AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN": "0"}
                             ).objective_sustain_gap_min == 0
    assert Settings.from_env({"AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN": "7.5"}
                             ).objective_sustain_gap_min == 7.5
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_OBJECTIVE_SUSTAIN_GAP_MIN": "-1"})


def test_pause_while_thinking_from_env():
    """The game keeps running between commands unless AUTOPILOT_PAUSE_WHILE_THINKING=1."""
    assert Settings().pause_while_thinking is False
    assert Settings.from_env({}).pause_while_thinking is False
    assert Settings.from_env({"AUTOPILOT_PAUSE_WHILE_THINKING": "0"}).pause_while_thinking is False
    assert Settings.from_env({"AUTOPILOT_PAUSE_WHILE_THINKING": "1"}).pause_while_thinking is True
    assert Settings.from_env({"AUTOPILOT_PAUSE_WHILE_THINKING": "true"}).pause_while_thinking
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_PAUSE_WHILE_THINKING": "maybe"})
