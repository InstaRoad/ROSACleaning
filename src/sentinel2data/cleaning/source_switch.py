"""Switching an area's labels to the second source, and back.

A switch takes a box. Every road row that touches it, even partly, is set to
``status = deleted``, whole: nothing is cut at the box edge. The second
source's roads come in as ``added`` rows, also whole: those that touch the
box, and those that run along a switched-out row, so a long row that only
grazes the box is replaced along its full length. ADR 0002 records why
second-source geometry may be copied.

Each switch logs every row it changed or added, as the whole row before and
after, so switching back restores the rows exactly. A row edited since the
switch is left as it is. The review core calls these functions inside its
own write transaction, as it calls ``proposals``.
"""

import json
from dataclasses import dataclass

import shapely

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.contract import (
    LABELS_LAYER,
    ROAD_BUFFER,
    ROAD_SCALE,
    ROAD_STATUSES,
    SOURCE_SWITCH_ROWS_LAYER,
    SOURCE_SWITCHES_LAYER,
)
from sentinel2data.cleaning.proposals import (
    _dumps,
    _geometry_column,
    _label_row,
    _loads,
    _write_label,
)

# The defect on both sides of a switch: the row was replaced by the second
# source, or is a second-source road that replaced it.
REPLACED = "replaced"

# A second-source road comes in when at least this share of its length lies
# within the match tolerance of the rows it replaces.
ALONG_SHARE = 0.5

# Overture road_class -> the added-road class it takes in labels (the
# classes an annotator may give an added road). Any other class is Other Road.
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
DEFAULT_LABEL_CLASS = "Other Road"

# The review core's log tables for switches: table -> column definitions.
TABLES = {
    # One row per switch: its box as JSON [minx, miny, maxx, maxy].
    SOURCE_SWITCHES_LAYER: "area TEXT NOT NULL, annotator TEXT NOT NULL",
    # One row per label row a switch changed or added: role ``replaced`` or
    # ``added``, the second-source fid of an added road, and the whole row
    # before (replaced rows only) and after, as JSON.
    SOURCE_SWITCH_ROWS_LAYER: "switch_fid INTEGER NOT NULL, "
    "label_fid INTEGER NOT NULL, role TEXT NOT NULL, source_fid INTEGER, "
    "before TEXT, after TEXT NOT NULL",
}


@dataclass(frozen=True)
class Switched:
    """What one switch did: its fid, the label rows it set to ``deleted``,
    and the label rows it added."""

    switch: int
    replaced: tuple[int, ...]
    added: tuple[int, ...]


@dataclass(frozen=True)
class SwitchedBack:
    """What switching back did: the switches undone, the rows restored, the
    added rows removed, and the rows left alone because they changed since."""

    switches: tuple[int, ...]
    restored: tuple[int, ...]
    removed: tuple[int, ...]
    kept: tuple[int, ...]


def label_class(overture_class) -> str:
    return OVERTURE_TO_LABEL_CLASS.get(str(overture_class), DEFAULT_LABEL_CLASS)


def to_add(box, replaced, roads, tolerance):
    """The second-source ``roads`` a switch over ``box`` adds: those that
    touch it, and those with ``ALONG_SHARE`` of their length within
    ``tolerance`` of the ``replaced`` geometries. A boolean mask."""
    geoms = roads.geometry.to_numpy()
    touching = shapely.intersects(geoms, box)
    if len(replaced) == 0 or len(geoms) == 0:
        return touching
    near = shapely.union_all(shapely.buffer(replaced, tolerance))
    lengths = shapely.length(geoms)
    along = shapely.length(shapely.intersection(geoms, near)) >= ALONG_SHARE * lengths
    return touching | (along & (lengths > 0))


def in_switches(con) -> tuple[set[int], set[int]]:
    """Label fids and second-source fids that active switches added."""
    rows = con.execute(
        f'SELECT label_fid, source_fid FROM "{SOURCE_SWITCH_ROWS_LAYER}" '
        "WHERE role = 'added'"
    ).fetchall()
    return {label for label, _ in rows}, {source for _, source in rows}


