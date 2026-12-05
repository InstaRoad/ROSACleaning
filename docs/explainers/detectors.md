# Detectors

How `sentinel2data.cli detect` runs the detectors over packaged zones and writes their flags into each zone GeoPackage.

> **Status, 2026-11-23.** KEL-48 built the runner and the first detector, `stub`. KEL-49 made re-runs idempotent. KEL-50 added `duplicate` and `crossing`, which flag only. KEL-51 added `overture`, the second-source detector. KEL-53 added `gap`, the first detector that writes proposals. KEL-56 added accepting and rejecting them, in the review core. On 2026-11-30 the detectors moved from the live `labels` to the frozen `raw_labels` snapshot, and Overture `track` roads started to produce `additional_reference_road` flags. On 2026-12-02 KEL-91 renamed the Overture flag types to the methodology's names: `missing?` became `additional_reference_road` and `phantom?` became `missing_reference_road`. Their flag keys changed with them. KEL-97 added `invalid_car_reference_road` and moved `overture.path` to the full Overture layer, which keeps every road class. On 2026-12-03 KEL-98 made each `additional_reference_road` flag propose the Overture road, with `data_source = overture`, and split a stretch into one flag per line, as [ADR 0003](../adr/0003-overture-geometry-in-labels-with-attribution.md) allows. [zone-cleaning.md](zone-cleaning.md) describes the zone package itself, and [review-queue.md](review-queue.md) the review core.

## Core idea

A detector is a model-agnostic check that reads only the zone GeoPackage and one config file, and places flags at suspected defects. It reads the roads from `raw_labels`, the snapshot the packager wrote before any cleaning, never from the `labels` that annotators edit. So every flag describes the uncorrected roads, and a correction never changes what a re-run finds. The two second-source detectors also read the Overture road layer that the config names. `detect` runs every enabled detector on each zone and writes the flags into the zone's `flags` layer with `decision = pending`, for an annotator to decide on. Two detectors also propose a fix. `gap` writes a connector line, and `overture` writes the Overture road an `additional_reference_road` flag finds missing. Each goes into `labels` as a `status = proposed` row, and its flag points at that row. Detectors place flags only inside or touching `kept` tiles, and they ignore road ends that dangle only because the zone edge cut the road. Re-running `detect` never loses work. Decided flags never change, and a re-run only adds or removes pending flags. Each run is recorded in the GeoPackage with the full config it used.

## How it works

1. **Load the config.** `DetectorConfig.load` reads `src/sentinel2data/configs/detectors.yaml`, or the file given with `--detector-config`. The file must hold exactly the expected keys with the expected types. A missing, unknown or mistyped key stops the command before any zone runs.
2. **Pick the zones.** `find_packaged_zones` lists every `<zone>/<zone>.gpkg` at any depth under `--zones-dir`, keyed by its folder's path, such as `A/Shared/<zone>`. `--zone` picks some of them: a zone filename picks every copy, a path picks one. An unknown name stops the command.
3. **Check the zone.** `detect_zone` refuses a zone that has a `-wal` file, because QGIS has it open. It also refuses a zone packaged before KEL-47: the `flags` fields must match `FLAG_FIELDS`, and the `detector_runs` layer must exist. A refused zone is skipped, the other zones still run, and the command exits with code 1 at the end.
4. **Read the zone.** `load_zone` builds a `Zone`. Its roads are the `raw_labels` rows, one 2D LineString each. The live `labels` layer is not read. It also holds the union of the `kept` tiles and the zone outline, which is the bounding box of the tile grid.
5. **Run the detectors.** Each enabled detector in `DETECTORS` returns its flags: `flag_key`, `type`, `source`, `raw_ids` and a geometry. `gap` also returns each flag's connector in a `proposal` column. The runner adds `detector`, `decision = pending` and empty `proposal_fid` and `annotator`.
6. **Merge the flags.** `_merge_flags` matches this run's flags against the stored ones by `flag_key`, as the next section describes. It writes each new flag's connector into `labels` first, then the flag with `proposal_fid` set to the new row's fid.
7. **Record the run.** `_record_run` appends a row to `detector_runs`: `run_at` in UTC and the config as JSON.
8. **Report.** The CLI prints the flag count per type for each zone, then a line of totals, for example `All zones: crossing 1, duplicate 1, stub 1`.

## Re-runs

A re-run merges what the detectors find into the `flags` layer, matching by `flag_key`:

