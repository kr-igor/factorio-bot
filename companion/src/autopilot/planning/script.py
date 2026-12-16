"""plan_script, the parent side: run one of Claude's layout scripts in the sandbox.

Claude's code is data here. This module never execs, evals, compiles for execution or imports
it: it only parses it with `ast` (sandbox/gate.py) to refuse it early with a line number. The
code runs only in the sandbox child (sandbox/child.py), a separate CPython process confined by
five layers, each tested on its own in tests/test_sandbox_escape.py:

1. seatbelt - the OS boundary: /usr/bin/sandbox-exec with sandbox/profile.sb (deny by
   default; reads only the interpreter's install and the three sandbox files; no writes, no
   network, no fork, exec only of the interpreter, signals only to itself).
2. rlimits  - set in the child before the script runs: CPU soft/hard, FSIZE 0, NOFILE = the
   descriptors already open, NPROC 0, CORE 0.
3. gate     - the AST allowlist (sandbox/gate.py), here and again in the child.
4. builtins - a curated builtins dict; `import` returns only views of math, itertools, plankit.
5. audit    - a PEP 578 hook in the child: once the script runs, any audit event ends the run.

Always on, whatever `layers` says: the parent watchdog (wall clock, resident memory polled
through libproc's proc_pid_rusage, the stdout cap) and the emptied environment and private
working directory. The child runs in its own session and is killed by process group, by PID.

Also here: canonical_plan / plan_sha256 (a script's plan in build_plan's format, on the 0.5
grid, hashed over compact sorted-key JSON), check_schema / check_params (the small params_schema
format of our own) and ScriptStore (Claude's scripts by name, one JSON file per script, in the
game lineage's directory: runs.Run.scripts_dir).

`layers` exists only for the escape tests. tools.py never passes it (a test checks).

Interpreter flags: `-s -S -B -P`, not `-I`. `-I` implies `-E`, which ignores PYTHONHASHSEED, and
a random hash seed makes set iteration order (and so a plan) vary between runs. The environment
is built from nothing here (three variables), so -E has nothing to protect against.

Measured on the dev machine (macOS 26.7.3, Apple silicon, CPython 3.11.18; see
docs/archive/superpowers/specs/2026-12-09-plan-script-results.md, "Task 2"):
- startup to the first (and only) byte of a trivial script's result: median 35 ms (33-38 ms
  over 20 runs), sandbox-exec, interpreter start and the child's imports included;
- `while True: pass` and `10**10**10` end `timeout` after 2.06 s (SIGXCPU at the 2 s CPU soft
  limit; the 5 s wall clock never fired);
- `b"a" * 10**10` and `[0] * 10**9` end `memory_limit` after 54-69 ms. The footprint last seen
  before the kill: 270-376 MB at a 10 ms poll, 260-316 MB at 5 ms, 257-279 MB at 2 ms. The poll
  is 5 ms (macOS has no hard per-process memory cap; RLIMIT_AS/DATA/RSS fail with ValueError);
- the whole prototype snapshot (tests/data/game-2.1.25.json, 434 KB) as facts on stdin adds
  about 6 ms (median 41 ms against 35 ms).
"""
from __future__ import annotations

import ast
import asyncio
import ctypes
import ctypes.util
import dataclasses
import hashlib
import json
import math
import os
import platform
import re
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from autopilot.planning import blocks, plans
from autopilot.planning.geometry import DIRECTIONS
from autopilot.planning.sandbox import gate

RUNNER_VERSION = "1"

SANDBOX_DIR = Path(__file__).resolve().parent / "sandbox"
CHILD = SANDBOX_DIR / "child.py"
GATE = SANDBOX_DIR / "gate.py"
PLANKIT = SANDBOX_DIR / "plankit.py"
PROFILE = SANDBOX_DIR / "profile.sb"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

LAYERS = ("seatbelt", "rlimits", "gate", "builtins", "audit")
ALL = frozenset(LAYERS)

CHILD_ENV = {"PYTHONHASHSEED": "0", "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}
PY_FLAGS = ("-s", "-S", "-B", "-P")

MAX_PLAN_ENTRIES = 2000      # plans.MAX_STORED_ENTRIES; the player, 2026-12-09
PLAN_KEYS = ("entities", "lines")


@dataclasses.dataclass(frozen=True)
class Limits:
    """Every limit of a script run, in one place (the player's answers, 2026-12-09)."""
    cpu_soft_s: int = 2               # RLIMIT_CPU soft: SIGXCPU -> timeout
    cpu_hard_s: int = 3               # RLIMIT_CPU hard: SIGKILL -> timeout
    wall_s: float = 5.0               # parent watchdog -> timeout (killed)
    memory_bytes: int = 256 * 2**20   # phys footprint, parent watchdog -> memory_limit (killed)
    poll_s: float = 0.005             # watchdog poll (measured: 10 ms let a burst reach 376 MB)
    stdout_bytes: int = 2 * 2**20     # child's stdout -> output_too_large (killed)
    print_chars: int = 2048           # captured print returned, then cut (printed_cut)
    code_bytes: int = 16384           # UTF-8 -> bad_args
    params_bytes: int = 4096          # JSON -> bad_args
    params_keys: int = 30             # -> bad_args
    plan_entries: int = MAX_PLAN_ENTRIES  # -> bad_result
    recursion: int = 400              # RecursionError in the traceback
    stdin_bytes: int = 4 * 2**20      # the child refuses more
    # No cap on the number of scripts per game (the player, 2026-12-09: no limit on how much
    # Claude may manage; only result sizes and per-run resources are bounded).


LIMITS = Limits()


# --- hashing ------------------------------------------------------------------------------------

def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def runner_version() -> str:
    return f"{RUNNER_VERSION}+py{platform.python_version()}"


# --- the interpreter and the profile --------------------------------------------------------------

def interpreter() -> str:
    """The real file behind this process's python (the venv symlink resolved)."""
    return os.path.realpath(sys.executable)


def _prefix() -> str:
    return os.path.realpath(sys.base_prefix)


def _command(layers: frozenset[str]) -> list[str]:
    py = interpreter()
    child = os.path.realpath(CHILD)
    argv = [py, *PY_FLAGS, child]
    if "seatbelt" not in layers:
        return argv
    params = {"PYTHON": py, "PREFIX": _prefix(), "CHILD": child,
              "GATE": os.path.realpath(GATE), "PLANKIT": os.path.realpath(PLANKIT)}
    cmd = [SANDBOX_EXEC]
    for k, v in params.items():
        cmd += ["-D", f"{k}={v}"]
    return cmd + ["-f", os.path.realpath(PROFILE), *argv]


# --- resident memory of the child -----------------------------------------------------------------

class _RusageInfoV0(ctypes.Structure):
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16),
                ("ri_user_time", ctypes.c_uint64), ("ri_system_time", ctypes.c_uint64),
                ("ri_pkg_idle_wkups", ctypes.c_uint64), ("ri_interrupt_wkups", ctypes.c_uint64),
                ("ri_pageins", ctypes.c_uint64), ("ri_wired_size", ctypes.c_uint64),
                ("ri_resident_size", ctypes.c_uint64), ("ri_phys_footprint", ctypes.c_uint64),
                ("ri_proc_start_abstime", ctypes.c_uint64),
                ("ri_proc_exit_abstime", ctypes.c_uint64)]


