"""gui.lua against fake LuaGuiElements. The real look and feel is on the player's checklist."""
from conftest import LuaMod, new_runtime


def frame(m, i=1):
    return m.player(i).gui.left.autopilot_frame


def open_frame(m, i=1):
    if frame(m, i) is None or not frame(m, i).visible:
        m.click(m.player(i).gui.top.autopilot_toggle, i)
    return frame(m, i)


def test_existing_players_get_the_button_on_init(lua_mod):
    assert lua_mod.player().gui.top.autopilot_toggle is not None


def test_new_player_gets_the_button():
    m = LuaMod(new_runtime(), players=())
    m.fake.new_player(3)
    m.fire("on_player_created", player_index=3)
    assert m.player(3).gui.top.autopilot_toggle is not None


def test_toggle_opens_and_closes_frame(lua_mod):
    f = open_frame(lua_mod)
    assert f.visible and f.autopilot_action.caption == "Take over"
    assert f.autopilot_objective.read_only is False
    lua_mod.click(lua_mod.player().gui.top.autopilot_toggle)
    assert frame(lua_mod).visible is False


def test_take_over_button_requests_a_run(lua_mod):
    f = open_frame(lua_mod)
    f.autopilot_objective.text = "chop a tree"
    lua_mod.click(f.autopilot_action)
    assert lua_mod.run.state() == "requested" and lua_mod.game.tick_paused is True
    assert lua_mod.invoke("ap_poll", "{}")["objective"] == "chop a tree"
    assert f.autopilot_action.caption == "Take back"
    assert f.autopilot_objective.read_only is True
    assert "requested" in f.autopilot_state.caption


def test_take_over_with_empty_objective_asks_for_one(lua_mod):
    f = open_frame(lua_mod)
    f.autopilot_objective.text = "  "
    lua_mod.click(f.autopilot_action)
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False
    assert any("objective" in line.lower() for line in lua_mod.printed())


def test_take_back_button(lua_mod):
    f = open_frame(lua_mod)
    f.autopilot_objective.text = "x"
    lua_mod.click(f.autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    assert "running" in f.autopilot_state.caption
    lua_mod.click(f.autopilot_action)
    assert lua_mod.run.state() == "take_back" and lua_mod.game.tick_paused is False
    assert f.autopilot_action.enabled is False
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"take_back"}}')
    assert f.autopilot_action.caption == "Take over" and f.autopilot_action.enabled is True
    assert f.autopilot_objective.read_only is False


def test_state_change_updates_every_players_frame():
    m = LuaMod(new_runtime(), players=(1, 2))
    f2 = open_frame(m, 2)
    m.run.request(1, "x")
    assert f2.autopilot_action.caption == "Take back"
    assert f2.autopilot_objective.text == "x"


def test_frame_opened_mid_run_shows_the_run(lua_mod):
    lua_mod.run.request(1, "chop")
    f = open_frame(lua_mod)
    assert f.autopilot_action.caption == "Take back" and f.autopilot_objective.text == "chop"


def test_other_mods_clicks_are_ignored(lua_mod):
    other = lua_mod.player().gui.top.add(lua_mod.lua.table_from({"type": "button",
                                                                 "name": "someone_else"}))
    lua_mod.click(other)
    assert lua_mod.run.state() == "idle"
