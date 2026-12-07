# Review with the plugin

Work through a zone's review queue in the docked panel, one key per decision.

Before you start, install the plugin and set your full name, as [Setup](setup.md) describes. Terms such as flag, proposal and kept tile are defined in the [glossary](../glossary.md).

## Plugin and Defect Detectors

The detectors help scan defects. They placed a flag at each suspected defect inside the kept tiles. For gaps, the gap detector also drew the fix, a connector line, so the flag is a proposal. The review queue takes you to each item in turn, and one key decides it:

- **A proposal.** `A` accepts the connector and makes it a road. `X` rejects it and removes it.
- **A `stub` or `phantom?` flag.** `R` confirms the defect and deletes the roads the flag names.
- **Any other flag.** `R` or `N` records whether the defect is real.
- **A kept tile.** `T` marks it reviewed after you have looked over the whole tile.

The plugin also can filter based on the kind and type of label. This allows for concurrent semi-automated workflow in QGIS.

Every decision recorded on plugin is recorded into the zone GeoPackage and tagged with an annotator. Just make sure to save in order to not lose work, in the case of a crash. Hopefully, the plugin will do the heavy lifting on the actual road label editing.

## Open the queue

1. Open the zone's `<zone>.qgs` in QGIS.
2. The **ROSA review queue** panel docks on the right.
3. Click inside the panel so that it has focus. The keys work only while the panel has focus.

If you closed the panel, select **Plugins > ROSA review queue > Review queue panel** to show it again. When the panel is closed as you open a zone, the map keeps the project's saved view.

A project that is not a zone project leaves the panel idle. It shows "Open a zone project (`<zone>.qgs`)."

The panel shows, from top to bottom:

- the zone name and your name as the annotator
- the current item, for example "Flag: stub from stub (labels), flag 12, pending". That number is the
  flag's fid, and the map labels the flag `#12`, so you can see which one the panel is on
