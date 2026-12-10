"""The game keeps running between commands (ap_start's pause_while_thinking = false, the player's
decision of 2026-12-09) against the real game (2.1.25), server-only: game ticks advance between
two observations with no command between, each observation is a snapshot at its tick, a furnace
smelts while no command runs, the character stands still between commands and while a command
is yielded (the runner turns walking and mining off: a character with no player keeps them),
and Take back still works."""
import time

from test_ingame_actions import (act, open_ground, poll, state, status, teleport, wait_end,
                                 wait_walked)
from test_ingame_place import h, stock  # noqa: F401  (h is a fixture: ends runs, removes builds)
from test_ingame_transfer import build


def start_running(h):
    r = h.rcon("dev_take_over", {"objective": "in-game running test"})
    assert r["ok"] is True, r
    s = h.rcon("ap_start", {"run_id": r["run_id"], "pause_while_thinking": False})
    assert s == {"ok": True, "paused": False, "pause_while_thinking": False}, s
    return r["run_id"]


def ticks_pass(h, wait_s=0.4) -> int:
    a = poll(h)["tick"]
    time.sleep(wait_s)
    return poll(h)["tick"] - a


def test_ticks_advance_between_two_observations_and_each_carries_its_tick(h):
    teleport(h, 0, 0)
    stock(h, stone_furnace=1)
    start_running(h)
    a = h.rcon("ap_observe_self", {})
    time.sleep(0.4)
    b = h.rcon("ap_observe_self", {})
    assert a["ok"] and b["ok"] and b["tick"] - a["tick"] >= 10, (a["tick"], b["tick"])
    unit = build(h, "f", "stone-furnace", 3, 0)
    p = a["position"]
    x, y = int(p["x"]), int(p["y"])
    area = {"x1": x - 8, "y1": y - 8, "x2": x + 8, "y2": y + 8}
    asks = [("ap_observe_self", {}), ("ap_scan", {"radius": 8}), ("ap_research", {}),
            ("ap_production", {"items": ["iron-plate"]}), ("ap_area_status", area),
            ("ap_pollution", {}), ("ap_tiles", area), ("ap_finished", {"recipe": "iron-plate"}),
            ("ap_map", {}), ("ap_ore_tiles", {"resource": "iron-ore", **area}),
            ("ap_world_context", area), ("ap_entity", {"unit_number": unit}),
            ("ap_can_place", {"name": "stone-furnace", "positions": [[x + 6, y + 6]]})]
    ticks = []
    for cmd, args in asks:
        r = h.rcon(cmd, args)
        assert r["ok"] is True, (cmd, r)
        assert isinstance(r.get("tick"), int), (cmd, sorted(r))
        ticks.append(r["tick"])
    assert ticks == sorted(ticks) and ticks[-1] > ticks[0], ticks  # the game ran meanwhile


def test_a_furnace_smelts_while_no_command_runs(h):
    teleport(h, 0, 0)
    stock(h, stone_furnace=1)
    start_running(h)
    unit = build(h, "f", "stone-furnace", 3, 0)
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {"iron-ore": 5, "coal": 2}})
    assert r["ok"] is True, r
    t0 = poll(h)["tick"]
    deadline = time.monotonic() + 15
    while True:
        e = h.rcon("ap_entity", {"unit_number": unit})
        plates = (e.get("inventories", {}).get("output") or {}).get("iron-plate", 0)
        if plates >= 2:
            break
        assert time.monotonic() < deadline, e
        time.sleep(0.3)
    p = poll(h)
    assert p["paused"] is False and "command" not in p  # no command ran meanwhile
    # smelting time passed with no command (t0 was read after the ore went in: the first plate
    # had started already)
    assert e["tick"] - t0 >= 192, (t0, e["tick"])


def test_the_character_stands_still_while_a_walk_is_yielded_and_after_it(h):
    start, goal = open_ground(h)
    start_running(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 3.0)
    y = h.rcon("ap_yield", {"command_id": "w1"})
    assert y["status"] == "yielded" and poll(h)["paused"] is False
    time.sleep(0.1)  # the tick the yield came in may still move
    pos = state(h)["position"]
    assert ticks_pass(h) >= 10
    assert state(h)["position"] == pos and status(h, "w1")["status"] == "yielded"
    assert h.rcon("ap_continue", {"command_id": "w1"})["status"] == "running"
    s = wait_end(h, "w1")
    assert s["status"] == "finished", s
    pos = state(h)["position"]
    assert ticks_pass(h) >= 10 and state(h)["position"] == pos
    assert state(h)["walking_state"]["walking"] is False


