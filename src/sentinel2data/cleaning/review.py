"""Review core: the review queue over one zone GeoPackage, with no QGIS import.

Every call reads the GeoPackage afresh and every decision is written straight
into it, so there is no state outside the file. The QGIS plugin and the CLI
are thin layers over these functions.
"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pyogrio
import shapely

from sentinel2data.cleaning import gpkg_geometry, proposals
from sentinel2data.cleaning.contract import (
    DETECTOR_RUNS_LAYER,
    FLAG_DECISIONS,
    FLAG_DELETIONS_LAYER,
    FLAG_SOURCES,
    FLAG_TYPES,
    FLAGS_LAYER,
    LABEL_REASONS,
    LABELS_LAYER,
    PENDING,
    RAW_LABELS_LAYER,
    REVIEW_POSITION_LAYER,
    ROAD_STATUSES,
    TILES_LAYER,
    parse_raw_ids,
)

# Flag types whose ``real`` decision deletes label rows, with the flag type as
# the rows' reason.
DELETING_FLAG_TYPES = (
    "stub",
    "missing_reference_road",
    "invalid_car_reference_road",
    "duplicate",
)
assert set(DELETING_FLAG_TYPES) <= set(LABEL_REASONS["deleted"])
# Deleting flag types that are areas: ``real`` deletes only the named rows
# lying wholly inside the area.
AREA_DELETING_FLAG_TYPES = ("missing_reference_road", "invalid_car_reference_road")

# Label statuses that count as the road an ``additional_reference_road`` flag
# asks for: one drawn by hand, or an existing road reshaped to cover it.
DRAWN_STATUSES = ("added", "modified")

# A flag's map extent is its bounds grown by this much on every side.
FLAG_MARGIN_M = 50.0

Extent = tuple[float, float, float, float]  # minx, miny, maxx, maxy


class FlagChangedSinceRead(Exception):
    """Someone else changed the flag's decision between the read and the write."""

    def __init__(self, fid):
        self.fid = fid
        super().__init__(f"Flag {fid} was decided by someone else since it was read.")


class NoRoadDrawn(Exception):
    """``real`` on an ``additional_reference_road`` flag with no road drawn inside it."""

    def __init__(self, fid):
        self.fid = fid
        super().__init__(
            f"Flag {fid} is an additional_reference_road flag with no road drawn "
            "inside it, so real would close it with nothing fixed. Draw the road "
            "from the aerial imagery (L in the panel), then press R. Press N if "
            "there is no road."
        )


class NothingToDelete(Exception):
    """``real`` on a deleting flag whose label rows can't be deleted from the queue."""

    def __init__(self, fid, raw_ids):
        self.fid, self.raw_ids = fid, raw_ids
        super().__init__(
            f"Flag {fid} names road rows (raw_id {raw_ids}) that run outside it, so "
            "deleting them would delete roads it does not cover. Mark it needs_qgis "
            "and fix it in QGIS."
        )


# The kinds of queue item. A proposal is a flag with a ``proposed`` label row.
ITEM_KINDS = ("proposal", "flag", "tile")


@dataclass(frozen=True)
class FlagItem:
    fid: int
    type: str
    detector: str
    source: str
    is_proposal: bool
    decision: str
    location: tuple[float, float]  # a point on the flag
    extent: Extent

    @property
    def kind(self) -> str:
        return "proposal" if self.is_proposal else "flag"

    @property
    def done(self) -> bool:
        return self.decision != PENDING


@dataclass(frozen=True)
class TileItem:
    fid: int
    tile_id: str
    reviewed: bool
    extent: Extent

    kind = "tile"

    @property
    def done(self) -> bool:
        return self.reviewed


QueueItem = FlagItem | TileItem


