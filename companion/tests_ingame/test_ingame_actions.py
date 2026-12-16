"""The action runner (walk_to, mine, yield / continue / cancel, interrupts) against the real game,
server-only: the runner drives the harness's player-less test character (dev_character), which
dev_take_over hands to the mod's test interface. autopilot-devtools moves that character between
tests (dev_teleport) and places obstacles (dev_place); the real mod never does either.

What needs a real player attached (the mod's states winning over the player's own input, a real
W key mid-walk, mining among overlapping trees) is on plumbing.md (docs/archive, git history).
"""
import math
import time

import pytest

SPEED = 0.15  # tiles per tick, character running speed (no exoskeleton)


def poll(h):
    r = h.rcon("ap_poll", {})
    assert r["ok"] is True, r
    return r


def end_any_run(h):
    r = poll(h)
    if r["state"] != "idle":
        h.rcon("ap_end", {"run_id": r["run_id"], "reason": "test_cleanup"})
    # a run's end leaves the crafting queue to the player: one test's background crafts must
    # not go on in the next
    h.rcon("dev_clear_crafting", {})


def teleport(h, x, y):
    r = h.rcon("dev_teleport", {"x": x, "y": y})
    assert r["ok"] is True, r
    return r["position"]


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def start_run(h):
    r = h.rcon("dev_take_over", {"objective": "in-game action test"})
    assert r["ok"] is True, r
    assert h.rcon("ap_start", {"run_id": r["run_id"]})["ok"] is True
    return r["run_id"]


def act(h, cid, kind, args):
    r = h.rcon("ap_act", {"command_id": cid, "kind": kind, "args": args})
    assert r["ok"] is True, r
    return r


def status(h, cid):
    r = h.rcon("ap_status", {"command_id": cid})
    assert r["ok"] is True, r
    return r


def wait_end(h, cid, timeout_s=30.0):
    deadline = time.monotonic() + timeout_s
    while True:
        s = status(h, cid)
        if s["status"] != "running":
            return s
        assert time.monotonic() < deadline, f"{cid} still running: {s}"
        time.sleep(0.05)


def wait_walked(h, cid, tiles, timeout_s=10.0):
    deadline = time.monotonic() + timeout_s
    while True:
        s = status(h, cid)
        assert s["status"] == "running", s
        if s["report"].get("distance_walked", 0) >= tiles:
            return s
        assert time.monotonic() < deadline, s
        time.sleep(0.03)


def state(h):
    r = h.rcon("dev_state", {})
    assert r["ok"] is True, r
    return r


def event(s, name):
    return next(e for e in s["events"] if e["event"] == name)


def assert_paused_at(h, s):
    """The game paused on the tick the command ended: the tick counter stands at the next tick
    (on_tick N ends it; the paused game reports N + 1) and does not move."""
    end_tick = s["events"][-1]["tick"]
    p = poll(h)
    assert p["paused"] is True and p["tick"] == end_tick + 1, (p, s["events"])
    time.sleep(0.3)
    assert poll(h)["tick"] == end_tick + 1


def open_ground(h, length=25):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "open", "length": length})
    assert r["ok"] is True, r
    start = teleport(h, r["start"]["x"], r["start"]["y"])
    return start, r["goal"]


