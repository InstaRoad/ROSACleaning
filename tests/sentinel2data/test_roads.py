"""End-to-end tests of the ``roads`` command on a small raw Overture file."""

import geopandas as gpd
from shapely.geometry import LineString
from typer.testing import CliRunner

from sentinel2data.cli import app
from sentinel2data.generator.config import WGS84

# (subtype, class, subclass) of each raw Overture segment.
RAW_SEGMENTS = [
    ("road", "residential", None),
    ("road", "primary", "link"),
    ("road", "track", None),
    ("road", "living_street", None),
    ("road", "footway", "sidewalk"),
    ("road", "service", "driveway"),
    ("road", "unknown", None),
    ("rail", "standard_gauge", None),
]


def write_raw_overture(path):
    rows = [
        {
            "subtype": subtype,
            "class": road_class,
            "subclass": subclass,
            "geometry": LineString([(18.0 + i / 100, -30.0), (18.0 + i / 100, -30.01)]),
        }
        for i, (subtype, road_class, subclass) in enumerate(RAW_SEGMENTS)
    ]
    gpd.GeoDataFrame(rows, geometry="geometry", crs=WGS84).to_parquet(path)
    return path


def run_roads(*args):
    result = CliRunner().invoke(app, ["roads", *args])
    assert result.exit_code == 0, result.output + repr(result.exception)


def test_all_classes_keeps_every_road_class_with_its_class_and_subclass(tmp_path):
    raw = write_raw_overture(tmp_path / "raw.parquet")
    out = tmp_path / "overture_full.parquet"
    run_roads("--overture", str(raw), "--all-classes", "--out", str(out))

    roads = gpd.read_parquet(out)
    assert roads[["road_class", "class", "subclass"]].fillna("").values.tolist() == [
        ["residential", "residential", ""],
        ["primary_link", "primary", "link"],
        ["track", "track", ""],
        ["living_street", "living_street", ""],
        ["footway", "footway", "sidewalk"],
        ["service", "service", "driveway"],
        ["unknown", "unknown", ""],
    ]
    ignored = roads.loc[roads["class"].isin(["service", "track", "living_street"])]
    assert set(ignored["scale_class"]) == {"ignored"}
    assert set(roads["data_source"]) == {"overture"}


def test_without_all_classes_the_layer_keeps_only_car_classes(tmp_path):
    raw = write_raw_overture(tmp_path / "raw.parquet")
    out = tmp_path / "overture_dense.parquet"
    run_roads("--overture", str(raw), "--out", str(out))

    roads = gpd.read_parquet(out)
    assert roads["road_class"].tolist() == ["residential", "primary_link"]
    assert not {"class", "subclass"} & set(roads.columns)


def test_overture_roads_are_large_medium_or_small_with_links_in_medium(tmp_path):
    raw = write_raw_overture(tmp_path / "raw.parquet")
    out = tmp_path / "overture_dense.parquet"
    run_roads("--overture", str(raw), "--out", str(out))

    roads = gpd.read_parquet(out)
    assert roads[["road_class", "scale_class", "buffer"]].values.tolist() == [
        ["residential", "small", 4.0],
        ["primary_link", "medium", 8.0],
    ]


def test_all_classes_needs_a_cdngi_or_overture_source(tmp_path):
    result = CliRunner().invoke(
        app,
        [
            "roads",
            "--frst",
            str(tmp_path / "x.shp"),
            "--all-classes",
            "--out",
            str(tmp_path / "o.parquet"),
        ],
    )
    assert result.exit_code != 0
    assert "--all-classes" in result.output
    assert not (tmp_path / "o.parquet").exists()


# FEAT_TYPE of each raw CDNGI road.
RAW_CDNGI_FEAT_TYPES = ["Main Road", "On/OffRamp", "Street", "Footpath", "Track", "Slipway"]


def write_raw_cdngi(folder, province="WC"):
    """Write one provincial CDNGI GeoPackage, named as CDNGI names them."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = [
        {"FEAT_TYPE": feat, "geometry": LineString([(18.0 + i / 100, -30.0), (18.0 + i / 100, -30.01)])}
        for i, feat in enumerate(RAW_CDNGI_FEAT_TYPES)
    ]
    path = folder / f"{province}_NGI_TOPODATA_2024.gpkg"
    gpd.GeoDataFrame(rows, geometry="geometry", crs=WGS84).to_file(path, layer="TRAN_ROADS_EXP")
    return path


def test_cdngi_without_all_classes_drops_footpath_track_and_slipway(tmp_path):
    write_raw_cdngi(tmp_path / "cdngi")
    out = tmp_path / "cdngi_dense.parquet"
    run_roads("--cdngi", str(tmp_path / "cdngi"), "--out", str(out))

    roads = gpd.read_parquet(out)
    assert roads[["road_class", "scale_class"]].values.tolist() == [
        ["Main Road", "large"],
        ["On/OffRamp", "medium"],
        ["Street", "small"],
    ]


def test_cdngi_all_classes_keeps_footpath_track_and_slipway_as_ignored(tmp_path):
    write_raw_cdngi(tmp_path / "cdngi")
    out = tmp_path / "cdngi_full.parquet"
    run_roads("--cdngi", str(tmp_path / "cdngi"), "--all-classes", "--out", str(out))

    roads = gpd.read_parquet(out)
    assert roads[["road_class", "scale_class"]].values.tolist() == [
        ["Main Road", "large"],
        ["On/OffRamp", "medium"],
        ["Street", "small"],
        ["Footpath", "ignored"],
        ["Track", "ignored"],
        ["Slipway", "ignored"],
    ]
    assert set(roads["data_source"]) == {"cdngi"}


def test_cdngi_skips_macos_sidecar_files(tmp_path):
    folder = tmp_path / "cdngi"
    write_raw_cdngi(folder)
    # macOS writes AppleDouble "._<name>" files beside each file on non-Apple disks.
    (folder / "._WC_NGI_TOPODATA_2024.gpkg").write_bytes(b"\x00\x05\x16\x07 not a geopackage")
    out = tmp_path / "cdngi_dense.parquet"
    run_roads("--cdngi", str(folder), "--out", str(out))

    assert len(gpd.read_parquet(out)) == 3