@dataclass(frozen=True)
class QueueFilter:
    """Which items the queue keeps. Every field given must match, so a flag
    type or source keeps no tiles. None keeps everything."""

    kind: str | None = None
    flag_type: str | None = None
    source: str | None = None

    def __post_init__(self):
        if self.kind is not None and self.kind not in ITEM_KINDS:
            raise ValueError(f"kind must be one of {ITEM_KINDS}, got {self.kind!r}")
        if self.flag_type is not None and self.flag_type not in FLAG_TYPES:
            raise ValueError(
                f"flag type must be one of {FLAG_TYPES}, got {self.flag_type!r}"
            )
        if self.source is not None and self.source not in FLAG_SOURCES:
            raise ValueError(
                f"source must be one of {FLAG_SOURCES}, got {self.source!r}"
            )

    def keeps(self, item: QueueItem) -> bool:
        if self.kind is not None and item.kind != self.kind:
            return False
        if self.flag_type is None and self.source is None:
            return True
        return (
            isinstance(item, FlagItem)
            and self.flag_type in (None, item.type)
            and self.source in (None, item.source)
        )


@dataclass(frozen=True)
class Progress:
    """How far through its queue a zone is. A flag with any decision, including
    ``needs_qgis``, is done."""

    flags_decided: int
    flags_total: int
    tiles_reviewed: int
    tiles_kept: int

    @property
    def done(self) -> int:
        return self.flags_decided + self.tiles_reviewed

    @property
    def total(self) -> int:
        return self.flags_total + self.tiles_kept

    @property
    def remaining(self) -> int:
        return self.total - self.done


@dataclass(frozen=True)
class Snapshot:
    """One read of a zone's review state: every item, hidden detectors' flags
    included, the hidden detectors and the stored position. The queue, the
    current item and progress all come from it, so a caller that needs several
    of them reads the GeoPackage once."""

    items: tuple[QueueItem, ...]
    hidden: frozenset[str]
    position: tuple[str, int] | None

    def queue(self, queue_filter: QueueFilter | None = None) -> list[QueueItem]:
        """See ``build_queue``."""
        return [
            i
            for i in self.items
            if not (isinstance(i, FlagItem) and i.detector in self.hidden)
            and (queue_filter is None or queue_filter.keeps(i))
        ]

    def current(self, queue_filter: QueueFilter | None = None) -> QueueItem | None:
        """See ``current_item``."""
        return _current(self.position, self.queue(queue_filter))

    def progress(self) -> Progress:
        """See ``progress``."""
        queue = self.queue()
        flags = [i for i in queue if isinstance(i, FlagItem)]
        tiles = [i for i in queue if isinstance(i, TileItem)]
        return Progress(
            flags_decided=sum(i.done for i in flags),
            flags_total=len(flags),
            tiles_reviewed=sum(i.done for i in tiles),
            tiles_kept=len(tiles),
        )


def snapshot(gpkg) -> Snapshot:
    """Read the zone's review state once (see ``Snapshot``)."""
    return Snapshot(
        items=tuple(_all_items(gpkg)),
        hidden=frozenset(hidden_detectors(gpkg)),
        position=_read_position(gpkg),
    )


def build_queue(gpkg, queue_filter: QueueFilter | None = None) -> list[QueueItem]:
    """Every proposal, then every other flag, then every kept tile, each in
    spatial order, keeping only the items ``queue_filter`` keeps.

    Tiles go in row then column order, north-west first. A flag goes with the
    tile nearest its representative point (the first such tile in that order
    when it lies on a shared edge), and inside a tile flags go north to south,
    then west to east. Ties go by fid.
    """
    return snapshot(gpkg).queue(queue_filter)


def hidden_detectors(gpkg) -> set[str]:
    """Detectors whose flags the queue leaves out: those marked ``hidden`` in
    the config of the zone's latest ``detect`` run. None before any run."""
    runs = pyogrio.read_dataframe(gpkg, layer=DETECTOR_RUNS_LAYER, fid_as_index=True)
    if runs.empty:
        return set()
    config = json.loads(runs.sort_index()["config"].iloc[-1])
    return {
        name
        for name, section in config.items()
        if isinstance(section, dict) and section.get("hidden")
    }


