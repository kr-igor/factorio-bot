"""ap_stock (scripts/stock.lua): where items are stored, nearest first. Reads only."""
import pytest

ITEMS = ("stone", "coal", "iron-plate", "stone-brick", "wood")


@pytest.fixture
def rt(rt):
    for n in ITEMS:  # the fake registers only placeable items
        rt.lua.execute(f"prototypes.item['{n}'] = prototypes.item['{n}'] or "
                       f"{{name = '{n}', stack_size = 50}}")
    return rt


def chest(rt, x, y, unit, items, force=None):
    spec = dict(name="wooden-chest", type="container", x=x, y=y, unit_number=unit, half=0.35,
                inventories=[items])
    if force:
        spec["force"] = force
    return rt.add_entity(**spec)


def test_nearest_first_with_totals(rt):
    chest(rt, 30, 0, 80, {"stone": 50})
    chest(rt, 5, 0, 81, {"stone": 12, "coal": 4})
    chest(rt, 60, 0, 82, {"wood": 9})
    r = rt.invoke("ap_stock", {"items": ["stone", "coal", "iron-plate"]})
    assert r["ok"]
    s = r["items"]["stone"]
    assert s["total"] == 62 and s["buildings"] == 2
    assert [n["unit_number"] for n in s["nearest"]] == [81, 80]
    assert s["nearest"][0]["count"] == 12 and s["nearest"][0]["inventory"] == "chest"
    assert r["items"]["coal"]["total"] == 4
    ip = r["items"]["iron-plate"]  # an empty Lua table serialises as {}: game.py makes it []
    assert ip["total"] == 0 and ip["buildings"] == 0 and not ip["nearest"]


def test_furnace_output_counts_and_its_input_does_not(rt):
    rt.add_entity(name="stone-furnace", type="furnace", x=3, y=0, unit_number=70, half=0.7,
                  inventories=[{"coal": 5}, {"stone": 20}, {"stone-brick": 7}])
    r = rt.invoke("ap_stock", {"items": ["stone-brick", "stone", "coal"]})
    assert r["items"]["stone-brick"]["total"] == 7
    assert r["items"]["stone-brick"]["nearest"][0]["inventory"] == "output"
    assert r["items"]["stone"]["total"] == 0 and r["items"]["coal"]["total"] == 0


def test_nearest_limits_the_list_not_the_total(rt):
    for i in range(5):
        chest(rt, 3 + i * 4, 0, 90 + i, {"stone": 10})
    r = rt.invoke("ap_stock", {"items": ["stone"], "nearest": 2})
    s = r["items"]["stone"]
    assert s["total"] == 50 and s["buildings"] == 5 and len(s["nearest"]) == 2


def test_another_force_is_not_listed(rt):
    chest(rt, 5, 0, 81, {"stone": 12}, force={"name": "enemy"})
    assert rt.invoke("ap_stock", {"items": ["stone"]})["items"]["stone"]["total"] == 0


@pytest.mark.parametrize("args", [{}, {"items": []}, {"items": ["a"] * 6},
                                  {"items": ["no-such-item"]}, {"items": ["stone"], "nearest": 0},
                                  {"items": ["stone"], "nearest": 11}])
def test_bad_args(rt, args):
    assert rt.invoke("ap_stock", args)["error"] == "bad_args"
