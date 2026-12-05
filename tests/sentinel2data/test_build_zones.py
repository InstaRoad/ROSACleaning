"""End-to-end tests of the ``build-zones`` command on the synthetic zone.

The baseline dataset is generated once from the synthetic zone, then each
test builds it with ``SYNTHETIC_ALLOCATION`` and inspects the annotator
layout and the zone folders: the zone GeoPackage, the Sentinel-2 RGB raster
and the QGIS project.
"""
import functools
import tempfile
import dataclasses
import sqlite3
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import pandas as pd
import numpy as np
import pyogrio
import pytest
import rasterio
from rasterio.windows import Window
import shapely
import shapely.affinity
from shapely.geometry import LineString, Point
from typer.testing import CliRunner

from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import (
    TEST_ZONE,
    TRAIN_ZONE,
    VAL_ZONE,
    SyntheticZone,
    train_pixels,
    write_overture,
)
from tests.sentinel2data.test_generate import run_generate
from tests.sentinel2data.zone_expectations import (
    LABEL_REASONS,
    NGI_AERIAL_URL,
    PROJECT_LAYERS,
)

# The zone GeoPackage contract (KEL-5): layer -> fields, in order.
LABEL_ROAD_FIELDS = ["data_source", "road_class", "scale_class", "buffer", "surface"]
CONTRACT = {
    "raw_labels": ["raw_id", *LABEL_ROAD_FIELDS],
    "labels": ["raw_id", "status", "reason", "annotator", *LABEL_ROAD_FIELDS],
    "tiles": ["tile_id", "row", "col", "status", "reviewed", "note", "annotator"],
    "flags": ["flag_key", "type", "detector", "source", "raw_ids", "proposal_fid", "decision", "annotator"],
    "detector_runs": ["run_at", "config"],
    "label_reasons": ["status", "reason"],
    "package_metadata": ["package_version"],
}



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


def run_build(zone: SyntheticZone, dataset_dir, output_dir, *extra_args, allocation=None, expect_ok=True):
    result = CliRunner().invoke(
        app,
        [
            "build-zones",
            "--roads", str(zone.roads_path),
            "--imagery-dir", str(zone.imagery_dir),
            "--dataset-dir", str(dataset_dir),
            "--output-dir", str(output_dir),
            "--allocation", str(allocation or synthetic_allocation()),
            *extra_args,
        ],
    )
    if expect_ok:
        assert result.exit_code == 0, result.output + repr(result.exception)
    return result


# Second-source roads around the train zone, which spans pixels 0..296.
OVERTURE_INSIDE = train_pixels([(140, 15), (240, 15)])
OVERTURE_CUT = train_pixels([(-50, 100), (100, 100)])  # the zone's west edge cuts it
OVERTURE_OUTSIDE = train_pixels([(-200, 50), (-100, 50)])


@pytest.fixture(scope="module")
def overture(tmp_path_factory):
    roads = [("residential", OVERTURE_INSIDE), ("primary", OVERTURE_CUT), ("track", OVERTURE_OUTSIDE)]
    return write_overture(tmp_path_factory.mktemp("overture") / "overture.parquet", roads)


@pytest.fixture(scope="module")
def packaged(shared_synthetic_zone, baseline, overture, tmp_path_factory):
    """All zones packaged once, with Overture. Don't modify its files."""
    out = tmp_path_factory.mktemp("packaged")
    run_build(shared_synthetic_zone, baseline, out, "--overture", str(overture))
    return out


def gpkg_path(out, zone=TRAIN_ZONE):
    return zone_dir(out, zone) / f"{zone}.gpkg"


def test_zone_geopackage_has_exactly_the_contract_layers_and_fields(packaged):
    path = gpkg_path(packaged)
    assert sorted(name for name, _ in pyogrio.list_layers(path)) == sorted(CONTRACT)
    for layer, fields in CONTRACT.items():
        assert list(pyogrio.read_info(path, layer=layer)["fields"]) == fields, layer


def test_a_fresh_package_records_package_version_3(packaged):
    metadata = pyogrio.read_dataframe(gpkg_path(packaged), layer="package_metadata")
    assert metadata["package_version"].tolist() == [3]


