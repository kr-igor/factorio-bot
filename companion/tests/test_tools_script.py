"""The script tools (plan_script Task 5) over FakeGame: script_save, script_run, script_show,
script_list, script_delete, and what they change in plan_show / plan_list.

The scripts here are the test author's fixtures under companion/tests/; Claude never sees them.
script_run runs them in the real sandbox (macOS only)."""
import json
import sys

import pytest

from autopilot.planning import plans as P
from autopilot.planning import script as S
from autopilot.tools import RESULT_LIMIT

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the sandbox is macOS only")

ROW = """
def layout(params):
    n, y = params["n"], params["y"]
    return {"entities": [{"name": "wooden-chest", "x": i + 0.5, "y": y + 0.5}
                         for i in range(n)], "lines": []}
"""
ROW_SCHEMA = {"n": {"type": "int", "default": 3, "min": 1, "max": 2000, "doc": "chests"},
              "y": {"type": "int", "default": 0}}


def _calls(run, tool=None):
    return [e for e in run.timeline_entries()
            if e["kind"] == "tool_call" and (tool is None or e["tool"] == tool)]


def _kinds(run, kind):
    return [e for e in run.timeline_entries() if e["kind"] == kind]


def _size(r):
    return len(json.dumps(r, separators=(",", ":"), ensure_ascii=False))


@pytest.fixture
def world_game(fake_game):
    fake_game.tiles_fn = fake_game.world_tiles
    fake_game.entities = []
    fake_game.inventory = {}
    return fake_game


async def _save_row(tools, name="row", code=ROW, schema=ROW_SCHEMA):
    r = await tools.call("script_save", {"name": name, "code": code, "params_schema": schema,
                                         "doc": "a row of chests"})
    assert r["status"] == "ok", r
    return r


# ------------------------------------------------------------------ the round trip

async def test_save_run_show_list_delete(tools, world_game, run):
    r = await _save_row(tools)
    assert r["saved"] == "row" and r["replaced"] is False and r["gate"] == "ok"
    assert r["params"] == ["n", "y"] and r["code_sha256"] == S.sha256_text(ROW)
    [saved] = _kinds(run, "script_saved")
    assert saved["name"] == "row" and saved["bytes"] == len(ROW.encode())
    assert saved["code_sha256"] == r["code_sha256"]
    assert (run.scripts_dir / "row.json").is_file()

    r = await tools.call("script_run", {"name": "row"})
    assert r["status"] == "ok", r
    assert r["script"] == "row" and r["params"] == {"n": 3, "y": 0}
    assert r["summary"]["entities"] == 3 and r["check"]["ok"] is True
    assert len(r["plan_sha256"]) == 64 and "plan" not in r and "saved" not in r
    assert isinstance(r["cpu_ms"], int) and "differs_from_last" not in r
    sha = r["plan_sha256"]

    r = await tools.call("script_show", {"name": "row"})
    assert r["status"] == "ok" and r["code"] == "\n".join(ROW.splitlines())
    assert r["lines_total"] == len(ROW.splitlines()) and "more" not in r
    assert r["doc"] == "a row of chests" and r["params_schema"]["n"]["max"] == 2000
    assert r["runs"] == [{"params": {"n": 3, "y": 0}, "plan_sha256": sha, "entities": 3,
                          "check_ok": True, "tick": r["runs"][0]["tick"]}]

    r = await tools.call("script_list")
    assert r["count"] == 1 and "more" not in r and r["families"] == {"row": 1}
    assert r["top"][0]["name"] == "row" and r["top"][0]["origin"] == "y"
    assert r["one_offs"] == 1

    r = await tools.call("script_delete", {"name": "row"})
    assert r == {"status": "ok", "name": "row", "deleted": True}
    r = await tools.call("script_delete", {"name": "row"})
    assert r["status"] == "ok" and r["deleted"] is False
    assert [e["name"] for e in _kinds(run, "script_deleted")] == ["row"]
    r = await tools.call("script_run", {"name": "row"})
    assert (r["status"], r["reason"]) == ("error", "no_such_script"), r
    assert "none stored" in r["detail"]
    assert world_game.acts == []                       # nothing reached the game as an action


async def test_every_call_records_exactly_one_tool_call(tools, world_game, run):
    await _save_row(tools)
    await tools.call("script_run", {"name": "row", "params": {"n": 2}})
    await tools.call("script_run", {"name": "row", "params": {"n": "2"}})   # refused
    await tools.call("script_show", {"name": "row"})
    await tools.call("script_list")
    await tools.call("script_delete", {"name": "row"})
    assert [e["tool"] for e in _calls(run)] == ["script_save", "script_run", "script_run",
                                                "script_show", "script_list", "script_delete"]


async def test_trial_code_runs_without_being_stored(tools, world_game, run):
    r = await tools.call("script_run", {"code": ROW, "params": {"n": 2, "y": 4}})
    assert r["status"] == "ok", r
    assert r["trial"] is True and "script" not in r and r["summary"]["entities"] == 2
    assert r["summary"]["bbox"]["y1"] == 4
    assert (await tools.call("script_list"))["count"] == 0
    assert _kinds(run, "script_saved") == []