def _all_items(gpkg) -> list[QueueItem]:
    tiles = pyogrio.read_dataframe(gpkg, layer=TILES_LAYER, fid_as_index=True)
    flags = pyogrio.read_dataframe(gpkg, layer=FLAGS_LAYER, fid_as_index=True)
    tiles = tiles.sort_values(["row", "col"], kind="stable")

    points = shapely.point_on_surface(flags.geometry.to_numpy())
    near_point, near_tile = shapely.STRtree(tiles.geometry.to_numpy()).query_nearest(
        points, all_matches=True
    )
    # query_nearest gives every tied tile; tiles are sorted, so the lowest
    # position is the first in row-column order.
    tile_pos = np.full(len(points), len(tiles))
    np.minimum.at(tile_pos, near_point, near_tile)
    order = np.lexsort(
        (
            flags.index.to_numpy(),
            shapely.get_x(points),
            -shapely.get_y(points),
            tile_pos,
            flags["proposal_fid"].isna().to_numpy(),  # proposals first
        )
    )
    flag_items = [
        FlagItem(
            fid=int(flags.index[i]),
            type=str(flags["type"].iloc[i]),
            detector=str(flags["detector"].iloc[i]),
            source=str(flags["source"].iloc[i]),
            is_proposal=bool(pd.notna(flags["proposal_fid"].iloc[i])),
            decision=_decision(flags["decision"].iloc[i]),
            location=(float(shapely.get_x(points[i])), float(shapely.get_y(points[i]))),
            extent=_grown(flags.geometry.iloc[i].bounds, FLAG_MARGIN_M),
        )
        for i in order
    ]

    kept = tiles[tiles["status"] == "kept"]
    tile_items = [
        TileItem(
            fid=int(fid),
            tile_id=str(tile["tile_id"]),
            reviewed=bool(pd.notna(tile["reviewed"]) and tile["reviewed"]),
            extent=tuple(tile.geometry.bounds),
        )
        for fid, tile in kept.iterrows()
    ]
    return [*flag_items, *tile_items]


def current_item(gpkg, queue_filter: QueueFilter | None = None) -> QueueItem | None:
    """The item the annotator is on: the stored position, when it is in the
    queue, or else the first item that is not done. None when all are done.

    The position is stored by the ``go_*`` functions and cleared by every
    decision, so reopening the zone resumes where the annotator was. The
    review service then stores the next item with ``go_past``."""
    return snapshot(gpkg).current(queue_filter)


def go_back(gpkg, queue_filter: QueueFilter | None = None) -> QueueItem | None:
    """Step to the item before the current one and store it as the position.
    When every item is done, the last item. None, and no move, at the first."""
    snap = snapshot(gpkg)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    at = len(queue) if current is None else queue.index(current)
    if at == 0:
        return None
    _store_position(gpkg, queue[at - 1])
    return queue[at - 1]


def go_forward(gpkg, queue_filter: QueueFilter | None = None) -> QueueItem | None:
    """Step to the item after the current one and store it as the position.
    None, and no move, at the last item or when every item is done."""
    snap = snapshot(gpkg)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    if current is None or current == queue[-1]:
        return None
    following = queue[queue.index(current) + 1]
    _store_position(gpkg, following)
    return following


def go_back_to_undone(
    gpkg, queue_filter: QueueFilter | None = None
) -> QueueItem | None:
    """Step to the nearest item before the current one that is not done and
    store it as the position. None, and no move, when there is none."""
    snap = snapshot(gpkg)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    at = len(queue) if current is None else queue.index(current)
    item = next((i for i in reversed(queue[:at]) if not i.done), None)
    if item is not None:
        _store_position(gpkg, item)
    return item


def go_forward_to_undone(
    gpkg, queue_filter: QueueFilter | None = None
) -> QueueItem | None:
    """Step to the nearest item after the current one that is not done and
    store it as the position. None, and no move, when there is none."""
    snap = snapshot(gpkg)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    if current is None:
        return None
    after = queue[queue.index(current) + 1 :]
    item = next((i for i in after if not i.done), None)
    if item is not None:
        _store_position(gpkg, item)
    return item


def go_past(
    gpkg, layer: str, fid: int, queue_filter: QueueFilter | None = None
) -> QueueItem | None:
    """Store the item after the one on ``layer`` with ``fid`` as the
    position, done or not, so decisions walk the queue in order. At the last
    item, or one not in the queue, clear the position instead, so the
    current item is the first not done. Returns the stored item."""
    return _go_from(gpkg, layer, fid, 1, queue_filter)


