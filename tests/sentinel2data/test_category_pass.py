"""The category pass through the review service: reclassifying label rows to
the road label base's large, medium or small class, and "Categories done", on
the train zone's CDNGI version after ``detect`` and on its Overture version.
In a fresh package, labels fid n is the single kept row of raw_id n."""

import shutil
import sqlite3
from contextlib import closing

import pyogrio
import pytest

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.packager import ZoneFolder, zone_cleaning_work
from sentinel2data.cleaning.zone_check import check_zone_folder
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_build_zones import version_gpkg, zone_dir
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_migrate_zones import (
    TRAIN_DIR,
    new_gpkg,
    run_migrate,
    to_v4,
    write_migrate_config,
)
from tests.sentinel2data.test_review import read
from tests.sentinel2data.test_review_service import ask, refused


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def overture_zone(overture_version):
    return gpkg(overture_version, label_base="overture")


def update(zone, sql, *params):
    with closing(sqlite3.connect(zone)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute(sql, params)


def label(zone, fid) -> dict:
    row = read(zone, "labels").loc[fid]
    return {
        k: (None if row[k] is None or row[k] != row[k] else row[k])
        for k in (
            "status",
            "reason",
            "annotator",
            "road_class",
            "scale_class",
            "buffer",
        )
    }


def kept_fid_not_of_class(zone, road_class) -> int:
    labels = read(zone, "labels")
    rows = labels.index[
        (labels["status"] == "kept") & (labels["road_class"] != road_class)
    ]
    return int(rows[0])


def test_a_kept_road_reclassified_becomes_modified_reclassified_with_the_new_class(
    zone,
):
    fid = kept_fid_not_of_class(zone, "Main Road")
    raw_before = read(zone, "raw_labels")

    answer = ask(zone, "reclassify", fids=[fid], scale="large", annotator="Thandi")

    assert answer["reclassified"] == [fid]
    assert label(zone, fid) == {
        "status": "modified",
        "reason": "reclassified",
        "annotator": "Thandi",
        "road_class": "Main Road",
        "scale_class": "large",
        "buffer": 8.0,
    }
    # The raw labels keep the source's class, for the baseline comparison.
    assert read(zone, "raw_labels").equals(raw_before)


@pytest.mark.parametrize(
    ("scale", "expected"),
    [
        ("large", ("primary", 8.0)),
        ("medium", ("unclassified", 5.0)),
        ("small", ("residential", 4.0)),
    ],
)
def test_an_overture_version_reclassifies_to_its_own_classes(
    overture_zone, scale, expected
):
    labels = read(overture_zone, "labels")
    fid = int(labels.index[labels["road_class"] != expected[0]][0])

    ask(overture_zone, "reclassify", fids=[fid], scale=scale, annotator="Thandi")

    row = label(overture_zone, fid)
    assert (row["road_class"], row["scale_class"], row["buffer"]) == (
        expected[0],
        scale,
        expected[1],
    )


def test_an_added_road_stays_added_with_its_reason(zone):
    fid = kept_fid_not_of_class(zone, "Street")
    update(
        zone,
        "UPDATE labels SET status = 'added', reason = 'gap', raw_id = NULL WHERE fid = ?",
        fid,
    )

    ask(zone, "reclassify", fids=[fid], scale="small", annotator="Thandi")

    assert label(zone, fid) | {"buffer": None} == {
        "status": "added",
        "reason": "gap",
        "annotator": "Thandi",
        "road_class": "Street",
        "scale_class": "small",
        "buffer": None,
    }


@pytest.mark.parametrize(
    ("reason", "expected"), [("moved", "moved"), (None, "reclassified")]
)
def test_a_modified_road_keeps_its_reason_or_takes_reclassified_if_it_had_none(
    zone, reason, expected
):
    fid = kept_fid_not_of_class(zone, "Street")
    update(
        zone,
        "UPDATE labels SET status = 'modified', reason = ? WHERE fid = ?",
        reason,
        fid,
    )

    ask(zone, "reclassify", fids=[fid], scale="small", annotator="Thandi")

    row = label(zone, fid)
    assert (row["status"], row["reason"], row["road_class"]) == (
        "modified",
        expected,
        "Street",
    )


@pytest.mark.parametrize("status", ["proposed", "deleted"])
def test_a_road_that_is_not_a_road_now_is_refused_and_nothing_is_written(zone, status):
    other = kept_fid_not_of_class(zone, "Main Road")
    fid = next(f for f in read(zone, "labels").index if f != other)
    update(zone, "UPDATE labels SET status = ? WHERE fid = ?", status, int(fid))

    answer = refused(
        zone, "reclassify", fids=[other, int(fid)], scale="large", annotator="Thandi"
    )

    assert f"{fid}" in answer["error"] and status in answer["error"]


def test_an_unknown_scale_or_label_is_refused(zone):
    fid = kept_fid_not_of_class(zone, "Main Road")
    assert (
        "scale"
        in refused(zone, "reclassify", fids=[fid], scale="huge", annotator="Thandi")[
            "error"
        ]
    )
    assert (
        "999999"
        in refused(
            zone, "reclassify", fids=[999999], scale="large", annotator="Thandi"
        )["error"]
    )


def test_a_road_already_of_the_class_is_left_as_it_is(zone):
    labels = read(zone, "labels")
    fid = next(
        int(f) for f, c in zip(labels.index, labels["road_class"]) if c == "Street"
    )
    before = label(zone, fid)

    answer = ask(zone, "reclassify", fids=[fid], scale="small", annotator="Thandi")

    assert answer["reclassified"] == []
    assert label(zone, fid) == before
    assert answer["state"]["undo"] is None


def test_a_road_already_of_the_scale_is_left_as_it_is_whatever_its_class(zone):
    # A raw class of the large scale that is not the added large class.
    fid = kept_fid_not_of_class(zone, "Main Road")
    update(
        zone,
        "UPDATE labels SET road_class = 'National Road', scale_class = 'large' "
        "WHERE fid = ?",
        fid,
    )
    before = label(zone, fid)

    answer = ask(zone, "reclassify", fids=[fid], scale="large", annotator="Thandi")

    assert answer["reclassified"] == []
    assert label(zone, fid) == before


def test_categories_done_is_reported_in_progress_and_can_be_cleared(zone):
    assert ask(zone, "state")["state"]["progress"]["categories_done"] is False

    done = ask(zone, "set_categories_done", done=True, annotator="Thandi")

    assert done["state"]["progress"]["categories_done"] is True
    assert done["state"]["undo"] == "categories done"
    (row,) = read(zone, "category_pass").to_dict("records")
    assert (bool(row["done"]), row["annotator"]) == (True, "Thandi")
    assert row["changed_at"]

    cleared = ask(zone, "set_categories_done", done=False, annotator="Sipho")

    assert cleared["state"]["progress"]["categories_done"] is False
    assert cleared["state"]["undo"] == "categories not done"


def test_a_fresh_version_starts_with_categories_not_done(packaged):
    for label_base in ("cdngi", "overture"):
        rows = pyogrio.read_dataframe(
            version_gpkg(zone_dir(packaged), label_base), layer="category_pass"
        )
        assert rows[["done", "annotator", "changed_at"]].values.tolist() == [
            [False, None, None]
        ]


@pytest.fixture
def old_zone(packaged, tmp_path):
    """The train zone, whole, in a folder to migrate from."""
    folder = tmp_path / "old" / TRAIN_DIR
    shutil.copytree(zone_dir(packaged, TRAIN_ZONE), folder)
    return folder


def migrate(shared_synthetic_zone, baseline, old_zone, tmp_path):
    config = write_migrate_config(tmp_path / "detectors.yaml", shared_synthetic_zone)
    out = tmp_path / "migrated"
    result = run_migrate(
        shared_synthetic_zone, baseline, config, old_zone.parent.parent, out
    )
    assert result.exit_code == 0, result.output
    return out / TRAIN_DIR


def test_category_work_counts_as_cleaning_work_passes_check_zones_and_migrates(
    shared_synthetic_zone, baseline, old_zone, tmp_path
):
    cdngi = version_gpkg(old_zone, "cdngi")
    fid = kept_fid_not_of_class(cdngi, "Main Road")
    ask(cdngi, "reclassify", fids=[fid], scale="large", annotator="Thandi")
    ask(cdngi, "set_categories_done", done=True, annotator="Thandi")
    done_row = read(cdngi, "category_pass")

    assert "categories done" in zone_cleaning_work(cdngi)
    assert check_zone_folder(ZoneFolder(old_zone, old_zone.name)) == []

    migrated = migrate(shared_synthetic_zone, baseline, old_zone, tmp_path)

    assert check_zone_folder(ZoneFolder(migrated, migrated.name)) == []
    assert label(new_gpkg(migrated, "cdngi"), fid) == label(cdngi, fid)
    assert read(new_gpkg(migrated, "cdngi"), "category_pass").equals(done_row)
    # Each version keeps its own pass.
    assert (
        ask(new_gpkg(migrated, "overture"), "state")["state"]["progress"][
            "categories_done"
        ]
        is False
    )


def test_a_v4_package_migrates_with_categories_not_done_and_small_roads_first(
    shared_synthetic_zone, baseline, old_zone, tmp_path
):
    to_v4(old_zone)

    migrated = new_gpkg(
        migrate(shared_synthetic_zone, baseline, old_zone, tmp_path), "cdngi"
    )

    assert ask(migrated, "state")["state"]["progress"]["categories_done"] is False
    classes = pyogrio.read_dataframe(migrated, layer="added_road_classes")
    assert classes["road_class"].tolist() == ["Street", "Other Road", "Main Road"]
    reasons = pyogrio.read_dataframe(migrated, layer="label_reasons")
    assert (
        "reclassified"
        in reasons.loc[reasons["status"] == "modified", "reason"].tolist()
    )