@pytest.mark.parametrize("args, says", [
    ({}, "exactly one"),
    ({"name": "row", "code": ROW}, "exactly one"),
    ({"name": "Row"}, "name"),
    ({"name": "row", "params": {"n": 0}}, "below its min"),
    ({"name": "row", "params": {"n": "3"}}, "must be an int"),
    ({"name": "row", "params": {"rows": 3}}, "unknown param"),
    ({"name": "row", "params": [3]}, "params must be an object"),
    ({"name": "row", "check": "yes"}, "check must be true or false"),
    ({"name": "row", "tiled": {"dx": 0, "dy": 0}}, "can't both be 0"),
    ({"name": "row", "tiled": {"dx": 3}, "check": False}, "leave out check false"),
    ({"name": "row", "save_as": "B d"}, "save_as"),
    ({"name": "row", "show_plan": 1}, "show_plan must be"),
])
async def test_run_bad_args(tools, world_game, args, says):
    await _save_row(tools)
    r = await tools.call("script_run", args)
    assert (r["status"], r["reason"]) == ("error", "bad_args"), r
    assert says in r["detail"], r


async def test_params_defaults_are_filled_and_given_ones_kept(tools, world_game):
    await _save_row(tools)
    r = await tools.call("script_run", {"name": "row", "params": {"y": 7}})
    assert r["params"] == {"n": 3, "y": 7} and r["summary"]["bbox"]["y1"] == 7
    r = await tools.call("script_run", {"name": "row", "params": {"n": 5.0}})
    assert r["params"] == {"n": 5, "y": 0} and r["summary"]["entities"] == 5


async def test_without_a_schema_params_pass_through(tools, world_game):
    r = await tools.call("script_save", {"name": "free", "code": ROW})
    assert r["status"] == "ok" and r["params"] is None
    r = await tools.call("script_run", {"name": "free", "params": {"n": 2, "y": 1}})
    assert r["status"] == "ok" and r["params"] == {"n": 2, "y": 1}
    r = await tools.call("script_run", {"name": "free"})
    assert r["reason"] == "script_error" and "KeyError" in json.dumps(r["error"])


async def test_same_code_and_params_give_the_same_plan(tools, world_game):
    await _save_row(tools)
    a = await tools.call("script_run", {"name": "row", "params": {"n": 4}})
    b = await tools.call("script_run", {"name": "row", "params": {"n": 4}})
    t = await tools.call("script_run", {"code": ROW, "params": {"n": 4, "y": 0}})
    assert a["plan_sha256"] == b["plan_sha256"] == t["plan_sha256"]
    assert "differs_from_last" not in b


# ------------------------------------------------------------------ save_as, source, build

async def test_save_as_then_build_plan_builds_it(tools, world_game, run):
    g = world_game
    await _save_row(tools)
    r = await tools.call("script_run", {"name": "row", "params": {"n": 4}, "save_as": "row-4"})
    assert r["status"] == "ok", r
    assert r["saved"] == "row-4" and r["replaced"] is False and "plan" not in r
    src = {"script": "row", "params": {"n": 4, "y": 0}, "code_sha256": r["code_sha256"],
           "plan_sha256": r["plan_sha256"]}
    rec = P.PlanStore(run.plans_dir).load("row-4")
    assert rec["source"] == src and rec["check"]["ok"] is True
    shown = await tools.call("plan_show", {"name": "row-4"})
    assert shown["source"] == src and len(shown["plan"]["entities"]) == 4
    listed = await tools.call("plan_list")
    assert listed["recent"][0]["name"] == "row-4" and listed["recent"][0]["script"] == "row"
    [saved] = _kinds(run, "plan_saved")
    assert saved["name"] == "row-4" and saved["entities"] == 4
    runs = (await tools.call("script_show", {"name": "row"}))["runs"]
    assert runs[-1]["saved_as"] == "row-4"

    g.inventory = {"wooden-chest": 4}
    r = await tools.call("build_plan", {"plan_name": "row-4", "why": "build the script's row"})
    assert r["status"] == "finished", r
    assert r["report"]["progress"]["done"] is True
    assert sorted(e["position"]["x"] for e in g.entities) == [0.5, 1.5, 2.5, 3.5]

    # a plan saved by hand has no source, and plan_show says nothing of one
    await tools.call("plan_save", {"name": "hand", "plan": {"entities": [
        {"name": "wooden-chest", "x": 9.5, "y": 9.5}]}})
    assert "source" not in await tools.call("plan_show", {"name": "hand"})
    # deleting the script leaves the plan and its source
    await tools.call("script_delete", {"name": "row"})
    assert (await tools.call("plan_show", {"name": "row-4"}))["source"] == src


