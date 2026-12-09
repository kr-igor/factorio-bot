"""actions/craft.lua and honesty's crafting checks against the fake world: refusals change
nothing, the game's queue does the crafting at real speed, intermediates are queued by the game
and reported, interrupts cancel only this command's crafts, and items are conserved."""
import pytest


def craft(rt, cid="c1", **args):
    """The blocking form (wait true) unless the test says otherwise."""
    args.setdefault("wait", True)
    return rt.act(cid, "craft", args)


def bg(rt, cid="b1", **args):
    """A background craft: queued, and the command finishes at once."""
    return rt.act(cid, "craft", args)


def give(rt, **items):
    for name, n in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": name.replace("_", "-"),
                                                         "count": n}))


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def inv(rt):
    items = rt.character.inventory["items"]
    return {k: int(v) for k, v in items.items()}


def queue(rt):
    q = rt.character.crafting_queue
    if q is None:
        return []
    return [(q[i].recipe, q[i].count, q[i].prerequisite) for i in range(1, len(q) + 1)]


def run_to_end(rt, cid="c1", limit=5000):
    rt.run_ticks(limit)
    return rt.status(cid)


# ------------------------------------------------------------------ finishing at real speed

def test_five_gears_take_150_ticks(rt):
    give(rt, iron_plate=12)
    assert craft(rt, recipe="iron-gear-wheel", count=5)["ok"] is True
    assert rt.game.tick_paused is False
    rt.run_ticks(140)
    s = rt.status("c1")
    assert s["status"] == "running" and count(rt, "iron-gear-wheel") == 4
    assert s["report"]["crafted"] == 4
    s = run_to_end(rt)
    assert s["status"] == "finished" and rt.game.tick_paused is True
    # 2.1.25: a craft's product arrives the tick after its progress reaches 1 (31 ticks for a
    # 0.5 s craft), and the command sees the empty queue one tick later
    assert s["report"]["ticks"] == 5 * 31 + 1
    r = s["report"]
    assert r["crafted"] == 5 and r["produced"] == {"iron-gear-wheel": 5}
    assert r["queued"] == [{"recipe": "iron-gear-wheel", "count": 5, "prerequisite": False}]
    assert inv(rt) == {"iron-plate": 2, "iron-gear-wheel": 5}
    assert queue(rt) == []


def test_crafting_speed_is_the_characters(rt):
    rt.character.character_crafting_speed_modifier = 1
    give(rt, iron_plate=10)
    craft(rt, recipe="iron-gear-wheel", count=5)
    s = run_to_end(rt)
    assert s["status"] == "finished" and s["report"]["ticks"] == 5 * 16 + 1


def test_burner_drill_queues_its_intermediates_and_finishes_with_the_drill(rt):
    give(rt, iron_plate=9, stone=5)
    craft(rt, recipe="burner-mining-drill", count=1)
    assert queue(rt) == [("iron-gear-wheel", 3, True), ("stone-furnace", 1, True),
                         ("burner-mining-drill", 1, False)]
    assert inv(rt) == {}  # the game took everything at once
    s = rt.status("c1")
    assert s["report"]["queued"] == [
        {"recipe": "iron-gear-wheel", "count": 3, "prerequisite": True},
        {"recipe": "stone-furnace", "count": 1, "prerequisite": True},
        {"recipe": "burner-mining-drill", "count": 1, "prerequisite": False}]
    assert s["report"]["crafted"] == 0
    rt.run_ticks(150)  # intermediates done, the drill not yet
    assert rt.status("c1")["status"] == "running" and inv(rt) == {}
    s = run_to_end(rt)
    assert s["status"] == "finished"
    assert s["report"]["ticks"] == 3 * 31 + 31 + 121 + 1  # 3 x 0.5 + 0.5 + 2 s, +1 per craft
    assert inv(rt) == {"burner-mining-drill": 1}
    assert s["report"]["crafted"] == 1


def test_wooden_chest_and_a_two_per_craft_recipe(rt):
    give(rt, wood=4, copper_plate=2)
    craft(rt, "a", recipe="wooden-chest", count=2)
    assert run_to_end(rt, "a")["status"] == "finished"
    craft(rt, "b", recipe="copper-cable", count=2)
    s = run_to_end(rt, "b")
    assert s["report"]["crafted"] == 2 and s["report"]["produced"] == {"copper-cable": 4}
    assert inv(rt) == {"wooden-chest": 2, "copper-cable": 4}


