"""claude-autopilot's RCON bridge and run state against the real game (server-only harness).

There is no connected player on the test server, so Take over and the take-back keys are driven
through autopilot-devtools' dev_take_over / dev_press_input, which call the same Lua paths as the
GUI button and the linked custom inputs (via a test interface claude-autopilot adds only when
autopilot-devtools is active). What needs a real player (GUI, chat rejection, real key presses)
is on plumbing.md (docs/archive, git history).
"""
import json
import time
from pathlib import Path

import pytest

BUILTIN = {"base", "space-age", "quality", "elevated-rails", "recycler"}


def poll(h):
    r = h.rcon("ap_poll", {})
    assert r["ok"] is True, r
    return r


def end_any_run(h):
    r = poll(h)
    if r["state"] != "idle":
        assert h.rcon("ap_end", {"run_id": r["run_id"], "reason": "test_cleanup"})["ok"] is True


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def take_over(h, objective="chop a tree"):
    r = h.rcon("dev_take_over", {"objective": objective})
    assert r["ok"] is True, r
    return r["run_id"]


def ticks_advance(h, wait_s=0.4) -> bool:
    a = poll(h)["tick"]
    time.sleep(wait_s)
    return poll(h)["tick"] > a


# --- replies over real RCON ---

def test_poll_idle(h):
    r = poll(h)
    assert r["state"] == "idle" and r["paused"] is False
    assert isinstance(r["tick"], int)
    assert "run_id" not in r and "objective" not in r and "command" not in r


def test_setup_reports_real_seed_and_mods(h):
    r = h.rcon("ap_setup", {})
    assert r["ok"] is True, r
    assert r["seed"] == h.seed  # the harness's seed (ingame/seeds.md)
    assert r["map_settings"]["seed"] == h.seed
    assert isinstance(r["map_settings"]["autoplace_controls"], dict)
    mods = r["active_mods"]
    info = json.loads((Path(__file__).resolve().parents[2] / "mod" / "claude-autopilot" /
                       "info.json").read_text())
    assert mods["claude-autopilot"] == info["version"] == r["mod_version"]
    assert r["game_version"] == mods["base"] and r["game_version"].startswith("2.1.")
    assert set(mods) == BUILTIN | {"claude-autopilot", "autopilot-devtools"}


def test_start_and_end_without_a_run_are_no_run(h):
    assert h.rcon("ap_start", {"run_id": "run-1-1"})["error"] == "no_run"
    assert h.rcon("ap_end", {"run_id": "run-1-1", "reason": "x"})["error"] == "no_run"


def test_bad_args(h):
    for line in ("/ap_poll {not json", "/ap_poll 5", "/ap_start {}", '/ap_start {"run_id":7}',
                 '/ap_end {"run_id":"x"}'):
        r = h.rcon_raw(line)
        assert '"bad_args"' in r and '"ok":false' in r, (line, r)


def test_no_args_is_empty_object(h):
    assert '"state":"idle"' in h.rcon_raw("/ap_poll")


# --- the run lifecycle ---

def test_take_over_start_take_back_end(h):
    rid = take_over(h, "chop a tree")
    r = poll(h)
    assert r["state"] == "requested" and r["run_id"] == rid and r["objective"] == "chop a tree"
    assert r["paused"] is True and rid == f"run-{r['tick']}-0"
    assert not ticks_advance(h), "Take over must pause the game"

    assert h.rcon("ap_start", {"run_id": "other"})["error"] == "no_run"
    assert h.rcon("ap_start", {"run_id": rid}) == {"ok": True, "paused": True,
                                                   "pause_while_thinking": True}
    r = poll(h)
    assert r["state"] == "running" and r["paused"] is True

    h.rcon("dev_press_input", {})  # the run's player presses a movement key (while paused)
    r = poll(h)
    assert r["state"] == "take_back" and r["run_id"] == rid and r["paused"] is False
    assert ticks_advance(h), "take back must unpause the game"

    assert h.rcon("ap_end", {"run_id": rid, "reason": "take_back"}) == {"ok": True}
    r = poll(h)
    assert r["state"] == "idle" and r["paused"] is False and "run_id" not in r


def test_input_from_another_player_or_before_start_does_nothing(h):
    rid = take_over(h)
    h.rcon("dev_press_input", {})
    assert poll(h)["state"] == "requested"
    h.rcon("ap_start", {"run_id": rid})
    h.rcon("dev_press_input", {"player_index": 5})
    assert poll(h)["state"] == "running"


def test_second_take_over_is_refused(h):
    take_over(h, "first")
    r = h.rcon("dev_take_over", {"objective": "second"})
    assert r["ok"] is False and r["error"] == "busy"
    assert poll(h)["objective"] == "first"


def test_companion_ends_a_running_run(h):
    rid = take_over(h)
    h.rcon("ap_start", {"run_id": rid})
    assert h.rcon("ap_end", {"run_id": "other", "reason": "x"})["error"] == "no_run"
    assert h.rcon("ap_end", {"run_id": rid, "reason": "claude_finished"}) == {"ok": True}
    assert poll(h)["state"] == "idle"
    assert ticks_advance(h)


def test_empty_objective_refused(h):
    r = h.rcon("dev_take_over", {"objective": "   "})
    assert r["ok"] is False and r["error"] == "no_objective"
    assert poll(h)["state"] == "idle" and ticks_advance(h)


# --- the server log ---

def test_mod_loaded_and_no_script_errors(h):
    log = h.server_log(100000)
    assert "claude-autopilot" in log
    bad = [line for line in log.splitlines()
           if "[claude-autopilot]" in line
           or ("__claude-autopilot__" in line and "rror" in line)
           or "Error while running" in line]
    assert bad == [], "\n".join(bad)
