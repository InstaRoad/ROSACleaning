"""End-to-end tests of the ``build-zones`` command on the synthetic zone.

The baseline dataset is generated once from the synthetic zone, then each
test builds it with ``SYNTHETIC_ALLOCATION`` and inspects the annotator
layout and the zone folders: the ``label_base`` file, each version's zone
GeoPackage and reference roads, the Sentinel-2 RGB raster and the QGIS
project.
"""
import functools
import tempfile
import dataclasses
import sqlite3
from contextlib import closing
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import pandas as pd
import numpy as np
import pyogrio
import pytest
import rasterio
import yaml
from rasterio.windows import Window
import shapely
import shapely.affinity
from shapely.geometry import LineString, Point
from typer.testing import CliRunner

from sentinel2data.cleaning.contract import chip_name
from sentinel2data.cleaning.detectors import DEFAULT_CONFIG_PATH as DEFAULT_DETECTOR_CONFIG
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import (
    TEST_ORIGIN,
    TEST_ZONE,
    TRAIN_ZONE,
    VAL_ORIGIN,
    VAL_ZONE,
    SyntheticZone,
    train_pixels,
    train_polygon,
    write_buildings_cache,
    write_overture,
    write_overture_dense,
)
from tests.sentinel2data.test_generate import run_generate
from tests.sentinel2data.zone_expectations import (
    ADDED_ROAD_CLASSES,
    LABEL_REASONS,
    NGI_AERIAL_URL,
    PROJECT_LAYERS,
)

# The zone GeoPackage contract (KEL-5): layer -> fields, in order.
LABEL_ROAD_FIELDS = ["data_source", "road_class", "scale_class", "buffer", "surface"]
CONTRACT = {
    "raw_labels": ["raw_id", *LABEL_ROAD_FIELDS],
    "labels": ["raw_id", "status", "reason", "annotator", *LABEL_ROAD_FIELDS],
    "tiles": ["tile_id", "row", "col", "status"],
    "chips": ["tile_fid", "chip", "grid_row", "grid_col", "reviewed", "annotator"],
    "flags": ["flag_key", "type", "detector", "source", "raw_ids", "proposal_fid", "reviewed", "annotator"],
    "detector_runs": ["run_at", "config"],
    "label_reasons": ["status", "reason"],
    "added_road_classes": ["road_class", "scale_class", "buffer"],
    "package_metadata": ["package_version", "label_base"],
    "category_pass": ["done", "annotator", "changed_at"],
    # The review core's own tables, empty until the first review write.
    "flag_deletions": ["flag_fid", "label_fid", "status", "reason", "annotator"],
    "review_position": ["layer", "item_fid"],
    "reference_copies": ["label_fid", "reference_layer", "reference_fid", "annotator"],
    "proposal_rows": ["flag_fid", "label_fid", "removed", "before"],
    "connector_vertices": ["flag_fid", "label_fid", "x", "y"],
}
# What each version of a zone folder holds, and the files next to them.
VERSION_FILES = ["{zone}.gpkg", "{zone}_reference.gpkg"]
ZONE_FILES = ["label_base", "cdngi", "overture", "{zone}.qgs", "{zone}_s2_rgbnir.tif", "{zone}_buildings.gpkg"]



@pytest.fixture(scope="module")
def baseline(shared_synthetic_zone, tmp_path_factory):
    """The baseline dataset generated from the shared synthetic zone."""
    return run_generate(shared_synthetic_zone, tmp_path_factory.mktemp("baseline"))


# The test zone is shared, so A, B and C each get a copy under Shared.
SYNTHETIC_ALLOCATION = [
    (TRAIN_ZONE, "train", "B", "false"),
    (VAL_ZONE, "val", "C", "false"),
    (TEST_ZONE, "test", "A", "true"),
]
# Where each zone's owner copy goes under the output directory.
OWNER_DIRS = {TRAIN_ZONE: Path("B", "Train"), VAL_ZONE: Path("C", "Val"), TEST_ZONE: Path("A", "Shared")}


def write_allocation(path, rows, header="zone,split,owner,shared"):
    path = Path(path)
    path.write_text("\n".join([header, *(",".join(row) for row in rows)]) + "\n")
    return path


@functools.cache
def synthetic_allocation() -> Path:
    return write_allocation(Path(tempfile.mkdtemp()) / "allocation.csv", SYNTHETIC_ALLOCATION)


def zone_dir(out, zone=TRAIN_ZONE, annotator=None) -> Path:
    """A built zone's folder: its owner's copy, or ``annotator``'s copy of a shared zone."""
    owner = OWNER_DIRS[zone]
    return Path(out) / (annotator or owner.parts[0]) / owner.parts[1] / zone


def version_gpkg(folder, label_base="cdngi") -> Path:
    """The zone GeoPackage of a zone folder's ``label_base`` version."""
    folder = Path(folder)
    return folder / label_base / f"{folder.name}.gpkg"


def write_detector_config(path, *, cdngi_full, overture_full) -> Path:
    """The default detector config with ``cdngi_full`` and ``overture_full``
    as the sources' full layers, written to ``path``."""
    config = yaml.safe_load(DEFAULT_DETECTOR_CONFIG.read_text())
    config["reference"]["cdngi"]["path"] = str(cdngi_full)
    config["reference"]["overture"]["path"] = str(overture_full)
    path = Path(path)
    path.write_text(yaml.safe_dump(config))
    return path


# Buildings around the train zone, which spans pixels 0..296.
BUILDING_INSIDE = train_polygon([(20, 20), (30, 20), (30, 30), (20, 30)])
BUILDING_CUT = train_polygon([(-10, 50), (10, 50), (10, 60), (-10, 60)])  # the zone's west edge cuts it
BUILDING_OUTSIDE = train_polygon([(-100, 50), (-90, 50), (-90, 60), (-100, 60)])


@functools.cache
def synthetic_buildings() -> Path:
    """A buildings cache holding the three ``BUILDING_*`` buildings and one
    in each of the other zones, so no zone warns of missing buildings."""
    others = [(f"in_{name}", shapely.box(x + 200, y - 300, x + 300, y - 200)) for name, (x, y) in (
        ("val", VAL_ORIGIN), ("test", TEST_ORIGIN),
    )]
    return write_buildings_cache(
        Path(tempfile.mkdtemp()) / "buildings.gpkg",
        [("inside", BUILDING_INSIDE), ("cut", BUILDING_CUT), ("outside", BUILDING_OUTSIDE), *others],
    )


