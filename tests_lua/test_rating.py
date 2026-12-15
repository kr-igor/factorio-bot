"""rating.lua: the defence rating's damage and verdict math, the unit mix and evolution trend,
site clustering, the polluted-nest selection and the alerts' debounce."""
import pytest

# The numbers below are the prototypes' (2.1.25): gun turret, firearm magazine, small and medium
# biter, stone wall. The tests build them as plain tables; rating.lua reads them from prototypes.
GUN_AP = {"cooldown": 6, "damage_modifier": 1, "range": 18}
FIREARM = {"action": [{"type": "direct", "action_delivery": [{"type": "instant", "target_effects": [
    {"type": "create-entity", "entity_name": "explosion-hit"},
    {"type": "damage", "damage": {"amount": 5, "type": "physical"}}]}]}]}
PIERCING = {"action": [{"type": "direct", "action_delivery": [{"type": "instant", "target_effects": [
    {"type": "damage", "damage": {"amount": 8, "type": "physical"}}]}]}]}
BITE = {"action": [{"type": "direct", "action_delivery": [{"type": "instant", "target_effects": [
    {"type": "damage", "damage": {"amount": 7, "type": "physical"}}]}]}]}
MEDIUM_BITE = {"action": [{"type": "direct", "action_delivery": [{"type": "instant",
               "target_effects": [{"type": "damage", "damage": {"amount": 15, "type": "physical"}}]}]}]}
MEDIUM_RES = {"physical": {"decrease": 4, "percent": 0.1}, "explosion": {"decrease": 0, "percent": 0.1}}
WALL_RES = {"physical": {"decrease": 3, "percent": 0.2}}
BITER_SPAWNER = [
    {"unit": "small-biter", "spawn_points": [{"evolution_factor": 0, "weight": 0.3},
                                             {"evolution_factor": 0.6, "weight": 0}]},
    {"unit": "medium-biter", "spawn_points": [{"evolution_factor": 0.2, "weight": 0},
                                              {"evolution_factor": 0.6, "weight": 0.3},
                                              {"evolution_factor": 0.7, "weight": 0.1}]},
    {"unit": "big-biter", "spawn_points": [{"evolution_factor": 0.5, "weight": 0},
                                           {"evolution_factor": 1, "weight": 0.4}]},
]


@pytest.fixture
def rating(require_mod):
    return require_mod("scripts.rating")


@pytest.fixture
def L(lua):
    def conv(v):
        if isinstance(v, dict):
            return lua.table_from({k: conv(x) for k, x in v.items()})
        if isinstance(v, list):
            return lua.table_from([conv(x) for x in v])
        return v
    return conv


def gun(rating, L, ammo=FIREARM, bonus=None):
    return rating.weapon(L(GUN_AP), L(ammo), L({}), L(bonus or {}))


def unit(rating, L, name, hp, res, speed, rng, bite, cooldown=35):
    return L({"name": name, "hp": hp, "res": res, "speed": speed, "range": rng,
              "w": dict(rating.weapon(L({"cooldown": cooldown, "range": rng}), L(bite), L({}),
                                      L({})))})


def small(rating, L):
    return unit(rating, L, "small-biter", 15, {}, 12, 1, BITE)


def medium(rating, L):
    return unit(rating, L, "medium-biter", 75, MEDIUM_RES, 14.4, 1, MEDIUM_BITE)


# ------------------------------------------------------------------ damage

def test_resistance_is_applied_as_the_game_does(rating):
    assert rating.after_resist(5, None) == 5
    r = {"decrease": 4, "percent": 0.1}
    assert rating.after_resist(5, r) == pytest.approx(0.9)            # (5 - 4) x 0.9
    big = {"decrease": 8, "percent": 0.1}
    assert rating.after_resist(5, big) == pytest.approx(0.9 / 5)       # 1 / (2 + 8 - 5) x 0.9


def test_a_gun_turret_with_firearm_magazines_and_the_force_bonuses(rating, L):
    w = gun(rating, L)
    assert w.per_s == pytest.approx(10) and w.range == 18
    assert rating.dps(w, None) == pytest.approx(50)
    w = gun(rating, L, bonus={"damage": 0.1, "speed": 0.2, "turret": 0.1})
    assert rating.dps(w, None) == pytest.approx(5 * 1.1 * 1.1 * 12)
    eff, raw = rating.hit(gun(rating, L), L(MEDIUM_RES))
    assert (eff, raw) == (pytest.approx(0.9), 5)


