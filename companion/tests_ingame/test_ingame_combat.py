"""Combat against the real game (2.1.25), server-only: the enemies read, shoot, the automatic
self-defence during a walk, attack_base (a small base, and the retreat on low health), use_item,
the armor grid and the enemy_base_near alert.

Enemies are placed by autopilot-devtools (dev_enemy: biters, spawners that send nothing, worms);
the gun is a submachine gun with firearm magazines in the character's slots (dev_slots). The
shooting, the damage, the ammunition use and the biters' bites are the game's own."""
import time

import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end
from test_ingame_observe_scale import ok, take_events, wait_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    ok(harness, "dev_health", {})
    yield harness
    end_any_run(harness)
    harness.rcon("dev_enemy_clear", {})
    harness.rcon("dev_scene_clear")
    harness.rcon("dev_slots", {"clear": True})
    harness.rcon("dev_give", {"clear": True, "items": {}})
    ok(harness, "dev_health", {})


def arm(h, mags=20, armor=None):
    set_ = {"guns": ["submachine-gun"], "ammo": [["firearm-magazine", mags]]}
    if armor:
        set_["armor"] = armor
    r = h.rcon("dev_slots", {"clear": True, "set": set_})
    assert r["ok"] is True, r


def enemy(h, name, *positions, **kw):
    r = h.rcon("dev_enemy", {"name": name, "positions": [{"x": x, "y": y} for x, y in positions],
                             **kw})
    assert r.get("entities"), r
    return r["entities"]


def ground(h, w=60, h_=30):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": w, "h": h_})
    assert r.get("left_top"), r
    lt = r["left_top"]
    return lt["x"], lt["y"]


def left(h, x1, y1, x2, y2):
    return ok(h, "dev_enemies_left", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})["entities"]


