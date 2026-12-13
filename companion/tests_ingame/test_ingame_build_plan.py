"""build_plan against the real game (2.1.25), server-only: no player exists, so every entity takes
place's checked fallback (path "fallback"). autopilot-devtools finds a free iron-ore area
(dev_find ore_area) and a shore (dev_find shore_line), stocks the test character (dev_give),
reads buildings (dev_at: a mining drill's drop_position / drop_target; dev_insert {items: {}}:
contents), lets the game run (dev_run_ticks) and removes what a test built (dev_remove)."""
import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end
from test_ingame_place import at, inventory, stock
from test_ingame_place_line import run_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def build(h, cid, timeout_s=60, **args):
    act(h, cid, "build_plan", args)
    s = wait_end(h, cid, timeout_s=timeout_s)
    h.built.extend(b["unit_number"] for b in s["report"].get("built") or [])
    return s


def contents(h, unit):
    return h.rcon("dev_insert", {"unit_number": unit, "items": {}})["contents"]


def ore_area(h, w=4, h_=4):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "ore_area", "name": "iron-ore", "w": w, "h": h_,
                            "margin": 3})
    assert r.get("left_top"), r
    return r["left_top"]["x"], r["left_top"]["y"]


# The block: a 4x4 iron-ore area with left-top tile corner (x0, y0). A burner mining drill is 2x2
# (its position is a tile corner); facing north it drops its ore 1.3 tiles north of its centre
# (and 0.5 west), i.e. into the 2x2 right in front of it: furnace centre = drill centre + (0, -2).
def burner_iron_block(x0, y0):
    return [
        {"name": "burner-mining-drill", "x": x0 + 1, "y": y0 + 3, "direction": "north"},
        {"name": "burner-mining-drill", "x": x0 + 3, "y": y0 + 3, "direction": "north"},
        {"name": "stone-furnace", "x": x0 + 1, "y": y0 + 1},
        {"name": "stone-furnace", "x": x0 + 3, "y": y0 + 1},
    ]


