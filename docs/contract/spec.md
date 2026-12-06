# Dataset contract 1.1.0

This page defines the tiled ROSA dataset: the files `generate` writes, what each one holds, and the rules a consumer can rely on. It is enough to write a loader for ROSA tiles, or a producer of them, without reading the generator's code. [ADR 0002](../adr/0002-split-from-geosamroad-and-dataset-contract.md) records why the contract exists.

Every value on this page comes from the `rosa_contract` package, and a test fails if the two disagree. The package also holds a manifest reader, a validator, a tile reader and a small example dataset.

## Install

`rosa_contract` installs on its own, without the cleaning pipeline. It needs Python 3.12 or later, and it depends only on numpy, pandas, pyarrow and rasterio.

```bash
uv add "rosa-contract @ git+https://github.com/InstaRoad/ROSACleaning#subdirectory=packages/rosa-contract"
```

With pip, use `pip install` and the same quoted requirement. To keep your results reproducible, pin the requirement to a commit by adding `@<commit>` after the repository URL.

## Folder layout

```text
<dataset>/
  manifest.json            format facts, the contract version and the licence
  LICENSE                  the ODbL 1.0 notice
  ATTRIBUTION              the sources the labels come from
  metadata.parquet         one row per tile
  splits/
    train.csv              one row per tile of the split
    val.csv
    test.csv
  train/                   one folder per split, each with the five artifact folders
    imagery/<tile>.tif
    masks_raster/<tile>.tif
    masks_graph/<tile>.parquet
    mask_adj_graphs/<tile>.pkl
    mask_keypoints/<tile>.tif
  val/  ...
  test/ ...
```

`generate` also writes `tile_status/` and `generation_report.yaml`. They are not part of the contract and can change at any time.

## Tiles

A tile is a square cut from a zone, the large image of one sampled area. Its name is `<zone>_r<row>_c<col>`, with `row` and `col` its position in the zone's tile grid, counted from 0 at the top-left. The pattern is `TILE_STEM_RE`. Each tile has five artifacts, all named after the tile, and all in the same split folder.

| Folder | Extension | Format | Dtype | Values | Metadata column |
| --- | --- | --- | --- | --- | --- |
| `imagery` | `.tif` | `geotiff` | `float32` | any | `image_path` |
| `masks_raster` | `.tif` | `geotiff` | `uint8` | `0, 1` | `mask_path` |
| `masks_graph` | `.parquet` | `geoparquet` | none | none | `mask_graph_path` |
| `mask_adj_graphs` | `.pkl` | `pickle` | none | none | `mask_adj_graph_path` |
| `mask_keypoints` | `.tif` | `geotiff` | `uint8` | `0, 255` | `mask_keypoint_path` |

- **`imagery`** is a tiled GeoTIFF with one band per entry of `bands`, in the order below. Each band's description is its name.
- **`masks_raster`** holds 1 on road pixels and 0 elsewhere. Roads are drawn as buffered lines, so a road is one or more pixels wide.
- **`masks_graph`** is a GeoParquet of the road lines clipped to the tile, in the tile's CRS, in metres.
- **`mask_adj_graphs`** is a pickled `dict`. Each key is a node `(x, y)` in tile pixel coordinates, with x to the right and y down, rounded to 0.01 px. Its value is the `list` of neighbour nodes. Every vertex of every road line is a node.
- **`mask_keypoints`** holds 255 in a square around every intersection and dead end, and 0 elsewhere. Nodes within `BORDER_EPS` px of the tile edge are left out, because the clip at the tile edge made them.

## Constants

| Constant | Value | Meaning |
| --- | --- | --- |
| `TILE_SIZE` | `512` | The tile edge, in pixels, of a production dataset. A dataset states its own in the manifest's `tile_size`. |
| `PIXEL_SIZE` | `10.0` | The ground size of one pixel, in metres. |
| `CRS_RULE` | `zone_utm` | Every artifact of a tile is in the WGS 84 / UTM CRS of the tile's zone: EPSG:326xx in the north, EPSG:327xx in the south. The metadata `crs` column names it. |
| `BORDER_EPS` | `1.0` | Graph nodes this close, in pixels, to a tile edge are border nodes, not keypoints. |
| `KEYPOINT_RADIUS` | `1` | Half-width, in pixels, of the square drawn for each keypoint. A radius of 1 draws 3 by 3 px. |

