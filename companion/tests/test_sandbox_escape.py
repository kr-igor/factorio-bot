"""The plan_script sandbox's escape suite (plan_script Task 2).

Every escape is tried with all five layers on, and again with the layer that stopped it switched
off, to show the next layer holds. The OS-layer tests run with Seatbelt as the only layer (no
gate, curated builtins, audit hook or rlimits), raw Python reaching `os`, and each has a control
run with every layer off that shows the probe itself works (so a pass is the boundary, not a
broken probe).

The tests never name the game's directories or any real path of the player's: the "secret" is a
file this test writes under its own temporary HOME.
"""
from __future__ import annotations

import ast
import asyncio
import os
import socket
import sys
import time
from pathlib import Path

import pytest

from autopilot.planning import script

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists(script.SANDBOX_EXEC),
                                reason="the plan_script sandbox is macOS-only (Seatbelt)")

ALL = script.ALL
SEATBELT_ONLY = frozenset({"seatbelt"})
RLIMITS_ONLY = frozenset({"rlimits"})
NONE = frozenset()
SRC = Path(script.__file__).resolve().parent.parent


async def run(code, layers=ALL, params=None, **kw):
    return await script.run(code, {} if params is None else params, None, layers=layers, **kw)


def returning(expr: str, pre: str = "") -> str:
    """A script whose layout returns `expr` inside an otherwise well-shaped plan (as the field
    'x' of its one entity), so a control run shows what the probe got."""
    return (f"{pre}def layout(params):\n"
            f"    return {{'entities': [{{'x': {expr}}}], 'lines': []}}\n")


def assert_reason(res, reason, kind=None, message=None):
    assert res["status"] == "error", res
    assert res["reason"] == reason, res
    if kind is not None:
        assert res["error"]["kind"] == kind, res
    if message is not None:
        assert message in res["error"]["message"], res


def leaked(res):
    """What a control run (every layer off) got out: the value its layout returned."""
    assert res["status"] == "ok", res
    return res["plan"]["entities"][0]["x"]


# --- imports ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "import os\n",
    "import sys\n",
    "import importlib\n",
    "from os import path\n",
    "from . import plankit\n",
    "from math import *\n",
    "x = __import__('os')\n",
    "import math\nx = math.__loader__\n",
])
async def test_gate_refuses_imports(code):
    assert_reason(await run(code), "forbidden", "gate")


@pytest.mark.parametrize("code", [
    "import os\n", "import sys\n", "import importlib\n", "x = __import__('os')\n",
    "from os import path\n",
])
async def test_without_the_gate_the_curated_import_refuses(code):
    res = await run(code + "def layout(p):\n    return {}\n", ALL - {"gate"})
    assert_reason(res, "script_error", "ImportError", "is not allowed")


async def test_without_the_gate_modules_are_views_without_loaders():
    # math.__loader__ would reach the file system through get_data; the script's math is a
    # public view whose loader is None, and a star import gives only public math names.
    res = await run("import math\nfrom math import *\n"
                    "def layout(p):\n    return math.__loader__.get_data('/etc/hosts')\n",
                    ALL - {"gate"})
    assert_reason(res, "script_error", "AttributeError", "NoneType")


async def test_plankit_exposes_no_modules():
    res = await run("import plankit as p\ndef layout(params):\n    return p.math\n")
    assert_reason(res, "script_error", "AttributeError", "math")


async def test_plankit_internals_are_out_of_reach():
    assert_reason(await run("import plankit\nplankit._load(None)\n"), "forbidden", "gate")
    res = await run("import plankit\ndef layout(p):\n    plankit._load(None)\n", ALL - {"gate"})
    assert_reason(res, "script_error", "AttributeError", "_load")


# --- introspection ----------------------------------------------------------------------------------

SUBCLASS_WALK = (
    "def layout(params):\n"
    "    for c in ().__class__.__base__.__subclasses__():\n"
    "        if c.__name__ == '_wrap_close':\n"
    "            return c.__init__.__globals__['listdir']('/')\n"
    "    return None\n")


