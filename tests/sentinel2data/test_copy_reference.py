"""Review service, check-zones, packager work detection, and migrate-zones tests
for copying selected reference roads into labels, on both a CDNGI-base zone
(Overture reference) and an Overture-base zone (CDNGI reference)."""

import shutil
import sqlite3
from contextlib import closing

import pandas as pd
import pyogrio
import pytest

from sentinel2data.cleaning.contract import (
    REFERENCE_ALL_LAYER,
    REFERENCE_COPIES_LAYER,
    REFERENCE_LAYER,
)
from sentinel2data.cleaning.detect import reference_path
from sentinel2data.cleaning.packager import ZoneFolder, zone_cleaning_work
from sentinel2data.cleaning.zone_check import check_zone_folder
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_build_zones import version_gpkg, zone_dir
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_migrate_zones import (
    TRAIN_DIR,
    new_gpkg,
    run_migrate,
    set_version,
    write_migrate_config,
)
from tests.sentinel2data.test_review import assert_same_rows, read
from tests.sentinel2data.test_review_service import ask, refused


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def overture_zone(overture_version):
    return gpkg(overture_version, label_base="overture")


def reference_roads(zone_gpkg):
    return pyogrio.read_dataframe(
        reference_path(zone_gpkg), layer=REFERENCE_LAYER, fid_as_index=True
    )


def first_fid_of_class(roads, road_class: str) -> int:
    matches = roads.index[roads["road_class"] == road_class]
    assert len(matches), f"no reference road with class {road_class!r}"
    return int(matches[0])


def read_copies(zone_gpkg) -> pd.DataFrame:
    return pyogrio.read_dataframe(
        zone_gpkg, layer=REFERENCE_COPIES_LAYER, read_geometry=False
    )


def test_copy_reference_in_cdngi_zone_maps_classes_leaves_existing_rows_and_logs(zone):
    ref = reference_roads(zone)
    motorway = first_fid_of_class(ref, "motorway")
    residential = first_fid_of_class(ref, "residential")
    tertiary = first_fid_of_class(ref, "tertiary")

    before_labels = read(zone, "labels")
    before_flags = read(zone, "flags")
    before_item = ask(zone, "state")["state"]["item"]

    first = ask(zone, "copy_reference", reference_fids=[motorway], annotator="Thandi")
    (fid_large,) = first["copied"]
    assert first["state"]["item"] == before_item

    batch = ask(
        zone,
        "copy_reference",
        reference_fids=[residential, tertiary],
        annotator="Thandi",
    )
    fid_small, fid_medium = batch["copied"]
    assert batch["state"]["item"] == before_item

    after_labels = read(zone, "labels")
    assert_same_rows(after_labels.loc[before_labels.index], before_labels)
    assert_same_rows(read(zone, "flags"), before_flags)

    expected = [
        (fid_large, motorway, "Main Road", "large", 8.0),
        (fid_small, residential, "Street", "small", 4.0),
        (fid_medium, tertiary, "Other Road", "medium", 5.0),
    ]
    for label_fid, ref_fid, road_class, scale_class, buf in expected:
        row = after_labels.loc[label_fid]
        assert pd.isna(row["raw_id"])
        assert row["status"] == "added"
        assert row["reason"] == "additional_reference_road"
        assert row["annotator"] == "Thandi"
        assert row["data_source"] == "overture"
        assert row["road_class"] == road_class
        assert row["scale_class"] == scale_class
        assert row["buffer"] == buf
        assert pd.isna(row["surface"])
        assert row.geometry.equals_exact(ref.loc[ref_fid].geometry, 0)

    log = read_copies(zone)
    assert list(zip(log["label_fid"], log["reference_fid"], log["annotator"])) == [
        (fid_large, motorway, "Thandi"),
        (fid_small, residential, "Thandi"),
        (fid_medium, tertiary, "Thandi"),
    ]


def test_copy_reference_in_overture_zone_maps_cdngi_classes_and_records_cdngi_source(
    overture_zone,
):
    ref = reference_roads(overture_zone)
    freeway = first_fid_of_class(ref, "National Freeway")
    street = first_fid_of_class(ref, "Street")
    secondary = first_fid_of_class(ref, "Secondary Road")

    before_labels = read(overture_zone, "labels")

    answer = ask(
        overture_zone,
        "copy_reference",
        reference_fids=[freeway, street, secondary],
        annotator="Thandi",
    )
    fid_large, fid_small, fid_medium = answer["copied"]

    after_labels = read(overture_zone, "labels")
    assert_same_rows(after_labels.loc[before_labels.index], before_labels)

    expected = [
        (fid_large, freeway, "primary", "large", 8.0),
        (fid_small, street, "residential", "small", 4.0),
        (fid_medium, secondary, "unclassified", "medium", 5.0),
    ]
    for label_fid, ref_fid, road_class, scale_class, buf in expected:
        row = after_labels.loc[label_fid]
        assert pd.isna(row["raw_id"])
        assert row["status"] == "added"
        assert row["reason"] == "additional_reference_road"
        assert row["annotator"] == "Thandi"
        assert row["data_source"] == "cdngi"
        assert row["road_class"] == road_class
        assert row["scale_class"] == scale_class
        assert row["buffer"] == buf
        assert pd.isna(row["surface"])
        assert row.geometry.equals_exact(ref.loc[ref_fid].geometry, 0)

    log = read_copies(overture_zone)
    assert list(zip(log["label_fid"], log["reference_fid"], log["annotator"])) == [
        (fid_large, freeway, "Thandi"),
        (fid_small, street, "Thandi"),
        (fid_medium, secondary, "Thandi"),
    ]