_libproc = None


def _proc_pid_rusage():
    global _libproc
    if _libproc is None:
        try:
            lib = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib",
                              use_errno=True)
            fn = lib.proc_pid_rusage
            fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            fn.restype = ctypes.c_int
            _libproc = fn
        except (OSError, AttributeError):
            _libproc = False
    return _libproc or None


async def memory_of(pid: int) -> int | None:
    """The child's physical footprint in bytes (what Activity Monitor shows), or None."""
    fn = _proc_pid_rusage()
    if fn is not None:
        info = _RusageInfoV0()
        if fn(pid, 0, ctypes.byref(info)) == 0:
            return int(max(info.ri_phys_footprint, info.ri_resident_size))
        return None  # the process is gone (or not ours): nothing to measure
    p = None
    try:  # fallback when libproc is unusable: ps (resident set size in KiB)
        p = await asyncio.create_subprocess_exec(
            "/bin/ps", "-o", "rss=", "-p", str(pid), stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
        out, _ = await p.communicate()
        return int(out.strip()) * 1024 if out.strip() else None
    except (OSError, ValueError):
        return None
    finally:
        if p is not None and p.returncode is None:  # cancelled mid-poll: reap our own ps
            try:
                p.kill()
            except ProcessLookupError:
                pass
            await asyncio.shield(p.wait())


def _kill_group(pid: int) -> None:
    """SIGKILL the child's process group (it is a session leader: pgid == pid). By PID only."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# --- argument checks (before any process starts) ----------------------------------------------------

def _bad_args(message: str) -> dict:
    return {"status": "error", "reason": "bad_args",
            "error": {"kind": "bad_args", "message": message}}


def _check_inputs(code: str | bytes, params: Any, limits: Limits) -> tuple[str | None, dict | None]:
    if isinstance(code, (bytes, bytearray)):
        try:
            code = bytes(code).decode("utf-8")
        except UnicodeDecodeError as e:
            return None, _bad_args(f"code is not UTF-8 (byte {e.start})")
    if not isinstance(code, str):
        return None, _bad_args("code must be a string")
    try:
        size = len(code.encode("utf-8"))
    except UnicodeEncodeError:
        return None, _bad_args("code is not valid UTF-8 text")
    if size > limits.code_bytes:
        return None, _bad_args(f"code is {size} bytes; at most {limits.code_bytes}")
    if "\x00" in code:
        return None, _bad_args(f"code holds a NUL byte (line {code[:code.index(chr(0))].count(chr(10)) + 1})")
    if not isinstance(params, dict):
        return None, _bad_args("params must be a JSON object")
    if len(params) > limits.params_keys:
        return None, _bad_args(f"params has {len(params)} keys; at most {limits.params_keys}")
    try:
        p_json = canonical_json(params)
    except (TypeError, ValueError) as e:
        return None, _bad_args(f"params are not plain JSON: {e}")
    if len(p_json.encode("utf-8")) > limits.params_bytes:
        return None, _bad_args(f"params are over {limits.params_bytes} bytes of JSON")
    return code, None


def gate_check(code: str, name: str = "script") -> dict | None:
    """Parse and gate (never run). None when it passes, else the error result."""
    try:
        gate.check_source(code, f"<{name}>")
    except gate.GateError as e:
        err = {"kind": "gate", "message": e.reason}
        if e.line:
            err["line"] = e.line
        return {"status": "error", "reason": "forbidden", "error": err}
    except SyntaxError as e:
        err = {"kind": "SyntaxError", "message": e.msg or "invalid syntax"}
        if e.lineno:
            err["line"] = e.lineno
        return {"status": "error", "reason": "script_error", "error": err}
    except ValueError as e:
        return {"status": "error", "reason": "script_error",
                "error": {"kind": "ValueError", "message": str(e)[:300]}}
    return None


# --- the plan's shape (the parent trusts nothing the child says) ---------------------------------------

def check_plan_shape(plan: Any, limits: Limits = LIMITS) -> str | None:
    """None when `plan` is {entities: [dict], lines: [dict]} within the entry cap, else why not.
    build_plan's full format is checked later (canonical_plan, _plan_arg)."""
    if not isinstance(plan, dict):
        return f"layout(params) must return a dict with 'entities' and 'lines', not a " \
               f"{type(plan).__name__}"
    extra = sorted(k for k in plan if k not in PLAN_KEYS)
    if extra:
        return f"unexpected keys in the result: {', '.join(repr(k)[:40] for k in extra[:5])} " \
               f"(only 'entities' and 'lines')"
    n = 0
    for k in PLAN_KEYS:
        v = plan.get(k, [])
        if not isinstance(v, list):
            return f"'{k}' must be a list, not a {type(v).__name__}"
        for i, e in enumerate(v):
            if not isinstance(e, dict):
                return f"{k}[{i}] must be a dict, not a {type(e).__name__}"
        n += len(v)
    if n > limits.plan_entries:
        return f"the plan has {n} entries; at most {limits.plan_entries}"
    return None


def _no_constants(s: str) -> Any:
    raise ValueError(f"{s} is not a finite number")


# --- run -------------------------------------------------------------------------------------------

async def run(code: str | bytes, params: Any = None, facts: Any = None, *, name: str = "script",
              limits: Limits = LIMITS, layers: frozenset[str] = ALL,
              _selftest_probe: str | None = None) -> dict:
    """Run `layout(params)` of `code` in the sandbox. Always returns a dict:
    {status: "ok", plan, plan_sha256, printed?, printed_cut?, cpu_ms, wall_ms, peak_memory,
     code_sha256, params_sha256, facts_sha256, runner_version}
    or {status: "error", reason, error: {kind, message, line?, traceback?}, printed?, ...}.
    reason: bad_args, forbidden, script_error, timeout, memory_limit, output_too_large,
    bad_result, script_unavailable."""
    layers = frozenset(layers)
    if not layers <= ALL:
        raise ValueError(f"unknown layers: {sorted(layers - ALL)}")
    params = {} if params is None else params
    code, err = _check_inputs(code, params, limits)
    if err:
        return err
    if "seatbelt" in layers and not os.path.exists(SANDBOX_EXEC):
        return unavailable("no /usr/bin/sandbox-exec on this system")
    if sys.platform != "darwin":
        return unavailable(f"no sandbox for {sys.platform}; plan_script runs on macOS only")
    if layers == ALL and _selftest_probe is None:
        ok, why = await available()  # once per process; a broken boundary never runs code
        if not ok:
            return unavailable(why)
    if "gate" in layers:
        rejected = gate_check(code, name)
        if rejected:
            return rejected
    facts_json = canonical_json(facts)
    hashes = {"code_sha256": sha256_text(code), "params_sha256": sha256_text(canonical_json(params)),
              "facts_sha256": sha256_text(facts_json), "runner_version": runner_version()}
    message = {"code": code, "name": name, "params": params, "layers": sorted(layers - {"seatbelt"}),
               "limits": {"cpu_soft": limits.cpu_soft_s, "cpu_hard": limits.cpu_hard_s,
                          "recursion": limits.recursion, "print_cap": limits.print_chars}}
    if _selftest_probe:
        message["selftest"] = _selftest_probe
    payload = (canonical_json(message)[:-1] + ',"facts":' + facts_json + "}").encode("utf-8")
    if len(payload) > limits.stdin_bytes:
        return _bad_args(f"code, params and facts are over {limits.stdin_bytes} bytes")

    out = await _spawn(payload, layers, limits)
    out.update(hashes)
    return out


async def _spawn(payload: bytes, layers: frozenset[str], limits: Limits) -> dict:
    workdir = tempfile.mkdtemp(prefix="ap-script-")
    os.chmod(workdir, 0o700)
    t0 = time.monotonic()
    killed: list[str] = []
    peak = 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *_command(layers), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=dict(CHILD_ENV), cwd=os.path.realpath(workdir),
            start_new_session=True, close_fds=True)
        pid = proc.pid

        async def feed():
            try:
                proc.stdin.write(payload)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        async def read_out():
            buf = bytearray()
            over = False
            while True:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    return bytes(buf)
                if over:
                    continue  # killed: drain to EOF so the pipe closes cleanly
                buf += chunk
                if len(buf) > limits.stdout_bytes:
                    over = True
                    if not killed:
                        killed.append("output_too_large")
                    _kill_group(pid)
                    del buf[limits.stdout_bytes:]

        async def read_err():
            tail = b""
            while True:
                chunk = await proc.stderr.read(65536)
                if not chunk:
                    return tail
                tail = (tail + chunk)[-2048:]

        async def watchdog():
            nonlocal peak
            deadline = t0 + limits.wall_s
            while proc.returncode is None:
                mem = await memory_of(pid)
                if mem is not None:
                    peak = max(peak, mem)
                    if mem > limits.memory_bytes:
                        if not killed:
                            killed.append("memory_limit")
                        _kill_group(pid)
                        return
                if time.monotonic() > deadline:
                    if not killed:
                        killed.append("timeout")
                    _kill_group(pid)
                    return
                await asyncio.sleep(limits.poll_s)

        feeder = asyncio.create_task(feed())
        dog = asyncio.create_task(watchdog())
        try:
            stdout, stderr = await asyncio.gather(read_out(), read_err())
            rc = await proc.wait()
            await feeder  # the child is gone: the write ends (or fails) and stdin is closed
        finally:
            dog.cancel()
            if proc.returncode is None:  # cancelled from outside: never leave the child behind
                _kill_group(pid)
                await proc.wait()
            if not feeder.done():
                feeder.cancel()
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
            # Let the pipes' connection_lost callbacks run, so the subprocess transport closes
            # itself here and not in a garbage collection after the event loop is gone.
            transport = getattr(proc, "_transport", None)
            for _ in range(20):
                if transport is None or transport.is_closing():
                    break
                await asyncio.sleep(0)
        wall_ms = int((time.monotonic() - t0) * 1000)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    base = {"wall_ms": wall_ms, "peak_memory": peak}
    if killed:
        return {"status": "error", "reason": killed[0], "error": _limit_error(killed[0], limits, peak),
                **base}
    if rc in (-signal.SIGXCPU, -signal.SIGKILL):
        return {"status": "error", "reason": "timeout", "error": _limit_error("timeout", limits, peak),
                **base}
    if not stdout:
        tail = stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        return {"status": "error", "reason": "script_error",
                "error": {"kind": "no_result",
                          "message": f"no result (exit status {rc})"
                                     + (f": {tail[0][:200]}" if tail[0] else "")},
                **base}
    try:
        res = json.loads(stdout, parse_constant=_no_constants)
    except ValueError as e:
        return {"status": "error", "reason": "script_error",
                "error": {"kind": "no_result", "message": f"unreadable result ({str(e)[:120]}; "
                                                          f"exit status {rc})"}, **base}
    if not isinstance(res, dict) or res.get("status") not in ("ok", "error"):
        return {"status": "error", "reason": "script_error",
                "error": {"kind": "no_result", "message": "unreadable result"}, **base}
    out = {"status": res["status"]}
    for k in ("reason", "error", "printed", "printed_cut", "cpu_ms", "selftest"):
        if k in res:
            out[k] = res[k]
    if isinstance(out.get("printed"), str):
        out["printed"] = out["printed"][:limits.print_chars]
    if not out.get("printed"):
        out.pop("printed", None)
        out.pop("printed_cut", None)
    out.update(base)
    if res["status"] == "ok":
        plan = res.get("plan")
        why = check_plan_shape(plan, limits)
        if why:
            out.update(status="error", reason="bad_result",
                       error={"kind": "bad_result", "message": why})
            return out
        plan = {k: plan.get(k, []) for k in PLAN_KEYS}
        out["plan"] = plan
        out["plan_sha256"] = sha256_text(canonical_json(plan))
    else:
        out.setdefault("reason", "script_error")
        if not isinstance(out.get("error"), dict):
            out["error"] = {"kind": "unknown", "message": "the script failed"}
    return out