def dist(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


# ------------------------------------------------------------------ walk_to

def test_walk_open_ground_finishes_and_pauses(h):
    start, goal = open_ground(h)
    start_run(h)
    act(h, "w1", "walk_to", goal)
    s = wait_end(h, "w1")
    print("walk", start, "->", goal, s["report"], s["events"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert dist(r["position"], goal) <= 1.0
    walked = dist(start, r["position"])
    assert r["distance_walked"] == pytest.approx(walked, abs=0.3)
    # walking speed, not teleporting: ticks ~ distance / 0.15 (+ a tick or two for the path)
    assert walked / SPEED <= r["ticks"] <= walked / SPEED * 1.05 + 5
    assert_paused_at(h, s)
    assert state(h)["walking_state"]["walking"] is False


def _belts(h, positions):
    r = h.rcon("dev_place", {"name": "transport-belt", "positions": positions})
    assert r["ok"] is True and len(r["unit_numbers"]) == len(positions), r
    return r["unit_numbers"]


def _line(start, goal):
    dx, dy = goal["x"] - start["x"], goal["y"] - start["y"]
    n = math.hypot(dx, dy)
    return n, dx / n, dy / n


def test_walk_crosses_a_belt_line_straight(h):
    """Stepping across a belt is fine: three belts across the way are walked over, not around."""
    start, goal = open_ground(h)
    n, ux, uy = _line(start, goal)
    mx, my = start["x"] + ux * n / 2, start["y"] + uy * n / 2
    built = _belts(h, [{"x": math.floor(mx - uy * k) + 0.5, "y": math.floor(my + ux * k) + 0.5}
                       for k in (-1, 0, 1)])
    try:
        start_run(h)
        act(h, "w1", "walk_to", goal)
        s = wait_end(h, "w1")
        events = [e["event"] for e in s["events"]]
        print("walk across belts", s["report"], events)
        assert s["status"] == "finished", s
        assert "belts_avoided" not in events and "belts_walked" not in events
        assert s["report"]["distance_walked"] < n + 0.5
    finally:
        h.rcon("dev_remove", {"unit_numbers": built})


def test_walk_beside_a_belt_line_not_along_it(h):
    """A belt along the way (the transport_belt layer exists in this game: with an unknown layer
    the walk would go straight along the belt)."""
    start, goal = open_ground(h)
    n, ux, uy = _line(start, goal)
    built = _belts(h, [{"x": math.floor(start["x"] + ux * k) + 0.5,
                        "y": math.floor(start["y"] + uy * k) + 0.5}
                       for k in range(3, int(n) - 3)])
    try:
        start_run(h)
        act(h, "w1", "walk_to", goal)
        s = wait_end(h, "w1")
        events = [e["event"] for e in s["events"]]
        print("walk beside belts", s["report"], s["events"], start, goal)
        assert s["status"] == "finished", s
        assert "belts_avoided" in events
    finally:
        h.rcon("dev_remove", {"unit_numbers": built})


def test_walk_into_water_is_no_path(h):
    teleport(h, 0, 0)
    w = h.rcon("dev_find", {"what": "water"})
    assert w["ok"] is True, w
    teleport(h, w["shore"]["x"], w["shore"]["y"])
    start_run(h)
    act(h, "w1", "walk_to", w["water"])
    s = wait_end(h, "w1")
    print("water", w, s["report"], s["events"])
    assert s["status"] == "blocked" and s["reason"] == "no_path", s
    assert dist(s["report"]["position"], w["shore"]) < 0.01  # never started walking
    assert_paused_at(h, s)


def test_walk_into_a_wall_is_stuck_within_61_ticks(h):
    start, goal = open_ground(h)
    start_run(h)
    act(h, "w1", "walk_to", goal)
    s = wait_walked(h, "w1", 2.0)
    # A wall across the path, placed after the path was found (devtools, test tooling only).
    wall_x = start["x"] + 10  # a tile centre (start is one)
    placed = h.rcon("dev_place", {"name": "stone-wall", "positions": [
        {"x": wall_x, "y": start["y"] + dy} for dy in range(-4, 5)]})["unit_numbers"]
    try:
        assert len(placed) == 9
        s = wait_end(h, "w1")
        print("stuck", start, s["report"], s["events"])
        assert s["status"] == "blocked" and s["reason"] == "stuck", s
        stopped_x = s["report"]["position"]["x"]
        assert wall_x - 1.0 < stopped_x < wall_x  # walked up to the wall
        # The tick it stopped: walking began right after the path; 0.15 tiles per tick.
        moving_ticks = (stopped_x - start["x"]) / SPEED
        stop_tick = event(s, "path_found")["tick"] + moving_ticks
        blocked_after = s["events"][-1]["tick"] - stop_tick
        print("blocked", round(blocked_after, 1), "ticks after stopping")
        assert 55 <= blocked_after <= 66
        assert_paused_at(h, s)
        assert state(h)["walking_state"]["walking"] is False
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})


def clear_area(h, w=12, h_=10):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": w, "h": h_})
    assert r["ok"] is True, r
    return r["left_top"]


def test_walk_to_a_furnace_position_ends_beside_it(h):
    """Live run 2026-12-16: walk_to a building's own position was no_path. The goal moves to the
    nearest free ground beside it (report.goal_adjusted), on the character's side."""
    lt = clear_area(h)
    start = teleport(h, lt["x"] + 1.5, lt["y"] + 5.5)
    furnace = {"x": lt["x"] + 8, "y": lt["y"] + 5}  # 2x2: centred on a tile corner
    placed = h.rcon("dev_place", {"name": "stone-furnace", "positions": [furnace]})["unit_numbers"]
    try:
        assert len(placed) == 1
        start_run(h)
        act(h, "w1", "walk_to", furnace)
        s = wait_end(h, "w1")
        print("furnace", start, furnace, s["report"], s["events"])
        assert s["status"] == "finished", s
        adj = s["report"]["goal_adjusted"]
        assert adj["from"] == furnace and adj["because"] == "stone-furnace stands there", adj
        p = s["report"]["position"]
        assert dist(p, adj["to"]) <= 1.0
        # outside the furnace's box (+-0.8, the character's half-box 0.2), next to it, near side
        assert max(abs(p["x"] - furnace["x"]), abs(p["y"] - furnace["y"])) >= 0.95, p
        assert dist(p, furnace) <= 2.6 and p["x"] < furnace["x"]
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})


