"""Accepting and rejecting proposals, and undoing either, inside the review
core's write transaction (see ``review.apply_fix`` and ``review.reject``).

Accepting a proposal turns its ``proposed`` label row into an ``added`` road
whose reason is the flag type, ``gap`` or ``additional_reference_road``, and
gives each road it ends on mid-segment a vertex there, so the road graph,
which joins lines only at shared vertices, joins them. The vertex lies on the
road's line, so the road keeps its status, reason and annotator. Rejecting
removes the row. Both are logged, so Undo fix puts the labels back, and the
logs are how the review core tells an accepted or rejected proposal.
"""

import json

import numpy as np
import shapely

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.contract import (
    CONNECTOR_VERTICES_LAYER,
    LABELS_LAYER,
    PROPOSAL_ROWS_LAYER,
    ROAD_STATUSES,
)

# A connector end this close to a road row lies on it.
ON_ROAD_M = 1e-6

# The review core's log tables for proposals: table -> column definitions.
TABLES = {
    # One row per proposed label row an Apply fix accepted or a Reject
    # removed, with the whole row as it was, as JSON.
    PROPOSAL_ROWS_LAYER: "flag_fid INTEGER NOT NULL, label_fid INTEGER NOT NULL, "
    "removed INTEGER NOT NULL, before TEXT NOT NULL",
    # One row per vertex an accept added to a road row.
    CONNECTOR_VERTICES_LAYER: "flag_fid INTEGER NOT NULL, "
    "label_fid INTEGER NOT NULL, x REAL NOT NULL, y REAL NOT NULL",
}


def accept(con, flag_fid, row, annotator, reason):
    """Turn proposed label ``row`` into an added road with ``reason``, and
    give each road row a connector end lies on mid-segment a vertex there,
    changing nothing else on that row. A row that is no longer ``proposed``
    changed in QGIS and is left alone."""
    proposal = _label_row(con, row)
    if proposal is None or proposal["status"] != "proposed":
        return
    _log_row(con, flag_fid, row, proposal, removed=False)
    con.execute(
        f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
        "WHERE fid = ?",
        ("added", reason, annotator, row),
    )
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    connector = gpkg_geometry.decode(proposal[geom])
    for x, y in shapely.get_coordinates(connector)[[0, -1]]:
        for fid, road in _roads_at(con, (x, y), geom, exclude=row):
            line = _with_vertex(gpkg_geometry.decode(road[geom]), (x, y))
            if line is None:
                continue
            con.execute(
                f'INSERT INTO "{CONNECTOR_VERTICES_LAYER}" (flag_fid, label_fid, x, y) '
                "VALUES (?, ?, ?, ?)",
                (flag_fid, fid, x, y),
            )
            road[geom] = gpkg_geometry.reencode(road[geom], line)
            _write_label(con, fid, road)


def reject(con, flag_fid, row) -> bool:
    """Remove proposed label ``row``, so labels holds only decided roads.
    Returns whether a proposed row was removed."""
    proposal = _label_row(con, row)
    if proposal is not None and proposal["status"] == "proposed":
        _log_row(con, flag_fid, row, proposal, removed=True)
        con.execute(f'DELETE FROM "{LABELS_LAYER}" WHERE fid = ?', (row,))
        return True
    return False


def undo(con, flag_fid, reason):
    """Undo what flag ``flag_fid``'s Apply fix or Reject did to labels,
    leaving whatever changed since as it is.

    * A removed row comes back, fid and all, unless a row with its fid exists.
    * An accepted row goes back to ``proposed`` while it is still ``added``
      for ``reason``. Its geometry stays, with any vertex another accept
      added to it.
    * Each added vertex goes, unless another accepted connector ends on it:
      then the vertex moves to that connector's flag.
    """
    logged = con.execute(
        f'SELECT label_fid, removed, before FROM "{PROPOSAL_ROWS_LAYER}" '
        "WHERE flag_fid = ?",
        (flag_fid,),
    ).fetchall()
    for row, removed, before in logged:
        _restore_row(con, row, bool(removed), _loads(before), reason)
    con.execute(f'DELETE FROM "{PROPOSAL_ROWS_LAYER}" WHERE flag_fid = ?', (flag_fid,))

    vertices = con.execute(
        f"SELECT fid, label_fid, x, y FROM "
        f'"{CONNECTOR_VERTICES_LAYER}" WHERE flag_fid = ? ORDER BY fid',
        (flag_fid,),
    ).fetchall()
    for entry, row, x, y in vertices:
        _undo_vertex(con, entry, row, (x, y))


def _restore_row(con, row, removed, before, reason):
    current = _label_row(con, row)
    if removed:
        if current is None:
            _write_label(con, row, before)
        return
    if current is not None and (current["status"], current["reason"]) == (
        "added",
        reason,
    ):
        con.execute(
            f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
            "WHERE fid = ?",
            (before["status"], before["reason"], before["annotator"], row),
        )


def _undo_vertex(con, entry, row, point):
    if (heir := _accepted_connector_ending_at(con, point)) is not None:
        con.execute(
            f'UPDATE "{CONNECTOR_VERTICES_LAYER}" SET flag_fid = ? WHERE fid = ?',
            (heir, entry),
        )
        return
    con.execute(f'DELETE FROM "{CONNECTOR_VERTICES_LAYER}" WHERE fid = ?', (entry,))
    road = _label_row(con, row)
    if road is None:
        return
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    line = _without_vertex(gpkg_geometry.decode(road[geom]), point)
    if line is not None:
        road[geom] = gpkg_geometry.reencode(road[geom], line)
        _write_label(con, row, road)


