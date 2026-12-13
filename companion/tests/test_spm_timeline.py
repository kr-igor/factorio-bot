"""SPM: the spm tool, the daemon's timeline cadence, the milestone report."""
import json

from autopilot import spm as spm_mod
from autopilot.__main__ import main

from test_daemon import step_until

REPLY = {"full_set": 9, "limited_by": "logistic-science-pack", "research": "logistics",
         "window_s": 60, "labs": {"count": 2, "working": 1, "missing_packs": 1},
         "packs": {"automation-science-pack": {"made_per_min": 30, "consumed_per_min": 24},
                   "logistic-science-pack": {"made_per_min": 12, "consumed_per_min": 9}}}


async def test_spm_tool(tools, fake_game, run):
    fake_game.spm_reply = REPLY
    r = await tools.call("spm", {})
    assert r["status"] == "ok" and r["full_set"] == 9 and r["limited_by"] == "logistic-science-pack"
    r = await tools.call("spm", {"seconds": 120})
    assert r["status"] == "ok" and any('"seconds":120' in line for line in fake_game.received)
    r = await tools.call("spm", {"seconds": 5})
    assert r["status"] == "error" and r["reason"] == "bad_args"


def test_spm_is_core_and_for_the_executor():
    from autopilot import delegate, tiers
    assert "spm" in tiers.CORE_TOOLS and "spm" in delegate.EXECUTOR_TOOLS


async def test_timeline_records_spm_on_its_cadence(daemon, fake_game, fake_claude, dsettings,
                                                   monkeypatch):
    fake_game.spm_reply = REPLY
    fake_claude.set(steps=[{"sleep": 30}])
    monkeypatch.setattr(spm_mod, "SPM_RECORD_S", 0.3)
    fake_game.press_take_over("make science")
    await step_until(daemon, lambda: fake_claude.launches())
    from autopilot.runs import Run
    run = Run.open(dsettings.runs_dir, "run-1")

    def entries():
        return [e for e in run.timeline_entries() if e["kind"] == "spm"]

    assert entries() == []  # the first one comes a full period after the run starts
    await step_until(daemon, lambda: len(entries()) >= 2)
    e = entries()[0]
    assert e["full_set"] == 9 and e["limited_by"] == "logistic-science-pack"
    assert e["packs"] == {"automation-science-pack": 24, "logistic-science-pack": 9}


def test_milestones_and_report(tmp_path, capsys):
    rows = [{"kind": "run_start", "setup": {"tick": 1000}}]
    for i, fs in enumerate([0, 12, 70, 310]):
        rows.append({"kind": "spm", "full_set": fs, "limited_by": "automation-science-pack",
                     "packs": {"automation-science-pack": fs}, "game_tick": 1000 + 36000 * (i + 1)})
    (tmp_path / "timeline.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    m = spm_mod.milestones([r for r in rows if r["kind"] == "spm"])
    assert m[60]["game_tick"] == 1000 + 36000 * 3 and m[300]["full_set"] == 310 and m[600] is None
    assert main(["spm", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "60 SPM: first seen at 30 game min" in out
    assert "300 SPM: first seen at 40 game min" in out
    assert "600 SPM: not reached" in out
