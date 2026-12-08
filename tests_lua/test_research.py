"""actions/research.lua (set_research) and ap_research against the fake world's technologies,
which follow what 2.1.25 allows (measured): queue a technology whose prerequisites are researched
or queued earlier; trigger technologies are not queued; at most 7 in the queue."""
import pytest


def run(rt, cid="r1", **args):
    tick = rt.game.tick
    r = rt.act(cid, "set_research", args)
    if r.get("ok") is False:
        return r
    s = rt.status(cid)
    assert s["status"] != "running" and s["report"]["ticks"] == 0
    assert rt.game.tick == tick and rt.game.tick_paused is True  # instant
    return s


def research(rt, *names):
    for n in names:
        rt.world.technologies[n].researched = True


def queue(rt):
    q = rt.world.queue
    return [q[i] for i in range(1, len(q) + 1)]


@pytest.fixture
def lab_ready(rt):
    research(rt, "electronics", "steam-power", "automation-science-pack")
    return rt


def test_set_automation(lab_ready):
    rt = lab_ready
    s = run(rt, technology="automation")
    assert s["status"] == "finished", s
    assert s["report"]["current"] == "automation" and s["report"]["queue"] == ["automation"]
    assert queue(rt) == ["automation"]


def test_technology_goes_to_the_front_and_keeps_the_rest(lab_ready):
    rt = lab_ready
    run(rt, "a", queue=["automation", "logistics"])
    s = run(rt, "b", technology="military")
    assert s["report"]["queue"] == ["military", "automation", "logistics"]
    s = run(rt, "c", technology="logistics")
    assert s["report"]["queue"] == ["logistics", "military", "automation"]
    assert s["report"]["current"] == "logistics"
    s = run(rt, "d", technology="logistics")
    assert s["status"] == "finished" and s["report"]["unchanged"] is True


def test_queue_with_prerequisites_queued_earlier(lab_ready):
    rt = lab_ready
    s = run(rt, queue=["military", "physical-projectile-damage-1"])
    assert s["status"] == "finished" and queue(rt) == ["military", "physical-projectile-damage-1"]


def test_prerequisite_after_it_is_prerequisites_missing(lab_ready):
    rt = lab_ready
    run(rt, "a", technology="automation")
    s = run(rt, "b", queue=["physical-projectile-damage-1", "military"])
    assert (s["status"], s["reason"]) == ("blocked", "prerequisites_missing"), s
    assert s["report"]["missing"] == ["military"]
    assert s["report"]["refused"] == "physical-projectile-damage-1"
    assert queue(rt) == ["automation"]  # unchanged
    s = run(rt, "c", technology="physical-projectile-damage-1")
    assert s["reason"] == "prerequisites_missing" and "military" in s["report"]["detail"]


def test_missing_prerequisites_from_the_start(rt):
    s = run(rt, technology="automation")
    assert (s["status"], s["reason"]) == ("blocked", "prerequisites_missing")
    assert s["report"]["missing"] == ["automation-science-pack"]
    assert queue(rt) == []


def test_already_researched(lab_ready):
    rt = lab_ready
    research(rt, "automation")
    s = run(rt, technology="automation")
    assert (s["status"], s["reason"]) == ("blocked", "already_researched")


def test_trigger_technology_is_unavailable_with_the_trigger(rt):
    s = run(rt, technology="electronics")
    assert (s["status"], s["reason"]) == ("blocked", "unavailable"), s
    assert s["report"]["trigger"] == "craft-item 10 copper-plate"
    assert "copper-plate" in s["report"]["detail"]


def test_disabled_is_unavailable(rt):
    s = run(rt, technology="secret")
    assert (s["status"], s["reason"]) == ("blocked", "unavailable")


