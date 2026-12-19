# Change a detector or the packager

Change how zones are flagged or packaged, check the change, and regenerate zone packages without losing cleaning work.

 Follow this page only if you want to change a detector or the packager yourself.

Terms such as zone package, flag key, cleaning work and pending detector output are defined in the [glossary](../glossary.md).

## What you need

You need the full data, not only a zone package. The [Data Description](../guides/data-and-files.md) page lists each file and where to get it. Building zones reads these six inputs:

- The roads parquet that `generate` was run with, for example `<data-dir>/cdngi_dense.parquet`. It gives the raw labels of each zone's CDNGI version.
- The dense Overture roads parquet, `<data-dir>/overture_dense.parquet`. It gives the raw labels of each zone's Overture version, and the reference roads of its CDNGI version.
- The pre-split imagery root that `generate` was run with. It holds `train/`, `val/` and `test/`, one zone COG per zone.
- The baseline dataset directory that `generate` wrote. The packager reads its `tile_status/` tables and its `generation_report.yaml`.
- The allocation, `src/sentinel2data/configs/allocation.csv` in the repo. It gives each zone's split, its owner (`A`, `B` or `C`) and whether it is shared.

`build-zones` also reads the buildings cache, `<data-dir>/overture_buildings.gpkg`, for each zone's **Buildings** layer. See [Fill the buildings cache](#fill-the-buildings-cache).

`build-zones`, and the `reference` and `invalid_car_reference_road` detectors, also read the two full layers, `<data-dir>/cdngi_full.parquet` and `<data-dir>/overture_full.parquet`. The packager falls back to the dense layers with a warning when they are missing. The detectors need them unless you disable both. To build them, run `roads --cdngi <data-dir>/<cdngi> --all-classes --out <data-dir>/cdngi_full.parquet` and `roads --overture <data-dir>/<overture>.parquet --all-classes --out <data-dir>/overture_full.parquet` with `.venv/bin/python -m sentinel2data.cli`.

Use the same roads parquet and imagery root that `generate` used. The packager does not check this, and a different parquet gives raw labels that no longer match the tiles.

You also need the repo and its `.venv`, set up as the [Setup](setup.md) guide describes.

## Build zones

Run `build-zones` from `<repo>`:

```sh
.venv/bin/python -m sentinel2data.cli build-zones \
  --roads <data-dir>/cdngi_dense.parquet \
  --imagery-dir <data-dir>/<imagery root> \
  --dataset-dir <data-dir>/<baseline dataset> \
  --output-dir <data-dir>/<zones folder> \
  --allocation src/sentinel2data/configs/allocation.csv \
  --overture <data-dir>/overture_dense.parquet \
  --buildings <data-dir>/overture_buildings.gpkg \
  --zone <zone filename stem>
```

Each zone's **Buildings** layer is clipped from the `--buildings` cache. Without `--buildings`, or for a zone the cache has no buildings for, the layer is empty and the command prints a warning. The build still succeeds.

Each version's **Reference roads (all classes)** layer comes from the full road layers that the detector config names under `reference` (`cdngi_full.parquet` and `overture_full.parquet`). Pass `--detector-config <file>` to use another config. If a full layer is missing, the command prints a warning and builds the layer from the dense one, with no class left out but without the classes the dense file never had.

The command writes one folder per annotator, split by the allocation:

```text
<zones folder>/
  A/
    Shared/<zone>/   one copy of each shared zone
    Train/<zone>/    the zones A owns, by split
    Val/<zone>/
    Test/<zone>/
  B/ ...
  C/ ...
```

Each annotator gets the zones they own under their split, and their own copy of each of the three shared zones under `Shared`. A shared zone is never under `Test` as well. Upload each annotator's folder as it is.

- `--allocation` is required. The command checks it against the imagery before it writes anything. It stops if the file has other columns, an owner other than `A`, `B` or `C`, a `shared` value other than `true` or `false`, a zone listed twice, a zone left out, a zone with no imagery, or a split that differs from the imagery's `train/`, `val/` or `test/` folder. To change who cleans what, edit the CSV and the methodology doc together. Write codes only, never names, because the repo is public.
- `--zone` takes a zone filename stem and builds every copy of that zone. Repeat it to build several zones. Leave it out to build every zone.
- `--roads` and `--overture` are both required: every zone gets a CDNGI version and an Overture version, each with the other source's roads as its reference.

The command prints `Built <code>/<folder>/<zone> -> <path> (road label base <label_base>)` for each copy. Each zone folder holds:

