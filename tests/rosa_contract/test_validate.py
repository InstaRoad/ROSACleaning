"""Seam 2: what ``rosa_contract.validate`` reports for a dataset folder."""

import json
import pickle
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pytest
import rasterio
import rosa_contract


def first_tile(dataset):
    """Path of the first imagery tile of train."""
    return min((dataset / "train" / "imagery").glob("*.tif"))


def rules(report):
    return [v.rule for v in report.violations]


def test_a_generated_dataset_passes_quick_validation(dataset):
    report = rosa_contract.validate(dataset, quick=True)
    assert report.ok, str(report)


def test_a_missing_artifact_is_one_violation_naming_the_tile_and_file(dataset):
    stem = first_tile(dataset).stem
    (dataset / "train" / "mask_keypoints" / f"{stem}.tif").unlink()

    report = rosa_contract.validate(dataset, quick=True)

    assert rules(report) == ["artifact-missing"]
    (v,) = report.violations
    assert v.tile == stem
    assert v.file == f"train/mask_keypoints/{stem}.tif"


def edit_manifest(dataset, **fields):
    path = dataset / "manifest.json"
    data = json.loads(path.read_text())
    data.update(fields)
    path.write_text(json.dumps(data))


def test_a_missing_required_metadata_column_is_one_violation(dataset):
    meta = gpd.read_parquet(dataset / "metadata.parquet")
    meta.drop(columns="biome").to_parquet(dataset / "metadata.parquet")

    report = rosa_contract.validate(dataset, quick=True)

    assert rules(report) == ["column-missing"]
    assert report.violations[0].file == "metadata.parquet"
    assert "biome" in report.violations[0].message


def test_a_missing_required_split_csv_column_is_one_violation(dataset):
    csv = dataset / "splits" / "val.csv"
    pd.read_csv(csv).drop(columns="road_density").to_csv(csv, index=False)

    report = rosa_contract.validate(dataset, quick=True)

    assert rules(report) == ["column-missing"]
    assert report.violations[0].file == "splits/val.csv"


def test_an_unknown_extra_column_still_passes(dataset):
    meta = gpd.read_parquet(dataset / "metadata.parquet")
    meta["cloud_cover"] = 0.5
    meta.to_parquet(dataset / "metadata.parquet")
    csv = dataset / "splits" / "train.csv"
    pd.read_csv(csv).assign(note="x").to_csv(csv, index=False)

    report = rosa_contract.validate(dataset, quick=True)
    assert report.ok, str(report)


def test_an_unknown_major_version_is_one_violation(dataset):
    edit_manifest(dataset, contract_version="2.0.0")
    assert rules(rosa_contract.validate(dataset, quick=True)) == ["version-unknown"]


def test_a_newer_minor_version_with_unknown_fields_passes(dataset):
    edit_manifest(dataset, contract_version="1.4.0", cloud_mask="none")
    report = rosa_contract.validate(dataset, quick=True)
    assert report.ok, str(report)


def test_a_split_csv_row_for_a_missing_tile_is_one_violation(dataset):
    csv = dataset / "splits" / "test.csv"
    table = pd.read_csv(csv)
    ghost = table.iloc[[0]].replace({"_r0_c0": "_r9_c9"}, regex=True)
    pd.concat([table, ghost]).to_csv(csv, index=False)

    report = rosa_contract.validate(dataset, quick=True)

    assert rules(report) == ["split-tile-unknown"]
    (v,) = report.violations
    assert v.file == "splits/test.csv"
    assert v.tile is not None and v.tile.endswith("_r9_c9")


def test_an_invalid_manifest_is_one_violation(dataset):
    edit_manifest(dataset, labels="dirty")
    report = rosa_contract.validate(dataset, quick=True)
    assert rules(report) == ["manifest-invalid"]
    assert "labels" in report.violations[0].message


def test_a_missing_manifest_is_one_violation(dataset):
    (dataset / "manifest.json").unlink()
    assert rules(rosa_contract.validate(dataset, quick=True)) == ["manifest-missing"]


# Content mutations: full mode reports each as one violation, quick mode none.