# ------------------------------------------------------------------ refusals change nothing

@pytest.mark.parametrize("args", [{}, {"recipe": "iron-gear-wheel"}, {"count": 1},
                                  {"recipe": "", "count": 1},
                                  {"recipe": "iron-gear-wheel", "count": 0},
                                  {"recipe": "iron-gear-wheel", "count": -2},
                                  {"recipe": "iron-gear-wheel", "count": 1.5},
                                  {"recipe": "iron-gear-wheel", "count": "2"},
                                  {"recipe": 7, "count": 1},
                                  {"recipe": "no-such-thing", "count": 1}])
def test_bad_args(rt, args):
    give(rt, iron_plate=10)
    out = rt.act("c1", "craft", args)
    assert out["error"] == "bad_args", out
    assert rt.game.tick_paused is True and inv(rt) == {"iron-plate": 10} and queue(rt) == []
    assert len(rt.character.begin_calls) == 0


@pytest.mark.parametrize("wait", ["yes", 1, 0])
def test_wait_must_be_a_boolean(rt, wait):
    give(rt, iron_plate=10)
    out = rt.act("c1", "craft", {"recipe": "iron-gear-wheel", "count": 1, "wait": wait})
    assert out["error"] == "bad_args", out
    assert rt.game.tick_paused is True and inv(rt) == {"iron-plate": 10} and queue(rt) == []
    assert len(rt.character.begin_calls) == 0


@pytest.mark.parametrize("recipe,why", [("assembling-machine-1", "research"),
                                        ("iron-plate", "by hand")])
def test_recipe_unavailable(rt, recipe, why):
    give(rt, iron_plate=20, iron_gear_wheel=10, iron_ore=5)
    before = inv(rt)
    assert craft(rt, recipe=recipe, count=1)["ok"] is True
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "recipe_unavailable")
    assert why in s["report"]["detail"]
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0
    assert inv(rt) == before and queue(rt) == [] and len(rt.character.begin_calls) == 0


def test_missing_ingredients_lists_what_is_short(rt):
    give(rt, iron_plate=5)
    craft(rt, recipe="burner-mining-drill", count=1)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "missing_ingredients")
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 4},
                                      {"name": "stone", "count": 5}]
    assert s["report"]["craftable"] == 0 and s["report"]["crafted"] == 0
    assert inv(rt) == {"iron-plate": 5} and queue(rt) == []
    assert len(rt.character.begin_calls) == 0 and rt.game.tick_paused is True


def test_missing_counts_what_the_inventory_already_holds(rt):
    give(rt, iron_plate=3, iron_gear_wheel=2, stone_furnace=1)
    craft(rt, recipe="burner-mining-drill", count=2)
    s = rt.status("c1")
    # 2 drills: 6 gears (2 held, 4 x 2 plates), 6 plates, 2 furnaces (1 held, 5 stone)
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 11},
                                      {"name": "stone", "count": 5}]
    assert s["report"]["craftable"] == 0


def test_some_but_not_enough_is_refused_whole(rt):
    give(rt, iron_plate=7)
    craft(rt, recipe="iron-gear-wheel", count=5)
    s = rt.status("c1")
    assert s["reason"] == "missing_ingredients" and s["report"]["craftable"] == 3
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 3}]
    assert inv(rt) == {"iron-plate": 7}


# ------------------------------------------------------------------ interrupts cancel our crafts

def test_take_back_mid_craft_cancels_and_returns_ingredients(rt):
    give(rt, iron_plate=20)
    craft(rt, recipe="iron-gear-wheel", count=10)
    rt.run_ticks(100)  # 3 done, the 4th in progress
    rt.run_mod.request_take_back()
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert s["report"]["crafted"] == 3 and s["report"]["cancelled"] == 7
    assert s["report"]["produced"] == {"iron-gear-wheel": 3}
    assert queue(rt) == []
    assert inv(rt) == {"iron-plate": 14, "iron-gear-wheel": 3}  # conserved


