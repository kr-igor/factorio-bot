"""The judges against the real game (server-only; green-science plan, Task 13):

- dev_science_check: machines built by the run (build_plan, tagged by their build events) are
  counted as placed by the run, the blueprint paste's revived copy (dev_blueprint_paste +
  dev_revive_ghosts, set-up for the copy check) is not; the pasted module keeps its recipes and
  makes what the original makes (production doubles);
- the companion's objective check (judge.objective_check) on the real game: `wait` through the
  window, products_finished before and after, passed / failed against the target; with a gap,
  the gap and a second window run with `wait` too, each window with its own statuses;
- dev_pollution_report: attacks and losses counted from the enemy force's hits, polluted chunks
  and spawners standing in pollution;
- the blueprint copy check (scenarios.blueprint_copy_check) on a module whose belt input crosses
  its edge: a free spot found, the input's lanes read, the paste fed the same lanes from
  devtools sources and powered by script, reaching the plan's rate alone;
- dev_free_spot: a player building in the way moves the spot; uncharted land is never chosen.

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


COPY_TRUNK_X, COPY_TRUNK_Y = 10, -130  # the copy-check module's own trunk, apart from the above


@pytest.fixture
def belt_module(h):
    """A module with its own belt (a belt input crossing its edge; an underground pair in it): a
    trunk (dev_e2e_trunk, copper plates on the left lane, gears on the right) ends just west of
    it and runs into the module's belt; two assembling machines 2 on red science below that belt. Built by a run's
    build_plan; the run ended (the game runs)."""
    for t in sc.RESEARCH:
        assert h.rcon("dev_research", {"technology": t})["ok"] is True
    x0 = COPY_TRUNK_X + sc.MODULE_DX
    # the module's ground first (clear_only clears 8 tiles west of x too), then the trunk
    clear = h.rcon("dev_e2e_trunk", {"x": x0, "y": COPY_TRUNK_Y, "length": W + 2,
                                     "clear_only": True})
    assert clear["ok"] is True, clear
    r = h.rcon("dev_e2e_trunk", {"x": COPY_TRUNK_X, "y": COPY_TRUNK_Y, "length": sc.MODULE_DX,
                                 "lanes": sc.LANES[PACK]})
    assert r["ok"] is True, r
    teleport(h, x0, COPY_TRUNK_Y - 3)
    stock(h, assembling_machine_2=N, inserter=2 * N, wooden_chest=N, small_electric_pole=N,
          transport_belt=W, underground_belt=2)
    plan = sc.module(x0, COPY_TRUNK_Y, PACK, N)
    by = COPY_TRUNK_Y + 0.5
    # the module's belt, with an underground pair in it (both ends inside the module)
    plan["lines"] = [{"item": "transport-belt", "from": {"x": x0 + 0.5, "y": by},
                      "to": {"x": x0 + 2.5, "y": by}, "direction": "east"},
                     {"item": "transport-belt", "from": {"x": x0 + 6.5, "y": by},
                      "to": {"x": x0 + W - 0.5, "y": by}, "direction": "east"}]
    plan["entities"] += [
        {"name": "underground-belt", "x": x0 + 3.5, "y": by, "direction": "east", "type": "input"},
        {"name": "underground-belt", "x": x0 + 5.5, "y": by, "direction": "east",
         "type": "output"}]
    start_run(h)
    act(h, "copy-build", "build_plan", plan)
    s = wait_end(h, "copy-build", timeout_s=60)
    assert s["status"] == "finished", s
    end_any_run(h)
    yield {"plan": plan, "bbox": {"x1": x0, "y1": COPY_TRUNK_Y, "x2": x0 + W,
                                  "y2": COPY_TRUNK_Y + 7}}
    end_any_run(h)
    h.rcon("dev_e2e_trunk", {"x": COPY_TRUNK_X, "y": COPY_TRUNK_Y, "length": sc.MODULE_DX + W + 2,
                             "clear_only": True})


def test_blueprint_copy_check_pastes_feeds_and_powers_the_copy(h, belt_module):
    bbox = belt_module["bbox"]
    windows(h, [{"item": PACK, **bbox}], 30)  # the belt and the machines fill
    r = sc.blueprint_copy_check(h, bbox, PACK, plan=belt_module["plan"], seconds=120,
                                warmup_s=30, io_s=10)
    print({k: v for k, v in r.items() if k not in ("original", "pasted_window")})
    pasted = (r.get("paste") or {}).get("pasted")
    try:
        assert r["offset"]["auto"] is True and r["free_spot"]["ok"] is True
        # the input: the trunk's last belt runs into the module's, copper left, gears right
        ins = r["inputs"]
        assert [c["into"] for c in ins["crossings"]] == [f"{bbox['x1'] + 0.5:g},"
                                                         f"{bbox['y1'] + 0.5:g}"]
        lanes = ins["crossings"][0]["lanes"]
        assert set(lanes["left"]) == {"copper-plate"} and set(lanes["right"]) == {
            "iron-gear-wheel"}, lanes
        assert len(ins["heads"]) == 1 and ins["picked"] == 0 and not ins["unsupported"]
        assert r["plan_rate"]["per_s"] == pytest.approx(N * PER_MACHINE, rel=0.02)
        assert r["design"]["source"] == "plan_rates"
        assert r["revive"]["failed_count"] == 0 and r["feed"]["failed_count"] == 0, r["feed"]
        assert r["feed"]["heads"][0]["lanes_fed"] == ["left", "right"]
        assert r["power"]["needed"] is True and r["power"]["network_ok"] is True, r["power"]
        assert r["pasted_window"]["machines"]["total"] == N
        assert r["paste_rate"] >= sc.TOLERANCE * r["design"]["per_s"], r["paste_rate"]
        assert r["passed"] is True, r["problems"]
    finally:
        if pasted:
            m = sc.PASTE_MARGIN
            h.rcon("dev_e2e_trunk", {"x": pasted["x1"] - m + 8, "y": pasted["y1"] - m + 4,
                                     "length": pasted["x2"] - pasted["x1"] + 2 * m - 10,
                                     "below": pasted["y2"] - pasted["y1"] + 2 * m - 4,
                                     "clear_only": True})


def test_blueprint_copy_check_rebuilds_a_trunk_its_inserters_pick_from(h, module):
    """The fake scenarios' module: its inserters pick from a trunk outside its bbox; the paste
    gets that stretch of trunk, fed at its upstream end; no plan input can say that, so the
    design rate is the original's."""
    end_any_run(h)
    bbox = module["bbox"]
    windows(h, [{"item": PACK, **bbox}], 30)
    r = sc.blueprint_copy_check(h, bbox, PACK, plan=sc.module(X0, TRUNK_Y, PACK, N),
                                seconds=120, warmup_s=30, io_s=10)
    print({k: v for k, v in r.items() if k not in ("original", "pasted_window")})
    pasted = (r.get("paste") or {}).get("pasted")
    try:
        ins = r["inputs"]
        assert ins["picked"] == N and not ins["crossings"] and len(ins["heads"]) == 1
        assert set(ins["heads"][0]["lanes"]["left"]) == {"copper-plate"}
        assert r["plan_rate"]["per_s"] is None and r["design"]["source"] == "original_best"
        assert r["original_rate"] == pytest.approx(N * PER_MACHINE, rel=0.1)
        assert r["passed"] is True, r["problems"]
    finally:
        if pasted:
            m = sc.PASTE_MARGIN
            h.rcon("dev_e2e_trunk", {"x": pasted["x1"] - m + 8, "y": pasted["y1"] - m + 4,
                                     "length": pasted["x2"] - pasted["x1"] + 2 * m - 10,
                                     "below": pasted["y2"] - pasted["y1"] + 2 * m - 4,
                                     "clear_only": True})