async def test_trial_save_as_stores_the_plan_without_a_source(tools, world_game, run):
    r = await tools.call("script_run", {"code": ROW, "params": {"n": 2, "y": 0},
                                        "save_as": "t"})
    assert r["status"] == "ok" and r["saved"] == "t"
    assert "source" not in P.PlanStore(run.plans_dir).load("t")


async def test_check_false_true_and_tiled(tools, world_game):
    g = world_game
    await _save_row(tools)
    g.entities = [{"unit_number": 300, "name": "iron-chest", "type": "container",
                   "position": {"x": 1.5, "y": 0.5}}]
    r = await tools.call("script_run", {"name": "row"})
    assert r["status"] == "ok" and r["check"]["ok"] is False, r
    assert r["check"]["errors"] >= 1 and r["check"]["first_errors"]
    r = await tools.call("script_run", {"name": "row", "check": False})
    assert r["status"] == "ok" and r["check"] == {"ok": None, "skipped": "check false"}
    r = await tools.call("script_run", {"name": "row", "check": False, "save_as": "unchecked"})
    shown = await tools.call("plan_show", {"name": "unchecked", "summary_only": True})
    assert shown["check"]["ok"] is None and "check false" in shown["check"]["skipped"]
    g.entities = []
    r = await tools.call("script_run", {"name": "row", "tiled": {"dx": 3, "dy": 0}})
    assert r["check"]["ok"] is True, r
    r = await tools.call("script_run", {"name": "row", "tiled": {"dx": 1, "dy": 0}})
    assert r["check"]["ok"] is False, r                   # the copies overlap
    # with tiled the store keeps the plan's own verdict
    r = await tools.call("script_run", {"name": "row", "tiled": {"dx": 1, "dy": 0},
                                        "save_as": "own"})
    assert r["check"]["ok"] is False
    shown = await tools.call("plan_show", {"name": "own", "summary_only": True})
    assert shown["check"]["ok"] is True


async def test_rates(tools, world_game):
    await _save_row(tools)
    r = await tools.call("script_run", {"name": "row", "rates": True})
    assert r["status"] == "ok", r
    assert isinstance(r["rates"], dict) and "outputs" in r["rates"]
    assert "rates" not in await tools.call("script_run", {"name": "row"})


async def test_show_plan(tools, world_game):
    await _save_row(tools)
    r = await tools.call("script_run", {"name": "row", "params": {"n": 2}, "show_plan": True})
    assert r["plan"]["entities"] == [{"name": "wooden-chest", "x": 0.5, "y": 0.5},
                                     {"name": "wooden-chest", "x": 1.5, "y": 0.5}]
    r = await tools.call("script_run", {"name": "row", "params": {"n": 301}, "show_plan": True,
                                        "save_as": "big"})
    assert (r["status"], r["reason"]) == ("error", "bad_args"), r
    assert "at most 300" in r["detail"] and "plan_show" in r["detail"]
    assert (await tools.call("plan_list"))["count"] == 0       # refused before saving


async def test_differs_from_last_names_the_changed_hash(tools, world_game):
    await _save_row(tools)
    a = await tools.call("script_run", {"name": "row", "params": {"n": 2}})
    edited = ROW.replace("y + 0.5", "y + 1.5")
    r = await tools.call("script_save", {"name": "row", "code": edited,
                                         "params_schema": ROW_SCHEMA})
    assert r["replaced"] is True
    b = await tools.call("script_run", {"name": "row", "params": {"n": 2}})
    assert b["plan_sha256"] != a["plan_sha256"]
    assert b["differs_from_last"] == {"plan_sha256_before": a["plan_sha256"],
                                      "changed": ["code_sha256"]}
    c = await tools.call("script_run", {"name": "row", "params": {"n": 2}})
    assert "differs_from_last" not in c
    # other params are another run, not a difference
    d = await tools.call("script_run", {"name": "row", "params": {"n": 3}})
    assert "differs_from_last" not in d


# ------------------------------------------------------------------ errors

async def test_save_refuses_what_the_gate_refuses_and_stores_nothing(tools, world_game, run):
    r = await tools.call("script_save", {"name": "bad", "code": "import os\n\ndef layout(p):\n"
                                                                "    return {}\n"})
    assert (r["status"], r["reason"]) == ("error", "bad_args"), r
    assert r["error"]["line"] == 1 and "line 1" in r["detail"] and "nothing stored" in r["detail"]
    r = await tools.call("script_save", {"name": "bad", "code": "def layout(p:\n"})
    assert r["reason"] == "bad_args" and r["error"]["kind"] == "SyntaxError"
    r = await tools.call("script_save", {"name": "bad", "code": "x = 1\n" * 3000})
    assert r["reason"] == "bad_args" and "at most 16384" in r["detail"]
    r = await tools.call("script_save", {"name": "bad", "code": "x = 1\x00"})
    assert r["reason"] == "bad_args"
    r = await tools.call("script_save", {"name": "bad", "code": ROW, "params_schema": {
        "n": {"type": "float"}}})
    assert r["reason"] == "bad_args" and "type" in r["detail"]
    r = await tools.call("script_save", {"name": "bad", "code": ROW, "params_schema": {
        f"p{i}": {"type": "str", "choices": ["c" * 90] * 50} for i in range(2)}})
    assert r["reason"] == "bad_args" and "4096 bytes" in r["detail"]
    r = await tools.call("script_save", {"name": "bad", "code": ROW, "doc": "d" * 301})
    assert r["reason"] == "bad_args" and "doc" in r["detail"]
    assert (await tools.call("script_list"))["count"] == 0
    assert _kinds(run, "script_saved") == []


