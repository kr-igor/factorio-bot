"""runner.lua: one command at a time, ap_act / ap_status / ap_yield / ap_continue / ap_cancel,
pausing on the tick a command ends, and interrupts (take back, run end, death, damage)."""
import json

import pytest

from conftest import RT

FAKE_ACTION = r"""
local fake_action = { interrupt_on = {} , stopped = 0, started = 0 }
function fake_action.start(ctx, args)
  if args.bad then return { error = "bad_args", detail = "bad on purpose" } end
  fake_action.started = fake_action.started + 1
  ctx.slot.n = 0
  ctx.slot.finish_after = args.finish_after or 1000000
  if args.immediate then return { status = "blocked", reason = "immediate" } end
end
function fake_action.tick(ctx)
  if fake_action.explode then error("boom") end
  ctx.slot.n = ctx.slot.n + 1
  if ctx.slot.n >= ctx.slot.finish_after then
    return { status = "finished", report = { n = ctx.slot.n } }
  end
end
function fake_action.report(ctx) return { n = ctx.slot.n } end
function fake_action.stop(ctx) fake_action.stopped = fake_action.stopped + 1 end
return fake_action
"""


@pytest.fixture
def rt():
    r = RT()
    r.fake_action = r.lua.execute(FAKE_ACTION)
    r.runner.register("fake", r.fake_action)
    return r


def test_runner_pauses_on_finish_same_tick(rt):
    assert rt.act("c1", "fake", {"finish_after": 3}) == {"ok": True, "accepted": True,
                                                         "command_id": "c1"}
    assert rt.game.tick_paused is False
    tick0 = rt.game.tick
    assert rt.run_ticks(10) == 3
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["n"] == 3 and s["report"]["ticks"] == 3
    assert rt.game.tick_paused is True and s["tick"] == tick0 + 3
    assert [e["event"] for e in s["events"]] == ["started", "finished"]
    assert rt.fake_action.stopped == 1


def test_runner_rejects_second_command(rt):
    rt.act("c1", "fake", {"finish_after": 10})
    out = rt.act("c2", "fake", {})
    assert out["ok"] is False and out["error"] == "busy"
    rt.run_ticks(10)
    assert rt.act("c2", "fake", {"finish_after": 1})["ok"] is True


def test_act_validation(rt):
    assert rt.act("c1", "dance", {})["error"] == "unknown_kind"
    assert rt.act("c1", "fake", {"bad": True})["error"] == "bad_args"
    assert rt.invoke("ap_act", {"command_id": "c1", "kind": "fake"})["error"] == "bad_args"
    assert rt.invoke("ap_act", {"kind": "fake", "args": {}})["error"] == "bad_args"
    assert rt.status("c1")["error"] == "unknown_command_id"  # nothing was recorded
    rt.act("c1", "fake", {"finish_after": 1})
    rt.run_ticks(1)
    assert rt.act("c1", "fake", {})["error"] == "bad_args"  # ids are not reused


def test_act_needs_a_running_run():
    r = RT(attach=False)
    r.runner.register("fake", r.lua.execute(FAKE_ACTION))
    assert r.act("c1", "fake", {})["error"] == "no_run"


def test_immediate_end_keeps_the_game_paused(rt):
    assert rt.act("c1", "fake", {"immediate": True})["ok"] is True
    assert rt.game.tick_paused is True
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "immediate" and s["report"]["ticks"] == 0


