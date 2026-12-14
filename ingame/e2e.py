"""End-to-end on the test server: the companion daemon, Claude Code and the mod, together.

    cd companion && uv run python ../ingame/e2e.py chop        # the real Claude Code (uses the
                                                              # player's plan: run it sparingly)
    cd companion && uv run python ../ingame/e2e.py take_back   # fake_claude walks; Take back mid-walk

Needs the harness (`ingame/harness.py start`); if it is not running, this starts a fresh map and
stops it again at the end. The daemon runs as a subprocess (`python -m autopilot`) pointed at the
test server (RCON 27016, the harness's password) with its runs under
~/.local/share/claude-autopilot/ingame/runs, so test runs never mix with real ones. Take over and
the take-back key go through autopilot-devtools (`dev_take_over` / `dev_press_input`) as the
server has no player.

- every scenario: dev_chart charts ~200 tiles around spawn and follows the test character (the
  server charts nothing by itself; Claude sees only charted chunks).
- caps (every scenario): --max-wall-s, --max-calls, --max-game-min are the companion's own run
  caps (AUTOPILOT_MAX_WALL_S / _MAX_TOOL_CALLS / _MAX_GAME_TICKS): at a cap the companion stops
  Claude, saves a checkpoint and leaves the run capped and resumable; the script presses the
  take-back key only if the run is still going 300 s past --max-wall-s.
- --resume <run>: resume a capped or suspended run (the harness still running, paused in it) with
  the caps given (the run's totals, all sessions together): `python -m autopilot resume`.
- --from-save <name>: start the harness from a checkpoint the companion saved
  (`harness.py start --save`, a copy of <server write-data>/saves/<name>.zip; the harness must be
  stopped first), then take over as usual: the run continues that game's lineage (its notes and
  stored plans).
- --speed N: game.speed for the test server (dev_speed, 0.25..4; decided 2026-12-08: up to 4x on
  the test server, never on the player's client); ap_setup records it in the run's setup.
- chop: the test character is first moved (dev_teleport, set-up only) to ~15 tiles west of the
  nearest tree, so a default `scan` sees it. Objective "Walk to the nearest tree and chop it down".
  Capped: past --max-wall-s or --max-calls tool calls the script presses the take-back key.
- take_back: tests/fake_claude.py (no usage) calls observe_self, then walk_to ~50 tiles along a
  clear strip, and sleeps; once the mod reports the walk running the script presses the
  take-back key. Expected: the run ends `take_back`, the game unpauses, back to idle.
- red, green, copy, green10 (ingame/scenarios.py): the green-science plan's objectives at 1/s
  red, 1/s green as one module, a second copy at 2/s, 10/s green; the plan's caps by default
  (red 4 h / 600 calls / 4 game h, green 6 h / 1000 / 6 game h, copy 2 h / 300, green10 16 h /
  3000 / 16 game h). Real Claude: red on a fresh map with Freeplay's kit; the others normally
  `--from-save` the previous checkpoint's end save. `--fake`: tests/fake_claude.py with a
  scripted session on a test fixture (scenarios.py; no usage) - run these first. Judged after
  the run: the companion's own objective check (run_end.objective_check), dev_science_check over
  10 game minutes (rate >= 0.95 x target, every machine placed by the run), dev_pollution_report
  (also sampled during the run: pollution reach over time, attacks, losses); a sustained window
  20 game minutes later (judge_sustained; judge_sustained_rate_met counts toward ok;
  --sustained-gap-min, 0: no sustained window); copy also: a copy of the module checked
  against the world (plan_check with tiled, or plan_transform / plan_tile whose check came
  back ok; the method is named), and the blueprint copy check (scenarios.py: Claude's module
  pasted at a free spot or --paste-offset, revived, fed as the original is and powered by
  devtools; the paste alone makes >= 0.95 x the module's design rate).
- --judge-only (science scenarios, with --from-save): the harness from the save and the judges
  alone, no daemon, no Claude, no new run (a run left in the save is ended first);
  --module-plan, --lineage-id (default: the save's own, ap_setup);
  --sustained-informational keeps judge_sustained_rate_met out of ok (in the summary's
  informational_checks), e.g. to look at a save whose supply is known to drift. Summary:
  e2e/<scenario>-judge-only-summary.json.
- script_copy (plan_script Task 6; always fake, tests/fake_claude.py's script_copy session):
  starts the harness on a fresh map (stop it first), finds a clear spot and gives the items
  (set-up only), then session 1: script_list (empty on a fresh map), script_save of the test
  author's layout script, script_run with two parameter sets (save_as a and b, both checked ok),
  build_plan of both, area_status confirming the machines; session 2 (a new run, the same game
  and lineage): script_list, script_run of the first set again, the same plan_sha256. The
  summary carries each session's script counts from call_report.py. Stops the harness at the end.

Prints a JSON summary (tool calls with their whys, ticks, wall time, Claude's turns, how the run
ended, the checks) and exits 1 if a check failed. Transcript text is never printed (it carries
the account email); only counts are taken from it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import scenarios as sc
from harness import BASE_DIR, MAP_SEED, REPO, RCON_PORT, Harness

COMPANION = REPO / "companion"
FAKE_CLAUDE = COMPANION / "tests" / "fake_claude.py"
RUNS_DIR = BASE_DIR / "runs"
E2E_DIR = BASE_DIR / "e2e"
CHOP_OBJECTIVE = "Walk to the nearest tree and chop it down"
IRON_OBJECTIVE = ("Automate iron plate smelting with burner drills: at least 2 burner drills on "
                  "iron ore feeding stone furnaces, all fuelled, producing iron plates.")
AREAS_OBJECTIVE = ("Research automation and then logistics with the lab next to you. Then "
                   "reply OBJECTIVE COMPLETE.")
AREAS_POWER_OBJECTIVE = ("Build two burner mining drills on iron ore, each feeding a stone "
                         "furnace, and collect 100 iron plates from them. Then reply OBJECTIVE "
                         "COMPLETE.")
AREAS_BOILER_COAL = 20  # the boiler runs dry a few game minutes in: power_short mid-run
AREAS_KIT = {"coal": 100, "wood": 10, "burner-inserter": 2, "wooden-chest": 2,
             "automation-science-pack": 20}
# Freeplay's starting kit (2.x freeplay `created_items`), given to the test character.
FREEPLAY_KIT = {"iron-plate": 8, "wood": 1, "pistol": 1, "firearm-magazine": 10,
                "burner-mining-drill": 1, "stone-furnace": 1}
WALK_LEN = 50
# Claude sees only what its force has charted, and the test server charts nothing by itself (no
# connected player; measured 2026-12-08). A player's game charts ~200 tiles around spawn at the
# start (freeplay) and the screen around the character as it goes: dev_chart (set-up only) does
# both, the latter as FOLLOW_CHUNKS chunks around the test character's chunk whenever it enters
# another (an assumption, not measured on a client: it covers scan's 64-tile radius).
START_CHART = 200
FOLLOW_CHUNKS = 2


def chart_like_a_client(h: Harness) -> dict:
    return h.rcon("dev_chart", {"radius": START_CHART, "follow": FOLLOW_CHUNKS})


def poll(h: Harness) -> dict:
    return h.rcon("ap_poll", {})


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def dist(a: dict, b: dict) -> float:
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


class Daemon:
    """`python -m autopilot [args]` as a subprocess, stopped by its own PID (SIGTERM)."""

    def __init__(self, h: Harness, log_path: Path, claude_bin: str | None, extra_env: dict,
                 args: list[str] | None = None):
        env = dict(os.environ)
        env.update({"FACTORIO_RCON_PORT": str(RCON_PORT),
                    "FACTORIO_RCON_PASSWORD": h._password(),
                    "AUTOPILOT_RUNS_DIR": str(RUNS_DIR), **extra_env})
        if claude_bin:
            env["AUTOPILOT_CLAUDE_BIN"] = claude_bin
        self.log_path = log_path
        out = open(log_path, "w")
        self.proc = subprocess.Popen([sys.executable, "-m", "autopilot", *(args or [])],
                                     cwd=COMPANION, env=env,
                                     stdout=out, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        out.close()

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")

    def wait_polling(self, timeout_s: float = 30) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"daemon exited early:\n{self.log()}")
            if "companion polling" in self.log():
                time.sleep(1.0)  # let the first poll (and its stale-run check) happen
                return
            time.sleep(0.2)
        raise RuntimeError(f"daemon did not start polling:\n{self.log()}")

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        return self.proc.returncode


def find_run_dir(run_id: str, timeout_s: float = 30, before: set | None = None) -> Path:
    """The run's directory; `before`: directories there before the take-over, never returned
    (a fresh test map restarts the game's run counter, so a run id can repeat)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        found = sorted(p for p in (RUNS_DIR.glob(f"*-{run_id}") if RUNS_DIR.exists() else [])
                       if p not in (before or set()))
        if found:
            return found[-1]
        time.sleep(0.2)
    raise RuntimeError(f"no run directory for {run_id} under {RUNS_DIR}")