RAISES = """
def helper(n):
    return [1][n]

def layout(params):
    return helper(params.get("i", 5))
"""


@pytest.mark.parametrize("code, reason, says", [
    (RAISES, "script_error", "IndexError"),
    ("import os\ndef layout(p):\n    return {}\n", "forbidden", "os"),
    ("def layout(p):\n    while True:\n        pass\n", "timeout", "CPU"),
    ("def layout(p):\n    return [0] * 10**9\n", "memory_limit", "MB"),
    ("def layout(p):\n    return 5\n", "bad_result", "dict"),
    ("def layout(p):\n    return {'entities': [], 'lines': []}\n", "bad_result",
     "no entities"),
    ("def layout(p):\n    return {'entities': [{'name': 'wooden-chest', 'x': 0.3, "
     "'y': 0.5}]}\n", "bad_result", "entities[1].x"),
    ("def layout(p):\n    return {'entities': [{'name': 'no-such-thing', 'x': 0.5, "
     "'y': 0.5}]}\n", "bad_result", "no-such-thing"),
    ("def layout(p):\n    return {'entities': [{'name': 'wooden-chest', 'x': 0.5, "
     "'y': 0.5, 'colour': 1}]}\n", "bad_result", "colour"),
    ("def layout(p):\n    print('x' * 10**6)\n    return {'entities': 1}\n", "bad_result",
     "list"),
])
async def test_every_error_kind_comes_back_bounded(tools, world_game, code, reason, says):
    r = await tools.call("script_run", {"code": code})
    assert (r["status"], r["reason"]) == ("error", reason), r
    assert says in json.dumps(r), r
    assert r["trial"] is True and r["error"]["kind"] and r["detail"]
    assert _size(r) < RESULT_LIMIT and "child.py" not in json.dumps(r)


async def test_a_traceback_holds_only_the_scripts_frames(tools, world_game):
    await tools.call("script_save", {"name": "raises", "code": RAISES})
    r = await tools.call("script_run", {"name": "raises"})
    assert r["reason"] == "script_error" and r["script"] == "raises"
    tb = r["error"]["traceback"]
    text = json.dumps(tb)
    assert "in layout" in text and "in helper" in text and "child.py" not in text
    assert "plankit.py" not in text and len(text) <= 2048


async def test_printed_output_comes_back_cut(tools, world_game):
    code = ("def layout(p):\n    print('y' * 5000)\n"
            "    return {'entities': [{'name': 'wooden-chest', 'x': 0.5, 'y': 0.5}]}\n")
    r = await tools.call("script_run", {"code": code})
    assert r["status"] == "ok" and r["printed"] == "y" * 2048 and r["printed_cut"] is True


async def test_output_too_large_and_unavailable_pass_through(tools, world_game, monkeypatch):
    async def flooded(code, params, facts, **kw):
        return {"status": "error", "reason": "output_too_large",
                "error": {"kind": "output_too_large", "message": "over 2 MB of output"},
                "wall_ms": 9, "peak_memory": 0}
    monkeypatch.setattr(S, "run", flooded)
    r = await tools.call("script_run", {"code": ROW})
    assert (r["reason"], r["detail"]) == ("output_too_large", "over 2 MB of output")
    monkeypatch.undo()

    monkeypatch.setattr(S, "_available", (False, "forced unavailable for the test"))
    await _save_row(tools)                                   # saving needs no sandbox
    r = await tools.call("script_run", {"name": "row"})
    assert (r["status"], r["reason"]) == ("error", "script_unavailable"), r
    assert "forced unavailable" in r["detail"]


# ------------------------------------------------------------------ results stay bounded

