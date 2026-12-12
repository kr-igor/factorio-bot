"""Context-cost helpers: `uv run pytest tests/test_context_cost.py -s` prints the tables.

Token estimates are chars / 4. Tool list: as MCP tools/list returns it (name, description,
inputSchema as JSON). Results: what the fake game returns for typical calls.
"""
from __future__ import annotations

import json

from autopilot import launcher

CALLS = {
    "observe_self": {}, "scan": {"radius": 30}, "research": {},
    "area_status": {"x": 0, "y": 0, "radius": 30},
    "wait": {"ticks": 60, "why": "w"}, "walk_to": {"x": 3, "y": 3, "why": "w"},
    "build_plan": {}, "notes_read": {},
}


def size(v) -> int:
    return len(json.dumps(v, separators=(",", ":"), ensure_ascii=False))


def tokens(chars: int) -> int:
    return chars // 4


def list_report(tool_list) -> tuple[int, list[tuple[str, int]]]:
    rows = []
    for t in tool_list:
        s = json.dumps({"name": t.name, "description": t.description or "",
                        "inputSchema": t.input_schema}, separators=(",", ":"))
        rows.append((t.name, tokens(len(s))))
    return sum(n for _, n in rows), sorted(rows, key=lambda r: -r[1])


def prompt_tokens() -> int:
    return tokens(len(launcher.system_prompt_template()))


async def result_sizes(tools) -> dict[str, int]:
    out = {}
    for name, args in CALLS.items():
        try:
            r = await tools.raw(name, args)
            out[name] = len(r.content[0].text)
        except Exception:  # noqa: BLE001
            out[name] = -1
    return out
