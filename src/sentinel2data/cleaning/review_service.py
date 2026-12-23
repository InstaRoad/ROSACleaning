"""The review service: the review core over JSON lines, for the QGIS plugin.

QGIS's Python has none of the review core's dependencies (pandas, shapely,
pyogrio), so the plugin runs this module in the repo's Python and sends one
JSON request per line on stdin. Each answer is one JSON line on stdout. Every
request names its GeoPackage, and the zone's whole review state lives in it.

The one thing the service keeps between requests is its undo history: a
``Service`` holds, for the session, what each write changed (see
``review_history``), so ``undo`` and ``redo`` can take a write back and put it
in again. The history is never stored in the zone. It clears when a request
names another GeoPackage (another zone, or another road label base's
version) and when the service restarts.

Run it with ``python -m sentinel2data.cleaning.review_service``.
"""

import dataclasses
import json
import sys

from sentinel2data.cleaning import graph_preview, review, review_history
from sentinel2data.cleaning.contract import FLAG_TYPES

# The values the plugin's lists offer: the ``QueueFilter`` scope and flag
# type, and the chip order.
CHOICES = {
    "scope": list(review.SCOPES),
    "flag_type": list(FLAG_TYPES),
    "chip_order": list(review.CHIP_ORDERS),
}


@dataclasses.dataclass(frozen=True)
class Action:
    """The undo label and optional flag or chip to return to."""

    name: str
    layer: str | None = None
    fid: int | None = None


@dataclasses.dataclass(frozen=True)
class Step:
    action: Action
    change: review_history.Change


class Service:
    """The review service for one session: answers requests and keeps the
    undo history of its writes."""

    def __init__(self):
        self.gpkg: str | None = None
        self.undo: list[Step] = []
        self.redo: list[Step] = []

    def handle(self, request: dict) -> dict:
        """Answer one request: ``{"ok": true, "state": ...}`` with the zone's
        review state after the request, or ``{"ok": false, "error": ...,
        "error_type": ...}`` when the review core refused it or failed.

        This is the plugin's only way in, so every error comes back as an
        answer and the service keeps running."""
        try:
            return self._answer(request)
        except Exception as exc:  # noqa: BLE001 (the plugin shows every failure)
            return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}

    def _answer(self, request: dict) -> dict:
        gpkg, op = request["gpkg"], request["op"]
        if gpkg != self.gpkg:
            self.gpkg, self.undo, self.redo = gpkg, [], []
        if op == "find":
            found = review.find(gpkg, request["kind"], request["fid"])
            return {"ok": True, "found": dataclasses.asdict(found)}
        if op == "graph_preview":
            graph = graph_preview.training_graph(gpkg, request.get("chip_fid"))
            return {"ok": True, "graph": graph}

        listed = _listed(request)
        if op in ("undo", "redo"):
            stepped = self._step(gpkg, op, **listed)
            return {"ok": True, "state": self._state(gpkg, **listed, snap=stepped)}

        record = review_history.Recording()
        answer, action, moved = _dispatch(request, record, **listed)
        if action is not None and record.change is not None and record.change.rows:
            self.undo.append(Step(action, record.change))
            self.redo = []
        active_fid = None
        if action is not None and action.layer == review.FLAGS_LAYER:
            assert action.fid is not None
            # The write is done, so the state read here is the answer's state
            # too, at the position chosen from it.
            snap = review.snapshot(gpkg, chip_order=listed["chip_order"])
            if request.get("stay"):
                flag = review.select_flag(
                    gpkg, action.fid, include_filtered=True, snap=snap, **listed
                )
                active_fid = action.fid
            else:
                flag = review.go_past(
                    gpkg, action.layer, action.fid, snap=snap, **listed
                )
            moved = _at_flag(snap, flag)
        elif op == "bulk_apply_fix" and request.get("current_fid") is not None:
            active_fid = request["current_fid"]
            if answer["fixed"]:  # else nothing was written, the position included
                moved = _after_bulk_fix(
                    gpkg,
                    active_fid,
                    go_on=not (request.get("stay") or answer["refused"]),
                    **listed,
                )
        elif op == "select_found_flag":
            active_fid = request["fid"]
        elif op in (
            "state",
            "preview_bulk_fix",
            "copy_reference",
            "replace_area",
            "reclassify",
            "set_categories_done",
        ):
            active_fid = request.get("active_fid")

        state = self._state(gpkg, **listed, active_fid=active_fid, snap=moved)
        return answer | {"state": state}

    def _step(self, gpkg, op, *, queue_filter, chip_order) -> review.Snapshot | None:
        """Undo the last write, or redo the last undone, and stay on its flag
        or chip. A write whose rows changed since is refused and kept.
        Returns the zone's state after, when it read it to choose the flag
        or chip."""
        side, other = (self.undo, self.redo) if op == "undo" else (self.redo, self.undo)
        if not side:
            raise NothingToStep(op)
        step = side[-1]
        put = review_history.undo if op == "undo" else review_history.redo
        action = step.action
        put(gpkg, step.change, f"{op} {action.name}")
        other.append(side.pop())
        if action.fid is None or action.layer is None:
            return None
        snap = review.snapshot(gpkg, chip_order=chip_order)
        if action.layer == review.FLAGS_LAYER:
            flag = review.stay_on(
                gpkg,
                action.layer,
                action.fid,
                queue_filter,
                chip_order=chip_order,
                snap=snap,
            )
            return _at_flag(snap, flag)
        chip = review.go_to_chip(gpkg, action.fid, chip_order=chip_order, snap=snap)
        return _on_chip(snap, chip)

    def _state(
        self, gpkg, *, queue_filter, chip_order, active_fid=None, snap=None
    ) -> dict:
        return _state(gpkg, queue_filter, chip_order, active_fid, snap) | {
            "undo": self.undo[-1].action.name if self.undo else None,
            "redo": self.redo[-1].action.name if self.redo else None,
        }


