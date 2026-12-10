"""The game keeps running between commands (ap_start's pause_while_thinking = false, the
player's decision of 2026-12-09): no pause when a command ends or yields, the character idle
between commands (after every kind of command), the panel's Thinking chip, Take back and the
run's end, paths and damage while a command is yielded, attacks while Claude thinks."""
import pytest

from conftest import RT

FAKE_ACTION = r"""
local fake_action = { interrupt_on = {"damaged"} }
function fake_action.start(ctx, args)
  ctx.slot.n = 0
  ctx.slot.finish_after = args.finish_after or 1000000
  if args.immediate then return { status = "finished" } end
end
function fake_action.tick(ctx)
  ctx.slot.n = ctx.slot.n + 1
  if ctx.slot.n >= ctx.slot.finish_after then return { status = "finished" } end
end
function fake_action.report(ctx) return { n = ctx.slot.n } end
function fake_action.stop(ctx) end
return fake_action
"""


def running_rt(**kw) -> RT:
    r = RT(pause_while_thinking=False, **kw)
    r.runner.register("fake", r.lua.execute(FAKE_ACTION))
    return r


@pytest.fixture
def rt():
    return running_rt()


def drive(rt, cid, max_ticks=5000):
    """Run the game until command `cid` is no longer running, answering each path request with
    a straight path to its goal; the game itself never pauses here."""
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.status(cid)["status"] != "running":
            return rt.status(cid)
        assert rt.run_ticks(1) == 1, "the game paused"
    raise AssertionError(f"{cid} still running after {max_ticks} ticks")


# ------------------------------------------------------------------ pausing

def test_started_run_runs_and_no_command_end_pauses(rt):
    assert rt.game.tick_paused is False and rt.poll()["paused"] is False
    tick = rt.game.tick
    assert rt.run_ticks(5) == 5 and rt.game.tick == tick + 5  # thinking: the game runs on
    rt.act("c1", "fake", {"finish_after": 3})
    rt.run_ticks(3)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 3
    assert rt.game.tick_paused is False and rt.run_ticks(10) == 10
    assert rt.act("c2", "fake", {"immediate": True})["ok"] is True
    assert rt.status("c2")["status"] == "finished" and rt.game.tick_paused is False
    rt.act("c3", "fake", {})
    rt.invoke("ap_cancel", {"command_id": "c3"})
    assert rt.status("c3")["reason"] == "cancelled" and rt.game.tick_paused is False


def test_with_the_option_on_the_game_pauses_between_commands():
    r = RT(pause_while_thinking=True)
    r.runner.register("fake", r.lua.execute(FAKE_ACTION))
    assert r.game.tick_paused is True and r.run_ticks(3) == 0
    r.act("c1", "fake", {"finish_after": 3})
    assert r.game.tick_paused is False
    r.run_ticks(10)
    assert r.status("c1")["status"] == "finished" and r.game.tick_paused is True
    r.act("c2", "fake", {})
    r.run_ticks(2)
    assert r.invoke("ap_yield", {"command_id": "c2"})["status"] == "yielded"
    assert r.game.tick_paused is True


def test_a_yielded_command_is_not_ticked_while_the_game_runs(rt):
    rt.act("c1", "fake", {"finish_after": 10})
    rt.run_ticks(4)
    s = rt.invoke("ap_yield", {"command_id": "c1"})
    assert s["status"] == "yielded" and rt.game.tick_paused is False
    assert rt.run_ticks(30) == 30
    assert rt.status("c1")["report"] == {"n": 4, "ticks": 4}
    assert rt.invoke("ap_continue", {"command_id": "c1"})["status"] == "running"
    rt.run_ticks(20)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 10
    assert [e["event"] for e in s["events"]] == ["started", "yielded", "continued", "finished"]


def test_a_path_found_while_yielded_is_kept_for_continue(rt):
    rt.act("w", "walk_to", {"x": 6, "y": 0})
    rt.run_ticks(2)
    rt.invoke("ap_yield", {"command_id": "w"})
    rt.path_found([(6, 0)])  # the pathfinder finishes while the game runs on
    rt.run_ticks(20)
    s = rt.status("w")
    assert s["status"] == "yielded" and rt.positions()[-1] == (0, 0)  # stood still meanwhile
    assert rt.invoke("ap_continue", {"command_id": "w"})["status"] == "running"
    rt.run_ticks(60)
    s = rt.status("w")
    assert s["status"] == "finished", s
    assert [e["event"] for e in s["events"]] == ["started", "yielded", "continued",
                                                 "path_found", "finished"]


