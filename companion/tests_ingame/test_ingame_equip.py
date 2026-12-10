"""equip / unequip / observe_self equipment against the real game (2.1.25), server-only (the test
character): armor, guns and ammunition move between the main inventory and the character's slots
as a click does; the item prototypes' types and ammo categories are the game's own.

Set-up only through autopilot-devtools (dev_give for main, dev_slots for the armor, gun and ammo
slots)."""
import pytest

from test_ingame_actions import act, h, poll, start_run, status, wait_end  # noqa: F401
from test_ingame_place import inventory, stock


@pytest.fixture(autouse=True)
def clean_slots(harness):
    """Armor changes the main inventory's size (heavy armor: more slots): leave none on for the
    next test file."""
    yield
    harness.rcon("dev_slots", {"clear": True})


def slots(h, **set_):
    r = h.rcon("dev_slots", {"clear": True, "set": set_})
    assert r["ok"] is True, r
    return r["slots"]


def now(h):
    r = h.rcon("dev_slots", {})
    return {k: [tuple(x) for x in (v or [])] for k, v in r["slots"].items()}


def equip(h, cid, item, **args):
    act(h, cid, "equip", {"item": item, **args})
    s = wait_end(h, cid)
    assert s["report"]["ticks"] == 0, s
    return s


def unequip(h, cid, **args):
    act(h, cid, "unequip", args)
    return wait_end(h, cid)


def observed(h):
    r = h.rcon("ap_observe_self", {})
    return r["equipment"]


def test_heavy_armor_goes_on_and_the_old_armor_comes_back(h):
    slots(h, armor="light-armor")
    stock(h, **{"heavy_armor": 1})
    start_run(h)
    s = equip(h, "a1", "heavy-armor")
    assert s["status"] == "finished", s
    assert s["report"]["returned"] == {"item": "light-armor", "count": 1}
    assert now(h)["armor"] == [(1, "heavy-armor", 1)]
    assert inventory(h) == {"light-armor": 1}
    assert observed(h)["armor"]["name"] == "heavy-armor"
    s = unequip(h, "a2", slot="armor")
    assert s["status"] == "finished" and now(h)["armor"] == []
    assert inventory(h) == {"light-armor": 1, "heavy-armor": 1}


def test_pistol_to_submachine_gun_swap_keeps_its_magazines(h):
    slots(h, guns=["pistol"], ammo=[["firearm-magazine", 10]])
    stock(h, **{"submachine_gun": 1})
    start_run(h)
    s = unequip(h, "g1", slot="gun", index=1)
    assert s["status"] == "finished", s
    assert s["report"]["returned"] == {"item": "pistol", "count": 1}
    s = equip(h, "g2", "submachine-gun")
    assert s["status"] == "finished" and s["report"]["equipped"]["index"] == 1, s
    assert now(h)["guns"] == [(1, "submachine-gun", 1)]
    assert now(h)["ammo"] == [(1, "firearm-magazine", 10)]
    assert inventory(h) == {"pistol": 1}
    eq = observed(h)
    assert eq["guns"][0]["name"] == "submachine-gun"
    assert eq["guns"][0]["ammo"] == {"name": "firearm-magazine", "count": 10}


def test_a_stack_of_pistols_puts_one_gun_on(h):
    slots(h)
    stock(h, pistol=3)
    start_run(h)
    equip(h, "p1", "pistol")
    assert now(h)["guns"] == [(1, "pistol", 1)] and inventory(h) == {"pistol": 2}


def test_magazines_go_in_the_slot_of_the_matching_gun(h):
    slots(h, guns=["pistol", "shotgun"])
    stock(h, firearm_magazine=130, shotgun_shell=20)
    start_run(h)
    s = equip(h, "m1", "firearm-magazine", count=30)
    assert s["status"] == "finished" and s["report"]["equipped"] == {
        "slot": "ammo", "index": 1, "item": "firearm-magazine", "count": 30}, s
    s = equip(h, "m2", "shotgun-shell")
    assert s["report"]["equipped"]["index"] == 2
    assert now(h)["ammo"] == [(1, "firearm-magazine", 30), (2, "shotgun-shell", 20)]
    assert inventory(h) == {"firearm-magazine": 100}
    s = equip(h, "m3", "firearm-magazine")  # tops up to a stack of 100
    assert now(h)["ammo"][0] == (1, "firearm-magazine", 100)
    assert inventory(h) == {"firearm-magazine": 30}


def test_refusals_change_nothing(h):
    slots(h, guns=["pistol"], ammo=[["firearm-magazine", 5]])
    stock(h, shotgun_shell=5, iron_plate=5)
    start_run(h)
    before = (now(h), inventory(h))
    s = equip(h, "r1", "shotgun-shell")
    assert (s["status"], s["reason"]) == ("blocked", "no_gun_for_ammo"), s
    s = equip(h, "r2", "iron-plate")
    assert (s["status"], s["reason"]) == ("blocked", "not_equippable"), s
    s = equip(h, "r3", "heavy-armor")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    assert (now(h), inventory(h)) == before


def test_slots_full(h):
    slots(h, guns=["pistol", "pistol", "pistol"])
    stock(h, submachine_gun=1)
    start_run(h)
    s = equip(h, "f1", "submachine-gun")
    assert (s["status"], s["reason"]) == ("blocked", "slots_full"), s
    assert inventory(h) == {"submachine-gun": 1}


def test_observe_self_lists_the_grid_of_modular_armor(h):
    slots(h, armor="modular-armor")
    stock(h)
    start_run(h)
    g = observed(h)["grid"]
    assert g["free_cells"] == g["width"] * g["height"] > 0 and not g["equipment"]
