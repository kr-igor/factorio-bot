"""repair, the damaged rows of area_status and `enemies {defence}`, and the buildings_damaged
alert against the real game (2.1.25), server-only.

Set-up only: a gun turret and stone walls by dev_place (force player), damage by dev_damage
(LuaEntity.damage), repair packs by dev_give. Measured here: a character with no player attached
ignores `repair_state` (it reads back repairing = false and neither health nor pack durability
changes), so on the server-only harness repair is refused with cannot_repair and changes nothing;
the repair itself (health back to full, packs used) needs a player-controlled character and runs
only when the harness has a test player (`start --client`)."""
import json

import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import ok, take_events, wait_ticks

CHECK = 1800            # damaged.CHECK_TICKS


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    teleport(harness, 0, 0)
    harness.rcon("dev_give", {"clear": True, "items": {}})
    yield harness
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 1})
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})
    harness.rcon("dev_give", {"clear": True, "items": {}})
    teleport(harness, 0, 0)


def site(h):
    """A gun turret and two stone walls on clear ground 4-6 tiles from the character."""
    r = h.rcon("dev_find", {"what": "clear_area", "w": 12, "h": 6})
    assert r.get("left_top"), r
    x, y = r["left_top"]["x"] + 2, r["left_top"]["y"] + 2
    teleport(h, x, y + 2.5)
    t = ok(h, "dev_place", {"name": "gun-turret", "positions": [{"x": x + 5, "y": y + 1}]})
    w = ok(h, "dev_place", {"name": "stone-wall", "positions": [{"x": x + 7.5, "y": y + 0.5},
                                                                {"x": x + 8.5, "y": y + 0.5}]})
    units = t["unit_numbers"] + w["unit_numbers"]
    assert len(units) == 3, (t, w)
    h.placed.extend(units)
    return x, y, units


def health(h, unit):
    return float(h.rcon_raw(
        "/silent-command local s = game.surfaces.nauvis for _, e in pairs("
        "s.find_entities_filtered{force = 'player', type = {'ammo-turret', 'wall'}}) do "
        f"if e.unit_number == {unit} then rcon.print(e.health) end end").strip())


def damage(h, unit, amount, force="neutral"):
    return ok(h, "dev_damage", {"unit_number": unit, "amount": amount, "force": force})


def packs(h):
    out = h.rcon_raw(
        "/silent-command local s = game.surfaces.nauvis "
        "local c = s.find_entities_filtered{name = 'character'}[1] "
        "local st = c.get_main_inventory().find_item_stack('repair-pack') "
        "rcon.print(helpers.table_to_json({n = c.get_item_count('repair-pack'), "
        "d = st and st.durability or 0, player = c.player ~= nil}))")
    return json.loads(out.strip().splitlines()[-1])


def test_repair_state_is_ignored_without_a_player_so_repair_is_refused(h):
    x, y, (turret, wall, _) = site(h)
    damage(h, turret, 250)
    damage(h, wall, 200)
    hp_t, hp_w = health(h, turret), health(h, wall)
    assert hp_t < 400 and hp_w < 350
    ok(h, "dev_give", {"items": {"repair-pack": 10}})
    before = packs(h)
    assert before["n"] == 10 and before["player"] is False
    # the measurement: the write is not taken, nothing is repaired
    rs = h.rcon_raw(
        "/silent-command local s = game.surfaces.nauvis "
        "local c = s.find_entities_filtered{name = 'character'}[1] "
        f"c.repair_state = {{repairing = true, position = {{{x + 5}, {y + 1}}}}} "
        "rcon.print(tostring(c.repair_state.repairing))")
    assert rs.strip() == "false"
    start_run(h)
    act(h, "r1", "repair", {"x": x + 6, "y": y + 1})
    s = wait_end(h, "r1")
    print("repair:", s)
    assert (s["status"], s["reason"]) == ("blocked", "cannot_repair")
    assert s["report"]["targets"] == 2 and s["report"]["remaining_total"] == 2
    assert s["report"]["remaining"][0]["unit_number"] in (turret, wall)
    assert health(h, turret) == hp_t and health(h, wall) == hp_w
    assert packs(h) == before


def test_repair_without_packs_and_with_nothing_damaged(h):
    x, y, (turret, _, _) = site(h)
    start_run(h)
    act(h, "r1", "repair", {"x": x + 6, "y": y + 1})
    s = wait_end(h, "r1")
    assert (s["status"], s["reason"]) == ("blocked", "nothing_damaged")
    damage(h, turret, 100)
    act(h, "r2", "repair", {"x": x + 6, "y": y + 1, "radius": 10})
    s = wait_end(h, "r2")
    assert (s["status"], s["reason"]) == ("blocked", "no_repair_packs")
    assert s["report"]["packs_left"] == 0 and s["report"]["targets"] == 1


def test_repair_restores_full_health_and_uses_packs(h):
    if not packs(h)["player"]:
        pytest.skip("no player controls the test character (server-only harness): the game "
                    "ignores repair_state without one (measured in the test above)")
    x, y, (turret, wall, wall2) = site(h)
    damage(h, turret, 250)
    damage(h, wall, 200)
    ok(h, "dev_give", {"items": {"repair-pack": 10}})
    start_run(h)
    act(h, "r1", "repair", {"x": x + 6, "y": y + 1})
    s = wait_end(h, "r1", timeout_s=120)
    print("repair:", s)
    assert s["status"] == "finished", s
    assert health(h, turret) == 400 and health(h, wall) == 350
    assert s["report"]["repaired"] == 2 and s["report"]["packs_used"] > 0
    assert packs(h)["n"] < 10


def test_damaged_defences_show_in_area_status_and_the_rating(h):
    x, y, (turret, wall, _) = site(h)
    damage(h, turret, 300)
    damage(h, wall, 100)
    start_run(h)
    r = ok(h, "ap_area_status", {"x1": x, "y1": y - 2, "x2": x + 12, "y2": y + 4})
    d = r["damaged"]
    print("area_status damaged:", d)
    assert d["count"] == 2
    assert d["worst"][0]["unit_number"] == turret and d["worst"][0]["health_pct"] == 25
    assert d["worst"][0]["name"] == "gun-turret"
    rating = ok(h, "ap_enemies", {"defence": True})
    rows = [s for s in rating["sites"] if s.get("damaged")]
    print("rating sites:", rating["sites"])
    assert rows and rows[0]["damaged"]["count"] == 2
    assert rows[0]["damaged"]["worst"][0]["unit_number"] == turret


def test_a_damaged_turret_raises_buildings_damaged(h):
    x, y, (turret, wall, _) = site(h)
    damage(h, turret, 300)                  # 25%: under half
    damage(h, wall, 50)                     # ~86%: not news
    start_run(h)
    take_events(h)
    ok(h, "dev_speed", {"speed": 4})
    ev = []
    for i in range(3):                      # a sweep starts every CHECK ticks; slack for one more
        wait_ticks(h, f"w{i}", CHECK)
        ev += [e for e in take_events(h) if e["event"] == "buildings_damaged"]
        if ev:
            break
    print("buildings_damaged:", ev)
    assert len(ev) == 1
    e = ev[0]
    assert e["count"] == 1 and e["surface"] == "nauvis"
    assert e["worst"][0]["unit_number"] == turret and e["worst"][0]["health_pct"] == 25
    wait_ticks(h, "w9", 2 * CHECK)
    assert [e for e in take_events(h) if e["event"] == "buildings_damaged"] == []