def _limit_error(reason: str, limits: Limits, peak: int) -> dict:
    if reason == "timeout":
        return {"kind": "timeout", "message": f"over {limits.cpu_soft_s} s of CPU or "
                                              f"{limits.wall_s:g} s of wall time"}
    if reason == "memory_limit":
        return {"kind": "memory_limit", "message": f"over {limits.memory_bytes // 2**20} MB of "
                                                   f"memory (peak seen {peak // 2**20} MB)"}
    return {"kind": "output_too_large", "message": f"over {limits.stdout_bytes // 2**20} MB of "
                                                   f"output"}


# --- availability -------------------------------------------------------------------------------------

def unavailable(reason: str) -> dict:
    return {"status": "error", "reason": "script_unavailable",
            "error": {"kind": "script_unavailable", "message": reason}}


_available: tuple[bool, str] | None = None


async def available(*, refresh: bool = False) -> tuple[bool, str]:
    """(True, "") when the sandbox works here, else (False, why). Checked once per process:
    macOS, /usr/bin/sandbox-exec present, a trivial script runs, and a write probe inside the
    sandbox is denied (this also catches a parent that is itself sandboxed: nested Seatbelt
    fails to start)."""
    global _available
    if _available is not None and not refresh:
        return _available
    if sys.platform != "darwin":
        _available = (False, f"no sandbox for {sys.platform}; plan_script runs on macOS only")
        return _available
    if not os.path.exists(SANDBOX_EXEC):
        _available = (False, "no /usr/bin/sandbox-exec on this system")
        return _available
    probe_dir = tempfile.mkdtemp(prefix="ap-selftest-")
    try:
        probe = os.path.join(os.path.realpath(probe_dir), "probe")
        res = await run("def layout(params):\n    return {'entities': [], 'lines': []}\n",
                        {}, None, name="selftest", _selftest_probe=probe)
        if res.get("status") != "ok":
            _available = (False, "the sandbox self-test failed: "
                                 + str((res.get("error") or {}).get("message"))[:200])
        elif not (res.get("selftest") or {}).get("write_denied") or os.path.exists(probe):
            _available = (False, "the sandbox self-test could write a file: the boundary is "
                                 "not in force")
        else:
            _available = (True, "")
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
    return _available


