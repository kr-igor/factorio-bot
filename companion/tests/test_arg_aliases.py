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


# ------------------------------------------------------------------ spatial / shape ergonomics

async def test_spatial_boxes_and_centers_work_across_scan_area_status_and_map(tools, fake_game):
    r1 = await tools.call("scan", {"area": {"x1": 0, "y1": 0, "x2": 20, "y2": 10}})
    assert r1["status"] == "ok" and sent(fake_game, "ap_scan")["radius"] == 10

    r2 = await tools.call("area_status", {"x": 10, "y": 5, "radius": 8})
    assert r2["status"] == "ok" and fake_game.received[-1].startswith("/ap_area_status ")

    r3 = await tools.call("area_status", {"area": {"x1": 0, "y1": 0, "x2": 10, "y2": 10}})
    assert r3["status"] == "ok"

    r4 = await tools.call("map", {"centre": {"x": 4, "y": -6}, "radius": 20})
    assert r4["status"] == "ok" and fake_game.map_calls[-1]["x"] == 4 and fake_game.map_calls[-1]["y"] == -6

    r5 = await tools.call("map", {"box": {"x1": -10, "y1": -10, "x2": 10, "y2": 10}})
    assert r5["status"] == "ok" and fake_game.map_calls[-1]["x1"] == -10


async def test_common_ergonomic_aliases_succeed(tools, fake_game):
    r_wait = await tools.call("wait", {"seconds": 2.5, "why": "smelt"})
    assert r_wait["status"] == "finished" and fake_game.acts[-1] == ("wait", {"ticks": 150})
    bad_wait = await tools.call("wait", {"seconds": 0, "why": "w"})
    assert bad_wait["reason"] == "bad_args"

    r_craft = await tools.call("craft", {"recipe": "iron-gear-wheel", "quantity": 2, "why": "w"})
    assert r_craft["status"] == "finished" and fake_game.acts[-1][1]["count"] == 2

    r_cp = await tools.call("can_place", {"item": "stone-furnace", "x": 3.0, "y": 4.0})
    assert r_cp["status"] == "ok"

    r_stock = await tools.call("stock", {"items": "coal"})
    assert r_stock["status"] == "ok"
    bad_stock = await tools.call("stock", {"unit_number": 103})
    assert bad_stock["reason"] == "bad_args" and "entity" in bad_stock["detail"]

    r_goal = await tools.call("goal", {"goal": "Automate red science"})
    assert r_goal["status"] == "ok"

    r_do = await tools.call("do", {"why": "w", "stop_on": False, "commands": [
        step("walk_to", x=1, y=2)]})
    assert r_do["status"] == "finished" and fake_game.acts[-1] == ("walk_to", {"x": 1, "y": 2})

    r_line = await tools.call("place_line", {"name": "transport-belt", "from": {"x": 1, "y": 2},
                                             "to": {"x": 3, "y": 2}, "why": "w"})
    assert r_line["status"] == "finished"

    fake_game.set_outcome("place_line", "finished", None, ticks=12, report={
        "placed": [{"name": "transport-belt", "position": {"x": i + 0.5, "y": 0.5},
                    "direction": "east" if i < 6 else "south", "unit_number": 10 + i}
                   for i in range(12)],
        "remaining": {}, "walks": {}, "segments": {}, "ticks": 12,
        "path": {"player": 0, "fallback": 12}})
    r_long = await tools.call("place_line", {"item": "transport-belt", "from": {"x": 0, "y": 0},
                                             "to": {"x": 11, "y": 0}, "why": "long belt"})
    rep = r_long["report"]
    assert rep["placed_count"] == 12 and rep["placed_by_name"] == {"transport-belt": 12}
    # endpoints + corner (index 0, 6, 11)
    assert len(rep["placed"]) == 3
    assert [p["unit_number"] for p in rep["placed"]] == [10, 16, 21]

    fake_game.tiles_fn = lambda area: {"water": {}, "resources": {}, "obstacles": {},
                                       "cliffs": {}, "entities": {}}
    r_route = await tools.call("route", {"kind": "belt", "from": {"x": 0, "y": 0, "direction": "east"},
                                         "to": {"x": 5, "y": 0, "direction": "east"}})
    assert r_route["status"] == "ok" and r_route["check"]["ok"] is True