class NothingToStep(Exception):
    def __init__(self, op):
        super().__init__(f"Nothing to {op}.")


def _dispatch(
    request: dict, record: review_history.Recording, *, queue_filter, chip_order
) -> tuple[dict, Action | None, review.Snapshot | None]:
    """Run one request. Each write also describes its undo step. A move, and
    a chip mark, also return the zone's state after it: a move writes only
    the position, so the state it read, at the new position, is the answer's
    state too."""
    gpkg = request["gpkg"]
    listed = {"queue_filter": queue_filter, "chip_order": chip_order}
    answer: dict = {"ok": True}
    action = None
    moved = None
    match request["op"]:
        case "state":
            pass
        case "apply_fix":
            fid = request["fid"]
            deleted = review.apply_fix(
                gpkg, fid, annotator=request["annotator"], record=record
            )
            answer["deleted"] = list(deleted)
            action = Action(f"apply fix on #{fid}", review.FLAGS_LAYER, fid)
        case "preview_bulk_fix":
            planned = review.preview_bulk_fix(
                gpkg, request["fids"], request["flag_type"], chip_order=chip_order
            )
            answer |= dataclasses.asdict(planned)
        case "bulk_apply_fix":
            flag_type = request["flag_type"]
            done = review.bulk_apply_fix(
                gpkg,
                request["fids"],
                flag_type,
                annotator=request["annotator"],
                chip_order=chip_order,
                record=record,
            )
            answer |= dataclasses.asdict(done)
            n = len(done.fixed)
            action = Action(f"apply fix on {n} {flag_type} flag{'' if n == 1 else 's'}")
        case "reject":
            fid = request["fid"]
            review.reject(gpkg, fid, annotator=request["annotator"], record=record)
            action = Action(f"reject #{fid}", review.FLAGS_LAYER, fid)
        case "mark_reviewed":
            fid = request["fid"]
            review.set_reviewed(
                gpkg,
                fid,
                request["reviewed"],
                annotator=request["annotator"],
                record=record,
            )
            done = "reviewed" if request["reviewed"] else "not reviewed"
            action = Action(f"#{fid} {done}", review.FLAGS_LAYER, fid)
        case "undo_fix":
            fid = request["fid"]
            review.undo_fix(gpkg, fid, annotator=request["annotator"], record=record)
            action = Action(f"undo fix on #{fid}", review.FLAGS_LAYER, fid)
        case "copy_reference":
            copied = review.copy_reference(
                gpkg,
                request["reference_fids"],
                annotator=request["annotator"],
                layer=request.get("layer", review.REFERENCE_LAYER),
                record=record,
            )
            answer["copied"] = list(copied)
            roads = (
                "reference road"
                if len(copied) == 1
                else f"{len(copied)} reference roads"
            )
            action = Action(f"copy {roads}")
        case "replace_area":
            replaced = review.replace_area(
                gpkg, request["box"], annotator=request["annotator"], record=record
            )
            answer |= {
                "deleted": list(replaced.deleted),
                "added": list(replaced.added),
                "skipped": list(replaced.skipped),
            }
            action = Action("replace area")
        case "reclassify":
            changed = review.reclassify(
                gpkg,
                request["fids"],
                request["scale"],
                annotator=request["annotator"],
                record=record,
            )
            answer["reclassified"] = list(changed)
            roads = (
                f"label #{changed[0]}"
                if len(changed) == 1
                else f"{len(changed)} labels"
            )
            action = Action(f"reclassify {roads} {request['scale']}")
        case "set_categories_done":
            done = bool(request["done"])
            review.set_categories_done(
                gpkg, done, annotator=request["annotator"], record=record
            )
            action = Action("categories done" if done else "categories not done")
        case "previous_flag" | "next_flag" as op:
            go = (
                review.go_previous_flag
                if op == "previous_flag"
                else review.go_next_flag
            )
            snap = review.snapshot(gpkg, chip_order=chip_order)
            flag = go(gpkg, queue_filter, chip_order=chip_order, snap=snap)
            answer["moved"] = flag is not None
            moved = _on_flag(snap, flag)
        case "select_flag" | "select_found_flag" as op:
            snap = review.snapshot(gpkg, chip_order=chip_order)
            flag = review.select_flag(
                gpkg,
                request["fid"],
                include_filtered=op == "select_found_flag",
                snap=snap,
                **listed,
            )
            moved = _on_flag(snap, flag)
        case "previous_chip" | "next_chip" as op:
            go = (
                review.go_previous_chip
                if op == "previous_chip"
                else review.go_next_chip
            )
            snap = review.snapshot(gpkg, chip_order=chip_order)
            chip = go(gpkg, chip_order=chip_order, snap=snap)
            answer["moved"] = chip is not None
            moved = _on_chip(snap, chip)
        case "go_to_chip":
            snap = review.snapshot(gpkg, chip_order=chip_order)
            # A chip by fid, or by the name an annotator typed.
            fid = (
                review.chip_named(snap, request["name"]).fid
                if "name" in request
                else request["fid"]
            )
            chip = review.go_to_chip(gpkg, fid, chip_order=chip_order, snap=snap)
            moved = _on_chip(snap, chip)
        case "set_chip_reviewed":
            fid = request["fid"]
            review_result, moved = review.set_chip_reviewed_with_snapshot(
                gpkg,
                fid,
                request["reviewed"],
                annotator=request["annotator"],
                record=record,
                chip_order=chip_order,
            )
            answer["chip_review"] = dataclasses.asdict(review_result)
            done = "reviewed" if review_result.reviewed else "not reviewed"
            action = Action(
                f"chip {review_result.chip} {done}", review.CHIPS_LAYER, fid
            )
        case op:
            raise ValueError(f"unknown op {op!r}")
    return answer, action, moved


