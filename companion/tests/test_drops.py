"""production_drop: a science pack whose last minute is under half its ten-minute rate."""
from autopilot.drops import CHECK_TICKS, drops


def rate(v):
    return {"produced_per_min": v}


def test_a_fall_to_under_half_is_a_drop():
    d = drops({"automation-science-pack": rate(12), "logistic-science-pack": rate(40)},
              {"automation-science-pack": rate(44), "logistic-science-pack": rate(45)})
    assert d == [{"item": "automation-science-pack", "now_per_min": 12, "before_per_min": 44}]


def test_small_or_new_lines_are_not_judged():
    assert drops({"x": rate(0)}, {"x": rate(5)}) == []
    assert drops({"x": rate(30)}, {"x": rate(10)}) == []


async def test_tool_results_open_with_the_drop_until_it_recovers(tools, fake_game):
    srv = tools.server
    srv.game.observation_events = True  # as the daemon builds it

    async def prod(args):
        per = 4 if args["seconds"] == 60 else 40
        return {"items": {"automation-science-pack": {"produced_per_min": per}}}
    srv.game.production = prod
    r = await tools.call("observe_self")
    assert list(r)[0] == "production_drop"
    assert r["production_drop"]["items"][0]["item"] == "automation-science-pack"

    async def ok(args):
        return {"items": {"automation-science-pack": {"produced_per_min": 40}}}
    srv.game.production = ok
    fake_game.tick += CHECK_TICKS
    assert "production_drop" not in await tools.call("observe_self")


def test_a_pack_down_for_a_while_stays_reported_against_the_hour():
    d = drops({"logistic-science-pack": rate(0)}, {"logistic-science-pack": rate(2)},
              {"logistic-science-pack": rate(30)})
    assert d == [{"item": "logistic-science-pack", "now_per_min": 0, "before_per_min": 30}]


def test_a_pack_made_before_but_stopped_for_an_hour_is_reported():
    gone = {"produced_per_min": 0, "produced_total": 16557}
    d = drops({"logistic-science-pack": gone}, {"logistic-science-pack": gone},
              {"logistic-science-pack": gone})
    assert d == [{"item": "logistic-science-pack", "now_per_min": 0, "stopped": True,
                  "made_total": 16557}]
    never = {"produced_per_min": 0, "produced_total": 0}
    assert drops({"x": never}, {"x": never}, {"x": never}) == []


def test_the_cause_reads_supplys_trace():
    from autopilot.drops import cause
    t = {"item": "iron-gear-wheel", "steps": [
        {"item": "iron-gear-wheel", "actual_s": 2.2, "producers": 29, "possible_s": 29.5,
         "starved": 5, "lacking": {"iron-plate": 5}},
        {"item": "iron-ore", "actual_s": 12.16, "drills": 48, "working": 19,
         "depleted_drills": 49}]}
    assert cause(t) == [
        "iron-gear-wheel: 2.2/s of possible 29.5/s, 5 of 29 producers starved, lacking "
        "iron-plate (5)",
        "iron-ore: 12.16/s from 48 drills (19 working, 49 depleted)"]
    assert cause(None) is None


async def test_the_drop_shows_once_then_every_five_minutes_and_again_when_items_change(
        tools, fake_game):
    from autopilot.drops import REMIND_TICKS
    srv = tools.server
    srv.game.observation_events = True
    state = {"packs": ["automation-science-pack"]}

    async def prod(args):
        per = 4 if args["seconds"] == 60 else 40
        return {"items": {p: {"produced_per_min": per} for p in state["packs"]}}
    srv.game.production = prod
    assert "production_drop" in await tools.call("observe_self")
    for _ in range(3):                      # same drop, the checks come and go: nothing
        fake_game.tick += CHECK_TICKS
        assert "production_drop" not in await tools.call("observe_self")
    fake_game.tick += REMIND_TICKS          # a reminder after five game minutes
    assert "production_drop" in await tools.call("observe_self")
    assert "production_drop" not in await tools.call("observe_self")
    state["packs"].append("logistic-science-pack")   # a change re-raises at once
    fake_game.tick += CHECK_TICKS
    r = await tools.call("observe_self")
    assert {i["item"] for i in r["production_drop"]["items"]} == {
        "automation-science-pack", "logistic-science-pack"}


def test_the_cause_counts_why_producers_are_not_working():
    from autopilot.drops import cause
    t = {"item": "iron-plate", "steps": [
        {"item": "iron-plate", "actual_s": 3, "producers": 10, "possible_s": 9, "working": 4,
         "starved": 2, "lacking": {"iron-ore": 2},
         "statuses": {"working": 4, "no_fuel": 3, "full_output": 3}},
        {"item": "iron-ore", "actual_s": 1.83, "drills": 18, "working": 2, "depleted_drills": 0,
         "statuses": {"working": 2, "waiting_for_space_in_destination": 7, "no_power": 2,
                      "no_fuel": 7}}]}
    assert cause(t) == [
        "iron-plate: 3/s of possible 9/s, 2 of 10 producers starved, lacking iron-ore (2); "
        "6 of 10 producers not working: full_output 3, no_fuel 3",
        "iron-ore: 1.83/s from 18 drills (2 working, 0 depleted); 16 of 18 drills not working: "
        "no_fuel 7, waiting_for_space_in_destination 7, no_power 2"]
