# Data Description

Every file the guides use: what it is for, which steps need it, where it goes and where to get it.

Terms such as zone package, baseline, road label base and reference source are defined in the [glossary](../glossary.md). On this page, `<repo>` is your clone of the repo, `<zones-dir>` is a folder for zone packages, and `<data-dir>` is a folder for the full data. You choose where each folder goes.

## Cleaning labels

You need these things:

- The repo, set up as in [Setup](setup.md).
- The zone package of each zone you claim. That is the `<zone>/` folder and everything in it, the first six rows of the table below.
- An internet connection. QGIS loads the NGI aerial imagery from the web each time you open a zone.

## Regenerating package zones or changing a detector

Run `build-zones`, `detect` or `assign-zones`, as described in [Change a detector or the packager](change-detector-or-packager.md). In addition to the repo, it needs the full data, the remaining rows of the table below.

Use the same frozen baseline, roads parquets and zone imagery. Each road's `raw_id` comes from its geometry and road class. A zone package built from other inputs gets other `raw_id` values, and its cleaned labels no longer match the baseline.

## All files

| File | Purpose | Steps that need it | Where it goes | Where to get it |
| --- | --- | --- | --- | --- |
| `<zone>/` | The zone package, the folder that holds the next six rows. Keep it together, because the QGIS project finds the other files by relative path. You hand back this whole folder. | All cleaning steps | `<zones-dir>/<zone>/` | The shared Drive. Ask kelviy for the link. See [File Downloads](claim-and-download.md). |
| `<zone>.qgs` | The QGIS project. Open this file to work on the zone. Its layers read the version the `label_base` file names. | Review, clean by hand | `<zones-dir>/<zone>/` | In the zone package |
| `label_base` | One word, `cdngi` or `overture`: the road label base you clean on, and the version that is published. The review queue panel's **Road label base** list rewrites it. Don't edit it by hand. | Review, hand back | `<zones-dir>/<zone>/` | In the zone package |
| `<zone>_s2_rgbnir.tif` | The zone's 2020 Sentinel-2 red, green, blue and near-infrared bands. QGIS shows the file as the Sentinel-2 RGB and Sentinel-2 false colour layers. | Checking a road against the 2020 imagery | `<zones-dir>/<zone>/` | In the zone package |
| `<zone>_buildings.gpkg` | Overture buildings clipped to the zone. QGIS shows them as the **Buildings** layer, hidden when the project opens. Both versions share it. For looking at only: buildings never go into the labels or the dataset. | Judging whether a faint line is a road to houses | `<zones-dir>/<zone>/` | In the zone package |
| `cdngi/`, `overture/` | The two versions of the zone, one per road label base. Each holds the next two rows. Your work in each stays where you made it. | All cleaning steps | `<zones-dir>/<zone>/` | In the zone package |
| `<label_base>/<zone>.gpkg` | The version's zone GeoPackage. It holds the raw labels from the road label base, the labels you edit, the tiles, the chips and the flags with what you reviewed. | Review, clean by hand, hand back | `<zones-dir>/<zone>/<label_base>/` | In the zone package |
| `<label_base>/<zone>_reference.gpkg` | The reference source's roads, clipped to the zone: Overture in the CDNGI version, CDNGI in the Overture one. Use them to find where to look. Never copy them by hand. Accept an `additional_reference_road` proposal instead, which records the source as `data_source`. | Checking `additional_reference_road`, `missing_reference_road` and `invalid_car_reference_road` flags | `<zones-dir>/<zone>/<label_base>/` | In the zone package |
| `cdngi_dense.parquet` | The baseline roads parquet. The `roads` command made it from CDNGI, and `generate` built the baseline from it. The raw labels of each zone's CDNGI version, and the reference roads of its Overture version. | `generate`, `build-zones --roads`, `migrate-zones --roads` | `<data-dir>/cdngi_dense.parquet` | Ask kelviy for the files. |
| `cdngi_full.parquet` | The CDNGI roads in the same columns, for every road class, with Footpath, Track and Slipway kept as `ignored`. Build it from the raw provincial GeoPackages, never from the old cleaned CDNGI shapefile, which has no Footpath and the old, wider buffers. The reference that the flags of each Overture version are measured against, and its **Reference roads (all classes)** layer. | `detect`, `build-zones` and `migrate-zones` through `reference.cdngi.path` | `<data-dir>/cdngi_full.parquet` | Ask kelviy for the files, or build it with `roads --cdngi <cdngi> --all-classes`. |
| `overture_full.parquet` | The Overture roads in the same columns, plus Overture's `class` and `subclass`, for every road class. The reference that the flags of each CDNGI version are measured against, and its **Reference roads (all classes)** layer. | `detect`, `build-zones` and `migrate-zones` through `reference.overture.path` | `<data-dir>/overture_full.parquet` | Ask kelviy for the files, or build it with `roads --overture <raw> --all-classes`. |
| `overture_dense.parquet` | The Overture car classes. The raw labels of each zone's Overture version, and the reference roads of its CDNGI version. Copies built before KEL-101 also hold `track` and `living_street`. In those copies, `residential` is medium and the links have their own `links` group. Rebuild it with `roads --overture <raw>` to get the current large, medium and small classes. | `build-zones --overture`, `migrate-zones --overture` | `<data-dir>/overture_dense.parquet` | Ask kelviy for the files. |
| `overture_buildings.gpkg` | The buildings cache: Overture buildings over every zone's whole tile grid, in layer `overture_buildings`. Each zone's buildings file is clipped from it. | `build-zones --buildings`, `migrate-zones --buildings` | `<data-dir>/overture_buildings.gpkg` | Ask kelviy for the file, or build it with `fetch-buildings`. See [Fill the buildings cache](change-detector-or-packager.md#fill-the-buildings-cache). |
| `ROSASampling60zones2020_images/` | The zone imagery. One 2020 Sentinel-2 image per zone, 60 in all, sorted into `train/`, `val/` and `test/`. | `generate`, `build-zones --imagery-dir` | `<data-dir>/ROSASampling60zones2020_images/` | Ask kelviy for the files. |
| Baseline dataset folder | The frozen baseline that `generate` wrote. `build-zones` reads its `tile_status/` and `generation_report.yaml`. `assign-zones` reads its `metadata.parquet`. Never regenerate or edit it. | `build-zones --dataset-dir`, `assign-zones --dataset-dir` | `<data-dir>/<baseline>/` | Ask kelviy for the files. |
| CDNGI road GeoPackages | The raw national road layer, one GeoPackage per province. You need them only to rebuild `cdngi_dense.parquet` or `cdngi_full.parquet`. `roads` skips the macOS `._*` files a copy can leave in the folder. | `roads --cdngi`, with `--all-classes` for the full layer | `<data-dir>/<cdngi>/` | Ask kelviy for the files. |
| Overture roads GeoParquet | The raw Overture download. You need it only to rebuild `overture_full.parquet` or `overture_dense.parquet`. | `roads --overture`, with `--all-classes` for the full layer | `<data-dir>/<overture>.parquet` | Ask kelviy for the files. |
| `allocation.csv` | The zone allocation: each zone's `split`, its `owner` code (`A`, `B` or `C`) and whether it is `shared`. Codes only, never names. | `build-zones --allocation` | `<repo>/src/sentinel2data/configs/allocation.csv` | In the repo |
| `detectors.yaml` | The detector thresholds and switches. Set `reference.cdngi.path` and `reference.overture.path` to your copies of `cdngi_full.parquet` and `overture_full.parquet`. | `detect --detector-config` | `<repo>/src/sentinel2data/configs/detectors.yaml` | In the repo |
| Assignment CSV | The zone copies each annotator cleans, one row per copy, with `zone`, `split`, `annotator`, `published` and `shared`. | Written by `assign-zones --out` | Any folder | Kelviy runs `assign-zones`. See [File Downloads](claim-and-download.md). |
