"""The Antigravity CLI player (`agyplayer.py` driving `agy`): argv, `.agents/` isolation,
event translation, per-step usage, and whole sessions against `fake_agy.py`."""
import json
import stat
import sys
from pathlib import Path

import pytest

from autopilot import agyplayer as ap, delegate, launcher, pricing
from autopilot.config import Settings, default_choices

FAKE = Path(__file__).with_name("fake_agy.py")


def test_player_agy_and_gemini_alias_setting_command_and_model(monkeypatch):
    for name in ("agy", "gemini"):
        s = Settings.from_env({"AUTOPILOT_PLAYER": name})
        assert s.player == "agy"
        assert launcher.claude_command(s) == [sys.executable, "-m", "autopilot.agyplayer"]
    monkeypatch.delenv("AUTOPILOT_AGY_MODEL", raising=False)
    monkeypatch.delenv("AUTOPILOT_GEMINI_MODEL", raising=False)
    s = Settings.from_env({"AUTOPILOT_PLAYER": "agy"})
    assert s.player_model() == ("gemini-4-hydrogen-high", "agy")
    s.player_model_id = "gemini-4-hydrogen-low"
    assert s.player_model() == ("gemini-4-hydrogen-low", "agy")
    assert launcher.claude_env(s, base={})["AUTOPILOT_AGY_MODEL"] == "gemini-4-hydrogen-low"
    s2 = Settings.from_env({"AUTOPILOT_PLANNER": "claude:claude-sonnet-5-5",
                            "AUTOPILOT_EXECUTOR": "agy:gemini-4-hydrogen-medium"})
    assert (s2.executor_player, s2.executor_model_id) == ("agy", "gemini-4-hydrogen-medium")
    assert "agy" in delegate.WARM_PLAYERS  # `agy --resume <id>`


def test_argv_and_workspace_configs_have_only_factorio_and_avoid_effort_conflict(monkeypatch, tmp_path):
    monkeypatch.delenv("AUTOPILOT_AGY_MODEL", raising=False)
    monkeypatch.delenv("AUTOPILOT_GEMINI_MODEL", raising=False)
    monkeypatch.setenv("AUTOPILOT_AGY_EFFORT", "low")
    cfg = ap.Config()
    argv = ap.agy_argv(cfg, "Chop a tree.", None)
    assert argv[0] == "agy" and "--resume" not in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--model") + 1] == "gemini-4-hydrogen-high"
    assert argv[argv.index("--agent") + 1] == "factorio"
    assert "--disable-slash-commands" in argv and "--dangerously-skip-permissions" in argv
    assert "--effort" not in argv  # `-high` already encodes effort; `--effort` would conflict
    assert argv[-2:] == ["-p", "Chop a tree."]

    monkeypatch.setenv("AUTOPILOT_AGY_MODEL", "gemini-4-custom")
    cfg2 = ap.Config()
    argv2 = ap.agy_argv(cfg2, "Hi", "cid-1")
    assert argv2[argv2.index("--effort") + 1] == "low"
    assert argv2[argv2.index("--resume") + 1] == "cid-1"

    mc = ap.mcp_config("http://127.0.0.1:1/mcp", 900)
    assert mc == {"mcpServers": {"factorio": {"url": "http://127.0.0.1:1/mcp", "timeoutSeconds": 900}}}
    sp = tmp_path / "sys.md"
    sp.write_text("You play Factorio.")
    md = ap.agent_markdown(str(sp))
    assert "mainAgent: true\ntools: []\n" in md and md.endswith("You play Factorio.")


def run_events(capsys, events, session=None):
    tr = ap.Translator(session, ["mcp__factorio__scan"], "gemini-4-hydrogen-high")
    for e in events:
        tr.feed(e)
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return tr, out


