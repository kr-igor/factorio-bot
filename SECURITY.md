# Security and Privacy

## Local Threat Model

- **RCON interface:** The companion communicates with Factorio over RCON bound to
  `127.0.0.1:27015` (loopback only) authenticated by a random password stored in
  `~/.local/share/claude-autopilot/rcon-password` (`chmod 600`), or `FACTORIO_RCON_PASSWORD`.
- **Isolated headless CLI sessions:** Player CLI subprocesses (`claude`, `codex`, `agy`) are
  started in an isolated workspace with only the Factorio MCP tools enabled (`launcher.py`
  verifies the init event has no user config, memory, skills, or extra shell/file/web tools).
- **`plan_script` sandboxing:** User-supplied or model-generated layout scripts execute inside a
  macOS `sandbox-exec` profile with read-only access to the companion and no network or filesystem
  writes. Off macOS, `plan_script` reports itself unavailable (`script_unavailable`).

## Privacy in Run Artifacts

- Run directories (`~/.local/share/claude-autopilot/runs/<run>/`) are created with mode `700`.
- `transcript.jsonl` (and `transcript-*.jsonl`) are raw CLI streams and **may contain account
  identifiers such as your email address**. Do **not** attach transcript files to public bug
  reports or pull requests.
- `setup.json`, `usage.json`, and `timeline.jsonl` record tool names, arguments, numeric stats,
  and action reasons without raw LLM message text. Review them for anything you consider private
  before sharing.

## Reporting a Vulnerability

Please report security issues privately through GitHub's **Report a vulnerability** button
(Security → Advisories) rather than opening a public issue.