def transcript_counts(path: Path) -> dict:
    """Counts only: the transcript's text carries the account email and is never printed."""
    events = read_jsonl(path)
    assistant = [e for e in events if e.get("type") == "assistant"]
    tool_uses = [c.get("name") for e in assistant
                 for c in ((e.get("message") or {}).get("content") or [])
                 if isinstance(c, dict) and c.get("type") == "tool_use"]
    texts = [c for e in assistant for c in ((e.get("message") or {}).get("content") or [])
             if isinstance(c, dict) and c.get("type") == "text"]
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    usage = result.get("usage") or {}
    return {"events": len(events), "assistant_messages": len(assistant),
            "assistant_text_blocks": len(texts), "tool_uses": tool_uses,
            "num_turns": result.get("num_turns"), "duration_ms": result.get("duration_ms"),
            "duration_api_ms": result.get("duration_api_ms"),
            "is_error": result.get("is_error"),
            "permission_denials": len(result.get("permission_denials") or []),
            "output_tokens": usage.get("output_tokens")}


def summarise_call(e: dict) -> dict:
    r = e.get("result") or {}
    rep = r.get("report") if isinstance(r.get("report"), dict) else {}
    s = {"tool": e.get("tool"), "status": r.get("status"), "reason": r.get("reason"),
         "why": e.get("why")}
    args = {k: v for k, v in (e.get("args") or {}).items() if k != "why"}
    if args:
        s["args"] = args
    for k in ("ticks", "position", "gained", "distance_walked"):
        if k in rep:
            s[k] = rep[k]
    if e.get("tool") == "scan" and isinstance(r.get("entities"), list):
        s["entities"] = len(r["entities"])
        for k in ("trees", "rocks"):
            if isinstance(r.get(k), dict):
                s[k] = r[k].get("count")
        if isinstance(r.get("resources"), list):
            s["resource_patches"] = len(r["resources"])
    return {k: v for k, v in s.items() if v is not None}


# ------------------------------------------------------------------ scenarios

def setup_chop(h: Harness) -> dict:
    trees = h.rcon("dev_find", {"what": "trees", "n": 1, "radius": 200})["trees"]
    if not trees:
        raise RuntimeError("no tree within 200 tiles of the test character")
    t = trees[0]["position"]
    at = h.rcon("dev_teleport", {"x": t["x"] - 15, "y": t["y"]})["position"]
    near = h.rcon("dev_find", {"what": "trees", "n": 3, "radius": 40})["trees"]
    return {"start": at, "nearest_trees": [
        {"name": x["name"], "position": x["position"],
         "distance": round(dist(at, x["position"]), 1)} for x in near]}


