# ROSA

ROSA is a road-extraction dataset of Sentinel-2 imagery over South Africa, with vector road labels. This context covers how the dataset is built and cleaned, and what it promises the road models that read it.

## Dataset structure

**Zone**:
One of the 60 sampled areas of South Africa. Each zone is a single scene that is cut into tiles, and every zone belongs to exactly one split.
_Avoid_: Region, area, sample

**Tile**:
A 512×512 px (10 m) square cut from a zone, together with its labels. It is the unit the dataset ships in.
_Avoid_: Image, patch, chip (a chip is a 16th of a tile)

**Split**:
The train, val or test partition. Splits are assigned per zone, so all tiles of a zone share a split.

**Dataset contract**:
What a tiled ROSA dataset promises its consumers: the per-tile artifacts, the metadata table, the split CSVs and the constants in `rosa_contract`. It is versioned, and `generate` refuses to finish a dataset that breaks it. Road models depend on the contract, not on this repo's code. See ADR 0002 and the contract spec page.
_Avoid_: Schema, data format

**Manifest**:
The `manifest.json` at the root of a dataset. It states the contract version, the format facts (bands, tile size, pixel size, artifacts) and whether the labels are raw or cleaned.
_Avoid_: Metadata, header

**Golden fixture**:
A tiny dataset that `generate` writes for the synthetic zone, shipped inside `rosa_contract`. Consumers test their loaders against it.
_Avoid_: Sample dataset, test data

## Labels

**Road**:
A path that a car can drive along, paved or unpaved. Hiking trails and footpaths are not roads, and neither are faint vehicle tracks (two wheel ruts with no cleared surface).
_Avoid_: Track, trail, path

**Raw label**:
The road label as generated automatically from a zone version's road label base (with the excluded classes removed), before any human edit. It records its `data_source` and its `scale_class`, large, medium or small, next to the source's own road class. It is frozen as the snapshot for cleaning and is never modified.
_Avoid_: Original label, ground truth

**Road label base**:
The road source a zone's raw labels come from: CDNGI or Overture. Each zone package holds one version of the zone per road label base, and its `label_base` file names the one that is active: the one the QGIS project opens, the annotator cleans and the assembler publishes. A zone starts on Overture if it is `_Urban` and on CDNGI otherwise. The annotator can switch it in the review queue panel, and work in either version is kept. In code it is `label_base`.
_Avoid_: Basemap (its old name; in GIS a basemap is background imagery), label source, base layer, reference imagery (that is the aerial image)

**Reference source**:
The road source that is not a zone version's road label base: Overture for the CDNGI version, CDNGI for the Overture one. Its dense roads, less the classes its raw labels leave out, are the zone's reference roads layer, and the reference-source detectors compare the labels with its full layer. The reference roads (all classes) layer holds the same source's roads with every class, tracks and footpaths included, read from that full layer. Its geometry enters the labels only through an accepted proposal or when copied through the review panel (`copy_reference` or a replace area), always with its `data_source` (see ADR 0003, ADR 0005 and ADR 0007).
_Avoid_: Second source (its old name), alternative labels

**Cleaned label**:
The road label after the raw label has been reviewed and corrected under the cleaning spec.
_Avoid_: Fixed label, ground truth

**Label revision**:
One attributable change from a raw label towards a cleaned label. It records who made it, its status (added, deleted or modified) and its reason.
_Avoid_: Edit, fix, correction

**Baseline**:
The dataset generated once from the source road layer, with the excluded classes removed, and frozen. Every raw versus cleaned comparison is made against it.
_Avoid_: Original dataset, v1

**Road class**:
The source layer's own category for a road, such as Main Road or Street. It sets how wide the road is drawn in the road mask.
_Avoid_: Road type, category

**Buffer**:
The half-width, in metres, that a road line is widened by before it becomes road pixels. It depends on the road class.
_Avoid_: Road width, thickness

## Cleaning

**Defect**:
A disagreement between a label and the reference imagery that the cleaning spec says to correct. Classes: gap, dangling stub, misalignment, phantom road, missing road. A label revision records the reason for its change, not the defect.
_Avoid_: Error, issue, problem

**Reason**:
Why a label row was added, deleted or modified, from the methodology's list for that status:

| Status | Reasons |
| -- | -- |
| added | `gap`, `additional_reference_road`, `identified_satellite_road`, `replaced` |
| deleted | `stub`, `missing_reference_road`, `invalid_car_reference_road`, `identified_satellite_no_road`, `duplicate`, `replaced` |
| modified | `misalignment`, `crossing`, `moved`, `reclassified` |

