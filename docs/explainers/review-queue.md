# Review queue

How the review core in `sentinel2data.cleaning.review` steps an annotator through a zone's proposals, flags and chips, and writes each action into the zone GeoPackage. `sentinel2data.cli progress` reports how far each zone has got.

> **Status, 2026-12-09.** KEL-52 built the core: the queue, flag decisions, tile review and progress. KEL-54 added going back to change a decision, resuming, filters, hidden detectors and the `needs_qgis` list. KEL-55 added the precision report. KEL-56 added accepting and rejecting proposals. KEL-57 added the QGIS plugin, which [review-plugin.md](review-plugin.md) describes. On 2026-12-02 KEL-93 replaced the label `defect` with `reason`. A deletion's reason is the flag type, and a road an accepted connector ends on stays `kept`. On 2026-12-03 KEL-98 added the Overture proposal, the `duplicate` deletion and the fix preview. On 2026-12-08 KEL-111 removed the `needs-qgis` list and the precision report. KEL-113 replaced the flag's `decision`, one of `pending`, `real`, `not_defect` and `needs_qgis`, with a `reviewed` field and four actions: Apply fix, Reject, Mark reviewed and Undo fix. KEL-114 moved chips into the zone GeoPackage, removed kept tiles from the queue, made marking a chip reviewed close its unreviewed flags and pending proposals, and counted reviewed chips in `progress`. KEL-115 added `select_flag` and `flag_roads`. [detectors.md](detectors.md) describes where the flags come from.

## Core idea

The review queue is every proposal in the zone, then every other flag, each swept across the zone in tile order. Kept tiles are no longer queue items. Each kept tile is split into 16 chips in the zone GeoPackage, and the annotator sweeps those chips in tile order, marking each chip reviewed when it is clean. A flag carries no verdict, only whether it is **reviewed**. The annotator acts on a flag or closes all remaining flags in a chip together. **Apply fix** deletes the roads a `stub`, `duplicate`, `missing_reference_road` or `invalid_car_reference_road` flag names, or accepts a proposal, so its road becomes an `added` road. **Reject** removes a proposal's road. **Mark reviewed** sets or clears `reviewed` and changes no label. **Undo fix** puts back what Apply fix or Reject did. Apply fix and Reject also mark the flag reviewed. Marking a chip reviewed marks every unreviewed queued flag in that chip reviewed and rejects every pending proposal in it, leaving already-reviewed flags untouched. Unmarking a chip changes only the chip. Before acting on a flag, the annotator can read the fix Apply fix applies and see the rows it changes. A deletion only sets `status = deleted` and never removes a row. The core keeps no state of its own. Every call reads the GeoPackage again, and every action, log entry and review position goes straight into it with the annotator's name, so a crash loses nothing and reopening the zone resumes where the annotator stopped.

## How it works

