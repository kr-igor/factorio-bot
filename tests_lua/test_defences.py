"""defences.lua: the defences_low alert for every kind of turret, found by type."""
from test_watch import events, settle, start


def turret(rt, unit, name, type_, x, y, code=""):
    """A turret of the run's force; `code` (Lua, with `e`) sets its supply."""
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit)
    rt.lua.eval("function(e) " + code + " end")(e)
    return e


AMMO = """
  local inv = world.new_inventory()
  inv.slots = 1
  %s
  e.get_inventory = function(i) return inv end
  e.prototype.automated_ammo_count = 10
  e.prototype.attack_parameters = {ammo_categories = {"bullet"}}
"""


def gun(rt, unit, x, y, ammo=0):
    fill = f'inv.items["firearm-magazine"] = {ammo}' if ammo else ""
    return turret(rt, unit, "gun-turret", "ammo-turret", x, y, AMMO % fill)


def set_ammo(rt, t, n):
    rt.lua.eval("function(e) e.get_inventory(7).items['firearm-magazine'] = "
                f"{n or 'nil'} end")(t)


def checks(rt, n=3):
    """n defence checks (600 ticks apart), the events of all of them."""
    out = []
    for _ in range(n):
        settle(rt, 600)
        out += events(rt, "defences_low")
    return out