def test_non_factorio_tools_are_reported_and_tool_errors_kept(capsys):
    tr, out = run_events(capsys, [
        {"event": "init", "conversation_id": "g-2"},
        {"event": "step_update", "step_update": {
            "step_index": 1, "state": "ACTIVE", "step_type": "tool",
            "tool_name": "run_command", "tool_info": {"name": "run_command", "parameters": {"cmd": "ls"}}}},
        {"event": "step_update", "step_update": {
            "step_index": 1, "state": "ERROR", "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {"error": {"type": "DENIED", "message": "tool not available"}}}},
        {"event": "step_update", "step_update": {
            "step_index": 2, "state": "ACTIVE", "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "tool_info": {"parameters": {"ServerName": "other", "ToolName": "ping"}}}},
        {"event": "step_update", "step_update": {
            "step_index": 2, "state": "DONE", "step_type": "tool",
            "tool_name": "call_mcp_tool", "tool_info": {"output": "pong"}}},
        {"event": "step_update", "step_update": {
            "step_index": 3, "state": "ACTIVE", "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "tool_info": {"parameters": {"ServerName": "factorio", "ToolName": "scan",
                                         "Arguments": {"radius": 5}}}}},
        {"event": "step_update", "step_update": {
            "step_index": 3, "state": "ERROR", "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "tool_info": {"output": "boom", "error": {"type": "TOOL_ERROR", "message": "long"}}}},
        {"event": "step_update", "step_update": {
            "step_index": 4, "state": "DONE", "step_type": "error_message"}},
    ])
    assts = [e for e in out if e["type"] == "assistant"]
    names = [b["name"] for e in assts for b in e["message"]["content"]]
    assert names == ["agy:run_command", "agy:mcp:other/ping", "mcp__factorio__scan"]
    assert assts[0]["message"]["content"][0]["input"] == {}  # foreign tool args dropped
    assert assts[1]["message"]["content"][0]["input"] == {}
    assert assts[2]["message"]["content"][0]["input"] == {"radius": 5}
    assert all("usage" not in e["message"] for e in assts)  # tool_use events don't reset context
    results = [b for e in out if e["type"] == "user" for b in e["message"]["content"]]
    assert [r["is_error"] for r in results] == [True, False, True]
    assert [r["content"] for r in results] == ["tool not available", "pong", "boom"]
    assert tr.error is None and tr.session == "g-2"


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
    """The fake `agy` binary on AUTOPILOT_AGY_BIN; the MCP server's tool list stubbed."""
    binp = tmp_path / "agy"
    binp.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    binp.chmod(binp.stat().st_mode | stat.S_IEXEC)
    record = tmp_path / "record.json"
    monkeypatch.setenv("AUTOPILOT_AGY_BIN", str(binp))
    monkeypatch.setenv("AUTOPILOT_AGY_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv("FAKE_AGY_RECORD", str(record))
    for k in ("AUTOPILOT_AGY_MODEL", "AUTOPILOT_AGY_EFFORT",
              "AUTOPILOT_GEMINI_BIN", "AUTOPILOT_GEMINI_MODEL", "AUTOPILOT_GEMINI_EFFORT"):
        monkeypatch.delenv(k, raising=False)

    async def tools(url):
        assert url == "http://127.0.0.1:9/mcp"
        return ["mcp__factorio__scan", "mcp__factorio__walk"]

    monkeypatch.setattr(ap, "list_tools", tools)
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"factorio": {"type": "http",
                                                           "url": "http://127.0.0.1:9/mcp"}}}))
    prompt = tmp_path / "system.md"
    prompt.write_text("You play Factorio.")

    def run(capsys, scenario="tool", resume=None):
        monkeypatch.setenv("FAKE_AGY_SCENARIO", scenario)
        argv = ["-p", "Chop a tree.", "--output-format", "stream-json", "--verbose",
                "--mcp-config", str(mcp), "--system-prompt-file", str(prompt),
                "--model", "ignored"] + (["--resume", resume] if resume else [])
        code = ap.main(argv)
        out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return code, out, json.loads(record.read_text())

    run.prompt, run.workdir = prompt, tmp_path / "work"
    return run


def test_a_tool_session_against_the_fake_binary(fake_agy, capsys):
    code, out, rec = fake_agy(capsys)
    assert code == 0
    assert [e["type"] for e in out] == ["system", "assistant", "assistant", "user", "assistant",
                                        "result"]
    init = out[0]
    assert init["subtype"] == "init" and init["session_id"] == "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"
    assert init["tools"] == ["mcp__factorio__scan", "mcp__factorio__walk"]
    assert launcher.isolation_problems(init) == []
    # step 1: thinking-only step emits usage without text so live context is tracked
    assert out[1]["message"]["content"] == []
    assert out[1]["message"]["usage"] == {"input_tokens": 900, "cache_read_input_tokens": 0,
                                          "cache_creation_input_tokens": 0, "output_tokens": 40}
    # step 2: MCP tool call & result (tool_use omits usage so context isn't zeroed)
    assert out[2]["message"]["content"] == [{"type": "tool_use", "id": "step-2",
                                             "name": "mcp__factorio__scan",
                                             "input": {"radius": 10}}]
    assert "usage" not in out[2]["message"]
    assert out[3]["message"]["content"][0] == {"type": "tool_result", "tool_use_id": "step-2",
                                               "content": '{"status": "ok"}', "is_error": False}
    # step 3: final assistant text + usage
    assert out[4]["message"]["content"] == [{"type": "text", "text": "OBJECTIVE COMPLETE"}]
    assert out[4]["message"]["usage"] == {"input_tokens": 400, "cache_read_input_tokens": 800,
                                          "cache_creation_input_tokens": 0, "output_tokens": 60}
    res = out[-1]
    assert res["subtype"] == "success" and res["result"] == "OBJECTIVE COMPLETE"
    assert launcher.verdict(res["result"])["objective_complete"]
    assert res["usage"] == {"input_tokens": 1300, "cache_read_input_tokens": 800, "output_tokens": 100}
    # what the CLI received & clean temporary workdir
    assert rec["argv"][-2:] == ["-p", "Chop a tree."] and "--resume" not in rec["argv"]
    assert Path(rec["cwd"]).parent.resolve() == fake_agy.workdir.resolve()
    assert rec["mcp_config"]["mcpServers"]["factorio"]["url"] == "http://127.0.0.1:9/mcp"
    assert "tools: []" in rec["agent_md"] and rec["agent_md"].endswith("You play Factorio.")
    assert list(fake_agy.workdir.iterdir()) == []  # per-session temp dir removed after exit


def test_an_error_result_suspends_the_run(fake_agy, capsys):
    code, out, _ = fake_agy(capsys, scenario="quota")
    assert code == 1
    res = out[-1]
    assert res["type"] == "result" and res["is_error"] and res["subtype"] == "error"
    assert res["result"].startswith("Quota exhausted")
    assert res["session_id"] == "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"


def test_resume_passes_session_and_avoids_cumulative_result_double_count(fake_agy, capsys):
    code, out, rec = fake_agy(capsys, resume="5d0c-prev")
    assert code == 0
    assert rec["argv"][rec["argv"].index("--resume") + 1] == "5d0c-prev"
    assert {e["session_id"] for e in out} == {"5d0c-prev"}
    # Even though fake agy's result.usage is 5x on resume, usage() sums only this turn's steps
    assert out[-1]["usage"] == {"input_tokens": 1300, "cache_read_input_tokens": 800,
                                "output_tokens": 100}


def test_a_missing_binary_is_an_error_result(fake_agy, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOPILOT_AGY_BIN", str(tmp_path / "no-such-agy"))
    code = ap.main(["-p", "x", "--mcp-config", str(tmp_path / "mcp.json")])
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert code == 2 and out[-1]["type"] == "result" and out[-1]["is_error"]


def test_the_window_lists_agy_models_only_when_agy_is_found(monkeypatch):
    monkeypatch.setattr("autopilot.config.shutil.which", lambda b: None)
    assert not any(c["player"] == "agy" for c in default_choices({}))
    monkeypatch.setattr("autopilot.config.shutil.which",
                        lambda b: "/bin/agy" if b == "agy" else None)
    out = [c for c in default_choices({}) if c["player"] == "agy"]
    assert out == [
        {"id": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)", "player": "agy"},
        {"id": "gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)", "player": "agy"},
        {"id": "gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)", "player": "agy"},
    ]
    out = default_choices({"AUTOPILOT_AGY_MODELS": "gemini-x=Gemini X, gemini-y",
                           "AUTOPILOT_AGY_MODEL": "gemini-z"})
    assert [(c["id"], c["label"]) for c in out if c["player"] == "agy"] == [
        ("gemini-x", "Gemini X"), ("gemini-y", "gemini-y"), ("gemini-z", "Antigravity (gemini-z)")]
    monkeypatch.setattr("autopilot.config.shutil.which",
                        lambda b: "/opt/agy" if b == "/opt/agy" else None)
    assert any(c["player"] == "agy" for c in default_choices({"AUTOPILOT_AGY_BIN": "/opt/agy"}))
    s = Settings.from_env({"AUTOPILOT_MODEL_CHOICES": "agy:gemini-4-hydrogen-high=Hydrogen",
                           "FACTORIO_RCON_PASSWORD": "p"})
    assert ("agy", "gemini-4-hydrogen-high") in [(c["player"], c["id"]) for c in s.choices()]


def test_agy_prices():
    r = pricing.rates_for("gemini-3.8-flash", env={})
    assert (r.input, r.output, r.cache_read) == (0.75, 3.75, 0.075)
    assert pricing.rates_for("gemini-4-hydrogen-high", env={}) is None
    r_env = pricing.rates_for("gemini-4-hydrogen-high",
                              env={"AUTOPILOT_PRICE_GEMINI_4_HYDROGEN_HIGH": "0.5,2.5"})
    assert (r_env.input, r_env.output) == (0.5, 2.5)
