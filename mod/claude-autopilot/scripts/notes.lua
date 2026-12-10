-- The player's notes for Claude: a rule (a constraint Claude must follow in this game) or a lesson
-- (a fact about this game), typed into the window's "Add for Claude" box (gui.lua). Mod storage
-- only (storage.notes); read by no observation or action (honesty.lua's audit list, item R).
--
-- A note is {id, player (the player's name), player_index, kind = "rule" | "lesson", text (at
-- most MAX_TEXT characters), tick, seen}. ap_poll hands the unseen ones to the companion
-- (`notes`) and takes back the ids it has written down (`ack_notes`), which marks them seen.
-- Only gui.lua's buttons create notes (and the devtools' test interface, to simulate them).

local notes = {}

notes.MAX_TEXT = 300
notes.MAX_PENDING = 20   -- unseen notes kept; a further one is refused until the companion reads
notes.KEEP_SEEN = 10     -- seen notes kept (the window shows the latest one's state)

local function data()
  local d = storage.notes
  if d == nil then
    d = {next_id = 1, list = {}}
    storage.notes = d
  end
  return d
end

-- Add a note. Returns the note, or nil and a reason ("bad_kind", "blank", "too_long", "full").
function notes.add(player, kind, text)
  if kind ~= "rule" and kind ~= "lesson" then return nil, "bad_kind" end
  text = (type(text) == "string" and text or ""):gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")
  if text == "" then return nil, "blank" end
  if #text > notes.MAX_TEXT then return nil, "too_long" end
  local d = data()
  local pending = 0
  for _, n in ipairs(d.list) do
    if not n.seen then pending = pending + 1 end
  end
  if pending >= notes.MAX_PENDING then return nil, "full" end
  local n = {id = d.next_id, player = player.name, player_index = player.index, kind = kind,
             text = text, tick = game.tick, seen = false}
  d.next_id = d.next_id + 1
  d.list[#d.list + 1] = n
  return n
end

-- The unseen notes, oldest first, as plain data for ap_poll.
function notes.pending()
  local out = {}
  for _, n in ipairs(data().list) do
    if not n.seen then
      out[#out + 1] = {id = n.id, player = n.player, kind = n.kind, text = n.text, tick = n.tick}
    end
  end
  return out
end

-- Mark the notes with these ids seen; returns how many changed. Old seen notes are dropped.
function notes.ack(ids)
  local d = data()
  local want = {}
  for _, id in ipairs(ids) do want[id] = true end
  local changed = 0
  for _, n in ipairs(d.list) do
    if want[n.id] and not n.seen then
      n.seen = true
      changed = changed + 1
    end
  end
  local seen = 0
  for i = #d.list, 1, -1 do
    if d.list[i].seen then
      seen = seen + 1
      if seen > notes.KEEP_SEEN then table.remove(d.list, i) end
    end
  end
  return changed
end

-- The player's latest note, or nil.
function notes.latest(player_index)
  local list = data().list
  for i = #list, 1, -1 do
    if list[i].player_index == player_index then return list[i] end
  end
  return nil
end

return notes
