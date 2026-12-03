# Zone cleaning

How `sentinel2data.cli build-zones` turns the frozen baseline into zone packages, one folder per annotator, each holding the zone packages that annotator opens in QGIS to clean.

> **Status, 2026-11-23.** This feature is in progress. The packager landed in commit `6a5f2b3` and KEL-9 is in review, with its manual QGIS check still open. KEL-47 added the flag key, the detector-run layer and the pending-output rule to the contract. KEL-48 added the `detect` command and its first detector, `stub`, described in [detectors.md](detectors.md), and KEL-49 made its re-runs idempotent. KEL-52 added the review core, described in [review-queue.md](review-queue.md). The packager now also writes the NIR band and, with `--overture`, the zone's Overture roads. The assembler from KEL-5 does not exist yet. KEL-92 renamed `package-zones` to `build-zones` and added the allocation and the annotator layout. On 2026-12-02 KEL-93 made this package version 2. Labels carry a `reason` in place of `defect`, and the package records its version. KEL-94 added `migrate-zones`, described in [zone-migration.md](zone-migration.md). The usage guides are [Clean by hand in QGIS](../guides/clean-by-hand.md), [Change a detector or the packager](../guides/change-detector-or-packager.md) and [Migrate an annotator's zones](../guides/migrate-zones.md).

## Core idea

Cleaning happens per zone, not per tile. For each zone, the packager writes one GeoPackage that holds two copies of the zone's roads. One copy is the raw labels, which stay frozen. The other is the labels layer, which annotators edit in place. Each road row in both copies carries the same `raw_id`, so every cleaned row traces back to at most one raw row. Every changed row carries a `status` that says what happened to the road and a `reason` that says why, and each status allows its own short list of reasons. The packager also writes a QGIS project that opens the GeoPackage with styling, value lists and the reference imagery already set up. Given a second source, it writes that source's roads to a separate file, and the project shows them as a read-only reference. An allocation file says which annotator owns each zone. Each annotator gets one folder with their owned zones by split, and their own copy of each shared zone. It refuses to rebuild a zone that already holds cleaning work. Pending detector output does not count as cleaning work, because a detector re-run regenerates it. `migrate-zones` rebuilds such a zone and copies the old package's label rows and tile reviews into the new one, as [zone-migration.md](zone-migration.md) describes.

## How it works

1. **Find the zones.** `find_zones` reads the pre-split imagery folder the same way `generate` does and maps each zone filename to its split and COG path. A `--zone` name with no COG stops the command before any zone is built.
2. **Check the allocation.** `Allocation.load` reads the `--allocation` CSV, and `check_against_imagery` compares it with the imagery. A malformed file, a zone left out or listed twice, a zone with no imagery or a split that differs from the imagery's folder stops the command before anything is written.
3. **Place each copy.** `Allocation.copies` gives each zone's folders under `--output-dir`: `<owner>/<Train|Val|Test>/<zone>/` for an owned zone, and `A/Shared/<zone>/`, `B/Shared/<zone>/` and `C/Shared/<zone>/` for a shared zone. Steps 4 to 9 run once per copy, so a shared zone is built three times.
4. **Check the existing package.** If `<zone>.gpkg` already exists, `package_zone` first looks for a `-wal` file next to it. A `-wal` file means QGIS has the file open, so the zone is refused even with `--overwrite`. Then `zone_cleaning_work` lists any cleaning work in the file, ignoring pending detector output. Any work refuses the zone unless `--overwrite` is given. With `--overwrite`, the old file is renamed to `<zone>.gpkg.<timestamp>.bak` first.
5. **Rebuild the raw labels.** `raw_labels` reads the roads parquet inside the zone's bounding box, reprojects them and clips them to the zone. Then it drops the excluded classes. It reads the class list from the baseline's `generation_report.yaml`. It merges lines that the clip split at their own vertices and explodes multi-part lines into one row per piece. Then it sorts the rows by geometry and class and numbers them from 1 as `raw_id`.
6. **Write the GeoPackage.** `write_zone_gpkg` writes the contract layers to a hidden `.tmp` file, which then replaces the real file:
   - `raw_labels` holds the rows from step 5.
   - `labels` copies them with `status = kept`, and `reason` and `annotator` empty.
   - `tiles` is the zone's `tile_status` table from the baseline, with `reviewed = False` and empty `note` and `annotator` added.
   - `flags` is created empty.
   - `detector_runs` is created empty. It is a table with no geometry.
   - `label_reasons` lists the allowed (`status`, `reason`) pairs, one row each. The QGIS form reads it.
   - `package_metadata` has one row, `package_version = 2`.