`moved` means the road itself changed, for example it was extended or its curve redrawn. `misalignment` means the label lies off the road's position in the imagery. `reclassified` means the category pass gave the road another road class. `replaced` marks both sides when roads are redrawn as new rows: each old row is deleted and each new one added. An annotator sets it by hand, and a replace area sets it on every row it deletes or adds. A kept or proposed row has no reason. Before package version 2 the field was `defect`. Package version 3 renamed the `*_overture_road` reasons to `*_reference_road`, folded `temporally_added` and `temporally_removed` into the `identified_satellite_*` reasons, and removed `parallel_lines`.
_Avoid_: Defect (the field's old name), cause

**Replace area**:
A review panel write (`B`) that takes a box dragged on the map. Every kept or modified label road touching it is deleted whole, and every reference road touching it or running along a deleted road (at least half its length inside the deleted roads' buffer) is copied in whole, both with reason `replaced`. One undo takes it back. See ADR 0007.
_Avoid_: Area switch, source switch

**Package version**:
The format version a zone package records in its `package_metadata` table. Version 2 is the first that records one, so a package without the table is version 1. Version 3 revised the reasons and renamed the reference-source flag types. A version-3 GeoPackage also records its road label base, under the old name `basemap`; one that doesn't is from before the road label base choice, when each zone held one flat GeoPackage of CDNGI raw labels. Version 4 renames the zone folder's `basemap` file and the metadata column to `label_base`, replaces flag `decision` with `reviewed`, moves chips into the zone GeoPackage and drops tile review fields. Version 5 adds the reference roads (all classes) layer to each version's reference file, names the reference layer of each copied reference road, replaces each chip's number within its tile with its chip name and its `grid_row` and `grid_col`, adds the `reclassified` reason and the `category_pass` table, lists the small class first among the added-road classes, and adds the zone folder's buildings file.
_Avoid_: Schema version, dataset version

**Reference imagery**:
The high-resolution aerial image used to confirm whether a road exists and where it lies. It is used for review only and is not part of the dataset.
_Avoid_: High-res, ground truth

**Temporal mismatch**:
A road that clearly exists in one of the 2020 Sentinel-2 imagery and the reference imagery and is clearly absent in the other, because the two were captured at different times. The 2020 Sentinel-2 imagery decides whether the road exists, confirmed with the reference imagery. It has no reason of its own. A road added this way gets `identified_satellite_road`, and one deleted gets `identified_satellite_no_road`.
_Avoid_: Date conflict, outdated label

**Detector**:
An automated, model-agnostic check that flags a suspected defect and proposes a label revision for a human to accept, reject or adjust.
_Avoid_: Checker, rule, triage

**Flag**:
A marker a detector places at a suspected defect location, possibly involving several roads or none (a missing road). An annotator looks at it, fixes the labels where needed, and marks it reviewed. A flag never changes a label by itself.
_Avoid_: Issue, warning, annotation

**Reviewed**:
Whether an annotator has looked at a flag or chip and is done with it. On a flag it carries no verdict: Apply fix, Reject and marking the flag's chip reviewed set it, and Mark reviewed sets or clears it. Whether a flag's fix was applied is a separate fact, read from the review core's logs. On a chip it marks that 16th of a kept tile finished.
_Avoid_: Decision, verdict, real, not a defect, needs QGIS

**Apply fix**:
The review action that makes the change a flag points to: it deletes the road rows a `stub`, `duplicate`, `missing_reference_road` or `invalid_car_reference_road` flag names, or accepts a proposal. It marks the flag reviewed. **Undo fix** puts the labels back as they were.
_Avoid_: Accept (for a deletion), real

**Bulk Apply fix**:
Apply fix on several selected flags of one type, as one write that one undo takes back. The annotator checks a preview of the affected roads and confirms it first. Each flag is **fixed**, **skipped** or **refused**. It is skipped when it is reviewed, comes from a hidden detector, or its fix would change no road. It is refused when Apply fix alone would refuse it, or when it is a `duplicate` and the road it keeps is no longer a road. Skipped and refused flags stay as they were.
_Avoid_: Batch accept, mass fix

**Duplicate**:
A flag type: a road row that lies within a set distance of one other row over most of its length, provisionally 10 m over 80%. It carries no proposal, because parallel carriageways match it too. Apply fix on it deletes the covered row.
_Avoid_: Overlap, double

**Unnoded crossing**:
A flag type: two roads that cross at a point that is not a vertex of both, so the road graph has no junction there. It is a flag only, because bridges and underpasses match it too.
_Avoid_: Intersection, X-crossing

**Additional reference road**:
The flag type `additional_reference_road`. It marks a stretch where the reference source has a road and the labels have none within the match tolerance, provisionally 100 m or longer. It proposes the reference road. The reference may be wrong, so an annotator decides whether the road exists.
_Avoid_: Missing road (that is the defect, once an annotator confirms it)

**Missing reference road**:
The flag type `missing_reference_road`. It marks a stretch of label with no reference road within the match tolerance, provisionally 50 m or longer. It may be a phantom road or a misaligned one.
_Avoid_: Phantom road (that is the defect, once an annotator confirms it)

**Invalid car reference road**:
The flag type `invalid_car_reference_road`. It marks a stretch of label of a checked class, such as CDNGI's `Other Road`, where every reference road within the match tolerance is one no car drives on, such as a track or a footway, provisionally 100 m or longer. The non-car classes are configured per source: CDNGI's `Footpath`, `Track` and `Slipway`, and Overture's `track`, `path`, `footway` and the like. The label may be a tyre track, not a road.
_Avoid_: Track flag, not-a-road flag

**Stretch**:
A run of one source's roads with no road of the other source within the match tolerance. One `additional_reference_road`, `missing_reference_road` or `invalid_car_reference_road` flag marks each stretch long enough. For `invalid_car_reference_road`, the stretch is one where only non-car reference roads lie within the tolerance. A stretch continues across junctions.
_Avoid_: Segment, gap

**Flag key**:
A flag's identity across detector runs: the same suspected defect gets the same key every run, so a re-run can find the flag it placed before.
_Avoid_: Flag id, fid

**Edge-cut end**:
A road end on the zone boundary, where packaging clipped the road. It is not a dead end, and the road's real length past it is unknown, so detectors ignore it.
_Avoid_: Boundary end, clipped end

**Detector run**:
One run of the detectors over a zone, recorded in the zone GeoPackage with its time and full config.
_Avoid_: Job, pass

**Proposal**:
A flag that also carries a suggested label revision, which an annotator accepts with Apply fix or removes with Reject: a connector line closing a gap, or the reference road an `additional_reference_road` flag finds missing.
_Avoid_: Suggestion, auto-fix

**Connector**:
The line a gap proposal suggests, from a dangling road end to the nearest other road. Accepting it makes it an added road and gives the other road a vertex where it ends.
_Avoid_: Link, bridge

**Owner**:
The annotator assigned to clean a zone. The owner's copy of the zone is the one published in the dataset.
_Avoid_: Assignee, cleaner

**Shared zone**:
A test zone that every annotator cleans in their own copy, independently, so agreement between annotators can be measured. Only its owner's copy is published.
_Avoid_: Overlap zone, calibration zone

**Allocation**:
The agreed list of which annotator owns each zone, with each zone's split and whether it is shared. `build-zones` reads it from `src/sentinel2data/configs/allocation.csv`, and lays out each annotator's folder from it.
_Avoid_: Assignment (that is the `assign-zones` draft), roster

**Annotator code**:
The letter, `A`, `B` or `C`, that stands for an annotator in the repo and in zone folder paths. The repo is public, so it never holds names.
_Avoid_: Annotator name, initials

**Review queue**:
The review of a zone as a whole: the chip sweep and the flag list an annotator works through, marking chips and flags reviewed. It names the plugin and its panel. A fix that needs drawing is drawn by hand in QGIS.
_Avoid_: Triage, worklist

**Flag list**:
The zone's flags in chip order, then north to south, then west to east, that an annotator steps through with `,` and `.`. Its scope is the whole zone or the current chip, it can keep one flag type, and it can hide reviewed flags. Hidden detectors' flags are never in it. It replaced the queue of proposals first, then flags.
_Avoid_: Queue, jump list

**Chip order**:
The order the chip sweep and the flag list follow across the zone's whole chip grid: Rows, Snake rows, Columns or Snake columns. Snake rows is the default. Chips of dropped tiles are skipped. It is the annotator's own QGIS setting, sent with each request, and never stored in the zone.
_Avoid_: Sweep pattern, tile order

**Review core**:
The review queue's logic in plain Python, with no QGIS dependency. It builds the queue, writes the annotator's actions and reports progress, and reads and writes only the zone GeoPackage. The QGIS plugin is a thin layer on top.
_Avoid_: Review backend, queue engine

**Review service**:
The review core run as a separate process that answers one JSON request per line. It runs in the repo's Python, because QGIS's Python lacks the core's libraries. The QGIS plugin starts it and sends it one request per key.
_Avoid_: Review server, review API

**Plugin undo**:
Taking back the review panel's last write through the review service with `Z`, and putting it in again with `Shift+Z` (redo). The service keeps the history for one session on one zone GeoPackage, never in the zone. It is separate from QGIS's Ctrl+Z, which undoes hand edits, and from **Undo fix**, which puts back one flag's fix whenever it was applied.
_Avoid_: Undo fix (for this), Ctrl+Z

**Review position**:
The flag and the chip an annotator is on, stored in the zone GeoPackage so that reopening the zone resumes on both. The flag list and the chip sweep each keep their own row. After a flag action the position moves to the next unreviewed flag in the list when **Go to next flag after an action** is on.
_Avoid_: Cursor, bookmark

**Chip**:
One of the 16 squares, 4 across and 4 down, cut from each kept tile and stored in the zone GeoPackage's `chips` layer (`tile_fid`, `chip`, `grid_row`, `grid_col`, `reviewed`, `annotator`). `chip` holds its chip name. It is the unit an annotator marks reviewed. Marking a chip reviewed marks every unreviewed flag in it reviewed and rejects every pending proposal in it. Progress counts reviewed chips out of all chips in the zone.
_Avoid_: Subtile, cell

**Chip name**:
A chip's zone-wide name, such as `K17`, read like a square on a chess board. The column letters count from the west: A to Z, then AA, AB and on. The row number counts from 1 at the north. Columns and rows count chips over the zone's full tile grid, dropped and untiled tiles included, so a name always points to the same ground and the names of a zone can have gaps. The `chips` layer stores the 0-based `grid_row` and `grid_col` next to the name, and chip orders sort on those.
_Avoid_: Chip number, chip 7 of 16

**Category pass**:
A whole-zone pass, done before the chip sweep, that checks every road's road class. The Road categories map theme draws large and medium roads bold and small roads faded, and the annotator makes a picked road the road label base's large, medium or small added-road class (Shift+1, Shift+2, Shift+3). `scale_class` and `buffer` follow the class. A kept road becomes `modified` with reason `reclassified`; an added road stays `added`. "Categories done" records the pass as finished, per zone version, in its `category_pass` table, and can be cleared. Starting the chip sweep before it is done shows a warning.
_Avoid_: Class review, category sweep

**Hidden detector**:
A detector whose flags the flag list and progress leave out, set with `hidden` in the detector config. Its flags are still written to the zone GeoPackage.
_Avoid_: Muted detector, disabled detector (a disabled detector does not run)

**Cleaning spec**:
The written rules annotators follow to judge what counts as a defect and how to correct it. It is also the methodology reported in the paper.
_Avoid_: Guidelines, rules, SOP

**Zone package**:
The folder an annotator opens to clean one zone: its QGIS project, its Sentinel-2 RGB, its `label_base` file, its buildings and one version per road label base, each a zone GeoPackage and its reference roads. The buildings are Overture buildings clipped to the zone, in one file both versions share, shown for context and never shipped (ADR 0006). Hand-back returns the whole folder.
_Avoid_: Zone bundle, workspace

**Cleaning work**:
Any change an annotator has made to a zone package since it was packaged, including a reviewed chip, a reviewed flag, any other action on a flag, or "Categories done". Pending detector output is not cleaning work. Cleaning work is never overwritten by accident.
_Avoid_: Edits, progress

**Migration**:
Rebuilding a zone package with the current code and carrying the old package's cleaning work into it, after bringing the old package up to the current package version. `migrate-zones` does it for one annotator's zones. A package from before the road label base choice has its work carried into the CDNGI version, with the road label base left as CDNGI.
_Avoid_: Upgrade

**Pending detector output**:
The flags and proposals a detector has written that no annotator has reviewed, acted on or edited. A detector run regenerates them, so repackaging may drop them.
_Avoid_: Draft flags, unreviewed work

## Imagery

**Composite**:
One image made by combining many satellite scenes over a date window, pixel by pixel, to remove clouds and gaps.
_Avoid_: Mosaic, scene

**Band layout**:
The fixed order and names of the bands in a tile, given by `rosa_contract.BANDS`. Consumers find each band by its name in the layout.
_Avoid_: Band order, channels

**Enhanced RGB**:
The red, green and blue bands contrast-stretched for viewing and for RGB-only models, stored in every tile beside the raw bands.
_Avoid_: True colour, visual bands

## Road graphs

**Road mask**:
A per-pixel image of where roads are, burned from a tile's road labels.
_Avoid_: Segmentation, label image

**Keypoint**:
A point on the road network where a road ends or meets other roads.
_Avoid_: Junction, node, intersection

**Road graph**:
The roads of a tile as points joined by straight edges, the form in which connectivity is measured.
_Avoid_: Network, topology, vector

**Label graph**:
The road graph built from a tile's labels, stored in the tile's adjacency graph file.
_Avoid_: Ground truth graph, GT graph

**Road density**:
The fraction of a tile's pixels that are road in its labels.
_Avoid_: Coverage, road ratio
