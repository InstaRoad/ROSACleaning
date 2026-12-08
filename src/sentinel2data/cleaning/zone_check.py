"""The label layer standard's status and reason rule, which ``migrate-zones``,
``check-zones`` (run before hand-back) and the assembler share, and the
hand-back check of a whole zone folder.

Each problem names the label fid, the rule it breaks, and a point on the row's
line in the zone CRS, so the annotator can find the row in QGIS.
"""

from pathlib import Path

import pandas as pd
import pyogrio
import shapely

from sentinel2data.cleaning.contract import (
    LABEL_REASONS,
    LABEL_STATUSES,
    LABELS_LAYER,
    PACKAGE_VERSION,
)
from sentinel2data.cleaning.packager import (
    LabelBaseUnset,
    ZoneFolder,
    is_open_elsewhere,
    package_label_base,
    package_version,
)

ALL_REASONS = frozenset(r for reasons in LABEL_REASONS.values() for r in reasons)
# Reasons an older package version allowed and no version step can translate,
# with what the annotator should know about each.
REMOVED_REASONS = {
    "parallel_lines": "removed in package version 3; give the row another reason or none",
}


def reason_problems(labels: pd.DataFrame) -> list[str]:
    """One problem per row of ``labels`` whose status is not a label status, or
    whose reason its status does not allow. ``labels`` is indexed by fid and
    holds ``status``, ``reason`` and a ``geometry`` column of shapely
    geometries or None. A changed row may have no reason: v1 had no legal
    value for most modified rows."""
    problems = []
    rows = labels.sort_index()
    for fid, status, reason, geometry in zip(
        rows.index.tolist(), rows["status"].tolist(), rows["reason"].tolist(), rows["geometry"].tolist()
    ):
        problems += [f"label fid {fid}: {problem}{_at(geometry)}" for problem in _row_problems(status, reason)]
    return problems


def _row_problems(status, reason) -> list[str]:
    # A removed reason is listed whatever the status, so every such row is named.
    removed = [] if _missing(reason) or reason not in REMOVED_REASONS else [
        f"illegal reason: {reason!r} on a {status} row was {REMOVED_REASONS[reason]}"
    ]
    if status not in LABEL_STATUSES:
        return [f"illegal status: {status!r}; the statuses are {', '.join(LABEL_STATUSES)}", *removed]
    if removed or _missing(reason):
        return removed
    return [problem] if (problem := _pair_problem(status, reason)) else []


def _pair_problem(status, reason) -> str | None:
    if reason not in ALL_REASONS:
        return f"illegal reason: {reason!r} is not in the label layer standard"
    allowed = LABEL_REASONS.get(status)
    if allowed is None:
        return f"illegal status/reason pair: {status} with reason {reason!r}; {status} rows have none"
    if reason not in allowed:
        return f"illegal status/reason pair: {status} with reason {reason!r}; {status} allows {', '.join(allowed)}"
    return None


def _at(geometry) -> str:
    if geometry is None or shapely.is_empty(geometry):
        return ""
    x, y = shapely.get_coordinates(geometry.representative_point())[0]
    return f" (at {x:.1f}, {y:.1f})"


def check_zone(gpkg) -> list[str]:
    """What stops the zone GeoPackage ``gpkg`` being handed back: QGIS still
    holding it open, a package version other than the code's, or labels that
    break the status and reason rule."""
    gpkg = Path(gpkg)
    if is_open_elsewhere(gpkg):
        return [f"{gpkg.name} is open in another program (it has a -wal file); save your edits and quit QGIS"]
    version = package_version(gpkg)
    if version != PACKAGE_VERSION:
        return [f"package version {version}, but this code checks version {PACKAGE_VERSION}; migrate the zone first"]
    labels = pyogrio.read_dataframe(gpkg, layer=LABELS_LAYER, columns=["status", "reason"], fid_as_index=True)
    return reason_problems(labels)


def _missing(value) -> bool:
    return value is None or bool(pd.isna(value))


def check_zone_folder(folder: ZoneFolder) -> list[str]:
    """What stops the zone folder being handed back: no road label base chosen, a
    package from before the road label base choice, a missing project, imagery or
    reference file, a version whose GeoPackage records another road label base, or
    what ``check_zone`` finds in either version. Hand-back returns the whole
    folder, so both versions must pass, though only the one the ``label_base``
    file names is published."""
    if folder.flat_gpkg.is_file():
        return [f"{folder.flat_gpkg.name} is a package from before the road label base choice; migrate the zone first"]
    problems = [f"no {path.name}" for path in (folder.project, folder.s2_imagery) if not path.is_file()]
    try:
        folder.read_label_base()
    except LabelBaseUnset as exc:
        problems.append(str(exc))
    for version in folder.versions:
        if not version.reference.is_file():
            problems.append(f"{version.label_base}: no {version.reference.name}")
        if not version.gpkg.is_file():
            problems.append(f"{version.label_base}: no {version.gpkg.name}")
            continue
        found = check_zone(version.gpkg)
        recorded = None if found else package_label_base(version.gpkg)
        if recorded not in (None, version.label_base):
            found.append(f"its GeoPackage records road label base {recorded!r}")
        problems += [f"{version.label_base}: {problem}" for problem in found]
    return problems
