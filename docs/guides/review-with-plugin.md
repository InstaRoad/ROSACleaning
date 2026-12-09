# Review with the plugin

Work through a zone's review queue in the docked panel, one key per decision.

Before you start, install the plugin and set your full name, as [Setup](setup.md) describes. Terms such as flag, proposal and kept tile are defined in the [glossary](../glossary.md).

## Plugin and Defect Detectors

The detectors help scan defects. They placed a flag at each suspected defect inside the kept tiles. For gaps, the gap detector also drew the fix, a connector line, so the flag is a proposal. The review queue takes you to each item in turn, and one key decides it:

- **A proposal.** `A` accepts the proposed road, a gap connector or a road the reference source has and the labels lack, and makes it a road. `X` rejects it and removes it.
- **A `stub`, `missing_reference_road` or `invalid_car_reference_road` flag.** `R` confirms the defect and deletes the roads the flag names.
- **Any other flag.** `R` or `N` records whether the defect is real.
- **A kept tile.** `T` marks it reviewed after you have looked over the whole tile.

The plugin also can filter based on the kind and type of label. This allows for concurrent semi-automated workflow in QGIS.

Every decision recorded on plugin is recorded into the zone GeoPackage and tagged with an annotator. Just make sure to save in order to not lose work, in the case of a crash. Hopefully, the plugin will do the heavy lifting on the actual road label editing.

## Open the queue

1. Open the zone's `<zone>.qgs` in QGIS.
2. The **ROSA review queue** panel docks on the right.
3. Click the grey **Click panel for keys** bar at the top of the panel. It turns green and reads **Keys active**. The keys work only while the panel has focus.

The project opens on the road label base that the zone's `label_base` file names. See [Choose the road label base](#choose-the-road-label-base).

If you closed the panel, select **Plugins > ROSA review queue > Review queue panel** to show it again. When the panel is closed as you open a zone, the map keeps the project's saved view.

A project that is not a zone project leaves the panel idle. It shows "Open a zone project (`<zone>.qgs`)."

The panel has these parts, from top to bottom:

