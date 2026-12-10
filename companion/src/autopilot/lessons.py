"""Rules and lessons: the repo's curated file (read only) and each game's adjustments.

1. `lessons/LESSONS.md` at the repo root: rules and lessons true for every game, one markdown
   list item each. Only the player and the controller edit it, in git. Nothing in a game ever
   writes to it; the companion only READS it into a session's first and resume prompts.
   Path: Settings.lessons_file (env AUTOPILOT_LESSONS_FILE). Unset, it is the MAIN working
   tree's file: `git rev-parse --git-common-dir` from this package gives the main repo's .git
   even when the daemon runs from a worktree (or detached) checkout. Without git: the repo root
   of this package.
2. This game's adjustments: `adjustments.jsonl` in the game's lineage store, beside the notebook.
   One JSON line per entry {date, source, kind, text, evidence}. `source` is "claude" (the
   `lesson` tool writes kind "lesson") or "player" (entries a later task lets the player add:
   rules or lessons). Per game; never committed.
"""
from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

TEXT_MAX = 300
QUOTE_MAX = 300
MAX_LESSONS = 200
MAX_BYTES = 32 * 1024
PROMPT_MAX_BYTES = 8 * 1024


class LessonError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def repo_file(start: Path | None = None) -> Path:
    here = Path(start) if start else Path(__file__).resolve().parent
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=here, capture_output=True, text=True, timeout=10, check=True
                             ).stdout.strip()
        common = Path(out)
        if out and common.name == ".git":
            return common.parent / "lessons" / "LESSONS.md"
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(__file__).resolve().parents[3] / "lessons" / "LESSONS.md"


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


def repo_items(path: Path | None) -> list[str]:
    """The list items of the repo's rules and lessons file."""
    try:
        text = Path(path).read_text(encoding="utf-8") if path else ""
    except OSError:
        return []
    return [ln for ln in text.splitlines() if ln.startswith("- ")]


def entries(path: Path | None) -> list[dict]:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines() if path else []
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("text"), str):
            out.append(e)
    return out


def append(path: Path, text, evidence, source: str = "claude") -> dict:
    """Append one lesson to the game's adjustments file; returns the entry."""
    if not isinstance(text, str) or not text.strip():
        raise LessonError("bad_args", "text must be a non-blank string")
    text = " ".join(text.split())
    if len(text) > TEXT_MAX:
        raise LessonError("bad_args", f"text is at most {TEXT_MAX} characters, got {len(text)}: "
                          "shorten it to the one fact")
    if not isinstance(evidence, dict):
        raise LessonError("bad_args", "evidence must be {tool, tick?, result_quote}")
    tool, quote, tick = evidence.get("tool"), evidence.get("result_quote"), evidence.get("tick")
    if not isinstance(tool, str) or not tool.strip():
        raise LessonError("bad_args", "evidence.tool must be the tool whose result showed it")
    if not isinstance(quote, str) or not quote.strip():
        raise LessonError("bad_args", "evidence.result_quote must be a short quote of the result")
    quote = " ".join(quote.split())
    if len(quote) > QUOTE_MAX:
        raise LessonError("bad_args", f"evidence.result_quote is at most {QUOTE_MAX} characters, "
                          f"got {len(quote)}")
    if tick is not None and (isinstance(tick, bool) or not isinstance(tick, int)):
        raise LessonError("bad_args", f"evidence.tick must be an integer, got {tick!r}")
    path = Path(path)
    existing = entries(path)
    if any(_norm(e["text"]) == _norm(text) for e in existing):
        raise LessonError("duplicate_lesson", "this lesson is already recorded")
    ev = {"tool": tool.strip(), "result_quote": quote}
    if tick is not None:
        ev["tick"] = tick
    entry = {"date": date.today().isoformat(), "source": source, "kind": "lesson",
             "text": text, "evidence": ev}
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    size = path.stat().st_size if path.exists() else 0
    if len(existing) >= MAX_LESSONS or size + len(line.encode("utf-8")) > MAX_BYTES:
        raise LessonError("lessons_full", f"this game's adjustments hold at most {MAX_LESSONS} "
                          f"entries or {MAX_BYTES} bytes; nothing was written")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
    return entry


def _entry_line(e: dict) -> str:
    ev = e.get("evidence") or {}
    tick = f", tick {ev['tick']}" if ev.get("tick") is not None else ""
    return (f"- {e.get('date', '')} ({e.get('source', '?')}, {e.get('kind', 'lesson')}): "
            f"{e['text']} (evidence: {ev.get('tool', '?')}{tick}: \"{ev.get('result_quote', '')}\")")


def _newest(lines: list[str]) -> list[str]:
    kept, used = [], 0
    for ln in reversed(lines):
        used += len(ln.encode("utf-8")) + 1
        if used > PROMPT_MAX_BYTES:
            break
        kept.append(ln)
    return kept[::-1]


def prompt_section(repo_path: Path | None, adjustments_path: Path | None = None) -> str:
    """The rules and this game's adjustments for a session's first or resume prompt: each newest
    kept within PROMPT_MAX_BYTES; nothing for an empty one."""
    out = ""
    rules = _newest(repo_items(repo_path))
    if rules:
        out += ("\n\nRules and lessons for every game (from the player; re-check if a result "
                "contradicts one):\n" + "\n".join(rules))
    adj = _newest([_entry_line(e) for e in entries(adjustments_path)])
    if adj:
        out += ("\n\nThis game's adjustments (rules and lessons for this game, from the player "
                "and from you, with evidence; re-check if a result contradicts one):\n"
                + "\n".join(adj))
    return out
