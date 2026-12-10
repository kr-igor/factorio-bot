"""ap_supply, ap_bottlenecks and the supply_short event against the real game (2.1.25), server-only.
Scenes by autopilot-devtools (dev_scene: starved_line, belt_dense); time passes with the run's own
`wait`; the replies are read with no game time passing and kept under their size limits."""
import json

import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import observe, ok, take_events, wait_ticks

TECHS = ("automation-2", "logistics-2", "fast-inserter")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    start_run(harness)
    take_events(harness)
    for tech in TECHS:
        harness.rcon("dev_research", {"technology": tech, "researched": False})
    yield harness
    for tech in TECHS:
        harness.rcon("dev_research", {"technology": tech, "researched": False})
    end_any_run(harness)
    harness.rcon("dev_scene_clear")


def box(sc):
    a = sc["area"]
    return {k: a[k] for k in ("x1", "y1", "x2", "y2")}


def test_a_starved_assembler_line_shows_short_plates(h):
    sc = ok(h, "dev_scene", {"kind": "starved_line"})
    wait_ticks(h, "w1", 60 * 70)             # a minute of production statistics
    a = box(sc)
    r = observe(h, "ap_supply", a)
    assert len(json.dumps(r, separators=(",", ":"))) <= 3000
    plate = next(i for i in r["items"] if i["item"] == "iron-plate")
    # three assemblers at 0.5: 6 plates/s at full speed; one stone furnace makes 0.31/s
    assert plate["demand_s"] == pytest.approx(6, abs=0.01)
    assert 0 < plate["produced_s"] < 0.5 and plate["ratio"] < 0.1 and plate["starved"] >= 2
    steps = r["trace"]["steps"]
    assert steps[0]["item"] == "iron-plate" and steps[0]["producers"] == 1
    assert steps[0]["possible_s"] == pytest.approx(0.31, abs=0.01)
    b = observe(h, "ap_bottlenecks", a)
    machines = [e for e in b["entries"] if e["kind"] == "machine"
                and e["name"] == "assembling-machine-1"]
    assert machines and machines[0]["limit"] == "input" and "next" not in machines[0]
    assert machines[0]["lacks"] == {"iron-plate": machines[0]["affected"]}


def test_bottlenecks_next_tier_only_when_unlocked(h):
    sc = ok(h, "dev_scene", {"kind": "starved_line"})
    for asm in sc["assemblers"]:     # a plate stock of their own: they run flat out for a while
        ok(h, "dev_insert", {"unit_number": asm["unit_number"], "items": {"iron-plate": 100}})
    wait_ticks(h, "w1", 120)
    a = box(sc)
    b = observe(h, "ap_bottlenecks", a)
    speed = [e for e in b["entries"] if e["kind"] == "machine" and e["limit"] == "speed"]
    assert speed and "next" not in speed[0]            # assembling-machine-2 is locked
    ok(h, "dev_research", {"technology": "automation-2"})
    b = observe(h, "ap_bottlenecks", a)
    speed = [e for e in b["entries"] if e["kind"] == "machine" and e["limit"] == "speed"]
    n = speed[0]["next"]
    assert n["name"] == "assembling-machine-2" and n["from_speed"] == 0.5
    assert n["crafting_speed"] == 0.75 and n["after_s"] == pytest.approx(n["now_s"] * 1.5, abs=0.02)


def test_a_belt_at_capacity_with_a_starved_machine_names_the_next_belt(h):
    sc = ok(h, "dev_scene", {"kind": "belt_dense"})
    wait_ticks(h, "w1", 60 * 20)
    a = box(sc)
    b = observe(h, "ap_bottlenecks", a)
    belts = [e for e in b["entries"] if e["kind"] == "belt"]
    assert belts and belts[0]["limit"] == "belt_capacity" and belts[0]["name"] == "transport-belt"
    assert belts[0]["capacity_s"] == 15 and belts[0]["starved_downstream"] >= 1
    assert belts[0]["item"] == "iron-plate" and "next" not in belts[0]
    ok(h, "dev_research", {"technology": "logistics-2"})
    belts = [e for e in observe(h, "ap_bottlenecks", a)["entries"] if e["kind"] == "belt"]
    assert belts[0]["next"]["name"] == "fast-transport-belt" and belts[0]["next"]["capacity_s"] == 30


def test_supply_short_event_after_three_minutes_of_five_starved_machines(h):
    for _ in range(3):                                   # nine assemblers, a few plates each
        ok(h, "dev_scene", {"kind": "starved_line"})
    take_events(h)
    wait_ticks(h, "w1", 60 * 60 * 3 + 60 * 90)
    ev = [e for e in take_events(h) if e["event"] == "supply_short"]
    assert len(ev) == 1 and ev[0]["item"] == "iron-plate" and ev[0]["machines"] >= 5
    assert ev[0]["produced_per_s"] < ev[0]["demand_per_s"]
