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


def tile_of(tiles, point):
    """(row, col) of the tile holding ``point``, the northernmost-westernmost
    one when it lies on a shared edge."""
    hits = tiles[tiles.geometry.intersects(point)]
    return min(zip(hits["row"], hits["col"]))


def test_the_queue_lists_flags_then_kept_tiles_each_in_spatial_order(zone):
    queue = review.build_queue(zone)

    flags, tiles = read(zone, "flags"), read(zone, "tiles")
    kept = tiles.loc[tiles["status"] == "kept"].sort_values(by=["row", "col"])
    kinds = [type(item) for item in queue]
    assert kinds == [review.FlagItem] * len(flags) + [review.TileItem] * len(kept)
    flag_items = queue[: len(flags)]
    assert sorted(i.fid for i in flag_items) == sorted(flags.index)
    assert [i.fid for i in queue[len(flags) :]] == kept.index.tolist()

    # Proposals come first. Each group sweeps the kept tiles in row then column
    # order, north to south and west to east inside each tile.
    points = shapely.point_on_surface(
        flags.geometry.loc[[i.fid for i in flag_items]].to_numpy()
    )
    order = [
        (i.kind != "proposal", *tile_of(tiles, p), -shapely.get_y(p), shapely.get_x(p))
        for i, p in zip(flag_items, points)
    ]
    assert order == sorted(order)
    assert {o[1:3] for o in order} == {(0, 0), (0, 1)}
    assert review.build_queue(zone) == queue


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


def kept_tiles(zone):
    return [i for i in review.build_queue(zone) if isinstance(i, review.TileItem)]


def test_marking_a_kept_tile_reviewed_stores_the_note_and_annotator(zone):
    first, second = kept_tiles(zone)
    review.review_tile(
        zone, first.fid, annotator="Thandi", note="Dirt road in NE corner"
    )
    review.review_tile(zone, second.fid, annotator="Sipho")

    tiles = read(zone, "tiles")
    assert tiles.loc[first.fid, ["reviewed", "note", "annotator"]].tolist() == [
        True,
        "Dirt road in NE corner",
        "Thandi",
    ]
    assert bool(tiles.loc[second.fid, "reviewed"]) and pd.isna(
        tiles.loc[second.fid, "note"]
    )
    assert tiles.loc[second.fid, "annotator"] == "Sipho"
    others = tiles.drop(index=[first.fid, second.fid])
    assert not bool(others["reviewed"].any())
    assert bool(others["annotator"].isna().all())


def test_only_kept_tiles_can_be_reviewed(zone):
    tiles = read(zone, "tiles")
    dropped = int(tiles.index[tiles["status"] != "kept"][0])
    with pytest.raises(ValueError, match="not a kept tile"):
        review.review_tile(zone, dropped, annotator="Thandi")
    assert not bool(read(zone, "tiles")["reviewed"].any())


def test_progress_counts_reviewed_flags_and_tiles(zone):
    flags = [i for i in review.build_queue(zone) if isinstance(i, review.FlagItem)]
    assert len(flags) >= 3
    start = review.progress(zone)
    assert (start.flags_reviewed, start.flags_total) == (0, len(flags))
    assert (start.tiles_reviewed, start.tiles_kept) == (0, 2)

    review.apply_fix(zone, flags[0].fid, annotator="Thandi")
    review.set_reviewed(zone, flags[1].fid, True, annotator="Thandi")
    review.review_tile(zone, kept_tiles(zone)[1].fid, annotator="Thandi")

    now = review.progress(zone)
    assert (now.flags_reviewed, now.tiles_reviewed) == (2, 1)
    assert (now.done, now.total, now.remaining) == (3, len(flags) + 2, len(flags) - 1)


