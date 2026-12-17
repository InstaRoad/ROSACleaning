# Practice with the QGIS plugin

Review a road gap, check what the training data will contain, and finish a chip. The practice zone has two kept tiles and six flags. Its roads and imagery are synthetic, so the exercises tell you which decisions to make.

## Open the practice zone

1. Install and enable **ROSA review queue** in QGIS. Set your account's full name so the plugin can save your actions. Follow [Setup](setup.md).
2. Download and unzip the [practice zone](../assets/review-tutorial/practice-zone.zip). Open its `.qgs` file in QGIS. To start over, extract a fresh copy of the ZIP file into another folder.
3. Find the **ROSA review queue** panel on the right. If it is closed, select **Plugins > ROSA review queue > Review queue panel**.
4. Check that **Road label base** shows **CDNGI**. This is the version you will edit. The sample also contains an Overture version for comparison.
5. Click the focus badge at the far right of the QGIS status bar. When it reads **In Focus**, press `1` to open **Sentinel-2 RGB**. The synthetic image appears under the roads and flags.

If a shortcut types into a field or triggers a QGIS command, click the focus badge again. You can also use the panel buttons.

## Inspect a proposed connector

1. In **Flags**, set **Scope** to **Zone** and **Type** to `gap`. The list shows three gap proposals.
2. Select **#3 gap (proposal)** in the flag list. The map zooms to a 20 m gap between two ends of the same street.
3. Read **Proposed fix** under **Selected flag**. It says **Apply fix adds the proposed road as gap. Reject removes it.** The cyan highlight shows where the connector will go.
4. In **View**, clear **Show selection highlight**. The selection colours disappear while the cyan fix highlight stays visible. Check **Show selection highlight** again.
5. Clear **Roads** and **Flags** to see the imagery beneath the overlays. The flag stays selected in the list. Check **Roads** and **Flags** again before you continue.

On a real zone, use **NGI aerial** (`2`) to judge alignment. Use the Sentinel-2 views (`1` and `3`) to check whether a road was present in 2020 when the imagery dates disagree.

![Flag 3 selected, with its cyan connector between two street ends and the proposed fix in the review panel.](../assets/review-tutorial/gap-proposal.png)

## Accept the connector and check both previews

1. With flag **#3** selected, press `A` or click **Apply fix**. The plugin saves the connector as an added road and moves to the next unreviewed gap. The status bar confirms the fix.
2. Press `Z` to undo the action. The connector returns to a pending proposal. Press `Shift+Z` to restore the accepted road.
3. Select **#3** again in the flag list. Press `4` for **Final preview**. The saved connector closes the gap in the yellow road mask preview. Flags and other review overlays disappear.
4. Press `5` for **Graph preview**. The map stays in place. Look for the edge joining two round vertices across the former gap. The legend names the current chip's parent tile. Zoom out to find squares for dead ends and diamonds for junctions.
5. Press `1` to return to the review view. Your road overlays and selection colours return.

![Graph preview around the former gap, with an edge across it and the tile and node types in the legend.](../assets/review-tutorial/graph-preview.png)

## Review two more flags

1. Select **#1 gap (proposal)**. The highlighted connector crosses between two separate carriageways. Press `X` to reject it. The proposal disappears and its flag is marked reviewed.
2. In **Flags**, set **Type** to **Any flag type**. In **Search**, type `flag 4` and press Enter. The panel selects a `stub` flag at the end of a short branch.
3. Treat the branch as a real road for this exercise. Press `V` to mark the flag reviewed while keeping the road. Check **Hide reviewed** in **Flags**. The reviewed entry drops out of the list.
4. Clear **Hide reviewed** and search for `flag 4` again. The panel shows **Reviewed** for the flag and **kept** for the selected road.

You can also right-click a visible flag with **Pan Map** to see its actions. If flags overlap, choose the flag's **Select** entry, then use the buttons under **Selected flag**. See [Select and act on flags from the map](review-with-plugin.md#select-and-act-on-flags-from-the-map).

## Finish the chip

1. In **Chips**, choose **Snake rows** in **Chip order**. Press `]` to go from chip `A1` to chip `B1`, both in tile `r0_c0`. The map zooms to the chip you selected, with a yellow outline around it.
2. Set **Scope** to **Current chip**. The flag list shows the reviewed gap **#3**. On a real zone, check the whole chip for defects before closing it.
3. Press `H` or click **Mark chip reviewed**. The chip turns green and the reviewed chip count increases. This action also marks any remaining flags in that chip reviewed and rejects its pending proposals.
4. Press `]` to move to the next chip. Press `[` to return. Chip `B1` still shows as reviewed.
5. Close and reopen the project. The review progress is still there because the plugin saved each review action in the zone GeoPackage.

## Try the road tools

1. With **Roads** on in the review view, find `flag 4` again. Scroll to **Layout** and click **Split**. The **Labels** attribute table opens under the panel with the selected road listed.
2. Click **Pick road** (`P`) under **Selected roads**, then click the short branch on the map. Its feature ID appears in the panel. To practise cutting on this copy, press `C` and click partway along a road. The plugin splits the road and switches to **Pick road**.
3. Select **Labels** in the QGIS **Layers** panel. Select **Edit > Undo** to undo the cut before taking another review action. Cuts and other hand edits use QGIS undo while unsaved. Panel review actions save open edits first and use `Z` for their own undo history. See [Saving and undo](review-with-plugin.md#saving-and-undo).

On a real zone, use the [plugin guide](review-with-plugin.md) for flag decisions, map actions, and road tools such as drawing a missing road or copying a reference road. Follow [Hand back your zone](hand-back.md) when you finish your assigned zone.
