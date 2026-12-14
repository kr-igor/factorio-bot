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

Topics: a lesson's topics come from its words (TOPICS) and the tools it names, worked out when it
is read, so older lessons get them too. A session's prompt carries the lessons of its topics
(the specialist's area, the executor's hands, the planner's design) and the ones with no topic;
a failed tool call carries the lessons that name the tool or its topic (for_tool), each once a
session. So a game keeps many lessons while a session reads only the ones it can use.

Scopes: a lesson of yours is about the tools or the game's mechanics, true in every game, so it
is also kept in the global store (unless it names map positions: about_this_map) (GLOBAL_FILE beside the games' lineage folders: every game of
this runs directory reads it; trials have their own runs directory). The player's window notes
stay with their game. A lesson naming a planet or space platforms (PLACES) is read only once that
place is in play (named in the objective or the notebook); the rest hold everywhere.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import date
from pathlib import Path

TEXT_MAX = 160          # a lesson of yours: one short sentence
PLAYER_TEXT_MAX = 300   # what the player types in the window
QUOTE_MAX = 300
MAX_LESSONS = 2000
MAX_BYTES = 512 * 1024
PROMPT_MAX_BYTES = 8 * 1024   # per session, after the topic filter
FOR_TOOL_MAX = 2              # lessons a failed tool call carries

# topic: word stems that put a lesson in it (lower case, matched at a word start)
TOPICS: dict[str, tuple[str, ...]] = {
    "belts": ("belt", "splitter", "lane", "underground-belt", "side-load", "sideload"),
    "inserters": ("inserter", "pickup", "drop_position", "drop position", "hand size"),
    "fluids": ("pipe", "pump", "fluid", "water", "steam", "oil", "refiner", "crack",
               "petroleum", "storage-tank", "chemical-plant"),
    "power": ("power", "electric", "pole", "substation", "boiler", "steam-engine", "solar",
              "accumulator", "fuel", "coal for", "satisfaction"),
    "trains": ("train", "rail", "locomotive", "wagon", "signal", "station", "stop"),
    "combat": ("turret", "ammo", "biter", "spitter", "enemy", "attack", "defen", "wall",
               "military", "nest", "spawner", "armor", "shield"),
    "research": ("research", "lab", "technolog", "science"),
    "production": ("assembl", "furnace", "recipe", "smelt", "module", "beacon", "drill",
                   "ore", "plate", "circuit", "plastic", "ratio"),
    "building": ("build_plan", "place", "ghost", "blueprint", "plan_check", "can_place",
                 "direction", "rotate", "collides", "obstacle", "upgrade", "deconstruct"),
    "character": ("walk", "reach", "craft", "inventory", "character", "mine ", "mining",
                  "hand", "pick up", "pickup_many"),
    "logistics": ("chest", "robot", "roboport", "logistic", "buffer", "requester"),
}
# places: a lesson naming one holds there only (word stems, as TOPICS)
PLACES: dict[str, tuple[str, ...]] = {
    "vulcanus": ("vulcanus", "lava", "tungsten", "foundry", "demolisher", "big-mining-drill",
                 "calcite", "sulfuric acid geyser"),
    "fulgora": ("fulgora", "scrap", "lightning", "recycler", "holmium", "electromagnetic"),
    "gleba": ("gleba", "spoil", "yumako", "jellynut", "agricultural", "biochamber", "pentapod",
              "nutrient", "bioflux"),
    "aquilo": ("aquilo", "ammonia", "lithium", "cryogenic", "heating tower", "fluorine",
               "freez"),
    "space": ("space platform", "platform", "asteroid", "thruster", "space science",
              "space-science", "orbit"),
}
GLOBAL_FILE = "global-lessons.jsonl"

# the topics each session reads (all others come with a failed call of their tools)
SESSION_TOPICS: dict[str, frozenset[str]] = {
    "planner": frozenset({"production", "research", "trains", "logistics", "power", "combat"}),
    "executor": frozenset({"building", "character", "belts", "inserters", "fluids"}),
    "power": frozenset({"power", "fluids", "building", "character"}),
    "research": frozenset({"research", "inserters", "belts", "building", "character"}),
    "supply": frozenset({"belts", "inserters", "fluids", "production", "building", "character",
                         "logistics"}),
    "defence": frozenset({"combat", "building", "character"}),
    "look": frozenset({"production", "belts", "inserters", "fluids", "logistics", "power"}),
}
# tools whose failures belong to a topic beyond the lessons that name them
TOOL_TOPICS: dict[str, str] = {
    "belt_line": "belts", "belt_clear": "belts", "route": "belts", "place_line": "belts",
    "pipe_route": "fluids", "fluid_status": "fluids", "rail_route": "trains",
    "set_schedule": "trains", "set_train_stop": "trains", "walk_to": "character",
    "craft": "character", "mine": "character", "mine_area": "character", "build_plan": "building",
    "place": "building", "can_place": "building", "plan_check": "building",
    "upgrade": "building", "research": "research", "power_status": "power",
}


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


_WORD = re.compile(r"[a-z0-9_]+")
SAME_WORDS = 0.5   # share of words in common that makes two lessons the same one


def _same(a: str, b: str) -> bool:
    """The same lesson in other words: equal, or most of their words in common."""
    if _norm(a) == _norm(b):
        return True
    wa, wb = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= SAME_WORDS


# a map position: "(65, 54.8)", "x=35.5", "y≈25", "at -243,300"
_MAP_PLACE = re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+|(?<![a-z0-9_])[xy]\s*[=≈<>]\s*-?\d"
                        r"|(?<![a-z0-9_])at\s+-?\d+(?:\.\d+)?\s*,\s*-?\d")


