# Review with the plugin

Work through a zone's chips and its flag list in the docked panel, one key per action.

For a first review on a practice zone, follow [Practice with the QGIS plugin](review-tutorial.md).

Before you start, install the plugin and set your full name, as [Setup](setup.md) describes. Terms such as flag, proposal, chip and kept tile are defined in the [glossary](../glossary.md).

## Plugin and Defect Detectors

The detectors help scan defects. They placed a flag at each suspected defect inside the kept tiles. For gaps, the gap detector also drew the fix, a connector line, so the flag is a proposal. The **Chips** section steps through the kept tiles 16 chips at a time, and the flag list takes you through the flags in the same order. A flag carries no verdict. You fix the labels where they need it, and the flag is then **reviewed**:

- **Apply fix (`A`).** On a proposal, it accepts the proposed road, a gap connector or a road the reference source has and the labels lack, and makes it a road. On a `stub`, `duplicate`, `missing_reference_road` or `invalid_car_reference_road` flag, it deletes the roads the flag names. On any other flag, it only marks the flag reviewed.
- **Reject (`X`).** On a proposal, it removes the proposed road.
- **Mark reviewed (`V`).** It marks the flag reviewed without changing a road, or unmarks a reviewed flag. Use it when there is no defect, or after you fixed the labels by hand.
- **Undo fix.** A button, with no key. It puts back what Apply fix or Reject did.
- **Mark chip reviewed (`H`).** Marks the current chip reviewed, marks every unreviewed flag inside it reviewed, and rejects every pending proposal inside it. Pressing `H` again unmarks only the chip.

Apply fix and Reject also mark the flag reviewed. The filters narrow the flag list to the current chip, to one flag type, or to the flags not yet reviewed.

