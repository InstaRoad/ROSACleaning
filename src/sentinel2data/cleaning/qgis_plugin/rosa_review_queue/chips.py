"""Chips: every kept tile cut into 16 chips, an overlay for checking a tile
one piece at a time, with a see-through mask over the chips marked done.

The overlay is independent of the review: its own GeoPackage beside the
zone's, ``<zone>_chips.gpkg``, written straight from QGIS and never through
the review service. Marking a chip touches no tile, flag, label or queue
position, and the zone GeoPackage never holds a chip.
"""

from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsRasterLayer,
    QgsRectangle,
    QgsRendererCategory,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtGui import QColor

# A tile is cut into COLUMNS chips across and ROWS down, numbered from the
# north-west corner, row by row: on a 1280 m tile, 16 chips 320 m square.
COLUMNS, ROWS = 4, 4
TABLE = "chips"
NAME = "Chips"

# Every chip has a thin dashed white outline; a chip done gets a green wash.
OUTLINE = {"outline_color": "255,255,255,200", "outline_width": "0.3"}
DONE_FILL = "46,160,67,90"
# The current chip, as the zone outlines a selected tile.
SELECTED = {"style": "no", "outline_color": "255,255,0,255", "outline_width": "0.8"}


class ChipsError(Exception):
    """QGIS could not write or open the chips file."""


def path_for(gpkg: str) -> Path:
    """The chips GeoPackage beside zone GeoPackage ``gpkg``."""
    zone = Path(gpkg)
    return zone.with_name(f"{zone.stem}_chips.gpkg")


def boxes(tile: QgsRectangle) -> list[QgsRectangle]:
    """The chips of ``tile``, from the north-west corner, row by row."""
    width, height = tile.width() / COLUMNS, tile.height() / ROWS
    return [
        QgsRectangle(
            tile.xMinimum() + c * width,
            tile.yMaximum() - (r + 1) * height,
            tile.xMinimum() + (c + 1) * width,
            tile.yMaximum() - r * height,
        )
        for r in range(ROWS)
        for c in range(COLUMNS)
    ]


class Chips:
    """The chips layer of one zone, with the chips held in sweep order:
    tiles by row then column, as the review queue orders them, and each
    tile's chips by number."""

    def __init__(self, layer: QgsVectorLayer):
        self.layer = layer
        self._chips = {}  # fid -> (tile_id, chip, done, extent)
        rows = []
        for f in layer.getFeatures():
            self._chips[f.id()] = [
                f["tile_id"],
                f["chip"],
                bool(f["done"]),
                f.geometry().boundingBox(),
            ]
            rows.append((f["seq"], f.id()))
        self.order = [fid for _, fid in sorted(rows)]

    @classmethod
    def open(
        cls, project, gpkg: str, tiles: QgsVectorLayer, create: bool = True
    ) -> "Chips | None":
        """The zone's chips, adding the layer to ``project`` when it is not
        there yet. A missing chips file is written from the kept ``tiles``,
        or with ``create`` False, None is returned. Each version has its own
        chips, and a road label base switch points the layer at the other version's
        file: when that file is not written yet, the layer is removed."""
        path = path_for(gpkg)
        layer = next(
            (
                layer
                for layer in project.mapLayers().values()
                if isinstance(layer, QgsVectorLayer)
                and Path(layer.source().split("|")[0]) == path
            ),
            None,
        )
        if layer is not None and not path.exists():
            project.removeMapLayer(layer.id())
            layer = None
        if layer is None:
            if not path.exists():
                if not create:
                    return None
                _write(path, tiles)
            layer = QgsVectorLayer(f"{path}|layername={TABLE}", NAME, "ogr")
            if not layer.isValid():
                raise ChipsError(f"QGIS can't open the chips in {path.name}.")
            style(layer)
            _add_above_imagery(project, layer)
        return cls(layer)

    def __contains__(self, fid) -> bool:
        return fid in self._chips

    def at(self, point: QgsPointXY) -> int | None:
        """The chip holding ``point``, in the layer's CRS."""
        here = QgsGeometry.fromPointXY(point)
        request = QgsFeatureRequest().setFilterRect(
            QgsRectangle(point.x(), point.y(), point.x(), point.y())
        )
        return next(
            (
                f.id()
                for f in self.layer.getFeatures(request.setNoAttributes())
                if f.geometry().intersects(here)
            ),
            None,
        )

    def first_not_done(self) -> int | None:
        return next((f for f in self.order if not self._chips[f][2]), None)

    def step(self, fid: int, by: int) -> int | None:
        """The chip ``by`` places after ``fid`` in sweep order, or None."""
        at = self.order.index(fid) + by
        return self.order[at] if 0 <= at < len(self.order) else None

    def extent(self, fid: int) -> QgsRectangle:
        return self._chips[fid][3]

    def is_done(self, fid: int) -> bool:
        return self._chips[fid][2]

    def name(self, fid: int) -> str:
        tile_id, chip, _, _ = self._chips[fid]
        return f"chip {chip} of {COLUMNS * ROWS} in tile {tile_id}"

    def counts(self) -> tuple[int, int]:
        """Chips done, and chips in the zone."""
        return sum(c[2] for c in self._chips.values()), len(self._chips)

    def mark(self, fid: int, done: bool, annotator: str):
        """Mark chip ``fid`` done or not, written to the chips file at once."""
        fields = self.layer.fields()
        values = {
            fields.indexOf("done"): int(done),
            fields.indexOf("annotator"): annotator or None,
        }
        if not self.layer.dataProvider().changeAttributeValues({fid: values}):
            raise ChipsError(f"QGIS can't write chip {fid} to {self.layer.source()}.")
        self._chips[fid][2] = done
        self.layer.reload()
        self.layer.triggerRepaint()

    def select(self, fid: int | None):
        self.layer.selectByIds([] if fid is None else [fid])