- **A decided flag never changes and is never removed.** This holds even when the new config would no longer place the flag. Here a decided flag is any flag that is not pending detector output. Its `decision` is not `pending`, or it has an `annotator`. QGIS stamps `annotator` on every save. A proposal also counts as decided once its `proposed` row has an `annotator`, has another status, or is gone.
- **A pending flag found again stays as it is,** fid included, along with its `proposed` row. If this run's connector differs from the stored row, the flag counts as not found again and is replaced.
- **A pending flag not found again is deleted, with its `proposed` row.** So is a pending flag that shares its key with a decided flag, or with a pending flag that has a lower fid. The merge never writes such a pair, but older data or a manual edit could. The row is deleted only while it is still `proposed` with no `annotator`.
- **A new flag is added as pending,** unless a stored flag, decided or not, already has its key.

So a re-run never leaves an orphan `proposed` row, and running twice with the same config leaves the `flags` and `labels` layers as they were. Tightening a threshold deletes only the pending flags it no longer finds. Loosening it only adds flags. Only the run's enabled detectors take part, so a disabled detector's pending flags stay. Each section also has `hidden`. A hidden detector runs as usual, and the review queue leaves its flags out, as [review-queue.md](review-queue.md) explains. The team lead can tune thresholds mid-cleaning and re-run every zone.

**The flag key** is `<detector>:<type>:<raw_ids>@<x>,<y>`, built by `flag_key`. For example, `stub:stub:124@533909,6359666`. `raw_ids` is the flag's sorted `raw_ids` field, empty when the flag has none, and `x,y` is the flag point rounded to the metre. The key leaves out fid and run order, so it depends only on the roads and the defect:

- **The same roads give the same key.** The detectors are deterministic, and rounding gives the same value for the same input.
- **A matched flag needs no update.** Type, `raw_ids` and the rounded location are all in the key, and `source` and `detector` are fixed per detector. A flag found again can differ from the stored one only in position, within the same 1 m cell, so the runner leaves it alone.
- **Corrections never change a key.** The detectors read `raw_labels`, which only repackaging rewrites. An annotator who deletes, moves or adds a road changes no flag on the next run. Only a config change does.
- **It only needs to hold within one package.** `raw_id` renumbers when a zone is repackaged. But repackaging drops pending flags and refuses zones with decided ones, so no key has to survive it.

## The gap detector

A gap is a dangling road end within `gap.max_distance_m` of another road, 30 m by default. The flag is a point at the dangling end, and it proposes a connector from that end to the other road.

- **Dangling end.** A row end with no other row within `connect_tolerance_m`. `dead_ends` checks rows here, not branches, so the end where two rows of one road meet is not dangling.
- **Edge-cut ends and scope.** An end within `zone_edge_tolerance_m` of the zone outline is skipped, because the road goes on outside the zone. The end must lie inside or touch a `kept` tile. The road it connects to may lie anywhere.
- **The other road.** One STRtree `dwithin` query finds the rows within the distance of each dangling end. A row of the end's own branch doesn't count, and nor does a row of any branch touching it. So a stub gets no connector back onto the road it hangs off, and the short last row of a dead-end road gets none onto its own first row. Of the rows left, the nearest wins, and on a tie the one stored first.
- **Snapping.** The connector runs from the dangling end to the nearest point of that row. If one of that row's own ends lies within `gap.snap_to_end_m` of that point, 5 m by default, it runs to that end instead. The connector starts exactly at the dangling end. A connector that ends on a row end ends exactly on a vertex. One that ends mid-segment ends on the line only to floating-point precision. The largest error on the 60 zones is 5e-10 m.
- **One flag per gap.** Two dangling ends facing each other would each propose a connector. Two ends close one gap when each connector runs to the other end's road and the ends lie within `gap.max_distance_m` of each other. Only one of the two gets a flag. A connector that ends on a row end wins, because it ends on a vertex. Otherwise the end with the lower x, then y, wins. The distance check keeps the two ends of a long road pair apart. The west ends of two parallel carriageways close one gap, and their east ends close another.
- **The proposal.** A `labels` row with `status = proposed`, `road_class = Other Road`, the first of `ADDED_ROAD_CLASSES`, and that class's `scale_class` and `buffer`. It has no `raw_id`, no `reason` and no `annotator`. Accepting it makes it `added` with reason `gap`. The connector is a straight 2D line of two points. The labels layer's Z is optional, so 2D lines are valid in it.
- **Flag key and `raw_ids`.** `gap:gap:<raw_ids>@<x>,<y>` from the dangling end. `raw_ids` are the `raw_id` values of the end's row and the row it connects to.
- **`source`.** `labels`.

## The stub detector

A stub is a dead-end branch shorter than `stub.max_length_m`, which is provisionally 30 m. The flag is a point at the dead end. The glossary calls this defect a dangling stub.

