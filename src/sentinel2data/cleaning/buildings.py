"""Overture buildings: review context in each zone, never shipped (ADR 0006).

The buildings cache is a GeoPackage whose ``overture_buildings`` layer holds
Overture buildings in EPSG:3857, each tagged with the zone it was fetched for.
``fetch-buildings`` fills it from the public Overture release; ``build-zones``
and ``migrate-zones`` read it with a bounding-box filter (it holds millions of
buildings, so it is never read whole) and write each zone's
``<zone>_buildings.gpkg`` with ``write_zone_buildings``.
"""
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import rasterio
import shapely

from sentinel2data.cleaning.contract import BUILDING_FIELDS, BUILDINGS_LAYER

CACHE_LAYER = "overture_buildings"
CACHE_CRS = "EPSG:3857"


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


def _empty(crs) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {name: pd.Series([], dtype=dtype) for name, dtype in BUILDING_FIELDS.items()},
        geometry=gpd.GeoSeries([], crs=crs),
    )


def zone_buildings(cache: Path | None, cog_path, zone_name: str) -> gpd.GeoDataFrame:
    """The buildings of ``cache`` clipped to the footprint of the zone COG at
    ``cog_path``, in the zone's CRS, with the ``BUILDING_FIELDS``. With no
    cache, or none of its buildings in the zone, an empty frame and a warning."""
    with rasterio.open(cog_path) as src:
        crs, bounds = src.crs, tuple(src.bounds)
    if cache is None or not Path(cache).is_file():
        where = "" if cache is None else f" at {cache}"
        _warn(f"no buildings cache{where}; {zone_name} gets an empty buildings layer.")
        return _empty(crs)
    footprint = shapely.box(*bounds)
    bbox = tuple(gpd.GeoSeries([footprint], crs=crs).to_crs(CACHE_CRS).total_bounds)
    present = pyogrio.read_info(cache, layer=CACHE_LAYER)["fields"]
    found = pyogrio.read_dataframe(
        cache, layer=CACHE_LAYER, bbox=bbox, columns=[f for f in BUILDING_FIELDS if f in present],
    )
    found = found.to_crs(crs).drop_duplicates("id")
    found = found.set_geometry(shapely.intersection(found.geometry.values, footprint))
    found = found[found.geom_type.isin(["Polygon", "MultiPolygon"]) & ~found.geometry.is_empty]
    if found.empty:
        _warn(f"no buildings for {zone_name} in {cache}; it gets an empty buildings layer.")
        return _empty(crs)
    return gpd.GeoDataFrame(
        {
            name: found[name].astype(dtype) if name in found else pd.Series(pd.NA, index=found.index, dtype=dtype)
            for name, dtype in BUILDING_FIELDS.items()
        },
        geometry=found.geometry.values,
        crs=crs,
    ).reset_index(drop=True)


def write_zone_buildings(buildings: gpd.GeoDataFrame, out_path) -> Path:
    """Write ``buildings`` as the ``BUILDINGS_LAYER`` of a fresh GeoPackage at ``out_path``."""
    out_path = Path(out_path)
    out_path.unlink(missing_ok=True)
    pyogrio.write_dataframe(
        buildings, out_path, layer=BUILDINGS_LAYER, driver="GPKG", geometry_type="MultiPolygon",
        promote_to_multi=True,
    )
    return out_path