- **Focus bar.** Green **Keys active** while the panel has focus, grey **Click panel for keys** otherwise. See [The keys need the panel to have focus](#the-keys-need-the-panel-to-have-focus).
- **Zone.** The zone name, your name as the annotator, and the **Road label base** list.
- **Chips.** Where you are in the chip sweep, and the **Previous chip**, **Chip done** and **Next chip** buttons. See [Check tiles chip by chip](#check-tiles-chip-by-chip).
- **Flags.** The filters, any hidden detectors, the jump list, the item's place in the queue, for example "Item 4 of 37", progress, the buttons that move through the queue, and **Reload queue**.
- **Selected flag.** The current item, for example "Flag: stub from stub (labels), flag 12, pending", and its **Fix:** line. That number is the flag's fid, and the map labels the flag `#12`, so you can see which one the panel is on. Below them are the decision buttons, the tile note field and **Mark on map**.
- **Selected roads.** The road tools and the **Delete reason** and **Add reason** lists. See [Edit roads from the panel](#edit-roads-from-the-panel).
- **Search.** Find a label, raw label or flag by its number, or step through a pasted list. See [Find a label a report names](#find-a-label-a-report-names).
- **View.** The four view buttons. See [Switch the view](#switch-the-view).
- **Snapping.** Shows **Snapping on** or **Snapping off**. Click it to turn the project's snapping on or off.
- **Undo.** **Undo** and **Redo** are greyed out. They are coming later.
- **Layout.** **Tabs** and **Split**. See [Arrange the panel](#arrange-the-panel).
- **Message line.** What the last key did, or why it was refused, in red.

The sections scroll. The focus bar and the message line stay in view.

For each item, the map zooms to it and selects it. A flag gets a 50 m margin on every side. A tile fills the view. A selected area flag or tile is drawn as a yellow outline with no fill, so you can see the imagery inside it.

!!! note "Screenshot: QGIS with a zone project open and the review queue panel docked on the right"

## Arrange the panel

The **Layout** section has two buttons:

- **Tabs** makes the panel one tab among the other panels on the right of the QGIS window, such as **Identify Results** and **Layer Styling**. The panel takes the full height.
- **Split** opens the **Labels** attribute table docked below the panel. The table is set to **Show Selected Features**, so it lists only the roads you have selected, for example a piece you picked with `P`. The other panels on the right become tabs behind the review panel.

The table in **Split** is QGIS's own attribute table, with its toolbar. You can edit a road's attributes in it. Your own settings for new attribute tables stay as they were.

The panel remembers your choice in your QGIS settings and opens in it next time. With **Split**, the table opens when you open a zone project. If you close the table, click **Split** again to open it.


## Choose the road label base

Every zone comes in two versions. In one, the raw labels come from CDNGI. In the other, they come from Overture. The version you work on is the road label base. The other source is the reference source, shown in the **Reference roads** layer and used by the reference-source flags. A zone starts on Overture if its name ends in `_Urban`, where Overture usually maps the roads better, and on CDNGI otherwise.

Before you start cleaning a zone, compare the **Labels** with the aerial imagery and the **Reference roads**. If the reference source fits the imagery much better, switch:

1. Select the other road label base in the **Road label base** list.
2. The panel saves your open edits into the version you made them in, and points every layer at the other version. The layers keep their styles. The queue, its progress and the **Add reason** and road class lists are now the other version's.
3. Save the project when QGIS asks, so it opens on the new road label base next time. With the plugin it opens there anyway.

Your work in each version stays where you made it, so switching back costs nothing. Only the version the **Road label base** list shows when you hand back is published. Clean one version. Don't split the zone's work between the two.

## Filters and display

The three filters narrow the queue. Their values come from the zone.

- **Kind:** `proposal`, `flag` or `tile`. Kind `flag` means flags that are not proposals.
- **Flag type:** one of `gap`, `stub`, `duplicate`, `crossing`, `additional_reference_road`, `missing_reference_road` and `invalid_car_reference_road`.
- **Source:** `labels` or `reference`.

The filtered queue keeps the usual order. A flag type or a source filter leaves out every tile. To see the whole queue again, set each filter back to its "Any" value.

Below the filters, the panel lists any hidden detectors. The team lead hides a detector in the detector config, and its flags then stay out of the queue and out of progress. You cannot show a hidden detector from the panel.

**Reload queue** reads the queue again from the zone. Use it after you change the zone outside the panel, for example after a `detect` re-run.

## Jump to an item

The jump list below the item's place lists the queue in order, named as the map labels flags, for example `3. #12 not_a_road? · real`. A tile shows as `40. Tile r2c3 · reviewed`. Pick an entry, and the panel goes straight to that item. Or click the list, type part of an entry, such as `#12` or `stub`, and pick a match. The list follows the filters, so it holds only the filtered queue.

While you type in the jump list, the panel's keys type letters. Picking an item moves focus back to the panel, and the keys work again.

A jump writes no decision. Your next decision takes you on to the item after the one you decided, so to redo a zone from its 4th item, jump to item 4 and keep pressing decision keys.

Moving to another item never changes which layers show. The view stays as you set it.

!!! note "Screenshot: the panel's filters set to one flag type, with the hidden detectors line below them"

## Find a label a report names

`migrate-zones` and `check-zones` name the rows they refuse, for example `label fid 123: illegal reason: 'wrong' is not in the label layer standard (at 512.3, 880.1)` or `raw_id 55: removed raw road`. To go to one of them, use the **Search** section.

- **One feature.** Type `label 123`, `raw 55` or `flag 12` in the search box and press Enter. A bare number, such as `123`, is a label. The map zooms to the feature, with a 50 m margin, and selects it on **Labels**, **Raw labels** or the flag layers. A flag found this way also becomes the panel's selected flag. If no feature has that number, the panel says so, for example "No label 123 in this zone", and the map stays where it is.
- **A list.** Paste the report's lines into the field below the search box and click **Step through the list**. The panel reads one feature from each report line, the one before the first colon, and goes to the first. **Previous** and **Next** step through the list, and the panel shows your place, for example "3 of 12: label 123". You can also type a list, such as `label 12 14 raw 55` or `flag 3, 4`. A number belongs to the kind before it, and numbers before any kind are labels. Tile lines are skipped.

`raw 55` means the raw label with `raw_id` 55, the number the reports print. The panel keeps the list until you click **Clear**, open another zone or switch the road label base.

## Switch the view

Keys `1` to `4` and the **View** buttons switch the map between four views. Each is a map theme saved in the zone project, so you can also pick it from the **Map Themes** button above the **Layers** panel.

| Key | View | What shows |
| --- | --- | --- |
| `1` | **Sentinel-2 RGB** | Flags, labels, raw labels, reference roads and tiles over the 2020 Sentinel-2 image in true colour |
| `2` | **NGI aerial** | The same layers over the aerial imagery. The project opens in this view |
| `3` | **Sentinel-2 false colour** | The same layers over the Sentinel-2 image with NIR shown as red |
| `4` | **Final preview** | Only the roads that will ship, over Sentinel-2 RGB |

**Final preview** shows how the labels will look in the training mask. It draws the `kept`, `modified` and `added` rows only, each as wide as the road is in the mask: twice its `buffer`, in metres. An `Other Road`, with a `buffer` of 5 m, draws 10 m wide, one Sentinel-2 pixel. Flags, deleted rows and proposals are hidden. Use it to check that the roads sit on the road pixels. It shows saved edits only, so it shows a hand edit after the next decision or after you save the layer.

A view turns on every layer it lists and turns the others off. A layer you turn on or off by hand stays that way until you pick a view again. The chips layer keeps its own visibility.

If the panel says the project has no map theme, the zone was packaged before the themes. Ask kelviy to migrate it, as [Migrate zones](migrate-zones.md) describes.

!!! note "Screenshot: the same place in the NGI aerial view and in the Final preview"

## Mark items on the map

To work through a zone tile by tile instead of in queue order, decide each item where you see it on the map.

1. Press `M`, or click **Mark on map**.
2. Click a flag on the map. A menu of its decisions opens at the mouse: **Real**, **Not a defect** and **Needs QGIS** for a flag, or **Accept**, **Reject** and **Needs QGIS** for a proposal.
3. Pick one. It is written exactly as if you had pressed its key.

The map stays where it is. The panel stays on the item you marked and says, for example, "Marked #12 not_defect." A flag decided `real` or `not_defect` turns grey, so the flags left in the tile keep their colour. Click the next flag.

When the tile's flags are done, click inside the tile away from its flags and pick **Reviewed**. A click inside an area flag picks that flag, not the tile.

Press Esc to close the menu without deciding. The item you clicked stays the current one, and its key still decides it without moving the map. Use this for an `additional_reference_road` flag with no proposal: press `L` to draw the road, then press `R`.

A flag the queue leaves out cannot be marked, and the panel says why: its detector is hidden, or a filter excludes it. To leave the map tool, choose another, such as **Pan Map**.

The queue order still works alongside it. `,`, `.`, `B`, `F` and the jump list return to it, and decisions after that walk on and zoom as usual.

!!! note "Screenshot: the decision menu open over a flag, with decided flags grey around it"

## Check tiles chip by chip

The **Chips** buttons cut every kept tile into 16 chips, 4 across and 4 down, and step through them one at a time. On a full 1280 m tile, each chip is 320 m square. Use them to sweep a tile without missing a part of it.

The chips are a viewing aid, separate from the review. Marking a chip done does not mark its tile reviewed, decide a flag or move the queue. They are saved in their own file, `<zone>_chips.gpkg`, beside the zone GeoPackage in the version folder, `cdngi/` or `overture/`. It is never in the zone GeoPackage. Each version has its own chips.

1. Press `H`, or click **Chip done**. The first time, the panel writes the chips file, adds a **Chips** layer to the project, and zooms to the first chip not done. It marks nothing yet.
2. Check the chip. Fix what you find, and decide its flags with `M`, which leaves the map where it is.
3. Press `H`. The chip is marked done and gets a see-through green fill, and the panel zooms to the next chip.

Chips go in the queue's tile order, row by row from the zone's north-west corner. Inside a tile they are numbered 1 to 16 from its north-west corner, row by row, and each shows its number on the map. `J` goes to the next chip and `G` to the previous one, without marking. The panel shows where you are, for example "On chip 7 of 16 in tile r2c3, not done. 41/640 chips done."

When the last chip of a tile is done, mark the tile itself reviewed with `T` as before, if you want it counted in the queue's progress.

To mark one chip without stepping to it, press `M` and click the chip away from flags. The menu offers **Chip done**, or **Chip not done** on a chip already done, above the tile's own **Reviewed**. A chip choice leaves the map and the queue where they are.

The chips file is saved the moment you mark a chip. Save the project once to keep the **Chips** layer in it. Otherwise, the panel adds the layer again the next time you open the zone.

!!! note "Screenshot: a tile cut into 16 chips, the first few washed green as done"


## Check the fix before you press `R`

On a flag, the line under the item, starting **Fix:**, says what `R` does to the labels, for example `real deletes 2 road rows as duplicate.` The rows it changes are drawn in cyan on the map. Check them against the aerial imagery before you press `R`. On a flag you already decided `real`, the line says what `R` did.

If the fix is wrong, do not press `R`. Press `N` when there is no defect, or `Q` and fix it in QGIS.

## Proposals

A proposal is a flag that comes with a road, drawn as a dashed magenta line in the labels layer. There are two kinds:

- **`gap`**: a pink diamond at a road end that dangles within 30 m of another road. The connector runs from the dangling end to the other road.
- **`additional_reference_road`**: a red area where the reference source has a road and the labels have none within 15 m. The proposed road is the reference road's missing stretch, joined to the label road at each end that lies near one.

Look at the aerial imagery under the dashed line. Decide whether the road is there.

- **The road is there.** Press `A`. The dashed line becomes a road with `status = added` and the flag type as its reason. A reference road keeps its source as `data_source`, `overture` or `cdngi`, which records where it came from. It takes the road label base's default road class. Where the road ends in the middle of another road, that road gets a new vertex, so the road graph joins there. The other road keeps its status.
- **No road is there, or it is a faint vehicle track.** Press `X`. The dashed line is removed from the labels layer.
- **The road is there, but not along the line.** Press `Q` to mark it `needs_qgis`. The line stays as a proposal, and you draw the right road later in QGIS.

!!! note "Screenshot: the panel on a gap proposal, with the dashed magenta connector selected on the map"

## Flags

The panel names the flag type. Each type has its own colour and marker on the map. Press `R` when the defect is real, `N` when it is not, and `Q` when the fix needs plain QGIS editing.

For `R` on a flag that does not delete anything, fix the labels by hand first, then press `R`. The panel saves your edit before it writes the decision. [Clean by hand in QGIS](clean-by-hand.md) shows how to keep, modify, add and delete a road.

### `stub`

A red circle at the dead end of a branch shorter than 30 m.

- **A stub is a defect.** Press `R`. Every row of the branch gets `status = deleted` and `reason = stub`. The panel lists the label rows it deleted.
- **The road really ends there.** Press `N`.

!!! warning "A stub can delete the far piece of a split road"
    `R` deletes every road row whose `raw_id` the flag names. When you split a road in QGIS, both pieces keep the same `raw_id`. If you split this branch's road earlier, check the other piece after you press `R`.

!!! note "Screenshot: the panel on a stub flag, with the red circle selected at the dead end"

### `duplicate`

A purple square at the middle of a road row that lies within 10 m of one other row over most of its length.

- **The two rows are one road.** Press `R`. The row the square sits on, the covered one, gets `status = deleted` and `reason = duplicate`. The other row stays. Check the highlighted row first.
- **The rows are two carriageways of one dual road.** Press `N`.

### `crossing`

A brown triangle where two roads cross at a point that is not a vertex of both.

- **The roads meet at a junction.** Add a shared vertex at the crossing by hand. Set each road you added the vertex to `modified` with `reason = crossing`, then press `R`. The fix is the junction itself, which is why `crossing` is a `modified` reason.
- **One road is a bridge or an underpass.** Press `N`.

### `additional_reference_road`

A red area where the reference source has a road and the labels have none within 15 m.

Most of these flags are proposals: see [Proposals](#proposals). A flag placed before the detector proposed roads has no dashed line:

- **The aerial imagery shows a road.** Press `L` and draw it from the aerial imagery: click each vertex, right-click to finish, then click **OK** in the form. The form starts on `reason = additional_reference_road`, from the **Add reason** list. Then press `R`. Never copy or trace the reference geometry by hand.

    `R` is refused until an `added` or `modified` road meets the flag's area, and the panel says so in red. An existing road you reshaped onto the missing road counts too.
- **No road is there, or it is a faint vehicle track.** Press `N`.

### `missing_reference_road`

A purple area over a stretch of label with no reference road within 15 m.

- **No road is there.** Press `R`. The named rows that lie wholly inside the area get `status = deleted` and `reason = missing_reference_road`. A row that runs outside the area stays. Check what is left.
- **The road is there, but the label is off to one side.** That is a misalignment. Press `Q`, then move the road in QGIS. Do not press `R`, because it deletes the road.
- **The label matches the road.** Press `N`.

If none of the named rows lies wholly inside the area, `R` writes nothing. The panel shows the refusal in red and tells you to mark the flag `needs_qgis`. Press `Q`, then split the road in QGIS and delete the piece with no road under it.

!!! note "Screenshot: the panel on a missing_reference_road flag, with the purple area outlined in yellow"

### `invalid_car_reference_road`

A brown area over a stretch of label where the only reference roads within 15 m are ones no car drives on, such as a track or a footway. On CDNGI the checked labels are `Other Road`. On Overture they are `unclassified` and `residential`, and the CDNGI roads no car drives on are `Footpath`, `Track` and `Slipway`.

- **It is a faint vehicle track or a footpath, not a road.** Press `R`. The named rows that lie wholly inside the area get `status = deleted` and `reason = invalid_car_reference_road`. A row that runs outside the area stays. Check what is left.
- **A car can drive it.** Many gravel roads in rural zones are tagged as tracks. Press `N`.

If none of the named rows lies wholly inside the area, `R` writes nothing. Press `Q`, then split the road in QGIS and delete the piece that is not a road.

### Temporal mismatch

When the road is in the aerial imagery and not in the 2020 Sentinel-2 imagery, or the other way round, the Sentinel-2 imagery decides. Press `1` for Sentinel-2 RGB or `3` for Sentinel-2 false colour, then `2` to go back to the aerial imagery.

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
| `A` | Proposal | Accept. The proposed road becomes an added road |
| `X` | Proposal | Reject. The proposed road is removed |
| `R` | Flag | Real. On a `stub`, `duplicate`, `missing_reference_road` or `invalid_car_reference_road` flag, it also deletes the roads the **Fix:** line names |
| `N` | Flag | Not a defect |
| `Q` | Proposal or flag | Needs QGIS. Leaves the fix for plain QGIS editing |
| `T` | Kept tile | Reviewed, with the note if you typed one |
| Enter | Kept tile, in the note field | Reviewed, with the note |
| `,` | Any | Previous item, one step back in queue order |
| `.` | Any | Next item, one step forward in queue order |
| `B` | Any | Back to the nearest earlier item that is not done |
| `F` | Any | Forward to the nearest later item that is not done |
| `1` `2` `3` `4` | Any | Switch the view. See [Switch the view](#switch-the-view) |
| `M` | Any | Mark on map: click a flag or kept tile, then pick its decision. See [Mark items on the map](#mark-items-on-the-map) |
| `H` | Any | Chip done, then on to the next chip. The first press shows the first chip not done. See [Check tiles chip by chip](#check-tiles-chip-by-chip) |
| `J` | Any | Next chip, without marking |
| `G` | Any | Previous chip, without marking |

Each key also has a button in the panel. A key that does not fit the current item writes nothing, and the panel says so, for example "X does not apply to a flag." No key uses Ctrl, Alt or Shift yet, so QGIS gets those.

### The keys need the panel to have focus

The panel takes its keys only while focus is inside it. The focus bar at the top shows which: green **Keys active**, or grey **Click panel for keys**. While the panel has focus, its keys come before QGIS's own shortcuts. QGIS binds `T` to tracing and `R` to stream digitizing. The panel does not use `S`, so `S` turns QGIS's snapping on or off everywhere, and the panel's **Snapping** button follows it.

A click on the map moves focus to the map, and the bar turns grey. The keys then go back to QGIS, so `T` toggles tracing instead of marking a tile reviewed. Click the focus bar, or anywhere in the panel, before your next key.

In a text field, such as the jump list, the tile note or the search fields, letters are typed, not run as keys. The bar stays green there.

## Edit roads from the panel

The buttons in the **Selected roads** section cut a road and delete or keep a piece of it, without QGIS's editing toolbars. They edit the **Labels** layer and turn editing on for it.

| Key | Button | What it does |
| --- | --- | --- |
| `C` | Cut road | Click a road on the map to cut it in two at that point |
| `P` | Pick road | Click a road piece on the map to select it |
| `D` | Delete piece | Set the picked piece to `deleted`, with the reason in the **Delete reason** list |
| `K` | Keep piece | Make a deleted piece a road again |
| `L` | Draw road | Start QGIS's **Add Line Feature** on **Labels**. The form starts on the reason in the **Add reason** list, and you can pick another `added` reason in it |

To delete part of a road:

1. Press `C`, then click the road where the part you want to delete starts. The road is cut in two there, and the panel switches to **Pick road**.
2. Click the piece you want to delete. It is selected.
3. Check the **Delete reason** list. On a `stub`, `missing_reference_road` or `invalid_car_reference_road` flag, it starts on that reason.
4. Press `D`. The piece becomes `deleted` with that reason. The rest of the same raw road still lies on its raw road, so it stays `kept`.

To cut out a middle part, cut the road twice, once at each end of the part.

`K` undoes a delete. A piece with no raw road becomes `added`, with the reason in the **Add reason** list. Any other piece becomes `kept` with no reason. If you had reshaped the piece before you deleted it, set it back to `modified` with its reason in the form.

After you click on the map, focus goes back to the panel, so `K` and `D` work straight away. The edits go into QGIS's edit buffer. ++ctrl+z++ undoes each cut, delete or keep, and the panel saves them before your next decision. To stop cutting or picking, choose another map tool, such as **Pan Map**.

A cut works only on a road, not on a deleted or proposed row. A click on a road's end cuts nothing, and the panel says so.

!!! note "Screenshot: the Edit roads buttons, and a road cut in two with one piece picked"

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
- a misaligned road under a `missing_reference_road` flag
- a `missing_reference_road` flag that `R` refuses
- a case you are unsure about and want to come back to

A `needs_qgis` item counts as done, so the queue moves on. On the map, the flag keeps its type colour and its label reads, for example, "stub · needs_qgis". A flag decided `real` or `not_defect` turns grey.

When you have finished the queue, find the flags you marked and fix the labels by hand, as [Clean by hand in QGIS](clean-by-hand.md#work-through-needs_qgis-items) describes.