def test_a_copy_of_the_geopackage_shows_the_same_review(zone, tmp_path):
    """Nothing is kept in memory only: a copy of the file, opened fresh, has
    the same queue."""
    queue = review.build_queue(zone)
    review.set_reviewed(zone, queue[0].fid, True, annotator="Thandi")
    review.review_tile(zone, kept_tiles(zone)[0].fid, annotator="Thandi", note="ok")

    copy = shutil.copy(zone, tmp_path / "copy.gpkg")
    assert review.build_queue(copy) == review.build_queue(zone)
    assert review.current_item(copy) == queue[1]
    assert review.progress(copy).done == 2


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
    review.apply_fix(zone, queue[0].fid, annotator="Thandi")
    review.review_tile(zone, kept_tiles(zone)[0].fid, annotator="Thandi")
    n_flags = sum(isinstance(i, review.FlagItem) for i in queue)

    result = CliRunner().invoke(
        app, ["progress", "--zones-dir", str(zones), "--zone", TRAIN_ZONE]
    )

    assert result.exit_code == 0, result.output
    expected = (
        f"B/Train/{TRAIN_ZONE}/cdngi: 2/{n_flags + 2} done, {n_flags} remaining "
        f"(flags 1/{n_flags} reviewed, kept tiles 1/2 reviewed)"
    )
    assert result.output.splitlines() == [expected]


def test_reviewing_a_tile_again_without_a_note_keeps_its_note(zone):
    tile = kept_tiles(zone)[0]
    review.review_tile(zone, tile.fid, annotator="Thandi", note="Check the NE track")
    review.review_tile(zone, tile.fid, annotator="Sipho")
    stored = read(zone, "tiles").loc[tile.fid]
    assert (stored["note"], stored["annotator"]) == ("Check the NE track", "Sipho")


