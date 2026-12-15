"""The base as robots keep it, against the real game (2.1.25), server-only: the logistics read,
the target stock and a requester chest left short raise logistics_short; a building outside
every roboport's construction area raises coverage_gap; a building destroyed in coverage comes
back as a ghost the robots rebuild from storage (the rebuild read follows it); and with the
character on another surface, the logistics specialist's remote-view actions work on Nauvis:
a ghost, a blueprint, requests, a deconstruction order, upgrade orders, the network reads.

Set-up only (devtools and raw commands): the roboport, its robots, power and stocked provider
chest (dev_roboport), buildings to watch (dev_place), the death of a building (entity.die by the
enemy force: the stand-in for an attack), create_ghost_on_entity_death and an unlocked
fast-inserter recipe (restored afterwards), and the character standing on another surface
(dev_away: the rocket trip itself is test_ingame_space_travel's). Teardown removes everything
these tests made and clears the target stock."""
import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end
from test_ingame_observe_scale import ok, take_events, wait_ticks
from test_ingame_place import at, stock

SPAN = 34
AWAY = "ap-away"
NAMES = ("roboport", "passive-provider-chest", "medium-electric-pole", "electric-energy-interface",
         "stone-furnace", "wooden-chest", "requester-chest", "inserter", "fast-inserter",
         "assembling-machine-1", "entity-ghost", "iron-chest")


def lua(h, code):
    return h.rcon_raw("/silent-command " + " ".join(code.split()), timeout_s=60).strip()


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    harness.centres, harness.placed = [], []
    harness.ghost_flag = lua(harness, "rcon.print(tostring(game.forces.player"
                                      ".create_ghost_on_entity_death))")
    harness.fast = lua(harness, "rcon.print(tostring(game.forces.player.recipes"
                                "['fast-inserter'].enabled))")
    yield harness
    if harness.rcon("ap_poll", {}).get("state") == "running":
        harness.rcon("ap_network", {"targets": {}, "surface": "nauvis"})
    end_any_run(harness)
    harness.rcon("dev_speed", {"speed": 1})
    me = harness.rcon("dev_ping", {}).get("test_character") or {}
    if me.get("surface") not in (None, "nauvis"):
        harness.rcon("dev_away", {"back": True, "x": 0, "y": 0})
    lua(harness, f"if game.surfaces['{AWAY}'] then game.delete_surface('{AWAY}') end")
    lua(harness, f"game.forces.player.create_ghost_on_entity_death = {harness.ghost_flag} "
                 f"game.forces.player.recipes['fast-inserter'].enabled = {harness.fast}")
    clean(harness)


def clean(h):
    units = list(h.placed)
    for cx, cy in h.centres:
        units += [e["unit_number"] for e in at(h, cx, cy, radius=60)
                  if e.get("unit_number") and e["name"] in NAMES]
    for x, y in getattr(h, "far", []):
        units += [e["unit_number"] for e in at(h, x, y, radius=3)
                  if e.get("unit_number") and e["name"] in NAMES]
    if units:
        h.rcon("dev_remove", {"unit_numbers": sorted(set(units))})


def site(h, items, robots=4):
    """A clear area with a powered roboport at its left and a provider chest of `items`."""
    r = h.rcon("dev_find", {"what": "clear_area", "w": SPAN, "h": 16})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"], r["left_top"]["y"]
    h.centres.append((x0 + SPAN / 2, y0 + 8))
    port = ok(h, "dev_roboport", {"x": x0 + 3, "y": y0 + 8, "robots": robots, "items": items,
                                  "power": True})
    assert port["network"], port
    return x0, y0


def put(h, name, x, y):
    r = ok(h, "dev_place", {"name": name, "positions": [{"x": x, "y": y}]})
    assert len(r["unit_numbers"]) == 1, (name, x, y, r)
    h.placed += r["unit_numbers"]
    return r["unit_numbers"][0]


def logistics(h, **args):
    return ok(h, "ap_network", {"logistics": True, **args}, timeout_s=30)


def seen(h, name, x, y):
    return [e for e in at(h, x, y) if e["name"] == name]


def run_until(h, cond, ticks, step=1800):
    waited = 0
    while waited < ticks:
        if cond():
            return True
        wait_ticks(h, f"w{waited}", step)
        waited += step
    return cond()


