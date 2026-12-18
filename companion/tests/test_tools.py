"""MCP game tools, called through the SDK's in-process client against FakeGame."""
import asyncio
import json
import math
import time

import pytest

from autopilot.game import GameClient
from autopilot.protocol import GameError
from autopilot.rcon import RconClient
from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS, PLANNING_TOOLS, build_server
from fake_game import PASSWORD

ALL_TOOLS = {"observe_self", "scan", "research", "walk_to", "ride", "pave", "mine", "craft", "craft_cancel",
             "place", "place_line",
             "build_plan", "pickup", "mine_area", "pickup_many", "belt_clear", "upgrade",
             "insert", "take", "service", "equip", "unequip", "set_filters", "set_splitter", "set_requests",
             "insert_modules", "remove_modules", "set_train_stop", "set_schedule", "configure",
             "shoot", "attack_base", "repair", "use_item", "grid_insert", "grid_remove", "enemies",
             "rocket_silo", "platform_create", "platform_schedule", "platform_requests",
             "landing_pad_requests", "platform_build", "space_travel", "rocket_silos", "platforms",
             "landing_pad", "surfaces",
             "set_research", "wait", "trains", "rail_line",
             "entity", "data", "production", "spm", "stock", "trace",
             "area_status", "power", "pollution", "finished", "map", "can_place",
             "supply", "bottlenecks", "efficiency", "network", "circuit", "wire", "set_circuit",
             "set_combinator",
             "place_ghost", "deconstruct_mark", "cancel_mark", "cancel_ghosts",
             "continue_command", "cancel", "do", "belt_line",
             "notes_read", "notes_write", "goal", "decide", "lesson", "wiki_search", "wiki", "calc_rates", "calc_research",
             "where", "plan_transform", "plan_tile", "plan_footprint", "plan_check", "plan_rates",
             "route", "plan_save", "plan_show", "plan_list", "plan_delete", "plan_bill",
             "rebuild_list", "rebuild_plan", "focus"}
ALL_TOOLS |= {"tool_help", "script_save", "script_edit", "place_block", "script_run", "script_show", "script_list", "script_delete"}


def _tool_calls(run):
    return [e for e in run.timeline_entries() if e["kind"] == "tool_call"]


# ------------------------------------------------------------------ listing

async def test_lists_exactly_the_game_tools_with_closed_schemas(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed) == ALL_TOOLS == set(ACTION_TOOLS) | set(OBSERVATION_TOOLS) | set(
        PLANNING_TOOLS) | {"tool_help", "notes_read", "notes_write", "goal", "decide", "lesson", "wiki_search", "wiki",
        "focus"}
    for t in listed.values():
        assert t.description
        assert "additionalProperties" not in t.input_schema  # unknown arguments are refused by dispatch
        assert "title" not in json.dumps(t.input_schema.get("properties", {}))
    walk = listed["walk_to"].input_schema
    assert set(walk["required"]) == {"x", "y", "why"}
    assert walk["properties"]["x"]["type"] == "number"
    assert "why" in listed["mine"].input_schema["required"]
    assert listed["observe_self"].input_schema.get("required", []) == []


def test_cap_must_stay_below_claude_code_tool_timeout(game, run, settings):
    settings.action_cap_s = 600
    with pytest.raises(ValueError, match="MCP_TOOL_TIMEOUT"):
        build_server(game, run, settings)


# ------------------------------------------------------------------ garbage from Claude

@pytest.mark.parametrize("why", [None, "", "   "])
async def test_a_missing_or_blank_why_defaults_to_the_tool_and_is_marked(tools, fake_game, run,
                                                                          why):
    # live run 2026-12-16: 165 calls refused for a missing why; the call goes on, marked
    args = {"x": 1, "y": 1} if why is None else {"x": 1, "y": 1, "why": why}
    r = await tools.call("walk_to", args)
    assert r["status"] == "finished", r
    assert [k for k, _ in fake_game.acts] == ["walk_to"]
    assert fake_game.whys[-1] is None  # default why isn't sent to the panel as "walk_to: walk_to"
    e = _tool_calls(run)[-1]
    assert e["tool"] == "walk_to" and e["why"] == "walk_to" and e["why_default"] is True


async def test_a_given_why_is_not_marked_default(tools, fake_game, run):
    await tools.call("walk_to", {"x": 1, "y": 1, "why": "to the ore"})
    e = _tool_calls(run)[-1]
    assert e["why"] == "to the ore" and "why_default" not in e


async def test_a_non_string_why_is_still_refused(tools, fake_game):
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": 5})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert fake_game.acts == []


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("x", ["abc", "5,0", True, None, [1], {"v": 1}])
async def test_string_coordinates_rejected(tools, fake_game, run, x, mode):
    received = len(fake_game.received)
    result = await tools.raw("walk_to", {"x": x, "y": 0, "why": "w"}, mode=mode)
    r = json.loads(result.content[0].text)
    assert r["status"] == "error" and r["reason"] == "bad_args" and "x" in r["detail"]
    assert result.is_error is True
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["args"]["x"] == x  # the raw value is what's recorded


async def test_non_finite_coordinates_rejected(game, run, settings, live_run, fake_game):
    # JSON has no NaN/inf, so check the dispatcher directly (Python callers can send them).
    server = build_server(game, run, settings)
    for bad in (math.nan, math.inf, -math.inf):
        r = await server.dispatch("walk_to", {"x": bad, "y": 0, "why": "w"})
        assert r["reason"] == "bad_args"
    assert fake_game.acts == []


async def test_unknown_arguments_rejected(tools, fake_game, run):
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "w", "speed": 9})
    assert r["status"] == "error" and r["reason"] == "bad_args" and "speed" in r["detail"]
    assert fake_game.acts == []
    r = await tools.call("observe_self", {"verbose": True})
    assert r["reason"] == "bad_args" and "verbose" in r["detail"]
    assert [e["tool"] for e in _tool_calls(run)] == ["walk_to", "observe_self"]


