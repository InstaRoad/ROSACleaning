"""Hand edits on the labels layer from the panel: cut a road in two with one
click, then mark a picked piece kept or deleted.

Every change goes into QGIS's edit buffer as one undo step, like an edit made
with QGIS's own tools, so Ctrl+Z undoes it and the panel saves it before its
next decision. The review service never sees these edits until they are saved.
"""

import math

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsLineString,
    QgsPoint,
    QgsPointXY,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

# The contract's label statuses (``contract.LABEL_STATUSES``): roads now, and
# the two that are not.
ROAD_STATUSES = ("kept", "modified", "added")
DELETED = "deleted"
PROPOSED = "proposed"


class RoadEditError(Exception):
    """The click or the picked rows do not allow the edit; nothing changed."""


class ClickTool(QgsMapTool):
    """A map tool that hands each left click, in map coordinates, to ``on_click``."""

    def __init__(self, canvas, on_click):
        super().__init__(canvas)
        self.on_click = on_click
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasReleaseEvent(self, e):  # QgsMapTool calls it by this name
        if e.button() == Qt.MouseButton.LeftButton:
            self.on_click(e.mapPoint())


class BoxTool(QgsMapTool):
    """A map tool that hands a box, in map coordinates, to ``on_box``: the
    box dragged with the left button, or a small box around a click."""

    # A click gives a box this many pixels to each side of the point, and a
    # drag shorter than DRAG_PX counts as a click.
    CLICK_PX = 6
    DRAG_PX = 4

    def __init__(self, canvas, on_box):
        super().__init__(canvas)
        self.on_box = on_box
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._start = None
        self._start_px = None
        self.band = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self.band.setColor(QColor(255, 200, 0, 60))
        self.band.setStrokeColor(QColor(255, 200, 0))
        self.band.setWidth(2)

    def canvasPressEvent(self, e):  # QgsMapTool calls it by this name
        if e.button() == Qt.MouseButton.LeftButton:
            self._start, self._start_px = e.mapPoint(), e.pos()

    def canvasMoveEvent(self, e):  # QgsMapTool calls it by this name
        if self._start is not None:
            box = QgsRectangle(self._start, e.mapPoint())
            self.band.setToGeometry(QgsGeometry.fromRect(box), None)

    def canvasReleaseEvent(self, e):  # QgsMapTool calls it by this name
        if self._start is None or e.button() != Qt.MouseButton.LeftButton:
            return
        start, self._start = self._start, None
        self.band.reset(Qgis.GeometryType.Polygon)
        self.on_box(
            self.box(start, e.mapPoint(), (e.pos() - self._start_px).manhattanLength())
        )

    def box(self, start, end, dragged_px) -> QgsRectangle:
        """The box from ``start`` to ``end``, or around ``start`` for a click."""
        if dragged_px >= self.DRAG_PX:
            return QgsRectangle(start, end)
        r = self.CLICK_PX * self.canvas().mapUnitsPerPixel()
        return QgsRectangle(start.x() - r, start.y() - r, start.x() + r, start.y() + r)

    def deactivate(self):  # QgsMapTool calls it by this name
        self._start = None
        self.band.reset(Qgis.GeometryType.Polygon)
        super().deactivate()


def road_at(
    layer: QgsVectorLayer, point: QgsPointXY, tolerance: float, statuses=None
) -> QgsFeature | None:
    """The labels row nearest ``point`` within ``tolerance`` (layer units),
    among rows whose status is in ``statuses`` (any status when None)."""
    rect = QgsRectangle(
        point.x() - tolerance,
        point.y() - tolerance,
        point.x() + tolerance,
        point.y() + tolerance,
    )
    here = QgsGeometry.fromPointXY(point)
    near = [
        (f.geometry().distance(here), f)
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect))
        if f.hasGeometry() and (statuses is None or f["status"] in statuses)
    ]
    near = [(d, f) for d, f in near if d <= tolerance]
    return min(near, key=lambda df: df[0])[1] if near else None


def cut(
    layer: QgsVectorLayer, road: QgsFeature, point: QgsPointXY, tolerance: float
) -> list[int]:
    """Cut ``road`` in two at the point on it nearest ``point``, with a short
    blade across it there, and return the ids of both pieces. Only ``road`` is
    cut, even where another road passes within ``tolerance``. Both pieces keep
    every attribute, as with QGIS's Split Features."""
    geometry = road.geometry()
    _, at, after, _ = geometry.closestSegmentWithContext(point)
    if after < 1:
        raise RoadEditError(f"Can't find where to cut road row {road.id()}.")
    a, b = geometry.vertexAt(after - 1), geometry.vertexAt(after)
    length = math.hypot(b.x() - a.x(), b.y() - a.y())
    if length == 0:
        raise RoadEditError(f"Can't find where to cut road row {road.id()}.")
    # Perpendicular to the segment, reaching ``tolerance`` to each side.
    across_x = -(b.y() - a.y()) / length * tolerance
    across_y = (b.x() - a.x()) / length * tolerance
    blade = QgsLineString(
        [
            QgsPoint(at.x() + across_x, at.y() + across_y),
            QgsPoint(at.x() - across_x, at.y() - across_y),
        ]
    )
    start_editing(layer)
    before = set(layer.allFeatureIds())
    selected = layer.selectedFeatureIds()
    # QGIS splits only the selected rows when there are any.
    layer.selectByIds([road.id()])
    layer.beginEditCommand("Cut road")
    try:
        result = layer.splitFeatures(blade, False, False)
    except Exception:
        layer.destroyEditCommand()
        raise
    finally:
        layer.selectByIds(selected)
    # QGIS 3 answers with the result alone, QGIS 4 with (result, ...).
    if isinstance(result, tuple):
        result = result[0]
    added = sorted(set(layer.allFeatureIds()) - before)
    if result != Qgis.GeometryOperationResult.Success or not added:
        layer.destroyEditCommand()
        raise RoadEditError(
            f"Road row {road.id()} was not cut. Click on the road, away from its ends."
        )
    layer.endEditCommand()
    return [road.id(), *added]


