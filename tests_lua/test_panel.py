"""The Autopilot panel's status lines (scripts/panel.lua, gui.lua): Goal, Now / Last, the
Thinking chip and the objective's progress row. Display only: what the player can see and do is
unchanged."""
import json


def window(rt):
    return rt.player.gui.screen.autopilot_window


def panel(rt):
    return window(rt).autopilot_body


def chip(rt):
    return window(rt).autopilot_header.autopilot_status


def lines(rt):
    """{goal, now, thinking}: the goal and now lines' captions, the status chip's caption while
    it says Thinking (None: hidden / not thinking)."""
    f = panel(rt)
    out = {}
    for name in ("goal", "now"):
        el = f["autopilot_" + name]
        out[name] = el.caption if el.visible else None
    c = chip(rt).caption
    out["thinking"] = c if c.startswith("Thinking") else None
    return out


def progress(rt):
    row = panel(rt).autopilot_progress
    if not row.visible:
        return None
    return row.autopilot_progress_label.caption, row.autopilot_progress_bar.value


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
                         "thinking": "Thinking"}
    wait_cmd(rt, "w1", "Let the furnaces smelt")
    assert lines(rt)["now"] == "Now: wait: Let the furnaces smelt"
    assert lines(rt)["thinking"] is None  # running: the game runs, the player is not waited for
    rt.run_ticks(20)
    assert rt.status("w1")["status"] == "finished"
    assert lines(rt)["now"] == "Last: wait: Let the furnaces smelt"
    assert lines(rt)["thinking"] == "Thinking"
    # a why equal to kind (case-insensitive) is omitted instead of "Last: wait: Wait"
    wait_cmd(rt, "w2", "Wait")
    assert lines(rt)["now"] == "Now: wait"
    rt.run_ticks(20)
    assert lines(rt)["now"] == "Last: wait"


def test_thinking_seconds_come_from_the_companion_and_reset_with_commands(rt):
    rt.invoke("ap_poll", {"thinking_s": 40})
    assert lines(rt)["thinking"] == "Thinking 40 s"
    rt.invoke("ap_poll", {})  # a poll without the count keeps it
    assert lines(rt)["thinking"] == "Thinking 40 s"
    wait_cmd(rt, "w1", "wait")
    assert lines(rt)["thinking"] is None
    rt.run_ticks(20)
    assert lines(rt)["thinking"] == "Thinking"  # a new wait: no count until the companion's
    rt.invoke("ap_poll", {"thinking_s": 5})
    assert lines(rt)["thinking"] == "Thinking 5 s"
    r = rt.invoke("ap_poll", {"thinking_s": -1})
    assert r["ok"] is False and r["error"] == "bad_args"


def test_goal_wraps_onto_two_lines_and_now_is_one_short_line(rt):
    goal = "Automate iron plate smelting with burner drills feeding stone furnaces"
    rt.invoke("ap_goal", {"text": goal})
    why = "Walk to the labs at the north edge of the base to load the red science packs"
    wait_cmd(rt, "w1", why)
    f = panel(rt)
    g = f.autopilot_goal
    # the goal wraps (no cut at this length: up to two lines of the 536-px label)
    assert g.caption == "Goal: " + goal and g.tooltip == "Goal: " + goal
    assert g.style.single_line is False and g.style.maximal_width == 536
    assert g.style.name == "bold_label"
    n = f.autopilot_now
    full = "Now: wait: " + why
    assert n.caption.endswith("…") and len(n.caption) == 70, n.caption
    assert full.startswith(n.caption[:-1]) and n.tooltip == full
    assert n.style.single_line is True


def test_longest_goal_still_fits_two_lines_uncut(rt):
    goal = ("Build a second smelting column of twenty-four stone furnaces fed by burner drills "
            "on the east iron patch, then belt it")
    assert len(goal) <= 120
    rt.invoke("ap_goal", {"text": goal})
    g = panel(rt).autopilot_goal
    assert g.caption == "Goal: " + goal  # the 120-character cap fits the window: no cut
    assert g.tooltip == "Goal: " + goal


def test_progress_row_shows_the_objective_rate_against_its_target(rt):
    assert progress(rt) is None  # no rate target: hidden
    rt.lua.execute('prototypes.item["logistic-science-pack"] = {name = "logistic-science-pack", '
                   'stack_size = 200}')
    rt.world.flows["logistic-science-pack"] = rt.lua.table_from({"input": 228})  # 3.8 / s
    r = rt.invoke("ap_poll", {"objective_rate": {"item": "logistic-science-pack", "per_s": 10,
                                                 "unit": "s"}})
    assert r["ok"] is True and "objective_rate" not in r
    caption, value = progress(rt)
    assert caption == "Green science 3.8 / 10 per s" and abs(value - 0.38) < 1e-9
    tip = panel(rt).autopilot_progress.autopilot_progress_label.tooltip
    assert "last game minute" in tip and "10 game minutes" in tip


