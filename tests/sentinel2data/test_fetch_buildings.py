"""The buildings cache's fill: which zones ``fetch_buildings`` fetches and what
it writes. The Overture release on S3 is never read; a local reader stands in."""

import sqlite3
from contextlib import closing

import geopandas as gpd
import pyogrio
import rasterio
import shapely

from sentinel2data.cleaning.buildings import fetch_buildings, zone_areas
from tests.sentinel2data.synthetic_zone import (
    TEST_ZONE,
    TRAIN_ZONE,
    VAL_ZONE,
    write_buildings_cache,
)
from tests.sentinel2data.test_build_zones import BUILDING_INSIDE

RELEASE = "2026-11-18.0"


class FakeRelease:
    """Hands out one building at the centre of each zone area it is asked for."""

    def __init__(self):
        self.asked = []

    def __call__(self, zone, area):
        self.asked.append(zone)
        return gpd.GeoDataFrame(
            {
                "id": [f"b_{zone}"],
                "source": ["OpenStreetMap"],
                "subtype": ["residential"],
                "class": ["house"],
                "height": [4.0],
                "num_floors": [1],
            },
            geometry=[area.centroid.buffer(0.0001)],
            crs="EPSG:4326",
        )


def cached_zones(cache):
    with closing(sqlite3.connect(cache)) as con:
        return sorted(
            zone
            for (zone,) in con.execute("SELECT DISTINCT zone FROM overture_buildings")
        )


def test_zones_already_in_the_cache_are_skipped_and_the_rest_appended(tmp_path):
    cache = write_buildings_cache(
        tmp_path / "cache.gpkg", [("old", BUILDING_INSIDE)], zone=TRAIN_ZONE
    )
    pyogrio.write_dataframe(
        gpd.GeoDataFrame({"a": [1]}, geometry=[shapely.Point(0, 0)], crs=4326),
        cache,
        layer="other",
        driver="GPKG",
    )
    release = FakeRelease()
    areas = {
        name: shapely.box(25.0 + i, -34.0, 25.1 + i, -33.9)
        for i, name in enumerate((TRAIN_ZONE, VAL_ZONE))
    }

    fetched = fetch_buildings(cache, areas, release, release=RELEASE)

    assert release.asked == [VAL_ZONE] and fetched == [VAL_ZONE]
    assert cached_zones(cache) == sorted([TRAIN_ZONE, VAL_ZONE])
    buildings = gpd.read_file(cache, layer="overture_buildings").set_index("id")
    assert buildings.crs == "EPSG:3857"
    assert sorted(buildings.index) == ["b_" + VAL_ZONE, "old"]
    new = buildings.loc["b_" + VAL_ZONE]
    assert [new["zone"], new["urbanisation"], new["release"]] == [
        VAL_ZONE,
        "Urban",
        RELEASE,
    ]
    assert "other" in {name for name, _ in pyogrio.list_layers(cache)}

    fetch_buildings(
        cache, areas, release, release=RELEASE
    )  # a second run fetches nothing

    assert release.asked == [VAL_ZONE]


def test_a_missing_cache_is_created(tmp_path):
    release = FakeRelease()

    fetch_buildings(
        tmp_path / "new.gpkg",
        {TRAIN_ZONE: shapely.box(25.0, -34.0, 25.1, -33.9)},
        release,
        release=RELEASE,
    )

    assert cached_zones(tmp_path / "new.gpkg") == [TRAIN_ZONE]


def test_a_zones_area_is_its_whole_cog_footprint_in_wgs84(
    shared_synthetic_zone, baseline
):
    # Packaging clips buildings to the zone COG, dropped and edge tiles too.
    with rasterio.open(shared_synthetic_zone.zone_path) as src:
        footprint = (
            gpd.GeoSeries([shapely.box(*src.bounds)], crs=src.crs)
            .to_crs(4326)
            .iloc[0]
        )

    areas = zone_areas(baseline)

    assert sorted(areas) == sorted([TRAIN_ZONE, VAL_ZONE, TEST_ZONE])
    # Equal but for where reprojection bends the edges.
    gap = areas[TRAIN_ZONE].symmetric_difference(footprint).area
    assert gap < 1e-3 * footprint.area
    assert sorted(zone_areas(baseline, [VAL_ZONE])) == [VAL_ZONE]
