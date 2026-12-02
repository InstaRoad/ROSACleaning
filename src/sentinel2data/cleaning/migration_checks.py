"""The checks ``migrate-zones`` runs on the labels and tiles it carries over,
before it writes anything.

``check_carried`` returns problems, which refuse the zone, and warnings,
which are listed but do not stop the run. Each one names the label fid or the
tile fid, or the ``raw_id`` when no row is left to name, and the rule it
breaks. It also returns the single ``kept`` rows whose geometry differs from
their raw road, with the raw geometry each is reverted to.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import pandas as pd
import shapely

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.contract import LABEL_REASONS, LABEL_STATUSES
from sentinel2data.cleaning.proposals import ON_ROAD_M

# A split piece may be this far off its raw line, and the pieces may overlap
# or leave a gap of this much along it, in metres.
SPLIT_TOLERANCE_M = 0.5
# Statuses of rows that stand for a raw road, so need a raw_id that exists.
# ``added`` rows are new roads and ``proposed`` rows are detector connectors.
RAW_ROAD_STATUSES = ("kept", "modified", "deleted")
ALL_REASONS = frozenset(r for reasons in LABEL_REASONS.values() for r in reasons)


@dataclass
class CarryCheck:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # label fid -> the raw geometry blob its kept row is reverted to
    reverted: dict[int, bytes] = field(default_factory=dict)


def check_carried(
    labels: pd.DataFrame,
    raw: pd.DataFrame,
    tiles: pd.DataFrame,
    rebuilt_tiles: dict[str, str | None],
    geometry: str,
) -> CarryCheck:
    """Check the carried ``labels`` against the old package's ``raw`` labels
    and the carried ``tiles`` against the rebuild's tile_id -> status.
    ``labels`` and ``raw`` hold GeoPackage geometry blobs in ``geometry``;
    ``labels`` and ``tiles`` are indexed by fid."""
    check = CarryCheck()
    raw_lines = {
        int(r): gpkg_geometry.decode(blob)
        for r, blob in zip(raw["raw_id"], raw[geometry])
    }
    raw_blobs = {int(r): blob for r, blob in zip(raw["raw_id"], raw[geometry])}

    lines: dict[int, shapely.LineString] = {}
    rows_of: dict[int, list[int]] = defaultdict(list)
    rows = labels.sort_index()
    for fid, status, reason, raw_id, blob in zip(
        rows.index.tolist(),
        rows["status"].tolist(),
        rows["reason"].tolist(),
        rows["raw_id"].tolist(),
        rows[geometry].tolist(),
    ):
        check.problems += _status_reason_problems(fid, status, reason)
        if status in RAW_ROAD_STATUSES:
            if _missing(raw_id):
                check.problems.append(
                    f"label fid {fid}: illegal raw_id: {status} row with no raw_id"
                )
            elif int(raw_id) not in raw_lines:
                check.problems.append(
                    f"label fid {fid}: illegal raw_id: {status} row with raw_id {int(raw_id)}, which raw_labels lacks"
                )
        if not _missing(raw_id):
            rows_of[int(raw_id)].append(fid)
        line = _line(blob)
        if isinstance(line, str):
            check.problems.append(f"label fid {fid}: bad geometry: {line}")
        else:
            lines[fid] = line

    for raw_id in sorted(set(raw_lines) - set(rows_of)):
        check.problems.append(
            f"raw_id {raw_id}: removed raw road: no row left in labels; restore it in QGIS and mark it deleted"
        )

    for raw_id, fids in rows_of.items():
        if raw_id not in raw_lines or any(fid not in lines for fid in fids):
            continue
        if len(fids) > 1:
            check.problems += _split_problems(
                raw_id, raw_lines[raw_id], {fid: lines[fid] for fid in fids}
            )
        elif labels.at[fids[0], "status"] == "kept" and not _same_shape(
            lines[fids[0]], raw_lines[raw_id]
        ):
            (fid,) = fids
            check.warnings.append(
                f"label fid {fid}: kept row differs from raw_id {raw_id} ({lines[fid].length:.0f} m, raw "
                f"{shapely.length(raw_lines[raw_id]):.0f} m); reverted to the raw geometry"
            )
            check.reverted[fid] = raw_blobs[raw_id]

    split_fids = {fid for fids in rows_of.values() if len(fids) > 1 for fid in fids}
    for fid, status, annotator in zip(
        labels.index, labels["status"], labels["annotator"]
    ):
        if (status in LABEL_REASONS or fid in split_fids) and _missing(annotator):
            check.warnings.append(
                f"label fid {int(fid)}: changed row has no annotator ({status})"
            )

    check.problems += _tile_problems(tiles, rebuilt_tiles)
    return check


def _status_reason_problems(fid, status, reason) -> list[str]:
    """A row's status is a label status, and its reason, if it has one, is
    one the label layer standard allows with that status. A changed row may
    have no reason: v1 had no legal value for most modified rows."""
    if status not in LABEL_STATUSES:
        return [
            f"label fid {fid}: illegal status: {status!r}; the statuses are {', '.join(LABEL_STATUSES)}"
        ]
    if _missing(reason):
        return []
    if reason not in ALL_REASONS:
        return [
            f"label fid {fid}: illegal reason: {reason!r} is not in the label layer standard"
        ]
    allowed = LABEL_REASONS.get(status)
    if allowed is None:
        return [
            f"label fid {fid}: illegal status/reason pair: {status} with reason {reason!r}; {status} rows have none"
        ]
    if reason not in allowed:
        return [
            (
                f"label fid {fid}: illegal status/reason pair: {status} with reason {reason!r}; "
                f"{status} allows {', '.join(allowed)}"
            )
        ]
    return []


def _same_shape(line, raw_line) -> bool:
    """Whether ``line`` is ``raw_line``, give or take vertices on it. Accepting
    a gap proposal adds a vertex to the kept road its connector ends on, up to
    ``ON_ROAD_M`` from the line, and the road must keep it."""
    return float(shapely.hausdorff_distance(line, raw_line)) <= ON_ROAD_M


def _line(blob) -> shapely.LineString | str:
    """The row's line, or what is wrong with its geometry."""
    if _missing(blob):
        return "no geometry"
    geometry = gpkg_geometry.decode(blob)
    if not isinstance(geometry, shapely.LineString):
        return f"{type(geometry).__name__}, not a LineString"
    if geometry.is_empty:
        return "empty"
    if not geometry.is_valid:
        return f"invalid ({shapely.is_valid_reason(geometry)})"
    return geometry


