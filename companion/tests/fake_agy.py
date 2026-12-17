"""A fake `agy` binary for the agyplayer tests: no model, no network.

It records its argv, cwd, env and the per-session `.agents/` files (`mcp_config.json` and
`agents/factorio.md`) into FAKE_AGY_RECORD, then prints `agy --output-format stream-json`
NDJSON events for FAKE_AGY_SCENARIO:
  tool   - init, an empty thinking step, a factorio call_mcp_tool step, assistant deltas, result
  quota  - init, an ERROR result (e.g. quota exhausted), exit 1
  resume - like tool, preserving `--resume` conversation_id and emitting cumulative result.usage
"""
import json
import os
import sys
from pathlib import Path

SESSION = "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"


def emit(ev: dict) -> None:
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def main() -> int:
    argv = sys.argv[1:]
    cwd = Path(os.getcwd())
    mcp_file = cwd / ".agents" / "mcp_config.json"
    agent_file = cwd / ".agents" / "agents" / "factorio.md"
    env_keys = ("AUTOPILOT_AGY_MODEL", "AUTOPILOT_AGY_EFFORT",
                "AUTOPILOT_GEMINI_MODEL", "AUTOPILOT_GEMINI_EFFORT")
    record = {
        "argv": argv,
        "cwd": str(cwd),
        "env": {k: os.environ.get(k) for k in env_keys},
        "mcp_config": json.loads(mcp_file.read_text()) if mcp_file.exists() else None,
        "agent_md": agent_file.read_text() if agent_file.exists() else None,
    }
    Path(os.environ["FAKE_AGY_RECORD"]).write_text(json.dumps(record))

    scenario = os.environ.get("FAKE_AGY_SCENARIO", "tool")
    model = argv[argv.index("--model") + 1] if "--model" in argv else "auto"
    session = argv[argv.index("--resume") + 1] if "--resume" in argv else SESSION
    emit({"event": "init", "conversation_id": session,
          "init": {"model": model, "cwd": str(cwd), "agent": "factorio",
                   "tools": ["call_mcp_tool", "run_command", "view_file"]}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 0, "state": "DONE", "step_type": "user_input"}})
    if scenario == "quota":
        emit({"event": "step_update", "step_update": {
            "conversation_id": session, "step_index": 1, "state": "DONE",
            "step_type": "error_message"}})
        emit({"event": "result", "result": {
            "conversation_id": session, "status": "ERROR", "response": "",
            "error": "Quota exhausted on gemini-4-hydrogen-high",
            "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
                      "cache_read_tokens": 0, "total_tokens": 0}}})
        return 1

    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 1, "state": "DONE",
        "step_type": "agent_response",
        "usage": {"input_tokens": 900, "output_tokens": 40, "thinking_tokens": 25,
                  "cache_read_tokens": 0, "total_tokens": 940}}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 2, "state": "ACTIVE", "step_type": "tool",
        "tool_name": "call_mcp_tool",
        "tool_info": {"name": "call_mcp_tool",
                      "parameters": {"ServerName": "factorio", "ToolName": "scan",
                                     "Arguments": {"radius": 10}}}}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 2, "state": "DONE", "step_type": "tool",
        "tool_name": "call_mcp_tool",
        "tool_info": {"name": "call_mcp_tool",
                      "parameters": {"ServerName": "factorio", "ToolName": "scan",
                                     "Arguments": {"radius": 10}},
                      "output": '{"status": "ok"}'}}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 3, "state": "ACTIVE",
        "step_type": "agent_response", "text_delta": "OBJECTIVE "}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": session, "step_index": 3, "state": "DONE",
        "step_type": "agent_response", "text_delta": "COMPLETE",
        "usage": {"input_tokens": 400, "output_tokens": 60, "thinking_tokens": 10,
                  "cache_read_tokens": 800, "total_tokens": 1260}}})
    # On resume, agy's result.usage is cumulative across turns while step_updates are per-step.
    mult = 5 if "--resume" in argv else 1
    emit({"event": "result", "result": {
        "conversation_id": session, "status": "SUCCESS", "response": "OBJECTIVE COMPLETE",
        "usage": {"input_tokens": 1300 * mult, "output_tokens": 100 * mult,
                  "thinking_tokens": 35 * mult, "cache_read_tokens": 800 * mult,
                  "total_tokens": 1400 * mult}}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
