"""Two tiers of tool descriptions, to keep the player's fixed context small.

Every MCP client gets the same list (no client's tool search is relied on):
- core tools: the full parameter names, types and required list; descriptions cut to their
  first sentences (CORE_DESC_MAX characters) and parameter descriptions to their first sentence
  (PARAM_DESC_MAX). The rest is in `tool_help`.
- other tools: a one-line description naming the required parameters, and the schema
  {"type": "object"} (extra properties allowed). The handlers still validate fully; a bad call
  returns the full usage.
- `tool_help {name}` returns any tool's full description and schema (full_help).

The tier table is CORE_TOOLS; everything else is the second tier.
"""
from __future__ import annotations

import re
from typing import Any

# The most used tools of a run (walking, mining, crafting, building, research, reading the
# factory, the notebook). localplayer's AUTOPILOT_LOCAL_TOOLS=core offers the same set.
CORE_TOOLS = (
    "observe_self", "where", "scan", "map", "goal", "data", "research", "set_research",
    "production", "spm", "stock", "supply", "bottlenecks", "power", "area_status", "entity", "can_place",
    "finished", "walk_to", "mine", "mine_area", "craft", "craft_cancel", "place", "place_line",
    "build_plan", "insert", "take", "configure", "pickup", "pickup_many", "upgrade", "service", "wait",
    "continue_command", "cancel", "calc_rates", "plan_check", "plan_save", "plan_show",
    "plan_list", "route", "do", "belt_line", "delegate", "specialist", "look", "notes_read", "notes_write", "decide", "lesson")
ALWAYS_LISTED = ("tool_help",)

CORE_DESC_MAX = 260
PARAM_DESC_MAX = 130
ONE_LINE_MAX = 120
MINIMAL_SCHEMA = {"type": "object"}

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`\"(])")


def first_sentences(text: str, limit: int) -> str:
    """The leading sentences of `text` that fit in `limit` characters (at least the first, cut
    at a word boundary when it alone is longer)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    out = ""
    for s in _SENTENCE_END.split(text):
        if out and len(out) + 1 + len(s) > limit:
            break
        out = f"{out} {s}".strip()
        if len(out) >= limit:
            break
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0].rstrip(",;:") + " ..."
    return out


def one_liner(name: str, description: str, schema: dict) -> str:
    first = first_sentences(description, ONE_LINE_MAX)
    required = [r for r in schema.get("required", []) if r != "why"]
    return f"{first} [{', '.join(required)}]" if required else first


def trim_params(schema: Any) -> Any:
    """A schema with each parameter description cut to its first sentence."""
    if isinstance(schema, list):
        return [trim_params(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k == "description" and isinstance(v, str):
            out[k] = first_sentences(v, PARAM_DESC_MAX)
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: trim_params(pv) for pk, pv in v.items()}
        else:
            out[k] = trim_params(v)
    return out


def tier_of(name: str) -> str:
    return "core" if name in CORE_TOOLS or name in ALWAYS_LISTED else "other"


def listed(name: str, description: str, schema: dict) -> tuple[str, dict]:
    """(description, schema) as tools/list publishes the tool."""
    if tier_of(name) == "core":
        return first_sentences(description, CORE_DESC_MAX), trim_params(schema)
    return one_liner(name, description, schema), dict(MINIMAL_SCHEMA)


def full_help(name: str, description: str, schema: dict) -> dict:
    return {"status": "ok", "name": name, "tier": tier_of(name), "description": description,
            "schema": schema}