def test_burner_iron_block_from_one_command_smelts_iron(h):
    x0, y0 = ore_area(h)
    # start away from the ore so the plan has to walk
    teleport(h, x0 - 14, y0 - 6)
    stock(h, burner_mining_drill=2, stone_furnace=2, coal=20)
    start_run(h)
    s = build(h, "BLK", entities=burner_iron_block(x0, y0))
    print("block", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert len(r["built"]) == 4 and not r["remaining"] and r["total"] == 4
    assert r["path"] == {"player": 0, "fallback": 4}
    assert r["walked"] > 2 and all(w["status"] == "finished" for w in r["walks"])
    assert sorted(o["index"] for o in r["order"]) == [1, 2, 3, 4]
    assert r["ticks"] >= 4  # one entity per tick at most
    assert inventory(h) == {"coal": 20}
    by_index = {b["index"]: b for b in r["built"]}
    drills = [by_index[1], by_index[2]]
    furnaces = [by_index[3], by_index[4]]
    assert [d["position"] for d in drills] == [{"x": x0 + 1, "y": y0 + 3},
                                               {"x": x0 + 3, "y": y0 + 3}]
    assert all(d["direction"] == "north" for d in drills)
    # each drill drops into the furnace in front of it
    for d, f in zip(drills, furnaces):
        e = [e for e in at(h, d["position"]["x"], d["position"]["y"], 0.3)
             if e["name"] == "burner-mining-drill"][0]
        print("drop", e["drop_position"], "furnace", f["position"])
        dp = e["drop_position"]
        assert abs(dp["x"] - f["position"]["x"]) < 1 and abs(dp["y"] - f["position"]["y"]) < 1
    # fuel everything by hand (insert), then let the game run
    for i, b in enumerate(drills + furnaces):
        act(h, f"F{i}", "insert", {"unit_number": b["unit_number"], "item": "coal", "count": 5})
        t = status(h, f"F{i}")
        assert t["status"] == "finished", t
    run_ticks(h, 900)  # 15 s: a burner drill mines 0.25 ore/s, a plate takes 3.2 s
    for f in furnaces:
        c = contents(h, f["unit_number"])
        print("furnace", f["position"], c)
        assert c.get("iron-plate", 0) >= 1, c


def test_drop_position_per_direction(h):
    # the geometry for every direction: the furnace goes 2 tiles from the drill's centre on the
    # side it faces
    x0, y0 = ore_area(h, 6, 6)
    cx, cy = x0 + 3, y0 + 3
    teleport(h, cx - 8, cy)
    stock(h, burner_mining_drill=4)
    start_run(h)
    ents = [{"name": "burner-mining-drill", "x": cx - 1, "y": cy - 1, "direction": "north"},
            {"name": "burner-mining-drill", "x": cx + 1, "y": cy - 1, "direction": "east"},
            {"name": "burner-mining-drill", "x": cx + 1, "y": cy + 1, "direction": "south"},
            {"name": "burner-mining-drill", "x": cx - 1, "y": cy + 1, "direction": "west"}]
    s = build(h, "DIR", entities=ents)
    assert s["status"] == "finished", s
    off = {"north": (0, -2), "east": (2, 0), "south": (0, 2), "west": (-2, 0)}
    for b in s["report"]["built"]:
        e = [e for e in at(h, b["position"]["x"], b["position"]["y"], 0.3)
             if e["name"] == "burner-mining-drill"][0]
        dp = e["drop_position"]
        rel = (dp["x"] - b["position"]["x"], dp["y"] - b["position"]["y"])
        print("drop", b["direction"], rel)
        ox, oy = off[b["direction"]]
        # the drop point lies inside the 2x2 whose centre is drill + off
        assert abs(rel[0] - ox) < 1 and abs(rel[1] - oy) < 1, (b["direction"], rel)


def test_plan_into_water_stops_with_failed_and_remaining(h):
    teleport(h, 0, 0)
    sl = h.rcon("dev_find", {"what": "shore_line", "dry": 5, "wet": 3})
    assert sl["ok"] is True, sl
    a, b, wet = sl["from"], sl["to"], sl["wet"]
    dx = (b["x"] > a["x"]) - (b["x"] < a["x"])
    dy = (b["y"] > a["y"]) - (b["y"] < a["y"])
    n = 5 + wet
    tiles = [{"x": a["x"] + dx * i, "y": a["y"] + dy * i} for i in range(n)]
    teleport(h, a["x"] - dx * 2 + dy * 2, a["y"] - dy * 2 + dx * 2)
    stock(h, wooden_chest=n)
    start_run(h)
    s = build(h, "WAT", entities=[{"name": "wooden-chest", **t} for t in tiles])
    print("water", sl, s["report"])
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    r = s["report"]
    assert len(r["built"]) == 5
    assert sorted(b["index"] for b in r["built"]) == [1, 2, 3, 4, 5]
    assert r["failed"]["index"] == 6 and r["failed"]["position"] == sl["first_water"]
    assert r["failed"]["reason"] == "cannot_place" and r["detail"]
    assert sorted(x["index"] for x in r["remaining"]) == list(range(6, n + 1))
    assert inventory(h) == {"wooden-chest": wet}
    assert [e for e in at(h, sl["first_water"]["x"], sl["first_water"]["y"], 0.3)
            if e["name"] == "wooden-chest"] == []
    assert poll(h)["paused"] is True


def test_short_of_items_builds_nothing(h):
    x0, y0 = ore_area(h)
    teleport(h, x0 - 3, y0)
    stock(h, burner_mining_drill=1, stone_furnace=2)
    start_run(h)
    tick = poll(h)["tick"]
    act(h, "NI", "build_plan", {"entities": burner_iron_block(x0, y0)})
    s = status(h, "NI")
    assert (s["status"], s["reason"]) == ("blocked", "no_item"), s
    assert s["report"]["missing_items"] == {"burner-mining-drill": 1}
    assert inventory(h) == {"burner-mining-drill": 1, "stone-furnace": 2}
    assert poll(h)["tick"] == tick


# ------------------------------------------------------------------ a stored plan, in chunks

def stored_plan(x0, y0):
    """120 entities on a 32 x 12 clear area: 10 assembling machines making gears, a 30-tile belt
    line, 80 wooden chests in three rows (a test author's fixture; Claude never sees it)."""
    ents = [{"name": "assembling-machine-1", "x": x0 + 1.5 + 3 * i, "y": y0 + 1.5,
             "recipe": "iron-gear-wheel"} for i in range(10)]
    for row, n in ((0, 27), (1, 27), (2, 26)):
        ents += [{"name": "wooden-chest", "x": x0 + 0.5 + i, "y": y0 + 6.5 + 2 * row}
                 for i in range(n)]
    line = {"item": "transport-belt", "from": {"x": x0 + 0.5, "y": y0 + 4.5},
            "to": {"x": x0 + 29.5, "y": y0 + 4.5}}
    return {"entities": ents, "lines": [line]}


def give_more(h, **items):
    r = h.rcon("dev_give", {"items": {k.replace("_", "-"): v for k, v in items.items()}})
    assert r["ok"] is True, r


def companion(h, tmp_path, cap_s=60.0):
    """The companion's MCP server on the test server (RCON 27016 via the harness; never 27015),
    with its own run directory (lineage id from ap_setup)."""
    from autopilot.config import Settings
    from autopilot.game import GameClient
    from autopilot.rcon import RconClient
    from autopilot.runs import Run
    from autopilot.tools import build_server
    assert h.rcon_port != 27015
    settings = Settings(rcon_host="127.0.0.1", rcon_port=h.rcon_port,
                        rcon_password=h._password(), runs_dir=tmp_path / "runs",
                        claude_config_dir=tmp_path / "cc", action_cap_s=cap_s,
                        poll_interval_s=0.05)
    client = RconClient("127.0.0.1", h.rcon_port, h._password(), quiet_s=0.05)
    game = GameClient(client)
    return settings, client, game, Run, build_server


def remove_area(h, x0, y0):
    units = h.rcon("dev_at", {"x": x0 + 16, "y": y0 + 6, "radius": 25})["entities"]
    gone = [e["unit_number"] for e in units
            if e.get("unit_number") and e["name"] in ("assembling-machine-1", "transport-belt",
                                                      "wooden-chest")]
    if gone:
        h.rcon("dev_remove", {"unit_numbers": gone})


async def compact_reads(server, x0, y0):
    """The reads over the built block, default (summary) and detail: their sizes in bytes, and
    the summary's shape: positions as [unit_number, x, y], inserters / runs / refusals grouped."""
    import json
    size = lambda r: len(json.dumps({k: v for k, v in r.items() if k != "game_events"},  # noqa
                                    separators=(",", ":")))
    out = {}
    reads = [("scan", {"radius": 24}),
             ("scan_types", {"radius": 24, "types": ["container", "transport-belt"]}),
             ("area_status", {"x1": x0 - 2, "y1": y0 - 2, "x2": x0 + 34, "y2": y0 + 14}),
             ("belt_line", {"x": x0 + 10.5, "y": y0 + 4.5})]
    for key, args in reads:
        tool = key.split("_types")[0]
        short = await server.dispatch(tool, args)
        full = await server.dispatch(tool, {**args, "detail": True})
        assert short["status"] == full["status"] == "ok", (short, full)
        out[key] = (size(short), size(full))
        if tool == "scan":
            chests = short["entities"]["wooden-chest"]
            assert chests["count"] >= 3 and len(chests["at"][0]) == 3, chests
    positions = [[x0 + 0.5 + i, y0 + 6.5] for i in range(0, 30, 2)]
    r = await server.dispatch("can_place", {"name": "wooden-chest", "positions": positions})
    assert r["refused"][0]["with"] == "wooden-chest" and len(r["refused"]) == 1, r
    out["can_place"] = size(r)
    print("compact sizes (default, detail):", out)
    return out


def test_stored_plan_built_in_three_calls_with_an_interrupt(h, tmp_path):
    import asyncio
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": 34, "h": 14})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"] + 1, r["left_top"]["y"] + 1
    try:
        _stored_plan_in_three_calls(h, tmp_path, x0, y0, asyncio)
    finally:
        end_any_run(h)
        remove_area(h, x0, y0)