@pytest.mark.parametrize("args", [
    {"why": "w"},                                             # nothing to mine
    {"why": "w", "x": 1, "y": 2},                             # name missing
      # both forms
    
    {"why": "w", "unit_number": 0},
    {"why": "w", "unit_number": 1.5},
    {"why": "w", "unit_number": True},
    {"why": "w", "unit_number": 101, "count": 0},
    {"why": "w", "unit_number": 101, "count": -1},
    
    
    {"why": "w", "x": 1, "y": 2, "name": "  "},
])
async def test_mine_bad_args(tools, fake_game, args):
    r = await tools.call("mine", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


@pytest.mark.parametrize("radius", [0, 65, "x32", 64.6, True, -1])
async def test_scan_bad_radius(tools, fake_game, radius):
    received = len(fake_game.received)
    r = await tools.call("scan", {"radius": radius})
    assert r["reason"] == "bad_args"
    assert len(fake_game.received) == received


@pytest.mark.parametrize("types", [[], "furnace", [1], ["Furnace"], [""], ["a b"],
                                   ["furnace"] * 33, {"t": "furnace"}])
async def test_scan_bad_types(tools, fake_game, types):
    received = len(fake_game.received)
    r = await tools.call("scan", {"radius": 5, "types": types})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert len(fake_game.received) == received  # rejected before any RCON


async def test_scan_types_reach_the_game(tools, fake_game):
    r = await tools.call("scan", {"radius": 20, "types": ["container", "tree"]})
    assert r["status"] == "ok" and r["types"] == ["container", "tree"]
    assert list(r["entities"]) == ["wooden-chest"]  # grouped by name (a list with detail)
    assert r["entities"]["wooden-chest"]["count"] == 1
    assert len(r["entities"]["wooden-chest"]["at"][0]) == 3  # [unit_number, x, y]
    assert r["trees"]["count"] == 1 and "rocks" not in r and "resources" not in r
    assert '"types": ["container", "tree"]' in fake_game.received[-1] or \
        '"types":["container","tree"]' in fake_game.received[-1]
    d = await tools.call("scan", {"radius": 20, "types": ["container"], "detail": True})
    assert [e["name"] for e in d["entities"]] == ["wooden-chest"]


async def test_scan_patches_trees_and_counts(tools, fake_game):
    fake_game.entities += [
        {"name": "iron-ore", "type": "resource", "position": {"x": 1.5, "y": 1.5}, "amount": 300},
        {"name": "iron-ore", "type": "resource", "position": {"x": 2.5, "y": 1.5}, "amount": 200},
        {"name": "tree-07-stump", "type": "corpse", "position": {"x": 1, "y": 0}},
    ]
    r = await tools.call("scan", {"radius": 20})
    assert [(p["name"], p["tiles"], p["amount"]) for p in r["resources"]] == [
        ("iron-ore", 2, 500)]
    assert "tree-07-stump" not in r["entities"]
    assert r["entity_counts"] == {"container": 1}


async def test_empty_lists_from_the_game_become_lists(game, fake_game):
    # The real mod's helpers.table_to_json writes an empty Lua table as {}.
    fake_game.raw_reply_override = ('{"ok":true,"entities":{},"entity_counts":{},"resources":{},'
                                    '"trees":{"count":0,"nearest":{}},'
                                    '"rocks":{"count":0,"nearest":{}},"radius":5,"tick":7}')
    r = await game.scan(5)  # the client's reply; the tool result then drops the empty values
    assert r["entities"] == [] and r["resources"] == []
    assert r["trees"]["nearest"] == [] and r["rocks"]["nearest"] == []
    assert r["entity_counts"] == {}


async def test_mine_entity_that_no_longer_exists(tools, fake_game, run):
    fake_game.raw_reply_override = (
        '{"ok":false,"error":"bad_args","detail":"no entity with unit_number 999"}')
    r = await tools.call("mine", {"unit_number": 999, "why": "wood"})
    assert r == {"status": "error", "reason": "bad_args",
                 "detail": "no entity with unit_number 999"}
    assert fake_game.acts == []
    assert _tool_calls(run)[-1]["result"]["reason"] == "bad_args"


# ------------------------------------------------------------------ actions

async def test_walk_to_records_timeline(tools, fake_game, run):
    fake_game.set_walk_outcome("finished", None, ticks=90)
    tick0 = fake_game.tick
    await tools.call("observe_self")  # learn the tick
    r = await tools.call("walk_to", {"x": 5, "y": 0, "why": "reach the tree"})
    assert r["status"] == "finished" and r["tick"] == tick0 + 90
    assert set(r) >= {"status", "report", "tick"} and "events" not in r
    assert fake_game.acts == [("walk_to", {"x": 5, "y": 0})]
    e = _tool_calls(run)[-1]
    assert e["tool"] == "walk_to" and e["why"] == "reach the tree"
    assert e["result"]["status"] == "finished"
    assert e["args"] == {"x": 5, "y": 0, "why": "reach the tree"}
    assert e["tick_before"] == tick0 and e["tick_after"] == tick0 + 90
    assert e["duration_s"] >= 0


async def test_mine_by_unit_number_and_by_position(tools, fake_game):
    r = await tools.call("mine", {"unit_number": 101, "why": "wood"})
    assert r["status"] == "finished"
    r = await tools.call("mine", {"x": 3, "y": 4.5, "name": "iron-ore", "count": 5,
                                  "why": "plates"})
    assert r["status"] == "finished"
    assert fake_game.acts == [("mine", {"unit_number": 101}),
                              ("mine", {"x": 3, "y": 4.5, "name": "iron-ore", "count": 5})]


async def test_blocked_is_reported(tools, fake_game):
    fake_game.set_walk_outcome("blocked", "no_path", ticks=1)
    r = await tools.call("walk_to", {"x": 5, "y": 0, "why": "into the lake"})
    assert (r["status"], r["reason"]) == ("blocked", "no_path")


async def test_cap_yields(tools, fake_game, settings):
    settings.action_cap_s = 0.3
    fake_game.set_walk_outcome("running", None, ticks=None)
    t0 = time.monotonic()
    r = await tools.call("walk_to", {"x": 500, "y": 0, "why": "far"})
    assert r["status"] == "yielded" and fake_game.paused
    assert time.monotonic() - t0 < 2


async def test_continue_command_resumes_after_cap(tools, fake_game, settings, run):
    settings.action_cap_s = 0.2
    fake_game.set_walk_outcome("running", None, ticks=None)
    assert (await tools.call("walk_to", {"x": 500, "y": 0, "why": "far"}))["status"] == "yielded"
    task = asyncio.create_task(tools.call("continue_command", {"why": "keep going"}))
    await asyncio.sleep(0.1)
    assert not fake_game.paused
    r = await task
    assert r["status"] == "yielded"
    assert any(e["event"] == "continued" for e in r["events"])
    e = _tool_calls(run)[-1]
    assert e["tool"] == "continue_command" and e["why"] == "keep going"


async def test_continue_without_command(tools):
    r = await tools.call("continue_command", {"why": "x"})
    assert r["status"] == "ok" and r["running"] is False and "nothing is running" in r["detail"]


async def test_cancel_yielded_command(tools, fake_game, settings):
    settings.action_cap_s = 0.1
    fake_game.set_walk_outcome("running", None, ticks=None)
    await tools.call("walk_to", {"x": 500, "y": 0, "why": "far"})
    r = await tools.call("cancel", {"why": "changed my mind"})
    assert (r["status"], r["reason"]) == ("interrupted", "cancelled") and fake_game.paused


async def test_take_back_during_call_returns_interrupted(tools, fake_game):
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(tools.call("walk_to", {"x": 500, "y": 0, "why": "far"}))
    await asyncio.sleep(0.2)
    fake_game.press_take_back()
    t0 = time.monotonic()
    r = await asyncio.wait_for(task, 2)
    assert (r["status"], r["reason"]) == ("interrupted", "take_back")
    assert time.monotonic() - t0 < 0.5


async def test_game_error_reply_is_reported(tools, fake_game):
    fake_game.state = "idle"
    r = await tools.call("walk_to", {"x": 1, "y": 0, "why": "w"})
    assert r["status"] == "error" and r["reason"] == "no_run" and r["detail"]


# ------------------------------------------------------------------ craft

async def test_craft_schema(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    schema = listed["craft"].input_schema
    assert set(schema["required"]) == {"recipe", "count", "why"}
    assert schema["properties"]["count"]["type"] == "integer"


@pytest.mark.parametrize("args", [
    {"count": 5, "why": "w"},
    {"recipe": "iron-gear-wheel", "why": "w"},
    {"recipe": "", "count": 1, "why": "w"},
    {"recipe": "Iron Gear", "count": 1, "why": "w"},
    {"recipe": 5, "count": 1, "why": "w"},
    {"recipe": "iron-gear-wheel", "count": 0, "why": "w"},
    {"recipe": "iron-gear-wheel", "count": -3, "why": "w"},
    {"recipe": "iron-gear-wheel", "count": 2.5, "why": "w"},
    
    {"recipe": "iron-gear-wheel", "count": True, "why": "w"},
    {"recipe": "iron-gear-wheel", "count": 10001, "why": "w"},
    {"recipe": "iron-gear-wheel", "count": 1, "why": "w", "fast": True},
    {"recipe": "iron-gear-wheel", "count": 1, "why": "w", "wait": "yes"},
    {"recipe": "iron-gear-wheel", "count": 1, "why": "w", "wait": 1},
])
async def test_craft_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("craft", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "craft"


async def test_craft_finishes_and_is_recorded(tools, fake_game, run):
    fake_game.set_craft_outcome("finished", None, ticks=150)
    r = await tools.call("craft", {"recipe": "iron-gear-wheel", "count": 5,
                                   "why": "gears for a drill"})
    assert r["status"] == "finished" and r["report"]["crafted"] == 5
    assert "queued" not in r["report"] and "recipe" not in r["report"]  # the request, not echoed
    assert fake_game.acts == [("craft", {"recipe": "iron-gear-wheel", "count": 5})]
    assert fake_game.inventory["iron-gear-wheel"] == 5 and fake_game.paused
    e = _tool_calls(run)[-1]
    assert e["tool"] == "craft" and e["why"] == "gears for a drill"
    assert e["result"]["status"] == "finished"


async def test_craft_blocked_reports_missing(tools, fake_game):
    report = {"recipe": "burner-mining-drill", "count": 1, "crafted": 0, "craftable": 0,
              "missing": [{"name": "stone", "count": 5}], "queued": [], "ticks": 0}
    fake_game.set_craft_outcome("blocked", "missing_ingredients", ticks=0, report=report)
    r = await tools.call("craft", {"recipe": "burner-mining-drill", "count": 1, "why": "drill"})
    assert (r["status"], r["reason"]) == ("blocked", "missing_ingredients")
    assert r["report"]["missing"] == [{"name": "stone", "count": 5}]


async def test_craft_empty_lists_from_the_game_become_lists(tools, fake_game):
    # helpers.table_to_json writes the mod's empty `queued` as {}
    fake_game.set_craft_outcome("blocked", "recipe_unavailable", ticks=0, report={
        "recipe": "assembling-machine-2", "count": 1, "queued": {}, "crafted": 0, "ticks": 0})
    r = await tools.call("craft", {"recipe": "assembling-machine-2", "count": 1, "why": "x"})
    assert r["report"]["queued"] == [] and r["reason"] == "recipe_unavailable"


async def test_craft_take_back_mid_craft(tools, fake_game):
    fake_game.set_craft_outcome("running", None, ticks=None)
    task = asyncio.create_task(tools.call("craft", {"recipe": "iron-gear-wheel", "count": 50,
                                                    "why": "many gears"}))
    await asyncio.sleep(0.2)
    fake_game.press_take_back()
    r = await asyncio.wait_for(task, 2)
    assert (r["status"], r["reason"]) == ("interrupted", "take_back")


async def test_craft_yields_at_the_cap_and_continues(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_craft_outcome("running", None, ticks=None)
    r = await tools.call("craft", {"recipe": "iron-gear-wheel", "count": 50, "why": "gears"})
    assert r["status"] == "yielded" and fake_game.paused
    r = await tools.call("continue_command", {"why": "keep crafting"})
    assert r["status"] == "yielded"


async def test_craft_wait_is_passed_only_when_true(tools, fake_game):
    listed = {t.name: t for t in await tools.list_tools()}
    assert listed["craft"].input_schema["properties"]["wait"]
    await tools.call("craft", {"recipe": "iron-gear-wheel", "count": 2, "why": "w",
                               "wait": False})
    await tools.call("craft", {"recipe": "iron-gear-wheel", "count": 2, "why": "w",
                               "wait": True})
    assert fake_game.acts == [("craft", {"recipe": "iron-gear-wheel", "count": 2}),
                              ("craft", {"recipe": "iron-gear-wheel", "count": 2,
                                         "wait": True})]


async def test_craft_background_report_passes_through(tools, fake_game):
    report = {"recipe": "iron-gear-wheel", "count": 10, "wait": False, "queue_position": 1,
              "queued_before": 0, "eta_ticks": 310, "ticks": 0,
              "queued": [{"recipe": "iron-gear-wheel", "count": 10, "prerequisite": False}]}
    fake_game.set_craft_outcome("finished", None, ticks=0, report=report)
    r = await tools.call("craft", {"recipe": "iron-gear-wheel", "count": 10, "why": "gears"})
    assert r["status"] == "finished" and r["report"]["eta_ticks"] == 310


@pytest.mark.parametrize("args", [
    {"why": "w", "recipe": ""}, {"why": "w", "recipe": "Iron Gear"}, {"why": "w", "recipe": 3},
    {"why": "w", "count": 0}, {"why": "w", "count": 1.5}, 
    {"why": "w", "count": 10001}, {"why": "w", "all": True},
])
async def test_craft_cancel_bad_args_never_reach_the_game(tools, fake_game, args):
    r = await tools.call("craft_cancel", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == []


async def test_craft_cancel_passes_only_what_is_given(tools, fake_game):
    fake_game.set_outcome("craft_cancel", "finished", None, 0, {
        "cancelled": {"iron-gear-wheel": 3}, "returned": {"iron-plate": 6}, "queue": {},
        "ticks": 0})
    r = await tools.call("craft_cancel", {"why": "need the plates"})
    assert r["status"] == "finished" and r["report"]["queue"] == []
    assert r["report"]["cancelled"] == {"iron-gear-wheel": 3}
    await tools.call("craft_cancel", {"why": "w", "recipe": "pipe", "count": 2})
    assert fake_game.acts == [("craft_cancel", {}),
                              ("craft_cancel", {"recipe": "pipe", "count": 2})]


@pytest.mark.parametrize("until,sent", [
    ({"queue_empty": True}, {"queue_empty": True}),
    ({"crafted": {"recipe": "iron-gear-wheel"}}, {"crafted": {"recipe": "iron-gear-wheel"}}),
    ({"crafted": {"item": "copper-cable", "count": 6}},
     {"crafted": {"item": "copper-cable", "count": 6}}),
])
async def test_wait_crafting_conditions(tools, fake_game, until, sent):
    r = await tools.call("wait", {"why": "gears", "until": until})
    assert r["status"] == "finished"
    assert fake_game.acts == [("wait", {"until": sent})]


@pytest.mark.parametrize("until", [
    {"queue_empty": False}, {"crafted": {}}, {"crafted": {"recipe": "a", "item": "b"}},
    {"crafted": {"recipe": "iron-gear-wheel", "count": 0}},
    {"crafted": {"recipe": "iron-gear-wheel", "x": 1}}, {"crafted": "iron-gear-wheel"},
    {"crafted": {"item": "Gear"}},
])
async def test_wait_crafting_conditions_bad_args(tools, fake_game, until):
    r = await tools.call("wait", {"why": "gears", "until": until})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


# ------------------------------------------------------------------ place

async def test_place_schema(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    schema = listed["place"].input_schema
    assert set(schema["required"]) == {"item", "x", "y", "why"}
    assert set(schema["properties"]) == {"item", "x", "y", "why", "direction", "entity", "type",
                                         "through_enemies"}
    assert "reach" in listed["place"].description and "in_worm_range" in \
        listed["place"].description
    pickup = listed["pickup"].input_schema
    assert pickup["required"] == ["why"]
    assert set(pickup["properties"]) == {"why", "unit_number", "x", "y", "name"}


@pytest.mark.parametrize("args", [
    {"x": 3, "y": 0, "why": "w"},
    {"item": "Stone Furnace", "x": 3, "y": 0, "why": "w"},
    {"item": 7, "x": 3, "y": 0, "why": "w"},
    {"item": "stone-furnace", "y": 0, "why": "w"},
    
    {"item": "stone-furnace", "x": float("nan"), "y": 0, "why": "w"},
    {"item": "stone-furnace", "x": 3, "y": 0, "direction": "up", "why": "w"},
    {"item": "stone-furnace", "x": 3, "y": 0, "direction": 2, "why": "w"},
    {"item": "stone-furnace", "x": 3, "y": 0, "direction": "North", "why": "w"},
    {"item": "stone-furnace", "x": 3, "y": 0, "entity": "", "why": "w"},
    {"item": "stone-furnace", "x": 3, "y": 0, "why": "w", "force": True},
])
async def test_place_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("place", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "place"


async def test_place_finishes_and_is_recorded(tools, fake_game, run):
    fake_game.inventory["stone-furnace"] = 2
    fake_game.set_outcome("place", "finished", None, ticks=0)
    r = await tools.call("place", {"item": "stone-furnace", "x": 3, "y": 0, "direction": "east",
                                   "why": "a furnace next to the ore"})
    assert r["status"] == "finished" and r["report"]["entity"]["name"] == "stone-furnace"
    assert r["report"]["entity"]["direction"] == "east" and r["report"]["path"] == "fallback"
    assert fake_game.acts == [("place", {"item": "stone-furnace", "x": 3, "y": 0,
                                         "direction": "east"})]
    assert fake_game.inventory["stone-furnace"] == 1 and fake_game.paused
    e = _tool_calls(run)[-1]
    assert e["tool"] == "place" and e["why"] == "a furnace next to the ore"
    assert e["result"]["status"] == "finished"


@pytest.mark.parametrize("reason", ["no_item", "out_of_reach", "cannot_place"])
async def test_place_blocked_reasons_pass_through(tools, fake_game, reason):
    fake_game.set_outcome("place", "blocked", reason, ticks=0,
                          report={"detail": "why", "position": {"x": 3, "y": 0}, "ticks": 0})
    r = await tools.call("place", {"item": "stone-furnace", "x": 3, "y": 0, "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", reason)
    assert r["report"]["detail"] == "why"


# ------------------------------------------------------------------ place_line

async def test_place_line_schema(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    schema = listed["place_line"].input_schema
    assert set(schema["required"]) == {"item", "why"}
    assert set(schema["properties"]) == {"item", "from", "to", "points", "why", "direction",
                                         "end_direction", "underground"}
    d = listed["place_line"].description
    assert "WALKS" in d and "spacing" in d and "remaining" in d and "UNDERGROUND" in d


LINE = {"item": "transport-belt", "from": {"x": 1, "y": 2}, "to": {"x": 5, "y": 2}}


@pytest.mark.parametrize("args", [
    {**LINE, "item": "Transport Belt", "why": "w"},
    {**LINE, "from": None, "why": "w"},
    {**LINE, "from": [1, 2], "why": "w"},
    {**LINE, "from": {"x": 1}, "why": "w"},
    {**LINE, "from": {"x": 1, "y": 2, "z": 0}, "why": "w"},
    {**LINE, "to": {"x": "5", "y": 2}, "why": "w"},
    {**LINE, "to": {"x": True, "y": 2}, "why": "w"},
    {**LINE, "to": {"x": 5, "y": 7}, "why": "w"},                     # diagonal
    {**LINE, "direction": "up", "why": "w"},
    {**LINE, "why": "w", "count": 3},
    {**LINE, "why": "w", "underground": "yes"},
    {**LINE, "why": "w", "underground": 1},
    {"item": "transport-belt", "points": [{"x": 0, "y": 0}], "why": "w"},
    {"item": "transport-belt", "points": [{"x": 0, "y": 0}, {"x": 2, "y": 2}], "why": "w"},
    {"item": "transport-belt", **LINE, "points": [{"x": 0, "y": 0}, {"x": 2, "y": 0}], "why": "w"},
    {"item": "transport-belt",
     "points": [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 2, "y": 2}],
     "direction": "east", "why": "w"},
    {**LINE, "end_direction": "up", "why": "w"},
])
async def test_place_line_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("place_line", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "place_line"


async def test_place_line_finishes_lists_normalised_and_recorded(tools, fake_game, run):
    fake_game.inventory["transport-belt"] = 10
    fake_game.set_outcome("place_line", "finished", None, ticks=5)
    r = await tools.call("place_line", {**LINE, "why": "belt from the drills to the furnaces"})
    assert r["status"] == "finished", r
    rep = r["report"]
    assert [p["position"]["x"] for p in rep["placed"]] == [1, 2, 3, 4, 5]
    assert all(p["direction"] == "east" for p in rep["placed"])
    assert rep["remaining"] == [] and rep["walks"] == []        # {} from the game -> []
    assert fake_game.acts == [("place_line", {"item": "transport-belt", "from": {"x": 1, "y": 2},
                                              "to": {"x": 5, "y": 2}})]
    assert fake_game.inventory["transport-belt"] == 5
    e = _tool_calls(run)[-1]
    assert e["tool"] == "place_line" and e["why"] == "belt from the drills to the furnaces"
    assert e["tick_after"] is not None


async def test_place_line_pipe_segments_and_underground_flag(tools, fake_game):
    fake_game.set_outcome("place_line", "finished", None, ticks=3, report={
        "placed": [], "remaining": {}, "walks": {}, "segments": {}, "ticks": 3})
    pipe = {"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 12, "y": 0}, "why": "water"}
    r = await tools.call("place_line", {**pipe, "underground": False})
    assert r["status"] == "finished" and r["report"]["segments"] == []
    assert fake_game.acts[-1][1]["underground"] is False
    await tools.call("place_line", pipe)
    assert "underground" not in fake_game.acts[-1][1]


async def test_place_line_direction_passes(tools, fake_game):
    fake_game.set_outcome("place_line", "finished", None, ticks=3)
    r = await tools.call("place_line", {**LINE, "direction": "north", "why": "w"})
    assert r["status"] == "finished"
    assert fake_game.acts[-1][1]["direction"] == "north"


async def test_place_line_points_and_end_direction_pass(tools, fake_game):
    fake_game.set_outcome("place_line", "finished", None, ticks=5, report={
        "placed": [], "remaining": {}, "walks": {}, "ticks": 5})
    pts = [{"x": 0, "y": 0}, {"x": 3, "y": 0}, {"x": 3, "y": 3}]
    r = await tools.call("place_line", {"item": "transport-belt", "points": pts,
                                        "end_direction": "east", "why": "L corner"})
    assert r["status"] == "finished"
    assert fake_game.acts[-1] == ("place_line", {
        "item": "transport-belt", "points": pts, "end_direction": "east",
    })


@pytest.mark.parametrize("reason", ["no_item", "out_of_reach", "cannot_place"])
async def test_place_line_blocked_reports_placed_and_remaining(tools, fake_game, reason):
    fake_game.set_outcome("place_line", "blocked", reason, ticks=4, report={
        "placed": [{"name": "transport-belt", "position": {"x": 1.5, "y": 2.5},
                    "direction": "east", "unit_number": 7}],
        "remaining": [{"x": 2.5, "y": 2.5}], "walks": {}, "walked": 0,
        "failed": {"position": {"x": 2.5, "y": 2.5}, "reason": reason, "detail": "water"},
        "detail": "water", "ticks": 4})
    r = await tools.call("place_line", {**LINE, "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", reason)
    rep = r["report"]
    assert len(rep["placed"]) == 1 and rep["remaining"] == [{"x": 2.5, "y": 2.5}]
    assert rep["walks"] == [] and rep["failed"]["detail"] == "water"


async def test_place_line_yields_at_the_cap_and_continues(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("place_line", "running", None, ticks=None)
    r = await tools.call("place_line", {**LINE, "why": "a long belt"})
    assert r["status"] == "yielded" and fake_game.paused
    r = await tools.call("continue_command", {"why": "keep laying the belt"})
    assert r["status"] == "yielded"
    assert any(e["event"] == "continued" for e in r["events"])


# ------------------------------------------------------------------ build_plan

BLOCK = [{"name": "burner-mining-drill", "x": 20, "y": 20, "direction": "north"},
         {"name": "stone-furnace", "x": 20, "y": 18}]


async def test_build_plan_schema(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    schema = listed["build_plan"].input_schema
    assert set(schema["required"]) == {"why"}
    assert set(schema["properties"]) == {"why", "entities", "lines", "partial", "skip_built",
                                         "plan_name", "as_ghosts", "surface", "detail"}
    d = listed["build_plan"].description
    assert "WALKS" in d and "missing_items" in d and "remaining" in d and "overlap" in d
    assert "partial" in d and "your own design" in d  # no example layout (no templates)


@pytest.mark.parametrize("args, says", [
    ({"why": "w"}, "entities"),
    ({"why": "w", "entities": []}, "entities"),
    ({"why": "w", "entities": "drill"}, "entities"),
    ({"why": "w", "entities": [BLOCK[0], "furnace"]}, "entities[2]"),
    ({"why": "w", "entities": [{"name": "stone-furnace", "x": 1}]}, "entities[1]: y"),
    ({"why": "w", "entities": [{"name": "stone-furnace", "x": "1", "y": 2}]}, "entities[1]: x"),
    ({"why": "w", "entities": [{"name": "Stone Furnace", "x": 1, "y": 2}]}, "entities[1]: name"),
    ({"why": "w", "entities": [{**BLOCK[0], "direction": "up"}]}, "direction"),
    ({"why": "w", "entities": [{**BLOCK[1], "count": 2}]}, "unknown key"),
    ({"why": "w", "entities": [{**BLOCK[1], "item": 5}]}, "item"),
    ({"why": "w", "entities": [BLOCK[1]] * 301}, "300"),
    ({"why": "w", "entities": BLOCK, "partial": "yes"}, "partial"),
    ({"why": "w", "lines": [{"item": "pipe", "from": {"x": 0, "y": 0},
                             "to": {"x": 4, "y": 4}}]}, "lines[1]: the line must be straight"),
    ({"why": "w", "lines": [{"item": "pipe", "from": {"x": 0, "y": 0}}]}, "lines[1]: to"),
    ({"why": "w", "lines": [{"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 4, "y": 0},
                             "speed": 2}]}, "lines[1]: unknown key"),
    ({"why": "w", "lines": "pipe"}, "lines"),
    ({"why": "w", "entities": BLOCK, "radius": 3}, "unknown argument"),
])
async def test_build_plan_bad_args_never_reach_the_game(tools, fake_game, run, args, says):
    received = len(fake_game.received)
    r = await tools.call("build_plan", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert says in r["detail"], r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "build_plan"


async def test_build_plan_finishes_lists_normalised_and_recorded(tools, fake_game, run):
    fake_game.inventory.update({"burner-mining-drill": 1, "stone-furnace": 1})
    fake_game.set_outcome("build_plan", "finished", None, ticks=2)
    r = await tools.call("build_plan", {"entities": BLOCK, "why": "iron smelting block"})
    assert r["status"] == "finished", r
    rep = r["report"]
    assert [(b["index"], b["name"]) for b in rep["built"]] == [(1, "burner-mining-drill"),
                                                                (2, "stone-furnace")]
    assert rep["built_count"] == 2 and rep["remaining_count"] == 0
    assert not {"remaining", "walks", "lines", "order", "path", "have"} & set(rep)
    assert not any(e.get("event") in ("started", "finished") for e in r.get("events") or [])
    assert fake_game.acts == [("build_plan", {"entities": BLOCK})]
    assert fake_game.inventory["burner-mining-drill"] == fake_game.inventory["stone-furnace"] == 0
    e = _tool_calls(run)[-1]
    assert e["tool"] == "build_plan" and e["why"] == "iron smelting block"
    assert e["tick_after"] is not None


async def test_build_plan_lines_and_partial_pass_through(tools, fake_game):
    fake_game.set_outcome("build_plan", "finished", None, ticks=3, report={
        "built": {}, "remaining": {}, "order": {}, "walks": {},
        "lines": [{"item": "pipe", "total": 2, "segments": {}}], "ticks": 3})
    line = {"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 9, "y": 0}}
    r = await tools.call("build_plan", {"lines": [line], "partial": True, "why": "water"})
    assert r["status"] == "finished", r
    assert r["report"]["built_count"] == 0 and "lines" not in r["report"]
    assert fake_game.acts[-1] == ("build_plan", {"lines": [line], "partial": True})


async def test_build_plan_blocked_reports_built_remaining_failed(tools, fake_game):
    fake_game.set_outcome("build_plan", "blocked", "cannot_place", ticks=4, report={
        "built": [{"index": 2, "name": "stone-furnace", "position": {"x": 20, "y": 18},
                   "direction": "north", "unit_number": 7}],
        "remaining": [{"index": 1, "name": "burner-mining-drill", "x": 20, "y": 20}],
        "order": [{"index": 2}, {"index": 1}], "walks": {}, "walked": 0,
        "failed": {"index": 1, "name": "burner-mining-drill", "reason": "cannot_place",
                   "detail": "water"}, "detail": "water", "ticks": 4})
    r = await tools.call("build_plan", {"entities": BLOCK, "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", "cannot_place")
    rep = r["report"]
    assert rep["remaining_count"] == 1 and rep["remaining_by_name"] == {"burner-mining-drill": 1}
    assert rep["failed"]["index"] == 1 and rep["built"][0]["unit_number"] == 7
    assert "walks" not in rep


async def test_build_plan_no_item_reports_missing_items(tools, fake_game):
    fake_game.set_outcome("build_plan", "blocked", "no_item", ticks=0, report={
        "built": {}, "remaining": [{"index": 1}, {"index": 2}], "order": [], "walks": {},
        "missing_items": {"burner-mining-drill": 1}, "ticks": 0})
    r = await tools.call("build_plan", {"entities": BLOCK, "why": "w"})
    assert r["reason"] == "no_item" and r["report"]["missing_items"] == {"burner-mining-drill": 1}
    assert r["report"].get("built", []) == []


async def test_build_plan_yields_at_the_cap_and_continues(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("build_plan", "running", None, ticks=None)
    r = await tools.call("build_plan", {"entities": BLOCK, "why": "a big block"})
    assert r["status"] == "yielded" and fake_game.paused
    r = await tools.call("continue_command", {"why": "keep building"})
    assert r["status"] == "yielded"


# ------------------------------------------------------------------ pickup

@pytest.mark.parametrize("args", [
    {"why": "w"},
    {"unit_number": 0, "why": "w"},
    
    {"unit_number": 5.5, "why": "w"},
    {"x": 1, "y": 2, "why": "w"},
    {"x": 1, "y": 2, "name": "", "why": "w"},
    
    {"unit_number": 5, "count": 1, "why": "w"},
])
async def test_pickup_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("pickup", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "pickup"


async def test_pickup_finishes_and_is_recorded(tools, fake_game, run):
    fake_game.set_outcome("pickup", "finished", None, ticks=25)
    r = await tools.call("pickup", {"unit_number": 103, "why": "take the chest back"})
    assert r["status"] == "finished" and r["report"]["gained"] == {"wooden-chest": 1}
    assert fake_game.acts == [("pickup", {"unit_number": 103})]
    assert all(e.get("unit_number") != 103 for e in fake_game.entities)
    e = _tool_calls(run)[-1]
    assert e["tool"] == "pickup" and e["why"] == "take the chest back"
    assert r["report"]["ticks"] == 25


async def test_pickup_by_position(tools, fake_game):
    fake_game.set_outcome("pickup", "blocked", "out_of_reach", ticks=0)
    r = await tools.call("pickup", {"x": 3, "y": -4, "name": "wooden-chest", "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", "out_of_reach")  # still, after the walk
    assert fake_game.acts == [("pickup", {"x": 3, "y": -4, "name": "wooden-chest"}),
                              ("walk_to", {"x": 3, "y": -4, "tolerance": 3}),
                              ("pickup", {"x": 3, "y": -4, "name": "wooden-chest"})]


async def test_pickup_yields_at_the_cap_and_take_back(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("pickup", "running", None, ticks=None)
    r = await tools.call("pickup", {"unit_number": 103, "why": "w"})
    assert r["status"] == "yielded" and fake_game.paused
    task = asyncio.create_task(tools.call("continue_command", {"why": "keep going"}))
    await asyncio.sleep(0.05)
    fake_game.press_take_back()
    r = await asyncio.wait_for(task, 2)
    assert (r["status"], r["reason"]) == ("interrupted", "take_back")


# ------------------------------------------------------------------ insert / take

async def test_insert_and_take_schemas(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    ins = listed["insert"].input_schema
    assert set(ins["required"]) == {"unit_number", "item", "count", "why"}
    assert set(ins["properties"]) == {"unit_number", "item", "count", "why"}
    assert "fuel slot" in listed["insert"].description
    tk = listed["take"].input_schema
    assert set(tk["required"]) == {"unit_number", "why"}
    assert set(tk["properties"]) == {"unit_number", "why", "item", "count", "inventory"}
    assert "output" in listed["take"].description


@pytest.mark.parametrize("args", [
    {"item": "coal", "count": 5, "why": "w"},
    
    {"unit_number": 0, "item": "coal", "count": 5, "why": "w"},
    {"unit_number": 103, "count": 5, "why": "w"},
    {"unit_number": 103, "item": "Coal", "count": 5, "why": "w"},
    {"unit_number": 103, "item": "coal", "why": "w"},
    {"unit_number": 103, "item": "coal", "count": 0, "why": "w"},
    {"unit_number": 103, "item": "coal", "count": -1, "why": "w"},
    {"unit_number": 103, "item": "coal", "count": 2.5, "why": "w"},
    {"unit_number": 103, "item": "coal", "count": True, "why": "w"},
    {"unit_number": 103, "item": "coal", "count": 5, "why": "w", "inventory": "output"},
    {"x": 3, "y": -4, "name": "wooden-chest", "item": "coal", "count": 5, "why": "w"},
])
async def test_insert_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("insert", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "insert"


@pytest.mark.parametrize("args", [
    {"why": "w"},
    {"unit_number": 103.0, "why": "w"},
    {"unit_number": 103, "count": 5, "why": "w"},                      # count without item
    {"unit_number": 103, "item": "coal", "count": 0, "why": "w"},
    {"unit_number": 103, "item": "", "why": "w"},
    {"unit_number": 103, "inventory": "modules", "why": "w"},
    {"unit_number": 103, "inventory": "Output", "why": "w"},
    {"unit_number": 103, "why": "w", "all": True},
])
async def test_take_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("take", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "take"


async def test_insert_then_take_round_trip_is_recorded(tools, fake_game, run):
    fake_game.inventory["coal"] = 10
    fake_game.set_outcome("insert", "finished", None, ticks=0)
    fake_game.set_outcome("take", "finished", None, ticks=0)
    r = await tools.call("insert", {"unit_number": 103, "item": "coal", "count": 4,
                                    "why": "store coal in the chest"})
    assert r["status"] == "finished" and r["report"]["moved"] == {"coal": 4}
    assert r["report"]["ticks"] == 0 and fake_game.inventory["coal"] == 6
    r = await tools.call("take", {"unit_number": 103, "item": "coal", "count": 3,
                                  "inventory": "chest", "why": "need coal for the furnace"})
    assert r["status"] == "finished" and r["report"]["moved"] == {"coal": 3}
    assert fake_game.inventory["coal"] == 9
    assert fake_game.acts == [
        ("insert", {"unit_number": 103, "item": "coal", "count": 4}),
        ("take", {"unit_number": 103, "item": "coal", "count": 3, "inventory": "chest"})]
    calls = _tool_calls(run)[-2:]
    assert [c["tool"] for c in calls] == ["insert", "take"]
    assert calls[1]["why"] == "need coal for the furnace"


async def test_take_and_service_pass_the_ammo_inventory(tools, fake_game):
    """A turret's (or vehicle's) ammo slots are an inventory take and service name: ammo."""
    fake_game.set_outcome("take", "finished", None, ticks=0,
                          report={"moved": {"firearm-magazine": 5}, "inventory": "ammo",
                                  "ticks": 0})
    r = await tools.call("take", {"unit_number": 103, "item": "firearm-magazine", "count": 5,
                                  "inventory": "ammo", "why": "move magazines to the new turret"})
    assert r["status"] == "finished", r
    r = await tools.call("service", {"targets": [103], "take": {"items": "all",
                                                                "inventory": "ammo"},
                                     "why": "empty the old turrets"})
    assert r["status"] != "error", r
    assert fake_game.acts[0] == ("take", {"unit_number": 103, "item": "firearm-magazine",
                                          "count": 5, "inventory": "ammo"})
    assert fake_game.acts[1] == ("service", {"targets": [103],
                                             "take": {"items": "all", "inventory": "ammo"}})


@pytest.mark.parametrize("kind,reason", [("insert", "out_of_reach"), ("insert", "no_item"),
                                         ("insert", "not_accepted"), ("take", "full"),
                                         ("take", "no_item"), ("take", "out_of_reach")])
async def test_transfer_blocked_reasons_pass_through(tools, fake_game, kind, reason):
    fake_game.set_outcome(kind, "blocked", reason, ticks=0,
                          report={"moved": {}, "detail": "why", "ticks": 0})
    args = {"unit_number": 103, "why": "w"}
    if kind == "insert":
        args.update(item="coal", count=1)
    r = await tools.call(kind, args)
    assert (r["status"], r["reason"]) == ("blocked", reason)
    assert r["report"]["detail"] == "why" and r["report"]["moved"] == {}


async def test_take_partial_short_passes_through(tools, fake_game):
    fake_game.set_outcome("take", "finished", None, ticks=0,
                          report={"moved": {"iron-plate": 40}, "short": 10,
                                  "short_reason": "full", "stayed": {"iron-plate": 10},
                                  "ticks": 0})
    r = await tools.call("take", {"unit_number": 103, "why": "plates"})
    assert r["status"] == "finished" and r["report"]["short_reason"] == "full"
    assert r["report"]["stayed"] == {"iron-plate": 10}
    assert fake_game.acts == [("take", {"unit_number": 103})]


# ------------------------------------------------------------------ configure / research

async def test_configure_set_research_research_schemas(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    cf = listed["configure"].input_schema
    assert set(cf["required"]) == {"unit_number", "why"}
    assert set(cf["properties"]) == {"unit_number", "why", "recipe", "rotate", "direction"}
    assert "Furnaces" in listed["configure"].description
    sr = listed["set_research"].input_schema
    assert set(sr["required"]) == {"why"}
    assert set(sr["properties"]) == {"why", "technology", "queue"}
    rs = listed["research"].input_schema
    assert rs.get("required", []) == [] and set(rs["properties"]) == {"technology", "detail"}


@pytest.mark.parametrize("args", [
    {"unit_number": 103, "why": "w"},                                    # nothing to do
    {"recipe": "iron-gear-wheel", "why": "w"},
    
    {"unit_number": 103, "recipe": "Iron Gear", "why": "w"},
    {"unit_number": 103, "recipe": 5, "why": "w"},
    {"unit_number": 103, "rotate": "left", "why": "w"},
    {"unit_number": 103, "rotate": "CW", "why": "w"},
    {"unit_number": 103, "rotate": "cw", "why": "w", "direction": "north"},
])
async def test_configure_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("configure", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received


async def test_configure_recipe_and_rotate_round_trip(tools, fake_game, run):
    fake_game.set_outcome("configure", "finished", None, ticks=0)
    fake_game.entities.append({"unit_number": 120, "name": "assembling-machine-1",
                               "type": "assembling-machine", "position": {"x": 2, "y": 2},
                               "recipe": "iron-gear-wheel",
                               "contents": {"input": {"iron-plate": 6}}})
    r = await tools.call("configure", {"unit_number": 120, "recipe": "copper-cable",
                                       "rotate": "cw", "why": "make cables for circuits"})
    assert r["status"] == "finished", r
    assert r["report"]["returned"] == {"iron-plate": 6}
    assert r["report"]["entity"]["recipe"] == "copper-cable"
    assert r["report"]["entity"]["direction"] == "east"
    assert fake_game.acts == [("configure", {"unit_number": 120, "recipe": "copper-cable",
                                             "rotate": "cw"})]
    assert _tool_calls(run)[-1]["why"] == "make cables for circuits"


async def test_configure_direction_round_trip(tools, fake_game):
    fake_game.set_outcome("configure", "finished", None, ticks=0)
    r = await tools.call("configure", {"unit_number": 103, "direction": "west", "why": "face belt"})
    assert r["status"] == "finished"
    assert fake_game.acts[-1] == ("configure", {"unit_number": 103, "direction": "west"})


@pytest.mark.parametrize("reason", ["out_of_reach", "recipe_unavailable", "inventory_full",
                                    "cannot_rotate"])
async def test_configure_blocked_reasons_pass_through(tools, fake_game, reason):
    fake_game.set_outcome("configure", "blocked", reason, ticks=0,
                          report={"detail": "why", "ticks": 0})
    r = await tools.call("configure", {"unit_number": 103, "rotate": "ccw", "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", reason) and r["report"]["detail"] == "why"


@pytest.mark.parametrize("args", [
    {"why": "w"},
    {"technology": "automation", "queue": ["automation"], "why": "w"},
    {"technology": "Automation", "why": "w"},
    {"technology": 3, "why": "w"},
    {"queue": "automation", "why": "w"},
    {"queue": ["automation", "automation"], "why": "w"},
    {"queue": ["a", "b", "c", "d", "e", "f", "g", "h"], "why": "w"},
    {"queue": ["automation", 7], "why": "w"},
])
async def test_set_research_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("set_research", args)
    assert r["status"] == "error" and r["reason"] in ("bad_args", "why_required"), r
    assert fake_game.acts == [] and len(fake_game.received) == received


async def test_set_research_technology_and_queue(tools, fake_game, run):
    fake_game.set_outcome("set_research", "finished", None, ticks=0)
    r = await tools.call("set_research", {"technology": "automation", "why": "assemblers"})
    assert r["status"] == "finished" and r["report"]["current"] == "automation"
    assert r["report"]["queue"] == ["automation"]
    r = await tools.call("set_research", {"queue": [], "why": "stop research"})
    assert r["status"] == "finished" and r["report"]["queue"] == []  # {} from the game -> []
    assert fake_game.acts == [("set_research", {"technology": "automation"}),
                              ("set_research", {"queue": []})]


async def test_set_research_prerequisites_missing_passes_through(tools, fake_game):
    fake_game.set_outcome("set_research", "blocked", "prerequisites_missing", ticks=0,
                          report={"missing": ["automation-science-pack"], "queue": {},
                                  "detail": "needs", "ticks": 0})
    r = await tools.call("set_research", {"technology": "automation", "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", "prerequisites_missing")
    assert r["report"]["missing"] == ["automation-science-pack"] and r["report"]["queue"] == []


async def test_research_observation(tools, fake_game, run):
    r = await tools.call("research")
    assert r["status"] == "ok" and "queue" not in r and "current" not in r  # empty: dropped
    assert r["available"] == ["electronics", "steam-power"]  # names only by default
    r = await tools.call("research", {"detail": True})
    assert [t["name"] for t in r["available"]] == ["electronics", "steam-power"]
    fake_game.research_queue = ["automation"]
    r = await tools.call("research", {"technology": "automation"})
    assert r["current"] == "automation" and "prerequisites" not in r["technology"]
    r = await tools.call("research", {"technology": "Bad Name"})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert [c["tool"] for c in _tool_calls(run)][-3:] == ["research"] * 3
    assert _tool_calls(run)[-1]["why"] is None


async def test_game_events_are_attached_to_the_next_result_once(tools, fake_game):
    fake_game.set_outcome("insert", "finished", None, ticks=0)
    fake_game.game_events = [{"event": "research_finished", "technology": "automation",
                              "tick": 1000}]
    fake_game.game_events_dropped = 2
    r = await tools.call("insert", {"unit_number": 103, "item": "wood", "count": 1, "why": "w"})
    assert r["game_events"] == {"events": [{"event": "research_finished",
                                            "technology": "automation", "tick": 1000}],
                                "dropped": 2}
    r = await tools.call("observe_self")
    assert "game_events" not in r
    r = await tools.call("insert", {"unit_number": 103, "item": "wood", "count": 1, "why": "w"})
    assert "game_events" not in r


async def test_game_events_reach_observations_after_an_action(tools, fake_game):
    """Events arriving with an action's last status are attached to that action's result; a
    poll by the daemon (no game_events flag) never takes them."""
    fake_game.game_events = [{"event": "destroyed", "name": "stone-furnace", "tick": 5}]
    assert "game_events" not in fake_game._cmd_poll({})
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert r["game_events"]["events"][0]["event"] == "destroyed"
    assert any('"game_events":true' in line for line in fake_game.received)


# ------------------------------------------------------------------ wait

async def test_wait_schema(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    w = listed["wait"].input_schema
    assert set(w["required"]) == {"why"}
    assert set(w["properties"]) == {"why", "ticks", "until", "max_ticks", "detail"}
    assert "continue_command" in listed["wait"].description


@pytest.mark.parametrize("args", [
    {},
    {"ticks": 0}, {"ticks": 36001}, {"ticks": 1.5},  {"ticks": True},
    {"ticks": 60, "until": {"research_done": True}},
    {"ticks": 60, "max_ticks": 100},
    {"until": {}}, {"until": "soon"}, {"until": {"sunrise": True}},
    {"until": {"research_done": True, "item_count": {"name": "wood", "count": 1}}},
    {"until": {"research_done": False}}, {"until": {"research_done": "Bad Name"}},
    {"until": {"item_count": {"name": "wood"}}},
    {"until": {"item_count": {"name": "wood", "count": 0}}},
    {"until": {"item_count": {"name": "wood", "count": 1, "extra": 1}}},
    {"until": {"item_count": {"name": "Wood", "count": 1}}},
    {"until": {"entity_output": {"unit_number": -1, "item": "iron-plate", "count": 3}}},
    {"until": {"entity_output": {"unit_number": 5, "item": "iron-plate"}}},
    {"until": {"entity_status": {"unit_number": 5, "status": "Working!"}}},
    {"until": {"item_count": {"name": "wood", "count": 1}}, "max_ticks": 0},
    {"until": {"item_count": {"name": "wood", "count": 1}}, "max_ticks": 36001},
])
async def test_wait_bad_args_never_reach_the_game(tools, fake_game, run, args):
    received = len(fake_game.received)
    r = await tools.call("wait", {**args, "why": "let it smelt"})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == [] and len(fake_game.received) == received
    assert _tool_calls(run)[-1]["tool"] == "wait"


async def test_wait_without_why_takes_a_default(tools, fake_game, run):
    r = await tools.call("wait", {"ticks": 60})
    assert r["status"] == "finished" and _tool_calls(run)[-1]["why_default"] is True


async def test_wait_ticks_and_until_round_trip_is_recorded(tools, fake_game, run):
    fake_game.set_outcome("wait", "finished", None, ticks=120)
    tick = fake_game.tick
    r = await tools.call("wait", {"ticks": 120, "why": "let the furnace work"})
    assert r["status"] == "finished" and r["report"]["waited"] == 120
    assert fake_game.tick == tick + 120
    until = {"entity_output": {"unit_number": 103, "item": "iron-plate", "count": 10}}
    r = await tools.call("wait", {"until": until, "max_ticks": 3000, "why": "plates"})
    assert r["status"] == "finished" and r["report"]["condition_met"] is True
    assert fake_game.acts == [("wait", {"ticks": 120}),
                              ("wait", {"until": until, "max_ticks": 3000})]
    for cond in ({"research_done": True}, {"research_done": "automation"},
                 {"item_count": {"name": "iron-plate", "count": 5}},
                 {"entity_status": {"unit_number": 103, "status": "no_fuel"}}):
        r = await tools.call("wait", {"until": cond, "why": "w"})
        assert r["status"] == "finished" and fake_game.acts[-1] == ("wait", {"until": cond})
    e = [c for c in _tool_calls(run) if c["tool"] == "wait"][0]
    assert e["why"] == "let the furnace work" and e["tick_after"] == tick + 120


async def test_wait_max_ticks_reason_passes_through(tools, fake_game):
    fake_game.set_outcome("wait", "finished", "max_ticks", ticks=600,
                          report={"waited": 600, "condition_met": False, "value": 2, "ticks": 600})
    r = await tools.call("wait", {"until": {"item_count": {"name": "wood", "count": 5}},
                                  "max_ticks": 600, "why": "w"})
    assert (r["status"], r["reason"]) == ("finished", "max_ticks")
    assert r["report"]["condition_met"] is False and r["report"]["value"] == 2


async def test_wait_yields_at_the_cap_continues_and_take_back(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("wait", "running", None, ticks=None)
    r = await tools.call("wait", {"until": {"research_done": True}, "max_ticks": 36000,
                                  "why": "a long wait"})
    assert r["status"] == "yielded" and fake_game.paused
    task = asyncio.create_task(tools.call("continue_command", {"why": "keep waiting"}))
    await asyncio.sleep(0.1)
    fake_game.press_take_back()
    r = await asyncio.wait_for(task, 2)
    assert (r["status"], r["reason"]) == ("interrupted", "take_back")


# ------------------------------------------------------------------ entity / data / production

async def test_entity_data_production_schemas(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed["entity"].input_schema["properties"]) == {"unit_number", "x", "y", "name",
                                                                            "since", "surface"}
    assert set(listed["data"].input_schema["properties"]) == {"recipe", "item", "entity",
                                                              "technology", "facts"}
    assert set(listed["production"].input_schema["properties"]) == {"items", "fluids",
                                                                    "seconds", "since", "surface"}
    for name in ("entity", "data", "production"):
        assert listed[name].input_schema.get("required", []) == []
        assert "why" not in listed[name].input_schema["properties"]


async def test_entity_by_unit_number_and_position(tools, fake_game, run):
    fake_game.entities[2].update(entity_status="working", contents={"chest": {"wood": 3}})
    r = await tools.call("entity", {"unit_number": 103})
    assert r["status"] == "ok" and r["name"] == "wooden-chest"
    assert r["inventories"] == {"chest": {"wood": 3}} and r["entity_status"] == "working"
    r = await tools.call("entity", {"x": 3, "y": -4, "name": "wooden-chest"})
    assert r["unit_number"] == 103
    r = await tools.call("entity", {"unit_number": 999})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    calls = _tool_calls(run)
    assert [c["tool"] for c in calls] == ["entity"] * 3 and calls[0]["why"] is None


@pytest.mark.parametrize("args", [{}, {"unit_number": 0}, 
                                  
                                  {"x": 1, "y": 2}, ])
async def test_entity_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("entity", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert len(fake_game.received) == received


async def test_data_recipe_and_entity_lists_normalised(tools, fake_game):
    r = await tools.call("data", {"recipe": "iron-gear-wheel"})
    assert r["status"] == "ok" and r["seconds"] == 0.5 and r["made_in"] == []
    assert r["ingredients"] == [{"type": "item", "name": "iron-plate", "amount": 2}]
    r = await tools.call("data", {"entity": "pipe-to-ground"})
    assert r["max_underground_distance"] == 10 and r["placed_by"] == []
    r = await tools.call("data", {"item": "unobtainium"})
    assert r["status"] == "error" and r["reason"] == "bad_args"


@pytest.mark.parametrize("args", [{}, {"recipe": "a", "item": "b"}, {"recipe": ""},
                                  {"recipe": 5}, {"technology": "Bad Name"}])
async def test_data_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("data", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert len(fake_game.received) == received


async def test_production(tools, fake_game, run):
    fake_game.production["iron-plate"] = (10, 4)
    r = await tools.call("production", {"items": ["iron-plate"]})
    assert r["status"] == "ok" and r["seconds"] == 60
    assert r["items"]["iron-plate"]["produced_per_min"] == 10
    r = await tools.call("production", {"items": ["iron-plate"], "fluids": ["water"],
                                        "seconds": 600})
    assert r["items"]["iron-plate"]["produced_per_min"] == 1 and "water" in r["fluids"]
    assert any('"seconds":600' in line for line in fake_game.received)
    assert _tool_calls(run)[-1]["why"] is None


@pytest.mark.parametrize("args", [{}, {"items": []}, {"items": "iron-plate"},
                                  {"items": ["Iron Plate"]}, {"items": ["coal"] * 21},
                                  {"items": ["coal"], "seconds": 5},
                                  {"items": ["coal"], "seconds": 60.0},
                                  {"fluids": [3]}])
async def test_production_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("production", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert len(fake_game.received) == received


# ------------------------------------------------------------------ RCON trouble

async def test_game_unreachable_mid_call(tools, fake_game, run):
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(tools.call("walk_to", {"x": 500, "y": 0, "why": "far"}))
    await asyncio.sleep(0.2)
    await fake_game.stop()
    t0 = time.monotonic()
    r = await asyncio.wait_for(task, 5)
    assert r["status"] == "error" and r["reason"] == "game_unreachable" and r["detail"]
    assert time.monotonic() - t0 < 3  # gave up after ~unreachable_give_up_s, not the cap
    assert _tool_calls(run)[-1]["result"]["reason"] == "game_unreachable"


async def test_game_unreachable_before_call(tools, fake_game, run):
    await fake_game.stop()
    r = await asyncio.wait_for(tools.call("observe_self"), 5)
    assert r["status"] == "error" and r["reason"] == "game_unreachable"
    e = _tool_calls(run)[-1]
    assert e["why"] is None and e["tick_after"] is None


async def test_connection_drop_mid_call_recovers(tools, fake_game):
    """A dropped connection (save reloaded) while the game keeps listening: the client
    reconnects after its backoff and the call carries on."""
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(tools.call("walk_to", {"x": 500, "y": 0, "why": "far"}))
    await asyncio.sleep(0.1)
    await fake_game.kill_connections()
    await asyncio.sleep(0.4)  # within the give-up window
    assert not task.done()
    await asyncio.sleep(0.5)  # past the 0.5 s backoff: reconnected and polling again
    fake_game.press_take_back()
    r = await asyncio.wait_for(task, 3)
    assert r["reason"] == "take_back"


class CountingClient:
    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    async def command(self, cmd):
        self.calls += 1
        return await self.inner.command(cmd)


async def test_unreachable_does_not_spin(client, fake_game, live_run):
    counting = CountingClient(client)
    game = GameClient(counting)
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(game.run_command("walk_to", {"x": 1, "y": 0}, cap_s=60,
                                                poll_interval_s=0.05, give_up_s=1.0))
    await asyncio.sleep(0.2)
    await fake_game.stop()
    before = counting.calls
    r = await asyncio.wait_for(task, 5)
    assert r["reason"] == "game_unreachable"
    assert counting.calls - before <= 1.0 / 0.05 + 3


async def test_rcon_timeout_mid_call(fake_game, live_run):
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, timeout_s=0.2)
    await c.connect()
    try:
        game = GameClient(c)
        fake_game.set_walk_outcome("running", None, ticks=None)
        task = asyncio.create_task(game.run_command("walk_to", {"x": 1, "y": 0}, cap_s=60,
                                                    poll_interval_s=0.05, give_up_s=0.5))
        await asyncio.sleep(0.1)
        fake_game.reply_delay_s = 2
        r = await asyncio.wait_for(task, 5)
        assert r["reason"] == "game_unreachable" and "timed out" in r["detail"]
    finally:
        await c.close()


async def test_cancelled_call_yields_the_command(game, fake_game, live_run):
    """If the tool call itself is cancelled (Claude Code gave up, the daemon is stopping), the
    command is yielded so the game pauses instead of running unattended."""
    fake_game.set_walk_outcome("running", None, ticks=None)
    task = asyncio.create_task(game.run_command("walk_to", {"x": 1, "y": 0}, cap_s=60,
                                                poll_interval_s=0.02))
    async def until(cond, timeout_s=20.0):  # waits on state, not a fixed sleep (flaky under load)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while not cond():
            assert loop.time() < deadline, "condition not reached"
            await asyncio.sleep(0.01)

    await until(lambda: len(fake_game.commands) == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (cmd,) = fake_game.commands.values()
    await until(lambda: cmd["status"] == "yielded" and fake_game.paused)


# ------------------------------------------------------------------ observations and notes

async def test_observations_are_recorded_with_null_why(tools, fake_game, run):
    me = await tools.call("observe_self")
    assert me["status"] == "ok" and me["position"] == {"x": 0.0, "y": 0.0}
    found = await tools.call("scan", {"radius": 8})
    assert [e[0] for g in found["entities"].values() for e in g["at"]] == [103]
    assert found["trees"] == {"count": 1, "nearest": [
        {"name": "tree-01", "position": {"x": 6, "y": 2}, "distance": 6.3}]}
    assert found["rocks"]["count"] == 0
    found = await tools.call("scan")
    assert found["rocks"]["count"] == 1
    calls = _tool_calls(run)
    assert [e["tool"] for e in calls] == ["observe_self", "scan", "scan"]
    assert all(e["why"] is None for e in calls)
    assert calls[0]["tick_before"] is None and calls[0]["tick_after"] == fake_game.tick
    assert calls[1]["tick_before"] == fake_game.tick


async def test_notes_round_trip(tools, run):
    assert (await tools.call("notes_read"))["notes"] == ""
    r = await tools.call("notes_write", {"text": "trees to the east"})
    assert r["status"] == "ok"
    assert (await tools.call("notes_read"))["notes"] == "unchanged since you last saw it"
    assert run.notes_read() == "trees to the east"
    assert [e["tool"] for e in _tool_calls(run)] == ["notes_read", "notes_write", "notes_read"]
    r = await tools.call("notes_write", {"text": 5})
    assert r["reason"] == "bad_args" and run.notes_read() == "trees to the east"


# ------------------------------------------------------------------ every tool: happy and blocked

VALID = {
    "observe_self": {}, "scan": {"radius": 10}, "research": {},
    "entity": {"unit_number": 103}, "data": {"recipe": "iron-gear-wheel"},
    "production": {"items": ["iron-plate"]}, "spm": {}, "stock": {"items": ["stone"]},
    "trace": {"item": "iron-gear-wheel"},
    "area_status": {"x1": 0, "y1": 0, "x2": 32, "y2": 32}, "power": {}, "pollution": {},
    "trains": {}, "enemies": {"radius": 40}, "rocket_silos": {}, "platforms": {}, "landing_pad": {}, "surfaces": {}, "supply": {}, "bottlenecks": {"x1": 0, "y1": 0, "x2": 32, "y2": 32},
    "efficiency": {"x1": 0, "y1": 0, "x2": 32, "y2": 32},
    "finished": {"recipe": "iron-gear-wheel"}, "map": {},
    "can_place": {"name": "wooden-chest", "positions": [[1, 2]]},
    "walk_to": {"x": 1, "y": 1}, "mine": {"x": 6, "y": 2, "name": "tree-01"},
    "craft": {"recipe": "iron-gear-wheel", "count": 1},
    "craft_cancel": {"recipe": "iron-gear-wheel", "count": 1},
    "place": {"item": "stone-furnace", "x": 3, "y": 0},
    "place_line": {"item": "transport-belt", "from": {"x": 1, "y": 2}, "to": {"x": 3, "y": 2}},
    "build_plan": {"entities": [{"name": "stone-furnace", "x": 0, "y": 6}]},
    "pickup": {"unit_number": 103}, "insert": {"unit_number": 103, "item": "iron-plate",
                                               "count": 1},
    "take": {"unit_number": 103}, "configure": {"unit_number": 103, "rotate": "cw"},
    "set_research": {"technology": "automation"}, "wait": {"ticks": 60},
    "mine_area": {"x1": 0, "y1": 0, "x2": 10, "y2": 10}, "pickup_many": {"unit_numbers": [103]},
    "ride": {"station": "Iron"},
    "pave": {"item": "stone-brick", "x1": 0, "y1": 0, "x2": 10, "y2": 0}, "belt_clear": {"unit_number": 103},
    "upgrade": {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "from": "inserter",
                "to": "fast-inserter"},
    "service": {"targets": [103], "insert": {"iron-plate": 2}},
    "equip": {"item": "heavy-armor"}, "unequip": {"slot": "armor"},
    "set_filters": {"unit_number": 103, "items": ["coal"]},
    "set_splitter": {"unit_number": 103, "filter": "coal"},
    "set_requests": {"unit_number": 103, "requests": [{"item": "coal", "count": 5}]},
    "insert_modules": {"unit_number": 103, "module": "speed-module"},
    "remove_modules": {"unit_number": 103},
    "circuit": {"unit_number": 103}, "belt_line": {"unit_number": 103},
    "wire": {"from": 103, "to": 104, "color": "red"},
    "set_circuit": {"unit_number": 103, "enable_condition": {
        "signal": "iron-plate", "comparator": "<", "constant": 50}},
    "set_combinator": {"unit_number": 103, "signals": [{"signal": "signal-A", "count": 5}]},
    "network": {}, "place_ghost": {"name": "assembling-machine-2", "x": 3, "y": 4},
    "deconstruct_mark": {"x1": 0, "y1": 0, "x2": 5, "y2": 5},
    "cancel_mark": {"x1": 0, "y1": 0, "x2": 5, "y2": 5},
    "cancel_ghosts": {"x1": 0, "y1": 0, "x2": 5, "y2": 5},
    "shoot": {"unit_number": 103, "duration_s": 5},
    "attack_base": {"x": 50, "y": 10, "retreat_health": 0.5},
    "repair": {"x": 5, "y": 5, "radius": 10},
    "use_item": {"item": "raw-fish"},
    "grid_insert": {"equipment": "solar-panel-equipment", "x": 0, "y": 1},
    "grid_remove": {"equipment": "solar-panel-equipment"},
    "set_train_stop": {"unit_number": 103, "name": "Iron", "limit": 2},
    "set_schedule": {"unit_number": 103, "records": [{"station": "Iron", "wait": [
        {"type": "full"}]}]},
    "rocket_silo": {"unit_number": 103, "launch": True},
    "platform_create": {"planet": "nauvis"},
    "platform_schedule": {"platform": "Alpha", "records": [{"station": "vulcanus", "wait": [
        {"type": "time", "seconds": 5}]}]},
    "platform_requests": {"platform": 1, "requests": [{"item": "iron-plate", "count": 50}]},
    "landing_pad_requests": {"unit_number": 103, "requests": [{"item": "coal", "count": 5}]},
    "platform_build": {"platform": "Alpha", "tiles": [{"x1": 5, "y1": 0, "x2": 7, "y2": 2}],
                       "entities": [{"name": "steel-chest", "x": 1, "y": 1}]},
    "space_travel": {"silo": 103},
}
KIND_OF = {"space_travel": "ride_rocket"}  # a tool whose game kind has another name
KIND_TOOLS = [t for t in ACTION_TOOLS if t not in ("continue_command", "cancel", "do")]


def test_every_tool_is_in_the_matrix():
    assert set(VALID) == set(KIND_TOOLS) | set(OBSERVATION_TOOLS)


@pytest.mark.parametrize("name", KIND_TOOLS)
async def test_every_action_happy_and_blocked(tools, fake_game, run, name):
    r = await tools.call(name, {**VALID[name], "why": f"happy {name}"})
    assert r["status"] == "finished", r
    assert set(r) >= {"status", "report", "tick"}
    kind = KIND_OF.get(name, name)
    fake_game.set_outcome(kind, "blocked", "no_item", 0, {"detail": "none held"})
    r = await tools.call(name, {**VALID[name], "why": f"blocked {name}"})
    assert r["status"] == "blocked" and r["reason"] == "no_item"
    assert r["report"] == {"detail": "none held"}
    calls = _tool_calls(run)
    assert [(c["tool"], c["why"]) for c in calls] == [(name, f"happy {name}"),
                                                      (name, f"blocked {name}")]
    assert [k for k, _ in fake_game.acts] == [kind, kind]


@pytest.mark.parametrize("name", OBSERVATION_TOOLS)
async def test_every_observation_happy_and_game_error(tools, fake_game, run, name):
    r = await tools.call(name, VALID[name])
    assert r["status"] == "ok" and "tick" in r, r
    fake_game.fail_next[name] = ("bad_args", f"refused {name}")
    r = await tools.call(name, VALID[name])
    assert r == {"status": "error", "reason": "bad_args", "detail": f"refused {name}"}
    assert [(c["tool"], c["why"]) for c in _tool_calls(run)] == [(name, None), (name, None)]
    assert fake_game.acts == []


@pytest.mark.parametrize("name", OBSERVATION_TOOLS + ("notes_read", "notes_write"))
async def test_why_given_to_an_observation_is_dropped(tools, fake_game, name):
    args = {**VALID.get(name, {}), "why": "looking"}
    if name == "notes_write":
        args["text"] = "x"
    r = await tools.call(name, args)  # forgiven: dropped (_lenient)
    assert not (r.get("reason") == "bad_args" and "why" in str(r.get("detail")))


async def test_notes_write_too_long_is_refused(tools, run):
    r = await tools.call("notes_write", {"text": "x" * 16385})
    assert r["reason"] == "notes_too_long" and "Condense" in r["detail"]
    assert run.notes_read() == ""
    r = await tools.call("notes_write", {"text": "é" * 8193})  # 16386 bytes in UTF-8
    assert r["reason"] == "notes_too_long" and run.notes_read() == ""
    r = await tools.call("notes_write", {"text": "x" * 6001})
    assert r["reason"] == "notes_too_long" and "Summarise" in r["detail"]
    assert run.notes_read() == ""
    r = await tools.call("notes_write", {"text": "x" * 3000})
    assert {k: r[k] for k in ("status", "chars", "bytes")} == {"status": "ok", "chars": 3000,
                                                                "bytes": 3000}
    r = await tools.call("notes_write", {"text": "x" * 6000})
    assert r["status"] == "ok" and "summarise" in r["warning"]
    # a long notebook from before the cap may be condensed, not grown
    run.notes_write("y" * 10000)
    r = await tools.call("notes_write", {"text": "x" * 9000, "replace": True})
    assert r["status"] == "ok"
    r = await tools.call("notes_write", {"text": "x" * 9100, "replace": True})
    assert r["reason"] == "notes_too_long"


@pytest.mark.parametrize("args", [
    {"why": "w", "x": 1, "y": 2, "name": "Iron Ore"},
    {"why": "w", "x": 1, "y": 2, "name": 5},
    {"why": "w", "x": 1, "y": 2, "name": "iron-ore", "count": 10001},
])
async def test_mine_names_and_counts_checked_like_the_other_tools(tools, fake_game, args):
    r = await tools.call("mine", args)
    assert r["reason"] == "bad_args" and fake_game.acts == []


# ------------------------------------------------------------------ observation at scale

async def test_scale_observation_schemas(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    assert "required" not in listed["area_status"].input_schema  # none: the factory overview
    assert {"x1", "y1", "x2", "y2"} <= set(listed["area_status"].input_schema["properties"])
    assert set(listed["power"].input_schema["properties"]) == {"unit_number", "since", "surface"}
    assert set(listed["pollution"].input_schema["properties"]) == {"radius"}
    assert listed["finished"].input_schema["required"] == ["recipe"]
    assert "tiles" not in listed  # ap_tiles is the planning tools', not Claude's


async def test_area_status_lists_normalised_and_args_passed(tools, fake_game, run):
    r = await tools.call("area_status", {"x1": -10.5, "y1": 0, "x2": 20, "y2": 30})
    assert r["status"] == "ok" and "problems" not in r and "runs" not in r  # empty: dropped
    assert "machines" not in r and "inserters" not in r
    assert any('"x1":-10.5' in line for line in fake_game.received if "ap_area_status" in line)
    fake_game.area_status_reply = {
        "machines": {"assembling-machine-1": {"no_ingredients": 1}},
        "problems": [{"unit_number": 5, "name": "assembling-machine-1", "status": "no_ingredients",
                      "position": {"x": 1.5, "y": 1.5}, "recipe": "inserter",
                      "lacks": {"electronic-circuit": 2}}],
        "problems_total": 1, "inserters": {"waiting_for_source_items": 2},
        "belts": {"runs_total": 1, "backed_up": 1, "empty": 0, "moving": 0},
        "runs": [{"state": "backed_up", "belts": 3, "items": {"left": {"iron-plate": 12},
                                                             "right": {}}}]}
    r = await tools.call("area_status", {"x1": 0, "y1": 0, "x2": 8, "y2": 8})
    assert r["problems"][0]["lacks"] == {"electronic-circuit": 2}
    assert r["runs"][0]["items"] == {"left": {"iron-plate": 12}}
    assert _tool_calls(run)[-1]["why"] is None


@pytest.mark.parametrize("args", [{"x1": 0, "y1": 0, "x2": 5},
                                  {"x1": 5, "y1": 0, "x2": 5, "y2": 5},
                                  {"x1": 0, "y1": 9, "x2": 5, "y2": 5},
                                  {"x1": 0, "y1": 0, "x2": 257, "y2": 5},
                                  {"x1": 0, "y1": 0, "x2": 5, "y2": float("inf")}])
async def test_area_status_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("area_status", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert len(fake_game.received) == received


async def test_power_all_networks_or_one_pole(tools, fake_game):
    net = {"network": 3, "pole": {"unit_number": 40, "name": "small-electric-pole"},
           "satisfaction": 0.52, "demand_w": 1736000, "production_max_w": 900000,
           "minute": {"consumption_w": 0, "production_w": 0, "consumers": {}, "producers": {}}}
    fake_game.power_reply = {"networks": [net], "networks_total": 1}
    r = await tools.call("power", {})
    assert r["status"] == "ok" and r["networks"][0]["satisfaction"] == 0.52
    assert r["networks"][0]["minute"]["consumers"] == []
    r = await tools.call("power", {"unit_number": 40})
    assert r["networks_total"] == 1
    r = await tools.call("power", {"unit_number": 41})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    for bad in (0, -1, "abc", 1.5, True):
        received = len(fake_game.received)
        r = await tools.call("power", {"unit_number": bad})
        assert r["reason"] == "bad_args" and len(fake_game.received) == received, bad


async def test_pollution_radius(tools, fake_game):
    r = await tools.call("pollution", {})
    assert r["status"] == "ok" and r["radius"] == 512 and r["attacks"]["lost"] == 0
    r = await tools.call("pollution", {"radius": 1000})
    assert r["radius"] == 1000
    for bad in (0, 2049, "1e2", 10.5):
        received = len(fake_game.received)
        r = await tools.call("pollution", {"radius": bad})
        assert r["reason"] == "bad_args" and len(fake_game.received) == received, bad


async def test_finished_sums_machines(tools, fake_game):
    fake_game.entities += [
        {"unit_number": 201, "name": "assembling-machine-1", "type": "assembling-machine",
         "position": {"x": 0, "y": 9}, "recipe": "automation-science-pack",
         "products_finished": 40},
        {"unit_number": 202, "name": "assembling-machine-1", "type": "assembling-machine",
         "position": {"x": 4, "y": 9}, "recipe": "automation-science-pack",
         "products_finished": 2, "entity_status": "no_ingredients"}]
    r = await tools.call("finished", {"recipe": "automation-science-pack"})
    assert r["status"] == "ok" and r["sum"] == 42 and r["machines_total"] == 2
    assert r["machines"][1]["status"] == "no_ingredients"
    r = await tools.call("finished", {"recipe": "logistic-science-pack"})
    assert r["machines"] == [] and r["sum"] == 0
    for bad in ({}, {"recipe": ""}, {"recipe": "Bad"}, {"recipe": 3}):
        received = len(fake_game.received)
        r = await tools.call("finished", bad)
        assert r["reason"] == "bad_args" and len(fake_game.received) == received, bad


# ------------------------------------------------------------------ ap_tiles (planning tools)

async def test_tiles_asks_in_64_tile_blocks_and_merges(game, live_run, fake_game):
    asked = []

    def tiles(area):
        asked.append(area)
        x, y = area["x1"], area["y1"]
        return {"water": {"water": [[x, y, 1, 1]]}, "resources": {}, "obstacles": {},
                "cliffs": {}, "entities": [{"name": "stone-furnace", "type": "furnace",
                                            "x": 64, "y": 0}]}  # reaches into every block
    fake_game.tiles_fn = tiles
    r = await game.tiles(0, 0, 100, 70)
    assert asked == [{"x1": 0, "y1": 0, "x2": 64, "y2": 64}, {"x1": 64, "y1": 0, "x2": 100,
                                                             "y2": 64},
                     {"x1": 0, "y1": 64, "x2": 64, "y2": 70},
                     {"x1": 64, "y1": 64, "x2": 100, "y2": 70}]
    assert r["water"] == {"water": [[0, 0, 1, 1], [64, 0, 1, 1], [0, 64, 1, 1], [64, 64, 1, 1]]}
    assert r["entities"] == [{"name": "stone-furnace", "type": "furnace", "x": 64, "y": 0}]
    assert "truncated" not in r and r["area"] == {"x1": 0, "y1": 0, "x2": 100, "y2": 70}


async def test_tiles_merges_the_uncharted_chunks_of_every_block(game, live_run, fake_game):
    def tiles(area):
        # every block touches chunk (1, 1); each also has its own
        own = [area["x1"] // 32 + 2, area["y1"] // 32]
        return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {}, "entities": {},
                "uncharted": [[1, 1], own], "uncharted_chunks": 2}
    fake_game.tiles_fn = tiles
    r = await game.tiles(0, 0, 128, 64)
    assert r["uncharted"] == [[1, 1], [2, 0], [4, 0]] and r["uncharted_chunks"] == 3
    fake_game.tiles_fn = lambda area: {"water": {}, "resources": {}, "obstacles": {},
                                       "cliffs": {}, "entities": {}, "uncharted": {}}
    r = await game.tiles(0, 0, 10, 10)
    assert r["uncharted"] == [] and r["uncharted_chunks"] == 0


async def test_tiles_splits_a_cut_block_into_quarters(game, live_run, fake_game):
    asked = []

    def tiles(area):
        side = area["x2"] - area["x1"]
        asked.append(side)
        trees = [[area["x1"], area["y1"]], [0, 0]]  # (0, 0) is listed by every block
        return {"water": {}, "resources": {}, "obstacles": {"tree-01": trees}, "cliffs": {},
                "entities": {}, "truncated": side > 16}
    fake_game.tiles_fn = tiles
    r = await game.tiles(0, 0, 32, 32)
    assert asked == [32, 16, 16, 16, 16] and "truncated" not in r
    assert sorted(map(tuple, r["obstacles"]["tree-01"])) == [(0, 0), (0, 16), (16, 0), (16, 16)]
    asked.clear()
    r = await game.tiles(0, 0, 32, 32, min_side=32)
    assert asked == [32] and r["truncated"] is True


# ------------------------------------------------------------------ hand actions at scale

async def test_mine_area_clears_trees_and_rocks_in_the_area(tools, fake_game, run):
    r = await tools.call("mine_area", {"x1": -12, "y1": 0, "x2": 8, "y2": 6,
                                       "why": "clear the build site"})
    assert r["status"] == "finished", r
    rep = r["report"]
    assert rep["mined"] == {"trees": 1, "rocks": 1} and rep["gained"] == {"wood": 4, "stone": 4}
    assert rep["unreached"] == [] and rep["remaining"]["nearest"] == []
    assert fake_game.acts == [("mine_area", {"x1": -12, "y1": 0, "x2": 8, "y2": 6})]
    assert not any(e.get("event") in ("started", "path_found") for e in r.get("events") or [])
    assert _tool_calls(run)[-1]["why"] == "clear the build site"


async def test_mine_area_kinds_reach_the_game(tools, fake_game):
    r = await tools.call("mine_area", {"x1": -12, "y1": 0, "x2": 8, "y2": 6,
                                       "kinds": ["trees", "trees"], "why": "wood"})
    assert r["report"]["mined"] == {"trees": 1, "rocks": 0}
    assert fake_game.acts[-1][1]["kinds"] == ["trees"]


@pytest.mark.parametrize("args", [
    {"x1": 0, "y1": 0, "x2": 0, "y2": 5},
    {"x1": 0, "y1": 0, "x2": 129, "y2": 5},
    {"x1": 0, "y1": 0, "x2": 5},
    
    {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": ["ore"]},
    {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": []},
    {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": "trees"},
])
async def test_mine_area_bad_args(tools, fake_game, args):
    r = await tools.call("mine_area", {**args, "why": "w"})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_mine_area_without_why_takes_a_default(tools, fake_game, run):
    await tools.call("mine_area", {"x1": 0, "y1": 0, "x2": 5, "y2": 5})
    e = _tool_calls(run)[-1]
    assert e["why"] == "mine_area" and e["why_default"] is True


async def test_pickup_many_picks_the_listed_buildings(tools, fake_game):
    r = await tools.call("pickup_many", {"unit_numbers": [103], "why": "move the chest"})
    assert r["status"] == "finished", r
    assert [p["unit_number"] for p in r["report"]["picked"]] == [103]
    assert r["report"]["remaining"] == [] and fake_game.inventory["wooden-chest"] == 1
    assert fake_game.acts == [("pickup_many", {"unit_numbers": [103]})]


@pytest.mark.parametrize("units", [[], [0], [1.5], ["103"], [103, 103], list(range(1, 202)),
                                   103, None])
async def test_pickup_many_bad_args(tools, fake_game, units):
    args = {"why": "w"} if units is None else {"unit_numbers": units, "why": "w"}
    r = await tools.call("pickup_many", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_service_fills_and_empties_listed_buildings(tools, fake_game, run):
    r = await tools.call("service", {"targets": [103], "insert": {"iron-plate": {"upto": 5}},
                                     "keep": {"iron-plate": 1}, "on_short": "stop",
                                     "why": "stock the chest"})
    assert r["status"] == "finished", r
    rep = r["report"]
    assert rep["moved_in"] == {"iron-plate": 5} and rep["per_target"] == [
        [103, "wooden-chest", {"iron-plate": 5}]]
    assert rep["remaining"] == [] and fake_game.inventory["iron-plate"] == 3
    assert fake_game.acts == [("service", {"targets": [103],
                                           "insert": {"iron-plate": {"upto": 5}},
                                           "keep": {"iron-plate": 1}, "on_short": "stop"})]
    assert _tool_calls(run)[-1]["why"] == "stock the chest"
    r = await tools.call("service", {"targets": {"area": {"x1": 0, "y1": -5, "x2": 5, "y2": 0},
                                                 "names": ["wooden-chest"]},
                                     "take": {"items": "all"}, "order": "given", "why": "empty"})
    assert r["report"]["moved_out"] == {"iron-plate": 5}, r
    assert fake_game.acts[-1][1] == {
        "targets": {"area": {"x1": 0, "y1": -5, "x2": 5, "y2": 0}, "names": ["wooden-chest"]},
        "take": {"items": "all"}, "order": "given"}


async def test_service_lists_at_most_100_remaining(tools, fake_game):
    fake_game.set_outcome("service", "interrupted", "damaged", 10,
                          {"remaining": list(range(1, 401)), "remaining_total": 400})
    r = await tools.call("service", {"targets": [103], "take": {"items": ["coal"]}, "why": "w"})
    assert r["status"] == "interrupted" and len(r["report"]["remaining"]) == 100, r
    assert r["report"]["remaining_listed"] == 100 and r["report"]["remaining_total"] == 400


@pytest.mark.parametrize("args", [
    {"insert": {"coal": 1}},
    {"targets": [], "insert": {"coal": 1}},
    {"targets": [103, 103], "insert": {"coal": 1}},
    {"targets": [0], "insert": {"coal": 1}},
    {"targets": ["103"], "insert": {"coal": 1}},
    {"targets": list(range(1, 502)), "insert": {"coal": 1}},
    {"targets": 103, "insert": {"coal": 1}},
    {"targets": {"area": {"x1": 0, "y1": 0, "x2": 300, "y2": 5}}, "insert": {"coal": 1}},
    {"targets": {"area": {"x1": 5, "y1": 0, "x2": 0, "y2": 5}}, "insert": {"coal": 1}},
    {"targets": {"area": {"x1": 0, "y1": 0, "x2": 5}}, "insert": {"coal": 1}},
    {"targets": {"area": {"x1": 0, "y1": 0, "x2": 5, "y2": 5}, "names": "chest"},
     "insert": {"coal": 1}},
    {"targets": {"area": {"x1": 0, "y1": 0, "x2": 5, "y2": 5}, "radius": 3},
     "insert": {"coal": 1}},
    {"targets": [103]},
    {"targets": [103], "insert": {}},
    {"targets": [103], "insert": {"coal": 0}},
    {"targets": [103], "insert": {"coal": "lots"}},
    {"targets": [103], "insert": {"coal": {"upto": 0}}},
    {"targets": [103], "insert": {"coal": {"upto": 5, "more": 1}}},
    {"targets": [103], "insert": {"Coal!": 1}},
    {"targets": [103], "take": {"items": []}},
    {"targets": [103], "take": {"items": ["coal", "coal"]}},
    {"targets": [103], "take": {"inventory": "output"}},
    {"targets": [103], "take": {"items": "all", "inventory": "pocket"}},
    {"targets": [103], "insert": {"coal": 1}, "keep": {"coal": -1}},
    {"targets": [103], "insert": {"coal": 1}, "on_short": "panic"},
    {"targets": [103], "insert": {"coal": 1}, "order": "random"},
])
async def test_service_bad_args(tools, fake_game, args):
    r = await tools.call("service", {**args, "why": "w"})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_service_without_why_takes_a_default(tools, fake_game, run):
    await tools.call("service", {"targets": [103], "insert": {"coal": 1}})
    e = _tool_calls(run)[-1]
    assert e["why"] == "service" and e["why_default"] is True


async def test_save_through_the_game_client(game, fake_game):
    r = await game.save("autopilot-run-1")
    assert r["saved"] == "autopilot-run-1" and fake_game.saves == ["autopilot-run-1"]
    with pytest.raises(GameError) as e:
        await game.save("my-own-base")
    assert e.value.code == "bad_args" and fake_game.saves == ["autopilot-run-1"]
    fake_game.multiplayer = False
    with pytest.raises(GameError) as e:
        await game.save("autopilot-run-2")
    assert e.value.code == "not_multiplayer"


# ------------------------------------------------------------------ map

async def test_map_schema_and_args_passed(tools, fake_game):
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed["map"].input_schema["properties"]) == {
        "x1", "y1", "x2", "y2", "radius", "x", "y", "types", "page", "resource", "ore_tiles",
        "since", "surface"}
    assert listed["map"].input_schema.get("required", []) == []
    r = await tools.call("map", {})
    assert r["status"] == "ok" and r["resources"]["patches"][0]["name"] == "iron-ore"
    assert r["enemies"]["bases"] == []  # {} from the mod is a list again
    assert fake_game.map_calls[-1] == {}
    await tools.call("map", {"radius": 500, "x": 300, "y": -60, "types": ["resources"],
                             "page": 2, "resource": "iron-ore"})
    assert fake_game.map_calls[-1] == {"radius": 500, "x": 300, "y": -60,
                                       "types": ["resources"], "page": 2,
                                       "resource": "iron-ore"}
    r = await tools.call("map", {"x1": -10, "y1": -10, "x2": 100, "y2": 50,
                                 "types": ["enemies", "enemies"]})
    assert "resources" not in r and "enemies" in r
    assert fake_game.map_calls[-1] == {"x1": -10, "y1": -10, "x2": 100, "y2": 50,
                                       "types": ["enemies"]}


@pytest.mark.parametrize("args", [
    {"x1": 0, "y1": 0, "x2": 10},                       # a corner missing
    {"x1": 10, "y1": 0, "x2": 0, "y2": 10},             # x2 <= x1
    {"x1": 0, "y1": 0, "x2": 5000, "y2": 10},           # too wide
    {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "radius": 5},
    {"radius": 0}, {"radius": 3000}, 
    {"x": 1, "y": 2},                                   # a centre without a radius
    {"radius": 10, "x": 1},                             # x without y
    {"types": []}, {"types": ["ores"]}, {"types": "resources"},
    {"page": 0}, {"page": 1.5},
    {"resource": "Iron Ore"}, {"resource": 5},
])
async def test_map_bad_args_never_reach_the_game(tools, fake_game, args):
    r = await tools.call("map", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.map_calls == []


# ------------------------------------------------------------------ death

async def test_wait_until_respawned_is_passed_and_checked(tools, fake_game):
    r = await tools.call("wait", {"why": "respawn", "until": {"respawned": True}})
    assert r["status"] == "finished"
    assert fake_game.acts[-1] == ("wait", {"until": {"respawned": True}})
    for bad in (False, 1, "yes", {}):
        r = await tools.call("wait", {"why": "respawn", "until": {"respawned": bad}})
        assert r["reason"] == "bad_args", bad


async def test_an_action_that_ends_in_death_says_what_happened_and_what_to_do(tools, fake_game):
    fake_game.set_outcome("walk_to", "interrupted", "died", 30)
    fake_game.dead = {"ticks_to_respawn": 600, "respawn_position": {"x": 0, "y": 0},
                      "corpses": [{"name": "character-corpse", "position": {"x": 40, "y": 3},
                                   "items": {"iron-plate": 37}, "distance": 40.1}]}
    r = await tools.call("walk_to", {"x": 50, "y": 3, "why": "towards the trees"})
    assert (r["status"], r["reason"]) == ("interrupted", "died")
    assert r["dead"]["ticks_to_respawn"] == 600
    assert r["dead"]["corpses"][0]["items"] == {"iron-plate": 37}
    assert "respawn" in r["note"] and "wait" in r["note"] and "character-corpse" in r["note"]
    # other endings get no note
    fake_game.set_outcome("walk_to", "blocked", "no_path", 0)
    r = await tools.call("walk_to", {"x": 50, "y": 3, "why": "again"})
    assert "note" not in r and "dead" not in r


async def test_robots_note_once_when_researched_and_no_roboport_worn(tools, fake_game):
    from autopilot import tools as tools_mod
    fake_game.researched.update({"construction-robotics", "personal-roboport-equipment"})
    r = await tools.call("observe_self")
    assert "robots" not in r  # checked only after ROBOTS_CHECK_EVERY calls
    for _ in range(tools_mod.ROBOTS_CHECK_EVERY):
        await tools.call("goal", {"text": "x"})
    r = await tools.call("observe_self")
    assert r["robots"] == tools_mod.ROBOTS_NOTE_PERSONAL
    for _ in range(tools_mod.ROBOTS_CHECK_EVERY):
        await tools.call("goal", {"text": "x"})
    assert "robots" not in await tools.call("observe_self")  # once


async def test_robots_note_not_when_a_roboport_is_worn(tools, fake_game):
    from autopilot import tools as tools_mod
    fake_game.researched.add("construction-robotics")
    for _ in range(tools_mod.ROBOTS_CHECK_EVERY):
        await tools.call("goal", {"text": "x"})
    fake_game.personal_network = {"construction": {"total": 10}}
    assert "robots" not in await tools.call("observe_self")
    fake_game.personal_network = None
    fake_game.researched.add("x")
    assert "robots" not in await tools.call("observe_self")  # noted as worn: never again


async def test_observe_self_while_dead(tools, fake_game):
    fake_game.dead = {"ticks_to_respawn": 120, "respawn_position": {"x": 0, "y": 0},
                      "corpses": []}
    r = await tools.call("observe_self", {})
    assert r["status"] == "ok" and r["alive"] is False and r["dead"]["ticks_to_respawn"] == 120


async def test_supply_and_bottlenecks_pass_arguments_and_lists_stay_lists(tools, fake_game):
    fake_game.supply_reply = {"items": {}}      # Factorio writes an empty list as {}
    r = await tools.call("supply", {})
    assert r["status"] == "ok" and r["items"] == [] and fake_game.supply_calls[-1] == {}
    r = await tools.call("supply", {"items": ["iron-plate"], "x1": 0, "y1": 0, "x2": 40, "y2": 40})
    assert fake_game.supply_calls[-1] == {"items": ["iron-plate"], "x1": 0, "y1": 0, "x2": 40,
                                          "y2": 40}
    for bad in ({"items": []}, {"items": "iron-plate"}, {"items": [1]}, {"x1": 0},
                {"x1": 5, "y1": 0, "x2": 1, "y2": 9}, {"x1": 0, "y1": 0, "x2": 300, "y2": 9}):
        received = len(fake_game.received)
        r = await tools.call("supply", bad)
        assert r["reason"] == "bad_args" and len(fake_game.received) == received, bad
    fake_game.bottlenecks_reply = {"entries": {}}
    r = await tools.call("bottlenecks", {"x1": 0, "y1": 0, "x2": 32, "y2": 32})
    assert r["status"] == "ok" and r["entries"] == []
    r = await tools.call("bottlenecks", {"x1": 0, "y1": 0, "x2": 300, "y2": 32})
    assert r["reason"] == "bad_args"
    r = await tools.call("bottlenecks", {})
    assert r["reason"] == "bad_args"


# ------------------------------------------------------------------ equip / unequip

async def test_equip_and_unequip_schemas_and_groups(tools):
    from autopilot.tools import ACTION_TOOLS
    assert "equip" in ACTION_TOOLS and "unequip" in ACTION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    eq = listed["equip"].input_schema
    assert set(eq["required"]) == {"item", "why"}
    assert set(eq["properties"]) == {"item", "count", "why"}
    un = listed["unequip"].input_schema
    assert set(un["required"]) == {"slot", "why"}
    assert set(un["properties"]) == {"slot", "index", "why"}


@pytest.mark.parametrize("tool,args", [
    ("equip", {"why": "w"}),
    ("equip", {"item": "Heavy Armor", "why": "w"}),
    ("equip", {"item": "firearm-magazine", "count": 0, "why": "w"}),
    ("unequip", {"slot": "hat", "why": "w"}),
    ("unequip", {"why": "w"}),
    ("unequip", {"slot": "gun", "index": 4, "why": "w"}),
    ("unequip", {"slot": "gun", "index": True, "why": "w"}),
])
async def test_equip_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_equip_and_unequip_pass_their_args_to_the_game(tools, fake_game):
    fake_game.set_outcome("equip", "finished", None, ticks=0)
    fake_game.set_outcome("unequip", "finished", None, ticks=0)
    r = await tools.call("equip", {"item": "firearm-magazine", "count": 20, "why": "w"})
    assert r["status"] == "finished"
    await tools.call("equip", {"item": "heavy-armor", "why": "w"})
    await tools.call("unequip", {"slot": "gun", "index": 2, "why": "w"})
    await tools.call("unequip", {"slot": "armor", "why": "w"})
    assert fake_game.acts == [("equip", {"item": "firearm-magazine", "count": 20}),
                              ("equip", {"item": "heavy-armor"}),
                              ("unequip", {"slot": "gun", "index": 2}),
                              ("unequip", {"slot": "armor"})]


async def test_observe_self_equipment_empty_tables_become_lists_and_nulls():
    from autopilot import game as game_mod

    g = object.__new__(game_mod.GameClient)

    async def call(self, name, args):
        return {"crafting_queue": {}, "equipment": {"guns": {}}}

    g._call = call.__get__(g)
    r = await g.observe_self()
    assert r["equipment"] == {"guns": [], "armor": None}

    async def call2(self, name, args):
        return {"crafting_queue": {}, "equipment": {"armor": {"name": "heavy-armor"},
                                                    "guns": [{"index": 1, "name": "pistol"}]}}

    g._call = call2.__get__(g)
    r = await g.observe_self()
    assert r["equipment"]["guns"] == [{"index": 1, "name": "pistol", "ammo": None}]


async def test_efficiency_runs_the_balance_on_the_mod_reply_and_checks_arguments(tools, fake_game):
    fake_game.efficiency_reply = {
        "window_s": 30, "utilisation": 0.5, "belts": {}, "imports": {}, "exports": {},
        "groups": [
            {"name": "assembling-machine-2", "recipe": "iron-gear-wheel", "count": 1,
             "utilisation": 1, "states": {}, "full_in": {"iron-plate": 1.5},
             "full_out": {"iron-gear-wheel": 0.75}},
            {"name": "assembling-machine-2", "recipe": "transport-belt", "count": 2,
             "utilisation": 0.3, "states": {"working": 0.3, "no_ingredients": 0.7},
             "full_in": {"iron-gear-wheel": 3.0}, "full_out": {"transport-belt": 6.0}}]}
    r = await tools.call("efficiency", {"x1": 0, "y1": 0, "x2": 32, "y2": 32, "seconds": 30})
    assert r["status"] == "ok" and r["utilisation"] == 0.5
    gear = r["items"][0]
    assert gear["item"] == "iron-gear-wheel" and gear["fix"]["add"]["machines"] == 3
    for bad in ({}, {"x1": 5, "y1": 0, "x2": 1, "y2": 9}, {"x1": 0, "y1": 0, "x2": 300, "y2": 9},
                {"x1": 0, "y1": 0, "x2": 9, "y2": 9, "seconds": 0}):
        received = len(fake_game.received)
        r = await tools.call("efficiency", bad)
        assert r["reason"] == "bad_args" and len(fake_game.received) == received, bad


async def test_a_plain_wait_runs_at_most_a_game_minute_and_says_so(tools, fake_game):
    r = await tools.call("wait", {"ticks": 18000, "why": "let production run"})
    assert fake_game.acts[-1] == ("wait", {"ticks": 3600})
    assert r["asked_ticks"] == 18000 and "build meanwhile" in r["note"]
    r = await tools.call("wait", {"ticks": 600, "why": "short"})
    assert fake_game.acts[-1] == ("wait", {"ticks": 600}) and "note" not in r


async def test_stock_lists_storage_and_checks_its_args(tools, fake_game):
    fake_game.stock_reply = {"stone": {"total": 62, "buildings": 2, "nearest": [
        {"unit_number": 81, "name": "wooden-chest", "x": 5, "y": 0, "count": 12,
         "distance": 5, "inventory": "chest"}]}}
    r = await tools.call("stock", {"items": ["stone", "coal"], "nearest": 2})
    assert r["items"]["stone"]["total"] == 62
    assert r["items"]["coal"] == {"total": 0, "buildings": 0, "nearest": []}
    for bad in ({}, {"items": []}, {"items": ["a"] * 6}, {"items": ["Stone!"]},
                {"items": ["stone"], "nearest": 11}):
        assert (await tools.call("stock", bad))["reason"] == "bad_args", bad



async def test_numbers_as_text_and_both_target_forms_are_forgiven(tools, fake_game, run):
    r = await tools.call("walk_to", {"x": "5", "y": "-2.5", "why": "w"})
    assert r.get("reason") != "bad_args", r
    assert fake_game.acts and fake_game.acts[-1][1]["x"] == 5
    r = await tools.call("entity", {"unit_number": 103, "x": 1, "y": 2, "name": "x"})
    assert r.get("reason") != "bad_args", r  # the unit_number names it


async def test_place_passes_through_enemies(tools, fake_game, run):
    r = await tools.call("place", {"item": "gun-turret", "x": 1, "y": 2, "why": "w",
                                   "through_enemies": "true"})
    assert r.get("reason") != "bad_args", r
    assert fake_game.acts[-1] == ("place", {"item": "gun-turret", "x": 1, "y": 2,
                                            "through_enemies": True})
    r = await tools.call("place", {"item": "gun-turret", "x": 1, "y": 2, "why": "w",
                                   "through_enemies": 1})
    assert r["reason"] == "bad_args" and "through_enemies" in r["detail"]


async def test_booleans_as_text_are_forgiven(tools, fake_game, run):
    r = await tools.call("enemies", {"defence": "true"})
    assert r.get("reason") != "bad_args", r
    r = await tools.call("enemies", {"defence": " FALSE "})
    assert r.get("reason") != "bad_args", r
    r = await tools.call("walk_to", {"x": 5, "y": 2, "through_enemies": "True", "why": "w"})
    assert r.get("reason") != "bad_args", r
    assert fake_game.acts[-1][1]["through_enemies"] is True
    r = await tools.call("enemies", {"defence": "yes"})
    assert r["reason"] == "bad_args"


async def test_out_of_reach_walks_to_the_target_and_tries_once_more(tools, fake_game, run):
    fake_game.set_outcome("place", "blocked", "out_of_reach", ticks=0)
    r = await tools.call("place", {"item": "stone-furnace", "x": 30, "y": 4, "why": "w"})
    kinds = [k for k, _ in fake_game.acts]
    assert kinds[-3:] == ["place", "walk_to", "place"]
    assert fake_game.acts[-2][1]["x"] == 30 and r["walked_into_reach"]["to"] == [30, 4]


async def test_no_retry_when_the_walk_fails(tools, fake_game, run):
    fake_game.set_outcome("place", "blocked", "out_of_reach", ticks=0)
    fake_game.set_outcome("walk_to", "blocked", "no_path", ticks=0)
    r = await tools.call("place", {"item": "stone-furnace", "x": 30, "y": 4, "why": "w"})
    assert [k for k, _ in fake_game.acts][-2:] == ["place", "walk_to"]
    assert r["reason"] == "out_of_reach" and r["walk_into_reach"]["reason"] == "no_path"


async def test_a_repeated_failure_is_said_in_the_result(tools, fake_game):
    for _ in range(2):
        r = await tools.call("scan", {"radius": 5, "types": ["a b"]})
        assert "repeated" not in r
    r = await tools.call("scan", {"radius": 5, "types": ["a b"]})
    assert r["reason"] == "bad_args" and r["repeated"].startswith("3rd time")


async def test_a_failed_call_carries_this_games_lessons_for_the_tool(tools, fake_game):
    from autopilot import lessons
    lessons.append(tools.server.run_record.adjustments_path, "scan types are entity types or names.",
                   {"tool": "scan", "result_quote": "q"})
    r = await tools.call("scan", {"radius": 5, "types": ["a b"]})
    assert r["lessons"] == ["scan types are entity types or names."]
    r = await tools.call("scan", {"radius": 5, "types": ["a b"]})
    assert "lessons" not in r  # once a session


async def test_the_planner_gets_a_retrospective_every_150_calls(tools, fake_game, monkeypatch):
    from autopilot import mistakes
    monkeypatch.setattr(mistakes, "RETRO_EVERY", 3)
    r1 = await tools.call("observe_self", {})
    r2 = await tools.call("observe_self", {})
    r3 = await tools.call("observe_self", {})
    assert "retrospective" not in r1 and "retrospective" not in r2
    assert r3["retrospective"]["calls"] == 2 and "lesson" in r3["retrospective"]["ask"]


async def test_the_retrospective_asks_to_join_similar_lessons(tools, fake_game, monkeypatch):
    from autopilot import lessons, mistakes
    monkeypatch.setattr(mistakes, "RETRO_EVERY", 2)
    path = tools.server.run_record.adjustments_path
    ev = {"tool": "t", "result_quote": "q"}
    lessons.append(path, "belt_clear defaults to 50 belts, pass max_belts 200.", ev)
    lessons.append(path, "belt_clear stops at 50 belts by default: pass max_belts 200 on long lines.", ev)
    await tools.call("observe_self", {})
    r = await tools.call("observe_self", {})
    groups = r["retrospective"]["merge_lessons"]["groups"]
    ids = [x["id"] for x in groups[0]]
    r = await tools.call("lesson", {"text": "belt_clear does 50 belts unless max_belts is given.",
                                    "evidence": ev, "replaces": ids})
    assert r["status"] == "ok" and r["replaced"] == ids


async def test_an_unchanged_block_is_sent_once_a_session(tools, fake_game):
    from autopilot import tools as tools_mod
    server = tools.server
    d1 = {"items": [{"item": "a"}]}
    d2 = {"items": [{"item": "b"}]}
    r1 = {"status": "ok", "equipment": {"grid": [1, 2]}, "production_drop": d1}
    server._elide_unchanged("observe_self", r1)
    assert r1["equipment"] == {"grid": [1, 2]} and r1["production_drop"] == d1
    r2 = {"status": "ok", "equipment": {"grid": [1, 2]}, "production_drop": d1}
    server._elide_unchanged("scan", r2)          # equipment: observe_self's block only
    assert r2["equipment"] == {"grid": [1, 2]} and r2["production_drop"] == tools_mod.UNCHANGED
    r3 = {"status": "ok", "equipment": {"grid": [1, 2]}, "production_drop": d2}
    server._elide_unchanged("observe_self", r3)
    assert r3["equipment"] == tools_mod.UNCHANGED and r3["production_drop"] == d2


async def test_an_unchanged_notebook_is_sent_once_until_a_compaction(tools, fake_game):
    from autopilot import tools as tools_mod
    tools.server.run_record.notes_write("plan: more iron")
    assert (await tools.call("notes_read", {}))["notes"] == "plan: more iron"
    assert (await tools.call("notes_read", {}))["notes"] == tools_mod.UNCHANGED
    tools.server.forget_seen()
    assert (await tools.call("notes_read", {}))["notes"] == "plan: more iron"


async def test_notes_write_confirms_what_is_stored_and_a_read_back_is_unchanged(tools, fake_game):
    from autopilot import tools as tools_mod
    text = "# State\niron 30/s\n# Next\n- copper\n"
    w = await tools.call("notes_write", {"text": text})
    assert w["status"] == "ok" and w["chars"] == len(text) and w["headings"] == ["# State", "# Next"]
    assert len(w["sha1"]) == 10 and "stored" in w
    assert (await tools.call("notes_read", {}))["notes"] == tools_mod.UNCHANGED
    tools.server.forget_seen()  # after a compaction the text comes back in full
    assert (await tools.call("notes_read", {}))["notes"] == text


async def test_stock_rows_are_lists_in_stock_row_order():
    from autopilot import compact
    r = compact.stock({"status": "ok", "items": {"coal": {"total": 5, "buildings": 1, "nearest": [
        {"unit_number": 7, "name": "iron-chest", "x": 1.5, "y": 2.5, "count": 5,
         "inventory": "chest", "distance": 3.2}]}}})
    assert r["items"]["coal"]["nearest"] == [[7, "iron-chest", 1.5, 2.5, 5, "chest", 3.2]]


async def test_data_gives_the_facts_of_one_topic(tools, fake_game):
    r = await tools.call("data", {"facts": "power"})
    assert r["status"] == "ok" and "offshore pump" in r["facts"]
    r = await tools.call("data", {"facts": "rockets"})
    assert r["reason"] == "bad_args" and "materials" in r["detail"]


def test_a_batch_step_s_unit_number_is_what_it_built_not_an_inserter_s_ends():
    from autopilot.tools import FactorioServer as S
    r = {"status": "finished", "report": {
        "entity": {"name": "inserter", "unit_number": 9},
        "takes_from": {"name": "wooden-chest", "unit_number": 7},
        "drops_into": {"name": "wooden-chest", "unit_number": 8}}}
    b = S._brief("place", r)
    assert b["unit_number"] == 9 and b["takes_from"]["unit_number"] == 7