def test_cancel_of_a_drill_mid_intermediates_gives_everything_back(rt):
    give(rt, iron_plate=9, stone=5)
    craft(rt, recipe="burner-mining-drill", count=1)
    rt.run_ticks(50)  # one gear done (held for the drill), the next in progress
    s = rt.invoke("ap_cancel", {"command_id": "c1"})
    assert (s["status"], s["reason"]) == ("interrupted", "cancelled")
    assert s["report"]["crafted"] == 0 and s["report"]["cancelled"] == 1
    assert queue(rt) == []
    i = inv(rt)
    assert i.get("iron-plate", 0) + 2 * i.get("iron-gear-wheel", 0) == 9
    assert i.get("stone", 0) + 5 * i.get("stone-furnace", 0) == 5


def test_run_ended_and_died_cancel(rt):
    give(rt, iron_plate=4)
    craft(rt, recipe="iron-gear-wheel", count=2)
    rt.run_ticks(5)
    assert rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "claude_finished"})["ok"]
    s = rt.status("c1")
    assert s["reason"] == "run_ended" and queue(rt) == [] and inv(rt) == {"iron-plate": 4}


def test_died_mid_craft_reports_and_does_not_fail(rt):
    give(rt, iron_plate=4)
    craft(rt, recipe="iron-gear-wheel", count=2)
    rt.run_ticks(5)
    rt.kill_character()
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "died")


def test_yield_continue_and_superseded(rt):
    give(rt, iron_plate=12)
    craft(rt, recipe="iron-gear-wheel", count=2)
    rt.run_ticks(40)
    s = rt.invoke("ap_yield", {"command_id": "c1"})
    assert s["status"] == "yielded" and rt.run_ticks(10) == 0  # paused: no crafting
    assert queue(rt) == [("iron-gear-wheel", 1, False)]
    rt.invoke("ap_continue", {"command_id": "c1"})
    s = run_to_end(rt)
    assert s["status"] == "finished" and s["report"]["ticks"] == 2 * 31 + 1
    craft(rt, "c2", recipe="iron-gear-wheel", count=3)
    rt.run_ticks(10)
    rt.invoke("ap_yield", {"command_id": "c2"})
    craft(rt, "c3", recipe="iron-gear-wheel", count=1)  # supersedes c2: its crafts are cancelled
    s = rt.status("c2")
    assert s["reason"] == "superseded" and s["report"]["cancelled"] == 3
    assert queue(rt) == [("iron-gear-wheel", 1, False)]
    assert run_to_end(rt, "c3")["status"] == "finished"
    assert inv(rt) == {"iron-plate": 6, "iron-gear-wheel": 3}


# ------------------------------------------------------------------ a queue that was not empty

def test_crafts_queued_before_go_first_and_are_left_alone(rt):
    give(rt, iron_plate=4, wood=2)
    rt.character.begin_crafting(rt.lua.table_from({"recipe": "iron-gear-wheel", "count": 2}))
    craft(rt, recipe="wooden-chest", count=1)
    s = rt.status("c1")
    assert s["report"]["queued_before"] == 2
    assert s["report"]["queued"] == [{"recipe": "wooden-chest", "count": 1,
                                      "prerequisite": False}]
    rt.run_ticks(45)  # the player's first gear done, ours not started
    rt.invoke("ap_cancel", {"command_id": "c1"})
    assert queue(rt) == [("iron-gear-wheel", 1, False)]
    assert inv(rt) == {"iron-gear-wheel": 1, "wood": 2}


def test_merged_into_a_queued_entry_of_the_same_recipe(rt):
    give(rt, iron_plate=10)
    rt.character.begin_crafting(rt.lua.table_from({"recipe": "iron-gear-wheel", "count": 2}))
    craft(rt, recipe="iron-gear-wheel", count=3)
    assert queue(rt) == [("iron-gear-wheel", 5, False)]
    s = rt.status("c1")
    assert s["report"]["queued"] == [{"recipe": "iron-gear-wheel", "count": 3,
                                      "prerequisite": False}]
    rt.run_ticks(100)  # 3 done: 2 of them were the player's
    s = rt.invoke("ap_cancel", {"command_id": "c1"})
    assert s["report"]["crafted"] == 1 and s["report"]["cancelled"] == 2
    assert queue(rt) == []
    assert inv(rt) == {"iron-plate": 4, "iron-gear-wheel": 3}