def collect(h, kind, ticks, step=3600):
    out = []
    for i in range(ticks // step):
        wait_ticks(h, f"c{kind}{i}", step)
        out += [e for e in take_events(h) if e["event"] == kind]
    return out


def act_end(h, cid, kind, args):
    act(h, cid, kind, args)
    s = wait_end(h, cid)
    print(kind, s)
    return s


# ------------------------------------------------------------------ stocks and requests

def test_a_target_stock_and_a_short_requester_raise_logistics_short(h):
    x0, y0 = site(h, {"iron-plate": 10})
    req = put(h, "requester-chest", x0 + 8.5, y0 + 8.5)
    start_run(h)
    take_events(h)
    # far from the chest: its window opens from remote view
    s = act_end(h, "r1", "set_requests", {"unit_number": req,
                                          "requests": [{"item": "iron-plate", "count": 50}]})
    assert s["status"] == "finished" and s["report"]["remote"] is True, s
    r = ok(h, "ap_network", {"targets": {"iron-plate": 100}})
    t = {x["item"]: x for x in r["targets"]}
    assert t["iron-plate"]["want"] == 100 and t["iron-plate"]["short"] >= 90, r
    h.rcon("dev_speed", {"speed": 4})
    ev = collect(h, "logistics_short", 25200)
    print("logistics_short:", ev)
    items = [i for e in ev for i in e["items"]]
    assert any(i["kind"] == "target" and i["item"] == "iron-plate" and i["want"] == 100
               for i in items), ev
    assert any(i["kind"] == "request" and i["item"] == "iron-plate" and i["want"] >= 50
               for i in items), ev
    r = logistics(h)
    print("logistics:", r)
    mine = [u for u in r["unfilled"] if u["unit_number"] == req]
    assert mine and mine[0]["item"] == "iron-plate" and mine[0]["want"] == 50
    assert mine[0]["minutes"] >= 5
    assert r["roboports"] >= 1 and r["construction"]["total"] >= 4


# ------------------------------------------------------------------ coverage

def test_a_building_outside_coverage_raises_coverage_gap(h):
    x0, y0 = site(h, {})
    start_run(h)
    h.rcon("dev_speed", {"speed": 4})
    wait_ticks(h, "first", 3700)                           # two sweeps: the base line
    before = logistics(h)["coverage"]["uncovered"]
    fx, fy = x0 + 3 + 80, y0 + 8.5                          # 80 tiles from the roboport (55)
    lua(h, f"local s=game.surfaces.nauvis for _,e in pairs(s.find_entities_filtered{{area="
           f"{{{{{fx - 3},{fy - 3}}},{{{fx + 3},{fy + 3}}}}},type={{'tree','simple-entity'}}}}) "
           "do e.destroy() end")
    put(h, "iron-chest", fx, fy)
    h.far = [(fx, fy)]
    wait_ticks(h, "sweep", 3700)
    cov = logistics(h)["coverage"]
    print("coverage:", cov)
    assert cov["uncovered"] == before + 1
    ev = collect(h, "coverage_gap", 21600)
    print("coverage_gap:", ev)
    assert ev
    hit = [s for e in ev for s in e["sites"]
           if s["x1"] <= fx < s["x2"] and s["y1"] <= fy < s["y2"]]
    assert hit or any(e.get("more") for e in ev), ev
    assert all("attacked" not in s for s in hit)


# ------------------------------------------------------------------ rebuild

def test_a_destroyed_building_is_rebuilt_by_the_robots_from_storage(h):
    x0, y0 = site(h, {"stone-furnace": 2})
    fx, fy = x0 + 20, y0 + 8
    put(h, "stone-furnace", fx, fy)
    lua(h, "game.forces.player.create_ghost_on_entity_death = true")
    start_run(h)
    # the stand-in for an attack: the enemy force destroys it
    lua(h, f"local e=game.surfaces.nauvis.find_entities_filtered{{name='stone-furnace',"
           f"position={{{fx},{fy}}},radius=0.5}}[1] e.die(game.forces.enemy)")
    assert not seen(h, "stone-furnace", fx, fy)
    wait_ticks(h, "died", 2)                                # on_post_entity_died comes after
    assert [e for e in at(h, fx, fy) if e["name"] == "entity-ghost"]
    r = logistics(h)["rebuild"]
    print("rebuild:", r)
    assert r["ghosts_on_death"] is True
    assert r["pending"] + r["rebuilt"] >= 1
    h.rcon("dev_speed", {"speed": 4})
    assert run_until(h, lambda: seen(h, "stone-furnace", fx, fy), 5400, 600)
    r = logistics(h)["rebuild"]
    print("rebuild after:", r)
    assert r["rebuilt"] >= 1 and r["pending"] == 0 and "blocked" not in r


# ------------------------------------------------------------------ remote view from away

def test_logistics_actions_work_on_nauvis_from_another_surface(h):
    x0, y0 = site(h, {"wooden-chest": 4, "fast-inserter": 2})
    req = put(h, "requester-chest", x0 + 8.5, y0 + 4.5)
    old = put(h, "wooden-chest", x0 + 12.5, y0 + 12.5)
    ins = put(h, "inserter", x0 + 16.5, y0 + 12.5)
    lua(h, "game.forces.player.recipes['fast-inserter'].enabled = true")
    stock(h)
    start_run(h)
    away = ok(h, "dev_away", {"surface": AWAY})
    print("away:", away)
    me = ok(h, "ap_observe_self")
    assert me.get("surface") == AWAY or away["surface"] == AWAY, me

    # a ghost on nauvis, built by the robots there
    gx, gy = x0 + 20.5, y0 + 4.5
    s = act_end(h, "g", "place_ghost", {"name": "wooden-chest", "x": gx, "y": gy,
                                        "surface": "nauvis"})
    assert s["status"] == "finished", s
    # a blueprint pasted on nauvis
    s = act_end(h, "bs", "blueprint_store", {"label": "lg away v1", "origin": {"x": 0, "y": 0},
                                             "entities": [{"name": "wooden-chest", "x": 0.5,
                                                           "y": 0.5}]})
    assert s["status"] == "finished", s
    bx, by = x0 + 24, y0 + 4
    s = act_end(h, "bp", "blueprint_place", {"label": "lg away v1", "x": bx, "y": by,
                                             "surface": "nauvis"})
    assert s["status"] == "finished" and s["report"]["ghost_count"] == 1, s
    # requests set through the chest's window from remote view
    s = act_end(h, "r", "set_requests", {"unit_number": req, "surface": "nauvis",
                                         "requests": [{"item": "iron-plate", "count": 20}]})
    assert s["status"] == "finished", s
    assert s["report"]["remote"] is True and s["report"]["surface"] == "nauvis"
    assert s["report"]["settings"]["requests"] == [{"item": "iron-plate", "count": 20}]
    # a deconstruction order and an upgrade order
    s = act_end(h, "d", "deconstruct_mark", {"x1": x0 + 11, "y1": y0 + 11, "x2": x0 + 14,
                                             "y2": y0 + 14, "kinds": ["buildings"],
                                             "surface": "nauvis"})
    assert s["status"] == "finished" and s["report"]["marked"] == 1, s
    s = act_end(h, "u", "upgrade", {"x1": x0 + 15, "y1": y0 + 11, "x2": x0 + 18, "y2": y0 + 14,
                                    "from": "inserter", "to": "fast-inserter", "robots": True,
                                    "surface": "nauvis"})
    assert s["status"] == "finished" and s["report"]["ordered"] == 1, s
    # hand work on nauvis stays refused from here
    r = h.rcon("ap_act", {"command_id": "m", "kind": "insert_modules",
                          "args": {"unit_number": req, "module": "speed-module",
                                   "surface": "nauvis"}})
    assert r["ok"] is False, r
    # the reads of nauvis
    lg = logistics(h, surface="nauvis")
    assert lg["surface"] == "nauvis" and lg["roboports"] >= 1, lg
    ready = ok(h, "ap_network", {"ready": True, "surface": "nauvis"}, timeout_s=30)
    print("ready:", ready)
    assert ready["surface"] == "nauvis" and isinstance(ready["reasons"], list)
    assert ready["ready"] is False                          # no target stock set, for one

    h.rcon("dev_speed", {"speed": 4})

    def done():
        return (seen(h, "wooden-chest", gx, gy) and seen(h, "wooden-chest", bx + 0.5, by + 0.5)
                and not seen(h, "wooden-chest", x0 + 12.5, y0 + 12.5)
                and seen(h, "fast-inserter", x0 + 16.5, y0 + 12.5))
    assert run_until(h, done, 9000, 900), (
        seen(h, "wooden-chest", gx, gy), seen(h, "wooden-chest", bx + 0.5, by + 0.5),
        seen(h, "wooden-chest", x0 + 12.5, y0 + 12.5), at(h, x0 + 16.5, y0 + 12.5))
    act_end(h, "rm", "blueprint_remove", {"label": "lg away v1"})
    h.placed = [u for u in h.placed if u not in (old, ins)]
    back = ok(h, "dev_away", {"back": True, "x": 0, "y": 0})
    assert back["surface"] == "nauvis"
