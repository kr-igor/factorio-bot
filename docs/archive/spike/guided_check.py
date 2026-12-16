#!/usr/bin/env python3
"""Guided run of spike/CHECKLIST.md.

Runs every probe command itself, waits where needed, summarises what the replies show, and
asks you only for what it can't see (what happened on screen, key presses). Everything -
raw replies, automatic summaries and your notes - is saved to spike/results/.

Usage (from the repo root, with the game hosted and the spike mod enabled):
    python3 spike/guided_check.py            all items
    python3 spike/guided_check.py 3 4        only items 3 and 4

At any prompt: Enter continues, "s" skips the current item, "q" saves and quits.
Stdlib only, Python 3.9+.
"""
import datetime
import importlib.util
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("spike_probe", os.path.join(HERE, "probe.py"))
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

HOST, PORT, PASSWORD, TIMEOUT = probe.load_settings()
STAMP = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
OUT_DIR = os.path.join(HERE, "results")
OUT_JSON = os.path.join(OUT_DIR, "checklist-%s.json" % STAMP)
OUT_MD = os.path.join(OUT_DIR, "checklist-%s.md" % STAMP)

record = {"started": STAMP, "items": {}}
current = None


class Skip(Exception):
    pass


class Quit(Exception):
    pass


def save():
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_JSON, "w") as f:
        json.dump(record, f, indent=2)
    lines = ["# Assumption check results (%s)" % STAMP, ""]
    for key, item in record["items"].items():
        lines.append("## %s" % key)
        for s in item.get("summary", []):
            lines.append("- auto: %s" % s)
        for q, a in item.get("notes", []):
            lines.append("- %s **%s**" % (q, a or "(no answer)"))
        lines.append("")
    with open(OUT_MD, "w") as f:
        f.write("\n".join(lines))


def item_rec():
    return record["items"].setdefault(current, {"calls": [], "summary": [], "notes": []})


def say(text=""):
    print(text)


def pause(msg="Press Enter to continue"):
    ans = input("\n>> %s (s = skip item, q = quit): " % msg).strip().lower()
    if ans == "s":
        raise Skip()
    if ans == "q":
        raise Quit()


def ask(question):
    ans = input("\n?? %s\n   > " % question).strip()
    if ans.lower() == "q":
        raise Quit()
    item_rec()["notes"].append((question, ans))
    save()
    return ans


def note(text):
    print("   -> " + text)
    item_rec()["summary"].append(text)
    save()


def rcon(cmd, args=None, show=True):
    line = "/" + cmd + ("" if args is None else " " + json.dumps(args))
    t0 = time.time()
    try:
        raw = probe.run(line, HOST, PORT, PASSWORD, TIMEOUT)
        err = None
    except probe.ProbeError as e:
        raw, err = None, str(e)
    dt = round(time.time() - t0, 2)
    try:
        reply = json.loads(raw) if raw else None
    except ValueError:
        reply = None
    item_rec()["calls"].append({"cmd": line, "seconds": dt, "error": err, "raw": raw})
    save()
    if err:
        print("   !! %s failed: %s" % (cmd, err))
        return None
    if show:
        short = raw if len(raw) < 300 else raw[:300] + " ..."
        print("   %s (%.2fs): %s" % (cmd, dt, short))
    if dt >= 5:
        note("%s took %.1fs - slow reply" % (cmd, dt))
    return reply


def wait(seconds):
    print("   (waiting %ss)" % seconds)
    time.sleep(seconds)


def entries(log_reply, kind):
    if not log_reply:
        return []
    log = log_reply.get("log") or []
    if isinstance(log, dict):  # empty Lua table may serialise as {}
        log = list(log.values())
    return [e for e in log if isinstance(e, dict) and e.get("kind") == kind]