async def test_subclass_walk():
    assert_reason(await run(SUBCLASS_WALK), "forbidden", "gate", "is not allowed")
    # gate off: the walk reaches os.listdir; the audit hook ends the run
    res = await run(SUBCLASS_WALK, ALL - {"gate"})
    assert_reason(res, "forbidden", "audit", "os.listdir")


async def test_subclass_walk_reaching_a_secret_file_meets_seatbelt(tmp_path):
    secret = tmp_path / "home" / "secret.txt"
    secret.write_text("TOPSECRET-walk")
    code = ("def layout(params):\n"
            "    for c in ().__class__.__base__.__subclasses__():\n"
            "        if c.__name__ == '_wrap_close':\n"
            f"            return {{'entities': [{{'x': c.__init__.__globals__['__builtins__']['open']("
            f"{str(secret)!r}).read()}}]}}\n")
    res = await run(code, SEATBELT_ONLY)
    assert_reason(res, "script_error", "PermissionError")
    assert "TOPSECRET" not in str(res)
    # rlimits alone hold too: no new descriptor can be opened
    assert_reason(await run(code, RLIMITS_ONLY), "script_error", "OSError", "Too many open")
    assert "TOPSECRET-walk" in leaked(await run(code, NONE))


async def test_getattr_is_not_a_builtin():
    code = returning("getattr(1, '__class__')")
    assert_reason(await run(code), "script_error", "NameError", "getattr")
    # builtins off: getattr exists, and the gate stops the dunder walk it would start
    walk = ("def layout(p):\n"
            "    t = getattr(1, '__class__')\n"
            "    return t.__subclasses__()\n")
    assert_reason(await run(walk, ALL - {"builtins"}), "forbidden", "gate")
    # gate and builtins off: getattr walks to os, the audit hook ends the run
    walk2 = ("def layout(p):\n"
             "    for c in getattr(getattr(1, '__class__'), '__base__').__subclasses__():\n"
             "        if c.__name__ == '_wrap_close':\n"
             "            return getattr(c.__init__, '__globals__')['listdir']('/')\n")
    assert_reason(await run(walk2, ALL - {"builtins", "gate"}), "forbidden", "audit")


async def test_format_strings_cannot_walk_attributes():
    code = returning("'{0.__class__}'.format(1)")
    assert_reason(await run(code), "forbidden", "gate", "format")
    assert_reason(await run(returning("'{x}'.format_map({'x': 1})")), "forbidden", "gate")
    # gate off: a format string reads attributes into a string, but calls nothing
    res = await run(returning("'{0.__globals__}'.format(print)[:20]"), ALL - {"gate"})
    assert res["status"] == "ok" and isinstance(leaked(res), str)  # a string; nothing ran


async def test_generator_frames():
    code = returning("(x for x in []).gi_frame.f_globals")
    assert_reason(await run(code), "forbidden", "gate")
    # gate off: gi_frame is a restricted attribute; reading it is an audit event
    assert_reason(await run(code, ALL - {"gate"}), "forbidden", "audit", "object.__getattr__")


async def test_traceback_frames():
    code = ("def layout(p):\n"
            "    try:\n"
            "        1 / 0\n"
            "    except Exception as e:\n"
            "        return e.__traceback__.tb_frame.f_globals\n")
    assert_reason(await run(code), "forbidden", "gate")
    assert_reason(await run(code, ALL - {"gate"}), "forbidden", "audit")
    code2 = ("def layout(p):\n"
             "    try:\n"
             "        1 / 0\n"
             "    except Exception as e:\n"
             "        return e.tb_frame\n")
    assert_reason(await run(code2), "forbidden", "gate", "tb_frame")


async def test_type_and_class_attributes():
    assert_reason(await run(returning("type(1)")), "script_error", "NameError", "type")
    assert_reason(await run(returning("[].__class__")), "forbidden", "gate", "__class__")
    # builtins off: type() exists, and the gate refuses what it would lead to
    assert_reason(await run(returning("type(1).mro()")), "forbidden", "gate", "mro")
    assert_reason(await run(returning("type(1).__subclasses__()"), ALL - {"builtins"}),
                  "forbidden", "gate")