7. **Write the Sentinel-2 imagery.** `write_s2_imagery` reads bands 1 to 4 of the zone COG, which are B4, B3, B2 and B8: red, green, blue and NIR. It stretches each band over the whole zone with the generator's `enhance_rgb` gamma and CLAHE, and writes `<zone>_s2_rgbnir.tif` as 8-bit, with 0 kept for no data.
8. **Write the Overture roads.** With `--overture`, `write_overture_roads` reads the second-source roads around the zone with `load_zone_roads`, the same clip the raw labels use. It keeps `road_class` and writes one 2D LineString per row to `<zone>_overture.gpkg`. Without `--overture`, any old copy of that file is deleted.
9. **Write the QGIS project.** `write_zone_project` builds the `.qgs` XML directly, with no QGIS install needed.
10. **Report.** The CLI builds every copy it can. It prints each refusal by its path, such as `B/Train/<zone>`, and exits with code 1 at the end if any copy was refused.

## Details that matter

- **The allocation file.** `src/sentinel2data/configs/allocation.csv` has one row per zone: `zone`, `split`, `owner` and `shared`. Owners are the codes `A`, `B` and `C`, never names, because the repo is public. Its rows come from the allocation tables in the cleaning methodology doc. Each annotator owns 20 zones. Three test zones are shared, one per urbanisation stratum, and each is owned by a different annotator, so each annotator cleans 22 copies. The owner of a shared zone owns the published copy. `--allocation` is required and has no default, so a run on other imagery, such as the synthetic test zones, cannot pick up the real file by mistake.
- **A shared zone sits only under `Shared`.** Its owner gets no second copy under `Test`. Every copy of a shared zone is a whole zone folder, built from the same inputs, so the three copies start identical, `raw_id` included.
- **Finding packages.** `find_packaged_zones` in `cleaning/detect.py` walks the zones folder at any depth. A zone folder is any `<zone>/` that holds `<zone>.gpkg`, so `<zone>_overture.gpkg`, `.bak` and `.tmp` files are skipped. Each package's key is its folder's path relative to the zones folder, such as `A/Shared/<zone>`, so the three copies of a shared zone never collide. `detect`, `rewrite-qgis-project`, `progress`, `needs-qgis` and `precision` all use it. So they work on the whole tree, on one annotator's folder, on one split folder or on an older flat folder of zones. Their `--zone` takes a zone filename, which picks every copy of it, or a key, which picks one.
- **The annotator comes from the path.** `annotator_of` in `cleaning/allocation.py` reads `<code>/<Shared|Train|Val|Test>/<zone>` from the end of a zone folder's absolute path. So `precision --by-annotator` groups correctly even when run on one annotator's folder. A zone outside the layout counts as `No annotator`. The `All zones` lines still add up every copy, so a shared zone's flags count once per annotator who cleaned it.
- **The contract.** `cleaning/contract.py` fixes the layer names and the allowed values. Label `status` is one of `kept`, `modified`, `added`, `deleted` or `proposed`. `LABEL_REASONS` holds the methodology's label layer standard, the reasons each changed status allows:

  | status | reasons |
  | -- | -- |
  | added | gap, additional_overture_road, identified_satellite_road, temporally_added, parallel_lines |
  | deleted | stub, missing_overture_road, invalid_car_overture_road, identified_satellite_no_road, duplicate, temporally_removed, parallel_lines |
  | modified | misalignment, crossing, parallel_lines |

  `kept` and `proposed` rows have no reason. Flag `type` is one of `gap`, `stub`, `duplicate`, `crossing`, `additional_overture_road`, `missing_overture_road` or `invalid_car_overture_road`. Flag `decision` is one of `pending`, `real`, `not_defect` or `needs_qgis`.
