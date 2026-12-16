"""actions/mine.lua against the fake world: reach, selection of exactly the target, mining state
re-asserted every tick, finishing when the target is gone, resources by count."""
import pytest


def mine(rt, cid="c1", **args):
    return rt.act(cid, "mine", args)


def test_mine_a_tree_in_reach(rt):
    tree = rt.add_tree(2, 0)
    assert mine(rt, x=2, y=0, name="tree-01")["ok"] is True
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and rt.game.tick_paused is True
    assert tree.valid is False and rt.wood() == 4
    assert s["report"]["gained"] == {"wood": 4}
    assert 30 <= s["report"]["ticks"] <= 32  # MINING_TICKS of the fake world: not instant
    assert rt.character.mining_state["mining"] is False
    assert rt.character.writes.mining >= 30  # re-asserted every tick


def test_mine_finds_the_nearest_entity_of_that_name(rt):
    far = rt.add_tree(2.6, 0)
    near = rt.add_tree(2.1, 0.1)
    rt.add_tree(2.05, 0, name="tree-02")
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(100)
    assert near.valid is False and far.valid is True


def test_mine_out_of_reach_changes_nothing(rt):
    tree = rt.add_tree(40, 0)
    out = mine(rt, x=40, y=0, name="tree-01")
    assert out["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach"
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0
    assert rt.character.writes.mining == 0 and rt.character.mining_state["mining"] is False
    assert tree.valid is True and rt.wood() == 0


def test_mine_missing_entity_is_bad_args(rt):
    assert mine(rt, unit_number=999)["error"] == "bad_args"
    assert mine(rt, x=5, y=5, name="tree-01")["error"] == "bad_args"
    assert rt.game.tick_paused is True


@pytest.mark.parametrize("args", [{}, {"x": 1, "y": 2}, {"unit_number": "7"},
                                  {"x": "1", "y": 0, "name": "tree-01"},
                                  {"x": 2, "y": 0, "name": "tree-01", "count": 3}])
def test_mine_bad_args(rt, args):
    rt.add_tree(2, 0)
    assert mine(rt, **args)["error"] == "bad_args"


def test_mine_refuses_buildings(rt):
    rt.add_entity(name="wooden-chest", type="container", x=2, y=0, unit_number=77)
    out = mine(rt, unit_number=77)
    assert out["error"] == "bad_args" and "container" in out["detail"]


def test_mine_rock_by_unit_number(rt):
    rock = rt.add_entity(name="big-rock", type="simple-entity", x=-2, y=1, unit_number=42)
    mine(rt, unit_number=42)
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and rock.valid is False
    assert s["report"]["gained"] == {"stone": 20}


def test_mine_takes_the_target_not_an_overlapping_neighbour(rt):
    """update_selected_entity(target.position) selects the neighbour (added first); the mod must
    find a point that selects exactly the target."""
    rt.world.select_mode = "position"
    neighbour = rt.add_tree(2, 0)
    target = rt.add_tree(2.8, 0, name="tree-02")
    mine(rt, x=2.8, y=0, name="tree-02")
    rt.run_ticks(100)
    assert rt.status("c1")["status"] == "finished"
    assert target.valid is False and neighbour.valid is True and rt.wood() == 4


def test_cannot_select_is_blocked(rt):
    rt.world.select_mode = "none"
    tree = rt.add_tree(2, 0)
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(5)
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "cannot_select"
    assert rt.game.tick_paused is True and tree.valid is True
    assert rt.character.mining_state["mining"] is False


def test_completely_covered_target_cannot_be_selected(rt):
    rt.world.select_mode = "position"
    rt.add_tree(2, 0, half=3)  # a huge neighbour covering the target's whole box
    target = rt.add_tree(2.5, 0, name="tree-02", half=0.5)
    mine(rt, x=2.5, y=0, name="tree-02")
    rt.run_ticks(5)
    assert rt.status("c1")["reason"] == "cannot_select" and target.valid is True


def test_progress_carries_over_between_commands(rt):
    tree = rt.add_tree(2, 0)
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(20)
    rt.invoke("ap_cancel", {"command_id": "c1"})
    assert tree.valid is True
    mine(rt, "c2", x=2, y=0, name="tree-01")
    rt.run_ticks(100)
    s = rt.status("c2")
    assert s["status"] == "finished" and s["report"]["ticks"] <= 12


def test_target_gone_without_gain_is_interrupted(rt):
    tree = rt.add_tree(2, 0)
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(3)
    tree.valid = False  # e.g. destroyed by something else
    rt.run_ticks(1)
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "target_gone"


def test_no_progress_is_blocked(rt):
    tree = rt.add_tree(2, 0)
    rt.world.refuse_mining = True  # e.g. inventory full: the game makes no progress
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(200)
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "no_progress"
    assert 120 <= s["report"]["ticks"] <= 122 and tree.valid is True


def test_moved_out_of_reach_while_mining(rt):
    rt.add_tree(2, 0)
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(3)
    rt.character.position = rt.lua.table_from({"x": 50, "y": 0})  # e.g. pushed by a vehicle
    rt.run_ticks(1)
    assert rt.status("c1")["reason"] == "out_of_reach"


def test_resource_out_of_resource_reach(rt):
    rt.add_entity(name="iron-ore", type="resource", x=6.5, y=0.5, amount=500, half=0.5)
    mine(rt, x=6.5, y=0.5, name="iron-ore", count=1)  # within reach 10, beyond resource reach
    assert rt.status("c1")["reason"] == "out_of_reach"


def test_resource_needs_a_count_and_stops_at_it(rt):
    ore = rt.add_entity(name="iron-ore", type="resource", x=1.5, y=0.5, amount=500, half=0.5)
    assert mine(rt, x=1.5, y=0.5, name="iron-ore")["error"] == "bad_args"
    mine(rt, x=1.5, y=0.5, name="iron-ore", count=3)
    rt.run_ticks(500)
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["gained"] == {"iron-ore": 3}
    assert ore.amount == 497 and 90 <= s["report"]["ticks"] <= 92


def test_damage_interrupts_mining(rt):
    rt.add_tree(2, 0)
    mine(rt, x=2, y=0, name="tree-01")
    rt.run_ticks(3)
    rt.damage_character()
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "damaged"
    assert rt.character.mining_state["mining"] is False


NEUTRAL = {"name": "neutral"}


def test_mine_a_neutral_wreck_that_gives_nothing(rt):
    """crash-site-spaceship-wreck-small-*: simple-entity-with-owner of the neutral force, minable,
    no products: finished when it is gone after the character mined it."""
    wreck = rt.add_entity(name="crash-site-spaceship-wreck-small-4",
                          type="simple-entity-with-owner", x=2, y=0, force=NEUTRAL, products=[])
    assert mine(rt, x=2, y=0, name="crash-site-spaceship-wreck-small-4")["ok"] is True
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and wreck.valid is False
    assert s["report"]["gained"] == {}
    assert 30 <= s["report"]["ticks"] <= 32  # the game's mining time, not instant
    assert rt.character.writes.mining >= 30


def test_mine_a_neutral_wreck_gives_its_products_and_contents(rt):
    wreck = rt.add_entity(name="crash-site-spaceship-wreck-medium-1", type="container", x=2, y=0,
                          force=NEUTRAL, products=[{"type": "item", "name": "iron-plate",
                                                    "amount": 2}],
                          inventories=[{"iron-gear-wheel": 5}])
    mine(rt, x=2, y=0, name="crash-site-spaceship-wreck-medium-1")
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and wreck.valid is False
    assert s["report"]["gained"] == {"iron-plate": 2, "iron-gear-wheel": 5}


def test_mine_a_neutral_wreck_out_of_reach_changes_nothing(rt):
    wreck = rt.add_entity(name="crash-site-spaceship-wreck-small-1",
                          type="simple-entity-with-owner", x=30, y=0, force=NEUTRAL, products=[])
    mine(rt, x=30, y=0, name="crash-site-spaceship-wreck-small-1")
    s = rt.status("c1")
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach" and wreck.valid is True
    assert rt.character.writes.mining == 0


def test_neutral_wreck_gone_before_any_progress_is_target_gone(rt):
    wreck = rt.add_entity(name="crash-site-spaceship-wreck-small-1",
                          type="simple-entity-with-owner", x=2, y=0, force=NEUTRAL, products=[])
    rt.world.refuse_mining = True  # no progress at all
    mine(rt, x=2, y=0, name="crash-site-spaceship-wreck-small-1")
    rt.run_ticks(3)
    wreck.valid = False  # destroyed by something else
    rt.run_ticks(1)
    s = rt.status("c1")
    assert s["status"] == "interrupted" and s["reason"] == "target_gone"


def test_mine_refuses_a_neutral_entity_the_player_cannot_mine(rt):
    rt.add_entity(name="cliff", type="cliff", x=2, y=0, force=NEUTRAL, proto_minable=False)
    out = mine(rt, x=2, y=0, name="cliff")
    assert out["error"] == "bad_args" and "cliff" in out["detail"]


@pytest.mark.parametrize("force", [{"name": "enemy"}, None])
def test_mine_refuses_enemy_and_own_wreck_like_entities(rt, force):
    spec = dict(name="crash-site-spaceship-wreck-small-2", type="simple-entity-with-owner", x=2,
                y=0, products=[])
    if force is not None:
        spec["force"] = force
    rt.add_entity(**spec)
    out = mine(rt, x=2, y=0, name="crash-site-spaceship-wreck-small-2")
    assert out["error"] == "bad_args" and "pickup" in out["detail"]