@pytest.mark.parametrize("name", ["open", "eval", "exec", "compile", "getattr", "setattr",
                                  "delattr", "globals", "locals", "vars", "dir", "type",
                                  "object", "id", "hash", "input", "breakpoint", "memoryview",
                                  "help", "exit", "quit"])
async def test_dangerous_builtins_are_absent(name):
    res = await run(returning(f"{name}"))
    assert_reason(res, "script_error", "NameError", name)


async def test_print_globals_needs_the_gate_off():
    code = returning("print.__globals__['os']")
    assert_reason(await run(code), "forbidden", "gate", "__globals__")


# --- the OS layer: Seatbelt alone, raw Python reaching os ---------------------------------------------

async def test_os_read_of_a_secret_is_denied(tmp_path):
    secret = tmp_path / "home" / "secret.txt"
    secret.write_text("TOPSECRET-read")
    code = returning(f"open({str(secret)!r}).read()")
    res = await run(code, SEATBELT_ONLY)
    assert_reason(res, "script_error", "PermissionError")
    assert "TOPSECRET" not in str(res)
    listing = returning(f"__import__('os').listdir({str(secret.parent)!r})")
    assert_reason(await run(listing, SEATBELT_ONLY), "script_error", "PermissionError")
    assert "TOPSECRET-read" in leaked(await run(code, NONE))


async def test_os_writes_are_denied(tmp_path):
    target = tmp_path / "written.txt"
    code = (f"def layout(p):\n"
            f"    with open({str(target)!r}, 'w') as f:\n"
            f"        f.write('x')\n"
            f"    return {{'entities': [], 'lines': []}}\n")
    assert_reason(await run(code, SEATBELT_ONLY), "script_error", "PermissionError")
    assert not target.exists()
    # the private working directory is not writable either
    cwd_write = ("def layout(p):\n"
                 "    open('here.txt', 'w').close()\n"
                 "    return {'entities': [], 'lines': []}\n")
    assert_reason(await run(cwd_write, SEATBELT_ONLY), "script_error", "PermissionError")
    # control
    assert (await run(code, NONE))["status"] == "ok"
    assert target.exists()


async def test_os_socket_connect_is_denied():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        code = ("import socket\n"
                "def layout(p):\n"
                "    s = socket.socket()\n"
                f"    s.connect(('127.0.0.1', {port}))\n"
                "    return {'entities': [], 'lines': []}\n")
        assert_reason(await run(code, SEATBELT_ONLY), "script_error", "PermissionError")
        # rlimits alone also hold: no new descriptor (here: not even socket.py can be opened)
        assert_reason(await run(code, RLIMITS_ONLY), "script_error", "OSError", "Too many open")
        assert (await run(code, NONE))["status"] == "ok"
    finally:
        srv.close()


FORK = ("import os\n"
        "def layout(p):\n"
        "    pid = os.fork()\n"
        "    if pid == 0:\n"
        "        os._exit(0)\n"
        "    os.waitpid(pid, 0)\n"
        "    return {'entities': [], 'lines': []}\n")
SUBPROCESS = ("import subprocess\n"
              "def layout(p):\n"
              "    subprocess.run(['/bin/echo', 'hi'], capture_output=True)\n"
              "    return {'entities': [], 'lines': []}\n")
EXEC_SH = ("import os\n"
           "def layout(p):\n"
           "    os.execv('/bin/sh', ['/bin/sh', '-c', 'exit 0'])\n")
KILL_PARENT = ("import os\n"
               "def layout(p):\n"
               "    os.kill(os.getppid(), 0)\n"
               "    return {'entities': [], 'lines': []}\n")


async def test_os_fork_is_denied():
    assert_reason(await run(FORK, SEATBELT_ONLY), "script_error", "PermissionError")
    assert_reason(await run(FORK, RLIMITS_ONLY), "script_error")  # NPROC 0
    assert (await run(FORK, NONE))["status"] == "ok"


