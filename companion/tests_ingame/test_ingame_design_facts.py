"""Facts for designing (tool gaps, gap 3) against the real game (2.1.25), through the companion's
MCP server on the test server (the harness's RCON port; never 27015):
- plan_check: a plan beside a pole and a coal belt of the force's own checks clean with
  context "world" and fails without it (the belt's items are only known with it); the lone
  pole's network has no power, which the context reads too;
- can_place agrees with the game's own manual check (dev_try_place) and with an actual
  placement (`place`), for chests, a drill on and off ore, an offshore pump at and away from
  the shore, and answers `uncharted` far outside the map;
- map's ore_tiles agree with scan: for each ore patch wholly inside a scan, the tiles and the
  amount over the patch's box are scan's.
The buildings standing at set-up (pole, chest, burner inserter, belt; coal given by dev_insert)
are test set-up, not a run, and are removed afterwards."""
import asyncio
import json
import math

import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_build_plan import companion
from test_ingame_place import stock
from test_ingame_place_line import run_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    made: list[int] = []
    harness.made = made
    yield harness
    end_any_run(harness)
    if made:
        harness.rcon("dev_remove", {"unit_numbers": made})


def make(h, name, x, y, direction="north"):
    r = h.rcon("dev_try_place", {"name": name, "x": x, "y": y, "direction": direction,
                                 "create": True, "require_checks": False, "consume": False})
    assert r.get("created"), r
    h.made.append(r["created"]["unit_number"])
    return r["created"]["unit_number"]


def clear_spot(h, w, hh):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": w, "h": hh})
    assert r.get("left_top"), r
    return r["left_top"]["x"], r["left_top"]["y"]


def server_for(h, tmp_path, name):
    settings, client, game, Run, build_server = companion(h, tmp_path)

    async def open_server():
        await client.connect()
        setup = await game.setup(lineage_id=f"ingame{name}0123456789abcdef0123"[:24])
        run = Run.create(settings.runs_dir, f"ingame-{name}", "test", setup, {})
        return build_server(game, run, settings)
    return client, open_server


async def call(server, tool, args):
    res = await server.dispatch(tool, args)
    print(tool, json.dumps({k: v for k, v in res.items() if k != "game_events"})[:1500])
    return res


# ------------------------------------------------------------------ plan_check context world

def test_plan_beside_a_pole_and_a_coal_belt_is_clean_with_world_context(h, tmp_path):
    x0, y0 = clear_spot(h, 12, 8)
    teleport(h, x0 + 2, y0 + 6)
    start_run(h)
    # the world (set-up): a lone pole, a chest of coal, a burner inserter putting coal onto a
    # one-tile belt that ends where the plan's inserter will stand
    make(h, "small-electric-pole", x0 + 4.5, y0 + 0.5)
    chest = make(h, "wooden-chest", x0 + 6.5, y0 + 0.5)
    feeder = make(h, "burner-inserter", x0 + 6.5, y0 + 1.5, "north")
    make(h, "transport-belt", x0 + 6.5, y0 + 2.5, "west")
    assert h.rcon("dev_insert", {"unit_number": chest, "items": {"coal": 20}})["ok"] is True
    assert h.rcon("dev_insert", {"unit_number": feeder, "items": {"coal": 2}})["ok"] is True
    run_ticks(h, 600)
    # the plan: an electric inserter taking from that belt into a stone furnace
    plan = {"entities": [{"name": "inserter", "x": x0 + 5.5, "y": y0 + 2.5, "direction": "east"},
                         {"name": "stone-furnace", "x": x0 + 4, "y": y0 + 3}]}
    client, open_server = server_for(h, tmp_path, "ctx")

    async def go():
        server = await open_server()
        t0 = (await asyncio.to_thread(h.rcon, "ap_poll", {}))["tick"]
        plain = await call(server, "plan_check", {"plan": plan})
        ctx = await call(server, "plan_check", {"plan": plan, "context": "world"})
        assert (await asyncio.to_thread(h.rcon, "ap_poll", {}))["tick"] == t0
        await client.close()
        return plain, ctx
    plain, ctx = asyncio.run(go())
    assert plain["status"] == "ok" and plain["ok"] is False, plain
    assert "burner_no_fuel" in plain["counts"]
    assert "no_power" not in plain["counts"]  # the world's pole counts without context too
    assert ctx["status"] == "ok" and ctx["ok"] is True, ctx
    assert ctx["stats"]["burners"]["fuel_on_belt"] == 1
    w = ctx["stats"]["world"]["context"]
    assert w["belts_with_items"] == 1 and w["poles"] == 1
    # the lone pole's network produces nothing: read from the game, and said
    assert w["networks_unpowered"] == 1 and "world_network_unpowered" in ctx["counts"]


