"""Dataset constants. Each is defined here once; the generator imports them."""

import re
from dataclasses import dataclass
from typing import Literal

# Version of the dataset contract this package describes. See the semver rules
# on the contract spec page.
CONTRACT_VERSION = "1.1.0"

# SPDX identifier of the licence every dataset is released under. Overture and
# OpenStreetMap roads are ODbL, so their geometry in the labels makes the
# dataset an ODbL derivative database (ADR 0004).
LICENCE = "ODbL-1.0"

# Bands of a zone COG, in order. Zone COGs name some bands differently (``B4``
# for ``B4_R``), so these names map onto the bands by position.
SOURCE_BANDS = (
    "B4_R", "B3_G", "B2_B", "B8_NIR", "B5", "B6", "B7", "B8A", "B11", "B12",
    "VV_ascending", "VH_ascending", "VV_descending", "VH_descending",
    "elevation", "slope", "aspect",
    "esa_urban_10m", "gisa_urban_10m", "wsf_urban_10m",
)  # fmt: skip

# Source bands the generator drops from the written tiles.
S1_DESCENDING_BANDS = ("VV_descending", "VH_descending")

# CLAHE + gamma stretch of B4_R, B3_G, B2_B, appended after the source bands.
ENHANCED_RGB_BANDS = ("B4_R_enhanced", "B3_G_enhanced", "B2_B_enhanced")

# Band order of every written tile: the kept source bands, then the enhanced RGB. 21 bands.
BANDS = (
    tuple(b for b in SOURCE_BANDS if b not in S1_DESCENDING_BANDS) + ENHANCED_RGB_BANDS
)

# Tile edge in pixels that a production dataset is cut at. A dataset states
# its own tile size in its manifest; the golden fixture uses smaller tiles.
TILE_SIZE = 512

# Ground size of one pixel, in metres.
PIXEL_SIZE = 10.0

# Every artifact of a tile is in the WGS 84 / UTM CRS of the tile's zone
# (EPSG:326xx north, EPSG:327xx south), and the metadata ``crs`` column names it.
CRS_RULE = "zone_utm"


@dataclass(frozen=True)
class Artifact:
    """One of the five files written per tile."""

    folder: str  # per-split folder holding one such file per tile
    extension: str
    format: Literal["geotiff", "geoparquet", "pickle"]
    column: str  # metadata table column holding the file's path
    dtype: str | None = None  # raster pixel dtype
    values: tuple[int, ...] | None = None  # the only pixel values a raster may hold


ARTIFACTS = (
    Artifact("imagery", ".tif", "geotiff", "image_path", dtype="float32"),
    Artifact("masks_raster", ".tif", "geotiff", "mask_path", dtype="uint8", values=(0, 1)),
    Artifact("masks_graph", ".parquet", "geoparquet", "mask_graph_path"),
    Artifact("mask_adj_graphs", ".pkl", "pickle", "mask_adj_graph_path"),
    Artifact("mask_keypoints", ".tif", "geotiff", "mask_keypoint_path", dtype="uint8", values=(0, 255)),
)

# Per-split folders, one per tile artifact. Each holds one file per tile.
TILE_SUBDIRS = tuple(a.folder for a in ARTIFACTS)

# A tile is named after its zone and its row and column in the zone's tile grid.
TILE_STEM_RE = re.compile(r"^(?P<zone>.+)_r(?P<row>\d+)_c(?P<col>\d+)$")


def tile_stem(zone_filename: str, row: int, col: int) -> str:
    """File stem of the tile at ``row``, ``col`` of zone ``zone_filename``."""
    return f"{zone_filename}_r{row}_c{col}"


# Graph nodes this close (px) to a tile edge are border nodes, not keypoints.
BORDER_EPS = 1.0
# Half-width (px) of the square drawn per keypoint in the keypoint raster.
KEYPOINT_RADIUS = 1

# What happened to each tile position of a zone.
TILE_STATUSES = ("kept", "dropped_no_road", "dropped_nan", "untiled")

# Column types of the metadata table and split CSVs. ``geometry`` is WKB.
ColumnType = Literal["int", "float", "str", "str_list", "geometry"]

# Required columns of ``metadata.parquet``, in the order the generator writes
# them. Producers may add columns; consumers ignore the ones they do not know.
METADATA_COLUMNS: dict[str, ColumnType] = {
    "image_id": "int",
    "zone_name": "str",
    "image_path": "str",
    "mask_path": "str",
    "mask_graph_path": "str",
    "mask_adj_graph_path": "str",
    "mask_keypoint_path": "str",
    "road_pixels": "int",
    "road_density": "float",  # road pixels / tile pixels
    "road_density_classification": "str",  # Low, Medium, High (Jenks) or Empty
    "urbanisation_classification": "str",
    "biome": "str",
    "satellite_image_dates": "str_list",
    "split_set": "str",
    "crs": "str",
    "tile_bounding_geometry": "geometry",  # WGS 84 footprint
    "tile_size": "int",
    "band_count": "int",
    "spatial_resolution": "float",
}

# Required columns of each ``splits/<split>.csv``.
SPLIT_COLUMNS: dict[str, ColumnType] = {
    "image_id": "int",
    "zone_name": "str",
    "split_set": "str",
    "image_path": "str",
    "mask_path": "str",
    "mask_graph_path": "str",
    "mask_adj_graph_path": "str",
    "mask_keypoint_path": "str",
    "road_density": "float",
    "biome": "str",
    "urbanisation_classification": "str",
}

# Required columns of each graph parquet (``masks_graph``), a GeoParquet of the
# road lines clipped to the tile, in the tile's CRS.
GRAPH_COLUMNS: dict[str, ColumnType] = {
    "road_class": "str",
    "buffer": "float",  # half-width in metres the line was drawn with
    "geometry": "geometry",
}
