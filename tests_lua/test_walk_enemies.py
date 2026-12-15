"""walk_to and the known enemy bases (scripts/danger.lua): zones, detours, refusals, the override,
the unarmed warning and the cache, against the fake world (everything charted unless
world.uncharted says otherwise)."""
import math

import pytest

ENEMY = r"""
world.enemy = { name = "enemy" }
prototypes.entity["medium-worm-turret"] = { name = "medium-worm-turret", type = "turret",
                                            attack_parameters = { range = 30 } }
"""


@pytest.fixture
def ew(rt):
    rt.lua.execute(ENEMY)
    return rt


def enemy(rt, name, type_, x, y):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, half=1, force=rt.world.enemy)
    rt.world.next_unit += 1
    e.unit_number = rt.world.next_unit
    return e


def spawner(rt, x, y):
    return enemy(rt, "biter-spawner", "unit-spawner", x, y)


def danger(rt):
    return rt.lua.globals().require("scripts.danger")


def zones(rt):
    z = danger(rt).zones(rt.world.force, rt.world.surface)
    return [z[i] for i in range(1, len(z) + 1)]


def drive(rt, n):
    """n ticks; every new path request is answered with the straight line to its goal."""
    answered = getattr(rt, "_answered", 0)
    for _ in range(n):
        reqs = rt.path_requests()
        while answered < len(reqs):
            g = reqs[answered].params.goal
            rt.path_found([(g.x, g.y)], request=answered + 1)
            answered += 1
        if rt.run_ticks(1) == 0:
            break
    rt._answered = answered


def report(rt, cid="c1"):
    return rt.status(cid)


# ----------------------------------------------------------------------------- zones

def test_zones_radius_by_kind_and_worm_range_from_the_prototype(ew):
    spawner(ew, 100, 0)
    enemy(ew, "medium-worm-turret", "turret", 110, 10)
    enemy(ew, "small-worm-turret", "turret", 300, 300)  # no prototype range: the default
    zs = sorted(zones(ew), key=lambda z: z.x)
    assert [z.r for z in zs] == [40, 38, 38]  # spawner 40; worm range 30 + 8; default 30 + 8
    same = ew.lua.eval("rawequal")
    assert same(zs[0].base, zs[1].base) and not same(zs[2].base, zs[0].base)
    b = zs[0].base
    assert b.spawners == 1 and b.worms == 1


def test_only_charted_enemies_are_known(ew):
    ew.world.uncharted["3,0"] = True  # x 96..128
    spawner(ew, 100, 0)
    assert zones(ew) == []


def test_own_turrets_are_not_zones(ew):
    ew.add_entity(name="gun-turret", type="ammo-turret", x=50, y=0)
    assert zones(ew) == []


# ----------------------------------------------------------------------------- walking

def test_a_clear_route_walks_straight(ew):
    spawner(ew, 100, 200)
    assert ew.act("c1", "walk_to", {"x": 50, "y": 0})["ok"]
    (req,) = ew.path_requests()
    assert req.params.goal.x == 50
    drive(ew, 400)
    s = report(ew)
    assert s["status"] == "finished" and "detour" not in s["report"]


def test_a_route_through_a_nest_detours_around_it(ew):
    spawner(ew, 60, 0)
    assert ew.act("c1", "walk_to", {"x": 120, "y": 0})["ok"]
    first = ew.path_requests()[0].params.goal
    assert (first.x, first.y) != (120, 0)
    drive(ew, 3000)
    s = report(ew)
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["detour"]["bases"][0]["spawners"] == 1 and r["detour"]["extra"] > 0
    assert math.hypot(r["position"]["x"] - 120, r["position"]["y"]) <= 1
    assert min(math.hypot(x - 60, y) for x, y in ew.positions()) >= 40
    assert len(ew.path_requests()) >= 2  # one path per leg
    assert any(e["event"] == "enemy_detour" for e in s["events"])


def test_goal_inside_a_zone_is_refused(ew):
    spawner(ew, 100, 0)
    assert ew.act("c1", "walk_to", {"x": 90, "y": 0})["ok"]
    s = report(ew)
    assert s["status"] == "blocked" and s["reason"] == "goal_in_enemy_zone"
    assert s["report"]["base"]["center"] == {"x": 100, "y": 0}
    assert ew.path_requests() == [] and ew.game.tick_paused


def test_through_enemies_walks_anyway(ew):
    spawner(ew, 100, 0)
    out = ew.act("c0", "walk_to", {"x": 90, "y": 0, "through_enemies": "yes"})
    assert out["ok"] is False and out["error"] == "bad_args"
    assert ew.act("c1", "walk_to", {"x": 90, "y": 0, "through_enemies": True})["ok"]
    (req,) = ew.path_requests()
    assert req.params.goal.x == 90


