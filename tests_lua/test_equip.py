"""actions/equip.lua (equip / unequip) and observe_self's equipment against the fake world:
armor, guns and ammunition move between the main inventory and the character's slots, a swap
gives the old item back, refusals change nothing, nothing is created or lost, instant (no tick)."""
import pytest

ARMOR, GUNS, AMMO = 3, 4, 5  # the fake defines.inventory ids


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def main(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def slot(rt, inv_id, i=1):
    s = rt.character.get_inventory(inv_id)[i]
    return (s.name, int(s.count)) if s.valid_for_read else None


def run(rt, kind, cid="e1", **args):
    tick = rt.game.tick
    r = rt.act(cid, kind, args)
    assert r.get("ok") is not False, r
    s = rt.status(cid)
    assert s["status"] != "running"
    assert rt.game.tick == tick  # instant
    return s


def blocked(s, reason):
    assert s["status"] == "blocked" and s["reason"] == reason, s
    return s["report"]


def snapshot(rt):
    return (main(rt), [slot(rt, i, j) for i, n in ((ARMOR, 1), (GUNS, 3), (AMMO, 3))
                       for j in range(1, n + 1)])


# ------------------------------------------------------------------ armor and guns

def test_armor_goes_on_and_the_old_armor_comes_back(rt):
    give(rt, heavy_armor=1, light_armor=1)
    s = run(rt, "equip", item="light-armor")
    assert s["status"] == "finished" and s["report"]["equipped"]["slot"] == "armor"
    assert slot(rt, ARMOR) == ("light-armor", 1) and main(rt) == {"heavy-armor": 1}
    s = run(rt, "equip", cid="e2", item="heavy-armor")
    assert s["status"] == "finished" and s["report"]["returned"] == {"item": "light-armor",
                                                                     "count": 1}
    assert slot(rt, ARMOR) == ("heavy-armor", 1) and main(rt) == {"light-armor": 1}


def test_a_gun_takes_the_first_free_slot_and_swaps_nothing(rt):
    give(rt, pistol=1, submachine_gun=1)
    run(rt, "equip", item="pistol")
    s = run(rt, "equip", cid="e2", item="submachine-gun")
    assert s["report"]["equipped"]["index"] == 2
    assert slot(rt, GUNS, 1) == ("pistol", 1) and slot(rt, GUNS, 2) == ("submachine-gun", 1)
    assert main(rt) == {}


def test_pistol_to_submachine_gun_swap_through_unequip(rt):
    give(rt, pistol=1, submachine_gun=1, firearm_magazine=20)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="firearm-magazine")
    assert slot(rt, AMMO, 1) == ("firearm-magazine", 20)
    s = run(rt, "unequip", cid="e3", slot="gun", index=1)
    assert s["report"]["returned"] == {"item": "pistol", "count": 1}
    run(rt, "equip", cid="e4", item="submachine-gun")
    assert slot(rt, GUNS, 1) == ("submachine-gun", 1) and main(rt) == {"pistol": 1}
    assert slot(rt, AMMO, 1) == ("firearm-magazine", 20)  # its slot still feeds the new gun


def test_a_fourth_gun_is_slots_full(rt):
    give(rt, pistol=3, submachine_gun=1)
    for i in range(3):
        run(rt, "equip", cid=f"g{i}", item="pistol")
    before = snapshot(rt)
    blocked(run(rt, "equip", cid="g9", item="submachine-gun"), "slots_full")
    assert snapshot(rt) == before


# ------------------------------------------------------------------ ammunition

def test_ammunition_goes_in_the_slot_of_a_gun_that_fires_it(rt):
    give(rt, pistol=1, shotgun=1, firearm_magazine=30, shotgun_shell=10)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="shotgun")
    s = run(rt, "equip", cid="e3", item="shotgun-shell")
    assert s["report"]["equipped"] == {"slot": "ammo", "index": 2, "item": "shotgun-shell",
                                       "count": 10}
    run(rt, "equip", cid="e4", item="firearm-magazine", count=12)
    assert slot(rt, AMMO, 1) == ("firearm-magazine", 12) and slot(rt, AMMO, 2) == (
        "shotgun-shell", 10)
    assert main(rt) == {"firearm-magazine": 18}
    run(rt, "equip", cid="e5", item="firearm-magazine")  # tops up
    assert slot(rt, AMMO, 1) == ("firearm-magazine", 30) and main(rt) == {}


def test_a_slot_takes_at_most_one_stack(rt):
    give(rt, pistol=1, firearm_magazine=130)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="firearm-magazine")
    assert slot(rt, AMMO, 1) == ("firearm-magazine", 100) and main(rt)["firearm-magazine"] == 30
    before = snapshot(rt)
    blocked(run(rt, "equip", cid="e3", item="firearm-magazine"), "slots_full")
    assert snapshot(rt) == before


def test_other_ammunition_in_the_slot_goes_back_to_main(rt):
    give(rt, pistol=1, firearm_magazine=10, piercing_rounds_magazine=5)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="firearm-magazine")
    s = run(rt, "equip", cid="e3", item="piercing-rounds-magazine")
    assert s["report"]["returned"] == {"item": "firearm-magazine", "count": 10}
    assert slot(rt, AMMO, 1) == ("piercing-rounds-magazine", 5)
    assert main(rt) == {"firearm-magazine": 10}


