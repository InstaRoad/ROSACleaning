"""Review core: the review queue and chips over one zone GeoPackage, with no
QGIS import.

Every call reads the GeoPackage afresh and every action is written straight
into it, so there is no state outside the file. The QGIS plugin and the CLI
are thin layers over these functions.
"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
import shapely

from sentinel2data.cleaning import gpkg_geometry, proposals
from sentinel2data.cleaning.contract import (
    CHIP_COLUMNS,
    CHIP_ROWS,
    CHIPS_LAYER,
    DETECTOR_RUNS_LAYER,
    FLAG_DELETIONS_LAYER,
    FLAG_SOURCES,
    FLAG_TYPES,
    FLAGS_LAYER,
    LABEL_BASES,
    LABEL_REASONS,
    LABELS_LAYER,
    PROPOSAL_ROWS_LAYER,
    RAW_LABELS_LAYER,
    REFERENCE_COPIES_LAYER,
    REFERENCE_LAYER,
    REVIEW_POSITION_LAYER,
    ROAD_STATUSES,
    TILES_LAYER,
    is_reviewed,
    parse_raw_ids,
    reference_label_class,
    reference_of,
)
from sentinel2data.cleaning.detect import reference_path
from sentinel2data.cleaning.packager import package_label_base

# Flag types whose Apply fix deletes label rows, with the flag type as the
# rows' reason.
DELETING_FLAG_TYPES = (
    "stub",
    "missing_reference_road",
    "invalid_car_reference_road",
    "duplicate",
)
assert set(DELETING_FLAG_TYPES) <= set(LABEL_REASONS["deleted"])
# Deleting flag types that are areas: Apply fix deletes only the named rows
# lying wholly inside the area.
AREA_DELETING_FLAG_TYPES = ("missing_reference_road", "invalid_car_reference_road")

# Label statuses that count as the road an ``additional_reference_road`` flag
# asks for: one drawn by hand, or an existing road reshaped to cover it.
DRAWN_STATUSES = ("added", "modified")

# A flag's map extent is its bounds grown by this much on every side.
FLAG_MARGIN_M = 50.0

Extent = tuple[float, float, float, float]  # minx, miny, maxx, maxy


class FlagChangedSinceRead(Exception):
    """Someone else changed the flag between the read and the write."""

    def __init__(self, fid):
        self.fid = fid
        super().__init__(f"Flag {fid} was changed by someone else since it was read.")


class NoRoadDrawn(Exception):
    """Apply fix on an ``additional_reference_road`` flag with no road drawn
    inside it."""

    def __init__(self, fid):
        self.fid = fid
        super().__init__(
            f"Flag {fid} is an additional_reference_road flag with no road drawn "
            "inside it, so Apply fix would close it with nothing fixed. Draw the "
            "road by hand from the aerial imagery (L in the panel), then press A. "
            "If there is no road, mark it reviewed (V)."
        )


class NothingToDelete(Exception):
    """Apply fix on a deleting flag whose label rows can't be deleted from the
    queue."""

    def __init__(self, fid, raw_ids):
        self.fid, self.raw_ids = fid, raw_ids
        super().__init__(
            f"Flag {fid} names road rows (raw_id {raw_ids}) that run outside it, so "
            "deleting them would delete roads it does not cover. Split them by hand "
            "at the area's edge (C in the panel), then press A."
        )


class NoFixToUndo(Exception):
    """Undo fix on a flag whose fix was never applied, or was undone."""

    def __init__(self, fid):
        self.fid = fid
        super().__init__(f"Flag {fid} has no fix or rejection to undo.")


class ReferenceAlreadyCopied(Exception):
    """Copy of a reference road that has already been copied into this zone."""

    def __init__(self, fids):
        self.fids = tuple(fids)
        ids = ", ".join(str(f) for f in self.fids)
        noun = "road" if len(self.fids) == 1 else "roads"
        verb = "was" if len(self.fids) == 1 else "were"
        super().__init__(f"Reference {noun} {ids} {verb} already copied into this zone.")


# The kinds of queue item. A proposal is a flag with a ``proposed`` label row.
ITEM_KINDS = ("proposal", "flag")

# Chip traversal patterns across the zone's whole chip grid (kept tiles only).
CHIP_ORDERS = ("rows", "snake_rows", "columns", "snake_columns")
DEFAULT_CHIP_ORDER = "snake_rows"


@dataclass(frozen=True)
class FlagItem:
    fid: int
    type: str
    detector: str
    source: str
    is_proposal: bool
    reviewed: bool
    # Read from the logs: Apply fix deleted rows or accepted the proposal,
    # or Reject removed the proposed row. Undo fix clears both.
    fix_applied: bool
    rejected: bool
    location: tuple[float, float]  # a point on the flag
    extent: Extent
    # The chip containing the flag's representative point (first in chip order
    # on a shared edge), or None when the point lies in no chip.
    chip_fid: int | None
    chip: int | None

    @property
    def kind(self) -> str:
        return "proposal" if self.is_proposal else "flag"

    @property
    def done(self) -> bool:
        return self.reviewed


@dataclass(frozen=True)
class ChipItem:
    """One chip of a kept tile in the zone's ``chips`` layer."""

    fid: int
    tile_fid: int
    tile_id: str
    row: int
    col: int
    chip: int
    reviewed: bool
    extent: Extent


@dataclass(frozen=True)
class ChipReview:
    """What marking or unmarking one chip changed."""

    chip_fid: int
    chip: int
    reviewed: bool
    flags_reviewed: int
    proposals_rejected: int


