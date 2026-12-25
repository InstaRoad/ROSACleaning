"""Review core: the review queue and chips over one zone GeoPackage, with no
QGIS import.

Every call reads the GeoPackage afresh and every action is written straight
into it, so there is no state outside the file. The QGIS plugin and the CLI
are thin layers over these functions.
"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
import shapely

from sentinel2data.cleaning import gpkg_geometry, proposals, review_history
from sentinel2data.cleaning.contract import (
    CATEGORY_PASS_LAYER,
    CHIPS_LAYER,
    DETECTOR_RUNS_LAYER,
    FLAG_DELETIONS_LAYER,
    FLAG_TYPES,
    FLAGS_LAYER,
    LABEL_BASES,
    LABEL_REASONS,
    LABELS_LAYER,
    PROPOSAL_ROWS_LAYER,
    RAW_LABELS_LAYER,
    REFERENCE_COPIES_LAYER,
    REFERENCE_LAYER,
    REFERENCE_LAYERS,
    REVIEW_POSITION_LAYER,
    ROAD_STATUSES,
    TILES_LAYER,
    ScaleClass,
    added_road_class,
    is_reviewed,
    parse_raw_ids,
    reference_label_class,
    reference_of,
)
from sentinel2data.cleaning.detect import reference_path
from sentinel2data.cleaning.packager import categories_done, package_label_base
from sentinel2data.cleaning.review_tables import ensure_review_tables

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

    reason = "no road drawn inside the flag area"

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

    reason = "roads run outside the flag area"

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
        super().__init__(
            f"Reference {noun} {ids} {verb} already copied into this zone."
        )


# What the flag list covers: the whole zone, or only the current chip.
SCOPES = ("zone", "chip")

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
    # The chip nearest the flag's representative point, and its name. Ties go
    # to the first in grid row, then grid column order. None when the zone has
    # no chips.
    chip_fid: int | None
    chip: str | None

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
    chip: str  # its name, such as ``K17``
    grid_row: int
    grid_col: int
    reviewed: bool
    extent: Extent


@dataclass(frozen=True)
class ChipReview:
    """What marking or unmarking one chip changed."""

    chip_fid: int
    chip: str
    reviewed: bool
    flags_reviewed: int
    proposals_rejected: int


QueueItem = FlagItem


@dataclass(frozen=True)
class QueueFilter:
    """Which flags the flag list keeps: those in ``scope`` (the zone, or the
    current chip), of ``flag_type`` (None keeps every type), and, with
    ``hide_reviewed``, only those not reviewed."""

    scope: str = "zone"
    flag_type: str | None = None
    hide_reviewed: bool = False

    def __post_init__(self):
        if self.scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}, got {self.scope!r}")
        if self.flag_type is not None and self.flag_type not in FLAG_TYPES:
            raise ValueError(
                f"flag type must be one of {FLAG_TYPES}, got {self.flag_type!r}"
            )

    def keeps(self, item: QueueItem, chip_fid: int | None) -> bool:
        """Whether the list keeps ``item`` when the current chip is ``chip_fid``."""
        return (
            (self.scope == "zone" or item.chip_fid == chip_fid)
            and self.flag_type in (None, item.type)
            and not (self.hide_reviewed and item.reviewed)
        )


@dataclass(frozen=True)
class Progress:
    """How far through its review a zone is: reviewed chips out of chips,
    reviewed flags out of queued flags, and whether the category pass is done."""

    flags_reviewed: int
    flags_total: int
    chips_reviewed: int
    chips_total: int
    categories_done: bool = False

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
    categories_done: bool = False

    def queue(self, queue_filter: QueueFilter | None = None) -> list[FlagItem]:
        """See ``build_queue``."""
        queue_filter = queue_filter or QueueFilter()
        chip = self.current_chip() if queue_filter.scope == "chip" else None
        chip_fid = None if chip is None else chip.fid
        return [
            i
            for i in self.items
            if i.detector not in self.hidden and queue_filter.keeps(i, chip_fid)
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
            categories_done=self.categories_done,
        )


def order_chips(
    chip_items: list[ChipItem] | tuple[ChipItem, ...],
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> list[ChipItem]:
    """Order ``chip_items`` across the zone's whole chip grid by their
    ``grid_row`` and ``grid_col``; non-kept tiles have no chips to visit."""
    if chip_order not in CHIP_ORDERS:
        raise ValueError(f"chip order must be one of {CHIP_ORDERS}, got {chip_order!r}")

    def key(chip: ChipItem) -> tuple[int, int, int]:
        gr, gc = chip.grid_row, chip.grid_col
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
    return _snapshot(gpkg, _read_flags(gpkg), chip_order)


def _snapshot(gpkg, flags, chip_order: str = DEFAULT_CHIP_ORDER) -> Snapshot:
    flag_items, chip_items = _all_items_and_chips(gpkg, flags, chip_order=chip_order)
    positions = _read_positions(gpkg)
    flag_fid = positions.get(FLAGS_LAYER)
    with closing(sqlite3.connect(gpkg)) as con:
        done = categories_done(con)
    return Snapshot(
        items=tuple(flag_items),
        chips=tuple(chip_items),
        hidden=frozenset(hidden_detectors(gpkg)),
        position=None if flag_fid is None else (FLAGS_LAYER, flag_fid),
        chip_position=positions.get(CHIPS_LAYER),
        categories_done=done,
    )


def build_queue(
    gpkg,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> list[FlagItem]:
    """The flag list: every flag of a detector that is not hidden, in
    ``chip_order``, then north to south, then west to east, then by fid,
    keeping only the flags ``queue_filter`` keeps. Flags in no chip go last."""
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
    gpkg, flags, *, chip_order: str = DEFAULT_CHIP_ORDER
) -> tuple[list[FlagItem], list[ChipItem]]:
    tiles = pyogrio.read_dataframe(
        gpkg,
        layer=TILES_LAYER,
        columns=["tile_id"],
        read_geometry=False,
        fid_as_index=True,
    )
    chips_df = pyogrio.read_dataframe(gpkg, layer=CHIPS_LAYER, fid_as_index=True)
    fixed, rejected = _logged_fixes(gpkg)

    canonical_chips, ordered_chips = _ordered_chips(chips_df, tiles)
    chip_items = order_chips(canonical_chips, chip_order)

    if flags.empty:
        return [], chip_items

    points = shapely.point_on_surface(flags.geometry.to_numpy())
    chip_pos = _assign_chips(points, ordered_chips)
    # Each canonical chip's place in the chosen order; flags in no chip last.
    rank_of = {chip.fid: n for n, chip in enumerate(chip_items)}
    chip_rank = np.array(
        [
            rank_of[canonical_chips[p].fid]
            if p < len(canonical_chips)
            else len(rank_of)
            for p in chip_pos
        ],
        dtype=int,
    )
    order = np.lexsort(
        (
            flags.index.to_numpy(),
            shapely.get_x(points),
            -shapely.get_y(points),
            chip_rank,
        )
    )
    # Whole columns as Python lists: an urban zone has thousands of flags,
    # and reading them cell by cell from the frame took seconds.
    fid_of = flags.index.astype(int).tolist()
    type_of = flags["type"].astype(str).tolist()
    detector_of = flags["detector"].astype(str).tolist()
    source_of = flags["source"].astype(str).tolist()
    proposal_of = flags["proposal_fid"].notna().tolist()
    reviewed_of = is_reviewed(flags).tolist()
    x_of, y_of = shapely.get_x(points).tolist(), shapely.get_y(points).tolist()
    bounds_of = shapely.bounds(flags.geometry.to_numpy()).tolist()
    chip_of = [
        canonical_chips[p] if p < len(canonical_chips) else None
        for p in chip_pos.tolist()
    ]
    return [
        FlagItem(
            fid=fid_of[i],
            type=type_of[i],
            detector=detector_of[i],
            source=source_of[i],
            is_proposal=bool(proposal_of[i]),
            reviewed=bool(reviewed_of[i]),
            fix_applied=fid_of[i] in fixed,
            rejected=fid_of[i] in rejected,
            location=(x_of[i], y_of[i]),
            extent=_grown(bounds_of[i], FLAG_MARGIN_M),
            chip_fid=None if (chip := chip_of[i]) is None else chip.fid,
            chip=None if chip is None else chip.chip,
        )
        for i in order.tolist()
    ], chip_items


def _ordered_chips(chips_df, tiles):
    """Return ``(ChipItem list, sorted GeoDataFrame)`` in ``(grid_row,
    grid_col)`` order."""
    if chips_df.empty:
        return [], chips_df
    joined = chips_df.join(tiles[["tile_id"]], on="tile_fid")
    ordered = joined.sort_values(["grid_row", "grid_col"], kind="stable")
    # Whole columns as Python lists, as for flags in ``_all_items_and_chips``.
    columns = zip(
        ordered.index.astype(int).tolist(),
        ordered["tile_fid"].astype(int).tolist(),
        ordered["tile_id"].astype(str).tolist(),
        ordered["chip"].astype(str).tolist(),
        ordered["grid_row"].astype(int).tolist(),
        ordered["grid_col"].astype(int).tolist(),
        is_reviewed(ordered).tolist(),
        shapely.bounds(ordered.geometry.to_numpy()).tolist(),
    )
    items = [
        ChipItem(
            fid=fid,
            tile_fid=tile_fid,
            tile_id=tile_id,
            chip=chip,
            grid_row=grid_row,
            grid_col=grid_col,
            reviewed=bool(reviewed),
            extent=tuple(extent),
        )
        for fid, tile_fid, tile_id, chip, grid_row, grid_col, reviewed, extent in columns
    ]
    return items, ordered


def _assign_chips(points, ordered_chips) -> np.ndarray:
    """Index of the nearest chip to each point, first in chip order on a
    tie. The sentinel marks points without a match."""
    n_chips = len(ordered_chips)
    chip_pos = np.full(len(points), n_chips, dtype=int)
    if n_chips == 0 or len(points) == 0:
        return chip_pos
    hit_point, hit_chip = shapely.STRtree(
        ordered_chips.geometry.to_numpy()
    ).query_nearest(points, all_matches=True)
    np.minimum.at(chip_pos, hit_point, hit_chip)
    return chip_pos


def current_item(
    gpkg,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> FlagItem | None:
    """The flag the annotator is on: the stored position, when it is in the
    list, or else the first flag not reviewed. None when all are reviewed.

    The position is stored in ``review_position`` by the moves and by
    ``go_past``, so reopening the zone resumes where the annotator was."""
    return snapshot(gpkg, chip_order=chip_order).current(queue_filter)


def current_chip(gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER) -> ChipItem | None:
    """The chip the annotator is on: the stored chip position when valid, else
    the first unreviewed chip, else the first chip. None when the zone has no
    chips."""
    return snapshot(gpkg, chip_order=chip_order).current_chip()


def go_previous_chip(
    gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER, snap: Snapshot | None = None
) -> ChipItem | None:
    """Step to the chip before the current one and store it. None, and no move,
    at the first chip or when the zone has no chips. ``snap``, when given, is
    the zone's state read just now, used instead of reading it again."""
    snap = snap or snapshot(gpkg, chip_order=chip_order)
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


