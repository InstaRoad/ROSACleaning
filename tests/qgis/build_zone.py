"""Build the zone the QGIS tests open. Runs in the repo venv, because QGIS's
Python cannot import the packager:

    python -m tests.qgis.build_zone <out>

It writes the train zone folder, packaged with a small Overture layer, to
``<out>/packaged/<zone>``, and the zone packaged with the synthetic Overture
copies of its roads, after ``detect`` on both versions, to
``<out>/zones/<zone>``. The train zone is ``_Rural``, so both open on CDNGI.
"""

import shutil
import sys
from dataclasses import replace
from pathlib import Path

import geopandas as gpd
import pyogrio
from shapely.geometry import MultiLineString

from sentinel2data.cleaning.contract import ROAD_STATUSES
from tests.sentinel2data.synthetic_zone import (
    TRAIN_ZONE,
    build_synthetic_zone,
    train_pixels,
    write_overture_dense,
)
from tests.sentinel2data.test_build_zones import (
    OVERTURE_CUT,
    OVERTURE_INSIDE,
    OVERTURE_OUTSIDE,
    OVERTURE_TRACK,
    run_build,
    zone_dir,
)
from tests.sentinel2data.test_detect import run_detect
from tests.sentinel2data.test_generate import run_generate


def build_graph_zone(out, synthetic):
    """Add a multipart road, a reversed duplicate and an internal border crossing."""
    dest = out / "graph-zones" / TRAIN_ZONE
    shutil.copytree(out / "zones" / TRAIN_ZONE, dest)
    gpkg = dest / "cdngi" / f"{TRAIN_ZONE}.gpkg"
    crossing = train_pixels([(110, 42), (120.004, 42), (135, 42)])
    interior = train_pixels([(12, 45), (25, 45)])
    additions = gpd.GeoDataFrame(
        {
            "road_class": ["Street", "Street"],
            "buffer": [5.0, 5.0],
            "status": ["added", "added"],
            "reason": ["identified_satellite_road", "identified_satellite_road"],
        },
        geometry=[MultiLineString([crossing, interior]), interior.reverse()],
        crs=synthetic.crs,
    )
    pyogrio.write_dataframe(additions, gpkg, layer="labels", append=True)
    labels = pyogrio.read_dataframe(gpkg, layer="labels")
    assert "MultiLineString" in labels.geom_type.to_list()
    saved = labels.loc[
        labels.status.isin(ROAD_STATUSES), ["road_class", "buffer", "geometry"]
    ]
    generator_roads = out / "graph-roads.parquet"
    saved.to_crs("EPSG:4326").to_parquet(generator_roads, write_covering_bbox=True)
    run_generate(replace(synthetic, roads_path=generator_roads), out / "graph-baseline")


def main(out: Path) -> None:
    synthetic = build_synthetic_zone(out / "synthetic")
    baseline = run_generate(synthetic, out / "baseline")
    overture = write_overture_dense(
        out / "overture.parquet",
        [
            ("residential", OVERTURE_INSIDE),
            ("primary", OVERTURE_CUT),
            ("primary", OVERTURE_OUTSIDE),
            ("track", OVERTURE_TRACK),
        ],
    )
    run_build(synthetic, baseline, out / "small_overture", "--overture", str(overture))
    shutil.copytree(zone_dir(out / "small_overture"), out / "packaged" / TRAIN_ZONE)
    run_build(synthetic, baseline, out / "plain")
    shutil.copytree(zone_dir(out / "plain"), out / "zones" / TRAIN_ZONE)
    run_detect(out / "zones")
    build_graph_zone(out, synthetic)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
