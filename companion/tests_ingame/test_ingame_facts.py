"""Game facts on the test server (green-science plan, Task 1): ap_dump against the committed
snapshot and the plan's Measured numbers, and what prototypes don't tell, measured in the world
with the devtools rigs (dev_measure_*: built by script on their own force, set-up items allowed:
this is measurement, not a run). The measured numbers are printed (run with -s to see them) and
recorded in the spec's and the plan's "Measured" paragraphs."""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from test_ingame_actions import end_any_run

ROOT = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


snapshot_mod = _load("snapshot_gamedata", ROOT / "ingame" / "snapshot_gamedata.py")
measured = _load("gamedata_measured", ROOT / "companion" / "tests" / "test_gamedata_snapshot.py")

# force state: differs between a fresh map (the snapshot) and a test server other tests used
STATE_FIELDS = {"enabled", "researched"}


def _without_state(section):
    return {n: {k: v for k, v in r.items() if k not in STATE_FIELDS} for n, r in section.items()}


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def test_dump_matches_the_snapshot_and_the_measured_numbers(h):
    live = snapshot_mod.fetch(lambda cmd, args: h.rcon(cmd, args, timeout_s=60))
    assert live["game_version"] == "2.1.25" and live["parts"] >= 2
    assert measured.measured_mismatches(live) == []
    snap = json.loads(measured.SNAPSHOT.read_text())
    for s in ("recipes", "items", "entities", "technologies"):
        assert _without_state(live[s]) == _without_state(snap[s]), s
    # each part stays near the part size (100 KB of records)
    for k in range(1, live["parts"] + 1):
        r = h.rcon("ap_dump", {"what": "prototypes", "part": k}, timeout_s=60)
        assert len(json.dumps(r, separators=(",", ":"))) < 110_000, k
    bad = h.rcon("ap_dump", {"what": "prototypes", "part": live["parts"] + 1})
    assert bad["ok"] is False and bad["error"] == "bad_args"


def test_underground_distances(h):
    h.rcon("dev_measure_clear")
    try:
        belt = h.rcon("dev_measure_underground", {"name": "underground-belt"})
        pipe = h.rcon("dev_measure_underground", {"name": "pipe-to-ground"})
    finally:
        h.rcon("dev_measure_clear")
    print("underground belt: max distance", belt["max_distance"], "gap", belt["gap_tiles"],
          "| pipe-to-ground: max distance", pipe["max_distance"], "gap", pipe["gap_tiles"])
    # entrance to exit 5 tiles apart: 4 tiles between them; pipe-to-ground 10 apart, 9 between
    assert (belt["max_distance"], belt["gap_tiles"]) == (5, 4)
    assert [p["distance"] for p in belt["pairs"] if p["connected"]] == [1, 2, 3, 4, 5]
    assert (pipe["max_distance"], pipe["gap_tiles"]) == (10, 9)
    assert [p["distance"] for p in pipe["pairs"] if p["connected"]] == list(range(1, 11))


def _run(h, ticks):
    r = h.rcon("dev_run_ticks", {"ticks": ticks})
    assert r["ok"] is True, r
    deadline = time.monotonic() + ticks / 60 * 3 + 30
    while time.monotonic() < deadline:
        p = h.rcon("dev_ping")
        if p["paused"] and p["tick"] >= r["until"]:
            return
        time.sleep(0.5)
    pytest.fail(f"the game did not run {ticks} ticks")


INSERTERS = ["burner-inserter", "inserter", "long-handed-inserter", "fast-inserter"]
SETUPS = [("chest", "chest"), ("belt", "chest"), ("belt_backed_up", "chest"),
          ("chest", "assembler")]

# Measured on 2.1.25 (120 game seconds each, 2026-12-08); a change beyond the tolerance fails.
EXPECTED_INSERTER = {  # items/s: chest->chest, belt (moving)->chest, belt backed up->chest,
    "burner-inserter": (0.79, 0.86, 0.86, 0.79),  # chest->assembling machine 2
    "inserter": (0.86, 0.93, 0.91, 0.86),
    "long-handed-inserter": (1.25, 1.20, 1.20, 1.25),
    "fast-inserter": (2.50, 2.81, 2.73, 2.50),
}


