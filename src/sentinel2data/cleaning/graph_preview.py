"""Build training adjacency for the parent tile of a packaged review chip."""

from numbers import Integral

import pyogrio
import rasterio
from rasterio.errors import RasterioIOError
from rasterio.windows import Window
from rasterio.windows import transform as window_transform

from sentinel2data.cleaning.contract import (
    CHIPS_LAYER,
    LABELS_LAYER,
    ROAD_STATUSES,
    TILES_LAYER,
)
from sentinel2data.cleaning.packager import zone_folder_of
from sentinel2data.generator.artifacts import (
    key_nodes,
    native_adjacency,
    on_tile_border,
)
from sentinel2data.generator.helper import window_box
from sentinel2data.generator.labels import RoadGraphLabeler


class GraphWindowUnavailable(ValueError):
    """The current chip has no verifiable training window in the zone package."""


def _training_window(tile, raster) -> Window:
    """Recover the configured tile size and check the full window against the footprint."""
    grid = raster.transform
    if not (grid.a > 0 and grid.e < 0 and grid.b == grid.d == 0):
        raise GraphWindowUnavailable("The packaged Sentinel-2 grid is not north-up.")

    footprint = tile.geometry
    if footprint is None or footprint.geom_type != "Polygon" or not footprint.is_valid:
        raise GraphWindowUnavailable("The parent tile footprint is missing or invalid.")
    xmin, _, xmax, _ = footprint.bounds
    size = round((xmax - xmin) / grid.a)
    row, col = tile["row"], tile["col"]
    if not isinstance(row, Integral) or not isinstance(col, Integral):
        raise GraphWindowUnavailable("The parent tile has an invalid row or column.")
    row, col = int(row), int(col)
    if size <= 0 or not (
        0 <= row < raster.height // size and 0 <= col < raster.width // size
    ):
        raise GraphWindowUnavailable(
            "The parent tile does not fit the packaged Sentinel-2 grid."
        )

    window = Window.from_slices(
        (row * size, (row + 1) * size), (col * size, (col + 1) * size)
    )
    expected = window_box(window, grid)
    if not footprint.normalize().equals_exact(expected.normalize(), grid.a * 1e-6):
        raise GraphWindowUnavailable(
            "The parent tile footprint does not match the Sentinel-2 grid."
        )
    return window


def training_graph(gpkg, chip_fid: int | None) -> dict:
    """Return the parent tile outline and the generator's graph in map coordinates."""
    if chip_fid is None:
        raise GraphWindowUnavailable("There is no current chip.")
    chip = pyogrio.read_dataframe(
        gpkg,
        layer=CHIPS_LAYER,
        where=f"fid = {chip_fid:d}",
        columns=["tile_fid"],
        read_geometry=False,
    )
    if chip.empty:
        raise GraphWindowUnavailable("The current chip is missing from the package.")
    tile_fid = int(chip.iloc[0]["tile_fid"])
    tiles = pyogrio.read_dataframe(gpkg, layer=TILES_LAYER, where=f"fid = {tile_fid}")
    if tiles.empty or tiles.iloc[0]["status"] != "kept":
        raise GraphWindowUnavailable("The current chip has no kept parent tile.")
    tile = tiles.iloc[0]

    try:
        with rasterio.open(zone_folder_of(gpkg).s2_imagery) as raster:
            crs = raster.crs
            if crs is None or tiles.crs != crs:
                raise GraphWindowUnavailable(
                    "The parent tile and packaged Sentinel-2 grid have different CRSs."
                )
            window = _training_window(tile, raster)
            transform = window_transform(window, raster.transform)
            footprint = window_box(window, raster.transform)
    except RasterioIOError as exc:
        raise GraphWindowUnavailable(
            "The packaged Sentinel-2 raster is missing or unreadable."
        ) from exc

    statuses = ", ".join(f"'{status}'" for status in ROAD_STATUSES)
    roads = pyogrio.read_dataframe(
        gpkg,
        layer=LABELS_LAYER,
        columns=[],
        where=f"status IN ({statuses})",
        bbox=footprint.bounds,
    )
    if roads.crs != crs:
        raise GraphWindowUnavailable(
            "The saved labels and packaged Sentinel-2 grid have different CRSs."
        )
    clipped = RoadGraphLabeler._clip_roads(roads, footprint, roads.sindex)
    adjacency = native_adjacency(clipped, transform)
    keypoints = set(key_nodes(adjacency, window.width))
    indices = {node: index for index, node in enumerate(adjacency)}
    nodes = []
    edges = []
    for node, neighbours in adjacency.items():
        x, y = transform @ node
        degree = len(neighbours)
        kind = {1: "dead end", 2: "vertex"}.get(degree, "junction")
        marker = f"border {kind}" if on_tile_border(node, window.width) else kind
        nodes.append(
            {
                "x": x,
                "y": y,
                "degree": degree,
                "marker": marker,
                "keypoint": node in keypoints,
            }
        )
        i = indices[node]
        edges.extend((i, indices[other]) for other in neighbours if i < indices[other])
    return {
        "tile_id": tile["tile_id"],
        "tile_size": window.width,
        "extent": footprint.bounds,
        "nodes": nodes,
        "edges": edges,
    }
