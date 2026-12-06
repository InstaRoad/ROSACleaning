# rosa-contract

The ROSA dataset contract, as a package a consumer can install without the cleaning pipeline:

- the constants every tiled ROSA dataset promises: band names and order, tile size, pixel size, artifacts, required columns, graph constants and tile statuses;
- `read_manifest` and `write_manifest` for `manifest.json`, and its JSON Schema in `manifest.schema.json`. `write_manifest` also writes the dataset's `LICENSE` (ODbL 1.0) and `ATTRIBUTION` files;
- `validate(dataset_dir, quick=False)`, which returns a report of named violations;
- `Dataset` and `read_tile`, a minimal tile reader;
- `load_adjacency` and `RestrictedUnpickler`, which load the adjacency pickles without running code;
- `golden_fixture_dir()`, a tiny dataset generated from a synthetic zone, for testing a loader.

The contract spec page on the docs site describes the format.
