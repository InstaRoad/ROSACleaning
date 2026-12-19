"""Review service tests for Replace area (B): a box of label roads set to
``deleted`` and the Reference roads touching it copied in, both with reason
``replaced``, on the packaged synthetic train zone.

In the train zone every label road has a Reference roads copy on the same
line, so a box over a road deletes the label row and adds its reference
road."""

import shutil

import pandas as pd
import pytest
import shapely

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import REFERENCE_LAYER
from sentinel2data.cleaning.packager import ZoneFolder, zone_cleaning_work
from sentinel2data.cleaning.zone_check import check_zone_folder
from tests.sentinel2data.synthetic_zone import RESOLUTION, TRAIN_ORIGIN, TRAIN_ZONE
from tests.sentinel2data.test_build_zones import version_gpkg, zone_dir
from tests.sentinel2data.test_copy_reference import (
    all_classes_roads,
    first_fid_of_class,
    read_copies,
    reference_roads,
)
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_migrate_zones import (
    TRAIN_DIR,
    new_gpkg,
    run_migrate,
    write_migrate_config,
)
from tests.sentinel2data.test_review import assert_same_rows, flag_of_type, read
from tests.sentinel2data.test_review_service import ask, refused, reviewed


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def overture_zone(overture_version):
    return gpkg(overture_version, label_base="overture")


def box_px(c0, r0, c1, r1) -> list[float]:
    """A box from train-zone pixel corners (col, row), as ``[minx, miny,
    maxx, maxy]`` in zone CRS metres."""
    x0, y0 = TRAIN_ORIGIN
    return [
        x0 + c0 * RESOLUTION,
        y0 - r1 * RESOLUTION,
        x0 + c1 * RESOLUTION,
        y0 - r0 * RESOLUTION,
    ]


def area(box) -> shapely.Polygon:
    minx, miny, maxx, maxy = box
    return shapely.box(minx, miny, maxx, maxy)


# Around the one road at col 120, rows 0-50, and nothing else.
SECONDARY_ROAD_BOX = box_px(115, 20, 125, 25)
# Across the two near-duplicate streets at rows 30 and 30.1, cols 140-240.
DUPLICATE_STREETS_BOX = box_px(185, 28, 195, 32)
# Inside r1_c1, a tile with no roads.
EMPTY_BOX = box_px(150, 150, 160, 160)


def label_of_class(zone_gpkg, road_class) -> int:
    labels = read(zone_gpkg, "labels")
    return first_fid_of_class(labels, road_class)


def flag_state(zone_gpkg, fid) -> tuple:
    """Flag ``fid``'s reviewed, annotator, fix applied and rejected."""
    item = next(i for i in review.build_queue(zone_gpkg) if i.fid == fid)
    return (*reviewed(zone_gpkg, fid), item.fix_applied, item.rejected)


def assert_others_unchanged(before, after, changed):
    """Every labels row of ``before`` but ``changed`` is as it was."""
    keep = before.index.difference(changed)
    assert_same_rows(after.loc[keep], before.loc[keep])


