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
)

# How a refusal names a row of each table.
ROW_NAMES = {
    LABELS_LAYER: "label",
    FLAGS_LAYER: "flag",
    CHIPS_LAYER: "chip fid",
}

Row = tuple  # one row's values, in its table's column order
Rows = dict[str, tuple[tuple[str, ...], dict[int, Row]]]  # table -> columns, fid -> row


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


def read_rows(con: sqlite3.Connection) -> Rows:
    """Every row of ``TABLES`` in the current transaction."""
    present = {
        n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    rows: Rows = {}
    for table in TABLES:
        if table not in present:
            rows[table] = ((), {})
            continue
        cursor = con.execute(f'SELECT * FROM "{table}"')
        columns = tuple(d[0] for d in cursor.description)
        fid_at = columns.index("fid")
        rows[table] = (columns, {r[fid_at]: r for r in cursor})
    return rows


def change(before: Rows, after: Rows) -> Change:
    """The rows that differ between two reads of the same zone."""
    changed = []
    columns = {}
    for table in TABLES:
        old_columns, old = before[table]
        new_columns, new = after[table]
        if old_columns and new_columns and old_columns != new_columns:
            raise ValueError(f"{table} changed its columns during a write")
        diffs = [
            RowChange(table, fid, old.get(fid), new.get(fid))
            for fid in sorted(old.keys() | new.keys())
            if old.get(fid) != new.get(fid)
        ]
        if diffs:
            columns[table] = new_columns or old_columns
            changed += diffs
    return Change(tuple(changed), columns)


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