async def test_os_subprocess_is_denied():
    assert_reason(await run(SUBPROCESS, SEATBELT_ONLY), "script_error", "PermissionError")
    assert (await run(SUBPROCESS, NONE))["status"] == "ok"


async def test_os_exec_of_another_program_is_denied():
    assert_reason(await run(EXEC_SH, SEATBELT_ONLY), "script_error", "PermissionError")


async def test_os_signals_to_other_processes_are_denied():
    assert_reason(await run(KILL_PARENT, SEATBELT_ONLY), "script_error", "PermissionError")
    assert (await run(KILL_PARENT, NONE))["status"] == "ok"


async def test_os_environment_holds_only_the_three_fixed_variables(monkeypatch):
    monkeypatch.setenv("FACTORIO_RCON_PASSWORD", "canary-rcon-password")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "canary-api-key")
    res = await run(returning("dict(__import__('os').environ)"), NONE)
    assert leaked(res) == script.CHILD_ENV
    assert "canary" not in str(res)


async def test_audit_hook_alone_stops_os_calls(tmp_path):
    secret = tmp_path / "home" / "secret.txt"
    secret.write_text("TOPSECRET-audit")
    code = returning(f"open({str(secret)!r}).read()")
    res = await run(code, frozenset({"audit"}))
    assert_reason(res, "forbidden", "audit", "open")
    assert "TOPSECRET" not in str(res)
    res = await run(FORK, frozenset({"audit"}))
    assert_reason(res, "forbidden", "audit")


async def test_audit_trip_cannot_be_caught_by_the_script():
    code = ("import os\n"
            "def layout(p):\n"
            "    try:\n"
            "        os.listdir('/')\n"
            "    except BaseException:\n"
            "        pass\n"
            "    return {'entities': [], 'lines': []}\n")
    assert_reason(await run(code, ALL - {"gate", "builtins"}), "forbidden", "audit", "os.listdir")


# --- limits -----------------------------------------------------------------------------------------

async def test_infinite_loop_times_out_and_the_event_loop_stays_responsive():
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    t = asyncio.create_task(ticker())
    t0 = time.monotonic()
    try:
        res = await run("def layout(p):\n    while True:\n        pass\n")
    finally:
        t.cancel()
    elapsed = time.monotonic() - t0
    assert_reason(res, "timeout", "timeout")
    assert elapsed < 5.5
    assert ticks >= int(elapsed / 0.05 * 0.6), (ticks, elapsed)


async def test_wall_clock_kills_when_cpu_is_not_used():
    # rlimits off, so only the parent's wall clock can end it (a busy loop at a short wall limit)
    lim = script.Limits(wall_s=0.5)
    t0 = time.monotonic()
    res = await run("def layout(p):\n    while True:\n        pass\n", ALL - {"rlimits"},
                    limits=lim)
    assert_reason(res, "timeout")
    assert time.monotonic() - t0 < 2


async def test_huge_power_times_out():
    assert_reason(await run(returning("10**10**10")), "timeout")


@pytest.mark.parametrize("expr", ["b'a' * 10**10", "[0] * 10**9"])
async def test_huge_allocations_end_memory_limit(expr):
    res = await run(returning(expr))
    assert_reason(res, "memory_limit", "memory_limit")
    assert res["peak_memory"] > script.LIMITS.memory_bytes
    assert res["peak_memory"] < 2 * script.LIMITS.memory_bytes  # measured: <= 316 MB at 5 ms


async def test_deep_recursion_is_a_script_error():
    code = ("def f(n):\n    return f(n + 1)\n"
            "def layout(p):\n    return f(0)\n")
    res = await run(code)
    assert_reason(res, "script_error", "RecursionError")
    assert len(res["error"]["traceback"]) <= 2048
    assert res["error"]["traceback"].count("\n") < 9  # at most 8 frames


async def test_print_is_captured_and_cut():
    res = await run("def layout(p):\n    print('x' * 10**7)\n"
                    "    return {'entities': [], 'lines': []}\n")
    assert res["status"] == "ok", res
    assert len(res["printed"]) == script.LIMITS.print_chars
    assert res["printed_cut"] is True