def test_damage_interrupts_only_a_running_command(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    rt.invoke("ap_yield", {"command_id": "c1"})
    rt.damage_character()
    assert rt.status("c1")["status"] == "yielded"
    rt.invoke("ap_continue", {"command_id": "c1"})
    rt.damage_character()
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert rt.game.tick_paused is False


def test_take_back_and_run_end_while_the_game_runs(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    rt.run_mod.request_take_back()
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert rt.run_mod.state() == "take_back" and rt.game.tick_paused is False
    assert rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "take_back"})["ok"] is True
    assert rt.run_mod.state() == "idle" and rt.game.tick_paused is False
    # a later Take over pauses until its companion starts it; idle runs count as pausing
    assert rt.run_mod.pauses_while_thinking() is True
    r2 = running_rt()
    r2.act("c1", "fake", {})
    assert r2.invoke("ap_end", {"run_id": r2.run_id, "reason": "claude_finished"})["ok"] is True
    assert r2.status("c1")["reason"] == "run_ended" and r2.game.tick_paused is False


def test_an_attack_while_claude_thinks_is_a_game_event(rt):
    rt.act("c1", "fake", {"finish_after": 1})
    rt.run_ticks(1)
    f = rt.add_entity(name="stone-furnace", type="furnace", x=3, y=0, unit_number=70, half=0.7)
    rt.run_ticks(5)  # no command runs; the game does
    enemy = rt.lua.table_from({"name": "enemy"})
    rt.m.fire("on_entity_damaged", entity=f, force=enemy, final_damage_amount=10)
    ev = rt.invoke("ap_poll", {"game_events": True})["game_events"]
    assert [e["event"] for e in ev] == ["attacked"] and ev[0]["tick"] == rt.game.tick


# ------------------------------------------------------------------ the panel

def test_thinking_chip_whenever_no_command_runs(rt):
    chip = rt.player.gui.screen.autopilot_window.autopilot_header.autopilot_status
    assert chip.caption == "Thinking" and "runs on" in chip.tooltip
    rt.invoke("ap_poll", {"thinking_s": 25})
    assert chip.caption == "Thinking 25 s"
    rt.act("c1", "fake", {"finish_after": 3})
    assert chip.caption == "Playing"
    rt.run_ticks(3)
    assert rt.game.tick_paused is False and chip.caption == "Thinking"
    rt.invoke("ap_poll", {"thinking_s": 5})
    assert chip.caption == "Thinking 5 s"
    rt.act("c2", "fake", {})
    rt.invoke("ap_yield", {"command_id": "c2"})
    assert chip.caption.startswith("Thinking")


# ------------------------------------------------------------------ the character between commands

def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def items(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items() if v}


def furnace(rt, x, y=0, unit=70):
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=[])


def setup_walk(rt):
    return "walk_to", {"x": 8, "y": 0}


def setup_mine(rt):
    rt.add_tree(2, 0)
    return "mine", {"x": 2, "y": 0, "name": "tree-01"}


def setup_mine_far(rt):
    rt.add_tree(9, 0)
    rt.add_tree(10, 1)
    return "mine_area", {"x1": 5, "y1": -3, "x2": 12, "y2": 3}


def setup_pickup(rt):
    furnace(rt, 3)
    return "pickup", {"unit_number": 70}


def setup_pickup_many(rt):
    furnace(rt, 3, unit=70)
    furnace(rt, 12, unit=71)
    return "pickup_many", {"unit_numbers": [70, 71]}


def setup_service(rt):
    give(rt, "coal", 20)
    furnace(rt, 3, unit=70)
    furnace(rt, 20, unit=71)
    return "service", {"targets": [70, 71], "insert": {"coal": {"upto": 5}}}


def setup_place_line(rt):
    give(rt, "transport-belt", 5)
    return "place_line", {"item": "transport-belt", "from": {"x": 20, "y": 3},
                          "to": {"x": 24, "y": 3}}


def setup_wait(rt):
    return "wait", {"ticks": 30}


def setup_craft(rt):
    give(rt, "iron-plate", 4)
    return "craft", {"recipe": "iron-gear-wheel", "count": 2, "wait": True}


SETUPS = [setup_walk, setup_mine, setup_mine_far, setup_pickup, setup_pickup_many,
          setup_service, setup_place_line, setup_wait, setup_craft]


