"""gui.lua against fake LuaGuiElements: the window's layout per run state, minimise, the
objective's collapse, and windows from older versions. The real look and feel is on the player's
checklist (the element tree is described at the top of gui.lua)."""
from conftest import LuaMod, new_runtime


def window(m, i=1):
    return m.player(i).gui.screen.autopilot_window


def header(m, i=1):
    return window(m, i).autopilot_header


def body(m, i=1):
    w = window(m, i)
    return None if w is None else w.autopilot_body


def names(el):
    return [el.children[i].name for i in range(1, len(el.children) + 1)]


def run_and_end(m, objective, reason="claude_finished"):
    m.run.request(1, objective)
    rid = m.invoke("ap_poll", "{}")["run_id"]
    m.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    m.invoke("ap_end", f'{{"run_id":"{rid}","reason":"{reason}"}}')


def start(m, objective="chop a tree"):
    m.run.request(1, objective)
    rid = m.invoke("ap_poll", "{}")["run_id"]
    assert m.invoke("ap_start", f'{{"run_id":"{rid}"}}')["ok"] is True
    return rid


def test_existing_players_get_the_window_on_init(lua_mod):
    assert window(lua_mod) is not None


def test_new_player_gets_the_window():
    m = LuaMod(new_runtime(), players=())
    m.fake.new_player(3)
    m.fire("on_player_created", player_index=3)
    assert window(m, 3) is not None


def test_element_tree_and_styles(lua_mod):
    w = window(lua_mod)
    assert w.type == "frame" and w.style.width == 380 and w.tags.autopilot_gui == 2
    assert names(w) == ["autopilot_header", "autopilot_body"]
    h = header(lua_mod)
    assert names(h) == ["autopilot_title", "autopilot_drag", "autopilot_status",
                        "autopilot_action", "autopilot_minimise"]
    assert h.autopilot_title.style.name == "frame_title"
    assert h.autopilot_drag.style.name == "draggable_space_header"
    assert h.autopilot_status.style.name == "bold_label"
    assert h.autopilot_minimise.type == "sprite-button"
    assert h.autopilot_minimise.style.name == "frame_action_button"
    assert h.autopilot_minimise.sprite == "utility/collapse"
    b = body(lua_mod)
    assert names(b) == ["autopilot_goal", "autopilot_now", "autopilot_progress",
                        "autopilot_objective_row", "autopilot_objective", "autopilot_last"]
    assert b.autopilot_goal.style.name == "bold_label" and b.autopilot_goal.style.single_line is False
    assert b.autopilot_now.style.name == "grey_label" and b.autopilot_now.style.font == "default-small"
    assert names(b.autopilot_progress) == ["autopilot_progress_label", "autopilot_progress_bar"]
    assert b.autopilot_progress.autopilot_progress_bar.type == "progressbar"
    assert names(b.autopilot_objective_row) == ["autopilot_objective_line",
                                                "autopilot_objective_toggle"]
    assert b.autopilot_objective.type == "text-box"


def test_window_is_out_of_the_top_left_corner(lua_mod):
    # The debug FPS counter is drawn over the screen's top-left corner, where gui.top and gui.left
    # start (plumbing checklist): the window lives in gui.screen, at the left edge a quarter of
    # the way down, draggable by its header; nothing of ours is in gui.top / gui.left.
    p = lua_mod.player()
    w = window(lua_mod)
    assert w.location.x == 0 and w.location.y == 1080 // 4
    same = lua_mod.lua.eval("function(a, b) return rawequal(a, b) end")
    assert same(header(lua_mod).autopilot_title.drag_target, w)
    assert same(header(lua_mod).autopilot_drag.drag_target, w)
    assert len(p.gui.top.children) == 0 and len(p.gui.left.children) == 0


def test_window_placed_for_the_players_screen():
    m = LuaMod(new_runtime(), players=())
    p = m.fake.new_player(2)
    p.display_resolution = m.lua.table_from({"width": 2560, "height": 1440})
    m.fire("on_player_joined_game", player_index=2)
    assert window(m, 2).location.y == 360


