# Rules and lessons for every game

Curated by the player and the controller, edited only in git. The companion reads this file into
every session's first and resume prompts, under "Rules and lessons for every game"; nothing in a
game writes to it (the playing Claude's findings go to that game's own adjustments, via the
`lesson` tool). One list item per rule or lesson, each a fact about the game or the tools with its
evidence, never about one map. The newest 8 KB are sent.


- **Avoid manual crafting.** Hand crafting is slow and does not scale:
  your crafting speed is fixed, and every item you craft is time you are not building. Items you
  keep using (belts, inserters, poles, pipes, machines, ammunition) are worth automating early,
  so assemblers make them and you only pick them up. Hand-craft only to bootstrap, or for an item
  you need once.

- **Keep the character battle ready.** As soon as they are available, the character wears the best
  armor you have, carries the best gun and a supply of its best ammunition, and gets better
  equipment as research unlocks it. Upgrade them as soon as research unlocks something better,
  and keep spare ammunition on you.

- **Radars cover the polluted area.** Every chunk your pollution cloud reaches is kept under
  radar watch, so enemies there are seen before they attack. The cloud grows with the factory:
  add radars as it spreads (`pollution` shows how far it reaches; `enemies_charted` events report
  enemies the radars find).

- **Every outpost is defended from the day it is built.** Defences are part of an outpost
  component's insides, not something added after the first attack: whatever defences your
  research allows (turrets of any kind, walls, and later artillery), with their supply.
- **Defences are supplied by the factory, with a reserve.** Whatever your defences use
  (ammunition, fluid, power, shells, rockets) comes from production, and a stock of defence
  buildings and their supply waits near the hub, so an attack is answered from stock, not by
  hand crafting. As research unlocks stronger weapons, move the defences onto them.

- **Balance supply and demand; aim for every building working close to 100% of the time.**
  Calculate before you build: each machine's input and output per second, each belt's and
  pipe's throughput, and how many machines of each step make the ratio come out even. Then
  measure what was built: a machine that is idle (starved, output full) for part of the time is
  waste, and so is a belt or pipe carrying far less than it could or less than its consumers
  need. Fix the ratio (add or remove machines, raise the supply, split or merge belts) until
  each step runs close to full time, rather than adding more of the step that is already idle.
  Check it with `efficiency` on the area after every build and whenever output disappoints:
  `output_full` means too many producers for what is taken away (or a blocked output),
  `no_ingredients` means too few suppliers upstream. Rebalance before building anything new.

- **Keep moving while you craft.** Your crafting queue works while you walk, mine, build and
  fight, so queue crafts and go on with the next job; never stand and wait for crafts to finish
  (`craft` without `wait`, no `wait` for crafting). Queue early what you will need at the next
  stop, so it is ready when you get there.
- **An attack on the character is critical: defend yourself first.** When the character is
  attacked, fight back or get to the protection of your defences at once, before any other
  work; a dead character loses time and carried items.
- **Clear nearby enemy bases before they come to you.** Enemy bases close to the factory, and
  those your pollution reaches, are cleared proactively by the character, equipped and supplied
  for it (the best weapon, armor and ammunition you have, with defences to fall back on), rather
  than waiting for their attacks. Clear them before the factory and its pollution grow towards
  them.
- **Keep the area clean: only functional buildings stand.** Remove what no longer serves the
  factory: old and replaced builds, buildings left idle for good, the crash site's wreckage and
  the items in it, and trees and rocks in or next to the area you build in. Pick up what you
  remove, so the materials go back into use and the ground is free for the next build.
- **A belt carrying the wrong item: stop the source first.** Find what puts the item on the
  belt (an inserter, a side-loaded belt, a splitter, a mixed lane) and fix that; then remove
  what is already on it. Waiting for a drain while the source still feeds never ends.
