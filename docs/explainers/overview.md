# Overview

How the parts of the repository fit together, from source imagery and road lines to a tiled ROSA dataset. Read this first, then the explainer for the part you care about.

## Core idea

ROSA is a road dataset built by laying a national road layer on Sentinel-2 images of 60 zones in South Africa and cutting them into tiles. The labels are a naive overlay, so a cleaning step lets annotators correct them zone by zone before the dataset is built again. The tiled dataset is what this repo hands over. Road models, GeoSAMRoad among them, live in other repos and read the tiles through the dataset contract. See ADR 0002.

## How it works

```text
road source (CDNGI)  --roads-->  road parquet --+
                                                +--generate-->  ROSA dataset (baseline)  --> consumers
zone imagery (60 COGs, pre-split) --------------+                 |                     (GeoSAMRoad, others)
                                                        build-zones|
                                                                   v
                                     zone packages, cleaned in QGIS
                                     (assembler planned, regenerates)
```

1. **Road lines.** The `roads` command maps one road source into a single road parquet with a road class and a buffer per line. The production baseline uses CDNGI. See [road vectors](road-vectors.md).
2. **Zone imagery.** Each zone is one 10 m image in UTM with 20 bands, already sorted into `train/`, `val/` and `test/` folders. Where these images were made is not recorded, see KEL-28.
3. **Tiling.** `generate` burns the roads into a mask, cuts a fixed 512 px grid, keeps tiles with roads and no missing pixels, and writes five artifacts per tile plus the metadata and split CSVs. The first run, frozen, is the baseline. See [dataset tiling](dataset-tiling.md). `norm-stats`, `summary` and `change-report` describe the result, see [dataset stats](dataset-stats.md).
4. **Cleaning.** `build-zones` turns the baseline into zone packages, one folder per annotator as the allocation says, for annotators to correct in QGIS against aerial imagery. Each package holds a CDNGI and an Overture version of the zone, and the annotator cleans the one its road label base names. `detect` adds flags, and the review queue and QGIS plugin step annotators through them. Merging cleaned zones back into a road layer and running `generate` again is planned, not built. See [zone cleaning](zone-cleaning.md).
5. **Hand-over.** A consumer reads the tiles, the metadata table and the split CSVs, as the [dataset contract](../contract/spec.md) defines them. `generate` writes a manifest and runs the contract validator before it finishes. The constants, the validator and a tile reader live in the `rosa_contract` package.

## Details that matter

- **Bands are named.** `generate` writes each band's name into the tile, in the order `rosa_contract.BANDS` gives: 18 source bands, then 3 enhanced RGB bands.
- **The contract package installs on its own.** `rosa_contract` is a uv workspace member under `packages/rosa-contract/` that depends only on numpy, pandas, pyarrow and rasterio, so a consumer can install it without the cleaning pipeline. It ships the golden fixture for consumers' tests.
- **Raw labels until cleaning lands.** Every dataset built today holds the uncleaned CDNGI overlay.

## Why it's like this

- **The model code moved out.** The cleaning team never ran it, and it made setup heavy. The tiled dataset is the only interface between this repo and the models. See ADR 0002. The deleted code is at the `pre-split` tag.
- **The reference imagery decides road position during cleaning**, and the 2020 Sentinel-2 image decides whether a road exists, confirmed with the reference imagery. See ADR 0004.
- **The dataset is released under ODbL**, because Overture geometry is in the labels. `generate` writes `LICENSE` and `ATTRIBUTION` at the dataset root. See ADR 0004.
- **The reference source reaches the labels only through a proposal** that an annotator accepts, and the copied row records its `data_source`, `overture` or `cdngi`. See [ADR 0003](../adr/0003-overture-geometry-in-labels-with-attribution.md).
- Most other design choices have no recorded reason yet. Each one is a sub-issue of KEL-12, linked from the explainer it belongs to.

## Weak spots and ideas

- **The adjacency graph is still a pickle.** Other languages struggle to read it, and only the restricted unpickler makes it safe to load. Moving it to parquet is contract 2.0.0, see KEL-75.
- **`roads` has no tests.** The rest of `sentinel2data` runs against a synthetic-zone test harness.

## Code map

- `src/sentinel2data/`: the dataset builder and the cleaning tools. `cli.py` has the `roads`, `generate`, `norm-stats`, `summary`, `change-report`, `build-zones`, `detect`, `assign-zones` and review commands. `generator/` tiles, `cleaning/` packages, detects and reviews, `supplementary/` holds roads and stats.
- `packages/rosa-contract/`: the `rosa_contract` package: the constants every ROSA dataset promises, the manifest, the validator, the tile reader and the golden fixture.
- `docs/adr/`, `docs/guides/`, `GLOSSARY.md`: decisions, the usage guides and the shared vocabulary.
