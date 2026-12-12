-- The circuit network, as a player does it: wires drawn by hand between two buildings within
-- reach, and the conditions set in a building's window. Instant, all at the command's start
-- (honesty.lua's audit list, item 26), no tick runs. Wires are free in 2.x (the red / green wire
-- items are spawnables in the cursor, never in an inventory), so nothing is taken.
--
--   wire {from, to, color, connect?, from_side?, to_side?}: draw (connect, default true) or cut
--     a red | green wire between the circuit connectors of two buildings. A combinator has an
--     input and an output connector: from_side / to_side = input | output are required for it.
--   set_circuit {unit_number, enable_condition?, logistic_condition?, ...}: the control
--     behaviour a window shows. enable_condition = {signal, comparator, constant | second_signal}
--     (false turns the circuit control off); logistic_condition likewise with
--     connect_to_logistic_network; booleans read_hand (inserter), set_filters, set_stack_size,
--     read_contents (belt, machine, chest), read_resources (drill), set_recipe,
--     read_ingredients, read_working, read_stopped_train, send_to_train, read_from_train,
--     read_trains_count, set_trains_limit, set_priority; enums hand_mode (hold | pulse),
--     read_mode (belt: pulse | hold | entire_belt_hold), resource_mode (drill: this_miner |
--     entire_patch). A signal is a name ("iron-plate", "crude-oil", "signal-A": the type is looked
--     up) or {name, type}. comparator: < > = <= >= != (also the unicode ones).
--   set_combinator {unit_number, ...}: constant combinator {signals = [{signal, count}], enabled?};
--     arithmetic {first, op, second, output} (first / second a signal or an integer; op + - * /
--     % ^ << >> AND OR XOR); decider {conditions = [{signal, comparator, constant | second_signal,
--     join?}], outputs = [{signal, count? = "input" | integer}]}.
--
-- Refused with nothing changed:
--   bad_args (error, no command): missing / bad arguments, no such entity, not your building,
--     a building without circuit connectors or without that setting, an unknown signal,
--     a bad comparator, the same building twice.
--   blocked / out_of_reach: either building farther than reach_distance (honesty.reach_entity).
--   blocked / wire_too_far: farther than the wires reach (the game's own can_wire_reach).
--   blocked / not_connected: cutting a wire that is not there. blocked / wire_refused: the game
--     refused the connection (too many wires on a connector, ...).
-- Reports: {entity, circuit = <what read() gives>, ticks = 0}; wire also {from, to, color,
-- connected}.
--
-- read(e): the hover of a player: {entity, control = {...settings}, wires = [{connector,
-- to = [{unit_number, name, connector}]}], networks = {<connector> = {network_id, signals =
-- [{signal, type, count}]}}, status?, disabled_by_control?}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")

local circuit = {}
local actions = {}

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local COMBINATORS = {["arithmetic-combinator"] = true, ["decider-combinator"] = true,
                     ["selector-combinator"] = true}
local COLORS = {red = true, green = true}
local COMPARATORS = {["<"] = "<", [">"] = ">", ["="] = "=", ["=="] = "=", ["<="] = "≤",
                     [">="] = "≥", ["!="] = "≠", ["≠"] = "≠", ["≤"] = "≤", ["≥"] = "≥"}
local OPS = {["+"] = "+", ["-"] = "-", ["*"] = "*", ["/"] = "/", ["%"] = "%", ["^"] = "^",
             ["<<"] = "<<", [">>"] = ">>", AND = "AND", OR = "OR", XOR = "XOR"}
local MAX_SIGNALS = 20
local MAX_CONDITIONS = 8
local MAX_READ_SIGNALS = 60
local INT_MAX = 2147483647

-- argument -> control behaviour property (the first the behaviour has)
local FLAGS = {
  read_hand = {"circuit_read_hand_contents"}, set_filters = {"circuit_set_filters"},
  set_stack_size = {"circuit_set_stack_size"},
  read_contents = {"read_contents", "circuit_read_contents"},
  read_resources = {"circuit_read_resources"}, set_recipe = {"circuit_set_recipe"},  -- audit: 26 (names)
  read_ingredients = {"circuit_read_ingredients"}, read_working = {"circuit_read_working"},
  read_stopped_train = {"read_stopped_train"}, send_to_train = {"send_to_train"},
  read_from_train = {"read_from_train"}, read_trains_count = {"read_trains_count"},
  set_trains_limit = {"set_trains_limit"}, set_priority = {"set_priority"},
  connect_to_logistic_network = {"connect_to_logistic_network"},
}
local ENUMS = {
  hand_mode = {prop = "circuit_hand_read_mode", values = {hold = true, pulse = true},
               define = function() return defines.control_behavior.inserter.hand_read_mode end},
  read_mode = {prop = "read_contents_mode",
               values = {pulse = true, hold = true, entire_belt_hold = true},
               define = function() return defines.control_behavior.transport_belt.content_read_mode end},
  resource_mode = {prop = "resource_read_mode", values = {this_miner = true, entire_patch = true},
                   define = function() return defines.control_behavior.mining_drill.resource_read_mode end},
}
local FLAG_ORDER = {"read_hand", "set_filters", "set_stack_size", "read_contents",
                    "read_resources", "set_recipe", "read_ingredients", "read_working",
                    "read_stopped_train", "send_to_train", "read_from_train", "read_trains_count",
                    "set_trains_limit", "set_priority", "connect_to_logistic_network"}
-- the properties read() reports, when the behaviour has them
local READ_PROPS = {"circuit_enable_disable", "connect_to_logistic_network", "circuit_read_hand_contents",
                    "circuit_set_filters", "circuit_set_stack_size", "read_contents",
                    "circuit_read_contents", "circuit_read_resources", "circuit_set_recipe",
                    "circuit_read_ingredients", "circuit_read_working", "read_stopped_train",
                    "send_to_train", "read_from_train", "read_trains_count", "set_trains_limit",
                    "set_priority", "enabled"}

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function bad(detail) return {error = "bad_args", detail = detail} end

local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

local function brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

local function is_int(v)
  return type(v) == "number" and v == math.floor(v) and v >= -INT_MAX - 1 and v <= INT_MAX
end

---------------------------------------------------------------------------- signals

-- A SignalID from a name or {name, type}; or nil and why.
local function signal(v, what)
  local name, typ
  if type(v) == "string" then
    name = v
  elseif type(v) == "table" then
    name, typ = v.name, v.type
  end
  if type(name) ~= "string" or name == "" then
    return nil, what .. " must be a signal name (\"iron-plate\", \"signal-A\") or {name, type}"
  end
  if typ ~= nil and typ ~= "item" and typ ~= "fluid" and typ ~= "virtual" then
    return nil, what .. ": type must be item, fluid or virtual, got " .. tostring(typ)
  end
  local function has(kind) return get(function() return prototypes[kind][name].name end) ~= nil end
  if typ == nil then
    if has("virtual_signal") then typ = "virtual"
    elseif has("item") then typ = "item"
    elseif has("fluid") then typ = "fluid"
    else return nil, what .. ": not a signal: " .. name end
  else
    local kind = typ == "virtual" and "virtual_signal" or typ
    if not has(kind) then return nil, what .. ": no " .. typ .. " signal " .. name end
  end
  return {type = typ, name = name}
end

local function comparator(v, what)
  local c = COMPARATORS[v]
  if c == nil then
    return nil, what .. " comparator must be one of < > = <= >= !=, got " .. tostring(v)
  end
  return c
end

-- {first_signal, comparator, constant | second_signal} from {signal, comparator, constant |
-- second_signal}; or nil and why.
local function condition(c, what)
  if type(c) ~= "table" then return nil, what .. " must be {signal, comparator, constant | second_signal}" end
  local first, why = signal(c.signal, what .. " signal")
  if first == nil then return nil, why end
  local cmp, cwhy = comparator(c.comparator, what)
  if cmp == nil then return nil, cwhy end
  local out = {first_signal = first, comparator = cmp}
  if c.second_signal ~= nil then
    if c.constant ~= nil then return nil, what .. ": give constant or second_signal, not both" end
    local second, swhy = signal(c.second_signal, what .. " second_signal")
    if second == nil then return nil, swhy end
    out.second_signal = second
  elseif c.constant ~= nil then
    if not is_int(c.constant) then return nil, what .. ": constant must be an integer" end
    out.constant = c.constant
  else
    return nil, what .. ": give constant or second_signal"
  end
  return out
end

---------------------------------------------------------------------------- reads

local function signal_view(s)
  if s == nil then return nil end
  local name = get(function() return s.name end)
  if name == nil then return nil end
  return {name = name, type = get(function() return s.type end) or "item"}
end

local function cond_view(c)
  if c == nil then return nil end
  local out = {signal = signal_view(c.first_signal), comparator = c.comparator,
               second_signal = signal_view(c.second_signal), constant = c.constant}
  if c.second_signal == nil then out.constant = c.constant or 0 end
  return out
end

local function connector_ids(e)
  local ids = {}
  local names = {"circuit_red", "circuit_green"}
  if e == nil or COMBINATORS[e.type] then
    names = {"circuit_red", "circuit_green", "combinator_input_red", "combinator_input_green",
             "combinator_output_red", "combinator_output_green"}
  end
  for _, k in ipairs(names) do
    local id = get(function() return defines.wire_connector_id[k] end)
    if id ~= nil then ids[#ids + 1] = {name = k, id = id} end
  end
  return ids
end

local function name_of_connector(id)
  for _, c in ipairs(connector_ids()) do
    if c.id == id then return c.name end
  end
  return tostring(id)
end

local function control_of(e, create)
  if create then return get(function() return e.get_or_create_control_behavior() end) end
  return get(function() return e.get_control_behavior() end)
end

local function sections_view(cb)
  local out = {}
  local n = get(function() return cb.sections_count end) or 0
  for i = 1, n do
    local sec = get(function() return cb.get_section(i) end)
    for _, f in pairs(sec and get(function() return sec.filters end) or {}) do
      local s = signal_view(f.value)
      if s then out[#out + 1] = {signal = s.name, type = s.type, count = f.min} end
    end
  end
  return out
end

local function params_view(e, cb)
  local p = get(function() return cb.parameters end)
  if p == nil then return nil end
  if e.type == "arithmetic-combinator" then
    return {first = signal_view(p.first_signal) or p.first_constant, op = p.operation,
            second = signal_view(p.second_signal) or p.second_constant,
            output = signal_view(p.output_signal)}
  elseif e.type == "decider-combinator" then
    local conds, outs = {}, {}
    for _, c in ipairs(p.conditions or {}) do
      local v = cond_view(c)
      v.join = c.compare_type
      conds[#conds + 1] = v
    end
    for _, o in ipairs(p.outputs or {}) do
      outs[#outs + 1] = {signal = signal_view(o.signal),
                         count = o.copy_count_from_input == false and (o.constant or 1) or "input"}
    end
    return {conditions = conds, outputs = outs}
  end
  return nil
end

local function control_view(e)
  local cb = control_of(e, false)
  if cb == nil then return nil end
  local out = {}
  local cc = get(function() return cb.circuit_condition end)
  if cc ~= nil and not COMBINATORS[e.type] then out.enable_condition = cond_view(cc) end
  local lc = get(function() return cb.logistic_condition end)
  if lc ~= nil then out.logistic_condition = cond_view(lc) end
  for _, p in ipairs(READ_PROPS) do
    local v = get(function() return cb[p] end)
    if type(v) == "boolean" then out[p] = v end
  end
  for _, en in pairs(ENUMS) do
    local v = get(function() return cb[en.prop] end)
    if v ~= nil then
      for name, d in pairs(en.define()) do
        if d == v then out[en.prop] = name end
      end
    end
  end
  if e.type == "constant-combinator" then out.signals = sections_view(cb) end
  out.parameters = params_view(e, cb)
  return out
end

function circuit.read(e)
  local out = {entity = brief(e), control = control_view(e)}
  local wires = {}
  for _, c in ipairs(connector_ids(e)) do
    local conn = get(function() return e.get_wire_connector(c.id, false) end)
    if conn ~= nil then
      local to = {}
      for _, w in pairs(get(function() return conn.connections end) or {}) do
        local t = get(function() return w.target end)
        local owner = t and get(function() return t.owner end)
        if owner ~= nil then
          to[#to + 1] = {unit_number = owner.unit_number, name = owner.name,
                         connector = name_of_connector(t.wire_connector_id)}
        end
      end
      if #to > 0 then wires[#wires + 1] = {connector = c.name, to = to} end
    end
  end
  out.wires = wires
  local nets = {}
  for _, c in ipairs(connector_ids(e)) do
    local net = get(function() return e.get_circuit_network(c.id) end)
    if net ~= nil then
      local list = {}
      local all = get(function() return net.signals end) or {}
      for i, s in ipairs(all) do
        if i > MAX_READ_SIGNALS then break end
        local sv = signal_view(s.signal)
        if sv then list[#list + 1] = {signal = sv.name, type = sv.type, count = s.count} end
      end
      nets[c.name] = {network_id = get(function() return net.network_id end), signals = list,
                      truncated = #all > MAX_READ_SIGNALS or nil}
    end
  end
  out.networks = nets
  local status = get(function() return e.status end)
  for k, n in pairs(defines.entity_status or {}) do
    if n == status then out.status = k end
  end
  if get(function() return e.disabled_by_control_behavior end) == true
     or out.status == "disabled_by_control_behavior" then
    out.disabled_by_control = true
  end
  return out
end

---------------------------------------------------------------------------- shared checks

local function find(ctx, unit_number, what)
  if unit_number == nil then return nil, bad(what .. " (a unit_number from scan or place) is required") end
  local e, why = targets.find(ctx, {unit_number = unit_number})
  if e == nil then return nil, bad(why) end
  if NOT_BUILDINGS[e.type] then return nil, bad(e.name .. " is not a building") end
  if e.force ~= ctx.character.force then return nil, bad(e.name .. " is not your building") end
  return e, nil
end

local function reach(ctx, e)
  local c = ctx.character
  local ok, d = honesty.reach_entity(c, e)
  if ok then return nil end
  return blocked("out_of_reach", string.format("%s is %s tiles away (to its edge); reach is %s: "
                 .. "walk closer", e.name, d and round(d) or "?", c.reach_distance),
                 {target = brief(e)})
end

local function finish(e, extra)
  local report = extra or {}
  report.entity = brief(e)
  report.circuit = circuit.read(e)
  report.ticks = 0
  return {status = "finished", report = report}
end

local function action(validate, apply)
  local a = {interrupt_on = {}}
  function a.start(ctx, args)
    local e, err = find(ctx, args.unit_number, "unit_number")
    if e == nil then return err end
    local plan, perr = validate(ctx, e, args)
    if plan == nil then return perr end
    local refused = reach(ctx, e)
    if refused then return refused end
    return apply(ctx, e, plan, args)
  end
  function a.report(ctx) return {} end
  function a.stop(ctx) end
  return a
end

---------------------------------------------------------------------------- wire

local function connector_for(e, color, side, what)
  local id_name
  if COMBINATORS[e.type] then
    if side ~= "input" and side ~= "output" then
      return nil, bad(what .. "_side must be input or output (" .. e.name .. " is a combinator)")
    end
    id_name = "combinator_" .. side .. "_" .. color
  else
    if side ~= nil then return nil, bad(what .. "_side is for combinators; " .. e.name .. " has one connector") end
    id_name = "circuit_" .. color
  end
  local id = get(function() return defines.wire_connector_id[id_name] end)
  local conn = id ~= nil and get(function() return e.get_wire_connector(id, true) end) or nil
  if conn == nil then return nil, bad(e.name .. " has no circuit connector") end
  return conn
end

local WIRE_ORIGIN = function() return defines.wire_origin.player end

local wire = {interrupt_on = {}}
function wire.start(ctx, args)
  if not COLORS[args.color] then return bad("color must be red or green, got " .. tostring(args.color)) end
  local connect = args.connect
  if connect == nil then connect = true end
  if type(connect) ~= "boolean" then return bad("connect must be true or false") end
  local a, aerr = find(ctx, args.from, "from")
  if a == nil then return aerr end
  local b, berr = find(ctx, args.to, "to")
  if b == nil then return berr end
  local ca, cerr = connector_for(a, args.color, args.from_side, "from")
  if ca == nil then return cerr end
  local cb, derr = connector_for(b, args.color, args.to_side, "to")
  if cb == nil then return derr end
  if a == b and ca == cb then return bad("a wire needs two different connectors") end
  local refused = reach(ctx, a) or reach(ctx, b)
  if refused then return refused end
  local origin = get(WIRE_ORIGIN)
  local report = {from = brief(a), to = brief(b), color = args.color}
  local linked = get(function() return ca.is_connected_to(cb, origin) end) == true
  if connect then
    if linked then
      report.connected = true
      report.changed = false
      return {status = "finished", report = {from = report.from, to = report.to, color = report.color,
              connected = true, changed = false, ticks = 0}}
    end
    if get(function() return ca.can_wire_reach(cb) end) == false then
      return blocked("wire_too_far", a.name .. " and " .. b.name .. " are too far apart for a wire: "
                     .. "put a pole between them", report)
    end
    local ok = get(function() return ca.connect_to(cb, true, origin) end)  -- audit: 26
    if not ok then
      return blocked("wire_refused", "the game refused the " .. args.color .. " wire between "
                     .. a.name .. " and " .. b.name, report)
    end
  else
    if not linked then
      return blocked("not_connected", "no " .. args.color .. " wire between " .. a.name .. " and "
                     .. b.name .. " to cut", report)
    end
    ca.disconnect_from(cb, origin)  -- audit: 26
  end
  report.connected = connect
  report.changed = true
  report.ticks = 0
  report.circuit = {from = circuit.read(a).wires, to = circuit.read(b).wires}
  return {status = "finished", report = report}
end
function wire.report(ctx) return {} end
function wire.stop(ctx) end
actions.wire = wire

---------------------------------------------------------------------------- set_circuit

actions.set_circuit = action(function(ctx, e, args)
  local plan = {}
  local given = false
  for _, k in ipairs({"enable_condition", "logistic_condition"}) do
    local v = args[k]
    if v ~= nil then
      given = true
      if v == false then
        if k == "logistic_condition" then return nil, bad("logistic_condition: false is not a setting") end
        plan[k] = false
      else
        local c, why = condition(v, k)
        if c == nil then return nil, bad(why) end
        plan[k] = c
      end
    end
  end
  for _, k in ipairs(FLAG_ORDER) do
    if args[k] ~= nil then
      given = true
      if type(args[k]) ~= "boolean" then return nil, bad(k .. " must be true or false") end
    end
  end
  for k, en in pairs(ENUMS) do
    if args[k] ~= nil then
      given = true
      if not en.values[args[k]] then
        return nil, bad(k .. " must be one of " .. (k == "hand_mode" and "hold, pulse"
                        or k == "read_mode" and "pulse, hold, entire_belt_hold"
                        or "this_miner, entire_patch") .. ", got " .. tostring(args[k]))
      end
    end
  end
  if not given then
    return nil, bad("give enable_condition and / or a setting (read_contents, read_hand, "
                    .. "set_filters, ...)")
  end
  if COMBINATORS[e.type] or e.type == "constant-combinator" then
    return nil, bad(e.name .. " is set with set_combinator")
  end
  local cb = control_of(e, true)
  if cb == nil then return nil, bad(e.name .. " has no circuit settings") end
  plan.cb = cb
  -- every setting asked for must exist on this building's behaviour
  plan.flags = {}
  for _, k in ipairs(FLAG_ORDER) do
    if args[k] ~= nil then
      local prop
      for _, p in ipairs(FLAGS[k]) do
        if get(function() return cb[p] end) ~= nil then prop = p break end
      end
      if prop == nil then return nil, bad(e.name .. " has no circuit setting " .. k) end
      plan.flags[#plan.flags + 1] = {prop = prop, value = args[k]}
    end
  end
  plan.enums = {}
  for k, en in pairs(ENUMS) do
    if args[k] ~= nil then
      if get(function() return cb[en.prop] end) == nil then
        return nil, bad(e.name .. " has no circuit setting " .. k)
      end
      plan.enums[#plan.enums + 1] = {prop = en.prop, value = en.define()[args[k]]}
    end
  end
  for _, k in ipairs({"enable_condition", "logistic_condition"}) do
    if plan[k] ~= nil and plan[k] ~= false then
      local prop = k == "enable_condition" and "circuit_condition" or "logistic_condition"
      if get(function() return cb[prop] end) == nil then
        return nil, bad(e.name .. " has no " .. k)
      end
    end
  end
  return plan
end, function(ctx, e, plan, args)
  local cb = plan.cb
  if plan.enable_condition == false then
    cb.circuit_enable_disable = false  -- audit: 26
  elseif plan.enable_condition ~= nil then
    cb.circuit_condition = plan.enable_condition  -- audit: 26
    if get(function() return cb.circuit_enable_disable end) ~= nil then
      cb.circuit_enable_disable = true  -- audit: 26
    end
  end
  if plan.logistic_condition ~= nil then
    cb.logistic_condition = plan.logistic_condition  -- audit: 26
  end
  for _, f in ipairs(plan.flags) do
    cb[f.prop] = f.value  -- audit: 26
  end
  for _, f in ipairs(plan.enums) do
    cb[f.prop] = f.value  -- audit: 26
  end
  return finish(e)
end)

---------------------------------------------------------------------------- set_combinator

local function operand(v, what)
  if type(v) == "number" then
    if not is_int(v) then return nil, nil, what .. " must be an integer or a signal" end
    return nil, v
  end
  local s, why = signal(v, what)
  if s == nil then return nil, nil, why end
  return s
end

actions.set_combinator = action(function(ctx, e, args)
  if e.type == "constant-combinator" then
    local list = args.signals
    if list == nil and args.enabled == nil then
      return nil, bad("give signals ([{signal, count}], [] clears) and / or enabled")
    end
    local out = nil
    if list ~= nil then
      if type(list) ~= "table" or #list > MAX_SIGNALS then
        return nil, bad("signals must be a list of at most " .. MAX_SIGNALS .. " {signal, count}")
      end
      out = {}
      local seen = {}
      for _, s in ipairs(list) do
        if type(s) ~= "table" then return nil, bad("each signal is {signal, count}") end
        local sig, why = signal(s.signal, "a signal")
        if sig == nil then return nil, bad(why) end
        if not is_int(s.count) then return nil, bad("count of " .. sig.name .. " must be an integer") end
        if seen[sig.type .. sig.name] then return nil, bad("duplicate signal " .. sig.name) end
        seen[sig.type .. sig.name] = true
        out[#out + 1] = {value = {name = sig.name, type = sig.type, quality = "normal",
                                  comparator = "="}, min = s.count}
      end
    end
    if args.enabled ~= nil and type(args.enabled) ~= "boolean" then
      return nil, bad("enabled must be true or false")
    end
    local cb = control_of(e, true)
    if cb == nil then return nil, bad(e.name .. " has no circuit settings") end
    return {kind = "constant", list = out, cb = cb}
  elseif e.type == "arithmetic-combinator" then
    local op = OPS[args.op]
    if op == nil then return nil, bad("op must be one of + - * / % ^ << >> AND OR XOR") end
    local p = {operation = op}
    local fs, fc, why = operand(args.first, "first")
    if fs == nil and fc == nil then return nil, bad(why) end
    local ss, sc, why2 = operand(args.second, "second")
    if ss == nil and sc == nil then return nil, bad(why2) end
    p.first_signal, p.first_constant, p.second_signal, p.second_constant = fs, fc, ss, sc
    local out, why3 = signal(args.output, "output")
    if out == nil then return nil, bad(why3) end
    p.output_signal = out
    local cb = control_of(e, true)
    if cb == nil then return nil, bad(e.name .. " has no circuit settings") end
    return {kind = "arithmetic", params = p, cb = cb}
  elseif e.type == "decider-combinator" then
    local conds, outs = args.conditions, args.outputs
    if type(conds) ~= "table" or #conds == 0 or #conds > MAX_CONDITIONS then
      return nil, bad("conditions must be a list of 1 to " .. MAX_CONDITIONS
                      .. " {signal, comparator, constant | second_signal}")
    end
    if type(outs) ~= "table" or #outs == 0 or #outs > MAX_CONDITIONS then
      return nil, bad("outputs must be a list of 1 to " .. MAX_CONDITIONS .. " {signal, count?}")
    end
    local pc, po = {}, {}
    for i, c in ipairs(conds) do
      local v, why = condition(c, "condition " .. i)
      if v == nil then return nil, bad(why) end
      if c.join ~= nil and c.join ~= "and" and c.join ~= "or" then
        return nil, bad("join must be and or or")
      end
      v.compare_type = i > 1 and (c.join or "and") or nil
      pc[#pc + 1] = v
    end
    for i, o in ipairs(outs) do
      if type(o) ~= "table" then return nil, bad("each output is {signal, count?}") end
      local sig, why = signal(o.signal, "output " .. i .. " signal")
      if sig == nil then return nil, bad(why) end
      local entry = {signal = sig}
      if o.count == nil or o.count == "input" then
        entry.copy_count_from_input = true
      elseif is_int(o.count) then
        entry.copy_count_from_input = false
        entry.constant = o.count
      else
        return nil, bad("output count must be \"input\" or an integer")
      end
      po[#po + 1] = entry
    end
    local cb = control_of(e, true)
    if cb == nil then return nil, bad(e.name .. " has no circuit settings") end
    return {kind = "decider", params = {conditions = pc, outputs = po}, cb = cb}
  end
  return nil, bad(e.name .. " is not a constant, arithmetic or decider combinator")
end, function(ctx, e, plan, args)
  local cb = plan.cb
  if plan.kind == "constant" then
    if plan.list ~= nil then
      local sec = get(function() return cb.get_section(1) end)
      if sec == nil then sec = cb.add_section() end  -- audit: 26
      local n = math.max(get(function() return sec.filters_count end) or 0, #plan.list)
      for i = 1, n do
        sec.clear_slot(i)  -- audit: 26
      end
      for i, f in ipairs(plan.list) do
        sec.set_slot(i, f)  -- audit: 26
      end
    end
    if args.enabled ~= nil then cb.enabled = args.enabled end  -- audit: 26
  else
    cb.parameters = plan.params  -- audit: 26
  end
  return finish(e)
end)

circuit.actions = actions
return circuit
