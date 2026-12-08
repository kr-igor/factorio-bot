import pytest

from autopilot.config import Settings
from autopilot.rcon import RconClient
from fake_game import FakeGame

PASSWORD = "test-password"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """Never read the player's real password file or settings during tests."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("FACTORIO_RCON_HOST", "FACTORIO_RCON_PORT", "FACTORIO_RCON_PASSWORD",
                 "AUTOPILOT_ACTION_CAP_S", "AUTOPILOT_POLL_INTERVAL_S", "AUTOPILOT_RUNS_DIR",
                 "AUTOPILOT_CLAUDE_CONFIG_DIR", "AUTOPILOT_CLAUDE_BIN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
async def fake_game():
    game = FakeGame(password=PASSWORD)
    await game.start()
    try:
        yield game
    finally:
        await game.stop()


@pytest.fixture
async def client(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD)
    await c.connect()
    try:
        yield c
    finally:
        await c.close()


@pytest.fixture
def settings(fake_game, tmp_path):
    return Settings(
        rcon_host="127.0.0.1",
        rcon_port=fake_game.port,
        rcon_password=PASSWORD,
        runs_dir=tmp_path / "runs",
        claude_config_dir=tmp_path / "claude-config",
    )
