"""Drive the review queue plugin's zone layer and client in headless QGIS, on
a zone project after ``detect``, and print what happened as JSON.

Run with the Python of a QGIS install (not the repo venv):

    QT_QPA_PLATFORM=offscreen PYTHONPATH=<qgis>/share/qgis/python \
        <qgis python> qgis_review_plugin_check.py <plugin parent dir> \
        <project.qgs> <review service python>

Has no repo imports beyond the plugin, so it runs in QGIS's own environment.
"""

import json
import sqlite3
import sys

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QAction, QMainWindow

plugins_dir, project_path, service_python = sys.argv[1:4]
sys.path.insert(0, plugins_dir)

from rosa_review_queue import chips as chip_overlay
from rosa_review_queue.client import ReviewClient
from rosa_review_queue.panel import CHIP_DONE, ReviewPanel
from rosa_review_queue.zone import FLAG_AREAS, LABELS, S2_RGB, TILES, Zone

app = QgsApplication([], True)
app.initQgis()
project = QgsProject.instance()
assert project.read(project_path), project_path
canvas = QgsMapCanvas()
canvas.setDestinationCrs(project.crs())
report = {}

zone = Zone.of(project)
labels = project.mapLayer(LABELS)
assert isinstance(labels, QgsVectorLayer)


def stored(sql, *args):
    with sqlite3.connect(zone.gpkg) as con:
        return con.execute(sql, args).fetchall()


with ReviewClient(service_python) as client:
    state = client.ask("state", zone.gpkg)["state"]
    item = state["item"]
    report["first_kind"] = item["kind"]
    (proposal_fid,) = stored(
        "SELECT proposal_fid FROM flags WHERE fid = ?", item["fid"]
    )[0]

    # A hand edit, left unsaved in QGIS's edit buffer, on a road the proposal
    # does not touch.
    kept = next(
        f.id()
        for f in labels.getFeatures()
        if f["status"] == "kept" and f.id() != proposal_fid
    )
    labels.startEditing()
    labels.changeAttributeValue(kept, labels.fields().indexOf("defect"), "misalignment")
    labels.changeAttributeValue(kept, labels.fields().indexOf("status"), "modified")
    # And an unsaved decision typed on the same flag. Saved only after the
    # accept, it would leave the flag needs_qgis on an accepted proposal.
    flag_points = project.mapLayer("rosa_zone_flags_points")
    flag_points.startEditing()
    flag_points.changeAttributeValue(
        item["fid"], flag_points.fields().indexOf("decision"), "needs_qgis"
    )
    report["buffer_modified"] = labels.isModified() and flag_points.isModified()

    zone.save_hand_edits()
    answer = client.ask(
        "decide", zone.gpkg, fid=item["fid"], decision="real", annotator="Thandi"
    )
    report["decided"] = answer["ok"]
    zone.reload()
    zone.show(canvas, answer["state"]["item"], show_s2=True)

    shown = {f.id(): f["status"] for f in labels.getFeatures()}
    report["proposal_on_map"] = shown[proposal_fid]
    report["hand_edit_on_map"] = shown[kept]
    report["still_editing"] = labels.isEditable()
    # Closing QGIS saves what is left in the buffer: nothing may undo the accept.
    report["commit_after"] = labels.commitChanges() and flag_points.commitChanges()

    report["stored_proposal"] = stored(
        "SELECT status, defect, annotator FROM labels WHERE fid = ?", proposal_fid
    )[0]
    report["stored_hand_edit"] = stored(
        "SELECT status, defect FROM labels WHERE fid = ?", kept
    )[0]
    report["stored_flag"] = stored(
        "SELECT decision, annotator FROM flags WHERE fid = ?", item["fid"]
    )[0]
    next_item = answer["state"]["item"]
    report["canvas_holds_next_item"] = canvas.extent().contains(
        QgsPointXY(*next_item["location"])
    )
    report["selected"] = sorted(
        project.mapLayer(lid).selectedFeatureIds()[0]
        for lid in (
            "rosa_zone_flags_points",
            "rosa_zone_flags_areas",
            "rosa_zone_tiles",
        )
        if project.mapLayer(lid).selectedFeatureIds()
    )
    report["next_fid"] = next_item["fid"]
    s2 = project.layerTreeRoot().findLayer("rosa_zone_s2_rgb")
    report["s2_visible"] = s2.isVisible() if s2 else None


def inside_pixel(extent, *layers):
    """The colour inside the middle of ``extent``, drawn from ``layers`` over
    the Sentinel-2 RGB, as an annotator sees it."""
    settings = QgsMapSettings()
    settings.setLayers([*layers, project.mapLayer(S2_RGB)])
    settings.setDestinationCrs(project.crs())
    settings.setSelectionColor(project.selectionColor())
    settings.setExtent(extent)
    settings.setOutputSize(QSize(100, 100))
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    return job.renderedImage().pixelColor(50, 75).getRgb()  # below the label