QueueItem = FlagItem


@dataclass(frozen=True)
class QueueFilter:
    """Which items the queue keeps. Every field given must match. None keeps
    everything."""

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
            self.flag_type in (None, item.type)
            and self.source in (None, item.source)
        )


@dataclass(frozen=True)
class Progress:
    """How far through its review a zone is: reviewed chips out of chips, and
    reviewed flags out of queued flags."""

    flags_reviewed: int
    flags_total: int
    chips_reviewed: int
    chips_total: int

    @property
    def done(self) -> int:
        return self.chips_reviewed

    @property
    def total(self) -> int:
        return self.chips_total

    @property
    def remaining(self) -> int:
        return self.chips_total - self.chips_reviewed


@dataclass(frozen=True)
class Snapshot:
    """One read of a zone's review state: every flag (hidden detectors' flags
    included), every chip, the hidden detectors and the stored positions. The
    queue, the current item, the current chip and progress all come from it, so
    a caller that needs several of them reads the GeoPackage once."""

    items: tuple[FlagItem, ...]
    chips: tuple[ChipItem, ...]
    hidden: frozenset[str]
    position: tuple[str, int] | None
    chip_position: int | None = None

    def queue(self, queue_filter: QueueFilter | None = None) -> list[FlagItem]:
        """See ``build_queue``."""
        return [
            i
            for i in self.items
            if i.detector not in self.hidden
            and (queue_filter is None or queue_filter.keeps(i))
        ]

    def current(self, queue_filter: QueueFilter | None = None) -> FlagItem | None:
        """See ``current_item``."""
        return _current(self.position, self.queue(queue_filter))

    def current_chip(self) -> ChipItem | None:
        """See ``current_chip``."""
        return _current_chip(self.chip_position, list(self.chips))

    def progress(self) -> Progress:
        """See ``progress``."""
        flags = self.queue()
        return Progress(
            flags_reviewed=sum(i.done for i in flags),
            flags_total=len(flags),
            chips_reviewed=sum(c.reviewed for c in self.chips),
            chips_total=len(self.chips),
        )