```text
<zone>/
  <zone>.qgs               opens the version the label_base file names
  <zone>_s2_rgbnir.tif
  label_base                  cdngi or overture
  cdngi/
    <zone>.gpkg            raw labels from CDNGI
    <zone>_reference.gpkg  Overture's dense roads, clipped to the zone
  overture/
    <zone>.gpkg            raw labels from Overture
    <zone>_reference.gpkg  CDNGI's dense roads, clipped to the zone
```

The `label_base` file starts as `overture` for a zone whose name ends in `_Urban`, and `cdngi` otherwise. Both versions take their tiles from the baseline. A `--zone` name with no zone COG stops the command before it builds anything. A flat `<zone>.gpkg` or `<zone>_overture.gpkg` left by a package from before the road label base choice is deleted, once the check below passes.

A new package has no flags. Run `detect` on it next, as [Tune a detector](#tune-a-detector) shows.


## Fill the buildings cache

The buildings cache is one GeoPackage of Overture buildings for every zone, layer `overture_buildings` in EPSG:3857. Ask kelviy for the file. To build it yourself, run `fetch-buildings` from `<repo>`:

```sh
.venv/bin/python -m sentinel2data.cli fetch-buildings \
  --dataset-dir <data-dir>/<baseline dataset> \
  --out <data-dir>/overture_buildings.gpkg
```

The command reads the public Overture release on S3 with no credentials, by default the latest one. Pass `--release <release>` to pick another. It fetches the buildings over each zone's whole tile grid, the area each zone's buildings file is clipped to, one zone at a time, and appends them to the file. Pass `--zone <zone filename stem>` to fetch only some zones.

A zone already in the file is skipped, so if the run stops, run the same command again and it carries on. To fetch every zone again, for example from a newer release, delete the file first. The first run also writes `overture_buildings_extents_<release>.json` next to the file, which lists the release's files that cover South Africa, so later runs skip that step.

Buildings are for review only. They never go into the dataset ([ADR 0006](../adr/0006-overture-buildings-are-review-context-only.md)).

## Rebuild safely

`build-zones` refuses to replace a zone in two cases:

- **The zone holds cleaning work.** Cleaning work is any human change in either version's GeoPackage. Examples are a changed label `status`, `reason`, `annotator` or geometry, an added or removed row, a reviewed chip, or a reviewed flag. The refusal names `migrate-zones`, which rebuilds a zone and carries its work over. See [Migrate an annotator's zones](migrate-zones.md).
- **QGIS has the zone open.** A `<zone>.gpkg-wal` file next to the GeoPackage means some program has it open. `build-zones` refuses such a zone even with `--overwrite`. Close the zone in QGIS and run the command again.

Pending detector output is not cleaning work. That is every flag that is not reviewed and has no `annotator`, and every `proposed` road that such a flag points at, while no one has saved a change to it in QGIS. Rebuilding drops it. Run `detect` again to bring it back.

For each refused copy the command prints `Refused <code>/<folder>/<zone>: <reason>`. It builds the other copies, then exits with code 1.

!!! warning "`--overwrite` replaces the zone"
    With `--overwrite`, `build-zones` rebuilds a zone that holds cleaning work. It also resets the `label_base` file to the default. It first renames each old file with work to `<zone>.gpkg.<timestamp>.bak` in its own folder, for example `<zone>.gpkg.20261123T153000.bak`. The new GeoPackage has none of the old cleaning work. No command copies work from a `.bak` file back into a zone. Do not use `--overwrite` on a zone that a teammate is cleaning or has handed back.

The packager always rewrites `<zone>.qgs`, `label_base`, `<zone>_s2_rgbnir.tif` and both reference files. A layer or style that someone added to the project is lost.

`raw_id` depends only on each road's clipped geometry and its road class. Rebuilding from the same baseline gives the same `raw_id` values, and the three copies of a shared zone have the same `raw_id` values.

## Refresh a zone's project

A zone's `<zone>.qgs` is written when the zone is built, so it holds the styling, value lists and flag categories of that moment. The packager also writes each GeoPackage's `label_reasons` table then. That table feeds the reason drop-down and the review panel's reason lists. After a change to `cleaning/qgis_project.py`, a new flag type, a changed label or a change to `LABEL_REASONS`, a zone built earlier keeps its old project and reason list. A flag whose type the project has no category for is not drawn at all. Rebuilding would fix it, but it rebuilds the labels and refuses a zone that holds cleaning work, so write the projects again instead:

```bash
python -m sentinel2data.cli rewrite-qgis-project --zones-dir <zones folder>
```

