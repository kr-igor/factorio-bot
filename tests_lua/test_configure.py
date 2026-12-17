"""actions/configure.lua against the fake world: set an assembler's recipe (checked by the mod:
enabled, in the machine's categories; what the change hands back goes to the character, the rest
is spilled, never lost) and turn a building (rotate; with a player attached on the first running
tick, by_player). Refusals change nothing."""
import pytest

from conftest import RT


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def ent_items(e):
    out = {}
    for i in range(1, len(e.inventories) + 1):
        for k, v in e.inventories[i]["items"].items():
            out[k] = out.get(k, 0) + int(v)
    return out


def total(rt, *es):
    out = dict(inv(rt))
    for e in es:
        for k, v in ent_items(e).items():
            out[k] = out.get(k, 0) + v
    for i in range(1, len(rt.world.spilled) + 1):
        st = rt.world.spilled[i].stack
        out[st.name] = out.get(st.name, 0) + int(st.count)
    return out


def assembler(rt, x=3, y=0, unit=80, recipe=None, inventories=None):
    return rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=x, y=y,
                         unit_number=unit, half=1.2, recipe=recipe, inventories=inventories or [])


def inserter(rt, x=-2, y=0, unit=81):
    return rt.add_entity(name="burner-inserter", type="inserter", x=x, y=y, unit_number=unit,
                         half=0.15)


def no_player_rt():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "configure", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    return rt


@pytest.fixture
def np():
    return no_player_rt()


def run(rt, cid="c1", **args):
    tick = rt.game.tick
    r = rt.act(cid, "configure", args)
    if r.get("ok") is False:
        return r
    s = rt.status(cid)
    if s["status"] == "running":  # player attached: the change happens on the first tick
        assert rt.run_ticks(5) == 1
        s = rt.status(cid)
    assert s["status"] != "running" and rt.game.tick_paused is True
    assert rt.game.tick - tick == s["report"]["ticks"]
    return s


# ------------------------------------------------------------------ recipe

def test_set_recipe_on_an_empty_assembler(np):
    a = assembler(np)
    s = run(np, unit_number=80, recipe="iron-gear-wheel")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["ticks"] == 0 and r["returned"] == {}
    assert r["entity"] == {"name": "assembling-machine-1", "unit_number": 80,
                           "position": {"x": 3, "y": 0}, "recipe": "iron-gear-wheel",
                           "direction": "north"}
    assert a.recipe == "iron-gear-wheel"


def test_recipe_change_returns_ingredients_and_products(np):
    a = assembler(np, recipe="iron-gear-wheel",
                  inventories=[{"iron-plate": 30}, {"iron-gear-wheel": 5}])
    give(np, coal=3)
    before = total(np, a)
    s = run(np, unit_number=80, recipe="copper-cable")
    assert s["status"] == "finished", s
    assert s["report"]["returned"] == {"iron-plate": 30, "iron-gear-wheel": 5}
    assert inv(np) == {"coal": 3, "iron-plate": 30, "iron-gear-wheel": 5}
    assert ent_items(a) == {} and a.recipe == "copper-cable"
    assert total(np, a) == before  # conservation
    assert "spilled" not in s["report"]


def test_ingredients_the_new_recipe_uses_stay_in_the_machine(np):
    """Measured: iron-gear-wheel -> pipe (both iron plates): the plates stay, nothing returned;
    the fit check counts only what comes back."""
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 30}])
    np.character.inventory.slots = 1
    give(np, stone=50)  # no free slot
    s = run(np, unit_number=80, recipe="pipe")
    assert s["status"] == "finished", s
    assert s["report"]["returned"] == {} and ent_items(a) == {"iron-plate": 30}


def test_same_recipe_changes_nothing(np):
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 4}])
    s = run(np, unit_number=80, recipe="iron-gear-wheel")
    assert s["status"] == "finished" and s["report"]["unchanged"] is True
    assert s["report"]["returned"] == {} and ent_items(a) == {"iron-plate": 4}