def setup_take_back(h: Harness, scenario_path: Path) -> dict:
    o = h.rcon("dev_find", {"what": "open", "length": WALK_LEN + 6})
    if not o.get("ok"):
        raise RuntimeError(f"no open ground: {o}")
    at = h.rcon("dev_teleport", o["start"])["position"]
    goal = {"x": at["x"] + WALK_LEN, "y": at["y"]}
    scenario = {"session_id": "e2e-fake", "exit_code": 0, "result": "OBJECTIVE COMPLETE",
                "steps": [{"call": "observe_self", "args": {}},
                          {"call": "walk_to", "args": {**goal, "why": "e2e: a long walk to "
                                                                       "take back during"}},
                          {"sleep": 60}]}
    scenario_path.write_text(json.dumps(scenario))
    return {"start": at, "goal": goal}


def setup_iron(h: Harness) -> dict:
    """The test character starts with Freeplay's kit and nothing else, where it was created."""
    given = h.rcon("dev_give", {"items": FREEPLAY_KIT, "clear": True})
    return {"start": h.rcon("dev_state", {})["position"], "inventory": given.get("inventory")}


def setup_areas(h: Harness, near: bool = True) -> dict:
    """Area specialists (areas.py) on a real model: dev_scene power (an infinity pipe feeding a
    boiler with AREAS_BOILER_COAL coal, a steam engine, two poles, three gear assemblers), a lab on the same
    network with no research set, and the character beside it with coal, burner inserters,
    chests and red science. The boiler runs dry a few game minutes in: power_short wakes the
    power specialist."""
    h.rcon("dev_give", {"items": {**FREEPLAY_KIT, **AREAS_KIT}, "clear": True})
    sc_ = h.rcon("dev_scene", {"kind": "power", "coal": AREAS_BOILER_COAL if near else 2})
    x1, y1 = sc_["area"]["x1"], sc_["area"]["y1"]
    lab = h.rcon("dev_place", {"name": "lab", "positions": [{"x": x1 + 14.5, "y": y1 + 20.5}]})
    # areas_power: the character stays where it was, away from the scene, so only the alert
    # tells the planner about the power
    at = h.rcon("dev_teleport", {"x": x1 + 6.5, "y": y1 + 24.5})["position"] if near \
        else h.rcon("dev_state", {})["position"]
    return {"scene": sc_, "lab": (lab.get("unit_numbers") or [None])[0], "start": at}


def fake_claude_bin() -> str:
    wrapper = E2E_DIR / "fake-claude.sh"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_CLAUDE}" "$@"\n')
    wrapper.chmod(0o755)
    return str(wrapper)


# ------------------------------------------------------------------ main

def cap_env(max_wall_s: float, max_calls: int, max_game_min: float | None) -> dict:
    env = {"AUTOPILOT_MAX_WALL_S": str(max_wall_s), "AUTOPILOT_MAX_TOOL_CALLS": str(max_calls)}
    if max_game_min is not None:
        env["AUTOPILOT_MAX_GAME_TICKS"] = str(int(max_game_min * 3600))
    return env


def resume_args(run: str, max_wall_s: float, max_calls: int,
                max_game_min: float | None) -> list[str]:
    args = ["resume", run, "--max-wall-s", str(max_wall_s), "--max-tool-calls", str(max_calls)]
    if max_game_min is not None:
        args += ["--max-game-min", str(max_game_min)]
    return args


STOPPED_ENDS = ("capped", "suspended")  # the run stays in the game, paused, resumable
EMERGENCY_AFTER_S = 300  # past --max-wall-s with the run still going: press take back


