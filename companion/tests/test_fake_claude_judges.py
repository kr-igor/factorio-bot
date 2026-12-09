"""The companion's objective check (judge.py, daemon.py; green-science plan, Task 13) with a
scripted "Claude" (fake_claude.py) against FakeGame: a rate objective claimed complete is measured
from ap_finished over 10 game minutes of `wait`; a pass ends the run claude_finished, a failure
resumes Claude's session with the measured rate, hand-crafted packs never count, Take back during
the check ends the run, objectives without a rate are not checked."""
import asyncio
import time

import pytest

from autopilot import daemon as daemon_mod
from autopilot import judge, launcher
from autopilot.runs import Run

RED = "Automate red science (automation science packs) at 1 per second, built as a module."
PACK = "automation-science-pack"


async def step_until(daemon, cond, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await daemon.step()
        await asyncio.sleep(0.02)


def kinds(run, kind):
    return [e for e in run.timeline_entries() if e["kind"] == kind]


def machines(fake_game, n, crafts_per_s, recipe=PACK):
    for i in range(n):
        fake_game.entities.append({"unit_number": 500 + i, "name": "assembling-machine-2",
                                   "type": "assembling-machine", "recipe": recipe,
                                   "position": {"x": 3 * i, "y": 20},
                                   "products_finished": 0, "crafts_per_s": crafts_per_s})


def set_rate(fake_game, crafts_per_s):
    for e in fake_game.entities:
        if "crafts_per_s" in e:
            e["crafts_per_s"] = crafts_per_s


# ------------------------------------------------------------------ objectives

@pytest.mark.parametrize("objective, item, per_s", [
    (RED, PACK, 1.0),
    ("Automate green science (logistic science packs) at 1 per second as one copyable module, "
     "with the research it needs.", "logistic-science-pack", 1.0),
    ("Place a second copy of your green science module and reach 2 per second.",
     "logistic-science-pack", 2.0),
    ("Automate green science at 10 per second, from copies of your modules.",
     "logistic-science-pack", 10.0),
    ("make iron-gear-wheels at 30/min", "iron-gear-wheel", 0.5),
    ("Automate iron plate smelting at 2 per second", "iron-plate", 2.0),
])
def test_rate_objectives_are_parsed(objective, item, per_s):
    t = judge.parse_objective(objective)
    assert t is not None and (t.item, t.recipe, t.per_s) == (item, item, per_s)


@pytest.mark.parametrize("objective", [
    "Walk to the nearest tree and chop it down",
    "Automate iron plate smelting with burner drills: at least 2 burner drills on iron ore "
    "feeding stone furnaces, all fuelled, producing iron plates.",
    "", None, "make things at 0 per second"])
def test_objectives_without_a_rate_are_not_checked(objective):
    assert judge.parse_objective(objective) is None


def test_needed_is_rate_times_ten_minutes_times_tolerance():
    t = judge.parse_objective(RED)
    assert judge.needed(t) == pytest.approx(570.0)
    assert judge.WINDOW_S == 600 and judge.TOLERANCE == 0.95


def test_failure_text_names_the_measured_rate():
    text = judge.failure_text({"target": {"item": PACK, "recipe": PACK, "per_s": 1.0},
                               "window_s": 600, "products": 240, "measured_per_s": 0.4,
                               "needed": 570, "machines": 8, "statuses": {"working": 8}})
    assert "NOT met" in text and "0.4 per second" in text and "hand-crafted" in text
    assert "OBJECTIVE COMPLETE" in text
    assert launcher.resume_prompt("objective_check_failed", check={
        "target": {"item": PACK, "recipe": PACK, "per_s": 1.0}, "measured_per_s": 0.4}
    ).startswith("Your objective was checked")


# ------------------------------------------------------------------ the daemon

async def test_a_met_rate_passes_and_ends_the_run(daemon, fake_game, fake_claude, dsettings):
    machines(fake_game, 8, 0.15)  # 1.2 per second
    fake_game.set_outcome("wait", "finished", None, 36000)
    fake_claude.set(steps=[{"call": "finished", "args": {"recipe": PACK}}],
                    result="The module makes 1.2 per second. OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "claude_finished" and end["objective_complete"] is True
    check = end["objective_check"]
    assert check["status"] == "passed" and check["crafts"] == 720 and check["ticks"] == 36000
    assert check["measured_per_s"] == pytest.approx(1.2) and check["needed"] == 570
    assert check["machines"] == 8 and check["statuses"] == {"working": 8}
    stages = [e["stage"] for e in kinds(run, "objective_check")]
    assert stages == ["start", "end"]
    assert ("wait", {"ticks": 36000}) in fake_game.acts
    # the companion's wait is not one of Claude's tool calls
    assert [e["tool"] for e in kinds(run, "tool_call")] == ["finished"]
    assert len(fake_claude.launches()) == 1


async def test_a_failed_check_resumes_claude_with_the_measured_rate(daemon, fake_game,
                                                                   fake_claude, dsettings):
    machines(fake_game, 8, 0.05)  # 0.4 per second
    fake_game.set_outcome("wait", "finished", None, 36000)
    fake_claude.set(steps=[{"call": "observe_self"}], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    run_dir = dsettings.runs_dir

    def check_ends():
        runs = list(run_dir.glob("*-run-1"))
        return runs and [e for e in Run.open(run_dir, "run-1").timeline_entries()
                         if e["kind"] == "objective_check" and e.get("stage") == "end"]
    await step_until(daemon, check_ends)
    set_rate(fake_game, 0.15)  # Claude "fixes" its factory in the resumed session
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(run_dir, "run-1")
    checks = [e for e in kinds(run, "objective_check") if e["stage"] == "end"]
    assert [c["status"] for c in checks] == ["failed", "passed"]
    assert checks[0]["measured_per_s"] == pytest.approx(0.4)
    launches = fake_claude.launches()
    assert len(launches) == 2
    argv = launches[1]["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-1"
    prompt = argv[argv.index("-p") + 1]
    assert "NOT met" in prompt and "0.4 per second" in prompt
    resumes = kinds(run, "run_resume")
    assert len(resumes) == 1 and resumes[0]["after"] == "objective_check_failed"
    end = kinds(run, "run_end")
    assert len(end) == 1 and end[0]["reason"] == "claude_finished"
    assert end[0]["objective_check"]["status"] == "passed"


async def test_hand_crafted_packs_do_not_count(daemon, fake_game, fake_claude, dsettings,
                                               monkeypatch):
    monkeypatch.setattr(daemon_mod, "MAX_FAILED_CHECKS", 1)
    fake_game.production[PACK] = (5000, 0)  # production statistics count hand crafting
    fake_game.set_outcome("wait", "finished", None, 36000)
    fake_claude.set(steps=[{"call": "craft", "args": {"recipe": PACK, "count": 50,
                                                       "why": "hand craft packs"}}],
                    result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "objective_not_met"
    assert end["objective_check"]["status"] == "failed"
    assert end["objective_check"]["products"] == 0 and end["objective_check"]["machines"] == 0
    assert end["checkpoint"]  # saved before ap_end, as a finished run is
    assert len(fake_claude.launches()) == 1


async def test_take_back_during_the_check_ends_the_run(daemon, fake_game, fake_claude,
                                                       dsettings):
    machines(fake_game, 8, 0.15)
    fake_game.set_outcome("wait", "running", None, None)  # the window never ends by itself
    fake_claude.set(steps=[], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: any(
        k == "wait" for k, _ in fake_game.acts))
    fake_game.press_take_back()
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "take_back"
    assert end["objective_check"]["status"] == "incomplete"
    assert kinds(run, "objective_check")[-1]["status"] == "incomplete"


async def test_no_rate_no_check(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"call": "observe_self"}], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over("Walk to the nearest tree and chop it down")
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    assert kinds(run, "objective_check") == []
    assert kinds(run, "run_end")[-1]["reason"] == "claude_finished"
    assert not any(k == "wait" for k, _ in fake_game.acts)


async def test_giving_up_is_not_checked(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[], result="GIVING UP: no copper in reach")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    assert kinds(run, "objective_check") == []
    assert kinds(run, "run_end")[-1]["gave_up"] is True