def _big_code():
    body = """
def layout(params):
    w, h = params["w"], params["h"]
    return {"entities": [{"name": "wooden-chest", "x": i + 0.5, "y": j + 0.5}
                         for j in range(h) for i in range(w)], "lines": []}
"""
    pad = "# " + "p" * 76 + "\n"
    code = body + pad * ((16384 - len(body)) // len(pad))
    assert 16000 < len(code.encode()) <= 16384
    return code


async def test_a_2000_entry_plan_and_a_16_kb_script_keep_every_result_small(tools, world_game):
    code = _big_code()
    schema = {"w": {"type": "int", "default": 50, "doc": "d" * 200},
              "h": {"type": "int", "default": 40, "doc": "d" * 200}}
    results = [await tools.call("script_save", {"name": "big", "code": code,
                                                "params_schema": schema, "doc": "x" * 300})]
    for args in ({}, {"save_as": "big-plan"}, {"rates": True},
                 {"tiled": {"dx": 50, "dy": 0}, "rates": True, "save_as": "big-plan"},
                 {"params": {"w": 2000, "h": 1}}):
        r = await tools.call("script_run", {"name": "big", **args})
        assert r["status"] == "ok", r
        results.append(r)
    assert results[1]["summary"]["entities"] == 2000
    assert "skipped" in results[-1]["check"]               # 2000 tiles wide: ground unread
    results.append(await tools.call("script_show", {"name": "big"}))
    results.append(await tools.call("script_list"))
    results.append(await tools.call("plan_show", {"name": "big-plan"}))
    for r in results:
        assert _size(r) < RESULT_LIMIT, (_size(r), list(r))
    shown = results[-3]
    assert shown["lines_total"] == len(code.splitlines()) and "more" in shown


async def test_script_show_pages_the_code(tools, world_game):
    code = _big_code()
    await tools.call("script_save", {"name": "big", "code": code})
    lines = code.splitlines()
    got, start = [], 1
    for _ in range(10):
        r = await tools.call("script_show", {"name": "big", "from_line": start})
        assert r["from_line"] == start and _size(r) < RESULT_LIMIT
        got.extend(r["code"].split("\n"))
        if "more" not in r:
            break
        start = r["to_line"] + 1
    assert got == lines
    r = await tools.call("script_show", {"name": "big", "from_line": 2, "lines": 3})
    assert r["code"].split("\n") == lines[1:4] and r["to_line"] == 4
    r = await tools.call("script_show", {"name": "big", "from_line": len(lines) + 1})
    assert r["reason"] == "bad_args"


async def test_script_list_pages_with_a_total(tools, world_game, run):
    store = S.ScriptStore(run.scripts_dir)
    for i in range(25):
        store.save(f"s{i:02d}", ROW, doc="d" * 300)
    r = await tools.call("script_list")
    assert r["count"] == 25 and r["families"] == {"s": 25} and len(r["top"]) == 10
    assert "start" in r["more"]
    r = await tools.call("script_list", {"start": 1})
    assert r["count"] == 25 and len(r["scripts"]) <= 20 and _size(r) < RESULT_LIMIT
    names = [s["name"] for s in r["scripts"]]
    while "more" in r:
        nxt = int(r["more"].rsplit(" ", 1)[1])
        r = await tools.call("script_list", {"start": nxt})
        names += [s["name"] for s in r["scripts"]]
    assert names == [f"s{i:02d}" for i in range(25)]


async def test_plan_list_pages_with_a_total_and_no_cap_on_plans(tools, world_game, run):
    store = P.PlanStore(run.plans_dir)
    for i in range(230):
        store.save(f"p{i:03d}", {"plan": {"entities": [{"name": "wooden-chest", "x": 0.5,
                                                         "y": 0.5}]},
                                 "summary": {"entries": 1, "entities": 1}})
    r = await tools.call("plan_save", {"name": "zz", "plan": {"entities": [
        {"name": "wooden-chest", "x": 0.5, "y": 0.5}]}})
    assert r["status"] == "ok", r                              # past the old cap of 200
    r = await tools.call("plan_list")
    assert r["count"] == 231 and len(r["recent"]) == 10 and r["recent"][0]["name"] == "zz"
    assert r["families"] == {"p": 230, "zz": 1} and _size(r) < 1500
    r = await tools.call("plan_list", {"start": 1})
    assert r["count"] == 231 and len(r["plans"]) <= 50 and r["from"] == 1
    assert _size(r) < RESULT_LIMIT and "start" in r["more"]
    names = [p["name"] for p in r["plans"]]
    while "more" in r:
        r = await tools.call("plan_list", {"start": int(r["more"].rsplit(" ", 1)[1])})
        names += [p["name"] for p in r["plans"]]
    assert names == [f"p{i:03d}" for i in range(230)] + ["zz"]
    r = await tools.call("plan_list", {"start": 232})
    assert r["reason"] == "bad_args"


# ------------------------------------------------------------------ what Claude reads

async def test_the_script_tools_are_listed_with_factual_descriptions(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    save, run_ = listed["script_save"], listed["script_run"]
    assert S.reference_text() in save.description
    for fact in ("16384", "256 MB", "math, itertools and plankit", "layout(params)"):
        assert fact in save.description, fact
    for fact in ("save_as", "deterministic", "script_error", "forbidden", "timeout",
                 "memory_limit", "output_too_large", "bad_result", "script_unavailable"):
        assert fact in run_.description, fact
    for name in ("script_save", "script_run", "script_show", "script_list", "script_delete"):
        t = listed[name]
        assert "additionalProperties" not in t.input_schema
        for pname, prop in (t.input_schema.get("properties") or {}).items():
            assert prop.get("description"), (name, pname)
    assert set(save.input_schema["required"]) == {"name", "code"}
    assert run_.input_schema.get("required", []) == []


# ------------------------------------------------------------------ blocks (the library)

BLOCK = """
def layout(params):
    ox, oy, n = params["ox"], params["oy"], params["n"]
    return {"entities": [{"name": "wooden-chest", "x": ox + i + 0.5, "y": oy + 0.5}
                         for i in range(n)],
            "lines": [{"item": "transport-belt", "from": {"x": ox + 0.5, "y": oy + 1.5},
                       "to": {"x": ox + n - 0.5, "y": oy + 1.5}, "direction": "east"}]}
"""
BLOCK_SCHEMA = {"ox": {"type": "int", "default": 0}, "oy": {"type": "int", "default": 0},
                "n": {"type": "int", "default": 3, "min": 1}}
FIXED = """
def layout(params):
    return {"entities": [{"name": "wooden-chest", "x": 40.5 + i, "y": 7.5} for i in range(3)]}
"""


async def test_save_says_block_or_one_off(tools, world_game, run):
    r = await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA})
    assert r["status"] == "ok" and r["version"] == 1, r
    assert r["block"]["origin"] == ["ox", "oy"] and r["block"]["size"] == "3x2"
    assert "interface" in r["block"] and "one_off" not in r      # not declared yet
    iface = {"in": [{"item": "iron-plate", "at": [0.5, 1.5], "rate": 7.5}],
             "out": [{"item": "iron-plate", "at": [2.5, 1.5], "rate": 7.5}]}
    r = await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA, "interface": iface})
    assert r["version"] == 2 and r["block"] == {"origin": ["ox", "oy"], "size": "3x2"}

    r = await tools.call("script_save", {"name": "fixed", "code": FIXED})
    assert r["one_off"].startswith("no origin parameter (ox, oy): a one-off, not a block")
    r = await tools.call("script_save", {"name": "row", "code": ROW, "params_schema": ROW_SCHEMA})
    assert "no x origin" in r["one_off"]                         # y only
    r = await tools.call("script_save", {"name": "fixed", "code": FIXED, "kind": "one-off"})
    assert "one_off" not in r and "block" not in r

    listed = {s["name"]: s for s in (await tools.call("script_list", {"start": 1}))["scripts"]}
    assert listed["chests"] == {"name": "chests", "v": 2, "makes": ["iron-plate"],
                                "io": "in iron-plate@0.5,1.5 7.5/s; out iron-plate@2.5,1.5 7.5/s",
                                "size": "3x2", "origin": "ox,oy", "placed": 0}
    shown = await tools.call("script_show", {"name": "chests"})
    assert shown["signature"]["in"] == ["iron-plate@0.5,1.5 7.5/s"]
    assert listed["fixed"]["kind"] == "one-off" and "one_off" not in listed["fixed"]
    assert "no x origin" in listed["row"]["one_off"]


