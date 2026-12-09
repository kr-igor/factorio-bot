"""The player's rule "No templates": nothing Claude reads from us tells it where to put things.

Scanned: the system prompt (prompts/system.md), the first and resume prompts, the MCP server's
INSTRUCTIONS, every tool's description and parameter descriptions as Claude Code lists them, and
plankit (the helper library a layout script imports): its module docstring, every public
docstring, and the reference text Claude reads (plan_script Task 3).
Fails on coordinate pairs, relative placements ("x + 2"), blueprint strings and a few words. These
are patterns, not prose judgement: a placement recipe written in words ("put the furnace in front
of the drill") is the reviewer's to catch (plan, Review Focus).

ALLOWED names each permitted exception (source, the exact matched text) with its reason; an entry
that no longer matches anything fails too, so the list can't go stale.
"""
import ast
import re

import pytest

from autopilot import launcher
from autopilot.planning import script
from autopilot.tools import INSTRUCTIONS

PATTERNS = {
    "coordinate pair": re.compile(r"\(\s*-?\d+(\.\d+)?\s*,\s*-?\d+"),
    "relative placement": re.compile(r"[xy]\s*[+-]\s*\d"),
    "blueprint string": re.compile(r"0eN"),
    "word": re.compile(r"template|layout:|blueprint string", re.IGNORECASE),
}

# (source, matched text) -> why it is allowed. Sources: "system.md", "first_prompt",
# "resume_prompt", "INSTRUCTIONS", "tool:<name>", "tool:<name>.<param>", "plankit",
# "plankit:<name>", "plankit:reference".
ALLOWED: dict[tuple[str, str], str] = {}


def _texts_from_schema(prefix: str, schema: dict):
    for pname, prop in (schema.get("properties") or {}).items():
        if isinstance(prop, dict) and prop.get("description"):
            yield f"{prefix}.{pname}", prop["description"]


def _plankit_sources() -> list[tuple[str, str]]:
    """plankit's module docstring, each public docstring and its reference text (read with ast:
    the companion never imports plankit)."""
    tree = ast.parse(script.PLANKIT.read_text(encoding="utf-8"))
    out = [("plankit", ast.get_docstring(tree) or "")]
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            out.append((f"plankit:{node.name}", ast.get_docstring(node) or ""))
    out.append(("plankit:reference", script.reference_text()))
    return out


async def _sources(tools) -> list[tuple[str, str]]:
    out = [("system.md", launcher.system_prompt_template()),
           ("first_prompt", launcher.first_prompt("{objective}")),
           ("resume_prompt", launcher.RESUME_PROMPT),
           ("INSTRUCTIONS", INSTRUCTIONS)]
    for t in await tools.list_tools():
        out.append((f"tool:{t.name}", t.description or ""))
        out.extend(_texts_from_schema(f"tool:{t.name}", t.input_schema))
    out.extend(_plankit_sources())
    return out


def _hits(sources: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    hits = []
    for source, text in sources:
        for kind, rx in PATTERNS.items():
            for m in rx.finditer(text):
                hits.append((source, kind, m.group(0)))
    return hits


async def test_nothing_claude_reads_holds_a_placement_template(tools):
    sources = await _sources(tools)
    assert any(s == "system.md" for s, _ in sources) and len(sources) > 40
    bad = [h for h in _hits(sources) if (h[0], h[2]) not in ALLOWED]
    assert not bad, "placement recipes reach Claude (the player's rule: no templates):\n" + \
        "\n".join(f"  {s}: {kind}: {text!r}" for s, kind, text in bad)


def test_plankit_docs_are_scanned_with_no_exception():
    sources = _plankit_sources()
    names = {s for s, _ in sources}
    assert {"plankit", "plankit:reference", "plankit:entity", "plankit:rotate"} <= names
    assert all(text for _, text in sources)
    assert not [k for k in ALLOWED if k[0].startswith("plankit")]
    assert _hits(sources) == []


async def test_every_allowlist_entry_is_still_needed(tools):
    used = {(s, text) for s, _, text in _hits(await _sources(tools))}
    stale = [k for k in ALLOWED if k not in used]
    assert not stale, f"allowlist entries that match nothing any more: {stale}"


@pytest.mark.parametrize("text,kind", [
    ("drill (x, y) facing north feeds a furnace at (x, y - 2)", "relative placement"),
    ("put it at (12, -3)", "coordinate pair"),
    ("at ( -4.5 , 7 )", "coordinate pair"),
    ("Two drills at x+2", "relative placement"),
    ("0eNqVkt1qwzAMhd9F1y4k", "blueprint string"),
    ("the smelting Template", "word"),
    ("layout: two rows", "word"),
    ("paste this blueprint string", "word"),
])
def test_patterns_catch_the_old_recipes(text, kind):
    assert any(k == kind for _, k, _ in _hits([("t", text)]))


@pytest.mark.parametrize("text", [
    "Walk to (x, y) at walking speed",
    "a slot holds one stack (50 ore)",
    "gear 0.5 s, burner-mining-drill 2 s",
    "drop_offset for each direction, relative to the entity's centre",
])
def test_patterns_leave_facts_alone(text):
    assert _hits([("t", text)]) == []
