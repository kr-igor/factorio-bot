"""pave against the real game (2.1.25), server-only: floor tiles laid from the character's inventory
along a line (walking along it), what is skipped (already paved, water), a stone path under
concrete coming back as bricks, and the walking speed on grass, stone path, concrete and refined
concrete (tiles per game second). Set-up by raw commands: cleared grass ground, a water tile."""
import time

import pytest

from test_ingame_actions import act, end_any_run, start_run, teleport, wait_end

X0, Y0 = 200, 120        # the test ground: X0..X0+120, Y0..Y0+30


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def lua(h, code):
    if "rcon.print" not in code:
        code += " rcon.print('.')"
    out = h.rcon_raw("/silent-command " + code).strip()
    return out or h.rcon_raw("/silent-command " + code).strip()


def ground(h):
    x1, y1, x2, y2 = X0, Y0, X0 + 120, Y0 + 30
    for _ in range(3):
        lua(h, f"local s=game.surfaces.nauvis s.request_to_generate_chunks({{{x1 + 60},{y1 + 15}}},4) "
               "s.force_generate_chunk_requests()")
        time.sleep(0.3)
    h.rcon("dev_chart", {"x1": x1 - 32, "y1": y1 - 32, "x2": x2 + 32, "y2": y2 + 32})
    lua(h, f"local s=game.surfaces.nauvis local a={{{{{x1},{y1}}},{{{x2},{y2}}}}} "
           "for _,e in pairs(s.find_entities_filtered{area=a}) do "
           "if e.valid and e.type~='character' then e.destroy() end end "
           f"local t={{}} for x={x1},{x2 - 1} do for y={y1},{y2 - 1} do "
           "t[#t+1]={name='grass-1',position={x,y}} end end s.set_tiles(t)")


def give(h, **items):
    r = h.rcon("dev_give", {"items": {k.replace("_", "-"): v for k, v in items.items()},
                            "clear": True})
    assert r["ok"] is True, r


def count(h, item):
    return int(lua(h, "local c=nil for _,e in pairs(game.surfaces.nauvis.find_entities_filtered"
                      "{type='character'}) do c=e end "
                      f"rcon.print(c.get_main_inventory().get_item_count('{item}'))"))


def tile(h, x, y):
    return lua(h, f"rcon.print(game.surfaces.nauvis.get_tile({x},{y}).name)")


def tiles_named(h, name, x1, y1, x2, y2):
    return int(lua(h, f"rcon.print(game.surfaces.nauvis.count_tiles_filtered{{area={{{{{x1},{y1}}},"
                      f"{{{x2},{y2}}}}},name='{name}'}})"))


def test_pave_a_line_walking_along_it(h):
    ground(h)
    y = Y0 + 5
    lua(h, f"game.surfaces.nauvis.set_tiles({{{{name='concrete',position={{{X0 + 30},{y}}}}},"
           f"{{name='water',position={{{X0 + 31},{y}}}}}}})")
    teleport(h, X0 + 2, y + 2)
    give(h, stone_brick=100)
    start_run(h)
    act(h, "p1", "pave", {"item": "stone-brick", "x1": X0, "y1": y, "x2": X0 + 60, "y2": y})
    s = wait_end(h, "p1", timeout_s=60)
    print("pave", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["laid"] == 58 and r["skipped"] == {"paved": 1, "water": 1}, r
    assert count(h, "stone-brick") == 100 - 58
    assert tiles_named(h, "stone-path", X0, y, X0 + 60, y + 1) == 58
    assert tile(h, X0 + 30, y) == "concrete" and tile(h, X0 + 31, y) == "water"
    assert r["walked"] > 40  # it walked along the line: the far end is out of build reach
    assert r["ticks"] < 60 * 15


def test_concrete_over_stone_path_gives_the_bricks_back_and_runs_out(h):
    ground(h)
    y = Y0 + 10
    lua(h, f"local t={{}} for x={X0},{X0 + 9} do t[#t+1]={{name='stone-path',position={{x,{y}}}}} "
           "end game.surfaces.nauvis.set_tiles(t)")
    teleport(h, X0 + 5, y + 2)
    give(h, concrete=6)
    start_run(h)
    act(h, "p2", "pave", {"item": "concrete", "x1": X0, "y1": y, "x2": X0 + 10, "y2": y})
    s = wait_end(h, "p2", timeout_s=30)
    print("pave concrete", s["report"])
    assert s["status"] == "blocked" and s["reason"] == "no_item", s
    assert s["report"]["laid"] == 6 and s["report"]["short_of"] == 4
    assert count(h, "concrete") == 0 and count(h, "stone-brick") == 6
    hidden = lua(h, f"rcon.print(game.surfaces.nauvis.get_hidden_tile({{{X0 + 1},{y}}}))")
    assert hidden == "grass-1"


@pytest.mark.parametrize("floor", ["grass-1", "stone-path", "concrete", "refined-concrete"])
def test_walking_speed_on_each_floor(h, floor):
    ground(h)
    y = Y0 + 20
    lua(h, f"local t={{}} for x={X0},{X0 + 119} do for dy=-1,1 do t[#t+1]={{name='{floor}',"
           f"position={{x,{y}+dy}}}} end end game.surfaces.nauvis.set_tiles(t)")
    teleport(h, X0 + 5.5, y + 0.5)
    start_run(h)
    act(h, "s1", "walk_to", {"x": X0 + 105.5, "y": y + 0.5, "car": False})
    s = wait_end(h, "s1", timeout_s=60)
    assert s["status"] == "finished", s
    r = s["report"]
    speed = r["distance_walked"] / (r["ticks"] / 60)
    print(f"walking on {floor}: {speed:.2f} tiles per game second")
    expected = {"grass-1": 1.0, "stone-path": 1.3, "concrete": 1.4, "refined-concrete": 1.5}[floor]
    assert speed == pytest.approx(9.0 * expected, rel=0.05)