@pytest.mark.parametrize("args, says", [
    ({"interface": {"in": [{"item": "iron-plate"}]}}, "at must be"),
    ({"interface": {"inputs": []}}, "interface must be"),
    ({"kind": "oneoff"}, "kind must be"),
])
async def test_save_refuses_a_bad_interface_or_kind(tools, world_game, args, says):
    r = await tools.call("script_save", {"name": "b", "code": BLOCK, **args})
    assert r["status"] == "error" and r["reason"] == "bad_args" and says in r["detail"], r
    assert (await tools.call("script_list"))["count"] == 0


async def test_save_names_similar_scripts(tools, world_game):
    await tools.call("script_save", {"name": "chests_v1", "code": BLOCK,
                                     "params_schema": BLOCK_SCHEMA})
    r = await tools.call("script_save", {"name": "chests_v2", "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA})
    assert r["similar"] == ["chests_v1"] and "place a copy" in r["similar_ask"]


async def test_building_a_scripts_plan_counts_a_placement(tools, world_game, run):
    g = world_game
    await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                     "params_schema": BLOCK_SCHEMA})
    r = await tools.call("script_run", {"name": "chests", "save_as": "c1", "rates": True})
    assert r["status"] == "ok", r
    await tools.call("script_run", {"name": "chests", "params": {"ox": 10}, "save_as": "c2"})
    assert (await tools.call("script_list", {"start": 1}))["scripts"][0]["placed"] == 0  # saved, not built
    g.inventory = {"wooden-chest": 6, "transport-belt": 6}
    for plan in ("c1", "c1", "c2"):                                        # c1 again: no new copy
        r = await tools.call("build_plan", {"plan_name": plan, "why": "copies"})
        assert r["status"] in ("finished", "blocked"), r
    rec = S.ScriptStore(run.scripts_dir).load("chests")
    assert [p["plan"] for p in rec["placed"]] == ["c1", "c2"]
    assert (await tools.call("script_list", {"start": 1}))["scripts"][0]["placed"] == 2


