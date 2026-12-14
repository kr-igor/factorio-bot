import asyncio
import json
import os
import sys
import time
from pathlib import Path

from autopilot import launcher
from autopilot.config import Settings
from autopilot.launcher import ClaudeProcess, claude_argv, claude_env

FAKE_CLAUDE = Path(__file__).parent / "fake_claude.py"


def make_settings(tmp_path, **kw):
    return Settings(runs_dir=tmp_path / "runs", claude_config_dir=tmp_path / "claude-config",
                    lessons_file=tmp_path / "L.md", **kw)


def test_argv_has_every_isolation_flag(tmp_path):
    s = make_settings(tmp_path)
    argv = claude_argv(s, tmp_path / "mcp.json", tmp_path / "sys.md", "chop", None)
    assert argv[0] == "claude" and argv[1] == "-p" and "chop" in argv[2]
    for flag in ["--strict-mcp-config", "--disable-slash-commands", "--verbose"]:
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1] == "mcp__factorio__*"
    assert argv[argv.index("--disallowedTools") + 1] == "Agent,Task,Skill"
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert json.loads(argv[argv.index("--settings") + 1]) == {"autoMemoryEnabled": False}
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--mcp-config") + 1] == str(tmp_path / "mcp.json")
    assert argv[argv.index("--system-prompt-file") + 1] == str(tmp_path / "sys.md")
    assert "--bare" not in argv and "--resume" not in argv
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"  # the default model


def test_argv_with_tool_search_allows_only_the_loader(tmp_path):
    s = make_settings(tmp_path)
    argv = claude_argv(s, tmp_path / "mcp.json", tmp_path / "sys.md", "chop", None,
                       tool_search=True)
    assert argv[argv.index("--tools") + 1] == "ToolSearch"
    assert argv[argv.index("--allowedTools") + 1] == "mcp__factorio__*,ToolSearch"
    assert launcher.isolation_problems({"tools": ["ToolSearch", "mcp__factorio__scan"],
                                        "mcp_servers": [{"name": "factorio"}]}) == []
    assert launcher.isolation_problems({"tools": ["Bash", "mcp__factorio__scan"],
                                        "mcp_servers": [{"name": "factorio"}]})


def test_argv_model_and_resume(tmp_path):
    s = make_settings(tmp_path, claude_model="claude-sonnet-5")
    argv = claude_argv(s, tmp_path / "m.json", tmp_path / "s.md", "chop", "sess-9")
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5"
    assert argv[argv.index("--resume") + 1] == "sess-9"
    assert argv[2] == launcher.RESUME_PROMPT


def test_argv_with_list_claude_bin(tmp_path):
    s = make_settings(tmp_path, claude_bin=[sys.executable, str(FAKE_CLAUDE)])
    argv = claude_argv(s, tmp_path / "m.json", tmp_path / "s.md", "chop", None)
    assert argv[:3] == [sys.executable, str(FAKE_CLAUDE), "-p"]


def test_env_isolates_config_dir(tmp_path):
    s = make_settings(tmp_path)
    env = claude_env(s, {"PATH": "/bin", "ANTHROPIC_API_KEY": "sk-x", "HOME": "/h",
                         "ANTHROPIC_AUTH_TOKEN": "t", "CLAUDECODE": "1",
                         "CLAUDE_CODE_SESSION_ID": "parent", "CLAUDE_CONFIG_DIR": "/elsewhere",
                         "MCP_TOOL_TIMEOUT": "5"})
    assert env == {"PATH": "/bin", "HOME": "/h", "CLAUDE_CONFIG_DIR": str(s.claude_config_dir),
                   "MCP_TOOL_TIMEOUT": "600000", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                   "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
                   "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"}


def test_system_prompt_is_package_data_with_objective():
    text = launcher.render_system_prompt("chop {a} tree")
    assert "chop {a} tree" in text and "{objective}" not in text
    from autopilot import tools as tools_mod  # the basics moved to `data` facts: read on demand
    text += "\n".join(tools_mod.facts_topics().values())
    for must in ("OBJECTIVE COMPLETE", "GIVING UP", "yielded", "take_back", "notes_write",
                 "walk_to", "observe_self", "continue_command", "place", "pickup",
                 "cannot_place", "out_of_reach", "no_item", "inventory_full", "insert", "take",
                 "not_accepted", "short_reason", "configure", "recipe_unavailable",
                 "set_research", "prerequisites_missing", "game_events", "trigger", "why",
                 "wait", "production", "build_plan", "place_line", "underground", "2.7",
                 "notes_read", "data", "drop_offset", "pickup_offset", "entity_status",
                 # the mid game (Task 12)
                 "area_status", "power", "pollution", "finished", "mine_area", "pickup_many",
                 "calc_rates", "calc_research", "where", "plan_transform", "plan_tile",
                 "plan_footprint", "plan_check", "plan_rates", "route", "plan_save",
                 "plan_bill", "plan_list", "plan_show", "plan_delete", "plan_name", "tiled", "power_low", "uncharted", "no_path",
                 "space_travel", "cap_reached", "checkpoint", "picks up from", "the way items travel",
                 "electric-mining-drill", "steam-power", "electronics",
                 "automation-science-pack", "scalable", "Pipes go underground",
                 # the map and death (Checkpoint D)
                 "map", "died", "respawn", "character-corpse"):
        assert must in text


