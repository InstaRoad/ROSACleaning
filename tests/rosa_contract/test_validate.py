"""Seam 2: what ``rosa_contract.validate`` reports for a dataset folder."""

import json

import geopandas as gpd
import pandas as pd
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