def test_free_spot_skips_player_buildings(h):
    box = {"x1": 40, "y1": -60, "x2": 46, "y2": -56}
    first = h.rcon("dev_free_spot", {**box, "margin": 4})
    assert first["ok"] is True, first
    o = first["offset"]
    assert o["dx"] % 2 == 0 and o["dy"] % 2 == 0
    p = first["pasted"]
    u = h.rcon("dev_place", {"name": "wooden-chest", "positions": [
        {"x": p["x1"] + 0.5, "y": p["y1"] + 0.5}]})
    try:
        again = h.rcon("dev_free_spot", {**box, "margin": 4})
        assert again["ok"] is True and again["offset"] != o
        assert again["rejected"].get("player_entities", 0) >= 1
    finally:
        h.rcon("dev_remove", {"unit_numbers": u["unit_numbers"]})
    far = h.rcon("dev_free_spot", {"x1": 5000, "y1": 5000, "x2": 5010, "y2": 5010, "tries": 2})
    assert far["ok"] is False and far["error"] == "no_free_spot"
    assert far["rejected"] == {"uncharted": 8}


def test_bad_args(h):
    for args in ({"item": "no-such-item"}, {"item": PACK, "seconds": 0},
                 {"item": PACK, "x1": 5, "y1": 0, "x2": 1, "y2": 3}, {"id": 999999}):
        assert h.rcon("dev_science_check", args)["error"] == "bad_args", args
    assert h.rcon("dev_revive_ghosts", {})["error"] == "bad_args"
    assert h.rcon("dev_blueprint_paste", {"x1": 0, "y1": 0, "x2": 4, "y2": 4,
                                          "dx": 1.5, "dy": 0})["error"] == "bad_args"
    for cmd in ("dev_free_spot", "dev_module_io", "dev_paste_power"):
        assert h.rcon(cmd, {"x1": 5, "y1": 0, "x2": 1, "y2": 3})["error"] == "bad_args", cmd
    assert h.rcon("dev_module_io", {"id": 999999})["error"] == "bad_args"
    assert h.rcon("dev_paste_feed", {"id": 999999, "dx": 0, "dy": 0})["error"] == "bad_args"


def test_companion_objective_check_on_the_real_game(h, module):
    async def check(per_s, gap_s=0, seen=None):
        client = RconClient("127.0.0.1", h.rcon_port, h._password(), quiet_s=0.05)
        await client.connect()
        try:
            game = GameClient(client, poll_interval_s=0.05)
            return await objective_check(game, RateTarget(PACK, PACK, per_s, "test"),
                                         window_s=60, sustain_gap_s=gap_s,
                                         on_window=None if seen is None else seen.append,
                                         cap_s=10, poll_interval_s=0.05)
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
    assert len(bad["windows"]) == 1  # a failed first window: no gap, no second window
    # the sustained window: 30 game seconds after the first ends, measured the same way
    seen = []
    t1 = h.rcon("ap_poll", {})["tick"]
    two = asyncio.run(check(0.2, gap_s=30, seen=seen))
    print("sustained", two)
    assert two["status"] == "passed" and [w["status"] for w in two["windows"]] == ["passed"] * 2
    assert [w["n"] for w in seen] == [1, 2]
    w1, w2 = two["windows"]
    assert w1["ticks"] == w2["ticks"] == 3600
    assert w2["start_tick"] - w1["end_tick"] >= 1800 and two["gap"]["end_tick"] == w2["start_tick"]
    assert w2["measured_per_s"] == pytest.approx(N * PER_MACHINE, rel=0.15)
    assert w2["statuses"] and two["window"] == 2
    p = h.rcon("ap_poll", {})
    assert p["paused"] is True and p["tick"] >= t1 + 2 * 3600 + 1800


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
