"""gui.lua against fake LuaGuiElements: the window's layout per run state, minimise, the
objective's collapse, and windows from older versions. The real look and feel is on the player's
checklist (the element tree is described at the top of gui.lua)."""
import pytest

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
    assert w.type == "frame" and w.style.width == 560 and w.tags.autopilot_gui == 6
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
    assert names(b) == ["autopilot_goal", "autopilot_now", "autopilot_model", "autopilot_usage",
                        "autopilot_progress",
                        "autopilot_objective_row", "autopilot_objective",
                        "autopilot_choice_row", "autopilot_exec_row", "autopilot_pause",
                        "autopilot_choice_notice",
                        "autopilot_last",
                        "autopilot_note_row", "autopilot_note_box", "autopilot_note_buttons"]
    assert b.autopilot_goal.style.name == "bold_label" and b.autopilot_goal.style.single_line is False
    assert b.autopilot_now.style.name == "grey_label"
    assert names(b.autopilot_progress) == ["autopilot_progress_label", "autopilot_progress_bar"]
    assert b.autopilot_progress.autopilot_progress_bar.type == "progressbar"
    assert names(b.autopilot_objective_row) == ["autopilot_objective_line",
                                                "autopilot_objective_toggle"]
    assert b.autopilot_objective.type == "text-box"


def test_window_is_wide_and_its_texts_name_no_model(lua_mod):
    w = window(lua_mod)
    b = body(lua_mod)
    assert w.style.width == 560
    assert b.autopilot_objective.style.width == 536 and b.autopilot_objective.style.height == 120
    assert header(lua_mod).autopilot_title.caption == "Autopilot"
    assert b.autopilot_note_row.autopilot_note_label.caption == "Add for the player"
    assert "Claude" not in b.autopilot_note_buttons.autopilot_note_rule.tooltip


def test_model_line_shows_while_live_and_the_last_one_when_idle(lua_mod):
    b = body(lua_mod)
    assert b.autopilot_model.visible is False
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}","model":"gpt-6.2-sol","player":"codex"}}')
    assert b.autopilot_model.visible and b.autopilot_model.caption == "Model: gpt-6.2-sol (Codex)"
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')
    assert b.autopilot_model.caption == "Last model: gpt-6.2-sol (Codex)"
    # a run started without a model: no model line
    lua_mod.run.request(1, "y")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    assert b.autopilot_model.visible is False
    # a resumed run's companion sends it with ap_model; bad args are refused
    assert lua_mod.invoke("ap_model", '{"model":"claude-haiku-5-5","player":"claude"}')["ok"]
    assert b.autopilot_model.caption == "Model: claude-haiku-5-5 (Claude)"
    assert lua_mod.invoke("ap_model", '{"model":5}')["error"] == "bad_args"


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
    # started paused, no command yet: the player is thinking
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
    assert line.caption.endswith("…") and len(line.caption) == 75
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
    long = ("Automate iron plate smelting with burner drills feeding stone furnaces, all fuelled "
            "by hand at first and later by a coal belt, then mine copper the same way")
    run_and_end(lua_mod, long)
    last = body(lua_mod).autopilot_last
    assert last.caption.endswith("…") and len(last.caption) < 120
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
    hd.add(lt({"type": "label", "name": "autopilot_title", "caption": "Autopilot"}))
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
    assert len(p.gui.screen.children) == 1 and w.tags.autopilot_gui == 6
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


# ------------------------------------------------------------------ "Add for the player" (notes)

def note_els(m):
    b = body(m)
    return b.autopilot_note_row, b.autopilot_note_box, b.autopilot_note_buttons


def test_note_row_is_collapsed_by_default(lua_mod):
    row, box, buttons = note_els(lua_mod)
    assert row.autopilot_note_label.caption == "Add for the player"
    assert row.autopilot_note_toggle.sprite == "utility/expand"
    assert not row.autopilot_note_state.visible
    assert not box.visible and not buttons.visible
    assert box.type == "text-box"
    assert names(buttons) == ["autopilot_note_rule", "autopilot_note_lesson"]
    assert buttons.autopilot_note_rule.caption == "Add rule"
    assert buttons.autopilot_note_lesson.caption == "Add lesson"


