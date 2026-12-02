# Migrate an annotator's zones

Rebuild one annotator's zones with the current code and carry their cleaning work over from their old packages.

Follow this page when a detector, the packager or the package format has changed and an annotator's zones already hold cleaning work. `build-zones` refuses such zones. `migrate-zones` rebuilds them and keeps the work. Terms such as zone package, cleaning work and package version are defined in the [glossary](../glossary.md).

## What you need

- The five build inputs that [Change a detector or the packager](change-detector-or-packager.md#what-you-need) lists: the roads parquet, the imagery root, the baseline dataset, the allocation and, if you use it, the Overture roads parquet. Use the same roads parquet and imagery root that built the old packages. Otherwise the raw labels differ and every zone is refused.
- The annotator's old zones, for example the folder they handed back. It can be in today's flat layout, `<old>/<zone>/<zone>.gpkg`, or in the annotator layout, `<old>/<code>/<Shared|Train|Val|Test>/<zone>/`. It can also be the whole tree that holds all three annotators.
- A detector config, as in [Tune a detector](change-detector-or-packager.md#tune-a-detector). Without one, the command reads the default file.
- A folder for the result that does not hold any of the annotator's zones yet.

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
  --detector-config <data-dir>/detectors.yaml
```

The command builds every zone the allocation gives `--annotator`, the zones they own and their copy of each shared zone. For each zone it finds the annotator's old copy in `--old`: a zone outside the annotator layout, or one under the annotator's code. A zone with no old copy gets a fresh build.

For each zone with an old copy, the command:

1. Builds the zone fresh into a temporary folder.
2. Brings the old package up to the current package version. From version 1 it turns each label's `defect` into a `reason` and renames the `phantom?` and `missing?` flag types.
3. Compares the old `raw_labels` with the rebuilt one, road by road.
4. Checks the old `labels` rows and tiles against the rules in [Confirm or fix](#confirm-or-fix). It leaves out `proposed` roads that no one saved.
5. Copies the `labels` rows into the new package with their fids. It copies each tile's `reviewed`, `note` and `annotator`.
6. Runs `detect`, so new proposals get new fids.

It never changes `--old`. Flags are not carried over yet. `detect` writes the pending flags again, and decided flags are dropped and listed in the summary. So a gap the annotator already fixed comes back as a pending flag with a new `proposed` road next to their connector. Tell the annotator to reject it with `X` in the review panel. The [zone migration explainer](../explainers/zone-migration.md) explains why.

## Read the summary

The command prints a summary for each zone, for example:

```text
B/Train/<zone>:
  migrated from package version 1
  unchanged 11, deleted 1, modified 1, added 1, split 1, reverted 1
  split raw_id 3: deleted, kept
  translated defect phantom -> reason missing_overture_road (1 row)
  translated flag type phantom? -> missing_overture_road (1 flag(s), keys rewritten)
  warning: label fid 4: kept row differs from raw_id 4 (75 m, raw 100 m); reverted to the raw geometry
  dropped 1 decided flag(s): fid 2 missing_overture_road real
```

- `unchanged`, `deleted` and `modified` count the raw roads with one row, by that row's status. `unchanged` is a `kept` row.
- `added` counts the rows with no `raw_id`.
- `split` counts the raw roads with two or more rows. A line for each one lists its pieces' statuses in fid order.
- `reverted` counts the `unchanged` rows that got their raw geometry back. See the warnings below.
- `translated` lines list each change that the version steps made.
- `warning` lines list what the command fixed or noticed but did not refuse.
- `dropped` lists the decided flags that were not carried over.

## Confirm or fix

If any zone has a problem, the command prints `Refused <code>/<folder>/<zone>: <problem>` for each one, writes nothing and exits with code 1. A problem about a label names its fid and the rule it breaks, for example `label fid 7: illegal status/reason pair: deleted with reason 'gap'`. Open the old zone in QGIS, fix that row, save, close QGIS and run again. The problems are:

- **The raw labels differ.** The message names each `raw_id` whose geometry differs or that only one side has. The old zone was built from other roads or imagery. Run again with the inputs that built it.
- **A value has no translation.** For example, `label fid 4: defect 'temporal' has no v2 reason`. Only `phantom`, `missing`, `stub` and `gap` have a v2 reason. Clear or fix the value on that fid.
- **`illegal status`.** The status is not `kept`, `modified`, `added`, `deleted` or `proposed`.
- **`illegal reason`** or **`illegal status/reason pair`.** The reason is not in the label layer standard, or its status does not allow it. `kept` and `proposed` rows have no reason. A changed row may have no reason.
- **`illegal raw_id`.** A `kept`, `modified` or `deleted` row has no `raw_id`, or one that `raw_labels` lacks.
- **`removed raw road`.** A raw road has no row left in `labels`. Someone removed the row instead of marking it `deleted`. Restore the row, for example by copying it from `raw_labels`, and set its status to `deleted`.
- **`bad geometry`.** The row has no geometry, an empty or invalid one, or one that is not a LineString, such as a MultiLineString.
- **A bad split.** Several rows share a `raw_id`. Each piece must lie within 0.5 m of the raw line, and together the pieces must cover the raw line without overlapping. A gap or overlap of up to 0.5 m passes. The messages are `split piece off the raw line`, `split pieces overlap` and `split pieces leave a gap`.
- **Tiles differ from the rebuild.** `tile set differs from the rebuild` names the missing or extra tile ids, and `tile status differs from the rebuild` names a tile whose status changed. Both mean the old zone was built from another baseline dataset. `non-boolean reviewed` names a tile whose `reviewed` holds something other than true or false.
- **The package is newer than the code.** Update your copy of the repo.
- **The zone is open elsewhere**, or **the zone is already in `--out`**. Close QGIS, or give a fresh `--out`.

These cases are warnings. They are listed in the summary and do not stop the run:

- **A single `kept` row whose line differs from its raw road.** The command puts the raw geometry back and counts the row as `reverted`. A `kept` road must be the raw road. If the annotator meant to change it, mark it `modified` in the old zone and run again. Extra vertices on the raw line, such as the ones an accepted gap proposal adds, are not a difference.
- **A changed row with no `annotator`.** A `modified`, `added` or `deleted` row, or a piece of a split, has no annotator. The row is carried as it is.

With no problems, the command asks `Write N zone(s) to <out>?`. Answer `y` to write each zone folder to `<out>/<code>/<folder>/<zone>/`. Any other answer writes nothing. Pass `--yes` to skip the question in a script.

You can run the migration again whenever the code changes. A rerun from the same `--old` into a fresh `--out` gives the same zones.
