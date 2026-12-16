"""The Gemini CLI player (geminiplayer.py): argv, settings, the event translation, and whole
sessions against a fake `gemini` binary (fake_gemini.py; no model is run)."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from autopilot import delegate, geminiplayer as gp, launcher, pricing
from autopilot.config import Settings, default_choices

FAKE = Path(__file__).with_name("fake_gemini.py")


def test_player_gemini_setting_command_and_model(monkeypatch):
    s = Settings.from_env({"AUTOPILOT_PLAYER": "gemini"})
    assert s.player == "gemini"
    assert launcher.claude_command(s) == [sys.executable, "-m", "autopilot.geminiplayer"]
    monkeypatch.delenv("AUTOPILOT_GEMINI_MODEL", raising=False)
    assert s.player_model() == ("gemini-3.8-flash", "gemini")
    s.player_model_id = "gemini-3.1-pro-preview"
    assert s.player_model() == ("gemini-3.1-pro-preview", "gemini")
    assert launcher.claude_env(s, base={})["AUTOPILOT_GEMINI_MODEL"] == "gemini-3.1-pro-preview"
    s2 = Settings.from_env({"AUTOPILOT_PLANNER": "claude:claude-sonnet-5-5",
                            "AUTOPILOT_EXECUTOR": "gemini:gemini-3.8-flash"})
    assert (s2.executor_player, s2.executor_model_id) == ("gemini", "gemini-3.8-flash")
    assert "gemini" in delegate.WARM_PLAYERS  # `gemini --resume <id>`


def test_argv_and_settings_have_only_the_factorio_server_and_no_builtin_tools(monkeypatch):
    monkeypatch.delenv("AUTOPILOT_GEMINI_MODEL", raising=False)
    cfg = gp.Config()
    argv = gp.gemini_argv(cfg, None)
    assert argv[0] == "gemini" and "--resume" not in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("-m") + 1] == "gemini-3.8-flash"
    assert argv[argv.index("--allowed-mcp-server-names") + 1] == "factorio"
    assert argv[argv.index("-e") + 1] == "none"
    assert "-p" not in argv and "--yolo" not in argv  # the prompt goes on stdin
    st = gp.settings(cfg, "http://127.0.0.1:1/mcp")
    assert st["mcpServers"] == {"factorio": {"httpUrl": "http://127.0.0.1:1/mcp", "trust": True,
                                             "timeout": 900000}}
    assert st["mcp"]["allowed"] == ["factorio"]
    assert st["tools"]["core"] == [] and st["tools"]["discoveryCommand"] == ""
    assert st["skills"]["enabled"] is False and st["hooksConfig"]["enabled"] is False
    assert st["experimental"]["enableAgents"] is False
    assert st["context"]["fileName"] == gp.NO_CONTEXT_FILE
    assert gp.gemini_argv(cfg, "s-1")[-2:] == ["--resume", "s-1"]
    env = gp.gemini_env(Path("/x/settings.json"), "p.md", base={"HOME": "/h"})
    assert env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"] == "/x/settings.json"
    assert env["GEMINI_CLI_TRUST_WORKSPACE"] == "true"
    assert Path(env["GEMINI_SYSTEM_MD"]).is_absolute() and env["HOME"] == "/h"
    assert gp.gemini_env(Path("/s"), None, base={})["GEMINI_SYSTEM_MD"] == "0"


def run_events(capsys, events, session=None):
    tr = gp.Translator(session, ["mcp__factorio__scan"], "gemini-3.8-flash")
    for e in events:
        tr.feed(e)
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return tr, out


def test_non_factorio_tools_are_reported_and_tool_errors_kept(capsys):
    tr, out = run_events(capsys, [
        {"type": "init", "session_id": "g-2", "model": "gemini-3.8-flash"},
        {"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "c",
         "parameters": {"command": "ls"}},
        {"type": "tool_result", "tool_id": "c", "status": "error",
         "error": {"type": "TOOL_NOT_REGISTERED", "message": "no such tool"}},
        {"type": "tool_use", "tool_name": "mcp_factorio_scan", "tool_id": "f", "parameters": {}},
        {"type": "tool_result", "tool_id": "f", "status": "error", "output": "boom",
         "error": {"type": "MCP_TOOL_ERROR", "message": "long"}},
        {"type": "error", "severity": "warning", "message": "Loop detected"}])
    names = [b["name"] for e in out if e["type"] == "assistant" for b in e["message"]["content"]]
    assert names == ["gemini:run_shell_command", "mcp__factorio__scan"]
    uses = [b for e in out if e["type"] == "assistant" for b in e["message"]["content"]]
    assert uses[0]["input"] == {}  # a foreign tool's arguments are not kept
    results = [b for e in out if e["type"] == "user" for b in e["message"]["content"]]
    assert all(r["is_error"] for r in results)
    assert [r["content"] for r in results] == ["no such tool", "boom"]
    assert tr.error is None and tr.session == "g-2"


@pytest.fixture
def fake_gemini(tmp_path, monkeypatch):
    """The fake binary on AUTOPILOT_GEMINI_BIN; the MCP server's tool list stubbed."""
    binp = tmp_path / "gemini"
    binp.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    binp.chmod(binp.stat().st_mode | stat.S_IEXEC)
    record = tmp_path / "record.json"
    monkeypatch.setenv("AUTOPILOT_GEMINI_BIN", str(binp))
    monkeypatch.setenv("AUTOPILOT_GEMINI_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv("FAKE_GEMINI_RECORD", str(record))
    monkeypatch.delenv("AUTOPILOT_GEMINI_MODEL", raising=False)

    async def tools(url):
        assert url == "http://127.0.0.1:9/mcp"
        return ["mcp__factorio__scan", "mcp__factorio__walk"]

    monkeypatch.setattr(gp, "list_tools", tools)
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"factorio": {"type": "http",
                                                           "url": "http://127.0.0.1:9/mcp"}}}))
    prompt = tmp_path / "system.md"
    prompt.write_text("You play Factorio.")

    def run(capsys, scenario="tool", resume=None):
        monkeypatch.setenv("FAKE_GEMINI_SCENARIO", scenario)
        argv = ["-p", "Chop a tree.", "--output-format", "stream-json", "--verbose",
                "--mcp-config", str(mcp), "--system-prompt-file", str(prompt),
                "--model", "ignored"] + (["--resume", resume] if resume else [])
        code = gp.main(argv)
        out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return code, out, json.loads(record.read_text())

    run.prompt, run.workdir = prompt, tmp_path / "work"
    return run