- **Branch.** `branches` line-merges the roads wherever exactly two road ends meet, so a road stored as several rows is one branch. The 30 m is measured along the branch, not along one row. The merge needs the two ends to share exact coordinates.
- **Dead end.** No other branch lies within `connect_tolerance_m` of the end, 0.5 m by default. The branch's own line doesn't count. `dead_ends` finds them with one STRtree `dwithin` query over every branch start and end.
- **Edge-cut branches are skipped.** The detector skips a branch if either end lies within `zone_edge_tolerance_m` of the zone outline, 1 m by default. The packager clipped it there, so its real length is unknown.
- **Scope.** The dead end must lie inside or touch a `kept` tile. Dead ends are still worked out against every road, so a short road that meets a road in a dropped tile is not a stub.
- **Where the flag goes.** It goes on the dead end. An isolated branch has two dead ends and gets one flag, at its start.
- **Flag key.** `stub:stub:<raw_ids>@<x>,<y>`, with the dead end's coordinates rounded to the metre.
- **`raw_ids`.** The sorted `raw_id` values of the rows in the branch. A row is matched to a branch when the branch covers it, so a duplicate row can appear in the `raw_ids` of its copy's branch too. On the 60 real zones, 65 of 313,964 rows match more than one branch, and every one is an exact or overlapping duplicate.
- **`source`.** `labels`.

## The duplicate detector

A duplicate is a road row that lies within `duplicate.max_distance_m` of one other row over at least `duplicate.min_overlap_share` of its length. The defaults are 10 m and 80%. The detector writes no proposal, because the two carriageways of a dual road also run close and parallel, so an annotator decides. `real` on the flag deletes the covered row, as [review-queue.md](review-queue.md) describes.

- **Coverage.** For each row, the detector buffers every other row by the distance and measures how much of the row lies inside one of those buffers. Candidate pairs come from one STRtree `intersects` query of the buffers.
- **One other row.** A row's coverage is measured against each other row on its own. A row covered 50% by one road and 50% by another is not a duplicate.
- **Short rows are skipped.** A row shorter than `duplicate.min_length_m`, 20 m by default, is never the covered row. Near a junction, most of a short row lies within 10 m of the road it meets. On the 60 zones, dropping the cut raises the count from 254 duplicates to 5,569.
- **Where the flag goes.** It goes at the middle of the covered row, which must lie inside or touch a `kept` tile.
- **One flag per pair.** If each row covers the other, the pair gets one flag, on the shorter row whose middle is in scope. A row that duplicates two others gets two flags.
- **Flag key and `raw_ids`.** `duplicate:duplicate:<raw_ids>@<x>,<y>` from the flag point, where `raw_ids` are the `raw_id` values of both rows.

## The crossing detector

An unnoded crossing is a point where two roads cross and the point is not a vertex of both. The detector only flags it. Joining the roads there would also join a bridge to the road under it.

- **Candidates.** One STRtree `crosses` query over the roads gives the pairs. Their intersection points are the candidate crossings, one flag each, so two roads that cross twice get two flags.
- **Shared vertex.** A crossing that is a vertex of both roads is a junction and gets no flag. The check is an exact match, so a junction whose two vertices are 1 mm apart is flagged. A crossing that is a vertex of one road only is still flagged, because the other road has no node there.
- **Touches.** A point where one road ends on the other is not a crossing.
- **Scope.** The crossing point must lie inside or touch a `kept` tile.
- **Flag key and `raw_ids`.** `crossing:crossing:<raw_ids>@<x>,<y>`, where `raw_ids` are the `raw_id` values of both roads.
- **No thresholds.** The `crossing` config section has only `enabled`.

## The overture detector

`overture` compares the labels with Overture roads. It places an `additional_reference_road` flag where Overture has a road and the labels don't, and a `missing_reference_road` flag on a stretch of label with no Overture road nearby. A `missing_reference_road` flag can also mean the label is misaligned. Both flags are areas. An `additional_reference_road` flag also proposes the missing road. The proposal is a `proposed` labels row copied from Overture, like a gap connector.