def run_build(
    zone: SyntheticZone, dataset_dir, output_dir, *extra_args, allocation=None, expect_ok=True, buildings=True,
):
    """``build-zones``, with the synthetic zone's dense Overture layer unless
    ``extra_args`` gives an ``--overture``. Unless ``extra_args`` gives a
    ``--detector-config``, the full layers are the dense ones, so the
    all-classes reference roads hold every class of the dense layers. Unless
    ``buildings`` is False, the buildings come from ``synthetic_buildings``."""
    overture = [] if "--overture" in extra_args else ["--overture", str(zone.overture_path)]
    if buildings:
        overture += ["--buildings", str(synthetic_buildings())]
    if "--detector-config" not in extra_args:
        args = list(extra_args)
        overture_dense = args[args.index("--overture") + 1] if "--overture" in args else zone.overture_path
        config = write_detector_config(
            Path(tempfile.mkdtemp()) / "detectors.yaml", cdngi_full=zone.roads_path, overture_full=overture_dense,
        )
        overture += ["--detector-config", str(config)]
    result = CliRunner().invoke(
        app,
        [
            "build-zones",
            "--roads", str(zone.roads_path),
            "--imagery-dir", str(zone.imagery_dir),
            "--dataset-dir", str(dataset_dir),
            "--output-dir", str(output_dir),
            "--allocation", str(allocation or synthetic_allocation()),
            *overture,
            *extra_args,
        ],
    )
    if expect_ok:
        assert result.exit_code == 0, result.output + repr(result.exception)
    return result


# Overture roads around the train zone, which spans pixels 0..296. The track
# is a class the dense layer leaves out, there as a check that it stays out.
OVERTURE_INSIDE = train_pixels([(140, 15), (240, 15)])
OVERTURE_CUT = train_pixels([(-50, 100), (100, 100)])  # the zone's west edge cuts it
OVERTURE_OUTSIDE = train_pixels([(-200, 50), (-100, 50)])
OVERTURE_TRACK = train_pixels([(140, 40), (240, 40)])


@pytest.fixture(scope="module")
def overture(tmp_path_factory):
    roads = [
        ("residential", OVERTURE_INSIDE), ("primary", OVERTURE_CUT),
        ("primary", OVERTURE_OUTSIDE), ("track", OVERTURE_TRACK),
    ]
    return write_overture_dense(tmp_path_factory.mktemp("overture") / "overture.parquet", roads)


@pytest.fixture(scope="module")
def packaged(shared_synthetic_zone, baseline, overture, tmp_path_factory):
    """All zones packaged once, with the module's Overture layer. Don't modify its files."""
    out = tmp_path_factory.mktemp("packaged")
    run_build(shared_synthetic_zone, baseline, out, "--overture", str(overture))
    return out


def gpkg_path(out, zone=TRAIN_ZONE, label_base="cdngi"):
    return version_gpkg(zone_dir(out, zone), label_base)


def test_a_zone_folder_holds_a_cdngi_and_an_overture_version(packaged):
    folder = zone_dir(packaged)
    assert sorted(p.name for p in folder.iterdir()) == sorted(f.format(zone=TRAIN_ZONE) for f in ZONE_FILES)
    for label_base in ("cdngi", "overture"):
        assert sorted(p.name for p in (folder / label_base).iterdir()) == sorted(
            f.format(zone=TRAIN_ZONE) for f in VERSION_FILES
        )


@pytest.mark.parametrize(
    ("zone", "label_base"), [(TRAIN_ZONE, "cdngi"), (VAL_ZONE, "overture"), (TEST_ZONE, "cdngi")],
    ids=["Rural", "Urban", "PeriUrban"],
)
def test_the_default_label_base_is_overture_for_urban_zones_and_cdngi_otherwise(packaged, zone, label_base):
    assert (zone_dir(packaged, zone) / "label_base").read_text() == f"{label_base}\n"
    root = ET.parse(zone_dir(packaged, zone) / f"{zone}.qgs").getroot()
    sources = {ml.findtext("layername"): ml.findtext("datasource") for ml in root.iter("maplayer")}
    assert sources["Labels"].startswith(f"./{label_base}/{zone}.gpkg|")
    assert sources["Reference roads"].startswith(f"./{label_base}/{zone}_reference.gpkg|")


def test_build_prints_each_zones_label_base(shared_synthetic_zone, baseline, tmp_path):
    result = run_build(shared_synthetic_zone, baseline, tmp_path / "out", "--zone", VAL_ZONE)
    assert f"Built C/Val/{VAL_ZONE} -> " in result.output and "(road label base overture)" in result.output


@pytest.mark.parametrize("label_base", ["cdngi", "overture"])
def test_each_version_has_exactly_the_contract_layers_and_fields(packaged, label_base):
    path = gpkg_path(packaged, label_base=label_base)
    assert sorted(name for name, _ in pyogrio.list_layers(path)) == sorted(CONTRACT)
    for layer, fields in CONTRACT.items():
        assert list(pyogrio.read_info(path, layer=layer)["fields"]) == fields, layer


@pytest.mark.parametrize("label_base", ["cdngi", "overture"])
def test_a_fresh_version_records_package_version_5_and_its_label_base(packaged, label_base):
    metadata = pyogrio.read_dataframe(gpkg_path(packaged, label_base=label_base), layer="package_metadata")
    assert metadata[["package_version", "label_base"]].values.tolist() == [[5, label_base]]


def test_a_fresh_package_lists_the_reasons_each_status_allows(packaged):
    pairs = pyogrio.read_dataframe(gpkg_path(packaged), layer="label_reasons")
    assert {
        status: pairs.loc[pairs["status"] == status, "reason"].tolist() for status in pairs["status"].unique()
    } == LABEL_REASONS


@pytest.mark.parametrize(("label_base", "classes"), list(ADDED_ROAD_CLASSES.items()))
def test_each_version_lists_the_classes_of_its_label_base_an_added_road_may_take(packaged, label_base, classes):
    table = pyogrio.read_dataframe(gpkg_path(packaged, label_base=label_base), layer="added_road_classes")
    assert table.values.tolist() == [list(row) for row in classes]


@pytest.mark.parametrize("label_base", ["cdngi", "overture"])
def test_every_raw_label_row_records_its_data_source_and_scale(packaged, label_base):
    for layer in ("raw_labels", "labels"):
        rows = read_layer(packaged, layer, TRAIN_ZONE, label_base)
        assert len(rows) and set(rows["data_source"]) == {label_base}, layer
        assert set(rows["scale_class"]) <= {"large", "medium", "small"}, layer


