import sys
from pathlib import Path

import pytest

from autopilot.config import Settings
from autopilot.rcon import RconClient
from fake_claude import FakeClaude
from fake_game import PASSWORD, TEST_QUIET_S, FakeGame

FAKE_CLAUDE = Path(__file__).parent / "fake_claude.py"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """Never read the player's real password file or settings during tests."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("FACTORIO_RCON_HOST", "FACTORIO_RCON_PORT", "FACTORIO_RCON_PASSWORD",
                 "AUTOPILOT_ACTION_CAP_S", "AUTOPILOT_POLL_INTERVAL_S", "AUTOPILOT_RCON_QUIET_S",
                 "AUTOPILOT_ACTION_POLL_S",
                 "AUTOPILOT_UNREACHABLE_GIVE_UP_S", "AUTOPILOT_RUNS_DIR",
                 "AUTOPILOT_CLAUDE_CONFIG_DIR", "AUTOPILOT_CLAUDE_BIN",
                 "AUTOPILOT_CLAUDE_MODEL", "ANTHROPIC_API_KEY"):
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
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, quiet_s=TEST_QUIET_S)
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
        rcon_quiet_s=TEST_QUIET_S,
        runs_dir=tmp_path / "runs",
        claude_config_dir=tmp_path / "claude-config",
        lessons_file=tmp_path / "lessons" / "LESSONS.md",
    )


@pytest.fixture
def run(tmp_path):
    from autopilot.runs import Run
    return Run.create(tmp_path / "runs", "run-1", "chop a tree", {"seed": 1}, {"model": "m"})


@pytest.fixture
async def live_run(fake_game):
    """The fake game with a run taken over and started (actions are accepted)."""
    run_id = fake_game.press_take_over("chop a tree", run_id="run-1")
    fake_game.state = "running"
    fake_game.paused = True
    return run_id


@pytest.fixture
def game(client):
    from autopilot.game import GameClient
    return GameClient(client)


class ToolCaller:
    """Calls the MCP server's tools in-process through the SDK's client, as Claude Code would."""

    def __init__(self, server):
        self.server = server

    async def raw(self, name, arguments, **client_kwargs):
        from mcp import Client
        async with Client(self.server, **client_kwargs) as c:
            return await c.call_tool(name, arguments)

    async def call(self, name, arguments=None, **client_kwargs):
        import json
        result = await self.raw(name, arguments or {}, **client_kwargs)
        return json.loads(result.content[0].text)

    async def list_tools(self, listed=False):
        """The tools with their full descriptions and schemas (what `tool_help` returns); with
        listed=True, as tools/list publishes them (two tiers: tiers.py)."""
        from types import SimpleNamespace

        from mcp import Client
        async with Client(self.server) as c:
            published = (await c.list_tools()).tools
        if listed:
            return published
        return [SimpleNamespace(name=t.name, description=self.server._full[t.name][0],
                                input_schema=self.server._full[t.name][1]) for t in published]


@pytest.fixture
def tools(game, run, settings, live_run):
    from autopilot.tools import build_server
    settings.poll_interval_s = 0.02
    settings.unreachable_give_up_s = 1.0
    return ToolCaller(build_server(game, run, settings))


# ------------------------------------------------------------------ the daemon with fake Claude

@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    return FakeClaude(tmp_path, monkeypatch)


@pytest.fixture
def dsettings(settings):
    settings.claude_bin = [sys.executable, str(FAKE_CLAUDE)]
    settings.poll_interval_s = 0.02
    settings.unreachable_give_up_s = 1.0
    return settings


@pytest.fixture
async def daemon(dsettings):
    from autopilot.daemon import Daemon
    d = Daemon(dsettings)
    try:
        yield d
    finally:
        await d.shutdown()
