"""gui.lua against fake LuaGuiElements. The real look and feel is on the player's checklist."""
from conftest import LuaMod, new_runtime


def window(m, i=1):
    return m.player(i).gui.screen.autopilot_window


def toggle_button(m, i=1):
    return window(m, i).autopilot_header.autopilot_toggle


def frame(m, i=1):
    w = window(m, i)
    return None if w is None else w.autopilot_frame


def open_frame(m, i=1):
    if frame(m, i) is None or not frame(m, i).visible:
        m.click(toggle_button(m, i), i)
    return frame(m, i)


def run_and_end(m, objective, reason="claude_finished"):
    m.run.request(1, objective)
    rid = m.invoke("ap_poll", "{}")["run_id"]
    m.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    m.invoke("ap_end", f'{{"run_id":"{rid}","reason":"{reason}"}}')


def test_existing_players_get_the_button_on_init(lua_mod):
    assert toggle_button(lua_mod) is not None


def test_new_player_gets_the_button():
    m = LuaMod(new_runtime(), players=())
    m.fake.new_player(3)
    m.fire("on_player_created", player_index=3)
    assert toggle_button(m, 3) is not None


def test_button_is_out_of_the_top_left_corner(lua_mod):
    # The debug FPS counter is drawn over the screen's top-left corner, where gui.top and gui.left
    # start (plumbing checklist): the window lives in gui.screen, at the left edge a quarter of
    # the way down, draggable by its title; nothing of ours is in gui.top / gui.left.
    p = lua_mod.player()
    w = window(lua_mod)
    assert w.type == "frame" and w.location.x == 0 and w.location.y == 1080 // 4
    same = lua_mod.lua.eval("function(a, b) return rawequal(a, b) end")
    assert same(w.autopilot_header.autopilot_title.drag_target, w)
    assert len(p.gui.top.children) == 0 and len(p.gui.left.children) == 0


def test_window_placed_for_the_players_screen():
    m = LuaMod(new_runtime(), players=())
    p = m.fake.new_player(2)
    p.display_resolution = m.lua.table_from({"width": 2560, "height": 1440})
    m.fire("on_player_joined_game", player_index=2)
    assert window(m, 2).location.y == 360


def test_old_top_button_and_left_frame_are_removed():
    # a save from stage 1 has the button in gui.top and the frame in gui.left
    m = LuaMod(new_runtime(), players=())
    p = m.fake.new_player(1)
    lt = m.lua.table_from
    p.gui.top.add(lt({"type": "button", "name": "autopilot_toggle"}))
    p.gui.left.add(lt({"type": "frame", "name": "autopilot_frame"}))
    p.gui.top.add(lt({"type": "button", "name": "other_mods_button"}))
    m.fake.on_configuration_changed()
    assert p.gui.top.autopilot_toggle is None and p.gui.left.autopilot_frame is None
    assert p.gui.top.other_mods_button is not None
    assert toggle_button(m) is not None
    m.fake.on_configuration_changed()  # idempotent: still one window
    assert len(p.gui.screen.children) == 1


def test_toggle_opens_and_closes_frame(lua_mod):
    assert frame(lua_mod).visible is False
    f = open_frame(lua_mod)
    assert f.visible and f.autopilot_action.caption == "Take over"
    assert f.autopilot_objective.read_only is False
    lua_mod.click(toggle_button(lua_mod))
    assert frame(lua_mod).visible is False
    assert window(lua_mod).visible is True  # the button itself stays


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


def test_objective_box_is_cleared_when_a_run_ends(lua_mod):
    f = open_frame(lua_mod)
    assert f.autopilot_last.visible is False
    f.autopilot_objective.text = "chop a tree"
    lua_mod.click(f.autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')
    assert f.autopilot_objective.text == ""
    assert f.autopilot_objective.read_only is False
    # the last objective stays readable: a label under the box, and the box's tooltip
    assert f.autopilot_last.visible is True
    assert f.autopilot_last.caption == "Last objective: chop a tree"
    assert "chop a tree" in f.autopilot_last.tooltip and "claude_finished" in f.autopilot_last.tooltip
    assert f.autopilot_objective.tooltip == "Last objective: chop a tree"
    # typing the next objective starts from an empty box; the label stays until the next run
    f.autopilot_objective.text = "mine iron"
    lua_mod.click(toggle_button(lua_mod))
    lua_mod.click(toggle_button(lua_mod))  # closing / reopening keeps what was typed
    assert f.autopilot_objective.text == "mine iron"
    lua_mod.click(f.autopilot_action)
    assert f.autopilot_last.visible is False and f.autopilot_objective.text == "mine iron"


def test_box_cleared_after_take_back_timeout(lua_mod):
    f = open_frame(lua_mod)
    lua_mod.run.request(1, "walk east")
    assert f.autopilot_objective.text == "walk east"
    lua_mod.run.request_take_back()
    lua_mod.game.tick = lua_mod.game.tick + 1000
    lua_mod.run.check_take_back_timeout()
    assert lua_mod.run.state() == "idle"
    assert f.autopilot_objective.text == "" and "walk east" in f.autopilot_last.caption


def test_long_last_objective_is_shortened_in_the_label(lua_mod):
    f = open_frame(lua_mod)
    long = "Automate iron plate smelting with burner drills feeding stone furnaces, all fuelled"
    run_and_end(lua_mod, long)
    assert f.autopilot_last.caption.endswith("...") and len(f.autopilot_last.caption) < 80
    assert long in f.autopilot_last.tooltip


def test_frame_opened_after_a_run_shows_the_last_objective(lua_mod):
    run_and_end(lua_mod, "chop")
    f = open_frame(lua_mod)
    assert f.autopilot_objective.text == "" and f.autopilot_last.caption == "Last objective: chop"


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