def walk_summary(label, log_reply):
    pos = entries(log_reply, "pos")
    ends = entries(log_reply, "task_end")
    if not pos:
        note("%s: no pos entries" % label)
        return
    x0, y0 = pos[0]["pos"]["x"], pos[0]["pos"]["y"]
    x1, y1 = pos[-1]["pos"]["x"], pos[-1]["pos"]["y"]
    walking = sum(1 for e in pos if e.get("walking"))
    moved = sum(1 for a, b in zip(pos, pos[1:]) if a["pos"] != b["pos"])
    note("%s: %d ticks logged, walking=true in %d, position changed on %d ticks, "
         "dx=%.2f dy=%.2f, end=%s" % (label, len(pos), walking, moved, x1 - x0, y1 - y0,
                                      ends[-1].get("reason") if ends else "none"))


def mine_summary(label, log_reply):
    pos = entries(log_reply, "pos")
    if not pos:
        note("%s: no pos entries" % label)
        return
    mining = sum(1 for e in pos if e.get("mining"))
    prog = [e.get("mining_progress") or 0 for e in pos]
    fell = next((i for i, e in enumerate(pos) if e.get("target_valid") is False), None)
    wood = [e.get("wood") for e in pos if e.get("wood") is not None]
    selected = sorted({e.get("selected") for e in pos if e.get("selected")})
    note("%s: %d ticks, mining=true in %d, max progress %.2f, tree fell %s, wood %s -> %s, "
         "selected=%s" % (label, len(pos), mining, max(prog),
                          ("after %d ticks" % fell) if fell is not None else "no",
                          wood[0] if wood else "?", wood[-1] if wood else "?", selected or "none"))


def ensure_running():
    r = rcon("spike_unpause", show=False)
    if r is None:
        raise Quit()


# ---------------------------------------------------------------------------

def item1():
    say("RCON while paused. The game will be paused for 5 seconds. Switch to the game now and,")
    say("once it pauses, try to walk with WASD: the character should not move, and nothing")
    say("(trees, smoke, water) should animate. The pause starts 3 seconds after you press Enter.")
    pause()
    wait(3)
    rcon("spike_pause")
    a = rcon("spike_tick")
    wait(5)
    b = rcon("spike_tick")
    rcon("spike_unpause")
    wait(1)
    c = rcon("spike_tick")
    if a and b and c:
        note("paused ticks %s and %s (same: %s), paused flag %s/%s; after unpause tick %s "
             "(advanced: %s)" % (a.get("tick"), b.get("tick"), a.get("tick") == b.get("tick"),
                                 a.get("tick_paused"), b.get("tick_paused"), c.get("tick"),
                                 c.get("tick", 0) > b.get("tick", 0)))
    ask("During the 5-second pause: did the game freeze, could you walk, did it show any pause indicator? Did it resume after?")


def item2():
    say("Walking state. Stand on open ground with room to the north, hands off keyboard and mouse.")
    pause("Ready, hands off")
    rcon("spike_log", show=False)
    say("(a) walking state set once")
    rcon("spike_walk", {"dir": "north", "ticks": 120})
    wait(3)
    walk_summary("(a) set once", rcon("spike_log", show=False))
    say("(b) walking state re-asserted every tick")
    rcon("spike_walk_hold", {"dir": "north", "ticks": 120})
    wait(3)
    walk_summary("(b) hold", rcon("spike_log", show=False))
    say("\n(c) Now start HOLDING the D key in the game and keep holding it.")
    say("    Factorio needs focus for the key, so: click the game window, hold D,")
    say("    and the command fires 5 seconds after you press Enter here.")
    pause("Press Enter, then switch to the game and hold D")
    wait(5)
    rcon("spike_walk_hold", {"dir": "north", "ticks": 120})
    wait(3)
    walk_summary("(c) hold while D held", rcon("spike_log", show=False))
    ask("(c) Which way did the character go while you held D: north (mod wins), east (key wins), or mixed?")
    ans = input("\n?? Run optional (d): same as (a)/(b) on the character entity? [y/N] ").strip().lower()
    if ans == "y":
        pause("Hands off again")
        rcon("spike_walk", {"dir": "north", "ticks": 120, "on": "character"})
        wait(3)
        walk_summary("(d) set once on character", rcon("spike_log", show=False))
        rcon("spike_walk_hold", {"dir": "north", "ticks": 120, "on": "character"})
        wait(3)
        walk_summary("(d) hold on character", rcon("spike_log", show=False))


