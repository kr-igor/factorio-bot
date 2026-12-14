"""The player's rules and lessons typed into the game's window: the mod's `notes` in ap_poll
reach this game's adjustments (source "player"), the live session (a `player_note` game event)
and the prompt (the player's rules first)."""
import asyncio
import json
import time

import pytest

from autopilot import launcher, lessons
from autopilot.runs import Run, lineage_adjustments_path

LID = "a" * 32


async def step_until(daemon, cond, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await daemon.step()
        await asyncio.sleep(0.02)


def test_append_player_entry(tmp_path):
    p = tmp_path / "adjustments.jsonl"
    e = lessons.append_player(p, "rule", "  never build\non the lake ", 1234)
    assert e["source"] == "player" and e["kind"] == "rule" and e["text"] == "never build on the lake"
    assert e["evidence"] == {"tool": "window", "tick": 1234}
    assert json.loads(p.read_text().splitlines()[0]) == e
    with pytest.raises(lessons.LessonError) as x:
        lessons.append_player(p, "lesson", "NEVER build on the lake", 1)
    assert x.value.code == "duplicate_lesson"
    for bad in (("note", "x"), ("rule", "  "), ("rule", "y" * 301)):
        with pytest.raises(lessons.LessonError):
            lessons.append_player(p, *bad)
    assert len(lessons.entries(p)) == 1


def test_prompt_shows_the_players_rules_first_and_labelled(tmp_path):
    p = tmp_path / "adjustments.jsonl"
    lessons.append(p, "belts carry the character", {"tool": "walk_to", "result_quote": "q"})
    lessons.append_player(p, "lesson", "the lake is south", 5)
    lessons.append_player(p, "rule", "no coal for power", 6)
    text = lessons.prompt_section(None, p)
    rules_at = text.index("Rules from the player for this game")
    adj_at = text.index("This game's lessons")
    assert rules_at < adj_at
    head, tail = text[rules_at:adj_at], text[adj_at:]
    assert "as binding as your system prompt's" in head
    assert "no coal for power" in head and "the lake is south" not in head
    assert "the lake is south" in tail and "belts carry the character" in tail
    assert "no coal for power" not in tail and "- the lake is south (player)" in tail
    # no player rule: no such section
    q = tmp_path / "other.jsonl"
    lessons.append_player(q, "lesson", "a fact", 1)
    assert "Rules from the player" not in lessons.prompt_section(None, q)


def test_system_prompt_names_player_notes():
    text = launcher.render_system_prompt("make plates", pause_while_thinking=False)
    assert "`player_note`" in text and "same weight as the rules above" in text


async def test_idle_note_goes_to_the_loaded_games_lineage(daemon, fake_game, dsettings):
    fake_game.lineage_id = LID
    fake_game.player_note("rule", "keep belts straight")
    await daemon.step()
    path = lineage_adjustments_path(dsettings.runs_dir, LID)
    (e,) = lessons.entries(path)
    assert (e["source"], e["kind"], e["text"]) == ("player", "rule", "keep belts straight")
    assert e["evidence"] == {"tool": "window", "tick": fake_game.tick}
    await daemon.step()  # the ack goes with the next poll
    assert fake_game.player_notes[0]["seen"] is True
    await daemon.step()
    assert len(lessons.entries(path)) == 1


async def test_idle_note_without_a_lineage_is_held_until_a_run_starts(
        daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.player_note("lesson", "the lake is south")
    for _ in range(3):
        await daemon.step()
    assert fake_game.player_notes[0]["seen"] is False  # held: the mod keeps it
    assert not (dsettings.runs_dir / "lineages").exists()
    fake_game.press_take_over("chop a tree")
    await step_until(daemon, lambda: fake_game.player_notes[0]["seen"])
    run = Run.open(dsettings.runs_dir, "run-1")
    assert run.lineage_id == fake_game.lineage_id
    (e,) = lessons.entries(run.adjustments_path)
    assert e["text"] == "the lake is south" and e["kind"] == "lesson"


async def test_note_reaches_the_live_session_as_an_event(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop a tree")
    await step_until(daemon, lambda: fake_claude.launches() and daemon.active
                     and daemon.active.server is not None)
    fake_game.player_note("rule", "do not mine the north ore")
    game = daemon.active.server.game
    await step_until(daemon, lambda: game.pending_events)
    assert game.take_events() == {"events": [{
        "event": "player_note", "kind": "rule", "text": "do not mine the north ore",
        "tick": fake_game.tick}]}
    run = daemon.active.run
    assert [e["text"] for e in lessons.entries(run.adjustments_path)] == ["do not mine the north ore"]
    await step_until(daemon, lambda: fake_game.player_notes[0]["seen"])
    assert game.pending_events == []  # delivered once