def run(scenario: str, max_wall_s: float, max_calls: int, max_game_min: float | None = None,
        resume: str | None = None, from_save: str | None = None,
        speed: float | None = None, fake: bool = False, module_plan: str | None = None,
        paste_offset: tuple[int, int] | None = None,
        sustained_gap_s: float | None = sc.SUSTAINED_GAP_S) -> dict:
    h = Harness()
    E2E_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    started_harness = False
    if from_save is not None:
        if resume is not None:
            raise RuntimeError("--from-save starts a new run; --resume continues one")
        if h._alive_pid("server") is not None:
            raise RuntimeError("--from-save starts the harness from the save: stop it first "
                               "(harness.py stop)")
        h.start(fresh_map=False, save=from_save)
        started_harness = True
    elif h._alive_pid("server") is None:
        if resume is not None:
            raise RuntimeError("--resume needs the harness still running, paused in that run")
        h.start(fresh_map=True)
        started_harness = True
    summary: dict = {"scenario": scenario, "caps": {"max_wall_s": max_wall_s,
                                                    "max_calls": max_calls,
                                                    "max_game_min": max_game_min},
                     "resume": resume, "from_save": from_save, "fake": fake}
    science = scenario in sc.SCIENCE
    daemon = None
    try:
        p = poll(h)
        if p["state"] != "idle" and resume is None:
            h.rcon("ap_end", {"run_id": p["run_id"], "reason": "e2e_cleanup"})
        extra_env: dict = {} if resume is not None else cap_env(max_wall_s, max_calls,
                                                                  max_game_min)
        if speed is not None:
            summary["speed"] = h.rcon("dev_speed", {"speed": speed})
        summary["chart"] = chart_like_a_client(h)
        # attacks and losses are counted per run (dev_pollution_report's counters)
        summary["pollution_at_start"] = h.rcon("dev_pollution_report", {"reset": True})
        # a resumed run, or one from a checkpoint save, keeps the world as it is
        fresh = resume is None and from_save is None
        if scenario == "chop":
            objective = CHOP_OBJECTIVE
            summary["setup"] = setup_chop(h) if fresh else None
            claude_bin = None  # the real `claude`
        elif scenario in ("areas", "areas_power"):
            objective = AREAS_OBJECTIVE if scenario == "areas" else AREAS_POWER_OBJECTIVE
            summary["setup"] = setup_areas(h, near=scenario == "areas") if fresh else None
            extra_env.setdefault("AUTOPILOT_SPECIALISTS", "all")
            claude_bin = None
        elif scenario == "iron":
            objective = IRON_OBJECTIVE
            summary["setup"] = setup_iron(h) if fresh else None
            claude_bin = None
        elif science:
            objective = sc.SCIENCE[scenario][0]
            if fake:
                summary["setup"] = sc.setup_fake(h, scenario, fresh=from_save is None
                                                 and resume is None)
                scen = E2E_DIR / f"{scenario}-scenario.json"
                sc.write_fake_scenario(scen, scenario)
                extra_env["FAKE_CLAUDE_SCENARIO"] = str(scen)
                claude_bin = fake_claude_bin()
            else:
                summary["setup"] = setup_iron(h) if fresh else None
                if fresh and scenario != "red":
                    summary["setup_note"] = ("a fresh map: the plan starts this scenario from "
                                             "the previous checkpoint's save (--from-save)")
                claude_bin = None
        else:
            objective = "e2e: take back mid-walk"
            scen = E2E_DIR / "take_back-scenario.json"
            summary["setup"] = setup_take_back(h, scen)
            extra_env["FAKE_CLAUDE_SCENARIO"] = str(scen)
            claude_bin = fake_claude_bin()
        wood0 = h.rcon("dev_state", {}).get("wood", 0)

        if resume is not None:
            run_dir = RUNS_DIR / resume
            if not (run_dir / "setup.json").is_file():
                found = sorted(RUNS_DIR.glob(f"*-{resume}"))
                if not found:
                    raise RuntimeError(f"no run {resume} under {RUNS_DIR}")
                run_dir = found[-1]
            timeline = run_dir / "timeline.jsonl"
            n0 = len(read_jsonl(timeline))
            daemon = Daemon(h, E2E_DIR / f"daemon-{scenario}.log", claude_bin, extra_env,
                            resume_args(run_dir.name, max_wall_s, max_calls, max_game_min))
            daemon.wait_polling()
            t0 = time.monotonic()
            run_id = json.loads((run_dir / "setup.json").read_text())["run_id"]
            objective = json.loads((run_dir / "setup.json").read_text())["objective"]
        else:
            daemon = Daemon(h, E2E_DIR / f"daemon-{scenario}.log", claude_bin, extra_env)
            daemon.wait_polling()
            t0 = time.monotonic()
            before = set(RUNS_DIR.glob("*")) if RUNS_DIR.exists() else set()
            r = h.rcon("dev_take_over", {"objective": objective})
            if not r.get("ok"):
                raise RuntimeError(f"dev_take_over failed: {r}")
            run_id = r["run_id"]
            run_dir = find_run_dir(run_id, before=before)
            timeline = run_dir / "timeline.jsonl"
            n0 = 0
        tick0 = poll(h)["tick"]
        summary.update(run_id=run_id, run_dir=str(run_dir), objective=objective)

        pressed, capped = None, None
        end_entry = None
        pollution_over_time = [sc.pollution_sample(h)] if science else []
        last_sample = time.monotonic()
        while True:
            entries = read_jsonl(timeline)[n0:]
            calls = [e for e in entries if e.get("kind") == "tool_call"]
            end_entry = next((e for e in reversed(entries) if e.get("kind") == "run_end"), None)
            p = poll(h)
            if end_entry and (p["state"] == "idle" or end_entry.get("reason") in STOPPED_ENDS):
                break
            wall = time.monotonic() - t0
            if pressed is None and p["state"] == "running":
                cmd = p.get("command") or {}
                if scenario == "take_back" and cmd.get("kind") == "walk_to" \
                        and cmd.get("status") == "running":
                    time.sleep(1.0)  # a second into the walk
                    pressed = {"at_wall_s": round(time.monotonic() - t0, 1),
                               "state": h.rcon("dev_state", {})}
                    h.rcon("dev_press_input", {})
                elif wall > max_wall_s + EMERGENCY_AFTER_S:
                    # the companion's own caps should have stopped it long ago
                    pressed = {"at_wall_s": round(wall, 1), "cap": True, "emergency": True}
                    h.rcon("dev_press_input", {})
            if wall > max_wall_s + EMERGENCY_AFTER_S + 120:
                raise RuntimeError(f"run did not end {wall:.0f}s after take over\n{daemon.log()}")
            if daemon.proc.poll() is not None:
                raise RuntimeError(f"daemon exited mid-run:\n{daemon.log()}")
            if science and time.monotonic() - last_sample >= sc.POLLUTION_EVERY_S:
                pollution_over_time.append(sc.pollution_sample(h))
                last_sample = time.monotonic()
            time.sleep(0.5)
        wall_s = time.monotonic() - t0
        p_end = poll(h)
        after = h.rcon("dev_state", {})
        if pressed and not pressed.get("cap"):
            pressed["after"] = {"position": after["position"],
                                "walking": after["walking_state"].get("walking")}

        if pressed and pressed.get("emergency"):
            capped = {"emergency_take_back": pressed}
        entries = read_jsonl(timeline)[n0:]
        calls = [e for e in entries if e.get("kind") == "tool_call"]
        init = next((e for e in reversed(entries) if e.get("kind") == "claude_init"), {})
        isolation = next((e for e in reversed(entries) if e.get("kind") == "isolation"), {})
        if end_entry.get("reason") == "capped":
            capped = {"cap": end_entry.get("cap"), "checkpoint": end_entry.get("checkpoint")}
        setup = json.loads((run_dir / "setup.json").read_text())
        mines = [c for c in calls if c.get("tool") == "mine"
                 and (c.get("result") or {}).get("status") == "finished"]
        trees_left = h.rcon("dev_find", {"what": "trees", "n": 20, "radius": 30})["trees"]
        gone = [m for m in mines if not any(
            t["name"] == (m["args"] or {}).get("name", t["name"])
            and dist(t["position"], m["args"]) < 0.1
            for t in trees_left if "x" in (m.get("args") or {}))]
        summary.update(
            wall_s=round(wall_s, 1), game_ticks=p_end["tick"] - tick0,
            action_ticks=sum(((c.get("result") or {}).get("report") or {}).get("ticks") or 0
                             for c in calls if isinstance((c.get("result") or {}).get("report"),
                                                          dict)),
            claude_init={"model": init.get("model"),
                         "claude_code_version": init.get("claude_code_version"),
                         "tools": init.get("tools"),
                         "mcp_servers": [(s.get("name"), s.get("status"))
                                         for s in init.get("mcp_servers") or []],
                         "permission_mode": init.get("permission_mode"),
                         "skills": init.get("skills"), "slash_commands": init.get("slash_commands"),
                         "plugins": [x.get("source") if isinstance(x, dict) else x
                                     for x in init.get("plugins") or []],
                         "memory_paths": sorted((init.get("memory_paths") or {}).keys())},
            isolation={"ok": isolation.get("ok"), "problems": isolation.get("problems")},
            isolation_ok=isolation.get("ok") is True,
            calls=len(calls),
            checkpoints=[{k: c.get(k) for k in ("n", "name", "reason", "tick", "ok")}
                         for c in entries if c.get("kind") == "checkpoint"],
            game_speed=setup.get("game_speed"),
            tool_calls=[summarise_call(c) for c in calls],
            run_end={k: end_entry.get(k) for k in ("reason", "exit_code", "objective_complete",
                                                  "gave_up", "objective_check")},
            objective_checks=[{k: v for k, v in e.items() if k not in ("ts", "kind")}
                              for e in entries if e.get("kind") == "objective_check"
                              and e.get("stage") == "end"],
            run_resumes=[{k: e.get(k) for k in ("after", "caps")}
                         for e in entries if e.get("kind") == "run_resume"],
            final_message_starts_with=((end_entry.get("last_result") or "")[:20] or None),
            transcript=transcript_counts(run_dir / "transcript.jsonl"),
            setup_seed=setup.get("seed"), extra_mods=setup.get("extra_mods"),
            lineage_id=setup.get("lineage_id"),
            wood_gained=after.get("wood", 0) - wood0, take_back=pressed, capped=capped,
            final_poll={"state": p_end["state"], "paused": p_end["paused"]})

        actions = [c for c in calls if c.get("tool") in ("walk_to", "mine", "continue_command",
                                                          "cancel")
                   and (c.get("result") or {}).get("reason") != "why_required"]  # refused: no action
        checks = {
            "init_tools_only_factorio": bool(init.get("tools")) and all(
                str(t).startswith("mcp__factorio__") or t == "ToolSearch"   # on-demand schemas
                for t in init["tools"]),
            "isolation_ok": isolation.get("ok") is True,
            "every_action_has_why": all(isinstance(c.get("why"), str) and c["why"].strip()
                                        for c in actions),
            "seed_matches": setup.get("seed") == MAP_SEED,
        }
        if end_entry.get("reason") in STOPPED_ENDS:
            checks["stopped_paused_in_the_run"] = (p_end["state"] == "running"
                                                   and p_end["paused"] is True)
        else:
            checks["back_to_idle_unpaused"] = (p_end["state"] == "idle"
                                               and p_end["paused"] is False)
        by_tool: dict = {}
        blocked: dict = {}
        for c in calls:
            by_tool[c.get("tool")] = by_tool.get(c.get("tool"), 0) + 1
            r = c.get("result") or {}
            if r.get("status") == "blocked":
                key = f"{c.get('tool')}:{r.get('reason')}"
                blocked[key] = blocked.get(key, 0) + 1
        if science:
            oc = end_entry.get("objective_check") or {}
            checks.update({
                "objective_check_passed": oc.get("status") == "passed",
                "ended_claude_finished": end_entry.get("reason") == "claude_finished",
                "not_capped": capped is None,
            })
            science_judges(h, scenario, summary, checks, calls, setup.get("lineage_id"),
                           module_plan or (sc.FAKE_PLAN["copy"] if fake else None),
                           paste_offset, sustained_gap_s)
            pollution_over_time.append(sc.pollution_sample(h))
            summary.update(pollution_over_time=pollution_over_time, calls_by_tool=by_tool,
                           blocked=blocked,
                           inventory_end=h.rcon("dev_give", {"items": {}}).get("inventory"))
        if scenario == "iron":
            iron = h.rcon("dev_iron_check", {})
            summary.update(world=iron, calls_by_tool=by_tool, blocked=blocked,
                           inventory_end=h.rcon("dev_give", {"items": {}}).get("inventory"))
            checks.update({
                "two_fuelled_drill_furnace_pairs_on_iron": iron.get("pairs", 0) >= 2,
                "iron_plates_produced_last_minute": (iron.get("iron_plates_per_min_1m") or 0) > 0,
                "objective_complete_claimed": bool(end_entry.get("objective_complete")),
                "not_capped": capped is None,
            })
        elif scenario in ("areas", "areas_power"):
            ends = [e for e in entries if e.get("kind") == "delegation"
                    and e.get("stage") == "end"]
            alerts = [e for e in entries if e.get("kind") == "specialist_alert"]
            boiler = ((summary.get("setup") or {}).get("scene") or {}).get("boiler") or {}
            fuel = h.rcon("dev_insert", {"unit_number": boiler.get("unit_number"),
                                         "items": {}}) if boiler else {}
            summary.update(
                calls_by_tool=by_tool, blocked=blocked,
                specialist_sessions=[{k: e.get(k) for k in ("area", "status", "halt", "calls",
                                                           "game_minutes", "model", "usage")}
                                     for e in ends],
                specialist_alerts=[{"area": e.get("area"),
                                    "event": (e.get("alert") or {}).get("event")}
                                   for e in alerts],
                calls_by_agent={a: sum(1 for c in calls if c.get("agent") == a)
                                for a in sorted({str(c.get("agent")) for c in calls
                                                 if c.get("agent")})},
                boiler_end=fuel, research_end=h.rcon("ap_research", {}),
                area_notes={p.stem: p.read_text()[:400] for p in
                            sorted((run_dir.parent / "lineages" / str(setup.get("lineage_id"))
                                    / "areas").glob("*.md"))})
            checks.update({
                "power_alert_woke_the_specialist": any(a.get("area") == "power" for a in alerts),
                "a_specialist_finished": any(e.get("status") == "done" for e in ends),
                "boiler_fuelled_at_end": ((fuel.get("contents") or {}).get("coal") or 0) > 0,
                "not_capped": capped is None,
            })
        elif scenario == "chop":
            used = {c.get("tool") for c in calls}
            checks.update({
                "called_observe_scan_walk_mine": {"observe_self", "scan", "walk_to",
                                                  "mine"} <= used,
                "tree_gone": bool(mines) and len(gone) == len(mines),
                "wood_gained": after.get("wood", 0) > wood0,
                "objective_complete": bool(end_entry.get("objective_complete")),
                "ended_claude_finished": end_entry.get("reason") == "claude_finished",
                "not_capped": capped is None,
            })
        elif scenario == "take_back":
            walk = next((c for c in calls if c.get("tool") == "walk_to"), None)
            checks.update({
                "ended_take_back": end_entry.get("reason") == "take_back",
                "pressed_mid_walk": bool(pressed),
                "walk_interrupted_or_cut": walk is None or (
                    (walk.get("result") or {}).get("status") == "interrupted"),
                "stopped_short_of_goal": bool(pressed) and dist(
                    after["position"], summary["setup"]["goal"]) > 5,
                "not_walking_after": not after["walking_state"].get("walking"),
            })
        summary["checks"] = checks
        summary["ok"] = all(checks.values())
        return summary
    finally:
        if daemon is not None:
            summary["daemon_exit"] = daemon.stop()
            log = daemon.log()
            summary["daemon_warnings"] = [ln.split(": ", 1)[-1] for ln in log.splitlines()
                                          if " WARNING " in ln or " ERROR " in ln]
        if speed is not None and h._alive_pid("server") is not None:
            try:
                h.rcon("dev_speed", {"speed": 1})
            except Exception:  # noqa: BLE001 - best effort while tearing down
                pass
        if started_harness:
            h.stop()