def reachable_trees():
    w = rcon("spike_where")
    trees = (w or {}).get("trees") or []
    if isinstance(trees, dict):
        trees = list(trees.values())
    return [t for t in trees if t.get("can_reach")], w


def item3():
    say("Mining state. Stand next to a few trees. Hands off; don't point the mouse at a tree.")
    while True:
        pause("Ready, next to trees, hands off")
        trees, _ = reachable_trees()
        if len(trees) >= 2:
            break
        say("Fewer than 2 trees in reach. Walk closer to some trees and try again.")
    rcon("spike_log", show=False)
    t1, t2 = trees[0]["position"], trees[1]["position"]
    say("(a) mining state set once, tree at %s" % t1)
    rcon("spike_mine", {"x": t1["x"], "y": t1["y"], "ticks": 120})
    wait(3)
    mine_summary("(a) set once", rcon("spike_log", show=False))
    say("(b) mining state re-asserted every tick, tree at %s" % t2)
    rcon("spike_mine_hold", {"x": t2["x"], "y": t2["y"], "ticks": 120})
    wait(3)
    mine_summary("(b) hold", rcon("spike_log", show=False))
    ask("Did the second tree fall at roughly normal hand-mining speed (about a second)? Did the first survive?")
    ans = input("\n?? Run optional (c): hold without selecting the tree, and hold on the character? [y/N] ").strip().lower()
    if ans == "y":
        trees, _ = reachable_trees()
        if len(trees) >= 2:
            t = trees[0]["position"]
            rcon("spike_mine_hold", {"x": t["x"], "y": t["y"], "ticks": 120, "select": False})
            wait(3)
            mine_summary("(c) hold, select=false", rcon("spike_log", show=False))
            t = trees[1]["position"]
            rcon("spike_mine_hold", {"x": t["x"], "y": t["y"], "ticks": 120, "on": "character"})
            wait(3)
            mine_summary("(c) hold on character", rcon("spike_log", show=False))
        else:
            note("(c) skipped: fewer than 2 trees in reach")


def item4():
    say("Build from cursor. You need at least 2 wooden chests in your main inventory")
    say("(craft them from wood: 2 wood each). Ground 5 and 30 tiles EAST of you must be clear.")
    while True:
        pause("Ready, standing still with chests")
        w = rcon("spike_where")
        if w and w.get("wooden_chest", 0) >= 2:
            break
        say("Fewer than 2 wooden chests in inventory. Craft some and try again.")
    x, y = w["pos"]["x"], w["pos"]["y"]
    note("build_distance=%s, chests before=%s" % (w.get("build_distance"), w.get("wooden_chest")))
    for dist in (5, 30):
        r = rcon("spike_build", {"item": "wooden-chest", "x": round(x + dist, 1), "y": round(y, 1)})
        if r:
            note("%d tiles: can_place=%s can_build_from_cursor=%s build_ok=%s error=%s "
                 "entity_there=%s consumed=%s cursor_after_clear=%s" % (
                     dist, r.get("can_place_entity"), r.get("can_build_from_cursor"),
                     r.get("build_call_ok"), r.get("build_error"), r.get("entity_at_position"),
                     r.get("consumed"), (r.get("after_clear") or {}).get("cursor")))
    ask("Did exactly one chest appear, 5 tiles east, and none at 30?")


