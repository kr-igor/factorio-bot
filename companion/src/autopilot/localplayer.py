"""An own agent loop for open-weights models: a drop-in for the `claude -p` subprocess.

`python -m autopilot.localplayer <the argv the launcher builds>` connects to the companion's MCP
server (the --mcp-config file), turns its tools into OpenAI function schemas and plays against
an OpenAI-compatible server (`mlx_lm.server`; POST {base}/chat/completions with tool calling)
until the model replies without tool calls. It prints the same stream-json events as Claude Code
on stdout, so daemon.py and launcher.py read it unchanged:

- `system`/`init`: session_id, model, tools (mcp__factorio__*), mcp_servers, and the fields the
  isolation check reads, all empty (this player has no skills, plugins, memory or built-in tools);
- `assistant`: one per model reply, message id, content blocks (text, tool_use), and `usage`
  (input_tokens = the server's usage.prompt_tokens, the real context size; output_tokens =
  completion_tokens; cache fields 0), which the daemon sums as the context for the handoff;
- `user`: tool_result events for each executed call;
- `result`: subtype success/error, is_error, result (the final text or the error), session_id.

Exit codes: 0 after a final reply, 1 when the model server fails after the retries (the message
in the result event), 2 for bad arguments or an MCP server that cannot be reached.

Argv: the launcher's subset is accepted: -p <prompt>, --system-prompt-file, --mcp-config,
--resume <session>, --output-format; every other Claude-only flag (--tools, --allowedTools,
--effort, --autocompact, --model, ...) is ignored; the model is AUTOPILOT_LOCAL_MODEL.

Sessions: the messages are kept as JSON in `<run dir>/localplayer/<session id>.json` (the run dir
is the MCP config's folder), written after each completed turn. `--resume <id>` loads them and
appends the prompt as a new user message; no --resume starts clean (a handoff).

Context: the real size comes from the server's prompt_tokens. Before each request the history is
estimated (characters per token, calibrated from the last prompt_tokens, 3.5 at the start); when
the estimate passes AUTOPILOT_LOCAL_CONTEXT tokens, the contents of the oldest tool results are
replaced by a short placeholder, oldest first, until the estimate is 20 % under the budget (so
the trimmed prefix then stays stable for a while). The system prompt, the first user message and
the last KEEP_TURNS assistant turns with their tool results are never trimmed. Trimmed history is
stored trimmed. Reported usage is honest: the handoff threshold (AUTOPILOT_HANDOFF_TOKENS) only
fires if it is below what the trimmed context reaches, so with the default budget of 60000 a
local trial should set AUTOPILOT_HANDOFF_TOKENS to about 50000, or raise the budget.

Settings (environment): AUTOPILOT_LOCAL_BASE_URL (http://127.0.0.1:8090/v1),
AUTOPILOT_LOCAL_MODEL (default), AUTOPILOT_LOCAL_CONTEXT (60000), AUTOPILOT_LOCAL_MAX_TOKENS
(4096, the cap on output per turn), AUTOPILOT_LOCAL_TIMEOUT_S (900 per request),
AUTOPILOT_LOCAL_RETRIES (4 retries after the first try), AUTOPILOT_LOCAL_RETRY_S (1.0: first
backoff, doubling), AUTOPILOT_LOCAL_TEMPERATURE (unset: the server's), AUTOPILOT_LOCAL_API_KEY
(unset), AUTOPILOT_LOCAL_TOOLS (all: every tool the server lists; core: CORE_TOOLS; or a comma
list, where the word core adds CORE_TOOLS, e.g. "core,trains,network"). Message text is never
logged: stderr gets only status lines.

Repeat breaker (RepeatGuard): weaker models repeat a call that keeps failing, or the same call
over and over. When a tool fails for the same reason REPEAT_LIMIT times within the last
REPEAT_WINDOW calls, or the same call with the same arguments (why aside) comes REPEAT_LIMIT
times within that window, the tool result gets a factual note saying so. The call itself still
runs and its result is unchanged.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

TOOL_PREFIX = "mcp__factorio__"
KEEP_TURNS = 6            # assistant turns (with their tool results) never trimmed
TRIM_TARGET = 0.8         # trimmed down to this share of the budget
DEFAULT_CPT = 3.5         # characters per token before the first usage report
PLACEHOLDER = "[older tool result removed to save context: {n} characters]"
SESSION_DIR = "localplayer"
DEFAULT_BASE_URL = "http://127.0.0.1:8090/v1"
REPEAT_WINDOW = 10        # calls looked back over by RepeatGuard
REPEAT_LIMIT = 3          # the same failure / the same call this often in the window -> a note
# AUTOPILOT_LOCAL_TOOLS=core: the tools of walking, mining, crafting, building, research and
# reading the factory; the rest (scripts, plan geometry, trains, robots, building settings,
# equipment, wiki) are added by name.
CORE_TOOLS = (
    "observe_self", "where", "scan", "map", "goal", "data", "research", "set_research",
    "production", "supply", "bottlenecks", "power", "area_status", "entity", "can_place",
    "finished", "walk_to", "mine", "mine_area", "craft", "craft_cancel", "place", "place_line",
    "build_plan", "insert", "take", "configure", "pickup", "pickup_many", "service", "wait",
    "continue_command", "cancel", "calc_rates", "plan_check", "plan_save", "plan_show",
    "plan_list", "route", "notes_read", "notes_write", "decide", "lesson")


class ModelServerError(Exception):
    pass


def log(msg: str) -> None:
    print(f"localplayer: {msg}", file=sys.stderr, flush=True)


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def _env_num(name: str, default: float, cast=float):
    try:
        return cast(os.environ.get(name, default))
    except ValueError:
        return cast(default)


class Config:
    def __init__(self) -> None:
        env = os.environ
        self.base_url = (env.get("AUTOPILOT_LOCAL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.model = env.get("AUTOPILOT_LOCAL_MODEL") or "default"
        self.context = _env_num("AUTOPILOT_LOCAL_CONTEXT", 60_000, int)
        self.max_tokens = _env_num("AUTOPILOT_LOCAL_MAX_TOKENS", 4096, int)
        self.timeout_s = _env_num("AUTOPILOT_LOCAL_TIMEOUT_S", 900.0)
        self.retries = _env_num("AUTOPILOT_LOCAL_RETRIES", 4, int)
        self.retry_s = _env_num("AUTOPILOT_LOCAL_RETRY_S", 1.0)
        temp = env.get("AUTOPILOT_LOCAL_TEMPERATURE")
        self.temperature = float(temp) if temp else None
        self.api_key = env.get("AUTOPILOT_LOCAL_API_KEY") or None
        self.tools = (env.get("AUTOPILOT_LOCAL_TOOLS") or "all").strip()


# ------------------------------------------------------------------ pure helpers

def openai_tools(mcp_tools: list[Any]) -> list[dict]:
    """OpenAI function schemas from the MCP client's tools."""
    out = []
    for t in mcp_tools:
        schema = getattr(t, "input_schema", None) or {"type": "object", "properties": {}}
        out.append({"type": "function", "function": {
            "name": t.name, "description": t.description or "", "parameters": schema}})
    return out


