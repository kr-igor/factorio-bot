"""The give-up review (daemon.py, launcher.py): a "GIVING UP" reply is sent back to Claude's
session with the player's review message, up to settings.give_up_reviews times per run; an honest
blocker is accepted at once. Also the `decide` tool and the notes_write shrink rule."""
import json

import pytest

from autopilot import launcher
from autopilot.runs import Run
from test_fake_claude_judges import kinds, step_until

OBJ = "Walk to the nearest tree and chop it down"
LAZY = "GIVING UP: the far iron patch needs a very long belt"


async def finish(daemon, fake_game):
    await step_until(daemon, lambda: fake_game.state == "idle")


async def test_a_give_up_is_reviewed_and_claude_goes_on(daemon, fake_game, fake_claude,
                                                        dsettings):
    fake_claude.set(steps=[], results_seq=[LAZY, "OBJECTIVE COMPLETE"])
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    launches = fake_claude.launches()
    assert len(launches) == 2
    argv = launches[1]["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-1"
    prompt = argv[argv.index("-p") + 1]
    assert OBJ in prompt and "far iron patch" in prompt
    assert "is work, not a reason to stop" in prompt and "the measurement" in prompt
    review = kinds(run, "give_up_review")
    assert len(review) == 1 and review[0]["n"] == 1 and review[0]["session_id"] == "sess-1"
    assert "very long belt" in review[0]["reason"]
    assert [r["after"] for r in kinds(run, "run_resume")] == ["give_up_review"]
    end = kinds(run, "run_end")
    assert len(end) == 1 and end[0]["gave_up"] is False


async def test_reviews_run_out_and_the_give_up_is_accepted(daemon, fake_game, fake_claude,
                                                           dsettings):
    dsettings.give_up_reviews = 2
    fake_claude.set(steps=[], result="GIVING UP: " + "x" * 700)
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    assert len(fake_claude.launches()) == 3
    review = kinds(run, "give_up_review")
    assert [r["n"] for r in review] == [1, 2] and all(len(r["reason"]) <= 500 for r in review)
    end = kinds(run, "run_end")
    assert len(end) == 1 and end[0]["gave_up"] is True and end[0]["reason"] == "claude_finished"


async def test_zero_reviews_accepts_at_once(daemon, fake_game, fake_claude, dsettings):
    dsettings.give_up_reviews = 0
    fake_claude.set(steps=[], result=LAZY)
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    assert len(fake_claude.launches()) == 1
    assert kinds(Run.open(dsettings.runs_dir, "run-1"), "give_up_review") == []


@pytest.mark.parametrize("reason", ["no character: the player is dead and cannot respawn",
                                    "every tool call fails with game_unreachable",
                                    "the max_tool_calls cap reached"])
async def test_an_honest_blocker_is_accepted_at_once(daemon, fake_game, fake_claude, dsettings,
                                                     reason):
    fake_claude.set(steps=[], result="GIVING UP: " + reason)
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    assert len(fake_claude.launches()) == 1
    assert kinds(run, "give_up_review") == []
    assert kinds(run, "run_end")[-1]["gave_up"] is True


def test_honest_blockers_err_towards_reviewing():
    assert launcher.is_honest_blocker("No character to act with")
    assert not launcher.is_honest_blocker("the far patch is unreachable by belt")
    assert not launcher.is_honest_blocker("iron ore is exhausted")
    assert launcher.give_up_reason("noise GIVING UP: iron is out\n") == "iron is out"


def test_review_quotes_the_last_decision():
    d = {"options": [{"name": "outpost", "numbers": {"belt": 800}, "why": "far"},
                     {"name": "stop", "why": "no ore"}], "chosen": "stop", "why": "too far"}
    text = launcher.give_up_review_text(OBJ, "no ore", d)
    assert "outpost ({\"belt\": 800}): far" in text and "stop: no ore" in text
    assert "You chose stop: too far" in text
    assert "decide" not in launcher.give_up_review_text(OBJ, "no ore", None)


def test_resume_and_first_prompts_call_the_notes_a_record():
    for text in (launcher.first_prompt(OBJ), launcher.RESUME_PROMPT,
                 launcher.resume_prompt("capped", cap={"cap": "max_tool_calls"})):
        assert "not a verdict" in text


async def test_decide_records_and_is_bounded(tools, run):
    opts = [{"name": "outpost", "numbers": {"belt_tiles": 800}, "why": "far but real"},
            {"name": "stop", "why": "gives up"}]
    r = await tools.call("decide", {"options": opts, "chosen": "outpost", "why": "work"})
    assert r["status"] == "ok"
    d = kinds(run, "decision")
    assert len(d) == 1 and d[0]["chosen"] == "outpost" and d[0]["options"][0]["numbers"]
    assert run.last_decision()["why"] == "work"
    bad = await tools.call("decide", {"options": opts, "chosen": "nothing", "why": "x"})
    assert bad["status"] == "error"
    for i in range(400):
        await tools.call("decide", {"options": [{"name": "a", "why": "w" * 400}], "chosen": "a",
                                    "why": str(i)})
    assert run.decisions_path.stat().st_size <= 70000
    assert run.last_decision()["why"] == "399"
    json.loads(run.decisions_path.read_text().splitlines()[0])


async def test_notes_write_refuses_to_shrink_without_replace(tools, run):
    big = "state " * 100
    assert (await tools.call("notes_write", {"text": big}))["status"] == "ok"
    r = await tools.call("notes_write", {"text": "FINAL STATUS: not reached"})
    assert r["reason"] == "notes_shrink" and "from 600 to 25 bytes" in r["detail"]
    assert run.notes_read() == big
    assert (await tools.call("notes_write", {"text": big[:400]}))["status"] == "ok"  # 67%: fine
    ok = await tools.call("notes_write", {"text": "small", "replace": True})
    assert ok["status"] == "ok" and run.notes_read() == "small"


async def test_an_exit_without_a_verdict_is_sent_back_to_work(daemon, fake_game, fake_claude,
                                                              dsettings):
    dsettings.continues = 2
    fake_claude.set(steps=[], results_seq=["Boiler 2 works; still far from the target.",
                                           "Built more. OBJECTIVE COMPLETE"])
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    launches = fake_claude.launches()
    assert len(launches) == 2
    argv = launches[1]["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-1"
    prompt = argv[argv.index("-p") + 1]
    assert OBJ in prompt and "without OBJECTIVE COMPLETE or GIVING UP" in prompt
    c = kinds(run, "continue")
    assert [e["n"] for e in c] == [1] and "Boiler 2" in c[0]["last_result"]
    assert [r["after"] for r in kinds(run, "run_resume")] == ["continue"]


async def test_continues_run_out_and_the_run_ends(daemon, fake_game, fake_claude, dsettings):
    dsettings.continues = 2
    fake_claude.set(steps=[], result="Status: building.")
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    assert len(fake_claude.launches()) == 3
    assert [e["n"] for e in kinds(run, "continue")] == [1, 2]
    assert kinds(run, "run_end")[0]["reason"] == "claude_finished"


def test_the_daemon_environment_continues_by_default():
    from autopilot.config import Settings
    assert Settings.from_env({}).continues == 20


FLAGGED = "API Error: Sonnet 5.5's safeguards flagged this message (https://www.anthropic.com/legal/aup)."


async def test_a_flagged_session_is_replaced_by_a_new_one(daemon, fake_game, fake_claude,
                                                          dsettings):
    fake_claude.set(steps=[], results_seq=[FLAGGED, "Done. OBJECTIVE COMPLETE"],
                    exit_codes_seq=[1, 0])
    fake_game.press_take_over(OBJ)
    await finish(daemon, fake_game)
    run = Run.open(dsettings.runs_dir, "run-1")
    launches = fake_claude.launches()
    assert len(launches) == 2 and "--resume" not in launches[1]["argv"]  # a new session
    fresh = kinds(run, "fresh_session")
    assert [e["n"] for e in fresh] == [1] and fresh[0]["exit_code"] == 1
    assert kinds(run, "run_end")[0]["reason"] == "claude_finished"


async def test_flagged_sessions_run_out_and_the_run_is_suspended(daemon, fake_game, fake_claude,
                                                                 dsettings):
    dsettings.fresh_sessions = 1
    fake_claude.set(steps=[], result=FLAGGED, exit_code=1)
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: len(fake_claude.launches()) == 2
                     and kinds(Run.open(dsettings.runs_dir, "run-1"), "run_end"))
    run = Run.open(dsettings.runs_dir, "run-1")
    assert [e["n"] for e in kinds(run, "fresh_session")] == [1]
    assert kinds(run, "run_end")[0]["reason"] == "suspended"
