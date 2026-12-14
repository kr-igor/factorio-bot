"""Planner calls saved (live runs 2026-12-14): lists sent as JSON text are taken, plan names are
case-blind, a bad_args refusal carries a correct example, tool_help too."""
from autopilot import tiers
from autopilot.planning import plans
from autopilot.tools import _lenient, _structured_params


def test_lenient_takes_json_text_for_list_and_object_parameters():
    structured = frozenset({"tiles", "params"})
    args = {"tiles": '[{"x1": -2, "y1": -8, "x2": 2, "y2": -4}]', "params": "{}",
            "name": "[not a list]", "why": "w"}
    out = _lenient(args, {"tiles", "params", "name", "why"}, structured)
    assert out["tiles"] == [{"x1": -2, "y1": -8, "x2": 2, "y2": -4}] and out["params"] == {}
    assert out["name"] == "[not a list]"  # not a structured parameter: left as text
    assert _lenient({"tiles": "[broken"}, None, structured)["tiles"] == "[broken"
    assert _lenient({"tiles": '"text"'}, None, structured)["tiles"] == '"text"'


def test_structured_params_skip_parameters_that_take_text():
    schema = {"properties": {"tiles": {"type": "array"}, "goal": {"type": "object"},
                             "avoid": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                             "inputs": {"anyOf": [{"type": "object"}, {"type": "null"}]},
                             "x": {"type": "number"}}}
    assert _structured_params(schema) == {"tiles", "goal", "inputs"}


async def test_platform_build_takes_its_lists_as_json_text(tools, fake_game):
    fake_game.set_outcome("platform_build", "finished", None, ticks=0)
    r = await tools.call("platform_build", {
        "platform": "science-1", "why": "w",
        "tiles": '[{"x1": -2, "y1": -8, "x2": 3, "y2": -4}]',
        "entities": '[{"name": "asteroid-collector", "x": 0, "y": -6, "direction": "north"}]'})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1][1]["tiles"] == [{"x1": -2, "y1": -8, "x2": 3, "y2": -4}]


def test_plan_names_are_case_blind(tmp_path):
    store = plans.PlanStore(tmp_path)
    assert store.check_name("ht2_feedA") == "ht2_feeda"
    rec = store.save("ht2_feedA", {"plan": {"entities": []}})
    assert rec["name"] == "ht2_feeda" and store.exists("HT2_FEEDA")
    assert store.load("ht2_FeedA")["name"] == "ht2_feeda"


async def test_a_bad_args_refusal_carries_an_example(tools):
    r = await tools.call("route", {"kind": "belt", "start": {"x": 1, "y": 1},
                                   "goal": {"join": {"x": 9, "y": 1}}})
    assert r["reason"] == "bad_args" and r["example"] == tiers.EXAMPLES["route"]
    r = await tools.call("insert", {"unit_number": 5, "why": "w"})  # a core tool: from its schema
    assert r["reason"] == "bad_args" and set(r["example"]) == {"unit_number", "item", "count", "why"}
    assert "usage" not in r


async def test_tool_help_carries_the_example(tools):
    r = await tools.call("tool_help", {"name": "platform_build"})
    assert r["example"] == tiers.EXAMPLES["platform_build"]


async def test_the_hand_written_examples_pass_their_tools_argument_names(tools):
    full = {t.name: t for t in await tools.list_tools()}
    for name, ex in tiers.EXAMPLES.items():
        if name not in full:
            continue
        props = full[name].input_schema.get("properties", {})
        assert set(ex) <= set(props), name
        assert set(full[name].input_schema.get("required", [])) <= set(ex), name


# ------------------------------------------------------------------ continue_command's wait

async def _running(d, seconds, result=None):
    import asyncio

    async def work():
        await asyncio.sleep(seconds)
        return result or {"status": "done", "report": "DONE"}
    d._task = asyncio.create_task(work())


async def test_continue_waits_until_the_session_is_done(game, run, monkeypatch):
    from autopilot import delegate
    monkeypatch.setattr(delegate, "WAKE_POLL_S", 0.05)
    d = delegate.Delegation(timeline=run.timeline, game=game, starter=None, yield_s=0.1,
                            continue_s=5.0)
    await _running(d, 0.4)
    r = await d.wait_more(d.continue_s, wake=lambda: None)
    assert r["status"] == "done" and not d.busy


async def test_continue_is_woken_by_an_alert_and_yields_at_its_cap(game, run, monkeypatch):
    from autopilot import delegate
    monkeypatch.setattr(delegate, "WAKE_POLL_S", 0.05)
    d = delegate.Delegation(timeline=run.timeline, game=game, starter=None, continue_s=0.2)
    await _running(d, 30)
    r = await d.wait_more(d.continue_s, wake=lambda: None)
    assert r["status"] == "yielded" and "woken" not in r and "up to 0 min" not in r["next"]
    calls = []
    r = await d.wait_more(5.0, wake=lambda: (calls.append(1), "an alert" if len(calls) > 2
                                             else None)[1])
    assert r["status"] == "yielded" and r["woken"] == "an alert" and len(calls) == 3
    d.on_events({"events": [{"event": "attacked"}, {"event": "destroyed"}, {"event": "x"}]})
    assert d.attack_events() == 2
    d._task.cancel()


async def test_planner_wake_reasons(game, run, settings):
    from autopilot import areas, delegate
    from autopilot.tools import build_server
    d = delegate.Delegation(timeline=run.timeline, game=game, starter=None)
    server = build_server(game, run, settings, delegation=d)
    assert server._planner_wake(0) is None
    d.on_events({"events": [{"event": "attacked"}]})
    assert "attacks: 1" in server._planner_wake(0) and server._planner_wake(1) is None
    server.watch = areas.AreaWatch(("supply",))
    server.watch.for_planner[("k",)] = {"area": "supply"}
    assert "area_alerts" in server._planner_wake(1)


# ------------------------------------------------------------------ a fresh session's first message

async def test_orientation_carries_the_first_reads_and_marks_them_seen(tools, fake_game):
    from autopilot import launcher
    from autopilot import tools as tools_mod
    server = tools.server
    server.run_record.notes_write("# State\niron 30/s")
    status = await server.orientation()
    for head in ("## notebook", "## observe_self", "## spm", "## research", "## area_status"):
        assert head in status, head
    assert "iron 30/s" in status and len(status) < 14000
    assert (await tools.call("notes_read", {}))["notes"] == tools_mod.UNCHANGED
    text = launcher.oriented(launcher.HANDOFF_PROMPT, status)
    assert launcher.ORIENTED in text and launcher.READ_AND_OBSERVE not in text
    assert text.endswith("iron 30/s\n") or "## area_status" in text
    assert launcher.oriented(launcher.GIVE_UP_REVIEW, status) == launcher.GIVE_UP_REVIEW


async def test_a_long_notebook_is_cut_and_not_marked_seen(tools, fake_game):
    from autopilot import tools as tools_mod
    server = tools.server
    server.run_record.notes_write("n" * (tools_mod.ORIENT_NOTES_CHARS + 500))
    status = await server.orientation()
    assert f"notes_read with from_char {tools_mod.ORIENT_NOTES_CHARS}" in status
    assert (await tools.call("notes_read", {}))["notes"] != tools_mod.UNCHANGED


async def test_a_failed_read_is_reported_in_its_part(tools, fake_game, monkeypatch):
    from autopilot.protocol import GameError
    server = tools.server

    async def broken(args):
        raise GameError("no_character", "no character")
    monkeypatch.setitem(server._handlers, "spm", broken)
    status = await server.orientation()
    assert '## spm\n{"status":"error","reason":"no_character"' in status