def test_full_inventory_blocks_and_cancels(rt):
    give(rt, iron_plate=4)
    craft(rt, recipe="iron-gear-wheel", count=2)
    rt.character.inventory.capacity = 0  # the inventory filled up meanwhile
    rt.run_ticks(400)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full")
    assert s["report"]["crafted"] == 0 and queue(rt) == []
    rt.character.inventory.capacity = None
    assert inv(rt) == {"iron-plate": 4}


# ------------------------------------------------------------------ honesty helpers

def test_recipe_available(rt):
    hon = rt.lua.globals().require("scripts.honesty")
    c = rt.character
    r, err = hon.recipe_available(c, "iron-gear-wheel")
    assert r.name == "iron-gear-wheel" and err is None
    r, err = hon.recipe_available(c, "nope")
    assert r is None and err.error == "bad_args"
    r, err = hon.recipe_available(c, "assembling-machine-1")
    assert err.error == "recipe_unavailable"
    r, err = hon.recipe_available(c, "iron-plate")
    assert err.error == "recipe_unavailable" and "smelting" in err.detail
    rt.lua.globals().world.recipes["iron-gear-wheel"].prototype.hidden_from_player_crafting = True
    r, err = hon.recipe_available(c, "iron-gear-wheel")
    assert err.error == "recipe_unavailable"


# ------------------------------------------------------------------ background crafting (wait false)

def drive(rt, max_ticks=3000):
    """Run the game, answering each path request with a straight path to its goal."""
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break


def events(s, name):
    return [e for e in s["events"] if e["event"] == name]


def test_background_craft_queues_and_returns_at_once(rt):
    give(rt, iron_plate=20)
    assert bg(rt, recipe="iron-gear-wheel", count=10)["ok"] is True
    s = rt.status("b1")
    assert s["status"] == "finished" and s.get("reason") is None
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0  # no game time
    r = s["report"]
    assert r["ticks"] == 0 and r["wait"] is False
    assert r["queued"] == [{"recipe": "iron-gear-wheel", "count": 10, "prerequisite": False}]
    assert r["queued_before"] == 0 and r["queue_position"] == 1
    assert r["eta_ticks"] == 10 * 31
    assert "crafted" not in r
    assert queue(rt) == [("iron-gear-wheel", 10, False)]
    assert inv(rt) == {}  # the game took the ingredients


def test_background_eta_counts_the_crafts_ahead_and_the_speed(rt):
    give(rt, iron_plate=10, wood=4)
    bg(rt, "a", recipe="iron-gear-wheel", count=2)
    rt.character.character_crafting_speed_modifier = 1
    bg(rt, "b", recipe="wooden-chest", count=2)
    r = rt.status("b")["report"]
    assert r["queued_before"] == 2 and r["queue_position"] == 2
    assert r["eta_ticks"] == 4 * 16
    give(rt, wood=2)
    bg(rt, "d", recipe="wooden-chest", count=1)  # merged into the last entry
    r = rt.status("d")["report"]
    assert r["queue_position"] == 2 and r["queued_before"] == 4 and r["eta_ticks"] == 5 * 16


def test_background_crafts_go_on_while_walking(rt):
    give(rt, iron_plate=20)
    bg(rt, recipe="iron-gear-wheel", count=10)
    rt.act("w", "walk_to", {"x": 60, "y": 0})
    drive(rt)
    s = rt.status("w")
    assert s["status"] == "finished"
    walked = s["report"]["ticks"]
    assert walked > 10 * 31
    assert inv(rt) == {"iron-gear-wheel": 10} and queue(rt) == []
    (ev,) = events(s, "craft_finished")  # one event per recipe, the count added up
    assert ev["recipe"] == "iron-gear-wheel" and ev["count"] == 10