def go_next_chip(
    gpkg, *, chip_order: str = DEFAULT_CHIP_ORDER, snap: Snapshot | None = None
) -> ChipItem | None:
    """Step to the chip after the current one and store it. None, and no move,
    at the last chip or when the zone has no chips. ``snap`` as for
    ``go_previous_chip``."""
    snap = snap or snapshot(gpkg, chip_order=chip_order)
    ordered = list(snap.chips)
    current = _current_chip(snap.chip_position, ordered)
    if current is None or current == ordered[-1]:
        return None
    target = ordered[ordered.index(current) + 1]
    _store_chip_position(gpkg, target.fid)
    return target


def go_to_chip(
    gpkg,
    fid: int,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    snap: Snapshot | None = None,
) -> ChipItem:
    """Jump to chip ``fid`` and store it as the current chip. Refuses an
    unknown fid. ``snap`` as for ``go_previous_chip``."""
    ordered = list((snap or snapshot(gpkg, chip_order=chip_order)).chips)
    target = next((c for c in ordered if c.fid == int(fid)), None)
    if target is None:
        raise ValueError(f"{gpkg} has no chip with fid {fid}")
    _store_chip_position(gpkg, target.fid)
    return target


def chip_named(snap: Snapshot, name: str) -> ChipItem:
    """The chip called ``name`` (such as ``K17``, in any case). Refuses a name
    no chip in the zone has."""
    wanted = name.strip().upper()
    chip = next((c for c in snap.chips if c.chip == wanted), None)
    if chip is None:
        raise NotInZone(f"No chip {name.strip()} in this zone")
    return chip


def set_chip_reviewed(
    gpkg,
    fid: int,
    reviewed: bool,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
) -> ChipReview:
    """Set the chip's review status. Marking it reviewed closes every
    unreviewed visible flag assigned to it and rejects pending proposals,
    including proposals on reviewed flags. Reviewed flags keep their
    annotator. Unmarking a chip changes only its review status.
    """
    result, _ = set_chip_reviewed_with_snapshot(
        gpkg, fid, reviewed, annotator=annotator, record=record
    )
    return result


