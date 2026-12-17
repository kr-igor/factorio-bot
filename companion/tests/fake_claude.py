"""Stand-in for the `claude` binary in tests: settings.claude_bin = [sys.executable, <this file>].

`--version` prints "9.9.9 (Claude Code)". Otherwise it reads the scenario JSON named by
$FAKE_CLAUDE_SCENARIO:

    {"session_id": "sess-1", "exit_code": 0, "result": "OBJECTIVE COMPLETE",   (a step's "context" sets its usage)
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

ENV_KEYS = ("AUTOPILOT_CODEX_MODEL", "AUTOPILOT_AGY_MODEL", "AUTOPILOT_GEMINI_MODEL",
            "AUTOPILOT_LOCAL_MODEL", "AUTOPILOT_CODEX_EFFORT", "AUTOPILOT_AGY_EFFORT",
            "CLAUDE_CONFIG_DIR", "MCP_TOOL_TIMEOUT", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "ENABLE_TOOL_SEARCH")


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def record(entry: dict) -> None:
    path = os.environ.get("FAKE_CLAUDE_RECORD")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(entry) + "\n")


def _records() -> list[dict]:
    path = os.environ.get("FAKE_CLAUDE_RECORD")
    if not path or not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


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
    # an executor session (delegate.py) reads its own scenario ($FAKE_CLAUDE_SCENARIO_EXECUTOR)
    path = os.environ["FAKE_CLAUDE_SCENARIO"]
    if os.environ.get("AUTOPILOT_AGENT"):  # executor or specialist:<area>
        path = os.environ["FAKE_CLAUDE_SCENARIO_EXECUTOR"]
    with open(path) as f:
        scenario = json.load(f)
    if scenario.get("ignore_sigterm"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    session = arg_after(argv, "--resume") or scenario.get("session_id", "fake-session")
    if scenario.get("session_ids_seq") and not arg_after(argv, "--resume"):  # the n-th launch's id
        n = sum(1 for r in _records() if "argv" in r)
        session = scenario["session_ids_seq"][min(n, len(scenario["session_ids_seq"]) - 1)]
    entry = {"argv": argv, "agent": os.environ.get("AUTOPILOT_AGENT"), "cwd": os.getcwd(), "cwd_entries": sorted(os.listdir(".")),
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
            record({"pid": os.getpid(), "agent": os.environ.get("AUTOPILOT_AGENT"), "tools": tools})
            emit(init_event(session, [f"mcp__factorio__{t}" for t in tools],
                            [{"name": "factorio", "status": "connected"}],
                            scenario.get("init", {})))
            steps = scenario.get("steps", [])
            if scenario.get("steps_seq"):  # the n-th launch performs the n-th list (last repeats)
                n = sum(1 for r in _records() if "argv" in r) - 1
                steps = scenario["steps_seq"][min(n, len(scenario["steps_seq"]) - 1)]
            for i, step in enumerate(steps):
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
                          "usage": {"input_tokens": 10,
                                    "cache_read_input_tokens": step.get("context", 1000 + i),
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
    if scenario.get("results_seq"):  # the n-th launch says the n-th reply (the last one repeats)
        n = sum(1 for r in _records() if "argv" in r) - 1
        result = scenario["results_seq"][min(n, len(scenario["results_seq"]) - 1)]
    if scenario.get("exit_codes_seq"):  # the n-th launch exits with the n-th code (last repeats)
        n = sum(1 for r in _records() if "argv" in r) - 1
        code = int(scenario["exit_codes_seq"][min(n, len(scenario["exit_codes_seq"]) - 1)])
    emit({"type": "assistant", "session_id": session,
          "message": {"content": [{"type": "text", "text": result}]}})
    emit({"type": "result", "subtype": "success" if code == 0 else "error",
          "is_error": code != 0, "result": result, "session_id": session})
    record({"pid": os.getpid(), "agent": os.environ.get("AUTOPILOT_AGENT"), "results": results,
            "exit_code": code})
    return code


# ------------------------------------------------------------------ the script_copy session
# A layout script written by the test author (plan_script Task 6), for scripted sessions only:
# it lives under companion/tests/, which nothing shown to Claude reads (the player's rule: no
# templates; Claude's scripts are its own). A row of n assembling machines, each with a small
# pole on its left, from the tile corner (x0, y0).
SCRIPT_COPY_NAME = "fake-row"
SCRIPT_COPY_CODE = """\
import plankit