def test_background_crafts_go_on_while_mining_and_are_never_cancelled(rt):
    give(rt, iron_plate=20)
    bg(rt, recipe="iron-gear-wheel", count=10)
    rt.add_tree(2, 0)
    rt.act("m", "mine", {"x": 2, "y": 0, "name": "tree-01"})
    rt.run_ticks(200)
    s = rt.status("m")
    assert s["status"] == "finished"
    gears = count(rt, "iron-gear-wheel")
    assert gears >= 1 and s["report"]["ticks"] >= 31 * gears
    assert queue(rt) == [("iron-gear-wheel", 10 - gears, False)]  # mine's end left them queued
    assert len(rt.character.cancel_calls) == 0
    rt.act("w", "wait", {"until": {"queue_empty": True}})
    rt.run_ticks(1000)
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["condition_met"] is True
    assert inv(rt) == {"iron-gear-wheel": 10, "wood": 4}


def test_background_crafts_go_on_while_building(rt):
    give(rt, iron_plate=20, transport_belt=5)
    bg(rt, recipe="iron-gear-wheel", count=3)
    rt.act("L", "place_line", {"item": "transport-belt", "from": {"x": 2, "y": 3},
                               "to": {"x": 6, "y": 3}})
    rt.run_ticks(40)
    s = rt.status("L")
    assert s["status"] == "finished" and len(s["report"]["placed"]) == 5
    assert queue(rt) != [] and events(s, "craft_finished") == []  # building is quicker
    rt.act("w", "wait", {"until": {"crafted": {"recipe": "iron-gear-wheel"}}})
    rt.run_ticks(200)
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["condition_met"] is True
    assert count(rt, "iron-gear-wheel") == 3


def test_take_back_and_run_end_leave_the_background_queue(rt):
    give(rt, iron_plate=20)
    bg(rt, recipe="iron-gear-wheel", count=10)
    rt.act("w", "wait", {"ticks": 100})
    rt.run_ticks(50)
    rt.run_mod.request_take_back()
    assert rt.status("w")["reason"] == "take_back"
    assert queue(rt) == [("iron-gear-wheel", 9, False)]  # the player's queue now
    assert len(rt.character.cancel_calls) == 0


def test_run_end_leaves_the_background_queue(rt):
    give(rt, iron_plate=4)
    bg(rt, recipe="iron-gear-wheel", count=2)
    assert rt.invoke("ap_end", {"run_id": rt.run_id, "reason": "claude_finished"})["ok"]
    assert queue(rt) == [("iron-gear-wheel", 2, False)] and len(rt.character.cancel_calls) == 0


def test_a_new_command_does_not_cancel_a_background_craft(rt):
    give(rt, iron_plate=20)
    bg(rt, "a", recipe="iron-gear-wheel", count=3)
    rt.act("w", "wait", {"ticks": 100})
    rt.run_ticks(40)
    rt.invoke("ap_yield", {"command_id": "w"})
    give(rt, wood=2)
    bg(rt, "b", recipe="wooden-chest", count=1)  # supersedes the yielded wait
    assert rt.status("w")["reason"] == "superseded"
    assert queue(rt) == [("iron-gear-wheel", 2, False), ("wooden-chest", 1, False)]
    assert len(rt.character.cancel_calls) == 0


def test_wait_crafted_with_count_and_item(rt):
    give(rt, copper_plate=10)
    bg(rt, recipe="copper-cable", count=10)
    rt.act("w", "wait", {"until": {"crafted": {"item": "copper-cable", "count": 6}}})
    rt.run_ticks(1000)
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["value"] == 6
    assert count(rt, "copper-cable") == 6 and s["report"]["ticks"] <= 3 * 31 + 2
    rt.act("w2", "wait", {"until": {"crafted": {"recipe": "copper-cable", "count": 2}}})
    rt.run_ticks(1000)
    s = rt.status("w2")
    assert s["report"]["condition_met"] is True and s["report"]["value"] == 2
    assert count(rt, "copper-cable") == 10


def test_wait_crafted_met_at_once_when_nothing_is_queued(rt):
    out = rt.act("w", "wait", {"until": {"crafted": {"recipe": "iron-gear-wheel"}}})
    assert out["ok"] is True
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["waited"] == 0


@pytest.mark.parametrize("cond", [{"crafted": {}}, {"crafted": {"recipe": "nope"}},
                                  {"crafted": {"item": "nope"}},
                                  {"crafted": {"recipe": "iron-gear-wheel", "item": "pipe"}},
                                  {"crafted": {"recipe": "iron-gear-wheel", "count": 0}},
                                  {"crafted": {"recipe": "iron-gear-wheel", "x": 1}},
                                  {"queue_empty": False}])