def _after_bulk_fix(
    gpkg, fid: int, *, go_on: bool, queue_filter, chip_order
) -> review.Snapshot:
    """The zone's state after a bulk fix sent with ``fid`` as the panel's
    current flag. With ``go_on``, move past that flag if it is reviewed.
    Otherwise stay on it, even when a filter leaves it out."""
    listed = {"queue_filter": queue_filter, "chip_order": chip_order}
    snap = review.snapshot(gpkg, chip_order=chip_order)
    if go_on and any(i.fid == fid and i.done for i in snap.items):
        flag = review.go_past(gpkg, review.FLAGS_LAYER, fid, snap=snap, **listed)
    else:
        flag = review.select_flag(gpkg, fid, include_filtered=True, snap=snap, **listed)
    return _at_flag(snap, flag)


def _on_flag(snap: review.Snapshot, flag: review.FlagItem | None) -> review.Snapshot:
    """``snap`` after a move stored ``flag`` as the position, or after no move."""
    if flag is None:
        return snap
    return dataclasses.replace(snap, position=(review.FLAGS_LAYER, flag.fid))


def _at_flag(snap: review.Snapshot, flag: review.FlagItem | None) -> review.Snapshot:
    """``snap`` after an action stored ``flag`` as the position, or cleared
    the position when ``flag`` is None."""
    position = None if flag is None else (review.FLAGS_LAYER, flag.fid)
    return dataclasses.replace(snap, position=position)


