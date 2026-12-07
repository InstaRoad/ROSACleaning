"""The open zone project as the panel sees it: its GeoPackage, its layers,
and what the panel does to them around each review core call."""

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)

# Layer ids the packager writes into every zone project (``qgis_project``).
LABELS = "rosa_zone_labels"
RAW_LABELS = "rosa_zone_raw_labels"
FLAG_POINTS = "rosa_zone_flags_points"
FLAG_AREAS = "rosa_zone_flags_areas"
TILES = "rosa_zone_tiles"
S2_RGB = "rosa_zone_s2_rgb"
AERIAL = "rosa_zone_ngi_aerial"

# The two views of the flags table, one per geometry type.
FLAG_LAYERS = (FLAG_POINTS, FLAG_AREAS)

# Area layers whose selected feature is drawn as an outline. QGIS fills a
# selected polygon with the project's selection colour, which zone projects
# leave at opaque white, so the selected flag or tile would hide its imagery.
OUTLINED_SELECTION = (FLAG_AREAS, TILES)
SELECTION_OUTLINE = {"outline_color": "255,255,0,255", "outline_width": "0.8"}

# Shown on every item: the reference imagery, the raw labels under the
# labels, and the flags, proposals included.
ALWAYS_SHOWN = (AERIAL, RAW_LABELS, LABELS, *FLAG_LAYERS, TILES)


class HandEditsNotSaved(Exception):
    """QGIS could not save the annotator's open edits, so the panel wrote nothing."""

    def __init__(self, layer, errors):
        super().__init__(
            f"Your unsaved edits on {layer} could not be saved, so the decision was "
            "not written:\n" + "\n".join(errors)
        )


class Zone:
    """A zone project loaded in QGIS: one GeoPackage behind its vector layers."""

    def __init__(self, project: QgsProject, labels: QgsVectorLayer):
        self.project = project
        self.gpkg = _gpkg_of(labels)
        self.crs = labels.crs()

    @classmethod
    def of(cls, project: QgsProject) -> "Zone | None":
        """The zone in ``project``, or None when it is not a zone project."""
        labels = project.mapLayer(LABELS)
        if not isinstance(labels, QgsVectorLayer) or labels.providerType() != "ogr":
            return None
        return cls(project, labels)

    @property
    def name(self) -> str:
        return self.project.baseName()

    def vector_layers(self) -> list[QgsVectorLayer]:
        """Every layer of the project on the zone GeoPackage."""
        return [
            layer
            for layer in self.project.mapLayers().values()
            if isinstance(layer, QgsVectorLayer) and _gpkg_of(layer) == self.gpkg
        ]

    def save_hand_edits(self):
        """Save every open edit on the zone's layers, keeping them in edit
        mode, before the review core writes the GeoPackage. Otherwise QGIS
        would later save its edit buffer over what the core wrote, or the core
        would decide on rows the annotator has changed but not saved."""
        for layer in self.vector_layers():
            if (
                layer.isEditable()
                and layer.isModified()
                and not layer.commitChanges(stopEditing=False)
            ):
                raise HandEditsNotSaved(layer.name(), layer.commitErrors())

    def reload(self):
        """Read the zone's layers again after the review core wrote, so an
        accepted proposal shows as a road without reopening the project."""
        for layer in self.vector_layers():
            layer.reload()
            layer.triggerRepaint()

    def outline_selection(self):
        """Draw a selected area flag or tile as a yellow outline with no fill,
        so the panel's selection of the current item leaves its inside visible."""
        for layer_id in OUTLINED_SELECTION:
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                symbol = QgsFillSymbol.createSimple(
                    {"style": "no", **SELECTION_OUTLINE}
                )
                selection = layer.selectionProperties()
                selection.setSelectionSymbol(symbol)
                selection.setSelectionRenderingMode(
                    Qgis.SelectionRenderingMode.CustomSymbol
                )
                layer.triggerRepaint()

    def show(self, canvas, item: dict | None, show_s2: bool, zoom: bool = True):
        """Zoom ``canvas`` to the item's extent, select its feature, and turn
        on the layers an annotator needs to judge it. With ``zoom`` False the
        map stays where it is, for an item the annotator picked on it."""
        root = self.project.layerTreeRoot()
        for layer_id in ALWAYS_SHOWN:
            node = root.findLayer(layer_id)
            if node is not None:
                node.setItemVisibilityChecked(True)
        s2 = root.findLayer(S2_RGB)
        if s2 is not None:
            s2.setItemVisibilityChecked(show_s2)

        for layer_id in (*FLAG_LAYERS, TILES):
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                layer.removeSelection()
        if item is None:
            return
        selected = (TILES,) if item["kind"] == "tile" else FLAG_LAYERS
        for layer_id in selected:
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                # selectByIds takes any fid, so ask the layer whether it shows
                # it: each flags layer shows one geometry type of the table.
                request = QgsFeatureRequest(item["fid"]).setNoAttributes()
                layer.selectByIds([f.id() for f in layer.getFeatures(request)])
        if zoom:
            canvas.setExtent(self._on_canvas(canvas, QgsRectangle(*item["extent"])))
        canvas.refresh()

    def item_at(self, point: QgsPointXY, tolerance: float) -> tuple[str, int] | None:
        """The flag or tile under ``point``, in the zone's CRS, as ``("flag",
        fid)`` or ``("tile", fid)``: the nearest point flag within
        ``tolerance``, else the smallest area flag within it, else the tile
        that holds the point. A flag wins over the tile it lies in."""
        here = QgsGeometry.fromPointXY(point)
        near = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )

        def within(layer_id, distance):
            layer = self.project.mapLayer(layer_id)
            if not isinstance(layer, QgsVectorLayer):
                return []
            request = QgsFeatureRequest().setFilterRect(near).setNoAttributes()
            return [
                f
                for f in layer.getFeatures(request)
                if f.hasGeometry() and f.geometry().distance(here) <= distance
            ]

        if points := within(FLAG_POINTS, tolerance):
            best = min(points, key=lambda f: (f.geometry().distance(here), f.id()))
            return "flag", best.id()
        if areas := within(FLAG_AREAS, tolerance):
            return "flag", min(areas, key=lambda f: (f.geometry().area(), f.id())).id()
        if tiles := within(TILES, 0):
            return "tile", min(f.id() for f in tiles)
        return None

    def zoom(self, canvas, extent: QgsRectangle):
        """Zoom ``canvas`` to ``extent``, given in the zone's CRS."""
        canvas.setExtent(self._on_canvas(canvas, extent))
        canvas.refresh()

    def from_canvas(self, canvas, extent: QgsRectangle) -> QgsRectangle:
        """``extent``, in the canvas's CRS, in the zone's CRS."""
        source: QgsCoordinateReferenceSystem = canvas.mapSettings().destinationCrs()
        if source == self.crs:
            return extent
        return QgsCoordinateTransform(
            source, self.crs, self.project
        ).transformBoundingBox(extent)

    def _on_canvas(self, canvas, extent: QgsRectangle) -> QgsRectangle:
        """``extent``, in the zone's CRS, in the canvas's CRS."""
        target: QgsCoordinateReferenceSystem = canvas.mapSettings().destinationCrs()
        if target == self.crs:
            return extent
        return QgsCoordinateTransform(
            self.crs, target, self.project
        ).transformBoundingBox(extent)


def _gpkg_of(layer: QgsVectorLayer) -> str:
    """The file an OGR layer reads, without its ``|layername=`` options."""
    return layer.source().split("|")[0]