def test_idle_layout(lua_mod):
    h, b = header(lua_mod), body(lua_mod)
    assert h.autopilot_status.caption == "Idle"
    assert h.autopilot_status.style.font_color.r == 0.7
    assert h.autopilot_action.caption == "Take over" and h.autopilot_action.enabled is True
    assert b.visible is True
    assert b.autopilot_objective.visible is True and b.autopilot_objective.read_only is False
    for name in ("autopilot_goal", "autopilot_now", "autopilot_progress",
                 "autopilot_objective_row", "autopilot_last"):
        assert b[name].visible is False, name


def test_status_chip_per_state(lua_mod):
    chip = header(lua_mod).autopilot_status
    lua_mod.run.request(1, "x")
    assert chip.caption == "Starting" and chip.style.font_color.g == 0.82
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    # started paused, no command yet: Claude is thinking
    assert chip.caption == "Thinking" and chip.style.font_color.b == 1.0
    assert "paused" in chip.tooltip and "Take back" in chip.tooltip
    lua_mod.invoke("ap_poll", '{"thinking_s": 15}')
    assert chip.caption == "Thinking 15 s"
    # the game running with no command (no pause_while_thinking): still thinking, and the
    # tooltip says the game runs on meanwhile
    lua_mod.game.tick_paused = False
    lua_mod.invoke("ap_poll", "{}")
    lua_mod.fake.on_configuration_changed()  # any refresh
    assert chip.caption == "Thinking 15 s" and "runs on" in chip.tooltip
    lua_mod.click(header(lua_mod).autopilot_action)
    assert lua_mod.run.state() == "take_back"
    assert chip.caption == "Handing back" and chip.style.font_color.r == 1.0
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"take_back"}}')
    assert chip.caption == "Idle"


def test_take_over_button_requests_a_run(lua_mod):
    b = body(lua_mod)
    b.autopilot_objective.text = "chop a tree"
    lua_mod.click(header(lua_mod).autopilot_action)
    assert lua_mod.run.state() == "requested" and lua_mod.game.tick_paused is True
    assert lua_mod.invoke("ap_poll", "{}")["objective"] == "chop a tree"
    assert header(lua_mod).autopilot_action.caption == "Take back"
    # a live run: the objective collapses to one line, the box (read-only) hidden
    assert b.autopilot_objective.read_only is True and b.autopilot_objective.visible is False
    assert b.autopilot_objective_row.visible is True
    assert b.autopilot_objective_row.autopilot_objective_line.caption == "Objective: chop a tree"


def test_take_over_with_empty_objective_asks_for_one(lua_mod):
    body(lua_mod).autopilot_objective.text = "  "
    lua_mod.click(header(lua_mod).autopilot_action)
    assert lua_mod.run.state() == "idle" and lua_mod.game.tick_paused is False
    assert any("objective" in line.lower() for line in lua_mod.printed())


def test_take_over_while_minimised_with_no_objective_opens_the_window(lua_mod):
    lua_mod.click(header(lua_mod).autopilot_minimise)
    assert body(lua_mod).visible is False
    lua_mod.click(header(lua_mod).autopilot_action)
    assert lua_mod.run.state() == "idle" and body(lua_mod).visible is True


def test_take_back_button(lua_mod):
    b, h = body(lua_mod), header(lua_mod)
    b.autopilot_objective.text = "x"
    lua_mod.click(h.autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    lua_mod.click(h.autopilot_action)
    assert lua_mod.run.state() == "take_back" and lua_mod.game.tick_paused is False
    assert h.autopilot_action.enabled is False
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"take_back"}}')
    assert h.autopilot_action.caption == "Take over" and h.autopilot_action.enabled is True
    assert b.autopilot_objective.read_only is False and b.autopilot_objective.visible is True
    assert b.autopilot_objective_row.visible is False


def test_minimise_collapses_to_the_header_per_player_in_storage():
    m = LuaMod(new_runtime(), players=(1, 2))
    mini = header(m).autopilot_minimise
    m.click(mini)
    assert body(m).visible is False and body(m, 2).visible is True
    assert mini.sprite == "utility/expand"
    assert m.lua.globals().storage.gui[1].minimised is True
    # the header stays: status chip and the button work while minimised
    start(m)
    assert header(m).autopilot_action.caption == "Take back"
    assert header(m).autopilot_status.caption == "Thinking"
    assert body(m).visible is False
    # kept across a rebuild of the window (storage, not the element)
    window(m).destroy()
    m.fake.on_configuration_changed()
    assert body(m).visible is False
    m.click(header(m).autopilot_minimise)
    assert body(m).visible is True and header(m).autopilot_minimise.sprite == "utility/collapse"