def test_wait_crafting_conditions_bad_args(rt, cond):
    out = rt.act("w", "wait", {"until": cond})
    assert out["ok"] is False and out["error"] == "bad_args", out


def test_inventory_full_holds_the_queue_event_observe_and_wait(rt):
    give(rt, iron_plate=4)
    bg(rt, recipe="iron-gear-wheel", count=2)
    rt.character.inventory.capacity = 0  # the inventory filled up meanwhile
    rt.act("w", "wait", {"ticks": 100})
    rt.run_ticks(200)
    s = rt.status("w")
    assert s["status"] == "finished"
    (held,) = events(s, "crafting_held")
    assert held["reason"] == "inventory_full" and held["recipe"] == "iron-gear-wheel"
    o = rt.invoke("ap_observe_self")
    assert o["crafting_held"] == "inventory_full"
    assert queue(rt) == [("iron-gear-wheel", 2, False)]  # held, not cancelled
    rt.act("w2", "wait", {"until": {"queue_empty": True}})
    rt.run_ticks(200)
    s = rt.status("w2")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full")
    rt.character.inventory.capacity = None
    rt.act("w3", "wait", {"until": {"queue_empty": True}})
    rt.run_ticks(200)
    assert rt.status("w3")["report"]["condition_met"] is True
    assert inv(rt) == {"iron-gear-wheel": 2}
    assert "crafting_held" not in rt.invoke("ap_observe_self")


def test_observe_self_shows_the_queue_and_what_finished_since_the_last_look(rt):
    give(rt, iron_plate=9, stone=5, wood=2)
    bg(rt, "a", recipe="burner-mining-drill", count=1)
    bg(rt, "b", recipe="wooden-chest", count=1)
    o = rt.invoke("ap_observe_self")
    assert o["crafting_queue"] == [
        {"recipe": "iron-gear-wheel", "count": 3, "prerequisite": True, "progress": 0,
         "ticks_left": 93},
        {"recipe": "stone-furnace", "count": 1, "prerequisite": True, "ticks_left": 124},
        {"recipe": "burner-mining-drill", "count": 1, "ticks_left": 245},
        {"recipe": "wooden-chest", "count": 1, "ticks_left": 276}]
    assert "crafted_since_last_look" not in o
    rt.act("w", "wait", {"ticks": 250})
    rt.run_ticks(300)
    o = rt.invoke("ap_observe_self")
    assert o["crafted_since_last_look"] == {"burner-mining-drill": 1}  # main crafts only
    assert o["crafting_queue"][0]["recipe"] == "wooden-chest"
    assert 0 < o["crafting_queue"][0]["progress"] < 1
    rt.act("w2", "wait", {"ticks": 50})
    rt.run_ticks(100)
    o = rt.invoke("ap_observe_self")
    assert o["crafted_since_last_look"] == {"wooden-chest": 1}
    assert "crafted_since_last_look" not in rt.invoke("ap_observe_self")


# ------------------------------------------------------------------ craft_cancel

def cancel(rt, cid="x", **args):
    return rt.act(cid, "craft_cancel", args)


def test_cancel_count_from_the_tail_across_recipes(rt):
    give(rt, iron_plate=10, wood=6)
    bg(rt, "a", recipe="iron-gear-wheel", count=5)
    bg(rt, "b", recipe="wooden-chest", count=3)
    assert cancel(rt, count=4)["ok"] is True
    s = rt.status("x")
    assert s["status"] == "finished" and s["report"]["ticks"] == 0
    assert rt.game.tick_paused is True
    assert s["report"]["cancelled"] == {"wooden-chest": 3, "iron-gear-wheel": 1}
    assert s["report"]["returned"] == {"wood": 6, "iron-plate": 2}
    assert s["report"]["queue"] == [{"recipe": "iron-gear-wheel", "count": 4}]
    assert queue(rt) == [("iron-gear-wheel", 4, False)]