def test_enemies_lists_a_base_with_threat_and_the_nearest_base(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    enemy(h, "biter-spawner", (x0 + 40, y0 + 15), (x0 + 48, y0 + 18))
    enemy(h, "small-worm-turret", (x0 + 44, y0 + 10))
    enemy(h, "small-biter", (x0 + 20, y0 + 15))
    start_run(h)
    r = ok(h, "ap_enemies", {})
    print("enemies:", r["bases"], r["evolution"])
    assert r["spawners_total"] == 2 and r["worms_total"] == 1 and r["units_total"] == 1
    b = r["nearest_base"]
    assert b["spawners"] == 2 and b["worms"] == 1 and b["threat"]["level"] in ("low", "medium")
    assert b["worm_names"] == {"small-worm-turret": 1}
    assert 35 < b["distance"] < 45 and r["units"][0]["name"] == "small-biter"
    assert 0 <= r["evolution"]["factor"] < 1 and r["spawners"][0]["max_health"] > 0
    # around another point: only what is there
    far = ok(h, "ap_enemies", {"x": x0 + 20, "y": y0 + 15, "radius": 6})
    assert far["units_total"] == 1 and far["spawners_total"] == 0 and not far["bases"]


def test_shoot_kills_a_biter(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    arm(h)
    (b,) = enemy(h, "small-biter", (x0 + 12, y0 + 15))
    start_run(h)
    act(h, "s1", "shoot", {"unit_number": b["unit_number"]})
    s = wait_end(h, "s1")
    print("shoot:", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["kills"] == 1 and r["ammo_used"] >= 1 and r["target"]["alive"] is False
    assert r["gun"] == "submachine-gun"
    # nothing to shoot at, no gun: refused
    act(h, "s2", "shoot", {"unit_number": b["unit_number"]})
    assert wait_end(h, "s2")["reason"] == "no_target"


def test_shoot_picks_the_stronger_gun_over_the_selected_pistol(h):
    # slot 1 (the game's selected slot) holds a pistol, slot 2 a submachine gun: both loaded
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    r = h.rcon("dev_slots", {"clear": True, "set": {
        "guns": ["pistol", "submachine-gun"],
        "ammo": [["firearm-magazine", 10], ["firearm-magazine", 10]]}})
    assert r["ok"] is True, r
    (b,) = enemy(h, "small-biter", (x0 + 12, y0 + 15))
    start_run(h)
    act(h, "s1", "shoot", {"unit_number": b["unit_number"]})
    s = wait_end(h, "s1")
    print("two guns:", s["report"])
    assert s["status"] == "finished" and s["report"]["gun"] == "submachine-gun", s


def test_shoot_refuses_out_of_range_and_without_ammunition(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    (far,) = enemy(h, "small-biter", (x0 + 30, y0 + 15))
    start_run(h)
    act(h, "s1", "shoot", {"unit_number": far["unit_number"]})
    assert wait_end(h, "s1")["reason"] == "no_gun"
    h.rcon("dev_slots", {"clear": True, "set": {"guns": ["submachine-gun"]}})
    act(h, "s2", "shoot", {"unit_number": far["unit_number"]})
    assert wait_end(h, "s2")["reason"] == "no_ammo"
    arm(h)
    act(h, "s3", "shoot", {"unit_number": far["unit_number"]})
    s = wait_end(h, "s3")
    assert s["reason"] == "out_of_range" and s["report"]["range"] >= 18


def test_a_walk_shoots_back_at_a_biter_that_attacks(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    arm(h)
    start_run(h)
    act(h, "w1", "walk_to", {"x": x0 + 55, "y": y0 + 15})
    time.sleep(0.4)
    px = ok(h, "dev_state", {})["position"]
    (b,) = enemy(h, "small-biter", (px["x"] + 8, px["y"] + 3), attack=True)
    s = wait_end(h, "w1", timeout_s=60)
    print("walk:", s["status"], s.get("reason"), s["report"])
    left_over = h.rcon("dev_enemies_left", {"x1": x0 - 5, "y1": y0 - 5, "x2": x0 + 65, "y2": y0 + 35})
    assert s["status"] == "finished", s
    d = s["report"].get("defended")
    assert d and d["kills"] >= 1 and d["ammo_used"] >= 1, s["report"]
    assert "small-biter" not in left_over["entities"]


# A live run (2026-12-15): a pistol with 10 magazines fired 9 rounds in a 1213-tick chase by small
# biters and killed none; a walk ended stuck at the first bite and the biters chewed on the
# character between commands. Three small biters against a pistol: the character lives and kills.

def pistol(h, mags=10):
    r = h.rcon("dev_slots", {"clear": True, "set": {"guns": ["pistol"],
                                                    "ammo": [["firearm-magazine", mags]]}})
    assert r["ok"] is True, r


def three_biters(h, dx=12):
    p = ok(h, "dev_state", {})["position"]
    return enemy(h, "small-biter", *[(p["x"] + dx, p["y"] + d) for d in (-2, 0, 2)], attack=True)


def survived_and_killed(h, x0, y0):
    st = ok(h, "dev_combat_state", {})
    biters = left(h, x0 - 80, y0 - 80, x0 + 250, y0 + 80).get("small-biter", 0)
    return st["health"], biters


def test_pistol_defence_between_commands_kills_three_biters(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 5, y0 + 15)
    pistol(h)
    r = h.rcon("dev_take_over", {"objective": "defence test"})
    assert h.rcon("ap_start", {"run_id": r["run_id"], "pause_while_thinking": False})["ok"]
    take_events(h)
    three_biters(h)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and survived_and_killed(h, x0, y0)[1] > 0:
        time.sleep(0.25)
    hp, biters = survived_and_killed(h, x0, y0)
    time.sleep(6)                                               # the fight's window closes
    ev = [e for e in take_events(h) if e["event"] == "defended"]
    print("idle defence:", hp, biters, ev)
    assert biters == 0 and hp > 0
    assert sum(e["kills"] for e in ev) == 3


def test_pistol_defence_while_walking_away_from_three_biters(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 5, y0 + 15)
    pistol(h)
    start_run(h)
    act(h, "w1", "walk_to", {"x": x0 + 150, "y": y0 + 15, "car": False})
    time.sleep(0.3)
    three_biters(h, dx=-10)                                     # behind it: they chase
    s = wait_end(h, "w1", timeout_s=90)
    hp, biters = survived_and_killed(h, x0, y0)
    print("walk defence:", s["status"], s.get("reason"), s["report"], hp, biters)
    assert s["status"] == "finished", s                         # not stuck, not dead
    d = s["report"]["defended"]
    assert d["kills"] == 3 and hp > 0 and biters == 0


def test_pistol_defence_walking_past_a_worm_with_biters(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 5, y0 + 15)
    pistol(h, 20)
    enemy(h, "small-worm-turret", (x0 + 60, y0 + 15 + 22))     # in its reach of the walk
    start_run(h)
    act(h, "w1", "walk_to", {"x": x0 + 130, "y": y0 + 15, "car": False,
                             "through_enemies": True})
    time.sleep(0.3)
    three_biters(h, dx=-10)
    s = wait_end(h, "w1", timeout_s=90)
    hp, biters = survived_and_killed(h, x0, y0)
    print("worm walk defence:", s["status"], s.get("reason"), s["report"], hp, biters)
    assert s["status"] == "finished", s
    assert s["report"]["defended"]["kills"] >= 3 and hp > 0 and biters == 0


def test_attack_base_clears_a_small_base(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    arm(h, 30, armor="heavy-armor")
    cx, cy = x0 + 50, y0 + 15
    enemy(h, "biter-spawner", (cx, cy))
    enemy(h, "small-worm-turret", (cx - 6, cy - 5))
    enemy(h, "small-biter", (cx - 3, cy + 8), (cx - 3, cy - 8))
    start_run(h)
    act(h, "a1", "attack_base", {"x": cx, "y": cy, "retreat_health": 0.2})
    s = wait_end(h, "a1", timeout_s=120)
    print("attack_base:", s["status"], s.get("reason"), s["report"])
    r = s["report"]
    assert s["status"] == "finished" and r["cleared"] is True, s
    assert r["kills"]["spawners"] == 1 and r["kills"]["worms"] == 1 and r["kills"]["units"] == 2
    assert r["ammo_used"] > 0 and r["remaining"] == {"spawners": 0, "worms": 0}
    mine = left(h, cx - 30, cy - 30, cx + 30, cy + 30)
    assert "biter-spawner" not in mine and "small-worm-turret" not in mine


def test_attack_base_clears_a_lone_spawner_with_a_worm(h):
    # the shoot-enemy key aimed at each target (no selection): the worm, then the spawner
    # heavy armour: the spawner's defenders come at random (one run took no damage, another
    # 165 of 250 and retreated at 40%); the test is about aiming, not about the odds
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    arm(h, 20, armor="heavy-armor")
    cx, cy = x0 + 45, y0 + 15
    enemy(h, "biter-spawner", (cx, cy))
    enemy(h, "small-worm-turret", (cx - 5, cy + 4))
    start_run(h)
    act(h, "a1", "attack_base", {"x": cx, "y": cy})
    s = wait_end(h, "a1", timeout_s=120)
    print("lone base:", s["status"], s.get("reason"), s["report"])
    r = s["report"]
    assert s["status"] == "finished" and r["cleared"] is True, s
    assert r["kills"]["spawners"] == 1 and r["kills"]["worms"] == 1
    assert r["health"] > 0 and r["remaining"] == {"spawners": 0, "worms": 0}
    mine = left(h, cx - 30, cy - 30, cx + 30, cy + 30)
    assert "biter-spawner" not in mine and "small-worm-turret" not in mine


def test_attack_base_retreats_on_low_health(h):
    x0, y0 = ground(h)
    teleport(h, x0 + 2, y0 + 15)
    arm(h, 30)
    cx, cy = x0 + 52, y0 + 15
    enemy(h, "biter-spawner", (cx, cy), (cx + 6, cy + 4))
    enemy(h, "medium-worm-turret", (cx - 8, cy - 4), (cx - 8, cy + 4))
    start_run(h)
    act(h, "a1", "attack_base", {"x": cx, "y": cy, "retreat_health": 0.5})
    time.sleep(1.5)                                           # walking toward the base
    assert status(h, "a1")["status"] == "running"
    ok(h, "dev_health", {"health": 60})
    s = wait_end(h, "a1", timeout_s=60)
    print("retreat:", s["status"], s.get("reason"), s["report"])
    assert s["status"] == "blocked" and s["reason"] == "retreated", s
    assert s["report"]["retreat_reason"] == "health" and s["report"]["cleared"] is False
    assert any(e["event"] == "retreat" for e in s["events"])
    assert s["report"]["position"]["x"] < cx - 15            # it did not stay at the base


def test_use_item_raw_fish_heals(h):
    teleport(h, 0, 0)
    ok(h, "dev_give", {"items": {"raw-fish": 3}})
    ok(h, "dev_health", {"health": 100})
    start_run(h)
    act(h, "u1", "use_item", {"item": "raw-fish"})
    s = wait_end(h, "u1")
    print("use_item:", s)
    assert s["status"] == "finished", s
    assert s["report"]["count_left"] == 2 and s["report"]["health_before"] == 100
    wait_ticks(h, "w1", 30)
    assert ok(h, "ap_observe_self", {})["health"] > 100
    act(h, "u2", "use_item", {"item": "iron-plate"})
    assert wait_end(h, "u2")["status"] == "blocked"


def test_grid_insert_remove_and_observe_self(h):
    teleport(h, 0, 0)
    arm(h, 5, armor="modular-armor")
    ok(h, "dev_give", {"items": {"solar-panel-equipment": 2, "battery-equipment": 1}})
    start_run(h)
    act(h, "g1", "grid_insert", {"equipment": "solar-panel-equipment"})
    s = wait_end(h, "g1")
    print("grid_insert:", s)
    assert s["status"] == "finished" and s["report"]["equipped"]["name"] == "solar-panel-equipment"
    act(h, "g2", "grid_insert", {"equipment": "battery-equipment", "x": 3, "y": 0})
    assert wait_end(h, "g2")["status"] == "finished"
    act(h, "g3", "grid_insert", {"equipment": "solar-panel-equipment", "x": 3, "y": 0})
    assert wait_end(h, "g3")["reason"] == "no_room"
    eq = ok(h, "ap_observe_self", {})["equipment"]["grid"]
    print("grid:", eq)
    assert eq["equipment"] == {"solar-panel-equipment": 1, "battery-equipment": 1}
    assert {(a["name"], a["x"], a["y"]) for a in eq["at"]} >= {("battery-equipment", 3, 0)}
    assert eq["free_cells"] < eq["width"] * eq["height"]
    act(h, "g4", "grid_remove", {"equipment": "battery-equipment"})
    s = wait_end(h, "g4")
    assert s["status"] == "finished" and s["report"]["removed"]["x"] == 3
    eq = ok(h, "ap_observe_self", {})["equipment"]["grid"]
    assert eq["equipment"] == {"solar-panel-equipment": 1}
    act(h, "g5", "grid_remove", {"equipment": "battery-equipment"})
    assert wait_end(h, "g5")["reason"] == "not_found"
    act(h, "g6", "grid_insert", {"equipment": "iron-plate"})
    assert wait_end(h, "g6")["reason"] == "not_equipment"


def test_enemy_base_near_fires_for_a_spawner_in_polluted_ground(h):
    sp = ok(h, "dev_scene_spawner", {"pollution": 80})        # charts its slot
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 1500)                                  # two checks, 600 ticks apart
    ev = [e for e in take_events(h) if e["event"] == "enemy_base_near"]
    print("enemy_base_near:", ev)
    assert len(ev) == 1 and ev[0]["count"] >= 1
    b = ev[0]["bases"][0]
    assert b["spawners"] >= 1 and b["polluted"] is True
    assert abs(b["place"]["x"] - sp["spawner"]["position"]["x"]) < 40
    wait_ticks(h, "w2", 1300)
    assert [e for e in take_events(h) if e["event"] == "enemy_base_near"] == []
