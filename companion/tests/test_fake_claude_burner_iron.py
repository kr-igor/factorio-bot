"""End to end with a scripted "Claude": the daemon launches fake_claude.py, which plays a
plausible burner-iron opening against FakeGame through the real MCP server (scan, walk, mine,
craft, build_plan, insert, wait, entity, production, finish). Checks the run's timeline records
every call, in order, with its why."""
import asyncio
import time

from autopilot.runs import Run
from autopilot.tools import ACTION_TOOLS

OBJECTIVE = ("Automate iron plate smelting with burner drills: at least 2 burner drills on iron "
             "ore feeding stone furnaces, all fuelled, producing iron plates.")


def ref(i: int, path: str) -> dict:
    return {"$ref": f"{i}.{path}"}


def act(tool: str, why: str, **args) -> dict:
    return {"call": tool, "args": {**args, "why": why}}


def look(tool: str, **args) -> dict:
    return {"call": tool, "args": args}


# Indexes below are positions in this list (fake_claude counts calls only; there are no sleeps).
BUILD = 13
STEPS = [
    look("observe_self"),                                                          # 0
    look("scan", radius=32),                                                       # 1
    look("notes_write", text="Plan: wood, stone, coal, iron ore; 2 drills -> 2 furnaces."),
    act("walk_to", "go beside the nearest tree to chop it for fuel", x=5, y=2),    # 3
    act("mine", "chop the tree for wood to burn", x=6, y=2, name="tree-01"),       # 4
    act("walk_to", "go beside the big rock for stone", x=-9, y=4),                 # 5
    act("mine", "mine the rock for stone for a furnace", x=-10, y=4, name="big-rock"),
    act("walk_to", "go to the coal patch for fuel", x=10, y=14),                   # 7
    act("mine", "mine coal to fuel the drills and furnaces", x=10, y=15, name="coal",
        count=20),                                                                 # 8
    act("walk_to", "go to the iron patch where the block goes", x=20, y=2),        # 9
    act("mine", "iron ore for the plates the second drill needs", x=20, y=1,
        name="iron-ore", count=10),                                                # 10
    act("craft", "a furnace for the second drill's output", recipe="stone-furnace", count=1),
    act("craft", "a second burner drill for the block", recipe="burner-mining-drill",
        count=1),                                                                  # 12
    act("build_plan", "two drills on iron facing north into two furnaces", entities=[
        {"name": "burner-mining-drill", "x": 20, "y": 0, "direction": "north"},
        {"name": "burner-mining-drill", "x": 22, "y": 0, "direction": "north"},
        {"name": "stone-furnace", "x": 20, "y": -2},
        {"name": "stone-furnace", "x": 22, "y": -2}]),                             # 13
    act("insert", "fuel the first drill", unit_number=ref(BUILD, "report.built.0.unit_number"),
        item="coal", count=5),
    act("insert", "fuel the second drill",
        unit_number=ref(BUILD, "report.built.1.unit_number"), item="coal", count=5),
    act("insert", "fuel the first furnace",
        unit_number=ref(BUILD, "report.built.2.unit_number"), item="coal", count=5),
    act("insert", "fuel the second furnace",
        unit_number=ref(BUILD, "report.built.3.unit_number"), item="coal", count=5),
    act("wait", "let the first furnace smelt a few plates", until={"entity_output": {
        "unit_number": ref(BUILD, "report.built.2.unit_number"), "item": "iron-plate",
        "count": 5}}, max_ticks=3600),                                             # 18
    look("entity", unit_number=ref(BUILD, "report.built.0.unit_number")),          # 19
    act("wait", "run the block a game minute before checking production", ticks=3600),
    look("production", items=["iron-plate"], seconds=60),                          # 21
    look("notes_write", text="Block at (20, 0) built and fuelled; plates confirmed."),
]


async def test_scripted_burner_iron_run_is_recorded_call_by_call(daemon, fake_game,
                                                                 fake_claude, dsettings):
    fake_game.inventory = {"iron-plate": 8, "burner-mining-drill": 1, "stone-furnace": 1}
    fake_game.entities += [
        {"name": "coal", "type": "resource", "position": {"x": 10, "y": 15}, "amount": 900},
        {"name": "iron-ore", "type": "resource", "position": {"x": 20, "y": 1}, "amount": 900},
    ]
    for kind, ticks in (("walk_to", 150), ("mine", 240), ("craft", 180), ("build_plan", 60),
                        ("insert", 0), ("wait", 960)):
        fake_game.set_outcome(kind, "finished", None, ticks)
    fake_game.production["iron-plate"] = (36, 0)
    fake_claude.set(steps=STEPS, result="Two burner drills feed two fuelled furnaces; 36 iron "
                                        "plates/min. OBJECTIVE COMPLETE")

    fake_game.press_take_over(OBJECTIVE)
    deadline = time.monotonic() + 30
    while fake_game.state != "idle":
        assert time.monotonic() < deadline, "the scripted run did not end"
        await daemon.step()
        await asyncio.sleep(0.02)

    run = Run.open(dsettings.runs_dir, "run-1")
    end = [e for e in run.timeline_entries() if e["kind"] == "run_end"][-1]
    assert end["reason"] == "claude_finished" and end["objective_complete"] is True

    calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
    assert [c["tool"] for c in calls] == [s["call"] for s in STEPS]
    for call, step in zip(calls, STEPS):
        assert call["result"]["status"] in ("ok", "finished"), call
        if step["call"] in ACTION_TOOLS:
            assert call["why"] == step["args"]["why"] and call["why"].strip()
            assert call["tick_after"] >= call["tick_before"]
        else:
            assert call["why"] is None
    # game time passed only in actions, and the game is not left running
    assert calls[3]["tick_after"] == calls[3]["tick_before"] + 150
    assert calls[19]["tick_after"] in (None, calls[19]["tick_before"])

    built = calls[BUILD]["result"]["report"]["built"]
    assert [b["name"] for b in built] == ["burner-mining-drill"] * 2 + ["stone-furnace"] * 2
    inserted = [a for k, a in fake_game.acts if k == "insert"]
    assert [a["unit_number"] for a in inserted] == [b["unit_number"] for b in built]
    assert calls[8]["result"]["report"]["gained"] == {"coal": 20}
    assert calls[19]["args"]["unit_number"] == built[0]["unit_number"]  # recorded resolved
    production = calls[21]["result"]["items"]["iron-plate"]
    assert production["produced_per_min"] == 36
    assert [k for k, _ in fake_game.acts] == [s["call"] for s in STEPS
                                              if s["call"] in ACTION_TOOLS]
    assert "OBJECTIVE COMPLETE" in end["last_result"]
