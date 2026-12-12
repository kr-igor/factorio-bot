"""defences_low and rebuild_list / rebuild_plan against the real game (2.1.25), server-only.

Turrets are placed with dev_place (force player, never researched or crafted: test set-up); the
alert is read from ap_poll's game_events. The rebuild test goes through the companion's MCP server
like Claude: build_plan places an assembler with a recipe, dev_kill destroys it (on_entity_died),
rebuild_list shows it, rebuild_plan + build_plan put it back with its recipe."""
import asyncio

import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_build_plan import companion
from test_ingame_observe_scale import ok, take_events, wait_ticks
from test_ingame_place import stock


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def put(h, name, x, y):
    r = ok(h, "dev_place", {"name": name, "positions": [{"x": x, "y": y}]})
    assert len(r["unit_numbers"]) == 1, (name, r)
    h.placed.extend(r["unit_numbers"])
    return r["unit_numbers"][0]


def clear_spot(h, w=14, h_=6):
    r = h.rcon("dev_find", {"what": "clear_area", "w": w, "h": h_})
    assert r.get("left_top"), r
    return r["left_top"]["x"] + 1, r["left_top"]["y"] + 1


def low(h):
    return [e for e in take_events(h) if e["event"] == "defences_low"]


def test_gun_turret_without_ammo_alerts_a_filled_one_does_not(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    empty = put(h, "gun-turret", x0 + 1, y0 + 1)
    full = put(h, "gun-turret", x0 + 5, y0 + 1)
    r = h.rcon("dev_insert", {"unit_number": full,
                              "items": {"firearm-magazine": 20}})
    assert r.get("ok") is True, r
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 1500)                       # two checks, 600 ticks apart
    ev = low(h)
    print("defences_low:", ev)
    assert len(ev) == 1 and ev[0]["count"] == 1 and ev[0]["empty"] == 1
    g = ev[0]["groups"][0]
    assert g["kind"] == {"name": "gun-turret", "type": "ammo-turret"}
    assert g["worst"][0]["position"] == {"x": x0 + 1, "y": y0 + 1}
    assert g["worst"][0]["have"] == 0 and g["worst"][0]["full"] > 0
    assert "firearm-magazine" in g["needs"]["ammo"]
    # filling the empty one: no more news, and it is not re-reported
    ok(h, "dev_insert", {"unit_number": empty, "items": {"firearm-magazine": 20}})
    wait_ticks(h, "w2", 1500)
    assert low(h) == []


def test_unpowered_laser_turret_alerts(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    put(h, "laser-turret", x0 + 2, y0 + 2)
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 1500)
    ev = low(h)
    print("defences_low:", ev)
    assert len(ev) == 1
    g = ev[0]["groups"][0]
    assert g["kind"] == {"name": "laser-turret", "type": "electric-turret"}
    assert g["worst"][0]["no_network"] is True and g["needs"] == {"power": True}


def test_destroyed_assembler_is_listed_planned_and_rebuilt_with_its_recipe(h, tmp_path):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    teleport(h, x0 - 2, y0 + 1)
    stock(h, assembling_machine_1=2)
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)
    game.observation_events = True

    async def main():
        await client.connect()
        setup = await game.setup(lineage_id="ingame0123456789abcdef")
        run = Run.create(settings.runs_dir, "ingame", "test", setup, {})
        server = build_server(game, run, settings)

        async def call(tool, args=None):
            res = await server.dispatch(tool, args or {})
            print(tool, {k: v for k, v in res.items() if k != "game_events"})
            return res

        ents = [{"name": "assembling-machine-1", "x": x0 + 1.5, "y": y0 + 1.5,
                 "recipe": "iron-gear-wheel"}]
        r = await call("build_plan", {"entities": ents, "why": "an assembler"})
        assert r["status"] == "finished", r
        unit = r["report"]["built"][0]["unit_number"]
        h.placed.append(unit)
        assert (await call("rebuild_list"))["missing"] == 0
        await asyncio.to_thread(ok, h, "dev_kill", {"unit_number": unit, "force": "enemy"})
        await call("observe_self")                   # the destroyed event arrives
        listed = await call("rebuild_list")
        assert listed["missing"] == 1, listed
        assert listed["places"][0]["buildings"] == {"assembling-machine-1": 1}
        assert listed["places"][0]["recipes"] == {"iron-gear-wheel": 1}
        plan = await call("rebuild_plan", {"name": "back"})
        assert plan["status"] == "ok" and plan["planned"] == 1, plan
        shown = await call("plan_show", {"name": "back"})
        assert shown["plan"]["entities"][0]["recipe"] == "iron-gear-wheel"
        r = await call("build_plan", {"plan_name": "back", "why": "put it back"})
        assert r["status"] == "finished", r
        assert r["report"]["chunk"]["recipes_set"] == 1 and not r["report"].get("recipes_failed")
        h.placed.append(r["report"]["built"][0]["unit_number"])
        again = await call("rebuild_list")
        assert again["missing"] == 0 and again.get("already_rebuilt") == 1, again

    async def run_all():
        try:
            await main()
        finally:
            await client.close()

    asyncio.run(run_all())