def test_walk_to_an_assembler_position_with_tolerance_ends_beside_it(h):
    """Live run 2026-12-16: walk_to an assembler's centre with tolerance 1 was no_path although
    free ground lay 0.49 tiles from the goal: the goal moves whenever a building holds it."""
    lt = clear_area(h)
    teleport(h, lt["x"] + 1.5, lt["y"] + 5.5)
    am = {"x": lt["x"] + 7.5, "y": lt["y"] + 5.5}
    placed = h.rcon("dev_place", {"name": "assembling-machine-1",
                                  "positions": [am]})["unit_numbers"]
    try:
        assert len(placed) == 1
        start_run(h)
        act(h, "w1", "walk_to", {**am, "tolerance": 1})
        s = wait_end(h, "w1")
        print("assembler", am, s["report"])
        assert s["status"] == "finished", s
        assert s["report"]["goal_adjusted"]["because"] == "assembling-machine-1 stands there"
        assert dist(s["report"]["position"], am) <= 3.0
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})


def test_walk_no_path_has_a_detail(h):
    teleport(h, 0, 0)
    w = h.rcon("dev_find", {"what": "water"})
    assert w["ok"] is True, w
    teleport(h, w["shore"]["x"], w["shore"]["y"])
    start_run(h)
    act(h, "w1", "walk_to", w["water"])
    s = wait_end(h, "w1")
    print("water detail", s["report"])
    assert s["status"] == "blocked" and s["reason"] == "no_path", s
    assert "water" in s["report"]["detail"], s["report"]


# ------------------------------------------------------------------ mine

def same_spot(a, b, tol=0.01):
    """scan rounds positions to 0.01 tiles."""
    return abs(a["x"] - b["x"]) <= tol and abs(a["y"] - b["y"]) <= tol


def nearest_tree(h):
    teleport(h, 0, 0)
    trees = h.rcon("dev_find", {"what": "trees", "n": 1})
    assert trees["ok"] is True and trees["trees"], trees
    return trees["trees"][0], trees["character_mining_speed"]