def test_the_character_mines_nothing_while_a_mine_is_yielded_and_after_it(h):
    teleport(h, 0, 0)
    trees = h.rcon("dev_find", {"what": "trees", "n": 1})
    tree = trees["trees"][0]
    teleport(h, tree["position"]["x"] - 2, tree["position"]["y"])
    start_running(h)
    act(h, "m1", "mine", {**tree["position"], "name": tree["name"]})
    y = h.rcon("ap_yield", {"command_id": "m1"})
    if y["status"] == "yielded":
        time.sleep(0.1)
        before = state(h)
        assert ticks_pass(h) >= 10
        after = state(h)
        assert after["wood"] == before["wood"], (before, after)
        assert after["mining_progress"] == before["mining_progress"], (before, after)
        assert h.rcon("ap_continue", {"command_id": "m1"})["status"] == "running"
    else:
        print("the tree fell before the yield arrived:", y["status"])
    s = wait_end(h, "m1")
    assert s["status"] == "finished", s
    st = state(h)
    assert st["mining_state"]["mining"] is False
    assert ticks_pass(h) >= 10 and state(h)["wood"] == st["wood"]


def test_take_back_while_the_game_runs(h):
    teleport(h, 0, 0)
    rid = start_running(h)
    act(h, "w1", "wait", {"ticks": 3000})
    h.rcon("dev_press_input", {})
    r = poll(h)
    assert r["state"] == "take_back" and r["paused"] is False
    s = status(h, "w1")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert h.rcon("ap_end", {"run_id": rid, "reason": "take_back"}) == {"ok": True}
    assert poll(h)["state"] == "idle" and ticks_pass(h) >= 10


def test_run_end_leaves_the_game_running(h):
    teleport(h, 0, 0)
    rid = start_running(h)
    act(h, "w1", "wait", {"ticks": 30})
    assert wait_end(h, "w1")["status"] == "finished"
    assert ticks_pass(h) >= 10
    assert h.rcon("ap_end", {"run_id": rid, "reason": "claude_finished"}) == {"ok": True}
    p = poll(h)
    assert p["state"] == "idle" and p["paused"] is False and ticks_pass(h) >= 10


def test_the_companion_default_runs_the_game_between_calls(h, tmp_path, monkeypatch):
    """The daemon with its default settings (AUTOPILOT_PAUSE_WHILE_THINKING unset) and fake
    Claude: ap_start carries pause_while_thinking false, and game time passes between two
    observations Claude makes with no action between."""
    import sys

    from autopilot.config import Settings
    from autopilot.runs import Run
    from test_ingame_long_run import FAKE_CLAUDE, FakeClaude, run_daemon

    monkeypatch.delenv("AUTOPILOT_PAUSE_WHILE_THINKING", raising=False)
    teleport(h, 0, 0)
    fake = FakeClaude(tmp_path, monkeypatch)
    s = Settings.from_env({"FACTORIO_RCON_PORT": str(h.rcon_port),
                           "FACTORIO_RCON_PASSWORD": h._password(),
                           "AUTOPILOT_RUNS_DIR": str(tmp_path / "runs"),
                           "AUTOPILOT_CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config"),
                           "AUTOPILOT_CHECKPOINT_GAME_MIN": "0",
                           "AUTOPILOT_POLL_INTERVAL_S": "0.05",
                           "AUTOPILOT_GIVE_UP_REVIEWS": "0"})  # one session: no review resume
    s.claude_bin = [sys.executable, str(FAKE_CLAUDE)]
    assert s.pause_while_thinking is False and s.rcon_port != 27015
    fake.set(session_id="ingame-running", steps=[{"call": "observe_self"}, {"sleep": 0.5},
                                                 {"call": "observe_self"}],
             result="GIVING UP: test")
    r = h.rcon("dev_take_over", {"objective": "stand and look"})
    assert r["ok"] is True, r
    seen = []

    def ended(d):
        if d.active is not None:
            seen.append(d.active)
        return bool(seen) and d.active is None

    run_daemon(s, ended)
    assert poll(h)["state"] == "idle"
    run = Run.open(s.runs_dir, r["run_id"])
    assert run.setup["pause_while_thinking"] is False
    looks = [e for e in run.timeline_entries() if e["kind"] == "tool_call"
             and e["tool"] == "observe_self"]
    assert len(looks) == 2, looks
    t1, t2 = looks[0]["result"]["tick"], looks[1]["result"]["tick"]
    assert t2 - t1 >= 10, (t1, t2)


def test_panel_model_shows_the_live_run_with_the_game_running(h):
    """pause_while_thinking off: the window model is the live run's (Thinking chip, Take back,
    goal and now lines), and Take back / the end return it to idle."""
    m = h.rcon("dev_panel", {})
    assert m["ok"] and m["model"]["status"]["key"] == "idle", m
    run_id = start_running(h)
    m = h.rcon("dev_panel", {})["model"]
    assert m["status"]["key"] == "thinking" and m["status"]["caption"].startswith("Thinking"), m
    assert m["action"]["caption"] == "Take back" and m["action"]["enabled"] is True, m
    assert m["goal"] and m["now"], m
    h.rcon("ap_end", {"run_id": run_id, "reason": "claude_finished"})
    m = h.rcon("dev_panel", {})["model"]
    assert m["status"]["key"] == "idle" and m["action"]["caption"] == "Take over", m
