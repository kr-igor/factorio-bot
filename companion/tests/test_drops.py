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
