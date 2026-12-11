"""set_filters / set_splitter / set_requests / insert_modules / remove_modules and the `settings`
read of `entity` against the real game (2.1.25), server-only (the test character). Buildings are
placed with the real `place`; autopilot-devtools stocks the character (dev_give)."""
import pytest

from test_ingame_actions import act, poll, start_run, status, teleport
from test_ingame_place import h, inventory, stock  # noqa: F401  (h is a fixture)
from test_ingame_transfer import build


def setup(h, **items):
    teleport(h, 0, 0)
    stock(h, **items)
    start_run(h)


def do(h, cid, kind, **args):
    tick = poll(h)["tick"]
    act(h, cid, kind, args)
    s = status(h, cid)
    assert s["status"] in ("finished", "blocked"), s
    assert s["report"]["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick  # instant: no tick ran
    return s


def settings(h, unit):
    r = h.rcon("ap_entity", {"unit_number": unit})
    return r.get("settings")


def test_filter_inserter_whitelists_coal(h):
    setup(h, fast_inserter=1)
    u = build(h, "p", "fast-inserter", 4, 0)
    s = do(h, "f1", "set_filters", unit_number=u, items=["coal"])
    assert s["status"] == "finished", s
    assert s["report"]["settings"]["filters"] == ["coal"]
    assert s["report"]["settings"]["filter_mode"] == "whitelist"
    s = do(h, "f2", "set_filters", unit_number=u, items=["iron-plate", "coal"], mode="blacklist")
    assert settings(h, u)["filters"] == ["iron-plate", "coal"]
    assert settings(h, u)["filter_mode"] == "blacklist"
    do(h, "f3", "set_filters", unit_number=u, items=[])
    assert "filters" not in settings(h, u)


def test_storage_chest_filter(h):
    setup(h, storage_chest=1)
    u = build(h, "p", "storage-chest", 4, 0)
    s = do(h, "f1", "set_filters", unit_number=u, items=["iron-plate"])
    assert s["status"] == "finished", s
    assert settings(h, u) == {"storage_filter": "iron-plate"}


def test_splitter_priority_and_filter(h):
    setup(h, splitter=1)
    u = build(h, "p", "splitter", 4, 0, direction="north")
    s = do(h, "s1", "set_splitter", unit_number=u, input_priority="left",
           output_priority="right", filter="iron-plate")
    assert s["status"] == "finished", s
    assert s["report"]["settings"]["splitter"] == {
        "input_priority": "left", "output_priority": "right", "filter": "iron-plate"}
    do(h, "s2", "set_splitter", unit_number=u, filter="")
    assert "filter" not in settings(h, u)["splitter"]


def test_requester_chest_request_read_back(h):
    setup(h, requester_chest=1)
    u = build(h, "p", "requester-chest", 4, 0)
    s = do(h, "r1", "set_requests", unit_number=u, requests=[
        {"item": "iron-plate", "count": 200}, {"item": "coal", "count": 50}],
        request_from_buffers=True)
    assert s["status"] == "finished", s
    st = settings(h, u)
    assert {(r["item"], r["count"]) for r in st["requests"]} == {("iron-plate", 200),
                                                                 ("coal", 50)}
    assert st["request_from_buffers"] is True
    do(h, "r2", "set_requests", unit_number=u, requests=[{"item": "coal", "count": 5}])
    assert settings(h, u)["requests"] == [{"item": "coal", "count": 5}]
    do(h, "r3", "set_requests", unit_number=u, requests=[])
    assert "requests" not in settings(h, u)


def test_buffer_chest_requests(h):
    setup(h, buffer_chest=1)
    u = build(h, "p", "buffer-chest", 4, 0)
    s = do(h, "r1", "set_requests", unit_number=u, requests=[{"item": "coal", "count": 10}])
    assert s["status"] == "finished", s
    assert settings(h, u)["requests"] == [{"item": "coal", "count": 10}]
    r = h.rcon("ap_act", {"command_id": "r2", "kind": "set_requests",
                          "args": {"unit_number": u, "request_from_buffers": True}})
    assert r["ok"] is False and r["error"] == "bad_args"


def test_speed_modules_into_an_assembler_and_back(h):
    setup(h, assembling_machine_2=1, speed_module=3)
    u = build(h, "p", "assembling-machine-2", 4, 0)
    s = do(h, "m1", "insert_modules", unit_number=u, module="speed-module", count=2)
    assert s["status"] == "finished", s
    assert s["report"]["moved"] == {"speed-module": 2}
    assert len(s["report"]["slots"]) == 2
    assert s["report"]["settings"]["modules"] == {"speed-module": 2}
    assert inventory(h) == {"speed-module": 1}
    s = do(h, "m2", "insert_modules", unit_number=u, module="speed-module", count=1)
    assert s["status"] == "blocked" and s["reason"] == "slots_full", s
    assert inventory(h) == {"speed-module": 1}
    s = do(h, "m3", "remove_modules", unit_number=u)
    assert s["status"] == "finished" and s["report"]["moved"] == {"speed-module": 2}
    assert inventory(h) == {"speed-module": 3}
    s = do(h, "m4", "remove_modules", unit_number=u)
    assert s["status"] == "blocked" and s["reason"] == "no_modules", s


def test_productivity_refused_where_not_allowed(h):
    setup(h, assembling_machine_2=1, productivity_module=2, speed_module=1, beacon=1)
    u = build(h, "p", "assembling-machine-2", 4, 0)
    s = do(h, "c1", "configure", unit_number=u, recipe="transport-belt")
    assert s["status"] == "finished", s
    s = do(h, "m1", "insert_modules", unit_number=u, module="productivity-module")
    assert s["status"] == "blocked" and s["reason"] == "module_not_allowed", s
    assert "productivity" in s["report"]["detail"]
    assert inventory(h) == {"productivity-module": 2, "speed-module": 1, "beacon": 1}
    s = do(h, "c2", "configure", unit_number=u, recipe="iron-gear-wheel")
    s = do(h, "m2", "insert_modules", unit_number=u, module="productivity-module")
    assert s["status"] == "finished", s  # gears allow productivity
    b = build(h, "p2", "beacon", -4, 0)
    s = do(h, "m3", "insert_modules", unit_number=b, module="productivity-module")
    assert s["status"] == "blocked" and s["reason"] == "module_not_allowed", s
    s = do(h, "m4", "insert_modules", unit_number=b, module="speed-module")
    assert s["status"] == "finished", s


def test_a_building_without_slots_or_filters_is_bad_args(h):
    setup(h, stone_furnace=1, speed_module=1)
    u = build(h, "p", "stone-furnace", 4, 0)
    for kind, args in (("insert_modules", {"module": "speed-module"}),
                       ("set_filters", {"items": ["coal"]}),
                       ("set_splitter", {"filter": "coal"}),
                       ("set_requests", {"requests": []})):
        r = h.rcon("ap_act", {"command_id": "x" + kind, "kind": kind,
                              "args": {"unit_number": u, **args}})
        assert r["ok"] is False and r["error"] == "bad_args", (kind, r)