def test_a_version_whose_label_base_has_no_road_in_the_zone_has_the_same_fields(packaged):
    # The module's Overture layer has no road near the val zone.
    path = gpkg_path(packaged, VAL_ZONE, "overture")
    assert pyogrio.read_info(path, layer="raw_labels")["features"] == 0
    for layer in ("raw_labels", "labels"):
        assert list(pyogrio.read_info(path, layer=layer)["fields"]) == CONTRACT[layer], layer


def test_the_overture_version_holds_the_overture_roads_as_raw_labels(packaged):
    raw = read_layer(packaged, "raw_labels", label_base="overture")
    # The track is a class Overture's raw labels leave out.
    assert sorted(raw["road_class"]) == ["primary", "residential"]
    assert raw.loc[raw["road_class"] == "residential"].geometry.iloc[0].equals_exact(OVERTURE_INSIDE, 1e-6)
    assert sorted(raw["raw_id"]) == [1, 2]


def test_both_versions_have_the_baselines_tiles(packaged):
    for zone in (TRAIN_ZONE, VAL_ZONE, TEST_ZONE):
        cdngi, overture = (read_layer(packaged, "tiles", zone, b) for b in ("cdngi", "overture"))
        assert cdngi.drop(columns="geometry").equals(overture.drop(columns="geometry")), zone
        assert cdngi.geometry.geom_equals(overture.geometry).all(), zone


@pytest.mark.filterwarnings("error")
def test_a_clean_build_prints_no_warnings(shared_synthetic_zone, baseline, overture, tmp_path):
    result = run_build(shared_synthetic_zone, baseline, tmp_path / "out", "--overture", str(overture))

    assert "warning" not in result.output.lower()


def test_an_overture_file_that_does_not_exist_is_refused(shared_synthetic_zone, baseline, tmp_path):
    result = run_build(
        shared_synthetic_zone, baseline, tmp_path / "out", "--overture", str(tmp_path / "nowhere.parquet"),
        expect_ok=False,
    )
    assert result.exit_code != 0 and "No Overture roads file" in result.output
    assert not (tmp_path / "out").exists()


def read_layer(out, layer, zone=TRAIN_ZONE, label_base="cdngi"):
    return gpd.read_file(gpkg_path(out, zone, label_base), layer=layer)


def test_raw_labels_are_the_zone_baseline_roads_clipped_to_the_zone(packaged, shared_synthetic_zone):
    raw = read_layer(packaged, "raw_labels")
    assert raw.crs.to_string() == shared_synthetic_zone.crs
    # Every source road of the train zone except Track and Slipway.
    kept_cases = [c for c in shared_synthetic_zone.cases.values() if c.name not in ("track", "slipway")]
    assert len(raw) == sum(len(c.road_ids) for c in kept_cases)
    assert not set(raw["road_class"]) & {"Track", "Slipway"}
    assert sorted(raw["raw_id"]) == list(range(1, len(raw) + 1))
    # The zone-edge road runs 50 px inside the zone and 20 px past its north edge.
    edge = raw[raw["road_class"] == "Secondary Road"]
    assert edge.length.tolist() == [pytest.approx(500.0)]


def test_labels_mirror_raw_labels_row_for_row(packaged):
    raw = read_layer(packaged, "raw_labels").set_index("raw_id")
    labels = read_layer(packaged, "labels").set_index("raw_id")
    assert sorted(labels.index) == sorted(raw.index)
    assert set(labels["status"]) == {"kept"}
    assert labels["reason"].isna().all() and labels["annotator"].isna().all()
    for raw_id, row in raw.iterrows():
        assert labels.geometry[raw_id].equals_exact(row.geometry, 0)
        assert labels.loc[raw_id, ["road_class", "buffer"]].tolist() == [row["road_class"], row["buffer"]]


def raw_id_map_of(gpkg):
    raw = gpd.read_file(gpkg, layer="raw_labels")
    return dict(zip(raw["raw_id"], raw.geometry.to_wkb()))


def raw_id_map(out):
    return raw_id_map_of(gpkg_path(out))


def test_raw_id_is_stable_across_repackaging_and_road_row_order(
    packaged, shared_synthetic_zone, baseline, tmp_path
):
    again = tmp_path / "again"
    run_build(shared_synthetic_zone, baseline, again)
    assert raw_id_map(again) == raw_id_map(packaged)

    shuffled = shared_synthetic_zone.read_roads().sample(frac=1.0, random_state=7)
    shuffled_path = tmp_path / "shuffled.parquet"
    shuffled.to_parquet(shuffled_path, write_covering_bbox=True)
    zone = dataclasses.replace(shared_synthetic_zone, roads_path=shuffled_path)
    run_build(zone, baseline, tmp_path / "shuffled")
    assert raw_id_map(tmp_path / "shuffled") == raw_id_map(packaged)


def test_tiles_layer_matches_the_tile_status_table_including_untiled_strips(packaged, baseline):
    for zone in (TRAIN_ZONE, VAL_ZONE, TEST_ZONE):
        tiles = read_layer(packaged, "tiles", zone).set_index("tile_id")
        table = gpd.read_parquet(baseline / "tile_status" / f"{zone}.parquet").set_index("tile_id")
        assert sorted(tiles.index) == sorted(table.index), zone
        assert tiles.crs == table.crs
        for tile_id, row in table.iterrows():
            assert tiles.loc[tile_id, "status"] == row["status"], tile_id
            assert (tiles.loc[tile_id, "row"], tiles.loc[tile_id, "col"]) == (row["row"], row["col"])
            assert tiles.geometry[tile_id].equals(row.geometry), tile_id
    train = read_layer(packaged, "tiles")
    assert (train["status"] == "untiled").sum() == 5


