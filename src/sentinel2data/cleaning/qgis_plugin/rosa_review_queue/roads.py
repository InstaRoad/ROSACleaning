"""Hand edits on the labels layer from the panel: cut a road in two with one
click, then mark a picked piece kept or deleted.

Every change goes into QGIS's edit buffer as one undo step, like an edit made
with QGIS's own tools, so Ctrl+Z undoes it and the panel saves it before its
next action. The review service never sees these edits until they are saved.
"""

import math

from qgis.core import (
    Qgis,
    QgsDefaultValue,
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
from qgis.PyQt.QtCore import QPoint, Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QApplication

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
    """A map tool that draws a rubber-band box while the left button is held
    and hands the box, in map coordinates, to ``on_box`` on release. A click
    that moves less than the platform's drag distance is not a box."""

    def __init__(self, canvas, on_box):
        super().__init__(canvas)
        self.on_box = on_box
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._start: QPoint | None = None
        self._band: QgsRubberBand | None = None

    def canvasPressEvent(self, e):  # QgsMapTool calls it by this name
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._clear()
        self._start = e.pos()
        band = QgsRubberBand(self.canvas(), Qgis.GeometryType.Polygon)
        band.setColor(QColor(0, 255, 255, 60))
        band.setStrokeColor(QColor(0, 255, 255))
        band.setWidth(2)
        self._band = band

    def canvasMoveEvent(self, e):  # QgsMapTool calls it by this name
        if self._start is not None and self._band is not None:
            self._band.setToGeometry(
                QgsGeometry.fromRect(self._box(self._start, e.pos()))
            )

    def canvasReleaseEvent(self, e):  # QgsMapTool calls it by this name
        if e.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        start = self._start
        self._clear()
        if (e.pos() - start).manhattanLength() < QApplication.startDragDistance():
            return
        box = self._box(start, e.pos())
        if box.width() > 0 and box.height() > 0:
            self.on_box(box)

    def deactivate(self):  # QgsMapTool calls it by this name
        self._clear()
        super().deactivate()

    def _clear(self):
        self._start = None
        if self._band is not None:
            self.canvas().scene().removeItem(self._band)
            self._band = None

    def _box(self, start: QPoint, end: QPoint) -> QgsRectangle:
        transform = self.canvas().getCoordinateTransform()
        return QgsRectangle(
            transform.toMapCoordinates(start), transform.toMapCoordinates(end)
        )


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


def mark_deleted(layer: QgsVectorLayer, fids, reason: str, annotator: str):
    """Set the rows ``fids`` to ``status = deleted`` with ``reason``. Other
    pieces of the same raw road stay as they are: a piece cut from its raw
    road still lies on it, so it is still ``kept``."""
    rows = _rows(layer, fids)
    if any(f["status"] == PROPOSED for f in rows):
        raise RoadEditError("A proposal is accepted or rejected with A or X.")
    with _command(layer, "Delete road piece"):
        for fid in fids:
            _set(layer, fid, annotator, status=DELETED, reason=reason)


def mark_kept(
    layer: QgsVectorLayer, fids, add_reason: str, annotator: str
) -> dict[int, str]:
    """Make the deleted rows ``fids`` roads again and return their new
    status. A row with no raw road becomes ``added`` with ``add_reason``. Any
    other row, a cut piece included, becomes ``kept`` with no reason. Rows
    that are already roads are left alone."""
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
                _set(layer, f.id(), annotator, status="added", reason=add_reason)
            else:
                changed[f.id()] = "kept"
                _set(layer, f.id(), annotator, status="kept", reason=None)
    return changed


def fill_drawn(layer: QgsVectorLayer, fid: int, reason: str, annotator: str) -> bool:
    """Give a road just drawn with the panel's Draw road the panel's add
    reason and the annotator, when it is ``added`` and its form left the
    reason empty. Returns whether it changed the row."""
    row = layer.getFeature(fid)
    if not row.isValid() or row["status"] != "added" or not is_null(row["reason"]):
        return False
    with _command(layer, "Fill drawn road"):
        _set(layer, fid, annotator, reason=reason)
    return True


def set_default_reason(layer: QgsVectorLayer, reason: str | None):
    """Make ``reason`` the default reason of a new labels row, or remove the
    default with None. The form refuses an added road with no reason, so the
    panel's Draw road sets its add reason as the default while drawing."""
    layer.setDefaultValueDefinition(
        layer.fields().indexOf("reason"),
        QgsDefaultValue("'" + reason.replace("'", "''") + "'" if reason else ""),
    )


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