def layout(params):
    n, x0, y0 = params["n"], params["x0"], params["y0"]
    ents = []
    for i in range(n):
        left = x0 + 4 * i
        ents.append(plankit.entity("small-electric-pole", left + 0.5, y0 + 1.5))
        ents.append(plankit.entity("assembling-machine-1", left + 2.5, y0 + 1.5,
                                   recipe="iron-gear-wheel"))
    return plankit.plan(ents)
"""
SCRIPT_COPY_SCHEMA = {"n": {"type": "int", "min": 1, "max": 10},
                      "x0": {"type": "int"}, "y0": {"type": "int"}}
SCRIPT_COPY_SIZES = {"a": 2, "b": 3}  # machines in each copy
SCRIPT_COPY_GAP = 5                   # rows from copy a's top to copy b's
SCRIPT_COPY_AREA = (4 * max(SCRIPT_COPY_SIZES.values()), SCRIPT_COPY_GAP + 3)  # tiles w, h


def script_copy_params(x0: int, y0: int) -> dict[str, dict]:
    """The two parameter sets: copy a at (x0, y0), copy b SCRIPT_COPY_GAP rows below."""
    return {"a": {"n": SCRIPT_COPY_SIZES["a"], "x0": x0, "y0": y0},
            "b": {"n": SCRIPT_COPY_SIZES["b"], "x0": x0, "y0": y0 + SCRIPT_COPY_GAP}}


def script_copy_items() -> dict[str, int]:
    n = sum(SCRIPT_COPY_SIZES.values())
    return {"assembling-machine-1": n, "small-electric-pole": n}


def script_copy_sessions(x0: int, y0: int) -> tuple[list[dict], list[dict]]:
    """The two scripted sessions of scenario script_copy: the first lists its scripts (none on
    a fresh map), saves one, runs it with two parameter sets (save_as a and b), builds both and
    reads the area; the second (a new session of the same game) lists its scripts and runs the
    first parameter set again."""
    params = script_copy_params(x0, y0)
    w, h = SCRIPT_COPY_AREA
    first = [
        {"call": "script_list", "args": {}},
        {"call": "script_save", "args": {"name": SCRIPT_COPY_NAME, "code": SCRIPT_COPY_CODE,
                                         "params_schema": SCRIPT_COPY_SCHEMA,
                                         "doc": "the test author's row"}},
        {"call": "script_run", "args": {"name": SCRIPT_COPY_NAME, "params": params["a"],
                                        "save_as": f"{SCRIPT_COPY_NAME}-a"}},
        {"call": "script_run", "args": {"name": SCRIPT_COPY_NAME, "params": params["b"],
                                        "save_as": f"{SCRIPT_COPY_NAME}-b"}},
        {"call": "build_plan", "args": {"plan_name": f"{SCRIPT_COPY_NAME}-a",
                                        "why": "build copy a of my row"}},
        {"call": "build_plan", "args": {"plan_name": f"{SCRIPT_COPY_NAME}-b",
                                        "why": "build copy b of my row"}},
        {"call": "area_status", "args": {"x1": x0 - 1, "y1": y0 - 1, "x2": x0 + w + 1,
                                         "y2": y0 + h + 1}},
    ]
    second = [
        {"call": "script_list", "args": {}},
        {"call": "script_run", "args": {"name": SCRIPT_COPY_NAME, "params": params["a"]}},
    ]
    return first, second


class FakeClaude:
    """For tests: writes scenarios for this script and reads back what each invocation
    recorded (environment set through pytest's monkeypatch)."""

    def __init__(self, tmp_path, monkeypatch):
        self.scenario_path = tmp_path / "scenario.json"
        self.executor_path = tmp_path / "scenario-executor.json"
        monkeypatch.setenv("FAKE_CLAUDE_SCENARIO_EXECUTOR", str(self.executor_path))
        self.record_path = tmp_path / "claude-record.jsonl"
        monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", str(self.scenario_path))
        monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(self.record_path))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-reach-claude")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-session")
        self.set()

    def set(self, **scenario):
        self.scenario_path.write_text(json.dumps({"session_id": "sess-1", **scenario}))

    def set_executor(self, **scenario):
        self.executor_path.write_text(json.dumps({"session_id": "exec-1", **scenario}))

    def records(self):
        if not self.record_path.exists():
            return []
        return [json.loads(line) for line in self.record_path.read_text().splitlines()]

    def launches(self, agent=None):
        return [r for r in self.records() if "argv" in r and r.get("agent") == agent]

    def started_with_objective(self, objective):
        return any(objective in r["argv"][r["argv"].index("-p") + 1] for r in self.launches())

    def results(self):
        return [r for r in self.records() if "results" in r]


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