`--zones-dir` can be the whole tree, one annotator's folder or any folder under it, because zone folders are found at any depth. `--zone <zone>` limits it to one zone, every copy of it. `--zone <code>/<folder>/<zone>` picks one copy. Repeat the option for several. It replaces `<zone>.qgs`, pointed at the version the `label_base` file names. In each GeoPackage it rewrites only the `label_reasons` table, and only when that table differs from `LABEL_REASONS`. Labels, flags and chips are never written, so no cleaning work is at risk. Run it with unchanged code and it writes the same bytes and leaves the GeoPackages untouched, so it is safe over every zone. Reopen the project in QGIS afterwards to see the change.

Close the zone in QGIS first. QGIS holds the project in memory and writes its own copy back when it saves, which would undo the rewrite. The command refuses a zone either of whose GeoPackages has a `-wal` file, prints `Refused <path>: <reason>`, rewrites the other zones and exits with code 1. It also refuses a zone folder with no `label_base` file.

It also refuses a zone of another package version. A zone packaged before 2026-12-02 is package version 1, with `defect` where the current project expects `reason`. A zone packaged before KEL-100 is version 2, with the old reason list. A zone packaged before KEL-110 is version 3, with a `basemap` file where the current code reads `label_base`. None of these projects can be rewritten. [Migrate](migrate-zones.md) such zones to the current version. The migration writes a new project.

## Tune a detector

Every detector threshold and toggle is in `src/sentinel2data/configs/detectors.yaml`. The file has one section per detector, `gap`, `stub`, `duplicate`, `crossing`, `reference` and `invalid_car_reference_road`, plus two shared tolerances. Each section has `enabled` and `hidden`. `enabled` runs the detector. `hidden` still writes its flags, but leaves them out of the review queue.

The two reference-source detectors compare each version's labels with its reference: Overture for a CDNGI version, CDNGI for an Overture one. Their settings are per source. `reference.cdngi` and `reference.overture` each give the source's full layer, `path`, and its `missing_classes`, which apply when it is the reference. `invalid_car_reference_road.cdngi` and `.overture` each give the source's `label_classes`, checked when it is the road label base, and its `non_car_classes`, read when it is the reference. `invalid_car_reference_road` reads the full layers, tolerance and sample spacing from the `reference` section.