- the item's place in the queue, for example "Item 4 of 37"
- the jump list, which lists every item in the queue. See [Jump to an item](#jump-to-an-item)
- progress: items done, flags decided, kept tiles reviewed, and how many flags are marked `needs_qgis`
- one button per key, **Mark on map**, the **Chips** buttons, the tile note field, the Sentinel-2 checkbox, the road tools, the filters and **Reload queue**

For each item, the map zooms to it and selects it. A flag gets a 50 m margin on every side. A tile fills the view. A selected area flag or tile is drawn as a yellow outline with no fill, so you can see the imagery inside it.

!!! note "Screenshot: QGIS with a zone project open and the review queue panel docked on the right"


## Filters and display

The three filters narrow the queue. Their values come from the zone.

- **Kind:** `proposal`, `flag` or `tile`. Kind `flag` means flags that are not proposals.
- **Flag type:** one of `gap`, `stub`, `duplicate`, `crossing`, `missing?` and `phantom?`.
- **Source:** `labels` or `overture`.

The filtered queue keeps the usual order. A flag type or a source filter leaves out every tile. To see the whole queue again, set each filter back to its "Any" value.

Below the filters, the panel lists any hidden detectors. The team lead hides a detector in the detector config, and its flags then stay out of the queue and out of progress. You cannot show a hidden detector from the panel.

**Reload queue** reads the queue again from the zone. Use it after you change the zone outside the panel, for example after a `detect` re-run.

## Jump to an item

The jump list below the item's place lists the queue in order, named as the map labels flags, for example `3. #12 not_a_road? · real`. A tile shows as `40. Tile r2c3 · reviewed`. Pick an entry, and the panel goes straight to that item. Or click the list, type part of an entry, such as `#12` or `stub`, and pick a match. The list follows the filters, so it holds only the filtered queue.

While you type in the jump list, the panel's keys type letters. Picking an item moves focus back to the panel, and the keys work again.

A jump writes no decision. Your next decision takes you on to the item after the one you decided, so to redo a zone from its 4th item, jump to item 4 and keep pressing decision keys.

On each item, the panel turns these layers back on: NGI aerial, raw labels, labels, both flag layers and tiles. A layer you hid comes back on the next item. The Sentinel-2 RGB starts off and follows the checkbox and `S`. It lies above the aerial imagery, so while it is on, it hides the aerial imagery.

!!! note "Screenshot: the panel's filters set to one flag type, with the hidden detectors line below them"

## Mark items on the map

To work through a zone tile by tile instead of in queue order, decide each item where you see it on the map.

1. Press `M`, or click **Mark on map**.
2. Click a flag on the map. A menu of its decisions opens at the mouse: **Real**, **Not a defect** and **Needs QGIS** for a flag, or **Accept**, **Reject** and **Needs QGIS** for a proposal.
3. Pick one. It is written exactly as if you had pressed its key.

The map stays where it is. The panel stays on the item you marked and says, for example, "Marked #12 not_defect." A flag decided `real` or `not_defect` turns grey, so the flags left in the tile keep their colour. Click the next flag.

When the tile's flags are done, click inside the tile away from its flags and pick **Reviewed**. A click inside an area flag picks that flag, not the tile.

Press Esc to close the menu without deciding. The item you clicked stays the current one, and its key still decides it without moving the map. Use this for a `missing?` flag: press `O` or `L` to add the road, then press `R`.

A flag the queue leaves out cannot be marked, and the panel says why: its detector is hidden, or a filter excludes it. To leave the map tool, choose another, such as **Pan Map**.

The queue order still works alongside it. `,`, `.`, `B`, `F` and the jump list return to it, and decisions after that walk on and zoom as usual.

!!! note "Screenshot: the decision menu open over a flag, with decided flags grey around it"

## Check tiles chip by chip

The **Chips** buttons cut every kept tile into 16 chips, 4 across and 4 down, and step through them one at a time. On a full 1280 m tile, each chip is 320 m square. Use them to sweep a tile without missing a part of it.

The chips are a viewing aid, separate from the review. Marking a chip done does not mark its tile reviewed, decide a flag or move the queue. They are saved in their own file, `<zone>_chips.gpkg`, beside the zone, never in the zone GeoPackage.

1. Press `H`, or click **Chip done**. The first time, the panel writes the chips file, adds a **Chips** layer to the project, and zooms to the first chip not done. It marks nothing yet.
2. Check the chip. Fix what you find, and decide its flags with `M`, which leaves the map where it is.
3. Press `H`. The chip is marked done and gets a see-through green fill, and the panel zooms to the next chip.

Chips go in the queue's tile order, row by row from the zone's north-west corner. Inside a tile they are numbered 1 to 16 from its north-west corner, row by row, and each shows its number on the map. `J` goes to the next chip and `G` to the previous one, without marking. The panel shows where you are, for example "On chip 7 of 16 in tile r2c3, not done. 41/640 chips done."

When the last chip of a tile is done, mark the tile itself reviewed with `T` as before, if you want it counted in the queue's progress.

To mark one chip without stepping to it, press `M` and click the chip away from flags. The menu offers **Chip done**, or **Chip not done** on a chip already done, above the tile's own **Reviewed**. A chip choice leaves the map and the queue where they are.

The chips file is saved the moment you mark a chip. Save the project once to keep the **Chips** layer in it. Otherwise, the panel adds the layer again the next time you open the zone.

!!! note "Screenshot: a tile cut into 16 chips, the first few washed green as done"


## Proposals

A proposal is a `gap` flag. It is a pink diamond at a road end that dangles within 30 m of another road. Its connector is a dashed magenta line in the labels layer, from the dangling end to the other road.

Look at the aerial imagery under the connector. Decide whether a road joins the two there.

- **The road joins.** Press `A`. The connector becomes a road with `status = added` and `defect = gap`. Where the connector ends in the middle of the other road, that road gets a new vertex, so the road graph joins there.
- **No road joins.** Press `X`. The connector is removed from the labels layer.
- **A road joins, but not along the connector.** Press `Q` to mark it `needs_qgis`. The connector stays as a proposal, and you draw the right road later in QGIS.

!!! note "Screenshot: the panel on a gap proposal, with the dashed magenta connector selected on the map"

## Flags

The panel names the flag type. Each type has its own colour and marker on the map. Press `R` when the defect is real, `N` when it is not, and `Q` when the fix needs plain QGIS editing.

For `R` on a flag that does not delete anything, fix the labels by hand first, then press `R`. The panel saves your edit before it writes the decision. [Clean by hand in QGIS](clean-by-hand.md) shows how to keep, modify, add and delete a road.

### `stub`

A red circle at the dead end of a branch shorter than 30 m.

- **A stub is a defect.** Press `R`. Every row of the branch gets `status = deleted` and `defect = stub`. The panel lists the label rows it deleted.
- **The road really ends there.** Press `N`.

!!! warning "A stub can delete the far piece of a split road"
    `R` deletes every road row whose `raw_id` the flag names. When you split a road in QGIS, both pieces keep the same `raw_id`. If you split this branch's road earlier, check the other piece after you press `R`.

!!! note "Screenshot: the panel on a stub flag, with the red circle selected at the dead end"

### `duplicate`

A purple square at the middle of a road row that lies within 10 m of one other row over most of its length.

- **The two rows are one road.** Delete the extra row by hand, then press `R`. On a `duplicate` flag, `R` deletes nothing by itself.
- **The rows are two carriageways of one dual road.** Press `N`.

### `crossing`

A brown triangle where two roads cross at a point that is not a vertex of both.

- **The roads meet at a junction.** Add a shared vertex at the crossing by hand, then press `R`.
- **One road is a bridge or an underpass.** Press `N`.

### `missing?`

A red area where Overture has a road and the labels have none within 15 m.

- **Overture has the road, and it matches the aerial imagery.** Press `O`, then click the Overture road, away from other roads. It is copied into the labels. Then press `R`.
- **The aerial imagery shows a road that Overture has wrong.** Press `L` and draw it from the aerial imagery: click each vertex, right-click to finish, then click **OK** in the form. The road is saved as `added` with `defect = missing`. Then press `R`.

`R` alone adds no road. So `R` is refused until an `added` or `modified` road meets the flag's area, and the panel says so in red. An existing road you reshaped onto the missing road counts too.
- **No road is there, or it is a faint vehicle track.** Press `N`.

### `phantom?`

A purple area over a stretch of label with no Overture road within 15 m.

- **No road is there.** Press `R`. The named rows that lie wholly inside the area get `status = deleted` and `defect = phantom`. A row that runs outside the area stays. Check what is left.
- **The road is there, but the label is off to one side.** That is a misalignment. Press `Q`, then move the road in QGIS. Do not press `R`, because it deletes the road.
- **The label matches the road.** Press `N`.

If none of the named rows lies wholly inside the area, `R` writes nothing. The panel shows the refusal in red and tells you to mark the flag `needs_qgis`. Press `Q`, then split the road in QGIS and delete the phantom piece.

!!! note "Screenshot: the panel on a phantom? flag, with the purple area outlined in yellow"

### Temporal mismatch

When the road is in the aerial imagery and not in the 2020 Sentinel-2 imagery, or the other way round, the Sentinel-2 imagery decides. Press `S` to show the Sentinel-2 RGB over the aerial imagery. The Sentinel-2 false-colour layer is not on a key. Switch it on in the **Layers** panel.

## Kept tiles

After the flags, the queue steps through every kept tile. A kept tile has a cyan outline.

1. Look over the whole tile for defects that no detector flagged.
2. Fix any you find by hand.
3. To leave a note, type it in the tile note field.
4. Press `T`, or press Enter in the note field, to mark the tile reviewed.

Letters you type in the note field go into the note, not to the panel's keys. If you review a tile again without a note, the first note stays.

!!! note "Screenshot: the panel on a kept tile, with the tile outlined in yellow and a note typed in the note field"

## Keys

| Key | Item | What it does |
| --- | --- | --- |
| `A` | Proposal | Accept. The connector becomes an added road |
| `X` | Proposal | Reject. The connector is removed |
| `R` | Flag | Real. On a `stub` or `phantom?` flag, it also deletes the named roads |
| `N` | Flag | Not a defect |
| `Q` | Proposal or flag | Needs QGIS. Leaves the fix for plain QGIS editing |
| `T` | Kept tile | Reviewed, with the note if you typed one |
| Enter | Kept tile, in the note field | Reviewed, with the note |
| `,` | Any | Previous item, one step back in queue order |
| `.` | Any | Next item, one step forward in queue order |
| `B` | Any | Back to the nearest earlier item that is not done |
| `F` | Any | Forward to the nearest later item that is not done |
| `S` | Any | Sentinel-2 RGB on or off |
| `M` | Any | Mark on map: click a flag or kept tile, then pick its decision. See [Mark items on the map](#mark-items-on-the-map) |
| `H` | Any | Chip done, then on to the next chip. The first press shows the first chip not done. See [Check tiles chip by chip](#check-tiles-chip-by-chip) |
| `J` | Any | Next chip, without marking |
| `G` | Any | Previous chip, without marking |

Each key also has a button in the panel. A key that does not fit the current item writes nothing, and the panel says so, for example "X does not apply to a flag." The panel ignores keys pressed with Ctrl, Alt or Shift, and QGIS gets them.

### The keys need the panel to have focus

The panel takes its keys only while focus is inside it. While it has focus, its keys come before QGIS's own shortcuts. QGIS binds `S` to snapping, `T` to tracing and `R` to stream digitizing.

A click on the map moves focus to the map. The keys then go back to QGIS, so `S` toggles snapping instead of Sentinel-2. Click the panel again before your next key.

## Edit roads from the panel

The **Edit roads** buttons cut a road and delete or keep a piece of it, without QGIS's editing toolbars. They edit the **Labels** layer and turn editing on for it.

| Key | Button | What it does |
| --- | --- | --- |
| `C` | Cut road | Click a road on the map to cut it in two at that point |
| `P` | Pick road | Click a road piece on the map to select it |
| `D` | Delete piece | Set the picked piece to `deleted`, with the defect in the **Defect** list |
| `K` | Keep piece | Make a deleted piece a road again |
| `L` | Draw road | Start QGIS's **Add Line Feature** on **Labels**. The road you finish is `added`, with the defect in the **Defect** list unless you pick one in its form |
| `O` | Use Overture here | Drag a box, or click a road: the roads there switch to Overture. See [Switch an area to Overture](#switch-an-area-to-overture) |
| `U` | Back to CDNGI | Drag a box, or click a road: the switches there are undone |

To delete part of a road:

1. Press `C`, then click the road where the part you want to delete starts. The road is cut in two there, and the panel switches to **Pick road**.
2. Click the piece you want to delete. It is selected.
3. Check the **Defect** list. On a `stub`, `gap`, `missing?` or `phantom?` flag, it starts on that defect.
4. Press `D`. The piece becomes `deleted`. The rest of the same raw road is shorter than its raw road now, so a `kept` piece of it becomes `modified` with the same defect.

To cut out a middle part, cut the road twice, once at each end of the part.

`K` undoes a delete. A piece with no raw road becomes `added`. A piece whose line is still its whole raw road becomes `kept` with no defect. Any other piece, such as a cut piece, becomes `modified`. `K` does not change the other pieces back.

After you click on the map, focus goes back to the panel, so `K` and `D` work straight away. The edits go into QGIS's edit buffer. ++ctrl+z++ undoes each cut, delete or keep, and the panel saves them before your next decision. To stop cutting or picking, choose another map tool, such as **Pan Map**.

A cut works only on a road, not on a deleted or proposed row. A click on a road's end cuts nothing, and the panel says so.

!!! note "Screenshot: the Edit roads buttons, and a road cut in two with one piece picked"

### Switch an area to Overture

Where CDNGI is poor, as in many urban areas, you can replace an area's roads with Overture's in one step. This needs the zone's Overture roads, so it works only on a zone packaged with Overture.

1. Press `O`, or click **Use Overture here**.
2. Drag a box over the area. Or click one road to switch just the roads under the click.
3. The panel saves your open edits, then switches. Every road row the box touches, even partly, becomes `deleted`, whole. The Overture roads in the box come in as `added` rows, also whole. So do the Overture roads that run along a switched-out road outside the box, so a long road that only grazes the box is replaced along its full length. Both sides get `defect = replaced`.
4. The map stays where it is, and the panel says how many rows switched. Drag more boxes to switch more. A road that is already Overture is never switched or copied twice.

The switch also replaces roads you drew or reshaped yourself in the box, so nothing is doubled. Switching back brings them back.

To undo, press `U`, or click **Back to CDNGI**, then drag a box or click. Every switch the box touches is undone as a whole: the CDNGI rows come back as they were, and its Overture roads are removed. A row you edited since the switch is left as it is, and the panel lists it.

Which Overture roads count as roads follows the detector config's `missing_classes`, the same list as the `missing?` flags. An Overture motorway, trunk, primary or secondary road becomes a **Main Road**, a residential road or living street a **Street**, and every other class an **Other Road**.

Where a switched area meets CDNGI roads, the two road networks share no vertices, so the roads there are not connected. Join them with the [Vertex tool](clean-by-hand.md#reshape-a-road-with-the-vertex-tool) where it matters.

!!! note "Screenshot: a box dragged over an urban block, with the CDNGI roads grey dashed and the Overture roads green"

## Saving and undo

Before it writes each decision or tile review, the panel saves every unsaved edit on the zone's layers. The layers stay in edit mode. After the write, the panel reloads the layers, so an accepted connector shows as a road at once. You can edit between items without pressing **Save Layer Edits**.

!!! warning "A decision clears undo history"
    Saving clears QGIS's undo history for those layers. After a decision, Ctrl+Z cannot undo an edit you made before it.

If QGIS cannot save your edits, the panel writes nothing and shows QGIS's errors in red. The panel saves layer by layer, so one layer can be saved before another fails.

Every write records your computer account's full name as the annotator. If the account has no full name, the panel refuses to write and says so. [Setup](setup.md) shows how to set one.

To change a decision:

1. Pick the item in the jump list, or press `,` until you reach it. Or press `M` and click it on the map.
2. Press the key for the new decision, or pick it from the menu.

The panel undoes the old decision first. A road the old `R` deleted comes back, and a connector you accepted turns back into a proposal. A road you edited in QGIS after the old decision keeps your edit.

`,`, `.`, `B`, `F` and the jump list write no decision.

After a decision, the panel goes to the next item in queue order, even one that is already done. The exception is an item you marked on the map, where the panel stays. So after you change a decision, you carry on through the items after it. Press `F` to skip ahead to the next item that is not done. After the last item, the panel goes to the first item that is not done, or says that every item is done.

## Items that need QGIS

Mark an item `needs_qgis` with `Q` when one key cannot fix it:

- a connector that runs along the wrong line
- a misaligned road under a `phantom?` flag
- a `phantom?` flag that `R` refuses
- a case you are unsure about and want to come back to

A `needs_qgis` item counts as done, so the queue moves on. On the map, the flag keeps its type colour and its label reads, for example, "stub · needs_qgis". A flag decided `real` or `not_defect` turns grey.

When you have finished the queue, list the flags you marked. Run this from the repo, with the repo's Python:

```sh
python -m sentinel2data.cli needs-qgis --zones-dir <zones folder> --zone <zone>
```

It prints one line per flag, with a point on the flag in the zone's coordinate system, for example `Z: flag 12 stub at 512340.0, 6249050.0`. Go to each point in QGIS and fix the labels by hand, as [Clean by hand in QGIS](clean-by-hand.md) describes.
