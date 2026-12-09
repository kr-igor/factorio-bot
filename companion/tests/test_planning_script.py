"""plan_script's parent side: the AST gate, the plan shape check, limits and hashes (Task 2).

The escape suite (every layer on its own) is tests/test_sandbox_escape.py.
"""
from __future__ import annotations

import os
import sys

import pytest

from autopilot.planning import script
from autopilot.planning.sandbox import gate

macos = pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists(script.SANDBOX_EXEC),
                           reason="the plan_script sandbox is macOS-only (Seatbelt)")


# --- the gate ---------------------------------------------------------------------------------------

PLAIN_PYTHON = '''
import math
import itertools as it
from math import floor, ceil as c

K = 3

class Cell:
    def __init__(self, x, y):
        self.x = x
        self.y = y

    def __repr__(self):
        return f"Cell({self.x!r}, {self.y:.1f})"

    @property
    def key(self):
        return (self.x, self.y)

def layout(params):
    n = params.get("n", 4)
    out = []
    seen = set()
    for i, j in it.product(range(n), range(2)):
        if (i, j) in seen:
            continue
        seen.add((i, j))
        out.append({"name": "x", "position": [i + 0.5, j * 2 + 0.5]})
    total = sum(e["position"][0] for e in out)
    sq = [v * v for v in range(n) if v % 2]
    d = {k: v for k, v in zip("ab", (1, 2))}
    g = max((v for v in sq), default=0)
    f = lambda v: -v
    try:
        1 / 0
    except ZeroDivisionError as e:
        msg = str(e)
    finally:
        pass
    match n:
        case 1 | 2:
            kind = "small"
        case {"k": v}:
            kind = v
        case [a, *rest]:
            kind = a
        case Cell(x=px):
            kind = px
        case _:
            kind = "big"
    while n > 0:
        n -= 1
        if n == 2:
            break
    assert floor(1.5) == 1
    if (w := c(2.5)) > 2:
        pass
    del d["a"]
    return {"entities": out, "lines": []}
'''


def test_the_gate_accepts_plain_python():
    gate.check_source(PLAIN_PYTHON)


@pytest.mark.parametrize("code,needle", [
    ("import os", "import of 'os'"),
    ("import math, os", "import of 'os'"),
    ("import os.path", "import of 'os.path'"),
    ("from os import path", "import from 'os'"),
    ("from . import plankit", "import from None"),
    ("from .plankit import x", "import from 'plankit'"),
    ("from math import *", "star imports"),
    ("from math import _x", "importing '_x'"),
    ("import math as __m", "'__m'"),
    ("x = __import__('os')", "'__import__'"),
    ("x = __builtins__", "'__builtins__'"),
    ("x = (1).__class__", "'__class__'"),
    ("x = math._private", "'_private'"),
    ("x = f.co_code", "'co_code'"),
    ("x = g.gi_frame", "'gi_frame'"),
    ("x = c.cr_frame", "'cr_frame'"),
    ("x = a.ag_frame", "'ag_frame'"),
    ("x = fr.f_globals", "'f_globals'"),
    ("x = fr.f_back", "'f_back'"),
    ("x = t.tb_frame", "'tb_frame'"),
    ("x = t.tb_next", "'tb_next'"),
    ("x = '{0}'.format(1)", "'format'"),
    ("x = '{a}'.format_map({})", "'format_map'"),
    ("x = int.mro()", "'mro'"),
    ("async def f():\n    pass", "AsyncFunctionDef"),
    ("def f():\n    yield 1", "Yield"),
    ("def f():\n    yield from []", "YieldFrom"),
    ("with x:\n    pass", "With"),
    ("class A(metaclass=M):\n    pass", "class keywords"),
    ("def __f():\n    pass", "'__f'"),
    ("class A:\n    def g(self):\n        def __init__():\n            pass", "'__init__'"),
    ("class __A:\n    pass", "'__A'"),
    ("def f(__a):\n    pass", "'__a'"),
    ("f(__x=1)", "'__x'"),
    ("try:\n    pass\nexcept E as __e:\n    pass", "'__e'"),
    ("global __g", "'__g'"),
    ("match x:\n    case A(__class__=c):\n        pass", "'__class__'"),
    ("match x:\n    case {**__r}:\n        pass", "'__r'"),
    ("try:\n    pass\nexcept* E:\n    pass", "TryStar"),
])
def test_the_gate_refuses(code, needle):
    with pytest.raises(gate.GateError) as e:
        gate.check_source(code)
    assert needle in e.value.reason
    assert e.value.line is None or e.value.line >= 1


def test_the_gate_reports_the_line():
    with pytest.raises(gate.GateError) as e:
        gate.check_source("x = 1\ny = 2\nz = y.__dict__\n")
    assert e.value.line == 3


def test_the_gate_lets_syntax_errors_through_as_syntax_errors():
    with pytest.raises(SyntaxError):
        gate.check_source("def f(:\n")


def test_the_gate_survives_deep_nesting():
    with pytest.raises((gate.GateError, SyntaxError)):
        gate.check_source("x = " + "(" * 5000 + ")" * 5000)


def test_gate_check_shapes_errors():
    assert script.gate_check("def layout(p):\n    return {}\n") is None
    r = script.gate_check("import os\n")
    assert r == {"status": "error", "reason": "forbidden",
                 "error": {"kind": "gate", "message": r["error"]["message"], "line": 1}}
    r = script.gate_check("x = 1\ndef f(:\n")
    assert r["reason"] == "script_error" and r["error"]["kind"] == "SyntaxError"
    assert r["error"]["line"] == 2
    r = script.gate_check("x = '\x00'")
    assert r["reason"] in ("script_error", "forbidden")