async def test_script_list_probes_scripts_saved_before_probes(tools, world_game, run):
    store = S.ScriptStore(run.scripts_dir)
    store.save("old", FIXED)                                     # no probe on the record
    store.save("old_block", BLOCK, BLOCK_SCHEMA)
    listed = {s["name"]: s for s in (await tools.call("script_list", {"start": 1}))["scripts"]}
    assert "no origin parameter" in listed["old"]["one_off"]
    assert listed["old_block"]["origin"] == "ox,oy" and listed["old_block"]["size"] == "3x2"
    assert store.load("old")["probe"]["block"] is False


async def test_the_retrospective_asks_to_merge_duplicate_blocks(tools, world_game, monkeypatch):
    from autopilot import mistakes
    monkeypatch.setattr(mistakes, "RETRO_EVERY", 2)
    for name in ("chests_v1", "chests_v2"):
        await tools.call("script_save", {"name": name, "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA})
    await tools.call("script_save", {"name": "fixed", "code": FIXED})
    seen = []
    for _ in range(10):
        r = await tools.call("script_list")
        if "retrospective" in r:
            seen.append(r["retrospective"].get("blocks"))
    first = seen[0]
    assert first["duplicates"] == [["chests_v1", "chests_v2"]]
    assert first["one_offs"] == ["fixed"] and "Merge" in first["ask"]
    # unchanged, it comes back on the 3rd retrospective after it was shown
    assert [x is not None for x in seen[1:4]] == [False, False, True]


# ------------------------------------------------------------------ script_edit

async def test_script_edit_changes_a_few_lines_and_bumps_the_version(tools, world_game, run):
    iface = {"out": [{"item": "iron-plate", "at": [2.5, 1.5], "rate": 7.5}]}
    await tools.call("script_save", {"name": "chests", "code": BLOCK, "doc": "three chests",
                                     "params_schema": BLOCK_SCHEMA, "interface": iface})
    r = await tools.call("script_edit", {"name": "chests", "edits": [
        {"old": '"wooden-chest"', "new": '"iron-chest"'}]})
    assert r["status"] == "ok" and r["version"] == 2 and r["edits"] == 1, r
    assert r["block"]["origin"] == ["ox", "oy"]
    rec = S.ScriptStore(run.scripts_dir).load("chests")
    assert '"iron-chest"' in rec["code"] and rec["doc"] == "three chests"
    assert rec["interface"] == iface and rec["params_schema"] == BLOCK_SCHEMA
    assert [e["tool"] for e in _calls(run)][-1] == "script_edit"

    # as a new script: the old one stays
    r = await tools.call("script_edit", {"name": "chests", "save_as": "chests_fixed",
                                         "doc": "fixed", "edits": [
        {"old": 'params["ox"], params["oy"]', "new": "40, 7"}]})
    assert r["saved"] == "chests_fixed" and r["version"] == 1
    assert "hard-coded" in r["one_off"] or "don't move" in r["one_off"], r
    assert S.ScriptStore(run.scripts_dir).load("chests")["version"] == 2


@pytest.mark.parametrize("edits, says", [
    ([{"old": "nope", "new": "x"}], "occurs 0 times"),
    ([{"old": "+", "new": "-"}], "occurs"),                       # many times
    ([{"old": "params[\"n\"]", "new": "4"}, {"old": "nope", "new": ""}], "edits[1].old occurs 0"),
    ([{"old": "", "new": "x"}], "old not empty"),
    ([{"old": "a"}], "must be {old, new}"),
    ([], "a list of 1"),
    ([{"old": "def layout", "new": "def layout(:"}], "line"),     # the gate refuses it
])
async def test_script_edit_is_all_or_nothing(tools, world_game, run, edits, says):
    await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                     "params_schema": BLOCK_SCHEMA})
    r = await tools.call("script_edit", {"name": "chests", "edits": edits})
    assert r["status"] == "error" and r["reason"] == "bad_args" and says in r["detail"], r
    rec = S.ScriptStore(run.scripts_dir).load("chests")
    assert rec["code"] == BLOCK and rec["version"] == 1
    r = await tools.call("script_edit", {"name": "nope", "edits": [{"old": "a", "new": "b"}]})
    assert r["reason"] == "no_such_script"


# ------------------------------------------------------------------ the Components blueprint book

