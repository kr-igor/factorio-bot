import time

import pytest


def test_ping_and_game_runs(harness):
    a = harness.rcon("dev_ping")
    assert a["ok"] is True and isinstance(a["tick"], int)
    time.sleep(0.5)
    b = harness.rcon("dev_ping")
    assert b["tick"] > a["tick"], "server should not be paused (auto_pause off)"


def test_test_character_present(harness):
    r = harness.rcon("dev_character")
    assert r["ok"] is True
    ch = r["character"]
    assert ch["surface"] == "nauvis" and ch["health"] > 0
    assert harness.rcon("dev_ping")["test_character"]["unit_number"] == ch["unit_number"]


def test_bad_args_rejected(harness):
    assert harness.rcon("dev_dump", {"what": "nope"})["error"] == "bad_args"
    assert harness.rcon("dev_screenshot", {"path": "../escape.png"})["error"] == "bad_args"


def test_test_player_and_screenshot(harness):
    if harness._alive_pid("client") is None:
        pytest.skip("no test client running (server-only harness); screenshots need the client")
    player = harness.test_player()
    assert player is not None and player.get("character"), player
    path = harness.screenshot("smoke")
    assert path.exists() and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
