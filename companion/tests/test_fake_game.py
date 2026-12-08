"""The fake must behave like the mod's protocol table, since later tasks test against it."""
import pytest

from autopilot.protocol import GameError, call


async def test_take_over_start_end_cycle(fake_game, client):
    fake_game.press_take_over("chop a tree")
    p = await call(client, "poll", {})
    assert p["state"] == "requested" and p["objective"] == "chop a tree"
    assert (await call(client, "start", {"run_id": p["run_id"]}))["paused"] is True
    assert fake_game.state == "running" and fake_game.paused
    await call(client, "end", {"run_id": p["run_id"], "reason": "claude_finished"})
    assert fake_game.state == "idle" and not fake_game.paused


async def test_act_requires_running_run(fake_game, client):
    with pytest.raises(GameError) as e:
        await call(client, "act", {"command_id": "c1", "kind": "walk_to", "args": {"x": 1, "y": 1}})
    assert e.value.code == "no_run"


async def _running(fake_game, client):
    fake_game.press_take_over("x")
    await call(client, "start", {"run_id": fake_game.run_id})


async def test_walk_outcome_and_pausing(fake_game, client):
    await _running(fake_game, client)
    fake_game.set_walk_outcome("finished", None, ticks=90)
    tick = fake_game.tick
    assert (await call(client, "act", {"command_id": "c1", "kind": "walk_to",
                                       "args": {"x": 5, "y": 0}}))["accepted"] is True
    assert fake_game.acts == [("walk_to", {"x": 5, "y": 0})]
    s = await call(client, "status", {"command_id": "c1"})
    assert s["status"] == "finished" and fake_game.paused and fake_game.tick == tick + 90
    assert (await call(client, "observe_self", {}))["position"] == {"x": 5, "y": 0}


async def test_running_yield_continue_cancel(fake_game, client):
    await _running(fake_game, client)
    fake_game.set_walk_outcome("running", None, ticks=None)
    await call(client, "act", {"command_id": "c1", "kind": "walk_to", "args": {"x": 500, "y": 0}})
    assert not fake_game.paused
    assert (await call(client, "status", {"command_id": "c1"}))["status"] == "running"
    with pytest.raises(GameError) as e:
        await call(client, "act", {"command_id": "c2", "kind": "walk_to", "args": {"x": 1, "y": 0}})
    assert e.value.code == "busy"
    await call(client, "yield", {"command_id": "c1"})
    assert fake_game.paused and (await call(client, "status", {"command_id": "c1"}))["status"] == "yielded"
    await call(client, "continue", {"command_id": "c1"})
    assert not fake_game.paused
    await call(client, "cancel", {"command_id": "c1"})
    s = await call(client, "status", {"command_id": "c1"})
    assert (s["status"], s["reason"]) == ("interrupted", "cancelled") and fake_game.paused


async def test_take_back_interrupts_running_command(fake_game, client):
    await _running(fake_game, client)
    fake_game.set_walk_outcome("running", None, ticks=None)
    await call(client, "act", {"command_id": "c1", "kind": "walk_to", "args": {"x": 500, "y": 0}})
    fake_game.press_take_back()
    s = await call(client, "status", {"command_id": "c1"})
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert (await call(client, "poll", {}))["state"] == "take_back" and not fake_game.paused


@pytest.mark.parametrize("name,args,code", [
    ("scan", {"radius": 65}, "bad_args"),
    ("scan", {"radius": "10"}, "bad_args"),
    ("start", {}, "bad_args"),
    ("nope", {}, "bad_reply"),  # real Factorio answers unknown commands in plain text
])
async def test_error_codes(fake_game, client, name, args, code):
    with pytest.raises(GameError) as e:
        await call(client, name, args)
    assert e.value.code == code


async def test_unknown_kind(fake_game, client):
    await _running(fake_game, client)
    with pytest.raises(GameError) as e:
        await call(client, "act", {"command_id": "c1", "kind": "fly", "args": {}})
    assert e.value.code == "unknown_kind"


async def test_setup_reports_mods(fake_game, client):
    s = await call(client, "setup", {})
    assert set(s) >= {"ok", "seed", "map_settings", "game_version", "mod_version", "active_mods"}


async def test_replies_leave_out_nulls_like_table_to_json(fake_game, client):
    p = await call(client, "poll", {})
    assert p == {"ok": True, "state": "idle", "paused": False, "tick": fake_game.tick}


async def test_last_ended_after_end_and_take_back_timeout(fake_game, client):
    await _running(fake_game, client)
    rid = fake_game.run_id
    await call(client, "end", {"run_id": rid, "reason": "claude_finished"})
    p = await call(client, "poll", {})
    assert p["last_ended"]["run_id"] == rid and p["last_ended"]["reason"] == "claude_finished"
    fake_game.press_take_over("again")
    assert "last_ended" not in await call(client, "poll", {})
    rid = fake_game.run_id
    fake_game.press_take_back()
    fake_game.take_back_times_out()
    p = await call(client, "poll", {})
    assert p["state"] == "idle" and p["last_ended"]["reason"] == "take_back_no_companion"
    assert p["last_ended"]["run_id"] == rid