def set_chip_reviewed_with_snapshot(
    gpkg,
    fid: int,
    reviewed: bool,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
    chip_order: str = DEFAULT_CHIP_ORDER,
) -> tuple[ChipReview, Snapshot]:
    """Set the chip's review status and return the state for the service.

    Apply the write's changes to the input snapshot so the service can answer
    without reading the zone again.
    """
    annotator = _checked_annotator(annotator)
    flags_reviewed = proposals_rejected = 0
    marked, rejected = set(), set()
    with _writing(gpkg, record=record) as con:
        # The write lock keeps these reads consistent across connections.
        rows = _read_flags(gpkg)
        snap = _snapshot(gpkg, rows, chip_order)
        chip = next((c for c in snap.chips if c.fid == int(fid)), None)
        if chip is None:
            raise ValueError(f"{gpkg} has no chip with fid {fid}")

        position = snap.position
        ensure_review_tables(con)
        if reviewed:
            for item in snap.queue():
                if item.chip_fid != chip.fid:
                    continue
                flag = rows.loc[item.fid]
                proposal = _proposal_of(flag)
                if not item.reviewed:
                    _mark(con, flag, True, annotator)
                    flags_reviewed += 1
                    marked.add(item.fid)
                    if position == (FLAGS_LAYER, item.fid):
                        _clear_position(con)
                        position = None
                if proposal is not None and not (item.fix_applied or item.rejected):
                    if item.reviewed:
                        _mark(con, flag, True, _or_none(flag["annotator"]))
                    if proposals.reject(con, item.fid, proposal):
                        proposals_rejected += 1
                        rejected.add(item.fid)
            con.execute(
                f'UPDATE "{CHIPS_LAYER}" SET reviewed = 1, annotator = ? WHERE fid = ?',
                (annotator, chip.fid),
            )
        else:
            con.execute(
                f'UPDATE "{CHIPS_LAYER}" SET reviewed = 0 WHERE fid = ?', (chip.fid,)
            )
        _store_layer_position(con, CHIPS_LAYER, chip.fid)
    changed = marked | rejected
    after = replace(
        snap,
        items=tuple(
            replace(
                i,
                reviewed=i.reviewed or i.fid in marked,
                rejected=i.rejected or i.fid in rejected,
            )
            if i.fid in changed
            else i
            for i in snap.items
        ),
        chips=tuple(
            replace(c, reviewed=bool(reviewed)) if c.fid == chip.fid else c
            for c in snap.chips
        ),
        position=position,
        chip_position=chip.fid,
    )
    result = ChipReview(
        chip_fid=chip.fid,
        chip=chip.chip,
        reviewed=bool(reviewed),
        flags_reviewed=flags_reviewed,
        proposals_rejected=proposals_rejected,
    )
    return result, after


def go_previous_flag(
    gpkg,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    snap: Snapshot | None = None,
) -> FlagItem | None:
    """Step to the flag before the current one in the list and store it as the
    position. When every flag is reviewed, the last flag. None, and no move,
    at the first. ``snap`` as for ``go_previous_chip``."""
    snap = snap or snapshot(gpkg, chip_order=chip_order)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    at = len(queue) if current is None else queue.index(current)
    if at == 0:
        return None
    _store_position(gpkg, queue[at - 1])
    return queue[at - 1]


def go_next_flag(
    gpkg,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    snap: Snapshot | None = None,
) -> FlagItem | None:
    """Step to the flag after the current one in the list and store it as the
    position. None, and no move, at the last flag or when every flag is
    reviewed. ``snap`` as for ``go_previous_chip``."""
    snap = snap or snapshot(gpkg, chip_order=chip_order)
    queue = snap.queue(queue_filter)
    current = _current(snap.position, queue)
    if current is None or current == queue[-1]:
        return None
    following = queue[queue.index(current) + 1]
    _store_position(gpkg, following)
    return following


def go_past(
    gpkg,
    layer: str,
    fid: int,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    snap: Snapshot | None = None,
) -> FlagItem | None:
    """Store the first flag not reviewed after the one on ``layer`` with
    ``fid`` as the position, so actions walk the list to the next unreviewed
    flag. When none follows, or the flag is not in the list, clear the
    position instead, so the current flag is the first not reviewed. Returns
    the stored flag. ``snap`` as for ``go_previous_chip``.

    The flag acted on is looked for with reviewed flags shown, as Hide
    reviewed has just taken it out of the list."""
    shown = replace(queue_filter or QueueFilter(), hide_reviewed=False)
    queue = (snap or snapshot(gpkg, chip_order=chip_order)).queue(shown)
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
    gpkg,
    layer: str,
    fid: int,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    snap: Snapshot | None = None,
) -> FlagItem | None:
    """Store the flag on ``layer`` with ``fid`` as the position, so an action
    sent with ``stay`` leaves the annotator on it, where ``go_past`` would
    walk on. One not in the list clears the position instead. Returns the
    stored flag. ``snap`` as for ``go_previous_chip``."""
    queue = (snap or snapshot(gpkg, chip_order=chip_order)).queue(queue_filter)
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


def select_flag(
    gpkg,
    fid: int,
    queue_filter: QueueFilter | None = None,
    *,
    chip_order: str = DEFAULT_CHIP_ORDER,
    include_filtered: bool = False,
    snap: Snapshot | None = None,
) -> FlagItem:
    """Store the selected flag. An explicit search can select any flag.
    ``snap`` as for ``go_previous_chip``."""
    snap = snap or snapshot(gpkg, chip_order=chip_order)
    item = next((i for i in snap.items if i.fid == fid), None)
    if item is None:
        if include_filtered:
            raise NotInZone(f"No flag {fid} in this zone")
        raise ValueError(f"{gpkg} has no flag with fid {fid}")
    if not include_filtered and item not in snap.queue(queue_filter):
        raise ValueError(
            f"Flag #{fid} is outside the list. Its detector is hidden, or a filter leaves it out."
        )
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


