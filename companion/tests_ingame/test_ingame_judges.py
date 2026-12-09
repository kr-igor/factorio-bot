"""The judges against the real game (server-only; green-science plan, Task 13):

- dev_science_check: machines built by the run (build_plan, tagged by their build events) are
  counted as placed by the run, the blueprint paste's revived copy (dev_blueprint_paste +
  dev_revive_ghosts, set-up for the copy check) is not; the pasted module keeps its recipes and
  makes what the original makes (production doubles);
- the companion's objective check (judge.objective_check) on the real game: `wait` through the
  window, products_finished before and after, passed / failed against the target;
- dev_pollution_report: attacks and losses counted from the enemy force's hits, polluted chunks
  and spawners standing in pollution.

The module (a test fixture, never shown to Claude): a trunk belt fed copper plates and gears
(dev_e2e_trunk, script power), two assembling machines 2 on automation-science-pack below it,
each with an inserter in from the belt, an inserter out into a chest, a small pole.
"""
import asyncio
import sys
import time
from pathlib import Path

import pytest

from autopilot.game import GameClient
from autopilot.judge import RateTarget, objective_check
from autopilot.rcon import RconClient
from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_place import stock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ingame"))
import scenarios as sc  # noqa: E402

PACK = "automation-science-pack"
TRUNK_X, TRUNK_Y = 10, -90      # clear of the other tests' slots and the e2e fixture
N = 2
X0 = TRUNK_X + sc.MODULE_DX
W = sc.PITCH * N
PER_MACHINE = 0.15              # an assembling machine 2 on a 5 s recipe at speed 0.75


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 4})
    yield harness
    harness.rcon("dev_speed", {"speed": 1})
    end_any_run(harness)


def windows(h, specs, seconds):
    return sc.science_windows(h, specs, seconds=seconds, timeout_s=seconds * 2 + 60)


@pytest.fixture
def module(h):
    """The module built by a run's build_plan on a fresh trunk; the run ended (the game runs)."""
    for t in sc.RESEARCH:
        assert h.rcon("dev_research", {"technology": t})["ok"] is True
    r = h.rcon("dev_e2e_trunk", {"x": TRUNK_X, "y": TRUNK_Y, "length": sc.MODULE_DX + 4 * W + 4,
                                 "lanes": sc.LANES[PACK]})
    assert r["ok"] is True, r
    teleport(h, X0, TRUNK_Y - 3)
    stock(h, assembling_machine_2=N, inserter=2 * N, wooden_chest=N, small_electric_pole=N)
    start_run(h)
    plan = sc.module(X0, TRUNK_Y, PACK, N)
    act(h, "judge-build", "build_plan", {"entities": plan["entities"]})
    s = wait_end(h, "judge-build", timeout_s=60)
    assert s["status"] == "finished", s
    yield {"bbox": {"x1": X0, "y1": TRUNK_Y + 1, "x2": X0 + W, "y2": TRUNK_Y + 7}}
    end_any_run(h)
    h.rcon("dev_e2e_trunk", {"x": TRUNK_X, "y": TRUNK_Y, "length": sc.MODULE_DX + 4 * W + 4,
                             "clear_only": True})


def test_science_check_and_the_blueprint_copy(h, module):
    end_any_run(h)  # the game runs on its own now
    bbox = module["bbox"]
    windows(h, [{"item": PACK, **bbox}], 30)  # warm up: the belt and the machines fill
    before = windows(h, [{"item": PACK, **bbox}], 120)[0]
    m = before["machines"]
    print("before", before)
    assert m["total"] == N and m["placed_by_run"] == N and m["not_placed_by_run"] == 0
    assert before["rate_per_s"] == pytest.approx(N * PER_MACHINE, rel=0.1)
    assert before["production"]["produced"] >= before["products"]  # stats count the same crafts

    paste = h.rcon("dev_blueprint_paste", {**bbox, "dx": W, "dy": 0})
    print("paste", paste)
    assert paste["ok"] is True and paste["offset"] == {"x": W, "y": 0}
    assert paste["blueprinted"] == 5 * N and paste["ghosts"] == 5 * N
    revive = h.rcon("dev_revive_ghosts", paste["pasted"])
    assert revive["revived_count"] == 5 * N and revive["failed_count"] == 0, revive
    windows(h, [{"item": PACK, **paste["pasted"]}], 30)
    orig, copy = windows(h, [{"item": PACK, **bbox}, {"item": PACK, **paste["pasted"]}], 120)
    print("after", orig, copy)
    assert copy["machines"]["total"] == N and copy["machines"]["placed_by_run"] == 0
    assert copy["rate_per_s"] >= 0.95 * before["rate_per_s"]
    assert orig["rate_per_s"] + copy["rate_per_s"] >= sc.COPY_MIN_RATIO * before["rate_per_s"]
    whole = windows(h, [{"item": PACK}], 30)[0]
    assert whole["machines"]["total"] >= 2 * N


