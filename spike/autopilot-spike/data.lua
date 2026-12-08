-- Custom inputs linked to the player's real game controls. They fire whenever the
-- player presses the key (they do not replace the control's normal behaviour).
local links = {
  {"spike-move-up", "move-up"},
  {"spike-move-down", "move-down"},
  {"spike-move-left", "move-left"},
  {"spike-move-right", "move-right"},
  {"spike-build", "build"},
  {"spike-mine", "mine"},
  {"spike-shoot", "shoot-enemy"},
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
