"""Hand-craft parity of the player-less test character (autopilot-devtools) against the real game
(2.1.25), server-only.

The game counts neither the products of the test character's hand crafts in the item production
statistics nor (therefore) its craft-item research triggers: a player's hand crafts get both, and
the game's triggers read those statistics. devtools adds the products of every finished hand
craft of the test character (intermediates included); the game's own trigger then researches the
technology. These tests go through the real `craft` action."""
import json
import time

import pytest

from test_ingame_actions import act, end_any_run, start_run, status, wait_end
from test_ingame_craft import stock, wait_crafted
from test_ingame_honesty import lua

LAB_PARTS = {"lab": 1, "iron-gear-wheel": 12, "copper-cable": 30, "electronic-circuit": 10,
             "transport-belt": 4}


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def produced(h, items):
    code = ("local s = game.forces.player.get_item_production_statistics('nauvis') "
            "local out = {} "
            f"for _, n in pairs(helpers.json_to_table('{json.dumps(sorted(items))}')) do "
            "out[n] = s.get_input_count(n) end "
            "rcon.print(helpers.table_to_json(out))")
    return json.loads(lua(h, code))


def researched(h, tech):
    return lua(h, f"rcon.print(tostring(game.forces.player.technologies['{tech}'].researched))") \
        == "true"


def dev_research(h, tech, done=True):
    r = h.rcon("dev_research", {"technology": tech, "researched": done})
    assert r["ok"] is True, r


def run_ticks(h, n):
    r = h.rcon("dev_run_ticks", {"ticks": n})
    assert r["ok"] is True, r
    deadline = time.monotonic() + 10
    while h.rcon("dev_ping")["tick"] < r["until"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def clear_lab_count(h):
    lua(h, "game.forces.player.get_item_production_statistics('nauvis')"
           ".set_input_count('lab', 0) rcon.print('ok')")


@pytest.fixture
def no_red_science(h):
    """steam-power and electronics researched, automation-science-pack not, and no lab counted
    in the statistics (the game's trigger reads the total: another test's lab would research it
    at once). As on a fresh map: the game checks a trigger technology's statistic about once a
    second (measured: a lab counted at tick 42 researched it by tick 64) only while it is waiting
    for it, and a technology un-researched by script is not waiting again until one of its
    prerequisites is researched (measured on 2.1.25: un-researched, a lab counted after it was not
    seen in 430 ticks; after electronics off and on again it was). Restores the technologies."""
    techs = ("steam-power", "electronics", "automation-science-pack")
    was = {t: researched(h, t) for t in techs}
    clear_lab_count(h)
    dev_research(h, "steam-power")
    dev_research(h, "automation-science-pack", False)
    dev_research(h, "electronics", False)
    dev_research(h, "electronics")
    run_ticks(h, 130)
    assert not researched(h, "automation-science-pack")
    yield h
    end_any_run(h)
    clear_lab_count(h)  # else un-researching it would research it again from the count
    for t in reversed(techs):
        dev_research(h, t, was[t])


def test_hand_crafted_lab_counts_and_researches_red_science(no_red_science):
    h = no_red_science
    before = produced(h, LAB_PARTS)
    assert before["lab"] == 0
    stock(h, iron_plate=36, copper_plate=15)
    start_run(h)
    h.rcon("ap_poll", {"game_events": True})  # clears the events so far
    act(h, "lab", "craft", {"recipe": "lab", "count": 1, "wait": True})
    s = wait_end(h, "lab", timeout_s=60)
    print("lab", s["report"])
    assert s["status"] == "finished", s
    assert s["report"]["crafted"] == 1
    # The runner paused the game when the craft finished; the game checks the trigger about once
    # a second, so let it run as Claude's next action would.
    run_ticks(h, 130)
    after = produced(h, LAB_PARTS)
    print("produced", before, after)
    assert {k: after[k] - before[k] for k in LAB_PARTS} == LAB_PARTS
    assert researched(h, "automation-science-pack")
    r = h.rcon("ap_poll", {"game_events": True})
    events = [(e["event"], e.get("technology")) for e in r.get("game_events") or []]
    print("events", r.get("game_events"))
    assert ("research_finished", "automation-science-pack") in events
    # the red science recipe is open to the force now (assemblers can make it)
    assert lua(h, "rcon.print(tostring(game.forces.player.recipes"
                  "['automation-science-pack'].enabled))") == "true"


def test_cancelled_crafts_are_not_counted(h):
    """Take back mid-craft: the command's crafts left are cancelled (the game gives the plates
    back); only the gears that finished are in the statistics."""
    before = produced(h, ["iron-gear-wheel"])["iron-gear-wheel"]
    stock(h, iron_plate=20)
    start_run(h)
    act(h, "g", "craft", {"recipe": "iron-gear-wheel", "count": 10, "wait": True})
    wait_crafted(h, "g", 3)
    h.rcon("dev_press_input", {})
    s = status(h, "g")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    crafted = s["report"]["crafted"]
    print("gears", s["report"])
    assert 3 <= crafted < 10
    run_ticks(h, 3)
    assert produced(h, ["iron-gear-wheel"])["iron-gear-wheel"] - before == crafted