def _on_chip(snap: review.Snapshot, chip: review.ChipItem | None) -> review.Snapshot:
    """``snap`` after a move stored ``chip`` as the chip position, or after no
    move."""
    if chip is None:
        return snap
    return dataclasses.replace(snap, chip_position=chip.fid)


def _listed(request: dict) -> dict:
    """The request's flag list settings: its ``QueueFilter`` and its chip
    order, checked once."""
    queue_filter = review.QueueFilter(**(request.get("filter") or {}))
    # The annotator's own setting, sent with each request, never stored.
    chip_order = request.get("chip_order") or review.DEFAULT_CHIP_ORDER
    if chip_order not in review.CHIP_ORDERS:
        raise ValueError(
            f"chip order must be one of {review.CHIP_ORDERS}, got {chip_order!r}"
        )
    return {"queue_filter": queue_filter, "chip_order": chip_order}


def _state(
    gpkg,
    queue_filter,
    chip_order,
    active_fid: int | None,
    snap: review.Snapshot | None = None,
) -> dict:
    # The one read of the zone for this answer, unless the request read it
    # already.
    snap = snap or review.snapshot(gpkg, chip_order=chip_order)
    queue = snap.queue(queue_filter)
    selected = None
    if snap.position == (review.FLAGS_LAYER, active_fid):
        selected = next((i for i in snap.items if i.fid == active_fid), None)
    item = selected or snap.current(queue_filter)
    chip = snap.current_chip()
    chips = list(snap.chips)
    p = snap.progress()
    return {
        "item": None if item is None else _item(item),
        "active_fid": None if selected is None else selected.fid,
        "fix": _fix(gpkg, item),
        "roads": list(review.flag_roads(gpkg, item.fid)) if item is not None else [],
        "index": next(
            (n for n, listed in enumerate(queue) if listed == item), len(queue)
        ),
        "length": len(queue),
        "items": [_entry(i) for i in queue],
        "proposal_fids": [i.fid for i in queue if i.is_proposal],
        "chip": None if chip is None else dataclasses.asdict(chip),
        "chip_index": None if chip is None else chips.index(chip),
        "progress": {
            "done": p.done,
            "total": p.total,
            "remaining": p.remaining,
            **dataclasses.asdict(p),
        },
        "hidden": sorted(snap.hidden),
        "choices": CHOICES,
    }


def _entry(item: review.FlagItem) -> list:
    """One flag of the plugin's flag list, kept short because the whole list
    goes with every answer: ``[fid, name, type, reviewed, chip]``. The name is
    what the list shows and what typing filters, "#12 stub" or "#3 gap
    (proposal)". The chip is its number in its tile, or None."""
    name = f"#{item.fid} {item.type}" + (" (proposal)" if item.is_proposal else "")
    return [item.fid, name, item.type, item.reviewed, item.chip]


def _fix(gpkg, item: review.FlagItem | None) -> dict | None:
    """What Apply fix does, or did, to the labels for a flag item."""
    if item is None:
        return None
    return dataclasses.asdict(review.fix_preview(gpkg, item.fid))


def _item(item: review.FlagItem) -> dict:
    return {"kind": item.kind, "done": item.done, **dataclasses.asdict(item)}


def serve(stdin=sys.stdin, stdout=sys.stdout):
    service = Service()
    for line in stdin:
        if line.strip():
            stdout.write(json.dumps(service.handle(json.loads(line))) + "\n")
            stdout.flush()


if __name__ == "__main__":
    # The plugin reads one JSON line per request, so anything else the core
    # or its libraries print goes to stderr.
    answers, sys.stdout = sys.stdout, sys.stderr
    serve(stdout=answers)
