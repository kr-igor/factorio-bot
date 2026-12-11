"""The own agent loop for open-weights models (localplayer.py): helpers and the retry logic
against a scripted OpenAI-compatible server, then the daemon with AUTOPILOT_PLAYER=local
playing against the fake game through the real MCP server."""
import json
import sys

import pytest

from autopilot import launcher, localplayer as lp
from autopilot.config import Settings
from autopilot.runs import Run
from fake_openai import FakeOpenAI
from test_fake_claude_judges import kinds, step_until

OBJ = "Walk to the nearest tree and chop it down"
DONE = "OBJECTIVE COMPLETE"


@pytest.fixture
async def openai(monkeypatch):
    servers = []

    async def make(script):
        s = FakeOpenAI(script)
        monkeypatch.setenv("AUTOPILOT_LOCAL_BASE_URL", await s.start())
        monkeypatch.setenv("AUTOPILOT_LOCAL_RETRY_S", "0.01")
        servers.append(s)
        return s
    yield make
    for s in servers:
        await s.stop()


# ------------------------------------------------------------------ helpers

def test_player_setting_and_argv(tmp_path):
    assert Settings.from_env({}).player == "claude"
    s = Settings.from_env({"AUTOPILOT_PLAYER": "local"})
    argv = launcher.claude_argv(s, tmp_path / "m.json", tmp_path / "p.md", "obj", "sess-9")
    assert argv[:3] == [sys.executable, "-m", "autopilot.localplayer"]
    assert argv[argv.index("--resume") + 1] == "sess-9"
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_PLAYER": "gpt"})


def test_parse_args_ignores_claude_only_flags():
    ns = lp.parse_args(["-p", "hello", "--output-format", "stream-json", "--verbose",
                        "--tools", "", "--allowedTools", "mcp__factorio__*", "--settings",
                        '{"a":1}', "--model", "m", "--effort", "high", "--autocompact", "9",
                        "--mcp-config", "/x/mcp.json", "--system-prompt-file", "/x/p.md",
                        "--resume", "s1"])
    assert (ns.prompt, ns.mcp_config, ns.system_prompt_file, ns.resume) == \
        ("hello", "/x/mcp.json", "/x/p.md", "s1")


def test_parse_arguments():
    assert lp.parse_arguments('{"a": 1}') == ({"a": 1}, None)
    assert lp.parse_arguments("") == ({}, None)
    bad = lp.parse_arguments('{"a": ')
    assert bad[0] is None and "not valid JSON" in bad[1]
    assert lp.parse_arguments("[1]")[0] is None


def test_trim_replaces_old_tool_results_but_keeps_recent_turns():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for i in range(12):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "function": {"name": "t", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 4000})
    assert lp.trim_history(msgs, 100_000, 3.5) == 0
    assert lp.trim_history(msgs, 6000, 3.5) > 0
    tools = [m for m in msgs if m["role"] == "tool"]
    assert tools[0]["content"].startswith("[older tool result removed")
    assert all(m["content"] == "x" * 4000 for m in tools[-lp.KEEP_TURNS:])
    assert msgs[0]["content"] == "s" and msgs[1]["content"] == "u"


def test_session_store_roundtrip_and_repair(tmp_path):
    store = lp.SessionStore(tmp_path / "sessions")
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "function": {}}]}]
    store.save("s/1", msgs)
    assert store.load("s/1") == msgs[:1]  # the unanswered tool call is dropped
    assert store.load("nope") is None


async def test_chat_retries_500_then_succeeds_and_fails_after_retries(openai):
    srv = await openai([{"status": 500}, {"status": 500}, {"content": "ok"}])
    cfg = lp.Config()
    data = await lp.chat(cfg, [{"role": "user", "content": "x"}], [])
    assert data["choices"][0]["message"]["content"] == "ok" and srv.n == 3
    assert srv.requests[0]["max_tokens"] == cfg.max_tokens
    srv = await openai([{"status": 500}])
    cfg = lp.Config()
    with pytest.raises(lp.ModelServerError, match="HTTP 500"):
        await lp.chat(cfg, [], [])
    assert srv.n == cfg.retries + 1
    srv = await openai([{"status": 400}])
    cfg = lp.Config()
    with pytest.raises(lp.ModelServerError):
        await lp.chat(cfg, [], [])
    assert srv.n == 1  # a 4xx is not retried