def _split_problems(
    raw_id, raw_line, pieces: dict[int, shapely.LineString]
) -> list[str]:
    """Each piece lies on the raw line, and together they cover it once.

    A piece covers the stretch of the raw line between the first and last
    places its points project to, so a raw line that doubles back on itself
    can hide an overlap."""
    problems, spans = [], {}
    for fid, piece in pieces.items():
        points = shapely.points(
            shapely.get_coordinates(shapely.segmentize(piece, SPLIT_TOLERANCE_M))
        )
        off = float(shapely.distance(raw_line, points).max())
        if off > SPLIT_TOLERANCE_M:
            problems.append(
                f"label fid {fid}: split piece off the raw line: up to {off:.1f} m from raw_id {raw_id} "
                f"(limit {SPLIT_TOLERANCE_M} m)"
            )
        along = shapely.line_locate_point(raw_line, points)
        spans[fid] = (float(along.min()), float(along.max()))
    if problems:
        return problems

    covered, last = 0.0, None
    for fid, (start, end) in sorted(spans.items(), key=lambda item: item[1]):
        if start > covered + SPLIT_TOLERANCE_M:
            problems.append(_gap(raw_id, covered, start))
        elif last is not None and start < covered - SPLIT_TOLERANCE_M:
            problems.append(
                f"raw_id {raw_id}: split pieces overlap: fids {last} and {fid} share {covered - start:.1f} m of it"
            )
        if end > covered:
            covered, last = end, fid
    length = float(shapely.length(raw_line))
    if length - covered > SPLIT_TOLERANCE_M:
        problems.append(_gap(raw_id, covered, length))
    return problems


def _gap(raw_id, start, end) -> str:
    return f"raw_id {raw_id}: split pieces leave a gap: no piece covers {start:.1f} m to {end:.1f} m along the raw line"


def _tile_problems(tiles: pd.DataFrame, rebuilt: dict[str, str | None]) -> list[str]:
    problems = []
    tile_ids = tiles["tile_id"].tolist()
    parts = []
    if missing := sorted(set(rebuilt) - set(tile_ids)):
        parts.append(f"missing {', '.join(missing)}")
    if extra := sorted(set(tile_ids) - set(rebuilt)):
        parts.append(f"extra {', '.join(extra)}")
    if parts:
        problems.append(f"tile set differs from the rebuild: {'; '.join(parts)}")
    for fid, tile_id, status, reviewed in zip(
        tiles.index.tolist(),
        tile_ids,
        tiles["status"].tolist(),
        tiles["reviewed"].tolist(),
    ):
        if tile_id in rebuilt and status != rebuilt[tile_id]:
            problems.append(
                f"tile fid {fid}: tile status differs from the rebuild: {status!r}, "
                f"rebuild {rebuilt[tile_id]!r} ({tile_id})"
            )
        if not _missing(reviewed) and reviewed not in (0, 1):
            problems.append(
                f"tile fid {fid}: non-boolean reviewed: {reviewed!r} ({tile_id})"
            )
    return problems


def _missing(value) -> bool:
    return value is None or bool(pd.isna(value))