def test_mine_a_tree_in_reach(h):
    tree, mining_speed = nearest_tree(h)
    teleport(h, tree["position"]["x"] - 2, tree["position"]["y"])
    start_run(h)
    scan = h.rcon("ap_scan", {"radius": 6})
    target = next(t for t in scan["trees"]["nearest"] if same_spot(t["position"], tree["position"]))
    assert "unit_number" not in target  # trees have none (scan lists trees by name / position)
    wood0 = h.rcon("ap_observe_self", {})["inventory"].get("wood", 0)
    act(h, "m1", "mine", {**target["position"], "name": target["name"]})
    s = wait_end(h, "m1")
    print("mine", tree, s["report"], s["events"])
    assert s["status"] == "finished", s
    assert s["report"]["gained"] == {"wood": tree["wood"]}
    me = h.rcon("ap_observe_self", {})
    assert me["inventory"].get("wood", 0) == wood0 + tree["wood"]
    # hand-mining speed: mining_time / mining_speed seconds, not instant
    expected = tree["mining_time"] / mining_speed * 60
    assert expected <= s["report"]["ticks"] <= expected + 4
    left = h.rcon("ap_scan", {"radius": 6})
    # that exact tree is gone; a living tree leaves a stump (a corpse entity) at its position,
    # which scan lists only when asked for with types
    assert not any(same_spot(t["position"], tree["position"]) for t in left["trees"]["nearest"])
    assert all(e["type"] != "corpse" for e in left["entities"])
    stumps = h.rcon("ap_scan", {"radius": 6, "types": ["corpse"]})["entities"]
    print("stumps", stumps)
    assert any(same_spot(e["position"], tree["position"], 1.0) for e in stumps), stumps
    assert_paused_at(h, s)
    assert state(h)["mining_state"]["mining"] is False


