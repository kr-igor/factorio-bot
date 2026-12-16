"""Warm sub-sessions (delegate.py): a slot's next session resumes its last one when that ended
normally, recently, small and with the same model, player and prompt; otherwise it starts fresh.
Fake starter and fake claude; no real player runs."""
import asyncio
from types import SimpleNamespace

import pytest

from autopilot import areas
from autopilot.config import Settings
from autopilot.delegate import Delegation, ExecutorSession
from autopilot.runs import Run
from autopilot import usage as usage_mod
from test_fake_claude_judges import kinds, step_until


class _Proc:
    def __init__(self, report="DONE", code=0, hang=False):
        self.info = SimpleNamespace(last_result=report, code=code)
        self.hang = hang
        self.killed = asyncio.Event()

    async def wait(self):
        if self.hang:
            await self.killed.wait()
        return self.info

    async def kill(self):
        self.killed.set()
        return self.info


async def _noop():
    return None


class Harness:
    """A Delegation with a fake starter: each start's brief and resumed session are kept; the
    session it returns has the id, context, report and exit code set here."""

    def __init__(self, run, game, **kw):
        self.now = 1000.0
        self.player = ("claude-haiku-5-5", "claude", "fp-1")
        self.context = 12_000
        self.report, self.code, self.hang = "DONE ok", 0, False
        self.calls: list[tuple] = []  # after_call per start: (name, result)
        self.starts: list[dict] = []
        self.n = 0
        self.d = Delegation(timeline=run.timeline, game=game, starter=self.starter,
                            plays=lambda d: self.player, clock=lambda: self.now,
                            grace_s=0.05, **{"warm_s": 270.0, **kw})
        self.run = run

    async def starter(self, d, brief):
        self.n += 1
        resume = d.resume
        self.starts.append({"brief": brief, "resume": resume})
        s = ExecutorSession(process=_Proc(self.report, self.code, self.hang), stop=_noop,
                            model=self.player[0], player=self.player[1])
        s.session_id = resume.session_id if resume is not None else f"sess-{self.n}"
        s.context = self.context
        for name, result in self.calls:
            d.after_call(name, result)
        return s

    async def go(self, **kw):
        kw.setdefault("wait_s", 5)
        return await self.d.start("fetch plates", "plates in the chest", 30, None, **kw)

    def start_entries(self):
        return [e for e in self.run.timeline.entries()
                if e["kind"] == "delegation" and e["stage"] == "start"]


@pytest.fixture
def h(run, game):
    return Harness(run, game)


async def test_a_slot_resumes_its_last_session_within_the_window(h):
    await h.go()
    h.now += 200
    r = await h.go()
    assert r["status"] == "done"
    assert h.starts[0]["resume"] is None
    w = h.starts[1]["resume"]
    assert w is not None and w.session_id == "sess-1" and w.reuses == 0
    assert h.starts[1]["brief"].startswith("New task") and "Task: fetch plates" in h.starts[1]["brief"]
    first, second = h.start_entries()
    assert "warm" not in first and "warm_skip" not in first
    assert second["warm"] is True and second["reused_session"] == "sess-1" and second["reuse"] == 1
    h.now += 100
    await h.go()
    assert h.start_entries()[2]["reuse"] == 2 and h.starts[2]["resume"].session_id == "sess-1"
    end = [e for e in h.run.timeline.entries() if e["kind"] == "delegation"
           and e["stage"] == "end"][-1]
    assert end["session_id"] == "sess-1" and end["context"] == 12_000


async def test_fresh_after_the_window(h):
    await h.go()
    h.now += 270
    await h.go()
    assert h.starts[1]["resume"] is None and not h.starts[1]["brief"].startswith("New task")
    assert h.start_entries()[1]["warm_skip"] == "expired"


async def test_fresh_past_the_context_cap(h):
    h.context = 40_000
    await h.go()
    h.context = 5_000
    await h.go()
    assert h.starts[1]["resume"] is None and h.start_entries()[1]["warm_skip"] == "context"
    await h.go()  # the fresh one was small: the next resumes it
    assert h.starts[2]["resume"].session_id == "sess-2"


async def test_fresh_with_an_unknown_context(h):
    h.context = 0  # Codex reports no per-turn usage
    await h.go()
    await h.go()
    assert h.starts[1]["resume"] is None
    assert h.start_entries()[1]["warm_skip"] == "context_unknown"


async def test_fresh_after_the_max_reuses(run, game):
    h = Harness(run, game, warm_max_reuses=2)
    for _ in range(4):
        await h.go()
    assert [s["resume"] is not None for s in h.starts] == [False, True, True, False]
    assert h.start_entries()[3]["warm_skip"] == "reuses"
    assert h.starts[3]["resume"] is None


@pytest.mark.parametrize("how", ["exit_code", "died", "killed", "cancelled"])
async def test_a_session_that_did_not_end_normally_is_not_kept(h, how):
    if how == "exit_code":
        h.code = 1
    elif how == "died":
        h.calls = [("walk_to", {"status": "error", "reason": "died"})]
    elif how == "killed":  # past its budget, no reply within the grace
        h.hang = True
        h.calls = [("observe_self", {"status": "ok"})]
    if how == "killed":
        r = await h.d.start("fetch", "done", 1, None, wait_s=5)
        assert r["status"] == "budget"
    elif how == "cancelled":
        h.hang = True
        await h.go(wait_s=0)
        await h.d.abort("cancelled")
    else:
        await h.go()
    assert h.d.warm == {}
    h.code, h.calls, h.hang = 0, [], False
    await h.go()
    assert h.starts[1]["resume"] is None
    e = h.start_entries()[1]
    assert "warm" not in e and "warm_skip" not in e


