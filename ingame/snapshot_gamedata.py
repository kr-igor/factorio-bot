"""Snapshot the game's prototype facts (ap_dump) into companion/tests/data/game-<version>.json.

Run once per game version against the test server (never the player's game), from companion/:

    cd companion && uv run python ../ingame/harness.py start
    cd companion && uv run python ../ingame/snapshot_gamedata.py [--out PATH]

The file is committed; companion/tests/test_gamedata_snapshot.py asserts the plan's measured
numbers against it, so a game update that changes them fails loudly. The snapshot is taken on a
fresh map with no run (force "player": only the start's recipes enabled, nothing researched).
"""
import argparse
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent / "companion" / "tests" / "data"
SECTIONS = ("recipes", "items", "entities", "technologies")


def _harness():
    spec = importlib.util.spec_from_file_location("ingame_harness", HERE / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Harness()


# Fields that are lists: Lua's empty table comes back as {} (an object); made [] here.
LIST_FIELDS = {"ingredients", "products", "categories", "placed_by", "crafting_categories",
               "resource_categories", "fuel_categories", "lab_inputs", "fluid_boxes",
               "connections", "prerequisites", "unlocks", "allowed_effects"}


def normalise(v):
    if isinstance(v, dict):
        return {k: [] if k in LIST_FIELDS and x == {} else normalise(x) for k, x in v.items()}
    if isinstance(v, list):
        return [normalise(x) for x in v]
    return v


def fetch(rcon) -> dict:
    """Every part of ap_dump {what: "prototypes"}, merged: {game_version, counts, recipes, ...}
    with each section a {name: record} map. `rcon(cmd, args) -> dict`."""
    out = {s: {} for s in SECTIONS}
    part, parts = 1, 1
    while part <= parts:
        r = rcon("ap_dump", {"what": "prototypes", "part": part})
        if r.get("ok") is not True:
            raise RuntimeError(f"ap_dump part {part}: {r}")
        parts = r["parts"]
        out["game_version"], out["counts"] = r["game_version"], r["counts"]
        for s in SECTIONS:
            for rec in r.get(s) or []:  # an empty Lua table is JSON {} or []
                out[s][rec["name"]] = normalise(rec)
        part += 1
    for s in SECTIONS:
        if len(out[s]) != out["counts"].get(s, 0):
            raise RuntimeError(f"{s}: got {len(out[s])}, the dump counted {out['counts'].get(s)}")
    out["parts"] = parts
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    h = _harness()
    data = fetch(lambda cmd, args: h.rcon(cmd, args, timeout_s=60))
    path = a.out or DATA_DIR / f"game-{data['game_version']}.json"
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    print(f"wrote {path}: " + ", ".join(f"{len(data[s])} {s}" for s in SECTIONS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