def apply_fix(
    gpkg, fid: int, *, annotator: str, record: review_history.Recording | None = None
) -> tuple[int, ...]:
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

    A flag whose fix is applied already is marked reviewed if it was unmarked.
    Refuses a flag changed since it was read (``FlagChangedSinceRead``), and an
    ``additional_reference_road`` flag with no proposal and no ``added`` or
    ``modified`` label row inside its area (``NoRoadDrawn``), because nothing
    would fix it.
    """
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    fixed, rejected = _logged_fixes(gpkg, fid)
    if fid in fixed:
        if _is_set(flag["reviewed"]):
            return ()
        with _writing(gpkg, record=record) as con:
            _mark(con, flag, True, annotator)
            _clear_position(con)
        return ()
    with closing(sqlite3.connect(gpkg)) as con:
        rows = _fix_rows(flag, _read_fix_inputs(con, [flag]))
    with _writing(gpkg, record=record) as con:
        _clear_position(con)
        deleted = _write_fix(con, flag, rows, annotator, rejected=fid in rejected)
    return tuple(deleted)


def _write_fix(
    con, flag, rows: "list[_NamedRow]", annotator: str, *, rejected: bool
) -> list[int]:
    """Mark ``flag`` reviewed and change the labels its Apply fix changes:
    delete ``rows`` (see ``_fix_rows``) and accept its proposal, first undoing
    a Reject when it was ``rejected``. Returns the labels fids it deleted. The
    review tables must exist."""
    fid = int(flag.name)
    _mark(con, flag, True, annotator)
    deleted = [
        row.fid
        for row in rows
        if _delete_row(con, fid, row.fid, flag["type"], annotator)
    ]
    proposal = _proposal_of(flag)
    if proposal is not None:
        if rejected:
            proposals.undo(con, fid, flag["type"])
        proposals.accept(con, fid, proposal, annotator, flag["type"])
    return deleted


# Why bulk Apply fix leaves a flag out. The panel shows these with a count.
# Skipped: the flag needs no fix, or Apply fix would change no road.
ALREADY_REVIEWED = "already reviewed"
HIDDEN_DETECTOR = "from a hidden detector"
FIX_APPLIED = "fix already applied"
PROPOSAL_REJECTED = "proposal already rejected"
PROPOSAL_CHANGED = "proposed road already changed"
ROADS_DELETED = "roads already deleted"
ROAD_DRAWN = "road already drawn by hand"
NO_FIX = "no fix to apply"
# Refused, besides ``NothingToDelete.reason`` and ``NoRoadDrawn.reason``.
KEPT_ROAD_GONE = "the road to keep is no longer a road"


@dataclass(frozen=True)
class LeftOut:
    """A flag bulk Apply fix leaves as it is, and why."""

    fid: int
    reason: str


@dataclass(frozen=True)
class BulkFix:
    """What bulk Apply fix does to its flags, each in flag list order, and the
    labels fids it adds and deletes, each once."""

    fixed: tuple[int, ...]
    added: tuple[int, ...]
    deleted: tuple[int, ...]
    skipped: tuple[LeftOut, ...]
    refused: tuple[LeftOut, ...]


@dataclass(frozen=True)
class _BulkPlan:
    """A ``BulkFix`` with what the write needs: the flags by fid, and each
    fixed flag's rows (see ``_fix_rows``)."""

    result: BulkFix
    flags: pd.DataFrame
    rows: "dict[int, list[_NamedRow]]"


def bulk_apply_fix(
    gpkg,
    fids,
    flag_type: str,
    *,
    annotator: str,
    chip_order: str = DEFAULT_CHIP_ORDER,
    record: review_history.Recording | None = None,
) -> BulkFix:
    """Apply the fix of each flag of ``fids``, all of ``flag_type``, that can
    be fixed, in one write, and mark those flags reviewed with the annotator.
    ``_sort_flags`` says which are fixed, skipped and refused; the last two
    stay as they are. A batch that fixes nothing writes nothing. The review
    position stays where it was."""
    annotator = _checked_annotator(annotator)
    with _writing(gpkg, record=record) as con:
        # The write lock keeps these reads consistent across connections.
        plan = _plan_bulk_fix(gpkg, con, fids, flag_type, chip_order)
        if plan.rows:
            ensure_review_tables(con)
        for fid, rows in plan.rows.items():
            _write_fix(con, plan.flags.loc[fid], rows, annotator, rejected=False)
    return plan.result


def preview_bulk_fix(
    gpkg, fids, flag_type: str, *, chip_order: str = DEFAULT_CHIP_ORDER
) -> BulkFix:
    """What ``bulk_apply_fix`` would do to the zone as it is now, from the same
    plan. Reads only."""
    with closing(sqlite3.connect(gpkg)) as con:
        return _plan_bulk_fix(gpkg, con, fids, flag_type, chip_order).result


def _plan_bulk_fix(gpkg, con, fids, flag_type: str, chip_order: str) -> _BulkPlan:
    """Read what the flags ``fids`` need, once for all of them, and sort them.
    Reads only. Refuses a fid that is no flag and one of another type."""
    wanted = {int(f) for f in fids}
    if not wanted:
        raise ValueError("Select at least one flag to fix.")
    flags = _read_flags(gpkg)
    snap = _snapshot(gpkg, flags, chip_order)
    items = [i for i in snap.items if i.fid in wanted]
    if missing := wanted - {i.fid for i in items}:
        raise ValueError(f"{gpkg} has no flag with fid {_listed(missing)}")
    if other := {i.fid for i in items if i.type != flag_type}:
        raise ValueError(
            f"Bulk Apply fix takes one flag type: flag {_listed(other)} is not "
            f"{flag_type}. Nothing was written."
        )
    inputs = _read_fix_inputs(con, [flags.loc[i.fid] for i in items])
    result, rows = _sort_flags(items, flags, snap.hidden, inputs)
    return _BulkPlan(result, flags, rows)


def _sort_flags(
    items: list[FlagItem], flags, hidden: frozenset[str], inputs: "_FixInputs"
) -> "tuple[BulkFix, dict[int, list[_NamedRow]]]":
    """Sort a batch's flags, given in flag list order, into fixed, skipped and
    refused. Also returns each fixed flag's rows (see ``_fix_rows``). Reads
    and writes nothing.

    A flag is judged on the labels as they were before the batch, so two flags
    that delete the same road are both fixed. The one exception is the road a
    ``duplicate`` keeps: it must still be a road after the deletions of the
    flags before it, so a batch never deletes both copies."""
    rows: dict[int, list[_NamedRow]] = {}
    added: list[int] = []
    deleted: set[int] = set()
    skipped, refused = [], []
    for item in items:
        if reason := _needs_no_fix(item, hidden):
            skipped.append(LeftOut(item.fid, reason))
            continue
        flag = flags.loc[item.fid]
        try:
            named = _fix_rows(flag, inputs)
        except (NoRoadDrawn, NothingToDelete) as exc:
            refused.append(LeftOut(item.fid, exc.reason))
            continue
        deletes = {row.fid for row in named if row.is_road}
        proposal = _proposal_of(flag)
        accepts = (
            proposal is not None
            and proposal not in added
            and inputs.proposal_status.get(proposal) == "proposed"
        )
        if not deletes and not accepts:
            skipped.append(LeftOut(item.fid, _no_road_changed(item)))
            continue
        if item.type == "duplicate" and not (
            _kept_road_rows(flag, inputs) - deletes - deleted
        ):
            refused.append(LeftOut(item.fid, KEPT_ROAD_GONE))
            continue
        rows[item.fid] = named
        deleted |= deletes
        if proposal is not None and accepts:
            added.append(proposal)
    result = BulkFix(
        fixed=tuple(rows),
        added=tuple(added),
        deleted=tuple(sorted(deleted)),
        skipped=tuple(skipped),
        refused=tuple(refused),
    )
    return result, rows