# ------------------------------------------------------------------ can_place

def test_can_place_agrees_with_the_game_and_with_placing(h, tmp_path):
    x0, y0 = clear_spot(h, 10, 8)
    teleport(h, x0 + 4, y0 + 6)
    start_run(h)
    make(h, "wooden-chest", x0 + 2.5, y0 + 2.5)
    ore = h.rcon("dev_find", {"what": "ore_area", "name": "iron-ore", "w": 3, "h": 3})
    assert ore.get("left_top"), ore
    pump = h.rcon("dev_pump_line", {"length": 4})
    assert pump.get("ok") is True, pump
    p = pump["pump"]
    vx, vy = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}[p["direction"]]
    cases = [  # (name, direction, position)
        ("wooden-chest", "north", [x0 + 2.5, y0 + 2.5]),       # on the chest
        ("wooden-chest", "north", [x0 + 5.5, y0 + 2.5]),       # free
        ("electric-mining-drill", "north", [ore["left_top"]["x"] + 1.5,
                                            ore["left_top"]["y"] + 1.5]),
        ("electric-mining-drill", "north", [x0 + 6.5, y0 + 4.5]),
        ("offshore-pump", p["direction"], [p["x"], p["y"]]),
        ("offshore-pump", p["direction"], [p["x"] - 4 * vx, p["y"] - 4 * vy]),
    ]
    client, open_server = server_for(h, tmp_path, "cp")

    async def go():
        server = await open_server()
        out = []
        for name, d, pos in cases:
            out.append(await call(server, "can_place", {"name": name, "direction": d,
                                                        "positions": [pos]}))
        far = await call(server, "can_place", {"name": "wooden-chest",
                                               "positions": [[5000.5, 5000.5]]})
        games = []  # the game's own manual check at each case, before anything is placed
        for name, d, pos in cases:
            games.append(await asyncio.to_thread(h.rcon, "dev_try_place", {
                "name": name, "x": pos[0], "y": pos[1], "direction": d, "create": False}))
        await asyncio.to_thread(stock, h, wooden_chest=2)
        await asyncio.to_thread(teleport, h, x0 + 4, y0 + 4)
        placed = []
        for pos in ([x0 + 5.5, y0 + 2.5], [x0 + 2.5, y0 + 2.5]):
            placed.append(await call(server, "place", {"item": "wooden-chest", "x": pos[0],
                                                       "y": pos[1], "why": "test placement"}))
        await client.close()
        return out, far, placed, games
    out, far, placed, games = asyncio.run(go())
    for (name, d, pos), r, game in zip(cases, out, games):
        assert r["status"] == "ok", r
        ours = bool(r["placeable"])
        assert ours == game["can_place"]["manual"], (name, pos, r, game["can_place"])
        if not ours:
            reason = r["refused"][0]["reason"]
            print(name, pos, reason)
            assert reason != "uncharted"
    reasons = [r["refused"][0]["reason"] if r["refused"] else "ok" for r in out]
    assert reasons[0] == "collides_with_entity" and out[0]["refused"][0]["with"] == "wooden-chest"
    assert reasons[1] == "ok" and reasons[2] == "ok" and reasons[4] == "ok"
    assert reasons[3] in ("needs_ore", "collides_with_world"), reasons
    assert reasons[5] in ("needs_shore", "collides_with_world"), reasons
    assert far["refused"] == [{"x": 5000.5, "y": 5000.5, "reason": "uncharted"}], far
    # an actual placement agrees: the free spot builds, the occupied one is refused
    assert placed[0]["status"] == "finished", placed[0]
    h.made.append(placed[0]["report"]["entity"]["unit_number"])
    assert placed[1]["status"] == "blocked" and placed[1]["reason"] == "cannot_place", placed[1]


