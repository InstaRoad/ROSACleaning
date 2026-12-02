# Dataset statistics

How `sentinel2data.cli norm-stats`, `summary` and `change-report` describe a generated ROSA dataset.

## Core idea

Three small commands run on a finished dataset. `norm-stats` reads every train tile and computes one mean and one standard deviation per band. `summary` reads the metadata table and reports, per split, how the tiles spread over biome, urbanisation and road density. `change-report` compares a baseline with a previous dataset, zone by zone. Nothing in this repo reads their output. The `norm-stats` numbers are for the models that consume the dataset, such as GeoSAMRoad, which keeps its own copy of them.

## How it works

1. **List the train tiles.** `norm-stats` reads `splits/train.csv` and takes the unique `image_path` values. Val and test tiles are never read.
2. **Name the bands.** It opens the first tile. The band names come from the tile's band descriptions, which `generate` writes. A tile without descriptions falls back to the `rosa_contract.BANDS` order.
3. **Accumulate per band.** For each tile and each band, it keeps the valid pixels and adds their sum, sum of squares and count to running totals in float64. With `--sar-clip LOW HIGH`, it clips the VV and VH bands to that range first.
4. **Finish and write.** The mean is sum over count. The standard deviation is the square root of the mean of squares minus the squared mean. The command writes both lists to `norm_stats.yaml` under `data.norm_mean` and `data.norm_std`, then prints a table by band name.
5. **Summarise the metadata.** `summary` reads `metadata.parquet` and groups the tiles by `split_set`. For each split it writes the tile count and the share of each `urbanisation_classification`, `road_density_classification` and `biome` value. It adds the mean, median, 90th percentile and maximum of `road_density`. The result goes to `dataset_summary.yaml` and the terminal.
6. **Compare with a previous dataset.** `change-report` reads the baseline's `generation_report.yaml` (tile statuses and excluded road segments per zone) and `tile_status/` (each zone's split), and the previous dataset's `generation_report.yaml` (its `zones` list). It writes `kept_dropped_report.md`: one table per split and one per zone, with kept tiles before and after, drops by reason (no road, NaN), untiled edge positions, and the segments and km each excluded road class lost. It stops if a zone's split differs between the two.

## Details that matter

- **Zero counts as missing.** A tile with no nodata value drops every 0 pixel from the stats, because `--exclude-zero` is on by default. Generated tiles carry no nodata value, so this rule applies. It also drops real zeros, such as flat slope, north-facing aspect and enhanced RGB pixels at exactly 0.
- **Binary bands end up with mean 1 and std 0.** On the raw-labels baseline v2 (KEL-10), `esa_urban_10m`, `gisa_urban_10m` and `wsf_urban_10m` got exactly mean 1 and std 0. Only the 1 pixels survived the zero rule.
- **The stats are pooled over pixels, not averaged over tiles.** Every valid pixel weighs the same, so a tile with many zeros counts less.
- **A missing tile file is skipped with a printed line.** A tile with a different band count from the first tile stops the run.
- **`summary` shares include missing values.** It counts NaN as its own category, and it rounds shares to 4 decimals and density stats to 6.

## Why it's like this

- **Train split only.** The CLI help says "Pre-compute per-band mean and std over train split". No document gives the reason. Reason unknown, see KEL-20.
- **Stats printed by band name.** KEL-8 dropped the S1 descending bands. Its acceptance criteria require the normalisation stats to "select the same physical bands as before the change (checked by band name, not index)". So `norm-stats` names each band from the tile rather than by position.
- **Zero treated as missing by default.** Reason unknown, see KEL-22.

## Weak spots and ideas

- **`norm-stats` output reaches the models by hand.** Observed. Nothing in this repo reads `norm_stats.yaml`, and GeoSAMRoad did not read it at the split. A consumer copies the numbers into its own code, so a change to the train tiles or the imagery needs a new run and a new copy. The `rosa.yaml` comment points at `src/unet/configs/norm_stats.yaml`, a path that does not exist.
- **Excluded segment counts depend on how you count.** Observed in KEL-10. `change-report` (from `generate`) counts each source segment that touches the zone once (1,170 Track/Slipway segments), with km clipped to the zone (1,063.8 km). Counting the pieces left after clipping gives 1,183, and counting by WGS84 bounding box gives 1,197. Quote the method with the number.
- **The zero rule is wrong for some bands.** Observed in the frozen numbers. Binary urban bands get a useless std of 0. Slope, aspect and the enhanced RGB lose real zeros, which biases their mean upward. A per-band rule, or a real nodata value written by `generate`, would fix it.
- **The SAR clip is not recorded.** Observed. `--sar-clip` changes the SAR stats, but `norm_stats.yaml` does not say whether it was used, so a consumer cannot tell which stats it has.
- **One-pass variance.** Suspected. Sum of squares minus squared mean in float64 is fine at these magnitudes, but Welford's method would be safer for elevation, with mean 690.6.
- **`summary` gives no per-zone or road length view.** Observed. It reports shares of tiles only. A split can match on tile shares and still differ in road length or zone count. Nothing consumes `dataset_summary.yaml`.
- **Code smells.** Observed. `compute` shadows the built-in `sum`. `IMAGERY_COLS` is a single string with a plural name, and `_train_imagery_paths` wraps it in an if with one branch.

## Code map

- `src/sentinel2data/cli.py`, `norm_stats`, `summary` and `change_report`: the CLI entry points and their defaults.
- `src/sentinel2data/supplementary/compute_norm_stats.py`, `compute`, `_band_names`, `write_stats_yaml`: per-band train stats.
- `src/sentinel2data/supplementary/change_report.py`, `build_change_report`: the kept/dropped report.
- `src/sentinel2data/supplementary/summary.py`, `summarise_metadata` and `summarise_dataset`: per-split shares and road density stats.
- `packages/rosa-contract/src/rosa_contract/constants.py`, `BANDS`: the band order `norm-stats` falls back to.
