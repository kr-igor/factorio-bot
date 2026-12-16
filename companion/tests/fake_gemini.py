"""A fake `gemini` binary for the geminiplayer tests: no model, no network.

It records its argv, cwd, stdin, the env settings geminiplayer sets and the settings file those
name (FAKE_GEMINI_RECORD, a JSON file), then prints the stream-json events of the scenario in
FAKE_GEMINI_SCENARIO, shaped as the Gemini CLI's (packages/core/src/output/types.ts):
  tool   - init, a factorio tool call and its result, assistant text in deltas, a success result
  quota  - init, a result of status error (TerminalQuotaError), exit 1
  resume - like tool, with the session id of --resume
"""
import json
import os
import sys

SESSION = "0b6e3c5e-9f1d-4c3a-8a51-6f7a9c2b1d00"


def emit(ev: dict) -> None:
    ev.setdefault("timestamp", "2026-12-16T12:00:00.000Z")
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def main() -> int:
    argv = sys.argv[1:]
    stdin = sys.stdin.read()
    env_keys = ("GEMINI_CLI_SYSTEM_SETTINGS_PATH", "GEMINI_SYSTEM_MD", "GEMINI_CLI_TRUST_WORKSPACE",
                "AUTOPILOT_GEMINI_MODEL")
    settings_path = os.environ.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH")
    record = {"argv": argv, "cwd": os.getcwd(), "stdin": stdin,
              "env": {k: os.environ.get(k) for k in env_keys},
              "settings": json.load(open(settings_path)) if settings_path else None}
    with open(os.environ["FAKE_GEMINI_RECORD"], "w") as f:
        json.dump(record, f)
    scenario = os.environ.get("FAKE_GEMINI_SCENARIO", "tool")
    model = argv[argv.index("-m") + 1] if "-m" in argv else "auto"
    session = argv[argv.index("--resume") + 1] if "--resume" in argv else SESSION
    emit({"type": "init", "session_id": session, "model": model})
    emit({"type": "message", "role": "user", "content": stdin})
    if scenario == "quota":
        emit({"type": "result", "status": "error",
              "error": {"type": "TerminalQuotaError",
                        "message": "You have exhausted your daily quota on this model."},
              "stats": {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "cached": 0,
                        "input": 0, "duration_ms": 0, "tool_calls": 0, "models": {}}})
        return 1
    emit({"type": "message", "role": "assistant", "content": "Looking ", "delta": True})
    emit({"type": "message", "role": "assistant", "content": "around.", "delta": True})
    emit({"type": "tool_use", "tool_name": "mcp_factorio_scan", "tool_id": "scan-1",
          "parameters": {"radius": 10}})
    emit({"type": "tool_result", "tool_id": "scan-1", "status": "success",
          "output": '{"status": "ok"}'})
    emit({"type": "message", "role": "assistant", "content": "OBJECTIVE ", "delta": True})
    emit({"type": "message", "role": "assistant", "content": "COMPLETE", "delta": True})
    emit({"type": "result", "status": "success",
          "stats": {"total_tokens": 1300, "input_tokens": 1200, "output_tokens": 60,
                    "cached": 800, "input": 400, "duration_ms": 900, "tool_calls": 1,
                    "models": {model: {"total_tokens": 1300, "input_tokens": 1200,
                                       "output_tokens": 60, "cached": 800, "input": 400}}}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