def input_summary(label, log_reply):
    seen = [(e.get("input"), e.get("tick")) for e in entries(log_reply, "input")]
    names = sorted({n for n, _ in seen})
    ticks = sorted({t for _, t in seen})
    want = {"spike-move-up", "spike-move-left", "spike-move-down", "spike-move-right",
            "spike-build", "spike-mine", "spike-shoot"}
    note("%s: %d input events, seen %s, missing %s, distinct ticks %d" % (
        label, len(seen), names or "none", sorted(want - set(names)) or "none", len(ticks)))


def item5():
    say("Linked custom inputs. Have a wooden chest in your hand ready for the build click.")
    pause()
    rcon("spike_log", show=False)
    say("\nNow in the game, once each, slowly:")
    say("  W, A, S, D;  left-click empty ground with a chest in hand;  right-click a tree;")
    say("  the Shoot enemy key (Space by default).")
    pause("Done pressing all of them")
    input_summary("running", rcon("spike_log", show=False))
    rcon("spike_pause")
    say("\nThe game is now PAUSED. In the game: press W, then left-click, then right-click.")
    pause("Done pressing them while paused")
    input_summary("paused", rcon("spike_log", show=False))
    rcon("spike_unpause")


def item6():
    say("Chat guard. In the game, open the console (` or ~ key) and type:  /spike_chat_guard")
    pause("Done typing it")
    ask("What did chat print? (expect player_index 1, player_index_is_nil false). "
        "Did it warn about achievements or ask to confirm?")
    r = rcon("spike_chat_guard")
    if r:
        note("probe: player_index=%s player_index_is_nil=%s" % (r.get("player_index"),
                                                                r.get("player_index_is_nil")))


def item7():
    say("Commands issued while paused. Hands off; room to the north.")
    pause("Ready, hands off")
    p = rcon("spike_pause")
    rcon("spike_log", show=False)
    h = rcon("spike_walk_hold", {"dir": "north", "ticks": 60})
    wait(3)
    first = rcon("spike_log", show=False)
    t = rcon("spike_tick")
    rcon("spike_unpause")
    wait(3)
    second = rcon("spike_log", show=False)
    note("while paused: walk reply tick_paused=%s, %d pos entries, %d task_start; tick at pause %s, "
         "tick later %s" % ((h or {}).get("tick_paused"), len(entries(first, "pos")),
                            len(entries(first, "task_start")), (p or {}).get("tick"),
                            (t or {}).get("tick")))
    walk_summary("after unpause", second)


ITEMS = [
    ("1. RCON while paused", item1),
    ("2. Walking state against the attached player", item2),
    ("3. Mining state", item3),
    ("4. Build from cursor enforces reach and consumes the item", item4),
    ("5. Linked custom inputs fire", item5),
    ("6. Chat guard", item6),
    ("7. Commands issued while paused do not advance the game", item7),
]


def main(argv):
    global current
    chosen = {int(a) for a in argv[1:] if a.isdigit()}
    say("Guided assumption check. Results: %s" % OUT_MD)
    say("Connecting to %s:%d ..." % (HOST, PORT))
    current = "0. Connection"
    r = rcon("spike_tick")
    if r is None:
        say("\nCan't reach the game. Is a game hosted (Multiplayer -> Host new game) with the "
            "spike mod enabled? See spike/CHECKLIST.md setup.")
        save()
        return 2
    try:
        for i, (title, fn) in enumerate(ITEMS, 1):
            if chosen and i not in chosen:
                continue
            current = title
            say("\n" + "=" * 70 + "\n" + title + "\n" + "=" * 70)
            try:
                ensure_running()
                fn()
            except Skip:
                note("skipped")
            ask("Anything else you noticed for this item? (Enter for nothing)")
    except (Quit, KeyboardInterrupt, EOFError):
        say("\nStopping.")
        try:
            rcon("spike_stop", show=False)
            rcon("spike_unpause", show=False)
        except Exception:
            pass
    save()
    say("\nSaved:\n  %s\n  %s\nTell Claude it's done." % (OUT_MD, OUT_JSON))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
