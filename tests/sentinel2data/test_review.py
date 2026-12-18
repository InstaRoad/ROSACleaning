"""End-to-end tests of the review core: ``detect`` on the packaged synthetic
zone, then the review core driven on the train zone GeoPackage, with every
assertion read back from the GeoPackage.

After ``detect`` with the labels-only detectors, the train zone has flags in
both of its kept tiles, r0_c0 and r0_c1.
"""

import shutil
import subprocess
import sys

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
import shapely
import yaml
from typer.testing import CliRunner

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import FLAG_FIELDS
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import TEST_ZONE, TRAIN_ZONE
from tests.sentinel2data.test_detect import (
    base_config,
    gpkg,
    raw_id_of,
    run_detect,
)


@pytest.fixture
def zone(zones):
    """The train zone GeoPackage after ``detect``."""
    run_detect(zones)
    return gpkg(zones)


def read(zone, layer):
    return gpd.read_file(zone, layer=layer, fid_as_index=True)


def assert_same_rows(a, b):
    """Same values, ignoring dtype: a column read back with one value set gets
    a string dtype, and its empty cells read as NaN, not None."""

    def values(frame):
        return frame.astype(object).where(frame.notna(), None)

    pd.testing.assert_frame_equal(values(a), values(b))


def test_the_current_item_is_the_first_one_not_done_and_its_extent_holds_it(zone):
    queue = review.build_queue(zone)
    first, second = queue[0], queue[1]
    assert review.current_item(zone) == first
    flag = read(zone, "flags").geometry.loc[first.fid]
    assert shapely.contains(
        shapely.box(*first.extent), shapely.buffer(flag, review.FLAG_MARGIN_M - 1)
    )

    review.set_reviewed(zone, first.fid, True, annotator="ann")
    assert review.current_item(zone) == second


def flag_of_type(zone, flag_type):
    (item,) = [
        i for i in review.build_queue(zone) if getattr(i, "type", None) == flag_type
    ]
    return item


# Area flag types whose Apply fix deletes the named rows lying inside the area,
# with the detector that places each.
AREA_DELETING = {
    "missing_reference_road": "reference",
    "invalid_car_reference_road": "invalid_car_reference_road",
}


def add_area_flag(zone, area, raw_ids, flag_type="missing_reference_road"):
    """Append a pending ``missing_reference_road`` flag, or another type of
    ``AREA_DELETING``, over ``area`` naming ``raw_ids``, the way its detector
    writes one. Returns its fid."""
    detector = AREA_DELETING[flag_type]
    flag = {name: None for name in FLAG_FIELDS}
    flag |= {
        "flag_key": (f"{detector}:{flag_type}:{','.join(map(str, raw_ids))}@test"),
        "type": flag_type,
        "detector": detector,
        "source": "reference",
        "raw_ids": ",".join(map(str, sorted(raw_ids))),
        "reviewed": False,
    }
    row = gpd.GeoDataFrame([flag], geometry=[area], crs=read(zone, "labels").crs)
    pyogrio.write_dataframe(row.astype(FLAG_FIELDS), zone, layer="flags", append=True)
    return int(read(zone, "flags").index.to_numpy().max())


def add_additional_reference_road_flag(zone, area):
    """Append a pending ``additional_reference_road`` flag over ``area``, the
    way the second-source detector writes one. Returns its fid."""
    flag = {name: None for name in FLAG_FIELDS}
    flag |= {
        "flag_key": "reference:additional_reference_road:@test",
        "type": "additional_reference_road",
        "detector": "reference",
        "source": "reference",
        "reviewed": False,
    }
    row = gpd.GeoDataFrame([flag], geometry=[area], crs=read(zone, "labels").crs)
    pyogrio.write_dataframe(row.astype(FLAG_FIELDS), zone, layer="flags", append=True)
    return int(read(zone, "flags").index.to_numpy().max())


def split_dead_end(zones, shared_synthetic_zone):
    """The two rows of the 720 m dead-end Street: (long row, 20 m last row),
    each with its raw_id."""
    long, last = sorted(
        shared_synthetic_zone.cases["split_dead_end"].geometries,
        key=lambda g: -g.length,
    )
    return (long, raw_id_of(zones, long)), (last, raw_id_of(zones, last))


def missing_road_area(*lines):
    """The area the second-source detector puts over ``lines``: their bounding
    box grown by the 15 m match tolerance."""
    return shapely.box(*shapely.union_all(lines).buffer(15.0).bounds)


def test_progress_counts_reviewed_chips_and_flags(zone):
    flags = review.build_queue(zone)
    chips = review.chips(zone)
    assert len(flags) >= 3
    assert len(chips) == 32
    start = review.progress(zone)
    assert (start.flags_reviewed, start.flags_total) == (0, len(flags))
    assert (start.chips_reviewed, start.chips_total) == (0, 32)
    assert (start.done, start.total, start.remaining) == (0, 32, 32)

    empty_chip = next(c for c in chips if not any(f.chip_fid == c.fid for f in flags))
    review.apply_fix(zone, flags[0].fid, annotator="Thandi")
    review.set_reviewed(zone, flags[1].fid, True, annotator="Thandi")
    result = review.set_chip_reviewed(zone, empty_chip.fid, True, annotator="Thandi")

    assert result == review.ChipReview(
        chip_fid=empty_chip.fid,
        chip=empty_chip.chip,
        reviewed=True,
        flags_reviewed=0,
        proposals_rejected=0,
    )
    now = review.progress(zone)
    assert (now.flags_reviewed, now.chips_reviewed) == (2, 1)
    assert (now.done, now.total, now.remaining) == (1, 32, 31)


