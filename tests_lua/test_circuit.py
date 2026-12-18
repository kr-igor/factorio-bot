"""actions/circuit.lua (wire, set_circuit, set_combinator) and its read (ap_circuit) against the
fake world: a wire is drawn by hand between two buildings within reach and within the wires' own
reach, a setting is a click in the building's window, all instant and refused with nothing
changed. The fake entities get the 2.1.25 API shapes: wire connectors with connect_to /
can_wire_reach, control behaviours with the property names of the runtime docs."""
import pytest

from conftest import RT

RTS = []
SETUP = r"""
defines.wire_connector_id = {circuit_red = 1, circuit_green = 2, combinator_input_red = 3,
  combinator_input_green = 4, combinator_output_red = 5, combinator_output_green = 6}
defines.wire_origin = {player = 0, radars = 1, script = 2}
defines.control_behavior = {
  inserter = {hand_read_mode = {hold = 0, pulse = 1}},
  transport_belt = {content_read_mode = {pulse = 0, hold = 1, entire_belt_hold = 2}},
  mining_drill = {resource_read_mode = {this_miner = 0, entire_patch = 1}}}
local item = prototypes.item
for _, n in ipairs({"iron-plate", "copper-plate"}) do
  item[n] = item[n] or {name = n, stack_size = 100, type = "item"}
end
prototypes.virtual_signal = {["signal-A"] = {name = "signal-A"}, ["signal-B"] = {name = "signal-B"},
                             ["signal-everything"] = {name = "signal-everything"}}
prototypes.fluid = {["light-oil"] = {name = "light-oil"}}

function fc_linked(a, ai, b, bi)
  local ca, cb = a.connectors[ai], b.connectors[bi]
  return ca ~= nil and cb ~= nil and ca.links[cb] == true
end

function fake_circuit(e, kind, opts)
  opts = opts or {}
  e.wire_reach = opts.wire_reach or 9
  e.connectors = {}
  e.signals = {}
  e.get_wire_connector = function(id)
    local c = e.connectors[id]
    if c == nil then
      c = {owner = e, wire_connector_id = id, links = {}}
      c.connections = {}
      c.can_wire_reach = function(o)
        local dx, dy = e.position.x - o.owner.position.x, e.position.y - o.owner.position.y
        return math.sqrt(dx * dx + dy * dy) <= math.min(e.wire_reach, o.owner.wire_reach)
      end
      c.is_connected_to = function(o) return c.links[o] == true end
      c.connect_to = function(o, reach_check, origin)
        if reach_check and not c.can_wire_reach(o) then return false end
        if opts.refuse then return false end
        c.links[o], o.links[c] = true, true
        c.connections[#c.connections + 1] = {target = o}
        o.connections[#o.connections + 1] = {target = c}
        return true
      end
      c.disconnect_from = function(o)
        c.links[o], o.links[c] = nil, nil
        c.connections = {}
        o.connections = {}
        for k in pairs(c.links) do c.connections[#c.connections + 1] = {target = k} end
      end
      e.connectors[id] = c
    end
    return c
  end
  e.get_circuit_network = function(id)
    if e.signals[id] then return {network_id = 7, signals = e.signals[id]} end
  end
  local cb
  if kind == "inserter" then
    cb = {circuit_condition = {first_signal = nil, comparator = "<", constant = 0},
          circuit_enable_disable = false, circuit_read_hand_contents = false,
          circuit_hand_read_mode = 0, circuit_set_filters = false,
          connect_to_logistic_network = false, logistic_condition = {comparator = "<", constant = 0}}
  elseif kind == "belt" then
    cb = {circuit_condition = {comparator = "<", constant = 0}, circuit_enable_disable = false,
          read_contents = false, read_contents_mode = 0, connect_to_logistic_network = false}
  elseif kind == "lamp" then
    cb = {circuit_condition = {comparator = "<", constant = 0}, circuit_enable_disable = true}
  elseif kind == "constant" then
    local slots = {}
    local sec = {}
    sec.clear_slot = function(i) slots[i] = nil end
    sec.set_slot = function(i, f) slots[i] = f end
    setmetatable(sec, {__index = function(t, k)
      if k == "filters" then
        local out = {}
        for i = 1, 100 do if slots[i] then out[#out + 1] = slots[i] end end
        return out
      elseif k == "filters_count" then
        local n = 0
        for i = 1, 100 do if slots[i] then n = i end end
        return n
      end
    end})
    cb = {enabled = true, sections_count = 0, sections = {}}
    cb.add_section = function() cb.sections_count = 1 cb.sections[1] = sec return sec end
    cb.get_section = function(i) return cb.sections[i] end
  elseif kind == "arith" then
    cb = {parameters = {}}
  elseif kind == "decider" then
    cb = {parameters = {conditions = {}, outputs = {}}}
  end
  e.control = cb
  e.get_control_behavior = function() return e.control end
  e.get_or_create_control_behavior = function() return e.control end
end
"""