def _needs_no_fix(item: FlagItem, hidden: frozenset[str]) -> str | None:
    """Why bulk Apply fix skips ``item`` whatever its roads are, or None."""
    if item.reviewed:
        return ALREADY_REVIEWED
    if item.detector in hidden:
        return HIDDEN_DETECTOR
    if item.fix_applied:
        return FIX_APPLIED
    if item.rejected:
        return PROPOSAL_REJECTED
    return None


def _no_road_changed(item: FlagItem) -> str:
    """Why Apply fix on ``item`` would change no road."""
    if item.is_proposal:
        return PROPOSAL_CHANGED
    if item.type in DELETING_FLAG_TYPES:
        return ROADS_DELETED
    if item.type == "additional_reference_road":
        return ROAD_DRAWN
    return NO_FIX


def _listed(fids) -> str:
    return ", ".join(str(f) for f in sorted(fids))


def reject(
    gpkg, fid: int, *, annotator: str, record: review_history.Recording | None = None
):
    """Reject proposal ``fid``: remove its proposed row and mark it reviewed,
    with the annotator, first undoing an Apply fix. A proposal rejected
    already is marked reviewed if it was unmarked. Refuses a flag that is not
    a proposal."""
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    proposal = _proposal_of(flag)
    if proposal is None:
        raise ValueError(
            f"Flag {fid} is not a proposal, so there is nothing to reject. "
            "Mark it reviewed (V) instead."
        )
    fixed, rejected = _logged_fixes(gpkg, fid)
    if fid in rejected and _is_set(flag["reviewed"]):
        return
    with _writing(gpkg, record=record) as con:
        _mark(con, flag, True, annotator)
        _clear_position(con)
        if fid in rejected:
            return
        if fid in fixed:
            proposals.undo(con, fid, flag["type"])
        proposals.reject(con, fid, proposal)


def set_reviewed(
    gpkg,
    fid: int,
    reviewed: bool,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
):
    """Mark flag ``fid`` reviewed, or not, with the annotator. Changes no
    label: a fix applied stays applied."""
    annotator = _checked_annotator(annotator)
    flag = _read_flag(gpkg, fid)
    with _writing(gpkg, record=record) as con:
        _mark(con, flag, bool(reviewed), annotator)
        _clear_position(con)


def undo_fix(
    gpkg, fid: int, *, annotator: str, record: review_history.Recording | None = None
):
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
    with _writing(gpkg, record=record) as con:
        _mark(con, flag, _is_set(flag["reviewed"]), annotator)
        _clear_position(con)
        _undo_deletions(con, fid, flag["type"])
        proposals.undo(con, fid, flag["type"])


def _mark(con, flag, reviewed: bool, annotator: str | None):
    """Write ``reviewed`` and the annotator on ``flag``, unless someone
    changed either since it was read (``FlagChangedSinceRead``)."""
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
            with closing(sqlite3.connect(gpkg)) as con:
                named = _fix_rows(flag, _read_fix_inputs(con, [flag]))
            rows = tuple(row.fid for row in named if row.is_road)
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


@dataclass(frozen=True)
class _NamedRow:
    """A label row whose ``raw_id`` a flag names."""

    fid: int
    status: str
    geometry: shapely.Geometry | None

    @property
    def is_road(self) -> bool:
        return self.status in ROAD_STATUSES


@dataclass(frozen=True)
class _FixInputs:
    """What Apply fix on some flags depends on besides the flags, read once
    for all of them."""

    # raw_id -> its label rows, by fid
    named: dict[int, list[_NamedRow]]
    # raw_id -> the middle of its raw_labels row, for duplicate flags
    middles: dict[int, shapely.Geometry]
    # proposed row's labels fid -> its status
    proposal_status: dict[int, str]
    # fids of additional_reference_road flags with a road drawn inside
    road_drawn: frozenset[int]


def _read_fix_inputs(con, flags) -> _FixInputs:
    """Read the ``_FixInputs`` of ``flags``, rows of the flags layer."""
    deleting = [f for f in flags if f["type"] in DELETING_FLAG_TYPES]
    raw_ids = {r for f in deleting for r in parse_raw_ids(f["raw_ids"])}
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    named: dict[int, list[_NamedRow]] = {}
    for fid, raw_id, status, blob in _rows_in(
        con, LABELS_LAYER, "raw_id", raw_ids, ("fid", "raw_id", "status", geom)
    ):
        line = None if blob is None else gpkg_geometry.decode(blob)
        named.setdefault(int(raw_id), []).append(_NamedRow(int(fid), status, line))

    pairs = {
        r
        for f in deleting
        if f["type"] == "duplicate"
        for r in parse_raw_ids(f["raw_ids"])
    }
    raw_geom = gpkg_geometry.column(con, RAW_LABELS_LAYER)
    raw_rows = _rows_in(con, RAW_LABELS_LAYER, "raw_id", pairs, ("raw_id", raw_geom))
    lines = np.array([gpkg_geometry.decode(blob) for _, blob in raw_rows], dtype=object)
    middles = dict(
        zip(
            (int(raw_id) for raw_id, _ in raw_rows),
            shapely.line_interpolate_point(lines, 0.5, normalized=True),
        )
    )

    proposed = {p for f in flags if (p := _proposal_of(f)) is not None}
    proposal_status = dict(
        _rows_in(con, LABELS_LAYER, "fid", proposed, ("fid", "status"))
    )
    return _FixInputs(
        named, middles, proposal_status, _flags_with_road_drawn(con, flags)
    )


def _rows_in(con, table, column, values: set[int], columns) -> list[tuple]:
    """``columns`` of ``table``'s rows whose ``column`` is one of ``values``,
    by fid. The values go in as one JSON list, since flags can name more ids
    than SQLite takes as parameters."""
    if not values:
        return []
    names = ", ".join(f'"{c}"' for c in columns)
    return con.execute(
        f'SELECT {names} FROM "{table}" WHERE "{column}" IN '
        "(SELECT value FROM json_each(?)) ORDER BY fid",
        (json.dumps(sorted(values)),),
    ).fetchall()


def _flags_with_road_drawn(con, flags) -> frozenset[int]:
    """The fids of ``additional_reference_road`` flags in ``flags``, proposals
    left out, whose area an ``added`` or ``modified`` label row meets: the road
    the flag asks for. Rows are found through the layer's R-tree."""
    asking = [
        f
        for f in flags
        if f["type"] == "additional_reference_road" and _proposal_of(f) is None
    ]
    if not asking:
        return frozenset()
    areas = np.array([f.geometry for f in asking], dtype=object)
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    minx, miny, maxx, maxy = (float(v) for v in shapely.total_bounds(areas))
    statuses = ", ".join("?" * len(DRAWN_STATUSES))
    blobs = con.execute(
        f'SELECT l."{geom}" FROM "rtree_{LABELS_LAYER}_{geom}" AS r '
        f'JOIN "{LABELS_LAYER}" AS l ON l.fid = r.id '
        "WHERE r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ? "
        f"AND l.status IN ({statuses})",
        (maxx, minx, maxy, miny, *DRAWN_STATUSES),
    ).fetchall()
    drawn = shapely.STRtree([gpkg_geometry.decode(blob) for (blob,) in blobs])
    met = drawn.query(areas, predicate="intersects")[0]
    return frozenset(int(asking[n].name) for n in met)