def test_bad_args(h):
    for args in ({"item": "no-such-item"}, {"item": PACK, "seconds": 0},
                 {"item": PACK, "x1": 5, "y1": 0, "x2": 1, "y2": 3}, {"id": 999999}):
        assert h.rcon("dev_science_check", args)["error"] == "bad_args", args
    assert h.rcon("dev_revive_ghosts", {})["error"] == "bad_args"
    assert h.rcon("dev_blueprint_paste", {"x1": 0, "y1": 0, "x2": 4, "y2": 4,
                                          "dx": 1.5, "dy": 0})["error"] == "bad_args"


def test_companion_objective_check_on_the_real_game(h, module):
    async def check(per_s):
        client = RconClient("127.0.0.1", h.rcon_port, h._password(), quiet_s=0.05)
        await client.connect()
        try:
            game = GameClient(client, poll_interval_s=0.05)
            return await objective_check(game, RateTarget(PACK, PACK, per_s, "test"),
                                         window_s=60, cap_s=10, poll_interval_s=0.05)
        finally:
            await client.close()

    # the run is live and paused: the check's own waits run the game
    act(h, "judge-warm", "wait", {"ticks": 1800})
    wait_end(h, "judge-warm", timeout_s=60)
    t0 = h.rcon("ap_poll", {})["tick"]
    ok = asyncio.run(check(0.2))
    print("check", ok)
    assert ok["status"] == "passed" and ok["ticks"] == 3600
    assert ok["measured_per_s"] == pytest.approx(N * PER_MACHINE, rel=0.15)
    assert ok["machines"] == N and ok["products_per_craft"] == 1
    p = h.rcon("ap_poll", {})
    assert p["paused"] is True and p["tick"] >= t0 + 3600  # paused again after the window
    bad = asyncio.run(check(1.0))
    assert bad["status"] == "failed" and bad["needed"] == pytest.approx(57.0)


def test_pollution_report_counts_attacks_losses_and_polluted_spawners(h):
    r = h.rcon("dev_pollution_report", {"reset": True})
    assert r["ok"] is True and {"total", "chunks", "polluted_chunks", "spawners", "evolution",
                                "attacks"} <= set(r)
    zero = h.rcon("dev_pollution_report", {})["attacks"]
    assert (zero["hits"], zero["attacked"], zero["lost"]) == (0, 0, 0)
    u = h.rcon("dev_place", {"name": "wooden-chest", "positions": [{"x": 40.5, "y": -40.5},
                                                                   {"x": 42.5, "y": -40.5}]})
    a, b = u["unit_numbers"]
    h.rcon("dev_damage", {"unit_number": a, "amount": 5})
    h.rcon("dev_damage", {"unit_number": a, "amount": 5})
    h.rcon("dev_kill", {"unit_number": b, "force": "enemy"})
    h.rcon("dev_remove", {"unit_numbers": [a]})
    sp = h.rcon("dev_scene_spawner", {"pollution": 80})
    try:
        r = h.rcon("dev_pollution_report", {})
        print(r)
        att = r["attacks"]
        assert att["hits"] == 2 and att["attacked"] == 1 and att["lost"] == 1
        assert att["lost_by_name"] == {"wooden-chest": 1}
        assert r["spawners"]["count"] >= 1 and r["spawners"]["polluted"] >= 1
        assert r["polluted_chunks"] >= 1 and r["farthest"]["distance"] > 0
        assert r["spawners"]["nearest_polluted"]["name"] == "biter-spawner"
        assert isinstance(r["evolution"].get("factor"), (int, float))
    finally:
        h.rcon("dev_scene_clear", {})
        h.rcon("dev_pollution_report", {"reset": True})
    assert sp["ok"] is True