def science_judges(h: Harness, scenario: str, summary: dict, checks: dict, calls: list[dict],
                   lineage_id: str | None, module_plan: str | None,
                   paste_offset: tuple[int, int] | None,
                   sustained_gap_s: float | None = sc.SUSTAINED_GAP_S,
                   sustained_informational: bool = False) -> None:
    """The science judges after a run (or on a save, --judge-only), into summary and checks:
    judge (10 game minutes now), judge_sustained (another window sustained_gap_s later; in ok,
    or informational with sustained_informational), pollution; copy: the tiled check and the
    blueprint copy check."""
    item = sc.SCIENCE[scenario][1]
    judge = sc.science_judge(h, scenario)
    summary["judge"] = judge
    checks.update({"judge_rate_met": judge["rate_met"],
                   "judge_machines_placed_by_run": judge["all_placed_by_run"]})
    info = summary.setdefault("informational_checks", {})
    if sustained_gap_s is not None:
        sus = sc.sustained_judge(h, scenario, judge, gap_s=sustained_gap_s)
        summary["judge_sustained"] = sus
        (info if sustained_informational else checks)["judge_sustained_rate_met"] = \
            sus["rate_met"]
    summary["pollution"] = sc.pollution(h)
    if scenario != "copy":
        return
    tiled = sc.tiled_check(calls)
    summary["tiled_check"] = tiled
    checks["plan_check_tiled_ok"] = bool(tiled and tiled["ok"])
    rec = sc.stored_plan(RUNS_DIR, lineage_id, module_plan) if module_plan else None
    bbox = ((rec or {}).get("summary") or {}).get("bbox")
    if bbox:
        bp = sc.blueprint_copy_check(h, bbox, item, offset=paste_offset,
                                     plan=(rec or {}).get("plan"))
        summary["blueprint_copy"] = {"plan": module_plan, **bp}
        checks["blueprint_copy_doubles"] = bool(bp.get("passed"))
    else:
        summary["blueprint_copy"] = {
            "skipped": f"no stored plan {module_plan!r} of lineage {lineage_id} (--module-plan "
                       "names Claude's module)"}