# ------------------------------------------------------------------ the daemon, AUTOPILOT_PLAYER=local

async def play(daemon, fake_game, dsettings):
    dsettings.player = "local"
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: fake_game.state == "idle", timeout=40)
    return Run.open(dsettings.runs_dir, "run-1")


def tool_msgs(body):
    return [m for m in body["messages"] if m["role"] == "tool"]


async def test_tool_calls_timeline_malformed_json_500_and_complete(daemon, fake_game, dsettings,
                                                                    openai):
    srv = await openai([{"status": 500},
                        {"calls": [("observe_self", {}), ("observe_self", '{"broken')],
                         "prompt_tokens": 1200},
                        {"content": f"Done. {DONE}", "prompt_tokens": 1500}])
    run = await play(daemon, fake_game, dsettings)
    calls = kinds(run, "tool_call")
    assert [c["tool"] for c in calls] == ["observe_self"]  # the malformed one never reached MCP
    init = kinds(run, "claude_init")[0]
    assert init["session_id"].startswith("local-")
    assert all(t.startswith("mcp__factorio__") for t in init["tools"])
    assert kinds(run, "isolation")[0]["ok"]
    last = srv.requests[-1]
    assert srv.n == 3 and len(tool_msgs(last)) == 2
    assert "not valid JSON" in tool_msgs(last)[1]["content"]
    assert srv.requests[0]["tools"][0]["type"] == "function"
    stream = [json.loads(line) for line in (run.dir / "transcript.jsonl").read_text().splitlines()]
    res = [e for e in stream if e["type"] == "result"]
    assert res and res[-1]["result"].endswith(DONE) and not res[-1]["is_error"]
    assert [e["message"]["usage"]["input_tokens"] for e in stream if e["type"] == "assistant"] \
        == [1200, 1500]


async def test_continue_resumes_the_stored_session(daemon, fake_game, dsettings, openai):
    dsettings.continues = 1
    srv = await openai([{"calls": [("observe_self", {})]}, {"content": "status, no verdict"},
                        {"content": DONE}])
    run = await play(daemon, fake_game, dsettings)
    assert srv.n == 3 and kinds(run, "continue")
    resumed = srv.requests[2]["messages"]
    assert len(tool_msgs(srv.requests[2])) == 1  # the first session's tool result is still there
    assert resumed[-1]["role"] == "user" and resumed[0]["role"] == "system"
    assert len([m for m in resumed if m["role"] == "user"]) == 2


async def test_handoff_on_usage_over_the_threshold(daemon, fake_game, dsettings, openai):
    dsettings.handoff_tokens = 1000
    dsettings.continues = 0
    srv = await openai([{"calls": [("observe_self", {})], "prompt_tokens": 2000},
                        {"content": "Notes saved. HANDOFF", "prompt_tokens": 2100},
                        {"content": DONE, "prompt_tokens": 300}])
    run = await play(daemon, fake_game, dsettings)
    h = kinds(run, "handoff")
    assert len(h) == 1 and h[0]["reason"] == "reply" and h[0]["context_tokens"] >= 2000
    notice = json.loads(tool_msgs(srv.requests[1])[0]["content"])["context_handoff"]
    assert notice == launcher.HANDOFF_NOTICE
    fresh = srv.requests[2]["messages"]  # a new session: the system prompt and one user message
    assert [m["role"] for m in fresh] == ["system", "user"]
    assert launcher.HANDOFF_PROMPT in fresh[1]["content"]
