"""run.lua state machine, ap_start / ap_end, take back through linked custom inputs, data.lua."""
import pytest

from conftest import LuaMod, new_runtime

INPUTS = {
    "autopilot-move-up": "move-up",
    "autopilot-move-down": "move-down",
    "autopilot-move-left": "move-left",
    "autopilot-move-right": "move-right",
    "autopilot-build": "build",
    "autopilot-mine": "mine",
    "autopilot-shoot": "shoot-enemy",
}


def start_run(m, objective="chop a tree", player_index=1):
    m.run.request(player_index, objective)
    rid = m.invoke("ap_poll", "{}")["run_id"]
    assert m.invoke("ap_start", f'{{"run_id":"{rid}"}}')["ok"] is True
    return rid


# --- request (Take over) ---

def test_takeover_pauses_and_moves_to_requested(lua_mod):
    lua_mod.run.request(1, "chop a tree")
    assert lua_mod.game.tick_paused is True
    assert lua_mod.invoke("ap_poll", "{}")["state"] == "requested"


def test_state_lives_in_storage(lua_mod):
    lua_mod.run.request(1, "x")
    r = lua_mod.lua.globals().storage.run
    assert r.state == "requested" and r.objective == "x" and r.player_index == 1


def test_request_refused_unless_idle(lua_mod):
    lua_mod.run.request(1, "first")
    ok, why = lua_mod.run.request(1, "second")
    assert ok is False and why == "busy"
    assert lua_mod.invoke("ap_poll", "{}")["objective"] == "first"


@pytest.mark.parametrize("objective", ["", "   ", None])
def test_request_needs_an_objective(lua_mod, objective):
    ok, why = lua_mod.run.request(1, objective)
    assert ok is False and why == "no_objective"
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False


# --- ap_start ---

def test_start_requires_matching_run_id(lua_mod):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    assert lua_mod.invoke("ap_start", '{"run_id":"other"}')["error"] == "no_run"
    assert lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')["ok"] is True


def test_start_moves_to_running_and_stays_paused(lua_mod):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.game.tick_paused = False  # whatever happened meanwhile, a started run is paused
    # no run option: pause_while_thinking (the companion always sends it)
    assert lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}') == {
        "ok": True, "paused": True, "pause_while_thinking": True}
    assert lua_mod.game.tick_paused is True
    out = lua_mod.invoke("ap_poll", "{}")
    assert out["state"] == "running" and out["run_id"] == rid and out["paused"] is True


def test_start_without_pause_while_thinking_runs_the_game(lua_mod):
    lua_mod.run.request(1, "x")
    assert lua_mod.game.tick_paused is True  # requested: paused until the companion starts it
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    out = lua_mod.invoke("ap_start", f'{{"run_id":"{rid}","pause_while_thinking":false}}')
    assert out == {"ok": True, "paused": False, "pause_while_thinking": False}
    assert lua_mod.game.tick_paused is False and lua_mod.run.pauses_while_thinking() is False
    assert lua_mod.invoke("ap_poll", "{}")["paused"] is False


@pytest.mark.parametrize("bad", ['"no"', "0", "1", "{}"])
def test_start_refuses_a_pause_option_that_is_not_a_boolean(lua_mod, bad):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    out = lua_mod.invoke("ap_start", f'{{"run_id":"{rid}","pause_while_thinking":{bad}}}')
    assert out["error"] == "bad_args" and lua_mod.run.state() == "requested"


def test_start_with_no_run_is_no_run(lua_mod):
    out = lua_mod.invoke("ap_start", '{"run_id":"run-1-1"}')
    assert out["ok"] is False and out["error"] == "no_run"


def test_start_twice_is_no_run(lua_mod):
    rid = start_run(lua_mod)
    assert lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')["error"] == "no_run"


# --- take back ---

def test_take_back_unpauses_and_returns_to_idle_after_end(lua_mod):
    rid = start_run(lua_mod)
    lua_mod.run.request_take_back()
    out = lua_mod.invoke("ap_poll", "{}")
    assert out["state"] == "take_back" and out["run_id"] == rid
    assert lua_mod.game.tick_paused is False
    assert lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"take_back"}}') == {"ok": True}
    out = lua_mod.invoke("ap_poll", "{}")
    assert out["state"] == "idle" and out.get("run_id") is None and out.get("objective") is None
    assert lua_mod.game.tick_paused is False


def test_take_back_from_requested(lua_mod):
    lua_mod.run.request(1, "x")
    lua_mod.run.request_take_back()
    assert lua_mod.run.state() == "take_back" and lua_mod.game.tick_paused is False


def test_take_back_when_idle_does_nothing(lua_mod):
    assert lua_mod.run.request_take_back() is False
    assert lua_mod.run.state() == "idle"


def test_interrupt_hook_runs_before_unpause(lua_mod):
    seen = []
    lua_mod.run.set_interrupt(lambda reason: seen.append((reason, lua_mod.game.tick_paused)))
    rid = start_run(lua_mod)
    lua_mod.run.request_take_back()
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"take_back"}}')
    assert seen == [("take_back", True), ("run_ended", False)]


