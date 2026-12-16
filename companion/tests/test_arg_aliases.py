"""The slips live runs refuse most (live run 2026-12-16: 1,420 tool errors in 16k calls), put
right where the meaning is unambiguous: wrong argument names (ARG_ALIASES and its shapes), a
missing why, a decimal scan radius, a stored plan with `partial`, a batch's plain wait, area
notes as lines; and take / pickup walking to a building their report names."""
import json

import pytest

from autopilot.tools import _aliases, build_server


def _tool_calls(run):
    return [e for e in run.timeline_entries() if e["kind"] == "tool_call"]


def sent(fake_game, command):
    """The arguments of the last `command` (e.g. ap_scan) the game received."""
    for line in reversed(fake_game.received):
        head, _, rest = line.partition(" ")
        if head.lstrip("/") == command:
            return json.loads(rest) if rest.strip() else {}
    return None


def step(tool, **args):
    return {"tool": tool, "args": args}


# ------------------------------------------------------------------ argument aliases

async def test_place_name_is_the_item(tools, fake_game):
    r = await tools.call("place", {"name": "stone-furnace", "x": 3, "y": 0, "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("place", {"item": "stone-furnace", "x": 3, "y": 0})
    assert r["aliased"] == {"name": "item"}


async def test_an_alias_is_not_used_when_the_canonical_name_is_given(tools, fake_game):
    r = await tools.call("place", {"item": "stone-furnace", "name": "x", "x": 3, "y": 0,
                                   "why": "w"})
    assert r["reason"] == "bad_args" and "unknown argument(s): name" in r["detail"]
    assert fake_game.acts == []


async def test_unknown_arguments_beyond_the_aliases_stay_errors(tools, fake_game):
    r = await tools.call("place", {"thing": "stone-furnace", "x": 3, "y": 0, "why": "w"})
    assert r["reason"] == "bad_args" and fake_game.acts == []


async def test_craft_item_is_the_recipe(tools, fake_game):
    r = await tools.call("craft", {"item": "iron-gear-wheel", "count": 2, "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1][1]["recipe"] == "iron-gear-wheel"


async def test_stock_item_is_a_list_of_one(tools, fake_game):
    r = await tools.call("stock", {"item": "coal"})
    assert r["status"] == "ok", r
    assert r["aliased"] == {"item": "items"}


async def test_tool_help_tool_is_the_name(tools):
    r = await tools.call("tool_help", {"tool": "stock"})
    assert r.get("status") != "error" and "stock" in str(r)


async def test_take_from_and_an_items_map_of_one(tools, fake_game):
    fake_game._entity(103)["contents"] = {"chest": {"coal": 7}}
    r = await tools.call("take", {"from": 103, "items": {"coal": 3}, "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("take", {"unit_number": 103, "item": "coal", "count": 3})
    assert r["aliased"] == {"from": "unit_number", "items": "item, count"}


async def test_take_items_with_two_entries_stays_an_error(tools, fake_game):
    r = await tools.call("take", {"unit_number": 103, "items": {"coal": 1, "wood": 1},
                                  "why": "w"})
    assert r["reason"] == "bad_args" and fake_game.acts == []


@pytest.mark.parametrize("inventory", ["fuel", "chest", "input"])
async def test_insert_inventory_naming_the_clicks_slot_is_dropped(tools, fake_game, inventory):
    fake_game.inventory["coal"] = 10
    r = await tools.call("insert", {"unit_number": 103, "item": "coal", "count": 5,
                                    "inventory": inventory, "why": "w"})
    assert r["status"] == "finished", r
    assert "inventory" not in fake_game.acts[-1][1]


async def test_insert_inventory_output_stays_an_error(tools, fake_game):
    r = await tools.call("insert", {"unit_number": 103, "item": "coal", "count": 5,
                                    "inventory": "output", "why": "w"})
    assert r["reason"] == "bad_args" and fake_game.acts == []


@pytest.mark.parametrize("args,game_args", [
    ({"set": "automation"}, {"technology": "automation"}),
    ({"set": True, "technology": "automation"}, {"technology": "automation"}),
    ({"set": ["automation", "logistics"]}, {"queue": ["automation", "logistics"]}),
])
async def test_research_set_sets_the_research(tools, fake_game, run, args, game_args):
    r = await tools.call("research", {**args, "why": "next tech"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("set_research", game_args)
    e = _tool_calls(run)[-1]
    assert e["tool"] == "set_research" and e["why"] == "next tech"


async def test_research_set_nonsense_stays_an_error(tools, fake_game):
    r = await tools.call("research", {"set": 5})
    assert r["reason"] == "bad_args" and fake_game.acts == []


async def test_scan_corners_are_a_centre_and_radius(tools, fake_game):
    r = await tools.call("scan", {"x1": 0, "y1": 0, "x2": 20, "y2": 10})
    assert r["status"] == "ok", r
    got = sent(fake_game, "ap_scan")
    assert (got["x"], got["y"], got["radius"]) == (10, 5, 10)


def test_scan_corners_are_clamped_and_only_when_all_four_are_numbers():
    allowed = {"scan": {"radius", "x", "y", "types"}}
    _, out, _ = _aliases("scan", {"x1": -100, "y1": 0, "x2": 100, "y2": "4"}, allowed,
                         lambda t: True)
    assert out == {"x": 0, "y": 2, "radius": 64}
    _, out, aliased = _aliases("scan", {"x1": 0, "y1": 0, "x2": 5}, allowed, lambda t: True)
    assert out == {"x1": 0, "y1": 0, "x2": 5} and aliased == {}


async def test_scan_decimal_radius_is_rounded(tools, fake_game):
    r = await tools.call("scan", {"radius": 12.5})
    assert r["status"] == "ok", r
    assert sent(fake_game, "ap_scan")["radius"] == 13


async def test_aliases_apply_in_a_batch_step(tools, fake_game):
    r = await tools.call("do", {"why": "w", "steps": [
        step("place", name="stone-furnace", x=3, y=0), step("craft", item="iron-gear-wheel",
                                                            count=1)]})
    assert r["status"] == "finished", r
    assert [k for k, _ in fake_game.acts] == ["place", "craft"]


# ------------------------------------------------------------------ a missing why

async def test_a_batch_without_why_gives_its_steps_their_tool(tools, fake_game, run):
    r = await tools.call("do", {"steps": [step("walk_to", x=1, y=1),
                                          {**step("walk_to", x=2, y=2), "why": "back"}]})
    assert r["status"] == "finished", r
    calls = _tool_calls(run)
    first, second, batch = calls[-3], calls[-2], calls[-1]
    assert (first["why"], first["why_default"]) == ("walk_to", True)
    assert second["why"] == "back" and "why_default" not in second
    assert batch["tool"] == "do" and batch["why_default"] is True


async def test_a_batch_why_goes_to_steps_without_one(tools, fake_game, run):
    await tools.call("do", {"why": "set up", "steps": [step("walk_to", x=1, y=1)]})
    e = _tool_calls(run)[-2]
    assert e["why"] == "set up" and "why_default" not in e


# ------------------------------------------------------------------ smaller ones

async def test_a_batch_takes_a_plain_wait(tools, fake_game):
    r = await tools.call("do", {"why": "w", "steps": [step("wait", ticks=120)]})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("wait", {"ticks": 120})


@pytest.mark.parametrize("given,written", [
    (["Boilers at (1, 2)", "fed by belt 7"], "Boilers at (1, 2)\nfed by belt 7"),
    ({"boilers": "at (1, 2)", "fuel": "belt 7"}, "boilers: at (1, 2)\nfuel: belt 7"),
    ("plain text", "plain text"),
])
async def test_area_notes_take_lines_or_a_topic_map(game, run, settings, live_run, given,
                                                    written):
    server = build_server(game, run, settings)
    server.area = "power"
    r = await server._area_notes({"text": given})
    assert r["status"] == "ok"
    assert run.area_notes_read("power") == written


async def test_area_notes_still_refuse_nothing_to_write(game, run, settings, live_run):
    from autopilot.tools import ArgError
    server = build_server(game, run, settings)
    server.area = "power"
    for bad in ([], {}, [1, 2], {"a": ["x"]}, "  "):
        with pytest.raises(ArgError):
            await server._area_notes({"text": bad})


# ------------------------------------------------------------------ walking into reach

@pytest.mark.parametrize("kind,args", [
    ("take", {"unit_number": 9001}),
    ("pickup", {"unit_number": 9001}),
])
async def test_take_and_pickup_walk_to_the_building_their_report_names(tools, fake_game, kind,
                                                                       args):
    # a building of yours beyond any read's reach: the mod names it in the report
    fake_game.set_outcome(kind, "blocked", "out_of_reach", ticks=0, report={
        "target": {"name": "wooden-chest", "unit_number": 9001,
                   "position": {"x": 150.5, "y": -20.5}}})
    r = await tools.call(kind, {**args, "why": "w"})
    kinds = [k for k, _ in fake_game.acts]
    assert kinds[-3:] == [kind, "walk_to", kind]
    assert fake_game.acts[-2][1]["x"] == 150.5 and fake_game.acts[-2][1]["y"] == -20.5
    assert r["walked_into_reach"]["to"] == [150.5, -20.5]