- **The flag schema.** `FLAG_FIELDS` in `contract.py` holds the flag field names, order and types: `flag_key`, `type`, `detector`, `source`, `raw_ids`, `proposal_fid`, `decision` and `annotator`. `empty_flags` builds the layer from it, and the QGIS project gives every field in it a config. Every field except `decision` and `annotator` is read-only in QGIS.
- **The flag key.** `flag_key` is a string the detector sets. It must be the same for the same suspected defect on every run, so a re-run can match the flag it placed before and leave a decided flag alone. The contract fixes only the field. [detectors.md](detectors.md) describes how the key is built and how a re-run uses it.
- **The package version.** `package_metadata` records `PACKAGE_VERSION`, now 2. A package with no such table is version 1, which had `defect` where version 2 has `reason`. Only `migrate-zones` reads a v1 package, as [zone-migration.md](zone-migration.md) describes. `rewrite-qgis-project` refuses one, because a v2 project's reason list needs the v2 column and table.
- **The detector-run layer.** `detector_runs` gets one row per detector run: `run_at`, an ISO 8601 UTC time, and `config`, the run's full detector config as JSON. `DETECTOR_RUN_FIELDS` in `contract.py` holds the schema.
- **`raw_id` depends only on the clipped geometry and the road class.** The sort key is the hex WKB of the line, then `road_class`. Shuffling the parquet rows gives the same `raw_id` values, and a test checks this. A road that leaves and re-enters the zone becomes one row per piece.
- **What counts as cleaning work.** `zone_cleaning_work` reports any of the following:
  - a row count or `raw_id` set in `labels` that differs from `raw_labels`, which catches both added and deleted rows
  - any `status` other than `kept`
  - any `reason` or `annotator` value
  - any label geometry that is not exactly equal to its raw geometry
  - any tile with `reviewed` set, or with a `note` or `annotator`
  - any flag whose `decision` is not `pending`, including an empty one
  - any flag with an `annotator`
  - a file it cannot read as a zone GeoPackage

  It ignores pending detector output. That is every `pending` flag with no `annotator`, and every `status = proposed` label row with no `annotator` that such a flag's `proposal_fid` points at. QGIS stamps `annotator` whenever someone saves a row, so a stamped row is human work even while its flag is pending. A `proposed` row whose flag is decided or missing still counts as a status other than `kept`. It never reads `detector_runs`, so zones packaged before that layer existed still repackage. It checks geometry only when no other label work was found. It does not check tile `status` or tile geometry.
