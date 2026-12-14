"""plan_script's parent side: the AST gate, the plan shape check, limits and hashes (Task 2);
the canonical plan, params_schema and params, and the script store (Task 4).

The escape suite (every layer on its own) is tests/test_sandbox_escape.py. The scripts here are
test-author fixtures under companion/tests/; Claude never sees them.
"""
from __future__ import annotations

import json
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


# --- Task 4: the canonical plan ----------------------------------------------------------------------

def test_canonical_plan_snaps_float_noise_and_keeps_only_build_plans_keys():
    raw = {"lines": [{"underground": True, "to": {"y": 4.0000004, "x": 0.5},
                      "from": {"x": 0.49999999, "y": 0}, "item": "transport-belt",
                      "direction": None}],
           "entities": [{"y": 2.0000001, "x": 1.4999999, "name": "assembling-machine-2",
                         "recipe": "iron-gear-wheel", "direction": "east", "item": None},
                        {"name": "underground-belt", "x": -3.5, "y": 0.5, "type": "input",
                         "direction": "south"},
                        {"name": "wooden-chest", "x": 7, "y": -0.0}]}
    plan = script.canonical_plan(raw)
    assert plan == {
        "entities": [{"name": "assembling-machine-2", "x": 1.5, "y": 2, "direction": "east",
                      "recipe": "iron-gear-wheel"},
                     {"name": "underground-belt", "x": -3.5, "y": 0.5, "direction": "south",
                      "type": "input"},
                     {"name": "wooden-chest", "x": 7, "y": 0}],
        "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 0},
                   "to": {"x": 0.5, "y": 4}, "underground": True}]}
    assert isinstance(plan["entities"][0]["y"], int)       # 2.0000001 -> 2, not 2.0
    assert json.dumps(plan["entities"][2]["y"]) == "0"      # no -0


def test_canonical_plan_keeps_the_scripts_order_and_hashes_key_order_free():
    a = {"entities": [{"name": "inserter", "x": 2.5, "y": 0.5},
                      {"name": "inserter", "x": 0.5, "y": 0.5}]}
    b = {"lines": [], "entities": [{"y": 0.5, "x": 2.5, "name": "inserter"},
                                   {"y": 0.5000000001, "name": "inserter", "x": 0.5}]}
    pa, pb = script.canonical_plan(a), script.canonical_plan(b)
    assert [e["x"] for e in pa["entities"]] == [2.5, 0.5]   # not sorted
    assert pa == pb and script.plan_sha256(pa) == script.plan_sha256(pb)
    assert script.plan_sha256(pa) == script.sha256_text(script.canonical_json(pa))
    swapped = {"entities": list(reversed(pa["entities"])), "lines": []}
    assert script.plan_sha256(swapped) != script.plan_sha256(pa)  # order is part of the plan
    one = script.canonical_plan({"entities": [{"name": "wooden-chest", "x": 1.0, "y": 1.5}]})
    other = script.canonical_plan({"entities": [{"name": "wooden-chest", "x": 1, "y": 1.5}]})
    assert script.plan_sha256(one) == script.plan_sha256(other)  # 1.0 and 1 are one plan


