"""Dataset constants. Each is defined here once; the generator imports them."""

import re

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

# Tile edge in pixels.
TILE_SIZE = 512

# Per-split folders, one per tile artifact. Each holds one file per tile.
TILE_SUBDIRS = (
    "imagery",
    "masks_raster",
    "masks_graph",
    "mask_adj_graphs",
    "mask_keypoints",
)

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
