# Review queue

How the review core in `sentinel2data.cleaning.review` lists a zone's flags in chip order, steps an annotator through them and the chips, and writes each action into the zone GeoPackage. `sentinel2data.cli progress` reports how far each zone has got.

See the [review guide](../guides/review-with-plugin.md) for the QGIS workflow and the [detectors explainer](detectors.md) for how flags are created.

## Core idea

Each kept tile has 16 chips, and the flag list follows the same order as the annotator's chip sweep. The list can show the whole zone or one chip, and it can filter by flag type or hide reviewed flags. The annotator can act on one flag, fix several flags of one type together, or review a chip to close its remaining flags and reject its pending proposals. The GeoPackage records each change and the current chip and flag so review can resume after reopening the zone.

## How it works

1. **Order the chips.** `order_chips` sorts the chips by their stored `grid_row` and `grid_col`. Choose rows, columns, or either pattern with alternating direction. Snake rows is the default. Dropped tiles leave gaps in the sweep.
2. **Build the flag list.** `build_queue` reads the flags, tiles and chips. It sorts flags by their assigned chip, then north to south, then west to east, then by fid. The list excludes flags from hidden detectors and applies the [queue filters](#filters-and-hidden-detectors).
3. **Find the current flag.** `current_item` is the stored flag position when that flag is in the list. Otherwise it is the first flag not reviewed, or None when all are.
4. **Give its extent.** Each flag item carries a map extent: the flag's bounds grown by `FLAG_MARGIN_M`, 50 m, on every side. Each chip item carries the chip's own bounds.
5. **Act on a flag.** Apply fix or Reject changes the labels and marks the flag reviewed. Mark reviewed changes only the flag. Undo fix restores the label changes from the logs. The write records the annotator. [The fix preview](#the-fix-preview) shows the affected rows.
6. **Move through the list.** `go_previous_flag` and `go_next_flag` step through the filtered list. `select_flag` stores the selected flag. Direct search can select any flag in the zone. After an action, the service calls `go_past` to select the next unreviewed flag, or falls back to the first unreviewed flag. An action sent with `stay` keeps the flag selected even if a filter excludes it.
7. **Step through and review chips.** `go_previous_chip`, `go_next_chip` and `go_to_chip` store a chip position independently of the flag position. `go_to_chip` takes a chip fid or, through the service, a chip name such as `K17`. Without a stored position, the current chip is the first unreviewed chip or the first chip when all are reviewed.
8. **Report progress.** `progress` counts reviewed chips out of all chips and reviewed flags out of flags from visible detectors. The chip count is the headline number. It also says whether the [category pass](#the-category-pass) is done.

## Chips and flag assignment

Each kept tile has 16 polygon rows in `chips`. Each row holds its place on the zone's chip grid, `grid_row` and `grid_col`, and its chip name, such as `K17`, in `chip`. The grid counts every tile, dropped and untiled ones too, so the names of a zone have gaps.

- **The representative point determines the chip.** `_assign_chips` uses a Shapely spatial index to find the chip closest to each flag's representative point. A point inside a chip has zero distance to it.
- **Ties follow grid row, then grid column.** This applies on shared boundaries and between equally distant chips. The annotator's chip traversal order has no effect on assignment.
- **Zones without chips.** A zone without kept tiles has no chips. Its flags stay in the zone list with an empty `chip_fid`.
- **Marking a chip reviewed.** In one SQLite transaction, `set_chip_reviewed` marks the chip and its unreviewed visible flags with the annotator, and rejects pending proposals from visible detectors. A proposal can still be pending after someone marked its flag reviewed with V. The chip mark rejects that proposal and keeps the flag's original annotator. If a flag changed since the read, the entire write rolls back.
- **Chip review returns two counts.** `ChipReview` counts the flags it newly marked and the proposal rows it removed.
- **Unmarking a chip.** The panel clears the chip's `reviewed` field and keeps its annotator. The QGIS project makes the field read-only so chip review runs through the panel.

## The category pass

Before the chip sweep, the annotator checks every road's class across the zone. `reclassify` takes label fids and a scale, `large`, `medium` or `small`, and gives each row the road label base's added-road class of that scale. `scale_class` and `buffer` come with the class, so the mask width follows.

- **The status depends on the row.** A `kept` row becomes `modified` with reason `reclassified`. An `added` row stays `added` and keeps its reason, so it still says where it came from. A `modified` row keeps its reason and takes `reclassified` only if it had none. Every changed row takes the annotator.
- **Only roads.** A `proposed` or `deleted` row, or a fid not in `labels`, refuses the whole request with nothing written. `NotARoad` names each row and its status.
- **A row already of that scale is left alone,** whatever its class. It is not stamped, and a request that changes nothing adds no undo step.
- **One request, one transaction.** Several fids, such as every piece of a long road, change together and undo together.
- **Raw labels keep the source's class.** The comparison with the baseline still shows the change.
- **"Categories done" is one row per zone version.** The packager writes `category_pass` with `done = False`. `set_categories_done` sets or clears it with the annotator and time, and `progress` reports it. A set pass counts as cleaning work, so `build-zones` refuses to overwrite it.

## Which rows Apply fix deletes

`DELETING_FLAG_TYPES` holds `stub`, `duplicate`, `missing_reference_road` and `invalid_car_reference_road`. Each is also a deleted reason in the contract, and the deleted rows take the flag type as their reason. Only road rows count, meaning rows with status `kept`, `modified` or `added`, and only rows whose `raw_id` is in the flag's `raw_ids`.

- **`stub` deletes every named row.** A stub flag names the rows of one short branch, so all of it goes.
- **`duplicate` deletes the covered row.** A duplicate flag names two raw rows and sits at the middle of the covered one. `_deleted_raw_ids` picks the raw row in `raw_labels` whose middle is nearest the flag point. The other row can run through that point too, when it is too short to be the covered row, so the distance to the row itself would not tell them apart. Every road row with that `raw_id` is deleted, and the other row stays.
- **`missing_reference_road` and `invalid_car_reference_road` delete only the named rows that lie wholly inside the flag area.** `AREA_DELETING_FLAG_TYPES` lists them. The reference-source detector names every row that holds an unmatched stretch. A long road whose unmatched stretch is a short part of it is named too, and deleting it whole would delete road that Overture does match. So a row that runs outside the area stays `kept`.
- **Apply fix on `additional_reference_road` accepts its proposal.** Since KEL-98 the detector proposes the reference road, so Apply fix adds it, as for a gap. A flag with no proposal, placed before KEL-98 or whose proposal was removed, still needs a drawn road: `apply_fix` refuses with `NoRoadDrawn` unless an `added` or `modified` label row meets the flag's area. The message says to draw the road by hand, or to mark the flag reviewed if there is no road. A reshaped existing road counts, so a `modified` row that only grazes the area passes too.
- **Nothing deletable is refused.** If a `missing_reference_road` or `invalid_car_reference_road` flag names road rows but none lies inside its area, `apply_fix` writes nothing and raises `NothingToDelete`. Its message says to split the roads by hand at the area's edge, then apply the fix again.
- **Rows already deleted are skipped.** A named row that is no longer a road keeps its own `reason` and `annotator`. If every named row is already deleted, Apply fix marks the flag reviewed and deletes nothing.
- **Other types change no label.** On a `crossing` flag, or a `gap` flag with no proposal, Apply fix only marks the flag reviewed.

## Proposals

A proposal is a flag whose `proposal_fid` points at a `status = proposed` row in `labels`. The gap detector writes a connector line, and the reference detector writes the reference road an `additional_reference_road` flag finds missing, with the reference source as its `data_source`. `cleaning/proposals.py` changes `labels` in the same transaction as the flag.

- **Apply fix accepts it.** The `proposed` row becomes `status = added` with the flag type as reason, `gap` or `additional_reference_road`, and the annotator. A `proposed` row has no reason until then. Its geometry, class, `data_source` and fid stay the same.
- **Accepting also adds vertices.** The road graph that `generate` builds joins lines only at shared vertices. A connector end that lies within 1e-6 m (`ON_ROAD_M`) of a road row, but not on one of its vertices, is inserted into that row as a new vertex, on its nearest segment. Z is interpolated when the row has Z. The row keeps its status, reason and annotator. The vertex lies on its line, so a `kept` row still has the raw road's line. Only the connector is the added road.
- **Reject removes the `proposed` row** from `labels`. Reject is refused on a flag that is not a proposal.
- **Apply fix and Reject replace each other.** Apply fix on a rejected proposal first brings its row back, and Reject on an accepted one first sets it back to `proposed`.
- **Mark reviewed leaves the row `proposed`.** The annotator can draw the fix by hand.
- **A row changed in QGIS is left alone.** If the proposed row is no longer `proposed` when the action is written, the flag is marked reviewed and `labels` is not touched.
- **Re-running `detect` leaves acted-on proposals alone.** A reviewed flag, or one with an annotator, is never replaced, and its `flag_key` stops the same gap getting a new flag. After an accept, the gap is closed, so the detector does not find it again.
- **The zone counts as cleaning work.** A reviewed chip, a reviewed flag, a flag with an annotator and an `added` row all stop `build-zones` without `--overwrite`.

## The fix preview

`fix_preview` reads the flag, the labels and the logs, writes nothing, and returns a sentence and the labels fids that Apply fix changes. The review service sends it with every flag item, and the plugin shows both.

- **A deleting flag** names the rows `_fix_rows` picks, for example `Apply fix deletes 2 road rows as duplicate.` A flag that `NothingToDelete` would refuse says so, with the refusal's message. A flag whose named rows are all deleted already says Apply fix deletes nothing.
- **A proposal** names its `proposed` row and its reason, and its data source when it has one: `Apply fix adds the proposed road as additional_reference_road, data source overture. Reject removes it.` A proposal changed in QGIS says Apply fix and Reject change no label.
- **A flag whose fix is applied** names what the fix did: the rows its deletion log holds, or the accepted row, and says Undo fix puts it back. A rejected proposal says Reject removed its road.
- **Any other flag**, `crossing` or an `additional_reference_road` flag with no proposal, names no row and says to fix it by hand.

## Undo fix

`reviewed` cannot say whether a fix is applied: an annotator can unmark a fixed flag, and Mark reviewed fixes nothing. So the logs say it. A flag's fix is applied when `flag_deletions` holds rows for it or `proposal_rows` holds an accepted row for it. A proposal is rejected when `proposal_rows` holds a removed row for it. `_logged_fixes` reads this, and the queue items carry it as `fix_applied` and `rejected`.

- **Each deletion is logged.** When Apply fix deletes a row, the same transaction writes the row's previous `status`, `reason` and `annotator` to the `flag_deletions` table, keyed by flag fid and labels fid.
- **Undo puts the row back as it was.** `undo_fix` restores the logged values and drops the log rows. A `kept` row goes back to `kept` with no reason. A `modified` row goes back to `modified` with its own reason and annotator. The flag keeps its `reviewed` and takes the annotator.
- **A row changed since stays.** Undo restores a row only while it is still `deleted` with the flag type as reason. A row someone edited in QGIS after the deletion keeps its edit.
- **A row another flag's fix also deletes stays deleted.** When Apply fix finds a named row already deleted by another flag's fix, it logs the row for itself too, with the values from before that first fix. Undoing either flag then leaves the row `deleted`, now with the other flag's type as reason and its annotator. Undoing the second flag too puts the row back.
- **Proposal edits are logged too.** `proposal_rows` keeps the whole proposed row, as JSON, for each accept or reject. `connector_vertices` keeps one entry per vertex an accept added, by flag fid, labels fid and point. A proposal rejected when its chip is marked reviewed logs its row in `proposal_rows` in the same way, so `undo_fix` puts it back too.
- **Undoing a proposal puts it back.** A rejected row is inserted again with its old fid. An accepted row goes back to `proposed` while it is still `added` for the flag type. Each vertex the accept added is removed from its road.
- **Accepts on one road are undone one vertex at a time.** Two connectors can end on the same road. Undoing the first removes only its own vertex. If another accepted connector, one whose `proposal_rows` entry is not removed, ends exactly on the vertex being removed, the vertex stays and its log entry moves to that connector's flag. An earlier version restored whole-row snapshots instead. On four real zones, undoing in a different order from the accepts left extra vertices.
- **Undo fix on a flag with nothing logged is refused** with `NoFixToUndo`.
- **Repeating a fix or rejection.** If the flag was unmarked, repeating its action marks it reviewed again with the current annotator. It leaves the previous label changes in place.
- **Concurrent writes are kept.** The flag `UPDATE` requires `reviewed` and `annotator` to be the ones just read, otherwise it raises `FlagChangedSinceRead` and writes nothing. In the same way, each label `UPDATE` requires the row to still be a road, so a row deleted in QGIS after the read keeps its own reason and annotator.

## Bulk Apply fix

`bulk_apply_fix` applies the fixes of several flags of one type in one transaction. It takes the flag fids and the type, and refuses a fid of another type. `_sort_flags` first sorts the flags into three groups, without writing. The answer lists the fixed fids, the label fids added and deleted, and each skipped or refused fid with its reason.

`preview_bulk_fix` gives the same answer and writes nothing. Both use `_plan_bulk_fix`, so on an unchanged zone the write does what the preview said. The write plans again under its lock, so a change in between can alter the result. The plugin shows the preview as a [confirmation](review-plugin.md#details-that-matter).

- **Fixed.** The flag is unreviewed, comes from a visible detector, and its Apply fix adds or deletes at least one road. The write marks it reviewed.
- **Skipped.** The flag is already reviewed, comes from a hidden detector, has its fix applied or its proposal rejected, or its fix would change no road. A `crossing` flag is always skipped. Single Apply fix would mark such a flag reviewed. The batch leaves it alone, so it doesn't look like finished work.
- **Refused.** Single Apply fix would refuse it with `NothingToDelete` or `NoRoadDrawn`, or it fails the duplicate check. The rest of the batch is still written.
- **The duplicate check.** A `duplicate` is refused unless at least one label row of the road it keeps is still a road. Deletions by earlier flags in the batch count, so a batch never deletes both copies. Single Apply fix has no such check.
- **Flags run in flag list order,** whatever order they were selected in. The annotator's list filters don't apply.
- **Two flags can delete the same road.** Except in the duplicate check, each flag is judged on the labels as they were before the batch. Both flags are fixed and both log the deletion, and the answer counts the road once.
- **The zone is read once.** The core reads the flags, logs and labels for the whole batch under the write lock. An error, including `FlagChangedSinceRead`, writes nothing.
- **Undo fix works on one flag of a batch,** because each flag has its own log rows.
- **A batch that fixes nothing writes nothing.** It leaves the flag position as it was too, and the panel stays on the current flag.
- **After a fix, the service sets the position.** The core leaves it alone. The request names the panel's current flag as `current_fid`. When no flag was refused, the request has no `stay` and that flag is reviewed, `go_past` moves to the next unreviewed flag. Otherwise the service stores the current flag, even one a filter leaves out.

## Filters and hidden detectors

- **Filters intersect.** Choose the whole zone or current chip, any flag type or one type, and whether to hide reviewed flags.
- **Chip scope follows the chip position.** Moving to another chip updates the listed flags. Selecting a flag keeps the current chip.
- **Hidden detectors come from the latest run's config.** The detectors still write their flags. The list, progress counts and chip review skip them. Run `detect` with an updated config to change which detectors are hidden.

## Details that matter

- **Flag actions clear the stored position in the core.** The service then stores the next unreviewed flag. With Hide reviewed on, it finds the original flag with reviewed flags shown before looking ahead.
- **The zone stores one flag and one chip position.** `review_position` lets the panel resume both after reopening the GeoPackage. The positions are independent.
- **Navigation stops at the ends.** With every flag reviewed and no current flag, previous flag starts at the end of the list.
- **The packager creates the review tables.** `ensure_review_tables` in `cleaning/review_tables.py` creates `flag_deletions`, `review_position`, `proposal_rows`, `connector_vertices` and `reference_copies` and registers them in `gpkg_contents` as attribute tables, so GDAL and QGIS list them. A fresh build and a migrated package get them from the packager. The review core runs it again before a write, for a package built before the packager made them.
- **Copying reference roads.** `copy_reference` requires a known road label base. It uses the other source as the reference and writes each copied road and its `reference_copies` log in one transaction. The labels take the mapped class, scale and buffer, `status = added` and `reason = additional_reference_road`.
- **Replacing a box.** `replace_area` takes a box in the zone CRS. Every `kept` or `modified` label row that intersects it, found through the labels R-tree, becomes `deleted` with reason `replaced`, whole. Every road of Reference roads that intersects the box, or has at least half (`REPLACE_ALONG_SHARE = 0.5`) of its length inside the road buffer of the rows being deleted, is copied in through `copy_reference`'s insert path, with reason `replaced`. A reference road already in `reference_copies` is skipped and reported. `added`, `deleted` and `proposed` rows and the flags stay as they are. A box that would change nothing raises `NothingToReplace`. See [ADR 0007](../adr/0007-replace-a-box-of-labels-with-reference-roads.md).
- **Refusals write nothing.** A blank annotator, an unknown flag or chip fid, and Reject on a flag that is not a proposal all raise `ValueError` before any write.
- **Writes go through plain SQLite.** GDAL's R-tree triggers call `ST_IsEmpty`, `ST_MinX`, `ST_MaxX`, `ST_MinY` and `ST_MaxY`, which plain SQLite lacks, and SQLite compiles every trigger on a table for any `UPDATE`. Accepting a proposal changes road geometries, and undoing a reject inserts a row, so these triggers do fire. `cleaning/gpkg_geometry.py` reads and writes GeoPackage geometry blobs, and `_writing` registers working versions of those functions from it, so the R-tree stays in step. On four real zones, after accepting and undoing every proposal, the R-tree held exactly one entry per labels row. `detect` avoids `UPDATE` altogether, as [detectors.md](detectors.md) explains.
- **An open zone is not refused.** `detect` refuses a zone with a `-wal` file. The review core does not, because KEL-11 has the QGIS plugin write actions into the GeoPackage while QGIS has the zone open. SQLite locks the file for each write, so the two writers never interleave a transaction.
- **Empty values read as not done.** A flag or chip whose `reviewed` is NULL is not reviewed.
- **The annotator name loses leading and trailing spaces** and is otherwise stored as given. Nothing checks it against the zone's owner.

## Why it's like this

- **The chip is the unit of review.** KEL-114 puts the chips in the GeoPackage so they share review state and progress with the flags.
- **Each flag has one representative point.** An area can overlap several chips. `shapely.point_on_surface` gives an interior point for assignment to a single chip.
- **Unmarking lets the annotator inspect the chip again.** KEL-114 keeps existing flag review and label changes when the chip is reopened.
- **A flag records whether it was reviewed.** KEL-108 puts the effects of a fix on the label rows and records the action in the logs.
- **The logs say whether a fix is applied.** KEL-108's notes chose this over a new flag column. The logs already exist for undo, and a column could disagree with them.
- **A deletion log, not derivation.** The ticket's agent notes suggest deriving the undo from the flag's type and `raw_ids`. That gives the rows but not what they were. A row the stub flag deleted may have been `modified` with its own reason and annotator, and that is lost once the row says `deleted, stub`. So Apply fix logs the previous values.
- **Hidden in the detector config.** KEL-54's agent notes call the detector config the natural home, because the team lead sets it once for all zones. KEL-54 reads it from the latest run record so that the review core reads only the zone GeoPackage and the plugin needs no config path.
- **Filters, resume and hiding.** KEL-11 user stories 26, 28, 29 and 34, and KEL-108 user stories 31 to 39 and 80.
- **The list follows the chip sweep.** KEL-108's order keeps each chip's proposals and other flags together.
- **Snake rows by default.** Each step goes to a neighbouring chip, so the map moves as little as possible. This is KEL-108 user story 28.
- **Chip order follows the annotator.** The QGIS setting lets teammates sweep the same zone in different orders.
- **Accept and reject in one key, and `labels` holds only decided roads.** KEL-11 user stories 20 and 21, and KEL-56.
- **Accept adds the vertex to the other road.** KEL-11 user story 2 asks that accepting a connector reconnect the graph. KEL-53 found that 2,113 of 2,734 connectors on the 60 zones end mid-segment, where the vertex-only road graph would not join them, and [detectors.md](detectors.md) records that the accept has to add the vertex.
- **The road it joins stays `kept`.** Before KEL-93 the road became `modified` with defect `gap`. The methodology's reason table allows no `gap` for `modified`, and the line has not moved, so on KEL-93 the maintainer chose to leave the road `kept`.
- **The deletion reason is the flag type.** The methodology names the deleted reasons after the evidence. The flag types took the same names in KEL-91, so `stub` deletes for `stub`, `missing_reference_road` for `missing_reference_road`, and `invalid_car_reference_road` for `invalid_car_reference_road`.
- **One key per action, and Apply fix applies the deletion.** KEL-11 user stories 22 and 23.
- **No separate app state.** KEL-11 user story 31: a crash must lose nothing. That is why every call reopens the file and nothing is cached between calls.
- **The annotator on every write.** KEL-11 user story 30, for the agreement study.
- **`status = deleted`, never a removed row.** KEL-5 user story 19 says every raw row must survive for the raw versus cleaned comparison. [zone-cleaning.md](zone-cleaning.md) covers this.
- **No QGIS import.** KEL-11 makes the core plain Python so that a local web app could replace the plugin if the plugin turns out to be impractical. A test runs a fresh interpreter, imports the core and checks that no `qgis` or PyQt module got loaded.
- **Covered rows only for `missing_reference_road`.** The ticket's agent notes leave it open whether Apply fix deletes whole rows. Deleting whole rows would delete roads the reference source matches. Refusing only when nothing is covered still lets a fully phantom road go in one key.
- **`duplicate` deletes one row, and the annotator decides.** In KEL-98 the maintainer chose to delete the covered row and keep the threshold tuning for parallel roads for later. The flag already sits on the covered row, so Apply fix deletes the row the annotator is looking at.
- **The fix preview.** KEL-98 asks the plugin to help the annotator double-check each flag and proposed fix. The core computes it, so the plugin keeps no review logic.

## Weak spots and ideas

- **Reclassify reads its classes from the code, the form from the package.** Observed in the code. The QGIS form reads the same classes from the version's `added_road_classes` table. A package with a different table would offer the form one set and the pass another. Nothing checks that they agree. Today the packager writes the table from the same contract, so they match.
- **A reclassified road can't go back to `kept`.** Observed in the code. Reclassifying a road back to its raw class leaves it `modified`, `reclassified`. Plugin undo puts it back. After that, only a hand edit does.
- **An area flag spanning chips belongs to only one chip.** Observed in the code. Marking the chip that does not hold its representative point leaves the flag unreviewed; marking the chip that does hold it closes the flag even if the annotator has not checked the other half yet.
- **A flag outside the kept tiles can be closed from another tile.** The closest chip gets the flag even if a gap separates them. The annotator can open the flag to check its location before reviewing the chip.
- **The core has no batch undo for chip review.** The plugin can undo the whole write in one step. Core callers must undo proposal rejections and unmark flags individually. See [how the plugin keeps its history](review-plugin.md#details-that-matter).
- **A fix that deleted nothing is not "applied".** Observed in the code. If every row a deleting flag names was already deleted by hand, Apply fix logs nothing, so the flag shows no fix to undo. That is correct for the labels, but the flag looks the same as one only marked reviewed.
- **Undo checks the reason, not who deleted the row.** Observed in the code. Before KEL-113 undo also required the row's annotator to be the flag's. Every action now writes the flag's annotator, so that check would fail after anyone else touched the flag. A row deleted by hand with the same reason after the fix is put back by Undo fix.
- **The hand-over takes the other flag's current annotator.** Observed in the code. The deleted row then names whoever last acted on that flag, which may not be who applied its fix.
- **The covered row is picked from `raw_labels`.** Observed in the code. A duplicate whose covered row an annotator reshaped in QGIS still deletes that row's `raw_id`, as for a stub.
- **Apply fix on a proposal edited in QGIS needs no road.** Observed in the code. `NoRoadDrawn` applies only to an `additional_reference_road` flag with no proposal. If the proposed row was deleted in QGIS, Apply fix marks the flag reviewed with no road, as it does for a gap. The fix preview says Apply fix changes no label.
- **The preview adds reads to every answer.** Not measured. On a deleting flag it reads the labels layer once more, and the logs once, so each key on such a flag reads the zone one more time.
- **A `real` decided before KEL-54 cannot be undone.** Observed in the code. It has no log rows, so Undo fix refuses it and its rows stay deleted. The annotator has to restore them in QGIS.
- **Hiding needs a `detect` re-run.** By design, but it means the team lead cannot hide a detector on a zone that is open in QGIS, because `detect` refuses open zones.
- **One position per kind for the zone.** Two annotators on one copy, or two filters, share the flag position and chip position. This is suspected to be harmless, since a zone has one annotator.
- **Every detector config needs `hidden`.** Observed. The config parser rejects missing keys, so a config written before KEL-54 fails to load until `hidden` is added to all five sections.
- **A `kept` row can differ from its raw road.** Observed. A connector vertex makes a `kept` row's coordinates differ from its raw row's, although the lines are equal. A check that compares coordinates exactly sees a change, as `zone_cleaning_work` does. There it does no harm, because the reviewed flag already counts as cleaning work.
- **Undoing an accept can leave another connector unjoined.** Observed in the code. If connector B ends mid-way along accepted connector A, accepting B adds a vertex to A. Undoing A sets it back to `proposed`, so B now ends on a row that is not a road. A keeps B's vertex until B is undone too.
- **A connector that ends near, not on, a road joins nothing.** Suspected. Accept adds a vertex only within 1e-6 m. KEL-53 measured the largest mid-segment error at 5e-10 m, but a connector moved in QGIS before acceptance could miss.
- **Re-encoded geometries are not byte-identical.** Observed. A road whose vertex is removed again is written in this module's blob layout, little-endian with an xy envelope, not GDAL's. The geometry is equal and GDAL reads it, but a byte comparison of the file shows a change.
- **Deleting by `raw_id` also catches split pieces.** Suspected. QGIS copies `raw_id` to both pieces of a split road. Apply fix on a stub or a duplicate then deletes every road row with that `raw_id`, including a long piece far from the flag. The `missing_reference_road` coverage check guards against this, but the stub and duplicate rules do not.
- **Partial deletion can go unnoticed.** Observed in a test. A `missing_reference_road` flag over the end of a long road deletes the rows inside it, marks the flag reviewed, and leaves the rest. The caller only learns which rows were deleted, not which named rows stayed.
- **Added rows are never deleted.** By design: they have no `raw_id`, so no flag names them.
- **The whole list is rebuilt on every call.** `current_item` and `progress` build the full list each time. On the densest real zone, CapeTown_Fynbos_-33p96_18p61_Urban, with no flags, that takes 27 ms. Not measured with thousands of flags.
- **A rebuilt reference layer can reuse road fids.** `reference_copies.reference_fid` points into the version's `<zone>_reference.gpkg`. If a rebuild uses different source roads, the same fid can refer to a different road.
- **The service checks the chip order and the core checks it again.** Observed in the code. `order_chips` refuses an unknown order, so a core caller gets the same refusal as the service.
- **Deleting a copied road keeps its copy record.** Its reference fid still blocks another copy. The reference-to-label class map also has a follow-up in KEL-122.

## Code map

- `cleaning/review.py`, `build_queue`, `FlagItem`: the flag list and its flags.
- `cleaning/review.py`, `CHIP_ORDERS`, `DEFAULT_CHIP_ORDER`, `order_chips`: the four chip orders.
- `cleaning/review.py`, `chips`, `ChipItem`, `ChipReview`, `_assign_chips`, `set_chip_reviewed`: chips in chip order, flag-to-chip assignment and marking a chip reviewed.
- `cleaning/review.py`, `QueueFilter`, `SCOPES`, `hidden_detectors`: filters and hiding.
- `cleaning/review.py`, `current_item`, `go_previous_flag`, `go_next_flag`, `select_flag`, `go_past`, `stay_on`, `current_chip`, `go_previous_chip`, `go_next_chip`, `go_to_chip`, `chip_named`, `_store_position`: flag and chip positions, stored in `review_position`.
- `cleaning/review.py`, `snapshot`, `Snapshot`: one read of the zone, from which the flag list, chips, current items and progress come. The single-purpose functions each take their own snapshot.
- `cleaning/review.py`, `progress`, `Progress`: reviewed chips out of chips, reviewed flags out of queued flags, and whether categories are done.
- `cleaning/review.py`, `reclassify`, `NotARoad`, `set_categories_done`, and `cleaning/packager.py`, `categories_done`: the category pass.
- `cleaning/review.py`, `apply_fix`, `reject`, `set_reviewed`, `undo_fix`, `_mark`: the four actions on a flag.
- `cleaning/review.py`, `flag_roads`: labels fids belonging to a flag.
- `cleaning/review.py`, `_fix_rows`, `_FixInputs`, `DELETING_FLAG_TYPES`: the deletion rule and what it reads.
- `cleaning/review.py`, `bulk_apply_fix`, `preview_bulk_fix`, `_plan_bulk_fix`, `_sort_flags`, `BulkFix`: bulk Apply fix. `_write_fix` is the label change it shares with `apply_fix`.
- `cleaning/review.py`, `_delete_row`, `_undo_deletions`, `_logged_fixes`: the deletion log in `flag_deletions`, its undo, and whether a fix is applied. `cleaning/review_tables.py`, `ensure_review_tables`: the review core's own tables.
- `cleaning/review.py`, `fix_preview`, `FixPreview`, `_deleted_raw_ids`: the fix preview, and the covered row of a duplicate.
- `cleaning/proposals.py`, `accept`, `reject`, `undo`: proposal actions and their logs in `proposal_rows` and `connector_vertices`.
- `cleaning/gpkg_geometry.py`, `decode`, `encode`, `register_rtree_functions`: GeoPackage geometry blobs and the R-tree trigger functions.
- `cleaning/review.py`, `copy_reference`, `replace_area`, `REPLACE_ALONG_SHARE`, `ReplacedArea`, `NothingToReplace`, `_insert_copies`: copying reference roads, one by one or by box.
- `cleaning/review.py`, `_writing`: the SQLite write path.
- `cleaning/contract.py`, `parse_raw_ids`, `is_reviewed`: read a flag's `raw_ids` and `reviewed` fields.
- `cli.py`, `progress`: the command. `_packaged_zones` picks the zones for it and for `detect`.
- `tests/sentinel2data/test_review_service.py`: flag actions, chip orders, going to a chip by name, the flag list's order, entries and filters, moves, resume after a restart, chip review, `select_flag`, `roads`, refusals and the fix preview, through the review service on the packaged synthetic zone after `detect`.
- `tests/sentinel2data/test_category_pass.py`: `reclassify` on each status and both road label bases, "Categories done", cleaning work, `check-zones` and migration.
- `tests/sentinel2data/test_review.py`: the current flag, progress, hidden detectors, `stay_on` and the `progress` command, on the same zone. Area flags are hand-written rows.
- `tests/sentinel2data/test_review_proposals.py`: accepting, rejecting and undoing proposals, through the review service.
