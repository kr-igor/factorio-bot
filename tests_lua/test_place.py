"""actions/place.lua against the fake world: checks in the decision's order before anything
changes, the player path (cursor -> build_from_cursor -> cursor restored exactly) when the run's
player is attached and in character view, the checked fallback (create_entity, item consumed only
after a non-nil create, ground items picked up) otherwise; both report `path`."""
import pytest

from conftest import RT


def place(rt, cid="c1", **args):
    return rt.act(cid, "place", args)


def pplace(rt, cid="c1", **args):
    """place, then let the game run: the player path builds in the command's first tick."""
    out = place(rt, cid, **args)
    rt.run_ticks(3)
    return out


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def count(rt, name):
    return rt.character.inventory.get_item_count(name)


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def entities(rt, name):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].name == name]


def controllers(rt):
    return rt.lua.globals().defines.controllers


@pytest.fixture
def player_rt(rt):
    """The run's player in character view: the player path."""
    rt.world.attach_player(rt.player, rt.character)
    return rt


def cursor(rt):
    cs = rt.player.cursor_stack
    return (cs.name, int(cs.count)) if cs.valid_for_read else None


# ------------------------------------------------------------------ fallback (no player view)

def test_fallback_builds_consumes_one_and_reports(rt):
    give(rt, "stone-furnace", 3)
    tick = rt.game.tick
    assert place(rt, item="stone-furnace", x=3.3, y=0.3)["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "finished" and rt.game.tick_paused is True and rt.game.tick == tick
    r = s["report"]
    assert r["path"] == "fallback" and "character view" in r["path_reason"]
    assert r["entity"]["name"] == "stone-furnace" and r["entity"]["position"] == {"x": 3, "y": 0}
    assert r["entity"]["direction"] == "north" and r["entity"]["unit_number"] > 0
    assert r["ticks"] == 0
    assert count(rt, "stone-furnace") == 2 and len(entities(rt, "stone-furnace")) == 1
    create = rt.world.creates[1]
    assert create.raise_built is True and create.fast_replace is False
    assert create.character is not None and create.character.unit_number == 1
    assert (create.position.x, create.position.y) == (3, 0)
    assert rt.world.built_events[1].event == "script_raised_built"


def test_fallback_without_a_player():
    """The test server: no player, the test character only."""
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "build", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    give(rt, "stone-furnace", 1)
    place(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert s["status"] == "finished", s
    assert s["report"]["path"] == "fallback" and "no player" in s["report"]["path_reason"]
    assert count(rt, "stone-furnace") == 0 and len(entities(rt, "stone-furnace")) == 1


def test_direction_is_passed_and_reported(rt):
    give(rt, "burner-mining-drill", 1)
    place(rt, item="burner-mining-drill", x=3, y=0, direction="east")
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["entity"]["direction"] == "east"
    assert rt.world.creates[1].direction == rt.lua.globals().defines.direction.east


def test_item_consumed_only_after_a_non_nil_create(rt):
    give(rt, "stone-furnace", 1)
    rt.world.create_returns_nil = True
    place(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place")
    assert count(rt, "stone-furnace") == 1 and entities(rt, "stone-furnace") == []


@pytest.mark.parametrize("setup,x,reason", [
    ("none", 3, "no_item"),
    ("give", 30, "out_of_reach"),
    ("blocked", 3, "cannot_place"),
])
def test_refusals_change_nothing(rt, setup, x, reason):
    if setup != "none":
        give(rt, "stone-furnace", 2)
    if setup == "blocked":
        rt.add_entity(name="wooden-chest", type="container", x=3, y=0, unit_number=5, half=0.4)
    before = inv(rt)
    tick = rt.game.tick
    place(rt, item="stone-furnace", x=x, y=0)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", reason)
    assert s["report"]["detail"] and s["report"]["position"]["x"] == x
    assert inv(rt) == before and len(rt.world.creates) == 0 and rt.game.tick == tick
    assert entities(rt, "stone-furnace") == [] and rt.game.tick_paused is True


def test_reach_edge(rt):
    give(rt, "stone-furnace", 2)
    place(rt, "a", item="stone-furnace", x=10.4, y=0)   # (10, 0): box 9.3
    assert rt.status("a")["status"] == "finished"
    place(rt, "b", item="stone-furnace", x=0, y=10.6)  # (0, 11): box 10.3
    assert rt.status("b")["reason"] == "out_of_reach"


def test_fallback_picks_up_ground_items(rt):
    give(rt, "stone-furnace", 1)
    plate = rt.add_entity(name="item-on-ground", type="item-entity", x=3.2, y=0.1, half=0.15,
                          stack={"name": "iron-plate", "count": 1})
    far = rt.add_entity(name="item-on-ground", type="item-entity", x=6, y=0, half=0.15,
                        stack={"name": "iron-plate", "count": 1})
    place(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["picked_up"] == {"iron-plate": 1} and "left_on_ground" not in r
    assert plate.valid is False and far.valid is True
    assert inv(rt) == {"iron-plate": 1}


def test_fallback_ground_items_that_do_not_fit_stay_on_the_ground(rt):
    rt.character.inventory.slots = 2
    give(rt, "wood", 100)          # one full slot
    give(rt, "stone-furnace", 2)   # one slot, still used after the build
    plates = rt.add_entity(name="item-on-ground", type="item-entity", x=3.2, y=0.1, half=0.15,
                           stack={"name": "iron-plate", "count": 1})
    place(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert s["status"] == "finished"
    r = s["report"]
    assert r["left_on_ground"] == {"iron-plate": 1} and "picked_up" not in r
    assert plates.valid is True and plates.stack.count == 1
    assert inv(rt) == {"wood": 100, "stone-furnace": 1}


def test_fallback_fast_replace_returns_the_old_belt(rt):
    give(rt, "transport-belt", 2)
    place(rt, "a", item="transport-belt", x=3.5, y=0.5)
    assert count(rt, "transport-belt") == 1
    old = entities(rt, "transport-belt")[0]
    place(rt, "b", item="transport-belt", x=3.5, y=0.5, direction="east")
    s = rt.status("b")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["replaced"]["unit_number"] == old.unit_number and r["replaced"]["direction"] == "north"
    assert r["entity"]["direction"] == "east" and old.valid is False
    assert count(rt, "transport-belt") == 1  # net 0: the old belt came back
    assert rt.world.creates[2].fast_replace is True


@pytest.mark.parametrize("old,new,pos", [
    ("assembling-machine-1", "assembling-machine-2", (4.5, 0.5)),
    ("burner-inserter", "inserter", (2.5, 0.5)),
])
def test_upgrade_by_fast_replace_returns_the_old_building(rt, old, new, pos):
    """An AM2 over an AM1, an inserter over a burner inserter: the same fast-replace path as a
    belt turned (create_entity with fast_replace, character = c); the old building's item comes
    back to the inventory. Recipe and contents are the game's: test_ingame_place."""
    give(rt, old, 1)
    give(rt, new, 1)
    place(rt, "a", item=old, x=pos[0], y=pos[1])
    assert rt.status("a")["status"] == "finished"
    before = entities(rt, old)[0]
    place(rt, "b", item=new, x=pos[0], y=pos[1])
    s = rt.status("b")
    assert s["status"] == "finished", s
    assert s["report"]["replaced"]["unit_number"] == before.unit_number
    assert before.valid is False and len(entities(rt, new)) == 1
    assert count(rt, old) == 1 and count(rt, new) == 0
    assert rt.world.creates[2].fast_replace is True


def test_same_direction_belt_is_cannot_place(rt):
    give(rt, "transport-belt", 2)
    place(rt, "a", item="transport-belt", x=3.5, y=0.5)
    place(rt, "b", item="transport-belt", x=3.5, y=0.5)
    s = rt.status("b")
    assert s["reason"] == "cannot_place" and count(rt, "transport-belt") == 1
    assert "already at" in s["report"]["detail"] and "north" in s["report"]["detail"]


def test_underground_belt_without_type_adds_note(rt):
    give(rt, "underground-belt", 1)
    place(rt, "u1", item="underground-belt", x=3.5, y=0.5, direction="east")
    s = rt.status("u1")
    assert s["status"] == "finished", s
    assert "type" in s["report"]["note"] and "input" in s["report"]["note"]


@pytest.mark.parametrize("args", [
    {}, {"item": "stone-furnace"}, {"item": "stone-furnace", "x": "3", "y": 0},
    {"item": "stone-furnace", "x": 3, "y": 0, "direction": "up"},
    {"item": "stone-furnace", "x": 3, "y": 0, "direction": 4},
    {"item": "no-such-item", "x": 3, "y": 0},
    {"item": "iron-plate", "x": 3, "y": 0},
    {"item": "stone-furnace", "x": 3, "y": 0, "entity": "wooden-chest"},
    {"item": "stone-furnace", "x": 3, "y": 0, "entity": "no-such-entity"},
])
def test_bad_args(rt, args):
    give(rt, "stone-furnace", 1)
    out = place(rt, **args)
    assert out["ok"] is False and out["error"] == "bad_args" and out["detail"]
    assert count(rt, "stone-furnace") == 1 and len(rt.world.creates) == 0


def test_entity_given_explicitly(rt):
    give(rt, "stone-furnace", 1)
    place(rt, item="stone-furnace", entity="stone-furnace", x=3, y=0)
    assert rt.status("c1")["status"] == "finished"


# ------------------------------------------------------------------ the player path

def test_player_path_builds_from_the_cursor(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 3)
    pplace(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["path"] == "player" and "path_reason" not in r and r["cursor_restored"] is True
    assert r["entity"]["position"] == {"x": 3, "y": 0}
    assert len(rt.world.creates) == 0 and len(rt.player.builds) == 1
    assert rt.world.built_events[1].event == "on_built_entity"
    assert count(rt, "stone-furnace") == 2 and cursor(rt) is None
    e = entities(rt, "stone-furnace")[0]
    assert e.last_user.index == 1


def test_player_path_restores_what_the_cursor_held(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    give(rt, "transport-belt", 130)
    rt.player.cursor_stack.transfer_stack(rt.character.inventory.find_item_stack("transport-belt"),
                                          7)
    assert cursor(rt) == ("transport-belt", 7)
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "player" and r["cursor_restored"] is True
    assert cursor(rt) == ("transport-belt", 7)
    assert count(rt, "transport-belt") == 123 and count(rt, "stone-furnace") == 0


def test_player_path_cursor_holding_the_same_item(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 10)
    rt.player.cursor_stack.transfer_stack(rt.character.inventory.find_item_stack("stone-furnace"),
                                          5)
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "player" and r["cursor_restored"] is True
    assert cursor(rt) == ("stone-furnace", 5) and count(rt, "stone-furnace") == 4


def test_player_path_reach_is_the_mods(player_rt):
    """build_from_cursor does not check reach (built at box 19.1): the mod refuses first."""
    rt = player_rt
    give(rt, "stone-furnace", 1)
    pplace(rt, item="stone-furnace", x=15, y=0)
    s = rt.status("c1")
    assert s["reason"] == "out_of_reach" and len(rt.player.builds) == 0
    assert count(rt, "stone-furnace") == 1 and cursor(rt) is None


def test_player_path_refused_by_the_game_restores_the_cursor(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    give(rt, "wood", 10)
    rt.player.cursor_stack.transfer_stack(rt.character.inventory.find_item_stack("wood"), 10)
    # the mod's check passes, the game's can_build_from_cursor refuses
    rt.player.can_build_from_cursor = rt.lua.eval("function() return false end")
    pplace(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place")
    assert s["report"]["path"] == "player" and s["report"]["cursor_restored"] is True
    assert cursor(rt) == ("wood", 10) and count(rt, "stone-furnace") == 1
    assert entities(rt, "stone-furnace") == []


def test_player_path_picks_up_ground_items_itself(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    rt.add_entity(name="item-on-ground", type="item-entity", x=3.2, y=0.1, half=0.15,
                  stack={"name": "iron-plate", "count": 1})
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "player" and r["picked_up"] == {"iron-plate": 1}
    assert inv(rt) == {"iron-plate": 1}


def test_player_path_fast_replace(player_rt):
    rt = player_rt
    give(rt, "transport-belt", 2)
    pplace(rt, "a", item="transport-belt", x=3.5, y=0.5)
    pplace(rt, "b", item="transport-belt", x=3.5, y=0.5, direction="east")
    r = rt.status("b")["report"]
    assert r["path"] == "player" and r["entity"]["direction"] == "east"
    assert r["replaced"]["direction"] == "north" and count(rt, "transport-belt") == 1


def test_map_open_falls_back(player_rt):
    rt = player_rt
    rt.player.controller_type = controllers(rt).remote
    give(rt, "stone-furnace", 1)
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "fallback" and "character view" in r["path_reason"]
    assert len(rt.player.builds) == 0 and count(rt, "stone-furnace") == 0
    assert len(entities(rt, "stone-furnace")) == 1


def test_cursor_with_item_data_falls_back_and_is_untouched(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    cs = rt.player.cursor_stack
    cs.set("blueprint", 1)
    cs.item = rt.lua.table_from({"kind": "blueprint data"})
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "fallback" and "data" in r["path_reason"]
    assert cursor(rt) == ("blueprint", 1) and cs.transfers == 0


def test_cursor_that_cannot_be_emptied_falls_back(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    rt.player.cursor_stack.set("wood", 30)
    rt.player.clear_cursor = rt.lua.eval("function() return false end")
    pplace(rt, item="stone-furnace", x=3, y=0)
    r = rt.status("c1")["report"]
    assert r["path"] == "fallback" and "emptied" in r["path_reason"]
    assert cursor(rt) == ("wood", 30) and len(entities(rt, "stone-furnace")) == 1


def test_place_supersedes_a_yielded_command(rt):
    rt.add_tree(2, 0)
    rt.act("m", "mine", {"x": 2, "y": 0, "name": "tree-01"})
    rt.invoke("ap_yield", {"command_id": "m"})
    give(rt, "stone-furnace", 1)
    pplace(rt, item="stone-furnace", x=-3, y=0)
    assert rt.status("m")["reason"] == "superseded"
    assert rt.status("c1")["status"] == "finished"


def test_player_path_builds_on_the_first_running_tick(player_rt):
    """can_build_from_cursor / build_from_cursor refuse while the game is paused (player's
    client): the checks run at start (paused), the build in the command's first tick."""
    rt = player_rt
    give(rt, "stone-furnace", 2)
    assert rt.game.tick_paused is True
    assert place(rt, item="stone-furnace", x=3, y=0)["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "running" and rt.game.tick_paused is False
    assert len(rt.player.builds) == 0 and rt.player.cursor_stack.transfers == 0
    assert count(rt, "stone-furnace") == 2 and entities(rt, "stone-furnace") == []
    assert rt.run_ticks(5) == 1
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["path"] == "player", s
    assert s["report"]["ticks"] == 1 and rt.game.tick_paused is True
    assert count(rt, "stone-furnace") == 1 and len(entities(rt, "stone-furnace")) == 1


def test_player_path_refusals_stay_instant(player_rt):
    rt = player_rt
    place(rt, item="stone-furnace", x=3, y=0)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["ticks"] == 0
    assert rt.game.tick_paused is True


def test_interrupt_before_the_build_changes_nothing(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    give(rt, "wood", 10)
    rt.player.cursor_stack.transfer_stack(rt.character.inventory.find_item_stack("wood"), 4)
    place(rt, item="stone-furnace", x=3, y=0)
    rt.m.press("autopilot-move-up")  # take back before the first tick
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    rt.run_ticks(3)
    assert len(rt.player.builds) == 0 and entities(rt, "stone-furnace") == []
    assert count(rt, "stone-furnace") == 1 and cursor(rt) == ("wood", 4)


def test_map_opened_before_the_tick_falls_back(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    place(rt, item="stone-furnace", x=3, y=0)
    rt.player.controller_type = controllers(rt).remote
    rt.run_ticks(3)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["path"] == "fallback"
    assert "character view" in s["report"]["path_reason"]
    assert count(rt, "stone-furnace") == 0 and len(entities(rt, "stone-furnace")) == 1


def test_spot_taken_before_the_tick_is_cannot_place(player_rt):
    rt = player_rt
    give(rt, "stone-furnace", 1)
    place(rt, item="stone-furnace", x=3, y=0)
    rt.add_entity(name="wooden-chest", type="container", x=3, y=0, unit_number=5, half=0.4)
    rt.run_ticks(3)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place")
    assert count(rt, "stone-furnace") == 1 and len(rt.player.builds) == 0