def stay_on(
    gpkg, layer: str, fid: int, queue_filter: QueueFilter | None = None
) -> QueueItem | None:
    """Store the item on ``layer`` with ``fid`` as the position, so a decision
    on an item picked on the map leaves the annotator on it, where ``go_past``
    would walk on. One not in the queue clears the position instead. Returns
    the stored item."""
    return _go_from(gpkg, layer, fid, 0, queue_filter)


def _go_from(gpkg, layer, fid, step, queue_filter) -> QueueItem | None:
    """Store the item ``step`` places after the one on ``layer`` with
    ``fid``, or clear the position when there is no such item."""
    queue = snapshot(gpkg).queue(queue_filter)
    at = next((n for n, i in enumerate(queue) if _item_key(i) == (layer, fid)), None)
    if at is None or at + step >= len(queue):
        with _writing(gpkg) as con:
            _clear_position(con)
        return None
    _store_position(gpkg, queue[at + step])
    return queue[at + step]


def go_to(
    gpkg, kind: str, fid: int, queue_filter: QueueFilter | None = None
) -> QueueItem:
    """Jump to the queue item of ``kind`` and ``fid`` and store it as the
    position. Refuses an item that is not in the (filtered) queue."""
    queue = snapshot(gpkg).queue(queue_filter)
    item = next((i for i in queue if i.kind == kind and i.fid == fid), None)
    if item is None:
        raise ValueError(f"no {kind} with fid {fid} in this queue")
    _store_position(gpkg, item)
    return item


# What fid search finds: kind -> (layer, the column it matches, the name a
# refusal uses). ``raw`` matches ``raw_id``, the number the migrate-zones
# report prints and the labels carry, not the raw_labels row's fid.
FIND_KINDS = {
    "label": (LABELS_LAYER, "fid", "label"),
    "raw": (RAW_LABELS_LAYER, "raw_id", "raw label"),
    "flag": (FLAGS_LAYER, "fid", "flag"),
}


class NotInZone(LookupError):
    """Fid search found no feature of that kind and number."""


@dataclass(frozen=True)
class Found:
    kind: str
    fid: int  # the number searched for: a fid, or a raw_id for ``raw``
    feature: int  # the row's fid in its layer, for selecting it
    extent: Extent


def find(gpkg, kind: str, fid: int) -> Found:
    """The feature of ``kind`` (``label``, ``raw`` or ``flag``) numbered
    ``fid``, with its bounds grown by ``FLAG_MARGIN_M``. Refuses a number no
    feature has and a kind fid search does not cover."""
    if kind not in FIND_KINDS:
        raise ValueError(
            f"Cannot search for {kind} {fid}: search a label, raw label or flag"
        )
    layer, column, name = FIND_KINDS[kind]
    rows = pyogrio.read_dataframe(
        gpkg, layer=layer, columns=[], where=f"{column} = {int(fid)}", fid_as_index=True
    )
    if rows.empty or rows.geometry.iloc[0] is None:
        raise NotInZone(f"No {name} {fid} in this zone")
    bounds = rows.geometry.iloc[0].bounds
    return Found(kind, int(fid), int(rows.index[0]), _grown(bounds, FLAG_MARGIN_M))


def _current(
    position: tuple[str, int] | None, queue: list[QueueItem]
) -> QueueItem | None:
    stored = next((i for i in queue if _item_key(i) == position), None)
    return stored or next((i for i in queue if not i.done), None)


def _item_key(item: QueueItem) -> tuple[str, int]:
    """The layer and fid that name a queue item."""
    return (TILES_LAYER if isinstance(item, TileItem) else FLAGS_LAYER, item.fid)


def _read_position(gpkg) -> tuple[str, int] | None:
    with closing(sqlite3.connect(gpkg)) as con:
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (REVIEW_POSITION_LAYER,),
        ).fetchone()
        row = (
            exists
            and con.execute(
                f'SELECT layer, item_fid FROM "{REVIEW_POSITION_LAYER}"'
            ).fetchone()
        )
    return (row[0], int(row[1])) if row else None


