"""The game player through OpenAI's Codex CLI (AUTOPILOT_PLAYER=codex): a drop-in for `claude -p`.

The daemon launches `python -m autopilot.codexplayer` with the argv it gives Claude Code
(launcher.claude_argv). This reads -p, --mcp-config, --system-prompt-file and --resume, runs
`codex exec --json` with the companion's MCP server as its only tool source, and turns Codex's
JSONL events into the stream-json events the daemon reads.

Codex's own tools are switched off: no shell (shell_tool, unified_exec), no web
search, no images, no apps, plugins, browser, computer use, goals, hooks or sub-agents
(DISABLED_FEATURES), a read-only sandbox, no approvals, and an empty working folder. The system
prompt replaces Codex's base instructions (model_instructions_file) and the user's Codex config and
rules are not loaded (--ignore-user-config, --ignore-rules); auth is the user's own Codex login.
Code mode (code_mode_host) stays on: Codex 0.177 calls MCP tools through it, and with it off
every MCP call fails with "code-mode host is disabled" (measured 2026-12-11).
A Codex item that is not a call to the factorio MCP server is still reported, as a tool_use named
`codex:<item type>`, so the timeline and the isolation check see it.

Codex keeps and compacts its own context (GPT-6.2-Sol: 500k), so the usage on assistant events is
0 and the daemon's handoff never fires; the turn's usage goes on the result event.

Settings (environment): AUTOPILOT_CODEX_BIN (codex), AUTOPILOT_CODEX_MODEL (gpt-6.2-sol),
AUTOPILOT_CODEX_EFFORT (unset: Codex's default reasoning effort), AUTOPILOT_CODEX_TOOL_TIMEOUT_S
(900: a game action can run for minutes), AUTOPILOT_CODEX_COMPACT_TOKENS (60000: Codex compacts
its context at this size; every request resends the whole context, so this sets the cost per
call). Message text is never logged: stderr gets only status
lines and Codex's own stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from autopilot.localplayer import TOOL_PREFIX, emit, log, parse_args

SERVER = "factorio"
DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "view_image", "image_generation", "apps",
    "browser_use", "in_app_browser", "computer_use", "goals", "multi_agent", "sleep_tool",
    "plugins", "tool_suggest", "tool_search_always_defer_mcp_tools", "hooks")


class Config:
    def __init__(self) -> None:
        env = os.environ
        self.bin = env.get("AUTOPILOT_CODEX_BIN") or "codex"
        self.model = env.get("AUTOPILOT_CODEX_MODEL") or "gpt-6.2-sol"
        self.effort = env.get("AUTOPILOT_CODEX_EFFORT") or None
        self.tool_timeout_s = float(env.get("AUTOPILOT_CODEX_TOOL_TIMEOUT_S") or 900)
        self.compact_tokens = int(env.get("AUTOPILOT_CODEX_COMPACT_TOKENS") or 60000)


def codex_argv(cfg: Config, url: str, system_prompt_file: str | None, resume: str | None) -> list[str]:
    """`codex exec` (or `codex exec resume <id>`) with only the factorio MCP server's tools; the
    prompt comes on stdin ("-")."""
    argv = [cfg.bin, "exec"] + (["resume", resume] if resume else [])
    argv += ["--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
             "-m", cfg.model,
             "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"',
             "-c", 'web_search="disabled"',
             "-c", f"mcp_servers.{SERVER}.url={json.dumps(url)}",
             "-c", f"mcp_servers.{SERVER}.tool_timeout_sec={cfg.tool_timeout_s:g}",
             "-c", f"mcp_servers.{SERVER}.startup_timeout_sec=60",
             # approval_policy never alone refuses MCP calls ("requires approval, but approval
             # policy is never", measured 2026-12-11): the factorio tools are approved up front.
             "-c", f'mcp_servers.{SERVER}.default_tools_approval_mode="approve"',
             # every request resends the whole context: compact early (measured 2026-12-11: at
             # ~106k context, 300 calls cost 16M input tokens in 25 minutes)
             "-c", f"model_auto_compact_token_limit={cfg.compact_tokens}"]
    if cfg.effort:
        argv += ["-c", f"model_reasoning_effort={json.dumps(cfg.effort)}"]
    if system_prompt_file:
        argv += ["-c", f"model_instructions_file={json.dumps(str(Path(system_prompt_file).resolve()))}"]
    for f in DISABLED_FEATURES:
        argv += ["--disable", f]
    return argv + ["-"]


def result_text(result) -> tuple[str, bool]:
    """The text of an mcp_tool_call item's result (MCP CallToolResult as JSON) and is_error."""
    if not isinstance(result, dict):
        return (json.dumps(result) if result is not None else ""), False
    parts = []
    for c in result.get("content") or []:
        if isinstance(c, dict):
            parts.append(c.get("text") if c.get("type") == "text" else json.dumps(c))
    if not parts and result.get("structured_content") is not None:
        parts.append(json.dumps(result["structured_content"]))
    return "\n".join(p for p in parts if p), bool(result.get("is_error") or result.get("isError"))


