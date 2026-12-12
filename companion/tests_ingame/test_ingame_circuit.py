"""wire / set_circuit / set_combinator and the `circuit` read (ap_circuit) against the real game
(2.1.25), server-only (the test character). Buildings are placed with the real `place`; script
power (an electric-energy-interface) feeds the rig through a real pole."""
import time

import pytest

from test_ingame_actions import act, poll, start_run, status, teleport
from test_ingame_place import h, stock  # noqa: F401  (h is a fixture)
from test_ingame_transfer import build


def run_ticks(h, n):
    """n game ticks at 4x (the most dev_speed allows), then pause."""
    h.rcon("dev_speed", {"speed": 4})
    r = h.rcon("dev_run_ticks", {"ticks": n})
    assert r["ok"] is True, r
    deadline = time.monotonic() + 120
    while True:
        p = h.rcon("dev_ping", {})
        if p["paused"] and p["tick"] >= r["until"]:
            h.rcon("dev_speed", {"speed": 1})
            return
        assert time.monotonic() < deadline, p
        time.sleep(0.05)


def setup(h, **items):
    teleport(h, 0, 0)
    stock(h, **items)
    start_run(h)


def do(h, cid, kind, **args):
    act(h, cid, kind, args)
    s = status(h, cid)
    assert s["status"] in ("finished", "blocked"), s
    return s


def ok(s):
    assert s["status"] == "finished", s
    return s["report"]


def circuit(h, unit):
    r = h.rcon("ap_circuit", {"unit_number": unit})
    assert r.get("ok", True) is not False, r
    return r


def power(h, x, y):
    r = h.rcon("dev_place", {"name": "electric-energy-interface", "positions": [{"x": x, "y": y}],
                             "power_production": 1e7})
    assert r["unit_numbers"], r
    h.built.extend(r["unit_numbers"])


def chest_count(h, unit, item):
    inv = h.rcon("ap_entity", {"unit_number": unit}).get("inventories", {})
    return sum(v.get(item, 0) for v in inv.values())


def signals(h, unit, connector="circuit_red"):
    net = circuit(h, unit)["networks"].get(connector)
    return {s["signal"]: s["count"] for s in (net or {}).get("signals", [])}


# ------------------------------------------------------------------ chest -> inserter

def test_inserter_stops_at_50_plates_and_resumes(h):
    setup(h, wooden_chest=2, inserter=1, small_electric_pole=1)
    src = build(h, "a", "wooden-chest", 2, 0)
    ins = build(h, "b", "inserter", 3, 0, direction="west")
    dst = build(h, "c", "wooden-chest", 4, 0)
    build(h, "d", "small-electric-pole", 3, 2)
    power(h, 5, 3)
    h.rcon("dev_insert", {"unit_number": src, "items": {"iron-plate": 400}, "inventory": "chest"})

    ok(do(h, "w1", "wire", **{"from": dst, "to": ins, "color": "red"}))
    r = ok(do(h, "s1", "set_circuit", unit_number=ins, enable_condition={
        "signal": "iron-plate", "comparator": "<", "constant": 50}))
    assert r["circuit"]["control"]["enable_condition"]["constant"] == 50

    run_ticks(h, 4500)  # a basic inserter swings about once a second
    assert chest_count(h, dst, "iron-plate") == 50
    assert signals(h, ins).get("iron-plate") == 50
    assert circuit(h, ins).get("disabled_by_control") is True
    run_ticks(h, 300)
    assert chest_count(h, dst, "iron-plate") == 50  # it stayed stopped

    s = do(h, "t1", "take", unit_number=dst, item="iron-plate", count=10)
    assert s["status"] == "finished", s
    run_ticks(h, 1800)
    assert chest_count(h, dst, "iron-plate") == 50  # fed back up to the limit
    assert chest_count(h, src, "iron-plate") == 400 - 50 - 10


# ------------------------------------------------------------------ constant combinator -> lamp

def test_constant_combinator_wired_to_a_lamp(h):
    setup(h, constant_combinator=1, small_lamp=1, small_electric_pole=1)
    cc = build(h, "a", "constant-combinator", 2, 0)
    lamp = build(h, "b", "small-lamp", 4, 0)
    build(h, "c", "small-electric-pole", 3, 2)
    power(h, 5, 3)
    r = ok(do(h, "s0", "set_combinator", unit_number=cc,
              signals=[{"signal": "signal-A", "count": 3}]))
    assert {x["signal"]: x["count"] for x in r["circuit"]["control"]["signals"]} == {"signal-A": 3}
    ok(do(h, "w1", "wire", **{"from": cc, "to": lamp, "color": "green"}))
    ok(do(h, "s1", "set_circuit", unit_number=lamp, enable_condition={
        "signal": "signal-A", "comparator": ">", "constant": 0}))
    run_ticks(h, 30)
    assert signals(h, lamp, "circuit_green") == {"signal-A": 3}
    assert not circuit(h, lamp).get("disabled_by_control")
    # the constant goes to 0: the lamp's condition fails and the game says so
    ok(do(h, "s2", "set_combinator", unit_number=cc, signals=[{"signal": "signal-A", "count": 0}]))
    run_ticks(h, 30)
    assert circuit(h, lamp).get("disabled_by_control") is True
    # cutting the wire leaves the lamp with nothing on its network
    r = ok(do(h, "w2", "wire", **{"from": cc, "to": lamp, "color": "green", "connect": False}))
    assert r["connected"] is False
    assert not circuit(h, lamp)["wires"]