def test_a_tool_session_against_the_fake_binary(fake_gemini, capsys):
    code, out, rec = fake_gemini(capsys)
    assert code == 0
    assert [e["type"] for e in out] == ["system", "assistant", "assistant", "user", "assistant",
                                        "result"]
    init = out[0]
    assert init["subtype"] == "init" and init["session_id"] == "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"
    assert init["tools"] == ["mcp__factorio__scan", "mcp__factorio__walk"]
    assert launcher.isolation_problems(init) == []
    assert out[1]["message"]["content"] == [{"type": "text", "text": "Looking around."}]
    assert out[2]["message"]["content"] == [{"type": "tool_use", "id": "scan-1",
                                             "name": "mcp__factorio__scan",
                                             "input": {"radius": 10}}]
    assert out[3]["message"]["content"][0] == {"type": "tool_result", "tool_use_id": "scan-1",
                                               "content": '{"status": "ok"}', "is_error": False}
    assert all(e["message"]["usage"]["input_tokens"] == 0 for e in out if e["type"] == "assistant")
    res = out[-1]
    assert res["subtype"] == "success" and res["result"] == "OBJECTIVE COMPLETE"
    assert launcher.verdict(res["result"])["objective_complete"]
    assert res["usage"] == {"input_tokens": 400, "cache_read_input_tokens": 800,
                            "output_tokens": 100}  # total 1300 - prompt 1200: thinking counted
    # what the CLI was given
    assert rec["stdin"] == "Chop a tree." and "--resume" not in rec["argv"]
    assert Path(rec["cwd"]).resolve() == fake_gemini.workdir.resolve()
    assert list(fake_gemini.workdir.iterdir()) == []  # the working folder stays empty
    assert Path(rec["env"]["GEMINI_SYSTEM_MD"]) == fake_gemini.prompt.resolve()
    assert rec["env"]["GEMINI_CLI_TRUST_WORKSPACE"] == "true"
    assert rec["settings"]["mcpServers"]["factorio"]["httpUrl"] == "http://127.0.0.1:9/mcp"
    assert rec["settings"]["tools"]["core"] == []
    assert not os.path.exists(rec["env"]["GEMINI_CLI_SYSTEM_SETTINGS_PATH"])  # removed after


