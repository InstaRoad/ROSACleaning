"""The review service: the review core over JSON lines, for the QGIS plugin.

QGIS's Python has none of the review core's dependencies (pandas, shapely,
pyogrio), so the plugin runs this module in the repo's Python and sends one
JSON request per line on stdin. Each answer is one JSON line on stdout. Every
request names its GeoPackage and the service keeps no state between
requests, like the review core under it.

Run it with ``python -m sentinel2data.cleaning.review_service``.
"""

import dataclasses
import json
import sys

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import FLAG_TYPES

# The values the plugin's lists offer: the ``QueueFilter`` scope and flag
# type, and the chip order.
CHOICES = {
    "scope": list(review.SCOPES),
    "flag_type": list(FLAG_TYPES),
    "chip_order": list(review.CHIP_ORDERS),
}


def handle(request: dict) -> dict:
    """Answer one request: ``{"ok": true, "state": ...}`` with the zone's
    review state after the request, or ``{"ok": false, "error": ...,
    "error_type": ...}`` when the review core refused it or failed.

    This is the plugin's only way in, so every error comes back as an answer
    and the service keeps running."""
    try:
        return _answer(request)
    except Exception as exc:  # noqa: BLE001 (the plugin shows every failure)
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}


def _answer(request: dict) -> dict:
    gpkg = request["gpkg"]
    if request["op"] == "find":
        # Reads one feature and moves nothing, so the queue state is left out.
        found = review.find(gpkg, request["kind"], request["fid"])
        return {"ok": True, "found": dataclasses.asdict(found)}
    queue_filter = review.QueueFilter(**(request.get("filter") or {}))
    # The annotator's own setting, sent with each request, never stored.
    chip_order = request.get("chip_order") or review.DEFAULT_CHIP_ORDER
    if chip_order not in review.CHIP_ORDERS:
        raise ValueError(
            f"chip order must be one of {review.CHIP_ORDERS}, got {chip_order!r}"
        )
    listed = {"queue_filter": queue_filter, "chip_order": chip_order}
    answer: dict = {"ok": True}
    match request["op"]:
        case "state":
            pass
        case "apply_fix":
            deleted = review.apply_fix(
                gpkg, request["fid"], annotator=request["annotator"]
            )
            answer["deleted"] = list(deleted)
            _after_action(gpkg, request, **listed)
        case "reject":
            review.reject(gpkg, request["fid"], annotator=request["annotator"])
            _after_action(gpkg, request, **listed)
        case "mark_reviewed":
            review.set_reviewed(
                gpkg,
                request["fid"],
                request["reviewed"],
                annotator=request["annotator"],
            )
            _after_action(gpkg, request, **listed)
        case "undo_fix":
            review.undo_fix(gpkg, request["fid"], annotator=request["annotator"])
            _after_action(gpkg, request, **listed)
        case "copy_reference":
            copied = review.copy_reference(
                gpkg, request["reference_fids"], annotator=request["annotator"]
            )
            answer["copied"] = list(copied)
        case "previous_flag":
            answer["moved"] = review.go_previous_flag(gpkg, **listed) is not None
        case "next_flag":
            answer["moved"] = review.go_next_flag(gpkg, **listed) is not None
        case "select_flag":
            review.select_flag(gpkg, request["fid"], **listed)
        case "previous_chip":
            answer["moved"] = (
                review.go_previous_chip(gpkg, chip_order=chip_order) is not None
            )
        case "next_chip":
            answer["moved"] = (
                review.go_next_chip(gpkg, chip_order=chip_order) is not None
            )
        case "go_to_chip":
            review.go_to_chip(gpkg, request["fid"], chip_order=chip_order)
        case "set_chip_reviewed":
            done = review.set_chip_reviewed(
                gpkg,
                request["fid"],
                request["reviewed"],
                annotator=request["annotator"],
            )
            answer["chip_review"] = dataclasses.asdict(done)
        case op:
            raise ValueError(f"unknown op {op!r}")
    return answer | {"state": _state(gpkg, queue_filter, chip_order)}


def _after_action(gpkg, request, **listed):
    """Walk on to the next flag in the list not reviewed. With ``stay``, for a
    flag the annotator picked on the map, stay on the flag acted on instead."""
    move = review.stay_on if request.get("stay") else review.go_past
    move(gpkg, review.FLAGS_LAYER, request["fid"], **listed)


def _state(gpkg, queue_filter, chip_order) -> dict:
    # The one read of the zone for this answer.
    snap = review.snapshot(gpkg, chip_order=chip_order)
    queue = snap.queue(queue_filter)
    item = snap.current(queue_filter)
    chip = snap.current_chip()
    chips = list(snap.chips)
    p = snap.progress()
    return {
        "item": None if item is None else _item(item),
        "fix": _fix(gpkg, item),
        "roads": list(review.flag_roads(gpkg, item.fid)) if item is not None else [],
        "index": len(queue) if item is None else queue.index(item),
        "length": len(queue),
        "items": [_entry(i) for i in queue],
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
    for line in stdin:
        if line.strip():
            stdout.write(json.dumps(handle(json.loads(line))) + "\n")
            stdout.flush()


if __name__ == "__main__":
    # The plugin reads one JSON line per request, so anything else the core
    # or its libraries print goes to stderr.
    answers, sys.stdout = sys.stdout, sys.stderr
    serve(stdout=answers)