async def test_live_run_five_ergonomics_fixes(tools, fake_game):
    # 1. area: {left_top, right_bottom}
    r_as = await tools.call("area_status", {
        "area": {"left_top": {"x": -40, "y": -10}, "right_bottom": {"x": -10, "y": 20}}})
    assert r_as["status"] == "ok"

    # 2. can_place positions as [{x, y}, ...]
    r_cp = await tools.call("can_place", {
        "name": "big-electric-pole", "positions": [{"x": -97, "y": 22}, {"x": -94, "y": 22}]})
    assert r_cp["status"] == "ok"

    # 3. do step with top-level unit_number_of + upgrade inside do
    fake_game.inventory["iron-plate"] = 5
    r_do = await tools.call("do", {"why": "build and fill, then upgrade", "steps": [
        step("place", item="wooden-chest", x=1.5, y=2.5),
        step("insert", unit_number_of=1, item="iron-plate", count=2),
        step("upgrade", x1=0, y1=0, x2=8, y2=8, **{"from": "inserter", "to": "fast-inserter"}),
    ]})
    assert r_do["status"] == "finished", r_do
    assert [k for k, _ in fake_game.acts[-3:]] == ["place", "insert", "upgrade"]

    # 4. supply item alias + notes_write notes alias
    r_sup = await tools.call("supply", {"item": "iron-plate"})
    assert r_sup["status"] == "ok"
    r_notes = await tools.call("notes_write", {"notes": "# State\nall good"})
    assert r_notes["status"] == "ok"


async def test_live_run_scan_map_calc_rates_and_plan_show_ergonomics(tools, fake_game):
    r_scan = await tools.call("scan", {
        "left_top": {"x": -60, "y": -16}, "right_bottom": {"x": -40, "y": 2}})
    assert r_scan["status"] == "ok" and sent(fake_game, "ap_scan")["radius"] == 10

    r_bn = await tools.call("bottlenecks", {"x": 0, "y": 48, "radius": 20})
    assert r_bn["status"] == "ok"

    r_map_res = await tools.call("map", {"x": -67.5, "y": 3.5, "radius": 25, "resources": True})
    assert r_map_res["status"] == "ok" and fake_game.map_calls[-1]["types"] == ["resources"]

    r_map_ore1 = await tools.call("map", {
        "ore_tiles": True, "resource": "iron-ore", "x1": 0, "y1": 0, "x2": 10, "y2": 10})
    assert r_map_ore1["status"] == "ok"

    r_map_ore2 = await tools.call("map", {
        "ore_tiles": "iron-ore", "x": 0, "y": 102, "radius": 10})
    assert r_map_ore2["status"] == "ok"

    r_water = await tools.call("map", {"radius": 40, "types": ["water"]})
    assert r_water["reason"] == "bad_args" and "water" in r_water["detail"]

    r_cr1 = await tools.call("calc_rates", {"targets": {'"iron-gear-wheel"': 1}})
    assert r_cr1["status"] == "ok"
    r_cr2 = await tools.call("calc_rates", {"item": "iron-gear-wheel", "rate_per_s": 2})
    assert r_cr2["status"] == "ok"

    await tools.call("plan_save", {"name": "box_1", "plan": {
        "entities": [{"name": "wooden-chest", "x": 0.5, "y": 0.5}]}})
    r_ps = await tools.call("plan_show", {"plan_name": "box_1", "summary_only": True})
    assert r_ps["status"] == "ok" and r_ps["summary"]["entities"] == 1


async def test_calc_research_singular_and_string_aliases(tools):
    r1 = await tools.call("calc_research", {"technology": "automation"})
    assert r1["status"] == "ok", r1
    assert r1["aliased"] == {"technology": "technologies"}

    r2 = await tools.call("calc_research", {"technologies": "automation"})
    assert r2["status"] == "ok", r2
    assert r2["aliased"] == {"technologies": "list[str]"}