def test_progress_per_minute_target_and_plain_item_names(rt):
    rt.world.flows["iron-gear-wheel"] = rt.lua.table_from({"input": 45})
    rt.invoke("ap_poll", {"objective_rate": {"item": "iron-gear-wheel", "per_s": 1,
                                             "unit": "min"}})
    caption, value = progress(rt)
    assert caption == "Iron gear wheel 45.0 / 60 per min" and value == 0.75
    rt.world.flows["iron-gear-wheel"] = rt.lua.table_from({"input": 120})
    rt.invoke("ap_poll", {"objective_rate": {"item": "iron-gear-wheel", "per_s": 0.5,
                                             "unit": "min"}})
    assert progress(rt) == ("Iron gear wheel 120 / 30 per min", 1)


def test_progress_reads_the_statistics_at_most_once_per_five_seconds(rt):
    rt.invoke("ap_poll", {"objective_rate": {"item": "iron-plate", "per_s": 2, "unit": "s"}})
    assert progress(rt)[0] == "Iron plate 0.0 / 2 per s"
    reads = len(rt.world.stats_surfaces)
    rt.world.flows["iron-plate"] = rt.lua.table_from({"input": 60})
    wait_cmd(rt, "w1", "smelt", ticks=200)
    rt.run_ticks(100)
    assert progress(rt)[0] == "Iron plate 0.0 / 2 per s"  # read under 5 s ago: kept
    rt.run_ticks(150)  # past the next multiple of 300 ticks (and the wait's end)
    assert progress(rt)[0] == "Iron plate 1.0 / 2 per s"
    assert len(rt.world.stats_surfaces) - reads <= 2


def test_progress_hidden_without_a_target_for_this_run_or_an_unknown_item(rt, lua_mod):
    rt.invoke("ap_poll", {"objective_rate": {"item": "no-such-item", "per_s": 1, "unit": "s"}})
    assert progress(rt) is None
    rt.invoke("ap_poll", {"objective_rate": {"item": "iron-plate", "per_s": 1, "unit": "s"}})
    assert progress(rt) is not None
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "take_back"})
    assert progress(rt) is None
    rt._start(1)  # a new run: the old run's target is not shown
    assert progress(rt) is None
    for bad in ({"item": "iron-plate", "per_s": 0, "unit": "s"}, {"item": "", "per_s": 1,
                "unit": "s"}, {"item": "iron-plate", "per_s": 1, "unit": "h"}, "iron-plate"):
        r = rt.invoke("ap_poll", {"objective_rate": bad})
        assert r["ok"] is False and r["error"] == "bad_args", bad
    # idle: the target is not kept
    r = lua_mod.invoke("ap_poll", json.dumps({"objective_rate": {"item": "iron-plate",
                                                                 "per_s": 1, "unit": "s"}}))
    assert r["ok"] is True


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


def test_dev_panel_model_is_what_the_window_shows():
    from conftest import RT
    rt = RT(devtools=True)
    rt.invoke("ap_goal", {"text": "Smelt iron"})
    rt.invoke("ap_poll", {"objective_rate": {"item": "iron-plate", "per_s": 2, "unit": "s"}})
    iface = rt.m.fake.interfaces["claude-autopilot-test"]
    r = rt.m.to_py(iface.panel_lines())  # what devtools' dev_panel returns
    m = r["model"]
    assert m["status"]["caption"] == "Thinking" and m["status"]["key"] == "thinking"
    assert m["action"] == {"caption": "Take back", "enabled": True}
    assert m["goal"]["caption"] == "Goal: Smelt iron"
    assert m["progress"]["caption"] == "Iron plate 0.0 / 2 per s"
    assert m["objective"]["line"]["caption"] == "Objective: chop a tree"
    assert m["minimised"] is False
    (p,) = r["players"]
    c = p["captions"]
    assert c["status"] == "Thinking" and c["goal"] == "Goal: Smelt iron"
    assert c["progress"]["caption"] == "Iron plate 0.0 / 2 per s"
    assert c["objective_line"] == "Objective: chop a tree" and c["version"] == 6