1. **Build the queue.** `build_queue` reads the `flags`, `tiles` and `chips` layers. Tiles are sorted by `row`, then `col`, so row 0, the northern row, comes first. Each flag goes with the tile nearest its representative point (`shapely.point_on_surface`), and takes its `chip_fid` from the chip that holds that representative point. Proposals come before the other flags. Within each group, flags are ordered by that tile, then north to south, then west to east, then by fid. Flags from hidden detectors are left out, and a `QueueFilter` can narrow the queue further.
2. **Find the current item.** `current_item` is the stored flag position when that item is in the queue. Otherwise it is the first item that is not done. A flag is done once it is `reviewed`.
3. **Give its extent.** Each flag item carries a map extent: the flag's bounds grown by `FLAG_MARGIN_M`, 50 m, on every side. Each chip item carries the chip's own bounds.
4. **Act on a flag.** `apply_fix`, `reject`, `set_reviewed` and `undo_fix` each write `reviewed` and `annotator` on the flag and change `labels` in the same transaction. `apply_fix` returns the labels fids it deleted. [Which rows Apply fix deletes](#which-rows-apply-fix-deletes), [Proposals](#proposals) and [Undo fix](#undo-fix) give the rules. `fix_preview` says beforehand what Apply fix will do, as [The fix preview](#the-fix-preview) describes. `flag_roads` returns the labels fids belonging to a flag: its `proposal_fid` when still present in `labels`, otherwise every labels row whose `raw_id` is in `raw_ids`.
5. **Move through flags.** `go_back` moves to the item before the current one, and `go_forward` to the item after it. `go_back_to_undone` and `go_forward_to_undone` move to the nearest earlier or later item that is not done. `go_to` moves to the item of a given kind and fid, and `select_flag` moves to any queued flag by fid alone; both refuse an item not in the filtered queue. `go_past` moves to the first item not done after a given one, and clears the flag position when none follows. `stay_on` stores the given item itself. Each stores the new item as the flag position. Every flag action clears the flag position. The review service then calls `go_past`, so in the plugin an action moves on to the next unreviewed flag. For an action sent with `stay`, such as one from the map's right-click menu, it calls `stay_on`, and the panel stays on it.
6. **Step through and review chips.** `chips` lists the zone's chips in `(tile.row, tile.col, chip)` order. `current_chip` is the stored chip position when it is present, otherwise the first chip not reviewed, or the first chip when all chips are reviewed. `go_previous_chip`, `go_next_chip` and `go_to_chip` move the stored chip position without moving the flag position. `set_chip_reviewed` sets `reviewed` and `annotator` on a chip. When `reviewed` is true, it also marks every unreviewed non-hidden flag in that chip reviewed and rejects every pending proposal in it, in the same transaction, returning a `ChipReview` with `flags_reviewed` and `proposals_rejected`. When `reviewed` is false, it updates only the chip.
7. **Report progress.** `progress` counts reviewed chips out of all chips in the zone, and also reports reviewed flags out of all queued flags. Hidden detectors' flags are not counted. `done` and `total` on `Progress` are `chips_reviewed` and `chips_total`. The `progress` command prints one line per zone, for example `Z: 3/16 chips reviewed, 13 remaining (flags 5/12 reviewed)`.

## Chips and flag assignment

Each kept tile has 16 polygon rows in `chips`, numbered 1 to 16 from the north-west corner, row by row.

- **Representative point assigns each flag to a chip.** `flag_chip_fids` takes `shapely.point_on_surface(geometry)` for each flag, including area flags that span two or more chips, and queries an `STRtree` of the chip polygons with `intersects`.
- **Shared edge tie-break.** When a flag's representative point lies on the boundary shared by two or more chips, it goes to the first matching chip in `(tile.row, tile.col, chip)` order.
- **Outside every chip.** A flag whose representative point lies outside all chip polygons has `chip_fid = None`. Marking chips reviewed never marks it reviewed; it stays in the flag queue to be reviewed on its own.
- **Marking a chip reviewed.** In one SQLite transaction, `set_chip_reviewed(..., reviewed=True)` updates the chip row, finds every unreviewed flag assigned to that chip whose detector is not hidden, marks each of them `reviewed = 1` with the annotator, and rejects each pending proposal among them with `proposals.reject`. A pending proposal is an unreviewed flag with a `proposal_fid` whose row in `labels` still has `status = proposed`. Already-reviewed flags keep their own `annotator` and label state, and hidden detectors' flags are left untouched.
- **Counts returned.** `ChipReview.flags_reviewed` counts every flag marked reviewed by the call, including rejected proposals. `ChipReview.proposals_rejected` counts the pending proposals whose `proposed` row was removed.
- **Unmarking a chip.** `set_chip_reviewed(..., reviewed=False)` sets `reviewed = 0` and writes `annotator` on the chip row only. Flags and proposals in the chip stay as they are, and both counts are 0.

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

- **A deleting flag** names the rows `_rows_to_delete` picks, for example `Apply fix deletes 2 road rows as duplicate.` A flag that `NothingToDelete` would refuse says so, with the refusal's message. A flag whose named rows are all deleted already says Apply fix deletes nothing.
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
- **Apply fix again changes nothing,** including the annotator, while the fix is applied.
- **Concurrent writes are kept.** The flag `UPDATE` requires `reviewed` and `annotator` to be the ones just read, otherwise it raises `FlagChangedSinceRead` and writes nothing. In the same way, each label `UPDATE` requires the row to still be a road, so a row deleted in QGIS after the read keeps its own reason and annotator.

## Filters and hidden detectors

- **`QueueFilter` has three optional fields.** `kind` is `proposal` or `flag`. `flag_type` is one of the flag types, and `source` is one of `FLAG_SOURCES`, `labels` or `reference`. Every field given must match. The kinds do not overlap. A proposal is a flag with a `proposal_fid`, and kind `flag` means the other flags. The filtered queue keeps the default order. An unknown kind, flag type or source raises `ValueError`.
- **Hidden detectors** are set in the detector config. Each detector section has `hidden: false` next to `enabled`. `hidden_detectors` reads the config of the zone's latest `detect` run from `detector_runs`. A hidden detector still runs and writes its flags. The queue, `progress` and `set_chip_reviewed` leave them out. To hide or show one, the team lead edits the config and runs `detect` again.

## Details that matter

- **An action clears the flag position in the core, and the service moves on.** Through the core or CLI alone, the annotator lands on the first item not done after a flag action. Through the plugin, the service then stores the next unreviewed item after the one acted on, so items already reviewed are skipped. After the last one it falls back to the first item not done.
- **Flag and chip positions are stored separately.** `review_position` holds up to two rows, keyed by `layer`: one for `flags` and one for `chips`. Moving through chips leaves the flag position alone, and flag actions leave the chip position alone. A stored position whose item is no longer present is ignored. Both positions are per zone, not per annotator or per filter.
- **`go_back` when every flag is done** goes to the last item. `go_back` at the first item, `go_forward` at the last, `go_previous_chip` at the first chip and `go_next_chip` at the last chip return None and leave the position as it is.
- **The review tables are created on first use.** `ensure_review_tables` creates `flag_deletions`, `review_position`, `proposal_rows` and `connector_vertices` and registers them in `gpkg_contents` as attribute tables, so GDAL and QGIS list them.
- **Refusals write nothing.** A blank annotator, an unknown flag or chip fid, and Reject on a flag that is not a proposal all raise `ValueError` before any write.
- **Writes go through plain SQLite.** GDAL's R-tree triggers call `ST_IsEmpty`, `ST_MinX`, `ST_MaxX`, `ST_MinY` and `ST_MaxY`, which plain SQLite lacks, and SQLite compiles every trigger on a table for any `UPDATE`. Accepting a proposal changes road geometries, and undoing a reject inserts a row, so these triggers do fire. `cleaning/gpkg_geometry.py` reads and writes GeoPackage geometry blobs, and `_writing` registers working versions of those functions from it, so the R-tree stays in step. On four real zones, after accepting and undoing every proposal, the R-tree held exactly one entry per labels row. `detect` avoids `UPDATE` altogether, as [detectors.md](detectors.md) explains.
- **An open zone is not refused.** `detect` refuses a zone with a `-wal` file. The review core does not, because KEL-11 has the QGIS plugin write actions into the GeoPackage while QGIS has the zone open. SQLite locks the file for each write, so the two writers never interleave a transaction.
- **Empty values read as not done.** A flag or chip whose `reviewed` is NULL is not reviewed.
- **The annotator name loses leading and trailing spaces** and is otherwise stored as given. Nothing checks it against the zone's owner.

## Why it's like this

- **Chips replace kept tiles as the unit of review.** KEL-108 and KEL-114 move chips from PR #21's separate side file into the zone GeoPackage. Annotators inspect kept tiles one 320 m chip at a time, so marking the chip reviewed closes every unreviewed flag and pending proposal inside it in one step, and `progress` counts reviewed chips directly.
- **Representative point puts every flag in at most one chip.** An area flag can span two or more chips. Using `shapely.point_on_surface` guarantees a point inside the flag polygon and assigns it to one chip deterministically, with `(tile.row, tile.col, chip)` order breaking shared-edge ties.
- **Unmarking a chip leaves its flags alone.** KEL-114 asks for unmarking a chip to flip only the chip row, so reopening a chip to inspect it again does not silently undo accepted fixes or restore rejected proposals. Individual rejected proposals can still be restored with `undo_fix`.
- **Reviewed, not a verdict.** KEL-108 drops the verdict on a flag. The annotator's job is to fix the labels, and the flag only says where to look, so the flag records that it was seen and the fix is an action on the labels.
- **The logs say whether a fix is applied.** KEL-108's notes chose this over a new flag column. The logs already exist for undo, and a column could disagree with them.
- **A deletion log, not derivation.** The ticket's agent notes suggest deriving the undo from the flag's type and `raw_ids`. That gives the rows but not what they were. A row the stub flag deleted may have been `modified` with its own reason and annotator, and that is lost once the row says `deleted, stub`. So Apply fix logs the previous values.
- **Hidden in the detector config.** KEL-54's agent notes call the detector config the natural home, because the team lead sets it once for all zones. KEL-54 reads it from the latest run record so that the review core reads only the zone GeoPackage and the plugin needs no config path.
- **Filters, resume, go back and hiding.** KEL-11 user stories 26, 28, 29 and 34.
- **Proposals, then flags, each in spatial order.** KEL-11 user story 27, with kept tiles moved out to the chip sweep in KEL-114.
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

- **An area flag spanning chips belongs to only one chip.** Observed in the code. Marking the chip that does not hold its representative point leaves the flag unreviewed; marking the chip that does hold it closes the flag even if the annotator has not checked the other half yet.
- **A flag outside all chips is never closed by chip review.** Observed in the code. A flag whose representative point lies in a dropped tile or outside the kept tile grid gets `chip_fid = None` and must be reviewed in the flag queue.
- **Marking a chip reviewed has no batch undo.** Observed in the code. Unmarking the chip clears only the chip row. Any rejected proposal must be undone individually with `undo_fix`, and auto-reviewed flags unmarked with `set_reviewed`.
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
- **The whole queue is rebuilt on every call.** `current_item` and `progress` build the full queue each time. On the densest real zone, CapeTown_Fynbos_-33p96_18p61_Urban, with no flags, that takes 27 ms. Not measured with thousands of flags.
- **A flag's tile is the nearest tile of any status.** A flag next to a dropped tile can sort with that tile, not with the kept tile it touches. The order is still deterministic.

## Code map

- `cleaning/review.py`, `build_queue`, `FlagItem`: the flag queue and its items.
- `cleaning/review.py`, `chips`, `ChipItem`, `ChipReview`, `flag_chip_fids`, `set_chip_reviewed`: chips in tile order, flag-to-chip assignment and marking a chip reviewed.
- `cleaning/review.py`, `QueueFilter`, `hidden_detectors`: filters and hiding.
- `cleaning/review.py`, `current_item`, `go_back`, `go_forward`, `go_back_to_undone`, `go_forward_to_undone`, `go_to`, `select_flag`, `go_past`, `stay_on`, `current_chip`, `go_previous_chip`, `go_next_chip`, `go_to_chip`, `_store_position`: flag and chip positions, stored in `review_position`.
- `cleaning/review.py`, `snapshot`, `Snapshot`: one read of the zone, from which the queue, chips, current items and progress come. The single-purpose functions each take their own snapshot.
- `cleaning/review.py`, `progress`, `Progress`: reviewed chips out of chips, and reviewed flags out of queued flags.
- `cleaning/review.py`, `apply_fix`, `reject`, `set_reviewed`, `undo_fix`, `_mark`: the four actions on a flag.
- `cleaning/review.py`, `flag_roads`: labels fids belonging to a flag.
- `cleaning/review.py`, `_rows_to_delete`, `DELETING_FLAG_TYPES`: the deletion rule.
- `cleaning/review.py`, `_delete_row`, `_undo_deletions`, `_logged_fixes`, `ensure_review_tables`: the deletion log in `flag_deletions`, its undo, and whether a fix is applied.
- `cleaning/review.py`, `fix_preview`, `FixPreview`, `_deleted_raw_ids`: the fix preview, and the covered row of a duplicate.
- `cleaning/proposals.py`, `accept`, `reject`, `undo`: proposal actions and their logs in `proposal_rows` and `connector_vertices`.
- `cleaning/gpkg_geometry.py`, `decode`, `encode`, `register_rtree_functions`: GeoPackage geometry blobs and the R-tree trigger functions.
- `cleaning/review.py`, `_writing`: the SQLite write path.
- `cleaning/contract.py`, `parse_raw_ids`, `is_reviewed`: read a flag's `raw_ids` and `reviewed` fields.
- `cli.py`, `progress`: the command. `_packaged_zones` picks the zones for it and for `detect`.
- `tests/sentinel2data/test_review_service.py`: flag actions, chip review, `select_flag`, `roads`, refusals, moving on and the fix preview, through the review service on the packaged synthetic zone after `detect`.
- `tests/sentinel2data/test_review.py`: the queue, chip order, flag-to-chip assignment, chip review, moves and progress, on the same zone. Area flags are hand-written rows.
- `tests/sentinel2data/test_review_proposals.py`: accepting, rejecting and undoing proposals, through the review service.
