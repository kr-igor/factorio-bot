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

`layers` exists only for the escape tests. tools.py never passes it (a test checks).

Interpreter flags: `-s -S -B -P`, not `-I`. `-I` implies `-E`, which ignores PYTHONHASHSEED, and
a random hash seed makes set iteration order (and so a plan) vary between runs. The environment
is built from nothing here (three variables), so -E has nothing to protect against.

Measured on the dev machine (macOS 26.7.3, Apple silicon, CPython 3.11.18; see
docs/superpowers/specs/2026-12-09-plan-script-results.md, "Task 2"):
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
import os
import platform
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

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
