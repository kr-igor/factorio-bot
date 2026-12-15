"""repair (actions/repair.lua) and damaged defences (damaged.lua: the buildings_damaged alert, the
damaged rows of area_status and the defence rating's sites), against the fake world with a small
repair model added here: while the character's repair_state is set at a damaged building within
reach, a player is attached and a repair pack is in the main inventory, the building gains 2
health per tick and a pack is used up per 20 health. A character no player controls is ignored,
as measured on 2.1.25."""
import pytest

from test_watch import events, settle, start

REPAIRING = r"""
local W = world
local c = W.character
W.repair_writes = 0
local mt = getmetatable(c)
local set = mt.__newindex
mt.__newindex = function(t, k, v)
  if k == "repair_state" then W.repair_writes = W.repair_writes + 1 end
  set(t, k, v)
end
local orig = W.step
W.step = function()
  orig()
  local rs = rawget(c, "repair_state")
  if not (rs and rs.repairing and rawget(c, "player") and c.valid) then return end
  local inv = c.get_main_inventory()
  if inv.get_item_count("repair-pack") <= 0 then return end
  for _, e in ipairs(W.entities) do
    if e.valid and e.position.x == rs.position.x and e.position.y == rs.position.y
       and e.max_health and e.health < e.max_health and c.can_reach_entity(e) then
      e.health = math.min(e.max_health, e.health + 2)
      W.repair_spent = (W.repair_spent or 0) + 2
      if W.repair_spent >= 20 then
        W.repair_spent = W.repair_spent - 20
        inv.remove({name = "repair-pack", count = 1})
      end
      return
    end
  end
end
"""


@pytest.fixture
def rp(rt):
    rt.lua.execute(REPAIRING)
    rt.character.player = rt.player
    return rt


def building(rt, unit, name, type_, x, y, health, max_health):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit, half=0.5)
    e.health = health
    e.max_health = max_health
    rt.lua.eval("function(e) e.get_health_ratio = function() return e.health / e.max_health end "
                "end")(e)
    return e