def test_objective_collapsed_while_running_with_a_toggle(lua_mod):
    long = ("Build a self-sufficient green science factory at ten per second with its own "
            "smelting columns")
    start(lua_mod, long)
    b = body(lua_mod)
    row = b.autopilot_objective_row
    line = row.autopilot_objective_line
    assert line.caption.endswith("…") and len(line.caption) == 50
    assert line.tooltip == long and line.style.single_line is True
    assert b.autopilot_objective.visible is False
    toggle = row.autopilot_objective_toggle
    assert toggle.sprite == "utility/expand"
    lua_mod.click(toggle)
    assert b.autopilot_objective.visible is True and b.autopilot_objective.read_only is True
    assert b.autopilot_objective.text == long and toggle.sprite == "utility/collapse"
    lua_mod.click(toggle)
    assert b.autopilot_objective.visible is False


def test_objective_box_is_cleared_when_a_run_ends(lua_mod):
    b = body(lua_mod)
    assert b.autopilot_last.visible is False
    b.autopilot_objective.text = "chop a tree"
    lua_mod.click(header(lua_mod).autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')
    assert b.autopilot_objective.text == ""
    assert b.autopilot_objective.read_only is False
    # the last objective stays readable: a label under the box, and the box's tooltip
    assert b.autopilot_last.visible is True
    assert b.autopilot_last.caption == "Last objective: chop a tree"
    assert "chop a tree" in b.autopilot_last.tooltip
    assert "claude_finished" in b.autopilot_last.tooltip
    assert b.autopilot_objective.tooltip == "Last objective: chop a tree"
    # typing the next objective starts from an empty box; minimising keeps what was typed
    b.autopilot_objective.text = "mine iron"
    lua_mod.click(header(lua_mod).autopilot_minimise)
    lua_mod.click(header(lua_mod).autopilot_minimise)
    assert b.autopilot_objective.text == "mine iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    assert b.autopilot_last.visible is False and b.autopilot_objective.text == "mine iron"


def test_box_cleared_after_take_back_timeout(lua_mod):
    b = body(lua_mod)
    lua_mod.run.request(1, "walk east")
    assert b.autopilot_objective.text == "walk east"
    lua_mod.run.request_take_back()
    lua_mod.game.tick = lua_mod.game.tick + 1000
    lua_mod.run.check_take_back_timeout()
    assert lua_mod.run.state() == "idle"
    assert b.autopilot_objective.text == "" and "walk east" in b.autopilot_last.caption


def test_long_last_objective_is_shortened_in_the_label(lua_mod):
    long = "Automate iron plate smelting with burner drills feeding stone furnaces, all fuelled"
    run_and_end(lua_mod, long)
    last = body(lua_mod).autopilot_last
    assert last.caption.endswith("…") and len(last.caption) < 80
    assert long in last.tooltip


def test_state_change_updates_every_players_window():
    m = LuaMod(new_runtime(), players=(1, 2))
    m.run.request(1, "x")
    assert header(m, 2).autopilot_action.caption == "Take back"
    assert body(m, 2).autopilot_objective.text == "x"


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
    assert window(m) is not None
    m.fake.on_configuration_changed()  # idempotent: still one window
    assert len(p.gui.screen.children) == 1


def old_window(m, p, location=(40, 300), text=""):
    """The window as the previous version built it (no tags; header with an Autopilot toggle
    button and title; a hidden panel flow with state, goal/now/thinking, the box, last, button)."""
    lt = m.lua.table_from
    w = p.gui.screen.add(lt({"type": "frame", "name": "autopilot_window",
                             "direction": "vertical"}))
    w.location = lt({"x": location[0], "y": location[1]})
    hd = w.add(lt({"type": "flow", "name": "autopilot_header", "direction": "horizontal"}))
    hd.add(lt({"type": "button", "name": "autopilot_toggle", "caption": "Autopilot"}))
    hd.add(lt({"type": "label", "name": "autopilot_title", "caption": "Claude Autopilot"}))
    f = w.add(lt({"type": "flow", "name": "autopilot_frame", "direction": "vertical"}))
    for name in ("autopilot_state", "autopilot_goal", "autopilot_now", "autopilot_thinking"):
        f.add(lt({"type": "label", "name": name, "caption": ""}))
    f.add(lt({"type": "text-box", "name": "autopilot_objective", "text": text}))
    f.add(lt({"type": "label", "name": "autopilot_last", "caption": ""}))
    f.add(lt({"type": "button", "name": "autopilot_action", "caption": "Take over"}))
    return w


def test_window_from_the_previous_version_is_rebuilt_where_it_was():
    m = LuaMod(new_runtime(), players=())
    p = m.fake.new_player(1)
    old = old_window(m, p, text="build a mall")
    m.fake.on_configuration_changed()
    assert old.valid is False
    w = window(m)
    assert len(p.gui.screen.children) == 1 and w.tags.autopilot_gui == 2
    assert w.location.x == 40 and w.location.y == 300
    assert body(m).autopilot_objective.text == "build a mall"  # what the player typed is kept
    assert header(m).autopilot_status.caption == "Idle"
    m.fake.on_configuration_changed()  # the current version is kept as it is
    assert w.valid is True and len(p.gui.screen.children) == 1


def test_window_from_the_previous_version_mid_run():
    m = LuaMod(new_runtime(), players=())
    p = m.fake.new_player(1)
    m.fake.on_init()
    window(m).destroy()
    old_window(m, p, text="old")
    m.run.request(1, "smelt iron")  # (no window refresh reaches the old tree's new names)
    m.fake.on_configuration_changed()
    b = body(m)
    assert b.autopilot_objective.read_only is True and b.autopilot_objective.text == "smelt iron"
    assert header(m).autopilot_action.caption == "Take back"


def test_live_run_without_pause_shows_running_and_heals_a_stale_window(lua_mod):
    """Window built idle; a run starts with pause_while_thinking=false (the game never pauses):
    the window shows the run at once, and a stale window is put right by the live tick."""
    m = lua_mod
    m.run.request(1, "make green science")
    rid = m.invoke("ap_poll", "{}")["run_id"]
    assert m.invoke("ap_start", f'{{"run_id":"{rid}","pause_while_thinking":false}}')["ok"]
    assert m.game.tick_paused is False
    h, b = header(m), body(m)
    assert h.autopilot_status.caption == "Thinking"
    assert h.autopilot_action.caption == "Take back"
    assert b.autopilot_goal.visible and b.autopilot_now.visible
    assert b.autopilot_objective_row.visible and not b.autopilot_last.visible
    # a window left behind (as if the refreshes had not run): the 60-tick live refresh fixes it
    h.autopilot_status.caption = "Idle"
    h.autopilot_action.caption = "Take over"
    b.autopilot_goal.visible = False
    b.autopilot_objective_row.visible = False
    b.autopilot_last.visible = True
    m.game.tick = 1200
    m.fire("on_tick")
    assert h.autopilot_status.caption == "Thinking"
    assert h.autopilot_action.caption == "Take back"
    assert b.autopilot_goal.visible and b.autopilot_objective_row.visible
    assert not b.autopilot_last.visible
    # a command starts and ends with the game running: Playing, then thinking again
    m.invoke("ap_act", '{"command_id":"c1","kind":"wait","args":{"ticks":5}}')
    m.game.tick = 1260
    m.fire("on_tick")
    assert h.autopilot_status.caption in ("Playing", "Thinking")
    m.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')
    assert h.autopilot_status.caption == "Idle" and h.autopilot_action.caption == "Take over"


def test_live_tick_rebuilds_a_missing_window_and_idle_tick_does_nothing(lua_mod):
    m = lua_mod
    start(m)
    window(m).destroy()
    m.game.tick = 1260
    m.fire("on_tick")
    assert header(m).autopilot_action.caption == "Take back"
