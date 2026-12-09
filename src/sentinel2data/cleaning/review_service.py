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

from sentinel2data.cleaning import review, review_history
from sentinel2data.cleaning.contract import FLAG_SOURCES, FLAG_TYPES

# The values each ``QueueFilter`` field takes, for the plugin's filter lists.
FILTER_CHOICES = {
    "kind": list(review.ITEM_KINDS),
    "flag_type": list(FLAG_TYPES),
    "source": list(FLAG_SOURCES),
}


# The ops that write the zone, so undo and redo can take them back.
WRITES = (
    "apply_fix",
    "reject",
    "mark_reviewed",
    "undo_fix",
    "copy_reference",
    "set_chip_reviewed",
)


@dataclasses.dataclass(frozen=True)
class Step:
    """One write on the undo or redo side: its name for the panel's buttons,
    what it changed, and the flag or chip to stay on after undoing it."""

    name: str
    change: review_history.Change
    layer: str | None
    fid: int | None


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
        gpkg = request["gpkg"]
        if gpkg != self.gpkg:
            self.gpkg, self.undo, self.redo = gpkg, [], []
        queue_filter = review.QueueFilter(**(request.get("filter") or {}))
        match request["op"]:
            case "undo" | "redo" as op:
                self._step(gpkg, op, queue_filter)
                return {"ok": True, "state": self._state(gpkg, queue_filter)}
            case op if op in WRITES:
                before = review_history.read_rows(gpkg)
                answer = _answer(request)
                change = review_history.change(before, review_history.read_rows(gpkg))
                if change.rows:
                    self.undo.append(_step_of(request, answer, change))
                    self.redo = []
            case _:
                answer = _answer(request)
        if "found" not in answer:
            answer["state"] = self._state(gpkg, queue_filter)
        return answer

    def _step(self, gpkg, op, queue_filter):
        """Undo the last write, or redo the last undone, and stay on its flag
        or chip. A write whose rows changed since is refused and kept."""
        side, other = (self.undo, self.redo) if op == "undo" else (self.redo, self.undo)
        if not side:
            raise NothingToStep(op)
        step = side[-1]
        put = review_history.undo if op == "undo" else review_history.redo
        put(gpkg, step.change, f"{op} {step.name}")
        other.append(side.pop())
        if step.layer == review.FLAGS_LAYER:
            review.stay_on(gpkg, step.layer, step.fid, queue_filter)
        elif step.layer == review.CHIPS_LAYER:
            review.go_to_chip(gpkg, step.fid)

    def _state(self, gpkg, queue_filter) -> dict:
        return _state(gpkg, queue_filter) | {
            "undo": self.undo[-1].name if self.undo else None,
            "redo": self.redo[-1].name if self.redo else None,
        }


class NothingToStep(Exception):
    def __init__(self, op):
        super().__init__(f"Nothing to {op}.")


def _step_of(request: dict, answer: dict, change) -> Step:
    """The undo step for write ``request``, named the way the panel shows it."""
    op, fid = request["op"], request.get("fid")
    flag = (review.FLAGS_LAYER, fid)
    match op:
        case "apply_fix":
            return Step(f"apply fix on #{fid}", change, *flag)
        case "reject":
            return Step(f"reject #{fid}", change, *flag)
        case "undo_fix":
            return Step(f"undo fix on #{fid}", change, *flag)
        case "mark_reviewed":
            done = "reviewed" if request["reviewed"] else "not reviewed"
            return Step(f"#{fid} {done}", change, *flag)
        case "set_chip_reviewed":
            chip = answer["chip_review"]["chip"]
            done = "reviewed" if request["reviewed"] else "not reviewed"
            return Step(f"chip {chip} {done}", change, review.CHIPS_LAYER, fid)
        case "copy_reference":
            n = len(answer["copied"])
            roads = "reference road" if n == 1 else f"{n} reference roads"
            return Step(f"copy {roads}", change, None, None)
    raise ValueError(f"{op!r} is not a write")


def _answer(request: dict) -> dict:
    """Run one request on the review core, the zone state left out."""
    gpkg = request["gpkg"]
    if request["op"] == "find":
        # Reads one feature and moves nothing, so the queue state is left out.
        found = review.find(gpkg, request["kind"], request["fid"])
        return {"ok": True, "found": dataclasses.asdict(found)}
    queue_filter = review.QueueFilter(**(request.get("filter") or {}))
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
            answer["moved"] = review.go_previous_chip(gpkg) is not None
        case "next_chip":
            answer["moved"] = review.go_next_chip(gpkg) is not None
        case "go_to_chip":
            review.go_to_chip(gpkg, request["fid"])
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
    return answer


def _after_action(gpkg, layer, request, queue_filter):
    """Walk on to the next item not done. With ``stay``, for an item the
    annotator picked on the map, stay on the item acted on instead."""
    move = review.stay_on if request.get("stay") else review.go_past
    move(gpkg, layer, request["fid"], queue_filter)


def _state(gpkg, queue_filter) -> dict:
    snap = review.snapshot(gpkg)  # the one read of the zone for this answer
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