def test_note_toggle_expands_and_collapses(lua_mod):
    row, box, buttons = note_els(lua_mod)
    lua_mod.click(row.autopilot_note_toggle)
    assert box.visible and buttons.visible
    assert row.autopilot_note_toggle.sprite == "utility/collapse"
    lua_mod.click(row.autopilot_note_toggle)
    assert not box.visible and not buttons.visible


def send(m, kind, text):
    row, box, buttons = note_els(m)
    m.click(row.autopilot_note_toggle) if not box.visible else None
    box.text = text
    m.click(buttons.autopilot_note_rule if kind == "rule" else buttons.autopilot_note_lesson)


def test_add_rule_queues_a_note_and_shows_sent_then_seen(lua_mod):
    m = lua_mod
    send(m, "rule", "  never   build on the lake\n")
    row, box, _ = note_els(m)
    assert box.text == "" and row.autopilot_note_state.visible
    assert row.autopilot_note_state.caption == "sent"
    out = m.invoke("ap_poll", "{}")
    (n,) = out["notes"]
    assert (n["kind"], n["text"], n["tick"]) == ("rule", "never build on the lake", 1000)
    assert n["player"] and isinstance(n["id"], int)
    assert row.autopilot_note_state.caption == "sent"   # polling alone does not mark it seen
    again = m.invoke("ap_poll", "{}")
    assert [x["id"] for x in again["notes"]] == [n["id"]]
    m.invoke("ap_poll", '{"ack_notes":[%d]}' % n["id"])
    assert row.autopilot_note_state.caption == "seen"
    assert "notes" not in m.invoke("ap_poll", "{}")


def test_add_lesson_kind_and_order(lua_mod):
    m = lua_mod
    send(m, "lesson", "the lake is south")
    send(m, "rule", "keep belts straight")
    kinds = [(n["kind"], n["text"]) for n in m.invoke("ap_poll", "{}")["notes"]]
    assert kinds == [("lesson", "the lake is south"), ("rule", "keep belts straight")]


def test_blank_and_long_notes_are_refused_and_kept_in_the_box(lua_mod):
    m = lua_mod
    send(m, "rule", "   ")
    assert "notes" not in m.invoke("ap_poll", "{}")
    assert any("type the note" in line for line in m.printed())
    send(m, "rule", "x" * 301)
    _, box, _ = note_els(m)
    assert box.text == "x" * 301 and "notes" not in m.invoke("ap_poll", "{}")
    assert any("at most 300" in line for line in m.printed())
    send(m, "rule", "x" * 300)
    assert len(m.invoke("ap_poll", "{}")["notes"][0]["text"]) == 300


def test_notes_work_while_a_run_is_live(lua_mod):
    m = lua_mod
    start(m)
    send(m, "rule", "no coal for power")
    assert m.invoke("ap_poll", "{}")["notes"][0]["text"] == "no coal for power"


def test_pending_notes_are_capped_and_ack_validates(lua_mod):
    m = lua_mod
    for i in range(20):
        send(m, "lesson", f"fact {i}")
    send(m, "lesson", "one too many")
    assert len(m.invoke("ap_poll", "{}")["notes"]) == 20
    assert any("too many notes" in line for line in m.printed())
    assert m.invoke("ap_poll", '{"ack_notes":"x"}')["ok"] is False
    assert m.invoke("ap_poll", '{"ack_notes":["a"]}')["ok"] is False


def test_poll_carries_the_lineage_id(lua_mod):
    m = lua_mod
    assert "lineage_id" not in m.invoke("ap_poll", "{}")
    m.invoke("ap_setup", '{"lineage_id":"abcdefgh12345678"}')
    assert m.invoke("ap_poll", "{}")["lineage_id"] == "abcdefgh12345678"


