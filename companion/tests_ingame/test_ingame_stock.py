"""ap_stock against the real game (2.1.25), server-only: chests of ours holding an item are listed
nearest first with the total; a furnace's finished output counts, its input does not."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_machines import clear_spot, ok, put


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def test_stored_items_are_found_nearest_first(h):
    teleport(h, 0, 0)
    start_run(h)
    before = h.rcon("ap_stock", {"items": ["stone", "stone-brick"]})
    assert before["ok"] is True, before
    base = before["items"]["stone"]["total"]
    x0, y0 = clear_spot(h, 12, 4)
    near = put(h, "wooden-chest", x0 + 1, y0 + 1)
    far = put(h, "wooden-chest", x0 + 9, y0 + 1)
    furnace = put(h, "stone-furnace", x0 + 5, y0 + 2)
    ok(h, "dev_insert", {"unit_number": near, "items": {"stone": 12}})
    ok(h, "dev_insert", {"unit_number": far, "items": {"stone": 40}})
    ok(h, "dev_insert", {"unit_number": furnace, "items": {"stone": 10}})  # its input
    teleport(h, x0, y0)
    r = h.rcon("ap_stock", {"items": ["stone", "stone-brick"], "nearest": 10})
    print("ap_stock:", r)
    s = r["items"]["stone"]
    assert r["ok"] is True and s["total"] == base + 52
    ours = [n for n in s["nearest"] if n["unit_number"] in (near, far)]
    assert [n["unit_number"] for n in ours] == [near, far]
    assert ours[0]["count"] == 12 and ours[0]["inventory"] == "chest"
    assert furnace not in [n["unit_number"] for n in s["nearest"]]