@pytest.mark.parametrize(
    ("queue_filter", "wanted"),
    [
        (review.QueueFilter(kind="proposal"), lambda f: f["proposal_fid"].notna()),
        (review.QueueFilter(kind="flag"), lambda f: f["proposal_fid"].isna()),
        (review.QueueFilter(flag_type="stub"), lambda f: f["type"] == "stub"),
        (review.QueueFilter(source="reference"), lambda f: f["source"] == "reference"),
        (
            review.QueueFilter(kind="flag", source="labels"),
            lambda f: f["proposal_fid"].isna() & (f["source"] == "labels"),
        ),
    ],
)
def test_a_filter_keeps_exactly_its_flags_in_the_default_order(
    zone, zones, shared_synthetic_zone, queue_filter, wanted
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    add_area_flag(zone, missing_road_area(long, last), [long_id, last_id])
    flags = read(zone, "flags")
    expected = set(flags.index[wanted(flags)])
    assert expected and expected != set(flags.index)

    filtered = review.build_queue(zone, queue_filter)

    everything = review.build_queue(zone)
    assert filtered == [i for i in everything if i.fid in expected and i.kind != "tile"]


def test_the_tile_filter_keeps_only_the_kept_tiles(zone):
    tiles = review.build_queue(zone, review.QueueFilter(kind="tile"))
    assert tiles == kept_tiles(zone)
    assert len(tiles) == 2


def test_an_unknown_kind_flag_type_or_source_is_refused():
    with pytest.raises(ValueError, match="kind"):
        review.QueueFilter(kind="proposals")
    with pytest.raises(ValueError, match="flag type"):
        review.QueueFilter(flag_type="phantom")
    with pytest.raises(ValueError, match="source"):
        review.QueueFilter(source="osm")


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
    assert not stubs & {i.fid for i in queue if i.kind != "tile"}
    assert len(queue) == len(flags) - len(stubs) + 2
    assert review.progress(zone).flags_total == len(flags) - len(stubs)
    assert review.build_queue(zone, review.QueueFilter(flag_type="stub")) == []


def test_showing_a_detector_again_brings_its_flags_back(zones):
    zone = detect_with_stub_hidden(zones)
    run_detect(zones)
    assert review.progress(zone).flags_total == len(read(zone, "flags"))


def test_going_back_steps_to_the_previous_item_and_reopening_resumes_there(
    zone, tmp_path
):
    queue = review.build_queue(zone)
    for item in queue[:3]:
        review.set_reviewed(zone, item.fid, True, annotator="Thandi")
    queue = review.build_queue(zone)
    assert review.current_item(zone) == queue[3]

    assert review.go_back(zone) == queue[2]
    assert review.go_back(zone) == queue[1]

    copy = shutil.copy(zone, tmp_path / "reopened.gpkg")
    assert review.current_item(copy) == queue[1]
    assert review.go_forward(copy) == queue[2]
    assert review.current_item(copy) == queue[2]


def test_reviewing_after_going_back_returns_to_the_first_item_not_done(
    zone,
):
    queue = review.build_queue(zone)
    review.apply_fix(zone, queue[0].fid, annotator="Thandi")
    review.apply_fix(zone, queue[1].fid, annotator="Thandi")
    queue = review.build_queue(zone)

    assert review.go_back(zone) == queue[1]
    review.set_reviewed(zone, queue[1].fid, True, annotator="Sipho")

    assert review.current_item(zone) == queue[2]


def test_going_back_from_the_first_item_or_forward_from_the_last_stays_put(zone):
    queue = review.build_queue(zone)
    assert review.go_back(zone) is None
    assert review.current_item(zone) == queue[0]

    for item in queue:
        if item.kind == "tile":
            review.review_tile(zone, item.fid, annotator="Thandi")
        else:
            review.set_reviewed(zone, item.fid, True, annotator="Thandi")
    assert review.current_item(zone) is None
    queue = review.build_queue(zone)
    assert review.go_back(zone) == queue[-1]
    assert review.go_forward(zone) is None
    assert review.current_item(zone) == queue[-1]


def test_going_to_an_item_stores_it_as_the_position_until_an_action(zone):
    queue = review.build_queue(zone)
    assert review.go_to(zone, queue[4].kind, queue[4].fid) == queue[4]
    assert review.current_item(zone) == queue[4]
    assert review.go_back(zone) == queue[3]
    review.set_reviewed(zone, queue[3].fid, True, annotator="Thandi")
    assert review.current_item(zone) == queue[0]
    tile = next(i for i in queue if i.kind == "tile")
    with pytest.raises(ValueError, match="no tile"):
        review.go_to(zone, "tile", tile.fid, review.QueueFilter(kind="flag"))


def test_staying_on_a_reviewed_item_keeps_it_current_unless_it_left_the_queue(zone):
    queue = review.build_queue(zone)
    review.set_reviewed(zone, queue[2].fid, True, annotator="Thandi")
    stayed = review.stay_on(zone, review.FLAGS_LAYER, queue[2].fid)
    assert (stayed.fid, stayed.reviewed) == (queue[2].fid, True)
    assert review.current_item(zone) == stayed
    # A tile the filter leaves out clears the position: the first not done.
    tile = next(i for i in queue if i.kind == "tile")
    stubs = review.QueueFilter(flag_type="stub")
    assert review.stay_on(zone, review.TILES_LAYER, tile.fid, stubs) is None
    assert review.current_item(zone) == queue[0]


def test_going_back_under_a_filter_steps_through_the_filtered_queue(zone):
    tiles = review.QueueFilter(kind="tile")
    first, second = kept_tiles(zone)
    review.review_tile(zone, first.fid, annotator="Thandi")
    review.review_tile(zone, second.fid, annotator="Thandi")
    first, second = kept_tiles(zone)

    assert review.go_back(zone, tiles) == second
    assert review.go_back(zone, tiles) == first
    # Unfiltered, the queue starts at its first flag, still pending; the
    # stored tile is in this queue too, so it stays current.
    assert review.current_item(zone) == first
    stubs = review.QueueFilter(flag_type="stub")
    assert review.current_item(zone, stubs) == flag_of_type(zone, "stub")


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