def test_queue_full(lab_ready):
    rt = lab_ready
    run(rt, "a", queue=["automation", "logistics", "military", "fast-inserter", "turrets",
                        "stone-wall", "optics"])
    assert len(queue(rt)) == 7
    s = run(rt, "b", technology="physical-projectile-damage-1")
    assert (s["status"], s["reason"]) == ("blocked", "queue_full")
    assert len(queue(rt)) == 7


def test_empty_queue_stops_research(lab_ready):
    rt = lab_ready
    run(rt, "a", technology="automation")
    s = run(rt, "b", queue=[])
    assert s["status"] == "finished" and queue(rt) == []
    assert "current" not in s["report"]


def test_game_takes_less_than_asked_is_rejected_and_restored(lab_ready):
    rt = lab_ready
    run(rt, "a", technology="automation")
    rt.world.queue_keeps_only = 1
    s = run(rt, "b", queue=["military", "logistics"])
    assert (s["status"], s["reason"]) == ("blocked", "rejected"), s
    assert queue(rt) == ["automation"]


@pytest.mark.parametrize("args,word", [
    ({}, "technology"),
    ({"technology": "automation", "queue": ["automation"]}, "not both"),
    ({"technology": ""}, "technology"),
    ({"technology": "no-such-tech"}, "unknown technology"),
    ({"queue": ["automation", "automation"]}, "twice"),
    ({"queue": ["a", "b", "c", "d", "e", "f", "g", "h"]}, "at most 7"),
    ({"queue": {"x": "automation"}}, "list"),
    ({"queue": ["automation", 5]}, "list"),
    ({"queue": ["automation", "no-such-tech"]}, "unknown technology"),
])
def test_bad_args(lab_ready, args, word):
    r = lab_ready.act("x", "set_research", args)
    assert r["ok"] is False and r["error"] == "bad_args" and word in r["detail"], r
    assert queue(lab_ready) == []


def test_no_reach_needed(lab_ready):
    rt = lab_ready
    rt.character.position = rt.lua.table_from({"x": 5000, "y": 5000})
    assert run(rt, technology="automation")["status"] == "finished"


# ------------------------------------------------------------------ ap_research

def test_ap_research_at_the_start(rt):
    r = rt.invoke("ap_research")
    assert r["ok"] is True
    names = [t["name"] for t in r["available"]]
    assert names == ["electronics", "steam-power"]  # sorted; trigger technologies
    el = r["available"][0]
    assert el["trigger"] == "craft-item 10 copper-plate" and "cost" not in el
    assert r["available_total"] == 2 and r["researched_count"] == 0
    assert "current" not in r and r["queue"] == {}  # empty Lua table: {} on the wire


def test_ap_research_costs_current_and_progress(lab_ready):
    rt = lab_ready
    run(rt, technology="automation")
    rt.world.research_progress = 0.256
    r = rt.invoke("ap_research")
    assert r["current"] == "automation" and r["progress"] == 0.26
    assert r["queue"] == ["automation"]
    auto = next(t for t in r["available"] if t["name"] == "automation")
    assert auto["cost"] == {"packs": {"automation-science-pack": 1}, "count": 10,
                            "seconds_per_unit": 10}
    assert "physical-projectile-damage-1" not in [t["name"] for t in r["available"]]


def test_ap_research_one_technology(rt):
    r = rt.invoke("ap_research", {"technology": "automation"})
    t = r["technology"]
    assert t["name"] == "automation" and t["researched"] is False
    assert t["prerequisites"] == [{"name": "automation-science-pack", "researched": False}]
    assert t["unlocks"] == ["assembling-machine-1"]
    r = rt.invoke("ap_research", {"technology": "nope"})
    assert r["ok"] is False and r["error"] == "bad_args"


def test_ap_research_caps_the_list(lab_ready, monkeypatch):
    rt = lab_ready
    rt.lua.globals().require("scripts.observe").MAX_AVAILABLE = 2
    r = rt.invoke("ap_research")
    assert len(r["available"]) == 2 and r["available_total"] == 7
