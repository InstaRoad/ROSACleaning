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
from sentinel2data.cleaning.contract import FLAG_SOURCES, FLAG_TYPES

# The values each ``QueueFilter`` field takes, for the plugin's filter lists.
FILTER_CHOICES = {
    "kind": list(review.ITEM_KINDS),
    "flag_type": list(FLAG_TYPES),
    "source": list(FLAG_SOURCES),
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
    chip_order = (
        review.DEFAULT_CHIP_ORDER
        if request.get("chip_order") is None
        else request["chip_order"]
    )
    answer: dict = {"ok": True}
    match request["op"]:
        case "state":
            pass
        case "apply_fix":
            deleted = review.apply_fix(
                gpkg, request["fid"], annotator=request["annotator"]
            )
            answer["deleted"] = list(deleted)
            _after_action(gpkg, review.FLAGS_LAYER, request, queue_filter)
        case "reject":
            review.reject(gpkg, request["fid"], annotator=request["annotator"])
            _after_action(gpkg, review.FLAGS_LAYER, request, queue_filter)
        case "mark_reviewed":
            review.set_reviewed(
                gpkg,
                request["fid"],
                request["reviewed"],
                annotator=request["annotator"],
            )
            _after_action(gpkg, review.FLAGS_LAYER, request, queue_filter)
        case "undo_fix":
            review.undo_fix(gpkg, request["fid"], annotator=request["annotator"])
            _after_action(gpkg, review.FLAGS_LAYER, request, queue_filter)
        case "copy_reference":
            copied = review.copy_reference(
                gpkg, request["reference_fids"], annotator=request["annotator"]
            )
            answer["copied"] = list(copied)
        case "previous":
            answer["moved"] = review.go_back(gpkg, queue_filter) is not None
        case "next":
            answer["moved"] = review.go_forward(gpkg, queue_filter) is not None
        case "back":
            moved = review.go_back_to_undone(gpkg, queue_filter)
            answer["moved"] = moved is not None
        case "forward":
            moved = review.go_forward_to_undone(gpkg, queue_filter)
            answer["moved"] = moved is not None
        case "go_to":
            review.go_to(gpkg, request["kind"], request["fid"], queue_filter)
        case "select_flag":
            review.select_flag(gpkg, request["fid"], queue_filter)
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


def _after_action(gpkg, layer, request, queue_filter):
    """Walk on to the next item not done. With ``stay``, for an item the
    annotator picked on the map, stay on the item acted on instead."""
    move = review.stay_on if request.get("stay") else review.go_past
    move(gpkg, layer, request["fid"], queue_filter)


def _state(gpkg, queue_filter, chip_order=review.DEFAULT_CHIP_ORDER) -> dict:
    snap = review.snapshot(gpkg, chip_order=chip_order)  # the one read of the zone for this answer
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
        "choices": FILTER_CHOICES,
    }


def _entry(item: review.FlagItem) -> list:
    """One queue item for the plugin's jump list, kept short because the
    whole queue goes with every answer: kind, fid, name and status."""
    return [item.kind, item.fid, item.type, "reviewed" if item.done else ""]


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