- **Reading Overture.** The detector reads only the rows whose bbox meets the zone bounding box grown by the match tolerance. The bbox covering column of the layer makes this a 0.5 s read. The rows are reprojected to the zone CRS. The layer must be WGS84, like every layer the `roads` command writes. `overture.path` names it, and `~` is expanded. The default is `overture_full.parquet`, which `roads --overture <raw> --all-classes` writes. It keeps every Overture road class, `service`, `unknown`, `path` and `footway` included. `overture_dense.parquet` lacks those classes and still works. A missing file stops the command before any zone runs, unless both second-source detectors are disabled.
- **Samples.** Every label row and every Overture row is sampled at evenly spaced points at most `sample_spacing_m` apart, 5 m by default, ends included. Each sample stands for the line around it, up to half the way to each neighbour, so the samples of a row add up to its length.
- **Matching.** A sample is matched when the other source has a line within `match_tolerance_m`, 15 m by default. One STRtree `dwithin` query per side does this. Overture samples are matched against every label road. Label samples are matched against Overture roads of every class in the layer. So with the full layer, a label on a `service`, `unknown` or `footway` road counts as matched.
- **Scope.** Only unmatched samples inside or touching a `kept` tile count. Matching still uses every road, including roads in dropped tiles.
- **Stretches.** Unmatched samples less than 1.5 spacings apart, 7.5 m by default, belong to one stretch. The detector takes the connected components of that neighbour graph, so a stretch continues across row ends and junctions. Its length is the sum of its samples' shares.
- **Minimum length.** An `additional_reference_road` stretch shorter than `missing_min_length_m`, 100 m by default, gets no flag. For `missing_reference_road`, the minimum is `phantom_min_length_m`, 50 m.
- **Class toggles.** `missing_classes` maps each Overture `road_class` to on or off. Only roads of a class that is on produce `additional_reference_road` flags. A class not listed is off. The default config switches on every car class and `track`. It lists `service` and `unknown` as off, and leaves out `path`, `footway` and the other non-car classes. `missing_reference_road` ignores the toggles.
- **The flag area.** The flag is the bounding box of the stretch's samples, grown by the match tolerance and rounded outwards to the metre. It is a single-part rectangle, never a line. An `additional_reference_road` flag's box also holds its whole proposal.
- **The proposal.** For each Overture line an `additional_reference_road` stretch lies on, the detector takes the piece from its first to its last unmatched sample, grown by one sample step at each end, so it reaches the matched part or the line's own end. Pieces that meet end to end are merged. A label row is one LineString, so each merged line gets its own flag and proposal: a stretch over a T junction gives three. An end within the match tolerance of a label road is extended to the nearest point on it, so an accept joins the two roads, as it does for a gap connector. The proposed row has `data_source = overture`, the default added road class and no `raw_id`, `reason` or `annotator`. A re-run compares the proposal as it does a gap connector, and replaces a pending flag whose proposal changed.
- **Flag key and `raw_ids`.** `overture:<type>:<raw_ids>@<x>,<y>`, from the centroid of the area. A `missing_reference_road` flag's `raw_ids` are the label rows its samples were taken from. An `additional_reference_road` flag has none.
- **`source`.** `overture`.

## The invalid_car_reference_road detector

`invalid_car_reference_road` flags a stretch of label where Overture has a road, but only one no car drives on, such as a track or a footway. The label may be a tyre track that CDNGI mapped as a road. The flag is an area.

- **Labels checked.** Only labels whose `road_class` is on in `label_classes`. The default is `Other Road` alone.
- **Non-car classes.** `non_car_classes` maps an Overture `road_class` to on or off. The defaults are `track`, `path`, `footway`, `bridleway`, `cycleway`, `steps` and `pedestrian`. Every other class counts as a car road, `service` and `unknown` included.
- **Flagged samples.** A label sample is flagged when a non-car road lies within `overture.match_tolerance_m` and no car road does. A label with no Overture road nearby at all is `missing_reference_road`'s case, so the two flags never cover the same sample.
- **Shared rules.** It takes the Overture layer, the tolerance and the sample spacing from the `overture` section, and the sampling, stretch, scope and area rules of the `overture` detector. Only the minimum length, `min_length_m`, is its own. It is 100 m by default.
- **Flag key and `raw_ids`.** `invalid_car_reference_road:invalid_car_reference_road:<raw_ids>@<x>,<y>`, from the centroid of the area. `raw_ids` are the label rows its samples were taken from.
- **`real` deletes.** Like `missing_reference_road`, `real` deletes the named rows that lie wholly inside the area, with reason `invalid_car_reference_road`. [review-queue.md](review-queue.md) covers this.
- **`source`.** `overture`.

## Details that matter

