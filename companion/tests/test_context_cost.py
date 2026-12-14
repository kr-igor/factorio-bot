"""Context cost: the two tool tiers, tool_help, compact results and their size caps, and the
budgets the player's fixed context must stay under (`-s` prints the numbers)."""
import json
import os

import context_report as cr
import pytest

from autopilot import compact, tiers
from autopilot.tools import _compact_options

TOOL_LIST_BUDGET_TOKENS = 12100  # data facts (13 Dec): the basics left the prompt (-900)
PROMPT_BUDGET_TOKENS = 6600  # 13 Dec: Facts to build on moved to `data` facts


async def test_report(tools, live_run, capsys):
    lst = await tools.list_tools(listed=True)
    total, rows = cr.list_report(lst)
    sizes = await cr.result_sizes(tools)
    with capsys.disabled():
        print(f"\nTOOLS: {len(lst)} tools, ~{total} tokens; top: {rows[:8]}")
        print(f"PROMPT: ~{cr.prompt_tokens()} tokens")
        print(f"RESULT BYTES: {sizes}")
        for t in lst:
            if t.name in os.environ.get("SHOW", "").split(","):
                print(f"== {t.name}: {t.description}\n{t.input_schema}")
    assert total <= TOOL_LIST_BUDGET_TOKENS
    assert cr.prompt_tokens() <= PROMPT_BUDGET_TOKENS


# ------------------------------------------------------------------ tiers and tool_help

async def test_core_tools_keep_their_parameters_and_others_are_one_line(tools):
    listed = {t.name: t for t in await tools.list_tools(listed=True)}
    full = {t.name: t for t in await tools.list_tools()}
    assert set(listed) == set(full)
    for name in tiers.CORE_TOOLS:
        if name in listed:
            assert set(listed[name].input_schema.get("properties", {})) == set(
                full[name].input_schema.get("properties", {})), name
            assert listed[name].input_schema.get("required") == full[name].input_schema.get(
                "required"), name
            assert len(listed[name].description) <= tiers.CORE_DESC_MAX + 4, name
    others = [n for n in listed if n not in tiers.CORE_TOOLS and n != "tool_help"]
    assert len(others) > 30
    for name in others:
        assert listed[name].input_schema == {"type": "object"}, name
        assert "\n" not in listed[name].description
        assert len(listed[name].description) <= tiers.ONE_LINE_MAX + 60, name


async def test_tool_help_returns_the_full_description_and_schema(tools):
    full = {t.name: t for t in await tools.list_tools()}
    r = await tools.call("tool_help", {"name": "trains"})
    assert r["status"] == "ok" and r["tier"] == "other"
    assert r["description"] == full["trains"].description
    assert r["schema"] == full["trains"].input_schema
    r = await tools.call("tool_help", {"name": "scan"})
    assert r["tier"] == "core" and "limit" in r["schema"]["properties"]
    r = await tools.call("tool_help", {"name": "mcp__factorio__trains"})  # Codex's full name
    assert r["status"] == "ok" and r["name"] == "trains"
    r = await tools.call("tool_help", {"name": "nope"})
    assert r["status"] == "error" and r["reason"] == "bad_args" and "scan" in r["detail"]
    r = await tools.call("tool_help", {})
    assert r["reason"] == "bad_args"


async def test_a_bad_call_to_a_minimal_tool_returns_the_full_usage(tools, live_run):
    r = await tools.call("set_train_stop", {"bogus": 1, "why": "w"})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert r["usage"]["schema"]["properties"] and r["usage"]["description"]
    r = await tools.call("walk_to", {"bogus": 1, "why": "w"})  # a core tool: no usage dump
    assert r["reason"] == "bad_args" and "usage" not in r


def test_first_sentences():
    assert tiers.first_sentences("One. Two. Three.", 5) == "One."
    assert tiers.first_sentences("One. Two. Three.", 40) == "One. Two. Three."
    long = tiers.first_sentences("word " * 100, 50)
    assert len(long) <= 54 and long.endswith("...")


# ------------------------------------------------------------------ compact results

