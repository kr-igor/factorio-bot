"""Stand-in for the `claude` binary in tests: settings.claude_bin = [sys.executable, <this file>].

`--version` prints "9.9.9 (Claude Code)". Otherwise it reads the scenario JSON named by
$FAKE_CLAUDE_SCENARIO:

    {"session_id": "sess-1", "exit_code": 0, "result": "OBJECTIVE COMPLETE",
     "steps": [{"call": "observe_self", "args": {}}, {"sleep": 30}],
     "ignore_sigterm": false, "connect": true}

connects to the `factorio` server in the --mcp-config file it was given (streamable HTTP, the MCP
client library), lists its tools, prints a stream-json init event (tools as mcp__factorio__*),
performs the steps (printing each tool result as a stream-json event), prints a result event and
exits with exit_code. Each invocation appends one JSON line (argv, cwd, selected env, results) to
$FAKE_CLAUDE_RECORD, written before the steps so tests can inspect a process they kill.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

ENV_KEYS = ("CLAUDE_CONFIG_DIR", "MCP_TOOL_TIMEOUT", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            "CLAUDECODE", "CLAUDE_CODE_SESSION_ID")


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def record(entry: dict) -> None:
    path = os.environ.get("FAKE_CLAUDE_RECORD")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(entry) + "\n")


def arg_after(argv: list[str], flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv else None


async def main(argv: list[str]) -> int:
    if argv[:1] == ["--version"]:
        print("9.9.9 (Claude Code)")
        return 0
    with open(os.environ["FAKE_CLAUDE_SCENARIO"]) as f:
        scenario = json.load(f)
    if scenario.get("ignore_sigterm"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    session = arg_after(argv, "--resume") or scenario.get("session_id", "fake-session")
    entry = {"argv": argv, "cwd": os.getcwd(), "cwd_entries": sorted(os.listdir(".")),
             "env": {k: os.environ.get(k) for k in ENV_KEYS}, "pid": os.getpid()}
    record(entry)

    tools: list[str] = []
    results: list[dict] = []
    if scenario.get("connect", True):
        from mcp import Client

        with open(arg_after(argv, "--mcp-config")) as f:
            url = json.load(f)["mcpServers"]["factorio"]["url"]
        async with Client(url) as client:
            tools = [t.name for t in (await client.list_tools()).tools]
            emit({"type": "system", "subtype": "init", "session_id": session,
                  "model": "fake-model", "claude_code_version": "9.9.9",
                  "tools": [f"mcp__factorio__{t}" for t in tools],
                  "mcp_servers": [{"name": "factorio", "status": "connected"}]})
            for step in scenario.get("steps", []):
                if "sleep" in step:
                    await asyncio.sleep(step["sleep"])
                    continue
                r = await client.call_tool(step["call"], step.get("args", {}))
                text = r.content[0].text
                results.append(json.loads(text))
                emit({"type": "user", "session_id": session,
                      "message": {"content": [{"type": "tool_result", "content": text}]}})
    else:
        emit({"type": "system", "subtype": "init", "session_id": session, "model": "fake-model",
              "claude_code_version": "9.9.9", "tools": [], "mcp_servers": []})
        for step in scenario.get("steps", []):
            if "sleep" in step:
                await asyncio.sleep(step["sleep"])

    code = int(scenario.get("exit_code", 0))
    result = scenario.get("result", "OBJECTIVE COMPLETE")
    emit({"type": "assistant", "session_id": session,
          "message": {"content": [{"type": "text", "text": result}]}})
    emit({"type": "result", "subtype": "success" if code == 0 else "error",
          "is_error": code != 0, "result": result, "session_id": session})
    record({"pid": os.getpid(), "results": results, "exit_code": code})
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