- **The config is the only place for thresholds.** The dataclasses in `detectors.py` have no defaults. Every value comes from the YAML, so the file the run records is the whole truth about that run.
- **`detector_runs` records every run,** even one with every detector disabled.
- **The counts are what the detectors found this run.** A found flag that matches a stored flag, or another found flag, is counted but not written again.
- **The edge-cut rule is for stubs only.** A road the zone edge cut is still a real duplicate or a real crossing inside the zone, so `duplicate` and `crossing` don't skip it. `overture` measures only the part of a stretch inside the kept tiles, so the cut doesn't matter to it.
- **The snapshot holds no `deleted`, `added` or `proposed` rows.** A gap connector, pending or accepted, connects nothing for any detector, so the gap is found again on every run. Its flag keeps its key, so a decided gap flag stays decided and gets no twin.
- **Proposal fids come from the GeoPackage.** `_write_proposals` appends the rows and reads back every labels fid above the largest one before. GDAL creates the fid column with `AUTOINCREMENT`, so new fids are always above every older one. If writing the proposals or the flags fails, every labels row above that fid is deleted again. `detect` refuses a zone that QGIS has open, so no one else writes rows meanwhile.
- **Multi-part raw label geometries are split** into one road per part, all with the same raw_labels fid.
- **Flags are 2D.** Raw labels from a real zone can be `LineString Z`. `load_zone` drops the Z, so every flag point is 2D.
- **Deleting pending flags uses plain SQLite.** The GeoPackage delete triggers are plain SQL, so the R-tree and feature count stay right. Inserts go through GDAL, because the insert triggers call GDAL's `ST_*` functions. The merge never updates a row, so it needs no GDAL update path. Any `UPDATE` on the layer compiles triggers that name `ST_*` functions.

## Why it's like this

- **Model-agnostic, GeoPackage-only input.** KEL-11 user story 13 keeps cleaned test labels from being biased towards the project's own model. The tests run `detect` on a zones folder holding only the GeoPackages.
- **One config, recorded per run.** KEL-11 user story 14: tune without code changes, and know which settings produced each flag.
- **Kept tiles only, and no edge-cut ends.** KEL-11 user stories 7 and 6: flags never point where annotators are told not to edit, and clipping artefacts don't flood the queue. The check is on the flag point, not only the road, because a road that touches a kept tile can have its dead end in a dropped one.
- **Vectorised STRtree queries.** The KEL-11 dry run found that per-segment loops with geometry unions don't finish on dense urban zones. With these queries, `detect` with all three detectors runs all 60 zones in 57 s. It places 1,532 stubs, 254 duplicates and 119 crossings. The densest zone, CapeTown_Fynbos_-33p96_18p61_Urban, takes 10 s.
- **Gaps are proposals.** KEL-11 user stories 1 and 2 ask that closing a gap take one keystroke, and that accepting the connector reconnect the graph. So the connector snaps exactly to the other road, and to that road's end when the end is near.
- **Not the own road, nor a touching one.** Without this rule, the 60 zones give 39,031 gap flags at the default distance. Most of them point from a short dead end back onto the road it hangs off. With it they give 2,989, and the one-flag-per-gap rule brings that to 2,735. The KEL-11 dry run counted 5,407 gaps. Its notes say only "dangling ends with another segment within 30 m", so whether it counted both ends of a gap is unknown. `gap` alone runs all 60 zones in 24 s. The median zone has 33 gaps for Urban, 7 for PeriUrban and 0.5 for Rural. The dry run's median for Urban was about 74.
- **Duplicates and crossings propose nothing.** KEL-11 user stories 4 and 5. Parallel carriageways and bridges have the same geometry as these defects, so an annotator decides. KEL-98 made `real` on a duplicate delete the covered row, which leaves the call to the annotator but saves the hand edit.
- **Shared vertices, not `crosses` alone.** The KEL-11 dry run counted 1,496 crossings over the 60 zones. That was every `crosses` pair. Of the 1,381 crossing points inside kept tiles, 1,262 are vertices of both roads: roads stored as one row through a junction. Only the other 119 are unnoded.
- **Overture flags are areas, and only `additional_reference_road` copies a road.** KEL-5 and KEL-51 kept Overture out of the labels, because it is ODbL. In KEL-98 the maintainer allowed copying when `data_source = overture` records it, as [ADR 0003](../adr/0003-overture-geometry-in-labels-with-attribution.md) explains. The flag stays a box grown and rounded outwards, because area flags must be single-part polygons, which is what the QGIS project's polygon flag layer holds. Only the unmatched piece is copied. The matched parts already lie on a label road, and copying them would make duplicates.
- **Sampled `dwithin` matching.** The KEL-11 dry run found that sampling every 5 m and querying an STRtree with `dwithin` works on every zone. On the 60 zones, 16.1% of label length in kept tiles has no Overture road within 15 m, and 31.6% of Overture length has no label. The dry run's 40% for Overture included tracks. `overture` alone runs all 60 zones in 127 s at 2.3 GB peak memory. It places 15,877 `additional_reference_road` and 21,371 `missing_reference_road` flags with the default config.
- **Tracks are on, and the annotator decides.** Faint vehicle tracks are not roads under the ROSA definition, and CDNGI `Track` is in the ignored section of `CDNGI_ROAD_CLASSIFICATION`. But OSM, and so Overture, tags many real gravel roads in rural zones as `track`. With tracks off, a road of several kilometres that CDNGI lacks got no flag: in SucculentKaroo_-29p30_17p38_Rural every unmatched Overture road in the kept tiles was a track, the longest stretch about 9.8 km. So `track` is on, and the annotator rejects a flag that holds only a faint track. A label still counts as matched by a track, because Overture maps a road there.
- **A detector of its own, not a third `overture` flag type.** KEL-97 chose this. It has its own `enabled` and `hidden`, so the maintainer can hide it from the queue and keep the other second-source flags. The cost is a second read of the Overture layer per zone.
- **`Other Road` on `track` by default.** The KEL-90 spike measured the 60 zones. 4.6% of label length in kept tiles is matched only by non-car classes, 8.9% in rural zones and 2.9% in urban ones. 88% of that length is `Other Road` on `track`, which is 12.2% of all `Other Road` length. The maintainer recorded a go on 2026-12-02.
- **`service` and `unknown` are car roads.** KEL-89 counts them as matches for `missing_reference_road`, and keeps them off for `additional_reference_road`. The KEL-90 spike also counted every class outside the non-car list as a car road.
- **`overture_dense.parquet` is kept as it is.** KEL-89 user story 14. The full layer is a separate file, so a config that still names the old layer gives the same flags as before.
- **Overture only, not OSM.** KEL-51 narrowed KEL-11: Overture against CDNGI is the comparison that matters, so OSM and the toggle for "one or both sources must agree" are out.
- **One snapshot for every flag.** A detector that read the live labels flagged the annotators' own work. Marking a `not_a_road?` flag real deletes the label, and the Overture track under it then looked missing, so `additional_reference_road` asked again about a road the annotator had just rejected. On SucculentKaroo_-30p88_18p74_Rural, 2 of the 4 `additional_reference_road` flags were such repeats, over 10.4 km of deleted labels. With the snapshot, every detector judges the same uncorrected roads, and a re-run with an unchanged config changes no flag.
- **Merge by key, keep decided flags.** KEL-11 user story 15 asks that re-running on a partly reviewed zone never wipes work, so the team lead can tune thresholds mid-cleaning. KEL-49 also keeps pending flags that are found again in place, so their fids are stable across re-runs.