class Translator:
    """Codex JSONL events -> stream-json events (emit)."""

    def __init__(self, session: str | None, tools: list[str], model: str):
        self.session, self.tools, self.model = session, tools, model
        self.started: set[str] = set()
        self.final = ""
        self.usage: dict = {}
        self.error: str | None = None
        self.turn = 0
        self.inited = False

    def _assistant(self, blocks: list[dict]) -> None:
        self.turn += 1
        emit({"type": "assistant", "session_id": self.session, "message": {
            "id": f"msg-{self.session}-{self.turn}", "content": blocks,
            "usage": {"input_tokens": 0, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0, "output_tokens": 0}}})

    def _init(self) -> None:
        if self.inited:
            return
        self.inited = True
        emit({"type": "system", "subtype": "init", "session_id": self.session, "model": self.model,
              "claude_code_version": "codexplayer", "tools": self.tools,
              "mcp_servers": [{"name": SERVER, "status": "connected"}], "skills": [],
              "slash_commands": [], "plugins": [], "agents": [], "memory_paths": {},
              "additional_directories": [], "output_style": "default"})

    def _tool_use(self, item: dict) -> None:
        iid = str(item.get("id"))
        if iid in self.started:
            return
        self.started.add(iid)
        if item.get("type") == "mcp_tool_call" and item.get("server") == SERVER:
            name = TOOL_PREFIX + str(item.get("tool"))
            block = {"type": "tool_use", "id": iid, "name": name,
                     "input": item.get("arguments") if isinstance(item.get("arguments"), dict) else {}}
        else:
            name = (f"codex:mcp:{item.get('server')}:{item.get('tool')}"
                    if item.get("type") == "mcp_tool_call" else f"codex:{item.get('type')}")
            log(f"non-factorio item: {name}")
            block = {"type": "tool_use", "id": iid, "name": name, "input": {}}
        self._assistant([block])

    def feed(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "thread.started":
            self.session = self.session or str(ev.get("thread_id"))
            self._init()
            return
        self._init()
        if t in ("item.started", "item.updated", "item.completed"):
            item = ev.get("item") or {}
            kind = item.get("type")
            if kind in ("reasoning", "todo_list"):
                return
            if kind == "agent_message":
                if t == "item.completed":
                    text = str(item.get("text") or "")
                    self.final = text
                    if text:
                        self._assistant([{"type": "text", "text": text}])
                return
            if kind == "error":
                log("codex item error")
                return
            self._tool_use(item)
            if t == "item.completed":
                if kind == "mcp_tool_call":
                    out, is_error = result_text(item.get("result"))
                    err = item.get("error")
                    if err:
                        out = out or (err.get("message") if isinstance(err, dict) else str(err))
                        is_error = True
                    is_error = is_error or item.get("status") == "failed"
                else:
                    out, is_error = json.dumps({k: v for k, v in item.items()
                                                if k in ("status", "exit_code")}), True
                emit({"type": "user", "session_id": self.session, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": str(item.get("id")), "content": out,
                     "is_error": is_error}]}})
        elif t == "turn.completed":
            self.usage = ev.get("usage") or {}
        elif t in ("turn.failed", "error"):
            e = ev.get("error") if t == "turn.failed" else ev
            self.error = (e.get("message") if isinstance(e, dict) else None) or json.dumps(e)[:500]


async def list_tools(url: str) -> list[str]:
    from mcp import Client
    async with Client(url) as client:
        return [TOOL_PREFIX + t.name for t in (await client.list_tools()).tools]


async def play(ns: argparse.Namespace, cfg: Config) -> int:
    url = json.loads(Path(ns.mcp_config).read_text(encoding="utf-8"))["mcpServers"][SERVER]["url"]
    tools = sorted(await list_tools(url))
    tr = Translator(ns.resume, tools, cfg.model)
    with tempfile.TemporaryDirectory(prefix="codexplayer-") as work:
        proc = await asyncio.create_subprocess_exec(
            *codex_argv(cfg, url, ns.system_prompt_file, ns.resume), cwd=work,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=None,
            limit=64 * 1024 * 1024)
        proc.stdin.write((ns.prompt or "").encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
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
    usage = {"input_tokens": int(tr.usage.get("input_tokens") or 0),
             "cache_read_input_tokens": int(tr.usage.get("cached_input_tokens") or 0),
             "output_tokens": int(tr.usage.get("output_tokens") or 0)
             + int(tr.usage.get("reasoning_output_tokens") or 0)}
    if tr.error or code != 0:
        emit({"type": "result", "subtype": "error", "is_error": True,
              "result": tr.error or f"codex exited with code {code}", "session_id": tr.session,
              "usage": usage})
        return 1
    emit({"type": "result", "subtype": "success", "is_error": False, "result": tr.final,
          "session_id": tr.session, "num_turns": tr.turn, "usage": usage})
    return 0


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    if getattr(ns, "version", False):
        print("codexplayer (Codex CLI)")
        return 0
    if not ns.mcp_config:
        log("--mcp-config is required")
        return 2
    try:
        return asyncio.run(play(ns, Config()))
    except (OSError, KeyError, ValueError) as e:
        log(f"codexplayer failed: {type(e).__name__}")
        emit({"type": "result", "subtype": "error", "is_error": True, "result": str(e)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
