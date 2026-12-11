"""The player's rule: attack notices come first and override everything else."""
from autopilot.attacks import RECENT_TICKS, AttackLog


def ev(kind, name, x, y, tick, cause="small-biter"):
    return {"event": kind, "name": name, "position": {"x": x, "y": y}, "cause": cause,
            "tick": tick}


def test_events_fold_into_places():
    log = AttackLog()
    log.add([ev("attacked", "electric-mining-drill", 732.5, 4.5, 100),
             ev("destroyed", "electric-mining-drill", 732.5, 4.5, 160),
             ev("destroyed", "transport-belt", 730.5, 3.5, 200),
             ev("attacked", "stone-furnace", -10, 5, 150, cause="medium-biter"),
             {"event": "built", "name": "x", "position": {"x": 0, "y": 0}}])
    s = log.summary(260)
    assert [p["at"]["x"] for p in s["places"]] == [732.5, -10]   # most recent first
    east = s["places"][0]
    assert east["destroyed"] == {"electric-mining-drill": 1, "transport-belt": 1}
    assert east["attacked"] == 1 and east["by"] == ["small-biter"] and east["seconds_ago"] == 1


def test_a_quiet_place_drops_out():
    log = AttackLog()
    log.add([ev("attacked", "wall", 0, 0, 100)])
    assert log.summary(100 + RECENT_TICKS) is not None
    assert log.summary(101 + RECENT_TICKS) is None


async def test_every_result_opens_with_under_attack_until_quiet(tools, fake_game):
    tools.server.game.observation_events = True
    fake_game.game_events.append(ev("destroyed", "electric-mining-drill", 732.5, 4.5,
                                    fake_game.tick))
    import json
    raw = await tools.raw("observe_self", {})
    text = raw.content[0].text
    assert text.startswith('{"under_attack":')
    r = json.loads(text)
    assert r["under_attack"]["places"][0]["destroyed"] == {"electric-mining-drill": 1}
    # the next result carries it too, though the events were delivered once
    r2 = await tools.call("observe_self")
    assert "game_events" not in r2 and "under_attack" in r2
    fake_game.tick += RECENT_TICKS + 1
    assert "under_attack" not in await tools.call("observe_self")


def test_one_attack_across_a_grid_line_is_one_place():
    log = AttackLog()
    log.add([ev("attacked", "belt", 415.5, -41.5, 10), ev("destroyed", "belt", 417.5, -41.5, 12)])
    assert len(log.summary(20)["places"]) == 1


def test_hits_on_the_character_come_first():
    log = AttackLog()
    log.add([ev("attacked", "stone-furnace", 5, 5, 100),
             {"event": "attacked", "name": "character", "position": {"x": 1, "y": 2},
              "cause": "small-biter", "health": 180, "tick": 110}])
    s = log.summary(120)
    assert list(s)[0] == "you" and s["you"]["health"] == 180 and s["you"]["by"] == ["small-biter"]
    assert len(s["places"]) == 1 and "defend yourself" in s["notice"]
    assert log.summary(111 + RECENT_TICKS) is None