def about_this_map(text: str) -> bool:
    """A lesson naming map positions: true of this game's map only, never kept globally."""
    return _MAP_PLACE.search(text.lower()) is not None


def repo_items(path: Path | None) -> list[str]:
    """The list items of the repo's rules and lessons file."""
    try:
        text = Path(path).read_text(encoding="utf-8") if path else ""
    except OSError:
        return []
    return [ln for ln in text.splitlines() if ln.startswith("- ")]


def lesson_id(text: str) -> str:
    """A lesson's short id: the same for the same words."""
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:6]


def entries(path: Path | None) -> list[dict]:
    """The file's lessons and rules, oldest first, without the ones a merge replaced (lines
    {"kind": "superseded", "ids": [...]}: the file is only appended to)."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines() if path else []
    except OSError:
        return []
    out, gone = [], set()
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("kind") == "superseded" and isinstance(e.get("ids"), list):
            gone.update(str(i) for i in e["ids"])
        elif isinstance(e.get("text"), str):
            out.append(e)
    return [e for e in out if lesson_id(e["text"]) not in gone]


_STOP = frozenset("a an the is are be to of in on at for with and or so it its this that by "
                  "from as if then than when one any every no not you your".split())


def _content(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


MERGE_WORDS = 0.3   # share of content words that makes two lessons worth joining


def similar_groups(adjustments_path: Path | None, limit: int = 3,
                   size: int = 4) -> list[list[dict]]:
    """Groups of 2 to `size` lessons of yours (this game's and the global ones) close enough to
    be joined into one: [[{id, text}]], the closest groups first, at most `limit`."""
    mine = [e for e in _all(adjustments_path) if e.get("source") != "player"]
    words = [_content(e["text"]) for e in mine]
    pairs = []
    for i in range(len(mine)):
        for j in range(i):
            if words[i] and words[j]:
                score = len(words[i] & words[j]) / len(words[i] | words[j])
                if score >= MERGE_WORDS:
                    pairs.append((score, j, i))
    groups, used = [], set()
    for _, j, i in sorted(pairs, reverse=True):
        if i in used or j in used:
            continue
        group = [j, i]
        for k in range(len(mine)):
            if len(group) >= size:
                break
            if k not in group and k not in used and all(
                    words[k] and len(words[k] & words[g]) / len(words[k] | words[g])
                    >= MERGE_WORDS for g in group):
                group.append(k)
        used.update(group)
        groups.append([{"id": lesson_id(mine[g]["text"]), "text": mine[g]["text"]}
                       for g in group])
        if len(groups) >= limit:
            break
    return groups


def supersede(adjustments_path: Path, ids: list[str]) -> list[str]:
    """Mark lessons of yours (this game's or global) as replaced by a merge; returns the ids
    found. The player's notes are never replaced."""
    want = {str(i) for i in ids}
    found = []
    for path in (Path(adjustments_path), global_path(adjustments_path)):
        if path is None:
            continue
        hit = [lesson_id(e["text"]) for e in entries(path)
               if e.get("source") != "player" and lesson_id(e["text"]) in want]
        if hit:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": "superseded", "ids": hit,
                                    "date": date.today().isoformat()}) + "\n")
            found += [i for i in hit if i not in found]
    return found


def append(path: Path, text, evidence, source: str = "claude",
           replaces: list | None = None) -> dict:
    """Append one lesson to the game's adjustments file; returns the entry. `replaces`: ids of
    lessons this one joins (similar_groups); they are no longer read (entry["replaced"])."""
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
    replaced: list[str] = []
    if replaces:
        if not isinstance(replaces, list) or not all(isinstance(i, str) for i in replaces):
            raise LessonError("bad_args", "replaces must be a list of lesson ids")
        replaced = supersede(path, replaces)  # first: the joined text may resemble them
    out = _write(path, entry)
    shared = global_path(path)
    if shared is not None and not about_this_map(text):
        try:
            _write(shared, entry)  # true in every game: kept for the next ones too
        except (LessonError, OSError):
            pass  # already there, or full
    if replaces:
        out = dict(out, replaced=replaced,
                   **({"not_found": [i for i in replaces if i not in replaced]}
                      if len(replaced) < len(replaces) else {}))
    return out


def _write(path: Path, entry: dict) -> dict:
    """Append `entry` unless the text is already there or the file is full."""
    existing = entries(path)
    if any(_same(e["text"], entry["text"]) for e in existing):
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


def _stem_re(stems) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9_])(?:" + "|".join(re.escape(x) for x in stems) + ")")


