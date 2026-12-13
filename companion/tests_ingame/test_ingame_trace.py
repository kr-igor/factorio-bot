"""ap_trace against the real game (2.1.25), server-only: an item's supply chain followed backwards
near a place. Scenes by autopilot-devtools: starved_line (one stone furnace's plates on a belt
along three gear assemblers), no_gears with recipe burner-mining-drill (nothing makes stone furnaces)."""
import json

from test_ingame_actions import teleport
from test_ingame_contamination import h  # noqa: F401  (the h fixture: a run, scenes cleared)
from test_ingame_observe_scale import ok, wait_ticks


def centre(sc):
    a = sc["area"]
    return a["x1"] + 10, a["y1"] + 8


def test_gears_wait_for_plates_and_one_furnace_is_too_few(h):
    sc = ok(h, "dev_scene", {"kind": "starved_line"})
    x, y = centre(sc)
    teleport(h, x, y + 6)
    wait_ticks(h, "w1", 60 * 20)
    args = {"item": "iron-gear-wheel", "x": x, "y": y, "radius": 20}
    tick = ok(h, "ap_poll")["tick"]
    first = ok(h, "ap_trace", args)
    assert first["tick"] == tick  # a read: no game time
    plate = first["tree"]["short_of"][0]
    belt = [d for d in plate["delivered_by"] if d["kind"] == "belt"]
    assert belt and belt[0].get("measuring") is True, plate
    wait_ticks(h, "w2", 60 * 5)
    r = ok(h, "ap_trace", args)
    print("ap_trace:", json.dumps(r))
    assert len(json.dumps(r, separators=(",", ":"))) <= 4100
    t, v = r["tree"], r["verdict"]
    mb = t["made_by"]
    assert mb["machines"] == 3 and mb["rate_per_s_max"] == 3  # 0.5 speed / 0.5 s: 1 gear / s each
    assert "rate_per_s" in mb and 0 < mb["rate_per_s"] < 0.6, mb   # plates for ~0.16 gears / s
    assert v["verdict"] == "producers_idle_inputs" and v["missing"] == "iron-plate", v
    plate = t["short_of"][0]
    assert plate["item"] == "iron-plate" and plate["made_by"]["machines"] == 1
    assert plate["made_by"]["working"] == 1 and plate["used_by"]["demand_per_s"] == 6
    assert v["stops_at"]["case"] == "too_few_producers"
    assert v["stops_at"]["detail"]["machines_needed"] == 20   # 6 / (1 / 3.2 s)
    belt = [d for d in plate["delivered_by"] if d["kind"] == "belt"][0]
    assert belt["capacity_per_s"] == 15 and "flow_per_s" in belt and belt["flow_per_s"] < 1, belt
    assert belt["state"] in ("starved", "flowing"), belt


def test_nothing_makes_furnaces_no_producer(h):
    sc = ok(h, "dev_scene", {"kind": "no_gears", "recipe": "burner-mining-drill"})
    am = sc["assembler"]
    teleport(h, am["position"]["x"], am["position"]["y"] + 4)
    wait_ticks(h, "w1", 60)
    r = ok(h, "ap_trace", {"item": "stone-furnace"})
    print("ap_trace:", json.dumps(r))
    v, t = r["verdict"], r["tree"]
    assert v["verdict"] == "no_producer" and v["item"] == "stone-furnace", v
    assert t["made_by"]["machines"] == 0 and "elsewhere" not in t["made_by"]
    assert t["used_by"]["machines"] == 1 and t["used_by"]["waiting"] == 1
    assert t["delivered_by"] == [{"kind": "hand", "machines": 1}]
    bad = h.rcon("ap_trace", {"item": "no-such-item"})
    assert bad["ok"] is False and bad["error"] == "bad_args"
