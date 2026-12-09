"""The open zone project as the panel sees it: its GeoPackage, its layers,
and what the panel does to them around each review core call.

A zone folder holds one version of the zone per road label base, ``<zone>/<label_base>/``,
and the project's zone layers read one of them. The ``label_base`` file in the
zone folder names the one the annotator chose; switching road label base rewrites it
and points the layers at the other version, styles kept.
"""

import os

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayerTreeModel,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsHighlight, QgsMapTool
from qgis.PyQt.QtGui import QColor

# Layer ids the packager writes into every zone project (``qgis_project``).
LABELS = "rosa_zone_labels"
RAW_LABELS = "rosa_zone_raw_labels"
REFERENCE = "rosa_zone_reference"
FLAG_POINTS = "rosa_zone_flags_points"
FLAG_AREAS = "rosa_zone_flags_areas"
TILES = "rosa_zone_tiles"
CHIPS = "rosa_zone_chips"
S2_RGB = "rosa_zone_s2_rgb"
# The allowed (status, reason) pairs of the labels layer.
REASONS = "rosa_zone_label_reasons"

# The two views of the flags table, one per geometry type.
FLAG_LAYERS = (FLAG_POINTS, FLAG_AREAS)

# The layers each kind of fid search selects in.
FOUND_LAYERS = {"label": (LABELS,), "raw": (RAW_LABELS,), "flag": FLAG_LAYERS}

# Area layers whose selected feature is drawn as an outline. QGIS fills a
# selected polygon with the project's selection colour, which zone projects
# leave at opaque white, so the selected flag or chip would hide its imagery.
OUTLINED_SELECTION = (FLAG_AREAS, CHIPS)
SELECTION_OUTLINE = {"outline_color": "255,255,0,255", "outline_width": "0.8"}

# The label rows a flag's fix changes are drawn over the map in this colour,
# apart from the selection, which the road tools use.
FIX_HIGHLIGHT = QColor(0, 200, 255)
FIX_HIGHLIGHT_WIDTH_MM = 1.2

# The map themes the packager writes into every zone project, in the order
# of the panel's view keys 1 to 4.
MAP_THEMES = (
    "Sentinel-2 RGB",
    "NGI aerial",
    "Sentinel-2 false colour",
    "Final preview",
)

# The road sources a zone version's raw labels can come from, as the
# packager names the version folders (``contract.LABEL_BASES``).
LABEL_BASES = ("cdngi", "overture")
LABEL_BASE_FILE = "label_base"


class HandEditsNotSaved(Exception):
    """QGIS could not save the annotator's open edits, so the panel wrote nothing."""

    def __init__(self, layer, errors):
        super().__init__(
            f"Your unsaved edits on {layer} could not be saved, so the action was "
            "not written:\n" + "\n".join(errors)
        )