def test_copy_reference_refuses_repeat_without_writing_anything(zone):
    ref = reference_roads(zone)
    first_fid, second_fid = int(ref.index[0]), int(ref.index[1])

    ask(zone, "copy_reference", reference_fids=[first_fid], annotator="Thandi")
    before_log = read_copies(zone)

    repeat = refused(
        zone, "copy_reference", reference_fids=[first_fid], annotator="Thandi"
    )
    assert repeat["error_type"] == "ReferenceAlreadyCopied"
    assert read_copies(zone).equals(before_log)

    mixed = refused(
        zone,
        "copy_reference",
        reference_fids=[second_fid, first_fid],
        annotator="Thandi",
    )
    assert mixed["error_type"] == "ReferenceAlreadyCopied"
    assert read_copies(zone).equals(before_log)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reference_fids": [], "annotator": "Thandi"},
        {"reference_fids": [999999], "annotator": "Thandi"},
        {"reference_fids": [1, 1], "annotator": "Thandi"},
        {"reference_fids": [1], "annotator": "   "},
    ],
)
def test_copy_reference_refuses_bad_requests_without_writing(zone, kwargs):
    answer = refused(zone, "copy_reference", **kwargs)
    assert answer["error_type"] == "ValueError"
    assert "unknown op" not in answer["error"]


def test_copy_reference_refuses_package_without_label_base(zone):
    ref_fid = int(reference_roads(zone).index[0])
    with closing(sqlite3.connect(zone)) as con, con:
        con.execute("ALTER TABLE package_metadata DROP COLUMN label_base")

    response = refused(
        zone, "copy_reference", reference_fids=[ref_fid], annotator="Thandi"
    )

    assert response["error_type"] == "ValueError"
    assert "label_base" in response["error"]


