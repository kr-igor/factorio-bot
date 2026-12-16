"""repair (actions/repair.lua) and damaged defences (damaged.lua: the buildings_damaged alert, the
damaged rows of area_status and the defence rating's sites), against the fake world. The repair
pack is modelled as on 2.1.25 (speed 2, durability 300, LuaItemStack.durability and
drain_durability, which removes a used-up pack); a stone wall's repair_speed_modifier is 2. The
game's rule the mod applies: 1 durability a tick, speed x modifier health per durability."""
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
local FULL = 300
prototypes.item["repair-pack"] = {name = "repair-pack", type = "repair-tool", stack_size = 100,
                                  speed = 2, get_durability = function() return FULL end}
local inv = c.get_main_inventory()
-- one stack of repair packs (the slot view packs() reads and find_item_stack returns)
local S = {name = "repair-pack", durability = FULL, quality = {name = "normal"},
           prototype = prototypes.item["repair-pack"]}
W.pack_stack = S
setmetatable(S, {__index = function(t, k)
  local n = inv.items["repair-pack"] or 0
  if k == "count" then return n end
  if k == "valid_for_read" then return n > 0 end
  return nil
end})
S.drain_durability = function(d)
  W.drained = (W.drained or 0) + d
  while d > 0 and (inv.items["repair-pack"] or 0) > 0 do
    if d < rawget(S, "durability") then
      rawset(S, "durability", rawget(S, "durability") - d)
      d = 0
    else
      d = d - rawget(S, "durability")
      inv.remove({name = "repair-pack", count = 1})
      rawset(S, "durability", FULL)
    end
  end
end
rawset(inv, 1, S)
local find = inv.find_item_stack
inv.find_item_stack = function(item)
  local name = type(item) == "table" and item.name or item
  if name == "repair-pack" then
    if (inv.items[name] or 0) > 0 then return S end
    return nil
  end
  return find(item)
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
    if type_ == "wall":
        e.prototype.repair_speed_modifier = 2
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
    # 100 / 2 + 50 / 4 + 40 / 2 = 82.5 durability of the 3000 the 10 packs hold
    assert rp.world.drained == pytest.approx(82.5)
    assert count(rp) == 10 and rep["packs_left"] == 10
    assert rp.world.pack_stack.durability == pytest.approx(217.5)
    assert rep["packs_used"] == pytest.approx(0.28, abs=0.011)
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


def test_health_per_tick_and_durability_per_tick_follow_the_game_rule(rp):
    packs(rp, 3)
    t = building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    w = building(rp, 904, "stone-wall", "wall", 3, 1, 100, 350)
    r = rp.act("r1", "repair", {"x": 3, "y": 0})
    assert r["ok"] is True
    seen = []
    for _ in range(400):
        if rp.status("r1")["status"] != "running":
            break
        before, drained = (t.health, w.health), rp.world.drained or 0
        rp.run_ticks(1)
        seen.append((t.health - before[0], w.health - before[1],
                     (rp.world.drained or 0) - drained))
    work = [d for d in seen if d != (0, 0, 0)]
    # the turret first (nearer): 2 health a tick (speed 2 x modifier 1) for 1 durability a tick,
    # 150 ticks; then the wall: 4 a tick (its modifier is 2), 62 ticks and a half tick's worth
    assert work[:150] == [(2, 0, 1)] * 150, work[:5]
    assert work[150:212] == [(0, 4, 1)] * 62, work[150:155]
    assert work[212:] == [(0, 2, 0.5)]
    s = rp.status("r1")
    assert s["status"] == "finished", s
    assert (t.health, w.health) == (400, 350)
    # 250 / 4 + 300 / 2 = 212.5 durability: the top pack of the 3 is part used, none gone
    assert rp.world.drained == pytest.approx(212.5)
    assert count(rp) == 3 and rp.world.pack_stack.durability == pytest.approx(87.5)
    assert s["report"]["health_restored"] == 550


def test_a_character_no_player_controls_repairs_the_same(rp):
    rp.character.player = None
    packs(rp, 5)
    t = building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 400)
    s = run(rp, "r1", {"x": 0, "y": 0})
    assert s["status"] == "finished", s
    assert t.health == 400 and count(rp) == 5
    assert rp.world.drained == pytest.approx(150)
    assert rp.world.pack_stack.durability == pytest.approx(150)


def test_packs_running_out_blocks_with_what_is_left(rp):
    packs(rp, 1)
    t = building(rp, 903, "gun-turret", "ammo-turret", 3, 0, 100, 1000)
    s = run(rp, "r1", {"x": 0, "y": 0})
    assert (s["status"], s["reason"]) == ("blocked", "no_repair_packs")
    assert t.health == 700 and count(rp) == 0            # one pack: 300 durability, 600 health
    rep = s["report"]
    assert rep["remaining_total"] == 1 and rep["remaining"][0]["health_pct"] == 70
    assert rep["packs_used"] == 1 and rep["health_restored"] == 600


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