- **A packaged zone's project can be written again on its own.** A project holds the styling of the moment the zone was packaged, so a styling change leaves older zones with the old one, and a flag whose type the project has no category for is not drawn. `rewrite_zone_project` writes `<zone>.qgs` from the packaged zone with the current styling and touches nothing else, which repackaging cannot do once a zone holds cleaning work. `sentinel2data.cli rewrite-qgis-project` runs it per zone and refuses a zone open in QGIS, because QGIS would save its own copy of the project back. It also refuses a package of another version. It reads the CRS and extent from the zone's Sentinel-2 raster, which the packager wrote from the zone COG on the same grid, and the road columns from the `raw_labels` layer, so with unchanged code it reproduces the project byte for byte. A test pins that.
- **Raw labels come from the parquet again, not from the baseline dataset.** The baseline directory supplies only the `tile_status` table and the excluded classes. If `generation_report.yaml` is missing, the packager falls back to `EXCLUDED_ROAD_CLASSES`, which is Footpath, Track and Slipway.
- **Columns that hold lists or dicts are dropped.** `_is_scalar` checks the first non-null value of each column. On CDNGI the road columns kept are `data_source`, `road_class`, `scale_class`, `buffer` and `surface`.
- **The Sentinel-2 stretch covers the whole zone.** The generator stretches each tile on its own, so a pixel can look different in the zone imagery and in the tile imagery. A pixel that is NaN in any of the four bands is 0 in all four. The file uses 256 px deflate blocks and average overviews at 2, 4, 8 and 16. Its photometric tag is `MINISBLACK`, not `RGB`, because GDAL would read the fourth band of an RGB file as alpha.
- **The QGIS project encodes the editing rules.** Layers from top to bottom are Flags (points), Flags (areas), Labels, Raw labels, Overture roads, Tiles, Sentinel-2 RGB, Sentinel-2 false colour and NGI aerial. Overture roads is there only when the zone was packaged with `--overture`.
  - The two flag layers read the one `flags` table, filtered by geometry type.
  - Each flag type has its own colour, and on the points layer its own marker shape. `FLAG_TYPE_STYLES` in `qgis_project.py` holds the styles and must cover every type in `FLAG_TYPES`. Every flag is labelled with its fid, its type and its decision once it has one, for example `#12 stub · real`. The fid leads, because the review panel names the flag it is on by fid, so the annotator can tell which of several flags of one type the panel means.
  - A flag decided `real` or `not_defect` is drawn grey. A `needs_qgis` flag keeps its type style, because it marks work still to do in QGIS. An expression on `decision` and `type` picks each flag's legend class, so no extra field stores whether a flag is decided.
  - Raw labels are read-only and drawn as a 1.6 mm yellow casing.
  - Overture roads are read-only and drawn as white circles with a black outline every 4 mm, so they never look like a solid label line.
  - Snapping is off at start, as in any new QGIS project. The project sets it to advanced mode, so once an annotator turns it on, it snaps to Labels and Raw labels only. QGIS's default mode would snap to every layer, Overture roads included.
  - Sentinel-2 RGB draws bands 1, 2 and 3. Sentinel-2 false colour reads the same file and draws bands 4, 1 and 2, which are NIR, red and green.
  - A new label row defaults to `status = added` and `road_class = Other Road`.
  - The `reason` drop-down is a value relation on the `label_reasons` table, filtered by `"status" = current_value('status')`. So it offers only the reasons the row's status allows, and changing the status changes the list. The table is in the project for the drop-down, but not in the layer tree.
  - A hard constraint built from `LABEL_REASONS` by `_reason_rule` refuses any other pair. An `added`, `deleted` or `modified` row needs one of its reasons, and a `kept` or `proposed` row needs none. QGIS will not save a new road until it has a reason.
  - The `road_class` drop-down offers only Other Road, Main Road and Street.
  - `buffer` and `scale_class` are read-only. A default expression that QGIS reapplies on every save recomputes both from `road_class`, using `CDNGI_ROAD_CLASSIFICATION`. Other Road gets 5 m, Main Road 8 m and Street 4 m.
  - A hard constraint makes a row with a `raw_id` keep its raw class. QGIS will not save a reclassified existing road.
  - `annotator` defaults to `@user_full_name` and updates on every save, in labels, tiles and flags.
  - Splitting a road copies its `raw_id` to both pieces. That is QGIS default behaviour, and `qgis_inspect.split_road` tests it.
  - The reference imagery is an XYZ layer from `aerial.openstreetmap.org.za`, up to zoom 20.
  - Every local path starts with `./`, so the folder works after it is copied to another machine.