Read the tile size from the manifest rather than assuming 512. The golden fixture uses 128 px tiles.

## Bands

The imagery holds 21 bands: 18 kept source bands, then 3 enhanced RGB bands. Band 1 is the first band in the GeoTIFF.

| Band | Name |
| --- | --- |
| 1 | `B4_R` |
| 2 | `B3_G` |
| 3 | `B2_B` |
| 4 | `B8_NIR` |
| 5 | `B5` |
| 6 | `B6` |
| 7 | `B7` |
| 8 | `B8A` |
| 9 | `B11` |
| 10 | `B12` |
| 11 | `VV_ascending` |
| 12 | `VH_ascending` |
| 13 | `elevation` |
| 14 | `slope` |
| 15 | `aspect` |
| 16 | `esa_urban_10m` |
| 17 | `gisa_urban_10m` |
| 18 | `wsf_urban_10m` |
| 19 | `B4_R_enhanced` |
| 20 | `B3_G_enhanced` |
| 21 | `B2_B_enhanced` |

Bands 1 to 10 are Sentinel-2 reflectance, 11 and 12 are Sentinel-1 backscatter from the ascending pass, 13 to 15 are terrain, and 16 to 18 are urban extent layers. Bands 19 to 21 are bands 1 to 3 rescaled to 0 to 1, gamma-corrected with gamma 0.4, then put through CLAHE. Find a band by its name in the manifest's `bands`, not by a hard-coded index.

## Tables

Column types are `int`, `float`, `str`, `str_list` and `geometry`. A `str_list` is a list of strings, and a `geometry` is WKB. A `float` column may hold integers. Every table may have more columns than these, and consumers must ignore the ones they do not know.

### Metadata table

`metadata.parquet` is a GeoParquet with one row per tile. Paths are relative to the dataset folder.

| Column | Type | Meaning |
| --- | --- | --- |
| `image_id` | `int` | Row number, unique in the dataset. |
| `zone_name` | `str` | The zone's name, or `RandomSample<n>` for an unnamed zone. |
| `image_path` | `str` | Path of the imagery. |
| `mask_path` | `str` | Path of the mask raster. |
| `mask_graph_path` | `str` | Path of the graph parquet. |
| `mask_adj_graph_path` | `str` | Path of the adjacency pickle. |
| `mask_keypoint_path` | `str` | Path of the keypoint raster. |
| `road_pixels` | `int` | Road pixels in the mask. |
| `road_density` | `float` | `road_pixels` divided by the tile's pixel count. |
| `road_density_classification` | `str` | `Low`, `Medium` or `High`, from Jenks breaks over the whole dataset, or `Empty`. |
| `urbanisation_classification` | `str` | The zone's urbanisation class, such as `Rural`, `PeriUrban` or `Urban`. |
| `biome` | `str` | The zone's biome. |
| `satellite_image_dates` | `str_list` | Start and end date of the imagery. See the limitations below. |
| `split_set` | `str` | `train`, `val` or `test`. |
| `crs` | `str` | The tile's CRS, such as `EPSG:32735`. |
| `tile_bounding_geometry` | `geometry` | The tile's footprint, in WGS 84. |
| `tile_size` | `int` | The tile edge, in pixels. |
| `band_count` | `int` | The number of imagery bands. |
| `spatial_resolution` | `float` | The pixel size, in metres. |

### Split CSVs

`splits/<split>.csv` has one row per tile of the split, with these columns from the metadata table.

| Column | Type | Meaning |
| --- | --- | --- |
| `image_id` | `int` | As in the metadata table. |
| `zone_name` | `str` | As in the metadata table. |
| `split_set` | `str` | As in the metadata table. |
| `image_path` | `str` | As in the metadata table. |
| `mask_path` | `str` | As in the metadata table. |
| `mask_graph_path` | `str` | As in the metadata table. |
| `mask_adj_graph_path` | `str` | As in the metadata table. |
| `mask_keypoint_path` | `str` | As in the metadata table. |
| `road_density` | `float` | As in the metadata table. |
| `biome` | `str` | As in the metadata table. |
| `urbanisation_classification` | `str` | As in the metadata table. |

