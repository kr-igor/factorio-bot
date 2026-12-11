"""The Codex CLI player (codexplayer.py): argv, settings and the event translation."""
import json
import sys

import pytest

from autopilot import codexplayer as cp, launcher
from autopilot.config import Settings


def test_player_codex_setting_and_command(tmp_path):
    s = Settings.from_env({"AUTOPILOT_PLAYER": "codex"})
    assert s.player == "codex"
    assert launcher.claude_command(s) == [sys.executable, "-m", "autopilot.codexplayer"]
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_PLAYER": "gpt"})


def test_codex_argv_has_only_the_factorio_server_and_no_shell(monkeypatch):
    monkeypatch.setenv("AUTOPILOT_CODEX_MODEL", "gpt-6.2-sol")
    cfg = cp.Config()
    argv = cp.codex_argv(cfg, "http://127.0.0.1:1/mcp", "/tmp/p.md", None)
    assert argv[:2] == ["codex", "exec"] and argv[-1] == "-"
    joined = " ".join(argv)
    for f in ("shell_tool", "unified_exec", "multi_agent", "apps", "plugins", "computer_use"):
        assert f"--disable {f}" in joined
    assert "code_mode_host" not in joined  # MCP calls go through it in Codex 0.177
    assert '--ignore-user-config' in argv and "--ignore-rules" in argv
    assert 'mcp_servers.factorio.url="http://127.0.0.1:1/mcp"' in argv
    assert 'mcp_servers.factorio.default_tools_approval_mode="approve"' in argv
    assert "model_auto_compact_token_limit=60000" in argv
    assert 'sandbox_mode="read-only"' in argv and 'web_search="disabled"' in argv
    assert any(a.startswith("model_instructions_file=") for a in argv)
    resumed = cp.codex_argv(cfg, "http://x", None, "thread-1")
    assert resumed[:4] == ["codex", "exec", "resume", "thread-1"]


def run_events(capsys, events, session=None):
    tr = cp.Translator(session, ["mcp__factorio__scan"], "gpt-6.2-sol")
    for e in events:
        tr.feed(e)
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return tr, out


def test_translation_of_a_turn(capsys):
    call = {"id": "item_1", "type": "mcp_tool_call", "server": "factorio", "tool": "scan",
            "arguments": {"radius": 10}, "status": "in_progress"}
    done = dict(call, status="completed",
                result={"content": [{"type": "text", "text": '{"status": "ok"}'}]})
    tr, out = run_events(capsys, [
        {"type": "thread.started", "thread_id": "t-1"}, {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "r", "type": "reasoning", "text": "x"}},
        {"type": "item.started", "item": call}, {"type": "item.completed", "item": done},
        {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 900, "output_tokens": 50}}])
    assert [e["type"] for e in out] == ["system", "assistant", "user", "assistant"]
    assert out[0]["session_id"] == "t-1" and out[0]["tools"] == ["mcp__factorio__scan"]
    use = out[1]["message"]["content"][0]
    assert use == {"type": "tool_use", "id": "item_1", "name": "mcp__factorio__scan",
                   "input": {"radius": 10}}
    res = out[2]["message"]["content"][0]
    assert res["tool_use_id"] == "item_1" and res["content"] == '{"status": "ok"}'
    assert not res["is_error"]
    assert out[1]["message"]["usage"]["input_tokens"] == 0  # no daemon handoff for Codex
    assert tr.final == "done" and tr.usage["input_tokens"] == 900 and tr.error is None


def test_non_factorio_items_are_reported_and_errors_kept(capsys):
    tr, out = run_events(capsys, [
        {"type": "thread.started", "thread_id": "t-2"},
        {"type": "item.completed", "item": {"id": "c", "type": "command_execution",
                                            "status": "failed", "exit_code": 1}},
        {"type": "item.completed", "item": {"id": "f", "type": "mcp_tool_call",
                                            "server": "factorio", "tool": "scan",
                                            "status": "failed", "error": {"message": "boom"}}},
        {"type": "turn.failed", "error": {"message": "quota"}}], session="t-2")
    names = [b["name"] for e in out if e["type"] == "assistant" for b in e["message"]["content"]]
    assert names == ["codex:command_execution", "mcp__factorio__scan"]
    results = [b for e in out if e["type"] == "user" for b in e["message"]["content"]]
    assert all(r["is_error"] for r in results) and results[1]["content"] == "boom"
    assert tr.error == "quota"
