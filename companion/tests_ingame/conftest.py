"""In-game tests: run against an already-running harness (ingame/harness.py), never start or stop
the game themselves. Skipped unless AUTOPILOT_INGAME=1.

    cd companion && uv run python ../ingame/harness.py start
    cd companion && AUTOPILOT_INGAME=1 uv run pytest tests_ingame
"""
import importlib.util
import os
from pathlib import Path

import pytest

ENABLED = os.environ.get("AUTOPILOT_INGAME") == "1"
HARNESS_PY = Path(__file__).resolve().parents[2] / "ingame" / "harness.py"


def pytest_collection_modifyitems(config, items):
    if ENABLED:
        return
    skip = pytest.mark.skip(reason="in-game tests need AUTOPILOT_INGAME=1 and a running harness")
    for item in items:
        if Path(str(item.fspath)).parent == Path(__file__).parent:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def harness():
    spec = importlib.util.spec_from_file_location("ingame_harness", HARNESS_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    h = mod.Harness()
    if h._alive_pid("server") is None:
        pytest.fail("harness not running; start it with "
                    "`cd companion && uv run python ../ingame/harness.py start`")
    # Claude sees only charted chunks and the test server charts nothing by itself: chart as a
    # player's game does (~200 tiles around spawn) and around the test character wherever it
    # goes (dev_teleport, walks). Set-up only (autopilot-devtools).
    r = h.rcon("dev_chart", {"radius": CHART_RADIUS, "follow": FOLLOW_CHUNKS})
    assert r.get("ok") is True, r
    # The first console command of a game only gets the "achievements will be disabled" warning
    # and is not run: spend it here, so a test's first /silent-command (set-up via rcon_raw) runs.
    h.rcon_raw("/silent-command rcon.print('ok')")
    return h


CHART_RADIUS = 200
FOLLOW_CHUNKS = 2
