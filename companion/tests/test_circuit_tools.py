"""wire / set_circuit / set_combinator / circuit: the schemas, the argument checks (a bad call never
reaches the game) and the args that go to the game."""
import pytest

from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS

NEW = ("wire", "set_circuit", "set_combinator")
COND = {"signal": "iron-plate", "comparator": "<", "constant": 50}


async def test_schemas_and_groups(tools):
    assert all(t in ACTION_TOOLS for t in NEW) and "circuit" in OBSERVATION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    assert {"from", "to", "color", "why"} <= set(listed["wire"].input_schema["required"])
    assert "from" in listed["wire"].input_schema["properties"]
    assert set(listed["circuit"].input_schema["required"]) == {"unit_number"}
    assert "enable_condition" in listed["set_circuit"].input_schema["properties"]


@pytest.mark.parametrize("tool,args", [
    ("wire", {"from": 1, "to": 2, "color": "red"}),                             # no why
    ("wire", {"from": 1, "to": 2, "color": "blue", "why": "w"}),
    ("wire", {"from": 1, "to": 0, "color": "red", "why": "w"}),
    ("wire", {"from": 1, "to": 2, "color": "red", "to_side": "left", "why": "w"}),
    ("wire", {"from": 1, "to": 2, "color": "red", "connect": "yes", "why": "w"}),
    ("set_circuit", {"unit_number": 5, "why": "w"}),                           # nothing to set
    ("set_circuit", {"unit_number": 5, "enable_condition": {"signal": "iron-plate",
                                                           "comparator": "~", "constant": 1},
                     "why": "w"}),
    ("set_circuit", {"unit_number": 5, "enable_condition": {"signal": "iron-plate",
                                                           "comparator": "<"}, "why": "w"}),
    ("set_circuit", {"unit_number": 5, "enable_condition": {**COND, "second_signal": "signal-A"},
                     "why": "w"}),
    ("set_circuit", {"unit_number": 5, "enable_condition": {**COND, "signal": "Iron Plate"},
                     "why": "w"}),
    ("set_circuit", {"unit_number": 5, "hand_mode": "slow", "why": "w"}),
    ("set_circuit", {"unit_number": 5, "read_contents": "yes", "why": "w"}),
    ("set_combinator", {"unit_number": 5, "why": "w"}),
    ("set_combinator", {"unit_number": 5, "signals": [{"signal": "signal-A"}], "why": "w"}),
    ("set_combinator", {"unit_number": 5, "op": "**", "why": "w"}),
    ("set_combinator", {"unit_number": 5, "conditions": [], "outputs": [{"signal": "x"}],
                        "why": "w"}),
    ("set_combinator", {"unit_number": 5, "conditions": [COND], "outputs": [
        {"signal": "signal-A", "count": "all"}], "why": "w"}),
    ("circuit", {}),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_args_go_to_the_game(tools, fake_game):
    for k in NEW:
        fake_game.set_outcome(k, "finished", None, ticks=0)
    calls = [
        ("wire", {"from": 1, "to": 2, "color": "red", "why": "w"}),
        ("wire", {"from": 1, "to": 3, "color": "green", "connect": False, "from_side": "output",
                  "why": "w"}),
        ("set_circuit", {"unit_number": 5, "enable_condition": COND, "read_hand": True,
                         "hand_mode": "pulse", "why": "w"}),
        ("set_circuit", {"unit_number": 5, "enable_condition": False, "why": "w"}),
        ("set_combinator", {"unit_number": 6, "first": "signal-A", "op": "+", "second": 2,
                            "output": {"name": "signal-B", "type": "virtual"}, "why": "w"}),
        ("set_combinator", {"unit_number": 7, "conditions": [COND],
                            "outputs": [{"signal": "signal-everything"},
                                        {"signal": "signal-A", "count": 3}], "why": "w"}),
    ]
    for tool, args in calls:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", r
    assert fake_game.acts == [
        ("wire", {"from": 1, "to": 2, "color": "red"}),
        ("wire", {"from": 1, "to": 3, "color": "green", "connect": False,
                  "from_side": "output"}),
        ("set_circuit", {"unit_number": 5, "enable_condition": COND, "read_hand": True,
                         "hand_mode": "pulse"}),
        ("set_circuit", {"unit_number": 5, "enable_condition": False}),
        ("set_combinator", {"unit_number": 6, "first": "signal-A", "op": "+", "second": 2,
                            "output": {"name": "signal-B", "type": "virtual"}}),
        ("set_combinator", {"unit_number": 7, "conditions": [COND], "outputs": [
            {"signal": "signal-everything"}, {"signal": "signal-A", "count": 3}]}),
    ]


async def test_circuit_read_asks_the_game(tools, fake_game, run):
    fake_game.circuit_reply = {"entity": {"name": "lamp", "unit_number": 9}, "control": {},
                               "wires": {}, "networks": {"circuit_red": {
                                   "network_id": 1, "signals": {}}}}
    r = await tools.call("circuit", {"unit_number": 9})
    assert fake_game.circuit_calls == [{"unit_number": 9}]
    assert r["wires"] == [] and r["networks"]["circuit_red"]["signals"] == []