def test_slim_drops_empty_values_and_rounds():
    r = {"a": None, "b": [], "c": {}, "d": "", "e": 0, "f": False, "g": 1.23456, "h": 2.0,
         "i": [{"x": None, "y": 1}], "j": {"k": {}}}
    assert compact.slim(r) == {"e": 0, "f": False, "g": 1.23, "h": 2, "i": [{"y": 1}]}


def test_research_default_is_names_detail_is_rows():
    avail = [{"name": f"t{i}", "cost": {"packs": {"automation-science-pack": 1}, "count": 10},
              "trigger": None} for i in range(40)]
    full = {"status": "ok", "current": "a", "progress": 0.33333, "queue": ["a", "b"],
            "available": avail, "available_total": 40, "researched_count": 5, "tick": 9}
    short = compact.apply("research", json.loads(json.dumps(full)))
    assert short["available"][:2] == ["t0", "t1"] and short["progress"] == 0.33
    assert short["available_total"] == 40 and short["queue"] == ["a", "b"]
    assert cr.size(short) <= compact.CAP_DEFAULT
    det = compact.apply("research", json.loads(json.dumps(full)), detail=True)
    assert det["available"][0]["name"] == "t0" and "cost" in det["available"][0]


def _scan_result(names=60, per=30):
    ents = {f"thing-{i}": {"count": per, "type": "t",
                           "nearest": [{"unit_number": j, "position": {"x": j, "y": i},
                                        "distance": j / 3} for j in range(5)]}
            for i in range(names)}
    return {"status": "ok", "entities": ents, "resources": [{"name": "iron-ore", "tiles": 9}],
            "tick": 1}


def test_scan_default_lists_the_nearest_and_is_bounded_on_a_big_base():
    r = compact.apply("scan", _scan_result())
    assert cr.size(r) <= compact.CAP_DEFAULT
    assert len(r["entities"]) <= compact.SCAN_NAMES
    assert all(len(g["at"]) <= compact.SCAN_NEAREST for g in r["entities"].values())
    assert "type" not in r["entities"]["thing-0"]
    assert r["names_not_listed"] >= 40
    r = compact.apply("scan", _scan_result(), limit=3)
    assert r["entities"]["thing-0"]["at"][1] == [1, 1, 0]  # [unit_number, x, y]
    r = compact.apply("scan", _scan_result(), limit=1)
    assert all(len(g["at"]) == 1 for g in r["entities"].values())
    r = compact.apply("scan", _scan_result(), detail=True)
    assert cr.size(r) <= compact.CAP_DETAIL
    assert len(r["entities"]) > compact.SCAN_NAMES or "truncated" in r
    assert "distance" in r["entities"]["thing-0"]["nearest"][0]


def test_scan_with_types_is_grouped_unless_detail():
    rows = [{"unit_number": i, "name": "transport-belt" if i % 3 else "inserter",
             "type": "x", "position": {"x": i + 0.5, "y": 1.5}, "distance": i} for i in range(30)]
    full = {"status": "ok", "types": ["x"], "entities": rows, "tick": 1}
    r = compact.apply("scan", json.loads(json.dumps(full)))
    assert r["entities"]["transport-belt"]["count"] == 20
    assert r["entities"]["transport-belt"]["at"][0] == [1, 1.5, 1.5]
    assert len(r["entities"]["transport-belt"]["at"]) == compact.SCAN_TYPES_AT
    r = compact.apply("scan", json.loads(json.dumps(full)), limit=2)
    assert len(r["entities"]["inserter"]["at"]) == 2
    r = compact.apply("scan", json.loads(json.dumps(full)), detail=True)
    assert isinstance(r["entities"], list) and len(r["entities"]) == 30


def test_area_status_lists_stuck_runs_only_by_default():
    runs = [{"state": s, "belts": 3} for s in ("backed_up", "moving", "empty", "backed_up",
                                                "backed_up", "moving")]
    full = {"status": "ok", "belts": {"backed_up": 3, "empty": 1, "moving": 2}, "runs": runs}
    r = compact.apply("area_status", json.loads(json.dumps(full)))
    assert [x["state"] for x in r["runs"]] == ["backed_up", "empty", "backed_up"]
    r = compact.apply("area_status", json.loads(json.dumps(full)), detail=True)
    assert len(r["runs"]) == 6