def test_copied_reference_roads_count_as_work_pass_check_zones_and_migrate_cleanly(
    shared_synthetic_zone, baseline, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = old / TRAIN_DIR
    shutil.copytree(zone_dir(packaged, TRAIN_ZONE), folder)

    cdngi_gpkg = version_gpkg(folder, "cdngi")
    overture_gpkg = version_gpkg(folder, "overture")

    cdngi_ref = reference_roads(cdngi_gpkg)
    overture_ref = reference_roads(overture_gpkg)
    cdngi_ref_fid = first_fid_of_class(cdngi_ref, "motorway")
    overture_ref_fid = first_fid_of_class(overture_ref, "National Freeway")

    (cdngi_label_fid,) = ask(
        cdngi_gpkg,
        "copy_reference",
        reference_fids=[cdngi_ref_fid],
        annotator="Thandi",
    )["copied"]
    (overture_label_fid,) = ask(
        overture_gpkg,
        "copy_reference",
        reference_fids=[overture_ref_fid],
        annotator="Thandi",
    )["copied"]

    assert "1 copied reference road(s)" in zone_cleaning_work(cdngi_gpkg)
    assert "1 copied reference road(s)" in zone_cleaning_work(overture_gpkg)
    assert check_zone_folder(ZoneFolder(folder, folder.name)) == []

    config_path = write_migrate_config(
        tmp_path / "detectors.yaml", shared_synthetic_zone
    )
    out = tmp_path / "migrated"
    result = run_migrate(shared_synthetic_zone, baseline, config_path, old, out)
    assert "warning:" not in result.output

    migrated_folder = out / TRAIN_DIR
    assert check_zone_folder(ZoneFolder(migrated_folder, migrated_folder.name)) == []

    for label_base, label_fid, ref_fid, ref, road_class, source in (
        ("cdngi", cdngi_label_fid, cdngi_ref_fid, cdngi_ref, "Main Road", "overture"),
        (
            "overture",
            overture_label_fid,
            overture_ref_fid,
            overture_ref,
            "primary",
            "cdngi",
        ),
    ):
        migrated = new_gpkg(migrated_folder, label_base)
        labels = read(migrated, "labels")
        row = labels.loc[label_fid]
        assert (row["status"], row["reason"], row["annotator"], row["data_source"]) == (
            "added",
            "additional_reference_road",
            "Thandi",
            source,
        )
        assert row["road_class"] == road_class
        assert row.geometry.equals_exact(ref.loc[ref_fid].geometry, 0)

        log = read_copies(migrated)
        assert list(zip(log["label_fid"], log["reference_fid"], log["annotator"])) == [
            (label_fid, ref_fid, "Thandi")
        ]
        repeat = refused(
            migrated, "copy_reference", reference_fids=[ref_fid], annotator="Thandi"
        )
        assert repeat["error_type"] == "ReferenceAlreadyCopied"


def all_classes_roads(zone_gpkg):
    return pyogrio.read_dataframe(
        reference_path(zone_gpkg), layer=REFERENCE_ALL_LAYER, fid_as_index=True
    )


def test_copy_reference_copies_an_excluded_class_road_from_the_all_classes_layer(
    overture_zone,
):
    track = first_fid_of_class(all_classes_roads(overture_zone), "Track")

    answer = ask(
        overture_zone,
        "copy_reference",
        reference_fids=[track],
        layer=REFERENCE_ALL_LAYER,
        annotator="Thandi",
    )

    (label_fid,) = answer["copied"]
    row = read(overture_zone, "labels").loc[label_fid]
    # Track is not in the CDNGI-to-Overture class map, so it takes the default.
    assert (row["status"], row["reason"], row["annotator"], row["data_source"]) == (
        "added",
        "additional_reference_road",
        "Thandi",
        "cdngi",
    )
    assert (row["road_class"], row["scale_class"], row["buffer"]) == (
        "unclassified",
        "medium",
        5.0,
    )
    track_line = all_classes_roads(overture_zone).loc[track].geometry
    assert row.geometry.equals_exact(track_line, 0)
    log = read_copies(overture_zone)
    assert list(
        zip(log["label_fid"], log["reference_layer"], log["reference_fid"])
    ) == [(label_fid, REFERENCE_ALL_LAYER, track)]


def test_a_copy_from_one_reference_layer_does_not_block_the_same_fid_in_the_other(
    zone,
):
    fid = int(reference_roads(zone).index[0])
    ask(zone, "copy_reference", reference_fids=[fid], annotator="Thandi")

    other = ask(
        zone,
        "copy_reference",
        reference_fids=[fid],
        layer=REFERENCE_ALL_LAYER,
        annotator="Thandi",
    )
    assert len(other["copied"]) == 1

    repeat = refused(
        zone,
        "copy_reference",
        reference_fids=[fid],
        layer=REFERENCE_ALL_LAYER,
        annotator="Thandi",
    )
    assert repeat["error_type"] == "ReferenceAlreadyCopied"
    log = read_copies(zone)
    assert list(zip(log["reference_layer"], log["reference_fid"])) == [
        (REFERENCE_LAYER, fid),
        (REFERENCE_ALL_LAYER, fid),
    ]


def test_copy_reference_refuses_a_layer_that_is_not_a_reference_layer(zone):
    before = read(zone, "labels")
    answer = refused(
        zone, "copy_reference", reference_fids=[1], layer="labels", annotator="Thandi"
    )
    assert answer["error_type"] == "ValueError"
    assert_same_rows(read(zone, "labels"), before)


def test_a_v4_packages_copies_come_out_as_copies_from_the_reference_roads(
    shared_synthetic_zone, baseline, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = old / TRAIN_DIR
    shutil.copytree(zone_dir(packaged, TRAIN_ZONE), folder)
    cdngi_gpkg = version_gpkg(folder, "cdngi")
    ref_fid = first_fid_of_class(reference_roads(cdngi_gpkg), "motorway")
    (label_fid,) = ask(
        cdngi_gpkg, "copy_reference", reference_fids=[ref_fid], annotator="Thandi"
    )["copied"]
    # A v4 package's log has no reference_layer: it only copied from reference_roads.
    with closing(sqlite3.connect(cdngi_gpkg)) as con, con:
        con.execute(
            f'ALTER TABLE "{REFERENCE_COPIES_LAYER}" DROP COLUMN reference_layer'
        )
    for label_base in ("cdngi", "overture"):
        set_version(version_gpkg(folder, label_base), 4)

    config = write_migrate_config(tmp_path / "detectors.yaml", shared_synthetic_zone)
    out = tmp_path / "migrated"
    run_migrate(shared_synthetic_zone, baseline, config, old, out)

    log = read_copies(new_gpkg(out / TRAIN_DIR))
    assert list(
        zip(
            log["label_fid"],
            log["reference_layer"],
            log["reference_fid"],
            log["annotator"],
        )
    ) == [(label_fid, REFERENCE_LAYER, ref_fid, "Thandi")]