def test_end_interrupts_a_running_run(lua_mod):
    seen = []
    lua_mod.run.set_interrupt(lambda reason: seen.append((reason, lua_mod.game.tick_paused)))
    rid = start_run(lua_mod)
    assert lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')["ok"]
    assert seen == [("run_ended", True)]
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False


# --- ap_end ---

def test_end_with_wrong_or_no_run_is_no_run(lua_mod):
    assert lua_mod.invoke("ap_end", '{"run_id":"run-1-1","reason":"x"}')["error"] == "no_run"
    rid = start_run(lua_mod)
    assert lua_mod.invoke("ap_end", '{"run_id":"other","reason":"x"}')["error"] == "no_run"
    assert lua_mod.run.state() == "running"
    assert lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"x"}}')["ok"] is True


def test_end_needs_a_reason(lua_mod):
    rid = start_run(lua_mod)
    assert lua_mod.invoke("ap_end", f'{{"run_id":"{rid}"}}')["error"] == "bad_args"
    assert lua_mod.run.state() == "running"


def test_end_from_requested(lua_mod):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    assert lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"start_failed"}}')["ok"]
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False


def test_new_run_after_end_gets_new_id(lua_mod):
    rid = start_run(lua_mod)
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"x"}}')
    lua_mod.game.tick += 60
    lua_mod.run.request(1, "again")
    assert lua_mod.invoke("ap_poll", "{}")["run_id"] == "run-1060-1"


# --- linked custom inputs ---

@pytest.mark.parametrize("name", sorted(INPUTS))
def test_any_linked_input_while_running_takes_back(lua_mod, name):
    start_run(lua_mod)
    assert lua_mod.game.tick_paused is True  # inputs fire while paused (assumption check, item 5)
    lua_mod.press(name)
    assert lua_mod.run.state() == "take_back"
    assert lua_mod.game.tick_paused is False


def test_input_when_idle_or_requested_does_nothing(lua_mod):
    lua_mod.press("autopilot-move-up")
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False
    lua_mod.run.request(1, "x")
    lua_mod.press("autopilot-move-up")
    assert lua_mod.run.state() == "requested" and lua_mod.game.tick_paused is True


def test_input_from_another_player_does_nothing():
    m = LuaMod(new_runtime(), players=(1, 2))
    start_run(m, player_index=1)
    m.press("autopilot-mine", player_index=2)
    assert m.run.state() == "running"
    m.press("autopilot-mine", player_index=1)
    assert m.run.state() == "take_back"


def test_data_lua_links_inputs_to_game_controls(lua):
    lua.execute("""
      extended = {}
      data = { extend = function(self, list)
        for _, p in ipairs(list) do extended[#extended + 1] = p end
      end }
    """)
    lua.globals().require("data")
    protos = [lua.globals().extended[i] for i in range(1, len(lua.globals().extended) + 1)]
    assert {p.name: p.linked_game_control for p in protos} == INPUTS
    for p in protos:
        assert p.type == "custom-input" and p.key_sequence == "" and p.consuming == "none"


def test_control_handles_every_linked_input(lua_mod):
    for name in INPUTS:
        assert lua_mod.fake.events[name] is not None, name


# --- loading ---

def test_control_does_not_touch_game_while_loading(lua):
    """LuaMod creates `game` only after control.lua is required; loading must not fail."""
    LuaMod(lua)


def test_on_configuration_changed_keeps_a_live_run(lua_mod):
    rid = start_run(lua_mod)
    lua_mod.fake.on_configuration_changed(lua_mod.lua.table())
    assert lua_mod.invoke("ap_poll", "{}")["run_id"] == rid


def test_no_test_interface_without_devtools(lua_mod):
    assert lua_mod.fake.interfaces["claude-autopilot-test"] is None


def test_test_interface_with_devtools_uses_the_real_paths():
    m = LuaMod(new_runtime(), active_mods={"base": "2.1.25", "claude-autopilot": "0.1.0",
                                           "autopilot-devtools": "0.1.0"})
    iface = m.fake.interfaces["claude-autopilot-test"]
    res = iface.take_over(0, "test objective")
    assert res.ok is True and m.run.state() == "requested" and m.game.tick_paused is True
    rid = res.run_id
    assert m.invoke("ap_poll", "{}")["run_id"] == rid == "run-1000-0"
    assert iface.take_over(0, "again").error == "busy"
    iface.press_input(0)  # not running yet: the input does nothing, as for a player
    assert m.run.state() == "requested"
    m.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    iface.press_input(0)
    assert m.run.state() == "take_back" and m.game.tick_paused is False


def test_test_interface_take_back_button_works_from_requested():
    m = LuaMod(new_runtime(), active_mods={"base": "2.1.25", "claude-autopilot": "0.1.0",
                                           "autopilot-devtools": "0.1.0"})
    iface = m.fake.interfaces["claude-autopilot-test"]
    assert iface.take_back_button().ok is False  # idle: nothing to take back
    iface.take_over(0, "x")
    assert iface.take_back_button().ok is True
    assert m.run.state() == "take_back" and m.game.tick_paused is False