def test_chips_layer_has_sixteen_chess_named_chips_per_kept_tile(packaged):
    path = gpkg_path(packaged)
    with sqlite3.connect(path) as con:
        row = con.execute(
            "SELECT data_type FROM gpkg_contents WHERE table_name = 'chips'"
        ).fetchone()
    assert row == ("features",)
    info = pyogrio.read_info(path, layer="chips")
    assert info["geometry_type"] == "Polygon"

    for zone in (TRAIN_ZONE, VAL_ZONE, TEST_ZONE):
        cdngi = read_layer(packaged, "chips", zone, "cdngi")
        overture = read_layer(packaged, "chips", zone, "overture")
        assert cdngi.drop(columns="geometry").equals(overture.drop(columns="geometry")), zone
        assert cdngi.geometry.geom_equals(overture.geometry).all(), zone

    tiles = gpd.read_file(path, layer="tiles", fid_as_index=True)
    kept = tiles[tiles["status"] == "kept"].sort_values(["row", "col"])
    chips = gpd.read_file(path, layer="chips")
    assert chips.crs == tiles.crs
    assert len(chips) == 16 * len(kept)
    assert not chips["reviewed"].astype(bool).any()
    assert chips["annotator"].isna().all()

    # Kept tiles by row and column, each with its chips from the north-west, row by row.
    expected_order = [
        (int(fid), tile.row * 4 + r, tile.col * 4 + c)
        for fid, tile in kept.iterrows()
        for r in range(4)
        for c in range(4)
    ]
    actual_order = list(
        zip(chips["tile_fid"].astype(int), chips["grid_row"].astype(int), chips["grid_col"].astype(int))
    )
    assert actual_order == expected_order

    # Non-kept tiles (dropped, untiled) get no chips.
    assert set(chips["tile_fid"].astype(int)) == set(kept.index.astype(int))

    # grid_row and grid_col place each chip on the zone's full tile grid: its
    # north-west corner is grid_col chip widths east and grid_row chip heights
    # south of the grid's north-west corner, which is tile r0_c0's.
    first = kept.iloc[0]
    assert (first.row, first.col) == (0, 0)
    minx, miny, maxx, maxy = first.geometry.bounds
    dx, dy = (maxx - minx) / 4, (maxy - miny) / 4
    for box, grid_row, grid_col in zip(chips.geometry, chips["grid_row"], chips["grid_col"]):
        x, y = minx + grid_col * dx, maxy - grid_row * dy
        assert box.equals(shapely.box(x, y - dy, x + dx, y))

    # The name is the column's letters and the row's number from 1.
    names = dict(zip(zip(chips["grid_row"].astype(int), chips["grid_col"].astype(int)), chips["chip"]))
    assert names[(0, 0)] == "A1"
    assert names[(0, 7)] == "H1"
    assert names[(3, 2)] == "C4"
    assert names[(2, 5)] == "F3"
    assert len(set(chips["chip"])) == len(chips)


@pytest.mark.parametrize(
    "grid_row, grid_col, name",
    [(0, 0, "A1"), (16, 10, "K17"), (0, 25, "Z1"), (4, 26, "AA5"), (0, 27, "AB1"), (0, 51, "AZ1"),
     (0, 52, "BA1"), (99, 701, "ZZ100"), (0, 702, "AAA1")],
)
def test_a_chip_name_is_spreadsheet_column_letters_and_a_row_number_from_one(grid_row, grid_col, name):
    assert chip_name(grid_row, grid_col) == name


def test_flags_layer_is_empty_and_holds_points_or_areas(packaged):
    info = pyogrio.read_info(gpkg_path(packaged), layer="flags")
    assert info["features"] == 0
    assert info["geometry_type"] == "Unknown"


def test_detector_run_layer_is_an_empty_table(packaged):
    info = pyogrio.read_info(gpkg_path(packaged), layer="detector_runs")
    assert info["features"] == 0
    assert info["geometry_type"] is None


def zone_tree(out) -> list[str]:
    """Every zone folder under ``out``, as its path relative to ``out``."""
    return sorted(b.parent.relative_to(out).as_posix() for b in Path(out).rglob("label_base") if b.is_file())


def test_each_annotator_gets_their_owned_zones_by_split_and_a_copy_of_each_shared_zone(packaged):
    assert zone_tree(packaged) == [
        f"A/Shared/{TEST_ZONE}",
        f"B/Shared/{TEST_ZONE}",
        f"B/Train/{TRAIN_ZONE}",
        f"C/Shared/{TEST_ZONE}",
        f"C/Val/{VAL_ZONE}",
    ]


def test_every_copy_of_a_shared_zone_is_a_whole_zone_folder(packaged):
    owner = zone_dir(packaged, TEST_ZONE)
    for code in ("B", "C"):
        copy = zone_dir(packaged, TEST_ZONE, annotator=code)
        assert sorted(p.name for p in copy.rglob("*")) == sorted(p.name for p in owner.rglob("*"))
        for label_base in ("cdngi", "overture"):
            assert raw_id_map_of(version_gpkg(copy, label_base)) == raw_id_map_of(version_gpkg(owner, label_base))


def test_zone_selects_one_zone_and_builds_every_copy_of_it(shared_synthetic_zone, baseline, tmp_path):
    run_build(shared_synthetic_zone, baseline, tmp_path / "val", "--zone", VAL_ZONE)
    assert zone_tree(tmp_path / "val") == [f"C/Val/{VAL_ZONE}"]
    run_build(shared_synthetic_zone, baseline, tmp_path / "test", "--zone", TEST_ZONE)
    assert zone_tree(tmp_path / "test") == [f"{code}/Shared/{TEST_ZONE}" for code in "ABC"]


BAD_ALLOCATIONS = {
    "split differs from the imagery": (
        [(TRAIN_ZONE, "val", "B", "false"), *SYNTHETIC_ALLOCATION[1:]],
        [TRAIN_ZONE, "imagery train"],
    ),
    "a zone left out": (SYNTHETIC_ALLOCATION[:2], ["missing", TEST_ZONE]),
    "a zone repeated": (
        [*SYNTHETIC_ALLOCATION, (VAL_ZONE, "val", "A", "false")],
        ["more than once", VAL_ZONE],
    ),
    "a zone with no imagery": (
        [*SYNTHETIC_ALLOCATION, ("Nowhere_-30p00_20p00_Rural", "train", "A", "false")],
        ["no imagery", "Nowhere_-30p00_20p00_Rural"],
    ),
    "an unknown annotator code": (
        [(TRAIN_ZONE, "train", "D", "false"), *SYNTHETIC_ALLOCATION[1:]],
        ["owner", TRAIN_ZONE],
    ),
    "a shared marker that is not true or false": (
        [*SYNTHETIC_ALLOCATION[:2], (TEST_ZONE, "test", "A", "yes")],
        ["shared", TEST_ZONE],
    ),
}


@pytest.mark.parametrize("case", BAD_ALLOCATIONS, ids=list(BAD_ALLOCATIONS))
def test_a_bad_allocation_is_refused_before_anything_is_written(case, shared_synthetic_zone, baseline, tmp_path):
    rows, expected = BAD_ALLOCATIONS[case]
    allocation = write_allocation(tmp_path / "allocation.csv", rows)
    out = tmp_path / "out"

    result = run_build(shared_synthetic_zone, baseline, out, allocation=allocation, expect_ok=False)

    assert result.exit_code != 0
    for text in expected:
        assert text in result.output
    assert not out.exists()


def test_an_allocation_with_other_columns_is_refused(shared_synthetic_zone, baseline, tmp_path):
    allocation = write_allocation(tmp_path / "allocation.csv", SYNTHETIC_ALLOCATION, header="zone,split,annotator,shared")
    result = run_build(shared_synthetic_zone, baseline, tmp_path / "out", allocation=allocation, expect_ok=False)
    assert result.exit_code != 0 and "columns" in result.output


