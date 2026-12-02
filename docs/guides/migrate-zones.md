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
4. Copies the old `labels` rows into the new package with their fids, apart from `proposed` roads that no one saved and no decided flag names. It copies each tile's `reviewed`, `note` and `annotator`, and every decided flag with its fid.
5. Runs `detect`, so new proposals get new fids.
6. Keeps each decided flag that `detect` found again, with its decision, annotator and the log that lets the review panel undo it. It drops the other decided flags and lists them in the summary.

It never changes `--old`. Pending flags are not carried over, because `detect` writes them again.

A decided flag is dropped when its detector is off in `--detector-config`, or when the new code no longer places it. The labels it changed stay as they are, but the review panel can no longer undo that decision. If the new code gives the flag another key, for example at another point, `detect` adds a pending flag in its place. A gap the annotator already fixed then comes back with a new `proposed` road next to their connector. Tell the annotator to reject it with `X` in the review panel. The [zone migration explainer](../explainers/zone-migration.md) explains why.

## Read the summary

The command prints a summary for each zone, for example:

```text
B/Train/<zone>:
  migrated from package version 1
  unchanged 11, deleted 1, modified 1, added 1, split 1
  split raw_id 3: deleted, kept
  translated defect phantom -> reason missing_overture_road (1 row)
  translated flag type phantom? -> missing_overture_road (2 flag(s), keys rewritten)
  carried over 1 decided flag(s)
  dropped 1 decided flag(s): fid 2 missing_overture_road real
```

- `unchanged`, `deleted` and `modified` count the raw roads with one row, by that row's status. `unchanged` is a `kept` row.
- `added` counts the rows with no `raw_id`.
- `split` counts the raw roads with two or more rows. A line for each one lists its pieces' statuses in fid order.
- `translated` lines list each change that the version steps made.
- `carried over` counts the decided flags that `detect` found again and that kept their decision.
- `dropped` lists the decided flags that `detect` did not find again, by fid, type and decision.

## Confirm or fix

If any zone has a problem, the command prints `Refused <code>/<folder>/<zone>: <problem>` for each one, writes nothing and exits with code 1. The problems are:

- **The raw labels differ.** The message names each `raw_id` whose geometry differs or that only one side has. The old zone was built from other roads or imagery. Run again with the inputs that built it.
- **A value has no translation.** For example, `label fid 4: defect 'temporal' has no v2 reason`. Only `phantom`, `missing`, `stub` and `gap` have a v2 reason. Open the old zone in QGIS, clear or fix the value on that fid, and run again.
- **The package is newer than the code.** Update your copy of the repo.
- **The zone is open elsewhere**, or **the zone is already in `--out`**. Close QGIS, or give a fresh `--out`.

With no problems, the command asks `Write N zone(s) to <out>?`. Answer `y` to write each zone folder to `<out>/<code>/<folder>/<zone>/`. Any other answer writes nothing. Pass `--yes` to skip the question in a script.

You can run the migration again whenever the code changes. A rerun from the same `--old` into a fresh `--out` gives the same zones.
