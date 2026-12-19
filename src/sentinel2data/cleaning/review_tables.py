"""The review core's own tables: logs and state its writes keep beside the
contract layers. The packager creates them empty, so a fresh build and a
migrated package hold the same tables; the review core creates any that an
older package lacks before writing to it."""

from sentinel2data.cleaning import proposals
from sentinel2data.cleaning.contract import (
    FLAG_DELETIONS_LAYER,
    REFERENCE_COPIES_LAYER,
    REVIEW_POSITION_LAYER,
)

# table -> column definitions.
TABLES = {
    # One row per label row a flag's Apply fix deleted, with what it was.
    FLAG_DELETIONS_LAYER: "flag_fid INTEGER NOT NULL, label_fid INTEGER NOT NULL, "
    "status TEXT, reason TEXT, annotator TEXT",
    # At most one row per layer (flags, chips): the item the annotator moved to.
    REVIEW_POSITION_LAYER: "layer TEXT NOT NULL, item_fid INTEGER NOT NULL",
    # One row per reference road copied into labels through the panel, with
    # the reference layer it came from: fids are per layer.
    REFERENCE_COPIES_LAYER: "label_fid INTEGER NOT NULL, reference_layer TEXT NOT NULL, "
    "reference_fid INTEGER NOT NULL, annotator TEXT",
} | proposals.TABLES


def ensure_review_tables(con):
    """Create the review core's own tables, registered as GeoPackage
    attribute tables so GDAL and QGIS list them, if they are missing."""
    for name, columns in TABLES.items():
        con.execute(
            f'CREATE TABLE IF NOT EXISTS "{name}" '
            f"(fid INTEGER PRIMARY KEY AUTOINCREMENT, {columns})"
        )
        con.execute(
            "INSERT OR IGNORE INTO gpkg_contents (table_name, data_type, identifier) "
            "VALUES (?, 'attributes', ?)",
            (name, name),
        )