def _store_position(gpkg, item: QueueItem):
    with _writing(gpkg) as con:
        _clear_position(con)
        con.execute(
            f'INSERT INTO "{REVIEW_POSITION_LAYER}" (layer, item_fid) VALUES (?, ?)',
            _item_key(item),
        )


def decide_flag(gpkg, fid: int, decision: str, *, annotator: str) -> tuple[int, ...]:
    """Record ``decision`` on flag ``fid``, with the annotator. Returns the
    labels fids the decision deleted.

    ``real`` on a flag type in ``DELETING_FLAG_TYPES`` also sets label rows
    to ``status = deleted``, with the flag type as the reason and the annotator. Rows
    are never removed.

    On a proposal, ``real`` accepts it and ``not_defect`` rejects it (see
    ``proposals``). Any other decision changes no label.

    * ``stub``: every road row the flag's ``raw_ids`` name. They make up the
      short branch.
    * ``duplicate``: every road row of the covered raw row, the one of the
      two named that the flag sits on (see ``_deleted_raw_ids``). The other
      stays.
    * ``missing_reference_road`` and ``invalid_car_reference_road``: the named
      road rows that lie wholly inside the flag area.
      A named row that runs outside it stays, because part of it matched the
      second source. If named road rows exist but none lies inside, nothing
      is written and ``NothingToDelete`` is raised.

    A decided flag can be decided again. The old decision's deletions are
    undone first: each row goes back to the status, reason and annotator it
    had, unless it changed since. The same decision again changes nothing.
    Refuses a flag whose decision changed since it was read
    (``FlagChangedSinceRead``), and ``real`` on an
    ``additional_reference_road`` flag with no proposal and no ``added`` or
    ``modified`` label row inside its area (``NoRoadDrawn``), because nothing
    would fix it.
    """
    if decision not in FLAG_DECISIONS or decision == PENDING:
        raise ValueError(
            f"decision must be one of {[d for d in FLAG_DECISIONS if d != PENDING]}, "
            f"got {decision!r}"
        )
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    old = _decision(flag["decision"])
    if old == decision:
        return ()
    proposal = None if pd.isna(flag["proposal_fid"]) else int(flag["proposal_fid"])
    if (
        decision == "real"
        and flag["type"] == "additional_reference_road"
        and proposal is None
    ):
        _check_road_drawn(gpkg, flag)
    deletes = flag["type"] in DELETING_FLAG_TYPES
    reason = flag["type"] if deletes and decision == "real" else None
    deleted = _rows_to_delete(gpkg, flag) if reason else []
    with _writing(gpkg) as con:
        # Unchanged here, so a decision written since the read is kept.
        written = con.execute(
            f'UPDATE "{FLAGS_LAYER}" SET decision = ?, annotator = ? '
            "WHERE fid = ? AND coalesce(decision, ?) = ?",
            (decision, annotator, fid, PENDING, old),
        ).rowcount
        if not written:
            raise FlagChangedSinceRead(fid)
        _clear_position(con)
        if deletes:
            _undo_deletions(con, fid, flag["type"], flag["annotator"])
        deleted = [
            row for row in deleted if _delete_row(con, fid, row, reason, annotator)
        ]
        if proposal is not None:
            proposals.undo(con, fid, _or_none(flag["annotator"]), flag["type"])
            if decision == "real":
                proposals.accept(con, fid, proposal, annotator, flag["type"])
            elif decision == "not_defect":
                proposals.reject(con, fid, proposal)
    return tuple(deleted)


@dataclass(frozen=True)
class FixPreview:
    """What ``real`` on a flag does, or did, to the labels, so the annotator
    can check it before deciding: a sentence and the labels fids it changes."""

    text: str
    labels: tuple[int, ...]