def test_a_fresh_package_lists_the_reasons_each_status_allows(packaged):
    pairs = pyogrio.read_dataframe(gpkg_path(packaged), layer="label_reasons")
    assert {
        status: pairs.loc[pairs["status"] == status, "reason"].tolist() for status in pairs["status"].unique()
    } == LABEL_REASONS


@pytest.mark.filterwarnings("error")
def test_a_clean_build_prints_no_warnings(shared_synthetic_zone, baseline, overture, tmp_path):
    result = run_build(shared_synthetic_zone, baseline, tmp_path / "out", "--overture", str(overture))

    assert "warning" not in result.output.lower()


def read_layer(out, layer, zone=TRAIN_ZONE):
    return gpd.read_file(gpkg_path(out, zone), layer=layer)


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
        assert not tiles["reviewed"].any()
        assert tiles["note"].isna().all() and tiles["annotator"].isna().all()
    train = read_layer(packaged, "tiles")
    assert (train["status"] == "untiled").sum() == 5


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
    return sorted(g.parent.relative_to(out).as_posix() for g in Path(out).rglob("*.gpkg") if g.stem == g.parent.name)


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
        assert sorted(p.name for p in copy.iterdir()) == sorted(p.name for p in owner.iterdir())
        assert raw_id_map_of(copy / f"{TEST_ZONE}.gpkg") == raw_id_map_of(owner / f"{TEST_ZONE}.gpkg")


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


def edit_layer(layer, change):
    """An annotator's edit: read a layer of the train zone, change it, write it back."""
    def edit(out):
        gdf = read_layer(out, layer)
        gdf = change(gdf)
        gdf.to_file(gpkg_path(out), layer=layer, driver="GPKG")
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