class Zone:
    """A zone project loaded in QGIS: one GeoPackage behind its vector layers."""

    def __init__(self, project: QgsProject, labels: QgsVectorLayer):
        self.project = project
        self.gpkg = _gpkg_of(labels)
        version_dir = os.path.dirname(self.gpkg)
        # None for a package from before the road label base choice, which has one.
        self.label_base = (
            os.path.basename(version_dir)
            if os.path.basename(version_dir) in LABEL_BASES
            else None
        )
        self.root = os.path.dirname(version_dir) if self.label_base else version_dir
        self.crs = labels.crs()
        self._highlights: list[QgsHighlight] = []
        # The labels fids drawn as the current flag's fix.
        self.highlighted: list[int] = []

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

    def reasons(self, status: str) -> list[str]:
        """The reasons a labels row of ``status`` may have, in the package's
        order. Empty when the project has no reasons table."""
        layer = self.project.mapLayer(REASONS)
        if not isinstance(layer, QgsVectorLayer):
            return []
        return [str(f["reason"]) for f in layer.getFeatures() if f["status"] == status]

    def chosen_label_base(self) -> str | None:
        """The road label base the zone folder's ``label_base`` file names, None when it
        has none or names no road label base."""
        try:
            with open(os.path.join(self.root, LABEL_BASE_FILE)) as f:
                chosen = f.read().strip()
        except OSError:
            return None
        return chosen if chosen in LABEL_BASES else None

    def switch_label_base(self, label_base: str) -> "Zone":
        """Make ``label_base`` the zone's road label base and return the zone on it: save
        and close every open edit, write the ``label_base`` file, and point every
        layer that reads the current version at the same file in the other,
        keeping its style, value lists and id. Marks the project changed, so
        QGIS offers to save it on the new version."""
        assert label_base in LABEL_BASES and self.label_base is not None, label_base
        if label_base != self.label_base:
            self.save_hand_edits()
            for layer in self.vector_layers():
                if layer.isEditable() and not layer.commitChanges(stopEditing=True):
                    raise HandEditsNotSaved(layer.name(), layer.commitErrors())
        with open(os.path.join(self.root, LABEL_BASE_FILE), "w") as f:
            f.write(label_base + "\n")
        if label_base == self.label_base:
            return self
        old_dir = os.path.join(self.root, self.label_base)
        new_dir = os.path.join(self.root, label_base)
        for layer in self.project.mapLayers().values():
            path, sep, options = layer.source().partition("|")
            if os.path.dirname(path) != old_dir:
                continue
            source = os.path.join(new_dir, os.path.basename(path)) + sep + options
            layer.setDataSource(source, layer.name(), layer.providerType(), False)
        self.project.setDirty(True)
        self.clear_highlights()
        labels = self.project.mapLayer(LABELS)
        assert isinstance(labels, QgsVectorLayer)
        return Zone(self.project, labels)

    def follow_label_base_file(self) -> "Zone":
        """The zone on the road label base its ``label_base`` file names. A project saved
        before the last switch opens on the other version; this points it at
        the chosen one."""
        chosen = self.chosen_label_base()
        if self.label_base is None or chosen is None or chosen == self.label_base:
            return self
        return self.switch_label_base(chosen)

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
        would act on rows the annotator has changed but not saved."""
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
        """Draw a selected area flag or chip as a yellow outline with no fill,
        so the panel's selection leaves its inside visible."""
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

    def highlight_fix(self, canvas, fids):
        """Draw labels rows ``fids``, the rows the current flag's fix changes,
        over ``canvas``, replacing the last ones drawn."""
        self.clear_highlights()
        labels = self.project.mapLayer(LABELS)
        if not isinstance(labels, QgsVectorLayer) or not fids:
            return
        for feature in labels.getFeatures(QgsFeatureRequest().setFilterFids(fids)):
            highlight = QgsHighlight(canvas, feature.geometry(), labels)
            highlight.setColor(FIX_HIGHLIGHT)
            highlight.setWidth(0)
            highlight.setBuffer(FIX_HIGHLIGHT_WIDTH_MM)
            highlight.show()
            self._highlights.append(highlight)
            self.highlighted.append(feature.id())

    def clear_highlights(self):
        for highlight in self._highlights:
            highlight.hide()
            scene = highlight.scene()
            if scene is not None:
                scene.removeItem(highlight)
        self._highlights.clear()
        self.highlighted.clear()

    def apply_theme(self, name: str) -> bool:
        """Show the layers map theme ``name`` shows. A layer no theme names,
        one added after packaging, keeps its visibility. False when the project
        has no such theme: one written before the themes were."""
        themes = self.project.mapThemeCollection()
        if not themes.hasMapTheme(name):
            return False
        root = self.project.layerTreeRoot()
        known = {
            i
            for theme in themes.mapThemes()
            for i in themes.mapThemeVisibleLayerIds(theme)
        }
        others = {
            n: n.itemVisibilityChecked()
            for n in root.findLayers()
            if n.layerId() not in known
        }
        themes.applyTheme(name, root, QgsLayerTreeModel(root))
        for node, checked in others.items():
            node.setItemVisibilityChecked(checked)
        return True

    def show(
        self,
        canvas,
        item: dict | None,
        zoom: bool = True,
        roads: list[int] | None = None,
    ):
        """Zoom ``canvas`` to the flag's extent and select its feature,
        leaving which layers show to the annotator. When ``roads`` is given,
        select those fids in Labels so the attribute table and road tools
        point at them. With ``zoom`` False the map stays where it is."""
        for layer_id in FLAG_LAYERS:
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                layer.removeSelection()
        if roads is not None:
            labels = self.project.mapLayer(LABELS)
            if isinstance(labels, QgsVectorLayer):
                labels.selectByIds(list(roads))
        if item is None:
            return
        for layer_id in FLAG_LAYERS:
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                # selectByIds takes any fid, so ask the layer whether it shows
                # it: each flags layer shows one geometry type of the table.
                request = QgsFeatureRequest(item["fid"]).setNoAttributes()
                layer.selectByIds([f.id() for f in layer.getFeatures(request)])
        if zoom:
            canvas.setExtent(self._on_canvas(canvas, QgsRectangle(*item["extent"])))
        canvas.refresh()

    def show_chip(self, canvas, chip: dict | None, zoom: bool = True):
        """Outline ``chip`` in yellow on the Chips layer, and zoom ``canvas``
        to it with a small margin unless ``zoom`` is False."""
        layer = self.project.mapLayer(CHIPS)
        if isinstance(layer, QgsVectorLayer):
            if chip is None:
                layer.removeSelection()
            else:
                layer.selectByIds([chip["fid"]])
        if zoom and chip is not None:
            extent = QgsRectangle(*chip["extent"])
            margin = 0.05 * max(extent.width(), extent.height())
            canvas.setExtent(self._on_canvas(canvas, extent.buffered(margin)))
        canvas.refresh()

    def identify_radius(self, canvas, point: QgsPointXY) -> tuple[QgsPointXY, float]:
        """Return the click and QGIS Identify radius in the zone's CRS."""
        tolerance = QgsMapTool.searchRadiusMU(canvas)
        settings = canvas.mapSettings()
        canvas_crs = settings.destinationCrs()
        if canvas_crs == self.crs:
            return point, tolerance
        transform = QgsCoordinateTransform(canvas_crs, self.crs, self.project)
        bounds = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )
        bounds = transform.transformBoundingBox(bounds)
        return transform.transform(point), max(bounds.width(), bounds.height()) / 2

    def flag_at(self, point: QgsPointXY, tolerance: float) -> int | None:
        """The fid of the nearest flag within the radius in the zone's CRS.
        Equally near flags are ordered by fid."""
        here = QgsGeometry.fromPointXY(point)
        near = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )
        request = QgsFeatureRequest().setFilterRect(near).setNoAttributes()
        hits = []
        for layer_id in FLAG_LAYERS:
            layer = self.project.mapLayer(layer_id)
            if not isinstance(layer, QgsVectorLayer):
                continue
            for feature in layer.getFeatures(request):
                if feature.hasGeometry():
                    distance = feature.geometry().distance(here)
                    if 0 <= distance <= tolerance:
                        hits.append((distance, feature.id()))
        return min(hits)[1] if hits else None

    def reference_at(self, point: QgsPointXY, tolerance: float) -> int | None:
        """The fid of the reference road nearest ``point``, in the zone's CRS,
        within ``tolerance``. None when no reference road lies within it."""
        layer = self.project.mapLayer(REFERENCE)
        if not isinstance(layer, QgsVectorLayer):
            return None
        here = QgsGeometry.fromPointXY(point)
        near = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )
        request = QgsFeatureRequest().setFilterRect(near).setNoAttributes()
        hits = [
            f
            for f in layer.getFeatures(request)
            if f.hasGeometry() and f.geometry().distance(here) <= tolerance
        ]
        if not hits:
            return None
        return min(hits, key=lambda f: (f.geometry().distance(here), f.id())).id()

    def zoom(self, canvas, extent: QgsRectangle):
        """Zoom ``canvas`` to ``extent``, given in the zone's CRS."""
        canvas.setExtent(self._on_canvas(canvas, extent))
        canvas.refresh()

    def show_found(self, canvas, kind: str, feature: int, extent: list[float]):
        """Select the feature fid search found, of ``kind`` (``label``,
        ``raw`` or ``flag``) and fid ``feature`` in its layer, and zoom
        ``canvas`` to ``extent``. The other layers' selections stay."""
        for layer_id in FOUND_LAYERS[kind]:
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                request = QgsFeatureRequest(feature).setNoAttributes()
                layer.selectByIds([f.id() for f in layer.getFeatures(request)])
        canvas.setExtent(self._on_canvas(canvas, QgsRectangle(*extent)))
        canvas.refresh()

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