def test_empty_gun_turret_alerts_a_full_one_does_not(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    gun(rt, 9002, 42, 10, ammo=10)
    ev = checks(rt)
    assert len(ev) == 1
    e = ev[0]
    assert (e["count"], e["empty"]) == (1, 1) and len(e["groups"]) == 1
    g = e["groups"][0]
    assert g["kind"] == {"name": "gun-turret", "type": "ammo-turret"}
    assert g["worst"] == [{"position": {"x": 40, "y": 10}, "have": 0, "full": 10, "unit": "ammo"}]
    assert "firearm-magazine" in g["needs"]["ammo"]
    assert g["place"] == {"x": 48, "y": 16}


def test_a_dip_for_one_check_is_not_news_and_a_low_one_is_reported_once(rt):
    start(rt)
    t = gun(rt, 9001, 40, 10, ammo=10)
    settle(rt, 600)
    set_ammo(rt, t, 0)
    settle(rt, 600)                                   # low for one check only
    set_ammo(rt, t, 10)
    assert checks(rt, 3) == []
    set_ammo(rt, t, 2)
    assert len(checks(rt, 3)) == 1                    # 2 of 10 is low (< 25%): once
    assert checks(rt, 5) == []                        # still low: not again before the reminder


def test_hysteresis_a_barely_lifted_defence_stays_low_until_half_full(rt):
    start(rt)
    t = gun(rt, 9001, 40, 10, ammo=1)
    assert len(checks(rt, 3)) == 1
    set_ammo(rt, t, 3)
    checks(rt, 2)                                     # 30%: lifted, but not to 50%
    set_ammo(rt, t, 1)
    assert checks(rt, 3) == []                        # never recovered, so not new
    set_ammo(rt, t, 6)
    checks(rt, 2)                                     # recovered
    set_ammo(rt, t, 0)
    assert len(checks(rt, 3)) == 1                    # low again: news again


def test_reminder_after_a_long_time_still_low(rt):
    start(rt)
    gun(rt, 9001, 40, 10, ammo=0)
    assert len(checks(rt, 3)) == 1
    assert len(checks(rt, 35)) == 1                   # 5 minutes later, still empty


def test_unpowered_laser_turret_alerts_a_powered_one_does_not(rt):
    start(rt)
    laser = """
      e.prototype.electric_energy_source_prototype = {buffer_capacity = 801000}
      e.energy = %s
      e.electric_network_id = %s
    """
    turret(rt, 9003, "laser-turret", "electric-turret", 60, 10, laser % ("0", "nil"))
    turret(rt, 9004, "laser-turret", "electric-turret", 62, 10, laser % ("801000", "7"))
    ev = checks(rt)
    assert len(ev) == 1 and ev[0]["count"] == 1
    g = ev[0]["groups"][0]
    assert g["kind"] == {"name": "laser-turret", "type": "electric-turret"}
    assert g["worst"][0]["no_network"] is True and g["worst"][0]["position"] == {"x": 60, "y": 10}
    assert g["needs"] == {"power": True}


def test_electric_turret_on_a_network_with_a_drained_buffer_alerts(rt):
    start(rt)
    turret(rt, 9003, "tesla-turret", "electric-turret", 60, 10, """
      e.prototype.electric_energy_source_prototype = {buffer_capacity = 1000}
      e.energy = 100
      e.electric_network_id = 3
    """)
    ev = checks(rt)
    assert len(ev) == 1
    assert ev[0]["groups"][0]["worst"][0] == {
        "position": {"x": 60, "y": 10}, "have": 100, "full": 1000, "unit": "J"}


FLUID = """
  local boxes = {%s}
  e.fluidbox = setmetatable({get_capacity = function(i) return 100 end},
    {__len = function() return 1 end, __index = function(t, i) return boxes[i] end})
  e.prototype.attack_parameters = {fluids = {{type = "crude-oil"}, {type = "fluoroketone-cold"}}}
"""


def test_flamethrower_turret_low_on_fluid(rt):
    start(rt)
    turret(rt, 9005, "flamethrower-turret", "fluid-turret", 80, 10,
           FLUID % '{name = "crude-oil", amount = 10}')
    turret(rt, 9006, "flamethrower-turret", "fluid-turret", 82, 10,
           FLUID % '{name = "crude-oil", amount = 90}')
    ev = checks(rt)
    assert len(ev) == 1 and ev[0]["count"] == 1
    g = ev[0]["groups"][0]
    assert g["kind"]["type"] == "fluid-turret"
    assert g["worst"][0]["have"] == 10 and g["worst"][0]["full"] == 100
    assert g["worst"][0]["unit"] == "fluid"
    assert g["needs"] == {"fluids": ["crude-oil", "fluoroketone-cold"]}


def test_empty_fluidbox_counts_as_empty(rt):
    start(rt)
    turret(rt, 9005, "flamethrower-turret", "fluid-turret", 80, 10, FLUID % "")
    ev = checks(rt)
    assert ev[0]["empty"] == 1


def test_artillery_turret_empty(rt):
    start(rt)
    rt.lua.execute("prototypes.item['artillery-shell'] = {name = 'artillery-shell', type = 'ammo',"
                   " stack_size = 1, ammo_category = {name = 'artillery-shell'}}")
    turret(rt, 9007, "artillery-turret", "artillery-turret", 100, 10, """
      local inv = world.new_inventory()
      inv.slots = 1
      e.get_inventory = function(i) return i == defines.inventory.artillery_turret_ammo and inv end
      e.prototype.automated_ammo_count = 10
      e.prototype.attack_parameters = {ammo_categories = {"artillery-shell"}}
    """)
    ev = checks(rt)
    g = ev[0]["groups"][0]
    assert g["kind"]["type"] == "artillery-turret"
    assert g["worst"][0]["full"] == 1                  # one shell fills the one slot
    assert g["needs"] == {"ammo": ["artillery-shell"]}


def test_groups_by_place_and_kind_and_caps_the_worst(rt):
    start(rt)
    for i in range(5):
        gun(rt, 9100 + i, 40 + i, 10, ammo=0)          # one cell
    gun(rt, 9200, 300, 10, ammo=0)                     # another place
    ev = checks(rt)
    assert len(ev) == 1 and ev[0]["count"] == 6
    groups = ev[0]["groups"]
    assert [g["count"] for g in groups] == [5, 1]
    assert len(groups[0]["worst"]) == 3


def test_other_forces_and_unknown_types_are_ignored(rt):
    start(rt)
    t = gun(rt, 9001, 40, 10, ammo=0)
    rt.lua.eval("function(e) e.force = {name = 'enemy'} end")(t)
    turret(rt, 9002, "mystery-turret", "turret", 44, 10, "")
    assert checks(rt) == []