# A selected area flag must not hide what lies inside it. QGIS fills a
# selected polygon with the project's selection colour, opaque white here.
areas = project.mapLayer(FLAG_AREAS)
tile = next(project.mapLayer(TILES).getFeatures())
area = QgsFeature(areas.fields())
area.setGeometry(QgsGeometry.fromRect(tile.geometry().boundingBox().buffered(-100)))
area["type"], area["decision"] = "phantom?", "pending"
areas.dataProvider().addFeatures([area])
fid = max(f.id() for f in areas.getFeatures())
view = tile.geometry().boundingBox()
imagery = inside_pixel(view)
areas.selectByIds([fid])
default_selected = inside_pixel(view, areas)
Zone.of(project).outline_selection()
report["area_selection"] = {
    "default_hides_inside": default_selected != imagery,
    "outlined_shows_inside": inside_pixel(view, areas) == imagery,
}


# The panel docked in a main window that binds the panel's keys window-wide,
# as QGIS binds S, T and R.
window = QMainWindow()
window.setCentralWidget(canvas)
fired = []
for key in "SRTB":
    action = QAction(key, window)
    action.setShortcut(key)
    action.triggered.connect(lambda _=False, k=key: fired.append(k))
    window.addAction(action)
with ReviewClient(service_python) as client:
    panel = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, panel)
    window.show()
    panel.bind(Zone.of(project))
    panel.body.setFocus()
    app.processEvents()
    before = panel.state["index"]
    for key in (Qt.Key.Key_S, Qt.Key.Key_Comma):
        QTest.keyClick(app.focusWidget(), key)
        app.processEvents()
    report["panel_keys"] = {
        "s2_toggled": panel.show_s2.isChecked(),
        "went_back": panel.state["index"] == before - 1,
        "window_actions_fired": fired,
    }
    panel.note.setEnabled(True)
    panel.note.setFocus()
    QTest.keyClicks(panel.note, "SRTB")
    report["panel_keys"]["note"] = panel.note.text()

    # The road tools: cut a kept road with one click at its middle, pick the
    # first half, delete it, keep it again, then undo the keep.
    def same_raw(raw_id):
        return [f for f in labels.getFeatures() if f["raw_id"] == raw_id]

    road = next(
        f
        for f in labels.getFeatures()
        if f["status"] == "kept"
        and f.geometry().length() > 100
        and len(same_raw(f["raw_id"])) == 1
    )
    line, raw_id = road.geometry(), road["raw_id"]
    canvas.setExtent(line.boundingBox().buffered(50))
    panel.road("C")
    cut_tool_on = canvas.mapTool() is panel.tools["C"]
    panel._cut_at(line.interpolate(line.length() / 2).asPoint())
    pieces = same_raw(raw_id)
    cut_message = panel.message.text()
    pick_tool_after_cut = canvas.mapTool() is panel.tools["P"]
    panel._pick_at(line.interpolate(line.length() / 4).asPoint())
    picked = labels.selectedFeatureIds()
    panel.defect.setCurrentText("stub")
    panel.road("D")
    after_delete = sorted((f["status"], f["defect"]) for f in same_raw(raw_id))
    panel.road("K")
    after_keep = sorted((f["status"], f["defect"]) for f in same_raw(raw_id))
    labels.undoStack().undo()
    after_undo = sorted((f["status"], f["defect"]) for f in same_raw(raw_id))
    report["roads"] = {
        "cut_tool_on": cut_tool_on,
        "cut_message": cut_message,
        "pieces": len(pieces),
        "lengths_add_up": abs(
            sum(f.geometry().length() for f in pieces) - line.length()
        )
        < 1e-6,
        "pick_tool_after_cut": pick_tool_after_cut,
        "picked_one_piece": len(picked) == 1 and picked[0] in {f.id() for f in pieces},
        "after_delete": after_delete,
        "after_keep": after_keep,
        "after_undo": after_undo,
        "saved": labels.commitChanges(),
        "stored": sorted(
            stored("SELECT status, defect FROM labels WHERE raw_id = ?", raw_id)
        ),
    }

    # Draw road: a road finished while drawing gets the panel's defect when
    # its form left it empty; one added otherwise is left alone. With no
    # QGIS interface (as here), the Draw road button is off.
    def drawn(defect=None):
        road = QgsFeature(labels.fields())
        road.setGeometry(
            QgsGeometry.fromPolylineXY([line.asPolyline()[0], line.asPolyline()[-1]])
        )
        road["status"], road["defect"] = "added", defect
        road["road_class"] = "Other Road"
        labels.addFeature(road)
        app.processEvents()
        return road.id()

    labels.startEditing()
    panel.defect.setCurrentText("missing")
    panel._drawing = True
    filled = labels.getFeature(drawn())["defect"]
    own_defect = labels.getFeature(drawn("temporal"))["defect"]
    panel._drawing = False
    not_drawing = labels.getFeature(drawn())["defect"]
    report["draw"] = {
        "button_enabled": panel.road_buttons["L"].isEnabled(),
        "filled": filled,
        "own_defect": own_defect,
        "not_drawing_null": not_drawing is None
        or (hasattr(not_drawing, "isNull") and not_drawing.isNull()),
    }
    labels.rollBack()

    # Use Overture here, then Back to CDNGI, over a box on a kept road. The
    # check's machine may have no account full name, so the panel gets one.
    type(panel).annotator = property(lambda self: "Thandi")
    road = next(f for f in labels.getFeatures() if f["status"] == "kept")
    middle = road.geometry().interpolate(road.geometry().length() / 2).asPoint()
    box = QgsRectangle(
        middle.x() - 10, middle.y() - 10, middle.x() + 10, middle.y() + 10
    )
    canvas.setExtent(box.buffered(200))
    view = canvas.extent()
    before = {f.id(): f["status"] for f in labels.getFeatures()}
    panel.road("O")
    tool_on = canvas.mapTool() is panel.tools["O"]
    click = panel.tools["O"].box(middle, middle, 0)
    panel._switch("switch_to_overture", box)
    switched_message = panel.message.text()
    after = {f.id(): (f["status"], f["defect"]) for f in labels.getFeatures()}
    map_stayed = canvas.extent() == view
    panel.road("U")
    panel._switch("switch_back", box)
    report["switch"] = {
        "tool_on": tool_on,
        "click_box_square": click.width() > 0
        and abs(click.width() - click.height()) < 1e-6,
        "switched_message": switched_message,
        "road_shown_deleted": after[road.id()] == ("deleted", "replaced"),
        "overture_shown_added": any(
            value == ("added", "replaced")
            for fid, value in after.items()
            if fid not in before
        ),
        "map_stayed": map_stayed,
        "back_message": panel.message.text(),
        "back_same": {f.id(): f["status"] for f in labels.getFeatures()} == before,
    }

    # Mark on map: click a flag, pick a decision from the menu, and the panel
    # stays on it with the map still; close the menu and a key decides it.
    def pending_point_flags():
        queued = {
            e[1] for e in panel.state["items"] if e[0] == "flag" and e[3] == "pending"
        }
        points = project.mapLayer("rosa_zone_flags_points")
        return [f for f in points.getFeatures() if f.id() in queued]

    def current():
        item = panel.state["item"]
        return item["kind"], item["fid"], item.get("decision", item.get("reviewed"))

    first_flag, second_flag = pending_point_flags()[:2]
    at = first_flag.geometry().asPoint()
    canvas.setExtent(
        QgsRectangle(at.x() - 300, at.y() - 300, at.x() + 300, at.y() + 300)
    )
    view = canvas.extent()
    panel.mark()
    mark_tool_on = canvas.mapTool() is panel.tools["M"]
    menus = {
        k: [a.text() for a in panel.decision_menu(k).actions()]
        for k in ("flag", "proposal", "tile")
    }
    panel._choose = lambda *_: "N"
    panel._mark_at(at)
    menu_decided = current()
    menu_message = panel.message.text()
    map_stayed_menu = canvas.extent() == view

    panel._choose = lambda *_: None
    panel._mark_at(second_flag.geometry().asPoint())
    closed_menu = current()
    panel.act("Q")
    key_decided = current()
    map_stayed_key = canvas.extent() == view

    tile_id = next(e[1] for e in panel.state["items"] if e[0] == "tile" and not e[3])
    # A point in the tile clear of its flags, the area flag added above
    # included, which covers all but the tile's edge.
    tile_box = project.mapLayer(TILES).getFeature(tile_id).geometry().boundingBox()
    shares = (0.02, 0.1, 0.3, 0.5, 0.7, 0.9, 0.98)
    inside = next(
        p
        for p in (
            QgsPointXY(
                tile_box.xMinimum() + tile_box.width() * i,
                tile_box.yMinimum() + tile_box.height() * j,
            )
            for i in shares
            for j in shares
        )
        if zone.item_at(p, 1.0) == ("tile", tile_id)
    )
    panel._choose = lambda *_: "T"
    panel._mark_at(inside)
    tile_decided = current()
    panel.act(".")
    report["mark"] = {
        "tool_on": mark_tool_on,
        "menus": menus,
        "menu_decided": menu_decided,
        "flag_fids": [first_flag.id(), second_flag.id()],
        "menu_message": menu_message,
        "map_stayed_menu": map_stayed_menu,
        "closed_menu": closed_menu,
        "key_decided": key_decided,
        "map_stayed_key": map_stayed_key,
        "tile_decided": tile_decided,
        "tile_fid": tile_id,
        "stored": stored(
            "SELECT fid, decision, annotator FROM flags WHERE fid IN (?, ?)",
            first_flag.id(),
            second_flag.id(),
        ),
        "next_unpicks": panel._picked is None,
    }

    # Chips: the first chip key writes the chips file and shows the first
    # chip; H marks it done and steps on; J and G step without marking. None
    # of it touches the zone GeoPackage or the queue.
    def zone_state():
        return (
            current(),
            stored("SELECT fid, reviewed, annotator FROM tiles ORDER BY fid"),
            stored("SELECT layer, item_fid FROM review_position"),
            stored("SELECT fid, decision FROM flags ORDER BY fid"),
        )

    def chip_rows():
        with sqlite3.connect(chips_path) as con:
            return con.execute(
                "SELECT tile_id, chip, done, annotator FROM chips WHERE done = 1 "
                "ORDER BY seq"
            ).fetchall()

    chips_path = chip_overlay.path_for(zone.gpkg)
    tiles_layer = project.mapLayer(TILES)
    kept = sorted(
        (f for f in tiles_layer.getFeatures() if f["status"] == "kept"),
        key=lambda f: (f["row"], f["col"]),
    )
    before_chips = zone_state()
    file_before = chips_path.exists()
    panel.chip_key("H")
    overlay = panel.overlay
    first_chip = panel.chip
    shown_first = (
        overlay.name(first_chip),
        canvas.extent().contains(overlay.extent(first_chip)),
        overlay.counts()[0],
    )
    first_tile = kept[0].geometry().boundingBox()
    first_tile_chips = [
        overlay.extent(fid)
        for fid in overlay.order
        if overlay._chips[fid][0] == kept[0]["tile_id"]
    ]
    panel.chip_key("H")
    after_done = (overlay.name(panel.chip), overlay.counts()[0])
    panel.chip_key("J")
    after_next = (overlay.name(panel.chip), overlay.counts()[0])
    panel.chip_key("G")
    after_back = overlay.name(panel.chip)
    nodes = [n.layer() for n in project.layerTreeRoot().findLayers()]
    at_index = nodes.index(overlay.layer)

    # Mark on map over a chip in a queue tile: the chip is marked, and the
    # queue stays where it was.
    view = canvas.extent()
    queue_before_click = current()
    clicked_chip = overlay.at(inside)
    chip_menu = [
        a.text()
        for a in panel.decision_menu("tile", clicked_chip).actions()
        if not a.isSeparator()
    ]
    panel._choose = lambda *_: CHIP_DONE
    panel._mark_at(inside)
    reopened = chip_overlay.Chips.open(project, zone.gpkg, tiles_layer, create=False)
    report["chips"] = {
        "file_before": file_before,
        "file_after": chips_path.exists(),
        "layer_name": overlay.layer.name(),
        "above_imagery": isinstance(nodes[at_index + 1], QgsRasterLayer)
        and not any(isinstance(n, QgsRasterLayer) for n in nodes[:at_index]),
        "count": len(overlay.order),
        "per_tile": len(first_tile_chips),
        "kept_tiles": len(kept),
        "first_chip_nw": first_tile_chips[0].xMinimum() == first_tile.xMinimum()
        and first_tile_chips[0].yMaximum() == first_tile.yMaximum(),
        "last_chip_se": first_tile_chips[-1].xMaximum() == first_tile.xMaximum()
        and first_tile_chips[-1].yMinimum() == first_tile.yMinimum(),
        "chips_cover_tile": abs(
            sum(r.area() for r in first_tile_chips) - first_tile.area()
        )
        < 1e-3,
        "shown_first": shown_first,
        "after_done": after_done,
        "after_next": after_next,
        "after_back": after_back,
        "first_tile_id": kept[0]["tile_id"],
        "mask": {
            str(c.value()): c.symbol().symbolLayer(0).brushStyle()
            == Qt.BrushStyle.NoBrush
            or c.symbol().color().alpha()
            for c in overlay.layer.renderer().categories()
        },
        "chip_menu": chip_menu,
        "clicked_done": overlay.is_done(clicked_chip),
        "clicked_is_current": panel.chip == clicked_chip,
        "click_kept_queue": current() == queue_before_click,
        "click_kept_map": canvas.extent() == view,
        "stored": chip_rows(),
        "reopened_done": reopened.counts()[0],
        "zone_untouched": zone_state() == before_chips,
        "no_chips_in_zone": stored(
            "SELECT name FROM sqlite_master WHERE name = 'chips'"
        )
        == [],
        "label": panel.chip_label.text(),
    }
    panel.release_tools()


print(json.dumps(report))