def mark_deleted(layer: QgsVectorLayer, fids, defect: str, annotator: str) -> list[int]:
    """Set the rows ``fids`` to ``status = deleted`` with ``defect``. Every
    other piece of the same raw road that is still ``kept`` is shorter than
    its raw road now, so it becomes ``modified`` with the same defect.
    Returns the ids of those other pieces."""
    rows = _rows(layer, fids)
    if any(f["status"] == PROPOSED for f in rows):
        raise RoadEditError("A proposal is accepted or rejected with A or X.")
    raw_ids = sorted({int(f["raw_id"]) for f in rows if not is_null(f["raw_id"])})
    others = []
    if raw_ids:
        listed = ", ".join(map(str, raw_ids))
        request = QgsFeatureRequest().setFilterExpression(
            f'"raw_id" IN ({listed}) AND "status" = \'kept\''
        )
        others = [f.id() for f in layer.getFeatures(request) if f.id() not in fids]
    with _command(layer, "Delete road piece"):
        for fid in fids:
            _set(layer, fid, annotator, status=DELETED, defect=defect)
        for fid in others:
            _set(layer, fid, annotator, status="modified", defect=defect)
    return others


def mark_kept(
    layer: QgsVectorLayer,
    raw_layer: QgsVectorLayer | None,
    fids,
    defect: str,
    annotator: str,
) -> dict[int, str]:
    """Make the deleted rows ``fids`` roads again and return their new
    status. A row with no raw road becomes ``added``. A row whose line is
    still its raw road's becomes ``kept`` with no defect. Any other row, such
    as a cut piece, becomes ``modified``, keeping its defect or else taking
    ``defect``. Rows that are already roads are left alone."""
    rows = _rows(layer, fids)
    if any(f["status"] == PROPOSED for f in rows):
        raise RoadEditError("A proposal is accepted or rejected with A or X.")
    changed = {}
    with _command(layer, "Keep road piece"):
        for f in rows:
            if f["status"] != DELETED:
                continue
            if is_null(f["raw_id"]):
                changed[f.id()] = "added"
                _set(layer, f.id(), annotator, status="added")
            elif _is_raw(f, raw_layer):
                changed[f.id()] = "kept"
                _set(layer, f.id(), annotator, status="kept", defect=None)
            else:
                changed[f.id()] = "modified"
                kept_defect = defect if is_null(f["defect"]) else f["defect"]
                _set(layer, f.id(), annotator, status="modified", defect=kept_defect)
    return changed


def fill_drawn(layer: QgsVectorLayer, fid: int, defect: str, annotator: str) -> bool:
    """Give a road just drawn with the panel's Draw road the panel's defect
    and the annotator, when it is ``added`` and its form left the defect
    empty. Returns whether it changed the row."""
    row = layer.getFeature(fid)
    if not row.isValid() or row["status"] != "added" or not is_null(row["defect"]):
        return False
    with _command(layer, "Fill drawn road"):
        _set(layer, fid, annotator, defect=defect)
    return True


def _is_raw(row: QgsFeature, raw_layer: QgsVectorLayer | None) -> bool:
    if raw_layer is None:
        return False
    request = QgsFeatureRequest().setFilterExpression(
        f'"raw_id" = {int(row["raw_id"])}'
    )
    raw = next(raw_layer.getFeatures(request), None)
    return raw is not None and row.geometry().isGeosEqual(raw.geometry())


def _rows(layer, fids) -> list[QgsFeature]:
    if not fids:
        raise RoadEditError("Pick a road first: P, then click it on the map.")
    return [layer.getFeature(fid) for fid in fids]


def _set(layer, fid, annotator, **values):
    if annotator:
        values["annotator"] = annotator
    for name, value in values.items():
        layer.changeAttributeValue(fid, layer.fields().indexOf(name), value)


def start_editing(layer):
    if not layer.isEditable() and not layer.startEditing():
        raise RoadEditError(f"QGIS can't start editing {layer.name()}.")


class _command:
    """One undo step on ``layer``, started in edit mode."""

    def __init__(self, layer, text):
        self.layer, self.text = layer, text

    def __enter__(self):
        start_editing(self.layer)
        self.layer.beginEditCommand(self.text)

    def __exit__(self, kind, *_):
        if kind is None:
            self.layer.endEditCommand()
        else:
            self.layer.destroyEditCommand()


def is_null(value) -> bool:
    """Whether an attribute value is NULL, as PyQGIS gives it on Qt 5 or 6."""
    return value is None or (hasattr(value, "isNull") and value.isNull())