def test_mine_out_of_reach_changes_nothing(h):
    tree, _ = nearest_tree(h)
    teleport(h, tree["position"]["x"] - 20, tree["position"]["y"])
    start_run(h)
    before = h.rcon("ap_observe_self", {})
    act(h, "m1", "mine", {**tree["position"], "name": tree["name"]})
    s = status(h, "m1")
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach", s
    assert s["report"]["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == before["tick"]  # not one tick ran
    after = h.rcon("ap_observe_self", {})
    assert after["inventory"] == before["inventory"] and after["position"] == before["position"]
    teleport(h, tree["position"]["x"] - 2, tree["position"]["y"])
    near = h.rcon("ap_scan", {"radius": 6})["trees"]["nearest"]
    assert any(same_spot(t["position"], tree["position"]) for t in near)  # still standing


def test_observe_self_mine_reach_matches_mine(h):
    """reach.mine is what `mine` accepts: a tree that far (centre to centre) can be mined, one
    1.5 tiles further can't. (The end-to-end run found reach.mine reporting reach_distance, 10,
    while `mine` refused a tree 3.9 tiles away.)"""
    tree, _ = nearest_tree(h)
    tp = tree["position"]
    start_run(h)
    reach = h.rcon("ap_observe_self", {})["reach"]["mine"]
    assert 2 <= reach <= 4, reach
    end_any_run(h)
    # out of reach first: it changes nothing, while the in-reach mine fells the tree
    for d, want_reach in ((reach + 1.5, False), (reach, True)):
        at = teleport(h, tp["x"] - d, tp["y"])
        dist = math.hypot(at["x"] - tp["x"], at["y"] - tp["y"])
        if want_reach:
            assert dist <= reach + 0.05, (at, tp)
        else:
            assert dist >= reach + 1, (at, tp)
        start_run(h)
        act(h, f"r{d}", "mine", {**tp, "name": tree["name"]})
        s = status(h, f"r{d}")
        end_any_run(h)
        out = s["status"] == "blocked" and s["reason"] == "out_of_reach"
        assert out is not want_reach, (d, dist, s)


def test_mine_nonexistent_target_is_bad_args(h):
    teleport(h, 0, 0)
    start_run(h)
    tick = poll(h)["tick"]
    for args in ({"unit_number": 987654},
                 {"x": 0.5, "y": 0.5, "name": "tree-01"},
                 {"x": 0.5, "y": 0.5}):
        r = h.rcon("ap_act", {"command_id": "bad", "kind": "mine", "args": args})
        assert r["ok"] is False and r["error"] == "bad_args", (args, r)
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick and "command" not in p
    assert h.rcon("ap_status", {"command_id": "bad"})["error"] == "unknown_command_id"


# ------------------------------------------------------------------ yield, continue, cancel

def test_yield_and_continue(h):
    start, goal = open_ground(h)
    start_run(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 3.0)
    y = h.rcon("ap_yield", {"command_id": "w1"})
    assert y["status"] == "yielded" and poll(h)["paused"] is True
    pos = state(h)["position"]
    time.sleep(0.3)
    assert state(h)["position"] == pos and poll(h)["command"]["status"] == "yielded"
    c = h.rcon("ap_continue", {"command_id": "w1"})
    assert c["status"] == "running"
    s = wait_end(h, "w1")
    assert s["status"] == "finished", s
    assert [e["event"] for e in s["events"]] == ["started", "path_found", "yielded", "continued",
                                                 "finished"]
    walked = dist(start, s["report"]["position"])
    assert walked / SPEED <= s["report"]["ticks"] <= walked / SPEED * 1.05 + 5
    assert h.rcon("ap_continue", {"command_id": "w1"})["error"] == "bad_args"


def test_act_on_a_yielded_command_supersedes_it(h):
    start, goal = open_ground(h)
    start_run(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 1.0)
    h.rcon("ap_yield", {"command_id": "w1"})
    act(h, "w2", "walk_to", start)
    s1 = status(h, "w1")
    assert s1["status"] == "interrupted" and s1["reason"] == "superseded"
    assert wait_end(h, "w2")["status"] == "finished"


def test_cancel_stops_and_pauses(h):
    start, goal = open_ground(h)
    start_run(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 2.0)
    s = h.rcon("ap_cancel", {"command_id": "w1"})
    assert s["status"] == "interrupted" and s["reason"] == "cancelled"
    assert_paused_at_or_now(h, s)
    # Read back while paused, walking_state still shows the old value (a set takes effect on
    # the next tick); so unpause (end the run) and check the character stays put.
    h.rcon("ap_end", {"run_id": poll(h)["run_id"], "reason": "test"})
    a = state(h)
    time.sleep(0.3)
    b = state(h)
    assert b["tick"] > a["tick"] + 5 and dist(a["position"], b["position"]) <= SPEED + 1e-6
    assert b["walking_state"]["walking"] is False


def assert_paused_at_or_now(h, s):
    """Ended from an RCON command (between ticks): the game is paused at the event's tick."""
    p = poll(h)
    assert p["paused"] is True and p["tick"] == s["events"][-1]["tick"]
    time.sleep(0.3)
    assert poll(h)["tick"] == p["tick"]


# ------------------------------------------------------------------ interrupts

def test_take_back_mid_walk(h):
    start, goal = open_ground(h)
    rid = start_run(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 3.0)
    h.rcon("dev_press_input", {})  # the run's player presses a movement key
    s = status(h, "w1")
    assert s["status"] == "interrupted" and s["reason"] == "take_back", s
    p = poll(h)
    assert p["state"] == "take_back" and p["run_id"] == rid and p["paused"] is False
    a = state(h)
    time.sleep(0.3)
    b = state(h)
    assert b["tick"] > a["tick"] + 5  # the game runs (taken back)
    assert dist(a["position"], b["position"]) <= SPEED + 1e-6  # stopped (at most one tick on)
    assert b["walking_state"]["walking"] is False


def test_end_mid_command_is_run_ended(h):
    start, goal = open_ground(h)
    rid = start_run(h)
    act(h, "w1", "walk_to", goal)
    wait_walked(h, "w1", 1.0)
    assert h.rcon("ap_end", {"run_id": rid, "reason": "claude_finished"})["ok"] is True
    s = status(h, "w1")
    assert s["status"] == "interrupted" and s["reason"] == "run_ended"
    p = poll(h)
    assert p["state"] == "idle" and p["paused"] is False
    assert p["last_ended"]["run_id"] == rid and p["last_ended"]["reason"] == "claude_finished"
    a = state(h)
    time.sleep(0.3)
    assert dist(a["position"], state(h)["position"]) <= SPEED + 1e-6


def test_act_after_take_back_is_no_run(h):
    teleport(h, 0, 0)
    start_run(h)
    h.rcon("dev_press_input", {})
    r = h.rcon("ap_act", {"command_id": "w1", "kind": "walk_to", "args": {"x": 5, "y": 5}})
    assert r["ok"] is False and r["error"] == "no_run"


def test_take_back_with_no_companion_returns_to_idle(h):
    """Take over with no companion, then Take back: the mod must not sit in take_back forever.
    Only dev_ping is used while waiting: an ap_poll would count as a companion."""
    r = h.rcon("dev_take_over", {"objective": "nobody is listening"})
    rid = r["run_id"]
    assert h.rcon("dev_take_back_button", {})["taken_back"] is True  # still `requested`
    p = poll(h)  # the last poll: the 300 ticks count from here
    assert p["state"] == "take_back" and p["paused"] is False
    t0 = p["tick"]
    deadline = time.monotonic() + 10
    while h.rcon("dev_ping", {})["tick"] < t0 + 305:
        assert time.monotonic() < deadline
        time.sleep(0.2)
    p = poll(h)
    assert p["state"] == "idle" and p["paused"] is False
    le = p["last_ended"]
    assert le["run_id"] == rid and le["reason"] == "take_back_no_companion"
    assert t0 + 300 <= le["tick"] <= t0 + 302


# ------------------------------------------------------------------ mine: crash-site wrecks

def test_mine_a_crash_site_wreck(h):
    """A player can hand-mine the crash site's wrecks (neutral force): the small ones
    (simple-entity-with-owner) give nothing and vanish; a medium one (a container) gives what it
    holds. The game's mining time, not instant."""
    lt = clear_area(h)
    me = teleport(h, lt["x"] + 3.5, lt["y"] + 5.5)
    small = h.rcon("dev_place", {"name": "crash-site-spaceship-wreck-small-1", "force": "neutral",
                                 "positions": [{"x": me["x"] + 2.5, "y": me["y"]}]})
    medium = h.rcon("dev_place", {"name": "crash-site-spaceship-wreck-medium-1",
                                  "force": "neutral", "contents": {"iron-plate": 8},
                                  "positions": [{"x": me["x"] - 2.5, "y": me["y"]}]})
    placed = small["unit_numbers"] + medium["unit_numbers"]
    try:
        assert len(placed) == 2, (small, medium)
        start_run(h)
        speed = h.rcon("dev_find", {"what": "trees", "n": 1})["character_mining_speed"]
        act(h, "m1", "mine", {"unit_number": small["unit_numbers"][0]})
        s = wait_end(h, "m1")
        print("small wreck", s["report"], s["events"])
        assert s["status"] == "finished", s
        assert s["report"]["gained"] == {}
        expected = 0.75 / speed * 60  # its prototype's mining_time
        assert expected <= s["report"]["ticks"] <= expected + 4
        plates0 = h.rcon("ap_observe_self", {})["inventory"].get("iron-plate", 0)
        act(h, "m2", "mine", {"unit_number": medium["unit_numbers"][0]})
        s = wait_end(h, "m2")
        print("medium wreck", s["report"], s["events"])
        assert s["status"] == "finished", s
        assert s["report"]["gained"] == {"iron-plate": 8}
        assert h.rcon("ap_observe_self", {})["inventory"].get("iron-plate", 0) == plates0 + 8
        assert h.rcon("dev_remove", {"unit_numbers": placed})["removed"] == 0  # both gone
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed})


def test_mine_refuses_your_own_building(h):
    lt = clear_area(h)
    me = teleport(h, lt["x"] + 3.5, lt["y"] + 5.5)
    placed = h.rcon("dev_place", {"name": "stone-furnace",
                                  "positions": [{"x": me["x"] + 2.5, "y": me["y"] + 0.5}]})
    try:
        start_run(h)
        r = h.rcon("ap_act", {"command_id": "m1", "kind": "mine",
                              "args": {"unit_number": placed["unit_numbers"][0]}})
        assert r["ok"] is False and r["error"] == "bad_args", r
        assert "pickup" in r.get("detail", ""), r
    finally:
        h.rcon("dev_remove", {"unit_numbers": placed["unit_numbers"]})