async def test_a_budget_reply_within_the_grace_is_kept(h):
    h.report = "BUDGET most of it"
    h.calls = [("observe_self", {"status": "ok"})]
    r = await h.d.start("fetch", "done", 1, None, wait_s=5)
    assert r["status"] == "budget"
    h.calls = []
    await h.go()
    assert h.starts[1]["resume"] is not None


async def test_fresh_for_another_model_or_prompt(h):
    await h.go()
    h.player = ("claude-sonnet-5-5", "claude", "fp-1")
    await h.go()
    assert h.starts[1]["resume"] is None and h.start_entries()[1]["warm_skip"] == "model"
    h.player = ("claude-sonnet-5-5", "claude", "fp-2")  # the system prompt changed
    await h.go()
    assert h.starts[2]["resume"] is None and h.start_entries()[2]["warm_skip"] == "prompt"


async def test_local_players_always_start_fresh(h):
    h.player = ("qwen-30b", "local", "fp-1")
    await h.go()
    assert h.d.warm == {}
    await h.go()
    assert h.starts[1]["resume"] is None
    h.player = ("claude-haiku-5-5", "claude", "fp-1")
    await h.go()
    h.player = ("qwen-30b", "local", "fp-1")
    await h.go()
    assert h.starts[3]["resume"] is None and h.start_entries()[3]["warm_skip"] == "player"


async def test_off_with_warm_s_zero(run, game):
    h = Harness(run, game, warm_s=0)
    await h.go()
    await h.go()
    assert h.starts[1]["resume"] is None


async def test_slots_are_kept_apart(h):
    await h.go()  # executor
    await h.go(look=True)
    assert h.starts[1]["resume"] is None  # a look does not resume the executor's session
    await h.go(area="power", brief="Area: power")
    assert h.starts[2]["resume"] is None
    await h.go()
    await h.go(look=True)
    await h.go(area="power", brief="Area: power")
    assert [s["resume"].session_id for s in h.starts[3:]] == ["sess-1", "sess-2", "sess-3"]
    assert set(h.d.warm) == {"executor", "look", "power"}


async def test_a_resumed_specialist_gets_the_current_notes(h):
    brief = areas.brief_text("power", "add a boiler", "two boilers run", 30, "old notes")
    await h.go(area="power", brief=brief)
    brief = areas.brief_text("power", "add a steam engine", "engines run", 30,
                             "two boilers at (10, 4) now")
    await h.go(area="power", brief=brief)
    b = h.starts[1]["brief"]
    assert h.starts[1]["resume"] is not None
    assert b.startswith("New task") and "the current ones" in b.splitlines()[0]
    assert "two boilers at (10, 4) now" in b and "old notes" not in b
    assert "Task: add a steam engine" in b


def test_warm_settings_from_env():
    s = Settings.from_env({})
    assert (s.warm_s, s.warm_max_context, s.warm_max_reuses) == (270.0, 40_000, 8)
    s = Settings.from_env({"AUTOPILOT_WARM_S": "0", "AUTOPILOT_WARM_MAX_CONTEXT": "30000",
                           "AUTOPILOT_WARM_MAX_REUSES": "3"})
    assert (s.warm_s, s.warm_max_context, s.warm_max_reuses) == (0.0, 30_000, 3)


# ------------------------------------------------------------------ with the daemon

OBJ = "Walk to the nearest tree and chop it down"
DELEGATE = {"call": "delegate", "args": {"task": "walk to the tree", "done_when": "you stand there",
                                         "max_calls": 10}}


@pytest.fixture
def split(dsettings):
    dsettings.executor_model_id = "claude-haiku-5-5"
    dsettings.executor_player = "claude"
    dsettings.delegate_grace_s = 1.0
    return dsettings


async def test_the_second_delegation_resumes_the_executor(daemon, fake_game, fake_claude, split):
    fake_claude.set(steps=[DELEGATE, DELEGATE], result="OBJECTIVE COMPLETE")
    fake_claude.set_executor(steps=[{"call": "observe_self"}], result="DONE")
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(split.runs_dir, "run-1")
    first, second = (x["argv"] for x in fake_claude.launches("executor"))
    arg = lambda a, flag: a[a.index(flag) + 1] if flag in a else None  # noqa: E731
    assert arg(first, "--resume") is None and arg(second, "--resume") == "exec-1"
    assert arg(second, "-p").startswith("New task") and "Task: walk to the tree" in arg(second, "-p")
    assert len(arg(second, "-p")) <= len(arg(first, "-p")) + 200  # the rules are not sent again
    assert arg(second, "--mcp-config") and arg(second, "--system-prompt-file")
    tool_lists = [r["tools"] for r in fake_claude.records() if "tools" in r and r["agent"]]
    assert len(tool_lists) == 2 and tool_lists[0] == tool_lists[1]  # its role's tools again
    starts = [e for e in kinds(run, "delegation") if e["stage"] == "start"]
    assert "warm" not in starts[0]
    assert starts[1]["warm"] is True and starts[1]["reused_session"] == "exec-1"
    ends = [e for e in kinds(run, "delegation") if e["stage"] == "end"]
    assert [e["status"] for e in ends] == ["done", "done"]
    tr = usage_mod.UsageTracker(run.dir / "usage.json")
    ex = [r for r in tr.sessions.values() if r.get("agent") == "executor"]
    assert len(ex) == 1 and ex[0]["messages"] >= 2  # both turns in the resumed session's record
    assert "1 started fresh, 1 warm (resumed)" in usage_mod.report(run.dir)

