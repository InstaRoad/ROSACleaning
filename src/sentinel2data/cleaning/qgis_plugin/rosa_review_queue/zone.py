"""The open zone project as the panel sees it: its GeoPackage, its layers,
and what the panel does to them around each review core call.

A zone folder holds one version of the zone per road label base, ``<zone>/<label_base>/``,
and the project's zone layers read one of them. The ``label_base`` file in the
zone folder names the one the annotator chose; switching road label base rewrites it
and points the layers at the other version, styles kept.
"""

import os
from contextlib import contextmanager
from dataclasses import dataclass

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsExpressionContextUtils,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayerTreeModel,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsVectorLayer,
)
from qgis.gui import QgsHighlight, QgsMapTool
from qgis.PyQt.QtGui import QColor

from .roads import is_null

# Layer ids the packager writes into every zone project (``qgis_project``).
LABELS = "rosa_zone_labels"
FINAL_PREVIEW = "rosa_zone_final_preview"
# Older packages used this id, which collides with QGIS's map renderer cache
# key for ``LABELS`` (``<layer_id>_preview``).
LEGACY_FINAL_PREVIEW = "rosa_zone_labels_preview"
RAW_LABELS = "rosa_zone_raw_labels"
REFERENCE = "rosa_zone_reference"
REFERENCE_ALL = "rosa_zone_reference_all"
# Each reference layer's id -> its layer in ``<zone>_reference.gpkg``, as the
# review service's ``copy_reference`` names it (``contract.REFERENCE_LAYERS``).
REFERENCE_LAYERS = {REFERENCE: "reference_roads", REFERENCE_ALL: "reference_roads_all"}
FLAG_POINTS = "rosa_zone_flags_points"
FLAG_AREAS = "rosa_zone_flags_areas"
TILES = "rosa_zone_tiles"
CHIPS = "rosa_zone_chips"
S2_RGB = "rosa_zone_s2_rgb"
# The allowed (status, reason) pairs of the labels layer.
REASONS = "rosa_zone_label_reasons"

# The two views of the flags table, one per geometry type.
FLAG_LAYERS = (FLAG_POINTS, FLAG_AREAS)

# The overlay groups controlled by the View section's Roads and Flags toggles,
# and all review-layer ids whose visibility is preserved across review views
# and restored when leaving a preview.
ROAD_OVERLAY_LAYERS = (LABELS, RAW_LABELS, REFERENCE)
FLAG_OVERLAY_LAYERS = FLAG_LAYERS
REVIEW_OVERLAY_LAYERS = (
    *FLAG_OVERLAY_LAYERS,
    *ROAD_OVERLAY_LAYERS,
    TILES,
    CHIPS,
)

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
REVIEW_THEMES = (
    "Sentinel-2 RGB",
    "NGI aerial",
    "Sentinel-2 false colour",
)
FINAL_PREVIEW_THEME = "Final preview"
# Labels in their Road categories style, for the category pass. Like Final
# preview it is a preview: leaving it restores the review overlays.
ROAD_CATEGORIES_THEME = "Road categories"
MAP_THEMES = (*REVIEW_THEMES, FINAL_PREVIEW_THEME, ROAD_CATEGORIES_THEME)

# The road sources a zone version's raw labels can come from, as the
# packager names the version folders (``contract.LABEL_BASES``).
LABEL_BASES = ("cdngi", "overture")
LABEL_BASE_FILE = "label_base"


