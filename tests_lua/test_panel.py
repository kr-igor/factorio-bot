"""The Autopilot panel's status lines (scripts/panel.lua, gui.lua): Goal, Now / Last, Thinking.
Display only: what Claude can see and do is unchanged."""
import json


def window(rt):
    return rt.player.gui.screen.autopilot_window


def panel(rt):
    w = window(rt)
    f = w.autopilot_frame
    if not f.visible:
        rt.m.click(w.autopilot_header.autopilot_toggle)
    return f


def lines(rt):
    f = panel(rt)
    out = {}
    for name in ("goal", "now", "thinking"):
        el = f["autopilot_" + name]
        out[name] = el.caption if el.visible else None
    return out


def wait_cmd(rt, cid, why, ticks=10):
    return rt.invoke("ap_act", {"command_id": cid, "kind": "wait", "args": {"ticks": ticks},
                                "why": why})


def test_goal_is_shown_and_kept_until_changed(rt):
    r = rt.invoke("ap_goal", {"text": "  Get   red science   running  "})
    assert r["ok"] is True and r["goal"] == "Get red science running"
    assert lines(rt)["goal"] == "Goal: Get red science running"
    wait_cmd(rt, "w1", "let the furnaces work")
    rt.run_ticks(20)
    assert lines(rt)["goal"] == "Goal: Get red science running"
    rt.invoke("ap_goal", {"text": "Build a second smelter column"})
    assert lines(rt)["goal"] == "Goal: Build a second smelter column"


def test_goal_bad_args_and_no_run(rt, lua_mod):
    for args in ({}, {"text": 5}, {"text": "x" * 121}):
        r = rt.invoke("ap_goal", args)
        assert r["ok"] is False and r["error"] == "bad_args", r
    assert lines(rt)["goal"] == "Goal: (none set yet)"
    r = lua_mod.invoke("ap_goal", json.dumps({"text": "x"}))
    assert r["ok"] is False and r["error"] == "no_run"


def test_now_shows_the_command_and_its_why_then_last_and_thinking(rt):
    assert lines(rt) == {"goal": "Goal: (none set yet)", "now": "Now: (no command yet)",
                         "thinking": "Thinking…"}
    wait_cmd(rt, "w1", "Let the furnaces smelt")
    assert lines(rt)["now"] == "Now: wait: Let the furnaces smelt"
    assert lines(rt)["thinking"] is None  # running: the game runs, Claude is not waited for
    rt.run_ticks(20)
    assert rt.status("w1")["status"] == "finished"
    assert lines(rt)["now"] == "Last: wait: Let the furnaces smelt"
    assert lines(rt)["thinking"] == "Thinking…"


def test_thinking_seconds_come_from_the_companion_and_reset_with_commands(rt):
    rt.invoke("ap_poll", {"thinking_s": 40})
    assert lines(rt)["thinking"] == "Thinking… 40 s"
    rt.invoke("ap_poll", {})  # a poll without the count keeps it
    assert lines(rt)["thinking"] == "Thinking… 40 s"
    wait_cmd(rt, "w1", "wait")
    assert lines(rt)["thinking"] is None
    rt.run_ticks(20)
    assert lines(rt)["thinking"] == "Thinking…"  # a new wait: no count until the companion's
    rt.invoke("ap_poll", {"thinking_s": 5})
    assert lines(rt)["thinking"] == "Thinking… 5 s"
    r = rt.invoke("ap_poll", {"thinking_s": -1})
    assert r["ok"] is False and r["error"] == "bad_args"


def test_long_text_is_cut_with_an_ellipsis_and_kept_in_the_tooltip(rt):
    goal = "Automate iron plate smelting with burner drills feeding stone furnaces"
    rt.invoke("ap_goal", {"text": goal})
    why = "Walk to the labs at the north edge of the base to load the red science packs"
    wait_cmd(rt, "w1", why)
    f = panel(rt)
    for el, full in ((f.autopilot_goal, "Goal: " + goal),
                     (f.autopilot_now, "Now: wait: " + why)):
        assert el.caption.endswith("…") and len(el.caption) == 52, el.caption
        assert full.startswith(el.caption[:-1]) and el.tooltip == full
        assert el.style.maximal_width == 320 and el.style.single_line is True


def test_a_command_without_why_shows_its_kind(rt):
    rt.act("w1", "wait", {"ticks": 5})
    assert lines(rt)["now"] == "Now: wait"


def test_display_only_nothing_claude_reads_changes(rt):
    before = (rt.invoke("ap_observe_self"), rt.poll())
    rt.invoke("ap_goal", {"text": "a goal"})
    rt.invoke("ap_poll", {"thinking_s": 10})
    after = (rt.invoke("ap_observe_self"), rt.poll())
    assert before == after
    assert "goal" not in after[1] and "thinking_s" not in after[1]


def test_lines_hidden_when_idle_and_new_run_clears_now(rt):
    rt.invoke("ap_goal", {"text": "g"})
    wait_cmd(rt, "w1", "why")
    rt.run_ticks(20)
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "take_back"})
    assert lines(rt) == {"goal": None, "now": None, "thinking": None}
    rt._start(1)
    assert lines(rt)["now"] == "Now: (no command yet)"
    assert lines(rt)["goal"] == "Goal: g"  # kept: the companion re-sends its own on start


def test_refused_command_does_not_change_now(rt):
    wait_cmd(rt, "w1", "first")
    r = rt.invoke("ap_act", {"command_id": "w2", "kind": "wait", "args": {"ticks": 5},
                             "why": "second"})
    assert r["ok"] is False and r["error"] == "busy"
    assert lines(rt)["now"] == "Now: wait: first"


def test_a_window_from_before_the_status_lines_gets_them_after_the_state(rt):
    f = panel(rt)
    for name in ("autopilot_goal", "autopilot_now", "autopilot_thinking"):
        f[name].destroy()
    rt.m.fake.on_configuration_changed()
    names = [f.children[i].name for i in range(1, len(f.children) + 1)]
    assert names[:4] == ["autopilot_state", "autopilot_goal", "autopilot_now",
                         "autopilot_thinking"]
    assert lines(rt)["now"] == "Now: (no command yet)"
