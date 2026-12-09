"""craft against the real game (2.1.25), server-only: the runner drives the player-less test
character; autopilot-devtools fills its inventory (dev_give) between tests. Timings are the
recipe's real time at crafting speed 1; refusals change nothing; take back cancels this
command's crafts and the game gives the ingredients back (items are summed before and after)."""
import time

import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, wait_end


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def stock(h, **items):
    """Empty the test character's inventory and give it exactly these items."""
    r = h.rcon("dev_give", {"clear": True,
                            "items": {k.replace("_", "-"): v for k, v in items.items()}})
    assert r["ok"] is True, r
    return inventory(h)


def inventory(h):
    r = h.rcon("dev_give", {"items": {}})
    assert r["ok"] is True, r
    return {k: v for k, v in r["inventory"].items() if v}


def queue(h):
    return h.rcon("ap_observe_self", {})["crafting_queue"] or []


def wait_crafted(h, cid, n, timeout_s=20.0):
    deadline = time.monotonic() + timeout_s
    while True:
        s = status(h, cid)
        assert s["status"] == "running", s
        if s["report"].get("crafted", 0) >= n:
            return s
        assert time.monotonic() < deadline, s
        time.sleep(0.02)


def test_five_gears_take_150_ticks(h):
    stock(h, iron_plate=12)
    start_run(h)
    act(h, "g1", "craft", {"recipe": "iron-gear-wheel", "count": 5, "wait": True})
    s = wait_end(h, "g1")
    print("gears", s["report"], s["events"])
    assert s["status"] == "finished", s
    # 5 x 0.5 s = 150 ticks, plus what 2.1.25 does: each craft's product arrives the tick after
    # its progress reaches 1 (31 ticks per 0.5 s craft), seen by the command one tick later
    assert abs(s["report"]["ticks"] - (5 * 31 + 1)) <= 2
    assert s["report"]["crafted"] == 5 and s["report"]["produced"] == {"iron-gear-wheel": 5}
    assert s["report"]["queued"] == [{"recipe": "iron-gear-wheel", "count": 5,
                                      "prerequisite": False}]
    assert inventory(h) == {"iron-plate": 2, "iron-gear-wheel": 5}
    assert queue(h) == []
    p = poll(h)
    assert p["paused"] is True


def test_wooden_chest_from_wood(h):
    stock(h, wood=5)
    start_run(h)
    act(h, "c1", "craft", {"recipe": "wooden-chest", "count": 2, "wait": True})
    s = wait_end(h, "c1")
    print("chest", s["report"])
    assert s["status"] == "finished", s
    assert abs(s["report"]["ticks"] - (2 * 31 + 1)) <= 2  # 2 x 0.5 s
    assert inventory(h) == {"wood": 1, "wooden-chest": 2}


def test_burner_drill_queues_intermediates_and_finishes_with_the_drill(h):
    stock(h, iron_plate=9, stone=5)
    start_run(h)
    act(h, "d1", "craft", {"recipe": "burner-mining-drill", "count": 1, "wait": True})
    s = status(h, "d1")
    assert s["report"]["queued"] == [
        {"recipe": "iron-gear-wheel", "count": 3, "prerequisite": True},
        {"recipe": "stone-furnace", "count": 1, "prerequisite": True},
        {"recipe": "burner-mining-drill", "count": 1, "prerequisite": False}], s
    s = wait_end(h, "d1")
    print("drill", s["report"])
    assert s["status"] == "finished", s
    assert abs(s["report"]["ticks"] - (4 * 31 + 121 + 1)) <= 2  # 3 x 0.5 + 0.5 + 2 s
    assert s["report"]["crafted"] == 1
    assert inventory(h) == {"burner-mining-drill": 1}
    assert queue(h) == []


@pytest.mark.parametrize("recipe", ["assembling-machine-2", "iron-plate"])
def test_locked_or_machine_recipe_is_unavailable(h, recipe):
    before = stock(h, iron_plate=50, iron_gear_wheel=20, electronic_circuit=20, iron_ore=10,
                   assembling_machine_1=2)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "u1", "craft", {"recipe": recipe, "count": 1})
    s = status(h, "u1")
    print(recipe, s)
    assert (s["status"], s["reason"]) == ("blocked", "recipe_unavailable"), s
    assert s["report"]["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick
    assert inventory(h) == before and queue(h) == []


def test_unknown_recipe_is_bad_args(h):
    stock(h, iron_plate=10)
    start_run(h)
    r = h.rcon("ap_act", {"command_id": "x1", "kind": "craft",
                          "args": {"recipe": "no-such-recipe", "count": 1}})
    assert r["ok"] is False and r["error"] == "bad_args", r
    r = h.rcon("ap_act", {"command_id": "x2", "kind": "craft",
                          "args": {"recipe": "iron-gear-wheel", "count": -1}})
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert inventory(h) == {"iron-plate": 10}


def test_not_enough_is_missing_ingredients(h):
    before = stock(h, iron_plate=5)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "m1", "craft", {"recipe": "burner-mining-drill", "count": 1})
    s = status(h, "m1")
    print("missing", s["report"])
    assert (s["status"], s["reason"]) == ("blocked", "missing_ingredients"), s
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 4},
                                      {"name": "stone", "count": 5}]
    assert s["report"]["craftable"] == 0
    assert poll(h)["tick"] == tick
    assert inventory(h) == before and queue(h) == []