@pytest.fixture
def np():
    rt = RT(devtools=True, attach=False)
    res = rt.m.fake.interfaces["claude-autopilot-test"].take_over(0, "circuit", rt.character)
    rt.invoke("ap_start", {"run_id": res.run_id})
    rt.lua.execute(SETUP)
    RTS.append(rt)
    return rt


def ent(rt, name, type_, unit, kind, x=3, y=0, **opts):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, unit_number=unit, half=0.5)
    rt.lua.execute("return fake_circuit")(e, kind, rt.lua.table_from(opts))
    return e


def run(rt, kind, cid="c1", **args):
    tick = rt.game.tick
    r = rt.act(cid, kind, args)
    if r.get("ok") is False:
        return r
    s = rt.status(cid)
    assert s["status"] != "running" and rt.game.tick == tick  # instant
    return s


def blocked(s, reason):
    assert s["status"] == "blocked" and s["reason"] == reason, s
    return s["report"]


def bad(r):
    assert r["ok"] is False and r["error"] == "bad_args", r
    return r["detail"]


def linked(a, b, a_id=1, b_id=1):
    return RTS[-1].lua.execute("return fc_linked")(a, a_id, b, b_id) is True


# ------------------------------------------------------------------ wire

def test_wire_connects_and_disconnects_within_reach(np):
    chest = ent(np, "wooden-chest", "container", 10, "chest", x=2)
    ins = ent(np, "inserter", "inserter", 11, "inserter", x=4)
    s = run(np, "wire", **{"from": 10, "to": 11, "color": "red"})
    assert s["status"] == "finished" and s["report"]["connected"] is True, s
    assert linked(chest, ins)
    s = run(np, "wire", cid="c2", **{"from": 10, "to": 11, "color": "red", "connect": False})
    assert s["status"] == "finished" and s["report"]["connected"] is False
    assert not linked(chest, ins)


def test_wire_green_uses_the_green_connector(np):
    a = ent(np, "wooden-chest", "container", 10, "chest", x=2)
    b = ent(np, "inserter", "inserter", 11, "inserter", x=4)
    run(np, "wire", **{"from": 10, "to": 11, "color": "green"})
    assert linked(a, b, 2, 2) and not linked(a, b, 1, 1)


def test_wire_again_changes_nothing(np):
    ent(np, "wooden-chest", "container", 10, "chest", x=2)
    ent(np, "inserter", "inserter", 11, "inserter", x=4)
    run(np, "wire", **{"from": 10, "to": 11, "color": "red"})
    s = run(np, "wire", cid="c2", **{"from": 10, "to": 11, "color": "red"})
    assert s["status"] == "finished" and s["report"]["changed"] is False


def test_wire_cut_of_a_missing_wire_is_blocked(np):
    ent(np, "wooden-chest", "container", 10, "chest", x=2)
    ent(np, "inserter", "inserter", 11, "inserter", x=4)
    blocked(run(np, "wire", **{"from": 10, "to": 11, "color": "red", "connect": False}),
            "not_connected")


def test_wire_remote_only_where_charted(np):
    a = ent(np, "wooden-chest", "container", 10, "chest", x=38)
    b = ent(np, "inserter", "inserter", 11, "inserter", x=40)
    np.world.uncharted["1,0"] = True
    blocked(run(np, "wire", **{"from": 10, "to": 11, "color": "red"}), "uncharted")
    assert not linked(a, b)
    np.world.uncharted["1,0"] = None
    s = run(np, "wire", cid="c2", **{"from": 10, "to": 11, "color": "red"})
    assert s["status"] == "finished" and s["report"]["remote"] is True
    assert linked(a, b)


def test_wire_beyond_the_wires_reach_is_refused(np):
    a = ent(np, "wooden-chest", "container", 10, "chest", x=2, wire_reach=3)
    b = ent(np, "inserter", "inserter", 11, "inserter", x=9, wire_reach=3)
    blocked(run(np, "wire", **{"from": 10, "to": 11, "color": "red"}), "wire_too_far")
    assert not linked(a, b)