def _deleted_raw_ids(flag, inputs: _FixInputs) -> list[int]:
    """The raw_ids whose rows Apply fix on ``flag`` deletes.

    A ``duplicate`` flag names two raw rows and sits at the middle of the
    covered one, so that is the raw row whose middle is nearest the flag. The
    other row can run through that point too, so distance to the row itself
    would not tell them apart. Read from ``raw_labels``, the snapshot the
    detector saw. Every other type deletes the rows of all its raw_ids."""
    raw_ids = parse_raw_ids(flag["raw_ids"])
    if flag["type"] != "duplicate":
        return raw_ids
    known = sorted(r for r in set(raw_ids) if r in inputs.middles)
    if not known:
        return raw_ids
    return [
        min(known, key=lambda r: shapely.distance(flag.geometry, inputs.middles[r]))
    ]


def _kept_road_rows(flag, inputs: _FixInputs) -> set[int]:
    """Labels fids that are roads now of the raw row a ``duplicate`` flag
    keeps, the one of the two named it does not delete."""
    kept = set(parse_raw_ids(flag["raw_ids"])) - set(_deleted_raw_ids(flag, inputs))
    return {row.fid for r in kept for row in inputs.named.get(r, []) if row.is_road}


def _clear_position(con, layer: str = FLAGS_LAYER):
    ensure_review_tables(con)
    con.execute(f'DELETE FROM "{REVIEW_POSITION_LAYER}" WHERE layer = ?', (layer,))


def _read_flags(gpkg, **kwargs):
    return pyogrio.read_dataframe(gpkg, layer=FLAGS_LAYER, fid_as_index=True, **kwargs)


def _read_flag(gpkg, fid):
    flags = _read_flags(gpkg, where=f"fid = {int(fid)}")
    if flags.empty:
        raise ValueError(f"{gpkg} has no flag with fid {fid}")
    return flags.iloc[0]


def _fix_rows(flag, inputs: _FixInputs) -> list[_NamedRow]:
    """The label rows Apply fix on ``flag`` deletes (see ``apply_fix``), by
    fid. Also gives the rows it would delete that are deleted already, so
    ``_delete_row`` can log one another fix deleted for this flag too.

    Refuses a flag Apply fix can't fix (``NoRoadDrawn``, ``NothingToDelete``)."""
    kind = flag["type"]
    if (
        kind == "additional_reference_road"
        and _proposal_of(flag) is None
        and int(flag.name) not in inputs.road_drawn
    ):
        raise NoRoadDrawn(int(flag.name))
    if kind not in DELETING_FLAG_TYPES:
        return []
    raw_ids = _deleted_raw_ids(flag, inputs)
    named = [row for r in set(raw_ids) for row in inputs.named.get(r, [])]
    if kind in AREA_DELETING_FLAG_TYPES:
        inside = [
            row
            for row in named
            if row.geometry is not None and shapely.covers(flag.geometry, row.geometry)
        ]
        if any(row.is_road for row in named) and not any(r.is_road for r in inside):
            raise NothingToDelete(int(flag.name), raw_ids)
        named = inside
    return sorted(
        (row for row in named if row.is_road or row.status == "deleted"),
        key=lambda row: row.fid,
    )


def copy_reference(
    gpkg,
    reference_fids,
    *,
    annotator: str,
    layer: str = REFERENCE_LAYER,
    record: review_history.Recording | None = None,
) -> tuple[int, ...]:
    """Copy reference roads ``reference_fids`` of ``layer``, one of the
    ``REFERENCE_LAYERS`` of ``<zone>_reference.gpkg``, whole into ``gpkg``'s
    ``labels`` as ``added`` rows with reason ``additional_reference_road``.

    Each copy takes ``data_source`` from the zone's reference source, its
    ``road_class``, ``scale_class`` and ``buffer`` from the reference-to-label
    class map, and is logged in ``reference_copies`` with its layer. Existing
    label rows are untouched. Copying a ``reference_fid`` of ``layer`` already
    logged for this zone raises ``ReferenceAlreadyCopied`` without writing
    anything.
    """
    annotator = _checked_annotator(annotator)
    if layer not in REFERENCE_LAYERS:
        raise ValueError(
            f"{layer!r} is not a reference layer; expected one of {', '.join(REFERENCE_LAYERS)}"
        )
    fids = [int(f) for f in reference_fids]
    if not fids:
        raise ValueError("Select at least one reference road to copy.")
    if len(set(fids)) != len(fids):
        raise ValueError(f"Duplicate reference road fid in {fids}")

    label_base, data_source = _reference_source(gpkg)
    ref_path = _reference_file(gpkg)
    labels_crs = pyogrio.read_info(gpkg, layer=LABELS_LAYER)["crs"]
    where = f"fid IN ({', '.join(str(f) for f in fids)})"
    ref = _read_reference(labels_crs, ref_path, layer, where=where)
    missing = [f for f in fids if f not in ref.index]
    if missing:
        raise ValueError(f"{ref_path} has no reference road with fid {missing}")
    prepared = _prepared_copies(ref.loc[fids], label_base, ref_path)

    with _writing(gpkg, record=record) as con:
        ensure_review_tables(con)
        already = sorted(_copied_already(con, layer, fids))
        if already:
            raise ReferenceAlreadyCopied(already)
        return _insert_copies(
            con,
            prepared,
            layer=layer,
            reason="additional_reference_road",
            annotator=annotator,
            data_source=data_source,
        )


@dataclass(frozen=True)
class _ReplaceableRow:
    fid: int
    geometry: shapely.Geometry
    buffer: float | None


@dataclass(frozen=True)
class _PreparedCopy:
    reference_fid: int
    line: shapely.Geometry
    road_class: str
    scale_class: str
    buffer: float


@dataclass(frozen=True)
class ReplacedArea:
    """What a Replace area did: the label fids it set to ``deleted``, the
    label fids it added, and the Reference roads fids it skipped because
    they were copied into the zone already."""

    deleted: tuple[int, ...]
    added: tuple[int, ...]
    skipped: tuple[int, ...]


class NothingToReplace(Exception):
    """Replace area over a box with no label road to delete and no reference
    road to add."""

    def __init__(self, skipped=()):
        self.skipped = tuple(skipped)
        message = "No label road or Reference roads road to replace in this box."
        if self.skipped:
            ids = ", ".join(str(f) for f in self.skipped)
            message += f" Reference roads {ids} were already copied into this zone."
        super().__init__(message + " Nothing was written.")