Every action is written into the zone GeoPackage at once, with your name as the annotator, so a crash loses none of them. Hand edits are saved before each action, as [Saving and undo](#saving-and-undo) explains.

## Open the panel

1. Open the zone's `<zone>.qgs` in QGIS.
2. The **ROSA review queue** panel docks on the right.
3. Click the focus badge at the far right of the QGIS status bar. It turns green and reads **In Focus**.

The project opens on the road label base that the zone's `label_base` file names. See [Choose the road label base](#choose-the-road-label-base).

If you closed the panel, select **Plugins > ROSA review queue > Review queue panel** to show it again. When the panel is closed as you open a zone, the map keeps the project's saved view.

A project that is not a zone project leaves the panel idle. It shows "Open a zone project (`<zone>.qgs`)."

The panel has these parts, from top to bottom:

- **Zone.** The zone name, your name as the annotator, and the **Road label base** list.
- **Chips.** The tile, the chip name and whether the chip is reviewed, a **Progress** box with the chips and flags reviewed so far, the **Previous chip (`[`)**, **Mark chip reviewed (`H`)** and **Next chip (`]`)** buttons, and the **Chip order** list. See [Check tiles chip by chip](#check-tiles-chip-by-chip).
- **Flags.** The **Scope**, **Type** and **Hide reviewed** filters, the **Go to next flag after an action** checkbox, any hidden detectors, the flag list, the flag's place in it, for example "Flag 4 of 37", the **Previous flag (`,`)** and **Next flag (`.`)** buttons, and **Reload queue**.
- **Selected flag.** The current flag's ID, type, status, detector and chip appear on separate rows. The number is the flag's fid, and the map labels the flag `#12`, so you can see which one the panel is on. Under the rows, the **Proposed fix** box says what Apply fix changes. Below it are the **Apply fix**, **Reject**, **Mark reviewed** and **Undo fix** buttons. **Select flags** starts QGIS's Select tool on the current flag's layer. See [Select flags without selecting roads](#select-flags-without-selecting-roads). **Apply fix to selected** shows what fixing the flags selected on the map changes, and fixes them once you confirm. See [Fix several flags at once](#fix-several-flags-at-once).
- **Selected roads.** The fids of the roads selected on **Labels**, with their **Status**, **Reason** and **Class**. When several roads differ, each value shows with its count, for example `kept (2), deleted (1)`. Below them are the road tools and the **Delete reason** and **Add reason** lists. See [Edit roads from the panel](#edit-roads-from-the-panel).
- **Search.** Find a label, raw label or flag by its number, or a chip by its name, or step through a pasted list. See [Find a label a report names](#find-a-label-a-report-names).
- **View.** The view buttons and the **Roads**, **Flags** and **Show selection highlight** checkboxes. See [Switch the view](#switch-the-view).
- **Snapping.** Shows **Snapping on** or **Snapping off**. Click it to turn the project's snapping on or off.
- **Undo.** **Undo (`Z`)** and **Redo (`Shift+Z`)** take back the panel's last action and put it in again. See [Saving and undo](#saving-and-undo).
- **Layout.** **Tabs** and **Split**. See [Arrange the panel](#arrange-the-panel).

The QGIS status bar stays visible as you scroll the panel. A green message reports a completed change. A red message explains why an action failed and stays until your next action. Navigation and tool prompts use the default text colour. Click the status message to read its full text. Hover over an action button for a hint. Move the pointer away to see the previous result again.

If a zone or tile ID is shortened, hover over it to read the full ID. Right-click it and choose **Copy full identifier** to copy the ID.

Each section has a **?** button at its top right. Click it to read what the section does. Click it again, click anywhere else or press `Esc` to close it.

The mouse wheel over a closed list, such as **Road label base** or **Delete reason**, scrolls the panel and leaves the list's choice alone, even when the list has focus. To change a list, click it and pick an entry, or use the arrow keys while it has focus. An open list scrolls with the wheel as usual.

For each flag, the map zooms to it and selects it, and selects the flag's roads in **Labels**, the rows of its `raw_ids` or its proposal row. The **Labels** attribute table and the road tools then point at them. A flag gets a 50 m margin on every side. A selected area flag or chip is drawn as a yellow outline with no fill, so you can see the imagery inside it.

!!! note "Screenshot: QGIS with a zone project open and the review queue panel docked on the right"

## Arrange the panel

The **Layout** section has two buttons:

- **Tabs** makes the panel one tab among the other panels on the right of the QGIS window, such as **Identify Results** and **Layer Styling**. The panel takes the full height.
- **Split** opens the **Labels** attribute table docked below the panel. The table is set to **Show Selected Features**, so it lists the selected flag's roads, or a piece you picked with `P`. The other panels on the right become tabs behind the review panel.

The table in **Split** is QGIS's own attribute table, with its toolbar. You can edit a road's attributes in it. Your own settings for new attribute tables stay as they were.

The panel remembers your choice in your QGIS settings and opens in it next time. With **Split**, the table opens when you open a zone project. If you close the table, click **Split** again to open it.


## Choose the road label base

Every zone comes in two versions. In one, the raw labels come from CDNGI. In the other, they come from Overture. The version you work on is the road label base. The other source is the reference source, shown in the **Reference roads** layer and used by the reference-source flags. A zone starts on Overture if its name ends in `_Urban`, where Overture usually maps the roads better, and on CDNGI otherwise.

Before you start cleaning a zone, compare the **Labels** with the aerial imagery and the **Reference roads**. If the reference source fits the imagery much better, switch:

1. Select the other road label base in the **Road label base** list.
2. The panel saves your open edits into the version you made them in, and points every layer, including **Chips**, at the other version. The layers keep their styles. The flag list, chips, progress and the **Add reason** and road class lists are now the other version's.
3. Save the project when QGIS asks, so it opens on the new road label base next time. With the plugin it opens there anyway.

Your work in each version stays where you made it, so switching back costs nothing. Only the version the **Road label base** list shows when you hand back is published. Clean one version. Don't split the zone's work between the two.

## Filter the flag list

The **Flags** section has three filters. Use them together.

- **Scope:** **Zone** lists every flag in the zone. **Current chip** lists only the flags in the chip you are on, and follows you as you press `[` and `]`.
- **Type:** **Any flag type**, or one of `gap`, `stub`, `duplicate`, `crossing`, `additional_reference_road`, `missing_reference_road` and `invalid_car_reference_road`. For example, pick `stub` and Zone to step through every stub in the zone.
- **Hide reviewed:** leaves the reviewed flags out, so the list shows only what is left.

The filtered list keeps the usual order. To see the whole list again, set **Scope** to **Zone**, **Type** to **Any flag type**, and clear **Hide reviewed**.

Below the filters, the panel lists any hidden detectors. The team lead hides a detector in the detector config, and its flags then stay out of the list, out of progress and out of chip review. You cannot show a hidden detector from the panel.

**Reload queue** reads the flag list again from the zone. Use it after you change the zone outside the panel, for example after a `detect` re-run.

## Step through the flag list

The flag list goes in the chip order, then north to south, then west to east inside each chip. Proposals are not put first. Each entry shows the flag's number, type and chip, for example `3. #12 stub, chip K17`. A proposal reads `#3 gap (proposal)`. A reviewed flag ends in ✓ and is grey.

- Press `.` for the next flag in the list and `,` for the previous one. The status bar tells you when you reach the first or last flag.
- Pick an entry, and the panel goes straight to that flag. Or click the list, type part of an entry, such as `#12` or `stub`, and pick a match. While you type in the list, the panel's keys type letters. Picking an entry moves focus back to the panel, and the keys work again.

Moving writes nothing. After an action, from a key or a panel button, the panel goes on to the next flag in the list that is not reviewed.

To stay on the flag after Apply fix, Reject, Mark reviewed or Undo fix, for example to check the result, clear **Go to next flag after an action**. Then press `.` when you're ready to move on. `,`, `.` and the chip keys work the same either way. The panel remembers your choice in your own QGIS settings, so it stays after QGIS restarts.

Moving to another flag never changes which layers show. The view stays as you set it.

When you open the zone again, the panel returns to the chip and the flag you were on.

!!! note "Screenshot: the panel's filters set to one flag type, with the hidden detectors line below them"

## Find a label a report names

`migrate-zones` and `check-zones` name the rows they refuse, for example `label fid 123: illegal reason: 'wrong' is not in the label layer standard (at 512.3, 880.1)` or `raw_id 55: removed raw road`. To go to one of them, use the **Search** section.

- **One feature.** Type `label 123`, `raw 55` or `flag 12` in the search box and press Enter. A bare number, such as `123`, is a label. The map zooms to the feature, with a 50 m margin, and selects it on **Labels**, **Raw labels** or the flag layers. A flag found this way becomes the panel's selected flag even when a filter leaves it out of the list. If no feature has that number, the panel says so, for example "No label 123 in this zone", and the map stays where it is. Type a chip name, such as `K17` or `chip K17`, to make that chip the current chip, as `]` would. The map zooms to it.
- **A list.** Paste the report's lines into the field below the search box and click **Step through the list**. The panel goes to the first feature named. A split-overlap report adds both label fids as well as the raw label. **Previous** and **Next** step through the list, and the panel shows your place, for example "3 of 12: label 123". You can also type a list, such as `label 12 14 raw 55` or `flag 3, 4`. A number belongs to the kind before it, and numbers before any kind are labels. Tile lines are skipped.

`raw 55` means the raw label with `raw_id` 55, the number the reports print. The panel keeps the list until you click **Clear**, open another zone or switch the road label base.

## Switch the view

Use keys `1` to `6` or the **View** buttons to switch views. All but **Graph preview** are also available under **Map Themes** above the **Layers** panel.

| Key | View | What shows |
| --- | --- | --- |
| `1` | **Sentinel-2 RGB** | Flags, labels, raw labels, reference roads, chips and tiles over the 2020 Sentinel-2 image in true colour |
| `2` | **NGI aerial** | The same layers over the aerial imagery. The project opens in this view |
| `3` | **Sentinel-2 false colour** | The same layers over the Sentinel-2 image with NIR shown as red |
| `4` | **Final preview** | Only the roads that will ship, over Sentinel-2 RGB |
| `5` | **Graph preview** | The current chip's parent tile outline and label graph over Sentinel-2 RGB |
| `6` | **Road categories** | The labels drawn by category over the aerial imagery: large roads bold red, medium roads bold orange, small roads faded. See [Check road categories](#check-road-categories) |

**Final preview** shows how the labels will look in the training mask. It draws the `kept`, `modified` and `added` rows only, each as wide as the road is in the mask: twice its `buffer`, in metres. An `Other Road`, with a `buffer` of 5 m, draws 10 m wide, one Sentinel-2 pixel. Flags, deleted rows, chips and proposals are hidden. Use it to check that the roads sit on the road pixels. It draws as soon as you pick it, at the same place on the map. It shows saved edits only. A hand edit shows after you save the Labels layer or after the panel's next action. Your unsaved edits stay unsaved when you open it.

Use **Graph preview** to check where roads join or end in the label graph. The preview keeps the current map extent and names the tile in the legend. A dot marks a vertex with two neighbours, a square marks a dead end, and a diamond marks a junction. Hollow markers identify nodes the generator excludes from keypoints at the tile border. A crossing with no shared graph node stays disconnected.

Pan, zoom, or step to another chip in the same tile to inspect the same graph. Save a road edit or switch the road label base to see the updated graph. Opening the preview leaves unsaved edits in QGIS. If the package cannot supply the training window, the status bar gives the reason. Return to a review view to use **Pick road**, **Cut road** or the plugin's right-click actions.

### Show or hide roads and flags

The **Roads** and **Flags** checkboxes under the View buttons hide an overlay so you can see the imagery under it.

- **Roads** shows or hides **Labels**, **Raw labels**, **Reference roads** and the cyan highlight of the flag's fix.
- **Flags** shows or hides **Flags (points)** and **Flags (areas)**.

Turn **Chips**, **Tiles** and the imagery on or off in the **Layers** panel. The **Roads** and **Flags** checkboxes reflect changes you make to their layers in the **Layers** panel.

Your choice stays as you move between chips and flags and switch among views `1`, `2` and `3`. Each preview shows its own layers and greys out the checkboxes. Press `1`, `2` or `3` to return to your review layers.

Hiding a layer keeps what is selected on it. Show the layer, and the selection is there again. While **Flags** is off:

- The flag list and the panel's keys work as usual.
- The map's right-click menu skips the hidden flags.

Use **Cut road** (`C`) and **Pick road** (`P`) in a review view with **Roads** on. The right-click menu skips hidden reference roads.

**Show selection highlight** starts checked when a zone opens. Clear it to hide QGIS's selection colours and custom selection outlines on the map, so selected flags, chips and roads draw in their normal styles. Your selections stay in QGIS, the **Labels** attribute table still lists selected roads, the road tools still act on them, and the cyan fix highlight stays visible while **Labels** is visible in a review view. Check it again to bring the selection styling back at once. The setting stays as you leave it while you step through flags and chips, switch views or switch the road label base in the open zone, and starts checked again when you open another zone.

If the panel says the project has no map theme, the zone was packaged before the themes. Ask kelviy to migrate it, as [Migrate zones](migrate-zones.md) describes.

!!! note "Screenshot: the same place in the NGI aerial view and in the Final preview"

## Select and act on flags from the map

You can work with QGIS's own map tools and keep **Labels** as the active layer.

### Follow a flag selected in QGIS

When you select one flag on either Flags layer, with **Select Features by Area or Single Click**, the Flags attribute table or **Identify Features**, that flag becomes the panel's selected flag without moving the map. The panel also selects the flag's roads in **Labels**, so the **Labels** attribute table and the road tools point at them.

Selecting several flags or clearing the selection keeps the current flag. If its detector is hidden or a filter leaves it out, the panel explains why it cannot select the flag from the map.

### Select flags without selecting roads

QGIS's Select tool selects on the active layer, so with **Labels** active a drag selects roads. Click **Select flags** in the **Selected flag** section first. It makes the current flag's layer active and starts the Select tool. Then drag over the flags you want.

Point flags and area flags are on separate layers, and one drag selects on one of them. The button picks the layer of the current flag, or the point flags when there is no current flag. To select on the other layer, make a flag of that kind current and click **Select flags** again. The button has no key.

### Fix several flags at once

When many flags of one type are clearly right, such as a cluster of `stub` flags, fix them together:

1. Click **Select flags** and select the flags on the map. Hold Shift to add flags and Ctrl to remove them. Point flags and area flags are on separate layers, and the panel counts both.
2. Check the count on **Apply fix to selected** in the **Selected flag** section. The button is on from two flags. The panel's current flag is selected too, so it counts.
3. Click **Apply fix to selected**. It has no key, and `A` still acts on the current flag only. The panel saves your open hand edits, then shows what the fix changes under the button. No fix is written yet.
4. If the selection has several flag types, pick one in the list. Each type shows its count, and the list starts on the current flag's type if you selected any.
5. Check the roads highlighted in cyan. You can pan and zoom, and the confirmation stays open. To see the highlights, use a review view with **Roads** on.
6. Click **Fix N flags** to write the fixes, or **Cancel** to write none. Hand edits the panel saved stay saved.

The confirmation closes without fixing anything when you change the flag selection, edit a road or flag, switch zone or road label base, or take another review action. Click **Apply fix to selected** again to reopen it.

The confirmation says how many flags will be fixed, how many roads will be added and deleted, and why any flags are left out. The status bar reports the same after the write. When no flag can be fixed, the **Fix** button is off.

- **Skipped** flags needed no fix. They were already reviewed, come from a hidden detector, or their fix would change no road.
- **Refused** flags need you to look at them. Their roads run outside the flag, no road is drawn yet, or the road a `duplicate` would keep is no longer a road.

Both kinds stay as they were, and so do the selected flags of other types. The flag list's filters don't matter, only what you selected. `Z` takes the whole batch back, and **Undo fix** takes back one flag of it.

After the batch the map stays where it is:

- **Some flags were refused.** Exactly those flags stay selected, and the panel stays on its current flag. Click a refused flag on the map to make it current and handle it. Do this before you use another panel action, because that puts the selection back on the current flag.
- **None were refused.** If the panel's current flag is now reviewed, the panel moves to the next unreviewed flag. It stays where it is if the current flag is still unreviewed, or if **Go to next flag after an action** is off.

### Right-click menu

With **Labels** or any other layer active, right-click a flag, a reference road or a chip on the map. The menu lists every flag drawn on the map within QGIS's Identify search radius, the reference road closest to the cursor, and the chip under the cursor.

When only one flag is under the cursor, the menu offers that flag's actions:

- **Select flag #N.** Makes that flag the panel's selected flag and selects its roads in **Labels**, without moving the map.
- **Apply fix (A).** Applies the flag's fix and marks it reviewed.
- **Reject (X).** On a proposal, removes the proposed road and marks the flag reviewed.
- **Mark reviewed (V)** or **Unmark reviewed (V)** toggles the flag's reviewed state without changing a road.

When several flags overlap under the cursor, for example a point flag inside a large area flag, the menu lists one **Select** entry for each, such as **Select stub #12** or **Select missing_reference_road #40 (Reviewed)**. Point flags come first, nearest first. Areas that contain the cursor come next, smallest first, then other nearby flags by distance. Feature ID breaks ties. Choosing an entry selects that flag. The map, the flag list's filters and the flag's reviewed state stay as they were. Its actions are then on the **Selected flag** buttons.

The menu lists flags you can see on the map, even when the flag list's filters or **Hide reviewed** leave them out. A flag is left out when its layer is hidden in the **Layers** panel or its type is unticked in the layer's legend.

Flag actions from the right-click menu leave the map in place and keep their target selected. A reviewed flag turns grey and faint.

If a visible reference road is within reach, **Copy this road** copies it whole into **Labels** as `added` with the reason `additional_reference_road`. The new label keeps the mapped class and `data_source`. The map and active layer stay where they are.

**Go to chip K17** names the chip under the cursor. It makes that chip the current chip in the **Chips** section, so `]`, `[` and `H` then act from it. The map stays where it is. The item is missing when the **Chips** layer is hidden.

QGIS shows this right-click menu with **Pan Map** and **Select Features by Area or Single Click**. It does not show it with **Identify Features** or **Select Features by Polygon**.

!!! note "Screenshot: the map right-click menu open over a flag, with reviewed flags grey around it"

## Check road categories

Do the category pass once per zone, before the chip sweep. Every road's class sets its `buffer`, and so how wide it is in the training mask, and many sources mislabel large and medium roads.

1. Press `6` for **Road categories**. Only the labels show, over the aerial imagery: large roads in bold red, medium roads in bold orange and small roads faded white. Deleted and proposed rows are hidden.
2. Look over the whole zone for a road whose category is wrong, for example a main road drawn faded, or a residential street drawn bold.
3. Pick it with `P`, or select it on **Labels** with QGIS's select tools. Select every piece of a road made of several rows to fix them in one step.
4. Press `Shift+1` for large, `Shift+2` for medium or `Shift+3` for small, or click **Large**, **Medium** or **Small** in the **Categories** section. The road takes the road label base's class for that scale, and its `scale_class` and `buffer` follow:

    | Road label base | `Shift+1` large | `Shift+2` medium | `Shift+3` small |
    | --- | --- | --- | --- |
    | CDNGI | Main Road, 8 m | Other Road, 5 m | Street, 4 m |
    | Overture | primary, 8 m | unclassified, 5 m | residential, 4 m |

    A `kept` road becomes `modified` with reason `reclassified`. An `added` road stays `added` with its reason, and a `modified` road keeps its reason. A road already of that scale is left as it is, even if its class is a raw class of that scale. **Raw labels** keeps the source's class. One key press is one step for `Z`.
5. When the whole zone is checked, click **Categories done**. Progress in the **Chips** section shows `Categories done`. Click **Clear categories done** to go back to the pass.

Each road label base keeps its own **Categories done**: switching base shows the other version's pass. If you start the chip sweep with `[`, `]` or `H` before categories are done, the status bar warns you once. The sweep goes on.

A road you draw by hand starts as the small class, so check its category too.

## Check tiles chip by chip

Every kept tile is cut into 16 chips, 4 across and 4 down, stored in the **Chips** layer of the zone GeoPackage. On a full 1280 m tile, each chip is 320 m square. Chips are the unit you mark reviewed, and `progress` counts reviewed chips out of all chips in the zone.

1. Press `]` or `[` to step through the chips in the chip order. The map zooms to the current chip and outlines it in yellow on the **Chips** layer. To start from a chip you can see, right-click it and choose **Go to chip**. The map doesn't move.
2. Check the chip against the imagery. Fix any roads that need it, and act on any flags or proposals you want to accept or delete (for example from the map's right-click menu).
3. Press `H`, or click **Mark chip reviewed (H)**. The chip turns see-through green. The panel marks every unreviewed flag assigned to the chip and rejects every pending proposal assigned to it, including one whose flag you already marked reviewed. A flag outside the kept tiles belongs to its nearest chip. Flags you already reviewed keep their original annotator. The status bar reports the counts, such as `Chip K17 reviewed: 9 flags, 2 proposals rejected`.
4. Press `]` to move to the next chip.

The **Chip order** list sets the order `]` and `[` follow, across the zone's whole chip grid:

- **Rows:** west to east along each row of chips, and each row starts again from the west. The rows go north to south.
- **Snake rows:** the default. It goes west to east along the first row of chips, then east to west along the next, so each step goes to a neighbouring chip.
- **Columns:** north to south down each column of chips. The columns go west to east.
- **Snake columns:** north to south down the first column of chips, then south to north up the next.

Chips of dropped tiles don't exist, so the order skips them. The flag list follows the same order. The panel remembers your choice in your own QGIS settings, not in the zone, so it stays after QGIS restarts and doesn't change a teammate's order.

Each chip has a name, such as `K17`, read like a square on a chess board. The letters name the column, counted from the west: A to Z, then AA, AB and on. The number names the row, counted from 1 at the north. Both count over the zone's whole tile grid, dropped tiles included, so a name always points to the same ground, and some names are missing where tiles were dropped. The map labels each chip with its name, and the panel shows it next to the tile, for example `Chip K17 of tile r4_c2.` when you step to it. To send a teammate to a chip, give them its name. They type it in the search box, as [Find a label a report names](#find-a-label-a-report-names) describes.

Pressing `H` again on a reviewed chip unmarks only the chip (`Chip K17 unmarked.`). Flags and proposals inside it stay as they were. To take back the whole chip mark, with the flags it reviewed and the proposals it rejected, press `Z` straight after it.

!!! note "Screenshot: a tile cut into 16 chips, the first few washed green as reviewed"


## Check the fix before you press `A`

On a flag, the **Proposed fix** box says what `A` does to the labels, for example `Apply fix deletes 2 road rows as duplicate.` The rows it changes are drawn in cyan on the map. Check them against the aerial imagery before you press `A`. On a flag whose fix you already applied, the box says what the fix did, and **Undo fix** is on.

If the fix is wrong, do not press `A`. Fix the labels by hand, or leave them when there is no defect, and press `V`.

## Proposals

A proposal is a flag that comes with a road, drawn as a dashed magenta line in the labels layer. There are two kinds:

- **`gap`**: a pink diamond at a road end that dangles within 30 m of another road. The connector runs from the dangling end to the other road.
- **`additional_reference_road`**: a red area where the reference source has a road and the labels have none within 15 m. The proposed road is the reference road's missing stretch, joined to the label road at each end that lies near one.

Look at the aerial imagery under the dashed line. Decide whether the road is there.

- **The road is there.** Press `A`. The dashed line becomes a road with `status = added` and the flag type as its reason. A reference road keeps its source as `data_source`, `overture` or `cdngi`, which records where it came from. It takes the road label base's default road class. Where the road ends in the middle of another road, that road gets a new vertex, so the road graph joins there. The other road keeps its status.
- **No road is there, or it is a faint vehicle track.** Press `X`. The dashed line is removed from the labels layer. (Marking the chip reviewed with `H` also rejects any pending proposal left in that chip.)
- **The road is there, but not along the line.** Draw the right road by hand with `L`, then press `V`. The dashed line stays as a proposal.

!!! note "Screenshot: the panel on a gap proposal, with the dashed magenta connector selected on the map"

## Flags

The panel names the flag type. Each type has its own colour and marker on the map. Press `A` to apply the fix the **Proposed fix** box names. Press `V` when there is no defect, or when you fixed it by hand.

To fix a flag by hand, edit the labels first, then press `V`, or `A` for an `additional_reference_road` flag with no proposal. The panel saves your edit before it writes. [Clean by hand in QGIS](clean-by-hand.md) shows how to keep, modify, add and delete a road.

### `stub`

A red circle at the dead end of a branch shorter than 30 m.

- **A stub is a defect.** Press `A`. Every row of the branch gets `status = deleted` and `reason = stub`. The panel lists the label rows it deleted.
- **The road really ends there.** Press `V`.

!!! warning "A stub can delete the far piece of a split road"
    `A` deletes every road row whose `raw_id` the flag names. When you split a road in QGIS, both pieces keep the same `raw_id`. If you split this branch's road earlier, check the other piece after you press `A`.

!!! note "Screenshot: the panel on a stub flag, with the red circle selected at the dead end"

### `duplicate`

A purple square at the middle of a road row that lies within 10 m of one other row over most of its length.

- **The two rows are one road.** Press `A`. The row the square sits on, the covered one, gets `status = deleted` and `reason = duplicate`. The other row stays. Check the highlighted row first.
- **The rows are two carriageways of one dual road.** Press `V`.

### `crossing`

A brown triangle where two roads cross at a point that is not a vertex of both.

- **The roads meet at a junction.** Add a shared vertex at the crossing by hand. Set each road you added the vertex to `modified` with `reason = crossing`, then press `V`. The fix is the junction itself, which is why `crossing` is a `modified` reason.
- **One road is a bridge or an underpass.** Press `V`.

### `additional_reference_road`

A red area where the reference source has a road and the labels have none within 15 m.

Most of these flags are proposals: see [Proposals](#proposals). A flag placed before the detector proposed roads has no dashed line:

- **The aerial imagery shows a road.** If the line in **Reference roads** or **Reference roads (all classes)** matches the imagery, copy it through the panel (select it and press `O`, or right-click it and choose **Copy this road**). Otherwise press `L` and draw it from the aerial imagery: click each vertex, right-click to finish, then click **OK** in the form, which starts on `reason = additional_reference_road`. Then press `A`. Never copy-paste or trace the reference geometry by hand outside the panel.

    `A` is refused until an `added` or `modified` road meets the flag's area, and the panel says so in red. An existing road you reshaped onto the missing road counts too.
- **No road is there, or it is a faint vehicle track.** Press `V`.

### `missing_reference_road`

A purple area over a stretch of label with no reference road within 15 m.

- **No road is there.** Press `A`. The named rows that lie wholly inside the area get `status = deleted` and `reason = missing_reference_road`. A row that runs outside the area stays. Check what is left.
- **The road is there, but the label is off to one side.** That is a misalignment. Move the road by hand, then press `V`. Do not press `A`, because it deletes the road.
- **The label matches the road.** Press `V`.

If none of the named rows lies wholly inside the area, `A` writes nothing. The panel shows the refusal in red and tells you to split the road by hand. Cut the road at the area's edge with `C`, then press `A` again, so the piece inside is deleted.

!!! note "Screenshot: the panel on a missing_reference_road flag, with the purple area outlined in yellow"

### `invalid_car_reference_road`

A brown area over a stretch of label where the only reference roads within 15 m are ones no car drives on, such as a track or a footway. On CDNGI the checked labels are `Other Road`. On Overture they are `unclassified` and `residential`, and the CDNGI roads no car drives on are `Footpath`, `Track` and `Slipway`.

- **It is a faint vehicle track or a footpath, not a road.** Press `A`. The named rows that lie wholly inside the area get `status = deleted` and `reason = invalid_car_reference_road`. A row that runs outside the area stays. Check what is left.
- **A car can drive it.** Many gravel roads in rural zones are tagged as tracks. Press `V`.

If none of the named rows lies wholly inside the area, `A` writes nothing. Cut the road at the area's edge with `C`, then press `A` again.

### Temporal mismatch

When the road is in the aerial imagery and not in the 2020 Sentinel-2 imagery, or the other way round, the Sentinel-2 imagery decides. Press `1` for Sentinel-2 RGB or `3` for Sentinel-2 false colour, then `2` to go back to the aerial imagery.

## Keys

| Key | Item | What it does |
| --- | --- | --- |
| `A` | Proposal or flag | Apply fix, and mark reviewed. A proposed road becomes an added road. On a `stub`, `duplicate`, `missing_reference_road` or `invalid_car_reference_road` flag, it deletes the roads the **Proposed fix** box names |
| `X` | Proposal | Reject, and mark reviewed. The proposed road is removed |
| `V` | Proposal or flag | Mark reviewed, or unmark a reviewed one. Changes no road |
| `,` | Any | Previous flag in the flag list |
| `.` | Any | Next flag in the flag list |
| `1` `2` `3` `4` `5` `6` | Any | Switch the view. See [Switch the view](#switch-the-view) |
| `Shift+1` `Shift+2` `Shift+3` | Any | Make the picked roads large, medium or small. See [Check road categories](#check-road-categories) |
| `[` | Any | Previous chip in the chip order, zooms to it and outlines it in yellow |
| `H` | Any | Mark the current chip reviewed (closing its unreviewed flags and rejecting pending proposals), or unmark the chip. See [Check tiles chip by chip](#check-tiles-chip-by-chip) |
| `]` | Any | Next chip in the chip order, zooms to it and outlines it in yellow |
| `Z` | Any | Undo the panel's last action. See [Saving and undo](#saving-and-undo) |
| `Shift+Z` | Any | Redo the last action you undid |

Each key also has a button in the panel. **Undo fix**, **Select flags** and **Apply fix to selected** are buttons only. A key that does not fit the current item writes nothing, and the panel says so, for example "X does not apply to a flag." `R`, `N`, `Q`, `T`, `G`, `J` and `F` do nothing. No key uses Ctrl, Alt or Meta, so QGIS gets those, and ++ctrl+z++ stays QGIS's undo.

### The keys need the panel to have focus

The focus badge sits at the far right of the QGIS status bar. Green **In Focus** means review shortcuts are active. Grey **Out of Focus** means QGIS has the keys, for example after you click the map. **Typing** means you are in a panel text field such as the flag list or search. Click the badge to return to **In Focus**.

While the panel has focus, its shortcuts take priority. The QGIS shortcuts `S` for snapping and `T` for tracing still work with panel focus. The panel's **Snapping** button follows `S`.

## Edit roads from the panel

The buttons in the **Selected roads** section cut a road and delete or keep a piece of it, without QGIS's editing toolbars. They edit the **Labels** layer and turn editing on for it.

| Key | Button | What it does |
| --- | --- | --- |
| `C` | Cut road | Click a road on the map to cut it in two at that point |
| `P` | Pick road | Click a road piece on the map to select it |
| `D` | Delete piece | Set the picked piece to `deleted`, with the reason in the **Delete reason** list |
| `K` | Keep piece | Make a deleted piece a road again |
| `L` | Draw road | Start QGIS's **Add Line Feature** on **Labels**. The form starts on the reason in the **Add reason** list, and you can pick another `added` reason in it |
| `O` | Copy to labels | Copy every road selected on **Reference roads** or **Reference roads (all classes)** whole into **Labels** as `added` (`additional_reference_road`), mapping its class and recording `data_source` |
| `B` | Replace area | Drag a box on the map. Label roads that touch it become `deleted` and the **Reference roads** that touch it or run along a deleted road come in as `added`, all with reason `replaced`. See [Replace an area](#replace-an-area) |

To delete part of a road:

1. Press `C`, then click the road where the part you want to delete starts. The road is cut in two there, and the panel switches to **Pick road**.
2. Click the piece you want to delete. It is selected.
3. Check the **Delete reason** list. On a `stub`, `missing_reference_road` or `invalid_car_reference_road` flag, it starts on that reason.
4. Press `D`. The piece becomes `deleted` with that reason. The rest of the same raw road still lies on its raw road, so it stays `kept`.

To cut out a middle part, cut the road twice, once at each end of the part.

`K` undoes a delete. A piece with no raw road becomes `added`, with the reason in the **Add reason** list. Any other piece becomes `kept` with no reason. If you had reshaped the piece before you deleted it, set it back to `modified` with its reason in the form.

After you click on the map, focus goes back to the panel, so `K` and `D` work straight away. The edits go into QGIS's edit buffer. ++ctrl+z++ undoes each cut, delete or keep, and the panel saves them before your next action. To stop cutting or picking, choose another map tool, such as **Pan Map**.

A cut works only on a road, not on a deleted or proposed row. A click on a road's end cuts nothing, and the panel says so.

To copy one or more reference roads into **Labels**:

1. Either select the roads on **Reference roads** or **Reference roads (all classes)** and press `O` (or click **Copy to labels**), or right-click one reference road on the map with **Labels** active and pick **Copy this road**. Select on one of the two layers at a time.
2. Each road is copied whole as an `added` row with `reason = additional_reference_road`, `data_source` set to the reference source (`overture` on CDNGI, `cdngi` on Overture), and its `road_class`, `scale_class` and `buffer` mapped into the zone's road label base. Existing rows in **Labels** are untouched.
3. Copying a reference road that was already copied from the same layer into this zone is refused, and the panel shows the error in red without writing anything. The two layers hold the same kept roads, so don't copy a road from one layer that you already copied from the other.

### Replace an area

Where the reference roads are better than the labels over a whole area, for example at a highway intersection, replace the area in one go instead of deleting and copying road by road:

1. Press `B`, or click **Replace area (B)**. The map switches to a box tool.
2. Drag a box over the area and release the mouse. A click without a drag does nothing.
3. Every `kept` or `modified` road in **Labels** that touches the box becomes `deleted` with reason `replaced`, as a whole road, even where it runs far outside the box. Every road in **Reference roads** that touches the box, or has at least half its length inside the road buffer of a deleted road, is copied in whole as `added` with reason `replaced`, with its `data_source` and mapped class, as `O` copies it.
4. The status bar says how many roads were deleted, added and skipped, and the map tool you had before comes back.

The box leaves `added` roads alone, yours or another annotator's, and never takes roads from **Reference roads (all classes)**. A reference road that was already copied is skipped. A box with nothing to replace writes nothing, and the panel says so. `Z` undoes the whole replace in one step, and `Shift+Z` redoes it.

**Reference roads (all classes)** is hidden at start. Turn it on in the **Layers** panel to see every road of the reference source, including the classes **Reference roads** leaves out, such as tracks, footpaths and service roads. Those are drawn as an ivory dashed line with a dark outline. If the imagery shows that one of them is a real car road, copy it as above. It takes the default class of your road label base, `Other Road` on CDNGI or `unclassified` on Overture, unless the reference class maps to another. If the class is wrong, fix it in the form.

Copying goes straight through the review service, so the panel saves your unsaved hand edits first and reloads **Labels** afterwards without moving the map. Never copy-paste or trace reference roads by hand outside the panel, because that drops the `data_source` attribution and copy log.

**Buildings** is hidden at start. Turn it on in the **Layers** panel to see Overture buildings under the labels. A row of houses along a faint line is good evidence of a road. The layer is read-only, snapping never uses it, and it stays on or off when you switch view. Buildings are only for looking. Never draw a label from them.

!!! note "Screenshot: the Edit roads buttons, and a road cut in two with one piece picked"

## Saving and undo

Before it writes each flag action or chip review, the panel saves every unsaved edit on the zone's layers. The layers stay in edit mode. After the write, the panel reloads the layers, so an accepted connector shows as a road, and a reviewed chip turns green, at once. You can edit between items without pressing **Save Layer Edits**.

There are two undos, and each takes back only its own changes:

| Undo | Takes back | Where it works |
| --- | --- | --- |
| ++ctrl+z++ | Your hand edits in a layer: cuts, deletes and keeps from the road tools, drawn roads, attribute changes | Anywhere in QGIS, while the edit is unsaved |
| `Z`, or the **Undo** button | The panel's actions: Apply fix, Apply fix to selected as one step, Reject, Mark or unmark reviewed, Undo fix, a chip mark or unmark, Copy to labels, Replace area, a reclassification, and Categories done or its clearing | While the panel has focus |

!!! warning "An action clears QGIS's undo history"
    Saving clears QGIS's undo history for those layers. After an action, Ctrl+Z cannot undo an edit you made before it, and `Z` cannot either: it takes back only the panel's own actions.

If QGIS cannot save your edits, the panel writes nothing and shows QGIS's errors in red. The panel saves layer by layer, so one layer can be saved before another fails.

Every write records your computer account's full name as the annotator. If the account has no full name, the panel refuses to write and says so. [Setup](setup.md) shows how to set one.

To take back the panel's last action, press `Z` or click **Undo**. The button names the action, for example **Undo: chip K17 reviewed**, and is greyed when there is nothing to undo. Press `Z` again for the action before it. `Shift+Z`, or **Redo**, puts the last undone action back. A new action clears what you could redo.

Undo puts every row the action wrote back as it was: the roads, the flag's or chip's **reviewed** and annotator, and the logs. Then the panel goes back to that flag or chip.

The panel refuses an undo, writes nothing and names the rows when you changed one of them after the action, for example `Cannot undo apply fix on #12: label 341 changed since, by hand or in QGIS. Nothing was written.` Undo that hand edit with Ctrl+Z, or set the row back yourself, then press `Z` again.

The panel's undo history lasts until you open another zone, switch the road label base or restart QGIS. It is not saved in the zone.

To undo the fix of an older flag, without undoing the actions after it:

1. Pick the flag in the flag list, or press `,` until you reach it. Or select the flag on the map, or right-click it and choose **Select flag #N**, or its **Select** entry when flags overlap.
2. Click **Undo fix**.

A road the fix deleted comes back, and a connector you accepted turns back into a proposal. A proposal you rejected, either with `X` or by marking its chip reviewed with `H`, comes back too. A road you edited in QGIS after the fix keeps your edit. A road another flag's fix also deleted stays deleted. The flag stays reviewed. Press `V` to unmark it.

`A` on a rejected proposal accepts it, and `X` on an accepted one rejects it, each undoing the other first.

`,`, `.`, `[`, `]`, the filters, the chip order and the flag list write nothing.

After a flag action, the panel goes to the next flag that is not reviewed. The exception is an action from the map's right-click menu, where the panel stays on that flag and the map does not move. After the last one, the panel goes to the first flag that is not reviewed, or says that every flag listed is reviewed.

On the map, a reviewed flag is grey and faint, and its label reads, for example, "#12 stub · reviewed".