# --- the facts a script's plankit sees, and plankit's reference ------------------------------------

_facts_cache: dict[int, tuple[Any, dict, str]] = {}
FACTS_CACHE_SIZE = 4


def _facts_box(e: Any) -> list[float]:
    """The collision box facing north [x1, y1, x2, y2] around the centre, as geometry._box reads
    it (no box: the tile size, a hundredth in from each edge)."""
    cb = e.raw.get("collision_box") or {}
    lt, rb = cb.get("left_top") or {}, cb.get("right_bottom") or {}
    try:
        a, b, c, d = float(lt["x"]), float(lt["y"]), float(rb["x"]), float(rb["y"])
    except (KeyError, TypeError, ValueError):
        a = b = c = d = 0.0
    if c - a <= 1e-6 or d - b <= 1e-6:
        w, h = e.size
        a, b, c, d = -w / 2 + 0.01, -h / 2 + 0.01, w / 2 - 0.01, h / 2 - 0.01
    return [a, b, c, d]


def _vec(raw: dict, key: str) -> list[float] | None:
    v = raw.get(key)
    if isinstance(v, dict) and "x" in v and "y" in v:
        return [float(v["x"]), float(v["y"])]
    return None


def _build_facts(gd: Any) -> dict:
    entities: dict[str, dict] = {}
    for name in sorted(gd.entities):
        e = gd.entities[name]
        if e.type == "character":
            continue
        raw = e.raw
        rec: dict[str, Any] = {"type": e.type, "size": [e.size[0], e.size[1]],
                               "box": _facts_box(e)}
        if raw.get("fluid_boxes"):
            rec["fluid"] = True
        if e.type in ("inserter", "mining-drill"):
            for src, key in (("pickup_offset", "pickup"), ("drop_offset", "drop")):
                v = _vec(raw, src)
                if v is not None:
                    rec[key] = v
        if raw.get("max_underground_distance"):
            rec["underground"] = int(raw["max_underground_distance"])
        for k in ("wire_reach", "supply_area_distance", "mining_area_radius"):
            if raw.get(k) is not None:
                rec[k] = raw[k]
        if e.belt_items_per_s is not None:
            rec["belt_items_per_s"] = e.belt_items_per_s
        if e.crafting_speed is not None:
            rec["crafting_speed"] = e.crafting_speed
            rec["categories"] = list(e.crafting_categories)
            rec["module_slots"] = int(raw.get("module_slots") or 0)
        if e.mining_speed is not None:
            rec["mining_speed"] = e.mining_speed
            rec["resource_categories"] = list(e.resource_categories)
        entities[name] = rec
    recipes = {}
    for name in sorted(gd.recipes):
        r = gd.recipes[name]
        recipes[name] = {"seconds": r.seconds, "categories": list(r.categories),
                         "ingredients": [{"name": a.name, "amount": a.amount, "type": a.type}
                                         for a in r.ingredients],
                         "products": [{"name": a.name, "amount": a.amount, "type": a.type}
                                      for a in r.products]}
    items = {}
    for name in sorted(gd.items):
        it = gd.items[name]
        irec: dict[str, Any] = {"stack_size": it.stack_size}
        if it.place_result:
            irec["place_result"] = it.place_result
        items[name] = irec
    return {"game_version": gd.game_version, "entities": entities, "recipes": recipes,
            "items": items}


