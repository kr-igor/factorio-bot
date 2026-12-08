"""actions/wait.lua against the fake world: time passes, the character does nothing, the condition
is checked every tick; interrupts and refusals as for every action."""
import pytest


def furnace(rt, unit=600, **spec):
    return rt.add_entity(name="stone-furnace", type="furnace", x=3, y=0, unit_number=unit,
                         **spec)


def start(rt, cid="w1", **args):
    r = rt.act(cid, "wait", args)
    assert r.get("ok") is not False, r
    return r


def refused(rt, **args):
    tick = rt.game.tick
    r = rt.act("bad", "wait", args)
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert rt.game.tick == tick
    return r["detail"]


def writes(rt):
    w = rt.character.writes
    return (w.walking, w.mining)


# ------------------------------------------------------------------ ticks

def test_ticks_exactly_and_nothing_set_on_the_character(rt):
    before = writes(rt)
    start(rt, ticks=120)
    assert rt.game.tick_paused is False
    assert rt.run_ticks(500) == 120
    s = rt.status("w1")
    assert s["status"] == "finished" and s.get("reason") is None, s
    r = s["report"]
    assert r["waited"] == 120 and r["ticks"] == 120 and r["condition_met"] is True
    assert r["wait_ticks"] == 120
    assert rt.game.tick_paused is True
    assert writes(rt) == before  # no walking / mining state written


def test_one_tick(rt):
    start(rt, ticks=1)
    assert rt.run_ticks(10) == 1
    assert rt.status("w1")["report"]["waited"] == 1


@pytest.mark.parametrize("args,says", [
    ({}, "ticks"),
    ({"ticks": 0}, "1 to 36000"),
    ({"ticks": 36001}, "1 to 36000"),
    ({"ticks": 1.5}, "integer"),
    ({"ticks": "60"}, "integer"),
    ({"ticks": 60, "until": {"item_count": {"name": "wood", "count": 1}}}, "not both"),
    ({"ticks": 60, "max_ticks": 100}, "max_ticks goes with until"),
    ({"until": {}}, "exactly one"),
    ({"until": {"item_count": {"name": "wood", "count": 1},
                "research_done": True}}, "exactly one"),
    ({"until": {"sunrise": True}}, "exactly one"),
    ({"until": "soon"}, "one condition"),
    ({"until": {"item_count": {"name": "no-such-item", "count": 1}}}, "known item"),
    ({"until": {"item_count": {"name": "wood", "count": 0}}}, "positive integer"),
    ({"until": {"item_count": {"name": "wood", "count": 1}}, "max_ticks": 0}, "max_ticks"),
    ({"until": {"item_count": {"name": "wood", "count": 1}}, "max_ticks": 36001}, "max_ticks"),
    ({"until": {"research_done": True}}, "nothing is being researched"),
    ({"until": {"research_done": "no-such-tech"}}, "unknown technology"),
    ({"until": {"research_done": 5}}, "technology name"),
    ({"until": {"entity_output": {"unit_number": 999, "item": "iron-plate", "count": 1}}},
     "no entity with unit_number 999"),
    ({"until": {"entity_status": {"unit_number": -1, "status": "working"}}}, "positive integer"),
])
def test_bad_args_change_nothing(rt, args, says):
    assert says in refused(rt, **args)
    assert rt.game.tick_paused is True  # (ap_start paused it; a refusal never unpauses)


def test_entity_refusals(rt):
    furnace(rt, status=59)
    rt.add_entity(name="burner-mining-drill", type="mining-drill", x=-3, y=0, unit_number=601,
                  status=59)
    rt.add_entity(name="wooden-chest", type="container", x=0, y=3, unit_number=602,
                  force={"name": "enemy"})
    d = refused(rt, **{"until": {"entity_output": {"unit_number": 600, "item": "nope",
                                                   "count": 1}}})
    assert "known item" in d
    d = refused(rt, **{"until": {"entity_output": {"unit_number": 601, "item": "iron-ore",
                                                   "count": 1}}})
    assert "no output" in d and "drops its ore" in d
    d = refused(rt, **{"until": {"entity_status": {"unit_number": 600, "status": "sleeping"}}})
    assert "working" in d and "no_fuel" in d
    d = refused(rt, **{"until": {"entity_output": {"unit_number": 602, "item": "wood",
                                                   "count": 1}}})
    assert "not one of your buildings" in d


# ------------------------------------------------------------------ conditions