def test_take_back_mid_craft_cancels_and_gives_back(h):
    stock(h, iron_plate=20)
    start_run(h)
    act(h, "t1", "craft", {"recipe": "iron-gear-wheel", "count": 10, "wait": True})
    wait_crafted(h, "t1", 3)
    h.rcon("dev_press_input", {})
    s = status(h, "t1")
    print("take back", s["report"])
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    done = s["report"]["crafted"]
    assert 3 <= done < 10 and s["report"]["cancelled"] == 10 - done
    assert queue(h) == []
    time.sleep(0.3)  # the game runs (taken back): nothing more is crafted
    inv = inventory(h)
    assert inv == {"iron-plate": 20 - 2 * done, "iron-gear-wheel": done}


def test_take_back_mid_drill_gives_everything_back(h):
    stock(h, iron_plate=18, stone=10)
    start_run(h)
    act(h, "t2", "craft", {"recipe": "burner-mining-drill", "count": 2, "wait": True})
    time.sleep(0.6)  # some gears done (held for the drills), no drill yet
    h.rcon("dev_press_input", {})
    s = status(h, "t2")
    print("take back drill", s["report"])
    assert s["reason"] == "take_back" and s["report"]["crafted"] == 0, s
    assert queue(h) == []
    time.sleep(0.2)
    inv = inventory(h)
    print("after", inv)
    # conservation: whatever the game handed back (plates, or gears / furnaces already made)
    plates = inv.get("iron-plate", 0) + 2 * inv.get("iron-gear-wheel", 0)
    stone = inv.get("stone", 0) + 5 * inv.get("stone-furnace", 0)
    assert (plates, stone) == (18, 10), inv
    assert set(inv) <= {"iron-plate", "iron-gear-wheel", "stone", "stone-furnace"}


# ------------------------------------------------------------------ background crafting (wait false)

def test_background_craft_queues_and_returns_at_once(h):
    stock(h, iron_plate=20)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "b1", "craft", {"recipe": "iron-gear-wheel", "count": 10})
    s = status(h, "b1")
    print("background", s["report"])
    assert s["status"] == "finished" and s["report"]["ticks"] == 0, s
    r = s["report"]
    assert r["wait"] is False and r["queue_position"] == 1 and r["queued_before"] == 0
    assert abs(r["eta_ticks"] - 10 * 31) <= 2
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick
    q = queue(h)
    assert [(e["recipe"], e["count"]) for e in q] == [("iron-gear-wheel", 10)]
    assert abs(q[0]["ticks_left"] - 10 * 31) <= 2
    assert inventory(h) == {}  # the game took the plates
    act(h, "x", "craft_cancel", {})
    s = status(h, "x")
    assert s["report"]["cancelled"] == {"iron-gear-wheel": 10}, s
    assert inventory(h) == {"iron-plate": 20} and queue(h) == []


