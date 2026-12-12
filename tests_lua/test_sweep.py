"""sweep.lua and the watchers on it: every entity visited with no cap, thresholds that hold across
a sweep longer than the threshold, builds and removals followed, a bounded cost per tick."""
from test_machines import down, machine
from test_watch import events, settle, start


def chunks(rt, n):
    """The surface reports a row of n chunks (the cursor then walks chunk by chunk)."""
    for i in range(n):
        rt.world.chunks[i + 1] = rt.lua.table_from({"x": i, "y": 0})


def test_no_cap_every_machine_of_a_big_factory_is_seen(rt):
    start(rt)
    chunks(rt, 40)
    n = 7000                                    # more than the old 6000 cap
    for i in range(n):
        machine(rt, 20000 + i, "stone-furnace", "furnace", 1 + (i % 1200) + 0.5, 3 + (i // 1200))
    out = []
    for _ in range(40):
        settle(rt, 600)
        out += events(rt, "machines_down")
    assert out, "no machines_down"
    assert max(e["count"] for e in out) == n
    assert out[0]["sweep_s"] > 0


def test_a_sweep_hands_out_a_bounded_number_of_entities_per_tick(rt):
    start(rt)
    chunks(rt, 10)
    for i in range(500):
        machine(rt, 30000 + i, "stone-furnace", "furnace", 4 + (i % 300), 5)
    seen = rt.lua.eval("""function(surface)
      local sweep = require("scripts.sweep")
      local st, d = {}, {}
      local cur = sweep.cursor(d, st, surface, 0)
      local worst, total, ticks = 0, 0, 0
      local find = function(a) return surface.find_entities_filtered{type = "furnace", area = a} end
      while true do
        local b, done = sweep.next(st, surface, cur, find, 60, ticks)
        worst, total, ticks = math.max(worst, #b), total + #b, ticks + 1
        if done then break end
      end
      return {worst = worst, total = total, ticks = ticks}
    end""")(rt.world.surface)
    assert seen["worst"] <= 60 and seen["total"] == 500 and seen["ticks"] >= 9


def test_thresholds_use_each_machines_first_seen_tick_across_a_long_sweep(rt):
    start(rt)
    chunks(rt, 4)
    rt.lua.execute("local m = require('scripts.machines'); m.PER_TICK = 1; m.STALL_TICKS = 150; "
                   "m.CHECK_TICKS = 1; m.REMIND_TICKS = 100000")
    for i in range(400):                         # a sweep of 400+ ticks, nearly thrice the threshold
        machine(rt, 40000 + i, "stone-furnace", "furnace", 1 + (i % 120) + 0.5, 3 + (i // 120))
    settle(rt, 500)                              # one sweep ends: all first seen, none old enough
    assert events(rt, "machines_down") == []
    for i in range(100):                         # built (and down) in the middle of the next sweep
        machine(rt, 41000 + i, "stone-furnace", "furnace", 1 + (i % 120) + 0.5, 20 + i // 120)
    counts = []
    for _ in range(30):
        settle(rt, 100)
        counts += [e["count"] for e in events(rt, "machines_down")]
    assert counts and counts[0] in (400, 500)    # (500 once the late ones are old enough: no earlier)
    settle(rt, 700)
    since = rt.lua.eval("function() local m = {} for n, u in pairs(storage.watch.machines.units) do "
                        "if n >= 41000 then m[#m + 1] = u.since end end return m end")()
    assert len(since) == 100 and min(since.values()) >= 6500
    ticks = rt.lua.eval("function() return storage.watch.machines.sweep_ticks end")()
    assert ticks >= 390


def test_builds_and_removals_are_followed_between_sweeps(rt):
    start(rt)
    chunks(rt, 3)
    a = machine(rt, 50001, "stone-furnace", "furnace", 10, 10)
    assert len(down(rt, 3)) == 1
    machine(rt, 50002, "stone-furnace", "furnace", 50, 10)      # built later
    ev = down(rt, 3)
    assert ev and ev[-1]["count"] == 2
    rt.lua.eval("function(e) e.valid = false end")(a)           # mined or destroyed
    down(rt, 3)
    n = rt.lua.eval("function() local c = 0 for _ in pairs(storage.watch.machines.units) do "
                    "c = c + 1 end return c end")()
    assert n == 1


def test_cursors_are_kept_per_surface(rt):
    start(rt)
    out = rt.lua.eval("""function()
      local sweep = require("scripts.sweep")
      local st, d = {}, {}
      local empty = function() return function() return nil end end
      local s1, s2 = {index = 1, get_chunks = empty}, {index = 2, get_chunks = empty}
      local c1 = sweep.cursor(d, st, s1, 0)
      local c2 = sweep.cursor(d, st, s2, 0)
      return {same = c1 == c2, a1 = sweep.active(st, s1), a2 = sweep.active(st, s2)}
    end""")()
    assert not out["same"] and out["a1"] and out["a2"]