def add_flag(decision, proposal=False, flag_annotator=None, label_annotator=None):
    """A detector's gap flag with ``decision``. With ``proposal``, the flag points
    at a new ``proposed`` label row."""
    def edit(out):
        add_rows(out, "flags", [{
            "flag_key": "gap:1", "type": "gap", "detector": "gap", "raw_ids": "1",
            "proposal_fid": add_proposed_label(out, label_annotator) if proposal else None,
            "decision": decision, "annotator": flag_annotator, "geometry": Point(370_300, 6_249_300),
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
    "tile reviewed": edit_layer("tiles", set_value("reviewed", True, lambda g: g["status"] == "kept")),
    "tile note": edit_layer("tiles", set_value("note", "check")),
    **{f"{decision} flag": add_flag(decision) for decision in ("real", "not_defect", "needs_qgis")},
    "flag with no decision": add_flag(None),
    "proposal with a decided flag": add_flag("real", proposal=True),
    "proposed label with no flag": add_proposed_label,
    "pending flag an annotator saved": add_flag("pending", flag_annotator="ann"),
    "pending proposal an annotator edited": add_flag("pending", proposal=True, label_annotator="ann"),
}

# Pending detector output is cheap to regenerate, so it is not cleaning work.
DETECTOR_OUTPUT = {
    "pending flag": add_flag("pending"),
    "pending proposal": add_flag("pending", proposal=True),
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
    DETECTOR_OUTPUT["pending proposal"](fresh_package)
    CLEANING_WORK["label annotator"](fresh_package)
    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)
    assert result.exit_code != 0 and "--overwrite" in result.output


def test_a_proposed_label_whose_flag_is_decided_is_label_work(fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK["proposal with a decided flag"](fresh_package)
    result = run_build(shared_synthetic_zone, baseline, fresh_package, "--zone", TRAIN_ZONE, expect_ok=False)
    assert "1 decided flag(s)" in result.output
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
    backups = list(zone_dir(fresh_package).glob(f"{TRAIN_ZONE}.gpkg.*.bak"))
    assert len(backups) == 1
    backup = gpd.read_file(backups[0], layer="labels")
    assert backup.loc[backup["raw_id"] == 1, "status"].tolist() == ["deleted"]


def test_an_edited_zone_does_not_stop_the_other_zones(fresh_package, shared_synthetic_zone, baseline):
    CLEANING_WORK["tile reviewed"](fresh_package)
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


def overture_path(out, zone=TRAIN_ZONE):
    return zone_dir(out, zone) / f"{zone}_overture.gpkg"


def test_zone_folder_holds_the_overture_roads_clipped_to_the_zone(packaged, shared_synthetic_zone):
    roads = gpd.read_file(overture_path(packaged), layer="overture_roads")
    assert roads.crs.to_string() == shared_synthetic_zone.crs
    assert list(roads.columns) == ["road_class", "geometry"]
    assert sorted(roads["road_class"]) == ["primary", "residential"]
    with rasterio.open(shared_synthetic_zone.zone_path) as zone:
        bounds = shapely.box(*zone.bounds)
    assert all(bounds.covers(g) for g in roads.geometry)
    cut = roads.loc[roads["road_class"] == "primary"].geometry.iloc[0]
    assert cut.length == pytest.approx(1000.0, abs=1.0)  # 150 px less the 50 px outside
    assert not roads.geometry.has_z.any()


def test_packaging_without_overture_removes_the_overture_layer(packaged, shared_synthetic_zone, baseline, overture, tmp_path):
    out = tmp_path / "zones"
    run_build(shared_synthetic_zone, baseline, out, "--zone", TRAIN_ZONE, "--overture", str(overture))
    assert overture_path(out).is_file()
    run_build(shared_synthetic_zone, baseline, out, "--zone", TRAIN_ZONE)
    assert not overture_path(out).exists()
    names = [ml.findtext("layername") for ml in ET.parse(project_path(out)).getroot().iter("maplayer")]
    assert "Overture roads" not in names


# --- QGIS project ---------------------------------------------------------



def project_path(out, zone=TRAIN_ZONE):
    return zone_dir(out, zone) / f"{zone}.qgs"


def test_project_layers_use_paths_relative_to_the_zone_folder(packaged):
    root = ET.parse(project_path(packaged)).getroot()
    sources = {ml.findtext("layername"): ml.findtext("datasource") for ml in root.iter("maplayer")}
    # The reasons table backs the reason list and is not in the layer tree.
    assert sorted(sources) == sorted([*PROJECT_LAYERS, "Label reasons"])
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


def test_rewriting_leaves_every_other_file_alone(zone_folders):
    folder = zone_dir(zone_folders)
    others = {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in folder.iterdir()
        if p.suffix != ".qgs"
    }

    run_rewrite(zone_folders)

    for p in folder.iterdir():
        if p.suffix != ".qgs":
            assert (p.read_bytes(), p.stat().st_mtime_ns) == others[p.name], p.name


def test_every_zone_is_rewritten_by_default_and_zone_selects_some(zone_folders):
    assert run_rewrite(zone_folders).output.count("Rewrote ") == PACKAGED_COPIES
    output = run_rewrite(zone_folders, "--zone", TRAIN_ZONE).output
    assert output.count("Rewrote ") == 1 and TRAIN_ZONE in output


def test_rewriting_an_unknown_zone_is_rejected(zone_folders):
    result = run_rewrite(zone_folders, "--zone", "Nope", expect_ok=False)
    assert result.exit_code != 0 and "Nope" in result.output


def test_a_zone_open_in_qgis_is_refused_and_the_other_projects_still_run(zone_folders):
    gpkg = zone_dir(zone_folders) / f"{TRAIN_ZONE}.gpkg"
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
    gpkg = zone_dir(zone_folders, TRAIN_ZONE) / f"{TRAIN_ZONE}.gpkg"
    with sqlite3.connect(gpkg) as con:  # a v1 package has no metadata table
        con.execute("DROP TABLE package_metadata")
        con.execute("DELETE FROM gpkg_contents WHERE table_name = 'package_metadata'")
    project = project_of(zone_folders)
    project.write_bytes(b"not overwritten")

    result = run_rewrite(zone_folders, "--zone", TRAIN_ZONE, expect_ok=False)

    assert result.exit_code == 1 and "package version 1" in result.output
    assert project.read_bytes() == b"not overwritten"