# ------------------------------------------------------------------ decider -> belt

def test_decider_combinator_controls_a_belt(h):
    setup(h, constant_combinator=1, decider_combinator=1, transport_belt=1,
          small_electric_pole=1)
    cc = build(h, "a", "constant-combinator", 2, 0)
    dec = build(h, "b", "decider-combinator", 4, 0, direction="east")
    belt = build(h, "c", "transport-belt", 7, 0, direction="east")
    build(h, "d", "small-electric-pole", 5, 2)
    power(h, 7, 3)
    ok(do(h, "s0", "set_combinator", unit_number=cc,
          signals=[{"signal": "iron-plate", "count": 100}]))
    ok(do(h, "w1", "wire", **{"from": cc, "to": dec, "color": "red", "to_side": "input"}))
    ok(do(h, "w2", "wire", **{"from": dec, "to": belt, "color": "red", "from_side": "output"}))
    r = ok(do(h, "s1", "set_combinator", unit_number=dec,
              conditions=[{"signal": "iron-plate", "comparator": ">", "constant": 50}],
              outputs=[{"signal": "signal-A", "count": 1}]))
    assert r["circuit"]["control"]["parameters"]["outputs"][0]["count"] == 1
    ok(do(h, "s2", "set_circuit", unit_number=belt, enable_condition={
        "signal": "signal-A", "comparator": ">", "constant": 0}, read_contents=True,
        read_mode="hold"))
    run_ticks(h, 30)
    assert signals(h, belt) == {"signal-A": 1}
    assert not circuit(h, belt).get("disabled_by_control")
    assert circuit(h, dec)["control"]["parameters"]["conditions"][0]["constant"] == 50
    ok(do(h, "s3", "set_combinator", unit_number=cc,
          signals=[{"signal": "iron-plate", "count": 10}]))
    run_ticks(h, 30)
    assert signals(h, belt) == {}
    assert circuit(h, belt).get("disabled_by_control") is True


def test_arithmetic_combinator_doubles_a_signal(h):
    setup(h, constant_combinator=1, arithmetic_combinator=1, small_lamp=1,
          small_electric_pole=1)
    cc = build(h, "a", "constant-combinator", 2, 0)
    ar = build(h, "b", "arithmetic-combinator", 4, 0, direction="east")
    lamp = build(h, "c", "small-lamp", 7, 0)
    build(h, "d", "small-electric-pole", 5, 2)
    power(h, 7, 3)
    ok(do(h, "s0", "set_combinator", unit_number=cc, signals=[{"signal": "signal-A", "count": 21}]))
    ok(do(h, "w1", "wire", **{"from": cc, "to": ar, "color": "red", "to_side": "input"}))
    ok(do(h, "w2", "wire", **{"from": ar, "to": lamp, "color": "red", "from_side": "output"}))
    ok(do(h, "s1", "set_combinator", unit_number=ar, first="signal-A", op="*", second=2,
          output="signal-B"))
    run_ticks(h, 30)
    assert signals(h, lamp) == {"signal-B": 42}


# ------------------------------------------------------------------ refusals

def test_out_of_reach_is_refused_and_nothing_changes(h):
    setup(h, constant_combinator=1, small_lamp=1)
    cc = build(h, "a", "constant-combinator", 2, 0)
    lamp = build(h, "b", "small-lamp", 4, 0)
    teleport(h, 60, 0)
    s = do(h, "w1", "wire", **{"from": cc, "to": lamp, "color": "red"})
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach", s
    s = do(h, "s1", "set_circuit", unit_number=lamp, enable_condition={
        "signal": "signal-A", "comparator": ">", "constant": 0})
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach", s
    s = do(h, "s2", "set_combinator", unit_number=cc,
           signals=[{"signal": "signal-A", "count": 1}])
    assert s["status"] == "blocked" and s["reason"] == "out_of_reach", s
    teleport(h, 0, 0)
    assert not circuit(h, lamp)["wires"]
    assert not circuit(h, cc)["control"].get("signals")
    assert not circuit(h, lamp)["control"].get("enable_condition", {}).get("signal")


def test_wire_beyond_the_wires_reach_is_refused(h):
    setup(h, constant_combinator=2)
    a = build(h, "a", "constant-combinator", -9, 0)
    b = build(h, "b", "constant-combinator", 9, 0)
    s = do(h, "w1", "wire", **{"from": a, "to": b, "color": "red"})
    assert s["status"] == "blocked" and s["reason"] == "wire_too_far", s
    assert not circuit(h, a)["wires"]


def test_bad_arguments_are_refused(h):
    setup(h, constant_combinator=1, small_lamp=1)
    cc = build(h, "a", "constant-combinator", 2, 0)
    lamp = build(h, "b", "small-lamp", 4, 0)
    r = h.rcon("ap_act", {"command_id": "x1", "kind": "set_circuit", "args": {
        "unit_number": lamp, "enable_condition": {"signal": "no-such-thing", "comparator": "<",
                                                  "constant": 1}}})
    assert r["ok"] is False and r["error"] == "bad_args", r
    r = h.rcon("ap_act", {"command_id": "x2", "kind": "wire", "args": {
        "from": cc, "to": lamp, "color": "blue"}})
    assert r["ok"] is False and r["error"] == "bad_args", r
    r = h.rcon("ap_act", {"command_id": "x3", "kind": "set_combinator", "args": {
        "unit_number": lamp, "signals": []}})
    assert r["ok"] is False and r["error"] == "bad_args", r
