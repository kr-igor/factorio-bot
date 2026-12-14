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
   `lesson` tool writes kind "lesson") or "player" (what the player types into the game's window: evidence {tool: "window", tick};
   kind "rule" or "lesson"; daemon._player_notes writes them). Per game; never committed.
"""
from __future__ import annotations

import json
import subprocess
from datetime import date
from pathlib import Path

TEXT_MAX = 160          # a lesson of yours: one short sentence
PLAYER_TEXT_MAX = 300   # what the player types in the window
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
                          "shorten it to one short sentence: the fact only")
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
    ev = {"tool": tool.strip(), "result_quote": quote}
    if tick is not None:
        ev["tick"] = tick
    entry = {"date": date.today().isoformat(), "source": source, "kind": "lesson",
             "text": text, "evidence": ev}
    return _write(path, entry)


def _write(path: Path, entry: dict) -> dict:
    """Append `entry` unless the text is already there or the file is full."""
    existing = entries(path)
    if any(_norm(e["text"]) == _norm(entry["text"]) for e in existing):
        raise LessonError("duplicate_lesson", "this lesson is already recorded")
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    size = path.stat().st_size if path.exists() else 0
    if len(existing) >= MAX_LESSONS or size + len(line.encode("utf-8")) > MAX_BYTES:
        raise LessonError("lessons_full", f"this game's adjustments hold at most {MAX_LESSONS} "
                          f"entries or {MAX_BYTES} bytes; nothing was written")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
    return entry


def append_player(path: Path, kind, text, tick=None) -> dict:
    """Append a note the player typed into the game's window (a rule or a lesson for this game)
    to the game's adjustments; returns the entry. Same limits and duplicate check as `append`."""
    if kind not in ("rule", "lesson"):
        raise LessonError("bad_args", f"kind must be rule or lesson, got {kind!r}")
    if not isinstance(text, str) or not text.strip():
        raise LessonError("bad_args", "text must be a non-blank string")
    text = " ".join(text.split())
    if len(text) > PLAYER_TEXT_MAX:
        raise LessonError("bad_args", f"text is at most {PLAYER_TEXT_MAX} characters, "
                          f"got {len(text)}")
    ev: dict = {"tool": "window"}
    if isinstance(tick, int) and not isinstance(tick, bool):
        ev["tick"] = tick
    entry = {"date": date.today().isoformat(), "source": "player", "kind": kind, "text": text,
             "evidence": ev}
    return _write(Path(path), entry)


def _entry_line(e: dict) -> str:
    """A lesson as the prompt shows it: the fact alone (date and evidence stay in the file)."""
    return f"- {e['text']}" + (" (player)" if e.get("source") == "player" else "")


def shorten(text: str, limit: int = TEXT_MAX) -> str:
    """`text` cut to `limit` characters at its first sentence end or last word that fits."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    dot = head.rfind(". ")
    if dot >= 20:  # a real first sentence, not an abbreviation
        return head[:dot + 1]
    return head[:head.rfind(" ")].rstrip(",;:") if " " in head else head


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
    mine = entries(adjustments_path)
    rules = _newest([_entry_line(e) for e in mine
                     if e.get("source") == "player" and e.get("kind") == "rule"])
    if rules:
        out += ("\n\nRules from the player for this game (as binding as your system prompt's):\n"
                + "\n".join(rules))
    adj = _newest([_entry_line(e) for e in mine
                   if not (e.get("source") == "player" and e.get("kind") == "rule")])
    if adj:
        out += ("\n\nThis game's lessons (from the player and from you; re-check if a result "
                "contradicts one):\n"
                + "\n".join(adj))
    return out