def test_a_detour_too_long_is_refused_with_waypoints(ew):
    # a wall of nests across the way: around it is far longer than twice the straight line
    for y in range(-300, 301, 25):
        spawner(ew, 60, y)
    assert ew.act("c1", "walk_to", {"x": 120, "y": 0})["ok"]
    s = report(ew)
    assert s["status"] == "blocked" and s["reason"] == "enemy_on_route", s
    r = s["report"]
    assert r["bases"][0]["spawners"] == 25 and r["bases"][0]["distance"] == 0
    assert ew.path_requests() == []
    assert "waypoints" in r and r["waypoints"][-1] == {"x": 120, "y": 0}


def test_a_game_path_into_a_zone_gets_a_waypoint_pushed_out(ew):
    spawner(ew, 60, 50)  # clear of the straight line (50 - 40 = 10 tiles off)
    assert ew.act("c1", "walk_to", {"x": 120, "y": 0})["ok"]
    (req,) = ew.path_requests()
    assert req.params.goal.x == 120
    ew.path_found([(60, 20), (120, 0)])  # the game's path bends into the nest's reach
    reqs = ew.path_requests()
    assert len(reqs) == 2
    w = reqs[1].params.goal
    assert math.hypot(w.x - 60, w.y - 50) >= 40 + 5
    ew._answered = 1
    drive(ew, 3000)
    s = report(ew)
    assert s["status"] == "finished" and s["report"]["detour"]["bases"][0]["spawners"] == 1


def test_repeated_paths_into_a_zone_end_blocked(ew):
    spawner(ew, 60, 50)
    assert ew.act("c1", "walk_to", {"x": 120, "y": 0})["ok"]
    for _ in range(5):
        ew.path_found([(60, 45), (120, 0)])
    s = report(ew)
    assert s["status"] == "blocked" and s["reason"] == "enemy_on_route"


def test_a_start_inside_a_zone_may_walk_out(ew):
    spawner(ew, 20, 0)
    assert ew.act("c1", "walk_to", {"x": -60, "y": 0})["ok"]
    (req,) = ew.path_requests()
    assert req.params.goal.x == -60


def test_other_walks_ignore_enemies(ew):
    # attack_base and the like walk with walk.lua directly: no zones
    walk = ew.lua.globals().require("scripts.actions.walk")
    assert walk.chunk_problem is not None
    spawner(ew, 100, 0)
    slot = ew.lua.table_from({})
    ctx = ew.lua.table_from({"character": ew.character, "slot": slot,
                             "note": ew.lua.eval("function() end")})
    assert walk.start(ctx, ew.lua.table_from({"x": 90, "y": 0})) is None
    assert len(ew.path_requests()) == 1


# ----------------------------------------------------------------------------- the warning

def test_unarmed_near_a_base_is_warned(ew):
    spawner(ew, 100, 45)
    assert ew.act("c1", "walk_to", {"x": 200, "y": 0})["ok"]
    drive(ew, 1500)
    s = report(ew)
    assert s["status"] == "finished" and "no gun" in s["report"]["warning"]


def test_armed_is_not_warned(ew):
    g = ew.character.get_inventory(4)
    g[1].set_stack(ew.lua.table_from({"name": "submachine-gun", "count": 1}))
    a = ew.character.get_inventory(5)
    a[1].set_stack(ew.lua.table_from({"name": "firearm-magazine", "count": 5}))
    ew.lua.execute('prototypes.item["firearm-magazine"].ammo_category = { name = "bullet" }')
    spawner(ew, 100, 45)
    assert ew.act("c1", "walk_to", {"x": 200, "y": 0})["ok"]
    drive(ew, 1500)
    assert "warning" not in report(ew)["report"]


def test_far_from_bases_and_charted_edges_no_warning(ew):
    assert ew.act("c1", "walk_to", {"x": 20, "y": 0})["ok"]
    drive(ew, 300)
    assert "warning" not in report(ew)["report"]


# ----------------------------------------------------------------------------- the cache

def test_cache_reads_once_then_follows_events(ew):
    calls = {"full": 0}
    surf = ew.world.surface
    orig = surf.find_entities_filtered

    def counting(f):
        if f.area is None and f.type is not None and f.position is None:
            calls["full"] += 1
        return orig(f)
    surf.find_entities_filtered = counting
    s1 = spawner(ew, 100, 0)
    assert len(zones(ew)) == 1 and calls["full"] == 1
    assert len(zones(ew)) == 1 and calls["full"] == 1  # cached
    # a nest the cache does not know until its chunk is charted (no event: not seen)
    spawner(ew, 200, 0)
    assert len(zones(ew)) == 1
    ew.m.fire("on_chunk_charted", position=ew.lua.table_from({"x": 6, "y": 0}),
              surface_index="nauvis", force=ew.world.force)
    assert len(zones(ew)) == 2 and calls["full"] == 1  # one chunk read, not the map
    # a base the biters built
    s3 = spawner(ew, 300, 0)
    ew.m.fire("on_biter_base_built", entity=s3)
    assert len(zones(ew)) == 3
    # a nest that died
    s1.valid = False
    ew.m.fire("on_entity_died", entity=s1)
    assert len(zones(ew)) == 2
    # the full read again after FULL_TICKS
    ew.game.tick = ew.game.tick + 18000
    zones(ew)
    assert calls["full"] == 2