def test_beams_streams_and_stickers_come_from_the_mod_data(rating, L):
    named = L({"laser-beam": {"damage": {"laser": 10}},
               "flame-stream": {"damage": {"fire": 3}, "creates": ["fire-sticker"]},
               "fire-sticker": {"per_tick": {"fire": 2}, "interval": 10}})
    beam = L({"action": [{"type": "direct", "action_delivery": [{"type": "beam",
                                                                 "beam": "laser-beam"}]}]})
    w = rating.weapon(L({"cooldown": 40, "damage_modifier": 2, "range": 24}), beam, named, L({}))
    assert rating.dps(w, None) == pytest.approx(20 * 1.5)                 # one hit per shot
    stream = L({"action": [{"type": "direct", "action_delivery": [{"type": "stream",
                                                                   "stream": "flame-stream"}]}]})
    w = rating.weapon(L({"cooldown": 4, "range": 30}), stream, named, L({}))
    assert rating.dps(w, None) == pytest.approx(3 * 15 + 2 * 6)          # shots + the sticker
    assert rating.dps(w, L({"fire": {"decrease": 0, "percent": 1}})) == 0


# ------------------------------------------------------------------ units and evolution

def test_the_unit_mix_and_the_next_tier_follow_the_spawn_tables(rating, L):
    sp = L([{"units": BITER_SPAWNER, "n": 1}])
    assert rating.weight(L(BITER_SPAWNER[1]["spawn_points"]), 0.4) == pytest.approx(0.15)
    mix = {x.name: x.share for x in rating.mix(sp, 0.3).values()}
    assert mix == {"small-biter": pytest.approx(2 / 3), "medium-biter": pytest.approx(1 / 3)}
    assert {x.name for x in rating.mix(sp, 0.1).values()} == {"small-biter"}
    th = rating.thresholds(sp)
    assert [(t.at, list(t.units.values())) for t in th.values()] == [
        (0.2, ["medium-biter"]), (0.5, ["big-biter"])]
    assert rating.next_tier(th, 0.3).at == 0.5 and rating.next_tier(th, 0.6) is None


def test_the_evolution_trend_and_eta(rating, L):
    samples = [{"tick": i * 3600, "f": 0.4 + 0.001 * i} for i in range(10)]
    assert rating.trend(L(samples[:4])) is None                           # under 5 minutes
    per_hour = rating.trend(L(samples))
    assert per_hour == pytest.approx(0.06)
    assert rating.eta_minutes(0.44, per_hour, 0.5) == pytest.approx(60)
    assert rating.eta_minutes(0.44, 0, 0.5) is None
    old = [{"tick": 0, "f": 0.1}] + [{"tick": 300000 + i * 3600, "f": 0.3} for i in range(10)]
    assert rating.trend(L(old)) == pytest.approx(0)                       # only the last hour


# ------------------------------------------------------------------ sites and verdicts

def test_turrets_chained_within_the_link_are_one_site(rating, L):
    pts = [(0, 0), (20, 0), (40, 0), (100, 0), (100, 30)]
    groups = rating.cluster(L([{"position": {"x": x, "y": y}, "id": i}
                               for i, (x, y) in enumerate(pts)]), 24)
    ids = sorted(sorted(r.id for r in g.values()) for g in groups.values())
    assert ids == [[0, 1, 2], [3], [4]]


