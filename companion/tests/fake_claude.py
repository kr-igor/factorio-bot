"""Stand-in for the `claude` binary in tests: settings.claude_bin = [sys.executable, <this file>].

`--version` prints "9.9.9 (Claude Code)". Otherwise it reads the scenario JSON named by
$FAKE_CLAUDE_SCENARIO:

    {"session_id": "sess-1", "exit_code": 0, "result": "OBJECTIVE COMPLETE",
     "steps": [{"call": "observe_self", "args": {}}, {"sleep": 30}],
     "ignore_sigterm": false, "connect": true}

connects to the `factorio` server in the --mcp-config file it was given (streamable HTTP, the MCP
client library), lists its tools, prints a stream-json init event (tools as mcp__factorio__*, and
the fields Claude Code 2.1.340's init carries about skills, plugins, slash commands, agents and
memory as a well-isolated session shows them; scenario "init" overrides any of them), performs
the steps (printing an assistant event with token usage and each tool result as stream-json
events; a {"compact": true} step prints a compact_boundary event), prints a result event and
exits with exit_code. A step's args may hold {"$ref": "<i>.<key>.<key>..."}: the value at that path
in the i-th call's result (0-based; list indexes are numbers), e.g. a unit_number built earlier.
Each invocation appends one JSON line (argv, cwd, selected env, results) to $FAKE_CLAUDE_RECORD,
written before the steps so tests can inspect a process they kill.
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


def resolve(v, results: list[dict]):
    """Replace every {"$ref": "i.path"} in a step's args with that value from results[i]."""
    if isinstance(v, dict) and set(v) == {"$ref"}:
        index, *path = v["$ref"].split(".")
        cur = results[int(index)]
        for key in path:
            cur = cur[int(key)] if isinstance(cur, list) else cur[key]
        return cur
    if isinstance(v, dict):
        return {k: resolve(x, results) for k, x in v.items()}
    if isinstance(v, list):
        return [resolve(x, results) for x in v]
    return v


def arg_after(argv: list[str], flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv else None


# Claude Code's own plugins, as a real 2.1.340 init event lists them (allowed by the isolation
# check); everything else in a clean init is empty.
BUILTIN_PLUGINS = [{"name": n, "path": "builtin", "source": f"{n}@builtin"}
                   for n in ("cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-privacy")]


def init_event(session: str, tools: list[str], servers: list[dict], overrides: dict) -> dict:
    return {"type": "system", "subtype": "init", "session_id": session, "model": "fake-model",
            "claude_code_version": "9.9.9", "tools": tools, "mcp_servers": servers,
            "skills": [], "slash_commands": [], "plugins": BUILTIN_PLUGINS,
            "agents": ["general-purpose"], "memory_paths": {}, "additional_directories": [],
            "output_style": "default", **overrides}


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
            emit(init_event(session, [f"mcp__factorio__{t}" for t in tools],
                            [{"name": "factorio", "status": "connected"}],
                            scenario.get("init", {})))
            for i, step in enumerate(scenario.get("steps", [])):
                if "sleep" in step:
                    await asyncio.sleep(step["sleep"])
                    continue
                if step.get("compact"):
                    emit({"type": "system", "subtype": "compact_boundary", "session_id": session,
                          "compact_metadata": {"trigger": "auto", "pre_tokens": 150000}})
                    continue
                emit({"type": "assistant", "session_id": session,
                      "message": {"id": f"msg-{session}-{i}", "content": [
                          {"type": "tool_use", "name": f"mcp__factorio__{step['call']}"}],
                          "usage": {"input_tokens": 10, "cache_read_input_tokens": 1000 + i,
                                    "output_tokens": 20}}})
                r = await client.call_tool(step["call"], resolve(step.get("args", {}), results))
                text = r.content[0].text
                results.append(json.loads(text))
                emit({"type": "user", "session_id": session,
                      "message": {"content": [{"type": "tool_result", "content": text}]}})
    else:
        emit(init_event(session, [], [], scenario.get("init", {})))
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


class FakeClaude:
    """For tests: writes scenarios for this script and reads back what each invocation
    recorded (environment set through pytest's monkeypatch)."""

    def __init__(self, tmp_path, monkeypatch):
        self.scenario_path = tmp_path / "scenario.json"
        self.record_path = tmp_path / "claude-record.jsonl"
        monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", str(self.scenario_path))
        monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(self.record_path))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-reach-claude")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-session")
        self.set()

    def set(self, **scenario):
        self.scenario_path.write_text(json.dumps({"session_id": "sess-1", **scenario}))

    def records(self):
        if not self.record_path.exists():
            return []
        return [json.loads(line) for line in self.record_path.read_text().splitlines()]

    def launches(self):
        return [r for r in self.records() if "argv" in r]

    def started_with_objective(self, objective):
        return any(objective in r["argv"][r["argv"].index("-p") + 1] for r in self.launches())

    def results(self):
        return [r for r in self.records() if "results" in r]


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