def test_wire_refusals(np):
    ent(np, "wooden-chest", "container", 10, "chest", x=2)
    ent(np, "decider-combinator", "decider-combinator", 12, "decider", x=-2)
    assert "red or green" in bad(run(np, "wire", **{"from": 10, "to": 10, "color": "blue"}))
    assert "two different" in bad(run(np, "wire", cid="a", **{"from": 10, "to": 10,
                                                              "color": "red"}))
    bad(run(np, "wire", cid="b", **{"from": 10, "to": 999, "color": "red"}))
    assert "input or output" in bad(run(np, "wire", cid="c", **{"from": 10, "to": 12,
                                                                "color": "red"}))
    assert "for combinators" in bad(run(np, "wire", cid="d", **{
        "from": 10, "to": 12, "color": "red", "from_side": "input", "to_side": "input"}))


def test_wire_to_a_combinator_side(np):
    chest = ent(np, "wooden-chest", "container", 10, "chest", x=2)
    dec = ent(np, "decider-combinator", "decider-combinator", 12, "decider", x=-2)
    s = run(np, "wire", **{"from": 10, "to": 12, "color": "red", "to_side": "input"})
    assert s["status"] == "finished", s
    assert linked(chest, dec, 1, 3)
    run(np, "wire", cid="c2", **{"from": 12, "to": 10, "color": "green", "from_side": "output"})
    assert linked(chest, dec, 2, 6)


# ------------------------------------------------------------------ set_circuit

COND = {"signal": "iron-plate", "comparator": "<", "constant": 50}


