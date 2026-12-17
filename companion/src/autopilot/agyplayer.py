"""The Antigravity CLI player (`agy`: AUTOPILOT_PLAYER=agy, or legacy alias gemini): a drop-in for `claude -p`.

The daemon launches `python -m autopilot.agyplayer` with the argv it gives Claude Code
(launcher.claude_argv). This reads -p, --mcp-config, --system-prompt-file and --resume, sets up
an isolated per-session `.agents/` directory (only `mcp_config.json` for the companion's HTTP MCP
server and `agents/factorio.md` with `tools: []` and the game's system prompt), runs
`agy --output-format stream-json --agent factorio` headless, and turns `agy`'s NDJSON events into
the stream-json events the daemon reads.

What it relies on (Antigravity CLI `agy`, verified live against `agy` on 2026-12-16):
- Headless mode: `agy --output-format stream-json --model <id> --agent factorio
  --disable-slash-commands --dangerously-skip-permissions [--effort <level>] [--resume <id>] -p <prompt>`.
- Models with an effort suffix (`-none`, `-low`, `-medium`, `-high`, `-xhigh`, `-max`, such as
  `gemini-4-hydrogen-high`) encode effort in their model id; passing `--effort` alongside them
  conflicts in `agy`, so `--effort` is omitted when the model id already carries a suffix.
- MCP & tool isolation: `<session_dir>/.agents/mcp_config.json` declares `mcpServers.factorio` with
  `url` (Streamable HTTP) and `timeoutSeconds`; `<session_dir>/.agents/agents/factorio.md` sets
  `mainAgent: true`, `tools: []` (hides all built-in filesystem/shell/browser/web tools) and
  replaces the system prompt with `--system-prompt-file`.
- Events: `init {conversation_id, init}`; `step_update {step_update: {step_index, step_type, state,
  text_delta, tool_name, tool_info, usage}}`; `result {result: {conversation_id, status, response,
  error, usage}}`.
- Token accounting: `step_update` (`agent_response` with `state == "DONE"`) reports per-step
  `usage` (`input_tokens` uncached, `cache_read_tokens`, `output_tokens` including thinking), while
  `result.usage` is cumulative across `--resume` invocations. Emitting per-step usage on
  `assistant` events keeps `daemon.py`'s live context tracking (`handoff_tokens`) and
  `UsageTracker` accurate across resumes without double-counting.
- A tool call that is not `call_mcp_tool` targeting the `factorio` server is still reported as
  `agy:<name>` (or `agy:mcp:<server>/<tool>`), so the timeline and isolation checks see it.

Settings (environment): AUTOPILOT_AGY_BIN (`agy`),
AUTOPILOT_AGY_MODEL (`gemini-4-hydrogen-high`), AUTOPILOT_AGY_EFFORT (unset),
AUTOPILOT_AGY_TOOL_TIMEOUT_S (`900`), AUTOPILOT_AGY_WORKDIR (optional parent dir for
per-session temp dirs). (`AUTOPILOT_GEMINI_*` equivalents are accepted as fallbacks.)
Message text is never logged: stderr gets only status lines and `agy`'s own stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from autopilot.localplayer import TOOL_PREFIX, emit, parse_args

SERVER = "factorio"
AGENT = "factorio"
DEFAULT_BIN = "agy"
DEFAULT_MODEL = "gemini-4-hydrogen-high"
EFFORT_SUFFIXES = ("-none", "-low", "-medium", "-high", "-xhigh", "-max")


def log(msg: str) -> None:
    print(f"agyplayer: {msg}", file=sys.stderr, flush=True)


class Config:
    def __init__(self) -> None:
        env = os.environ
        self.bin = env.get("AUTOPILOT_AGY_BIN") or env.get("AUTOPILOT_GEMINI_BIN") or DEFAULT_BIN
        self.model = env.get("AUTOPILOT_AGY_MODEL") or env.get("AUTOPILOT_GEMINI_MODEL") or DEFAULT_MODEL
        self.effort = env.get("AUTOPILOT_AGY_EFFORT") or env.get("AUTOPILOT_GEMINI_EFFORT") or None
        self.tool_timeout_s = float(
            env.get("AUTOPILOT_AGY_TOOL_TIMEOUT_S")
            or env.get("AUTOPILOT_GEMINI_TOOL_TIMEOUT_S")
            or 900
        )
        wd = env.get("AUTOPILOT_AGY_WORKDIR") or env.get("AUTOPILOT_GEMINI_WORKDIR")
        self.workdir = Path(wd) if wd else None


def mcp_config(url: str, timeout_s: float) -> dict:
    """The per-session `.agents/mcp_config.json`: only the factorio HTTP MCP server."""
    return {"mcpServers": {SERVER: {"url": url, "timeoutSeconds": int(timeout_s)}}}


def agent_markdown(system_prompt_file: str | None) -> str:
    """The per-session `.agents/agents/factorio.md`: empty built-in tool list + system prompt."""
    body = Path(system_prompt_file).read_text(encoding="utf-8") if system_prompt_file else ""
    return (
        f"---\n"
        f"name: {AGENT}\n"
        f"description: Factorio autopilot player\n"
        f"mainAgent: true\n"
        f"tools: []\n"
        f"---\n"
        f"{body}"
    )


def agy_argv(cfg: Config, prompt: str, resume: str | None) -> list[str]:
    """`agy` headless with only the `factorio` custom agent and MCP server."""
    argv = [
        cfg.bin,
        "--output-format", "stream-json",
        "--model", cfg.model,
        "--agent", AGENT,
        "--disable-slash-commands",
        "--dangerously-skip-permissions",
    ]
    if cfg.effort and not cfg.model.endswith(EFFORT_SUFFIXES):
        argv += ["--effort", cfg.effort]
    if resume:
        argv += ["--resume", resume]
    argv += ["-p", prompt]
    return argv


def _usage_from_agy(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {"input_tokens": 0, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0, "output_tokens": 0}
    return {
        "input_tokens": int(raw.get("input_tokens") or 0),
        "cache_read_input_tokens": int(raw.get("cache_read_tokens") or 0),
        "cache_creation_input_tokens": 0,
        "output_tokens": int(raw.get("output_tokens") or 0),
    }


def _parse_args_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


class Translator:
    """`agy --output-format stream-json` events -> the daemon's stream-json events (emit)."""

    def __init__(self, session: str | None, tools: list[str], model: str):
        self.session, self.tools, self.model = session, tools, model
        self.resumed = bool(session)
        self.text = ""
        self.final = ""
        self.step_usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
        self.raw_result_usage = {"input_tokens": 0, "cache_read_input_tokens": 0,
                                 "output_tokens": 0}
        self.error: str | None = None
        self.turn = 0
        self.inited = False
        self.started_steps: set[Any] = set()
        self.finished_steps: set[Any] = set()

    def _assistant(self, blocks: list[dict], usage: dict[str, int] | None = None,
                   msg_id: str | None = None) -> None:
        self.turn += 1
        msg: dict[str, Any] = {"id": msg_id or f"msg-{self.session}-{self.turn}", "content": blocks}
        if usage is not None:
            msg["usage"] = usage
        emit({"type": "assistant", "session_id": self.session, "message": msg})

    def _init(self) -> None:
        if self.inited:
            return
        self.inited = True
        emit({"type": "system", "subtype": "init", "session_id": self.session, "model": self.model,
              "claude_code_version": "agyplayer", "tools": self.tools,
              "mcp_servers": [{"name": SERVER, "status": "connected"}], "skills": [],
              "slash_commands": [], "plugins": [], "agents": [], "memory_paths": {},
              "additional_directories": [], "output_style": "default"})

    def _flush_text(self, usage: dict[str, int] | None = None, msg_id: str | None = None) -> None:
        has_text = bool(self.text.strip())
        if has_text:
            self.final = self.text
        blocks = [{"type": "text", "text": self.text}] if has_text else []
        if has_text or usage is not None:
            self._assistant(blocks, usage=usage, msg_id=msg_id)
        self.text = ""

    def _emit_tool_use(self, step_key: Any, su: dict) -> None:
        self.started_steps.add(step_key)
        self._flush_text()  # no usage so live context is not zeroed before tool execution
        info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
        tname = str(su.get("tool_name") or info.get("name") or "")
        if tname == "call_mcp_tool":
            params = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
            srv, mcp_tool = params.get("ServerName"), params.get("ToolName")
            if srv == SERVER and mcp_tool:
                name = TOOL_PREFIX + str(mcp_tool)
                inp = _parse_args_dict(params.get("Arguments"))
            else:
                log(f"non-factorio mcp tool: {srv}/{mcp_tool}")
                name, inp = f"agy:mcp:{srv}/{mcp_tool}", {}
        else:
            log(f"non-factorio tool: {tname}")
            name, inp = f"agy:{tname}", {}
        self._assistant([{"type": "tool_use", "id": f"step-{step_key}", "name": name, "input": inp}])

    def _handle_step(self, su: dict) -> None:
        step_type = su.get("step_type")
        state = su.get("state")
        step_idx = su.get("step_index")
        if step_type == "agent_response":
            delta = su.get("text_delta")
            if delta:
                self.text += str(delta)
            if state == "DONE":
                raw_u = su.get("usage")
                usage = _usage_from_agy(raw_u) if isinstance(raw_u, dict) else None
                if usage is not None:
                    for k in self.step_usage:
                        self.step_usage[k] += usage[k]
                msg_id = f"msg-{self.session}-{step_idx}" if step_idx is not None else None
                if self.text.strip() or (usage is not None and any(usage.values())):
                    self._flush_text(usage=usage, msg_id=msg_id)
                else:
                    self.text = ""
        elif step_type == "tool":
            key = step_idx if step_idx is not None else f"t{self.turn}"
            if key not in self.started_steps:
                self._emit_tool_use(key, su)
            if state in ("DONE", "ERROR") and key not in self.finished_steps:
                self.finished_steps.add(key)
                info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                err = info.get("error")
                out = info.get("output")
                if out is None and isinstance(err, dict):
                    out = err.get("message")
                emit({"type": "user", "session_id": self.session, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"step-{key}",
                     "content": "" if out is None else str(out),
                     "is_error": state == "ERROR" or bool(err)}]}})
        elif step_type == "error_message":
            log("agy error_message step")

    def feed(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "init":
            cid = ev.get("conversation_id")
            self.session = self.session or (str(cid) if cid else None)
            self._init()
            return
        self._init()
        if kind == "step_update" and isinstance(ev.get("step_update"), dict):
            self._handle_step(ev["step_update"])
        elif kind == "result" and isinstance(ev.get("result"), dict):
            res = ev["result"]
            self._flush_text()
            if not self.final and isinstance(res.get("response"), str):
                self.final = res["response"]
            if isinstance(res.get("usage"), dict):
                u = _usage_from_agy(res["usage"])
                self.raw_result_usage = {k: u[k] for k in self.step_usage}
            if res.get("status") not in (None, "SUCCESS"):
                msg = res.get("error") or f"agy exited with status {res.get('status')}"
                self.error = str(msg)[:500]

    def usage(self) -> dict[str, int]:
        if any(self.step_usage.values()) or self.resumed:
            return dict(self.step_usage)
        return dict(self.raw_result_usage)


async def list_tools(url: str) -> list[str]:
    from mcp import Client
    async with Client(url) as client:
        return [TOOL_PREFIX + t.name for t in (await client.list_tools()).tools]


async def play(ns: argparse.Namespace, cfg: Config) -> int:
    url = json.loads(Path(ns.mcp_config).read_text(encoding="utf-8"))["mcpServers"][SERVER]["url"]
    tools = sorted(await list_tools(url))
    tr = Translator(ns.resume, tools, cfg.model)
    if cfg.workdir is not None:
        cfg.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="agyplayer-", dir=cfg.workdir) as tmp:
        session_dir = Path(tmp)
        agents_dir = session_dir / ".agents" / "agents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / ".agents" / "mcp_config.json").write_text(
            json.dumps(mcp_config(url, cfg.tool_timeout_s), indent=1), encoding="utf-8")
        (agents_dir / f"{AGENT}.md").write_text(
            agent_markdown(ns.system_prompt_file), encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            *agy_argv(cfg, ns.prompt or "", ns.resume),
            cwd=session_dir,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=None,
            limit=64 * 1024 * 1024,
        )
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                tr.feed(ev)
        code = await proc.wait()
    tr._init()
    usage = tr.usage()
    if tr.error or code != 0:
        emit({"type": "result", "subtype": "error", "is_error": True,
              "result": tr.error or f"agy exited with code {code}", "session_id": tr.session,
              "usage": usage})
        return 1
    emit({"type": "result", "subtype": "success", "is_error": False, "result": tr.final,
          "session_id": tr.session, "num_turns": tr.turn, "usage": usage})
    return 0


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    if getattr(ns, "version", False):
        print("agyplayer (Antigravity CLI)")
        return 0
    if not ns.mcp_config:
        log("--mcp-config is required")
        return 2
    try:
        return asyncio.run(play(ns, Config()))
    except (OSError, KeyError, ValueError) as e:
        log(f"agyplayer failed: {type(e).__name__}")
        emit({"type": "result", "subtype": "error", "is_error": True, "result": str(e)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