def fix_preview(gpkg, fid: int) -> FixPreview:
    """The fix ``real`` on flag ``fid`` applies (see ``decide_flag``), or, on a
    flag already ``real``, the fix it applied. Reads only."""
    flag = _read_flag(gpkg, fid)
    kind = flag["type"]
    done = _decision(flag["decision"]) == "real"
    if pd.notna(flag["proposal_fid"]):
        return _proposal_preview(gpkg, int(flag["proposal_fid"]), kind, done)
    if kind in DELETING_FLAG_TYPES:
        if done:
            rows = _logged_deletions(gpkg, fid)
            return FixPreview(f"real deleted {_road_rows(rows)} as {kind}.", rows)
        try:
            rows = tuple(_rows_to_delete(gpkg, flag))
        except NothingToDelete as refused:
            return FixPreview(f"real is refused: {refused}", ())
        if not rows:
            return FixPreview(
                "real deletes nothing: the rows it names are already deleted.", ()
            )
        return FixPreview(f"real deletes {_road_rows(rows)} as {kind}.", rows)
    if kind == "additional_reference_road" and not done:
        return FixPreview(
            "real needs a road drawn inside the area first. "
            "not_defect if there is no road.",
            (),
        )
    return FixPreview("real records the flag and changes no label. Fix it in QGIS.", ())


def _proposal_preview(gpkg, row, kind, done) -> FixPreview:
    with closing(sqlite3.connect(gpkg)) as con:
        found = con.execute(
            f'SELECT status, data_source FROM "{LABELS_LAYER}" WHERE fid = ?', (row,)
        ).fetchone()
    status, source = found if found else (None, None)
    from_source = f", data source {source}" if source else ""
    if done and status == "added":
        return FixPreview(
            f"real added the proposed road as {kind}{from_source}.", (row,)
        )
    if not done and status == "proposed":
        return FixPreview(
            f"real adds the proposed road as {kind}{from_source}. "
            "not_defect removes it.",
            (row,),
        )
    return FixPreview(
        "The proposed road was changed in QGIS, so a decision changes no label.", ()
    )


def _logged_deletions(gpkg, fid) -> tuple[int, ...]:
    """Labels fids the ``flag_deletions`` log holds for flag ``fid``."""
    with closing(sqlite3.connect(gpkg)) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?", (FLAG_DELETIONS_LAYER,)
        ).fetchone():
            return ()
        rows = con.execute(
            f'SELECT label_fid FROM "{FLAG_DELETIONS_LAYER}" WHERE flag_fid = ? '
            "ORDER BY label_fid",
            (fid,),
        ).fetchall()
    return tuple(r for (r,) in rows)


def _road_rows(rows) -> str:
    return f"{len(rows)} road row" + ("" if len(rows) == 1 else "s")


def _delete_row(con, flag_fid, row, reason, annotator) -> bool:
    """Delete label ``row`` for ``flag_fid`` and log what it was, if it is
    still a road here; a row changed in QGIS since the read is kept."""
    still_roads = ", ".join("?" * len(ROAD_STATUSES))
    was = con.execute(
        f'SELECT status, reason, annotator FROM "{LABELS_LAYER}" '
        f"WHERE fid = ? AND status IN ({still_roads})",
        (row, *ROAD_STATUSES),
    ).fetchone()
    if was is None:
        return False
    con.execute(
        f'INSERT INTO "{FLAG_DELETIONS_LAYER}" '
        "(flag_fid, label_fid, status, reason, annotator) VALUES (?, ?, ?, ?, ?)",
        (flag_fid, row, *was),
    )
    con.execute(
        f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
        "WHERE fid = ?",
        ("deleted", reason, annotator, row),
    )
    return True