def test_background_gears_are_made_while_walking_at_the_real_speed(h):
    """10 gears queued, then a walk of 40 tiles out and 40 back: the gears come meanwhile at the
    recipe's real time (never more than one per 31 ticks since queueing), and devtools' hand-craft
    parity counts every one in the production statistics."""
    from test_ingame_actions import open_ground
    from test_ingame_hand_craft_parity import produced, run_ticks
    start, goal = open_ground(h, length=40)
    stock(h, iron_plate=20)
    before = produced(h, ["iron-gear-wheel"])["iron-gear-wheel"]
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "b", "craft", {"recipe": "iron-gear-wheel", "count": 10})
    act(h, "w1", "walk_to", goal)
    s = wait_end(h, "w1")
    print("walk out", s["report"], s["events"])
    assert s["status"] == "finished", s
    gears = inventory(h).get("iron-gear-wheel", 0)
    elapsed = poll(h)["tick"] - tick
    assert 1 <= gears <= elapsed // 31, (gears, elapsed)
    ev = [e for e in s["events"] if e["event"] == "craft_finished"]
    assert len(ev) == 1 and ev[0]["recipe"] == "iron-gear-wheel" and ev[0]["count"] <= gears
    me = h.rcon("ap_observe_self", {})
    assert sum(e["count"] for e in me["crafting_queue"]) == 10 - gears
    assert me["crafted_since_last_look"] == {"iron-gear-wheel": gears}, me
    act(h, "w2", "walk_to", start)
    s = wait_end(h, "w2")
    print("walk back", s["report"], s["events"])
    assert s["status"] == "finished", s
    elapsed = poll(h)["tick"] - tick
    assert elapsed >= 10 * 31
    me = h.rcon("ap_observe_self", {})
    assert me["crafted_since_last_look"] == {"iron-gear-wheel": 10 - gears}, me
    assert inventory(h) == {"iron-gear-wheel": 10} and queue(h) == []
    run_ticks(h, 3)  # devtools counts a craft on its next tick, as the parity tests do
    after = produced(h, ["iron-gear-wheel"])["iron-gear-wheel"]
    assert after - before == 10


def test_wait_until_crafted_and_queue_empty(h):
    stock(h, iron_plate=20, wood=2)
    start_run(h)
    act(h, "b", "craft", {"recipe": "iron-gear-wheel", "count": 10})
    act(h, "w", "wait", {"until": {"crafted": {"item": "iron-gear-wheel", "count": 6}}})
    s = wait_end(h, "w")
    print("crafted", s["report"])
    assert s["report"]["condition_met"] is True and s["report"]["value"] == 6, s
    assert 6 * 31 - 2 <= s["report"]["ticks"] <= 6 * 31 + 3
    act(h, "b2", "craft", {"recipe": "wooden-chest", "count": 1})
    act(h, "w2", "wait", {"until": {"queue_empty": True}})
    s = wait_end(h, "w2")
    assert s["report"]["condition_met"] is True, s
    assert inventory(h) == {"iron-gear-wheel": 10, "wooden-chest": 1}


def test_craft_cancel_from_the_tail(h):
    stock(h, iron_plate=13, wood=6, stone=5)
    start_run(h)
    act(h, "a", "craft", {"recipe": "iron-gear-wheel", "count": 2})
    act(h, "b", "craft", {"recipe": "wooden-chest", "count": 3})
    act(h, "c", "craft", {"recipe": "burner-mining-drill", "count": 1})
    act(h, "x1", "craft_cancel", {"recipe": "wooden-chest", "count": 2})
    s = status(h, "x1")
    print("cancel chests", s["report"])
    assert s["report"]["cancelled"] == {"wooden-chest": 2} and s["report"]["returned"] == {
        "wood": 4}, s
    act(h, "x2", "craft_cancel", {"count": 2})  # the drill (with its intermediates), a chest
    s = status(h, "x2")
    print("cancel 2", s["report"])
    assert s["report"]["cancelled"] == {"burner-mining-drill": 1, "wooden-chest": 1}, s
    assert [(e["recipe"], e["count"]) for e in queue(h)] == [("iron-gear-wheel", 2)]
    assert inventory(h) == {"iron-plate": 9, "wood": 6, "stone": 5}
    act(h, "x3", "craft_cancel", {"recipe": "wooden-chest"})
    assert status(h, "x3")["reason"] == "not_queued"


def test_inventory_full_holds_the_background_queue(h):
    stock(h, iron_plate=4)
    start_run(h)
    act(h, "b", "craft", {"recipe": "iron-gear-wheel", "count": 2})
    h.rcon("dev_give", {"items": {"stone": 50 * 80}})  # the inventory fills up meanwhile
    act(h, "w", "wait", {"ticks": 120})
    s = wait_end(h, "w")
    print("held", s["events"])
    held = [e for e in s["events"] if e["event"] == "crafting_held"]
    assert len(held) == 1 and held[0]["reason"] == "inventory_full", s
    me = h.rcon("ap_observe_self", {})
    assert me["crafting_held"] == "inventory_full", me
    assert sum(e["count"] for e in queue(h)) == 2
    act(h, "w2", "wait", {"until": {"queue_empty": True}, "max_ticks": 600})
    s = wait_end(h, "w2")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    stock(h)  # room again
    act(h, "w3", "wait", {"until": {"queue_empty": True}, "max_ticks": 600})
    s = wait_end(h, "w3")
    assert s["report"]["condition_met"] is True, s
    assert inventory(h) == {"iron-gear-wheel": 2}