def rewrite_raster(path, data, **profile):
    with rasterio.open(path) as src:
        meta = src.profile | {"count": data.shape[0], "height": data.shape[1], "width": data.shape[2]} | profile
        descriptions = src.descriptions
    with rasterio.open(path, "w", **meta) as dst:
        dst.write(data)
        for i, name in enumerate(descriptions[: data.shape[0]], start=1):
            if name:
                dst.set_band_description(i, name)


def drop_a_band(dataset, stem):
    path = dataset / "train" / "imagery" / f"{stem}.tif"
    with rasterio.open(path) as src:
        rewrite_raster(path, src.read()[:-1])


def shrink_the_tile(dataset, stem):
    path = dataset / "train" / "imagery" / f"{stem}.tif"
    with rasterio.open(path) as src:
        rewrite_raster(path, src.read()[:, :64, :64], blockxsize=32, blockysize=32)


def put_a_2_in_the_mask(dataset, stem):
    path = dataset / "train" / "masks_raster" / f"{stem}.tif"
    with rasterio.open(path) as src:
        data = src.read()
    data[0, 5, 5] = 2
    rewrite_raster(path, data)


def move_the_graph_off_the_tile(dataset, stem):
    path = dataset / "train" / "masks_graph" / f"{stem}.parquet"
    roads = gpd.read_parquet(path)
    roads.geometry = roads.geometry.translate(xoff=5_000)
    roads.to_parquet(path)


class Payload:
    """Touches ``marker`` when unpickled, if the unpickler lets it run."""

    def __init__(self, marker):
        self.marker = marker

    def __reduce__(self):
        return (Path(self.marker).touch, ())


def pickle_a_payload(dataset, stem):
    path = dataset / "train" / "mask_adj_graphs" / f"{stem}.pkl"
    path.write_bytes(pickle.dumps({(1.0, 2.0): [Payload(dataset / "ran")]}))


CONTENT_MUTATIONS = {
    "band-count": drop_a_band,
    "tile-size": shrink_the_tile,
    "raster-values": put_a_2_in_the_mask,
    "graph-outside-tile": move_the_graph_off_the_tile,
    "adjacency-unsafe": pickle_a_payload,
}


@pytest.mark.parametrize("rule", CONTENT_MUTATIONS)
def test_full_validation_reports_a_content_mutation_as_one_violation(dataset, rule):
    stem = first_tile(dataset).stem
    CONTENT_MUTATIONS[rule](dataset, stem)

    report = rosa_contract.validate(dataset)

    assert rules(report) == [rule], str(report)
    assert report.violations[0].tile == stem


@pytest.mark.parametrize("rule", CONTENT_MUTATIONS)
def test_quick_validation_skips_content_mutations(dataset, rule):
    CONTENT_MUTATIONS[rule](dataset, first_tile(dataset).stem)
    report = rosa_contract.validate(dataset, quick=True)
    assert report.ok, str(report)


def test_a_generated_dataset_passes_full_validation(dataset):
    report = rosa_contract.validate(dataset)
    assert report.ok, str(report)


def test_the_payload_in_a_malicious_pickle_never_runs(dataset):
    pickle_a_payload(dataset, first_tile(dataset).stem)
    pickle.loads(pickle.dumps(Payload(dataset / "control")))  # plain pickle runs it
    assert (dataset / "control").exists()

    rosa_contract.validate(dataset)

    assert not (dataset / "ran").exists()


def test_the_command_line_validator_exits_1_and_prints_the_violations(dataset, capsys):
    from rosa_contract.__main__ import main

    assert main([str(dataset)]) == 0
    (dataset / "manifest.json").unlink()
    assert main([str(dataset), "--quick"]) == 1
    assert "manifest-missing" in capsys.readouterr().out


def test_a_split_without_its_csv_is_one_violation(dataset):
    (dataset / "splits" / "val.csv").unlink()
    report = rosa_contract.validate(dataset, quick=True)
    assert rules(report) == ["split-missing"]
    assert report.violations[0].file == "splits/val.csv"