# The label statuses a Replace area deletes. ``added`` rows are drawn or
# copied work, and ``deleted`` and ``proposed`` rows are not roads now.
REPLACEABLE_STATUSES = ("kept", "modified")

# A Reference roads road outside the box still comes in when at least this
# share of its length lies within the road buffer of the rows being deleted
# (ADR 0007).
REPLACE_ALONG_SHARE = 0.5


def replace_area(
    gpkg,
    box,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
) -> ReplacedArea:
    """Replace the label roads in ``box`` with the zone's Reference roads, as
    one write (ADR 0007).

    ``box`` is ``[minx, miny, maxx, maxy]`` in the zone CRS. Every ``kept`` or
    ``modified`` labels row that intersects it becomes ``deleted`` with reason
    ``replaced``, whole. Every Reference roads road that intersects it, or has
    at least ``REPLACE_ALONG_SHARE`` of its length within the road buffer of
    the rows being deleted, comes in whole as an ``added`` row with reason
    ``replaced``, the way ``copy_reference`` copies one, logged in
    ``reference_copies``. Reference roads (all classes) is never read. A
    reference road copied already is skipped. A box that would change nothing
    raises ``NothingToReplace`` without writing anything. Flags are not
    touched.
    """
    annotator = _checked_annotator(annotator)
    area = _checked_box(box)
    label_base, data_source = _reference_source(gpkg)
    ref_path = _reference_file(gpkg)
    labels_crs = pyogrio.read_info(gpkg, layer=LABELS_LAYER)["crs"]

    with _writing(gpkg, record=record) as con:
        ensure_review_tables(con)
        replaceable = _replaceable_rows(con, area)
        near = _deleted_buffer(replaceable)
        reach = area if near is None else shapely.union_all([area, near])
        ref = _read_reference(labels_crs, ref_path, REFERENCE_LAYER, bbox=reach.bounds)
        selected = _reference_to_replace(ref, area, near)
        prepared = _prepared_copies(selected, label_base, ref_path)
        skipped = _copied_already(
            con, REFERENCE_LAYER, [p.reference_fid for p in prepared]
        )
        to_copy = [p for p in prepared if p.reference_fid not in skipped]
        to_delete = [row.fid for row in replaceable]
        if not to_copy and not to_delete:
            raise NothingToReplace(sorted(skipped))
        for fid in to_delete:
            con.execute(
                f"UPDATE \"{LABELS_LAYER}\" SET status = 'deleted', "
                "reason = 'replaced', annotator = ? WHERE fid = ?",
                (annotator, fid),
            )
        added = _insert_copies(
            con,
            to_copy,
            layer=REFERENCE_LAYER,
            reason="replaced",
            annotator=annotator,
            data_source=data_source,
        )
    return ReplacedArea(tuple(to_delete), added, tuple(sorted(skipped)))


def _checked_box(box) -> shapely.Polygon:
    try:
        minx, miny, maxx, maxy = (float(v) for v in box)
    except (TypeError, ValueError):
        raise ValueError(f"box must be [minx, miny, maxx, maxy], got {box!r}") from None
    if not (
        np.isfinite([minx, miny, maxx, maxy]).all() and minx < maxx and miny < maxy
    ):
        raise ValueError(f"box must have minx < maxx and miny < maxy, got {box!r}")
    return shapely.box(minx, miny, maxx, maxy)


def _replaceable_rows(con, area: shapely.Polygon) -> list[_ReplaceableRow]:
    """``REPLACEABLE_STATUSES`` labels rows that intersect ``area``, found
    through the layer's R-tree, in fid order."""
    geom = gpkg_geometry.column(con, LABELS_LAYER)
    minx, miny, maxx, maxy = area.bounds
    statuses = ", ".join("?" * len(REPLACEABLE_STATUSES))
    rows = con.execute(
        f'SELECT l.fid, l."{geom}", l.buffer FROM "rtree_{LABELS_LAYER}_{geom}" AS r '
        f'JOIN "{LABELS_LAYER}" AS l ON l.fid = r.id '
        "WHERE r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ? "
        f"AND l.status IN ({statuses}) ORDER BY l.fid",
        (maxx, minx, maxy, miny, *REPLACEABLE_STATUSES),
    ).fetchall()
    found = []
    for fid, blob, buf in rows:
        if blob is None:
            continue
        line = gpkg_geometry.decode(blob)
        if shapely.intersects(line, area):
            found.append(
                _ReplaceableRow(int(fid), line, None if buf is None else float(buf))
            )
    return found


def _deleted_buffer(rows: list[_ReplaceableRow]) -> shapely.Geometry | None:
    """Union of each deleted label road buffered by its own ``buffer`` metres,
    or ``None`` if none has a positive buffer."""
    buffered = [
        shapely.buffer(row.geometry, row.buffer)
        for row in rows
        if row.buffer is not None and np.isfinite(row.buffer) and row.buffer > 0
    ]
    return shapely.union_all(buffered) if buffered else None


def _reference_to_replace(ref, area: shapely.Polygon, near):
    """Rows of ``ref`` that intersect ``area`` or have at least
    ``REPLACE_ALONG_SHARE`` of their length inside ``near``, in fid order."""
    if ref.empty:
        return ref
    geoms = ref.geometry.to_numpy()
    touching = shapely.intersects(geoms, area)
    if near is None:
        return ref[touching].sort_index()
    lengths = shapely.length(geoms)
    covered = shapely.length(shapely.intersection(geoms, near))
    along = (lengths > 0) & (covered >= REPLACE_ALONG_SHARE * lengths)
    return ref[touching | along].sort_index()


def _reference_source(gpkg) -> tuple[str, str]:
    """The zone's road label base and the ``data_source`` of its reference
    roads."""
    label_base = package_label_base(gpkg)
    if label_base not in LABEL_BASES:
        raise ValueError(f"{gpkg}: unknown label_base {label_base!r}")
    return label_base, reference_of(label_base)


def _reference_file(gpkg) -> Path:
    ref_path = reference_path(Path(gpkg))
    if not ref_path.exists():
        raise FileNotFoundError(f"No reference roads file at {ref_path}")
    return ref_path


def _read_reference(labels_crs, ref_path, layer, *, where=None, bbox=None):
    """Reference roads of ``layer`` in ``labels_crs``. ``bbox`` is in that CRS
    too."""
    ref_crs = pyogrio.read_info(ref_path, layer=layer)["crs"]
    same_crs = ref_crs is None or labels_crs is None or ref_crs == labels_crs
    ref = pyogrio.read_dataframe(
        ref_path,
        layer=layer,
        fid_as_index=True,
        where=where,
        bbox=bbox if same_crs else None,
    )
    if not same_crs:
        ref = ref.to_crs(labels_crs)
    return ref


