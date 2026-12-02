"""The zone GeoPackage contract shared by the packager, detectors, review core
and assembler (see the KEL-5 spec and ``GLOSSARY.md``)."""
import pandas as pd

from sentinel2data.generator.config import CDNGI_ROAD_CLASSIFICATION, flatten_classification

RAW_LABELS_LAYER = "raw_labels"
LABELS_LAYER = "labels"
TILES_LAYER = "tiles"
FLAGS_LAYER = "flags"
DETECTOR_RUNS_LAYER = "detector_runs"
# Tables the review core creates on its first write (see ``review``).
FLAG_DELETIONS_LAYER = "flag_deletions"
PROPOSAL_ROWS_LAYER = "proposal_rows"
CONNECTOR_VERTICES_LAYER = "connector_vertices"
REVIEW_POSITION_LAYER = "review_position"
# The package's own tables, with no geometry.
LABEL_REASONS_LAYER = "label_reasons"
PACKAGE_METADATA_LAYER = "package_metadata"
# The one layer of <zone>_overture.gpkg, a separate file from the zone GeoPackage.
OVERTURE_LAYER = "overture_roads"

# labels
LABEL_STATUSES = ("kept", "modified", "added", "deleted", "proposed")
# Label statuses that are roads now; ``deleted`` and ``proposed`` rows are not.
ROAD_STATUSES = ("kept", "modified", "added")
# The methodology's label layer standard: each status a changed row can have,
# and the reasons allowed with it. ``kept`` and ``proposed`` rows have no reason.
LABEL_REASONS = {
    "added": (
        "gap",
        "additional_overture_road",
        "identified_satellite_road",
        "temporally_added",
        "parallel_lines",
    ),
    "deleted": (
        "stub",
        "missing_overture_road",
        "invalid_car_overture_road",
        "identified_satellite_no_road",
        "duplicate",
        "temporally_removed",
        "parallel_lines",
    ),
    "modified": ("misalignment", "crossing", "parallel_lines"),
}

# The package format the code writes. A package with no package_metadata
# table is version 1, which had ``defect`` where v2 has ``reason``.
PACKAGE_VERSION = 2

# flags: point or polygon locations (the QGIS project shows Point and Polygon
# rows; write single-part geometries).
FLAG_TYPES = (
    "gap",
    "stub",
    "duplicate",
    "crossing",
    "additional_overture_road",
    "missing_overture_road",
    "invalid_car_overture_road",
)
# Where a flag's evidence comes from: the labels alone, or the second source.
FLAG_SOURCES = ("labels", "overture")
PENDING = "pending"
FLAG_DECISIONS = (PENDING, "real", "not_defect", "needs_qgis")



def is_pending_detector_output(flags):
    """Per flag row, whether it is pending detector output: ``pending`` and not
    saved by anyone. QGIS stamps ``annotator`` whenever someone saves a row."""
    return flags["decision"].eq(PENDING).fillna(False).astype(bool) & flags["annotator"].isna()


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
    "decision": "string",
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

# Classes an annotator may give an added road; the first is the default.
ADDED_ROAD_CLASSES = ("Other Road", "Main Road", "Street")

ROAD_SCALE, ROAD_BUFFER, _ = flatten_classification(CDNGI_ROAD_CLASSIFICATION)