async def test_walk_to_radius_alias_and_bounds(tools, fake_game):
    r = await tools.call("walk_to", {"x": 5, "y": 6, "radius": 4, "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("walk_to", {"x": 5, "y": 6, "tolerance": 4})
    assert r["aliased"] == {"radius": "tolerance"}

    bad = await tools.call("walk_to", {"x": 5, "y": 6, "radius": 25, "why": "w"})
    assert bad["reason"] == "bad_args"


async def test_scan_detail_full_names_and_box_with_xy(tools, fake_game):
    fake_game.entities.extend([
        {"unit_number": 901, "name": "stone-furnace", "type": "furnace",
         "position": {"x": 2, "y": 2}},
        {"unit_number": 902, "name": "steel-furnace", "type": "furnace",
         "position": {"x": 3, "y": 2}},
    ])

    r_full = await tools.call("scan", {"detail": "full"})
    assert r_full["status"] == "ok", r_full
    assert r_full["aliased"] == {"detail": "true"}

    r_yes = await tools.call("scan", {"detail": "yes"})
    assert r_yes["reason"] == "bad_args"

    r_name = await tools.call("scan", {"name": "steel-furnace"})
    assert r_name["status"] == "ok", r_name
    assert sent(fake_game, "ap_scan")["types"] == ["furnace"]
    assert list(r_name["entities"]) == ["steel-furnace"]
    assert r_name["entity_counts"] == {"furnace": 1}

    r_names = await tools.call("scan", {"names": ["stone-furnace"], "detail": "full"})
    assert r_names["status"] == "ok", r_names
    assert [e["name"] for e in r_names["entities"]] == ["stone-furnace"]

    r_unknown_name = await tools.call("scan", {"names": ["not-an-entity"]})
    assert r_unknown_name["reason"] == "bad_args"

    r_box_xy = await tools.call("scan", {
        "x": 10, "y": 20, "x1": 0, "y1": 0, "x2": 20, "y2": 10})
    assert r_box_xy["status"] == "ok", r_box_xy
    got = sent(fake_game, "ap_scan")
    assert (got["x"], got["y"], got["radius"]) == (10, 20, 10)


async def test_where_upgrade_grid_aliases_and_trace_hint(tools, fake_game):
    r_where = await tools.call("where", {"item": "inserter", "x": 0.5, "y": 0.5})
    assert r_where["status"] == "ok", r_where
    assert r_where["aliased"] == {"item": "name"}

    r_upg = await tools.call("upgrade", {
        "x1": 0, "y1": 0, "x2": 5, "y2": 5,
        "from_name": "stone-furnace", "to_name": "steel-furnace", "why": "w"})
    assert r_upg["status"] == "finished", r_upg
    assert r_upg["aliased"] == {"from_name": "from", "to_name": "to"}

    r_gi = await tools.call("grid_insert", {"name": "battery-equipment", "why": "w"})
    assert r_gi["aliased"] == {"name": "equipment"}
    assert fake_game.acts[-1][0] == "grid_insert"

    r_gr = await tools.call("grid_remove", {"name": "battery-equipment", "why": "w"})
    assert r_gr["aliased"] == {"name": "equipment"}
    assert fake_game.acts[-1][0] == "grid_remove"

    r_trace = await tools.call("trace", {"unit_number": 12})
    assert r_trace["reason"] == "bad_args"
    assert "use `entity`" in r_trace["detail"]


async def test_where_and_supply_error_hints(tools, fake_game):
    r_where_no_xy = await tools.call("where", {"name": "oil-refinery"})
    assert r_where_no_xy["reason"] == "bad_args"
    assert "use `scan`" in r_where_no_xy["detail"]

    r_where_radius = await tools.call("where", {
        "name": "oil-refinery", "x": -53, "y": -75, "radius": 64})
    assert r_where_radius["reason"] == "bad_args"
    assert "use `scan`" in r_where_radius["detail"]

    fake_game.fail_next["supply"] = ("bad_args", "unknown item petroleum-gas")
    r_supply_fluid = await tools.call("supply", {"item": "petroleum-gas"})
    assert r_supply_fluid["reason"] == "bad_args"
    assert "use trace" in r_supply_fluid["detail"]


