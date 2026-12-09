"""The companion's objective check (judge.py, daemon.py; green-science plan, Task 13) with a
scripted "Claude" (fake_claude.py) against FakeGame: a rate objective claimed complete is measured
from ap_finished over 10 game minutes of `wait` and, 20 game minutes later, over a second 10-minute
window; both passing ends the run claude_finished, a failure (either window) resumes Claude's
session with the measured rates and the machines held back, hand-crafted packs never count, Take
back during the check (a window or the gap) ends the run, a gap of 0 checks one window,
objectives without a rate are not checked."""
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
    assert judge.WINDOW_S == 600 and judge.TOLERANCE == 0.95 and judge.SUSTAIN_GAP_S == 1200


def test_failure_text_after_the_second_window_names_both_rates_and_the_shortage():
    w1 = {"n": 1, "status": "passed", "measured_per_s": 2.0}
    w2 = {"n": 2, "status": "failed", "measured_per_s": 1.33}
    text = judge.failure_text({
        "target": {"item": "logistic-science-pack", "recipe": "logistic-science-pack",
                   "per_s": 2.0}, "window_s": 600, "sustain_gap_s": 1200, "windows": [w1, w2],
        "window": 2, "products": 798, "measured_per_s": 1.33, "needed": 1140, "machines": 24,
        "statuses": {"working": 16, "item_ingredient_shortage": 8}})
    assert "NOT met" in text and "2.0 per second in the first window" in text
    assert "only 1.33 per second in the second" in text and "20 game minutes after" in text
    assert "8 machines item_ingredient_shortage" in text and "16 machines" not in text
    assert "supply" in text and "OBJECTIVE COMPLETE" in text


def test_failure_text_names_the_measured_rate():
    text = judge.failure_text({"target": {"item": PACK, "recipe": PACK, "per_s": 1.0},
                               "window_s": 600, "products": 240, "measured_per_s": 0.4,
                               "needed": 570, "machines": 8, "statuses": {"working": 8}})
    assert "NOT met" in text and "0.4 per second" in text and "hand-crafted" in text
    assert "OBJECTIVE COMPLETE" in text and "at its end" not in text  # every machine working
    assert launcher.resume_prompt("objective_check_failed", check={
        "target": {"item": PACK, "recipe": PACK, "per_s": 1.0}, "measured_per_s": 0.4}
    ).startswith("Your objective was checked")


# ------------------------------------------------------------------ the daemon

async def test_a_rate_held_in_both_windows_passes_and_ends_the_run(daemon, fake_game,
                                                                   fake_claude, dsettings):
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
    # two windows, the second 20 game minutes (two waits in the fake) after the first ends
    assert check["sustain_gap_s"] == 1200 and check["window"] == 2
    w1, w2 = check["windows"]
    assert (w1["n"], w1["status"], w2["n"], w2["status"]) == (1, "passed", 2, "passed")
    assert w1["crafts"] == w2["crafts"] == 720 and w2["statuses"] == {"working": 8}
    assert check["gap"]["start_tick"] == w1["end_tick"]
    assert w2["start_tick"] == w1["end_tick"] + 72000
    assert check["measured_per_s_by_window"] == [pytest.approx(1.2), pytest.approx(1.2)]
    entries = kinds(run, "objective_check")
    assert [e["stage"] for e in entries] == ["start", "window", "window", "end"]
    assert entries[0]["sustain_gap_s"] == 1200
    assert [(e["n"], e["status"]) for e in entries[1:3]] == [(1, "passed"), (2, "passed")]
    assert entries[-1]["status"] == "passed"
    assert [a for k, a in fake_game.acts if k == "wait"] == [{"ticks": 36000}] * 4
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


GREEN2 = "Place a second copy of your green science module and reach 2 per second."
GREEN = "logistic-science-pack"


