"""The zone GeoPackage contract shared by the packager, detectors, review core
and assembler (see the KEL-5 spec and ``GLOSSARY.md``)."""
from typing import Literal, get_args

import pandas as pd

from sentinel2data.generator.config import (
    CDNGI_ROAD_CLASSIFICATION,
    OVERTURE_ROAD_CLASSIFICATION,
    flatten_classification,
)

RAW_LABELS_LAYER = "raw_labels"
LABELS_LAYER = "labels"
TILES_LAYER = "tiles"
CHIPS_LAYER = "chips"
FLAGS_LAYER = "flags"
DETECTOR_RUNS_LAYER = "detector_runs"
# Tables the review core creates on its first write (see ``review``).
FLAG_DELETIONS_LAYER = "flag_deletions"
PROPOSAL_ROWS_LAYER = "proposal_rows"
CONNECTOR_VERTICES_LAYER = "connector_vertices"
REVIEW_POSITION_LAYER = "review_position"
REFERENCE_COPIES_LAYER = "reference_copies"
# The package's own tables, with no geometry.
LABEL_REASONS_LAYER = "label_reasons"
ADDED_ROAD_CLASSES_LAYER = "added_road_classes"
PACKAGE_METADATA_LAYER = "package_metadata"
# One row: whether the category pass of this zone version is done, and who
# last set or cleared it, and when (ISO 8601, UTC). Packaged not done.
CATEGORY_PASS_LAYER = "category_pass"
CATEGORY_PASS_FIELDS = {"done": "boolean", "annotator": "string", "changed_at": "string"}
# The layers of <zone>_reference.gpkg, a separate file from the zone GeoPackage:
# the reference source's roads less the classes its raw labels leave out (what
# the detectors read), and the same roads with every class.
REFERENCE_LAYER = "reference_roads"
REFERENCE_ALL_LAYER = "reference_roads_all"
REFERENCE_LAYERS = (REFERENCE_LAYER, REFERENCE_ALL_LAYER)
# The one layer of <zone>_buildings.gpkg, at the zone folder's root and shared
# by both versions: Overture buildings clipped to the zone, review context
# only, never shipped (ADR 0006).
BUILDINGS_LAYER = "buildings"
BUILDING_FIELDS = {"id": "string", "subtype": "string", "class": "string", "height": "float64"}

# Each kept tile is split into CHIP_ROWS x CHIP_COLUMNS chips. A chip's
# ``grid_row`` and ``grid_col`` count chips from the north-west corner of the
# zone's full tile grid, kept or not: ``tile.row * CHIP_ROWS + chip_row`` and
# ``tile.col * CHIP_COLUMNS + chip_col``. ``chip`` is its name (see ``chip_name``).
CHIP_COLUMNS = 4
CHIP_ROWS = 4
CHIP_FIELDS = {
    "tile_fid": "int64",
    "chip": "string",
    "grid_row": "int64",
    "grid_col": "int64",
    "reviewed": "boolean",
    "annotator": "string",
}


def chip_place(tile_row, tile_col, index):
    """``(grid_row, grid_col)`` of chip ``index`` (0-based, from the north-west
    chip, row by row) of the tile at ``tile_row``, ``tile_col``. Takes ints or
    numpy arrays."""
    chip_row, chip_col = divmod(index, CHIP_COLUMNS)
    return tile_row * CHIP_ROWS + chip_row, tile_col * CHIP_COLUMNS + chip_col


def chip_name(grid_row: int, grid_col: int) -> str:
    """A chip's chess-board name, such as ``K17``: its column in spreadsheet
    letters (A..Z, AA, AB..) from the west, then its row number from 1 at the
    north."""
    letters = ""
    n = grid_col + 1
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return f"{letters}{grid_row + 1}"

# The road sources a zone's raw labels can come from. Each zone package holds
# one version of the zone per road label base; the other source is its reference.
LABEL_BASES = ("cdngi", "overture")