def test_in_world_throughputs(h):
    h.rcon("dev_measure_clear")
    try:
        rigs = {}
        for ins in INSERTERS:
            for fr, to in SETUPS:
                r = h.rcon("dev_measure_inserter", {"inserter": ins, "from": fr, "to": to})
                assert r["ok"] is True, r
                rigs[r["id"]] = ("inserter", ins, fr, to)
        for lanes in (2, 1):
            r = h.rcon("dev_measure_belt", {"lanes": lanes})
            rigs[r["id"]] = ("belt", lanes)
        for into in ("chest", "belt", "furnace"):
            r = h.rcon("dev_measure_drill", {"into": into})
            rigs[r["id"]] = ("drill", into)
        rigs[h.rcon("dev_measure_furnace")["id"]] = ("furnace",)
        rigs[h.rcon("dev_measure_power", {"assemblers": 10})["id"]] = ("power",)
        r = h.rcon("dev_measure_lab")
        assert r["current"] == "automation", r
        rigs[r["id"]] = ("lab",)

        _run(h, 600)  # belts fill, inserters and machines start
        a = h.rcon("dev_measure_read")
        _run(h, 3600)  # the boiler's and engines' steam buffers fill over the first minute
        b = h.rcon("dev_measure_read")
        _run(h, 3600)
        c = h.rcon("dev_measure_read")
    finally:
        h.rcon("dev_measure_clear")

    def reading(x, rid):
        return next(r for r in x["rigs"] if r["id"] == rid)

    def rate(x, y, rid, key="count"):
        return (reading(y, rid)[key] - reading(x, rid)[key]) / ((y["tick"] - x["tick"]) / 60)

    found = {}
    for rid, what in rigs.items():
        kind = what[0]
        if kind in ("inserter", "belt", "drill"):
            found[what] = rate(a, c, rid)
        elif kind == "furnace":  # its first plate comes ~15 s in: read over the second minute
            found[what] = rate(b, c, rid, "crafted")
            assert rate(b, c, rid) == pytest.approx(found[what], abs=1 / 60 + 1e-9)
        elif kind == "power":
            dt = (c["tick"] - b["tick"]) / 60
            rb, rc = reading(b, rid), reading(c, rid)
            coal = ((rc["coal_inserted"] - rb["coal_inserted"])
                    - (rc["coal_in_fuel"] - rb["coal_in_fuel"])
                    - (rc["burner_remaining_j"] - rb["burner_remaining_j"]) / 4e6) / dt
            found[what] = (rate(b, c, rid, "engine_j") / 1e6, coal, rate(b, c, rid, "gears"))
        elif kind == "lab":
            rc = reading(b, rid)
            assert rc["technology"] == "automation" and rc["unit_count"] == 10 and rc["unit_seconds"] == 10
            # automation's 10 units take 100 s: read over the first minute, before it is done
            found[what] = 1 / (rate(a, b, rid, "progress") * rc["unit_count"])

    print("\nin-world throughputs (items/s over", (c["tick"] - a["tick"]) / 60, "s):")
    for what, v in found.items():
        print("  ", what, v if isinstance(v, tuple) else round(v, 4))

    for ins, want in EXPECTED_INSERTER.items():
        for (fr, to), w in zip(SETUPS, want):
            got = found[("inserter", ins, fr, to)]
            assert got == pytest.approx(w, rel=0.05), (ins, fr, to, got)
    assert found[("belt", 2)] == pytest.approx(15, rel=0.01)
    assert found[("belt", 1)] == pytest.approx(7.5, rel=0.01)
    for into in ("chest", "belt", "furnace"):  # furnace: ore delivered (plates + ore inside)
        assert found[("drill", into)] == pytest.approx(0.5, rel=0.03), into
    assert found[("furnace",)] == pytest.approx(1 / 3.2, rel=0.01)
    mw, coal, gears = found[("power",)]
    assert gears == pytest.approx(10 * 0.75 / 0.5, rel=0.01)  # every assembler always working
    assert mw == pytest.approx(1.55, rel=0.02)  # 10 x (150 kW + 5 kW drain)
    assert coal == pytest.approx(mw / 4, rel=0.05)  # coal 4 MJ, boiler and engine 100%
    assert found[("lab",)] == pytest.approx(10, rel=0.02)
