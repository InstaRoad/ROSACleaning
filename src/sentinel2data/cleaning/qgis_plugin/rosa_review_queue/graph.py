"""Display a saved training graph as temporary layers on the QGIS canvas."""

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsRectangle,
    QgsRendererCategory,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QMetaType, Qt
from qgis.PyQt.QtWidgets import QLabel

from .client import ServiceError
from .zone import S2_RGB

GRAPH_PREVIEW = "Graph preview"
# Service actions that can change the saved roads in the graph.
ROAD_WRITES = {"apply_fix", "undo_fix", "copy_reference", "undo", "redo"}
MARKERS = {
    "vertex": ("circle", "1.5"),
    "dead end": ("square", "2.4"),
    "junction": ("diamond", "3.0"),
}


class GraphPreview:
    """Remember the active tile and draw its graph without registering project layers."""

    def __init__(self, canvas, client, report):
        self.canvas = canvas
        self.client = client
        self.report = report
        self.key = None
        self._layers = []
        self._restore = []
        self._rgb = None
        self.legend = QLabel(canvas) if canvas is not None else None
        if self.legend is not None:
            self.legend.setObjectName("rosa_graph_legend")
            self.legend.setTextFormat(Qt.TextFormat.PlainText)
            self.legend.setStyleSheet(
                "background: #172127; color: white; border: 1px solid #526269; padding: 5px;"
            )
            self.legend.move(8, 8)
            self.legend.hide()

    def activate(self, zone, chip, enter):
        """Resolve the graph first so a failed activation leaves the current view in place."""
        key = self._tile_key(zone, chip)
        if key is not None and self.key == key:
            return
        rgb = zone.project.mapLayer(S2_RGB) if zone is not None else None
        if zone is not None and (
            self.canvas is None or rgb is None or not rgb.isValid()
        ):
            self.report(
                "Graph preview unavailable. The packaged Sentinel-2 RGB is unavailable.",
                error=True,
            )
            return
        graph = self._read(zone, chip)
        if graph is None:
            return

        def show():
            if self._rgb is None:
                self._restore = self.canvas.layers()
                self._rgb = rgb
                self.canvas.layersChanged.connect(self._keep_layers)
            self._display(graph)
            self.key = key
            return True

        if enter(GRAPH_PREVIEW, show, cleanup=self.close):
            self.report(f"Graph preview for {graph['tile_id']}.")

    def refresh(self, zone, chip):
        key = self._tile_key(zone, chip)
        if self._rgb is None or (key is not None and key == self.key):
            return
        graph = self._read(zone, chip)
        self._display(graph)
        self.key = key if graph is not None else None

    def invalidate(self):
        self.key = None

    @property
    def unavailable(self) -> bool:
        return self._rgb is not None and self.key is None

    def close(self):
        if self._rgb is None:
            return
        self.canvas.layersChanged.disconnect(self._keep_layers)
        self.canvas.setLayers(
            [layer for layer in self._restore if not sip.isdeleted(layer)]
        )
        self._rgb = None
        self._layers = []
        self._restore = []
        self.key = None
        self.legend.hide()

    def dispose(self):
        """Release the legend widget when the plugin unloads."""
        self.close()
        if self.legend is not None:
            self.legend.deleteLater()
            self.legend = None

    @staticmethod
    def _tile_key(zone, chip):
        return (zone.gpkg, chip["tile_fid"]) if zone is not None and chip else None

    def _read(self, zone, chip):
        if zone is None or not chip:
            self.report(
                "Graph preview unavailable. There is no current chip.", error=True
            )
            return None
        try:
            answer = self.client.ask("graph_preview", zone.gpkg, chip_fid=chip["fid"])
            if answer["ok"]:
                return answer["graph"]
            reason = answer["error"]
        except ServiceError as exc:
            reason = str(exc)
        self.report(f"Graph preview unavailable. {reason}", error=True)
        return None

    def _display(self, graph):
        layers = _graph_layers(graph, self._rgb.crs()) if graph else []
        self._layers = [*layers, self._rgb]
        self.canvas.setLayers(self._layers)
        self.legend.setVisible(graph is not None)
        if graph is not None:
            tile = graph["tile_id"]
            position = "_".join(tile.rsplit("_", 2)[-2:])
            self.legend.setText(
                f"Parent tile {position}\n"
                "━ Edge   ● Vertex   ■ Dead end   ◆ Junction\n"
                "◇ Tile border, excluded from keypoints"
            )
            self.legend.setToolTip(tile)
            self.legend.adjustSize()
            self.legend.raise_()

    def _keep_layers(self):
        # QGIS's layer-tree bridge can update the canvas while preview is active.
        # Keep its latest layer list for when the preview closes.
        layers = self.canvas.layers()
        if layers != self._layers and not sip.isdeleted(self._rgb):
            self._restore = layers
            self.canvas.setLayers(self._layers)