def reference_of(label_base: str) -> str:
    """The reference source of a version whose road label base is ``label_base``."""
    (other,) = (b for b in LABEL_BASES if b != label_base)
    return other


def default_label_base(zone_filename: str) -> str:
    """The road label base a fresh zone starts on: Overture for ``_Urban`` zones, where
    it maps the roads better, CDNGI otherwise."""
    return "overture" if zone_filename.endswith("_Urban") else "cdngi"

# A road's scale, the same scheme for every source, largest first. The QGIS
# plugin cannot import this module; a test pins its copies to this tuple.
ScaleClass = Literal["large", "medium", "small"]
SCALE_CLASSES: tuple[ScaleClass, ...] = get_args(ScaleClass)

# The road attribute columns raw labels carry, those of the road layers the
# ``roads`` command writes. ``scale_class`` is the road's scale, one of
# ``SCALE_CLASSES``.
ROAD_FIELDS = {
    "data_source": "string", "road_class": "string", "scale_class": "string", "buffer": "float64",
    "surface": "string",
}


# labels
LABEL_STATUSES = ("kept", "modified", "added", "deleted", "proposed")
# Label statuses that are roads now; ``deleted`` and ``proposed`` rows are not.
ROAD_STATUSES = ("kept", "modified", "added")
# The methodology's label layer standard: each status a changed row can have,
# and the reasons allowed with it. ``kept`` and ``proposed`` rows have no reason.
LABEL_REASONS = {
    # ``replaced``: a road redrawn as a new row. The old row is deleted and the
    # new one added, both with this reason.
    "added": ("gap", "additional_reference_road", "identified_satellite_road", "replaced"),
    "deleted": (
        "stub",
        "missing_reference_road",
        "invalid_car_reference_road",
        "identified_satellite_no_road",
        "duplicate",
        "replaced",
    ),
    # ``moved``: the road itself changed shape. ``misalignment``: the label is
    # off the road's position in the imagery. ``reclassified``: the category
    # pass gave the road another class.
    "modified": ("misalignment", "crossing", "moved", "reclassified"),
}

# The package format the code writes. A package with no package_metadata
# table is version 1, which had ``defect`` where v2 has ``reason``. Version 4
# names the road label base ``label_base`` where v3 named it ``basemap``.
# Version 5 adds the all-classes reference layer, ``REFERENCE_ALL_LAYER``, and
# names the reference layer of each ``reference_copies`` row. It names chips on
# the zone grid, adds the ``reclassified`` reason and the ``category_pass``
# table, and lists the small added-road class first.
PACKAGE_VERSION = 5

# flags: point or polygon locations (the QGIS project shows Point and Polygon
# rows; write single-part geometries).
FLAG_TYPES = (
    "gap",
    "stub",
    "duplicate",
    "crossing",
    "additional_reference_road",
    "missing_reference_road",
    "invalid_car_reference_road",
)
# Where a flag's evidence comes from: the labels alone, or the reference source.
FLAG_SOURCES = ("labels", "reference")


def is_reviewed(rows):
    """Per row, whether it is ``reviewed``, an empty value read as not."""
    return rows["reviewed"].astype("boolean").fillna(False).astype(bool)


def is_pending_detector_output(flags):
    """Per flag row, whether it is untouched detector output: not reviewed and
    not saved by anyone. Every review action, and QGIS whenever someone saves
    a row, stamps ``annotator``."""
    return ~is_reviewed(flags) & flags["annotator"].isna()


# Field -> pandas dtype, in layer order.
FLAG_FIELDS = {
    # Set by the detector and the same for the same suspected defect on every
    # run, so a re-run can match the flag it placed before.
    "flag_key": "string",
    "type": "string",
    "detector": "string",
    "source": "string",
    "raw_ids": "string",  # comma-separated raw_id values involved
    "proposal_fid": "Int64",  # fid of the flag's ``proposed`` row in labels, if it is a proposal
    "reviewed": "boolean",  # the annotator has seen the flag and acted on it
    "annotator": "string",
}


