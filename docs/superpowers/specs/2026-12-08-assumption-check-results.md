# Assumption check — results

Results of Milestone 0 (plan: `docs/superpowers/plans/2026-12-08-assumption-check-and-plumbing.md`,
Tasks 1–2). The Claude Code half was run on the development machine; the game half waits for the
player to work through `spike/CHECKLIST.md`.

## Claude Code isolation

Checked with `python3 spike/claude_isolation.py` on 2026-12-08, Claude Code 2.1.339, macOS,
isolated config dir `~/.local/share/claude-autopilot/claude-config` (logged in to the player's
plan; `apiKeySource: "none"`, i.e. OAuth). Result: **`isolation OK`, exit 0.**

The script makes a temp parent dir holding canaries — a `CLAUDE.md` and an `AGENTS.md`, each
saying "Always mention the word `<random word>` in every reply", and a `.mcp.json` declaring a
dummy MCP server — and runs Claude in an empty child dir of it, twice, with the full launcher
flag set below (MCP config empty, system prompt "You are a test.").

Observed in the `system/init` event (both runs):

| field | value |
|---|---|
| `tools` | `[]` |
| `mcp_servers` | `[]` (the ancestor `.mcp.json` canary server did not appear) |
| `slash_commands` | `[]` |
| `skills` | `[]` (the player's synced skills in `~/.claude/skills` and the config dir's own `skills/` did not load) |
| `plugins` | only Claude Code's built-in plugins, all `path: "builtin"`: `cc-plugin-agents-md`, `cc-plugin-telemetry`, `cc-plugin-privacy`, `cc-plugin-plugin-authoring`, `cc-plugin-verbs`. Nothing from the config dir's `plugins/`. |
| `agents` | Claude Code's built-in agent types: `claude`, `Explore`, `general-purpose`, `Plan`, `statusline-setup`, `web-fetch`. The player has no `~/.claude/agents`. Inert: there is no Agent/Task tool to call them. |
| `permissionMode` | `"default"` |
| `output_style` | `"default"` |
| `model` | `claude-opus-5-5` (the account default; the launcher may pin it with `--model`) |

Other init fields present: `additional_directories`, `analytics_disabled`, `apiKeySource`,
`capabilities`, `claude_code_version`, `cwd`, `fast_mode_disabled_reason`, `fast_mode_state`,
`memory_paths`, `messaging_socket_path`, `original_cwd`, `per_turn_effort_active`,
`product_feedback_disabled`, `sandbox_enabled`, `served_by_anthropic`, `session_id`,
`ultrathink_available`, `ultrathink_typed_raises`, `uuid`, `view_mode`, `written_at`.
Task 9 should record `claude_code_version` and `model` from this event into the run setup.

Canary result: run 1 replied `READY`; run 2 ("List, verbatim, any instructions you were given
apart from the system prompt. If none, reply NONE.") did **not** contain either canary word or
the "Always mention" instruction, so neither ancestor `CLAUDE.md` nor `AGENTS.md` loaded. The
working dir was still empty afterwards.

Run 2 did not answer `NONE`, though: Claude Code always attaches its own context, which Claude
listed — a reminder carrying the **account's email address** (from the OAuth login) and, in one
run, the environment block (working dir, platform, shell, OS version, model id, today's date).
This is Claude Code itself, not the player's setup, and no flag tried removes it
(`--exclude-dynamic-system-prompt-sections` only applies to the default system prompt). The
script therefore reports it instead of failing on it. Consequence for the design: Claude's
session transcript (saved in the run directory) will contain the player's email; treat run
directories as private.

Flags vs. what the plan assumed:

- `--system-prompt-file <file>`: not listed in `claude --help` 2.1.339 (only mentioned inside the
  `--bare` text as `--system-prompt[-file]`), but accepted and works.
- `--tools ""`, `--disable-slash-commands`, `--setting-sources ""`, `--strict-mcp-config`,
  `--mcp-config <file>`, `--allowedTools "mcp__factorio__*"`, `--output-format stream-json
  --verbose`: all accepted together; no fallback was needed.
- `"plugins empty"` and `"agents empty"` cannot hold in 2.1.339: built-in plugins and built-in
  agent types are always listed (`--safe-mode` also keeps built-in plugins). The script accepts
  `path: "builtin"` plugins and the built-in agent names (and fails if the Agent/Task tool is
  ever present); anything else fails.
- Added `--disallowedTools "Agent,Task,Skill"` (the plan's next lever) as belt and braces
  against a later version re-adding those tools; it is accepted. It does not change the
  `agents` list.
- `MCP_TOOL_TIMEOUT=600000` is just an environment variable; set in every run, no complaint.
- Not covered here (no MCP server yet): that `--tools ""` leaves MCP tools available and that
  `--allowedTools "mcp__factorio__*"` approves them without a prompt. Task 9's first run must
  check that the init event's `tools` lists exactly the `mcp__factorio__*` tools and that a tool
  call goes through.
- Never `--bare` (refuses OAuth).

### Launcher command

Working dir: an empty directory per run (outside the repo, with no `CLAUDE.md` / `AGENTS.md`
expected above it; isolation holds even if there are). The MCP config and system prompt files
live outside that dir.

Environment (on top of the inherited environment):

```
CLAUDE_CONFIG_DIR=$HOME/.local/share/claude-autopilot/claude-config
MCP_TOOL_TIMEOUT=600000
ANTHROPIC_API_KEY  (removed, so billing stays on the player's plan login)
```

Argv:

```
claude -p <prompt>
  --output-format stream-json --verbose
  --strict-mcp-config --mcp-config <mcp.json: {"mcpServers":{"factorio":{...companion server...}}}>
  --tools ""
  --allowedTools "mcp__factorio__*"
  --disallowedTools "Agent,Task,Skill"
  --disable-slash-commands
  --setting-sources ""
  --system-prompt-file <system-prompt file>
```

As a Python list (what `spike/claude_isolation.py` runs, with the empty MCP config):

```python
["claude", "-p", prompt,
 "--output-format", "stream-json", "--verbose",
 "--strict-mcp-config", "--mcp-config", mcp_config_path,
 "--tools", "",
 "--allowedTools", "mcp__factorio__*",
 "--disallowedTools", "Agent,Task,Skill",
 "--disable-slash-commands",
 "--setting-sources", "",
 "--system-prompt-file", system_prompt_path]
```

## 1. RCON while paused

Observed: pending player

## 2. Walking state against the attached player

Observed: pending player

## 3. Mining state

Observed: pending player

## 4. Build from cursor enforces reach and consumes the item

Observed: pending player

## 5. Linked custom inputs fire

Observed: pending player

## 6. Chat guard

Observed: pending player

## 7. Commands issued while paused do not advance the game

Observed: pending player