@pytest.mark.parametrize("setup", SETUPS, ids=lambda f: f.__name__[6:])
def test_the_character_is_idle_after_every_kind_of_command(setup):
    """In a stricter world where a walking or mining state holds until written again, every
    command still leaves the character standing still: nothing moves or is mined after it ends
    while the game runs on."""
    rt = running_rt()
    rt.world.sticky_states = True
    kind, args = setup(rt)
    out = rt.act("k", kind, args)
    assert out["ok"] is True, out
    s = drive(rt, "k")
    assert s["status"] == "finished", s
    c = rt.character
    assert c.walking_state["walking"] is False and c.mining_state["mining"] is False
    pos, held = (c.position.x, c.position.y), items(rt)
    assert rt.run_ticks(120) == 120
    assert (c.position.x, c.position.y) == pos and items(rt) == held


@pytest.mark.parametrize("setup", [setup_walk, setup_mine, setup_pickup, setup_mine_far],
                         ids=lambda f: f.__name__[6:])
def test_the_character_is_idle_after_a_cancel(setup):
    rt = running_rt()
    rt.world.sticky_states = True
    rt.world.mining_ticks = 200
    kind, args = setup(rt)
    rt.act("k", kind, args)
    for i in range(10):
        reqs = rt.path_requests()
        if reqs and i == 0:
            g = reqs[-1].params.goal
            rt.path_found([(g.x, g.y)])
        rt.run_ticks(1)
    assert rt.status("k")["status"] == "running"
    rt.invoke("ap_cancel", {"command_id": "k"})
    c = rt.character
    assert c.walking_state["walking"] is False and c.mining_state["mining"] is False
    pos, held = (c.position.x, c.position.y), items(rt)
    assert rt.run_ticks(300) == 300
    assert (c.position.x, c.position.y) == pos and items(rt) == held



def test_an_observation_asked_with_game_events_carries_them(rt):
    f = rt.add_entity(name="stone-furnace", type="furnace", x=3, y=0, unit_number=70, half=0.7)
    enemy = rt.lua.table_from({"name": "enemy"})
    rt.run_ticks(3)
    rt.m.fire("on_entity_damaged", entity=f, force=enemy, final_damage_amount=10)
    assert "game_events" not in rt.invoke("ap_observe_self", {})  # not asked: kept
    out = rt.invoke("ap_observe_self", {"game_events": True})
    assert [e["event"] for e in out["game_events"]] == ["attacked"]
    assert out["tick"] == rt.game.tick  # a snapshot at its tick
    out = rt.invoke("ap_scan", {"radius": 8, "game_events": True})
    assert out["game_events"] in ([], {}) and out["tick"] == rt.game.tick


def test_a_yielded_walk_or_mine_stands_the_character_still():
    """A character with no player keeps the states last written (measured on the test server):
    without the pause, yield turns walking and mining off; continue sets them again."""
    rt = running_rt()
    rt.world.sticky_states = True
    rt.act("w", "walk_to", {"x": 20, "y": 0})
    rt.path_found([(20, 0)])
    rt.run_ticks(10)
    rt.invoke("ap_yield", {"command_id": "w"})
    c = rt.character
    assert c.walking_state["walking"] is False
    x = c.position.x
    rt.run_ticks(30)
    assert c.position.x == x
    rt.invoke("ap_continue", {"command_id": "w"})
    rt.run_ticks(5)
    assert c.position.x > x
    rt.invoke("ap_cancel", {"command_id": "w"})

    rt.world.mining_ticks = 100
    rt.add_tree(c.position.x + 2, 0)
    rt.act("m", "mine", {"x": c.position.x + 2, "y": 0, "name": "tree-01"})
    rt.run_ticks(10)
    rt.invoke("ap_yield", {"command_id": "m"})
    assert c.mining_state["mining"] is False
    rt.run_ticks(200)
    assert rt.wood() == 0 and rt.status("m")["status"] == "yielded"
    rt.invoke("ap_continue", {"command_id": "m"})
    rt.run_ticks(200)
    assert rt.status("m")["status"] == "finished" and rt.wood() == 4


def test_with_the_pause_a_yield_writes_no_state():
    r = RT(pause_while_thinking=True)
    r.act("w", "walk_to", {"x": 20, "y": 0})
    r.path_found([(20, 0)])
    r.run_ticks(10)
    writes = r.character.writes.walking
    r.invoke("ap_yield", {"command_id": "w"})
    assert r.character.writes.walking == writes and r.game.tick_paused is True
