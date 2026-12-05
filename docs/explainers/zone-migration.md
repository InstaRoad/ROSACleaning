# Zone migration

How `sentinel2data.cli migrate-zones` rebuilds one annotator's zone packages with the current code and carries the cleaning work of their old packages over.

> **Status, 2026-12-05.** KEL-94 added the command. It carries labels and tile reviews over. KEL-96 carries decided flags over. KEL-95 added the checks on the carried labels and tiles. KEL-100 added the version 2 to 3 step and writes the zones that pass when others are refused. The usage guide is [Migrate an annotator's zones](../guides/migrate-zones.md).

## Core idea

A detector, packager or package-format change needs every zone rebuilt, but `build-zones` refuses a zone that holds cleaning work. `migrate-zones` builds each of the annotator's zones fresh, then copies the old package's label rows, tile reviews and decided flags into the new package, as they were, fids included. Before it copies, it brings the old package up to the current package version. It checks that the old raw labels are the ones the rebuild gives, and that the labels and tiles follow the rules of the label layer standard. Then it runs the detectors and keeps each decided flag that the run finds again. It writes only the zones that pass, and only after someone answers y. It never changes the old packages.

## How it works

1. **Pick the copies.** The allocation gives the annotator's copies: the zones they own and their copy of each shared zone. `find_old_copies` in `cleaning/migration.py` finds each copy's old package in `--old` with `find_packaged_zones`. It keeps packages outside the annotator layout and packages under the annotator's code, so `--old` can be a flat folder, one annotator's folder or the whole tree. Two old packages for one copy are a problem. A copy with no old package gets a fresh build.
2. **Build fresh.** `migrate_zone` runs `package_zone`, the `build-zones` packager, into a temporary staging folder.
3. **Check the version.** `package_version` reads the old package's version. A version newer than `PACKAGE_VERSION` is a problem.
4. **Read the old package** over SQLite in read-only mode. It reads `labels` with fids and GeoPackage geometry blobs, the tiles' `tile_id` and review fields, `flags` with their geometry blobs, the review core's logs `flag_deletions`, `proposal_rows` and `connector_vertices`, and the largest labels fid the package ever used, from `sqlite_sequence`.
5. **Apply the version steps.** `VERSION_STEPS` maps each old version to a function that translates a package of that version to the next. They run in order up to the current version, and each returns its translations and problems.
6. **Compare the raw labels.** Every `raw_id` that only one side has, or whose geometry is not `equals_exact` with tolerance 0, is named in one problem.
7. **Check the labels and tiles.** It leaves out `proposed` rows with no `annotator`. It keeps such a row when a decided flag names it as its proposal, because a `needs_qgis` decision leaves the row unsaved. Then `check_carried` in `cleaning/migration_checks.py` checks the other rows against the old raw labels, and the tiles against the rebuild. Its status and reason check is `reason_problems` in `cleaning/zone_check.py`, which `check-zones` runs too. It returns problems and warnings. Each message names the label fid, the tile fid or the `raw_id`, and the rule.
8. **Write the labels.** It deletes the staged `labels` rows and inserts the checked ones with their fids and geometry blobs. It then raises the table's AUTOINCREMENT counter to the old package's largest fid.
9. **Write the tiles and decided flags.** It copies `reviewed`, `note` and `annotator` onto the staged tile with the same `tile_id`. It inserts every flag whose `decision` is not `pending` into the staged `flags`, with its fid.
10. **Run `detect_zone`** with `--detector-config`, or the default config. Its merge never touches a decided flag and adds no flag whose key a decided flag already has.
11. **Keep the flags found again.** `_keep_found_flags` deletes each carried flag whose key the run did not find, with its `proposed` row if no one saved it, and lists the flag as dropped. It copies the review log rows of the flags that stay, with their fids.
12. **Report and write.** The CLI prints each copy's summary and warnings, then each problem as `Refused <code>/<folder>/<zone>: <problem>`. It leaves out every copy with a problem. It asks y/N for the rest unless `--yes` is given, writes them, and exits with code 1 if any copy was refused. It copies every staged folder into `--out` under a hidden `.<zone>.migrating` name, then renames each one to `<out>/<code>/<folder>/<zone>/`.

Any problem at steps 3 to 9 stops that copy before `detect`. Steps 5 to 7 all run before the copy stops. Writing the review logs at step 11 can also add a problem, which refuses the copy in the same way. The other copies still run, so one run lists every problem.

## The checks

The guide's [Confirm or fix](../guides/migrate-zones.md#confirm-or-fix) lists every rule and message. Problems cover status and reason pairs from `LABEL_REASONS`, each with a point on the row, `raw_id` values, raw roads with no row, geometry, split pieces and tiles. Warnings cover changed rows with no annotator. How the less obvious ones work:

- **Split pieces.** When several rows share a `raw_id`, each piece must lie within `SPLIT_TOLERANCE_M`, 0.5 m, of the raw line. The check projects each piece's vertices, plus points every 0.5 m along it, onto the raw line. The piece covers the stretch between the first and last of them. Sorted by start, the stretches must cover the raw line end to end, with no gap or overlap over 0.5 m.
- **Status groups.** `raw_id` is checked on `kept`, `modified` and `deleted` rows, not on `added` or `proposed` ones. A changed row with no reason passes.

## Details that matter

- **The v1 to v2 step.** `_v1_to_v2` turns `defect` into `reason` with `V1_DEFECT_REASONS`: `phantom` becomes `missing_overture_road`, `missing` becomes `additional_overture_road`, and `stub` and `gap` stay as they are. Any other value is a problem that names the label fid. It renames the flag types `phantom?` and `missing?` to `missing_overture_road` and `additional_overture_road`, and rewrites the type part of their flag keys. A flag type that is neither a v1 nor a v2 type is a problem. In the review logs it maps `flag_deletions.defect` to `reason` the same way, renames `defect` to `reason` in the label rows that `proposal_rows` holds as JSON, and drops the `status`, `defect` and `annotator` columns of `connector_vertices`. It maps to the version 2 names, which the next step renames.
- **The v2 to v3 step.** `_v2_to_v3` renames with `V2_RENAMES`: `temporally_added` and `temporally_removed` become `identified_satellite_road` and `identified_satellite_no_road`, and each `*_overture_road` becomes `*_reference_road`. It renames them in `labels.reason`, `flags.type`, `flag_deletions.reason` and the label rows in `proposal_rows`. It renames both the detector part and the type part of each flag key, because the `invalid_car_overture_road` detector is now `invalid_car_reference_road`. Each rename is listed with its count and fids. It has no mapping for `parallel_lines`. The reason check refuses any row that still has it, whatever its status, and names the row's fid, status and location.
- **Translation runs before the raw check.** A zone with a raw mismatch also reports its untranslatable values, so a single rerun can fix both.
- **New fids come after every old one.** The AUTOINCREMENT counter goes to the larger of the old `sqlite_sequence` value and the largest fid in the old `labels`. A proposal that an earlier `detect` run deleted, or a road deleted in QGIS, used a fid that is no longer in the table. A new proposal never gets that fid. A test deletes a row before the migration and checks this.
- **The summary counts raw roads, not rows.** `summarise_labels` groups the carried rows by `raw_id`. A raw road with one row counts as `unchanged` when that row is `kept`, and as `deleted` or `modified` otherwise. A raw road with two or more rows is a split, listed with its piece statuses in fid order. A row with no `raw_id` is `added`.
- **The checks use the old raw labels.** Those are the ones the annotator edited against. When they differ from the rebuild, the zone is refused anyway, and the checks still name the label problems.
- **A decided flag stays only if the rebuild finds it again.** The match is by `flag_key`, after the version steps rewrite the keys. A decided flag whose key the run does not find is dropped and listed by fid, type and decision, with its review log rows. That happens when its detector is off in the new config, or when the detector no longer places it. The labels that flag changed keep their status and reason.
- **A carried flag keeps its fid and its logs.** The logs name label fids and the flag's fid, and both are kept, so undo in the review core still puts the rows back. A test changes a carried `real` decision and checks that the deleted rows come back, and does the same for an accepted and a rejected gap proposal.
- **Pending flags are never carried.** The detector run writes them again. A pending flag that an annotator saved in QGIS is not carried either. `review_position` is not carried, so the queue starts from the top.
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
- **Fids are kept, and new fids come after the old ones.** KEL-89 user story 41 keeps label fids so that decided flags and their deletion log still point at the right rows after the carry-over. Story 42 runs `detect` after the carry-over so that new proposals never collide with the annotator's rows.
- **The detector run decides which flags stay.** KEL-96 asks to keep the decided flags whose key the rebuilt package's run also produces, and to reuse the merge `detect` already does on re-runs rather than write a second one. So the flags go in before the run, and `detect_zone` returns the keys it found.
- **One function per version step.** KEL-94 asks for the steps as functions keyed by version, so that a later package version adds one step.
- **The checks, and which are warnings.** KEL-95 lists the rules and the 0.5 m split tolerance.
- **A changed row may have no reason.** KEL-95 asks for legal pairs and does not say whether a reason is required. The v1 to v2 step has no reason for most v1 `modified` rows, since v1's `misalignment` has no mapping. Requiring a reason would refuse those rows with no way to fix them in a v1 zone.
- **A refused zone is not written, and the others are, after a y/N answer.** KEL-89 user stories 44 to 46 ask the migration to name every problem, to ask y/N with `--yes` for scripts, and never to change `--old`. KEL-89 first stopped the whole run on any problem. KEL-99 user story 17 changed that, so that a zone with `parallel_lines` rows waits for its fix while the others migrate. The rule applies to every problem, not only that one.

## Weak spots and ideas

- **A key-format change drops decided flags.** Observed in the code. A detector whose key format changes no longer finds the old keys, so every decided flag it placed is dropped. The run then adds a pending flag in its place, and a gap the annotator fixed gets a new `proposed` connector next to the accepted one.
- **A saved pending flag is dropped without a word.** Observed. An annotator who saved a pending flag in QGIS, for example after moving it, loses that edit. The summary does not list it, although the glossary counts any annotator change as cleaning work. KEL-94 listed these flags with the dropped decided flags.
- **A dropped flag's label changes can no longer be undone.** Observed. Its rows stay deleted, or its connector stays added, but no flag holds the log that would put them back.
- **Undo of a v1 accept can leave a road `modified`.** Observed. A v1 accept turned a `kept` road it added a vertex to into `modified`, and logged the old status in `connector_vertices`. v2 has no such column. After the migration, undoing that flag removes the vertex but leaves the road `modified`. The summary counts these rows in a `translated` line.
- **Only four v1 defects have a v2 reason.** Observed. The v1 QGIS form also offered `misalignment` and `temporal`. KEL-89 gives no mapping for them, so a v1 row with either value is refused until someone clears it in QGIS. `misalignment` could map to itself. `temporal` would become `identified_satellite_road` or `identified_satellite_no_road`, depending on the row's status.
- **Changed rows with no reason pass.** Observed. The QGIS form refuses them, but the migration carries them. A later check, or the assembler, has to catch them.
- **The split check can miss an overlap on a looping road.** Suspected, not seen. A piece covers the stretch between the first and last places its points project to on the raw line. On a raw line that doubles back near itself, a point can project to the wrong stretch.
- **A split gap or overlap of up to 0.5 m passes.** Observed. The tolerance is the one KEL-95 gives for a piece off the line, used along it too. QGIS splits share a vertex exactly, so a smaller tolerance would also pass them.
- **A reshaped `kept` row is carried without a warning.** Observed. A row someone reshaped without marking it `modified` keeps its new line and its `kept` status. Nothing checks that a `kept` row still matches its raw road, so the summary counts it as `unchanged`. Fid 19 in a SucculentKaroo zone is a real case: it shrank from 321 m to 245 m and stayed `kept`.
- **A flat `--old` is trusted to be the annotator's.** Observed. A zone outside the annotator layout counts as the annotator's copy. A flat folder holding another annotator's copy of a shared zone would migrate their work into this annotator's copy.
- **Every copy is staged in full.** Observed. The staging folder holds every rebuilt zone, imagery included, until the run ends. Then each folder is copied into `--out`. On the real zones that is several GB in the system temp folder.
- **The renames at the end are not one step.** Observed. Every copy finishes before the first rename, so a failed copy leaves nothing. A crash between two renames still leaves some zones in `--out` and a `.<zone>.migrating` folder.

## Code map

- `src/sentinel2data/cli.py`, `migrate_zones`: picks the copies, collects problems, asks, and writes `--out`. `_build_inputs` checks the inputs it shares with `build_zones`.
- `cleaning/migration.py`, `find_old_copies`: finds the annotator's old copy of each zone.
- `cleaning/migration.py`, `migrate_zone`: stages, translates and carries one copy over, then runs the detectors. `_keep_found_flags` drops the decided flags the run did not find.
- `cleaning/detect.py`, `detect_zone`: runs the detectors and returns a `DetectorRun` with the counts and the keys found.
- `cleaning/migration.py`, `VERSION_STEPS`, `_v1_to_v2` and `_v2_to_v3`: the version steps.
- `cleaning/migration.py`, `summarise_labels`: the per-zone summary.
- `cleaning/migration_checks.py`, `check_carried`: the checks on the carried labels and tiles.
- `cleaning/zone_check.py`, `reason_problems`: the status and reason check that `check-zones` shares.
- `tests/sentinel2data/test_migrate_zones.py`: end-to-end tests on v1 and v2 packages made from the synthetic zone. They cover the carry-over, the v2 to v3 renames, the `parallel_lines` refusal, decided flags kept and dropped, undo on a carried flag, each check, the prompt, an unchanged `--old`, an annotator-layout `--old` and a rerun.