def test_a_box_replaces_the_label_road_it_touches_with_its_reference_road(zone):
    secondary = label_of_class(zone, "Secondary Road")
    tertiary = first_fid_of_class(reference_roads(zone), "tertiary")
    before_labels = read(zone, "labels")
    before_flags = read(zone, "flags")

    answer = ask(zone, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi")

    assert answer["deleted"] == [secondary]
    assert answer["skipped"] == []
    (added,) = answer["added"]
    labels = read(zone, "labels")
    gone = labels.loc[secondary]
    assert (gone["status"], gone["reason"], gone["annotator"]) == (
        "deleted",
        "replaced",
        "Thandi",
    )
    assert gone.geometry.equals_exact(before_labels.loc[secondary].geometry, 0)
    new = labels.loc[added]
    assert pd.isna(new["raw_id"])
    assert (new["status"], new["reason"], new["annotator"]) == (
        "added",
        "replaced",
        "Thandi",
    )
    assert (new["data_source"], new["road_class"], new["scale_class"]) == (
        "overture",
        "Other Road",
        "medium",
    )
    assert new["buffer"] == 5.0
    assert new.geometry.equals_exact(reference_roads(zone).loc[tertiary].geometry, 0)
    assert not new.geometry.has_z

    assert_others_unchanged(before_labels, labels, [secondary, added])
    assert_same_rows(read(zone, "flags"), before_flags)
    log = read_copies(zone)
    assert list(
        zip(
            log["label_fid"],
            log["reference_layer"],
            log["reference_fid"],
            log["annotator"],
        )
    ) == [(added, REFERENCE_LAYER, tertiary, "Thandi")]


def test_a_box_in_an_overture_version_copies_cdngi_roads_with_mapped_classes(
    overture_zone,
):
    tertiary = label_of_class(overture_zone, "tertiary")
    secondary = first_fid_of_class(reference_roads(overture_zone), "Secondary Road")

    answer = ask(
        overture_zone, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi"
    )

    assert answer["deleted"] == [tertiary]
    (added,) = answer["added"]
    labels = read(overture_zone, "labels")
    assert (labels.loc[tertiary, "status"], labels.loc[tertiary, "reason"]) == (
        "deleted",
        "replaced",
    )
    new = labels.loc[added]
    assert (new["status"], new["reason"], new["data_source"]) == (
        "added",
        "replaced",
        "cdngi",
    )
    assert (new["road_class"], new["scale_class"], new["buffer"]) == (
        "unclassified",
        "medium",
        5.0,
    )
    log = read_copies(overture_zone)
    assert list(zip(log["label_fid"], log["reference_fid"])) == [(added, secondary)]


def test_a_box_deletes_modified_rows_leaves_added_rows_and_skips_copied_roads(zone):
    labels = read(zone, "labels")
    streets = labels.index[
        (
            (labels["road_class"] == "Street")
            & labels.geometry.intersects(area(DUPLICATE_STREETS_BOX))
        ).to_numpy()
    ].tolist()
    assert len(streets) == 2
    ask(zone, "reclassify", fids=[streets[0]], scale="large", annotator="Sipho")
    refs = reference_roads(zone)
    on_box = refs.index[refs.geometry.intersects(area(DUPLICATE_STREETS_BOX))].tolist()
    assert len(on_box) == 2
    (copy,) = ask(
        zone, "copy_reference", reference_fids=[on_box[0]], annotator="Sipho"
    )["copied"]
    before = read(zone, "labels")

    answer = ask(zone, "replace_area", box=DUPLICATE_STREETS_BOX, annotator="Thandi")

    assert sorted(answer["deleted"]) == streets
    assert answer["skipped"] == [on_box[0]]
    (added,) = answer["added"]
    after = read(zone, "labels")
    assert set(after.loc[streets, "status"]) == {"deleted"}
    assert set(after.loc[streets, "reason"]) == {"replaced"}
    assert_same_rows(after.loc[[copy]], before.loc[[copy]])
    log = read_copies(zone)
    assert list(zip(log["label_fid"], log["reference_fid"])) == [
        (copy, on_box[0]),
        (added, on_box[1]),
    ]


def test_a_box_leaves_deleted_and_proposed_rows_alone(zone):
    stub = flag_of_type(zone, "stub")
    (stubbed,) = ask(zone, "apply_fix", fid=stub.fid, annotator="Sipho")["deleted"]
    labels = read(zone, "labels")
    proposed = labels.index[(labels["status"] == "proposed").to_numpy()].tolist()
    # The stub's row at col 60, rows 80-82.5, and the row it ends on at row 80.
    stub_box = box_px(58, 79, 62, 84)
    # The gap proposal at cols 60-62, row 30, and the rows either side of it.
    gap_box = box_px(59, 28, 63, 32)
    before = read(zone, "labels")

    first = ask(zone, "replace_area", box=stub_box, annotator="Thandi")
    second = ask(zone, "replace_area", box=gap_box, annotator="Thandi")

    after = read(zone, "labels")
    deleted = first["deleted"] + second["deleted"]
    assert stubbed not in deleted
    assert not set(proposed) & set(deleted)
    assert_same_rows(after.loc[[stubbed, *proposed]], before.loc[[stubbed, *proposed]])
    assert len(first["deleted"]) == 1
    assert len(second["deleted"]) == 2


def test_a_row_an_applied_fix_touched_is_replaced_and_the_flag_is_unchanged(zone):
    # The gap at col 60-62, row 30, whose fix adds the one road that joins
    # the rows either side of it.
    gap = next(
        i.fid
        for i in review.build_queue(zone)
        if i.type == "gap"
        and abs(i.location[1] - (TRAIN_ORIGIN[1] - 30 * RESOLUTION)) < 1
    )
    ask(zone, "apply_fix", fid=gap, annotator="Sipho")
    flag_before = flag_state(zone, gap)
    labels = read(zone, "labels")
    (gap_row,) = labels.index[(labels["status"] == "added").to_numpy()].tolist()
    joined = labels.index[
        (
            (labels["status"] == "kept")
            & labels.geometry.touches(labels.loc[gap_row].geometry)
        ).to_numpy()
    ].tolist()
    assert joined
    line = labels.loc[joined[0]].geometry
    x, y = line.interpolate(0.5, normalized=True).coords[0]
    box = [x - 5, y - 5, x + 5, y + 5]

    answer = ask(zone, "replace_area", box=box, annotator="Thandi")

    assert answer["deleted"] == [joined[0]]
    assert read(zone, "labels").loc[joined[0], "status"] == "deleted"
    assert flag_state(zone, gap) == flag_before
    assert_same_rows(read(zone, "labels").loc[[gap_row]], labels.loc[[gap_row]])


def test_a_box_that_matches_nothing_is_refused_and_writes_nothing(zone):
    answer = refused(zone, "replace_area", box=EMPTY_BOX, annotator="Thandi")

    assert answer["error_type"] == "NothingToReplace"
    assert read_copies(zone).empty


def test_a_box_never_takes_roads_from_reference_roads_all_classes(overture_zone):
    track = all_classes_roads(overture_zone).loc[
        first_fid_of_class(all_classes_roads(overture_zone), "Track")
    ]
    x, y = track.geometry.interpolate(0.5, normalized=True).coords[0]

    answer = refused(
        overture_zone,
        "replace_area",
        box=[x - 5, y - 5, x + 5, y + 5],
        annotator="Thandi",
    )

    assert answer["error_type"] == "NothingToReplace"


def test_a_box_whose_roads_are_all_copied_already_is_refused_and_names_them(zone):
    ask(zone, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi")
    before = read_copies(zone)

    answer = refused(zone, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi")

    assert answer["error_type"] == "NothingToReplace"
    assert "already copied" in answer["error"]
    assert read_copies(zone).equals(before)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"box": [0, 0, 10], "annotator": "Thandi"},
        {"box": [10, 0, 0, 10], "annotator": "Thandi"},
        {"box": [0, 0, 0, 0], "annotator": "Thandi"},
        {"box": [0, 0, "x", 10], "annotator": "Thandi"},
        {"box": SECONDARY_ROAD_BOX, "annotator": "  "},
    ],
)
def test_a_bad_replace_request_is_refused(zone, kwargs):
    answer = refused(zone, "replace_area", **kwargs)
    assert answer["error_type"] == "ValueError"


