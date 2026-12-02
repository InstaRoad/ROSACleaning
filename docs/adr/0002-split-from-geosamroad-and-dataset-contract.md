---
status: accepted
---

# ROSACleaning splits from GeoSAMRoad, and the tiled dataset is the contract between them

ROSACleaning began as a fork of GeoSAMRoad and carried its whole model stack: training, inference, metrics, a web app, an Earth Engine fetch package and deployment files. The cleaning team never ran any of it. It made setup heavy, with torch, terratorch, a CUDA index and git-sourced model packages. It made setup fragile too, because syncing the environment the wrong way uninstalled those extras. And it filled half the docs site with model pages.

So the model code leaves this repo. The `geosamroad` package, the `geosamroad_app` web app, the `globalurbanmapper_gee` package, the deployment files and their tests are deleted. The project is renamed `rosacleaning`. The `sentinel2data` module keeps its name. The `pre-split` tag marks the last commit that holds the model code. No code will be merged from upstream GeoSAMRoad again.

GeoSAMRoad is developed in its own repo and reads the dataset this repo produces. Before the split the two halves imported each other's constants: the generator took band names from the model package, and the model package took `BORDER_EPS` from the generator. Once the code lives in two repos, nothing keeps the two sides in agreement. A reordered band, a renamed column or a changed file format would show up as a silent training bug rather than an error. So the coupling becomes an explicit, versioned and enforced **dataset contract**.

## Decisions

- **The tiled dataset is the interface.** The contract covers what `generate` writes: the five artifacts of each tile, the metadata table and the split CSVs. The five artifacts are the imagery COG, the mask raster, the graph parquet, the adjacency pickle and the keypoint raster. The tile-status tables and the generation report are outside the contract. A consumer depends on these files, never on this repo's code.
- **Version 1.0.0 is today's layout.** It is the 21-band layout v3 with every format as it is, the pickled adjacency graph included. The v1 and v2 band layouts are deleted, so only one layout remains.
- **A manifest and a validator enforce the contract.** Every dataset carries `manifest.json` at its root. The manifest states the contract version and the format facts, such as the band names in order, tile size, pixel size, `BORDER_EPS` and `KEYPOINT_RADIUS`. It also states whether the labels are `raw` or `cleaned`. `generate` writes the manifest and runs the full validator as its last step, and it fails if the dataset breaks the contract. A dataset that breaks the contract never leaves the producer. The manifest and validator arrive in a second change, after this split. The [contract spec](../contract/spec.md) defines the files and rules, and changes with each contract version. This ADR keeps the reasoning.
- **The contract follows semver.** Adding a column or an optional field is a minor bump. Removing or renaming anything, or changing its meaning, unit, order or format, is a major bump. Consumers must ignore columns and fields they do not know, and must refuse a dataset whose major version they do not know.
- **The dataset constants live in `rosa_contract`.** It is a uv workspace member in `packages/rosa-contract/` with its own project file, so a consumer can install it without the cleaning pipeline. It owns the band names and their order, the source bands, the dropped S1 descending bands, the enhanced RGB bands, the tile size, the tile folder names, the tile naming pattern, `BORDER_EPS`, `KEYPOINT_RADIUS` and the tile statuses. The generator imports them from there, so the code that writes the dataset and the code that describes it cannot drift apart. Its runtime dependencies may only be numpy, pandas, pyarrow and rasterio. The constants need none of them yet. Model-specific band mappings, such as the TerraMind order and the S2L2A and S1GRD indices, stay in GeoSAMRoad, so the contract describes the dataset and not one model's needs.

## Considered options

- **Keep the model code in this repo.** Rejected for the setup cost, the fragile environment and the half-model docs described above.
- **Split the code and rely on a shared understanding of the tile layout.** Rejected because a change on one side would surface as a silent training bug on the other.

## Deferred

- **Parquet adjacency.** The adjacency graph stays a Python pickle in 1.0.0. Moving it to parquet changes a format, so it will be contract 2.0.0.
- **A separate repo for `rosa_contract`.** The package is laid out as its own workspace member so it can move with little effort. It stays here for now.

## Consequences

- A fresh environment installs no torch or CUDA packages, and a plain `uv sync` is safe.
- Old datasets on disk are not migrated. Datasets will be regenerated from scratch.
- GeoSAMRoad must take over the model band mappings and read the band order from the dataset rather than from this repo's code.