def test_a_copy_of_the_geopackage_shows_the_same_review(zone, tmp_path):
    """Nothing is kept in memory only: a copy of the file, opened fresh, has
    the same queue and chip position."""
    queue = review.build_queue(zone)
    chips = review.chips(zone)
    review.set_reviewed(zone, queue[0].fid, True, annotator="Thandi")
    review.go_to_chip(zone, chips[5].fid)
    review.set_chip_reviewed(zone, chips[5].fid, True, annotator="Thandi")

    copy = shutil.copy(zone, tmp_path / "copy.gpkg")
    assert review.build_queue(copy) == review.build_queue(zone)
    assert review.chips(copy) == review.chips(zone)
    assert review.current_item(copy) == review.current_item(zone)
    assert review.current_chip(copy) == review.current_chip(zone)
    assert review.progress(copy) == review.progress(zone)


def test_the_review_core_imports_nothing_from_qgis():
    code = (
        "import sys, sentinel2data.cleaning.review\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('qgis', 'PyQt5', 'PyQt6'))\n"
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_the_progress_command_prints_each_zones_progress(zones):
    run_detect(zones)
    zone = gpkg(zones)
    queue = review.build_queue(zone)
    empty_chip = next(
        c for c in review.chips(zone) if not any(f.chip_fid == c.fid for f in queue)
    )
    review.apply_fix(zone, queue[0].fid, annotator="Thandi")
    review.set_chip_reviewed(zone, empty_chip.fid, True, annotator="Thandi")
    n_flags = len(queue)

    def printed():
        result = CliRunner().invoke(
            app, ["progress", "--zones-dir", str(zones), "--zone", TRAIN_ZONE]
        )
        assert result.exit_code == 0, result.output
        return result.output.splitlines()

    expected = (
        f"B/Train/{TRAIN_ZONE}/cdngi: 1/32 chips reviewed, 31 remaining "
        f"(flags 1/{n_flags} reviewed), categories not done"
    )
    assert printed() == [expected]
    review.set_categories_done(zone, True, annotator="Thandi")
    assert printed() == [expected.replace("categories not done", "categories done")]


def detect_with_stub_hidden(zones):
    config = base_config()
    config["stub"]["hidden"] = True
    path = zones.parent / "stub-hidden.yaml"
    path.write_text(yaml.safe_dump(config))
    run_detect(zones, "--detector-config", str(path))
    return gpkg(zones)


def test_a_hidden_detectors_flags_leave_the_queue_and_progress_only(zones):
    zone = detect_with_stub_hidden(zones)

    flags = read(zone, "flags")
    stubs = set(flags.index[flags["detector"] == "stub"])
    assert stubs  # still in the GeoPackage
    queue = review.build_queue(zone)
    assert not stubs & {i.fid for i in queue}
    assert len(queue) == len(flags) - len(stubs)
    assert review.progress(zone).flags_total == len(flags) - len(stubs)
    assert review.build_queue(zone, review.QueueFilter(flag_type="stub")) == []


def test_showing_a_detector_again_brings_its_flags_back(zones):
    zone = detect_with_stub_hidden(zones)
    run_detect(zones)
    assert review.progress(zone).flags_total == len(read(zone, "flags"))


def test_staying_on_a_reviewed_item_keeps_it_current_unless_it_left_the_queue(zone):
    queue = review.build_queue(zone)
    review.set_reviewed(zone, queue[2].fid, True, annotator="Thandi")
    stayed = review.stay_on(zone, review.FLAGS_LAYER, queue[2].fid)
    assert (stayed.fid, stayed.reviewed) == (queue[2].fid, True)
    assert review.current_item(zone) == stayed
    # A flag the filter leaves out clears the position: the first not done.
    not_stub = next(i for i in queue if i.type != "stub")
    stubs = review.QueueFilter(flag_type="stub")
    assert review.stay_on(zone, review.FLAGS_LAYER, not_stub.fid, stubs) is None
    assert review.current_item(zone) == queue[0]


def test_progress_reports_every_copy_of_a_shared_zone_under_any_folder(tree):
    def zones_in(output):
        return sorted(line.split(":")[0] for line in output.splitlines())

    result = CliRunner().invoke(
        app, ["progress", "--zones-dir", str(tree), "--zone", TEST_ZONE]
    )
    assert result.exit_code == 0, result.output
    assert zones_in(result.output) == [f"{code}/Shared/{TEST_ZONE}/cdngi" for code in "ABC"]

    result = CliRunner().invoke(
        app, ["progress", "--zones-dir", str(tree / "C" / "Shared")]
    )
    assert result.exit_code == 0, result.output
    assert zones_in(result.output) == [f"{TEST_ZONE}/cdngi"]
