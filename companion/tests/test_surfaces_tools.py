"""Several surfaces in the companion: the `surfaces` tool, the `surface` argument of the reads and
the ghost tools, the under_attack header and production_drop per surface."""
import json

import pytest

from autopilot.attacks import AttackLog, RECENT_TICKS
from autopilot.drops import CHECK_TICKS, DropWatch

AREA = {"x1": 0, "y1": 0, "x2": 32, "y2": 32}

# tool -> a valid call; each takes `surface`
READS = {
    "area_status": AREA, "power": {}, "supply": {}, "bottlenecks": AREA, "efficiency": AREA,
    "network": {}, "map": {}, "scan": {"radius": 10, "x": 5, "y": 5}, "entity": {"x": 1, "y": 2, "name": "gun-turret"},
    "production": {"items": ["iron-plate"]},
}


def sent(fake_game, command):
    """The args of the last ap_<command> line the fake game received."""
    lines = [ln for ln in fake_game.received if ln.startswith(f"/ap_{command} ") or
             ln.startswith(f"ap_{command} ")]
    assert lines, (command, fake_game.received[-5:])
    return json.loads(lines[-1].partition(" ")[2])


@pytest.mark.parametrize("tool", sorted(READS))
async def test_the_surface_argument_reaches_the_game(tools, fake_game, tool):
    await tools.call(tool, {**READS[tool], "surface": "platform-1"})
    assert sent(fake_game, tool)["surface"] == "platform-1"
    await tools.call(tool, {**READS[tool], "surface": 3})        # a platform index
    assert sent(fake_game, tool)["surface"] == 3
    await tools.call(tool, READS[tool])
    assert "surface" not in sent(fake_game, tool)                # the default stays


@pytest.mark.parametrize("bad", ["", "  ", 0, -1, 1.5, True, ["a"], {"a": 1}])
async def test_a_bad_surface_never_reaches_the_game(tools, fake_game, bad):
    n = len(fake_game.received)
    r = await tools.call("power", {"surface": bad})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert len(fake_game.received) == n


@pytest.mark.parametrize("tool,args", [
    ("place_ghost", {"name": "stone-furnace", "x": 5, "y": 5}),
    ("deconstruct_mark", AREA), ("cancel_mark", AREA), ("cancel_ghosts", AREA)])
async def test_ghost_tools_take_a_surface(tools, fake_game, tool, args):
    r = await tools.call(tool, {**args, "why": "w", "surface": "platform-1"})
    assert r["status"] == "finished", r
    act = [json.loads(ln.partition(" ")[2]) for ln in fake_game.received if "ap_act" in ln][-1]
    assert act["kind"] == tool and act["args"]["surface"] == "platform-1"
    r = await tools.call(tool, {**args, "why": "w", "surface": ""})
    assert r["reason"] == "bad_args"


async def test_scan_x_and_y_go_together(tools):
    r = await tools.call("scan", {"radius": 10, "surface": "a", "x": 5})
    assert r["reason"] == "bad_args"


async def test_the_surfaces_tool_lists_what_the_game_says(tools, fake_game):
    fake_game.surface_rows.append({"surface": "platform-1", "index": 5, "buildings": 12,
                                   "power": {"networks": 1, "poles": 3}, "labs": {"count": 0, "working": 0},
                                   "platform": {"index": 1, "name": "Alpha", "location": "nauvis"}})
    r = await tools.call("surfaces")
    assert r["status"] == "ok" and r["count"] == 2
    assert [s["surface"] for s in r["surfaces"]] == ["nauvis"]
    assert r["platforms"] == {"count": 1, "states": {"unknown": 1}}
    r = await tools.call("surfaces", {"platforms": True})
    assert [s["surface"] for s in r["surfaces"]] == ["nauvis", "platform-1"]
    assert r["surfaces"][0]["character"] is True
    assert r["surfaces"][1]["platform"]["name"] == "Alpha"
    assert (await tools.call("surfaces", {"start": 0}))["reason"] == "bad_args"