def _prepared_copies(ref, label_base, ref_path) -> list[_PreparedCopy]:
    """Validated 2D lines with mapped label classes for each road of ``ref``,
    in its order."""
    prepared = []
    for ref_fid, row in ref.iterrows():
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
        prepared.append(
            _PreparedCopy(int(ref_fid), line, road_class, scale_class, float(buf))
        )
    return prepared


def _copied_already(con, layer, ref_fids) -> set[int]:
    """Those of ``ref_fids`` of ``layer`` logged in ``reference_copies``."""
    if not ref_fids:
        return set()
    placeholders = ", ".join("?" * len(ref_fids))
    return {
        int(r[0])
        for r in con.execute(
            f'SELECT reference_fid FROM "{REFERENCE_COPIES_LAYER}" '
            f"WHERE reference_layer = ? AND reference_fid IN ({placeholders})",
            [layer, *ref_fids],
        )
    }


def _insert_copies(
    con, prepared: list[_PreparedCopy], *, layer, reason, annotator, data_source
) -> tuple[int, ...]:
    """Insert ``prepared`` reference roads as ``added`` labels rows with
    ``reason``, each logged in ``reference_copies``. Returns the new fids."""
    geom_col, srs = con.execute(
        "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?",
        (LABELS_LAYER,),
    ).fetchone()
    copied = []
    for item in prepared:
        blob = gpkg_geometry.encode(item.line, int(srs))
        cursor = con.execute(
            f'INSERT INTO "{LABELS_LAYER}" '
            f'("{geom_col}", raw_id, status, reason, annotator, '
            "data_source, road_class, scale_class, buffer, surface) "
            "VALUES (?, NULL, 'added', ?, ?, ?, ?, ?, ?, NULL)",
            (
                blob,
                reason,
                annotator,
                data_source,
                item.road_class,
                item.scale_class,
                item.buffer,
            ),
        )
        label_fid = int(cursor.lastrowid)
        con.execute(
            f'INSERT INTO "{REFERENCE_COPIES_LAYER}" '
            "(label_fid, reference_layer, reference_fid, annotator) VALUES (?, ?, ?, ?)",
            (label_fid, layer, item.reference_fid, annotator),
        )
        copied.append(label_fid)
    return tuple(copied)


class NotARoad(Exception):
    """Reclassify of label rows that are not roads now: ``proposed`` or
    ``deleted``."""

    def __init__(self, rows: dict[int, str]):
        self.rows = rows
        listed = ", ".join(f"{fid} ({status})" for fid, status in sorted(rows.items()))
        super().__init__(
            f"Only roads can be reclassified; label {listed} "
            f"{'is' if len(rows) == 1 else 'are'} not a road now. Nothing was written."
        )


def reclassify(
    gpkg,
    fids,
    scale: ScaleClass,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
) -> tuple[int, ...]:
    """Give label rows ``fids`` the road label base's added-road class of
    ``scale`` (large, medium or small), with its ``scale_class`` and
    ``buffer``, and return the fids that changed.

    A ``kept`` row becomes ``modified`` with reason ``reclassified``. An
    ``added`` row stays ``added`` with its reason, and a ``modified`` row keeps
    its reason, taking ``reclassified`` only if it had none. Each changed row
    takes ``annotator``. A row already of that scale is left as it is, even
    if its class is a raw class of the scale (a raw ``National Road`` pressed
    large). Any
    ``proposed`` or ``deleted`` row, or a fid not in labels, refuses the whole
    request without writing anything.
    """
    annotator = _checked_annotator(annotator)
    label_base = package_label_base(gpkg)
    if label_base is None:
        raise ValueError(f"{gpkg}: no label_base in package_metadata")
    road_class, scale_class, buf = added_road_class(label_base, scale)
    fids = sorted({int(f) for f in fids})
    if not fids:
        raise ValueError("Pick at least one road to reclassify.")
    with _writing(gpkg, record=record) as con:
        placeholders = ", ".join("?" * len(fids))
        rows = {
            int(fid): (status, reason, current)
            for fid, status, reason, current in con.execute(
                f'SELECT fid, status, reason, scale_class FROM "{LABELS_LAYER}" '
                f"WHERE fid IN ({placeholders})",
                fids,
            )
        }
        missing = [f for f in fids if f not in rows]
        if missing:
            raise ValueError(
                f"No label with fid {', '.join(map(str, missing))} in this zone."
            )
        not_roads = {
            f: status
            for f, (status, _, _) in rows.items()
            if status not in ROAD_STATUSES
        }
        if not_roads:
            raise NotARoad(not_roads)
        changed = []
        for fid, (status, reason, current) in rows.items():
            if current == scale_class:
                continue
            if status == "kept":
                status, reason = "modified", "reclassified"
            elif status == "modified" and not reason:
                reason = "reclassified"
            con.execute(
                f'UPDATE "{LABELS_LAYER}" SET status = ?, reason = ?, annotator = ?, '
                "road_class = ?, scale_class = ?, buffer = ? WHERE fid = ?",
                (status, reason, annotator, road_class, scale_class, float(buf), fid),
            )
            changed.append(fid)
    return tuple(changed)


def set_categories_done(
    gpkg,
    done: bool,
    *,
    annotator: str,
    record: review_history.Recording | None = None,
):
    """Record the category pass as done, or clear it, with who and when.
    Setting it to what it already is writes nothing."""
    annotator = _checked_annotator(annotator)
    with _writing(gpkg, record=record) as con:
        con.execute(
            f'UPDATE "{CATEGORY_PASS_LAYER}" SET done = ?, annotator = ?, changed_at = ? '
            "WHERE done IS NOT ?",
            (
                bool(done),
                annotator,
                pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
                bool(done),
            ),
        )


def progress(gpkg) -> Progress:
    """Reviewed chips out of chips, and reviewed flags out of queued flags."""
    return snapshot(gpkg).progress()


def _checked_annotator(annotator) -> str:
    if not isinstance(annotator, str) or not annotator.strip():
        raise ValueError(f"annotator must be a non-empty name, got {annotator!r}")
    return annotator.strip()


@contextmanager
def _writing(gpkg, *, record: review_history.Recording | None = None):
    """Write in one transaction. Capture row changes before committing."""
    change = None
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute("BEGIN IMMEDIATE")
        capture_columns = (
            review_history.start_capture(con) if record is not None else None
        )
        yield con
        if capture_columns is not None:
            change = review_history.read_captured_changes(con, capture_columns)
    if record is not None:
        record.change = change


def _or_none(value):
    return None if pd.isna(value) else value


def _is_set(value) -> bool:
    """A flag's ``reviewed``, with an empty one read as not reviewed."""
    return False if pd.isna(value) else bool(value)


def _grown(bounds, margin) -> Extent:
    minx, miny, maxx, maxy = bounds
    return (minx - margin, miny - margin, maxx + margin, maxy + margin)