def test_belt_line_groups_inserters_unless_detail():
    def ins(u, recipe):
        return {"kind": "inserter", "at": {"x": u, "y": 0.5}, "unit_number": u, "lane": "left",
                "item": "iron-plate", "from": {"name": "stone-furnace", "unit_number": u + 100,
                                               "at": {"x": u, "y": 2}, "recipe": recipe}}
    side = {"kind": "side_load", "at": {"x": 1, "y": 1}, "lane": "right", "from_unit": 7}
    full = {"status": "ok", "entries": [side] + [ins(u, "iron-plate") for u in range(10)]
            + [ins(20, "copper-plate")], "exits": [{"kind": "end", "what": "open ground"}]}
    r = compact.apply("belt_line", json.loads(json.dumps(full)))
    assert r["entries"][0] == side
    g = r["entries"][1]
    assert g["kind"] == "inserters" and g["count"] == 10 and g["machine"] == "stone-furnace"
    assert g["recipe"] == "iron-plate" and len(g["at"]) == compact.BELT_UNITS
    assert g["at"][0] == [0, 0, 0.5] and r["entries"][2]["count"] == 1
    assert r["exits"] == full["exits"]
    r = compact.apply("belt_line", json.loads(json.dumps(full)), detail=True)
    assert len(r["entries"]) == 12


def test_grouped_events_lose_the_hint_and_repeat_without_places():
    def ev():
        return {"events": [{"event": "machines_underused", "window_minutes": 10, "sweep_s": 16.5,
                            "groups": [{"name": "lab", "count": 16, "working_pct": 28,
                                        "idle_state": "no_ingredients", "hint": "h",
                                        "places": [{"x": 48, "y": 48, "count": 13}]}]},
                           {"event": "research_finished", "technology": "t"}]}
    seen: dict = {}
    first = compact.events(ev(), seen)
    g = first["events"][0]["groups"][0]
    assert "hint" not in g and g["places"] and "sweep_s" not in first["events"][0]
    again = compact.events(ev(), seen)["events"][0]["groups"][0]
    assert again["again"] is True and "places" not in again and again["working_pct"] == 28
    changed = ev()
    changed["events"][0]["groups"][0]["count"] = 17
    assert compact.events(changed, seen)["events"][0]["groups"][0]["places"]



def test_grouped_events_are_remembered_per_surface():
    def ev(surface):
        return {"events": [{"event": "machines_underused", "surface": surface,
                            "groups": [{"name": "lab", "count": 16, "working_pct": 28,
                                        "idle_state": "no_ingredients",
                                        "places": [{"x": 48, "y": 48, "count": 13}]}]}]}
    seen: dict = {}
    for surface in ("nauvis", "vulcanus"):
        assert compact.events(ev(surface), seen)["events"][0]["groups"][0]["places"]
    for surface in ("nauvis", "vulcanus"):   # alternating surfaces don't reset each other
        assert compact.events(ev(surface), seen)["events"][0]["groups"][0]["again"] is True

def test_area_status_default_top_problems_only():
    groups = [{"name": f"m{i}", "status": "no_ingredients", "at": [[j, j, i] for j in range(10)]}
              for i in range(30)]
    full = {"status": "ok", "machines": {"m": {"working": 100}}, "problems": groups,
            "problems_total": 300, "tick": 5}
    r = compact.apply("area_status", json.loads(json.dumps(full)))
    assert len(r["problems"]) <= compact.AREA_GROUPS
    assert all(len(g["at"]) <= compact.AREA_AT for g in r["problems"])
    assert r["problem_groups_total"] == 30 and r["problems_total"] == 300
    assert cr.size(r) <= compact.CAP_DEFAULT
    r = compact.apply("area_status", json.loads(json.dumps(full)), detail=True)
    assert len(r["problems"]) > compact.AREA_GROUPS or "truncated" in r
    assert cr.size(r) <= compact.CAP_DETAIL


def test_observe_self_drops_reach_and_cuts_the_queue():
    r = {"status": "ok", "reach": {"build": 10}, "crafting_queue": [{"recipe": f"r{i}"}
                                                                    for i in range(9)]}
    s = compact.apply("observe_self", dict(r, crafting_queue=list(r["crafting_queue"])))
    assert "reach" not in s and len(s["crafting_queue"]) == 5 and s["crafting_queue_total"] == 9
    s = compact.apply("observe_self", dict(r), detail=True)
    assert s["reach"] and len(s["crafting_queue"]) == 9


