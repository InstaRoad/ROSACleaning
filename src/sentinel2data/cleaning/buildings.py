"""Overture buildings: review context in each zone, never shipped (ADR 0006).

The buildings cache is a GeoPackage whose ``overture_buildings`` layer holds
Overture buildings in EPSG:3857, each tagged with the zone it was fetched for.
``fetch-buildings`` fills it from the public Overture release; ``build-zones``
and ``migrate-zones`` read it with a bounding-box filter (it holds millions of
buildings, so it is never read whole) and write each zone's
``<zone>_buildings.gpkg`` with ``write_zone_buildings``.
"""

import json
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import rasterio
import shapely

from sentinel2data.cleaning.contract import BUILDING_FIELDS, BUILDINGS_LAYER
from sentinel2data.generator.config import DatasetPaths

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
        cache,
        layer=CACHE_LAYER,
        bbox=bbox,
        columns=[f for f in BUILDING_FIELDS if f in present],
    )
    found = found.to_crs(crs)
    found = found[~found["id"].duplicated()]
    found = found.set_geometry(shapely.intersection(found.geometry.values, footprint))
    found = found[
        found.geom_type.isin(["Polygon", "MultiPolygon"]) & ~found.geometry.is_empty
    ]
    if found.empty:
        _warn(
            f"no buildings for {zone_name} in {cache}; it gets an empty buildings layer."
        )
        return _empty(crs)
    found = found.reset_index(drop=True)
    return gpd.GeoDataFrame(
        {
            name: found[name].astype(dtype)
            if name in found
            else pd.Series(pd.NA, index=found.index, dtype=dtype)
            for name, dtype in BUILDING_FIELDS.items()
        },
        geometry=found.geometry.values,
        crs=crs,
    )


def write_zone_buildings(buildings: gpd.GeoDataFrame, out_path) -> Path:
    """Write ``buildings`` as the ``BUILDINGS_LAYER`` of a fresh GeoPackage at ``out_path``."""
    out_path = Path(out_path)
    out_path.unlink(missing_ok=True)
    pyogrio.write_dataframe(
        buildings,
        out_path,
        layer=BUILDINGS_LAYER,
        driver="GPKG",
        geometry_type="MultiPolygon",
        promote_to_multi=True,
    )
    return out_path


# --- filling the cache --------------------------------------------------------

# The fields of the cache's ``overture_buildings`` layer, as fetched.
CACHE_FIELDS = {
    "id": "string",
    "zone": "string",
    "urbanisation": "string",
    "source": "string",
    "subtype": "string",
    "class": "string",
    "height": "float64",
    "num_floors": "Int64",
    "release": "string",
}
# What a release reader hands back for one zone, in EPSG:4326.
FETCHED_FIELDS = ("id", "source", "subtype", "class", "height", "num_floors")


def zone_areas(
    dataset_dir, zones: Sequence[str] | None = None
) -> dict[str, shapely.Polygon]:
    """Zone filename -> its whole tile grid in EPSG:4326, from the baseline's
    tile-status tables, for ``zones`` or every zone in it. The grid holds
    every tile position, dropped and edge tiles too, so it covers the zone COG
    that packaging clips each zone's buildings to."""
    areas = {}
    for path in sorted(DatasetPaths(dataset_dir).tile_status_dir.glob("*.parquet")):
        if zones and path.stem not in zones:
            continue
        tiles = gpd.read_parquet(path)
        if not tiles.empty:
            areas[path.stem] = tiles.to_crs(4326).union_all()
    return areas


def cached_zones(cache) -> set[str]:
    """The zones the cache at ``cache`` already holds buildings for."""
    if not Path(cache).is_file():
        return set()
    with closing(sqlite3.connect(cache)) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?", (CACHE_LAYER,)
        ).fetchone():
            return set()
        return {
            zone
            for (zone,) in con.execute(f'SELECT DISTINCT zone FROM "{CACHE_LAYER}"')
        }


ReleaseReader = Callable[[str, shapely.Polygon], gpd.GeoDataFrame]


def fetch_buildings(
    cache, areas: Mapping[str, shapely.Polygon], read: ReleaseReader, *, release: str
) -> list[str]:
    """Add the buildings of each zone in ``areas`` that ``cache`` does not
    hold yet, one zone at a time, so an interrupted run resumes where it
    stopped. ``read(zone, area)`` gives the buildings that intersect ``area``
    (EPSG:4326) with the ``FETCHED_FIELDS``. Returns the zones fetched.

    Each zone is one append, written in one transaction, so a zone is in the
    cache whole or not at all. A zone with no buildings is not recorded and is
    asked for again next run."""
    cache = Path(cache)
    done = cached_zones(cache)
    todo = [zone for zone in areas if zone not in done]
    print(f"{len(done)} zone(s) already in {cache}, {len(todo)} to fetch", flush=True)
    fetched = []
    for i, zone in enumerate(todo, start=1):
        found = read(zone, areas[zone])
        if found.empty:
            _warn(f"no buildings found for {zone} in release {release}.")
            continue
        frame = gpd.GeoDataFrame(
            {
                **{name: found[name] for name in FETCHED_FIELDS},
                "zone": zone,
                "urbanisation": zone.rsplit("_", 1)[-1],
                "release": release,
            },
            geometry=found.geometry.values,
            crs=found.crs,
        )
        frame = (
            frame[[*CACHE_FIELDS, "geometry"]].astype(CACHE_FIELDS).to_crs(CACHE_CRS)
        )
        pyogrio.write_dataframe(
            frame,
            cache,
            layer=CACHE_LAYER,
            driver="GPKG",
            geometry_type="MultiPolygon",
            promote_to_multi=True,
            append=cache.is_file()
            and CACHE_LAYER in {name for name, _ in pyogrio.list_layers(cache)},
        )
        fetched.append(zone)
        print(f"[{i}/{len(todo)}] {zone}: {len(frame)} buildings", flush=True)
    return fetched