MODELS = {"options": [{"id": "claude-fable-5-2", "label": "Fable 5.2", "player": "claude"},
                      {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5", "player": "claude"},
                      {"id": "gpt-6.2-sol", "label": "Codex Sol", "player": "codex"}],
          "current": {"id": "claude-sonnet-5-5", "effort": "high"}}


def call(m, name, args):
    import json
    return m.invoke(name, json.dumps(args))


def row(m):
    return body(m).autopilot_choice_row


def items(dd):
    its = dd["items"]
    return [its[i] for i in range(1, len(its) + 1)]


def test_dropdowns_hidden_until_the_companion_sends_models(lua_mod):
    assert row(lua_mod).visible is False
    assert call(lua_mod, "ap_models", {"options": []})["error"] == "bad_args"
    assert lua_mod.invoke("ap_poll", "{}").get("models_set") is None


def test_agy_options_and_model_line(lua_mod):
    opts = dict(MODELS, options=MODELS["options"] + [
        {"id": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)", "player": "agy"}])
    assert call(lua_mod, "ap_models", opts)["ok"] is True
    assert items(row(lua_mod).autopilot_model_dd)[-1] == "Gemini 4 Hydrogen (High)"
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    call(lua_mod, "ap_start", {"run_id": rid, "model": "gemini-4-hydrogen-high", "player": "agy"})
    assert body(lua_mod).autopilot_model.caption == "Model: gemini-4-hydrogen-high (Antigravity)"


def test_dropdowns_show_the_companions_options_and_current(lua_mod):
    assert call(lua_mod, "ap_models", MODELS)["ok"] is True
    r = row(lua_mod)
    assert r.visible is True
    assert items(r.autopilot_model_dd) == ["Fable 5.2", "Sonnet 5.5", "Codex Sol"]
    assert r.autopilot_model_dd.selected_index == 2
    assert items(r.autopilot_effort_dd) == ["low", "medium", "high", "default"]
    assert r.autopilot_effort_dd.selected_index == 3
    assert r.autopilot_model_dd.enabled is True and r.autopilot_effort_dd.enabled is True
    assert lua_mod.invoke("ap_poll", "{}")["models_set"] is True
    texts = [c.caption for c in (r.autopilot_model_label, r.autopilot_effort_label)]
    assert not any("Claude" in t for t in texts)


def test_choice_goes_with_take_over_and_shows_in_poll(lua_mod):
    call(lua_mod, "ap_models", MODELS)
    r = row(lua_mod)
    lua_mod.select(r.autopilot_model_dd, 3)
    lua_mod.select(r.autopilot_effort_dd, 1)
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    poll = lua_mod.invoke("ap_poll", "{}")
    assert poll["state"] == "requested"
    assert poll["choice"] == {"model": "gpt-6.2-sol", "effort": "low",
                              "executor_model": "same", "executor_effort": "same",
                              "pause_while_thinking": False}


def test_dropdowns_disabled_while_running_and_show_the_run_model(lua_mod):
    call(lua_mod, "ap_models", MODELS)
    r = row(lua_mod)
    lua_mod.select(r.autopilot_model_dd, 1)
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    call(lua_mod, "ap_start", {"run_id": rid})
    assert r.autopilot_model_dd.enabled is False and r.autopilot_effort_dd.enabled is False
    assert r.autopilot_model_dd.selected_index == 1
    call(lua_mod, "ap_end", {"run_id": rid, "reason": "done"})
    assert r.autopilot_model_dd.enabled is True
    assert r.autopilot_model_dd.selected_index == 1  # the player's pick is kept


def test_refusal_notice_shows_and_the_next_take_over_clears_it(lua_mod):
    call(lua_mod, "ap_models", dict(MODELS, notice="Unknown model 'x'."))
    n = body(lua_mod).autopilot_choice_notice
    assert n.visible is True and "Unknown model" in n.caption
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    assert n.visible is False


def xrow(m):
    return body(m).autopilot_exec_row


def test_executor_row_offers_same_then_the_models(lua_mod):
    assert xrow(lua_mod).visible is False
    call(lua_mod, "ap_models", MODELS)
    x = xrow(lua_mod)
    assert x.visible is True
    assert items(x.autopilot_exec_model_dd) == ["Same as planner", "Fable 5.2", "Sonnet 5.5",
                                                "Codex Sol"]
    assert items(x.autopilot_exec_effort_dd) == ["Same as planner", "low", "medium", "high"]
    assert x.autopilot_exec_model_dd.selected_index == 1  # same as planner by default
    assert x.autopilot_exec_effort_dd.selected_index == 1
    assert x.autopilot_exec_model_dd.enabled is True
    assert "Claude" not in x.autopilot_exec_label.caption


def test_executor_row_shows_the_companions_executor(lua_mod):
    call(lua_mod, "ap_models", dict(MODELS, current=dict(MODELS["current"], executor="gpt-6.2-sol",
                                                         executor_effort="low")))
    x = xrow(lua_mod)
    assert x.autopilot_exec_model_dd.selected_index == 4
    assert x.autopilot_exec_effort_dd.selected_index == 2


def test_executor_choice_goes_with_take_over_and_locks_while_running(lua_mod):
    call(lua_mod, "ap_models", MODELS)
    x = xrow(lua_mod)
    lua_mod.select(x.autopilot_exec_model_dd, 4)
    lua_mod.select(x.autopilot_exec_effort_dd, 2)
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    poll = lua_mod.invoke("ap_poll", "{}")
    assert poll["choice"]["executor_model"] == "gpt-6.2-sol"
    assert poll["choice"]["executor_effort"] == "low"
    call(lua_mod, "ap_start", {"run_id": poll["run_id"]})
    assert x.autopilot_exec_model_dd.enabled is False and x.autopilot_exec_effort_dd.enabled is False
    assert x.autopilot_exec_model_dd.selected_index == 4
    call(lua_mod, "ap_end", {"run_id": poll["run_id"], "reason": "done"})
    assert x.autopilot_exec_model_dd.enabled is True
    assert x.autopilot_exec_model_dd.selected_index == 4  # the pick is kept


def pause_box(m, i=1):
    return body(m, i).autopilot_pause


def test_pause_box_is_off_until_the_companion_says_otherwise(lua_mod):
    b = pause_box(lua_mod)
    assert b.type == "checkbox" and b.caption == "Pause while thinking"
    assert b.visible is True and b.enabled is True and b.state is False
    assert "pauses" in b.tooltip and "game time" in b.tooltip
    assert not any(w in b.caption + b.tooltip for w in ("Claude", "Codex", "Anthropic", "OpenAI"))
    call(lua_mod, "ap_models", dict(MODELS, current=dict(MODELS["current"],
                                                         pause_while_thinking=True)))
    assert b.state is True  # the companion's setting is the default
    call(lua_mod, "ap_models", MODELS)
    assert b.state is False  # a companion that does not say: off


def test_pause_choice_goes_with_take_over_without_models(lua_mod):
    lua_mod.check(pause_box(lua_mod), True)
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    poll = lua_mod.invoke("ap_poll", "{}")
    assert poll["state"] == "requested" and poll["choice"] == {"pause_while_thinking": True}


def test_pause_choice_is_remembered_per_player_and_locks_while_running(lua_mod):
    call(lua_mod, "ap_models", dict(MODELS, current=dict(MODELS["current"],
                                                         pause_while_thinking=True)))
    b = pause_box(lua_mod)
    lua_mod.check(b, False)  # the player's pick beats the companion's default
    call(lua_mod, "ap_models", dict(MODELS, current=dict(MODELS["current"],
                                                         pause_while_thinking=True)))
    assert b.state is False
    body(lua_mod).autopilot_objective.text = "make iron"
    lua_mod.click(header(lua_mod).autopilot_action)
    poll = lua_mod.invoke("ap_poll", "{}")
    assert poll["choice"]["pause_while_thinking"] is False
    assert b.enabled is False and b.state is False  # requested: the request's
    assert call(lua_mod, "ap_start", {"run_id": poll["run_id"], "pause_while_thinking": False})["ok"]
    assert b.enabled is False and b.state is False  # running: the run's
    call(lua_mod, "ap_end", {"run_id": poll["run_id"], "reason": "done"})
    assert b.enabled is True and b.state is False  # the pick is kept
    # a run started paused shows ticked while live
    lua_mod.check(b, True)
    body(lua_mod).autopilot_objective.text = "make copper"
    lua_mod.click(header(lua_mod).autopilot_action)
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    call(lua_mod, "ap_start", {"run_id": rid, "pause_while_thinking": True})
    assert b.state is True and b.enabled is False
    call(lua_mod, "ap_end", {"run_id": rid, "reason": "done"})
    assert b.state is True


USAGE_RUN = ('{"in":700000,"cache_write":1900000,"cache_read":45000000,"out":610000,'
             '"usd":14.2}')


def test_usage_line_shows_the_run_tokens_and_the_last_run_when_idle(lua_mod):
    b = body(lua_mod)
    assert b.autopilot_usage.visible is False
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    assert lua_mod.invoke("ap_usage", '{"run":' + USAGE_RUN + ',"sessions":12,'
                          '"session":{"in":10,"cache_write":0,"cache_read":2000,"out":5}}')["ok"]
    cap = b.autopilot_usage.caption
    assert cap == "Tokens: 47.6M (cache 46.9M) · out 0.61M · ~$14.20 · 12 sessions"
    tip = b.autopilot_usage.tooltip
    assert "approximate" in tip and "on-demand API rates" in tip and "This session" in tip
    assert "Claude" not in cap and "Claude" not in tip
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"claude_finished"}}')
    assert b.autopilot_usage.caption.startswith("Last run tokens: 47.6M")
    # a new run clears it until the companion sends that run's
    lua_mod.run.request(1, "y")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}')
    assert b.autopilot_usage.visible is False