async def test_the_platforms_tool_passes_paging_and_full(tools, fake_game):
    asked = []
    orig = fake_game._cmd_platforms

    def spy(args):
        asked.append(dict(args))
        return orig(args)
    fake_game._cmd_platforms = spy
    assert (await tools.call("platforms", {"start": 21, "full": True}))["status"] == "ok"
    assert asked[-1]["start"] == 21 and asked[-1]["full"] is True
    assert (await tools.call("platforms", {"full": 1}))["reason"] == "bad_args"


async def test_production_on_a_named_surface(tools, fake_game):
    fake_game.production["iron-plate"] = (60, 0)
    fake_game.surface_production["platform-1"] = {"iron-plate": (600, 0)}
    here = await tools.call("production", {"items": ["iron-plate"]})
    there = await tools.call("production", {"items": ["iron-plate"], "surface": "platform-1"})
    assert here["surface"] == "nauvis" and here["items"]["iron-plate"]["produced"] == 60
    assert there["surface"] == "platform-1" and there["items"]["iron-plate"]["produced"] == 600


# ------------------------------------------------------------------ under_attack

def ev(kind, name, x, y, tick, surface=None):
    return {"event": kind, "name": name, "position": {"x": x, "y": y}, "tick": tick,
            "cause": "small-biter", **({"surface": surface} if surface else {})}


def test_attacks_on_two_surfaces_are_two_places_each_naming_its_surface():
    log = AttackLog()
    log.add([ev("attacked", "wall", 10, 10, 100, "nauvis"),
             ev("attacked", "wall", 12, 10, 101, "vulcanus"),   # the same coordinates apart
             ev("destroyed", "wall", 14, 10, 102, "vulcanus")])
    places = log.summary(110)["places"]
    assert {p["surface"] for p in places} == {"nauvis", "vulcanus"} and len(places) == 2
    by = {p["surface"]: p for p in places}
    assert by["nauvis"]["attacked"] == 1 and by["vulcanus"]["destroyed"] == {"wall": 1}


def test_an_attack_with_no_surface_still_summarises():
    log = AttackLog()
    log.add([ev("attacked", "wall", 10, 10, 100)])
    [p] = log.summary(110)["places"]
    assert "surface" not in p
    assert log.summary(101 + RECENT_TICKS) is None


def test_the_character_hit_names_its_surface():
    log = AttackLog()
    log.add([{**ev("attacked", "character", 1, 1, 100, "vulcanus"), "health": 50}])
    assert log.summary(110)["you"]["surface"] == "vulcanus"


# ------------------------------------------------------------------ production_drop per surface

def rate(per_min):
    return {"automation-science-pack": {"produced_per_min": per_min, "produced_total": 1000}}


def test_drops_are_found_per_surface():
    w = DropWatch()
    w.update_surfaces(0, {"nauvis": (rate(40), rate(40), rate(40)),
                          "vulcanus": (rate(2), rate(40), rate(40))})
    [d] = w.current
    assert d["surface"] == "vulcanus" and d["item"] == "automation-science-pack"
    assert w.notice()["items"] == [d]
    assert w.next_tick == CHECK_TICKS


async def test_the_drop_check_reads_every_surface_with_buildings(tools, fake_game):
    srv = tools.server
    srv.game.observation_events = True
    fake_game.surface_rows.append({"surface": "vulcanus", "index": 3, "buildings": 4})
    asked = []

    async def prod(args):
        asked.append(args.get("surface"))
        per = 2 if args["seconds"] == 60 and args.get("surface") == "vulcanus" else 40
        return {"items": {"automation-science-pack": {"produced_per_min": per}}}
    srv.game.production = prod
    supplied = []

    async def supply(args):
        supplied.append(args)
        return {}
    srv.game.supply = supply
    r = await tools.call("observe_self")
    assert set(asked) == {"nauvis", "vulcanus"}
    [d] = r["production_drop"]["items"]
    assert d["surface"] == "vulcanus"
    assert all(a.get("surface") == "vulcanus" for a in supplied)


