"""The game player through Google's Gemini CLI (AUTOPILOT_PLAYER=gemini): a drop-in for `claude -p`.

The daemon launches `python -m autopilot.geminiplayer` with the argv it gives Claude Code
(launcher.claude_argv). This reads -p, --mcp-config, --system-prompt-file and --resume, runs
`gemini --output-format stream-json` headless with the companion's MCP server as its only tool
source, and turns the CLI's JSONL events into the stream-json events the daemon reads.

What it relies on (Gemini CLI docs, github.com/google-gemini/gemini-cli, main of 2026-12-16,
CLI 0.76 nightly; the event shapes from its source where the docs only name them):
- Headless mode: the CLI runs headless when stdin is not a terminal; the prompt is piped on
  stdin. `--output-format stream-json` gives JSONL events init / message / tool_use /
  tool_result / error / result; exit codes 0 success, 1 error or API failure, 42 input error,
  53 turn limit (docs/cli/headless.md). Field names (packages/core/src/output/types.ts):
  init {session_id, model}; message {role, content, delta}; tool_use {tool_name, tool_id,
  parameters}; tool_result {tool_id, status, output, error{type,message}}; error {severity,
  message}; result {status, error{type,message}, stats{total_tokens, input_tokens (the prompt,
  cached included), output_tokens, cached, input (not cached), tool_calls, models}}.
- Settings: a system settings file named by GEMINI_CLI_SYSTEM_SETTINGS_PATH overrides the user's
  and the project's settings (docs/reference/configuration.md, "Settings files" precedence). Ours,
  written per session: `mcpServers.factorio` with `httpUrl` (streamable HTTP), `trust: true` (its
  calls need no confirmation; headless mode denies calls that would ask) and `timeout` in ms
  (docs/tools/mcp-server.md); `mcp.allowed: ["factorio"]` plus `--allowed-mcp-server-names
  factorio` (docs/cli/cli-reference.md); `tools.core: []` (the built-in tools allowlist, empty:
  no shell, files, web, memory); `tools.discoveryCommand: ""`, `skills.enabled`,
  `hooksConfig.enabled`, `experimental.enableAgents` false (no skills, hooks or sub-agents);
  `context.fileName` a name no file has (no GEMINI.md context); `model.compressionThreshold`
  (the CLI compresses its context at this fraction of the model's window: every request resends
  the whole context, so this sets the cost per call); `model.disableLoopDetection` (a game loop
  repeats calls: wait, observe); auto-update, usage statistics and telemetry off. `-e none`
  loads no extensions (docs/reference/configuration.md).
- The system prompt replaces the CLI's own: GEMINI_SYSTEM_MD=<file> (docs/cli/system-prompt.md).
- Folder trust: MCP servers start only in a trusted folder; GEMINI_CLI_TRUST_WORKSPACE=true
  trusts the session's working folder (docs/cli/trusted-folders.md).
- Model: `-m <id>` (docs/cli/cli-reference.md; ids in docs/reference/configuration.md
  modelConfigs). The CLI may switch to a fallback model on a quota error.
- Resume: `--resume <session id>` (with a prompt: `gemini -r "<session-id>" "query"`); sessions
  are kept per project, i.e. per working folder (docs/cli/session-management.md), so every
  session runs in one fixed working folder (AUTOPILOT_GEMINI_WORKDIR) that stays empty.
- Auth is the user's own Gemini CLI login (`gemini` once, "Sign in with Google", or
  GEMINI_API_KEY / Vertex AI env; docs/get-started/authentication.mdx).
- Quota: an exhausted quota ends the run with a `result` event of status "error" (error type
  TerminalQuotaError, "You have exhausted your daily quota on this model.") and exit code 1:
  reported as an error result, so the daemon suspends the run for a later resume.

A tool_use that is not one of the factorio server's (`mcp_factorio_<tool>`) is still reported,
as `gemini:<name>`, so the timeline and the isolation check see it.

The CLI keeps and compresses its own context, so the usage on assistant events is 0 and the
daemon's handoff never fires; the session's usage goes on the result event (input: not cached;
cache read: cached; output: everything else of total_tokens, thinking included).

Settings (environment): AUTOPILOT_GEMINI_BIN (gemini), AUTOPILOT_GEMINI_MODEL (gemini-3.8-flash),
AUTOPILOT_GEMINI_TOOL_TIMEOUT_S (900: a game action can run for minutes),
AUTOPILOT_GEMINI_COMPRESS (0.06 of the model's context window, about 60k tokens of 1M),
AUTOPILOT_GEMINI_WORKDIR (the fixed working folder; default <tmp>/autopilot-geminiplayer).
Message text is never logged: stderr gets only status lines and the CLI's own stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from autopilot.localplayer import TOOL_PREFIX, emit, parse_args

SERVER = "factorio"
GEMINI_PREFIX = f"mcp_{SERVER}_"  # how the CLI names an MCP server's tools
NO_CONTEXT_FILE = "AUTOPILOT-NO-CONTEXT-FILE.md"  # context.fileName: no GEMINI.md is loaded
DEFAULT_MODEL = "gemini-3.8-flash"


def log(msg: str) -> None:
    print(f"geminiplayer: {msg}", file=sys.stderr, flush=True)


class Config:
    def __init__(self) -> None:
        env = os.environ
        self.bin = env.get("AUTOPILOT_GEMINI_BIN") or "gemini"
        self.model = env.get("AUTOPILOT_GEMINI_MODEL") or DEFAULT_MODEL
        self.tool_timeout_s = float(env.get("AUTOPILOT_GEMINI_TOOL_TIMEOUT_S") or 900)
        self.compress = float(env.get("AUTOPILOT_GEMINI_COMPRESS") or 0.06)
        self.workdir = Path(env.get("AUTOPILOT_GEMINI_WORKDIR")
                            or Path(tempfile.gettempdir()) / "autopilot-geminiplayer")


def settings(cfg: Config, url: str) -> dict:
    """The per-session system settings: only the factorio MCP server, no built-in tools."""
    return {
        "mcpServers": {SERVER: {"httpUrl": url, "trust": True,
                                "timeout": int(cfg.tool_timeout_s * 1000)}},
        "mcp": {"allowed": [SERVER]},
        "tools": {"core": [], "discoveryCommand": ""},
        "skills": {"enabled": False},
        "hooksConfig": {"enabled": False},
        "experimental": {"enableAgents": False},
        "context": {"fileName": NO_CONTEXT_FILE},
        "model": {"compressionThreshold": cfg.compress, "disableLoopDetection": True},
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False},
    }


def gemini_argv(cfg: Config, resume: str | None) -> list[str]:
    """`gemini` headless (the prompt comes on stdin) with only the factorio MCP server."""
    argv = [cfg.bin, "--output-format", "stream-json", "-m", cfg.model,
            "--allowed-mcp-server-names", SERVER, "-e", "none"]
    if resume:
        argv += ["--resume", resume]
    return argv


def gemini_env(settings_path: Path, system_prompt_file: str | None,
               base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"] = str(settings_path)
    env["GEMINI_CLI_TRUST_WORKSPACE"] = "true"
    env["GEMINI_SYSTEM_MD"] = str(Path(system_prompt_file).resolve()) if system_prompt_file else "0"
    return env


class Translator:
    """Gemini CLI stream-json events -> the daemon's stream-json events (emit)."""

    def __init__(self, session: str | None, tools: list[str], model: str):
        self.session, self.tools, self.model = session, tools, model
        self.text = ""      # assistant text since the last tool call
        self.final = ""
        self.stats: dict = {}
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
              "claude_code_version": "geminiplayer", "tools": self.tools,
              "mcp_servers": [{"name": SERVER, "status": "connected"}], "skills": [],
              "slash_commands": [], "plugins": [], "agents": [], "memory_paths": {},
              "additional_directories": [], "output_style": "default"})

    def _flush_text(self) -> None:
        if self.text.strip():
            self.final = self.text
            self._assistant([{"type": "text", "text": self.text}])
        self.text = ""

    def feed(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "init":
            self.session = self.session or (str(ev["session_id"]) if ev.get("session_id") else None)
            self._init()
            return
        self._init()
        if t == "message":
            if ev.get("role") == "assistant":
                self.text += str(ev.get("content") or "")
        elif t == "tool_use":
            self._flush_text()
            name = str(ev.get("tool_name") or "")
            params = ev.get("parameters")
            if name.startswith(GEMINI_PREFIX):
                name = TOOL_PREFIX + name[len(GEMINI_PREFIX):]
            else:
                log(f"non-factorio tool: {name}")
                name, params = f"gemini:{name}", {}
            self._assistant([{"type": "tool_use", "id": str(ev.get("tool_id")), "name": name,
                              "input": params if isinstance(params, dict) else {}}])
        elif t == "tool_result":
            err = ev.get("error")
            out = ev.get("output")
            if out is None and isinstance(err, dict):
                out = err.get("message")
            emit({"type": "user", "session_id": self.session, "message": {"content": [
                {"type": "tool_result", "tool_use_id": str(ev.get("tool_id")),
                 "content": "" if out is None else str(out),
                 "is_error": ev.get("status") == "error" or bool(err)}]}})
        elif t == "error":
            log(f"{ev.get('severity') or 'error'} event")
        elif t == "result":
            self._flush_text()
            if isinstance(ev.get("stats"), dict):
                self.stats = ev["stats"]
            if ev.get("status") == "error":
                e = ev.get("error") if isinstance(ev.get("error"), dict) else {}
                kind, msg = e.get("type"), e.get("message") or "the Gemini CLI reported an error"
                self.error = (f"{kind}: {msg}" if kind else str(msg))[:500]

    def usage(self) -> dict:
        s = self.stats
        prompt = int(s.get("input_tokens") or 0)
        cached = int(s.get("cached") or 0)
        fresh = int(s.get("input") if s.get("input") is not None else max(0, prompt - cached))
        out = max(int(s.get("output_tokens") or 0), int(s.get("total_tokens") or 0) - prompt)
        return {"input_tokens": fresh, "cache_read_input_tokens": cached, "output_tokens": out}


async def list_tools(url: str) -> list[str]:
    from mcp import Client
    async with Client(url) as client:
        return [TOOL_PREFIX + t.name for t in (await client.list_tools()).tools]


async def play(ns: argparse.Namespace, cfg: Config) -> int:
    url = json.loads(Path(ns.mcp_config).read_text(encoding="utf-8"))["mcpServers"][SERVER]["url"]
    tools = sorted(await list_tools(url))
    tr = Translator(ns.resume, tools, cfg.model)
    cfg.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="geminiplayer-") as tmp:
        settings_path = Path(tmp) / "settings.json"
        settings_path.write_text(json.dumps(settings(cfg, url), indent=1), encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            *gemini_argv(cfg, ns.resume), cwd=cfg.workdir,
            env=gemini_env(settings_path, ns.system_prompt_file),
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
    tr._init()
    usage = tr.usage()
    if tr.error or code != 0:
        emit({"type": "result", "subtype": "error", "is_error": True,
              "result": tr.error or f"gemini exited with code {code}", "session_id": tr.session,
              "usage": usage})
        return 1
    emit({"type": "result", "subtype": "success", "is_error": False, "result": tr.final,
          "session_id": tr.session, "num_turns": tr.turn, "usage": usage})
    return 0


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    if getattr(ns, "version", False):
        print("geminiplayer (Gemini CLI)")
        return 0
    if not ns.mcp_config:
        log("--mcp-config is required")
        return 2
    try:
        return asyncio.run(play(ns, Config()))
    except (OSError, KeyError, ValueError) as e:
        log(f"geminiplayer failed: {type(e).__name__}")
        emit({"type": "result", "subtype": "error", "is_error": True, "result": str(e)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