def test_cancel_one_recipe_only(rt):
    give(rt, iron_plate=10, wood=6)
    bg(rt, "a", recipe="iron-gear-wheel", count=2)
    bg(rt, "b", recipe="wooden-chest", count=3)
    give(rt, iron_plate=2)
    bg(rt, "c", recipe="iron-gear-wheel", count=1)
    cancel(rt, recipe="iron-gear-wheel", count=2)
    s = rt.status("x")
    assert s["report"]["cancelled"] == {"iron-gear-wheel": 2}
    assert queue(rt) == [("iron-gear-wheel", 1, False), ("wooden-chest", 3, False)]
    cancel(rt, "y", recipe="wooden-chest")  # all of them
    assert queue(rt) == [("iron-gear-wheel", 1, False)]
    assert inv(rt) == {"iron-plate": 10, "wood": 6}


def test_cancel_everything_mid_craft_gives_everything_back(rt):
    give(rt, iron_plate=20)
    bg(rt, recipe="iron-gear-wheel", count=10)
    rt.act("w", "wait", {"ticks": 100})
    rt.run_ticks(200)  # 3 done, the 4th in progress
    cancel(rt)
    s = rt.status("x")
    assert s["report"]["cancelled"] == {"iron-gear-wheel": 7}
    assert queue(rt) == [] and inv(rt) == {"iron-plate": 14, "iron-gear-wheel": 3}


def test_cancel_a_drill_cancels_its_intermediates(rt):
    give(rt, iron_plate=9, stone=5)
    bg(rt, recipe="burner-mining-drill", count=1)
    rt.act("w", "wait", {"ticks": 50})
    rt.run_ticks(100)
    cancel(rt, recipe="burner-mining-drill")
    assert queue(rt) == []
    i = inv(rt)
    assert i.get("iron-plate", 0) + 2 * i.get("iron-gear-wheel", 0) == 9
    assert i.get("stone", 0) + 5 * i.get("stone-furnace", 0) == 5


def test_cancel_more_than_queued_cancels_all_there_are(rt):
    give(rt, iron_plate=4)
    bg(rt, recipe="iron-gear-wheel", count=2)
    cancel(rt, count=50)
    assert rt.status("x")["report"]["cancelled"] == {"iron-gear-wheel": 2}
    assert inv(rt) == {"iron-plate": 4}


def test_cancel_nothing_queued_is_refused_without_change(rt):
    give(rt, iron_plate=4)
    bg(rt, recipe="iron-gear-wheel", count=2)
    cancel(rt, recipe="wooden-chest")
    s = rt.status("x")
    assert (s["status"], s["reason"]) == ("blocked", "not_queued")
    assert queue(rt) == [("iron-gear-wheel", 2, False)] and len(rt.character.cancel_calls) == 0


def test_cancel_does_not_cancel_intermediates_on_their_own(rt):
    give(rt, iron_plate=9, stone=5)
    bg(rt, recipe="burner-mining-drill", count=1)
    cancel(rt, recipe="iron-gear-wheel")  # only prerequisite gears are queued
    assert rt.status("x")["reason"] == "not_queued"
    assert len(queue(rt)) == 3


@pytest.mark.parametrize("args", [{"recipe": "nope"}, {"recipe": ""}, {"recipe": 3},
                                  {"count": 0}, {"count": 1.5}, {"count": "2"}])
def test_cancel_bad_args(rt, args):
    out = cancel(rt, **args)
    assert out["ok"] is False and out["error"] == "bad_args", out


def test_cancel_supersedes_a_yielded_blocking_craft_first(rt):
    give(rt, iron_plate=20)
    bg(rt, "a", recipe="iron-gear-wheel", count=2)
    craft(rt, "c", recipe="iron-gear-wheel", count=3)  # wait true, merged into a's entry
    rt.run_ticks(10)
    rt.invoke("ap_yield", {"command_id": "c"})
    cancel(rt, count=1)
    s = rt.status("c")
    assert (s["status"], s["reason"]) == ("interrupted", "superseded")
    assert s["report"]["cancelled"] == 3
    assert [e["event"] for e in s["events"]].count("interrupted") == 1
    assert rt.status("x")["report"]["cancelled"] == {"iron-gear-wheel": 1}
    assert queue(rt) == [("iron-gear-wheel", 1, False)]
    assert inv(rt) == {"iron-plate": 18}