def test_ammunition_without_a_gun_that_fires_it_is_refused(rt):
    give(rt, pistol=1, shotgun_shell=10, firearm_magazine=10)
    before = snapshot(rt)
    blocked(run(rt, "equip", item="firearm-magazine"), "no_gun_for_ammo")  # no gun at all
    run(rt, "equip", cid="e2", item="pistol")
    before = snapshot(rt)
    blocked(run(rt, "equip", cid="e3", item="shotgun-shell"), "no_gun_for_ammo")
    assert snapshot(rt) == before


def test_a_full_main_refuses_swapping_ammunition_and_changes_nothing(rt):
    give(rt, pistol=1, firearm_magazine=10, piercing_rounds_magazine=5)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="firearm-magazine")
    inv = rt.character.inventory
    inv.slots = 3  # holds the 5 piercing; two more stacks fill it, none free for the 10 magazines
    inv["items"]["iron-plate"], inv["items"]["coal"] = 1, 1
    inv["items"]["piercing-rounds-magazine"] = 250  # 2 stacks of 200: main is over-full
    before = snapshot(rt)
    blocked(run(rt, "equip", cid="e3", item="piercing-rounds-magazine", count=5), "inventory_full")
    assert snapshot(rt) == before


# ------------------------------------------------------------------ refusals

def test_no_item_and_not_equippable(rt):
    give(rt, iron_plate=5)
    before = snapshot(rt)
    assert blocked(run(rt, "equip", item="heavy-armor"), "no_item")["have"] == 0
    blocked(run(rt, "equip", cid="e2", item="iron-plate"), "not_equippable")
    assert snapshot(rt) == before


def test_bad_args(rt):
    for args in ({"item": "nonsense-item"}, {"item": "pistol", "count": 0}, {"item": 5}):
        r = rt.act("b", "equip", args)
        assert r["ok"] is False and r["error"] == "bad_args", r
    r = rt.act("b2", "unequip", {"slot": "hat"})
    assert r["ok"] is False and r["error"] == "bad_args"


def test_a_full_main_cannot_take_back_the_ammunition_or_gun(rt):
    give(rt, pistol=1, firearm_magazine=10)
    run(rt, "equip", item="pistol")
    run(rt, "equip", cid="e2", item="firearm-magazine")
    rt.character.inventory.slots = 1
    rt.character.inventory["items"]["iron-plate"] = 5
    before = snapshot(rt)
    blocked(run(rt, "unequip", cid="u1", slot="ammo"), "inventory_full")
    blocked(run(rt, "unequip", cid="u2", slot="gun"), "inventory_full")
    assert snapshot(rt) == before
    rt.character.inventory.slots = 1000
    s = run(rt, "unequip", cid="u3", slot="ammo")
    assert s["report"]["returned"] == {"item": "firearm-magazine", "count": 10}
    assert slot(rt, AMMO, 1) is None and main(rt)["firearm-magazine"] == 10


def test_unequip_an_empty_slot(rt):
    blocked(run(rt, "unequip", slot="armor"), "empty_slot")
    blocked(run(rt, "unequip", cid="u2", slot="gun", index=2), "empty_slot")


# ------------------------------------------------------------------ observe_self

def test_observe_self_lists_the_equipment_small(rt):
    s = rt.invoke("ap_observe_self")
    assert s["equipment"].get("armor") is None and len(s["equipment"]["guns"]) == 0
    give(rt, heavy_armor=1, pistol=1, submachine_gun=1, firearm_magazine=20)
    for i, item in enumerate(("heavy-armor", "pistol", "submachine-gun")):
        run(rt, "equip", cid=f"q{i}", item=item)
    run(rt, "equip", cid="q9", item="firearm-magazine", count=7)
    eq = rt.invoke("ap_observe_self")["equipment"]
    assert eq["armor"]["name"] == "heavy-armor"
    guns = [eq["guns"][i] for i in (0, 1)]
    assert [g["name"] for g in guns] == ["pistol", "submachine-gun"]
    assert guns[0]["ammo"]["name"] == "firearm-magazine" and guns[0]["ammo"]["count"] == 7
    assert guns[1].get("ammo") is None
    assert "grid" not in eq  # heavy armor has no equipment grid
    assert len(str(eq)) < 600


def test_observe_self_lists_the_armor_grid(rt):
    give(rt, heavy_armor=1)
    run(rt, "equip", item="heavy-armor")
    stack = rt.character.get_inventory(ARMOR)[1]
    stack.grid = rt.lua.eval("""{width = 4, height = 4, equipment = {
        {name = "solar-panel-equipment", shape = {width = 1, height = 1}},
        {name = "solar-panel-equipment", shape = {width = 1, height = 1}},
        {name = "battery-equipment", shape = {width = 1, height = 2}}}}""")
    eq = rt.invoke("ap_observe_self")["equipment"]
    assert eq["grid"]["equipment"]["solar-panel-equipment"] == 2
    assert eq["grid"]["equipment"]["battery-equipment"] == 1
    assert eq["grid"]["free_cells"] == 16 - 4