# --- the plan shape -----------------------------------------------------------------------------------

@pytest.mark.parametrize("plan,ok", [
    ({"entities": [], "lines": []}, True),
    ({"entities": [{"name": "x"}]}, True),
    ({"lines": [{}]}, True),
    ({}, True),
    ([], False),
    ({"entities": [], "other": []}, False),
    ({"entities": ()}, False),
    ({"entities": [[]]}, False),
    ({"entities": [{}] * 1500, "lines": [{}] * 500}, True),
    ({"entities": [{}] * 1500, "lines": [{}] * 501}, False),
])
def test_check_plan_shape(plan, ok):
    assert (script.check_plan_shape(plan) is None) == ok


# --- limits and hashes ---------------------------------------------------------------------------------

def test_limits_are_the_players():
    lim = script.LIMITS
    assert (lim.cpu_soft_s, lim.cpu_hard_s, lim.wall_s) == (2, 3, 5.0)
    assert lim.memory_bytes == 256 * 2**20
    assert lim.code_bytes == 16384
    assert lim.plan_entries == 2000
    assert lim.stdout_bytes == 2 * 2**20 and lim.print_chars == 2048
    assert (lim.params_bytes, lim.params_keys, lim.recursion) == (4096, 30, 400)
    assert not hasattr(lim, "scripts_per_game")  # no cap on the number of scripts (the player)


def test_plan_entry_cap_matches_the_plan_store():
    from autopilot.planning import plans
    assert script.MAX_PLAN_ENTRIES == plans.MAX_STORED_ENTRIES


def test_canonical_json_is_order_free():
    a = script.canonical_json({"b": 1, "a": [1, 2, {"d": 0, "c": 1}]})
    b = script.canonical_json({"a": [1, 2, {"c": 1, "d": 0}], "b": 1})
    assert a == b == '{"a":[1,2,{"c":1,"d":0}],"b":1}'
    with pytest.raises(ValueError):
        script.canonical_json({"x": float("nan")})


def test_runner_version_names_the_python():
    import platform
    assert script.runner_version() == f"{script.RUNNER_VERSION}+py{platform.python_version()}"


def test_the_command_runs_the_resolved_interpreter_under_seatbelt():
    cmd = script._command(script.ALL)
    assert cmd[0] == "/usr/bin/sandbox-exec"
    py = os.path.realpath(sys.executable)
    assert not os.path.islink(py)
    i = cmd.index(py, 1 + cmd.index("-f"))
    assert cmd[i + 1:] == [*script.PY_FLAGS, os.path.realpath(script.CHILD)]
    assert "-I" not in cmd  # -I implies -E, which would ignore PYTHONHASHSEED
    assert f"PYTHON={py}" in cmd and f"PREFIX={os.path.realpath(sys.base_prefix)}" in cmd
    assert script._command(script.ALL - {"seatbelt"})[0] == py


def test_unknown_layers_are_refused():
    import asyncio
    with pytest.raises(ValueError):
        asyncio.run(script.run("x = 1", {}, None, layers=frozenset({"nope"})))


# --- the watchdog's memory reading ----------------------------------------------------------------------

@macos
async def test_memory_is_read_through_libproc():
    assert script._proc_pid_rusage() is not None
    res = await script.run("def layout(p):\n    return {'entities': [], 'lines': []}\n", {}, None)
    assert res["status"] == "ok", res
    assert 4 * 2**20 < res["peak_memory"] < 64 * 2**20


@macos
async def test_memory_falls_back_to_ps(monkeypatch):
    monkeypatch.setattr(script, "_libproc", False)
    assert script._proc_pid_rusage() is None
    res = await script.run("def layout(p):\n    x = [0] * 10**9\n    return {}\n", {}, None)
    assert res["reason"] in ("memory_limit", "timeout"), res  # ps polls slower than libproc
    assert res["peak_memory"] > 0
    assert await script.memory_of(os.getpid()) > 0


@macos
async def test_a_run_returns_its_hashes():
    res = await script.run("def layout(p):\n    return {'entities': [{'name': 'a'}]}\n",
                           {"n": 1}, {"k": 1}, name="mine")
    assert res["status"] == "ok", res
    assert res["plan"] == {"entities": [{"name": "a"}], "lines": []}
    assert res["plan_sha256"] == script.sha256_text(script.canonical_json(res["plan"]))
    assert res["code_sha256"] == script.sha256_text(
        "def layout(p):\n    return {'entities': [{'name': 'a'}]}\n")
    assert res["params_sha256"] == script.sha256_text('{"n":1}')
    assert res["facts_sha256"] == script.sha256_text('{"k":1}')
    assert res["runner_version"] == script.runner_version()


@macos
async def test_errors_name_the_script_and_trim_the_traceback():
    code = ("def a(n):\n    return b(n)\n"
            "def b(n):\n    return {}['missing' + 'x' * 500]\n"
            "def layout(p):\n    return a(1)\n")
    res = await script.run(code, {}, None, name="col")
    assert res["reason"] == "script_error"
    err = res["error"]
    assert err["kind"] == "KeyError" and err["line"] == 4
    assert err["traceback"].splitlines()[0].startswith("line 6, in layout")
    assert "child.py" not in str(res) and "<col>" not in err["traceback"]
    assert len(str(err)) <= 2048 + 200


@macos
async def test_facts_reach_plankit_not_the_script(tmp_path):
    res = await script.run("def layout(p):\n    return {'entities': [{'x': facts}]}\n",
                           {}, {"secret": 1})
    assert res["reason"] == "script_error" and res["error"]["kind"] == "NameError"