def test_inserter_enable_condition(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    s = run(np, "set_circuit", unit_number=11, enable_condition=COND)
    assert s["status"] == "finished", s
    cond = e.control.circuit_condition
    assert cond.first_signal.name == "iron-plate" and cond.first_signal.type == "item"
    assert cond.comparator == "<" and cond.constant == 50
    assert e.control.circuit_enable_disable is True
    ctl = s["report"]["circuit"]["control"]
    assert ctl["enable_condition"]["signal"] == {"name": "iron-plate", "type": "item"}
    assert ctl["enable_condition"]["constant"] == 50


def test_condition_with_a_second_signal_and_unicode_comparator(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    run(np, "set_circuit", unit_number=11, enable_condition={
        "signal": "iron-plate", "comparator": ">=", "second_signal": "signal-A"})
    c = e.control.circuit_condition
    assert c.comparator == "≥" and c.second_signal.name == "signal-A"
    assert c.second_signal.type == "virtual"


def test_fluid_signal_is_found_by_name(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    run(np, "set_circuit", unit_number=11, enable_condition={
        "signal": "light-oil", "comparator": ">", "constant": 20000})
    assert e.control.circuit_condition.first_signal.type == "fluid"


def test_enable_condition_false_turns_control_off(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    run(np, "set_circuit", unit_number=11, enable_condition=COND)
    run(np, "set_circuit", cid="c2", unit_number=11, enable_condition=False)
    assert e.control.circuit_enable_disable is False


def test_inserter_flags_and_modes(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    s = run(np, "set_circuit", unit_number=11, read_hand=True, hand_mode="pulse",
            set_filters=True)
    assert s["status"] == "finished", s
    assert e.control.circuit_read_hand_contents is True and e.control.circuit_set_filters is True
    assert e.control.circuit_hand_read_mode == 1
    assert s["report"]["circuit"]["control"]["circuit_hand_read_mode"] == "pulse"


def test_belt_reads_contents(np):
    e = ent(np, "transport-belt", "transport-belt", 13, "belt")
    run(np, "set_circuit", unit_number=13, read_contents=True, read_mode="hold",
        enable_condition={"signal": "signal-A", "comparator": "=", "constant": 1})
    assert e.control.read_contents is True and e.control.read_contents_mode == 1


def test_logistic_condition(np):
    e = ent(np, "inserter", "inserter", 11, "inserter")
    run(np, "set_circuit", unit_number=11, connect_to_logistic_network=True,
        logistic_condition=COND)
    assert e.control.connect_to_logistic_network is True
    assert e.control.logistic_condition.constant == 50


def test_set_circuit_refusals(np):
    ent(np, "inserter", "inserter", 11, "inserter")
    ent(np, "lamp", "lamp", 14, "lamp", y=2)
    ent(np, "arithmetic-combinator", "arithmetic-combinator", 15, "arith", y=-2)
    assert "not a signal" in bad(run(np, "set_circuit", unit_number=11, enable_condition={
        "signal": "no-such", "comparator": "<", "constant": 1}))
    assert "comparator" in bad(run(np, "set_circuit", cid="a", unit_number=11, enable_condition={
        "signal": "iron-plate", "comparator": "~", "constant": 1}))
    assert "constant or second_signal" in bad(run(np, "set_circuit", cid="b", unit_number=11,
                                                  enable_condition={"signal": "iron-plate",
                                                                    "comparator": "<"}))
    assert "no circuit setting" in bad(run(np, "set_circuit", cid="c", unit_number=14,
                                           read_hand=True))
    assert "set_combinator" in bad(run(np, "set_circuit", cid="d", unit_number=15,
                                       read_contents=True))
    bad(run(np, "set_circuit", cid="e", unit_number=11))


def test_set_circuit_remote_only_where_charted(np):
    e = ent(np, "inserter", "inserter", 11, "inserter", x=40)
    np.world.uncharted["1,0"] = True
    blocked(run(np, "set_circuit", unit_number=11, enable_condition=COND), "uncharted")
    assert e.control.circuit_enable_disable is False
    np.world.uncharted["1,0"] = None
    s = run(np, "set_circuit", cid="c2", unit_number=11, enable_condition=COND)
    assert s["status"] == "finished" and s["report"]["remote"] is True
    assert e.control.circuit_enable_disable is True


# ------------------------------------------------------------------ set_combinator

def test_constant_combinator_signals(np):
    e = ent(np, "constant-combinator", "constant-combinator", 20, "constant")
    s = run(np, "set_combinator", unit_number=20, signals=[
        {"signal": "signal-A", "count": 5}, {"signal": "iron-plate", "count": -3}])
    assert s["status"] == "finished", s
    sigs = s["report"]["circuit"]["control"]["signals"]
    assert {(x["signal"], x["count"]) for x in sigs} == {("signal-A", 5), ("iron-plate", -3)}
    run(np, "set_combinator", cid="c2", unit_number=20, signals=[], enabled=False)
    assert e.control.enabled is False
    assert s["report"]["circuit"]["control"]["signals"] is not None


def test_arithmetic_combinator(np):
    e = ent(np, "arithmetic-combinator", "arithmetic-combinator", 21, "arith")
    s = run(np, "set_combinator", unit_number=21, first="iron-plate", op="*", second=2,
            output="signal-A")
    assert s["status"] == "finished", s
    p = e.control.parameters
    assert p.first_signal.name == "iron-plate" and p.second_constant == 2
    assert p.operation == "*" and p.output_signal.name == "signal-A"
    assert s["report"]["circuit"]["control"]["parameters"]["second"] == 2


def test_decider_combinator(np):
    e = ent(np, "decider-combinator", "decider-combinator", 22, "decider")
    s = run(np, "set_combinator", unit_number=22,
            conditions=[{"signal": "iron-plate", "comparator": "<", "constant": 100}],
            outputs=[{"signal": "signal-A"}, {"signal": "signal-B", "count": 7}])
    assert s["status"] == "finished", s
    p = e.control.parameters
    assert p.conditions[1].first_signal.name == "iron-plate" and p.conditions[1].constant == 100
    assert p.outputs[1].copy_count_from_input is True
    assert p.outputs[2].copy_count_from_input is False and p.outputs[2].constant == 7
    view = s["report"]["circuit"]["control"]["parameters"]
    assert view["outputs"][0]["count"] == "input" and view["outputs"][1]["count"] == 7


def test_set_combinator_refusals(np):
    ent(np, "decider-combinator", "decider-combinator", 22, "decider")
    ent(np, "inserter", "inserter", 11, "inserter", y=2)
    assert "not a constant" in bad(run(np, "set_combinator", unit_number=11, signals=[]))
    ent(np, "arithmetic-combinator", "arithmetic-combinator", 23, "arith", y=-2)
    assert "op must" in bad(run(np, "set_combinator", cid="a", unit_number=23, op="x"))
    bad(run(np, "set_combinator", cid="b", unit_number=22, conditions=[], outputs=[]))
    assert "not a signal" in bad(run(np, "set_combinator", cid="c", unit_number=22,
        conditions=[{"signal": "nope", "comparator": "<", "constant": 1}],
        outputs=[{"signal": "signal-A"}]))


# ------------------------------------------------------------------ circuit read

def test_read_shows_wires_and_signals(np):
    chest = ent(np, "wooden-chest", "container", 10, "chest", x=2)
    ins = ent(np, "inserter", "inserter", 11, "inserter", x=4)
    run(np, "wire", **{"from": 10, "to": 11, "color": "red"})
    np.lua.execute("return function(e) e.signals[1] = {{signal = {type = 'item', "
                   "name = 'iron-plate'}, count = 42}} end")(chest)
    out = np.m.to_py(np.lua.execute(
        "return function(e) return require('scripts.actions.circuit').read(e) end")(chest))
    assert out["wires"][0]["connector"] == "circuit_red"
    assert out["wires"][0]["to"][0]["unit_number"] == 11
    sig = out["networks"]["circuit_red"]["signals"]
    assert dict(sig[0]) == {"signal": "iron-plate", "type": "item",
                                                 "count": 42}