async def test_a_rate_that_decays_fails_the_second_window_and_resumes_claude(
        daemon, fake_game, fake_claude, dsettings):
    """2.4 per second in the first window; then 8 of 24 machines run short of ingredients and the
    second window makes 1.6 per second: Claude is resumed with both rates and the shortage."""
    machines(fake_game, 24, 0.1, recipe=GREEN)
    fake_game.set_outcome("wait", "finished", None, 36000)

    def starve(n):
        if n == 2:  # during the gap (wait 1 was the first window): the buffers ran down
            for e in fake_game.entities[-8:]:
                e["crafts_per_s"], e["entity_status"] = 0, "item_ingredient_shortage"
    fake_game.on_wait = starve
    fake_claude.set(steps=[{"call": "observe_self"}], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(GREEN2)
    run_dir = dsettings.runs_dir

    def check_ends():
        runs = list(run_dir.glob("*-run-1"))
        return runs and [e for e in Run.open(run_dir, "run-1").timeline_entries()
                         if e["kind"] == "objective_check" and e.get("stage") == "end"]
    await step_until(daemon, check_ends)
    fake_game.on_wait = None  # Claude "fixes" the supply in the resumed session
    for e in fake_game.entities[-8:]:
        e["crafts_per_s"], e["entity_status"] = 0.1, "working"
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(run_dir, "run-1")
    entries = kinds(run, "objective_check")
    first = entries[:entries.index(next(e for e in entries if e["stage"] == "end")) + 1]
    assert [(e["stage"], e.get("n"), e.get("status")) for e in first] == [
        ("start", None, None), ("window", 1, "passed"), ("window", 2, "failed"),
        ("end", None, "failed")]
    failed = first[-1]
    assert failed["window"] == 2 and failed["measured_per_s_by_window"] == [2.4, 1.6]
    assert failed["statuses"] == {"working": 16, "item_ingredient_shortage": 8}
    assert first[1]["statuses"] == {"working": 24}
    launches = fake_claude.launches()
    assert len(launches) == 2
    argv = launches[1]["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-1"
    prompt = argv[argv.index("-p") + 1]
    assert "NOT met" in prompt and "2.4 per second in the first window" in prompt
    assert "1.6 per second in the second" in prompt
    assert "8 machines item_ingredient_shortage" in prompt
    end = kinds(run, "run_end")
    assert len(end) == 1 and end[0]["reason"] == "claude_finished"
    assert end[0]["objective_check"]["status"] == "passed"
    assert end[0]["objective_check"]["measured_per_s_by_window"] == [2.4, 2.4]


async def test_take_back_during_the_gap_ends_the_run(daemon, fake_game, fake_claude, dsettings):
    machines(fake_game, 8, 0.15)
    fake_game.set_outcome("wait", "finished", None, 36000)

    def hang(n):
        if n == 1:  # the first window ends; the gap's wait never does by itself
            fake_game.set_outcome("wait", "running", None, None)
    fake_game.on_wait = hang
    fake_claude.set(steps=[], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: sum(k == "wait" for k, _ in fake_game.acts) >= 2)
    fake_game.press_take_back()
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "take_back"
    assert end["objective_check"]["status"] == "incomplete"
    entries = kinds(run, "objective_check")
    assert [(e["stage"], e.get("n"), e.get("status")) for e in entries] == [
        ("start", None, None), ("window", 1, "passed"), ("end", None, "incomplete")]
    assert len(fake_claude.launches()) == 1


async def test_a_gap_of_zero_checks_one_window(daemon, fake_game, fake_claude, dsettings):
    dsettings.objective_sustain_gap_min = 0
    machines(fake_game, 8, 0.15)
    fake_game.set_outcome("wait", "finished", None, 36000)
    fake_claude.set(steps=[], result="OBJECTIVE COMPLETE")
    fake_game.press_take_over(RED)
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "claude_finished"
    check = end["objective_check"]
    assert check["status"] == "passed" and check["sustain_gap_s"] == 0
    assert len(check["windows"]) == 1 and "gap" not in check
    assert check["crafts"] == 720 and check["ticks"] == 36000
    assert [e["stage"] for e in kinds(run, "objective_check")] == ["start", "window", "end"]
    assert [a for k, a in fake_game.acts if k == "wait"] == [{"ticks": 36000}]