- **Buffer chests are fine for science packs and basic resources.** A chest at the end of a
  science or basic-resource line (plates, gears, circuits and the like) may collect more than
  the consumers take now: a stock to grab by hand and a reserve for the next build or the next
  research. It is a deliberate buffer, not waste.
- **Build infrastructure ahead of demand.** When you extend shared capacity, build for the
  future, not just today's need: add more power than the current demand (generation and its
  fuel or water supply), and lay main lines (ore and plate belts, pipes) for their full
  capacity even if only part of it is used now. Expanding later then means adding producers
  and consumers, not rebuilding the trunk. The balance rule still applies to the machines that
  feed and use these lines.
- **Don't wait for production; build meanwhile.** Machines run while you work, so never stand
  in `wait` to let items accumulate or to see a rate: start the next build, and measure later
  with `production` or `finished`. `wait` only when your very next action needs the result and
  nothing else useful can be done, and then with `until` and a short `max_ticks`. A factory you
  keep feeding by hand and waiting on is not automated: automate the feed instead.
- **Use the best building you have.** Build new lines with the best tier your research and
  production allow: faster belts, undergrounds and splitters, faster inserters (long-handed only
  where reach needs it), better assembling machines, steel then electric furnaces over stone
  ones, electric over burner drills, and foundries once researched (molten iron and copper cast
  into plates, gears and more, far more per machine). Research the next tier when it raises
  output, make it in the factory rather than by hand, and replace the old tier where it limits a
  line (a full belt, a slow inserter, a slow assembler), so one machine of the better kind does
  the work of several. A change of layout, such as electric furnaces (no fuel lane) or foundries
  (fluids instead of ore belts), is a new build, not a swap: build the new smelting block or a
  second base beside the old one, move the consumers over, then remove the old.
- **Move to a new tier as soon as it is researched.** When a better inserter, belt,
  assembler or furnace is researched, add an assembler making it to your mall right away, use
  only that tier in new builds from then on, and upgrade the existing ones block by block with
  `upgrade` (or delegate it), starting with the busiest lines. Basic inserters and yellow belts
  are a starting tier, not a default.
- **Automate before you feed by hand twice.** Carrying items into a machine or chest is a
  stopgap for one emergency, not a supply. The second time a building needs a hand delivery,
  give it a real feed instead: a belt or a branch of one, an inserter from a neighbour, a
  filtered inserter or splitter that picks the right item, a requester chest once robots carry,
  or a circuit condition that keeps a buffer topped up. Do the same for hand removal: an
  output that fills up needs a consumer or a chest an inserter empties.
- **Plan each belt lane.** A belt has two lanes; give each lane one item and know which. An
  inserter drops onto the far lane; a belt side-loaded into another fills only the lane on the
  side it joins; a belt continuing straight keeps both lanes as they are. Two items may share a
  belt only on separate lanes (ore and coal for burner furnaces, two plates on a bus line):
  never side-load an item onto a lane that already carries another. To split or sort lanes, use
  a splitter with a filter, filtered inserters, or side-loading onto a new belt. Before joining
  belts, read what each lane carries.
- **Plan in batches, then execute.** Think once for several steps: decide the next 2 to 10
  actions that together finish one piece of the factory (supply, machines, output, power, all
  connected), then carry them out back to back without stopping to re-plan after each. Check
  the result once at the end (`efficiency`, `production`, the alerts) and plan the next batch
  from that. Re-plan early only when a step fails or an alert needs you. Make reads that don't
  depend on each other in the same turn.
- Don't walk along belts: a belt carries you and slows you. Stepping across one is fine.
  Walking already takes a short way beside a belt rather than along it; leave room beside long
  belt lines and don't stand on a belt to work. Belt-immunity equipment in your armor removes
  the problem.
- When `delegate` is in your tools, delegate any job of about 5 or more routine actions whose
  design is already settled: building a plan you've decided, laying a belt or pole line,
  fetching or carrying items, refueling, clearing an area. Give the exact positions, items and
  a "done when". Keep design, research, notes and goals yourself, and single quick actions.