def _layer(geometry, name, crs):
    layer = QgsVectorLayer(geometry, name, "memory")
    layer.setCrs(crs)
    layer.setReadOnly(True)
    return layer


def _graph_layers(graph, crs):
    nodes = _layer("Point", "Graph preview nodes", crs)
    edges = _layer("LineString", "Graph preview edges", crs)
    tile = _layer("Polygon", "Graph preview parent tile", crs)

    nodes.dataProvider().addAttributes(
        [
            QgsField("degree", QMetaType.Type.Int),
            QgsField("marker", QMetaType.Type.QString),
            QgsField("keypoint", QMetaType.Type.Bool),
        ]
    )
    nodes.updateFields()
    points = []
    features = []
    for node in graph["nodes"]:
        point = QgsPointXY(node["x"], node["y"])
        points.append(point)
        degree = node["degree"]
        kind = {1: "dead end", 2: "vertex"}.get(degree, "junction")
        border = node["border"]
        marker = f"border {kind}" if border else kind
        feature = QgsFeature(nodes.fields())
        feature.setGeometry(QgsGeometry.fromPointXY(point))
        feature.setAttributes([degree, marker, degree != 2 and not border])
        features.append(feature)
    nodes.dataProvider().addFeatures(features)
    nodes.setRenderer(
        QgsCategorizedSymbolRenderer(
            "marker",
            [
                _marker(kind, shape, size, hollow)
                for kind, (shape, size) in MARKERS.items()
                for hollow in (False, True)
            ],
        )
    )

    features = []
    for a, b in graph["edges"]:
        edge = QgsFeature()
        edge.setGeometry(QgsGeometry.fromPolylineXY([points[a], points[b]]))
        features.append(edge)
    edges.dataProvider().addFeatures(features)
    edges.renderer().setSymbol(
        QgsLineSymbol.createSimple(
            {
                "line_color": "#5cdef5",
                "line_width": "0.35",
            }
        )
    )

    outline = QgsFeature()
    outline.setGeometry(QgsGeometry.fromRect(QgsRectangle(*graph["extent"])))
    tile.dataProvider().addFeatures([outline])
    tile.renderer().setSymbol(
        QgsFillSymbol.createSimple(
            {
                "style": "no",
                "outline_style": "dash",
                "outline_color": "#ffffff",
                "outline_width": "0.48",
            }
        )
    )

    for layer in (nodes, edges, tile):
        layer.updateExtents()
    return nodes, edges, tile


def _marker(kind, shape, size, hollow):
    options = {"name": shape, "size": size, "outline_width": "0.23"}
    if hollow:
        options.update({"color": "255,211,92,0", "outline_color": "#ffd35c"})
    else:
        options.update({"color": "#ffd35c", "outline_color": "#172127"})
    name = f"border {kind}" if hollow else kind
    return QgsRendererCategory(name, QgsMarkerSymbol.createSimple(options), name)
