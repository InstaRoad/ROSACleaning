# Zone migration

How `sentinel2data.cli migrate-zones` rebuilds one annotator's zone packages with the current code and carries the cleaning work of their old packages over.

> **Status, 2026-12-02.** KEL-94 added the command. It carries labels and tile reviews over. KEL-96 carries decided flags over. Checking the old labels beyond the raw labels is KEL-95. The usage guide is [Migrate an annotator's zones](../guides/migrate-zones.md).

## Core idea

A detector, packager or package-format change needs every zone rebuilt, but `build-zones` refuses a zone that holds cleaning work. `migrate-zones` builds each of the annotator's zones fresh, then copies the old package's label rows, tile reviews and decided flags into the new package, as they were, fids included. Before it copies, it brings the old package up to the current package version, and it checks that the old raw labels are the ones the rebuild gives. Then it runs the detectors and keeps each decided flag that the run finds again. It writes nothing until every zone passes and someone answers y. It never changes the old packages.

## How it works

1. **Pick the copies.** The allocation gives the annotator's copies: the zones they own and their copy of each shared zone. `find_old_copies` in `cleaning/migration.py` finds each copy's old package in `--old` with `find_packaged_zones`. It keeps packages outside the annotator layout and packages under the annotator's code, so `--old` can be a flat folder, one annotator's folder or the whole tree. Two old packages for one copy are a problem. A copy with no old package gets a fresh build.
2. **Build fresh.** `migrate_zone` runs `package_zone`, the `build-zones` packager, into a temporary staging folder.
3. **Check the version.** `package_version` reads the old package's version. A version newer than `PACKAGE_VERSION` is a problem.
4. **Read the old package** over SQLite in read-only mode. It reads `labels` with fids and GeoPackage geometry blobs, the tiles' `tile_id` and review fields, `flags` with their geometry blobs, the review core's logs `flag_deletions`, `proposal_rows` and `connector_vertices`, and the largest labels fid the package ever used, from `sqlite_sequence`.
5. **Apply the version steps.** `VERSION_STEPS` maps each old version to a function that translates a package of that version to the next. They run in order up to the current version, and each returns its translations and problems.
6. **Compare the raw labels.** Every `raw_id` that only one side has, or whose geometry is not `equals_exact` with tolerance 0, is named in one problem.
7. **Write the labels.** It deletes the staged `labels` rows and inserts the old ones with their fids and geometry blobs, leaving out `proposed` rows with no `annotator`. It keeps such a row when a decided flag names it as its proposal, because a `needs_qgis` decision leaves the row unsaved. It then raises the table's AUTOINCREMENT counter to the old package's largest fid.
8. **Write the tiles and decided flags.** It copies `reviewed`, `note` and `annotator` onto the staged tile with the same `tile_id`. It inserts every flag whose `decision` is not `pending` into the staged `flags`, with its fid.
9. **Run `detect_zone`** with `--detector-config`, or the default config. Its merge never touches a decided flag and adds no flag whose key a decided flag already has.
10. **Keep the flags found again.** `_keep_found_flags` deletes each carried flag whose key the run did not find, with its `proposed` row if no one saved it, and lists the flag as dropped. It copies the review log rows of the flags that stay, with their fids.
11. **Report and write.** The CLI prints each copy's summary, then each problem as `Refused <code>/<folder>/<zone>: <problem>`. With any problem it exits with code 1 and writes nothing. Otherwise it asks y/N unless `--yes` is given. It copies every staged folder into `--out` under a hidden `.<zone>.migrating` name, then renames each one to `<out>/<code>/<folder>/<zone>/`.

Any problem at steps 3 to 8 stops that copy before `detect`. Writing the review logs at step 10 can also add a problem, which refuses the copy in the same way. The other copies still run, so one run lists every problem.

## Details that matter

- **The v1 to v2 step.** `_v1_to_v2` turns `defect` into `reason` with `V1_DEFECT_REASONS`: `phantom` becomes `missing_overture_road`, `missing` becomes `additional_overture_road`, and `stub` and `gap` stay as they are. Any other value is a problem that names the label fid. It renames the flag types `phantom?` and `missing?` to `missing_overture_road` and `additional_overture_road`, and rewrites the type part of their flag keys. A flag type that is neither a v1 nor a v2 type is a problem. In the review logs it maps `flag_deletions.defect` to `reason` the same way, renames `defect` to `reason` in the label rows that `proposal_rows` holds as JSON, and drops the `status`, `defect` and `annotator` columns of `connector_vertices`.
- **Translation runs before the raw check.** A zone with a raw mismatch also reports its untranslatable values, so a single rerun can fix both.
- **New fids come after every old one.** The AUTOINCREMENT counter goes to the larger of the old `sqlite_sequence` value and the largest fid in the old `labels`. A proposal that an earlier `detect` run deleted, or a road deleted in QGIS, used a fid that is no longer in the table. A new proposal never gets that fid. A test deletes a row before the migration and checks this.
- **The summary counts raw roads, not rows.** `summarise_labels` groups the carried rows by `raw_id`. A raw road with one row counts as `unchanged` when that row is `kept`, and as `deleted` or `modified` otherwise. A raw road with two or more rows is a split, listed with its piece statuses in fid order. A row with no `raw_id` is `added`. A raw road with no row is not reported.
- **A decided flag stays only if the rebuild finds it again.** The match is by `flag_key`, after the version steps rewrite the keys. A decided flag whose key the run does not find is dropped and listed by fid, type and decision, with its review log rows. That happens when its detector is off in the new config, or when the detector no longer places it. The labels that flag changed keep their status and reason.
- **A carried flag keeps its fid and its logs.** The logs name label fids and the flag's fid, and both are kept, so undo in the review core still puts the rows back. A test changes a carried `real` decision and checks that the deleted rows come back, and does the same for an accepted and a rejected gap proposal.
- **Pending flags are never carried.** The detector run writes them again. A pending flag that an annotator saved in QGIS is not carried either. `review_position` is not carried, so the queue starts from the top.
- **Geometry is copied byte for byte.** The label blobs go from the old file to the new one unchanged. They are re-encoded only when the two layers' SRS ids differ.
- **The old package is never written.** SQLite opens it with `mode=ro`, and GDAL opens it read-only. A test checks that every file in `--old` keeps its hash.
- **Guards against losing work.** These cases are problems, not silent drops:
  - an old zone with a `-wal` file
  - an old `labels` field that holds values but that the rebuilt layer lacks
  - a reviewed or noted old tile that the rebuild lacks
  - a copy whose folder already exists in `--out`

## Why it's like this

- **Rebuild, then copy the work in.** KEL-89 user stories 29 and 47 ask for the latest detectors and package format without redoing work, and for a migration that can rerun whenever the code changes. KEL-94 says to reuse the `build-zones` packager and not write a second builder.
- **The old raw labels are trusted.** They are read-only in the QGIS project, so they still hold what the packager wrote. `raw_id` depends only on geometry and class, so a rebuild from the same roads gives the same `raw_id` values. A difference means other inputs. KEL-89 user story 33 asks for the refusal, so that edits are never matched to the wrong road.
- **Fids are kept, and new fids come after the old ones.** KEL-89 user story 41 keeps label fids so that decided flags and their deletion log still point at the right rows after the carry-over. Story 42 runs `detect` after the carry-over so that new proposals never collide with the annotator's rows.
- **The detector run decides which flags stay.** KEL-96 asks to keep the decided flags whose key the rebuilt package's run also produces, and to reuse the merge `detect` already does on re-runs rather than write a second one. So the flags go in before the run, and `detect_zone` returns the keys it found.
- **One function per version step.** KEL-94 asks for the steps as functions keyed by version, so that a later package version adds one step.
- **Nothing is written until every zone passes, and then only after a y/N answer.** KEL-89 user stories 44 to 46 ask the migration to stop on any problem and name it, to ask y/N with `--yes` for scripts, and never to change `--old`.

## Weak spots and ideas

- **A key-format change drops decided flags.** Observed in the code. A detector whose key format changes no longer finds the old keys, so every decided flag it placed is dropped. The run then adds a pending flag in its place, and a gap the annotator fixed gets a new `proposed` connector next to the accepted one.
- **A saved pending flag is dropped without a word.** Observed. An annotator who saved a pending flag in QGIS, for example after moving it, loses that edit. The summary does not list it, although the glossary counts any annotator change as cleaning work. KEL-94 listed these flags with the dropped decided flags.
- **A dropped flag's label changes can no longer be undone.** Observed. Its rows stay deleted, or its connector stays added, but no flag holds the log that would put them back.
- **Undo of a v1 accept can leave a road `modified`.** Observed. A v1 accept turned a `kept` road it added a vertex to into `modified`, and logged the old status in `connector_vertices`. v2 has no such column. After the migration, undoing that flag removes the vertex but leaves the road `modified`. The summary counts these rows in a `translated` line.
- **Only four v1 defects have a v2 reason.** Observed. The v1 QGIS form also offered `misalignment` and `temporal`. KEL-89 gives no mapping for them, so a v1 row with either value is refused until someone clears it in QGIS. `misalignment` could map to itself. `temporal` would become `temporally_added` or `temporally_removed`, depending on the row's status.
- **Only the raw labels are checked.** Observed. Legal status and reason pairs, `raw_id` values that exist, removed rows, kept rows whose geometry moved and split pieces are not checked yet. KEL-95 adds those checks. Until then a broken old package migrates as it is.
- **A flat `--old` is trusted to be the annotator's.** Observed. A zone outside the annotator layout counts as the annotator's copy. A flat folder holding another annotator's copy of a shared zone would migrate their work into this annotator's copy.
- **Every copy is staged in full.** Observed. The staging folder holds every rebuilt zone, imagery included, until the run ends. Then each folder is copied into `--out`. On the real zones that is several GB in the system temp folder.
- **The renames at the end are not one step.** Observed. Every copy finishes before the first rename, so a failed copy leaves nothing. A crash between two renames still leaves some zones in `--out` and a `.<zone>.migrating` folder.

## Code map

- `src/sentinel2data/cli.py`, `migrate_zones`: picks the copies, collects problems, asks, and writes `--out`. `_build_inputs` checks the inputs it shares with `build_zones`.
- `cleaning/migration.py`, `find_old_copies`: finds the annotator's old copy of each zone.
- `cleaning/migration.py`, `migrate_zone`: stages, translates and carries one copy over, then runs the detectors. `_keep_found_flags` drops the decided flags the run did not find.
- `cleaning/detect.py`, `detect_zone`: runs the detectors and returns a `DetectorRun` with the counts and the keys found.
- `cleaning/migration.py`, `VERSION_STEPS` and `_v1_to_v2`: the version steps.
- `cleaning/migration.py`, `summarise_labels`: the per-zone summary.
- `tests/sentinel2data/test_migrate_zones.py`: end-to-end tests on a v1 package made from the synthetic zone. They cover the carry-over, decided flags kept and dropped, undo on a carried flag, the refusals, the prompt, an unchanged `--old`, an annotator-layout `--old` and a rerun.
