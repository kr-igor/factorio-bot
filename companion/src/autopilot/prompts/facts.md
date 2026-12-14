# Facts to build on, measured in this game version: `data` with facts: <topic>.

## materials
- Raw materials come from the ground and your hands: wood from trees (fuel until you have coal),
  stone from rocks, ore by hand (about 2 s each) or by drill. Check your starting inventory first.
- Before mining, smelting or crafting anything by hand, `stock` it: take it from storage when
  some is there.
- Coal holds 4 MJ: a burner drill burns one in about 27 s, a stone furnace in about 44 s.
  Burner drills and stone furnaces need no research.

## machines
- A burner drill mines 0.25 ore/s, an electric mining drill 0.5 ore/s (the 5×5 area around its
  3×3 body; areas may overlap, and a drill beside a patch mines its edge tiles). A drill mines
  only on ore and drops at its drop position: into a building there that takes it, else onto the
  ground.
- A stone furnace smelts 0.3125 plates/s (3.2 s a plate).
- An assembling machine 1 crafts at speed 0.5, a 2 at 0.75: a recipe's seconds divided by the
  speed. Assembling machines can make buildings too. Hand-crafting big buildings is slow (an
  assembling machine 2 about 13.5 s, an electric mining drill about 8.3 s).
- A yellow belt carries 15 items/s, 7.5 per lane. Inserters (hand size 1) move about 0.86 items/s
  (basic), 1.2 (long-handed) and 2.5 (fast).
- Buildings come empty: `insert` fuel (and ore into a hand-fed furnace). Afterwards `entity` says
  what one really does: `drop_target` (what it feeds) and `entity_status`. Check before you move
  on.

## directions
- A drill drops on the side it faces. A belt moves items the way it faces. An inserter faces the
  side it picks up from and drops on the opposite side.
- An underground belt's direction is the way items travel, for its input end and its output end
  alike (`type` says which). An underground belt pair has at most 4 tiles between; a
  pipe-to-ground pair at most 9.
- `data` on an entity gives its `size`, `collision_box`, a drill's `drop_offset` and
  `mining_area_radius`, an inserter's `pickup_offset` and `drop_offset`, each for every direction
  relative to the entity's centre (the x, y you place it at). An entity with an even size has its
  centre on a tile corner, an odd one on a tile centre.
- `where` answers the same for one spot: the tiles it covers, where it picks up and drops, what a
  drill mines, what a pole covers, where pipes connect.

## research
- Nothing is researched in labs at first. Three technologies are triggers that complete when you
  do what `trigger` says: steam-power (craft 50 iron plates; pipe, pipe-to-ground, offshore pump,
  boiler, steam engine), electronics (craft 10 copper plates; cable, circuit, lab, inserter,
  small electric pole), automation-science-pack (craft a lab).
- After those, labs with power and science packs research the rest. One red unit takes a lab 10 s.
- Red packs only: automation (assembling machine 1, long-handed inserter), electric-mining-drill
  (electric drills need it), logistics (underground belt, splitter), steel-processing,
  logistic-science-pack, fast-inserter. Red and green: automation-2 (assembling machine 2),
  advanced-material-processing (steel furnace), logistics-2.
- `calc_research` gives the order, pack counts and lab time to any technology. `research` shows
  what is available, and `set_research` chooses it.

## power
- An offshore pump (on a shore) gives 1200 water/s, enough for 20 boilers. A boiler (fuelled)
  makes 1.8 MW of steam, enough for 2 steam engines of 0.9 MW each.
- A small electric pole powers buildings that reach into the square 2.5 tiles each way from it,
  and wires to poles up to 7.5 tiles away. A medium pole: 3.5 and 9.
- Machines draw power while working, plus a small drain. `power` shows each network's demand,
  production and satisfaction; below 1 everything on it slows, and a `power_low` event comes.