def test_prompt_tools_sha_changes_with_prompt_and_tools():
    tools = [{"name": "a", "description": "d", "input_schema": {}}]
    base = launcher.prompt_tools_sha256("p", tools)
    assert base == launcher.prompt_tools_sha256("p", list(tools))
    assert base != launcher.prompt_tools_sha256("q", tools)
    assert base != launcher.prompt_tools_sha256("p", [{**tools[0], "description": "e"}])


def test_verdict():
    assert launcher.verdict("Done. OBJECTIVE COMPLETE") == {"objective_complete": True,
                                                             "gave_up": False}
    assert launcher.verdict("GIVING UP: no trees")["gave_up"]
    assert launcher.verdict(None) == {"objective_complete": False, "gave_up": False}
    neither = {"objective_complete": False, "gave_up": False}
    assert launcher.verdict("I'm pausing until the tools come back. This is not an "
                            "`OBJECTIVE COMPLETE` or a `GIVING UP`.") == neither
    assert launcher.verdict("No OBJECTIVE COMPLETE yet; I won't say GIVING UP either.") == neither
    assert launcher.verdict("Not done yesterday. **OBJECTIVE COMPLETE**: 5/s each.")[
        "objective_complete"]


async def test_claude_version_from_fake(tmp_path):
    s = make_settings(tmp_path, claude_bin=[sys.executable, str(FAKE_CLAUDE)])
    assert await launcher.claude_version(s) == "9.9.9"
    s.claude_bin = str(tmp_path / "no-such-claude")
    assert await launcher.claude_version(s) is None


def _scenario(tmp_path, monkeypatch, **scenario):
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps({"connect": False, **scenario}))
    monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", str(path))


async def test_process_copies_transcript_and_reads_session(tmp_path, monkeypatch):
    _scenario(tmp_path, monkeypatch, session_id="sess-1", result="all done OBJECTIVE COMPLETE")
    events = []
    p = await ClaudeProcess.start([sys.executable, str(FAKE_CLAUDE), "-p", "x"], dict(os.environ),
                                  tmp_path, tmp_path / "transcript.jsonl",
                                  on_event=events.append)
    info = await p.wait()
    assert info.code == 0 and info.session_id == "sess-1"
    assert info.last_result == "all done OBJECTIVE COMPLETE"
    lines = (tmp_path / "transcript.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["subtype"] == "init" and len(lines) == len(events) == 3
    assert (tmp_path / "transcript.jsonl").stat().st_mode & 0o777 == 0o600


async def test_kill_terminates_then_kills(tmp_path, monkeypatch):
    _scenario(tmp_path, monkeypatch, steps=[{"sleep": 60}], ignore_sigterm=True)
    p = await ClaudeProcess.start([sys.executable, str(FAKE_CLAUDE), "-p", "x"], dict(os.environ),
                                  tmp_path, tmp_path / "t.jsonl")
    for _ in range(200):  # until the fake is up (init printed) and ignoring SIGTERM
        if p.session_id:
            break
        await asyncio.sleep(0.02)
    t0 = time.monotonic()
    info = await p.kill(grace_s=0.3)
    assert info.killed and info.code != 0 and not p.running
    assert time.monotonic() - t0 < 3


def test_autocompact_window_is_passed(tmp_path):
    argv = claude_argv(make_settings(tmp_path), tmp_path / "m.json", tmp_path / "s.md", "x", None)
    assert argv[argv.index("--autocompact") + 1] == "180000"
    argv = claude_argv(make_settings(tmp_path, autocompact_tokens=0), tmp_path / "m.json",
                       tmp_path / "s.md", "x", None)
    assert "--autocompact" not in argv


def test_effort_is_passed_when_set(tmp_path):
    import pytest as _pytest
    from autopilot.config import Settings
    assert Settings.from_env({}).effort is None
    s = Settings.from_env({"AUTOPILOT_EFFORT": "medium"})
    assert s.effort == "medium"
    argv = launcher.claude_argv(s, tmp_path / "mcp.json", tmp_path / "p.md", "obj", None, None)
    assert argv[argv.index("--effort") + 1] == "medium"
    with _pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_EFFORT": "huge"})


def test_a_model_base_url_points_claude_code_at_a_local_endpoint(tmp_path):
    from autopilot.config import Settings
    from autopilot.launcher import claude_env
    s = Settings.from_env({"AUTOPILOT_MODEL_BASE_URL": "http://127.0.0.1:4000"})
    env = claude_env(s, {"ANTHROPIC_AUTH_TOKEN": "mine"})
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:4000" and env["ANTHROPIC_AUTH_TOKEN"] == "local"
    plain = claude_env(Settings.from_env({}), {"ANTHROPIC_AUTH_TOKEN": "mine"})
    assert "ANTHROPIC_BASE_URL" not in plain and "ANTHROPIC_AUTH_TOKEN" not in plain