def tool_names(spec: str, available: set[str]) -> set[str]:
    """The tools offered to the model: AUTOPILOT_LOCAL_TOOLS (all / core / a comma list where
    core expands to CORE_TOOLS), kept to what the server lists."""
    words = [w.strip() for w in (spec or "all").split(",") if w.strip()]
    if not words or "all" in words:
        return set(available)
    out: set[str] = set()
    for w in words:
        out |= set(CORE_TOOLS) if w == "core" else {w}
    return out & available


def tools_note(offered: set[str], available: set[str]) -> str:
    """Appended to the system prompt when only some tools are offered."""
    if offered == available:
        return ""
    return ("\n\n## Tools in this session\n\nThis session offers only these tools: "
            + ", ".join(sorted(offered))
            + ". Other tools this prompt names are not available here.\n")


def failure_key(text: str, is_error: bool) -> str | None:
    """What a failed call failed on (status and reason or error), or None for a success."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        status = data.get("status")
        if status in ("error", "blocked") or data.get("ok") is False:
            why = data.get("reason") or data.get("error") or data.get("detail") or ""
            return f"{status or 'error'}: {str(why)[:100]}"
        return None
    return f"error: {text[:100]}" if is_error else None


class RepeatGuard:
    """Notes repeated failures and repeated identical calls (module docstring)."""

    def __init__(self, window: int = REPEAT_WINDOW, limit: int = REPEAT_LIMIT):
        self.window, self.limit = window, limit
        self.recent: list[tuple[str, str, str | None]] = []   # (tool, call key, failure key)

    def note(self, name: str, args: dict | None, text: str, is_error: bool) -> str | None:
        call = json.dumps({k: v for k, v in (args or {}).items() if k != "why"}, sort_keys=True,
                          default=str)
        fail = failure_key(text, is_error)
        self.recent = (self.recent + [(name, call, fail)])[-self.window:]
        if fail is not None:
            n = sum(1 for t, _, f in self.recent if t == name and f == fail)
            if n >= self.limit:
                return (f"[repeat] `{name}` has failed {n} times in your last {len(self.recent)} "
                        f"calls with the same result ({fail}). The same call fails the same way: "
                        "read the error, change the arguments, or take another step.")
        n = sum(1 for t, c, _ in self.recent if t == name and c == call)
        if n >= self.limit:
            return (f"[repeat] You made this same `{name}` call, with the same arguments, {n} "
                    f"times in your last {len(self.recent)} calls. Check `goal` and whether "
                    "repeating it moves you toward the objective.")
        return None


def parse_arguments(raw: Any) -> tuple[dict | None, str | None]:
    """(arguments, None) or (None, error text for the model)."""
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    try:
        args = json.loads(raw)
    except (ValueError, TypeError) as e:
        return None, (f"tool call rejected: the arguments are not valid JSON ({e}). "
                      "Send one JSON object with the tool's parameters.")
    if not isinstance(args, dict):
        return None, "tool call rejected: the arguments must be a JSON object."
    return args, None


def strip_thinking(text: str) -> str:
    return re.sub(r"<think>.*?</think>\s*", "", text or "", flags=re.S).strip()


def message_chars(m: dict) -> int:
    n = len(m.get("content") or "")
    for c in m.get("tool_calls") or []:
        n += len(json.dumps(c.get("function", {}), ensure_ascii=False))
    return n + 8


def history_chars(messages: list[dict]) -> int:
    return sum(message_chars(m) for m in messages)


def trim_history(messages: list[dict], budget_tokens: int, cpt: float) -> int:
    """Replace the oldest tool results' content by a placeholder until the estimated size is
    under TRIM_TARGET of the budget; returns how many were trimmed. messages[0] is the system
    prompt, messages[1] the first user message; the last KEEP_TURNS assistant turns stay."""
    if budget_tokens <= 0 or history_chars(messages) / cpt <= budget_tokens:
        return 0
    assistants = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    protect_from = assistants[-KEEP_TURNS] if len(assistants) >= KEEP_TURNS else 0
    target = budget_tokens * TRIM_TARGET * cpt
    total = history_chars(messages)
    trimmed = 0
    for i in range(2, protect_from):
        m = messages[i]
        if m.get("role") != "tool":
            continue
        c = m.get("content") or ""
        ph = PLACEHOLDER.format(n=len(c))
        if c.startswith("[older tool result removed") or len(ph) >= len(c):
            continue
        total -= len(c) - len(ph)
        m["content"] = ph
        trimmed += 1
        if total <= target:
            break
    return trimmed


def repair_history(messages: list[dict]) -> list[dict]:
    """Drop a trailing assistant turn whose tool calls have no results (an interrupted turn)."""
    out = list(messages)
    while out:
        last = max((i for i, m in enumerate(out) if m.get("role") == "assistant"), default=None)
        if last is None:
            break
        calls = {c.get("id") for c in out[last].get("tool_calls") or []}
        answered = {m.get("tool_call_id") for m in out[last + 1:] if m.get("role") == "tool"}
        if calls <= answered:
            break
        del out[last:]
    return out


# ------------------------------------------------------------------ sessions

class SessionStore:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def path(self, session_id: str) -> Path:
        return self.folder / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', session_id)}.json"

    def load(self, session_id: str) -> list[dict] | None:
        try:
            data = json.loads(self.path(session_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        msgs = data.get("messages") if isinstance(data, dict) else None
        return repair_history(msgs) if isinstance(msgs, list) else None

    def save(self, session_id: str, messages: list[dict]) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        p = self.path(session_id)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8") as f:
            json.dump({"session_id": session_id, "messages": messages}, f, ensure_ascii=False)
        os.replace(tmp, p)


# ------------------------------------------------------------------ the model server

def _post(url: str, body: dict, api_key: str | None, timeout: float) -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


async def chat(cfg: Config, messages: list[dict], tools: list[dict]) -> dict:
    """One chat completion, retried with backoff on connection errors, 429 and 5xx."""
    body: dict = {"model": cfg.model, "messages": messages, "max_tokens": cfg.max_tokens,
                  "stream": False}
    if tools:
        body["tools"], body["tool_choice"] = tools, "auto"
    if cfg.temperature is not None:
        body["temperature"] = cfg.temperature
    url = f"{cfg.base_url}/chat/completions"
    delay, last = cfg.retry_s, "no attempt"
    for attempt in range(cfg.retries + 1):
        retryable = True
        try:
            data = await asyncio.to_thread(_post, url, body, cfg.api_key, cfg.timeout_s)
            if isinstance(data, dict) and data.get("choices"):
                return data
            last = "the reply has no choices"
        except urllib.error.HTTPError as e:
            retryable = e.code == 429 or e.code >= 500
            last = f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}"
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
        log(f"model server error (attempt {attempt + 1}): {last[:120]}")
        if not retryable or attempt >= cfg.retries:
            break
        await asyncio.sleep(delay)
        delay *= 2
    raise ModelServerError(f"model server failed: {last}")


# ------------------------------------------------------------------ the loop

def tool_result_text(result: Any) -> str:
    parts = [c.text for c in (getattr(result, "content", None) or []) if hasattr(c, "text")]
    return "\n".join(parts) if parts else json.dumps(getattr(result, "structured_content", None))


async def play(ns: argparse.Namespace, cfg: Config) -> int:
    from mcp import Client

    system = Path(ns.system_prompt_file).read_text(encoding="utf-8") if ns.system_prompt_file else ""
    mcp_path = Path(ns.mcp_config)
    url = json.loads(mcp_path.read_text(encoding="utf-8"))["mcpServers"]["factorio"]["url"]
    store = SessionStore(mcp_path.parent / SESSION_DIR)
    session = ns.resume or f"local-{uuid.uuid4().hex[:12]}"
    history = (store.load(ns.resume) if ns.resume else None) or []
    if ns.resume and not history:
        log(f"no stored messages for session {ns.resume}; starting it clean")
    history = [m for m in history if m.get("role") != "system"]
    messages: list[dict] = [{"role": "system", "content": system}, *history,
                            {"role": "user", "content": ns.prompt or ""}]

    async with Client(url) as client:
        listed = (await client.list_tools()).tools
        available = {t.name for t in listed}
        names = tool_names(cfg.tools, available)
        mcp_tools = [t for t in listed if t.name in names]
        tools = openai_tools(mcp_tools)
        note = tools_note(names, available)
        if note:
            messages[0]["content"] += note
            log(f"offering {len(names)} of {len(available)} tools")
        guard = RepeatGuard()
        emit({"type": "system", "subtype": "init", "session_id": session, "model": cfg.model,
              "claude_code_version": "localplayer",
              "tools": [TOOL_PREFIX + n for n in sorted(names)],
              "mcp_servers": [{"name": "factorio", "status": "connected"}], "skills": [],
              "slash_commands": [], "plugins": [], "agents": [], "memory_paths": {},
              "additional_directories": [], "output_style": "default"})
        cpt, turn, final, out_tokens = DEFAULT_CPT, 0, "", 0
        while True:
            if trim_history(messages, cfg.context, cpt):
                log("trimmed old tool results")
            sent_chars = history_chars(messages)
            try:
                data = await chat(cfg, messages, tools)
            except ModelServerError as e:
                store.save(session, messages[1:])
                emit({"type": "result", "subtype": "error", "is_error": True, "result": str(e),
                      "session_id": session})
                return 1
            turn += 1
            usage = data.get("usage") or {}
            ptok = int(usage.get("prompt_tokens") or 0)
            ctok = int(usage.get("completion_tokens") or 0)
            if ptok > 0:
                cpt = max(1.0, min(8.0, sent_chars / ptok))
            msg = data["choices"][0].get("message") or {}
            text = strip_thinking(msg.get("content") or "")
            calls = [c for c in msg.get("tool_calls") or [] if isinstance(c, dict)]
            for i, c in enumerate(calls):
                c.setdefault("id", f"call_{turn}_{i}")
                c["type"] = "function"
                fn = c.setdefault("function", {})
                if not isinstance(fn.get("arguments"), str):
                    fn["arguments"] = json.dumps(fn.get("arguments") or {})
            blocks: list[dict] = [{"type": "text", "text": text}] if text else []
            blocks += [{"type": "tool_use", "id": c["id"],
                        "name": TOOL_PREFIX + str(c["function"].get("name"))} for c in calls]
            emit({"type": "assistant", "session_id": session, "message": {
                "id": f"msg-{session}-{turn}", "content": blocks,
                "usage": {"input_tokens": ptok, "cache_read_input_tokens": 0,
                          "cache_creation_input_tokens": 0, "output_tokens": ctok}}})
            out_tokens += ctok
            assistant: dict = {"role": "assistant", "content": text}
            if calls:
                assistant["tool_calls"] = calls
            messages.append(assistant)
            if not calls:
                final = text
                break
            for c in calls:
                name = str(c["function"].get("name") or "")
                name = name[len(TOOL_PREFIX):] if name.startswith(TOOL_PREFIX) else name
                args, err = parse_arguments(c["function"].get("arguments"))
                if err is None and name not in names:
                    err = f"unknown tool {name!r}; the tools are: {', '.join(sorted(names))}"
                if err is None:
                    try:
                        result = await client.call_tool(name, args)
                        out, is_error = tool_result_text(result), bool(result.is_error)
                    except Exception as e:  # noqa: BLE001 - the model sees it, the loop goes on
                        out, is_error = f"tool call failed: {type(e).__name__}: {e}", True
                else:
                    out, is_error = err, True
                repeat = guard.note(name, args, out, is_error)
                if repeat:
                    out = f"{out}\n\n{repeat}"
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
                emit({"type": "user", "session_id": session, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": c["id"], "content": out,
                     "is_error": is_error}]}})
            store.save(session, messages[1:])
        store.save(session, messages[1:])
    emit({"type": "result", "subtype": "success", "is_error": False, "result": final,
          "session_id": session, "num_turns": turn, "usage": {"output_tokens": out_tokens}})
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="autopilot.localplayer", allow_abbrev=False)
    p.add_argument("-p", "--print", dest="prompt")
    p.add_argument("--version", action="store_true")
    p.add_argument("--output-format")
    p.add_argument("--mcp-config")
    p.add_argument("--system-prompt-file")
    p.add_argument("--resume")
    ns, _ignored = p.parse_known_args(argv)  # Claude-only flags (and their values) are ignored
    return ns


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    if ns.version:
        print("1.0 (localplayer)")
        return 0
    if not ns.mcp_config or ns.prompt is None:
        log("needs -p <prompt> and --mcp-config <file>")
        return 2
    try:
        return asyncio.run(play(ns, Config()))
    except Exception as e:  # noqa: BLE001 - MCP unreachable, unreadable files: exit 2 with the cause
        emit({"type": "result", "subtype": "error", "is_error": True,
              "result": f"cannot play: {type(e).__name__}: {e}"[:500], "session_id": ns.resume})
        return 2


if __name__ == "__main__":
    sys.exit(main())
