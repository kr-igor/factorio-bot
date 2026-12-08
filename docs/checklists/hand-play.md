# Hand play — checks on the player's client

Run by the controller through screen control (`ingame/desktop.py`: real clicks, keys, drags and
screenshots) on the player's own Mac client, Factorio 2.1.25, hosted test game on seed 98765
(Starting area 300%; not public, Steam or LAN), mods: built-ins + claude-autopilot +
autopilot-devtools.

## Honesty-module task: GUI (mod 0.2.0), 2026-12-08

Factorio restarted so 0.2.0 loaded; the test game's autosave (made with 0.1.0) was loaded.

| Check | Result |
|---|---|
| Old save loads, no errors; no old top-left button or frame | **Pass** |
| New window at the left edge, ~¼ down, clear of the FPS counter | **Pass** (FPS counter on) |
| Autopilot button opens / closes the panel (state line, objective box, Take over) | **Pass**, also while the game is paused |
| Drag by the "Claude Autopilot" title; stays after the panel is closed and reopened | **Pass** |
| Visible in map view | **Pass** |
| Real run ("Walk 5 tiles north, then finish.", ended `claude_finished`): box empty and editable afterwards, "Last objective: …" label shown | **Pass** |
| Label tooltip: full text + `(ended: claude_finished)`; box tooltip: "Last objective: …" | **Pass** |
| New objective typed into the box does not append to the old one | **Pass** |
| Label disappears on Take over | **Pass** (state `requested`) |
| Take back button in `requested` → `take_back`, unpaused; no companion → idle after 300 ticks (`take_back_no_companion`) | **Pass** |
| Long objective wraps / is cut in the label | Not checked (unit-tested only) |

Note: the Take over / Take back button moves up when the label disappears; nothing wrong, but a
fixed layout would make it easier to hit.

## Craft task, 2026-12-08

Factorio restarted to load the craft code; the controller acted as the companion over RCON
(`ap_start`, `ap_act craft`, `ap_status`) during a run started with the real Take over button.

| Check | Result |
|---|---|
| Craft more gears than the plates allow (the player's own queued iron chests had taken the plates) | **Pass**: `blocked` / `missing_ingredients`, `craftable` 3, `missing` iron-plate 14, nothing changed |
| 3 gears | **Pass**: finished in 94 ticks (3×31+1) |
| Player queued 15 iron chests (real right-clicks in the crafting menu) before Take over; then `craft` 10 gears | **Pass**: `queued_before` 15, the gears waited behind the player's chests; the player's GUI queue showed the chest entry, then the gear entry |
| Real W while the gears waited | **Pass**: `interrupted` / `take_back`, `cancelled` 10, plates back (120 before and after); the player's chests went on crafting (67 → 75 → 81) |