### Graph parquet

| Column | Type | Meaning |
| --- | --- | --- |
| `road_class` | `str` | The source layer's road class, such as `Main Road` or `Street`. |
| `buffer` | `float` | The half-width, in metres, the road was drawn with in the mask. |
| `geometry` | `geometry` | The road line clipped to the tile. |

## Manifest

`manifest.json` sits at the dataset root. It holds format facts only, and no provenance such as a commit, a timestamp or checksums. The [JSON Schema](https://github.com/InstaRoad/ROSACleaning/blob/main/packages/rosa-contract/src/rosa_contract/manifest.schema.json) defines it, and it ships in the package as `manifest.schema.json`. `rosa_contract.manifest_schema()` returns it.

| Field | Meaning |
| --- | --- |
| `contract_version` | The contract version the dataset follows, such as `1.0.0`. |
| `labels` | `raw` for labels generated from the source road layer, `cleaned` for labels after cleaning. |
| `bands` | The band names, in order. |
| `tile_size` | The tile edge, in pixels. |
| `pixel_size` | The pixel size, in metres. |
| `crs_rule` | The CRS rule, `zone_utm`. |
| `border_eps` | `BORDER_EPS`. |
| `keypoint_radius` | `KEYPOINT_RADIUS`. |
| `artifacts` | The five artifacts. Each entry has the `folder`, `extension`, `format`, `column`, `dtype` and `values` from the tiles table. |
| `licence` | The SPDX identifier of the dataset's licence, `ODbL-1.0`. Added in 1.1.0. A 1.0.0 manifest has no `licence`, and `read_manifest` returns `None` for it. |

Every field except `licence` is required.

Check `labels` before comparing two models. A model trained on raw labels and a baseline from cleaned labels are not comparable.

## Licence

Every dataset is released under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Its labels hold road geometry from Overture Maps and OpenStreetMap, which are ODbL, so the dataset is a derivative database. [ADR 0004](../adr/0004-satellite-existence-basemap-per-zone-and-odbl.md) records the decision.

`write_manifest` writes two files next to `manifest.json`:

- **`LICENSE`** holds the ODbL notice.
- **`ATTRIBUTION`** credits Overture Maps Foundation, OpenStreetMap contributors and CDNGI.

If you use the dataset publicly, credit the sources in `ATTRIBUTION`. If you share an adapted version, share it under ODbL.

## Versioning

The contract follows semantic versioning.

- **Minor version.** Adding a column, an optional manifest field or a file at the dataset root is a minor bump.
- **Major version.** Removing or renaming anything, or changing its meaning, unit, order or format, is a major bump.

Version 1.1.0 added the optional `licence` manifest field and the `LICENSE` and `ATTRIBUTION` files.

A consumer must refuse a dataset whose major version it does not know. It must ignore columns and manifest fields it does not know. `read_manifest`, `Dataset` and `validate` do both.

## Validation

The validator checks a dataset folder against the contract. It never raises an exception for a broken dataset. It returns a report, and each violation in the report names a rule, a file and, where there is one, a tile.

```bash
python -m rosa_contract <dataset>            # full check, opens every file
python -m rosa_contract <dataset> --quick    # structure only, takes seconds
```

```python
import rosa_contract

report = rosa_contract.validate("<dataset>")  # quick=True for the quick check
if not report.ok:
    print(report)
```

The command exits with 1 when it finds a violation. `generate` writes the manifest with `labels: raw` and runs the full check as its last step. If the check finds a violation, `generate` prints the report and fails, so a broken dataset never leaves the producer.

The quick check reads the manifest, the metadata table and the split CSVs, and checks that every tile's five files exist. The full check also opens every file.

| Rule | Level | Meaning |
| --- | --- | --- |
| `manifest-missing` | quick | The dataset has no `manifest.json`. |
| `manifest-invalid` | quick | `manifest.json` is not JSON, or does not match the schema. |
| `version-unknown` | quick | The contract major version is not one the validator knows. |
| `manifest-contract` | quick | A manifest fact differs from the contract's value, such as a reordered band. |
| `metadata-missing` | quick | The dataset has no `metadata.parquet`. |
| `file-unreadable` | quick | A file exists but cannot be read. |
| `column-missing` | quick | A table lacks a required column. |
| `column-type` | quick | A required column has the wrong type. |
| `tile-name` | quick | A tile name does not match `<zone>_r<row>_c<col>`. |
| `artifact-path` | quick | A metadata path is not `<split>/<folder>/<tile><extension>`. |
| `artifact-missing` | quick | One of a tile's five files does not exist. |
| `split-missing` | quick | A split in the metadata table has no split CSV. |
| `split-tile-unknown` | quick | A split CSV row names a tile that is not in the metadata table. |
| `band-count` | full | The imagery has a different number of bands from the manifest. |
| `band-names` | full | The imagery band names, or their order, differ from the manifest. |
| `raster-dtype` | full | A raster has a different dtype from its artifact. |
| `tile-size` | full | A raster is not `tile_size` by `tile_size` px. |
| `crs` | full | A raster breaks the CRS rule, or disagrees with the metadata `crs` column. |
| `pixel-size` | full | The imagery pixel size differs from the manifest. |
| `raster-values` | full | A mask or keypoint raster holds a value its artifact does not allow. |
| `graph-outside-tile` | full | A graph line has coordinates outside the tile. |
| `adjacency-unsafe` | full | An adjacency pickle holds a type the restricted unpickler does not allow. |
| `adjacency-shape` | full | An adjacency pickle is not a dict of `(x, y)` node to neighbour list. |

## The adjacency pickle and the restricted unpickler

A pickle can name any Python function and run it while it loads. A downloaded dataset could carry a pickle that runs code on your machine. Load the adjacency pickles with `rosa_contract.load_adjacency(path)`, never with `pickle.load`.

`load_adjacency` uses `RestrictedUnpickler`. Pickle builds `dict`, `list`, `tuple`, `float` and `int` without importing anything, so the unpickler refuses every import. A payload therefore fails before it can run. After loading, any other type, such as a string or a set, is rejected too. Both raise `UnsafePickleError`.

## Reading tiles

```python
import rosa_contract

dataset = rosa_contract.Dataset("<dataset>")  # refuses an unknown major version
tile = dataset.read_tile(dataset.tile_names[0])
tile.imagery     # (bands, size, size) float32, bands in manifest order
tile.mask        # (size, size) uint8
tile.graph       # pandas DataFrame, geometry as WKB
tile.adjacency   # dict of (x, y) node to list of neighbour nodes
tile.keypoints   # (size, size) uint8
```

`rosa_contract.read_tile(<dataset>, <tile>)` reads one tile without keeping the `Dataset`.

## The golden fixture

The golden fixture is a tiny dataset that `generate` writes for a synthetic zone. It holds four 128 px tiles, two in `train` and one each in `val` and `test`, in about 5 MB. It ships inside the package, so your tests can load it with only `rosa_contract` installed.

```python
fixture = rosa_contract.golden_fixture_dir()
```

It passes the full check. This repo's tests fail if regenerating it no longer matches the committed copy, so a change to what `generate` writes shows up as a change to the fixture. Run your loader against it in CI.

## Known limitations

Version 1.1.0 describes the layout as `generate` writes it today. Fixing any of these is a future contract version.

- **`satellite_image_dates` is hard-coded.** Every tile says 2020-01-01 to 2021-01-01, whatever the imagery's real dates.
- **The enhanced RGB is stretched per tile.** Each tile is rescaled with its own minimum and maximum, so its brightness cannot be compared with a neighbouring tile's.
- **One NaN pixel drops a tile.** A tile with a single missing pixel in any kept band is not in the dataset.
- **The right and bottom edges of each zone are discarded.** The grid starts at the zone's top-left corner and cuts only full tiles, so each zone loses a strip up to one pixel less than a tile wide.
- **The adjacency graph is a Python pickle.** Other languages cannot read it easily. Contract 2.0.0 is planned to move it to parquet.
- **Masks and keypoints use different values.** The mask raster holds 0 and 1, and the keypoint raster holds 0 and 255.
- **Masks declare 0 as nodata.** GIS tools show non-road pixels of the mask and keypoint rasters as empty.
