"""Remote view while the character is far away, on another surface or in a platform's hub: the
settings of a building's window (set_requests, set_filters, set_splitter) apply on any surface of
the force where the map is charted, modules still need reach; upgrade orders for robots
(upgrade robots = true) on any surface; the hub allows remote view's actions and nothing by
hand."""
import pytest

from test_settings import PROTOS, SETUP, bad, blocked, ent, np, run  # noqa: F401 (fixture)
from test_upgrade import inserter


def away(rt, name="vulcanus", index=3):
    """The character stands on another planet; nauvis keeps the force's buildings."""
    other = rt.world.new_surface(name, index)
    rt.game.surfaces[name] = other
    rt.character.surface = other
    return other


def test_set_requests_on_nauvis_from_another_planet(np):
    e = ent(np, "requester-chest", "logistic-container", 94, "logistic", mode="requester", x=300)
    away(np)
    s = run(np, "set_requests", unit_number=94, surface="nauvis",
            requests=[{"item": "iron-plate", "count": 200}])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["remote"] is True and r["surface"] == "nauvis"
    assert r["settings"]["requests"] == [{"item": "iron-plate", "count": 200}]
    assert e.get_logistic_sections().sections[1].filters[1].min == 200


def test_set_requests_found_on_its_surface_when_not_looked_up_by_number(np):
    ent(np, "requester-chest", "logistic-container", 94, "logistic", mode="requester", x=300)
    np.game.get_entity_by_unit_number = np.lua.eval("function() return nil end")
    away(np)
    s = run(np, "set_requests", unit_number=94, surface="nauvis",
            requests=[{"item": "coal", "count": 5}])
    assert s["status"] == "finished" and s["report"]["remote"] is True, s
    r = np.act("x", "set_requests", {"unit_number": 77, "surface": "nauvis", "requests": []})
    assert r["ok"] is False and "no building of yours with unit_number 77" in r["detail"], r


def test_remote_settings_refuse_uncharted_ground_and_unknown_surfaces(np):
    ent(np, "requester-chest", "logistic-container", 94, "logistic", mode="requester", x=300)
    np.world.uncharted["9,0"] = True
    blocked(run(np, "set_requests", unit_number=94, requests=[{"item": "coal", "count": 5}]),
            "uncharted")
    assert "no surface" in bad(run(np, "set_requests", cid="b", unit_number=94,
                                   surface="nowhere", requests=[]))


def test_splitter_settings_from_remote_view(np):
    e = ent(np, "splitter", "splitter", 96, "splitter", x=200)
    s = run(np, "set_splitter", unit_number=96, output_priority="left")
    assert s["status"] == "finished" and s["report"]["remote"] is True, s
    assert e.splitter_output_priority == "left"


def test_modules_still_need_reach(np):
    ent(np, "assembling-machine-2", "assembling-machine", 97, "modules", x=40, half=1.2)
    np.character.inventory.insert(np.lua.table_from({"name": "speed-module", "count": 1}))
    blocked(run(np, "insert_modules", unit_number=97, module="speed-module"), "out_of_reach")
    r = np.act("m2", "insert_modules", {"unit_number": 97, "module": "speed-module",
                                        "surface": "nauvis"})
    assert r["ok"] is False and "not for modules" in r["detail"], r


# ------------------------------------------------------------------ upgrade orders

UPGRADE_KIT = """
for _, e in ipairs(world.entities) do
  if e.type == "inserter" then
    e.upgrade_to = nil
    e.to_be_upgraded = function() return e.upgrade_to ~= nil end
    e.order_upgrade = function(spec)
      e.upgrade_to = type(spec.target) == "table" and spec.target.name or spec.target
      e.upgrade_force = spec.force
      return true
    end
  end
end
"""


def orders(rt, cid="u", **over):
    args = {"x1": -20, "y1": -20, "x2": 20, "y2": 20, "from": "inserter", "to": "fast-inserter",
            "robots": True, **over}
    return rt.act(cid, "upgrade", args)


def test_upgrade_orders_for_robots_no_walking_no_items(rt):
    for i in range(3):
        inserter(rt, 300.5 + i, 0.5, 100 + i)
    rt.lua.execute(UPGRADE_KIT)
    r = orders(rt, x1=290, x2=310)
    assert r["ok"] is True, r
    s = rt.status("u")
    assert s["status"] == "finished", s
    rep = s["report"]
    assert rep["ordered"] == 3 and rep["need"] == {"fast-inserter": 3} and rep["robots"] is True
    es = rt.world.entities
    ups = [es[i].upgrade_to for i in range(1, len(es) + 1) if es[i].type == "inserter"]
    assert ups == ["fast-inserter"] * 3
    assert rt.character.position.x == 0                           # never walked
    orders(rt, "u2", x1=290, x2=310)
    assert rt.status("u2")["report"]["already"] == 3


def test_upgrade_orders_skip_uncharted_and_say_nothing_to_upgrade(rt):
    inserter(rt, 300.5, 0.5, 100)
    rt.lua.execute(UPGRADE_KIT)
    rt.world.uncharted["9,0"] = True
    orders(rt, x1=290, x2=310)
    s = rt.status("u")
    assert s["status"] == "blocked" and s["reason"] == "nothing_to_upgrade", s
    assert s["report"]["uncharted"] == 1


def test_upgrade_orders_on_another_surface(rt):
    inserter(rt, 3.5, 0.5, 100)
    rt.lua.execute(UPGRADE_KIT)
    away(rt)
    orders(rt, surface="nauvis")
    s = rt.status("u")
    assert s["status"] == "finished" and s["report"]["surface"] == "nauvis", s
    r = rt.act("u3", "upgrade", {"x1": -20, "y1": -20, "x2": 20, "y2": 20, "from": "inserter",
                                 "to": "fast-inserter", "surface": "nauvis"})
    assert r["ok"] is False and "robots" in r["detail"]


# ------------------------------------------------------------------ in a platform's hub

@pytest.mark.parametrize("kind,args", [
    ("place_ghost", {"name": "stone-furnace", "x": 30, "y": 30}),
    ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
    ("cancel_ghosts", {"x1": 0, "y1": 0, "x2": 5, "y2": 5}),
    ("set_requests", {"unit_number": 12345, "requests": []}),
    ("upgrade", {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "from": "inserter",
                 "to": "fast-inserter", "robots": True}),
])
def test_the_hub_allows_remote_view(rt, kind, args):
    rt.character.hub = rt.lua.table_from({"name": "space-platform-hub"})
    r = rt.act("h", kind, args)
    assert r.get("error") != "in_hub", r


@pytest.mark.parametrize("kind,args", [
    ("walk_to", {"x": 5, "y": 5}),
    ("upgrade", {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "from": "inserter", "to": "fast-inserter"}),
    ("insert_modules", {"unit_number": 1, "module": "speed-module"}),
])
def test_the_hub_refuses_work_by_hand(rt, kind, args):
    rt.character.hub = rt.lua.table_from({"name": "space-platform-hub"})
    r = rt.act("h", kind, args)
    assert r["ok"] is False and r["error"] == "in_hub", r