def test_package_zones_no_longer_exists():
    result = CliRunner().invoke(app, ["package-zones", "--help"])
    assert result.exit_code != 0


def test_the_committed_allocation_uses_codes_only_and_shares_three_zones():
    from sentinel2data.cleaning.allocation import Allocation

    committed = Path(__file__).parents[2] / "src" / "sentinel2data" / "configs" / "allocation.csv"
    rows = Allocation.load(committed).rows
    assert len(rows) == 60
    assert set(rows["owner"]) == {"A", "B", "C"}
    shared = rows[rows["shared"]]
    assert sorted(shared["owner"]) == ["A", "B", "C"]
    assert set(shared["split"]) == {"test"}


def test_unknown_zone_is_rejected(shared_synthetic_zone, baseline, tmp_path):
    result = run_build(shared_synthetic_zone, baseline, tmp_path, "--zone", "Nowhere", expect_ok=False)
    assert result.exit_code != 0
    assert "Nowhere" in result.output


def edit_layer(layer, change, label_base="cdngi"):
    """An annotator's edit: read a layer of the train zone's ``label_base``
    version, change it, write it back."""
    def edit(out):
        gdf = read_layer(out, layer, label_base=label_base)
        gdf = change(gdf)
        gdf.to_file(gpkg_path(out, label_base=label_base), layer=layer, driver="GPKG")
    return edit


def set_value(column, value, where=lambda gdf: gdf.index == 0):
    def change(gdf):
        gdf.loc[where(gdf), column] = value
        return gdf
    return change


def move_first(gdf):
    gdf.loc[0, "geometry"] = shapely.affinity.translate(gdf.geometry[0], xoff=15.0)
    return gdf


def append(row):
    def change(gdf):
        return pd.concat([gdf, gpd.GeoDataFrame([row], geometry="geometry", crs=gdf.crs)], ignore_index=True)
    return change


def add_rows(out, layer, rows):
    """Append rows to a layer of the train zone, keeping the fids already there."""
    crs = pyogrio.read_info(gpkg_path(out), layer=layer)["crs"]
    pyogrio.write_dataframe(gpd.GeoDataFrame(rows, geometry="geometry", crs=crs), gpkg_path(out), layer=layer, append=True)


# An annotator name on a row stands for QGIS stamping it when someone saved it.

def add_proposed_label(out, annotator=None) -> int:
    """A ``proposed`` connector across a gap, as a detector writes it. Returns its fid."""
    add_rows(out, "labels", [{
        "status": "proposed", "annotator": annotator, "road_class": "Street", "buffer": 4.0,
        "geometry": LineString([(370_300, 6_249_300), (370_330, 6_249_300)]),
    }])
    labels = pyogrio.read_dataframe(gpkg_path(out), layer="labels", fid_as_index=True)
    return int(labels.index[labels["status"] == "proposed"].max())


def add_flag(reviewed, proposal=False, flag_annotator=None, label_annotator=None):
    """A detector's gap flag, ``reviewed`` or not. With ``proposal``, the flag
    points at a new ``proposed`` label row."""
    def edit(out):
        add_rows(out, "flags", [{
            "flag_key": "gap:1", "type": "gap", "detector": "gap", "raw_ids": "1",
            "proposal_fid": add_proposed_label(out, label_annotator) if proposal else None,
            "reviewed": reviewed, "annotator": flag_annotator, "geometry": Point(370_300, 6_249_300),
        }])
    return edit


CLEANING_WORK = {
    "label status": edit_layer("labels", set_value("status", "deleted", lambda g: g["raw_id"] == 1)),
    "label reason": edit_layer("labels", set_value("reason", "misalignment")),
    "label annotator": edit_layer("labels", set_value("annotator", "ann")),
    "label geometry": edit_layer("labels", move_first),
    "added label": edit_layer("labels", append({
        "status": "added", "road_class": "Street", "buffer": 4.0,
        "geometry": LineString([(370_300, 6_249_300), (370_400, 6_249_300)]),
    })),
    "chip reviewed": edit_layer("chips", set_value("reviewed", True)),
    "chip annotator": edit_layer("chips", set_value("annotator", "ann")),
    "reviewed flag": add_flag(True, flag_annotator="ann"),
    "proposal with a reviewed flag": add_flag(True, proposal=True, flag_annotator="ann"),
    "proposed label with no flag": add_proposed_label,
    "unreviewed flag an annotator acted on": add_flag(False, flag_annotator="ann"),
    "unreviewed proposal an annotator edited": add_flag(False, proposal=True, label_annotator="ann"),
}

# Untouched detector output is cheap to regenerate, so it is not cleaning work.
DETECTOR_OUTPUT = {
    "unreviewed flag": add_flag(False),
    "flag with no reviewed value": add_flag(None),
    "unreviewed proposal": add_flag(False, proposal=True),
}


@pytest.fixture
def fresh_package(shared_synthetic_zone, baseline, tmp_path):
    out = tmp_path / "zones"
    run_build(shared_synthetic_zone, baseline, out, "--zone", TRAIN_ZONE)
    return out


def test_repackaging_an_unedited_zone_rebuilds_it(fresh_package, shared_synthetic_zone, baseline):
    before = raw_id_map(fresh_package)
    run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE)
    assert raw_id_map(fresh_package) == before


@pytest.mark.parametrize("edit", DETECTOR_OUTPUT, ids=list(DETECTOR_OUTPUT))
def test_repackaging_a_zone_with_only_pending_detector_output_rebuilds_it(
    edit, fresh_package, shared_synthetic_zone, baseline
):
    before = raw_id_map(fresh_package)
    DETECTOR_OUTPUT[edit](fresh_package)
    assert pyogrio.read_info(gpkg_path(fresh_package), layer="flags")["features"] == 1

    run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE)
    assert pyogrio.read_info(gpkg_path(fresh_package), layer="flags")["features"] == 0
    assert set(read_layer(fresh_package, "labels")["status"]) == {"kept"}
    assert raw_id_map(fresh_package) == before


def test_a_pending_proposal_does_not_hide_other_label_work(fresh_package, shared_synthetic_zone, baseline):
    DETECTOR_OUTPUT["unreviewed proposal"](fresh_package)
    CLEANING_WORK["label annotator"](fresh_package)
    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)
    assert result.exit_code != 0 and "--overwrite" in result.output


def test_a_proposed_label_whose_flag_is_reviewed_is_label_work(fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK["proposal with a reviewed flag"](fresh_package)
    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)
    assert "1 reviewed flag(s)" in result.output
    assert "1 label(s) with a status other than kept" in result.output