def test_verdicts_against_small_and_medium_biters(rating, L):
    turret = L([{"hp": 400, "n": 1}])
    four = L([{"w": gun(rating, L), "n": 4, "label": "gun-turret with firearm-magazine"}])
    v = rating.verdict(four, L([{"share": 1, "unit": small(rating, L)}]), turret)
    assert v.verdict == "holds" and v.beats > 40 and v.vs == "small-biter"
    v = rating.verdict(four, L([{"share": 1, "unit": medium(rating, L)}]), turret)
    assert v.verdict == "outgunned" and v.beats < 8 and v.vs == "medium-biter"
    text = rating.reason(v, None)
    assert "physical resistance 4/10%, 0.9 of 5 damage per shot" in text
    assert "stronger ammo" in text
    assert "piercing-rounds-magazine" in rating.reason(
        v, L(["piercing-rounds-magazine (3.6 per shot)"]))
    # piercing ammo and walls in front lift it
    pierce = L([{"w": gun(rating, L, PIERCING), "n": 4, "label": "x"}])
    better = rating.verdict(pierce, L([{"share": 1, "unit": medium(rating, L)}]), turret)
    walled = rating.verdict(pierce, L([{"share": 1, "unit": medium(rating, L)}]),
                            L([{"hp": 400, "n": 1}, {"hp": 350, "n": 6, "res": WALL_RES}]))
    assert v.beats < better.beats < walled.beats and walled.verdict == "holds"


def test_a_site_that_cannot_shoot_is_outgunned(rating, L):
    v = rating.verdict(L([]), L([{"share": 1, "unit": small(rating, L)}]), L([{"hp": 400}]))
    assert v.beats == 0 and v.verdict == "outgunned"
    assert "nothing here can shoot" in rating.reason(v, None)


# ------------------------------------------------------------------ the polluted nests

def test_only_charted_spawners_in_polluted_chunks_near_buildings_absorb(rt):
    lua = rt.lua
    lua.execute("world.enemy = {name = 'enemy'}")
    rating = lua.eval("require('scripts.rating')")

    def spawner(x, y):
        e = rt.add_entity(name="biter-spawner", type="unit-spawner", x=x, y=y,
                          force=rt.world.enemy, unit_number=None)
        rt.world.next_unit += 1
        e.unit_number = rt.world.next_unit
        return e

    near = spawner(100, 10)                     # chunk (3, 0): polluted, a turret 60 tiles away
    clean = spawner(70, 70)                     # chunk (2, 2): no pollution
    far = spawner(1200, 10)                     # chunk (37, 0): polluted, nothing within 1024
    worm = rt.add_entity(name="medium-worm-turret", type="turret", x=104, y=12,
                         force=rt.world.enemy, unit_number=7001)
    rt.add_entity(name="gun-turret", type="ammo-turret", x=40, y=10, unit_number=7002)
    rt.world.pollution["3,0"] = 50
    rt.world.pollution["37,0"] = 50
    out = rating.absorbing(rt.world.force, rt.world.surface,
                           lua.table_from([near, clean, far]), 0.5)
    nests = list(out.values())
    assert len(nests) == 1
    n = nests[0]
    assert (n.place.x, n.place.y, n.spawners, n.worms) == (100, 10, 1, 1)
    assert n.distance == 60 and n.nearest_building.name == "gun-turret"
    assert n.threat.score == pytest.approx(1 + 4 * 0.5 + 3)                # a medium worm: 3
    assert worm.valid
    rt.world.uncharted["3,0"] = True                                       # not charted: unseen
    n2 = list(rating.absorbing(rt.world.force, rt.world.surface,
                               lua.table_from([near]), 0.5).values())
    assert n2 and n2[0].worms == 0                                          # its worm is hidden


# ------------------------------------------------------------------ the alerts' debounce

class Alerts:
    def __init__(self, lua, rating):
        self.lua, self.rating = lua, rating
        self.st = lua.table_from({})
        self.out = lua.eval("{}")
        self.push = lua.eval("function(t) return function(e) t[#t + 1] = e end end")(self.out)
        self.tick = 0

    def check(self, snap, step=3600):
        self.tick += step
        n = len(self.out)
        self.rating.alerts(self.st, snap, self.tick, self.push)
        return [self.out[i] for i in range(n + 1, len(self.out) + 1)]


def site(L, verdict, beats, ahead=None, attack=None, units=(1, 2)):
    s = {"units": list(units), "place": {"x": 10, "y": 0}, "verdict": verdict, "beats": beats,
         "vs": "medium-biter", "reason": "r", "turrets": {"gun-turret": 2}}
    if ahead:
        s["in_30_min"] = {"verdict": ahead, "beats": 3}
    if attack:
        s["under_attack"] = True
    return s


