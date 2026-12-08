"""Screen control of the player's own Factorio client (macOS) for player-attached checks.

Used by the controller (never by the mod or the companion) to run checks that need a real player:
screenshots of the game window, mouse moves and clicks, key presses and typed text. It refuses to
do anything unless a Factorio window is found, and refuses clicks outside the window's content
area (the title bar is ~28 points tall and is never clicked).

Needs, for the terminal app running it, macOS Screen Recording (screenshots) and Accessibility
(events) permissions. Python standard library only; events go through CoreGraphics via ctypes.

    python3 ingame/desktop.py win                    # Factorio window: {x, y, w, h} in points
    python3 ingame/desktop.py focus                  # bring it to front (restores a minimized one)
    python3 ingame/desktop.py shot NAME [maxdim]     # PNG of the window content -> prints JSON
    python3 ingame/desktop.py to-screen IMG_X IMG_Y  # map a pixel of the last shot to screen points
    python3 ingame/desktop.py move X Y               # screen points
    python3 ingame/desktop.py click X Y [right]      # moves, waits 0.3 s, then clicks
    python3 ingame/desktop.py key NAME [hold_s]      # w a s d e t m q r space enter esc grave tab backspace
    python3 ingame/desktop.py type "text"

Coordinates: screen points, origin top-left of the main display (what AppleScript window bounds
use). Screenshots are in pixels of the scaled image; `to_screen` converts back (see there).

Notes learned driving the game:
- The first click after the mouse moves to a new spot may only hover (Factorio updates its
  selection on the move): move, wait ~0.3 s, then click. `click` does this.
- Don't click the title bar (~28 points); `click` refuses points above the content area.
- A minimized window comes back by setting AXMinimized to false; `focus` does this.
- Only the main display is captured; keep the game window there.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

TITLE_BAR_PT = 28
PROCESS = "factorio"
SHOTS = Path(os.environ.get("AUTOPILOT_SHOTS_DIR",
                            Path.home() / ".local/share/claude-autopilot/desktop-shots"))
LAST_SHOT = SHOTS / "last-shot.json"

KEYS = {"a": 0, "s": 1, "d": 2, "q": 12, "w": 13, "e": 14, "r": 15, "t": 17, "m": 46,
        "space": 49, "enter": 36, "esc": 53, "grave": 50, "tab": 48, "backspace": 51}

# CGEventType
_MOVED, _LDOWN, _LUP, _RDOWN, _RUP = 5, 1, 2, 3, 4
_HID_TAP = 0


class DesktopError(Exception):
    pass


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_cg = None
_cf = None


def _lib():
    """CoreGraphics / CoreFoundation, loaded on first use (so importing this module is harmless)."""
    global _cg, _cf
    if _cg is None:
        cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
        cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _CGPoint,
                                               ctypes.c_uint32]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                                       ctypes.c_wchar_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        _cg, _cf = cg, cf
    return _cg, _cf


def _post(ev) -> None:
    cg, cf = _lib()
    if not ev:
        raise DesktopError("CoreGraphics returned no event")
    cg.CGEventPost(_HID_TAP, ev)
    cf.CFRelease(ev)


def _osascript(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise DesktopError(f"osascript failed: {r.stderr.strip()}")
    return r.stdout.strip()


# -- the window --

def window() -> dict:
    """The Factorio window's bounds in screen points: {x, y, w, h} (title bar included).
    Raises DesktopError if Factorio is not running or has no window."""
    out = _osascript(
        'tell application "System Events"\n'
        f'  if not (exists process "{PROCESS}") then return "none"\n'
        f'  tell process "{PROCESS}"\n'
        '    if (count of windows) is 0 then return "none"\n'
        '    set p to position of front window\n'
        '    set s to size of front window\n'
        '    return (item 1 of p as text) & "," & (item 2 of p as text) & "," & '
        '(item 1 of s as text) & "," & (item 2 of s as text)\n'
        '  end tell\n'
        'end tell')
    if out == "none" or not out:
        raise DesktopError("no Factorio window")
    x, y, w, h = (float(v) for v in out.split(","))
    return {"x": x, "y": y, "w": w, "h": h}


def content() -> dict:
    """The window's content area (below the title bar), in screen points."""
    w = window()
    return {"x": w["x"], "y": w["y"] + TITLE_BAR_PT, "w": w["w"], "h": w["h"] - TITLE_BAR_PT}


def focus() -> dict:
    """Bring Factorio to the front, restoring the window if minimized. Returns window()."""
    window()  # refuse early if there is none
    _osascript(
        'tell application "System Events" to tell process "' + PROCESS + '"\n'
        '  try\n'
        '    if value of attribute "AXMinimized" of front window then '
        'set value of attribute "AXMinimized" of front window to false\n'
        '  end try\n'
        '  set frontmost to true\n'
        'end tell')
    time.sleep(0.4)
    return window()


def _frontmost() -> bool:
    out = _osascript('tell application "System Events" to get name of first process '
                     'whose frontmost is true')
    return out.lower() == PROCESS


def screen_scale() -> float:
    """Pixels per point of the main display: screencapture's pixel width / the desktop's width in
    points (Finder's bounds of the desktop window)."""
    width_pt = _desktop_width_pt()
    tmp = SHOTS / ".scale.png"
    SHOTS.mkdir(parents=True, exist_ok=True)
    subprocess.run(["screencapture", "-x", "-m", str(tmp)], check=True)
    width_px = _image_size(tmp)[0]
    tmp.unlink(missing_ok=True)
    return width_px / width_pt


def _desktop_width_pt() -> float:
    b = [float(v) for v in _osascript(
        'tell application "Finder" to get bounds of window of desktop').split(",")]
    return b[2] - b[0]


