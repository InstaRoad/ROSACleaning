# ROSACleaning

ROSA is a road dataset of Sentinel-2 imagery over 60 zones in South Africa, with road labels from a national road layer. This repo builds the tiled ROSA dataset and runs the cleaning of its road labels: annotators correct each zone in QGIS against aerial imagery, and the cleaned labels are tiled again.

![Road Example](images/PortElizabeth_AlbanyThicket_-33p896_25p579_Urban_r3_c2.png)

The road models, GeoSAMRoad among them, live in their own repo and read the tiled dataset. The `rosa_contract` package in `packages/rosa-contract/` holds the [dataset contract](docs/contract/spec.md): the constants every ROSA dataset promises, a manifest, a validator, a tile reader and a golden fixture for consumers' tests. [ADR 0002](docs/adr/0002-split-from-geosamroad-and-dataset-contract.md) records the split. The model code from before the split is at the `pre-split` tag.

## Documentation

Guides for cleaning the ROSA road labels, and explainers on how the pipeline works: <https://instaroad.github.io/ROSACleaning/>

## Getting started

This project uses the [`uv`](https://docs.astral.sh/uv/) package manager. Build the environment, then list the commands:

```bash
uv sync
.venv/bin/python -m sentinel2data.cli --help
```

Run the tests with `.venv/bin/pytest`. The [setup guide](docs/guides/setup.md) also covers QGIS and the data.

## Acknowledgement

- [SAM_Road](https://github.com/htcr/sam_road): the keypoint drawing in the tile generator is adapted from it.