def facts(gd: Any) -> dict:
    """The prototype facts a script's plankit answers from (what the `data` tool shows):
    placeable entities (size, type, collision box, fluid, inserter and drill vectors facing
    north, underground reach, pole wire reach and supply, belt speed, crafting speed,
    categories and module slots, drill area and speed), recipes (seconds, categories,
    ingredients, products) and items (stack size, place result). Cached per GameData object
    (the run's GameData is built once per game version); facts_sha256(gd) is its hash."""
    hit = _facts_cache.get(id(gd))
    if hit is not None and hit[0] is gd:
        return hit[1]
    f = _build_facts(gd)
    if len(_facts_cache) >= FACTS_CACHE_SIZE:
        _facts_cache.pop(next(iter(_facts_cache)))
    _facts_cache[id(gd)] = (gd, f, sha256_text(canonical_json(f)))
    return f


def facts_sha256(gd: Any) -> str:
    """The sha256 of facts(gd) as run() hashes it (canonical JSON)."""
    facts(gd)
    return _facts_cache[id(gd)][2]


REFERENCE_CAP = 2048  # bytes of reference_text()


def reference_text() -> str:
    """The plankit API reference Claude reads: each public name with its signature and the first
    line of its docstring, read from plankit.py with `ast` (the companion never imports it).
    Facts only: what each function returns."""
    tree = ast.parse(PLANKIT.read_text(encoding="utf-8"))
    consts, funcs = [], []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and \
                isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper() and \
                not node.targets[0].id.startswith("_"):
            consts.append(node.targets[0].id)
        elif isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            doc = (ast.get_docstring(node) or "").strip().splitlines()
            funcs.append(f"{node.name}({ast.unparse(node.args)}): {doc[0] if doc else ''}")
    text = ("import plankit (math, itertools also allowed). Constants: "
            + ", ".join(consts) + ". x grows east, y south; an entry's x, y is the entity's "
            "centre (the game snaps it); offsets turn clockwise with the entity. Errors raise "
            "ValueError or TypeError naming the call.\n" + "\n".join(funcs))
    if len(text.encode("utf-8")) > REFERENCE_CAP:
        raise AssertionError(f"plankit's reference is over {REFERENCE_CAP} bytes")
    return text


# --- the canonical plan ------------------------------------------------------------------------------

ENTITY_KEYS = plans.ENTRY_KEYS                  # build_plan's, plus recipe and module_items
LINE_KEYS = ("item", "from", "to", "direction", "underground")    # build_plan's lines
UG_TYPES = ("input", "output")                                    # an underground belt's end
GRID_EPS = 1e-6           # a coordinate this close to the 0.5 grid is snapped onto it
MAX_COORD = 1_000_000     # tiles from the map's origin (the game's own map limit)
_PROTO_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")


class BadResult(ValueError):
    """A script's plan is not build_plan's format (the run's reason is `bad_result`)."""


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _short(v: Any) -> str:
    return repr(v)[:60]


def _on_grid(v: Any, where: str) -> int | float:
    if not _is_num(v):
        raise BadResult(f"{where} must be a finite number, got {_short(v)}")
    if abs(v) > MAX_COORD:
        raise BadResult(f"{where} = {_short(v)} is beyond {MAX_COORD} tiles")
    half = round(v * 2)
    if abs(v - half / 2) > GRID_EPS:
        raise BadResult(f"{where} = {_short(v)} is off the 0.5 grid (a tile centre is n + 0.5, "
                        f"a tile corner n)")
    out = half / 2
    return int(out) if out == int(out) else out


def _proto(v: Any, where: str, what: str) -> str:
    if not isinstance(v, str) or not _PROTO_RE.match(v):
        raise BadResult(f"{where} must be {what} name (lowercase, dashes), got {_short(v)}")
    return v


def _direction(v: Any, where: str) -> str:
    if v not in DIRECTIONS:
        raise BadResult(f"{where} must be one of {', '.join(DIRECTIONS)}, got {_short(v)}")
    return v


def _unknown_keys(entry: dict, keys: tuple[str, ...], where: str, what: str) -> None:
    extra = sorted(str(k) for k in entry if k not in keys)
    if extra:
        raise BadResult(f"{where}: unknown key(s) {', '.join(_short(k) for k in extra[:5])}; "
                        f"{what} takes {', '.join(keys)}")