def _undo_deletions(con, flag_fid, reason, deleted_by):
    """Put back each row ``flag_fid``'s decision deleted, as the log has it,
    if the row is still deleted as that decision left it.

    A row that another ``real`` deleting flag also names stays deleted, now
    for that flag: its log entry, reason and annotator move to it, so
    changing that flag later puts the row back."""
    logged = con.execute(
        f"SELECT l.fid, l.label_fid, l.status, l.reason, l.annotator, r.raw_id "
        f'FROM "{FLAG_DELETIONS_LAYER}" AS l JOIN "{LABELS_LAYER}" AS r '
        "ON r.fid = l.label_fid WHERE l.flag_fid = ? AND r.status = 'deleted' "
        "AND r.reason IS ? AND r.annotator IS ?",
        (flag_fid, reason, _or_none(deleted_by)),
    ).fetchall()
    others = _other_real_flags(con, flag_fid)
    for log_fid, row, status, was_reason, was_annotator, raw_id in logged:
        holder = next((o for o in others if raw_id in o[1]), None)
        if holder is None:
            con.execute(
                f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
                "WHERE fid = ?",
                (status, was_reason, was_annotator, row),
            )
            continue
        holder_fid, _, holder_reason, holder_annotator = holder
        con.execute(
            f'UPDATE "{FLAG_DELETIONS_LAYER}" SET flag_fid = ? WHERE fid = ?',
            (holder_fid, log_fid),
        )
        con.execute(
            f'UPDATE "{LABELS_LAYER}" SET reason = ?, annotator = ? WHERE fid = ?',
            (holder_reason, holder_annotator, row),
        )
    con.execute(f'DELETE FROM "{FLAG_DELETIONS_LAYER}" WHERE flag_fid = ?', (flag_fid,))


def _other_real_flags(con, flag_fid):
    """(fid, raw_ids, reason, annotator) of every other flag decided ``real``
    whose type deletes rows."""
    types = list(DELETING_FLAG_TYPES)
    geom = gpkg_geometry.column(con, FLAGS_LAYER)
    rows = con.execute(
        f'SELECT fid, type, raw_ids, annotator, "{geom}" FROM "{FLAGS_LAYER}" '
        f"WHERE decision = 'real' AND fid != ? AND type IN ({', '.join('?' * len(types))}) "
        "ORDER BY fid",
        (flag_fid, *types),
    ).fetchall()
    return [
        (
            fid,
            set(
                _deleted_raw_ids(
                    con, kind, parse_raw_ids(raw_ids), gpkg_geometry.decode(blob)
                )
            ),
            kind,
            annotator,
        )
        for fid, kind, raw_ids, annotator, blob in rows
    ]


def _deleted_raw_ids(con, flag_type, raw_ids, location) -> list[int]:
    """The raw_ids whose rows ``real`` on a flag of ``flag_type`` at
    ``location`` deletes.

    A ``duplicate`` flag names two raw rows and sits at the middle of the
    covered one, so that is the raw row whose middle is nearest the flag. The
    other row can run through that point too, so distance to the row itself
    would not tell them apart. Read from ``raw_labels``, the snapshot the
    detector saw. Every other type deletes the rows of all its raw_ids."""
    if flag_type != "duplicate" or not raw_ids:
        return list(raw_ids)
    geom = gpkg_geometry.column(con, RAW_LABELS_LAYER)
    rows = con.execute(
        f'SELECT raw_id, "{geom}" FROM "{RAW_LABELS_LAYER}" '
        f"WHERE raw_id IN ({', '.join('?' * len(raw_ids))}) ORDER BY raw_id",
        list(raw_ids),
    ).fetchall()
    if not rows:
        return list(raw_ids)
    lines = np.array([gpkg_geometry.decode(blob) for _, blob in rows], dtype=object)
    middles = shapely.line_interpolate_point(lines, 0.5, normalized=True)
    covered = rows[int(np.argmin(shapely.distance(location, middles)))][0]
    return [int(covered)]


def _clear_position(con):
    ensure_review_tables(con)
    con.execute(f'DELETE FROM "{REVIEW_POSITION_LAYER}"')


def ensure_review_tables(con):
    """Create the review core's own tables, registered as GeoPackage
    attribute tables so GDAL and QGIS list them, if they are missing."""
    tables = {
        # One row per label row a ``real`` decision deleted, with what it was.
        FLAG_DELETIONS_LAYER: "flag_fid INTEGER NOT NULL, label_fid INTEGER NOT NULL, "
        "status TEXT, reason TEXT, annotator TEXT",
        # At most one row: the layer and fid of the item the annotator moved to.
        REVIEW_POSITION_LAYER: "layer TEXT NOT NULL, item_fid INTEGER NOT NULL",
    }
    for name, columns in (tables | proposals.TABLES).items():
        con.execute(
            f'CREATE TABLE IF NOT EXISTS "{name}" '
            f"(fid INTEGER PRIMARY KEY AUTOINCREMENT, {columns})"
        )
        con.execute(
            "INSERT OR IGNORE INTO gpkg_contents (table_name, data_type, identifier) "
            "VALUES (?, 'attributes', ?)",
            (name, name),
        )