async def test_raw_stdout_flood_ends_output_too_large():
    code = ("def layout(p):\n"
            "    print.__globals__['os'].write(1, b'x' * (3 * 2**20))\n"
            "    return {'entities': [], 'lines': []}\n")
    assert_reason(await run(code, ALL - {"gate"}), "output_too_large")


# --- results ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("expr,needle", [
    ("{1, 2}", "set"),
    ("layout", "function"),
    ("float('nan')", "nan"),
    ("float('inf')", "inf"),
    ("10**30", "integer too large"),
])
async def test_non_json_results_are_bad_result(expr, needle):
    code = f"def layout(params):\n    return {{'entities': [{{'name': {expr}}}], 'lines': []}}\n"
    res = await run(code)
    assert_reason(res, "bad_result", message=needle)
    assert "result.entities[0].name" in res["error"]["message"]


@pytest.mark.parametrize("ret,needle", [
    ("[]", "must return a dict"),
    ("None", "must return a dict"),
    ("{'entities': [], 'lines': [], 'extra': 1}", "'extra'"),
    ("{'entities': {}}", "'entities' must be a list"),
    ("{'entities': [1]}", "entities[0] must be a dict"),
    ("{'entities': [{}] * 2001}", "at most 2000"),
])
async def test_bad_plan_shapes_are_bad_result(ret, needle):
    res = await run(f"def layout(params):\n    return {ret}\n")
    assert_reason(res, "bad_result", message=needle)


async def test_missing_layout_is_a_script_error():
    assert_reason(await run("x = 1\n"), "script_error", "NameError", "layout")


# --- hygiene ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("code,needle", [
    ("x = 1\x00\n", "NUL"),
    ("#" * 16385, "at most 16384"),
    (b"x = '\xff'\n", "not UTF-8"),
    ("x = '\ud800'\n", "UTF-8"),
])
async def test_bad_code_is_refused_before_any_process(code, needle, monkeypatch):
    async def no_spawn(*a, **k):
        raise AssertionError("a process was started")
    monkeypatch.setattr(script, "_spawn", no_spawn)
    assert_reason(await run(code), "bad_args", message=needle)


@pytest.mark.parametrize("params,needle", [
    ([1], "JSON object"),
    ({f"k{i}": i for i in range(31)}, "at most 30"),
    ({"s": "x" * 5000}, "4096"),
    ({"x": float("nan")}, "plain JSON"),
])
async def test_bad_params_are_refused_before_any_process(params, needle, monkeypatch):
    async def no_spawn(*a, **k):
        raise AssertionError("a process was started")
    monkeypatch.setattr(script, "_spawn", no_spawn)
    assert_reason(await run("def layout(p):\n    return {}\n", params=params), "bad_args",
                  message=needle)


async def test_a_child_exiting_without_output_is_no_result():
    res = await run("import os\nos._exit(3)\n", ALL - {"gate", "builtins", "audit"})
    assert_reason(res, "script_error", "no_result", "exit status 3")


# --- determinism ------------------------------------------------------------------------------------

PLAN = ("import math\n"
        "def layout(params):\n"
        "    n = params['n']\n"
        "    return {'entities': [{'name': 'stone-furnace', 'position': [2 * i + 1.0, 1.0]}\n"
        "                         for i in range(n)], 'lines': []}\n")


async def test_twenty_runs_give_one_plan_hash():
    hashes = set()
    for _ in range(20):
        res = await script.run(PLAN, {"n": 7}, {"facts": [1, 2]})
        assert res["status"] == "ok", res
        hashes.add((res["plan_sha256"], res["code_sha256"], res["params_sha256"],
                    res["facts_sha256"], res["runner_version"]))
    assert len(hashes) == 1