def packs(rt, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": "repair-pack", "count": n}))


def count(rt, name="repair-pack"):
    return int(rt.character.inventory.get_item_count(name))


def run(rt, cid, args, ticks=3000):
    r = rt.act(cid, "repair", args)
    assert r["ok"] is True, r
    answered = 0
    for _ in range(ticks):
        if rt.status(cid)["status"] != "running":
            break
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break
    return rt.status(cid)


def test_repairs_turrets_and_walls_first_then_the_rest_nearest_first(rp):
    packs(rp, 10)
    furnace = building(rp, 901, "stone-furnace", "furnace", 2, 2, 100, 200)
    wall = building(rp, 902, "stone-wall", "wall", 5, 0, 300, 350)
    turret = building(rp, 903, "gun-turret", "ammo-turret", 7, 0, 360, 400)
    order = []
    r = rp.act("r1", "repair", {"x": 0, "y": 0})
    assert r["ok"] is True
    for _ in range(400):
        rp.run_ticks(1)
        rs = rp.lua.eval("function(c) return rawget(c, 'repair_state') end")(rp.character)
        if rs is not None and rs.repairing:
            p = (rs.position.x, rs.position.y)
            if not order or order[-1] != p:
                order.append(p)
        if rp.status("r1")["status"] != "running":
            break
    s = rp.status("r1")
    assert s["status"] == "finished", s
    assert order == [(5, 0), (7, 0), (2, 2)]          # wall (nearest defence), turret, furnace
    assert (furnace.health, wall.health, turret.health) == (200, 350, 400)
    rep = s["report"]
    assert rep["repaired"] == 3 and rep["targets"] == 3 and rep["remaining_total"] == 0
    assert rep["health_restored"] == 190
    assert count(rp) == 10 - 9 and rep["packs_left"] == 1 and rep["packs_used"] == 9
    # the hand let go at the end
    rs = rp.lua.eval("function(c) return rawget(c, 'repair_state') end")(rp.character)
    assert rs.repairing is False


def test_walks_within_reach_first(rp):
    packs(rp, 5)
    t = building(rp, 903, "gun-turret", "ammo-turret", 30, 0, 380, 400)
    s = run(rp, "r1", {"x": 30, "y": 0})
    assert s["status"] == "finished", s
    assert t.health == 400
    assert rp.character.position.x >= 20
    assert s["report"]["walked"] > 0


def test_refusals(rp):
    building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    s = run(rp, "r1", {"x": 0, "y": 0})
    assert (s["status"], s["reason"]) == ("blocked", "no_repair_packs")
    packs(rp, 5)
    s = run(rp, "r2", {"x": 200, "y": 200})
    assert (s["status"], s["reason"]) == ("blocked", "nothing_damaged")
    assert rp.act("r3", "repair", {"x": 0})["ok"] is False
    assert rp.act("r4", "repair", {"x": 0, "y": 0, "radius": 100})["ok"] is False


def test_a_character_no_player_controls_is_refused_and_nothing_changes(rp):
    rp.character.player = None
    packs(rp, 5)
    t = building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    s = run(rp, "r1", {"x": 0, "y": 0})
    assert (s["status"], s["reason"]) == ("blocked", "cannot_repair")
    assert t.health == 100 and count(rp) == 5 and rp.world.repair_writes <= 1


def test_packs_running_out_blocks_with_what_is_left(rp):
    packs(rp, 2)
    t = building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    s = run(rp, "r1", {"x": 0, "y": 0})
    assert (s["status"], s["reason"]) == ("blocked", "no_repair_packs")
    assert t.health == 140 and count(rp) == 0
    rep = s["report"]
    assert rep["remaining_total"] == 1 and rep["remaining"][0]["health_pct"] == 35
    assert rep["packs_used"] == 2 and rep["health_restored"] == 40


def test_a_hit_on_the_character_stops_it_under_attack(rp):
    packs(rp, 10)
    building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    rp.act("r1", "repair", {"x": 0, "y": 0})
    rp.run_ticks(10)
    assert rp.status("r1")["status"] == "running"
    biter = rp.add_entity(name="small-biter", type="unit", x=4, y=4, half=0.5,
                          force=rp.lua.table_from({"name": "enemy"}))
    rp.m.fire("on_entity_damaged", entity=rp.character, final_damage_amount=5, cause=biter,
              force=rp.lua.table_from({"name": "enemy"}))
    rp.run_ticks(2)
    s = rp.status("r1")
    assert (s["status"], s["reason"]) == ("blocked", "under_attack")
    rs = rp.lua.eval("function(c) return rawget(c, 'repair_state') end")(rp.character)
    assert rs.repairing is False


# ----------------------------------------------------------------------------- damaged reads


def test_area_status_lists_damaged_defences(rp):
    building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    building(rp, 904, "stone-wall", "wall", 5, 0, 350, 350)
    building(rp, 905, "stone-wall", "wall", 6, 0, 175, 350)
    r = rp.invoke("ap_area_status", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
    d = r["damaged"]
    assert d["count"] == 2
    assert [w["unit_number"] for w in d["worst"]] == [903, 905]
    assert d["worst"][0] == {"name": "gun-turret", "unit_number": 903,
                             "position": {"x": 3, "y": 0}, "health_pct": 25}
    r = rp.invoke("ap_area_status", {"x1": 20, "y1": 20, "x2": 30, "y2": 30})
    assert "damaged" not in r


# ----------------------------------------------------------------------------- the alert


def checks(rt, n=3):
    out = []
    for _ in range(n):
        settle(rt, 1800)
        out += events(rt, "buildings_damaged")
    return out


def test_buildings_damaged_fires_once_after_the_attack_and_rearms_when_repaired(rp):
    start(rp)
    t = building(rp, 903, "gun-turret", "ammo-turret", 40, 10, 100, 400)
    building(rp, 904, "stone-wall", "wall", 42, 10, 300, 350)      # 85%: not under half
    ev = checks(rp)
    assert len(ev) == 1
    e = ev[0]
    assert e["count"] == 1 and e["worst"][0]["unit_number"] == 903
    assert e["worst"][0]["health_pct"] == 25 and e["places"] == [{"place": {"x": 48, "y": 16},
                                                                  "count": 1}]
    assert checks(rp, 3) == []                       # not again before the reminder
    t.health = 400                                    # repaired: re-armed
    checks(rp, 2)
    t.health = 150
    assert len(checks(rp, 2)) == 1


def test_buildings_damaged_waits_while_the_attack_goes_on(rp):
    start(rp)
    t = building(rp, 903, "gun-turret", "ammo-turret", 40, 10, 100, 400)
    biter = rp.add_entity(name="small-biter", type="unit", x=44, y=10, half=0.5,
                          force=rp.lua.table_from({"name": "enemy"}))
    out = []
    for _ in range(6):                               # hit every 600 ticks: the attack goes on
        rp.m.fire("on_entity_damaged", entity=t, final_damage_amount=5, cause=biter,
                  force=rp.lua.table_from({"name": "enemy"}))
        settle(rp, 600)
        out += events(rp, "buildings_damaged")
    assert out == []
    assert len(checks(rp, 3)) == 1                   # quiet for 30 s: now it is news
