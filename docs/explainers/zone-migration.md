# Zone migration

How `sentinel2data.cli migrate-zones` rebuilds one annotator's zone packages with the current code and carries the cleaning work of their old packages over.

> **Status, 2026-12-02.** KEL-94 added the command. It carries labels and tile reviews over. KEL-95 added the checks on the carried labels and tiles. Carrying decided flags over is KEL-96. The usage guide is [Migrate an annotator's zones](../guides/migrate-zones.md).

## Core idea

A detector, packager or package-format change needs every zone rebuilt, but `build-zones` refuses a zone that holds cleaning work. `migrate-zones` builds each of the annotator's zones fresh, then copies the old package's label rows and tile reviews into the new package, as they were, fids included. Before it copies, it brings the old package up to the current package version. It checks that the old raw labels are the ones the rebuild gives, and that the labels and tiles follow the rules of the label layer standard. Then it runs the detectors. It writes nothing until every zone passes and someone answers y. It never changes the old packages.

## How it works

1. **Pick the copies.** The allocation gives the annotator's copies: the zones they own and their copy of each shared zone. `find_old_copies` in `cleaning/migration.py` finds each copy's old package in `--old` with `find_packaged_zones`. It keeps packages outside the annotator layout and packages under the annotator's code, so `--old` can be a flat folder, one annotator's folder or the whole tree. Two old packages for one copy are a problem. A copy with no old package gets a fresh build.
2. **Build fresh.** `migrate_zone` runs `package_zone`, the `build-zones` packager, into a temporary staging folder.
3. **Check the version.** `package_version` reads the old package's version. A version newer than `PACKAGE_VERSION` is a problem.
4. **Read the old package** over SQLite in read-only mode. It reads `labels` with fids and GeoPackage geometry blobs, the tiles' `tile_id` and review fields, `flags`, and the largest labels fid the package ever used, from `sqlite_sequence`.
5. **Apply the version steps.** `VERSION_STEPS` maps each old version to a function that translates a package of that version to the next. They run in order up to the current version, and each returns its translations and problems.
6. **Compare the raw labels.** Every `raw_id` that only one side has, or whose geometry is not `equals_exact` with tolerance 0, is named in one problem.
7. **Check the labels and tiles.** It leaves out `proposed` rows with no `annotator`. Then `check_carried` in `cleaning/migration_checks.py` checks the other rows against the old raw labels, and the tiles against the rebuild. It returns problems, warnings and the `kept` rows to revert. Each message names the label fid, the tile fid or the `raw_id`, and the rule.
8. **Write the labels.** It deletes the staged `labels` rows and inserts the checked ones with their fids and geometry blobs. A reverted row gets its raw road's blob. It then raises the table's AUTOINCREMENT counter to the old package's largest fid.
9. **Write the tiles.** It copies `reviewed`, `note` and `annotator` onto the staged tile with the same `tile_id`.
10. **Run `detect_zone`** with `--detector-config`, or the default config.
11. **Report and write.** The CLI prints each copy's summary and warnings, then each problem as `Refused <code>/<folder>/<zone>: <problem>`. With any problem it exits with code 1 and writes nothing. Otherwise it asks y/N unless `--yes` is given. It copies every staged folder into `--out` under a hidden `.<zone>.migrating` name, then renames each one to `<out>/<code>/<folder>/<zone>/`.

Any problem at steps 3 to 9 stops that copy before `detect`. Steps 5 to 7 all run before the copy stops, and the other copies still run, so one run lists every problem.

## The checks

Problems refuse the zone:

- **Status and reason.** The status is one of `LABEL_STATUSES`. A reason, if the row has one, is one that `LABEL_REASONS` allows with that status. `kept` and `proposed` rows have none. A changed row with no reason passes.
- **`raw_id`.** A `kept`, `modified` or `deleted` row has a `raw_id` that is in `raw_labels`. `added` and `proposed` rows are not checked.
- **Removed raw roads.** Every raw road has at least one row in `labels`. A deleted road must be marked `deleted`, not removed.
- **Geometry.** Each row has a LineString that is neither empty nor invalid.
- **Splits.** When several rows share a `raw_id`, each piece lies within `SPLIT_TOLERANCE_M`, 0.5 m, of the raw line. Each piece's vertices, plus points every 0.5 m along it, are projected onto the raw line, and the piece covers the stretch between the first and last. Sorted by start, the stretches must cover the raw line from 0 to its length, with no gap or overlap over 0.5 m.
- **Tiles.** The old tile ids are the rebuild's, each tile's `status` is the rebuild's, and `reviewed` is 0, 1 or empty.

Warnings are listed and the run goes on:

- **A single `kept` row that differs from its raw road** gets the raw road's geometry blob back, and the summary counts it as `reverted`. Two lines are the same when their Hausdorff distance is within `ON_ROAD_M`, 1e-6 m. So the vertex that accepting a gap proposal adds to a kept road stays.
- **A changed row with no `annotator`.** That is a `modified`, `added` or `deleted` row, or a split piece, with an empty `annotator`.

## Details that matter

- **The v1 to v2 step.** `_v1_to_v2` turns `defect` into `reason` with `V1_DEFECT_REASONS`: `phantom` becomes `missing_overture_road`, `missing` becomes `additional_overture_road`, and `stub` and `gap` stay as they are. Any other value is a problem that names the label fid. It renames the flag types `phantom?` and `missing?` to `missing_overture_road` and `additional_overture_road`, and rewrites the type part of their flag keys. A flag type that is neither a v1 nor a v2 type is a problem.
- **Translation runs before the raw check.** A zone with a raw mismatch also reports its untranslatable values, so a single rerun can fix both.
- **New fids come after every old one.** The AUTOINCREMENT counter goes to the larger of the old `sqlite_sequence` value and the largest fid in the old `labels`. A proposal that an earlier `detect` run deleted, or a road deleted in QGIS, used a fid that is no longer in the table. A new proposal never gets that fid. A test deletes a row before the migration and checks this.
- **The summary counts raw roads, not rows.** `summarise_labels` groups the carried rows by `raw_id`. A raw road with one row counts as `unchanged` when that row is `kept`, and as `deleted` or `modified` otherwise. A raw road with two or more rows is a split, listed with its piece statuses in fid order. A row with no `raw_id` is `added`. `reverted` counts the `unchanged` rows that got their raw geometry back.
- **The checks use the old raw labels.** Those are the ones the annotator edited against. When they differ from the rebuild, the zone is refused anyway, and the checks still name the label problems.
- **Flags are not carried over.** Pending flags come back from the detector run. Decided flags, and pending flags an annotator saved, are dropped and listed by fid, type and decision. The review core's tables `flag_deletions`, `proposal_rows`, `connector_vertices` and `review_position` are dropped too. The labels those flags changed keep their status and reason.
- **Geometry is copied byte for byte.** The label blobs go from the old file to the new one unchanged. They are re-encoded only when the two layers' SRS ids differ.
- **The old package is never written.** SQLite opens it with `mode=ro`, and GDAL opens it read-only. A test checks that every file in `--old` keeps its hash.
- **Guards against losing work.** These cases are problems, not silent drops:
  - an old zone with a `-wal` file
  - an old `labels` field that holds values but that the rebuilt layer lacks
  - an old tile set that differs from the rebuild
  - a copy whose folder already exists in `--out`

## Why it's like this

- **Rebuild, then copy the work in.** KEL-89 user stories 29 and 47 ask for the latest detectors and package format without redoing work, and for a migration that can rerun whenever the code changes. KEL-94 says to reuse the `build-zones` packager and not write a second builder.
- **The old raw labels are trusted.** They are read-only in the QGIS project, so they still hold what the packager wrote. `raw_id` depends only on geometry and class, so a rebuild from the same roads gives the same `raw_id` values. A difference means other inputs. KEL-89 user story 33 asks for the refusal, so that edits are never matched to the wrong road.
- **Fids are kept, and new fids come after the old ones.** KEL-89 user story 41 keeps label fids so that decided flags and their deletion log still point at the right rows once KEL-96 carries them over. Story 42 runs `detect` after the carry-over so that new proposals never collide with the annotator's rows.
- **One function per version step.** KEL-94 asks for the steps as functions keyed by version, so that a later package version adds one step.
- **The checks, and which are warnings.** KEL-95 lists the rules and the 0.5 m split tolerance. It makes a moved `kept` row a warning that reverts the row, and names the real case. Fid 19 in a SucculentKaroo zone shrank from 321 m to 245 m and stayed `kept`. The shape comparison follows a note on KEL-94: an accepted gap proposal adds a vertex to a kept road, and an exact comparison would strip it and break the join.
- **A changed row may have no reason.** KEL-95 asks for legal pairs and does not say whether a reason is required. The v1 to v2 step has no reason for most v1 `modified` rows, since v1's `misalignment` has no mapping. Requiring a reason would refuse those rows with no way to fix them in a v1 zone.
- **Nothing is written until every zone passes, and then only after a y/N answer.** KEL-89 user stories 44 to 46 ask the migration to stop on any problem and name it, to ask y/N with `--yes` for scripts, and never to change `--old`.

## Weak spots and ideas

- **Fixed gaps get proposed again.** Observed in the code. Detectors read the raw labels, and decided flags are dropped. So `detect` flags each gap again and writes a new `proposed` connector next to the one the annotator accepted. The annotator sees the gap in the queue again. KEL-96 fixes this by carrying the decided flag, whose key the re-run then matches.
- **Decided flags are lost.** Observed. The summary lists them, but the plugin's history and undo go with them until KEL-96.
- **Only four v1 defects have a v2 reason.** Observed. The v1 QGIS form also offered `misalignment` and `temporal`. KEL-89 gives no mapping for them, so a v1 row with either value is refused until someone clears it in QGIS. `misalignment` could map to itself. `temporal` would become `temporally_added` or `temporally_removed`, depending on the row's status.
- **Changed rows with no reason pass.** Observed. The QGIS form refuses them, but the migration carries them. A later check, or the assembler, has to catch them.
- **The split check can miss an overlap on a looping road.** Suspected, not seen. A piece covers the stretch between the first and last places its points project to on the raw line. On a raw line that doubles back near itself, a point can project to the wrong stretch.
- **A split gap or overlap of up to 0.5 m passes.** Observed. The tolerance is the one KEL-95 gives for a piece off the line, used along it too. QGIS splits share a vertex exactly, so a smaller tolerance would also pass them.
- **A reverted row loses its edit with only a warning.** Observed. A `kept` row someone reshaped without marking it `modified` gets its raw line back. The warning names the fid and both lengths, so the annotator can mark the row `modified` and rerun.
- **A flat `--old` is trusted to be the annotator's.** Observed. A zone outside the annotator layout counts as the annotator's copy. A flat folder holding another annotator's copy of a shared zone would migrate their work into this annotator's copy.
- **Every copy is staged in full.** Observed. The staging folder holds every rebuilt zone, imagery included, until the run ends. Then each folder is copied into `--out`. On the real zones that is several GB in the system temp folder.
- **The renames at the end are not one step.** Observed. Every copy finishes before the first rename, so a failed copy leaves nothing. A crash between two renames still leaves some zones in `--out` and a `.<zone>.migrating` folder.

## Code map

- `src/sentinel2data/cli.py`, `migrate_zones`: picks the copies, collects problems, asks, and writes `--out`. `_build_inputs` checks the inputs it shares with `build_zones`.
- `cleaning/migration.py`, `find_old_copies`: finds the annotator's old copy of each zone.
- `cleaning/migration.py`, `migrate_zone`: stages, translates and carries one copy over, then runs the detectors.
- `cleaning/migration.py`, `VERSION_STEPS` and `_v1_to_v2`: the version steps.
- `cleaning/migration.py`, `summarise_labels`: the per-zone summary.
- `cleaning/migration_checks.py`, `check_carried`: the checks on the carried labels and tiles, and the rows to revert.
- `tests/sentinel2data/test_migrate_zones.py`: end-to-end tests on v1 and v2 packages made from the synthetic zone. They cover the carry-over, each check, the prompt, an unchanged `--old`, an annotator-layout `--old` and a rerun.
