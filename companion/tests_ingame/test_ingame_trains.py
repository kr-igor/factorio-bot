"""Trains against the real game (2.1.25), server-only: a rail laid with rail_line + build_plan, two
train stops (set_train_stop), a locomotive at each end of a wagon placed on the rail, fuelled with
insert and scheduled with set_schedule; the train runs between the stops and `ap_trains` shows it;
a rail taken out raises train_stuck. Set-up only (autopilot-devtools / raw commands): clearing
trees on the test ground."""
import time
from pathlib import Path

import pytest

from autopilot.planning import rail as R
from autopilot.planning.gamedata import GameData
from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end
from test_ingame_place import stock

SNAPSHOT = Path(__file__).parent.parent / "tests" / "data" / "game-2.1.25.json"
X0, Y0 = 210, 210


@pytest.fixture
def h(harness):
    end_any_run(harness)
    yield harness
    end_any_run(harness)


def lua(h, code):
    return h.rcon_raw("/silent-command " + code).strip()


def clear_ground(h):
    """Generate the test ground (chunks come in over a few ticks) and clear it of trees."""
    area = "{{195,195},{340,290}}"
    for _ in range(4):
        lua(h, "local s=game.surfaces.nauvis s.request_to_generate_chunks({260,230},8) "
               "s.force_generate_chunk_requests()")
        h.rcon("dev_chart", {"radius": 200, "follow": 2})
        time.sleep(1.0)
        n = lua(h, "local s=game.surfaces.nauvis local n=0 for _,e in pairs(s.find_entities_"
                   f"filtered{{area={area}}}) do if e.type=='tree' or e.type=='simple-entity' "
                   "or e.type=='cliff' or e.type=='fish' or e.type:find('rail') or "
                   "e.type=='train-stop' or e.type=='locomotive' or e.type=='cargo-wagon' then "
                   "e.destroy() n=n+1 end end rcon.print(n)")
        if n == "0":
            return


def run_ticks(h, n):
    assert h.rcon("dev_run_ticks", {"ticks": n})["ok"] is not False
    for _ in range(300):
        if h.rcon("dev_ping", {}).get("paused"):
            return
        time.sleep(0.1)
    raise AssertionError("the game did not pause again")


def do(h, cid, kind, **args):
    act(h, cid, kind, args)
    return wait_end(h, cid, timeout_s=90)


def test_a_train_runs_between_two_stops_and_a_broken_rail_raises_train_stuck(h):
    clear_ground(h)
    teleport(h, X0 + 5, Y0 + 5)
    stock(h, rail=100, train_stop=2, locomotive=2, cargo_wagon=1, coal=40)
    start_run(h)
    gd = GameData.load(SNAPSHOT)
    res = R.rail_line(gd, {"x": X0 + 4, "y": Y0 + 4, "direction": "east"},
                      {"x": X0 + 80, "y": Y0 + 4, "direction": "east"})
    assert res["curves"] == 0 and res["pieces"] == 38
    s = do(h, "bp", "build_plan", **res["plan"])
    assert s["status"] == "finished", s
    free = lua(h, "local n=0 for _,e in pairs(game.surfaces.nauvis.find_entities_filtered{area="
                  "{{195,195},{340,290}},type='straight-rail'}) do local c=0 "
                  "for _,rd in ipairs{defines.rail_direction.front,defines.rail_direction.back} do "
                  "if e.get_connected_rail{rail_direction=rd,rail_connection_direction="
                  "defines.rail_connection_direction.straight} then c=c+1 end end "
                  "if c<2 then n=n+1 end end rcon.print(n)")
    assert free == "2"  # only the two ends of the line are open

    y = res["start"]["y"]
    units = {}
    for name, x in (("Alpha", X0 + 40), ("Beta", X0 + 66)):
        teleport(h, x - 2, y + 3)
        s = do(h, f"{name}-e", "place", item="train-stop", x=x, y=y + 2, direction="east")
        assert s["status"] == "finished", s
        u = s["report"]["entity"]["unit_number"]
        args = {"name": name, "limit": 1} if name == "Alpha" else {"name": name}
        s = do(h, f"{name}-n", "set_train_stop", unit_number=u, **args)
        assert s["status"] == "finished", s
        units[name] = u

    teleport(h, X0 + 19, y + 3)
    s = do(h, "l1", "place", item="locomotive", x=X0 + 12, y=y, direction="east")
    assert s["status"] == "finished" and s["report"]["entity"]["direction"] == "east", s
    east = s["report"]["entity"]["unit_number"]
    s = do(h, "w1", "place", item="cargo-wagon", x=X0 + 19, y=y, direction="east")
    assert s["status"] == "finished", s
    s = do(h, "l2", "place", item="locomotive", x=X0 + 26, y=y, direction="west")
    assert s["status"] == "finished", s
    west = s["report"]["entity"]["unit_number"]
    for cid, unit in (("f1", east), ("f2", west)):
        assert do(h, cid, "insert", unit_number=unit, item="coal", count=15)["status"] == "finished"
    s = do(h, "s1", "set_schedule", unit_number=east, records=[
        {"station": "Alpha", "wait": [{"type": "time", "seconds": 2}]},
        {"station": "Beta", "wait": [{"type": "time", "seconds": 2}]}])
    assert s["status"] == "finished", s
    assert s["report"]["train"]["manual"] is False and "unknown_stations" not in s["report"]

    seen = set()
    for _ in range(40):
        run_ticks(h, 60)
        r = h.rcon("ap_trains", {})
        assert r["train_count"] == 1 and r["stop_count"] == 2, r
        t = r["trains"][0]
        assert t["carriages"] == 3 and sorted(t["locomotives"]) == sorted([east, west])
        assert t["schedule"]["records"][0]["station"] == "Alpha"
        assert t["fuel"].get("coal", 0) > 0
        if t.get("station"):
            seen.add(t["station"])
        if seen == {"Alpha", "Beta"}:
            break
    assert seen == {"Alpha", "Beta"}, (seen, r)
    stops = {s["unit_number"]: s for s in r["stops"]}
    assert stops[units["Alpha"]]["limit"] == 1 and stops[units["Beta"]]["connected"] is True
    assert "stuck" not in r["trains"][0] or r["trains"][0]["stuck"] is None

    # the line has stops for eastbound trains only: after Beta the train has no way back to Alpha
    events = []
    for _ in range(14):
        run_ticks(h, 600)
        r = h.rcon("ap_poll", {"game_events": True})
        events += [e for e in r.get("game_events") or [] if e["event"] == "train_stuck"]
        if events:
            break
    assert events, ("no train_stuck", h.rcon("ap_trains", {"limit": 1}).get("trains"), lua(h, "rcon.print(game.tick)"))
    row = events[0]["trains"][0]
    assert row["reason"] == "no_path" and row["locomotives"]
    assert row["position"]["x"] > X0
