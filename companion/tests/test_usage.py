"""Token accounting (usage.py), the price table (pricing.py), the window's ap_usage cadence and the
`usage` report: only numbers are read, each message id once, totals persist in usage.json."""
import json

import pytest

from autopilot import __main__ as cli
from autopilot import pricing, usage
from autopilot.runs import Run
from test_fake_claude_judges import kinds, step_until

DONE = "OBJECTIVE COMPLETE"
OBJ = "Walk to the nearest tree and chop it down"


def init(sid="s1", model="claude-sonnet-5-5"):
    return {"type": "system", "subtype": "init", "session_id": sid, "model": model}


def asst(mid, u, sid="s1", blocks=None, model=None):
    msg = {"id": mid, "usage": u, "content": blocks or [{"type": "text", "text": "SECRET"}]}
    if model:
        msg["model"] = model
    return {"type": "assistant", "session_id": sid, "message": msg}


def tracker(tmp_path, **kw):
    return usage.UsageTracker(tmp_path / "usage.json", **kw)


# ------------------------------------------------------------------ pricing

def test_sonnet_price_with_cache_split():
    r = pricing.rates_for("claude-sonnet-5-5")
    # 1M in * 2 + 1M out * 10 + 1M 5m * 2.5 + 1M 1h * 4 + 1M read * 0.1
    assert pricing.request_cost(r, 10**6, 10**6, 10**6, 10**6, 10**6) == pytest.approx(18.6)
    assert (r.cache_write_5m, r.cache_write_1h) == (2.5, 4.0)


def test_every_builtin_cache_price_is_1_25_and_2_times_input():
    for m, r in pricing.BUILTIN.items():
        assert r.cache_write_5m == pytest.approx(r.input * 1.25), m
        assert r.cache_write_1h == pytest.approx(r.input * 2), m


def test_haiku_tier_applies_per_request_above_100k():
    r = pricing.rates_for("claude-haiku-5-5")
    small = pricing.request_cost(r, 1000, 1000, 0, 0, 99_000)  # exactly 100K prompt
    assert small == pytest.approx((1000 * 0.10 + 1000 * 0.50 + 99_000 * 0.01) / 1e6)
    big = pricing.request_cost(r, 1000, 1000, 100_000, 0, 1)  # 101,001 prompt tokens
    # 0.50 input, 2.50 output, cache write 5m 1.25x input, read 0.1x
    assert big == pytest.approx((1000 * 0.5 + 1000 * 2.5 + 100_000 * 0.625 + 1 * 0.05) / 1e6)
    assert pricing.rates_for("claude-haiku-5-5").long.cache_write_1h == pytest.approx(1.0)


def test_unknown_model_has_no_price_unless_the_env_gives_rates():
    assert pricing.rates_for("gpt-6.2-sol", {}) is None
    assert pricing.rates_for(None, {}) is None
    r = pricing.rates_for("gpt-6.2-sol", {"AUTOPILOT_PRICE_GPT_6_2_SOL": "2, 10"})
    assert (r.input, r.output, r.cache_write_5m, r.cache_write_1h, r.cache_read) == (2, 10, 2.5, 4, 0.2)
    j = json.dumps({"qwen": {"input": 1, "output": 3, "cache_read": 0.5}})
    r = pricing.rates_for("qwen", {"AUTOPILOT_PRICES": j})
    assert (r.input, r.output, r.cache_read) == (1, 3, 0.5)
    assert pricing.rates_for("qwen", {"AUTOPILOT_PRICES": "not json"}) is None
    assert pricing.rates_for("claude-opus-5-5[1m]", {}).input == 4.0  # a variant: longest prefix


# ------------------------------------------------------------------ the tracker

def test_each_message_id_counts_once(tmp_path):
    t = tracker(tmp_path)
    u = {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000,
         "output_tokens": 5}
    tool = [{"type": "tool_use", "name": "x"}]
    for e in (init(), asst("m1", u), asst("m1", u, blocks=tool), asst("m1", u, blocks=tool),
              asst("m2", u)):
        t.on_event(e)
    assert t.run_totals()["in"] == 20 and t.run_totals()["cache_read"] == 2000
    assert t.run_totals()["cache_write"] == 200 and t.run_totals()["out"] == 10
    assert t.sessions["s1"]["tool_calls"] == 2  # tool_use blocks, whatever their repeats of usage
    assert t.sessions["s1"]["messages"] == 2


def test_cache_write_split_and_default_to_5m(tmp_path):
    t = tracker(tmp_path)
    t.on_event(init())
    t.on_event(asst("a", {"cache_creation_input_tokens": 300,
                          "cache_creation": {"ephemeral_5m_input_tokens": 100,
                                             "ephemeral_1h_input_tokens": 200}}))
    t.on_event(asst("b", {"cache_creation_input_tokens": 1000}))
    s = t.sessions["s1"]
    assert (s["cache_write_5m"], s["cache_write_1h"]) == (1100, 200)
    # 1100 * 2.5 + 200 * 4 per million
    assert s["usd"] == pytest.approx((1100 * 2.5 + 200 * 4) / 1e6)
    assert t.run_totals()["usd"] == pytest.approx(s["usd"], abs=1e-4)


def test_codex_usage_comes_from_the_result_event(tmp_path):
    t = tracker(tmp_path, default_model="gpt-6.2-sol", env={})
    t.on_event(init("c1", "gpt-6.2-sol"))
    zero = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    t.on_event(asst("c-1", zero, "c1"))
    t.on_event({"type": "result", "session_id": "c1",
                "usage": {"input_tokens": 900, "cache_read_input_tokens": 400,
                          "output_tokens": 50}})
    tot = t.run_totals()
    assert (tot["in"], tot["cache_read"], tot["out"]) == (900, 400, 50)
    assert "usd" not in tot  # no known rates: tokens, no price


