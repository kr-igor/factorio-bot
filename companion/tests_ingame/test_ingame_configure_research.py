"""configure, set_research, ap_research and game events against the real game (2.1.25),
server-only (the test character; no player, so the turn is made at once without by_player).
Buildings are placed with the real `place` (fallback path) and removed afterwards; autopilot-devtools
stocks the character (dev_give), reads contents (dev_insert {items: {}}), completes or un-researches
technologies (dev_research: it raises on_research_finished) and kills buildings (dev_kill)."""
import pytest

from test_ingame_actions import act, poll, start_run, status, teleport
from test_ingame_place import h, inventory, place, stock  # noqa: F401  (h is a fixture)
from test_ingame_transfer import build, contents, total


def setup(h, x=0, y=0, **items):
    teleport(h, x, y)
    stock(h, **items)
    start_run(h)


def configure(h, cid, **args):
    tick = poll(h)["tick"]
    act(h, cid, "configure", args)
    s = status(h, cid)
    assert s["status"] in ("finished", "blocked"), s
    assert s["report"]["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick  # instant: no tick ran
    return s


def set_research(h, cid, **args):
    tick = poll(h)["tick"]
    act(h, cid, "set_research", args)
    s = status(h, cid)
    assert s["status"] in ("finished", "blocked"), s
    assert s["report"]["ticks"] == 0 and poll(h)["tick"] == tick
    return s


def refused(h, kind, args):
    r = h.rcon("ap_act", {"command_id": "x-" + kind, "kind": kind, "args": args})
    assert r["ok"] is False, r
    return r


def dev_research(h, tech, researched=True):
    r = h.rcon("dev_research", {"technology": tech, "researched": researched})
    assert r["ok"] is True, r
    return r


def game_events(h):
    ev = poll_events(h)
    return [] if ev == {} else ev


def poll_events(h):
    r = h.rcon("ap_poll", {"game_events": True})
    assert r["ok"] is True, r
    return r.get("game_events")


def lists(v):
    return [] if v == {} else v


# ------------------------------------------------------------------ configure: recipe

def test_assembler_recipe_and_a_recipe_change_returns_the_ingredients(h):
    setup(h, assembling_machine_1=1, iron_plate=50, coal=5)
    unit = build(h, "p", "assembling-machine-1", 4, 0)
    s = configure(h, "c1", unit_number=unit, recipe="iron-gear-wheel")
    print("recipe", s)
    assert s["status"] == "finished"
    assert s["report"]["entity"]["recipe"] == "iron-gear-wheel"
    assert s["report"]["returned"] == {}
    s = h.rcon("ap_act", {"command_id": "i1", "kind": "insert",
                          "args": {"unit_number": unit, "item": "iron-plate", "count": 20}})
    assert s["ok"] is True
    assert status(h, "i1")["report"]["moved"] == {"iron-plate": 20}
    assert contents(h, unit) == {"iron-plate": 20}
    before = total(h, unit)
    # iron-chest also takes iron plates: the game keeps them in the machine (measured)
    s = configure(h, "c2", unit_number=unit, recipe="iron-chest")
    print("keep", s)
    assert s["status"] == "finished" and s["report"]["returned"] == {}
    assert s["report"]["entity"]["recipe"] == "iron-chest"
    assert contents(h, unit) == {"iron-plate": 20}
    # wooden-chest does not: the plates come back to the character
    s = configure(h, "c3", unit_number=unit, recipe="wooden-chest")
    print("change", s)
    assert s["status"] == "finished"
    assert s["report"]["returned"] == {"iron-plate": 20}
    assert s["report"]["entity"]["recipe"] == "wooden-chest"
    assert contents(h, unit) == {} and inventory(h)["iron-plate"] == 50
    assert total(h, unit) == before  # conservation
    s = configure(h, "c4", unit_number=unit, recipe="wooden-chest")
    assert s["status"] == "finished" and s["report"]["unchanged"] is True


def test_recipe_unavailable_and_bad_args(h):
    setup(h, assembling_machine_1=1, stone_furnace=1)
    unit = build(h, "p", "assembling-machine-1", 4, 0)
    s = configure(h, "c1", unit_number=unit, recipe="assembling-machine-2")  # not researched
    assert (s["status"], s["reason"]) == ("blocked", "recipe_unavailable"), s
    assert "research" in s["report"]["detail"]
    s = configure(h, "c2", unit_number=unit, recipe="iron-plate")  # smelting, not crafting
    assert (s["status"], s["reason"]) == ("blocked", "recipe_unavailable"), s
    assert "smelting" in s["report"]["detail"]
    f = build(h, "f", "stone-furnace", -3, 0)
    r = refused(h, "configure", {"unit_number": f, "recipe": "iron-plate"})
    assert r["error"] == "bad_args" and "furnace" in r["detail"]
    r = refused(h, "configure", {"unit_number": unit, "recipe": "no-such-recipe"})
    assert r["error"] == "bad_args"
    r = refused(h, "configure", {"unit_number": unit})
    assert r["error"] == "bad_args"


def test_configure_out_of_reach(h):
    setup(h, assembling_machine_1=1)
    unit = build(h, "p", "assembling-machine-1", 8, 0)
    teleport(h, -5, 0)
    s = configure(h, "c1", unit_number=unit, recipe="iron-gear-wheel")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach"), s


# ------------------------------------------------------------------ configure: rotate

def test_rotate_a_burner_inserter(h):
    setup(h, burner_inserter=1, assembling_machine_1=1)
    unit = build(h, "p", "burner-inserter", 2, 2)
    s = configure(h, "r1", unit_number=unit, rotate="cw")
    print("cw", s)
    assert s["status"] == "finished" and s["report"]["entity"]["direction"] == "east"
    s = configure(h, "r2", unit_number=unit, rotate="ccw")
    assert s["report"]["entity"]["direction"] == "north"
    s = configure(h, "r3", unit_number=unit, rotate="ccw")
    assert s["report"]["entity"]["direction"] == "west"
    a = build(h, "a", "assembling-machine-1", -4, 0)
    s = configure(h, "r4", unit_number=a, rotate="cw")  # rotatable says true, the game refuses
    assert (s["status"], s["reason"]) == ("blocked", "cannot_rotate"), s


# ------------------------------------------------------------------ research

@pytest.fixture
def no_research(h):
    """The early technologies not researched, an empty queue (the map is shared by the tests)."""
    for t in ("automation", "military", "logistics", "automation-science-pack", "steam-power",
              "electronics"):
        dev_research(h, t, False)
    yield h
    start = poll(h)
    if start["state"] == "running":
        set_research(h, "cleanup", queue=[])


def test_set_research(no_research):
    h = no_research
    setup(h)
    s = set_research(h, "s1", technology="automation")
    print("missing", s)
    assert (s["status"], s["reason"]) == ("blocked", "prerequisites_missing")
    assert s["report"]["missing"] == ["automation-science-pack"]
    s = set_research(h, "s2", technology="electronics")
    print("trigger", s)
    assert (s["status"], s["reason"]) == ("blocked", "unavailable")
    assert s["report"]["trigger"] == "craft-item 10 copper-plate"

    for t in ("electronics", "steam-power", "automation-science-pack"):
        dev_research(h, t)
    s = set_research(h, "s3", technology="automation")
    print("automation", s)
    assert s["status"] == "finished", s
    assert s["report"]["current"] == "automation" and s["report"]["queue"] == ["automation"]

    s = set_research(h, "s4", technology="electronics")
    assert (s["status"], s["reason"]) == ("blocked", "already_researched")

    # a prerequisite after the technology that needs it: what the game drops, the mod refuses
    s = set_research(h, "s5", queue=["physical-projectile-damage-1", "military"])
    assert (s["status"], s["reason"]) == ("blocked", "prerequisites_missing"), s
    assert s["report"]["missing"] == ["military"]
    assert s["report"]["queue"] == ["automation"]  # unchanged
    s = set_research(h, "s6", queue=["military", "physical-projectile-damage-1"])
    assert s["status"] == "finished", s
    assert s["report"]["queue"] == ["military", "physical-projectile-damage-1"]
    s = set_research(h, "s7", technology="automation")
    assert s["report"]["queue"] == ["automation", "military", "physical-projectile-damage-1"]

    r = refused(h, "set_research", {"technology": "no-such-technology"})
    assert r["error"] == "bad_args"

    r = h.rcon("ap_research", {})
    print("ap_research", r)
    assert r["current"] == "automation" and r["progress"] == 0
    assert r["queue"] == ["automation", "military", "physical-projectile-damage-1"]
    auto = next(t for t in r["available"] if t["name"] == "automation")
    assert auto["cost"] == {"packs": {"automation-science-pack": 1}, "count": 10,
                            "seconds_per_unit": 10}


def test_ap_research_on_a_fresh_force(no_research):
    h = no_research
    setup(h)
    r = h.rcon("ap_research", {"technology": "automation"})
    assert r["ok"] is True and "current" not in r and lists(r["queue"]) == []
    assert {t["name"] for t in r["available"]} == {"electronics", "steam-power"}
    t = r["technology"]
    assert t["prerequisites"] == [{"name": "automation-science-pack", "researched": False}]
    assert "assembling-machine-1" in t["unlocks"]


# ------------------------------------------------------------------ game events

def test_research_finished_and_building_destroyed_appear_in_the_next_poll(no_research):
    h = no_research
    setup(h, stone_furnace=1)
    unit = build(h, "p", "stone-furnace", 3, 0)
    assert game_events(h) == []  # the mod's own place is in its report, not an event
    dev_research(h, "electronics")
    ev = game_events(h)
    print("research", ev)
    assert [(e["event"], e["technology"]) for e in ev] == [("research_finished", "electronics")]
    assert game_events(h) == []  # cleared on read
    r = h.rcon("dev_kill", {"unit_number": unit})
    assert r["ok"] is True and r["died"] is True, r
    ev = game_events(h)
    print("destroyed", ev)
    assert [(e["event"], e["name"], e["unit_number"]) for e in ev] == [
        ("destroyed", "stone-furnace", unit)]
    # ap_status carries them too
    dev_research(h, "steam-power")
    s = h.rcon("ap_status", {"command_id": "p", "game_events": True})
    assert [e["technology"] for e in s["game_events"]] == ["steam-power"]
    assert isinstance(s["events"], list)  # the command's own events, unchanged
