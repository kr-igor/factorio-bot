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
    from autopilot.delegate import Delegation
    from autopilot.tools import build_server
    settings.poll_interval_s = 0.02
    game.observation_events = True
    digest = Digest()
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    ex = build_server(game, run, settings, role="executor", delegation=d, news_digest=digest)
    fake_game.game_events = [underused("nauvis", 2), {"event": "rocket_ready", "count": 1},
                             {"event": "power_low"}]
    r = await ex.dispatch("observe_self", {})
    assert [e["event"] for e in r["game_events"]["events"]] == ["power_low"]
    planner = build_server(game, run, settings, news_digest=digest)
    r = await planner.dispatch("observe_self", {})
    assert [e["event"] for e in r["game_events"]["events"]] == ["machines_underused"]


def low(x=100, minutes=25, surface="nauvis"):
    return {"event": "resources_low", "surface": surface, "resource": "iron-ore", "drills": 6,
            "position": {"x": x, "y": 10}, "minutes_left": minutes, "ore_left": 9000,
            "patches": [{"position": {"x": 300, "y": 10}, "amount": 500000, "tiles": 400,
                         "distance": 200}]}


def test_resources_low_is_not_digested_and_only_the_latest_per_group_is_given():
    d = Digest()
    shown: dict = {}
    d.add([low(minutes=25), low(x=900, minutes=28)], 100)
    d.add([low(minutes=8)], 200)                       # the same group, a later stage
    out = d.take(300, shown)
    assert [(e["position"]["x"], e["minutes_left"]) for e in out] == [(900, 28), (100, 8)]
    assert d.take(400, shown) == []                    # given once


async def test_resources_low_a_sub_session_sees_reaches_the_planner_at_once(
        game, run, settings, live_run, fake_game):
    from autopilot.delegate import Delegation
    from autopilot.tools import build_server
    settings.poll_interval_s = 0.02
    game.observation_events = True
    digest = Digest()
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    ex = build_server(game, run, settings, role="executor", delegation=d, news_digest=digest)
    fake_game.game_events = [low(), {"event": "power_low"}]
    r = await ex.dispatch("observe_self", {})
    assert [e["event"] for e in r["game_events"]["events"]] == ["power_low"]
    planner = build_server(game, run, settings, news_digest=digest)
    fake_game.game_events = [{"event": "power_low"}]
    r = await planner.dispatch("observe_self", {})
    assert [e["event"] for e in r["game_events"]["events"]] == ["power_low", "resources_low"]
    fake_game.game_events = [low(x=500)]               # the planner's own: straight through
    r = await planner.dispatch("observe_self", {})
    assert [e["event"] for e in r["game_events"]["events"]] == ["resources_low"]