- **Layer ids start with `rosa_zone_`.** QGIS throws away a saved layer id of 10 characters or fewer. The tree node then points at nothing, and the layer is missing from the panel.
- **A failed run leaves no half-written GeoPackage.** The `.tmp` swap ensures this. The `.tif` and `.qgs` are written in place and are always overwritten on a repackage.

## Why it's like this

- **One GeoPackage per zone, edited in plain QGIS.** KEL-5 chose GeoPackage because it is reliable in QGIS. KEL-9 requires the project to work with no plugin, so hand-cleaning can start before the review queue exists. Editing per zone keeps tile seams consistent, because the assembler will merge the zones into one road layer and rerun `generate`.
- **Frozen raw labels next to editable labels.** The paper compares raw labels with cleaned labels, so every raw row must survive. That is also why a deletion is `status = deleted` and never a removed row. KEL-5 user story 19 sets this rule.
- **Splits keep `raw_id` and rows never merge.** This keeps each cleaned row traceable to at most one raw row, as KEL-5 user stories 20 and 21 require.
- **`raw_id` from geometry and class.** The `raw_labels` docstring says this keeps `raw_id` independent of the parquet's row order. KEL-9 asks for `raw_id` to stay stable across repackaging.
- **No reclassification of existing roads.** KEL-5 puts class fixing out of scope, so it does not eat the time budget of about 2 hours per zone.
- **The refusal rule.** KEL-9 requires that cleaning work cannot be destroyed by accident. The `-wal` check exists because QGIS holds an open GeoPackage in WAL mode, and unsaved edits can sit in that file. GDAL deletes the `-wal` file when it closes the GeoPackage, so the check runs before the packager reads the file.
- **Pending detector output is not cleaning work.** KEL-23 asked why a `pending` flag used to refuse the zone, and found no reason. KEL-47 picked option A. Detector output is cheap to regenerate, so it should not need `--overwrite`. Reserving `--overwrite` for human work keeps the option meaningful. Decided flags are human work, so they still refuse the zone.
- **One folder per annotator, with shared copies.** The cleaning methodology allocates the 60 zones to annotators A, B and C to balance urbanisation and road length, and has every annotator clean the three shared test zones so agreement can be measured. KEL-89 user stories 22 and 23 ask for one folder an annotator downloads and hands back, with their own copy of each shared zone. The allocation was first drafted by `assign-zones`, described in [zone-assignment.md](zone-assignment.md). The methodology doc's tables are the source of truth.
- **The name `build-zones`.** The command always builds fresh labels from the baseline. Carrying cleaning work into a rebuilt package is the job of `migrate-zones`. The cleaning-work refusal names it. KEL-89 user stories 21 and 48 set this split.
- **The `.qgs` is hand-written XML, not built with PyQGIS.** Reason unknown, see KEL-24.
- **Raw labels are rebuilt from the roads parquet, not read from the baseline dataset.** Reason unknown, see KEL-25.
- **Flags carry only a location.** The labels-only detectors write a point. The `overture` detector writes a rounded bounding box. Overture geometry reaches the labels only as an `additional_overture_road` proposal, with `data_source = overture`, as [ADR 0003](../adr/0003-overture-geometry-in-labels-with-attribution.md) allows. See [detectors.md](detectors.md).
- **Overture roads sit in their own file, and snapping skips them.** The annotator sees Overture lines to know where to look, but draws every label from the imagery. Only the detector copies Overture into the zone GeoPackage, as proposals marked `data_source = overture`, so [ADR 0003](../adr/0003-overture-geometry-in-labels-with-attribution.md) can tell copied rows from drawn ones. Turning snapping off for the layer stops a traced label from picking up Overture vertices by accident.
- **The reference imagery decides position, and 2020 Sentinel-2 decides a clear temporal mismatch.** See [ADR 0001](../adr/0001-aerial-authority-with-temporal-override.md). This is why the project ships both the NGI aerial layer and the hidden Sentinel-2 RGB, and why `temporally_added` and `temporally_removed` are reasons.

