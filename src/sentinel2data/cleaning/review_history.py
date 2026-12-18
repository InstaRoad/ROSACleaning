"""What one review-core write changed in a zone GeoPackage, as row images, so
the review service can undo and redo it.

A change holds, for every row the write touched in the tables the review core
writes, the row before and the row after (None where it did not exist). Undo
writes the before images back and redo the after images, and either refuses
when any of those rows no longer holds what the write left, or what undo put
back: someone changed it by hand since. Nothing is stored in the zone.
"""

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.contract import (
    CATEGORY_PASS_LAYER,
    CHIPS_LAYER,
    CONNECTOR_VERTICES_LAYER,
    FLAG_DELETIONS_LAYER,
    FLAGS_LAYER,
    LABELS_LAYER,
    PROPOSAL_ROWS_LAYER,
    REFERENCE_COPIES_LAYER,
)

# The tables the review core's actions write. The review position is left
# out: it is where the annotator is, not what they decided.
TABLES = (
    LABELS_LAYER,
    FLAGS_LAYER,
    CHIPS_LAYER,
    FLAG_DELETIONS_LAYER,
    PROPOSAL_ROWS_LAYER,
    CONNECTOR_VERTICES_LAYER,
    REFERENCE_COPIES_LAYER,
    CATEGORY_PASS_LAYER,
)

# How a refusal names a row of each table.
ROW_NAMES = {
    LABELS_LAYER: "label",
    FLAGS_LAYER: "flag",
    CHIPS_LAYER: "chip fid",
    CATEGORY_PASS_LAYER: "categories done",
}

Row = tuple  # one row's values, in its table's column order


@dataclass(frozen=True)
class RowChange:
    table: str
    fid: int
    before: Row | None
    after: Row | None


@dataclass(frozen=True)
class Change:
    """The rows one write changed, with each table's column names."""

    rows: tuple[RowChange, ...]
    columns: dict[str, tuple[str, ...]]


class ChangedByHand(Exception):
    """An undo or redo whose rows were changed since the write or the undo."""

    def __init__(self, what: str, rows: Iterable[RowChange]):
        self.rows = tuple(rows)
        named = sorted(
            {(ROW_NAMES.get(r.table, f"{r.table} row"), r.fid) for r in self.rows}
        )
        listed = ", ".join(f"{name} {fid}" for name, fid in named)
        super().__init__(
            f"Cannot {what}: {listed} changed since, by hand or in QGIS. "
            "Nothing was written."
        )


@dataclass
class Recording:
    """The row changes from one committed review-core write."""

    change: Change | None = None


def start_capture(con: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
    """Install row capture on the write's own connection.

    The first trigger to see a fid records the old row or that the fid did
    not exist. The TEMP tables and triggers live until the connection closes.
    """
    present = _tables(con)
    columns = {}
    for at, table in enumerate(TABLES):
        if table not in present:
            continue
        cursor = con.execute(f'SELECT * FROM main."{table}" LIMIT 0')
        names = tuple(d[0] for d in cursor.description)
        columns[table] = names
        log = f'"review_undo_{at}"'
        quoted = ", ".join(f'"{name}"' for name in names)
        old = ", ".join(f'old."{name}"' for name in names)
        con.execute(
            f'CREATE TEMP TABLE {log} ("review_undo inserted", {quoted}, '
            'PRIMARY KEY ("fid"))'
        )
        for event in ("UPDATE", "DELETE"):
            con.execute(
                f'CREATE TEMP TRIGGER "review_undo_{at}_{event.lower()}" '
                f'BEFORE {event} ON main."{table}" '
                f"WHEN NOT EXISTS (SELECT 1 FROM {log} WHERE fid = old.fid) "
                f"BEGIN INSERT INTO {log} VALUES (0, {old}); END"
            )
        con.execute(
            f'CREATE TEMP TRIGGER "review_undo_{at}_insert" '
            f'AFTER INSERT ON main."{table}" '
            f"WHEN NOT EXISTS (SELECT 1 FROM {log} WHERE fid = new.fid) "
            f'BEGIN INSERT INTO {log} ("review_undo inserted", "fid") '
            "VALUES (1, new.fid); END"
        )
    return columns


def read_captured_changes(
    con: sqlite3.Connection, original_columns: dict[str, tuple[str, ...]]
) -> Change:
    """Compare touched rows and include rows in tables the write created."""
    present = _tables(con)
    rows = []
    columns = {}
    for at, table in enumerate(TABLES):
        if table not in present:
            continue
        if table in original_columns:
            log = f'temp."review_undo_{at}"'
            before = {
                fid: None if inserted else tuple(image)
                for fid, inserted, *image in con.execute(f"SELECT fid, * FROM {log}")
            }
            cursor = con.execute(
                f'SELECT * FROM main."{table}" WHERE fid IN (SELECT fid FROM {log})'
            )
        else:
            before = {}
            cursor = con.execute(f'SELECT * FROM main."{table}"')
        names = tuple(d[0] for d in cursor.description)
        if table in original_columns and names != original_columns[table]:
            raise ValueError(f"{table} changed its columns during a write")
        fid_at = names.index("fid")
        after = {r[fid_at]: r for r in cursor}
        diffs = [
            RowChange(table, fid, before.get(fid), after.get(fid))
            for fid in sorted(before.keys() | after.keys())
            if before.get(fid) != after.get(fid)
        ]
        if diffs:
            columns[table] = names
            rows.extend(diffs)
    return Change(tuple(rows), columns)


def _tables(con: sqlite3.Connection) -> set[str]:
    return {
        name
        for (name,) in con.execute(
            "SELECT name FROM main.sqlite_master WHERE type = 'table'"
        )
    }


def undo(gpkg, done: Change, what: str):
    """Put back the rows ``done`` changed as they were before it."""
    _put(gpkg, done, back=True, what=what)


def redo(gpkg, done: Change, what: str):
    """Write the rows ``done`` changed as it left them, after an undo."""
    _put(gpkg, done, back=False, what=what)


def _put(gpkg, done: Change, back: bool, what: str):
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute("BEGIN IMMEDIATE")
        moved = [
            row
            for row in done.rows
            if _current(con, done.columns[row.table], row)
            != (row.after if back else row.before)
        ]
        if moved:
            raise ChangedByHand(what, moved)
        # Deletes first, then writes, so a fid freed and reused is never in
        # the way.
        targets = [(row, row.before if back else row.after) for row in done.rows]
        for row, image in targets:
            if image is None:
                con.execute(f'DELETE FROM "{row.table}" WHERE fid = ?', (row.fid,))
        for row, image in targets:
            if image is not None:
                _write(con, row.table, done.columns[row.table], image)


def _current(con, columns, row: RowChange) -> Row | None:
    names = ", ".join(f'"{c}"' for c in columns)
    return con.execute(
        f'SELECT {names} FROM "{row.table}" WHERE fid = ?', (row.fid,)
    ).fetchone()


def _write(con, table, columns, image: Row):
    names = ", ".join(f'"{c}"' for c in columns)
    updates = ", ".join(f'"{c}" = excluded."{c}"' for c in columns if c != "fid")
    con.execute(
        f'INSERT INTO "{table}" ({names}) VALUES ({", ".join("?" * len(columns))}) '
        f"ON CONFLICT (fid) DO UPDATE SET {updates}",
        image,
    )