def _fake_session(h: Harness, daemon: Daemon, objective: str, timeout_s: float) -> dict:
    """One fake-Claude session: take over with `objective`, wait for its run_end and the game
    back to idle; its run dir, tool calls and end."""
    before = set(RUNS_DIR.glob("*")) if RUNS_DIR.exists() else set()
    r = h.rcon("dev_take_over", {"objective": objective})
    if not r.get("ok"):
        raise RuntimeError(f"dev_take_over failed: {r}")
    run_dir = find_run_dir(r["run_id"], before=before)
    deadline = time.monotonic() + timeout_s
    while True:
        entries = read_jsonl(run_dir / "timeline.jsonl")
        end = next((e for e in reversed(entries) if e.get("kind") == "run_end"), None)
        if end and poll(h)["state"] == "idle":
            break
        if daemon.proc.poll() is not None:
            raise RuntimeError(f"daemon exited mid-run:\n{daemon.log()}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"session {r['run_id']} did not end in {timeout_s:.0f}s")
        time.sleep(0.5)
    setup = json.loads((run_dir / "setup.json").read_text())
    return {"run_id": r["run_id"], "run_dir": run_dir, "end": end,
            "lineage_id": setup.get("lineage_id"),
            "calls": [e for e in entries if e.get("kind") == "tool_call"]}


def run_script_copy(speed: float | None = None) -> dict:
    """Scenario script_copy (fake Claude, two sessions on one fresh map); see the module doc."""
    import call_report
    h = Harness()
    E2E_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if h._alive_pid("server") is not None:
        raise RuntimeError("script_copy starts the harness on a fresh map: stop it first "
                           "(harness.py stop)")
    h.start(fresh_map=True)
    wall, calls_cap, game_min = sc.SCRIPT_COPY_CAPS
    summary: dict = {"scenario": "script_copy", "fake": True,
                     "caps": {"max_wall_s": wall, "max_calls": calls_cap,
                              "max_game_min": game_min}}
    daemon = None
    try:
        if speed is not None:
            summary["speed"] = h.rcon("dev_speed", {"speed": speed})
        summary["chart"] = chart_like_a_client(h)
        setup = sc.setup_script_copy(h)
        summary["setup"] = setup
        first, second = sc.script_copy_sessions(setup["x0"], setup["y0"])
        scen = E2E_DIR / "script_copy-scenario.json"
        sc.write_session(scen, first, "e2e-script-copy-1")
        daemon = Daemon(h, E2E_DIR / "daemon-script_copy.log", fake_claude_bin(),
                        {**cap_env(wall, calls_cap, game_min),
                         "FAKE_CLAUDE_SCENARIO": str(scen),
                         # the fake reads nothing there; keep it off the real config dir
                         "AUTOPILOT_CLAUDE_CONFIG_DIR": str(E2E_DIR / "claude-config")})
        daemon.wait_polling()
        t0 = time.monotonic()
        s1 = _fake_session(h, daemon, sc.SCRIPT_COPY_OBJECTIVE, wall)
        sc.write_session(scen, second, "e2e-script-copy-2")
        s2 = _fake_session(h, daemon, sc.SCRIPT_COPY_AGAIN_OBJECTIVE, wall)
        summary["wall_s"] = round(time.monotonic() - t0, 1)
        sessions = []
        for s in (s1, s2):
            rep = call_report.report(s["run_dir"])
            sessions.append({"run_id": s["run_id"], "run_dir": str(s["run_dir"]),
                             "lineage_id": s["lineage_id"],
                             "run_end": {k: s["end"].get(k) for k in ("reason", "exit_code")},
                             "tool_calls": [summarise_call(c) for c in s["calls"]],
                             "scripts": rep["scripts"],
                             "entities_planned": rep.get("entities_planned"),
                             "entities_placed": rep.get("entities_placed")})
        summary["sessions"] = sessions
        checks = sc.script_copy_checks(s1["calls"], s2["calls"], setup["x0"], setup["y0"])
        checks.update({
            "both_sessions_claude_finished": all(s["end"].get("reason") == "claude_finished"
                                                 for s in (s1, s2)),
            "same_lineage": bool(s1["lineage_id"]) and s1["lineage_id"] == s2["lineage_id"],
            "script_counts": sessions[0]["scripts"].get("written") == 1
            and sessions[0]["scripts"].get("runs") == 2
            and sessions[0]["scripts"].get("reruns_other_params") == 1
            and sessions[1]["scripts"].get("runs") == 1,
        })
        p_end = poll(h)
        checks["back_to_idle_unpaused"] = p_end["state"] == "idle" and p_end["paused"] is False
        summary["checks"] = checks
        summary["ok"] = all(checks.values())
        return summary
    finally:
        if daemon is not None:
            summary["daemon_exit"] = daemon.stop()
            summary["daemon_warnings"] = [ln.split(": ", 1)[-1]
                                          for ln in daemon.log().splitlines()
                                          if " WARNING " in ln or " ERROR " in ln]
        h.stop()


def lineage_calls(lineage_id: str | None) -> tuple[Path | None, list[dict]]:
    """The tool calls of the lineage's latest run (its timeline), for the judges that read
    Claude's calls."""
    if not lineage_id or not RUNS_DIR.exists():
        return None, []
    for d in sorted(RUNS_DIR.iterdir(), reverse=True):
        try:
            setup = json.loads((d / "setup.json").read_text())
        except (OSError, ValueError):
            continue
        if setup.get("lineage_id") == lineage_id:
            calls = [e for e in read_jsonl(d / "timeline.jsonl") if e.get("kind") == "tool_call"]
            return d, calls
    return None, []


def judge_only(scenario: str, from_save: str, module_plan: str | None = None,
               lineage_id: str | None = None, speed: float | None = None,
               paste_offset: tuple[int, int] | None = None,
               sustained_gap_s: float | None = sc.SUSTAINED_GAP_S,
               sustained_informational: bool = False) -> dict:
    """The judges alone on a save: the harness started from it, no daemon, no Claude, no run.
    The lineage id is the save's own (ap_setup without a proposal changes nothing), unless
    given; the tiled check reads the lineage's latest run's calls."""
    h = Harness()
    if h._alive_pid("server") is not None:
        raise RuntimeError("--judge-only starts the harness from the save: stop it first "
                           "(harness.py stop)")
    h.start(fresh_map=False, save=from_save)
    summary: dict = {"scenario": scenario, "judge_only": True, "from_save": from_save,
                     "module_plan": module_plan}
    checks: dict = {}
    try:
        p = poll(h)
        summary["state_at_start"] = {"state": p.get("state"), "paused": p.get("paused"),
                                     "tick": p.get("tick")}
        if p["state"] != "idle":
            h.rcon("ap_end", {"run_id": p["run_id"], "reason": "e2e_judge_only"})
        setup = h.rcon("ap_setup", {})
        summary["save_lineage_id"] = setup.get("lineage_id")
        lineage = lineage_id or setup.get("lineage_id")
        summary["lineage_id"] = lineage
        if lineage_id and setup.get("lineage_id") not in (None, lineage_id):
            summary["lineage_note"] = "--lineage-id differs from the save's own"
        if speed is not None:
            summary["speed"] = h.rcon("dev_speed", {"speed": speed})
        summary["chart"] = chart_like_a_client(h)
        run_dir, calls = lineage_calls(lineage)
        summary["calls_from"] = str(run_dir) if run_dir else None
        science_judges(h, scenario, summary, checks, calls, lineage, module_plan,
                       paste_offset, sustained_gap_s, sustained_informational)
        summary["checks"] = checks
        summary["ok"] = all(checks.values())
        return summary
    finally:
        if speed is not None and h._alive_pid("server") is not None:
            try:
                h.rcon("dev_speed", {"speed": 1})
            except Exception:  # noqa: BLE001 - best effort while tearing down
                pass
        h.stop()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="e2e.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("scenario", choices=["chop", "take_back", "iron", "areas", "areas_power", *sc.SCIENCE,
                                         "script_copy"])
    ap.add_argument("--max-wall-s", type=float, default=None,
                    help="the run's wall-time cap (companion), all sessions together "
                         "(default 600; science scenarios: the plan's)")
    ap.add_argument("--max-calls", type=int, default=None,
                    help="the run's tool-call cap (companion), all sessions together "
                         "(default 40; science scenarios: the plan's)")
    ap.add_argument("--max-game-min", type=float, default=None,
                    help="the run's game-time cap in game minutes from its start (companion; "
                         "science scenarios: the plan's)")
    ap.add_argument("--fake", action="store_true",
                    help="science scenarios: tests/fake_claude.py on a test fixture (no usage)")
    ap.add_argument("--module-plan", metavar="NAME",
                    help="copy: Claude's stored module plan to blueprint (fake: green-module)")
    ap.add_argument("--paste-offset", metavar="DX,DY",
                    help="copy: where the blueprint paste goes, whole tiles (default: a free "
                         "spot found by dev_free_spot)")
    ap.add_argument("--judge-only", action="store_true",
                    help="with --from-save: start the harness from the save and run only the "
                         "judges (no daemon, no Claude, no run)")
    ap.add_argument("--lineage-id", metavar="ID",
                    help="--judge-only: the lineage whose stored plans and calls are read "
                         "(default: the save's own, from ap_setup)")
    ap.add_argument("--sustained-gap-min", type=float, default=sc.SUSTAINED_GAP_S / 60,
                    help="science scenarios: game minutes from the judge's window to the "
                         "sustained one (default 20; 0 or less: no sustained window)")
    ap.add_argument("--sustained-informational", action="store_true",
                    help="--judge-only: keep judge_sustained_rate_met out of ok "
                         "(informational_checks); without it the sustained window counts")
    ap.add_argument("--resume", metavar="RUN",
                    help="resume this capped or suspended run (harness running, paused in it)")
    ap.add_argument("--from-save", metavar="NAME",
                    help="start the harness from this checkpoint save (harness stopped)")
    ap.add_argument("--speed", type=float, default=None,
                    help="game.speed on the test server (dev_speed, at most 4)")
    a = ap.parse_args(argv)
    if a.speed is not None and not 0.25 <= a.speed <= 4:
        ap.error("--speed must be 0.25..4")
    if a.fake and a.scenario not in sc.SCIENCE:
        ap.error("--fake is for the science scenarios (take_back is always fake)")
    if a.judge_only and (a.scenario not in sc.SCIENCE or not a.from_save or a.fake
                         or a.resume):
        ap.error("--judge-only needs a science scenario and --from-save (no --fake, --resume)")
    if a.lineage_id and not a.judge_only:
        ap.error("--lineage-id is for --judge-only (a run reads its own)")
    if a.sustained_informational and not a.judge_only:
        ap.error("--sustained-informational is for --judge-only (a run's sustained window "
                 "always counts)")
    if a.scenario == "script_copy" and (a.fake or a.resume or a.from_save or a.judge_only):
        ap.error("script_copy is always fake and starts a fresh map (no --fake, --resume, "
                 "--from-save, --judge-only)")
    gap = a.sustained_gap_min * 60 if a.sustained_gap_min > 0 else None
    wall, calls, game_min = (600, 40, None)
    if a.scenario in sc.SCIENCE:
        wall, calls, game_min = sc.SCIENCE[a.scenario][3]
    wall = a.max_wall_s if a.max_wall_s is not None else wall
    calls = a.max_calls if a.max_calls is not None else calls
    game_min = a.max_game_min if a.max_game_min is not None else game_min
    offset = None
    if a.paste_offset:
        try:
            dx, dy = (int(v) for v in a.paste_offset.split(","))
        except ValueError:
            ap.error("--paste-offset is DX,DY in whole tiles")
        offset = (dx, dy)
    E2E_DIR.mkdir(parents=True, exist_ok=True)
    if a.judge_only:
        summary = judge_only(a.scenario, a.from_save, a.module_plan, a.lineage_id, a.speed,
                             offset, gap, a.sustained_informational)
        out = E2E_DIR / f"{a.scenario}-judge-only-summary.json"
    elif a.scenario == "script_copy":
        summary = run_script_copy(a.speed)
        out = E2E_DIR / "script_copy-summary.json"
    else:
        summary = run(a.scenario, wall, calls, game_min, a.resume, a.from_save, a.speed,
                      fake=a.fake, module_plan=a.module_plan, paste_offset=offset,
                      sustained_gap_s=gap)
        out = E2E_DIR / f"{a.scenario}-summary.json"
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    if a.scenario == "iron" or a.scenario in sc.SCIENCE:  # hundreds of calls: print the totals, the full list is in the file
        short = {k: v for k, v in summary.items() if k != "tool_calls"}
        short["tool_calls"] = len(summary.get("tool_calls") or [])
        short["summary_file"] = str(out)
        print(json.dumps(short, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