def _image_size(path: Path) -> tuple[int, int]:
    r = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                       capture_output=True, text=True, check=True)
    vals = {}
    for line in r.stdout.splitlines():
        line = line.strip()
        if line.startswith("pixelWidth:") or line.startswith("pixelHeight:"):
            k, v = line.split(":")
            vals[k] = int(v)
    return vals["pixelWidth"], vals["pixelHeight"]


# -- screenshots --

def shot(name: str, maxdim: int = 1000) -> dict:
    """Screenshot of the Factorio window's content area, scaled so its longer side is `maxdim`
    pixels. Returns {path, img_w, img_h, content} and records it for to_screen()."""
    c = content()
    SHOTS.mkdir(parents=True, exist_ok=True)
    full = SHOTS / f"{name}_full.png"
    out = SHOTS / f"{name}.png"
    subprocess.run(["screencapture", "-x", "-m", str(full)], check=True)
    full_w, _ = _image_size(full)
    scale = full_w / _desktop_width_pt()  # pixels per point
    # sips -c HEIGHT WIDTH --cropOffset Y X, all in pixels
    crop = [round(c["h"] * scale), round(c["w"] * scale), round(c["y"] * scale), round(c["x"] * scale)]
    subprocess.run(["sips", "-c", str(crop[0]), str(crop[1]), "--cropOffset", str(crop[2]),
                    str(crop[3]), str(full), "--out", str(out)], check=True, capture_output=True)
    subprocess.run(["sips", "-Z", str(maxdim), str(out)], check=True, capture_output=True)
    full.unlink(missing_ok=True)
    img_w, img_h = _image_size(out)
    info = {"path": str(out), "img_w": img_w, "img_h": img_h, "content": c, "scale": scale}
    LAST_SHOT.write_text(json.dumps(info))
    return info


def to_screen(img_x: float, img_y: float, info: dict | None = None) -> tuple[float, float]:
    """A pixel of a shot() image -> screen points.

        screen_x = content.x + img_x * content.w / img_w
        screen_y = content.y + img_y * content.h / img_h

    where content is the window's content area (below the title bar) at the time of the shot.
    Uses the last shot when `info` is not given. If the window moved since, take a new shot."""
    if info is None:
        if not LAST_SHOT.exists():
            raise DesktopError("no shot taken yet")
        info = json.loads(LAST_SHOT.read_text())
    c = info["content"]
    return (c["x"] + img_x * c["w"] / info["img_w"], c["y"] + img_y * c["h"] / info["img_h"])


# -- input events --

def _check_point(x: float, y: float) -> None:
    c = content()
    if not (c["x"] <= x < c["x"] + c["w"] and c["y"] <= y < c["y"] + c["h"]):
        raise DesktopError(f"({x}, {y}) is outside the Factorio window's content area {c}")


def _ensure_front() -> None:
    if not _frontmost():
        focus()
    if not _frontmost():
        raise DesktopError("Factorio is not the frontmost app")


def _mouse(kind: int, x: float, y: float, button: int = 0) -> None:
    cg, _ = _lib()
    _post(cg.CGEventCreateMouseEvent(None, kind, _CGPoint(x, y), button))


def move(x: float, y: float) -> None:
    _check_point(x, y)
    _ensure_front()
    _mouse(_MOVED, x, y)


def click(x: float, y: float, right: bool = False, settle_s: float = 0.3) -> None:
    """Move to (x, y), wait for the game to update its selection, then click."""
    _check_point(x, y)
    _ensure_front()
    _mouse(_MOVED, x, y)
    time.sleep(settle_s)
    down, up, button = (_RDOWN, _RUP, 1) if right else (_LDOWN, _LUP, 0)
    _mouse(down, x, y, button)
    time.sleep(0.08)
    _mouse(up, x, y, button)


def key(name: str, hold_s: float = 0.08) -> None:
    if name not in KEYS:
        raise DesktopError(f"unknown key {name!r}; known: {sorted(KEYS)}")
    _ensure_front()
    cg, _ = _lib()
    # One key-down held does not walk the character: the game needs repeated key-downs while
    # the key is held (as the OS's autorepeat sends), so repeat every 30 ms.
    end = time.time() + hold_s
    _post(cg.CGEventCreateKeyboardEvent(None, KEYS[name], True))
    while time.time() + 0.03 < end:
        time.sleep(0.03)
        _post(cg.CGEventCreateKeyboardEvent(None, KEYS[name], True))
    time.sleep(max(0.0, end - time.time()))
    _post(cg.CGEventCreateKeyboardEvent(None, KEYS[name], False))


def type_text(text: str) -> None:
    """Type text as unicode key events (layout-independent)."""
    _ensure_front()
    cg, _ = _lib()
    for ch in text:
        for down in (True, False):
            ev = cg.CGEventCreateKeyboardEvent(None, 0, down)
            cg.CGEventKeyboardSetUnicodeString(ev, 1, ch)
            _post(ev)
        time.sleep(0.03)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "win":
            print(json.dumps(window()))
        elif cmd == "focus":
            print(json.dumps(focus()))
        elif cmd == "shot":
            print(json.dumps(shot(args[0] if args else "shot", int(args[1]) if len(args) > 1 else 1000)))
        elif cmd == "to-screen":
            print(json.dumps(to_screen(float(args[0]), float(args[1]))))
        elif cmd == "move":
            move(float(args[0]), float(args[1]))
        elif cmd == "click":
            click(float(args[0]), float(args[1]), right=len(args) > 2 and args[2] == "right")
        elif cmd == "key":
            key(args[0], float(args[1]) if len(args) > 1 else 0.08)
        elif cmd == "type":
            type_text(args[0])
        else:
            print(__doc__)
            return 2
    except DesktopError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