@pytest.mark.parametrize("raw, says", [
    ({"entities": [{"name": "inserter", "x": 0.3, "y": 0.5}]}, "entities[1].x = 0.3 is off the"),
    ({"entities": [{"name": "inserter", "x": 0.5, "y": 0.50001}]}, "entities[1].y"),
    ({"entities": [{"name": "inserter", "x": 0.5, "y": 0.5},
                   {"name": "inserter", "x": 0.5, "y": 0.5, "dir": "east"}]},
     "entities[2]: unknown key(s) 'dir'"),
    ({"entities": [{"name": "inserter", "x": 0.5, "y": 0.5, "direction": "up"}]},
     "entities[1].direction must be one of north"),
    ({"entities": [{"name": "inserter", "x": 0.5, "y": 0.5, "direction": 2}]},
     "entities[1].direction"),
    ({"entities": [{"name": "Inserter", "x": 0.5, "y": 0.5}]}, "entities[1].name"),
    ({"entities": [{"name": "inserter", "x": True, "y": 0.5}]}, "entities[1].x must be a finite"),
    ({"entities": [{"name": "inserter", "x": "1", "y": 0.5}]}, "entities[1].x must be a finite"),
    ({"entities": [{"name": "inserter", "x": 2e6, "y": 0.5}]}, "beyond"),
    ({"entities": [{"name": "inserter", "y": 0.5}]}, "entities[1] needs name, x and y"),
    ({"entities": [{"name": "underground-belt", "x": 0.5, "y": 0.5, "type": "in"}]},
     "entities[1].type must be input or output"),
    ({"entities": [{"name": "assembling-machine-1", "x": 1.5, "y": 1.5, "recipe": 5}]},
     "entities[1].recipe"),
    ({"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5}}]}, "lines[1] needs item, from"),
    ({"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5}, "to": {"x": 0.5, "y": 3.25}}]},
     "lines[1].to.y = 3.25 is off"),
    ({"lines": [{"item": "pipe", "from": [0.5, 0.5], "to": {"x": 0.5, "y": 3}}]},
     "lines[1].from must be {x, y}"),
    ({"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5, "z": 0},
                 "to": {"x": 0.5, "y": 3}}]}, "lines[1].from must be {x, y}"),
    ({"lines": [{"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 0, "y": 3},
                 "underground": "yes"}]}, "lines[1].underground must be true or false"),
    ({"lines": [{"item": "pipe", "from": {"x": 0, "y": 0}, "to": {"x": 0, "y": 3}, "n": 1}]},
     "lines[1]: unknown key(s) 'n'"),
    ({"entities": [], "other": []}, "unexpected keys"),
    ([], "must return a dict"),
    ({"entities": [{"name": "wooden-chest", "x": 0.5, "y": 0.5}] * 2001}, "at most 2000"),
])
def test_canonical_plan_refuses_with_the_first_bad_entry_named(raw, says):
    with pytest.raises(script.BadResult) as e:
        script.canonical_plan(raw)
    assert says in str(e.value)


# --- Task 4: params_schema and params ----------------------------------------------------------------

SCHEMA = {"rows": {"type": "int", "default": 4, "min": 1, "max": 40, "doc": "a note"},
          "rate": {"type": "number", "min": 0.5},
          "fuel": {"type": "str", "choices": ["coal", "wood"], "default": "coal"},
          "flip": {"type": "bool", "default": False},
          "names": {"type": "list", "default": []}}


def test_check_schema_keeps_a_good_schema():
    assert script.check_schema(None) is None
    assert script.check_schema(SCHEMA) == SCHEMA
    assert script.check_schema({}) == {}
    assert script.check_schema({"n": {"type": "int", "default": 3.0}}) == \
        {"n": {"type": "int", "default": 3}}


@pytest.mark.parametrize("schema, says", [
    ([], "params_schema must be an object"),
    ({f"p{i}": {"type": "int"} for i in range(31)}, "at most 30"),
    ({"1x": {"type": "int"}}, "a parameter name"),
    ({"a b": {"type": "int"}}, "a parameter name"),
    ({"x" * 41: {"type": "int"}}, "a parameter name"),
    ({"n": "int"}, "params_schema.n must be an object"),
    ({"n": {"type": "float"}}, "params_schema.n.type must be one of int, number"),
    ({"n": {}}, "params_schema.n.type"),
    ({"n": {"type": "int", "step": 2}}, "unknown key(s) 'step'"),
    ({"n": {"type": "str", "min": 1}}, "min applies to int and number only"),
    ({"n": {"type": "int", "max": "9"}}, "max must be a finite number"),
    ({"n": {"type": "int", "min": 5, "max": 2}}, "min 5 is above max 2"),
    ({"n": {"type": "bool", "choices": [True]}}, "choices applies to int, number and str"),
    ({"n": {"type": "int", "choices": []}}, "choices must be a list of 1 to 50"),
    ({"n": {"type": "int", "choices": list(range(51))}}, "choices must be a list of 1 to 50"),
    ({"n": {"type": "int", "choices": [1, "2"]}}, "choices[1] must be an int"),
    ({"n": {"type": "int", "doc": "x" * 201}}, "doc must be a string of at most 200"),
    ({"n": {"type": "int", "default": 0, "min": 1}}, "params_schema.n.default = 0 is below"),
    ({"n": {"type": "str", "default": "oil", "choices": ["coal"]}}, "not one of its choices"),
    ({"n": {"type": "list", "default": [[1]]}}, "default[0] must be a number, a string"),
])
def test_check_schema_refuses(schema, says):
    with pytest.raises(ValueError) as e:
        script.check_schema(schema)
    assert says in str(e.value)


def test_check_params_fills_defaults_and_checks_every_rule():
    schema = script.check_schema(SCHEMA)
    assert script.check_params(schema, {"rate": 0.75}) == \
        {"rows": 4, "rate": 0.75, "fuel": "coal", "flip": False, "names": []}
    got = script.check_params(schema, {"rows": 40.0, "rate": 2, "fuel": "wood", "flip": True,
                                       "names": ["a", 1, 2.5, True]})
    assert got == {"rows": 40, "rate": 2, "fuel": "wood", "flip": True,
                   "names": ["a", 1, 2.5, True]}
    assert isinstance(got["rows"], int)


@pytest.mark.parametrize("params, says", [
    ({}, "params.rate is required"),
    ({"rate": 1, "cols": 3}, "unknown param(s) 'cols'"),
    ({"rate": 1, "rows": 0}, "params.rows = 0 is below its min 1"),
    ({"rate": 1, "rows": 41}, "above its max 40"),
    ({"rate": 1, "rows": 2.5}, "params.rows must be an int"),
    ({"rate": 1, "rows": True}, "params.rows must be an int"),
    ({"rate": 1, "rows": "3"}, "params.rows must be an int"),
    ({"rate": float("nan")}, "params.rate must be a finite number"),
    ({"rate": float("inf")}, "params.rate must be a finite number"),
    ({"rate": 0.25}, "below its min 0.5"),
    ({"rate": 1, "fuel": "oil"}, "not one of its choices"),
    ({"rate": 1, "fuel": 3}, "params.fuel must be a string"),
    ({"rate": 1, "flip": 1}, "params.flip must be true or false"),
    ({"rate": 1, "names": "a"}, "params.names must be a list"),
    ({"rate": 1, "names": [{"x": 1}]}, "params.names[0] must be a number, a string or a bool"),
    ({"rate": 1, "names": [None]}, "params.names[0]"),
    ({"rate": 1, "names": ["x" * 5000]}, "over 4096 bytes"),
    ([1], "params must be an object"),
])
def test_check_params_refuses(params, says):
    with pytest.raises(ValueError) as e:
        script.check_params(script.check_schema(SCHEMA), params)
    assert says in str(e.value)


def test_check_params_without_a_schema_passes_them_through_bounded():
    assert script.check_params(None, None) == {}
    assert script.check_params(None, {"any": [1, {"x": "y"}]}) == {"any": [1, {"x": "y"}]}
    with pytest.raises(ValueError, match="at most 30"):
        script.check_params(None, {f"k{i}": i for i in range(31)})
    with pytest.raises(ValueError, match="over 4096 bytes"):
        script.check_params(None, {"s": "x" * 4100})
    with pytest.raises(ValueError, match="not plain JSON"):
        script.check_params(None, {"s": float("nan")})
    with pytest.raises(ValueError, match="not plain JSON"):
        script.check_params(None, {"s": {1, 2}})
    assert script.check_params({}, {}) == {}
    with pytest.raises(ValueError, match="this script takes none"):
        script.check_params({}, {"x": 1})


# --- Task 4: the script store ----------------------------------------------------------------------

CODE = "def layout(params):\n    return {'entities': [], 'lines': []}\n"


def test_store_round_trip(tmp_path):
    s = script.ScriptStore(tmp_path / "scripts")
    assert s.names() == [] and s.listing() == {"scripts": []}
    rec, replaced = s.save("col-a", CODE, SCHEMA, "a note", saved_tick=120)
    assert replaced is False
    assert rec == {"name": "col-a", "code": CODE, "params_schema": SCHEMA, "doc": "a note",
                   "code_sha256": script.sha256_text(CODE), "saved_tick": 120,
                   "runner_version": script.runner_version(), "version": 1, "placed": [],
                   "surface": "nauvis",
                   "runs": []}
    assert s.load("col-a") == rec and s.exists("col-a") and not s.exists("col-b")
    assert s.names() == ["col-a"]
    assert oct((tmp_path / "scripts").stat().st_mode)[-3:] == "700"
    assert not list((tmp_path / "scripts").glob("*.tmp"))
    assert s.delete("col-a") is True and s.delete("col-a") is False
    with pytest.raises(KeyError):
        s.load("col-a")


def test_store_keeps_runs_across_an_edit_and_only_the_last_ten(tmp_path):
    s = script.ScriptStore(tmp_path)
    s.save("m", CODE)
    for i in range(12):
        s.record_run("m", {"params": {"n": i}, "plan_sha256": "a" * 64, "entities": i,
                           "check_ok": True, "saved_as": None, "tick": i,
                           "code_sha256": script.sha256_text(CODE), "facts_sha256": "f" * 64,
                           "runner_version": script.runner_version(), "printed": "dropped"})
    rec = s.load("m")
    assert [r["tick"] for r in rec["runs"]] == list(range(2, 12))
    assert "saved_as" not in rec["runs"][0] and "printed" not in rec["runs"][0]
    assert rec["runs"][0]["params_sha256"] == script.params_sha256({"n": 2})
    edited = CODE.replace("[]", "[ ]", 1)
    rec2, replaced = s.save("m", edited, None, None, saved_tick=99)
    assert replaced is True and rec2["code"] == edited and len(rec2["runs"]) == 10
    assert rec2["version"] == 2
    with pytest.raises(KeyError):
        s.record_run("nope", {"params": {}})


def test_last_run_and_changed_hashes(tmp_path):
    s = script.ScriptStore(tmp_path)
    s.save("m", CODE)
    base = {"plan_sha256": "1" * 64, "code_sha256": "c" * 64, "facts_sha256": "f" * 64,
            "runner_version": "1+py3.11.18"}
    s.record_run("m", {**base, "params": {"b": 1, "a": 2}, "tick": 1})
    s.record_run("m", {**base, "params": {"a": 3}, "tick": 2})
    rec = s.load("m")
    assert script.last_run(rec, {"a": 2, "b": 1})["tick"] == 1   # key order free
    assert script.last_run(rec, {"a": 9}) is None
    now = {**base, "code_sha256": "d" * 64}
    assert script.changed_hashes(rec["runs"][0], now) == ["code_sha256"]
    assert script.changed_hashes(rec["runs"][0], {**now, "runner_version": "2+py3.12"}) == \
        ["code_sha256", "runner_version"]
    assert script.changed_hashes(rec["runs"][0], base) == []


@pytest.mark.parametrize("name", ["", "Big", "../x", "a/b", "a.json", "x" * 65, 5, None, "-a"])
def test_store_refuses_bad_names(tmp_path, name):
    with pytest.raises(ValueError, match="a script name"):
        script.ScriptStore(tmp_path / "s").save(name, CODE)
    assert not (tmp_path / "s").exists()


@pytest.mark.parametrize("code, schema, doc, says", [
    ("x" * 16385, None, None, "at most 16384"),
    ("a = 1\x00", None, None, "NUL"),
    (b"\xff", None, None, "not UTF-8"),
    (5, None, None, "code must be a string"),
    (CODE, {"n": {"type": "float"}}, None, "params_schema.n.type"),
    (CODE, None, "x" * 301, "doc must be a string of at most 300"),
    (CODE, None, 7, "doc must be a string"),
])
def test_store_refuses_bad_scripts(tmp_path, code, schema, doc, says):
    with pytest.raises(ValueError) as e:
        script.ScriptStore(tmp_path / "s").save("m", code, schema, doc)
    assert says in str(e.value)
    assert not (tmp_path / "s").exists()


def test_store_has_no_cap_on_the_number_of_scripts(tmp_path):
    s = script.ScriptStore(tmp_path)
    n = 225                                        # past the plan store's old cap of 200
    for i in range(n):
        s.save(f"s{i:03d}", CODE, doc=f"n{i}", saved_tick=i)
    assert len(s.names()) == n
    listing = s.listing()
    assert len(listing["scripts"]) == script.LIST_CAP == 20 and listing["scripts_total"] == n
    assert listing["scripts"][0] == {"name": "s000", "v": 1, "placed": 0, "doc": "n0",
                                     "params": []}
    assert not hasattr(script, "MAX_SCRIPTS")


def test_listing_shows_each_signature_and_its_params(tmp_path):
    s = script.ScriptStore(tmp_path)
    s.save("m", CODE, SCHEMA)
    s.record_run("m", {"params": {"rate": 1}, "tick": 77})
    assert s.listing() == {"scripts": [{"name": "m", "v": 1, "placed": 0,
                                        "params": list(SCHEMA)}]}
    s.save("m", CODE, SCHEMA, kind="one-off", shape={"size": "3x4", "makes": ["smelting"]})
    assert s.listing()["scripts"][0] == {"name": "m", "v": 2, "placed": 0, "kind": "one-off",
                                         "makes": ["smelting"], "size": "3x4",
                                         "params": list(SCHEMA)}


def test_an_unreadable_record_is_no_script(tmp_path):
    s = script.ScriptStore(tmp_path)
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "nocode.json").write_text('{"name": "nocode"}', encoding="utf-8")
    for name in ("bad", "nocode"):
        with pytest.raises(KeyError):
            s.load(name)
    assert s.listing() == {"scripts": []}


def test_two_lineages_never_see_each_others_scripts(tmp_path):
    from autopilot.runs import Run
    runs = tmp_path / "runs"
    a1 = Run.create(runs, "run-1", "o", {"lineage_id": "a" * 32}, {})
    b = Run.create(runs, "run-1", "o", {"lineage_id": "b" * 32}, {})   # a new fresh map
    a2 = Run.create(runs, "run-9", "o", {"lineage_id": "a" * 32}, {})  # from a's checkpoint
    old = Run.create(runs, "run-1", "o", {"seed": 1}, {})               # no lineage id
    script.ScriptStore(a1.scripts_dir).save("module", CODE)
    assert script.ScriptStore(b.scripts_dir).names() == []
    assert script.ScriptStore(old.scripts_dir).names() == []
    assert script.ScriptStore(a2.scripts_dir).names() == ["module"]
    resumed = Run.open(runs, a1.dir_name)                               # a resume
    assert script.ScriptStore(resumed.scripts_dir).names() == ["module"]
    script.ScriptStore(old.scripts_dir).save("own", CODE)
    assert script.ScriptStore(a2.scripts_dir).names() == ["module"]
    assert script.ScriptStore(b.scripts_dir).names() == []