def _read_flag(gpkg, fid):
    flags = pyogrio.read_dataframe(
        gpkg, layer=FLAGS_LAYER, fid_as_index=True, where=f"fid = {int(fid)}"
    )
    if flags.empty:
        raise ValueError(f"{gpkg} has no flag with fid {fid}")
    return flags.iloc[0]


def _check_road_drawn(gpkg, flag):
    """Refuse ``real`` on ``additional_reference_road`` flag ``flag`` unless an
    ``added`` or ``modified`` label row meets its area: the road the flag asks
    for."""
    statuses = ", ".join(f"'{s}'" for s in DRAWN_STATUSES)
    drawn = pyogrio.read_dataframe(
        gpkg,
        layer=LABELS_LAYER,
        bbox=tuple(flag.geometry.bounds),
        where=f"status IN ({statuses})",
        columns=["status"],
    )
    if not shapely.intersects(flag.geometry, drawn.geometry.to_numpy()).any():
        raise NoRoadDrawn(int(flag.name))


def _rows_to_delete(gpkg, flag) -> list[int]:
    """Labels fids of the rows ``real`` on ``flag`` deletes (see ``decide_flag``)."""
    raw_ids = parse_raw_ids(flag["raw_ids"])
    with closing(sqlite3.connect(gpkg)) as con:
        raw_ids = _deleted_raw_ids(con, flag["type"], raw_ids, flag.geometry)
    labels = pyogrio.read_dataframe(gpkg, layer=LABELS_LAYER, fid_as_index=True)
    named = labels[
        labels["raw_id"].isin(raw_ids) & labels["status"].isin(ROAD_STATUSES)
    ]
    if flag["type"] in AREA_DELETING_FLAG_TYPES:
        inside = named[shapely.covers(flag.geometry, named.geometry.to_numpy())]
        if len(named) and inside.empty:
            raise NothingToDelete(int(flag.name), raw_ids)
        named = inside
    return [int(f) for f in named.index]


def review_tile(gpkg, fid: int, *, annotator: str, note: str | None = None):
    """Mark kept tile ``fid`` reviewed, with the annotator and an optional note.
    Reviewing it again replaces the annotator, and the note only when one is
    given."""
    annotator = _checked_annotator(annotator)
    tiles = pyogrio.read_dataframe(
        gpkg, layer=TILES_LAYER, read_geometry=False, where=f"fid = {int(fid)}"
    )
    if tiles.empty or tiles["status"].iloc[0] != "kept":
        raise ValueError(f"{gpkg}: tile {fid} is not a kept tile")
    with _writing(gpkg) as con:
        _clear_position(con)
        con.execute(
            f'UPDATE "{TILES_LAYER}" SET reviewed = 1, note = coalesce(?, note), '
            "annotator = ? WHERE fid = ?",
            (note, annotator, fid),
        )


def progress(gpkg) -> Progress:
    """Flags decided and kept tiles reviewed, out of the zone's queue."""
    return snapshot(gpkg).progress()


def _checked_annotator(annotator) -> str:
    if not isinstance(annotator, str) or not annotator.strip():
        raise ValueError(f"annotator must be a non-empty name, got {annotator!r}")
    return annotator.strip()


@contextmanager
def _writing(gpkg):
    """A plain SQLite connection to ``gpkg`` in one transaction, committed on
    success and rolled back on error."""
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        yield con


def _or_none(value):
    return None if pd.isna(value) else value


def _decision(value) -> str:
    """A flag's decision, with an empty one read as pending."""
    return PENDING if pd.isna(value) else str(value)


def _grown(bounds, margin) -> Extent:
    minx, miny, maxx, maxy = bounds
    return (minx - margin, miny - margin, maxx + margin, maxy + margin)