_TOPIC_RES = {t: _stem_re(stems) for t, stems in TOPICS.items()}
_PLACE_RES = {t: _stem_re(stems) for t, stems in PLACES.items()}


def _same_place(surface: str, where: frozenset[str]) -> bool:
    """Whether a lesson naming a map position and the places `where` is about `surface`: a
    lesson naming no place is Nauvis's; a platform is "space"."""
    place = surface if surface in PLACES or surface == "nauvis" else "space"
    return place in where if where else place == "nauvis"


def places_of(text: str) -> frozenset[str]:
    """The places (PLACES) a text names; empty: a lesson that holds everywhere."""
    low = (text or "").lower()
    return frozenset(t for t, rx in _PLACE_RES.items() if rx.search(low))


def global_path(adjustments_path: Path | None) -> Path | None:
    """The global store for a game's adjustments file in <runs>/lineages/<id>/; None elsewhere."""
    if adjustments_path is None:
        return None
    lineages = Path(adjustments_path).parent.parent
    return lineages / GLOBAL_FILE if lineages.name == "lineages" else None


def _all(adjustments_path: Path | None) -> list[dict]:
    """This game's entries, then the global ones it does not have (oldest first in each)."""
    mine = entries(adjustments_path)
    seen = {_norm(e["text"]) for e in mine}
    shared = [dict(e, scope="global") for e in entries(global_path(adjustments_path))
              if _norm(e["text"]) not in seen and not about_this_map(e["text"])]
    return shared + mine


def topics_of(text: str) -> frozenset[str]:
    """The topics a lesson's words put it in; empty: a general lesson, for every session."""
    low = text.lower()
    return frozenset(t for t, rx in _TOPIC_RES.items() if rx.search(low))


def names_tool(text: str, tool: str) -> bool:
    return re.search(r"(?<![a-z0-9_])" + re.escape(tool) + r"(?![a-z0-9_])", text.lower()) \
        is not None


def for_tool(adjustments_path: Path | None, tool: str, skip: set[str] | None = None,
             limit: int = FOR_TOOL_MAX) -> list[str]:
    """This game's lessons for a failed `tool` call, newest first: the ones naming the tool,
    then the ones of its topic (TOOL_TOPICS); none in `skip` (texts already shown; the shown
    ones are added to it)."""
    skip = skip if skip is not None else set()
    mine = [e["text"] for e in reversed(_all(adjustments_path))
            if not (e.get("source") == "player" and e.get("kind") == "rule")]
    topic = TOOL_TOPICS.get(tool)
    picked = [t for t in mine if names_tool(t, tool)]
    if topic:
        picked += [t for t in mine if topic in topics_of(t) and t not in picked]
    out = [t for t in picked if t not in skip][:limit]
    skip.update(out)
    return out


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


def prompt_section(repo_path: Path | None, adjustments_path: Path | None = None,
                   session: str | None = None, places: frozenset[str] | None = None,
                   module=None) -> str:
    """The rules and the lessons for a session's first or resume prompt: each newest kept within
    PROMPT_MAX_BYTES; nothing for an empty one. This game's lessons and the global ones (from
    earlier games). `session` (planner, executor or an area): only lessons of its topics
    (SESSION_TOPICS) and the general ones; `places`: only lessons of those places and the ones
    naming none; `module` (modules.Module, a supply module's session): of the lessons naming map
    positions, only the ones in or near its box. The player's rules always."""
    out = ""
    rules = _newest(repo_items(repo_path))
    if rules:
        out += ("\n\nRules and lessons for every game (from the player; re-check if a result "
                "contradicts one):\n" + "\n".join(rules))
    mine = _all(adjustments_path)
    rules = _newest([_entry_line(e) for e in mine
                     if e.get("source") == "player" and e.get("kind") == "rule"
                     and e.get("scope") != "global"])
    if rules:
        out += ("\n\nRules from the player for this game (as binding as your system prompt's):\n"
                + "\n".join(rules))
    wanted = SESSION_TOPICS.get(session) if session else None
    kept, other, elsewhere, off_box = [], 0, 0, 0
    for e in mine:
        if e.get("source") == "player" and e.get("kind") == "rule":
            continue
        where = places_of(e["text"])
        if places is not None and where and not where & places:
            elsewhere += 1
            continue
        if module is not None:
            from autopilot import modules as modules_mod
            near = modules_mod.near(module, e["text"])
            if near is False or (near and not _same_place(module.surface, where)):
                off_box += 1
                continue
        topics = topics_of(e["text"])
        if wanted is None or e.get("source") == "player" or not topics or topics & wanted:
            kept.append(_entry_line(e))
        else:
            other += 1
    adj = _newest(kept)
    if adj:
        out += ("\n\nLessons (this game's and earlier games'; re-check if a result contradicts "
                "one):\n" + "\n".join(adj))
    if other:
        out += (f"\n({other} more lessons on other topics come with a failed call of the tool "
                "they concern.)")
    if elsewhere:
        out += f"\n({elsewhere} lessons for planets or platforms not in play yet are kept.)"
    if off_box:
        out += f"\n({off_box} lessons about other parts of the map are kept.)"
    return out