def _accepted_connector_ending_at(con, point) -> int | None:
    """The fid of a flag whose accepted connector ends exactly at ``point``:
    one whose ``proposal_rows`` log holds the connector as accepted."""
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    for fid, road in _roads_at(con, point, geom, exclude=None):
        if road["status"] != "added":
            continue
        ends = shapely.get_coordinates(gpkg_geometry.decode(road[geom]))[[0, -1]]
        if not (ends == np.asarray(point)).all(axis=1).any():
            continue
        flag = con.execute(
            f'SELECT flag_fid FROM "{PROPOSAL_ROWS_LAYER}" '
            "WHERE label_fid = ? AND removed = 0",
            (fid,),
        ).fetchone()
        if flag is not None:
            return flag[0]
    return None


def _roads_at(con, point, geom, exclude):
    """(fid, row) of each road row within ``ON_ROAD_M`` of ``point``, other
    than row ``exclude``, found through the layer's R-tree."""
    x, y = (float(v) for v in point)
    statuses = ", ".join("?" * len(ROAD_STATUSES))
    fids = con.execute(
        f'SELECT r.id FROM "rtree_{LABELS_LAYER}_{geom}" AS r '
        f'JOIN "{LABELS_LAYER}" AS l ON l.fid = r.id '
        "WHERE r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ? "
        f"AND l.fid IS NOT ? AND l.status IN ({statuses}) ORDER BY r.id",
        (
            x + ON_ROAD_M,
            x - ON_ROAD_M,
            y + ON_ROAD_M,
            y - ON_ROAD_M,
            exclude,
            *ROAD_STATUSES,
        ),
    ).fetchall()
    here = shapely.Point(x, y)
    rows = [(fid, _label_row(con, fid)) for (fid,) in fids]
    return [
        (fid, row)
        for fid, row in rows
        if row is not None
        and shapely.distance(gpkg_geometry.decode(row[geom]), here) <= ON_ROAD_M
    ]


def _with_vertex(line, point) -> shapely.LineString | None:
    """``line`` with ``point`` (x, y) inserted as a vertex on its nearest
    segment, Z interpolated. None when ``point`` is a vertex already."""
    coords = shapely.get_coordinates(line, include_z=shapely.has_z(line))
    xy, p = coords[:, :2], np.asarray(point, dtype=float)
    if (xy == p).all(axis=1).any():
        return None
    a, step = coords[:-1], coords[1:] - coords[:-1]
    sq = (step[:, :2] ** 2).sum(axis=1)
    t = np.divide(
        ((p - a[:, :2]) * step[:, :2]).sum(axis=1),
        sq,
        out=np.zeros_like(sq),
        where=sq > 0,
    ).clip(0, 1)
    gap = a[:, :2] + t[:, None] * step[:, :2] - p
    i = int(np.argmin(np.hypot(gap[:, 0], gap[:, 1])))
    vertex = a[i] + t[i] * step[i]
    vertex[:2] = p
    return shapely.LineString(np.insert(coords, i + 1, vertex, axis=0))


def _without_vertex(line, point) -> shapely.LineString | None:
    """``line`` without its first vertex at exactly ``point``, or None when it
    has none there or only two vertices."""
    coords = shapely.get_coordinates(line, include_z=shapely.has_z(line))
    at = np.flatnonzero((coords[:, :2] == np.asarray(point)).all(axis=1))
    if not len(at) or len(coords) <= 2:
        return None
    return shapely.LineString(np.delete(coords, at[0], axis=0))


def _label_row(con, fid) -> dict | None:
    """Labels row ``fid`` as column -> value, or None when there is none."""
    cursor = con.execute(f'SELECT * FROM "{LABELS_LAYER}" WHERE fid = ?', (fid,))
    row = cursor.fetchone()
    return None if row is None else dict(zip((d[0] for d in cursor.description), row))


def _write_label(con, fid, row: dict):
    """Insert or update labels row ``fid`` to hold ``row``."""
    columns = [c for c in row if c != "fid"]
    names = ", ".join(f'"{c}"' for c in columns)
    con.execute(
        f'INSERT INTO "{LABELS_LAYER}" (fid, {names}) '
        f"VALUES (?, {', '.join('?' * len(columns))}) ON CONFLICT (fid) DO UPDATE SET "
        + ", ".join(f'"{c}" = excluded."{c}"' for c in columns),
        (fid, *(row[c] for c in columns)),
    )


def _log_row(con, flag_fid, row, before, removed):
    con.execute(
        f'INSERT INTO "{PROPOSAL_ROWS_LAYER}" (flag_fid, label_fid, removed, before) '
        "VALUES (?, ?, ?, ?)",
        (flag_fid, row, int(removed), _dumps(before)),
    )


def _dumps(row: dict) -> str:
    """A labels row as JSON, blobs as hex."""
    return json.dumps(
        {k: {"hex": v.hex()} if isinstance(v, bytes) else v for k, v in row.items()}
    )


def _loads(text: str) -> dict:
    return {
        k: bytes.fromhex(v["hex"]) if isinstance(v, dict) else v
        for k, v in json.loads(text).items()
    }
