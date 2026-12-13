"""upgrade against the real game (2.1.25), server-only (no player: place's checked fallback):
six inserters facing four ways become fast-inserters, same positions and directions, and the
inserter items come back to the inventory."""
import pytest

from test_ingame_actions import act, wait_end
from test_ingame_place import at, h, inventory, place, setup  # noqa: F401  (h: the fixture)

DIRS = ["north", "east", "south", "west", "east", "north"]


def test_six_inserters_upgrade_in_place(h):  # noqa: F811
    setup(h, inserter=6, fast_inserter=6)
    for i, d in enumerate(DIRS):
        s = place(h, f"i{i}", item="inserter", x=2.5 + i, y=0.5, direction=d)
        assert s["status"] == "finished", s
    assert inventory(h) == {"fast-inserter": 6}
    act(h, "up", "upgrade", {"x1": -5, "y1": -5, "x2": 15, "y2": 5, "from": "inserter",
                              "to": "fast-inserter"})
    s = wait_end(h, "up")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["replaced"] == 6 and r["remaining_in_area"] == 0, r
    found = {}
    for i, d in enumerate(DIRS):
        es = [e for e in at(h, 2.5 + i, 0.5, 0.3) if e["type"] == "inserter"]
        assert [e["name"] for e in es] == ["fast-inserter"], es
        assert es[0]["direction"] == d
        h.built.append(es[0]["unit_number"])
        found[i] = es[0]
    assert inventory(h) == {"inserter": 6}
