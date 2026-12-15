"""Run directories: setup record, timeline and Claude's notebook.

A run lives in `<runs_dir>/<UTC YYYYmmddTHHMMSSZ>-<run_id>/` (the mod's run ids repeat across
maps started from the same seed, so the timestamp keeps them apart). If that name is taken, a
`_2`, `_3`, ... suffix is added. The directory is private (0700): Claude Code's transcript, saved
here, contains the player's account email.

Files: setup.json (the mod's ap_setup merged with Claude metadata, plus run_id, objective,
started_at, dir_name and, when the mod reported active_mods, extra_mods; the companion adds the
run's caps, start_tick and checkpoint settings, longrun.py), timeline.jsonl.

Claude's notebook, stored plans (planning/plans.py) and scripts (planning/script.py) are kept
per game lineage, not per run: setup.json's
`lineage_id` is the game's own id (created with the fresh map by the first ap_setup, kept in the
game's storage, so every checkpoint save of that game carries it). The plan store lives in
`<runs_dir>/lineages/<lineage_id>/plans/`, the script store in `<runs_dir>/lineages/<lineage_id>/
scripts/`, the notebook in `<runs_dir>/lineages/<lineage_id>/notes.md` (with `goal.txt`, Claude's current short-term goal from the `goal` tool, shown on the
player's panel): a run continuing that
game (a resume, or a new run from one of its saves) sees them; a new fresh map has a new id,
empty stores and an empty notebook; nothing is ever put there but what Claude wrote in that
game. A run without a lineage id (a mod too old to give one) keeps all three in its own
directory (`<run>/plans/`, `<run>/scripts/`, `<run>/notes.md`), seen by no other run.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from autopilot.timeline import Timeline

log = logging.getLogger(__name__)

TEST_MODS = frozenset({"base", "space-age", "quality", "elevated-rails", "recycler"})  # built-in in 2.1
OWN_MOD = "claude-autopilot"  # always active in a run; never an "extra" mod
SETUP_FILE, TIMELINE_FILE, NOTES_FILE = "setup.json", "timeline.jsonl", "notes.md"
DECISIONS_FILE = "decisions.jsonl"  # the `decide` tool's records, per lineage, bounded
DECISIONS_MAX_BYTES = 65536
GOAL_FILE = "goal.txt"  # Claude's short-term goal (the `goal` tool), beside the notebook
LINEAGES_DIR, PLANS_DIR, SCRIPTS_DIR = "lineages", "plans", "scripts"
_MAX_SUFFIX = 100


def extra_mods(active_mods: Any) -> list[str]:
    """Mods beyond the four test mods and our own; `active_mods` is a name→version dict or a
    list of names."""
    names = active_mods.keys() if isinstance(active_mods, dict) else active_mods
    return sorted(str(n) for n in names if n not in TEST_MODS and n != OWN_MOD)


def _check_name(name: str, what: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
        raise ValueError(f"bad {what}: {name!r}")


def _suffix(dir_name: str) -> int:
    """The collision suffix of a run directory name (`..._3` -> 3), 1 when there is none."""
    head, _, tail = dir_name.rpartition("_")
    return int(tail) if head and tail.isdigit() else 1


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, default=str, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def safe_lineage_id(lid: Any) -> str | None:
    """`lid` if it is usable as a lineage directory name, else None."""
    if isinstance(lid, str) and 8 <= len(lid) <= 64 and \
            all(c.isascii() and (c.isalnum() or c in "-_") for c in lid):
        return lid
    return None


def lineage_adjustments_path(runs_dir: Path, lid: Any) -> Path | None:
    """The adjustments file of the game lineage `lid` (lessons.py), or None for an unusable id."""
    lid = safe_lineage_id(lid)
    return None if lid is None else Path(runs_dir) / LINEAGES_DIR / lid / "adjustments.jsonl"


class Run:
    def __init__(self, dir: Path, setup: dict):
        self.dir = Path(dir)
        self.setup = setup
        self.timeline = Timeline(self.dir / TIMELINE_FILE)

    @property
    def dir_name(self) -> str:
        return self.dir.name

    @property
    def run_id(self) -> str:
        return self.setup["run_id"]

    @property
    def objective(self) -> str:
        return self.setup["objective"]

    @property
    def lineage_id(self) -> str | None:
        """The game's lineage id from setup.json, if it is a safe directory name."""
        return safe_lineage_id(self.setup.get("lineage_id"))

    @property
    def plans_dir(self) -> Path:
        """Where this run's game keeps Claude's stored plans (see the module docstring)."""
        lid = self.lineage_id
        if lid is None:
            return self.dir / PLANS_DIR
        return self.dir.parent / LINEAGES_DIR / lid / PLANS_DIR

    @property
    def scripts_dir(self) -> Path:
        """Where this run's game keeps Claude's scripts: the same rule as plans_dir."""
        lid = self.lineage_id
        if lid is None:
            return self.dir / SCRIPTS_DIR
        return self.dir.parent / LINEAGES_DIR / lid / SCRIPTS_DIR

    @property
    def lineage_dir(self) -> Path | None:
        lid = self.lineage_id
        return None if lid is None else self.dir.parent / LINEAGES_DIR / lid

    def area_notes_path(self, area: str, module: str | None = None) -> Path:
        """An area specialist's notes (areas.py): `areas/<area>.md` beside the notebook; a
        module's (modules.py): `areas/<area>/<module>.md`."""
        if module:
            return self.notes_path.parent / "areas" / area / f"{module}.md"
        return self.notes_path.parent / "areas" / f"{area}.md"

    def area_notes_read(self, area: str, module: str | None = None) -> str:
        try:
            return self.area_notes_path(area, module).read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def area_notes_write(self, area: str, text: str, module: str | None = None) -> None:
        """Replace an area's (or module's) notes (atomically) and record them on the timeline."""
        path = self.area_notes_path(area, module)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        self.timeline.record("area_notes", area=area, text=text,
                             **({"module": module} if module else {}))

    @property
    def modules_path(self) -> Path:
        """The game's modules (modules.py): `modules.json` beside the notebook."""
        return self.notes_path.parent / "modules.json"

    @property
    def focus_path(self) -> Path:
        """The planner's focus site (focus.py): `focus.json` beside the notebook."""
        return self.notes_path.with_name("focus.json")

    @property
    def sweeps_path(self) -> Path:
        """The last sweeps' state (sweep.py): `sweeps.json` beside the notebook."""
        return self.notes_path.with_name("sweeps.json")

    @property
    def notes_path(self) -> Path:
        """The game lineage's notebook (see the module docstring)."""
        lineage = self.lineage_dir
        return self.dir / NOTES_FILE if lineage is None else lineage / NOTES_FILE

    def update_setup(self, **fields: Any) -> None:
        """Change fields of setup.json (atomically) and of `setup`."""
        self.setup.update(fields)
        tmp = self.dir / (SETUP_FILE + ".tmp")
        _write_json(tmp, self.setup)
        os.replace(tmp, self.dir / SETUP_FILE)

    @classmethod
    def create(cls, runs_dir: Path, run_id: str, objective: str, setup: dict,
               claude_meta: dict, *, now: datetime | None = None) -> Run:
        """Make a new run directory, write setup.json and notes.md, record `run_start`."""
        _check_name(run_id, "run id")
        runs_dir = Path(runs_dir)
        runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        base = f"{now:%Y%m%dT%H%M%SZ}-{run_id}"
        for n in range(1, _MAX_SUFFIX + 1):
            path = runs_dir / (base if n == 1 else f"{base}_{n}")
            try:
                path.mkdir(mode=0o700)  # atomic: never reuses a directory another run made
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(f"no free run directory name for {base} in {runs_dir}")
        os.chmod(path, 0o700)  # mkdir's mode is masked by umask

        record = {**setup, **claude_meta, "run_id": run_id, "objective": objective,
                  "started_at": now.isoformat(), "dir_name": path.name}
        if "active_mods" in setup:
            record["extra_mods"] = extra_mods(setup["active_mods"])
            if record["extra_mods"]:
                log.warning("run %s: mods beyond %s are active: %s; disable them for "
                            "comparable runs", path.name, ", ".join(sorted(TEST_MODS)),
                            ", ".join(record["extra_mods"]))
        _write_json(path / SETUP_FILE, record)
        run = cls(path, record)
        # the lineage's notebook carries over; a new lineage (or a run without one) starts empty
        run.notes_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not run.notes_path.exists():
            run.notes_path.write_text("", encoding="utf-8")
        run.timeline.record("run_start", run_id=run_id, dir_name=path.name,
                            objective=objective, setup=record)
        return run

    @classmethod
    def open(cls, runs_dir: Path, name: str) -> Run:
        """Open a run by directory name, or by the mod's run id (the most recent such run)."""
        _check_name(name, "run name")
        runs_dir = Path(runs_dir)
        direct = runs_dir / name
        if (direct / SETUP_FILE).is_file():
            return cls(direct, cls._load_setup(direct))
        matches = []
        if runs_dir.is_dir():
            for d in runs_dir.iterdir():
                if name not in d.name or not (d / SETUP_FILE).is_file():
                    continue  # cheap filter; the run id in setup.json decides
                try:
                    setup = cls._load_setup(d)
                except (OSError, ValueError):
                    continue
                if setup.get("run_id") == name:
                    matches.append((setup.get("started_at", ""), _suffix(d.name), d, setup))
        if not matches:
            raise FileNotFoundError(f"no run named {name!r} in {runs_dir}")
        _, _, d, setup = max(matches, key=lambda m: (m[0], m[1]))
        return cls(d, setup)

    @staticmethod
    def _load_setup(d: Path) -> dict:
        return json.loads((d / SETUP_FILE).read_text(encoding="utf-8"))

    def notes_read(self) -> str:
        try:
            return self.notes_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def notes_write(self, text: str) -> None:
        """Replace the notebook (atomically) and record the full text on the timeline."""
        self.notes_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.notes_path.with_name(NOTES_FILE + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.notes_path)
        self.timeline.record("notes", text=text)

    @property
    def goal_path(self) -> Path:
        """Claude's current short-term goal, kept beside the notebook (per game lineage)."""
        return self.notes_path.with_name(GOAL_FILE)

    def goal_read(self) -> str | None:
        try:
            return self.goal_path.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def goal_write(self, text: str) -> None:
        """Replace the goal (atomically) and record it on the timeline (`goal`)."""
        self.goal_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.goal_path.with_name(GOAL_FILE + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.goal_path)
        self.timeline.record("goal", goal=text)

    @property
    def adjustments_path(self) -> Path:
        """This game's adjustments (lessons.py), beside the notebook."""
        return self.notes_path.with_name("adjustments.jsonl")

    @property
    def decisions_path(self) -> Path:
        return self.notes_path.with_name(DECISIONS_FILE)

    def decision_append(self, entry: dict) -> None:
        """Append one decision (a JSON line) to the lineage's decisions.jsonl and record it on the
        timeline (`decision`). The file is bounded: past DECISIONS_MAX_BYTES the older half of
        its lines is dropped."""
        self.decisions_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with open(self.decisions_path, "a", encoding="utf-8") as f:
            f.write(line)
        try:
            if self.decisions_path.stat().st_size > DECISIONS_MAX_BYTES:
                lines = self.decisions_path.read_text(encoding="utf-8").splitlines(keepends=True)
                tmp = self.decisions_path.with_name(DECISIONS_FILE + ".tmp")
                tmp.write_text("".join(lines[len(lines) // 2:]), encoding="utf-8")
                os.replace(tmp, self.decisions_path)
        except OSError:
            pass
        self.timeline.record("decision", **entry)

    def last_decision(self) -> dict | None:
        """The lineage's most recent decision, or None."""
        try:
            lines = self.decisions_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return None
        for line in reversed(lines):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                return d
        return None

    def timeline_entries(self) -> list[dict]:
        return self.timeline.entries()