def test_copy_this_road_keeps_its_reason_and_refuses_a_road_a_box_copied(zone):
    tertiary = first_fid_of_class(reference_roads(zone), "tertiary")
    ask(zone, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi")

    repeat = refused(
        zone, "copy_reference", reference_fids=[tertiary], annotator="Thandi"
    )
    assert repeat["error_type"] == "ReferenceAlreadyCopied"

    other = first_fid_of_class(reference_roads(zone), "motorway")
    (copied,) = ask(zone, "copy_reference", reference_fids=[other], annotator="Thandi")[
        "copied"
    ]
    assert read(zone, "labels").loc[copied, "reason"] == "additional_reference_road"


def test_replaced_rows_count_as_work_pass_check_zones_and_migrate(
    shared_synthetic_zone, baseline, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = old / TRAIN_DIR
    shutil.copytree(zone_dir(packaged, TRAIN_ZONE), folder)
    cdngi_gpkg = version_gpkg(folder, "cdngi")
    tertiary = first_fid_of_class(reference_roads(cdngi_gpkg), "tertiary")
    answer = ask(cdngi_gpkg, "replace_area", box=SECONDARY_ROAD_BOX, annotator="Thandi")
    (deleted,), (added,) = answer["deleted"], answer["added"]

    assert "1 copied reference road(s)" in zone_cleaning_work(cdngi_gpkg)
    assert check_zone_folder(ZoneFolder(folder, folder.name)) == []

    config = write_migrate_config(tmp_path / "detectors.yaml", shared_synthetic_zone)
    out = tmp_path / "migrated"
    result = run_migrate(shared_synthetic_zone, baseline, config, old, out)
    assert "warning:" not in result.output

    migrated = new_gpkg(out / TRAIN_DIR)
    labels = read(migrated, "labels")
    assert (labels.loc[added, "status"], labels.loc[added, "reason"]) == (
        "added",
        "replaced",
    )
    replaced = labels[
        (labels["status"] == "deleted") & (labels["reason"] == "replaced")
    ]
    assert len(replaced) == 1
    assert replaced.geometry.iloc[0].equals_exact(
        read(cdngi_gpkg, "labels").loc[deleted].geometry, 0
    )
    log = read_copies(migrated)
    assert list(zip(log["label_fid"], log["reference_fid"], log["annotator"])) == [
        (added, tertiary, "Thandi")
    ]
    repeat = refused(
        migrated, "copy_reference", reference_fids=[tertiary], annotator="Thandi"
    )
    assert repeat["error_type"] == "ReferenceAlreadyCopied"