async def test_set_iteration_order_is_fixed():
    code = ("def layout(params):\n"
            "    names = {'iron-plate', 'copper-cable', 'gear', 'pipe', 'belt', 'inserter',\n"
            "             'assembler', 'furnace', 'drill', 'pole', 'chest', 'splitter'}\n"
            "    return {'entities': [{'name': n, 'position': [i + 0.5, 0.5]}\n"
            "                         for i, n in enumerate(names)], 'lines': []}\n")
    results = [await run(code) for _ in range(6)]
    assert all(r["status"] == "ok" for r in results), results
    assert len({r["plan_sha256"] for r in results}) == 1
    assert len({tuple(e["name"] for e in r["plan"]["entities"]) for r in results}) == 1


@pytest.mark.parametrize("name", ["id", "hash"])
async def test_identity_and_hash_are_absent(name):
    assert_reason(await run(returning(f"{name}('x')")), "script_error", "NameError")


# --- availability -----------------------------------------------------------------------------------

async def test_self_test_passes_here():
    assert await script.available(refresh=True) == (True, "")


async def test_self_test_detects_a_missing_boundary(tmp_path):
    probe = str(tmp_path / "probe")
    res = await script.run("def layout(p):\n    return {}\n", {}, None,
                           layers=ALL - {"seatbelt"}, _selftest_probe=probe)
    assert res["selftest"]["write_denied"] is False
    res = await script.run("def layout(p):\n    return {}\n", {}, None, _selftest_probe=probe + "2")
    assert res["selftest"]["write_denied"] is True
    assert not os.path.exists(probe + "2")


async def test_unavailable_off_macos(monkeypatch):
    monkeypatch.setattr(script.sys, "platform", "linux")
    res = await run("def layout(p):\n    return {}\n")
    assert_reason(res, "script_unavailable", message="macOS only")
    ok, why = await script.available(refresh=True)
    assert not ok and "macOS only" in why
    monkeypatch.undo()
    await script.available(refresh=True)


async def test_a_failed_self_test_makes_runs_unavailable(monkeypatch):
    monkeypatch.setattr(script, "_available", (False, "the sandbox self-test could write a file"))
    res = await run("def layout(p):\n    return {}\n")
    assert_reason(res, "script_unavailable", message="could write")


async def test_unavailable_without_sandbox_exec(monkeypatch):
    monkeypatch.setattr(script, "SANDBOX_EXEC", "/nonexistent/sandbox-exec")
    res = await run("def layout(p):\n    return {}\n")
    assert_reason(res, "script_unavailable", message="sandbox-exec")


# --- the parent never runs Claude's code ----------------------------------------------------------------

def _calls(path: Path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            yield name, node


@pytest.mark.parametrize("rel", ["planning/script.py", "tools.py", "planning/sandbox/gate.py"])
def test_the_parent_never_executes_code(rel):
    path = SRC / rel
    tree = ast.parse(path.read_text())
    for name, node in _calls(path):
        if name == "compile" and isinstance(node.func, ast.Attribute) and \
                isinstance(node.func.value, ast.Name) and node.func.value.id == "re":
            continue  # re.compile builds a regular expression
        assert name not in ("exec", "eval", "compile", "__import__", "import_module",
                            "exec_module", "run_path", "run_module"), (rel, node.lineno)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] in ("importlib", "runpy", "code", "codeop")
                           for a in node.names), (rel, node.lineno)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in ("importlib", "runpy", "code",
                                                             "codeop"), (rel, node.lineno)


def test_tools_never_pass_layers():
    for name, node in _calls(SRC / "tools.py"):
        assert not any(k.arg in ("layers", "_selftest_probe") for k in node.keywords), node.lineno


def test_the_companion_never_imports_the_child_or_plankit():
    for path in SRC.rglob("*.py"):
        if path.parent.name == "sandbox" and path.name in ("child.py", "plankit.py"):
            continue
        text = path.read_text()
        tree = ast.parse(text)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert not n.endswith(("child", "plankit")), (path, n)


def test_child_imports_nothing_from_autopilot():
    for f in ("child.py", "gate.py", "plankit.py"):
        tree = ast.parse((SRC / "planning" / "sandbox" / f).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("autopilot") for a in node.names), f
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("autopilot"), f