@pytest.mark.parametrize("edit", CLEANING_WORK, ids=list(CLEANING_WORK))
def test_repackaging_an_edited_zone_refuses_and_keeps_the_edits(edit, fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK[edit](fresh_package)
    before = gpkg_path(fresh_package).read_bytes()

    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)
    assert result.exit_code != 0
    assert "migrate-zones" in result.output and TRAIN_ZONE in result.output
    assert gpkg_path(fresh_package).read_bytes() == before


def test_overwrite_repackages_an_edited_zone_and_backs_up_the_edits(fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK["label status"](fresh_package)
    run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, "--overwrite")

    assert set(read_layer(fresh_package, "labels")["status"]) == {"kept"}
    backups = list((zone_dir(fresh_package) / "cdngi").glob(f"{TRAIN_ZONE}.gpkg.*.bak"))
    assert len(backups) == 1
    backup = gpd.read_file(backups[0], layer="labels")
    assert backup.loc[backup["raw_id"] == 1, "status"].tolist() == ["deleted"]


def test_work_in_the_version_that_is_not_active_also_refuses_a_rebuild(fresh_package, shared_synthetic_zone, baseline):
    edit_layer("chips", set_value("reviewed", True), label_base="overture")(fresh_package)
    gpkg = gpkg_path(fresh_package, label_base="overture")
    before = gpkg.read_bytes()

    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)

    assert result.exit_code != 0 and "overture" in result.output and "migrate-zones" in result.output
    assert gpkg.read_bytes() == before


def test_a_package_from_before_the_label_base_choice_is_replaced_by_the_two_versions(
    fresh_package, shared_synthetic_zone, baseline
):
    folder = zone_dir(fresh_package)
    shutil.copy(gpkg_path(fresh_package), folder / f"{TRAIN_ZONE}.gpkg")
    (folder / f"{TRAIN_ZONE}_overture.gpkg").write_bytes(b"old second source")

    run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE)

    assert sorted(p.name for p in folder.iterdir()) == sorted(f.format(zone=TRAIN_ZONE) for f in ZONE_FILES)


def test_an_edited_zone_does_not_stop_the_other_zones(fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK["chip reviewed"](fresh_package)
    result = run_build(shared_synthetic_zone, baseline, fresh_package, expect_ok=False)
    assert result.exit_code != 0
    assert gpkg_path(fresh_package, VAL_ZONE).is_file() and gpkg_path(fresh_package, TEST_ZONE).is_file()


def imagery_path(out, zone=TRAIN_ZONE):
    return zone_dir(out, zone) / f"{zone}_s2_rgbnir.tif"


def test_zone_folder_holds_the_zones_sentinel2_rgb_and_nir(packaged, shared_synthetic_zone):
    with rasterio.open(shared_synthetic_zone.zone_path) as zone, rasterio.open(imagery_path(packaged)) as rgb:
        assert (rgb.count, rgb.width, rgb.height) == (4, zone.width, zone.height)
        assert rgb.descriptions == ("red", "green", "blue", "nir")
        # Each band follows its own source band: B4, B3, B2 and B8 (NIR).
        source = zone.read([1, 2, 3, 4, 5]).reshape(5, -1)
        written = rgb.read().reshape(4, -1).astype("float32")
        corr = np.corrcoef(np.vstack([written, source]))[:4, 4:]
        assert list(corr.argmax(axis=1)) == [0, 1, 2, 3]
        assert rgb.crs == zone.crs and rgb.transform == zone.transform
        assert rgb.dtypes == ("uint8",) * 4 and rgb.nodata == 0
        data = rgb.read()
        assert (data > 0).all()  # no no-data in the synthetic zone
        assert all(len(np.unique(band)) > 100 for band in data)  # a stretched image, not a constant
        assert rgb.overviews(1), "overviews keep the zone fast to pan in QGIS"


def test_sentinel2_rgb_marks_nan_pixels_as_nodata(synthetic_zone, tmp_path):
    with rasterio.open(synthetic_zone.zone_path, "r+", IGNORE_COG_LAYOUT_BREAK="YES") as zone:
        zone.write(np.full((1, 3, 3), np.nan, dtype="float32"), indexes=[2], window=Window(5, 7, 3, 3))
    out = tmp_path / "zones"
    run_build(synthetic_zone, run_generate(synthetic_zone, tmp_path / "ds"), out, "--zone", TRAIN_ZONE)
    with rasterio.open(imagery_path(out)) as rgb:
        data = rgb.read()
    assert (data[:, 7:10, 5:8] == 0).all()
    assert (data[:, 0, :] > 0).all()


def reference_path(out, zone=TRAIN_ZONE, label_base="cdngi"):
    return zone_dir(out, zone) / label_base / f"{zone}_reference.gpkg"


def read_reference(out, label_base):
    return gpd.read_file(reference_path(out, label_base=label_base), layer="reference_roads")


def test_the_cdngi_versions_reference_is_the_overture_roads_clipped_to_the_zone(packaged, shared_synthetic_zone):
    roads = read_reference(packaged, "cdngi")
    assert roads.crs.to_string() == shared_synthetic_zone.crs
    assert list(roads.columns) == ["road_class", "geometry"]
    # The track is a class the dense layer leaves out, and one road lies outside.
    assert sorted(roads["road_class"]) == ["primary", "residential"]
    with rasterio.open(shared_synthetic_zone.zone_path) as zone:
        bounds = shapely.box(*zone.bounds)
    assert all(bounds.covers(g) for g in roads.geometry)
    cut = roads.loc[roads["road_class"] == "primary"].geometry.iloc[0]
    assert cut.length == pytest.approx(1000.0, abs=1.0)  # 150 px less the 50 px outside
    assert not roads.geometry.has_z.any()


def test_the_overture_versions_reference_is_the_cdngi_versions_raw_labels(packaged):
    roads = read_reference(packaged, "overture")
    raw = read_layer(packaged, "raw_labels")
    # Track and Slipway are classes the baseline excluded. Raw labels rejoin a
    # road the clip split at its own vertices, so only the length matches.
    assert set(roads["road_class"]) == set(raw["road_class"])
    assert roads.length.sum() == pytest.approx(raw.length.sum())


def read_all_classes(out, label_base):
    return gpd.read_file(reference_path(out, label_base=label_base), layer="reference_roads_all")


@pytest.mark.parametrize("label_base", ["cdngi", "overture"])
def test_each_versions_reference_holds_the_reference_roads_and_the_all_classes_layer(packaged, label_base):
    layers = [name for name, _ in pyogrio.list_layers(reference_path(packaged, label_base=label_base))]
    assert sorted(layers) == ["reference_roads", "reference_roads_all"]


def test_the_all_classes_layer_keeps_the_classes_the_reference_roads_leave_out(packaged, shared_synthetic_zone):
    roads = read_all_classes(packaged, "cdngi")
    assert roads.crs.to_string() == shared_synthetic_zone.crs
    assert list(roads.columns) == ["road_class", "excluded", "geometry"]
    # The track the reference roads leave out is in, marked excluded; the road
    # outside the zone is not.
    assert sorted(zip(roads["road_class"], roads["excluded"])) == [
        ("primary", False), ("residential", False), ("track", True),
    ]
    assert not roads.geometry.has_z.any()
    # CDNGI's Track and Slipway, which the baseline excluded.
    assert {"Track", "Slipway"} <= set(read_all_classes(packaged, "overture")["road_class"])
    assert not {"Track", "Slipway"} & set(read_reference(packaged, "overture")["road_class"])


def test_the_all_classes_layer_comes_from_the_full_layer_the_detector_config_names(
    shared_synthetic_zone, baseline, overture, tmp_path
):
    # A footway, which only the full Overture layer has.
    full = write_overture(tmp_path / "overture_full.parquet", [("footway", OVERTURE_INSIDE)])
    config = write_detector_config(
        tmp_path / "detectors.yaml", cdngi_full=shared_synthetic_zone.roads_path, overture_full=full,
    )
    out = tmp_path / "out"
    run_build(
        shared_synthetic_zone, baseline, out, "--zone", TRAIN_ZONE,
        "--overture", str(overture), "--detector-config", str(config),
    )
    roads = read_all_classes(out, "cdngi")
    assert list(zip(roads["road_class"], roads["excluded"])) == [("footway", True)]
    assert sorted(read_reference(out, "cdngi")["road_class"]) == ["primary", "residential"]


def test_a_missing_full_layer_falls_back_to_the_dense_layer_with_no_class_left_out(
    shared_synthetic_zone, baseline, overture, tmp_path
):
    config = write_detector_config(
        tmp_path / "detectors.yaml", cdngi_full=shared_synthetic_zone.roads_path,
        overture_full=tmp_path / "missing.parquet",
    )
    out = tmp_path / "out"
    result = run_build(
        shared_synthetic_zone, baseline, out, "--zone", TRAIN_ZONE,
        "--overture", str(overture), "--detector-config", str(config),
    )
    assert "no full overture road layer at" in result.output
    assert sorted(read_all_classes(out, "cdngi")["road_class"]) == ["primary", "residential", "track"]


# --- QGIS project ---------------------------------------------------------



def project_path(out, zone=TRAIN_ZONE):
    return zone_dir(out, zone) / f"{zone}.qgs"


def test_project_layers_use_paths_relative_to_the_zone_folder(packaged):
    root = ET.parse(project_path(packaged)).getroot()
    sources = {ml.findtext("layername"): ml.findtext("datasource") for ml in root.iter("maplayer")}
    # The reasons and added road classes tables back the reason and road
    # class lists and are not in the layer tree.
    assert sorted(sources) == sorted([*PROJECT_LAYERS, "Label reasons", "Added road classes"])
    for name, source in sources.items():
        if name == "NGI aerial":
            assert f"url={NGI_AERIAL_URL}" in source.replace("&amp;", "&")
        else:
            assert source.startswith("./"), (name, source)
            assert str(packaged) not in source


@pytest.mark.parametrize("extra", [(), ("--overwrite",)], ids=["plain", "overwrite"])
def test_a_zone_open_in_another_program_is_never_replaced(extra, fresh_package, shared_synthetic_zone, baseline):
    # QGIS holds an open GeoPackage in WAL mode; changes may still sit in the -wal file.
    gpkg = gpkg_path(fresh_package)
    con = sqlite3.connect(gpkg)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("SELECT count(*) FROM labels").fetchall()
        before = gpkg.read_bytes()
        result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, *extra, expect_ok=False)
        assert result.exit_code != 0
        assert "open" in result.output and TRAIN_ZONE in result.output
        assert gpkg.read_bytes() == before
        assert not list(gpkg.parent.glob("*.bak"))
    finally:
        con.close()