def test_usage_line_without_a_price_or_with_one_session(lua_mod):
    b = body(lua_mod)
    assert lua_mod.invoke("ap_usage", '{"run":{"in":5,"cache_write":0,"cache_read":0,"out":950},'
                          '"sessions":1}')["ok"]
    assert b.autopilot_usage.caption == "Last run tokens: 5 (cache 0) · out 950 · 1 session"
    assert "No price" in b.autopilot_usage.tooltip


@pytest.mark.parametrize("args", ['{}', '{"run":{"in":1}}', '{"run":5}',
                                  '{"run":{"in":-1,"cache_write":0,"cache_read":0,"out":0}}',
                                  '{"run":{"in":1,"cache_write":0,"cache_read":0,"out":0},'
                                  '"sessions":"x"}'])
def test_usage_bad_args_are_refused(lua_mod, args):
    assert lua_mod.invoke("ap_usage", args)["error"] == "bad_args"


def test_usage_tooltip_shows_the_executors_share(lua_mod):
    b = body(lua_mod)
    ok = lua_mod.invoke("ap_usage", '{"run":' + USAGE_RUN + ',"executor":{"in":100000,'
                        '"cache_write":0,"cache_read":12000000,"out":100000,"usd":0.4}}')
    assert ok["ok"]
    assert "executor: 12.2M tokens ~$0.40" in b.autopilot_usage.tooltip
    bad = lua_mod.invoke("ap_usage", '{"run":' + USAGE_RUN + ',"executor":{"in":1}}')
    assert bad["error"] == "bad_args"



def _element_names(el):
    out = []
    for c in el.children.values():  # a Lua table: iterating it gives the indexes
        if c.name:
            out.append(c.name)
        out.extend(_element_names(c))
    return sorted(out)


def test_the_window_element_set_changes_only_with_a_version_bump():
    """A saved window is rebuilt only when its version tag differs, so a window of the same
    version missing an element crashes the next refresh (a usage label and an executor row once
    came in without a bump). gui_elements.json pins the element names per version: changing
    them means bumping VERSION in gui.lua and recording the new set under the new version."""
    import json, pathlib
    m = LuaMod(new_runtime())
    w = window(m)
    version, names = w.tags.autopilot_gui, _element_names(w)
    seen = json.loads(pathlib.Path(__file__).with_name("gui_elements.json").read_text())
    assert str(version) in seen, f"record VERSION {version}'s elements in gui_elements.json"
    assert seen[str(version)] == names, \
        "the window's elements changed: bump VERSION in gui.lua and record the new set"