def test_result_is_kept_for_comparison_but_not_added_when_assistants_counted(tmp_path):
    t = tracker(tmp_path)
    t.on_event(init())
    t.on_event(asst("m1", {"input_tokens": 10, "output_tokens": 5}))
    t.on_event({"type": "result", "session_id": "s1", "total_cost_usd": 1.5,
                "usage": {"input_tokens": 10, "output_tokens": 5}})
    assert t.run_totals()["in"] == 10 and t.sessions["s1"]["result"]["cost_usd"] == 1.5


def test_message_model_prices_that_message(tmp_path):
    t = tracker(tmp_path)
    t.on_event(init(model="claude-sonnet-5-5"))
    t.on_event(asst("m1", {"input_tokens": 1_000_000}, model="claude-opus-5-5"))
    assert t.run_totals()["usd"] == pytest.approx(4.0)


def test_totals_persist_and_sessions_add_up(tmp_path):
    t = tracker(tmp_path)
    t.on_event(init("s1"))
    t.on_event(asst("m1", {"input_tokens": 100, "output_tokens": 10}, "s1"))
    t.save()
    t2 = tracker(tmp_path)  # a restarted companion, a resumed run
    t2.begin_process()
    t2.on_event(init("s2"))
    t2.on_event(asst("m1", {"input_tokens": 50, "output_tokens": 5}, "s2"))
    assert t2.run_totals()["in"] == 150 and len(t2.sessions) == 2
    assert t2.window_payload()["session"]["in"] == 50
    assert t2.window_payload()["sessions"] == 2
    t2.save()
    assert json.loads((tmp_path / "usage.json").read_text())["sessions"]["s1"]["input"] == 100


def test_nothing_but_numbers_is_stored(tmp_path):
    t = tracker(tmp_path)
    t.on_event(init())
    t.on_event(asst("m1", {"input_tokens": 1}))
    t.save()
    assert "SECRET" not in (tmp_path / "usage.json").read_text()


# ------------------------------------------------------------------ the report and CLI

def test_report_and_cli(tmp_path, capsys):
    t = tracker(tmp_path)
    for sid, n in (("sess-aaaa", 1), ("sess-bbbb", 2)):
        t.on_event(init(sid))
        t.on_event(asst("m-" + sid, {"input_tokens": 1000 * n, "cache_read_input_tokens": 10**6,
                                     "output_tokens": 500},
                        sid, blocks=[{"type": "tool_use"}]))
    t.save()
    (tmp_path / "timeline.jsonl").write_text(
        '{"ts":"2026-01-01T00:00:00+00:00","kind":"run_start"}\n'
        '{"ts":"2026-01-01T00:00:10+00:00","kind":"tool_call"}\n'
        '{"ts":"2026-01-01T01:00:00+00:00","kind":"run_end"}\n')
    assert cli.main(["usage", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "sess-aaaa" in out and "sess-bbbb" in out and "TOTAL" in out
    assert "1:00:00" in out and "$" in out and "approximate" in out
    assert cli.main(["usage", str(tmp_path / "nope")]) == 1


# ------------------------------------------------------------------ the daemon

async def play(daemon, fake_game, dsettings):
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: fake_game.state == "idle")
    return Run.open(dsettings.runs_dir, "run-1")


def call(context):
    return {"call": "observe_self", "args": {}, "context": context}


async def test_totals_persist_across_a_handoff_and_reach_the_window(daemon, fake_game,
                                                                    fake_claude, dsettings):
    fake_claude.set(steps_seq=[[call(135_000)], [call(1000)]], results_seq=["Notes saved. HANDOFF", DONE],
                    session_ids_seq=["sess-1", "sess-2"], init={"model": "claude-sonnet-5-5"})
    run = await play(daemon, fake_game, dsettings)
    assert len(fake_claude.launches()) == 2
    data = json.loads((run.dir / "usage.json").read_text())
    assert len(data["sessions"]) == 2
    end = kinds(run, "run_end")[-1]
    tot = end["usage_totals"]
    assert tot["sessions"] == 2 and tot["run"]["in"] == 20 and tot["run"]["out"] == 40
    assert tot["run"]["cache_read"] == 136_000 and tot["run"]["usd"] > 0
    last = fake_game.usage_calls[-1]  # sent once more at the run's end
    assert last["run"] == tot["run"] and last["sessions"] == 2
    assert "SECRET" not in (run.dir / "usage.json").read_text()


async def test_ap_usage_cadence_and_timeline_entries(daemon, fake_game, fake_claude, dsettings,
                                                     monkeypatch):
    from autopilot import daemon as dmod
    monkeypatch.setattr(dmod, "USAGE_SEND_S", 0.2)
    monkeypatch.setattr(dmod, "USAGE_RECORD_S", 0.3)
    fake_claude.set(steps=[call(1000), {"sleep": 1.5}, call(1000)], result=DONE)
    run = await play(daemon, fake_game, dsettings)
    sent = fake_game.usage_calls
    assert 3 <= len(sent) <= 20, len(sent)  # throttled (~every 0.2 s across startup + 1.5 s sleep + end)
    assert sent[-1]["run"]["in"] == 20
    assert len(kinds(run, "usage")) >= 2
    assert kinds(run, "usage")[-1]["run"]["in"] >= 10


async def test_ap_usage_is_not_sent_faster_than_every_30_s(daemon, fake_game, fake_claude,
                                                           dsettings):
    fake_claude.set(steps=[call(1000), {"sleep": 0.6}, call(1000)], result=DONE)
    await play(daemon, fake_game, dsettings)
    assert len(fake_game.usage_calls) == 2  # the first poll of the session, and the end