async def test_a_saved_block_goes_into_the_book_and_places_from_it(tools, world_game, run):
    g = world_game
    iface = {"out": [{"item": "iron-plate", "at": [2.5, 1.5], "rate": 7.5}]}
    r = await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA, "interface": iface})
    assert r["book"] == "chests v1", r
    bp = g.book["chests v1"]
    assert [(e["x"], e["y"]) for e in bp["entities"]] == [(0.5, 0.5), (1.5, 0.5), (2.5, 0.5)]
    assert len(bp["lines"]) == 1 and bp["icon"] == "iron-plate"
    assert "out iron-plate@2.5,1.5 7.5/s" in bp["description"] and "size 3x2" in bp["description"]
    r = await tools.call("script_edit", {"name": "chests", "edits": [
        {"old": '"wooden-chest"', "new": '"iron-chest"'}]})
    assert r["book"] == "chests v2" and set(g.book) == {"chests v1", "chests v2"}
    # a one-off is not a block: no blueprint
    r = await tools.call("script_save", {"name": "fixed", "code": FIXED})
    assert "book" not in r and set(g.book) == {"chests v1", "chests v2"}

    r = await tools.call("place_block", {"name": "chests", "x": 100, "y": 50, "why": "copy"})
    assert r["status"] == "finished", r
    assert g.acts[-1] == ("blueprint_place", {"label": "chests v2", "x": 100, "y": 50})
    ghosts = sorted(e["position"]["x"] for e in g.entities if e["type"] == "entity-ghost")
    assert ghosts == [100.5, 101.5, 102.5]
    r = await tools.call("place_block", {"name": "chests", "x": 0, "y": 0, "version": 1,
                                         "why": "old one"})
    assert g.acts[-1][1]["label"] == "chests v1"
    listed = (await tools.call("script_list", {"start": 1}))["scripts"]
    assert {s["name"]: s["placed"] for s in listed}["chests"] == 2

    r = await tools.call("script_delete", {"name": "chests"})
    assert sorted(r["book_removed"]) == ["chests v1", "chests v2"] and g.book == {}
    r = await tools.call("place_block", {"name": "chests", "x": 0, "y": 0, "why": "gone"})
    assert r["reason"] == "no_such_script"


async def test_a_book_that_cannot_be_written_leaves_the_save(tools, world_game, run):
    world_game.set_outcome("blueprint_store", "blocked", "inventory_full", 0)
    r = await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                         "params_schema": BLOCK_SCHEMA})
    assert r["status"] == "ok" and "inventory_full" in r["book_error"], r
    assert "book" not in S.ScriptStore(run.scripts_dir).load("chests")


# ------------------------------------------------------------------ lists at scale

async def test_lists_filter_by_prefix_near_and_surface(tools, world_game, run):
    store = P.PlanStore(run.plans_dir)
    for i, (x, y) in enumerate([(0, 0), (100, 0), (0, 100)]):
        store.save(f"smelt-{i}", {"plan": {"entities": []}, "summary": {
            "bbox": {"x1": x, "y1": y, "x2": x + 4, "y2": y + 6}}, "saved_tick": i})
    store.save("mall", {"plan": {"entities": []}, "surface": "vulcanus",
                        "summary": {"bbox": {"x1": 0, "y1": 0, "x2": 2, "y2": 2}}})
    r = await tools.call("plan_list")
    assert r["families"] == {"smelt": 3, "mall": 1} and r["recent"][0]["name"] == "smelt-2"
    r = await tools.call("plan_list", {"prefix": "smelt"})
    assert [p["name"] for p in r["plans"]] == ["smelt-0", "smelt-1", "smelt-2"]
    assert r["plans"][1] == {"name": "smelt-1", "size": "4x6", "at": "100,0"}
    r = await tools.call("plan_list", {"near": {"x": 104, "y": 3, "r": 5}})
    assert [p["name"] for p in r["plans"]] == ["smelt-1"]
    r = await tools.call("plan_list", {"surface": "vulcanus"})
    assert r["plans"] == [{"name": "mall", "size": "2x2", "at": "0,0", "surface": "vulcanus"}]
    r = await tools.call("plan_list", {"near": {"x": 1}})
    assert r["reason"] == "bad_args"

    await tools.call("script_save", {"name": "chests", "code": BLOCK,
                                     "params_schema": BLOCK_SCHEMA})
    await tools.call("place_block", {"name": "chests", "x": 50, "y": 50, "why": "copy"})
    r = await tools.call("script_list", {"near": {"x": 52, "y": 50, "r": 4}})
    assert [s["name"] for s in r["scripts"]] == ["chests"]
    r = await tools.call("script_list", {"near": {"x": 0, "y": 0, "r": 4}})
    assert r["scripts"] == [] and r["count"] == 0
    assert S.ScriptStore(run.scripts_dir).load("chests")["surface"] == "nauvis"
    assert P.PlanStore(run.plans_dir).load("smelt-0").get("surface") is None   # older record
    r = await tools.call("plan_save", {"name": "new", "plan": {"entities": [
        {"name": "wooden-chest", "x": 0.5, "y": 0.5}]}})
    assert P.PlanStore(run.plans_dir).load("new")["surface"] == "nauvis"


async def test_a_summary_stays_small_at_a_thousand_plans(tools, world_game, run):
    store = P.PlanStore(run.plans_dir)
    for i in range(1000):
        store.save(f"f{i % 40}-{i}", {"plan": {"entities": []}, "saved_tick": i, "summary": {
            "bbox": {"x1": i, "y1": 0, "x2": i + 3, "y2": 3}}})
    r = await tools.call("plan_list")
    assert r["count"] == 1000 and len(r["families"]) == 20 and r["families_more"] == 20
    assert _size(r) < 1500, _size(r)