## How detectors fit in

`detect` reads the zone GeoPackage and writes pending rows into `flags`, and records each run in `detector_runs`. [detectors.md](detectors.md) explains it. A zone whose only changes are `detect` output is rebuilt without `--overwrite`, and a test checks this. A proposal is a flag whose `proposal_fid` points at a `status = proposed` row in `labels`. The gap detector writes them, and the QGIS project styles `proposed` as a dashed magenta line. `detect` refuses a zone packaged before KEL-47, so zones packaged earlier, such as `<data-dir>/ROSAZones_v2`, need rebuilding first. The written cleaning spec that annotators follow is KEL-7, in the backlog.

## Weak spots and ideas

- **A shared zone is built three times.** Observed. Each copy runs the raw-label rebuild, the Sentinel-2 stretch and the Overture clip again, and the urban shared zone is the largest zone. Copying the first built folder would be faster, at the cost of a second code path for the copies.
- **The allocation lives in two places.** Observed. The CSV in the repo drives `build-zones`, and the methodology doc holds the same tables with names. Nothing checks that they agree. A change to the doc must be copied into the CSV by hand.
- **`--overwrite` still exists.** Observed. It rebuilds a zone and drops its cleaning work, keeping only a `.bak`. It is the only option left that drops cleaning work, and `migrate-zones` makes it unneeded for a zone with an old copy.
- **Nothing stops pasting an Overture road into Labels.** Suspected, not tried in this project. QGIS can copy features from any layer and paste them into an editable one. The project only turns snapping off. A pasted row has no `raw_id` and the status `added`, so it looks like a drawn road. Idea: a check before assembly that compares `added` rows against Overture geometry.
- **A zone packaged before the NIR change keeps its old `<zone>_s2_rgb.tif`.** Observed. The packager writes the new name and never deletes the old file, so a repackaged folder holds both.
- **`raw_id` is fragile to any upstream change.** Observed. `raw_id` is a rank, not a hash, so adding or removing one road in the zone renumbers every row after it. A pyproj, GEOS or GDAL version change that moves a clipped coordinate by one bit changes the sort key too. A content hash would survive both, at the cost of a less readable id.
- **Nothing ties the packaged raw labels to the frozen baseline.** Observed. The packager trusts that `--roads` and `--imagery-dir` are the ones `generate` used. A different or edited parquet gives raw labels that no longer match the tiles, and no check catches it. The generation report could store a hash of the parquet, and the packager could compare it.
- **Human work on pending output rests on the `annotator` stamp.** Observed. Repackaging drops pending detector output with no backup, and a detector re-run brings it back. An edit to a pending flag or proposal survives only because QGIS stamps `annotator` on save. A tool that edits the GeoPackage without setting `annotator` would lose its edits to pending rows.
- **The reasons are in three places.** Observed. `LABEL_REASONS` in `contract.py` is the source, and every package holds a copy in `label_reasons`. A change to the list reaches an old package only through a migration, so one zone's form can offer a list that the code no longer accepts. The constraint is a third copy, written into the `.qgs` by `_reason_rule`. A rewritten project gets the new constraint while the package keeps the old table, so the drop-down can then offer a reason the constraint refuses.
- **The constraint checks the form, not the file.** Observed. QGIS enforces it when someone saves a row in the attribute form. An edit made with PyQGIS `changeAttributeValue`, as the plugin's road tools make, or with another tool can still write an illegal pair. `migrate-zones` refuses a zone with one, so the pair is caught at the next migration. See [Zone migration](zone-migration.md#the-checks).
- **Moving a road does not set `status = modified`.** Observed. The packager detects the move as cleaning work. A future assembler that counts revisions by `status` would miss it.
- **A missing `tile_status` table aborts the whole run.** Observed. `package_zone` raises `FileNotFoundError`, and the CLI catches only the two refusal errors. One unbaselined zone stops the zones after it.
- **The `.qgs` is always overwritten.** Observed. A layer an annotator added, or a style they changed, is lost on repackage, and nothing reports it.
- **The `road_class` drop-down lists only the three added classes.** Suspected. An existing National Road shows a value that is not in its own drop-down. It may look like an error to the annotator.
- **The whole zone is held in memory as float32 for the RGB.** Suspected. CLAHE then runs over the full array. The largest zones have not been measured.
- **The label and tile schemas still live in several places.** Observed. The flag and detector-run schemas and the label reasons are in `contract.py`. The label and tile fields are not: `editable_labels` and `tile_grid` in `packager.py` hold their names and order, and `qgis_project.py` repeats them in its field configs. The tests repeat every field list as literals, which is fine for a black-box test.
- **Cross-module coupling into the generator.** Observed. The packager imports `PreSplitImagerySource` from `generator/pipeline.py` and `enhance_rgb` from `generator/helper.py`. It also re-implements the generator's zone road loading by calling `load_zone_roads` and `exclude_road_classes` itself.
- **`write_zone_project` does too much.** Observed. One function of about 125 lines builds every layer, renderer, field config and canvas setting. A function per layer would make each one testable and easier to change.
- **`zone_cleaning_work` mixes rules and messages.** Observed. It returns strings, so callers cannot tell which kind of work was found. A small result type would let the CLI or a future assembler act on it.