def parse_raw_ids(value) -> list[int]:
    """A flag's ``raw_ids`` field as ``raw_id`` values, empty when it has none."""
    if pd.isna(value) or not str(value).strip():
        return []
    return [int(r) for r in str(value).split(",")]


# A table with no geometry, one row per detector run.
DETECTOR_RUN_FIELDS = {
    "run_at": "string",  # ISO 8601, UTC
    "config": "string",  # the run's full detector config, as JSON
}

# Per road label base, the classes an annotator may give an added road; the first is
# the default. One small, one medium and one large class of the source, in that
# order, so a road drawn by hand starts small. The category pass reclassifies a
# road to the one of these with the scale it picks.
ADDED_ROAD_CLASSES = {
    "cdngi": ("Street", "Other Road", "Main Road"),
    "overture": ("residential", "unclassified", "primary"),
}
_CLASSIFICATIONS = {"cdngi": CDNGI_ROAD_CLASSIFICATION, "overture": OVERTURE_ROAD_CLASSIFICATION}

# Overture road_class -> the added-road class a copy of that Overture road
# takes in a CDNGI version's labels. Any other class is
# OVERTURE_TO_LABEL_DEFAULT.
OVERTURE_TO_LABEL_CLASS = {
    "motorway": "Main Road",
    "motorway_link": "Main Road",
    "trunk": "Main Road",
    "trunk_link": "Main Road",
    "primary": "Main Road",
    "primary_link": "Main Road",
    "secondary": "Main Road",
    "residential": "Street",
    "living_street": "Street",
}
OVERTURE_TO_LABEL_DEFAULT = "Other Road"

# CDNGI road_class -> the added-road class a copy of that CDNGI road takes in
# an Overture version's labels. Any other class is CDNGI_TO_LABEL_DEFAULT.
CDNGI_TO_LABEL_CLASS = {
    "National Freeway": "primary",
    "National Road": "primary",
    "Arterial Road": "primary",
    "Main Road": "primary",
    "Street": "residential",
}
CDNGI_TO_LABEL_DEFAULT = "unclassified"

_REFERENCE_CLASS_MAPS = {
    "cdngi": (OVERTURE_TO_LABEL_CLASS, OVERTURE_TO_LABEL_DEFAULT),
    "overture": (CDNGI_TO_LABEL_CLASS, CDNGI_TO_LABEL_DEFAULT),
}


def added_road_classes(label_base: str) -> list[tuple[str, str, float]]:
    """``(road_class, scale_class, buffer)`` of each class an added road of a
    ``label_base`` version may take, the default first."""
    scale, buffer, _ = flatten_classification(_CLASSIFICATIONS[label_base])
    return [(c, scale[c], buffer[c]) for c in ADDED_ROAD_CLASSES[label_base]]


def added_road_class(label_base: str, scale_class: ScaleClass) -> tuple[str, str, float]:
    """``(road_class, scale_class, buffer)`` of the added-road class of a
    ``label_base`` version with scale ``scale_class``."""
    for triplet in added_road_classes(label_base):
        if triplet[1] == scale_class:
            return triplet
    raise ValueError(f"scale must be one of {', '.join(SCALE_CLASSES)}, got {scale_class!r}")


def reference_label_class(
    label_base: str, reference_class: str | None
) -> tuple[str, str, float]:
    """``(road_class, scale_class, buffer)`` for a reference road of class
    ``reference_class`` copied into a ``label_base`` version's labels."""
    mapping, default = _REFERENCE_CLASS_MAPS[label_base]
    road_class = mapping.get(reference_class, default) if isinstance(reference_class, str) else default
    by_class = {c: (c, scale, buf) for c, scale, buf in added_road_classes(label_base)}
    return by_class[road_class]
