#!/usr/bin/env python3
"""One-off smoke check of the companion's MCP plumbing with the real Claude Code.

Serves the companion's `factorio` MCP server (over streamable HTTP, as the daemon does) against
the in-process FakeGame in `running` state, launches the real `claude` with exactly the
launcher's argv and env (launcher.claude_argv / claude_env; isolated config dir
~/.local/share/claude-autopilot/claude-config, which must be logged in), asks it to call
observe_self once and reply OBJECTIVE COMPLETE, and checks from the stream-json that:

  - the init event's tools are exactly the mcp__factorio__* tools and the server is connected;
  - mcp__factorio__observe_self was called and its result is not an error (no permission prompt,
    no permission denial);
  - the companion's timeline recorded the call.

Costs one short Claude session on the player's plan. Run from the companion venv:

    cd companion && uv run python ../spike/mcp_smoke.py

Prints a summary only (the transcript, which holds the account email, stays in a temp dir that
is deleted afterwards unless --keep is given).
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "companion" / "tests"))  # fake_game

from fake_game import PASSWORD, FakeGame  # noqa: E402

from autopilot import launcher  # noqa: E402
from autopilot.config import Settings  # noqa: E402
from autopilot.daemon import McpHttpServer  # noqa: E402
from autopilot.game import GameClient  # noqa: E402
from autopilot.rcon import RconClient  # noqa: E402
from autopilot.runs import Run  # noqa: E402
from autopilot.tools import build_server  # noqa: E402

OBJECTIVE = ("This is a plumbing test. Call observe_self exactly once, then reply with "
             "OBJECTIVE COMPLETE. Do not call any other tool.")
TIMEOUT_S = 240


def fail(msg: str) -> None:
    print("FAIL:", msg)
    sys.exit(1)


async def main(keep: bool) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="ap-mcp-smoke-"))
    game = FakeGame(password=PASSWORD)
    await game.start()
    game.press_take_over(OBJECTIVE, run_id="smoke-1")
    game.state, game.paused = "running", True
    settings = Settings(rcon_port=game.port, rcon_password=PASSWORD, runs_dir=tmp / "runs")
    print("claude config dir:", settings.claude_config_dir)
    rcon = RconClient("127.0.0.1", game.port, PASSWORD)
    run = Run.create(settings.runs_dir, "smoke-1", OBJECTIVE, {}, {})
    http = McpHttpServer(build_server(GameClient(rcon), run, settings))
    await http.start()
    try:
        mcp_path = run.dir / "mcp.json"
        mcp_path.write_text(json.dumps(launcher.mcp_config(http.url)))
        prompt_path = run.dir / "system-prompt.md"
        prompt_path.write_text(launcher.render_system_prompt(OBJECTIVE))
        cwd = tmp / "work"
        cwd.mkdir()
        argv = launcher.claude_argv(settings, mcp_path, prompt_path, OBJECTIVE, None)
        print("argv:", json.dumps(argv[:1] + ["-p", "<prompt>"] + argv[3:]))
        proc = await launcher.ClaudeProcess.start(
            argv, launcher.claude_env(settings), cwd, run.dir / "transcript.jsonl",
            stderr_path=run.dir / "stderr.log")
        try:
            info = await asyncio.wait_for(proc.wait(), TIMEOUT_S)
        except asyncio.TimeoutError:
            await proc.kill()
            fail(f"claude did not finish in {TIMEOUT_S}s")
        events = [json.loads(l) for l in (run.dir / "transcript.jsonl").read_text().splitlines()
                  if l.strip()]
        init = proc.init or {}
        print("exit code:", info.code)
        print("init.model:", init.get("model"))
        print("init.claude_code_version:", init.get("claude_code_version"))
        print("init.permissionMode:", init.get("permissionMode"))
        print("init.tools:", json.dumps(init.get("tools")))
        print("init.mcp_servers:", json.dumps(init.get("mcp_servers")))
        uses, results = [], []
        for e in events:
            content = (e.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    uses.append(c.get("name"))
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    results.append(bool(c.get("is_error")))
        result_event = proc.result_event or {}
        print("tool_use names:", uses)
        print("tool_result is_error flags:", results)
        print("result.permission_denials:", json.dumps(result_event.get("permission_denials")))
        print("result.is_error:", result_event.get("is_error"), " num_turns:",
              result_event.get("num_turns"))
        print("final text:", (info.last_result or "")[:200])
        calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
        print("timeline tool_calls:", [(c["tool"], c["result"].get("status")) for c in calls])

        tools = init.get("tools") or []
        if not tools or any(not t.startswith("mcp__factorio__") for t in tools):
            fail("init tools are not exactly the factorio tools")
        if not any(s.get("name") == "factorio" and s.get("status") == "connected"
                   for s in init.get("mcp_servers") or []):
            fail("factorio MCP server not connected")
        if "mcp__factorio__observe_self" not in uses:
            fail("observe_self was not called")
        if any(results) or result_event.get("permission_denials"):
            fail("a tool call was refused or errored")
        if not any(c["tool"] == "observe_self" and c["result"].get("status") == "ok"
                   for c in calls):
            fail("the companion did not record a successful observe_self")
        if info.code != 0 or launcher.OBJECTIVE_COMPLETE not in (info.last_result or ""):
            fail("claude did not finish with OBJECTIVE COMPLETE")
        print("mcp smoke OK")
    finally:
        await http.stop()
        await rcon.close()
        await game.stop()
        if keep:
            print("kept:", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main("--keep" in sys.argv))