def _stored_plan_in_three_calls(h, tmp_path, x0, y0, asyncio):
    plan = stored_plan(x0, y0)
    teleport(h, x0 - 3, y0 + 6)
    stock(h, transport_belt=30, wooden_chest=10)                   # part 1: 40 entities
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path)
    measured = {}

    async def main():
        await client.connect()
        setup = await game.setup(lineage_id="ingame0123456789abcdef")
        run = Run.create(settings.runs_dir, "ingame", "test", setup, {})
        server = build_server(game, run, settings)

        async def call(tool, args):
            res = await server.dispatch(tool, args)
            print(tool, {k: v for k, v in res.items() if k != "game_events"})
            return res

        r = await call("plan_save", {"name": "test-block", "plan": plan})
        assert r["status"] == "ok" and r["summary"]["entities"] == 120, r
        assert set(r["check"]["counts"]) == {"no_power"}, r["check"]   # no poles: fine here
        bill = await call("plan_bill", {"plan_name": "test-block"})
        assert bill["items"] == {"assembling-machine-1": 10, "transport-belt": 30,
                                 "wooden-chest": 80}
        assert bill["short"] == {"assembling-machine-1": 10, "wooden-chest": 70}
        # call 1: the belt line and 10 chests
        r1 = await call("build_plan", {"plan_name": "test-block", "why": "part 1"})
        assert r1["status"] == "finished", r1
        assert r1["report"]["progress"]["built"] == 40 and r1["report"]["built_now"] == 40
        assert r1["report"]["next_missing"] == {"wooden-chest": 70, "assembling-machine-1": 10}
        measured["call1"] = {k: r1["report"].get(k) for k in ("walked", "ticks", "chunk")}
        first = game.current_command_id
        # call 2: interrupted (the player presses a key) after a few entities
        await asyncio.to_thread(give_more, h, assembling_machine_1=10, wooden_chest=30)
        task = asyncio.create_task(call("build_plan", {"plan_name": "test-block",
                                                       "why": "part 2"}))
        pressed = False
        for _ in range(600):
            await asyncio.sleep(0.03)
            cid = game.current_command_id
            if task.done():
                break
            if cid and cid != first:
                s = await asyncio.to_thread(h.rcon, "ap_status", {"command_id": cid})
                if s.get("ok") and len((s.get("report") or {}).get("built") or []) >= 8:
                    await asyncio.to_thread(h.rcon, "dev_press_input", {})
                    pressed = True
                    break
        r2 = await task
        assert pressed, r2
        assert (r2["status"], r2["reason"]) == ("interrupted", "take_back"), r2
        built2 = r2["report"]["chunk"]["built"]
        assert 8 <= built2 < 40, r2
        measured["call2"] = {k: r2["report"].get(k) for k in ("walked", "ticks", "chunk",
                                                             "progress")}
        await client.close()
        return run, setup["lineage_id"]

    run, lineage = asyncio.run(main())
    # a new session: the run is taken over again, part 3's items given; nothing is remembered
    # but the world and the store (the same game, so the same lineage)
    end_any_run(h)
    give_more(h, wooden_chest=40)
    start_run(h)
    settings, client, game, Run, build_server = companion(h, tmp_path, cap_s=2.0)

    async def resume():
        await client.connect()
        setup = await game.setup(lineage_id="another-proposal-0000")
        assert setup["lineage_id"] == lineage
        server = build_server(game, run, settings)
        r3 = await server.dispatch("build_plan", {"plan_name": "test-block", "why": "the rest"})
        yields = 0
        while r3["status"] == "yielded":                           # the 2 s cap
            yields += 1
            r3 = await server.dispatch("continue_command", {"why": "go on"})
        print("call3", r3, "yields", yields)
        assert r3["status"] == "finished", r3
        assert r3["report"]["progress"] == {"total": 120, "built": 120, "left": 0,
                                            "recipes_missing": 0, "done": True}
        measured["call3"] = {"yields": yields, **{k: r3["report"].get(k)
                                                  for k in ("walked", "ticks", "chunk")}}
        again = await server.dispatch("build_plan", {"plan_name": "test-block", "why": "x"})
        assert again["status"] == "finished" and again["report"]["progress"]["done"] is True
        measured["compact"] = await compact_reads(server, x0, y0)
        world = await game.tiles(x0 - 2, y0 - 2, x0 + 34, y0 + 14)
        await client.close()
        return world

    world = asyncio.run(resume())
    print("measured", measured)
    mine = [e for e in world["entities"] if not e.get("force") and e["type"] != "character"]
    names = {}
    for e in mine:
        names[e["name"]] = names.get(e["name"], 0) + 1
    assert names == {"assembling-machine-1": 10, "transport-belt": 30, "wooden-chest": 80}
    assert all(e.get("recipe") == "iron-gear-wheel" for e in mine
               if e["name"] == "assembling-machine-1")
    assert all(e.get("direction") == "east" for e in mine if e["name"] == "transport-belt")
    # every item given went into exactly one building: nothing placed twice
    assert inventory(h) == {}