def snap(L, sites=(), nests=(), f=0.3, per_hour=None, th=()):
    return L({"factor": f, "per_hour": per_hour, "thresholds": list(th), "sites": list(sites),
              "nests": list(nests)})


def test_defence_outgunned_is_confirmed_raised_once_reminded_and_rearmed(rating, lua, L):
    a = Alerts(lua, rating)
    out = [site(L, "outgunned", 4)]
    assert a.check(snap(L, out)) == []                                   # one check: not yet
    ev = a.check(snap(L, out))
    assert len(ev) == 1 and ev[0].event == "defence_outgunned" and ev[0].count == 1
    assert ev[0].sites[1].verdict == "outgunned"
    assert a.check(snap(L, out)) == []
    assert len(a.check(snap(L, [site(L, "outgunned", 4, attack=True)]))) == 1  # hit: once more
    assert a.check(snap(L, [site(L, "outgunned", 4, attack=True)])) == []
    assert len(a.check(snap(L, out), step=108000)) == 1                  # the reminder
    a.check(snap(L, [site(L, "marginal", 10)]))                          # not yet rearmed
    a.check(snap(L, out))
    assert a.check(snap(L, out)) == []
    a.check(snap(L, [site(L, "holds", 25)]))                             # rearmed
    a.check(snap(L, out))
    assert len(a.check(snap(L, out))) == 1


def test_defence_outgunned_ahead_then_now_are_two_stages(rating, lua, L):
    a = Alerts(lua, rating)
    soon = [site(L, "marginal", 9, ahead="outgunned")]
    a.check(snap(L, soon))
    ev = a.check(snap(L, soon))
    assert len(ev) == 1 and ev[0].sites[1].in_30_min.verdict == "outgunned"
    assert a.check(snap(L, soon)) == []
    assert len(a.check(snap(L, [site(L, "outgunned", 5)]))) == 1         # now: the next stage
    a.check(snap(L, [site(L, "outgunned", 5, units=(7, 8))]))            # another site
    assert len(a.check(snap(L, [site(L, "outgunned", 5, units=(7, 8))]))) == 1


def test_evolution_tier_soon_and_changed_once_each(rating, lua, L):
    a = Alerts(lua, rating)
    th = [{"at": 0.5, "units": ["big-biter"]}]
    assert a.check(snap(L, f=0.40, per_hour=0.06, th=th)) == []         # 100 minutes away
    ev = a.check(snap(L, f=0.485, per_hour=0.06, th=th))                 # 15 minutes away
    assert len(ev) == 1 and ev[0].stage == "soon" and ev[0].eta_minutes == 15
    assert a.check(snap(L, f=0.49, per_hour=0.06, th=th)) == []
    ev = a.check(snap(L, f=0.51, per_hour=0.06, th=th))
    assert len(ev) == 1 and ev[0].stage == "changed" and list(ev[0].units.values()) == ["big-biter"]
    assert a.check(snap(L, f=0.52, per_hour=0.06, th=th)) == []
    b = Alerts(lua, rating)                                              # the first check is the
    assert b.check(snap(L, f=0.6, th=th)) == []                          # baseline: no news


def test_nest_absorbing_pollution_confirmed_once_reminded_and_forgotten(rating, lua, L):
    a = Alerts(lua, rating)
    nest = {"units": [501], "place": {"x": 100, "y": 10}, "spawners": 1, "worms": 0,
            "threat": {"score": 3, "level": "low"}, "distance": 60,
            "nearest_building": {"name": "gun-turret", "position": {"x": 40, "y": 10}}}
    assert a.check(snap(L, nests=[nest])) == []
    ev = a.check(snap(L, nests=[nest]))
    assert len(ev) == 1 and ev[0].event == "nest_absorbing_pollution" and ev[0].count == 1
    assert ev[0].nests[1].distance == 60
    assert a.check(snap(L, nests=[nest])) == []
    assert len(a.check(snap(L, nests=[nest]), step=108000)) == 1         # the reminder
    a.check(snap(L))                                                     # gone: forgotten
    a.check(snap(L, nests=[nest]))
    assert len(a.check(snap(L, nests=[nest]))) == 1