def test_an_exhausted_quota_is_an_error_result_so_the_run_is_suspended(fake_gemini, capsys):
    code, out, _ = fake_gemini(capsys, scenario="quota")
    assert code == 1
    res = out[-1]
    assert res["type"] == "result" and res["is_error"] and res["subtype"] == "error"
    assert res["result"].startswith("TerminalQuotaError: You have exhausted your daily quota")
    assert res["session_id"] == "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"


def test_resume_passes_the_session_and_keeps_its_id(fake_gemini, capsys):
    code, out, rec = fake_gemini(capsys, resume="5d0c-prev")
    assert code == 0
    assert rec["argv"][rec["argv"].index("--resume") + 1] == "5d0c-prev"
    assert {e["session_id"] for e in out} == {"5d0c-prev"}


def test_a_missing_binary_is_an_error_result(fake_gemini, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOPILOT_GEMINI_BIN", str(tmp_path / "no-such-gemini"))
    code = gp.main(["-p", "x", "--mcp-config", str(tmp_path / "mcp.json")])
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert code == 2 and out[-1]["type"] == "result" and out[-1]["is_error"]


def test_the_window_lists_gemini_models_only_when_the_binary_is_found(monkeypatch):
    monkeypatch.setattr("autopilot.config.shutil.which", lambda b: None)
    assert not any(c["player"] == "gemini" for c in default_choices({}))
    monkeypatch.setattr("autopilot.config.shutil.which",
                        lambda b: "/bin/gemini" if b == "gemini" else None)
    out = [c for c in default_choices({}) if c["player"] == "gemini"]
    assert out == [{"id": "gemini-3.1-pro-preview", "label": "Gemini 3.1 Pro", "player": "gemini"},
                   {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "player": "gemini"}]
    out = default_choices({"AUTOPILOT_GEMINI_MODELS": "gemini-x=Gemini X, gemini-y",
                           "AUTOPILOT_GEMINI_MODEL": "gemini-z"})
    assert [(c["id"], c["label"]) for c in out if c["player"] == "gemini"] == [
        ("gemini-x", "Gemini X"), ("gemini-y", "gemini-y"), ("gemini-z", "Gemini (gemini-z)")]
    monkeypatch.setattr("autopilot.config.shutil.which",
                        lambda b: "/opt/g" if b == "/opt/g" else None)
    assert any(c["player"] == "gemini" for c in default_choices({"AUTOPILOT_GEMINI_BIN": "/opt/g"}))
    s = Settings.from_env({"AUTOPILOT_MODEL_CHOICES": "gemini:gemini-3.8-flash=Gemini 3.8 Flash",
                           "FACTORIO_RCON_PASSWORD": "p"})
    assert ("gemini", "gemini-3.8-flash") in [(c["player"], c["id"]) for c in s.choices()]


def test_gemini_prices():
    r = pricing.rates_for("gemini-3.8-flash", env={})
    assert (r.input, r.output, r.cache_read) == (0.75, 3.75, 0.075)
    assert pricing.request_cost(pricing.rates_for("gemini-3.1-pro-preview", env={}),
                                input_tokens=1_000_000, output_tokens=1_000_000) == pytest.approx(14.0)
    assert pricing.rates_for("gemini-2.5-pro", env={}) is None