def test_recipe_not_researched_or_wrong_category_is_recipe_unavailable(np):
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 4}])
    for cid, recipe, word in [("a", "electronic-circuit", "research"),
                              ("b", "iron-plate", "smelting")]:
        s = run(np, cid, unit_number=80, recipe=recipe)
        assert (s["status"], s["reason"]) == ("blocked", "recipe_unavailable"), s
        assert word in s["report"]["detail"]
    assert a.recipe == "iron-gear-wheel" and ent_items(a) == {"iron-plate": 4}
    assert inv(np) == {}


def test_bad_args_nothing_changed(np):
    assembler(np)
    np.add_entity(name="stone-furnace", type="furnace", x=-3, y=3, unit_number=82, half=0.7)
    inserter(np)
    for args, word in [({"unit_number": 80}, "recipe"),
                       ({"unit_number": 80, "rotate": "left"}, "cw or ccw"),
                       ({"unit_number": 80, "recipe": "no-such-recipe"}, "unknown recipe"),
                       ({"unit_number": 82, "recipe": "iron-plate"}, "furnace"),
                       ({"unit_number": 81, "recipe": "iron-gear-wheel"}, "does not take"),
                       ({"unit_number": 999, "recipe": "iron-gear-wheel"}, "no entity"),
                       ({"recipe": "iron-gear-wheel"}, "unit_number"),
                       ({"unit_number": 80, "recipe": 5}, "recipe")]:
        r = np.act("x", "configure", args)
        assert r["ok"] is False and r["error"] == "bad_args" and word in r["detail"], (args, r)


def test_not_your_building_and_not_a_building(np):
    other = np.lua.table_from({"name": "enemy"})
    np.add_entity(name="assembling-machine-1", type="assembling-machine", x=3, y=3,
                  unit_number=83, half=1.2, force=other)
    r = np.act("x", "configure", {"unit_number": 83, "recipe": "iron-gear-wheel"})
    assert r["ok"] is False and "not your building" in r["detail"]


def test_out_of_reach(np):
    a = assembler(np, x=12, y=0)
    s = run(np, unit_number=80, recipe="iron-gear-wheel")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach") and a.recipe is None
    assert "walk closer" in s["report"]["detail"]


def test_inventory_full_refuses_before_anything_changes(np):
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 30}])
    np.character.inventory.slots = 2
    give(np, stone=100)  # both slots full
    before = total(np, a)
    s = run(np, unit_number=80, recipe="copper-cable")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full"), s
    assert s["report"]["slots_free"] == 0 and s["report"]["slots_needed"] == 1
    assert a.recipe == "iron-gear-wheel" and total(np, a) == before


def test_what_still_does_not_fit_is_spilled_not_lost(np):
    """The estimate said it fits but the game handed back more: the rest is spilled."""
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 30}])
    real = a.set_recipe

    def more(name):
        back = real(name)
        back[len(back) + 1] = np.lua.table_from({"name": "iron-gear-wheel", "quality": "normal",
                                                 "count": 1000})
        return back
    a.set_recipe = more
    np.character.inventory.slots = 3
    s = run(np, unit_number=80, recipe="copper-cable")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["returned"] == {"iron-plate": 30, "iron-gear-wheel": 1000}
    assert r["spilled"] == {"iron-gear-wheel": 800}  # 2 slots of 100 went in
    assert inv(np) == {"iron-plate": 30, "iron-gear-wheel": 200}
    sp = np.world.spilled[1]
    assert sp.stack.name == "iron-gear-wheel" and sp.stack.count == 800


# ------------------------------------------------------------------ rotate

def test_rotate_an_inserter_cw_and_ccw_without_a_player(np):
    i = inserter(np)
    s = run(np, unit_number=81, rotate="cw")
    assert s["status"] == "finished" and s["report"]["entity"]["direction"] == "east"
    assert s["report"]["rotated"] == "cw" and s["report"]["ticks"] == 0
    s = run(np, "c2", unit_number=81, rotate="ccw")
    assert s["report"]["entity"]["direction"] == "north"
    s = run(np, "c3", unit_number=81, rotate="ccw")
    assert s["report"]["entity"]["direction"] == "west" and i.direction == 12
    calls = np.world.rotate_calls
    assert [bool(calls[k].reverse) for k in range(1, len(calls) + 1)] == [False, True, True]
    assert all(calls[k].by_player is None for k in range(1, len(calls) + 1))