def _canon_entity(e: dict, where: str) -> dict:
    _unknown_keys(e, ENTITY_KEYS, where, "an entity")
    if "name" not in e or "x" not in e or "y" not in e:
        raise BadResult(f"{where} needs name, x and y")
    out: dict[str, Any] = {"name": _proto(e["name"], f"{where}.name", "an entity"),
                           "x": _on_grid(e["x"], f"{where}.x"),
                           "y": _on_grid(e["y"], f"{where}.y")}
    if e.get("direction") is not None:
        out["direction"] = _direction(e["direction"], f"{where}.direction")
    if e.get("item") is not None:
        out["item"] = _proto(e["item"], f"{where}.item", "an item")
    if e.get("type") is not None:
        if e["type"] not in UG_TYPES:
            raise BadResult(f"{where}.type must be input or output (an underground belt's end), "
                            f"got {_short(e['type'])}")
        out["type"] = e["type"]
    if e.get("recipe") is not None:
        out["recipe"] = _proto(e["recipe"], f"{where}.recipe", "a recipe")
    if e.get("module_items") is not None:
        mi = e["module_items"]
        if not isinstance(mi, dict) or not mi:
            raise BadResult(f"{where}.module_items must be a non-empty dict {{module: count}}, "
                            f"got {_short(mi)}")
        out["module_items"] = {}
        for k in sorted(mi):
            n = mi[k]
            _proto(k, f"{where}.module_items key", "an item")
            if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                raise BadResult(f"{where}.module_items[{k}] must be a positive integer, got "
                                f"{_short(n)}")
            out["module_items"][k] = n
    return out


def _canon_point(p: Any, where: str) -> dict:
    if not isinstance(p, dict) or set(p) != {"x", "y"}:
        raise BadResult(f"{where} must be {{x, y}}, got {_short(p)}")
    return {"x": _on_grid(p["x"], f"{where}.x"), "y": _on_grid(p["y"], f"{where}.y")}


def _canon_line(line: dict, where: str) -> dict:
    _unknown_keys(line, LINE_KEYS, where, "a line")
    if "item" not in line or "from" not in line or "to" not in line:
        raise BadResult(f"{where} needs item, from and to")
    out: dict[str, Any] = {"item": _proto(line["item"], f"{where}.item", "an item"),
                           "from": _canon_point(line["from"], f"{where}.from"),
                           "to": _canon_point(line["to"], f"{where}.to")}
    if line.get("direction") is not None:
        out["direction"] = _direction(line["direction"], f"{where}.direction")
    if line.get("underground") is not None:
        if not isinstance(line["underground"], bool):
            raise BadResult(f"{where}.underground must be true or false, got "
                            f"{_short(line['underground'])}")
        out["underground"] = line["underground"]
    return out


def canonical_plan(raw: Any, limits: Limits = LIMITS) -> dict:
    """A script's plan as build_plan takes it: {entities, lines} with only build_plan's keys
    (an entity's recipe included; a key set to None is left out), every coordinate snapped to
    the 0.5 grid (it must lie within GRID_EPS of it), directions and underground ends
    validated, entries in the order the script gave them. Raises BadResult naming the first
    bad entry (1-based, as build_plan names them). Names are checked against the game later
    (plan_check), not here."""
    why = check_plan_shape(raw, limits)
    if why:
        raise BadResult(why)
    return {"entities": [_canon_entity(e, f"entities[{i}]")
                         for i, e in enumerate(raw.get("entities") or [], 1)],
            "lines": [_canon_line(ln, f"lines[{j}]")
                      for j, ln in enumerate(raw.get("lines") or [], 1)]}


def plan_sha256(plan: dict) -> str:
    """The sha256 of a (canonical) plan's compact sorted-key JSON."""
    return sha256_text(canonical_json(plan))


# --- params_schema and params -------------------------------------------------------------------

PARAM_TYPES = ("int", "number", "str", "bool", "list")
SCHEMA_KEYS = ("type", "default", "min", "max", "choices", "doc")
PARAM_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
PARAM_DOC_CHARS = 200     # a parameter's doc (Claude's own note)
CHOICES_MAX = 50          # values in one parameter's choices
SCRIPT_DOC_CHARS = 300    # a script's doc (Claude's own note)


def _check_value(spec: dict, v: Any, where: str) -> Any:
    """`v` as the parameter's type (an int given as 3.0 becomes 3), within min / max / choices.
    Raises ValueError."""
    t = spec["type"]
    if t == "int":
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if not isinstance(v, int) or isinstance(v, bool):
            raise ValueError(f"{where} must be an int, got {_short(v)}")
    elif t == "number":
        if not _is_num(v):
            raise ValueError(f"{where} must be a finite number, got {_short(v)}")
    elif t == "str":
        if not isinstance(v, str):
            raise ValueError(f"{where} must be a string, got {_short(v)}")
    elif t == "bool":
        if not isinstance(v, bool):
            raise ValueError(f"{where} must be true or false, got {_short(v)}")
    else:  # list
        if not isinstance(v, list):
            raise ValueError(f"{where} must be a list, got {_short(v)}")
        for i, x in enumerate(v):
            if not (isinstance(x, (str, bool)) or _is_num(x)):
                raise ValueError(f"{where}[{i}] must be a number, a string or a bool, got "
                                 f"{_short(x)}")
    if spec.get("min") is not None and v < spec["min"]:
        raise ValueError(f"{where} = {_short(v)} is below its min {spec['min']}")
    if spec.get("max") is not None and v > spec["max"]:
        raise ValueError(f"{where} = {_short(v)} is above its max {spec['max']}")
    if spec.get("choices") is not None and v not in spec["choices"]:
        raise ValueError(f"{where} = {_short(v)} is not one of its choices "
                         f"{', '.join(_short(c) for c in spec['choices'][:10])}")
    return v