def test_throttling_works_per_surface_drop():
    from autopilot.drops import REMIND_TICKS
    w = DropWatch()
    w.update_surfaces(0, {"nauvis": (rate(40), rate(40), rate(40)),
                          "vulcanus": (rate(2), rate(40), rate(40))})
    assert w.notice(0) is not None and w.notice(10) is None
    assert w.notice(REMIND_TICKS + 1) is not None
    # the same pack dropping on another surface too is news
    w.update_surfaces(100, {"nauvis": (rate(2), rate(40), rate(40)),
                            "vulcanus": (rate(2), rate(40), rate(40))})
    assert w.notice(REMIND_TICKS + 2) is not None


# ------------------------------------------------------------------ every surface at once

def _row(name, sat=1.0, labs=(0, 0), alerts=0, platform=None, buildings=10):
    r = {"surface": name, "buildings": buildings,
         "power": {"networks": 1, "poles": 4, "worst_satisfaction": sat},
         "labs": {"count": labs[0], "working": labs[1]}, "alerts": alerts}
    if platform:
        r["platform"] = {"index": 1, "name": platform, "state": "on_the_path"}
    return r


def _group(label, pct, count=4, x=0):
    return {"label": label, "machines": {"assembling-machine-2": count}, "count": count,
            "x1": x, "y1": 0, "x2": x + 8, "y2": 8, "working_pct": pct}


async def test_area_status_all_gives_a_line_per_surface_and_the_worst_modules(tools, fake_game):
    fake_game.surface_rows[:] = [_row("nauvis", sat=0.6), _row("vulcanus", labs=(4, 1)),
                                 _row("fulgora"), _row("platform-1", platform="Alpha")]
    by = {"nauvis": [_group("gear", 20), _group("circuit", 95)],
          "vulcanus": [_group("tungsten", 10, count=20)], "fulgora": [_group("x", 99)],
          "platform-1": []}

    async def ov(args):
        return {"groups": by[args["surface"]], "groups_total": 2, "swept": True}
    tools.server.game.overview = ov
    r = await tools.call("area_status", {"surface": "all"})
    assert r["status"] == "ok"
    lines = r["surfaces"]
    assert lines[0].startswith("nauvis: 1 of 2 modules not fine, worst gear x4")
    assert "power 60% satisfied" in lines[0]
    assert lines[1].startswith("vulcanus: 1 of 1 modules") and "labs 1 of 4 working" in lines[1]
    assert r["fine_surfaces"] == ["fulgora", "platform-1 (platform Alpha)"]
    assert r["worst"][0].startswith("vulcanus: tungsten x20") and r["worst"][1].startswith(
        "nauvis: gear")


async def test_power_all_is_a_line_per_surface(tools, fake_game):
    fake_game.surface_rows[:] = [_row("nauvis", sat=0.5), _row("vulcanus")]
    r = await tools.call("power", {"surface": "all"})
    assert r["surfaces"] == ["nauvis: 1 networks, worst 50% satisfied",
                             "vulcanus: 1 networks, worst 100% satisfied"]


async def test_the_all_read_pages_through_every_surface(tools, fake_game):
    fake_game.surface_rows[:] = [_row(f"s{i}", buildings=0) for i in range(45)]
    r = await tools.call("power", {"surface": "all"})
    assert len(r["surfaces"]) == 45 and "surfaces_not_read" not in r


async def test_all_read_reaches_above_100_surfaces_and_star_alias(tools, fake_game):
    fake_game.surface_rows[:] = (
        [_row("nauvis", buildings=0)]
        + [_row(f"platform-{i}", platform=f"P{i}", buildings=0) for i in range(1, 125)]
        + [_row("aquilo", buildings=0)]
    )
    r = await tools.call("power", {"surface": "*"})
    assert r["status"] == "ok"
    assert r["aliased"] == {"surface": "all"}
    assert "surfaces_not_read" not in r
    assert len(r["surfaces"]) == 126
    assert any(line.startswith("aquilo:") for line in r["surfaces"])