def test_rotate_refused_by_the_game_is_blocked_and_changes_nothing(np):
    a = assembler(np, recipe="iron-gear-wheel", inventories=[{"iron-plate": 4}])
    s = run(np, unit_number=80, rotate="cw", recipe="copper-cable")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_rotate"), s
    assert a.recipe == "iron-gear-wheel" and ent_items(a) == {"iron-plate": 4} and a.direction == 0


def test_rotate_a_chest_is_bad_args(np):
    np.add_entity(name="wooden-chest", type="container", x=0, y=3, unit_number=84, half=0.35)
    r = np.act("x", "configure", {"unit_number": 84, "rotate": "cw"})
    assert r["ok"] is False and r["error"] == "bad_args" and "rotated" in r["detail"]


def test_with_a_player_the_turn_is_by_player_on_the_first_tick(rt):
    i = inserter(rt)
    assert rt.act("c1", "configure", {"unit_number": 81, "rotate": "cw"})["ok"] is True
    s = rt.status("c1")
    assert s["status"] == "running" and len(rt.world.rotate_calls) == 0 and i.direction == 0
    assert rt.run_ticks(5) == 1
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 1, s
    assert s["report"]["entity"]["direction"] == "east"
    call = rt.world.rotate_calls[1]
    assert call.by_player.index == 1 and call.paused is False


def test_with_a_player_recipe_only_is_instant(rt):
    a = assembler(rt)
    rt.act("c1", "configure", {"unit_number": 80, "recipe": "iron-gear-wheel"})
    s = rt.status("c1")
    assert s["status"] == "finished" and s["report"]["ticks"] == 0 and a.recipe == "iron-gear-wheel"


def test_with_a_player_refusals_stay_instant(rt):
    inserter(rt, x=15)
    rt.act("c1", "configure", {"unit_number": 81, "rotate": "cw"})
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach") and s["report"]["ticks"] == 0


# ------------------------------------------------------------------ direction

def test_direction_turns_directly_and_is_unchanged_when_already_facing(np):
    i = inserter(np)
    s0 = run(np, "c0", unit_number=81, direction="north")
    assert s0["status"] == "finished" and s0["report"]["unchanged"] is True
    assert len(np.world.rotate_calls) == 0

    s1 = run(np, "c1", unit_number=81, direction="west")
    assert s1["status"] == "finished" and s1["report"]["entity"]["direction"] == "west"
    assert s1["report"]["direction"] == "west" and "unchanged" not in s1["report"]
    assert len(np.world.rotate_calls) == 1 and bool(np.world.rotate_calls[1].reverse) is True

    s2 = run(np, "c2", unit_number=81, direction="east")
    assert s2["status"] == "finished" and s2["report"]["entity"]["direction"] == "east"
    assert i.direction == 4 and len(np.world.rotate_calls) == 3


def test_direction_with_a_player_runs_by_player_on_first_tick_and_noop_is_instant(rt):
    inserter(rt)
    rt.act("c0", "configure", {"unit_number": 81, "direction": "north"})
    s0 = rt.status("c0")
    assert s0["status"] == "finished" and s0["report"]["ticks"] == 0
    assert s0["report"]["unchanged"] is True

    assert rt.act("c1", "configure", {"unit_number": 81, "direction": "south"})["ok"] is True
    assert rt.status("c1")["status"] == "running"
    assert rt.run_ticks(5) == 1
    s1 = rt.status("c1")
    assert s1["status"] == "finished" and s1["report"]["entity"]["direction"] == "south"
    assert all(rt.world.rotate_calls[k].by_player.index == 1 for k in (1, 2))


@pytest.mark.parametrize("bad", [
    {"unit_number": 81, "rotate": "cw", "direction": "east"},
    {"unit_number": 81, "direction": "northeast"},
    {"unit_number": 84, "direction": "east"},
])
def test_direction_bad_args(np, bad):
    inserter(np)
    np.add_entity(name="wooden-chest", type="container", x=0, y=3, unit_number=84, half=0.35)
    r = np.act("x", "configure", bad)
    assert r["ok"] is False and r["error"] == "bad_args"