1. Copy the default config, for example to `<data-dir>/detectors.yaml`.
2. Set `reference.cdngi.path` and `reference.overture.path` to your copies of `cdngi_full.parquet` and `overture_full.parquet`. `~` is expanded.
3. Change the thresholds you want to tune.
4. Close every zone you want to run on in QGIS.
5. Run `detect`:

    ```sh
    .venv/bin/python -m sentinel2data.cli detect \
      --zones-dir <data-dir>/<zones folder> \
      --detector-config <data-dir>/detectors.yaml \
      --zone <zone filename stem>
    ```

    Without `--detector-config`, `detect` reads the default file. Without `--zone`, it runs on both versions of every zone at any depth under `--zones-dir`, each copy of a shared zone included. `--zone` works as in [Refresh a zone's project](#refresh-a-zones-project), and `--zone <code>/<folder>/<zone>/<label_base>` picks one version.

6. Read the counts. `detect` prints the flags found per type for each zone version, labelled by its path under `--zones-dir` and its road label base, and the version's ratio of reference road length to road label base road length. Then it prints a line of totals. For example `B/Train/<zone>/cdngi: crossing 1, stub 1; overture/cdngi road length ratio 0.83` and `All zones: crossing 1, stub 1`. A ratio well below 1 means the reference maps much less road than the road label base there, so its flags are weak evidence.

The config must hold exactly the expected keys with the expected types. A missing, unknown or mistyped key stops `detect` before it runs on any zone. A missing full layer stops it too, unless `reference.enabled` and `invalid_car_reference_road.enabled` are both `false`.

`detect` refuses a zone that QGIS has open, a zone packaged before the current flag contract, and a flat package from before the road label base choice. It runs the other zones and exits with code 1. Rebuild or migrate an outdated zone first.

A re-run never loses review work. `detect` matches this run's flags against the stored flags by flag key:

- A flag someone worked on never changes and is never removed, even if the new config no longer finds it. That is a reviewed flag, or one with an `annotator`.
- Any other flag found again stays as it is, with the same fid.
- Any other flag not found again is deleted, with its `proposed` road.
- A new flag is added with `reviewed` false, unless a stored flag already has its key.

So a second run with the same config changes nothing. A tighter threshold removes only flags no one worked on. A looser threshold only adds flags. A disabled detector keeps its flags. Each run appends one row to the zone's `detector_runs` layer with the time and the full config it used.

The review queue reads `hidden` from the zone's latest run. After you change `hidden`, run `detect` again.

## Add a detector

A detector is a function that reads one zone and the config and returns its flags. The [detectors explainer](../explainers/detectors.md) describes the detectors that exist and how the runner merges their flags. All the code named below is in `src/sentinel2data/cleaning/`.

1. **Write the function** in `detectors.py`, with the `Detector` signature `(zone: Zone, config: DetectorConfig) -> gpd.GeoDataFrame`. A `Zone` holds:
    - `roads`, the `raw_labels` rows, one 2D LineString each, indexed by raw_labels fid, with their `raw_id`. This is the snapshot from before any cleaning. Detectors never read the `labels` that annotators edit, so a correction never changes a flag.
    - `kept_area`, the union of the kept tiles. Use `zone.in_kept_tiles` to keep only flags that lie inside or touch a kept tile.
    - `boundary`, the zone outline. Use `zone.on_boundary` to skip ends that the zone edge cut.
    - `label_base`, the source the raw labels come from, and `reference`, the other one.

    Return one row per suspected defect, with the columns `flag_key`, `type`, `source`, `raw_ids` and a geometry. `source` is `labels` or `reference`. The geometry is a point, or a single-part polygon for an area. Add a `proposal` column with a connector line only if the detector proposes a fix, as `gap_flags` does. Build the rows with `_flag_rows`, or `_flags_from_labels` when the detector and the flag type share a name. The runner adds `detector`, `reviewed = false` and the empty fields.

2. **Make the flag key stable.** Build every key with `flag_key`. It gives `<detector>:<type>:<raw_ids>@<x>,<y>`, with the location rounded to the metre. The same roads must give the same key on every run, or a re-run treats a reviewed flag as gone and adds an unreviewed twin next to it. Do not put a fid, a run time, a row order or a random value in the key or in the flag point. Take `raw_ids` from the roads the flag names.

3. **Add its config.** Write a frozen dataclass with `enabled: bool`, `hidden: bool` and one field per threshold. Give no field a default, because every value must come from the YAML. Add it to `DetectorConfig` under the detector's name.

4. **Add its section** to `src/sentinel2data/configs/detectors.yaml`, with every field. The parser rejects a config that lacks the section, so tell teammates to add it to their own copies too.

5. **Register it** in `DETECTORS` at the end of `detectors.py`. The registry key must match the `DetectorConfig` field. The same name is the detector's config section and the `detector` field of its flags.

6. **Add a new flag type, if it has one.** Add the type to `FLAG_TYPES` in `contract.py`. Add its style to `FLAG_TYPE_STYLES` in `qgis_project.py`, with `Point` or `Polygon` to pick the flag layer. The module fails to import if a type has no style. If **Apply fix** on the flag should delete roads, add the type to `DELETING_FLAG_TYPES` in `review.py`, and to `LABEL_REASONS["deleted"]` in `contract.py` if it is not there yet. If it is an area that should delete only the rows inside it, add it to `AREA_DELETING_FLAG_TYPES` too.

7. **Write the tests.** Test the detector end to end on the built synthetic zone, as `tests/sentinel2data/test_geometry_detectors.py` does. Check that two runs with the same config leave the flags unchanged.

## Check your change

Run each check from `<repo>`:

1. Run the tests:

    ```sh
    .venv/bin/python -m pytest tests/sentinel2data
    ```

    The tests that open a zone in QGIS live in `tests/qgis`. They run in QGIS's own Python with pytest-qgis. The command above runs them through `tests/sentinel2data/test_qgis_suite.py`, which skips them when it finds no QGIS Python with pytest-qgis. To set one up, install the test tools into QGIS's Python once:

    ```sh
    <qgis python> -m pip install -r tests/qgis/requirements.txt
    ```

    Set `QGIS_PYTHON` to that Python if the tests do not find it. To run only the QGIS tests and see each result, run them in QGIS's Python:

    ```sh
    QT_QPA_PLATFORM=offscreen PYTHONPATH=<qgis prefix>/share/qgis/python \
        <qgis python> -m pytest tests/qgis
    ```

2. Run ruff, then pyright, on the files you changed:

    ```sh
    .venv/bin/ruff check <paths>
    .venv/bin/ruff format <paths>
    .venv/bin/pyright <paths>
    ```

3. If you changed the docs, build the site:

    ```sh
    .venv/bin/python tools/build_docs.py
    ```

    It fails on a broken link or anchor, a local path, a Google Drive or Docs link, or a credential.

In the same change, update the explainer for the feature: [detectors](../explainers/detectors.md) for a detector, [zone cleaning](../explainers/zone-cleaning.md) for the packager. If you changed a command, a flag or a file that this page names, update this page too. After a change, migrate the zones that hold cleaning work, as [Migrate an annotator's zones](migrate-zones.md) describes.