# ------------------------------------------------------------------ ore tiles

def test_ore_tiles_agree_with_scan(h, tmp_path):
    teleport(h, 0, 0)
    start_run(h)
    client, open_server = server_for(h, tmp_path, "ore")
    compared = []

    async def go():
        server = await open_server()
        view = await call(server, "map", {"types": ["resources"], "radius": 200})
        patches = [p for p in view["resources"]["patches"] if p.get("fluid") is not True]
        for mp in patches:
            bb = mp["bbox"]
            if max(bb["right_bottom"]["x"] - bb["left_top"]["x"],
                   bb["right_bottom"]["y"] - bb["left_top"]["y"]) > 100:
                continue
            pos = await asyncio.to_thread(teleport, h, mp["centre"]["x"], mp["centre"]["y"])
            scan = await call(server, "scan", {"radius": 64, "types": ["resource"]})
            assert scan["status"] == "ok" and not scan.get("truncated"), scan
            here = scan["position"]
            same = [s for s in scan["resources"] if s["name"] == mp["name"]]
            for sp in same:
                lt, rb = sp["bbox"]["left_top"], sp["bbox"]["right_bottom"]
                corners = [(lt["x"], lt["y"]), (rb["x"], lt["y"]), (lt["x"], rb["y"]),
                           (rb["x"], rb["y"])]
                if max(math.hypot(cx - here["x"], cy - here["y"]) for cx, cy in corners) > 62:
                    continue  # the scan may have cut this patch at its edge
                others = [o for o in same if o is not sp and
                          o["bbox"]["left_top"]["x"] < rb["x"] and
                          o["bbox"]["right_bottom"]["x"] > lt["x"] and
                          o["bbox"]["left_top"]["y"] < rb["y"] and
                          o["bbox"]["right_bottom"]["y"] > lt["y"]]
                if others:
                    continue
                ot = await call(server, "map", {"ore_tiles": {
                    "resource": sp["name"], "x1": lt["x"], "y1": lt["y"], "x2": rb["x"],
                    "y2": rb["y"]}})
                assert ot["status"] == "ok" and not ot.get("truncated"), ot
                widths = sum(sum(row[2::2]) for row in ot["rows"])
                compared.append((sp["name"], sp["tiles"], ot["tiles"], widths,
                                 sp["amount"], ot["amount"]["total"], pos))
            if len(compared) >= 3:
                break
        far = await call(server, "map", {"ore_tiles": {"resource": "iron-ore", "x1": 4992,
                                                       "y1": 4992, "x2": 5056, "y2": 5056}})
        await client.close()
        return far
    far = asyncio.run(go())
    print("compared:", compared)
    assert compared, "no ore patch wholly inside a scan near spawn"
    for name, s_tiles, o_tiles, widths, s_amount, o_amount, _ in compared:
        assert s_tiles == o_tiles == widths, (name, s_tiles, o_tiles, widths)
        assert s_amount == o_amount, (name, s_amount, o_amount)
    assert far["status"] == "ok" and far["tiles"] == 0 and far["rows"] == []
    assert far["uncharted_chunks"] == 4 and far["charted_chunks"] == 0
