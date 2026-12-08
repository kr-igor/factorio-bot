-- Custom inputs linked to the player's own movement, build, mine and shoot controls. They don't
-- replace the control (consuming = "none"); control.lua treats any of them, pressed by the run's
-- player while Claude is playing, as Take back. They fire while the game is paused (assumption
-- check, item 5), so the player can take back while Claude is thinking.
local links = {
  {"autopilot-move-up", "move-up"},
  {"autopilot-move-down", "move-down"},
  {"autopilot-move-left", "move-left"},
  {"autopilot-move-right", "move-right"},
  {"autopilot-build", "build"},
  {"autopilot-mine", "mine"},
  {"autopilot-shoot", "shoot-enemy"},
}

local inputs = {}
for _, l in ipairs(links) do
  inputs[#inputs + 1] = {
    type = "custom-input",
    name = l[1],
    key_sequence = "",
    linked_game_control = l[2],
    consuming = "none",
  }
end
data:extend(inputs)