# --- rewriting a zone's QGIS project ----------------------------------------
# A project bakes in its styling when the zone is packaged, so a styling change
# needs the project written again. Repackaging is not an option once a zone
# holds cleaning work.

# The train and val zones, and the shared test zone's three copies.
PACKAGED_COPIES = 5


@pytest.fixture
def zone_folders(packaged, tmp_path):
    """A writable copy of every packaged zone folder, files and all."""
    out = tmp_path / "zones"
    shutil.copytree(packaged, out)
    return out


def run_rewrite(zones_dir, *args, expect_ok=True):
    result = CliRunner().invoke(
        app, ["rewrite-qgis-project", "--zones-dir", str(zones_dir), *args]
    )
    if expect_ok:
        assert result.exit_code == 0, result.output + repr(result.exception)
    return result


def project_of(zones_dir, zone=TRAIN_ZONE):
    return zone_dir(zones_dir, zone) / f"{zone}.qgs"


def test_rewriting_a_project_reproduces_it_byte_for_byte(zone_folders):
    """A rewrite with unchanged code is a no-op, which is what makes the
    command safe to run over every zone. It also pins that the CRS and extent
    read back from the zone's Sentinel-2 raster match the zone COG the
    packager read them from."""
    project = project_of(zone_folders)
    before = project.read_bytes()

    run_rewrite(zone_folders)

    assert project.read_bytes() == before


def test_rewriting_restores_a_project_written_by_older_styling(zone_folders):
    project = project_of(zone_folders)
    expected = project.read_bytes()
    # Stand in for a project from before a flag type existed: the category for
    # one type is missing, so QGIS would not draw a flag of that type.
    project.write_bytes(expected.replace(b"crossing", b"gone"))

    run_rewrite(zone_folders, "--zone", TRAIN_ZONE)

    assert project.read_bytes() == expected