## Weak spots and ideas

- **Defects the annotators make are never flagged.** By design. A road an annotator draws that dangles, crosses another road unnoded or duplicates one is not in the snapshot, so no detector sees it. Nor does a fix that misses: a pending flag stays pending after its road is corrected in QGIS, until someone decides it.
- **A flag can point at a road that is gone.** By design. Once an annotator deletes or moves a road, a pending flag on it still shows where the raw road was.
- **Rounding to the metre can merge or split keys.** Observed for merging: two flags with the same type and `raw_ids` in the same 1 m cell get the same key, and only the first is written. A coordinate that sits on a .5 m boundary rounds the same way on every run, but a sub-millimetre change can flip it.
- **A matched flag keeps its old point.** Observed. A flag found again within the same 1 m cell keeps its stored geometry, which can be up to about a metre from the new one.
- **The zone outline is a box.** Observed. It is the tile grid's bounding box, which equals the zone COG bounds. Suspected: if a zone's valid data is not rectangular, for example a NaN-padded edge, roads would end at the data edge, not at the box, and the detector would flag those ends as dead ends.
- **A near-miss join splits a branch.** Suspected. Two rows whose ends are 0.3 m apart count as connected for `dead_ends`, but `line_merge` does not join them. A long road stored that way is checked row by row, so its short last row can still be flagged.
- **A loop counts as dead at both ends.** Observed. A closed road whose start equals its end touches only itself. If it is shorter than the threshold, it gets a stub flag.
- **The connect tolerance is very tight.** Suspected. 0.5 m treats a road that stops 1 m short of another as a dead end. That is right for a stub. Such a near-miss now also gets a gap connector, so a short one shows up as both a stub and a gap.
- **A key-format change gives decided flags a pending twin.** Suspected. A decided flag keeps the key it was placed with. If a detector's key format changes, as it did for `stub` in KEL-49, the next run adds a pending twin next to each decided flag. When the stub key changed, the real zone packages had no `flag_key` field yet, so no decided flag uses the old format.
- **A mid-segment connector joins the road graph only once accepted.** Observed. `native_adjacency` in `generator/artifacts.py` builds the road graph for `generate`, and it joins lines only at shared vertices. A connector that ends mid-segment touches the other road, but the road has no vertex there. On the 60 zones that is 2,113 of 2,734 connectors. Accepting one adds the connector's end as a vertex of the other road, which stays `kept`. [review-queue.md](review-queue.md) explains this.
- **Parallel carriageways get connectors at their ends.** Observed. The synthetic carriageways are 20 m apart and dangle at both ends, so each pair of ends gets a connector, which the annotator rejects. Suspected: real carriageways end at junctions, so few of them dangle. This was not counted on the 60 zones.
- **A connector can cross another road.** Suspected. The detector picks the nearest row and does not check what lies between. A connector that crosses a third road would add an unnoded crossing.
- **One flag per gap handles only a pair of ends.** Suspected. Three or more dangling ends close together can still give two connectors for what is one gap.
- **The counts differ by one.** Observed. On the 60 zones `detect` reports 2,735 gaps but writes 2,734 flags, because two found flags shared a key.
- **Near-duplicate rows can give tiny connectors.** Suspected. Two copies of a road whose ends are 0.5 to 30 m apart and that never come within 0.5 m of each other are separate branches. Each copy's end then gets a connector to the other copy. The synthetic near duplicate comes within 0.5 m at one end, so it gets none.
- **A proposal deleted by hand keeps its flag forever.** Observed, by design, and tested. If someone deletes the `proposed` row in QGIS, the flag stays pending with its `proposal_fid` pointing at nothing. The runner never replaces it, because it is no longer plain detector output.
- **`snap_to_end_m` is a guess.** Suspected. 5 m was not tuned on the real zones. Of the 2,734 connectors, 621 end on a vertex of the other road.
- **A duplicate flag sits on the middle of the row, not the overlap.** Suspected. A row that is 80% covered can have its uncovered 20% in the middle, and then the flag lies a little off the second road.
- **Short duplicates are missed.** By design. An exact copy of a row shorter than 20 m gets no flag.
- **Carriageways farther apart than 10 m are not flagged.** Observed. The synthetic `parallel_carriageways` pair is 20 m apart and gets a flag only with a wider distance. The test uses 25 m. Suspected: real dual carriageways wider than 10 m are not flagged at the default either. Their spacing on the 60 zones was not measured.
- **The shared-vertex check is exact.** Suspected. A junction drawn with two vertices a few millimetres apart counts as unnoded. The 119 crossings on the 60 zones were not checked for this.
- **A proposal can double back over a matched middle.** Suspected. A piece runs from the first to the last unmatched sample on its line. If one stretch holds two unmatched runs of the same Overture line, joined through other lines, the piece also covers the matched part between them.
- **Proposal ends join the raw roads, not the current labels.** Observed in the code. The detector snaps an end to a `raw_labels` road. If an annotator deleted that road, accepting the proposal leaves the end unjoined. A road drawn by hand is never a snap target.
- **Splitting stretches into lines changes the flag counts.** Observed in the code, not measured on the 60 zones. A stretch over a network becomes one flag per merged line, so the `additional_reference_road` counts below are now low.
- **Big unmatched networks give huge flags.** Observed, before KEL-98 split stretches into lines. Because a stretch continues across junctions, a road network Overture lacks entirely becomes one flag. On the 60 zones, 173 of 37,248 flags are over 500 ha, and 44 are bigger than a tile, which is 2,621 ha. The largest is a 19,717 ha `missing_reference_road` in AzonalVegetation_-30p63_20p09_Rural. The median flag is 2.0 ha for `additional_reference_road` and 1.2 ha for `missing_reference_road`. Idea: split a stretch at tile edges after the length check, so no flag is bigger than about a tile.
- **The flag volume is high.** Observed. 37,248 flags over 60 zones, against about 1,900 from the label-only detectors. The minimum lengths and class toggles are provisional and need tuning before annotators see this queue. `missing_reference_road` flags outnumber `additional_reference_road` flags, although 16% of label length is unmatched against 32% of Overture length. Suspected: many short unmatched stretches between 50 m and 100 m.
- **Tracks add many `additional_reference_road` flags.** Observed. Counted on each zone's `_overture.gpkg` at the default thresholds, tracks add about 6,500 `additional_reference_road` flags over the 60 zones. Most are in urban and peri-urban zones, for example 829 in Fynbos_-33p65_19p03_PeriUrban and 432 in Worcester_SucculentKaroo_-33p648_19p45_Urban. The two rural Succulent Karoo zones get 3 and 4. The flag counts above predate this change. Idea: a longer minimum length for tracks only. A 1 km minimum would leave about 2,100.
- **The config keys use the old flag names.** Observed. `missing_min_length_m` and `missing_classes` apply to `additional_reference_road`, and `phantom_min_length_m` to `missing_reference_road`. KEL-91 renamed only the flag types, so a reader can take `missing_` to mean `missing_reference_road`. Idea: rename the keys to `additional_min_length_m`, `additional_classes` and `missing_min_length_m`, with a config migration.
- **The evidence for `invalid_car_reference_road` is weak so far.** Observed. In SucculentKaroo_-30p88_18p74_Rural, the only zone with decisions at the time, the 17 deleted `Other Road` rows had no Overture road nearby at all. The new detector places 5 flags there and none covers a deleted row. KEL-90 records no marked results for the spike's sample of 50 stretches. Hide the detector if annotators reject most of its flags.
- **`overture.enabled: false` does not switch the `overture` section off.** Observed. Its `path`, `match_tolerance_m` and `sample_spacing_m` still drive `invalid_car_reference_road`, and `DetectorConfig.load` still checks the file while that detector is on. Idea: move the three keys to a shared second-source section.
- **The full layer drops some `missing_reference_road` flags.** Suspected. A label on an Overture `footway` or `path` now counts as matched. A `Street` that lies only on footways gets no flag from either detector, because `Street` is off in `label_classes`. The spike counted 167 km of `Street` matched only by non-car classes over the 60 zones.
- **The tolerance is the same for every class.** Suspected. 15 m may be too tight for wide freeways, where Overture draws the centreline and CDNGI each carriageway, and too loose in dense grids, where a street can be matched by its neighbour 15 m away.