# The public Overture release, read anonymously.
OVERTURE_BUCKET = "overturemaps-us-west-2"
OVERTURE_REGION = "us-west-2"
SOUTH_AFRICA_BBOX = (16.4, -34.9, 33.0, -22.0)  # minx, miny, maxx, maxy
Bounds = tuple[float, float, float, float]  # minx, miny, maxx, maxy


def _overlaps(a: Bounds, b: Bounds) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _s3():
    from pyarrow.fs import S3FileSystem

    return S3FileSystem(anonymous=True, region=OVERTURE_REGION)


def latest_overture_release() -> str:
    """The newest release in the Overture bucket, such as ``2026-11-18.0``."""
    from pyarrow.fs import FileSelector, FileType

    infos = _s3().get_file_info(FileSelector(f"{OVERTURE_BUCKET}/release/"))
    return max(i.base_name for i in infos if i.type == FileType.Directory)


class OvertureBuildings:
    """A ``ReleaseReader`` over one Overture release's buildings GeoParquet.

    Only the files whose extent overlaps the zone are scanned, and within them
    the ``bbox`` statistics let Arrow skip row groups outside the zone's
    bounding box. File extents come from the files' footers, read once and
    kept in ``extents`` (a JSON file) for later runs."""

    def __init__(self, release: str, extents: Path):
        self.fs = _s3()
        self.base = f"{OVERTURE_BUCKET}/release/{release}/theme=buildings/type=building"
        self.files = self._file_extents(Path(extents))

    def _file_extents(self, cache: Path) -> dict[str, Bounds]:
        if cache.is_file():
            return {
                path: tuple(bounds)
                for path, bounds in json.loads(cache.read_text()).items()
            }
        from pyarrow.fs import FileSelector, FileType

        paths = sorted(
            i.path
            for i in self.fs.get_file_info(FileSelector(self.base))
            if i.type == FileType.File
        )
        with ThreadPoolExecutor(32) as pool:
            extents = dict(zip(paths, pool.map(self._extent, paths)))
        keep = {
            path: bounds
            for path, bounds in extents.items()
            if _overlaps(bounds, SOUTH_AFRICA_BBOX)
        }
        cache.write_text(json.dumps(keep))
        return keep

    def _extent(self, path: str) -> Bounds:
        """The file's extent, from its footer."""
        import pyarrow.parquet as pq

        last = None
        for _ in range(3):
            try:
                return _footer_extent(pq.read_metadata(path, filesystem=self.fs))
            except OSError as exc:  # a transient S3 error
                last = exc
        raise RuntimeError(f"Could not read {path}") from last

    def __call__(self, zone: str, area: shapely.Polygon) -> gpd.GeoDataFrame:
        import pyarrow.compute as pc
        import pyarrow.dataset as ds

        minx, miny, maxx, maxy = area.bounds
        paths = [
            path
            for path, bounds in self.files.items()
            if _overlaps(bounds, area.bounds)
        ]
        empty = gpd.GeoDataFrame(
            {name: [] for name in FETCHED_FIELDS}, geometry=[], crs=4326
        )
        if not paths:
            return empty
        in_box = (
            (pc.field("bbox", "xmin") <= maxx)
            & (pc.field("bbox", "xmax") >= minx)
            & (pc.field("bbox", "ymin") <= maxy)
            & (pc.field("bbox", "ymax") >= miny)
        )
        table = ds.dataset(paths, filesystem=self.fs, format="parquet").to_table(
            columns=[
                "id",
                "geometry",
                "sources",
                "subtype",
                "class",
                "height",
                "num_floors",
            ],
            filter=in_box,
        )
        geometry = shapely.force_2d(
            shapely.from_wkb(table["geometry"].to_numpy(zero_copy_only=False))
        )
        frame = gpd.GeoDataFrame(
            {
                "id": table["id"].to_pylist(),
                "source": [_first_dataset(s) for s in table["sources"].to_pylist()],
                "subtype": table["subtype"].to_pylist(),
                "class": table["class"].to_pylist(),
                "height": table["height"].to_pylist(),
                "num_floors": table["num_floors"].to_pylist(),
            },
            geometry=geometry,
            crs=4326,
        )
        frame = gpd.GeoDataFrame(
            frame[frame.intersects(area) & ~frame["id"].duplicated()]
        )
        return frame if not frame.empty else empty


def _first_dataset(sources) -> str | None:
    """The dataset an Overture building's first source names, such as ``OpenStreetMap``."""
    return next((s.get("dataset") for s in sources or () if isinstance(s, dict)), None)


def _footer_extent(meta) -> Bounds:
    """A GeoParquet file's extent from its row groups' ``bbox`` statistics;
    the whole world when they are missing."""
    columns = {meta.schema.column(j).path: j for j in range(meta.num_columns)}
    lows, highs = {}, {}
    for name in ("xmin", "ymin", "xmax", "ymax"):
        stats = [
            meta.row_group(r).column(columns[f"bbox.{name}"]).statistics
            for r in range(meta.num_row_groups)
        ]
        if not stats or any(s is None or not s.has_min_max for s in stats):
            return (-180.0, -90.0, 180.0, 90.0)
        lows[name], highs[name] = min(s.min for s in stats), max(s.max for s in stats)
    return (lows["xmin"], lows["ymin"], highs["xmax"], highs["ymax"])