def test_entity_output_met_after_some_ticks(rt):
    f = furnace(rt)
    start(rt, **{"until": {"entity_output": {"unit_number": 600, "item": "iron-plate",
                                             "count": 3}}})
    assert rt.run_ticks(50) == 50
    s = rt.status("w1")
    assert s["status"] == "running" and s["report"]["value"] == 0
    assert s["report"]["condition_met"] is False
    f.inventories[3]["items"]["iron-plate"] = 3  # the furnace smelted them
    assert rt.run_ticks(50) == 1
    s = rt.status("w1")
    assert s["status"] == "finished" and s.get("reason") is None
    r = s["report"]
    assert r["condition_met"] is True and r["value"] == 3 and r["waited"] == 51
    assert r["until"] == {"entity_output": {"unit_number": 600, "item": "iron-plate", "count": 3}}
    assert r["max_ticks"] == 36000


def test_already_met_finishes_at_once(rt):
    rt.character.inventory["items"]["wood"] = 10
    tick = rt.game.tick
    start(rt, **{"until": {"item_count": {"name": "wood", "count": 5}}})
    s = rt.status("w1")
    assert s["status"] == "finished" and s["report"]["waited"] == 0
    assert s["report"]["ticks"] == 0 and s["report"]["value"] == 10
    assert rt.game.tick == tick and rt.game.tick_paused is True


def test_max_ticks_finishes_without_the_condition(rt):
    start(rt, **{"until": {"item_count": {"name": "wood", "count": 5}}, "max_ticks": 30})
    assert rt.run_ticks(100) == 30
    s = rt.status("w1")
    assert (s["status"], s["reason"]) == ("finished", "max_ticks")
    assert s["report"]["condition_met"] is False and s["report"]["value"] == 0
    assert s["report"]["waited"] == 30


def test_item_count_counts_the_character_inventory(rt):
    start(rt, **{"until": {"item_count": {"name": "iron-gear-wheel", "count": 2}}})
    rt.run_ticks(5)
    rt.character.inventory["items"]["iron-gear-wheel"] = 2
    rt.run_ticks(5)
    s = rt.status("w1")
    assert s["status"] == "finished" and s["report"]["value"] == 2


def test_entity_status(rt):
    f = furnace(rt, status=59)  # no_fuel
    start(rt, **{"until": {"entity_status": {"unit_number": 600, "status": "working"}}})
    rt.run_ticks(3)
    assert rt.status("w1")["report"]["value"] == "no_fuel"
    f.status = 1
    rt.run_ticks(3)
    s = rt.status("w1")
    assert s["status"] == "finished" and s["report"]["value"] == "working"


def test_entity_gone_is_blocked(rt):
    f = furnace(rt)
    start(rt, **{"until": {"entity_output": {"unit_number": 600, "item": "iron-plate",
                                             "count": 3}}})
    rt.run_ticks(3)
    f.valid = False
    rt.run_ticks(3)
    s = rt.status("w1")
    assert (s["status"], s["reason"]) == ("blocked", "entity_gone")
    assert rt.game.tick_paused is True


def test_research_done_current_and_named(rt):
    for t in ("electronics", "steam-power", "automation-science-pack"):
        rt.world.technologies[t].researched = True
    rt.world.queue = rt.lua.table_from(["automation"])
    rt.world.research_progress = 0.4
    start(rt, **{"until": {"research_done": True}})
    rt.run_ticks(2)
    assert rt.status("w1")["report"]["value"] == 0.4
    rt.world.technologies["automation"].researched = True
    rt.run_ticks(2)
    s = rt.status("w1")
    assert s["status"] == "finished" and s["report"]["value"] == "researched"
    # a named technology already researched: at once
    start(rt, "w2", **{"until": {"research_done": "automation"}})
    s = rt.status("w2")
    assert s["status"] == "finished" and s["report"]["waited"] == 0


# ------------------------------------------------------------------ interrupts

def test_take_back_interrupts(rt):
    start(rt, ticks=600)
    rt.run_ticks(10)
    rt.m.press("autopilot-move-up")
    s = rt.status("w1")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert s["report"]["waited"] == 10 and s["report"]["condition_met"] is False


def test_damage_interrupts(rt):
    start(rt, ticks=600)
    rt.run_ticks(5)
    rt.damage_character()
    s = rt.status("w1")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged")
    assert rt.game.tick_paused is True


def test_yield_and_continue_keep_counting(rt):
    start(rt, ticks=100)
    rt.run_ticks(40)
    rt.invoke("ap_yield", {"command_id": "w1"})
    assert rt.run_ticks(10) == 0  # paused while yielded
    rt.invoke("ap_continue", {"command_id": "w1"})
    assert rt.run_ticks(200) == 60
    s = rt.status("w1")
    assert s["status"] == "finished" and s["report"]["waited"] == 100


def test_run_ended_interrupts(rt):
    start(rt, ticks=600)
    rt.run_ticks(5)
    rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "claude_finished"})
    s = rt.status("w1")
    assert (s["status"], s["reason"]) == ("interrupted", "run_ended")
