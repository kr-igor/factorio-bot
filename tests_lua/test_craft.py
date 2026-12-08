"""actions/craft.lua and honesty's crafting checks against the fake world: refusals change
nothing, the game's queue does the crafting at real speed, intermediates are queued by the game
and reported, interrupts cancel only this command's crafts, and items are conserved."""
import pytest


def craft(rt, cid="c1", **args):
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