def check_schema(schema: Any, limits: Limits = LIMITS) -> dict | None:
    """A params_schema checked: {param: {type, default?, min?, max?, choices?, doc?}}, at most
    `limits.params_keys` parameters; min / max only for int and number; choices a list of
    values of the type (not for bool or list); a default must pass its own rules. None stays
    None (params then pass through). Returns the schema with only these keys; raises
    ValueError."""
    if schema is None:
        return None
    if not isinstance(schema, dict):
        raise ValueError("params_schema must be an object {param: {type, default?, min?, max?, "
                         "choices?, doc?}}")
    if len(schema) > limits.params_keys:
        raise ValueError(f"params_schema has {len(schema)} parameters; at most "
                         f"{limits.params_keys}")
    out: dict[str, dict] = {}
    for name, spec in schema.items():
        if not isinstance(name, str) or not PARAM_NAME_RE.match(name):
            raise ValueError(f"params_schema: a parameter name is a letter then up to 39 "
                             f"letters, digits and _, got {_short(name)}")
        where = f"params_schema.{name}"
        if not isinstance(spec, dict):
            raise ValueError(f"{where} must be an object {{type, ...}}, got {_short(spec)}")
        extra = sorted(str(k) for k in spec if k not in SCHEMA_KEYS)
        if extra:
            raise ValueError(f"{where}: unknown key(s) {', '.join(_short(k) for k in extra[:5])};"
                             f" a parameter takes {', '.join(SCHEMA_KEYS)}")
        t = spec.get("type")
        if t not in PARAM_TYPES:
            raise ValueError(f"{where}.type must be one of {', '.join(PARAM_TYPES)}, got "
                             f"{_short(t)}")
        rec: dict[str, Any] = {"type": t}
        for k in ("min", "max"):
            if spec.get(k) is None:
                continue
            if t not in ("int", "number"):
                raise ValueError(f"{where}.{k} applies to int and number only")
            if not _is_num(spec[k]):
                raise ValueError(f"{where}.{k} must be a finite number, got {_short(spec[k])}")
            rec[k] = spec[k]
        if "min" in rec and "max" in rec and rec["min"] > rec["max"]:
            raise ValueError(f"{where}: min {rec['min']} is above max {rec['max']}")
        if spec.get("choices") is not None:
            ch = spec["choices"]
            if t in ("bool", "list"):
                raise ValueError(f"{where}.choices applies to int, number and str only")
            if not isinstance(ch, list) or not ch or len(ch) > CHOICES_MAX:
                raise ValueError(f"{where}.choices must be a list of 1 to {CHOICES_MAX} values")
            rec["choices"] = [_check_value({"type": t}, c, f"{where}.choices[{i}]")
                              for i, c in enumerate(ch)]
        if spec.get("doc") is not None:
            if not isinstance(spec["doc"], str) or len(spec["doc"]) > PARAM_DOC_CHARS:
                raise ValueError(f"{where}.doc must be a string of at most {PARAM_DOC_CHARS} "
                                 f"characters")
            rec["doc"] = spec["doc"]
        if "default" in spec:
            rec["default"] = _check_value(rec, spec["default"], f"{where}.default")
        out[name] = rec
    try:
        canonical_json(out)
    except (TypeError, ValueError) as e:
        raise ValueError(f"params_schema is not plain JSON: {e}") from None
    return out


def check_params(schema: dict | None, params: Any, limits: Limits = LIMITS) -> dict:
    """`params` checked against a params_schema (as check_schema returns it): types, min / max
    and choices checked, defaults filled, unknown names refused, a parameter without a default
    required. Without a schema the params pass through as given. Either way the params are a
    plain JSON object of at most `limits.params_keys` keys and `limits.params_bytes` bytes.
    Returns the params (defaults filled); raises ValueError."""
    params = {} if params is None else params
    if not isinstance(params, dict):
        raise ValueError(f"params must be an object, got {_short(params)}")
    if schema is None:
        out = dict(params)
    else:
        unknown = sorted(str(k) for k in params if k not in schema)
        if unknown:
            raise ValueError(f"unknown param(s) {', '.join(_short(k) for k in unknown[:5])}; "
                             f"this script takes {', '.join(schema) or 'none'}")
        out = {}
        for name, spec in schema.items():
            if name in params:
                out[name] = _check_value(spec, params[name], f"params.{name}")
            elif "default" in spec:
                out[name] = spec["default"]
            else:
                raise ValueError(f"params.{name} is required (it has no default)")
    if len(out) > limits.params_keys:
        raise ValueError(f"params has {len(out)} keys; at most {limits.params_keys}")
    try:
        text = canonical_json(out)
    except (TypeError, ValueError) as e:
        raise ValueError(f"params are not plain JSON: {e}") from None
    if len(text.encode("utf-8")) > limits.params_bytes:
        raise ValueError(f"params are over {limits.params_bytes} bytes of JSON")
    return out


def params_sha256(params: dict) -> str:
    return sha256_text(canonical_json(params))


# --- the script store -----------------------------------------------------------------------------

RUNS_KEPT = 10            # runs kept on a script's record (script_show shows the last 5)
LIST_CAP = 20             # scripts listed by listing() (then scripts_total)
RUN_KEYS = ("params", "params_sha256", "plan_sha256", "entities", "check_ok", "saved_as", "tick",
            "code_sha256", "facts_sha256", "runner_version")
HASH_KEYS = ("code_sha256", "facts_sha256", "runner_version")  # what can change a plan
PLACED_KEPT = 200         # built copies remembered per script (blocks.placed_count)