def test_plan_sent_again_is_skipped_and_a_missing_recipe_is_set(h):
    teleport(h, 0, 0)
    r = h.rcon("dev_find", {"what": "clear_area", "w": 12, "h": 6})
    assert r.get("left_top"), r
    x0, y0 = r["left_top"]["x"] + 1, r["left_top"]["y"] + 1
    teleport(h, x0 - 2, y0 + 1)
    stock(h, assembling_machine_1=2, wooden_chest=3)
    start_run(h)
    ents = [{"name": "assembling-machine-1", "x": x0 + 1.5, "y": y0 + 1.5},
            {"name": "assembling-machine-1", "x": x0 + 4.5, "y": y0 + 1.5,
             "recipe": "iron-gear-wheel"}] + \
        [{"name": "wooden-chest", "x": x0 + 0.5 + i, "y": y0 + 3.5} for i in range(3)]
    s = build(h, "S1", entities=ents)
    assert s["status"] == "finished", s
    assert [x["index"] for x in s["report"]["recipes_set"]] == [2]
    # the same plan again, now with a recipe for the first machine: nothing placed, the
    # recipe set, the rest skipped
    ents[0]["recipe"] = "iron-gear-wheel"
    tick = poll(h)["tick"]
    s = build(h, "S2", entities=ents)
    print("again", s["report"])
    assert s["status"] == "finished", s
    r = s["report"]
    assert not r["built"] and sorted(x["index"] for x in r["skipped"]) == [2, 3, 4, 5]
    assert [x["index"] for x in r["recipes_set"]] == [1]
    assert inventory(h) == {}
    assert poll(h)["tick"] - tick <= 2                            # no walking, one step
    machines = [e for e in at(h, x0 + 1.5, y0 + 1.5, 0.3) if e["name"] == "assembling-machine-1"]
    assert len(machines) == 1
    h.built.extend(x["unit_number"] for x in r["skipped"])
    h.built.append(r["recipes_set"][0]["unit_number"])
    # skip_built false: the first entry is placed again -> refused, nothing changes
    stock(h, wooden_chest=1)
    s = build(h, "S3", entities=ents[2:3], skip_built=False)
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    assert inventory(h) == {"wooden-chest": 1}