def test_rewriting_gives_a_zone_the_current_reason_list_and_keeps_its_work(zone_folders):
    """A zone packaged before a reason was added gets it in both versions'
    label_reasons tables, which feed the form and the review panel. Labels,
    flags and chips are not written."""
    versions = [gpkg_path(zone_folders, label_base=b) for b in ("cdngi", "overture")]
    for gpkg in versions:
        with closing(sqlite3.connect(gpkg)) as con, con:
            # Stand in for a zone packaged before `replaced` existed.
            con.execute("DELETE FROM label_reasons WHERE reason = 'replaced'")
    work = ("labels", "flags", "chips")
    before = [{layer: pyogrio.read_dataframe(g, layer=layer) for layer in work} for g in versions]

    run_rewrite(zone_folders, "--zone", TRAIN_ZONE)

    for gpkg, layers in zip(versions, before):
        reasons = pyogrio.read_dataframe(gpkg, layer="label_reasons")
        offered = {s: list(reasons.reason[reasons.status == s]) for s in LABEL_REASONS}
        assert offered == LABEL_REASONS
        for layer in work:
            pd.testing.assert_frame_equal(pyogrio.read_dataframe(gpkg, layer=layer), layers[layer])
        assert pyogrio.read_info(gpkg, layer="label_reasons")["features"] == len(reasons)


def test_rewriting_leaves_every_other_file_alone(zone_folders):
    folder = zone_dir(zone_folders)
    others = {
        p.relative_to(folder): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in folder.rglob("*")
        if p.is_file() and p.suffix != ".qgs"
    }

    run_rewrite(zone_folders)

    for p in folder.rglob("*"):
        if p.is_file() and p.suffix != ".qgs":
            assert (p.read_bytes(), p.stat().st_mtime_ns) == others[p.relative_to(folder)], p


def test_every_zone_is_rewritten_by_default_and_zone_selects_some(zone_folders):
    assert run_rewrite(zone_folders).output.count("Rewrote ") == PACKAGED_COPIES
    output = run_rewrite(zone_folders, "--zone", TRAIN_ZONE).output
    assert output.count("Rewrote ") == 1 and TRAIN_ZONE in output


def test_rewriting_follows_the_label_base_file(zone_folders):
    project = project_of(zone_folders)
    (zone_dir(zone_folders) / "label_base").write_text("overture\n")

    run_rewrite(zone_folders, "--zone", TRAIN_ZONE)

    sources = [ml.findtext("datasource") for ml in ET.parse(project).getroot().iter("maplayer")]
    assert any(s.startswith(f"./overture/{TRAIN_ZONE}.gpkg|") for s in sources)
    assert not any(s.startswith("./cdngi/") for s in sources)


def test_a_zone_folder_with_no_label_base_file_is_refused(zone_folders):
    (zone_dir(zone_folders) / "label_base").unlink()

    result = run_rewrite(zone_folders, "--zone", TRAIN_ZONE, expect_ok=False)

    assert result.exit_code == 1 and "no label_base file" in result.output


def test_rewriting_an_unknown_zone_is_rejected(zone_folders):
    result = run_rewrite(zone_folders, "--zone", "Nope", expect_ok=False)
    assert result.exit_code != 0 and "Nope" in result.output


def test_a_zone_open_in_qgis_is_refused_and_the_other_projects_still_run(zone_folders):
    gpkg = gpkg_path(zone_folders, label_base="overture")
    gpkg.with_name(gpkg.name + "-wal").write_bytes(b"")
    project = project_of(zone_folders)
    project.write_bytes(b"not overwritten")

    result = run_rewrite(zone_folders, expect_ok=False)

    assert result.exit_code == 1
    assert "open in another program" in result.output
    # Refusing leaves the file as it is rather than half-writing it.
    assert project.read_bytes() == b"not overwritten"
    assert result.output.count("Rewrote ") == PACKAGED_COPIES - 1


def test_a_zone_folder_missing_its_imagery_is_refused(zone_folders):
    (zone_dir(zone_folders) / f"{TRAIN_ZONE}_s2_rgbnir.tif").unlink()

    result = run_rewrite(zone_folders, "--zone", TRAIN_ZONE, expect_ok=False)

    assert result.exit_code == 1 and "_s2_rgbnir.tif" in result.output


def test_a_package_of_another_version_is_refused_and_its_project_kept(zone_folders):
    """A v2 project over a v1 package would offer reasons the package has no
    column or table for, so a v1 package keeps the project it has."""
    gpkg = gpkg_path(zone_folders)
    with sqlite3.connect(gpkg) as con:  # a v1 package has no metadata table
        con.execute("DROP TABLE package_metadata")
        con.execute("DELETE FROM gpkg_contents WHERE table_name = 'package_metadata'")
    project = project_of(zone_folders)
    project.write_bytes(b"not overwritten")

    result = run_rewrite(zone_folders, "--zone", TRAIN_ZONE, expect_ok=False)

    assert result.exit_code == 1 and "package version 1" in result.output
    assert project.read_bytes() == b"not overwritten"


def buildings_of(folder) -> gpd.GeoDataFrame:
    folder = Path(folder)
    return gpd.read_file(folder / f"{folder.name}_buildings.gpkg", layer="buildings")


def test_a_zone_holds_the_cached_buildings_clipped_to_it_in_the_zone_crs(packaged, shared_synthetic_zone):
    buildings = buildings_of(zone_dir(packaged)).set_index("id")

    assert buildings.crs == shared_synthetic_zone.crs
    assert list(buildings.reset_index().columns) == ["id", "subtype", "class", "height", "geometry"]
    assert sorted(buildings.index) == ["cut", "inside"]
    assert buildings.loc["inside", "geometry"].symmetric_difference(BUILDING_INSIDE).area == pytest.approx(0, abs=0.01)
    assert buildings.loc["cut", "geometry"].area == pytest.approx(BUILDING_CUT.area / 2)
    assert buildings.loc["inside", ["subtype", "class", "height"]].tolist() == ["residential", "house", 6.5]


def test_a_zone_the_buildings_cache_lacks_gets_an_empty_buildings_layer_and_a_warning(
    shared_synthetic_zone, baseline, tmp_path
):
    cache = write_buildings_cache(tmp_path / "elsewhere.gpkg", [("outside", BUILDING_OUTSIDE)])

    result = run_build(
        shared_synthetic_zone, baseline, tmp_path / "out", "--zone", TRAIN_ZONE, "--buildings", str(cache),
        buildings=False,
    )

    assert buildings_of(zone_dir(tmp_path / "out")).empty
    assert f"no buildings for {TRAIN_ZONE}" in result.output


def test_with_no_buildings_cache_a_zone_gets_an_empty_buildings_layer_and_a_warning(
    shared_synthetic_zone, baseline, tmp_path
):
    result = run_build(shared_synthetic_zone, baseline, tmp_path / "out", "--zone", TRAIN_ZONE, buildings=False)

    buildings = buildings_of(zone_dir(tmp_path / "out"))
    assert buildings.empty and buildings.crs == shared_synthetic_zone.crs
    assert list(buildings.columns) == ["id", "subtype", "class", "height", "geometry"]
    assert "no buildings cache" in result.output