def test_status_of_running_command_has_progress(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(4)
    s = rt.status("c1")
    assert s["status"] == "running" and s["report"] == {"n": 4, "ticks": 4}
    assert "reason" not in s  # table_to_json drops nil keys
    assert rt.poll()["command"] == {"command_id": "c1", "kind": "fake", "status": "running"}


def test_yield_pauses_and_continue_resumes(rt):
    rt.act("c1", "fake", {"finish_after": 10})
    rt.run_ticks(4)
    s = rt.invoke("ap_yield", {"command_id": "c1"})
    assert s["status"] == "yielded" and rt.game.tick_paused is True
    assert rt.run_ticks(5) == 0
    assert rt.poll()["command"]["status"] == "yielded"
    s = rt.invoke("ap_continue", {"command_id": "c1"})
    assert s["status"] == "running" and rt.game.tick_paused is False
    rt.run_ticks(20)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 10
    assert [e["event"] for e in s["events"]] == ["started", "yielded", "continued", "finished"]


def test_continue_on_a_command_that_is_not_yielded_is_bad_args(rt):
    rt.act("c1", "fake", {"finish_after": 10})
    assert rt.invoke("ap_continue", {"command_id": "c1"})["error"] == "bad_args"
    rt.run_ticks(10)
    assert rt.invoke("ap_continue", {"command_id": "c1"})["error"] == "bad_args"
    assert rt.invoke("ap_continue", {"command_id": "zz"})["error"] == "unknown_command_id"


def test_yield_on_an_ended_command_just_reports_it(rt):
    rt.act("c1", "fake", {"finish_after": 1})
    rt.run_ticks(1)
    assert rt.invoke("ap_yield", {"command_id": "c1"})["status"] == "finished"


def test_act_on_a_yielded_command_supersedes_it(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    rt.invoke("ap_yield", {"command_id": "c1"})
    assert rt.act("c2", "fake", {"bad": True})["error"] == "bad_args"
    assert rt.status("c1")["status"] == "yielded"  # a refused command changes nothing
    assert rt.act("c2", "fake", {"finish_after": 2})["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "superseded"
    assert rt.fake_action.stopped == 1 and rt.game.tick_paused is False
    rt.run_ticks(5)
    assert rt.status("c2")["status"] == "finished"


def test_cancel(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    s = rt.invoke("ap_cancel", {"command_id": "c1"})
    assert s["status"] == "interrupted" and s["reason"] == "cancelled"
    assert rt.game.tick_paused is True and rt.fake_action.stopped == 1
    assert rt.invoke("ap_cancel", {"command_id": "c1"})["status"] == "interrupted"
    assert rt.fake_action.stopped == 1


def test_take_back_interrupts_pauses_then_run_unpauses(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    rt.m.press("autopilot-move-up")
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "take_back"
    assert rt.fake_action.stopped == 1
    assert rt.run_mod.state() == "take_back" and rt.game.tick_paused is False
    assert "command" not in rt.poll()


def test_take_back_of_a_yielded_command(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    rt.invoke("ap_yield", {"command_id": "c1"})
    rt.run_mod.request_take_back()
    assert rt.status("c1")["reason"] == "take_back"


def test_end_interrupts_with_run_ended(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(2)
    assert rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "claude_finished"})["ok"]
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "run_ended"
    assert rt.game.tick_paused is False and rt.run_mod.state() == "idle"


def test_death_interrupts_and_pauses(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(3)
    rt.kill_character()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "died" and rt.game.tick_paused


def test_character_gone_without_event_is_died_on_next_tick(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(1)
    rt.character.valid = False
    rt.run_ticks(1)
    assert rt.status("c1")["reason"] == "died" and rt.game.tick_paused


def test_damage_interrupts_only_kinds_that_declare_it(rt):
    rt.act("c1", "fake", {})
    rt.run_ticks(1)
    rt.damage_character()
    assert rt.status("c1")["status"] == "running"
    rt.fake_action.interrupt_on = rt.lua.table_from(["damaged"])
    rt.damage_character()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "damaged" and rt.game.tick_paused


def test_damage_to_another_entity_is_ignored(rt):
    rt.fake_action.interrupt_on = rt.lua.table_from(["damaged"])
    tree = rt.add_tree(3, 0)
    rt.act("c1", "fake", {})
    rt.m.fire("on_entity_damaged", entity=tree, final_damage_amount=1)
    assert rt.status("c1")["status"] == "running"


def test_a_lua_error_in_an_action_ends_it_instead_of_crashing(rt):
    rt.act("c1", "fake", {})
    rt.fake_action.explode = True
    rt.run_ticks(1)
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "internal_error"
    assert rt.game.tick_paused is True and rt.fake_action.stopped == 1
    assert any("boom" in line for line in rt.m.logs())


def test_status_unknown_id(rt):
    assert rt.status("nope")["error"] == "unknown_command_id"


def test_commands_reject_chat(rt):
    for name in ("ap_act", "ap_status", "ap_yield", "ap_continue", "ap_cancel",
                 "ap_observe_self", "ap_scan"):
        out = rt.m.invoke(name, "{}", player_index=1)
        assert out == {"ok": False, "error": "rcon_only"}, name


def test_runner_state_lives_in_storage(rt):
    rt.act("c1", "fake", {})
    assert rt.lua.globals().storage.runner.live.command_id == "c1"


# --- the test character (server-only harness: no player) ---

def test_player_less_test_character_through_the_test_interface():
    r = RT(devtools=True, attach=False)
    r.runner.register("fake", r.lua.execute(FAKE_ACTION))
    iface = r.m.fake.interfaces["claude-autopilot-test"]
    res = iface.take_over(0, "chop", r.character)
    r.invoke("ap_start", {"run_id": res.run_id})
    assert r.act("c1", "fake", {"finish_after": 2})["ok"] is True
    r.run_ticks(5)
    assert r.status("c1")["status"] == "finished"
    s = r.invoke("ap_observe_self")
    assert s["position"] == {"x": 0, "y": 0} and s["alive"] is True
    assert s["reach"] == {"build": 10, "mine": 2.7, "resource": 2.7}


def test_no_character_at_all_refuses_act():
    r = RT(attach=False)
    r.runner.register("fake", r.lua.execute(FAKE_ACTION))
    r._start(1)
    out = r.act("c1", "fake", {})
    assert out["ok"] is False and out["error"] == "no_character"


# --- take back with no companion: the mod ends the run itself ---

def test_take_back_without_companion_ends_after_300_ticks_without_poll():
    r = RT(attach=False)
    r.run_mod.request(1, "x")  # Take over with no companion: nobody ever polls or starts it
    rid = r.run_mod.current().run_id
    r.run_mod.request_take_back()
    assert r.run_mod.state() == "take_back" and r.game.tick_paused is False
    tb = r.game.tick
    r.run_ticks(299)
    assert r.run_mod.state() == "take_back"
    r.run_ticks(1)
    assert r.run_mod.state() == "idle" and r.game.tick_paused is False
    out = r.poll()
    assert out["state"] == "idle"
    assert out["last_ended"] == {"run_id": rid, "reason": "take_back_no_companion",
                                 "tick": tb + 300}


def test_polls_keep_a_take_back_alive(rt):
    rt.run_mod.request_take_back()
    for _ in range(5):
        rt.run_ticks(200)
        assert rt.poll()["state"] == "take_back"
    rt.run_ticks(300)
    assert rt.run_mod.state() == "idle"


def test_last_ended_after_ap_end(rt):
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "claude_finished"})
    assert rt.poll()["last_ended"]["reason"] == "claude_finished"
    rt.run_mod.request(1, "again")
    assert "last_ended" not in rt.poll()


def test_running_run_never_times_out(rt):
    rt.run_mod.current()  # running, paused: no ticks; unpause by hand and run long
    rt.game.tick_paused = False
    rt.run_ticks(1000)
    assert rt.run_mod.state() == "running"


def test_command_ids_are_per_run(rt):
    rt.act("c1", "fake", {"finish_after": 1})
    rt.run_ticks(1)
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "x"})
    rid = rt._start(1)
    assert rt.status("c1")["error"] == "unknown_command_id"
    assert rt.act("c1", "fake", {})["ok"] is True