## Code map

- `src/sentinel2data/cli.py`, `detect`: the CLI entry point. Loops over zones, collects refusals and prints counts.
- `src/sentinel2data/configs/detectors.yaml`: the default thresholds and toggles.
- `cleaning/detectors.py`, `DetectorConfig`: the config schema and its strict YAML parser.
- `cleaning/detectors.py`, `Zone`, `DETECTORS`: what a detector sees, and the name-to-detector registry. The registry key must match a `DetectorConfig` field.
- `cleaning/detectors.py`, `gap_flags`: the gap detector. `_branch_of_rows` maps rows to branches and `_one_flag_per_gap` drops the second end of a gap.
- `cleaning/detectors.py`, `branches`, `dead_ends` and `stub_flags`: the stub detector.
- `cleaning/detectors.py`, `duplicate_flags` and `crossing_flags`: the flag-only detectors. `_flags_from_labels` builds the flag rows for all three.
- `cleaning/detectors.py`, `overture_flags`: the second-source detector. `_read_overture`, `_sample`, `_near`, `_stretches`, `_flag_area` and `_overture_area_flags` do the read, sampling, matching, grouping, area and flag rows.
- `cleaning/detectors.py`, `_overture_proposals`, `_unmatched_piece` and `_joined_to_labels`: the `additional_reference_road` flags and the Overture roads they propose.
- `cleaning/detectors.py`, `invalid_car_flags`: the `invalid_car_reference_road` detector, on the same helpers.
- `cleaning/detectors.py`, `flag_key`: builds a flag key. Every detector uses it.
- `cleaning/contract.py`, `is_pending_detector_output`: the rule that the runner and the packager share.
- `cleaning/detect.py`, `detect_zone`: runs one zone, with the open-file and schema checks.
- `cleaning/detect.py`, `load_zone` (reads `raw_labels`), `_as_flag_rows`, `_merge_flags` and `_record_run`: GeoPackage reads and writes. `_as_flag_rows` sets `decision = pending`; `_merge_flags` applies the re-run rule. `_read_proposals` and `_write_proposals` read and write the `proposed` rows. `ProposedRoad` is a proposed road and its `data_source`.
- `tests/sentinel2data/test_detect.py`: end-to-end tests of the runner and `stub` on the packaged synthetic zone.
- `tests/sentinel2data/test_geometry_detectors.py`: end-to-end tests of `duplicate` and `crossing`.
- `tests/sentinel2data/test_detect_gap.py`: end-to-end tests of `gap` and its proposals.
- `tests/sentinel2data/test_detect_overture.py`: end-to-end tests of `overture`, each with an Overture layer written by `synthetic_zone.write_overture`.
- `tests/sentinel2data/test_detect_invalid_car.py`: end-to-end tests of `invalid_car_reference_road` on Overture layers of mixed classes.