def switch(con, area, replaced_fids, added, annotator) -> Switched:
    """Record a switch over ``area``: set the rows ``replaced_fids`` to
    ``deleted`` and add one row per second-source road in ``added`` (a frame
    with ``road_class`` and geometry, indexed by its fid there). Rows that
    are no longer roads since they were read are skipped."""
    switch_fid = con.execute(
        f'INSERT INTO "{SOURCE_SWITCHES_LAYER}" (area, annotator) VALUES (?, ?)',
        (json.dumps([float(v) for v in area]), annotator),
    ).lastrowid
    replaced = []
    for fid in map(int, replaced_fids):
        before = _label_row(con, fid)
        if before is None or before["status"] not in ROAD_STATUSES:
            continue
        after = before | {
            "status": "deleted",
            "defect": REPLACED,
            "annotator": annotator,
        }
        _write_label(con, fid, after)
        _log(con, switch_fid, fid, "replaced", None, before, after)
        replaced.append(fid)

    geometry = _geometry_column(con)
    (srs,) = con.execute(
        "SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = ?",
        (LABELS_LAYER,),
    ).fetchone()
    columns = {row[1] for row in con.execute(f'PRAGMA table_info("{LABELS_LAYER}")')}
    added_fids = []
    for source_fid, road in added.iterrows():
        cls = label_class(road["road_class"])
        values = {
            geometry: gpkg_geometry.encode(road.geometry, srs),
            "status": "added",
            "defect": REPLACED,
            "annotator": annotator,
            "road_class": cls,
            "buffer": ROAD_BUFFER[cls],
            "scale_class": ROAD_SCALE[cls],
        }
        values = {k: v for k, v in values.items() if k in columns}
        names = ", ".join(f'"{k}"' for k in values)
        fid = con.execute(
            f'INSERT INTO "{LABELS_LAYER}" ({names}) '
            f"VALUES ({', '.join('?' * len(values))})",
            tuple(values.values()),
        ).lastrowid
        _log(con, switch_fid, fid, "added", int(source_fid), None, _label_row(con, fid))
        added_fids.append(fid)
    return Switched(switch_fid, tuple(replaced), tuple(added_fids))


def switch_back(con, box) -> SwitchedBack:
    """Undo every switch with a logged row that touches ``box``: put each
    replaced row back as it was and remove each added row, unless the row
    changed since the switch, which is left as it is. The switches' logs go."""
    logged = con.execute(
        f'SELECT fid, switch_fid, label_fid, role, before, after FROM "{SOURCE_SWITCH_ROWS_LAYER}"'
    ).fetchall()
    geometry = _geometry_column(con)
    touched = set()
    for _, switch_fid, _, role, before, after in logged:
        row = _loads(before if role == "replaced" else after)
        if switch_fid not in touched and shapely.intersects(
            gpkg_geometry.decode(row[geometry]), box
        ):
            touched.add(switch_fid)
    restored, removed, kept = [], [], []
    for _, switch_fid, fid, role, before, after in logged:
        if switch_fid not in touched:
            continue
        if _label_row(con, fid) != _loads(after):
            kept.append(fid)
        elif role == "added":
            con.execute(f'DELETE FROM "{LABELS_LAYER}" WHERE fid = ?', (fid,))
            removed.append(fid)
        else:
            _write_label(con, fid, _loads(before))
            restored.append(fid)
    for switch_fid in touched:
        con.execute(
            f'DELETE FROM "{SOURCE_SWITCH_ROWS_LAYER}" WHERE switch_fid = ?',
            (switch_fid,),
        )
        con.execute(
            f'DELETE FROM "{SOURCE_SWITCHES_LAYER}" WHERE fid = ?', (switch_fid,)
        )
    return SwitchedBack(
        tuple(sorted(touched)), tuple(restored), tuple(removed), tuple(kept)
    )


def _log(con, switch_fid, fid, role, source_fid, before, after):
    con.execute(
        f'INSERT INTO "{SOURCE_SWITCH_ROWS_LAYER}" '
        "(switch_fid, label_fid, role, source_fid, before, after) VALUES (?, ?, ?, ?, ?, ?)",
        (
            switch_fid,
            fid,
            role,
            source_fid,
            None if before is None else _dumps(before),
            _dumps(after),
        ),
    )