@dataclass(frozen=True)
class FlagHit:
    """One visible flag found within the map right-click search radius."""

    fid: int
    type: str
    reviewed: bool
    is_proposal: bool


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
        self._fix_canvas = None
        self._fix_fids: list[int] = []
        self.active_preview: str | None = None
        self._preview_cleanup = None
        self._review_overlays: dict[str, bool] = {}
        self._init_review_overlays()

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
        switched = Zone(self.project, labels)
        switched._review_overlays = dict(self._review_overlays)
        switched.active_preview = self.active_preview
        switched._preview_cleanup = self._preview_cleanup
        self._preview_cleanup = None
        return switched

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

    def _init_review_overlays(self):
        """Capture initial review overlay visibility from the project tree.
        If the project was saved while Final preview was active, keep review
        overlays enabled so leaving the preview restores them."""
        has_visible_review = any(
            self.layer_visible(lid) for lid in REVIEW_OVERLAY_LAYERS
        )
        preview = self.final_preview_layer()
        if (
            preview is not None
            and self.layer_visible(preview.id())
            and not has_visible_review
        ):
            self.active_preview = FINAL_PREVIEW_THEME
            self._review_overlays = {lid: True for lid in REVIEW_OVERLAY_LAYERS}
        else:
            self.active_preview = None
            self._review_overlays = {
                lid: self.layer_visible(lid) for lid in REVIEW_OVERLAY_LAYERS
            }

    def _layer_node(self, layer_id: str):
        root = self.project.layerTreeRoot()
        assert root is not None
        return root.findLayer(layer_id)

    def layer_visible(self, layer_id: str) -> bool:
        """Whether ``layer_id`` is currently visible in the project layer tree."""
        node = self._layer_node(layer_id)
        return bool(node is not None and node.isVisible())

    def _set_layer_visible(self, layer_id: str, visible: bool):
        node = self._layer_node(layer_id)
        if node is not None:
            node.setItemVisibilityChecked(visible)

    def review_roads_on(self) -> bool:
        """Whether the Roads overlay is enabled in the stored review state."""
        return any(self._review_overlays.get(lid, False) for lid in ROAD_OVERLAY_LAYERS)

    def review_flags_on(self) -> bool:
        """Whether the Flags overlay is enabled in the stored review state."""
        return any(self._review_overlays.get(lid, False) for lid in FLAG_OVERLAY_LAYERS)

    def set_roads_visible(self, visible: bool):
        """Show or hide the Roads overlay (Labels, Raw labels, Reference roads,
        and the cyan fix highlight) without changing imagery, Flags, or Chips."""
        for lid in ROAD_OVERLAY_LAYERS:
            self._review_overlays[lid] = visible
        if self.active_preview is None:
            for lid in ROAD_OVERLAY_LAYERS:
                self._set_layer_visible(lid, visible)
            self._sync_fix_highlights()

    def set_flags_visible(self, visible: bool):
        """Show or hide the Flags overlay (flag points and areas) without
        changing imagery, Roads, or Chips."""
        for lid in FLAG_OVERLAY_LAYERS:
            self._review_overlays[lid] = visible
        if self.active_preview is None:
            for lid in FLAG_OVERLAY_LAYERS:
                self._set_layer_visible(lid, visible)

    def sync_review_overlays_from_tree(self):
        """Record manual layer-tree visibility changes while in a review view
        and keep the cyan fix highlight in step with Labels."""
        if self.active_preview is None:
            for lid in REVIEW_OVERLAY_LAYERS:
                self._review_overlays[lid] = self.layer_visible(lid)
        self._sync_fix_highlights()

    def _fix_highlights_visible(self) -> bool:
        return self.active_preview is None and self.layer_visible(LABELS)

    def highlight_fix(self, canvas, fids):
        """Draw labels rows ``fids``, the rows the current flag's fix changes,
        over ``canvas``, replacing the last ones drawn. Hides the highlight
        while Roads are hidden or a preview is active, and restores it when
        Roads return in a review view."""
        self._fix_canvas = canvas
        self._fix_fids = list(fids)
        self._sync_fix_highlights()

    def _sync_fix_highlights(self):
        self._remove_highlight_items()
        if (
            not self._fix_highlights_visible()
            or self._fix_canvas is None
            or not self._fix_fids
        ):
            return
        labels = self.project.mapLayer(LABELS)
        if not isinstance(labels, QgsVectorLayer):
            return
        for feature in labels.getFeatures(
            QgsFeatureRequest().setFilterFids(self._fix_fids)
        ):
            highlight = QgsHighlight(self._fix_canvas, feature.geometry(), labels)
            highlight.setColor(FIX_HIGHLIGHT)
            highlight.setWidth(0)
            highlight.setBuffer(FIX_HIGHLIGHT_WIDTH_MM)
            highlight.show()
            self._highlights.append(highlight)
            self.highlighted.append(feature.id())

    def _remove_highlight_items(self):
        for highlight in self._highlights:
            highlight.hide()
            scene = highlight.scene()
            if scene is not None:
                scene.removeItem(highlight)
        self._highlights.clear()
        self.highlighted.clear()

    def final_preview_layer(self) -> QgsVectorLayer | None:
        """The Final preview layer, whether packaged with its current id or
        the legacy ``rosa_zone_labels_preview`` id."""
        for layer_id in (FINAL_PREVIEW, LEGACY_FINAL_PREVIEW):
            layer = self.project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer):
                return layer
        return None

    def _clear_preview_cache(self, canvas, preview: QgsVectorLayer | None = None):
        """Drop any cached image for Final preview on ``canvas``. Legacy
        projects gave it ``rosa_zone_labels_preview``, which collides with
        QGIS's preview cache key for ``rosa_zone_labels`` so repainting Final
        preview alone cannot evict it."""
        if canvas is None:
            return
        cache = canvas.cache()
        if cache is None:
            return
        if preview is None:
            preview = self.final_preview_layer()
        if preview is None:
            return
        cache.clearCacheImage(preview.id())
        cache.clearCacheImage(f"{preview.id()}_preview")

    def refresh_final_preview(self, canvas=None):
        """Reload Final preview from saved disk state and redraw it without
        moving the map or touching open edit buffers."""
        preview = self.final_preview_layer()
        if preview is None:
            return
        preview.reload()
        preview.updateExtents()
        self._clear_preview_cache(canvas, preview)
        preview.triggerRepaint()
        if canvas is not None:
            canvas.refresh()

    def clear_highlights(self):
        self._remove_highlight_items()
        self._fix_fids = []
        self._fix_canvas = None

    def _capture_review_overlays(self):
        if self.active_preview is None:
            for lid in REVIEW_OVERLAY_LAYERS:
                self._review_overlays[lid] = self.layer_visible(lid)

    def _restore_review_overlays(self):
        for lid, visible in self._review_overlays.items():
            self._set_layer_visible(lid, visible)

    def _apply_map_theme(self, name: str, canvas=None) -> bool:
        """Apply saved map theme ``name`` while leaving any layer outside the
        project's saved themes untouched."""
        themes = self.project.mapThemeCollection()
        if not themes.hasMapTheme(name):
            return False
        if name == FINAL_PREVIEW_THEME:
            self._clear_preview_cache(canvas)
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
        if name == FINAL_PREVIEW_THEME:
            self.refresh_final_preview(canvas)
        return True

    def enter_preview(self, name: str, activate, cleanup=None) -> bool:
        """Enter preview ``name`` by calling ``activate()``, which returns
        whether activation succeeded, and register ``cleanup()`` to run when
        the annotator leaves it: for a review view, another preview, or another
        project. Re-entering the same preview replaces its cleanup. Captures the current review overlay state
        before leaving a review view so returning to a review view restores it.
        If ``activate()`` returns False, leaves the current view and stored
        review state untouched."""
        self._capture_review_overlays()
        if not activate():
            return False
        if (
            self.active_preview is not None
            and self.active_preview != name
            and self._preview_cleanup is not None
        ):
            self._preview_cleanup()
        self.active_preview = name
        self._preview_cleanup = cleanup
        self._sync_fix_highlights()
        return True

    def leave_preview(self):
        """Run any active preview's cleanup callback and clear preview state."""
        cleanup = self._preview_cleanup
        self._preview_cleanup = None
        self.active_preview = None
        if cleanup is not None:
            cleanup()

    def _default_labels_style(self):
        labels = self.project.mapLayer(LABELS)
        if isinstance(labels, QgsVectorLayer):
            labels.styleManager().setCurrentStyle("default")
            labels.triggerRepaint()

    def apply_theme(self, name: str, canvas=None) -> bool:
        """Show map theme ``name``. Review views preserve stored review overlay
        visibility (Roads, Flags, Chips, Tiles); Final preview controls its own
        layers while active and leaving it restores the stored review settings.
        User-added layers outside the saved themes keep their visibility. False
        when the project has no such theme: one written before the themes were."""
        if name == FINAL_PREVIEW_THEME:
            return self.enter_preview(
                FINAL_PREVIEW_THEME,
                lambda: self._apply_map_theme(FINAL_PREVIEW_THEME, canvas),
            )
        if name == ROAD_CATEGORIES_THEME:
            # The theme gives Labels its Road categories style; leaving puts
            # the status style back whichever view comes next.
            return self.enter_preview(
                ROAD_CATEGORIES_THEME,
                lambda: self._apply_map_theme(ROAD_CATEGORIES_THEME, canvas),
                cleanup=self._default_labels_style,
            )
        if name in REVIEW_THEMES:
            themes = self.project.mapThemeCollection()
            if themes is None or not themes.hasMapTheme(name):
                return False
            self._capture_review_overlays()
            if self.active_preview is not None:
                self.leave_preview()
            self._apply_map_theme(name)
            self._restore_review_overlays()
            self._sync_fix_highlights()
            return True
        return self._apply_map_theme(name)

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
        self.select_flags([] if item is None else [item["fid"]])
        if roads is not None:
            labels = self.project.mapLayer(LABELS)
            if isinstance(labels, QgsVectorLayer):
                labels.selectByIds(list(roads))
        if item is None:
            return
        if zoom:
            canvas.setExtent(self._on_canvas(canvas, QgsRectangle(*item["extent"])))
        canvas.refresh()

    def select_flags(self, fids: list[int]):
        """Select exactly the flags ``fids`` on the flags layers."""
        for layer in self.flag_layers():
            # selectByIds takes any fid, so ask the layer whether it shows
            # it: each flags layer shows one geometry type of the table.
            request = QgsFeatureRequest().setFilterFids(fids).setNoAttributes()
            layer.selectByIds([f.id() for f in layer.getFeatures(request)])

    def flag_layers(self) -> list[QgsVectorLayer]:
        """The project's Flags layers, points and areas."""
        layers = [self.project.mapLayer(layer_id) for layer_id in FLAG_LAYERS]
        return [layer for layer in layers if isinstance(layer, QgsVectorLayer)]

    def flags_layer(self, item: dict | None) -> QgsVectorLayer | None:
        """The flags layer that shows the flag ``item``, or the point flags
        layer when there is no flag. None when the project has lost it."""
        points, areas = (self.project.mapLayer(lid) for lid in FLAG_LAYERS)
        layer = points
        if item is not None and isinstance(areas, QgsVectorLayer):
            request = QgsFeatureRequest(item["fid"]).setNoAttributes()
            if any(True for _ in areas.getFeatures(request)):
                layer = areas
        return layer if isinstance(layer, QgsVectorLayer) else None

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

    def flags_at(self, canvas, point: QgsPointXY, tolerance: float) -> list[FlagHit]:
        """Every flag drawn on ``canvas`` within ``tolerance`` of ``point``, in
        the zone's CRS, one per fid, ranked for the right-click menu: point
        flags by distance, then areas containing the point from smallest to
        largest, then other nearby flags by distance. Ties go by fid. The
        Flags list's filters play no part."""
        here = QgsGeometry.fromPointXY(point)
        near = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )
        request = QgsFeatureRequest().setFilterRect(near)
        ranked: dict[int, tuple[tuple[int, float, int], FlagHit]] = {}
        for layer_id in FLAG_LAYERS:
            layer = self.project.mapLayer(layer_id)
            if not isinstance(layer, QgsVectorLayer) or not self.on_map(canvas, layer):
                continue
            with _drawn_on(canvas, layer) as drawn:
                for feature in layer.getFeatures(request):
                    if not feature.hasGeometry() or not drawn(feature):
                        continue
                    geometry = feature.geometry()
                    distance = geometry.distance(here)
                    if not 0 <= distance <= tolerance:
                        continue
                    fid = feature.id()
                    if geometry.type() == Qgis.GeometryType.Point:
                        rank = (0, distance, fid)
                    elif geometry.type() == Qgis.GeometryType.Polygon and distance == 0:
                        rank = (1, geometry.area(), fid)
                    else:
                        rank = (2, distance, fid)
                    if fid not in ranked or rank < ranked[fid][0]:
                        ranked[fid] = (rank, _flag_hit(feature))
        return [hit for _, hit in sorted(ranked.values(), key=lambda pair: pair[0])]

    def chip_at(self, canvas, point: QgsPointXY) -> tuple[int, str] | None:
        """The fid and name of the chip containing ``point``, in the zone's
        CRS, or None when there is none or the Chips layer is not drawn on
        ``canvas``."""
        layer = self.project.mapLayer(CHIPS)
        if not isinstance(layer, QgsVectorLayer) or not self.on_map(canvas, layer):
            return None
        here = QgsGeometry.fromPointXY(point)
        request = QgsFeatureRequest().setFilterRect(here.boundingBox())
        for feature in layer.getFeatures(request):
            if feature.hasGeometry() and feature.geometry().contains(here):
                return feature.id(), feature["chip"]
        return None

    def on_map(self, canvas, layer: QgsVectorLayer) -> bool:
        """Whether ``layer`` is drawn on ``canvas``: ticked in the Layers panel
        with its groups, and inside its scale range."""
        node = self.project.layerTreeRoot().findLayer(layer.id())
        return (
            node is not None
            and node.isVisible()
            and layer.isInScaleRange(canvas.scale())
        )

    def reference_at(
        self, point: QgsPointXY, tolerance: float
    ) -> tuple[str, int] | None:
        """The layer id and fid of the reference road nearest ``point``, in
        the zone's CRS, within ``tolerance``, on the first shown layer of
        ``REFERENCE_LAYERS`` that has one. None when no shown reference road
        lies within it."""
        here = QgsGeometry.fromPointXY(point)
        near = QgsRectangle(
            point.x() - tolerance,
            point.y() - tolerance,
            point.x() + tolerance,
            point.y() + tolerance,
        )
        request = QgsFeatureRequest().setFilterRect(near).setNoAttributes()
        for layer_id in REFERENCE_LAYERS:
            layer = self.project.mapLayer(layer_id)
            if not isinstance(layer, QgsVectorLayer) or not self.layer_visible(
                layer_id
            ):
                continue
            hits = [
                f
                for f in layer.getFeatures(request)
                if f.hasGeometry() and f.geometry().distance(here) <= tolerance
            ]
            if hits:
                nearest = min(hits, key=lambda f: (f.geometry().distance(here), f.id()))
                return layer_id, nearest.id()
        return None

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


@contextmanager
def _drawn_on(canvas, layer: QgsVectorLayer):
    """Yield a test of whether ``layer``'s renderer draws a feature on
    ``canvas``. A flag whose category is unticked, or whose type has none, is
    not drawn."""
    renderer = layer.renderer().clone()
    context = QgsRenderContext.fromMapSettings(canvas.mapSettings())
    context.expressionContext().appendScope(QgsExpressionContextUtils.layerScope(layer))
    renderer.startRender(context, layer.fields())

    def drawn(feature) -> bool:
        context.expressionContext().setFeature(feature)
        return renderer.willRenderFeature(feature, context)

    try:
        yield drawn
    finally:
        renderer.stopRender(context)


def _flag_hit(feature) -> FlagHit:
    flag_type, reviewed, proposal_fid = (
        feature[name] for name in ("type", "reviewed", "proposal_fid")
    )
    return FlagHit(
        fid=feature.id(),
        type=str(flag_type) if flag_type else "",
        reviewed=bool(reviewed),
        is_proposal=not is_null(proposal_fid),
    )
