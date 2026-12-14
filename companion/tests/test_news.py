"""The news digest (news.py): underused / outdated machines and charted resources reach the
planner merged across surfaces, at most once per kind per DIGEST_TICKS, and never sub-sessions."""
from autopilot import compact
from autopilot.news import DIGEST_GROUPS, DIGEST_TICKS, STALE_TICKS, Digest


def underused(surface, n, base=0):
    return {"event": "machines_underused", "surface": surface, "working_pct": 50,
            "groups": [{"name": f"m{base + i}", "count": base + i + 1, "working_pct": 40,
                        "places": [{"x": i, "y": 0, "count": 1}]} for i in range(n)],
            "more_groups": 2}


def test_one_digest_per_kind_merges_surfaces_and_keeps_the_biggest_groups():
    d = Digest()
    d.add([underused("nauvis", 8), underused("vulcanus", 8, base=100)], 0)
    [e] = d.take(0, {})
    assert e["event"] == "machines_underused" and len(e["groups"]) == DIGEST_GROUPS
    assert all(g["surface"] == "vulcanus" for g in e["groups"])  # the most idle machines
    assert e["more_groups"] == 2 + 2 + 8 and e["surfaces"] == 2


def test_one_surface_keeps_its_own_shape():
    d = Digest()
    d.add([underused("nauvis", 3)], 0)
    [e] = d.take(0, {})
    assert e["surface"] == "nauvis" and e["working_pct"] == 50 and e["more_groups"] == 2
    assert all("surface" not in g for g in e["groups"])


def test_the_digest_is_rate_limited_and_only_when_news_came():
    d, shown = Digest(), {}
    d.add([underused("nauvis", 3)], 0)
    assert d.take(0, shown)
    d.add([underused("vulcanus", 3)], 100)
    assert d.take(100, shown) == []                   # too soon
    assert len(d.take(DIGEST_TICKS, shown)) == 1      # due, with news
    assert d.take(3 * DIGEST_TICKS, shown) == []      # due, but nothing new
    assert d.take(0, {}) != []                        # another session's first look


def test_a_surface_that_stopped_reporting_drops_out():
    d = Digest()
    d.add([underused("nauvis", 3)], 0)
    d.add([underused("vulcanus", 3)], STALE_TICKS["machines_underused"] + 10)
    [e] = d.take(STALE_TICKS["machines_underused"] + 10, {})
    assert e["surface"] == "vulcanus"


def test_charted_patches_are_the_nearest_new_ones():
    d, shown = Digest(), {}
    d.add([{"event": "resources_charted", "surface": "nauvis",
            "patches": [{"resource": "iron-ore", "distance": 50 - i} for i in range(10)],
            "more": 3}], 0)
    [e] = d.take(0, shown)
    assert len(e["patches"]) == DIGEST_GROUPS and e["patches"][0]["distance"] == 41
    assert e["more"] == 3 + 2 and e["surface"] == "nauvis"
    d.add([{"event": "resources_charted", "surface": "nauvis",
            "patches": [{"resource": "stone", "distance": 9}]}], 10)
    [e] = d.take(DIGEST_TICKS, shown)
    assert e["patches"] == [{"resource": "stone", "distance": 9}]


def test_several_supply_shorts_of_a_surface_come_as_one():
    ev = {"events": [{"event": "supply_short", "item": "a", "machines": 5, "surface": "n"},
                     {"event": "power_low"},
                     {"event": "supply_short", "item": "b", "machines": 6, "surface": "n"},
                     {"event": "supply_short", "item": "c", "machines": 7, "surface": "v"}]}
    out = compact.events(ev, {})["events"]
    assert out == [{"event": "supply_short", "items": [{"item": "a", "machines": 5},
                                                       {"item": "b", "machines": 6}],
                    "surface": "n"},
                   {"event": "power_low"},
                   {"event": "supply_short", "item": "c", "machines": 7, "surface": "v"}]


async def test_the_planner_gets_news_as_a_digest(tools, fake_game):
    tools.server.game.observation_events = True
    fake_game.game_events = [underused("nauvis", 2), {"event": "power_low"}]
    r = await tools.call("observe_self")
    assert [e["event"] for e in r["game_events"]["events"]] == ["power_low",
                                                               "machines_underused"]
    fake_game.game_events = [underused("nauvis", 3)]
    r = await tools.call("observe_self")
    assert "game_events" not in r                     # within DIGEST_TICKS: held


async def test_sub_sessions_never_see_news_and_feed_the_planners_digest(game, run, settings,
                                                                         live_run, fake_game):
    from conftest import ToolCaller

    from autopilot.delegate import Delegation
    from autopilot.tools import build_server
    settings.poll_interval_s = 0.02
    game.observation_events = True
    digest = Digest()
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    ex = ToolCaller(build_server(game, run, settings, role="executor", delegation=d,
                                 news_digest=digest))
    fake_game.game_events = [underused("nauvis", 2), {"event": "rocket_ready", "count": 1},
                             {"event": "power_low"}]
    r = await ex.call("observe_self")
    assert [e["event"] for e in r["game_events"]["events"]] == ["power_low"]
    planner = ToolCaller(build_server(game, run, settings, news_digest=digest))
    r = await planner.call("observe_self")
    assert [e["event"] for e in r["game_events"]["events"]] == ["machines_underused"]