class ScriptStore:
    """Claude's scripts by name in one directory (the game lineage's: runs.Run.scripts_dir).
    The same name rules as PlanStore, one JSON file per script, atomic writes, a private (0700)
    directory, and no cap on the number of scripts (the player, 2026-12-09). Only what Claude
    saved in this game is ever here. A record:
    {name, code, params_schema, doc, code_sha256, saved_tick, runner_version, runs: [last 10]}.
    The store checks sizes and formats; the AST gate is the caller's (script_save)."""

    def __init__(self, root: Path, limits: Limits = LIMITS):
        self.root = Path(root)
        self.limits = limits

    @staticmethod
    def check_name(name: Any) -> str:
        if not isinstance(name, str) or not plans.NAME_RE.match(name):
            raise ValueError(f"a script name is 1 to 64 lowercase letters, digits, - and _ "
                             f"(starting with a letter or digit), got {name!r}")
        return name

    def _path(self, name: str) -> Path:
        return self.root / f"{self.check_name(name)}.json"

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.stem for p in self.root.glob("*.json") if plans.NAME_RE.match(p.stem))

    def exists(self, name: str) -> bool:
        return self._path(name).is_file()

    def _write(self, rec: dict) -> None:
        path = self._path(rec["name"])
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)  # mkdir's mode is masked by umask
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(rec, separators=(",", ":"), ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)

    def save(self, name: str, code: str, params_schema: Any = None, doc: Any = None,
             saved_tick: int | None = None, **extra: Any) -> tuple[dict, bool]:
        """Store a script under `name`, replacing one of that name (its runs and placements are
        kept, so a re-run after an edit can tell its plan changed; its version goes up by one).
        `extra` holds the block's fields (blocks.py: interface, kind, probe, shape), None ones
        left out. Returns (record, replaced). Raises ValueError for a bad name, code (not UTF-8
        text, over the code limit, a NUL byte), params_schema or doc."""
        self.check_name(name)
        code, err = _check_inputs(code, {}, self.limits)
        if err:
            raise ValueError(err["error"]["message"])
        schema = check_schema(params_schema, self.limits)
        if doc is not None and (not isinstance(doc, str) or len(doc) > SCRIPT_DOC_CHARS):
            raise ValueError(f"doc must be a string of at most {SCRIPT_DOC_CHARS} characters")
        try:
            old: dict | None = self.load(name)
        except KeyError:
            old = None
        rec = {"name": name, "code": code, "params_schema": schema, "doc": doc,
               "code_sha256": sha256_text(code), "saved_tick": saved_tick,
               "runner_version": runner_version(),
               "version": (int(old.get("version") or 1) + 1) if old else 1,
               "surface": (old or {}).get("surface") or "nauvis",
               "runs": list(old["runs"]) if old else []}
        if old and isinstance(old.get("book"), list):  # blueprints of earlier versions
            rec["book"] = old["book"]
        if old and isinstance(old.get("placed"), list):
            rec["placed"] = old["placed"]
        elif not old:
            rec["placed"] = []
        rec.update({k: v for k, v in extra.items() if v is not None})
        self._write(rec)
        return rec, old is not None

    def update(self, name: str, **fields: Any) -> dict:
        """Set fields of a stored record (a None value removes the field). KeyError when there
        is no such script."""
        rec = self.load(name)
        for k, v in fields.items():
            if v is None:
                rec.pop(k, None)
            else:
                rec[k] = v
        self._write(rec)
        return rec

    def record_placement(self, name: str, plan_sha256: str, plan_name: str | None = None,
                         tick: int | None = None, at: list | None = None) -> bool:
        """One more copy of `name` built: a plan of it (by its plan_sha256) that build_plan
        built; the same plan again is not counted twice (a build goes on in chunks). Keeps the
        last PLACED_KEPT. Returns whether it was new; KeyError when there is no such script."""
        rec = self.load(name)
        placed = rec.get("placed") if isinstance(rec.get("placed"), list) else []
        if any(isinstance(p, dict) and p.get("plan_sha256") == plan_sha256 for p in placed):
            return False
        entry = {"plan_sha256": plan_sha256, "plan": plan_name, "tick": tick, "at": at}
        rec["placed"] = (placed + [{k: v for k, v in entry.items() if v is not None}]
                         )[-PLACED_KEPT:]
        self._write(rec)
        return True

    def load(self, name: str) -> dict:
        """The record of `name`; KeyError when there is none (or it is unreadable)."""
        path = self._path(name)
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            raise KeyError(name) from None
        if not isinstance(rec, dict) or not isinstance(rec.get("code"), str):
            raise KeyError(name)
        if not isinstance(rec.get("runs"), list):
            rec["runs"] = []
        return rec

    def delete(self, name: str) -> bool:
        try:
            self._path(name).unlink()
            return True
        except FileNotFoundError:
            return False

    def record_run(self, name: str, entry: dict) -> dict:
        """Append one script_run of the stored script `name`, keeping the last RUNS_KEPT. Only
        RUN_KEYS are kept: params, params_sha256 (computed from params when absent),
        plan_sha256, entities, check_ok, saved_as, tick, and the hashes that can change a plan
        (code_sha256, facts_sha256, runner_version). Returns the record; KeyError when there is
        no such script."""
        rec = self.load(name)
        run = {k: entry[k] for k in RUN_KEYS if entry.get(k) is not None}
        if "params_sha256" not in run and isinstance(run.get("params"), dict):
            run["params_sha256"] = params_sha256(run["params"])
        rec["runs"] = (rec["runs"] + [run])[-RUNS_KEPT:]
        self._write(rec)
        return rec

    def records(self) -> list[dict]:
        """Every readable record, in name order."""
        out = []
        for name in self.names():
            try:
                out.append(self.load(name))
            except (KeyError, OSError):
                continue
        return out

    def listing(self, cap: int = LIST_CAP, start: int = 0) -> dict:
        """{scripts: [blocks.signature + params (the schema's names, or the names the code
        reads without one)] for `cap` names from the `start`-th (0-based, in name order);
        scripts_total when there are more than one page}."""
        names = self.names()
        out = []
        for name in names[start:start + cap]:
            try:
                rec = self.load(name)
            except (KeyError, OSError):
                continue
            schema = rec.get("params_schema")
            row = blocks.signature(rec)
            row["params"] = list(schema) if isinstance(schema, dict) else \
                sorted(blocks.param_defaults(rec["code"]))[:12]
            out.append(row)
        res: dict[str, Any] = {"scripts": out}
        if start > 0 or len(names) > cap:
            res["scripts_total"] = len(names)
        return res


def last_run(record: dict, params: dict) -> dict | None:
    """The record's latest run with these params (compared by their canonical hash), or None."""
    want = params_sha256(params)
    for r in reversed(record.get("runs") or []):
        if r.get("params_sha256") == want:
            return r
    return None


def changed_hashes(before: dict, now: dict) -> list[str]:
    """Which of code_sha256, facts_sha256 and runner_version differ between two runs (only
    those both carry)."""
    return [k for k in HASH_KEYS if before.get(k) and now.get(k) and before[k] != now[k]]