def order_chips(
    chip_items: list[ChipItem] | tuple[ChipItem, ...],
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> list[ChipItem]:
    """Order ``chip_items`` across the zone's whole chip grid (tiles by row and
    column, each with its 4x4 chips), skipping non-kept tiles."""
    if chip_order not in CHIP_ORDERS:
        raise ValueError(
            f"chip order must be one of {CHIP_ORDERS}, got {chip_order!r}"
        )

    def key(chip: ChipItem) -> tuple[int, int, int]:
        cr, cc = divmod(chip.chip - 1, CHIP_COLUMNS)
        gr = chip.row * CHIP_ROWS + cr
        gc = chip.col * CHIP_COLUMNS + cc
        if chip_order == "rows":
            return (gr, gc, chip.fid)
        if chip_order == "snake_rows":
            return (gr, gc if gr % 2 == 0 else -gc, chip.fid)
        if chip_order == "columns":
            return (gc, gr, chip.fid)
        return (gc, gr if gc % 2 == 0 else -gr, chip.fid)

    return sorted(chip_items, key=key)


def snapshot(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> Snapshot:
    """Read the zone's review state once (see ``Snapshot``)."""
    flag_items, chip_items = _all_items_and_chips(gpkg, chip_order=chip_order)
    positions = _read_positions(gpkg)
    flag_fid = positions.get(FLAGS_LAYER)
    return Snapshot(
        items=tuple(flag_items),
        chips=tuple(chip_items),
        hidden=frozenset(hidden_detectors(gpkg)),
        position=None if flag_fid is None else (FLAGS_LAYER, flag_fid),
        chip_position=positions.get(CHIPS_LAYER),
    )


def build_queue(
    gpkg,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> list[FlagItem]:
    """Every queued flag in chip order, then north to south, then west to east,
    then by fid, keeping only the flags ``queue_filter`` keeps."""
    return snapshot(gpkg, chip_order=chip_order).queue(queue_filter)


def chips(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> list[ChipItem]:
    """Every chip in the zone, ordered by ``chip_order``."""
    return list(snapshot(gpkg, chip_order=chip_order).chips)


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


def _all_items_and_chips(
    gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER
) -> tuple[list[FlagItem], list[ChipItem]]:
    if chip_order not in CHIP_ORDERS:
        raise ValueError(
            f"chip order must be one of {CHIP_ORDERS}, got {chip_order!r}"
        )
    tiles = pyogrio.read_dataframe(gpkg, layer=TILES_LAYER, fid_as_index=True)
    chips_df = pyogrio.read_dataframe(gpkg, layer=CHIPS_LAYER, fid_as_index=True)
    flags = pyogrio.read_dataframe(gpkg, layer=FLAGS_LAYER, fid_as_index=True)
    tiles = tiles.sort_values(["row", "col"], kind="stable")
    fixed, rejected = _logged_fixes(gpkg)

    canonical_chips, ordered_chips = _ordered_chips(chips_df, tiles)
    chip_items = order_chips(canonical_chips, chip_order)

    if flags.empty:
        return [], chip_items

    points = shapely.point_on_surface(flags.geometry.to_numpy())
    if tiles.empty:
        tile_pos = np.zeros(len(points), dtype=int)
    else:
        near_point, near_tile = shapely.STRtree(tiles.geometry.to_numpy()).query_nearest(
            points, all_matches=True
        )
        # query_nearest gives every tied tile; tiles are sorted, so the lowest
        # position is the first in row-column order.
        tile_pos = np.full(len(points), len(tiles), dtype=int)
        np.minimum.at(tile_pos, near_point, near_tile)

    chip_pos = _assign_chips(points, ordered_chips)
    order = np.lexsort(
        (
            flags.index.to_numpy(),
            shapely.get_x(points),
            -shapely.get_y(points),
            tile_pos,
            flags["proposal_fid"].isna().to_numpy(),  # proposals first
        )
    )
    reviewed_flags = is_reviewed(flags)
    flag_items = []
    for i in order:
        cpos = int(chip_pos[i])
        if cpos < len(canonical_chips):
            chip_fid, chip_num = canonical_chips[cpos].fid, canonical_chips[cpos].chip
        else:
            chip_fid, chip_num = None, None
        flag_items.append(
            FlagItem(
                fid=int(flags.index[i]),
                type=str(flags["type"].iloc[i]),
                detector=str(flags["detector"].iloc[i]),
                source=str(flags["source"].iloc[i]),
                is_proposal=bool(pd.notna(flags["proposal_fid"].iloc[i])),
                reviewed=bool(reviewed_flags.iloc[i]),
                fix_applied=int(flags.index[i]) in fixed,
                rejected=int(flags.index[i]) in rejected,
                location=(
                    float(shapely.get_x(points[i])),
                    float(shapely.get_y(points[i])),
                ),
                extent=_grown(flags.geometry.iloc[i].bounds, FLAG_MARGIN_M),
                chip_fid=chip_fid,
                chip=chip_num,
            )
        )
    return flag_items, chip_items


def _ordered_chips(chips_df, tiles):
    """Return ``(ChipItem list, sorted GeoDataFrame)`` in ``(row, col, chip)``
    order."""
    if chips_df.empty:
        return [], chips_df
    tile_meta = tiles[["tile_id", "row", "col"]]
    joined = chips_df.join(tile_meta, on="tile_fid")
    ordered = joined.sort_values(["row", "col", "chip"], kind="stable")
    reviewed_chips = is_reviewed(ordered)
    items = [
        ChipItem(
            fid=int(fid),
            tile_fid=int(row["tile_fid"]),
            tile_id=str(row["tile_id"]),
            row=int(row["row"]),
            col=int(row["col"]),
            chip=int(row["chip"]),
            reviewed=bool(rev),
            extent=tuple(float(v) for v in row.geometry.bounds),
        )
        for (fid, row), rev in zip(ordered.iterrows(), reviewed_chips)
    ]
    return items, ordered


def _assign_chips(points, ordered_chips) -> np.ndarray:
    """Index in ``ordered_chips`` of the chip containing each point (first in
    chip order on a shared edge), or ``len(ordered_chips)`` when a point lies
    in no chip."""
    n_chips = len(ordered_chips)
    chip_pos = np.full(len(points), n_chips, dtype=int)
    if n_chips == 0 or len(points) == 0:
        return chip_pos
    hit_point, hit_chip = shapely.STRtree(ordered_chips.geometry.to_numpy()).query(
        points, predicate="intersects"
    )
    np.minimum.at(chip_pos, hit_point, hit_chip)
    return chip_pos


def current_item(gpkg, queue_filter: QueueFilter | None = None) -> FlagItem | None:
    """The item the annotator is on: the stored position, when it is in the
    queue, or else the first item that is not done. None when all are done.

    The position is stored by the ``go_*`` functions and cleared by every
    action, so reopening the zone resumes where the annotator was. The
    review service then stores the next item with ``go_past``."""
    return snapshot(gpkg).current(queue_filter)


def current_chip(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> ChipItem | None:
    """The chip the annotator is on: the stored chip position when valid, else
    the first unreviewed chip, else the first chip. None when the zone has no
    chips."""
    return snapshot(gpkg, chip_order=chip_order).current_chip()


def go_previous_chip(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> ChipItem | None:
    """Step to the chip before the current one and store it. None, and no move,
    at the first chip or when the zone has no chips."""
    snap = snapshot(gpkg, chip_order=chip_order)
    ordered = list(snap.chips)
    current = _current_chip(snap.chip_position, ordered)
    if current is None:
        return None
    at = ordered.index(current)
    if at == 0:
        return None
    target = ordered[at - 1]
    _store_chip_position(gpkg, target.fid)
    return target


def go_next_chip(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> ChipItem | None:
    """Step to the chip after the current one and store it. None, and no move,
    at the last chip or when the zone has no chips."""
    snap = snapshot(gpkg, chip_order=chip_order)
    ordered = list(snap.chips)
    current = _current_chip(snap.chip_position, ordered)
    if current is None or current == ordered[-1]:
        return None
    target = ordered[ordered.index(current) + 1]
    _store_chip_position(gpkg, target.fid)
    return target


def go_to_chip(gpkg, fid: int, *, chip_order: str = DEFAULT_CHIP_ORDER) -> ChipItem:
    """Jump to chip ``fid`` and store it as the current chip. Refuses an
    unknown fid."""
    ordered = list(snapshot(gpkg, chip_order=chip_order).chips)
    target = next((c for c in ordered if c.fid == int(fid)), None)
    if target is None:
        raise ValueError(f"{gpkg} has no chip with fid {fid}")
    _store_chip_position(gpkg, target.fid)
    return target


def set_chip_reviewed(
    gpkg, fid: int, reviewed: bool, *, annotator: str
) -> ChipReview:
    """Mark chip ``fid`` reviewed, or unmark it, with ``annotator``.

    Marking a chip reviewed sets ``reviewed`` and ``annotator`` on the chip and
    on every unreviewed queued flag whose representative point lies in the chip,
    and rejects every pending proposal among them. Already-reviewed flags and
    hidden detectors' flags are left untouched.

    Unmarking a chip sets only the chip back to unreviewed, leaving all flags
    and labels untouched.
    """
    annotator = _checked_annotator(annotator)
    snap = snapshot(gpkg)
    chip = next((c for c in snap.chips if c.fid == int(fid)), None)
    if chip is None:
        raise ValueError(f"{gpkg} has no chip with fid {fid}")

    reviewed = bool(reviewed)
    if not reviewed:
        with _writing(gpkg) as con:
            ensure_review_tables(con)
            con.execute(
                f'UPDATE "{CHIPS_LAYER}" SET reviewed = 0, annotator = ? '
                "WHERE fid = ?",
                (annotator, chip.fid),
            )
            _store_layer_position(con, CHIPS_LAYER, chip.fid)
        return ChipReview(
            chip_fid=chip.fid,
            chip=chip.chip,
            reviewed=False,
            flags_reviewed=0,
            proposals_rejected=0,
        )

    pending = [
        item
        for item in snap.queue()
        if item.chip_fid == chip.fid and not item.reviewed
    ]
    flags_df = (
        pyogrio.read_dataframe(
            gpkg,
            layer=FLAGS_LAYER,
            read_geometry=False,
            fid_as_index=True,
            columns=["proposal_fid"],
        )
        if pending
        else None
    )
    fixed, rejected = _logged_fixes(gpkg) if pending else (set(), set())
    proposals_rejected = 0
    with _writing(gpkg) as con:
        ensure_review_tables(con)
        for item in pending:
            con.execute(
                f'UPDATE "{FLAGS_LAYER}" SET reviewed = 1, annotator = ? '
                "WHERE fid = ?",
                (annotator, item.fid),
            )
            proposal = _proposal_of(flags_df.loc[item.fid])
            if (
                proposal is not None
                and item.fid not in fixed
                and item.fid not in rejected
                and proposals.reject(con, item.fid, proposal)
            ):
                proposals_rejected += 1
        con.execute(
            f'UPDATE "{CHIPS_LAYER}" SET reviewed = 1, annotator = ? WHERE fid = ?',
            (annotator, chip.fid),
        )
        _store_layer_position(con, CHIPS_LAYER, chip.fid)
        if snap.position is not None and snap.position[1] in {i.fid for i in pending}:
            _clear_position(con, FLAGS_LAYER)
    return ChipReview(
        chip_fid=chip.fid,
        chip=chip.chip,
        reviewed=True,
        flags_reviewed=len(pending),
        proposals_rejected=proposals_rejected,
    )


def go_back(gpkg, queue_filter: QueueFilter | None = None) -> FlagItem | None:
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


def go_forward(gpkg, queue_filter: QueueFilter | None = None) -> FlagItem | None:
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
) -> FlagItem | None:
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
) -> FlagItem | None:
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
) -> FlagItem | None:
    """Store the first item not done after the one on ``layer`` with ``fid``
    as the position, so actions walk the queue to the next unreviewed item.
    When none follows, or the item is not in the queue, clear the position
    instead, so the current item is the first not done. Returns the stored
    item."""
    queue = snapshot(gpkg).queue(queue_filter)
    at = next((n for n, i in enumerate(queue) if _item_key(i) == (layer, fid)), None)
    following = (
        None if at is None else next((i for i in queue[at + 1 :] if not i.done), None)
    )
    if following is None:
        with _writing(gpkg) as con:
            _clear_position(con)
        return None
    _store_position(gpkg, following)
    return following


def stay_on(
    gpkg, layer: str, fid: int, queue_filter: QueueFilter | None = None
) -> FlagItem | None:
    """Store the item on ``layer`` with ``fid`` as the position, so an action
    sent with ``stay`` leaves the annotator on it, where ``go_past`` would
    walk on. One not in the queue clears the position instead. Returns the
    stored item."""
    queue = snapshot(gpkg).queue(queue_filter)
    item = next((i for i in queue if _item_key(i) == (layer, fid)), None)
    if item is None:
        with _writing(gpkg) as con:
            _clear_position(con)
        return None
    _store_position(gpkg, item)
    return item


def go_to(
    gpkg, kind: str, fid: int, queue_filter: QueueFilter | None = None
) -> FlagItem:
    """Jump to the queue item of ``kind`` and ``fid`` and store it as the
    position. Refuses an item that is not in the (filtered) queue."""
    queue = snapshot(gpkg).queue(queue_filter)
    item = next((i for i in queue if i.kind == kind and i.fid == fid), None)
    if item is None:
        raise ValueError(f"no {kind} with fid {fid} in this queue")
    _store_position(gpkg, item)
    return item


def select_flag(gpkg, fid: int, queue_filter: QueueFilter | None = None) -> FlagItem:
    """Make the queued flag with ``fid`` (proposal or plain flag) the current
    item and store it as the position. Refuses a flag not in the (filtered)
    queue."""
    queue = snapshot(gpkg).queue(queue_filter)
    item = next((i for i in queue if isinstance(i, FlagItem) and i.fid == fid), None)
    if item is None:
        raise ValueError(f"no flag with fid {fid} in this queue")
    _store_position(gpkg, item)
    return item


def flag_roads(gpkg, fid: int) -> tuple[int, ...]:
    """Labels fids belonging to flag ``fid``: its ``proposal_fid`` row when it
    is a proposal (if still present in labels), otherwise every label row
    whose ``raw_id`` is listed in ``raw_ids``, ordered by fid."""
    with closing(sqlite3.connect(gpkg)) as con:
        row = con.execute(
            f'SELECT raw_ids, proposal_fid FROM "{FLAGS_LAYER}" WHERE fid = ?',
            (int(fid),),
        ).fetchone()
        if row is None:
            return ()
        raw_ids_text, proposal_fid = row
        if proposal_fid is not None:
            found = con.execute(
                f'SELECT fid FROM "{LABELS_LAYER}" WHERE fid = ?',
                (int(proposal_fid),),
            ).fetchone()
            return (int(found[0]),) if found else ()
        raw_ids = parse_raw_ids(raw_ids_text)
        if not raw_ids:
            return ()
        placeholders = ", ".join("?" * len(raw_ids))
        rows = con.execute(
            f'SELECT fid FROM "{LABELS_LAYER}" WHERE raw_id IN ({placeholders}) '
            "ORDER BY fid",
            raw_ids,
        ).fetchall()
    return tuple(int(r) for (r,) in rows)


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
    position: tuple[str, int] | None, queue: list[FlagItem]
) -> FlagItem | None:
    stored = next((i for i in queue if _item_key(i) == position), None)
    return stored or next((i for i in queue if not i.done), None)


def _current_chip(position: int | None, ordered: list[ChipItem]) -> ChipItem | None:
    if not ordered:
        return None
    stored = next((c for c in ordered if c.fid == position), None)
    if stored is not None:
        return stored
    return next((c for c in ordered if not c.reviewed), ordered[0])


def _item_key(item: FlagItem) -> tuple[str, int]:
    """The layer and fid that name a queue item."""
    return (FLAGS_LAYER, item.fid)


def _read_positions(gpkg) -> dict[str, int]:
    with closing(sqlite3.connect(gpkg)) as con:
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (REVIEW_POSITION_LAYER,),
        ).fetchone()
        if not exists:
            return {}
        rows = con.execute(
            f'SELECT layer, item_fid FROM "{REVIEW_POSITION_LAYER}"'
        ).fetchall()
    return {layer: int(fid) for layer, fid in rows}


def _store_position(gpkg, item: FlagItem):
    layer, fid = _item_key(item)
    with _writing(gpkg) as con:
        _store_layer_position(con, layer, fid)


def _store_chip_position(gpkg, fid: int):
    with _writing(gpkg) as con:
        _store_layer_position(con, CHIPS_LAYER, fid)


def _store_layer_position(con, layer: str, fid: int):
    _clear_position(con, layer)
    con.execute(
        f'INSERT INTO "{REVIEW_POSITION_LAYER}" (layer, item_fid) VALUES (?, ?)',
        (layer, int(fid)),
    )


def apply_fix(gpkg, fid: int, *, annotator: str) -> tuple[int, ...]:
    """Apply flag ``fid``'s fix and mark it reviewed, with the annotator.
    Returns the labels fids the fix deleted.

    On a flag type in ``DELETING_FLAG_TYPES`` it sets label rows to ``status
    = deleted``, with the flag type as the reason and the annotator. Rows are
    never removed.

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

    On a proposal it accepts the proposed row (see ``proposals``), first
    undoing a Reject. Any other flag is only marked reviewed.

    A flag whose fix is applied already changes nothing. Refuses a flag
    changed since it was read (``FlagChangedSinceRead``), and an
    ``additional_reference_road`` flag with no proposal and no ``added`` or
    ``modified`` label row inside its area (``NoRoadDrawn``), because nothing
    would fix it.
    """
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    fixed, rejected = _logged_fixes(gpkg, fid)
    if fid in fixed:
        return ()
    proposal = _proposal_of(flag)
    if flag["type"] == "additional_reference_road" and proposal is None:
        _check_road_drawn(gpkg, flag)
    deletes = flag["type"] in DELETING_FLAG_TYPES
    deleted = _rows_to_delete(gpkg, flag, held=True) if deletes else []
    with _writing(gpkg) as con:
        _mark(con, flag, True, annotator)
        deleted = [
            row
            for row in deleted
            if _delete_row(con, fid, row, flag["type"], annotator)
        ]
        if proposal is not None:
            if fid in rejected:
                proposals.undo(con, fid, flag["type"])
            proposals.accept(con, fid, proposal, annotator, flag["type"])
    return tuple(deleted)


def reject(gpkg, fid: int, *, annotator: str):
    """Reject proposal ``fid``: remove its proposed row and mark it reviewed,
    with the annotator, first undoing an Apply fix. A proposal rejected
    already changes nothing. Refuses a flag that is not a proposal."""
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    proposal = _proposal_of(flag)
    if proposal is None:
        raise ValueError(
            f"Flag {fid} is not a proposal, so there is nothing to reject. "
            "Mark it reviewed (V) instead."
        )
    fixed, rejected = _logged_fixes(gpkg, fid)
    if fid in rejected:
        return
    with _writing(gpkg) as con:
        _mark(con, flag, True, annotator)
        if fid in fixed:
            proposals.undo(con, fid, flag["type"])
        proposals.reject(con, fid, proposal)


def set_reviewed(gpkg, fid: int, reviewed: bool, *, annotator: str):
    """Mark flag ``fid`` reviewed, or not, with the annotator. Changes no
    label: a fix applied stays applied."""
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    with _writing(gpkg) as con:
        _mark(con, flag, bool(reviewed), annotator)


def undo_fix(gpkg, fid: int, *, annotator: str):
    """Put back what Apply fix or Reject did to the labels for flag ``fid``,
    as the logs have it, leaving whatever changed since as it is. The flag
    keeps its ``reviewed`` and takes the annotator.

    * A deleted row goes back to the status, reason and annotator it had,
      while it is still deleted for the flag's type. A row another flag's
      fix also deletes stays deleted, now for that flag.
    * An accepted proposal goes back to ``proposed``, and a rejected one's
      row comes back (see ``proposals.undo``).

    Refuses a flag with nothing to undo (``NoFixToUndo``)."""
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    fixed, rejected = _logged_fixes(gpkg, fid)
    if fid not in fixed | rejected:
        raise NoFixToUndo(fid)
    with _writing(gpkg) as con:
        _mark(con, flag, _is_set(flag["reviewed"]), annotator)
        _undo_deletions(con, fid, flag["type"])
        proposals.undo(con, fid, flag["type"])


def _mark(con, flag, reviewed: bool, annotator: str):
    """Write ``reviewed`` and the annotator on ``flag``, unless someone
    changed either since it was read (``FlagChangedSinceRead``), and clear
    the stored flag position."""
    fid = int(flag.name)
    written = con.execute(
        f'UPDATE "{FLAGS_LAYER}" SET reviewed = ?, annotator = ? '
        "WHERE fid = ? AND coalesce(reviewed, 0) = ? AND annotator IS ?",
        (
            int(reviewed),
            annotator,
            fid,
            int(_is_set(flag["reviewed"])),
            _or_none(flag["annotator"]),
        ),
    ).rowcount
    if not written:
        raise FlagChangedSinceRead(fid)
    _clear_position(con)


def _proposal_of(flag) -> int | None:
    """The labels fid of ``flag``'s proposed row, or None if it is no proposal."""
    return None if pd.isna(flag["proposal_fid"]) else int(flag["proposal_fid"])


def _logged_fixes(gpkg, fid: int | None = None) -> tuple[set[int], set[int]]:
    """The fids of flags whose fix is applied, and of proposals rejected, as
    the logs hold them: a flag with rows in ``flag_deletions`` or an accepted
    row in ``proposal_rows`` has its fix applied, and one with a removed row
    in ``proposal_rows`` was rejected. Only flag ``fid``, when given.

    ``reviewed`` cannot say this: an annotator may unmark a fixed flag, and
    a reviewed flag may have no fix."""
    where, args = ("WHERE flag_fid = ?", (fid,)) if fid is not None else ("", ())
    fixed, rejected = set(), set()
    with closing(sqlite3.connect(gpkg)) as con:
        tables = {
            name
            for (name,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if FLAG_DELETIONS_LAYER in tables:
            fixed |= {
                f
                for (f,) in con.execute(
                    f'SELECT DISTINCT flag_fid FROM "{FLAG_DELETIONS_LAYER}" {where}',
                    args,
                )
            }
        if PROPOSAL_ROWS_LAYER in tables:
            for f, removed in con.execute(
                f'SELECT DISTINCT flag_fid, removed FROM "{PROPOSAL_ROWS_LAYER}" '
                f"{where}",
                args,
            ):
                (rejected if removed else fixed).add(f)
    return fixed, rejected


@dataclass(frozen=True)
class FixPreview:
    """What Apply fix on a flag does, or did, to the labels, so the annotator
    can check it before acting: a sentence and the labels fids it changes."""

    text: str
    labels: tuple[int, ...]


def fix_preview(gpkg, fid: int) -> FixPreview:
    """The fix Apply fix on flag ``fid`` applies (see ``apply_fix``), or, once
    applied or rejected, what it did. Reads only."""
    flag = _read_flag(gpkg, fid)
    kind = flag["type"]
    fixed, rejected = _logged_fixes(gpkg, fid)
    done = fid in fixed
    if fid in rejected:
        return FixPreview(
            "Reject removed the proposed road. Undo fix puts it back.", ()
        )
    if pd.notna(flag["proposal_fid"]):
        return _proposal_preview(gpkg, int(flag["proposal_fid"]), kind, done)
    if kind in DELETING_FLAG_TYPES:
        if done:
            rows = _logged_deletions(gpkg, fid)
            them = "it" if len(rows) == 1 else "them"
            return FixPreview(
                f"The fix deleted {_road_rows(rows)} as {kind}. "
                f"Undo fix puts {them} back.",
                rows,
            )
        try:
            rows = tuple(_rows_to_delete(gpkg, flag))
        except NothingToDelete as refused:
            return FixPreview(f"Apply fix is refused: {refused}", ())
        if not rows:
            return FixPreview(
                "Apply fix deletes nothing: the rows it names are already deleted.",
                (),
            )
        return FixPreview(f"Apply fix deletes {_road_rows(rows)} as {kind}.", rows)
    if kind == "additional_reference_road" and not _is_set(flag["reviewed"]):
        return FixPreview(
            "Apply fix needs a road drawn inside the area first. "
            "Mark it reviewed (V) if there is no road.",
            (),
        )
    return FixPreview(
        "Apply fix marks the flag reviewed and changes no label. Fix it by hand.", ()
    )


def _proposal_preview(gpkg, row, kind, done) -> FixPreview:
    with closing(sqlite3.connect(gpkg)) as con:
        found = con.execute(
            f'SELECT status, data_source FROM "{LABELS_LAYER}" WHERE fid = ?', (row,)
        ).fetchone()
    status, source = found if found else (None, None)
    from_source = f", data source {source}" if source else ""
    if done and status == "added":
        return FixPreview(
            f"The fix added the proposed road as {kind}{from_source}. "
            "Undo fix makes it a proposal again.",
            (row,),
        )
    if not done and status == "proposed":
        return FixPreview(
            f"Apply fix adds the proposed road as {kind}{from_source}. "
            "Reject removes it.",
            (row,),
        )
    return FixPreview(
        "The proposed road was changed by hand, so Apply fix and Reject change "
        "no label.",
        (),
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
    still a road here; a row changed in QGIS since the read is kept.

    A row another flag's fix deleted already is logged for this flag too,
    with what it was before that fix, so it stays deleted until no fix holds
    it (see ``_undo_deletions``). Returns whether this fix deleted the row."""
    still_roads = ", ".join("?" * len(ROAD_STATUSES))
    was = con.execute(
        f'SELECT status, reason, annotator FROM "{LABELS_LAYER}" '
        f"WHERE fid = ? AND status IN ({still_roads})",
        (row, *ROAD_STATUSES),
    ).fetchone()
    if was is None:
        held = con.execute(
            f'SELECT l.status, l.reason, l.annotator FROM "{FLAG_DELETIONS_LAYER}" '
            f'AS l JOIN "{LABELS_LAYER}" AS r ON r.fid = l.label_fid '
            "WHERE l.label_fid = ? AND l.flag_fid != ? AND r.status = 'deleted' "
            "ORDER BY l.fid LIMIT 1",
            (row, flag_fid),
        ).fetchone()
        if held is not None:
            _log_deletion(con, flag_fid, row, held)
        return False
    _log_deletion(con, flag_fid, row, was)
    con.execute(
        f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
        "WHERE fid = ?",
        ("deleted", reason, annotator, row),
    )
    return True


def _log_deletion(con, flag_fid, row, was):
    con.execute(
        f'INSERT INTO "{FLAG_DELETIONS_LAYER}" '
        "(flag_fid, label_fid, status, reason, annotator) VALUES (?, ?, ?, ?, ?)",
        (flag_fid, row, *was),
    )


def _undo_deletions(con, flag_fid, reason):
    """Put back each row flag ``flag_fid``'s fix deleted, as the log has it,
    if the row is still deleted for ``reason``, the flag's type.

    A row another flag's fix also logged stays deleted, now for that flag:
    the row takes that flag's type as reason and its annotator, so undoing
    that fix later puts the row back."""
    logged = con.execute(
        f"SELECT l.label_fid, l.status, l.reason, l.annotator "
        f'FROM "{FLAG_DELETIONS_LAYER}" AS l JOIN "{LABELS_LAYER}" AS r '
        "ON r.fid = l.label_fid WHERE l.flag_fid = ? AND r.status = 'deleted' "
        "AND r.reason IS ?",
        (flag_fid, reason),
    ).fetchall()
    for row, status, was_reason, was_annotator in logged:
        holder = con.execute(
            f'SELECT f.type, f.annotator FROM "{FLAG_DELETIONS_LAYER}" AS l '
            f'JOIN "{FLAGS_LAYER}" AS f ON f.fid = l.flag_fid '
            "WHERE l.label_fid = ? AND l.flag_fid != ? ORDER BY l.fid LIMIT 1",
            (row, flag_fid),
        ).fetchone()
        restored = (
            ("deleted", *holder) if holder else (status, was_reason, was_annotator)
        )
        con.execute(
            f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ? '
            "WHERE fid = ?",
            (*restored, row),
        )
    con.execute(f'DELETE FROM "{FLAG_DELETIONS_LAYER}" WHERE flag_fid = ?', (flag_fid,))


def _deleted_raw_ids(con, flag_type, raw_ids, location) -> list[int]:
    """The raw_ids whose rows Apply fix on a flag of ``flag_type`` at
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


def _clear_position(con, layer: str = FLAGS_LAYER):
    ensure_review_tables(con)
    con.execute(
        f'DELETE FROM "{REVIEW_POSITION_LAYER}" WHERE layer = ?', (layer,)
    )


def ensure_review_tables(con):
    """Create the review core's own tables, registered as GeoPackage
    attribute tables so GDAL and QGIS list them, if they are missing."""
    tables = {
        # One row per label row a flag's Apply fix deleted, with what it was.
        FLAG_DELETIONS_LAYER: "flag_fid INTEGER NOT NULL, label_fid INTEGER NOT NULL, "
        "status TEXT, reason TEXT, annotator TEXT",
        # At most one row per layer (flags, chips): the item the annotator moved to.
        REVIEW_POSITION_LAYER: "layer TEXT NOT NULL, item_fid INTEGER NOT NULL",
        # One row per reference road copied into labels through the panel.
        REFERENCE_COPIES_LAYER: "label_fid INTEGER NOT NULL, reference_fid INTEGER NOT NULL, "
        "annotator TEXT",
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
    """Refuse Apply fix on ``additional_reference_road`` flag ``flag`` unless an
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


def _rows_to_delete(gpkg, flag, *, held: bool = False) -> list[int]:
    """Labels fids of the rows Apply fix on ``flag`` deletes (see
    ``apply_fix``). With ``held``, also the rows it would delete that another
    fix deleted already, so ``_delete_row`` can log them for this flag too."""
    raw_ids = parse_raw_ids(flag["raw_ids"])
    with closing(sqlite3.connect(gpkg)) as con:
        raw_ids = _deleted_raw_ids(con, flag["type"], raw_ids, flag.geometry)
    labels = pyogrio.read_dataframe(gpkg, layer=LABELS_LAYER, fid_as_index=True)
    named = labels[labels["raw_id"].isin(raw_ids)]
    live = named["status"].isin(ROAD_STATUSES)
    if flag["type"] in AREA_DELETING_FLAG_TYPES:
        inside = shapely.covers(flag.geometry, named.geometry.to_numpy())
        if live.any() and not (live & inside).any():
            raise NothingToDelete(int(flag.name), raw_ids)
        named, live = named[inside], live[inside]
    if held:
        live |= named["status"] == "deleted"
    return [int(f) for f in named[live].index]


def copy_reference(gpkg, reference_fids, *, annotator: str) -> tuple[int, ...]:
    """Copy reference roads ``reference_fids`` whole from ``<zone>_reference.gpkg``
    into ``gpkg``'s ``labels`` as ``added`` rows with reason
    ``additional_reference_road``.

    Each copy takes ``data_source`` from the zone's reference source, its
    ``road_class``, ``scale_class`` and ``buffer`` from the reference-to-label
    class map, and is logged in ``reference_copies``. Existing label rows are
    untouched. Copying a ``reference_fid`` already logged for this zone raises
    ``ReferenceAlreadyCopied`` without writing anything.
    """
    annotator = _checked_annotator(annotator)
    fids = [int(f) for f in reference_fids]
    if not fids:
        raise ValueError("Select at least one reference road to copy.")
    if len(set(fids)) != len(fids):
        raise ValueError(f"Duplicate reference road fid in {fids}")

    label_base = package_label_base(gpkg) or "cdngi"
    if label_base not in LABEL_BASES:
        raise ValueError(f"{gpkg}: unknown label_base {label_base!r}")
    data_source = reference_of(label_base)

    ref_path = reference_path(Path(gpkg))
    if not ref_path.exists():
        raise FileNotFoundError(f"No reference roads file at {ref_path}")

    where = f"fid IN ({', '.join(str(f) for f in fids)})"
    ref = pyogrio.read_dataframe(
        ref_path, layer=REFERENCE_LAYER, fid_as_index=True, where=where
    )
    missing = [f for f in fids if f not in ref.index]
    if missing:
        raise ValueError(f"{ref_path} has no reference road with fid {missing}")

    labels_crs = pyogrio.read_info(gpkg, layer=LABELS_LAYER)["crs"]
    if ref.crs is not None and labels_crs is not None and ref.crs != labels_crs:
        ref = ref.to_crs(labels_crs)

    prepared = []
    for ref_fid in fids:
        row = ref.loc[ref_fid]
        geom = row.geometry
        if geom is None or geom.is_empty:
            raise ValueError(f"{ref_path}: reference road {ref_fid} has empty geometry")
        line = shapely.force_2d(geom)
        if line.geom_type != "LineString":
            raise ValueError(
                f"{ref_path}: reference road {ref_fid} is {line.geom_type}, expected LineString"
            )
        ref_class = _or_none(row["road_class"]) if "road_class" in ref.columns else None
        road_class, scale_class, buf = reference_label_class(label_base, ref_class)
        prepared.append((ref_fid, line, road_class, scale_class, buf))

    with _writing(gpkg) as con:
        ensure_review_tables(con)
        placeholders = ", ".join("?" * len(fids))
        already = [
            int(r[0])
            for r in con.execute(
                f'SELECT reference_fid FROM "{REFERENCE_COPIES_LAYER}" '
                f"WHERE reference_fid IN ({placeholders}) ORDER BY reference_fid",
                fids,
            ).fetchall()
        ]
        if already:
            raise ReferenceAlreadyCopied(already)
        geom_col, srs = con.execute(
            "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?",
            (LABELS_LAYER,),
        ).fetchone()
        copied = []
        for ref_fid, line, road_class, scale_class, buf in prepared:
            blob = gpkg_geometry.encode(line, int(srs))
            cursor = con.execute(
                f'INSERT INTO "{LABELS_LAYER}" '
                f'("{geom_col}", raw_id, status, reason, annotator, '
                "data_source, road_class, scale_class, buffer, surface) "
                "VALUES (?, NULL, 'added', 'additional_reference_road', ?, ?, ?, ?, ?, NULL)",
                (blob, annotator, data_source, road_class, scale_class, float(buf)),
            )
            label_fid = int(cursor.lastrowid)
            con.execute(
                f'INSERT INTO "{REFERENCE_COPIES_LAYER}" '
                "(label_fid, reference_fid, annotator) VALUES (?, ?, ?)",
                (label_fid, ref_fid, annotator),
            )
            copied.append(label_fid)
    return tuple(copied)


def progress(gpkg) -> Progress:
    """Reviewed chips out of chips, and reviewed flags out of queued flags."""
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


def _is_set(value) -> bool:
    """A flag's ``reviewed``, with an empty one read as not reviewed."""
    return False if pd.isna(value) else bool(value)


def _grown(bounds, margin) -> Extent:
    minx, miny, maxx, maxy = bounds
    return (minx - margin, miny - margin, maxx + margin, maxy + margin)