## Code map

- `src/sentinel2data/cli.py`, `build_zones`: the CLI entry point. It checks the allocation, loops over every zone's copies and collects refusals. `_packaged_zones` resolves `--zone` for the commands that read packages.
- `src/sentinel2data/configs/allocation.csv`: the allocation, one row per zone, codes only.
- `cleaning/allocation.py`, `Allocation`: loads and checks the allocation file and gives each zone's copies. `annotator_of` reads the annotator from a zone folder's path.
- `cleaning/detect.py`, `find_packaged_zones`: finds zone packages at any depth, keyed by relative path.
- `cleaning/contract.py`: layer names, allowed values, `LABEL_REASONS`, `PACKAGE_VERSION`, `FLAG_FIELDS`, `DETECTOR_RUN_FIELDS`, the added road classes, and `ROAD_BUFFER` and `ROAD_SCALE` from `CDNGI_ROAD_CLASSIFICATION`.
- `cleaning/packager.py`, `package_zone`: packages one zone, with the refusal check and the `.tmp` swap.
- `cleaning/packager.py`, `raw_labels`: rebuilds the zone's raw labels and assigns `raw_id`.
- `cleaning/packager.py`, `editable_labels`, `tile_grid`, `empty_flags` and `write_zone_gpkg`: build and write the layers and tables.
- `cleaning/packager.py`, `package_version`: reads a package's version, 1 when it has no `package_metadata`.
- `cleaning/packager.py`, `zone_cleaning_work` and `is_open_elsewhere`: decide whether a zone is safe to replace.
- `cleaning/packager.py`, `write_s2_imagery`: writes the zone's 8-bit Sentinel-2 red, green, blue and NIR.
- `cleaning/packager.py`, `write_overture_roads`: writes the zone's copy of the second-source roads.
- `cleaning/qgis_project.py`, `write_zone_project`: writes the `.qgs`. `_road_fields` and `_road_class_rule` hold the class and buffer rules, and `_reason_widget` and `_reason_rule` the reason list and its constraint.
- `tests/sentinel2data/test_build_zones.py`: end-to-end tests on the synthetic zone, covering the layout, the allocation checks, the contract, `raw_id` stability, refusal, the RGB and the project. `test_detect.py`, `test_review.py` and `test_precision.py` cover finding a shared zone's three copies.
- `tests/sentinel2data/qgis_inspect.py`: loads the project in a real QGIS 3 Python, outside the repo venv, and reports what an annotator would see. The tests skip it when no QGIS Python is found.