def style(layer: QgsVectorLayer):
    """Outline every chip with its number, wash the chips done in green, and
    outline the selected chip in yellow."""
    outline = {"outline_style": "dash", **OUTLINE}
    layer.setRenderer(
        QgsCategorizedSymbolRenderer(
            "done",
            [
                QgsRendererCategory(
                    1,
                    QgsFillSymbol.createSimple({"color": DONE_FILL, **outline}),
                    "done",
                ),
                QgsRendererCategory(
                    0,
                    QgsFillSymbol.createSimple({"style": "no", **outline}),
                    "not done",
                ),
            ],
        )
    )
    text = QgsTextFormat()
    text.setSize(9)
    text.setColor(QColor(255, 255, 255))
    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setColor(QColor(0, 0, 0))
    text.setBuffer(halo)
    labels = QgsPalLayerSettings()
    labels.fieldName = "chip"
    labels.placement = Qgis.LabelPlacement.OverPoint
    labels.setFormat(text)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(labels))
    layer.setLabelsEnabled(True)
    selection = layer.selectionProperties()
    selection.setSelectionSymbol(QgsFillSymbol.createSimple(SELECTED))
    selection.setSelectionRenderingMode(Qgis.SelectionRenderingMode.CustomSymbol)


def _write(path: Path, tiles: QgsVectorLayer):
    """Write the chips of every kept tile to a new GeoPackage at ``path``."""
    fields = QgsFields()
    for name, kind in (
        ("seq", QMetaType.Type.Int),
        ("tile_fid", QMetaType.Type.Int),
        ("tile_id", QMetaType.Type.QString),
        ("chip", QMetaType.Type.Int),
        ("done", QMetaType.Type.Int),
        ("annotator", QMetaType.Type.QString),
    ):
        fields.append(QgsField(name, kind))
    memory = QgsVectorLayer("Polygon", TABLE, "memory")
    memory.setCrs(tiles.crs())
    memory.dataProvider().addAttributes(fields.toList())
    memory.updateFields()
    kept = sorted(
        (f for f in tiles.getFeatures() if f["status"] == "kept"),
        key=lambda f: (f["row"], f["col"], f.id()),
    )
    chips = []
    for tile in kept:
        for n, box in enumerate(boxes(tile.geometry().boundingBox()), start=1):
            chip = QgsFeature(memory.fields())
            chip.setGeometry(QgsGeometry.fromRect(box))
            chip.setAttributes([len(chips) + 1, tile.id(), tile["tile_id"], n, 0, None])
            chips.append(chip)
    memory.dataProvider().addFeatures(chips)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = TABLE
    result = QgsVectorFileWriter.writeAsVectorFormatV3(
        memory, str(path), tiles.transformContext(), options
    )
    if not path.exists():
        raise ChipsError(f"QGIS can't write the chips to {path.name}: {result[1]}")


def _add_above_imagery(project, layer: QgsVectorLayer):
    """Add ``layer`` to ``project`` just above its top imagery layer, so the
    chips lie over the imagery and under the labels and flags."""
    project.addMapLayer(layer, False)
    root = project.layerTreeRoot()
    imagery = next(
        (n for n in root.findLayers() if isinstance(n.layer(), QgsRasterLayer)),
        None,
    )
    if imagery is None:
        root.insertLayer(0, layer)
        return
    group = imagery.parent()
    group.insertLayer(group.children().index(imagery), layer)
