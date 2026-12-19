# Migrate an annotator's zones

Rebuild one annotator's zones with the current code and carry their cleaning work over from their old packages.

Follow this page when a detector, the packager or the package format has changed and an annotator's zones already hold cleaning work. `build-zones` refuses such zones. `migrate-zones` rebuilds them and keeps the work. Terms such as zone package, cleaning work and package version are defined in the [glossary](../glossary.md).

!!! note "Older zones need migrating"
    The code writes package version 5. A zone of an older version can't be rewritten with `rewrite-qgis-project`, checked with `check-zones` or run through `detect` by the new code, so migrate it first.

## What you need

- The six build inputs that [Change a detector or the packager](change-detector-or-packager.md#what-you-need) lists: the roads parquet, the dense Overture roads parquet, the imagery root, the baseline dataset and the allocation. Use the same roads parquet and imagery root that built the old packages. Otherwise the raw labels differ and every zone is refused.
- The annotator's old zones, for example the folder they handed back. A zone can be a package from before the road label base choice, one flat `<zone>/<zone>.gpkg`, or a zone folder with a `label_base` file and its `cdngi/` and `overture/` versions. The zones can sit in a flat folder, `<old>/<zone>/`, or in the annotator layout, `<old>/<code>/<Shared|Train|Val|Test>/<zone>/`. It can also be the whole tree that holds all three annotators.
- A detector config, as in [Tune a detector](change-detector-or-packager.md#tune-a-detector). Without one, the command reads the default file. Its `reference` section names the full CDNGI and Overture road layers, which also give each version its **Reference roads (all classes)** layer. If a full layer is missing, the command warns and uses the dense one, which lacks the excluded classes.
- The buildings cache, as in [Change a detector or the packager](change-detector-or-packager.md#build-zones). Pass it with `--buildings`. Without it, each zone gets an empty **Buildings** layer and the command prints a warning.
- A folder for the result that does not hold any of the annotator's zones yet, unless you [resume a run](#fix-and-resume). If it holds any and you did not pass `--resume`, the command stops before it reads `--old` or builds a zone, says how many are there, and exits with code 2.

Close every old zone in QGIS first. The command refuses a zone whose GeoPackage has a `-wal` file.

## Run it

Run `migrate-zones` from `<repo>`:

```sh
.venv/bin/python -m sentinel2data.cli migrate-zones \
  --annotator B \
  --old <data-dir>/<old zones folder> \
  --out <data-dir>/<new zones folder> \
  --roads <data-dir>/cdngi_dense.parquet \
  --imagery-dir <data-dir>/<imagery root> \
  --dataset-dir <data-dir>/<baseline dataset> \
  --allocation src/sentinel2data/configs/allocation.csv \
  --overture <data-dir>/overture_dense.parquet \
  --detector-config <data-dir>/detectors.yaml \
  --buildings <data-dir>/overture_buildings.gpkg
```

The command builds every zone the allocation gives `--annotator`, the zones they own and their copy of each shared zone. It never asks a question, so it can run unattended. For each zone it finds the annotator's old copy in `--old`: a zone outside the annotator layout, or one under the annotator's code. A zone with no old copy gets a fresh build, on its default road label base.

The old copy's work goes into the new zone version by version:

- **A flat package** holds CDNGI raw labels. Its work goes into the new `cdngi/` version, and `overture/` is built fresh. The `label_base` file says `cdngi`, even for an `_Urban` zone, so the annotator's work stays in front of them. They can switch to Overture in the review panel.
- **A zone folder** carries each version into the new version of the same road label base, and keeps its road label base. A version-3 folder names it in a file called `basemap`, and the new folder has a `label_base` file in its place. A zone folder with neither file is refused.

For each version with old work, the command:

1. Builds the zone fresh, both versions, into a temporary folder.
2. Brings the old package up to the current package version, one version at a time:
    - From version 1 to 2, it turns each label's `defect` into a `reason` and renames the `phantom?` and `missing?` flag types.
    - From version 2 to 3, it renames `temporally_added` to `identified_satellite_road`, `temporally_removed` to `identified_satellite_no_road`, and each `*_overture_road` reason and flag type to its `*_reference_road` form. It rewrites the flag keys and the review logs to match.
    - From version 3 to 4, it replaces flag decisions with a reviewed checkbox. `real` and `not_defect` become reviewed. `pending` and `needs_qgis` become unreviewed. Each reviewed kept tile marks all 16 of its chips reviewed with the tile's annotator. Tile notes are dropped.
    - From version 4 to 5, it gives each chip its chip name, such as `K17`, in place of its number within the tile. It records that each copied reference road came from **Reference roads**. The rebuilt package adds the `reclassified` reason and lists the small added-road class first, and its category pass starts not done.
    - From a flat package of any version, it renames the `overture` detector and flag source to `reference`, and rewrites the flag keys to match.
3. Compares the old `raw_labels` with the rebuilt one, road by road.
4. Checks the old `labels` rows and tiles against the rules in [Confirm or fix](#confirm-or-fix). It leaves out `proposed` roads that no one saved and no reviewed flag names.
5. Copies the label rows and reviewed flags with their fids. It also copies each chip's review onto the chip at the same place on the zone grid, and from a version 5 package, whether its categories are done.
6. Runs `detect` on both versions, so new proposals get new fids.
7. Keeps each reviewed flag that `detect` found again, with its annotator and the log that lets the review panel undo its fix. It drops the other reviewed flags and lists them in the summary.

It never changes `--old`. Flags that are not reviewed are not carried over, because `detect` writes them again.

A reviewed flag is dropped when its detector is off in `--detector-config`, or when the new code no longer places it. The labels it changed stay as they are, but the review panel can no longer undo that fix. If the new code gives the flag another key, for example at another point, `detect` adds an unreviewed flag in its place. A gap the annotator already fixed then comes back with a new `proposed` road next to their connector. Tell the annotator to reject it with `X` in the review panel. The [zone migration explainer](../explainers/zone-migration.md) explains why.

## Read the summary

The command prints a summary for each zone, for example:

```text
B/Train/<zone>:
  label_base cdngi
  cdngi: migrated from package version 1
  cdngi: unchanged 11, deleted 1, modified 1, added 1, split 1
  cdngi: split raw_id 3: deleted, kept
  cdngi: translated defect phantom -> reason missing_overture_road (1 row)
  cdngi: translated flag type phantom? -> missing_overture_road (2 flag(s), keys rewritten)
  cdngi: translated reason missing_overture_road -> missing_reference_road (1 row: fid 1)
  cdngi: translated flag type missing_overture_road -> missing_reference_road (2 flags, keys rewritten: fid 2, 5)
  cdngi: translated flag detector overture -> reference (2 flags, keys rewritten: fid 2, 5)
  cdngi: translated flag source overture -> reference (2 flags: fid 2, 5)
  cdngi: carried over 1 reviewed flag(s)
  cdngi: dropped 1 reviewed flag(s): fid 2 missing_reference_road
  overture: fresh build (no old work)
```

`label_base` is the road label base the zone opens on. Each other line names the version it is about.

- `unchanged`, `deleted` and `modified` count the raw roads with one row, by that row's status. `unchanged` is a `kept` row.
- `added` counts the rows with no `raw_id`.
- `split` counts the raw roads with two or more rows. A line for each one lists its pieces' statuses in fid order.
- `translated` lines list each change that the version steps made. The version 2 to 3 lines also list the fid of every row or flag they renamed.
- `warning` lines list what the command fixed or noticed but did not refuse.
- `carried over` counts the reviewed flags that `detect` found again.
- `dropped` lists the reviewed flags that `detect` did not find again, by fid and type.

## Confirm or fix

If a zone has a problem, the command prints `Refused <code>/<folder>/<zone>: <label_base>: <problem>` for each one as soon as it finds it, and does not write that zone. The other zones are still migrated and written. A problem about a label names its fid and the rule it breaks, for example `label fid 7: illegal status/reason pair: deleted with reason 'gap'`. Open the old zone in QGIS, fix that row, save, close QGIS and run again. The problems are:

- **The raw labels differ.** The message names each `raw_id` whose geometry differs or that only one side has. The old zone was built from other roads or imagery. Run again with the inputs that built it.
- **A value has no translation.** For example, `label fid 4: defect 'temporal' has no v2 reason`. Only `phantom`, `missing`, `stub` and `gap` have a v2 reason. Clear or fix the value on that fid.
- **`illegal status`.** The status is not `kept`, `modified`, `added`, `deleted` or `proposed`.
- **`illegal reason`** or **`illegal status/reason pair`.** The reason is not in the label layer standard, or its status does not allow it. `kept` and `proposed` rows have no reason. A changed row may have no reason. The message ends with a point on the row, `(at <x>, <y>)` in the zone CRS, so you can find it in QGIS.
- **`parallel_lines`.** Package version 3 removed this reason and has nothing to translate it to. Every row that has it, whatever its status, is listed with its fid, status and location, for example `label fid 12: illegal reason: 'parallel_lines' on a modified row was removed in package version 3; give the row another reason or none (at 370312.5, 6249300.0)`. Give each listed row the reason that fits it, or none.
- **`illegal raw_id`.** A `kept`, `modified` or `deleted` row has no `raw_id`, or one that `raw_labels` lacks.
- **`removed raw road`.** A raw road has no row left in `labels`. Someone removed the row instead of marking it `deleted`. Restore the row, for example by copying it from `raw_labels`, and set its status to `deleted`.
- **`bad geometry`.** The row has no geometry, an empty or invalid one, or one that is not a LineString, such as a MultiLineString.
- **A bad split.** Several rows share a `raw_id`. Each piece must lie within 0.5 m of the raw line, and together the pieces must cover the raw line without overlapping. A gap or overlap of up to 0.5 m passes. The messages are `split piece off the raw line`, `split pieces overlap` and `split pieces leave a gap`.
- **Tiles differ from the rebuild.** `tile set differs from the rebuild` names the missing or extra tile ids, and `tile status differs from the rebuild` names a tile whose status changed. Both mean the old zone was built from another baseline dataset. `non-boolean reviewed` names a tile whose `reviewed` holds something other than true or false.
- **The package is newer than the code.** Update your copy of the repo.
- **The zone is open elsewhere.** Close QGIS.

This case is a warning. It is listed in the summary and does not stop the run:

- **A changed row with no `annotator`.** A `modified`, `added` or `deleted` row, or a piece of a split, has no annotator. The row is carried as it is.

A zone with no problems is written to `<out>/<code>/<folder>/<zone>/` as soon as it passes, before the next zone starts, and the command prints `Wrote <path>`. If the run crashes or you stop it, the zones already written stay. If the process is killed while it copies a zone, that zone can leave a hidden `.<zone>.migrating` folder. The next run into that `--out` deletes the folder first and prints `Deleted <path>, left by an interrupted run; its zone is migrated again`. That zone then counts as not yet in `--out`.

At the end the command prints a summary, for example:

```text
Written 1, skipped 0 (already in --out), refused 1.
Refused zones, fix these in --old then rerun with --resume:
  B/Train/<zone>:
    - cdngi: label fid 7: illegal status/reason pair: deleted with reason 'gap'
```

The list holds every refused zone with each of its problems. The command exits with code 1 if it refused a zone, and 0 if it wrote them all.

## Fix and resume

When the summary lists refused zones:

1. Fix each listed problem in the zone's old copy in `--old`, as [Confirm or fix](#confirm-or-fix) describes.
2. Close QGIS.
3. Run the same command again with `--resume` added.

With `--resume`, a zone whose folder is already in `--out` counts as done. The command skips it, leaves it as it is, and counts it in the summary, for example `Written 1, skipped 1 (already in --out), refused 0.` It migrates only the other zones. Repeat until the command exits with code 0.

`--resume` does not check whether a written zone's old copy changed. To migrate a written zone again, delete its folder in `--out` and rerun with `--resume`.

When the code changes, run the migration again into a fresh `--out`, without `--resume`. A rerun from the same `--old` into a fresh `--out` gives the same zones.