def test_cap_says_truncated_with_counts_and_keeps_structure():
    r = {"status": "ok", "report": {"a": 1, "rows": [["x" * 20, i] for i in range(500)]}}
    out = compact.cap(r, 1000)
    assert len(json.dumps(out, separators=(",", ":"))) <= 1000
    assert out["truncated"]["report.rows"] == 500 and out["report"]["a"] == 1


def test_errors_and_other_tools_are_untouched():
    err = {"status": "error", "reason": "bad_args", "detail": "x", "a": None}
    assert compact.apply("scan", dict(err)) == err
    other = {"status": "ok", "a": None}
    assert compact.apply("trains", dict(other)) == other


def test_compact_options_validated():
    from autopilot.tools import ArgError
    assert _compact_options("scan", {"detail": True, "limit": 5}) == (True, 5)
    for bad in ({"detail": "yes"}, {"limit": 0}, {"limit": 201}, {"limit": "3"}):
        with pytest.raises(ArgError):
            _compact_options("scan", bad)
    with pytest.raises(ArgError):
        _compact_options("research", {"limit": 3})


async def test_detail_and_limit_reach_the_tool_result(tools, fake_game, live_run):
    r = await tools.call("scan", {"radius": 5, "limit": 2, "detail": True})
    assert r["status"] == "ok"
    r = await tools.call("research", {"detail": "x"})
    assert r["reason"] == "bad_args"


async def test_under_attack_notice_is_not_repeated_in_a_streak(tools, fake_game, live_run):
    fake_game.game_events = [{"event": "attacked", "name": "stone-furnace", "tick": 5,
                              "position": {"x": 1, "y": 1}, "cause": "small-biter"}]
    r1 = await tools.call("observe_self")
    r2 = await tools.call("observe_self")
    if "under_attack" in r1:
        assert "notice" in r1["under_attack"] and "notice" not in r2["under_attack"]


# ------------------------------------------------------------------ notes and the handoff text

def test_handoff_notice_asks_for_a_short_notebook():
    from autopilot import launcher
    assert "short" in launcher.HANDOFF_NOTICE and "3 KB" in launcher.HANDOFF_NOTICE


def test_bottlenecks_default_is_the_six_largest_gaps():
    r = {"status": "ok", "entries": [{"kind": "machine", "gap_s": 20 - i, "name": f"m{i}"}
                                     for i in range(12)], "entries_total": 15}
    out = compact.apply("bottlenecks", json.loads(json.dumps(r)))
    assert [e["name"] for e in out["entries"]] == [f"m{i}" for i in range(6)]
    assert out["entries_total"] == 15
    assert len(compact.apply("bottlenecks", json.loads(json.dumps(r)), True)["entries"]) == 12


def test_calc_rates_default_keeps_totals_and_the_biggest_recipes_and_items():
    r = {"status": "ok", "targets": {"x": 1}, "raw_per_s": {"iron-ore": 9}, "power": {"kw": 5},
         "recipes": [{"recipe": f"r{i}", "machine": "am", "machines": i, "machines_ceil": i,
                      "inserters": {"in": 1}} for i in range(10)],
         "items": {f"i{i}": {"per_s": i, "belts": 0.1, "lanes": "one lane"} for i in range(9)},
         "notes": ["a"], "pollution_per_min": {"a": 1}, "inserter": {"name": "inserter"}}
    out = compact.apply("calc_rates", json.loads(json.dumps(r)))
    assert [g["recipe"] for g in out["recipes"]] == ["r9", "r8", "r7", "r6", "r5", "r4"]
    assert all("inserters" not in g for g in out["recipes"]) and out["recipes_cut"] == 4
    assert set(out["items"]) == {f"i{i}" for i in range(3, 9)} and out["items_cut"] == 3
    assert "lanes" not in out["items"]["i8"] and out["raw_per_s"] and out["power"]
    assert "notes" not in out and "inserter" not in out
    full = compact.apply("calc_rates", json.loads(json.dumps(r)), True)
    assert len(full["recipes"]) == 10 and full["notes"] == ["a"]
